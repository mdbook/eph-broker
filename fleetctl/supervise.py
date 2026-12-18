"""fleetctl/supervise.py: the supervise loop. Restarts this host's standing sessions when they go missing.

A periodic sweep, on the same pattern as liveness.LivenessDriver (a daemon thread calling sweep(); tests call
sweep(now=...) directly). Each sweep:

1. Loads this host's rows from the registry (fleetctl.registry.RegistryLoader: schema check, host filter,
   last good copy on a bad read).
2. Asks the session runtime whether its server is up: each row's own server (runtime_for: `tmux_socket`,
   `tmux_cmd`), each distinct server once. When the answer is anything but a clear yes, nothing is spawned on
   that server this sweep. A tmux `new-session` with no server running starts a fresh server, and a server started
   from here would be a child of the broker: the broker's user, environment and cgroup, gone when the broker
   restarts. The agents' server is someone else's to start (a login session, a systemd unit), so a down server
   is escalated, never fixed from here. The probe alone is not the guard, since the server can die right after
   it: every spawn also passes start_server=False, so the create call itself refuses (ServerNotRunning) rather
   than start a server. That row is reported, the rest of the sweep spawns nothing, and the server is escalated.
3. For each row: a stood-down row is left alone. A row whose session exists is fine. A row whose session is
   missing is spawned through the SessionRuntime (launch_cmd, cwd, env), unless it is still in backoff.

Rows with run_as bypass this runtime and its server guard: Codex driver liveness decides alive/dead/unknown,
and sudo starts the configured launcher in the target account. Unknown is escalated, never respawned.
Other rows still use session existence only. Nothing here reads the pane.

BACKOFF is per row. Every spawn attempt, good or bad, counts, so a session that starts and dies at once backs off
the same as one that fails to start. After attempt k the next try waits min(backoff_s * 2**(k-1), backoff_max_s),
computed so it saturates at the cap and never overflows however large k gets.
A session seen alive backoff_max_s or more after its last spawn counts as stable and its count resets.

ESCALATION goes to a pluggable Escalation sink: a failed spawn, a crash loop (escalate_after attempts without
becoming stable), a server that is down, and a registry that fails to read. Each subject is sent once and
re-armed when it clears; a send that fails is retried after ESCALATE_RETRY_S. The shipped sinks log
(LogEscalation, the default) or DM a configured name over the fleetctl bus (BusEscalation).

WATCHDOG: with a Notifier (fleetctl/watchdog.py, FLEETCTL_WATCHDOG), the sweep thread sends readiness after its first
sweep and a watchdog ping after every sweep, and nothing else pings, so a hung sweep stops the pings. from_env()
also refuses to start when the broker itself runs inside the session server it would supervise.

STATUS: each sweep's result is kept in memory (status()) and, when a path is configured, written atomically to a
JSON status file for dashboards and watchdogs.

Off by default: from_env() returns None unless FLEETCTL_SUPERVISE is on, and even then a broker without
BROKER_HOST and FLEETCTL_REGISTRY_PATH owns no rows, so it spawns nothing. Settings are in docs/fleetctl.md.
"""
import abc
import json
import logging
import math
import os
import selectors
import shlex
import subprocess
import tempfile
import threading
import time

from fleetctl.registry import RegistryLoader, registry_path, session_rows
from fleetctl.runtime import ServerNotRunning, SessionError, runtime_for
from fleetctl import codex
from transcript_redaction import _redact_secretish

log = logging.getLogger("eph-broker.fleetctl.supervise")

DEFAULT_PERIOD_S = 30.0
DEFAULT_BACKOFF_S = 30.0
DEFAULT_BACKOFF_MAX_S = 900.0
DEFAULT_ESCALATE_AFTER = 3
ESCALATE_RETRY_S = 300.0
LAUNCHER_STDERR_LIMIT = 65536
LAUNCHER_STDERR_TAIL = 400
_TRUE = ("1", "true", "yes", "on")
_HOSTS_BROKER = "hosts_broker"     # a row's own session server that this broker process runs inside


class _LauncherError(SessionError):
    """Keep stderr in local diagnostics, not in the escalation page."""

    def __init__(self, message, stderr):
        self.page_text = message
        super().__init__(message + ("; stderr: " + stderr if stderr else ""))


def _launcher_stderr(raw, overflow):
    # Never redact an arbitrarily cut input: a lost key/token/PEM prefix could expose its value.
    if overflow:
        return "[stderr omitted: capture limit exceeded]"
    text = _redact_secretish(raw.decode("utf-8", "replace"))
    text = " ".join(text.split())
    return text.encode("utf-8")[-LAUNCHER_STDERR_TAIL:].decode("utf-8", "ignore")


class Escalation(abc.ABC):
    """Where the supervisor reports what it cannot fix on its own."""

    @abc.abstractmethod
    def escalate(self, text, subject):
        """Deliver `text`. `subject` is a short stable key (`server`, `session:<name>`). True only on apparent
        delivery; False (or an exception) means try again later."""


class LogEscalation(Escalation):
    """The default sink: an error log line. Always counts as delivered."""

    def escalate(self, text, subject):
        log.error("fleetctl supervise ESCALATE [%s]: %s", subject, text)
        return True


class BusEscalation(Escalation):
    """DM a registry name (an operator or ops agent) over a fleetctl Bus. Also logs, so the log has it too."""

    def __init__(self, bus, to):
        self.bus, self.to = bus, to

    def escalate(self, text, subject):
        log.error("fleetctl supervise ESCALATE [%s] -> %s: %s", subject, self.to, text)
        return self.bus.send_dm(self.to, text) is True


class Supervisor:
    """The supervise sweep. `loader` has load() and `error` (RegistryLoader), `runtime` is a SessionRuntime."""

    def __init__(self, loader, runtime, escalation=None, status_path="", period=DEFAULT_PERIOD_S,
                 backoff_s=DEFAULT_BACKOFF_S, backoff_max_s=DEFAULT_BACKOFF_MAX_S,
                 escalate_after=DEFAULT_ESCALATE_AFTER, host="", notifier=None):
        self.loader = loader
        self.notifier = notifier    # fleetctl.watchdog.Notifier, or None: readiness + watchdog pings
        self.runtime = runtime
        self.escalation = escalation or LogEscalation()
        self.status_path = status_path or ""
        self.period = float(period)
        self.backoff_s = float(backoff_s)
        self.backoff_max_s = max(float(backoff_max_s), self.backoff_s)
        self.escalate_after = int(escalate_after)
        self.host = host
        self._rows = {}             # name -> {"attempts", "next_at", "last_spawn_at", "last_error"}
        self._sent = set()          # escalation subjects delivered and not yet cleared
        self._retry_at = {}         # escalation subject -> earliest retry after a failed send
        self._status = {}
        self._status_error = ""
        self._stop = threading.Event()
        self._thread = None
        self._ready_sent = False

    # ---- lifecycle (same shape as liveness.LivenessDriver) ----
    def start(self):
        self._thread = threading.Thread(target=self._loop, name="fleetctl-supervise", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def _loop(self):
        # Sweep once at start, then every period: a broker restart should not wait a period to notice.
        while True:
            try:
                self.sweep()
            except Exception as e:                       # a sweep bug must never kill the thread
                log.exception("fleetctl supervise sweep error: %s", e)
            self._notify()
            if self._stop.wait(self.period):
                return

    def _notify(self):
        """Readiness once, then a watchdog ping, after every sweep that returned (or raised: the thread is still
        sweeping). Only this thread pings, so a sweep that hangs stops the pings and the service manager's
        watchdog restarts the broker."""
        if self.notifier is None:
            return
        try:
            if not self._ready_sent:
                self._ready_sent = self.notifier.ready() is True
            self.notifier.ping()
        except Exception as e:                           # a notifier bug must never kill the sweep thread
            log.warning("fleetctl supervise: watchdog notify failed: %s", e)

    def status(self):
        """The last sweep's status (a dict; {} before the first sweep)."""
        return self._status

    # ---- the sweep ----
    def sweep(self, now=None):
        now = time.time() if now is None else now
        rows = self.loader.load()
        reg_error = getattr(self.loader, "error", "") or ""
        if reg_error:
            self._escalate("registry", "registry read failed, using the last good copy: %s" % reg_error, now)
        else:
            self._clear("registry")

        # Each ordinary row is checked on its own runtime (runtime_for: the row's tmux server, or the configured
        # one). Every distinct server is probed once per sweep and guards only its own rows. A row's own server
        # that this process runs inside is never probed, swept or spawned into (from_env() already refuses the
        # configured one): a control plane must not supervise the server it lives in.
        local_rows = [r for r in rows if not r.get("run_as")]
        runtimes, servers, counts = {}, {}, {}
        for row in local_rows or ([] if rows else [None]):
            try:
                rt = runtime_for(self.runtime, row)
            except ValueError as e:                      # a row the runtime cannot address
                log.warning("fleetctl supervise: row %s has no usable runtime: %s", row["name"], e)
                continue
            if row is not None:
                runtimes[row["name"]] = rt
            if id(rt) not in servers:
                if rt is not self.runtime and rt.hosts_current_process():
                    servers[id(rt)] = [rt, _HOSTS_BROKER]
                else:
                    servers[id(rt)] = [rt, rt.server_running()]
            counts[id(rt)] = counts.get(id(rt), 0) + (row is not None)
        names = set()
        sessions = {}
        for row in rows:
            name = row["name"]
            names.add(name)
            rt = runtimes.get(name)
            server = servers[id(rt)] if rt is not None else None
            if row.get("run_as") or (server is not None and server[1] is True):
                try:
                    sessions[name] = self._sweep_row(row, now, rt)
                except ServerNotRunning as e:            # died after the probe: nothing was started
                    log.warning("fleetctl supervise: the session server went away during the sweep: %s", e)
                    if server is not None:
                        server[1] = False
                    sessions[name] = self._entry("unchecked", self._rows.get(name))
                except Exception as e:                   # one row's bug must not cost the other rows or status
                    log.exception("fleetctl supervise: row %s failed: %s", name, e)
                    sessions[name] = dict(self._entry("error", self._rows.get(name)), last_error=str(e))
            elif server is not None and server[1] == _HOSTS_BROKER:
                sessions[name] = dict(self._entry("error", self._rows.get(name)),
                                      last_error="this broker runs inside this row's session server; not supervised")
            elif not row.get("run_as") and rt is None and row.get("stood_down") is not True:
                sessions[name] = dict(self._entry("error", self._rows.get(name)),
                                      last_error="no usable session runtime for this row")
            else:
                st = self._rows.get(name)
                sessions[name] = self._entry("stood_down" if row.get("stood_down") is True else "unchecked", st)
        for gone in set(self._rows) - names:             # dropped from the registry or moved to another host
            self._rows.pop(gone, None)
            self._clear("session:" + gone)
            self._clear("liveness:" + gone)

        states = {}
        for key, (rt, state) in servers.items():
            subject = self._server_subject(rt)
            label = "default" if subject == "server" else subject[len("server:"):]
            states[label] = ("up" if state is True else "down" if state is False
                             else _HOSTS_BROKER if state == _HOSTS_BROKER else "unknown")
            if state is True:
                self._clear(subject)
            elif state == _HOSTS_BROKER:
                if counts.get(key):
                    self._escalate(subject, "this broker runs inside the session server at %s, so its %d session(s) "
                                   "are not checked or restarted. Start the broker from its own unit, not from an "
                                   "agent session." % (label, counts[key]), now)
            elif state is False:
                if counts.get(key):
                    self._escalate(subject, "the session server %sis not running on this host, so %d session(s) "
                                   "cannot be checked or restarted. It is never started from the broker; start "
                                   "it from its own unit or login session."
                                   % ("" if subject == "server" else "at %s " % label, counts[key]), now)
            else:
                log.warning("fleetctl supervise: the session server %s did not answer, nothing spawned on it this "
                            "sweep", label)
        for subject in list(self._sent | set(self._retry_at)):  # a server no row uses any more
            if subject.startswith("server:") and subject[len("server:"):] not in states:
                self._clear(subject)
        if "default" not in states:
            self._clear("server")
        if rows and not local_rows:
            server_state = "not_used"
        elif not servers:
            server_state = "unknown"
        elif all(v == "up" for v in states.values()):
            server_state = "up"
        elif any(v == "down" for v in states.values()):
            server_state = "down"
        else:
            server_state = "unknown"

        self._status = {"updated_at": now, "host": self.host, "server": server_state,
                        "registry_error": reg_error, "sessions": sessions}
        if set(states) - {"default"}:                    # rows on their own servers: report each one
            self._status["servers"] = states
        self._write_status()
        return self._status

    def _server_subject(self, rt):
        """The escalation subject for a session server: `server` for the configured one (as before per-row
        servers existed), `server:<socket>` for a row's own."""
        if rt is self.runtime:
            return "server"
        return "server:" + str(getattr(rt, "socket", "") or id(rt))

    def _sweep_row(self, row, now, rt=None):
        name = row["name"]
        rt = self.runtime if rt is None else rt
        if row.get("stood_down") is True:
            self._rows.pop(name, None)
            self._clear("session:" + name)
            self._clear("liveness:" + name)
            return self._entry("stood_down", None)
        st = self._rows.setdefault(name, {"attempts": 0, "next_at": 0.0, "last_spawn_at": None,
                                          "last_error": ""})
        try:
            alive = codex.alive(row, now) if row.get("run_as") else rt.has_session(name)
        except SessionError as e:                         # an invalid session name for this runtime
            st["last_error"] = str(e)
            self._escalate("session:" + name, "cannot check session %s: %s" % (name, e), now)
            return self._entry("error", st)
        if alive is None:
            st["last_error"] = "driver liveness unknown; not restarting"
            self._escalate("liveness:" + name, "cannot determine driver liveness for %s; not restarting" % name, now)
            return self._entry("unknown", st)
        self._clear("liveness:" + name)
        if st["last_error"] == "driver liveness unknown; not restarting":
            st["last_error"] = ""
        if alive:
            if st["attempts"] and (st["last_spawn_at"] is None or now - st["last_spawn_at"] >= self.backoff_max_s):
                st.update(attempts=0, next_at=0.0, last_error="")
                self._clear("session:" + name)
            return self._entry("alive", st)
        if now < st["next_at"]:
            return self._entry("backoff", st)

        before = dict(st)
        st["attempts"] += 1
        st["last_spawn_at"] = now
        st["next_at"] = now + self._delay(st["attempts"])
        try:
            if row.get("run_as"):
                self._spawn_as(row)
            else:
                rt.spawn(name, row["launch_cmd"], cwd=row["cwd"], env=row.get("env") or None,
                         start_server=False)
        except ServerNotRunning:
            st.clear()
            st.update(before)                            # not an attempt: the server was down, nothing ran
            raise
        except SessionError as e:
            st["last_error"] = str(e)
            log.warning("fleetctl supervise: spawn of %s failed (attempt %d): %s", name, st["attempts"], e)
            self._escalate("session:" + name, "could not restart session %s (attempt %d): %s"
                           % (name, st["attempts"], getattr(e, "page_text", str(e))), now)
            return self._entry("spawn_failed", st)
        st["last_error"] = ""
        log.info("fleetctl supervise: %s was missing, spawned it (attempt %d)", name, st["attempts"])
        if st["attempts"] >= self.escalate_after:
            self._escalate("session:" + name, "session %s keeps dying: restarted %d times without staying up "
                           "for %.0fs" % (name, st["attempts"], self.backoff_max_s), now)
        return self._entry("spawned", st)

    @staticmethod
    def _spawn_as(row):
        # launch_cmd is argv syntax, not shell syntax. The launcher creates its own tmux and returns.
        try:
            argv = ["sudo", "-n", "-u", row["run_as"], "--"] + shlex.split(row["launch_cmd"])
            env = dict(os.environ, **(row.get("env") or {}))
            raw, overflow = bytearray(), False
            with subprocess.Popen(argv, cwd=row["cwd"], env=env, shell=False,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as proc:
                deadline = time.monotonic() + codex.NEW_TIMEOUT_S
                try:
                    # Drain while waiting, without unbounded communicate() buffering or a reader thread
                    # left behind when a descendant inherits stderr. No raw diagnostics go to disk.
                    with selectors.DefaultSelector() as selector:
                        selector.register(proc.stderr, selectors.EVENT_READ)
                        while selector.get_map():
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                raise subprocess.TimeoutExpired(argv, codex.NEW_TIMEOUT_S)
                            exited = proc.poll() is not None
                            ready = selector.select(0 if exited else min(remaining, 0.1))
                            # A detached child can keep the pipe open after its launcher has returned.
                            if exited and (not ready or overflow):
                                break
                            for key, _ in ready:
                                chunk = os.read(key.fd, 4096)
                                if not chunk:
                                    selector.unregister(key.fileobj)
                                elif len(raw) + len(chunk) <= LAUNCHER_STDERR_LIMIT and not overflow:
                                    raw.extend(chunk)
                                else:
                                    raw.clear()
                                    overflow = True
                    returncode = proc.wait(timeout=max(0, deadline - time.monotonic()))
                except BaseException:
                    proc.kill()
                    proc.wait()
                    raise
        except (OSError, subprocess.SubprocessError, ValueError):
            raise SessionError("account launcher failed or timed out; outcome may be indeterminate")
        if returncode != 0:
            raise _LauncherError("account launcher exited %s" % returncode, _launcher_stderr(raw, overflow))

    def _delay(self, attempts):
        """min(backoff_s * 2**(attempts-1), backoff_max_s), saturating before the power so a huge count can't
        overflow."""
        if self.backoff_s <= 0 or attempts <= 1:
            return min(self.backoff_s, self.backoff_max_s)
        if attempts - 1 >= math.log2(self.backoff_max_s / self.backoff_s):
            return self.backoff_max_s
        return self.backoff_s * 2 ** (attempts - 1)

    @staticmethod
    def _entry(state, st):
        st = st or {}
        return {"state": state, "attempts": st.get("attempts", 0), "next_retry_at": st.get("next_at") or None,
                "last_spawn_at": st.get("last_spawn_at"), "last_error": st.get("last_error", "")}

    # ---- escalation: once per subject until it clears ----
    def _escalate(self, subject, text, now):
        if subject in self._sent or now < self._retry_at.get(subject, 0):
            return
        prefix = "fleetctl supervise%s: " % (" on " + self.host if self.host else "")
        try:
            delivered = self.escalation.escalate(prefix + text, subject) is True
        except Exception as e:
            log.warning("fleetctl supervise: escalation [%s] raised: %s", subject, e)
            delivered = False
        if delivered:
            self._sent.add(subject)
            self._retry_at.pop(subject, None)
        else:
            self._retry_at[subject] = now + ESCALATE_RETRY_S

    def _clear(self, subject):
        self._sent.discard(subject)
        self._retry_at.pop(subject, None)

    # ---- status file ----
    def _write_status(self):
        if not self.status_path:
            return
        try:
            d = os.path.dirname(os.path.abspath(self.status_path))
            fd, tmp = tempfile.mkstemp(prefix=".supervise-", dir=d)
            try:
                with os.fdopen(fd, "w") as f:
                    json.dump(self._status, f, indent=1, sort_keys=True)
                os.replace(tmp, self.status_path)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
        except OSError as e:
            err = str(e)
            if err != self._status_error:                # log once per distinct failure, not every sweep
                log.warning("fleetctl supervise: cannot write status file %s: %s", self.status_path, err)
            self._status_error = err
            return
        self._status_error = ""


# ---- config ----
def _num(key, default, minimum, cast=float):
    raw = os.environ.get(key, "").strip()
    if not raw:
        return default
    try:
        value = cast(raw)
    except ValueError:
        value = None
    if value is None or not math.isfinite(value) or value < minimum:
        log.error("fleetctl config: %s=%r is not a number >= %s, using %s", key, raw, minimum, default)
        return default
    return value


def enabled():
    return os.environ.get("FLEETCTL_SUPERVISE", "").strip().lower() in _TRUE


def _all_registry_names():
    """Every name in the registry file, any host. A recipient may live on another host."""
    path = registry_path()
    if not path:
        return []
    with open(path) as f:
        return [r.get("name") for r in session_rows(json.load(f)) if isinstance(r, dict) and r.get("name")]


def _escalation_names(to):
    """The names the escalation bus may send to: every registry name plus the configured recipient. The
    recipient stays reachable when the registry is missing or unreadable, so the alert about that failure (and
    every other one) still goes out. Send-only: this list never admits a sender."""
    try:
        names = _all_registry_names()
    except Exception as e:                           # missing, unreadable or malformed registry
        log.warning("fleetctl supervise: registry names unavailable (%s), escalating to %s only", e, to)
        names = []
    return names + [to]


def send_only_bus(to, bus_factory=None):
    """A bus that may send to `to` (and every registry name), or None when no bus is configured. Never start()
    it: adding the recipient to the known names is only safe because this instance never receives.
    `bus_factory(known_names)` defaults to fleetctl.bus.from_env (tests pass a fake)."""
    if bus_factory is None:
        from fleetctl import bus as _bus
        bus_factory = _bus.from_env
    return bus_factory(lambda: _escalation_names(to))


def escalation_from_env(bus_factory=None, key="FLEETCTL_SUPERVISE_ESCALATE_TO"):
    """BusEscalation to the name in `key` (FLEETCTL_SUPERVISE_ESCALATE_TO by default) when it is set and a bus is
    configured, else LogEscalation."""
    to = os.environ.get(key, "").strip().lower()
    if not to:
        return LogEscalation()
    bus = send_only_bus(to, bus_factory)
    if bus is None:
        log.error("fleetctl config: %s is set but no bus is configured (FLEETCTL_BUS), escalations go to the "
                  "log only", key)
        return LogEscalation()
    return BusEscalation(bus, to)


def from_env(runtime=None, escalation=None, notifier=None):
    """The configured Supervisor, or None when FLEETCTL_SUPERVISE is off (the default), the runtime config is
    invalid, or this process runs inside the configured session server it would supervise. Not started: call
    start(). A row's own server that this process runs inside is skipped by each sweep instead (see sweep()).
    `notifier` defaults to fleetctl.watchdog.from_env() (None unless FLEETCTL_WATCHDOG is on)."""
    if not enabled():
        return None
    if runtime is None:
        import fleetctl
        try:
            runtime = fleetctl.session_runtime_from_env()
        except ValueError as e:
            log.error("%s, supervise loop disabled", e)
            return None
    if runtime.hosts_current_process():
        # A control plane inside a server it supervises dies with that server and is restarted by nobody, and
        # its agents' sessions can kill it. Run the broker from its own systemd unit instead.
        log.error("fleetctl supervise: this broker runs inside the session server it would supervise, supervise "
                  "loop disabled. Start the broker from its own unit, not from an agent session")
        return None
    if notifier is None:
        from fleetctl import watchdog as _watchdog
        notifier = _watchdog.from_env()
    period = _num("FLEETCTL_SUPERVISE_PERIOD_S", DEFAULT_PERIOD_S, 1)
    wd = getattr(notifier, "watchdog_s", None)
    if wd and period * 2 > wd:
        log.error("fleetctl watchdog: FLEETCTL_SUPERVISE_PERIOD_S=%.0fs is more than half the unit's WatchdogSec "
                  "(%.0fs), so the watchdog will restart the broker between healthy sweeps. Raise WatchdogSec "
                  "or lower the period", period, wd)
    backoff_s = _num("FLEETCTL_SUPERVISE_BACKOFF_S", DEFAULT_BACKOFF_S, 0)
    return Supervisor(RegistryLoader(), runtime,
                      escalation=escalation or escalation_from_env(),
                      status_path=os.environ.get("FLEETCTL_SUPERVISE_STATUS_PATH", "").strip(),
                      period=period,
                      backoff_s=backoff_s,
                      backoff_max_s=_num("FLEETCTL_SUPERVISE_BACKOFF_MAX_S", DEFAULT_BACKOFF_MAX_S, 0),
                      escalate_after=_num("FLEETCTL_SUPERVISE_ESCALATE_AFTER", DEFAULT_ESCALATE_AFTER, 1, int),
                      host=os.environ.get("BROKER_HOST", "").strip(), notifier=notifier)


def start_from_env():
    """Build and start the supervisor when enabled. Returns it, or None (off, or misconfigured)."""
    sup = from_env()
    if sup is not None:
        sup.start()
        log.info("fleetctl supervise loop started (period %.0fs)", sup.period)
    return sup

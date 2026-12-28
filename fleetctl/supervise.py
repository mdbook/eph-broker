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
   A `watch_only` row is never spawned, see WATCH ONLY.

Each row's harness driver (fleetctl/drivers.py) says whether it is alive and whether the server guard covers it.
Rows with run_as bypass the server guard: sudo starts the configured launcher in the target account, and the
launcher owns that account's tmux server. Alive/dead/unknown comes from the Codex driver (harness codex) or from
has-session on the row's own server (session_state, other harnesses). Unknown is escalated, never respawned.
Rows with harness hermes, with or without run_as, are gateway services: their health URL (fleetctl/hermes.py) says
alive, dead or unknown, and a dead one runs launch_cmd, directly or through sudo. No tmux call is ever made for them.
Other rows still use session existence only. Nothing here types into a pane: the only pane read is the status
reading below.

BACKOFF is per row. Every spawn attempt, good or bad, counts, so a session that starts and dies at once backs off
the same as one that fails to start. After attempt k the next try waits min(backoff_s * 2**(k-1), backoff_max_s),
computed so it saturates at the cap and never overflows however large k gets.
A session seen alive backoff_max_s or more after its last spawn counts as stable and its count resets.

ESCALATION goes to a pluggable Escalation sink: a failed spawn, a crash loop (escalate_after attempts without
becoming stable), a server that is down, and a registry that fails to read. Each subject is sent once and
re-armed when it clears; a send that fails is retried after ESCALATE_RETRY_S. The shipped sinks log
(LogEscalation, the default) or DM a configured name over the fleetctl bus (BusEscalation).

WATCH ONLY: something else starts the session of a row with `watch_only`. It is checked like any other, also while its
session server is down, but nothing here starts it, or ends it without a restart_cmd that brings it back. A missing one
reads `down` and is paged once it has been down for as long as escalate_after starts would have taken (_down_page_s).
The page clears as soon as it is seen alive.

WATCHDOG: with a Notifier (fleetctl/watchdog.py, FLEETCTL_WATCHDOG), the sweep thread sends readiness after its first
sweep and a watchdog ping after every sweep, and nothing else pings, so a hung sweep stops the pings. from_env()
also refuses to start when the broker itself runs inside the session server it would supervise.

STATUS: each sweep's result is kept in memory (status()) and, when a path is configured, written atomically to a
JSON status file for dashboards and watchdogs. An alive session of the classifier's harness also gets `pane_state`:
its pane read once per sweep through the pane classifier (fleetctl/panes.py: idle, busy, dialog, unsent, unknown),
so a dashboard can show an agent stuck on a dialog or holding unsent text. Each pane is read on the
row's own server, run_as rows included, on its own thread after every row has been checked. Panes are read only
when there is a status file or one of the checks below is on.

STUCK DIALOG: a session whose pane reads `dialog` for dialog_page_s (FLEETCTL_SUPERVISE_DIALOG_PAGE_S, 0 = off) is
escalated once per episode, by name and duration only. Pane text never goes into a page, a log line or the status.

STALLED: a session that is alive and idle, but has done nothing since a DM reached it more than stall_s ago
(FLEETCTL_SUPERVISE_STALL_S, 0 = off, the default), is escalated once per episode. "Waiting message" comes from the
bus (Bus.waiting_dm), "last activity" from the sweep's own pane read: a busy pane, or changed lines above the prompt,
of which only a digest is kept, in memory. Every time is rounded towards "it reacted", and a source that cannot be
read means no page and no restart. With stall_restart (FLEETCTL_SUPERVISE_STALL_RESTART, off by default) the session
is ended and started again through _sweep_row, once per episode: see _restart_stalled.

AUTO-MODE STOP: a session that stays idle under Claude Code's auto-mode banner for automode_s
(FLEETCTL_SUPERVISE_AUTOMODE_S, 0 = off, the default) is sent WAKE_TEXT over the bus, at most every WAKE_REPEAT_S. It
is never restarted for this: while the banner stands, the stall check above only pages.

STARTED BUT NOT UP: with ready_s (FLEETCTL_SUPERVISE_READY_S, 0 = off, the default) a session started from here reads
`starting` until its driver's ready() says the agent inside came up. After ready_s of that it is paged, once per start,
and only on a clear no. It is never ended for this.

DEAD PANES: with reap_dead (FLEETCTL_SUPERVISE_REAP_DEAD, off by default) a session in which every pane is dead is ended
(SessionRuntime.reap_dead) and started again through _sweep_row. One that nobody here started is paged and left alone.

RESTART ON REQUEST: request_restart() queues one, and the sweep thread carries it out through _restart, which the stall
check uses too. Refused for a stood-down row, while a clear runs, and past the limits (fleetctl/restarts.py). A row with
`restart_cmd` gets that command run instead of having its session ended. An agent that is not up again after
restart_wait_s (FLEETCTL_RESTART_WAIT_S) is paged once. fleetctl/mode_restarts.py asks for one when the fleet's mode gives
an agent another model.

REPORTS: with a Reporter (fleetctl/report.py, FLEETCTL_REPORT_DIR, off by default) every page about one agent names a file
with facts about it, one file per episode. A stalled agent's facts are asked for before it is restarted.

TEMPORARY AGENTS (rows from FLEETCTL_SESSIONS_DIR, fleetctl/registry.py) are never started or restarted. When the session
of one is clearly gone (for a gateway or a Codex driver: in two sweeps in a row), its row is marked as ended and does not
count any more. One that has not been seen yet has TEMPORARY_START_S to come up, so that its row can be written before its
session is started.

Off by default: from_env() returns None unless FLEETCTL_SUPERVISE is on, and even then a broker without
BROKER_HOST and FLEETCTL_REGISTRY_PATH owns no rows, so it spawns nothing. Settings are in docs/fleetctl.md.
"""
import abc
import collections
import hashlib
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

from fleetctl.registry import RegistryLoader, bus_names, is_watch_only
from fleetctl.runtime import FOREIGN, REAPED, ServerNotRunning, SessionError, runtime_for
from fleetctl import codex, drivers, hermes, panes, report  # noqa: F401  (codex and hermes stay reachable here for tests)
from transcript_redaction import _redact_secretish

log = logging.getLogger("eph-broker.fleetctl.supervise")

DEFAULT_PERIOD_S = 30.0
DEFAULT_BACKOFF_S = 30.0
DEFAULT_BACKOFF_MAX_S = 900.0
DEFAULT_ESCALATE_AFTER = 3
DEFAULT_DIALOG_PAGE_S = 180.0
DEFAULT_STALL_S = 0.0       # off
DEFAULT_AUTOMODE_S = 0.0    # off
DEFAULT_READY_S = 0.0       # off
DEFAULT_RESTART_WAIT_S = 300.0
WAKE_REPEAT_S = 1800.0      # at most one wake message per agent in this time; also the longest wait after a failure
WAKE_RETRY_S = 60.0         # wait after the first failed wake message; doubles
# The whole wake message. It must not start with the banner's words, or its echo in the pane would read as a new stop.
WAKE_TEXT = ("Automatic wake: your last turn was cut short because the auto-mode check could not be reached. Continue "
             "where you left off. If nothing was left to do, ignore this message.")
PANE_WAIT_S = 2.0           # how long one sweep waits for all of its pane reads together
LAUNCH_TIMEOUT_S = 60       # a run_as launcher must have returned by then
ESCALATE_RETRY_S = 300.0
TEMPORARY_START_S = 300.0   # a temporary agent that was never seen alive counts as ended after this long
LAUNCHER_STDERR_LIMIT = 65536
LAUNCHER_STDERR_TAIL = 400
_TRUE = ("1", "true", "yes", "on")
_HOSTS_BROKER = "hosts_broker"     # a row's own session server that this broker process runs inside


# One reading of a pane: the classifier's state, a digest of the lines above the prompt (None unless the stall check is
# on), and whether auto mode stopped the agent (False unless that check is on). State and digest are None when the pane
# could not be read. dead (is the active pane dead) and ready (the driver's answer) are None unless their check is on and
# got an answer.
_Reading = collections.namedtuple("_Reading", "state digest stopped dead ready", defaults=(False, None, None))


# What _restart did: REFUSED (text says why) and CALLED_OFF (by the caller's last look) touched nothing; FAILED, ENDED (the
# session is gone, but no start was seen: the next sweeps try again) and STARTED did, and text is how it ended.
REFUSED, CALLED_OFF, FAILED, ENDED, STARTED = "refused", "called off", "failed", "ended", "started"
_Outcome = collections.namedtuple("_Outcome", "step text")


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


def _is_temporary(row):
    return row.get("temporary") is True


def _never_started(row):
    """Whether the sweep only checks the row. Then its session server need not be up: a down one means it is gone."""
    return _is_temporary(row) or is_watch_only(row)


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


class _PaneRead:
    """One pane read on its own thread. The runtime's timeout is not enough to run it on the sweep thread: the reads
    would add up over the agents, and the broker cannot always kill a sudo child that is past its timeout."""

    def __init__(self, read):
        self.state, self.stale, self.done = None, False, threading.Event()
        threading.Thread(target=self._run, args=(read,), name="fleetctl-pane-read", daemon=True).start()

    def _run(self, read):
        try:
            self.state = read()
        finally:
            self.done.set()


class Supervisor:
    """The supervise sweep. `loader` has load() and `error` (RegistryLoader), `runtime` is a SessionRuntime."""

    def __init__(self, loader, runtime, escalation=None, status_path="", period=DEFAULT_PERIOD_S,
                 backoff_s=DEFAULT_BACKOFF_S, backoff_max_s=DEFAULT_BACKOFF_MAX_S,
                 escalate_after=DEFAULT_ESCALATE_AFTER, host="", notifier=None, classifier=None,
                 dialog_page_s=DEFAULT_DIALOG_PAGE_S, stall_s=DEFAULT_STALL_S, stall_restart=False, bus=None,
                 automode_s=DEFAULT_AUTOMODE_S, ready_s=DEFAULT_READY_S, reap_dead=False,
                 restart_wait_s=DEFAULT_RESTART_WAIT_S, reports=None):
        self.loader = loader
        self.reports = reports      # fleetctl.report.Reporter, or None: pages name no file
        self._reports = {}          # escalation subject -> the report.Report of its episode
        self._now_rows, self._now_sessions = {}, {}     # name -> row and name -> entry, of the sweep that runs
        self.restart_wait_s = float(restart_wait_s)
        self.restarts = None        # fleetctl.restarts.RestartLog; without one every requested restart is refused
        self.clears = None          # the ClearDriver whose clears a requested restart must not cross, or None
        self.mode_restarts = None   # fleetctl.mode_restarts.ModeRestarts, or None: a mode change restarts nobody
        self._requests = {}         # name -> (reason, {step: callback}) of a queued restart
        self._requests_lock = threading.Lock()
        self._restarting = set()    # names (re)started in the sweep that runs, whose _status is still the old one
        self._awaited = {}          # name -> {"until", "reason", "paged"}: restarted on request, not seen up again
        self.ready_s = float(ready_s)       # page when a started agent is not up after this long; 0 = never look
        self.reap_dead = bool(reap_dead)
        self.bus = bus              # fleetctl.bus.Bus, or None: nobody is ever judged stalled or sent a wake message
        self.stall_s = float(stall_s) if bus is not None and classifier is not None else 0.0    # 0 = never
        self.automode_s = float(automode_s) if bus is not None and classifier is not None else 0.0      # 0 = never
        self.stall_restart = bool(stall_restart)
        self.classifier = classifier  # fleetctl.panes.PaneClassifier, or None: panes are never read
        self.dialog_page_s = float(dialog_page_s)   # page after this long on a dialog; 0 = never
        self.notifier = notifier    # fleetctl.watchdog.Notifier, or None: readiness + watchdog pings
        self.runtime = runtime
        self.escalation = escalation or LogEscalation()
        self.status_path = status_path or ""
        self.period = float(period)
        self.backoff_s = float(backoff_s)
        self.backoff_max_s = max(float(backoff_max_s), self.backoff_s)
        self.escalate_after = int(escalate_after)
        self.host = host
        self._rows = {}             # name -> {"attempts", "next_at", "last_spawn_at", "last_error", "starting"},
                                    # and "down_since" while a watch_only row is missing
        self._sent = set()          # escalation subjects delivered and not yet cleared
        self._retry_at = {}         # escalation subject -> earliest retry after a failed send
        self._reads = {}            # name -> _PaneRead not consumed yet
        self._dialogs = {}          # name -> {"seconds", "since"}: the dialog episode it is in
        self._stalls = {}           # name -> {"digest", "active_at", "restarted", "settled"}: see _check_stall
        self._autostops = {}        # name -> {"since", "seconds", "seen_at"}: the auto-mode stop it is in
        self._wakes = {}            # name -> {"next_at", "wait"}: earliest next wake message; outlives the stop
        self._restart_reports = {}  # escalation subject -> text of a restart's report that is not delivered yet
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
        if self.stall_s > 0:
            self.bus.watch_inboxes({})

    def take_over(self, old):
        """Replace a stopped supervisor, before start(): its queued restarts and the ones it still waits for go on. So does
        the state of its rows, which holds launch_cmd back and says when an agent was started. The first sweep drops rows
        that have left the registry. What was paged is not kept, so a problem that still stands is paged again."""
        self._requests, self._requests_lock = old._requests, old._requests_lock
        self._awaited, self._restart_reports, self._rows = old._awaited, old._restart_reports, old._rows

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
        began = time.monotonic()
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
        local_rows = [r for r in rows if not self._off_server(r)]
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
            # Only the rows that need the server: with its last temporary agent gone, a server may exit. A watch_only
            # row is checked without it and has a page of its own.
            needs = row is not None and not _is_temporary(row) and not (
                is_watch_only(row) and servers[id(rt)][1] is False)
            counts[id(rt)] = counts.get(id(rt), 0) + needs
        names = set()
        sessions = {}
        self._now_rows, self._now_sessions = {row["name"]: row for row in rows}, sessions
        for row in rows:
            name = row["name"]
            names.add(name)
            rt = runtimes.get(name)
            server = servers[id(rt)] if rt is not None else None
            if self._off_server(row) or (server is not None and (
                    server[1] is True or (server[1] is False and _never_started(row)))):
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
            elif rt is None and row.get("stood_down") is not True:
                sessions[name] = dict(self._entry("error", self._rows.get(name)),
                                      last_error="no usable session runtime for this row")
            else:
                st = self._rows.get(name)
                sessions[name] = self._entry("stood_down" if row.get("stood_down") is True else "unchecked", st)
        for gone in set(self._rows) - names:             # dropped from the registry or moved to another host
            self._rows.pop(gone, None)
            for subject in ("session:", "liveness:", "ready:", "dead:"):
                self._clear(subject + gone)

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

        # Last, once every row has been checked and restarted, so a slow pane cannot hold any of that up.
        try:
            read = self._read_panes([r for r in rows if sessions[r["name"]]["state"] == "alive"
                                     and (self._has_pane(r) or self._may_reap(r) or self._starting(r)
                                          or r["name"] in self._awaited)])
            for name, pane in read.items():
                if pane.state:
                    sessions[name]["pane_state"] = pane.state
            if self.reap_dead:
                self._reap_dead(rows, sessions, read, now)
            self._page_dialogs(sessions, now)
            if self.automode_s > 0:
                self._wake_stopped(sessions, read, now)
            if self.stall_s > 0:
                # A slow launcher can hold a sweep up for a minute, so this pass needs the time it is now.
                self._check_stalls(rows, sessions, read, lambda: now + time.monotonic() - began)
            self._check_restarted(sessions, read, now)
            if self.ready_s > 0:                         # last: the checks above know such a session as alive
                self._check_ready(rows, sessions, read, now)
        except Exception as e:                           # a pane bug must not cost the sweep its status
            log.error("fleetctl supervise: the pane pass failed: %s", type(e).__name__)
        clock = lambda: now + time.monotonic() - began
        if self.mode_restarts is not None:
            try:
                self.mode_restarts.sweep(rows, sessions, clock)
            except Exception as e:                       # nor may a bug here
                log.error("fleetctl supervise: the mode change check failed: %s", type(e).__name__)
        self._serve_requests(rows, sessions, clock)

        self._status = {"updated_at": now, "host": self.host, "server": server_state,
                        "registry_error": reg_error, "sessions": sessions}
        if set(states) - {"default"}:                    # rows on their own servers: report each one
            self._status["servers"] = states
        self._restarting.clear()                         # only now: restarting() reads the new states from here on
        self._write_status()
        if self.reports is not None:
            self.reports.tidy(now)
        return self._status

    def _server_subject(self, rt):
        """The escalation subject for a session server: `server` for the configured one (as before per-row
        servers existed), `server:<socket>` for a row's own."""
        if rt is self.runtime:
            return "server"
        return "server:" + str(getattr(rt, "socket", "") or id(rt))

    def _driver(self, row):
        """The row's harness driver. A server too slow to answer counts as alive, so it never causes a second spawn."""
        return drivers.driver_for(row, self.runtime, assume_alive=True)

    def _off_server(self, row):
        """Whether the sweep handles this row without the broker's session servers."""
        return not self._driver(row).uses_session_server(row)

    def _sweep_row(self, row, now, rt=None, ended=False):
        """Check one row and start it when it is missing. `ended`: its session was just seen gone, so its driver is not
        asked (a Codex status file stays fresh for minutes after its driver has ended)."""
        name = row["name"]
        rt = self.runtime if rt is None else rt
        if row.get("stood_down") is True:
            self._rows.pop(name, None)
            for subject in ("session:", "liveness:", "ready:", "dead:"):
                self._clear(subject + name)
            return self._entry("stood_down", None)
        st = self._rows.setdefault(name, {"attempts": 0, "next_at": 0.0, "last_spawn_at": None,
                                          "last_error": "", "starting": False})
        if _is_temporary(row):
            return self._sweep_temporary(row, st, now)
        driver = self._driver(row)
        kind = driver.kind(row)
        unknown = "%s liveness unknown; not restarting" % kind
        try:
            alive = False if ended else driver.alive(row, now)
        except SessionError as e:                         # an invalid session name for this runtime
            st["last_error"] = str(e)
            self._escalate("session:" + name, "cannot check session %s: %s" % (name, e), now, state="error")
            return self._entry("error", st)
        if alive is None:
            st["last_error"] = unknown
            if name not in self._awaited:                # that one has a page of its own
                self._escalate("liveness:" + name, "cannot determine %s liveness for %s; not restarting"
                               % (kind, name), now, state="unknown")
            return self._entry("unknown", st)
        self._clear("liveness:" + name)
        if st["last_error"] == unknown:
            st["last_error"] = ""
        if alive:
            if st.pop("down_since", None) is not None:
                self._clear("session:" + name)
            if st["attempts"] and (st["last_spawn_at"] is None or now - st["last_spawn_at"] >= self.backoff_max_s):
                st.update(attempts=0, next_at=0.0, last_error="")
                self._clear("session:" + name)
            return self._entry("alive", st)
        if now < st["next_at"]:
            return self._entry("backoff", st)
        if is_watch_only(row):
            return self._note_down(name, st, now)

        before = dict(st)
        st["attempts"] += 1
        st["last_spawn_at"] = now
        st["starting"] = False
        st["next_at"] = now + self._delay(st["attempts"])
        self._restarting.add(name)
        try:
            if row.get("run_as"):
                self._spawn_as(row)
            elif not driver.uses_session_server(row):    # a service, not a session
                self._launch(row, [], row["cwd"], "launch command")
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
                           % (name, st["attempts"], getattr(e, "page_text", str(e))), now, state="spawn_failed")
            return self._entry("spawn_failed", st)
        st["last_error"] = ""
        st["starting"] = self.ready_s > 0
        self._clear("ready:" + name)                     # one page per start
        log.info("fleetctl supervise: %s was missing, spawned it (attempt %d)", name, st["attempts"])
        if st["attempts"] >= self.escalate_after:
            self._escalate("session:" + name, "session %s keeps dying: restarted %d times without staying up "
                           "for %.0fs" % (name, st["attempts"], self.backoff_max_s), now, state="spawned")
        return self._entry("spawned", st)

    def _note_down(self, name, st, now):
        """A watch_only row's session is missing: page once it has been for _down_page_s()."""
        if st.get("down_since") is None:
            st["down_since"] = now
            self._clear("session:" + name)               # an older page was about something else
        down_s = now - st["down_since"]
        if down_s >= self._down_page_s():
            self._escalate("session:" + name, "session %s is down, for %d min now. fleetctl only watches it and does not "
                           "start it: look at what does" % (name, max(1, down_s // 60)), now, state="down")
        return self._entry("down", st)

    def _sweep_temporary(self, row, st, now):
        """Check a temporary agent, and mark it as ended when it is gone. It is never started from here."""
        name = row["name"]
        if st.get("row") != row:                         # new, or another agent under the same name
            st.update(row=row, seen=False, since=now, misses=0)
        misses, st["misses"] = st["misses"], 0           # clear "not there" answers in a row
        driver = drivers.driver_for(row, self.runtime)
        try:
            # Without assume_alive: a mark is final, so it takes a clear answer.
            alive = driver.alive(row, now)
        except SessionError as e:                        # an invalid session name for this runtime
            st["last_error"] = str(e)
            return self._entry("error", st)
        if alive is None:
            return self._entry("unknown", st)
        if alive:
            st["seen"] = True
            return self._entry("alive", st)
        st["misses"] = misses + 1
        if not st["seen"] and now - st["since"] < TEMPORARY_START_S:
            return self._entry("starting", st)
        if st["misses"] < 2 and driver.kind(row) != "session":
            return self._entry("unknown", st)            # one refused connection may be a gateway that restarts
        if self.loader.end(row, now):
            log.info("fleetctl supervise: the temporary agent %s %s, marked it as ended", name,
                     "is gone" if st["seen"] else "never came up")
        return self._entry("ended", st)

    # ---- pane reads and the stuck-dialog page ----
    def _has_pane(self, row):
        """Whether the classifier can read this row's pane: its own harness only, and never a row that is not reached
        through its session (a gateway, a Codex driver row)."""
        return (self.classifier is not None and drivers.harness_of(row) == self.classifier.harness
                and self._driver(row).kind(row) == "session")

    def _pane_state(self, row):
        """The _Reading of an alive session's pane. Runs on a _PaneRead thread. Read through the row's own runtime
        (as RowRoutedRuntime does for the clear driver), never the broker's server for a row that has its own. Never
        types anything, and never logs what it read."""
        try:
            text = runtime_for(self.runtime, row).capture_styled(row["name"])
            if not text:
                return _Reading(None, None)
            above = self.classifier.above_prompt(text) if self.stall_s > 0 else None
            digest = None if above is None else hashlib.sha256(above.encode("utf-8", "replace")).hexdigest()
            stopped = self.automode_s > 0 and self.classifier.stopped(text) is True
            return _Reading(self.classifier.classify(text).state, digest, stopped)
        except Exception as e:                           # the exception's text may quote the pane: type only
            log.warning("fleetctl supervise: reading %s's pane failed: %s", row["name"], type(e).__name__)
            return _Reading(None, None)

    def _read_row(self, row, started_at):
        """Everything the sweep wants to know about one alive agent. Runs on a _PaneRead thread, so a slow pane, socket
        or health URL holds nothing up. `started_at` is None unless the agent is still starting."""
        reading = self._pane_state(row) if self._has_pane(row) else _Reading(None, None)
        try:
            if self._may_reap(row):
                facts = runtime_for(self.runtime, row).pane_facts(row["name"])
                reading = reading._replace(dead=None if facts is None else facts.dead)
            if started_at is not None:
                driver = drivers.driver_for(row, self.runtime, started_at=started_at)
                reading = reading._replace(ready=driver.ready(row, time.time()))
        except Exception as e:                           # as in _pane_state: type only
            log.warning("fleetctl supervise: checking whether %s is up failed: %s", row["name"], type(e).__name__)
        return reading

    def _read_panes(self, rows):
        """{name: _Reading} for the agents of `rows` that answered. All are read at once, and the sweep waits at most
        PANE_WAIT_S for the lot. A read that finishes after that is used by the next sweep; one still running then
        is dropped, and that agent gets no second read until it returns, so a hung one holds one thread at most."""
        names = {row["name"] for row in rows}
        for name, read in list(self._reads.items()):
            if read.done.is_set() and (read.stale or name not in names):
                del self._reads[name]
            elif name not in names or not read.done.is_set():
                read.stale = True
        started = []
        for row in rows:
            if row["name"] not in self._reads:
                started_here = self._starting(row) or row["name"] in self._awaited
                at = self._rows[row["name"]]["last_spawn_at"] if started_here else None
                self._reads[row["name"]] = _PaneRead(lambda row=row, at=at: self._read_row(row, at))
                started.append(row["name"])
        deadline = time.monotonic() + PANE_WAIT_S
        for name in started:
            if not self._reads[name].done.wait(max(0.0, deadline - time.monotonic())):
                log.warning("fleetctl supervise: reading %s's pane is slow, not waiting for it", name)
        out = {}
        for name in names:
            read = self._reads[name]
            if read.done.is_set() and not read.stale:
                out[name] = read.state
                del self._reads[name]
        return out

    # ---- did a started agent come up, and is its pane still alive ----
    def _starting(self, row):
        """Whether the agent was started from here and has not been seen ready since. Never with the check off, which a
        reload may have done after the start."""
        return self.ready_s > 0 and (self._rows.get(row["name"]) or {}).get("starting") is True

    def _may_reap(self, row):
        return self.reap_dead and self._driver(row).kind(row) == "session"

    def _check_ready(self, rows, sessions, read, now):
        """Report `starting` for a started agent until it is ready, and page once when it clearly is not after ready_s.
        No answer never pages. A service that refuses its connection right after its start is starting too; a missing
        terminal session is not, it is gone and the backoff deals with it."""
        for row in rows:
            name, entry = row["name"], sessions[row["name"]]
            if not self._starting(row):
                continue
            if entry["state"] == "alive":
                reading = read.get(name)
                ready = None if reading is None else reading.ready
            elif entry["state"] == "backoff" and self._driver(row).kind(row) != "session":
                ready = False
            else:
                continue
            st = self._rows[name]
            if ready is True:
                st["starting"] = False
                self._clear("ready:" + name)
                continue
            entry["state"] = "starting"
            waited = now - st["last_spawn_at"]
            if ready is False and waited >= self.ready_s and name not in self._awaited:
                self._escalate("ready:" + name, "started %s %d min ago but it did not come up; not restarting it for "
                               "that" % (name, max(1, waited // 60)), now)

    def _reap_dead(self, rows, sessions, read, now):
        """End every session whose panes are all dead and start it again the usual way. The runtime decides, on a fresh
        look, whether it may be ended."""
        for row in rows:
            name, subject = row["name"], "dead:" + row["name"]
            reading = read.get(name)
            if sessions[name]["state"] not in ("alive", "unknown", "unchecked", "error") or (
                    reading is not None and reading.dead is False):
                self._clear(subject)
                continue
            if reading is None or not reading.dead:
                continue
            if is_watch_only(row):
                sessions[name]["pane_dead"] = True
                self._escalate(subject, "every pane of session %s is dead, left alone: fleetctl does not start it"
                               % name, now)
                continue
            try:
                rt = runtime_for(self.runtime, row)
                # The server may exit with its last session, and only a run_as launcher may start one.
                outcome = rt.reap_dead(name, keep_last=not row.get("run_as"))
                if outcome == REAPED:
                    self._clear(subject)
                    log.warning("fleetctl supervise: ended session %s, every pane in it was dead", name)
                    sessions[name] = self._entry("unchecked", self._rows.get(name))
                    sessions[name] = self._sweep_row(row, now, rt)
                elif outcome is not None:
                    sessions[name]["pane_dead"] = True
                    self._escalate(subject, "every pane of session %s is dead, left alone: %s" % (
                        name, "this supervisor did not create it" if outcome == FOREIGN
                        else "it may be the only session on its server"), now)
            except Exception as e:                       # the next sweep finds it missing, or dead again
                log.warning("fleetctl supervise: the dead session %s was not replaced: %s", name, type(e).__name__)

    def _page_dialogs(self, sessions, now):
        """Page once per episode for a session that has shown a dialog for dialog_page_s. The page holds the name
        and the duration only: a pane can show private data. Each reading stands until the next sweep, so the time
        after an unknown one (or none) is not counted, and it does not end the episode. Any other reading does, and
        so does a session that is gone or stood down."""
        if self.dialog_page_s <= 0 or self.classifier is None:
            return
        for name in set(self._dialogs) | set(sessions):
            entry = sessions.get(name) or {}
            pane = entry.get("pane_state") or panes.UNKNOWN
            if entry.get("state") not in ("alive", "unknown", "unchecked", "error"):
                pane = None                              # no such session any more, so no dialog either
            episode = self._dialogs.get(name)
            if pane not in (panes.DIALOG, panes.UNKNOWN):
                if episode is not None:
                    del self._dialogs[name]
                    self._clear("dialog:" + name)
                continue
            if episode is None:
                if pane == panes.UNKNOWN:
                    continue
                episode = self._dialogs[name] = {"seconds": 0.0, "since": None}
            if episode["since"] is not None:
                episode["seconds"] += max(0.0, now - episode["since"])
            episode["since"] = now if pane == panes.DIALOG else None
            if pane == panes.DIALOG and episode["seconds"] >= self.dialog_page_s:
                self._escalate("dialog:" + name, "PROMPT stuck: %s (%d min)"
                               % (name, max(1, episode["seconds"] // 60)), now, prefix="")

    # ---- the auto-mode wake message ----
    def _wake_stopped(self, sessions, read, now):
        """Send WAKE_TEXT to every session that auto mode has stopped for automode_s. Time is counted as in
        _page_dialogs: an unknown or missing reading neither ends the stop nor counts. Any other reading without the
        banner ends it, and so does a session that is gone or stood down."""
        for known in (self._autostops, self._wakes):
            for name in set(known) - set(sessions):
                del known[name]
        due = []
        for name, entry in sessions.items():
            reading = read.get(name)
            readable = reading is not None and reading.state not in (None, panes.UNKNOWN)
            if entry["state"] not in ("alive", "unknown", "unchecked", "error") or (readable and not reading.stopped):
                self._autostops.pop(name, None)
                continue
            stop = self._autostops.get(name)
            if stop is None:
                if not readable:
                    continue
                stop = self._autostops[name] = {"since": now, "seconds": 0.0, "seen_at": None}
            if stop["seen_at"] is not None:
                stop["seconds"] += max(0.0, now - stop["seen_at"])
            stop["seen_at"] = now if readable else None
            entry["automode_stop_since"] = stop["since"]
            if (readable and stop["seconds"] >= self.automode_s
                    and now >= self._wakes.get(name, {}).get("next_at", 0)):
                due.append(name)
        for name in due:
            if not self._wake(name, now):
                break                                    # a hanging bus may cost a sweep one timeout, not one per agent

    def _wake(self, name, now):
        """Send one wake message and set when the next may go out. True when it was sent."""
        try:
            sent = self.bus.send_dm(name, WAKE_TEXT) is True
        except Exception as e:
            log.warning("fleetctl supervise: the wake message to %s raised: %s", name, type(e).__name__)
            sent = False
        if sent:
            self._wakes[name] = {"next_at": now + WAKE_REPEAT_S, "wait": 0.0}
            log.info("fleetctl supervise: auto mode stopped %s, sent it a wake message", name)
            return True
        wait = min(self._wakes.get(name, {}).get("wait", 0.0) * 2 or WAKE_RETRY_S, WAKE_REPEAT_S)
        self._wakes[name] = {"next_at": now + wait, "wait": wait}
        log.warning("fleetctl supervise: the wake message to %s was not delivered, next try in %.0fs", name, wait)
        return False

    # ---- the stalled-session check ----
    def _check_stalls(self, rows, sessions, read, clock):
        """Judge every session whose pane the classifier can read. `clock` gives the current time."""
        self._send_restart_reports(clock())
        watched = {r["name"]: r for r in rows if self._has_pane(r) and r.get("stood_down") is not True}
        self.bus.watch_inboxes({name: shlex.split(row["inbox_cmd"]) if "inbox_cmd" in row else row.get("bot_env")
                                for name, row in watched.items()})
        for name in set(self._stalls) - set(watched):
            self._end_stall(name)
        at = clock()                                     # after every pane read, before any restart below
        for name, row in watched.items():
            try:
                self._check_stall(row, sessions, read.get(name), at, clock)
            except Exception as e:                       # one agent's failure must not cost the others
                log.error("fleetctl supervise: the stall check of %s failed: %s", name, type(e).__name__)

    def _check_stall(self, row, sessions, reading, at, clock):
        """Stalled: idle, and nothing has happened since a DM arrived more than stall_s ago. Activity is stamped with
        the time it was noticed, never earlier, so an agent that answered between two sweeps is not taken for one
        that did not. After a restart, activity alone does not end the episode, since a booting agent is busy too:
        only activity after a DM that arrived once the new session had been seen idle and unchanged does."""
        name = row["name"]
        st = self._stalls.get(name)
        if sessions[name]["state"] not in ("alive", "unknown", "unchecked", "error"):
            if st is not None and not st["restarted"]:
                self._end_stall(name)                    # the session it was about is gone
            return
        if sessions[name]["state"] != "alive" or reading is None or reading.state is None:
            return
        if st is None:
            st = self._stalls[name] = {"digest": None, "active_at": None, "restarted": False, "settled": False}
        if reading.state == panes.BUSY or reading.digest not in (None, st["digest"]):
            if st["restarted"] and st["settled"]:
                waited = self.bus.waiting_dm(name, st["active_at"])
                reacted = bool(waited) and waited <= at
            else:
                reacted = not st["restarted"]
            if reacted:
                self._end_stall(name)
                st = self._stalls[name] = dict(st, restarted=False, settled=False)
            st["active_at"] = at
            if reading.digest is not None:
                st["digest"] = reading.digest
            return
        if reading.state != panes.IDLE or reading.digest is None:
            return
        st["settled"] = True
        waited = self.bus.waiting_dm(name, st["active_at"])
        if not waited or at - waited <= self.stall_s:    # None: the bus cannot tell
            return
        waiting = "%s (%d min)" % (name, max(1, (at - waited) // 60))
        if st["restarted"]:
            self._escalate("stall-again:" + name, "STALLED again after a restart: %s, not restarting it again"
                           % waiting, at, prefix="", episode="stall:" + name)
        elif self.stall_restart:
            self._restart_stalled(row, st, sessions, waiting, clock)
        else:
            self._escalate("stall:" + name, "STALLED: " + waiting, at, prefix="")

    def _restart_stalled(self, row, st, sessions, waiting, clock):
        """Restart a stalled agent (_restart), at most once per episode. A refusal is paged. The rule is checked again on
        a fresh pane read right before; if it no longer holds, or cannot be told, nothing happens this sweep."""
        name, subject = row["name"], "stall:" + row["name"]
        facts = self._report(subject, clock())           # first, to be ahead of the restart, which does not wait for it

        def still_stalled():
            # On its own thread and kept in _reads until it returns, like every other pane read.
            read = self._reads[name] = _PaneRead(lambda: self._pane_state(row))
            if not read.done.wait(PANE_WAIT_S):
                return False
            del self._reads[name]
            waited = self.bus.waiting_dm(name, st["active_at"])
            if read.state != _Reading(panes.IDLE, st["digest"]) or not waited or clock() - waited <= self.stall_s:
                return False
            st.update(restarted=True, settled=False)     # first, so no failure after this can lead to a second one
            return True

        if name in self._autostops:                      # the message left waiting may be our own wake message
            outcome = _Outcome(REFUSED, "auto mode stopped it")
        else:
            outcome = self._restart(row, sessions, clock, still_stalled)
        if outcome.step == CALLED_OFF:
            if facts is not None and not facts.kept:     # no page, so no file
                facts.drop()
                del self._reports[subject]
            return
        if facts is not None:
            facts.keep()
        if outcome.step == REFUSED:
            self._escalate(subject, "STALLED: %s, not restarted: %s" % (waiting, outcome.text), clock(), prefix="")
            return
        st.update(digest=None, active_at=clock())
        self._clear(subject, over=False)
        self._restart_reports["stall-restart:" + name] = "STALLED: %s, %s%s" % (
            waiting, outcome.text, self._facts_note(subject, clock()))
        self._send_restart_reports(clock())

    def _send_restart_reports(self, now):
        """A restart's report is kept until it is delivered, whatever the agent does next. Its text already names the file
        with the facts."""
        for subject, text in list(self._restart_reports.items()):
            self._escalate(subject, text, now, prefix="", episode="")
            if subject in self._sent:
                del self._restart_reports[subject]
                self._clear(subject)

    # ---- restarting an agent that runs ----
    def _restart(self, row, sessions, clock, go):
        """The one way to restart a running agent, on the sweep thread. Refused when ending its session could take down a
        server this process must not start, and in backoff. `go()` is the caller's last look, right before anything is
        touched: False calls it off. Then the session is ended and started through _sweep_row, or the row's restart_cmd
        is run. Returns an _Outcome."""
        name, rt = row["name"], None
        if _is_temporary(row):
            return _Outcome(REFUSED, "a temporary agent is never restarted")
        if "restart_cmd" not in row:
            if is_watch_only(row):                       # ended, it would stay away
                return _Outcome(REFUSED, "fleetctl does not start it, and its row has no restart_cmd")
            rt = runtime_for(self.runtime, row)
            refused = self._cannot_end(row, rt)
            if refused:
                return _Outcome(REFUSED, refused)
        if clock() < (self._rows.get(name) or {}).get("next_at", 0):
            return _Outcome(REFUSED, "still in restart backoff")
        self._restarting.add(name)
        if not go():
            return _Outcome(CALLED_OFF, "")
        if rt is None:
            return self._run_restart_cmd(row, sessions, clock)
        outcome = _Outcome(FAILED, "restart failed, the session could not be ended")
        try:
            if rt.kill(name):
                outcome = _Outcome(ENDED, "ended the session, but it has not started again yet")
                sessions[name] = self._entry("unchecked", self._rows.get(name))
                ended = rt.session_state(name) is False
                sessions[name] = self._sweep_row(row, clock(), rt, ended=ended)
                if sessions[name]["state"] == "spawned":
                    outcome = _Outcome(STARTED, "restarted")
        except Exception as e:                           # the next sweep finds it missing and carries on
            log.warning("fleetctl supervise: restarting %s failed: %s", name, type(e).__name__)
        return outcome

    def _cannot_end(self, row, rt):
        """Why this process must not end the row's session, or ""."""
        if self._driver(row).kind(row) != "session" and (row.get("harness") == "hermes" or "tmux_cmd" not in row):
            return "it has no session fleetctl can end, and its row has no restart_cmd"
        if row.get("run_as"):                            # its launcher starts its own account's server
            path, own = (getattr(r, "socket_path", None) for r in (rt, self.runtime))
            same = path is not None and own is not None and os.path.realpath(path()) == os.path.realpath(own())
            if rt is self.runtime or same or rt.hosts_current_process():
                return "its row leads to the broker's own session server"
            return ""
        count = rt.session_count()
        return "it may be the only session on its server" if count is None or count < 2 else ""

    def _run_restart_cmd(self, row, sessions, clock):
        """Run the row's restart_cmd. It counts as a start, and launch_cmd is held back for restart_wait_s, or the next
        sweep could start a second copy of an agent that is still coming up."""
        name, error = row["name"], ""
        try:
            prefix = ["sudo", "-n", "-u", row["run_as"], "--"] if row.get("run_as") else []
            self._launch(row, prefix, "/" if prefix else row["cwd"], "restart command", key="restart_cmd")
        except SessionError as e:
            error = str(e)
            log.warning("fleetctl supervise: restarting %s failed: %s", name, error)
        st, now = self._rows[name], clock()
        st["attempts"] += 1
        st.update(last_spawn_at=now, next_at=now + max(self._delay(st["attempts"]), self.restart_wait_s),
                  last_error=error, starting=self.ready_s > 0 and not error)
        st.pop("down_since", None)                       # it has until next_at to come up
        self._clear("ready:" + name)
        sessions[name] = self._entry("spawn_failed" if error else "spawned", st)
        return _Outcome(FAILED, "its restart command failed") if error else _Outcome(STARTED, "restarted")

    # ---- restarts on request ----
    def request_restart(self, name, reason, refused=None, failed=None, alone=False, started=None, ended=None):
        """Queue a restart of the agent `name` for the sweep thread, from any thread. `reason` is a few fixed words for
        the log and a page. `refused(why)` is called when nothing was touched, `failed(why)` when the restart was tried
        and failed, which is paged too, `started(text)` when the agent was started again, before it is known to be up, and
        `ended(why)` when its session was ended but no start was seen, which later sweeps try again. They run on the sweep
        thread and must return at once. False when one is already queued for that agent, or with `alone` for any agent:
        then it is sure to be the next one served."""
        with self._requests_lock:
            if name in self._requests or (alone and self._requests):
                return False
            self._requests[name] = (reason, {REFUSED: refused, FAILED: failed, STARTED: started, ENDED: ended})
        return True

    def coming_up(self, name):
        """Whether the agent was restarted on request and has not been seen up again. Sweep thread only."""
        return name in self._awaited

    def restarting(self, name):
        """Whether a restart of the agent is queued or under way, or it was started and is not known to be up. From any
        thread."""
        # In the order in which the sweep thread hands a name on, so that it can't slip through between two looks.
        if name in self._requests or name in self._restarting or name in self._awaited:
            return True
        return (self._status.get("sessions", {}).get(name) or {}).get("state") in ("spawned", "starting")

    def page_once(self, subject, text, now):
        """Page `text` unless `subject` has been paged since the last page_over(). True once it is delivered. Sweep thread
        only."""
        self._escalate(subject, text, now, prefix="")
        return subject in self._sent

    def page_over(self, subject):
        self._clear(subject)

    def _serve_requests(self, rows, sessions, clock):
        """Carry out the queued restarts. At most one agent is touched per sweep, so that slow launchers cannot add up;
        the others wait for the next one."""
        by_name = {row["name"]: row for row in rows}
        with self._requests_lock:
            queued = list(self._requests.items())
        for name, (reason, callbacks) in queued:
            try:
                outcome = self._serve_request(name, by_name.get(name), sessions, clock)
            except Exception as e:                       # one request's bug must not cost the sweep its status
                log.exception("fleetctl supervise: the restart of %s (%s) failed: %s", name, reason, e)
                outcome = _Outcome(REFUSED, "internal error (%s)" % type(e).__name__)
            with self._requests_lock:
                self._requests.pop(name, None)
            log.info("fleetctl supervise: restart of %s (%s): %s: %s", name, reason, outcome.step, outcome.text)
            tell = callbacks.get(outcome.step)
            if tell is not None:
                try:
                    tell(outcome.text)
                except Exception as e:
                    log.warning("fleetctl supervise: telling %s of the outcome failed: %s", name, type(e).__name__)
            if outcome.step == REFUSED:
                continue
            if outcome.step in (STARTED, ENDED):
                self._awaited[name] = {"until": clock() + self.restart_wait_s, "reason": reason, "paged": False}
            else:
                self._restart_reports["restart:" + name] = "RESTART: %s (%s), %s%s" % (
                    name, reason, outcome.text, self._facts_note("restart:" + name, clock()))
            break
        self._send_restart_reports(clock())

    def _serve_request(self, name, row, sessions, clock):
        if row is None:
            return _Outcome(REFUSED, "not a session on this host")
        if row.get("stood_down") is True:
            return _Outcome(REFUSED, "the session is stood down")
        if self.restarts is None:                        # no limits to keep: fail closed
            return _Outcome(REFUSED, "restarts on request are not set up")
        state = sessions[name]["state"]
        # A command can also help an agent that no longer answers; ending a session needs a clear "it is there".
        if state not in ("alive", "starting") and not (state == "unknown" and "restart_cmd" in row):
            return _Outcome(REFUSED, "it can't be restarted while its state is " + state)
        if self.clears is not None and not self.clears.hold(name):
            return _Outcome(REFUSED, "a clear or compact for this session is running")

        def go():
            if not self.restarts.add(name, clock()):
                return False
            # An older crash loop is not this restart's: left standing, its count and page would hide that this one failed.
            self._rows[name]["attempts"] = 0
            self._clear("session:" + name)
            return True

        try:
            over = self.restarts.refusal(name, clock())
            if over:
                return _Outcome(REFUSED, over)
            outcome = self._restart(row, sessions, clock, go)
        finally:
            if self.clears is not None:
                self.clears.release(name)
        if outcome.step == CALLED_OFF:
            return _Outcome(REFUSED, "the record of restarts can't be saved")
        return outcome

    def _check_restarted(self, sessions, read, now):
        """Page once for an agent restarted on request that is not up again in time. Alive is not enough while its driver
        says it did not come up. When the driver cannot tell, alive counts once the time is over."""
        for name, wait in list(self._awaited.items()):
            state = (sessions.get(name) or {}).get("state", "stood_down")
            ready = read[name].ready if name in read else None
            late = now >= wait["until"]
            if state == "stood_down" or (state == "alive" and (ready is True or (late and ready is None))):
                del self._awaited[name]
            elif late and not wait["paged"]:
                wait["paged"] = True
                if "session:" + name not in self._sent:  # a start that failed, or kept failing, has been paged
                    self._restart_reports["restart:" + name] = "RESTART: %s (%s), not up again after %d min%s" % (
                        name, wait["reason"], max(1, self.restart_wait_s // 60),
                        self._facts_note("restart:" + name, now))

    def _end_stall(self, name):
        self._stalls.pop(name, None)
        self._clear("stall:" + name)
        self._clear("stall-again:" + name)

    def _spawn_as(self, row):
        # The launcher creates its own tmux session (or starts a service) and returns.
        # Not row["cwd"]: Popen would chdir there as this account, before sudo, and the agent's folder may be
        # private to the agent. The launcher sets the session's directory itself.
        self._launch(row, ["sudo", "-n", "-u", row["run_as"], "--"], "/", "account launcher")

    @staticmethod
    def _launch(row, prefix, cwd, what, key="launch_cmd", env=None):
        """Run the row's launch_cmd (or the command in `key`), which must return within LAUNCH_TIMEOUT_S. It is argv
        syntax, not shell syntax. `what` names it in the error. `env` is its whole environment, by default ours and
        the row's."""
        try:
            argv = prefix + shlex.split(row[key])
            env = dict(os.environ, **(row.get("env") or {})) if env is None else env
            raw, overflow = bytearray(), False
            with subprocess.Popen(argv, cwd=cwd, env=env, shell=False,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as proc:
                deadline = time.monotonic() + LAUNCH_TIMEOUT_S
                try:
                    # Drain while waiting, without unbounded communicate() buffering or a reader thread
                    # left behind when a descendant inherits stderr. No raw diagnostics go to disk.
                    with selectors.DefaultSelector() as selector:
                        selector.register(proc.stderr, selectors.EVENT_READ)
                        while selector.get_map():
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                raise subprocess.TimeoutExpired(argv, LAUNCH_TIMEOUT_S)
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
            raise SessionError("%s failed or timed out; outcome may be indeterminate" % what)
        if returncode != 0:
            raise _LauncherError("%s exited %s" % (what, returncode), _launcher_stderr(raw, overflow))

    def _delay(self, attempts):
        """min(backoff_s * 2**(attempts-1), backoff_max_s), saturating before the power so a huge count can't
        overflow."""
        if self.backoff_s <= 0 or attempts <= 1:
            return min(self.backoff_s, self.backoff_max_s)
        if attempts - 1 >= math.log2(self.backoff_max_s / self.backoff_s):
            return self.backoff_max_s
        return self.backoff_s * 2 ** (attempts - 1)

    def _down_page_s(self):
        """How long a watch_only session may be down before it is paged: the time from the first to the escalate_after-th
        start of a row that keeps dying, so both are paged about equally fast."""
        total, waits = 0.0, max(0, self.escalate_after - 1)
        for k in range(1, waits + 1):
            delay = self._delay(k)
            if delay == self._delay(k + 1):              # it no longer grows, so a huge setting needs no long loop
                return total + delay * (waits - k + 1)
            total += delay
        return total

    @staticmethod
    def _entry(state, st):
        st = st or {}
        return {"state": state, "attempts": st.get("attempts", 0), "next_retry_at": st.get("next_at") or None,
                "last_spawn_at": st.get("last_spawn_at"), "last_error": st.get("last_error", "")}

    # ---- escalation: once per subject until it clears ----
    def _escalate(self, subject, text, now, prefix=None, episode=None, state=None):
        """`episode` is the subject whose report the page names, by default its own ("": none). `state` is the agent's, when
        the sweep has not noted it yet."""
        if subject in self._sent or now < self._retry_at.get(subject, 0):
            return
        if prefix is None:
            prefix = "fleetctl supervise%s: " % (" on " + self.host if self.host else "")
        text += self._facts_note(subject if episode is None else episode, now, state)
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

    def _clear(self, subject, over=True):
        """`over=False` lets the subject be paged again as part of the same episode, with the same report."""
        self._sent.discard(subject)
        self._retry_at.pop(subject, None)
        if over:
            self._reports.pop(subject, None)

    def _report(self, subject, now, state=None):
        """The report of this subject's episode, begun now when there is none, or None. The caller keeps or drops it."""
        kind, _, name = subject.partition(":")
        if self.reports is None or kind not in report.REASONS:
            return None
        made = self._reports.get(subject)
        if made is not None and made.kept:
            return made
        row, entry, st = self._now_rows.get(name), self._now_sessions.get(name) or {}, self._rows.get(name) or {}
        read_pane = None
        if row is not None and (self._driver(row).kind(row) == "session"
                                or (row.get("harness") != "hermes" and "tmux_cmd" in row)):
            read_pane = lambda: runtime_for(self.runtime, row).pane_facts(name)
        made = self.reports.begin(name, kind, {
            "state": state or entry.get("state"), "pane_state": entry.get("pane_state"),
            "attempts": st.get("attempts", 0), "last_spawn_at": st.get("last_spawn_at"),
            "next_retry_at": st.get("next_at") or None}, read_pane, now)
        if made is not None:
            self._reports[subject] = made
        return made

    def _facts_note(self, subject, now, state=None):
        """The end of a page: the name of the file with the facts, or "" when there is none."""
        made = self._report(subject, now, state)
        if made is None:
            return ""
        made.keep()
        return "; facts: " + made.file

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
    """{bus name: registry name} for every row, any host. A recipient may live on another host."""
    return bus_names()


def _escalation_names(to):
    """What the escalation bus may send to: every registry name plus the configured recipient. The
    recipient stays reachable when the registry is missing or unreadable, so the alert about that failure (and
    every other one) still goes out. Send-only: this list never admits a sender."""
    try:
        names = _all_registry_names()
    except Exception as e:                           # missing, unreadable or malformed registry
        log.warning("fleetctl supervise: registry names unavailable (%s), escalating to %s only", e, to)
        names = {}
    if to not in (name.strip().lower() for name in names.values()):
        names[to] = to
    return names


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


def _agent_bus(keys, bus_factory=None):
    """The bus that watches the agents' inboxes for the stall check and sends the wake messages, or None (logged with
    `keys`, the settings that need it) when none is configured. Its own instance, never start()ed: it reads arrival
    times and admits nobody's messages."""
    if bus_factory is None:
        from fleetctl import bus as _bus
        bus_factory = _bus.from_env
    bus = bus_factory(_all_registry_names)
    if bus is None:
        log.error("fleetctl config: %s set but no bus is configured (FLEETCTL_BUS), so it has no effect",
                  " and ".join(keys))
    return bus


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
    status_path = os.environ.get("FLEETCTL_SUPERVISE_STATUS_PATH", "").strip()
    dialog_page_s = _num("FLEETCTL_SUPERVISE_DIALOG_PAGE_S", DEFAULT_DIALOG_PAGE_S, 0)
    stall_s = _num("FLEETCTL_SUPERVISE_STALL_S", DEFAULT_STALL_S, 0)
    automode_s = _num("FLEETCTL_SUPERVISE_AUTOMODE_S", DEFAULT_AUTOMODE_S, 0)
    need_bus = [key for key, value in (("FLEETCTL_SUPERVISE_STALL_S", stall_s),
                                       ("FLEETCTL_SUPERVISE_AUTOMODE_S", automode_s)) if value > 0]
    classifier = None
    if status_path or dialog_page_s > 0 or need_bus:        # nothing else needs the panes
        try:
            classifier = panes.classifier_from_env()
        except ValueError as e:
            log.error("%s; no pane_state in the supervise status, no pages for stuck dialogs or stalled sessions and "
                      "no wake messages", e)
    return Supervisor(RegistryLoader(), runtime,
                      escalation=escalation or escalation_from_env(),
                      status_path=status_path,
                      period=period,
                      backoff_s=backoff_s,
                      backoff_max_s=_num("FLEETCTL_SUPERVISE_BACKOFF_MAX_S", DEFAULT_BACKOFF_MAX_S, 0),
                      escalate_after=_num("FLEETCTL_SUPERVISE_ESCALATE_AFTER", DEFAULT_ESCALATE_AFTER, 1, int),
                      host=os.environ.get("BROKER_HOST", "").strip(), notifier=notifier, classifier=classifier,
                      dialog_page_s=dialog_page_s, stall_s=stall_s,
                      stall_restart=os.environ.get("FLEETCTL_SUPERVISE_STALL_RESTART", "").strip().lower() in _TRUE,
                      automode_s=automode_s, ready_s=_num("FLEETCTL_SUPERVISE_READY_S", DEFAULT_READY_S, 0),
                      reap_dead=os.environ.get("FLEETCTL_SUPERVISE_REAP_DEAD", "").strip().lower() in _TRUE,
                      restart_wait_s=_num("FLEETCTL_RESTART_WAIT_S", DEFAULT_RESTART_WAIT_S, 1),
                      bus=_agent_bus(need_bus) if need_bus and classifier is not None else None,
                      reports=report.from_env())


def start_from_env():
    """Build and start the supervisor when enabled. Returns it, or None (off, or misconfigured)."""
    sup = from_env()
    if sup is not None:
        sup.start()
        log.info("fleetctl supervise loop started (period %.0fs)", sup.period)
    return sup

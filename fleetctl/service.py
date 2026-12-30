"""fleetctl/service.py: start and stop the control plane's parts, inside the broker or as a process of their own.

FLEETCTL_ROLE says which process runs the supervise loop, the clear driver, the context watcher, the heartbeat, the
usage ratchet and the metrics: `embedded` (the default) is the broker, `separate` is `python3 -m fleetctl serve`, so
that restarting the broker leaves them alone. The other process refuses, and an unknown value makes both refuse.

Two control planes on one box would start the same agent twice and type into the same pane, so whoever runs the parts
holds a lock file in FLEETCTL_STATE_DIR until it exits. The kernel drops the lock with the process, so a crash leaves
nothing to clean up. A broker that can't have the lock still serves tickets, without the parts.

serve() answers `GET /health`, `GET /fleetctl/status` and, to requests signed with the fleet key (fleetctl/fleet_api.py, off
by default), `GET /fleet/v1/status`, the actions of fleetctl/api_actions.py and their outcomes, and nothing else. It
loads the site config but starts nothing of the ticket side. Signals only queue work for the main thread:
SIGHUP reads the site config again, builds new parts and swaps them in when all of them are valid; SIGTERM and SIGINT
stop. While no supervise loop runs, the main thread sends the systemd readiness and watchdog pings (fleetctl/watchdog.py)
instead of it. Settings are in docs/fleetctl.md.
"""
import collections
import fcntl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
import queue
import re
import signal
import threading

import site_env
from fleetctl import (api_actions, bus, clear, context, fleet_api, heartbeat_sender, metrics, mode_restarts, panes,
                      ratchet, registry, report, restarts, status, supervise, watchdog)

log = logging.getLogger("eph-broker.fleetctl.service")

EMBEDDED, SEPARATE = "embedded", "separate"
LOOPBACK = "127.0.0.1"
DEFAULT_PORT = 8788
DEFAULT_STATE_DIR = "~/.local/state/fleetctl"
LOCK_NAME = "control-plane.lock"
REPORT_PERIOD_S = 30.0      # longest wait between two watchdog pings of a `serve` without a supervisor

# In start order. The first STATUS_PARTS are the arguments of fleetctl/status.py. None for a part that does not run.
Parts = collections.namedtuple("Parts", "supervisor clear context heartbeat ratchet metrics", defaults=(None,) * 3)
STATUS_PARTS = 3
OFF = Parts(None, None, None)
MODULES = Parts(supervise, clear, context, heartbeat_sender, ratchet, metrics)
NAMES = Parts("supervise", "clear", "context", "heartbeat", "ratchet", "metrics")


class LockHeld(ValueError):
    """Another control plane holds the lock file."""


# ---- the parts ----
def start_all():
    """Build and start every part that is turned on. Returns them as Parts."""
    supervisor = supervise.start_from_env()
    driver = clear.start_from_env()
    restarts.connect(supervisor, driver, state_dir())
    mode_restarts.connect(supervisor, state_dir())
    watcher = context.start_from_env(driver)
    report.connect(supervisor, watcher)
    return Parts(supervisor, driver, watcher, heartbeat_sender.start_from_env(driver, supervisor, state_dir()),
                 ratchet.start_from_env(state_dir()), metrics.start_from_env(supervisor, watcher))


def stop_all(parts):
    """Stop the parts, last started first. One that fails to stop does not keep the others running."""
    for name, part in reversed(list(zip(NAMES, parts))):
        if part is None:
            continue
        try:
            part.stop()
        except Exception:
            log.exception("fleetctl service: stopping %s failed", name)


def _any_enabled():
    return any(module.enabled() for module in MODULES)


# ---- role and lock ----
def role():
    value = os.environ.get("FLEETCTL_ROLE", "").strip().lower() or EMBEDDED
    if value not in (EMBEDDED, SEPARATE):
        raise ValueError("FLEETCTL_ROLE=%r is not %s or %s" % (value, EMBEDDED, SEPARATE))
    return value


def state_dir():
    return os.path.expanduser(os.environ.get("FLEETCTL_STATE_DIR", "").strip() or DEFAULT_STATE_DIR)


def take_lock():
    """Take the control plane's lock and return its file descriptor; closing it or exiting frees the lock. Raises
    LockHeld, or ValueError / OSError when the state folder can't be used."""
    folder = state_dir()
    if not os.path.isabs(folder):       # relative to each process's own folder, so it would not be one lock
        raise ValueError("FLEETCTL_STATE_DIR=%r is not an absolute path" % folder)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    path = os.path.join(folder, LOCK_NAME)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)       # not inherited by the commands the parts run
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.ftruncate(fd, 0)
        os.write(fd, b"%d\n" % os.getpid())
    except BlockingIOError:
        pid = os.read(fd, 32).decode("ascii", "replace").strip()
        os.close(fd)
        raise LockHeld("another fleetctl control plane is running on this box (pid %s holds %s)" % (pid or "?", path))
    except BaseException:
        os.close(fd)
        raise
    return fd


def start_embedded():
    """The broker's start: Parts, all None when the role is `separate` or the lock can't be had. Never raises for
    those, because tickets must go on without the control plane."""
    try:
        if role() == SEPARATE:
            log.info("fleetctl service: FLEETCTL_ROLE=separate, this broker starts no fleetctl part")
            return OFF
        if _any_enabled():
            take_lock()                 # held until this process exits
    except (ValueError, OSError) as e:
        if isinstance(e, ValueError) or os.environ.get("FLEETCTL_STATE_DIR", "").strip():
            log.error("fleetctl service: %s, this broker starts no fleetctl part", e)
            return OFF
        # An install from before the lock existed may have no writable home. It keeps working as it did.
        log.warning("fleetctl service: no lock against a second control plane (%s), set FLEETCTL_STATE_DIR", e)
    return start_all()


# ---- reload ----
def _build():
    """New Parts from the current settings, not started. Raises ValueError naming everything that is wrong."""
    problems = [] if role() == SEPARATE else ["FLEETCTL_ROLE is no longer separate (restart to change the role)"]
    supervisor, driver = supervise.from_env(), clear.from_env()
    parts = Parts(supervisor, driver, context.from_env(driver), heartbeat_sender.from_env(driver), ratchet.from_env(),
                  metrics.from_env())
    for name, module, part in zip(NAMES, MODULES, parts):
        if part is None:
            if module.enabled():
                problems.append("%s is turned on but its settings are not valid" % name)
            continue
        if part in (parts.ratchet, parts.metrics):      # they read no registry
            continue
        # A new part has no last good copy to fall back on, so a file that can't be read now must not replace one.
        part.loader.load()
        if part.loader.error:
            problems.append("%s can't read the registry (%s)" % (name, part.loader.error))
    if parts.context is not None:
        parts.context.floors.load()
        if parts.context.floors.error:
            problems.append("context can't read the floors file (%s)" % parts.context.floors.error)
    if any(parts):                      # both of these only log an error and leave a part with less to do
        if os.environ.get("FLEETCTL_BUS", "").strip() and bus.from_env(list) is None:
            problems.append("the FLEETCTL_BUS settings are not valid")
        try:
            panes.classifier_from_env()
        except ValueError as e:
            problems.append(str(e))
    if problems:
        raise ValueError("; ".join(problems))
    return parts


def _set_environ(wanted):
    """Make os.environ equal `wanted`, touching only what differs: running parts read it at any time."""
    for key, value in wanted.items():
        if os.environ.get(key) != value:
            os.environ[key] = value
    for key in set(os.environ) - set(wanted):
        del os.environ[key]


def _config_files():
    return [path for path in (site_env.BROKER_CONFIG, site_env.SITE_ENV) if os.path.exists(path)]


class Service:
    """The parts of a `serve` process. `environ` is the environment from before the site config was loaded into it, so
    a reload can tell a setting that was removed from the file from one the service manager set."""

    def __init__(self, environ):
        self.environ = dict(environ)
        self.files = _config_files()
        self.folder = state_dir()       # the one serve() takes the lock in; a reload does not change it
        self.parts = OFF
        self.states = {}                # part name -> "on", "off" or "refused"
        self.last_reload_ok = None
        self.notifier = None            # fleetctl.watchdog.Notifier while no supervisor runs to report instead
        self._ready_sent = False
        self.stopping = False
        self.reloading = False
        self.signals = queue.SimpleQueue()      # its put() is safe inside a signal handler
        self.api_key = fleet_api.key_from_env()
        self.api_seen = fleet_api.SeenNonces()
        # The agents and commands the parts start inherit this environment, and they have no business with the key, not even
        # with one that was refused.
        self.api_key_env = os.environ.get("FLEETCTL_API_KEY_ENV", "").strip()
        self._drop_key(os.environ)
        self._drop_key(self.environ)
        # One for the life of the process: it knows which requests are under way.
        self.actions = api_actions.Actions(self.folder, self.api_key_env, lambda: self.parts)

    def _drop_key(self, environ):
        environ.pop(self.api_key_env, None)

    def start(self):
        self._show(start_all())
        if not _any_enabled():
            log.info("fleetctl service: no part is turned on, staying up idle")

    def _show(self, parts):
        self.states = {name: "on" if part is not None else "refused" if module.enabled() else "off"
                       for name, module, part in zip(NAMES, MODULES, parts)}
        self.parts = parts
        self.actions.allowed = api_actions.allowed_from_env()
        # Next to a supervisor only its sweep thread reports, so that a hung sweep is noticed.
        self.notifier = watchdog.from_env() if parts.supervisor is None else None
        self._ready_sent = False

    # ---- signals ----
    def on_signal(self, signum, _frame):
        if signum != signal.SIGHUP:
            self.stopping = True
        self.signals.put(signum)

    def run(self):
        """Handle signals until one says stop. Without a supervisor, also tell the service manager this is up."""
        while not self.stopping:
            try:
                signum = self.signals.get(timeout=self._report())
            except queue.Empty:
                continue
            if signum == signal.SIGHUP and not self.stopping:
                self.reloading = True
                try:
                    self.reload()
                finally:
                    self.reloading = False

    def _report(self):
        """Readiness once and a watchdog ping, when that is this thread's job. Returns the seconds until the next one,
        or None for never."""
        if self.notifier is None:
            return None
        if not self._ready_sent:
            self._ready_sent = self.notifier.ready() is True
        self.notifier.ping()
        limit = self.notifier.watchdog_s
        return min(REPORT_PERIOD_S, limit / 3) if limit else REPORT_PERIOD_S

    def reload(self):
        """Build new parts from the site config as it is now and swap them in, or keep the old ones and log why."""
        before = dict(os.environ)
        for part in self.parts:
            if part not in (None, self.parts.ratchet, self.parts.metrics):
                part.loader.pin()      # a sweep during the build must not see the new registry path or host
        try:
            missing = [path for path in self.files if not os.path.exists(path)]
            if missing:                 # it would read as "no settings" and turn everything off
                raise ValueError("%s is gone" % ", ".join(missing))
            wanted = dict(self.environ)
            site_env.load_settings(site_env.with_saved(site_env.read_config(), site_env.SAVED.load()), wanted)
            site_env.load(site_env.SITE_ENV, wanted)
            self._drop_key(wanted)
            _set_environ(wanted)
            new = _build()
        except Exception as e:          # whatever it is, the running parts are better than none
            _set_environ(before)
            self.last_reload_ok = False
            log.error("fleetctl reload: refused, the old parts keep running: %s: %s", type(e).__name__, e)
            return
        old = self.parts
        if not self._end(old):
            return
        if new.clear is not None and old.clear is not None:
            new.clear.take_over(old.clear)
        if new.supervisor is not None and old.supervisor is not None:
            new.supervisor.take_over(old.supervisor)
        restarts.connect(new.supervisor, new.clear, self.folder)
        mode_restarts.connect(new.supervisor, self.folder, old.supervisor)
        report.connect(new.supervisor, new.context)
        heartbeat_sender.connect(new.heartbeat, new.supervisor, self.folder, old.heartbeat)
        ratchet.connect(new.ratchet, self.folder, old.ratchet)
        metrics.connect(new.metrics, new.supervisor, new.context, old.metrics)
        for part in new:
            if part is not None:
                part.start()
        self._show(new)
        self.files = _config_files()
        self.last_reload_ok = True
        log.info("fleetctl reload: done, %s", ", ".join("%s %s" % item for item in self.states.items()))

    def _end(self, parts):
        """Stop the parts and wait until their last sweep is over, however long it takes: a second supervisor next to
        it could start an agent twice. False when told to stop meanwhile."""
        while True:
            threads = [getattr(part, "_thread", None) for part in parts]     # on the clear driver that is a method
            ended = not any(isinstance(thread, threading.Thread) and thread.is_alive() for thread in threads)
            stop_all(parts)             # again after the last sweep, which may have opened an inbox listener
            if ended or self.stopping:
                return ended
            log.info("fleetctl reload: waiting for the last sweep of the old parts")

    # ---- answers ----
    def health(self):
        out = {"ok": True, "role": SEPARATE, "idle": all(state == "off" for state in self.states.values()),
               "parts": self.states, "last_reload_ok": self.last_reload_ok}
        fleet = status.summary(*self.parts[:STATUS_PARTS])
        if fleet is not None:
            out["fleetctl"] = fleet
        return 200, out

    def fleet_status(self):
        fleet = status.detail(*self.parts[:STATUS_PARTS])
        if fleet is None:
            return 404, {"ok": False, "error": "fleetctl is off"}
        return 200, {"ok": True, **fleet}

    def signed(self, request, max_bytes, answer):
        """answer(body) for a signed request whose body is at most `max_bytes` long. `request` is the Handler."""
        host, headers = registry.broker_host(), request.headers
        if self.api_key is None or not host:
            return 404, {"ok": False, "error": "not found"}
        length = (headers.get("Content-Length") or "0").strip()
        if "Transfer-Encoding" in headers or not re.fullmatch("[0-9]{1,12}", length):
            return 400, {"ok": False, "error": "the body needs a plain Content-Length"}
        if int(length) > max_bytes:
            if not max_bytes:
                return 400, {"ok": False, "error": "this request takes no body"}
            return 413, {"ok": False, "error": "the body is over %d bytes" % max_bytes}
        body = request.rfile.read(int(length))
        try:
            fleet_api.verify(self.api_key, headers, request.command, request.path, host, body, self.api_seen)
        except fleet_api.Refused as e:
            log.warning("fleet api: refused a request from %s: %s", request.client_address[0], e)
            return 401, {"ok": False, "error": str(e)}
        return answer(body)

    def act(self, route, body):
        if self.reloading:      # the settings that a start reads are being changed
            return 503, {"ok": False, "error": "a reload is under way, nothing was done"}
        return self.actions.post(*route, body)


class Handler(BaseHTTPRequestHandler):
    timeout = 30            # seconds without a byte before a silent client is dropped

    def do_GET(self):
        path = self.path.split("?", 1)[0].rstrip("/")
        service = self.server.service
        if path == "/health":
            code, obj = service.health()
        elif path == "/fleetctl/status":
            code, obj = service.fleet_status()
        elif path == fleet_api.STATUS_PATH:
            code, obj = service.signed(self, 0, lambda body: service.fleet_status())
        elif path.startswith(fleet_api.REQUESTS_PATH):
            code, obj = service.signed(self, 0, lambda body: service.actions.get(path[len(fleet_api.REQUESTS_PATH):]))
        else:
            code, obj = 404, {"ok": False, "error": "not found"}
        self._answer(code, obj)

    def do_POST(self):
        service, route = self.server.service, api_actions.route(self.path)
        if route is None:
            return self._answer(404, {"ok": False, "error": "not found"})
        self._answer(*service.signed(self, api_actions.MAX_BODY_BYTES, lambda body: service.act(route, body)))

    def _answer(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def _address():
    raw = os.environ.get("FLEETCTL_PORT", "").strip() or str(DEFAULT_PORT)
    if not raw.isdigit() or int(raw) > 65535:
        raise ValueError("FLEETCTL_PORT=%r is not a port number" % raw)
    return os.environ.get("FLEETCTL_BIND_HOST", "").strip() or LOOPBACK, int(raw)


def serve(environ):
    """`python3 -m fleetctl serve`: run the parts until SIGTERM or SIGINT. Raises ValueError or OSError, before any
    part has started, when it must not or can't run. `environ` as in Service."""
    if role() != SEPARATE:
        raise ValueError("FLEETCTL_ROLE is embedded, so the broker runs the control plane. Set FLEETCTL_ROLE=separate "
                         "for both and restart the broker first")
    address = _address()
    service = Service(environ)
    lock = take_lock()
    try:
        server = ThreadingHTTPServer(address, Handler)
        server.service = service
        for signum in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT):
            signal.signal(signum, service.on_signal)
        if address[0] != LOOPBACK:
            log.warning("FLEETCTL_BIND_HOST=%s: /health and /fleetctl/status have no login, so anyone who can reach "
                        "this address can read them (docs/security.md)", address[0])
        if service.api_key is not None:
            log.info("fleet api: on, BROKER_HOST is %s", registry.broker_host() or "unset, so every request gets a 404")
        try:
            service.start()
            if service.api_key is not None and service.actions.allowed:
                log.info("fleet api: allowed actions: %s", ", ".join(sorted(service.actions.allowed)))
            threading.Thread(target=server.serve_forever, name="fleetctl-http", daemon=True).start()
            log.info("fleetctl serve: up on %s:%d", address[0], server.server_address[1])
            service.run()
            server.shutdown()
        finally:
            stop_all(service.parts)
            server.server_close()
    finally:
        os.close(lock)
    log.info("fleetctl serve: stopped")

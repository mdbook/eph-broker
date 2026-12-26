"""fleetctl/service.py: start and stop the control plane's parts, inside the broker or as a process of their own.

FLEETCTL_ROLE says which process runs the supervise loop, the clear driver and the context watcher: `embedded` (the
default) is the broker, `separate` is `python3 -m fleetctl serve`, so that restarting the broker leaves them alone. The
other process refuses, and an unknown value makes both refuse.

Two control planes on one box would start the same agent twice and type into the same pane, so whoever runs the parts
holds a lock file in FLEETCTL_STATE_DIR until it exits. The kernel drops the lock with the process, so a crash leaves
nothing to clean up. A broker that can't have the lock still serves tickets, without the parts.

serve() answers `GET /health` and `GET /fleetctl/status` and nothing else. It loads the site config but starts nothing
of the ticket side. Signals only queue work for the main thread: SIGHUP reads the site config again, builds new parts
and swaps them in when all of them are valid; SIGTERM and SIGINT stop. Settings are in docs/fleetctl.md.
"""
import collections
import fcntl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
import queue
import signal
import threading

import site_env
from fleetctl import bus, clear, context, panes, status, supervise

log = logging.getLogger("eph-broker.fleetctl.service")

EMBEDDED, SEPARATE = "embedded", "separate"
LOOPBACK = "127.0.0.1"
DEFAULT_PORT = 8788
DEFAULT_STATE_DIR = "~/.local/state/fleetctl"
LOCK_NAME = "control-plane.lock"

# In start order, which is also the argument order of fleetctl/status.py. None for a part that does not run.
Parts = collections.namedtuple("Parts", "supervisor clear context")
OFF = Parts(None, None, None)
MODULES = Parts(supervise, clear, context)
NAMES = Parts("supervise", "clear", "context")


class LockHeld(ValueError):
    """Another control plane holds the lock file."""


# ---- the parts ----
def start_all():
    """Build and start every part that is turned on. Returns them as Parts."""
    supervisor = supervise.start_from_env()
    driver = clear.start_from_env()
    return Parts(supervisor, driver, context.start_from_env(driver))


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


def take_lock():
    """Take the control plane's lock and return its file descriptor; closing it or exiting frees the lock. Raises
    LockHeld, or ValueError / OSError when the state folder can't be used."""
    folder = os.path.expanduser(os.environ.get("FLEETCTL_STATE_DIR", "").strip() or DEFAULT_STATE_DIR)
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
    parts = Parts(supervisor, driver, context.from_env(driver))
    for name, module, part in zip(NAMES, MODULES, parts):
        if part is None:
            if module.enabled():
                problems.append("%s is turned on but its settings are not valid" % name)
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
        self.parts = OFF
        self.states = {}                # part name -> "on", "off" or "refused"
        self.last_reload_ok = None
        self.stopping = False
        self.signals = queue.SimpleQueue()      # its put() is safe inside a signal handler

    def start(self):
        self._show(start_all())
        if not _any_enabled():
            log.info("fleetctl service: no part is turned on, staying up idle")

    def _show(self, parts):
        self.states = {name: "on" if part is not None else "refused" if module.enabled() else "off"
                       for name, module, part in zip(NAMES, MODULES, parts)}
        self.parts = parts

    # ---- signals ----
    def on_signal(self, signum, _frame):
        if signum != signal.SIGHUP:
            self.stopping = True
        self.signals.put(signum)

    def run(self):
        """Handle signals until one says stop."""
        while not self.stopping:
            if self.signals.get() == signal.SIGHUP and not self.stopping:
                self.reload()

    def reload(self):
        """Build new parts from the site config as it is now and swap them in, or keep the old ones and log why."""
        before = dict(os.environ)
        for part in self.parts:
            if part is not None:
                part.loader.pin()       # a sweep during the build must not see the new registry path or host
        try:
            missing = [path for path in self.files if not os.path.exists(path)]
            if missing:                 # it would read as "no settings" and turn everything off
                raise ValueError("%s is gone" % ", ".join(missing))
            wanted = dict(self.environ)
            site_env.load_settings(site_env.read_config(), wanted)
            site_env.load(site_env.SITE_ENV, wanted)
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
            ended = not any(getattr(part, "_thread", None) is not None and part._thread.is_alive() for part in parts)
            stop_all(parts)             # again after the last sweep, which may have opened an inbox listener
            if ended or self.stopping:
                return ended
            log.info("fleetctl reload: waiting for the last sweep of the old parts")

    # ---- answers ----
    def health(self):
        out = {"ok": True, "role": SEPARATE, "idle": all(state == "off" for state in self.states.values()),
               "parts": self.states, "last_reload_ok": self.last_reload_ok}
        fleet = status.summary(*self.parts)
        if fleet is not None:
            out["fleetctl"] = fleet
        return 200, out

    def fleet_status(self):
        fleet = status.detail(*self.parts)
        if fleet is None:
            return 404, {"ok": False, "error": "fleetctl is off"}
        return 200, {"ok": True, **fleet}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?", 1)[0].rstrip("/")
        service = self.server.service
        if path == "/health":
            code, obj = service.health()
        elif path == "/fleetctl/status":
            code, obj = service.fleet_status()
        else:
            code, obj = 404, {"ok": False, "error": "not found"}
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
        try:
            service.start()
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

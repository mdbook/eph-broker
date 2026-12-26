"""fleetctl/watchdog.py: tell a service manager the control plane is up and still sweeping.

A Notifier gets two calls, both from the supervise sweep thread and nowhere else (only a `python3 -m fleetctl serve`
that runs no supervise loop makes them itself, from its main thread, see fleetctl/service.py):

- ready() once, after the first sweep finishes, so a unit that waits for readiness only counts the broker as
  started when the control plane has actually swept once.
- ping() after every sweep. A sweep that hangs (a stuck runtime call, a deadlock) never returns, so the pings stop
  and the service manager's watchdog restarts the broker. Nothing else pings: an HTTP thread that is still
  answering must not hide a control plane that has stopped.

The shipped implementation, SdNotify, speaks the systemd notify protocol (sd_notify(3)): one datagram per message
to the unix socket in NOTIFY_SOCKET, `READY=1` or `WATCHDOG=1`. It is plain socket code, no libsystemd. Another
service manager is a subclass of Notifier.

Off by default: from_env() returns None unless FLEETCTL_WATCHDOG is on, and the broker only asks for it
when FLEETCTL_SUPERVISE is on. With it on but no NOTIFY_SOCKET (not started by systemd, or a unit without
Type=notify / WatchdogSec) it logs once and returns None. Settings and an example unit are in docs/fleetctl.md.
"""
import abc
import logging
import os
import socket

log = logging.getLogger("eph-broker.fleetctl.watchdog")

_TRUE = ("1", "true", "yes", "on")


class Notifier(abc.ABC):
    """Where the supervise loop reports readiness and liveness. `watchdog_s` is the service manager's watchdog
    timeout in seconds when it has one for this process, else None."""

    watchdog_s = None

    @abc.abstractmethod
    def notify(self, state):
        """Send one state string (`READY=1`, `WATCHDOG=1`). True on apparent delivery. Must not raise."""

    def ready(self):
        return self.notify("READY=1")

    def ping(self):
        return self.notify("WATCHDOG=1")


class SdNotify(Notifier):
    """The systemd notify protocol over the NOTIFY_SOCKET datagram socket. A leading `@` is the abstract
    namespace. WATCHDOG=1 goes out only when `watchdog_s` is set; otherwise ping() sends nothing and returns
    False. A failed send is logged once per distinct error, then retried on the next call."""

    def __init__(self, socket_path, watchdog_s=None):
        self.socket_path = socket_path
        self.watchdog_s = watchdog_s
        self._error = ""

    def ping(self):
        # systemd only expects WATCHDOG=1 from the process WATCHDOG_USEC / WATCHDOG_PID name. Without that this
        # notifier is readiness only.
        if self.watchdog_s is None:
            return False
        return Notifier.ping(self)

    def _address(self):
        if self.socket_path.startswith("@"):
            return "\0" + self.socket_path[1:]
        return self.socket_path

    def notify(self, state):
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
                s.connect(self._address())
                s.sendall(state.encode())
        except OSError as e:
            err = str(e)
            if err != self._error:
                log.warning("fleetctl watchdog: cannot notify %s (%s): %s", self.socket_path, state, err)
            self._error = err
            return False
        self._error = ""
        return True


def enabled(environ=None):
    environ = os.environ if environ is None else environ
    return environ.get("FLEETCTL_WATCHDOG", "").strip().lower() in _TRUE


def _watchdog_s(environ):
    """WATCHDOG_USEC in seconds, or None when unset, invalid, or meant for another process (WATCHDOG_PID)."""
    pid = environ.get("WATCHDOG_PID", "").strip()
    if pid and pid != str(os.getpid()):
        return None
    raw = environ.get("WATCHDOG_USEC", "").strip()
    if not raw:
        return None
    try:
        usec = int(raw)
    except ValueError:
        log.error("fleetctl watchdog: WATCHDOG_USEC=%r is not an integer, ignoring it", raw)
        return None
    return usec / 1e6 if usec > 0 else None


def from_env(environ=None):
    """SdNotify from NOTIFY_SOCKET / WATCHDOG_USEC when FLEETCTL_WATCHDOG is on, else None."""
    environ = os.environ if environ is None else environ
    if not enabled(environ):
        return None
    path = environ.get("NOTIFY_SOCKET", "").strip()
    if not path:
        log.warning("fleetctl watchdog: FLEETCTL_WATCHDOG is on but NOTIFY_SOCKET is unset (not run from a "
                    "Type=notify systemd unit?), no readiness or watchdog pings")
        return None
    wd = _watchdog_s(environ)
    if wd is None:
        log.warning("fleetctl watchdog: no WATCHDOG_USEC for this process (no WatchdogSec in the unit?), "
                    "sending readiness only")
    return SdNotify(path, watchdog_s=wd)

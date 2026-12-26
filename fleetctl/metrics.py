"""fleetctl/metrics.py: send the control plane's numbers to a metrics server, for graphs.

Every period it collects plan usage, modes, agents per state, tokens per agent and the age of the last sweeps, and gives
them to a `MetricsSink`. `CarbonSink` speaks Carbon's plaintext protocol. Another server is a new subclass in SINKS.

It has a thread of its own and only reads what the sweeps already hold in memory (fleetctl/status.py), plus the usage and
mode files. No sweep, reload or stop ever waits for it, so a server that is away or hangs delays nothing else. Values that
can't be delivered are dropped, not kept, and that is logged once until a delivery works again.

A number that is not known is left out instead of guessed: a usage reading that fleetctl/usage.py would not use, a mode
that can't be read, an agent without a token count.

Off by default: FLEETCTL_METRICS is unset, off or carbon. Settings are in docs/fleetctl.md.
"""
import abc
import logging
import os
import re
import socket
import threading
import time

from fleetctl import mode as fleet_mode
from fleetctl import ratchet, status, supervise, usage

log = logging.getLogger("eph-broker.fleetctl.metrics")

OFF = "off"
DEFAULT_PORT = 2003
DEFAULT_PREFIX = "fleetctl"
DEFAULT_PERIOD_S = 60.0
SEND_LIMIT_S = 5.0


# ---- the sink seam ----
class MetricsSink(abc.ABC):
    """Where the numbers go."""

    @abc.abstractmethod
    def send(self, points, now):
        """Deliver `points`, a list of (names, value) where names is a tuple from the general to the specific, all
        measured at `now` (epoch seconds). Raises OSError or UnicodeError when it can't. Must give up by itself."""


class CarbonSink(MetricsSink):
    """One `path value time` line per point, over a new TCP connection each time. Connecting and sending get SEND_LIMIT_S
    together. Looking up a host name comes before that and has the system resolver's own limit."""

    def __init__(self, host, port=DEFAULT_PORT, prefix=DEFAULT_PREFIX, limit=SEND_LIMIT_S):
        self.host, self.port, self.limit = host, port, limit
        self.prefix = [clean(part) for part in prefix.split(".") if part] or [DEFAULT_PREFIX]

    def send(self, points, now):
        data = "".join("%s %.10g %d\n" % (".".join(self.prefix + [clean(name) for name in names]), value, now)
                       for names, value in points).encode("ascii")
        addresses = socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)
        deadline = time.monotonic() + self.limit
        with self._connect(addresses, deadline) as sock:
            sock.settimeout(_left(deadline))
            sock.sendall(data)                  # its timeout is for the whole of the data

    @staticmethod
    def _connect(addresses, deadline):
        """A connection to the first address that takes one."""
        error = OSError("the host has no address")
        for family, kind, proto, _, address in addresses:
            sock = None
            try:
                sock = socket.socket(family, kind, proto)
                sock.settimeout(_left(deadline))
                sock.connect(address)
                return sock
            except OSError as e:
                error = e
                if sock is not None:
                    sock.close()
        raise error


def clean(name):
    """`name` as one level of a path: a dot, a space or a line end in it would change the path or the line."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", name)


def _left(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise socket.timeout("timed out")
    return left


# ---- the part ----
class Metrics:
    """`modes` is a ModeSource or None, `sources` a list of UsageSources. connect() sets the parts before start()."""

    def __init__(self, sink, modes=None, sources=(), limits=usage.DEFAULT_LIMITS, period=DEFAULT_PERIOD_S, clock=time.time):
        self.sink, self.modes, self.sources, self.limits = sink, modes, list(sources), limits
        self.period, self.clock = float(period), clock
        self.supervisor = self.context = None
        self._states = set()            # (part, state) seen so far: one that no agent is in any more is sent as 0
        self._down = False
        self._stop = threading.Event()
        self._sender = None             # not `_thread`: a reload waits for that one in every part (service.py)

    # ---- lifecycle ----
    def start(self):
        self._sender = threading.Thread(target=self._loop, name="fleetctl-metrics", daemon=True)
        self._sender.start()

    def stop(self):
        """Send nothing new. Does not wait for a delivery that is under way."""
        self._stop.set()

    def _loop(self):
        while not self._stop.is_set():
            began = time.monotonic()
            try:
                self.report()
            except Exception as e:                      # a bug here must never kill the thread
                log.exception("fleetctl metrics: error: %s", e)
            self._stop.wait(max(0.0, self.period - (time.monotonic() - began)))

    # ---- one report ----
    def report(self):
        now = self.clock()
        points = self.collect(now)
        if not points or self._stop.is_set():
            return
        try:
            self.sink.send(points, now)
        except (OSError, UnicodeError) as e:            # UnicodeError: a host name that can't be looked up
            if not self._down:
                log.warning("fleetctl metrics: can't deliver, dropping values until it works again: %s: %s",
                            type(e).__name__, e)
            self._down = True
            return
        if self._down:
            log.info("fleetctl metrics: delivering again")
        self._down = False

    def collect(self, now):
        """Every number that is known now, as a list of (names, value)."""
        points = [(("usage", r.axis, r.account, r.window), r.percent) for source in self.sources for r in source.read()
                  if usage.projected(r, now, self.limits) is not None]
        for axis in self.modes.axes() if self.modes is not None else ():
            mode, error = self.modes.read(axis)
            if not error:                               # with one, the mode may be a stand-in
                points.append((("mode", axis), fleet_mode.MODES.index(mode)))
        fleet = status.detail(self.supervisor, None, self.context, now)
        if fleet is None:
            return points
        counts, known = {}, set()
        for part in ("supervise", "context"):
            sweep = fleet[part]
            if sweep is None or sweep["last_sweep_age_s"] is None:
                continue
            known.add(part)
            points.append((("sweep_age_s", part), sweep["last_sweep_age_s"]))
            counts.update(((part, state), count) for state, count in sweep["states"].items())
        self._states.update(counts)
        points.extend((("agents",) + key, counts.get(key, 0)) for key in sorted(self._states) if key[0] in known)
        points.extend((("tokens", name), agent["tokens"]) for name, agent in fleet["agents"].items()
                      if agent["tokens"] is not None)
        return points


# ---- config ----
def _setting():
    return os.environ.get("FLEETCTL_METRICS", "").strip().lower() or OFF


def enabled():
    return _setting() != OFF


def _carbon_from_env():
    host = os.environ.get("FLEETCTL_METRICS_HOST", "").strip()
    if not host:
        raise ValueError("FLEETCTL_METRICS_HOST is not set")
    port = os.environ.get("FLEETCTL_METRICS_PORT", "").strip() or str(DEFAULT_PORT)
    if not port.isdecimal() or not 1 <= int(port) <= 65535:
        raise ValueError("FLEETCTL_METRICS_PORT=%r is not a port number" % port)
    return CarbonSink(host, int(port), os.environ.get("FLEETCTL_METRICS_PREFIX", "").strip() or DEFAULT_PREFIX)


SINKS = {"carbon": _carbon_from_env}


def from_env():
    """The configured Metrics, or None when FLEETCTL_METRICS is off (the default) or the settings are not valid. Call
    connect() and then start()."""
    if not enabled():
        return None
    if _setting() not in SINKS:
        log.error("fleetctl config: FLEETCTL_METRICS=%r is not off or %s, no metrics are sent", _setting(),
                  " or ".join(sorted(SINKS)))
        return None
    modes = fleet_mode.from_env()
    files = os.environ.get("FLEETCTL_USAGE_FILES", "").strip()
    try:
        sink = SINKS[_setting()]()
        if files:                       # usage has the mode's axes, also when no mode file is set
            axes = modes.axes() if modes is not None else [
                fleet_mode.DEFAULT_KEY, *fleet_mode.parse_keys(os.environ.get("FLEETCTL_MODE_KEYS", "")).values()]
            files = ratchet.parse_files(files, axes)
    except ValueError as e:
        log.error("fleetctl config: FLEETCTL_METRICS is on but the settings are not valid, no metrics are sent: %s", e)
        return None
    return Metrics(sink, modes, [usage.FileUsageSource(axis, paths) for axis, paths in (files or {}).items()],
                   limits=usage.limits_from_env(),
                   period=supervise._num("FLEETCTL_METRICS_PERIOD_S", DEFAULT_PERIOD_S, 1))


def connect(metrics, supervisor, watcher, old=None):
    """Give the metrics, when there are any, the running parts whose numbers they send (None for one that is off). `old`
    is the stopped one that a reload replaces: a state that empties meanwhile still gets its 0."""
    if metrics is None:
        return
    metrics.supervisor, metrics.context = supervisor, watcher
    if old is not None:
        metrics._states = set(old._states)      # a copy: a delivery of the old one may still be under way


def start_from_env(supervisor, watcher):
    """Build and start the metrics when enabled. Returns them, or None (off, or misconfigured)."""
    metrics = from_env()
    if metrics is not None:
        connect(metrics, supervisor, watcher)
        metrics.start()
        log.info("fleetctl metrics started (%s, every %g s)", _setting(), metrics.period)
    return metrics

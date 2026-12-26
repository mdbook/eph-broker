"""fleetctl/clear.py: the clear driver. An agent asks the control plane to clear its own context by DMing the exact
verb `clear-request` over the fleetctl bus. Claude Code uses pane-gated `/clear` and a fixed boot nudge. A row
with harness=codex uses codex-driver's queue gate and `/new` with the boot prompt in the same socket request. A row
with harness=hermes uses the gateway's queue gate, `/new`, then the boot nudge as a second request. Those per-harness
steps (4, 5 and 7 below for Claude Code) are in fleetctl/drivers.py; what is the same for all of them is here.

One request, in order. Any refusal pages once (a pluggable Escalation sink, see supervise.py), is DMed with its
reason to the agent that asked, and stops:

1. The driver's VerbRouter (fleetctl/verbs.py) matches the exact verb and passes on only the sender, the registry name
   the bus derived from the authenticated address. Other parts can register their own words on the same router.
2. The sender must be one of THIS host's registry rows (fleetctl.registry) and not stood down.
3. No clear for that agent may be running already, and its last clear must be older than the cooldown.
4. PaneGate.deliver(name, "/clear") (fleetctl.panes): copy mode left, idle wait, unsent text force-cleared, the
   typed command checked, Enter pressed. A gate refusal pages through the same sink.
5. The clear is confirmed: the pane must come back to an empty, idle prompt (two agreeing reads) within
   confirm_s. The cooldown starts as soon as /clear was submitted, whatever happens after.
6. The compacting marker, when configured: one DM to a configured name saying the agent is clearing. A failed
   marker is logged, never a refusal.
7. The boot nudge, a fixed configured line, goes through PaneGate.deliver too, and is then verified submitted:
   the prompt must be empty (idle, or busy with nothing left in it) within submit_s. A busy pane that still shows
   the nudge in its prompt has queued it, not sent it. If it still holds exactly the nudge, Enter is pressed once
   more; if that does not take either, it pages. The nudge is left in the
   prompt then, since pressing Enter on it is the fix and the next clear force-clears it anyway.

The context watcher starts its force-clears with force(), which runs the same steps and says how they ended. When it
tries again after a refusal, a page with the same reason as the last one is held back for RETRY_PAGE_S.

Nothing from a message, a pane or the registry is ever typed: only `/clear` and the configured nudge.

Requests run on their own thread (one per request, at most one per agent), so a slow pane never holds up the bus
listener. Tests pass a synchronous `run`.

Off by default: from_env() returns None unless FLEETCTL_CLEAR is on and a bus is configured. Settings are in
docs/fleetctl.md.
"""
import collections
import logging
import math
import os
import re
import threading
import time

from fleetctl import drivers
from fleetctl.drivers import CLEAR_COMMAND
from fleetctl.panes import UNKNOWN, Classification, PaneGate
from fleetctl.registry import RegistryLoader
from fleetctl.runtime import RowRoutedRuntime
from fleetctl.supervise import LogEscalation
from fleetctl.verbs import VerbRouter

log = logging.getLogger("eph-broker.fleetctl.clear")

CLEAR_VERB = "clear-request"
DEFAULT_NUDGE = "Your context was cleared. Run your startup steps, then carry on with your work."
DEFAULT_MARKER_TEXT = "{name} is clearing its context (clear-request)"
DEFAULT_COOLDOWN_S = 600.0
DEFAULT_CONFIRM_S = 30.0
DEFAULT_SUBMIT_S = 10.0
RETRY_PAGE_S = 4 * 3600.0       # a watcher retry refused for the same reason pages again after this long
_TRUE = ("1", "true", "yes", "on")

# ok is True only when the clear was confirmed and the nudge submitted; reason is safe to log (no pane text).
ClearResult = collections.namedtuple("ClearResult", "ok reason")


class Attempt:
    """One force-clear the context watcher started. `result` is its ClearResult, None while it runs."""

    def __init__(self):
        self.result = None


class ClearDriver:
    """Handles `clear-request` DMs for this host's sessions.

    `loader` has load() (RegistryLoader), `runtime` is a SessionRuntime, `classifier` a PaneClassifier, `bus` a
    fleetctl Bus. `page` is an Escalation sink (LogEscalation by default), called once per refusal. `marker`, when
    given, is a callable(name) that posts the compacting marker. `run(fn)` runs one request (a new thread by
    default). `clock` and `sleep` drive every wait, the gate's included."""

    def __init__(self, loader, runtime, classifier, bus, page=None, marker=None, nudge=DEFAULT_NUDGE,
                 cooldown_s=DEFAULT_COOLDOWN_S, confirm_s=DEFAULT_CONFIRM_S, submit_s=DEFAULT_SUBMIT_S,
                 idle_wait_s=None, poll_s=None, host="", run=None, clock=time.monotonic, sleep=time.sleep):
        self.loader = loader
        self.runtime = runtime
        # Every pane call for a name goes to that row's own session server (tmux_socket / tmux_cmd), never another.
        self.panes = RowRoutedRuntime(runtime, loader.load)
        self.bus = bus
        self.page_sink = page or LogEscalation()
        self.marker = marker
        self.nudge = nudge
        self.cooldown_s = float(cooldown_s)
        self.confirm_s = float(confirm_s)
        self.submit_s = float(submit_s)
        self.host = host
        self.clock = clock
        self.sleep = sleep
        self.run = run or self._thread
        self.verbs = VerbRouter(run=self.run, clock=clock)      # every request word, this driver's own first
        self.verbs.register(CLEAR_VERB, self._handle_request)
        gate_kw = {"clock": clock, "sleep": sleep}
        if idle_wait_s is not None:
            gate_kw["idle_wait_s"] = idle_wait_s
        if poll_s is not None:
            gate_kw["poll_s"] = poll_s
        # Raises ValueError when the nudge is not a single printable line: it must be typeable as one command.
        self.gate = PaneGate(self.panes, classifier, page=self._gate_page, allowed=(CLEAR_COMMAND, nudge), **gate_kw)
        self._lock = threading.Lock()
        self._running = set()       # names with a clear in progress
        self._retrying = set()      # those of them that are a watcher retry
        self._last = {}             # name -> clock() when /clear was last submitted
        self._paged = {}            # name -> (reason key, clock()) of its last delivered page
        self.results = {}           # name -> the last ClearResult, for status pages and tests

    # ---- lifecycle ----
    def start(self):
        self.bus.start(self.verbs.on_message)

    def stop(self):
        self.bus.stop()

    def take_over(self, old):
        """Replace a stopped driver, before start(). stop() does not end a clear that is under way, so both share what
        keeps a second one off that agent: the running set and the cooldowns, with their lock. The last pages come
        along too, so watcher retries after a reload stay quiet. The first try of a new watcher still pages."""
        self._lock, self._running, self._last, self.results = old._lock, old._running, old._last, old.results
        self._paged = old._paged

    @staticmethod
    def _thread(fn):
        threading.Thread(target=fn, name="fleetctl-clear", daemon=True).start()

    # ---- paging ----
    def _gate_page(self, name, reason):
        # Only the clear that is running for `name` types into its pane, so the gate's refusal belongs to that one.
        # A timeout quotes the last read as "state, detail". The detail can differ on every retry, so only the state
        # is part of the key.
        self._page(name, reason, retry=name in self._retrying,
                   key=re.sub(r"(\(last read: \w+), .*", r"\1", reason, flags=re.S))

    def _page(self, name, reason, retry=False, key=None):
        """One refusal -> one page, except that a watcher retry pages only when the reason is not the one last paged
        for this agent, or RETRY_PAGE_S after that page. `key` stands for a reason whose text differs every time.
        Never raises."""
        text = "fleetctl clear%s: %s: refused: %s" % (" on " + self.host if self.host else "", name, reason)
        key, now = key or reason, self.clock()
        last = self._paged.get(name)
        if retry and last is not None and last[0] == key and now - last[1] < RETRY_PAGE_S:
            log.info("%s (paged before)", text)
            return
        self._paged.pop(name, None)                 # an undelivered page must not hold back the next one
        try:
            if self.page_sink.escalate(text, "clear:" + name) is True:
                self._paged[name] = (key, now)
            else:
                log.warning("fleetctl clear: page for %s was not delivered: %s", name, text)
        except Exception as e:
            log.warning("fleetctl clear: page for %s raised (%s): %s", name, e, text)

    def _refuse(self, name, reason, retry=False, key=None):
        self._page(name, reason, retry, key)
        return self._done(name, ClearResult(False, reason))

    def _done(self, name, result):
        self.results[name] = result
        return result

    # ---- the request word's handler ----
    def _handle_request(self, name):
        """One DMed request: run it and, when it did not complete, tell the agent that asked why. A forced clear
        (the context watcher calling force()) has no requester, so it only pages."""
        result = self.handle(name)
        if result.ok:
            return
        try:
            if self.bus.send_dm(name, "Your clear-request did not complete: " + result.reason) is not True:
                log.warning("fleetctl clear: the refusal DM to %s was not delivered", name)
        except Exception as e:
            log.warning("fleetctl clear: the refusal DM to %s raised: %s", name, e)

    # ---- the context watcher's clears ----
    def force(self, name, retry=False):
        """Start one clear for the context watcher and return its Attempt. `retry` is true when an earlier one since
        the agent was last below its floor was refused."""
        attempt = Attempt()

        def one():
            attempt.result = self.handle(name, retry)
        self.run(one)
        return attempt

    # ---- one request ----
    def handle(self, name, retry=False):
        """Run one clear for `name` behind every check. Returns a ClearResult. Never raises. `retry` limits the
        pages (_page), nothing else."""
        try:
            row = next((r for r in self.loader.load() if r.get("name") == name), None)
        except Exception as e:
            return self._refuse(name, "the registry could not be read (%s)" % type(e).__name__, retry)
        if row is None:
            return self._refuse(name, "not a session on this host", retry)
        if row.get("stood_down") is True:
            return self._refuse(name, "the session is stood down", retry)
        if drivers.harness_of(row) not in drivers.DRIVERS:
            return self._refuse(name, drivers.UNSUPPORTED, retry)
        with self._lock:
            if name in self._running:
                busy = True
            else:
                busy = False
                now = self.clock()
                last = self._last.get(name)
                if last is not None and now - last < self.cooldown_s:
                    wait = self.cooldown_s - (now - last)
                else:
                    wait = None
                    self._running.add(name)
                    if retry:
                        self._retrying.add(name)
        if busy:
            return self._refuse(name, "a clear for this session is already running, or it is being restarted", retry)
        if wait is not None:
            return self._refuse(name, "cooling down, the last clear was under %.0fs ago (%.0fs left)"
                                % (self.cooldown_s, wait), retry, key="cooling down")
        try:
            out = drivers.driver_for(row, self.runtime).clear(row, self._context(name))
            if out.ok or out.paged:
                return self._done(name, ClearResult(out.ok, out.reason))
            return self._refuse(name, out.reason, retry)
        except Exception as e:                      # a bug must refuse and page, never kill the listener
            log.exception("fleetctl clear: %s failed", name)
            return self._refuse(name, "internal error (%s)" % type(e).__name__, retry)
        finally:
            with self._lock:
                self._retrying.discard(name)
                self._running.discard(name)

    # ---- keeping clears and restarts apart ----
    def hold(self, name):
        """Keep clears off an agent while it is restarted, until release(). False when a clear is running."""
        with self._lock:
            if name in self._running:
                return False
            self._running.add(name)
            return True

    def release(self, name):
        with self._lock:
            self._running.discard(name)

    def observe(self, name):
        """Use the row's busy gate, also for the context watcher's idle clock."""
        row = next((r for r in self.loader.load() if r.get("name") == name), None)
        if row is None or row.get("stood_down") is True:
            return Classification(UNKNOWN, None, "no active session on this host")
        return drivers.driver_for(row, self.runtime).observe(row, self._context(name))

    def _context(self, name):
        return drivers.ClearContext(self.gate, self.nudge, self.clock, self.sleep, self.confirm_s, self.submit_s,
                                    submitted=lambda: self._start_cooldown(name),
                                    cleared=lambda: self._post_marker(name))

    def _start_cooldown(self, name):
        with self._lock:
            self._last[name] = self.clock()

    def _post_marker(self, name):
        if self.marker is None:
            return
        try:
            if self.marker(name) is not True:
                log.warning("fleetctl clear: compacting marker for %s was not delivered", name)
        except Exception as e:
            log.warning("fleetctl clear: compacting marker for %s raised: %s", name, e)


# ---- config ----
def enabled():
    return os.environ.get("FLEETCTL_CLEAR", "").strip().lower() in _TRUE


def _num(key, default, minimum):
    raw = os.environ.get(key, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        value = None
    if value is None or not math.isfinite(value) or value < minimum:
        log.error("fleetctl config: %s=%r is not a number >= %s, using %s", key, raw, minimum, default)
        return default
    return value


def marker_from_env(bus_factory=None):
    """A callable(name) posting the compacting marker to FLEETCTL_CLEAR_MARKER_TO, or None when it is unset or
    no bus is configured. The text is FLEETCTL_CLEAR_MARKER_TEXT with `{name}` replaced."""
    to = os.environ.get("FLEETCTL_CLEAR_MARKER_TO", "").strip().lower()
    if not to:
        return None
    from fleetctl import supervise
    bus = supervise.send_only_bus(to, bus_factory)
    if bus is None:
        log.error("fleetctl config: FLEETCTL_CLEAR_MARKER_TO is set but no bus is configured (FLEETCTL_BUS), "
                  "no compacting marker will be posted")
        return None
    template = os.environ.get("FLEETCTL_CLEAR_MARKER_TEXT", "").strip() or DEFAULT_MARKER_TEXT
    return lambda name: bus.send_dm(to, template.replace("{name}", name)) is True


def from_env(runtime=None, bus=None, bus_factory=None):
    """The configured ClearDriver, or None when FLEETCTL_CLEAR is off (the default) or the config is invalid (no
    bus, an unknown runtime or classifier, a nudge that is not one printable line). Not started: call start().
    `bus` is the receiving bus (default fleetctl.bus.from_env over every registry name); `bus_factory` builds the
    send-only buses for pages and the marker (tests pass fakes)."""
    if not enabled():
        return None
    import fleetctl
    from fleetctl import panes, supervise
    if bus is None:
        from fleetctl import bus as _bus
        bus = _bus.from_env(supervise._all_registry_names)
    if bus is None:
        log.error("fleetctl config: FLEETCTL_CLEAR is on but no bus is configured (FLEETCTL_BUS), clear driver "
                  "disabled")
        return None
    try:
        if runtime is None:
            runtime = fleetctl.session_runtime_from_env()
        classifier = panes.classifier_from_env()
        nudge = os.environ.get("FLEETCTL_CLEAR_NUDGE", "").strip() or DEFAULT_NUDGE
        return ClearDriver(RegistryLoader(), runtime, classifier, bus,
                           page=supervise.escalation_from_env(bus_factory, key="FLEETCTL_CLEAR_PAGE_TO"),
                           marker=marker_from_env(bus_factory), nudge=nudge,
                           cooldown_s=_num("FLEETCTL_CLEAR_COOLDOWN_S", DEFAULT_COOLDOWN_S, 0),
                           confirm_s=_num("FLEETCTL_CLEAR_CONFIRM_S", DEFAULT_CONFIRM_S, 1),
                           submit_s=_num("FLEETCTL_CLEAR_SUBMIT_S", DEFAULT_SUBMIT_S, 1),
                           idle_wait_s=panes._idle_wait_s(),
                           host=os.environ.get("BROKER_HOST", "").strip())
    except ValueError as e:
        log.error("%s, clear driver disabled", e)
        return None


def start_from_env():
    """Build and start the clear driver when enabled. Returns it, or None (off, or misconfigured)."""
    drv = from_env()
    if drv is not None:
        drv.start()
        log.info("fleetctl clear driver listening for %r", CLEAR_VERB)
    return drv

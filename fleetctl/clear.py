"""fleetctl/clear.py: the clear driver. An agent asks the control plane to clear its own context by DMing the exact
verb `clear-request` over the fleetctl bus. Claude Code uses pane-gated `/clear` and a fixed boot nudge. A row
with harness=codex uses codex-driver's queue gate and `/new` with the boot prompt in the same socket request. A row
with harness=hermes uses the gateway's queue gate, `/new`, then the boot nudge as a second request.

One request, in order. Any refusal pages once (a pluggable Escalation sink, see supervise.py), is DMed with its
reason to the agent that asked, and stops:

1. The sender is the registry name the bus derived from the authenticated address (fleetctl.bus); the body is
   only compared against the verb, never read for a name. Anything that is not exactly the verb is ignored.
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
import threading
import time

from fleetctl.panes import BUSY, DIALOG, IDLE, TIMEOUT, UNSENT, PaneGate
from fleetctl.registry import RegistryLoader
from fleetctl.runtime import RowRoutedRuntime
from fleetctl.supervise import LogEscalation
from fleetctl import codex, control_socket, hermes

log = logging.getLogger("eph-broker.fleetctl.clear")

CLEAR_VERB = "clear-request"
CLEAR_COMMAND = "/clear"
DEFAULT_NUDGE = "Your context was cleared. Run your startup steps, then carry on with your work."
DEFAULT_MARKER_TEXT = "{name} is clearing its context (clear-request)"
DEFAULT_COOLDOWN_S = 600.0
DEFAULT_CONFIRM_S = 30.0
DEFAULT_SUBMIT_S = 10.0
_TRUE = ("1", "true", "yes", "on")

# ok is True only when the clear was confirmed and the nudge submitted; reason is safe to log (no pane text).
ClearResult = collections.namedtuple("ClearResult", "ok reason")


class ClearDriver:
    """Handles `clear-request` DMs for this host's sessions.

    `loader` has load() (RegistryLoader), `runtime` is a SessionRuntime, `classifier` a PaneClassifier, `bus` a
    fleetctl Bus. `page` is an Escalation sink (LogEscalation by default), called once per refusal. `marker`, when
    given, is a callable(name) that posts the compacting marker. `run(fn)` runs one request (a new thread by
    default). `clock` and `sleep` drive every wait, the gate's included."""

    # A harness adds a handler here and an observer below. Unknown harnesses never fall through to pane typing.
    handlers = {"claude-code": "_clear", "codex": "_clear_codex", "hermes": "_clear_hermes"}
    observers = {"claude-code": "_observe_pane", "codex": "_observe_codex", "hermes": "_observe_hermes"}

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
        gate_kw = {"clock": clock, "sleep": sleep}
        if idle_wait_s is not None:
            gate_kw["idle_wait_s"] = idle_wait_s
        if poll_s is not None:
            gate_kw["poll_s"] = poll_s
        # Raises ValueError when the nudge is not a single printable line: it must be typeable as one command.
        self.gate = PaneGate(self.panes, classifier, page=self._page, allowed=(CLEAR_COMMAND, nudge), **gate_kw)
        self._lock = threading.Lock()
        self._running = set()       # names with a clear in progress
        self._last = {}             # name -> clock() when /clear was last submitted
        self.results = {}           # name -> the last ClearResult, for status pages and tests

    # ---- lifecycle ----
    def start(self):
        self.bus.start(self.on_message)

    def stop(self):
        self.bus.stop()

    @staticmethod
    def _thread(fn):
        threading.Thread(target=fn, name="fleetctl-clear", daemon=True).start()

    # ---- paging ----
    def _page(self, name, reason):
        """One refusal -> one page. Never raises."""
        text = "fleetctl clear%s: %s: refused: %s" % (" on " + self.host if self.host else "", name, reason)
        try:
            if self.page_sink.escalate(text, "clear:" + name) is not True:
                log.warning("fleetctl clear: page for %s was not delivered: %s", name, text)
        except Exception as e:
            log.warning("fleetctl clear: page for %s raised (%s): %s", name, e, text)

    def _refuse(self, name, reason):
        self._page(name, reason)
        return self._done(name, ClearResult(False, reason))

    def _done(self, name, result):
        self.results[name] = result
        return result

    # ---- the bus callback ----
    def on_message(self, msg):
        """A BusMessage from the bus listener. Only the exact verb counts; anything else is ignored."""
        if str(msg.text or "").strip().lower() != CLEAR_VERB:
            log.info("fleetctl clear: ignored a DM from %s that is not %r", msg.sender, CLEAR_VERB)
            return
        name = msg.sender
        self.run(lambda: self._handle_request(name))

    def _handle_request(self, name):
        """One DMed request: run it and, when it did not complete, tell the agent that asked why. A forced clear
        (the context watcher calling handle()) has no requester, so it only pages."""
        result = self.handle(name)
        if result.ok:
            return
        try:
            if self.bus.send_dm(name, "Your clear-request did not complete: " + result.reason) is not True:
                log.warning("fleetctl clear: the refusal DM to %s was not delivered", name)
        except Exception as e:
            log.warning("fleetctl clear: the refusal DM to %s raised: %s", name, e)

    # ---- one request ----
    def handle(self, name):
        """Run one clear for `name` behind every check. Returns a ClearResult. Never raises."""
        try:
            row = next((r for r in self.loader.load() if r.get("name") == name), None)
        except Exception as e:
            return self._refuse(name, "the registry could not be read (%s)" % type(e).__name__)
        if row is None:
            return self._refuse(name, "not a session on this host")
        if row.get("stood_down") is True:
            return self._refuse(name, "the session is stood down")
        handler = self.handlers.get(row.get("harness", "claude-code"))
        if handler is None:
            return self._refuse(name, "unsupported session harness")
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
        if busy:
            return self._refuse(name, "a clear for this session is already running")
        if wait is not None:
            return self._refuse(name, "cooling down, the last clear was under %.0fs ago (%.0fs left)"
                                % (self.cooldown_s, wait))
        try:
            return getattr(self, handler)(name, row)
        except Exception as e:                      # a bug must refuse and page, never kill the listener
            log.exception("fleetctl clear: %s failed", name)
            return self._refuse(name, "internal error (%s)" % type(e).__name__)
        finally:
            with self._lock:
                self._running.discard(name)

    def observe(self, name):
        """Use the row's busy gate, also for the context watcher's idle clock."""
        from fleetctl.panes import UNKNOWN, Classification
        row = next((r for r in self.loader.load() if r.get("name") == name), None)
        if row is None or row.get("stood_down") is True:
            return Classification(UNKNOWN, None, "no active session on this host")
        observer = self.observers.get(row.get("harness", "claude-code"))
        if observer is not None:
            return getattr(self, observer)(name, row)
        return Classification(UNKNOWN, None, "unsupported session harness")

    def _observe_pane(self, name, row):
        return self.gate.observe(name)

    def _observe_codex(self, name, row):
        return codex.observe(row)

    def _observe_hermes(self, name, row):
        return hermes.observe(row)

    def _await_idle(self, observe):
        """None once `observe()` reads idle, else why /new must not be sent. A self-request arrives mid-turn: give
        that turn time to finish, but never reset unknown state. A gateway too busy to answer one read in time is
        asked again until the same deadline; any definite answer but busy ends the wait."""
        deadline = self.clock() + self.gate.idle_wait_s
        while True:
            cur = observe()
            if cur.state not in (BUSY, TIMEOUT):
                break
            left = deadline - self.clock()
            if left <= 0:
                return "/new refused: timed out waiting for idle (%s)" % cur.detail
            self.sleep(min(self._poll_s(), left))
        return None if cur.state == IDLE else "/new refused: %s (%s)" % (cur.state, cur.detail)

    def _clear_hermes(self, name, row):
        why = self._await_idle(lambda: hermes.observe(row))
        if why:
            return self._refuse(name, why)
        lines, why = hermes.call(row, {"op": "say", "text": "/new", "when": "idle", "silent": True},
                                 stop_on="held")
        if lines is None:
            return self._refuse(name, "/new refused: " + why)
        _, err, reason = control_socket.verdict(lines)
        if err and err.startswith("busy:"):
            return self._refuse(name, "/new busy refusal; the session was not reset")
        # The gateway took the request, so whatever it answered the reset may have run: cool down.
        with self._lock:
            self._last[name] = self.clock()
        # held: a turn started after the idle read, and /new runs when it ends.
        if err or reason not in ("finished", "held"):
            # The reason and the error are the server's text. Page only words from here.
            known = reason if reason in ("finished", "held", "timeout", "closed", "oversize") else "other"
            return self._refuse(name, "/new not confirmed (%s, done=%s)" % ("error" if err else "no error", known))
        nudged, _ = hermes.call(row, {"op": "say", "text": self.nudge}, stop_on="accepted")
        accepted, err, _ = control_socket.verdict(nudged)
        if not accepted or err:
            return self._refuse(name, "reset accepted but boot nudge was not accepted")
        self._post_marker(name)
        return self._done(name, ClearResult(True, "reset accepted and boot nudge queued by the gateway"))

    def _clear_codex(self, name, row):
        why = self._await_idle(lambda: codex.observe(row))
        if why:
            return self._refuse(name, why)
        tid0 = codex.thread_id(row)
        lines, why = codex.call(row, {"op": "say", "text": "/new", "when": "idle", "boot": self.nudge},
                                stop_on="held")
        boot = any(d.get("type") == "boot" for d in lines or [])
        accepted, err, reason = codex.verdict(lines)
        if accepted or boot:
            with self._lock:
                self._last[name] = self.clock()
        if not boot:
            if lines is not None and (err or reason not in ("finished", "held")):
                # Driver errors may contain composer text. Page the verdict, never that text.
                why = "/new %s (done=%s)" % ("busy refusal" if err and err.startswith("busy:")
                                              else "not confirmed", reason)
            if why and tid0:
                tid1 = codex.thread_id(row)
                if tid1 and tid1 != tid0:
                    why = None                       # reset landed despite an odd or slow socket reply
            if why:
                return self._refuse(name, why + "; session reset was not confirmed")
            with self._lock:
                self._last[name] = self.clock()
            # No boot acknowledgement: the reset succeeded, but its nudge still needs submitting.
            nudged, why = codex.call(row, {"op": "say", "text": self.nudge}, stop_on="accepted")
            acc, error, _ = codex.verdict(nudged)
            if not acc or error:
                return self._refuse(name, "reset confirmed but boot nudge was not accepted")
        self._post_marker(name)
        return self._done(name, ClearResult(True, "reset confirmed and boot nudge queued by codex-driver"))

    def _clear(self, name, row=None):
        sent = self.gate.deliver(name, CLEAR_COMMAND)
        if not sent.ok:
            return self._done(name, ClearResult(False, sent.reason))     # the gate has paged
        with self._lock:
            self._last[name] = self.clock()
        cur = self._confirm_cleared(name)
        if cur.state != IDLE:
            return self._refuse(name, "/clear was submitted but the pane did not come back to an empty prompt "
                                      "(%s: %s)" % (cur.state, cur.detail))
        log.info("fleetctl clear: %s: /clear confirmed", name)
        self._post_marker(name)
        nudged = self.gate.deliver(name, self.nudge)
        if not nudged.ok:
            return self._done(name, ClearResult(False, "boot nudge: " + nudged.reason))   # the gate has paged
        cur = self._submitted(name)
        if cur is not None and self._may_retry_enter(cur):
            # Enter did not take. Pressing it again is only safe on an idle prompt holding exactly the nudge.
            log.warning("fleetctl clear: %s: boot nudge still in the prompt, pressing Enter once more", name)
            cur = self._submitted(name) if self.panes.send_keys(name, "Enter") else cur
        if cur is not None:
            what = "it is still in the prompt" if self._holds_nudge(cur) else "the pane is %s (%s)" % (
                cur.state, cur.detail)
            return self._refuse(name, "the boot nudge was typed but not seen submitted: " + what)
        log.info("fleetctl clear: %s: cleared and nudged", name)
        return self._done(name, ClearResult(True, "cleared and nudged"))

    def _poll_s(self):
        return min(self.gate.poll_s, 0.5)

    def _confirm_cleared(self, name):
        """Wait up to confirm_s for two IDLE reads in a row and return the last read. A prompt still showing the
        command right after Enter is waited through; a dialog seen twice ends the wait early (it will not go away
        by itself)."""
        deadline = self.clock() + self.confirm_s
        prev = None
        while True:
            cur = self.gate.observe(name)
            if prev is not None and cur.state == prev.state and cur.state in (IDLE, DIALOG):
                return cur
            if self.clock() >= deadline:
                if cur.state == IDLE:
                    return cur._replace(state=TIMEOUT, detail="only one idle read before the deadline")
                return cur
            prev = cur
            self.sleep(self._poll_s())

    def _holds_nudge(self, cur):
        # BUSY counts too: the classifier reports BUSY with text still queued in the prompt, which is not sent.
        return cur.state in (UNSENT, BUSY) and cur.exact and cur.composer == self.nudge

    def _may_retry_enter(self, cur):
        # Narrower than _holds_nudge: a BUSY pane with the nudge queued is still not submitted, but an Enter
        # there would land while the agent works, so it is refused and paged instead of retried. A dim part was
        # drawn by the harness, not typed, so Enter would submit something else.
        return cur.state == UNSENT and cur.exact and not cur.dim and cur.composer == self.nudge

    def _submitted(self, name):
        """None once the nudge has left the prompt: an empty prompt, idle or busy. A busy pane is not proof on its
        own, since text typed while the agent works stays queued in the prompt. Otherwise the last read at the
        deadline (still holding the nudge, or anything unclear)."""
        deadline = self.clock() + self.submit_s
        while True:
            cur = self.gate.observe(name)
            if cur.state == IDLE or (cur.state == BUSY and cur.composer == ""):
                return None
            if self.clock() >= deadline:
                return cur
            self.sleep(self._poll_s())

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

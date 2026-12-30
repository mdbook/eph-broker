"""fleetctl/drivers.py: what fleetctl knows about each harness, one RuntimeDriver class per harness.

driver_for(row, runtime) picks the driver by the row's `harness` key (default claude-code). The supervise loop and the
context watcher both ask it whether an agent is alive, and the watcher gets its context sources from it. The clear
driver (fleetctl/clear.py) asks it whether an agent is busy and has it do the clear or compact. A harness with no class
here gets SessionDriver: its session's existence is checked, its context is never read, and it is never cleared,
compacted or typed into.

A new harness is one class listed in DRIVERS. See docs/fleetctl.md, "Harness drivers".
"""
import abc
import collections
import logging

from fleetctl import codex, control_socket, hermes
from fleetctl.panes import BUSY, CLASSIFIERS, DIALOG, IDLE, TIMEOUT, UNKNOWN, UNSENT, Classification
from fleetctl.runtime import RowRoutedRuntime, runtime_for

log = logging.getLogger("eph-broker.fleetctl.clear")    # only the clear path logs here, under the clear driver's name

DEFAULT_HARNESS = "claude-code"
CLEAR_COMMAND = "/clear"
COMPACT_COMMAND = "/compact"        # Claude Code and Codex; the pane gate allows it only while FLEETCTL_COMPACT is on
RESUME_LINE = "Your context was compacted and a summary of your work was kept. Carry on with your work."
UNSUPPORTED = "unsupported session harness"

# What observe(), clear() and compact() need from the clear driver. gate is its PaneGate, nudge the fixed boot nudge,
# clock and sleep drive every wait, confirm_s and submit_s bound the pane checks, compact_s bounds a whole compact.
# submitted() starts the agent's cooldown: call it as soon as the command may have run. cleared() posts the compacting
# marker.
ClearContext = collections.namedtuple("ClearContext",
                                      "gate nudge clock sleep confirm_s submit_s compact_s submitted cleared")

# ok only when the command was confirmed and the line after it submitted; reason is safe to log and page (no pane or
# server text); paged is True when the gate has already paged this refusal.
ClearOutcome = collections.namedtuple("ClearOutcome", "ok reason paged", defaults=(False,))


class RuntimeDriver(abc.ABC):
    """One harness. `runtime` is the configured SessionRuntime; a row's own server is found from it (runtime_for).

    `assume_alive` picks the answer for an ordinary row whose session server does not reply in time. The supervise
    loop sets it and gets True (has_session); the context watcher does not and gets None (session_state).
    `started_at` is when the caller last started the agent, None when it does not know. Only ready() uses it."""

    harness = None      # the registry's `harness` value

    def __init__(self, runtime, assume_alive=False, started_at=None):
        self.runtime, self.assume_alive, self.started_at = runtime, assume_alive, started_at

    @abc.abstractmethod
    def alive(self, row, now):
        """True alive, False clearly absent, None could not tell. None must never cause a start."""

    def ready(self, row, now):
        """Whether the agent inside really came up: True, False (it was looked at and has not), or None could not tell.
        It may be slow. The default asks alive(), which is all there is to know about some harnesses."""
        return self.alive(row, now)

    @abc.abstractmethod
    def uses_session_server(self, row):
        """Whether the row's session lives on a server the broker may only join, so the supervise loop has to see
        that server up before it checks or spawns the row."""

    @abc.abstractmethod
    def context_source(self, loader, pane_regex):
        """A fleetctl.context.ContextSource for this harness's rows, or None when their context cannot be read.
        `loader` has load() (this host's rows), `pane_regex` is the configured status line pattern."""

    @abc.abstractmethod
    def observe(self, row, ctx):
        """A panes.Classification of what the agent is doing. Anything unclear is UNKNOWN, never IDLE."""

    @abc.abstractmethod
    def clear(self, row, ctx):
        """Reset the agent's context, then send the boot nudge. Returns a ClearOutcome. The clear driver has already
        checked the sender, the cooldown and that no other clear runs. Send only fixed commands and ctx.nudge."""

    def compact(self, row, ctx):
        """Have the harness replace the agent's context with a summary of it. The same checks have run and the same
        rules hold as for clear(). When it is not confirmed, send nothing more, and never clear instead."""
        return ClearOutcome(False, UNSUPPORTED)

    def kind(self, row):
        """What alive() asks, for messages: `session`, or another word when it is not the row's terminal session. The
        supervise loop reads a pane only for `session`."""
        return "session"


class SessionDriver(RuntimeDriver):
    """Session existence only. Used as it is for a harness this file does not know."""

    def alive(self, row, now):
        rt = runtime_for(self.runtime, row)
        # A run_as launcher has no duplicate guard of the runtime's, so "could not tell" must stay visible there.
        if self.assume_alive and not row.get("run_as"):
            return rt.has_session(row["name"])
        return rt.session_state(row["name"])

    def uses_session_server(self, row):
        return not row.get("run_as")                    # a run_as launcher owns its account's server

    def context_source(self, loader, pane_regex):
        return None

    def observe(self, row, ctx):
        return Classification(UNKNOWN, None, UNSUPPORTED)

    def clear(self, row, ctx):
        return ClearOutcome(False, UNSUPPORTED)


def _poll_s(ctx):
    return min(ctx.gate.poll_s, 0.5)


def _await_idle(observe, ctx, command="/new"):
    """None once `observe()` reads idle, else why `command` must not be sent. A self-request arrives mid-turn: give
    that turn time to finish, but never reset unknown state. A gateway too busy to answer one read in time is
    asked again until the same deadline; any definite answer but busy ends the wait."""
    deadline = ctx.clock() + ctx.gate.idle_wait_s
    while True:
        cur = observe()
        if cur.state not in (BUSY, TIMEOUT):
            break
        left = deadline - ctx.clock()
        if left <= 0:
            return "%s refused: timed out waiting for idle (%s)" % (command, cur.detail)
        ctx.sleep(min(_poll_s(ctx), left))
    return None if cur.state == IDLE else "%s refused: %s (%s)" % (command, cur.state, cur.detail)


def _not_confirmed(command, err, reason):
    # The reason and the error are the server's text. Page only words from here.
    known = reason if reason in ("finished", "held", "timeout", "closed", "oversize") else "other"
    return ClearOutcome(False, "%s not confirmed (%s, done=%s)" % (command, "error" if err else "no error", known))


def _compact_over_socket(source, row, command, ctx, **fields):
    """compact() for a harness with a command socket. `source` is its module (codex or hermes). Listening stops when
    the server has accepted or queued the command: the summary takes minutes, and the server sees to it alone."""
    why = _await_idle(lambda: source.observe(row), ctx, command)
    if why:
        return ClearOutcome(False, why)
    lines, why = source.call(row, dict({"op": "say", "text": command, "when": "idle"}, **fields),
                             stop_on=("accepted", "held"))
    if lines is None:
        return ClearOutcome(False, "%s refused: %s" % (command, why))
    _, err, reason = control_socket.verdict(lines)
    if err and err.startswith("busy:"):
        return ClearOutcome(False, command + " busy refusal; the session was not compacted")
    # The server took the request, so whatever it answered the compact may run: cool down.
    ctx.submitted()
    if err or reason not in ("accepted", "held", "finished"):
        return _not_confirmed(command, err, reason)
    ctx.cleared()
    return ClearOutcome(True, command + " accepted")


class ClaudeCodeDriver(SessionDriver):
    harness = "claude-code"

    def ready(self, row, now):
        """The harness is the pane's foreground program and its screen is one the classifier knows."""
        rt, classifier = runtime_for(self.runtime, row), CLASSIFIERS[self.harness]()
        facts = rt.pane_facts(row["name"])
        if facts is None:
            return None
        if facts.dead:
            return False
        if not facts.command:
            return None
        if not classifier.is_harness(facts.command):
            return False
        text = rt.capture_styled(row["name"])
        if text is None:
            return None
        cur = classifier.classify(text)
        if cur.state in (IDLE, BUSY, DIALOG, UNSENT):
            return True
        return False if cur.exact else None             # not exact: there is something, but it cannot be read safely

    def context_source(self, loader, pane_regex):
        from fleetctl import context                    # here, because context.py imports this module
        # The pane source only knows a name: route it to that row's own session server.
        return context.PaneRegexContextSource(RowRoutedRuntime(self.runtime, loader.load), pane_regex)

    def observe(self, row, ctx):
        return ctx.gate.observe(row["name"])

    def clear(self, row, ctx):
        name = row["name"]
        sent = ctx.gate.deliver(name, CLEAR_COMMAND)
        if not sent.ok:
            return ClearOutcome(False, sent.reason, paged=True)
        ctx.submitted()
        cur = self._confirm_cleared(name, ctx)
        if cur.state != IDLE:
            return ClearOutcome(False, "/clear was submitted but the pane did not come back to an empty prompt "
                                       "(%s: %s)" % (cur.state, cur.detail))
        log.info("fleetctl clear: %s: /clear confirmed", name)
        ctx.cleared()
        failed = self._send_line(name, ctx.nudge, "boot nudge", ctx)
        if failed:
            return failed
        return ClearOutcome(True, "cleared and nudged")

    def compact(self, row, ctx):
        name = row["name"]
        sent = ctx.gate.deliver(name, COMPACT_COMMAND)
        if not sent.ok:
            return ClearOutcome(False, sent.reason, paged=True)
        ctx.submitted()
        deadline = ctx.clock() + ctx.compact_s
        cur = self._await_busy(name, ctx)
        if cur.state != BUSY:
            return ClearOutcome(False, "/compact was submitted but the pane was not seen working on it (%s: %s)"
                                % (cur.state, cur.detail))
        # Text typed in the meantime does not matter: the gate clears it before it types the next line.
        cur = ctx.gate.wait_idle(name, max(deadline - ctx.clock(), 0))
        if cur.state not in (IDLE, UNSENT):
            return ClearOutcome(False, "/compact was submitted but the pane did not go idle again (%s: %s)"
                                % (cur.state, cur.detail))
        log.info("fleetctl clear: %s: /compact confirmed", name)
        ctx.cleared()
        failed = self._send_line(name, RESUME_LINE, "resume line", ctx)
        if failed:
            return failed
        return ClearOutcome(True, "compacted and resumed")

    def _await_busy(self, name, ctx):
        """Wait up to confirm_s for the pane to work on /compact and return the last read, BUSY only then. A busy pane
        with the command still in its prompt works on something else. A dialog seen twice ends the wait early."""
        deadline = ctx.clock() + min(ctx.confirm_s, ctx.compact_s)
        prev = None
        while True:
            cur = ctx.gate.observe(name)
            if cur.state == BUSY:
                if cur.composer != COMPACT_COMMAND:
                    return cur
                cur = cur._replace(state=UNSENT, detail="the command is still in the prompt")
            if (prev is not None and cur.state == prev.state == DIALOG) or ctx.clock() >= deadline:
                return cur
            prev = cur
            ctx.sleep(_poll_s(ctx))

    def _send_line(self, name, text, what, ctx):
        """Type one fixed line and see it submitted. None when it was, else the ClearOutcome."""
        sent = ctx.gate.deliver(name, text)
        if not sent.ok:
            return ClearOutcome(False, what + ": " + sent.reason, paged=True)
        cur = self._submitted(name, ctx)
        if cur is not None and self._may_retry_enter(cur, text):
            # Enter did not take. Pressing it again is only safe on an idle prompt holding exactly the line.
            log.warning("fleetctl clear: %s: %s still in the prompt, pressing Enter once more", name, what)
            cur = self._submitted(name, ctx) if ctx.gate.runtime.send_keys(name, "Enter") else cur
        if cur is None:
            return None
        why = "it is still in the prompt" if self._holds(cur, text) else "the pane is %s (%s)" % (cur.state, cur.detail)
        return ClearOutcome(False, "the %s was typed but not seen submitted: %s" % (what, why))

    def _confirm_cleared(self, name, ctx):
        """Wait up to confirm_s for two IDLE reads in a row and return the last read. A prompt still showing the
        command right after Enter is waited through; a dialog seen twice ends the wait early (it will not go away
        by itself)."""
        deadline = ctx.clock() + ctx.confirm_s
        prev = None
        while True:
            cur = ctx.gate.observe(name)
            if prev is not None and cur.state == prev.state and cur.state in (IDLE, DIALOG):
                return cur
            if ctx.clock() >= deadline:
                if cur.state == IDLE:
                    return cur._replace(state=TIMEOUT, detail="only one idle read before the deadline")
                return cur
            prev = cur
            ctx.sleep(_poll_s(ctx))

    def _holds(self, cur, text):
        # BUSY counts too: the classifier reports BUSY with text still queued in the prompt, which is not sent.
        return cur.state in (UNSENT, BUSY) and cur.exact and cur.composer == text

    def _may_retry_enter(self, cur, text):
        # Narrower than _holds: a BUSY pane with the line queued is still not submitted, but an Enter
        # there would land while the agent works, so it is refused and paged instead of retried. A dim part was
        # drawn by the harness, not typed, so Enter would submit something else.
        return cur.state == UNSENT and cur.exact and not cur.dim and cur.composer == text

    def _submitted(self, name, ctx):
        """None once the typed line has left the prompt: an empty prompt, idle or busy. A busy pane is not proof on its
        own, since text typed while the agent works stays queued in the prompt. Otherwise the last read at the
        deadline (still holding the line, or anything unclear)."""
        deadline = ctx.clock() + ctx.submit_s
        while True:
            cur = ctx.gate.observe(name)
            if cur.state == IDLE or (cur.state == BUSY and cur.composer == ""):
                return None
            if ctx.clock() >= deadline:
                return cur
            ctx.sleep(_poll_s(ctx))


class CodexDriver(SessionDriver):
    """An ordinary row is a session like any other. With run_as the account's tmux is deliberately inaccessible, so
    codex-driver's socket and heartbeat answer instead."""
    harness = "codex"

    def alive(self, row, now):
        return codex.alive(row, now) if row.get("run_as") else super().alive(row, now)

    def ready(self, row, now):
        if not row.get("codex_state_dir"):              # no status file to compare: nothing but alive() to go by
            return super().ready(row, now)
        return codex.ready(row, now, self.started_at)

    def context_source(self, loader, pane_regex):
        from fleetctl import context
        return context.CodexContextSource(loader, self.runtime)

    def observe(self, row, ctx):
        return codex.observe(row)

    def clear(self, row, ctx):
        why = _await_idle(lambda: codex.observe(row), ctx)
        if why:
            return ClearOutcome(False, why)
        tid0 = codex.thread_id(row)
        lines, why = codex.call(row, {"op": "say", "text": "/new", "when": "idle", "boot": ctx.nudge},
                                stop_on="held")
        boot = any(d.get("type") == "boot" for d in lines or [])
        accepted, err, reason = codex.verdict(lines)
        if accepted or boot:
            ctx.submitted()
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
                return ClearOutcome(False, why + "; session reset was not confirmed")
            ctx.submitted()
            # No boot acknowledgement: the reset succeeded, but its nudge still needs submitting.
            nudged, why = codex.call(row, {"op": "say", "text": ctx.nudge}, stop_on="accepted")
            acc, error, _ = codex.verdict(nudged)
            if not acc or error:
                return ClearOutcome(False, "reset confirmed but boot nudge was not accepted")
        ctx.cleared()
        return ClearOutcome(True, "reset confirmed and boot nudge queued by codex-driver")

    def compact(self, row, ctx):
        return _compact_over_socket(codex, row, COMPACT_COMMAND, ctx)

    def kind(self, row):
        return "driver" if row.get("run_as") else "session"


class HermesDriver(RuntimeDriver):
    """A gateway service: it has no tmux session, with or without run_as."""
    harness = "hermes"

    def alive(self, row, now):
        return hermes.alive(row)

    def uses_session_server(self, row):
        return False

    def context_source(self, loader, pane_regex):
        from fleetctl import context
        return context.HermesContextSource(loader)

    def observe(self, row, ctx):
        return hermes.observe(row)

    def clear(self, row, ctx):
        why = _await_idle(lambda: hermes.observe(row), ctx)
        if why:
            return ClearOutcome(False, why)
        lines, why = hermes.call(row, {"op": "say", "text": "/new", "when": "idle", "silent": True},
                                 stop_on="held")
        if lines is None:
            return ClearOutcome(False, "/new refused: " + why)
        _, err, reason = control_socket.verdict(lines)
        if err and err.startswith("busy:"):
            return ClearOutcome(False, "/new busy refusal; the session was not reset")
        # The gateway took the request, so whatever it answered the reset may have run: cool down.
        ctx.submitted()
        # held: a turn started after the idle read, and /new runs when it ends.
        if err or reason not in ("finished", "held"):
            return _not_confirmed("/new", err, reason)
        if not self._send_nudge(row, ctx):
            return ClearOutcome(False, "reset accepted but boot nudge was not accepted")
        ctx.cleared()
        return ClearOutcome(True, "reset accepted and boot nudge queued by the gateway")

    def _send_nudge(self, row, ctx):
        """Send the boot nudge and return whether the gateway took it. silent: the start-up turn runs in the operator's
        chat, and nobody asked for its reply. Only a busy refusal is sent again, once the gateway is idle, for up to
        idle_wait_s: after any other answer the nudge may have run already."""
        deadline = ctx.clock() + ctx.gate.idle_wait_s
        while True:
            lines, _ = hermes.call(row, {"op": "say", "text": ctx.nudge, "when": "idle", "silent": True},
                                   stop_on=("accepted", "held"))
            accepted, err, reason = control_socket.verdict(lines)
            if not err:
                return accepted or reason == "held"
            if not err.startswith("busy:") or ctx.clock() >= deadline:
                return False
            ctx.sleep(_poll_s(ctx))
            if _await_idle(lambda: hermes.observe(row), ctx, "boot nudge"):
                return False

    def compact(self, row, ctx):
        return _compact_over_socket(hermes, row, "/compress", ctx, silent=True)

    def kind(self, row):
        return "gateway"


DRIVERS = {cls.harness: cls for cls in (ClaudeCodeDriver, CodexDriver, HermesDriver)}


def harness_of(row):
    return row.get("harness", DEFAULT_HARNESS)


def driver_for(row, runtime, assume_alive=False, started_at=None):
    """The RuntimeDriver for one registry row."""
    return DRIVERS.get(harness_of(row), SessionDriver)(runtime, assume_alive, started_at)


def context_sources(loader, runtime, pane_regex):
    """{harness: ContextSource} for every harness whose context can be read. Raises ValueError or re.error on a bad
    `pane_regex`."""
    sources = {name: cls(runtime).context_source(loader, pane_regex) for name, cls in DRIVERS.items()}
    return {name: source for name, source in sources.items() if source is not None}

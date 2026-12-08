"""fleetctl/panes.py: read an agent's pane and decide whether it is safe to type into, then type only fixed text.

Two pieces:

- A `PaneClassifier` turns captured pane text into one of five states: IDLE (an empty prompt, nothing running),
  BUSY (the agent is working), DIALOG (a menu or permission prompt is up), UNSENT (an idle prompt with text in
  it that was never sent) or UNKNOWN (anything else). Each harness gets its own classifier; `ClaudeCodeClassifier`
  is the shipped one. A classifier only reads text and never touches the pane.
- A `PaneGate` drives one session through a `SessionRuntime` with those states. It waits for idle, force-clears
  unsent text, and types a command only when it is one of a fixed set of constants. Anything unexpected (no such
  session, a dead pane, a process that is not the harness, a dialog, a pane that never goes idle, a clear that
  did not take) refuses the action and pages through a caller-supplied callable. It never guesses.

The security model: nothing read from a pane, a message or a registry row is ever typed into a pane. The gate
types only strings in its `allowed` set (by default just `/clear`) and the classifier's fixed clear keys.

Unsent text never blocks: it is cleared, not waited on. A pane left in tmux copy mode is taken out of it first.

Off by default. Only the clear driver (fleetctl/clear.py, FLEETCTL_CLEAR) builds a PaneGate.
"""
import abc
import collections
import logging
import math
import os
import re
import time

log = logging.getLogger("eph-broker.fleetctl")

IDLE = "idle"
BUSY = "busy"
DIALOG = "dialog"
UNSENT = "unsent"
UNKNOWN = "unknown"
STATES = (IDLE, BUSY, DIALOG, UNSENT, UNKNOWN)
# Not a classifier state: what PaneGate.wait_idle() answers when no two reads in a row agreed before its deadline.
TIMEOUT = "timeout"

# state is one of STATES (or TIMEOUT from wait_idle); composer is the unsent prompt text with its spaces and line
# breaks kept (empty when IDLE, None when no prompt was found); detail is a short reason, safe to log or page (it
# never holds pane text); exact is False when the screen cannot show the composer's exact contents (for example
# spaces hidden in a box's padding), so a caller must not treat the composer as a byte-exact read.
Classification = collections.namedtuple("Classification", "state composer detail exact", defaults=(True,))

# ok is True only when the action happened; state is the last classification's state (or None when the pane
# could not be read at all); reason says why it was refused.
GateResult = collections.namedtuple("GateResult", "ok state reason")

DEFAULT_IDLE_WAIT_S = 30.0
DEFAULT_POLL_S = 1.0
DEFAULT_ALLOWED = ("/clear",)


class PaneClassifier(abc.ABC):
    """Reads captured pane text for one harness. Subclasses set the class constants and implement classify()."""

    # The harness name, as FLEETCTL_PANE_CLASSIFIER spells it.
    harness = ""
    # Key names that clear one line of the prompt (sent through SessionRuntime.send_keys). They must be harmless on
    # an empty prompt, since the gate may send them more than once.
    clear_keys = ()
    # Regex the pane's foreground command must fully match for the pane to count as this harness.
    process_re = r""

    def is_harness(self, command):
        """True when `command` (PaneFacts.command) is this harness's process."""
        return bool(command) and re.fullmatch(self.process_re, command) is not None

    @abc.abstractmethod
    def classify(self, text):
        """A Classification for captured pane text (None or empty text is UNKNOWN). Must not raise."""


# Claude Code ------------------------------------------------------------------------------------------------

# Prompt chrome is drawn from column 0. Typed text never is: every composer line after the first starts with the
# continuation indent, so a rule or a marker inside the composer can never match these and pose as a boundary.
_RULE = re.compile(r"^─{8,}\s*$")                             # the line above and below the 2.x prompt
_BOX_TOP = re.compile(r"^╭─+╮\s*$")
_BOX_BOTTOM = re.compile(r"^╰─+╯\s*$")
_BOX_LINE = re.compile(r"^│(.*)│\s*$")
# The prompt marker, one separator space, then what was typed (kept as is, spaces included). In the ruled prompt
# the marker sits at column 0; inside a box it follows the box's one-space left pad.
_RULED_PROMPT = re.compile(r"^()[>❯](?: (.*))?$", re.DOTALL)
_BOXED_PROMPT = re.compile(r"^( ?)[>❯](?: (.*))?$", re.DOTALL)
# Composer text that looks like prompt chrome (a rule or a box corner). Such a read is never trusted as exact.
_CHROME_LIKE = re.compile(r"─{3,}|[╭╮╰╯]")
_BUSY_HINT = re.compile(r"\besc to interrupt\b", re.IGNORECASE)
# The working spinner: a glyph, a verb ending in an ellipsis ("✻ Pondering…"). The done line ("✻ Worked for 3s")
# has no ellipsis.
_SPINNER = re.compile(r"^\s*[·✢✳✶✻✽*]\s+\S[^…]{0,40}…")
# A highlighted menu option ("❯ 1. Yes") and the menu footers Claude Code draws under a dialog.
_OPTION_CURSOR = re.compile(r"^\s*[│\s]*[❯>]\s*\d+\.\s+\S")
_DIALOG_FOOTER = re.compile(r"\b(esc to cancel|enter to (confirm|select)|esc to exit)\b", re.IGNORECASE)
# The fresh-session hint drawn dim inside an empty prompt. capture-pane drops the dim attribute, so match it.
_PLACEHOLDER = re.compile(r'^Try "[^"\n]*"$')
_AMBIGUOUS = "ambiguous"                                        # _find_prompt's answer for an untrustworthy screen


class ClaudeCodeClassifier(PaneClassifier):
    """Claude Code's terminal UI. Handles the boxed prompt (`╭─╮ │ > │ ╰─╯`) and the 2.x ruled prompt (a `❯` line
    between two `─` rules).

    Rules, checked in this order on the bottom `tail` lines of the pane:

    1. No prompt found: DIALOG if a highlighted numbered option or a dialog footer is showing, else UNKNOWN.
       Claude Code hides the prompt while a dialog is up, so numbered prose in the transcript above a visible
       prompt is never read as a dialog.
    2. A working hint ("esc to interrupt", or a spinner line ending in an ellipsis) between the last transcript
       line and the prompt: BUSY, even with text queued in the prompt.
    3. Text in the prompt: UNSENT. Spaces and blank lines count as text: only the UI's own padding (the marker
       and its separator space, the continuation indent, the box border and the box's right fill) is removed.
    4. Otherwise IDLE.

    The composer is exact in the ruled prompt, which draws nothing after the text. The boxed prompt pads every line
    out to its right border, so typed trailing spaces cannot be told from the padding: its classifications carry
    exact=False. A continuation line that does not start with the prompt's indent is not exact either, and neither
    is a composer holding text that looks like prompt chrome (a rule or a box corner).

    Composer text must never be able to pose as a prompt. Rules, box borders and the ruled prompt's marker only
    count at column 0, where typed text never lands, and a screen showing a second rule-plus-marker pair above the
    one found is ambiguous and reads as UNKNOWN, so the gate refuses rather than trusting either reading.

    Assumes the default (emacs-style) prompt keys. One clear pass works from any cursor position: end-of-line,
    kill-to-end (which joins the next line when at the end of one), forward delete (the same join, for builds where
    the kill does not), delete-to-line-start, then a backspace to pull up the line above. Each pass removes at
    least one line or all the text on it, wherever the cursor started. A vim-mode prompt is not supported.
    """

    harness = "claude-code"
    clear_keys = ("C-e", "C-k", "DC", "C-u", "BSpace")
    # `claude`, `node` for an npm install, or a bare version (`2.1.30`) for the native installer's binary.
    process_re = r"claude|node|\d+\.\d+\.\d+"

    def __init__(self, tail=40):
        self.tail = tail

    def classify(self, text):
        try:
            return self._classify(text)
        except Exception as e:                      # a classifier bug must refuse, not crash the caller
            log.exception("claude-code classifier failed")
            return Classification(UNKNOWN, None, "classifier error: %s" % type(e).__name__)

    def _classify(self, text):
        if not text or not text.strip():
            return Classification(UNKNOWN, None, "empty pane")
        raw = text.splitlines()
        while raw and not raw[-1].strip():
            raw.pop()
        lines = [ln.rstrip() for ln in raw]         # for matching UI chrome; composer text comes from `raw`
        # The prompt is looked for in the bottom `tail` lines; the ambiguity check sees the whole capture.
        found = self._find_prompt(lines, raw, max(0, len(lines) - self.tail))
        if found == _AMBIGUOUS:
            return Classification(UNKNOWN, None, "more than one prompt boundary on screen", False)
        if found is None:
            if any(_OPTION_CURSOR.match(ln) for ln in lines[-15:]):
                return Classification(DIALOG, None, "menu option highlighted, no prompt")
            if any(_DIALOG_FOOTER.search(ln) for ln in lines[-6:]):
                return Classification(DIALOG, None, "dialog footer, no prompt")
            return Classification(UNKNOWN, None, "no prompt found")
        start, composer, exact = found
        # The spinner sits just above the prompt; only the few lines there count, so transcript text that
        # happens to say "esc to interrupt" further up does not make the pane look busy.
        for ln in lines[max(0, start - 4):start]:
            if _BUSY_HINT.search(ln) or _SPINNER.match(ln):
                return Classification(BUSY, composer, "working indicator above the prompt", exact)
        if composer:
            return Classification(UNSENT, composer, "unsent text in the prompt", exact)
        return Classification(IDLE, "", "empty prompt", exact)

    def _find_prompt(self, lines, raw, lo):
        """(index of the prompt's top line, prompt text, exact) for the lowest prompt in lines[lo:], None when there
        is none, or _AMBIGUOUS when the screen does not show a single trusted prompt boundary."""
        for i in range(len(lines) - 1, lo - 1, -1):
            if _BOX_BOTTOM.match(lines[i]):
                return self._boxed(lines, i, lo)
            if _RULE.match(lines[i]):
                return self._ruled(lines, raw, i, lo)
        return None

    @staticmethod
    def _composer(body, padded, marker):
        """(prompt text, exact) from the prompt's lines, or None when the first line is not a prompt. Removes only
        the UI's padding: the marker and its separator, the continuation indent, and with `padded` (a box) the
        right fill. Everything else, leading and trailing spaces and blank lines, is kept."""
        m = marker.match(body[0])
        if not m:
            return None
        indent = len(m.group(1)) + 2                # continuation lines line up under the first typed character
        parts = [m.group(2) or ""]
        exact = not padded
        for ln in body[1:]:
            if ln[:indent].strip():                 # text where the indent should be: the layout is not understood
                exact = False
                parts.append(ln.strip())
            else:
                parts.append(ln[indent:])
        if padded:
            parts = [p.rstrip() for p in parts]
        text = "\n".join(parts)
        if _CHROME_LIKE.search(text):               # typed text that mimics the prompt's own borders
            exact = False
        if _PLACEHOLDER.fullmatch(text):
            return "", exact
        return text, exact

    def _boxed(self, lines, bottom, lo):
        body = []
        for j in range(bottom - 1, lo - 1, -1):
            if _BOX_TOP.match(lines[j]):
                if not body:
                    return None
                body.reverse()
                found = self._composer(body, padded=True, marker=_BOXED_PROMPT)
                return None if found is None else (j,) + found
            m = _BOX_LINE.match(lines[j])
            if not m:
                return None
            body.append(m.group(1))
        return None

    def _ruled(self, lines, raw, bottom, lo):
        for j in range(bottom - 1, lo - 1, -1):
            if _RULE.match(lines[j]):
                body = raw[j + 1:bottom]
                if not body:
                    return None
                found = self._composer(body, padded=False, marker=_RULED_PROMPT)
                if found is None:
                    return None
                # A second rule-plus-marker pair higher up means the pair just found may be typed text, or the real
                # prompt sits above it. Neither reading can be trusted.
                for k in range(j - 1, -1, -1):
                    if _RULE.match(lines[k]) and _RULED_PROMPT.match(raw[k + 1]):
                        return _AMBIGUOUS
                return (j,) + found
        return None


CLASSIFIERS = {ClaudeCodeClassifier.harness: ClaudeCodeClassifier}


# The gate ---------------------------------------------------------------------------------------------------

def _log_page(name, reason):
    log.error("fleetctl pane gate: %s: %s", name, reason)


class PaneGate:
    """Safety gates around one SessionRuntime for one harness.

    `page(name, reason)` is called once for every refusal; the default only logs. `allowed` is the fixed set of
    strings deliver() may type. `clock` and `sleep` are injectable for tests."""

    def __init__(self, runtime, classifier, page=None, allowed=DEFAULT_ALLOWED, idle_wait_s=DEFAULT_IDLE_WAIT_S,
                 poll_s=DEFAULT_POLL_S, clear_passes=12, clock=time.monotonic, sleep=time.sleep):
        self.runtime = runtime
        self.classifier = classifier
        self.page = page or _log_page
        self.allowed = frozenset(allowed)
        for text in self.allowed:
            if not isinstance(text, str) or not text or any(ord(c) < 32 or ord(c) == 127 for c in text):
                raise ValueError("pane gate: allowed text must be a non-empty single line, got %r" % (text,))
        self.idle_wait_s = idle_wait_s
        self.poll_s = poll_s
        self.clear_passes = clear_passes
        self.clock = clock
        self.sleep = sleep

    def _refuse(self, name, state, reason):
        try:
            self.page(name, reason)
        except Exception:
            log.exception("fleetctl pane gate: page for %s failed", name)
        return GateResult(False, state, reason)

    def observe(self, name):
        """Classify the session's pane, after checking it exists, is alive and runs the harness."""
        facts = self.runtime.pane_facts(name)
        if facts is None:
            return Classification(UNKNOWN, None, "no such session or the runtime did not answer")
        if facts.dead:
            return Classification(UNKNOWN, None, "pane is dead")
        if not self.classifier.is_harness(facts.command):
            return Classification(UNKNOWN, None, "foreground process %r is not %s"
                                  % (facts.command, self.classifier.harness))
        text = self.runtime.capture_pane(name)
        if text is None:
            return Classification(UNKNOWN, None, "pane could not be read")
        return self.classifier.classify(text)

    def wait_idle(self, name, timeout_s=None):
        """Poll until the pane is IDLE or UNSENT on two reads in a row, and return that classification. Returns
        early on a DIALOG seen twice in a row (a dialog does not go away by itself). When the time runs out before
        two reads agree, returns a TIMEOUT classification, never the last read: one idle read is not enough."""
        deadline = self.clock() + (self.idle_wait_s if timeout_s is None else timeout_s)
        prev = None
        while True:
            cur = self.observe(name)
            if prev is not None and cur.state == prev.state and cur.state in (IDLE, UNSENT, DIALOG):
                return cur
            if self.clock() >= deadline:
                return Classification(TIMEOUT, None, "no two matching reads before the deadline (last read: %s, %s)"
                                      % (cur.state, cur.detail), False)
            prev = cur
            self.sleep(self.poll_s)

    def force_clear(self, name):
        """Empty the prompt with the classifier's fixed clear keys. GateResult ok only when a fresh read shows an
        empty prompt. Pages on failure."""
        if not self.runtime.exit_copy_mode(name):
            return self._refuse(name, None, "could not take the pane out of copy mode")
        last = None
        for _ in range(self.clear_passes + 1):
            cur = self.observe(name)
            if cur.state == IDLE:
                return GateResult(True, IDLE, "prompt is empty")
            if cur.state != UNSENT:
                return self._refuse(name, cur.state, "force-clear: pane is %s (%s)" % (cur.state, cur.detail))
            if last is not None and cur.composer == last:
                return self._refuse(name, UNSENT, "force-clear: the prompt did not change after the clear keys")
            last = cur.composer
            if not self.runtime.send_keys(name, *self.classifier.clear_keys):
                return self._refuse(name, UNSENT, "force-clear: sending the clear keys failed")
            self.sleep(min(self.poll_s, 0.2))
        return self._refuse(name, UNSENT, "force-clear: prompt still has text after %d passes" % self.clear_passes)

    def deliver(self, name, text):
        """Type one fixed command into the pane and submit it, behind every gate:

        refuse unless `text` is in `allowed`; leave copy mode; wait for idle; clear unsent text; type the text;
        check the prompt holds exactly that text, spaces and line breaks included, on a screen that shows them;
        press Enter. Any other outcome, including a wait that timed out, refuses and pages."""
        if text not in self.allowed:
            # Never echo the refused text: it may come from untrusted input.
            return self._refuse(name, None, "refused to type text that is not one of the fixed commands")
        if not self.runtime.exit_copy_mode(name):
            return self._refuse(name, None, "could not take the pane out of copy mode")
        cur = self.wait_idle(name)
        if cur.state in (IDLE, UNSENT) and not cur.exact:
            return self._refuse(name, cur.state, "the prompt's exact contents cannot be read from this screen")
        if cur.state == UNSENT:
            cleared = self.force_clear(name)
            if not cleared.ok:
                return cleared
        elif cur.state != IDLE:
            return self._refuse(name, cur.state, "pane is not idle: %s (%s)" % (cur.state, cur.detail))
        if not self.runtime.send_literal(name, text):
            return self._refuse(name, IDLE, "typing the command failed")
        self.sleep(min(self.poll_s, 0.2))       # let the harness redraw the prompt before reading it back
        typed = self.observe(name)
        if typed.state != UNSENT or not typed.exact or typed.composer != text:
            reason = ("the prompt did not hold exactly the command after typing it (%s), did not submit"
                      % typed.state)
            cleared = self.force_clear(name)
            if not cleared.ok:                  # force_clear has paged already: one page per refusal
                return cleared._replace(reason=reason + "; " + cleared.reason)
            return self._refuse(name, typed.state, "the prompt did not hold exactly the command after typing it"
                                " (%s), cleared it and did not submit" % typed.state)
        if not self.runtime.send_keys(name, "Enter"):
            return self._refuse(name, UNSENT, "pressing Enter failed")
        log.info("fleetctl pane gate: %s: submitted %s", name, text)
        return GateResult(True, UNSENT, "submitted")


def _idle_wait_s():
    raw = os.environ.get("FLEETCTL_IDLE_WAIT_S", "").strip()
    if not raw:
        return DEFAULT_IDLE_WAIT_S
    try:
        value = float(raw)
    except ValueError:
        value = 0
    if not math.isfinite(value) or value <= 0:
        log.error("fleetctl config: FLEETCTL_IDLE_WAIT_S=%r is not a finite positive number, using %s",
                  raw, DEFAULT_IDLE_WAIT_S)
        return DEFAULT_IDLE_WAIT_S
    return value


def classifier_from_env():
    """The configured PaneClassifier. Raises ValueError for an unknown FLEETCTL_PANE_CLASSIFIER."""
    kind = os.environ.get("FLEETCTL_PANE_CLASSIFIER", "claude-code").strip() or "claude-code"
    if kind not in CLASSIFIERS:
        raise ValueError("fleetctl config: unknown FLEETCTL_PANE_CLASSIFIER %r (known: %s)"
                         % (kind, ", ".join(sorted(CLASSIFIERS))))
    return CLASSIFIERS[kind]()


def pane_gate_from_env(runtime, page=None, allowed=DEFAULT_ALLOWED):
    """A PaneGate over `runtime` with the configured classifier and idle wait."""
    return PaneGate(runtime, classifier_from_env(), page=page, allowed=allowed, idle_wait_s=_idle_wait_s())

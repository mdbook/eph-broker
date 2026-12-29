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

Unsent text that stays the same never blocks: it is cleared. Text that is still changing is waited on, since someone
is typing it. A pane left in tmux copy mode is taken out of it first.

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
# The detail of a BUSY pane whose turn has ended while a background task still runs.
BACKGROUND_TASK = "a background task is running"
# Not a classifier state: what PaneGate.wait_idle() answers when no two reads in a row agreed before its deadline.
TIMEOUT = "timeout"

# state is one of STATES (or TIMEOUT from wait_idle); composer is the unsent prompt text with its leading and inner
# spaces and line breaks kept (empty when IDLE, None when no prompt was found); detail is a short reason, safe to log
# or page (it never holds pane text); exact is False when the screen cannot show the composer's exact contents (for
# example a boxed prompt), so a caller must not treat the composer as an exact read. Plain spaces at the end of a
# prompt line are never in the composer and do not make it inexact: they cannot be told from the UI's padding. dim is
# True when part of the composer is drawn dim, so the UI and not the typist may have put it there.
Classification = collections.namedtuple("Classification", "state composer detail exact dim", defaults=(True, False))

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
        """A Classification for captured pane text (None or empty text is UNKNOWN). The text comes from
        SessionRuntime.capture_styled, so it may hold escape sequences (see read_styles). Must not raise."""

    def above_prompt(self, text):
        """The last lines above the prompt in captured pane text, without styles, or None when they cannot be told
        from the rest of the screen. The supervise loop compares a digest of them between sweeps to see whether the
        agent did anything. It is pane text: never log, store or send it. Must not raise. The default is None, so
        an agent on a harness without this is never judged stalled."""
        return None

    def stopped(self, text):
        """Whether the harness itself ended the agent's turn early and the agent now sits idle until someone writes to
        it. The supervise loop then wakes it with a message. Must not raise. The default is False: never woken."""
        return False


# Styled captures ---------------------------------------------------------------------------------------------

# What a styled tmux capture may hold besides text: style codes (SGR), OSC 8 links, and the SO/SI charset shifts.
_SEQUENCE = re.compile(r"\x1b\[([0-9;:]*)m"
                       r"|\x1b\]8;[^;\x00-\x1f\x7f-\x9f]*;[^\x00-\x1f\x7f-\x9f]*(?:\x1b\\|\x07)"
                       r"|[\x0e\x0f]")
_LEFTOVER = re.compile(r"[\x1b\x80-\x9f]")                      # any other or broken sequence, 8-bit forms included
_COLOR_ARGS = {"5": 1, "2": 3}                                  # 38;5;N and 38;2;R;G;B


def _dim_after(params, dim):
    """Whether text is dim after the style code `ESC[<params>m`, given whether it was before. None when the code is
    not understood. The numbers of an extended color are skipped, so its 2 is never read as dim."""
    codes = params.split(";")
    i = 0
    while i < len(codes):
        code, colon, sub = codes[i].partition(":")
        i += 1
        if colon:                                   # `4:3` (an underline style) or `38:2::R:G:B`: self-contained
            if code not in ("4", "38", "48", "58") or not sub[:1].isdigit():
                return None
        elif code in ("38", "48", "58"):
            count = _COLOR_ARGS.get(codes[i]) if i < len(codes) else None
            args = codes[i + 1:i + 1 + (count or 0)]
            if count is None or len(args) != count or not all(a.isdigit() for a in args):
                return None
            i += 1 + count
        elif len(code) > 3:
            return None
        else:
            number = int(code or 0)
            if number == 2:
                dim = True
            elif number in (0, 22):
                dim = False
    return dim


def read_styles(text):
    """(plain text, dim mask) for a styled capture, or None when it holds a sequence that is not understood. The
    mask has one character per character of the plain text: "1" where it is drawn dim, "0" elsewhere. A style
    carries across line ends, as tmux writes it. Text without sequences comes back unchanged."""
    plain, mask, dim, at = [], [], False, 0
    for m in _SEQUENCE.finditer(text):
        plain.append(text[at:m.start()])
        mask.append(("1" if dim else "0") * (m.start() - at))
        at = m.end()
        if m.group(1) is not None:
            dim = _dim_after(m.group(1), dim)
            if dim is None:
                return None
    plain.append(text[at:])
    mask.append(("1" if dim else "0") * (len(text) - at))
    plain = "".join(plain)
    return None if _LEFTOVER.search(plain) else (plain, "".join(mask))


# Claude Code ------------------------------------------------------------------------------------------------

# Prompt chrome is drawn from column 0. Typed text never is: every composer line after the first starts with the
# continuation indent, so a rule or a marker inside the composer can never match these and pose as a boundary.
_RULE = re.compile(r"^─{8,}\s*$")                             # the line above and below the 2.x prompt
_BOX_TOP = re.compile(r"^╭─+╮\s*$")
_BOX_BOTTOM = re.compile(r"^╰─+╯\s*$")
_BOX_LINE = re.compile(r"^│(.*)│\s*$")
# The prompt marker, one separator (a space, or the non-breaking space newer builds draw), then what was typed
# (kept as is, spaces of either kind included). In the ruled prompt the marker sits at column 0; inside a box it
# follows the box's one-space left pad.
_RULED_PROMPT = re.compile(r"^()[>❯](?:[ \u00a0](.*))?$", re.DOTALL)
_BOXED_PROMPT = re.compile(r"^( ?)[>❯](?:[ \u00a0](.*))?$", re.DOTALL)
# Composer text that looks like prompt chrome (a rule or a box corner). Such a read is never trusted as exact.
_CHROME_LIKE = re.compile(r"─{3,}|[╭╮╰╯]")
# The working spinner above the prompt: a glyph, then a verb ending in an ellipsis ("✻ Pondering…") or a line with
# the interrupt hint. The done line ("✻ Worked for 3s") has neither. The hint without the glyph is transcript text.
_SPINNER = re.compile(r"^\s*[·✢✳✶✻✽*]\s+\S(?:[^…]{0,40}…|.*\besc to interrupt\b)", re.IGNORECASE)
# The same line at column 0, where the live spinner is drawn: the verb may be a whole task title of any length.
_SPINNER_ROW = re.compile(r"^[·✢✳✶✻✽*]\s+\S[^…]*…")
# A row of the task list Claude Code draws between the spinner and the prompt.
_TASK_ROW = re.compile(r"^\s+(?:⎿\s+)?[☐☒◻◼✔]\s+\S")
# The footer below the prompt, matched as one text so a hint wrapped on a narrow pane still counts.
_FOOTER_BUSY = re.compile(r"\besc\s+to\s+interrupt\b", re.IGNORECASE)
# Background tasks in the footer: a "·"-separated count ("1 shell", "2 local agents") or the hint to manage them.
_FOOTER_TASKS = re.compile(r"(?:^|·)\s*[1-9]\d*\s+(?:[\w-]+\s+){0,2}(?:shell|monitor|agent|task|teammate|workflow)s?"
                           r"\s*(?:·|$)|↓\s+to\s+manage\b", re.IGNORECASE | re.MULTILINE)
# A highlighted menu option ("❯ 1. Yes") and the menu footers Claude Code draws under a dialog.
_OPTION_CURSOR = re.compile(r"^\s*[│\s]*[❯>]\s*\d+\.\s+\S")
_DIALOG_FOOTER = re.compile(r"\b(esc to cancel|enter to (confirm|select)|esc to exit)\b", re.IGNORECASE)
# The fresh-session hint inside an empty prompt, matched by its words so it counts even when it is not drawn dim.
_PLACEHOLDER = re.compile(r'^Try "[^"\n]*"$')
# The banner Claude Code ends a turn with when its auto-mode check cannot be reached, and how many lines above the
# prompt it may be. It starts its line, after a glyph or indent at most; a quote or a prompt marker before it means
# someone is only quoting it.
_AUTOMODE_BANNER = re.compile(r"""^[^\w\n>❯"'`]*Auto\s+mode\s+is\s+unavailable\b""", re.MULTILINE)
_AUTOMODE_LINES = 15
_AMBIGUOUS = "ambiguous"                                        # _find_prompt's answer for an untrustworthy screen


class ClaudeCodeClassifier(PaneClassifier):
    """Claude Code's terminal UI. Handles the boxed prompt (`╭─╮ │ > │ ╰─╯`) and the 2.x ruled prompt (a `❯` line
    between two `─` rules).

    Escape sequences are read for the dim attribute and stripped first (read_styles), so every rule matches plain
    text. A sequence that is not understood makes the screen UNKNOWN.

    Rules, checked in this order on the bottom `tail` lines of the pane:

    1. No prompt found: DIALOG if a highlighted numbered option or a dialog footer is showing, else UNKNOWN.
       Claude Code hides the prompt while a dialog is up, so numbered prose in the transcript above a visible
       prompt is never read as a dialog.
    2. A spinner line above the prompt, or "esc to interrupt" in the footer below it: BUSY, even with text queued in
       the prompt. A task list of any length and queued messages may sit between the spinner and the prompt. The
       hint as transcript text or typed into the prompt does not count. A task list that runs off the top of the
       screen may hide the spinner, so without a busy sign in the footer that screen is UNKNOWN.
    3. A background task in the footer ("1 shell"): BUSY too, since clearing could orphan or lose that work.
    4. Text in the prompt: UNSENT. Leading and inner spaces, non-breaking spaces and blank lines count as text: only
       the UI's own padding (the marker and its separator, the continuation indent, the box border, and plain spaces
       at the end of a line) is removed. Text that is dim from end to end is Claude Code's suggestion for the next
       prompt, not typed text, and counts as an empty prompt. One character that is not dim makes it UNSENT.
    5. Otherwise IDLE.

    The composer is exact in the ruled prompt. Claude Code may pad its lines with plain spaces, so typed trailing
    spaces are not seen there; they are harmless, since a command runs the same with spaces after it. The boxed
    prompt's classifications carry exact=False. A continuation line that does not start with the prompt's indent is
    not exact either, and neither is a composer holding text that looks like prompt chrome (a rule or a box corner).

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
            return Classification(UNKNOWN, None, "classifier error: %s" % type(e).__name__, False)

    def above_prompt(self, text):
        try:
            styled = read_styles(text or "")
            if styled is None:
                return None
            raw, dims, lines = self._split(*styled)
            found = self._find_prompt(lines, raw, dims, max(0, len(lines) - self.tail))
            if found is None or found == _AMBIGUOUS:
                return None
            return "\n".join(lines[max(0, found[0] - self.tail):found[0]])
        except Exception as e:                      # as in classify(); the exception may quote the pane: type only
            log.error("claude-code classifier failed to read above the prompt: %s", type(e).__name__)
            return None

    def stopped(self, text):
        """True when the pane is idle and the auto-mode banner is among the last lines above the prompt."""
        if self.classify(text).state != IDLE:
            return False
        above = (self.above_prompt(text) or "").split("\n")[-_AUTOMODE_LINES:]
        return _AUTOMODE_BANNER.search("\n".join(above)) is not None

    @staticmethod
    def _split(text, mask):
        """(raw lines, their dim masks, the lines without trailing space) of a pane, trailing blank lines dropped."""
        raw, dims, at = text.splitlines(), [], 0
        for ln, full in zip(raw, text.splitlines(True)):
            dims.append(mask[at:at + len(ln)])      # dims[i] is the dim mask of raw[i]
            at += len(full)
        while raw and not raw[-1].strip():
            raw.pop()
        return raw, dims, [ln.rstrip() for ln in raw]

    def _classify(self, text):
        styled = read_styles(text or "")
        if styled is None:
            return Classification(UNKNOWN, None, "an escape sequence on screen is not understood", False)
        text, mask = styled
        if not text.strip():
            return Classification(UNKNOWN, None, "empty pane")
        raw, dims, lines = self._split(text, mask)  # `lines` is for matching UI chrome; composer text is from `raw`
        # The prompt is looked for in the bottom `tail` lines; the ambiguity check sees the whole capture.
        found = self._find_prompt(lines, raw, dims, max(0, len(lines) - self.tail))
        if found == _AMBIGUOUS:
            return Classification(UNKNOWN, None, "more than one prompt boundary on screen", False)
        if found is None:
            if any(_OPTION_CURSOR.match(ln) for ln in lines[-15:]):
                return Classification(DIALOG, None, "menu option highlighted, no prompt")
            if any(_DIALOG_FOOTER.search(ln) for ln in lines[-6:]):
                return Classification(DIALOG, None, "dialog footer, no prompt")
            return Classification(UNKNOWN, None, "no prompt found")
        start, bottom, composer, exact, dim = found
        working = self._working_above(lines, start)
        if working:
            return Classification(BUSY, composer, "working indicator above the prompt", exact, dim)
        footer = "\n".join(lines[bottom + 1:])
        if _FOOTER_BUSY.search(footer):
            return Classification(BUSY, composer, "working indicator below the prompt", exact, dim)
        if _FOOTER_TASKS.search(footer):
            return Classification(BUSY, composer, BACKGROUND_TASK, exact, dim)
        if working is None:
            return Classification(UNKNOWN, None, "a task list runs off the top of the screen", False)
        if composer:
            return Classification(UNSENT, composer, "unsent text in the prompt", exact, dim)
        return Classification(IDLE, "", "empty prompt", exact)

    @staticmethod
    def _working_above(lines, start):
        """True when a spinner is drawn above the prompt whose top line is lines[start], False when not, None when a
        task list reaches the top of the screen, so the spinner may be out of sight.

        Everything Claude Code draws under the spinner is indented (task rows, tips) or a queued message, so the
        first other line above the prompt is the spinner if there is one. Transcript rows start at column 0 too and
        end the search."""
        if any(_SPINNER.match(ln) for ln in lines[max(0, start - 4):start]):
            return True
        tasks = False
        for ln in reversed(lines[:start]):
            if not ln or ln[0].isspace() or _RULED_PROMPT.match(ln):
                tasks = tasks or _TASK_ROW.match(ln) is not None
                continue
            return bool(_SPINNER.match(ln) or _SPINNER_ROW.match(ln))
        return None if tasks else False

    def _find_prompt(self, lines, raw, dims, lo):
        """(index of the prompt's top line, index of its bottom line, prompt text, exact, dim) for the lowest prompt
        in lines[lo:], None when there is none, or _AMBIGUOUS when the screen does not show a single trusted prompt
        boundary."""
        for i in range(len(lines) - 1, lo - 1, -1):
            if _BOX_BOTTOM.match(lines[i]):
                return self._boxed(lines, dims, i, lo)
            if _RULE.match(lines[i]):
                return self._ruled(lines, raw, dims, i, lo)
        return None

    @staticmethod
    def _composer(body, boxed, marker):
        """(prompt text, exact, dim) from the prompt's lines, each a (text, dim mask) pair, or None when the first
        line is not a prompt. Removes only the UI's padding: the marker and its separator, the continuation indent,
        and plain spaces at the end of each line (a typed U+00A0 is text). Leading and inner spaces and blank lines
        are kept. A prompt that is dim from end to end is a suggestion and reads as empty."""
        m = marker.match(body[0][0])
        if not m:
            return None
        indent = len(m.group(1)) + 2                # continuation lines line up under the first typed character
        parts = [(m.group(2) or "", body[0][1][indent:])]    # only the mask after the marker, which may be dim itself
        exact = not boxed
        for ln, mask in body[1:]:
            cut = indent
            if ln[:indent].strip():                 # text where the indent should be: the layout is not understood
                exact = False
                cut = len(ln) - len(ln.lstrip())
            parts.append((ln[cut:], mask[cut:]))
        parts = [(ln.rstrip(" "), mask) for ln, mask in parts]
        masks = [mask[:len(ln)] for ln, mask in parts]
        text = "\n".join(ln for ln, _ in parts)
        if _CHROME_LIKE.search(text):               # typed text that mimics the prompt's own borders
            exact = False
        # A blank line has nothing to be dim, so a prompt holding one is not taken for a suggestion.
        if _PLACEHOLDER.fullmatch(text) or all(mask and "0" not in mask for mask in masks):
            return "", exact, False
        return text, exact, any("1" in mask for mask in masks)

    def _boxed(self, lines, dims, bottom, lo):
        body = []
        for j in range(bottom - 1, lo - 1, -1):
            if _BOX_TOP.match(lines[j]):
                if not body:
                    return None
                body.reverse()
                found = self._composer(body, boxed=True, marker=_BOXED_PROMPT)
                return None if found is None else (j, bottom) + found
            m = _BOX_LINE.match(lines[j])
            if not m:
                return None
            body.append((m.group(1), dims[j][m.start(1):m.end(1)]))
        return None

    def _ruled(self, lines, raw, dims, bottom, lo):
        for j in range(bottom - 1, lo - 1, -1):
            if _RULE.match(lines[j]):
                body = list(zip(raw[j + 1:bottom], dims[j + 1:bottom]))
                if not body:
                    return None
                found = self._composer(body, boxed=False, marker=_RULED_PROMPT)
                if found is None:
                    return None
                # A second rule-plus-marker pair higher up means the pair just found may be typed text, or the real
                # prompt sits above it. Neither reading can be trusted.
                for k in range(j - 1, -1, -1):
                    if _RULE.match(lines[k]) and _RULED_PROMPT.match(raw[k + 1]):
                        return _AMBIGUOUS
                return (j, bottom) + found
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
        text = self.runtime.capture_styled(name)
        if text is None:
            return Classification(UNKNOWN, None, "pane could not be read")
        return self.classifier.classify(text)

    def wait_idle(self, name, timeout_s=None):
        """Poll until the pane is IDLE or UNSENT on two reads in a row, and return that classification. Unsent text
        that changed between the two reads means someone is typing, so the wait goes on. Returns early on a DIALOG
        seen twice in a row (a dialog does not go away by itself). When the time runs out before two reads agree,
        returns a TIMEOUT classification, never the last read: one idle read is not enough."""
        deadline = self.clock() + (self.idle_wait_s if timeout_s is None else timeout_s)
        prev = None
        while True:
            cur = self.observe(name)
            if (prev is not None and cur.state in (IDLE, UNSENT, DIALOG)
                    and (cur.state, cur.composer) == (prev.state, prev.composer)):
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
        check the prompt holds exactly that text, leading spaces and line breaks included, with no part of it drawn
        dim (a suggestion completing a half-typed command); press Enter. Any other outcome, including a wait that timed out, refuses and pages."""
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
        if typed.state != UNSENT or not typed.exact or typed.dim or typed.composer != text:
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

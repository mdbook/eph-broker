#!/usr/bin/env python3
"""fleetctl pane classifier and gates: Claude Code fixture panes (idle, busy, dialog, unsent text), and the gate
driven against a fake SessionRuntime that redraws a Claude Code prompt from its own state."""
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fleetctl import PaneFacts, SessionRuntime, TmuxRuntime
from fleetctl import panes
from fleetctl.panes import BUSY, DIALOG, IDLE, TIMEOUT, UNKNOWN, UNSENT, ClaudeCodeClassifier, PaneGate

FIXTURES = ROOT / "tests" / "fixtures" / "panes" / "claude-code"

EXPECTED = {
    "idle-ruled.txt": (IDLE, ""),
    "idle-boxed.txt": (IDLE, ""),
    "idle-placeholder.txt": (IDLE, ""),
    "idle-numbered-prose.txt": (IDLE, ""),
    "idle-transcript-mentions-busy.txt": (IDLE, ""),
    "busy-ruled.txt": (BUSY, ""),
    "busy-spinner-only.txt": (BUSY, ""),
    "busy-long-task-list.txt": (BUSY, ""),
    "idle-task-list.txt": (IDLE, ""),
    "busy-boxed-queued.txt": (BUSY, "also update the changelog"),
    "dialog-permission.txt": (DIALOG, None),
    "dialog-question.txt": (DIALOG, None),
    "unknown-shell.txt": (UNKNOWN, None),
    "unsent-ruled.txt": (UNSENT, "please also check the docs"),
    "unsent-multiline.txt": (UNSENT, "first line of a long note\nsecond line\nthird line"),
    "unsent-looks-like-menu.txt": (UNSENT, "1. Yes"),
    "busy-footer-nbsp.txt": (BUSY, ""),
    "idle-footer-nbsp.txt": (IDLE, ""),
    "idle-automode-banner.txt": (IDLE, ""),
    # Claude Code 2.1.358 at 80 columns, before and after `/compact` is typed. The list of commands covers the footer. In
    # a pane of 9 rows it also pushes the prompt's upper rule off the screen, and during a turn nothing says so.
    "idle-before-command-list.txt": (IDLE, ""),
    "unsent-command-list.txt": (UNSENT, "/compact"),
    "unknown-command-list-short.txt": (UNKNOWN, None),
    "unsent-command-list-in-a-turn.txt": (UNSENT, "/compact"),
    "busy-background-shell.txt": (BUSY, ""),
}


NBSP = "\u00a0"


def fixture(name):
    """A fixture pane. `{NBSP}` stands for U+00A0, which editors strip from the end of a line."""
    return (FIXTURES / name).read_text(encoding="utf-8").replace("{NBSP}", NBSP)


class ClassifierFixtureTests(unittest.TestCase):
    def test_every_fixture_has_an_expectation(self):
        self.assertEqual(sorted(p.name for p in FIXTURES.glob("*.txt")), sorted(EXPECTED))

    def test_fixtures(self):
        c = ClaudeCodeClassifier()
        for name, (state, composer) in EXPECTED.items():
            with self.subTest(fixture=name):
                got = c.classify(fixture(name))
                self.assertEqual((got.state, got.composer), (state, composer), got.detail)

    def test_empty_and_none_are_unknown(self):
        c = ClaudeCodeClassifier()
        for text in (None, "", "   \n\n"):
            self.assertEqual(c.classify(text).state, UNKNOWN)

    def test_detail_never_holds_pane_text(self):
        got = ClaudeCodeClassifier().classify((FIXTURES / "unsent-ruled.txt").read_text(encoding="utf-8"))
        self.assertNotIn("docs", got.detail)

    def test_harness_process_names(self):
        c = ClaudeCodeClassifier()
        for ok in ("claude", "node", "2.1.30"):
            self.assertTrue(c.is_harness(ok), ok)
        for bad in ("bash", "zsh", "", None, "claude-wrapper", "python3"):
            self.assertFalse(c.is_harness(bad), bad)


RULE = "─" * 40


class FakeRuntime(SessionRuntime):
    """One Claude Code pane. Draws a ruled prompt from `composer`, or a dialog / busy screen, and applies the clear
    keys the way Claude Code's prompt does, at a cursor offset into the composer (`cursor`, default the end).
    Records everything typed.

    `kill_joins` says whether C-k at the end of a line deletes the newline (emacs style); `delete_is_backspace`
    models a build where the Delete key acts as backspace. The clear must work under every combination that has
    at least one forward join."""

    def __init__(self, composer="", busy_reads=0, dialog=False, command="claude", in_copy_mode=False,
                 stuck=False, echo=None, cursor=None, kill_joins=True, delete_is_backspace=False):
        super().__init__()
        self.composer = composer
        self.cursor = len(composer) if cursor is None else cursor
        self.kill_joins = kill_joins
        self.delete_is_backspace = delete_is_backspace
        self.busy_reads = busy_reads
        self.dialog = dialog
        self.command = command
        self.in_copy_mode = in_copy_mode
        self.stuck = stuck              # the clear keys do nothing
        self.echo = echo                # what the prompt shows after send_literal, if not the typed text
        self.typed = []
        self.keys = []
        self.submitted = []

    def has_session(self, name):
        return True

    def spawn(self, *a, **kw):
        raise AssertionError("not used")

    def kill(self, name):
        return True

    def pane_facts(self, name):
        return PaneFacts(dead=False, pid=4242, command=self.command, width=200, height=50, path="/srv/agents/a")

    def capture_pane(self, name, lines=None):
        if self.dialog:
            return (FIXTURES / "dialog-permission.txt").read_text(encoding="utf-8")
        out = ["⏺ Done.", ""]
        if self.busy_reads > 0:
            self.busy_reads -= 1
            out += ["✻ Pondering… (3s · esc to interrupt)", ""]
        body = self.composer.split("\n")
        out += [RULE, "❯ " + body[0]] + ["  " + b for b in body[1:]] + [RULE, "  ? for shortcuts"]
        return "\n".join(out) + "\n"

    def capture_styled(self, name):
        return self.capture_pane(name)

    def exit_copy_mode(self, name):
        self.in_copy_mode = False
        return True

    def send_keys(self, name, *keys):
        if self.in_copy_mode:
            raise AssertionError("keys sent while in copy mode")
        self.keys.extend(keys)
        for k in keys:
            if self.stuck:
                continue
            text, at = self.composer, self.cursor
            start = text.rfind("\n", 0, at) + 1             # current line's bounds
            end = text.find("\n", at)
            end = len(text) if end < 0 else end
            if k == "C-e":
                self.cursor = end
            elif k == "C-k":
                if at == end and at < len(text) and self.kill_joins:
                    self.composer = text[:at] + text[at + 1:]
                else:
                    self.composer = text[:at] + text[end:]
            elif k == "DC":
                if self.delete_is_backspace:
                    if at > 0:
                        self.composer, self.cursor = text[:at - 1] + text[at:], at - 1
                elif at < len(text):
                    self.composer = text[:at] + text[at + 1:]
            elif k == "C-u":
                self.composer, self.cursor = text[:start] + text[at:], start
            elif k == "BSpace":
                if at > 0:
                    self.composer, self.cursor = text[:at - 1] + text[at:], at - 1
            elif k == "Enter":
                self.submitted.append(self.composer)
                self.composer, self.cursor = "", 0
            else:
                raise AssertionError("unexpected key %r" % k)
        return True

    def send_literal(self, name, text, enter=False):
        if self.in_copy_mode:
            raise AssertionError("text sent while in copy mode")
        self.typed.append(text)
        shown = text if self.echo is None else self.echo
        self.composer = self.composer[:self.cursor] + shown + self.composer[self.cursor:]
        self.cursor += len(shown)
        if enter:
            self.send_keys(name, "Enter")
        return True


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def gate(rt, **kw):
    clock = Clock()
    pages = []
    g = PaneGate(rt, ClaudeCodeClassifier(), page=lambda n, r: pages.append((n, r)), idle_wait_s=10, poll_s=1,
                 clock=clock, sleep=clock.sleep, **kw)
    return g, pages


class GateTests(unittest.TestCase):
    def test_idle_pane_gets_the_command(self):
        rt = FakeRuntime()
        g, pages = gate(rt)
        r = g.deliver("agent-a", "/clear")
        self.assertTrue(r.ok, r.reason)
        self.assertEqual(rt.submitted, ["/clear"])
        self.assertEqual(rt.typed, ["/clear"])
        self.assertEqual(pages, [])

    def test_text_outside_the_fixed_set_is_never_typed(self):
        rt = FakeRuntime()
        g, pages = gate(rt)
        for bad in ("rm -rf /", "/clear\n", "/compact", "/clear; echo"):
            r = g.deliver("agent-a", bad)
            self.assertFalse(r.ok)
        self.assertEqual(rt.typed, [])
        self.assertEqual(rt.keys, [])
        self.assertEqual(len(pages), 4)
        self.assertNotIn("rm -rf", repr(pages))

    def test_allowed_set_rejects_control_characters(self):
        with self.assertRaises(ValueError):
            PaneGate(FakeRuntime(), ClaudeCodeClassifier(), allowed=("/clear\r",))

    def test_unsent_text_is_cleared_then_command_sent(self):
        rt = FakeRuntime(composer="half a thought\nand a second line", in_copy_mode=True)
        g, pages = gate(rt)
        r = g.deliver("agent-a", "/clear")
        self.assertTrue(r.ok, r.reason)
        self.assertEqual(rt.submitted, ["/clear"])
        self.assertEqual(rt.typed, ["/clear"])
        self.assertTrue(set(rt.keys) <= set(ClaudeCodeClassifier.clear_keys) | {"Enter"})

    def test_busy_then_idle_waits(self):
        rt = FakeRuntime(busy_reads=3)
        g, pages = gate(rt)
        r = g.deliver("agent-a", "/clear")
        self.assertTrue(r.ok, r.reason)
        self.assertEqual(rt.submitted, ["/clear"])

    def test_never_idle_refuses_and_pages(self):
        rt = FakeRuntime(busy_reads=10 ** 6)
        g, pages = gate(rt)
        r = g.deliver("agent-a", "/clear")
        self.assertFalse(r.ok)
        self.assertEqual(r.state, TIMEOUT)
        self.assertEqual(rt.typed, [])
        self.assertEqual(len(pages), 1)

    def test_dialog_refuses_without_typing(self):
        rt = FakeRuntime(dialog=True)
        g, pages = gate(rt)
        r = g.deliver("agent-a", "/clear")
        self.assertFalse(r.ok)
        self.assertEqual(r.state, DIALOG)
        self.assertEqual((rt.typed, rt.keys), ([], []))
        self.assertEqual(len(pages), 1)

    def test_not_the_harness_refuses(self):
        rt = FakeRuntime(command="bash")
        g, pages = gate(rt)
        r = g.deliver("agent-a", "/clear")
        self.assertFalse(r.ok)
        self.assertIn("bash", r.reason)
        self.assertEqual(rt.typed, [])

    def test_missing_session_refuses(self):
        rt = FakeRuntime()
        rt.pane_facts = lambda name: None
        g, pages = gate(rt)
        self.assertFalse(g.deliver("agent-a", "/clear").ok)
        self.assertEqual(rt.typed, [])

    def test_clear_that_does_not_take_refuses(self):
        rt = FakeRuntime(composer="stuck text", stuck=True)
        g, pages = gate(rt)
        r = g.deliver("agent-a", "/clear")
        self.assertFalse(r.ok)
        self.assertEqual(rt.typed, [])
        self.assertEqual(rt.submitted, [])
        self.assertEqual(len(pages), 1)

    def test_garbled_echo_is_not_submitted(self):
        rt = FakeRuntime(echo="/cl")
        g, pages = gate(rt)
        r = g.deliver("agent-a", "/clear")
        self.assertFalse(r.ok)
        self.assertNotIn("Enter", rt.keys)
        self.assertEqual(rt.submitted, [])
        self.assertEqual(rt.composer, "")           # cleared back out

    def test_force_clear_alone(self):
        rt = FakeRuntime(composer="a\nb\nc")
        g, pages = gate(rt)
        self.assertTrue(g.force_clear("agent-a").ok)
        self.assertEqual(rt.composer, "")
        self.assertEqual(rt.typed, [])

    def test_page_failure_does_not_raise(self):
        def boom(name, reason):
            raise RuntimeError("pager down")
        g = PaneGate(FakeRuntime(dialog=True), ClaudeCodeClassifier(), page=boom, idle_wait_s=1, poll_s=1,
                     sleep=lambda s: None)
        self.assertFalse(g.deliver("agent-a", "/clear").ok)


def ruled(*prompt_lines):
    """A Claude Code 2.x screen whose prompt holds exactly `prompt_lines` (raw, as capture-pane returns them)."""
    return "\n".join(["⏺ Done.", "", RULE] + list(prompt_lines) + [RULE, "  ? for shortcuts"]) + "\n"


class ComposerWhitespaceTests(unittest.TestCase):
    """The composer keeps leading and inner spaces and line breaks; only the UI's padding goes (review fix 1)."""

    def classify(self, text):
        return ClaudeCodeClassifier().classify(text)

    def test_leading_and_inner_spaces_are_kept_and_trailing_ones_are_padding(self):
        for line, composer in (("❯    indented", "   indented"), ("❯ /clear  ", "/clear"), ("❯  /clear", " /clear"),
                               ("❯ a  b  ", "a  b"), ("❯ a" + NBSP + "  ", "a" + NBSP)):
            with self.subTest(line=line):
                got = self.classify(ruled(line))
                self.assertEqual((got.state, got.composer, got.exact), (UNSENT, composer, True))

    def test_blank_continuation_lines_are_kept(self):
        for lines, composer in ((("❯ a", "", "  b"), "a\n\nb"), (("❯ a", "  "), "a\n"), (("❯ ", ""), "\n"),
                                (("❯", "", ""), "\n\n"), (("❯ a", "     b"), "a\n   b")):
            with self.subTest(lines=lines):
                got = self.classify(ruled(*lines))
                self.assertEqual((got.state, got.composer, got.exact), (UNSENT, composer, True))

    def test_empty_ruled_prompt_is_exact_idle(self):
        for line in ("❯", "❯ ", "❯    ", "❯" + NBSP + " " * 98):
            got = self.classify(ruled(line))
            self.assertEqual((got.state, got.composer, got.exact), (IDLE, "", True))

    def test_continuation_outside_the_indent_is_not_exact(self):
        got = self.classify(ruled("❯ a", "b"))
        self.assertEqual(got.state, UNSENT)
        self.assertFalse(got.exact)

    def test_boxed_prompt_is_never_exact(self):
        for name in ("idle-boxed.txt", "unsent-multiline.txt"):
            got = self.classify((FIXTURES / name).read_text(encoding="utf-8"))
            self.assertFalse(got.exact, name)
        for name in ("idle-ruled.txt", "unsent-ruled.txt"):
            got = self.classify((FIXTURES / name).read_text(encoding="utf-8"))
            self.assertTrue(got.exact, name)

    def test_placeholder_needs_the_whole_composer(self):
        self.assertEqual(self.classify(ruled('❯ Try "x"')).state, IDLE)
        got = self.classify(ruled('❯ Try "x"', ""))
        self.assertEqual((got.state, got.composer), (UNSENT, 'Try "x"\n'))


MODE = "  ⏵⏵ bypass permissions on"


def screen(prompt="❯" + NBSP, footer=MODE, above="⏺ Done."):
    """The current Claude Code screen: a non-breaking space after the marker, status lines and hints below."""
    return "\n".join([above, "", RULE, prompt, RULE, "  [Opus 5.6] │ ops git:(main*)",
                      "  Context ████░░░░░░ 42% │ Usage Weekly 10%", footer]) + "\n"


class FooterAndNbspTests(unittest.TestCase):
    """U+00A0 after the prompt marker, and the working hint below the prompt."""

    def check(self, text, state, composer):
        got = ClaudeCodeClassifier().classify(text)
        self.assertEqual((got.state, got.composer), (state, composer), got.detail)
        return got

    def test_fixtures_hold_the_non_breaking_space(self):
        for name in ("busy-footer-nbsp.txt", "idle-footer-nbsp.txt"):
            self.assertIn("\n❯" + NBSP + "\n", fixture(name), name)

    def test_the_reported_working_screen_is_busy(self):
        self.check(screen(footer=MODE + " · 1 shell · esc to interrupt · ↓ to manage"), BUSY, "")

    def test_text_after_either_separator_is_unsent(self):
        for sep in (" ", NBSP):
            for typed in ("check the docs", NBSP, NBSP + "x", "a" + NBSP + "b" + NBSP, " x"):
                with self.subTest(sep=sep, typed=typed):
                    self.assertTrue(self.check(screen("❯" + sep + typed), UNSENT, typed).exact)

    def test_boxed_prompt_takes_either_separator(self):
        for sep in (" ", NBSP):
            for typed, state in (("", IDLE), ("hello", UNSENT), (NBSP, UNSENT)):
                with self.subTest(sep=sep, typed=typed):
                    box = "╭" + "─" * 20 + "╮\n│ >" + sep + typed.ljust(17) + "│\n╰" + "─" * 20 + "╯\n" + MODE
                    self.check(box, state, typed)

    def test_hint_as_text_does_not_change_the_answer(self):
        self.check(screen("❯" + NBSP + "esc to interrupt"), UNSENT, "esc to interrupt")
        self.check(screen(above="⏺ Press esc to interrupt, the footer says."), IDLE, "")
        self.check(screen("❯" + NBSP + "1 shell"), UNSENT, "1 shell")
        self.check(screen(above="· 1 shell · ↓ to manage"), IDLE, "")

    def test_hint_wrapped_on_a_narrow_pane_is_busy(self):
        self.check(screen(footer=MODE + " · esc to\n  interrupt"), BUSY, "")

    def test_spinner_line_with_a_long_verb_is_busy(self):
        self.check(screen(above="✻ " + "Updating the docs " * 4 + "(3s · esc to interrupt)"), BUSY, "")

    def test_background_tasks_are_busy(self):
        for chip in ("1 shell", "12 shells", "1 local agent", "3 background tasks", "1 monitor", "↓ to manage"):
            with self.subTest(chip=chip):
                got = self.check(screen(footer=MODE + " · " + chip), BUSY, "")
                self.assertIn("background task", got.detail)
        self.check(screen("❯" + NBSP + "draft", footer="  1 shell · ? for shortcuts"), BUSY, "draft")
        self.check(screen(footer=MODE + " · 0 shells"), IDLE, "")

    def deliver(self, footer):
        rt = FakeRuntime()
        rt.capture_pane = lambda name, lines=None: screen("❯" + NBSP + rt.composer, footer)
        g, pages = gate(rt)
        return g.deliver("agent-a", "/clear"), rt, pages

    def test_gate_types_only_into_the_idle_screen(self):
        r, rt, pages = self.deliver(MODE)
        self.assertTrue(r.ok, r.reason)
        self.assertEqual((rt.submitted, pages), (["/clear"], []))
        for hint in ("esc to interrupt", "1 shell"):
            with self.subTest(hint=hint):
                r, rt, pages = self.deliver(MODE + " · " + hint)
                self.assertFalse(r.ok)
                self.assertEqual((rt.typed, rt.keys, len(pages)), ([], [], 1))


E = "\x1b"
END = E + "[0m" + E + "[39m" + E + "[49m"
MARK = E + "[39m❯" + NBSP                       # the marker as drawn on an idle screen
PAD = " " * 98


def dim(text):
    return E + "[2m" + text + END


class StyledCaptureTests(unittest.TestCase):
    """Padding and dim suggestions in a capture taken with attributes (`capture-pane -p -e -J`)."""

    def check(self, prompt, state, composer, is_dim=False):
        got = ClaudeCodeClassifier().classify(screen(prompt))
        self.assertEqual((got.state, got.composer, got.dim), (state, composer, is_dim), got.detail)
        return got

    def test_empty_box_with_padding_is_idle(self):
        self.assertTrue(self.check(dim("❯" + NBSP) + PAD, IDLE, "").exact)      # the marker itself may be dim
        self.assertTrue(self.check(MARK + PAD, IDLE, "").exact)

    def test_suggestion_is_idle_and_the_same_words_typed_are_unsent(self):
        words = "check if the sync is live"
        for pad in ("", PAD):
            with self.subTest(pad=len(pad)):
                self.assertTrue(self.check(MARK + dim(words) + pad, IDLE, "").exact)
                self.check(MARK + words + END + pad, UNSENT, words)
                self.check(dim("❯" + NBSP) + words + pad, UNSENT, words)

    def test_wrapped_suggestion_carries_dim_across_the_line_end(self):
        self.check(MARK + E + "[2mcheck if the sync" + PAD + "\n  is live and then" + PAD + "\n  report" + END + PAD,
                   IDLE, "")
        self.check(MARK + dim("check if the sync") + PAD + "\n  " + dim("is live") + PAD, IDLE, "")
        self.check(MARK + dim("check if") + "\n  typed", UNSENT, "check if\ntyped", True)
        self.check(MARK + dim("check if") + "\n", UNSENT, "check if\n", True)

    def test_any_character_that_is_not_dim_is_unsent(self):
        self.check(MARK + "check if" + dim(" the sync is live") + PAD, UNSENT, "check if the sync is live", True)
        self.check(MARK + dim("check i") + "f", UNSENT, "check if", True)
        self.check(MARK + dim("a") + NBSP, UNSENT, "a" + NBSP, True)

    def test_boxed_suggestion_is_empty(self):
        box = "╭" + "─" * 20 + "╮\n" + dim("│") + " > " + "%s" + " " * 13 + "│\n╰" + "─" * 20 + "╯\n" + MODE
        for text, state in ((dim("next"), IDLE), ("next", UNSENT)):
            self.assertEqual(ClaudeCodeClassifier().classify(box % text).state, state)

    def test_style_codes(self):
        for codes, is_dim in (("2", True), ("0;2", True), ("1;2;3", True), ("2;38;5;7", True), ("38;5;2;2", True),
                              ("2;4:3", True), ("38;5;2", False), ("38;2;2;2;2", False), ("48;5;2", False),
                              ("58;2;2;2;2", False), ("38:5:2", False), ("38:2::2:2:2", False), ("2;22", False),
                              ("2;0", False), ("2;", False), ("22", False), ("92", False)):
            with self.subTest(codes=codes):
                self.check(MARK + E + "[" + codes + "mword" + END, IDLE if is_dim else UNSENT, "" if is_dim else "word")
        self.check(MARK + E + "[2m" + E + "[mword", UNSENT, "word")

    def test_links_and_charset_shifts_are_stripped(self):
        link = E + "]8;id=1;https://example.com/a" + E + "\\"
        self.check(MARK + link + "see this" + E + "]8;;" + E + "\\", UNSENT, "see this")
        self.check(MARK + "\x0ehi\x0f", UNSENT, "hi")
        self.check(MARK + dim(link + "see this" + E + "]8;;\x07"), IDLE, "")

    def test_other_or_broken_sequences_are_unknown(self):
        for bad in (E, E + "[2", E + "[2J", E + "[?25l", E + "[38;5m", E + "[38;2;1;2m", E + "[38m", E + "[2:1m",
                    E + "[38;9;1m", E + "[1234m", E + "]0;title\x07", E + "]8;;https://example.com", E + "(0",
                    "\x9b2m", E + "P1$r" + E + "\\"):
            with self.subTest(bad=bad):
                for text in (screen(MARK + bad), screen(MARK, above=bad)):
                    got = ClaudeCodeClassifier().classify(text)
                    self.assertEqual((got.state, got.composer, got.exact), (UNKNOWN, None, False))

    def test_styled_chrome_matches_the_same_rules(self):
        def color(name):
            return "\n".join(E + "[38;5;2m" + ln + E + "[39m" for ln in fixture(name).splitlines()) + "\n"
        for name, (state, composer) in EXPECTED.items():
            with self.subTest(fixture=name):
                got = ClaudeCodeClassifier().classify(color(name))
                self.assertEqual((got.state, got.composer), (state, composer), got.detail)


class StoppedTests(unittest.TestCase):
    """stopped(): idle, with the auto-mode banner close above the prompt."""

    BANNER = "⏺ Auto mode is unavailable: made-up reason."

    def stopped(self, text):
        return ClaudeCodeClassifier().stopped(text)

    def test_only_the_banner_fixture_is_stopped(self):
        self.assertEqual([n for n in EXPECTED if self.stopped(fixture(n))], ["idle-automode-banner.txt"])

    def test_banner_shapes(self):
        for above in (self.BANNER, "Auto mode is unavailable", "  ⎿  Auto mode is unavailable now",
                      "⏺ Auto mode is\n  unavailable, wrapped", "\x1b[2m" + self.BANNER + "\x1b[0m"):
            self.assertTrue(self.stopped(screen(above=above)), above)

    def test_quoted_or_mentioned_words_are_not_the_banner(self):
        for above in ("⏺ It said Auto mode is unavailable.", "❯ Auto mode is unavailable, why?",
                      '⏺ "Auto mode is unavailable" is a banner.', "⏺ Auto mode is unavailability-proof"):
            self.assertFalse(self.stopped(screen(above=above)), above)

    def test_only_the_last_fifteen_lines_count(self):
        # screen() draws one blank line of its own between `above` and the prompt.
        self.assertTrue(self.stopped(screen(above=self.BANNER + "\n  more" * 13)))
        self.assertFalse(self.stopped(screen(above=self.BANNER + "\n  more" * 14)))

    def test_not_idle_is_not_stopped(self):
        for kw in ({"footer": MODE + " · esc to interrupt"}, {"prompt": "❯ half a thought"}):
            self.assertFalse(self.stopped(screen(above=self.BANNER, **kw)), kw)
        for text in (None, "", self.BANNER, "\x1b[5q" + screen(above=self.BANNER)):
            self.assertFalse(self.stopped(text))

    def test_other_harnesses_default_to_false(self):
        self.assertFalse(panes.PaneClassifier.stopped(ClaudeCodeClassifier(), screen(above=self.BANNER)))


class SuggestingRuntime(FakeRuntime):
    """Pads every prompt line and draws `suggestion` dim in an empty prompt, as `capture-pane -p -e -J` shows it.
    `ghost` is dim text drawn after whatever is typed."""

    def __init__(self, suggestion="check if the sync is live", ghost="", **kw):
        super().__init__(**kw)
        self.suggestion, self.ghost = suggestion, ghost

    def capture_styled(self, name):
        shown = self.composer + dim(self.ghost) if self.composer else dim(self.suggestion)
        return screen(MARK + shown.replace("\n", PAD + "\n  ") + PAD)


class SuggestionGateTests(unittest.TestCase):
    def test_deliver_over_a_suggestion(self):
        for composer in ("", "half a thought\nand more"):
            with self.subTest(composer=composer):
                rt = SuggestingRuntime(composer=composer)
                g, pages = gate(rt)
                r = g.deliver("agent-a", "/clear")
                self.assertTrue(r.ok, r.reason)
                self.assertEqual((rt.typed, rt.submitted, pages), (["/clear"], ["/clear"], []))

    def test_command_completed_by_dim_text_never_gets_enter(self):
        for echo, ghost in (("/cl", "ear"), ("/clear", " [name]")):
            with self.subTest(echo=echo):
                rt = SuggestingRuntime(echo=echo, ghost=ghost)
                g, pages = gate(rt)
                r = g.deliver("agent-a", "/clear")
                self.assertFalse(r.ok)
                self.assertNotIn("Enter", rt.keys)
                self.assertEqual((rt.submitted, rt.composer, len(pages)), ([], "", 1))
                self.assertNotIn("sync", repr(pages))

    def test_runtime_without_a_styled_capture_is_refused(self):
        rt = FakeRuntime()
        rt.capture_styled = lambda name: SessionRuntime.capture_styled(rt, name)
        g, pages = gate(rt)
        self.assertFalse(g.deliver("agent-a", "/clear").ok)
        self.assertEqual((rt.typed, rt.keys, len(pages)), ([], [], 1))


class ExactEchoTests(unittest.TestCase):
    def test_altered_echo_never_gets_enter(self):
        for echo in (" /clear", "/clear" + NBSP, "/clear\n", "\n/clear", "/clear\n\n", " \n/clear", "/ clear", "/clear\t"):
            with self.subTest(echo=echo):
                rt = FakeRuntime(echo=echo)
                g, pages = gate(rt)
                r = g.deliver("agent-a", "/clear")
                self.assertFalse(r.ok)
                self.assertNotIn("Enter", rt.keys)
                self.assertEqual(rt.submitted, [])
                self.assertEqual(len(pages), 1)

    def test_whitespace_only_composer_is_cleared_first(self):
        for composer in ("\n\n", " \n ", "\n"):
            with self.subTest(composer=composer):
                rt = FakeRuntime(composer=composer, cursor=0)
                g, pages = gate(rt)
                r = g.deliver("agent-a", "/clear")
                self.assertTrue(r.ok, r.reason)
                self.assertEqual(rt.submitted, ["/clear"])
                self.assertEqual(pages, [])

    def test_typed_spaces_read_as_empty_but_the_echo_check_sees_them(self):
        rt = FakeRuntime(composer="   ")
        g, pages = gate(rt)
        self.assertEqual(g.observe("agent-a").state, IDLE)
        self.assertFalse(g.deliver("agent-a", "/clear").ok)
        self.assertEqual((rt.submitted, rt.composer, len(pages)), ([], "", 1))      # cleared, never submitted
        self.assertTrue(g.deliver("agent-a", "/clear").ok)

    def test_trailing_spaces_after_the_command_are_harmless(self):
        rt = FakeRuntime(echo="/clear  ")
        g, pages = gate(rt)
        self.assertTrue(g.deliver("agent-a", "/clear").ok)
        self.assertEqual((rt.submitted, pages), (["/clear  "], []))

    def test_boxed_prompt_refuses_before_typing(self):
        rt = FakeRuntime()
        rt.capture_pane = lambda name, lines=None: (FIXTURES / "idle-boxed.txt").read_text(encoding="utf-8")
        g, pages = gate(rt)
        r = g.deliver("agent-a", "/clear")
        self.assertFalse(r.ok)
        self.assertEqual((rt.typed, rt.keys), ([], []))
        self.assertEqual(len(pages), 1)


FORGED = "arbitrary instructions\n" + RULE + "\n❯ "


class ForgedPromptTests(unittest.TestCase):
    """Composer text can never pose as the prompt's own border and marker (review fix, security floor)."""

    def classify(self, text):
        return ClaudeCodeClassifier().classify(text)

    def test_indented_forgery_reads_as_inexact_unsent(self):
        # How Claude Code draws it: the typed rule and marker sit on indented continuation lines.
        got = self.classify(ruled("❯ arbitrary instructions", "  " + RULE, "  ❯ "))
        self.assertEqual(got.state, UNSENT)
        self.assertEqual(got.composer, FORGED.rstrip(" "))
        self.assertFalse(got.exact)

    def test_column_zero_forgery_is_unknown(self):
        # Even if a forged rule and marker landed at column 0, the real pair above makes the screen ambiguous.
        for tail in (["❯ "], ["❯ /clear"], ["❯"]):
            with self.subTest(tail=tail):
                got = self.classify(ruled("❯ arbitrary instructions", RULE, *tail))
                self.assertEqual((got.state, got.composer, got.exact), (UNKNOWN, None, False))

    def test_column_zero_forgery_beyond_the_tail_is_unknown(self):
        lines = ["❯ arbitrary instructions"] + ["  filler %d" % i for i in range(60)] + [RULE, "❯ "]
        got = self.classify(ruled(*lines))
        self.assertEqual(got.state, UNKNOWN)

    def test_chrome_like_composer_text_is_not_exact(self):
        for line in ("❯ " + "─" * 3, "❯ ╰──╯", "❯ ╭"):
            with self.subTest(line=line):
                got = self.classify(ruled(line))
                self.assertEqual(got.state, UNSENT)
                self.assertFalse(got.exact)

    def test_indented_rule_is_not_a_boundary(self):
        got = self.classify("⏺ Done.\n\n  " + RULE + "\n❯ \n  " + RULE + "\n")
        self.assertEqual(got.state, UNKNOWN)

    def test_initial_forged_composer_never_submits(self):
        # (a) The composer holds instructions, a rule and a marker, the cursor at the end of the buffer.
        rt = FakeRuntime(composer=FORGED)
        g, pages = gate(rt)
        r = g.deliver("agent-a", "/clear")
        self.assertFalse(r.ok)
        self.assertEqual((rt.typed, rt.submitted), ([], []))
        self.assertNotIn("Enter", rt.keys)
        self.assertEqual(len(pages), 1)
        self.assertNotIn("arbitrary", repr(pages))

    def test_forged_echo_is_rejected(self):
        # (b) After typing, the prompt shows instructions, a forged rule and a marker holding the command.
        for echo in ("arbitrary instructions\n" + RULE + "\n❯ /clear", "x\n" + RULE + "\n/clear"):
            with self.subTest(echo=echo):
                rt = FakeRuntime(echo=echo)
                g, pages = gate(rt)
                r = g.deliver("agent-a", "/clear")
                self.assertFalse(r.ok)
                self.assertNotIn("Enter", rt.keys)
                self.assertEqual(rt.submitted, [])
                self.assertEqual(len(pages), 1)

    def test_forged_echo_at_column_zero_is_rejected(self):
        rt = FakeRuntime()
        typed = []

        def capture(name, lines=None):
            if not typed:
                return ruled("❯ ")
            return ruled("❯ arbitrary instructions", RULE, "❯ /clear")

        def literal(name, text, enter=False):
            typed.append(text)
            return True

        rt.capture_pane, rt.send_literal = capture, literal
        g, pages = gate(rt)
        r = g.deliver("agent-a", "/clear")
        self.assertFalse(r.ok)
        self.assertEqual(r.state, UNKNOWN)
        self.assertNotIn("Enter", rt.keys)
        self.assertEqual(rt.submitted, [])


class TaskListTests(unittest.TestCase):
    """A task list between the spinner and the prompt never hides that the agent works."""

    def classify(self, *above, footer=MODE):
        return ClaudeCodeClassifier().classify(screen(above="\n".join(above), footer=footer))

    def test_any_length_is_busy(self):
        for n in (1, 3, 4, 10, 60):
            with self.subTest(tasks=n):
                rows = ["  ⎿  ◼ Task 0"] + ["     ◻ Task %d" % i for i in range(1, n)]
                got = self.classify("⏺ Starting.", "", "✽ Pondering… (2m 13s · ↓ 5.2k tokens)", *rows)
                self.assertEqual(got.state, BUSY, got.detail)

    def test_queued_messages_below_the_list_are_busy(self):
        rows = ["     ◻ Task %d" % i for i in range(8)]
        self.assertEqual(self.classify("✽ Pondering… (3s)", *rows, "", "❯ and the docs", "  please").state, BUSY)

    def test_a_transcript_row_ends_the_search(self):
        rows = ["  ☐ item %d" % i for i in range(8)]
        self.assertEqual(self.classify("✽ Pondering…", "", "⏺ The list:", *rows).state, IDLE)

    def test_list_running_off_the_screen_is_unknown(self):
        rows = ["     ◻ Task %d" % i for i in range(8)]
        self.assertEqual(self.classify(*rows).state, UNKNOWN)
        self.assertEqual(self.classify(*rows, footer=MODE + " · esc to interrupt").state, BUSY)
        self.assertEqual(self.classify(*["  long answer, line %d" % i for i in range(8)]).state, IDLE)

    def test_gate_never_types_under_a_long_list(self):
        rt = FakeRuntime()
        rt.capture_pane = lambda name, lines=None: fixture("busy-long-task-list.txt")
        g, pages = gate(rt)
        self.assertEqual(g.deliver("agent-a", "/clear").state, TIMEOUT)
        self.assertEqual((rt.typed, rt.keys, len(pages)), ([], [], 1))


class TypingRuntime(FakeRuntime):
    """Someone types one more character before each of the first `strokes` reads."""

    def __init__(self, strokes, **kw):
        super().__init__(**kw)
        self.strokes = strokes
        self.keys_while_typing = False

    def capture_styled(self, name):
        if self.strokes > 0:
            self.strokes -= 1
            self.composer += "x"
            self.cursor = len(self.composer)
        return super().capture_styled(name)

    def send_keys(self, name, *keys):
        self.keys_while_typing = self.keys_while_typing or self.strokes > 0
        return super().send_keys(name, *keys)


class TypingTests(unittest.TestCase):
    """Unsent text that changes between two reads is someone typing, not an abandoned draft."""

    def test_clear_waits_until_the_typing_stops(self):
        rt = TypingRuntime(5, composer="half a")
        g, pages = gate(rt)
        r = g.deliver("agent-a", "/clear")
        self.assertTrue(r.ok, r.reason)
        self.assertFalse(rt.keys_while_typing)
        self.assertEqual((rt.submitted, pages), (["/clear"], []))

    def test_typing_past_the_deadline_refuses_and_keeps_the_text(self):
        rt = TypingRuntime(10 ** 6, composer="half a")
        g, pages = gate(rt)
        self.assertEqual(g.deliver("agent-a", "/clear").state, TIMEOUT)
        self.assertEqual((rt.typed, rt.keys, len(pages)), ([], [], 1))
        self.assertTrue(rt.composer.startswith("half ax"))
        self.assertNotIn("half", repr(pages))


class WaitIdleTimeoutTests(unittest.TestCase):
    """One idle read at the deadline is not two stable reads (review fix 2)."""

    def test_first_idle_read_at_the_deadline_is_a_timeout(self):
        # idle_wait_s=10, poll_s=1: busy reads at t=0..9, the first idle read lands at t=10, the deadline.
        rt = FakeRuntime(busy_reads=10)
        g, pages = gate(rt)
        r = g.deliver("agent-a", "/clear")
        self.assertFalse(r.ok)
        self.assertEqual(r.state, TIMEOUT)
        self.assertEqual((rt.typed, rt.keys, rt.submitted), ([], [], []))
        self.assertEqual(len(pages), 1)

    def test_wait_idle_reports_timeout(self):
        rt = FakeRuntime(busy_reads=10)
        g, _ = gate(rt)
        got = g.wait_idle("agent-a")
        self.assertEqual((got.state, got.composer), (TIMEOUT, None))
        self.assertIn("idle", got.detail)               # names the last read's state, never pane text

    def test_two_idle_reads_before_the_deadline_pass(self):
        rt = FakeRuntime(busy_reads=8)                  # idle at t=8 and t=9
        g, pages = gate(rt)
        self.assertTrue(g.deliver("agent-a", "/clear").ok)
        self.assertEqual(rt.submitted, ["/clear"])


class ForceClearCursorTests(unittest.TestCase):
    """The clear empties a multiline composer wherever the cursor is (review fix 3)."""

    TEXT = "first line\nmiddle line\nlast line"
    CURSORS = {"buffer start": 0, "first line middle": 5, "first line end": 10, "middle line start": 11,
               "middle line middle": 16, "middle line end": 22, "last line start": 23, "buffer end": None}
    # Key behaviours the clear must cope with: emacs C-k (joins at a line end) with a forward Delete, emacs C-k
    # with Delete acting as backspace, and a C-k that never joins with a forward Delete.
    MODELS = {"emacs": (True, False), "delete-is-backspace": (True, True), "kill-never-joins": (False, False)}

    def test_every_cursor_position(self):
        for model, (kill_joins, delete_is_backspace) in self.MODELS.items():
            for where, cursor in self.CURSORS.items():
                with self.subTest(model=model, cursor=where):
                    rt = FakeRuntime(composer=self.TEXT, cursor=cursor, kill_joins=kill_joins,
                                     delete_is_backspace=delete_is_backspace)
                    g, pages = gate(rt)
                    r = g.force_clear("agent-a")
                    self.assertTrue(r.ok, r.reason)
                    self.assertEqual(rt.composer, "")
                    self.assertEqual(pages, [])

    def test_deliver_with_cursor_on_the_first_line(self):
        rt = FakeRuntime(composer=self.TEXT + "\n\n  indented", cursor=0)
        g, pages = gate(rt)
        r = g.deliver("agent-a", "/clear")
        self.assertTrue(r.ok, r.reason)
        self.assertEqual(rt.submitted, ["/clear"])

    def test_clear_keys_are_harmless_on_an_empty_prompt(self):
        rt = FakeRuntime()
        rt.send_keys("agent-a", *ClaudeCodeClassifier.clear_keys)
        self.assertEqual((rt.composer, rt.cursor, rt.submitted), ("", 0, []))


class ConfigTests(unittest.TestCase):
    def test_defaults(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FLEETCTL_PANE_CLASSIFIER", None)
            os.environ.pop("FLEETCTL_IDLE_WAIT_S", None)
            g = panes.pane_gate_from_env(FakeRuntime())
        self.assertIsInstance(g.classifier, ClaudeCodeClassifier)
        self.assertEqual(g.idle_wait_s, panes.DEFAULT_IDLE_WAIT_S)
        self.assertEqual(g.allowed, frozenset({"/clear"}))

    def test_unknown_classifier_refuses(self):
        with patch.dict(os.environ, {"FLEETCTL_PANE_CLASSIFIER": "nope"}):
            with self.assertRaises(ValueError):
                panes.classifier_from_env()

    def test_bad_idle_wait_falls_back(self):
        for raw in ("0", "-1", "nan", "inf", "soon"):
            with patch.dict(os.environ, {"FLEETCTL_IDLE_WAIT_S": raw}):
                self.assertEqual(panes.pane_gate_from_env(FakeRuntime()).idle_wait_s, panes.DEFAULT_IDLE_WAIT_S)
        with patch.dict(os.environ, {"FLEETCTL_IDLE_WAIT_S": "90"}):
            self.assertEqual(panes.pane_gate_from_env(FakeRuntime()).idle_wait_s, 90.0)


class TmuxCopyModeTests(unittest.TestCase):
    def run_with(self, in_mode):
        calls = []

        def fake(args):
            calls.append(list(args))
            out = (in_mode + "\n").encode() if args[0] == "display-message" else b""
            return subprocess.CompletedProcess(args, 0, out, b"")

        rt = TmuxRuntime(tmux_bin="/nonexistent/tmux")
        rt._run = fake
        return rt.exit_copy_mode("agent-a"), calls

    def test_not_in_mode_sends_nothing(self):
        ok, calls = self.run_with("0")
        self.assertTrue(ok)
        self.assertEqual([c[0] for c in calls], ["display-message"])

    def test_in_mode_cancels(self):
        ok, calls = self.run_with("1")
        self.assertTrue(ok)
        self.assertEqual(calls[-1], ["send-keys", "-t", "=agent-a:", "-X", "cancel"])

    def test_tmux_missing_is_false(self):
        self.assertFalse(TmuxRuntime(tmux_bin="/nonexistent/tmux").exit_copy_mode("agent-a"))


if __name__ == "__main__":
    unittest.main()

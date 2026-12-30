#!/usr/bin/env python3
"""fleetctl harness drivers (fleetctl/drivers.py): each harness gets its driver, a harness without one is checked for
existence only, and an answer of None never starts anything, whatever the harness."""
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fleetctl import clear as C
from fleetctl import context as X
from fleetctl import drivers as D
from fleetctl import supervise as S
from fleetctl.panes import UNKNOWN, ClaudeCodeClassifier
from fleetctl.runtime import PaneFacts


def row(**kw):
    return dict({"name": "agent-a", "cwd": "/srv/agents/agent-a", "launch_cmd": "run-agent agent-a"}, **kw)


class FakeLoader:
    error = ""

    def __init__(self, *rows):
        self.rows = rows

    def load(self):
        return [dict(r) for r in self.rows]


class FakeRuntime:
    """Answers has_session and session_state apart, and records which one was asked, and every spawn."""

    def __init__(self, has_session=True, session_state=True):
        self.answers = {"has_session": has_session, "session_state": session_state}
        self.asked, self.spawns = [], []

    def _answer(self, call):
        self.asked.append(call)
        return self.answers[call]

    def has_session(self, name):
        return self._answer("has_session")

    def session_state(self, name):
        return self._answer("session_state")

    def server_running(self):
        return True

    def spawn(self, name, *args, **kw):
        self.spawns.append(name)

    def capture_pane(self, name, lines=None):
        return "Context 45% (90k/200k)"


class LookupTests(unittest.TestCase):
    def test_each_harness_gets_its_driver(self):
        for fields, cls, source in (({}, D.ClaudeCodeDriver, X.PaneRegexContextSource),
                                    ({"harness": "claude-code"}, D.ClaudeCodeDriver, X.PaneRegexContextSource),
                                    ({"harness": "codex"}, D.CodexDriver, X.CodexContextSource),
                                    ({"harness": "hermes"}, D.HermesDriver, X.HermesContextSource)):
            with self.subTest(fields=fields):
                driver = D.driver_for(row(**fields), FakeRuntime())
                self.assertIs(type(driver), cls)
                self.assertEqual(driver.harness, D.harness_of(row(**fields)))
                self.assertIs(type(driver.context_source(FakeLoader(), X.DEFAULT_PANE_REGEX)), source)

    def test_session_server_and_kind(self):
        for harness, run_as, on_server, kind in (("claude-code", False, True, "session"),
                                                 ("claude-code", True, False, "session"),
                                                 ("codex", False, True, "session"), ("codex", True, False, "driver"),
                                                 ("hermes", False, False, "gateway"),
                                                 ("hermes", True, False, "gateway"),
                                                 ("other", False, True, "session"), ("other", True, False, "session")):
            with self.subTest(harness=harness, run_as=run_as):
                r = row(harness=harness, **({"run_as": "helper"} if run_as else {}))
                driver = D.driver_for(r, None)
                self.assertIs(driver.uses_session_server(r), on_server)
                self.assertEqual(driver.kind(r), kind)

    def test_bad_pane_regex_is_raised(self):
        for regex, error in (("ctx=(\\d+", re.error), ("ctx=(\\d+)", ValueError)):
            with self.assertRaises(error):
                D.context_sources(FakeLoader(), FakeRuntime(), regex)


class LivenessTests(unittest.TestCase):
    def test_an_ordinary_row_uses_has_session_and_a_run_as_row_session_state(self):
        for harness in ("claude-code", "codex", "other"):
            for run_as, want in (({}, "has_session"), ({"run_as": "helper"}, "session_state")):
                if harness == "codex" and run_as:
                    continue                            # asks codex-driver: test_none_never_starts_anything
                with self.subTest(harness=harness, run_as=run_as):
                    rt = FakeRuntime()
                    sup = S.Supervisor(FakeLoader(row(harness=harness, **run_as)), rt)
                    self.assertEqual(sup.sweep(now=1000)["sessions"]["agent-a"]["state"], "alive")
                    self.assertEqual(rt.asked, [want])

    def test_the_watcher_can_tell_a_slow_server_from_a_live_session(self):
        rt = FakeRuntime(has_session=True, session_state=None)      # what tmux answers after a timeout
        self.assertIsNone(X.session_alive(rt, row(), 1000))
        self.assertEqual(rt.asked, ["session_state"])

    def test_none_never_starts_anything(self):
        for harness in ("claude-code", "codex", "hermes", "other"):
            for run_as in ({}, {"run_as": "helper"}):
                with self.subTest(harness=harness, run_as=run_as):
                    rt = FakeRuntime(has_session=None, session_state=None)
                    sup = S.Supervisor(FakeLoader(row(harness=harness, **run_as)), rt)
                    with patch.object(D.codex, "alive", return_value=None), \
                            patch.object(D.hermes, "alive", return_value=None), \
                            patch.object(S.subprocess, "Popen", side_effect=AssertionError("launched")):
                        for now in (1000, 5000):
                            entry = sup.sweep(now=now)["sessions"]["agent-a"]
                            self.assertEqual((entry["state"], entry["attempts"]), ("unknown", 0))
                    self.assertEqual(rt.spawns, [])


class ReadyTests(unittest.TestCase):
    def test_claude_code_needs_its_process_and_a_known_screen(self):
        screens = ROOT / "tests" / "fixtures" / "panes" / "claude-code"
        rule = "─" * 40 + "\n"

        def ready(screen, command="claude", dead=False, facts=True):
            rt = FakeRuntime()
            rt.pane_facts = lambda name: PaneFacts(dead, 1, command, 200, 50, "/srv") if facts else None
            rt.capture_styled = lambda name: screen
            return D.driver_for(row(), rt).ready(row(), 1000)

        for name in ("idle-ruled", "busy-ruled", "dialog-permission", "unsent-ruled"):
            self.assertIs(ready((screens / (name + ".txt")).read_text(encoding="utf-8")), True, name)
        idle = (screens / "idle-ruled.txt").read_text(encoding="utf-8")
        self.assertIs(ready(idle, command="bash"), False)
        self.assertIs(ready(idle, dead=True), False)
        self.assertIs(ready("$ \n"), False)
        self.assertIs(ready(""), False)
        # Could not tell: no facts, no process name, no capture, a sequence or a screen that is not understood.
        for args in ({"screen": idle, "facts": False}, {"screen": idle, "command": ""}, {"screen": None},
                     {"screen": "\x1b[?25l" + idle}, {"screen": (rule + "❯ \n" + rule) * 2}):
            self.assertIsNone(ready(**args), args)
        with patch.object(ClaudeCodeClassifier, "_classify", side_effect=RuntimeError("bug")):
            self.assertIsNone(ready(idle))

    def test_codex_needs_the_queue_and_a_status_file_newer_than_the_start(self):
        queue, status = [{"type": "queue", "busy": True}, {"type": "done", "reason": "finished"}], {"updated": 1000}
        for reply, doc, started, want in (((queue, None), (status, None), 990, True),
                                          ((queue, None), (status, None), 1000, False),
                                          ((queue, None), (None, "missing"), 990, False),
                                          ((None, "command socket absent"), (status, None), 990, False),
                                          ((queue, None), (None, "unusable"), 990, None),
                                          ((queue, None), ({"updated": 5000}, None), 990, None),
                                          ((queue, None), (status, None), None, None),
                                          ((None, "command socket unusable"), (status, None), 990, None),
                                          (([{"type": "done", "reason": "timeout"}], None), (status, None), 990, None)):
            for run_as in ({}, {"run_as": "helper"}):
                r = row(harness="codex", codex_state_dir="/srv/state", **run_as)
                with patch.object(D.codex, "call", return_value=reply), \
                        patch.object(D.codex, "_status", return_value=doc):
                    self.assertIs(D.driver_for(r, None, started_at=started).ready(r, 1010), want, (reply, doc, started))

    def test_hermes_and_harnesses_without_a_check_of_their_own_use_alive(self):
        for answer in (True, False, None):
            r = row(harness="hermes")
            with patch.object(D.hermes, "alive", return_value=answer):
                self.assertIs(D.driver_for(r, None).ready(r, 1000), answer)
            for r in (row(harness="other"), row(harness="codex")):      # codex without a codex_state_dir
                self.assertIs(D.driver_for(r, FakeRuntime(session_state=answer)).ready(r, 1000), answer)


class UnknownHarnessTests(unittest.TestCase):
    def test_a_missing_session_is_spawned_and_its_context_is_never_read(self):
        r = row(harness="other")
        rt = FakeRuntime(has_session=False, session_state=False)
        self.assertIs(type(D.driver_for(r, rt)), D.SessionDriver)
        self.assertEqual(S.Supervisor(FakeLoader(r), rt).sweep(now=1000)["sessions"]["agent-a"]["state"], "spawned")
        self.assertEqual(rt.spawns, ["agent-a"])
        self.assertIs(X.session_alive(rt, r, 1000), False)
        self.assertIsNone(D.driver_for(r, rt).context_source(FakeLoader(r), X.DEFAULT_PANE_REGEX))
        for loader, want in ((FakeLoader(r), None), (FakeLoader(row()), X.ContextReading(90000, 200000))):
            sources = D.context_sources(loader, rt, X.DEFAULT_PANE_REGEX)
            self.assertEqual(sorted(sources), ["claude-code", "codex", "hermes"])
            self.assertEqual(X.RegistryContextSource(loader, sources).read("agent-a"), want)

    def test_a_clear_types_nothing_and_calls_no_socket(self):
        used = []

        class Untouchable:
            """Records every use, since the clear driver turns an exception into a refusal of its own."""
            scope_cmd, timeout_s = "", 5.0      # settings RowRoutedRuntime copies when it is built

            def __getattr__(self, attr):
                used.append(attr)
                raise AssertionError("used " + attr)

        r = row(harness="other", codex_socket="/run/a.sock", hermes_socket="/run/a.sock")
        page = Mock(**{"escalate.return_value": True})
        with patch.object(D.control_socket, "call", side_effect=lambda *a, **kw: used.append("socket")):
            drv = C.ClearDriver(FakeLoader(r), Untouchable(), ClaudeCodeClassifier(), bus=None, page=page)
            self.assertEqual(drv.handle("agent-a"), C.ClearResult(False, "unsupported session harness"))
            self.assertEqual(page.escalate.call_count, 1)
            self.assertEqual(drv.observe("agent-a").state, UNKNOWN)
            # The driver refuses on its own too, without the check in handle().
            for act in (D.driver_for(r, Untouchable()).clear, D.driver_for(r, Untouchable()).compact):
                self.assertEqual(act(r, Untouchable()), D.ClearOutcome(False, "unsupported session harness"))
        self.assertEqual((used, drv._last), ([], {}))

    def test_every_say_to_a_hermes_gateway_is_silent(self):
        sent = []

        def call(path, request, *a, **kw):
            sent.append(request)
            return [{"type": "queue", "busy": False}, {"type": "accepted"}, {"type": "done", "reason": "finished"}], None

        r = row(harness="hermes", hermes_socket="/run/a.sock")
        ctx = Mock(nudge="Start up.", clock=lambda: 0.0)
        ctx.gate.idle_wait_s, ctx.gate.poll_s = 5, 1
        with patch.object(D.control_socket, "call", side_effect=call):
            for act in ("clear", "compact"):
                self.assertTrue(getattr(D.driver_for(r, FakeRuntime()), act)(r, ctx).ok)
        says = [q for q in sent if q["op"] == "say"]
        self.assertEqual([q["text"] for q in says], ["/new", "Start up.", "/compress"])
        self.assertTrue(all(q.get("silent") is True and q.get("when") == "idle" for q in says), says)


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""fleetctl context watcher (fleetctl/context.py): the floors file, the claude-hud pane source, and the V1 rules
(below the floor nothing, one nudge at the ceiling, one force-clear when idle with a clean tree, a busy pane left
alone), plus one run through the real clear driver against a fake Claude Code pane.

No thread, tmux or real clock: sweeps take `now`, and the clear driver runs synchronously on a fake clock."""
import os
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from fleetctl import context as X
from fleetctl.panes import BUSY, DIALOG, IDLE, UNSENT, Classification

import test_fleetctl_clear as TC     # the clear driver's fake pane, bus, loader and pager

HOST = "box-a"


def status_line(tokens, limit=200000):
    return "[Opus] ███░░░░ Context %d%% (%dk/%dk)" % (tokens * 100 // limit, tokens // 1000, limit // 1000)


class StatusRuntime:
    """Only what the pane source needs: a captured pane per name."""

    def __init__(self, panes):
        self.panes = panes

    def capture_pane(self, name, lines=None):
        return self.panes.get(name)


class FakeSource(X.ContextSource):
    def __init__(self, tokens):
        self.tokens = tokens        # name -> int, or None for "cannot tell"

    def read(self, name):
        t = self.tokens.get(name)
        return None if t is None else X.ContextReading(t, 200000)


class FakeFloors:
    def __init__(self, table):
        self.table = table

    def load(self):
        return dict(self.table)

    def for_name(self, name, table=None):
        table = self.table if table is None else table
        return table.get(name) or table.get(X.DEFAULT_ROW)


class Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, name):
        self.calls.append(name)


class FakeBus(TC.FakeBus):
    def __init__(self, deliver=True):
        super().__init__()
        self.deliver = deliver

    def send_dm(self, name, text):
        self.dms.append((name, text))
        return self.deliver


def row(name, **kw):
    return TC.row(name, **kw)


def watcher(tokens, pane_state=IDLE, clean=True, floors=None, rows=None, bus=None, idle_s=600, **kw):
    states = pane_state if isinstance(pane_state, dict) else None
    observe = (lambda n: Classification(states[n] if states else pane_state, "", "test"))
    clear = Recorder()
    bus = bus if bus is not None else FakeBus()
    w = X.ContextWatcher(TC.FakeLoader(rows if rows is not None else [row("agent-a")]), FakeSource(tokens),
                         FakeFloors(floors if floors is not None else {"agent-a": X.Floors(100000, 160000)}),
                         bus=bus, clear=clear, observe=observe, tree_clean=lambda r: clean, idle_s=idle_s,
                         host=HOST, **kw)
    return w, bus, clear


class ParseTests(unittest.TestCase):
    def test_counts(self):
        self.assertEqual(X.parse_count("120000"), 120000)
        self.assertEqual(X.parse_count("120k"), 120000)
        self.assertEqual(X.parse_count("1.5M"), 1500000)
        self.assertEqual(X.parse_count(" 90 K "), 90000)
        for bad in ("", "k", "-5", "12x", None, "1e9"):
            self.assertIsNone(X.parse_count(bad), bad)


class FloorsFileTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "context-floors.conf")

    def tearDown(self):
        shutil.rmtree(self.dir)

    def write(self, text):
        with open(self.path, "w") as f:
            f.write(text)

    def test_rows_comments_and_default(self):
        self.write("# name floor ceiling\nhelper 120k 200k   # a busy one\n\n*  150000 250000\n")
        table = X.load_floors(self.path)
        self.assertEqual(table, {"helper": X.Floors(120000, 200000), "*": X.Floors(150000, 250000)})
        loader = X.FloorsLoader(self.path)
        self.assertEqual(loader.for_name("Helper"), X.Floors(120000, 200000))
        self.assertEqual(loader.for_name("other"), X.Floors(150000, 250000))

    def test_no_default_row_means_unmanaged(self):
        self.write("helper 120k 200k\n")
        self.assertIsNone(X.FloorsLoader(self.path).for_name("other"))

    def test_bad_rows_refuse_with_the_line(self):
        for text, want in (("helper 120k\n", "line 1"), ("a 1k 2k\nhelper lots 200k\n", "line 2"),
                           ("helper 300k 200k\n", "above ceiling"), ("a 1k 2k\na 1k 2k\n", "twice")):
            self.write(text)
            with self.assertRaises(ValueError) as cm:
                X.load_floors(self.path)
            self.assertIn(want, str(cm.exception))

    def test_bad_or_missing_file_keeps_the_last_good_copy(self):
        loader = X.FloorsLoader(self.path)
        with self.assertLogs("eph-broker.fleetctl.context", "ERROR"):
            self.assertEqual(loader.load(), {})                 # missing before any good read: nothing managed
        self.write("helper 120k 200k\n")
        self.assertIn("helper", loader.load())
        self.assertEqual(loader.error, "")
        self.write("helper 120k\n")
        with self.assertLogs("eph-broker.fleetctl.context", "ERROR"):
            self.assertEqual(loader.load(), {"helper": X.Floors(120000, 200000)})
        self.assertIn("line 1", loader.error)


class PaneSourceTests(unittest.TestCase):
    def test_claude_hud_status_line(self):
        pane = "⏺ Done.\n\n" + "─" * 40 + "\n❯ \n" + "─" * 40 + "\n" + status_line(170000) + "\n"
        src = X.PaneRegexContextSource(StatusRuntime({"agent-a": pane}))
        self.assertEqual(src.read("agent-a"), X.ContextReading(170000, 200000))

    def test_plain_and_decimal_forms(self):
        src = X.PaneRegexContextSource(StatusRuntime({"a": "Context 45% (90k/200k)", "b": "Context (1.2M/2M)"}))
        self.assertEqual(src.read("a"), X.ContextReading(90000, 200000))
        self.assertEqual(src.read("b"), X.ContextReading(1200000, 2000000))

    def test_no_status_line_or_no_pane_is_unknown(self):
        src = X.PaneRegexContextSource(StatusRuntime({"a": "⏺ hello\n❯ \n"}))
        self.assertIsNone(src.read("a"))
        self.assertIsNone(src.read("missing"))

    def test_transcript_text_above_the_tail_is_not_read(self):
        pane = "\n".join(["Context 99% (990k/1000k)"] + ["line %d" % i for i in range(20)])
        self.assertIsNone(X.PaneRegexContextSource(StatusRuntime({"a": pane})).read("a"))

    def test_lowest_match_wins(self):
        pane = "Context 99% (990k/1000k)\n" + status_line(50000)
        self.assertEqual(X.PaneRegexContextSource(StatusRuntime({"a": pane})).read("a").tokens, 50000)

    def test_custom_regex(self):
        src = X.PaneRegexContextSource(StatusRuntime({"a": "ctx=123456"}), regex=r"ctx=(?P<used>\d+)")
        self.assertEqual(src.read("a"), X.ContextReading(123456, None))
        with self.assertRaises(ValueError):
            X.PaneRegexContextSource(StatusRuntime({}), regex=r"ctx=(\d+)")

    def test_a_runtime_that_raises_is_unknown(self):
        class Boom:
            def capture_pane(self, name, lines=None):
                raise RuntimeError("down")
        with self.assertLogs("eph-broker.fleetctl.context", "WARNING"):
            self.assertIsNone(X.PaneRegexContextSource(Boom()).read("a"))


class CodexSourceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "status.json"
        self.doc = json.loads((ROOT / "tests" / "fixtures" / "codex-status.json").read_text())
        self.path.write_text(json.dumps(self.doc))
        self.row = row("agent-a", harness="codex", codex_state_dir=self.directory.name)
        self.loader = TC.FakeLoader([self.row, row("claude")])
        self.runtime = StatusRuntime({"claude": "Context 30% (60k/200k)"})
        self.source = X.CodexContextSource(self.loader, self.runtime, clock=lambda: 1000)

    def test_tokens_and_window_not_cumulative_usage(self):
        self.assertEqual(self.source.read("agent-a"), X.ContextReading(170000, 258400))
        self.doc.update(tokens=0, last_turn_ts=None)
        self.path.write_text(json.dumps(self.doc))
        self.assertEqual(self.source.read("agent-a"), X.ContextReading(0, 258400))

    def test_bad_status_is_unknown(self):
        for fields in ({"tokens": None}, {"tokens": True}, {"tokens": -1}, {"tokens": "170000"},
                       {"window": None}, {"window": True}, {"window": 0}, {"window": -1},
                       {"updated": True}, {"updated": 0}, {"updated": 699}, {"updated": 1031},
                       {"last_turn_ts": "yesterday"}, {"last_turn_ts": True}):
            with self.subTest(fields=fields):
                self.path.write_text(json.dumps(dict(self.doc, **fields)))
                self.assertIsNone(self.source.read("agent-a"))
        for raw in ("{bad json", "[]", "null", " " * (X.codex.MAX_BYTES + 1)):
            self.path.write_text(raw)
            self.assertIsNone(self.source.read("agent-a"))
        self.path.unlink()
        self.assertIsNone(self.source.read("agent-a"))
        self.assertIsNone(self.source.read("missing"))

    def test_heartbeat_freshness_boundaries_not_last_model_turn(self):
        for updated in (700, 1030):
            self.path.write_text(json.dumps(dict(self.doc, updated=updated, last_turn_ts=1)))
            self.assertEqual(self.source.read("agent-a").tokens, 170000)

    def test_optional_pane_fallback_requires_window_and_status_line(self):
        self.path.unlink()
        line = "00000000-0000-0000-0000-000000000001 · model · Context 75% used"
        self.runtime.panes["agent-a"] = line
        self.assertIsNone(self.source.read("agent-a"))       # percent alone is not a token count
        self.row["codex_context_window"] = 200000
        self.assertEqual(self.source.read("agent-a"), X.ContextReading(150000, 200000))
        self.runtime.panes["agent-a"] = "Context 75% used"
        self.assertIsNone(self.source.read("agent-a"))       # transcript prose is not a status line
        self.runtime.panes["agent-a"] = line + "\n" + "\n".join(["text"] * 6)
        self.assertIsNone(self.source.read("agent-a"))
        self.runtime.panes["agent-a"] = line.replace("75% used", "percent=75")
        self.row["codex_context_regex"] = r"Context percent=(?P<percent>\d+)"
        self.assertEqual(self.source.read("agent-a").tokens, 150000)
        self.path.write_text(json.dumps(dict(self.doc, tokens=None)))
        self.assertIsNone(self.source.read("agent-a"))       # never mask a fresh post-reset null

    def test_mixed_registry_routes_and_ceiling_nudges(self):
        source = X.RegistryContextSource(self.loader, {"claude-code": X.PaneRegexContextSource(self.runtime),
                                                      "codex": self.source})
        self.assertEqual(source.read("claude"), X.ContextReading(60000, 200000))
        self.assertEqual(source.read("agent-a"), X.ContextReading(170000, 258400))
        bus = FakeBus()
        w = X.ContextWatcher(self.loader, source, FakeFloors({"*": X.Floors(100000, 160000)}), bus=bus)
        status = w.sweep(now=1000)["agents"]
        self.assertEqual(status["agent-a"]["state"], "nudged")
        self.assertEqual(status["claude"]["state"], "below_floor")
        self.assertEqual([name for name, _ in bus.dms], ["agent-a"])
        self.row["harness"] = "unknown"
        self.assertIsNone(source.read("agent-a"))

    def test_run_as_context_never_falls_back_to_tmux(self):
        self.row.update(run_as="agent-user", codex_context_window=200000)
        with patch.object(self.runtime, "capture_pane", side_effect=AssertionError("no account tmux access")):
            self.assertEqual(self.source.read("agent-a"), X.ContextReading(170000, 258400))
            self.path.unlink()
            self.assertIsNone(self.source.read("agent-a"))

    def test_from_env_routes_codex_observer_into_force_clear(self):
        registry = Path(self.directory.name) / "registry.json"
        fields = {"FLEETCTL_CONTEXT": "1", "BROKER_HOST": HOST, "FLEETCTL_REGISTRY_PATH": str(registry)}
        self.row.update(run_as="agent-user", hermes_peer_uid=os.getuid())
        with TC.CodexSocket([TC.CodexTests.idle, TC.CodexTests.idle, TC.CodexTests.boot]) as server:
            self.row["codex_socket"] = server.path
            registry.write_text(json.dumps([self.row]))
            drv, _, pager, _ = TC.driver(TC.FakePane(command="codex"), rows=[self.row])
            with patch.dict(os.environ, fields):
                w = X.from_env(clear_driver=drv, bus_factory=lambda names: FakeBus())
                w.source.sources["codex"].clock = lambda: 1000
                w.floors = FakeFloors({"*": X.Floors(100000, 200000)})
                w.idle_s = 0
                w.tree_clean = lambda r: True
                self.assertEqual(w.sweep(now=1000)["agents"]["agent-a"]["state"], "force_cleared")
            self.assertTrue(drv.results["agent-a"].ok)
            self.assertEqual(pager.pages, [])


class WatcherTests(unittest.TestCase):
    def test_below_floor_does_nothing(self):
        w, bus, clear = watcher({"agent-a": 90000})
        for t in (0, 700, 1400):
            self.assertEqual(w.sweep(now=t)["agents"]["agent-a"]["state"], "below_floor")
        self.assertEqual((bus.dms, clear.calls), ([], []))

    def test_ceiling_sends_one_nudge(self):
        w, bus, clear = watcher({"agent-a": 170000}, pane_state=BUSY)
        self.assertEqual(w.sweep(now=0)["agents"]["agent-a"]["state"], "nudged")
        for t in (60, 120, 6000):
            self.assertEqual(w.sweep(now=t)["agents"]["agent-a"]["state"], "above_ceiling")
        self.assertEqual(len(bus.dms), 1)
        to, text = bus.dms[0]
        self.assertEqual(to, "agent-a")
        self.assertIn("170000", text)
        self.assertIn("160000", text)
        self.assertIn("clear-request", text)
        self.assertEqual(clear.calls, [])

    def test_nudge_rearms_after_dropping_below_the_floor(self):
        w, bus, _ = watcher({"agent-a": 170000}, pane_state=BUSY)
        w.sweep(now=0)
        w.source.tokens["agent-a"] = 20000
        w.sweep(now=60)
        w.source.tokens["agent-a"] = 165000
        w.sweep(now=120)
        self.assertEqual(len(bus.dms), 2)

    def test_undelivered_nudge_is_tried_again(self):
        bus = FakeBus(deliver=False)
        w, _, _ = watcher({"agent-a": 170000}, pane_state=BUSY, bus=bus)
        with self.assertLogs("eph-broker.fleetctl.context", "WARNING"):
            w.sweep(now=0)
        bus.deliver = True
        self.assertEqual(w.sweep(now=60)["agents"]["agent-a"]["state"], "nudged")
        self.assertEqual(len(bus.dms), 2)

    def test_idle_clean_above_floor_force_clears_once(self):
        w, bus, clear = watcher({"agent-a": 120000}, idle_s=600)
        self.assertEqual(w.sweep(now=0)["agents"]["agent-a"]["state"], "above_floor")     # idle clock starts
        self.assertEqual(w.sweep(now=300)["agents"]["agent-a"]["state"], "above_floor")
        self.assertEqual(w.sweep(now=600)["agents"]["agent-a"]["state"], "force_cleared")
        for t in (660, 1300, 5000):
            w.sweep(now=t)
        self.assertEqual(clear.calls, ["agent-a"])
        self.assertEqual(bus.dms, [])                   # under the ceiling: no nudge

    def test_force_clear_rearms_after_dropping_below_the_floor(self):
        w, _, clear = watcher({"agent-a": 120000}, idle_s=0)
        w.sweep(now=0)
        w.source.tokens["agent-a"] = 15000
        w.sweep(now=60)
        w.source.tokens["agent-a"] = 130000
        w.sweep(now=120)
        self.assertEqual(clear.calls, ["agent-a", "agent-a"])

    def test_force_clear_wins_over_the_nudge(self):
        w, bus, clear = watcher({"agent-a": 170000}, idle_s=0)
        self.assertEqual(w.sweep(now=0)["agents"]["agent-a"]["state"], "force_cleared")
        self.assertEqual((clear.calls, bus.dms), (["agent-a"], []))

    def test_busy_pane_is_never_force_cleared(self):
        for state in (BUSY, DIALOG, UNSENT):
            w, bus, clear = watcher({"agent-a": 170000}, pane_state=state, idle_s=0)
            for t in range(0, 3000, 60):
                w.sweep(now=t)
            self.assertEqual(clear.calls, [], state)
            self.assertEqual(len(bus.dms), 1, state)    # still nudged once at the ceiling

    def test_busy_in_between_restarts_the_idle_clock(self):
        states = {"agent-a": IDLE}
        w, _, clear = watcher({"agent-a": 120000}, pane_state=states, idle_s=600)
        w.sweep(now=0)
        states["agent-a"] = BUSY
        w.sweep(now=300)
        states["agent-a"] = IDLE
        w.sweep(now=360)
        w.sweep(now=900)
        self.assertEqual(clear.calls, [])
        w.sweep(now=960)
        self.assertEqual(clear.calls, ["agent-a"])

    def test_token_change_restarts_the_idle_clock(self):
        w, _, clear = watcher({"agent-a": 120000}, idle_s=600)
        w.sweep(now=0)
        w.source.tokens["agent-a"] = 125000             # it did a turn between two idle reads
        w.sweep(now=500)
        w.sweep(now=700)
        self.assertEqual(clear.calls, [])
        w.sweep(now=1100)
        self.assertEqual(clear.calls, ["agent-a"])

    def test_unknown_reading_gap_restarts_the_idle_clock(self):
        # Idle above the floor, then the reading drops out while the pane is busy, then the same token count reads
        # again at idle: the agent may have worked unseen, so only a fresh full idle interval may clear it.
        states = {"agent-a": IDLE}
        w, _, clear = watcher({"agent-a": 120000}, pane_state=states, idle_s=600)
        w.sweep(now=0)
        w.source.tokens["agent-a"] = None
        states["agent-a"] = BUSY
        self.assertEqual(w.sweep(now=300)["agents"]["agent-a"]["state"], "unknown")
        w.source.tokens["agent-a"] = 120000
        states["agent-a"] = IDLE
        w.sweep(now=600)
        w.sweep(now=1100)
        self.assertEqual(clear.calls, [])
        self.assertEqual(w.sweep(now=1200)["agents"]["agent-a"]["state"], "force_cleared")
        self.assertEqual(clear.calls, ["agent-a"])

    def test_failed_observation_restarts_the_idle_clock(self):
        fail = {"on": False}
        w, _, clear = watcher({"agent-a": 120000}, idle_s=600)
        ok_observe = w.observe

        def observe(name):
            if fail["on"]:
                raise RuntimeError("pane gone")
            return ok_observe(name)
        w.observe = observe
        w.sweep(now=0)
        fail["on"] = True
        with self.assertLogs("eph-broker.fleetctl.context", "ERROR"):
            self.assertEqual(w.sweep(now=300)["agents"]["agent-a"]["state"], "error")
        fail["on"] = False
        w.sweep(now=600)
        self.assertEqual(clear.calls, [])
        w.sweep(now=1200)
        self.assertEqual(clear.calls, ["agent-a"])

    def test_unknown_gap_keeps_the_one_shot_flags(self):
        w, bus, clear = watcher({"agent-a": 170000}, idle_s=0)
        w.sweep(now=0)                                  # force-cleared once
        w.sweep(now=60)                                 # still above the ceiling: nudged once
        w.source.tokens["agent-a"] = None
        w.sweep(now=120)
        w.source.tokens["agent-a"] = 170000
        for t in (180, 240, 300):
            w.sweep(now=t)
        self.assertEqual((clear.calls, len(bus.dms)), (["agent-a"], 1))

    def test_dirty_tree_is_not_force_cleared(self):
        w, _, clear = watcher({"agent-a": 120000}, clean=False, idle_s=0)
        for t in (0, 60, 120):
            self.assertEqual(w.sweep(now=t)["agents"]["agent-a"]["state"], "above_floor")
        self.assertEqual(clear.calls, [])

    def test_unmanaged_unknown_and_stood_down_are_left_alone(self):
        rows = [row("agent-a"), row("agent-b"), row("agent-c", stood_down=True)]
        w, bus, clear = watcher({"agent-a": None, "agent-b": 900000, "agent-c": 900000}, rows=rows, idle_s=0,
                                floors={"agent-a": X.Floors(1, 2), "agent-c": X.Floors(1, 2)})
        agents = w.sweep(now=0)["agents"]
        self.assertEqual({n: a["state"] for n, a in agents.items()},
                         {"agent-a": "unknown", "agent-b": "unmanaged", "agent-c": "stood_down"})
        self.assertEqual((bus.dms, clear.calls), ([], []))

    def test_default_floors_row_applies(self):
        w, bus, _ = watcher({"agent-a": 170000}, pane_state=BUSY, floors={"*": X.Floors(100000, 160000)})
        w.sweep(now=0)
        self.assertEqual(len(bus.dms), 1)

    def test_no_clear_driver_means_nudges_only(self):
        w = X.ContextWatcher(TC.FakeLoader([row("agent-a")]), FakeSource({"agent-a": 170000}),
                             FakeFloors({"agent-a": X.Floors(100000, 160000)}), bus=FakeBus(), idle_s=0)
        self.assertEqual(w.sweep(now=0)["agents"]["agent-a"]["state"], "nudged")


class StatusPane(TC.FakePane):
    """The clear driver's fake Claude Code pane, with a claude-hud status line that drops after /clear."""

    def __init__(self, tokens, **kw):
        super().__init__(**kw)
        self.tokens = tokens

    def capture_pane(self, name, lines=None):
        return super().capture_pane(name, lines) + status_line(self.tokens) + "\n"

    def _enter(self):
        if self.composer == "/clear" and not self.clear_breaks:
            self.tokens = 18000
        super()._enter()


class ThroughTheClearDriverTests(unittest.TestCase):
    """The force-clear goes through the clear driver's path: gates, /clear, confirm, boot nudge."""

    def run_watcher(self, pane):
        drv, bus, pager, _ = TC.driver(pane)
        w = X.ContextWatcher(TC.FakeLoader([row("agent-a")]), X.PaneRegexContextSource(pane),
                             FakeFloors({"agent-a": X.Floors(100000, 160000)}), bus=bus,
                             clear=lambda n: drv.run(lambda: drv.handle(n)), observe=drv.gate.observe,
                             tree_clean=lambda r: True, idle_s=600)
        return w, drv, bus, pager

    def test_idle_agent_is_cleared_and_nudged(self):
        pane = StatusPane(130000)
        w, drv, bus, pager = self.run_watcher(pane)
        w.sweep(now=0)
        self.assertEqual(w.sweep(now=600)["agents"]["agent-a"]["state"], "force_cleared")
        self.assertEqual(drv.results["agent-a"], TC.C.ClearResult(True, "cleared and nudged"))
        self.assertEqual(pane.submitted, ["/clear", TC.NUDGE])
        self.assertEqual(w.sweep(now=660)["agents"]["agent-a"]["state"], "below_floor")
        self.assertEqual((bus.dms, pager.pages), ([], []))

    def test_busy_agent_is_only_nudged(self):
        pane = StatusPane(170000, busy_forever=True)
        w, drv, bus, pager = self.run_watcher(pane)
        for t in range(0, 3000, 60):
            w.sweep(now=t)
        self.assertEqual(pane.typed, [])
        self.assertEqual(drv.results, {})
        self.assertEqual([to for to, _ in bus.dms], ["agent-a"])
        self.assertEqual(pager.pages, [])


@unittest.skipUnless(shutil.which("git"), "git not installed")
class GitTreeCleanTests(unittest.TestCase):
    def test_clean_dirty_and_not_a_repo(self):
        d = tempfile.mkdtemp()
        try:
            env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            subprocess.run(["git", "init", "-q", d], check=True, env=env)
            self.assertTrue(X.git_tree_clean(d))
            with open(os.path.join(d, "notes.txt"), "w") as f:
                f.write("unsaved work\n")
            self.assertFalse(X.git_tree_clean(d))       # untracked files count
            self.assertFalse(X.git_tree_clean(os.path.join(d, "no-such-dir")))
            self.assertFalse(X.git_tree_clean(""))
        finally:
            shutil.rmtree(d)

    def test_hidden_untracked_files_still_block_the_force_clear(self):
        d = tempfile.mkdtemp()
        try:
            env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            subprocess.run(["git", "init", "-q", d], check=True, env=env)
            subprocess.run(["git", "-C", d, "config", "status.showUntrackedFiles", "no"], check=True, env=env)
            with open(os.path.join(d, "notes.txt"), "w") as f:
                f.write("unsaved work\n")
            self.assertFalse(X.git_tree_clean(d))
            clear = Recorder()
            w = X.ContextWatcher(TC.FakeLoader([row("agent-a", cwd=d)]), FakeSource({"agent-a": 120000}),
                                 FakeFloors({"agent-a": X.Floors(100000, 160000)}), bus=FakeBus(), clear=clear,
                                 observe=lambda n: Classification(IDLE, "", "test"), idle_s=0)
            for t in (0, 60, 120):
                self.assertEqual(w.sweep(now=t)["agents"]["agent-a"]["state"], "above_floor")
            self.assertEqual(clear.calls, [])
        finally:
            shutil.rmtree(d)


class ConfigTests(unittest.TestCase):
    def env(self, **kw):
        base = {k: v for k, v in os.environ.items() if not k.startswith("FLEETCTL_")}
        base.update(kw)
        return patch.dict(os.environ, base, clear=True)

    def test_off_by_default(self):
        with self.env():
            self.assertIsNone(X.from_env(runtime=StatusRuntime({}), bus_factory=lambda names: FakeBus()))

    def test_on_builds_a_watcher_wired_to_the_clear_driver(self):
        pane = StatusPane(130000)
        drv = TC.driver(pane)[0]
        with self.env(FLEETCTL_CONTEXT="1", FLEETCTL_CONTEXT_IDLE_S="120", FLEETCTL_CONTEXT_PERIOD_S="30",
                      FLEETCTL_CONTEXT_FLOORS_PATH="/nonexistent/floors.conf"):
            w = X.from_env(clear_driver=drv, bus_factory=lambda names: FakeBus())
        self.assertIsInstance(w, X.ContextWatcher)
        self.assertEqual((w.idle_s, w.period, w.floors.path), (120.0, 30.0, "/nonexistent/floors.conf"))
        # The pane source routes each name to its row's own server, over the clear driver's runtime.
        self.assertIs(w.source.sources["claude-code"].runtime.base, pane)
        self.assertIsNotNone(w.clear)

    def test_default_floors_path_is_in_the_config_dir(self):
        with self.env(CONFIG_DIR="/etc/eph-broker"):
            self.assertEqual(X.floors_path(), "/etc/eph-broker/context-floors.conf")

    def test_bad_settings(self):
        with self.env(FLEETCTL_CONTEXT="1", FLEETCTL_CONTEXT_PANE_REGEX="ctx=(\\d+"):
            with self.assertLogs("eph-broker.fleetctl.context", "ERROR"):
                self.assertIsNone(X.from_env(runtime=StatusRuntime({}), bus_factory=lambda names: FakeBus()))
        with self.env(FLEETCTL_CONTEXT="1", FLEETCTL_CONTEXT_IDLE_S="soon"):
            with self.assertLogs("eph-broker.fleetctl.context", "ERROR"):
                w = X.from_env(runtime=StatusRuntime({}), bus_factory=lambda names: FakeBus())
        self.assertEqual(w.idle_s, X.DEFAULT_IDLE_S)
        self.assertIsNone(w.clear)                      # no clear driver: nudges only


if __name__ == "__main__":
    unittest.main()

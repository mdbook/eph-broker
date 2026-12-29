#!/usr/bin/env python3
"""fleetctl context watcher (fleetctl/context.py): the floors file, the claude-hud pane source, and the V1 rules
(below the floor nothing, one nudge at the ceiling, one force-clear when idle with a clean tree, a busy pane left
alone), plus one run through the real clear driver against a fake Claude Code pane.

No thread, tmux or real clock: sweeps take `now`, and the clear driver runs synchronously on a fake clock."""
import contextlib
import io
import os
import json
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from fleetctl import context as X
from fleetctl import inflight_check as I
from fleetctl import tree_check
from fleetctl.panes import BUSY, DIALOG, IDLE, UNKNOWN, UNSENT, Classification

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


class HermesSourceTests(unittest.TestCase):
    STARTED = 1000

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        (self.home / "state").mkdir()
        self.pid = self.home / "gateway.pid"
        self.pid.write_text("4242")
        os.utime(self.pid, (self.STARTED, self.STARTED))
        self.row = row("agent-a", harness="hermes", hermes_home=str(self.home), hermes_context_window=200000,
                       hermes_health_url="http://127.0.0.1:9/health")
        self.queue = {"type": "queue", "busy": False, "session_id": "main"}

    def write(self, raw=None, **record):
        doc = {"sessions": {"main": dict({"prompt_tokens": 12345, "ts": 1000}, **record),
                            "side": {"prompt_tokens": 190000, "ts": 2000}}}
        (self.home / "state" / "context.json").write_text(json.dumps(doc) if raw is None else raw)

    def read(self):
        with TC.CodexSocket([[self.queue]]) as server:
            self.row["hermes_socket"] = server.path
            return X.HermesContextSource(TC.FakeLoader([self.row])).read("agent-a")

    def test_good_record_of_the_main_session(self):
        self.write()
        self.assertEqual(self.read(), X.ContextReading(12345, 200000))
        self.write(prompt_tokens=0, ts=1000.5)
        self.assertEqual(self.read(), X.ContextReading(0, 200000))

    def test_home_defaults_to_the_sockets_folder(self):
        del self.row["hermes_home"]
        with TC.CodexSocket([[self.queue]]) as server:
            self.home = Path(server.directory.name)
            (self.home / "state").mkdir()
            (self.home / "gateway.pid").write_text("4242")
            self.write(ts=int(time.time()) + 5)
            self.row["hermes_socket"] = server.path
            self.assertEqual(X.HermesContextSource(TC.FakeLoader([self.row])).read("agent-a").tokens, 12345)

    def test_bad_missing_or_stale_records_give_no_reading(self):
        for fields in ({"ts": 999}, {"ts": None}, {"ts": True}, {"ts": "1000"}, {"ts": float("nan")},
                       {"ts": float("inf")}, {"prompt_tokens": None}, {"prompt_tokens": -1},
                       {"prompt_tokens": True}, {"prompt_tokens": 1.5}, {"prompt_tokens": "12345"}):
            with self.subTest(fields=fields):
                self.write(**fields)
                self.assertIsNone(self.read())
        for raw in ("{bad json", "[]", "{}", '{"sessions": []}', '{"sessions": {"main": 5}}',
                    " " * (X.hermes.MAX_BYTES + 1)):
            self.write(raw)
            self.assertIsNone(self.read())
        (self.home / "state" / "context.json").unlink()
        self.assertIsNone(self.read())

    def test_session_pid_and_window_are_required(self):
        self.write()
        for queue in ({"session_id": "other"}, {"session_id": None}, {"session_id": ["main"]}, {"busy": None}):
            with self.subTest(queue=queue):
                good, self.queue = self.queue, dict(self.queue, **queue)
                self.assertIsNone(self.read())
                self.queue = good
        self.assertIsNotNone(self.read())
        os.utime(self.pid, (1001, 1001))            # the gateway restarted since the record was written
        self.assertIsNone(self.read())
        self.pid.unlink()
        self.assertIsNone(self.read())
        del self.row["hermes_context_window"]
        self.row["hermes_socket"] = "/nonexistent/control.sock"
        self.assertIsNone(X.HermesContextSource(TC.FakeLoader([self.row])).read("agent-a"))

    def test_from_env_reads_and_force_clears_a_hermes_row(self):
        self.write(prompt_tokens=170000)
        registry = self.home / "registry.json"
        fields = {"FLEETCTL_CONTEXT": "1", "BROKER_HOST": HOST, "FLEETCTL_REGISTRY_PATH": str(registry)}
        queue = [self.queue]
        with TC.CodexSocket([queue, queue, queue, TC.HermesTests.held, TC.HermesTests.accepted]) as server:
            self.row["hermes_socket"] = server.path
            registry.write_text(json.dumps([self.row]))
            drv, _, pager, _ = TC.driver(TC.FakePane(), rows=[self.row])
            with patch.dict(os.environ, fields):
                w = X.from_env(clear_driver=drv, bus_factory=lambda names: FakeBus())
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


class RetryTests(unittest.TestCase):
    """A refused force-clear, tried again with retry_s, through the real clear driver."""

    def setUp(self):
        self.pane = StatusPane(130000)
        self.drv, _, self.pager, self.clock = TC.driver(self.pane)
        self.w = self.watcher(retry_s=300)

    def watcher(self, **kw):
        return X.ContextWatcher(TC.FakeLoader([row("agent-a")]), X.PaneRegexContextSource(self.pane),
                                FakeFloors({"agent-a": X.Floors(100000, 160000)}), clear=self.drv.force,
                                observe=lambda n: Classification(self.seen, "", "test"), tree_clean=lambda r: True,
                                idle_s=60, **kw)

    seen = IDLE

    def states(self, *times):
        return [self.w.sweep(now=t)["agents"]["agent-a"]["state"] for t in times]

    def test_a_refusal_then_a_successful_retry(self):
        self.pane.busy_forever = True                       # goes busy between the watcher's look and the gate's
        self.assertEqual(self.states(0, 60), ["above_floor", "force_cleared"])
        self.assertEqual(len(self.pager.pages), 1)
        self.pane.busy_forever = False
        self.assertEqual(self.states(120, 419), ["above_floor"] * 2)        # the refusal was seen at 120
        self.assertEqual(self.states(420, 480), ["force_cleared", "below_floor"])
        self.assertEqual(self.pane.submitted, ["/clear", TC.NUDGE])
        self.assertEqual(len(self.pager.pages), 1)

    def test_work_after_the_refusal_restarts_the_idle_clock(self):
        self.pane.busy_forever = True
        self.states(0, 60, 120)
        self.seen = BUSY
        self.states(400)
        self.seen = IDLE
        self.assertEqual(self.states(420, 479, 480), ["above_floor", "above_floor", "force_cleared"])

    def test_no_retry_by_default_while_one_runs_or_after_a_success(self):
        self.pane.busy_forever = True
        self.w = self.watcher()
        self.assertEqual(self.states(0, 60, 9000, 99000).count("force_cleared"), 1)
        for result in (None, TC.C.ClearResult(True, "")):
            self.w = self.watcher(retry_s=300)
            attempt = TC.C.Attempt()
            attempt.result = result
            self.w.clear = lambda name: attempt
            self.assertEqual(self.states(0, 60, 9000, 99000).count("force_cleared"), 1)

    def test_same_reason_pages_again_only_after_four_hours(self):
        self.pane.busy_forever = True
        self.assertFalse(self.drv.force("agent-a").result.ok)
        paged_at = self.clock.t
        self.drv.force("agent-a", retry=True)
        self.assertEqual(len(self.pager.pages), 1)
        self.pane.busy_forever, self.pane.dead = False, True                # another reason
        self.drv.force("agent-a", retry=True)
        self.drv.force("agent-a", retry=True)
        self.assertEqual(len(self.pager.pages), 2)
        self.clock.t = paged_at + TC.C.RETRY_PAGE_S + 60
        self.drv.force("agent-a", retry=True)
        self.drv.force("agent-a", retry=True)
        self.assertEqual(len(self.pager.pages), 3)
        self.drv.force("agent-a")                           # a new climb, or the agent's own request: always
        self.drv.handle("agent-a")
        self.assertEqual(len(self.pager.pages), 5)

    def test_undelivered_page_is_sent_again_and_the_cooldown_is_one_reason(self):
        self.assertTrue(self.drv.force("agent-a").result.ok)
        self.pager.deliver = False
        self.drv.force("agent-a")
        self.pager.deliver = True
        for _ in range(3):
            self.clock.t += 60                              # the reason text counts the seconds left
            self.assertIn("cooling down", self.drv.force("agent-a", retry=True).result.reason)
        self.assertEqual(len(self.pager.pages), 2)

    def test_a_timeout_is_one_reason_whatever_was_read_last(self):
        self.drv._retrying.add("agent-a")
        for last in ("busy, spinner above", "busy, spinner below"):
            self.drv._gate_page("agent-a", "pane is not idle: timeout (no two matching reads before the deadline"
                                           " (last read: %s))" % last)
        self.assertEqual(len(self.pager.pages), 1)

    def test_a_reload_keeps_the_page_limit(self):
        self.pane.dead = True
        self.drv.force("agent-a")
        new, _, pager, _ = TC.driver(self.pane)
        new.take_over(self.drv)
        new.force("agent-a", retry=True)
        self.assertEqual(pager.pages, [])


class EarlyRuleTests(unittest.TestCase):
    """The urgent and churn rules skip the idle wait and nothing else."""
    URGENT, CHURN = {"urgent_tokens": 20000}, {"churn_s": 1800}

    def state(self, w, now):
        return w.sweep(now=now)["agents"]["agent-a"]["state"]

    def test_urgent_clears_at_the_first_idle_sweep(self):
        w, _, clear = watcher({"agent-a": 179999}, **self.URGENT)
        self.state(w, 0)
        self.assertEqual(clear.calls, [])
        w.source.tokens["agent-a"] = 180000
        self.assertEqual(self.state(w, 60), "force_cleared")
        self.assertEqual(self.state(w, 120), "above_ceiling")               # still one per climb

    def test_churn_clears_an_agent_that_never_sits_still(self):
        panes = {"agent-a": BUSY}
        w, _, clear = watcher({"agent-a": 170000}, pane_state=panes, **self.CHURN)
        for t in range(0, 1800, 60):
            panes["agent-a"] = IDLE if t % 120 else BUSY
            w.source.tokens["agent-a"] += 10
            self.state(w, t)
        self.assertEqual(clear.calls, [])
        panes["agent-a"] = IDLE
        self.assertEqual(self.state(w, 1800), "force_cleared")

    def test_churn_time_restarts_below_the_ceiling_and_when_unreadable(self):
        for gap in (150000, None):
            w, _, clear = watcher({"agent-a": 170000}, idle_s=99999, **self.CHURN)
            self.state(w, 0)
            w.source.tokens["agent-a"] = gap
            self.state(w, 900)
            w.source.tokens["agent-a"] = 170000
            for t in (960, 1800, 2759):
                self.state(w, t)
            self.assertEqual(clear.calls, [])
            self.assertEqual(self.state(w, 2760), "force_cleared")

    def test_neither_rule_fires_on_a_busy_pane_a_dirty_tree_or_something_in_flight(self):
        for rule in (self.URGENT, self.CHURN):
            for state in (BUSY, DIALOG, UNSENT):
                w, _, clear = watcher({"agent-a": 190000}, pane_state=state, **rule)
                for t in (0, 1800, 9000):
                    self.state(w, t)
                self.assertEqual(clear.calls, [], (rule, state))
            for answer, clean, cleared in ((I.CLEAR, False, 0), (I.INFLIGHT, True, 0), (I.UNKNOWN, True, 0),
                                           (I.CLEAR, True, 1)):
                w, _, clear = watcher({"agent-a": 190000}, clean=clean, idle_s=99999, inflight=True, **rule)
                with patch.object(I, "check", return_value={"state": answer, "reason": "x"}):
                    for t in (0, 1800, 9000):
                        self.state(w, t)
                self.assertEqual(len(clear.calls), cleared, (rule, answer, clean))

    def test_nudge_repeats_after_growth(self):
        w, bus, _ = watcher({"agent-a": 170000}, pane_state=BUSY, renudge_tokens=20000)
        for t, (tokens, sent) in enumerate(((170000, 1), (189999, 1), (190000, 2), (200000, 2), (165000, 2),
                                            (184999, 2), (185000, 3))):
            w.source.tokens["agent-a"] = tokens
            self.state(w, t)
            self.assertEqual(len(bus.dms), sent, tokens)

    def test_dry_run_names_the_rule_and_sends_nothing(self):
        for tokens, rule, kw in ((120000, "idle", {}), (190000, "urgent", self.URGENT), (170000, "churn", self.CHURN)):
            pager = TC.Pager()
            w, bus, clear = watcher({"agent-a": tokens}, dry_run=True, retry_s=60, page=pager.escalate,
                                    idle_s=600 if rule == "idle" else 99999, **kw)
            with self.assertLogs("eph-broker.fleetctl.context", "INFO") as cm:
                states = [self.state(w, t) for t in (0, 1800, 9000)]
            self.assertEqual(states.count("would_force_clear"), 1)
            lines = [line for line in cm.output if "would force-clear" in line]
            self.assertEqual(len(lines), 1)
            self.assertIn("the %s rule would force-clear agent-a" % rule, lines[0])
            self.assertEqual((bus.dms, clear.calls, pager.pages), ([], [], []))
            self.assertEqual(sum("would be nudged" in line for line in cm.output), int(tokens >= 160000))

    def test_dry_run_does_not_page_a_long_hold(self):
        pager = TC.Pager()
        w, _, clear = watcher({"agent-a": 120000}, idle_s=0, inflight=True, dry_run=True, page=pager.escalate)
        with patch.object(I, "check", return_value={"state": I.INFLIGHT, "reason": "x"}):
            self.state(w, 0)
            self.state(w, 5 * 3600)
        self.assertEqual((pager.pages, clear.calls), ([], []))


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


@unittest.skipUnless(shutil.which("git"), "git not installed")
class UntrackedAgeTests(unittest.TestCase):
    """git_tree_clean with an untracked window. Files are made now; `clock` moves the check into the future."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.git("init", "-q")
        self.write("tracked.txt", "one\n")
        self.git("add", "tracked.txt")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "first")

    def git(self, *args, cwd=None):
        env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        subprocess.run(["git", "-C", cwd or self.dir] + list(args), check=True, env=env)

    def write(self, rel, text="text\n"):
        path = os.path.join(self.dir, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        return path

    def clean(self, untracked_s=3600, later=7200, cwd=None, **kw):
        return X.git_tree_clean(cwd or self.dir, untracked_s=untracked_s, clock=lambda: time.time() + later, **kw)

    def test_old_untracked_passes_only_with_the_setting(self):
        self.write("old notes\nü.txt")                  # -z: such names are not quoted
        self.assertTrue(self.clean())
        self.assertFalse(self.clean(untracked_s=0))
        self.assertFalse(X.git_tree_clean(self.dir, clock=lambda: time.time() + 7200))

    def test_fresh_untracked_blocks(self):
        path = self.write("notes.txt")
        self.assertFalse(self.clean(later=0))
        os.utime(path, (1, 1))                          # an old date on a file that only just appeared
        self.assertFalse(self.clean(later=0))
        os.utime(path, (time.time() + 7000,) * 2)       # one fresh file among old ones
        self.write("old.txt")
        self.assertFalse(self.clean())

    def test_tracked_and_staged_changes_always_block(self):
        self.write("old.txt")
        self.write("tracked.txt", "two\n")
        self.assertFalse(self.clean())
        self.git("add", "tracked.txt")
        self.assertFalse(self.clean())

    def test_staged_new_file_and_rename_block(self):
        self.write("new.txt")
        self.git("add", "new.txt")
        self.assertFalse(self.clean())
        self.git("rm", "-q", "--cached", "new.txt")
        self.assertTrue(self.clean())
        self.git("mv", "tracked.txt", "moved.txt")
        self.assertFalse(self.clean())

    def test_paths_resolve_from_a_subdirectory(self):
        self.write("sub/old.txt")
        self.write("other/old.txt")
        self.assertTrue(self.clean(cwd=os.path.join(self.dir, "sub")))

    def test_unreadable_file_blocks(self):
        self.write("notes.txt")
        # Patched, not chmod: root (a CI container) can read any mode.
        with patch.object(X.os, "access", return_value=False):
            self.assertFalse(self.clean())
        with patch.object(X.os, "lstat", side_effect=PermissionError("no")):
            self.assertFalse(self.clean())

    def test_nested_repo_blocks_and_a_dangling_symlink_is_judged_as_itself(self):
        os.symlink("/nonexistent/target", os.path.join(self.dir, "link"))
        self.assertTrue(self.clean())
        self.write("nested/file.txt")
        nested = os.path.join(self.dir, "nested")
        self.git("init", "-q", cwd=nested)
        self.git("add", "file.txt", cwd=nested)
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "n", cwd=nested)
        self.assertFalse(self.clean())

    def test_one_time_limit_covers_the_whole_check(self):
        self.write("old.txt")
        self.assertEqual(self.clean(timeout_s=0), (False, "the git check timed out after 0s"))
        # git answers in time, then the clock runs out before the files are checked.
        real, ticks = X.subprocess.run, [0.0]

        def slow(argv, **kw):
            self.assertLessEqual(kw["timeout"], 12.0 - ticks[0])
            r = real(argv, **dict(kw, timeout=30))
            ticks[0] += 4.0
            return r

        with patch.object(X.subprocess, "run", slow), patch.object(X.time, "monotonic", lambda: ticks[0]):
            self.assertEqual(self.clean(timeout_s=12.0), (False, "the git check timed out after 12s"))
        self.assertEqual(ticks[0], 12.0)                # filter list, status, top folder


@unittest.skipUnless(shutil.which("git"), "git not installed")
class ForeignTreeTests(unittest.TestCase):
    """git_tree_clean on a repo whose owner and config the watcher does not trust, and its reasons."""
    LOGGER = "eph-broker.fleetctl.context"
    git, write = UntrackedAgeTests.git, UntrackedAgeTests.write

    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.base)
        self.dir = os.path.join(self.base, "repo")
        self.ran = os.path.join(self.base, "ran")       # exists once a program from the repo's config has run
        self.script = os.path.join(self.base, "script")
        with open(self.script, "w") as f:
            f.write("#!/bin/sh\ntouch '%s'\ncat\n" % self.ran)
        os.chmod(self.script, 0o755)
        self.gitconfig = os.path.join(self.base, "gitconfig")
        Path(self.gitconfig).write_text("")
        p = patch.dict(os.environ, GIT_CONFIG_GLOBAL=self.gitconfig, GIT_CONFIG_NOSYSTEM="1")
        p.start()
        self.addCleanup(p.stop)
        os.mkdir(self.dir)
        self.git("init", "-q")
        self.write("NOW.md", "one\n")
        self.write("sub/work.txt", "one\n")
        self.commit()

    def commit(self, cwd=None):
        self.git("add", "-A", cwd=cwd)
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "c", cwd=cwd)

    def check(self, cwd=None, **kw):
        return X.git_tree_clean(cwd or self.dir, **kw)

    def test_another_owners_repo_is_checked_also_from_a_subfolder(self):
        sub = os.path.join(self.dir, "sub")
        link = os.path.join(self.base, "link")
        os.symlink(sub, link)
        # Git's own test knob: every repo looks foreign-owned, without chown or root.
        with patch.dict(os.environ, GIT_TEST_ASSUME_DIFFERENT_OWNER="1"):
            plain = subprocess.run(["git", "-C", sub, "status"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertIn(b"dubious ownership", plain.stderr)
            for cwd in (self.dir, sub, link):
                self.assertEqual(self.check(cwd), (True, ""))
            self.write("sub/work.txt", "two\n")
            for cwd in (self.dir, sub, link):
                self.assertEqual(self.check(cwd), (False, "unsaved changes, first in sub/work.txt"))
        self.assertEqual(Path(self.gitconfig).read_text(), "")

    def test_an_empty_dot_git_folder_is_not_the_top(self):
        os.mkdir(os.path.join(self.dir, "sub", ".git"))
        self.assertTrue(self.check(os.path.join(self.dir, "sub")))

    def test_a_missing_cwd_under_a_clean_repo_blocks(self):
        self.assertTrue(self.check())
        gone = os.path.join(self.dir, "gone")
        self.assertEqual(self.check(gone), (False, "git failed: [Errno 2] No such file or directory: %r" % gone))
        self.assertRegex(self.check(os.path.join(self.dir, "NOW.md")).reason, "^git failed: .*Not a directory")

    def test_an_unreadable_dot_git_under_a_clean_repo_blocks(self):
        inner = os.path.join(self.dir, "inner")
        os.mkdir(inner)
        self.git("init", "-q", cwd=inner)
        self.write("inner/work.txt")
        self.write(".gitignore", "inner/\n")
        self.git("add", ".gitignore")
        self.commit()
        self.assertTrue(self.check())
        head, real = os.path.join(inner, ".git", "HEAD"), os.lstat

        def lstat(path, **kw):                          # patched, not chmod: root (a CI container) can enter any folder
            if path == head:
                raise PermissionError(13, "Permission denied", path)
            return real(path, **kw)

        with patch.object(X.os, "lstat", lstat):
            self.assertEqual(self.check(inner), (False, "git failed: [Errno 13] Permission denied: %r" % head))

    def test_refusal_and_no_repo_give_gits_error_line(self):
        refused = subprocess.CompletedProcess([], 128, b"", b"warning: x\nfatal: detected dubious\x1b[2J ownership\n")
        with patch.object(X.subprocess, "run", return_value=refused):
            self.assertEqual(self.check(), (False, "git failed: fatal: detected dubious?[2J ownership"))
        plain = os.path.join(self.base, "plain")
        os.mkdir(plain)
        self.assertRegex(self.check(plain).reason, "^git failed: fatal: not a git repository")
        with patch.object(X.subprocess, "run", side_effect=FileNotFoundError("no git")):
            self.assertEqual(self.check(), (False, "git failed: no git"))

    def test_a_folder_git_could_not_look_into_blocks(self):
        real = subprocess.run
        for line, clean in ((b"warning: could not open directory 'private/': Permission denied\n", False),
                            (b"sub/work.txt: Permission denied\n", False),
                            (b"warning: unable to access '.gitignore': Permission denied\n", True)):
            def run(argv, **kw):
                r = real(argv, **kw)
                if "status" in argv:
                    r.stderr = line
                return r
            with patch.object(X.subprocess, "run", run):
                self.assertEqual(self.check().clean, clean, line)

    def dirty_stat(self, rel, cwd=None):
        """Same content, new times: git has to read the file, through its clean filter, to compare it."""
        os.utime(os.path.join(cwd or self.dir, rel), (1, 1))

    def test_fsmonitor_and_hooks_of_the_repo_do_not_run(self):
        self.git("config", "core.fsmonitor", self.script)
        shutil.copy(self.script, os.path.join(self.dir, ".git", "hooks", "post-index-change"))
        self.git("status", "--porcelain")
        self.assertTrue(os.path.exists(self.ran))       # the trap works
        os.unlink(self.ran)
        self.dirty_stat("NOW.md")
        self.assertTrue(self.check())
        self.assertFalse(os.path.exists(self.ran))

    def test_filter_drivers_of_the_repo_do_not_run(self):
        included = os.path.join(self.base, "included")
        Path(included).write_text('[filter "a=b.C"]\n\tclean = %s\n\trequired = true\n' % self.script)
        self.write(".gitattributes", "NOW.md filter=x\nsub/work.txt filter=a=b.C\n")
        self.commit()
        self.git("config", "filter.x.process", self.script)
        self.git("config", "filter.x.clean", self.script)
        self.git("config", "include.path", included)
        for rel in ("NOW.md", "sub/work.txt"):
            self.dirty_stat(rel)
        self.assertEqual(self.check(), (True, ""))
        self.assertFalse(os.path.exists(self.ran))
        self.git("config", "--unset", "filter.x.process")
        self.git("status", "--porcelain")
        self.assertTrue(os.path.exists(self.ran))       # the trap works

    def test_filter_driver_of_the_watchers_own_config_still_works(self):
        Path(self.gitconfig).write_text('[filter "up"]\n\tclean = tr a-z A-Z\n')
        self.write(".gitattributes", "NOW.md filter=up\n")
        self.git("add", ".gitattributes")
        self.git("-c", "filter.up.clean=tr a-z A-Z", "add", "--renormalize", "NOW.md")      # git() has no global config
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "filtered")
        self.dirty_stat("NOW.md")
        self.assertEqual(self.check(), (True, ""))
        self.git("config", "filter.up.clean", self.script)      # now the repo names it: off, so NOW.md looks changed
        self.assertEqual(self.check(), (False, "unsaved changes, first in NOW.md"))
        self.assertFalse(os.path.exists(self.ran))

    def test_submodule_work_blocks_and_its_config_runs_nothing(self):
        sub = os.path.join(self.dir, "module")
        os.mkdir(sub)
        self.git("init", "-q", cwd=sub)
        Path(sub, "m.txt").write_text("one\n")
        Path(sub, ".gitattributes").write_text("m.txt filter=x\n")
        self.commit(cwd=sub)
        self.git("update-index", "--add", "--cacheinfo",
                 "160000,%s,module" % subprocess.check_output(["git", "-C", sub, "rev-parse", "HEAD"]).decode().strip())
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "module")
        self.git("config", "filter.x.clean", self.script, cwd=sub)
        self.git("config", "core.fsmonitor", self.script, cwd=sub)
        self.dirty_stat("m.txt", cwd=sub)
        with patch.dict(os.environ, GIT_TEST_ASSUME_DIFFERENT_OWNER="1"):
            self.assertEqual(self.check(), (True, ""))
            Path(sub, "new.txt").write_text("work\n")
            self.assertEqual(self.check(ignore=("new.txt",)), (False, "unsaved changes, first in module/new.txt"))
        self.assertFalse(os.path.exists(self.ran))

    def add_worktree(self, rel="trees/a b", cwd=None):
        path = os.path.join(self.dir, rel)
        self.git("worktree", "add", "-q", "--detach", path, cwd=cwd)
        return path

    def test_a_clean_linked_worktree_is_clean_and_its_config_runs_nothing(self):
        self.write(".gitattributes", "NOW.md filter=x\n")
        self.commit()
        tree = self.add_worktree()
        self.add_worktree("trees/a b/inner", cwd=tree)          # one inside the other
        self.git("config", "filter.x.clean", self.script)
        self.git("config", "core.fsmonitor", self.script)
        self.dirty_stat("NOW.md", cwd=tree)
        with patch.dict(os.environ, GIT_TEST_ASSUME_DIFFERENT_OWNER="1"):
            self.assertEqual(self.check(), (True, ""))
            self.assertEqual(self.check(tree), (True, ""))      # from a worktree that holds another
        self.assertFalse(os.path.exists(self.ran))
        self.write("sub/work.txt", "two\n")                     # the check goes on after a clean worktree
        self.write("zz.txt")
        self.assertEqual(self.check(), (False, "unsaved changes, first in sub/work.txt"))
        self.git("checkout", "-q", "sub/work.txt")
        self.assertEqual(self.check(), (False, "unsaved changes, first in zz.txt"))

    def test_work_in_a_linked_worktree_blocks(self):
        tree = self.add_worktree()
        self.write("trees/a b/new.txt")
        # Neither the untracked window nor the ignored names reach into the worktree.
        late = dict(untracked_s=3600, clock=lambda: time.time() + 7200)
        self.assertEqual(self.check(ignore=("new.txt",), **late),
                         (False, "unsaved changes, first in trees/a b/new.txt"))
        os.unlink(os.path.join(tree, "new.txt"))
        self.assertTrue(self.check())
        self.write("trees/a b/NOW.md", "two\n")
        self.assertEqual(self.check(ignore=("NOW.md",), **late),
                         (False, "unsaved changes, first in trees/a b/NOW.md"))
        self.git("add", "NOW.md", cwd=tree)
        self.assertEqual(self.check().reason, "unsaved changes, first in trees/a b/NOW.md")

    def test_an_ignored_worktree_is_not_looked_at(self):
        self.write(".gitignore", "trees/\n")
        self.commit()
        self.add_worktree()
        self.write("trees/a b/new.txt")
        self.assertEqual(self.check(), (True, ""))

    def test_other_nested_repos_still_block(self):
        blocked = (False, "unsaved changes, first in nested/")
        nested = os.path.join(self.dir, "nested")
        self.git("clone", "-q", self.dir, nested)
        self.assertEqual(self.check(), blocked)
        shutil.rmtree(nested)
        other = os.path.join(self.base, "other")
        self.git("clone", "-q", self.dir, other)
        self.add_worktree("nested", cwd=other)                  # a worktree of another repo
        self.assertEqual(self.check(), blocked)
        shutil.rmtree(nested)
        self.add_worktree("nested")
        self.assertTrue(self.check())
        shutil.rmtree(nested)
        self.git("clone", "-q", self.dir, nested)               # a clone where a listed worktree was
        self.assertEqual(self.check(), blocked)

    def test_a_forged_dot_git_file_still_blocks(self):
        tree = self.add_worktree()
        forged = os.path.join(self.dir, "forged")
        shutil.copytree(tree, forged)                           # its .git file names a real worktree of this repo
        self.assertEqual(self.check(), (False, "unsaved changes, first in forged/"))
        shutil.rmtree(forged)
        self.assertTrue(self.check())
        Path(tree, ".git").write_text("gitdir: %s\n" % os.path.join(self.dir, ".git"))  # listed, but not a worktree
        self.assertEqual(self.check(), (False, "unsaved changes, first in trees/a b/"))

    def test_an_unreadable_worktree_is_a_failed_check(self):
        self.add_worktree()
        self.assertTrue(self.check())
        admin, = Path(self.dir, ".git", "worktrees").iterdir()
        (admin / "index").write_bytes(b"not an index")
        self.assertRegex(self.check().reason, "^git failed: ")

    def test_a_worktree_does_not_lead_back(self):
        tree = self.add_worktree("tree")
        self.git("config", "extensions.worktreeConfig", "true")
        self.git("config", "--worktree", "core.worktree", self.dir, cwd=tree)
        # Git shows the main folder for this worktree, so nothing has looked at the files in it.
        for cwd in (self.dir, tree):
            self.assertEqual(self.check(cwd), (False, "unsaved changes, first in tree/"))
        # A folder already looked at is not looked at again, even when the list names it.
        self.git("config", "--worktree", "--unset", "core.worktree", cwd=tree)
        self.assertTrue(self.check())
        deadline = time.monotonic() + 30
        self.assertEqual(X._unsaved_path(self.dir, deadline, 0, time.time(), {tree}), "tree/")

    def test_ignored_file_changed(self):
        self.write("NOW.md", "two\n")
        self.assertEqual(self.check(), (False, "unsaved changes, first in NOW.md"))
        for cwd in (self.dir, os.path.join(self.dir, "sub")):   # relative to the top folder, not to cwd
            self.assertTrue(self.check(cwd, ignore=("NOW.md",)))
        self.git("add", "NOW.md")
        self.assertTrue(self.check(ignore=("NOW.md",)))
        self.write("NOW.md", "three\n")
        self.assertTrue(self.check(ignore=("NOW.md",)))
        self.write("sub/NOW.md")                                # another file with the same name
        self.assertEqual(self.check(ignore=("NOW.md",)).reason, "unsaved changes, first in sub/NOW.md")
        self.assertTrue(self.check(ignore=("NOW.md", "sub/NOW.md")))

    def test_ignored_file_and_a_real_change(self):
        self.write("NOW.md", "two\n")
        self.write("sub/work.txt", "two\n")
        self.assertEqual(self.check(ignore=("NOW.md",)), (False, "unsaved changes, first in sub/work.txt"))

    def test_deleted_or_renamed_ignored_file_blocks(self):
        os.unlink(os.path.join(self.dir, "NOW.md"))
        self.assertFalse(self.check(ignore=("NOW.md",)))
        self.git("checkout", "-q", "NOW.md")
        self.assertTrue(self.check(ignore=("NOW.md",)))
        self.git("mv", "NOW.md", "LATER.md")
        self.assertEqual(self.check(ignore=("NOW.md",)).reason, "unsaved changes, first in LATER.md")
        self.assertFalse(self.check(ignore=("NOW.md", "LATER.md")))
        self.git("rm", "-q", "--cached", "LATER.md")
        os.unlink(os.path.join(self.dir, "LATER.md"))
        self.write("NOW.md", "back\n")                          # deleted in the index, untracked on disk
        self.assertFalse(self.check(ignore=("NOW.md",)))

    def test_reason_is_logged_once_until_it_changes(self):
        clear, tokens = Recorder(), {"agent-a": 120000}
        w = X.ContextWatcher(TC.FakeLoader([row("agent-a", cwd=self.dir)]), FakeSource(tokens),
                             FakeFloors({"agent-a": X.Floors(100000, 160000)}), bus=FakeBus(), clear=clear,
                             observe=lambda n: Classification(IDLE, "", "test"), idle_s=0, ignore_files=["NOW.md"])

        def sweeps(*times):
            with self.assertLogs(self.LOGGER, "INFO") as cm:
                X.log.info("sentinel")
                for t in times:
                    w.sweep(now=t)
            return [r.getMessage() for r in cm.records[1:]]

        line = "fleetctl context: agent-a is idle above its floor but not force-cleared: unsaved changes, first in %s"
        self.write("NOW.md", "two\n")
        self.write("sub/work.txt", "two\n")
        self.assertEqual(sweeps(0, 60, 120), [line % "sub/work.txt"])
        self.write("a.txt")
        self.git("add", "a.txt")
        self.assertEqual(sweeps(180, 240), [line % "a.txt"])
        tokens["agent-a"] = 50000                               # below the floor: the next climb logs again
        self.assertEqual(sweeps(300), [])
        tokens["agent-a"] = 120000
        self.assertEqual(sweeps(360, 420), [line % "a.txt"])
        self.assertEqual(clear.calls, [])
        self.commit()
        self.write("NOW.md", "three\n")
        self.assertEqual(len(sweeps(480)), 1)                   # the force-clear's own line
        self.assertEqual(clear.calls, ["agent-a"])


class TreeCmdTests(unittest.TestCase):
    """A row's tree_cmd, run for real as a child of this process."""
    LOGGER = "eph-broker.fleetctl.context"
    CLEAN = "print('{\"clean\": true, \"reason\": \"\"}')"

    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        p = patch.object(X, "TREE_CMD_WAIT_S", 20.0)        # a loaded CI host is not a slow command
        p.start()
        self.addCleanup(p.stop)

    def command(self, code):
        return shlex.join([sys.executable, "-c", code])

    def watch(self, *commands, **kw):
        """A watcher over idle agents agent-0, agent-1, ... with these tree_cmds. Its own git check must not run."""
        rows = [row("agent-%d" % i, tree_cmd=c, cwd="/nonexistent/private") for i, c in enumerate(commands)]
        w, _, clear = watcher({r["name"]: 120000 for r in rows}, rows=rows, idle_s=0,
                              floors={"*": X.Floors(100000, 160000)}, **kw)
        w.tree_clean = lambda r: self.fail("the watcher's own git check ran")
        return w, clear

    def sweeps(self, w, *times):
        with self.assertLogs(self.LOGGER, "INFO") as cm:
            X.log.info("sentinel")
            for t in times:
                w.sweep(now=t)
        return [r.getMessage() for r in cm.records[1:]]

    def reason(self, code):
        """Why agent-0 was not cleared, from the log. Two sweeps: a reason is logged once."""
        w, clear = self.watch(self.command(code))
        lines = self.sweeps(w, 0, 60)
        self.assertEqual((len(lines), clear.calls), (1, []), lines)
        head, _, why = lines[0].partition("not force-cleared: ")
        self.assertEqual(head, "fleetctl context: agent-0 is idle above its floor but ")
        return why

    def wait(self, true):
        deadline = time.monotonic() + 20
        while not true():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)

    def test_clean_answer_clears_and_the_command_gets_root_no_stdin_and_the_settings(self):
        seen = os.path.join(self.dir, "seen")
        code = ("import json, os, sys\nwith open(%r, 'w') as f:\n"
                "    json.dump([os.getcwd(), sys.stdin.read(), sys.argv[1:]], f)\n" % seen) + self.CLEAN
        w, clear = self.watch(self.command(code), untracked_s=3600, ignore_files=["NOW.md", "my notes.md"])
        w.sweep(now=0)
        self.assertEqual(clear.calls, ["agent-0"])
        self.assertEqual(json.loads(Path(seen).read_text()),
                         ["/", "", ["--timeout-s=10.0", "--untracked-s=3600.0", "--ignore=NOW.md",
                                    "--ignore=my notes.md"]])

    def test_a_row_without_it_uses_the_watchers_own_check(self):
        w, _, clear = watcher({"agent-a": 120000}, idle_s=0)
        with patch.object(X, "_CommandCheck", side_effect=AssertionError("ran a command")):
            w.sweep(now=0)
        self.assertEqual(clear.calls, ["agent-a"])

    def test_each_bad_answer_holds_the_clear_and_is_named(self):
        for code, want in (
                (self.CLEAN + "; raise SystemExit(3)", "the tree check failed with exit status 3"),
                ("pass", "the tree check printed nothing"),
                ("print()", "the tree check printed nothing"),
                ("print('hello'); " + self.CLEAN, "the tree check printed more than one line"),
                (self.CLEAN + "; print()", "the tree check printed more than one line"),
                ("print('{\"clean\": true')", "the tree check's output is not JSON"),
                ("print('[' * 8000)", "the tree check's output is not JSON"),
                (self.CLEAN + "; print(' ' * 9000)", "the tree check printed more than 8192 bytes")):
            with self.subTest(code=code):
                self.assertEqual(self.reason(code), want)
        for answer in ('[true, ""]', '{}', '{"clean": 1, "reason": ""}', '{"clean": "true", "reason": ""}',
                       '{"clean": true}', '{"clean": true, "reason": null}'):
            with self.subTest(answer=answer):
                self.assertRegex(self.reason("print(%r)" % answer), "^the tree check's answer has no true or false")

    def test_a_command_that_cannot_start_is_named(self):
        w, clear = self.watch("/nonexistent/wrapper")
        self.assertRegex(self.sweeps(w, 0, 60)[0], "the tree check could not be run: .*No such file")
        self.assertEqual(clear.calls, [])

    def test_the_commands_reason_is_logged_printable_and_bounded(self):
        answer = json.dumps({"clean": False, "reason": "unsaved\x1b[2J\nfake line " + "x" * 900})
        why = self.reason("print(%r)" % answer)
        self.assertTrue(why.startswith("unsaved?[2J?fake line xxx"), why)
        self.assertEqual(len(why), 300)
        self.assertEqual(self.reason("print(%r)" % '{"clean": false, "reason": ""}'), "the tree check gave no reason")

    def test_a_child_that_cannot_be_killed_holds_up_nobody_and_gets_no_twin(self):
        started, real = [], subprocess.Popen

        def popen(argv, **kw):
            proc = real(argv, **kw)
            started.append(proc)
            p = patch.object(proc, "kill", side_effect=PermissionError(1, "Operation not permitted"))
            p.start()
            self.addCleanup(p.stop)
            return proc

        w, clear = self.watch(self.command("import time; time.sleep(120)"), self.command(self.CLEAN))
        rows = w.loader.rows
        w.loader.rows = rows[:1]
        try:
            with patch.object(X.subprocess, "Popen", popen):
                with patch.object(X, "TREE_CMD_WAIT_S", 0.05), patch.object(X, "TREE_CMD_TIMEOUT_S", 0.5):
                    at = time.monotonic()
                    self.assertEqual(w.sweep(now=0)["agents"]["agent-0"]["state"], "above_floor")
                    self.assertLess(time.monotonic() - at, 20)
                    hung = w._tree_checks["agent-0"]
                    self.wait(hung.answered.is_set)
                w.loader.rows = []
                w.sweep(now=30)                             # gone from the registry, then back: still no twin
                w.loader.rows = rows
                lines = self.sweeps(w, 60, 120, 180)
            self.assertTrue(hung.stuck)
            self.assertEqual(sum(line.endswith("agent-0 is idle above its floor but not force-cleared: "
                                               "the tree check timed out after 0.5s") for line in lines), 1, lines)
            self.assertEqual(clear.calls, ["agent-1"])
            self.assertEqual(len(started), 2)
        finally:
            for proc in started:
                if proc.returncode is None:
                    os.kill(proc.pid, signal.SIGKILL)
        self.wait(lambda: not hung.stuck)
        rows[0]["tree_cmd"] = self.command(self.CLEAN)
        w.sweep(now=240)                                    # the child is gone: asked again
        self.assertEqual(clear.calls, ["agent-1", "agent-0"])

    def test_a_time_out_is_logged_once_and_the_command_runs_again(self):
        w, clear = self.watch(self.command("import time; time.sleep(120)"))
        with patch.object(X, "TREE_CMD_WAIT_S", 0.05), patch.object(X, "TREE_CMD_TIMEOUT_S", 0.5):
            lines = self.sweeps(w, 0)
            check = w._tree_checks["agent-0"]
            self.wait(lambda: check.answered.is_set() and not check.stuck)      # this one could be killed
            lines += self.sweeps(w, 60, 120)
            self.assertIsNot(w._tree_checks["agent-0"], check)
            self.wait(w._tree_checks["agent-0"].answered.is_set)
        self.assertEqual(len(lines), 1, lines)
        self.assertRegex(lines[0], "not force-cleared: the tree check timed out after 0.5s$")
        self.assertEqual(clear.calls, [])

    def test_a_late_clean_answer_is_asked_again_before_the_clear(self):
        go = os.path.join(self.dir, "go")
        ran = os.path.join(self.dir, "ran")
        code = ("import os, time\nopen(%r, 'a').write('x')\nwhile not os.path.exists(%r): time.sleep(0.01)\n"
                % (ran, go)) + self.CLEAN
        w, clear = self.watch(self.command(code))
        with patch.object(X, "TREE_CMD_WAIT_S", 0.05):
            self.assertEqual(self.sweeps(w, 0, 60), [])     # still running: nothing to say, and no second one
            time.sleep(0.1)
            Path(go).write_text("")
            self.wait(w._tree_checks["agent-0"].answered.is_set)
            self.assertEqual((w._tree_checks["agent-0"].answer.clean, clear.calls), (True, []))
            w.sweep(now=120)                                # known to be slow: waits for the fresh answer
        self.assertEqual((clear.calls, Path(ran).read_text()), (["agent-0"], "xx"))

    @unittest.skipUnless(shutil.which("git"), "git not installed")
    def test_tree_check_command_end_to_end(self):
        repo = os.path.join(self.dir, "repo")
        os.mkdir(repo)
        env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        subprocess.run(["git", "init", "-q", repo], check=True, env=env)
        # A wrapper as in docs/fleetctl.md, with the folder fixed in it. The broker's config must not matter:
        # the agent's account often may not read it.
        wrapper = os.path.join(self.dir, "wrapper")
        Path(wrapper).write_text("#!/bin/sh\ncd %s && exec %s -m fleetctl.tree_check %s \"$@\"\n"
                                 % tuple(map(shlex.quote, (str(ROOT), sys.executable, repo))))
        os.chmod(wrapper, 0o755)
        bad = os.path.join(self.dir, "broker.json")
        Path(bad).write_text("{unusable")

        def run(**kw):
            with patch.dict(os.environ, dict(env, BROKER_CONFIG=bad, BROKER_SITE_ENV="/nonexistent/site.conf")):
                w, clear = self.watch(shlex.quote(wrapper), **kw)
                return [x.partition("not force-cleared: ")[2] for x in self.sweeps(w, 0)], clear.calls

        self.assertEqual(run(), ([""], ["agent-0"]))        # the force-clear's own line
        Path(repo, "-now.md").write_text("status\n")
        self.assertEqual(run(), (["unsaved changes, first in -now.md"], []))
        self.assertEqual(run(ignore_files=["-now.md"])[1], ["agent-0"])
        self.assertEqual(run(untracked_s=3600)[1], [])
        time.sleep(0.05)
        self.assertEqual(run(untracked_s=0.01)[1], ["agent-0"])

    def test_tree_check_passes_every_setting_on_and_refuses_bad_arguments(self):
        def call(*argv):
            out = io.StringIO()
            with patch.dict(os.environ), contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()), \
                    patch.object(X, "git_tree_clean", return_value=X.TreeCheck(False, "é\n")) as check:
                tree_check.main(list(argv))
            return out.getvalue(), check

        out, check = call("/srv/a", "--timeout-s=4", "--untracked-s=60", "--ignore=a.md", "--ignore=b c.md")
        check.assert_called_once_with("/srv/a", timeout_s=4.0, untracked_s=60.0, ignore=["a.md", "b c.md"])
        self.assertEqual((out.count("\n"), json.loads(out)), (1, {"clean": False, "reason": "é\n"}))
        for argv in ([], ["/srv/a", "/srv/b"], ["/srv/a", "--timeout-s=nan"], ["/srv/a", "--untracked-s=-1"]):
            with self.assertRaises(SystemExit) as cm:
                call(*argv)
            self.assertEqual(cm.exception.code, 2)


class InflightTests(unittest.TestCase):
    """The check for something still running, with real files at a fixed time, and what the watcher makes of it."""
    NOW = 1800000000
    TIMER = "a ScheduleWakeup timer is not due yet"

    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.cwd = os.path.join(self.dir, "my_agent.v2")
        os.mkdir(self.cwd)
        self.sessions = os.path.join(self.dir, "claude", "projects",
                                     "".join(c if c.isalnum() else "-" for c in self.cwd))
        os.makedirs(self.sessions)
        self.row = row("agent-a", cwd=self.cwd, env={"CLAUDE_CONFIG_DIR": os.path.join(self.dir, "claude")})

    def write(self, path, text, age):
        Path(path).write_text(text)
        os.utime(path, (self.NOW - age, self.NOW - age))

    def mark(self, text, age=0):
        self.write(os.path.join(self.cwd, ".inflight"), text, age)

    def session(self, *entries, name="a", age=700):
        self.write(os.path.join(self.sessions, name + ".jsonl"),
                   "".join((e if isinstance(e, str) else json.dumps(e)) + "\n" for e in entries), age)

    def call(self, age, call="t1", **args):
        """The session entry of a ScheduleWakeup call made `age` seconds ago."""
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S.250Z", time.gmtime(self.NOW - age))
        return {"type": "assistant", "timestamp": stamp, "message": {"role": "assistant", "content": [
            {"type": "text", "text": "SECRET"},
            {"type": "tool_use", "id": call, "name": "ScheduleWakeup", "input": args}]}}

    def check(self, **kw):
        out = I.check(self.cwd, config_dir=os.path.join(self.dir, "claude"), now=self.NOW, **kw)
        self.assertNotIn("SECRET", json.dumps(out))
        return out["state"], out["reason"]

    def test_mark_file(self):
        self.session()
        for text, age, want in (
                ("", 0, "inflight"), ("", 12 * 3600 - 1, "inflight"), ("", 12 * 3600, "clear"),
                ("SECRET build", 60, "inflight"), ("3 builds", 60, "inflight"),
                ("%d a build" % (self.NOW + 1), 60, "inflight"), ("%d" % self.NOW, 60, "clear"),
                ("%d" % (self.NOW + 10 ** 6), 12 * 3600, "clear")):
            with self.subTest(text=text, age=age):
                self.mark(text, age)
                self.assertEqual(self.check()[0], want)
                self.assertEqual(self.check(harness="codex")[0], want)

    def test_mark_that_cannot_be_judged_is_unknown(self):
        self.session()
        os.mkfifo(os.path.join(self.cwd, ".inflight"))
        self.assertEqual(self.check(), ("unknown", "its .inflight file cannot be checked: not a regular file"))
        with patch.object(I.os, "open", side_effect=PermissionError(13, "Permission denied")):
            self.assertEqual(self.check(), ("unknown", "its .inflight file cannot be checked: Permission denied"))
        shutil.rmtree(self.cwd)
        self.assertEqual(self.check(harness="codex")[0], "unknown")

    def test_timers(self):
        failed = {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t2", "is_error": True, "content": "SECRET"}]}}
        for entries, want in (
                ([self.call(700, delaySeconds=1200)], "inflight"),
                ([self.call(700, delaySeconds=600)], "clear"),                                      # overdue
                ([self.call(3700, delaySeconds=10 ** 9)], "clear"),                                 # at most an hour
                ([self.call(800, delaySeconds=1200), self.call(700, "t2", stop=True)], "clear"),
                ([self.call(800, delaySeconds=1200), self.call(700, "t2", stop=True), failed], "inflight"),
                ([self.call(800, stop=True), self.call(700, "t2", delaySeconds=1200)], "inflight"),
                ([self.call(800, stop=True), self.call(700, "t2", delaySeconds=1200), failed], "clear"),
                ([self.call(700, delaySeconds="soon")], "inflight"),
                ([dict(self.call(700, delaySeconds=1200), timestamp=None)], "inflight"),
                (["ScheduleWakeup", "[" * 5000 + "ScheduleWakeup", '["ScheduleWakeup"]',
                  {"message": {"content": "ScheduleWakeup"}}], "clear")):
            with self.subTest(entries=entries):
                self.session(*entries)
                self.assertEqual(self.check(), (want, self.TIMER if want == "inflight" else ""))
                self.assertEqual(self.check(harness="hermes"), ("clear", ""))

    def test_reads_only_the_tail_of_the_newest_files(self):
        timer = self.call(700, delaySeconds=1200)
        with patch.object(I, "SESSION_TAIL", len(json.dumps(timer)) + 100):
            self.session("SECRET" * 100 + "ScheduleWakeup", timer)      # its first line is cut off
            self.assertEqual(self.check(), ("inflight", self.TIMER))
            self.session(timer, "x" * 200)
            self.assertEqual(self.check(), ("clear", ""))
        self.session(timer, age=800)
        for i in range(4):
            self.session(name="b%d" % i)
        self.assertEqual(self.check(), ("inflight", self.TIMER))
        self.session(name="b4")                                         # now the timer is in the sixth newest
        self.assertEqual(self.check(), ("clear", ""))

    def test_recent_write_and_unreadable_sessions(self):
        self.session(age=599)
        self.assertEqual(self.check(), ("inflight", "a session file was written in the last 600s"))
        self.assertEqual(self.check(idle_s=599), ("clear", ""))
        os.unlink(os.path.join(self.sessions, "a.jsonl"))
        self.assertEqual(self.check(), ("unknown", "it has no session files"))
        with patch.object(I.os, "scandir", side_effect=PermissionError(13, "Permission denied")):
            self.assertEqual(self.check(), ("unknown", "its session files cannot be read: Permission denied"))
        os.rmdir(self.sessions)
        self.assertEqual(self.check(), ("unknown", "its session files cannot be read: No such file or directory"))

    # ---- in the watcher ----
    def watch(self, page=None, **fields):
        self.row.update(fields)
        w, _, clear = watcher({"agent-a": 120000}, rows=[self.row], idle_s=0, inflight=True, page=page)
        return w, clear

    def holds(self, w, *ages):
        """The reasons logged over sweeps this many seconds after NOW."""
        with self.assertLogs("eph-broker.fleetctl.context", "WARNING") as cm:
            X.log.warning("sentinel")
            for age in ages:
                w.sweep(now=self.NOW + age)
        return [r.getMessage().partition("not force-cleared: ")[2] for r in cm.records[1:]]

    def test_off_by_default(self):
        self.mark("")
        w, _, clear = watcher({"agent-a": 120000}, rows=[self.row], idle_s=0)
        with patch.object(I, "check", side_effect=AssertionError("checked")):
            w.sweep(now=self.NOW)
        self.assertEqual(clear.calls, ["agent-a"])

    def test_only_clear_allows_the_force_clear_and_a_hold_is_logged_once(self):
        w, clear = self.watch()
        self.assertEqual(self.holds(w, 0, 60), ["it has no session files"])
        self.session(self.call(0, delaySeconds=600))
        self.assertEqual(self.holds(w, 120, 180, 599), [self.TIMER])
        self.assertEqual(clear.calls, [])
        self.assertEqual(self.holds(w, 601), [])
        self.assertEqual(clear.calls, ["agent-a"])

    def test_the_same_hold_for_four_hours_is_paged_once(self):
        pager = TC.Pager(deliver=False)
        w, _ = self.watch(page=pager.escalate)
        self.mark("")
        self.holds(w, 0, 4 * 3600 - 1)
        self.assertEqual(pager.pages, [])
        self.holds(w, 4 * 3600)                                         # not delivered: sent again
        pager.deliver = True
        self.holds(w, 4 * 3600 + 60, 5 * 3600)
        text = ("fleetctl context: agent-a is above its floor and has not been force-cleared for 4 h: "
                "its folder has a current .inflight file")
        self.assertEqual(pager.pages, [("context:agent-a", text)] * 2)
        self.holds(w, 13 * 3600, 17 * 3600 - 1)                         # the mark ran out: another reason, from zero
        self.assertEqual(len(pager.pages), 2)

    def test_an_agent_on_its_own_account_needs_the_command(self):
        self.session()
        w, clear = self.watch(tmux_cmd="sudo tmux", tmux_socket="/run/a")
        self.assertEqual(self.holds(w, 0), ["it runs under its own account and its row has no inflight_cmd"])
        self.row["harness"] = "codex"
        self.assertEqual((self.holds(w, 60), clear.calls), ([], ["agent-a"]))

    def test_command_answers(self):
        for code, want in (
                ("print('{\"state\": \"clear\", \"reason\": \"\"}')", None),
                ("print('{\"state\": \"inflight\", \"reason\": \"a\\\\nbuild\"}')", "a?build"),
                ("print('{\"state\": \"unknown\", \"reason\": \"\"}')", "the in-flight check gave no reason"),
                ("print('{\"state\": \"clear\"}')", "the in-flight check's answer has no known `state` with a "
                                                    "`reason` text"),
                ("print('{\"clean\": true, \"reason\": \"\"}')", "the in-flight check's answer has no known `state` "
                                                                 "with a `reason` text"),
                ("print('clear')", "the in-flight check's output is not JSON"),
                ("raise SystemExit(1)", "the in-flight check failed with exit status 1")):
            with self.subTest(code=code), patch.object(X, "TREE_CMD_WAIT_S", 20.0):
                w, clear = self.watch(inflight_cmd=shlex.join([sys.executable, "-c", code]))
                self.assertEqual(self.holds(w, 0, 60), [want] if want else [])
                self.assertEqual(clear.calls, [] if want else ["agent-a"])

    def test_a_hanging_command_holds_the_clear_and_is_named(self):
        w, clear = self.watch(inflight_cmd=shlex.join([sys.executable, "-c", "import time; time.sleep(120)"]))
        with patch.object(X, "TREE_CMD_WAIT_S", 0.05), patch.object(X, "TREE_CMD_TIMEOUT_S", 0.5):
            self.assertEqual(self.holds(w, 0), [])
            self.assertTrue(w._inflight_checks["agent-a"].answered.wait(20))
            self.assertEqual(self.holds(w, 60), ["the in-flight check timed out after 0.5s"])
        self.assertEqual(clear.calls, [])

    def test_command_end_to_end(self):
        # A wrapper as in docs/fleetctl.md. The broker's config must not matter: the account often may not read it.
        wrapper = os.path.join(self.dir, "wrapper")
        Path(wrapper).write_text("#!/bin/sh\ncd %s && exec %s -m fleetctl.inflight_check %s \"$@\"\n"
                                 % tuple(map(shlex.quote, (str(ROOT), sys.executable, self.cwd))))
        os.chmod(wrapper, 0o755)
        self.session()
        os.utime(os.path.join(self.sessions, "a.jsonl"))
        env = dict(self.row["env"], BROKER_CONFIG="/nonexistent/broker.json", BROKER_SITE_ENV="/nonexistent/site.conf")
        with patch.dict(os.environ, env), patch.object(X, "TREE_CMD_WAIT_S", 20.0):
            w, clear = self.watch(inflight_cmd=shlex.quote(wrapper))
            w.idle_s = 900.0
            self.assertEqual(self.holds(w, 0, 900), ["a session file was written in the last 900s"])
            self.row["harness"] = "codex"                               # passed on too: no session files for Codex
            self.assertEqual((self.holds(w, 960), clear.calls), ([], ["agent-a"]))


class UnreadableLogTests(unittest.TestCase):
    LOGGER = "eph-broker.fleetctl.context"

    def setUp(self):
        self.tokens = {"agent-a": None}
        self.alive = True
        self.w, self.bus, self.clear = watcher(self.tokens, alive=lambda r, now: self.alive)

    def logged(self, *times):
        """The watcher's log lines over sweeps at `times`."""
        with self.assertLogs(self.LOGGER, "INFO") as cm:
            X.log.info("sentinel")                      # assertLogs fails on no output (assertNoLogs is 3.10+)
            for t in times:
                self.w.sweep(now=t)
        return [r.getMessage() for r in cm.records[1:]]

    def test_logs_once_at_30_minutes_and_once_on_recovery(self):
        self.assertEqual(self.logged(*range(0, 1800, 60)), [])
        self.assertEqual(self.logged(*range(1800, 7200, 60)),
                         ["fleetctl context: agent-a has been unreadable for 30 min while its session is alive"])
        self.tokens["agent-a"] = 50000
        self.assertEqual(self.logged(7200, 7260), ["fleetctl context: agent-a is readable again after 120 min"])
        self.assertEqual((self.bus.dms, self.clear.calls), ([], []))
        self.tokens["agent-a"] = None                   # a new stretch gets its own 30 minutes
        self.assertEqual(self.logged(7320, 9060), [])
        self.assertEqual(len(self.logged(9120)), 1)

    def test_short_gap_logs_nothing(self):
        self.assertEqual(self.logged(0, 1740), [])
        self.tokens["agent-a"] = 50000
        self.assertEqual(self.logged(1800), [])

    def test_dead_session_logs_nothing_and_restarts_the_time(self):
        self.alive = False
        self.assertEqual(self.logged(*range(0, 7200, 60)), [])
        self.alive = True
        self.assertEqual(self.logged(7200, 8940), [])
        self.assertEqual(len(self.logged(9000)), 1)

    def test_unknown_liveness_keeps_the_time_but_is_not_logged(self):
        self.alive = None
        self.assertEqual(self.logged(0, 1800, 3600), [])
        self.alive = True
        self.assertEqual(self.logged(3660),
                         ["fleetctl context: agent-a has been unreadable for 61 min while its session is alive"])

    def test_failing_liveness_check_is_unknown(self):
        def boom(r, now):
            raise OSError("secret detail")
        self.w.alive = boom
        lines = self.logged(0, 1800)
        self.assertEqual(lines, ["fleetctl context: checking whether agent-a is alive failed (OSError)"] * 2)
        self.assertEqual(self.w.status()["agents"]["agent-a"]["state"], "unknown")

    def test_liveness_uses_the_supervisors_checks(self):
        class Runtime:
            def session_state(self, name):
                return name == "agent-a"
        self.assertIs(X.session_alive(Runtime(), row("agent-a"), 5), True)
        self.assertIs(X.session_alive(Runtime(), row("agent-b", harness="codex"), 5), False)
        with patch.object(X.codex, "alive", return_value=None) as alive:
            r = row("agent-a", harness="codex", run_as="helper")
            self.assertIsNone(X.session_alive(Runtime(), r, 5))
        alive.assert_called_once_with(r, 5)
        for fields in ({}, {"run_as": "helper"}):               # hermes: never the runtime, run_as or not
            r = row("agent-a", harness="hermes", **fields)
            with patch.object(X.hermes, "alive", return_value=False) as alive:
                self.assertIs(X.session_alive(None, r, 5), False)
            alive.assert_called_once_with(r)


class NotIdleLogTests(unittest.TestCase):
    """The log line for an agent that stays above its ceiling while its pane is not idle."""
    LINE = "fleetctl context: agent-a has been above its ceiling for %d min but not force-cleared: its pane reads %s"

    def setUp(self):
        self.tokens = {"agent-a": 170000}
        self.states = {"agent-a": BUSY}
        self.w, _, self.clear = watcher(self.tokens, pane_state=self.states)

    def logged(self, *minutes):
        """The watcher's warnings over sweeps at these minutes."""
        with self.assertLogs("eph-broker.fleetctl.context", "WARNING") as cm:
            X.log.warning("sentinel")                   # assertLogs fails on no output (assertNoLogs is 3.10+)
            for m in minutes:
                self.w.sweep(now=m * 60)
        return [r.getMessage() for r in cm.records[1:]]

    def test_busy_above_the_ceiling_is_logged_once_after_30_minutes(self):
        self.assertEqual(self.logged(*range(0, 30)), [])                # up to 29 minutes
        self.assertEqual(self.logged(*range(31, 90)), [self.LINE % (31, "busy")])
        self.assertEqual(self.clear.calls, [])

    def test_each_state_is_named_and_pane_text_is_not(self):
        for state in (DIALOG, UNSENT, UNKNOWN):
            with self.subTest(state=state):
                self.w, _, _ = watcher(self.tokens)
                self.w.observe = lambda n: Classification(state, "SECRET draft", "test")
                self.assertEqual(self.logged(0, 31, 32), [self.LINE % (31, state)])

    def test_below_the_ceiling_is_not_logged_and_restarts_the_time(self):
        self.tokens["agent-a"] = 120000
        self.assertEqual(self.logged(0, 60), [])
        self.tokens["agent-a"] = 170000
        self.assertEqual(self.logged(61, 90), [])
        self.assertEqual(self.logged(92), [self.LINE % (31, "busy")])

    def test_below_the_floor_starts_over(self):
        self.assertEqual(len(self.logged(0, 31)), 1)
        self.tokens["agent-a"] = 20000
        self.assertEqual(self.logged(32), [])
        self.tokens["agent-a"] = 170000
        self.assertEqual(self.logged(33, 62), [])
        self.assertEqual(self.logged(64), [self.LINE % (31, "busy")])

    def test_a_busy_spell_does_not_restart_an_in_flight_hold(self):
        pager = TC.Pager()
        self.w, _, _ = watcher(self.tokens, pane_state=self.states, idle_s=0, inflight=True, page=pager.escalate)
        self.states["agent-a"] = IDLE
        with patch.object(self.w, "_inflight", return_value=X.TreeCheck(False, "a build")):
            self.assertEqual(len(self.logged(0)), 1)
            self.states["agent-a"] = BUSY
            self.assertEqual(self.logged(120), [self.LINE % (120, "busy")])
            self.states["agent-a"] = IDLE
            self.assertEqual(self.logged(121, 240), [])                 # the same hold, not logged again
        self.assertEqual(len(pager.pages), 1)                           # four hours since the hold began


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
        self.assertIs(w.inflight, False)
        self.assertEqual(w.page, drv.page_sink.escalate)
        with self.env(FLEETCTL_CONTEXT="1", FLEETCTL_CONTEXT_INFLIGHT="on"):
            self.assertIs(X.from_env(clear_driver=drv, bus_factory=lambda names: FakeBus()).inflight, True)

    def test_retry_early_rules_renudge_and_dry_run_are_off_by_default(self):
        names = ("RETRY_S", "URGENT_TOKENS", "CHURN_S", "RENUDGE_TOKENS")
        for raw, want in ((None, 0), ("-1", 0), ("900", 900)):
            extra = {} if raw is None else {"FLEETCTL_CONTEXT_" + n: raw for n in names}
            with self.env(FLEETCTL_CONTEXT="1", **extra):
                w = X.from_env(runtime=StatusRuntime({}), bus_factory=lambda names: FakeBus())
            self.assertEqual((w.retry_s, w.urgent_tokens, w.churn_s, w.renudge_tokens), (want,) * 4)
            self.assertIs(w.dry_run, False)
        with self.env(FLEETCTL_CONTEXT="1", FLEETCTL_CONTEXT_DRY_RUN="1"):
            w = X.from_env(runtime=StatusRuntime({}), bus_factory=lambda names: FakeBus())
        self.assertIs(w.dry_run, True)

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

    def test_untracked_window_is_off_by_default_and_reaches_the_tree_check(self):
        for raw, want in ((None, 0.0), ("3600", 3600.0), ("-1", 0.0)):
            with self.env(FLEETCTL_CONTEXT="1", **({} if raw is None else {"FLEETCTL_CONTEXT_UNTRACKED_S": raw})):
                w = X.from_env(runtime=StatusRuntime({}), bus_factory=lambda names: FakeBus())
            self.assertIsNotNone(w.alive)
            with patch.object(X, "git_tree_clean") as check:
                w.tree_clean(row("agent-a", cwd="/srv/a"))
            check.assert_called_once_with("/srv/a", untracked_s=want, ignore=())

    def test_ignore_files_reach_the_tree_check_and_bad_names_are_left_out(self):
        with self.env(FLEETCTL_CONTEXT="1",
                      FLEETCTL_CONTEXT_IGNORE_FILES="NOW.md, ./notes/my status.md,,/etc/x,../y,a/../../z,."):
            with self.assertLogs("eph-broker.fleetctl.context", "ERROR") as cm:
                w = X.from_env(runtime=StatusRuntime({}), bus_factory=lambda names: FakeBus())
        self.assertEqual(w.ignore_files, ("NOW.md", "notes/my status.md"))
        self.assertEqual(sum("IGNORE_FILES" in line for line in cm.output), 4)
        with patch.object(X, "git_tree_clean") as check:
            w.tree_clean(row("agent-a", cwd="/srv/a"))
        check.assert_called_once_with("/srv/a", untracked_s=0.0, ignore=("NOW.md", "notes/my status.md"))


if __name__ == "__main__":
    unittest.main()

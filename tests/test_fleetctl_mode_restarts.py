#!/usr/bin/env python3
"""fleetctl restarts on a mode change (fleetctl/mode_restarts.py), through real sweeps of the supervisor.

No tmux, thread or real clock: the supervise suite's fake runtime, with a real mode file, models file and record file."""
import json
import logging
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import test_fleetctl_supervise as TS    # first: it points the broker at the tests' own config
from fleetctl import mode as fleet_mode
from fleetctl import mode_restarts as M
from fleetctl import models
from fleetctl import restarts as R
from fleetctl.panes import Classification

TABLE = {"high": {"model": "large"}, "normal": {"model": "large", "effort": "high"}, "lean": {"model": "small"},
         "min": {"model": "tiny"}, "zero": "stand-down"}


class Rig:
    """Agents that take part, up and idle, swept every 30 s. `again()` is a restart of fleetctl."""

    def __init__(self, *names, table=TABLE, dry_run=False, **row):
        self.temp = tempfile.TemporaryDirectory()
        self.names = names or ("agent-a",)
        self.rows = [TS._row(name, **dict({"respawn_on_mode": True}, **row)) for name in self.names]
        self.rt = TS.UpRuntime({name: "idle" for name in self.names})
        self.sink, self.now, self.naps = TS.FakeSink(), 1000, []
        self.models_path, self.mode_path = self.file("models.json"), self.file("mode.md")
        self.table(table)
        self.mode("normal")
        self.again(dry_run)

    def file(self, name):
        return os.path.join(self.temp.name, name)

    def table(self, table):
        Path(self.models_path).write_text(json.dumps({name: table for name in self.names}))

    def mode(self, mode):
        Path(self.mode_path).write_text("FLEET_MODE: %s\n" % mode)

    def again(self, dry_run=False):
        self.sup = TS._dialog_sup(self.rows, self.rt, self.sink, dialog_page_s=0)
        self.sup.restarts = R.RestartLog(self.file(R.FILE_NAME), interval_s=0, max_per_hour=99)
        self.sup.mode_restarts = M.ModeRestarts(
            self.sup, models.FileModelPolicy(self.models_path), fleet_mode.FileModeSource(self.mode_path),
            self.file(M.FILE_NAME), dry_run=dry_run, sleep=self.naps.append)

    def sweep(self, times=1):
        """The names ended by these sweeps."""
        before = len(self.rt.kills)
        for _ in range(times):
            self.now += 30
            self.sup.sweep(now=self.now)
        return self.rt.kills[before:]

    def screen(self, state, name="agent-a"):
        self.rt.panes[name] = state

    def saved(self, name="agent-a"):
        with open(self.file(M.FILE_NAME)) as f:
            return json.load(f)[name]

    def pages(self):
        return [text for _, text in self.sink.sent]


def _logged(run):
    lines, handler = [], logging.Handler()
    handler.emit = lambda record: lines.append(record.getMessage())
    level = M.log.level
    M.log.addHandler(handler)
    M.log.setLevel(logging.INFO)
    try:
        run()
    finally:
        M.log.removeHandler(handler)
        M.log.setLevel(level)
    return lines


def test_the_first_look_only_remembers():
    rig = Rig()
    rig.mode("lean")
    assert rig.sweep(5) == [] and rig.saved() == M._record("lean")


def test_same_model_only_remembers():
    rig = Rig()
    rig.sweep()
    rig.mode("high")                                            # another effort, but the same model
    assert rig.sweep(3) == [] and rig.saved() == M._record("high")


def test_another_model_restarts_an_idle_agent_once():
    rig = Rig("agent-a", "agent-b")
    rig.rows[1]["respawn_on_mode"] = False
    rig.sweep()
    rig.mode("lean")
    assert rig.sweep() == ["agent-a"] and rig.naps == [M.RECHECK_S]
    assert (rig.saved()["mode"], rig.saved()["tried"]) == ("normal", "lean"), "not remembered before it is up"
    assert rig.sweep(20) == [] and rig.saved() == M._record("lean")
    assert len(rig.rt.spawns) == 1 and rig.pages() == []
    rig.mode("normal")
    assert rig.sweep(5) == ["agent-a"] and rig.saved() == M._record("normal")
    with open(rig.file(M.FILE_NAME)) as f:
        assert list(json.load(f)) == ["agent-a"]


def test_it_waits_until_the_agent_is_idle_and_pages_once():
    for state in ("busy", "dialog", "unsent", "unknown"):
        rig = Rig()
        rig.sweep()
        rig.mode("lean")
        rig.screen(state)
        assert rig.sweep(60) == [] and rig.pages() == [], state
        assert rig.sweep(60) == []
        assert rig.pages() == ["RESTART: agent-a (mode change), waiting for 30 min: its state is " + state], rig.pages()
        rig.again()                                             # paged is paged, also after a restart of fleetctl
        rig.sweep(5)
        assert len(rig.pages()) == 1
        rig.screen("idle")
        assert rig.sweep(5) == ["agent-a"] and rig.saved() == M._record("lean")


def test_a_page_that_is_not_delivered_is_sent_again():
    rig = Rig()
    rig.sweep()
    rig.mode("lean")
    rig.screen("busy")
    rig.sink.result = False
    rig.sweep(62)
    assert len(rig.pages()) == 1 and rig.saved()["paged"] is False
    rig.sink.result = True
    rig.sweep(60)
    assert len(rig.pages()) == 2 and rig.saved()["paged"] is True


def test_one_idle_read_is_not_enough():
    rig = Rig()
    rig.sweep()
    rig.mode("lean")
    rig.sup.mode_restarts.sleep = lambda s: rig.screen("busy")
    assert rig.sweep() == []


def test_no_answer_and_an_unreadable_mode_do_nothing():
    rig = Rig()
    rig.sweep()
    for table in ({"normal": TABLE["normal"]}, {"lean": TABLE["lean"]}, dict(TABLE, lean="stand-down")):
        rig.table(table)
        rig.mode("lean")
        assert rig.sweep(70) == [] and rig.saved()["mode"] == "normal" and rig.pages() == [], table
    rig.table(TABLE)
    for text in ("", "FLEET_MODE: lean until Monday\n", "FLEET_MODE: lean\nFLEET_MODE: min\n"):
        Path(rig.mode_path).write_text(text)
        assert rig.sweep(3) == [] and rig.saved()["mode"] == "normal", text
    os.unlink(rig.mode_path)
    assert rig.sweep(3) == []
    rig.mode("lean")
    assert rig.sweep(3) == ["agent-a"]


def test_an_agent_first_seen_where_it_should_not_run_is_remembered_later():
    rig = Rig()
    rig.mode("zero")
    assert rig.sweep(3) == [] and not os.path.exists(rig.file(M.FILE_NAME))
    rig.mode("lean")
    assert rig.sweep(3) == [] and rig.saved() == M._record("lean")


def test_two_quick_changes():
    rig = Rig()
    rig.sweep()
    rig.screen("busy")
    for mode in ("lean", "min"):                                # it never ran in lean: one restart, for min
        rig.mode(mode)
        rig.sweep(3)
    rig.screen("idle")
    assert rig.sweep(5) == ["agent-a"] and rig.saved() == M._record("min")
    rig.screen("busy")
    for mode in ("lean", "min"):                                # there and back: none
        rig.mode(mode)
        rig.sweep(3)
    rig.screen("idle")
    assert rig.sweep(5) == [] and rig.saved() == M._record("min")
    rig.mode("lean")                                            # back right after the restart: it runs lean's model
    assert rig.sweep() == ["agent-a"]
    rig.mode("min")
    assert rig.sweep(5) == ["agent-a"] and rig.saved() == M._record("min")


def test_a_restart_of_fleetctl_in_between():
    rig = Rig()
    rig.sweep()
    rig.again()
    rig.mode("lean")                                            # it remembers the mode from before
    assert rig.sweep() == ["agent-a"]
    rig.again()                                                 # and that this change had its restart
    assert rig.sweep(5) == [] and rig.saved() == M._record("lean")


def test_an_agent_started_again_for_another_reason_is_not_restarted():
    rig = Rig()
    rig.sweep()
    rig.mode("lean")
    rig.screen("busy")
    rig.sweep(2)
    rig.rt.alive.clear()                                        # it crashed, and the sweep starts it again
    rig.screen("idle")
    assert rig.sweep(5) == [] and len(rig.rt.spawns) == 1 and rig.saved() == M._record("lean")
    rig.mode("normal")
    rig.screen("busy")
    rig.sweep()
    rig.sup.request_restart("agent-a", "asked")                 # served after the look, so seen one sweep later
    rig.sweep()
    rig.screen("idle")
    assert rig.sweep(5) == [] and rig.saved() == M._record("normal")


def test_a_refused_restart_is_tried_again():
    rig = Rig()
    rig.sweep()
    rig.mode("lean")
    rig.rt.sessions = 1
    rig.screen("idle")
    with patch.object(rig.sup, "request_restart", wraps=rig.sup.request_restart) as ask:
        assert rig.sweep(9) == [] and ask.call_count == 1
        assert rig.saved()["tried"] is None and rig.saved()["mode"] == "normal"
        assert rig.sweep(60) == [] and 5 <= ask.call_count <= 7
    assert rig.pages() == ["RESTART: agent-a (mode change), waiting for 30 min: the restart was refused: it may be the "
                           "only session on its server"], rig.pages()
    rig.rt.sessions = 5
    assert rig.sweep(15) == ["agent-a"] and rig.saved() == M._record("lean")


def test_a_failed_restart_is_not_repeated():
    rig = Rig()
    rig.sweep()
    rig.mode("lean")
    rig.rt.kill_works = False
    assert rig.sweep(100) == ["agent-a"] and rig.saved()["mode"] == "normal" and rig.saved()["failed"] is True
    assert rig.pages() == ["RESTART: agent-a (mode change), restart failed, the session could not be ended"]
    rig.again()
    assert rig.sweep(5) == []
    rig.mode("normal")                                          # it never left this mode
    assert rig.sweep(5) == [] and rig.saved() == M._record("normal")
    rig.rt.kill_works = True
    rig.mode("lean")                                            # a new change, a new try
    assert rig.sweep(5) == ["agent-a"] and rig.saved() == M._record("lean")


def test_an_agent_that_does_not_come_up_is_not_remembered():
    rig = Rig()
    rig.sweep()
    rig.mode("lean")
    rig.sweep()
    rig.rt.command = "bash"                                     # a session, but no agent in it
    assert rig.sweep(100) == [] and rig.saved()["mode"] == "normal"
    assert rig.pages() == ["RESTART: agent-a (mode change), not up again after 5 min"]
    rig.rt.command = "claude"
    assert rig.sweep(2) == [] and rig.saved() == M._record("lean")


def test_a_gateway_is_asked_through_its_own_driver():
    idle, busy = Classification("idle", "", ""), Classification("busy", None, "")
    for error in (None, TS.SessionError("exited 3")):
        rig = Rig("gateway")
        rig.rows[0] = TS._hermes_row("http://127.0.0.1:1/health", respawn_on_mode=True, restart_cmd="restart-gateway")
        with patch.object(TS.S.hermes, "alive", return_value=True), \
                patch.object(TS.S.hermes, "observe", return_value=busy) as observe, \
                patch.object(TS.S.Supervisor, "_launch", side_effect=error) as launch:
            rig.sweep()
            rig.mode("lean")
            rig.sweep(3)
            assert launch.call_count == 0
            observe.return_value = idle
            rig.sweep(20)
            assert launch.call_count == 1 and rig.rt.kills == []
        # A command that failed is no start, whatever its time says.
        rec = rig.saved("gateway")
        assert (rec["mode"], rec["failed"]) == (("normal", True) if error else ("lean", False))


def test_one_agent_per_sweep_and_never_next_to_another_request():
    rig = Rig("agent-a", "agent-b", "agent-c")
    rig.sweep()
    rig.mode("lean")
    rig.sup.request_restart("nobody", "asked")
    assert rig.sweep() == []
    assert [rig.sweep() for _ in range(4)] == [["agent-a"], ["agent-b"], ["agent-c"], []]


def test_a_slow_table_holds_up_nobody_for_good():
    rig = Rig("agent-a", "agent-b", "agent-c")
    rig.sweep()
    rig.mode("lean")
    looked, state = [], rig.sup.mode_restarts._state
    rig.sup.mode_restarts._state = lambda row: looked.append(row["name"]) or "busy"
    with patch.object(M, "BUDGET_S", -1):
        rig.sweep(3)
        assert looked == []
    rig.sup.mode_restarts._state = state
    with patch.object(M.models.FileModelPolicy, "model_for", side_effect=RuntimeError("bug")):
        assert rig.sweep(2) == []
    assert rig.sweep(4) == ["agent-a", "agent-b", "agent-c"]
    rig.mode("normal")
    order = rig.sup.mode_restarts
    clock = iter(range(0, 10000, 6))                            # each look takes 6 s, so two fit in a sweep
    order._state = lambda row: looked.append(row["name"]) or "busy"
    with patch.object(M.time, "monotonic", lambda: next(clock)):
        for _ in range(3):
            order.sweep(rig.rows, rig.sup.status()["sessions"], lambda: rig.now)
    assert set(looked) == {"agent-a", "agent-b", "agent-c"}, looked


def test_a_record_file_that_cannot_be_used():
    for text in ("{", "[]", '{"agent-a": {}}', '{"agent-a": "normal"}'):
        rig = Rig()
        Path(rig.file(M.FILE_NAME)).write_text(text)
        rig.mode("lean")
        lines = _logged(lambda: rig.sweep(3))
        assert rig.rt.kills == [] and len(lines) == 1 and "cannot read" in lines[0], lines
        assert Path(rig.file(M.FILE_NAME)).read_text() == text
    rig = Rig()
    rig.sweep()
    rig.mode("lean")
    with patch.object(M, "write_json", side_effect=OSError("disk full")):
        assert rig.sweep(3) == [], "a restart that can't be recorded is not asked for"
    assert rig.sweep(12) == ["agent-a"]


def test_rows_that_leave_and_stood_down_rows():
    rig = Rig()
    rig.sweep()
    rig.rows[0]["stood_down"] = True
    rig.mode("lean")
    assert rig.sweep(3) == [] and rig.saved()["mode"] == "normal"
    rows, rig.sup.loader.rows = rig.rows, []
    rig.sup.loader.error = "gone"                               # an unreadable registry forgets nobody
    rig.sweep()
    rig.sup.loader.error, rig.sup.loader.rows = "", [dict(rows[0], stood_down=False, respawn_on_mode=False)]
    assert rig.saved()["mode"] == "normal"
    rig.sweep()
    rig.sup.loader.rows = [dict(rows[0], stood_down=False)]
    assert rig.sweep(3) == [] and rig.saved() == M._record("lean"), "turned off and on again: seen as new"


def test_the_dry_run_only_logs():
    rig = Rig()
    rig.sweep()
    before = Path(rig.file(M.FILE_NAME)).read_bytes()
    rig.again(dry_run=True)
    rig.mode("lean")
    rig.screen("busy")
    lines = _logged(lambda: rig.sweep(100))
    assert len(lines) == 2 and "waiting until it is idle" in lines[0] and "would page" in lines[1], lines
    rig.screen("idle")
    lines = _logged(lambda: rig.sweep(20))
    assert len(lines) == 1 and "(dry run): agent-a: would be restarted now for mode lean" in lines[0], lines
    assert rig.rt.kills == rig.pages() == [] and Path(rig.file(M.FILE_NAME)).read_bytes() == before


def test_one_log_line_per_decision():
    rig = Rig()

    def play():
        rig.sweep(5)
        rig.mode("high"); rig.sweep(5)
        rig.screen("busy"); rig.mode("lean"); rig.sweep(5)
        rig.screen("dialog"); rig.sweep(5)
        rig.screen("idle"); rig.sweep(5)
    lines = _logged(play)
    want = ("first seen", "same model", "waiting until", "restarting it", "up in mode lean")
    assert len(lines) == len(want) and all(w in line for w, line in zip(want, lines)), lines
    assert TS.PRIVATE not in "".join(lines)


def test_settings_reload_and_off_by_default():
    rig = Rig()
    needs = {"FLEETCTL_MODE_PATH": rig.mode_path, "FLEETCTL_MODELS_PATH": rig.models_path}
    base = {k: v for k, v in os.environ.items() if not k.startswith("FLEETCTL_")}

    def connect(old=None, **env):
        sup = TS._dialog_sup(rig.rows, rig.rt, rig.sink)
        with patch.dict(os.environ, dict(base, **env), clear=True):
            M.connect(sup, rig.temp.name, old)
        return sup

    off = connect(**needs)
    assert off.mode_restarts is None
    rig.sup = off
    rig.sweep()
    rig.mode("lean")
    assert rig.sweep(5) == [] and not os.path.exists(rig.file(M.FILE_NAME))
    first = connect(old=off, FLEETCTL_RESPAWN_ON_MODE="1", **needs)
    assert first.mode_restarts.dry_run is False and first.mode_restarts.path == rig.file(M.FILE_NAME)
    second = connect(old=first, FLEETCTL_RESPAWN_ON_MODE="on", FLEETCTL_RESPAWN_ON_MODE_DRY_RUN="1", **needs)
    assert second.mode_restarts.dry_run is True and second.mode_restarts._seen is first.mode_restarts._seen
    with patch.object(M.log, "error") as error:
        for key in needs:
            assert connect(FLEETCTL_RESPAWN_ON_MODE="1", **{key: needs[key]}).mode_restarts is None
        assert error.call_count == 2


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)

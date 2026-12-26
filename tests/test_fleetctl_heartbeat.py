#!/usr/bin/env python3
"""fleetctl self-tests: the heartbeat plan (fleetctl/heartbeat.py). Stdlib assert only, no real clock: every plan
takes `now`. All cases use the file store in a temp folder, as a deployment would."""
import contextlib
import errno
import json
import logging
import os
import stat
import sys
import tempfile
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from fleetctl import heartbeat as H

T0 = 1700000000
MIN = 60
SETTINGS = H.Settings(intervals={"high": 1000, "normal": 20000, "lean": 40000})


class Fleet:
    """One agent, `coder`, on a file store in `folder`. Every plan uses a new store, like a restarted broker, unless
    `store` is set."""

    def __init__(self, folder, mode="normal", **row):
        self.folder, self.mode, self.store = folder, mode, None
        self.row = dict({"name": "coder"}, **row)

    def plan(self, at):
        store = self.store or H.FileHeartbeatStore(self.folder)
        return [(a.kind, a.reminder) for a in H.plan([self.row], {"*": self.mode}, store, T0 + at, SETTINGS)]

    def answer(self, state, at, episode="hb-coder-%d" % T0):
        return H.answer(H.FileHeartbeatStore(self.folder), "coder", episode, state, T0 + at)

    def saved(self):
        with open(os.path.join(self.folder, "coder.json")) as f:
            return json.load(f)

    def write(self, text):
        with open(os.path.join(self.folder, "coder.json"), "w") as f:
            f.write(text)


@contextlib.contextmanager
def fleet(mode="normal", **row):
    with tempfile.TemporaryDirectory() as d:
        yield Fleet(d, mode, **row)


@contextlib.contextmanager
def logged():
    lines = []
    handler = logging.Handler()
    handler.emit = lambda record: lines.append(record.getMessage())
    H.log.addHandler(handler)
    propagate, H.log.propagate = H.log.propagate, False
    try:
        yield lines
    finally:
        H.log.removeHandler(handler)
        H.log.propagate = propagate


FIRE = [("fire", 0)]


def _interval_is(f, seconds):
    """The agent fires at 0, and after a complete answer again at `seconds`, not before."""
    assert f.plan(0) == FIRE
    assert f.answer(H.COMPLETE, 1)
    assert f.plan(seconds - 1) == []
    assert f.plan(seconds) == FIRE


def test_each_mode_has_its_interval():
    for mode, seconds in SETTINGS.intervals.items():
        with fleet(mode) as f:
            _interval_is(f, seconds)


def test_min_and_zero_mean_no_heartbeat():
    for mode in ("min", "zero"):
        with fleet(mode, heartbeat_interval_high=5) as f:
            assert f.plan(0) == [] and os.listdir(f.folder) == []


def test_a_quiet_mode_settles_an_open_episode():
    with fleet() as f:
        assert f.plan(0) == FIRE
        f.mode = "min"
        assert f.plan(31 * MIN) == [] and f.saved()["episode"]["state"] == H.SETTLED
        f.mode = "normal"
        assert f.plan(62 * MIN) == [], "nobody is chased for it afterwards"
        assert f.plan(20000) == FIRE


def test_an_unknown_mode_is_logged_and_left_alone():
    for mode in (None, "turbo", ["high"]):
        with fleet(mode) as f, logged() as lines:
            f.store = H.FileHeartbeatStore(f.folder)
            assert f.plan(0) == f.plan(1) == [] and len(lines) == 1, lines


def test_modes_can_differ_per_agent():
    with tempfile.TemporaryDirectory() as d:
        rows = [{"name": "a"}, {"name": "b/../c"}, {"name": "d"}]
        got = H.plan(rows, {"*": "lean", "a": "zero"}, H.FileHeartbeatStore(d), T0 + 0.5, SETTINGS)
        assert got == [("fire", "b/../c", "hb-b/../c-%d" % T0, 0), ("fire", "d", "hb-d-%d" % T0, 0)], got
        assert sorted(os.listdir(d)) == ["b%2F..%2Fc.json", "d.json"], "no name leaves the folder, no temp file stays"
        for name in os.listdir(d):
            assert stat.S_IMODE(os.stat(os.path.join(d, name)).st_mode) == 0o600


def test_row_override_only_for_its_mode():
    with fleet("lean", heartbeat_interval_lean=300, heartbeat_interval_high=7) as f:
        _interval_is(f, 300)
    with fleet("normal", heartbeat_interval_lean=300) as f:
        _interval_is(f, 20000)


def test_off():
    with fleet(heartbeat_interval_normal="off") as f:
        assert f.plan(0) == []
        f.mode = "high"
        assert f.plan(1) == FIRE, "off counts for its own mode only"
        f.mode = "normal"
        assert f.plan(31 * MIN) == [] and f.saved()["episode"]["state"] == H.SETTLED


def test_bad_value_one_report_then_the_default():
    for bad in (0, -5, 1.5, True, None, "300", "OFF", [], {}):
        with fleet(heartbeat_interval_normal=bad) as f, logged() as lines:
            _interval_is(f, 20000)
            assert len(lines) == 1 and "heartbeat_interval_normal" in lines[0] and "coder" in lines[0], (bad, lines)
    with fleet(heartbeat_interval_normal=0) as f, logged() as lines:
        f.plan(0)
        f.row["heartbeat_interval_normal"] = -1
        f.plan(1)
        assert len(lines) == 2, "another bad value is another report"
        f.row["heartbeat_interval_normal"] = 50
        f.plan(2)
        f.row["heartbeat_interval_normal"] = -1
        f.plan(3)
        assert len(lines) == 3, "and so is the same one after it was fixed"


def test_reminders_up_to_one_escalation():
    # The high interval (1000 s) is over long before the chase is: no new fire hides the silent agent.
    with fleet("high") as f:
        seen = [(m, a) for m in range(0, 121) for a in f.plan(m * MIN)]
        assert seen == [(0, ("fire", 0)), (30, ("remind", 1)), (60, ("remind", 2)), (90, ("remind", 3)),
                        (120, ("escalate", 3))], seen
        assert f.saved()["episode"]["state"] == H.SETTLED
        assert f.plan(121 * MIN) == FIRE
    with fleet() as f:
        f.plan(0)
        assert f.plan(5 * 60 * MIN) == [("remind", 1)], "after a long gap one reminder, not all of them"
        assert f.plan(5 * 60 * MIN + 1) == []


def test_complete_stops_the_reminders():
    with fleet() as f:
        f.plan(0)
        f.plan(30 * MIN)
        assert not f.answer(H.COMPLETE, 31 * MIN, episode="hb-coder-1"), "another episode's answer"
        assert f.answer(H.COMPLETE, 31 * MIN) and not f.answer(H.DEFERRED, 32 * MIN)
        assert f.plan(90 * MIN) == [] and f.saved()["episode"]["state"] == H.COMPLETE


def test_deferral_gets_one_reminder_then_rests():
    with fleet() as f:
        f.plan(0)
        assert f.answer(H.DEFERRED, 10 * MIN)
        assert f.plan(39 * MIN) == []
        assert f.plan(40 * MIN) == [("remind", 1)]
        assert not f.answer(H.DEFERRED, 41 * MIN), "a second deferral does not buy a second reminder"
        assert [a for m in range(41, 333) for a in f.plan(m * MIN)] == []
        assert f.plan(20000) == FIRE


def test_stood_down_row():
    with fleet(stood_down=True) as f:
        assert f.plan(0) == [] and os.listdir(f.folder) == []
        f.row["stood_down"] = False
        assert f.plan(1) == FIRE
        f.row["stood_down"] = True
        assert f.plan(31 * MIN) == [] and f.saved()["episode"]["state"] == H.SETTLED


def test_standing_down_or_off_ends_the_silence():
    for off, on in (({"stood_down": True}, {"stood_down": False}),
                    ({"heartbeat_interval_high": "off"}, {"heartbeat_interval_high": 1000})):
        with fleet("high") as f:
            def escalations(start):
                return [m for m in range(start, start + 130) if ("escalate", 3) in f.plan(m * MIN)]

            assert escalations(0) == [120]
            H.escalation_sent(H.FileHeartbeatStore(f.folder), "coder")
            assert escalations(130) == [], "still the same silence"
            f.row.update(off)
            assert f.plan(260 * MIN) == []
            f.row.update(on)
            assert len(escalations(261)) == 1, "a new agent under this name"


def _no_actions(f, at):
    with logged() as lines:
        assert f.plan(at) == f.plan(at + 1) == []
    assert len(lines) == 1, lines                        # logged once, not on every sweep


def test_unwritable_folder_means_no_actions():
    with tempfile.TemporaryDirectory() as d:
        dangling = os.path.join(d, "link")
        os.symlink(os.path.join(d, "gone", "away"), dangling)
        f = Fleet(dangling, heartbeat_interval_normal=0)    # its bad value waits for a state that can be saved
        f.store = H.FileHeartbeatStore(dangling)
        _no_actions(f, 0)
    if os.geteuid() != 0:                                # root writes anywhere
        with fleet() as f:
            f.store = H.FileHeartbeatStore(f.folder)
            os.chmod(f.folder, 0o500)
            _no_actions(f, 0)
            os.chmod(f.folder, 0o700)
            assert f.plan(2) == FIRE


def test_full_disk_drops_every_kind_of_action():
    full = patch.object(H.os, "fsync", side_effect=OSError(errno.ENOSPC, "No space left on device"))
    with fleet() as f:
        f.store = H.FileHeartbeatStore(f.folder)
        for at, action in ((0, ("fire", 0)), (30, ("remind", 1)), (60, ("remind", 2)), (90, ("remind", 3)),
                           (120, ("escalate", 3))):
            with full:
                _no_actions(f, at * MIN)
            assert not [n for n in os.listdir(f.folder) if n.startswith(".")], "no temp file stays"
            assert f.plan(at * MIN) == [action]


def test_a_state_that_works_again_leaves_failing_without_an_action():
    with fleet() as f, logged():
        f.store = H.FileHeartbeatStore(f.folder)
        assert f.plan(0) == FIRE
        with patch.object(H.os, "fsync", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            assert not H.answer(f.store, "coder", "hb-coder-%d" % T0, H.COMPLETE, T0 + 1)
            H.recheck(f.store)
            assert list(f.store.failing()) == ["coder"], "still full"
        before = f.saved()
        H.recheck(f.store)
        assert f.store.failing() == {} and f.saved() == before
        path = os.path.join(f.folder, "coder.json")
        os.rename(path, path + ".away")
        os.mkdir(path)
        assert f.plan(2) == [] and list(f.store.failing()) == ["coder"]
        os.rmdir(path)
        os.rename(path + ".away", path)
        H.recheck(f.store)
        assert f.store.failing() == {} and f.saved() == before


def test_only_an_agent_that_is_gone_loses_its_escalation():
    with tempfile.TemporaryDirectory() as d:
        store = H.FileHeartbeatStore(os.path.join(d, "none"))
        H.forget_gone(store, [])
        assert os.listdir(d) == [], "no folder, nothing to do"
        store = H.FileHeartbeatStore(d)
        for name in ("a", "b/../c"):
            store.save(name, {"episode": None, "reported": {}, "escalated": True})
        with open(os.path.join(d, "bad.json"), "w") as file:
            file.write("{")
        assert sorted(store.names()) == ["a", "b/../c", "bad"]
        H.forget_gone(store, ["a"])
        assert store.load("a")["escalated"] is True and "escalated" not in store.load("b/../c")


def test_unreadable_state_means_no_actions():
    with fleet() as f:
        f.store = H.FileHeartbeatStore(f.folder)
        os.mkdir(os.path.join(f.folder, "coder.json"))
        _no_actions(f, 0)
        assert not f.answer(H.COMPLETE, 1)


def test_damaged_state_starts_over_with_one_report():
    episode = {"id": "x", "state": "pending", "fired_at": T0, "last_at": T0, "reminders": 0}
    for text in ("", "[]", "{}", '{"episode": 3, "reported": {}}',
                 json.dumps({"episode": dict(episode, state="odd"), "reported": {}}),
                 json.dumps({"episode": dict(episode, last_at=float("nan")), "reported": {}})):
        with fleet() as f, logged() as lines:
            f.write(text)
            assert not f.answer(H.COMPLETE, 0)
            assert f.plan(0) == FIRE and f.plan(1) == [] and len(lines) == 1, (text, lines)


def test_future_time_is_reset_and_reported_once():
    with fleet() as f, logged() as lines:
        f.plan(50000)
        assert f.plan(0) == f.plan(1) == [] and len(lines) == 1 and "future" in lines[0], lines
        assert f.saved()["episode"]["fired_at"] == f.saved()["episode"]["last_at"] == T0
        assert f.plan(30 * MIN) == [("remind", 1)], "the episode goes on from the reset"
        assert f.answer(H.COMPLETE, 31 * MIN, episode="hb-coder-%d" % (T0 + 50000))
        assert f.plan(20000) == FIRE and len(lines) == 1
    with fleet() as f, logged() as lines:                # only the last contact is ahead
        f.plan(0)
        assert f.answer(H.DEFERRED, 90000)
        assert f.plan(10) == [] and f.plan(10 + 30 * MIN) == [("remind", 1)] and len(lines) == 1, lines


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print("  PASS  " + t.__name__)
        except Exception as e:
            failed += 1
            print("  FAIL  %s: %s: %s" % (t.__name__, type(e).__name__, e))
    print("%d of %d fleetctl heartbeat self-tests passed" % (len(tests) - failed, len(tests)))
    sys.exit(1 if failed else 0)

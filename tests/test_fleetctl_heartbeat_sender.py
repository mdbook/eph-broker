#!/usr/bin/env python3
"""fleetctl self-tests: sending heartbeats (fleetctl/heartbeat_sender.py). Stdlib assert only. The clear driver's fakes
stand in for the bus and its request words, and sweep() is called directly with a clock of its own."""
import contextlib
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

import test_fleetctl_supervise as TS    # sets the fixture env before site_env is imported
import test_fleetctl_clear as TC
from fleetctl import heartbeat as H
from fleetctl import heartbeat_sender as HS
from fleetctl import service as V
from fleetctl.mode import FileModeSource

T0 = 1700000000
MIN = 60


class Bus(TC.FakeBus):
    """`down` names the agents that can't be reached, or is True for all of them."""
    down = ()

    def send_dm(self, name, text):
        return self.down is not True and name not in self.down and super().send_dm(name, text)


class Rig:
    def __init__(self, folder, rows=("coder",), live=True, **kw):
        self.folder, self.live, self.kw = folder, live, kw
        self.rows = [TC.row(r) if isinstance(r, str) else r for r in rows]
        self.now, self.pauses, self.bus, self.pager = T0, [], Bus(), TC.Pager()
        self.restart()

    def restart(self):
        """A new process: only the folder is left of the old one."""
        self.driver = TC.driver(TC.FakePane(), rows=self.rows)[0]
        self.driver.bus = self.bus
        self.bus.start(self.driver.verbs.on_message)
        self.loader = TS.FakeLoader(self.rows)
        self.sender = HS.HeartbeatSender(self.loader, self.driver, page=self.pager, live=self.live,
                                         clock=lambda: self.now, **self.kw)
        HS.connect(self.sender, None, self.folder)
        with patch.object(HS.HeartbeatSender, "_loop", lambda self: None):
            self.sender.start()
        self.sender._stop.wait = lambda s: self.pauses.append(s)

    def sweep(self, at=0):
        """Sweep at `at` minutes. Returns what was sent, as (agent, text)."""
        self.now, before = T0 + at * MIN, len(self.bus.dms)
        self.sender.sweep()
        return self.bus.dms[before:]

    def names(self, at=0):
        return [name for name, _ in self.sweep(at)]

    def state(self, name="coder"):
        return json.loads((Path(self.folder) / HS.FOLDER_NAME / (name + ".json")).read_text())["episode"]["state"]


@contextlib.contextmanager
def rig(*args, **kw):
    with tempfile.TemporaryDirectory() as d:
        yield Rig(d, *args, **kw)


@contextlib.contextmanager
def logged(logger=HS.log):
    lines = []
    handler = logging.Handler()
    handler.emit = lambda record: lines.append(record.getMessage())
    level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        yield lines
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)


ID = "hb-coder-%d" % T0


def test_dry_run_sends_and_saves_nothing():
    with rig(live=False) as r, logged() as lines:
        for at in range(0, 121):
            assert r.sweep(at) == []
        assert [x.split("would send to ")[1] for x in lines] == [
            "coder: fire " + ID] + ["coder: remind %s (reminder %d)" % (ID, n) for n in (1, 2, 3)] + [
            "the page target: escalate " + ID], lines
        assert os.listdir(r.folder) == [] and r.pager.pages == [] and r.pauses == []
        r.loader.error = "gone"
        r.sweep(122), r.sweep(123)
        assert r.pager.pages == [] and "would page" in lines[-1] and len(lines) == 6, lines
        r.live = True
        r.restart()
        assert r.names(124) == ["coder"], "what a dry run planned does not count as sent"


def test_silence_ends_in_one_page_and_no_restart():
    with rig() as r:
        sent = [(at, text) for at in range(0, 122) for _, text in r.sweep(at)]
        assert [at for at, _ in sent] == [0, 30, 60, 90, 121], sent
        assert all(ID in text and "(fleet mode: normal)" in text for _, text in sent[:4]), sent
        assert r.pager.pages == [("heartbeat:coder", "HEARTBEAT: coder has not answered for 120 min, after 3 reminders; "
                                  "not restarting it")], r.pager.pages
        assert r.state() == H.PENDING, "the next one, two hours after the first"


def test_answers():
    for word, rest, state, later in (("TASKS_COMPLETE", "", H.COMPLETE, []),
                                     ("tasks_complete", ". All done, see hb-coder-5\nand more", H.COMPLETE, []),
                                     ("TASKS_DEFERRED", " in the middle of something", H.DEFERRED, ["coder"])):
        with rig() as r:
            r.sweep(0)
            r.bus.dm_from("coder", "%s %s%s" % (word, ID, rest))
            assert r.state() == state, (word, rest)
            assert r.names(30) == later
            assert [r.names(at) for at in (60, 90, 119)] == [[], [], []] and r.pager.pages == []
            assert r.names(120) == ["coder"], "the next heartbeat"


def test_answers_that_do_not_count():
    with rig(["coder", "coder-2"]) as r:
        r.sweep(0)
        for sender, text in (("coder-2", "TASKS_COMPLETE " + ID), (None, "TASKS_COMPLETE " + ID),
                             ("coder", "TASKS_COMPLETE hb-coder-%d" % (T0 - 7200)), ("coder", "TASKS_COMPLETE"),
                             ("coder", "TASKS_COMPLETE %s0" % ID), ("coder", "my TASKS_COMPLETE " + ID)):
            r.driver.verbs.on_message(TC.BusMessage(sender, "x@chat.example.com", text, "m"))
            assert r.state() == r.state("coder-2") == H.PENDING, (sender, text)
        assert r.names(30) == ["coder", "coder-2"]


def test_quiet_modes_and_an_unreadable_one():
    with rig() as r:
        path = Path(r.folder) / "mode"
        r.sender.modes = FileModeSource(str(path))
        for mode, sent in (("min", 0), ("zero", 0), ("lean for now", 0), ("lean", 1)):
            path.write_text("FLEET_MODE: %s\n" % mode)
            got = r.sweep(0)
            assert len(got) == sent and (not got or "(fleet mode: lean)" in got[0][1]), (mode, got)
        path.unlink()
        assert r.sweep(30) == [] and r.state() == H.PENDING, "chased again once the mode can be told"
        path.write_text("FLEET_MODE: zero\n")
        assert r.sweep(31) == [] and r.state() == H.SETTLED


def test_a_pause_after_every_message():
    with rig(["a", "b", "c"], pause_s=7) as r:
        assert r.names(0) == ["a", "b", "c"] and r.pauses == [7, 7, 7]
        assert r.names(1) == [] and len(r.pauses) == 3
        r.sender._stop.wait = lambda s: True            # stopped during the pause
        assert r.names(30) == ["a"]
    with rig() as r:
        r.sweep(0)
        assert r.pauses == [5]


def test_left_alone():
    with rig(["a", "b", TC.row("job", temporary=True), TC.row("old", stood_down=True)]) as r:
        r.sender.supervisor = sup = TS._sup([], TS.FakeRuntime())
        assert r.driver.hold("a") and sup.request_restart("b", "test")
        assert r.names(0) == []
        r.driver.release("a")
        assert r.names(1) == ["a"]
        sup._requests.clear()
        sup._awaited["b"] = {}
        assert r.names(2) == []
        sup._awaited.clear()
        sup._status = {"sessions": {"b": {"state": "spawned"}}}
        assert r.names(3) == []
        sup._status = {"sessions": {"b": {"state": "alive"}}}
        assert r.names(4) == ["b"]


def test_a_failing_bus_is_paged_once_and_nobody_is_called_silent():
    with rig(["a", "b"]) as r:
        r.bus.down = True
        for at in range(0, 400):
            assert r.sweep(at) == []
        assert [text.rsplit(": ", 1)[1] for _, text in r.pager.pages] == ["a", "a, b"], r.pager.pages
        r.bus.down = ()
        got = [name for at in range(400, 431) for name in r.names(at)]
        assert sorted(got) == ["a", "b"], got
        r.bus.down = ("a",)
        for at in range(431, 500):
            r.sweep(at)
        assert [name for name, _ in r.bus.dms].count("b") >= 2, "one agent out of reach does not stop the others"
        assert [s for s, _ in r.pager.pages] == ["heartbeat-bus"] * 3, "a new failure is a new page"


def test_common_spellings_of_an_answer():
    for name in ("coder", "coder-2", "build box"):
        run_id = "hb-%s-%d" % (name, T0)
        for text in ("`TASKS_COMPLETE {id}`", "TASKS_COMPLETE `{id}`", "`TASKS_COMPLETE` {id}",
                     "```\nTASKS_COMPLETE {id}\n```", "TASKS_COMPLETE: {id}", "TASKS_COMPLETE:\n`{id}`.",
                     "TASKS_COMPLETE\n{id}", "TASKS_COMPLETE {id}, all done", "TASKS_COMPLETE {id},see-3",
                     "TASKS_COMPLETE {name} {id}", "TASKS_COMPLETE `{name}`: {id} ok", "**TASKS_COMPLETE** {id}"):
            with rig([name]) as r:
                r.sweep(0)
                r.bus.dm_from(name, text.replace("{id}", run_id).replace("{name}", name))
                assert r.state(name.replace(" ", "%20")) == H.COMPLETE, (name, text)
    with rig(["coder", "coder-2"]) as r:
        r.sweep(0)
        for sender, text in (("coder", "TASKS_COMPLETE coder-2 " + ID),
                             ("coder", "`TASKS_COMPLETE hb-coder-2-%d`" % T0),
                             ("coder-2", "TASKS_COMPLETE: " + ID), ("coder-2", "TASKS_COMPLETE coder " + ID),
                             ("coder", "I am not at TASKS_COMPLETE " + ID), ("coder", "`clear-request`")):
            r.bus.dm_from(sender, text)
            assert r.state() == r.state("coder-2") == H.PENDING and r.driver.results == {}, (sender, text)


def test_one_page_until_the_agent_answers():
    def pages(r):
        return [s for s, _ in r.pager.pages].count("heartbeat:coder")

    for word, at in (("TASKS_COMPLETE", 605), ("TASKS_DEFERRED", 605), ("TASKS_DEFERRED", 727)):
        with rig() as r:
            sent = [(at, text) for at in range(0, 600) for _, text in r.sweep(at)]
            assert pages(r) == 1 and len(sent) > 16, "still asked, not paged again"
            r.restart()
            for minute in range(600, at + 1):
                sent += [(minute, text) for _, text in r.sweep(minute)]
            r.bus.dm_from("coder", "%s %s" % (word, sent[-1][1].split()[1]))
            for minute in range(at + 1, at + 400):
                r.sweep(minute)
            assert pages(r) == 2, "silent again after it had answered"


def test_a_page_that_did_not_go_out_comes_later():
    def killed(r, text, subject):
        raise KeyboardInterrupt                         # not an Exception: nothing after the page runs

    def failed(r, text, subject):
        r.sender.store.save = full
        return False

    def full(name, record):
        raise OSError("full")

    for page in (killed, failed):
        with rig() as r:
            for at in (0, 30, 60, 90):
                r.sweep(at)
            with patch.object(r.pager, "escalate", lambda text, subject: page(r, text, subject)):
                try:
                    r.sweep(120)
                    assert page is failed
                except KeyboardInterrupt:
                    r.restart()
            r.sender.store.__dict__.pop("save", None)   # there is room again
            for at in range(121, 1000):
                r.sweep(at)
            assert [s for s, _ in r.pager.pages] == ["heartbeat:coder"], (page.__name__, r.pager.pages)


def test_a_dry_run_shows_one_page_per_silent_agent():
    with rig(live=False) as r, logged() as lines:
        for at in range(0, 600):
            r.sweep(at)
        assert len([x for x in lines if ": escalate " in x]) == 1, lines


def test_a_flapping_bus_is_paged_at_most_every_half_hour():
    with rig([TC.row("a", heartbeat_interval_normal=60)]) as r:
        paged = []
        for at in range(0, 100):                        # every other minute a message fails, the next one gets through
            r.bus.down = () if at % 2 else True
            before = len(r.pager.pages)
            for name, text in r.sweep(at):
                r.bus.dm_from(name, "TASKS_COMPLETE " + text.split()[1])
            assert bool(r.sender._unsent) == bool(r.bus.down)
            paged += [at] * (len(r.pager.pages) - before)
        assert paged == [0, 30, 60, 90], paged
        r.bus.down = True
        r.sweep(-600), r.sweep(-598)                    # the first one only resets the saved times
        assert len(r.pager.pages) == 5, "a clock that was set back mutes nothing"


def test_a_state_failure_that_spreads_is_paged_again():
    with rig(["a", "b", "c"]) as r:
        full, paged, save = {"a"}, [], r.sender.store.save

        def save_some(name, record):
            if name in full:
                raise OSError("full")
            save(name, record)

        r.sender.store.save = save_some
        for at in range(0, 200):
            if at == 3:                                 # its answer can't be saved
                full.add("b")
                r.bus.dm_from("b", "TASKS_COMPLETE hb-b-%d" % T0)
            if at == 40:
                full.add("c")
            before = len(r.pager.pages)
            r.sweep(at)
            paged += [(at, text.split("until it can: ")[1].split(" (")[0]) for _, text in r.pager.pages[before:]]
        assert paged == [(0, "a"), (30, "a, b"), (60, "a, b, c")], paged


def test_an_agent_out_of_reach_does_not_hide_an_outage():
    with rig(["a", "b", "c"]) as r:
        def named(down, start):
            """Who each page about the bus names, in 5 hours from minute `start` with `down` out of reach."""
            del r.pager.pages[:]
            r.bus.down = down
            for at in range(start, start + 300):
                r.sweep(at)
            return [text.rsplit(": ", 1)[1] for subject, text in r.pager.pages if subject == "heartbeat-bus"]

        assert named(("a",), 0) == ["a"]
        for start in (300, 900):                        # the second outage is news too
            pages = named(True, start)
            assert 1 <= len(pages) <= 2 and pages[-1] == "a, b, c", pages
            assert named(("a",), start + 300) == []


def test_a_state_folder_that_cannot_be_written_is_paged_once():
    with rig(["a", "b"]) as r:
        (Path(r.folder) / HS.FOLDER_NAME).write_text("a file, not a folder")
        for at in range(0, 200):
            assert r.sweep(at) == []
        assert len(r.pager.pages) == 1 and "saved state can't be used" in r.pager.pages[0][1], r.pager.pages
        assert ": a, b (" in r.pager.pages[0][1] and r.folder not in r.pager.pages[0][1], r.pager.pages
        (Path(r.folder) / HS.FOLDER_NAME).unlink()
        assert r.names(200) == ["a", "b"] and len(r.pager.pages) == 1
        with patch.object(H.os, "replace", side_effect=OSError("full")):
            r.sweep(230)
        assert len(r.pager.pages) == 2, "a new failure is a new page"


def test_a_state_folder_that_works_again_is_not_paged():
    with rig(["a", "b"]) as r:
        r.sweep(0)
        with patch.object(H.os, "replace", side_effect=OSError("full")):
            r.bus.dm_from("a", "TASKS_COMPLETE hb-a-%d" % T0)       # its answer can't be saved
        assert list(r.sender.store.failing()) == ["a"]
        assert r.sweep(1) == [], "nothing is due"
        assert r.sender.store.failing() == {} and r.pager.pages == []
        with patch.object(H.os, "replace", side_effect=OSError("full")):
            r.bus.dm_from("a", "TASKS_COMPLETE hb-a-%d" % T0)
            r.sweep(2)
        assert [s for s, _ in r.pager.pages] == ["heartbeat-state"], "one that still fails is"


def test_a_new_agent_under_an_old_name_is_paged():
    for live in (True, False):
        with rig(["coder", "other"], live=live) as r, logged() as lines:
            def silences():
                pages = [text for _, text in r.pager.pages] if live else [x for x in lines if ": escalate " in x]
                return len([x for x in pages if "coder" in x])

            for at in range(0, 200):
                r.sweep(at)
            assert silences() == 1
            coder = r.rows.pop(0)
            r.loader.rows = list(r.rows)
            r.sweep(200)
            r.rows.insert(0, coder)
            r.loader.rows = list(r.rows)
            for at in range(201, 400):
                r.sweep(at)
            assert silences() == 2, (live, r.pager.pages)


def test_an_answer_to_a_try_that_was_taken_back_counts():
    def lost(name, text):
        r.bus.dms.append((name, text))
        return False

    for word, state in (("TASKS_COMPLETE", H.COMPLETE), ("TASKS_DEFERRED", H.DEFERRED)):
        for answered_at in (0, 1, 3):                   # before the next try, after a failed one, after one that worked
            with rig() as r:
                with patch.object(r.bus, "send_dm", lost):
                    r.sweep(0)
                    r.restart()
                    if answered_at:
                        r.sweep(1)
                if answered_at == 3:
                    assert len(r.sweep(3)) == 1
                assert all(ID in text for _, text in r.bus.dms), r.bus.dms
                r.bus.dm_from("coder", "%s %s" % (word, ID))
                assert r.state() == state and r.names(4) == [], (word, answered_at)
                assert r.names(34) == (["coder"] if state == H.DEFERRED else [])


def test_an_answer_to_a_message_that_seemed_lost_counts():
    with rig() as r:
        def late(name, text):
            r.bus.dm_from("coder", "TASKS_COMPLETE " + ID)
            return False
        with patch.object(r.bus, "send_dm", late):
            r.sender.sweep()
        assert r.state() == H.COMPLETE and r.names(5) == []


def test_an_undelivered_page_is_sent_again():
    with rig() as r:
        for at in (0, 30, 60, 90):
            r.sweep(at)
        r.pager.deliver = False
        r.sweep(120)
        r.pager.deliver = True
        r.sweep(121)
        assert [s for s, _ in r.pager.pages].count("heartbeat:coder") == 2 and r.state() == H.SETTLED


def test_a_failing_registry_is_paged_once():
    with rig() as r:
        r.loader.error = "ValueError: bad"
        assert r.sweep(0) == r.sweep(1) == [] and len(r.pager.pages) == 1 and "registry" in r.pager.pages[0][1]
        r.loader.error = ""
        assert r.names(2) == ["coder"]
        r.loader.error = "ValueError: bad"
        r.sweep(3)
        assert len(r.pager.pages) == 2


def test_a_restart_in_the_middle_of_an_episode():
    with rig() as r:
        r.sweep(0), r.sweep(30)
        r.restart()
        assert r.sweep(31) == [], "not sent again"
        assert ID in r.sweep(60)[0][1]
        r.restart()
        r.bus.dm_from("coder", "TASKS_COMPLETE " + ID)
        assert r.sweep(90) == [] and r.state() == H.COMPLETE


def test_the_template_file():
    with rig() as r:
        path = Path(r.folder) / "text"
        r.sender.text_path = str(path)
        path.write_text("{name}: {run_id} in {mode}, {other}\n")
        assert r.sweep(0) == [("coder", "coder: %s in normal, {other}" % ID)]
        with logged() as lines:
            for at, text in ((30, "no id"), (60, "still none")):
                path.write_text(text)
                assert r.sweep(at)[0][1].startswith("Heartbeat " + ID)
            path.unlink()
            assert r.sweep(90)[0][1].startswith("Heartbeat " + ID)
        assert len([x for x in lines if "using the default" in x]) == 2, lines


def test_settings_and_reload():
    env = {k: v for k, v in os.environ.items() if not k.startswith("FLEETCTL_")}
    with rig() as r, patch.dict(os.environ, env, clear=True), logged() as lines:
        assert HS.from_env(r.driver) is None and not lines
        os.environ["FLEETCTL_HEARTBEAT"] = "1"
        assert HS.from_env(None) is None and "FLEETCTL_CLEAR" in lines[0]
        dry = HS.from_env(r.driver)
        HS.connect(dry, "S", r.folder)
        assert (dry.live, dry.pause_s, type(dry.store), dry.supervisor) == (False, 5, HS.DryRunStore, "S")
        os.environ.update(FLEETCTL_HEARTBEAT_LIVE="1", FLEETCTL_HEARTBEAT_PAUSE_S="2", FLEETCTL_HEARTBEAT_TEXT_PATH="/t")
        r.sender._unsent["coder"] = (T0 + 5, 60)
        live = HS.from_env(r.driver)
        HS.connect(live, None, r.folder, r.sender)
        assert (live.live, live.pause_s, live.text_path) == (True, 2, "/t")
        assert live._unsent is r.sender._unsent and live._lock is r.sender._lock
        assert os.path.dirname(live.store.folder) == r.folder
        r.sender.stop()
        assert not {HS.COMPLETE_VERB, HS.DEFERRED_VERB} & set(r.driver.verbs._verbs)
        with patch.object(V.supervise, "start_from_env", lambda: None), \
                patch.object(V.clear, "start_from_env", lambda: r.driver), patch.object(V, "state_dir", lambda: r.folder):
            parts = V.start_all()
        assert parts.heartbeat.live and parts.heartbeat._thread.is_alive()
        V.stop_all(parts)
        assert not parts.heartbeat._thread.is_alive()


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
    print("%d of %d fleetctl heartbeat sender self-tests passed" % (len(tests) - failed, len(tests)))
    sys.exit(1 if failed else 0)

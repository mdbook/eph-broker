#!/usr/bin/env python3
"""fleetctl fact sheets (fleetctl/report.py), through real sweeps of the supervisor with the supervise suite's fakes.

The files, the threads and the process tree are real."""
import errno
import json
import logging
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import test_fleetctl_supervise as TS    # first: it points the broker at the tests' own config
from fleetctl import report as R
from fleetctl import supervise as S
from fleetctl.runtime import PaneFacts, SessionError

SECRET = "secret-argument-9002"  # gitleaks:allow (made-up test value)
NAME = "helper-b"


class Runtime(TS.UpRuntime):
    """UpRuntime with a scripted pane: `pid`, and `hang`, an event its facts wait for."""
    pid, hang = 4242, None

    def pane_facts(self, name):
        if self.hang is not None:
            self.hang.wait(30)
        return super().pane_facts(name) and PaneFacts(name in self.dead, self.pid, self.command, 200, 50, "/srv/agents")


class Rig:
    def __init__(self, screen="dialog", row=None, limit_s=10, **kw):
        self.temp = tempfile.TemporaryDirectory()
        self.dir = Path(self.temp.name) / "reports"
        self.rt, self.sink, self.now = Runtime({NAME: screen}), TS.FakeSink(), time.time()
        self.reports = R.Reporter(str(self.dir), limit_s=limit_s)
        self.sup = TS._dialog_sup([row or TS._row(NAME)], self.rt, self.sink, reports=self.reports,
                                  **dict({"dialog_page_s": 60}, **kw))

    def sweep(self, times=1):
        for _ in range(times):
            self.now += 30
            self.sup.sweep(now=self.now)
        return self.pages()

    def pages(self):
        return [text for _, text in self.sink.sent]

    def wait(self):
        for thread in self.reports._threads:
            thread.join(30)
            assert not thread.is_alive()

    def files(self):
        self.wait()
        return sorted(p.name for p in self.dir.iterdir()) if self.dir.exists() else []

    def data(self):
        name, = self.files()
        return json.loads((self.dir / name).read_text())


def _logged(run):
    lines, handler = [], logging.Handler()
    handler.emit = lambda record: lines.append(logging.Formatter().format(record))
    root = logging.getLogger("eph-broker")
    level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        run()
    finally:
        root.removeHandler(handler)
        root.setLevel(level)
    return "\n".join(lines)


def test_one_file_per_episode_named_in_the_page():
    rig = Rig()
    rig.reports.context = SimpleNamespace(status=lambda: {"agents": {NAME: {"tokens": 123456}}})
    rig.sink.result = False                                     # sent again after a while: the same file
    rig.sweep(30)
    name, = rig.files()
    assert len(rig.pages()) > 1 and all(p.endswith("; facts: " + name) for p in rig.pages()), rig.pages()
    assert R._OURS.match(name)
    data = rig.data()
    assert (data["agent"], data["reason"]) == (NAME, R.REASONS["dialog"])
    assert (data["state"], data["pane_state"], data["attempts"], data["context_tokens"]) == ("alive", "dialog", 0, 123456)
    assert data["pane"] == {"dead": False, "pid": 4242, "program": "claude", "width": 200, "height": 50,
                            "path": "/srv/agents"}
    rig.sink.result = True
    rig.rt.panes[NAME] = "idle"
    rig.sweep(20)
    rig.rt.panes[NAME] = "dialog"                               # the next episode
    rig.sweep(20)
    assert len(rig.files()) == 2 and rig.pages()[-1].split("facts: ")[1] in set(rig.files()) - {name}


def test_only_the_owner_can_read_it():
    rig = Rig()
    before = os.umask(0)
    try:
        rig.sweep(5)
        name, = rig.files()
    finally:
        os.umask(before)
    assert stat.S_IMODE((rig.dir / name).stat().st_mode) == 0o600
    assert stat.S_IMODE(rig.dir.stat().st_mode) == 0o700


def test_every_page_about_an_agent_names_a_file_and_no_other_page_does():
    rig = Rig("idle")                                           # a crash loop
    rig.rt.alive.clear()
    rig.rt.die.add(NAME)
    rig.sweep(30)
    assert len(rig.pages()) == 1 and "keeps dying" in rig.pages()[0] and "; facts: " in rig.pages()[0]
    data = rig.data()
    assert (data["state"], data["attempts"], data["pane"], data["processes"]) == ("spawned", 3, None, None)

    rig = Rig("unknown", ready_s=60, backoff_max_s=900)
    rig.rt.alive.clear()
    rig.sweep(5)
    assert "did not come up" in rig.pages()[0] and rig.data()["state"] == "starting"

    rig = Rig("idle", reap_dead=True)
    rig.rt.dead.add(NAME)
    rig.rt.outcome = S.FOREIGN
    rig.sweep(3)
    assert "; facts: " in rig.pages()[0] and rig.data()["pane"]["dead"] is True and rig.data()["processes"] is None

    rig = Rig("idle", row=TS._row(NAME, run_as="agent-user"))
    rig.rt.session_state = lambda name: None
    rig.sweep(3)
    assert "liveness" in rig.pages()[0] and rig.data()["state"] == "unknown"

    rig = Rig()                                                 # the server and the registry are no agents
    rig.rt.server, rig.sup.loader.error = False, "unreadable"
    assert len(rig.sweep()) == 2 and "facts" not in "".join(rig.pages()) and rig.files() == []


def _stalled(**kw):
    rig = Rig("idle", stall_s=600, bus=TS.InboxBus(), dialog_page_s=0, **kw)
    rig.sweep(2)
    rig.sup.bus.dms[NAME] = [rig.now + 5]
    return rig


def test_a_stall_and_its_restart_share_one_file_from_before_the_restart():
    rig, asked, asked_first = _stalled(stall_restart=True), threading.Event(), []
    facts, kill = rig.rt.pane_facts, rig.rt.kill
    rig.rt.pane_facts = lambda name: (facts(name), asked.set())[0]
    rig.rt.kill = lambda name: (asked_first.append(asked.wait(10)), kill(name))[1]
    rig.sweep(30)
    rig.sup.bus.dms[NAME].append(rig.now + 5)                   # it does not answer after the restart either
    rig.sweep(30)
    first, again = rig.pages()
    name, = rig.files()
    assert asked_first == [True] and rig.data()["pane"]["pid"] == 4242
    assert first == "STALLED: %s (10 min), restarted; facts: %s" % (NAME, name), first
    assert again.startswith("STALLED again") and again.endswith("; facts: " + name)
    assert rig.data()["attempts"] == 0 and rig.data()["pane_state"] == "idle"

    rig = _stalled()                                            # without restarts
    rig.sweep(60)
    assert len(rig.pages()) == 1 and rig.pages()[0].endswith("; facts: " + rig.files()[0])


def test_a_restart_that_is_called_off_leaves_no_file():
    rig = _stalled(stall_restart=True)
    restart = rig.sup._restart

    def moved(row, sessions, clock, go):
        rig.rt.said[NAME] = "answered"
        return restart(row, sessions, clock, go)

    with patch.object(rig.sup, "_restart", moved):
        rig.sweep(60)
    assert rig.pages() == [] and rig.rt.kills == [] and rig.files() == [] and rig.sup._reports == {}


def test_a_failed_restart_on_request_names_a_file():
    from fleetctl.restarts import RestartLog
    rig = Rig("idle", dialog_page_s=0)
    rig.sup.restarts = RestartLog(os.path.join(rig.temp.name, "restarts.json"))
    rig.rt.kill_works = False
    rig.sup.request_restart(NAME, "test")
    rig.sweep(3)
    page, = rig.pages()
    assert page.startswith("RESTART: ") and page.endswith("; facts: " + rig.files()[0]) and rig.sup._reports == {}


def test_clean_up_leaves_foreign_files_alone():
    rig = Rig()
    rig.dir.mkdir()
    now = rig.now
    old = [R.file_name(NAME, "stall", now - 15 * 86400), R.file_name(NAME, "stall", now - 15 * 86400) + ".tmp"]
    recent = [R.file_name("agent.%d" % i, "dialog", now - 1000 - i) for i in range(120)]
    foreign = ["notes.txt", "restarts.json", old[0] + ".bak", "copy-" + old[0], "fleetctl-report-mine.json",
               old[0].upper(), "fleetctl-report-20010101T000000Z-x.json"]
    folder = R.file_name(NAME, "ready", now - 20 * 86400)       # a folder is not ours, whatever its name
    for name in old + recent + foreign:
        (rig.dir / name).write_text("{}")
        os.utime(rig.dir / name, (1, 1))                        # the time in the name counts, not the file's
    (rig.dir / folder).mkdir()
    rig.sweep()                                                 # no page: the regular clean-up alone
    assert set(rig.files()) == set(foreign + recent[:100] + [folder])
    rig.sweep(5)
    made = set(rig.files()) - set(foreign + recent + [folder])
    assert len(made) == 1 and set(rig.files()) == set(foreign + recent[:99] + [folder]) | made


def test_a_full_disk_costs_the_file_and_nothing_else():
    def full(fd):
        raise OSError(errno.ENOSPC, "No space left on device")

    rig = Rig()
    with patch.object(R.os, "fsync", full):
        log = _logged(lambda: (rig.sweep(5), rig.wait()))
    assert len(rig.pages()) == 1 and rig.files() == [] and "No space left on device" in log
    rig = Rig()
    rig.dir.write_text("")                                      # not a folder at all
    log = _logged(lambda: (rig.sweep(5), rig.wait()))
    assert len(rig.pages()) == 1 and "cannot save" in log


def test_a_slow_read_delays_neither_page_nor_restart():
    rig = Rig(limit_s=0.1)
    rig.rt.hang = threading.Event()
    began = time.monotonic()
    rig.sweep(5)
    assert len(rig.pages()) == 1 and time.monotonic() - began < 10
    rig.reports._threads[-1].join(30)                           # the writer gives up on the facts, the reader still hangs
    name, = [p.name for p in rig.dir.iterdir()]
    data = json.loads((rig.dir / name).read_text())
    assert data["pane"] is None and data["read_at"] is None and data["pane_state"] == "dialog"
    rig.rt.hang.set()
    assert rig.files() == [name]

    rig = _stalled(stall_restart=True, limit_s=0.1)
    rig.rt.hang = threading.Event()
    began = time.monotonic()
    rig.sweep(21)
    assert rig.rt.kills == [NAME] and "restarted" in rig.pages()[0] and time.monotonic() - began < 10
    rig.rt.hang.set()
    rig.wait()

    rig = Rig()                                                 # too many hang: the page goes out without a file
    with patch.object(R, "MAX_THREADS", 1):
        assert "PROMPT stuck" in rig.sweep(5)[0] and "facts" not in rig.pages()[0] and rig.files() == []


def test_arguments_and_pane_text_never_appear():
    code = ("import subprocess, sys\np = subprocess.Popen(['sleep', '60'])\nprint(p.pid, flush=True)\n"
            "sys.stdin.read()\np.kill()\np.wait()")
    env = dict(os.environ, FLEETCTL_TEST_SECRET=SECRET)
    top = subprocess.Popen([sys.executable, "-c", code, "--token", SECRET], env=env, stdin=subprocess.PIPE,
                           stdout=subprocess.PIPE)
    try:
        child = int(top.stdout.readline())
        rig = Rig(row=TS._row(NAME, launch_cmd="run-agent " + SECRET, env={"KEY": SECRET}))
        rig.rt.pid, rig.rt.command = top.pid, "/opt/bin/agent --token " + SECRET
        log = _logged(lambda: (rig.sweep(5), rig.wait()))
        name, = rig.files()
        text = (rig.dir / name).read_text()
        data = json.loads(text)
        tree = data["processes"]
        assert [(p["pid"], p["parent"]) for p in tree] == [(top.pid, os.getpid()), (child, top.pid)]
        assert set(tree[0]) == {"pid", "parent", "state", "age_s", "program"} and 0 <= tree[1]["age_s"] < 60
        assert tree[1]["program"] == "sleep" and data["pane"]["program"] == "agent"
        for out in (text, name, log, repr(rig.sink.sent)):
            assert SECRET not in out and TS.PRIVATE not in out and "proceed" not in out, out
    finally:
        top.communicate()

    def refuse(name):
        raise SessionError(TS.PRIVATE)

    rig = Rig()
    rig.rt.pane_facts = refuse                                  # an error text may quote the pane
    log = _logged(lambda: (rig.sweep(5), rig.wait()))
    assert "SessionError" in log and TS.PRIVATE not in log and rig.data()["pane"] is None
    rig = Rig("idle", row=TS._row(NAME))
    rig.rt.alive.clear()
    rig.rt.fail.add(NAME)
    with patch.object(rig.rt, "spawn", side_effect=SessionError(SECRET)):
        rig.sweep()
    assert rig.data()["state"] == "spawn_failed" and SECRET not in json.dumps(rig.data())
    assert R.program("TOKEN=%s run-agent" % SECRET) is None and R.program("") is None and R.program(None) is None


def test_settings_and_off_by_default():
    def build(**env):
        with patch.dict(os.environ, dict(env, FLEETCTL_SUPERVISE="1")):
            return S.from_env(runtime=TS.FakeRuntime(), escalation=TS.FakeSink())

    assert build(FLEETCTL_REPORT_DIR="").reports is None
    with patch.object(R.log, "error") as error:
        assert build(FLEETCTL_REPORT_DIR="reports").reports is None and error.call_count == 1
    sup, watcher = build(FLEETCTL_REPORT_DIR="/var/lib/example/reports"), object()
    assert sup.reports.folder == "/var/lib/example/reports"
    R.connect(sup, watcher)
    assert sup.reports.context is watcher
    R.connect(None, watcher)
    rig = Rig()
    rig.sup.reports = None
    assert rig.sweep(5) == ["PROMPT stuck: %s (1 min)" % NAME] and rig.files() == []


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)

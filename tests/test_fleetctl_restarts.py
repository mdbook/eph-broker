#!/usr/bin/env python3
"""fleetctl restarts on request: Supervisor.request_restart, the limits and the word `respawn-request`
(fleetctl/restarts.py). Each harness with and without `restart_cmd`, every refusal, and an agent that stays away.

No tmux, thread or real clock: the supervise suite's fake runtimes are swept with sweep(now=...), and the clear suite's
fake bus delivers the word."""
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import test_fleetctl_supervise as TS    # first: it points the broker at the tests' own config
import test_fleetctl_clear as TC
from fleetctl import restarts as R
from fleetctl import supervise as S

COMMAND = "restart-agent 'agent a' --now"
OWN = {"run_as": "agent-user", "tmux_cmd": "sudo -n -u agent-user wrap", "tmux_socket": "/run/a.sock"}
SUDO = ["sudo", "-n", "-u", "agent-user", "--"]
NO_WAY = "it has no session fleetctl can end, and its row has no restart_cmd"


class Rig:
    """A supervisor over `rows` (default: agent-a), all up. Commands are recorded in `ran` and exit with `code`."""

    def __init__(self, *rows, folder=None, sessions=5, own=None, **kw):
        self.rows = list(rows) or [TS._row("agent-a")]
        self.temp = tempfile.TemporaryDirectory()
        self.path = os.path.join(folder or self.temp.name, R.FILE_NAME)
        self.rt = TS.UpRuntime({row["name"]: "idle" for row in self.rows}, own=own, sessions=sessions)
        self.sink, self.ran, self.refused, self.code = TS.FakeSink(), [], [], 0
        self.sup = TS._dialog_sup(self.rows, self.rt, self.sink, **kw)
        self.sup.restarts = R.RestartLog(self.path)

    def ask(self, name="agent-a"):
        return self.sup.request_restart(name, "asked", refused=lambda why: self.refused.append((name, why)))

    def sweep(self, now):
        popen = S.subprocess.Popen

        def launch(argv, **kw):
            self.ran.append((argv, kw["cwd"]))
            return popen([sys.executable, "-c", "import sys; sys.exit(%d)" % self.code], **dict(kw, cwd=str(ROOT)))

        with patch.object(S.subprocess, "Popen", side_effect=launch):
            return {n: e["state"] for n, e in self.sup.sweep(now=now)["sessions"].items()}

    def restart(self, now=1000, name="agent-a"):
        """Ask and sweep once. The refusal, or None."""
        del self.refused[:]
        self.ask(name)
        self.sweep(now)
        return self.refused[0][1] if self.refused else None

    def pages(self):
        return [text for _, text in self.sink.sent]


def test_a_request_only_queues_and_the_sweep_restarts():
    rig = Rig(TS._row("agent-a"), TS._row("agent-b"))
    assert rig.ask() is True and rig.ask() is False
    assert rig.rt.kills == rig.rt.spawns == []
    assert rig.sweep(1000) == {"agent-a": "spawned", "agent-b": "alive"}
    assert rig.rt.kills == ["agent-a"] and [s[0] for s in rig.rt.spawns] == ["agent-a"]
    for now in (1030, 1300, 1330):
        rig.sweep(now)
    assert rig.rt.kills == ["agent-a"] and rig.refused == rig.pages() == [] and rig.sup._awaited == {}


def test_restarting_has_no_gap():
    rig, seen = Rig(), []
    rig.sweep(970)
    look = lambda *_: seen.append(rig.sup.restarting("agent-a"))
    assert rig.sup.request_restart("agent-a", "asked", started=look)    # told between leaving the queue and being awaited
    rig.sweep(1000)
    assert seen == [True] and rig.sup._restarting == set()

    s = TS.Stall(stall_restart=True)
    s.run(300)
    s.dm()
    kill = s.rt.kill
    s.rt.kill = lambda name: seen.append(s.sup.restarting(name)) or kill(name)
    s.run(630)
    assert seen == [True, True] and s.rt.kills == ["helper-b"]
    s.say("up")
    s.run(60)
    assert not s.sup.restarting("helper-b"), "over once a sweep has seen it alive"


def test_a_start_by_an_ordinary_sweep_counts_as_restarting():
    rig, seen = Rig(TS._row("agent-a"), TS._row("agent-b")), []
    rig.sweep(970)                                      # both up: what restarting() reads until the next sweep ends
    rig.rt.alive.clear()
    spawn = rig.rt.spawn

    def look(name, *args, **kw):
        seen.append((name, rig.sup.restarting("agent-a")))
        return spawn(name, *args, **kw)

    with patch.object(rig.rt, "spawn", look):
        rig.sweep(1000)
    assert seen == [("agent-a", True), ("agent-b", True)], "from its start to the end of the sweep"
    assert rig.sup.restarting("agent-a") and rig.sup._restarting == set()
    rig.sweep(1030)
    assert not rig.sup.restarting("agent-a")


def test_one_agent_is_touched_per_sweep():
    rig = Rig(*[TS._row("agent-" + x) for x in "abc"])
    for name in ("agent-a", "nobody", "agent-b"):
        rig.ask(name)
    rig.sweep(1000)
    assert rig.rt.kills == ["agent-a"] and rig.refused == []
    rig.sweep(1030)
    assert rig.rt.kills == ["agent-a", "agent-b"] and rig.refused == [("nobody", "not a session on this host")]


def test_claude_code_with_and_without_a_command():
    for extra, argv, cwd in (({}, [], "/srv/agents/agent-a"), (OWN, SUDO, "/")):
        own = TS.UpRuntime({"agent-a": "idle"}, sessions=1)     # alone there, but its launcher starts that server
        row = TS._row("agent-a", harness="claude-code", **extra)
        rig = Rig(row, own={"/run/a.sock": own})
        assert rig.restart() is None
        used, other = (own, rig.rt) if extra else (rig.rt, own)
        assert used.kills == ["agent-a"] and other.kills == other.spawns == []
        assert rig.ran == ([(SUDO + ["run-agent", "agent-a"], "/")] if extra else [])

        own.alive.add("agent-a")                                # what its launcher would have done
        rig = Rig(dict(row, restart_cmd=COMMAND), own={"/run/a.sock": own}, sessions=1)
        assert rig.restart() is None
        assert rig.ran == [(argv + ["restart-agent", "agent a", "--now"], cwd)], rig.ran
        assert used.kills == ["agent-a"] and rig.rt.kills == rig.rt.spawns == []


def test_codex_with_and_without_a_command():
    rig = Rig(TS._row("agent-a", harness="codex"))
    assert rig.restart() is None and rig.rt.kills == ["agent-a"] and len(rig.rt.spawns) == 1
    rig = Rig(TS._row("agent-a", harness="codex", restart_cmd=COMMAND))
    assert rig.restart() is None and rig.rt.kills == [] and len(rig.ran) == 1
    # The status file still looks fresh after the driver has ended, so alive() keeps saying True.
    with patch.object(S.codex, "alive", return_value=True), patch.object(S.codex, "ready", return_value=None):
        own = TS.UpRuntime({"agent-a": "idle"})
        rig = Rig(TS._row("agent-a", harness="codex", **OWN), own={"/run/a.sock": own})
        assert rig.restart() is None and own.kills == ["agent-a"] and rig.rt.kills == []
        assert rig.ran == [(SUDO + ["run-agent", "agent-a"], "/")]
        for extra in ({}, {"tmux_socket": "/run/a.sock"}):      # no way in: never the broker's own server instead
            row = TS._row("agent-a", harness="codex", run_as="agent-user", **extra)
            rig = Rig(row)
            assert rig.restart() == NO_WAY and rig.rt.kills == rig.ran == []
            rig = Rig(dict(row, restart_cmd=COMMAND))
            assert rig.restart() is None and rig.rt.kills == []
            assert rig.ran == [(SUDO + ["restart-agent", "agent a", "--now"], "/")]


def test_hermes_with_and_without_a_command():
    for extra, prefix, cwd in (({}, [], "/srv/agents/gateway"), ({"run_as": "agent-user"}, SUDO, "/")):
        row = TS._hermes_row("http://127.0.0.1:1/health", **extra)
        for alive in (True, None):                              # None: it hangs, which a command may well fix
            with patch.object(S.hermes, "alive", return_value=alive):
                rig = Rig(row)
                why = rig.restart(name="gateway")
                assert why == (NO_WAY if alive else "it can't be restarted while its state is unknown"), why
                rig = Rig(dict(row, restart_cmd=COMMAND))
                assert rig.restart(name="gateway") is None and rig.rt.kills == []
                assert rig.ran == [(prefix + ["restart-agent", "agent a", "--now"], cwd)], rig.ran


def test_launch_cmd_is_held_back_while_a_restarted_gateway_comes_up():
    rig = Rig(TS._hermes_row("http://127.0.0.1:1/health", restart_cmd=COMMAND))
    with patch.object(S.hermes, "alive", return_value=True) as alive:
        rig.restart(name="gateway")
        for answer in (False, None, False):                     # refused, then not healthy yet
            alive.return_value = answer
            for now in (1030, 1200):
                rig.sweep(now)
        assert len(rig.ran) == 1 and rig.pages() == []
        alive.return_value = True
        rig.sweep(1230)
        assert rig.sup._awaited == {} and rig.pages() == []


def test_watch_only_restarts_only_with_a_command():
    row = dict(TS._row("agent-a"), watch_only=True)
    del row["launch_cmd"]
    rig = Rig(row)
    assert rig.restart() == "fleetctl does not start it, and its row has no restart_cmd" and rig.rt.kills == []
    rig = Rig(dict(row, restart_cmd=COMMAND))
    assert rig.restart() is None and len(rig.ran) == 1
    rig.rt.alive.clear()
    states = [rig.sweep(now)["agent-a"] for now in (1030, 1290, 1310, 1330)]
    assert states == ["backoff", "backoff", "down", "down"], states
    assert len(rig.ran) == 1 and rig.rt.spawns == rig.rt.kills == []
    assert rig.pages()[0] == "RESTART: agent-a (asked), not up again after 5 min", rig.pages()


def test_a_session_that_must_not_end_is_refused():
    for count in (1, None):
        rig = Rig(sessions=count)
        assert rig.restart() == "it may be the only session on its server" and rig.rt.kills == []
        assert not os.path.exists(rig.path), "a refusal does not count as a restart"
    own = TS.UpRuntime({"agent-a": "idle"})
    rig = Rig(TS._row("agent-a", harness="claude-code", **OWN), own={"/run/a.sock": own})
    with patch.object(own, "hosts_current_process", return_value=True):
        assert "broker's own session server" in rig.restart() and own.kills == []
    base = S.runtime_for(TS.TmuxRuntime(socket="/run/a.sock"), None)
    row = TS._row("agent-a", harness="claude-code", **OWN)      # its own command, but the configured server's socket
    assert "broker's own session server" in TS._sup([row], base)._cannot_end(row, base.for_row(row))
    row = dict(row, tmux_socket="/run/b.sock")
    assert TS._sup([row], base)._cannot_end(row, base.for_row(row)) == ""
    rig = Rig(TS._row("agent-a", stood_down=True, restart_cmd=COMMAND))
    assert rig.restart() == "the session is stood down" and rig.ran == rig.rt.kills == []
    rig = Rig()
    rig.sweep(970)
    rig.sup._rows["agent-a"].update(attempts=1, last_spawn_at=970, next_at=1010)
    assert rig.restart() == "still in restart backoff" and rig.rt.kills == []
    rig = Rig()
    rig.sup.restarts = None
    assert rig.restart() == "restarts on request are not set up" and rig.rt.kills == []


def test_limits_hold_after_a_restart_of_fleetctl():
    rows = [TS._row("agent-" + x) for x in "abcd"]
    with tempfile.TemporaryDirectory() as folder:
        new = lambda: Rig(*rows, folder=os.path.join(folder, "state"))
        rig = new()
        assert rig.restart(1000) is None
        assert "less than 30 min ago" in rig.restart(1000 + 1790)
        rig = new()
        assert "(1 min left)" in rig.restart(1000 + 1790) and rig.rt.kills == []
        assert rig.restart(1000 + 1801) is None                 # a sweep takes a moment, so not to the second
        assert rig.restart(2900, "agent-b") is None             # the third in this hour
        assert "already had 3" in rig.restart(3000, "agent-c")
        rig = new()
        assert "already had 3" in rig.restart(4599, "agent-c") and rig.rt.kills == []
        assert rig.restart(4601, "agent-c") is None           # the first one is an hour ago
        assert "less than 30 min" in rig.restart(100, "agent-c")        # the clock was set back: no way around it
        with open(rig.path) as f:
            assert max(at for _, at in json.load(f)) < 101      # nor a wait until the clock has caught up


def test_a_record_that_cannot_be_used_refuses():
    for text in ("{", "{}", '[["agent-a"]]', '[["agent-a", NaN]]'):
        rig = Rig()
        Path(rig.path).write_text(text)
        assert "can't be used" in rig.restart() and rig.rt.kills == [], text
    rig = Rig()
    with patch.object(R.os, "replace", side_effect=OSError("disk full")):
        assert "can't be saved" in rig.restart() and rig.rt.kills == []
    assert os.listdir(rig.temp.name) == []


def test_a_running_clear_refuses_and_a_restart_holds_clears_back():
    drv, bus, _, _ = TC.driver(TC.FakePane())
    rig = Rig()
    rig.sup.clears = drv
    drv._running.add("agent-a")
    assert rig.restart() == "a clear or compact for this session is running" and rig.rt.kills == []
    assert drv._running == {"agent-a"}, "the clear's own mark stays"
    drv._running.clear()
    seen, kill = [], rig.rt.kill
    with patch.object(rig.rt, "kill", lambda name: seen.append(drv.handle(name)) or kill(name)):
        assert rig.restart() is None
    assert seen[0].ok is False and "being restarted" in seen[0].reason and drv._running == set()


def test_an_agent_that_never_comes_back_pages_once():
    text = "RESTART: agent-a (asked), not up again after 5 min"
    rig = Rig(backoff_s=400, backoff_max_s=900, ready_s=60)
    rig.rt.die.add("agent-a")                                   # its new session is gone at once
    rig.restart()
    rig.sink.result = False
    for now in range(1030, 1360, 30):
        rig.sweep(now)
    assert rig.pages() == [text], rig.pages()
    rig.sink.result = True
    for now in range(1360, 1700, 30):
        rig.sweep(now)
    assert rig.pages() == [text] * 2, "sent again until it is delivered, then never"
    rig = Rig(ready_s=60)                                       # there is a session, but no agent in it
    rig.restart()
    rig.rt.command = "bash"
    for now in range(1030, 3000, 30):
        rig.sweep(now)
    assert rig.pages() == [text], rig.pages()
    rig = Rig()                                                 # a start that fails is paged as such, not twice
    rig.rt.fail.add("agent-a")
    rig.restart()
    for now in range(1030, 2000, 30):
        rig.sweep(now)
    assert len(rig.pages()) == 1 and "could not restart session agent-a" in rig.pages()[0], rig.pages()


def test_a_restart_that_fails_pages_once():
    rig = Rig()
    rig.rt.kill_works = False
    assert rig.restart() is None
    rig.sweep(1400)
    assert rig.pages() == ["RESTART: agent-a (asked), restart failed, the session could not be ended"]
    rig = Rig(TS._row("agent-a", restart_cmd=COMMAND))
    rig.code = 3
    assert rig.restart() is None
    rig.sweep(1400)
    assert rig.pages() == ["RESTART: agent-a (asked), its restart command failed"] and len(rig.ran) == 1


def test_take_over_keeps_what_is_waiting():
    old, new = Rig(TS._row("agent-a"), TS._row("agent-b")), Rig(TS._row("agent-a"), TS._row("agent-b"))
    old.restart()
    old.ask("agent-b")
    new.sup.take_over(old.sup)
    new.rt.alive.discard("agent-a")
    new.rt.die.add("agent-a")
    new.sweep(1030)
    assert new.rt.kills == ["agent-b"] and "agent-a" in new.sup._awaited
    assert new.sup._requests_lock is old.sup._requests_lock

    for code in (0, 3):                                         # the hold on launch_cmd, also after a failed command
        rows = [TS._row("agent-a", restart_cmd=COMMAND), TS._row("agent-b")]
        old, new = Rig(*rows), Rig(rows[0])                     # agent-b has left the registry
        old.code = code
        old.restart()
        new.sup.take_over(old.sup)
        new.rt.alive.discard("agent-a")
        for now in (1030, 1290):
            assert new.sweep(now) == {"agent-a": "backoff"} and new.rt.spawns == [], (code, now)
        assert list(new.sup._rows) == ["agent-a"]
        new.sweep(1310)
        assert len(new.rt.spawns) == 1, code

    for ready_s in (0, 60):                                     # a session without its agent
        old, new = Rig(ready_s=60), Rig(ready_s=ready_s)
        old.restart()
        new.sup.take_over(old.sup)
        new.rt.command = "bash"
        for now in range(1030, 3000, 30):
            new.sweep(now)
        assert new.pages() == ["RESTART: agent-a (asked), not up again after 5 min"], new.pages()


def test_an_older_crash_loop_does_not_hide_a_failed_restart():
    for row in (TS._row("agent-a"), TS._row("agent-a", restart_cmd=COMMAND)):
        rig = Rig(row, backoff_max_s=900)
        rig.sweep(970)
        rig.sup._rows["agent-a"].update(attempts=3, last_spawn_at=900, next_at=990)
        rig.sup._sent.add("session:agent-a")
        assert rig.restart() is None
        rig.rt.command = "bash"
        for now in range(1030, 1800, 30):
            rig.sweep(now)
        assert rig.pages() == ["RESTART: agent-a (asked), not up again after 5 min"], rig.pages()


def _wired(env, rig, rows=("agent-a", "agent-b")):
    drv, bus, pager, clock = TC.driver(TC.FakePane(), rows=[TC.row(n) for n in rows])
    base = {k: v for k, v in os.environ.items() if not k.startswith("FLEETCTL_")}
    with patch.dict(os.environ, dict(base, **env), clear=True):
        R.connect(rig.sup, drv, rig.temp.name)
    return drv, bus, clock


def test_the_word_warns_first_and_restarts_only_its_sender():
    rig = Rig(TS._row("agent-a"), TS._row("agent-b"))
    drv, bus, clock = _wired({"FLEETCTL_RESPAWN": "1"}, rig)
    queued = []
    ask = rig.sup.request_restart
    rig.sup.request_restart = lambda name, *a, **kw: queued.append((name, list(bus.dms))) or ask(name, *a, **kw)
    for text in ("respawn-request agent-b", "respawn-request: agent-b", "please respawn-request"):
        bus.dm_from("agent-a", text)
    assert queued == []
    assert bus.dms == [("agent-a", "Nothing done: your message has more than the request word. Send only: "
                                   "respawn-request")], bus.dms
    del bus.dms[:]
    bus.dm_from("agent-a", "respawn-request")
    assert queued == [("agent-a", [("agent-a", R.WARNING)])] and "not saved will be lost" in R.WARNING
    rig.sweep(1000)
    assert rig.rt.kills == ["agent-a"] and len(bus.dms) == 1
    clock.t += 60
    bus.dm_from("agent-a", "respawn-request")
    rig.sweep(1200)
    assert rig.rt.kills == ["agent-a"] and bus.dms[2][0] == "agent-a", bus.dms
    assert bus.dms[2][1].startswith("Your respawn-request was refused: it was restarted on request less than 30 min")
    clock.t += 60
    with patch.object(bus, "send_dm", return_value=False):      # not warned, so not restarted
        bus.dm_from("agent-b", "respawn-request")
    rig.sweep(1230)
    assert rig.rt.kills == ["agent-a"]


def test_the_word_tells_its_sender_when_the_restart_fails():
    rig = Rig(TS._row("agent-a", restart_cmd=COMMAND), TS._row("agent-b"))
    rig.code, rig.rt.kill_works = 3, False
    _, bus, _ = _wired({"FLEETCTL_RESPAWN": "1"}, rig)
    for name, why, now in (("agent-a", "its restart command failed", 1000),
                           ("agent-b", "restart failed, the session could not be ended", 1030)):
        del bus.dms[:]
        bus.dm_from(name, "respawn-request")
        rig.sweep(now)
        assert bus.dms == [(name, R.WARNING), (name, "Your respawn-request was tried but did not work: " + why)]
        assert rig.pages()[-1] == "RESTART: %s (respawn-request), %s" % (name, why)


def test_settings_and_off_by_default():
    rig = Rig()
    drv, bus, _ = _wired({}, rig)
    bus.dm_from("agent-a", "respawn-request")
    assert bus.dms == [] and rig.sup._requests == {} and rig.sup.clears is drv
    assert (rig.sup.restarts.interval_s, rig.sup.restarts.max_per_hour) == (1800, 3)
    _wired({"FLEETCTL_RESTART_INTERVAL_S": "60", "FLEETCTL_RESTART_MAX_PER_HOUR": "9"}, rig)
    assert (rig.sup.restarts.interval_s, rig.sup.restarts.max_per_hour) == (60, 9)
    _wired({"FLEETCTL_RESTART_INTERVAL_S": "soon", "FLEETCTL_RESTART_MAX_PER_HOUR": "0"}, rig)
    assert (rig.sup.restarts.interval_s, rig.sup.restarts.max_per_hour) == (1800, 3)
    with patch.dict(os.environ, {"FLEETCTL_RESPAWN": "1"}), patch.object(R.log, "error") as error:
        R.connect(rig.sup, None, rig.temp.name)
        R.connect(None, drv, rig.temp.name)
        assert error.call_count == 2 and "respawn-request" not in drv.verbs._verbs
    build = lambda: S.from_env(runtime=TS.FakeRuntime(), escalation=TS.FakeSink()).restart_wait_s
    with patch.dict(os.environ, {"FLEETCTL_SUPERVISE": "1"}):
        assert build() == 300
        with patch.dict(os.environ, {"FLEETCTL_RESTART_WAIT_S": "90"}):
            assert build() == 90


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)

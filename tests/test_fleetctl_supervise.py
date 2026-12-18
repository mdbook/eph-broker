#!/usr/bin/env python3
"""fleetctl self-tests: the supervise loop (fleetctl/supervise.py).

stdlib assert only, same runner shape as test_fleetctl.py. A fake SessionRuntime and a fake registry loader
drive sweep(now=...) directly, so no thread, clock or tmux is needed. The one real-tmux case runs on a throwaway
socket in a temp dir and skips (passes) on a host without tmux.
"""
import json, os, shlex, shutil, sys, tempfile
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(HERE, "fixtures"))

from fleetctl import supervise as S
from fleetctl import bus as B
from fleetctl.runtime import ServerNotRunning, SessionError, SessionRuntime
from fleetctl.tmux import TmuxRuntime
from codex_socket import CodexSocket

PASS = []
_TMP = tempfile.TemporaryDirectory()
_ENV_KEYS = ("FLEETCTL_SUPERVISE", "FLEETCTL_SUPERVISE_PERIOD_S", "FLEETCTL_SUPERVISE_BACKOFF_S",
             "FLEETCTL_SUPERVISE_BACKOFF_MAX_S", "FLEETCTL_SUPERVISE_ESCALATE_AFTER",
             "FLEETCTL_SUPERVISE_STATUS_PATH", "FLEETCTL_SUPERVISE_ESCALATE_TO", "FLEETCTL_REGISTRY_PATH",
             "BROKER_HOST", "FLEETCTL_SESSION_RUNTIME", "FLEETCTL_BUS", "FLEETCTL_BUS_DOMAIN",
             "FLEETCTL_BUS_ADDRESS_PATTERN", "FLEETCTL_BUS_BOT_ENV")


def ok(name):
    PASS.append(name); print(f"  PASS  {name}")


def _row(name, **kw):
    r = {"name": name, "host": "box-a", "cwd": f"/srv/agents/{name}", "launch_cmd": f"run-agent {name}"}
    r.update(kw)
    return r


class FakeLoader:
    def __init__(self, rows, error=""):
        self.rows, self.error = rows, error

    def load(self):
        return [dict(r) for r in self.rows]


class FakeRuntime(SessionRuntime):
    """Sessions are a set. `server` is what server_running() answers; `fail` names spawns that raise; `die`
    names sessions that vanish right after a good spawn (a crash loop)."""

    def __init__(self, alive=(), server=True):
        super().__init__()
        self.alive, self.server = set(alive), server
        self.fail, self.die = set(), set()
        self.spawns, self.checks = [], []
        self.die_after_probe = False         # the server answers the probe, then is gone before any spawn
        self.servers_started = 0
        self.start_server_args = []

    def server_running(self):
        answer = self.server
        if self.die_after_probe:
            self.server = False
        return answer

    def has_session(self, name):
        if "." in name:
            raise SessionError("fake: refusing session name %r" % name)
        self.checks.append(name)
        return name in self.alive

    def spawn(self, name, command, cwd=None, env=None, scope=None, start_server=True):
        self.start_server_args.append(start_server)
        if self.server is not True:
            if not start_server:
                raise ServerNotRunning("fake: no server running for %s" % name)
            self.servers_started += 1        # what a plain tmux new-session would do
            self.server = True
        self.spawns.append((name, command, cwd, env))
        if name in self.fail:
            raise SessionError("fake: spawn of %s refused" % name)
        if name not in self.die:
            self.alive.add(name)

    def kill(self, name):
        return False

    def capture_pane(self, name, lines=None):
        return None

    def send_keys(self, name, *keys):
        return False

    def send_literal(self, name, text, enter=False):
        return False

    def pane_facts(self, name):
        return None


class FakeSink(S.Escalation):
    def __init__(self, result=True):
        self.sent, self.result = [], result

    def escalate(self, text, subject):
        self.sent.append((subject, text))
        return self.result


def _sup(rows, rt, sink=None, **kw):
    kw.setdefault("backoff_s", 10)
    kw.setdefault("backoff_max_s", 100)
    return S.Supervisor(FakeLoader(rows), rt, escalation=sink or FakeSink(), host="box-a", **kw)


def test_dead_session_is_spawned_and_alive_left_alone():
    rt = FakeRuntime(alive={"alpha"})
    sup = _sup([_row("alpha"), _row("beta", env={"AGENT_NAME": "beta"})], rt)
    st = sup.sweep(now=1000)
    assert rt.spawns == [("beta", "run-agent beta", "/srv/agents/beta", {"AGENT_NAME": "beta"})], rt.spawns
    assert st["server"] == "up" and st["sessions"]["alpha"]["state"] == "alive"
    assert st["sessions"]["beta"]["state"] == "spawned" and st["sessions"]["beta"]["attempts"] == 1
    sup.sweep(now=1001)
    assert len(rt.spawns) == 1 and sup.status()["sessions"]["beta"]["state"] == "alive"
    ok("a missing session is spawned with its launch_cmd, cwd and env; a live one is never touched")


def test_stood_down_is_never_spawned():
    rt = FakeRuntime()
    sup = _sup([_row("retired", stood_down=True), _row("alpha", stood_down=False)], rt)
    st = sup.sweep(now=1000)
    assert [s[0] for s in rt.spawns] == ["alpha"], rt.spawns
    assert "retired" not in rt.checks and st["sessions"]["retired"]["state"] == "stood_down"
    ok("a stood_down row is neither checked nor spawned; stood_down false is an ordinary row")


def test_codex_row_resurrects_with_its_configured_launch_command():
    rt = FakeRuntime()
    rows = [_row("codex-agent", harness="codex", launch_cmd="codex-driver --agent codex-agent",
                 codex_state_dir="/srv/agents/codex-agent/state", env={"CODEX_HOME": "/srv/agents/codex-agent/home"}),
            _row("retired-codex", harness="codex", stood_down=True)]
    sup = _sup(rows, rt)
    st = sup.sweep(now=1000)
    assert rt.spawns == [("codex-agent", rows[0]["launch_cmd"], rows[0]["cwd"], rows[0]["env"])]
    assert st["sessions"]["codex-agent"]["state"] == "spawned"
    assert st["sessions"]["retired-codex"]["state"] == "stood_down"
    assert rt.start_server_args == [False]
    sup.sweep(now=1001)
    assert len(rt.spawns) == 1
    ok("Codex resurrects through the same host, stood-down and no-new-server guards, without rewriting launch_cmd")


def test_per_row_backoff_doubles_caps_and_resets():
    rt = FakeRuntime(alive={"steady"})
    rt.die.add("flappy")                       # starts, then is gone again by the next sweep
    sink = FakeSink()
    sup = _sup([_row("flappy"), _row("steady")], rt, sink, backoff_s=10, backoff_max_s=40, escalate_after=99)
    times = []
    for t in range(1000, 1200):
        before = len(rt.spawns)
        sup.sweep(now=t)
        if len(rt.spawns) > before:
            times.append(t)
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert gaps[:4] == [10, 20, 40, 40], gaps
    assert all(s[0] == "flappy" for s in rt.spawns), "the healthy row must not be affected by its neighbour"
    assert sup.status()["sessions"]["flappy"]["state"] in ("backoff", "spawned")
    # Now it stays up: seen alive backoff_max_s after its last spawn, the count resets.
    rt.die.clear()
    t = times[-1] + 40
    sup.sweep(now=t)
    last = sup.status()["sessions"]["flappy"]
    assert last["state"] == "spawned", last
    sup.sweep(now=t + 39)
    assert sup.status()["sessions"]["flappy"]["attempts"] > 0       # not stable yet
    sup.sweep(now=t + 40)
    assert sup.status()["sessions"]["flappy"]["attempts"] == 0      # stable: reset
    rt.alive.discard("flappy")
    n = len(rt.spawns)
    sup.sweep(now=t + 41)
    assert len(rt.spawns) == n + 1, "after a reset the next death restarts at once"
    ok("backoff is per row: 10, 20, 40, then capped at 40; a session alive backoff_max after its spawn resets")


def test_run_as_driver_liveness():
    with tempfile.TemporaryDirectory() as directory:
        row = _row("coder", harness="codex", run_as="agent-user", codex_state_dir=directory,
                   codex_socket=os.path.join(directory, "missing.sock"))
        path = os.path.join(directory, "status.json")
        assert S.codex.alive(row, 1000) is False       # first boot: socket and status absent
        for doc, expected in (({"updated": 1000}, True), ({"updated": 700}, True),
                              ({"updated": 699}, False), ({"updated": 1031}, None),
                              ({"updated": True}, None), ({}, None)):
            with open(path, "w") as f:
                json.dump(doc, f)
            assert S.codex.alive(row, 1000) is expected, doc
        with open(path, "w") as f:
            f.write("{bad json")
        assert S.codex.alive(row, 1000) is None
        with patch.object(S.codex, "_status", return_value=(None, "unusable")):
            assert S.codex.alive(row, 1000) is None     # permission error is not absence
        for busy in (True, False):
            with CodexSocket([[{"type": "queue", "busy": busy}]]) as server:
                assert S.codex.alive(dict(row, codex_socket=server.path), 1000) is True
                assert server.requests == [{"op": "queue"}]
        for replies in ([], [{"type": "queue", "busy": "false"}], [{"type": "error"}]):
            with CodexSocket([replies]) as server:
                assert S.codex.alive(dict(row, codex_socket=server.path), 1000) is None
        with patch.object(S.codex, "call", return_value=(None, "command socket unusable")):
            with open(path, "w") as f:
                json.dump({"updated": 699}, f)
            assert S.codex.alive(row, 1000) is None     # timeout/permissions never authorize restart
    ok("driver queue/fresh heartbeat are alive; absent socket plus absent/stale heartbeat dead; errors unknown")


def test_run_as_spawn_bypasses_tmux_and_preserves_backoff():
    row = _row("coder", harness="codex", run_as="agent-user",
               launch_cmd='/opt/spawn-codex.sh "config with spaces;$(id).conf" --tmux')
    rt, sink = FakeRuntime(server=False), FakeSink()
    sup = _sup([row, _row("local")], rt, sink, backoff_s=10, backoff_max_s=40, escalate_after=2)
    popen = S.subprocess.Popen
    returncode = 0

    def launch(*args, **kw):
        return popen([sys.executable, "-c", "import sys; sys.exit(%d)" % returncode],
                     **dict(kw, cwd=ROOT))

    with patch.object(S.codex, "alive", return_value=False), \
            patch.object(S.subprocess, "Popen", side_effect=launch) as run:
        assert sup.sweep(now=1000)["sessions"]["coder"]["state"] == "spawned"
        args, kw = run.call_args
        assert args[0] == ["sudo", "-n", "-u", "agent-user", "--", "/opt/spawn-codex.sh",
                           "config with spaces;$(id).conf", "--tmux"]
        assert kw["shell"] is False and kw["cwd"] == row["cwd"]
        assert kw["stdout"] == S.subprocess.DEVNULL and kw["stderr"] == S.subprocess.PIPE
        assert sup.sweep(now=1001)["sessions"]["coder"]["state"] == "backoff"
        sup.sweep(now=1010)
        assert run.call_count == 2
        assert "session:coder" in [s for s, _ in sink.sent]
        returncode = 1
        assert sup.sweep(now=1030)["sessions"]["coder"]["state"] == "spawn_failed"
    with patch.object(S.codex, "alive", return_value=None):
        for t in (1100, 1200, 1300):
            assert sup.sweep(now=t)["sessions"]["coder"]["state"] == "unknown"
        assert sup._rows["coder"]["attempts"] == 3
        assert [s for s, _ in sink.sent].count("liveness:coder") == 1
    with patch.object(S.codex, "alive", return_value=True):
        assert sup.sweep(now=1400)["sessions"]["coder"]["attempts"] == 0
    assert rt.checks == [] and rt.spawns == []
    sup.loader.rows = [row]
    with patch.object(rt, "server_running", side_effect=AssertionError("tmux must not be probed")), \
            patch.object(S.codex, "alive", return_value=True):
        assert sup.sweep(now=1500)["server"] == "not_used"
        sup.loader.rows = [dict(row, stood_down=True)]
        assert sup.sweep(now=1501)["sessions"]["coder"]["state"] == "stood_down"
    ok("run_as uses literal sudo argv even with tmux down; backoff, failures, unknown escalation and stability hold")


def _launcher_sweep(script, timeout=None):
    # Execute a real launcher without requiring sudo privileges or a deployment account.
    popen = S.subprocess.Popen
    row = _row("coder", run_as="agent-user", cwd=ROOT,
               launch_cmd=shlex.join([sys.executable, "-c", script]))
    sink = FakeSink()
    sup = _sup([row], FakeRuntime(), sink)
    with patch.object(S.codex, "alive", return_value=False), \
            patch.object(S.codex, "NEW_TIMEOUT_S", timeout or 5), \
            patch.object(S.subprocess, "Popen", side_effect=lambda argv, **kw: popen(argv[5:], **kw)), \
            patch.object(S.log, "warning") as warning:
        entry = sup.sweep(now=1000)["sessions"]["coder"]
    return entry, sink.sent, warning.call_args


def test_launcher_stderr_reaches_log_and_status_not_page():
    entry, sent, warning = _launcher_sweep(
        "import sys; print('launcher permission denied', file=sys.stderr); sys.exit(1)")
    expected = "account launcher exited 1; stderr: launcher permission denied"
    assert entry["state"] == "spawn_failed" and entry["last_error"] == expected, entry
    assert str(warning.args[-1]) == expected, warning
    assert "account launcher exited 1" in sent[0][1] and "permission denied" not in sent[0][1], sent
    ok("a real failed launcher retains stderr in the warning and last_error, but keeps the page short")


def test_launcher_stderr_redacted_before_tail_and_single_line():
    # Prefixes just outside the final 400 bytes must still protect long values and PEM bodies.
    for stderr, hidden in (("API_TOKEN=" + "s" * 450 + "\npermission denied\n", "s" * 20),
                           ("ghp_" + "a" * 450 + "\npermission denied\n", "a" * 20),
                           ("-----BEGIN PRIVATE KEY-----\n" + "b" * 450 +  # gitleaks:allow
                            "\n-----END PRIVATE KEY-----\npermission denied\n", "b" * 20)):
        entry, _, warning = _launcher_sweep("import sys; sys.stderr.write(%r); sys.exit(1)" % stderr)
        error = entry["last_error"]
        assert hidden not in error and "[redacted]" in error and "permission denied" in error, error
        assert "\n" not in error and str(warning.args[-1]) == error
    raw = ("noise\n" * 200 + "é" * 400 + " final failure\n").encode("utf-8")
    tail = S._launcher_stderr(raw, False)
    assert len(tail.encode("utf-8")) <= 400 and tail.endswith("final failure"), tail
    ok("stderr is secret-guard redacted before byte-tail capping, UTF-8 safe and flattened to one line")


def test_launcher_stderr_capture_is_bounded_and_drained():
    entry, _, _ = _launcher_sweep(
        "import sys; sys.stderr.write('API_TOKEN=' + 's' * 200000); sys.exit(1)")
    assert entry["last_error"] == "account launcher exited 1; stderr: [stderr omitted: capture limit exceeded]"
    ok("excess stderr is drained without deadlock, bounded in memory and safely omitted rather than cut raw")


def test_launcher_empty_stderr_success_and_timeout():
    entry, _, _ = _launcher_sweep("import sys; sys.exit(1)")
    assert entry["last_error"] == "account launcher exited 1"
    entry, sent, warning = _launcher_sweep("import sys; print('unused', file=sys.stderr)")
    assert entry["state"] == "spawned" and entry["last_error"] == "" and sent == [] and warning is None
    entry, _, _ = _launcher_sweep("import time; time.sleep(10)", timeout=0.1)
    assert entry["state"] == "spawn_failed" and "timed out" in entry["last_error"]
    ok("empty stderr and success stay quiet; a launcher with stderr open still times out")


def test_launcher_does_not_wait_for_detached_child_stderr():
    entry, _, _ = _launcher_sweep(
        "import os, time\nif os.fork() == 0:\n time.sleep(1)\n os._exit(0)\nos._exit(0)", timeout=0.5)
    assert entry["state"] == "spawned", entry
    ok("a launcher returns successfully even when its detached child keeps stderr open")


def test_failed_spawn_backs_off_and_escalates_once():
    rt = FakeRuntime()
    rt.fail.add("alpha")
    sink = FakeSink()
    sup = _sup([_row("alpha")], rt, sink, backoff_s=10, backoff_max_s=100)
    st = sup.sweep(now=1000)
    assert st["sessions"]["alpha"]["state"] == "spawn_failed" and "refused" in st["sessions"]["alpha"]["last_error"]
    assert sup.sweep(now=1005)["sessions"]["alpha"]["state"] == "backoff"
    sup.sweep(now=1010)
    assert len(rt.spawns) == 2
    assert [s for s, _ in sink.sent] == ["session:alpha"], sink.sent
    assert "box-a" in sink.sent[0][1] and "alpha" in sink.sent[0][1]
    ok("a spawn that raises backs off like a death and escalates once per streak")


def test_crash_loop_escalates_after_n():
    rt = FakeRuntime()
    rt.die.add("alpha")
    sink = FakeSink()
    sup = _sup([_row("alpha")], rt, sink, backoff_s=1, backoff_max_s=1000, escalate_after=3)
    for t in range(1000, 1010):
        sup.sweep(now=t)
    assert len(rt.spawns) >= 3
    assert [s for s, _ in sink.sent] == ["session:alpha"] and "3 times" in sink.sent[0][1], sink.sent
    ok("a session that keeps dying escalates once when it reaches escalate_after attempts")


def test_server_down_spawns_nothing_and_escalates():
    rt = FakeRuntime(server=False)
    sink = FakeSink()
    sup = _sup([_row("alpha"), _row("beta")], rt, sink)
    for t in (1000, 1001, 1002):
        st = sup.sweep(now=t)
    assert rt.spawns == [] and rt.checks == [], "nothing may reach the runtime while its server is down"
    assert st["server"] == "down" and st["sessions"]["alpha"]["state"] == "unchecked"
    assert [s for s, _ in sink.sent] == ["server"], sink.sent
    # The server comes back (started elsewhere): sessions are restarted and the escalation re-arms.
    rt.server = True
    st = sup.sweep(now=1003)
    assert st["server"] == "up" and sorted(s[0] for s in rt.spawns) == ["alpha", "beta"]
    rt.server = False
    sup.sweep(now=1004)
    assert [s for s, _ in sink.sent] == ["server", "server"]
    ok("a down session server blocks every spawn, escalates once, and re-arms after it comes back")


def test_server_unknown_spawns_nothing_quietly():
    rt = FakeRuntime(server=None)
    sink = FakeSink()
    st = _sup([_row("alpha")], rt, sink).sweep(now=1000)
    assert rt.spawns == [] and st["server"] == "unknown" and sink.sent == []
    ok("a server that does not answer means no spawn this sweep, and no escalation for one slow call")


def test_server_down_with_no_rows_is_quiet():
    sink = FakeSink()
    _sup([], FakeRuntime(server=False), sink).sweep(now=1000)
    assert sink.sent == []
    ok("with no rows of its own, a down server is not worth an escalation")


def test_failed_escalation_is_retried_later():
    rt = FakeRuntime(server=False)
    sink = FakeSink(result=False)
    sup = _sup([_row("alpha")], rt, sink)
    sup.sweep(now=1000)
    sup.sweep(now=1001)
    assert len(sink.sent) == 1
    sink.result = True
    sup.sweep(now=1000 + S.ESCALATE_RETRY_S)
    sup.sweep(now=1001 + S.ESCALATE_RETRY_S)
    assert len(sink.sent) == 2
    ok("an escalation that was not delivered is retried after ESCALATE_RETRY_S, then not again")


def test_raising_sink_does_not_break_sweep():
    class Boom(S.Escalation):
        def escalate(self, text, subject):
            raise RuntimeError("bus down")
    rt = FakeRuntime()
    rt.fail.add("alpha")
    st = _sup([_row("alpha"), _row("beta")], rt, Boom()).sweep(now=1000)
    assert st["sessions"]["beta"]["state"] == "spawned"
    ok("a sink that raises is logged and the sweep carries on")


def test_bad_name_does_not_stop_other_rows():
    rt = FakeRuntime()
    sink = FakeSink()
    st = _sup([_row("bad.name"), _row("alpha")], rt, sink).sweep(now=1000)
    assert st["sessions"]["bad.name"]["state"] == "error" and st["sessions"]["alpha"]["state"] == "spawned"
    assert [s for s, _ in sink.sent] == ["session:bad.name"]
    ok("a row the runtime refuses is reported and escalated; the rest of the sweep still runs")


def test_registry_error_escalates_and_dropped_rows_forget_state():
    rt = FakeRuntime()
    rt.fail.add("alpha")
    sink = FakeSink()
    loader = FakeLoader([_row("alpha")], error="JSONDecodeError: bad")
    sup = S.Supervisor(loader, rt, escalation=sink, backoff_s=10, backoff_max_s=100)
    st = sup.sweep(now=1000)
    assert st["registry_error"].startswith("JSONDecodeError")
    assert sorted(s for s, _ in sink.sent) == ["registry", "session:alpha"]
    loader.rows, loader.error = [], ""
    assert sup.sweep(now=1001)["sessions"] == {} and sup._rows == {}
    loader.rows = [_row("alpha")]
    sup.sweep(now=1002)                      # no leftover backoff from before it was dropped
    assert len(rt.spawns) == 2
    ok("a registry read failure escalates; a row that leaves the registry drops its backoff state")


def test_status_file_written_atomically():
    path = os.path.join(_TMP.name, "supervise-status.json")
    rt = FakeRuntime(alive={"alpha"})
    sup = _sup([_row("alpha"), _row("old", stood_down=True)], rt, status_path=path)
    sup.sweep(now=1234)
    with open(path) as f:
        data = json.load(f)
    assert data["updated_at"] == 1234 and data["host"] == "box-a" and data["server"] == "up"
    assert data["sessions"]["alpha"]["state"] == "alive" and data["sessions"]["old"]["state"] == "stood_down"
    assert [n for n in os.listdir(_TMP.name) if n.startswith(".supervise-")] == []
    # An unwritable path is logged, never raised.
    bad = _sup([_row("alpha")], rt, status_path=os.path.join(_TMP.name, "missing-dir", "s.json"))
    assert bad.sweep(now=1)["server"] == "up"
    ok("the status file holds the sweep's result, is replaced atomically, and a bad path never raises")


def test_server_dies_after_probe_is_reported_not_started():
    rt = FakeRuntime()
    rt.die_after_probe = True                  # the probe says up, the server is gone by the first spawn
    sink = FakeSink()
    sup = _sup([_row("beta"), _row("gamma")], rt, sink)
    st = sup.sweep(now=1000)
    assert rt.servers_started == 0 and rt.spawns == [], "a server must never be started from the sweep"
    assert rt.start_server_args == [False], rt.start_server_args     # gamma is not even tried
    assert st["server"] == "down" and [s for s, _ in sink.sent] == ["server"], (st, sink.sent)
    assert st["sessions"]["beta"]["state"] == "unchecked" and st["sessions"]["beta"]["attempts"] == 0
    assert st["sessions"]["gamma"]["state"] == "unchecked"
    # Started again elsewhere: no backoff was charged for the refused create.
    rt.die_after_probe, rt.server = False, True
    st = sup.sweep(now=1001)
    assert sorted(s[0] for s in rt.spawns) == ["beta", "gamma"] and st["sessions"]["beta"]["attempts"] == 1
    assert rt.servers_started == 0
    ok("a server that dies after the probe is not started by the spawn; the row is reported and the server escalated")


def test_tmux_join_only_spawn_passes_no_start_flag():
    class R:
        returncode, stdout, stderr = 1, b"", b"no server running on /tmp/x"
    calls = []
    rt = TmuxRuntime(socket="/tmp/fleetctl-none/s")
    rt._run = lambda args: calls.append(list(args)) or R()       # no server: every call exits 1
    try:
        rt.spawn("agent-9004", "sleep 60", start_server=False)
        raise AssertionError("join-only spawn must refuse with no server")
    except ServerNotRunning:
        pass
    creates = [c for c in calls if "new-session" in c]
    assert len(creates) == 1 and creates[0][:2] == ["-N", "new-session"], calls
    calls.clear()
    try:
        rt.spawn("agent-9004", "sleep 60")
    except ServerNotRunning:
        raise AssertionError("a plain spawn failure is not reported as a missing server")
    except SessionError:
        pass
    assert [c for c in calls if "new-session" in c][0][0] == "new-session", calls
    ok("tmux: start_server=False puts -N on the create call itself and maps the refusal to ServerNotRunning")


def test_huge_attempt_count_saturates_backoff():
    path = os.path.join(_TMP.name, "overflow-status.json")
    rt = FakeRuntime()
    rt.die.add("huge")
    sup = _sup([_row("huge"), _row("next")], rt, status_path=path, backoff_s=10, backoff_max_s=100)
    sup._rows["huge"] = {"attempts": 10 ** 6, "next_at": 0.0, "last_spawn_at": None, "last_error": ""}
    st = sup.sweep(now=1000)
    assert st["sessions"]["huge"]["state"] == "spawned" and st["sessions"]["huge"]["next_retry_at"] == 1100, st
    assert st["sessions"]["next"]["state"] == "spawned", "the row after it must still be processed"
    with open(path) as f:
        assert json.load(f)["updated_at"] == 1000
    assert [sup._delay(k) for k in (1, 2, 3, 4, 5, 2 ** 64)] == [10, 20, 40, 80, 100, 100]
    zero = _sup([], rt, backoff_s=0, backoff_max_s=0)
    assert zero._delay(10 ** 6) == 0
    ok("a huge attempt count gives the capped delay, the next row still runs and the status file is written")


def test_escalation_recipient_survives_registry_failure():
    from fleetctl.registry import RegistryLoader

    class Transport:
        def __init__(self):
            self.sent = []

        def send(self, address, text):
            self.sent.append((address, text))
            return True

        def listen(self, on_event):
            pass

        def stop(self):
            pass

    for label, content in (("missing", None), ("malformed", "{not json")):
        reg = os.path.join(_TMP.name, "esc-%s.json" % label)
        if content is not None:
            with open(reg, "w") as f:
                f.write(content)
        t = Transport()

        def run():
            esc = S.escalation_from_env(lambda known: B.from_env(known, transport=t))
            assert isinstance(esc, S.BusEscalation), esc
            return S.Supervisor(RegistryLoader(), FakeRuntime(), escalation=esc).sweep(now=1000)

        st = _with_env({"FLEETCTL_SUPERVISE_ESCALATE_TO": "oncall", "FLEETCTL_REGISTRY_PATH": reg,
                        "BROKER_HOST": "box-a",
                        "FLEETCTL_BUS": "zulip", "FLEETCTL_BUS_DOMAIN": "bus.example.com"}, run)
        assert st["registry_error"], (label, st)
        assert [a for a, _ in t.sent] == ["oncall-bot@bus.example.com"], (label, t.sent)
        assert "registry read failed" in t.sent[0][1]
    ok("with a missing or malformed registry the operator still gets the escalation DM over the real bus path")


def _with_env(values, fn):
    old = {k: os.environ.get(k) for k in _ENV_KEYS}
    try:
        for k in _ENV_KEYS:
            os.environ.pop(k, None)
        os.environ.update(values)
        return fn()
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_off_by_default():
    assert _with_env({}, S.from_env) is None
    assert _with_env({}, S.start_from_env) is None
    assert _with_env({"FLEETCTL_SUPERVISE": "0"}, S.from_env) is None
    assert _with_env({"FLEETCTL_SUPERVISE": "1", "FLEETCTL_SESSION_RUNTIME": "nope"}, S.from_env) is None
    ok("FLEETCTL_SUPERVISE unset or off builds nothing; an unknown runtime disables the loop")


def test_from_env_settings():
    def build():
        return S.from_env(runtime=FakeRuntime(), escalation=FakeSink())
    sup = _with_env({"FLEETCTL_SUPERVISE": "1"}, build)
    assert (sup.period, sup.backoff_s, sup.backoff_max_s, sup.escalate_after, sup.status_path) == (
        S.DEFAULT_PERIOD_S, S.DEFAULT_BACKOFF_S, S.DEFAULT_BACKOFF_MAX_S, S.DEFAULT_ESCALATE_AFTER, "")
    # Enabled but unconfigured (no BROKER_HOST / registry): owns nothing, spawns nothing.
    assert _with_env({"FLEETCTL_SUPERVISE": "1"}, lambda: (build().sweep(now=1)["sessions"])) == {}
    sup = _with_env({"FLEETCTL_SUPERVISE": "yes", "FLEETCTL_SUPERVISE_PERIOD_S": "5",
                     "FLEETCTL_SUPERVISE_BACKOFF_S": "2", "FLEETCTL_SUPERVISE_BACKOFF_MAX_S": "60",
                     "FLEETCTL_SUPERVISE_ESCALATE_AFTER": "4", "FLEETCTL_SUPERVISE_STATUS_PATH": "/tmp/s.json",
                     "BROKER_HOST": "box-a"}, build)
    assert (sup.period, sup.backoff_s, sup.backoff_max_s, sup.escalate_after, sup.status_path, sup.host) == (
        5, 2, 60, 4, "/tmp/s.json", "box-a")
    sup = _with_env({"FLEETCTL_SUPERVISE": "1", "FLEETCTL_SUPERVISE_PERIOD_S": "nan",
                     "FLEETCTL_SUPERVISE_BACKOFF_S": "-1", "FLEETCTL_SUPERVISE_ESCALATE_AFTER": "two"}, build)
    assert (sup.period, sup.backoff_s, sup.escalate_after) == (
        S.DEFAULT_PERIOD_S, S.DEFAULT_BACKOFF_S, S.DEFAULT_ESCALATE_AFTER)
    ok("settings have working defaults; bad values log and fall back")


def test_escalation_from_env():
    reg = os.path.join(_TMP.name, "esc-registry.json")
    with open(reg, "w") as f:
        json.dump({"sessions": [_row("alpha"), _row("ops", host="box-b")]}, f)

    class FakeBus:
        def __init__(self, known):
            self.known, self.dms = known, []

        def send_dm(self, name, text):
            self.dms.append((name, text))
            return name in self.known()

    made = []

    def factory(known):
        made.append(FakeBus(known))
        return made[-1]

    assert isinstance(_with_env({}, lambda: S.escalation_from_env(factory)), S.LogEscalation) and made == []
    esc = _with_env({"FLEETCTL_SUPERVISE_ESCALATE_TO": "Ops", "FLEETCTL_REGISTRY_PATH": reg},
                    lambda: S.escalation_from_env(factory))
    assert isinstance(esc, S.BusEscalation) and esc.to == "ops"
    assert _with_env({"FLEETCTL_REGISTRY_PATH": reg}, lambda: esc.escalate("server down", "server")) is True
    assert made[0].dms == [("ops", "server down")]
    assert "alpha" in _with_env({"FLEETCTL_REGISTRY_PATH": reg}, made[0].known)   # names from every host
    no_bus = _with_env({"FLEETCTL_SUPERVISE_ESCALATE_TO": "ops"}, lambda: S.escalation_from_env(lambda k: None))
    assert isinstance(no_bus, S.LogEscalation)
    ok("FLEETCTL_SUPERVISE_ESCALATE_TO DMs that name over the bus; without a bus it falls back to the log")


def test_real_tmux_server_guard():
    if shutil.which("tmux") is None:
        ok("real tmux server guard (skipped: no tmux)")
        return
    d = tempfile.mkdtemp(prefix="fleetctl-sup-")
    sock = os.path.join(d, "s")
    rt = TmuxRuntime(socket=sock, timeout_s=5)
    try:
        assert rt.server_running() is False
        assert not os.path.exists(sock), "server_running must never start a server"
        sink = FakeSink()
        st = _sup([_row("agent-9001", launch_cmd="sleep 60", cwd=d)], rt, sink).sweep(now=1)
        assert st["server"] == "down" and not os.path.exists(sock) and sink.sent[0][0] == "server"
        # The create call itself refuses in join-only mode (the race where the server dies after the probe).
        try:
            rt.spawn("agent-9003", "sleep 60", start_server=False)
            raise AssertionError("spawn(start_server=False) must refuse with no server")
        except ServerNotRunning:
            pass
        assert rt.server_running() is False and not os.path.exists(sock), "join-only spawn started a server"
        rt.spawn("keeper-9002", "sleep 60")       # the server is started by someone else
        assert rt.server_running() is True
        st = _sup([_row("agent-9001", launch_cmd="sleep 60", cwd=d)], rt).sweep(now=2)
        assert st["sessions"]["agent-9001"]["state"] == "spawned" and rt.has_session("agent-9001")
    finally:
        rt._safe("kill-server", ["kill-server"])
        shutil.rmtree(d, ignore_errors=True)
    ok("real tmux: no server means no spawn and no server started; with a server the session is restarted")


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    print(f"running {len(tests)} fleetctl supervise self-tests...")
    FAILURES = []
    for t in tests:
        try:
            t()
        except BaseException as e:   # noqa: BLE001
            FAILURES.append((t.__name__, e))
            print(f"  FAIL  {t.__name__}: {type(e).__name__}: {e}")
    _TMP.cleanup()
    if FAILURES:
        print(f"\n{len(FAILURES)} of {len(tests)} CHECKS FAILED ({len(PASS)} passed):")
        for name, e in FAILURES:
            print(f"  - {name}: {type(e).__name__}: {e}")
        sys.exit(1)
    print(f"\nALL {len(PASS)} CHECKS PASSED")

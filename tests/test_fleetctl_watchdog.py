#!/usr/bin/env python3
"""fleetctl self-tests: the systemd watchdog (fleetctl/watchdog.py) and its wiring into the supervise loop.

stdlib assert only, same runner shape as test_fleetctl_supervise.py. The stalled-sweep case runs the real
supervise thread with a short period against a fake runtime that can be made to hang; the SdNotify cases use a
real unix datagram socket in a temp dir, as systemd would.
"""
import os, socket, sys, tempfile, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from fleetctl import supervise as S
from fleetctl import watchdog as W
from fleetctl.runtime import SessionRuntime
from fleetctl.tmux import TmuxRuntime

PASS = []
_ENV_KEYS = ("FLEETCTL_WATCHDOG", "NOTIFY_SOCKET", "WATCHDOG_USEC", "WATCHDOG_PID", "FLEETCTL_SUPERVISE",
             "FLEETCTL_SUPERVISE_PERIOD_S", "FLEETCTL_SUPERVISE_ESCALATE_TO", "FLEETCTL_REGISTRY_PATH",
             "BROKER_HOST", "TMUX", "TMUX_TMPDIR")


def ok(name):
    PASS.append(name); print(f"  PASS  {name}")


def _with_env(env, fn):
    saved = {k: os.environ.get(k) for k in _ENV_KEYS}
    try:
        for k in _ENV_KEYS:
            os.environ.pop(k, None)
        os.environ.update(env)
        return fn()
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _wait_for(cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


class FakeNotifier(W.Notifier):
    def __init__(self):
        self.sent = []
        self.lock = threading.Lock()

    def notify(self, state):
        with self.lock:
            self.sent.append(state)
        return True

    def pings(self):
        with self.lock:
            return self.sent.count("WATCHDOG=1")


class FakeLoader:
    error = ""

    def load(self):
        return [{"name": "agent-9001", "host": "box-a", "cwd": "/srv/a", "launch_cmd": "run-agent"}]


class HangingRuntime(SessionRuntime):
    """Every session is alive. Once `hang` is set, the next server_running() blocks until `release` is set,
    which is what a stuck tmux call looks like to the sweep."""

    def __init__(self):
        super().__init__()
        self.hang, self.release, self.stuck = threading.Event(), threading.Event(), threading.Event()

    def server_running(self):
        if self.hang.is_set():
            self.stuck.set()
            self.release.wait(10)
        return True

    def has_session(self, name):
        return True

    def spawn(self, *a, **kw):
        raise AssertionError("nothing should be spawned")

    def kill(self, name):
        pass

    def capture_pane(self, name, lines=None):
        return ""

    def send_keys(self, name, *keys):
        pass

    def send_literal(self, name, text, enter=False):
        pass

    def pane_facts(self, name):
        return None


def test_stalled_sweep_stops_pinging():
    rt, n = HangingRuntime(), FakeNotifier()
    sup = S.Supervisor(FakeLoader(), rt, escalation=S.LogEscalation(), period=0.02, host="box-a", notifier=n)
    sup.start()
    try:
        assert _wait_for(lambda: n.pings() >= 3), "a healthy sweep loop must keep pinging"
        assert n.sent[0] == "READY=1" and n.sent.count("READY=1") == 1, n.sent[:5]
        rt.hang.set()
        assert _wait_for(rt.stuck.is_set), "the sweep never reached the hanging call"
        stalled_at = n.pings()
        time.sleep(0.3)                               # 15 periods with the sweep stuck
        assert n.pings() == stalled_at, "a hung sweep must stop the watchdog pings"
        rt.hang.clear()
        rt.release.set()
        assert _wait_for(lambda: n.pings() > stalled_at), "pings resume once the sweep returns"
        assert n.sent.count("READY=1") == 1
    finally:
        rt.release.set()
        sup.stop()
    ok("a stalled sweep stops the watchdog pings; READY=1 goes out once, after the first sweep")


class BadLoader:
    error = ""

    def load(self):
        raise RuntimeError("boom")


def test_failed_sweep_still_pings():
    n = FakeNotifier()
    sup = S.Supervisor(BadLoader(), HangingRuntime(), period=0.02, notifier=n)
    sup.start()
    try:
        assert _wait_for(lambda: n.pings() >= 3), n.sent
        assert sup._thread.is_alive()
        assert n.sent.count("READY=1") == 1, n.sent[:5]
    finally:
        sup.stop()
    ok("a sweep that raises still sends READY=1 once and WATCHDOG=1 after each sweep: the thread is alive")


def test_notifier_error_keeps_thread_alive():
    class BadNotifier(FakeNotifier):
        def notify(self, state):
            FakeNotifier.notify(self, state)
            raise OSError("notifier broke")

    n = BadNotifier()
    sup = S.Supervisor(FakeLoader(), HangingRuntime(), period=0.02, notifier=n)
    sup.start()
    try:
        assert _wait_for(lambda: len(n.sent) >= 4), n.sent
        assert sup._thread.is_alive()
        # ready() raised every time, so readiness is retried each sweep; the sweeps themselves keep going
        assert "READY=1" in n.sent
    finally:
        sup.stop()
    ok("a notifier that raises never kills the sweep thread")


def test_no_notifier_is_todays_behavior():
    sup = S.Supervisor(FakeLoader(), HangingRuntime(), period=0.02)
    sup._notify()                                     # no notifier: nothing happens, nothing raises
    st = sup.sweep(now=1)
    assert st["sessions"]["agent-9001"]["state"] == "alive"
    ok("without a notifier the supervise loop behaves exactly as before")


def test_sd_notify_datagrams():
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "notify")
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        srv.bind(path)
        srv.settimeout(2)
        try:
            n = W.SdNotify(path, watchdog_s=10.0)
            assert n.ready() is True and srv.recv(64) == b"READY=1"
            assert n.ping() is True and srv.recv(64) == b"WATCHDOG=1"
            # No watchdog for this process (no WATCHDOG_USEC, or WATCHDOG_PID names another): readiness only.
            ro = W.SdNotify(path, watchdog_s=None)
            assert ro.ping() is False
            assert ro.ready() is True and srv.recv(64) == b"READY=1"   # the ping above put nothing on the socket
            srv.setblocking(False)
            try:
                srv.recv(64)
                raise AssertionError("readiness-only notifier sent a WATCHDOG=1 datagram")
            except BlockingIOError:
                pass
            for env in ({}, {"WATCHDOG_USEC": "2000000", "WATCHDOG_PID": str(os.getpid() + 1)}):
                env = dict(env, FLEETCTL_WATCHDOG="1", NOTIFY_SOCKET=path)
                built = _with_env(env, W.from_env)
                assert built.watchdog_s is None and built.ping() is False
                try:
                    srv.recv(64)
                    raise AssertionError("WATCHDOG=1 sent without a watchdog for this process: %r" % env)
                except BlockingIOError:
                    pass
            srv.settimeout(2)
        finally:
            srv.close()
        gone = W.SdNotify(path, watchdog_s=10.0)
        assert gone.ping() is False and gone.ping() is False      # logged once, never raises
    if sys.platform.startswith("linux"):
        name = "fleetctl-test-9998-%d" % os.getpid()
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        srv.bind("\0" + name)
        srv.settimeout(2)
        try:
            assert W.SdNotify("@" + name, watchdog_s=10.0).ping() is True and srv.recv(64) == b"WATCHDOG=1"
        finally:
            srv.close()
    ok("SdNotify sends READY=1 / WATCHDOG=1 datagrams (path and @abstract), and a dead socket returns False")


def test_watchdog_from_env():
    assert _with_env({}, W.from_env) is None
    assert _with_env({"NOTIFY_SOCKET": "/run/x", "WATCHDOG_USEC": "60000000"}, W.from_env) is None  # off by default
    assert _with_env({"FLEETCTL_WATCHDOG": "1"}, W.from_env) is None                               # not under systemd
    n = _with_env({"FLEETCTL_WATCHDOG": "on", "NOTIFY_SOCKET": "/run/x", "WATCHDOG_USEC": "60000000"}, W.from_env)
    assert isinstance(n, W.SdNotify) and n.socket_path == "/run/x" and n.watchdog_s == 60.0
    mine = _with_env({"FLEETCTL_WATCHDOG": "1", "NOTIFY_SOCKET": "/run/x", "WATCHDOG_USEC": "2000000",
                      "WATCHDOG_PID": str(os.getpid())}, W.from_env)
    assert mine.watchdog_s == 2.0
    other = _with_env({"FLEETCTL_WATCHDOG": "1", "NOTIFY_SOCKET": "/run/x", "WATCHDOG_USEC": "2000000",
                       "WATCHDOG_PID": str(os.getpid() + 1)}, W.from_env)
    assert other.watchdog_s is None
    bad = _with_env({"FLEETCTL_WATCHDOG": "1", "NOTIFY_SOCKET": "/run/x", "WATCHDOG_USEC": "soon"}, W.from_env)
    assert bad.watchdog_s is None
    ok("watchdog.from_env: off unless FLEETCTL_WATCHDOG and NOTIFY_SOCKET; WATCHDOG_USEC/WATCHDOG_PID honored")


def test_supervise_from_env_wires_notifier():
    on = {"FLEETCTL_SUPERVISE": "1", "FLEETCTL_WATCHDOG": "1", "NOTIFY_SOCKET": "/run/x",
          "WATCHDOG_USEC": "30000000"}
    sup = _with_env(on, lambda: S.from_env(runtime=HangingRuntime()))
    assert isinstance(sup.notifier, W.SdNotify) and sup.notifier.watchdog_s == 30.0
    # period 30s against WatchdogSec=30s is logged as an error but still builds
    assert sup.period == 30.0
    plain = _with_env({"FLEETCTL_SUPERVISE": "1"}, lambda: S.from_env(runtime=HangingRuntime()))
    assert plain.notifier is None
    assert _with_env({"FLEETCTL_WATCHDOG": "1", "NOTIFY_SOCKET": "/run/x"},
                     lambda: S.from_env(runtime=HangingRuntime())) is None   # supervise off: nothing at all
    ok("supervise.from_env passes the watchdog notifier only when FLEETCTL_WATCHDOG is on")


def test_refuses_inside_supervised_tmux():
    with tempfile.TemporaryDirectory() as d:
        sock = os.path.join(d, "fleet")
        rt = TmuxRuntime(socket=sock)
        assert rt.hosts_current_process({}) is False
        assert rt.hosts_current_process({"TMUX": sock + ",123,0"}) is True
        assert rt.hosts_current_process({"TMUX": os.path.join(d, "other") + ",123,0"}) is False
        named = TmuxRuntime(socket="fleet")
        mine = os.path.join(d, "tmux-%d" % os.getuid(), "fleet")
        assert named.hosts_current_process({"TMUX_TMPDIR": d, "TMUX": mine + ",1,0"}) is True
        default = os.path.join(d, "tmux-%d" % os.getuid(), "default")
        assert TmuxRuntime().hosts_current_process({"TMUX_TMPDIR": d, "TMUX": default + ",1,0"}) is True
        assert named.hosts_current_process({"TMUX_TMPDIR": d, "TMUX": default + ",1,0"}) is False
        assert HangingRuntime().hosts_current_process() is False      # the ABC default
        inside = _with_env({"FLEETCTL_SUPERVISE": "1", "TMUX": sock + ",123,0"}, lambda: S.from_env(runtime=rt))
        assert inside is None
        outside = _with_env({"FLEETCTL_SUPERVISE": "1", "TMUX": os.path.join(d, "x") + ",1,0"},
                            lambda: S.from_env(runtime=rt))
        assert isinstance(outside, S.Supervisor)
    ok("the supervise loop refuses to start inside the tmux server it would supervise")


def test_refuses_with_unset_socket_inside_a_non_default_server():
    # No FLEETCTL_TMUX_SOCKET: a bare tmux would pick the $TMUX server, so that is the server supervised, and a
    # broker inside it (named or custom-path, not tmux-<uid>/default) must be refused.
    with tempfile.TemporaryDirectory() as d:
        for host in (os.path.join(d, "tmux-%d" % os.getuid(), "agents"), os.path.join(d, "custom", "fleet.sock")):
            env = {"FLEETCTL_SUPERVISE": "1", "TMUX_TMPDIR": d, "TMUX": host + ",77,0"}
            rt = TmuxRuntime()
            assert _with_env(env, rt.socket_path) == host
            assert _with_env(env, rt._base) == ["tmux", "-S", host]
            assert _with_env(env, lambda: S.from_env(runtime=rt)) is None, host
    ok("with no socket configured, a broker inside a named or custom-path tmux server is refused supervision")


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    print(f"running {len(tests)} fleetctl watchdog self-tests...")
    FAILURES = []
    for t in tests:
        try:
            t()
        except BaseException as e:   # noqa: BLE001
            FAILURES.append((t.__name__, e))
            print(f"  FAIL  {t.__name__}: {type(e).__name__}: {e}")
    if FAILURES:
        print(f"\n{len(FAILURES)} FAILED, {len(PASS)} passed")
        sys.exit(1)
    print(f"\nall {len(PASS)} fleetctl watchdog self-tests passed")

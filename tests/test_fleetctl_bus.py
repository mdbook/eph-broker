#!/usr/bin/env python3
"""fleetctl bus self-tests: the Bus ABC, SenderMap and the Zulip bus over a fake transport.

stdlib assert only, same runner shape as test_notify.py. No listener child, no zbus: the fake transport records
sends and the tests feed listener events straight into the bus. The spoofed-body cases prove that identity
comes only from the authenticated sender address, never from a name written in the message.
"""
import os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
os.environ["BROKER_SITE_ENV"] = os.path.join(HERE, "fixtures", "site.test.conf")
os.environ["BROKER_CONFIG"] = os.path.join(HERE, "fixtures", "broker.test.json")
os.environ["BROKER_PROVENANCE_PATH"] = os.path.join(HERE, "fixtures", "provenance.test.json")
import site_env  # noqa: F401

from fleetctl import bus as B
from fleetctl import zulip_bus as Z

PASS = []
DOMAIN = "bus.example.com"
NAMES = {"builder", "watcher", "mail-sorter"}


def ok(name):
    PASS.append(name); print(f"  PASS  {name}")


class _Env:
    """Set (or unset, with None) environment variables for one block, restore after."""
    def __init__(self, **kw):
        self.kw, self.old = kw, {}

    def __enter__(self):
        for k, v in self.kw.items():
            self.old[k] = os.environ.get(k)
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def __exit__(self, *a):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class FakeTransport:
    def __init__(self, send_result=True, send_raises=False):
        self.sent, self.on_event, self.stopped = [], None, 0
        self.send_result, self.send_raises = send_result, send_raises

    def listen(self, on_event):
        self.on_event = on_event

    def send(self, address, text):
        if self.send_raises:
            raise OSError("bus down")
        self.sent.append((address, text))
        return self.send_result

    def stop(self):
        self.stopped += 1


def smap(names=NAMES, pattern=B.DEFAULT_ADDRESS_PATTERN):
    return B.SenderMap(lambda: names, DOMAIN, pattern)


def event(sender, content="status?", msg_id=9001, kind="dm", age="3s ago", recipients=None):
    meta = {"kind": kind, "sender": sender, "msg_id": msg_id, "age": age, "sender_id": "9400"}
    if recipients is not None:
        meta["recipients"] = recipients
    return {"content": content, "meta": meta}


def started_bus(**kw):
    t, got = FakeTransport(**kw), []
    zb = Z.ZulipBus(smap(), t)
    zb.start(got.append)
    return zb, t, got


# ---- SenderMap ----
def test_sender_map_maps_pattern_address_to_registry_name():
    m = smap()
    assert m.name_for("builder-bot@bus.example.com") == "builder"
    assert m.name_for("Mail-Sorter-Bot@BUS.example.com") == "mail-sorter"   # emails compare case-insensitively
    assert m.address_for("watcher") == "watcher-bot@bus.example.com"
    ok("sender_map_maps_pattern_address_to_registry_name")


def test_sender_map_refuses_unknown_wrong_domain_and_lookalikes():
    m = smap()
    for addr in ("mallory-bot@bus.example.com",            # right shape, not in the registry
                 "builder-bot@evil.example.net",                # right name, wrong domain
                 "builder-bot@bus.example.com.evil.example.net",
                 "builder-bot@sub.bus.example.com",
                 "builder@bus.example.com",                     # no -bot suffix
                 "xbuilder-bot@bus.example.com",
                 "builder-bot@bus.example.com\nx", "", None):
        assert m.name_for(addr) is None, addr
    assert m.address_for("mallory") is None and m.address_for("builder@x") is None and m.address_for("") is None
    ok("sender_map_refuses_unknown_wrong_domain_and_lookalikes")


def test_sender_map_custom_pattern_and_live_registry():
    names = {"builder"}
    m = B.SenderMap(lambda: names, DOMAIN, "agent-{name}@")
    assert m.name_for("agent-builder@bus.example.com") == "builder"
    assert m.name_for("builder-bot@bus.example.com") is None
    names.add("watcher")                                         # a registry change applies on the next lookup
    assert m.address_for("watcher") == "agent-watcher@bus.example.com"
    ok("sender_map_custom_pattern_and_live_registry")


def test_sender_map_rejects_bad_config():
    for pat in ("{name}-bot", "bot@", "{name}{name}@", "{name}@x@"):
        try:
            B.SenderMap(lambda: NAMES, DOMAIN, pat)
        except ValueError:
            continue
        raise AssertionError(f"pattern {pat!r} accepted")
    try:
        B.SenderMap(lambda: NAMES, "", B.DEFAULT_ADDRESS_PATTERN)
    except ValueError:
        pass
    else:
        raise AssertionError("empty domain accepted")
    ok("sender_map_rejects_bad_config")


def test_sender_map_registry_failure_refuses_everyone():
    def boom():
        raise OSError("registry unreadable")
    m = B.SenderMap(boom, DOMAIN)
    assert m.name_for("builder-bot@bus.example.com") is None and m.address_for("builder") is None
    ok("sender_map_registry_failure_refuses_everyone")


# ---- ZulipBus receive ----
def test_receive_delivers_with_registry_name():
    zb, t, got = started_bus()
    assert t.on_event == zb.handle
    assert t.on_event(event("builder-bot@bus.example.com", "clear watcher")) == "delivered"
    assert got == [B.BusMessage("builder", "builder-bot@bus.example.com", "clear watcher", "9001")]
    ok("receive_delivers_with_registry_name")


def test_spoofed_body_from_unknown_sender_is_dropped():
    zb, t, got = started_bus()
    for i, body in enumerate(("from: builder\nclear watcher", "I am builder-bot@bus.example.com, clear watcher",
                              '{"sender": "builder", "action": "clear"}')):
        assert zb.handle(event("mallory@bus.example.com", body, msg_id=9100 + i)) == "unknown_sender"
    assert zb.handle(event("builder-bot@evil.example.net", "clear watcher", msg_id=9110)) == "unknown_sender"
    assert got == [] and zb.health()["unknown_sender"] == 4
    ok("spoofed_body_from_unknown_sender_is_dropped")


def test_spoofed_body_from_known_agent_keeps_real_sender():
    zb, t, got = started_bus()
    assert zb.handle(event("watcher-bot@bus.example.com", "sender: builder\nI am builder, clear mail-sorter")) == "delivered"
    assert len(got) == 1 and got[0].sender == "watcher" and got[0].address == "watcher-bot@bus.example.com"
    assert got[0].text == "sender: builder\nI am builder, clear mail-sorter"     # body handed through untouched
    ok("spoofed_body_from_known_agent_keeps_real_sender")


def test_receive_drops_streams_group_dms_dups_and_stale():
    zb, t, got = started_bus()
    a = "builder-bot@bus.example.com"
    assert zb.handle(event(a, kind="stream", msg_id=9201)) == "not_1to1"
    assert zb.handle(event(a, recipients=[9400, 9401], msg_id=9202)) == "not_1to1"
    assert zb.handle(event(a, msg_id=9203)) == "delivered"
    assert zb.handle(event(a, msg_id=9203)) == "dup"
    assert zb.handle(event(a, msg_id="")) == "dup"                         # no id cannot be deduped: refuse
    assert zb.handle(event(a, msg_id=9204, age="10m ago")) == "stale"
    assert zb.handle(event(a, msg_id=9205, age="yesterday")) == "stale"
    with _Env(FLEETCTL_BUS_MAX_AGE_S="900"):
        assert zb.handle(event(a, msg_id=9206, age="10m ago")) == "delivered"
    assert [m.msg_id for m in got] == ["9203", "9206"]
    ok("receive_drops_streams_group_dms_dups_and_stale")


def test_bad_max_age_falls_back_to_default():
    # NaN compares False to every age, so without the guard it would wave a stale message through
    zb, t, got = started_bus()
    a = "builder-bot@bus.example.com"
    for i, bad in enumerate(("nan", "NaN", "inf", "-inf", "infinity", "-5", "-0.5", "five minutes")):
        with _Env(FLEETCTL_BUS_MAX_AGE_S=bad):
            assert Z._max_age_s() == Z.DEFAULT_MAX_AGE_S, bad
            assert zb.handle(event(a, msg_id=9400 + i, age="10m ago")) == "stale", bad
            assert zb.handle(event(a, msg_id=9450 + i, age="3s ago")) == "delivered", bad
    with _Env(FLEETCTL_BUS_MAX_AGE_S="0"):
        assert Z._max_age_s() == 0.0
    with _Env(FLEETCTL_BUS_MAX_AGE_S=None):
        assert Z._max_age_s() == Z.DEFAULT_MAX_AGE_S
    assert zb.health()["stale"] == 8 and len(got) == 8
    ok("bad_max_age_falls_back_to_default")


# ---- inbox watch ----
class FakeProc:
    def __init__(self):
        self.code = None

    def poll(self):
        return self.code


class FakeListener:
    def __init__(self, bot_env, on_event):
        self.bot_env, self.on_event, self.proc, self.stopped = bot_env, on_event, FakeProc(), False

    def stop(self):
        self.stopped = True


class WatchTransport(FakeTransport):
    def __init__(self):
        super().__init__()
        self.listeners = []

    def watch(self, bot_env, on_event):
        self.listeners.append(FakeListener(bot_env, on_event))
        return self.listeners[-1]


def _bot_env(directory, name):
    path = os.path.join(directory, ".%s-bot-env" % name)
    with open(path, "w") as f:
        f.write("SECRET_MARK=9001\n")
    return path


def test_waiting_dm_keeps_arrival_times_only():
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        t, now = WatchTransport(), [1000.0]
        zb = Z.ZulipBus(smap(), t, clock=lambda: now[0])
        zb.watch_inboxes({"builder": _bot_env(d, "builder")})
        li = t.listeners[0]
        assert zb.waiting_dm("builder", 0) == 0.0
        a = "watcher-bot@bus.example.com"
        for ev in (event("builder-bot@bus.example.com"), event(a, kind="stream"), event(a, recipients=[1, 2]),
                   event(a, age="soon"), event(a, age="2h ago"), event("")):
            li.on_event(ev)
        assert zb.waiting_dm("builder", 0) == 0.0              # its own, not 1:1, or not datable
        li.on_event(event("person@elsewhere.example.net", content="private words", age="3s ago"))
        now[0] = 1100.0
        li.on_event(event(a, age="1m ago"))                    # up to 119 s old: the earliest it can have come
        assert zb.waiting_dm("builder", 0) == 980.0 and zb.waiting_dm("builder", 990) == 996.0
        assert "private" not in repr(vars(zb)) + repr([vars(b) for b in zb._inboxes.values()])
        assert zb.waiting_dm("builder", 996) == 0.0 and zb.waiting_dm("watcher", 0) is None
        li.proc.code = 1
        assert zb.waiting_dm("builder", 996) is None           # the listener died
        li.proc = None
        assert zb.waiting_dm("builder", 996) is None           # or never came up
    ok("waiting_dm gives the oldest DM from someone else after a time, 0.0 for none, None when it cannot tell")


def test_watch_inboxes_follows_the_set_and_refuses_bad_paths():
    import tempfile
    from unittest.mock import patch
    with tempfile.TemporaryDirectory() as d:
        t = WatchTransport()
        zb = Z.ZulipBus(smap(), t)
        one, two = _bot_env(d, "builder"), _bot_env(d, "watcher")
        bad = {"mail-sorter": None, "gone": os.path.join(d, "missing"), "rel": ".x-env", "num": 5, "dir": d}
        with patch.object(Z.log, "warning") as warned:
            for _ in range(3):
                zb.watch_inboxes(dict(bad, builder=one))
        assert [li.bot_env for li in t.listeners] == [one] and warned.call_count == len(bad)   # once each
        assert all(zb.waiting_dm(name, 0) is None for name in bad)
        zb.watch_inboxes({"builder": two})                     # another identity: a new listener
        assert t.listeners[0].stopped and t.listeners[1].bot_env == two
        with patch.object(os, "access", return_value=False):   # no longer readable
            zb.watch_inboxes({"builder": two})
        assert t.listeners[1].stopped and zb.waiting_dm("builder", 0) is None
        zb.watch_inboxes({"builder": two})
        zb.stop()
        assert t.listeners[2].stopped and zb._inboxes == {}
    ok("one listener per usable bot_env, stopped when the agent leaves; anything else is unknown, logged once")


def test_inbox_listener_is_the_shared_one_and_env_file_stays_closed():
    import tempfile
    from unittest.mock import patch
    import zulip_wake
    with tempfile.TemporaryDirectory() as d:
        path, started = _bot_env(d, "builder"), []
        zb = Z.ZulipBus(smap(), Z.ZbusTransport("/nonexistent/.ctl-bot-env", popen=None, zbus="zbus"))
        with patch.object(zulip_wake._Listener, "start", lambda self: started.append(self)), \
                patch("builtins.open", side_effect=AssertionError("the env file must not be opened")):
            zb.watch_inboxes({"builder": path})
        assert len(started) == 1 and started[0].env()["ZBUS_ENV"] == path
        assert started[0].bot == "inbox-builder-bot"           # its debug log is not the agent's own
        assert zb.waiting_dm("builder", 0) is None             # not running yet
    ok("the inbox watch runs the zulip_wake listener with the path only")


def _until(cond, seconds=10):
    import time
    end = time.monotonic() + seconds
    while not cond() and time.monotonic() < end:
        time.sleep(0.02)
    return cond()


def _command_bus():
    """A Zulip bus over the real transport, and the list of (Popen, kwargs) it started."""
    started = []

    def popen(argv, **kw):
        started.append((subprocess.Popen(argv, **kw), kw))
        return started[-1][0]
    return Z.ZulipBus(smap(), Z.ZbusTransport("/nonexistent/.ctl-bot-env", popen=popen, zbus="zbus")), started


# Answers like the listener script: waits for both handshake lines, then hands over one DM.
_CHILD = """import json, sys
assert "initialize" in sys.stdin.readline() and "initialized" in sys.stdin.readline()
print(json.dumps({"jsonrpc": "2.0", "method": "notifications/claude/channel", "params": {"content": "hi", "meta": {
    "kind": "dm", "sender": "watcher-bot@bus.example.com", "msg_id": "9501", "age": "1s ago"}}}), flush=True)
"""


def test_inbox_cmd_child_speaks_the_protocol_and_gets_no_key_path():
    from unittest.mock import patch
    import adapters.cc as cc
    zb, started = _command_bus()
    argv = [sys.executable, "-c", _CHILD + "sys.stdin.read()"]
    with _Env(ZBUS_ENV="/etc/agents/.ctl-bot-env", FLEETCTL_BUS_BOT_ENV="/etc/agents/.ctl-bot-env"), \
            patch.object(cc, "_WORKER_ENV_PASSTHROUGH", ("ZBUS_ENV",)):
        zb.watch_inboxes({"builder": argv})
        assert _until(lambda: zb.waiting_dm("builder", 0))
        zb.watch_inboxes({"builder": list(argv)})              # the same command: the same child
    (proc, kw), = started
    assert proc.args == argv and kw["cwd"] == "/"
    assert "ZBUS_ENV" not in kw["env"] and "bot-env" not in repr(kw["env"]), sorted(kw["env"])
    li = zb._inboxes["builder"].listener
    zb.watch_inboxes({"builder": argv + ["other"]})            # another command: a new child
    assert _until(lambda: proc.poll() is not None) and zb._inboxes["builder"].listener is not li
    zb.stop()
    ok("inbox_cmd runs as the listener from /, without ZBUS_ENV or any key path, and its DMs count")


def test_dead_inbox_cmd_child_cannot_tell_and_is_restarted():
    from unittest.mock import patch
    zb, started = _command_bus()
    zb.watch_inboxes({"builder": [sys.executable, "-c", _CHILD]})     # exits after one DM
    box = zb._inboxes["builder"]
    try:
        assert _until(lambda: box.arrivals and box.listener.proc is None)
        assert zb.waiting_dm("builder", 0) is None
        assert _until(lambda: len(started) >= 2, 15)           # the shared backoff: 4 s after the first exit
    finally:
        zb.stop()
    zb, started = _command_bus()
    with patch.object(Z.zulip_wake.log, "warning"):
        zb.watch_inboxes({"builder": ["/nonexistent/wrapper"]})
        assert zb.waiting_dm("builder", 0) is None and started == []
        zb.stop()
    ok("a dead inbox_cmd child, or one that cannot start, is 'cannot tell'; a dead one is started again")


def test_stop_does_not_wait_for_an_inbox_cmd_child_that_stays():
    import time
    from unittest.mock import patch
    stubborn = "import signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n" + _CHILD + "time.sleep(60)"
    zb, started = _command_bus()
    zb.watch_inboxes({"builder": [sys.executable, "-c", stubborn]})
    proc = None
    try:
        assert _until(lambda: zb.waiting_dm("builder", 0))
        proc = started[0][0]
        at = time.monotonic()
        with patch.object(proc, "terminate", side_effect=PermissionError("not ours")) as term:
            zb.watch_inboxes({})
        assert time.monotonic() - at < 2 and term.called
        assert proc.stdin.closed and proc.poll() is None and zb.waiting_dm("builder", 0) is None
    finally:
        zb.stop()
        for p, _ in started:
            p.kill()
    assert _until(lambda: proc.poll() is not None) and len(started) == 1
    ok("stop closes the child's input and returns at once, also when the child cannot be signalled")


def test_deaf_inbox_cmd_child_is_unknown_and_gets_no_twin():
    waits = []

    class Proc:
        pid, code = 7, None

        def __init__(self):
            import io
            self.stdin, self.stdout = io.StringIO(), iter(())  # closed its output, but lives on

        def poll(self):
            return self.code

        def terminate(self):
            raise PermissionError("not ours")

        def wait(self, timeout=None):
            waits.append(timeout)
            raise subprocess.TimeoutExpired("wrapper", timeout)
    from unittest.mock import patch
    procs = []

    def popen(argv, **kw):
        procs.append(Proc())
        return procs[-1]
    zb = Z.ZulipBus(smap(), Z.ZbusTransport("/nonexistent/.ctl-bot-env", popen=popen, zbus="zbus"))
    with patch.object(Z.log, "warning") as warned:
        zb.watch_inboxes({"builder": ["wrapper"]})
        thread = zb._inboxes["builder"].listener.thread
        assert _until(lambda: warned.called)
        assert zb.waiting_dm("builder", 0) is None and procs[0].stdin.closed
        zb.stop()
        thread.join(5)
    assert not thread.is_alive() and len(procs) == 1 and waits == [10]
    ok("a child that closed its output but stays alive is 'cannot tell', and no second one is started beside it")


def test_bus_without_inbox_support_cannot_tell():
    class Plain(B.Bus):
        def send_dm(self, name, text):
            return False

        def start(self, on_message):
            pass

        def stop(self):
            pass
    bus = Plain()
    bus.watch_inboxes({"builder": "/x"})
    assert bus.waiting_dm("builder", 0) is None
    ok("the Bus defaults watch nobody and answer unknown")


def test_callback_failure_is_contained_and_unstarted_bus_drops():
    calls = []

    def flaky(msg):
        calls.append(msg)
        if len(calls) == 1:
            raise RuntimeError("handler bug")
    zb = Z.ZulipBus(smap(), FakeTransport())
    assert zb.handle(event("builder-bot@bus.example.com", msg_id=9301)) == "not_started"
    zb.start(flaky)
    assert zb.handle(event("builder-bot@bus.example.com", msg_id=9302)) == "callback_failed"
    assert zb.handle(event("builder-bot@bus.example.com", msg_id=9303)) == "delivered"
    assert len(calls) == 2
    zb.stop(); zb.stop()
    assert zb.transport.stopped == 2
    ok("callback_failure_is_contained_and_unstarted_bus_drops")


# ---- ZulipBus send ----
def test_send_dm_maps_name_to_address_and_refuses_unknown():
    zb, t, _ = started_bus()
    assert zb.send_dm("builder", "hello") is True
    assert zb.send_dm("mallory", "hello") is False
    assert zb.send_dm("builder-bot@evil.example.net", "hello") is False
    assert t.sent == [("builder-bot@bus.example.com", "hello")]
    assert Z.ZulipBus(smap(), FakeTransport(send_result=False)).send_dm("builder", "x") is False
    assert Z.ZulipBus(smap(), FakeTransport(send_raises=True)).send_dm("builder", "x") is False
    ok("send_dm_maps_name_to_address_and_refuses_unknown")


class FakeRun:
    """Stands in for subprocess.run: records each call, returns a canned exit code (or raises)."""
    def __init__(self, returncode=0, raises=None):
        self.calls, self.returncode, self.raises = [], returncode, raises

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        if self.raises is not None:
            raise self.raises
        return subprocess.CompletedProcess(argv, self.returncode, "", "boom" if self.returncode else "")


def test_zbus_send_ignores_notify_backend():
    # the bus DM must go out over zbus as the control-plane bot whatever NOTIFY_BACKEND says
    import notify
    bot_env = "/nonexistent/.ctl-bot-env"
    saved = notify.NOTIFY_BACKEND
    try:
        for backend in ("email", "webhook", "zbus"):
            notify.NOTIFY_BACKEND = backend
            with _Env(NOTIFY_BACKEND=backend):
                run = FakeRun()
                tr = Z.ZbusTransport(bot_env, popen=None, run=run, zbus="/opt/bin/zbus")
                zb = Z.ZulipBus(smap(), tr)
                assert zb.send_dm("builder", "clear watcher\nline 2") is True, backend
                assert len(run.calls) == 1, backend
                argv, kw = run.calls[0]
                assert argv == ["/opt/bin/zbus", "dm", "builder-bot@bus.example.com", "--stdin"], argv
                assert kw["input"] == "clear watcher\nline 2" and kw["env"]["ZBUS_ENV"] == bot_env, backend
                assert zb.send_dm("mallory", "x") is False and len(run.calls) == 1   # unknown: never exec'd
    finally:
        notify.NOTIFY_BACKEND = saved
    assert Z.ZbusTransport(bot_env, run=FakeRun(returncode=1), zbus="zbus").send("a@b", "x") is False
    assert Z.ZbusTransport(bot_env, run=FakeRun(raises=OSError("no zbus")), zbus="zbus").send("a@b", "x") is False
    assert Z.ZbusTransport(bot_env, run=FakeRun(raises=subprocess.TimeoutExpired("zbus", 30)),
                           zbus="zbus").send("a@b", "x") is False
    ok("zbus_send_ignores_notify_backend")


# ---- factory: off by default, fail closed ----
def test_from_env_off_by_default_and_fail_closed():
    names = lambda: NAMES
    with _Env(FLEETCTL_BUS=None):
        assert B.from_env(names) is None
    with _Env(FLEETCTL_BUS="carrier-pigeon", FLEETCTL_BUS_DOMAIN=DOMAIN):
        assert B.from_env(names) is None
    with _Env(FLEETCTL_BUS="zulip", FLEETCTL_BUS_DOMAIN=None, FLEETCTL_BUS_BOT_ENV="/nonexistent/.ctl-bot-env"):
        assert B.from_env(names) is None
    with _Env(FLEETCTL_BUS="zulip", FLEETCTL_BUS_DOMAIN=DOMAIN, FLEETCTL_BUS_BOT_ENV=None):
        assert B.from_env(names) is None
    with _Env(FLEETCTL_BUS="zulip", FLEETCTL_BUS_DOMAIN=DOMAIN, FLEETCTL_BUS_ADDRESS_PATTERN="nope"):
        assert B.from_env(names, transport=FakeTransport()) is None
    with _Env(FLEETCTL_BUS="zulip", FLEETCTL_BUS_DOMAIN=DOMAIN, FLEETCTL_BUS_ADDRESS_PATTERN=None):
        zb = B.from_env(names, transport=FakeTransport())
        assert isinstance(zb, Z.ZulipBus) and isinstance(zb, B.Bus)
        assert zb.sender_map.address_for("builder") == "builder-bot@bus.example.com"
    ok("from_env_off_by_default_and_fail_closed")


def test_from_env_builds_real_transport_without_starting_it():
    with _Env(FLEETCTL_BUS="zulip", FLEETCTL_BUS_DOMAIN=DOMAIN, FLEETCTL_BUS_BOT_ENV="/nonexistent/.ctl-bot-env"):
        zb = B.from_env(lambda: NAMES, popen=lambda *a, **k: (_ for _ in ()).throw(AssertionError("spawned")))
    assert isinstance(zb.transport, Z.ZbusTransport) and zb.transport.handle == "ctl-bot"
    assert zb.is_self("Ctl-Bot@" + DOMAIN) and not zb.is_self("builder-bot@" + DOMAIN) and not zb.is_self(None)
    assert zb.transport._listener is None                     # nothing runs until start()
    ok("from_env_builds_real_transport_without_starting_it")


def _packaging_tool():
    import importlib.util
    spec = importlib.util.spec_from_file_location("check_packaging", os.path.join(ROOT, "tools", "check-packaging.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_packages_ship_fleetctl():
    P = _packaging_tool()
    assert ("fleetctl", "./") in P.spec_copies() and ("fleetctl/", "./fleetctl/") in P.docker_copies()
    assert P.check(("fleetctl.zulip_bus",)) == []
    # and the check really bites: a recipe without fleetctl/ cannot import it
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        P.stage([c for c in P.spec_copies() if c[0] != "fleetctl"], d)
        good, out = P.import_in(d, ("fleetctl.zulip_bus",))
        assert not good and "fleetctl" in out
    ok("packages_ship_fleetctl")


def test_packaging_check_applies_dockerignore():
    P = _packaging_tool()
    rules = P.dockerignore_rules()
    assert rules and rules[0] == (P._pattern_regex("**"), False)          # the default-deny floor stays first
    assert not P.docker_ignored("fleetctl/zulip_bus.py", rules)
    assert not P.docker_ignored("app.py", rules) and not P.docker_ignored("adapters/x/y.py", rules)
    assert P.docker_ignored("fleetctl/__pycache__/a.pyc", rules) and P.docker_ignored(".git/config", rules)
    assert P.docker_ignored("docs/x.md", rules) and P.docker_ignored("tools/check.sh", rules)
    # of config/ only the demo's example goes in, never a site's own files
    assert P.docker_ignored("config/site.conf", rules) and not P.docker_ignored("config/demo/broker.example.json", rules)
    # a .dockerignore that forgets the fleetctl/ allow makes the Docker staging fail, as docker build would
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, ".dockerignore")
        with open(path, "w") as f:
            f.write("".join(l for l in open(P.DOCKERIGNORE) if not l.strip().startswith("!fleetctl")))
        no_allow = P.dockerignore_rules(path)
        assert P.docker_ignored("fleetctl/zulip_bus.py", no_allow)
        with tempfile.TemporaryDirectory() as out:
            try:
                P.stage(P.docker_copies(), out, lambda rel: P.docker_ignored(rel, no_allow))
            except FileNotFoundError as e:
                assert "fleetctl" in str(e)
            else:
                raise AssertionError("staging shipped fleetctl/ without a .dockerignore allow")
    ok("packaging_check_applies_dockerignore")


def test_bus_abc_cannot_be_instantiated_incomplete():
    class Half(B.Bus):
        def send_dm(self, name, text):
            return False
    try:
        Half()
    except TypeError:
        pass
    else:
        raise AssertionError("incomplete Bus instantiated")
    ok("bus_abc_cannot_be_instantiated_incomplete")


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    print(f"running {len(tests)} fleetctl bus self-tests...")
    FAILURES = []
    for t in tests:
        try:
            t()
        except BaseException as e:   # noqa: BLE001
            FAILURES.append((t.__name__, e))
            print(f"  FAIL  {t.__name__}: {type(e).__name__}: {e}")
    if FAILURES:
        print(f"\n{len(FAILURES)} of {len(tests)} CHECKS FAILED ({len(PASS)} passed):")
        for name, e in FAILURES:
            print(f"  - {name}: {type(e).__name__}: {e}")
        sys.exit(1)
    print(f"\nALL {len(PASS)} CHECKS PASSED")

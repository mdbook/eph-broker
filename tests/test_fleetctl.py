#!/usr/bin/env python3
"""fleetctl self-tests: the standing-session registry loader (fleetctl/registry.py).

stdlib assert only, same runner shape as test_notify.py. Registry files are written to a temp dir; no network.
"""
import contextlib, json, logging, os, sys, tempfile
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from fleetctl import registry as R

PASS = []
_TMP = tempfile.TemporaryDirectory()


def ok(name):
    PASS.append(name); print(f"  PASS  {name}")


def _row(name, **kw):
    r = {"name": name, "cwd": f"/srv/agents/{name}", "launch_cmd": f"run-agent {name}"}
    r.update(kw)
    return r


def _write(rows, name="registry.json", raw=None):
    p = os.path.join(_TMP.name, name)
    with open(p, "w") as f:
        f.write(raw if raw is not None else json.dumps({"sessions": rows}))
    return p


def test_match_keeps_only_this_hosts_rows():
    p = _write([_row("alpha", host="box-a"), _row("beta", host="box-b"), _row("gamma", host="box-a",
                                                                              stood_down=True)])
    got = R.RegistryLoader(path=p, host="box-a").load()
    assert [r["name"] for r in got] == ["alpha", "gamma"], got
    assert R.RegistryLoader(path=p, host="box-b").load()[0]["name"] == "beta"
    assert R.RegistryLoader(path=p, host="box-c").load() == []
    ok("a loader returns only rows whose host equals its BROKER_HOST, in file order")


def test_rows_without_host_are_legacy_not_ours():
    p = _write([_row("legacy"), _row("alpha", host="box-a")])
    assert [r["name"] for r in R.RegistryLoader(path=p, host="box-a").load()] == ["alpha"]
    # BROKER_HOST unset: nothing is ours, not even the legacy rows (off by default)
    assert R.RegistryLoader(path=p, host="").load() == []
    ok("a row with no host is legacy and never ours; an unset host owns nothing")


def test_config_read_at_call_time():
    p = _write([_row("alpha", host="box-a")], name="env-registry.json")
    old = {k: os.environ.get(k) for k in ("BROKER_HOST", "FLEETCTL_REGISTRY_PATH")}
    try:
        for k in old:
            os.environ.pop(k, None)
        loader = R.RegistryLoader()
        assert loader.load() == [] and loader.error == ""      # unconfigured: quiet, empty
        os.environ["FLEETCTL_REGISTRY_PATH"] = p
        assert loader.load() == []                              # still no host
        os.environ["BROKER_HOST"] = " box-a "
        assert [r["name"] for r in loader.load()] == ["alpha"]
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    ok("BROKER_HOST and FLEETCTL_REGISTRY_PATH are read at call time; unset means an empty, quiet load")


def test_bad_file_first_read_is_empty():
    p = _write(None, name="bad.json", raw="{not json")
    loader = R.RegistryLoader(path=p, host="box-a")
    assert loader.load() == [] and "JSONDecodeError" in loader.error, loader.error
    missing = R.RegistryLoader(path=os.path.join(_TMP.name, "nope.json"), host="box-a")
    assert missing.load() == [] and missing.error
    ok("an unreadable or missing registry before any good read yields [] and records the error")


def test_schema_rules():
    bad = [
        ({"other": []}, "no 'sessions'"),
        ({"sessions": {}}, "not a list"),
        ([1], "not an object"),
        ([{"name": "a", "cwd": "/x"}], "launch_cmd"),
        ([_row("a", cwd="")], "cwd"),
        ([_row("a"), _row("a")], "duplicate"),
        ([_row("a", stood_down="yes")], "stood_down"),
        ([_row("a", respawn_on_mode="yes")], "respawn_on_mode"),
        ([_row("a", watch_only="yes")], "watch_only"),
        ([_row("a", watch_only=1)], "watch_only"),
        ([_row("a", watch_only=None)], "watch_only"),
        ([{"name": "a", "cwd": "/x", "watch_only": False}], "launch_cmd"),
        ([_row("a", watch_only=True, launch_cmd="")], "launch_cmd"),
        ([_row("a", stand_down_modes="min")], "stand_down_modes"),
        ([_row("a", stand_down_modes=None)], "stand_down_modes"),
        ([_row("a", stand_down_modes=["min", "off"])], "stand_down_modes"),
        ([_row("a", stand_down_modes=[["min"]])], "stand_down_modes"),
        ([_row("a", host="")], "host"),
        ([_row("a", host=7)], "host"),
        ([_row("a", harness="")], "harness"),
        ([_row("a", harness=None)], "harness"),
        ([_row("a", codex_state_dir=7)], "codex_state_dir"),
        ([_row("a", codex_socket=7)], "codex_socket"),
        ([_row("a", hermes_peer_uid=True)], "hermes_peer_uid"),
        ([_row("a", hermes_peer_uid=-1)], "hermes_peer_uid"),
        ([_row("a", codex_context_window=0)], "codex_context_window"),
        ([_row("a", env={"K": 1})], "env"),
        ([_row("a", env=["K=V"])], "env"),
    ]
    for data, want in bad:
        try:
            R.validate(data)
        except R.RegistryError as e:
            assert want in str(e), (data, str(e))
        else:
            raise AssertionError("accepted %r" % (data,))
    good = [_row("a", stood_down=False, host="box-a", env={"K": "V"}, extra={"kept": True}),
            _row("b", harness="codex", codex_state_dir="/srv/agents/b/state", codex_socket="", hermes_peer_uid=1000)]
    assert R.validate({"sessions": good}) == good and R.validate(good) == good
    ok("schema: name/cwd/launch_cmd required and unique name; stood_down bool, host string, env str->str")


def test_watch_only_needs_no_launch_cmd():
    hermes = {"harness": "hermes", "hermes_health_url": "http://127.0.0.1:1/health", "hermes_socket": "/run/a.sock"}
    for extra in ({}, {"harness": "codex", "run_as": "agent-user"}, hermes, dict(hermes, run_as="agent-user"),
                  {"harness": "claude-code", "run_as": "agent-user", "tmux_cmd": "wrap", "tmux_socket": "/run/a.sock"}):
        row = dict({"name": "a", "cwd": "/x", "watch_only": True}, **extra)
        assert R.validate([row]) == [row]
        for bad in ({k: v for k, v in row.items() if k != "watch_only"}, dict(row, watch_only=False)):
            try:
                R.validate([bad])
            except R.RegistryError as e:
                assert "launch_cmd" in str(e), e
            else:
                raise AssertionError("accepted %r" % (bad,))
    ok("watch_only: launch_cmd is optional for every harness, and still required without it")


def test_last_good_survives_bad_read():
    p = _write([_row("alpha", host="box-a")], name="flap.json")
    loader = R.RegistryLoader(path=p, host="box-a")
    assert [r["name"] for r in loader.load()] == ["alpha"]
    _write(None, name="flap.json", raw='{"sessions": [')                   # half-written
    assert [r["name"] for r in loader.load()] == ["alpha"] and loader.error
    _write([_row("alpha", host="box-a"), _row("alpha", host="box-a")], name="flap.json")   # schema failure
    assert [r["name"] for r in loader.load()] == ["alpha"] and "duplicate" in loader.error
    got = loader.load()
    got[0]["name"] = "mutated"                                              # callers get copies
    assert loader.load()[0]["name"] == "alpha"
    _write([_row("beta", host="box-a")], name="flap.json")
    assert [r["name"] for r in loader.load()] == ["beta"] and loader.error == ""
    ok("a bad read or schema failure keeps the last good set; the next good read replaces it")


def test_run_as_schema_fails_closed():
    good = _row("coder", harness="codex", run_as="agent-user", launch_cmd='/opt/spawn-codex.sh "a b.conf" --tmux')
    for account in ("agent-user", "agent-user@example.com", "first.last@ad.example.com", "first.last", "agent-user$"):
        row = dict(good, run_as=account)
        assert R.validate([row]) == [row]
    for fields in ({"run_as": None}, {"run_as": ""}, {"run_as": 1000}, {"run_as": "-root"},
                   {"run_as": "user;id"}, {"run_as": "user name"}, {"run_as": "123"},
                   {"run_as": "user@"}, {"run_as": "@example.com"}, {"run_as": "user@-x"},
                   {"run_as": "user@a b"}, {"run_as": "user@x;id"}, {"run_as": "-root@x"},
                   {"harness": "claude-code"}, {"harness": "hermes"},
                   {"launch_cmd": "'broken"}, {"launch_cmd": "''"}, {"launch_cmd": "--help"},
                   {"launch_cmd": "a\0b"}):
        try:
            R.validate([dict(good, **fields)])
        except R.RegistryError as e:
            assert "run_as" in str(e)
        else:
            raise AssertionError("accepted %r" % fields)
    claude = dict(good, harness="claude-code", tmux_socket="/run/fleet/a.sock",
                  tmux_cmd="sudo -n -u agent-user /opt/fleetctl-tmux")
    assert R.validate([claude]) == [claude]
    for fields in ({"tmux_socket": "agents"}, {"tmux_cmd": ""}, {"launch_cmd": "--help"}, {"harness": "hermes"}):
        try:
            R.validate([dict(claude, **fields)])
        except R.RegistryError:
            pass
        else:
            raise AssertionError("accepted %r" % fields)
    legacy = _row("legacy", run_as="agent-user")
    try:
        R.validate([legacy])
    except R.RegistryError:
        pass
    else:
        raise AssertionError("run_as without an explicit harness accepted")
    ok("run_as requires an account name, a supported harness and parseable launch argv")


def test_hermes_schema_fails_closed():
    good = _row("gateway", harness="hermes", launch_cmd="start-gateway agent-9001",
                hermes_health_url="http://127.0.0.1:8700/health", hermes_socket="/run/gateway/control.sock")
    for fields in ({}, {"run_as": "agent-user"}, {"hermes_home": "/srv/gateway", "hermes_context_window": 200000},
                   {"hermes_peer_uid": 1201}, {"hermes_health_url": "https://[::1]:8700/health?full=1"}):
        row = dict(good, **fields)
        assert R.validate([row]) == [row], fields
    bad = [("hermes_health_url", v) for v in (None, "", 7, "ftp://box-a/health", "/health", "http://", "http://a:x/",
                                              "http://a:99999/", "http://a/he alth", "http://a/\n",
                                              "http://user:pw@a/")]
    bad += [(key, v) for key in ("hermes_socket", "hermes_home") for v in (None, "", 7, "run/a.sock", "/run/a\0")]
    bad += [("hermes_context_window", v) for v in (None, 0, -1, True, "200000", 1.5)]
    bad += [("launch_cmd", v) for v in ("'broken", "''", "--help", "a\0b")]
    for key, value in bad:
        try:
            R.validate([dict(good, **{key: value})])
        except R.RegistryError as e:
            assert key in str(e), (key, value, str(e))
        else:
            raise AssertionError("accepted %s=%r" % (key, value))
    for key in ("hermes_health_url", "hermes_socket"):
        try:
            R.validate([{k: v for k, v in good.items() if k != key}])
        except R.RegistryError as e:
            assert key in str(e)
        else:
            raise AssertionError("accepted a hermes row without " + key)
    ok("a hermes row needs a health URL, an absolute socket and an argv launch_cmd; its optional fields are checked")


def test_per_row_tmux_schema_fails_closed():
    for fields in ({"tmux_socket": "agents"}, {"tmux_socket": "/run/fleet/agent-a.sock"},
                   {"tmux_socket": "/run/fleet/agent-a.sock",
                    "tmux_cmd": 'sudo -n -u agent-a "/usr/local/libexec/fleetctl tmux"'}):
        row = _row("agent-a", **fields)
        assert R.validate([row]) == [row], fields
    for fields in ({"tmux_socket": ""}, {"tmux_socket": None}, {"tmux_socket": 3}, {"tmux_socket": "run/a.sock"},
                   {"tmux_socket": "/run/a\0.sock"},
                   {"tmux_cmd": "sudo -n -u a /w"},                                  # no socket
                   {"tmux_socket": "agents", "tmux_cmd": "sudo -n -u a /w"},         # socket not a path
                   {"tmux_socket": "/run/a.sock", "tmux_cmd": ""},
                   {"tmux_socket": "/run/a.sock", "tmux_cmd": "'broken"},
                   {"tmux_socket": "/run/a.sock", "tmux_cmd": "-n sudo"},
                   {"tmux_socket": "/run/a.sock", "tmux_cmd": ["sudo"]}):
        try:
            R.validate([_row("agent-a", **fields)])
        except R.RegistryError as e:
            assert "tmux_" in str(e), e
        else:
            raise AssertionError("accepted %r" % fields)
    ok("tmux_socket is a name or absolute path; tmux_cmd is argv and needs an absolute tmux_socket")


def test_inbox_cmd_schema_fails_closed():
    row = _row("agent-a", inbox_cmd="sudo -n -u agent-a /usr/local/libexec/inbox-listener")
    assert R.validate([row]) == [row]                              # no bot_env needed
    for bad in ("", "  ", "'broken", "-n sudo", "sudo a\0b", ["sudo"], None, 3):
        try:
            R.validate([_row("agent-a", inbox_cmd=bad)])
        except R.RegistryError as e:
            assert "inbox_cmd" in str(e), e
        else:
            raise AssertionError("accepted %r" % (bad,))
    ok("inbox_cmd is an argv string and needs no bot_env; anything else fails the read")


def test_tree_cmd_schema_fails_closed():
    row = _row("agent-a", tree_cmd="sudo -n -u agent-a '/usr/local/libexec/tree check'")
    assert R.validate([row]) == [row]
    for bad in ("", "  ", "'broken", "-n sudo", "sudo a\0b", ["sudo"], None, 3):
        try:
            R.validate([_row("agent-a", tree_cmd=bad)])
        except R.RegistryError as e:
            assert "tree_cmd" in str(e), e
        else:
            raise AssertionError("accepted %r" % (bad,))
    ok("tree_cmd is an argv string; anything else fails the read")


def test_inflight_cmd_schema_fails_closed():
    row = _row("agent-a", inflight_cmd="sudo -n -u agent-a '/usr/local/libexec/inflight check'")
    assert R.validate([row]) == [row]
    for bad in ("", "  ", "'broken", "-n sudo", "sudo a\0b", ["sudo"], None, 3):
        try:
            R.validate([_row("agent-a", inflight_cmd=bad)])
        except R.RegistryError as e:
            assert "inflight_cmd" in str(e), e
        else:
            raise AssertionError("accepted %r" % (bad,))
    ok("inflight_cmd is an argv string; anything else fails the read")


def test_restart_cmd_schema_fails_closed():
    row = _row("agent-a", restart_cmd="sudo -n systemctl restart 'agent a'")
    assert R.validate([row]) == [row]
    for bad in ("", "'broken", "-n sudo", ["sudo"], None):
        try:
            R.validate([_row("agent-a", restart_cmd=bad)])
        except R.RegistryError as e:
            assert "restart_cmd" in str(e), e
        else:
            raise AssertionError("accepted %r" % (bad,))
    ok("restart_cmd is an argv string; anything else fails the read")


def test_last_good_never_crosses_host_or_path():
    a = _write([_row("alpha", host="box-a"), _row("beta", host="box-b")], name="key-a.json")
    b = _write([_row("gamma", host="box-a")], name="key-b.json")
    bad = _write(None, name="key-bad.json", raw='{"sessions": [')
    old = {k: os.environ.get(k) for k in ("BROKER_HOST", "FLEETCTL_REGISTRY_PATH")}
    try:
        os.environ["FLEETCTL_REGISTRY_PATH"], os.environ["BROKER_HOST"] = a, "box-a"
        loader = R.RegistryLoader()
        assert [r["name"] for r in loader.load()] == ["alpha"]
        # host change, then a bad read: box-a's rows must not come back under box-b
        os.environ["BROKER_HOST"] = "box-b"
        os.environ["FLEETCTL_REGISTRY_PATH"] = bad
        assert loader.load() == [] and loader.error
        # a good read under box-b caches box-b rows only
        os.environ["FLEETCTL_REGISTRY_PATH"] = a
        assert [r["name"] for r in loader.load()] == ["beta"]
        # path change (same host): the new path's rows; it goes bad and its own last good still applies
        os.environ["BROKER_HOST"] = "box-a"
        os.environ["FLEETCTL_REGISTRY_PATH"] = b
        assert [r["name"] for r in loader.load()] == ["gamma"]
        _write(None, name="key-b.json", raw="{not json")
        assert [r["name"] for r in loader.load()] == ["gamma"]
        # another path that reads bad: the cached rows belong to key-b.json, so nothing comes back
        os.environ["FLEETCTL_REGISTRY_PATH"] = bad
        assert loader.load() == [], "rows from another path must never be returned"
        # disable then re-enable at the same path/host: the pre-disable set is gone, so a bad read is empty
        os.environ["FLEETCTL_REGISTRY_PATH"] = a
        assert [r["name"] for r in loader.load()] == ["alpha"]
        os.environ.pop("BROKER_HOST")
        assert loader.load() == [] and loader.error == ""
        os.environ["BROKER_HOST"] = "box-a"
        _write(None, name="key-a.json", raw="{not json")
        assert loader.load() == [] and loader.error
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    ok("last good is keyed by (path, host): a host or path change then a bad read yields [], and a "
       "disable/re-enable never revives rows from before the disable")


def test_live_elsewhere_predicate():
    assert R.live_elsewhere(_row("a", host="box-b"), "box-a")
    assert R.live_elsewhere(_row("a", host="box-b"), "")
    assert not R.live_elsewhere(_row("a", host="box-b", stood_down=True), "box-a")
    assert not R.live_elsewhere(_row("a", host="box-a"), "box-a")
    assert not R.live_elsewhere(_row("a"), "box-a") and not R.live_elsewhere("junk", "box-a")
    ok("live_elsewhere: a hosted, not stood-down row on another host; legacy rows claim nothing")


@contextlib.contextmanager
def _mode(registry, text, keys=""):
    """A mode file holding `text`, configured with `registry` on box-a. Yields (set the file's text, or None to remove
    it; the lines fleetctl.registry logs)."""
    path = os.path.join(_TMP.name, "mode.md")

    def set_mode(new):
        if new is None:
            os.remove(path)
            return
        with open(path, "w") as f:
            f.write(new)

    lines = []
    handler = logging.Handler()
    handler.emit = lambda r: lines.append(r.getMessage())
    level = R.log.level
    set_mode(text)
    R.log.addHandler(handler)
    R.log.setLevel(logging.INFO)
    try:
        with mock.patch.dict(os.environ, {"FLEETCTL_MODE_PATH": path, "FLEETCTL_MODE_KEYS": keys,
                                          "FLEETCTL_REGISTRY_PATH": registry, "BROKER_HOST": "box-a"}):
            yield set_mode, lines
    finally:
        R.log.removeHandler(handler)
        R.log.setLevel(level)


def _down(loader):
    return [r["name"] for r in loader.load() if r.get("stood_down") is True]


def test_mode_stands_rows_down_and_back():
    p = _write([_row("alpha", host="box-a", stand_down_modes=["min", "zero"]), _row("beta", host="box-a"),
                _row("retired", host="box-a", stood_down=True, stand_down_modes=["min"])], name="mode-a.json")
    with open(p) as f:
        before = f.read()
    with _mode(p, "FLEET_MODE: lean\n") as (set_mode, lines):
        loader, other = R.RegistryLoader(), R.RegistryLoader()      # each fleetctl part has its own
        assert _down(loader) == ["retired"] and lines == []
        for mode in ("min", "zero", "min"):
            set_mode("FLEET_MODE: %s\n" % mode)
            assert _down(loader) == _down(other) == ["alpha", "retired"], mode
        assert len(lines) == 1 and "alpha is stood down by the mode (min)" in lines[0], lines
        assert R.named_row("alpha")["name"] == "alpha"              # operator attach still finds it
        with open(p) as f:
            assert f.read() == before
        _write(None, name="mode-a.json", raw="{not json")           # the last good set follows the mode too
        assert _down(loader) == ["alpha", "retired"] and loader.error
        set_mode("FLEET_MODE: normal\n")
        assert _down(loader) == _down(other) == ["retired"] and loader.error
        changes = [line for line in lines if "by the mode" in line]     # the rest are the failed registry reads
        assert len(changes) == 2 and "alpha is no longer stood down" in changes[1], lines
    ok("a listed mode stands a row down and leaving it undoes that, logged once each; the file is never changed")


def test_mode_uses_the_axis_of_the_rows_harness():
    both = {"host": "box-a", "stand_down_modes": ["zero"]}
    p = _write([_row("alpha", **both), _row("coder", harness="codex", **both)], name="mode-b.json")
    with _mode(p, "FLEET_MODE: normal\nCODEX_MODE: zero\n", keys="codex=CODEX_MODE") as (set_mode, _):
        loader = R.RegistryLoader()
        assert _down(loader) == ["coder"]
        set_mode("FLEET_MODE: zero\nCODEX_MODE: high\n")
        assert _down(loader) == ["alpha"]
    ok("each row follows the mode axis of its own harness")


def test_unreadable_mode_stands_nobody_down():
    p = _write([_row("alpha", host="box-a", stand_down_modes=["normal", "zero"])], name="mode-c.json")
    with _mode(p, "FLEET_MODE: zero\n") as (set_mode, _):
        loader = R.RegistryLoader()
        assert _down(loader) == ["alpha"]
        for text in ("no mode here\n", "FLEET_MODE: zero until Monday\n", "FLEET_MODE: zero\nFLEET_MODE: min\n", None):
            if text is not None:
                set_mode("FLEET_MODE: normal\n")
                assert _down(loader) == ["alpha"]                   # a real `normal` counts
            set_mode(text)
            assert _down(loader) == [], text                        # the fallback `normal` does not
        set_mode("FLEET_MODE: zero\nFLEET_MODE: zero until Monday\n")
        assert _down(loader) == ["alpha"]                           # told, with a warning
    ok("a mode that cannot be told stands nobody down, also a row that lists normal")


def test_stand_down_modes_without_a_mode_source():
    p = _write([_row("alpha", host="box-a", stand_down_modes=["normal", "zero"])], name="mode-d.json")
    with mock.patch.dict(os.environ, {"FLEETCTL_MODE_PATH": ""}):
        assert _down(R.RegistryLoader(path=p, host="box-a")) == []
    ok("without FLEETCTL_MODE_PATH the key changes nothing")


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    print(f"running {len(tests)} fleetctl self-tests...")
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

#!/usr/bin/env python3
"""fleetctl self-tests: the supervise loop (fleetctl/supervise.py).

stdlib assert only, same runner shape as test_fleetctl.py. A fake SessionRuntime and a fake registry loader
drive sweep(now=...) directly, so no thread, clock or tmux is needed. The one real-tmux case runs on a throwaway
socket in a temp dir and skips (passes) on a host without tmux.
"""
import json, logging, os, shlex, shutil, sys, tempfile, threading, time
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(HERE, "fixtures"))
# The suite's own made-up settings and roster, never the deployment's: a fresh checkout has none
for _k, _f in (("BROKER_SITE_ENV", "site.test.conf"), ("BROKER_CONFIG", "broker.test.json"),
               ("BROKER_PROVENANCE_PATH", "provenance.test.json")):
    os.environ[_k] = os.path.join(HERE, "fixtures", _f)

from fleetctl import supervise as S
from fleetctl import bus as B
from fleetctl.runtime import PaneFacts, ServerNotRunning, SessionError, SessionRuntime
from fleetctl.tmux import TmuxRuntime
from codex_socket import CodexSocket
from hermes_health import GOOD, HealthServer, http_reply, refused_url

PASS = []
_TMP = tempfile.TemporaryDirectory()
_ENV_KEYS = ("FLEETCTL_SUPERVISE", "FLEETCTL_SUPERVISE_PERIOD_S", "FLEETCTL_SUPERVISE_BACKOFF_S",
             "FLEETCTL_SUPERVISE_BACKOFF_MAX_S", "FLEETCTL_SUPERVISE_ESCALATE_AFTER",
             "FLEETCTL_SUPERVISE_STATUS_PATH", "FLEETCTL_SUPERVISE_ESCALATE_TO", "FLEETCTL_REGISTRY_PATH",
             "FLEETCTL_SUPERVISE_DIALOG_PAGE_S", "FLEETCTL_PANE_CLASSIFIER",
             "FLEETCTL_SUPERVISE_STALL_S", "FLEETCTL_SUPERVISE_STALL_RESTART", "FLEETCTL_SUPERVISE_AUTOMODE_S",
             "FLEETCTL_SUPERVISE_READY_S", "FLEETCTL_SUPERVISE_REAP_DEAD",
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


def test_alive_session_reports_pane_state_from_the_classifier():
    """The sweep's one pane read gives the dashboard dialog / unsent text (fleetctl/panes.py)."""
    from fleetctl.panes import ClaudeCodeClassifier
    panes_dir = os.path.join(HERE, "fixtures", "panes", "claude-code")
    screens = {n: open(os.path.join(panes_dir, f), encoding="utf-8").read() for n, f in (
        ("ask", "dialog-permission.txt"), ("typed", "unsent-ruled.txt"), ("work", "busy-ruled.txt"))}

    class Panes(FakeRuntime):
        def capture_styled(self, name):
            if name == "boom":
                raise RuntimeError("tmux went away")
            return screens.get(name)

    names = ["ask", "typed", "work", "blank", "boom", "cdx", "gone"]
    rt = Panes(alive=set(names) - {"gone"})
    rows = [_row(n) for n in names[:5]] + [_row("cdx", harness="codex"), _row("gone")]
    st = _sup(rows, rt, classifier=ClaudeCodeClassifier()).sweep(now=1000)["sessions"]
    got = {n: st[n].get("pane_state") for n in names}
    assert got == {"ask": "dialog", "typed": "unsent", "work": "busy", "blank": None, "boom": None, "cdx": None,
                   "gone": None}, got
    assert st["boom"]["state"] == "alive" and st["gone"]["state"] == "spawned"
    st = _sup(rows, Panes(alive=set(names))).sweep(now=1000)["sessions"]
    assert all("pane_state" not in v for v in st.values()), st
    ok("an alive session of the classifier's harness gets pane_state; others, dead ones and failed reads do not")


PRIVATE = "guest-private-9001"        # stands for what a pane may show; must never reach a page, log or status


class ScreenRuntime(FakeRuntime):
    """Panes are scripted by name: a state from _SCREENS, None (unreadable), or a callable run on the read thread.
    `rows_served` is what for_row() routed; a row with its own socket gets its own runtime."""

    _SCREENS = {"dialog": PRIVATE + "\n Do you want to proceed?\n ❯ 1. Yes\n   2. No\n\n Esc to cancel\n",
                "idle": PRIVATE + "\n" + "─" * 40 + "\n❯ \n" + "─" * 40 + "\n",
                "unknown": PRIVATE + " $ \n"}

    def __init__(self, panes, own=None, **kw):
        super().__init__(alive=set(panes), **kw)
        self.panes, self.own, self.reads = panes, own or {}, []

    def for_row(self, row):
        return self.own.get(row.get("tmux_socket"), self)

    def capture_styled(self, name):
        self.reads.append(name)
        screen = self.panes[name]
        return screen() if callable(screen) else self._SCREENS.get(screen)


def _dialog_sup(rows, rt, sink, **kw):
    from fleetctl.panes import ClaudeCodeClassifier
    return _sup(rows, rt, sink, classifier=ClaudeCodeClassifier(), **kw)


def _play(states, sink=None, step=30, **kw):
    """Sweep one agent through `states`, `step` seconds apart. Returns (sink, the sweep times that paged)."""
    sink, rt, paged = sink or FakeSink(), ScreenRuntime({"helper-b": None}), []
    sup = _dialog_sup([_row("helper-b")], rt, sink, **kw)
    for i, state in enumerate(states):
        rt.panes["helper-b"] = state
        before = len(sink.sent)
        sup.sweep(now=1000 + i * step)
        paged += [i * step] * (len(sink.sent) - before)
    return sink, paged


def test_dashboard_reads_the_status_file():
    """The file a real sweep writes gives the Fleet tab its flags and working dots (dash.supervisor_flags)."""
    import dash

    class Runtime(ScreenRuntime):
        _SCREENS = dict(ScreenRuntime._SCREENS, **StallRuntime._END)

        def session_state(self, name):
            return None                                         # only the run_as row is asked this way

    path = os.path.join(_TMP.name, "dash-status.json")
    rt = Runtime({"idler": "idle", "worker": "busy", "asker": "dialog", "typer": "unsent", "blank": None})
    rt.die, rt.fail = {"crasher"}, {"refused"}
    names = ("idler", "worker", "asker", "typer", "blank", "crasher", "refused", "bad.name")
    rows = [_row(n) for n in names] + [_row("benched", stood_down=True), _row("silent", run_as="agent-user")]
    sup = _dialog_sup(rows, rt, FakeSink(), status_path=path)

    def flags_at(now, age=0):
        states = {n: s["state"] for n, s in sup.sweep(now=now)["sessions"].items()}
        return states, dash.supervisor_flags(path, now + age)

    pane = {"t": "Needs you at the pane", "sev": "warn"}
    cannot = [{"t": "supervisor can't start the session", "sev": "bad"}]
    steady = {"asker": [dict(pane, pane="dialog")], "typer": [dict(pane, pane="unsent")], "bad.name": cannot,
              "silent": [{"t": "health probe unanswered", "sev": "warn"}]}
    retry = lambda n: [{"t": "resurrecting, attempt %d" % n, "sev": "warn"}]
    dots = {"idler": (False, None), "worker": (True, None)}

    states, (flags, meta, live) = flags_at(1000, age=30)
    assert states == {"idler": "alive", "worker": "alive", "asker": "alive", "typer": "alive", "blank": "alive",
                      "crasher": "spawned", "refused": "spawn_failed", "bad.name": "error", "benched": "stood_down",
                      "silent": "unknown"}, states
    assert meta == {"age": 30, "stale": False, "tmux_server_up": True}, meta
    assert flags == dict(steady, crasher=retry(1), refused=cannot), flags
    assert live == dots, live
    states, (flags, _, live) = flags_at(1005)
    assert states["crasher"] == states["refused"] == "backoff", states
    assert flags == dict(steady, crasher=retry(1), refused=retry(1)) and live == dots, flags
    states, (flags, meta, _) = flags_at(1010)
    assert states["crasher"] == "spawned" and flags["crasher"] == retry(2), flags
    with open(path) as f:
        written = f.read()
    assert "fake: spawn of refused" in written and "fake:" not in repr((flags, meta))       # last_error stays there

    assert dash.supervisor_flags(path, 1010 + 181) == ({}, {"age": 181, "stale": True, "tmux_server_up": True}, {})
    rt.server = False
    states, (flags, meta, live) = flags_at(1020)
    assert states["idler"] == "unchecked" and meta["tmux_server_up"] is False, (states, meta)
    assert set(flags) == {"silent"} and live == {}, (flags, live)
    for broken in (written[:-20], "[]", '{"updated_at": 1020, "sessions": []}'):
        with open(path, "w") as f:
            f.write(broken)
        flags, meta, live = dash.supervisor_flags(path, 1020)
        assert flags == {} and live == {} and "error" in meta, (broken[-20:], meta)
    with open(path, "w") as f:
        json.dump({"updated_at": 1020, "server": "not_used", "sessions": {
            "a": {"state": "backoff", "attempts": 0}, "b": {"state": ["alive"]}, "c": "x", "d": {"state": "new"},
            "e": {"state": "alive", "pane_state": "idle", "busy": True}, "f": {"state": "starting", "attempts": 1}}}, f)
    assert dash.supervisor_flags(path, 1020) == (
        {"f": retry(1)}, {"age": 0, "stale": False, "tmux_server_up": None}, {"e": (True, None)})
    ok("dashboard: flags and working dots from the status file for every state; none from a stale or broken one")


def test_stuck_dialog_pages_once_per_episode():
    d, i = "dialog", "idle"
    assert _play([d] * 6 + [i] * 3)[1] == []                    # 150 s of dialog: under the limit
    sink, paged = _play([d] * 40)
    assert paged == [180], paged
    assert sink.sent == [("dialog:helper-b", "PROMPT stuck: helper-b (3 min)")], sink.sent
    assert _play([d] * 7 + [i] + [d] * 7)[1] == [180, 420]      # two episodes, the second timed from its own start
    assert _play([d] * 4 + [i] + [d] * 4)[1] == []              # a real answer in between restarts the clock
    ok("a dialog pages once when it reaches the limit; a shorter one never; an answered one starts a new episode")


def test_unknown_reading_keeps_the_episode_without_counting():
    d, u = "dialog", "unknown"
    for gap in (u, None):                                       # not recognized, or not readable at all
        assert _play([d] * 4 + [gap] * 10 + [d] * 4)[1] == [480], gap    # 120 s, 300 s not counted, 60 s more
        assert _play([d] * 7 + [gap] * 3 + [d] * 7)[1] == [180], gap     # still the episode already paged
        assert _play([gap] * 20)[1] == [], gap
    ok("an unknown or failed reading neither ends an episode nor counts toward its time")


def test_dead_session_ends_the_episode():
    sink, rt = FakeSink(), ScreenRuntime({"helper-b": "dialog"})
    sup = _dialog_sup([_row("helper-b")], rt, sink, dialog_page_s=30)
    sup.sweep(now=1000); sup.sweep(now=1030)
    rt.alive.clear()
    assert sup.sweep(now=1060)["sessions"]["helper-b"]["state"] == "spawned"
    sup.sweep(now=1090); sup.sweep(now=1120)
    assert [s for s, _ in sink.sent] == ["dialog:helper-b"] * 2, sink.sent
    sup.loader.rows = []
    sup.sweep(now=1150)
    assert not sup._dialogs and "dialog:helper-b" not in sup._sent
    ok("a session that died or left the registry ends its episode")


def test_failed_dialog_page_is_retried_and_zero_is_off():
    class Flaky(FakeSink):
        def escalate(self, text, subject):
            super().escalate(text, subject)
            if len(self.sent) == 1:
                raise RuntimeError("bus down")
            return len(self.sent) > 2

    sink, paged = _play(["dialog"] * 60, sink=Flaky())
    retry = S.ESCALATE_RETRY_S
    assert paged == [180, 180 + retry, 180 + 2 * retry], paged
    assert sink.sent[-1][1] == "PROMPT stuck: helper-b (13 min)", sink.sent
    assert _play(["dialog"] * 60, dialog_page_s=0)[1] == []
    ok("a page that fails or raises is tried again until one gets through; 0 turns the page off")


def test_run_as_pane_is_read_on_its_own_server_and_paged():
    helper = _row("helper", harness="claude-code", run_as="agent-helper", tmux_cmd="sudo -n -u agent-helper wrap",
                  tmux_socket="/run/helper.sock")
    coder = _row("coder", harness="codex", run_as="agent-coder")
    own, sink = ScreenRuntime({"helper": "dialog"}), FakeSink()
    rt = ScreenRuntime({"helper-b": "idle", "coder": "dialog"}, own={"/run/helper.sock": own})
    sup = _dialog_sup([helper, coder, _row("helper-b")], rt, sink)
    with patch.object(S.codex, "alive", return_value=True):
        for t in range(1000, 1241, 30):
            st = sup.sweep(now=t)["sessions"]
    assert st["helper"]["pane_state"] == "dialog" and st["helper-b"]["pane_state"] == "idle"
    assert "pane_state" not in st["coder"]
    assert set(own.reads) == {"helper"} and set(rt.reads) == {"helper-b"}, (own.reads, rt.reads)
    assert sink.sent == [("dialog:helper", "PROMPT stuck: helper (3 min)")], sink.sent
    ok("a run_as Claude Code row is read through its own runtime and paged; a Codex row's pane is never read")


def test_bad_pane_reads_do_not_hold_up_the_sweep():
    release = threading.Event()

    def boom():
        raise RuntimeError(PRIVATE)

    def hang():
        release.wait(30)
        return ScreenRuntime._SCREENS["idle"]

    rt = ScreenRuntime({"boom": boom, "hang": hang, "helper-b": "dialog"})
    sink = FakeSink()
    sup = _dialog_sup([_row(n) for n in ("boom", "hang", "helper-b")] + [_row("gone")], rt, sink)
    try:
        with patch.object(S, "PANE_WAIT_S", 0.3):
            began = time.monotonic()
            st = sup.sweep(now=1000)["sessions"]
            first = time.monotonic() - began
            for t in range(1030, 1241, 30):
                sup.sweep(now=t)
            assert time.monotonic() - began < 10 and first < 5, "a hung read must not block the sweep"
        assert st["helper-b"]["pane_state"] == "dialog" and st["gone"]["state"] == "spawned"
        assert all(st[n]["state"] == "alive" and "pane_state" not in st[n] for n in ("boom", "hang")), st
        assert rt.reads.count("hang") == 1, "a hung read must not pile up threads"
        assert [s for s, _ in sink.sent] == ["dialog:helper-b"], sink.sent
        read = sup._reads["hang"]
        release.set()
        assert read.done.wait(10)
        st = sup.sweep(now=1270)["sessions"]
        assert rt.reads.count("hang") == 2 and st["hang"]["pane_state"] == "idle"    # recovered, on a fresh read
    finally:
        release.set()
    ok("a pane read that raises or hangs costs only its own agent, and a hung one is not stacked")


def test_late_pane_read_counts_for_the_next_sweep():
    release = threading.Event()

    def slow():
        release.wait(30)
        return ScreenRuntime._SCREENS["dialog"]

    rt = ScreenRuntime({"helper-b": slow})
    sup = _dialog_sup([_row("helper-b")], rt, FakeSink())
    try:
        with patch.object(S, "PANE_WAIT_S", 0.05):
            assert "pane_state" not in sup.sweep(now=1000)["sessions"]["helper-b"]
            read = sup._reads["helper-b"]
            release.set()
            assert read.done.wait(10)
            assert sup.sweep(now=1030)["sessions"]["helper-b"]["pane_state"] == "dialog"
        assert rt.reads == ["helper-b"]
    finally:
        release.set()
    ok("a read that finishes between two sweeps is the next sweep's reading")


def test_no_pane_text_in_pages_logs_or_status():
    def boom():
        raise RuntimeError(PRIVATE)

    lines = []
    handler = logging.Handler()
    handler.emit = lambda record: lines.append(logging.Formatter().format(record))
    root, status = logging.getLogger("eph-broker"), os.path.join(_TMP.name, "dialog-status.json")
    level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        rt = ScreenRuntime({"helper-b": "dialog", "boom": boom, "odd": "unknown"})
        sink = FakeSink(result=False)
        sup = _dialog_sup([_row(n) for n in rt.panes], rt, sink, status_path=status)
        logged = _dialog_sup([_row("helper-b")], rt, S.LogEscalation())
        for t in range(1000, 1241, 30):
            sup.sweep(now=t)
            logged.sweep(now=t)
    finally:
        root.removeHandler(handler)
        root.setLevel(level)
    with open(status) as f:
        out = "\n".join(lines) + repr(sink.sent) + f.read()
    assert "PROMPT stuck: helper-b (3 min)" in "\n".join(lines) and sink.sent and "boom's pane failed" in out
    assert PRIVATE not in out and "proceed" not in out, out
    ok("pages, logs and the status file carry the name and duration, never pane text")


# ---- stalled sessions ----
class InboxBus:
    """The two inbox calls of a Bus. `dms` are arrival times by name; a name in `blind` cannot be told."""

    def __init__(self):
        self.dms, self.blind, self.watched = {}, set(), None

    def watch_inboxes(self, inboxes):
        self.watched = dict(inboxes)

    def waiting_dm(self, name, since):
        if name in self.blind or name not in self.watched:
            return None
        return min((t for t in self.dms.get(name, ()) if t > since), default=0.0)


class StallRuntime(ScreenRuntime):
    """ScreenRuntime whose transcript text is scripted too (`said`), and whose sessions can be ended."""

    _END = {"idle": "─" * 40 + "\n❯ \n" + "─" * 40 + "\n",
            "busy": "✻ Pondering… (3s · esc to interrupt)\n" + "─" * 40 + "\n❯ \n" + "─" * 40 + "\n",
            "unsent": "─" * 40 + "\n❯ half a thought\n" + "─" * 40 + "\n"}

    def __init__(self, panes, own=None, sessions=5, **kw):
        super().__init__(panes, own, **kw)
        self.said, self.kills, self.sessions, self.kill_works = {}, [], sessions, True

    def capture_styled(self, name):
        state = self.panes[name]
        if state not in self._END:
            return super().capture_styled(name)
        self.reads.append(name)
        return "%s %s\n%s" % (PRIVATE, self.said.get(name, ""), self._END[state])

    def session_count(self):
        return self.sessions

    def kill(self, name):
        self.kills.append(name)
        if self.kill_works:
            self.alive.discard(name)
        return self.kill_works


class Stall:
    """One agent, `helper-b`, swept every 30 s from t=1000 with a 600 s limit."""

    def __init__(self, sink=None, row=None, rt=None, **kw):
        self.rt, self.sink, self.bus, self.t = rt or StallRuntime({"helper-b": "idle"}), sink or FakeSink(), InboxBus(), 970
        self.sup = _dialog_sup([row or _row("helper-b")], self.rt, self.sink, stall_s=600, bus=self.bus,
                               dialog_page_s=0, **kw)

    def run(self, seconds):
        for _ in range(seconds // 30):
            self.t += 30
            self.sup.sweep(now=self.t)
        return self.texts()

    def dm(self):
        self.bus.dms.setdefault("helper-b", []).append(self.t + 5)

    def say(self, text):
        self.rt.said["helper-b"] = text

    def texts(self):
        return [text for _, text in self.sink.sent]


def test_stalled_session_pages_once_and_rearms():
    s = Stall()
    s.run(300)
    s.dm()                                                      # at 5 s after a sweep, so due on the 21st after it
    assert s.run(600) == [] and s.run(30) == ["STALLED: helper-b (10 min)"], s.texts()
    assert s.run(3000) == ["STALLED: helper-b (10 min)"] and s.rt.kills == []
    s.say("answered")                                           # reacts: the episode is over
    s.run(3000)
    assert len(s.texts()) == 1 and "stall:helper-b" not in s.sup._sent
    s.dm()
    assert s.run(660) == ["STALLED: helper-b (10 min)"] * 2
    ok("a stalled session pages once, restart off never ends it, and an answer re-arms the page")


def test_healthy_agents_are_never_stalled():
    s = Stall(stall_restart=True)
    assert s.run(9000) == []                                    # quiet, and nobody wrote
    s.dm(); s.run(300); s.say("done")
    assert s.run(9000) == []                                    # answered, then quiet again
    s.dm(); s.run(60); s.rt.panes["helper-b"] = "busy"; s.run(30); s.rt.panes["helper-b"] = "idle"
    assert s.run(9000) == []                                    # caught working, screen the same afterwards
    s.dm()
    assert s.run(600) == [] and s.rt.kills == []                # newer than the limit
    ok("no message, a message newer than the limit, and activity after the message are all healthy")


def test_only_an_idle_pane_can_be_stalled():
    for state in ("busy", "dialog", "unsent", "unknown", None):
        s = Stall(stall_restart=True)
        s.run(60); s.dm()
        s.rt.panes["helper-b"] = state
        assert s.run(3000) == [] and s.rt.kills == [], state
    ok("busy, dialog, unsent, unknown and unreadable panes are never judged stalled")


def test_unreadable_source_means_no_page_and_no_restart():
    s = Stall(stall_restart=True)
    s.run(60); s.dm()
    s.bus.blind.add("helper-b")
    assert s.run(3000) == [] and s.rt.kills == []
    s = Stall(stall_restart=True)
    s.sup.classifier.above_prompt = lambda text: None           # a classifier that cannot tell what is above
    s.run(60); s.dm()
    assert s.run(3000) == [] and s.rt.kills == []
    s = Stall(row=_row("helper-b", bot_env="/etc/agents/.helper-b-env"))
    s.run(30)
    assert s.bus.watched == {"helper-b": "/etc/agents/.helper-b-env"}
    s.sup.loader.rows = [_row("helper-b", inbox_cmd="sudo -n -u agent-helper '/opt/inbox listener'"),
                         _row("both", bot_env="/etc/agents/.both-env", inbox_cmd="/opt/listen")]
    s.run(30)
    assert s.bus.watched == {"helper-b": ["sudo", "-n", "-u", "agent-helper", "/opt/inbox listener"],
                             "both": ["/opt/listen"]}           # the command wins over the path
    s.sup.loader.rows = [_row("helper-b", stood_down=True), _row("cdx", harness="codex")]
    s.run(30)
    assert s.bus.watched == {} and s.sup._stalls == {}
    ok("an inbox or activity that cannot be read is unknown; stood-down and Codex rows are not watched")


def test_restart_happens_once_then_pages():
    s = Stall(stall_restart=True)
    s.run(300); s.dm()
    assert s.run(630) == ["STALLED: helper-b (10 min), restarted"], s.texts()
    assert s.rt.kills == ["helper-b"] and [x[0] for x in s.rt.spawns] == ["helper-b"]
    assert s.sup.status()["sessions"]["helper-b"]["state"] == "spawned"
    for i in range(5):
        s.say("booting %d" % i); s.run(30)                      # boot output does not end the episode
    s.run(60); s.dm()
    assert s.run(3000)[1:] == ["STALLED again after a restart: helper-b (10 min), not restarting it again"]
    assert s.rt.kills == ["helper-b"], "one restart per episode"
    s.say("answered"); s.run(60)                                # reacts to the later message: over
    s.dm()
    assert s.run(660)[2:] == ["STALLED: helper-b (10 min), restarted"] and len(s.rt.kills) == 2
    ok("a stalled session is restarted once per episode and reported; still stalled after that only pages")


def test_restart_rechecks_the_rule_first():
    for change in ("said", "busy", "blind", "dms"):
        s = Stall(stall_restart=True)
        s.run(300); s.dm(); s.run(600)
        real = s.rt.session_count

        def moved(change=change, s=s):                          # called between the verdict and the second look
            if change == "said":
                s.say("answered just now")
            elif change == "busy":
                s.rt.panes["helper-b"] = "busy"
            elif change == "blind":
                s.bus.blind.add("helper-b")
            else:
                s.bus.dms.clear()
            return real()

        s.rt.session_count = moved
        assert s.run(30) == [] and s.rt.kills == [], change
    ok("the pane and the inbox are read again right before the restart, and any change calls it off")


def test_restart_refusals_and_failures_are_reported():
    for count in (1, None):
        s = Stall(stall_restart=True, rt=StallRuntime({"helper-b": "idle"}, sessions=count))
        s.run(300); s.dm()
        assert s.run(3000) == ["STALLED: helper-b (10 min), not restarted: it may be the only session on its server"]
        assert s.rt.kills == []
    s = Stall(stall_restart=True, backoff_max_s=100)
    s.run(300); s.dm(); s.run(600)
    s.sup._rows["helper-b"].update(attempts=2, next_at=s.t + 100, last_spawn_at=s.t)
    assert s.run(30) == ["STALLED: helper-b (10 min), not restarted: still in restart backoff"] and s.rt.kills == []
    assert s.run(120)[1:] == ["STALLED: helper-b (11 min), restarted"], s.texts()
    s = Stall(stall_restart=True)
    s.rt.kill_works = False
    s.run(300); s.dm()
    assert s.run(3000) == ["STALLED: helper-b (10 min), restart failed, the session could not be ended"]
    assert s.rt.kills == ["helper-b"] and s.rt.spawns == []
    s = Stall(stall_restart=True)
    s.rt.fail.add("helper-b")
    s.run(300); s.dm(); s.run(630)
    assert "STALLED: helper-b (10 min), ended the session, but it has not started again yet" in s.texts()
    ok("a lone session, a row in backoff, a failed kill and a failed start are each reported, never retried blindly")


def test_restart_report_is_kept_until_delivered():
    s = Stall(sink=FakeSink(result=False), stall_restart=True)
    s.run(300); s.dm(); s.run(630)
    s.say("booted"); s.run(60); s.dm(); s.say("answered")
    s.sink.result = True
    assert s.run(600) == ["STALLED: helper-b (10 min), restarted"] * 2
    ok("a restart report that could not be sent goes out later, even when the agent works again")


def test_stalled_run_as_row_restarts_through_its_launcher():
    row = _row("helper-b", harness="claude-code", run_as="agent-helper", tmux_cmd="sudo -n -u agent-helper wrap",
               tmux_socket="/run/helper.sock", launch_cmd="/opt/spawn-claude helper.conf")
    for restart in (False, True):
        own = StallRuntime({"helper-b": "idle"}, sessions=1)    # alone on its own server: its launcher starts that
        base = StallRuntime({}, own={"/run/helper.sock": own}, server=False)
        s = Stall(row=row, rt=base, stall_restart=restart)
        launched = []
        with patch.object(s.sup, "_spawn_as", side_effect=lambda r: launched.append(r["name"]) or own.alive.add(r["name"])):
            s.run(300); s.dm()
            s.run(1500)
        assert s.texts() == ["STALLED: helper-b (10 min)" + (", restarted" if restart else "")], s.texts()
        assert own.kills == launched == (["helper-b"] if restart else []) and base.kills == base.spawns == []
    ok("a run_as row is judged and ended on its own server and started by its own launcher")


def test_slow_sweep_does_not_make_an_answer_look_old():
    s = Stall()
    s.run(300)
    s.bus.dms["helper-b"] = [s.t + 40]                          # arrives while the next sweep, at t+30, is held up
    s.say("answered")                                           # and is answered before that sweep reads the pane
    with patch.object(S.time, "monotonic", side_effect=[0.0] + [60.0] * 50):
        s.run(30)
    assert s.run(3000) == []
    ok("activity is stamped with the time of the reading, not with the start of a slow sweep")


def test_stall_check_keeps_pane_text_out():
    lines, status = [], os.path.join(_TMP.name, "stall-status.json")
    handler = logging.Handler()
    handler.emit = lambda record: lines.append(logging.Formatter().format(record))
    root = logging.getLogger("eph-broker")
    level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        s = Stall(sink=S.LogEscalation(), stall_restart=True, status_path=status)
        for _ in range(10):
            s.t += 30; s.sup.sweep(now=s.t)
        s.dm()
        for _ in range(21):
            s.t += 30; s.sup.sweep(now=s.t)
        digest = s.sup._stalls["helper-b"]["digest"] or "no-digest"
    finally:
        root.removeHandler(handler)
        root.setLevel(level)
    with open(status) as f:
        out = "\n".join(lines) + f.read()
    assert "STALLED: helper-b (10 min), restarted" in out and PRIVATE not in out and digest not in out, out
    ok("a stall page, the log and the status file hold no pane text and no digest")


def test_stall_settings():
    def build():
        return S.from_env(runtime=FakeRuntime(), escalation=FakeSink())
    base = {"FLEETCTL_SUPERVISE": "1", "FLEETCTL_SUPERVISE_DIALOG_PAGE_S": "0"}
    sup = _with_env(base, build)
    assert (sup.stall_s, sup.stall_restart, sup.bus, sup.classifier) == (0, False, None, None)
    assert _with_env(dict(base, FLEETCTL_SUPERVISE_STALL_S="-5"), build).stall_s == 0
    sup = _with_env(dict(base, FLEETCTL_SUPERVISE_STALL_S="3600"), build)
    assert sup.stall_s == 0 and sup.bus is None                 # no bus: off, with an error in the log
    bus = {"FLEETCTL_BUS": "zulip", "FLEETCTL_BUS_DOMAIN": "bus.example.com",
           "FLEETCTL_BUS_BOT_ENV": "/nonexistent/.ctl-bot-env"}
    sup = _with_env(dict(base, FLEETCTL_SUPERVISE_STALL_S="3600", **bus), build)
    assert sup.stall_s == 3600 and sup.stall_restart is False and sup.classifier is not None
    assert isinstance(sup.bus, B.Bus)
    sup = _with_env(dict(base, FLEETCTL_SUPERVISE_STALL_S="3600", FLEETCTL_SUPERVISE_STALL_RESTART="on", **bus), build)
    assert sup.stall_restart is True
    # Off: the bus is never asked and no digest is taken, even with everything else in place.
    inbox = InboxBus()
    sup = _dialog_sup([_row("helper-b")], StallRuntime({"helper-b": "idle"}), FakeSink(), bus=inbox, stall_restart=True)
    sup.sweep(now=1000)
    assert inbox.watched is None and sup._stalls == {} and sup._pane_state(_row("helper-b")) == S._Reading("idle", None)
    ok("the stall check is off by default, needs a bus, and does nothing at all while off")


# ---- the auto-mode wake message ----
class WakeBus(InboxBus):
    """An InboxBus that also sends. `works` is send_dm's answer, or an exception to raise. A sent DM is waiting in the
    agent's inbox afterwards, as on a real bus."""

    def __init__(self):
        super().__init__()
        self.sent, self.works, self.now, self.watched = [], True, 0, {}

    def send_dm(self, name, text):
        self.sent.append((self.now, name, text))
        if isinstance(self.works, Exception):
            raise self.works
        if self.works:
            self.dms.setdefault(name, []).append(self.now)
        return self.works


with open(os.path.join(HERE, "fixtures", "panes", "claude-code", "idle-automode-banner.txt"), encoding="utf-8") as _f:
    BANNER = PRIVATE + "\n" + _f.read()


class Wake:
    """Agents on StallRuntime screens, or `banner` for the fixture, swept every 30 s from t=0, 300 s limit."""

    def __init__(self, names=("helper-b",), automode_s=300, **kw):
        self.rt, self.sink, self.bus, self.t = StallRuntime({}), FakeSink(), WakeBus(), -30
        self.rt.alive = set(names)
        for name in names:
            self.show("banner", name)
        self.sup = _dialog_sup([_row(n) for n in names], self.rt, self.sink, automode_s=automode_s, bus=self.bus, **kw)

    def show(self, state, name="helper-b"):
        self.rt.panes[name] = (lambda: BANNER) if state == "banner" else state

    def run(self, seconds):
        """Sweep for `seconds`; the times of the messages tried meanwhile."""
        before = len(self.bus.sent)
        for _ in range(seconds // 30):
            self.t += 30
            self.bus.now = self.t
            self.sup.sweep(now=self.t)
        return [t for t, _, _ in self.bus.sent[before:]]

    def since(self, name="helper-b"):
        return self.sup.status()["sessions"][name].get("automode_stop_since")


def test_automode_stop_is_woken_after_the_wait_and_at_most_every_30_min():
    w = Wake()
    assert w.run(300) == [] and w.since() == 0                  # t=0..270
    assert w.run(30) == [300] and w.bus.sent[0][1:] == ("helper-b", S.WAKE_TEXT)
    assert w.run(3600) == [2100, 3900] and w.since() == 0
    # A new stop starts its own wait, but the repeat limit holds across stops.
    w.show("busy"); w.run(30)
    assert w.since() is None and not w.sup._autostops
    w.show("banner")
    assert w.run(1800) == [5700] and w.since() == 3960
    assert w.sink.sent == [] and w.rt.kills == [] and w.rt.spawns == []
    ok("an agent under the banner gets one fixed DM after the wait, repeated at most every 30 minutes")


def test_automode_episode_rules():
    for other in ("busy", "idle", "unsent", "dialog"):          # working, no banner, someone is there
        w = Wake()
        w.run(270); w.show(other)
        assert w.run(3600) == [] and w.since() is None, other
        w.show("banner")
        assert w.run(300) == [] and w.run(30) == [w.t], other   # the wait starts again
    for blind in ("unknown", None):                             # cannot tell: the stop stays, its time does not count
        w = Wake()
        w.run(180); w.show(blind)
        assert w.run(3600) == [] and w.since() == 0, blind
        w.show("banner")
        assert w.run(120) == [] and w.run(30) == [w.t], blind
    w = Wake()
    w.run(270); w.sup.loader.rows = [_row("helper-b", stood_down=True)]
    assert w.run(600) == [] and w.since() is None
    w.sup.loader.rows = []
    w.run(30)
    assert not w.sup._autostops and not w.sup._wakes
    ok("busy, any screen without the banner and stand-down end the stop; an unreadable pane only pauses it")


def test_automode_words_far_up_do_not_wake():
    w = Wake()
    head, prompt = BANNER.split("\n" + "─" * 20, 1)
    far = head + "\n  later output" * 20 + "\n" + "─" * 20 + prompt
    w.rt.panes["helper-b"] = lambda: far
    assert w.run(3600) == [] and w.since() is None and w.sup.status()["sessions"]["helper-b"]["pane_state"] == "idle"
    # Nor does the echo of the wake message itself.
    w.rt.panes["helper-b"] = lambda: S.WAKE_TEXT + "\n" + StallRuntime._END["idle"]
    assert w.run(3600) == [] and w.since() is None
    ok("the banner's words far up in the text, or the echoed wake message, wake nobody")


def test_automode_failing_bus_backs_off():
    for failure in (False, RuntimeError(PRIVATE)):
        w = Wake()
        w.bus.works = failure
        tried = w.run(7530)
        assert [b - a for a, b in zip(tried, tried[1:])] == [60, 120, 240, 480, 960, 1800, 1800], tried
        w.bus.works = True
        assert len(w.run(1800)) == 1 and w.sup._wakes["helper-b"]["wait"] == 0
    # One failure ends the sweep's sending, so a hanging bus costs one timeout; the others follow.
    w = Wake(names=("agent-a", "agent-b"))
    w.bus.works = False
    assert w.run(330) == [300]
    w.bus.works = True
    w.run(60)
    assert [(t, n) for t, n, _ in w.bus.sent] == [(300, "agent-a"), (330, "agent-b"), (360, "agent-a")], w.bus.sent
    ok("a failed wake message is tried again after 60 s, doubling up to 30 minutes")


def test_automode_stop_is_never_restarted():
    w = Wake(stall_s=600, stall_restart=True)
    w.run(3600)
    assert w.rt.kills == [] and w.rt.spawns == [], "the unanswered wake message must not lead to a restart"
    assert [t for _, t in w.sink.sent] == ["STALLED: helper-b (10 min), not restarted: auto mode stopped it"]
    ok("an agent that ignores its wake message is paged by the stall check, never restarted")


def test_automode_keeps_pane_text_out():
    lines, status = [], os.path.join(_TMP.name, "automode-status.json")
    handler = logging.Handler()
    handler.emit = lambda record: lines.append(logging.Formatter().format(record))
    root = logging.getLogger("eph-broker")
    level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        w = Wake(status_path=status)
        w.bus.works = RuntimeError(PRIVATE)
        w.run(330)
        w.bus.works = True
        w.run(60)
    finally:
        root.removeHandler(handler)
        root.setLevel(level)
    with open(status) as f:
        out = "\n".join(lines) + repr(w.bus.sent) + f.read()
    assert "sent it a wake message" in out and '"automode_stop_since": 0' in out
    assert PRIVATE not in out and "safety check" not in out, out
    ok("the wake message, the log and the status file hold no pane text")


def test_automode_settings():
    def build():
        return S.from_env(runtime=FakeRuntime(), escalation=FakeSink())
    base = {"FLEETCTL_SUPERVISE": "1", "FLEETCTL_SUPERVISE_DIALOG_PAGE_S": "0"}
    bus = {"FLEETCTL_BUS": "zulip", "FLEETCTL_BUS_DOMAIN": "bus.example.com",
           "FLEETCTL_BUS_BOT_ENV": "/nonexistent/.ctl-bot-env"}
    sup = _with_env(dict(base, **bus), build)
    assert (sup.automode_s, sup.bus, sup.classifier) == (0, None, None)
    assert _with_env(dict(base, FLEETCTL_SUPERVISE_AUTOMODE_S="-5", **bus), build).automode_s == 0
    on = dict(base, FLEETCTL_SUPERVISE_AUTOMODE_S="300")
    assert _with_env(on, build).automode_s == 0                 # no bus: off, with an error in the log
    sup = _with_env(dict(on, **bus), build)
    assert sup.automode_s == 300 and sup.stall_s == 0 and isinstance(sup.bus, B.Bus) and sup.classifier is not None
    w = Wake(automode_s=0)
    assert w.run(3600) == [] and w.since() is None
    ok("the wake message is off by default and needs a bus; off, nothing is sent or shown")


class UpRuntime(StallRuntime):
    """StallRuntime with scripted pane facts: `command` in the foreground, `dead` names whose panes are dead, and
    `outcome`, what reap_dead() answers."""

    def __init__(self, panes, own=None, **kw):
        super().__init__(panes, own, **kw)
        self.command, self.dead, self.outcome, self.reaps = "claude", set(), S.REAPED, []

    def pane_facts(self, name):
        return PaneFacts(name in self.dead, 4242, self.command, 200, 50, "/srv") if name in self.alive else None

    def reap_dead(self, name, keep_last=False):
        self.reaps.append((name, keep_last))
        if self.outcome == S.REAPED:
            self.alive.discard(name)
            self.dead.discard(name)
        return self.outcome


def _started(screen, ready_s=60, row=None, **kw):
    """(supervisor, runtime, sink) right after helper-b was started at t=1000."""
    rt, sink = UpRuntime({"helper-b": screen}), FakeSink()
    rt.alive.clear()
    sup = _dialog_sup([row or _row("helper-b")], rt, sink, ready_s=ready_s, **dict({"backoff_max_s": 900}, **kw))
    assert sup.sweep(now=1000)["sessions"]["helper-b"]["state"] == "spawned"
    return sup, rt, sink


def _state(sup, now):
    return sup.sweep(now=now)["sessions"]["helper-b"]["state"]


def test_started_agent_is_starting_until_ready():
    sup, rt, sink = _started("unknown")
    assert _state(sup, 1030) == "starting"
    rt.panes["helper-b"] = "idle"
    assert _state(sup, 1060) == "alive"
    rt.panes["helper-b"] = "unknown"                            # it did come up: never looked at again
    assert _state(sup, 2000) == "alive" and sink.sent == [], sink.sent
    for screen in ("busy", "dialog", "unsent"):
        assert _state(_started(screen)[0], 1030) == "alive", screen
    sup, _, sink = _started("unknown", ready_s=0)               # off
    assert _state(sup, 1030) == _state(sup, 5000) == "alive" and sink.sent == []
    # A session that was already there was not started from here.
    assert _state(_dialog_sup([_row("helper-b")], UpRuntime({"helper-b": "unknown"}), FakeSink(), ready_s=60),
                  5000) == "alive"
    ok("a started agent reads `starting` until it is ready; off, or for a session found running, nothing changes")


def test_started_agent_that_never_comes_up_pages_once_per_start():
    sup, rt, sink = _started("unknown")
    assert _state(sup, 1059) == "starting" and sink.sent == []
    for t in range(1060, 1400, 30):
        assert _state(sup, t) == "starting"
    text = "fleetctl supervise on box-a: started helper-b 1 min ago but it did not come up; not restarting it for that"
    assert sink.sent == [("ready:helper-b", text)] and rt.kills == rt.reaps == [], sink.sent
    rt.alive.clear()
    assert _state(sup, 1400) == "spawned"
    _state(sup, 1430); _state(sup, 1460); _state(sup, 1490)
    assert [s for s, _ in sink.sent] == ["ready:helper-b"] * 2 and PRIVATE not in repr((sink.sent, sup.status()))
    sup, rt, sink = _started("idle")
    rt.command = "bash"                                         # an idle screen, but not the harness's process
    assert _state(sup, 1100) == "starting" and len(sink.sent) == 1
    ok("one page per start for an agent that never comes up; its session is not ended and no pane text gets out")


def test_ready_unknown_never_pages():
    def boom():
        raise RuntimeError(PRIVATE)

    for screen in (None, boom):
        sup, _, sink = _started(screen)
        assert _state(sup, 1100) == _state(sup, 9000) == "starting" and sink.sent == [], sink.sent
    sup, rt, sink = _started("unknown")
    with patch.object(rt, "pane_facts", return_value=None):
        assert _state(sup, 9000) == "starting" and sink.sent == []
    release = threading.Event()
    with patch.object(S, "PANE_WAIT_S", 0.1), patch.object(rt, "pane_facts", lambda name: release.wait(5) and None):
        began = time.monotonic()
        assert _state(sup, 9030) == "starting" and time.monotonic() - began < 2 and sink.sent == []
        release.set()
    ok("an agent whose readiness cannot be told is never paged as failed, and a hanging check does not hold a sweep")


def test_gateway_is_starting_while_it_refuses():
    row = _hermes_row(refused_url(), launch_cmd="true", cwd=ROOT)
    sink = FakeSink()
    sup = _sup([row], NoTmux(), sink, backoff_s=300, backoff_max_s=900, ready_s=60)
    sup.sweep(now=1000)
    assert sup.sweep(now=1030)["sessions"]["gateway"]["state"] == "starting" and sink.sent == []
    for t in (1060, 1090):
        assert sup.sweep(now=t)["sessions"]["gateway"]["state"] == "starting"
    assert [s for s, _ in sink.sent] == ["ready:gateway"], sink.sent
    with HealthServer(http_reply()) as up:
        sup.loader.rows = [dict(row, hermes_health_url=up.url)]
        assert sup.sweep(now=1120)["sessions"]["gateway"]["state"] == "alive" and "ready:gateway" not in sup._sent
    ok("a gateway that still refuses its connection is starting; it pages after the wait and clears when healthy")


def test_dead_session_is_reaped_and_restarted_with_backoff():
    rt, sink = UpRuntime({"helper-b": "unknown", "other": "idle"}), FakeSink()
    rt.dead.add("helper-b")
    rows = [_row("helper-b", harness="codex"), _row("other")]   # any harness that runs in a session
    assert _state(_dialog_sup(rows, rt, sink), 1000) == "alive" and rt.reaps == []      # off by default
    sup = _dialog_sup(rows, rt, sink, reap_dead=True, backoff_s=100)
    assert _state(sup, 1000) == "spawned" and rt.reaps == [("helper-b", True)] and len(rt.spawns) == 1
    rt.dead.add("helper-b")
    assert _state(sup, 1030) == "backoff" and len(rt.reaps) == 2 and len(rt.spawns) == 1
    assert _state(sup, 1100) == "spawned" and len(rt.spawns) == 2 and sink.sent == []
    assert sup.status()["sessions"]["other"]["state"] == "alive"
    ok("a session whose panes are all dead is ended and goes through the normal start and backoff")


def test_dead_session_that_must_stay_pages_once():
    for outcome, words, pages in ((S.FOREIGN, "did not create it", 2), ("last", "only session on its server", 2),
                                  (None, "", 0)):
        rt, sink = UpRuntime({"helper-b": "unknown"}), FakeSink()
        rt.dead.add("helper-b")
        rt.outcome = outcome
        sup = _dialog_sup([_row("helper-b")], rt, sink, reap_dead=True)
        for t in (1000, 1030, 1060):
            assert _state(sup, t) == "alive"
        assert len(sink.sent) == pages // 2 and rt.spawns == rt.kills == [], (outcome, sink.sent)
        assert sup.status()["sessions"]["helper-b"].get("pane_dead") is (True if pages else None)
        assert all(words in text and s == "dead:helper-b" for s, text in sink.sent), sink.sent
        rt.dead.clear()
        _state(sup, 1090)                                       # it lives again: the next time is a new page
        rt.dead.add("helper-b")
        _state(sup, 1120)
        assert len(sink.sent) == pages, (outcome, sink.sent)
    ok("a dead session that is not ours, or the last on its server, is paged once and left alone; unclear is quiet")


def test_real_tmux_dead_pane_through_a_tmux_cmd_row():
    if shutil.which("tmux") is None:
        ok("real tmux dead pane (skipped: no tmux)")
        return
    d = tempfile.mkdtemp(prefix="fleetctl-dead-")
    sock, wrapper, calls = (os.path.join(d, n) for n in ("s", "wrap", "calls"))
    with open(wrapper, "w") as f:
        f.write('#!/bin/sh\necho "$3" >> %s\nexec tmux "$@"\n' % shlex.quote(calls))
    os.chmod(wrapper, 0o700)
    row = _row("agent-9001", launch_cmd="true", cwd=d, tmux_socket=sock, tmux_cmd=shlex.quote(wrapper))
    base, sink = TmuxRuntime(socket=os.path.join(d, "unused")), FakeSink()
    rt = base.for_row(row)
    try:
        rt.spawn("keeper-9002", "sleep 60")
        rt._run(["set-option", "-g", "remain-on-exit", "on"])
        sup = _sup([row], base, sink, reap_dead=True, backoff_s=100, backoff_max_s=900)
        assert sup.sweep(now=1000)["sessions"]["agent-9001"]["state"] == "spawned"
        end = time.monotonic() + 5
        while not rt.pane_facts("agent-9001").dead and time.monotonic() < end:
            time.sleep(0.05)
        assert sup.sweep(now=1030)["sessions"]["agent-9001"]["state"] == "backoff"
        assert rt.has_session("agent-9001") is False and rt.has_session("keeper-9002")
        with open(calls) as f:
            assert "if-shell" in f.read().split()
        sup.loader.rows = [dict(row, launch_cmd="sleep 60")]
        assert sup.sweep(now=1100)["sessions"]["agent-9001"]["state"] == "spawned"
        assert sup.sweep(now=1130)["sessions"]["agent-9001"]["state"] == "alive" and sink.sent == []
        assert not os.path.exists(os.path.join(d, "unused"))
    finally:
        rt._safe("kill-server", ["kill-server"])
        shutil.rmtree(d, ignore_errors=True)
    ok("real tmux: a tmux_cmd row's dead session is ended through its own command and started again")


def test_ready_and_reap_settings():
    def build():
        return S.from_env(runtime=FakeRuntime(), escalation=FakeSink())
    base = {"FLEETCTL_SUPERVISE": "1"}
    sup = _with_env(base, build)
    assert (sup.ready_s, sup.reap_dead) == (0, False)
    assert _with_env(dict(base, FLEETCTL_SUPERVISE_READY_S="-1"), build).ready_s == 0
    sup = _with_env(dict(base, FLEETCTL_SUPERVISE_READY_S="300", FLEETCTL_SUPERVISE_REAP_DEAD="on"), build)
    assert (sup.ready_s, sup.reap_dead) == (300, True)
    ok("the ready and dead-pane checks are off by default and read their settings")


def test_above_prompt_ignores_the_prompt_and_footer():
    from fleetctl.panes import ClaudeCodeClassifier
    c, rule = ClaudeCodeClassifier(), "─" * 40
    screen = "one\n\x1b[2mtwo\x1b[0m\n" + rule + "\n❯ %s\n" + rule + "\n  footer %s\n"
    assert c.above_prompt(screen % ("", "1")) == c.above_prompt(screen % ("typed", "2")) == "one\ntwo"
    assert c.above_prompt("no prompt here") is c.above_prompt("") is c.above_prompt(None) is None
    assert c.above_prompt("\x1b[5q" + screen) is None
    ok("above_prompt returns the transcript lines only, and None when there is no trusted prompt")


def test_tmux_session_count():
    class R:
        def __init__(self, code, out):
            self.returncode, self.stdout, self.stderr = code, out, b""
    rt, calls = TmuxRuntime(socket="/tmp/fleetctl-none/s"), []
    for answer, want in ((R(0, b"$0\n$3\n"), 2), (R(0, b"$1\n"), 1), (R(1, b""), None)):
        rt._run = lambda args, answer=answer: calls.append(args) or answer
        assert rt.session_count() == want
    assert calls[0] == ["list-sessions", "-F", "#{session_id}"]     # what a wrapper already allows
    assert SessionRuntime.session_count(rt) is None
    ok("tmux counts its sessions with the server probe's own argv; a failure or another runtime cannot tell")


def test_stood_down_is_never_spawned():
    rt = FakeRuntime()
    sup = _sup([_row("retired", stood_down=True), _row("alpha", stood_down=False)], rt)
    st = sup.sweep(now=1000)
    assert [s[0] for s in rt.spawns] == ["alpha"], rt.spawns
    assert "retired" not in rt.checks and st["sessions"]["retired"]["state"] == "stood_down"
    ok("a stood_down row is neither checked nor spawned; stood_down false is an ordinary row")


def test_mode_stands_an_agent_down_without_ending_its_session():
    from fleetctl.registry import RegistryLoader
    reg, mode = os.path.join(_TMP.name, "mode-registry.json"), os.path.join(_TMP.name, "mode.md")

    def write(path, text):
        with open(path, "w") as f:
            f.write(text)

    write(reg, json.dumps([_row("flappy", stand_down_modes=["min"]), _row("steady", stand_down_modes=["min"])]))
    write(mode, "FLEET_MODE: normal\n")
    rt = FakeRuntime(alive={"steady"})
    rt.die.add("flappy")
    rt.kill = lambda name: (_ for _ in ()).throw(AssertionError("ended the running session of " + name))
    with patch.dict(os.environ, {"FLEETCTL_MODE_PATH": mode, "FLEETCTL_MODE_KEYS": ""}):
        sup = S.Supervisor(RegistryLoader(path=reg, host="box-a"), rt, escalation=FakeSink(), host="box-a",
                           backoff_s=10, backoff_max_s=100)

        def sweep(now):
            return {n: (e["state"], e["attempts"]) for n, e in sup.sweep(now=now)["sessions"].items()}

        assert sweep(1000) == {"flappy": ("spawned", 1), "steady": ("alive", 0)}
        assert sweep(1010)["flappy"] == ("spawned", 2)              # the next try would wait until 1030
        write(mode, "FLEET_MODE: min\n")
        for now in (1011, 1500):
            assert sweep(now) == {"flappy": ("stood_down", 0), "steady": ("stood_down", 0)}
        assert len(rt.spawns) == 2 and "steady" in rt.alive
        write(mode, "FLEET_MODE: normal\n")
        assert sweep(1502) == {"flappy": ("spawned", 1), "steady": ("alive", 0)}
        assert sweep(1511)["flappy"] == ("backoff", 1) and sweep(1512)["flappy"] == ("spawned", 2)
    ok("in a listed mode an agent is not restarted and its session is left alone; after it, a fresh backoff")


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
        assert kw["shell"] is False and kw["cwd"] == "/"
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


class NoTmux:
    """A runtime no hermes row may use: any call at all fails the test."""

    def __getattr__(self, name):
        raise AssertionError("a hermes row used the session runtime: " + name)


def _hermes_row(url, **kw):
    return _row("gateway", harness="hermes", hermes_health_url=url, hermes_socket="/nonexistent/control.sock", **kw)


def test_hermes_liveness():
    def alive(reply=None, **kw):
        with HealthServer(reply, **kw) as server:
            began = time.monotonic()
            answer = S.hermes.alive(_hermes_row(server.url + "?full=1"))
            assert time.monotonic() - began < 2
            assert server.requests == ["GET /health?full=1 HTTP/1.1"], server.requests
            return answer

    assert alive(http_reply()) is True
    assert S.hermes.alive(_hermes_row(refused_url())) is False
    with HealthServer(http_reply()) as good:
        for reply in (http_reply(status="503 Service Unavailable"), http_reply(status="201 Created"),
                      http_reply(status="302 Found", headers="Location: %s\r\n" % good.url),
                      http_reply(dict(GOOD, status="starting")), http_reply({}), http_reply([]),
                      http_reply(b"{bad json"), http_reply(b"[" * 60000), http_reply(b""),
                      http_reply(dict(GOOD, pad="x" * S.hermes.HEALTH_MAX_BYTES)), b"not http\r\n\r\n", b""):
            assert alive(reply) is None, reply[:80]
        assert good.requests == [], "a redirect was followed"
    with patch.object(S.hermes, "HEALTH_TIMEOUT_S", 0.3):
        assert alive(None) is None
        assert alive(http_reply(), drip=0.05) is None       # every read is quick, the whole is not
    dead_proxy = {k: refused_url() for k in ("http_proxy", "HTTP_PROXY", "all_proxy")}
    with patch.dict(os.environ, dict(dead_proxy, no_proxy="", NO_PROXY="")):
        assert alive(http_reply()) is True
    ok("hermes health: 200 with status ok is alive, refused is dead; timeouts, redirects and bad replies are unknown")


def test_hermes_dead_row_starts_with_backoff_and_no_tmux():
    popen = S.subprocess.Popen
    url = refused_url()
    for account, prefix, cwd in ((None, [], ROOT), ("agent-user", ["sudo", "-n", "-u", "agent-user", "--"], "/")):
        # tmux fields on the row change nothing either. The start command gets its argv literally.
        row = _hermes_row(url, launch_cmd='start-gateway "agent 9001;$(id)"', cwd=ROOT, env={"GATEWAY": "a"},
                          tmux_socket="/run/fleet/a.sock", **({"run_as": account} if account else {}))
        sink, code = FakeSink(), [0]
        sup = _sup([row], NoTmux(), sink, backoff_s=10, backoff_max_s=40, escalate_after=2)
        launch = lambda argv, **kw: popen([sys.executable, "-c", "import sys; sys.exit(%d)" % code[0]], **kw)
        with patch.object(S.subprocess, "Popen", side_effect=launch) as run:
            status = sup.sweep(now=1000)
            assert status["sessions"]["gateway"]["state"] == "spawned" and status["server"] == "not_used", status
            args, kw = run.call_args
            assert args[0] == prefix + ["start-gateway", "agent 9001;$(id)"], args
            assert kw["shell"] is False and kw["cwd"] == cwd and kw["env"]["GATEWAY"] == "a"
            assert sup.sweep(now=1009)["sessions"]["gateway"]["state"] == "backoff" and run.call_count == 1
            sup.sweep(now=1010)
            assert run.call_count == 2 and [s for s, _ in sink.sent] == ["session:gateway"]
            code[0] = 3
            entry = sup.sweep(now=1030)["sessions"]["gateway"]
            assert entry["state"] == "spawn_failed" and "exited 3" in entry["last_error"], entry
            with patch.object(S.hermes, "HEALTH_TIMEOUT_S", 0.2), HealthServer(None) as hung:
                sup.loader.rows = [dict(row, hermes_health_url=hung.url)]
                for t in (1100, 1200):
                    assert sup.sweep(now=t)["sessions"]["gateway"]["state"] == "unknown"
            assert run.call_count == 3 and [s for s, _ in sink.sent].count("liveness:gateway") == 1
            with HealthServer(http_reply()) as up:
                sup.loader.rows = [dict(row, hermes_health_url=up.url)]
                entry = sup.sweep(now=1300)["sessions"]["gateway"]
                assert entry["state"] == "alive" and entry["attempts"] == 0 and "pane_state" not in entry, entry
            sup.loader.rows = [dict(row, stood_down=True)]
            assert sup.sweep(now=1400)["sessions"]["gateway"]["state"] == "stood_down" and run.call_count == 3
    ok("a dead hermes row runs its launch argv, directly or via sudo, with backoff; unknown never starts; no tmux")


def test_hermes_row_does_not_need_the_tmux_server():
    with tempfile.TemporaryDirectory() as directory:
        mark = os.path.join(directory, "started")
        gateway = _hermes_row(refused_url(), cwd=directory,
                              launch_cmd=shlex.join([sys.executable, "-c", "open('started', 'a').write('x')"]))
        rt = FakeRuntime(server=False)
        status = _sup([_row("alpha"), gateway], rt).sweep(now=1000)
        assert status["sessions"]["gateway"]["state"] == "spawned", status
        assert status["sessions"]["alpha"]["state"] == "unchecked" and status["server"] == "down"
        with open(mark) as f:
            assert f.read() == "x"
        assert rt.checks == [] and rt.spawns == []
    with patch.object(S, "LAUNCH_TIMEOUT_S", 0.2):
        slow = _hermes_row(refused_url(), cwd=ROOT, launch_cmd=shlex.join([sys.executable, "-c",
                                                                           "import time; time.sleep(30)"]))
        entry = _sup([slow], NoTmux()).sweep(now=1000)["sessions"]["gateway"]
        assert entry["state"] == "spawn_failed" and "timed out" in entry["last_error"], entry
    ok("a hermes row starts with the tmux server down, beside an ordinary row that waits; a stuck start is cut off")


def test_run_as_claude_code_uses_its_own_tmux_server():
    row = _row("helper", harness="claude-code", run_as="agent-user", launch_cmd="/opt/spawn-claude.sh helper",
               tmux_socket="/run/fleet/helper.sock", tmux_cmd="sudo -n -u agent-user /opt/fleetctl-tmux")
    base, sink = TmuxRuntime(socket="/run/fleet/broker.sock"), FakeSink()
    own = base.for_row(row)
    sup = _sup([row], base, sink, backoff_s=10, backoff_max_s=40, escalate_after=99)
    popen = S.subprocess.Popen
    calls, answer = [], []

    class R:
        def __init__(self, returncode, stderr):
            self.returncode, self.stdout, self.stderr = returncode, b"", stderr.encode()

    def tmux(args):
        calls.append(list(args))
        if isinstance(answer[0], BaseException):
            raise answer[0]
        return R(*answer[0])

    def sweep(now, reply):
        answer[:] = [reply]
        return sup.sweep(now=now)["sessions"]["helper"]

    def broker_server(args):
        raise AssertionError("the broker's server was used")

    own._run, base._run = tmux, broker_server
    sock = row["tmux_socket"]
    with patch.object(S.codex, "alive", side_effect=AssertionError("not a Codex row")), \
            patch.object(S.subprocess, "Popen",
                         side_effect=lambda argv, **kw: popen([sys.executable, "-c", ""],
                                                              **dict(kw, cwd=ROOT))) as launch:
        assert sweep(1000, (0, ""))["state"] == "alive"
        for reply in ((1, "sudo: a password is required\n"), (1, "wrapper: refused\n"), (1, ""),
                      (1, "error connecting to %s (Permission denied)\n" % sock),
                      (1, "no server running on /run/fleet/other.sock\n"),
                      S.subprocess.TimeoutExpired("tmux", 5), OSError("no sudo")):
            entry = sweep(1001, reply)
            assert entry["state"] == "unknown" and entry["attempts"] == 0, (reply, entry)
        assert launch.call_count == 0 and [s for s, _ in sink.sent] == ["liveness:helper"]
        assert "session liveness" in sink.sent[0][1]
        absent = ("can't find session: helper\n", "no sessions\n", "no server running on %s\n" % sock,
                  "sudo: unable to resolve host box-a\nerror connecting to %s (No such file or directory)\n" % sock)
        for i, stderr in enumerate(absent):
            assert sweep(1100 + 100 * i, (1, stderr))["state"] == "spawned", stderr
        assert launch.call_count == len(absent)
        assert launch.call_args[0][0] == ["sudo", "-n", "-u", "agent-user", "--", "/opt/spawn-claude.sh", "helper"]
        entry = sweep(2000, (0, ""))
        assert entry["state"] == "alive" and entry["attempts"] == 0 and entry["last_error"] == ""
    assert all(c == ["has-session", "-t", "=helper"] for c in calls), calls
    ok("a Claude Code run_as row is checked on its own server and launched via sudo only when clearly absent")


def test_real_tmux_session_state():
    if shutil.which("tmux") is None:
        ok("real tmux session_state (skipped: no tmux)")
        return
    d = tempfile.mkdtemp(prefix="fleetctl-state-")
    rt = TmuxRuntime(socket=os.path.join(d, "s"), timeout_s=5)
    try:
        assert rt.session_state("agent-9001") is False      # no socket yet
        rt.spawn("keeper-9002", "sleep 60")
        assert rt.session_state("keeper-9002") is True and rt.session_state("agent-9001") is False
        rt._safe("kill-server", ["kill-server"])
        # The server can still be on its way out. Until it is gone tmux names no absent session, so the state is unknown.
        end = time.monotonic() + 10
        state = rt.session_state("keeper-9002")
        while state is None and time.monotonic() < end:
            time.sleep(0.05)
            state = rt.session_state("keeper-9002")
        assert state is False, state                        # server gone; True at any time fails at once
    finally:
        rt._safe("kill-server", ["kill-server"])
        shutil.rmtree(d, ignore_errors=True)
    ok("real tmux: session_state reads tmux's own absent-session and no-server messages")


def _launcher_sweep(script, timeout=None, cwd=ROOT):
    # Execute a real launcher without requiring sudo privileges or a deployment account.
    popen = S.subprocess.Popen
    row = _row("coder", harness="codex", run_as="agent-user", cwd=cwd,
               launch_cmd=shlex.join([sys.executable, "-c", script]))
    sink = FakeSink()
    sup = _sup([row], FakeRuntime(), sink)
    with patch.object(S.codex, "alive", return_value=False), \
            patch.object(S, "LAUNCH_TIMEOUT_S", timeout or 5), \
            patch.object(S.subprocess, "Popen", side_effect=lambda argv, **kw: popen(argv[5:], **kw)), \
            patch.object(S.log, "warning") as warning:
        entry = sup.sweep(now=1000)["sessions"]["coder"]
    return entry, sink.sent, warning.call_args


def test_launcher_starts_when_control_account_cannot_enter_agent_cwd():
    private = tempfile.mkdtemp(prefix="fleetctl-private-")
    try:
        os.chmod(private, 0)
        # The launcher also checks where it starts: root could enter a mode 0 directory.
        entry, sent, _ = _launcher_sweep("import os, sys; sys.exit(os.getcwd() != '/')", cwd=private)
        assert entry["state"] == "spawned" and entry["last_error"] == "" and sent == [], entry
    finally:
        os.chmod(private, 0o700)
        os.rmdir(private)
    ok("a run_as launcher starts from / when the control account cannot enter the agent's cwd")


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


def _watched(name="alpha", **kw):
    row = dict(_row(name, **kw), watch_only=True)
    del row["launch_cmd"]
    return row


def test_watch_only_row_is_paged_as_down_and_never_started():
    account = {"harness": "claude-code", "run_as": "agent-user", "tmux_cmd": "wrap", "tmux_socket": "/run/a.sock"}
    gateway = dict(_hermes_row("http://127.0.0.1:1/health"), name="alpha", watch_only=True)     # keeps its launch_cmd
    for row in (_watched(), _watched(**account), gateway):
        rt, sink, up = FakeRuntime(), FakeSink(), [False]
        rt.for_row = lambda row, rt=rt: rt
        sup = _sup([row], rt, sink, backoff_s=30, backoff_max_s=900)

        def sweep(now):
            rt.alive = {"alpha"} if up[0] else set()
            return sup.sweep(now=now)["sessions"]["alpha"]

        with patch.object(S.hermes, "alive", side_effect=lambda row: up[0]), \
                patch.object(S.subprocess, "Popen", side_effect=AssertionError("a command ran")):
            for now in (1000, 1030, 1060):
                assert sweep(now)["state"] == "down" and sink.sent == []
            for now in (1090, 1120, 5000):                      # when the third start would have been
                entry = sweep(now)
            assert entry["state"] == "down" and entry["attempts"] == 0 and entry["last_spawn_at"] is None, entry
            assert len(sink.sent) == 1 and sink.sent[0][0] == "session:alpha", sink.sent
            text = sink.sent[0][1]
            assert "alpha is down" in text and "does not start it" in text and "restarted" not in text, text
            up[0] = True
            assert sweep(5030)["state"] == "alive" and sup._sent == set()
            up[0] = False
            assert sweep(5060)["state"] == "down" and len(sink.sent) == 1, "a new outage has its own wait"
            sweep(5150)
            assert len(sink.sent) == 2 and rt.spawns == []
    ok("a watch_only row is never started: paged once as down, cleared when it is back, paged again the next time")


def test_watch_only_page_is_as_fast_as_a_crash_loop():
    for after, backoff, top in ((1, 30, 900), (3, 30, 900), (5, 30, 900), (9, 30, 200), (4, 10, 10), (3, 0, 0)):
        at = []
        for row in (_row("alpha"), _watched()):
            rt, sink, now = FakeRuntime(), FakeSink(), 1000
            rt.die.add("alpha")
            sup = _sup([row], rt, sink, backoff_s=backoff, backoff_max_s=top, escalate_after=after)
            while not sink.sent:
                sup.sweep(now=now)
                now += 10
            at.append(now)
        assert (at[0] == at[1]) or backoff == 0, (after, backoff, top, at)
    assert _sup([], FakeRuntime(), escalate_after=10 ** 12)._down_page_s() > 10 ** 12
    ok("a watch_only row is paged when a crash loop would have been, whatever the backoff settings")


def test_watch_only_row_with_its_server_down():
    rt, sink = FakeRuntime(server=False), FakeSink()
    sup = _sup([_watched()], rt, sink)
    for now in (1000, 1030):
        assert sup.sweep(now=now)["sessions"]["alpha"]["state"] == "down"
    assert [s for s, _ in sink.sent] == ["session:alpha"] and "does not start it" in sink.sent[0][1], sink.sent
    sup.loader.rows.append(_row("beta"))
    assert sup.sweep(now=1060)["sessions"]["beta"]["state"] == "unchecked"
    assert sink.sent[1][0] == "server" and "1 session(s)" in sink.sent[1][1], sink.sent
    assert rt.spawns == [] and rt.servers_started == 0
    rt.server = None
    assert sup.sweep(now=1090)["sessions"]["alpha"]["state"] == "unchecked", "no answer is not a clear no"
    ok("with its server down a watch_only row is down and has its own page; the server's page counts the other rows")


def test_watch_only_session_is_never_ended_from_here():
    rt, sink = UpRuntime({"helper-b": "unknown", "other": "idle"}), FakeSink()
    rt.dead.add("helper-b")
    sup = _dialog_sup([_watched("helper-b"), _row("other")], rt, sink, reap_dead=True)
    assert [_state(sup, t) for t in (1000, 1030)] == ["alive"] * 2
    assert rt.reaps == rt.kills == rt.spawns == []
    assert [s for s, _ in sink.sent] == ["dead:helper-b"] and "does not start it" in sink.sent[0][1], sink.sent
    ok("a watch_only session with dead panes is paged and left alone")


def test_watch_only_state_reaches_the_dashboards():
    import dash
    from fleetctl import boxes
    path = os.path.join(_TMP.name, "watch-status.json")
    _sup([_watched()], FakeRuntime(), status_path=path).sweep(now=1000)
    flags, _, live = dash.supervisor_flags(path, 1000)
    assert flags == {"alpha": [{"t": "down, not started by fleetctl", "sev": "bad"}]} and live == {}, flags
    assert "down" in boxes.STATES
    ok("dashboard: a watch_only row that is down says so, and that fleetctl does not start it")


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
    assert sup.dialog_page_s == S.DEFAULT_DIALOG_PAGE_S == 180
    assert sup.classifier is not None                               # paging reads panes without a status file
    for raw, want in (("0", 0), ("45", 45), ("-1", 180), ("nan", 180), ("soon", 180)):
        sup = _with_env({"FLEETCTL_SUPERVISE": "1", "FLEETCTL_SUPERVISE_DIALOG_PAGE_S": raw}, build)
        assert sup.dialog_page_s == want, (raw, sup.dialog_page_s)
        assert (sup.classifier is None) == (want == 0)              # no page and no status file: no pane reads
    # Enabled but unconfigured (no BROKER_HOST / registry): owns nothing, spawns nothing.
    assert _with_env({"FLEETCTL_SUPERVISE": "1"}, lambda: (build().sweep(now=1)["sessions"])) == {}
    sup = _with_env({"FLEETCTL_SUPERVISE": "yes", "FLEETCTL_SUPERVISE_PERIOD_S": "5",
                     "FLEETCTL_SUPERVISE_BACKOFF_S": "2", "FLEETCTL_SUPERVISE_BACKOFF_MAX_S": "60",
                     "FLEETCTL_SUPERVISE_ESCALATE_AFTER": "4", "FLEETCTL_SUPERVISE_STATUS_PATH": "/tmp/s.json",
                     "FLEETCTL_SUPERVISE_DIALOG_PAGE_S": "0",
                     "BROKER_HOST": "box-a"}, build)
    assert (sup.period, sup.backoff_s, sup.backoff_max_s, sup.escalate_after, sup.status_path, sup.host) == (
        5, 2, 60, 4, "/tmp/s.json", "box-a")
    assert sup.classifier is not None and sup.classifier.harness == "claude-code"   # a status file reads panes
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

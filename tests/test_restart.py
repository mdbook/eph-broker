"""The restart from the Settings page: no ticket is lost or run twice, and it can be cancelled until the broker leaves.
The broker, its queue and its journal are the real ones, the turn of the model is made up."""
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_drain import C, app, event
from test_used_up_login import LIMIT, Bench
import cd
import restart
import settings_edit

REPO = Path(__file__).resolve().parent.parent
KEY = "vikunja:task:%d"


class RestartTests(Bench, unittest.TestCase):

    def setUp(self):
        super().setUp()
        p = patch.dict(os.environ, {"BROKER_RESTART_BUTTON": "on"})
        p.start()
        self.patchers.append(p)

    def runs(self):
        """{ticket: how many runs really worked on it}"""
        return {k: self.keys().count(k) for k in set(self.keys())}

    def test_a_running_a_queued_and_a_waiting_ticket_are_each_there_once_afterwards(self):
        b = self.broker()
        self.down["claude"] = "You've hit your limit. Try again in 2 hours."
        b.ingest(event(9101))
        self.settle(b)                                       # waits for its login
        until = b.coalescer.login_waits()["claude"]
        self.down.clear()
        self.hold[KEY % 9102] = threading.Event()
        with patch.object(b.coalescer, "login_waits", lambda *a, **k: {}):
            b.ingest(event(9102))                            # runs
            self.settle(b)
        assert self.keys() == ["9101", "9102"] and b.coalescer.live[KEY % 9102]["state"] == "open_running"
        left = []
        b.restart.stop = lambda: left.append(1)
        code, out = b.restart.start("kim")
        assert code == 200 and out["going"] and out["runs"] == 1 and out["saved"] and out["waiting"] == 1, out
        b.ingest(event(9103))                                # comes in now, so it is queued
        self.settle(b)
        assert b.drain_status()["queued"] == 1 and not left and not b.restart.leaving, "it waits for the running work"
        assert self.keys() == ["9101", "9102"], "and takes nothing new"
        self.hold.pop(KEY % 9102).set()
        self.settle(b)
        for _ in range(100):
            if left:
                break
            time.sleep(0.01)
        assert left and b.restart.leaving and b.restart.cancel()[0] == 409
        b = self.restart(b)
        assert not b.drain_status()["enabled"] and b.state.get("restart") is None and b.restart.going is None
        assert b.coalescer.login_waits() == {"claude": until}
        self.settle(b)
        self.past(b)
        self.settle(b)
        assert self.runs() == {"9101": 2, "9102": 1, "9103": 1}, "9101 was refused once and then ran once"
        assert set(b.coalescer.completed) == {KEY % t for t in (9101, 9102, 9103)}
        assert not b.coalescer.pending and not b.coalescer.recovery and not b.coalescer.tries and not b.drain_status()["queued"]

    def test_it_can_be_cancelled(self):
        b = self.broker()
        self.hold[KEY % 9111] = threading.Event()
        b.ingest(event(9111))
        self.settle(b)
        b.restart.start("kim")
        b.ingest(event(9112))
        self.settle(b)
        code, out = b.restart.cancel()
        assert code == 200 and not out["going"] and not b.drain_status()["enabled"] and b.state.get("restart") is None
        self.settle(b)
        assert "9112" in self.keys()
        self.hold.pop(KEY % 9111).set()
        self.settle(b)
        assert not b.restart.leaving
        assert b.restart.cancel()[0] == 200, "nothing to cancel is no mistake"

    def test_a_pause_from_before_or_in_between_stays(self):
        for before in (True, False):
            b = self.broker()
            b.set_drain(before)
            self.hold[KEY % 9121] = threading.Event()
            b.restart.start("kim")
            if not before:
                b.set_drain(True)                            # by hand, while the restart waits
            assert b.restart.going
            b = self.restart(b)
            assert b.drain_status()["enabled"] and b.restart.going is None
            b.restart.start("kim")
            assert b.restart.cancel()[0] == 200 and b.drain_status()["enabled"], "a cancel doesn't end it either"
            b.restart.start("kim")
            b.set_drain(False)
            assert b.restart.going is None and b.state.get("restart") is None, "Resume cancels the restart"
            b.state.close()
            self.brokers.remove(b)

    def test_a_broker_that_leaves_can_not_be_resumed(self):
        b = self.broker()
        b.restart.start("kim")
        b.tick()
        assert b.restart.leaving
        with self.assertRaises(app.StateError):
            b.set_drain(False)
        assert b.drain_status()["enabled"] and b.state.get("restart")

    def test_without_a_journal_it_says_what_is_lost(self):
        with patch.object(app.C, "COMPLETED_PATH", ""), patch.dict(os.environ, {"BROKER_STATE_PATH": ""}):
            self.path = ""
            b = self.broker_without_a_journal()
        self.hold[KEY % 9131] = threading.Event()
        b.ingest(event(9131))
        self.settle(b)
        code, out = b.restart.start("kim")
        assert code == 200 and not out["saved"] and out["runs"] == 1
        b.ingest(event(9132))
        self.settle(b)
        assert self.keys() == ["9131"] and b.restart.status()["waiting"] == 1
        b.restart.cancel()
        self.settle(b)
        assert "9132" in self.keys()
        b.restart.start("kim")
        self.hold.pop(KEY % 9131).set()
        self.settle(b)
        assert b.restart.leaving

    def broker_without_a_journal(self):
        made = app.Broker
        with patch.object(app, "Broker", lambda state_path=None: made(state_path="")):
            b = self.broker()
        assert b.state is None
        self.brokers.remove(b)                               # nothing to close
        return b

    def waits_for(self, b, start, end):
        """The restart waits while what start() began is on its way, and goes on after end()."""
        self.addCleanup(end)                                 # a failure here must not leave the thread behind
        start()
        assert b.restart.start("kim")[0] == 200
        b.tick()
        b.tick()
        assert not b.restart.leaving, "it would be cut off"
        end()
        for _ in range(200):
            b.tick()
            if b.restart.leaving:
                return
            time.sleep(0.02)
        raise AssertionError("it still waits")

    def test_it_waits_for_a_merge_that_is_being_decided(self):
        asked, go, ops = threading.Event(), threading.Event(), []

        def api(*a, **kw):
            asked.set()
            go.wait(20)
            raise OSError("made up")

        def opened():
            assert cd.on_mr_opened({"project": "home/docs", "iid": 7}, cd.WORKER_BRANCH_PREFIX + "x-12345678", comment=lambda *a: None,
                                   dm_ops=lambda text, subject=None: ops.append(text), api=api) == "started"
            assert asked.wait(5), ops
        with patch.dict(os.environ, {"AUTO_MERGE_REPOS": "home/docs", "CD_MR_AUTHOR": "eph-bot"}), \
                patch.object(cd, "_token", lambda: "synthetic"):
            self.waits_for(self.broker(), opened, go.set)
        assert len(ops) == 1 and "NOT" not in ops[0] and "not auto-merging" in ops[0], "somebody was told what came of it"

    def test_it_waits_for_a_pipeline_that_is_handed_on(self):
        """The real webhook: GitLab has its 200 and doesn't send the event again."""
        b, asked, go = self.broker(), threading.Event(), threading.Event()
        server = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()

        def hook():
            r = urllib.request.Request("http://127.0.0.1:%d/webhooks/gitlab" % server.server_port, b'{"object_kind": "pipeline"}',
                                       {"X-Gitlab-Token": "synthetic-hook"})
            with urllib.request.urlopen(r, timeout=5) as answer:
                assert answer.status == 200
            assert asked.wait(5)
        with patch.dict(os.environ, {"CD_ENABLED": "1", app.forge.GITLAB_WEBHOOK_TOKEN_ENV: "synthetic-hook"}), \
                patch.object(app, "BROKER", b), patch.object(cd, "handle_pipeline", lambda *a, **kw: asked.set() or go.wait(20)):
            self.waits_for(b, hook, go.set)

    def test_it_waits_for_a_result_that_is_being_posted_but_not_for_its_next_try(self):
        b, asked, go, up, now = self.broker(), threading.Event(), threading.Event(), [False], [1000.0]
        results = b.adapter.results
        results._clock = lambda: now[0]

        def send(*a):
            if up[0]:
                asked.set()
                go.wait(20)
            return up[0]
        results._send = send
        results.post("vikunja:task:9141", "<p>made-up result</p>", "run-1")

        def due():
            up[0], now[0] = True, now[0] + 60
            b.tick()
            assert asked.wait(5)
        self.waits_for(b, due, go.set)
        assert b.state.get("result_comments") == {}, "posted once, and nothing is owed"
        b = self.restart(b)
        b.adapter.results._send = lambda *a: False
        b.adapter.results.post("vikunja:task:9142", "<p>made-up result</p>", "run-2")
        b.restart.start("kim")
        b.tick()
        assert b.restart.leaving and b.state.get("result_comments"), "the journal has it, the next process tries again"

    def test_a_broken_journal_refuses_the_restart(self):
        b = self.broker()
        with patch.object(b.state, "get", side_effect=app.StateError("journal I/O failed")):
            code, out = b.restart.start("kim")
        assert code == 409 and "can't be saved" in out["error"] and b.restart.going is None

    def test_no_button_without_something_that_starts_it_again(self):
        b = self.broker()
        for mode, manager, possible in (("off", True, False), ("on", False, True), ("auto", True, True), ("auto", False, False), ("", False, False)):
            with patch.dict(os.environ, {"BROKER_RESTART_BUTTON": mode}), patch.object(restart, "_systemd_starts_again", lambda: manager):
                b.restart._manager = (float("-inf"), False)
                assert b.restart.status()["possible"] is possible, (mode, manager)
                if not possible:
                    assert b.restart.start("kim")[0] == 409 and not b.drain_status()["enabled"]

    def test_main_leaves_with_the_code_only_for_a_restart(self):
        for modules in ([], ["made-up"]):
            for asked in (False, True):
                b, codes = self.broker(), []

                def serve():
                    if asked:
                        assert b.restart.start("kim")[0] == 200
                        b.tick()
                with patch.object(app, "BROKER", None), patch.object(app, "Broker", return_value=b), \
                        patch.object(app.modhost, "Host") as host, patch.object(app, "ThreadingHTTPServer") as server, \
                        patch.object(app.signal, "signal"), patch.object(app, "_tick_loop"), \
                        patch.object(app, "_sweep_stale_inbox_chat_mcp_configs"), patch.object(app, "_sweep_stale_thread_dirs"), \
                        patch.object(app.test_environment, "sweep_tmpdirs"), \
                        patch.object(b.liveness, "start"), patch.object(b.zulip_wake, "start"), \
                        patch.object(restart.logging, "shutdown"), patch.object(restart.os, "_exit", codes.append):
                    host.return_value.modules = modules
                    server.return_value.serve_forever.side_effect = serve
                    app.main()
                    assert host.return_value.stop.called is bool(modules)
                assert codes == ([75] if asked else []), (modules, asked, codes)
                b.state.close()
                self.brokers.remove(b)
                os.remove(self.path)                         # the next one starts without this restart

    def test_the_request(self):
        b = self.broker()
        assert settings_edit and restart.answer(b, {"do": "fly"}, "kim", True)[0] == 400
        assert restart.answer(b, {"do": "start"}, "kim", True)[1]["going"] and b.state.get("restart")["by"] == "kim"
        assert not restart.answer(b, {"do": "cancel"}, "kim", True)[1]["going"]


class ManagerTests(unittest.TestCase):

    def test_what_systemd_says(self):
        assert restart._unit("0::/system.slice/eph-broker.service\n") == ("eph-broker.service", False)
        assert restart._unit("0::/user.slice/user-7.slice/user@7.service/app.slice/broker.service") == ("broker.service", True)
        assert restart._unit("0::/user.slice/user-7.slice/session-2.scope") == ("", False)
        for policy, extra, again in (("on-failure", "", True), ("always", "", True), ("no", "", False), ("on-abort", "", False),
                                     ("on-failure", "SuccessExitStatus=75", False), ("always", "RestartPreventExitStatus=1 75", False)):
            assert restart._starts_again("MainPID=12\nRestart=%s\n%s" % (policy, extra), 12) is again, (policy, extra)
        assert not restart._starts_again("MainPID=13\nRestart=always", 12), "the unit runs something else that started this one"


class ProcessTests(unittest.TestCase):
    """The real program, with this test in the place of the service manager."""

    def test_it_leaves_with_a_code_that_counts_as_a_failure_and_works_again(self):
        with tempfile.TemporaryDirectory() as d, socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
            s.close()
            env = {**os.environ, "HOME": d, "TMPDIR": d, "PORT": str(port), "BROKER_STATE_PATH": d + "/state.sqlite3", "EVENTS_LOG": d + "/events.jsonl",
                   "BROKER_RESTART_BUTTON": "on", "BROKER_ACTIONS_ENABLED": "1", "BROKER_ACTIONS_PROXY_SECRET": "synthetic-proxy-secret",
                   "BROKER_ACTIONS_GROUP": "ops", "BROKER_STREAM_USER_HEADER": "X-Auth-User",
                   "BROKER_STREAM_GROUPS_HEADER": "X-Auth-Groups", "BROKER_ACCESS_ADMIN": "person:kim", "WORKER_SANDBOX": "off", "TICK": "0.1"}
            head = {"X-Broker-Proxy-Secret": "synthetic-proxy-secret", "X-Broker-Action": "1", "Content-Type": "application/json",
                    "X-Auth-User": "kim", "X-Auth-Groups": "ops"}

            def ask(body=None):
                r = urllib.request.Request("http://127.0.0.1:%d/actions/setup-restart" % port, json.dumps(body).encode() if body else None, head)
                for _ in range(200):
                    try:
                        with urllib.request.urlopen(r, timeout=5) as got:
                            return json.load(got)
                    except urllib.error.HTTPError as e:
                        raise AssertionError((e.code, e.read(), Path(d, "log").read_text()[-600:]))
                    except OSError:
                        time.sleep(0.1)
                raise AssertionError("no answer: " + Path(d, "log").read_text()[-3000:])

            def start():
                return subprocess.Popen([sys.executable, str(REPO / "app.py")], env=env, cwd=d, stdout=subprocess.DEVNULL,
                                        stderr=open(d + "/log", "a"))
            p = start()
            try:
                first = ask()
                assert first["possible"] and first["saved"] and not first["going"], first
                assert ask({"do": "start"})["going"]
                assert p.wait(20) == restart.EXIT_CODE
                p = start()
                again = ask()
                assert again["boot"] != first["boot"] and not again["going"], again
                with urllib.request.urlopen("http://127.0.0.1:%d/health" % port, timeout=5) as r:
                    assert json.load(r)["drain"]["enabled"] is False, "it takes work again"
            finally:
                p.send_signal(signal.SIGTERM)
                p.wait(20)


if __name__ == "__main__":
    unittest.main()

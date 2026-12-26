#!/usr/bin/env python3
"""Signed actions from another box (fleetctl/api_actions.py): each action, what is refused, repeated ids, and a crash
between saving a request and acting on it. The parts are the real ones of the launcher, clear and restart suites, on their
fake runtimes; the last cases ask the real `python3 -m fleetctl serve`."""
import http.client
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_fleetctl_restarts as TR     # first: it points the broker at the tests' own config
import test_fleetctl_clear as TC
import test_fleetctl_launcher as TL
import test_fleetctl_service as TV
from fleetctl import api_actions as X
from fleetctl import fleet_api as A
from fleetctl import service as V
from fleetctl.tmux import TmuxRuntime

LOG = "eph-broker.fleetctl.api_actions"
PROMPT = "Do the job, and keep this sentence out of the log."
ID = "request-%d"


class Case(TL.Case):
    """An Actions over a temp folder. `parts` is what the service would have running."""

    def setUp(self):
        super().setUp()
        self.parts, self.count = V.OFF, 0
        self.actions = self.process()
        self.enter(patch.object(X.launcher, "from_env", self.launcher))

    def process(self, *allowed):
        """The Actions of a newly started service."""
        actions = X.Actions(self.path("state"), "FLEET_KEY", lambda: self.parts)
        actions.allowed = frozenset(allowed or X.ACTIONS)
        return actions

    def post(self, action, name="job-a", request_id=None, actions=None, **body):
        self.count += request_id is None
        body["id"] = request_id or ID % self.count
        if action == "start":
            body = dict(dict(name=name, harness="claude-code", folder=self.path("roots/job"), prompt=PROMPT,
                             model="large-model"), **body)
            name = None
        return (actions or self.actions).post(action, name, json.dumps(body).encode())

    def outcome(self, *args, **kw):
        """Post, wait for the end, and return (outcome, reason)."""
        code, answer = self.post(*args, **kw)
        self.assertEqual((code, answer["outcome"]), (202, "running"), answer)
        code, answer = TV.wait_for(lambda: [self.actions.get(answer["id"])] if self.actions.get(answer["id"])[0] != 202
                                   else None, "the outcome")[0]
        self.assertEqual((code, answer["ok"]), (200, True))
        return answer["outcome"], answer["reason"]

    def prompts(self):
        folder = self.path("state/api-prompts")
        return sorted(os.listdir(folder)) if os.path.isdir(folder) else []


class StartStop(Case):
    def test_start_and_stop(self):
        with self.assertLogs("eph-broker", "INFO") as logs:
            self.assertEqual(self.outcome("start"), ("ok", "started"))
            (name, command, cwd, _), = self.runtime.spawns
            self.assertEqual((name, cwd), ("job-a", self.path("roots/job")))
            path = self.path("state/api-prompts/job-a.request-1.md")
            self.assertEqual(command[-3:], ["--model", "large-model", "Read " + path])
            self.assertEqual((Path(path).read_text(), os.stat(path).st_mode & 0o777), (PROMPT, 0o600))
            self.assertEqual(self.outcome("start")[0], "refused")       # the name is taken; its prompt must survive that
            self.assertEqual(self.prompts(), ["job-a.request-1.md"])
            self.assertEqual(self.outcome("stop"), ("ok", "stopped"))
        self.assertEqual((self.runtime.kills, os.listdir(self.folder), self.prompts()), (["job-a"], [], []))
        text = "\n".join(logs.output)
        self.assertIn("FLEET_KEY asks for a start of job-a (request request-1)", text)
        self.assertIn("start of job-a for FLEET_KEY (request request-1): ok: started", text)
        self.assertNotIn(PROMPT, text)
        self.assertNotIn(PROMPT, "".join(p.read_text() for p in Path(self.path("state/api-requests")).iterdir()))

    def test_refused_and_unclear(self):
        self.assertIn("not below", self.outcome("start", folder=self.path("outside"))[1])
        self.assertEqual(self.outcome("stop")[0], "refused")            # nothing of that name
        self.assertEqual(self.outcome("stop", "builder")[0], "refused")     # an agent of the registry file
        self.templates["codex"]["row"] = {"run_as": "helper"}
        self.assertIn("another account", self.outcome("start", harness="codex")[1])
        self.assertEqual((self.runtime.spawns, self.prompts()), ([], []))
        self.runtime.error = TL.SessionError("outcome may be indeterminate")
        self.assertEqual(self.outcome("start")[0], "unclear")
        self.assertEqual(len(self.prompts()), 1, "it may be running, so it keeps its prompt")
        self.runtime.state = lambda name: True                          # it does not go away
        self.assertEqual(self.outcome("stop")[0], "unclear")
        with patch.object(X.launcher, "from_env", lambda: None):
            self.assertEqual(self.outcome("start", "job-b"), ("refused", "FLEETCTL_LAUNCH_PATH is not set"))
        with patch.object(X.launcher, "from_env", lambda: 1 / 0):
            self.assertEqual(self.outcome("start", "job-b"), ("unclear", "internal error (ZeroDivisionError)"))

    def test_a_second_start_or_stop_of_a_name_under_way(self):
        entered, go, start = threading.Event(), threading.Event(), X.launcher.Launcher.start
        self.addCleanup(go.set)

        def slow(launch, spec):
            entered.set()
            go.wait(30)
            return start(launch, spec)
        with patch.object(X.launcher.Launcher, "start", slow):
            self.assertEqual(self.post("start")[0], 202)
            self.assertTrue(entered.wait(30))
            for action in ("stop", "start"):
                self.assertEqual(self.outcome(action), ("refused", "a start or stop of it is under way"))
            self.assertEqual(self.outcome("stop", "job-b")[0], "refused")
            go.set()
            TV.wait_for(lambda: self.actions.get("request-1")[0] == 200, "the start")
        self.assertEqual(self.actions.get("request-1")[1]["outcome"], "ok")
        self.assertEqual(self.prompts(), ["job-a.request-1.md"])
        self.assertEqual(self.outcome("stop"), ("ok", "stopped"))

    def test_a_bad_sessions_folder(self):
        os.chmod(self.folder, 0o777)
        outcome, reason = self.outcome("start")
        self.assertEqual((outcome, self.prompts()), ("refused", []))
        self.assertIn("others can write", reason)
        os.chmod(self.folder, 0o700)
        with patch.dict(os.environ, FLEETCTL_SESSIONS_DIR=self.path("missing")):
            self.assertEqual((self.outcome("start")[0], self.prompts()), ("refused", []))
        self.assertEqual(self.runtime.spawns, [])
        for error in (OSError(5, "disk"), X.RegistryError("bad")):      # the same errors once the launch was tried
            with self.subTest(error):
                self.runtime.error = error
                self.assertEqual((self.outcome("start")[0], len(self.prompts())), ("unclear", 1))
                self.assertEqual((self.outcome("stop"), self.prompts()), (("ok", "stopped"), []))

    def test_a_failed_start_that_cannot_be_undone(self):
        for error in (OSError(28, "disk full"), X.launcher.LaunchError("disk full")):
            with self.subTest(error), patch.object(X.launcher.Launcher, "_write_row", side_effect=error), \
                    patch.object(TL.leases.FileLease, "release", side_effect=X.LeaseError("cannot write")):
                outcome, reason = self.outcome("start")
            self.assertEqual((outcome, len(self.prompts()), os.listdir(self.folder)), ("unclear", 1, [".job-a.lease"]))
            for text in ("disk full", "cannot write", "run `fleetctl stop job-a`"):
                self.assertIn(text, reason)
                self.assertIn(text, self.sink.sent[-1][1])
            self.assertEqual(self.outcome("stop"), ("ok", "stopped"))
            self.assertEqual((self.prompts(), os.listdir(self.folder), self.store.list()), ([], [], []))
        self.assertEqual(self.runtime.spawns, [])

    def test_a_stop_that_cannot_free_the_bot_name(self):
        with patch.object(X.launcher, "json", Mock(wraps=json, dump=Mock(side_effect=OSError(28, "disk full")))), \
                patch.object(TL.leases.FileLease, "release", side_effect=X.LeaseError("cannot write")):
            outcome, reason = self.outcome("start")
        self.assertEqual(outcome, "unclear")
        self.assertIn("once the bot name is free, run `fleetctl stop job-a`", reason)
        outcome, reason = self.outcome("stop")
        self.assertEqual(outcome, "unclear")
        self.assertIn('delete the entry "spare-1"', reason)
        self.write("leases/leases.json", {"version": 1, "leases": {}})
        self.assertEqual((self.outcome("stop"), self.prompts(), os.listdir(self.folder)), (("ok", "stopped"), [], []))

    def test_a_lease_nobody_has_the_token_of(self):
        error = TL.leases.LeaseUnclear("cannot write", "spare-1")
        with patch.object(TL.leases.FileLease, "acquire", side_effect=error):
            outcome, reason = self.outcome("start")
        self.assertEqual((outcome, len(self.sink.sent)), ("unclear", 1))
        self.assertIn('delete the entry "spare-1"', reason)
        self.store.acquire("job-a")
        outcome, reason = self.outcome("stop")
        self.assertEqual(outcome, "unclear")
        self.assertIn('delete the entry "spare-1"', reason)

    def test_an_error_on_closing_the_claim_file_does_not_hide_how_the_start_went(self):
        claim = X.launcher.Launcher._claim

        class Claim:
            def __init__(self, *args):
                self.file = claim(*args)
                self.fileno = self.file.fileno

            def close(self):
                self.file.close()
                raise OSError(5, "disk")
        with patch.object(X.launcher.Launcher, "_claim", staticmethod(Claim)):
            for error, outcome in ((None, "ok"), (TL.SessionError("indeterminate"), "unclear")):
                with self.subTest(outcome):
                    self.runtime.error = error
                    self.assertEqual((self.outcome("start")[0], len(self.prompts())), (outcome, 1))
                    self.assertEqual(self.outcome("stop"), ("ok", "stopped"))

    def test_a_stop_whose_clean_up_failed_is_finished_by_a_second_one(self):
        cleaned = self.path("cleaned")
        for name, body in (("prepare", "echo '{\"env\": {}}'"), ("cleanup", "exit 4")):
            os.chmod(self.write(name, "#!/bin/sh\n%s\n" % body), 0o700)
        with patch.dict(os.environ, EXEC_GATE="exec", EXEC_GATE_PREPARE_COMMAND=self.path("prepare"),
                        EXEC_GATE_CLEANUP_COMMAND=self.path("cleanup")):
            self.assertEqual(self.outcome("start"), ("ok", "started"))
            outcome, reason = self.outcome("stop")
            self.assertEqual((outcome, self.runtime.alive, os.listdir(self.folder)), ("unclear", set(), [".job-a.lease"]))
            self.assertRegex(reason, "clean-up failed .*exited 4.*Run `fleetctl stop job-a` again")
            self.write("cleanup", "#!/bin/sh\ntouch %s\n" % cleaned)
            self.assertEqual(self.outcome("stop"), ("ok", "stopped"))
        self.assertTrue(os.path.exists(cleaned))
        self.assertEqual((os.listdir(self.folder), self.store.list(), self.prompts()), ([], [], []))

    def test_a_tmux_timeout_does_not_show_the_environment(self):
        value, commands = "made-up-template-value", []
        self.templates["claude-code"]["env"]["EXTRA"] = value
        self.runtime = TmuxRuntime(socket=self.path("tmux.sock"))

        def run(runtime, args):
            if "new-session" in args:
                commands.append(" ".join(args))
                raise subprocess.TimeoutExpired(args, runtime.timeout_s)
            return subprocess.CompletedProcess(args, 1, b"", b"no server running on " + runtime.socket.encode())
        with patch.object(TmuxRuntime, "_run", run), self.assertLogs("eph-broker", "INFO") as logs:
            outcome, reason = self.outcome("start")
        self.assertEqual(outcome, "refused")
        self.assertIn("timed out after 5 s", reason)
        self.assertIn(value, commands[0])
        for text in (json.dumps(self.actions.get("request-1")), Path(self.path("state/api-requests/request-1.json")).read_text(),
                     "\n".join(logs.output)):
            self.assertIn("timed out after 5 s", text)
            self.assertNotIn(value, text)

    def test_bad_bodies(self):
        for extra in ("argv", "launch_cmd", "command", "stop_cmd", "env", "row", "run_as"):
            with self.subTest(extra):
                self.assertEqual(self.post("start", **{extra: "touch /tmp/x"})[0], 400)
                self.assertEqual(self.post("stop", **{extra: "touch /tmp/x"})[0], 400)
        for change in (dict(name="../x"), dict(name="a\nb"), dict(prompt=" "), dict(prompt="\ud800"), dict(harness=None),
                       dict(prompt=["x"]), dict(request_id="short"), dict(request_id="../../../x")):
            with self.subTest(change):
                self.assertEqual(self.post("start", **change)[0], 400)
        for raw in (b"", b"[]", b"{", b"\xff", b"[" * 100000, b'{"id": "request-1"}'):
            self.assertEqual(self.actions.post("start", None, raw)[0], 400)
        for name, extra, logged in (
                ("a b", {}, "a clear (request request-9), answered 400"),
                ("a@b", {"env": "x"}, "a clear (request request-9), answered 400"),
                ("a@b", {}, "a clear of a@b (request request-9), answered 403"),
                ("a@b", {"request_id": "bad\nrequest"}, "a clear, answered 400")):      # not an id, so not in the log
            with self.assertLogs(LOG, "WARNING") as logs:
                self.post("clear", name, actions=self.process("stop"), **dict({"request_id": "request-9"}, **extra))
            self.assertIn(logged, logs.output[0])
        self.assertEqual((self.runtime.spawns, os.path.exists(self.path("state"))), ([], False))


class Ids(Case):
    def test_the_same_id_acts_once_also_after_a_restart(self):
        self.assertEqual(self.outcome("start")[0], "ok")
        for actions in (self.actions, self.process(), self.process("clear")):
            code, answer = self.post("start", request_id="request-1", actions=actions)
            self.assertEqual((code, answer), (200, dict(ok=True, id="request-1", action="start", name="job-a", outcome="ok",
                                                        reason="started", bus_name="spare-1")))
            self.assertEqual(self.post("start", request_id="request-1", actions=actions, prompt="other")[0], 409)
            self.assertEqual(self.post("stop", request_id="request-1", actions=actions)[0], 409)
        self.assertEqual((len(self.runtime.spawns), self.runtime.kills), (1, []))

    def test_a_crash_between_saving_and_acting(self):
        work = []
        with patch.object(X.Actions, "_work", lambda *args: work.append(args)):
            self.assertEqual(self.post("start")[0], 202)
            self.assertEqual(self.post("start", request_id="request-1")[1]["outcome"], "running")
        after = self.process()
        for code, answer in (after.get("request-1"), self.post("start", request_id="request-1", actions=after)):
            self.assertEqual((code, answer["outcome"], answer["reason"]), (200, "unclear", X.CUT_OFF))
        self.assertEqual((len(work), self.runtime.spawns), (1, []))

    def test_a_record_that_cannot_be_read_or_saved(self):
        self.assertEqual(self.outcome("start")[0], "ok")
        self.write("state/api-requests/request-1.json", "")
        with self.assertLogs(LOG, "ERROR"):
            self.assertEqual(self.post("start", request_id="request-1")[1]["outcome"], "unclear")
        with patch.object(X, "write_json", side_effect=OSError(28, "disk full")), self.assertLogs(LOG, "ERROR"):
            self.assertEqual(self.post("stop")[0], 503)
        self.assertEqual((len(self.runtime.spawns), self.runtime.kills), (1, []))
        self.assertEqual(self.actions.get("request-9")[0], 404)
        self.assertEqual(self.actions.get("../api-requests/request-1")[0], 404)

    def test_actions_that_are_not_allowed(self):
        for action in X.ACTIONS:
            actions = self.process(*(set(X.ACTIONS) - {action}))
            self.assertEqual(self.post(action, actions=actions)[0], 403)
        self.assertEqual((self.runtime.spawns, os.path.exists(self.path("state"))), ([], False))
        for value, allowed in (("", ()), ("clear, stop", ("clear", "stop")), ("restart", ("restart",))):
            with patch.dict(os.environ, FLEETCTL_API_ACTIONS=value):
                self.assertEqual(X.allowed_from_env(), set(allowed))
        with patch.dict(os.environ, FLEETCTL_API_ACTIONS="clear,all"), self.assertLogs(LOG, "ERROR"):
            self.assertEqual(X.allowed_from_env(), set())

    def test_the_number_of_running_requests_is_limited(self):
        go = threading.Event()
        self.addCleanup(go.set)
        with patch.object(X, "MAX_RUNNING", 1), patch.object(X.Actions, "_clear", lambda *a: go.wait(30) and ("ok", "")):
            self.assertEqual((self.post("clear")[0], self.post("clear")[0]), (202, 503))
        go.set()
        TV.wait_for(lambda: self.actions.get("request-1")[0] == 200, "the first one")
        self.assertEqual(self.actions.get("request-2")[0], 404)


class ClearRestart(Case):
    def clear(self, pane=None, name="agent-a", rows=None, before=None):
        driver = TC.driver(pane or TC.FakePane(), rows)[0]
        if before:
            before(driver)
        self.parts = V.Parts(None, driver, None)
        return self.outcome("clear", name)

    def test_clear_and_its_cooldown(self):
        pane = TC.FakePane()
        self.assertEqual(self.clear(pane)[0], "ok")
        self.assertEqual(pane.submitted, ["/clear", TC.NUDGE])
        outcome, reason = self.outcome("clear", "agent-a")
        self.assertEqual((outcome, pane.submitted.count("/clear")), ("refused", 1))
        self.assertIn("cooling down", reason)

    def test_every_refusal_of_a_clear(self):
        dialog = TC.FakePane()
        dialog.dialog = True

        def broken(what, attribute):
            return lambda driver: setattr(getattr(driver, what), attribute, lambda *a: 1 / 0)
        for reason, case in (
                ("not a session on this host", dict(name="agent-b")),
                ("stood down", dict(rows=[TC.row("agent-a", stood_down=True)])),
                ("unsupported", dict(rows=[TC.row("agent-a", harness="other")])),
                ("registry could not be read", dict(before=broken("loader", "load"))),
                ("already running", dict(before=lambda driver: driver.hold("agent-a"))),
                ("not idle", dict(pane=TC.FakePane(busy_forever=True))),
                ("foreground process", dict(pane=TC.FakePane(command="bash"))),
                ("", dict(pane=TC.FakePane(dead=True))), ("", dict(pane=dialog)),
                ("did not hold exactly", dict(pane=TC.FakePane(echo="/clea"))),
                ("did not come back", dict(pane=TC.FakePane(clear_breaks=True))),
                ("still in the prompt", dict(pane=TC.FakePane(enter_ignored=5)))):
            with self.subTest(reason or case):
                outcome, why = self.clear(**case)
                self.assertEqual(outcome, "refused")
                self.assertTrue(why)
                self.assertIn(reason, why)
        # A bug in the middle: the agent may have been cleared.
        self.assertEqual(self.clear(before=broken("gate", "deliver")), ("unclear", "internal error (ZeroDivisionError)"))

    def test_parts_that_are_off(self):
        self.assertEqual(self.outcome("clear", "agent-a"), ("refused", "the clear driver is off"))
        self.assertEqual(self.outcome("restart", "agent-a"), ("refused", "the supervise loop is off"))

    def restart(self, rig, now, name="agent-a"):
        self.parts = V.Parts(rig.sup, None, None)
        self.assertEqual(self.post("restart", name)[0], 202)
        TV.wait_for(lambda: rig.sup._requests, "the queued restart")
        rig.sweep(now)
        answer = TV.wait_for(lambda: self.actions.get(ID % self.count)[0] == 200 and self.actions.get(ID % self.count)[1],
                             "the outcome")
        return answer["outcome"], answer["reason"]

    def test_restart_and_its_limits(self):
        rig = TR.Rig(TR.TS._row("agent-a"), TR.TS._row("agent-b", stood_down=True))
        self.assertEqual(self.restart(rig, 1000), ("ok", "restarted"))
        self.assertEqual(rig.rt.kills, ["agent-a"])
        rig.sweep(1030)
        self.assertIn("restarted on request less than", self.restart(rig, 1060)[1])
        self.assertEqual(self.restart(rig, 1090, "agent-b"), ("refused", "the session is stood down"))
        self.assertEqual(rig.rt.kills, ["agent-a"])

    def test_restart_that_fails_or_waits(self):
        rig = TR.Rig(TR.TS._row("agent-a", restart_cmd=TR.COMMAND))
        rig.code = 1
        self.assertEqual(self.restart(rig, 1000), ("unclear", "its restart command failed"))
        with patch.object(rig.sup, "_restart", side_effect=ZeroDivisionError):
            rig.sup.restarts.interval_s = 0
            self.assertEqual(self.restart(rig, 1400), ("unclear", "internal error (ZeroDivisionError)"))
        rig.ask()
        self.assertEqual(self.outcome("restart", "agent-a"), ("refused", "a restart of it is already waiting"))
        with patch.object(X, "RESTART_WAIT_S", 0.05):
            self.assertEqual(self.outcome("restart", "agent-b")[0], "unclear")

    def test_restart_that_ends_the_agent_but_does_not_start_it(self):
        rig = TR.Rig(TR.TS._row("agent-a"))
        rig.rt.fail.add("agent-a")
        self.assertEqual(self.restart(rig, 1000), ("unclear", "ended the session, but it has not started again yet"))
        self.assertEqual((rig.rt.kills, len(rig.rt.spawns)), (["agent-a"], 1))
        self.assertTrue(rig.sup.coming_up("agent-a"), "still followed, and paged when it stays away")


class Serving(TV.Serve):
    """The real `serve` command. Only the helpers of the parent are wanted here, not its cases."""
    for _name in [n for n in dir(TV.Serve) if n.startswith("test_")]:
        locals()[_name] = None
    del _name

    def setUp(self):
        super().setUp()
        self.key = secrets.token_hex(32)

    def client(self):
        return A.Client("http://127.0.0.1:%d" % self.port, "box-a", self.key.encode(), timeout_s=20)

    def status_of(self, call, *args):
        with self.assertRaises(A.FleetApiError) as e:
            call(*args)
        return e.exception.status

    def test_off_by_default(self):
        self.configure(**self.all_on(FLEETCTL_API_KEY_ENV="FLEET_KEY"))
        self.up(FLEET_KEY=self.key)
        for action in ("stop", "clear", "restart"):
            self.assertEqual(self.status_of(self.client().act, "request-1", action, "agent-a"), 403)
        start = self.client().start
        self.assertEqual(self.status_of(start, "request-1", "job-a", "codex", "/srv/job", PROMPT), 403)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        self.addCleanup(conn.close)         # the length alone refuses it, before anything is read
        conn.request("POST", A.SESSIONS_PATH, headers={"Content-Length": str(X.MAX_BODY_BYTES + 1)})
        self.assertEqual(conn.getresponse().status, 413)
        self.assertEqual(self.status_of(self.client().request, "request-1"), 404)
        self.assertEqual(self.status_of(self.client().act, "request-1", "compact", "agent-a"), 404)
        self.assertEqual(self.status_of(self.client().act, "request-1", "clear", "a@b"), 403, "a name, so not a 400")
        stranger = self.client()
        stranger.key = b"x" * 32
        self.assertEqual(self.status_of(stranger.act, "request-1", "clear", "agent-a"), 401)
        self.assertEqual(self.status_of(stranger.request, "request-1"), 401)

    def test_a_killed_service_answers_unclear_and_does_not_act_again(self):
        # The first sweep is over at once and the next is far away, so the restart stays queued until the kill.
        self.configure(**self.all_on(FLEETCTL_API_KEY_ENV="FLEET_KEY", FLEETCTL_API_ACTIONS="restart,start",
                                     FLEETCTL_SUPERVISE_PERIOD_S=600))
        p = self.up(FLEET_KEY=self.key)
        TV.wait_for(lambda: self.health()["fleetctl"]["supervise"]["last_sweep_age_s"] is not None, "the first sweep")
        self.assertEqual(self.client().act("request-1", "restart", "agent-a")["outcome"], "running")
        self.assertEqual(self.client().start("request-2", "job-a", "codex", "/srv/job", PROMPT)["outcome"], "running")
        done = TV.wait_for(lambda: self.client().request("request-2")["outcome"] != "running" and
                           self.client().request("request-2"), "the start")
        self.assertEqual((done["outcome"], done["reason"]), ("refused", "FLEETCTL_LAUNCH_PATH is not set"))
        log = self.log.read_text()
        self.assertNotIn(PROMPT, log)
        self.assertNotIn(self.key, log)
        p.kill()
        p.wait()
        self.up(FLEET_KEY=self.key)
        self.assertEqual(self.client().request("request-1")["outcome"], "unclear")
        self.assertEqual(self.client().act("request-1", "restart", "agent-a")["outcome"], "unclear")
        self.assertEqual(self.client().request("request-2"), done)
        self.assertNotIn("asks for a", self.log.read_text())

    def test_nothing_is_taken_during_a_reload(self):
        with self.env(FLEETCTL_ROLE="separate", FLEETCTL_API_ACTIONS="clear"):
            service = V.Service(os.environ)
            service._show(V.OFF)
            self.assertEqual(service.actions.allowed, {"clear"})
            service.signals.put(V.signal.SIGHUP)
            answers = []

            def reload():
                answers.append(service.act(("clear", "agent-a"), b'{"id": "request-1"}'))
                service.stopping = True
            service.reload = reload
            service.run()
            self.assertEqual(answers[0][0], 503)
            self.assertFalse(service.reloading)


if __name__ == "__main__":
    unittest.main()

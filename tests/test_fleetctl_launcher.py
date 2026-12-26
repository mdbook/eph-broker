#!/usr/bin/env python3
"""fleetctl's launcher (fleetctl/launcher.py): a start and stop per harness, a failure at every step with its undo, unclear
outcomes, and what reaches the agent. The registry, leases and files are real, in a temp folder; the session runtime is a
fake. The Hermes gateway is a small script. One case uses a real tmux on a throwaway socket and skips without tmux."""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fleetctl import __main__ as cli
from fleetctl import launcher as L
from fleetctl import leases, models, registry
from fleetctl.mode import FileModeSource
from fleetctl.runtime import PaneFacts, SessionError, SessionRuntime
from fleetctl.tmux import TmuxRuntime

IDLE_PANE = (ROOT / "tests/fixtures/panes/claude-code/idle-ruled.txt").read_text()
SECRET = "made-up-broker-value"  # gitleaks:allow (made-up test value)
# Notes its arguments, folder and environment, then says it is up. The file also passes for a Codex driver's status.json.
AGENT = """#!%s
import json, os, sys, time
out = sys.argv[1]
with open(out + ".tmp", "w") as f:
    json.dump({"argv": sys.argv[2:], "cwd": os.getcwd(), "env": dict(os.environ), "updated": int(time.time()) + 1}, f)
os.rename(out + ".tmp", out)
if "--stay" in sys.argv:
    import time
    time.sleep(60)
""" % sys.executable


class Runtime(SessionRuntime):
    def __init__(self):
        super().__init__()
        self.alive, self.spawns, self.kills = set(), [], []
        self.command, self.dies, self.error, self.state = "claude", False, None, None

    def has_session(self, name):
        return name in self.alive

    def session_state(self, name):
        return self.state(name) if self.state else name in self.alive

    def spawn(self, name, command, cwd=None, env=None, scope=None, start_server=True):
        assert start_server is False and env is None
        self.spawns.append((name, command, cwd, scope))
        if self.error:
            raise self.error
        if not self.dies:
            self.alive.add(name)

    def kill(self, name):
        self.kills.append(name)
        self.alive.discard(name)
        return True

    def pane_facts(self, name):
        return PaneFacts(False, 1, self.command, 200, 50, "/")

    def capture_styled(self, name):
        return IDLE_PANE

    capture_pane = send_keys = send_literal = None


class Sink:
    def __init__(self):
        self.sent = []

    def escalate(self, text, subject):
        self.sent.append((subject, text))
        return True


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="eph-launch-")
        self.addCleanup(tmp.cleanup)
        self.dir = os.path.realpath(tmp.name)
        self.folder = self.path("sessions")
        for name in ("sessions", "roots", "roots/job", "outside"):
            os.mkdir(self.path(name), 0o700)
        self.write("registry.json", {"sessions": [
            {"name": "builder", "host": "box-a", "cwd": "/srv/builder", "launch_cmd": "run builder"}]})
        self.pool("spare-1")
        self.write("prompt.md", "Do the job.")
        self.agent, self.up = self.path("agent"), self.path("up")
        self.write("agent", AGENT)
        os.chmod(self.agent, 0o700)
        self.templates = {
            "claude-code": {"argv": ["claude", ["--model", "{model}"], ["--effort", "{effort}"], "Read {prompt_file}"],
                            "env": {"BOT_ENV": "{bot_env}"}},
            "codex": {"account_argv": ["as-account", "helper"], "argv": ["codex", "-m", "{model}", "{prompt_file}"]},
            "hermes": {"argv": [self.agent, self.up, "{name}", "{prompt_file}"], "stop_argv": ["rm", "-f", self.up],
                       "row": {"hermes_health_url": "http://127.0.0.1:9/{name}", "hermes_socket": "/run/{name}.sock"}}}
        self.runtime, self.sink, self.now = Runtime(), Sink(), 0.0
        self.policy = self.mode = None
        self.enter(patch.dict(os.environ, {
            "BROKER_HOST": "box-a", "FLEETCTL_REGISTRY_PATH": self.path("registry.json"), "FLEETCTL_MODE_PATH": "",
            "FLEETCTL_SESSIONS_DIR": self.folder, "BROKER_HMAC_SECRET": SECRET, "GITLAB_MR_TOKEN": SECRET}))
        self.enter(patch("fleetctl.hermes.alive", lambda row: os.path.exists(self.up)))
        for key in [k for k in os.environ if k.startswith("EXEC_GATE") or k == "FLEETCTL_REQUIRE_GATE"]:
            del os.environ[key]                         # the patch above puts them back
        registry._told.clear()

    def enter(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def path(self, name):
        return os.path.join(self.dir, name)

    def write(self, name, data):
        Path(self.path(name)).write_text(data if isinstance(data, str) else json.dumps(data))
        return self.path(name)

    def pool(self, *names):
        self.write("pool.json", {"identities": [{"name": n, "bot_env": "/bots/%s.bot" % n} for n in names]})

    def sleep(self, seconds):
        self.now += seconds

    def launcher(self):
        self.store = leases.FileLease(self.path("pool.json"), self.path("leases"))
        path = self.write("launch.json", {"roots": [self.path("roots")], "ready_s": 20, "harnesses": self.templates})
        return L.Launcher(path, self.store, self.runtime, self.policy, self.mode, self.sink, lambda: self.now, self.sleep)

    def spec(self, harness="claude-code", **kw):
        return L.SessionSpec(**dict(dict(name="job-a", harness=harness, folder=self.path("roots/job"),
                                         prompt=self.path("prompt.md"), model="large-model"), **kw))

    def assert_undone(self, error, text, spec=None):
        with self.assertRaisesRegex(error, text) as caught:
            self.launcher().start(spec or self.spec())
        self.assertNotIsInstance(caught.exception, L.Unclear)
        self.assertEqual((os.listdir(self.folder), self.store.list(), self.sink.sent), ([], [], []))

    def assert_kept(self, text, spec=None):
        with self.assertRaisesRegex(BaseException, text):
            self.launcher().start(spec or self.spec())
        self.assertEqual(sorted(os.listdir(self.folder)), [".job-a.lease", "job-a.json"])
        self.assertEqual([lease.name for lease in self.store.list()], ["spare-1"])
        self.assertEqual([subject for subject, _ in self.sink.sent], ["launch:job-a"])
        with self.assertRaises(leases.PoolFull):        # nobody else gets the bot name
            self.launcher().start(self.spec(name="job-b"))


class HarnessTests(Case):
    def test_claude_code(self):
        launch = self.launcher()
        row = launch.start(self.spec(effort="high", slice="jobs.slice"))
        (name, command, cwd, scope), = self.runtime.spawns
        self.assertEqual((name, cwd, scope), ("job-a", self.path("roots/job"), "jobs.slice"))
        self.assertEqual(command[:2], ["env", "-i"])
        self.assertIn("BOT_ENV=/bots/spare-1.bot", command)
        self.assertEqual(command[-6:], ["claude", "--model", "large-model", "--effort", "high",
                                        "Read " + self.path("prompt.md")])
        self.assertNotIn(SECRET, " ".join(command))
        self.assertEqual(registry.named_row("job-a"), row)
        self.assertEqual(registry.bus_names()["spare-1"], "job-a")
        for file in os.listdir(self.folder):
            self.assertEqual(os.stat(os.path.join(self.folder, file)).st_mode & 0o777, 0o600)
        with self.assertRaisesRegex(L.LaunchError, "job-a exists already"):     # a second one under that name
            self.pool("spare-1", "spare-2")
            launch.start(self.spec())
        self.assertEqual(len(launch.leases.list()), 1)
        launch.stop("job-a")
        self.assertEqual((self.runtime.kills, os.listdir(self.folder), self.store.list()), (["job-a"], [], []))

    def test_codex_with_an_account_command(self):
        launch = self.launcher()
        launch.start(self.spec("codex"))
        self.assertEqual(self.runtime.spawns[0][1][-6:],
                         ["as-account", "helper", "codex", "-m", "large-model", self.path("prompt.md")])
        launch.stop("job-a")
        self.assertEqual(self.store.list(), [])

    def test_codex_under_its_own_account_runs_directly(self):
        """The route of the example config: run_as, codex_state_dir and a stop_argv."""
        os.makedirs(self.path("state/job-a"))
        status = self.path("state/job-a/status.json")
        account = [self.write("as-account", '#!/bin/sh\nshift\nexec "$@"\n'), "helper"]
        os.chmod(account[0], 0o700)
        self.templates["codex"] = {
            "account_argv": account, "stop_argv": account + ["rm", "-f", self.path("state/{name}/status.json")],
            "argv": [self.agent, self.path("state/{name}/status.json"), "{name}", "{folder}", "{prompt_file}",
                     ["--model", "{model}"], ["--effort", "{effort}"]],
            "row": {"run_as": "helper", "codex_state_dir": self.path("state/{name}")}}
        self.enter(patch("fleetctl.codex.call", lambda row, request, **kw: (
            ([{"type": "queue", "busy": False}], None) if os.path.exists(status) else (None, "command socket absent"))))
        launch = self.launcher()
        row = launch.start(self.spec("codex"))
        seen = json.loads(Path(status).read_text())
        self.assertEqual((seen["argv"], seen["cwd"]), (
            ["job-a", self.path("roots/job"), self.path("prompt.md"), "--model", "large-model"], "/"))
        self.assertNotIn(SECRET, seen["env"].values())
        self.assertEqual((row["run_as"], row["codex_state_dir"]), ("helper", self.path("state/job-a")))
        launch.stop("job-a")
        self.assertEqual((os.path.exists(status), os.listdir(self.folder), self.store.list()), (False, [], []))
        self.assertEqual((self.runtime.spawns, self.runtime.kills), ([], []))

    def test_hermes_runs_directly_with_a_clean_environment(self):
        launch = self.launcher()
        launch.start(self.spec("hermes", model=""))
        seen = json.loads(Path(self.up).read_text())
        self.assertEqual((seen["argv"], seen["cwd"]), (["job-a", self.path("prompt.md")], self.path("roots/job")))
        self.assertNotIn(SECRET, seen["env"].values())
        self.assertFalse({k for k in seen["env"] if k.startswith(("FLEETCTL_", "BROKER_"))})
        self.assertEqual(self.runtime.spawns, [])
        launch.stop("job-a")
        self.assertEqual((os.path.exists(self.up), os.listdir(self.folder), self.store.list()), (False, [], []))

    @unittest.skipUnless(shutil.which("tmux"), "tmux unavailable")
    def test_real_tmux_gets_every_argument_unchanged_and_no_secret(self):
        odd = self.path("roots/it's \"odd\" $(touch x); {name} `y`")
        os.mkdir(odd)
        out, sock = self.path("out"), self.path("t")
        subprocess.run(["tmux", "-S", sock, "-f", "/dev/null", "new-session", "-d", "sleep 60"], check=True)
        self.addCleanup(subprocess.run, ["tmux", "-S", sock, "kill-server"], stderr=subprocess.DEVNULL)
        self.runtime = TmuxRuntime(socket=sock)
        self.templates["other"] = {"argv": [self.agent, out, "{folder}", "{prompt_file}", "--stay"]}
        launch = self.launcher()
        launch.start(self.spec("other", folder=odd, model=""))
        for _ in range(100):
            if os.path.exists(out):
                break
            time.sleep(0.1)
        seen = json.loads(Path(out).read_text())
        self.assertEqual((seen["argv"], seen["cwd"]), ([odd, self.path("prompt.md"), "--stay"], odd))
        self.assertNotIn(SECRET, seen["env"].values())  # the server's own environment has it
        self.assertEqual(os.listdir(odd), [])
        launch.stop("job-a")
        self.assertIs(self.runtime.session_state("job-a"), False)


class FailureTests(Case):
    def test_a_bad_spec_leases_nothing(self):
        os.symlink(self.path("outside"), self.path("roots/link"))
        for text, change in (("not below", {"folder": self.path("roots/link")}), ("not below", {"folder": self.path("roots")}),
                             ("not below", {"folder": self.path("roots/../outside")}), ("folder must", {"folder": "job"}),
                             ("name must", {"name": "../x"}), ("model must", {"model": "--help"}),
                             ("no harness", {"harness": "nobody"}), ("prompt must", {"prompt": self.path("none")}),
                             ("slice is not", {"slice": "-x"}), ("printable", {"name": "a\nb"})):
            with self.subTest(change), patch.object(leases.FileLease, "acquire", side_effect=AssertionError):
                self.assert_undone(L.LaunchError, text, self.spec(**change))
        for data, text in (({"name": "x"}, "missing"), (dict(self.spec()._asdict(), extra=1), "unknown key")):
            with self.assertRaisesRegex(L.LaunchError, text):
                L.SessionSpec.load(self.write("spec.json", data))

    def test_a_bad_launch_file(self):
        for text, tpl in (("starts with a program", {}), ("unknown placeholder", {"argv": ["x", "{token}"]}),
                          ("run_as", {"argv": ["x"], "row": {"run_as": "helper"}}), ("without", {"argv": ["x"], "row": {"host": "b"}}),
                          ("env must", {"argv": ["x"], "env": {"A B": "c"}}), ("only", {"argv": ["x"], "shell": True})):
            self.templates["claude-code"] = tpl
            self.assert_undone(L.LaunchError, text)

    def test_a_start_is_over_before_the_supervise_loop_gives_up_on_the_row(self):
        self.assertLess(L.supervise.LAUNCH_TIMEOUT_S + L.MAX_READY_S, L.supervise.TEMPORARY_START_S)
        self.assertLessEqual(L.DEFAULT_READY_S, L.MAX_READY_S)
        data = {"roots": [self.path("roots")], "ready_s": L.MAX_READY_S, "harnesses": {}}
        L.load_launch_file(self.write("launch.json", data))
        with self.assertRaisesRegex(L.LaunchError, "ready_s"):
            L.load_launch_file(self.write("launch.json", dict(data, ready_s=L.MAX_READY_S + 1)))

    def test_a_full_pool(self):
        self.pool()
        self.assert_undone(leases.PoolFull, "no free identity")

    def test_the_model_step(self):
        self.write("models.json", {"spare-1": {"normal": {"model": "small-model", "effort": "low"}, "lean": "stand-down"}})
        self.policy = models.FileModelPolicy(self.path("models.json"))
        self.mode = FileModeSource(self.write("mode", "FLEET_MODE: lean\n"))
        for model in ("", "large-model"):
            self.assert_undone(L.LaunchError, "stands down in the mode lean", self.spec(model=model))
        self.write("mode", "")
        self.assert_undone(L.LaunchError, "cannot tell the fleet's mode")
        self.write("mode", "FLEET_MODE: high\n")
        self.assert_undone(L.LaunchError, "no model for spare-1", self.spec(model=""))
        self.assertEqual(self.runtime.spawns, [])
        self.write("mode", "FLEET_MODE: normal\n")
        self.launcher().start(self.spec(model=""))
        self.assertIn("small-model", self.runtime.spawns[0][1])
        self.assertIn("low", self.runtime.spawns[0][1])

    def test_a_value_the_template_has_no_place_for_or_lacks(self):
        self.assert_undone(L.LaunchError, "no {model}", self.spec("hermes"))
        self.assert_undone(L.LaunchError, "no {slice}", self.spec("hermes", model="", slice="jobs.slice"))
        self.assert_undone(L.LaunchError, "needs {model}", self.spec("codex", model=""))
        hermes = self.templates["hermes"]
        for change in ({"stop_argv": hermes["stop_argv"] + ["{model}"]}, {"row": dict(hermes["row"], note="{model}")}):
            self.templates["hermes"] = dict(hermes, **change)       # named, but the agent would not get it
            self.assert_undone(L.LaunchError, "no {model}", self.spec("hermes"))
        self.templates["hermes"] = hermes
        del hermes["stop_argv"]
        self.assert_undone(L.LaunchError, "needs a stop_argv", self.spec("hermes", model=""))

    def test_the_row_step(self):
        self.assert_undone(L.LaunchError, "builder already has builder", self.spec(name="Builder"))
        self.pool("builder")
        self.assert_undone(L.LaunchError, "builder already has builder")
        self.pool("spare-1")
        self.runtime.alive.add("job-a")
        self.assert_undone(L.LaunchError, "already runs")
        self.runtime.alive.clear()
        self.templates["claude-code"]["row"] = {"stand_down_modes": "lean"}
        self.assert_undone(registry.RegistryError, "stand_down_modes")
        del self.templates["claude-code"]["row"]
        with patch.object(os, "link", side_effect=OSError(28, "disk full")):
            self.assert_undone(OSError, "disk full")
        self.assertEqual(self.runtime.spawns, [])

    def test_the_start_step(self):
        self.runtime.error = SessionError("refused")
        self.assert_undone(L.LaunchError, "refused")
        self.runtime.error, self.runtime.dies = None, True
        self.assert_undone(L.LaunchError, "ended right after")
        self.write("agent", "#!/bin/sh\nexit 3\n")
        self.assert_undone(L.LaunchError, "exited 3", self.spec("hermes", model=""))

    def test_never_ready_is_ended_and_undone(self):
        self.runtime.command = "sh"
        self.assert_undone(L.LaunchError, "not ready after 20s, ended it")
        self.assertEqual(self.runtime.kills, ["job-a"])

    def test_a_failed_undo_keeps_the_token_and_pages(self):
        self.runtime.error = SessionError("refused")
        with patch.object(leases.FileLease, "release", side_effect=leases.LeaseError("disk full")):
            with self.assertRaisesRegex(L.Unclear, r"failed \(refused\).*undone \(disk full\).*run `fleetctl stop job-a`") as e:
                self.launcher().start(self.spec())
        self.assertEqual([text for _, text in self.sink.sent], ["fleetctl launcher: %s" % e.exception])
        self.assertEqual(os.listdir(self.folder), [".job-a.lease"])
        self.launcher().stop("job-a")
        self.assertEqual((os.listdir(self.folder), self.store.list()), ([], []))

    def start_without_release(self, name="job-a"):
        """A start that fails and can't give its bot name back. Returns the error's text, which must be paged too."""
        with patch.object(leases.FileLease, "release", side_effect=leases.LeaseError("cannot write")):
            with self.assertRaises(L.Unclear) as caught:
                self.launcher().start(self.spec(name=name))
        text = str(caught.exception)
        self.assertEqual(self.sink.sent[-1][1], "fleetctl launcher: " + text)
        self.assertIn("cannot write", text)
        return text

    def free_by_hand(self, text, bot):
        """What the error says to do."""
        path = self.path("leases/leases.json")
        self.assertIn('delete the entry "%s" from "leases" in %s if its "owner" is still "job-a"' % (bot, path), text)
        state = json.loads(Path(path).read_text())
        self.assertEqual(state["leases"].pop(bot)["owner"], "job-a")
        self.write("leases/leases.json", state)

    def test_a_name_in_use_is_never_to_be_stopped(self):
        self.pool("spare-1", "spare-2")
        self.launcher().start(self.spec())
        row, claim = self.path("sessions/job-a.json"), self.path("sessions/.job-a.lease")
        for hidden in (None, row, claim):               # both files, then only the claim, then only the row
            with self.subTest(hidden):
                if hidden:
                    os.rename(hidden, self.path("hidden"))
                text = self.start_without_release()
                if hidden:
                    os.rename(self.path("hidden"), hidden)
                advice = "job-a exists already. If that agent has ended, run `fleetctl stop job-a`, else use another name"
                self.assertIn(advice, text)
                self.assertIn("`fleetctl stop` can't free it", text)
                self.assertNotIn("stop job-a", text.replace(advice, ""))
                self.assertNotIn("claim file", text)
                self.free_by_hand(text, "spare-2")
        self.assertEqual((self.runtime.alive, [lease.name for lease in self.store.list()]), ({"job-a"}, ["spare-1"]))
        self.launcher().stop("job-a")
        self.assertEqual((os.listdir(self.folder), self.store.list()), ([], []))

    def test_a_claim_file_that_cannot_be_created(self):
        real = os.open

        def full(path, *args, **kw):
            if path == ".job-a.lease":
                raise OSError(28, "disk full")
            return real(path, *args, **kw)
        with patch.object(os, "open", full):
            text = self.start_without_release()
        self.assertIn("disk full", text)
        self.assertNotIn("stop job-a", text)
        self.assertEqual(os.listdir(self.folder), [])
        self.free_by_hand(text, "spare-1")
        self.launcher().start(self.spec())              # both names are free again

    def test_a_token_that_was_not_saved_whole(self):
        for part in ("", '{"name": "spare-1", "tok'):
            with self.subTest(part):
                def dump(data, f):
                    f.write(part)
                    raise OSError(28, "disk full")
                with patch.object(L, "json", Mock(wraps=json, dump=dump)):
                    text = self.start_without_release()
                self.assertIn("`fleetctl stop` can't free it", text)
                self.assertIn("The claim file .job-a.lease in the sessions folder stays too: once the bot name is free, run "
                              "`fleetctl stop job-a` to clear it", text)
                for _ in range(2):                     # it stays that way until someone frees the bot name
                    with self.assertRaisesRegex(L.Unclear, "no agent job-a runs.*Then run `fleetctl stop job-a` again") as e:
                        self.launcher().stop("job-a")
                    self.assertEqual((len(self.store.list()), os.listdir(self.folder)), (1, [".job-a.lease"]))
                self.free_by_hand(str(e.exception), "spare-1")
                self.launcher().stop("job-a")
                self.assertEqual((os.listdir(self.folder), self.store.list()), ([], []))

    def test_the_claim_file_stays_locked_until_the_undo_is_over(self):
        real, stops = leases.FileLease.release, []

        def release(store, *args):
            stops.append("job-a")
            with self.assertRaisesRegex(L.LaunchError, "a start or stop of job-a is running"):
                self.launcher().stop("job-a")
            return real(store, *args)
        with patch.object(L, "json", Mock(wraps=json, dump=Mock(side_effect=OSError(28, "disk full")))), \
                patch.object(leases.FileLease, "release", release):
            self.assert_undone(OSError, "disk full")
        self.assertEqual(stops, ["job-a"])

    def test_a_lease_that_failed_late_is_paged_with_what_to_do(self):
        real = leases.FileLease._save

        def save(store, fd, state):                     # the file is written, then the disk gives an error
            real(store, fd, state)
            raise leases.LeaseUnclear("cannot write")
        with patch.object(leases.FileLease, "_save", save), self.assertRaises(L.Unclear) as caught:
            self.launcher().start(self.spec())
        self.assertRegex(str(caught.exception), r"start of job-a failed \(cannot write\).*bot name spare-1 may still be leased")
        self.assertIn('delete the entry "spare-1"', str(caught.exception))
        self.assertEqual(self.sink.sent, [("launch:job-a", "fleetctl launcher: %s" % caught.exception)])
        self.assertEqual((os.listdir(self.folder), self.runtime.spawns), ([], []))

    def test_stop_after_a_start_that_was_killed_before_its_claim_file(self):
        launch = self.launcher()
        with patch.object(launch, "_check_unused", side_effect=KeyboardInterrupt), \
                patch.object(leases.FileLease, "release", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            launch.start(self.spec())
        self.assertEqual((len(self.store.list()), os.listdir(self.folder)), (1, []))
        with self.assertRaisesRegex(L.Unclear, "no claim file for job-a") as caught:
            launch.stop("job-a")
        self.free_by_hand(str(caught.exception), "spare-1")
        with self.assertRaisesRegex(L.LaunchError, "not a temporary agent"):
            launch.stop("job-a")

    def test_the_row_is_undone_when_its_temporary_file_cannot_be_removed(self):
        real = os.unlink

        def unlink(path, *args, **kw):
            if path == ".job-a.tmp":
                raise OSError(5, "disk")
            return real(path, *args, **kw)
        with patch.object(os, "unlink", unlink), self.assertRaisesRegex(OSError, "disk"):
            self.launcher().start(self.spec())
        self.assertEqual((os.listdir(self.folder), self.store.list(), self.sink.sent), ([".job-a.tmp"], [], []))
        self.launcher().start(self.spec())              # that file is in nobody's way
        self.assertEqual(sorted(os.listdir(self.folder)), [".job-a.lease", "job-a.json"])

    def test_a_stop_just_before_the_start_locks_its_claim_file(self):
        real, stops = L.fcntl.flock, []

        def flock(f, how):
            if how == L.fcntl.LOCK_EX and not stops and os.path.exists(self.path("sessions/.job-a.lease")):
                stops.append("job-a")
                with self.assertRaisesRegex(L.Unclear, "spare-1"):      # the start still holds it
                    self.launcher().stop("job-a")
            return real(f, how)
        with patch.object(L.fcntl, "flock", flock):
            self.assert_undone(L.LaunchError, "was stopped while it was starting")
        self.assertEqual((stops, self.runtime.spawns), (["job-a"], []))


class UnclearTests(Case):
    def test_the_runtime_cannot_tell(self):
        self.runtime.error = SessionError("timed out")
        self.runtime.state = lambda name: None if self.runtime.spawns else False
        self.assert_kept("timed out")
        with self.assertRaisesRegex(L.LaunchError, "not clearly gone"):
            self.launcher().stop("job-a")
        self.assertEqual(len(self.store.list()), 1)
        self.runtime.state = None
        self.launcher().stop("job-a")
        self.assertEqual((os.listdir(self.folder), self.store.list()), ([], []))

    def test_other_unclear_ends(self):
        for what, change in (("indeterminate", {"error": SessionError("outcome indeterminate: no answer")}),
                             ("not known to be ready", {"command": ""}), ("", {"error": KeyboardInterrupt()}),
                             ("a bug", {"error": RuntimeError("a bug")})):
            with self.subTest(what):
                self.runtime, self.sink = Runtime(), Sink()
                vars(self.runtime).update(change)
                self.assert_kept(what)
                self.assertNotIn("a bug", self.sink.sent[0][1])
                self.launcher().stop("job-a")

    def late_gateway(self, *stop_argv):
        """The start command fails, but the gateway it started answers 5 seconds later, unless the stop command ran."""
        self.write("agent", "#!/bin/sh\nexit 1\n")
        self.templates["hermes"]["stop_argv"] = list(stop_argv)

        def sleep(seconds):
            self.now += seconds
            if self.now >= 5 and not os.path.exists(self.path("stopped")):
                self.write("up", "")
        self.sleep = sleep

    def test_a_failed_launch_command_is_settled_by_the_stop_command(self):
        self.late_gateway("touch", self.path("stopped"))
        self.assert_undone(L.LaunchError, "exited 1", self.spec("hermes", model=""))
        self.sleep(10)
        self.assertEqual((os.path.exists(self.path("stopped")), os.path.exists(self.up)), (True, False))

    def test_a_failed_launch_command_whose_stop_command_fails_too(self):
        self.late_gateway("false")
        self.assert_kept("exited 1", self.spec("hermes", model=""))
        self.sleep(10)
        self.assertTrue(os.path.exists(self.up))        # it did come up, and its bot name was not lent again

    def test_a_session_someone_else_made_is_never_stopped(self):
        self.templates["claude-code"]["stop_argv"] = ["touch", self.path("stopped")]
        self.runtime.error = SessionError("duplicate session")
        self.runtime.state = lambda name: bool(self.runtime.spawns)
        self.assert_kept("duplicate session")
        self.assertEqual((self.runtime.kills, os.path.exists(self.path("stopped"))), ([], False))

    def test_a_gateway_that_cannot_be_stopped(self):
        self.write("agent", "#!/bin/sh\n")              # returns, but the gateway never answers
        self.templates["hermes"]["stop_argv"] = ["false"]
        self.assert_kept("not known to be ready", self.spec("hermes", model=""))


class GateTests(Case):
    """The gate's commands are real scripts. `prepared` exists from the prepare command until the clean-up."""

    def setUp(self):
        super().setUp()
        self.prepared, self.calls = self.path("prepared"), self.path("calls")
        self.gate('echo \'{"env": {"GATE_DIR": "/run/gate/job a"}}\'')
        self.script("cleanup", 'echo "cleanup $*" >> %s; rm -f %s' % (self.calls, self.prepared))
        self.enter(patch.dict(os.environ, {
            "EXEC_GATE": "exec", "EXEC_GATE_PREPARE_COMMAND": self.path("prepare"), "EXEC_GATE_PREPARE_ENV": "GATE_DIR",
            "EXEC_GATE_CLEANUP_COMMAND": self.path("cleanup"), "FLEETCTL_REQUIRE_GATE": "1"}))

    def script(self, name, body):
        os.chmod(self.write(name, "#!/bin/sh\n%s\n" % body), 0o700)

    def gate(self, body):
        self.script("prepare", 'echo "prepare $*" >> %s; touch %s\n%s' % (self.calls, self.prepared, body))

    def called(self):
        return [line.split()[0] for line in Path(self.calls).read_text().splitlines()]

    def test_the_agent_gets_the_values_and_stop_cleans_up(self):
        launch = self.launcher()
        launch.start(self.spec())
        self.assertIn("GATE_DIR=/run/gate/job a", self.runtime.spawns[0][1])
        self.assertEqual(Path(self.calls).read_text(),
                         "prepare job-a claude-code  %s\n" % self.path("roots/job"))
        self.launcher().stop("job-a")                   # as another process would: all it has is the claim file
        self.assertEqual((self.called(), os.path.exists(self.prepared)), (["prepare", "cleanup"], False))
        self.assertEqual((os.listdir(self.folder), self.store.list()), ([], []))

    def test_the_account_and_a_direct_launch(self):
        self.templates["hermes"]["account_argv"] = ["env"]
        self.templates["hermes"]["row"]["run_as"] = "helper"
        launch = self.launcher()
        launch.start(self.spec("hermes", model=""))
        self.assertIn("job-a hermes helper /", Path(self.calls).read_text())
        self.assertEqual(json.loads(Path(self.up).read_text())["env"]["GATE_DIR"], "/run/gate/job a")
        launch.stop("job-a")
        self.assertFalse(os.path.exists(self.prepared))

    def test_a_gate_that_does_not_prepare_refuses_the_start(self):
        with patch.object(L.providers.command, "TIMEOUT_S", 1.0):
            for body, text in (("exit 3", "exited 3"), ("sleep 20", "took longer"), ("echo '{'", "no JSON"),
                               ("""echo '{"env": {"PATH": "/x"}}'""", "does not list"),
                               ("""echo '{"env": {"GATE_DIR": 5}}'""", "not printable text"),
                               ("""printf %s '{"env": {"GATE_DIR": "a\\u0000 b"}}'""", "not printable text")):
                with self.subTest(body):
                    self.gate(body)
                    self.assert_undone(L.LaunchError, text)
                    self.assertFalse(os.path.exists(self.prepared))
        self.assertEqual(self.runtime.spawns, [])

    def test_a_failed_start_cleans_up_and_an_unclear_one_waits_for_stop(self):
        self.runtime.error = SessionError("refused")
        self.assert_undone(L.LaunchError, "refused")
        self.assertEqual(self.called(), ["prepare", "cleanup"])
        self.runtime.error = SessionError("outcome indeterminate")
        self.assert_kept("indeterminate")
        self.assertTrue(os.path.exists(self.prepared))
        self.launcher().stop("job-a")
        self.assertFalse(os.path.exists(self.prepared))

    def test_a_clean_up_that_fails_can_be_run_again(self):
        cleanup = Path(self.path("cleanup")).read_text()
        for start_fails in (False, True):
            self.runtime.error = SessionError("refused") if start_fails else None
            self.script("cleanup", "exit 4")
            launch = self.launcher()
            if start_fails:
                with self.assertRaisesRegex(L.LaunchError, "refused"):
                    launch.start(self.spec())
                self.assertIn("could not be undone", self.sink.sent[0][1])
            else:
                launch.start(self.spec())
            with self.assertRaisesRegex(L.Unclear, "clean-up failed .*exited 4"):
                launch.stop("job-a")
            self.assertEqual((self.store.list(), os.listdir(self.folder)), ([], [".job-a.lease"]))
            self.write("cleanup", cleanup)
            launch.stop("job-a")
            self.assertEqual((os.listdir(self.folder), os.path.exists(self.prepared)), ([], False))

    def test_stop_cleans_up_after_a_start_that_was_killed_during_the_prepare_command(self):
        late, launch = self.path("late"), self.launcher()
        self.gate("sleep 1; touch %s" % late)
        self.script("cleanup", 'echo "cleanup $*" >> %s; rm -f %s %s' % (self.calls, self.prepared, late))
        pid = os.fork()
        if pid == 0:
            try:
                launch.start(self.spec())
            finally:
                os._exit(1)
        try:
            self.wait_for(self.prepared)
        finally:
            os.kill(pid, signal.SIGTERM)
            _, status = os.waitpid(pid, 0)
        self.assertTrue(os.WIFSIGNALED(status))
        self.wait_for(late)                             # the prepare command lives on and finishes its set-up
        self.launcher().stop("job-a")
        self.assertEqual((self.called(), os.path.exists(self.prepared), os.path.exists(late)),
                         (["prepare", "cleanup"], False, False))
        self.assertEqual((os.listdir(self.folder), self.store.list(), self.runtime.spawns), ([], [], []))

    def wait_for(self, path):
        end = time.monotonic() + 30
        while not os.path.exists(path):
            self.assertLess(time.monotonic(), end, path)
            time.sleep(0.02)

    def test_stop_retries_the_clean_up_when_the_prepare_command_failed_too(self):
        cleanup = Path(self.path("cleanup")).read_text()
        self.gate("exit 3")
        self.script("cleanup", "exit 4")
        with self.assertRaisesRegex(L.Unclear, "exited 3.*exited 4.*run `fleetctl stop job-a`"):
            self.launcher().start(self.spec())
        self.assertEqual((len(self.store.list()), os.listdir(self.folder)), (1, [".job-a.lease"]))
        self.write("cleanup", cleanup)
        self.launcher().stop("job-a")
        self.assertEqual((os.listdir(self.folder), self.store.list(), os.path.exists(self.prepared)), ([], [], False))

    def test_a_short_write_to_the_claim_file_refuses_the_start(self):
        real = os.write
        for line, calls in ((b"\n[", []), (b"\ntried", ["prepare", "cleanup"])):
            def write(fd, data):
                return real(fd, data[:4] if data.startswith(line) else data)
            with self.subTest(line), patch.object(os, "write", write):
                self.assert_undone(OSError, os.strerror(28))
                self.assertEqual(self.called() if os.path.exists(self.calls) else [], calls)
        self.assertEqual(self.runtime.spawns, [])

    def test_a_clean_up_line_that_was_cut_off_does_not_block_stop(self):
        launch = self.launcher()
        with patch.object(leases.FileLease, "release", side_effect=leases.LeaseError("died")), \
                patch.object(launch, "_prepare_gate", side_effect=OSError("died")), self.assertRaises(L.Unclear):
            launch.start(self.spec())
        with open(os.path.join(self.folder, ".job-a.lease"), "a") as f:
            f.write('\n["%s", "job' % self.path("cleanup"))
        with self.assertLogs("eph-broker.fleetctl.launcher", "WARNING") as logs:
            launch.stop("job-a")
        self.assertIn("is cut off", logs.output[0])
        self.assertEqual((os.listdir(self.folder), self.store.list(), os.path.exists(self.calls)), ([], [], False))

    def test_a_missing_row_still_keeps_the_lease_and_the_clean_up(self):
        launch = self.launcher()
        launch.start(self.spec())
        os.unlink(os.path.join(self.folder, "job-a.json"))
        with self.assertRaisesRegex(L.LaunchError, "job-a.json is missing"):
            launch.stop("job-a")
        self.assertEqual((len(self.store.list()), self.called()), (1, ["prepare"]))
        claim = Path(self.folder, ".job-a.lease")
        claim.write_text(claim.read_text().replace("\ntried", ""))
        launch.stop("job-a")
        self.assertEqual((self.store.list(), self.called()), ([], ["prepare", "cleanup"]))

    def test_require_gate(self):
        for change in ({"EXEC_GATE": "none"}, {"EXEC_GATE": ""}, {"EXEC_GATE": "portcullis"},
                       {"EXEC_GATE_PREPARE_COMMAND": ""}, {"EXEC_GATE": "none", "FLEETCTL_REQUIRE_GATE": "ture"}):
            with self.subTest(change), patch.dict(os.environ, change):
                self.assert_undone(L.LaunchError, "FLEETCTL_REQUIRE_GATE is on")
        for value in ("", "0", "off"):                  # not required: a provider without the hook changes nothing
            with self.subTest(value), patch.dict(os.environ, {"EXEC_GATE": "none", "FLEETCTL_REQUIRE_GATE": value}):
                launch = self.launcher()
                launch.start(self.spec())
                claim = Path(self.folder, ".job-a.lease").read_text().split("\n")
                self.assertEqual((len(claim), claim[1]), (2, "tried"))
                launch.stop("job-a")
        self.assertFalse(os.path.exists(self.calls))


class StopAndCliTests(Case):
    def test_stop_refuses_what_is_not_a_temporary_agent(self):
        self.runtime.alive.update({"builder", "hand-made"})
        self.write("sessions/hand-made.json", {"name": "hand-made", "host": "box-a", "cwd": "/", "launch_cmd": "x",
                                               "temporary": True})
        for name in ("builder", "hand-made", "nobody", "../x"):
            with self.assertRaises(L.LaunchError):
                self.launcher().stop(name)
        self.launcher().start(self.spec())
        self.write("registry.json", {"sessions": [dict(registry.named_row("job-a"), launch_cmd="run job-a")]})
        with self.assertRaisesRegex(L.LaunchError, "not a temporary agent"):    # it has become a standing agent
            self.launcher().stop("job-a")
        self.assertEqual(self.runtime.kills, [])

    def test_stop_without_the_row_of_a_launched_agent_keeps_the_lease(self):
        launch = self.launcher()
        launch.start(self.spec())
        os.unlink(os.path.join(self.folder, "job-a.json"))
        with self.assertRaisesRegex(L.LaunchError, "job-a.json is missing"):
            launch.stop("job-a")
        self.assertEqual((len(self.store.list()), os.listdir(self.folder)), (1, [".job-a.lease"]))
        self.assertEqual(([subject for subject, _ in self.sink.sent], self.runtime.kills), (["launch:job-a"], []))
        claim = Path(self.folder, ".job-a.lease")       # what the page says to do once the agent is known to be gone
        claim.write_text(claim.read_text().replace("tried", ""))
        launch.stop("job-a")
        self.assertEqual((self.store.list(), os.listdir(self.folder)), ([], []))

    def test_stop_after_a_start_that_died_before_the_launch_frees_the_lease(self):
        launch = self.launcher()
        with patch.object(launch, "_write_row", side_effect=OSError("died")), \
                patch.object(self.store, "release", side_effect=leases.LeaseError("died")):
            with self.assertRaisesRegex(L.Unclear, "died"):
                launch.start(self.spec())
        self.assertEqual((len(self.store.list()), os.listdir(self.folder)), (1, [".job-a.lease"]))
        launch.stop("job-a")
        self.assertEqual((self.store.list(), os.listdir(self.folder)), ([], []))

    def test_a_stop_that_could_not_release_can_be_run_again(self):
        launch = self.launcher()
        launch.start(self.spec())
        with patch.object(self.store, "release", side_effect=leases.LeaseError("disk full")):
            with self.assertRaisesRegex(leases.LeaseError, "disk full"):
                launch.stop("job-a")
        self.assertEqual(os.listdir(self.folder), [".job-a.lease"])
        launch.stop("job-a")
        self.assertEqual((self.store.list(), os.listdir(self.folder), self.sink.sent), ([], [], []))

    def test_the_commands_and_off_by_default(self):
        env = {"FLEETCTL_LAUNCH_PATH": "", "FLEETCTL_LEASE_POOL_PATH": self.path("pool.json"), "FLEETCTL_MODELS_PATH": "",
               "FLEETCTL_LEASE_STATE_DIR": self.path("leases"), "FLEETCTL_MODELS_CMD": "", "FLEETCTL_SUPERVISE_ESCALATE_TO": ""}
        spec = self.write("spec.json", dict(self.spec()._asdict(), slice=None))
        with patch.dict(os.environ, env), patch("sys.stderr"), patch.object(time, "sleep"):
            self.assertIsNone(L.from_env())
            with self.assertRaises(SystemExit):
                cli.main(["start", "--spec", spec])
            launch = self.launcher()
            os.environ["FLEETCTL_LAUNCH_PATH"] = launch.path
            with patch("fleetctl.session_runtime_from_env", return_value=self.runtime):
                cli.main(["start", "--spec", spec])
                self.assertEqual(self.runtime.alive, {"job-a"})
                cli.main(["stop", "job-a"])
                self.assertEqual((self.runtime.alive, self.store.list()), (set(), []))
                os.environ["FLEETCTL_LEASE_POOL_PATH"] = "relative"
                with self.assertRaises(ValueError):
                    L.from_env()

    def test_the_example_is_valid(self):
        self.assertEqual(set(L.load_launch_file(str(ROOT / "config/fleet-launch.example.json"))["harnesses"]),
                         {"claude-code", "codex", "hermes"})


if __name__ == "__main__":
    unittest.main()

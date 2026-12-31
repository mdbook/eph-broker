#!/usr/bin/env python3
"""A finished run leaves no process behind, and never takes another worker's with it. Real processes, a fake CLI."""
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
for _key, _name in (("BROKER_SITE_ENV", "site.test.conf"), ("BROKER_CONFIG", "broker.test.json"),
                    ("BROKER_PROVENANCE_PATH", "provenance.test.json"),
                    ("BROKER_INBOX_ACCOUNTS", "inbox-accounts.test.json")):
    os.environ.setdefault(_key, str(ROOT / "tests" / "fixtures" / _name))
os.environ.setdefault("WORKTREES_ROOT", "/tmp/eph-broker-test")   # run temp folders, never the live broker's root

import worker_processes
import worktree
from adapters import cc
from envelope import EnvelopeParser
from routing import Route

# The CLI leaves a process in a session of its own, with its own stdio, as a harness does with a background command.
FAKE_CLI = """#!%(python)s
import json, os, subprocess, sys, time
turn = len([n for n in os.listdir(".") if n.startswith("pid-")])
quiet = {} if os.path.exists("hold-pipes") else dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
child = subprocess.Popen(["sleep", "300"], stdin=subprocess.DEVNULL, start_new_session=True, **quiet)
with open("new", "w") as f:
    f.write(str(child.pid))
os.rename("new", "pid-%%d" %% turn)
if os.path.exists("hang"):
    time.sleep(300)
if os.path.exists("crash"):
    sys.exit(3)
print(json.dumps({"session_id": "s", "result": json.dumps({"status": "done", "summary": "<p>ok</p>", "wake": []})}))
"""


def alive(pid):
    stat = worker_processes._stat(pid)
    return stat is not None and stat[0] not in (b"Z", b"X")     # both are dead: unreaped, and being reaped


def wait_for(condition, what, timeout=20):
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting for " + what)
        time.sleep(0.02)


class Worktrees:
    """Hands out plain folders and records which background processes were alive when one was removed."""
    def __init__(self, root):
        self.root, self.alive_at_remove = root, {}

    def path(self, key):
        return self.root / key.replace(":", "_")

    def make(self, key, **kw):
        return str(self.path(key))

    def pids(self, key):
        return [int(p.read_text()) for p in sorted(self.path(key).glob("pid-*"))]

    def remove(self, key):
        self.alive_at_remove[key] = [pid for pid in self.pids(key) if alive(pid)]


class Router:
    def __init__(self, route):
        self.value = route

    def route(self, key, brief):
        return self.value


class Prompts:
    def load(self, *args):
        return "SYS"


class ProcessTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"WORKER_SANDBOX": "off"})
        env.start()
        self.addCleanup(env.stop)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.trees = Worktrees(self.root)
        self.adapters = []
        self.addCleanup(self.kill_all)
        self.cli = self.root / "claude"
        self.cli.write_text(FAKE_CLI % {"python": sys.executable})
        self.cli.chmod(0o700)

    def kill_all(self):
        for path in self.root.glob("*/pid-*"):
            try:
                os.kill(int(path.read_text()), signal.SIGKILL)
            except ProcessLookupError:
                pass

    def start(self, key, *flags, **kw):
        tree = self.trees.path(key)
        tree.mkdir()
        for flag in flags:
            (tree / flag).touch()
        route = Route(domain="ansible", repo=str(self.root), prompt_class="p", agent="a", model="m")
        adapter = cc.CCAdapter(router=Router(route), worktree_mgr=self.trees, prompt_loader=Prompts(),
                               envelope_parser=EnvelopeParser(), claude_bin=str(self.cli), cmd_poll_s=0.05,
                               ticket_fetcher=lambda tid: "**title:** t", comment_poster=lambda *a: True,
                               label_poster=lambda tid: None, alert_ops=lambda *a, **k: None, **kw)
        adapter.spawn(key, {"task_id": int(key.rsplit(":", 1)[1])})
        self.adapters.append(adapter)
        self.addCleanup(adapter.teardown, key)
        return adapter

    def first_pid(self, key):
        wait_for(lambda: self.trees.pids(key), "the background process of " + key)
        return self.trees.pids(key)[0]

    def bystander(self):
        """A second worker, in its turn, whose background process must survive."""
        key = "vikunja:task:9502"
        self.start(key, "hang")
        return self.first_pid(key)

    def assert_ended(self, key, other):
        self.assertTrue(self.trees.pids(key))
        self.assertEqual(self.trees.alive_at_remove, {key: []}, "ended before the worktree went")
        self.assertEqual([pid for pid in self.trees.pids(key) if alive(pid)], [])
        self.assertTrue(alive(other), "the other worker's process still runs")

    def test_normal_end_and_between_turns(self):
        other, key = self.bystander(), "vikunja:task:9501"
        adapter = self.start(key)
        pid = self.first_pid(key)
        worker = adapter._workers[key]
        wait_for(lambda: worker.turns == 1 and not worker.in_turn, "the first turn's end")
        self.assertNotEqual(os.getsid(pid), os.getsid(0))
        adapter.forward(key, {"comments": ["more"]})
        wait_for(lambda: worker.turns == 2 and not worker.in_turn, "the second turn's end")
        self.assertTrue(alive(pid), "a background command survives the turns of its own run")
        worker.cmdq.put(("close",))                     # the run ends in its own thread, without a teardown
        adapter._join(key, timeout=20)
        self.assertEqual(len(self.trees.pids(key)), 2)
        self.assert_ended(key, other)

    def test_time_limit(self):
        other, key = self.bystander(), "vikunja:task:9501"
        with patch.object(cc, "HARDKILL_REPROMPT_CAP_S", 1):
            adapter = self.start(key, "hang", wall_clock_s=1)
            worker_seen = []
            wait_for(lambda: worker_seen or worker_seen.extend(adapter._workers.values()), "the worker")
            wait_for(lambda: len(self.trees.pids(key)) == 2 and not worker_seen[0].in_turn, "both kills")
            worker_seen[0].cmdq.put(("close",))
            adapter._join(key, timeout=20)
        self.assertTrue(worker_seen[0].had_hard_kill)
        self.assert_ended(key, other)

    def test_crash(self):
        other, key = self.bystander(), "vikunja:task:9501"
        with patch.object(cc.CCAdapter, "_turn_with_envelope", autospec=True) as turn:
            def fail(adapter, worker, route, system, prompt, resume, run_id):
                adapter._one_turn(worker, route, system, prompt, resume)
                raise RuntimeError("broker-side failure")
            turn.side_effect = fail
            adapter = self.start(key, "crash")
            adapter._join(key, timeout=20)
        self.assert_ended(key, other)

    def test_stop_during_a_turn(self):
        other, key = self.bystander(), "vikunja:task:9501"
        adapter = self.start(key, "hang")
        self.first_pid(key)
        adapter.teardown(key)
        self.assert_ended(key, other)

    def test_stop_with_the_pipes_held_by_the_background_process(self):
        other, key = self.bystander(), "vikunja:task:9501"
        adapter = self.start(key, "hang", "hold-pipes")
        self.first_pid(key)
        started = time.monotonic()
        adapter.teardown(key)                           # used to wait until the background process was done
        self.assertLess(time.monotonic() - started, 15)
        self.assert_ended(key, other)

    def test_every_harness_gets_the_mark(self):
        """hermes and Codex build their environment with worker_env too."""
        route = Route(domain="ansible", repo=str(self.root), prompt_class="p", agent="a", model="m",
                      env={worker_processes.MARK_ENV: "from-the-route"})
        marks = []
        for name in ("one", "two"):
            (self.root / name).mkdir()
            worker = cc.Worker("vikunja:task:9503", "run", str(self.root / name))
            marks.append(cc.worker_env({"PATH": os.defpath}, route, worker=worker)[worker_processes.MARK_ENV])
            self.assertEqual(marks[-1], worker.process_mark)
        self.assertNotEqual(*marks)

    def test_child_with_a_cleared_environment_is_ended(self):
        mark = worker_processes.new_mark()
        parent = subprocess.Popen(["sh", "-c", "env -i sleep 300 & echo $!; wait"], stdout=subprocess.PIPE,
                                  text=True, env={**os.environ, worker_processes.MARK_ENV: mark})
        child = int(parent.stdout.readline())
        try:
            self.assertEqual(worker_processes.end(mark), 2)
            self.assertFalse(alive(child))
        finally:
            parent.kill()
            parent.wait()
            parent.stdout.close()

    def test_a_second_end_waits_for_what_the_first_one_is_killing(self):
        """An exiting process loses its environment, so its mark, and closes its pipes before it is gone. The pipes
        wake the worker thread, whose own end() then runs next to the one in teardown()."""
        mark = worker_processes.new_mark()
        process = subprocess.Popen(["sleep", "300"], env={**os.environ, worker_processes.MARK_ENV: mark})
        exiting, may_die, alive_after = threading.Event(), threading.Event(), []
        marked, kill = worker_processes._marked, worker_processes._kill

        def slow_kill(target):
            exiting.set()
            may_die.wait(20)
            kill(target)

        def second_end():
            worker_processes.end(mark)
            alive_after.append(alive(process.pid))
        first, second = threading.Thread(target=worker_processes.end, args=(mark,)), threading.Thread(target=second_end)
        try:
            with patch.object(worker_processes, "_kill", slow_kill), \
                    patch.object(worker_processes, "_marked", lambda *a: not exiting.is_set() and marked(*a)):
                first.start()
                self.assertTrue(exiting.wait(20))
                second.start()
                second.join(0.5)                        # without the wait it is back within this time
                may_die.set()
                first.join(20)
                second.join(20)
            self.assertEqual(alive_after, [False])
            self.assertEqual(worker_processes._ending, {}, "nothing is remembered once it is gone")
        finally:
            may_die.set()
            process.kill()
            process.wait()

    def test_without_pidfd_and_without_a_mark(self):
        mark = worker_processes.new_mark()
        process = subprocess.Popen(["sleep", "300"], env={**os.environ, worker_processes.MARK_ENV: mark})
        try:
            self.assertEqual(worker_processes.end(None), 0)
            self.assertEqual(worker_processes.end(mark[:-1]), 0)
            self.assertTrue(alive(process.pid))
            with patch.object(os, "pidfd_open", side_effect=OSError("not supported"), create=True):
                self.assertEqual(worker_processes.end(mark), 1)
            self.assertFalse(alive(process.pid))
        finally:
            process.kill()
            process.wait()

    def test_a_reused_pid_is_not_killed(self):
        process = subprocess.Popen(["sleep", "300"])
        try:
            _, _, started = worker_processes._stat(process.pid)
            worker_processes._kill((process.pid, started - 1))
            time.sleep(0.1)
            self.assertTrue(alive(process.pid))
        finally:
            process.kill()
            process.wait()

    def test_bwrap_background_process_ends_with_its_turn(self):
        """In the sandbox the PID namespace already ends them, whatever their session or environment."""
        import sandbox
        binary = shutil.which("bwrap")
        if not binary:
            self.skipTest("bubblewrap not installed")
        probe = subprocess.run([binary, "--ro-bind", "/", "/", "--unshare-user", "--unshare-pid", "--proc", "/proc",
                                "--", "/bin/true"], capture_output=True, text=True)
        if probe.returncode:
            self.skipTest("host disallows bubblewrap namespaces: " + probe.stderr.strip())
        tree = self.root / "sandboxed"
        tree.mkdir()
        token = "300." + str(int(worker_processes.new_mark()[:8], 16))      # finds the process on the host
        with patch.dict(os.environ, {"WORKER_SANDBOX": "bwrap", "HOME": str(self.root)}):
            argv = sandbox.wrap(["/bin/sh", "-c", f"env -i setsid sleep {token} >/dev/null 2>&1 & sleep 0.3; echo up"],
                                str(tree), None)
        out = subprocess.run(argv, cwd=tree, capture_output=True, text=True, timeout=30)
        self.assertEqual(out.stdout, "up\n", out.stderr)

        def running():
            for path in Path("/proc").glob("[0-9]*/cmdline"):
                try:
                    if token.encode() in path.read_bytes().split(b"\0"):
                        return True
                except OSError:
                    pass
            return False
        wait_for(lambda: not running(), "the sandbox to end its processes", timeout=5)


class LeftoverTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.repo = self.root / "repo"
        env = {"PATH": os.environ["PATH"], "HOME": str(self.root), "GIT_CONFIG_NOSYSTEM": "1"}
        for role in ("AUTHOR", "COMMITTER"):
            env.update({f"GIT_{role}_NAME": "Test", f"GIT_{role}_EMAIL": "test@example.test"})
        for args in (("init", "-q", "-b", "main", str(self.repo)),
                     ("-C", str(self.repo), "commit", "-q", "--allow-empty", "-m", "base"),
                     ("-C", str(self.repo), "remote", "add", "origin", str(self.repo))):
            subprocess.run(["git", *args], check=True, env=env, capture_output=True)
        self.trees = worktree.WorktreeManager(str(self.repo), str(self.root / "trees"))
        self.path = Path(self.trees.path_for("vikunja:task:9504"))

    def refused(self, **kw):
        with self.assertRaises(worktree.LeftoverWorktree) as caught:
            self.trees.make("vikunja:task:9504", publish_ref="main", **kw)
        self.assertIn(str(self.path), str(caught.exception))
        self.assertIn("still there after the cleanup", str(caught.exception))

    def test_folder_that_cannot_be_removed(self):
        self.path.mkdir(parents=True)
        (self.path / "file").touch()
        with patch.object(worktree.shutil, "rmtree"):
            self.refused()
        self.trees.make("vikunja:task:9504", publish_ref="main")        # a later run with a working cleanup

    def test_folder_that_comes_back_during_the_fetch(self):
        fetch = worktree._fetch_branch_sha

        def write_back(*args, **kw):
            (self.path / ".pytest_cache").mkdir(parents=True)
            return fetch(*args, **kw)
        with patch.object(worktree, "_fetch_branch_sha", side_effect=write_back):
            self.refused()

    def test_ticket_comment_and_alert_name_the_folder(self):
        """Whichever branch the ticket asked for, the refusal blames neither the fetch nor the branch."""
        repo = str(self.repo)
        route = Route(domain="code", repo=repo, prompt_class="change-proposer", agent="a", read_only=False,
                      capability="code", test_runner="pytest", model="m",
                      publish={"code_repo_path": repo, "mr_target_ref": "main", "worktree_base": str(self.root),
                               "branch_prefix": "eph/code-change"})
        trees = Mock()
        trees.make.side_effect = worktree.LeftoverWorktree("/srv/trees/9505")
        for line in ("continue-mr: eph/code-change/task-9505-abcd1234", "base: release-2", ""):
            comments, alerts = [], []
            text = f"**title:** t\n**description:** <p>repo:{repo}</p><p>{line}</p>"
            adapter = cc.CCAdapter(router=Router(route), worktree_mgr=trees, prompt_loader=Prompts(),
                                   envelope_parser=EnvelopeParser(), claude_bin="/bin/false",
                                   ticket_fetcher=lambda tid: text, label_poster=lambda tid: None,
                                   comment_poster=lambda tid, body, rid: comments.append(body),
                                   alert_ops=lambda msg, subject=None: alerts.append(msg))
            with patch.dict(os.environ), patch.object(cc.routing, "parse_repo_token", lambda t: repo), \
                    patch.object(cc.routing, "resolve_target_repo", lambda *a: repo), \
                    patch.object(cc.routing, "code_repo_allowed", lambda r: True), \
                    patch.object(cc, "resolve_default_branch", lambda r, fallback="main": "main"):
                for name in ("REPO_INFER_ENABLED", "CONTINUE_MR_PREFIXES"):
                    os.environ.pop(name, None)
                adapter.spawn("vikunja:task:9505", {"task_id": 9505})
                adapter._join("vikunja:task:9505", timeout=20)
            with self.subTest(line=line):
                refusals = [c for c in comments if "Blocked" in c]
                self.assertEqual(len(refusals), 1, comments)
                self.assertIn("/srv/trees/9505 of an earlier run is still there", refusals[0])
                self.assertNotIn("could not fetch", refusals[0])
                self.assertNotIn("Name a branch", refusals[0])
                self.assertTrue(any("rejected" in a and "/srv/trees/9505" in a for a in alerts), alerts)

    def test_other_git_failures_keep_their_own_error(self):
        with self.assertRaises(subprocess.CalledProcessError) as caught:
            self.trees.make("vikunja:task:9504", publish_ref="no-such-branch")
        self.assertNotIsInstance(caught.exception, worktree.LeftoverWorktree)

    def entries(self):
        """{checkout path: entry name} of everything registered in the shared repo."""
        return {str(Path(p.read_text().strip()).parent): p.parent.name
                for p in (self.repo / ".git" / "worktrees").glob("*/gitdir")}

    def other_checkouts(self):
        """Checkouts of others on the same repo: one in use, one we may not see, one on another machine."""
        paths = [self.root / name / "checkout" for name in ("live", "closed", "elsewhere")]
        for path in paths:
            worktree._git(str(self.repo), "worktree", "add", "--detach", str(path))
        shutil.rmtree(paths[2].parent)
        paths[1].parent.chmod(0)
        self.addCleanup(paths[1].parent.chmod, 0o700)
        return {str(p) for p in paths}

    def test_a_new_worktree_replaces_only_its_own_entry(self):
        key = "vikunja:task:9504"
        others = self.other_checkouts()
        kept = {p: n for p, n in self.entries().items() if p in others}
        self.assertEqual(set(kept), others)
        for left in ("nothing", "a folder without its .git file"):
            with self.subTest(left=left):
                self.trees.make(key, publish_ref="main")  # gitleaks:allow (a ticket key, no secret)
                if left == "nothing":
                    shutil.rmtree(self.path)
                else:
                    (self.path / ".git").unlink()
                self.trees = worktree.WorktreeManager(str(self.repo), str(self.root / "trees"))    # a restart
                self.trees.make(key, publish_ref="main")  # gitleaks:allow (a ticket key, no secret)
                self.assertEqual(worktree._git(str(self.path), "rev-parse", "--is-inside-work-tree"), "true")
                found = self.entries()
                self.assertEqual({p: found.get(p) for p in kept}, kept)
                self.assertEqual(set(found), others | {str(self.path)})
        # Nothing else cleans up later, so the entry has to go even when a worker changed the pointer.
        (self.path / ".git").write_text("gitdir: /nowhere\n")
        self.trees.remove(key)
        self.assertEqual(self.entries(), kept)
        self.assertFalse(self.path.exists())

    def test_a_link_in_place_of_the_folder_does_not_remove_another_checkout(self):
        others = self.other_checkouts()
        self.path.parent.mkdir()
        self.path.symlink_to(self.root / "live" / "checkout")
        self.refused()
        self.assertEqual(set(self.entries()), others)
        self.assertTrue((self.root / "live" / "checkout" / ".git").exists())

    def test_garbage_collection_by_the_broker_keeps_old_entries(self):
        others = self.other_checkouts()
        for path in (self.repo / ".git" / "worktrees").glob("*/*"):
            os.utime(path, (1, 1))
        worktree._git(str(self.repo), "gc", "--quiet")
        self.assertEqual(set(self.entries()), others)


if __name__ == "__main__":
    unittest.main()

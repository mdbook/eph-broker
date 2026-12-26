#!/usr/bin/env python3
"""fleetctl SessionRuntime: command building, scope fail-closed, timeout-as-alive, and a real tmux on a throwaway
socket. The tmux cases skip (and pass) on a host without tmux; they never touch the default tmux server."""
import json
import contextlib
import io
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import fleetctl
from fleetctl import PaneFacts, ScopeUnavailable, SessionError, TmuxRuntime
import fleetctl.tmux
from fleetctl.__main__ import main as fleetctl_main
from fleetctl.runtime import FOREIGN, LAST, REAPED

HAVE_TMUX = shutil.which("tmux") is not None


class CommandTests(unittest.TestCase):
    def test_plain_shell_string_passes_through(self):
        self.assertEqual(TmuxRuntime().build_command("echo hi"), "echo hi")

    def test_env_prefix_wraps_shell_string(self):
        argv = TmuxRuntime().build_command("echo $B", env={"B": "two words", "A": "1"})
        self.assertEqual(argv, ["env", "A=1", "B=two words", "sh", "-c", "echo $B"])

    def test_env_prefix_then_scope_then_argv(self):
        rt = TmuxRuntime(scope_cmd="wrap --slice={slice} --")
        self.assertEqual(rt.build_command(["agent", "--x"], env={"K": "v"}, scope="fleet-9001.slice"),
                         ["env", "K=v", "wrap", "--slice=fleet-9001.slice", "--", "agent", "--x"])

    def test_bad_env_name_refused(self):
        for bad in ("A B", "1A", "A=B", "", "A;rm"):
            with self.assertRaises(SessionError):
                TmuxRuntime().build_command("true", env={bad: "x"})

    def test_empty_command_refused(self):
        for bad in ("", "  ", [], None):
            with self.assertRaises(SessionError):
                TmuxRuntime().build_command(bad)

    def test_bad_session_names_refused(self):
        rt = TmuxRuntime(tmux_bin="/nonexistent/tmux")
        for bad in ("a:b", "a.b", "", "x" * 65, "a b", None):
            with self.assertRaises(SessionError):
                rt.has_session(bad)

    def test_socket_flag(self):
        with patch.dict(os.environ, {"TMUX_TMPDIR": "/tmp/fleetctl-test"}):
            os.environ.pop("TMUX", None)
            self.assertEqual(TmuxRuntime()._base(),
                             ["tmux", "-S", "/tmp/fleetctl-test/tmux-%d/default" % os.getuid()])
        self.assertEqual(TmuxRuntime(socket="fleet")._base(), ["tmux", "-L", "fleet"])
        self.assertEqual(TmuxRuntime(socket="/run/x/fleet.sock")._base(), ["tmux", "-S", "/run/x/fleet.sock"])

    def test_unset_socket_inside_a_pane_targets_and_checks_the_same_server(self):
        # A bare `tmux` inside a pane talks to the server in $TMUX, named or custom-path, not tmux-<uid>/default.
        # The command path and the self-supervision check must both resolve to that server.
        other = "/tmp/fleetctl-test/custom/elsewhere.sock"
        env = {"TMUX": other + ",4242,0", "TMUX_TMPDIR": "/tmp/fleetctl-test"}
        with patch.dict(os.environ, env):
            rt = TmuxRuntime()
            self.assertEqual(rt.socket_path(), other)
            self.assertEqual(rt._base(), ["tmux", "-S", other])
            self.assertTrue(rt.hosts_current_process())
            # A configured socket is never overridden by $TMUX.
            self.assertEqual(TmuxRuntime(socket="fleet")._base(), ["tmux", "-L", "fleet"])
            self.assertFalse(TmuxRuntime(socket="fleet").hosts_current_process())


class ScopeFailClosedTests(unittest.TestCase):
    def assert_refused_without_session(self, rt, scope="fleet-9002.slice"):
        calls = []
        real = rt._run

        def spy(args):
            calls.append(args[0])
            return real(args)

        rt._run = spy
        with self.assertRaises(ScopeUnavailable):
            rt.spawn("scoped-9002", "sleep 30", scope=scope)
        self.assertNotIn("new-session", calls)

    def test_failing_wrapper_refuses(self):
        self.assert_refused_without_session(TmuxRuntime(scope_cmd="false {slice}", tmux_bin="/nonexistent/tmux"))

    def test_missing_wrapper_binary_refuses(self):
        self.assert_refused_without_session(
            TmuxRuntime(scope_cmd="/nonexistent/systemd-run --slice={slice} --", tmux_bin="/nonexistent/tmux"))

    def test_empty_wrapper_refuses(self):
        self.assert_refused_without_session(TmuxRuntime(scope_cmd="", tmux_bin="/nonexistent/tmux"))

    def test_wrapper_without_placeholder_refuses(self):
        self.assert_refused_without_session(TmuxRuntime(scope_cmd="env", tmux_bin="/nonexistent/tmux"))

    def test_hanging_wrapper_refuses(self):
        rt = TmuxRuntime(scope_cmd="sleep 5 {slice}", timeout_s=0.2, tmux_bin="/nonexistent/tmux")
        self.assert_refused_without_session(rt, scope="1")

    def test_probe_gets_the_spawn_env(self):
        # This wrapper only works when FLEET_K is set, which only the env prefix provides.
        rt = TmuxRuntime(scope_cmd="""sh -c '[ -n "$FLEET_K" ] && exec "$@"; exit 4' {slice}""",
                         tmux_bin="/nonexistent/tmux")
        with self.assertRaises(ScopeUnavailable):
            rt.check_scope("fleet-9008.slice")
        rt.check_scope("fleet-9008.slice", env={"FLEET_K": "1"})

    def test_ack_shim_goes_between_wrapper_and_command(self):
        rt = TmuxRuntime(scope_cmd="wrap {slice}")
        self.assertEqual(rt.build_command(["agent"], scope="s", ack="/t/started"),
                         ["wrap", "s", "sh", "-c", fleetctl.runtime.ACK_SHIM, "fleetctl-ack", "/t/started",
                          "agent"])
        self.assertEqual(rt.build_command(["agent"], ack="/t/started"), ["agent"])


class HasSessionTests(unittest.TestCase):
    def test_timeout_counts_as_alive(self):
        def hang(*a, **k):
            raise subprocess.TimeoutExpired(a[0], 5)

        with patch.object(fleetctl.tmux.subprocess, "run", hang):
            self.assertTrue(TmuxRuntime().has_session("agent-9003"))

    def test_missing_tmux_is_not_alive(self):
        self.assertFalse(TmuxRuntime(tmux_bin="/nonexistent/tmux").has_session("agent-9003"))

    def test_read_side_calls_do_not_raise_on_timeout(self):
        def hang(*a, **k):
            raise subprocess.TimeoutExpired(a[0], 5)

        rt = TmuxRuntime()
        with patch.object(fleetctl.tmux.subprocess, "run", hang):
            self.assertIsNone(rt.capture_pane("agent-9003"))
            self.assertIsNone(rt.pane_facts("agent-9003"))
            self.assertFalse(rt.send_keys("agent-9003", "Enter"))
            self.assertFalse(rt.send_literal("agent-9003", "hi"))
            self.assertFalse(rt.kill("agent-9003"))


class FactoryTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for key in ("FLEETCTL_SESSION_RUNTIME", "FLEETCTL_TMUX_SOCKET", "FLEETCTL_TMUX_TIMEOUT_S",
                    "FLEETCTL_SCOPE_CMD"):
            os.environ.pop(key, None)

    def test_defaults(self):
        rt = fleetctl.session_runtime_from_env()
        self.assertIsInstance(rt, TmuxRuntime)
        self.assertEqual((rt.socket, rt.timeout_s, rt.scope_cmd), ("", 5.0, fleetctl.DEFAULT_SCOPE_CMD))

    def test_configured(self):
        os.environ.update({"FLEETCTL_TMUX_SOCKET": "fleet", "FLEETCTL_TMUX_TIMEOUT_S": "2.5",
                           "FLEETCTL_SCOPE_CMD": "wrap {slice}"})
        rt = fleetctl.session_runtime_from_env()
        self.assertEqual((rt.socket, rt.timeout_s, rt.scope_cmd), ("fleet", 2.5, "wrap {slice}"))

    def test_bad_timeout_falls_back(self):
        for bad in ("soon", "0", "-3", "nan", "inf", "-inf"):
            os.environ["FLEETCTL_TMUX_TIMEOUT_S"] = bad
            self.assertEqual(fleetctl.session_runtime_from_env().timeout_s, 5.0)

    def test_unknown_runtime_refused(self):
        os.environ["FLEETCTL_SESSION_RUNTIME"] = "screen"
        with self.assertRaises(ValueError):
            fleetctl.session_runtime_from_env()


class PackagingTests(unittest.TestCase):
    def test_rpm_tree_imports_fleetctl(self):
        r = subprocess.run([sys.executable, str(ROOT / "tools" / "check-packaged-imports.py"), "fleetctl",
                            "fleetctl.runtime", "fleetctl.tmux"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           check=False)
        self.assertEqual(r.returncode, 0, r.stdout.decode("utf-8", "replace"))

    def test_missing_package_fails(self):
        r = subprocess.run([sys.executable, str(ROOT / "tools" / "check-packaged-imports.py"),
                            "fleetctl_not_shipped"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
        self.assertNotEqual(r.returncode, 0)


@unittest.skipUnless(HAVE_TMUX, "tmux not installed")
class RealTmuxTests(unittest.TestCase):
    """Every case runs on its own socket file in a temp directory, and the server is killed afterwards."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="fleetctl-test-")
        self.sock = os.path.join(self.dir, "tmux.sock")
        self.rt = TmuxRuntime(socket=self.sock, timeout_s=5, width=120, height=40)
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.addCleanup(subprocess.run, ["tmux", "-S", self.sock, "kill-server"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)

    def wait_for(self, name, needle, deadline_s=5.0):
        end = time.monotonic() + deadline_s
        text = None
        while time.monotonic() < end:
            text = self.rt.capture_pane(name)
            if text and needle in text:
                return text
            time.sleep(0.05)
        self.fail("%r never appeared in pane %s; last capture: %r" % (needle, name, text))

    def test_no_server_means_no_session(self):
        self.assertFalse(self.rt.has_session("agent-9101"))
        self.assertIsNone(self.rt.capture_pane("agent-9101"))
        self.assertIsNone(self.rt.pane_facts("agent-9101"))

    def test_styled_capture_reads_a_real_dim_prompt(self):
        from fleetctl.panes import IDLE, UNSENT, ClaudeCodeClassifier
        rule = "─" * 40
        for name, style, state in (("agent-9111", "\\033[2m", IDLE), ("agent-9112", "\\033[38;5;2m", UNSENT)):
            path = os.path.join(self.dir, name)
            with open(path, "w", encoding="utf-8") as f:
                f.write("printf '%s\\n❯\u00a0" % rule + style + "check the sync\\033[0m          \\n%s\\nready\\n'\n"
                        "exec sleep 60\n" % rule)
            self.rt.spawn(name, ["sh", path], env={"LC_ALL": "C.UTF-8"})
            self.wait_for(name, "ready")
            self.assertNotIn("\x1b", self.rt.capture_pane(name))
            text = self.rt.capture_styled(name)
            self.assertIn("\x1b[", text)
            self.assertEqual(ClaudeCodeClassifier().classify(text).state, state)

    def test_spawn_env_capture_facts_kill(self):
        self.rt.spawn("agent-9102", "echo ready-$FLEET_X; exec sleep 60", cwd=self.dir,
                      env={"FLEET_X": "abc"})
        self.assertTrue(self.rt.has_session("agent-9102"))
        self.wait_for("agent-9102", "ready-abc")
        facts = self.rt.pane_facts("agent-9102")
        self.assertIsInstance(facts, PaneFacts)
        self.assertFalse(facts.dead)
        self.assertIsInstance(facts.pid, int)
        self.assertEqual((facts.width, facts.height), (120, 40))
        self.assertEqual(os.path.realpath(facts.path), os.path.realpath(self.dir))
        self.assertTrue(self.rt.kill("agent-9102"))
        self.assertFalse(self.rt.has_session("agent-9102"))
        self.assertFalse(self.rt.kill("agent-9102"))

    def test_duplicate_spawn_refused(self):
        self.rt.spawn("agent-9103", "exec sleep 60")
        with self.assertRaises(SessionError):
            self.rt.spawn("agent-9103", "exec sleep 60")

    def test_exact_name_match(self):
        self.rt.spawn("agent-9104-long", "exec sleep 60")
        self.assertFalse(self.rt.has_session("agent-9104"))
        self.assertFalse(self.rt.kill("agent-9104"))
        self.assertTrue(self.rt.has_session("agent-9104-long"))

    def test_send_literal_and_keys(self):
        self.rt.spawn("agent-9105", "exec cat")
        self.wait_for("agent-9105", "")
        self.assertTrue(self.rt.send_literal("agent-9105", "C-c is not a key here; $HOME stays literal",
                                             enter=True))
        self.wait_for("agent-9105", "C-c is not a key here; $HOME stays literal")
        self.assertTrue(self.rt.has_session("agent-9105"))
        self.assertTrue(self.rt.send_keys("agent-9105", "C-c"))
        end = time.monotonic() + 5
        while self.rt.has_session("agent-9105") and time.monotonic() < end:
            time.sleep(0.05)
        self.assertFalse(self.rt.has_session("agent-9105"), "C-c as a key name should stop cat")

    def test_scope_wrapper_applies(self):
        rt = TmuxRuntime(socket=self.sock, scope_cmd="env FLEET_SLICE={slice}")
        rt.spawn("agent-9106", "echo slice-$FLEET_SLICE; exec sleep 60", scope="fleet-9106.slice")
        self.wait_for("agent-9106", "slice-fleet-9106.slice")

    def test_scope_refusal_creates_no_session(self):
        rt = TmuxRuntime(socket=self.sock, scope_cmd="false {slice}")
        with self.assertRaises(ScopeUnavailable):
            rt.spawn("agent-9107", "exec sleep 60", scope="fleet-9107.slice")
        self.assertFalse(rt.has_session("agent-9107"))

    # A wrapper that passes the `true` probe but does something else with the real command.
    PROBE_ONLY = """sh -c '[ "$1" = true ] && exec "$@"; %s' {slice}"""

    def test_wrapper_failing_in_pane_kills_session(self):
        rt = TmuxRuntime(socket=self.sock, scope_cmd=self.PROBE_ONLY % "exit 3")
        with self.assertRaises(ScopeUnavailable):
            rt.spawn("agent-9108", "exec sleep 60", scope="fleet-9108.slice")
        self.assertFalse(rt.has_session("agent-9108"))

    def test_wrapper_hanging_in_pane_is_killed(self):
        rt = TmuxRuntime(socket=self.sock, timeout_s=1, scope_cmd=self.PROBE_ONLY % "exec sleep 60")
        with self.assertRaises(ScopeUnavailable):
            rt.spawn("agent-9109", "exec sleep 60", scope="fleet-9109.slice")
        self.assertFalse(rt.has_session("agent-9109"))

    def test_scoped_spawn_leaves_no_ack_files(self):
        before = set(os.listdir(tempfile.gettempdir()))
        rt = TmuxRuntime(socket=self.sock, scope_cmd="env FLEET_SLICE={slice}")
        rt.spawn("agent-9110", "exec sleep 60", scope="fleet-9110.slice")
        self.assertTrue(rt.has_session("agent-9110"))
        leftover = {n for n in set(os.listdir(tempfile.gettempdir())) - before if n.startswith("fleetctl-ack-")}
        self.assertEqual(leftover, set())

    def time_out_after(self, real_call):
        """A _run that lets new-session reach the server (or not), then times out like a slow client."""
        real = self.rt._run

        def run(args):
            if args[0] == "new-session":
                if real_call:
                    real(args)
                raise subprocess.TimeoutExpired(args, self.rt.timeout_s)
            return real(args)

        return run

    def test_spawn_timeout_kills_session_created_late(self):
        self.rt._run = self.time_out_after(real_call=True)
        with self.assertRaises(SessionError):
            self.rt.spawn("agent-9111", "exec sleep 60")
        self.assertFalse(self.rt.has_session("agent-9111"))

    def test_spawn_timeout_without_session_raises(self):
        self.rt._run = self.time_out_after(real_call=False)
        with self.assertRaises(SessionError):
            self.rt.spawn("agent-9112", "exec sleep 60")
        self.assertFalse(self.rt.has_session("agent-9112"))

    def test_spawn_never_kills_an_existing_session(self):
        self.rt.spawn("agent-9113", "exec sleep 60")
        self.rt._run = self.time_out_after(real_call=True)
        with self.assertRaises(SessionError):
            self.rt.spawn("agent-9113", "exec sleep 60")
        self.assertTrue(self.rt.has_session("agent-9113"))

    def owner_tag(self, name):
        r = subprocess.run(["tmux", "-S", self.sock, "show-options", "-v", "-t", "=%s:" % name, "@fleetctl_spawn_id"],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False)
        return r.stdout.decode().strip()

    def test_spawn_tags_session_with_fresh_owner_id(self):
        self.rt.spawn("agent-9114", "exec sleep 60")
        self.rt.spawn("agent-9115", "exec sleep 60")
        a, b = self.owner_tag("agent-9114"), self.owner_tag("agent-9115")
        self.assertTrue(a and b)
        self.assertNotEqual(a, b)

    def test_spawn_timeout_spares_a_rival_created_after_the_check(self):
        # Another caller creates the same name between our absence check and our (timed-out) create.
        rival = TmuxRuntime(socket=self.sock, timeout_s=5)
        real = self.rt._run

        def run(args):
            if args[0] == "new-session":
                rival.spawn("agent-9116", "exec sleep 60")
                rival_tag = self.owner_tag("agent-9116")
                real(args)      # fails: the name is taken, and the rest of the list (our tag) is skipped
                self.assertEqual(self.owner_tag("agent-9116"), rival_tag)
                raise subprocess.TimeoutExpired(args, self.rt.timeout_s)
            return real(args)

        self.rt._run = run
        with self.assertRaises(SessionError) as cm:
            self.rt.spawn("agent-9116", "exec sleep 60")
        self.assertIn("indeterminate", str(cm.exception))
        self.assertTrue(rival.has_session("agent-9116"), "the rival's session must survive our cleanup")


    # ---- reap_dead ----
    def dead_session(self, name, tagged=True):
        """A session whose only pane has exited and is kept, next to a live session."""
        if not self.rt.has_session("keeper-9120"):
            self.rt.spawn("keeper-9120", "exec sleep 60")
        self.tmux("set-option", "-g", "remain-on-exit", "on")
        if tagged:
            self.rt.spawn(name, "true")
        else:
            self.tmux("new-session", "-d", "-s", name, "true")
        self.wait_dead(name)

    def tmux(self, *args):
        return subprocess.run(["tmux", "-S", self.sock] + list(args), stdout=subprocess.PIPE, check=True).stdout.decode()

    def wait_dead(self, name):
        end = time.monotonic() + 5
        while not self.rt.pane_facts(name).dead:
            self.assertLess(time.monotonic(), end, "the pane never died")
            time.sleep(0.05)

    def test_reap_ends_a_dead_session_of_ours(self):
        self.dead_session("agent-9121")
        self.tmux("new-window", "-d", "-t", "=agent-9121:", "true")     # a second dead window changes nothing
        end = time.monotonic() + 5
        while "0" in self.tmux("list-panes", "-s", "-t", "=agent-9121:", "-F", "#{pane_dead}"):
            self.assertLess(time.monotonic(), end)
            time.sleep(0.05)
        self.assertEqual(self.rt.reap_dead("agent-9121", keep_last=True), REAPED)
        self.assertFalse(self.rt.has_session("agent-9121"))
        self.assertTrue(self.rt.has_session("keeper-9120"))
        self.assertIsNone(self.rt.reap_dead("keeper-9120"), "a live session")
        self.assertIsNone(self.rt.reap_dead("agent-9121"), "no such session")
        self.assertTrue(self.rt.has_session("keeper-9120"))

    def test_reap_keeps_a_live_second_window_or_pane(self):
        for name, more in (("agent-9122", "new-window"), ("agent-9123", "split-window")):
            self.dead_session(name)
            self.tmux(more, "-d", "-t", "=%s:" % name, "sleep 60")
            self.assertTrue(self.rt.pane_facts(name).dead, "the active pane is the dead one")
            self.assertIsNone(self.rt.reap_dead(name))
            self.assertTrue(self.rt.has_session(name))

    def test_reap_leaves_foreign_and_last_sessions_alone(self):
        self.dead_session("agent-9124", tagged=False)
        self.assertEqual(self.rt.reap_dead("agent-9124"), FOREIGN)
        self.tmux("set-option", "-t", "=agent-9124:", "@fleetctl_spawn_id", "x},1}")     # not a tag spawn() writes
        self.assertEqual(self.rt.reap_dead("agent-9124"), FOREIGN)
        self.assertTrue(self.rt.has_session("agent-9124"))
        self.dead_session("agent-9125")
        self.rt.kill("agent-9124")
        self.rt.kill("keeper-9120")
        self.assertEqual(self.rt.reap_dead("agent-9125", keep_last=True), LAST)
        self.assertTrue(self.rt.has_session("agent-9125"))
        self.assertEqual(self.rt.reap_dead("agent-9125"), REAPED)       # the server went with it

    def test_reap_checks_again_in_the_command_that_ends_it(self):
        def revive():
            self.tmux("respawn-pane", "-t", "=agent-9126:", "sleep 60")

        def retag():
            self.tmux("set-option", "-t", "=agent-9126:", "@fleetctl_spawn_id", "0" * 32)

        def lonely():
            self.rt.kill("keeper-9120")

        real = self.rt._run
        for change in (revive, retag, lonely):
            with self.subTest(change=change.__name__):
                self.dead_session("agent-9126")

                def run(args):
                    if args[0] == "if-shell":
                        self.rt._run = real
                        change()
                    return real(args)

                self.rt._run = run
                self.assertIsNone(self.rt.reap_dead("agent-9126", keep_last=True))
                self.assertIs(self.rt._run.__func__, real.__func__, "the kill command was never sent")
                self.assertTrue(self.rt.has_session("agent-9126"))
                self.rt.kill("agent-9126")


class RowArgvTests(unittest.TestCase):
    """The registry row -> tmux argv mapping (tmux_socket, tmux_cmd)."""

    def run_argv(self, rt, call):
        seen = []

        def fake_run(argv, **kw):
            seen.append(argv)
            return subprocess.CompletedProcess(argv, 0, b"", b"")

        with patch.object(fleetctl.tmux.subprocess, "run", fake_run):
            call(rt)
        return seen

    def test_row_without_tmux_fields_is_the_configured_runtime(self):
        base = TmuxRuntime(socket="fleet")
        self.assertIs(base.for_row({"name": "agent-a"}), base)
        self.assertIs(base.for_row(None), base)
        self.assertIs(fleetctl.runtime_for(base, {"name": "agent-a"}), base)

    def test_socket_only_row_keeps_tmux_and_this_uid(self):
        base = TmuxRuntime(socket="fleet", timeout_s=3)
        self.assertEqual(base.for_row({"tmux_socket": "agents"})._base(), ["tmux", "-L", "agents"])
        rt = base.for_row({"tmux_socket": "/run/fleet/a.sock"})
        self.assertEqual(rt._base(), ["tmux", "-S", "/run/fleet/a.sock"])
        self.assertEqual(rt.timeout_s, 3)

    def test_tmux_cmd_row_runs_the_wrapper_on_its_socket(self):
        row = {"name": "agent-a", "tmux_socket": "/run/fleet/a.sock",
               "tmux_cmd": "sudo -n -u agent-a /usr/local/libexec/fleetctl-tmux"}
        rt = TmuxRuntime(socket="fleet").for_row(row)
        prefix = ["sudo", "-n", "-u", "agent-a", "/usr/local/libexec/fleetctl-tmux", "-S", "/run/fleet/a.sock"]
        self.assertEqual(rt._base(), prefix)
        self.assertEqual(self.run_argv(rt, lambda r: r.has_session("agent-a")),
                         [prefix + ["has-session", "-t", "=agent-a"]])
        self.assertEqual(self.run_argv(rt, lambda r: r.send_literal("agent-a", "/clear")),
                         [prefix + ["send-keys", "-t", "=agent-a:", "-l", "--", "/clear"]])
        self.assertEqual(self.run_argv(rt, lambda r: r.server_running()),
                         [prefix + ["list-sessions", "-F", "#{session_id}"]])

    def test_row_runtimes_are_reused_per_socket_and_command(self):
        base = TmuxRuntime()
        a = {"tmux_socket": "/run/fleet/a.sock", "tmux_cmd": "sudo -n -u agent-a /w"}
        self.assertIs(base.for_row(dict(a, name="x")), base.for_row(dict(a, name="y")))
        self.assertIsNot(base.for_row(a), base.for_row(dict(a, tmux_socket="/run/fleet/b.sock")))
        self.assertIsNot(base.for_row(a), base.for_row(dict(a, tmux_cmd="sudo -n -u agent-b /w")))

    def test_tmux_cmd_needs_an_absolute_socket(self):
        for sock in ("", "agents", "run/a.sock"):
            with self.assertRaises(ValueError):
                TmuxRuntime(socket=sock, cmd=["sudo", "/w"])

    def test_router_sends_each_name_to_its_rows_runtime(self):
        base = TmuxRuntime(socket="fleet")
        rows = [{"name": "agent-a", "tmux_socket": "/run/fleet/a.sock"}, {"name": "agent-c"}]
        router = fleetctl.RowRoutedRuntime(base, lambda: rows)
        self.assertEqual(router.runtime("agent-a")._base(), ["tmux", "-S", "/run/fleet/a.sock"])
        self.assertIs(router.runtime("agent-c"), base)
        self.assertIs(router.runtime("unknown"), base)


class AttachTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="fleetctl-attach-")
        self.addCleanup(tmp.cleanup)
        self.registry = Path(tmp.name) / "sessions.json"
        self.rows = [dict(name=name, host="box-a", cwd="/srv/agents/" + name, launch_cmd="run-agent " + name)
                     for name in ("plain", "named", "path", "wrapped")]
        self.rows[1]["tmux_socket"] = "agent-server"
        self.rows[2]["tmux_socket"] = "/run/fleet/path.sock"
        self.rows[3].update(tmux_socket="/run/fleet/wrapped.sock", tmux_cmd="sudo -n -u agent-user /wrapper")
        self.rows.append(dict(name="remote", host="box-b", cwd="/srv/agents/remote", launch_cmd="run-agent remote"))
        self.registry.write_text(json.dumps(self.rows))
        env = patch.dict(os.environ, {"FLEETCTL_REGISTRY_PATH": str(self.registry), "BROKER_HOST": "box-a"},
                         clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_attach_execs_on_default_and_per_row_servers(self):
        prefixes = {"plain": ["tmux", "-S", "/tmp/tmux-%d/default" % os.getuid()],
                    "named": ["tmux", "-L", "agent-server"],
                    "path": ["tmux", "-S", "/run/fleet/path.sock"],
                    "wrapped": ["sudo", "-n", "-u", "agent-user", "/wrapper", "-S", "/run/fleet/wrapped.sock"]}
        for name, prefix in prefixes.items():
            with self.subTest(name=name), patch("fleetctl.tmux.os.execvp") as execute, \
                    patch("fleetctl.tmux.subprocess.run") as run:
                fleetctl_main(["attach", name])
                execute.assert_called_once_with(prefix[0], prefix + ["attach-session", "-t", "=" + name])
                run.assert_not_called()  # No capture or timeout: the terminal belongs to the operator.

    def test_plain_row_respects_configured_server_and_inside_pane_default(self):
        for settings, prefix in (({"FLEETCTL_TMUX_SOCKET": "configured"}, ["tmux", "-L", "configured"]),
                                 ({"TMUX": "/run/operator.sock,123,0"}, ["tmux", "-S", "/run/operator.sock"])):
            with self.subTest(settings=settings), patch.dict(os.environ, settings), \
                    patch("fleetctl.tmux.os.execvp") as execute:
                fleetctl_main(["attach", "plain"])
                execute.assert_called_once_with("tmux", prefix + ["attach-session", "-t", "=plain"])

    def refused(self, name, message):
        with patch("fleetctl.tmux.os.execvp") as execute, contextlib.redirect_stderr(io.StringIO()) as err:
            with self.assertRaises(SystemExit) as cm:
                fleetctl_main(["attach", name])
            self.assertEqual(cm.exception.code, 2)
            self.assertIn(message, err.getvalue())
            execute.assert_not_called()

    def test_unknown_and_remote_names_list_only_local_choices(self):
        for name in ("missing", "remote"):
            self.refused(name, "valid names: named, path, plain, wrapped")

    def test_bad_registry_and_missing_config_refuse(self):
        self.registry.write_text("{bad json")
        self.refused("plain", "cannot load registry")
        os.environ.pop("BROKER_HOST")
        self.refused("plain", "set FLEETCTL_REGISTRY_PATH and BROKER_HOST")

    def test_unsafe_session_target_refuses_before_exec(self):
        self.rows[0]["name"] = "plain:other"
        self.registry.write_text(json.dumps(self.rows))
        self.refused("plain:other", "refusing session name")

    def test_hermes_row_has_nothing_to_attach_to(self):
        self.rows[0].update(harness="hermes", hermes_health_url="http://127.0.0.1:8700/health",
                            hermes_socket="/run/gateway/control.sock")
        self.registry.write_text(json.dumps(self.rows))
        self.refused("plain", "no terminal session")

    def test_exec_failure_is_a_clear_cli_error(self):
        with patch("fleetctl.tmux.os.execvp", side_effect=FileNotFoundError("tmux missing")), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            with self.assertRaises(SystemExit):
                fleetctl_main(["attach", "plain"])
            self.assertIn("tmux missing", err.getvalue())

    def test_row_router_forwards_attach(self):
        router = fleetctl.RowRoutedRuntime(TmuxRuntime(), lambda: self.rows)
        with patch("fleetctl.tmux.os.execvp") as execute:
            router.attach("path")
            execute.assert_called_once_with("tmux", ["tmux", "-S", "/run/fleet/path.sock",
                                                     "attach-session", "-t", "=path"])


FAKE_TMUX = ROOT / "tests" / "fixtures" / "fake_tmux.py"


class _Rows:
    def __init__(self, rows):
        self.rows, self.error = rows, ""

    def load(self):
        return [dict(r) for r in self.rows]


class TwoSocketsNeverCrossTests(unittest.TestCase):
    """Two rows, each on its own socket through its own wrapper (a fake tmux that logs every call), plus one row
    on the configured server. Every call for a row must reach only that row's socket, as that row's account."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="fleetctl-rows-")
        d = self.tmp.name
        self.sock = {n: os.path.join(d, n + ".sock") for n in ("agent-a", "agent-b", "default")}
        self.who = {"agent-a": "acct-a", "agent-b": "acct-b", "agent-c": "broker"}
        for s in self.sock.values():                 # every server up, with no sessions
            with open(s + ".state", "w") as f:
                f.write("[]")

        def cmd(who):
            return " ".join(shlex.quote(a) for a in (sys.executable, str(FAKE_TMUX), "--as", who))

        self.rows = [
            {"name": "agent-a", "cwd": d, "launch_cmd": "run-agent a", "tmux_socket": self.sock["agent-a"],
             "tmux_cmd": cmd("acct-a")},
            {"name": "agent-b", "cwd": d, "launch_cmd": "run-agent b", "tmux_socket": self.sock["agent-b"],
             "tmux_cmd": cmd("acct-b")},
            {"name": "agent-c", "cwd": d, "launch_cmd": "run-agent c"},
        ]
        self.base = TmuxRuntime(socket=self.sock["default"], cmd=shlex.split(cmd("broker")), timeout_s=10)
        self.calls_path = os.path.join(d, "calls.jsonl")

    def tearDown(self):
        self.tmp.cleanup()

    def calls(self):
        with open(self.calls_path) as f:
            return [json.loads(line) for line in f]

    def sessions(self, key):
        with open(self.sock[key] + ".state") as f:
            return json.load(f)

    def assert_never_crossed(self):
        calls = self.calls()
        self.assertTrue(calls)
        names = set(self.who)
        for c in calls:
            text = " ".join(c["args"])
            touched = {n for n in names if "=" + n in text or "-s " + n in text}
            for n in touched:
                key = n if n != "agent-c" else "default"
                self.assertEqual((c["as"], c["socket"]), (self.who[n], self.sock[key]), c)
            self.assertLessEqual(len(touched), 1, c)

    def test_supervise_spawns_each_row_on_its_own_server(self):
        from fleetctl.supervise import Supervisor
        sup = Supervisor(_Rows(self.rows), self.base)
        st = sup.sweep(now=1000.0)
        self.assertEqual({n: s["state"] for n, s in st["sessions"].items()},
                         {"agent-a": "spawned", "agent-b": "spawned", "agent-c": "spawned"})
        self.assertEqual(st["server"], "up")
        self.assertEqual((self.sessions("agent-a"), self.sessions("agent-b"), self.sessions("default")),
                         (["agent-a"], ["agent-b"], ["agent-c"]))
        st = sup.sweep(now=1001.0)
        self.assertEqual({s["state"] for s in st["sessions"].values()}, {"alive"})
        self.assert_never_crossed()

    def test_one_rows_server_down_leaves_the_others_running(self):
        from fleetctl.supervise import Supervisor
        os.unlink(self.sock["agent-b"] + ".state")
        pages = []

        class Sink:
            def escalate(self, text, subject):
                pages.append(subject)
                return True

        st = Supervisor(_Rows(self.rows), self.base, escalation=Sink()).sweep(now=1000.0)
        self.assertEqual(st["sessions"]["agent-a"]["state"], "spawned")
        self.assertEqual(st["sessions"]["agent-b"]["state"], "unchecked")
        self.assertEqual(st["server"], "down")
        self.assertEqual(st["servers"][self.sock["agent-b"]], "down")
        self.assertEqual(pages, ["server:" + self.sock["agent-b"]])
        self.assertFalse(os.path.exists(self.sock["agent-b"] + ".state"), "a down server must not be started")
        self.assert_never_crossed()

    def test_broker_inside_a_rows_server_leaves_that_server_alone(self):
        from fleetctl.supervise import Supervisor
        pages = []

        class Sink:
            def escalate(self, text, subject):
                pages.append(subject)
                return True

        # This process runs in a pane of agent-a's server: that server is never probed, swept or spawned into.
        with patch.dict(os.environ, {"TMUX": self.sock["agent-a"] + ",4242,0"}):
            self.assertFalse(self.base.hosts_current_process())
            st = Supervisor(_Rows(self.rows), self.base, escalation=Sink()).sweep(now=1000.0)
        self.assertEqual(st["sessions"]["agent-a"]["state"], "error")
        self.assertIn("inside", st["sessions"]["agent-a"]["last_error"])
        self.assertEqual((st["sessions"]["agent-b"]["state"], st["sessions"]["agent-c"]["state"]),
                         ("spawned", "spawned"))
        self.assertEqual(st["servers"][self.sock["agent-a"]], "hosts_broker")
        self.assertEqual(pages, ["server:" + self.sock["agent-a"]])
        self.assertEqual(self.sessions("agent-a"), [])
        self.assertFalse([c for c in self.calls() if c["socket"] == self.sock["agent-a"]],
                         "no tmux call may reach the server the broker runs inside")
        self.assert_never_crossed()

    def test_pane_calls_by_name_reach_only_that_rows_server(self):
        from fleetctl.clear import ClearDriver
        from fleetctl.panes import ClaudeCodeClassifier
        for key, name in (("agent-a", "agent-a"), ("agent-b", "agent-b"), ("default", "agent-c")):
            with open(self.sock[key] + ".state", "w") as f:
                json.dump([name], f)
        drv = ClearDriver(_Rows(self.rows), self.base, ClaudeCodeClassifier(), bus=None)
        self.assertIs(drv.gate.runtime, drv.panes)
        for name in ("agent-a", "agent-b", "agent-c"):
            self.assertEqual(drv.panes.capture_pane(name).strip(), "pane of " + name)
            self.assertEqual(self.calls()[-1]["args"], ["capture-pane", "-p", "-J", "-t", "=%s:" % name])
            self.assertEqual(drv.panes.capture_styled(name).strip(), "pane of " + name)
            self.assertEqual(self.calls()[-1]["args"], ["capture-pane", "-p", "-e", "-J", "-t", "=%s:" % name])
            self.assertIsNotNone(drv.panes.pane_facts(name))
            self.assertTrue(drv.panes.exit_copy_mode(name))
            self.assertTrue(drv.panes.send_literal(name, "/clear", enter=True))
        # Each server holds only its own row's session, so a crossed call above would have failed, not passed.
        self.assert_never_crossed()


if __name__ == "__main__":
    unittest.main()

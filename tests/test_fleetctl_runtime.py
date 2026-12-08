#!/usr/bin/env python3
"""fleetctl SessionRuntime: command building, scope fail-closed, timeout-as-alive, and a real tmux on a throwaway
socket. The tmux cases skip (and pass) on a host without tmux; they never touch the default tmux server."""
import os
from pathlib import Path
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


if __name__ == "__main__":
    unittest.main()

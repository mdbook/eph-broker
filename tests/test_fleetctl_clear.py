#!/usr/bin/env python3
"""fleetctl clear driver (fleetctl/clear.py), end to end: a fake bus delivers a `clear-request` DM, a fake session
runtime redraws a Claude Code pane from its own state and acts on /clear and the boot nudge the way the harness
does. Covers the happy path and every refusal path, each of which must page exactly once.

No thread, tmux or real clock: requests run synchronously and a fake clock advances on every sleep."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests" / "fixtures"))

from fleetctl import PaneFacts, SessionRuntime
from fleetctl import clear as C
from fleetctl.bus import Bus, BusMessage
from fleetctl.drivers import RESUME_LINE
from fleetctl.panes import ClaudeCodeClassifier
from fleetctl.supervise import LogEscalation
from fleetctl import codex, hermes
from fleetctl.panes import BUSY, IDLE, UNKNOWN
from codex_socket import CodexSocket

# What control_socket.call returns when the reply deadline passes, sent by the fake server so no test waits for it.
TIMED_OUT = [{"type": "done", "reason": "timeout"}]
RULE = "─" * 40
NUDGE = C.DEFAULT_NUDGE
HOST = "box-a"


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += max(s, 0.01)


class FakePane(SessionRuntime):
    """One Claude Code pane with a transcript and a ruled prompt.

    Enter on `/clear` empties the transcript (unless `clear_breaks`, which shows a dialog instead). Enter on any
    other text submits it and the pane is busy for `busy_reads` reads. `enter_ignored` is how many Enter presses
    on the nudge do nothing (a lost keypress); with `ignored_goes_busy` the agent starts working anyway, so the
    pane shows a spinner with the nudge still queued in the prompt. `busy_forever` keeps the spinner up so the pane
    never goes idle. `type_opens_dialog` puts a dialog up as soon as text is typed, `clear_keys_fail` makes the
    force-clear keys fail to send."""

    def __init__(self, composer="", busy_forever=False, command="claude", clear_breaks=False, enter_ignored=0,
                 busy_reads=2, echo=None, dead=False, ignored_goes_busy=False, type_opens_dialog=False,
                 clear_keys_fail=False):
        super().__init__()
        self.transcript = ["⏺ Long session, lots of context.", ""]
        self.composer = composer
        self.busy_forever = busy_forever
        self.busy = 0
        self.command = command
        self.clear_breaks = clear_breaks
        self.dialog = False
        self.enter_ignored = enter_ignored
        self.busy_reads = busy_reads
        self.echo = echo
        self.dead = dead
        self.ignored_goes_busy = ignored_goes_busy
        self.type_opens_dialog = type_opens_dialog
        self.clear_keys_fail = clear_keys_fail
        self.typed, self.keys, self.submitted = [], [], []

    def has_session(self, name):
        return True

    def spawn(self, *a, **kw):
        raise AssertionError("the clear driver never spawns")

    def kill(self, name):
        raise AssertionError("the clear driver never kills")

    def pane_facts(self, name):
        return PaneFacts(dead=self.dead, pid=4242, command=self.command, width=200, height=50, path="/srv/a")

    def capture_pane(self, name, lines=None):
        if self.dialog:
            return "\n".join(["⏺ Something went wrong", "", " ❯ 1. Retry", "   2. Cancel", "",
                              " Enter to confirm · Esc to cancel"]) + "\n"
        out = list(self.transcript)
        if self.busy_forever or self.busy > 0:
            self.busy = max(self.busy - 1, 0)
            out += ["✻ Pondering… (3s · esc to interrupt)", ""]
        body = self.composer.split("\n")
        out += [RULE, "❯ " + body[0]] + ["  " + b for b in body[1:]] + [RULE, "  ? for shortcuts"]
        return "\n".join(out) + "\n"

    def capture_styled(self, name):
        return self.capture_pane(name)

    def send_literal(self, name, text, enter=False):
        self.typed.append(text)
        self.composer += text if self.echo is None else self.echo
        if self.type_opens_dialog:
            self.dialog = True
        return True

    def send_keys(self, name, *keys):
        if self.clear_keys_fail and "C-u" in keys:
            return False
        self.keys.extend(keys)
        for k in keys:
            if k == "Enter":
                self._enter()
            elif k in ("C-u", "C-k"):
                self.composer = ""
        return True

    def _enter(self):
        text = self.composer
        if text == "/clear":
            self.composer = ""
            self.submitted.append(text)
            if self.clear_breaks:
                self.dialog = True
            else:
                self.transcript = ["╭───╮", "│ ✻ Welcome back │", "╰───╯", ""]
            return
        if text == NUDGE and self.enter_ignored > 0:
            self.enter_ignored -= 1
            if self.ignored_goes_busy:
                self.busy_forever = True
            return
        if text:
            self.submitted.append(text)
            self.composer = ""
            self.transcript += ["> " + text, ""]
            self.busy = self.busy_reads


class FakeBus(Bus):
    def __init__(self):
        self.on_message, self.dms, self.stopped = None, [], False

    def send_dm(self, name, text):
        self.dms.append((name, text))
        return True

    def start(self, on_message):
        self.on_message = on_message

    def stop(self):
        self.stopped = True

    def dm_from(self, sender, text="clear-request"):
        self.on_message(BusMessage(sender, sender + "-bot@chat.example.com", text, "m1"))


class FakeLoader:
    def __init__(self, rows):
        self.rows = rows

    def load(self):
        return [dict(r) for r in self.rows]


class Pager:
    def __init__(self, deliver=True):
        self.pages, self.deliver = [], deliver

    def escalate(self, text, subject):
        self.pages.append((subject, text))
        if self.deliver == "raise":
            raise RuntimeError("pager down")
        return self.deliver


def row(name, **kw):
    r = {"name": name, "host": HOST, "cwd": "/srv/agents/" + name, "launch_cmd": "run-agent " + name}
    r.update(kw)
    return r


def driver(pane, rows=None, marker=None, pager=None, **kw):
    clock = FakeClock()
    bus = FakeBus()
    pager = pager or Pager()
    drv = C.ClearDriver(FakeLoader(rows if rows is not None else [row("agent-a")]), pane, ClaudeCodeClassifier(),
                        bus, page=pager, marker=marker, host=HOST, run=lambda fn: fn(), clock=clock,
                        sleep=clock.sleep, idle_wait_s=kw.pop("idle_wait_s", 5), poll_s=1, **kw)
    drv.start()
    return drv, bus, pager, clock


class WatchOnlyTests(unittest.TestCase):
    def test_a_watch_only_row_without_launch_cmd_is_cleared(self):
        watched = dict(row("agent-a"), watch_only=True)
        watched.pop("launch_cmd", None)
        pane = FakePane()
        _, bus, pager, _ = driver(pane, rows=[watched])
        bus.dm_from("agent-a")
        self.assertIn("/clear", pane.submitted)
        self.assertEqual(pager.pages, [])


class CodexTests(unittest.TestCase):
    idle = [{"type": "queue", "busy": False, "items": []}, {"type": "done", "reason": "finished"}]
    busy = [{"type": "queue", "busy": True, "items": [{"id": 1}]}]
    boot = [{"type": "accepted", "id": "/new"}, {"type": "boot", "id": 7},
            {"type": "done", "reason": "finished"}]

    def run_request(self, server, **fields):
        pane = FakePane(command="codex")
        drv, bus, pager, _ = driver(pane, rows=[row("agent-a", harness="codex", codex_socket=server.path,
                                                  **fields)])
        bus.dm_from("agent-a")
        self.assertEqual(pane.typed, [])
        self.assertEqual(pane.keys, [])
        return drv, pager

    def test_clear_request_uses_socket_and_boot_is_not_sent_twice(self):
        with CodexSocket([self.idle, self.boot]) as server:
            drv, pager = self.run_request(server)
            self.assertTrue(drv.results["agent-a"].ok)
            self.assertEqual(server.requests, [{"op": "queue"},
                             {"op": "say", "text": "/new", "when": "idle", "boot": NUDGE}])
            self.assertEqual(pager.pages, [])
            self.assertFalse(drv.handle("agent-a").ok)       # same cooldown as Claude Code
            self.assertEqual(len(server.requests), 2)

    def test_run_as_clear_uses_allowed_peer_and_no_tmux(self):
        peer = os.getuid() + 1
        real_socket = codex.socket.socket

        class PeerSocket(real_socket):
            def getsockopt(self, *args):
                return codex.struct.pack("3i", 1, peer, 1)

        with CodexSocket([self.idle, self.boot]) as server:
            with patch.object(codex.socket, "socket", PeerSocket):
                drv, pager = self.run_request(server, run_as="agent-user", hermes_peer_uid=peer)
            self.assertTrue(drv.results["agent-a"].ok)
            self.assertEqual(pager.pages, [])
            self.assertEqual(server.requests, [{"op": "queue"},
                             {"op": "say", "text": "/new", "when": "idle", "boot": NUDGE}])

    def test_busy_self_request_waits_for_idle_then_resets_and_boots(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "status.json"
            path.write_text(json.dumps({"thread_id": "old"}))

            def change_thread(n):
                if n == 4:
                    path.write_text(json.dumps({"thread_id": "new"}))

            with CodexSocket([self.busy, self.busy, self.idle, self.boot], change_thread) as server:
                drv, pager = self.run_request(server, codex_state_dir=directory)
                self.assertTrue(drv.results["agent-a"].ok)
                self.assertEqual(server.requests, [{"op": "queue"}] * 3 +
                                 [{"op": "say", "text": "/new", "when": "idle", "boot": NUDGE}])
                self.assertEqual(codex.thread_id({"codex_state_dir": directory}), "new")
                self.assertEqual(drv.clock(), 1001.0)
                self.assertIn("agent-a", drv._last)
                self.assertEqual(pager.pages, [])

    def test_busy_queue_times_out_without_reset_or_cooldown(self):
        with CodexSocket([self.busy] * 11) as server:
            drv, pager = self.run_request(server)
            self.assertFalse(drv.results["agent-a"].ok)
            self.assertIn("timed out waiting for idle", drv.results["agent-a"].reason)
            self.assertEqual(drv.clock(), 1005.0)       # the configured five-second idle wait
            self.assertEqual(server.requests, [{"op": "queue"}] * 11)
            self.assertNotIn("agent-a", drv._last)
            self.assertEqual(len(pager.pages), 1)
            self.assertNotIn("agent-a", drv._running)

    def test_timed_out_reply_is_polled_again_until_idle(self):
        with CodexSocket([self.busy, TIMED_OUT, self.busy, self.idle, self.boot]) as server:
            drv, pager = self.run_request(server)
            self.assertTrue(drv.results["agent-a"].ok, drv.results["agent-a"])
            self.assertEqual(server.requests, [{"op": "queue"}] * 4 +
                             [{"op": "say", "text": "/new", "when": "idle", "boot": NUDGE}])
            self.assertEqual(pager.pages, [])

    def test_timed_out_replies_until_the_deadline_refuse_without_reset(self):
        with CodexSocket([TIMED_OUT] * 11) as server:
            drv, pager = self.run_request(server)
            self.assertFalse(drv.results["agent-a"].ok)
            self.assertIn("gateway did not answer in time", drv.results["agent-a"].reason)
            self.assertEqual(drv.clock(), 1005.0)
            self.assertEqual(server.requests, [{"op": "queue"}] * 11)
            self.assertNotIn("agent-a", drv._last)
            self.assertEqual(len(pager.pages), 1)

    def test_busy_then_unknown_queue_refuses_without_reset(self):
        with CodexSocket([self.busy, [{"type": "queue"}]]) as server:
            drv, pager = self.run_request(server)
            self.assertFalse(drv.results["agent-a"].ok)
            self.assertEqual(server.requests, [{"op": "queue"}] * 2)
            self.assertEqual(drv.clock(), 1000.5)
            self.assertNotIn("agent-a", drv._last)
            self.assertEqual(len(pager.pages), 1)

    def test_unknown_queue_never_sends_new(self):
        for replies in ([{"type": "queue"}], [{"type": "error", "error": "unsupported request"}]):
            with self.subTest(replies=replies), CodexSocket([replies]) as server:
                drv, pager = self.run_request(server)
                self.assertFalse(drv.results["agent-a"].ok)
                self.assertEqual(server.requests, [{"op": "queue"}])
                self.assertEqual(len(pager.pages), 1)

    def test_turn_and_plugin_dispatch_race_refuse_without_nudge(self):
        for error in ("busy: /new refused mid-turn", "busy: plugin dispatch in progress",
                      "busy: /new refused, the composer is not empty (a draft, a dialog, or copy mode)"):
            replies = [{"type": "error", "error": error}, {"type": "done", "reason": "rejected"}]
            with self.subTest(error=error), CodexSocket([self.idle, replies]) as server:
                drv, pager = self.run_request(server)
                self.assertFalse(drv.results["agent-a"].ok)
                self.assertEqual(len(server.requests), 2)
                self.assertNotIn("agent-a", drv._last)       # rejection was not a submitted reset
                self.assertEqual(len(pager.pages), 1)

    def test_boot_confirms_even_if_a_later_error_or_close_occurs(self):
        for tail in ([{"type": "error", "error": "late error"}, {"type": "done", "reason": "error"}], []):
            with CodexSocket([self.idle, self.boot[:2] + tail]) as server:
                drv, pager = self.run_request(server)
                self.assertTrue(drv.results["agent-a"].ok)
                self.assertEqual(len(server.requests), 2)
                self.assertEqual(pager.pages, [])

    def test_finished_or_held_without_boot_sends_separate_nudge(self):
        for reason in ("finished", "held"):
            replies = ([{"type": "accepted", "id": "/new"}, {"type": "done", "reason": "finished"}]
                       if reason == "finished" else [{"type": "held", "id": "/new"}])
            with CodexSocket([self.idle, replies, [{"type": "accepted", "id": 8}]]) as server:
                drv, pager = self.run_request(server)
                self.assertTrue(drv.results["agent-a"].ok)
                self.assertEqual(server.requests[-1], {"op": "say", "text": NUDGE})
                self.assertEqual(pager.pages, [])

    def test_thread_change_recovers_odd_reply_but_still_needs_nudge(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "status.json"
            path.write_text(json.dumps({"thread_id": "old"}))

            def change_thread(n):
                if n == 2:
                    path.write_text(json.dumps({"thread_id": "new"}))

            with CodexSocket([self.idle, [], [{"type": "accepted", "id": 9}]], change_thread) as server:
                drv, pager = self.run_request(server, codex_state_dir=directory)
                self.assertTrue(drv.results["agent-a"].ok)
                self.assertEqual(server.requests[-1], {"op": "say", "text": NUDGE})
                self.assertEqual(pager.pages, [])

    def test_closed_reply_and_unaccepted_nudge_fail(self):
        for replies in ([self.idle, []], [self.idle, [{"type": "done", "reason": "finished"}],
                                          [{"type": "error", "error": "rejected"}]]):
            with CodexSocket(replies) as server:
                drv, pager = self.run_request(server)
                self.assertFalse(drv.results["agent-a"].ok)
                self.assertEqual(len(pager.pages), 1)

    def test_socket_pointer_default_path_and_missing_socket(self):
        with CodexSocket([self.idle]) as server:
            path = Path(server.directory.name) / "codex-driver.sock"
            Path(str(path) + ".path").write_text(server.path + "\n")
            entry = {"codex_state_dir": server.directory.name}
            self.assertEqual(codex.command_socket(entry), server.path)
            self.assertEqual(codex.observe(entry).state, IDLE)
            Path(str(path) + ".path").write_text("\n")
            self.assertEqual(codex.command_socket(entry), str(path))
        self.assertEqual(codex.observe({}).state, UNKNOWN)
        self.assertEqual(codex.observe({"codex_socket": "/nonexistent/codex.sock"}).state, UNKNOWN)

    def test_wire_skips_noise_and_preserves_done_reason(self):
        replies = [b"not json\n[]\n", {"type": "accepted", "id": 1}, {"type": "done", "reason": "finished"}]
        with CodexSocket([replies]) as server:
            lines, why = codex.call({"codex_socket": server.path}, {"op": "queue"})
            self.assertIsNone(why)
            self.assertEqual(codex.verdict(lines), (True, None, "finished"))

    def test_read_timeout_and_request_limit(self):
        with CodexSocket([[]]) as server:
            with patch.object(codex.time, "monotonic", side_effect=[0, 2]):
                lines, why = codex.call({"codex_socket": server.path}, {"op": "queue"}, timeout=1)
            self.assertIsNone(why)
            self.assertEqual(lines, [{"type": "done", "reason": "timeout"}])
        lines, why = codex.call({"codex_socket": "/unused"}, {"op": "say", "text": "x" * codex.MAX_BYTES})
        self.assertIsNone(lines)
        self.assertIn("byte limit", why)

    def test_foreign_uid_refuses_before_sending_and_allowed_uid_works(self):
        peer = os.getuid() + 1
        with CodexSocket([self.idle]) as server:
            # A wrapper substitutes only SO_PEERCRED; the transport remains a real same-uid Unix socket.
            real_socket = codex.socket.socket

            class PeerSocket(real_socket):
                def getsockopt(self, *args):
                    return codex.struct.pack("3i", 1, peer, 1)

            with patch.object(codex.socket, "socket", PeerSocket):
                # Use a second listener because the refused connection sends no request.
                with real_socket(codex.socket.AF_UNIX, codex.socket.SOCK_STREAM) as unused:
                    path = os.path.join(server.directory.name, "foreign.sock")
                    unused.bind(path)
                    unused.listen()
                    self.assertEqual(codex.call({"codex_socket": path}, {"op": "queue"}),
                                     (None, "socket peer is another uid"))
                self.assertEqual(codex.observe({"codex_socket": server.path, "hermes_peer_uid": peer}).state, IDLE)

    def test_registry_observer_does_not_use_claude_classifier(self):
        for busy, state in ((False, IDLE), (True, BUSY)):
            with CodexSocket([[{"type": "queue", "busy": busy}]]) as server:
                drv = driver(FakePane(command="bash"), rows=[row("agent-a", harness="codex",
                                                                codex_socket=server.path)])[0]
                self.assertEqual(drv.observe("agent-a").state, state)
        drv = driver(FakePane(), rows=[row("agent-a", harness="unknown")])[0]
        self.assertEqual(drv.observe("agent-a").state, UNKNOWN)
        self.assertFalse(drv.handle("agent-a").ok)


class HermesTests(unittest.TestCase):
    idle = [{"type": "queue", "busy": False, "session_id": "s-9001"}]
    busy = [{"type": "queue", "busy": True, "session_id": "s-9001"}]
    finished = [{"type": "accepted", "id": 1}, {"type": "done", "reason": "finished"}]
    held = [{"type": "held", "id": 1}]
    accepted = [{"type": "accepted", "id": 2}]
    new = {"op": "say", "text": "/new", "when": "idle", "silent": True}
    nudge = {"op": "say", "text": NUDGE, "when": "idle", "silent": True}
    busy_refusal = [{"type": "error", "error": "busy: SECRET draft"}, {"type": "done", "reason": "rejected"}]

    def request(self, path, **fields):
        class NoPane(FakePane):
            def __getattribute__(self, attr):
                if attr in ("has_session", "session_state", "capture_pane", "capture_styled", "pane_facts",
                            "send_keys", "send_literal", "exit_copy_mode", "server_running"):
                    raise AssertionError("a hermes row used tmux: " + attr)
                return super().__getattribute__(attr)

        drv, bus, pager, _ = driver(NoPane(), rows=[row("agent-a", harness="hermes", hermes_socket=path, **fields)])
        bus.dm_from("agent-a")
        return drv, pager

    def refused(self, drv, pager, text, cooldown):
        result = drv.results["agent-a"]
        self.assertFalse(result.ok)
        self.assertIn(text, result.reason)
        self.assertEqual(len(pager.pages), 1)
        self.assertEqual("agent-a" in drv._last, cooldown)
        self.assertNotIn("SECRET", pager.pages[0][1] + result.reason)

    def test_finished_or_held_reset_then_nudge(self):
        for reply in (self.finished, self.held, [{"type": "done", "reason": "held"}]):
            with self.subTest(reply=reply), CodexSocket([self.idle, reply, self.accepted]) as server:
                drv, pager = self.request(server.path)
                self.assertTrue(drv.results["agent-a"].ok, drv.results["agent-a"])
                self.assertEqual(server.requests, [{"op": "queue"}, self.new, self.nudge])
                self.assertEqual(pager.pages, [])
                self.assertFalse(drv.handle("agent-a").ok)      # cooling down
                self.assertEqual(len(server.requests), 3)

    def test_busy_at_the_start_waits_for_idle(self):
        with CodexSocket([self.busy, self.busy, self.idle, self.finished, self.accepted]) as server:
            drv, pager = self.request(server.path)
            self.assertTrue(drv.results["agent-a"].ok)
            self.assertEqual(server.requests, [{"op": "queue"}] * 3 + [self.new, self.nudge])
        with CodexSocket([self.busy] * 11) as server:
            drv, pager = self.request(server.path)
            self.refused(drv, pager, "timed out waiting for idle", False)
            self.assertEqual(server.requests, [{"op": "queue"}] * 11)

    def test_timed_out_reply_is_polled_again_until_idle(self):
        with CodexSocket([self.busy, TIMED_OUT, self.idle, self.finished, self.accepted]) as server:
            drv, pager = self.request(server.path)
            self.assertTrue(drv.results["agent-a"].ok, drv.results["agent-a"])
            self.assertEqual(server.requests, [{"op": "queue"}] * 3 + [self.new, self.nudge])
            self.assertEqual(pager.pages, [])

    def test_timed_out_replies_until_the_deadline_refuse_without_new(self):
        with CodexSocket([TIMED_OUT] * 11) as server:
            drv, pager = self.request(server.path)
            self.refused(drv, pager, "gateway did not answer in time", False)
            self.assertNotIn("no busy flag", drv.results["agent-a"].reason)
            self.assertEqual(drv.clock(), 1005.0)
            self.assertEqual(server.requests, [{"op": "queue"}] * 11)

    def test_definite_answer_before_a_timeout_refuses_at_once(self):
        for reply in ({"type": "error", "error": "SECRET"}, {"type": "queue", "busy": "SECRET"}):
            with self.subTest(reply=reply), CodexSocket([self.busy, [reply] + TIMED_OUT]) as server:
                drv, pager = self.request(server.path)
                self.refused(drv, pager, "no busy flag", False)
                self.assertEqual(server.requests, [{"op": "queue"}] * 2)

    def test_busy_refusal_sends_no_nudge_and_starts_no_cooldown(self):
        reply = [{"type": "error", "error": "busy: SECRET draft"}, {"type": "done", "reason": "rejected"}]
        with CodexSocket([self.idle, reply]) as server:
            drv, pager = self.request(server.path)
            self.refused(drv, pager, "busy refusal", False)
            self.assertEqual(server.requests, [{"op": "queue"}, self.new])

    def test_any_other_outcome_refuses_without_server_text(self):
        for reply, text in (([{"type": "error", "error": "SECRET"}, {"type": "done", "reason": "finished"}], "error"),
                            ([{"type": "error", "error": "SECRET"}] + self.held, "error"),
                            ([{"type": "done", "reason": "SECRET"}], "done=other"),
                            ([{"type": "done", "reason": ["SECRET"]}], "done=other"),
                            (self.finished[:1], "done=closed"), ([], "done=closed")):
            with self.subTest(reply=reply), CodexSocket([self.idle, reply]) as server:
                drv, pager = self.request(server.path)
                self.refused(drv, pager, text, True)
                self.assertEqual(server.requests, [{"op": "queue"}, self.new])

    def test_unknown_queue_never_sends_new(self):
        for reply in ([{"type": "queue"}, {"type": "done"}], [{"type": "queue", "busy": "false"}],
                      [{"type": "queue", "busy": 0}], [{"type": "error", "error": "SECRET"}]):
            with self.subTest(reply=reply), CodexSocket([reply]) as server:
                drv, pager = self.request(server.path)
                self.refused(drv, pager, "no busy flag", False)
                self.assertEqual(server.requests, [{"op": "queue"}])

    def test_socket_gone_before_or_after_the_idle_read(self):
        drv, pager = self.request("/nonexistent/control.sock")
        self.refused(drv, pager, "command socket absent", False)
        with CodexSocket([self.idle]) as server:
            def remove(n):
                os.unlink(server.path)
            server.before_reply = remove
            drv, pager = self.request(server.path)
            self.refused(drv, pager, "command socket absent", False)

    def test_nudge_not_accepted_is_paged(self):
        for reply in ([{"type": "error", "error": "SECRET"}], []):
            with self.subTest(reply=reply), CodexSocket([self.idle, self.held, reply]) as server:
                drv, pager = self.request(server.path)
                self.refused(drv, pager, "boot nudge was not accepted", True)
                self.assertEqual(server.requests, [{"op": "queue"}, self.new, self.nudge])      # sent only once

    def test_a_held_nudge_counts_as_taken(self):
        with CodexSocket([self.idle, self.held, self.held]) as server:
            drv, pager = self.request(server.path)
            self.assertTrue(drv.results["agent-a"].ok, drv.results["agent-a"])
            self.assertEqual((server.requests[-1], pager.pages), (self.nudge, []))

    def test_a_nudge_refused_as_busy_is_sent_again_once_idle(self):
        with CodexSocket([self.idle, self.finished, self.busy_refusal, self.busy, self.idle, self.accepted]) as server:
            drv, pager = self.request(server.path)
            self.assertTrue(drv.results["agent-a"].ok, drv.results["agent-a"])
            self.assertEqual(server.requests, [{"op": "queue"}, self.new, self.nudge] + [{"op": "queue"}] * 2
                             + [self.nudge])
            self.assertEqual(pager.pages, [])

    def test_a_nudge_that_stays_refused_as_busy_is_paged(self):
        # Busy until the wait is over, and idle to every queue read but still refusing: both end, in one page.
        for replies in ([self.busy] * 11, [self.idle, self.busy_refusal] * 10):
            with self.subTest(replies=len(replies)), \
                    CodexSocket([self.idle, self.finished, self.busy_refusal] + replies) as server:
                drv, pager = self.request(server.path)
                self.refused(drv, pager, "boot nudge was not accepted", True)
                self.assertEqual(len(server.requests), 3 + len(replies))

    def test_wrong_peer_uid_is_refused_before_anything_is_sent(self):
        peer = os.getuid() + 1
        real_socket = hermes.socket.socket

        class PeerSocket(real_socket):
            def getsockopt(self, *args):
                return codex.struct.pack("3i", 1, peer, 1)

        with CodexSocket([]) as server, patch.object(hermes.socket, "socket", PeerSocket):
            drv, pager = self.request(server.path)
            self.refused(drv, pager, "socket peer is another uid", False)
            self.assertEqual(server.requests, [])
        with CodexSocket([self.idle, self.finished, self.accepted]) as server, \
                patch.object(hermes.socket, "socket", PeerSocket):
            drv, _ = self.request(server.path, run_as="agent-user", hermes_peer_uid=peer)
            self.assertTrue(drv.results["agent-a"].ok)

    def test_observer(self):
        for reply, state in ((self.idle, IDLE), (self.busy, BUSY), ([{"type": "queue"}, {"type": "done"}], UNKNOWN)):
            with CodexSocket([reply]) as server:
                drv = driver(FakePane(), rows=[row("agent-a", harness="hermes", hermes_socket=server.path)])[0]
                self.assertEqual(drv.observe("agent-a").state, state)


class HappyPathTests(unittest.TestCase):
    def test_clear_request_clears_confirms_and_nudges(self):
        pane = FakePane()
        drv, bus, pager, _ = driver(pane)
        bus.dm_from("agent-a")
        self.assertEqual(drv.results["agent-a"], C.ClearResult(True, "cleared and nudged"))
        self.assertEqual(pane.submitted, ["/clear", NUDGE])
        self.assertEqual(pane.typed, ["/clear", NUDGE])
        self.assertNotIn("Long session", pane.capture_pane("agent-a"))
        self.assertEqual(pager.pages, [])

    def test_unsent_text_is_force_cleared_first(self):
        pane = FakePane(composer="half a thought")
        drv, bus, pager, _ = driver(pane)
        bus.dm_from("agent-a")
        self.assertTrue(drv.results["agent-a"].ok)
        self.assertEqual(pane.submitted, ["/clear", NUDGE])
        self.assertNotIn("half a thought", pane.typed)
        self.assertEqual(pager.pages, [])

    def test_lost_enter_on_the_nudge_is_retried_once(self):
        pane = FakePane(enter_ignored=1)
        drv, bus, pager, _ = driver(pane)
        bus.dm_from("agent-a")
        self.assertTrue(drv.results["agent-a"].ok, drv.results["agent-a"])
        self.assertEqual(pane.submitted, ["/clear", NUDGE])
        self.assertEqual(pager.pages, [])

    def test_nudge_completed_by_dim_text_gets_no_second_enter(self):
        class Ghost(FakePane):
            """After the first (lost) Enter the prompt holds half the nudge and the harness draws the rest dim."""

            def capture_styled(self, name):
                text = self.capture_pane(name)
                if self.enter_ignored == 0 and NUDGE in text:
                    text = text.replace(NUDGE, NUDGE[:9] + "\x1b[2m" + NUDGE[9:] + "\x1b[0m")
                return text

        pane = Ghost(enter_ignored=1)
        drv, bus, pager, _ = driver(pane)
        bus.dm_from("agent-a")
        self.assertFalse(drv.results["agent-a"].ok)
        self.assertEqual((pane.submitted, pane.keys.count("Enter")), (["/clear"], 2))    # one each, no retry
        self.assertEqual(len(pager.pages), 1)

    def test_verb_is_exact_but_case_and_space_tolerant(self):
        pane = FakePane()
        drv, bus, pager, _ = driver(pane)
        bus.dm_from("agent-a", "  Clear-Request\n")
        self.assertTrue(drv.results["agent-a"].ok)

    def test_marker_posted_once_on_a_confirmed_clear(self):
        posted = []
        pane = FakePane()
        drv, bus, pager, _ = driver(pane, marker=lambda n: posted.append(n) or True)
        bus.dm_from("agent-a")
        self.assertEqual(posted, ["agent-a"])

    def test_failing_marker_does_not_refuse(self):
        def marker(name):
            raise RuntimeError("bus down")
        pane = FakePane()
        drv, bus, pager, _ = driver(pane, marker=marker)
        bus.dm_from("agent-a")
        self.assertTrue(drv.results["agent-a"].ok)
        self.assertEqual(pager.pages, [])

    def test_stop_stops_the_bus(self):
        drv, bus, _, _ = driver(FakePane())
        drv.stop()
        self.assertTrue(bus.stopped)


class RefusalTests(unittest.TestCase):
    def assertRefusedOnce(self, drv, pager, name="agent-a"):
        self.assertFalse(drv.results[name].ok)
        self.assertEqual(len(pager.pages), 1, pager.pages)
        self.assertEqual(pager.pages[0][0], "clear:" + name)
        self.assertIn(name, pager.pages[0][1])

    def test_prose_is_ignored_not_paged(self):
        pane = FakePane()
        drv, bus, pager, _ = driver(pane)
        bus.dm_from("agent-a", "please clear-request me when you get a chance")
        self.assertEqual((drv.results, pager.pages, pane.typed), ({}, [], []))

    def test_session_on_another_host(self):
        pane = FakePane()
        drv, bus, pager, _ = driver(pane, rows=[row("agent-a")])
        bus.dm_from("agent-b")
        self.assertRefusedOnce(drv, pager, "agent-b")
        self.assertIn("not a session on this host", pager.pages[0][1])
        self.assertEqual(pane.typed, [])

    def test_stood_down_session(self):
        pane = FakePane()
        drv, bus, pager, _ = driver(pane, rows=[row("agent-a", stood_down=True)])
        bus.dm_from("agent-a")
        self.assertRefusedOnce(drv, pager)
        self.assertEqual(pane.typed, [])

    def test_registry_read_raises(self):
        class Broken:
            def load(self):
                raise OSError("gone")
        pane = FakePane()
        drv, bus, pager, _ = driver(pane)
        drv.loader = Broken()
        bus.dm_from("agent-a")
        self.assertRefusedOnce(drv, pager)

    def test_cooldown(self):
        pane = FakePane()
        drv, bus, pager, clock = driver(pane, cooldown_s=600)
        bus.dm_from("agent-a")
        self.assertTrue(drv.results["agent-a"].ok)
        bus.dm_from("agent-a")
        self.assertRefusedOnce(drv, pager)
        self.assertIn("cooling down", pager.pages[0][1])
        self.assertEqual(pane.submitted.count("/clear"), 1)
        clock.t += 600
        bus.dm_from("agent-a")
        self.assertTrue(drv.results["agent-a"].ok)
        self.assertEqual(pane.submitted.count("/clear"), 2)

    def test_gate_refusal_does_not_start_the_cooldown(self):
        pane = FakePane(busy_forever=True)
        drv, bus, pager, _ = driver(pane, cooldown_s=600)
        bus.dm_from("agent-a")
        self.assertRefusedOnce(drv, pager)
        pane.busy_forever = False
        bus.dm_from("agent-a")
        self.assertTrue(drv.results["agent-a"].ok)

    def test_one_clear_at_a_time_per_agent(self):
        pane = FakePane()
        drv, bus, pager, _ = driver(pane)
        inner = []
        real_deliver = drv.gate.deliver

        def deliver(name, text):
            if not inner:
                inner.append(drv.handle(name))  # a second request arrives mid-clear
            return real_deliver(name, text)
        drv.gate.deliver = deliver
        bus.dm_from("agent-a")
        self.assertEqual(inner[0].ok, False)
        self.assertIn("already running", inner[0].reason)
        self.assertTrue(drv.results["agent-a"].ok)
        self.assertEqual(len(pager.pages), 1)

    def test_busy_pane_never_goes_idle(self):
        pane = FakePane(busy_forever=True)
        drv, bus, pager, _ = driver(pane)
        bus.dm_from("agent-a")
        self.assertRefusedOnce(drv, pager)
        self.assertEqual(pane.typed, [])

    def test_not_the_harness(self):
        pane = FakePane(command="bash")
        drv, bus, pager, _ = driver(pane)
        bus.dm_from("agent-a")
        self.assertRefusedOnce(drv, pager)
        self.assertEqual(pane.typed, [])

    def test_dead_pane(self):
        pane = FakePane(dead=True)
        drv, bus, pager, _ = driver(pane)
        bus.dm_from("agent-a")
        self.assertRefusedOnce(drv, pager)

    def test_dialog_up(self):
        pane = FakePane()
        pane.dialog = True
        drv, bus, pager, _ = driver(pane)
        bus.dm_from("agent-a")
        self.assertRefusedOnce(drv, pager)
        self.assertEqual(pane.keys, [])

    def test_garbled_echo_is_not_submitted(self):
        pane = FakePane(echo="/clea")
        drv, bus, pager, _ = driver(pane)
        bus.dm_from("agent-a")
        self.assertRefusedOnce(drv, pager)
        self.assertEqual(pane.submitted, [])

    def test_clear_not_confirmed(self):
        pane = FakePane(clear_breaks=True)
        drv, bus, pager, _ = driver(pane)
        bus.dm_from("agent-a")
        self.assertRefusedOnce(drv, pager)
        self.assertIn("did not come back to an empty prompt", pager.pages[0][1])
        self.assertEqual(pane.submitted, ["/clear"])
        self.assertNotIn("Enter", pane.keys[1:], "no Enter may be pressed on the dialog")

    def test_nudge_never_submitted(self):
        pane = FakePane(enter_ignored=5)
        drv, bus, pager, _ = driver(pane)
        bus.dm_from("agent-a")
        self.assertRefusedOnce(drv, pager)
        self.assertIn("still in the prompt", pager.pages[0][1])
        self.assertEqual(pane.keys.count("Enter"), 3)      # /clear, the nudge, one retry

    def test_busy_with_the_nudge_still_queued_is_not_submitted(self):
        pane = FakePane(enter_ignored=5, ignored_goes_busy=True)
        drv, bus, pager, _ = driver(pane)
        bus.dm_from("agent-a")
        self.assertRefusedOnce(drv, pager)
        self.assertIn("still in the prompt", pager.pages[0][1])
        self.assertEqual(pane.submitted, ["/clear"])
        self.assertEqual(pane.keys.count("Enter"), 2)      # /clear and the nudge; no retry on a busy pane

    def test_garbled_echo_with_failed_cleanup_pages_once(self):
        for kw in ({"type_opens_dialog": True}, {"clear_keys_fail": True}):
            with self.subTest(**kw):
                pane = FakePane(echo="/clea", **kw)
                drv, bus, pager, _ = driver(pane)
                bus.dm_from("agent-a")
                self.assertRefusedOnce(drv, pager)
                self.assertNotIn("Enter", pane.keys)
                self.assertEqual(pane.submitted, [])
                self.assertIn("did not hold exactly the command", drv.results["agent-a"].reason)

    def test_refusal_is_dmed_to_the_requester_with_the_reason(self):
        for name, pane, why in (("agent-a", FakePane(busy_forever=True), "pane is not idle"),
                                ("agent-a", FakePane(command="bash"), "foreground process"),
                                ("agent-b", FakePane(), "not a session on this host")):
            with self.subTest(why=why):
                drv, bus, pager, _ = driver(pane)
                bus.dm_from(name)
                self.assertRefusedOnce(drv, pager, name)
                self.assertEqual([to for to, _ in bus.dms], [name])
                self.assertIn(why, bus.dms[0][1])
                self.assertIn(drv.results[name].reason, bus.dms[0][1])

    def test_no_refusal_dm_for_success_prose_or_a_forced_clear(self):
        drv, bus, _, _ = driver(FakePane())
        bus.dm_from("agent-a")
        self.assertTrue(drv.results["agent-a"].ok)
        bus.dm_from("agent-a", "please clear me")
        self.assertFalse(drv.handle("agent-a").ok)         # cooling down; the context watcher's entry point
        self.assertEqual(bus.dms, [])

    def test_failing_refusal_dm_never_raises(self):
        for send in (lambda name, text: False, lambda name, text: 1 / 0):
            drv, bus, pager, _ = driver(FakePane(command="bash"))
            bus.send_dm = send
            bus.dm_from("agent-a")
            self.assertRefusedOnce(drv, pager)

    def test_page_failure_never_raises(self):
        for deliver in (False, "raise"):
            pane = FakePane(command="bash")
            drv, bus, pager, _ = driver(pane, pager=Pager(deliver))
            bus.dm_from("agent-a")
            self.assertFalse(drv.results["agent-a"].ok)

    def test_internal_error_refuses_and_pages(self):
        pane = FakePane()
        drv, bus, pager, _ = driver(pane)
        drv.gate.deliver = lambda name, text: 1 / 0
        bus.dm_from("agent-a")
        self.assertRefusedOnce(drv, pager)
        self.assertIn("ZeroDivisionError", pager.pages[0][1])

    def test_pages_never_hold_pane_text(self):
        pane = FakePane(composer="secret draft", echo="nope")
        drv, bus, pager, _ = driver(pane)
        bus.dm_from("agent-a")
        self.assertFalse(drv.results["agent-a"].ok)
        self.assertTrue(pager.pages)
        for _, text in pager.pages:
            self.assertNotIn("secret draft", text)


class CompactPane(FakePane):
    """A pane that also acts on /compact: busy until `compact_takes_s` have passed on `clock`, then an empty prompt.
    With None it does nothing, with "dialog" it opens a dialog, with "lost" the Enter is lost and the agent starts on
    something else."""
    clock, compact_takes_s, until = None, 60, None

    def capture_pane(self, name, lines=None):
        if self.until is not None:
            self.busy = 1 if self.clock() < self.until else 0
        return super().capture_pane(name, lines)

    def _enter(self):
        if self.composer != "/compact":
            self.until = None
            return super()._enter()
        if self.compact_takes_s == "lost":
            self.busy_forever = True
            return
        self.submitted.append(self.composer)
        self.composer = ""
        if self.compact_takes_s == "dialog":
            self.dialog = True
        elif self.compact_takes_s is not None:
            self.until = self.clock() + self.compact_takes_s


class CompactTests(unittest.TestCase):
    done = ["/compact", RESUME_LINE]

    def ask(self, takes=60, pane=None, word="compact-request", **kw):
        pane = pane or CompactPane()
        pane.compact_takes_s = takes
        drv, bus, pager, pane.clock = driver(pane, compact=True, **kw)
        if word:
            bus.dm_from("agent-a", word)
        return drv, bus, pager, pane

    def refused(self, drv, bus, pager, text):
        result = drv.compact_results["agent-a"]
        self.assertFalse(result.ok)
        self.assertIn(text, result.reason)
        self.assertEqual([subject for subject, _ in pager.pages], ["compact:agent-a"])
        self.assertIn("fleetctl compact on box-a: agent-a: refused: ", pager.pages[0][1])
        self.assertEqual(bus.dms, [("agent-a", "Your compact-request did not complete: " + result.reason)])

    def test_compact_goes_busy_then_idle_then_resumes(self):
        for takes in (3, 60, 590):
            with self.subTest(takes=takes):
                posted = []
                drv, bus, pager, pane = self.ask(takes, CompactPane(composer="half a thought"),
                                                 marker=lambda n: posted.append(n) or True)
                self.assertEqual(drv.compact_results["agent-a"], C.ClearResult(True, "compacted and resumed"))
                self.assertEqual((pane.typed, pane.submitted), (self.done, self.done))
                self.assertGreaterEqual(drv.clock(), 1000 + takes)
                self.assertEqual((posted, pager.pages, bus.dms, drv.results), (["agent-a"], [], [], {}))

    def test_a_lost_enter_on_the_resume_line_is_retried_once(self):
        class Lossy(CompactPane):
            lost = 1

            def _enter(self):
                if self.composer == RESUME_LINE and self.lost:
                    self.lost -= 1
                else:
                    super()._enter()

        drv, _, pager, pane = self.ask(pane=Lossy())
        self.assertTrue(drv.compact_results["agent-a"].ok, drv.compact_results)
        self.assertEqual((pane.submitted, pager.pages), (self.done, []))

    def test_not_confirmed_pages_and_types_nothing_more(self):
        for takes, text in ((None, "not seen working on it (idle"), ("dialog", "not seen working on it (dialog"),
                            ("lost", "the command is still in the prompt"), (601, "did not go idle again (timeout")):
            with self.subTest(takes=takes):
                drv, bus, pager, pane = self.ask(takes)
                self.refused(drv, bus, pager, text)
                self.assertEqual((pane.typed, pane.keys.count("Enter")), (["/compact"], 1))
                self.assertIn("agent-a", drv._last)
                pane.clock.t += 60                      # it finishes late: still nothing is typed
                self.assertEqual((pane.typed, drv._running, drv._compacting), (["/compact"], set(), set()))

    def test_the_wait_is_a_setting(self):
        drv, bus, pager, _ = self.ask(60, compact_s=30)
        self.refused(drv, bus, pager, "did not go idle again")
        self.assertLess(drv.clock(), 1040)

    def test_busy_dialog_and_other_refusals_type_nothing_and_start_no_cooldown(self):
        dialog = CompactPane()
        dialog.dialog = True
        for pane, rows, text in ((CompactPane(busy_forever=True), None, "pane is not idle"),
                                 (dialog, None, "pane is not idle: dialog"),
                                 (CompactPane(command="bash"), None, "pane is not idle"),
                                 (CompactPane(), [], "not a session on this host"),
                                 (CompactPane(), [row("agent-a", stood_down=True)], "stood down"),
                                 (CompactPane(), [row("agent-a", harness="other")], "unsupported")):
            with self.subTest(text=text):
                drv, bus, pager, _ = self.ask(pane=pane, rows=rows)
                self.refused(drv, bus, pager, text)
                self.assertEqual((pane.typed, pane.keys, drv._last), ([], [], {}))

    def test_a_clear_and_a_compact_never_overlap(self):
        for first, second in (("compact", "clear"), ("clear", "compact")):
            with self.subTest(first=first):
                drv, bus, pager, pane = self.ask(word=None)
                observe, asked = drv.gate.observe, []

                def during(name):
                    if pane.submitted and not asked:
                        asked.append(True)
                        bus.dm_from("agent-a", second + "-request")
                    return observe(name)
                drv.gate.observe = during
                bus.dm_from("agent-a", first + "-request")
                results = {"clear": drv.results, "compact": drv.compact_results}
                self.assertTrue(results[first]["agent-a"].ok, results)
                self.assertIn("already running", results[second]["agent-a"].reason)
                self.assertEqual([subject for subject, _ in pager.pages], [second + ":agent-a"])
                self.assertNotIn("/" + second, pane.typed)

    def test_both_share_the_cooldown(self):
        for first, second in (("compact", "clear"), ("clear", "compact")):
            with self.subTest(first=first):
                drv, bus, pager, pane = self.ask(word=first + "-request")
                bus.dm_from("agent-a", second + "-request")
                results = {"clear": drv.results, "compact": drv.compact_results}
                self.assertIn("cooling down", results[second]["agent-a"].reason)
                self.assertNotIn("/" + second, pane.typed)
                pane.clock.t += 600
                bus.dm_from("agent-a", second + "-request")
                self.assertTrue(results[second]["agent-a"].ok, results)
                self.assertEqual(len(pager.pages), 1)

    def test_a_compact_page_does_not_hold_back_a_clear_page(self):
        drv, _, pager, _ = self.ask()
        self.assertFalse(drv.handle("agent-a", what=C.COMPACT).ok)
        self.assertFalse(drv.handle("agent-a", retry=True).ok)      # the same reason, but about a clear
        self.assertEqual([subject for subject, _ in pager.pages], ["compact:agent-a", "clear:agent-a"])

    def test_off_ignores_the_word_and_the_gate_refuses_the_command(self):
        pane = CompactPane()
        drv, bus, pager, _ = driver(pane)
        bus.dm_from("agent-a", "compact-request")
        self.assertEqual((drv.compact_results, pager.pages, pane.typed), ({}, [], []))
        for text in ("/compact", RESUME_LINE):
            self.assertFalse(drv.gate.deliver("agent-a", text).ok)
        self.assertFalse(drv.handle("agent-a", what=C.COMPACT).ok)
        self.assertEqual((pane.typed, pane.keys), ([], []))

    # ---- Codex and Hermes ----
    sockets = (("codex", "codex_socket", {"op": "say", "text": "/compact", "when": "idle"}),
               ("hermes", "hermes_socket", {"op": "say", "text": "/compress", "when": "idle", "silent": True}))

    def over_socket(self, harness, key, replies):
        with CodexSocket(replies) as server:
            drv, bus, pager, pane = self.ask(rows=[row("agent-a", **{"harness": harness, key: server.path})],
                                             marker=lambda n: self.posted.append(n) or True)
        self.assertEqual((pane.typed, pane.keys), ([], []))
        return drv, bus, pager, server.requests

    def test_socket_harnesses_stop_listening_once_accepted(self):
        idle, busy = HermesTests.idle, HermesTests.busy
        late = [{"type": "accepted", "id": 1}, {"type": "error", "error": "late"}]
        for harness, key, request in self.sockets:
            for reply in (late, [{"type": "held", "id": 1}]):
                with self.subTest(harness=harness, reply=reply):
                    self.posted = []
                    drv, bus, pager, sent = self.over_socket(harness, key, [busy, idle, reply])
                    self.assertTrue(drv.compact_results["agent-a"].ok, drv.compact_results)
                    self.assertEqual(sent, [{"op": "queue"}] * 2 + [request])
                    self.assertEqual((self.posted, pager.pages, bus.dms), (["agent-a"], [], []))
                    self.assertIn("cooling down", drv.handle("agent-a").reason)

    def test_socket_harness_refusals_send_nothing_more(self):
        idle, busy = HermesTests.idle, HermesTests.busy
        for harness, key, request in self.sockets:
            for replies, text, cooldown in (
                    ([busy] * 11, request["text"] + " refused: timed out waiting for idle", False),
                    ([[{"type": "queue"}]], "no busy flag", False),
                    ([idle, [{"type": "error", "error": "busy: SECRET dialog"}]], "busy refusal", False),
                    ([idle, [{"type": "error", "error": "SECRET"}]], "not confirmed (error", True),
                    ([idle, [{"type": "done", "reason": "SECRET"}]], "done=other", True),
                    ([idle, TIMED_OUT], "done=timeout", True), ([idle, []], "done=closed", True)):
                with self.subTest(harness=harness, text=text):
                    self.posted = []
                    drv, bus, pager, sent = self.over_socket(harness, key, replies)
                    self.refused(drv, bus, pager, text)
                    self.assertEqual(len(sent), len(replies))
                    self.assertTrue(all(r in ({"op": "queue"}, request) for r in sent), sent)
                    self.assertEqual(("agent-a" in drv._last, self.posted), (cooldown, []))
                    self.assertNotIn("SECRET", pager.pages[0][1])


class SuccessLogTests(unittest.TestCase):
    """A clear or compact that worked logs its outcome once, whatever the harness."""

    def outcome(self, word, replies=None, pane=None, **fields):
        """Run one request. Returns its ClearResult and how many log lines carry the outcome text."""
        pane = pane or CompactPane()
        with CodexSocket(replies or []) as server:
            if fields:
                fields[fields["harness"] + "_socket"] = server.path
            drv, bus, _, pane.clock = driver(pane, rows=[row("agent-a", **fields)], compact=True)
            with self.assertLogs("eph-broker.fleetctl", "INFO") as logs:
                C.log.info("start")                 # assertLogs fails when nothing at all is logged
                bus.dm_from("agent-a", word)
        result = (drv.compact_results if word == "compact-request" else drv.results)["agent-a"]
        lines = [r.getMessage() for r in logs.records if r.levelname == "INFO"]
        return result, lines.count("fleetctl clear: agent-a: " + result.reason)

    def test_one_line_per_success_for_every_harness(self):
        idle, held = HermesTests.idle, HermesTests.held
        for word, replies, fields in (
                ("clear-request", None, {}),
                ("clear-request", [idle, held, HermesTests.accepted], {"harness": "hermes"}),
                ("clear-request", [CodexTests.idle, CodexTests.boot], {"harness": "codex"}),
                ("compact-request", None, {}),
                ("compact-request", [idle, held], {"harness": "hermes"}),
                ("compact-request", [idle, held], {"harness": "codex"})):
            with self.subTest(word=word, **fields):
                result, count = self.outcome(word, replies, **fields)
                self.assertTrue(result.ok, result)
                self.assertEqual(count, 1)

    def test_a_refusal_logs_no_success_line(self):
        for replies, pane, fields in ((None, CompactPane(clear_breaks=True), {}),
                                      ([HermesTests.idle, TIMED_OUT], None, {"harness": "hermes"})):
            with self.subTest(**fields):
                result, count = self.outcome("clear-request", replies, pane, **fields)
                self.assertFalse(result.ok, result)
                self.assertEqual(count, 0)


_ENV = ("FLEETCTL_COMPACT", "FLEETCTL_COMPACT_WAIT_S",
        "FLEETCTL_CLEAR", "FLEETCTL_CLEAR_COOLDOWN_S", "FLEETCTL_CLEAR_CONFIRM_S", "FLEETCTL_CLEAR_SUBMIT_S",
        "FLEETCTL_CLEAR_NUDGE", "FLEETCTL_CLEAR_PAGE_TO", "FLEETCTL_CLEAR_MARKER_TO", "FLEETCTL_CLEAR_MARKER_TEXT",
        "FLEETCTL_BUS", "FLEETCTL_REGISTRY_PATH", "BROKER_HOST", "FLEETCTL_SESSION_RUNTIME",
        "FLEETCTL_PANE_CLASSIFIER", "FLEETCTL_IDLE_WAIT_S")


def env(**kw):
    clean = {k: v for k, v in os.environ.items() if k not in _ENV}
    clean.update(kw)
    return patch.dict(os.environ, clean, clear=True)


class SendBus:
    def __init__(self, known):
        self.known, self.dms = known, []

    def send_dm(self, name, text):
        self.dms.append((name, text))
        return name in self.known()


class ConfigTests(unittest.TestCase):
    def test_off_by_default(self):
        with env():
            self.assertFalse(C.enabled())
            self.assertIsNone(C.from_env(runtime=FakePane(), bus=FakeBus()))
            self.assertIsNone(C.start_from_env())

    def test_on_without_a_bus_is_disabled(self):
        with env(FLEETCTL_CLEAR="1"):
            self.assertIsNone(C.from_env(runtime=FakePane()))

    def test_defaults(self):
        with env(FLEETCTL_CLEAR="1", BROKER_HOST=HOST):
            drv = C.from_env(runtime=FakePane(), bus=FakeBus())
        self.assertEqual((drv.cooldown_s, drv.confirm_s, drv.submit_s, drv.nudge, drv.host),
                         (C.DEFAULT_COOLDOWN_S, C.DEFAULT_CONFIRM_S, C.DEFAULT_SUBMIT_S, C.DEFAULT_NUDGE, HOST))
        self.assertIsInstance(drv.page_sink, LogEscalation)
        self.assertIsNone(drv.marker)
        self.assertEqual(drv.gate.allowed, frozenset({"/clear", C.DEFAULT_NUDGE}))

    def test_compact_settings(self):
        with env(FLEETCTL_COMPACT="1"), patch.object(C.log, "error") as error:
            self.assertIsNone(C.from_env(runtime=FakePane(), bus=FakeBus()))
            self.assertEqual(error.call_count, 1)
        for wait, want in (("", 600), ("90", 90), ("0", 600)):
            with env(FLEETCTL_CLEAR="1", FLEETCTL_COMPACT="1", FLEETCTL_COMPACT_WAIT_S=wait,
                     FLEETCTL_CLEAR_MARKER_TO="fleet-log", FLEETCTL_REGISTRY_PATH="/nonexistent/registry.json"):
                bus = SendBus(lambda: ["fleet-log"])
                drv = C.from_env(runtime=FakePane(), bus=FakeBus(), bus_factory=lambda known: bus)
                self.assertEqual(drv.compact_s, want)
                self.assertEqual(drv.gate.allowed, {"/clear", C.DEFAULT_NUDGE, "/compact", RESUME_LINE})
                drv.marker("agent-a")
                drv.compact_marker("agent-a")
                self.assertEqual([text for _, text in bus.dms], ["agent-a is clearing its context (clear-request)",
                                                                 "agent-a is compacting its context (compact-request)"])

    def test_bad_numbers_fall_back(self):
        with env(FLEETCTL_CLEAR="1", FLEETCTL_CLEAR_COOLDOWN_S="nan", FLEETCTL_CLEAR_CONFIRM_S="0",
                 FLEETCTL_CLEAR_SUBMIT_S="soon"):
            drv = C.from_env(runtime=FakePane(), bus=FakeBus())
        self.assertEqual((drv.cooldown_s, drv.confirm_s, drv.submit_s),
                         (C.DEFAULT_COOLDOWN_S, C.DEFAULT_CONFIRM_S, C.DEFAULT_SUBMIT_S))

    def test_multiline_nudge_disables(self):
        with env(FLEETCTL_CLEAR="1", FLEETCTL_CLEAR_NUDGE="line one\x1bline two"):
            self.assertIsNone(C.from_env(runtime=FakePane(), bus=FakeBus()))

    def test_unknown_classifier_disables(self):
        with env(FLEETCTL_CLEAR="1", FLEETCTL_PANE_CLASSIFIER="vim"):
            self.assertIsNone(C.from_env(runtime=FakePane(), bus=FakeBus()))

    def test_page_and_marker_over_the_bus(self):
        with tempfile.TemporaryDirectory() as d:
            reg = os.path.join(d, "registry.json")
            with open(reg, "w") as f:
                json.dump({"sessions": [row("agent-a")]}, f)
            made = []

            def factory(known):
                made.append(SendBus(known))
                return made[-1]
            with env(FLEETCTL_CLEAR="1", FLEETCTL_REGISTRY_PATH=reg, BROKER_HOST=HOST,
                     FLEETCTL_CLEAR_PAGE_TO="Operator", FLEETCTL_CLEAR_MARKER_TO="fleet-log",
                     FLEETCTL_CLEAR_MARKER_TEXT="{name} compacting"):
                drv = C.from_env(runtime=FakePane(command="bash"), bus=FakeBus(), bus_factory=factory)
                clock = FakeClock()
                drv.gate.clock, drv.gate.sleep = clock, clock.sleep      # no real waiting on the refusal
                self.assertTrue(drv.marker("agent-a"))
                drv.handle("agent-a")
        pages = [dm for b in made for dm in b.dms if dm[0] == "operator"]
        markers = [dm for b in made for dm in b.dms if dm[0] == "fleet-log"]
        self.assertEqual(markers, [("fleet-log", "agent-a compacting")])
        self.assertEqual(len(pages), 1)
        self.assertIn("agent-a: refused", pages[0][1])

    def test_marker_off_without_recipient_or_bus(self):
        with env():
            self.assertIsNone(C.marker_from_env(lambda known: SendBus(known)))
        with env(FLEETCTL_CLEAR_MARKER_TO="fleet-log"):
            self.assertIsNone(C.marker_from_env(lambda known: None))


if __name__ == "__main__":
    unittest.main()

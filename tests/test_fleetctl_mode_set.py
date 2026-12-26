#!/usr/bin/env python3
"""Changing the fleet's mode (FileModeSink in fleetctl/mode.py, fleetctl/mode_set.py, `fleetctl mode`). The mode file, the
registry and the after-command are real, in a temp folder. The bus is a fake."""
import contextlib
import io
import json
import logging
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fleetctl import __main__ as cli
from fleetctl import mode as M
from fleetctl import mode_set as S

# Odd bytes, line ends and spaces on purpose: all of them have to survive.
TEXT = (b"\xef\xbb\xbf# Fleet\r\n\r\nSay FLEET_MODE: zero to stop.  \n"
        b"FLEET_MODE: normal  \nFLEET_MODE_SINCE:\t" b"2030-01-01 (a note)\r\nFLEET_MODE_BY:alice\n\xff\xfe\x0c raw\n"
        b"CHATGPT_MODE: high\nCHATGPT_MODE_SINCE: 2030-01-02\nFLEET_MODE_OLD: min\n\n\nCHATGPT_MODE_BY: bob")
WRITER = """import sys
from fleetctl import mode
sys.stdin.readline()
try:
    print(mode.FileModeSink(sys.argv[1]).write("FLEET_MODE", sys.argv[2], "writer-" + sys.argv[2], "normal"))
except mode.ModeError:
    print("refused")
"""


class FakeBus:
    def __init__(self):
        self.sent, self.fail, self.on_send = [], (), lambda: None

    def send_dm(self, name, text):
        self.sent.append((name, text))
        self.on_send()
        return name not in self.fail


class ModeSet(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = os.path.join(folder.name, "mode")
        os.mkdir(self.folder)
        self.path, self.registry = os.path.join(self.folder, "fleet.md"), os.path.join(folder.name, "sessions.json")
        self.marker = os.path.join(folder.name, "after")
        self.save(TEXT)
        os.chmod(self.path, 0o664)
        row = {"cwd": "/", "launch_cmd": "run"}
        self.rows([dict(row, name="a", host="box-a"), dict(row, name="b", host="box-b", harness="claude-code"),
                   dict(row, name="c", harness="codex"), dict(row, name="old", stood_down=True),
                   dict(row, name="rests", stand_down_modes=["lean", "zero"]), dict(row, name="d", harness="hermes",
                        hermes_health_url="http://127.0.0.1:1/health", hermes_socket="/run/d.sock")])
        clean = {k: v for k, v in os.environ.items() if not k.startswith("FLEETCTL_")}
        env = patch.dict(os.environ, dict(clean, FLEETCTL_MODE_PATH=self.path, FLEETCTL_MODE_KEYS="codex=CHATGPT_MODE",
                                          FLEETCTL_REGISTRY_PATH=self.registry, FLEETCTL_BUS="fake"), clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.bus, self.pauses, self.lines = FakeBus(), [], []
        for p in (patch.dict(S.bus._IMPLS, fake=lambda names: self.bus), patch.object(time, "strftime", lambda f: "2031-02-03"),
                  patch.dict(os.environ, FLEETCTL_BUS_DOMAIN="example.com")):
            p.start()
            self.addCleanup(p.stop)
        handler, logger = logging.Handler(), logging.getLogger("eph-broker.fleetctl")
        handler.emit = lambda record: self.lines.append(record.getMessage())
        old = logger.level, logger.propagate
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
        self.addCleanup(lambda: (logger.removeHandler(handler), logger.setLevel(old[0]),
                                 setattr(logger, "propagate", old[1])))

    def save(self, raw):
        with open(self.path, "wb") as f:
            f.write(raw)

    def raw(self):
        with open(self.path, "rb") as f:
            return f.read()

    def rows(self, rows):
        with open(self.registry, "w") as f:
            json.dump(rows, f)

    def set(self, mode, axis="FLEET_MODE", **kw):
        return S.set_mode(M.from_env(), M.FileModeSink(self.path), axis, mode, "carol", sleep=self.pauses.append, **kw)

    def refused(self, text, mode="lean", **kw):
        before = self.raw()
        with self.assertRaisesRegex(M.ModeError, text):
            self.set(mode, **kw)
        self.assertEqual((self.raw(), os.listdir(self.folder), self.bus.sent), (before, ["fleet.md"], []))

    def cli(self, *argv):
        """(exit status, what it printed)"""
        out, code = io.StringIO(), 0
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), patch.object(time, "sleep"):
            try:
                cli.main(["mode"] + list(argv))
            except SystemExit as e:
                code = e.code
        return code, out.getvalue()

    # ---- the file ----
    def test_each_axis_changes_its_three_lines_and_nothing_else(self):
        self.assertTrue(self.set("lean"))
        first = (TEXT.replace(b"\nFLEET_MODE: normal  \n", b"\nFLEET_MODE: lean  \n")
                 .replace(b"\t" b"2030-01-01 (a note)\r\n", b"\t" b"2031-02-03\r\n").replace(b"_BY:alice", b"_BY: carol"))
        self.assertEqual(self.raw(), first)
        self.assertTrue(self.set("zero", axis="CHATGPT_MODE"))
        self.assertEqual(self.raw(), first.replace(b"CHATGPT_MODE: high", b"CHATGPT_MODE: zero")
                         .replace(b"2030-01-02", b"2031-02-03").replace(b"bob", b"carol"))
        self.assertEqual(os.listdir(self.folder), ["fleet.md"])

    def test_permissions_and_a_symlink_stay(self):
        link = self.path + ".link"
        os.symlink(self.path, link)
        for bits in (0o664, 0o640, 0o600):
            os.chmod(self.path, bits)
            old = os.stat(self.path)
            mode = "lean" if bits == 0o640 else "min"
            self.assertTrue(M.FileModeSink(link).write("FLEET_MODE", mode, "x", M.from_env().read("FLEET_MODE")[0]))
            new = os.stat(self.path)
            self.assertEqual((new.st_mode, new.st_uid, new.st_gid), (old.st_mode, old.st_uid, old.st_gid))
            self.assertNotEqual(new.st_ino, old.st_ino)
        self.assertTrue(os.path.islink(link))

    def test_an_owner_that_cannot_be_kept_is_refused(self):
        st = os.stat(self.path)
        other = os.stat_result(st[:4] + (st.st_uid + 1,) + st[5:])
        with patch.object(os, "fchown", side_effect=PermissionError("no")), self.assertRaisesRegex(M.ModeError, "owner"):
            M.FileModeSink(self.path)._replace(self.path, other, TEXT, TEXT, "FLEET_MODE", "normal")
        self.assertEqual((self.raw(), os.listdir(self.folder)), (TEXT, ["fleet.md"]))

    def test_a_missing_or_double_line_is_refused(self):
        for line in (b"FLEET_MODE: normal  \n", b"FLEET_MODE_SINCE:\t" b"2030-01-01 (a note)\r\n", b"FLEET_MODE_BY:alice\n"):
            self.assertIn(line, TEXT)
            for text in (TEXT.replace(b"\n" + line, b"\n"), TEXT.replace(line, line + line)):
                self.save(text)
                key = line.split(b":")[0].decode()
                self.refused("no usable|listed 2 times" if key == "FLEET_MODE" else "exactly one %s line" % key)
                with self.assertRaisesRegex(M.ModeError, "exactly one %s line" % key):     # the sink on its own
                    M.FileModeSink(self.path).write("FLEET_MODE", "lean", "x", "normal")

    def test_bad_values_are_refused(self):
        self.refused("is 'normal' and not high", expected="high")
        self.refused("not a mode of this fleet", axis="FLEET_MODE_OLD")
        self.refused("must be one of", mode="off")
        for by in ("", " ", "a\nFLEET_MODE: zero", "a\N{LINE SEPARATOR}b"):
            with self.assertRaisesRegex(M.ModeError, "one line"):
                M.FileModeSink(self.path).write("FLEET_MODE", "lean", by, "normal")
        self.save(TEXT.replace(b"normal  \n", b"normal until Monday\n"))
        self.refused("until Monday")
        self.refused("until Monday", expected="normal")

    # ---- two at once ----
    def test_of_two_writers_one_wins(self):
        for _ in range(5):
            self.save(TEXT)
            procs = [subprocess.Popen([sys.executable, "-c", WRITER, self.path, mode], cwd=str(ROOT), text=True,
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE) for mode in ("lean", "min")]
            for p in procs:
                p.stdin.write("\n")
                p.stdin.flush()
            said = [p.communicate(timeout=60)[0].strip() for p in procs]
            self.assertEqual(sorted(said), ["True", "refused"])
            winner = ("lean", "min")[said.index("True")]
            self.assertEqual(M.from_env().read("FLEET_MODE"), (winner, ""))
            self.assertIn(b"FLEET_MODE_BY: writer-%s\n" % winner.encode(), self.raw())

    def test_a_writer_that_waited_sees_the_new_file(self):
        flock, other = M.fcntl.flock, []

        def slow(f, how):                               # another writer is done between the open and the lock
            if not other:
                other.append(1)
                M.FileModeSink(self.path).write("FLEET_MODE", "min", "x", "normal")
            flock(f, how)
        with patch.object(M.fcntl, "flock", slow), self.assertRaisesRegex(M.ModeError, "is 'min' and not normal"):
            M.FileModeSink(self.path).write("FLEET_MODE", "lean", "y", "normal")
        self.assertEqual(M.from_env().read("FLEET_MODE"), ("min", ""))

    def test_an_editor_without_the_lock_is_not_overwritten(self):
        for replaced in (False, True):
            self.save(TEXT)

            def edit(*a, **kw):
                if replaced:
                    os.rename(self.path, self.marker)   # saved by a rename, even with the same content
                self.save(TEXT if replaced else TEXT + b"more")
            with patch.object(M.os, "utime", edit), self.assertRaisesRegex(M.ModeError, "meanwhile"):
                self.set("lean")
            self.assertEqual((self.raw(), os.listdir(self.folder)), (TEXT if replaced else TEXT + b"more", ["fleet.md"]))

    # ---- after the change ----
    def after(self, code):
        """An after-command that notes the file as it sees it and ends with `code`."""
        return [sys.executable, "-c", "import shutil, sys; shutil.copy(*sys.argv[1:3]); sys.exit(%d)" % code, self.path,
                self.marker]

    def test_after_command_then_messages(self):
        self.bus.on_send = lambda: self.assertTrue(os.path.exists(self.marker))
        self.assertTrue(self.set("lean", after=self.after(0)))
        with open(self.marker, "rb") as f:
            self.assertEqual(f.read(), self.raw())
        text = "FLEET_MODE: lean"                       # every host; not codex, not stood down in the file or by lean
        self.assertEqual(self.bus.sent, [("a", text), ("b", text), ("d", text)])
        self.assertEqual(self.pauses, [S.SEND_PAUSE_S] * 2)
        self.bus.sent = []
        self.assertTrue(self.set("min", axis="CHATGPT_MODE"))
        self.assertEqual(self.bus.sent, [("c", "CHATGPT_MODE: min")])

    def test_a_failing_after_command_is_reported_and_the_change_stays(self):
        hang = [sys.executable, "-c", "import time; time.sleep(60)"]
        for mode, argv, why in (("lean", self.after(3), "exit status 3"), ("min", ["/nonexistent/cmd"], "No such file"),
                                ("high", hang, "timed out")):
            self.bus.sent = []
            with patch.object(S, "AFTER_TIMEOUT_S", 0.5 if argv is hang else 60):
                self.assertFalse(self.set(mode, after=argv))
            self.assertEqual(M.from_env().read("FLEET_MODE"), (mode, ""))
            self.assertTrue(any(why in line for line in self.lines), self.lines)
            self.assertIn(("a", "FLEET_MODE: " + mode), self.bus.sent)

    def test_a_second_change_stops_the_messages(self):
        self.bus.on_send = lambda: M.FileModeSink(self.path).write("FLEET_MODE", "zero", "x", "lean")
        self.assertFalse(self.set("lean"))
        self.assertEqual(self.bus.sent, [("a", "FLEET_MODE: lean")])
        self.assertIn("(zero), stopped before telling: b, d", self.lines[-1])

    def test_a_message_that_fails_does_not_stop_the_others(self):
        self.bus.fail = ("a",)
        self.assertFalse(self.set("lean"))
        self.assertEqual([name for name, _ in self.bus.sent], ["a", "b", "d"])
        self.assertIn("not told: a", self.lines[-1])

    def test_no_bus_or_no_registry(self):
        with patch.dict(os.environ, FLEETCTL_BUS=""):
            self.assertTrue(self.set("lean"))
        with patch.dict(os.environ, FLEETCTL_BUS="unknown"):
            self.assertFalse(self.set("min"))
        self.rows("nonsense")
        self.assertFalse(self.set("high"))
        self.assertEqual((M.from_env().read("FLEET_MODE"), self.bus.sent), (("high", ""), []))

    def test_the_same_mode_and_the_dry_run_do_nothing(self):
        for kw in ({"mode": "normal"}, {"mode": "lean", "dry_run": True}):
            self.assertTrue(self.set(after=self.after(0), **kw))
        self.assertEqual((self.raw(), os.listdir(self.folder), self.bus.sent), (TEXT, ["fleet.md"], []))
        self.assertFalse(os.path.exists(self.marker))
        self.assertIn("would tell: a, b, d", self.lines[-1])
        self.refused("and not high", expected="high", dry_run=True)

    # ---- the command ----
    def test_the_command(self):
        self.assertEqual(self.cli("show"), (0, "FLEET_MODE: normal\nCHATGPT_MODE: high\n"))
        self.assertEqual(self.cli("set", "lean", "--by", "carol", "--dry-run")[0], 0)
        self.assertEqual(self.cli("set", "lean", "--by", "carol", "--expect", "min")[0], 2)
        with patch.dict(os.environ, FLEETCTL_MODE_AFTER_CMD="'open quote"):
            self.assertEqual(self.cli("set", "lean", "--by", "carol")[0], 2)
        self.assertEqual((self.raw(), self.bus.sent), (TEXT, []))
        with patch.dict(os.environ, FLEETCTL_MODE_AFTER_CMD=shlex.join(self.after(1))):
            self.assertEqual(self.cli("set", "min", "--by", "carol", "--axis", "CHATGPT_MODE", "--expect", "high")[0], 1)
        self.assertEqual(self.bus.sent, [("c", "CHATGPT_MODE: min")])
        self.assertEqual(self.cli("show"), (0, "FLEET_MODE: normal\nCHATGPT_MODE: min\n"))
        self.save(b"")
        self.assertEqual(self.cli("show")[0], 1)

    def test_without_a_path_it_refuses(self):
        with patch.dict(os.environ, FLEETCTL_MODE_PATH=""):
            for argv in (["show"], ["set", "lean", "--by", "carol"]):
                code, said = self.cli(*argv)
                self.assertEqual(code, 2)
                self.assertIn("set FLEETCTL_MODE_PATH", said)


if __name__ == "__main__":
    unittest.main()

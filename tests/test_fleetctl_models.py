#!/usr/bin/env python3
"""fleetctl model table (fleetctl/models.py): the JSON file with its last good copy, the site command with its time
limit and one-line rule, stand-down, unknown agents, and the settings. Commands are small Python scripts in a temp
directory."""
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fleetctl import models as M

LOGGER = "eph-broker.fleetctl.models"
TABLE = {"helper": {"normal": {"model": "model-a", "effort": "high"}, "saving": {"model": "model-b"}},
         "archivist": {"normal": {"model": "model-b"}, "saving": "stand-down"}}


class TempCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def write(self, name, text):
        path = os.path.join(self.dir, name)
        Path(path).write_text(text, encoding="utf-8")
        return path


class FilePolicy(TempCase):
    def policy(self, data=TABLE):
        return M.FileModelPolicy(self.write("models.json", json.dumps(data)))

    def test_model_and_effort_per_agent_and_mode(self):
        p = self.policy()
        self.assertEqual(p.model_for("helper", "normal"), ("model-a", "high"))
        self.assertEqual(p.model_for("helper", "saving"), M.ModelChoice("model-b", ""))
        self.assertFalse(p.stands_down("helper", "normal"))

    def test_stand_down_is_no_model_and_not_an_error(self):
        p = self.policy()
        with self.assertLogs(LOGGER) as cm:
            M.log.info("marker")            # assertNoLogs is Python 3.10
            self.assertIsNone(p.model_for("archivist", "saving"))
            self.assertTrue(p.stands_down("archivist", "saving"))
        self.assertEqual(len(cm.output), 1)

    def test_unknown_agent_or_mode_is_none_and_logged_once(self):
        p = self.policy()
        for name, mode, why in (("nobody", "normal", "unknown agent"), ("helper", "party", "no entry")):
            with self.assertLogs(LOGGER, "ERROR") as cm:
                self.assertIsNone(p.model_for(name, mode))
                self.assertIsNone(p.model_for(name, mode))
                self.assertFalse(p.stands_down(name, mode))
            self.assertEqual(len(cm.output), 1)
            self.assertIn(name, cm.output[0])
            self.assertIn(why, cm.output[0])

    def test_an_edit_applies_and_a_problem_that_returns_is_logged_again(self):
        p = self.policy({})
        with self.assertLogs(LOGGER, "ERROR"):
            self.assertIsNone(p.model_for("helper", "normal"))
        self.policy()
        self.assertEqual(p.model_for("helper", "normal").model, "model-a")
        self.policy({})
        with self.assertLogs(LOGGER, "ERROR"):
            self.assertIsNone(p.model_for("helper", "normal"))

    def test_a_broken_or_missing_file_keeps_the_last_good_copy(self):
        p = self.policy()
        p.load()
        self.write("models.json", '{"helper": ')
        with self.assertLogs(LOGGER, "ERROR") as cm:
            self.assertEqual(p.model_for("helper", "normal").model, "model-a")
            self.assertEqual(p.model_for("helper", "normal").model, "model-a")
        self.assertEqual(len(cm.output), 1)
        os.unlink(p.path)
        with self.assertLogs(LOGGER, "ERROR"):
            self.assertTrue(p.stands_down("archivist", "saving"))

    def test_no_good_read_yet_is_none(self):
        p = M.FileModelPolicy(os.path.join(self.dir, "missing.json"))
        with self.assertLogs(LOGGER, "ERROR"):
            self.assertIsNone(p.model_for("helper", "normal"))

    def test_bad_entries_fail_the_whole_read(self):
        entries = ["model-a", {}, {"model": ""}, {"model": "two words"}, {"model": "--flag"}, {"model": "a\nb"},
                   {"model": "stand-down"}, {"model": 5}, {"model": "m", "effort": ""}, {"model": "m", "effort": None},
                   {"model": "m", "efort": "high"}, None, []]
        for entry in entries:
            with self.subTest(entry=entry):
                path = self.write("bad.json", json.dumps({"ok": {"normal": {"model": "m"}}, "helper": {"x": entry}}))
                with self.assertRaisesRegex(ValueError, "agent 'helper', mode 'x'"):
                    M.load_models(path)
        twice = '{"helper": {"normal": "stand-down", "normal": {"model": "m"}}}'
        for text in ("[]", '{"helper": "stand-down"}', twice, "[" * 200000):
            with self.subTest(text=text[:40]), self.assertRaises(ValueError):
                M.load_models(self.write("bad.json", text))

    def test_the_example_file_reads(self):
        table = M.load_models(str(ROOT / "config" / "fleet-models.example.json"))
        self.assertEqual(table["archivist"]["saving"], M.STAND_DOWN)


class CommandPolicy(TempCase):
    def policy(self, body, timeout_s=20):
        return M.CommandModelPolicy([sys.executable, self.write("cmd.py", "import sys\n" + body)], timeout_s)

    def refused(self, body, why, **kw):
        p = self.policy(body, **kw)
        with self.assertLogs(LOGGER, "ERROR") as cm:
            self.assertIsNone(p.model_for("helper", "normal"))
        self.assertIn(why, cm.output[0])

    def test_name_and_mode_are_added_and_one_line_is_read(self):
        p = self.policy("print('-'.join(sys.argv[1:]), 'high')")
        self.assertEqual(p.model_for("helper", "normal"), ("helper-normal", "high"))
        self.assertEqual(self.policy("sys.stdout.write('model-a')").model_for("helper", "x"), ("model-a", ""))

    def test_stand_down(self):
        p = self.policy("print('stand-down')")
        self.assertIsNone(p.model_for("helper", "saving"))
        self.assertTrue(p.stands_down("helper", "saving"))

    def test_bad_answers_are_none_and_logged(self):
        self.refused("print('model-a'); print('model-b')", "more than one line")
        self.refused("print('model-a\\n')", "more than one line")
        self.refused("pass", "printed nothing")
        self.refused("print('model-a high extra')", "3 words")
        self.refused("print('stand-down now')", "model must be")
        self.refused("print('--flag')", "model must be")
        self.refused("print('x' * 5000)", "more than 4096 bytes")
        self.refused("sys.stdout.buffer.write(b'\\xff')", "not UTF-8")
        self.refused("print('model-a'); sys.exit(3)", "exit status 3")

    def test_a_hanging_command_is_cut_off_with_its_children(self):
        # The child inherits stdout: waiting for a pipe to close would take as long as the child lives.
        body = ("import subprocess, time\nprint('model-a', flush=True)\n"
                "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\ntime.sleep(60)")
        started = time.monotonic()
        self.refused(body, "timed out", timeout_s=0.5)
        self.assertLess(time.monotonic() - started, 30)

    def test_a_missing_command_or_an_option_like_name_is_none(self):
        p = M.CommandModelPolicy([os.path.join(self.dir, "missing")])
        with self.assertLogs(LOGGER, "ERROR"):
            self.assertIsNone(p.model_for("helper", "normal"))
        p = self.policy("print('model-a')")
        for name, mode in (("--help", "normal"), ("helper", ""), ("helper", None)):
            with self.assertLogs(LOGGER, "ERROR"):
                self.assertIsNone(p.model_for(name, mode))


class Config(TempCase):
    def from_env(self, **env):
        clean = {k: v for k, v in os.environ.items() if not k.startswith("FLEETCTL_MODELS_")}
        with patch.dict(os.environ, dict(clean, **env), clear=True):
            return M.from_env()

    def test_off_by_default(self):
        self.assertIsNone(self.from_env())

    def test_file_or_command(self):
        path = self.write("models.json", json.dumps(TABLE))
        self.assertEqual(self.from_env(FLEETCTL_MODELS_PATH=path).model_for("helper", "normal").model, "model-a")
        script = self.write("a cmd.py", "print('model-c')")
        p = self.from_env(FLEETCTL_MODELS_CMD="%s %s" % (shlex.quote(sys.executable), shlex.quote(script)),
                          FLEETCTL_MODELS_CMD_TIMEOUT_S="20")
        self.assertEqual((p.model_for("helper", "normal").model, p.timeout_s), ("model-c", 20.0))

    def test_both_set_uses_neither(self):
        with self.assertLogs(LOGGER, "ERROR") as cm:
            self.assertIsNone(self.from_env(FLEETCTL_MODELS_PATH="/x.json", FLEETCTL_MODELS_CMD="pick-model"))
        self.assertIn("both set", cm.output[0])

    def test_bad_command_line_and_bad_time_limit(self):
        with self.assertLogs(LOGGER, "ERROR"):
            self.assertIsNone(self.from_env(FLEETCTL_MODELS_CMD="pick 'open"))
        for raw in ("0", "-1", "nan", "inf", "soon"):
            with self.assertLogs(LOGGER, "ERROR"):
                p = self.from_env(FLEETCTL_MODELS_CMD="pick-model", FLEETCTL_MODELS_CMD_TIMEOUT_S=raw)
            self.assertEqual(p.timeout_s, M.DEFAULT_CMD_TIMEOUT_S)


if __name__ == "__main__":
    unittest.main()

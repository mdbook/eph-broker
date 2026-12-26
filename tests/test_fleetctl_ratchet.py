#!/usr/bin/env python3
"""The mode that follows plan usage (fleetctl/ratchet.py). The mode file, the usage files and the memory are real, in a temp
folder. sweep() is called directly with a clock of its own, and the pager is a fake."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import test_fleetctl_supervise as TS    # noqa: F401  sets the fixture env before site_env is imported
from test_fleetctl_clear import Pager
from fleetctl import mode as M
from fleetctl import ratchet as R
from fleetctl import service as V
from fleetctl import usage as U

T0 = 1_800_000_000
MIN, HOUR, DAY = 60, 3600, 86400
FLEET, OTHER = "FLEET_MODE", "CHATGPT_MODE"
FILE = "".join("%s: normal\n%s_SINCE: 2030-01-01\n%s_BY: alice\n" % (k, k, k) for k in (FLEET, OTHER))


class Ratchets(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir, self.now, self.pager = Path(tmp.name), T0, Pager()
        self.mode_file, self.state = self.dir / "mode.md", self.dir / "state"
        self.mode_file.write_text(FILE)
        clean = {k: v for k, v in os.environ.items() if not k.startswith("FLEETCTL_")}
        env = patch.dict(os.environ, dict(
            clean, FLEETCTL_RATCHET="on", FLEETCTL_MODE_PATH=str(self.mode_file), FLEETCTL_MODE_KEYS="codex=" + OTHER,
            FLEETCTL_USAGE_FILES="%s:main=%s, %s:second=%s" % (FLEET, self.dir / "main", OTHER, self.dir / "second")),
            clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.use(10), self.use(10, "second")
        self.start()

    def start(self, **settings):
        """A new process: only the files are left of the old one."""
        os.environ.update(settings)
        self.ratchet = R.from_env()
        self.ratchet.clock, self.ratchet.page_sink = lambda: self.now, self.pager
        R.connect(self.ratchet, str(self.state))

    def use(self, percent, account="main", left=3 * DAY, five_left=HOUR):
        (self.dir / account).write_text(json.dumps(dict(
            five_hour_pct=1, five_hour_resets_at=self.now + five_left, seven_day_pct=percent,
            seven_day_resets_at=self.now + left, wrote_at=self.now)))

    def sweep(self, percent=None, after=0):
        """Sweep `after` seconds later, with new usage. Returns (mode, who set it)."""
        self.now += after
        if percent is not None:
            self.use(percent), self.use(10, "second")
        self.ratchet.sweep()
        return self.mode()

    def mode(self, axis=FLEET):
        source = M.FileModeSource(str(self.mode_file))
        return source.read(axis)[0], source.set_by(axis)

    def person(self, mode, axis=FLEET, by="bob"):
        source = M.FileModeSource(str(self.mode_file))
        M.FileModeSink(source.path).write(axis, mode, by, source.read(axis)[0])

    def memory(self):
        path = self.state / ("ratchet-%s.json" % FLEET)
        return json.loads(path.read_text()) if path.exists() else None

    def test_log_mode_changes_nothing(self):
        self.start(FLEETCTL_RATCHET="log")
        with self.assertLogs(R.log, "INFO") as logs:
            self.sweep(95), self.sweep(95, 5 * MIN)
        said = [line for line in logs.output if "would change FLEET_MODE from normal to lean" in line]
        self.assertEqual(len(said), 1, logs.output)
        self.sweep(after=3 * HOUR), self.sweep(after=2 * HOUR)          # would page about old readings
        self.assertEqual((self.mode_file.read_text(), self.state.exists(), self.pager.pages), (FILE, False, []))
        self.mode_file.write_text(FILE.replace("FLEET_MODE_SINCE", "X"))
        with self.assertLogs(R.log, "ERROR") as logs:
            self.sweep(95)
        self.assertIn("want exactly one FLEET_MODE_SINCE line", logs.output[0], "log mode shows what `on` would refuse")

    def test_tighten_and_loosen_after_the_reset(self):
        self.assertEqual(self.sweep(10), ("normal", "alice"))
        self.assertEqual(self.sweep(91), ("lean", U.SET_BY))
        self.assertEqual(self.pager.pages, [("ratchet:FLEET_MODE", "MODE: changed FLEET_MODE from normal to lean: seven_day "
                                             "of main is at 91%, resets at 2027-01-18 08:00 UTC")])
        self.assertEqual(self.sweep(2, 29 * MIN)[0], "lean", "too soon")
        self.assertEqual(self.sweep(86, 2 * MIN)[0], "lean", "not far enough below the limit")
        self.assertEqual(self.sweep(2, 5 * MIN), ("normal", U.SET_BY))
        self.assertIn("from lean to normal: seven_day of main is at 2%", self.pager.pages[1][1])
        self.assertEqual((len(self.pager.pages), self.memory()), (2, None))
        self.assertEqual(self.sweep(2, HOUR)[0], "normal")

    def test_tighten_twice_goes_back_to_the_first_mode(self):
        self.assertEqual([self.sweep(p, 5 * MIN)[0] for p in (91, 98, 99)], ["lean", "min", "min"])
        self.assertEqual(self.memory(), {"mode": "normal", "set": "min", "set_at": T0 + 10 * MIN})
        self.assertEqual(self.sweep(2, HOUR)[0], "normal")
        self.assertEqual(len(self.pager.pages), 3)

    def test_never_high_or_zero(self):
        self.person("high")
        self.sweep(91)
        self.assertEqual(self.sweep(2, HOUR), ("normal", U.SET_BY))
        self.person("zero")
        self.assertEqual(self.sweep(99), ("zero", "bob"))

    def test_a_persons_change_in_between(self):
        self.sweep(91)
        self.person("min")
        self.assertEqual(self.sweep(2, HOUR), ("min", "bob"))
        self.assertIsNone(self.memory())
        self.person("lean")                                             # the mode of the old memory, but not its doing
        self.assertEqual(self.sweep(98), ("min", U.SET_BY))
        self.assertEqual(self.sweep(2, HOUR), ("lean", U.SET_BY), "back to the person's mode, not to an older one")
        self.sweep(98)
        self.mode_file.write_text(self.mode_file.read_text().replace("FLEET_MODE: min", "FLEET_MODE: lean"))
        self.assertEqual(self.sweep(2, HOUR)[0], "lean", "edited by hand, with the old name left in place")

    def test_a_change_at_the_same_moment(self):
        write = self.ratchet.sink.write

        def late(*args, **kw):
            self.person("high")
            return write(*args, **kw)

        with patch.object(self.ratchet.sink, "write", late), self.assertLogs(R.log, "ERROR"):
            self.assertEqual(self.sweep(91), ("high", "bob"))
        self.assertEqual((self.pager.pages, self.memory()), ([], None))
        self.assertEqual(self.sweep(91), ("lean", U.SET_BY))

    def test_restart(self):
        self.sweep(91)
        self.start()
        self.assertEqual(self.sweep(2, 10 * MIN)[0], "lean")
        self.start()
        self.assertEqual(self.sweep(2, 21 * MIN)[0], "normal")

    def test_lost_or_broken_memory(self):
        path = self.state / ("ratchet-%s.json" % FLEET)
        for text in (None, "", "[]", "{}", '{"mode": "best", "set": "lean", "set_at": 1}', '{"mode": [], "set": "lean", "set_at": 1}',
                     '{"mode": "normal", "set": "lean", "set_at": NaN}', '{"mode": "normal", "set": "lean", "set_at": "1"}'):
            with self.subTest(text):
                self.mode_file.write_text(FILE)
                self.sweep(91)
                path.unlink() if text is None else path.write_text(text)
                self.start()
                self.assertEqual(self.sweep(2, HOUR), ("lean", U.SET_BY))
        self.assertEqual(self.sweep(98)[0], "min", "it still tightens")

    def test_a_broken_memory_is_logged_once_until_it_changes(self):
        path = self.state / ("ratchet-%s.json" % FLEET)
        self.sweep(91)
        good = path.read_text()
        with self.assertLogs(R.log, "INFO") as logs:
            for text in ("[]", "{", good, "{"):
                path.write_text(text)
                for _ in range(3):
                    self.sweep(91, MIN)
        said = [line for line in logs.output if line.startswith("ERROR") and "cannot use" in line]
        self.assertEqual(len(said), 3, logs.output)
        self.assertIn("not a record of a mode", said[0])

    def test_memory_that_cannot_be_saved(self):
        self.sweep(91)
        with patch.object(R, "write_json", side_effect=OSError("disk full")), self.assertLogs(R.log, "ERROR"):
            self.assertEqual(self.sweep(98)[0], "min")
        self.assertEqual(self.sweep(2, HOUR)[0], "min")

    def test_old_readings_page_once(self):
        self.sweep(91)
        self.pager.pages.clear()
        self.ratchet.sweep()
        self.assertEqual(self.sweep(after=61 * MIN)[0], "lean")
        self.assertEqual(self.sweep(after=59 * MIN)[0], "lean")
        self.assertEqual(self.pager.pages, [])
        self.pager.deliver = False
        self.sweep(after=MIN)
        self.pager.pages.clear()
        self.pager.deliver = True
        for _ in range(3):
            self.assertEqual(self.sweep(after=HOUR)[0], "lean")
        self.assertEqual([subject for subject, _ in self.pager.pages], ["ratchet-usage:" + FLEET, "ratchet-usage:" + OTHER])
        self.assertIn("no usable reading for FLEET_MODE for 60 min (five_hour of main, seven_day of main)", self.pager.pages[0][1])
        self.assertEqual(self.sweep(2)[0], "normal")
        self.sweep(after=2 * HOUR), self.sweep(after=HOUR)
        self.assertEqual(len(self.pager.pages), 5, "a change, and a new page per axis after it was readable again")

    def test_one_missing_window_pages_once(self):
        for _ in range(15):
            self.use(None), self.use(10, "second")                      # only main's weekly window is missing
            self.sweep(after=10 * MIN)
        self.assertEqual([subject for subject, _ in self.pager.pages], ["ratchet-usage:" + FLEET])
        self.assertIn("for 60 min (seven_day of main)", self.pager.pages[0][1])

    def test_a_window_just_past_its_reset_is_no_fault(self):
        for account in ("main", "second"):
            self.use(10, account, left=5 * MIN)
        self.sweep(after=6 * MIN), self.sweep(after=50 * MIN)           # no write since the reset
        self.sweep(10, 5 * MIN)
        self.sweep(10, HOUR)
        self.assertEqual(self.pager.pages, [])

    def test_a_window_past_its_reset_is_paged_when_no_write_comes(self):
        self.use(10, left=5 * MIN)                                      # main's weekly window
        for after in (6 * MIN, 59 * MIN):
            self.use(10, "second")
            self.sweep(after=after)
        self.assertEqual(self.pager.pages, [], "the hour is not over")
        for _ in range(3):
            self.use(10, "second")
            self.sweep(after=MIN)
        self.assertEqual([subject for subject, _ in self.pager.pages], ["ratchet-usage:" + FLEET])
        self.assertIn("seven_day of main", self.pager.pages[0][1])

    def quiet(self, minutes):
        """That many minutes in which only the second account's file is written. Returns the new pages."""
        self.pager.pages.clear()
        for _ in range(0, minutes, 5):
            self.use(10, "second")
            self.sweep(after=5 * MIN)
        return [text.split("(")[1].split(")")[0] for _, text in self.pager.pages]

    def test_one_page_per_account_and_outage(self):
        for age, named in ((HOUR, "five_hour of main for 0 min, seven_day of main"), (3 * HOUR, "seven_day of main")):
            with self.subTest(age):
                self.start(FLEETCTL_USAGE_MAX_AGE_S=str(age))
                self.use(10, left=2 * MIN, five_left=4 * HOUR)          # the week resets, then the rest gets too old
                self.assertEqual(self.quiet(8 * 60), [named])
                self.use(10)
                self.assertEqual(self.quiet(5), [])
                self.assertEqual(len(self.quiet(8 * 60)), 1, "the next outage")

    def test_a_window_alone_is_paged_after_an_outage_of_another(self):
        self.start(FLEETCTL_USAGE_MAX_AGE_S=str(3 * HOUR))
        self.use(10, left=2 * MIN, five_left=4 * HOUR)
        self.assertEqual(self.quiet(65), ["seven_day of main"])
        doc = json.loads((self.dir / "main").read_text())
        pages = []
        for _ in range(8):                                              # the writer is back, without the five hours
            doc.update(five_hour_pct=None, seven_day_resets_at=self.now + DAY, wrote_at=self.now)
            (self.dir / "main").write_text(json.dumps(doc))
            pages += self.quiet(10)
        self.assertEqual(pages, ["five_hour of main"])

    def test_a_reload_keeps_what_was_paged(self):
        self.use(10, left=2 * MIN)
        self.assertEqual(len(self.quiet(65)), 1)
        old = self.ratchet
        self.start()
        R.connect(self.ratchet, str(self.state), old)
        self.assertEqual(self.quiet(3 * 60), [])

    def test_two_axes(self):
        self.use(99, "second")
        with patch.object(self.ratchet.sources[FLEET], "read", side_effect=RuntimeError("no")), self.assertLogs(R.log, "ERROR"):
            self.ratchet.sweep()
        self.assertEqual((self.mode(), self.mode(OTHER)), (("normal", "alice"), ("min", U.SET_BY)))
        self.mode_file.write_text(self.mode_file.read_text().replace("FLEET_MODE: normal", "FLEET_MODE: who knows"))
        self.now += HOUR
        with self.assertLogs(R.log, "ERROR"):
            self.sweep(99)
        self.assertEqual(self.mode(OTHER), ("normal", U.SET_BY))
        self.assertIn("FLEET_MODE: who knows", self.mode_file.read_text())

    def test_two_accounts_the_highest_counts(self):
        self.start(FLEETCTL_USAGE_FILES="%s:main=%s,%s:second=%s" % (FLEET, self.dir / "main", FLEET, self.dir / "second"))
        self.use(98, "second")
        self.ratchet.sweep()
        self.assertEqual(self.mode()[0], "min")
        self.assertIn("seven_day of second is at 98%", self.pager.pages[0][1])

    def test_an_undelivered_message_is_sent_later(self):
        self.pager.deliver = "raise"
        self.sweep(91)
        old, self.pager.deliver = self.ratchet, True
        new = R.from_env()
        new.clock, new.page_sink = old.clock, self.pager
        R.connect(new, str(self.state), old)                            # a reload keeps it
        new.sweep(), new.sweep()
        self.assertEqual(len(self.pager.pages), 2)

    def test_settings(self):
        with self.assertLogs(R.log, "ERROR") as logs:
            for key, value in (("FLEETCTL_RATCHET", "maybe"), ("FLEETCTL_MODE_PATH", ""), ("FLEETCTL_USAGE_FILES", ""),
                               ("FLEETCTL_USAGE_FILES", "NO_MODE:a=/a"), ("FLEETCTL_USAGE_FILES", "FLEET_MODE:a=b"),
                               ("FLEETCTL_USAGE_FILES", "FLEET_MODE=/a"), ("FLEETCTL_USAGE_FILES", "FLEET_MODE:a=/a,FLEET_MODE:a=/b")):
                with patch.dict(os.environ, {key: value}):
                    self.assertTrue(R.enabled())
                    self.assertIsNone(R.from_env(), (key, value))
        self.assertEqual(len(logs.output), 7)
        self.assertEqual((self.ratchet.live, self.ratchet.period), (True, 300))
        for value in ("", "off", " OFF "):
            with patch.dict(os.environ, FLEETCTL_RATCHET=value):
                self.assertFalse(R.enabled())
                self.assertIsNone(R.start_from_env(str(self.state)))

    def test_the_service_starts_reloads_and_stops_it(self):
        os.environ.update(FLEETCTL_ROLE="separate", FLEETCTL_STATE_DIR=str(self.state))
        service = V.Service(os.environ)
        with patch.object(R.Ratchet, "sweep", lambda self: None):
            service.start()
            old = service.parts.ratchet
            with patch.object(V.site_env, "load_settings", lambda *args: None), patch.object(V.site_env, "load", lambda *args: None):
                service.reload()
            new = service.parts.ratchet
            self.assertEqual((service.last_reload_ok, service.states["ratchet"], new.folder), (True, "on", str(self.state)))
            self.assertTrue(new is not old and new._thread.is_alive() and not old._thread.is_alive())
            V.stop_all(service.parts)
            self.assertFalse(new._thread.is_alive())


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""fleetctl service (fleetctl/service.py): both roles, the lock, reloads, `python3 -m fleetctl serve` and its unit.

The serve cases run the real command with an environment of their own: a throwaway home, config directory and tmux
socket path, and no ticket setting at all. Their registry has no session for this host, so nothing is ever started."""
import contextlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_fleetctl_supervise as TS    # sets the fixture env before site_env is imported
import test_fleetctl_clear as TC
from fleetctl import service as V

LOG = "eph-broker.fleetctl.service"


def wait_for(check, what, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        value = check()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError("timed out waiting for " + what)


class Tmp(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    @contextlib.contextmanager
    def env(self, **settings):
        clean = {k: v for k, v in os.environ.items() if not k.startswith("FLEETCTL_") and k != "TMUX"}
        with patch.dict(os.environ, dict(clean, HOME=str(self.dir), **settings), clear=True):
            yield


class Embedded(Tmp):
    """The broker's side: what app.main() calls."""

    def start(self, **settings):
        """(result, the parts that were started, in order), with the lock's descriptor closed at the end."""
        started, fds, take = [], [], V.take_lock

        def lock():
            fds.append(take())
            self.addCleanup(os.close, fds[-1])

        with self.env(**settings), patch.object(V, "take_lock", lock), \
                patch.object(V.supervise, "start_from_env", lambda: started.append("supervise") or "S"), \
                patch.object(V.clear, "start_from_env", lambda: started.append("clear") or "C"), \
                patch.object(V.restarts, "connect", lambda *parts: self.assertEqual(parts, ("S", "C", V.state_dir()))), \
                patch.object(V.context, "start_from_env", lambda drv: started.append("context:" + drv) or "X"):
            return V.start_embedded(), started

    def lock_file(self):
        return self.dir / ".local/state/fleetctl" / V.LOCK_NAME

    def test_default_role_starts_the_parts_in_order(self):
        self.assertEqual(self.start(), (("S", "C", "X", None, None, None), ["supervise", "clear", "context:C"]))
        self.assertFalse(self.lock_file().exists(), "nothing turned on: no lock and no folder")

    def test_a_part_that_is_on_takes_the_lock(self):
        self.assertEqual(self.start(FLEETCTL_SUPERVISE="1")[0], ("S", "C", "X", None, None, None))
        self.assertEqual(self.lock_file().read_text().strip(), str(os.getpid()))
        with self.assertLogs(LOG, "ERROR") as logs:
            self.assertEqual(self.start(FLEETCTL_CLEAR="1"), (V.OFF, []))
        self.assertIn("another fleetctl control plane is running on this box (pid %d" % os.getpid(), logs.output[0])

    def test_separate_and_unknown_role_start_nothing(self):
        with self.assertLogs(LOG, "INFO"):
            self.assertEqual(self.start(FLEETCTL_ROLE="separate", FLEETCTL_SUPERVISE="1"), (V.OFF, []))
        with self.assertLogs(LOG, "ERROR") as logs:
            self.assertEqual(self.start(FLEETCTL_ROLE="seperate", FLEETCTL_SUPERVISE="1"), (V.OFF, []))
        self.assertIn("seperate", logs.output[0])
        self.assertFalse(self.lock_file().exists())

    def test_state_folder_that_cannot_be_used(self):
        (self.dir / "file").write_text("")
        blocked = str(self.dir / "file/state")
        with self.assertLogs(LOG, "ERROR"):
            self.assertEqual(self.start(FLEETCTL_SUPERVISE="1", FLEETCTL_STATE_DIR=blocked), (V.OFF, []))
        with self.assertLogs(LOG, "ERROR"):
            self.assertEqual(self.start(FLEETCTL_SUPERVISE="1", FLEETCTL_STATE_DIR="state"), (V.OFF, []))
        with patch.object(V, "DEFAULT_STATE_DIR", blocked), self.assertLogs(LOG, "WARNING"):
            self.assertEqual(self.start(FLEETCTL_SUPERVISE="1")[0], ("S", "C", "X", None, None, None))    # as before the lock existed

    def test_stop_all_stops_every_part(self):
        stopped = []

        class Part:
            def __init__(self, name):
                self.name = name

            def stop(self):
                stopped.append(self.name)
                if self.name == "clear":
                    raise RuntimeError("no")

        with self.assertLogs(LOG, "ERROR"):
            V.stop_all(V.Parts(Part("supervise"), Part("clear"), Part("context")))
        V.stop_all(V.OFF)
        self.assertEqual(stopped, ["context", "clear", "supervise"])


class Swap(Tmp):
    """What a reload does between the old parts and the new ones."""

    def test_new_parts_start_only_after_the_last_old_sweep(self):
        in_sweep, finish, events = threading.Event(), threading.Event(), []

        class SlowRuntime(TS.FakeRuntime):
            def server_running(self):
                in_sweep.set()
                finish.wait(30)
                events.append("old sweep over")
                return True

        class NewPart:
            def take_over(self, part):
                events.append("took over" if part is old else "?")

            def start(self):
                events.append("new started" if self.restarts else "no limits for its restarts")

        old = TS._sup([TS._row("agent-a")], SlowRuntime(alive=["agent-a"]))
        old.loader.pin = lambda: None       # the fake loader has no settings to pin
        stop = old.stop

        def stop_soon():
            threading.Timer(0.2, finish.set).start()
            stop()

        old.stop = stop_soon
        with self.env(FLEETCTL_ROLE="separate"):
            service = V.Service(os.environ)
            service._show(V.Parts(old, None, None))
            old.start()
            self.assertTrue(in_sweep.wait(30))
            with patch.object(V, "_build", lambda: V.Parts(NewPart(), None, None)):
                service.reload()
        self.assertEqual(events, ["old sweep over", "took over", "new started"])
        self.assertIs(service.last_reload_ok, True)

    def test_a_reload_keeps_the_state_folder_of_the_lock(self):
        folders = []
        with self.env(FLEETCTL_ROLE="separate", FLEETCTL_STATE_DIR=str(self.dir / "old")):
            service = V.Service(os.environ)
            service.environ["FLEETCTL_STATE_DIR"] = str(self.dir / "new")
            with patch.object(V, "_build", lambda: V.OFF), \
                    patch.object(V.restarts, "connect", lambda *parts: folders.append((parts[2], V.state_dir()))):
                service.reload()
        self.assertEqual(folders, [(str(self.dir / "old"), str(self.dir / "new"))])

    def test_a_clear_under_way_keeps_its_agent_locked(self):
        old, new = TC.driver(TC.FakePane())[0], TC.driver(TC.FakePane())[0]
        name = new.loader.load()[0]["name"]
        old._running.add(name)
        new.take_over(old)
        result = new.handle(name)
        self.assertFalse(result.ok)
        self.assertIn("already running", result.reason)


class Serve(Tmp):
    def setUp(self):
        super().setUp()
        self.config = self.dir / "config"
        self.config.mkdir()
        self.registry = self.dir / "sessions.json"
        self.registry.write_text("[]")
        (self.config / "context-floors.conf").write_text("* 100k 150k\n")
        self.log = self.dir / "log"

    def configure(self, **settings):
        (self.config / "site.conf").write_text("".join("%s=%s\n" % item for item in settings.items()))

    def spawn(self, **environ):
        env = dict(PATH=os.environ["PATH"], HOME=str(self.dir), BROKER_CONFIG_DIR=str(self.config),
                   PYTHONDONTWRITEBYTECODE="1", FLEETCTL_PORT="0", FLEETCTL_ROLE="separate")
        env.update(environ)
        with open(self.log, "w") as out:
            p = subprocess.Popen([sys.executable, "-m", "fleetctl", "serve"], cwd=str(ROOT), env=env, stdout=out,
                                 stderr=subprocess.STDOUT)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        return p

    def up(self, **environ):
        p = self.spawn(**environ)

        def port():
            self.assertIsNone(p.poll(), self.log.read_text())
            lines = [x for x in self.log.read_text().splitlines() if "fleetctl serve: up on 127.0.0.1:" in x]
            return lines and int(lines[0].rsplit(":", 1)[1])
        self.port = wait_for(port, "the server")
        return p

    def refused(self, **environ):
        self.assertEqual(self.spawn(**environ).wait(30), 2, self.log.read_text())
        return self.log.read_text()

    def get(self, path):
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d%s" % (self.port, path), timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read())

    def health(self):
        code, body = self.get("/health")
        self.assertEqual((code, body["ok"], body["role"]), (200, True, "separate"))
        return body

    def reload(self, p, ok):
        count = self.log.read_text().count("fleetctl reload: ")
        p.send_signal(signal.SIGHUP)
        wait_for(lambda: self.log.read_text().count("fleetctl reload: ") > count, "the reload")
        wait_for(lambda: self.health()["last_reload_ok"] is ok, "last_reload_ok=%s" % ok)
        return self.log.read_text()

    def all_on(self, **more):
        return dict(BROKER_HOST="box-a", FLEETCTL_REGISTRY_PATH=self.registry, FLEETCTL_SUPERVISE=1,
                    FLEETCTL_CONTEXT=1, FLEETCTL_TMUX_SOCKET=self.dir / "tmux.sock",
                    FLEETCTL_BUS="zulip", FLEETCTL_BUS_DOMAIN="chat.example.com",
                    FLEETCTL_BUS_BOT_ENV=self.dir / "control-bot", **more)

    def test_idle_with_nothing_on_and_no_settings_then_sigterm(self):
        p = self.up()
        self.assertEqual(self.health(), {"ok": True, "role": "separate", "idle": True, "last_reload_ok": None,
                                         "parts": {"supervise": "off", "clear": "off", "context": "off", "heartbeat": "off",
                                                   "ratchet": "off", "metrics": "off"}})
        self.assertEqual(self.get("/fleetctl/status"), (404, {"ok": False, "error": "fleetctl is off"}))
        self.assertEqual(self.get("/dash")[0], 404)
        self.assertIn("no part is turned on", self.log.read_text())
        self.assertIn("pid %d holds" % p.pid, self.refused_while_running())
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(30), 0)
        q = self.up()                                       # the lock is free again
        q.send_signal(signal.SIGTERM)
        self.assertEqual(q.wait(30), 0, self.log.read_text())
        self.assertIn("fleetctl serve: stopped", self.log.read_text())

    def refused_while_running(self):
        log, self.log = self.log, self.dir / "second-log"
        try:
            return self.refused()
        finally:
            self.log = log

    def test_refusals(self):
        for environ, reason in ((dict(FLEETCTL_ROLE=""), "FLEETCTL_ROLE is embedded"),
                                (dict(FLEETCTL_ROLE="both"), "FLEETCTL_ROLE='both'"),
                                (dict(FLEETCTL_PORT="70000"), "FLEETCTL_PORT"),
                                (dict(FLEETCTL_STATE_DIR="state"), "FLEETCTL_STATE_DIR"),
                                (dict(BROKER_CONFIG=str(self.dir / "none.json")), "does not exist")):
            with self.subTest(reason):
                self.assertIn(reason, self.refused(**environ))

    def test_good_and_bad_reloads(self):
        self.configure(**self.all_on())
        p = self.up()
        on = {"supervise": "on", "clear": "off", "context": "on", "heartbeat": "off", "ratchet": "off", "metrics": "off"}
        self.assertEqual((self.health()["parts"], self.health()["idle"]), (on, False))
        wait_for(lambda: self.health()["fleetctl"]["supervise"]["last_sweep_age_s"] is not None, "the first sweep")
        code, body = self.get("/fleetctl/status")
        self.assertEqual((code, body["ok"], body["agents"]), (200, True, {}))

        bad = (("FLEETCTL_SESSION_RUNTIME", "nope", "supervise is turned on but its settings are not valid"),
               ("FLEETCTL_CONTEXT_PANE_REGEX", "(", "context is turned on but its settings are not valid"),
               ("FLEETCTL_REGISTRY_PATH", self.dir / "none.json", "supervise can't read the registry"),
               ("FLEETCTL_CONTEXT_FLOORS_PATH", self.dir / "none.conf", "context can't read the floors file"),
               ("FLEETCTL_BUS", "carrier-pigeon", "the FLEETCTL_BUS settings are not valid"),
               ("FLEETCTL_PANE_CLASSIFIER", "nope", "FLEETCTL_PANE_CLASSIFIER"))
        for key, value, reason in bad:
            with self.subTest(key):
                self.configure(**dict(self.all_on(), **{key: value}))
                self.assertIn(reason, self.reload(p, ok=False).splitlines()[-1])
                self.assertEqual(self.health()["parts"], on)
        (self.config / "site.conf").unlink()
        self.assertIn("site.conf is gone", self.reload(p, ok=False))
        self.assertEqual(self.health()["parts"], on)
        self.assertIsNotNone(self.health()["fleetctl"]["supervise"]["last_sweep_age_s"], "the old supervisor runs on")

        settings = self.all_on(FLEETCTL_SUPERVISE_PERIOD_S=7)
        del settings["FLEETCTL_CONTEXT"]                    # a line removed from the file counts as unset
        self.configure(**settings)
        self.assertIn("fleetctl reload: done", self.reload(p, ok=True))
        self.assertEqual(self.health()["parts"], dict(on, context="off"))
        wait_for(lambda: self.health()["fleetctl"]["supervise"]["last_sweep_age_s"] is not None, "a sweep")
        self.configure()
        self.reload(p, ok=True)
        wait_for(lambda: self.health()["idle"], "idle")
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(30), 0)

    def test_reload_with_the_clear_driver_and_the_heartbeat_on(self):
        self.configure(**self.all_on(FLEETCTL_CLEAR=1, FLEETCTL_HEARTBEAT=1))
        p = self.up()
        on = dict(dict.fromkeys(("supervise", "clear", "context", "heartbeat"), "on"), ratchet="off", metrics="off")
        self.assertEqual(self.health()["parts"], on, self.log.read_text())
        for _ in range(2):
            self.assertIn("fleetctl reload: done", self.reload(p, ok=True))
            self.assertEqual(self.health()["parts"], on)
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(30), 0, self.log.read_text())

    def test_reports_to_systemd_without_a_supervisor(self):
        path = str(self.dir / "notify")
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as notify:
            notify.bind(path)
            notify.settimeout(30)
            p = self.up(FLEETCTL_WATCHDOG="1", NOTIFY_SOCKET=path, WATCHDOG_USEC="600000")
            self.assertEqual([notify.recv(64) for _ in range(4)], [b"READY=1"] + [b"WATCHDOG=1"] * 3)
            self.assertEqual(self.health()["parts"]["supervise"], "off")
            p.send_signal(signal.SIGTERM)
            self.assertEqual(p.wait(30), 0)

    def test_next_to_a_supervisor_only_its_sweeps_report(self):
        with self.env(FLEETCTL_ROLE="separate", FLEETCTL_WATCHDOG="1", NOTIFY_SOCKET=str(self.dir / "notify"),
                      WATCHDOG_USEC="180000000"):
            service = V.Service(os.environ)
            service._show(V.Parts(object(), None, None))
            self.assertIsNone(service._report(), "a hung sweep must stop the pings")
            service._show(V.OFF)
            sent = []
            service.notifier.notify = lambda state: sent.append(state) or True
            self.assertEqual((service._report(), service._report()), (30, 30))
            self.assertEqual(sent, ["READY=1", "WATCHDOG=1", "WATCHDOG=1"])

    def test_what_gets_imported(self):
        code = ("import sys, fleetctl.__main__\nassert 'site_env' not in sys.modules, 'attach loads broker config'\n"
                "import site_env, fleetctl.service\nassert not {'app', 'coalescer', 'routing'} & set(sys.modules)\n")
        p = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), capture_output=True, text=True,
                           env=dict(PATH=os.environ["PATH"], HOME=str(self.dir), BROKER_CONFIG_DIR=str(self.config)))
        self.assertEqual(p.returncode, 0, p.stderr)


class Packaging(unittest.TestCase):
    """The RPM's unit for `serve`: shipped, left disabled, and never restarted by an upgrade."""
    UNIT = ROOT / "packaging/eph-fleetctl.service"

    def spec_section(self, name):
        lines = (ROOT / "packaging/eph-broker.spec").read_text().splitlines()
        start = lines.index("%" + name) + 1
        end = next((i for i in range(start, len(lines))
                    if re.match(r"%(package|description|prep|build|install|files|pre|post|preun|postun|changelog)\b",
                                lines[i])), len(lines))
        return [line for line in lines[start:end] if line and not line.startswith("#")]

    def test_spec_installs_the_unit_and_never_restarts_it(self):
        self.assertIn("install -m 0644 packaging/eph-fleetctl.service %{buildroot}%{_unitdir}/eph-fleetctl.service",
                      self.spec_section("install"))
        self.assertIn("%{_unitdir}/eph-fleetctl.service", self.spec_section("files"))
        self.assertEqual(self.spec_section("preun"), ["%systemd_preun eph-broker.service",
                                                      "%systemd_preun eph-fleetctl.service"])
        self.assertEqual(self.spec_section("postun"), ["%systemd_postun_with_restart eph-broker.service",
                                                       "%systemd_postun eph-fleetctl.service"])
        self.assertIn("%systemd_post eph-broker.service", self.spec_section("post"))
        for scriptlet in ("pre", "post"):               # nothing enables, starts or restarts it there either
            self.assertNotIn("fleetctl", "\n".join(self.spec_section(scriptlet)))

    def test_unit_settings(self):
        lines = self.UNIT.read_text().splitlines()
        broker = (ROOT / "packaging/eph-broker.service").read_text().splitlines()
        for line in ("Type=notify", "NotifyAccess=main", "WatchdogSec=180", "Environment=FLEETCTL_WATCHDOG=1",
                     "ExecStart=/usr/bin/python3 -m fleetctl serve", "StateDirectory=eph-fleetctl",
                     "Environment=FLEETCTL_STATE_DIR=/var/lib/eph-fleetctl"):
            self.assertIn(line, lines)
        for key in ("User=", "Group=", "WorkingDirectory=", "Environment=BROKER_CONFIG_DIR="):
            self.assertEqual([x for x in lines if x.startswith(key)], [x for x in broker if x.startswith(key)])
        self.assertNotIn("FLEETCTL_ROLE=", "\n".join(x for x in lines if not x.startswith("#")),
                         "it would override the site config's role, which keeps two control planes apart")

    def test_systemd_accepts_the_unit(self):
        if not shutil.which("systemd-analyze"):
            print("  SKIP  systemd-analyze verify: systemd-analyze unavailable")
            return
        p = subprocess.run(["systemd-analyze", "verify", str(self.UNIT)], capture_output=True, text=True, timeout=60)
        # other units of this host may have warnings of their own
        ours = [line for line in (p.stdout + p.stderr).splitlines() if "eph-fleetctl" in line]
        self.assertEqual((p.returncode, ours), (0, []), p.stderr)


if __name__ == "__main__":
    unittest.main()

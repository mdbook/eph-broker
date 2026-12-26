#!/usr/bin/env python3
"""The numbers sent to a metrics server (fleetctl/metrics.py). The server is a real socket on loopback, the mode and usage
files are real in a temp folder, and the supervisor and context watcher are the real ones on the fakes of their suites."""
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import test_fleetctl_supervise as TS    # sets the fixture env before site_env is imported
import test_fleetctl_context as TX
from fleetctl import metrics as X
from fleetctl import service as V

T0 = 1_800_000_000
DAY = 86400


class Server:
    """Accepts connections and keeps what each one sent."""

    def __init__(self, test):
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.sock.settimeout(30)
        self.port = self.sock.getsockname()[1]
        test.addCleanup(self.sock.close)

    def lines(self):
        """The lines of the next connection."""
        conn, _ = self.sock.accept()
        with conn, conn.makefile("r", encoding="ascii", newline="\n") as f:
            conn.settimeout(30)
            return f.read().splitlines()


class MetricsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.server = Server(self)
        clean = {k: v for k, v in os.environ.items() if not k.startswith("FLEETCTL_")}
        env = patch.dict(os.environ, dict(clean, FLEETCTL_METRICS="carbon", FLEETCTL_METRICS_HOST="127.0.0.1",
                                          FLEETCTL_METRICS_PORT=str(self.server.port)), clear=True)
        env.start()
        self.addCleanup(env.stop)

    def usage(self, name, percent, resets_at=T0 + DAY):
        path = self.dir / name
        path.write_text(json.dumps(dict(five_hour_pct=12.5, five_hour_resets_at=T0 + 3600, seven_day_pct=percent,
                                        seven_day_resets_at=resets_at, wrote_at=T0)))
        return path

    def metrics(self, supervisor=None, watcher=None, **settings):
        os.environ.update(settings)
        metrics = X.from_env()
        metrics.clock = lambda: T0
        X.connect(metrics, supervisor, watcher)
        return metrics

    def test_the_lines_of_every_number(self):
        (self.dir / "mode").write_text("FLEET_MODE: lean\nCHATGPT_MODE: normal\n")
        sup = TS._sup([TS._row("agent-a"), TS._row("agent-b")], TS.FakeRuntime(alive={"agent-a"}))
        sup.sweep(now=T0 - 20)
        watcher, _, _ = TX.watcher({"agent-a": 1234567})
        watcher.sweep(now=T0 - 7.5)
        metrics = self.metrics(
            sup, watcher, FLEETCTL_MODE_PATH=str(self.dir / "mode"), FLEETCTL_MODE_KEYS="codex=CHATGPT_MODE",
            FLEETCTL_USAGE_FILES="FLEET_MODE:main=%s,CHATGPT_MODE:second=%s" % (self.usage("a", 90), self.usage("b", 3)))
        metrics.report()
        context_state = watcher.status()["agents"]["agent-a"]["state"]
        self.assertEqual(self.server.lines(), ["fleetctl.%s %d" % (line, T0) for line in (
            "usage.FLEET_MODE.main.five_hour 12.5", "usage.FLEET_MODE.main.seven_day 90",
            "usage.CHATGPT_MODE.second.five_hour 12.5", "usage.CHATGPT_MODE.second.seven_day 3",
            "mode.FLEET_MODE 2", "mode.CHATGPT_MODE 1",
            "sweep_age_s.supervise 20", "sweep_age_s.context 7.5",
            "agents.context.%s 1" % context_state, "agents.supervise.alive 1", "agents.supervise.spawned 1",
            "tokens.agent-a 1234567")])
        sup.sweep(now=T0)                               # both alive: the state nobody is in is sent as 0
        points = dict(metrics.collect(T0))
        self.assertEqual((points["agents", "supervise", "alive"], points["agents", "supervise", "spawned"]), (2, 0))

    def test_a_state_that_empties_across_a_reload_is_sent_as_0(self):
        rows, runtime = [TS._row("agent-a"), TS._row("agent-b")], TS.FakeRuntime(alive={"agent-a"})
        sup = TS._sup(rows, runtime)
        sup.sweep(now=T0)
        old = self.metrics(sup)
        self.assertEqual(dict(old.collect(T0))["agents", "supervise", "spawned"], 1)
        sup, new = TS._sup(rows, runtime), X.from_env()
        X.connect(new, sup, None, old)
        self.assertEqual(new.collect(T0), [], "not known before the first sweep, so not 0")
        sup.sweep(now=T0)
        points = dict(new.collect(T0))
        self.assertEqual((points["agents", "supervise", "alive"], points["agents", "supervise", "spawned"]), (2, 0))

    def test_what_is_not_known_is_left_out(self):
        sup = TS._sup([TS._row("agent-a")], TS.FakeRuntime())                       # no sweep yet
        (self.dir / "bad").write_text("no json")
        with self.assertLogs("eph-broker.fleetctl", "WARNING"):
            metrics = self.metrics(sup, FLEETCTL_MODE_PATH=str(self.dir / "none"), FLEETCTL_USAGE_FILES=(
                "FLEET_MODE:old=%s,FLEET_MODE:bad=%s" % (self.usage("a", 90, resets_at=T0 - 1), self.dir / "bad")))
            self.assertEqual(metrics.collect(T0), [(("usage", "FLEET_MODE", "old", "five_hour"), 12.5)])

    def test_usage_without_a_mode_file(self):
        metrics = self.metrics(FLEETCTL_MODE_KEYS="codex=CHATGPT_MODE",
                               FLEETCTL_USAGE_FILES="CHATGPT_MODE:main=%s" % self.usage("a", 3))
        self.assertEqual([names[0] for names, _ in metrics.collect(T0)], ["usage", "usage"])

    def test_odd_characters_in_names(self):
        sink = X.CarbonSink("127.0.0.1", self.server.port, "my fleet.box-1.")
        sink.send([(("tokens", "a.b c/d\n\u00e9_-9"), 1), (("tokens", "x 1 2\nevil"), 2)], T0)
        self.assertEqual(self.server.lines(), ["my_fleet.box-1.tokens.a_b_c_d___-9 1 %d" % T0,
                                               "my_fleet.box-1.tokens.x_1_2_evil 2 %d" % T0])

    def test_a_server_that_is_down_is_logged_once(self):
        metrics = self.metrics()
        metrics.collect = lambda now: [(("n",), now)]
        self.server.sock.close()
        with self.assertLogs(X.log, "INFO") as logs:
            metrics.report(), metrics.report()
            self.assertEqual(len(logs.output), 1, logs.output)
            self.server = Server(self)
            metrics.sink.port = self.server.port
            metrics.clock = lambda: T0 + 60
            metrics.report()
            metrics.sink.host = "a" * 70 + ".example.com"       # too long to be looked up: a UnicodeError
            metrics.report()
        self.assertEqual(self.server.lines(), ["fleetctl.n %d %d" % (T0 + 60, T0 + 60)], "old values are dropped")
        self.assertEqual([line.split(":")[0] for line in logs.output], ["WARNING", "INFO", "WARNING"])

    def test_a_server_that_hangs_is_given_up(self):
        self.assertEqual(self.metrics().sink.limit, 5)
        sink = X.CarbonSink("127.0.0.1", self.server.port, limit=0.5)       # connects, but nobody ever reads
        began = time.monotonic()
        with self.assertRaises(socket.timeout):
            sink.send([(("n" * 1000,), 1)] * 30000, T0)
        self.assertLess(time.monotonic() - began, 5)

    def test_the_limit_is_for_all_addresses_together(self):
        def slow(address):
            time.sleep(0.2)
            raise ConnectionRefusedError()

        addresses = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", self.server.port))] * 3
        with patch.object(X.socket, "getaddrinfo", return_value=addresses), \
                patch.object(X.socket.socket, "connect", side_effect=slow) as tried, self.assertRaises(OSError):
            X.CarbonSink("metrics.example.com", limit=0.1).send([(("n",), 1)], T0)
        self.assertEqual(tried.call_count, 1)

    def test_a_hanging_delivery_delays_no_sweep_reload_or_stop(self):
        os.environ.update(FLEETCTL_ROLE="separate", FLEETCTL_STATE_DIR=str(self.dir / "state"),
                          FLEETCTL_MODE_PATH=str(self.dir / "mode"))
        (self.dir / "mode").write_text("FLEET_MODE: normal\n")
        sending, finish = threading.Semaphore(0), threading.Event()
        self.addCleanup(finish.set)

        def hang(sink, points, now):
            sending.release()
            finish.wait(60)

        service = V.Service(os.environ)
        with patch.object(X.CarbonSink, "send", hang):
            service.start()
            old = service.parts.metrics
            self.assertTrue(sending.acquire(timeout=30))
            old.supervisor = TS._sup([TS._row("agent-a")], TS.FakeRuntime())
            old.supervisor.sweep()
            old._states.add(("supervise", "spawned"))
            with patch.object(V.site_env, "load_settings", lambda *args: None), patch.object(V.site_env, "load", lambda *args: None):
                service.reload()
            new = service.parts.metrics
            self.assertEqual((service.last_reload_ok, service.states["metrics"]), (True, "on"))
            self.assertTrue(new is not old and old._stop.is_set() and old._sender.is_alive(), "it did not wait")
            self.assertIn(("supervise", "spawned"), new._states, "the reload hands them over")
            self.assertTrue(sending.acquire(timeout=30), "the new one sends")
            V.stop_all(service.parts)
            finish.set()
            for metrics in (old, new):
                metrics._sender.join(30)
                self.assertFalse(metrics._sender.is_alive())

    def test_an_error_does_not_end_the_thread(self):
        metrics, calls, twice = self.metrics(), [], threading.Event()
        metrics.period = 0.01

        def collect(now):
            calls.append(now)
            if len(calls) == 2:
                twice.set()
            raise RuntimeError("a bug")

        metrics.collect = collect
        with self.assertLogs(X.log, "ERROR"):
            metrics.start()
            self.assertTrue(twice.wait(30))
            metrics.stop()
            metrics._sender.join(30)

    def test_settings(self):
        metrics = self.metrics(FLEETCTL_METRICS_PORT="")
        self.assertEqual((metrics.sink.port, metrics.sink.prefix, metrics.period), (2003, ["fleetctl"], 60))
        with self.assertLogs(X.log, "ERROR") as logs:
            for key, value in (("FLEETCTL_METRICS", "maybe"), ("FLEETCTL_METRICS_HOST", ""), ("FLEETCTL_METRICS_PORT", "0"),
                               ("FLEETCTL_METRICS_PORT", "70000"), ("FLEETCTL_METRICS_PORT", "x"),
                               ("FLEETCTL_USAGE_FILES", "NO_MODE:a=/a")):
                with patch.dict(os.environ, {key: value}):
                    self.assertTrue(X.enabled())
                    self.assertIsNone(X.from_env(), (key, value))
        self.assertEqual(len(logs.output), 6)

    def test_off_by_default(self):
        for value in (None, "", "off", " OFF "):
            os.environ.pop("FLEETCTL_METRICS", None)
            if value is not None:
                os.environ["FLEETCTL_METRICS"] = value
            self.assertFalse(X.enabled())
            self.assertIsNone(X.start_from_env(None, None))


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""fleetctl status (fleetctl/status.py) through the broker's own HTTP handler: `GET /health` and
`GET /fleetctl/status` with fleetctl off, supervise only, clear only, all parts on, and before the first sweep, and
that no error text ever gets out.

The parts are the real Supervisor, ContextWatcher and ClearDriver on the fakes of their own suites. Sweeps are called
directly, so there is no sweep thread or tmux."""
import http.client
from http.server import ThreadingHTTPServer
import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_fleetctl_supervise as TS    # sets the fixture env before app is imported
import test_fleetctl_clear as TC
import test_fleetctl_context as TX
import app
from fleetctl import status
from fleetctl.panes import ClaudeCodeClassifier
from fleetctl.runtime import SessionError

SECRET = "launcher-output-9001"         # stands for what an error text may hold
AGENT_KEYS = {"state", "pane_state", "attempts", "context_state", "tokens", "floor", "ceiling", "last_clear_ok"}
UNKNOWN_AGENT = dict.fromkeys(AGENT_KEYS)


class FakeBroker:
    """What the /health branch reads. With no fleet_* attribute it is a broker whose main() never set them."""

    def __init__(self, **parts):
        self.coalescer = SimpleNamespace(pending={}, live={}, deduped=0)
        self.echo_guard = SimpleNamespace(dropped=0)
        self.rejected = 0
        self.dispatching = 0
        self.__dict__.update(parts)

    def drain_status(self):
        return {"error": None, "recovery_required": 0, "dispatching": self.dispatching, "live_workers": 0}


def supervisor(names=("agent-a",), alive=("agent-a",), pane="idle"):
    rt = TS.ScreenRuntime({n: pane for n in names})
    rt.alive = set(alive)
    return TS._sup([TS._row(n) for n in names], rt, classifier=ClaudeCodeClassifier()), rt


class StatusTests(unittest.TestCase):
    def setUp(self):
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        self.addCleanup(self.srv.server_close)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.shutdown)

    def get(self, broker, path):
        with patch.object(app, "BROKER", broker, create=True):
            c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=5)
            try:
                c.request("GET", path)
                r = c.getresponse()
                return r.status, r.read().decode()
            finally:
                c.close()

    def both(self, **parts):
        """The `fleetctl` block of /health and the /fleetctl/status body, with both answering 200."""
        broker = FakeBroker(**parts)
        code, health = self.get(broker, "/health")
        self.assertEqual(code, 200, health)
        self.assertIs(json.loads(health)["ok"], True)
        code, detail = self.get(broker, "/fleetctl/status")
        self.assertEqual(code, 200, detail)
        detail = json.loads(detail)
        self.assertIs(detail["ok"], True)
        for name, entry in detail["agents"].items():
            self.assertEqual(set(entry), AGENT_KEYS, name)
        return json.loads(health)["fleetctl"], detail

    def test_off(self):
        never_set = self.get(FakeBroker(), "/health")
        off = FakeBroker(fleet_supervisor=None, fleet_clear=None, fleet_context=None)
        self.assertEqual(self.get(off, "/health"), never_set)
        self.assertEqual(never_set[0], 200)
        self.assertEqual(list(json.loads(never_set[1])),
                         ["ok", "drain", "pending", "live_workers", "echo_dropped", "allowlist_rejected", "deduped",
                          "hmac", "events", "worker_sandbox", "issue_author_allowlist"])
        code, body = self.get(off, "/fleetctl/status")
        self.assertEqual((code, json.loads(body)), (404, {"ok": False, "error": "fleetctl is off"}))

    def test_supervise_only(self):
        sup, _ = supervisor(names=("agent-a", "agent-b"))
        sup.sweep(now=time.time() - 100)
        health, detail = self.both(fleet_supervisor=sup)
        self.assertEqual(health["supervise"]["states"], {"alive": 1, "spawned": 1})
        self.assertIs(health["supervise"]["registry_error"], False)
        self.assertTrue(100 <= health["supervise"]["last_sweep_age_s"] < 160, health)
        self.assertEqual((health["context"], health["clear"]), (None, False))
        self.assertEqual(detail["agents"], {
            "agent-a": dict(UNKNOWN_AGENT, state="alive", pane_state="idle", attempts=0),
            "agent-b": dict(UNKNOWN_AGENT, state="spawned", attempts=1)})
        self.assertEqual(self.get(FakeBroker(fleet_supervisor=sup), "/fleetctl/status?x=1")[0], 200)

    def test_all_parts_on(self):
        sup, _ = supervisor()
        sup.sweep()
        drv, bus, _, _ = TC.driver(TC.FakePane())
        watcher, _, _ = TX.watcher({"agent-a": 90000})
        watcher.sweep()
        parts = dict(fleet_supervisor=sup, fleet_clear=drv, fleet_context=watcher)
        entry = {"state": "alive", "pane_state": "idle", "attempts": 0, "context_state": "below_floor",
                 "tokens": 90000, "floor": 100000, "ceiling": 160000, "last_clear_ok": None}
        self.assertEqual(self.both(**parts)[1]["agents"], {"agent-a": entry})
        bus.dm_from("agent-a")
        bus.dm_from("elsewhere")                    # refused, and in no sweep of this host
        health, detail = self.both(**parts)
        self.assertEqual(detail["agents"], {"agent-a": dict(entry, last_clear_ok=True)})
        self.assertEqual(health["context"]["states"], {"below_floor": 1})
        self.assertIs(health["clear"], True)
        bus.dm_from("agent-a")                      # refused: cooling down
        self.assertIs(self.both(**parts)[1]["agents"]["agent-a"]["last_clear_ok"], False)

    def test_clear_only_lists_the_agents_that_asked(self):
        drv, bus, _, _ = TC.driver(TC.FakePane())
        health, detail = self.both(fleet_clear=drv)
        self.assertEqual(health, {"supervise": None, "context": None, "clear": True})
        self.assertEqual(detail["agents"], {})
        bus.dm_from("agent-a")
        self.assertEqual(self.both(fleet_clear=drv)[1]["agents"],
                         {"agent-a": dict(UNKNOWN_AGENT, last_clear_ok=True)})

    def test_before_the_first_sweep(self):
        sup, _ = supervisor()
        watcher, _, _ = TX.watcher({"agent-a": 90000})
        health, detail = self.both(fleet_supervisor=sup, fleet_context=watcher)
        none_yet = {"last_sweep_age_s": None, "registry_error": False, "states": {}}
        self.assertEqual(health, {"supervise": none_yet, "context": none_yet, "clear": False})
        self.assertEqual(detail["agents"], {})

    def test_the_status_code_stays_with_the_drain(self):
        sup, _ = supervisor()
        sup.sweep(now=1)                            # a sweep that has been stuck for years
        broker = FakeBroker(fleet_supervisor=sup)
        self.assertEqual(self.get(broker, "/health")[0], 200)
        broker.dispatching = 1
        code, body = self.get(broker, "/health")
        self.assertEqual(code, 503)
        self.assertIn("fleetctl", json.loads(body))

    def test_a_clock_set_back_gives_no_negative_age(self):
        sup, _ = supervisor()
        sup.sweep(now=1000)
        self.assertEqual(status.summary(sup, now=900)["supervise"]["last_sweep_age_s"], 0)

    def test_no_error_text_gets_out(self):
        sup, rt = supervisor(names=("agent-a", "agent-b"), alive=())
        sup.loader.error = "ValueError: " + SECRET

        def spawn(name, *args, **kw):
            raise (SessionError if name == "agent-a" else RuntimeError)("exit 1: " + SECRET)

        rt.spawn = spawn
        with self.assertLogs("eph-broker.fleetctl.supervise", "WARNING"):
            sup.sweep()
        watcher, _, _ = TX.watcher({}, floors={"*": TX.X.Floors(1, 2)})
        watcher.loader.error = SECRET

        def read(name):
            raise RuntimeError(SECRET)

        watcher.source.read = read
        with self.assertLogs("eph-broker.fleetctl.context", "ERROR"):
            watcher.sweep()
        drv, _, _, _ = TC.driver(TC.FakePane())
        drv._refuse("agent-a", "refused: " + SECRET)
        for held in (sup.status()["sessions"]["agent-a"], sup.status()["sessions"]["agent-b"],
                     sup.status()["registry_error"], watcher.status(), drv.results):
            self.assertIn(SECRET, str(held), "the parts must hold the text for this test to mean anything")

        parts = dict(fleet_supervisor=sup, fleet_clear=drv, fleet_context=watcher)
        health, detail = self.both(**parts)
        self.assertEqual(health["supervise"]["states"], {"spawn_failed": 1, "error": 1})
        self.assertIs(health["supervise"]["registry_error"], True)
        self.assertIs(health["context"]["registry_error"], True)
        self.assertEqual(detail["agents"]["agent-a"], dict(UNKNOWN_AGENT, state="spawn_failed", attempts=1,
                                                           context_state="error", last_clear_ok=False))
        for path in ("/health", "/fleetctl/status"):
            self.assertNotIn(SECRET, self.get(FakeBroker(**parts), path)[1])


if __name__ == "__main__":
    unittest.main()

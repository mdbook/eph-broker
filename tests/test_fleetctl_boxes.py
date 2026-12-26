#!/usr/bin/env python3
"""Agents on other boxes in the Fleet view: the poller (fleetctl/boxes.py), the merge in dash.py and the page's own
renderers. The boxes are fakes, except for one real signed request over loopback. Keys are made up on every run."""
import http.server
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_fleetctl_service  # noqa: F401  sets the fixture env before site_env is imported
import dash
from fleetctl import boxes as B
from fleetctl import fleet_api

KEY = secrets.token_hex(32)
NOW = 1_800_000_000
LOG = "eph-broker.fleetctl.boxes"
HTML = "<img src=x onerror=alert(1)>"


def entry(state="alive", **fields):
    return dict({"state": state, "pane_state": None, "attempts": 0, "context_state": None, "tokens": None, "floor": None,
                 "ceiling": None, "last_clear_ok": None}, **fields)


def answer(agents, age=0, **fields):
    return dict({"ok": True, "supervise": {"last_sweep_age_s": age, "registry_error": False, "states": {}},
                 "context": {"last_sweep_age_s": age}, "clear": False, "agents": agents}, **fields)


class FakeClient:
    """Stands in for fleet_api.Client. `says` maps a host to its answer, or to an exception."""
    says, asked = {}, []

    @classmethod
    def from_env(cls, _url, host):
        client = cls()
        client.host = host
        return client

    def status(self):
        self.asked.append(self.host)
        said = self.says[self.host]
        if isinstance(said, Exception):
            raise said
        return said() if callable(said) else json.loads(json.dumps(said))


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.status = os.path.join(tmp.name, "status.json")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("FLEET", "SUPERVISOR_"))}
        env.update(FLEET_STATUS_PATH=self.status, BROKER_HOST="box-a", FLEETCTL_API_KEY_ENV="K", K=KEY)
        for p in (patch.dict(os.environ, env, clear=True), patch.dict(B._state, raw=None, boxes=[]),
                  patch.dict(dash._fleet_cache, key=None, at=0.0, val=None)):
            p.start()
            self.addCleanup(p.stop)
        FakeClient.says, FakeClient.asked[:] = {}, []
        self.local()

    def local(self, *agents):
        with open(self.status, "w") as f:
            json.dump({"agents": list(agents)}, f)
        os.utime(self.status, (NOW, NOW))
        dash._fleet_cache.update(key=None)

    def fakes(self, **says):
        """Configure the boxes box_b="answer", ... and let fakes answer."""
        p = patch.object(fleet_api, "Client", FakeClient)
        p.start()
        self.addCleanup(p.stop)
        self.say(**says)
        os.environ["FLEET_CONTROL_PLANES"] = json.dumps(
            [{"host": h, "url": "https://%s.example.com" % h} for h in FakeClient.says])

    def say(self, **says):
        FakeClient.says.update({h.replace("_", "-"): a for h, a in says.items()})

    def fleet(self, now=NOW):
        """The view once the requests this call started are over."""
        dash.fleet_snapshot(now)
        for box in B._state["boxes"]:
            box.thread.join(30)
        return dash.fleet_snapshot(now)

    def rows(self, now=NOW):
        return {a["name"]: a for a in self.fleet(now)["agents"]}


class Merge(Case):
    def test_unset_is_the_same_as_before(self):
        self.local({"name": "one", "running": True})
        with patch.object(threading, "Thread", side_effect=AssertionError("nothing to fetch")):
            got = dash.fleet_snapshot(NOW)
            self.assertIs(dash.fleet_snapshot(NOW + 1), got)
        self.assertEqual(got, dash._read_fleet(self.status, "", NOW))
        self.assertNotIn("boxes", got)
        self.assertNotIn("hosts", got["agents"][0])

    def test_live_elsewhere_beats_a_stood_down_row(self):
        self.local({"name": "one", "stood_down": True, "running": False, "role": "reviews", "model": "claude-opus-5-5",
                    "runtime_model": "old", "context_tokens": 5, "context_window": 10},
                   {"name": "here", "running": True}, {"name": "off", "stood_down": True})
        self.fakes(box_b=answer({"one": entry(pane_state="busy", tokens=120000, floor=100000, ceiling=200000),
                                 "new": entry("backoff", attempts=2), "off": entry("stood_down"),
                                 "here": entry("stood_down")}))
        rows = self.rows()
        one = rows["one"]
        self.assertEqual((one["alive"], one["stood_down"], one["busy"], one["hosts"], one["host_age"], one["flags"]),
                         (True, False, True, ["box-b"], None, []))
        self.assertEqual((one["ctx_tokens"], one["context_floor"], one["context_ceiling"], one["context_state"]),
                         (120000, 100000, 200000, "ok"))
        self.assertEqual((one["role"], one["runtime_model"], one["model_state"]), ("reviews", None, "configured"))
        self.assertEqual((rows["new"]["alive"], rows["new"]["flags"]),
                         (False, [{"t": "resurrecting, attempt 2", "sev": "warn"}]))
        for name in ("here", "off"):        # stood down over there says nothing about the local row
            self.assertNotIn("hosts", rows[name])
        self.assertEqual(set(rows["new"]) - set(rows["here"]), {"hosts", "host_age"})
        self.assertTrue(dash._fleet_cache["val"]["agents"][0]["stood_down"], "the cached local view is not changed")

    def test_a_local_live_row_wins_over_a_dead_one_elsewhere(self):
        self.local({"name": "one", "running": True})
        self.fakes(box_b=answer({"one": entry("backoff", attempts=1)}))
        self.assertNotIn("hosts", self.rows()["one"])

    def test_conflicts(self):
        self.local({"name": "one", "running": True}, {"name": "three", "running": True})
        self.fakes(box_b=answer({"one": entry(), "two": entry()}), box_c=answer({"two": entry("alive", pane_state="idle")}),
                   box_a=answer({"three": entry()}))
        rows = self.rows()
        flag = {"t": "Running on 2 boxes", "sev": "warn", "conflict": True}
        self.assertEqual((rows["one"]["hosts"], rows["one"]["flags"]), (["box-a", "box-b"], [flag]))
        self.assertEqual((rows["two"]["hosts"], rows["two"]["flags"]), (["box-b", "box-c"], [flag]))
        self.assertEqual(rows["three"]["flags"], [], "this box's own control plane is not a second box")

    def test_an_old_claim_is_no_conflict_and_loses_to_a_recent_one(self):
        self.fakes(box_b=answer({"one": entry()}), box_c=answer({}))
        self.rows()
        self.say(box_b=fleet_api.FleetApiError("no answer"), box_c=answer({"one": entry("starting")}))
        one = self.rows(NOW + 200)["one"]
        self.assertEqual((one["hosts"], one["host_age"], one["flags"]), (["box-c"], None, []))


class Unreachable(Case):
    def test_last_values_stay_and_flags_go(self):
        self.local({"name": "one", "stood_down": True})
        self.fakes(box_b=answer({"one": entry(pane_state="dialog", tokens=9), "two": entry("backoff", attempts=3)}))
        self.assertEqual(self.rows()["one"]["flags"][0]["pane"], "dialog")
        self.say(box_b=fleet_api.FleetApiError("no answer"))
        with self.assertLogs(LOG, "WARNING") as logs:
            rows = self.rows(NOW + 100)
            self.assertEqual((rows["one"]["host_age"], len(rows["one"]["flags"]), rows["one"]["alive"]), (100, 1, True))
            rows = self.rows(NOW + 181)
        self.assertEqual(len(logs.output), 1, "one line per outage")
        self.assertEqual((rows["one"]["host_age"], rows["one"]["flags"], rows["one"]["alive"]), (181, [], True))
        self.assertEqual((rows["one"]["ctx_tokens"], rows["one"]["context_state"]), (9, "stale"))
        self.assertIs(rows["one"]["stood_down"], False)
        self.assertEqual((rows["two"]["alive"], rows["two"]["flags"]), (None, []), "never shown as stopped")
        self.assertEqual(self.fleet(NOW + 181)["boxes"], [{"host": "box-b", "failed": True, "age": 181}])
        self.say(box_b=answer({"one": entry()}))
        rows = self.rows(NOW + 200)
        self.assertIsNone(rows["one"]["host_age"])
        self.assertNotIn("two", rows, "the box answered and does not know it any more")

    def test_a_hung_sweep_counts_as_old(self):
        self.fakes(box_b=answer({"one": entry("backoff", attempts=3)}, age=600))
        one = self.rows()["one"]
        self.assertEqual((one["alive"], one["host_age"], one["flags"]), (None, 600, []))

    def test_never_waits_and_asks_at_most_every_15_seconds(self):
        release = threading.Event()
        self.addCleanup(release.set)
        self.fakes(box_b=lambda: release.wait(30) and answer({"one": entry()}), box_c=answer({"two": entry()}))
        start = time.monotonic()
        dash.fleet_snapshot(NOW)
        dash.fleet_snapshot(NOW + 60)       # still running: no second request
        self.assertLess(time.monotonic() - start, 10)
        B._state["boxes"][1].thread.join(30)
        self.assertEqual([a["name"] for a in dash.fleet_snapshot(NOW + 61)["agents"]], ["two"])
        self.assertEqual(FakeClient.asked.count("box-b"), 1)
        release.set()
        B._state["boxes"][0].thread.join(30)
        self.assertEqual(set(self.rows(NOW + 61)), {"one", "two"})
        self.assertEqual(FakeClient.asked.count("box-b"), 2)
        for later, asked in ((62, 2), (75, 2), (76, 3)):
            self.rows(NOW + later)
            self.assertEqual(FakeClient.asked.count("box-b"), asked)

    def test_bad_answers_keep_the_last_values(self):
        self.fakes(box_b=answer({"one": entry()}))
        self.rows()
        at = NOW
        for bad in ({}, answer([]), answer({}, ok=False), answer({}, age=None), answer({}, age="1"), answer({}, age=-1),
                    answer({}, age=float("nan")), answer({}, supervise=None, context=None), answer({}, supervise=[]),
                    RuntimeError(HTML)):
            at += 15
            with self.subTest(str(bad)):
                self.say(box_b=bad)
                self.assertEqual(self.rows(at)["one"]["host_age"], at - NOW)
        self.say(box_b=RuntimeError(HTML))
        B._state["raw"] = None
        with self.assertLogs(LOG, "WARNING") as logs:
            self.rows(at + 15)
        self.assertNotIn(HTML, logs.output[0])

    def test_bad_fields_are_dropped(self):
        self.fakes(box_b=answer({
            "": entry(), "list": [], "n" * 500: entry(),
            "odd": entry([HTML], pane_state={}, attempts=HTML, tokens=10 ** 400, floor=-1, ceiling=True, alive=True,
                         automode_stop_since=1, extra=HTML)}))
        fleet = self.fleet()
        rows = {a["name"]: a for a in fleet["agents"]}
        self.assertEqual(set(rows), {"n" * 200, "odd"})
        odd = rows["odd"]
        self.assertEqual((odd["alive"], odd["busy"], odd["flags"], odd["ctx_tokens"], odd["context_ceiling"]),
                         (None, None, [], None, None))
        self.assertNotIn(HTML, json.dumps(fleet))
        self.say(box_b=answer({"a%03d" % n: entry() for n in range(500)}))
        self.assertEqual(len(self.rows(NOW + 15)), dash.FLEET_MAX_AGENTS)


class Setting(Case):
    def boxes(self, value):
        os.environ["FLEET_CONTROL_PLANES"] = value if isinstance(value, str) else json.dumps(value)
        with self.assertLogs(LOG, "ERROR") as logs, patch.object(threading.Thread, "start"):
            seen = [s.host for s in B.poll(NOW)]
            B.poll(NOW)
        return seen, len(logs.output)

    def test_bad_settings(self):
        good = {"host": "box-b", "url": "https://box-b.example.com"}
        for bad in ("{", "{}", '"x"'):
            self.assertEqual(self.boxes(bad), ([], 1))
        for bad in ("x", {}, {"host": "box-c"}, {"host": " ", "url": good["url"]}, good,
                    {"host": "box-c", "url": "http://192.0.2.1"}, {"host": "box-c", "url": "https://["}):
            with self.subTest(str(bad)):
                self.assertEqual(self.boxes([good, bad]), (["box-b"], 1))
        del os.environ["K"]
        self.assertEqual(self.boxes([dict(good, host="box-d")]), ([], 1))

    def test_sessions_of_one_box(self):
        os.environ["FLEET_CONTROL_PLANES"] = json.dumps([{"host": "box-b", "url": "https://box-b.example.com"}])
        with patch.object(B.fleet_api, "Client", FakeClient):
            box = B.client("box-b")
            with self.assertRaisesRegex(ValueError, "no usable entry for box-c"):
                B.client("box-c")
        FakeClient.says = {"box-b": answer({"one": entry(), "two": entry("ended"), "three": entry("unknown")})}
        self.assertEqual(B.sessions(box), ["one", "three"])
        no_registry = {"last_sweep_age_s": 0, "registry_error": True}
        for bad in (answer({}, age=B.MAX_SWEEP_AGE_S + 1), answer({}, supervise=None), answer({}, supervise=no_registry),
                    answer([]), answer({}, ok=False), {}):
            with self.subTest(str(bad)), self.assertRaises(ValueError):
                FakeClient.says = {"box-b": bad}
                B.sessions(box)

    def test_a_real_signed_request(self):
        checked, seen = [], fleet_api.SeenNonces()

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                fleet_api.verify(KEY.encode(), self.headers, "GET", self.path, "box-b", b"", seen)
                checked.append(self.path)
                body = json.dumps(answer({"one": entry()})).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        os.environ["FLEET_CONTROL_PLANES"] = json.dumps(
            [{"host": "box-b", "url": "http://127.0.0.1:%d" % server.server_port}])
        self.assertEqual(self.rows()["one"]["hosts"], ["box-b"])
        self.assertEqual(checked, [fleet_api.STATUS_PATH])


class Page(Case):
    def test_rows(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node unavailable")
        self.local({"name": "both", "running": True})
        self.fakes(box_b=answer({HTML: entry(pane_state="busy", tokens=120000, ceiling=200000), "both": entry()}))
        fresh = self.fleet()
        FakeClient.says = {"box-b": fleet_api.FleetApiError("no answer")}
        old = self.fleet(NOW + 600)
        fresh["boxes"].append({"host": HTML, "failed": True, "age": None})
        fresh["agents"].append(dict(fresh["agents"][1], name="x", hosts=[HTML]))
        page = dash.PAGE
        js = "".join(page[page.index(a):page.index(b, page.index(a))] for a, b in (
            ("function esc(", "function clip("), ("function fmtNum(", "function age("),
            ("function kTok(", "\n"), ("function ago(", "function clock("),
            ("// ---- Fleet: fleet-status.json", "// Tower: click a `fleetctl attach`")))
        js += r"""
const assert = require('node:assert/strict');
const PHONE = {matches: false}, HARNESS = {}, fleetOpen = new Set(), dom = {}, $ = id => dom[id] ||= {};
const stIcon = k => '<i class="' + k + '"></i>', cell = () => '', segHtml = () => '';
let fleetFilter = 'all', fleetBench = false, fleetIdle = false;
const [fresh, old, HTML] = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
paintFleet(fresh);
let rows = dom['f-rows'].innerHTML;
assert(!rows.includes('<img') && rows.includes('&lt;img') && !dom['f-gen'].innerHTML.includes('<img'), rows);
assert(rows.includes('<span class="tag">box-b</span>') && rows.includes('120k of 200k') && !rows.includes('null'), rows);
assert(rows.includes('Working') && !rows.includes(' old<'), rows);
assert(rows.includes('Running on 2 boxes') && rows.includes('<span class="tag">box-a</span>'), rows);
assert(dom['f-gen'].innerHTML.includes('no status from &lt;img'));
PHONE.matches = true;
paintFleet(fresh);
assert(dom['f-rows'].innerHTML.includes('Needs attention 1'), 'a conflict is not folded away with the idle agents');
PHONE.matches = false;
paintFleet(old);
rows = dom['f-rows'].innerHTML;
assert(rows.includes('<i class="off"></i>Working, 10m old') && !rows.includes('Down'), rows);
assert(dom['f-gen'].innerHTML.includes('no status from box-b, last 10m ago'));
"""
        r = subprocess.run([node, "-e", js], input=json.dumps([fresh, old, HTML]), capture_output=True, text=True,
                           timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()

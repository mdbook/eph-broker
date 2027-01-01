#!/usr/bin/env python3
"""X-Viewer-Access self-tests: the rules in the Agents module, and open streams that end with the right to them.

stdlib assert only, same runner shape as test_access.py, whose broker is in front here. Behind it is the real viewer on a
loopback port, with a few agents that beat once. The hidden agents have names that appear nowhere else.
"""
import http.client, json, os, re, sys, tempfile, threading, time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_access as base
from test_access import CALLERS, HERE, KEEPER, KEY, PASS, SID, ok, person, text
from viewer_support import KEY as ENROLL_KEY, enrolled, signed

import access
import access_file
import access_view
import identity
import modhost
import oidc
from fleetctl import boxes
from viewer import access as viewer_access
from viewer.adapters import hermes
from viewer.directory import Directory
from viewer.server import UIAuth, handler

SERVE = modhost.serve
TAIL, VIEW, HIDDEN_TAIL, HIDDEN_VIEW = "maple", "birch", "zephyrine", "quillonia"
QUESTION, NOTE = "Shall I water the quinces", "the note of its client"
ASK = "0123456789abcdef"
FILE = {**base.FILE, "roles": base.FILE["roles"] + [{"id": "writer", "may": ["agents.message"]}],
        "rules": [r for r in base.FILE["rules"] if r.get("group") != "elsewhere"] + [
            {"group": "elsewhere", "role": "operator", "where": {"agents": {"all": True, "except": [HIDDEN_TAIL, HIDDEN_VIEW]}}},
            {"group": "writers", "role": "writer", "where": {"agents": [TAIL, VIEW]}}]}
LIMITED, WRITER = CALLERS["hidden"], person("writers")


class Broker(base.Broker):
    """`full`: with the two hidden agents in the viewer."""

    def __init__(self, rules=FILE, full=True, **env):
        super().__init__(rules, **{"BROKER_STREAM_MAX_S": "30", **env})
        self.full = full

    def __enter__(self):
        super().__enter__()
        self.state = tempfile.TemporaryDirectory()
        self.directory = Directory(ENROLL_KEY, Path(self.state.name) / "agents")
        self.credentials = {}
        for name, kind in ((TAIL, "claude-code"), (VIEW, "hermes"), (HIDDEN_TAIL, "claude-code"), (HIDDEN_VIEW, "hermes")):
            if self.full or name not in (HIDDEN_TAIL, HIDDEN_VIEW):
                self.register(name, kind)
        self.sent = []
        reply = lambda entry, allow, request: self.sent.append(request) or hermes.Reply(200, body=b'{"rows": []}')
        self.module_web = self.listen(handler(self.directory, auth=UIAuth(header="X-Viewer-User")))
        more = [patch.object(modhost, "serve", SERVE), patch.object(hermes, "view", reply),
                patch.dict(os.environ, {"BROKER_MODULES": "agents", "BROKER_MODULE_AGENTS_CMD": "", "FLEETCTL_REGISTRY_PATH": "",
                                        "BROKER_MODULE_AGENTS_MAX_STREAMS": "50", "FLEET_STATUS_PATH": "", "BROKER_HOST": "attic",
                                        "BROKER_MODULE_AGENTS_UPSTREAM": "http://127.0.0.1:%d" % self.module_web.server_port})]
        for p in more:
            p.start()
        self.patches += more
        self.fake.module_host = modhost.Host()
        self.module = self.fake.module_host.modules["agents"]
        assert self.module._health()
        self.module._state("up")
        return self

    def __exit__(self, *a):
        self.module_web.shutdown()
        self.module_web.server_close()
        super().__exit__(*a)
        self.state.cleanup()

    def post(self, name, path, data):
        return self.directory.request(path, *signed(self.credentials[name], path, data, "%.6f" % time.time()))

    def register(self, name, kind):
        self.credentials[name] = enrolled(self.directory, name)
        view = kind == "hermes"
        with patch.object(self.directory.allowlist, "resolve", lambda url: None):
            self.post(name, "/v1/register", dict(name=name, kind=kind, ttl=3600, **(
                dict(caps=["view", "steer"], view_url="http://agent.test/") if view else
                dict(caps=["steer-pull", "interrupt", "tail"]))))
        if not view:
            self.post(name, "/v1/beat", {"status": "busy", "steer_stops": True, "steer_box": [
                "lists", "details", "pictures", "show", "compact", "clear"], "steer_ask": {
                    "id": ASK, "title": QUESTION, "options": [{"label": "Yes"}], "age": 1}})
            line = json.dumps({"type": "user", "message": {"role": "user", "content": "Hello from " + name}})
            epoch = self.post(name, "/v1/events", dict(lines=[], source="s", start=0))["epoch"]
            self.post(name, "/v1/events", dict(lines=[line], source="s", start=0, epoch=epoch))

    def agents(self, headers=LIMITED):
        code, body, _ = self.open("/viewer/agents/api/agents", headers)
        assert code == 200, (code, body)
        return {a["name"]: a for a in json.loads(body)["agents"]}

    def stream(self, path, headers):
        return Stream(self.web.server_port, path, headers)


class Stream:
    """An open stream: its status and first bytes, then whether and when it ends."""

    def __init__(self, port, path, headers):
        self.conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
        self.conn.request("GET", path, headers=headers)
        self.answer = self.conn.getresponse()
        self.status, self.first = self.answer.status, self.answer.read1(65536)
        while path.endswith("/transcript") and self.status == 200 and b"event: cursor" not in self.first:
            self.first += self.answer.read1(65536)      # the agent's entry, its lines and then the cursor
        self.ended = threading.Event()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        try:
            while self.answer.read1(65536):
                pass
        except (OSError, http.client.HTTPException):
            pass
        self.ended.set()

    def close(self):
        if self.conn.sock:
            self.conn.sock.close()
        self.conn.close()


# ---------------------------------------------------------------- the header

def test_both_sides_give_the_same_answers():
    with open(os.path.join(HERE, "access-vectors.json"), encoding="utf-8") as f:
        sets = json.load(f)["sets"]
    asked = 0
    for one in sets:
        rules = access.parse(json.dumps(one["file"]))
        for case in one["cases"]:
            who, on = case["who"], case.get("on") or {}
            if "agent" not in on:
                continue                        # a module is asked about one agent, and never about work
            caller = identity.Viewer(who["kind"], who.get("name", ""), tuple(who.get("groups", ())), None)
            now = access._Reader({}).until(case["at"], ()) if "at" in case else 0
            said = access.for_module(caller, rules, lambda: {on["agent"]: {on.get("box")}}, now=now)
            found = viewer_access.Access(json.dumps(said)).can(case["may"][len("agents."):], on["agent"])
            assert found is case["yes"], (one["name"], case, said)
            asked += 1
    assert asked > 20, asked
    ok("the check: %d cases from access-vectors.json through the header and the viewer's own check" % asked)


def test_what_the_header_says():
    rules = access.parse(text({"version": 1, "roles": [{"id": "writer", "may": ["agents.message"]}]}, KEEPER,
                              {"group": "g", "role": "read-only", "where": {"agents": {"all": True, "except": ["willow"]}}},
                              {"group": "g", "role": "writer", "where": {"agents": ["box:attic", "elm"]}},
                              {"group": "g", "role": "read-only", "where": {"work": "all"}},
                              {"group": "g", "role": "operator", "until": "2020-01-31T23:59Z"}))
    me = identity.Viewer("person", "sam", ("g",), None)
    where = {"atlas": {"attic"}, "elm": {"cellar"}, "maple": {"attic", "cellar"}, "oak": {None}, "willow": {"attic"}}
    said = access.for_module(me, rules, lambda: where)
    assert said == {"v": 1, "rules": [
        {"may": ["read", "see"], "all": True, "except": ["willow"]},
        {"may": ["message", "read", "see"], "only": ["atlas", "elm"]},
        {"may": ["message", "see"], "only": ["willow"]},
        {"may": ["read", "see"], "only": ["maple", "oak"]}]}, said
    never = Mock(side_effect=AssertionError("asked for the boxes without need"))
    assert access.for_module(identity.Viewer("person", "kim", ("keepers",), None), rules, never)["rules"][0]["except"] == []
    looking = access.for_module(me, rules, lambda: where, {"agents.see", "agents.read"})
    assert "message" not in str(looking) and looking["rules"]
    ok("header: boxes are said by name, ended rules and those without agents are left out")


def test_a_header_that_makes_no_sense_gives_nothing():
    good = {"v": 1, "rules": [{"may": ["see"], "all": True, "except": []}]}
    assert viewer_access.Access(json.dumps(good)).can("see", "x")
    with patch.object(viewer_access.log, "error"):
        for bad in ("", "x", "[]", "null", "[" * 100000, json.dumps({**good, "v": 2}), json.dumps({**good, "v": True}),
                    json.dumps({**good, "more": 1}), json.dumps({"v": 1}), json.dumps({"v": 1, "rules": 3}),
                    *(json.dumps({"v": 1, "rules": good["rules"] + [rule]}) for rule in (
                        3, {}, {"may": ["see"]}, {"may": "see", "all": True, "except": []}, {"may": ["see"], "all": False, "except": []},
                        {"may": ["see"], "all": True}, {"may": ["see"], "only": "atlas"}, {"may": ["see"], "only": [3]},
                        {"may": ["see"], "only": [], "deny": []}))):
            assert not viewer_access.Access(bad).can("see", "x"), bad[:80]
        headers = http.client.HTTPMessage()
        assert viewer_access.of(headers) is None
        for _ in range(2):
            headers["X-Viewer-Access"] = json.dumps(good)
        assert not viewer_access.of(headers).can("see", "x"), "sent twice"
    assert UIAuth(socket_peer=False, basic=b"kim:x").access(headers) is None, "a viewer on its own has no rules"
    ok("header: anything the viewer does not understand gives no rights; a viewer on its own ignores it")


# ---------------------------------------------------------------- the routes

A, V = "/viewer/agents/api/agents/" + TAIL, "/viewer/agents/api/a/" + VIEW
OPEN = (401, 401, 404, 200, 200, 200, 200, 200)
READ, SEND = (401, 401, 404, 403, 200, 200, 200, 200), (401, 401, 404, 403, 403, 200, 200, 200)
ADMIN = (401, 401, 404, 403, 403, 403, 200, 403)
later = lambda codes, code: tuple(code if c == 200 else c for c in codes)
# (method, path, body, the code for each of CALLERS). Tokens can't open modules. `hidden` is an operator for these agents.
ROUTES = (
    *(("GET", "/viewer/agents" + path, None, OPEN) for path in (
        "/healthz", "/ui.js", "/pane.js", "/vendor/xterm-6.0.0.css", "/api/agents", "/fleet-index")),
    ("GET", "/viewer/agents/hermes-ui/view.js", None, later(OPEN, 404)),        # not installed here
    ("GET", A + "/events", None, OPEN),
    ("GET", A + "/transcript", None, READ),
    ("GET", A + "/details", None, READ),
    ("GET", A + "/picture?of=x.png", None, later(READ, 202)),
    ("GET", A + "/lists", None, SEND),
    ("POST", A + "/steer", {"text": "hi"}, SEND),
    ("POST", A + "/steer", {"text": "hi", "interrupt": True}, SEND),
    ("POST", A + "/picture", {"data": "eA=="}, later(SEND, 400)),
    ("POST", A + "/interrupt", {"id": "x"}, later(SEND, 409)),
    ("POST", A + "/stop", {}, SEND),
    ("POST", A + "/command", {"what": "compact"}, later(SEND, 409)),            # it is busy
    ("POST", A + "/answer", {"id": "x", "pick": 0}, later(ADMIN, 409)),
    *(("GET", V + "/" + route, None, READ) for route in sorted(hermes.READ)),
    ("POST", V + "/say", {"session": "s", "message": "hi"}, SEND),
    ("POST", V + "/steer", {"session": "s", "message": "hi"}, SEND),
    ("POST", V + "/stop", {"session": "s"}, SEND),
    ("POST", V + "/cmd", {"session": "s", "name": "compact"}, SEND),
    ("POST", V + "/cmd", {"session": "s", "name": "/Clear"}, SEND),
    ("POST", V + "/cmd", {"session": "s", "name": "approve"}, ADMIN),
    ("POST", V + "/cmd", {"session": "s", "name": "model"}, ADMIN),
    ("POST", V + "/cmd", {"session": "s"}, ADMIN),
    ("POST", V + "/say", {"session": "s", "message": "/compact"}, SEND),
    ("POST", V + "/say", {"session": "s", "message": " \n/approve all"}, ADMIN),
    ("POST", V + "/steer", {"session": "s", "message": "/model x"}, ADMIN),
    ("POST", V + "/say", {"session": "s", "text": "/model x"}, ADMIN),          # not the text that was looked at
    ("GET", "/viewer/agents/made-up", None, later(OPEN, 404)),
)


def ask(b, method, path, body, headers):
    """(status, body) of one request, of a stream only its first bytes."""
    if path.endswith(("/events", "/transcript")) and method == "GET" and "/api/agents/" in path:
        s = b.stream(path, headers)
        s.close()
        return s.status, s.first
    return b.open(path, headers, method=method, body=body)[:2]


def test_every_route_of_the_module():
    with Broker() as b:
        for method, path, body, want in ROUTES:
            codes = tuple(ask(b, method, path, body, headers)[0] for headers in CALLERS.values())
            assert codes == want, (method, path, body, codes)
        for path, body in ((A + "/stop", {}), (A + "/steer", {"text": "hi", "interrupt": True}), (A + "/command", {"what": "clear"}),
                           (V + "/stop", {}), (V + "/say", {"message": "/clear"}), (V + "/cmd", {"name": "status"})):
            assert b.code(path, WRITER, method="POST", body=body) == 403, "message alone is not enough: " + path
        for path, body in ((A + "/steer", {"text": "hi"}), (V + "/say", {"message": "a / in the middle"})):
            assert b.code(path, WRITER, method="POST", body=body) == 200
        with patch.dict(os.environ, {"BROKER_ACTIONS_ENABLED": ""}):
            assert b.code(A + "/stop", CALLERS["admin"], method="POST") == 404
            assert b.agents(CALLERS["admin"])[TAIL]["may"] == ["agents.pane", "agents.read", "agents.see"]
        # A key that is there twice: the sidecar gets what was checked.
        del b.sent[:]
        raw = b'{"message": "/model x", "message": "hi"}'
        conn = http.client.HTTPConnection("127.0.0.1", b.web.server_port, timeout=10)
        conn.request("POST", V + "/say", raw, {**base.ACT, **WRITER})
        assert conn.getresponse().status == 200 and json.loads(b.sent[-1]["body"]) == {"message": "hi"}
        conn.close()
        # Nobody looked at the query string of a POST, so it stays here. A GET needs its own.
        assert b.code(V + "/say?message=/model%20x", WRITER, method="POST", body={"message": "hi"}) == 200
        assert b.sent[-1]["query"] == "" and b.sent[-1]["method"] == "POST"
        assert b.code(V + "/rows?session=s", LIMITED) == 200 and b.sent[-1]["query"] == "session=s"
    ok("routes: %d requests to the module, each for every caller, and what message alone can't do" % len(ROUTES))


def test_a_hidden_agent_answers_like_a_made_up_one():
    swap = lambda path, tail, view: path.replace(A, A[:-len(TAIL)] + tail).replace(V, V[:-len(VIEW)] + view)
    with Broker() as b:
        for who in (LIMITED, WRITER, CALLERS["admin"]):
            for method, path, body, _ in ROUTES:
                if A not in path and V not in path:
                    continue
                made_up = ask(b, method, swap(path, "q" * len(HIDDEN_TAIL), "q" * len(HIDDEN_VIEW)), body, who)
                assert made_up[0] in (400, 404), (path, made_up)
                if who is not CALLERS["admin"]:
                    del b.sent[:]
                    assert ask(b, method, swap(path, HIDDEN_TAIL, HIDDEN_VIEW), body, who) == made_up, (method, path)
                    assert not b.sent, "nothing reached the agent"
        assert not b.directory.entries[HIDDEN_TAIL]["messages"] and "stop" not in b.directory.entries[HIDDEN_TAIL]
        assert ask(b, "GET", swap(A + "/transcript", HIDDEN_TAIL, ""), None, CALLERS["admin"])[0] == 200, "it is there"
    ok("routes: a hidden agent answers like one that does not exist, and nothing reaches it")


def test_no_trace_in_the_module():
    still = lambda body: re.sub(rb'"(age|last_beat|at)": [\d.e+-]+', b"", re.sub(rb"id: \S+", b"id", body))
    found = []
    for full in (True, False):
        with Broker(full=full) as b:
            found.append({path: still(ask(b, "GET", path, None, LIMITED)[1]) for method, path, _, _ in ROUTES if method == "GET"})
            if full:
                assert HIDDEN_TAIL in str(b.agents(CALLERS["admin"])), "there is something to find"
    for path, body in found[0].items():
        for secret in (HIDDEN_TAIL, HIDDEN_VIEW):
            assert secret.encode() not in body.lower(), (path, secret)
        assert body == found[1][path], path
    ok("walk: every GET of the module answers as if the hidden agents did not exist")


def test_rows():
    with Broker() as b:
        b.post(TAIL, "/v1/beat", {"status": "busy", "steer_ask": {"id": ASK, "title": QUESTION, "options": [{"label": "Yes"}], "age": 1}})
        b.directory.tails[TAIL].context = dict(model="opus", used=1234, window=None, at=None)
        b.code(A + "/stop", CALLERS["admin"], method="POST")
        b.post(TAIL, "/v1/beat", {"status": "busy", "steer_stopped": {"ok": False, "note": NOTE},
                                  "steer_ask": {"id": ASK, "title": QUESTION, "options": [{"label": "Yes"}], "age": 1}})
        every = b.agents(CALLERS["admin"])[TAIL]
        assert every["may"] == sorted(access.AGENT_PERMISSIONS) and every["ask"]["can"] and every["context"]["used"] == 1234
        assert every["stop"]["note"] == NOTE and every["can_command"] == ["compact", "clear"]
        operator = b.agents(CALLERS["operator"])[TAIL]
        assert operator["ask"]["title"] == QUESTION and not operator["ask"]["can"] and operator["can_stop"]
        code, raw, _ = b.open("/viewer/agents/api/agents", CALLERS["status"])
        row = {a["name"]: a for a in json.loads(raw)["agents"]}[TAIL]
        assert row["may"] == ["agents.see"] and row["status"] == "busy" and row["context"]["model"] == "opus"
        assert row["context"] == dict(model="opus", used=None, window=None, age=None), row["context"]
        for gone in (QUESTION, NOTE):
            assert gone not in raw.decode(), gone
        assert not any(row[flag] for flag in ("can_tail", "can_view", "can_detail", "can_show", "can_list", "can_attach",
                                              "can_stop", "can_command", "pane_url", "steer_messages"))
        assert QUESTION.encode() not in ask(b, "GET", A + "/events", None, CALLERS["status"])[1]
        assert set(b.agents()) == {TAIL, VIEW} and len(b.agents(CALLERS["admin"])) == 4
        with patch.dict(os.environ, {"AGENTDIR_ANSWER_USERS": "sam"}):
            assert not b.agents(CALLERS["operator"])[TAIL]["ask"]["can"], "the rules decide, not the old setting"
    ok("rows: `may` on each, and without agents.read no question, no context reading, no words of the agent")


# ---------------------------------------------------------------- streams

def ends(b, path, headers, change, after=(404,)):
    s = b.stream(path, headers)
    try:
        assert s.status == 200 and s.first and not s.ended.wait(0.4), "open to begin with"
        change()
        assert s.ended.wait(8), "still open: " + path
        assert b.code(path, headers) in after
    finally:
        s.close()


def test_a_stream_ends_with_the_right():
    run, tail, events = "/stream/" + KEY, A + "/transcript", A + "/events"
    limited = lambda **where: text(None, KEEPER, {"group": "staff", "role": "read-only", "where": where})
    seeing = text({"version": 1, "roles": [{"id": "status", "may": ["agents.see", "work.see"]}]}, KEEPER,
                  {"group": "staff", "role": "status"})
    staff = CALLERS["operator"]
    with Broker() as b:
        for path, rules, code in ((run, text(None, KEEPER), 401), (tail, text(None, KEEPER), 401), (events, text(None, KEEPER), 401),
                                  (run, limited(agents="all"), 404), (tail, limited(work="all"), 404),
                                  (tail, limited(agents=[VIEW]), 404), (events, limited(agents=[VIEW]), 404),
                                  (run, seeing, 403), (tail, seeing, 403)):
            b.save(FILE)
            ends(b, path, staff, lambda: b.save(rules), (code,))
        b.save(FILE)
        streams = [b.stream(path, staff) for path in (run, tail, events)]
        b.save({**FILE, "rules": FILE["rules"] + [{"person": "alex", "role": "read-only"}]})
        assert not any(s.ended.wait(0.7) for s in streams), "somebody else's rule ends nothing"
        b.save("{broken")
        assert not any(s.ended.wait(0.7) for s in streams), "the last good rules stay in force"
        for s in streams:
            s.close()
        for path in (run, tail):                # by date
            until = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 3))
            b.save(text(None, KEEPER, {"group": "staff", "role": "read-only", "until": until}))
            ends(b, path, staff, lambda: None, (401,))
    ok("streams: end when a rule goes, shrinks or runs out, and for nobody else")


def test_a_stream_ends_when_a_box_means_other_agents():
    with Broker(text(None, KEEPER, {"group": "staff", "role": "read-only", "where": {"agents": ["box:cellar"]}})) as b:
        registry = os.path.join(b.tmp.name, "registry.json")

        def on(host):
            with open(registry + ".new", "w") as f:
                json.dump([{"name": n, "cwd": "/srv", "launch_cmd": "x", "host": h} for n, h in ((TAIL, host), (VIEW, "cellar"))], f)
            os.replace(registry + ".new", registry)
        on("cellar")
        with patch.dict(os.environ, {"FLEETCTL_REGISTRY_PATH": registry}), patch.object(boxes, "last_seen", lambda: []):
            assert set(b.agents(CALLERS["operator"])) == {TAIL, VIEW}, "and not those that no box is known to have"
            ends(b, A + "/transcript", CALLERS["operator"], lambda: on("attic"))
            assert set(b.agents(CALLERS["operator"])) == {VIEW}
    ok("streams: end when the agent moves to a box outside the rule")


def test_a_stream_ends_with_the_session_or_the_first_rules():
    me, session = {"Cookie": oidc.SESSION_COOKIE + "=x"}, [({"user": "sam", "groups": ["staff", "viewers"]}, 60)]
    with Broker(BROKER_AUTH_MODE="oidc") as b, patch.object(oidc, "session", lambda h: session[0] if "Cookie" in h else (None, 0)):
        for path in ("/stream/" + KEY, A + "/transcript"):
            session[0] = {"user": "sam", "groups": ["staff", "viewers"]}, 60
            ends(b, path, me, lambda: session.__setitem__(0, (None, 0)), (401,))
    with Broker(None, BROKER_STREAM_GROUP="viewers") as b:
        for path in ("/stream/" + KEY, A + "/transcript"):
            ends(b, path, person("strangers"), lambda: b.save(FILE), (401,))
            os.unlink(b.rules)
            os.unlink(access_file.copy_path())
            b.restart()
    ok("streams: end with the session, and when the first rules file gives no right to them")


# ---------------------------------------------------------------- old and new, forged headers, no rules

def test_a_forged_header_is_dropped():
    everything = json.dumps({"v": 1, "rules": [{"may": sorted(p[7:] for p in access.AGENT_PERMISSIONS), "all": True, "except": []}]})
    forged = {"X-Viewer-Access": everything, "X-Viewer-User": "kim", "X-Viewer-Can-Act": "1"}
    with Broker() as b:
        assert set(b.agents({**LIMITED, **forged})) == {TAIL, VIEW}
        for name in ("x-viewer-access", "X-VIEWER-ACCESS"):
            assert set(b.agents({**LIMITED, name: everything})) == {TAIL, VIEW}
        assert b.code(A[:-len(TAIL)] + HIDDEN_TAIL + "/details", {**LIMITED, **forged}) == 404
        assert b.code(A + "/stop", {**CALLERS["read-only"], **forged}, method="POST") == 403
        without = {k: v for k, v in LIMITED.items() if k not in base.PROXY}
        assert b.code("/viewer/agents/api/agents", {**without, **forged}) == 401, "a proxy without the secret"
    ok("forged: a client's own X-Viewer headers do nothing")


def test_an_old_viewer_behind_a_new_broker():
    with Broker() as b:
        for answer, knows in ((b'{"ok": true}', False), (b"{}", False), (b"", False), (b"[1]", False), (b"[" * 5000, False),
                              (b'{"access": 0}', False), (b'{"access": true}', False), (b'{"access": "1"}', False),
                              (b'{"access": 2}', False), (b'{"ok": true, "access": 1}', True)):
            assert modhost._knows_access(answer) is knows, answer
        b.module.access = False
        codes = lambda path, **kw: tuple(b.code(path, headers, **kw) for headers in CALLERS.values())
        assert codes("/viewer/agents/api/agents") == (401, 401, 404, 404, 200, 200, 200, 404)
        assert codes(A + "/stop", method="POST") == (401, 401, 404, 404, 403, 403, 200, 404)
        assert "may" not in b.agents(CALLERS["admin"])[TAIL], "it is not told either"
        assert json.loads(b.open("/viewer-status", LIMITED)[1]) == {}
        assert b.module._health() and b.module.access
        assert list(json.loads(b.open("/viewer-status", LIMITED)[1])) == ["agents"]
        outside = {**base.PROXY, "X-Auth-User": "kim", "X-Auth-Groups": "keepers"}
        assert b.code("/viewer/agents/api/agents", outside) == 404, "the module's own group stays in force"
        assert b.code("/viewer/agents/api/agents", person("nothing")) == 401
        b.save(text(None, KEEPER, {"group": "staff", "role": "read-only", "where": {"work": "all"}}))
        assert b.code("/viewer/agents/api/agents", CALLERS["operator"]) == 404, "no agent at all"
    ok("old viewer: open only with every agent, acting only with every permission")


def test_only_a_viewer_behind_the_broker_says_that_it_filters():
    with Broker() as b:
        for auth, says in ((UIAuth(header="X-Viewer-User"), {"ok": True, "access": 1}),
                           (UIAuth(socket_peer=False, header="X-Viewer-User", proxies="127.0.0.0/8"), {"ok": True})):
            web = b.listen(handler(b.directory, auth=auth))
            try:
                conn = http.client.HTTPConnection("127.0.0.1", web.server_port, timeout=10)
                conn.request("GET", "/healthz")
                assert json.loads(conn.getresponse().read()) == says
                conn.close()
                with patch.dict(b.module.config, port=web.server_port):
                    assert b.module._health() and b.module.access is ("access" in says)
                    assert b.code("/viewer/agents/api/agents", LIMITED) == (200 if "access" in says else 404)
                    assert len(b.agents(CALLERS["admin"])) == 4
            finally:
                web.shutdown()
                web.server_close()
    ok("healthz: a viewer on its own does not say that it filters, so it stays closed to limited people")


def test_a_health_check_in_the_middle_of_a_request():
    with Broker() as b:
        connection, status, sent = b.module.connection, b.module.status, []

        def flipped():                          # after the caller was let in, before the header is made
            b.module.access = False
            return status()

        def connect(**kw):
            b.module.access = True
            conn = connection(**kw)
            request = conn.request
            conn.request = lambda *a, **kw: sent.append(kw["headers"]) or request(*a, **kw)
            return conn
        with patch.object(b.module, "status", flipped), patch.object(b.module, "connection", connect):
            assert set(b.agents()) == {TAIL, VIEW}
            assert b.code(A[:-len(TAIL)] + HIDDEN_TAIL + "/stop", LIMITED, method="POST") == 404
        assert len(sent) == 2 and all("X-Viewer-Access" in headers for headers in sent)
        assert "stop" not in b.directory.entries[HIDDEN_TAIL]
    ok("header: one answer to whether the module filters holds for the whole request")


def test_a_header_that_is_too_long():
    names = ["agent-%05d" % i for i in range(3000)]
    with Broker(text(None, KEEPER, {"group": "staff", "role": "read-only", "where": {"agents": names}})) as b:
        with patch.object(modhost.log, "error") as error:
            assert b.code("/viewer/agents/api/agents", CALLERS["operator"]) == 503
            assert "X-Viewer-Access" in error.call_args[0][0]
        assert b.code("/viewer/agents/api/agents", CALLERS["admin"]) == 200
    ok("header: over 32 KB is a 503 that the log explains, never a shorter list")


def test_nothing_changes_without_rules():
    viewer = person("ops")
    with Broker(None) as b:
        real, sent = b.module.connection, []

        def connection(**kw):
            conn = real(**kw)
            request = conn.request
            conn.request = lambda *a, **kw: sent.append(kw["headers"]) or request(*a, **kw)
            return conn
        with patch.object(b.module, "connection", connection):
            rows = b.agents(viewer)
        assert "X-Viewer-Access" not in sent[0] and sent[0]["X-Viewer-Can-Act"] == "1"
        assert len(rows) == 4 and all("may" not in row for row in rows.values()) and rows[TAIL]["ask"]["title"] == QUESTION
        assert b.code(A + "/stop", viewer, method="POST") == 200 and b.code(A + "/stop", person("x"), method="POST") == 403
        assert b.code(A + "/answer", viewer, method="POST", body={"id": ASK, "pick": 0}) == 403
        with patch.dict(os.environ, {"AGENTDIR_ANSWER_USERS": "sam"}):
            assert b.code(A + "/answer", viewer, method="POST", body={"id": ASK, "pick": 0}) == 200
        assert b.code(V + "/say", viewer, method="POST", body={"message": "/model x"}) == 200
    ok("no rules file: no header, no `may`, the old settings decide")


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    print(f"running {len(tests)} access module self-tests...")
    failures = 0
    for t in tests:
        try:
            t()
        except Exception as e:
            failures += 1
            print(f"  FAIL  {t.__name__}: {type(e).__name__}: {e}")
    print(f"{len(PASS)} passed, {failures} failed")
    sys.exit(1 if failures else 0)

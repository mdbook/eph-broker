#!/usr/bin/env python3
"""Connections (connections.py): the list, POST /tracker/<name>, who may start work, `match.tracker`, the page's data and
"Test it". The provider in made_up_tracker.py is one adapter and nothing else. No network, no real tracker, no worker."""
import contextlib
import hashlib
import hmac
import http.server
import json
import os
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]
for _name, _file in (("BROKER_SITE_ENV", "site.test.conf"), ("BROKER_CONFIG", "broker.test.json"),
                     ("BROKER_PROVENANCE_PATH", "provenance.test.json"), ("BROKER_INBOX_ACCOUNTS", "inbox-accounts.test.json")):
    os.environ[_name] = str(HERE / "fixtures" / _file)
os.environ["CONFIG_DIR"] = str(HERE / "fixtures" / "no-config")
os.environ["ROUTES_PATH"] = "/nonexistent/eph-test/routes.json"

import made_up_tracker
import app
import coalescer
import connections
import routing
import settings_links
import settings_lists
import test_routes
import tickets
from test_drain import DrainTests

BUGS = {"name": "bugs", "kind": "bugs", "url": "https://bugs.example.com", "authors": ["Maintainer"], "bot": "robot"}
SECOND = {**BUGS, "name": "bugs-two", "authors": ["other"]}
HUB = {"name": "hub-two", "kind": "github", "authors": ["maintainer"], "bot": "robot"}
SECRETS = {"TRACKER_BUGS_WEBHOOK_SECRET": "one", "TRACKER_BUGS_TWO_WEBHOOK_SECRET": "two",
           "TRACKER_HUB_TWO_WEBHOOK_SECRET": "three", "GITHUB_WEBHOOK_SECRET": "four"}


@contextlib.contextmanager
def connected(*entries, **env):
    """This process with these connections, the way a start with them in broker.json leaves it."""
    before = [t.entry for t in connections.ALL.values() if t.entry]
    with patch.dict(os.environ, {**SECRETS, **env}):
        connections.use(list(entries))
        try:
            with patch.object(routing, "PROFILES", routing.PROFILES + routing.connection_rows()):
                yield
        finally:
            connections.use(before)


@contextlib.contextmanager
def rows(*entries):
    """The same with rows of routes.json."""
    site = test_routes.Site(list(entries))
    try:
        with patch.object(routing, "PROFILES", routing._with_config_routes(routing.PROFILES, site.load())):
            yield
    finally:
        site.close()


def bug(what="opened", number=9101, who="maintainer", **more):
    return {"what": what, "project": "team/app", "number": number, "title": "Broken", "text": "Details", "who": who, **more}


def post(path, payload, secret, broker=None, header="X-Bugs-Signature", **headers):
    """One signed delivery. -> (status, answer, the events that came in)."""
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    seen, replies = [], []
    h = object.__new__(app.Handler)
    h.path, h._body, h.client_address = path, lambda: raw, ("192.0.2.1", 1)
    h._reply = lambda code, body: replies.append((code, body))
    sign = "" if secret is None else hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    h.headers = {header: ("sha256=" if header.startswith("X-Hub") else "") + sign, **headers}
    take = broker or SimpleNamespace(ingest=lambda evt: seen.append(evt) or coalescer.normalize(evt))
    with patch.object(app, "BROKER", take):
        h.do_POST()
    return (*replies[-1], seen)


def classify(source, labels=(), who="maintainer", event="issue.labeled", **more):
    evt = {"source": source, "event_name": event, "repo": "team/app", "issue": 9101, "labels": list(labels), "doer": who, **more}
    return routing.Router().classify(coalescer.normalize(evt), evt)


def wrong(needle, *entries):
    why = connections.problem(list(entries))
    assert needle in why, (needle, why)


# ---------------------------------------------------------------- nothing set up: exactly as before

def test_without_the_setting_nothing_is_new():
    assert list(connections.ALL) == ["vikunja", "gitlab", "github"] and tickets.MORE == frozenset()
    assert routing.connection_rows() == []
    assert not any(connections.off(n) for n in connections.ALL)
    with patch.object(routing, "ISSUE_AUTHOR_ALLOWLIST", {"maintainer"}):
        assert connections.authors("github") == connections.authors("gitlab") == {"maintainer"}
    with patch.object(routing, "ISSUE_AUTHOR_ALLOWLIST", set()):
        assert not connections.author_allowed("github", "maintainer")
    assert coalescer.normalize({"source": "bugs", "repo": "a/b", "issue": 1}) == "bugs:raw"
    assert tickets.ref_from_key("bugs:a/b#1") is None
    assert post("/tracker/bugs", bug(), "one")[0] == 404
    env = {n: connections.ALL[n].env("webhook") for n in ("github", "gitlab")}
    assert env == {"github": "GITHUB_WEBHOOK_SECRET", "gitlab": "GITLAB_WEBHOOK_TOKEN"}, env


# ---------------------------------------------------------------- the list

def test_a_wrong_list_says_what_is_wrong():
    for value in ({}, "x", [BUGS] * 41):
        assert connections.problem(value)
    assert connections.problem([]) == connections.problem([BUGS, SECOND, HUB]) == ""
    wrong("needs a name", {**BUGS, "name": "Bugs"})
    for name in ("mr", "zulip", "mail", "gmail", "worker", "bugs:x", "a_b", "", None, 7):
        wrong("needs a name", {**BUGS, "name": name})
    wrong("there twice", BUGS, BUGS)
    wrong("kind must be one of", {**BUGS, "kind": "nothing"})
    wrong("is the name of the first", {**BUGS, "name": "github"})
    wrong("only one connection", {"name": "more", "kind": "vikunja"})
    wrong("is not a setting", {**BUGS, "token": "x"})
    wrong("url is missing", {"name": "bugs", "kind": "bugs"})
    wrong("without a login", {**BUGS, "url": "https://me:pw@bugs.example.com"})
    wrong("list of names", {**BUGS, "authors": "maintainer"})
    wrong("list of names", {**BUGS, "authors": ["a,b"]})
    wrong("one line", {**BUGS, "bot": "a\nb"})
    wrong("title is not usable", {**BUGS, "title": ""})
    wrong("off is not usable", {**BUGS, "off": "yes"})
    wrong("is set with", {"name": "vikunja", "kind": "vikunja", "url": "https://tickets.example.com"})
    try:
        connections.build([{**BUGS, "kind": "nothing"}])
    except connections.ConnectionsError as e:
        assert str(e).startswith("trackers: ")
    else:
        raise AssertionError("a wrong list must stop the start")


def test_a_connection_can_not_name_another_secret():
    with connected(BUGS, SECOND, HUB):
        names = {n: connections.ALL[n].env("webhook") for n in tickets.MORE}
        assert names == {"bugs": "TRACKER_BUGS_WEBHOOK_SECRET", "bugs-two": "TRACKER_BUGS_TWO_WEBHOOK_SECRET",
                         "hub-two": "TRACKER_HUB_TWO_WEBHOOK_SECRET"}
    from adapters.cc import scrub_worker_env
    assert not any(k.startswith("TRACKER_") for k in scrub_worker_env({"PATH": "/usr/bin", **SECRETS}))


# ---------------------------------------------------------------- POST /tracker/<name>

def test_every_connection_checks_its_own_signature():
    with connected(BUGS, SECOND):
        code, answer, seen = post("/tracker/bugs", bug(), "one")
        assert (code, answer) == (200, {"ok": True, "subject_keys": ["bugs:team/app#9101"]})
        assert seen[0]["source"] == "bugs" and seen[0]["doer"] == "maintainer"
        assert post("/tracker/bugs-two", bug(), "two")[1]["subject_keys"] == ["bugs-two:team/app#9101"]
        for path, secret in (("/tracker/bugs", "two"), ("/tracker/bugs-two", "one"), ("/tracker/bugs", None),
                             ("/tracker/bugs", "")):
            assert post(path, bug(), secret)[0] == 401, (path, secret)
        with patch.dict(os.environ, {"TRACKER_BUGS_WEBHOOK_SECRET": ""}):
            assert post("/tracker/bugs", bug(), "")[0] == 401, "no secret on the host is a no"
        with patch.object(made_up_tracker.BugsTracker, "verify", side_effect=ValueError("one")):
            assert post("/tracker/bugs", bug(), "one")[:2] == (401, {"error": "bad or missing signature"})
        assert post("/tracker/bugs", b"{", "one")[0] == 400
        assert post("/tracker/bugs", b"[]", "one")[:2] == (200, {"ok": True, "subject_keys": []})
        for path in ("/tracker/nothing", "/tracker/", "/tracker/Bugs", "/tracker/bugs/x", "/tracker/vikunja"):
            assert post(path, bug(), "one")[0] == 404, path


def test_two_githubs_side_by_side_and_the_older_address():
    payload = {"action": "opened", "repository": {"full_name": "Owner/Repo"}, "sender": {"login": "maintainer", "type": "User"},
               "issue": {"number": 9042, "title": "Fix parsing", "body": "Details", "state": "open", "user": {"login": "x"}}}
    kw = {"header": "X-Hub-Signature-256", "X-GitHub-Event": "issues"}
    with connected(HUB), patch.object(routing, "ISSUE_AUTHOR_ALLOWLIST", {"maintainer"}):
        assert post("/tracker/hub-two", payload, "three", **kw)[1]["subject_keys"] == ["hub-two:owner/repo#9042"]
        for path in ("/webhooks/github", "/tracker/github"):
            assert post(path, payload, "four", **kw)[1]["subject_keys"] == ["github:owner/repo#9042"], path
            assert post(path, payload, "three", **kw)[0] == 401, path
        assert post("/tracker/hub-two", payload, "four", **kw)[0] == 401
        for login, kind in (("robot", "User"), ("maintainer", "Bot"), ("maintainer", None)):
            own = {**payload, "sender": {"login": login, "type": kind}}
            assert post("/tracker/hub-two", own, "three", **kw)[1]["subject_keys"] == [], (login, kind)
    with connected({"name": "github", "kind": "github", "off": True}), \
            patch.object(routing, "ISSUE_AUTHOR_ALLOWLIST", {"maintainer"}):
        assert post("/tracker/github", payload, "four", **kw)[0] == 404
        assert post("/webhooks/github", payload, "four", **kw)[1]["subject_keys"] == []


def test_its_own_writing_and_a_doubt_start_nothing():
    with connected(BUGS):
        for who in ("robot", None, ""):
            assert post("/tracker/bugs", bug(who=who), "one")[1]["subject_keys"] == [], who
        for bad in ({"number": None}, {"project": ""}, {"project": "a b"}):
            assert post("/tracker/bugs", {**bug(), **bad}, "one")[1]["subject_keys"] == [], bad
    with connected({k: v for k, v in BUGS.items() if k != "bot"}):
        assert post("/tracker/bugs", bug(), "one")[1]["subject_keys"] == [], "without its own name it can't tell"


def test_an_adapter_can_not_speak_for_another_source():
    extra = {"source": "vikunja", "task_id": 9001, "run_id": "r", "ref": "vikunja:task:9001", "account": "x"}
    with connected(BUGS):
        evt = post("/tracker/bugs", bug(extra=extra), "one")[2][0]
        assert evt["source"] == "bugs" and not set(extra) - {"source"} & set(evt), evt
        # and /event, which has one signature for everything, does not speak for the connection
        with patch.object(app, "check_hmac", return_value=(True, "")):
            for source in ("bugs", " BUGS ", "bugs:x"):
                assert post("/event", {**evt, "source": source}, None)[0] == 403, source


# ---------------------------------------------------------------- who and what starts work

def test_whose_tickets_start_work_is_set_on_each_connection():
    with connected(BUGS, SECOND), patch.object(routing, "ISSUE_AUTHOR_ALLOWLIST", {"everywhere"}):
        assert classify("bugs", event="issue.opened") == classify("bugs", event="issue.opened", who="MAINTAINER") == "code/issue"
        assert classify("bugs-two", event="issue.opened") is None
        assert classify("bugs-two", event="issue.opened", who="other") == "code/issue"
        for who in ("everywhere", "", None):
            assert classify("bugs", event="issue.opened", who=who) is None, who
        assert connections.authors("github") == {"everywhere"}, "the ones from before keep their list"
    with connected({k: v for k, v in BUGS.items() if k != "authors"}), \
            patch.object(routing, "ISSUE_AUTHOR_ALLOWLIST", {"maintainer"}):
        assert classify("bugs", event="issue.opened") is None, "an added one starts with nobody"
    with connected({"name": "github", "kind": "github", "authors": ["one"]}), \
            patch.object(routing, "ISSUE_AUTHOR_ALLOWLIST", {"two"}):
        assert connections.authors("github") == {"one"} and connections.authors("gitlab") == {"two"}


def test_a_label_counts_only_in_the_tracker_it_belongs_to():
    here, there = test_routes.row(match={"label": "docs", "tracker": "bugs"}), test_routes.row(id="other", match={"label": "docs"})
    with connected(BUGS, SECOND), rows(here, there):
        assert classify("bugs", ["docs"]) == "docs"
        assert classify("bugs-two", ["docs"], who="other") is None
        assert classify("vikunja", ["docs"], event="task.updated", task_id=9001) == "other"
        assert classify("github", ["docs"]) is None and classify("bugs", ["else"]) is None
        for built_in in {str(e[1]) for e in routing.PROFILES if e[0].startswith("vikunja")} - {"docs"}:
            assert classify("bugs", [built_in]) is None, built_in
        assert classify("bugs", ["docs"], who="stranger") is None, "a label by somebody who may not start work"
        assert classify("bugs", ["docs"], event="issue.closed") is None
        # a key of one tracker with the source of another is nobody's
        evt = {"source": "bugs", "event_name": "issue.labeled", "labels": ["docs"], "doer": "maintainer"}
        for key in ("vikunja:task:9001", "bugs-two:team/app#1", "github:team/app#1"):
            assert routing.Router().classify(key, evt) is None, key
        with patch.object(connections.site_env, "has_hold_label", return_value=True):
            assert classify("bugs", ["docs"]) is None


def test_without_a_list_of_people_a_new_ticket_with_the_label_starts_nothing():
    class Labels(made_up_tracker.BugsTracker):
        name = kind = "labels"
        about = {**made_up_tracker.BugsTracker.about, "starts": ["label"],
                 "fields": [f for f in made_up_tracker.BugsTracker.about["fields"] if f["f"] != "authors"]}
    entry = {"name": "labels", "kind": "labels", "url": "https://bugs.example.com", "bot": "robot"}
    with patch.dict(connections.KINDS, {"labels": Labels}), connected(entry), \
            rows(test_routes.row(match={"label": "docs", "tracker": "labels"})):
        assert classify("labels", ["docs"], who="anybody") == "docs", "who sets the label may start work"
        for event in sorted(routing.ISSUE_TRIGGERING_EVENTS):
            assert classify("labels", ["docs"], who="anybody", event=event) is None, event


def test_no_connection_shares_the_last_time_of_the_mailboxes():
    wrong("needs a name", {**BUGS, "name": "mailboxes"})
    with patch.dict(connections.LAST, clear=True), patch.object(connections, "FAILED", set()):
        for source in ("mail", "gmail"):
            connections.came(source)
        assert set(connections.LAST) <= connections.TAKEN


def test_match_tracker_is_checked():
    with connected(BUGS):
        for name in ("nothing", "github", "bugs-two"):
            test_routes.refused([test_routes.row(match={"label": "docs", "tracker": name})], "match.tracker")
        test_routes.refused([test_routes.row(match={"tracker": "bugs"})], "match must be")
        test_routes.refused([test_routes.row(match={"assignee": "me", "tracker": "bugs"})], "can't start work by assignee")
        test_routes.refused([test_routes.row(match={"label": "x", "assignee": "me", "any": True, "tracker": "bugs"})], "can't start work by assignee")
        test_routes.refused([test_routes.row(match={"label": "x", "tracker": "bugs"}),
                             test_routes.row(id="more", match={"label": "x", "tracker": "bugs"})], "already taken")
        with rows(test_routes.row(match={"label": "docs", "tracker": "vikunja"})):
            assert classify("vikunja", ["docs"], event="task.updated", task_id=9001) == "docs"
    with connected({"name": "vikunja", "kind": "vikunja", "off": True}):
        test_routes.refused([test_routes.row()], "match.tracker")


def test_label_or_person_in_the_tracker_it_belongs_to():
    class People(made_up_tracker.BugsTracker):
        name = kind = "people"
        about = {**made_up_tracker.BugsTracker.about, "starts": ["label", "person"]}
    entry = {**BUGS, "name": "people", "kind": "people"}
    match = {"label": "docs", "assignee": "docs-bot", "any": True}
    with patch.dict(connections.KINDS, {"people": People}), connected(entry, BUGS), \
            rows(test_routes.row(match={**match, "tracker": "people"}), test_routes.row(id="other", match=match)):
        for labels, who in ((["docs"], []), ([], ["docs-bot"]), (["docs"], ["docs-bot"])):
            assert classify("people", labels, assignees=who) == "docs", (labels, who)
            assert classify("bugs", labels, assignees=who) is None, (labels, who)
            assert classify("vikunja", labels, event="task.updated", task_id=9001, assignees=who) == "other", (labels, who)
        assert classify("people", ["else"], assignees=["kim"]) is None
        assert classify("people", ["docs"], who="stranger") is None
        # what the page says about it
        says = [settings_lists._starts(e) for e in routing.PROFILES if e[2].row_key in ("docs", "other")]
        want = {"label": "docs", "who": "docs-bot", "any": True}
        assert {**want, "tracker": "people"} in says and want in says, says


def test_a_ticket_there_names_its_repo_in_its_own_text():
    one, two = "/srv/git/one-app", "/srv/git/two-app"
    brief = lambda text: {"n_events": 1, "issue": {"source": "bugs", "repo_ident": "team/app", "issue_n": 9101, "title": "T", "body": text}}
    with connected(BUGS), patch.object(routing, "CODE_REPO_ALLOWLIST", {one, two}), patch.object(routing, "ISSUE_REPO_MAP", {"bugs:team/app": one}):
        row = test_routes.row(prompt="svc/p", capability="code", repo=None, repos=[one, two], match={"label": "docs", "tracker": "bugs"})
        site = test_routes.Site([row], prompts={"svc/p": "Do it.\n"})
        try:
            route = site.load()[0][2].with_model()
        finally:
            site.close()
        spawn = lambda text: test_routes._spawn_repo(route, None, "bugs:team/app#9101", brief(text))
        assert spawn("Broken\nrepo:%s\n" % two) == ([two], [])
        for text, needle in (("Broken", "doesn't say which repo"), ("repo:/srv/git/off\n", "not a repo of this kind")):
            made, alerts = spawn(text)
            assert made == [] and alerts and needle in alerts[0], (text, made, alerts)


def test_a_reload_keeps_the_rows_of_the_connections():
    import test_config
    with connected(BUGS), test_config._live_broker() as (b, path):
        assert any(r[0] == "bugs:" for r in b.router.rows)


# ---------------------------------------------------------------- from the delivery to the started run

def test_a_made_up_provider_starts_a_run_and_gets_its_answer():
    harness = DrainTests()
    with connected(BUGS, SECOND):
        harness.setUp()
        try:
            b = harness.broker()
            for path, secret in (("/tracker/bugs", "one"), ("/tracker/bugs-two", "two")):
                assert post(path, bug(), secret, broker=b)[0] == 200
            harness.pump(b)
            (key, brief), = harness.calls             # the second one has another list of people
            assert key == "bugs:team/app#9101" and brief["issue"] == {
                "source": "bugs", "repo_ident": "team/app", "issue_n": 9101, "title": "Broken", "body": "Details",
                "web_url": None}, brief
            with patch.object(routing, "ISSUE_REPO_MAP", {"bugs:team/app": "/srv/git/app"}):
                assert routing.resolve_issue_repo("bugs", "team/app") == "/srv/git/app"
                try:
                    routing.resolve_issue_repo("bugs-two", "team/app")
                except ValueError:
                    pass
                else:
                    raise AssertionError("the repo of one connection must not be the repo of the other")
            with patch.dict(os.environ, {"TRACKER_BUGS_TOKEN": "x"}):
                assert b.adapter._tracker_comment(key, "<p>Done</p>", "run-1")
            assert made_up_tracker.BugsTracker.said[-1][:2] == ("bugs", key)
        finally:
            harness.tearDown()


# ---------------------------------------------------------------- what the page gets, "Test it" and "Last ..."

def shown(entries=(), **settings):
    return settings_links.view(settings.get, list(entries))


def test_the_page_gets_what_an_adapter_says_about_itself():
    with connected(BUGS):
        with patch.object(settings_links.notify, "ZBUS", ""):
            out = shown([BUGS, SECOND], VIKUNJA_URL="https://tickets.example.com")
        assert json.loads(json.dumps(out)) == out, "it goes out as JSON"
        links = {x["id"]: x for x in out["links"]}
        assert [n for n in links if n != "mailboxes"] == ["vikunja", "github", "bugs", "bugs-two", "messages", "events"]
        assert (links["bugs"]["hook"], links["vikunja"]["hook"]) == ("/tracker/bugs", "/event")
        assert (links["bugs"]["waits"], links["bugs-two"]["waits"]) == (False, True)
        assert [(s["env"], s["set"]) for s in links["bugs"]["secrets"]] == [
            ("TRACKER_BUGS_TOKEN", False), ("TRACKER_BUGS_WEBHOOK_SECRET", True)]
        assert not set(SECRETS.values()) & {s for x in out["links"] for y in x["secrets"] for s in map(str, y.values())}
        bugs = next(p for p in out["providers"] if p["id"] == "bugs")
        assert bugs["fields"][0]["label"] == "Address" and bugs["maps"]["add"] == "Add a project"
        assert next(p for p in out["providers"] if p["id"] == "zbus")["off"], "no chat program on this host"
    with patch.dict(os.environ, {"VIKUNJA_TOKEN": "", "GITHUB_WEBHOOK_SECRET": "", "GITLAB_MR_TOKEN": ""}):
        assert [x["id"] for x in shown()["links"] if x["id"] != "mailboxes"] == ["messages", "events"], "nothing set up yet"


def test_every_setting_a_field_names_can_be_saved():
    import settings_table
    for p in [*settings_links.providers(), *settings_links.JOBS]:
        for field in p.get("fields", []):
            if field.get("setting"):
                assert settings_table.SETTINGS[field["setting"]].where == "links", field["setting"]


class Other(http.server.BaseHTTPRequestHandler):
    """The other side of a test. It answers with what it got, so a careless error text would show the token."""
    code, got = 200, []

    def do_GET(self):
        Other.got.append((self.path, self.headers.get("Authorization")))
        body = json.dumps({"name": "robot", "echo": self.headers.get("Authorization")}).encode()
        self.send_response(Other.code)
        self.send_header("Location", "http://localhost:1/elsewhere")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        Other.got.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
        self.send_response(Other.code)
        self.end_headers()

    def log_message(self, *a):
        pass


@contextlib.contextmanager
def other():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Other)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Other.code, Other.got = 200, []
    try:
        yield "http://127.0.0.1:%d" % server.server_port
    finally:
        server.shutdown()
        server.server_close()


def ask(name, saved=()):
    with patch.object(settings_links, "broker_entries", return_value=list(saved)):
        return settings_links.test(None, {"name": name}, "kim", True)


def test_a_test_is_one_real_call_and_says_no_secret():
    with other() as address, connected({**BUGS, "url": address}, TRACKER_BUGS_TOKEN="made-up-token"):
        assert ask("bugs") == (200, {"ok": True, "says": "The bug tracker answers as robot."})
        assert Other.got == [("/me", "Bearer made-up-token")] and "bugs" in connections.TESTED
        for code, says in ((401, "says no (401)"), (302, "to another address"), (500, "an error (500)")):
            Other.code, Other.got = code, []
            status, answer = ask("bugs")
            assert status == 502 and says in answer["error"] and "bugs" in connections.FAILED, answer
            assert len(Other.got) == 1 and "made-up-token" not in answer["error"] and address not in answer["error"]
        with patch.object(made_up_tracker.BugsTracker, "test", side_effect=ValueError("made-up-token")):
            assert ask("bugs")[1]["error"] == "The test failed (ValueError)."
        with patch.object(settings_links, "TEST_S", 0.05), \
                patch.object(made_up_tracker.BugsTracker, "test", side_effect=lambda: time.sleep(0.4)):
            assert "did not answer" in ask("bugs")[1]["error"]
            assert ask("bugs")[0] == 409, "one at a time"
            time.sleep(0.6)
        assert ask("nothing")[0] == ask("github-code")[0] == 404
        assert ask("bugs-two", [SECOND])[0] == 409, "what is only saved never gets the token"
        assert settings_links.test(None, {"name": "bugs", "url": address}, "kim", True)[0] == 400


def test_a_test_message_and_event():
    import events
    import notify
    with other() as address, patch.dict(os.environ, {"EVENTS_WEBHOOK_SECRET": "synthetic"}), \
            patch.multiple(notify, NOTIFY_BACKEND="webhook", NOTIFY_WEBHOOK_URL=address + "/m", OPS_HANDLE="me"), \
            patch.object(events, "EVENTS_WEBHOOK_URL", address + "/e"), patch.object(events, "STATS", events.STATS.copy()):
        assert ask("messages")[0] == ask("events")[0] == 200
        assert [(p, b.get("kind") or b.get("event")) for p, b in Other.got] == [("/m", "test"), ("/e", "test")]
        Other.code = 302
        assert ask("messages")[0] == ask("events")[0] == 502 and len(Other.got) == 4, "no retry, no redirect"
        for code, says in ((302, "another address (302)"), (404, "an error (404)"), (500, "an error (500)")):
            Other.code = code                     # the page says "Test it" shows what the other side says, so it has to
            why = ask("events")[1]["error"]
            assert says in why and address not in why and "synthetic" not in why, why
        with patch.object(events, "_opener", SimpleNamespace(open=lambda *a, **kw: (_ for _ in ()).throw(OSError(address)))):
            why = ask("events")[1]["error"]
            assert "Nothing answers" in why and address not in why, why
        with patch.object(events, "EVENTS_WEBHOOK_URL", "http://192.0.2.1/e"):
            assert "start with https://" in ask("events")[1]["error"]
        with patch.object(notify, "NOTIFY_BACKEND", "log"):
            assert "nothing to test" in ask("messages")[1]["error"]


def test_when_something_last_came_survives_a_restart():
    harness = DrainTests()
    with connected(BUGS), patch.dict(connections.LAST, clear=True), patch.dict(connections._kept, clear=True):
        harness.setUp()
        try:
            b = harness.broker()
            post("/tracker/bugs", bug(who="robot"), "one", broker=b)
            assert "bugs" not in connections.LAST, "its own writing is no ticket"
            post("/tracker/bugs", bug(), "one", broker=b)
            b.tick()
            at = connections.LAST["bugs"]
            connections.LAST.clear()
            harness.restart(b)
            assert connections.LAST == {"bugs": at}
        finally:
            harness.tearDown()


if __name__ == "__main__":
    failures = []
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v) and v.__module__ == "__main__"]
    for test in tests:
        try:
            test()
            print(f"  PASS  {test.__name__}")
        except Exception as exc:
            failures.append(test.__name__)
            print(f"  FAIL  {test.__name__}: {type(exc).__name__}: {exc}")
    print(f"{len(tests) - len(failures)} passed, {len(failures)} failed")
    sys.exit(1 if failures else 0)

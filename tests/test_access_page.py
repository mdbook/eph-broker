#!/usr/bin/env python3
"""access_page.py and "View as" self-tests: what the Access page reads and saves, Start, the log and looking as somebody else.

stdlib assert only, same runner shape as test_access.py, whose broker is used here.
"""
import json, os, shutil, stat, subprocess, sys, tempfile, time
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_access as base
import test_access_lists as lists
import test_access_modules as modules
from test_access import CALLERS, FILE, KEEPER, KEY, PASS, PROXY, SID, Broker, ok, person, text

import access
import access_file
import access_gate
import access_page
import access_people
import oidc
import stream

ADMIN, OPS = person("keepers"), person("ops", "kim")
STAFF = {"group": "staff", "role": "operator"}


def get(b, path, headers=ADMIN):
    code, body, _ = b.open(path, headers)
    return code, json.loads(body)


def post(b, path, body, headers=ADMIN):
    code, answer, _ = b.open(path, headers, method="POST", body=body)
    return code, json.loads(answer)


def save(b, content, headers=ADMIN, revision=None):
    revision = get(b, "/access/file", headers)[1]["revision"] if revision is None else revision
    return post(b, "/access/save", {"revision": revision, "text": content if isinstance(content, str) else json.dumps(content)}, headers)


def on_disk(b):
    with open(b.rules, encoding="utf-8") as f:
        return f.read()


# ---------------------------------------------------------------- saving

def test_what_the_page_gets():
    with Broker(FILE) as b:
        b.code("/state", person("staff", "robin"))
        b.code("/state", person("strangers", "jo"))
        b.code("/state", CALLERS["token"])
        with patch.dict(os.environ, {"BROKER_ACCESS_ADMIN": "person:rescue"}):
            code, data = get(b, "/access")
        assert code == 200 and data["state"] == "ok" and data["file"] == "access.json" and data["writable"]
        assert json.loads(data["text"]) == FILE and data["emergency"] == ["person:rescue"]
        assert data["me"] == {"name": "sam", "groups": ["keepers", "viewers"]}
        people = {p["name"]: p for p in data["people"]}
        assert people["robin"]["groups"] == ["staff", "viewers"] and "jo" in people, "somebody without a rule came by too"
        assert data["tokens"][0]["name"] == "wall" and abs(time.time() - data["tokens"][0]["at"]) < 60
        assert "willow" not in people
        stored = json.loads(b.open("/access/file", ADMIN)[1])
        assert (stored["revision"], stored["text"]) == (data["revision"], data["text"])
        assert base.TOKEN not in json.dumps(data) and PROXY["X-Broker-Proxy-Secret"] not in json.dumps(data)
    ok("page: the file as it is, who came by, the tokens by name and no secret")


def test_save():
    new = '{"version": 1, "_why": "a note", "rules": [%s, {"group": "staff", "role": "read-only"}]}\n' % json.dumps(KEEPER)
    with Broker(FILE) as b:
        os.chmod(b.rules, 0o640)
        assert b.code("/actions/rerun", CALLERS["operator"], method="POST", body={"task_id": 9001}) == 200
        assert save(b, new) == (200, {"ok": True})
        assert on_disk(b) == new, "exactly what was sent, comments too"
        assert stat.S_IMODE(os.stat(b.rules).st_mode) == 0o640 and os.listdir(os.path.dirname(b.rules)) == ["access.json"]
        assert b.code("/actions/rerun", CALLERS["operator"], method="POST", body={"task_id": 9001}) == 403, "counts at once"
        line = [e for e in b.log() if e["what"] == "rules changed"][-1]
        assert line["who"] == "person:sam" and line["after"]["rules"] == [{"group": "staff", "role": "read-only"}], line
        assert STAFF in line["before"]["rules"]
        lines = len(b.log())
        b.code("/state", ADMIN)
        assert len(b.log()) == lines, "the save is not read a second time as an edit by hand"
        assert save(b, new.replace('"_why": "a note", ', "  "))[0] == 200 and len(b.log()) == lines, "only the layout"
        b.restart()
        assert b.code("/state", person("strangers")) == 401 and b.code("/state", CALLERS["operator"]) == 200
        link = os.path.join(b.tmp.name, "link.json")
        os.symlink(b.rules, link)
        with patch.dict(os.environ, {"BROKER_ACCESS_FILE": link}):
            assert save(b, FILE)[0] == 200 and os.path.islink(link) and json.loads(on_disk(b)) == FILE, "a link stays a link"
    ok("save: written in one step, used at once, one line in the log with who, before and after")


def test_save_is_refused():
    with Broker(FILE) as b:
        first = on_disk(b)
        code, answer = save(b, first.replace('"operator"', '"opertor"'))
        assert code == 400 and "opertor" in answer["error"] and answer["line"] == 1
        for body in ({}, {"text": "x"}, {"revision": "x"}, {"revision": 1, "text": "x"}, {"revision": "x", "text": "x", "more": 1},
                     {"revision": "x", "text": "x", "restore": True}, {"revision": "x", "restore": False}):
            assert post(b, "/access/save", body)[0] == 400, body
        code, answer = save(b, {"version": 1, "rules": [{"person": "kim", "role": "admin"}]})
        assert code == 409 and "you would lose" in answer["error"]
        assert save(b, {"version": 1, "rules": [STAFF]})[0] == 400, "nobody would be admin"
        soon = {"version": 1, "rules": [{"person": "kim", "role": "admin"}, {**KEEPER, "until": "2020-01-31T23:59Z"}]}
        assert save(b, soon)[0] == 409, "an own rule that has ended"
        with patch.dict(os.environ, {"BROKER_ACCESS_ADMIN": "person:sam"}):
            assert save(b, soon)[0] == 200, "the emergency admin can't lose it"
        assert save(b, first, headers=person("keepers", "kim"))[0] == 200, "kim is admin now"
        old = get(b, "/access/file")[1]["revision"]
        b.save(text(None, KEEPER, STAFF))
        kept = on_disk(b)
        code, answer = save(b, first, revision=old)
        assert code == 409 and "changed in the meantime" in answer["error"] and on_disk(b) == kept
        os.unlink(b.rules)
        assert save(b, first, revision=old)[0] == 409, "gone by now"
        b.save(FILE)
        with patch.object(access_file.tempfile, "mkstemp", side_effect=PermissionError(13, "no")):
            code, answer = save(b, text(None, KEEPER))
        assert code == 409 and "can't write" in answer["error"] and json.loads(on_disk(b)) == FILE
        assert b.code("/state", CALLERS["operator"]) == 200
    ok("save: refused with a mistake, for the last admin, for an own right, over another version and on a full disk")


def test_a_change_during_the_save():
    with Broker(FILE) as b:
        revision, real = get(b, "/access/file")[1]["revision"], os.fsync

        def meanwhile(fd):
            with patch.object(os, "fsync", real):
                b.save(text(None, KEEPER))
            real(fd)
        with patch.object(access_file.os, "fsync", meanwhile):
            assert save(b, text(None, KEEPER, STAFF), revision=revision)[0] == 409
        assert json.loads(on_disk(b))["rules"] == [KEEPER] and os.listdir(os.path.dirname(b.rules)) == ["access.json"]
    ok("save: a file that changes in the middle of a save stays as it is")


def test_other_origins_and_switches():
    with Broker(FILE) as b:
        for path in ("/access/save", "/access/start"):
            for bad in ({"X-Broker-Action": "0"}, {"Content-Type": "text/plain"}, {"Sec-Fetch-Site": "cross-site"}):
                assert b.code(path, {**ADMIN, **bad}, method="POST") == 403, (path, bad)
        with patch.dict(os.environ, {"BROKER_ACTIONS_ENABLED": ""}):
            assert {b.code(p, ADMIN, method=m) for m, p in (("GET", "/access"), ("GET", "/access/file"), ("GET", "/access/log"),
                                                            ("POST", "/access/save"), ("POST", "/access/start"))} == {404}
        assert json.loads(on_disk(b)) == FILE
    ok("save: only from the page itself, and not while actions are off")


def test_a_local_rule_needs_the_secret():
    local = {"local": True, "role": "status"}
    with_local = {**FILE, "rules": FILE["rules"] + [local]}
    with Broker(FILE) as b:
        assert save(b, with_local)[0] == 200, "in header mode the secret is always there"
    with Broker(FILE, BROKER_AUTH_MODE="oidc") as b:
        me = {"Cookie": oidc.SESSION_COOKIE + "=x"}
        session = lambda headers: ({"user": "sam", "groups": ["keepers"]}, 60) if "Cookie" in headers else (None, 0)
        with patch.object(oidc, "session", session):
            revision = get(b, "/access/file", me)[1]["revision"]
            code, answer = save(b, with_local, me, revision)
            assert code == 409 and "proxy secret" in answer["error"]
            assert save(b, with_local, {**me, **PROXY}, revision)[0] == 200
            b.save(with_local)
            revision = get(b, "/access/file", me)[1]["revision"]
            assert save(b, {**with_local, "rules": with_local["rules"][:2] + [local]}, me, revision)[0] == 200, "it was there"
    ok("save: a new rule for local needs the proxy secret on that very request")


def test_a_broken_file():
    with Broker(FILE) as b:
        assert b.code("/state", ADMIN) == 200
        b.save(json.dumps(FILE, indent=1).replace('"operator"', '"opertor"', 1))
        broken = on_disk(b)
        data = get(b, "/access")[1]
        assert data["state"] == "broken" and "opertor" in data["problem"] and data["text"] == broken, data
        assert broken.splitlines()[data["line"] - 1].strip().startswith('"role": "opertor"')
        assert data["good"] == FILE and abs(time.time() - data["good_at"]) < 60
        revision = data["revision"]
        assert post(b, "/access/save", {"revision": "0", "restore": True})[0] == 409
        assert post(b, "/access/save", {"revision": revision, "restore": True}) == (200, {"ok": True})
        assert json.loads(on_disk(b)) == FILE and get(b, "/access")[1]["state"] == "ok"
        with open(b.rules + ".broken", encoding="utf-8") as f:
            assert f.read() == broken
        assert [e for e in b.log() if e["what"] == "rules changed"][-1]["how"] == "back to the last good rules"
        assert post(b, "/access/save", {"revision": get(b, "/access/file")[1]["revision"], "restore": True})[0] == 409
        b.save("{broken")
        assert save(b, FILE)[0] == 200 and get(b, "/access")[1]["state"] == "ok", "a text without mistakes repairs it too"
        os.unlink(b.rules)
        data = get(b, "/access")[1]
        assert (data["state"], data["revision"], data["text"], data["line"]) == ("broken", "", "", None)
        assert post(b, "/access/save", {"revision": "", "restore": True})[0] == 200 and json.loads(on_disk(b)) == FILE
    with Broker("{broken", BROKER_ACCESS_ADMIN="person:sam") as b:
        data = get(b, "/access")[1]
        assert data["state"] == "broken" and data["good"] is None
        assert post(b, "/access/save", {"revision": data["revision"], "restore": True})[0] == 409, "nothing to go back to"
        assert save(b, FILE)[0] == 200
    ok("broken: the page gets the line, and goes back to the last good version or saves one without mistakes")


def test_restore_when_the_copy_is_old():
    newer = {**FILE, "rules": [r for r in FILE["rules"] if r.get("group") != "staff"]}
    for first in (FILE, None):                  # an older copy on the disk, or none at all
        with Broker(first) as b:
            if first:
                assert b.code("/state", CALLERS["operator"]) == 200 and os.path.exists(access_file.copy_path())
                os.utime(access_file.copy_path(), (1000, 1000))
            with patch.object(access_file, "_write", side_effect=OSError(28, "full")):
                if first:
                    assert save(b, newer)[0] == 200
                else:
                    b.save(newer)
                assert b.code("/state", CALLERS["operator"]) == 401, "staff lost their access"
                b.save("{broken")
                data = get(b, "/access")[1]
                assert data["state"] == "broken" and data["good"] == newer
                assert data["good_at"] and abs(time.time() - data["good_at"]) < 60, "the time of these rules, not of the old copy"
                assert post(b, "/access/save", {"revision": data["revision"], "restore": True}) == (200, {"ok": True})
                assert json.loads(on_disk(b)) == newer and b.code("/state", CALLERS["operator"]) == 401, "and don't get it back"
            b.code("/state", ADMIN)
            with open(access_file.copy_path(), encoding="utf-8") as f:
                assert json.load(f) == newer, "the copy is written once it can be"
    ok("broken: going back means the rules in force, also when their copy could not be written")


# ---------------------------------------------------------------- Start

def test_start():
    env = {"AGENTDIR_ANSWER_USERS": "robin, kim", "BROKER_STREAM_GROUP": "readers"}
    with Broker(**env) as b:
        assert get(b, "/access", person("staff"))[0] == 403 and b.code("/access") == 403, "only who passes the actions check"
        for path in ("/access/file", "/access/log"):
            assert b.code(path, OPS) == 404, "nothing there yet"
        assert b.code("/access/save", OPS, method="POST") == 404
        b.open("/state", {"User-Agent": "a-script"})
        code, data = get(b, "/access", OPS)
        assert (code, data["state"], data["start"]["why"]) == (200, "none", ""), data
        assert [r["setting"] for r in data["start"]["rows"]] == [
            "", "BROKER_MODULE_AGENTS_GROUP=viewers", "BROKER_STREAM_GROUP=readers", "BROKER_ACTIONS_GROUP=ops",
            "AGENTDIR_ANSWER_USERS=robin,kim"]
        assert data["start"]["nameless"] == [{"path": "/state", "agent": "a-script"}]
        assert not os.path.exists(b.rules) and not b.log() and access_people.SEEN.people() == {}, "looking changes nothing"
        for bad in ({"X-Broker-Action": "0"}, {"Sec-Fetch-Site": "cross-site"}, {"X-Broker-Proxy-Secret": "wrong"}):
            assert b.code("/access/start", {**OPS, **bad}, method="POST") == 403, bad
        assert b.code("/access/start", person("staff"), method="POST") == 403
        assert post(b, "/access/start", {"x": 1}, OPS)[0] == 400 and not os.path.exists(b.rules)
        code, answer = post(b, "/access/start", {"terminal": "typists\ud800"}, OPS)
        assert code == 400 and "not UTF-8" in answer["error"] and not os.path.exists(b.rules) and not b.log()
        assert post(b, "/access/start", {"terminal": "typists"}, OPS) == (200, {"ok": True})
        assert stat.S_IMODE(os.stat(b.rules).st_mode) == 0o600
        rules, can = access.parse(on_disk(b)), lambda p, *groups, name="x": access.can(
            access_gate.identity.Viewer("person", name, groups, None), p, rules)
        assert can("broker.roles", name="kim") and not can("broker.roles", "ops")
        assert can("work.see") and can("agents.see") and not can("work.read") and not can("agents.read"), "anyone"
        assert can("agents.read", "viewers") and not can("work.read", "viewers")
        assert can("work.read", "readers") and not can("agents.read", "readers")
        assert can("broker.pause", "ops") and can("work.cancel", "ops") and not can("broker.log", "ops")
        assert can("agents.answer", name="robin") and can("agents.type", "typists")
        assert post(b, "/access/start", {}, OPS)[0] == 409, "there are rules now"
        line = b.log()[0]
        assert (line["who"], line["what"], line["how"]) == ("person:kim", "rules changed", "first rules")
        assert b.code("/state") == 401 and b.code("/state", OPS) == 200
    ok("start: writes what the group settings say, and whoever presses it is admin")


def test_start_is_refused():
    bare = {k: v for k, v in OPS.items() if k not in PROXY}
    with Broker() as b:
        assert b.code("/state", bare) == 200
        code, answer = post(b, "/access/start", {}, OPS)
        assert code == 409 and "not with every page" in answer["error"] and not os.path.exists(b.rules)
        assert get(b, "/access", OPS)[1]["start"]["why"]
        assert b.code("/state", OPS) == 200 and post(b, "/access/start", {}, OPS)[0] == 200, "the proxy sends it now"
    with Broker(BROKER_ACCESS_FILE="off") as b:
        assert b.code("/access", OPS) == b.code("/access/start", OPS, method="POST") == 404
        assert get(b, "/actions", OPS)[1] == {"enabled": True, "allowed": True, "access": False}, "so the page has no Access tab"
    with Broker() as b, patch.dict(os.environ, {"BROKER_ACTIONS_ENABLED": ""}):
        assert b.code("/access", OPS) == 404
    with Broker() as b:
        real = access_page.first_rules
        with patch.object(access_page, "first_rules", lambda *a: (b.save(FILE), real(*a))[1]):
            assert post(b, "/access/start", {}, OPS)[0] == 409, "a file came in between"
        assert json.loads(on_disk(b)) == FILE
    with Broker(BROKER_AUTH_MODE="oidc") as b:
        assert b.code("/access", OPS) == b.code("/access/start", OPS, method="POST") == 401, "no session"
        with patch.object(oidc, "session", lambda headers: ({"user": "kim", "groups": ["ops"]}, 60)):
            assert post(b, "/access/start", {}, {})[0] == 200
    ok("start: refused without the secret on every page, without a session, when off, or over a file")


# ---------------------------------------------------------------- the log and who came by

def test_log():
    with Broker(FILE) as b:
        for n in range(130):
            access_file.LOG.write("person:sam", "action", verb="rerun", target="run %d" % n, result="ok")
        b.code("/access", person("guests", "jo"))
        code, data = get(b, "/access/log")
        assert code == 200 and data["more"] and len(data["rows"]) == access_page.LOG_PAGE
        assert data["rows"][0]["what"] == "refused" and data["rows"][2]["target"] == "run %d" % 129, "newest first"
        older = get(b, "/access/log?before=%r" % data["rows"][-1]["ts"])[1]
        assert not {r.get("target") for r in older["rows"]} & {r.get("target") for r in data["rows"]}
        assert {r["what"] for r in get(b, "/access/log?show=refused")[1]["rows"]} == {"refused"}
        assert {r["what"] for r in get(b, "/access/log?show=access")[1]["rows"]} == {"rules changed"}
        os.replace(access_file.log_path(), access_file.log_path() + ".1")
        with open(access_file.log_path(), "w") as f:
            f.write('{"cut off')
        assert len(get(b, "/access/log?show=action")[1]["rows"]) == access_page.LOG_PAGE, "the older file too"
        assert b.code("/access/log?show=x", ADMIN) == b.code("/access/log?before=x", ADMIN) == 400
        b.save({"version": 1, "roles": [{"id": "reader", "may": ["broker.log"]}], "rules": [KEEPER, {"group": "staff", "role": "reader"}]})
        assert b.code("/access/log", CALLERS["operator"]) == 200 and b.code("/access", CALLERS["operator"]) == 403
    ok("log: newest first, by kind, older ones on demand, and broker.log is a right of its own")


def test_who_came_by():
    with Broker(FILE) as b:
        b.code("/state", person("staff", "robin"))
        with patch.object(access_file, "_write") as write:
            b.code("/state", person("staff", "robin"))
            assert not write.called, "a second visit is not written at once"
            b.code("/state", person("friends", "robin"))
            assert write.called, "other groups are"
        b.code("/state", person("friends", "robin"))
        access_people.SEEN = access_people.Seen()
        assert access_people.viewer_as("person:robin").groups in (("staff", "viewers"), ("friends", "viewers")), "kept"
        seen = access_people.SEEN
        assert seen.new_agents(["atlas"]) == set() and seen.new_agents(["atlas", "maple"]) == {"maple"}
        with patch.object(access_people, "MAX_NAMES", 3):
            for n in range(9):
                seen.note(access_gate.identity.Viewer("person", "p%d" % n, (), None))
            assert len(seen.people()) <= 4
        with open(access_people.path(), "w") as f:
            f.write('{"people": 7}')
        with patch.object(access_people, "SEEN", access_people.Seen()):
            assert b.code("/state", ADMIN) == 200 and access_people.SEEN.people().keys() == {"sam"}, "starts again"
        assert stat.S_IMODE(os.stat(access_people.path()).st_mode) == 0o600
    for bad in ("", "x", "group", "group:", "group: ", "anyone:x", "local", "person:" + "x" * 300):
        assert access_people.viewer_as(bad) is None, bad
    ok("came by: groups and last visit are kept, not written every time, and a broken file starts again")


# ---------------------------------------------------------------- View as

def as_(path, who):
    return path + ("&" if "?" in path else "?") + "as=" + who


def differences(b, look, real, headers, paths):
    """The paths where an admin who looks as somebody gets another answer than they do."""
    out = []
    for path in paths:
        a, z = b.open(as_(path, look), ADMIN)[:2], b.open(path, headers)[:2]
        if (a[0], lists.still(a[1].decode())) != (z[0], lists.still(z[1].decode())):
            out.append((path, a, z))
    return out


def gets(key, sid, number):
    fill = {"run": key, "session": key + "/" + sid[:8], "task": number, "module": "agents/api/agents"}
    return [r.path.replace("{rest}", fill.get(r.on or "run", key)) for r in access.ROUTES
            if r.method == "GET" and r.needs != access.OWN and r.today != "login" and r.name not in ("page", "home")]


def test_view_as_is_what_they_get():
    with lists.Broker() as b:
        for who, headers in (("person:jo", person("elsewhere", "jo")), ("person:lee", person("staff", "lee")),
                             ("person:max", person("lookers", "max")), ("person:new", person("strangers", "new")),
                             ("token:wall", CALLERS["token"])):
            b.code("/state", headers)
            for key in (lists.LIVE, lists.STOPPED, lists.WAITS, lists.PAST, lists.CHAT, KEY):
                wrong = differences(b, who, who, headers, gets(key, lists.OLD_SID, key.split(":")[2]))
                assert not wrong, (who, wrong[0])
        group = {**PROXY, "X-Auth-User": "one", "X-Auth-Groups": "elsewhere"}
        assert not differences(b, "group:elsewhere", None, group, gets(lists.LIVE, lists.OLD_SID, "9401"))
        for path in gets(lists.LIVE, lists.OLD_SID, "9401"):
            if path.partition("?")[0] in ("/access", "/access/log", "/access/file"):
                continue
            body = b.open(as_(path, "group:elsewhere"), ADMIN)[1].decode().lower()
            assert not [s for s in lists.SECRETS if s.lower() in body and s not in path], path
    ok("view as: every GET is byte for byte what a person, a group or a token gets themselves")


def test_a_stream_that_is_late_from_the_start():
    with lists.Broker() as b, patch.object(stream, "max_s", lambda: 0):     # a busy host: its time is over before the first look
        for path in ("/stream/" + KEY, as_("/stream/" + KEY, "token:wall")):
            code, body, _ = b.open(path, ADMIN)
            assert code == 200 and b'data: {"type": "user"}' in body, (path, code, body)
    ok("stream: one whose time is over at once still sends what is there")


def test_view_as_in_the_module():
    with modules.Broker() as b:
        mine = {**modules.LIMITED, "X-Auth-User": "jo"}
        b.code("/state", mine)
        for path in ("/api/agents", "/fleet-index", "/api/agents/%s/details" % modules.HIDDEN_TAIL,
                     "/api/agents/%s/transcript" % modules.HIDDEN_TAIL, "/api/a/%s/x" % modules.HIDDEN_VIEW):
            wrong = differences(b, "person:jo", None, mine, ["/viewer/agents" + path])
            assert not wrong, wrong
        body = b.open(as_("/viewer/agents/api/agents", "person:jo"), ADMIN)[1].decode()
        assert modules.HIDDEN_TAIL not in body and modules.TAIL in body
        sent, real = [], b.module.connection

        def connection(**kw):
            conn = real(**kw)
            request = conn.request
            conn.request = lambda method, path, **kw: sent.append((path, kw["headers"])) or request(method, path, **kw)
            return conn
        with patch.object(b.module, "connection", connection):
            assert b.code(as_("/viewer/agents/api/agents", "group:viewers"), ADMIN) == 401, "no rule for this group"
            b.code(as_("/viewer/agents/api/agents?x=1", "person:jo"), ADMIN)
        assert sent[0][0].endswith("/api/agents?x=1") and sent[0][1]["X-Viewer-User"] == "jo", "the module never sees `as`"
        stream = b.stream(as_("/viewer/agents/api/agents/%s/transcript" % modules.TAIL, "person:jo"), ADMIN)
        assert stream.status == 200
        left = {**modules.FILE, "rules": [r for r in modules.FILE["rules"] if r.get("group") != "elsewhere"]}
        b.save(left)
        assert stream.ended.wait(10), "it ends with their right, not with the admin's"
        stream.close()
    ok("view as: the module gets their rights, and a stream ends when theirs do")


def test_view_as_changes_nothing():
    posts = [r for r in access.ROUTES if r.method == "POST" and r.needs not in (access.OWN, access.UNKNOWN)]
    with Broker(FILE) as b:
        for route in posts:
            path = route.path.replace("{rest}", "agents/api/x")
            for who in ("group:staff", "group:keepers", "x"):
                assert b.code(as_(path, who), ADMIN, method="POST", body={"enabled": True, "subject_key": KEY}) in (400, 403), path
        b.fake.set_drain.assert_not_called()
        assert json.loads(on_disk(b)) == FILE
        for bad in ("x", "group:", "local", "group:a&as=group:b", ""):
            assert b.code(as_("/state", bad), ADMIN) == 400, "never the admin's own page: " + bad
        assert b.code(as_("/dash.html", "person:nobody"), ADMIN) == 200, "the page says that there is nothing"
        assert b.code(as_("/state", "person:nobody"), ADMIN) == 401
        # the parameter does not exist for others
        for name in ("status", "read-only", "operator", "hidden", "token", "local", "nobody"):
            headers = CALLERS[name]
            for path in ("/state", "/actions", "/dash.html", "/runs/" + KEY, "/access"):
                want = b.open(path + "?other=1", headers)[:2]
                assert b.open(path + "?as=group:keepers", headers)[:2] == want, (name, path)
        lines = [e for e in b.log() if e["what"] == "view as"]
        assert [(e["who"], e["target"]) for e in lines] == [("person:sam", "person:nobody")], lines
        b.open(as_("/state", "group:staff"), ADMIN)
        b.open(as_("/actions/settings", "group:staff"), ADMIN)
        assert [e["target"] for e in b.log() if e["what"] == "view as"] == ["person:nobody", "group:staff"]
        assert not [e for e in b.log() if e["what"] == "refused" and "staff" in e["who"]], "nobody tried anything"
        assert "nobody" not in access_people.SEEN.people()
    with Broker() as b:
        assert b.open("/state?as=group:x", OPS)[:2] == b.open("/state", OPS)[:2], "without rules it does not exist either"
    ok("view as: a POST is refused, others don't have it, and the log names the admin and whom they looked as")


def test_the_files_of_the_page():
    with Broker(FILE) as b:
        first = b.open("/web/access.js", ADMIN)
        assert first[0] == 200 and b.open("/web/access.js?try=2", ADMIN)[:2] == first[:2], "the address of a second try"
        assert b.code("/web/access_page.py?try=2", ADMIN) == b.code("/web/made-up.js?x=/web/access.js", ADMIN) == 404
        assert b.code("/web/access.js?try=2", person("strangers")) == 401
    ok("web: a second try has another address and gets the same file, other names stay a 404")


# ---------------------------------------------------------------- the check in the page

RULES_JS = r"""
import {readFileSync} from 'node:fs';
import {PERMS, ALLP, NEEDS, READING, BUILT, fromDoc, toDoc, fmt, allows} from './rules.mjs';
const {sets} = JSON.parse(readFileSync(process.argv[2])), wrong = [], twice = [];
let asked = 0;
for(const {name, file, cases} of sets){
  const doc = fromDoc(file), perms = (id) => (doc.roles.find((r) => r.id === id) || {perms: []}).perms;
  const again = JSON.parse(fmt(toDoc(doc, file)));
  if(JSON.stringify(again.rules) !== JSON.stringify(file.rules)) wrong.push(['not the same file', name]);
  // The same rules, each written anew
  for(const l of Object.values(doc.rules)) for(const r of l) r.was = null;
  twice.push(fmt(toDoc(doc, file)));
  for(const c of cases){
    const {kind, groups = []} = c.who, id = c.who.name, t = c.on;
    if(kind === 'nobody') continue;
    const who = kind === 'person' ? ['p:' + id, ...groups.map((g) => 'g:' + g), 'x:anyone'] : kind === 'token' ? ['t:' + id] : ['x:local'];
    const thing = !t ? null : c.may.startsWith('agents.') ? {name: t.agent, box: t.box} : {kind: t.kind, repo: t.repo};
    const yes = allows(who.flatMap((w) => doc.rules[w] || []), perms, c.may, thing, c.at ? Date.parse(c.at) : undefined) && (kind === 'person' || READING.includes(c.may));
    asked++; if(yes !== c.yes) wrong.push([name, c]);
  }
}
console.log(JSON.stringify({asked, wrong, twice, ALLP, NEEDS, READING, built: Object.fromEntries(BUILT.map((r) => [r.id, r.perms])), areas: PERMS.map((g) => g[1])}));
"""


def test_the_check_in_the_page():
    node = shutil.which("node")
    if not node:
        print("  SKIP  node not found: the check in the page was not run")
        return
    here = os.path.dirname(os.path.abspath(__file__))
    with tempfile.TemporaryDirectory() as d:
        shutil.copy(os.path.join(here, "..", "web", "access-rules.js"), os.path.join(d, "rules.mjs"))
        with open(os.path.join(d, "run.mjs"), "w", encoding="utf-8") as f:
            f.write(RULES_JS)
        vectors = os.path.join(here, "access-vectors.json")
        done = subprocess.run([node, os.path.join(d, "run.mjs"), vectors], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    said = json.loads(done.stdout)
    assert said["asked"] > 50 and not said["wrong"], said["wrong"]
    assert set(said["ALLP"]) == set(access.PERMISSIONS)
    assert said["NEEDS"] == {p: needs for p, needs in access.PERMISSIONS.items() if needs}
    assert set(said["READING"]) == access.READING
    assert {role: set(perms) for role, perms in said["built"].items()} == {r: set(p) for r, p in access.BUILT_IN.items()}
    with open(vectors, encoding="utf-8") as f:
        sets = json.load(f)["sets"]
    plain = lambda rules: sorted(repr(r._replace(source=None)) for r in rules.rules)
    for one, new in zip(sets, said["twice"]):
        assert plain(access.parse(json.dumps(one["file"]))) == plain(access.parse(new)), one["name"]
    ok("the page's own check: %d cases from access-vectors.json, the same names, and a file it writes says the same" % said["asked"])


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    print(f"running {len(tests)} access page self-tests...")
    failures = 0
    for t in tests:
        try:
            t()
        except Exception as e:
            failures += 1
            print(f"  FAIL  {t.__name__}: {type(e).__name__}: {e}")
    print(f"{len(PASS)} passed, {failures} failed")
    sys.exit(1 if failures else 0)

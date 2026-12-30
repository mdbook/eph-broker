#!/usr/bin/env python3
"""access_view.py and places.py self-tests: what somebody with limited rules finds in the broker's answers.

stdlib assert only, same runner shape as test_events.py. The broker is the one from test_access.py with the real lists.
One agent and several runs are hidden from the caller, under names that appear nowhere else.
"""
import json, os, re, shutil, subprocess, sys, tempfile, time
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_access as base
from test_access import CALLERS, FILE, KEEPER, KEY, PASS, SID, ok, text

import access
import app
import dash
import places
import stream
from access import Place
from adapters.cc import CCAdapter
from broker_state import StateError
from fleetctl import boxes
from fleetctl import status as fleet_status

REAL = {name: getattr(dash, name) for name in ("snapshot", "run_status")}
DETAIL, SUMMARY = fleet_status.detail, fleet_status.summary
AGENT, REPO, TITLE, BOX = "zephyrine", "secret-orchard", "Quince harvest", "cellar-box"
LIVE, STOPPED, WAITS, QUEUED, PAST = ("vikunja:task:94%02d" % n for n in range(1, 6))
CHAT, OPEN_CHAT, MAIL = "zulip:%s:12" % AGENT, "zulip:maple:12", "mail:post"
OLD_SID, PAST_SID = "aaaaaaaa-9a4d-4e6f-8b7a-1c2d3e4f5a6b", "bbbbbbbb-9a4d-4e6f-8b7a-1c2d3e4f5a6b"
SECRETS = (AGENT, REPO, TITLE, BOX, LIVE, STOPPED, WAITS, QUEUED, PAST, OLD_SID[:8], PAST_SID[:8])
WHERE = {"agents": {"all": True, "except": [AGENT]}, "work": {"all": True, "except": ["repo:" + REPO]}}
RULES = {**FILE, "rules": [r for r in FILE["rules"] if r.get("group") != "elsewhere"]
         + [{"group": "elsewhere", "role": "operator", "where": WHERE},
            {"group": "crew", "role": "operator", "where": {"agents": WHERE["agents"], "work": "all"}}]}
LIMITED = CALLERS["hidden"]
CREW = base.person("crew")                      # the "staff" of docs/access-design.md: all work, every agent but one


class Broker(base.Broker):
    """`full`: with the hidden agent and the hidden runs. Without it, the same broker as if they never existed."""

    def __init__(self, rules=RULES, full=True, **env):
        super().__init__(rules, **env)
        self.full = full

    def __enter__(self):
        super().__enter__()
        full, now, tmp = self.full, time.time(), self.tmp.name
        some = lambda rows: {k: v for k, v in rows.items() if full or k not in SECRETS + (CHAT,)}
        worker = lambda sid, repo, title: SimpleNamespace(stream_session=sid, repo=repo, title=title, tokens=5)
        fake, coal = self.fake, self.fake.coalescer
        coal.live.clear()
        coal.live.update(some({KEY: {"state": "open_running"}, LIVE: {"state": "open_running", "events": [{"title": TITLE}]},
                               CHAT: {"state": "open_running"}, OPEN_CHAT: {"state": "open_running"}}))
        coal.pending = some({MAIL: {"events": [{"title": "Sort the post"}]}, WAITS: {"events": [{"title": TITLE}]}})
        coal.completed = {}
        coal.pending_held_by = lambda: {MAIL: [k for k in (WAITS, LIVE) if full]}
        coal.stopped_view = lambda: list(some({
            KEY: {"key": KEY, "failed": 3, "reason": "stopped: 3 failed tries", "last": "asked Zephyrine, no answer"
                  if full else None}, STOPPED: {"key": STOPPED, "failed": 3, "reason": "stopped", "last": TITLE}}).values())
        fake.adapter._workers = some({
            KEY: worker(SID, "/srv/checkouts/garden-site", "Ask ZEPHYRINE's opinion" if full else None),
            LIVE: worker(OLD_SID, "/srv/checkouts/" + REPO, TITLE),
            CHAT: worker(None, None, None), OPEN_CHAT: worker(None, None, "Hello")})
        fake.adapter.waiting_reasons = lambda: some({LIVE: "repo_lock"})
        fake.route_stamps = {KEY: "code", LIVE: "code", STOPPED: "code", WAITS: "code", CHAT: "chat", OPEN_CHAT: "chat", MAIL: "chat"}
        fake.places = places.Places()
        for key, repo in ((LIVE, REPO), (STOPPED, REPO), (PAST, REPO), (WAITS, REPO), (KEY, "garden-site")):
            fake.places.note(key, Place("code", repo))
        fake.semaphore = SimpleNamespace(front=WAITS if full else None)
        fake.state = SimpleNamespace(queued=lambda n: [(1, "event", {"event": {"source": "vikunja", "task_id": 9404,
                                                                               "title": TITLE}}, now)] if full else [])
        fake.drain_status = lambda: {"enabled": False, "durable": True, "error": "", "recovery_required": 0, "queued": 7,
                                     "dispatching": False, "live_workers": 1, "recovery_subjects": [STOPPED] if full else []}
        fake.zulip_wake = SimpleNamespace(health=lambda: {"wake_enabled": True, "listeners": {AGENT: "wake"}})
        rows = {"maple": "alive", "birch": "down", **({AGENT: "alive"} if full else {})}
        part = lambda key: SimpleNamespace(loader=SimpleNamespace(error=""), status=lambda: {
            "updated_at": now, key: {n: {"state": s} for n, s in rows.items()}})
        fake.fleet_supervisor, fake.fleet_context, fake.fleet_clear = part("sessions"), part("agents"), None
        self.write("fleet.json", {"generated_at": now, "agents": {
            "maple": {"status": "told %s to wait" % AGENT.title() if full else None, "alive": True},
            "birch": {"status": "sorting seeds", "alive": True},
            **({AGENT: {"status": "picking", "alive": True}} if full else {})}})
        self.write("registry.json", [{"name": n, "cwd": "/srv", "launch_cmd": "agent", "host": h} for n, h in (
            ("maple", "attic-box"), ("birch", "attic-box"), *([(AGENT, BOX)] if full else []))])
        seen = [boxes.Seen("attic-box", {}, now, None, False), *([boxes.Seen(BOX, {}, now, None, True)] if full else [])]
        stream.remember(KEY, SID, title="Water the garden", place=Place("code", "garden-site"))
        stream.finish(KEY, SID, model="opus")
        if full:
            stream.remember(PAST, PAST_SID, title=TITLE, place=Place("code", REPO))
            stream.remember(KEY, OLD_SID, title=TITLE, place=Place("code", REPO))      # the ticket was elsewhere once
        for sid in (OLD_SID, PAST_SID):
            with open(os.path.join(tmp, "a-project", sid + ".jsonl"), "w") as f:
                f.write(json.dumps({"type": "user", "text": TITLE}) + "\n")
        more = [patch.dict(os.environ, {"FLEET_STATUS_PATH": os.path.join(tmp, "fleet.json"), "BROKER_HOST": "attic-box",
                                        "FLEETCTL_REGISTRY_PATH": os.path.join(tmp, "registry.json")}),
                patch("routing_overrides.templates", return_value={"chat": SimpleNamespace(capability="inbox-chat")}),
                patch.object(boxes, "poll", lambda now: seen), patch.object(boxes, "last_seen", lambda: seen),
                patch.object(fleet_status, "detail", DETAIL), patch.object(fleet_status, "summary", SUMMARY),
                *(patch.object(dash, name, real) for name, real in REAL.items())]
        for p in more:
            p.start()
        self.patches += more
        return self

    def write(self, name, value):
        with open(os.path.join(self.tmp.name, name), "w") as f:
            json.dump(value, f)

    def state(self, headers=LIMITED):
        code, body, _ = self.open("/state", headers)
        assert code == 200, body
        return json.loads(body)


def keys(rows):
    return [row["key"] for row in rows]


def walk(b, key, sid, number, headers=LIMITED):
    """{line of the table: (code, body)} for every GET, with the given names in the paths."""
    fill = {"run": key, "session": key + "/" + sid[:8], "task": number, "module": "agents/api/agents"}
    out = {}
    for route in access.ROUTES:
        if route.method == "GET":
            path = route.path.replace("{rest}", fill.get(route.on or "run", key))
            code, body, sent = b.open(path, headers)
            out[route.path] = code, body.decode(), str({k: v for k, v in sent.items() if k not in ("Date", "Content-Length")})
    return out


def still(answer):
    """An answer without the ages and times, which differ between two brokers."""
    return re.sub(r"\d+\.\d+", "0.0", answer)


def test_no_trace_of_what_is_hidden():
    with Broker(full=False) as b:
        without = walk(b, KEY, SID, "9001")
    with Broker() as b:
        found = walk(b, KEY, SID, "9001")
        for path, answer in found.items():
            for secret in SECRETS:
                assert secret.lower() not in "".join(map(str, answer)).lower(), (path, secret)
        differ = {path for path in found if still(str(found[path][:2])) != still(str(without[path][:2]))}
        assert not differ, [(p, found[p][1], without[p][1]) for p in differ]
        everything = walk(b, KEY, SID, "9001", CALLERS["admin"])
        for secret in set(SECRETS) - {REPO}:         # no answer has the repo of a run
            assert secret in str(everything), "the test has to have something to find: " + secret
    ok("walk: every GET answers as if the hidden agent and the hidden runs did not exist")


def test_a_hidden_name_answers_like_a_made_up_one():
    with Broker() as b:
        for key, sid in ((LIVE, OLD_SID), (STOPPED, OLD_SID), (WAITS, OLD_SID), (PAST, PAST_SID), (KEY, OLD_SID), (CHAT, OLD_SID)):
            other = "vikunja:task:9777" if key.startswith("vikunja") else "zulip:%s:12" % ("q" * len(AGENT))
            made_up = "cccccccc" + sid[8:]
            real, fake = (walk(b, k, s, k.split(":")[2]) for k, s in ((key, sid), (other, made_up)))
            for path in real if key != KEY else ("/history/{rest}",):
                a, z = (tuple(re.sub("%s|%s" % (re.escape(k), re.escape(s[:8])), "NAME", still(str(part))) for part in answer)
                        for answer, k, s in ((real[path], key, sid), (fake[path], other, made_up)))
                assert a == z, (key, path, a, z)
        for path in ("/runs/", "/stream/"):
            assert b.code(path + OPEN_CHAT, LIMITED) == (200 if path == "/runs/" else 404), "a chat with an agent they see"
            assert b.code(path + CHAT, CALLERS["admin"]) == (200 if path == "/runs/" else 404)
        assert b.code("/history/%s/%s" % (KEY, SID[:8]), LIMITED) == 200, "goes by the session's own repo"
        assert b.code("/history/%s/%s" % (PAST, PAST_SID[:8]), CALLERS["operator"]) == 200
    ok("walk: a hidden name and a made-up name give equal answers on every GET and stream")


def registry_with_bots(b):
    """The hidden agent's bot is mail-bot, that of the agent everybody sees is post-bot."""
    row = {"cwd": "/srv", "launch_cmd": "agent"}
    b.write("registry.json", [{**row, "name": AGENT, "host": BOX, "bot_env": "/etc/site/.mail-bot-env", "bus_name": "quill"},
                              {**row, "name": "maple", "host": "attic-box", "bot_env": "/etc/site/.post-bot-env"},
                              {**row, "name": "birch", "host": "attic-box"}])


def test_a_chat_goes_by_every_name_of_its_agent():
    with Broker() as b:
        registry_with_bots(b)
        for handle, seen in ((AGENT, False), (AGENT + "-bot", False), (AGENT.title() + "-Bot", False), ("mail-bot", False),
                             ("mail", False), ("quill", False), ("quill-bot", False), ("sparrow-bot", False), ("", False),
                             ("maple", True), ("maple-bot", True), ("post-bot", True), ("birch-bot", True)):
            key = "zulip:%s:12" % handle
            b.fake.coalescer.live[key] = {"state": "open_running"}
            b.fake.adapter._workers[key] = SimpleNamespace(stream_session=None, repo=None, title=None, tokens=1)
            b.fake.route_stamps[key] = "chat"
            for who in (CREW, LIMITED):
                s = b.state(who)
                assert (key in keys(s["live"]), key in keys(s["workers"])) == (seen, seen), (key, who)
                assert b.code("/runs/" + key, who) == (200 if seen else 404), (key, who)
                code = b.code("/actions/cancel", who, method="POST", body={"subject_key": key})
                assert code == (200 if seen else 409), (key, who)
            assert key in keys(b.state(CALLERS["operator"])["live"]), "somebody who sees every agent sees every chat"
        b.fake.coalescer.live["zulip:unknown"] = {"state": "open_running"}
        assert "zulip:unknown" not in keys(b.state(CREW)["live"])
        b.write("registry.json", [{"name": n, "cwd": "/srv", "launch_cmd": "agent", "host": "attic-box",
                                   "bot_env": "/etc/site/.shared-bot-env"} for n in ("maple", AGENT)])
        assert b.code("/runs/zulip:maple-bot:12", CREW) == 200
        b.fake.coalescer.live["zulip:shared-bot:12"] = {"state": "open_running"}
        assert b.code("/runs/zulip:shared-bot:12", CREW) == 404, "a bot of two agents takes the right on both"
    ok("chats: seen by the bot's handle, the name and the bus name; an unknown handle takes every agent")


def test_no_trace_of_a_chat_for_somebody_who_sees_all_work():
    for handle in (AGENT + "-bot", "mail-bot", "sparrow-bot"):
        key = "zulip:%s:12" % handle
        with Broker() as b:
            registry_with_bots(b)
            coal = b.fake.coalescer
            subjects, held, rows = [STOPPED], [LIVE], []
            b.fake.drain_status = lambda: {"enabled": False, "error": "", "recovery_required": 0, "dispatching": False,
                                           "live_workers": 1, "recovery_subjects": list(subjects)}
            coal.pending_held_by = lambda: {MAIL: list(held)}
            b.fake.state = SimpleNamespace(queued=lambda n: list(rows))
            b.fake.semaphore.front = None
            before = walk(b, KEY, SID, "9001", CREW)
            coal.live[key] = {"state": "open_running", "events": [{"title": "Hello"}]}
            b.fake.adapter._workers[key] = SimpleNamespace(stream_session=PAST_SID, repo=None, title="Hello", tokens=1)
            b.fake.route_stamps[key] = "chat"
            b.fake.semaphore.front = key
            subjects.append(key), held.append(key)
            rows.append((1, "event", {"event": {"source": "zulip", "bot": handle, "sender_id": 12}}, time.time()))
            stream.remember(key, PAST_SID, title="Hello", place=Place("chat", ""))
            after = walk(b, KEY, SID, "9001", CREW)
            differ = [path for path in after if still(str(after[path])) != still(str(before[path]))]
            assert not differ, (key, [(p, before[p], after[p]) for p in differ])
            s = b.state(CALLERS["admin"])
            assert s["next_subject"] == key and all(key in keys(s[name]) for name in ("live", "workers", "queue", "history"))
            assert key in s["drain"]["recovery_subjects"] and key in s["pending"][0]["held_by"], "there is something to find"
            other = "zulip:%s-bot:12" % ("q" * (len(handle) - 4))
            real, fake = (walk(b, k, sid, "12", CREW) for k, sid in ((key, PAST_SID), (other, "cccccccc" + PAST_SID[8:])))
            for path in real:
                a, z = (still(str(answer[path])).replace(k, "KEY") for answer, k in ((real, key), (fake, other)))
                assert a == z, (key, path, a, z)
    ok("walk: a hidden chat leaves no trace for somebody who sees all work, whatever its bot is called")


def test_recovery_names_no_hidden_chat():
    key = "zulip:%s-bot:12" % AGENT
    drain = {"enabled": True, "error": "", "recovery_required": 2, "dispatching": False, "live_workers": 1, "queued": 7,
             "recovery_subjects": [STOPPED, key]}
    both = {"group": "crew", "role": "pauses"}
    with Broker({**RULES, "roles": RULES["roles"] + [{"id": "pauses", "may": ["broker.pause"]}],
                 "rules": RULES["rules"] + [both]}) as b:
        b.fake.drain_status = lambda: dict(drain)
        b.fake.set_drain.return_value = dict(drain)
        b.fake.reconcile_recovery = lambda *a, **kw: (200, {"ok": True, "subject_key": KEY, "decision": "retry",
                                                            "outcome": "re-queued", **drain})

        def answers(who):
            post = lambda verb, body: json.loads(b.open("/actions/" + verb, who, method="POST", body=body)[1])
            return {"state": b.state(who)["drain"], "health": json.loads(b.open("/health", who)[1])["drain"],
                    "drain": post("drain", {"enabled": True})["drain"],
                    "reconcile": post("reconcile", {"subject_key": KEY, "decision": "retry"})}
        for name, found in answers(CREW).items():
            assert found["recovery_subjects"] == [STOPPED] and found["recovery_required"] == 1, (name, found)
            assert found["queued"] == 7 and AGENT not in str(found), (name, found)
        assert list(answers(CREW)["state"]["recovery_may"]) == [STOPPED]
        for name, found in answers(CALLERS["admin"]).items():
            assert found["recovery_subjects"] == [STOPPED, key] and found["recovery_required"] == 2, (name, found)
        drain.update(recovery_required=1, recovery_subjects=[key])
        mine, everything = (b.open("/health", who) for who in (CREW, CALLERS["admin"]))
        assert mine[0] == everything[0] == 503 and json.loads(mine[1])["ok"] is json.loads(everything[1])["ok"] is False
        assert json.loads(mine[1])["drain"]["recovery_required"] == 0, "the verdict still counts what they can't see"
        for held_by, shown in ((LIVE, True), (LIVE + ", " + key, False)):
            held = app.C.HELD_BEHIND + held_by + ") on this subject (no double-spawn)"
            b.fake.ops_rerun.side_effect = lambda *a, **kw: (409, {"ok": False, "error": held})
            error = json.loads(b.open("/actions/rerun", CREW, method="POST", body={"task_id": 9001})[1])["error"]
            assert error == (held if shown else app.C.NO_DOUBLE_SPAWN)
    with Broker(None) as b:
        b.fake.drain_status = lambda: dict(drain)
        assert json.loads(b.open("/health", {})[1])["drain"] == b.state({})["drain"] == drain, "nothing changes without rules"
    ok("recovery: a hidden chat is in none of the four answers and not in their counts; the health verdict knows it")


def test_names_at_a_cut():
    """The filter reads a text before it is cut for the page, so neither half a name nor one after the cut slips through."""
    with Broker() as b:
        registry_with_bots(b)
        fleet = lambda status: b.write("fleet.json", {"generated_at": time.time(), "agents": {
            "maple": {"status": status, "alive": True}}})
        worker, live = b.fake.adapter._workers[KEY], b.fake.coalescer.live[KEY]
        shown = lambda who: (lambda s: (s["workers"][0]["title"], s["live"][0]["title"], s["fleet"]["agents"][0]["status"],
                                        s["fleet"]["agents"][0]["ledger"]))(b.state(who))
        for word in (AGENT, "mail-bot"):
            for before in (195, 296, 400):
                long = "x" * (before - 1) + " " + word + " and more"
                worker.title, live["events"] = long, [{"title": long}]
                fleet(long)
                with patch.dict(dash._fleet_cache, {"key": None}):
                    assert shown(CREW) == (None,) * 4, (word, before)
                    assert shown(CALLERS["admin"]) == (long[:200], long[:300], long[:200], long[:200])
        for end, there in ((" zeph", False), (" z", False), (" azeph", True), (" plum", True)):
            title = "y" * (200 - len(end)) + end        # cut when it was stored, so the rest is gone
            stream.remember(KEY, OLD_SID, title=title + "yrine", place=Place("code", "garden-site"))
            assert (b.state(CREW)["history"][0]["title"] == title) is there, end
        worker.title = "Ask the mail-bot"
        assert b.state(CREW)["workers"][0]["title"] is None, "the bot's name is a name of the agent"
    ok("free text: read before it is cut; a stored text that ends in the start of a name is left out too")


def test_lists_and_counts():
    with Broker() as b:
        s, everything = b.state(), b.state(CALLERS["admin"])
        assert keys(s["live"]) == keys(s["workers"]) == [KEY, OPEN_CHAT] and s["concurrency"]["in_use"] == 2
        assert keys(s["pending"]) == [MAIL] and s["pending"][0]["held_by"] == [] and s["next_subject"] is None
        assert keys(s["stopped"]) == [KEY] and s["queue"] == [] and s["drain"] == {"enabled": False} and "counters" not in s
        assert s["history_total"] == len(s["history"]) and {h["session"] for h in s["history"]} == {SID[:8]}
        assert [a["name"] for a in s["fleet"]["agents"]] == ["maple", "birch"]
        assert [x["host"] for x in s["fleet"]["boxes"]] == ["attic-box"]
        assert len(everything["live"]) == 4 and everything["next_subject"] == WAITS and everything["drain"]["queued"] == 7
        assert everything["pending"][0]["held_by"] == [WAITS, LIVE] and len(everything["fleet"]["boxes"]) == 2
        with patch.object(dash, "HISTORY_PAGE", 1):
            assert {h["session"] for h in b.state()["history"]} == {SID[:8]}, "filtered before the page is cut"
        fleet = json.loads(b.open("/fleetctl/status", LIMITED)[1])
        assert list(fleet["agents"]) == ["birch", "maple"]
        assert fleet["supervise"]["states"] == fleet["context"]["states"] == {"down": 1, "alive": 1}
        assert json.loads(b.open("/fleetctl/status", CALLERS["admin"])[1])["supervise"]["states"]["alive"] == 2
        b.save(text(None, KEEPER, {"group": "elsewhere", "role": "read-only", "where": {"work": "all"}}))
        health = json.loads(b.open("/health", LIMITED)[1])
        assert "drain" in health and "zulip" not in health, "the listeners are named after agents"
        assert b.state()["fleet"]["agents"] == [] and "counters" in b.state()
        b.save(text(None, KEEPER, {"group": "elsewhere", "role": "read-only", "where": {"agents": ["box:" + BOX]}}))
        assert [a["name"] for a in b.state()["fleet"]["agents"]] == [AGENT] and b.state()["live"] == []
        with patch.object(dash, "_live_view", side_effect=RuntimeError(TITLE)):
            code, body, _ = b.open("/state", LIMITED)
            assert code == 500 and TITLE.encode() not in body
    ok("lists: rows, counts, pages, boxes and state counts only know what the caller sees")


def test_free_text():
    with Broker() as b:
        s = b.state()
        assert s["workers"][0]["title"] is None and s["stopped"][0]["last"] is None
        agents = {a["name"]: a for a in s["fleet"]["agents"]}
        assert agents["maple"]["status"] is agents["maple"]["ledger"] is None, "the name as a whole word, in any case"
        assert agents["birch"]["status"] == "sorting seeds"
        b.fake.adapter._workers[OPEN_CHAT].title = "zephyrines are nice"
        assert b.state()["workers"][1]["title"] == "zephyrines are nice", "a part of another word is no name"
        run = json.loads(b.open("/runs/" + KEY, LIMITED)[1])
        assert run["worker"]["title"] is None and run["status"] == "running"
        assert b.state(CALLERS["operator"])["workers"][0]["title"] == "Ask ZEPHYRINE's opinion"
        b.write("registry.json", [])
        b.save(text(None, KEEPER, {"group": "elsewhere", "role": "read-only", "where": {**WHERE, "agents": ["maple"]}}))
        for title in (run["worker"]["title"], b.state()["workers"][0]["title"],
                      json.loads(b.open("/runs/" + KEY, LIMITED)[1])["worker"]["title"]):
            assert title is None, "an agent that only the fleet status has"
        b.save(RULES)
        b.write("registry.json", "half a file")
        s = b.state()
        assert keys(s["workers"]) == [KEY] and s["workers"][0]["title"] is None, "nobody knows the names now: no text, no chats"
        assert b.state(CALLERS["operator"])["workers"][0]["title"] == "Ask ZEPHYRINE's opinion"
    ok("free text: gone when it names a hidden agent, and while the names are not known")


def test_may():
    acting = {"work.cancel", "work.message", "work.rerun", "work.front", "work.model"}
    with Broker() as b:
        s = b.state()
        for name in ("live", "pending", "workers", "stopped", "history"):
            assert s[name] and all(set(row["may"]) == acting | {"work.see", "work.read"} for row in s[name]), name
        assert s["fleet"]["agents"][0]["may"] == ["agents.compact", "agents.message", "agents.read", "agents.see", "agents.stop"]
        assert b.state(CALLERS["status"])["live"][0]["may"] == ["work.see"]
        assert b.state(CALLERS["admin"])["drain"]["recovery_may"] == {STOPPED: sorted(access.WORK_PERMISSIONS)}
        for group, permission in (("elsewhere", "work.cancel"), ("lookers", "work.cancel")):
            may = permission in b.state(base.person(group))["live"][0]["may"]
            code = b.code("/actions/cancel", base.person(group), method="POST", body={"subject_key": KEY})
            assert may == (code == 200), "a button is there exactly when the action is allowed"
        with patch.dict(os.environ, {"BROKER_ACTIONS_ENABLED": ""}):
            assert b.state()["live"][0]["may"] == ["work.read", "work.see"]
            assert b.state()["fleet"]["agents"][0]["may"] == ["agents.read", "agents.see"]
        status = json.loads(b.open("/viewer-status", CALLERS["admin"])[1])
        assert "last_error" in status["agents"]
        assert json.loads(b.open("/viewer-status", CALLERS["operator"])[1]) == {"agents": {"state": "up"}}
        assert json.loads(b.open("/viewer-status", LIMITED)[1]) == {}
    with Broker(None) as b:
        assert '"may"' not in b.open("/state", {})[1].decode() and "recovery_may" not in b.state({})["drain"]
    ok("may: what each row allows, the same as the action says; no such key without rules")


def test_answers_of_actions():
    drain = {"enabled": True, "queued": 7, "recovery_subjects": [STOPPED]}
    post = lambda b, verb, body, who=LIMITED: json.loads(b.open("/actions/" + verb, who, method="POST", body=body)[1])
    with Broker() as b:
        b.fake.reconcile_recovery = lambda *a, **kw: (200, {"ok": True, "subject_key": KEY, "decision": "retry",
                                                            "outcome": "re-armed", **drain})
        assert post(b, "reconcile", {"subject_key": KEY, "decision": "retry"}) == {
            "ok": True, "subject_key": KEY, "decision": "retry", "outcome": "re-armed"}
        held = app.C.HELD_BEHIND + LIVE + ") on this subject (no double-spawn)"
        for answer, want in (((202, {"ok": True, "queue_id": 41}), {"ok": True}),
                             ((409, {"ok": False, "error": held}), {"ok": False, "error": app.C.NO_DOUBLE_SPAWN})):
            b.fake.ops_rerun.side_effect = lambda *a, answer=answer, **kw: answer
            assert post(b, "rerun", {"task_id": 9001}) == want
            assert post(b, "rerun", {"task_id": 9001}, CALLERS["admin"]) == answer[1]
        pauses = {"id": "pauses", "may": ["broker.pause"]}
        b.save(text({"version": 1, "roles": [pauses]}, KEEPER, {"group": "elsewhere", "role": "pauses"}))
        b.fake.set_drain.return_value = drain
        assert post(b, "drain", {"enabled": True}) == {"ok": True, "drain": {"enabled": True}}
    ok("actions: an answer names and counts no work that the caller can't see")


# ---------------------------------------------------------------- places

def test_places():
    saved = {}
    store = SimpleNamespace(get=lambda k, d: json.loads(saved.get(k, "null")) or d,
                            put=lambda k, v: saved.update({k: json.dumps(v)}))
    known = places.Places(store)
    known.note("a", places.place("Code/quick", "/srv/checkouts/garden-site/"))
    known.note("b", places.place("inbox", ""))
    known.note("c", places.place("code", None))
    assert [places.Places(store).get(k) for k in "abcd"] == [("code", "garden-site"), ("inbox", ""), ("code", None), None]
    known.forget("a")
    assert places.Places(store).get("a") is None
    with patch.object(places, "KEEP", 2):
        known.note("d", Place("code", "x"))
        assert known.get("b") is None and known.get("d")
    store.put = lambda k, v: (_ for _ in ()).throw(StateError("full"))
    with patch.object(places.log, "error") as error:
        known.note("e", Place("code", "x"))
        assert known.get("e") and error.called, "a run never fails over this"
    saved["run_places"] = '["x", {"key": 1}, {"key": "k", "kind": 3, "repo": []}]'
    assert places.Places(store).get("k") == (None, None)
    ok("places: kept over a restart, forgotten when a new run starts, bounded, and never in the way")


def test_place_of_a_subject():
    with Broker() as b:
        place = lambda key: app.access_gate.place_of(b.fake, key)
        assert place(PAST) == ("code", REPO) and place(KEY) == ("code", "garden-site")
        assert place(WAITS) == ("code", None), "its ticket may name another repo by now"
        b.fake.adapter._workers.clear()
        assert place(KEY) == ("code", "garden-site"), "before the worker is there and after it is gone"
        b.fake.route_stamps[KEY] = "docs"
        assert place(KEY) == ("docs", None), "the last run was of another kind"
        b.fake.places.forget(PAST)
        assert place(PAST) == (None, None)
        assert keys(b.state()["live"]) == [OPEN_CHAT] and b.state()["concurrency"]["in_use"] == 0
    ok("places: the live run's, else the last one's; unknown while a run waits")


def test_a_run_records_its_place():
    class Stop(Exception):
        pass

    class Trees:
        base_repo = "/srv/checkouts/plain"

        def make(self, key, **kw):
            raise Stop()

        def remove(self, key):
            pass

    for route, want in (({"from_config": True, "repo": "/srv/checkouts/docs-site"}, ("docs", "docs-site")),
                        ({"from_config": False, "repo": "/x"}, ("docs", "plain"))):
        row = SimpleNamespace(domain="docs", row_key="docs/quick", capability="read", read_only=True, model=None,
                              adapter="cc", backend="", **route)
        a = CCAdapter(router=SimpleNamespace(route=lambda key, brief: row), worktree_mgr=Trees(), prompt_loader=None,
                      envelope_parser=None, ticket_fetcher=lambda tid: "**id:** 9334\n**done:** false\n", alert_ops=lambda m: None)
        a.places = places.Places()
        a.places.note(KEY, Place("code", "old"))
        with patch.object(a, "_run_worker"):
            a.spawn(KEY, {"task_id": 9001})
            a._threads[KEY].join(5)
        assert a.places.get(KEY) is None, "a new run starts without the old place"
        a._run_worker(KEY, {"task_id": 9001, "n_events": 1}, "run-1")
        assert a.places.get(KEY) == want, a.places.get(KEY)
    with tempfile.TemporaryDirectory() as tmp, patch.object(stream, "_hist", None), \
            patch.object(stream, "HISTORY_PATH", os.path.join(tmp, "history.jsonl")):
        stream.remember(KEY, SID, now=5, title="x", place=Place("code", "garden-site"))
        stream.remember(KEY, OLD_SID, now=6, place=Place("inbox", ""))
        stream.remember(PAST, PAST_SID, now=7)
        stream._hist = None                     # as after a restart
        assert [p for _, p in stream.placed_history()] == [(None, None), ("inbox", ""), ("code", "garden-site")]
        assert stream.past_place(KEY, SID[:8]) == ("code", "garden-site") and stream.past_place(KEY, "00000000") == (None, None)
        assert stream.history()[2] == {"key": KEY, "session": SID[:8], "ts": 5, "title": "x"}, "/state says nothing new"
    ok("places: noted when a run starts, and with its session in the history file")


# ---------------------------------------------------------------- the page

def test_page():
    page = dash.PAGE
    assert "/auth/logout" not in page and dash.module_page([]) is page
    for modules in ([], [{"name": "agents", "label": "Agents"}]):
        assert dash.module_page(modules, sign_out=True).count('class="lnk signout" href="/auth/logout">') == 1
    for permission in ("work.cancel", "work.rerun", "work.message", "work.front", "work.model"):
        assert "'%s'" % permission in page, permission
    for permission in ("broker.pause", "broker.settings"):
        assert "allowedHere('%s')" % permission in page
    explain = page[page.index("async function explainClose("):]
    assert explain.index("signed out: reload") < explain.index("previous session unavailable"), "said for old sessions too"
    node = shutil.which("node")
    if node:
        helpers = page[page.index("let brokerMay = null;"):page.index("function drainHead(")]
        script = "let can = true;\n" + helpers + explain[:explain.index("// ---- actions:")] + r"""
const assert = require('node:assert/strict');
assert(allowed({}, 'work.cancel') && allowedHere('broker.pause'), 'without rules can alone decides');
brokerMay = ['broker.pause'];
assert(allowed({may: ['work.cancel']}, 'work.cancel') && !allowed({may: []}, 'work.cancel') && !allowed(undefined, 'work.cancel'));
assert(allowedHere('broker.pause') && !allowedHere('broker.settings'));
can = false; assert(!allowed({may: ['work.cancel']}, 'work.cancel'));
let said, selected = 'k', selectedPast = null, es = null, lastState = null, answer;
const svStatus = t => { said = t; }, fetch = async () => answer;
(async () => {
  for(const past of [null, 'abc12345']){
    selectedPast = past; answer = {ok: false, status: 401};
    await explainClose('k', past); assert.match(said, /^signed out/);
  }
  answer = {ok: true, status: 200, json: async () => ({status: 404})};
  await explainClose('k', 'abc12345'); assert.equal(said, 'previous session unavailable');
  selectedPast = null; await explainClose('k', null); assert.equal(said, 'worker ended');
})().catch(e => { console.error(e); process.exit(1); });
"""
        r = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=20)
        assert r.returncode == 0, r.stderr
    ok("page: buttons follow `may`, a signed-out page says so, and a sign-out link in login mode")


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    print(f"running {len(tests)} access list self-tests...")
    failures = 0
    for t in tests:
        try:
            t()
        except Exception as e:
            failures += 1
            print(f"  FAIL  {t.__name__}: {type(e).__name__}: {e}")
    print(f"{len(PASS)} passed, {failures} failed")
    sys.exit(1 if failures else 0)

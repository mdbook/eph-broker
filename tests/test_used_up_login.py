"""A used-up login makes new runs wait for its reset, not fail. The broker, its queue and its journal are the real ones,
only the turn of the model is made up. No login, tracker or model is asked."""
import json
import os
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_drain import C, DrainTests, app, event, needs_mail_and_chat_rows, ticket
import adapters.cc as cc
import models
import ticket_check
from adapters import codex
from envelope import EnvelopeParser

LIMIT = "You've hit your usage limit."


class Bench:
    """Without the tests of DrainTests, which a subclass would run again. A broker whose workers really go through the adapter. `down` says which login refuses, and with what words."""

    tearDown, restart = DrainTests.tearDown, DrainTests.restart

    def setUp(self):
        DrainTests.setUp(self)
        self.down, self.started, self.alerts, self.said, self.hold = {}, [], [], [], {}
        for p in (patch.object(cc, "FLEET_USAGE_FILE", ""), patch.object(models, "_codex", {}),
                  patch.object(cc, "USAGE_CAP_FALLBACK_ENABLED", False), patch.object(cc, "USAGE_CAP_FALLBACK_CHAIN", ""),
                  patch.object(app.routing, "resolve_model", return_value="claude-sonnet-5")):
            p.start()
            self.patchers.append(p)

    def turn(self, worker, route, system, prompt, resume, **kw):
        login = cc.CCAdapter._login_of(route if kw.get("backend_override") is None
                                       else app.routing.replace(route, backend=kw["backend_override"]))
        self.started.append((worker.key, route.backend or "claude", prompt))
        worker.process_started, worker.last_backend = True, route.backend
        if login in self.down:
            worker.last_output = json.dumps({"type": "result", "is_error": True, "result": self.down[login],
                                             "usage": {"input_tokens": self.down.get("tokens", 0)}})
            return None
        if worker.key in self.hold:
            self.hold[worker.key].wait(20)
        worker.last_output, worker.done = "{}", True
        return {"status": "done", "summary": "<p>ok</p>", "wake": []}

    def broker(self):
        b = DrainTests.broker(self)
        a = b.adapter
        del a.spawn                                          # the real one again
        a._ticket_fetcher = lambda tid: ticket("eph").replace("9610", str(tid))
        a._alert_ops = lambda text, subject=None: self.alerts.append(text) or True
        a.worktree_mgr = SimpleNamespace(make=lambda *x, **kw: self.tmp.name, remove=lambda *x: None, base_repo="/srv/git/sample",
                                         publish_mr=lambda *x, **kw: None, save_patch=lambda *x: None)
        a.prompt_loader = SimpleNamespace(load=lambda *x: "SYSTEM")
        a._one_turn, a.envelope_parser, a.cmd_poll_s = self.turn, EnvelopeParser(), 0.02
        a._tracker_comment = lambda ref, text, run_id=None: self.said.append((ref, text)) or True
        a._comment_poster = lambda tid, text, run_id: self.said.append((tid, text)) or True
        a._api_overload_sleep = lambda s: None
        return b

    def settle(self, b, n=3):
        """Ticks until nothing is on its way any more."""
        for _ in range(n):
            b.tick()
            for key, t in list(b.adapter._threads.items()):
                end = time.time() + 20
                while key in self.hold and key.rsplit(":", 1)[1] not in self.keys() and time.time() < end:
                    time.sleep(0.02)
                while key not in self.hold and t.is_alive() and time.time() < end:
                    if (b.coalescer.live.get(key) or {}).get("state") == "open_idle":
                        worker = b.adapter._workers.get(key)     # None: it ended since the line above
                        if worker:
                            worker.done = True       # nobody writes a follow-up here, so it need not wait for one
                    t.join(0.02)

    def past(self, b):
        """The time every waiting ticket waits for is over."""
        with b.coalescer.lock:
            for p in b.coalescer.pending.values():
                p["spawn_at"] = time.time() - 1
            b.coalescer._checkpoint()

    def keys(self):
        return [key.rsplit(":", 1)[1] for key, _, _ in self.started]


class UsedUpLoginTests(Bench, unittest.TestCase):

    def test_new_runs_wait_for_the_reset_and_none_of_them_fails(self):
        self.down["claude"] = "You've hit your limit. Try again in 3 hours 5 minutes."
        b = self.broker()
        for tid in (9001, 9002, 9003):
            b.ingest(event(tid))
        self.settle(b, 6)
        waiting = b.coalescer.pending
        assert sorted(waiting) == ["vikunja:task:%d" % t for t in (9001, 9002, 9003)] and not b.coalescer.live
        assert all(p["waits_for"] == "claude" and p["wait_known"] for p in waiting.values())
        assert all(abs(p["spawn_at"] - time.time() - 3 * 3600 - 300 - models.RESET_MARGIN_S) < 30 for p in waiting.values())
        assert 1 <= len(self.started) <= 3, "whichever of them is refused first"
        assert not b.coalescer.tries and not b.coalescer.completed and not self.said, "nothing failed, nothing was said on a ticket"
        assert len(self.alerts) == 1 and "Claude login is used up" in self.alerts[0], self.alerts
        n = len(self.started)
        b.ingest(event(9004))                                # known to be used up: no process is started to find it out again
        self.settle(b, 4)
        assert len(self.started) == n and b.coalescer.pending["vikunja:task:9004"]["waits_for"] == "claude"
        assert b.coalescer.pending["vikunja:task:9004"]["spawn_at"] == waiting["vikunja:task:9001"]["spawn_at"]
        # the wait survives a restart, with its time, and then all of them run once
        until = b.coalescer.login_waits()
        b = self.restart(b)
        assert b.coalescer.login_waits() == until
        self.settle(b)
        assert len(self.started) == n
        self.started.clear(), self.down.clear()
        self.past(b)
        self.settle(b, 6)
        assert sorted(self.keys()) == ["9001", "9002", "9003", "9004"] and not b.coalescer.pending
        assert not b.coalescer.tries and set(b.coalescer.completed) == {"vikunja:task:%d" % t for t in range(9001, 9005)}

    def test_without_a_time_it_tries_again_at_growing_intervals(self):
        self.down["claude"] = LIMIT
        b = self.broker()
        b.ingest(event(9011))
        seen = []
        for _ in range(6):
            self.settle(b)
            p = b.coalescer.pending["vikunja:task:9011"]
            assert not p["wait_known"]
            seen.append(round((p["spawn_at"] - time.time()) / 60))
            self.past(b)
        assert seen == [5, 15, 30, 60, 60, 60], seen
        assert len(self.started) == 6 and len(self.alerts) == 1 and not b.coalescer.tries, "far over WORKER_TRY_LIMIT, and no failed run"
        self.down.clear()
        self.settle(b)
        assert "vikunja:task:9011" in b.coalescer.completed and not b.coalescer.tries

    def test_a_ticket_that_joins_a_guessed_time_makes_it_no_known_one(self):
        self.down["claude"] = LIMIT
        b = self.broker()
        first, second = "vikunja:task:9015", "vikunja:task:9016"
        b.ingest(event(9015))
        for _ in range(2):
            self.settle(b)
            self.past(b)
        self.settle(b)                                       # refused three times: 5, 15, now 30 minutes
        until, n = b.coalescer.pending[first]["spawn_at"], len(self.started)
        b.ingest(event(9016))
        self.settle(b)
        assert len(self.started) == n, "it joins without a try of its own"
        for key in (first, second):
            p = b.coalescer.pending[key]
            assert (p["wait_known"], p["wait_tries"], p["spawn_at"]) == (False, 3, until), (key, p)
        self.past(b)
        self.settle(b)
        assert [round((p["spawn_at"] - time.time()) / 60) for p in b.coalescer.pending.values()] == [60, 60]
        assert not any(p["wait_known"] for p in b.coalescer.pending.values())

    def test_the_next_interval_does_not_depend_on_who_is_refused_first(self):
        c = C.Coalescer(completed_path="")
        old, new = "vikunja:task:9018", "vikunja:task:9019"
        with c.lock:
            for key, more in ((old, {"wait_tries": 3, "wait_since": 1}), (new, {})):
                c.live[key] = {"state": "open_running", "events": [event(int(key[-4:]))], "fwd_buffer": [], "forwards": 0, **more}
        assert c.wait_for_login(new, "claude") == "first" and c.wait_for_login(old, "claude") == "again"
        assert c.pending[old]["wait_tries"] == 3 and c.pending[old]["spawn_at"] == c.pending[new]["spawn_at"]

    def test_everybody_who_writes_hears_once_that_it_waits(self):
        """Also when a ticket waits for the same login already."""
        needs_mail_and_chat_rows()
        self.down["claude"] = LIMIT
        b = self.broker()
        b.ingest(event(9025))
        self.settle(b)
        said, route = [], b.adapter.router.route
        b.adapter.router.route = lambda key, brief: route("vikunja:task:9025", {"task_id": 9025})      # a row without a mail account
        b.adapter._chat_reply = lambda bot, sender, text, run_id: said.append((sender, text))
        for sender in ("97", "98"):
            b.ingest({"source": "zulip", "event_name": "zulip.dm", "bot": "test-chat", "sender_id": sender, "msg_id": "1",
                      "content": "hi", "doer": "zulip:" + sender}, internal=True)
        self.settle(b)
        for _ in range(2):                                   # tried again and refused again: the same wait
            self.past(b)
            self.settle(b)
        assert len([k for k in b.coalescer.pending if k.startswith("zulip:")]) == 2, b.coalescer.pending
        assert sorted(said) == [("97", cc.CHAT_WAIT_REPLY), ("98", cc.CHAT_WAIT_REPLY)], said
        assert len(self.alerts) == 1, "ops hear it once per login"

    def test_a_ticket_that_waits_holds_up_nobody(self):
        """FIFO, the strict order: the queue goes on behind it, and a run on another login starts."""
        self.down["claude"] = LIMIT
        table = {"c": {"via": "claude", "model": "claude-sonnet-5"}, "x": {"via": "codex", "model": "gpt-test"}}
        b = self.broker()
        b.ingest(event(9021))
        self.settle(b)
        assert "vikunja:task:9021" in b.coalescer.pending
        with patch.object(models, "table", lambda: table), patch.object(cc.routing, "resolve_model", lambda *a, **k: "x"):
            route = b.adapter.router.route
            b.adapter.router.route = lambda key, brief: app.routing.replace(route(key, brief), backend="x", model="gpt-test", adapter="codex")
            b.ingest(event(9022))
            with patch.object(b.adapter, "recheck_logins"):
                self.settle(b)
        assert self.started[-1][:2] == ("vikunja:task:9022", "x") and "vikunja:task:9022" in b.coalescer.completed
        assert b.coalescer.pending["vikunja:task:9021"]["waits_for"] == "claude"

    def test_a_fallback_goes_on_and_turning_one_on_ends_the_wait(self):
        table = {"c": {"via": "claude", "model": "claude-sonnet-5"}, "x": {"via": "codex", "model": "gpt-test"}}
        with patch.object(models, "table", lambda: table), patch.object(models, "not_ready", lambda n: ""), \
                patch.object(codex, "codex_model", lambda n: ("gpt-test", "")):
            self.down.update(claude=LIMIT, codex="You've hit your usage limit. Try again in 20 minutes.")
            b = self.broker()
            with patch.object(cc, "USAGE_CAP_FALLBACK_ENABLED", True), patch.object(cc, "USAGE_CAP_FALLBACK_CHAIN", "x"):
                b.ingest(event(9031))
                self.settle(b)
                p = b.coalescer.pending["vikunja:task:9031"]
                assert [m for _, m, _ in self.started] == ["c", "x"] and p["waits_for"] == "codex", "the one that is back first"
                assert not self.said and not b.coalescer.tries
            self.started.clear()
            del self.down["codex"]
            b2 = self.restart(b)
            self.settle(b2)
            assert self.started[0][1] == "c", "without the fallback it is another choice of models, so it looks once more"
            n = len(self.started)
            self.settle(b2)
            assert len(self.started) == n, "and only once"
            with patch.object(cc, "USAGE_CAP_FALLBACK_ENABLED", True), patch.object(cc, "USAGE_CAP_FALLBACK_CHAIN", "x"):
                self.settle(b2)
            assert self.started[-1][1] == "x" and "vikunja:task:9031" in b2.coalescer.completed

    def test_check_a_ticket_says_what_a_real_start_does(self):
        table = {"c": {"via": "claude", "model": "claude-sonnet-5"}, "x": {"via": "codex", "model": "gpt-test"}}
        everybody = SimpleNamespace(rules=None, can=lambda *a, **k: True)
        check = lambda b, tid: ticket_check.check(b, {"ticket": str(tid)}, everybody)[1]
        b = self.broker()
        for words, known in (("You've hit your limit. Try again in 3 hours.", True), (LIMIT, False)):
            with self.subTest(known=known), patch.object(models, "table", lambda: table), patch.object(models, "not_ready", lambda n: ""), \
                    patch.object(codex, "codex_model", lambda n: ("gpt-test", "")):
                first, second = (9034, 9035) if known else (9036, 9037)
                self.down["claude"] = words
                assert check(b, second)["stop"] == "", "nobody knows yet that it is used up"
                b.ingest(event(first))
                self.settle(b)
                before = json.dumps(b.coalescer.pending, sort_keys=True, default=str)
                said, n = check(b, second), len(self.started)
                assert (said["stop"], said["detail"], said["known"]) == ("login", "claude", known), said
                assert before == json.dumps(b.coalescer.pending, sort_keys=True, default=str) and not b.coalescer.live, "it only asks"
                with patch.object(cc, "USAGE_CAP_FALLBACK_ENABLED", True), patch.object(cc, "USAGE_CAP_FALLBACK_CHAIN", "x"):
                    assert check(b, second)["stop"] == "", "a fallback model on another login takes it"
                b.ingest(event(second))
                self.settle(b)
                p = b.coalescer.pending["vikunja:task:%d" % second]
                assert (p["waits_for"], round(p["spawn_at"]), bool(p["wait_known"])) == (said["detail"], said["until"], known)
                assert len(self.started) == n, "it waits without a try, as the check said"
                b.coalescer.pending.clear()

    def test_a_run_that_was_cut_off_in_the_middle_does_not_wait(self):
        """It has worked already, so it ends the way it always did, and counts as a try."""
        self.down.update(claude=LIMIT, tokens=5000)
        b = self.broker()
        b.ingest(event(9041))
        self.settle(b)
        assert "vikunja:task:9041" not in b.coalescer.pending and b.coalescer.tries["vikunja:task:9041"]["failed"] == 1

    def test_empty_delays_keep_the_old_behaviour(self):
        self.down["claude"] = LIMIT
        with patch.object(C, "USAGE_CAP_RETRY_DELAYS_S", ()):
            b = self.broker()
            b.ingest(event(9051))
            self.settle(b)
        assert not b.coalescer.pending and b.coalescer.tries["vikunja:task:9051"]["failed"] == 1
        assert len(self.started) == 2, "the run and its re-prompt"

    def test_an_ordinary_error_is_no_used_up_login(self):
        self.down["claude"] = "API Error: 400 bad request, the ticket says hit your head"
        b = self.broker()
        b.ingest(event(9052))
        self.settle(b)
        assert not b.coalescer.pending and b.coalescer.tries["vikunja:task:9052"]["failed"] == 1

    def test_what_the_first_turn_took_out_of_the_queues_comes_back(self):
        self.down["claude"] = LIMIT
        b = self.broker()
        b.adapter.queue_comment_respawn("vikunja:task:9061", "<p>made-up comment</p>", "kim")
        b.adapter.queue_model_choice("vikunja:task:9061", "opus")
        b.ingest(event(9061))
        self.settle(b)
        assert "made-up comment" in self.started[-1][2]
        b = self.restart(b)
        b.adapter.queue_comment_respawn("vikunja:task:9061", "<p>a later one</p>", "kim")
        self.down.clear()
        self.past(b)
        self.settle(b)
        prompt = self.started[-1][2]
        assert prompt.index("made-up comment") < prompt.index("a later one") and b.state.get("comment_respawn") == {}
        assert len(self.started) == 2 and "vikunja:task:9061" in b.coalescer.completed

    def test_a_hold_ends_the_wait(self):
        self.down["claude"] = LIMIT
        b = self.broker()
        b.ingest(event(9071))
        self.settle(b)
        assert b.coalescer.pending
        b.ingest(event(9071, labels=["blocked"]))
        self.settle(b)
        assert not b.coalescer.pending and len(self.started) == 1

    def test_without_a_journal_the_wait_is_in_pending_json(self):
        path = os.path.join(self.tmp.name, "completed.json")
        c = C.Coalescer(completed_path=path)
        until = time.time() + 5 * 86400
        with c.lock:
            c.pending = {"vikunja:task:9081": {"events": [event(9081)], "armed_at": time.time() - 9 * 3600, "spawn_at": until,
                                               "waits_for": "codex", "wait_known": True, "wait_tries": 0, "wait_since": 1},
                         "vikunja:task:9082": {"events": [event(9082)], "armed_at": time.time() - 9 * 3600, "spawn_at": 0}}
            c._save_pending()
        c = C.Coalescer(completed_path=path)
        assert list(c.pending) == ["vikunja:task:9081"], "only the one that waits outlives PENDING_MAX_AGE"
        assert c.login_waits() == {"codex": until}


class ResetTimeTests(unittest.TestCase):

    def test_the_words_of_a_refusal(self):
        now = 1767262200.0                                   # Thu Jan 1 2026, 10:10 UTC
        with patch.object(models.time, "time", return_value=now), patch.object(cc, "FLEET_USAGE_FILE", ""), \
                patch.object(models, "_codex", {}):
            for text, hours in (("You've hit your limit · resets 3pm (UTC)", 4 + 50 / 60), ("limit reached|%d" % (now + 7200), 2),
                                ("You've hit your weekly limit · resets Jan 3, 9:10am (UTC)", 47), ("5-hour limit reached ∙ resets Fri 10am (UTC)", 23 + 50 / 60),
                                ("hit your usage limit, try again in 1 day 2 hours 30 minutes", 26.5), ("try again at Jan 2nd, 2026 10:10 AM (UTC)", 24),
                                ("You've hit your limit · resets 10:05am (UTC)", None), ("resets Feb 30, 1pm (UTC)", None), ("resets 3pm (Moon/Base)", None),
                                ("limit reached|9999999999", None), (LIMIT, None)):
                got = models.resets_at("codex", json.dumps({"error": text}))
                want = hours and now + hours * 3600 + models.RESET_MARGIN_S
                assert got == want or got and want and abs(got - want) < 1, (text, got and (got - now) / 3600, hours)
            models.note_codex({"primary": {"used_percent": 100, "window_minutes": 300, "resets_at": now + 600},
                               "secondary": {"used_percent": 100, "window_minutes": 10080, "resets_at": now + 9000}})
            assert models.resets_at("codex", json.dumps({"error": LIMIT})) == now + 9060, "both limits have to reset"

    def test_the_usage_file_knows_the_claude_login(self):
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".json") as f, patch.object(cc, "FLEET_USAGE_FILE", f.name):
            until = time.time() + 7200
            json.dump({"five_hour_pct": 100, "seven_day_pct": 40, "five_hour_resets_at": until,
                       "seven_day_resets_at": until + 9999}, f)
            f.flush()
            assert abs(models.resets_at("claude", json.dumps({"error": LIMIT})) - until - 60) < 2


if __name__ == "__main__":
    unittest.main()

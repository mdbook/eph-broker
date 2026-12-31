#!/usr/bin/env python3
""""Check a ticket" on the Settings page: it agrees with a real start, it starts and changes nothing, it names the first thing
that stops a ticket, and it tells nobody about work that they may not see.

stdlib assert, same runner shape as test_settings.py. The tracker, the worktrees and every message are stand-ins."""
import contextlib, json, os, pathlib, sys, tempfile, types
from unittest.mock import patch

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
os.environ["BROKER_SITE_ENV"] = str(HERE / "fixtures/site.test.conf")
os.environ["BROKER_CONFIG"] = str(HERE / "fixtures/broker.test.json")
os.environ["BROKER_PROVENANCE_PATH"] = str(HERE / "fixtures/provenance.test.json")
os.environ["ROUTES_PATH"] = "/nonexistent/eph-test/routes.json"
import site_env  # noqa: F401

import access
import coalescer
import label_row  # noqa: F401
import prompts
import repo_catalog
import repo_infer
import routing
import settings_lists
import test_environment
import ticket_check
from adapters import cc
from adapters.cc import CCAdapter

CODE = "code"
REPO, OTHER = "/srv/git/sample-app", "/srv/git/nobody-knows"
CODE_ROW = next(entry[2] for entry in routing.PROFILES if entry[2].row_key == "code")


class Cut(Exception):
    pass


class Worktrees:
    base_repo = None

    def __init__(self):
        self.cuts = []

    def make(self, key, **more):
        self.cuts.append(more.get("base_repo"))
        raise Cut("this far and no further")

    def __getattr__(self, name):
        return lambda *a, **k: None


class Signed:
    """Every instruction is signed, except the ones in `unsigned`."""

    def __init__(self, unsigned=()):
        self.unsigned = unsigned

    def load(self, name, domain=None):
        if "%s/%s" % (domain, name) in self.unsigned:
            raise prompts.PromptNotApproved("not signed")
        return "You work."


def rendered(number, one):
    text = "**id:** %s\n**title:** %s\n**description:** %s\n**done:** %s\n" % (
        number, one["title"], one.get("text", ""), str(one.get("done", False)).lower())
    if one.get("who"):
        text += "**assignees:** " + json.dumps([{"username": one["who"]}], indent=1) + "\n"
    text += "**labels:** " + json.dumps([{"title": t} for t in one.get("labels", [])], indent=1) + "\n"
    return text + "**created_by:** " + json.dumps({"username": "kim"}, indent=1) + "\n"


class Broker:
    """What the check reads of a broker. `told` has every message, label and comment that anything sent."""

    def __init__(self, tickets, unsigned=()):
        self.tickets, self.told, self.cuts = tickets, [], Worktrees()
        self.router = routing.Router(stamps={})
        def tell(what):
            return lambda *a, **k: self.told.append((what,) + a) or True
        self.adapter = CCAdapter(
            router=self.router, worktree_mgr=self.cuts, prompt_loader=Signed(unsigned), envelope_parser=None,
            alert_ops=lambda msg, subject=None: self.told.append(("alert", msg)), comment_poster=tell("comment"),
            label_poster=tell("label"), emit_event=tell("event"), ticket_fetch_sleep=lambda s: None,
            ticket_fetcher=lambda n: rendered(n, tickets[str(n)]) if str(n) in tickets else None)
        self.coalescer = coalescer.Coalescer()

    def check(self, ticket, rules=None, may=None):
        asked = types.SimpleNamespace(rules=rules, can=may or (lambda permission, **thing: True))
        code, out = ticket_check.check(self, {"ticket": ticket}, asked)
        assert code == 200, out
        return out

    def start(self, number):
        """A real start with the real adapter. True when it got to the worktree."""
        key, one = "vikunja:task:%s" % number, self.tickets[str(number)]
        row = self.router.signal_row(key, {"source": "vikunja", "assignees": [one["who"]] if one.get("who") else [],
                                           "labels": one.get("labels", [])})
        if row is None:
            return False
        self.router.stamps[key] = row
        before = len(self.cuts.cuts)
        self.adapter._run_worker(key, {"source": "vikunja", "event_names": ["task.updated"], "task_id": int(number)}, "run-1")
        self.router.stamps.clear()
        return len(self.cuts.cuts) > before


@contextlib.contextmanager
def around(**env):
    """One repo in the list, no test set-up and no git."""
    with patch.dict(os.environ, {"REPO_INFER_ENABLED": "0", "REPO_INFER_SHADOW": "0", **env}), \
            patch.object(routing, "CODE_REPO_ALLOWLIST", frozenset({REPO})), \
            patch.object(cc, "resolve_default_branch", lambda repo, usual: usual), \
            patch.object(test_environment, "prepare", lambda repo, runner, env: (runner, None)):
        yield


def tickets_for(who):
    return {
        "9001": {"title": "Works", "text": "repo:" + REPO, **who},
        "9002": {"title": "No repo", "text": "Please fix it.", **who},
        "9003": {"title": "A repo that is not in the list", "text": "repo:" + OTHER, **who},
        "9004": {"title": "Not an allowed branch", "text": "repo:" + REPO + "\nbase: ../x", **who},
        "9005": {"title": "Not a branch of ours", "text": "repo:" + REPO + "\ncontinue-mr: main", **who},
        "9006": {"title": "Done", "text": "repo:" + REPO, "done": True, **who},
        "9007": {"title": "On hold", "text": "repo:" + REPO, **who, "labels": who.get("labels", []) + ["Blocked"]},
        "9008": {"title": "Nobody's", "text": "repo:" + REPO},
        "9009": {"title": "A model nobody has", "text": "repo:" + REPO, **who, "labels": who.get("labels", []) + ["model:made-up"]},
        "9010": {"title": "By its short name", "text": "repo:sample-app", **who},
    }


def someone():
    """What starts Code changes in the settings of the tests."""
    return {"labels": [routing.CODE_ROW_LABEL]}


def test_it_agrees_with_a_real_start():
    """Each ticket goes through both. The check says that it starts exactly when the real adapter gets to the worktree."""
    tickets = tickets_for(someone())
    expected = {"9001": "", "9002": "norepo", "9003": "repo", "9004": "other", "9005": "other", "9006": "done", "9007": "held",
                "9008": "nokind", "9009": "other", "9010": ""}
    with around():
        broker = Broker(tickets)
        said = {n: broker.check(n)["stop"] for n in tickets}
        assert said == expected, said
        assert broker.told == [] and broker.cuts.cuts == [], "the check told somebody"
        real = {n: broker.start(n) for n in tickets}
        assert real == {n: not stop for n, stop in expected.items()}, real
        works = broker.check("9001")
        assert (works["kind"], works["repo"]) == (CODE, REPO) and works["model"], works
        assert "made-up" in broker.check("9009")["detail"]
        # a change of the rules changes both
        with patch.object(routing, "CODE_REPO_ALLOWLIST", frozenset({OTHER})):
            assert broker.check("9001")["stop"] == "repo" and broker.check("9003")["stop"] == ""
            assert not broker.start("9001") and broker.start("9003")


def test_it_starts_and_changes_nothing():
    who = someone()
    with around(), tempfile.TemporaryDirectory() as folder:
        broker = Broker(tickets_for(who))
        a, q = broker.adapter, broker.coalescer
        a._model_choice = {"vikunja:task:9001": "opus"}
        a._comment_respawn_queue = {"vikunja:task:9001": ["<p>more</p>"]}
        a._repo_rerun = {"vikunja:task:9002": "x"}
        a._repo_parked = {"vikunja:task:9002": CODE}
        broker.router.stamps = {"vikunja:task:9002": CODE}
        state = lambda: json.dumps([a._model_choice, a._comment_respawn_queue, a._repo_rerun, a._repo_parked, a._workers,
                                    sorted(a._unstarted), broker.router.stamps, q.pending, q.live, sorted(q.completed), q.tries],
                                   default=str)
        before, files = state(), sorted(os.listdir(folder))
        with patch.object(repo_catalog, "ensure_clone", side_effect=AssertionError("cloned")), \
                patch.object(test_environment, "prepare", side_effect=AssertionError("prepared the tests")), \
                patch.object(repo_infer, "shadow_async", side_effect=AssertionError("asked a model")), \
                patch.object(test_environment, "empty_dir", side_effect=AssertionError("made a folder")), \
                patch.object(cc.subprocess, "Popen", side_effect=AssertionError("started a program")), \
                patch.dict(os.environ, {"REPO_INFER_SHADOW": "1"}):
            for n in broker.tickets:
                broker.check(n)
        assert state() == before and sorted(os.listdir(folder)) == files
        assert broker.told == [] and broker.cuts.cuts == []


def test_it_names_what_the_queue_waits_for():
    ref = "vikunja:task:9001"
    with around():
        broker = Broker(tickets_for(someone()))
        q = broker.coalescer
        assert broker.check("9001")["stop"] == ""
        assert broker.check("#" + "9001")["ticket"]["id"] == broker.check("https://tickets.example.com/tasks/9001")["ticket"]["id"] == "9001"
        q.live[ref] = {"state": "open_running"}
        assert broker.check("9001")["stop"] == "live"
        q.live.clear()
        q.completed[ref] = 1
        assert broker.check("9001")["stop"] == "finished"
        with patch.dict(os.environ, {"WORKER_TRY_LIMIT": "2"}):
            q.tries[ref] = {"failed": 2}
            out = broker.check("9001")
            assert (out["stop"], out["detail"]) == ("tries", "2") and q.try_stopped(ref)
            q.tries[ref] = {"failed": 1}
            q.completed.clear()
            assert broker.check("9001")["stop"] == ""
        with patch.object(coalescer, "row_paused", lambda row: row == CODE):
            assert broker.check("9001")["stop"] == "paused"
        with patch.object(coalescer, "row_unsigned", lambda row: "code/change-proposer"):
            out = broker.check("9001")
            assert (out["stop"], out["detail"]) == ("unsigned", "code/change-proposer")
        for state, stop in (({"draining": True}, "draining"), ({}, "")):
            q.state_store = types.SimpleNamespace(error=None, get=lambda name, usual=None, state=state: state.get(name, usual))
            assert q.held_up() == stop and broker.check("9001")["stop"] == stop
        # the last gate is the loader of a real start
        unsigned = "%s/%s" % (CODE_ROW.domain, CODE_ROW.prompt_class)
        late = Broker(tickets_for(someone()), unsigned=(unsigned,)).check("9001")
        assert (late["stop"], late["detail"]) == ("unsigned", unsigned)


def test_a_row_that_fetches_its_folder_needs_its_signature_too():
    """The check of such a row ends before its fetch or clone. Unsigned instructions are named all the same."""
    made = []
    row = types.SimpleNamespace(domain="docs", prompt_class="writer", capability="write")
    for unsigned, stop in (((), ""), (("docs/writer",), "unsigned")):
        run = ticket_check.Rehearsal(Broker({}, unsigned=unsigned).adapter, "docs", types.SimpleNamespace(ref="vikunja:task:9001"))
        try:
            run._reached("place", row)
        except ticket_check._Over as over:
            made.append((over.stop, over.detail))
        assert made[-1] == (stop, "docs/writer" if stop else ""), made
    assert len(made) == 2


def test_a_repo_that_the_broker_finds_by_itself():
    """With REPO_INFER_ENABLED the ladder of a real start decides, and only the clone at its end is left out."""
    one = repo_catalog.Repo(path="team/map", name="map")
    pick = lambda **more: repo_infer.Decision("pick", one, "name", "it names the map", **more)
    unsure = repo_infer.Decision("ask", None, "ask", "nothing fits")
    catalog = types.SimpleNamespace(all=[one], deny_globs=[], same_name=lambda ref: [], resolve_ref=lambda ref: None,
                                    names_listed=lambda ref: False, local_path=lambda repo: "/srv/clones/map")
    tickets = {"9001": {"title": "Fix the map", "text": "It is upside down.", **someone()},
               "9002": {"title": "Fix it", "text": "repo:team/none", **someone()}}
    with around(REPO_INFER_ENABLED="1"), patch.object(repo_catalog, "get_catalog", lambda: catalog), \
            patch.object(repo_catalog, "has_push_cred", lambda repo: True), patch.object(repo_catalog, "path_allowed", lambda path: True), \
            patch.object(repo_catalog, "ensure_clone", side_effect=AssertionError("cloned")):
        broker = Broker(tickets)
        with patch.object(repo_infer, "infer", lambda *a, **k: pick()):
            out = broker.check("9001")
            assert (out["stop"], out["repo"]) == ("", "/srv/clones/map"), out
        with patch.object(repo_infer, "infer", lambda *a, **k: unsure):
            assert broker.check("9001")["stop"] == "norepo"
        out = broker.check("9002")
        assert (out["stop"], out["detail"]) == ("repo", "team/none"), out
        with patch.object(repo_catalog, "get_catalog", side_effect=repo_catalog.CatalogUnavailable("no answer")):
            out = broker.check("9001")
            assert out["stop"] == "other" and "catalog is unavailable" in out["detail"], out


def test_a_repo_that_is_never_touched():
    one = types.SimpleNamespace(path="home/diary", short="diary", local="/srv/git/diary")
    catalog = types.SimpleNamespace(all=[one], deny_globs=["home/*"])
    tickets = {"9001": {"title": "Look", "text": "repo:/srv/git/diary", **someone()}}
    with around(), patch.object(repo_catalog, "get_catalog", lambda: catalog):
        out = Broker(tickets).check("9001")
        assert (out["stop"], out["detail"], out["repo"]) == ("deny", "home/*", "home/diary")


def test_it_tells_nobody_about_work_they_may_not_see():
    """A ticket out of reach has the same answer as one that isn't there, whatever stops it, and there is no list to look in."""
    tickets = tickets_for(someone())
    def reach(*names):
        rule = access.Reach(False, frozenset(names))
        return lambda permission, work=None, **thing: permission == "work.see" and access._work_in(rule, work)
    with around(), patch.object(settings_lists, "_tracker", side_effect=AssertionError("asked for the list")):
        broker = Broker(tickets)
        nothing = broker.check("9999", rules=[1], may=reach("repo:another"))
        assert nothing["ticket"] is None and nothing["limited"] is True
        for n in tickets:
            assert broker.check(n, rules=[1], may=reach("repo:another")) == nothing, n
        # with the repo in reach: the ones that name it, and nothing about the others
        seen = {n for n in tickets if broker.check(n, rules=[1], may=reach("repo:sample-app"))["ticket"]}
        assert {"9001", "9010"} <= seen and not {"9002", "9003", "9008"} & seen, seen
        assert broker.check("words", rules=[1], may=reach("repo:sample-app"))["list"] == []


def test_the_list_to_pick_from():
    found = [{"id": 9001, "title": "Open", "labels": [{"title": "eph:code"}]}, {"id": 9002, "title": "Closed", "done": True}]
    asked = []
    def tracker(path, most, **query):
        asked.append((path, query.get("s")))
        if path == "tasks":
            raise settings_lists.NoList("Vikunja answered with HTTP 404")
        return found
    broker = Broker({})
    with patch.object(settings_lists, "_tracker", tracker):
        assert broker.check("the map")["list"] == [{"id": "9001", "title": "Open", "labels": ["eph:code"]}]
        assert asked == [("tasks", "the map"), ("tasks/all", "the map")]
    with patch.dict(os.environ, {"VIKUNJA_URL": ""}):
        assert "VIKUNJA_URL" in broker.check("")["why"]
    code, out = ticket_check.check(broker, {"ticket": 7}, None)
    assert code == 400 and "ticket" in out["error"]


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_") and callable(test):
            test()
            print("  PASS ", name)

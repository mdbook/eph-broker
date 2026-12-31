#!/usr/bin/env python3
"""The lists that the Settings page offers: each comes on its own, and none has a secret in it."""
import contextlib, io, json, os, pathlib, subprocess, sys, tempfile, urllib.error, urllib.parse
from unittest.mock import patch

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
FIXTURES = REPO / "tests/fixtures"
os.environ["BROKER_SITE_ENV"] = str(FIXTURES / "site.test.conf")      # before the imports below read the site's own files
os.environ["BROKER_CONFIG"] = str(FIXTURES / "broker.test.json")
os.environ["BROKER_PROVENANCE_PATH"] = str(FIXTURES / "provenance.test.json")
import access
import repo_catalog
import routing
import settings_lists as lists
import stream

HOST = "git.example.com"


def ask(names, **query):
    code, out = lists.answer("/actions/setup-lists?" + urllib.parse.urlencode({"lists": names, **query}))
    assert code == 200 and out["ok"], out
    return out["lists"]


def make(folder, files, origin):
    git = lambda *args: subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True)
    folder.mkdir()
    git("init", "-q")
    git("remote", "add", "origin", origin)
    for name, text in files.items():
        (folder / name).parent.mkdir(exist_ok=True)
        (folder / name).write_text(text)
    git("add", "-A")


class GitLab:
    """What GitLab answers, by path. A number is a failure with that HTTP code."""

    def __init__(self, answers):
        self.answers, self.asked = answers, []

    def __call__(self, request, timeout=None):
        path = urllib.parse.unquote(urllib.parse.urlsplit(request.full_url).path)[len("/api/v4/"):]
        self.asked.append(path)
        found = self.answers.get(path, 404)
        if isinstance(found, int):
            raise urllib.error.HTTPError(request.full_url, found, "no", {}, None)
        return contextlib.closing(io.BytesIO(json.dumps(found).encode()))


@contextlib.contextmanager
def world(answers=None, catalog=None):
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        make(root / "garden-site", {"package.json": '{"scripts": {"test": "x"}}', ".gitlab-ci.yml": "", "deploy/a.sh": "",
                                    "deploy/b.sh": ""}, "https://kim:hunter2hunter2@%s/%s.git" % (HOST, "home/garden-site"))
        make(root / "tool-shed", {"run-tests.sh": "", "deploy/c.sh": ""}, "git@%s:lab/tool-shed.git" % HOST)
        gitlab = GitLab(answers or {})
        with patch.object(routing, "CODE_REPO_ALLOWLIST", {str(root / "garden-site"), str(root / "tool-shed")}), \
                patch.object(routing, "GENERAL_REPO_ALLOWLIST", {str(root / "garden-site")}), \
                patch.object(routing, "ISSUE_REPO_MAP", {}), patch.object(stream, "HISTORY_PATH", ""), \
                patch.object(repo_catalog, "GITLAB_API", "https://%s/api/v4" % HOST), \
                patch.object(repo_catalog, "GITLAB_HOST", HOST), patch.object(repo_catalog, "_OVERRIDE", catalog), \
                patch.object(repo_catalog, "CATALOG_NS", ""), patch.object(repo_catalog, "_read_cache", lambda *a: None), \
                patch.dict(repo_catalog._MEM, {"cat": None, "at": 0.0, "stale": False}), patch.object(stream, "_hist", None), \
                patch.object(repo_catalog, "CRED_FILE", "/nonexistent"), \
                patch.object(lists.urllib.request, "urlopen", gitlab), \
                patch.dict(os.environ, {repo_catalog.GITLAB_TOKEN_ENV: "glpat-made-up-token", "GENERAL_REPO": ""}):
            yield root, gitlab


def test_repos_and_when_a_worker_last_ran():
    with world() as (root, _):
        found = {r["path"]: r for r in ask("repos")["repos"]["items"]}
        site, shed = found["home/garden-site"], found["lab/tool-shed"]
        assert (site["tests"], site["pipeline"], site["here"], site["named"]) == ("npm", True, True, True), site
        assert (shed["tests"], shed["found"], shed["pipeline"]) == ("repo-test", "its own ./run-tests.sh", False), shed
        assert site["used"] is None and "hunter2" not in json.dumps(found)
        sid = "00000000-0000-4000-8000-00000000000%d"
        for n, (at, repo) in enumerate(((100, "garden-site"), (300, "garden-site"), (200, "tool-shed"), (400, ""))):
            stream.remember("vikunja:task:%d" % (9000 + n), sid % n, now=at, place=access.Place("code", repo))
        used = {r["path"]: r["used"] for r in ask("repos")["repos"]["items"]}
        assert used == {"home/garden-site": 300, "lab/tool-shed": 200}, "the newest run counts, one without a repo doesn't"
        # two folders with the same last name: the history can't tell them apart, so neither gets the time of the other
        (root / "lab").mkdir()
        make(root / "lab" / "garden-site", {}, "git@%s:lab/garden-site.git" % HOST)
        with patch.object(routing, "GENERAL_REPO_ALLOWLIST", {str(root / "lab" / "garden-site")}):
            got = {r["path"]: (r["used"], r.get("unsure", False)) for r in ask("repos")["repos"]["items"]}
            assert got == {"home/garden-site": (None, True), "lab/garden-site": (None, True), "lab/tool-shed": (200, False)}, got
        away = repo_catalog.Catalog([repo_catalog.Repo("lab/garden-site", "garden-site", local=str(root / "lab" / "garden-site")),
                                     repo_catalog.Repo("away/tool-shed", "tool-shed")], tier_b=[], deny=[])
        with patch.object(repo_catalog, "_OVERRIDE", away):
            got = {r["path"]: (r["used"], r.get("unsure", False)) for r in ask("repos")["repos"]["items"]}
            assert got == {"home/garden-site": (None, True), "lab/garden-site": (None, True), "lab/tool-shed": (200, False),
                           "away/tool-shed": (None, False)}, "one without a folder was never used here"
    # with a listing: what it adds to a repo in the settings, and those that are only on GitLab
    listed = repo_catalog.Catalog([repo_catalog.Repo("home/garden-site", "garden-site", desc="Plants", default_branch="trunk"),
                                   repo_catalog.Repo("home/recipes", "recipes"),
                                   repo_catalog.Repo("home/secret-diary", "secret-diary")], tier_b=[], deny=["*diary"])
    with world(catalog=listed):
        found = {r["path"]: r for r in ask("repos")["repos"]["items"]}
        assert set(found) == {"home/garden-site", "lab/tool-shed", "home/recipes"}, "a denied repo is not offered"
        assert (found["home/garden-site"]["branch"], found["home/garden-site"]["about"]) == ("trunk", "Plants")
        assert not found["home/recipes"]["named"] and not found["home/recipes"]["here"]


def test_one_list_that_fails_does_not_take_the_others():
    with world({"user": {"username": "eph-bot"}, "namespaces": 500}) as (root, _):
        got = ask("account,groups,hosts,repos")
        assert got["account"] == {"items": [{"name": "eph-bot"}]} and got["groups"] == {"error": "GitLab answered with HTTP 500"}
        assert got["hosts"]["items"] == [{"name": HOST}] and len(got["repos"]["items"]) == 2
        with patch.object(lists, "named_folders", side_effect=RuntimeError("glpat-made-up-token")):
            got = ask("files,account", pattern="deploy/*")
            assert "RuntimeError" in got["files"]["error"] and got["account"]["items"] and "glpat" not in json.dumps(got)
        with patch.dict(os.environ, {repo_catalog.GITLAB_TOKEN_ENV: ""}):
            assert "is not set on the host" in ask("account")["account"]["error"]
        with patch.object(repo_catalog, "GITLAB_API", ""):
            assert "not connected" in ask("groups")["groups"]["error"]
    assert lists.answer("/actions/setup-lists?lists=nobody")[0] == 400
    assert lists.answer("/actions/setup-lists") == (200, {"ok": True, "lists": {}})


def test_branches_files_folder_and_groups():
    far = {"projects/%s/repository/branches" % "home/recipes":[{"name": "main"}, {"name": "next"}],
           "namespaces": [{"full_path": "home", "kind": "group"}, {"full_path": "kim", "kind": "user"}]}
    with world(far) as (root, gitlab):
        assert ask("branches", repo="home/recipes")["branches"]["items"] == [{"name": "main"}, {"name": "next"}]
        shed = str(root / "tool-shed")
        subprocess.run(["git", "-C", shed, "-c", "user.name=x", "-c", "user.email=x@example.com", "commit", "-qm", "x"], check=True)
        subprocess.run(["git", "-C", shed, "update-ref", "refs/remotes/origin/trunk", "HEAD"], check=True)
        before = len(gitlab.asked)
        assert ask("branches", repo="lab/tool-shed")["branches"]["items"] == [{"name": "trunk"}] and len(gitlab.asked) == before
        assert "name a repo" in ask("branches")["branches"]["error"]
        assert [g["name"] for g in ask("groups")["groups"]["items"]] == ["home", "kim"]
        got = ask("files", pattern="deploy/*")["files"]["items"]
        assert [(f["repo"], f["count"]) for f in got] == [("garden-site", 2), ("tool-shed", 1)] and got[1]["first"] == ["deploy/c.sh"]
        assert ask("files", pattern="nothing*")["files"]["items"] == [] and ask("files")["files"]["error"]
        one, = ask("folder", folder=shed)["folder"]["items"]
        assert (one["here"], one["path"], one["tests"]) == (True, "lab/tool-shed", "repo-test")
        none, = ask("folder", folder=str(root / "none"))["folder"]["items"]
        assert not none["here"] and ask("folder", folder="etc")["folder"]["error"]


def test_secrets_are_names_that_are_set():
    with world(), patch.dict(os.environ, {"DEN_LOCAL_TOKEN": "a-value-nobody-sees", "ATTIC_API_KEY": "", "GITLAB_MERGE_TOKEN": "abcdefghij"}):
        got = ask("secrets")["secrets"]["items"]
        names = {s["name"] for s in got}
        assert {"DEN_LOCAL_TOKEN", "GITLAB_MERGE_TOKEN"} <= names and "ATTIC_API_KEY" not in names
        assert all(set(s) == {"name"} for s in got) and "nobody" not in json.dumps(got) and "abcdefghij" not in json.dumps(got)


def test_people_and_labels_from_the_tracker():
    far = {"labels": [{"id": 1, "title": "eph:docs"}, {"id": 2, "title": "Blocked"}],
           "projects": [{"id": -1, "title": "Favorites"}, {"id": 3, "title": "Home"}, {"id": 4, "title": "Lab"}],
           "projects/3/projectusers": [{"id": 1, "username": "kim", "name": "Kim"}, {"id": 2, "username": "eph-docs"}],
           "projects/4/projectusers": 403}
    tracker = {"VIKUNJA_URL": "https://tickets.example.com/", "VIKUNJA_TOKEN": "tk_made-up-token"}
    with world(far) as (_, server), patch.dict(os.environ, tracker):
        got = ask("labels,people")
        assert got["labels"]["items"] == [{"name": "Blocked"}, {"name": "eph:docs"}]
        assert got["people"]["items"] == [{"name": "eph-docs", "about": ""}, {"name": "kim", "about": "Kim"}]
        assert "projects/-1/projectusers" not in server.asked and "made-up" not in json.dumps(got)
        server.answers["projects/3/projectusers"] = 403
        assert ask("people")["people"] == {"error": "Vikunja answered with HTTP 403"}
        os.environ["VIKUNJA_TOKEN"] = ""
        assert "VIKUNJA_TOKEN" in ask("labels")["labels"]["error"]
        os.environ["VIKUNJA_URL"] = ""
        assert "not connected" in ask("people")["people"]["error"]


def test_kinds_and_their_signed_instructions():
    own = routing.replace(routing._READ_ROW, row_id="weekly-report", from_config=True)
    more = [("vikunja:task", ("eph-docs", "eph:docs"), own, routing._assignee_or_label_signal_predicates)]
    with world(), patch.object(routing, "PROFILES", routing._with_config_routes(routing.PROFILES, more)):
        found = {k["id"]: k for k in ask("kinds")["kinds"]["items"]}
        assert found["weekly-report"]["own"] and found["weekly-report"]["starts"] == [
            {"who": "eph-docs", "label": "eph:docs", "any": True}]
        assert found["code"]["starts"] == [{"label": routing.CODE_ROW_LABEL}, {"who": routing.DEV_ASSIGNEE}]
        assert (found["code"]["may"], found["code"]["prompt"], found["code"]["own"]) == ("code", "code/change-proposer", False)
        assert found["code/issue"]["starts"] == [{"event": routing.GITHUB_ISSUE_SOURCE}, {"event": routing.GITLAB_ISSUE_SOURCE}]
        assert all(k["model"] for k in found.values() if not k.get("off"))
        assert found["mr-review"]["always"]["care"] and found["mr-review"]["always"]["skip"]
        texts = {p["name"]: p for p in ask("prompts")["prompts"]["items"]}
        assert texts["code/change-proposer"] == {"name": "code/change-proposer", "may": "code", "state": "ok", "own": True}
        text, = ask("prompt", prompt="code/change-proposer")["prompt"]["items"]
        assert text["text"] == (REPO / "prompts/code/change-proposer.md").read_text(encoding="utf-8")
        for name in ("../approved-prompts", "code/none", ""):
            assert "no instructions with that name" in ask("prompt", prompt=name)["prompt"]["error"]
        # without a signature it is still in the list, and says so
        with tempfile.NamedTemporaryFile("w", suffix=".json") as f, patch.dict(os.environ, {"APPROVED_PROMPTS": f.name}):
            f.write(json.dumps({"code/change-proposer": "0" * 64}))
            f.flush()
            states = {p["name"]: p["state"] for p in ask("prompts")["prompts"]["items"]}
            assert states["code/change-proposer"] == "changed" and states["general/agent"] == "new", states
            assert ask("prompt", prompt="general/agent")["prompt"]["items"][0]["state"] == "new"


if __name__ == "__main__":
    for name, test in sorted(globals().items()):
        if name.startswith("test_"):
            test()
            print("ok", name)

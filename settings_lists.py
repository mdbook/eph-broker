"""settings_lists.py: the lists that the Settings page offers to pick from, GET /actions/setup-lists.

One call for all of them: ?lists=repos,account picks which. Each list is read on its own, so one that can't be read brings
its reason and the others still come. The page never needs a list to save a value: what is typed by hand counts as well.

  repos     the repos in the settings and those on GitLab: folder, tests found, pipeline, when a worker last ran there
  folder    one folder on this host (&folder=/srv/git/app), the same facts
  branches  of one repo (&repo=group/app)
  groups    the groups and accounts on GitLab that the broker's token may use
  account   who that token is
  hosts     the Git servers that the repos live on
  secrets   the names of the secrets that are set, never a value
  files     how many files a pattern hits in each repo (&pattern=deploy/*)

A new list is one more function with @offer.
"""
import collections, fnmatch, json, logging, os, re, subprocess, urllib.error, urllib.parse, urllib.request

import repo_catalog
import settings_edit

log = logging.getLogger("eph-broker.settings")

GIT_S = 10                              # seconds for one question to git
MOST = 500                              # entries of a list from GitLab
_SCP = re.compile(r"^[^/:@]+@([^/:]+):")         # git@host:group/app.git
OFFERS = {}


class NoList(Exception):
    """Why a list can't be read, in a sentence for the page."""


def offer(function):
    OFFERS[function.__name__.lstrip("_")] = function
    return function


def answer(sent):
    """(code, answer) for the path with its query."""
    query = {k: v[-1] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(sent).query).items()}
    lists = {}
    for name in dict.fromkeys(n for n in query.get("lists", "").split(",") if n):
        if name not in OFFERS:
            return 400, {"ok": False, "error": "there is no list %s. There are %s" % (name[:40], ", ".join(OFFERS))}
        try:
            lists[name] = {"items": OFFERS[name](query)}
        except (NoList, repo_catalog.CatalogUnavailable) as e:
            lists[name] = {"error": str(e)}
        except Exception as e:                  # one list never takes the others with it
            log.warning("settings: the list %s could not be read (%s)", name, type(e).__name__)
            lists[name] = {"error": "it could not be read (%s), see the broker's log" % type(e).__name__}
    return 200, settings_edit.hide({"ok": True, "lists": lists})


# ---------------------------------------------------------------- GitLab

def _gitlab(path, **query):
    token = os.getenv(repo_catalog.GITLAB_TOKEN_ENV)
    if not repo_catalog.GITLAB_API:
        raise NoList("GitLab is not connected, GITLAB_WEB_URL is not set")
    if not token:
        raise NoList("the token for GitLab, %s, is not set on the host" % repo_catalog.GITLAB_TOKEN_ENV)
    url = "%s/%s%s" % (repo_catalog.GITLAB_API, path, "?" + urllib.parse.urlencode(query) if query else "")
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"PRIVATE-TOKEN": token}),
                                    timeout=repo_catalog.HTTP_TIMEOUT_S) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        raise NoList("GitLab answered with HTTP %d" % e.code) from None
    except (OSError, ValueError) as e:          # never the address or the token
        raise NoList("GitLab does not answer (%s)" % type(e).__name__) from None


def _pages(path, **query):
    out = []
    while len(out) < MOST:
        batch = _gitlab(path, per_page=100, page=len(out) // 100 + 1, **query)
        out += batch if isinstance(batch, list) else []
        if not isinstance(batch, list) or len(batch) < 100:
            break
    return [x for x in out if isinstance(x, dict)]


@offer
def groups(query):
    return [{"name": n["full_path"], "kind": n.get("kind", "")} for n in _pages("namespaces") if n.get("full_path")]


@offer
def account(query):
    me = _gitlab("user")
    return [{"name": me["username"]}] if isinstance(me, dict) and me.get("username") else []


# ---------------------------------------------------------------- repos

def _git(folder, *args):
    run = subprocess.run(["git", "-c", "safe.directory=" + folder, "-C", folder, *args], capture_output=True, text=True,
                         errors="replace", timeout=GIT_S, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    return run.stdout if run.returncode == 0 else ""


def _has(folder, *names):
    return next((n for n in names if os.path.isfile(os.path.join(folder, n))), "")


def tests_in(folder):
    """(the runner of CODE_REPO_RUNNERS that fits, what it was found by), ("", "") when nothing is found. For the page to
    suggest; a run never goes by it."""
    if _has(folder, "run-tests.sh"):
        return "repo-test", "its own ./run-tests.sh"
    python = _has(folder, "pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg", "setup.py")
    if python and (python == "pytest.ini" or os.path.isdir(os.path.join(folder, "tests")) or _has(folder, "conftest.py")):
        own = os.path.isfile(os.path.join(folder, ".venv", "bin", "python"))
        return ("venv", python + ", with its own .venv") if own else ("pytest", python + " with tests")
    if _has(folder, "package.json"):
        try:
            with open(os.path.join(folder, "package.json"), encoding="utf-8") as f:
                scripts = json.load(f).get("scripts") or {}
            if "test" in scripts:
                return "npm", "package.json with a test script"
        except (OSError, ValueError, AttributeError, RecursionError):
            pass
    if _has(folder, "go.mod"):
        return "go", "go.mod"
    if _has(folder, "ansible.cfg"):
        return "ansible-syntax", "ansible.cfg"
    return "", ""


def _facts(folder):
    """What the page says about a folder on this host."""
    here = bool(folder) and os.path.exists(os.path.join(folder, ".git"))
    path, url = repo_catalog._origin_path(folder) if here else (None, "")
    tests, found = tests_in(folder) if here else ("", "")
    return {"folder": folder, "here": here, "path": path or "", "url": url, "tests": tests, "found": found,
            "pipeline": here and bool(_has(folder, ".gitlab-ci.yml"))}


def named_folders():
    """The folders of the repos that the settings name."""
    import routing
    return sorted({p.rstrip("/") for p in [*routing.CODE_REPO_ALLOWLIST, *routing.GENERAL_REPO_ALLOWLIST,
                                           *routing.ISSUE_REPO_MAP.values(), os.getenv("GENERAL_REPO", "")] if p.strip("/")})


def last_used():
    """{name of a repo's folder: when a worker last started there}, from the history of runs. Empty while it is off. The
    history knows the folder by its last name only, so ask _when() for a repo."""
    import stream
    used = {}
    for row, place in stream.placed_history():
        if place.repo and place.repo not in used:
            used[place.repo] = row["ts"]
    return used


def _when(folders):
    """What the page says about when each of these folders was last used: {folder: {"used": time or None}}. Two folders with
    the same last name can't be told apart in the history, so both are only marked as unsure."""
    used, names = last_used(), collections.Counter(os.path.basename(f) for f in folders)
    return {f: {"used": used.get(os.path.basename(f))} if names[os.path.basename(f)] == 1 else
            {"used": None, "unsure": os.path.basename(f) in used} for f in folders}


@offer
def repos(query):
    named = named_folders()
    out = [{**_facts(folder), "named": True} for folder in named]
    when = _when(named)
    try:
        listed = repo_catalog.get_catalog()
    except repo_catalog.CatalogUnavailable:
        if not out:
            raise
        return [{**r, **when[r["folder"]]} for r in out]                              # those in the settings are known without GitLab
    have = {r["path"]: r for r in out if r["path"]}
    # the folder where a worker works in a repo that the settings don't name: a checkout, or the broker's own copy
    at = {r.path: listed.local_path(r).rstrip("/") for r in listed.repos if r.path not in have}
    at = {path: folder for path, folder in at.items() if os.path.isdir(folder)}
    when = _when({*named, *at.values()})
    for repo in listed.repos:
        more = {"path": repo.path, "about": repo.desc, "branch": repo.default_branch, "url": repo.http_url,
                "push": repo_catalog.has_push_cred(repo)}
        if repo.path in have:
            have[repo.path].update(more)
        else:
            facts = _facts(repo.local) if repo.local else {"folder": "", "here": False, "tests": "", "found": "",
                                                          "pipeline": False}
            out.append({**facts, **more, "named": False, **when.get(at.get(repo.path), {"used": None})})
    return [{**r, **when[r["folder"]]} if r["named"] else r for r in out]


@offer
def folder(query):
    path = os.path.normpath(query.get("folder", ""))
    if not os.path.isabs(path):
        raise NoList("name a folder with its full path, from / on")
    return [_facts(path)]


@offer
def branches(query):
    path = query.get("repo", "").strip("/")
    if not path:
        raise NoList("name a repo")
    near = next((f for f in named_folders() if f == "/" + path or repo_catalog._origin_path(f)[0] == path), "")
    if near:
        found = _git(near, "for-each-ref", "--format=%(refname:lstrip=3)", "refs/remotes/origin").split("\n")
        found = sorted({b for b in found if b and b != "HEAD"})
        if found:
            return [{"name": b} for b in found[:MOST]]
    return [{"name": b["name"]} for b in _pages("projects/%s/repository/branches" % urllib.parse.quote(path, safe=""))
            if b.get("name")]


@offer
def hosts(query):
    urls = [repo_catalog.GITLAB_API, *(repo_catalog._origin_path(f)[1] for f in named_folders())]
    try:
        urls += [r.http_url for r in repo_catalog.get_catalog().repos]
    except repo_catalog.CatalogUnavailable:
        pass
    found = {(_SCP.match(u).group(1) if _SCP.match(u) else urllib.parse.urlsplit(u).hostname or "") for u in urls if u}
    return [{"name": h} for h in sorted(found) if h]


@offer
def files(query):
    pattern = query.get("pattern", "").strip()
    if not pattern or len(pattern) > 200:
        raise NoList("name a pattern, like deploy/*")
    out = []
    for path in named_folders():
        names = [n for n in _git(path, "ls-files", "-z").split("\0") if n and fnmatch.fnmatch(n, pattern)]
        if names:
            out.append({"repo": os.path.basename(path), "count": len(names), "first": names[:3]})
    return out


@offer
def secrets(query):
    return [{"name": n} for n in sorted(settings_edit.secret_names()) if os.environ.get(n)]

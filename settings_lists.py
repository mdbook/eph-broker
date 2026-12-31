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
  labels    the labels of the ticket tracker
  people    who is in its projects
  kinds     the kinds of work that this broker has loaded: what starts them, the model they get, their instructions
  prompts   the instructions, by name, and whether they are signed. prompt has the text of one (&prompt=code/change-proposer)

A new list is one more function with @offer.
"""
import collections, fnmatch, json, logging, os, re, subprocess, urllib.error, urllib.parse, urllib.request

import repo_catalog
import settings_edit

log = logging.getLogger("eph-broker.settings")

GIT_S = 10                              # seconds for one question to git
MOST = 500                              # entries of a list from GitLab
MOST_PROJECTS = 20                      # whose people are asked for, one question each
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


# ---------------------------------------------------------------- tickets

def tracker_tickets(path, words):
    """The first tickets that Vikunja finds with these words, the ones that changed last come first."""
    return _tracker(path, 50, sort_by="updated", order_by="desc", **({"s": words} if words else {}))


def _tracker(path, most=MOST, **query):
    """A list from Vikunja, page by page until one brings nothing new."""
    url, token = os.getenv("VIKUNJA_URL", "").strip().rstrip("/"), os.getenv("VIKUNJA_TOKEN", "")
    if not url:
        raise NoList("Vikunja is not connected, VIKUNJA_URL is not set")
    if not token:
        raise NoList("the token for Vikunja, VIKUNJA_TOKEN, is not set on the host")
    found, page = {}, 0
    while len(found) < most:
        page += 1
        asked = urllib.request.Request("%s/api/v1/%s?%s" % (url, path, urllib.parse.urlencode({"per_page": 50, "page": page, **query})),
                                       headers={"Authorization": "Bearer " + token})
        try:
            with urllib.request.urlopen(asked, timeout=repo_catalog.HTTP_TIMEOUT_S) as r:
                batch = json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            raise NoList("Vikunja answered with HTTP %d" % e.code) from None
        except (OSError, ValueError) as e:      # never the address or the token
            raise NoList("Vikunja does not answer (%s)" % type(e).__name__) from None
        new = {x["id"]: x for x in batch or [] if isinstance(x, dict) and "id" in x and x["id"] not in found}
        if not new:
            break
        found.update(new)
    return list(found.values())


@offer
def labels(query):
    return [{"name": n} for n in sorted({x["title"] for x in _tracker("labels") if x.get("title")}, key=str.casefold)]


@offer
def people(query):
    """Whoever is in a project that the token sees. A project that says no doesn't take the others with it."""
    found, why = {}, None
    for project in [p for p in _tracker("projects") if p["id"] > 0][:MOST_PROJECTS]:
        try:
            found.update({u["username"]: u.get("name") or "" for u in _tracker("projects/%d/projectusers" % project["id"])
                          if u.get("username")})
        except NoList as e:
            why = e
    if why and not found:
        raise why
    return [{"name": n, "about": found[n]} for n in sorted(found, key=str.casefold)]


# ---------------------------------------------------------------- kinds of work

def _entries(text):
    return [x.strip() for x in text.split(",") if x.strip()]


def _starts(entry):
    """What starts a row: {"label", "who", "any"} for a ticket, with "tracker" when only the ones of an added connection
    count, {"event"} for the rest."""
    import routing
    signal, how = entry[1], entry[3] if len(entry) > 3 else routing._label_signal_predicates
    if hasattr(how, "within"):
        return {**_starts(("vikunja:task", signal, entry[2], how.within)), "tracker": entry[0].rstrip(":")}
    if isinstance(signal, tuple):
        return {"who": signal[0], "label": signal[1], "any": how is routing._assignee_or_label_signal_predicates}
    if how is routing._assignee_signal_predicates:
        return {"who": signal}
    return {"label": signal} if entry[0] == "vikunja:task" else {"event": signal}


def _usual_model(row):
    """What a run of a row without a model of its own gets, "" while the table of models has none."""
    import models
    import routing
    if models.table() is None or row.domain == "tfa":
        return routing.resolve_model(row.agent)
    try:
        ran = row._on_table_model()
    except ValueError:
        return ""
    return ran.model if ran.backend in ("", "claude") else ran.backend


@offer
def kinds(query):
    """The rows that this broker has loaded, with what the settings alone don't say. `model`: what a run gets while nobody
    picks one on the page, `pinned`: whether a ticket may then not ask for another. `off`: a name that is taken, no more."""
    import routing
    out, models = {}, {}
    for entry in routing.PROFILES:
        row = entry[2]
        if entry[0] == "mr:note:":              # comments on merge requests always go to the code row, whichever row opened it
            continue
        if row.row_key not in out:
            now = routing.replace(row, **routing._RUNTIME_ROWS.get(id(row), {}))
            model = now.model_pin or now.backend
            if not model:
                model = models[now.agent] = models.get(now.agent) or _usual_model(now)
            out[row.row_key] = {"id": row.row_key, "own": row.from_config, "may": row.capability, "starts": [], "model": model,
                                "pinned": now.pin or bool(now.model_pin), "prompt": "%s/%s" % (row.domain, row.prompt_class),
                                "queued": row.domain != "tfa", "browser": bool(row.browser_mcp_config)}
        if _starts(entry) not in out[row.row_key]["starts"]:
            out[row.row_key]["starts"].append(_starts(entry))
    rev = out.get(routing._MR_REVIEW_ROW.row_key)
    if rev:                                     # the patterns that count whatever the owner adds
        rev["always"] = {"care": [] if routing.MR_REVIEW_FULL_PATHS_REPLACE else _entries(routing._MR_REVIEW_FULL_PATHS_BUILTIN),
                         "skip": _entries(routing._MR_REVIEW_SKIP_PATHS_BUILTIN)}
    return list(out.values()) + [{"id": n, "off": True} for n in sorted(routing._builtin_row_keys() - set(out))]


def _instructions():
    """{"<domain>/<class>": the loader that reads it} for every prompt on this host."""
    import config_paths
    import routing
    from prompts import OWN, PromptLoader
    loader, names = PromptLoader(config_paths.prompts_dir(), config_paths.approved_path()), set()
    for root, only in ((config_paths.prompts_dir(), None), (config_paths.own_prompts_dir(), OWN)):
        for domain in [only] if only else sorted(os.listdir(root)) if os.path.isdir(root) else []:
            folder = os.path.join(root, domain)
            names |= {"%s/%s" % (domain, f[:-3]) for f in (os.listdir(folder) if os.path.isdir(folder) else []) if f.endswith(".md")}
    return {n: loader for n in sorted(names) if routing._CONFIG_ROUTE_PROMPT_RE.fullmatch(n)}


@offer
def prompts(query):
    """Every prompt with its `state`: "ok" is signed, "new" never was, "changed" since. With what the rows that use it may do.
    `own`: whether a kind of the owner's may have it. `text`: what was written on the page, without what is built around it."""
    import instructions
    import routing
    from prompts import OWN
    from routing_overrides import templates
    used, out = {}, []
    for row in templates().values():
        used.setdefault("%s/%s" % (row.domain, row.prompt_class), row.capability)
    for name, loader in _instructions().items():
        domain, _, prompt_class = name.partition("/")
        try:
            state = loader.read(prompt_class, domain)[0]
        except OSError:
            continue                            # no run could start with it either
        entry = {"name": name, "may": used.get(name, ""), "state": state, "own": domain not in routing.CONFIG_ROUTE_RESERVED_DOMAINS}
        out.append({**entry, **instructions.about(name)} if domain == OWN else entry)
    return out


@offer
def prompt(query):
    """The text of one of them (&prompt=code/change-proposer), as a worker would get it."""
    import config_paths
    name = query.get("prompt", "")
    loader = _instructions().get(name)
    if not loader:
        raise NoList("there are no instructions with that name")
    domain, _, prompt_class = name.partition("/")
    state, raw = loader.read(prompt_class, domain)
    own = os.path.dirname(loader.place(prompt_class, domain)[0]).startswith(config_paths.own_prompts_dir() + os.sep)
    return [{"name": name, "state": state, "at": "instructions/" if own else "prompts/", "text": raw.decode("utf-8", "replace")}]

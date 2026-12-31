#!/usr/bin/env python3
"""repo_catalog.py: the set of repos a code worker may be pointed at when repo inference is ON.

A code ticket without a `repo:` line used to fail closed. With
REPO_INFER_ENABLED=1 the broker instead infers the repo (repo_infer.py) from THIS catalog:

  * listing   - GitLab `/projects?membership=true&simple=true&archived=false`, paginated, via the broker's
                GITLAB_MR_TOKEN (read from the env at RUNTIME by NAME; never logged, never stored). Filtered to
                `<group>/*` for each group in REPO_CATALOG_NS (from site.conf, a comma list with the main group
                first; unset means the catalog is unavailable). A bare name means the first group that has it; a
                later group's repo of the same name goes by its full path. Cached as JSON with
                a TTL; a failed refresh falls back to the stale cache, and no cache at all raises
                CatalogUnavailable (the caller asks, never guesses). `gitlab_project_exists` answers the
                ladder's "named but not listed" check (a project the broker account is not a member of).
  * cards     - one line per repo for the matchers: GitLab description, else the first prose line of a local
                README.md / AGENTS.md, plus `config/repo-aliases.json` (aliases + card overrides), plus
                generated aliases for REPO_SUBPROJECT_REPOS subprojects (`_scan_subprojects`).
  * tiers     - DENY (never reachable, never shown): REPO_DENY globs (site.conf; e.g. PII repos, mirrors/*) and
                anything archived. TIER B (control plane): REPO_TIER_B globs + any local checkout
                carrying a `*-AGENT.md` charter: reachable ONLY by an explicit `repo:` line or an exact-name
                match (enforced in repo_infer, never by a model pick).
  * clones    - an existing local checkout is preferred (scan of REPO_LOCAL_ROOTS children + REPO_LOCAL_DIRS,
                overridable by REPO_LOCAL_MAP); otherwise clone on demand into ~/.cache/eph-repo-cache/<ns>/<name>
                under a per-repo lock, fetching before every cut.

Value-free: no secret bytes here. `has_push_cred` only asks "does the credential store hold an entry for
this repo path?" It reads the file line-by-line in memory and returns a bool; nothing is logged or kept.
Stdlib only (py3.9, like the rest of the broker).
"""
import fcntl, fnmatch, json, logging, os, re, shutil, subprocess, threading, time
import urllib.error, urllib.parse, urllib.request
import site_env
import config_paths
from dataclasses import dataclass, field

log = logging.getLogger("eph-broker.repo_catalog")

HERE = os.path.dirname(os.path.abspath(__file__))


def _env_list(name, default):
    return [x.strip() for x in os.getenv(name, default).split(",") if x.strip()]


def _required_list(name):
    """A protective glob list (REPO_DENY / REPO_TIER_B) from site.conf. Unset raises CatalogUnavailable (the
    caller asks), never an empty list that would silently drop the protection; an explicit empty value is allowed."""
    if name not in os.environ:
        raise CatalogUnavailable(f"{name} unset (site.conf); set it, empty allowed")
    out = _env_list(name, "")
    if not out and name == "REPO_DENY" and name not in _WARNED_EMPTY:   # legal, but auditable
        _WARNED_EMPTY.add(name)
        log.warning("REPO_DENY explicitly empty: no repo is denied")
    return out


_WARNED_EMPTY = set()


GITLAB_API = site_env.gitlab_api_url()   # GITLAB_API / GITLAB_WEB_URL (site.conf); "" means catalog unavailable
GITLAB_TOKEN_ENV = os.getenv("GITLAB_MR_TOKEN_ENV", "GITLAB_MR_TOKEN")   # NAME only (same var gitlab_mr uses)
GITLAB_HOST = urllib.parse.urlparse(GITLAB_API).netloc
# From site.conf: the listed groups, main one first, normalized to "a,b" (also the cache key). "" means catalog
# unavailable. Split it with catalog_groups().
CATALOG_NS = ",".join(dict.fromkeys(_env_list("REPO_CATALOG_NS", "")))
CACHE_FILE = os.path.expanduser(os.getenv("REPO_CATALOG_CACHE", "~/.cache/eph-broker/repo-catalog.json"))
CACHE_TTL_S = float(os.getenv("REPO_CATALOG_TTL_S", "3600"))
HTTP_TIMEOUT_S = float(os.getenv("REPO_CATALOG_HTTP_TIMEOUT", "15"))
CLONE_ROOT = os.path.expanduser(os.getenv("REPO_CLONE_ROOT", "~/.cache/eph-repo-cache"))
ALIASES_FILE = os.getenv("REPO_ALIASES_FILE", os.path.join(config_paths.config_dir(), "repo-aliases.json"))
CRED_FILE = os.path.expanduser(os.getenv("REPO_CRED_FILE", "~/.git-credentials"))
# NAME of the env var holding the namespace-wide push token (used only with REPO_PUSH_BROAD_CRED_ENABLED).
PUSH_TOKEN_ENV = os.getenv("GITLAB_PUSH_TOKEN_ENV", "GITLAB_PUSH_TOKEN")
LOCAL_ROOTS = [os.path.expanduser(p) for p in os.getenv("REPO_LOCAL_ROOTS", "").split(":") if p]
LOCAL_DIRS = [os.path.expanduser(p) for p in os.getenv("REPO_LOCAL_DIRS", "").split(":") if p]

# REPO_TIER_B / REPO_DENY: REQUIRED in site.conf (the tier list and the PII deny list). Globs match the
# short name OR the full namespace path.
# Second-level subproject dirs (`<checkout>/<box>/<sub>/` with a compose file or a handoff) of these repos
# become aliases of the repo at catalog build, so a ticket naming `calendar-app` surfaces owner/docker. Common
# words and names that collide with a catalog repo name are never aliased.
SUBPROJECT_REPOS = _env_list("REPO_SUBPROJECT_REPOS", "")   # from site.conf
SUBPROJECT_STOPWORDS = set(x.lower() for x in _env_list("REPO_SUBPROJECT_STOPWORDS", (
    "scripts,caddy,jenkins,docker,build,wiki,ops,fleet,agents,config,configs,data,backup,backups,test,tests,"
    "docs,web,www,app,api,lib,tmp,old,archive,shared,common,nginx,traefik,postgres,redis,mysql,monitoring,"
    "logs,src,tools,cron,gitlab,proxy,dns,mail")))
_COMPOSE_FILES = ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml")


class CatalogUnavailable(RuntimeError):
    """No listing and no cache: the caller must ASK (never guess)."""


def catalog_groups():
    """The listed GitLab groups, main one first; [] when REPO_CATALOG_NS is unset."""
    return [g for g in CATALOG_NS.split(",") if g]


def group_of(path, groups):
    """The listed group `path` is under ("" for none). Whole names only; a listed subgroup beats its parent."""
    return max((g for g in groups if path.startswith(g + "/")), key=len, default="")


def _short_name(path, groups):
    g = group_of(path, groups)
    return path[len(g) + 1:] if g else path


def _unique_names(paths, groups):
    """path -> the name matchers see: the short name, or with several groups the full path when an earlier group
    already has that short name, or when the short name itself reads as a path in a listed group."""
    rank = {g: i for i, g in enumerate(groups)}
    names, taken = {}, set()
    for path in sorted(paths, key=lambda p: rank.get(group_of(p, groups), len(groups))):
        short = _short_name(path, groups)
        if len(groups) > 1 and (short.lower() in taken or group_of(short, groups)):
            names[path] = path
        else:
            names[path] = short
            taken.add(short.lower())
    return names


@dataclass
class Repo:
    path: str                         # "owner/eph-broker" (full namespace path)
    name: str                         # "eph-broker" (path minus its group; the full path if an earlier group has it)
    desc: str = ""
    default_branch: str = "main"
    http_url: str = ""
    archived: bool = False
    local: str = ""                   # existing local checkout (preferred), else "" -> on-demand clone
    remote: str = ""                  # the local checkout's origin url (for the push-cred check)
    charter: bool = False             # local checkout carries a *-AGENT.md charter -> tier B
    readme: str = ""                  # first prose line of a local README/AGENTS.md
    aliases: tuple = ()
    card_override: str = ""
    subprojects: dict = field(default_factory=dict)   # generated alias -> "box/sub" inside the checkout
    short: str = ""                   # path minus its group, always (deny/tier globs match it); "" -> name

    def __post_init__(self):
        self.short = self.short or self.name

    @property
    def card(self):
        return (self.card_override or self.desc or self.readme or "").strip()[:80]


def _glob_hit(repo, globs):
    return any(fnmatch.fnmatch(repo.short, g) or fnmatch.fnmatch(repo.path, g) for g in globs)


class Catalog:
    def __init__(self, repos, tier_b=None, deny=None):
        self.tier_b_globs = list(tier_b if tier_b is not None else _required_list("REPO_TIER_B"))
        self.deny_globs = list(deny if deny is not None else _required_list("REPO_DENY"))
        self.groups = catalog_groups()
        self.all = list(repos)
        # DENY: filtered out entirely; never reachable, never offered to a model, never shown as a candidate.
        self.repos = [r for r in self.all if not self.is_denied(r)]
        self.by_path = {r.path: r for r in self.repos}
        self.by_name = {r.name: r for r in self.repos}

    def is_denied(self, repo):
        return bool(repo.archived) or _glob_hit(repo, self.deny_globs)

    def is_tier_b(self, repo):
        return bool(repo.charter) or _glob_hit(repo, self.tier_b_globs)

    def clone_path(self, repo):
        return os.path.join(CLONE_ROOT, *repo.path.split("/"))

    def local_path(self, repo):
        return repo.local or self.clone_path(repo)

    def resolve_ref(self, ref):
        """An explicit `repo:` value -> Repo (or None). Accepts an absolute local path (a mapped checkout or
        a cache clone), a full `ns/name` path (always that exact repo), or a bare name (the first group that has
        it; if that one is denied the answer is None, not a later group's repo). A denied repo is never returned.
        For a `repo:` line in a ticket ask same_name() first: a name that several repos have picks none of them."""
        ref = (ref or "").strip().rstrip("/")
        if not ref:
            return None
        if ref.startswith("/"):
            return self.by_local_path(ref)
        if ref.endswith(".git"):
            ref = ref[:-4]
        hit = self.by_path.get(ref)
        if hit or (len(self.groups) > 1 and group_of(ref, self.groups)):
            return hit
        listed = {r.path for r in self.all}
        first = next((p for p in (f"{g}/{ref}" for g in self.groups) if p in listed), None)
        return self.by_name.get(ref) or self.by_path.get(first)

    def same_name(self, ref):
        """The full names of all repos that an explicit bare name may mean, those right in a listed group before those in a
        subgroup. More than one: the ticket has to say which."""
        ref = (ref or "").strip()
        ref = ref[:-4] if ref.endswith(".git") else ref
        if not ref or "/" in ref:
            return []
        return sorted(r.path for r in self.repos if r.short == ref) or \
            sorted(r.path for r in self.repos if r.path.rsplit("/", 1)[-1] == ref)

    def names_listed(self, ref):
        """True iff an explicit `repo:` value names ANY listed repo, denied/archived ones included
        (resolve_ref returns None for those; the caller must park, not infer around an explicit intent)."""
        ref = (ref or "").strip().rstrip("/")
        ref = ref[:-4] if ref.endswith(".git") else ref
        return bool(ref) and any(ref in (r.name, r.path) for r in self.all)

    def by_local_path(self, path):
        path = os.path.normpath(path)
        for r in self.repos:
            if (r.local and os.path.normpath(r.local) == path) or os.path.normpath(self.clone_path(r)) == path:
                return r
        return None

    def path_allowed(self, path):
        """routing.code_repo_allowed backing (flag ON): a local path is allowed iff it IS a non-denied
        catalog repo's checkout/clone path. Tier B is allowed at this layer (explicit token reaches it);
        the no-model-pick-into-tier-B rule is enforced by repo_infer.infer."""
        return bool(path) and self.by_local_path(path) is not None


# ---------------------------------------------------------------- listing + cache
def ci_config_path(project):
    """Read the effective CI entrypoint from GitLab, never from a worker checkout or stale catalog.
    None means unknown; an explicit null/empty setting means GitLab's default entrypoint.
    Fetch at push time so a changed project setting cannot leave an old entrypoint trusted."""
    token = os.getenv(GITLAB_TOKEN_ENV)
    if not GITLAB_API or not token:
        return None
    pid = urllib.parse.quote(project, safe="")
    req = urllib.request.Request(f"{GITLAB_API}/projects/{pid}", headers={"PRIVATE-TOKEN": token})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as r:
            data = json.loads(r.read())
        if not isinstance(data, dict) or "ci_config_path" not in data:
            return None
        value = data["ci_config_path"]
        if value is None or value == "":
            return ".gitlab-ci.yml"
        return value if isinstance(value, str) else None
    except (OSError, ValueError):
        log.warning("ci config: cannot read project metadata -> skip CI")
        return None


def gitlab_project_exists(path):
    """repo_infer step 2b backing: does GitLab project `ns/name` exist (as seen by the broker's token)? True on
    a project reply, False on 404, None when unknown (no API URL or token, or any other error). The broker
    account can only see projects it can read, so a private project it has no access to answers 404 (False)
    and the ladder simply goes on; the hint never blocks a ticket on a lookup failure."""
    token = os.getenv(GITLAB_TOKEN_ENV)
    if not GITLAB_API or not token or not path:
        return None
    pid = urllib.parse.quote(path, safe="")
    req = urllib.request.Request(f"{GITLAB_API}/projects/{pid}", headers={"PRIVATE-TOKEN": token})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as r:
            data = json.loads(r.read() or "{}")
        return isinstance(data, dict) and str(data.get("path_with_namespace", "")).lower() == path.lower()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return False
        log.warning("repo lookup: GitLab answered %s for %s", e.code, path)
        return None
    except (OSError, ValueError) as e:                        # never log the token/url; type + path only
        log.warning("repo lookup: %s failed (%s)", path, type(e).__name__)
        return None


def _gitlab_list(token, max_pages=20):
    out, groups = [], catalog_groups()
    for page in range(1, max_pages + 1):
        q = urllib.parse.urlencode({"membership": "true", "simple": "true", "archived": "false",
                                    "per_page": 100, "page": page, "order_by": "path", "sort": "asc"})
        req = urllib.request.Request(f"{GITLAB_API}/projects?{q}", headers={"PRIVATE-TOKEN": token})
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as r:
            batch = json.loads(r.read() or "[]")
            nxt = r.headers.get("X-Next-Page", "")
        for p in batch:
            path = p.get("path_with_namespace") or ""
            if not group_of(path, groups) or p.get("archived"):
                continue
            out.append({"path": path, "desc": (p.get("description") or "").strip(),
                        "default_branch": p.get("default_branch") or "main",
                        "http_url": p.get("http_url_to_repo") or f"https://{GITLAB_HOST}/{path}.git",
                        "archived": bool(p.get("archived"))})
        if len(batch) < 100 or not nxt:
            break
    return out


def _origin_path(d):
    """`ns/name` from d's origin remote if it points at our GitLab host, else None (plus the raw url)."""
    try:
        url = subprocess.run(["git", "-c", f"safe.directory={d}", "-C", d, "remote", "get-url", "origin"],
                             capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None, ""
    if not GITLAB_HOST:              # an empty host would match every origin
        return None, re.sub(r"//[^@/]*@", "//", url)
    m = re.search(re.escape(GITLAB_HOST) + r"[:/](.+?)(?:\.git)?/?$", url)
    return (m.group(1) if m else None), re.sub(r"//[^@/]*@", "//", url)   # never keep userinfo


def _first_prose_line(d):
    for f in ("README.md", "AGENTS.md"):
        fp = os.path.join(d, f)
        if not os.path.isfile(fp):
            continue
        try:
            with open(fp, errors="ignore") as fh:
                for i, line in enumerate(fh):
                    if i > 60:
                        break
                    t = re.sub(r"[#>*`_\[\]]", "", line).strip()
                    if len(t) > 15 and not t.lower().startswith(("claude", "@", "<!--")):
                        return t[:120]
        except OSError:
            pass
    return ""


def _scan_local():
    """ns/name -> {local, remote, charter, readme} for existing checkouts. Worktrees (.git is a FILE) are
    skipped so a stray `-wt` checkout never shadows the real one; the first dir found wins."""
    found = {}
    cands = list(LOCAL_DIRS)
    for root in LOCAL_ROOTS:
        try:
            cands += [os.path.join(root, x) for x in sorted(os.listdir(root))]
        except OSError:
            pass
    for d in cands:
        if not os.path.isdir(os.path.join(d, ".git")):
            continue
        path, remote = _origin_path(d)
        if not path or path in found:
            continue
        try:
            charter = any(x.endswith("-AGENT.md") for x in os.listdir(d))
        except OSError:
            charter = False
        found[path] = {"local": d, "remote": remote, "charter": charter, "readme": _first_prose_line(d)}
    for entry in _env_list("REPO_LOCAL_MAP", ""):          # explicit `ns/name=/abs` overrides win
        p, sep, d = entry.partition("=")
        if sep and d.strip().startswith("/"):
            found.setdefault(p.strip(), {}).update({"local": d.strip()})
    return found


def _load_aliases(path=None):
    saved = None if path else (site_env.SAVED.values or {}).get("repo-aliases")
    if saved is not None:
        return {k: v for k, v in saved.items() if not k.startswith("_") and isinstance(v, dict)}
    try:
        with open(path or ALIASES_FILE) as f:
            raw = json.load(f)
        return {k: v for k, v in raw.items() if not k.startswith("_") and isinstance(v, dict)}
    except (OSError, ValueError):
        return {}


def _scan_subprojects(root):
    """{sub: "box/sub"} for `root/<box>/<sub>/` dirs carrying a compose file or a handoff (a `*handoff*`
    file inside, or `root/<box>/_handoff/<sub>.md`). Raw: stop words / name collisions are dropped in build()."""
    out = {}
    try:
        boxes = sorted(os.listdir(root))
    except OSError:
        return out
    for box in boxes:
        bd = os.path.join(root, box)
        if box.startswith((".", "_")) or not os.path.isdir(bd):
            continue
        try:
            subs = sorted(os.listdir(bd))
        except OSError:
            continue
        for sub in subs:
            sd = os.path.join(bd, sub)
            if sub.startswith((".", "_")) or not os.path.isdir(sd):
                continue
            try:
                files = os.listdir(sd)
            except OSError:
                files = []
            if (any(f in _COMPOSE_FILES or "handoff" in f.lower() for f in files)
                    or os.path.isfile(os.path.join(bd, "_handoff", sub + ".md"))):
                out.setdefault(sub.lower(), f"{box}/{sub}")
    return out


def build(entries, aliases=None, tier_b=None, deny=None):
    """Pure: raw cache entries (+ aliases dict) -> Catalog. Threadable for tests."""
    aliases = _load_aliases() if aliases is None else aliases
    # A generated subproject alias never shadows a catalog repo name (denied/archived ones included)
    taken = set()
    for e in entries:
        taken |= {e["path"].lower(), e["path"].rsplit("/", 1)[-1].lower()}
    groups = catalog_groups()
    names = _unique_names([e["path"] for e in entries], groups)
    repos = []
    for e in entries:
        path = e["path"]
        name = names[path]
        a = aliases.get(path) or aliases.get(name) or {}
        curated = [x.lower() for x in a.get("aliases", [])]
        subs = {s.lower(): w for s, w in (e.get("subprojects") or {}).items()
                if s.lower() not in SUBPROJECT_STOPWORDS and s.lower() not in taken and len(s) > 3}
        repos.append(Repo(path=path, name=name, desc=e.get("desc", ""),
                          default_branch=e.get("default_branch") or "main", http_url=e.get("http_url", ""),
                          archived=bool(e.get("archived")), local=e.get("local", ""), remote=e.get("remote", ""),
                          charter=bool(e.get("charter")), readme=e.get("readme", ""),
                          aliases=tuple(curated + [s for s in sorted(subs) if s not in curated]),
                          card_override=a.get("card", ""), subprojects=subs, short=_short_name(path, groups)))
    return Catalog(repos, tier_b=tier_b, deny=deny)


def _read_cache(max_age=None):
    try:
        with open(CACHE_FILE) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    # The cache is keyed by the group list. No group, or a cache written for another list (a config change,
    # an OSS install over an old cache file, an old file with no "ns"), is no cache: never serve its repos.
    if not CATALOG_NS or data.get("ns") != CATALOG_NS:
        return None
    if max_age is not None and time.time() - float(data.get("fetched_at", 0)) > max_age:
        return None
    return data.get("entries")


def _write_cache(entries):
    os.makedirs(os.path.dirname(CACHE_FILE), exist_ok=True)
    tmp = CACHE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"fetched_at": time.time(), "ns": CATALOG_NS, "entries": entries}, f, indent=1)
    os.replace(tmp, CACHE_FILE)


def refresh():
    token = os.getenv(GITLAB_TOKEN_ENV)
    if not GITLAB_API:
        raise CatalogUnavailable("GITLAB_API / GITLAB_WEB_URL unset")
    if not CATALOG_NS:
        raise CatalogUnavailable("REPO_CATALOG_NS unset (site.conf)")
    if not token:
        raise CatalogUnavailable(f"{GITLAB_TOKEN_ENV} unset")
    entries = _gitlab_list(token)
    local = _scan_local()
    for e in entries:
        e.update(local.get(e["path"], {}))
        if e["path"] in SUBPROJECT_REPOS and e.get("local"):
            e["subprojects"] = _scan_subprojects(e["local"])
    _write_cache(entries)
    log.info("repo catalog refreshed: %d repos under %s", len(entries),
             ", ".join(f"{g}/*" for g in catalog_groups()))
    return entries


_LOCK = threading.Lock()
_MEM = {"cat": None, "at": 0.0, "stale": False}
_OVERRIDE = None   # tests: set_catalog(Catalog) pins the catalog (no network, no cache file)
# A plain bool, written by invalidate() WITHOUT _LOCK so it is safe to call from
# the SIGHUP handler (always the main thread) even while a worker thread holds _LOCK across a GitLab refresh's
# network I/O, taking _LOCK in the handler would let that in-flight request block the main thread. get_catalog()
# folds it into _MEM["stale"] under its own _LOCK the next time it runs. Bool assignment is a single bytecode
# store -> atomic under the GIL, so no lock is needed on either side for this flag.
_PENDING_INVALIDATE = False


def set_catalog(cat):
    global _OVERRIDE
    _OVERRIDE = cat


def invalidate():
    """force the NEXT get_catalog() call to re-list from GitLab rather than serve the memo or a
    still-fresh file cache. Lock-free (see _PENDING_INVALIDATE above), callable from the SIGHUP handler
    without risking a main-thread block on _LOCK."""
    global _PENDING_INVALIDATE
    _PENDING_INVALIDATE = True


def get_catalog():
    """The live catalog (memo -> fresh cache -> GitLab refresh -> stale cache). Raises CatalogUnavailable."""
    if _OVERRIDE is not None:
        return _OVERRIDE
    global _PENDING_INVALIDATE
    with _LOCK:
        if _PENDING_INVALIDATE:            # fold in invalidate()'s lock-free flag now that we hold _LOCK
            _MEM["stale"], _PENDING_INVALIDATE = True, False
        if _MEM["cat"] is not None and not _MEM["stale"] and time.time() - _MEM["at"] < CACHE_TTL_S:
            return _MEM["cat"]
        # invalidate() marks the file cache stale too: skip straight to a real GitLab refresh instead of
        # just re-parsing the same still-fresh-by-TTL file (which wouldn't see a just-added repo either).
        entries = None if _MEM["stale"] else _read_cache(CACHE_TTL_S)
        if entries is None:
            try:
                entries = refresh()
            except Exception as e:                            # never raise the token/url; message only
                log.warning("repo catalog refresh failed (%s); falling back to stale cache", type(e).__name__)
                entries = _read_cache()
        if not entries:
            raise CatalogUnavailable("no GitLab listing and no cached catalog")
        _MEM["cat"], _MEM["at"], _MEM["stale"] = build(entries), time.time(), False
        return _MEM["cat"]


def known_paths():
    """The folder of each repo in the last listing, or its path on GitLab. Never asks GitLab, waits for nobody, and is empty
    when there is no listing yet."""
    cat = _OVERRIDE or _MEM["cat"]
    if cat is not None:
        return [cat.local_path(r) for r in cat.repos]
    return [e.get("local") or e["path"] for e in _read_cache() or ()]


def refresh_now():
    """POST /catalog/refresh backing: a synchronous, real GitLab re-list, bypassing BOTH the memo
    and the stale-cache fallback get_catalog() uses for ordinary routing (ops wants to know whether the
    refresh itself actually worked, not silently get yesterday's listing back with ok=True).

    This calls refresh() directly instead of going
    through get_catalog(), get_catalog()'s stale-cache fallback would otherwise make a GitLab outage look
    like success (ok=True, the older cached entries quietly swapped into _MEM and pinned for a full TTL).
    _MEM is built and committed ONLY after refresh() returns real entries; on ANY failure (refresh() raises
    CatalogUnavailable for a config/token problem, or any other exception from the GitLab listing itself,
    e.g. a network error, or returns no entries) _MEM is left completely untouched (same object, same
    "at") and (False, {"ok": False, "error": ...}) is returned so the route answers non-200. The previous
    catalog keeps serving ordinary routing until a later refresh succeeds."""
    with _LOCK:
        prev_cat = _MEM["cat"]
    prev_paths = set(prev_cat.by_path) if prev_cat is not None else set()
    try:
        entries = refresh()
    except Exception as e:                                    # never raise the token/url; message only
        return False, {"ok": False, "error": str(e)}
    if not entries:
        return False, {"ok": False, "error": "no GitLab listing"}
    cat = build(entries)
    with _LOCK:
        _MEM["cat"], _MEM["at"], _MEM["stale"] = cat, time.time(), False
    new_paths = set(cat.by_path)
    return True, {"ok": True, "repos": len(cat.repos),
                  "added": sorted(new_paths - prev_paths), "removed": sorted(prev_paths - new_paths)}


def path_allowed(path):
    if not path:
        return False
    try:
        return get_catalog().path_allowed(path)
    except Exception as e:
        log.warning("repo catalog unavailable for allowlist check (%s) -> fail-closed", e)
        return False


# ---------------------------------------------------------------- push creds + clones
def has_push_cred(repo, cred_file=None):
    """Would the broker's publish_mr push succeed credential-wise? An existing checkout with a non-https
    (ssh) origin carries its own auth -> True. Otherwise the path-scoped credential store must hold an entry
    for exactly this repo path. Reads in memory, returns a bool; never logs or returns a line.
    With REPO_PUSH_BROAD_CRED_ENABLED on, the broad token env var (PUSH_TOKEN_ENV, checked by NAME
    for presence only) also counts; flag on + token unset gives the per-repo answer, so the ticket parks."""
    return _per_repo_cred(repo, cred_file) or _broad_token_available()


def _broad_token_available():
    import routing
    return (routing.repo_push_broad_cred_enabled() and bool(os.getenv(PUSH_TOKEN_ENV))
            and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", PUSH_TOKEN_ENV) is not None)


def broad_cred_git_args(repo, cred_file=None):
    """`git -c ...` args that authenticate an HTTPS clone/fetch/push with the broad token, for a repo
    that has NO per-repo credential. [] when the flag is off, the token is unset, or the repo has its own
    credential (behavior then exactly as before). The token VALUE is never in argv, a URL, a log line, or a
    repo config: the inline helper expands the env var by NAME inside git's helper shell, answers `get` only
    (so a store/erase never persists it), and the leading empty `credential.helper=` keeps other helpers
    (the ~/.git-credentials store) from saving it on success.
    The helper answers ONLY for protocol=https + host=GITLAB_HOST (exact, so no other port/host); for
    any other host (e.g. a push redirected by a planted insteadOf/pushInsteadOf) it prints nothing."""
    import shlex
    if repo is None or not _broad_token_available() or _per_repo_cred(repo, cred_file):
        return []
    helper = ('!f() { test "$1" = get || return 0; h=; p=; '
              'while IFS== read -r k v; do case "$k" in host) h=$v;; protocol) p=$v;; esac; done; '
              f'test "$p" = https && test "$h" = {shlex.quote(GITLAB_HOST)} || return 0; '
              'echo username=oauth2; '
              f'echo "password=${{{PUSH_TOKEN_ENV}}}"; }}; f')
    return ["-c", "credential.helper=", "-c", f"credential.helper={helper}"]


def broad_cred_git_args_for_path(local_path):
    """publish_mr/save_wip backing: broad_cred_git_args for the non-denied catalog repo whose checkout/clone
    is `local_path`. Flag off -> [] without touching the catalog; unknown path / catalog unavailable -> []."""
    import routing
    if not routing.repo_push_broad_cred_enabled():
        return []
    try:
        return broad_cred_git_args(get_catalog().by_local_path(local_path))
    except Exception as e:
        log.warning("broad push cred lookup failed (%s) -> plain push", type(e).__name__)
        return []


def _per_repo_cred(repo, cred_file=None):
    url = repo.remote if repo.local else repo.http_url
    if repo.local and url and not url.startswith("https://"):
        return True
    pat = re.compile(r"@" + re.escape(GITLAB_HOST) + "/" + re.escape(repo.path) + r"(?:\.git)?/?\s*$")
    try:
        with open(cred_file or CRED_FILE) as f:
            return any(pat.search(line) for line in f)
    except OSError:
        return False


_CLONE_LOCKS = {}
_CLONE_LOCKS_GUARD = threading.Lock()


def ensure_clone(cat, repo, timeout=300):
    """Local path to cut from. Existing checkout -> itself (worktree.make fetches the target ref before the
    cut). Else clone into CLONE_ROOT/<ns>/<name> (first use) or `fetch --prune` it (every later use) under a
    per-repo lock (thread lock + flock, so two broker threads/processes never race a clone)."""
    if repo.local:
        return repo.local
    dest = cat.clone_path(repo)
    with _CLONE_LOCKS_GUARD:
        tlock = _CLONE_LOCKS.setdefault(dest, threading.Lock())
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    with tlock, open(dest + ".lock", "w") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        cred = broad_cred_git_args(repo)                         # [] unless flag on + no per-repo cred
        if os.path.isdir(os.path.join(dest, ".git")):
            from worktree import KEEP_ENTRIES
            verb, argv = "fetch", ["git", *KEEP_ENTRIES, *cred, "-C", dest, "fetch", "--prune", "--quiet", "origin"]
        else:
            if os.path.exists(dest):
                shutil.rmtree(dest, ignore_errors=True)          # a half-finished clone from a killed run
            verb, argv = "clone", ["git", *cred, "clone", "--quiet",
                                   repo.http_url or f"https://{GITLAB_HOST}/{repo.path}.git", dest]
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env)
        if r.returncode != 0:
            raise RuntimeError(f"{verb} {repo.path} failed: "
                               f"{re.sub(r'//[^@/]*@', '//', (r.stderr or '').strip())[:300]}")
    return dest

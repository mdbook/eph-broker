#!/usr/bin/env python3
"""worktree.py: one `git worktree` per subject off the domain repo, made CHARTER-FREE.

The worker's cwd must carry no charter (CLAUDE.md / AGENTS.md / *-AGENT.md),
so a stripped-charter worker (`--system-prompt` REPLACE + `--setting-sources ''`) doesn't
silently re-inherit one from the working directory. This is belt and suspenders with the flags.
Root charters remain readable as git-excluded, read-only .txt copies under .eph/repo-rules/.
A root charter that is a symlink to a tracked .md file is copied from that file, and the file is stripped too.
Their tracked paths are skip-worktree so broad worker staging cannot commit the hiding.
Code publication also refuses committed root-charter deletions before opening an MR.
WORKER_KEEP_REPO_INSTRUCTIONS=1 leaves the charters in place (no copies, and saves include edits to them).

Value-free: git plumbing only, no secrets.
"""
import os, re, shutil, subprocess, logging, time, hashlib, fnmatch, tempfile

import runtime_settings
import sandbox

log = logging.getLogger("eph-broker.worktree")

# mr_diff retry backoff (seconds between attempts) for an empty MR diff right after open.
# mr_diff is a LOCAL `git diff` (never GitLab's MR-diff API), so GitLab's async diff generation is not
# what it waits on; an earlier empty diff was a wrong CUT (main's sha), not latency.
# The backoff only rides out a just-pushed branch/target not yet visible to fetch: about 5 min total, kept.
MR_DIFF_BACKOFF_S = (5, 10, 20, 30, 45, 60, 60, 70)
# make(expect_sha=...) refetch and recut backoff when the cut SHA is not the expected MR head.
CUT_SHA_RETRY_S = (2, 5, 10)
_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")      # a valid expect_sha (full or >=7-hex abbreviated)


class CutShaMismatch(RuntimeError):
    """The worktree could not be cut at the expected MR head SHA (after refetch retries)."""


class LeftoverWorktree(subprocess.CalledProcessError):
    """The folder of an earlier run is still there after the cleanup, so no worktree can be cut in its place.

    A CalledProcessError, so callers that retry or refuse on a failed git command treat it the same way."""

    def __init__(self, path, cause=None):
        super().__init__(getattr(cause, "returncode", 128), getattr(cause, "cmd", "git worktree add"), stderr=(
            f"the worktree folder {path} of an earlier run is still there after the cleanup; "
            "a process may still be writing to it, or its files can't be deleted"))

    def __str__(self):
        return self.stderr


def _fetch_branch_sha(repo, remote, ref, *pre, env=None):
    """Fetch branch `ref` with an EXPLICIT refspec (+refs/heads/X:refs/remotes/<remote>/X) and return
    the SHA that tracking ref now holds. Never goes through FETCH_HEAD: it is per-worktree, and these fetches
    run in the SHARED main checkout of the base repo, so a concurrent fetch of another ref there (e.g. the
    target `main`, from another worker or a human) could overwrite it between our fetch and the cut.
    That once cut a worktree at main's sha instead of the MR branch head."""
    branch = ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ref
    tracking = f"refs/remotes/{remote}/{branch}"
    _git(repo, *pre, "fetch", remote, f"+refs/heads/{branch}:{tracking}", env=env)
    return _git(repo, "rev-parse", "--verify", f"{tracking}^{{commit}}", env=env)

_CHARTER_NAMES = ("CLAUDE.md", "AGENTS.md")
_CHARTER_SUFFIX = "-AGENT.md"          # e.g. CODER-AGENT.md
_REPO_RULES_DIR = ".eph/repo-rules"
# The opt-out: root charters stay in the checkout as ordinary files a worker can read, edit and commit. Read once,
# so every worktree of this process is cut and saved under one rule. publish_mr refuses to delete them either way.
KEEP_REPO_INSTRUCTIONS = runtime_settings.startup_flag("WORKER_KEEP_REPO_INSTRUCTIONS")
_SALVAGE_EXCLUDE_DEFAULT = ("scratch/**,*/scratch/**,.scratch/**,*/.scratch/**,tmp/**,*/tmp/**,"
                            ".env,*/.env,.env.*,*/.env.*,.*-env,*/.*-env")
WIP_UNTRACKED_MAX_BYTES_DEFAULT = 1024 * 1024
WIP_SKIPPED_LIST_MAX = 50                # skipped paths named in a WIP message/escalation before "and N more"


def _is_root_charter(path):
    return "/" not in path and (path in _CHARTER_NAMES or path.endswith(_CHARTER_SUFFIX))


def _charter_targets(path, rev="HEAD"):
    """{root charter name: tracked file} for the root charters that are symlinks in commit `rev`.

    Links are resolved in the commit's tree, never on disk, so nothing outside the repo can be reached. A link
    that is absolute, leaves the repo, loops, dangles or ends at anything but a regular .md file is left out: the
    target is copied for the worker and stripped, which must not expose a secret file or hide source code."""
    env = _wt_env(path)

    def git(*args):
        return subprocess.run(_wt_argv(path, *args), check=True, capture_output=True, text=True, env=env).stdout

    def tree(*opts):
        entries = (e.split("\t", 1) for e in git("ls-tree", *opts, "-z", "--full-tree", rev).split("\0") if e)
        return {name: meta.split()[0] for meta, name in entries}
    links = sorted(n for n, mode in tree().items() if mode == "120000" and _is_root_charter(n))
    modes = tree("-r") if links else {}

    def resolve(name):
        todo, at, hops = [name], [], 0
        while todo:
            part = todo.pop(0)
            if part in ("", "."):
                continue
            if part == "..":
                if not at:
                    return None
                at.pop()
                continue
            at.append(part)
            here = "/".join(at)
            if modes.get(here) == "120000":
                hops += 1
                dest = git("show", f"{rev}:{here}")
                if hops > 40 or dest.startswith("/"):
                    return None
                at.pop()
                todo = dest.split("/") + todo
        here = "/".join(at)
        return here if modes.get(here) in ("100644", "100755") and here.lower().endswith(".md") else None
    targets = {}
    for name in links:
        target = resolve(name)
        if target:
            targets[name] = target
        else:
            log.warning("charter symlink %s in %s does not lead to a tracked .md file; not followed", name, path)
    return targets


def _hidden_targets(path, rev):
    """The symlinked charters' target files that the broker took out of a worktree cut at `rev`."""
    return set() if KEEP_REPO_INSTRUCTIONS else set(_charter_targets(path, rev or "HEAD").values())


def _hidden_charter(path, targets=()):
    """True for a charter the broker took out of the worktree, which a save must therefore leave out."""
    return not KEEP_REPO_INSTRUCTIONS and (_is_root_charter(path) or path in targets)


def _saved_pathspecs(targets=()):
    """The pathspecs of a save: everything but the hidden charters."""
    return (".",) if KEEP_REPO_INSTRUCTIONS else (
        ".", ":(top,exclude)CLAUDE.md", ":(top,exclude)AGENTS.md", f":(top,exclude,glob)*{_CHARTER_SUFFIX}",
        *(f":(top,exclude,literal){t}" for t in sorted(targets)))


def _salvage_exclude_globs():
    """WORKER_SALVAGE_EXCLUDE_GLOBS: new-file globs kept out of salvage and turn-cap WIP commits."""
    return [g.strip() for g in os.getenv("WORKER_SALVAGE_EXCLUDE_GLOBS", _SALVAGE_EXCLUDE_DEFAULT).split(",")
            if g.strip()]


def _wip_include_untracked():
    """WIP_INCLUDE_UNTRACKED (default on): stage never-added, non-ignored new files in a turn-cap WIP."""
    return os.getenv("WIP_INCLUDE_UNTRACKED", "1").strip().lower() not in ("0", "false", "no", "off")


def _wip_untracked_max_bytes():
    """WIP_UNTRACKED_MAX_BYTES: per-file size cap for new files in a turn-cap WIP; 0 means no cap."""
    raw = os.getenv("WIP_UNTRACKED_MAX_BYTES", "").strip()
    try:
        return max(0, int(raw)) if raw else WIP_UNTRACKED_MAX_BYTES_DEFAULT
    except ValueError:
        log.warning("WIP_UNTRACKED_MAX_BYTES=%r is not an integer; using %d", raw, WIP_UNTRACKED_MAX_BYTES_DEFAULT)
        return WIP_UNTRACKED_MAX_BYTES_DEFAULT


def _wip_untracked_split(path, env, targets=()):
    """Split the worktree's new, non-ignored files into (to_add, skipped[(path, reason)]).

    Gitignored files never appear (ls-files --exclude-standard), so they are neither added nor listed.
    Root charters and broker metadata are dropped silently: the broker made them, not the worker."""
    out = subprocess.run(_wt_argv(path, "ls-files", "-z", "--others", "--exclude-standard"),
                         check=True, capture_output=True, text=True, env=env).stdout
    globs, cap = _salvage_exclude_globs(), _wip_untracked_max_bytes()
    add, skipped = [], []
    for p in sorted(filter(None, out.split("\0"))):
        if _hidden_charter(p, targets) or p.startswith(".eph/"):
            continue
        if p.endswith("/"):                               # an embedded git repository, not a file
            skipped.append((p, "nested repository"))
        elif any(fnmatch.fnmatchcase(p, g) for g in globs):
            skipped.append((p, "excluded by WORKER_SALVAGE_EXCLUDE_GLOBS"))
        else:
            try:
                size = os.lstat(os.path.join(path, p)).st_size
            except OSError:
                continue                                  # vanished since listing
            if cap and size > cap:
                skipped.append((p, f"{size} bytes, over WIP_UNTRACKED_MAX_BYTES={cap}"))
            else:
                add.append(p)
    return add, skipped


def format_wip_skipped(skipped, limit=WIP_SKIPPED_LIST_MAX):
    """Plain-text list of new files a turn-cap WIP commit left out (commit message body, escalations)."""
    lines = [f"New files NOT saved by the turn-cap WIP save ({len(skipped)}):"]
    lines += [f"- {p} ({reason})" for p, reason in skipped[:limit]]
    if len(skipped) > limit:
        lines.append(f"- and {len(skipped) - limit} more")
    return "\n".join(lines)


def _safe(key):
    return re.sub(r"[^A-Za-z0-9._-]", "_", key)


def _ci_skip_opts(base_repo=None, path=None, base_ref=None, push_url=None):
    """With inference on, skip CI unless an allowlisted MR leaves the target's CI config unchanged.
    Resolve the entrypoint from live GitLab project metadata, then check the whole MR, including earlier
    fix rounds and recursively included local files. Unknown/external entrypoints or dependencies,
    YAML/git errors, and WIP pushes without an MR target keep
    `-o ci.skip`. Flag off: plain push, exactly as before. Never read the worker's uncommitted files."""
    import routing
    if not routing.repo_infer_enabled():
        return []
    skip = ["-o", "ci.skip"]
    if not (base_repo and path and base_ref and push_url):
        return skip
    import cd
    import urllib.parse
    project = urllib.parse.unquote(urllib.parse.urlsplit(push_url).path).strip("/")
    project = project[:-4] if project.endswith(".git") else project
    if base_repo not in routing.CODE_REPO_ALLOWLIST and not cd.repo_allowed(project):
        return skip
    import repo_catalog
    if urllib.parse.urlsplit(push_url).netloc != repo_catalog.GITLAB_HOST:
        return skip   # metadata from a different GitLab instance proves nothing about this push
    try:
        entrypoint = repo_catalog.ci_config_path(project)
        return [] if _ci_config_unchanged(path, base_ref, entrypoint) else skip
    except (OSError, ValueError, subprocess.CalledProcessError) as e:
        log.warning("ci skip: cannot establish unchanged CI config (%s) -> skip", type(e).__name__)
        return skip


def _ci_config_unchanged(path, base_ref, entrypoint):
    """Fail closed on anything we cannot resolve locally. Includes are relative to the repo root,
    even when nested. Inspect committed blobs at the merge base, never checkout files or symlinks.
    Remote/project/component includes can themselves include local files, so they are unknown too."""
    import fnmatch
    from site_env import _yaml_load, BrokerConfigError
    if (not isinstance(entrypoint, str) or not entrypoint or
            any(c in entrypoint for c in ("@", ":", "$", "\\", "*", "?", "[", "]"))):
        return False   # unknown, external (path@project or URL), or dynamic entrypoint
    entrypoint = entrypoint.lstrip("/")
    if not entrypoint or any(p in ("", ".", "..") for p in entrypoint.split("/")):
        return False
    env = _wt_env(path)
    def git(*args):
        # _git strips stdout, which would corrupt a first changed path starting with whitespace.
        return subprocess.run(_wt_argv(path, *args), check=True, capture_output=True, text=True, env=env).stdout
    base = _git(path, "merge-base", base_ref, "HEAD", env=env)
    if not _SHA_RE.fullmatch(base):
        return False
    changed = set(git("diff", *_NO_EXT_DIFF, *_SUBMODULE_VISIBLE, "--no-renames", "--name-only", "-z",
                      base, "HEAD", "--").split("\0")) - {""}
    entries = git("ls-tree", "-r", "-z", "--full-tree", base).split("\0")
    files = {}
    for entry in filter(None, entries):
        meta, name = entry.split("\t", 1)
        files[name] = meta.split()[0]
    pending, seen = [entrypoint], set()
    while pending:
        name = pending.pop()
        if name in changed:
            return False
        if name in seen:
            continue
        seen.add(name)
        if len(seen) > 150 or files.get(name) not in ("100644", "100755"):
            return False
        try:
            doc = _yaml_load(git("show", f"{base}:{name}")) or {}
        except BrokerConfigError:
            # PyYAML is optional; absent, invalid or unsupported YAML must not loosen the guard.
            return False
        if not isinstance(doc, dict):
            return False
        # Child-pipeline trigger:include is CI too, not just the top-level include list.
        nodes, visited, includes = [doc], set(), []
        while nodes:
            node = nodes.pop()
            if id(node) in visited:
                continue
            visited.add(id(node))
            if isinstance(node, dict):
                inc = node.get("include", [])
                includes.extend(inc if isinstance(inc, list) else [inc])
                nodes.extend(node.values())
            elif isinstance(node, list):
                nodes.extend(node)
        for inc in includes:
            if isinstance(inc, dict) and set(inc) <= {"local", "rules", "inputs"}:
                inc = inc.get("local")
            if not isinstance(inc, str) or not inc or "$" in inc or "://" in inc:
                return False
            pattern = inc.lstrip("/")
            # Reject ambiguous/dynamic patterns; fnmatch's * overmatches directories, which is safe.
            if any(p in (".", "..") for p in pattern.split("/")) or any(c in pattern for c in "{}[]()\\"):
                return False
            pattern = pattern.replace("**/", "*")   # also cover ** matching zero directory levels
            if any(fnmatch.fnmatchcase(p, pattern) for p in changed):
                return False
            matches = [p for p in files if fnmatch.fnmatchcase(p, pattern)]
            if not matches:
                return False
            pending.extend(matches)
    return True


def _push_cred_args(base_repo):
    """`-c credential.helper` args for the broad push token when REPO_PUSH_BROAD_CRED_ENABLED is on and
    `base_repo` is a catalog repo with no per-repo credential; [] otherwise (flag off: push exactly as before).
    Value-free: the args name the token env var, never its value."""
    import repo_catalog
    return repo_catalog.broad_cred_git_args_for_path(base_repo)


from site_env import push_host_of, push_hosts   # the ONLY hosts a worker branch may ever be pushed to (fail closed)


class PushTargetRefused(RuntimeError):
    """The resolved push URL is not https://<BROKER_PUSH_HOSTS>/..., so fail closed: nothing is pushed."""


def _gitlab_push_url(path, remote):
    """Fail closed: resolve `remote`'s EXPLICIT push URL in the worktree and return it only if it is
    https://<a BROKER_PUSH_HOSTS host>/<...>; otherwise raise PushTargetRefused BEFORE any push. The worker push used to
    go to whatever `origin` was, with ambient creds that include a GitHub token (one push went to a public
    upstream on github.com, which GitHub rejected with a 403). The remote's NAME proves nothing, so callers
    push to the returned URL, never to the remote name. ssh/file/other-host URLs, a port the allowlist does not
    name, and URLs with an embedded password (it would end up in argv), are refused too."""
    import urllib.parse
    try:
        url = _git(path, "remote", "get-url", "--push", remote, env=_wt_env(path))
    except subprocess.CalledProcessError:
        url = ""
    hosts = push_hosts()
    allowed = ", ".join(sorted(hosts)) or "nowhere (BROKER_PUSH_HOSTS unset)"
    try:
        u = urllib.parse.urlsplit(url)
        # u.password: a token embedded in the URL would land in the push argv -> refuse (creds come from helpers)
        ok = (u.scheme == "https" and push_host_of(u) in hosts and len(u.path) > 1
              and not u.password and all(0x20 < ord(c) < 0x7f for c in url))   # urlsplit drops tab/CR/LF
    except ValueError:
        ok = False
    if ok and _push_url_rewritten(path, url):            # `git push <url>` would rewrite it again
        raise PushTargetRefused(f"refusing to push: remote {remote!r} push URL is rewritten again on push "
                                f"(repo url.*.insteadOf/pushInsteadOf or a remote section names it); worker "
                                f"branches are pushed to {allowed} only")
    if not ok:
        shown = re.sub(r"//[^/@]*@", "//", url)          # never echo URL userinfo (could carry a token)
        raise PushTargetRefused(f"refusing to push: remote {remote!r} push URL {shown!r} is not "
                                f"an allowed https host (worker branches are pushed to {allowed} only)")
    return url


def _push_url_rewritten(path, url):
    """Would `git push <url>` push somewhere OTHER than `url`? `git push <url>` re-applies the repo's
    url.<base>.insteadOf / pushInsteadOf (a plain prefix match on the URL) and honours a `remote "<url>"`
    section, so a CHAINED redirect (insteadOf to a gitlab URL, then pushInsteadOf on that gitlab URL to
    elsewhere) passed get-url's single rewrite + the host check and then pushed elsewhere. True (refuse)
    when any insteadOf/pushInsteadOf value is a prefix of `url` (an EMPTY value is a prefix of every URL, as
    git treats it), when a `remote "<url>"` section exists, or when the config cannot be read (fail closed).
    Read under _wt_env, i.e. exactly the config the push loads."""
    r = subprocess.run(_wt_argv(path, "config", "-z", "--get-regexp", r"^(url\..*\.(push)?insteadof|remote\..*)$"),
                       capture_output=True, text=True, env=_wt_env(path))
    if r.returncode == 1:                                # no url.*/remote.* config at all
        return False
    if r.returncode != 0:
        return True
    for entry in (r.stdout or "").split("\0"):
        key, _, val = entry.partition("\n")
        low = key.lower()
        if low.startswith("url.") and (low.endswith(".insteadof") or low.endswith(".pushinsteadof")):
            if url.startswith(val):                      # empty val matches every URL -> fail closed
                return True
        elif key.startswith(f"remote.{url}.") and "." not in key[len(f"remote.{url}."):]:
            return True
    return False


# A code worker can Edit/Write anything in its cwd, including the worktree's `.git` FILE (the gitdir
# pointer). Repointed at a worker-made dir, the BROKER's own git calls there (publish_mr's credential-bearing
# push, save_wip's `add -A`, save_patch) would load worker-chosen config + hooks and run them as the broker
# user. Layers: (1) every broker git call carries these `-c` overrides (command-line config beats any repo
# config), so no hook (pre-push/pre-commit/post-rewrite...) and no fsmonitor command ever runs; (2) broker
# git calls IN A WORKER WORKTREE also run with _wt_env (no global/system config, ceiling at the worktree's
# parent), --no-ext-diff/--no-textconv on diffs and commit.gpgSign=false on the WIP commit; (3)
# WorktreeManager._checked() refuses to touch a worktree whose `.git` pointer no longer matches the one make()
# recorded (so the rest of a planted gitdir config never loads either). RESIDUAL (repo-local config the worker
# can still plant with exec, e.g. config.worktree filter.*.clean): docs/security-residual-same-uid.md.
_NO_REPO_CODE = ("-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false")
# A fetch or commit can start `git gc --auto`, which prunes worktree entries by itself: those older than three months
# whose folder is not visible from here. That can be somebody's checkout on another machine (WorktreeManager._drop).
KEEP_ENTRIES = ("-c", "gc.worktreePruneExpire=never")
_NO_EXT_DIFF = ("--no-ext-diff", "--no-textconv")        # a planted diff.external / textconv never runs
# Fix round 6 (M2): a committed .gitmodules `ignore = all` for a submodule (or a repo-local
# `diff.ignoreSubmodules=all`) makes plain `git diff` drop that path's ENTIRE diff entry - not just its
# `Subproject commit` hunk body, the whole `diff --git ...`/index/mode header too - so a worker-authored
# gitlink bump under such a path would be completely invisible to mr_diff, and so to EVERY review tier
# (routing.select_mr_review_tier never even sees the path, let alone its mode). `--ignore-submodules=none`
# overrides any such config for this one `git diff` invocation, command-line beating repo config the same
# way `_NO_REPO_CODE` does above; `--submodule=short` pins the body format to the `Subproject commit ...`
# shape routing._MODE_OR_LINK_RE matches (a config-set `diff.submodule=log` would otherwise swap it for a
# commit-log body the regex doesn't recognize).
_SUBMODULE_VISIBLE = ("--ignore-submodules=none", "--submodule=short")


class WorktreeTampered(RuntimeError):
    """The worktree's `.git` gitdir pointer changed since make() (or was never recorded), so the broker
    runs NO git there."""


def _gitdir_pointer(path):
    """The stripped contents of <path>/.git when it is a regular, non-symlink FILE (a linked worktree's
    `gitdir: ...` pointer); None for a missing/dir/symlink `.git`."""
    p = os.path.join(path, ".git")
    if os.path.islink(p) or not os.path.isfile(p):
        return None
    with open(p) as f:
        return f.read().strip()


def _wt_env(path):
    """Env for a broker git call inside a worker worktree. GIT_CONFIG_GLOBAL=/dev/null +
    GIT_CONFIG_NOSYSTEM=1: a worker-planted ~/.gitconfig (or system config) is not loaded; every setting the
    call needs (safe.directory, credentials, identity) is passed explicitly with -c instead.
    GIT_CEILING_DIRECTORIES=<worktree parent>: repo discovery never walks up into a parent repo."""
    env = dict(os.environ)
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
               GIT_CEILING_DIRECTORIES=os.path.dirname(os.path.abspath(path)))
    return env


def prune_safe_directories(roots):
    """One-time, explicit migration of stale global entries below operator-supplied worktree roots.

    Never run on spawn/teardown. Git's own config lock preserves unrelated settings; retry lock
    contention and report errors rather than silently dropping cleanup. Do not edit included files.
    """
    config = os.environ.get("GIT_CONFIG_GLOBAL")
    if config and os.path.realpath(config) == os.path.realpath(os.devnull):
        return 0
    roots = [os.path.abspath(root) for root in roots]
    result = subprocess.run(["git", "config", "--global", "--null", "--get-all", "safe.directory"],
                            capture_output=True, text=True)
    if result.returncode not in (0, 1):
        raise RuntimeError("safe-directory prune: cannot read global config")
    removed = 0
    for path in dict.fromkeys(result.stdout.split("\0")):
        if not os.path.isabs(path) or "*" in path:
            continue
        normalized = os.path.abspath(path)
        if not any(normalized != root and os.path.commonpath([normalized, root]) == root for root in roots):
            continue
        try:
            os.lstat(path)   # keep live entries, including dangling symlinks; refuse uncertain stat errors
        except FileNotFoundError:
            pass
        except OSError:
            continue
        else:
            continue
        for delay in (0, 0.05, 0.1, 0.2, 0.4):
            if delay:
                time.sleep(delay)
            result = subprocess.run(["git", "config", "--global", "--unset-all", "--fixed-value",
                                     "safe.directory", path], capture_output=True, text=True)
            if result.returncode in (0, 5):   # 5: another cleanup already removed this value
                removed += result.returncode == 0
                break
            if result.returncode != 4:       # 4: cannot lock/write config; bounded retry
                raise RuntimeError("safe-directory prune: global config update failed")
        else:
            raise RuntimeError("safe-directory prune: global config remains locked or unwritable; retry later")
    return removed


def _wt_cred_args(repo):
    """Credential `-c` args for a credentialed push run under _wt_env: the broad-token helper when
    it applies (unchanged), else _store_cred_args()."""
    return list(_push_cred_args(repo)) or _store_cred_args()


def _store_cred_args():
    """Credential `-c` args for a network git call run under _wt_env (which drops ~/.gitconfig, where
    the credential-store helper used to come from): the path-scoped ~/.git-credentials store (repo_catalog.CRED_FILE) that has_push_cred checks, with
    useHttpPath=true (the fleet store invariant) so only the per-repo entry matches. GET-ONLY: store/erase are
    no-ops, so a rejected push can never erase or rewrite a shared store line (a credential clobber).
    Value-free: names a helper + file path, never a secret."""
    import shlex
    import repo_catalog
    store = f"git credential-store --file={shlex.quote(repo_catalog.CRED_FILE)} get"
    helper = f'!f() {{ test "$1" = get || return 0; {store}; }}; f'
    return ["-c", "credential.helper=", "-c", f"credential.helper={helper}", "-c", "credential.useHttpPath=true"]


def _wt_identity_args(env=None):
    """Fallback identity for broker commits/rebases when the row did not supply an env identity.
    Read GLOBAL config only (`git config --global`, no worker repo config); fixed fallback.
    """
    if env and all(env.get(k) for k in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL",
                                        "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")):
        return []                       # the row's explicit environment already supplies both identities
    out = {}
    for k, dflt in (("user.name", "eph-broker"), ("user.email", "eph-broker@localhost")):
        r = subprocess.run(["git", "config", "--global", "--get", k], capture_output=True, text=True,
                           cwd=os.path.expanduser("~"))
        out[k] = (getattr(r, "stdout", "") or "").strip() or dflt
    return ["-c", f"user.name={out['user.name']}", "-c", f"user.email={out['user.email']}"]


def _wt_argv(path, *args):
    """Argv for a direct subprocess git call in a worker worktree (run it with env=_wt_env(path)):
    scoped safe.directory (the global list is not loaded under _wt_env) + _NO_REPO_CODE + KEEP_ENTRIES."""
    return ["git", "-c", f"safe.directory={path}", *_NO_REPO_CODE, *KEEP_ENTRIES, "-C", path, *args]


def _git(repo, *args, check=True, env=None, timeout=None):
    """Run `git -C repo <args>`, return stripped stdout. Value-free plumbing (no secrets in argv).

    `-c safe.directory=<repo>`, SCOPED to the exact path this call operates on, never a wildcard.

    Why it's needed: a worktree cut from a repo whose .git is owned by a DIFFERENT uid trips git's
    dubious-ownership guard. The infra repo is the case that matters: its .git is root-owned while workers
    run as the invoking user, so `git -C <worktree>` (which resolves through a .git FILE pointing at
    <repo>/.git/worktrees/...) refuses: 'detected dubious ownership' with exit 128. That killed every
    infra-targeted worker at the post-cut config step. The global safe.directory list
    covers the repo itself but not the per-task worktree path under ~/.cache, and pre-seeding a mutable
    global list per task is worse than scoping the exception to the one path in hand. This grants the
    exception to a path the broker itself just created or resolved, no broader than the call it wraps.

    Also carries _NO_REPO_CODE: the broker never runs repo hooks / an fsmonitor command, and KEEP_ENTRIES.
    Callers in a worker worktree pass env=_wt_env(path)."""
    r = subprocess.run(["git", "-c", f"safe.directory={repo}", *_NO_REPO_CODE, *KEEP_ENTRIES, "-C", repo, *args],
                       check=check, capture_output=True, text=True, env=env, timeout=timeout)
    return r.stdout.strip()


# Why git refused, by a phrase in its (LC_ALL=C) error text. Only these fixed sentences leave push_home_repo: the
# raw text can hold a URL or a credential helper's output. They also stay the same from run to run, so the caller can
# tell a repeated cause from a new one.
_REMOTE_FAILURES = (
    (("could not read Username", "could not read Password", "Authentication failed"),
     "the remote refused the login or no push credential matches"),
    (("(fetch first)", "(non-fast-forward)"), "the remote branch has commits this clone lacks"),
    (("protected branch", "hook declined", "not allowed to push"), "the remote does not allow this push"),
    (("Could not resolve host", "Failed to connect", "Connection timed out", "Connection refused"),
     "the remote could not be reached"),
    (("returned error: 403",), "the remote refused access (HTTP 403)"),     # last: a phrase above says more
)


def push_home_repo(path, remote="origin"):
    """Push the new commits of a worker's own persistent checkout to the remote's default branch, fast-forward only.

    Returns True when the remote branch is at the clone's commit: after a push, or when there was nothing to push.
    Returns False when another branch (or no branch) is checked out, so nothing was pushed. Raises PushTargetRefused or
    RuntimeError, with a text free of git output, when it could not push or the remote has commits the clone lacks.
    Never forces, deletes, creates a branch, fetches or merges. The remote is asked for its default branch and commit,
    because the clone's own refs/remotes can be stale or broken.
    """
    env = _wt_env(path)
    env.update(GIT_TERMINAL_PROMPT="0", LC_ALL="C")

    def run(*args):
        try:
            return subprocess.run(_wt_argv(path, *args), capture_output=True, text=True, env=env, timeout=120)
        except subprocess.TimeoutExpired:                # its text would name the whole command line
            raise RuntimeError("git timed out") from None

    def remote_run(what, *args):
        r = run(*_wt_cred_args(path), "-c", "push.followTags=false", "-c", "push.recurseSubmodules=no", *args)
        if r.returncode:
            raise RuntimeError(f"git {what} failed: " + next(
                (why for phrases, why in _REMOTE_FAILURES if any(p in r.stderr for p in phrases)),
                f"exit {r.returncode}"))
        return r.stdout

    push_url = _gitlab_push_url(path, remote)            # fail closed unless https://<BROKER_PUSH_HOSTS>/
    branch_ref = remote_sha = None
    listed = remote_run("ls-remote", "ls-remote", "--symref", push_url, "HEAD")
    for line in listed.splitlines():                     # "ref: refs/heads/main\tHEAD", then "<sha>\tHEAD"
        value, _, name = line.partition("\t")
        if name == "HEAD" and value.startswith("ref: refs/heads/"):
            branch_ref = value[len("ref: "):]
        elif name == "HEAD" and _SHA_RE.fullmatch(value):
            remote_sha = value
    if not branch_ref or not remote_sha:
        raise RuntimeError("the remote names no default branch with a commit")
    current = run("symbolic-ref", "--quiet", "HEAD").stdout.strip()
    if current != branch_ref:
        log.warning("push_home_repo %s: %s is checked out, not %s -> nothing pushed", path,
                    current or "no branch", branch_ref)
        return False
    head = run("rev-parse", "--verify", "--quiet", "HEAD^{commit}").stdout.strip()
    if not _SHA_RE.fullmatch(head):
        raise RuntimeError("the clone's HEAD is not a readable commit")
    if head == remote_sha:
        return True
    # Fails too when the clone does not have remote_sha at all: the remote moved on without it.
    if run("merge-base", "--is-ancestor", remote_sha, head).returncode:
        raise RuntimeError("the remote branch has commits this clone lacks")
    # The commit checked above, not HEAD: another worker may commit here meanwhile.
    remote_run("push", "push", *_ci_skip_opts(path, path, remote_sha, push_url), push_url, f"{head}:{branch_ref}")
    log.info("push_home_repo %s: pushed %s to %s", path, head[:12], branch_ref)
    return True


def _copy_repo_rules(path):
    """Keep cut-commit root charters readable without a harness auto-loading them.

    The reserved directory is ignored by git and copies are read-only, non-charter names.
    A symlinked charter is followed only inside the cut commit (_charter_targets), never on disk.
    Never overwrite an existing rules directory.
    """
    charters = [name for name in os.listdir(path) if _is_root_charter(name)]
    links = [name for name in charters if os.path.islink(os.path.join(path, name))]
    sources = {name: name for name in charters
               if name not in links and os.path.isfile(os.path.join(path, name))}
    if links:
        sources.update(_charter_targets(path))
    if not sources:
        return
    parent = os.path.join(path, ".eph")
    if os.path.islink(parent):
        raise ValueError("repo rules directory must not follow a .eph symlink")
    os.makedirs(parent, exist_ok=True)
    rules = os.path.join(path, _REPO_RULES_DIR)
    os.mkdir(rules)                       # fail closed on a tracked dir/file/symlink collision
    exclude = _git(path, "rev-parse", "--git-path", "info/exclude")
    if not os.path.isabs(exclude):
        exclude = os.path.join(path, exclude)
    os.makedirs(os.path.dirname(exclude), exist_ok=True)  # git init may use an empty template dir
    pattern = f"/{_REPO_RULES_DIR}/"
    with open(exclude, "a+") as f:
        f.seek(0)
        if pattern not in f.read().splitlines():
            f.write(f"\n{pattern}\n")
    for name, source in sources.items():
        # Read the git blob, not the live checkout, a checkout filter, or a symlink's target on disk.
        blob = subprocess.run(_wt_argv(path, "show", f"HEAD:{source}"), check=True,
                              capture_output=True, env=_wt_env(path)).stdout
        copy = os.path.join(rules, name + ".txt")
        with open(copy, "xb") as f:
            f.write(blob)
        os.chmod(copy, 0o444)


def strip_charter(path):
    """Remove root charters, and the files symlinked ones lead to, without a stageable tracked deletion."""
    removed, names = [], set()
    try:
        names = {name for name in os.listdir(path) if _is_root_charter(name)}
    except OSError as e:
        log.warning("charter strip listdir failed for %s: %s", path, e)
    if any(os.path.islink(os.path.join(path, name)) for name in names):
        names.update(_charter_targets(path).values())
    for name in sorted(names):
        fp = os.path.join(path, name)
        try:
            os.remove(fp)
            removed.append(name)
        except OSError as e:
            log.warning("could not strip charter %s: %s", fp, e)
    if removed:
        # Worktree-local index flags, not the shared base index. Fail the cut if protection fails:
        # exclusions on broker staging alone do not protect a worker's `commit -a` or `add -A`.
        tracked = subprocess.run(_wt_argv(path, "ls-files", "-z"), check=True, capture_output=True,
                                 text=True, env=_wt_env(path)).stdout.split("\0")
        hidden = sorted(set(removed) & set(tracked))
        if hidden:
            _git(path, "update-index", "--skip-worktree", "--", *hidden, env=_wt_env(path))
        log.info("stripped charter files from %s: %s", path, removed)
    return removed


class WorktreeManager:
    def __init__(self, base_repo, worktrees_root):
        self.base_repo = base_repo
        self.worktrees_root = worktrees_root
        # key -> (repo, path, cut_sha): the repo the worktree forks off, its path, and the sha it was cut
        # at. Tracked so remove()/publish() are correct even for a wiki route whose repo/root
        # differ from the defaults. cut_sha lets publish() tell "worker committed" from "no-op".
        self._made = {}
        # key -> the worktree's `.git` gitdir pointer as make() created it (see _checked()).
        self._gitdirs = {}
        self._git_identities = {}        # key -> row identity for broker WIP commits and wiki rebases
        self._identity_repos = {}        # key -> the checkout whose push policy applies, when cut from its clone
        self._wip_skipped = {}           # key -> [(path, reason)] new files the last save_wip left out

    def path_for(self, key, worktrees_root=None):
        # Long issue/repository subjects must not consume the AF_UNIX socket path budget.
        name = _safe(key) if len(_safe(key)) <= 24 else "w-" + hashlib.sha256(key.encode()).hexdigest()[:20]
        return os.path.join(worktrees_root or self.worktrees_root, name)

    def make(self, key, *, base_repo=None, worktrees_root=None, publish_ref=None, suppress_hooks=False,
             expect_sha=None, sleep=None, also_fetch=(), git_identity=None, identity_repo=None):
        """Create a worktree for `key` (see _make_once), return the path.

        git_identity = the row's GIT_AUTHOR_*/GIT_COMMITTER_* environment, retained for WIP commits
        and wiki rebase retries. Empty/unset preserves the legacy global identity fallback.

        identity_repo = the configured checkout when base_repo is a separate clone of it (sync_clone.py). Push
        credentials and the CI policy are looked up by that path; all git work stays in base_repo.

        also_fetch = extra branch names whose origin/<branch> tracking refs are refreshed (explicit refspec,
        best-effort: a failure only logs) before the cut, so a worker cut from a `base:` branch can
        `git merge origin/<default>` against a current ref. Nothing is fetched into the worktree's own branch.

        expect_sha (a full SHA or a >=7-hex prefix, e.g. the MR head): the cut SHA MUST match it. On a
        mismatch the worktree is removed, the branch refetched and the cut retried (CUT_SHA_RETRY_S); if it is still
        mismatched, CutShaMismatch is raised (worktree already removed), so a caller never works on the wrong tree.

        An expect_sha that is not 7-40 hex chars can never be verified, so CutShaMismatch is raised at once (fail
        closed, nothing cut). A git error during a cut attempt (e.g. the fetch) is retried like a mismatch, and if
        it keeps failing, CutShaMismatch is raised, so the caller takes its neutral skip path, not a generic failure."""
        for extra in (also_fetch or ()) if (base_repo or self.base_repo) else ():   # never `git -C ""`
            if not extra or extra == publish_ref:
                continue
            try:
                _fetch_branch_sha(base_repo or self.base_repo, "origin", extra)
            except (subprocess.CalledProcessError, OSError) as e:
                log.warning("worktree make key=%s: refresh of origin/%s failed (%s), continuing", key, extra,
                            (getattr(e, "stderr", "") or "").strip() or e)
        want = (expect_sha or "").strip().lower()
        if not want:
            return self._make_once(key, base_repo=base_repo, worktrees_root=worktrees_root,
                                   publish_ref=publish_ref, suppress_hooks=suppress_hooks, git_identity=git_identity,
                                   identity_repo=identity_repo)
        if not _SHA_RE.match(want):
            raise CutShaMismatch(f"worktree {key}: expected head {want!r} is not a 7-40 hex sha")
        sleep = sleep or time.sleep
        got = None
        for attempt, delay in enumerate((0, *CUT_SHA_RETRY_S), 1):
            if delay:
                sleep(delay)
            try:
                path = self._make_once(key, base_repo=base_repo, worktrees_root=worktrees_root,
                                       publish_ref=publish_ref, suppress_hooks=suppress_hooks, git_identity=git_identity,
                                       identity_repo=identity_repo)
            except subprocess.CalledProcessError as e:
                got = f"<git error: {(e.stderr or '').strip() or e}>"
                log.warning("worktree make key=%s: cut failed (attempt %d/%d): %s -> retry",
                            key, attempt, len(CUT_SHA_RETRY_S) + 1, got)
                self.remove(key)
                continue
            got = self.cut_sha(key) or ""
            if got.lower().startswith(want):
                return path
            log.warning("worktree make key=%s: cut sha %s != expected head %s (attempt %d/%d) -> refetch",
                        key, got, want, attempt, len(CUT_SHA_RETRY_S) + 1)
            self.remove(key)
        raise CutShaMismatch(f"worktree {key}: cut at {got}, expected head {want} after "
                             f"{len(CUT_SHA_RETRY_S) + 1} attempts")

    def _make_once(self, key, *, base_repo=None, worktrees_root=None, publish_ref=None, suppress_hooks=False,
                   git_identity=None, identity_repo=None):
        """Create a worktree for `key`, strip its charter, return the path.

        Default (read domain): a detached worktree off self.base_repo @ current HEAD, in
        self.worktrees_root.

        Route-aware for the wiki write worker: base_repo=wiki_repo_path,
        worktrees_root=worktree_base, publish_ref set -> the worktree is cut off the FRESH remote tip
        (explicit-refspec fetch of <publish_ref>, then detach at the SHA it stored), so every write starts from the
        true upstream and self-serialised cuts never need a rebase. suppress_hooks=True sets
        core.hooksPath=/dev/null in the worktree so the standing wiki post-commit auto-push CANNOT fire
        from inside the worker (the broker does the ONLY push, in publish())."""
        repo = base_repo or self.base_repo
        if not repo:   # `git -C ""` would act on the broker's own cwd; an unset repo is a refusal
            raise ValueError(f"worktree for {key}: no base repo configured (ANSIBLE_REPO / row repo unset)")
        root = worktrees_root or self.worktrees_root
        os.makedirs(root, exist_ok=True)
        path = self.path_for(key, root)
        sandbox.checkouts.add(os.path.realpath(path))    # before it exists: other launches must not search it
        # Make setup IDEMPOTENT. A KILLED prior run can leave a stale worktree DIR and/or a stale
        # `.git/worktrees` REGISTRATION for this path; the next `git worktree add` then dies exit-128
        # ("already exists" / "missing but registered"). Uses `repo` (the resolved base), so it is correct for
        # a code/wiki route whose repo differs from self.base_repo.
        self._drop(repo, path)
        if os.path.lexists(path):
            raise LeftoverWorktree(path)
        self._made.pop(key, None)                # drop any stale in-process tracking for this key
        self._gitdirs.pop(key, None)
        self._git_identities.pop(key, None)
        self._identity_repos.pop(key, None)
        if publish_ref:
            # freshen the upstream tip before the cut; cut from the SHA THIS fetch stored (explicit
            # refspec), never the shared, raceable FETCH_HEAD
            tip = _fetch_branch_sha(repo, "origin", publish_ref)
            self._add(repo, path, tip)
            _cut_desc = f"origin/{publish_ref}"
        else:
            # This used to cut straight off `repo`'s current checked-out HEAD with no fetch, so a
            # base repo nobody had pulled in a while handed the read-worker a STALE tree. Freshen
            # from origin/<the repo's current branch> first, mirroring the publish_ref lane above. A fetch
            # failure (offline, no `origin` remote, detached HEAD) is NOT fatal: fall back to the old
            # current-HEAD behaviour with a log.warning rather than hard-failing the spawn.
            base_ref = None
            try:
                branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD")
                if branch and branch != "HEAD":            # HEAD == detached; nothing sane to fetch by name
                    # cut from the SHA this fetch stored (explicit refspec), never the shared FETCH_HEAD
                    base_ref = _fetch_branch_sha(repo, "origin", branch)
                    _cut_desc = f"origin/{branch}"
            except subprocess.CalledProcessError as e:
                log.warning("worktree make key=%s: git fetch origin failed (%s); falling back to local HEAD",
                            key, (e.stderr or "").strip() or e)
            if base_ref:
                self._add(repo, path, base_ref)
            else:
                self._add(repo, path)   # fallback: current HEAD (fetch skipped/failed)
                _cut_desc = "local HEAD"
        # Worker git trust is injected by adapters.cc.worker_env for every harness.
        # No shared global config writes here: concurrent spawns must not race on ~/.gitconfig.lock.
        if suppress_hooks:
            # WORKTREE-LOCAL only: `git config core.hooksPath` without --worktree writes the SHARED repo
            # config, which would disable hooks for the base repo AND every standing bridge worktree (the
            # real wiki post-commit auto-push). extensions.worktreeConfig (idempotent, on the shared repo)
            # scopes --worktree writes to THIS ephemeral worktree, leaving the bridges' hooks intact.
            _git(repo, "config", "extensions.worktreeConfig", "true")
            _git(path, "config", "--worktree", "core.hooksPath", "/dev/null")
        if not KEEP_REPO_INSTRUCTIONS:
            _copy_repo_rules(path)         # readable inside the harness's worktree read_root
            strip_charter(path)            # charter-free cwd
        cut_sha = _git(path, "rev-parse", "HEAD")
        self._gitdirs[key] = _gitdir_pointer(path)   # recorded BEFORE the worker ever runs in `path`
        self._made[key] = (repo, path, cut_sha)
        self._git_identities[key] = dict(git_identity or {})
        if identity_repo:
            self._identity_repos[key] = identity_repo
        log.info("worktree cut key=%s base=%s sha=%s path=%s", key, _cut_desc, cut_sha, path)
        return path

    @staticmethod
    def _drop(repo, path):
        """Remove the worktree at exactly `path`: its folder and its entry in `repo`, whichever of them exist.

        Never `git worktree prune`: the repo can be shared with another account or another machine, and prune drops
        every entry whose folder is not visible from here, running or not.
        """
        # The form git records. Only the parent is resolved: a link at `path` itself could lead to another checkout,
        # and git would remove that one.
        parent, name = os.path.split(os.path.abspath(path))
        exact = os.path.join(os.path.realpath(parent), name)
        # Twice: git refuses a folder whose .git file is gone or changed, and takes the entry once the folder is gone.
        for _ in range(2):
            if repo and not os.path.islink(exact):
                # --force: the tree is dirty, we stripped tracked charter files. check=False: often not registered.
                _git(repo, "worktree", "remove", "--force", exact, check=False)
            if not os.path.exists(path):
                break
            shutil.rmtree(path, ignore_errors=True)

    @staticmethod
    def _add(repo, path, *ref):
        """`git worktree add`. The folder can also come back during the fetch, after the cleanup looked."""
        try:
            _git(repo, "worktree", "add", "--detach", path, *ref)
        except subprocess.CalledProcessError as e:
            if os.path.lexists(path):            # git removes what it created itself when it fails
                raise LeftoverWorktree(path, e) from e
            raise

    def remove(self, key):
        repo, path, _ = self._made.pop(key, (self.base_repo, self.path_for(key), None))
        self._gitdirs.pop(key, None)
        self._git_identities.pop(key, None)
        self._identity_repos.pop(key, None)
        self._wip_skipped.pop(key, None)
        import repo_companions
        repo_companions.prepare_remove(path)
        self._drop(repo, path)
        sandbox.checkouts.discard(os.path.realpath(path))

    def _policy_repo(self, key, repo):
        """The checkout whose push credentials and CI policy apply: `repo`, unless it is a separate clone."""
        return self._identity_repos.get(key, repo)

    def _checked(self, key):
        """(repo, path, cut_sha) for `key`, but only after verifying the worktree's `.git` pointer is
        still exactly what make() recorded. Raises WorktreeTampered (fail closed, no git run) if make() never
        recorded a pointer for `key` (unknown key / no regular `.git` file at the cut), or if the pointer
        changed, was removed, or became a dir/symlink."""
        repo, path, cut_sha = self._made.get(key, (self.base_repo, self.path_for(key), None))
        want = self._gitdirs.get(key)
        if want is None:
            raise WorktreeTampered(f"refusing git in {path}: no recorded gitdir pointer for key={key}")
        if _gitdir_pointer(path) != want:
            raise WorktreeTampered(f"refusing git in {path}: .git gitdir pointer changed since the cut "
                                   f"(key={key})")
        return repo, path, cut_sha

    def publish(self, key, *, publish_ref, remote="origin", retries=3):
        """Push the worker's committed worktree HEAD to <remote>/<publish_ref>.

        The worker is cred-free and its worktree has hooks suppressed, so THIS is the only push. If the
        worker made no commit (HEAD == the cut sha) it's a clean no-op and returns False. On a non-ff
        reject (a concurrent standing wiki-fs/wiki-git bridge push landed first; those don't take our
        per-repo lock) we fetch + rebase the single worker commit onto the new tip and retry, so the
        publish stays fast-forward-only. Raises on a genuine rebase conflict or exhausted retries, and
        PushTargetRefused (nothing pushed) unless `remote`'s push URL is https://<BROKER_PUSH_HOSTS>/."""
        repo, path, cut_sha = self._checked(key)        # fail closed on a repointed .git
        env = _wt_env(path)                              # no global/system config in the worker worktree
        env.update(self._git_identities.get(key, {}))
        if _git(path, "rev-parse", "HEAD", env=env) == cut_sha:
            log.info("publish key=%s: worker made no commit -> no-op", key)
            return False
        # Same fail-closed guard as publish_mr/save_wip: resolve once, BEFORE any push attempt, and
        # push the resolved allowlisted https URL, never the bare remote name.
        push_url = _gitlab_push_url(path, remote)
        cred = _store_cred_args()                        # ~/.gitconfig's store helper, made explicit
        for attempt in range(1, retries + 1):
            r = subprocess.run(_wt_argv(path, *cred, "push", push_url, f"HEAD:{publish_ref}"),
                               capture_output=True, text=True, env=env)
            if r.returncode == 0:
                log.info("publish key=%s: pushed HEAD -> %s/%s (attempt %d)", key, remote, publish_ref, attempt)
                return True
            log.warning("publish key=%s: push rejected (attempt %d): %s", key, attempt, r.stderr.strip())
            _git(path, *cred, "fetch", remote, publish_ref, env=env)
            rb = subprocess.run(_wt_argv(path, *_wt_identity_args(env), "-c", "commit.gpgSign=false",
                                         "rebase", f"{remote}/{publish_ref}"),
                                capture_output=True, text=True, env=env)
            if rb.returncode != 0:
                subprocess.run(_wt_argv(path, "rebase", "--abort"), capture_output=True, text=True, env=env)
                raise RuntimeError(f"wiki publish rebase conflict key={key}: {rb.stderr.strip()}")
        raise RuntimeError(f"wiki publish key={key}: push still rejected after {retries} rebase-retries")

    def publish_iteration(self, key, branch, *, mr_target_ref=None, include_inherited=False):
        """Fast-forward an EXISTING broker MR branch. Never create, overwrite, rebase or open an MR."""
        import routing
        refusal = routing.mr_iteration_refusal(branch)
        if refusal:
            raise ValueError(refusal)                    # even a no-op onto main must raise
        repo, path, cut_sha = self._checked(key)
        env = _wt_env(path)
        head = _git(path, "rev-parse", "HEAD", env=env)
        if head == cut_sha and not include_inherited:
            return None
        push_url = _gitlab_push_url(path, "origin")
        cred = _wt_cred_args(self._policy_repo(key, repo))
        # An explicit fetch must succeed: a missing branch is NOT a new-branch publish. Check ancestry
        # broker-side too; a worker that replaced HEAD must never turn a forced update into an iteration.
        _git(path, *cred, "fetch", push_url, f"refs/heads/{branch}", env=env)
        fetched = _git(path, "rev-parse", "--verify", "FETCH_HEAD^{commit}", env=env)
        _git(path, "merge-base", "--is-ancestor", fetched, "HEAD", env=env)
        # Bind the update to the exact fetched tip, not a mutable remote-tracking ref. An ordinary
        # push could recreate a branch deleted after fetch, or overwrite a concurrent rewind. The
        # lease rejects BOTH; the ancestry check above still forbids non-fast-forward updates.
        ci = _ci_skip_opts(self._policy_repo(key, repo), path,
                           f"refs/remotes/origin/{mr_target_ref}" if mr_target_ref else None, push_url)
        r = subprocess.run(_wt_argv(path, *cred, "push", *ci,
                                    f"--force-with-lease=refs/heads/{branch}:{fetched}", push_url,
                                    f"HEAD:refs/heads/{branch}"), capture_output=True, text=True, env=env)
        if r.returncode != 0:
            raise RuntimeError(f"MR iteration push failed: {r.stderr.strip()}")
        return branch

    def publish_mr(self, key, *, branch_prefix="eph/code-change", mr_target_ref="main", remote="origin",
                   continue_branch=None, include_inherited=False):
        """Publish a code change-proposer's committed HEAD as a FEATURE BRANCH for an
        MR, NEVER a push to `mr_target_ref` (main). This is the human-gated code contract: the worker's diff
        lands on a fresh eph branch on the remote; opening the actual MR (GitLab API, token side) is
        a separate step. Returns the pushed branch name, or None on a no-op (worker made no commit).

        continue_branch (a `continue-mr:` fix round, worktree cut FROM that branch) -> push HEAD back
        onto that EXISTING branch instead of a fresh one, so its open MR updates in place. Plain push, never
        forced: a branch that moved since the cut is rejected (non-fast-forward) and raises. The branch is
        re-checked against routing.continue_mr_refusal here too (only broker-created branches; never the target).

        include_inherited is broker-only: a successful continuation may verify its inherited WIP without
        needing another edit/commit. Its original target still receives the full diff for normal review.

        SECURITY INVARIANT: the ONLY ref this method ever pushes to is a fresh
        `<branch_prefix>/...` feature branch (or an eligible continue_branch). It must NEVER push to
        mr_target_ref, since that would auto-deploy unreviewed code. The assert below makes that invariant executable."""
        repo, path, cut_sha = self._checked(key)        # fail closed on a repointed .git
        env = _wt_env(path)                              # no global/system config in the worker worktree
        if _git(path, "rev-parse", "HEAD", env=env) == cut_sha and not include_inherited:
            log.info("publish_mr key=%s: worker made no commit -> no-op", key)
            return None
        head = _git(path, "rev-parse", "HEAD", env=env)
        # Last gate before branch publication / MR-open. Never infer permission from ticket prose:
        # intentional charter removals need a separate, human-controlled publication path.
        # Check the full MR when its target is available (including earlier fix-round commits),
        # and always check changes since the cut, even when the target ref is unavailable locally.
        refs = [cut_sha]
        target = f"refs/remotes/{remote}/{mr_target_ref}"
        target_exists = subprocess.run(_wt_argv(path, "show-ref", "--verify", "--quiet", target),
                                       capture_output=True, text=True, env=env)
        if target_exists.returncode == 0:
            refs.append(target)
        elif target_exists.returncode != 1:
            raise RuntimeError("code publish_mr: cannot verify MR target for charter deletion guard")
        for ref in refs:
            deleted = _git(path, "diff", *_NO_EXT_DIFF, "--no-renames", "--diff-filter=D",
                           "--name-only", "-z", f"{ref}...{head}", "--", env=env).split("\0")
            targets = set(_charter_targets(path, ref).values())
            charters = [name for name in deleted if _is_root_charter(name) or name in targets]
            if charters:
                raise ValueError(f"code publish_mr key={key}: refusing root charter deletions: {charters!r}")
        if continue_branch:
            import routing
            refusal = routing.continue_mr_refusal(continue_branch, mr_target_ref)
            if refusal:
                raise ValueError(f"code publish_mr key={key}: {refusal}")
            branch = continue_branch
        else:
            branch = f"{branch_prefix}/{_safe(key)}-{head[:8]}"
        assert branch != mr_target_ref and not mr_target_ref.endswith(f"/{branch}"), \
            f"refusing to publish onto the MR target ref {mr_target_ref!r} (code MRs push a feature branch only)"
        push_url = _gitlab_push_url(path, remote)        # fail closed unless https://<BROKER_PUSH_HOSTS>/
        repo = self._policy_repo(key, repo)
        ci = _ci_skip_opts(repo, path, f"refs/remotes/{remote}/{mr_target_ref}", push_url)
        r = subprocess.run(_wt_argv(path, *_wt_cred_args(repo), "push", *ci, push_url,
                                    f"HEAD:refs/heads/{branch}"), capture_output=True, text=True, env=env)
        if r.returncode != 0:
            raise RuntimeError(f"code publish_mr key={key}: feature-branch push failed: {r.stderr.strip()}")
        # Branch is up on the remote = the reviewable deliverable. Opening the MR (branch -> mr_target_ref) is
        # a separate step (it needs the repo's API token). Surfaced here so an operator can open it (or wire the API).
        log.info("publish_mr key=%s: pushed feature branch %s/%s (target %s) -> MR-open is lane-b",
                 key, remote, branch, mr_target_ref)
        return branch

    def capped_commit_ready(self, key):
        """True iff a stopped code worker left a CLEAN commit ahead of the cut.

        Ignore never-staged untracked scratch and stripped charters, but reject staged additions and
        all tracked content edits. Regular-file executable-bit-only diffs are logged and ignored;
        publication pushes only HEAD, never those mode changes or untracked files. Read-only, never
        raises: any git failure -> False (the caller falls back to WIP recovery).
        """
        try:
            repo, path, cut_sha = self._checked(key)
            env = _wt_env(path)
            head = _git(path, "rev-parse", "HEAD", env=env)
            if not cut_sha or not int(_git(path, "rev-list", "--count", f"{cut_sha}..{head}", env=env)):
                return False
            paths = _saved_pathspecs(_hidden_targets(path, cut_sha))
            st = subprocess.run(_wt_argv(path, "status", "--porcelain", "--untracked-files=no",
                                         "--ignore-submodules=none", "--", *paths),
                                capture_output=True, text=True, env=env)
            if st.returncode != 0:
                return False
            if not st.stdout.strip():
                return True
            mode_diffs = []
            # Summary alone hides content changes on a chmod'd file. Accept only complete mode-only
            # patches, checking index and worktree separately so cancelling content edits cannot pass.
            for staged in ((), ("--cached",)):
                diff = subprocess.run(_wt_argv(path, "diff", *staged, *_NO_EXT_DIFF, *_SUBMODULE_VISIBLE,
                                              "--no-renames", "--binary", "--", *paths),
                                      check=True, capture_output=True, env=env).stdout
                if diff:
                    if not re.fullmatch(rb"(?:diff --git [^\n]+\nold mode (?:100644|100755)\n"
                                        rb"new mode (?:100644|100755)\n)+", diff):
                        return False
                    mode_diffs.append(diff)
            if not mode_diffs:
                return False                            # dirty status without an understood diff
            log.info("capped_commit_ready key=%s: dropped uncommitted mode diff (publishing HEAD only): %s",
                     key, b"".join(mode_diffs).decode("utf-8", errors="replace").strip())
            return True
        except Exception as e:
            log.warning("capped_commit_ready key=%s: %s -> False", key, e)
            return False

    def save_commits(self, key, remote="origin"):
        """Preserve an unsuccessful worker's existing commits, never its index or working tree.

        Always use a separate ticket WIP branch: an existing MR head must not be updated with incomplete
        work, even on a continue-MR/iteration run. The create-only lease also protects against races.
        No commit, rebase or identity rewrite occurs. Return branch/SHA/links, or None without new commits.
        On publication failure, save a self-contained bundle outside the worktree and name it, the branch
        and HEAD in the error so teardown cannot silently lose the only copy of the commits.
        """
        import urllib.parse
        repo, path, cut_sha = self._checked(key)
        env = _wt_env(path)
        env.update(self._git_identities.get(key, {}))
        head = _git(path, "rev-parse", "HEAD", env=env)
        if not cut_sha or not int(_git(path, "rev-list", "--count", f"{cut_sha}..{head}", env=env)):
            return None
        branch = f"eph/{_safe(key)}-{head}-wip"
        ref = f"refs/heads/{branch}"
        try:
            push_url = _gitlab_push_url(path, remote)
            cred = _wt_cred_args(self._policy_repo(key, repo))
            existing = subprocess.run(_wt_argv(path, *cred, "ls-remote", "--heads", push_url, ref),
                                      check=True, capture_output=True, text=True, env=env, timeout=60).stdout.strip()
            if existing and existing.split() != [head, ref]:
                raise RuntimeError("refusing to overwrite existing WIP branch")
            if not existing:
                r = subprocess.run(_wt_argv(path, *cred, "push", *_ci_skip_opts(),
                                            f"--force-with-lease={ref}:", push_url, f"{head}:{ref}"),
                                   capture_output=True, text=True, env=env, timeout=60)
                if r.returncode != 0:
                    raise RuntimeError(f"branch push failed: {r.stderr.strip()}")
        except Exception as e:
            try:
                out_dir = os.path.join(os.path.dirname(path), "_patches")
                os.makedirs(out_dir, exist_ok=True)
                bundle = os.path.join(out_dir, f"{_safe(key)}-{head}.bundle")
                _git(path, "bundle", "create", bundle, "HEAD", env=env, timeout=60)
                backup = f"commits saved to bundle {bundle}"
            except Exception as bundle_error:
                backup = f"bundle save FAILED: {bundle_error}"
            error_class = PushTargetRefused if isinstance(e, PushTargetRefused) else RuntimeError
            raise error_class(f"save_commits key={key} branch={branch} sha={head}: {e}; "
                              f"{(getattr(e, 'stderr', '') or '').strip()}; {backup}") from e
        # Build browser links from the validated push destination, without any URL username.
        u = urllib.parse.urlsplit(push_url)
        project_path = u.path[:-4] if u.path.endswith(".git") else u.path.rstrip("/")
        web = urllib.parse.urlunsplit((u.scheme, push_host_of(u), project_path, "", ""))
        log.info("save_commits key=%s: preserved %s on %s", key, head, branch)
        return {"branch": branch, "sha": head,
                "branch_url": f"{web}/-/tree/{urllib.parse.quote(branch, safe='')}",
                "commit_url": f"{web}/-/commit/{head}"}

    def salvage(self, key, remote="origin"):
        """Snapshot killed code work, including new source files, on an unreviewed WIP branch.

        Use a private index so partially staged work and stripped charters cannot leak into the
        snapshot. Scratch globs apply only to new paths, never to edits/deletions of tracked code.
        Reuse save_commits' create-only push, URL guard and offline bundle fallback. No MR effects.
        """
        repo, path, cut_sha = self._checked(key)
        env = _wt_env(path)
        env.update(self._git_identities.get(key, {}))

        def names(*args):
            out = subprocess.run(_wt_argv(path, *args), check=True, capture_output=True, text=True, env=env)
            return set(filter(None, out.stdout.split("\0")))
        try:
            # Enumeration still reads the worker's index, which may be corrupt after a kill.
            # Keep it under the same checkpoint recovery guard as snapshot creation.
            tracked = names("ls-tree", "-r", "--name-only", "-z", "HEAD")
            candidates = tracked | names("ls-files", "-z", "--cached", "--others", "--exclude-standard")
            globs = _salvage_exclude_globs()
            targets = _hidden_targets(path, cut_sha)
            paths = sorted(p for p in candidates if not _hidden_charter(p, targets)
                and not p.startswith(".eph/")
                and (p in tracked or (os.path.lexists(os.path.join(path, p))
                                     and not any(fnmatch.fnmatchcase(p, g) for g in globs))))
            with tempfile.TemporaryDirectory(prefix="salvage-index-", dir=os.path.dirname(path)) as d:
                env["GIT_INDEX_FILE"] = os.path.join(d, "index")
                _git(path, "read-tree", "HEAD", env=env)
                for start in range(0, len(paths), 100):
                    # -f preserves deliberately staged ignored additions, without sweeping up ignored
                    # untracked files (which ls-files --exclude-standard omitted).
                    _git(path, "--literal-pathspecs", "add", "-f", "-A", "--", *paths[start:start + 100], env=env)
                # An enumerated file (in HEAD or the worker's index) may now be a directory, causing add
                # to recurse. Enforce the allowlist on the snapshot, not just its input pathspecs; retain
                # all HEAD paths so exclusions never discard tracked edits/deletions or stripped charters.
                unexpected = sorted(names("ls-files", "-z") - tracked - set(paths))
                for start in range(0, len(unexpected), 100):
                    _git(path, "update-index", "--force-remove", "--", *unexpected[start:start + 100], env=env)
                staged = subprocess.run(_wt_argv(path, "diff", "--cached", "--quiet", *_NO_EXT_DIFF),
                                        capture_output=True, env=env)
                if staged.returncode not in (0, 1):
                    raise RuntimeError("salvage: cannot inspect snapshot index")
                if staged.returncode == 1:
                    _git(path, *_wt_identity_args(env), "-c", "commit.gpgSign=false", "commit", "-q", "--no-verify",
                         "-m", f"WIP: unreviewed wall-clock salvage ({key})", env=env)
        except Exception as e:
            # A snapshot failure must not lose earlier checkpoints. Publication below already bundles
            # on push failure, so recover here only before that push, never retry a failed push.
            saved = self.save_commits(key, remote=remote)
            receipt = (f"existing commits saved on {saved['branch']} at {saved['sha']}" if saved else
                       "no existing commits to save")
            raise RuntimeError(f"salvage snapshot failed: {e}; {receipt}") from e
        env.pop("GIT_INDEX_FILE", None)
        saved = self.save_commits(key, remote=remote)
        if saved:
            saved["files"] = sorted(names("diff", "--name-only", "-z", *_NO_EXT_DIFF, cut_sha, "HEAD"))
        return saved

    def save_wip(self, key, remote="origin"):
        """A turn-capped code worker's work-in-progress must survive teardown. Commit any
        uncommitted edits as a WIP commit, then push HEAD (incl. any unpushed worker commits) to a fresh
        `eph/<key>-wip-<sha8>` branch. Branch ONLY; the caller opens NO MR (incomplete work is never put up
        for review/merge). The stripped charter files (strip_charter) are excluded so the WIP commit never
        records their deletion. Returns the pushed branch, or None when there is nothing to save (clean tree
        AND HEAD == the cut sha). Raises on a git/push failure; the caller logs it and continues teardown.

        Staging: `git add -u` for tracked edits and deletions (a file the worker already `git add`ed stays
        staged), plus, with WIP_INCLUDE_UNTRACKED (default on), brand-new files the worker never added.
        Only files git does not ignore are candidates (`ls-files --others --exclude-standard`), so
        gitignored scratch never ships. Root charters and broker metadata (.eph/) are dropped silently;
        WORKER_SALVAGE_EXCLUDE_GLOBS matches, nested repositories and files over WIP_UNTRACKED_MAX_BYTES
        are skipped AND listed in the WIP commit message and via wip_skipped(key) for the caller's
        escalation, so nobody mistakes a partial branch for a complete one."""
        repo, path, cut_sha = self._checked(key)        # fail closed on a repointed .git
        env = _wt_env(path)                              # no global/system config in the worker worktree
        env.update(self._git_identities.get(key, {}))
        self._wip_skipped.pop(key, None)
        targets = _hidden_targets(path, cut_sha)
        _git(path, "add", "-u", "--", *_saved_pathspecs(targets), env=env)
        skipped = []
        if _wip_include_untracked():
            add, skipped = _wip_untracked_split(path, env, targets)
            for start in range(0, len(add), 100):
                _git(path, "--literal-pathspecs", "add", "--", *add[start:start + 100], env=env)
        self._wip_skipped[key] = skipped
        staged = subprocess.run(_wt_argv(path, "diff", "--cached", "--quiet", *_NO_EXT_DIFF),
                                capture_output=True, text=True, env=env)
        if staged.returncode == 1:                       # 1 = staged changes present (0 = none)
            message = f"WIP: turn-cap save ({key})"
            if skipped:
                message += "\n\n" + format_wip_skipped(skipped)
            # Identity passed explicitly (_wt_env drops ~/.gitconfig); never run a planted gpg.program
            _git(path, *_wt_identity_args(env), "-c", "commit.gpgSign=false",
                 "commit", "-q", "--no-verify", "-m", message, env=env)
        head = _git(path, "rev-parse", "HEAD", env=env)
        if head == cut_sha:
            log.info("save_wip key=%s: nothing to save (clean, no commits)", key)
            return None
        branch = f"eph/{_safe(key)}-wip-{head[:8]}"
        push_url = _gitlab_push_url(path, remote)        # fail closed unless https://<BROKER_PUSH_HOSTS>/
        cred = _wt_cred_args(self._policy_repo(key, repo))
        r = subprocess.run(_wt_argv(path, *cred, "push", *_ci_skip_opts(), push_url,
                                    f"HEAD:refs/heads/{branch}"), capture_output=True, text=True, env=env)
        if r.returncode != 0:
            raise RuntimeError(f"save_wip key={key}: WIP branch push failed: {r.stderr.strip()}")
        log.info("save_wip key=%s: pushed WIP branch %s/%s (%d new file(s) skipped)",
                 key, remote, branch, len(skipped))
        return branch

    def wip_skipped(self, key):
        """[(path, reason)] of new files the last save_wip(key) left out of its WIP commit."""
        return list(self._wip_skipped.get(key, ()))

    def save_patch(self, key):
        """A worker that edited files but made NO commit (e.g. its commit was refused) would lose that
        work when the worktree is removed. Write its uncommitted changes (incl. new files; not the charter
        strip) as a `git diff` patch to <worktrees_root>/_patches/<key>-<cut8>.patch, OUTSIDE the worktree so
        it survives removal. Returns the patch path, or None when there is nothing uncommitted. Local only:
        no push, no commit. Raises on a git/IO failure (the caller logs it)."""
        repo, path, cut_sha = self._checked(key)        # fail closed on a repointed .git
        env = _wt_env(path)                              # no global/system config in the worker worktree
        _git(path, "add", "-A", "--", *_saved_pathspecs(_hidden_targets(path, cut_sha)), env=env)
        diff = subprocess.run(_wt_argv(path, "diff", "--cached", "--binary", *_NO_EXT_DIFF),
                              check=True, capture_output=True, env=env).stdout   # bytes (non-UTF-8 files)
        if not diff.strip():
            return None
        out_dir = os.path.join(os.path.dirname(path), "_patches")
        os.makedirs(out_dir, exist_ok=True)
        out = os.path.join(out_dir, f"{_safe(key)}-{(cut_sha or 'nohead')[:8]}.patch")
        with open(out, "wb") as f:
            f.write(diff)
        log.info("save_patch key=%s: uncommitted worker edits saved to %s", key, out)
        return out

    def cut_sha(self, key):
        """The HEAD SHA `key`'s worktree was cut at (None if unknown); CD pins its merge to it."""
        return (self._made.get(key) or (None, None, None))[2]

    def head_sha(self, key):
        """The worktree's current HEAD SHA (what publish_mr pushed), None on any error. Never raises."""
        try:
            _, path, _ = self._checked(key)
            return _git(path, "rev-parse", "HEAD", env=_wt_env(path)) or None
        except Exception as e:
            log.warning("head_sha key=%s failed: %s", key, e)
            return None

    def mr_diff(self, key, target_ref, remote="origin", backoff_s=None, sleep=None):
        """MR reviewer: broker-side MR diff. Fetch the target ref into the review worktree, return
        the THREE-DOT diff (changes on the MR branch since it diverged from target). The review worktree is
        already checked out at the MR SOURCE branch (make(publish_ref=source_branch)); this adds the target
        as FETCH_HEAD and diffs FETCH_HEAD...HEAD. Read-only plumbing; NEVER raises into the turn (returns
        '' on failure so the review still runs on the files the worker can Read).

        An empty result right after MR open once made the reviewer BLOCK a full change ("not implemented").
        So an empty/failed attempt (a) falls back to the BASE repo's fetch of the target (the same credentials
        make() just cut the source branch with) and a local merge-base diff vs the worktree HEAD, and (b) is
        retried with backoff (MR_DIFF_BACKOFF_S, ~5 min total). '' only when every attempt is
        empty; the caller then SKIPS the review rather than reviewing the base tree.

        If the worktree HEAD is already contained in the target (cut SHA == merge-base, e.g. a cut at the
        target's sha instead of the MR head) no amount of waiting yields a diff, so it returns '' at once, no backoff."""
        try:
            repo, path, _ = self._checked(key)          # a tampered worktree is never retried
        except Exception as e:
            log.warning("mr_diff key=%s failed: %s", key, e)
            return ""
        sleep = sleep or time.sleep
        delays = MR_DIFF_BACKOFF_S if backoff_s is None else backoff_s
        for attempt, delay in enumerate((0, *delays), 1):
            if delay:
                sleep(delay)
            diff = self._mr_diff_once(key, repo, path, target_ref, remote)
            if diff.strip():
                if attempt > 1:
                    log.info("mr_diff key=%s: non-empty diff on attempt %d", key, attempt)
                return diff
            log.warning("mr_diff key=%s: empty diff on attempt %d/%d", key, attempt, len(delays) + 1)
            if attempt == 1 and self._head_is_merge_base(key, repo, path, target_ref, remote):
                log.warning("mr_diff key=%s: worktree HEAD is the merge-base with %s (cut at the target, not "
                            "the MR head) -> diff unavailable, no retries", key, target_ref)
                return ""
        return ""

    def _head_is_merge_base(self, key, repo, path, target_ref, remote):
        """True iff the worktree HEAD is an ancestor of (or equal to) the target tip, i.e. HEAD ==
        merge-base(HEAD, target): the three-dot diff is empty by construction. Never raises; False on error."""
        try:
            base = _fetch_branch_sha(repo, remote, target_ref)
            r = subprocess.run(_wt_argv(path, "merge-base", "--is-ancestor", "HEAD", base),
                               capture_output=True, text=True, env=_wt_env(path))
            return r.returncode == 0
        except Exception as e:
            log.warning("mr_diff key=%s merge-base check failed: %s", key, e)
            return False

    def _mr_diff_once(self, key, repo, path, target_ref, remote):
        """One mr_diff attempt: the worktree fetch + three-dot diff, then (if that failed or came back
        empty) the base-repo fetch + `<target sha>...HEAD` diff. Never raises; '' when both are empty/fail.

        `-c core.quotepath=false`: without it, git C-quotes (octal-escapes) any non-ASCII byte in a
        `diff --git a/X b/X` path header, which breaks routing._diff_paths' plain-text parse of changed
        paths (the tiered MR review's `select_mr_review_tier` reads those headers to pick quick/full).
        Forcing it off means the header always carries the literal path, same as `--name-only -z` would."""
        env = _wt_env(path)
        try:
            _git(path, *_store_cred_args(), "fetch", remote, target_ref, env=env)
            diff = _git(path, "-c", "core.quotepath=false", "diff", *_NO_EXT_DIFF, *_SUBMODULE_VISIBLE,
                        "FETCH_HEAD...HEAD", env=env)
            if diff.strip():
                return diff
        except Exception as e:
            log.warning("mr_diff key=%s worktree fetch/diff failed: %s", key, e)
        try:                                             # local fallback: base repo shares the object db
            base = _fetch_branch_sha(repo, remote, target_ref)   # not the shared FETCH_HEAD
            return _git(path, "-c", "core.quotepath=false", "diff", *_NO_EXT_DIFF, *_SUBMODULE_VISIBLE,
                        f"{base}...HEAD", env=env)
        except Exception as e:
            log.warning("mr_diff key=%s base-repo fallback failed: %s", key, e)
            return ""


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="One-time cleanup of legacy worktree safe.directory entries")
    parser.add_argument("--prune-safe-directories", nargs="+", required=True, metavar="WORKTREE_ROOT",
                        help="remove only nonexistent entries below these worktree roots")
    args = parser.parse_args()
    print("Removed %s stale safe.directory values" % prune_safe_directories(args.prune_safe_directories))

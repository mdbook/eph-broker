#!/usr/bin/env python3
"""sync_clone.py: cut granted workers away from the live checkout that a docker sync updates.

The write relay's `docker-rw.sh sync` trusts EPH_WRITE_DOCKER_SYNC_REPO and its `.git`. A worktree cut from that
checkout shares the `.git`, so its worker could write what the sync trusts, and the relay rightly refuses it.
While the setting is on, a granted worker for that repo is cut from a separate clone the broker owns instead.

The clone comes from the checkout's origin over a real transport, never from the checkout itself: a local clone
hardlinks its object files, so the two would still share them.
Broken clones stay in place unless their own metadata rules out every live worktree without redirection.
"""
import hashlib, logging, os, re, stat, subprocess, tempfile, time

import sandbox
from worktree import _git

log = logging.getLogger("eph-broker.sync-clone")

CLONE_TIMEOUT_S = 600
# Repo-local settings the broker's fetch, push and commits read. Refreshed from the live checkout at each cut.
_COPIED_CONFIG = ("remote.origin.url", "remote.origin.pushurl", "user.name", "user.email")


class SyncCloneError(RuntimeError):
    """The separate clone cannot be used, so no worker is cut. The text is safe for a ticket comment."""


def redact(text):
    """Never repeat URL userinfo, which could hold a token."""
    return re.sub(r"//[^/@\s]*@", "//", str(text))


def clone_root():
    """Short by default: worker temp dirs sit beside the worktrees, and unix socket paths are limited."""
    root = os.path.expanduser(os.getenv("EPH_WRITE_DOCKER_SYNC_CLONE_ROOT") or "~/.cache/ew/s")
    if not os.path.isabs(root):
        raise SyncCloneError("EPH_WRITE_DOCKER_SYNC_CLONE_ROOT must be an absolute path")
    return os.path.realpath(root)


def _overlaps(a, b):
    return a == b or a.startswith(b + os.sep) or b.startswith(a + os.sep)


def cut_base(repo, worktrees_root):
    """-> (repo to cut a GRANTED worker's worktree from, root to put it in), both unchanged unless they overlap
    the sync target. Call under the repo's lock. Raises SyncCloneError when the separate clone is unavailable."""
    live = os.path.expanduser(os.getenv("EPH_WRITE_DOCKER_SYNC_REPO", ""))
    if not repo or not os.path.isabs(live):     # unset or unusable: the relay refuses the sync itself
        return repo, worktrees_root
    live = os.path.realpath(live)
    try:
        gitdir = sandbox.gitdir(repo) or repo
    except OSError:                             # includes SandboxError, for a symlink .git
        gitdir = os.path.join(repo, ".git")
    shared_repo = any(_overlaps(os.path.realpath(p), live) for p in (repo, gitdir))
    shared_root = _overlaps(os.path.realpath(worktrees_root), live)
    if not shared_repo and not shared_root:
        return repo, worktrees_root
    root = clone_root()
    if _overlaps(root, live):
        raise SyncCloneError("EPH_WRITE_DOCKER_SYNC_CLONE_ROOT must be outside EPH_WRITE_DOCKER_SYNC_REPO")
    try:
        os.makedirs(root, mode=0o700, exist_ok=True)
        return (_ensure(repo, root) if shared_repo else repo,
                os.path.join(root, "w") if shared_root else worktrees_root)
    except (OSError, subprocess.SubprocessError) as e:
        why = (getattr(e, "stderr", "") or "").strip()[:300] or type(e).__name__
        raise SyncCloneError(f"the separate clone for granted workers is unavailable ({redact(why)})") from e


def _usable(clone):
    """A real directory with its own real .git. A `commondir` file would redirect git to another repo's data."""
    dotgit = os.path.join(clone, ".git")
    if (os.path.islink(clone) or os.path.islink(dotgit) or not os.path.isdir(dotgit)
            or os.path.lexists(os.path.join(dotgit, "commondir"))):
        return False
    try:
        return os.path.realpath(_git(clone, "rev-parse", "--absolute-git-dir", timeout=30)) == os.path.realpath(dotgit)
    except subprocess.CalledProcessError:
        return False


def _refuse_live_worktrees(clone):
    """Do not move shared git data while a worktree exists, or when its metadata cannot be checked safely."""
    unsafe = "cannot replace the broken clone: its worktree metadata cannot be checked safely"
    try:
        dotgit = os.path.join(clone, ".git")
        if not stat.S_ISDIR(os.lstat(clone).st_mode) or not stat.S_ISDIR(os.lstat(dotgit).st_mode):
            raise SyncCloneError(unsafe)
        names = os.listdir(dotgit)
        if "commondir" in names:
            raise SyncCloneError(unsafe)
        if "worktrees" not in names:
            return
        worktrees = os.path.join(dotgit, "worktrees")
        if not stat.S_ISDIR(os.lstat(worktrees).st_mode):
            raise SyncCloneError(unsafe)
        for name in os.listdir(worktrees):
            entry = os.path.join(worktrees, name)
            if not stat.S_ISDIR(os.lstat(entry).st_mode):
                raise SyncCloneError(unsafe)
            gitdir = os.path.join(entry, "gitdir")
            if not stat.S_ISREG(os.lstat(gitdir).st_mode):
                raise SyncCloneError(unsafe)
            with open(gitdir) as f:
                path = f.read().strip()
            if not os.path.isabs(path):
                raise SyncCloneError(unsafe)
            try:
                os.lstat(path)
            except FileNotFoundError:
                continue
            raise SyncCloneError("cannot replace the broken clone while a worktree still exists")
    except (OSError, UnicodeError, ValueError) as e:
        raise SyncCloneError(unsafe) from e


def _ensure(repo, root):
    """The clone for `repo`, created on first use. Replace a broken one only after ruling out live worktrees."""
    real = os.path.realpath(repo)
    clone = os.path.join(root, f"{os.path.basename(real)}-{hashlib.sha256(real.encode()).hexdigest()[:8]}")
    config = {}
    for name in _COPIED_CONFIG:
        try:
            config[name] = _git(repo, "config", "--local", "--get", name, timeout=30)
        except subprocess.CalledProcessError:
            config[name] = ""
    if os.path.lexists(clone) and not _usable(clone):
        _refuse_live_worktrees(clone)
        aside = f"{clone}.broken-{time.time_ns()}"
        os.rename(clone, aside)
        log.warning("sync clone: %s is not a usable git clone; moved to %s, cloning again", clone, aside)
    if not os.path.lexists(clone):
        if not config["remote.origin.url"]:
            raise SyncCloneError(f"cannot clone {repo} for granted workers: it has no origin remote")
        # Clone beside the final name, then rename, so a killed clone is never mistaken for a finished one.
        with tempfile.TemporaryDirectory(prefix=".new-", dir=root) as d:
            fresh = os.path.join(d, "clone")
            subprocess.run(["git", "clone", "--quiet", "--no-checkout", "--no-local", "--",
                            config["remote.origin.url"], fresh], check=True, capture_output=True, text=True,
                           timeout=CLONE_TIMEOUT_S, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
            os.rename(fresh, clone)
        log.info("sync clone: created %s for granted workers on %s", clone, repo)
    for name, value in config.items():
        if value:
            _git(clone, "config", "--local", "--replace-all", name, value, timeout=30)
        elif name != "remote.origin.url":       # without a live origin, keep the one this clone was made from
            try:
                _git(clone, "config", "--local", "--unset-all", name, timeout=30)
            except subprocess.CalledProcessError as e:
                if e.returncode != 5:           # 5: it was not set
                    raise
    return clone

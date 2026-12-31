"""Broker-side test setup and every run's temp folder. Configuration is operator-owned, never ticket input."""
import fcntl
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import weakref

import sandbox

log = logging.getLogger("eph-broker.test_environment")

_TMP_PREFIX = "r-"
_tmp_roots = set()      # temp roots this process created or checked; remove_tmpdir() accepts no other parent
_tmp_locks = {}         # root -> descriptor whose lock marks this process as the broker that owns the root
_LOCK = threading.Lock()
_REQUIREMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\[\],<>=!~+\-]*\Z")


def prepare(repo, runner, env):
    """Provision an explicitly configured repo's .venv; return (runner, environment gap).

    No discovery/install hooks from the repo are executed. A gap never prevents editing;
    the worker keeps the named runner and reports what could not be verified.
    """
    config = os.getenv("CODE_TEST_DEPS_CONFIG", "")
    if not config:
        return runner, None
    try:
        with open(config, encoding="utf-8") as f:
            mapping = json.load(f)
        if not isinstance(mapping, dict):
            raise ValueError("expected a repo-to-requirements object")
        if repo not in mapping:
            return runner, None
        deps = mapping[repo]
        if (not os.path.isabs(repo) or not isinstance(deps, list)
                or any(not isinstance(d, str) or not _REQUIREMENT.fullmatch(d) for d in deps)):
            raise ValueError("expected an absolute repo path and a list of package requirements")
    except (OSError, ValueError) as e:
        return runner, f"test dependency configuration unavailable ({type(e).__name__})"
    runner = "venv"
    venv = os.path.join(repo, ".venv")
    python = os.path.join(venv, "bin", "python")
    marker = os.path.join(venv, ".eph-test-deps.json")
    clean_env = {k: v for k, v in env.items() if k in ("PATH", "HOME", "LANG", "TZ")}
    clean_env.update(PIP_CONFIG_FILE=os.devnull, PIP_NO_INPUT="1", PIP_DISABLE_PIP_VERSION_CHECK="1")
    stage = "dependency cache"
    try:
        with _LOCK:
            if os.access(python, os.X_OK) and os.path.isfile(marker):
                with open(marker, encoding="utf-8") as f:
                    if json.load(f) == deps:
                        return runner, None
            if not os.access(python, os.X_OK):
                stage = "venv creation"
                command = [sys.executable, "-m", "venv", venv]
                subprocess.run(command, check=True, capture_output=True, env=clean_env, timeout=120)
            if deps:
                stage = "pip install"
                command = [python, "-m", "pip", "install", "--", *deps]
                subprocess.run(command, check=True, capture_output=True, env=clean_env, timeout=240)
            stage = "dependency cache"
            with open(marker, "w", encoding="utf-8") as f:
                json.dump(deps, f)
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        # The worker may publish this gap. Exclude host paths, package values and subprocess output.
        return runner, (f"test dependency provisioning failed during {stage} "
                        f"({type(e).__name__}, exit {getattr(e, 'returncode', 'unavailable')})")
    return runner, None


def private_dir(path, what):
    """Create `path` if needed and return it. Raises ValueError (the spawn is refused) if it cannot be created or is
    not a plain directory owned by us and closed to group/other writes, e.g. a planted symlink."""
    try:
        os.makedirs(path, mode=0o700, exist_ok=True)
        st = os.lstat(path)
    except OSError as e:
        raise ValueError(f"refusing to spawn: {what} {path!r} unavailable ({e.strerror})") from None
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o022:
        raise ValueError(f"refusing to spawn: {what} {path!r} is not a private directory owned by "
                         "the broker user (fail-closed)")
    return path


def tmp_root():
    """The parent of every run's temp folder: `t` below WORKTREES_ROOT, so scratch lies on the worktree disk.

    Unset, WORKTREES_ROOT defaults to a place under /tmp. Scratch must not go there, so use the parent of the default
    code worktrees instead. The names stay short because Unix socket paths are limited to 108 bytes."""
    base = os.getenv("WORKTREES_ROOT") or "~/.cache/ew"
    return os.path.join(os.path.realpath(os.path.expanduser(base)), "t")


def _open_tmp_root():
    root = private_dir(tmp_root(), "worker temp root")
    _tmp_roots.add(root)
    sandbox.checkouts.add(root)             # other launches must not search folders that come and go
    return root


def empty_dir():
    """A new, empty folder for a run that has no repo to work in. The caller removes it with remove_tmpdir(); the startup
    sweep takes one that a killed broker left."""
    return tempfile.mkdtemp(prefix=_TMP_PREFIX, dir=_open_tmp_root())


def remove_tmpdir(path):
    """Remove one run's temp folder. Refuses anything not directly below a root this process opened.

    Symlinks are removed, never followed, also when the worker replaced the folder itself with one. Never raises."""
    if not path:
        return
    root, name = os.path.split(path)
    if root not in _tmp_roots or not name.startswith(_TMP_PREFIX):
        log.error("worker temp folder: refusing to remove %r, it is not directly below the broker's own root", path)
        return
    try:
        if os.path.islink(path) or os.path.isfile(path):
            os.unlink(path)
            return
        shutil.rmtree(path, ignore_errors=True)
        if os.path.lexists(path):
            # Read-only directories keep their entries. Unlock them through descriptors: a path could be swapped.
            for _, _, _, fd in os.fwalk(path, follow_symlinks=False):
                os.fchmod(fd, 0o700)
            shutil.rmtree(path)
    except OSError as e:
        if os.path.lexists(path):
            log.warning("worker temp folder: could not remove %s: %s", path, e)


def sweep_tmpdirs():
    """At broker startup, remove the temp folders a killed broker left behind. Never raises.

    The root stays locked for the life of this process. A second broker or a test run with the same root skips the
    sweep, so it cannot delete the folders of live workers."""
    fd = None
    try:
        root = _open_tmp_root()
        if root not in _tmp_locks:
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            _tmp_locks[root], fd = fd, None
        names = os.listdir(root)
    except (OSError, ValueError) as e:
        if fd is not None:
            os.close(fd)
        log.warning("worker temp folders: startup sweep of %s skipped (unusable or in use by another broker): %s",
                    tmp_root(), e)
        return
    for name in names:
        if name.startswith(_TMP_PREFIX):
            remove_tmpdir(os.path.join(root, name))


def apply_tmpdir(env, worker, capability, test_runner=None):
    """Give every worker a private, writable, short temp dir across all routes and harnesses."""
    if not getattr(worker, "test_tmpdir", None):
        worker.test_tmpdir = tempfile.mkdtemp(prefix=_TMP_PREFIX, dir=_open_tmp_root())
        weakref.finalize(worker, remove_tmpdir, worker.test_tmpdir)   # backstop; the run's own cleanup comes first
    env["TMPDIR"] = worker.test_tmpdir
    if capability != "code":
        return
    # The sandbox cannot write npm's default ~/.npm. Reuse the per-worktree scratch mount so the cache
    # survives warm turns, is cleaned up with the worker and cannot leak into a proposed git diff.
    env["npm_config_cache"] = os.path.join(worker.test_tmpdir, "npm-cache")
    if test_runner == "ansible-syntax":
        # Ansible otherwise writes to ~/.ansible/tmp, outside the sandbox's writable
        # mounts. Keep both temp locations under the existing per-run scratch mount;
        # the normal test_tmpdir cleanup removes them with the worktree.
        if not getattr(worker, "ansible_tmpdir", None):
            prefix = os.getenv("WORKER_ANSIBLE_TEMP_PREFIX", "ansible-")
            if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", prefix):
                raise ValueError("WORKER_ANSIBLE_TEMP_PREFIX must be a single filename prefix")
            worker.ansible_tmpdir = tempfile.mkdtemp(prefix=prefix, dir=worker.test_tmpdir)
        env["ANSIBLE_LOCAL_TEMP"] = worker.ansible_tmpdir
        env["ANSIBLE_REMOTE_TEMP"] = worker.ansible_tmpdir

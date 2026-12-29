"""session_archive.py: save a Codex or Hermes worker's session, then delete its private home.

Every place that deletes such a home calls discard(). With SESSION_ARCHIVE_DIR unset it only deletes. With it set,
the session goes into one new .tar.gz there first. If that fails, the home stays for a later try, and is deleted
unsaved once it is KEEP_UNSAVED_S old, so a full disk cannot pile up homes.

Only the session is copied, never the whole home, which also holds the login link and the config. The worker could
write to the home, so nothing in it is trusted: links, hard-linked files and special files are skipped.
"""
import contextlib
import itertools
import logging
import os
import shutil
import sqlite3
import stat
import tarfile
import tempfile
import time

log = logging.getLogger("eph-broker.session_archive")

KEEP_UNSAVED_S = 7 * 24 * 3600      # by the home's mtime, about its last turn
RETRY_S = 3600
SESSIONS = "sessions"               # both harnesses keep their session files in this folder
_DATABASE = {"codex": None, "hermes": "state.db"}
_kept = {}                          # home -> (harness, monotonic time of the failed save), for retry_kept()


def discard(home, harness):
    """Save the session if SESSION_ARCHIVE_DIR is set, then delete the home. Never raises."""
    _kept.pop(home, None)
    archive = os.getenv("SESSION_ARCHIVE_DIR", "").strip()
    if archive and os.path.isdir(home) and not os.path.islink(home):
        run_id = os.path.basename(home).rpartition("-")[0] or os.path.basename(home)   # mkdtemp added "-<random>"
        try:
            save(home, harness, archive)
        except Exception as e:      # any failure: the worker's cleanup and result must not depend on the archive
            try:
                expired = time.time() - os.lstat(home).st_mtime >= KEEP_UNSAVED_S
            except OSError:
                expired = False
            if not expired:
                _kept[home] = (harness, time.monotonic())
                log.warning("session archive: run_id=%s %s session not saved, keeping %s to try again: %s: %s",
                            run_id, harness, home, type(e).__name__, e)
                return
            log.warning("session archive: run_id=%s %s session not saved, deleting %s because it is too old: %s: %s",
                        run_id, harness, home, type(e).__name__, e)
    shutil.rmtree(home, ignore_errors=True)


def backstop(home, harness):
    """discard() for weakref.finalize. A home whose save just failed is left to retry_kept() and the sweep."""
    if home not in _kept:
        discard(home, harness)


def retry_kept():
    """Try kept homes again, each at most once per RETRY_S. The sweep alone runs only once per broker process."""
    for home, (harness, tried) in list(_kept.items()):
        if time.monotonic() - tried >= RETRY_S:
            discard(home, harness)


def save(home, harness, archive):
    """Write the home's session to a new file in `archive`. Returns its path, or None if there is no session."""
    archive = os.path.expanduser(archive)
    if not os.path.isabs(archive):
        raise ValueError("SESSION_ARCHIVE_DIR must be an absolute path")
    root = os.path.realpath(os.path.dirname(home))
    if os.path.commonpath([root, os.path.realpath(archive)]) == root:
        raise ValueError("SESSION_ARCHIVE_DIR must not be inside the folder of the private homes, which is swept")
    os.makedirs(archive, mode=0o700, exist_ok=True)
    os.chmod(archive, 0o700)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(os.lstat(home).st_mtime))
    name = f"{stamp}-{harness}-{os.path.basename(home)}"
    with tempfile.TemporaryDirectory(prefix=".partial-", dir=archive) as tmp, _directory(home) as home_fd:
        partial = os.path.join(tmp, "archive")
        with os.fdopen(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            with tarfile.open(fileobj=f, mode="w:gz") as tar:
                _add_sessions(tar, home_fd)
                if _DATABASE[harness]:
                    _add_database(tar, home_fd, _DATABASE[harness], tmp)
                saved = bool(tar.getmembers())
            f.flush()
            os.fsync(f.fileno())                # the original is deleted next
        if not saved:
            return None
        for n in itertools.count(1):
            path = os.path.join(archive, name + (f"-{n}" if n > 1 else "") + ".tar.gz")
            try:
                os.link(partial, path)          # a rename that fails, instead of overwriting, if the name is taken
                return path
            except FileExistsError:
                continue


@contextlib.contextmanager
def _directory(name, dir_fd=None):
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)
    try:
        yield fd
    finally:
        os.close(fd)


def _open_plain(name, dir_fd):
    """Open a regular file with a single name, or return None. O_NONBLOCK: opening a FIFO must not hang."""
    st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    if stat.S_ISREG(st.st_mode):
        f = os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd), "rb")
        st = os.fstat(f.fileno())
        if stat.S_ISREG(st.st_mode) and st.st_nlink == 1:
            return f
        f.close()
    log.warning("session archive: skipped %r, a link or not a regular file", name)
    return None


def _add(tar, name, f):
    st = os.fstat(f.fileno())
    info = tarfile.TarInfo(name)
    info.size, info.mtime, info.mode = st.st_size, int(st.st_mtime), 0o600
    tar.addfile(info, f)


def _raise(error):
    raise error


def _add_sessions(tar, home_fd):
    try:
        st = os.stat(SESSIONS, dir_fd=home_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(st.st_mode):
        log.warning("session archive: skipped %r, not a folder", SESSIONS)
        return
    with _directory(SESSIONS, home_fd) as top:
        for folder, _, names, folder_fd in os.fwalk(".", onerror=_raise, follow_symlinks=False, dir_fd=top):
            for name in sorted(names):
                f = _open_plain(name, folder_fd)
                if f:
                    with f:
                        _add(tar, os.path.normpath(os.path.join(SESSIONS, folder, name)), f)


def _add_database(tar, home_fd, name, tmp):
    """Add one consistent copy of a sqlite database, with what a killed writer left in its write-ahead log.

    sqlite opens by path and follows links, so it gets our own copies of the files, not the ones in the home."""
    staged = os.path.join(tmp, "staged.db")
    for suffix in ("", "-wal", "-journal"):
        try:
            f = _open_plain(name + suffix, home_fd)
        except FileNotFoundError:
            f = None
        if f:
            with f, open(staged + suffix, "xb") as out:
                shutil.copyfileobj(f, out)
        elif not suffix:
            return
    backup = os.path.join(tmp, "backup.db")
    with contextlib.closing(sqlite3.connect(staged)) as source, contextlib.closing(sqlite3.connect(backup)) as target:
        source.backup(target)
    with open(backup, "rb") as f:
        _add(tar, name, f)

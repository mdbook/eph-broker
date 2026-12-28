#!/usr/bin/env python3
"""Granted live writes for a Codex worker, and for a Claude Code worker that runs in the sandbox (cc._write_relay).

Codex's exec sandbox has no syslog socket, so a write wrapper run inside it cannot record its intent audit and
refuses. The wrapper therefore runs OUTSIDE that sandbox, started by the broker:

    worker shell:  mcp-rw.sh ...     -> a broker-written stand-in, first on PATH, read-only to the worker. It drops
                                        a request file in this turn's spool and waits for the answer.
    broker thread: WriteRelay        -> checks the grant file, nonce, expiry and wrapper name, then runs the REAL,
                                        unchanged wrapper inside a required bubblewrap boundary, even when
                                        WORKER_SANDBOX is off for other workers. That boundary has settings of
                                        its own (sandbox._RELAY_KNOBS), so what is hidden from workers can stay
                                        reachable for the wrapper.

A sandboxed Claude Code worker needs the same: in its own sandbox a wrapper loses whatever the operator hides.

The wrapper writes its own intent and result lines, as it does for Claude Code, and still refuses the write when
it cannot. This file writes no audit lines and has no way around that check. The spool is only a request queue:
whatever a worker puts there, it gets at most a call to a granted wrapper under its own unexpired grant.

The codex launch also masks the grant directory, every other run's spool and the local journal / service-manager
sockets (masked_paths), so the worker can neither read a grant nor write a line under an audit tag.
"""
import fnmatch, hmac, json, logging, os, shutil, stat, subprocess, sys, tempfile, threading, time, weakref

import sandbox
import write_grant

from . import cc as _cc
from .hermes import _kill_group

log = logging.getLogger("eph-broker.codex-write")

REQUEST_MAX = 256 * 1024
OUTPUT_MAX = 200 * 1024
WRAPPER_TIMEOUT_S = 600
CLOSE_GRACE_S = 30          # a write still running when its turn ends normally gets this long to finish
POLL_S = 0.05
REFUSED_RC = 126

PROMPT_NOTE = (
    "\n\n## Live-write calls (codex harness)\n"
    "A write wrapper call can outlast your first `exec_command` wait, so give it a long `yield_time_ms`. Never run "
    "a write again because its output is missing: check what happened"
    + (f" with `{_cc._READ_WRAPPER}`" if _cc._READ_WRAPPER else "") + " first.\n")

# The same for a Claude Code worker, in its brief: its signed prompt is the whole system prompt.
BRIEF_NOTE = ("The broker runs your write wrapper calls, in an empty folder: use absolute paths, and don't pipe input "
              "into a wrapper, it is not passed on. A call can take up to 10 minutes, so give it a long Bash timeout. "
              "Never run a write again because its output is missing: check what happened first.")

# The stand-in a worker's shell finds under a wrapper's name. Stdlib only; runs inside the worker's sandbox.
_STAND_IN = '''#!%(python)s -I
import json, os, sys, time, uuid
spool = %(spool)r
rid = uuid.uuid4().hex
req, res = os.path.join(spool, rid + ".req"), os.path.join(spool, rid + ".res")
try:
    with open(req + ".tmp", "x") as f:
        json.dump({"wrapper": %(name)r, "args": sys.argv[1:],
                   "nonce": os.environ.get("EPH_WRITE_GRANT_NONCE", "")}, f)
    os.rename(req + ".tmp", req)
except OSError as e:
    sys.exit("write relay unavailable: %%s (no write was made)" %% e)
deadline = time.time() + %(wait)d
while time.time() < deadline and os.path.isdir(spool):
    try:
        with open(res) as f:
            out = json.load(f)
    except OSError:
        time.sleep(0.05)
        continue
    sys.stdout.write(out["stdout"])
    sys.stderr.write(out["stderr"])
    sys.exit(out["rc"])
sys.exit("write relay gave no answer: the write may or may not have run; check before retrying")
'''


def masked_paths(write_root):
    """What a codex launch must not see while codex writes are enabled: the write state hidden on every harness
    and the sockets through which a local process writes the journal or asks a service manager to run something."""
    run_user = "/run/user/%d" % os.getuid()
    return (*write_grant.state_dirs(write_root), "/run/systemd/journal", "/run/systemd/private", "/run/dbus",
            os.path.join(run_user, "bus"), os.path.join(run_user, "systemd"))


def sweep(write_root, max_age_s=24 * 3600):
    """Remove relay state that a killed broker left behind."""
    for entry in os.scandir(write_root):
        try:
            if entry.is_dir(follow_symlinks=False) and entry.stat().st_mtime < time.time() - max_age_s:
                shutil.rmtree(entry.path, ignore_errors=True)
        except OSError as e:
            log.warning("write relay sweep: %s: %s", entry.path, e)


class _Holder:
    """The worker-shaped object cc.worker_env needs to give the wrapper its OWN ssh launcher and control dir.
    Never the worker's: its control dir is writable from inside the sandbox."""
    write_relay = True          # cc.worker_env: use the relay's SSH settings, not the worker's

    def __init__(self, key, grant_path, cwd):
        self.key, self.write_grant_path, self.worktree = key, grant_path, cwd
        self.git_worktree = self.ssh_tmpdir = self.ssh_config = self.ssh_control_dir = None


class WriteRelay:
    """One turn's request queue and the thread that serves it. start() ... close()."""

    def __init__(self, write_root, worker, route, writable_by_worker=()):
        """Raises SandboxError or ValueError (no turn) when the boundary or grant cannot be set up."""
        sandbox.check(required=True)
        grant = worker.write_grant or {}
        self.worker = worker
        self.grant_path = os.path.abspath(worker.write_grant_path)
        self.nonce, self.ticket = grant.get("nonce"), grant.get("ticket")
        if not self.nonce:
            raise ValueError("granted writes need the broker's own copy of the grant")
        # Operator-owned, never a route env, request argument or worker-edited .git pointer.
        # A broken setup refuses only the sync (docker_sync_refusal); an overlap still refuses the turn.
        self.docker_sync_wrapper = write_grant.docker_sync_wrapper()    # "" matches no wrapper: nobody gets the mounts
        self.docker_sync_repo = os.getenv("EPH_WRITE_DOCKER_SYNC_REPO", "")
        # A checkout with no wrapper named: any wrapper's `sync` is refused, since it could only fail without the mounts.
        self.docker_sync_no_wrapper = bool(self.docker_sync_repo) and not self.docker_sync_wrapper
        self.docker_sync_refusal = None if self.docker_sync_repo else write_grant.DOCKER_SYNC_UNCONFIGURED
        if self.docker_sync_repo and not os.path.isabs(os.path.expanduser(self.docker_sync_repo)):
            self._refuse_docker_sync("EPH_WRITE_DOCKER_SYNC_REPO must be an absolute path")
        if self.docker_sync_repo:
            self.docker_sync_repo = sandbox._path(self.docker_sync_repo)
            for path in (p for p in writable_by_worker if p):
                root = os.path.realpath(path)
                if (self.docker_sync_repo == root or self.docker_sync_repo.startswith(root + os.sep)
                        or root.startswith(self.docker_sync_repo + os.sep)):
                    raise sandbox.SandboxError("docker sync checkout must be separate from worker-writable paths")
            dotgit = os.path.join(self.docker_sync_repo, ".git")
            if os.path.islink(dotgit) or not os.path.isdir(dotgit):
                self._refuse_docker_sync("EPH_WRITE_DOCKER_SYNC_REPO is not a standalone checkout with a real "
                                         ".git directory")
        os.makedirs(write_root, mode=0o700, exist_ok=True)
        self.base = tempfile.mkdtemp(prefix=f"{worker.run_id}-", dir=write_root)
        weakref.finalize(self, shutil.rmtree, self.base, True)
        self.spool = os.path.join(self.base, "spool")
        cwd = os.path.join(self.base, "cwd")          # never the worktree: nothing worker-written is loaded from cwd
        os.mkdir(self.spool, 0o700)
        os.mkdir(cwd, 0o700)
        self.cwd = cwd
        self.holder = _Holder(worker.key, self.grant_path, cwd)
        self.env = _cc.worker_env(os.environ, route, worker=self.holder)
        self._readonly_paths()                          # fail at setup, not after the worker requests a write
        self.env["TMPDIR"] = "/tmp"                    # private tmpfs in the wrapper's own boundary
        path = os.pathsep.join(p for p in self.env["PATH"].split(os.pathsep) if p != self.holder.ssh_tmpdir)
        unsafe = [os.path.realpath(p) for p in (*writable_by_worker, self.spool) if p]
        self.wrappers = {}
        for name in _cc._WRITE_WRAPPERS:
            found = shutil.which(name, path=path)
            if not found:
                continue
            real = os.path.realpath(found)
            if any(real == root or real.startswith(root + os.sep) for root in unsafe):
                log.error("write relay: %s resolves inside a worker-writable path; not offered", name)
                continue
            self.wrappers[name] = os.path.abspath(found)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._proc = None
        self._lock = threading.Lock()
        self._killed = False
        self._stand_ins = []
        self._failed_requests = set()

    def _refuse_docker_sync(self, why):
        """Turn the sync off for this turn: no checkout is trusted or mounted, and the relay answers with `why`."""
        self.docker_sync_repo, self.docker_sync_refusal = "", "docker-sync is unavailable: " + why
        log.warning("write relay: key=%s %s", self.worker.key, self.docker_sync_refusal)

    def install(self, bin_dir):
        """Write one stand-in per granted wrapper into `bin_dir` (broker-owned, read-only to the worker)."""
        for name in _cc._WRITE_WRAPPERS:
            path = os.path.join(bin_dir, name)
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o700)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(_STAND_IN % {"python": sys.executable, "spool": self.spool, "name": name,
                                     "wait": WRAPPER_TIMEOUT_S + 60})
            self._stand_ins.append(path)

    def refusal(self, req, now=None):
        """Why this request may not run, or None. The grant file is re-read on every call."""
        if not isinstance(req, dict):
            return "malformed request"
        args = req.get("args")
        if not isinstance(args, list) or any(not isinstance(a, str) or "\0" in a for a in args):
            return "malformed arguments"
        if getattr(self.worker, "done", False):
            return "the worker is finished"
        name = req.get("wrapper")
        if not isinstance(name, str) or name not in _cc._WRITE_WRAPPERS:
            return "wrapper is outside the grant"
        try:
            with open(self.grant_path, encoding="utf-8") as f:
                grant = json.load(f)
            nonce, ticket, expires = grant["nonce"], grant["ticket"], float(grant["expires"])
        except (OSError, ValueError, KeyError, TypeError):
            return "no write grant"
        sent = req.get("nonce")
        if (not isinstance(sent, str) or nonce != self.nonce or ticket != self.ticket
                or not hmac.compare_digest(sent.encode(), str(nonce).encode())):
            return "wrong grant nonce"
        if not expires > (time.time() if now is None else now):
            return "the write grant has expired"
        if name == self.docker_sync_wrapper and args == ["sync"] and self.docker_sync_refusal:
            return self.docker_sync_refusal
        if self.docker_sync_no_wrapper and args == ["sync"] and "docker-sync" in (grant.get("bundles") or ()):
            return write_grant.DOCKER_SYNC_NO_WRAPPER
        if name not in self.wrappers:
            return "wrapper is not installed on the broker host"
        return None

    def _readonly_paths(self):
        paths = (self.holder.ssh_tmpdir, self.grant_path)
        try:
            sandbox.check_relay(paths, self.holder.ssh_config)
        except sandbox.SandboxError as e:
            log.error("write relay: %s", e)
            raise
        return paths

    def _run(self, name, args):
        # worker_env installs the grant pair, but the wrapper's private /tmp hides a grant stored there.
        # Restore only this file read-only, not the grant directory. Worker launch masks stay unchanged.
        writable, masked = self._write_contract(name, args)
        argv = sandbox.wrap([self.wrappers[name], *args], self.cwd, None,
                            writable_paths=writable, masked=masked,
                            readonly_paths=self._readonly_paths(), visible=sandbox.relay_visible_files(),
                            ssh_config=self.holder.ssh_config, ssh_control_dir=self.holder.ssh_control_dir,
                            syslog=True, required=True, relay=True)
        with self._lock:
            if self._killed:
                return REFUSED_RC, "", "write relay: the turn is over; no write was made\n"
            self._proc = proc = subprocess.Popen(argv, cwd=self.cwd, env=self.env, stdin=subprocess.DEVNULL,
                                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                                 start_new_session=True)
        try:
            out, err = proc.communicate(timeout=WRAPPER_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            _kill_group(proc)
            out, err = proc.communicate(timeout=5)
        return (proc.returncode if proc.returncode >= 0 else 128 - proc.returncode,
                out[:OUTPUT_MAX].decode("utf-8", "replace"), err[:OUTPUT_MAX].decode("utf-8", "replace"))

    def _write_contract(self, name, args):
        """Only the docker sync wrapper's exact sync call may update the configured live checkout.

        Fetch writes .git; fast-forward also creates/removes/renames working-tree entries, including at
        the checkout root. Secret mounts remain last, including the shared secret-file deny floor.
        Re-read authority on each call so removing a bundle cannot leave a cached writable mount.
        """
        if (not self.docker_sync_wrapper or name != self.docker_sync_wrapper or args != ["sync"]
                or not self.docker_sync_repo):
            return (), ()
        try:
            with open(self.grant_path, encoding="utf-8") as f:
                grant = json.load(f)
            bundles = grant.get("bundles")
            if (grant.get("nonce") != self.nonce or grant.get("ticket") != self.ticket
                    or not float(grant["expires"]) > time.time() or not isinstance(bundles, list)
                    or "docker-sync" not in bundles):
                return (), ()
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return (), ()
        repo = self.docker_sync_repo
        dotgit = os.path.join(repo, ".git")
        if os.path.realpath(repo) != repo or os.path.islink(dotgit) or not os.path.isdir(dotgit):
            raise sandbox.SandboxError("docker sync checkout changed since relay setup")
        # Match the wrapper's clean git context: no ambient config or GIT_* redirection, and no
        # hooks or fsmonitor commands. --directory reports ignored trees without opening them.
        env = {"PATH": os.defpath, "HOME": self.cwd, "GIT_CONFIG_GLOBAL": os.devnull,
               "GIT_CONFIG_NOSYSTEM": "1"}

        def list_paths(kind, *options):
            try:
                result = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
                                         "-c", "safe.directory=" + repo, "-C", repo, "ls-files", *options, "-z"],
                                        env=env, capture_output=True, check=True, timeout=30)
            except (OSError, subprocess.SubprocessError) as e:
                raise sandbox.SandboxError(f"cannot list {kind} docker sync paths; no sync was run") from e
            paths = []
            for raw in result.stdout.split(b"\0"):
                if not raw:
                    continue
                relative = os.fsdecode(raw).rstrip("/")
                if (os.path.isabs(relative) or any(part in ("", ".", "..", ".git")
                                                     for part in relative.split("/"))):
                    raise sandbox.SandboxError(f"invalid {kind} docker sync path; no sync was run")
                paths.append(os.path.join(repo, relative))
            return paths

        masks = list_paths("ignored", "--others", "--ignored", "--exclude-standard", "--directory")
        ignored = set(masks)
        # Tracked content is already in every clone. A mask over it hides nothing, makes git report the file
        # as modified and stops a fast-forward from replacing it.
        tracked = set(list_paths("tracked"))
        tracked_dirs = set()
        for path in tracked:
            parent = os.path.dirname(path)
            while parent != repo and parent not in tracked_dirs:
                tracked_dirs.add(parent)
                parent = os.path.dirname(parent)
        patterns = (*_cc._SECRET_FILE_GLOBS, "//**/.env", "//**/.env.*")
        directory_patterns = tuple(p[:-3] for p in patterns if p.endswith("/**"))
        secret_dirs = set()     # secret-named directories walked only because they hold tracked files

        def tracked_file(path):
            try:
                return path in tracked and stat.S_ISREG(os.lstat(path).st_mode)
            except OSError:
                return False

        def unreadable(error):
            raise sandbox.SandboxError("cannot inspect docker sync checkout for secret masks") from error

        for directory, dirs, files in os.walk(repo, onerror=unreadable):
            for entry in dirs[:] + files:
                path = os.path.join(directory, entry)
                is_directory = entry in dirs
                if path in ignored:
                    if is_directory:
                        dirs.remove(entry)       # ignored service data may be huge or unreadable
                    continue
                # A descendants-only deny must also hide its directory root. os.walk does not follow
                # directory symlinks, so mask those wholesale rather than leave unclassified external
                # descendants readable. sandbox.wrap resolves each mask, hiding the target too.
                # Everything below a secret directory is secret too, whatever its name.
                if (directory in secret_dirs or any(fnmatch.fnmatch("/" + path, pattern) for pattern in patterns)
                        or (is_directory and (os.path.islink(path) or any(
                            fnmatch.fnmatch("/" + path, pattern) for pattern in directory_patterns)))):
                    if is_directory and path in tracked_dirs and not os.path.islink(path):
                        secret_dirs.add(path)    # walk it and mask all but its tracked regular files
                        continue
                    if not is_directory and tracked_file(path):
                        continue
                    masks.append(path)
                    if is_directory:
                        dirs.remove(entry)       # never inspect a secret directory without tracked files
            if directory == repo and ".git" in dirs:
                dirs.remove(".git")             # git metadata is not working-tree content
        return (dotgit, repo), tuple(masks)

    def _read_request(self, path):
        """Consume one request: a small regular file, never a link or a pipe, read once and removed."""
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                st = os.fstat(fd)
                raw = os.read(fd, REQUEST_MAX + 1) if stat.S_ISREG(st.st_mode) and st.st_size <= REQUEST_MAX else b""
            finally:
                os.close(fd)
        except OSError:
            raw = b""
        os.unlink(path)                 # before running it: a request can never run twice
        try:
            return json.loads(raw)
        except ValueError:
            return None

    def serve_once(self):
        for entry in sorted(os.listdir(self.spool)):
            if not entry.endswith(".req") or entry in self._failed_requests or self._stop.is_set():
                continue
            log.info("write relay: key=%s run_id=%s ticket=%s phase=request",
                     self.worker.key, self.worker.run_id, self.ticket)
            try:
                req = self._read_request(os.path.join(self.spool, entry))
                why = self.refusal(req)
                if why:
                    log.warning("write relay: key=%s run_id=%s ticket=%s phase=deny reason=%s",
                                self.worker.key, self.worker.run_id, self.ticket, why)
                    rc, out, err = REFUSED_RC, "", f"write refused: {why}; no write was made\n"
                else:
                    try:
                        rc, out, err = self._run(req["wrapper"], req["args"])
                    except sandbox.SandboxError as e:   # only raised before the wrapper starts: say why at once
                        log.warning("write relay: key=%s run_id=%s ticket=%s phase=error exception=SandboxError",
                                    self.worker.key, self.worker.run_id, self.ticket)
                        rc, out, err = REFUSED_RC, "", f"write refused: {e}; no write was made\n"
                    else:
                        log.info("write relay: key=%s run_id=%s ticket=%s wrapper=%s phase=result rc=%s",
                                 self.worker.key, self.worker.run_id, self.ticket, req["wrapper"], rc)
                base = os.path.join(self.spool, entry[:-len(".req")])
                fd = os.open(base + ".res.tmp", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump({"rc": rc, "stdout": out, "stderr": err}, f)
                os.replace(base + ".res.tmp", base + ".res")
            except Exception as e:                  # noqa: BLE001; one bad request never stops the queue
                self._failed_requests.add(entry)    # an unremovable entry must not fail on every poll
                log.warning("write relay: key=%s run_id=%s ticket=%s phase=error exception=%s",
                            self.worker.key, self.worker.run_id, self.ticket, type(e).__name__)

    def _serve(self):
        while not self._stop.wait(POLL_S):
            try:
                self.serve_once()
            except OSError as e:
                log.warning("write relay: key=%s spool unreadable (%s)", self.worker.key, type(e).__name__)

    def start(self):
        self._thread.start()

    def close(self, grace=CLOSE_GRACE_S):
        """Stop taking requests, give a running write `grace` seconds, then kill it; drop the turn's state."""
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(grace)
        with self._lock:
            self._killed = True
            proc = self._proc
        if proc is not None and proc.poll() is None:
            log.warning("write relay: key=%s killing a write still running at turn end", self.worker.key)
            _kill_group(proc)
        if self._thread.is_alive():
            self._thread.join(5)
        for path in self._stand_ins:
            try:
                os.unlink(path)
            except OSError:
                pass
        for path in (self.holder.ssh_control_dir, self.base):
            if path:
                shutil.rmtree(path, ignore_errors=True)

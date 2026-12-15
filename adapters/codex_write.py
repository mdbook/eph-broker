#!/usr/bin/env python3
"""Granted live writes for a Codex worker (ticket 4320).

Codex's exec sandbox has no syslog socket, so a write wrapper run inside it cannot record its intent audit and
refuses. The wrapper therefore runs OUTSIDE that sandbox, started by the broker:

    worker shell:  mcp-rw.sh ...     -> a broker-written stand-in, first on PATH, read-only to the worker. It drops
                                        a request file in this turn's spool and waits for the answer.
    broker thread: WriteRelay        -> checks the grant file, nonce, expiry and wrapper name, then runs the REAL,
                                        unchanged wrapper inside a required bubblewrap boundary, even when
                                        WORKER_SANDBOX is off for other workers.

The wrapper writes its own intent and result lines, as it does for Claude Code, and still refuses the write when
it cannot. This file writes no audit lines and has no way around that check. The spool is only a request queue:
whatever a worker puts there, it gets at most a call to a granted wrapper under its own unexpired grant.

The codex launch also masks the grant directory, every other run's spool and the local journal / service-manager
sockets (masked_paths), so the worker can neither read a grant nor write a line under an audit tag.
"""
import hmac, json, logging, os, shutil, stat, subprocess, sys, tempfile, threading, time, weakref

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
    "a write again because its output is missing: check what happened with `mcp-ro.sh` first.\n")

# The stand-in a worker's shell finds under a wrapper's name. Stdlib only; runs inside Codex's sandbox.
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
    """What a codex launch must not see while codex writes are enabled: grant files, the relay state of every run
    and the sockets through which a local process writes the journal or asks a service manager to run something."""
    run_user = "/run/user/%d" % os.getuid()
    return (write_grant.grant_dir(), write_root, "/run/systemd/journal", "/run/systemd/private", "/run/dbus",
            os.path.join(run_user, "bus"), os.path.join(run_user, "systemd"))


class _Holder:
    """The worker-shaped object cc.worker_env needs to give the wrapper its OWN ssh launcher and control dir.
    Never the worker's: its control dir is writable from inside the sandbox."""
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
            raise ValueError("granted codex writes need the broker's own copy of the grant")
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
        if name not in self.wrappers:
            return "wrapper is not installed on the broker host"
        return None

    def _readonly_paths(self):
        paths = (self.holder.ssh_tmpdir, self.grant_path)
        try:
            sandbox.check_readonly_paths(paths)
        except sandbox.SandboxError as e:
            log.error("write relay: %s", e)
            raise
        return paths

    def _run(self, name, args):
        # worker_env installs the grant pair, but the wrapper's private /tmp hides a grant stored there.
        # Restore only this file read-only, not the grant directory. Worker launch masks stay unchanged.
        argv = sandbox.wrap([self.wrappers[name], *args], self.cwd, None,
                            readonly_paths=self._readonly_paths(),
                            ssh_config=self.holder.ssh_config, ssh_control_dir=self.holder.ssh_control_dir,
                            syslog=True, required=True)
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
                    rc, out, err = self._run(req["wrapper"], req["args"])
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

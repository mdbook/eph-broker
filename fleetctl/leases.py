"""fleetctl/leases.py: lend bot identities from a pool to temporary agents, never one identity to two agents.

IdentityLease is the interface; FileLease ships. Off by default. fleetctl/launcher.py uses it.

The pool (`FLEETCTL_LEASE_POOL_PATH`) is a JSON file, {"identities": [row, ...]} or a bare list of rows. A row has a
`name` and a `bot_env`, the absolute path of that bot's env file. The path is only ever passed on: nothing here opens
the file. A bad row fails the whole read, and so do two rows with the same name or the same env file.

State lives in a private folder (`FLEETCTL_LEASE_STATE_DIR`, mode 0700): leases.json, replaced atomically under an
flock on leases.lock. The rules, all on the side of keeping an identity out of use:

- A state file that is unreadable, malformed or missing after its first write refuses every call. It is never
  replaced with an empty one, because that would lend every identity a second time. leases.lock is non-empty once
  leases.json has been written, which is how a lost state file differs from a first run.
- A lease past `FLEETCTL_LEASE_TTL_S` is not free. It is handed out again only when the caller's `owner_gone` check
  returns exactly True. False, None, any other answer or an exception keeps the lease.
- A lease also holds its env file, so renaming a pool row does not free the identity.
- Release and renew need the lease's random token. State holds only its hash, and no log line, error or repr
  shows the token.
"""
import abc
import contextlib
import fcntl
import hashlib
import hmac
import json
import logging
import math
import os
import re
import secrets
import stat
import time

log = logging.getLogger("eph-broker.fleetctl.leases")

DEFAULT_TTL_S = 3600.0
VERSION = 1


class LeaseError(RuntimeError):
    """The lease store refused: bad pool, bad or lost state, or an I/O failure. Nothing was lent."""


class PoolFull(LeaseError):
    """Every identity is leased, and no expired lease has an owner known to be gone."""


class LeaseRefused(LeaseError):
    """No lease on that name with that token."""


class LeaseUnclear(LeaseError):
    """The change may have been saved, although the call failed. From acquire(): the identity `name` may still be leased to
    the owner, and nobody has its token."""

    def __init__(self, text, name=""):
        super().__init__(text)
        self.name = name


class Lease:
    """One lease. `token` is set only on what acquire() returns; `bot_env` is a path, never opened here."""

    def __init__(self, name, bot_env, owner, expires, token=None):
        self.name = name
        self.bot_env = bot_env
        self.owner = owner
        self.expires = expires              # wall clock (time.time()), so it survives a reboot
        self.token = token

    def __repr__(self):                     # no token: a repr ends up in logs
        return "Lease(name=%r, owner=%r, expires=%r)" % (self.name, self.owner, self.expires)


class IdentityLease(abc.ABC):
    """Lends identities. Every method raises LeaseError when it cannot be sure of the answer."""

    @abc.abstractmethod
    def acquire(self, owner):
        """Lend one identity to `owner` (a non-empty string the owner check can recognise). Returns a Lease with its
        token, or raises PoolFull. Each call lends another identity, also to the same owner. LeaseUnclear, with the
        identity's name, when it failed but may have left a lease behind."""

    @abc.abstractmethod
    def release(self, name, token):
        """Give an identity back. LeaseRefused on a wrong token or a name that is not leased."""

    @abc.abstractmethod
    def renew(self, name, token):
        """Restart the lease's time limit and return the Lease, without its token. An expired lease that nobody else
        got can still be renewed. LeaseRefused as for release()."""

    @abc.abstractmethod
    def list(self):
        """Every current Lease, expired ones included, without tokens."""

    def how_to_free(self, name, owner):
        """What a person has to do to free an identity whose token is lost, as half a sentence for an error message."""
        return "while no start or stop runs and no agent uses the bot name, free %s, leased to %s, in the lease store by hand" % (
            name, owner)


def _is_text(value):
    return isinstance(value, str) and bool(value.strip()) and value.isprintable()


def _is_path(value):
    return _is_text(value) and os.path.isabs(value)


def _digest(token):
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()


def validate_pool(data):
    """A parsed pool file -> {name: bot_env} in file order, or LeaseError on the first bad row."""
    rows = data.get("identities") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        raise LeaseError("lease pool: no 'identities' list")
    pool, files = {}, set()
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            raise LeaseError("lease pool: row %d is not an object" % i)
        name, bot_env = row.get("name"), row.get("bot_env")
        if not _is_text(name):
            raise LeaseError("lease pool: row %d: name must be a non-empty printable string" % i)
        if not _is_path(bot_env):
            raise LeaseError("lease pool: row %d (%s): bot_env must be an absolute path" % (i, name))
        if name in pool:
            raise LeaseError("lease pool: row %d: duplicate name %r" % (i, name))
        real = os.path.realpath(bot_env)    # follows links without opening the file
        if real in files:
            raise LeaseError("lease pool: row %d (%s): another row has the same bot_env" % (i, name))
        files.add(real)
        pool[name] = bot_env
    return pool


def _validate_state(data):
    """A parsed state file -> {name: record}, or ValueError."""
    if not isinstance(data, dict) or set(data) != {"version", "leases"} or data["version"] != VERSION:
        raise ValueError("not a version %d lease state file" % VERSION)
    leases = data["leases"]
    if not isinstance(leases, dict):
        raise ValueError("'leases' is not an object")
    for name, rec in leases.items():
        if (not _is_text(name) or not isinstance(rec, dict)
                or set(rec) != {"owner", "bot_env", "token_hash", "expires"}
                or not _is_text(rec["owner"]) or not _is_path(rec["bot_env"])
                or not isinstance(rec["token_hash"], str) or not re.fullmatch(r"[0-9a-f]{64}", rec["token_hash"])
                or type(rec["expires"]) not in (int, float) or not math.isfinite(rec["expires"])):
            raise ValueError("bad lease record")
    return leases


class FileLease(IdentityLease):
    """Leases in one JSON file. Any number of processes under one account may share the state folder.

    `owner_gone(lease)` is asked about an expired lease (without its token), outside the lock, so it may be slow.
    Without a check, an expired lease stays until its owner releases it."""

    def __init__(self, pool_path, state_dir, ttl_s=DEFAULT_TTL_S, owner_gone=None, clock=time.time):
        for what, path in (("pool path", pool_path), ("state folder", state_dir)):
            if not _is_path(path):          # a relative one would give each working directory its own leases
                raise LeaseError("leases: the %s must be an absolute path" % what)
        if type(ttl_s) not in (int, float) or not math.isfinite(ttl_s) or ttl_s <= 0:
            raise LeaseError("leases: the time limit must be a positive number of seconds")
        self.pool_path = pool_path
        self.state_dir = state_dir
        self.state_path = os.path.join(state_dir, "leases.json")
        self.ttl_s = ttl_s
        self.owner_gone = owner_gone
        self.clock = clock

    # ---- interface ----
    def acquire(self, owner):
        if not _is_text(owner):
            raise LeaseError("leases: owner must be a non-empty printable string")
        with self._locked() as fd:
            leases, pool = self._load(fd), self._load_pool()
            lease = self._lend(fd, leases, pool, owner)
            if lease:
                return lease
            now = self.clock()
            expired = [(name, rec) for name, rec in leases.items() if rec["expires"] <= now]
        for name, rec in expired:
            if not self._is_gone(self._public(name, rec)):
                continue
            with self._locked() as fd:
                leases, pool = self._load(fd), self._load_pool()
                if leases.get(name) != rec:     # renewed, released or lent again while the check ran
                    continue
                del leases[name]
                lease = self._lend(fd, leases, pool, owner)
                if lease:
                    log.warning("leases: %s expired and its owner %s is gone", name, rec["owner"])
                    return lease
        raise PoolFull("leases: no free identity in the pool")

    def release(self, name, token):
        with self._locked() as fd:
            leases = self._load(fd)
            rec = self._owned(leases, name, token)
            del leases[name]
            self._save(fd, leases)
        log.info("leases: %s released by %s", name, rec["owner"])

    def renew(self, name, token):
        with self._locked() as fd:
            leases = self._load(fd)
            rec = self._owned(leases, name, token)
            rec["expires"] = self.clock() + self.ttl_s
            self._save(fd, leases)
        return self._public(name, rec)

    def list(self):
        with self._locked() as fd:
            return [self._public(name, rec) for name, rec in sorted(self._load(fd).items())]

    def how_to_free(self, name, owner):
        # The owner, because a release that failed late may have freed it, and then it can be someone else's by now.
        return ('while no start or stop runs and no agent uses the bot name, delete the entry "%s" from "leases" in %s if its '
                '"owner" is still "%s"' % (name, self.state_path, owner))

    # ---- rules ----
    @staticmethod
    def _public(name, rec):
        return Lease(name, rec["bot_env"], rec["owner"], rec["expires"])

    @staticmethod
    def _owned(leases, name, token):
        rec = leases.get(name) if isinstance(name, str) else None
        if rec is None or not isinstance(token, str) or not hmac.compare_digest(rec["token_hash"], _digest(token)):
            raise LeaseRefused("leases: no lease on %r with that token" % (name,))
        return rec

    def _is_gone(self, lease):
        if self.owner_gone is None:
            return False
        try:
            return self.owner_gone(lease) is True
        except Exception as e:
            log.warning("leases: owner check for %s failed (%s), keeping the lease", lease.name, type(e).__name__)
            return False

    def _lend(self, fd, leases, pool, owner):
        """Lend the first free identity and save, or return None. The caller holds the lock."""
        held = {os.path.realpath(rec["bot_env"]) for rec in leases.values()}
        for name, bot_env in pool.items():
            if name in leases or os.path.realpath(bot_env) in held:
                continue
            token = secrets.token_urlsafe(32)
            expires = self.clock() + self.ttl_s
            leases[name] = {"owner": owner, "bot_env": bot_env, "token_hash": _digest(token), "expires": expires}
            try:
                self._save(fd, leases)
            except LeaseUnclear as e:           # the caller gets no token, so take the record out again
                del leases[name]
                try:
                    self._save(fd, leases)
                except LeaseError as again:
                    raise LeaseUnclear(str(again), name) from e
                raise LeaseError(str(e)) from e
            log.info("leases: %s lent to %s", name, owner)
            return Lease(name, bot_env, owner, expires, token)
        return None

    # ---- files ----
    @contextlib.contextmanager
    def _locked(self):
        try:
            try:
                os.mkdir(self.state_dir, 0o700)     # not makedirs: a missing parent is a wrong path or a lost mount
            except FileExistsError:
                pass
            st = os.stat(self.state_dir)
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
                raise LeaseError("leases: %s must be a folder of this account with mode 0700" % self.state_dir)
            fd = os.open(os.path.join(self.state_dir, "leases.lock"), os.O_CREAT | os.O_RDWR, 0o600)
        except OSError as e:
            raise LeaseError("leases: cannot use the state folder: %s" % e) from e
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
            except OSError as e:
                raise LeaseError("leases: cannot lock the state folder: %s" % e) from e
            try:
                yield fd
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)      # closing is not enough if a child just forked with the fd
        finally:
            os.close(fd)

    def _load_pool(self):
        try:
            with open(self.pool_path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError, RecursionError) as e:
            raise LeaseError("lease pool: cannot read %s (%s)" % (self.pool_path, type(e).__name__)) from e
        return validate_pool(data)

    def _load(self, fd):
        try:
            try:
                with open(self.state_path, encoding="utf-8") as f:
                    leases = _validate_state(json.load(f))
            except FileNotFoundError:
                if os.fstat(fd).st_size:
                    raise LeaseError("leases: %s is gone, refusing to start empty" % self.state_path) from None
                return {}
            self._mark(fd)                  # a crash may have come between the first save and its mark
            return leases
        except (OSError, ValueError, RecursionError) as e:
            raise LeaseError("leases: cannot trust %s (%s), refusing" % (self.state_path, type(e).__name__)) from e

    def _save(self, fd, leases):
        """Write the state file. LeaseUnclear when it failed after the new file was in place, else LeaseError."""
        tmp = self.state_path + ".tmp"      # one fixed name: only the lock holder writes, and a crash leaves one file
        error = LeaseError
        try:
            with os.fdopen(os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
                json.dump({"version": VERSION, "leases": leases}, f, indent=1, sort_keys=True, allow_nan=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.state_path)
            error = LeaseUnclear
            dfd = os.open(self.state_dir, os.O_RDONLY)
            try:
                os.fsync(dfd)               # make the rename itself durable
            finally:
                os.close(dfd)
            self._mark(fd)
        except (OSError, ValueError) as e:
            raise error("leases: cannot write %s (%s)" % (self.state_path, type(e).__name__)) from e

    @staticmethod
    def _mark(fd):
        """Record in the lock file that a state file exists, so that losing it is noticed."""
        if not os.fstat(fd).st_size:
            os.write(fd, b"leases.json written\n")
            os.fsync(fd)


# ---- config ----
def from_env(owner_gone=None):
    """The configured FileLease, or None when both paths are unset (the default) or the config is invalid."""
    pool_path = os.environ.get("FLEETCTL_LEASE_POOL_PATH", "").strip()
    state_dir = os.environ.get("FLEETCTL_LEASE_STATE_DIR", "").strip()
    if not pool_path and not state_dir:
        return None
    from fleetctl.supervise import _num
    try:
        return FileLease(pool_path, state_dir, _num("FLEETCTL_LEASE_TTL_S", DEFAULT_TTL_S, 1), owner_gone)
    except LeaseError as e:
        log.error("fleetctl config: FLEETCTL_LEASE_POOL_PATH and FLEETCTL_LEASE_STATE_DIR: %s, no leases", e)
        return None

"""fleetctl/registry.py: the standing-session registry, filtered to the sessions this broker's host owns.

The registry is a JSON file (`FLEETCTL_REGISTRY_PATH`): {"sessions": [row, ...]} or a bare list of rows. A row
is one standing agent session. Schema, checked on every read (a session supervisor's rules):

  name        required, non-empty string, unique across the file
  cwd         required, non-empty string
  launch_cmd  required, non-empty string
  stood_down  optional, bool (true: the session is retired here and must not be resurrected)
  host        optional, non-empty string: the host that owns the session
  env         optional, object of string -> string
  harness     optional, non-empty string (default claude-code; codex uses its driver socket)
  run_as      optional, account name (fully-qualified names allowed); codex only, launches via sudo into
              the account's own tmux
  tmux_socket optional, the row's own tmux server: a socket name, or an absolute path (default: the
              configured FLEETCTL_TMUX_SOCKET server)
  tmux_cmd    optional, argv string run in place of `tmux` for this row (a sudo wrapper into the agent's
              account); requires an absolute tmux_socket
  other keys  allowed and passed through untouched

One bad row fails the whole read. A supervisor that silently dropped a mistyped row would stop watching that
session, and one that guessed would resurrect the wrong thing, so the file is either good or ignored.

HOST: a broker sets `BROKER_HOST` to the name its registry rows use for it. Only rows whose `host` equals it are
ours. A row with no `host` is a legacy row from before hosts existed: it belongs to whatever ran the registry
before, never to us. `BROKER_HOST` unset means nothing is ours, so a broker without the setting supervises
nothing (off by default).

LAST GOOD: a read, parse or schema failure logs and keeps the last good row set, so a half-written registry
cannot flap every session. A failure before any good read yields [] (fail closed: supervise nothing). The
cache is keyed by (registry path, BROKER_HOST): rows loaded under another path or host are never returned,
and an unconfigured load (path or host unset) drops the cache, so a re-enable starts fail closed again.

The host predicates (host_matches, live_elsewhere) are shared with zulip_wake.py so the chat auto-reply and
the supervisor agree on who owns a session.
"""
import json, logging, os, re, shlex

log = logging.getLogger("eph-broker.fleetctl.registry")

REQUIRED_STR = ("name", "cwd", "launch_cmd")


class RegistryError(ValueError):
    """The registry file failed the schema check. The message names the row and field."""


def broker_host():
    """This broker's host name (`BROKER_HOST`, read at call time). "" when unset."""
    return os.getenv("BROKER_HOST", "").strip()


def registry_path():
    """The registry file (`FLEETCTL_REGISTRY_PATH`, read at call time). "" when unset."""
    return os.getenv("FLEETCTL_REGISTRY_PATH", "").strip()


def session_rows(data):
    """The row list out of a parsed registry ({"sessions": [...]} or a bare list), unchecked. Used by readers
    that keep their own, looser rules (zulip_wake.py); anything else yields []."""
    rows = data.get("sessions", []) if isinstance(data, dict) else data
    return rows if isinstance(rows, list) else []


def validate(data):
    """A parsed registry -> its list of rows, or RegistryError on the first schema violation."""
    if isinstance(data, dict):
        if "sessions" not in data:
            raise RegistryError("registry: no 'sessions' list")
        rows = data["sessions"]
    else:
        rows = data
    if not isinstance(rows, list):
        raise RegistryError("registry: 'sessions' is not a list")
    seen = set()
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            raise RegistryError("registry: row %d is not an object" % i)
        for key in REQUIRED_STR:
            v = row.get(key)
            if not isinstance(v, str) or not v.strip():
                raise RegistryError("registry: row %d: %s must be a non-empty string" % (i, key))
        name = row["name"]
        if name in seen:
            raise RegistryError("registry: row %d: duplicate name %r" % (i, name))
        seen.add(name)
        if "stood_down" in row and not isinstance(row["stood_down"], bool):
            raise RegistryError("registry: row %d (%s): stood_down must be true or false" % (i, name))
        if "host" in row and (not isinstance(row["host"], str) or not row["host"].strip()):
            raise RegistryError("registry: row %d (%s): host must be a non-empty string" % (i, name))
        for key in ("harness", "codex_context_regex"):
            if key in row and (not isinstance(row[key], str) or not row[key].strip()):
                raise RegistryError("registry: row %d (%s): %s must be a non-empty string" % (i, name, key))
        if "run_as" in row:
            account = row["run_as"]
            if not isinstance(account, str) or not re.fullmatch(
                    r"[A-Za-z_][A-Za-z0-9_.-]{0,63}(@[A-Za-z0-9][A-Za-z0-9.-]{0,252})?\$?", account):
                raise RegistryError("registry: row %d (%s): run_as must be an account name" % (i, name))
            if row.get("harness") != "codex":
                raise RegistryError("registry: row %d (%s): run_as requires harness codex" % (i, name))
            try:
                argv = shlex.split(row["launch_cmd"])
            except ValueError:
                argv = []
            if not argv or not argv[0] or argv[0].startswith("-") or any("\0" in arg for arg in argv):
                raise RegistryError("registry: row %d (%s): run_as launch_cmd must be an argv string" % (i, name))
        if "tmux_socket" in row:
            sock = row["tmux_socket"]
            if (not isinstance(sock, str) or not sock.strip() or "\0" in sock
                    or ("/" in sock and not os.path.isabs(sock))):
                raise RegistryError("registry: row %d (%s): tmux_socket must be a socket name or an absolute "
                                    "path" % (i, name))
        if "tmux_cmd" in row:
            try:
                argv = shlex.split(row["tmux_cmd"]) if isinstance(row["tmux_cmd"], str) else []
            except ValueError:
                argv = []
            if not argv or not argv[0] or argv[0].startswith("-") or any("\0" in arg for arg in argv):
                raise RegistryError("registry: row %d (%s): tmux_cmd must be an argv string" % (i, name))
            if not os.path.isabs(row.get("tmux_socket") or ""):
                raise RegistryError("registry: row %d (%s): tmux_cmd requires an absolute tmux_socket path"
                                    % (i, name))
        for key in ("codex_state_dir", "codex_socket"):
            if row.get(key) is not None and not isinstance(row[key], str):
                raise RegistryError("registry: row %d (%s): %s must be a string or null" % (i, name, key))
        for key in ("hermes_peer_uid", "codex_context_window"):
            if key in row and (type(row[key]) is not int or row[key] < (1 if key == "codex_context_window" else 0)):
                raise RegistryError("registry: row %d (%s): %s must be a valid integer" % (i, name, key))
        env = row.get("env")
        if env is not None and (not isinstance(env, dict) or
                                not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items())):
            raise RegistryError("registry: row %d (%s): env must map strings to strings" % (i, name))
    return rows


def host_matches(row, host):
    """True only when `host` is set and the row names exactly that host. A row with no host never matches."""
    return bool(host) and isinstance(row, dict) and row.get("host") == host


def live_elsewhere(row, host=""):
    """True when the row claims a live session on some OTHER host: it names a host, is not stood down, and that
    host is not `host`. A legacy row (no host) never claims anything."""
    if not isinstance(row, dict):
        return False
    h = row.get("host")
    return isinstance(h, str) and bool(h.strip()) and h != host and row.get("stood_down") is not True


def ours(rows, host):
    """The rows this host owns (host_matches), in file order."""
    return [r for r in rows if host_matches(r, host)]


class RegistryLoader:
    """Reads, checks and host-filters the registry on every load(). path/host default to the config read at
    call time; tests pass both. load() never raises: on any failure it logs and returns the last good set."""

    def __init__(self, path=None, host=None):
        self._path = path
        self._host = host
        self._good = None           # last good host-filtered rows, None before the first good read
        self._good_key = None       # the (path, host) self._good was loaded under
        self.error = ""             # the last failure ("" after a good read), for status pages

    @property
    def path(self):
        return self._path if self._path is not None else registry_path()

    @property
    def host(self):
        return self._host if self._host is not None else broker_host()

    def load(self):
        path, host = self.path, self.host
        if not path or not host:
            # Not configured: nothing is ours. Not an error, so no log line on every sweep. Drop the cache so a
            # later re-enable cannot fall back to rows from before the disable.
            self._good, self._good_key = None, None
            self.error = ""
            return []
        try:
            with open(path) as f:
                rows = validate(json.load(f))
        except Exception as e:
            self.error = "%s: %s" % (type(e).__name__, e)
            log.warning("fleetctl registry: read of %s failed (%s) - keeping last good set", path, self.error)
            if self._good_key != (path, host):
                return []           # the last good set belongs to another path or host: fail closed
            return [dict(r) for r in self._good or []]
        self._good = [dict(r) for r in ours(rows, host)]
        self._good_key = (path, host)
        self.error = ""
        return [dict(r) for r in self._good]

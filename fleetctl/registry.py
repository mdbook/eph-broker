"""fleetctl/registry.py: the standing-session registry, filtered to the sessions this broker's host owns.

The registry is a JSON file (`FLEETCTL_REGISTRY_PATH`): {"sessions": [row, ...]} or a bare list of rows. A row
is one standing agent session. Schema, checked on every read (a session supervisor's rules):

  name        required, non-empty string, unique across the file
  cwd         required, non-empty string
  launch_cmd  required, non-empty string
  stood_down  optional, bool (true: the session is retired here and must not be resurrected)
  host        optional, non-empty string: the host that owns the session
  env         optional, object of string -> string
  harness     optional, non-empty string (default claude-code; codex uses its driver socket, hermes its gateway's
              health URL and socket and no tmux at all)
  run_as      optional, account name (fully-qualified names allowed); launches via sudo into the account's own
              tmux. Needs an explicit harness: codex, hermes (starts a service, no tmux), or claude-code with
              tmux_cmd and tmux_socket
  hermes_*    hermes_health_url (http/https) and hermes_socket (absolute path) are required with harness hermes,
              whose launch_cmd must be an argv string; hermes_home (absolute path, default the socket's folder)
              and hermes_context_window (positive int) are optional
  tmux_socket optional, the row's own tmux server: a socket name, or an absolute path (default: the
              configured FLEETCTL_TMUX_SOCKET server)
  tmux_cmd    optional, argv string run in place of `tmux` for this row (a sudo wrapper into the agent's
              account); requires an absolute tmux_socket
  inbox_cmd   optional, argv string run as the stall check's inbox listener for this row, in place of the default
              one with the row's bot_env (a sudo wrapper into the agent's account); bot_env is then not needed
  tree_cmd    optional, argv string run in place of the context watcher's own git check for this row (a sudo wrapper
              into the agent's account, see fleetctl/tree_check.py)
  inflight_cmd  optional, the same for the watcher's check for something still running (fleetctl/inflight_check.py)
  heartbeat_interval_high, heartbeat_interval_normal, heartbeat_interval_lean
              optional, whole seconds or "off". Not checked here: fleetctl/heartbeat.py reports a bad value and uses
              its default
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
import json, logging, os, re, shlex, urllib.parse

log = logging.getLogger("eph-broker.fleetctl.registry")

REQUIRED_STR = ("name", "cwd", "launch_cmd")


def _is_argv(text):
    """True when `text` splits into a runnable argv: quoted properly, with a program name that is not an option."""
    try:
        argv = shlex.split(text) if isinstance(text, str) else []
    except ValueError:
        return False
    return bool(argv) and bool(argv[0]) and not argv[0].startswith("-") and not any("\0" in arg for arg in argv)


def _is_http_url(url):
    """True for a plain http(s) URL with a host. No credentials: the registry is not a place for them."""
    if not isinstance(url, str) or not re.fullmatch(r"[!-~]+", url):
        return False
    try:
        parts = urllib.parse.urlsplit(url)
        parts.port                                  # raises on a port that is not a number in range
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.hostname) and "@" not in parts.netloc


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
            if row.get("harness") not in ("codex", "claude-code", "hermes"):
                raise RegistryError("registry: row %d (%s): run_as requires harness codex, hermes or claude-code"
                                    % (i, name))
            # Claude Code has no driver socket: its account's tmux server is the only way to see or clear it.
            if row["harness"] == "claude-code" and "tmux_cmd" not in row:
                raise RegistryError("registry: row %d (%s): run_as with harness claude-code requires tmux_cmd and "
                                    "tmux_socket" % (i, name))
            if not _is_argv(row["launch_cmd"]):
                raise RegistryError("registry: row %d (%s): run_as launch_cmd must be an argv string" % (i, name))
        if "hermes_health_url" in row and not _is_http_url(row["hermes_health_url"]):
            raise RegistryError("registry: row %d (%s): hermes_health_url must be an http or https URL without "
                                "credentials" % (i, name))
        for key in ("hermes_socket", "hermes_home"):
            if key in row and (not isinstance(row[key], str) or not os.path.isabs(row[key]) or "\0" in row[key]):
                raise RegistryError("registry: row %d (%s): %s must be an absolute path" % (i, name, key))
        if row.get("harness") == "hermes":
            if "hermes_health_url" not in row or "hermes_socket" not in row:
                raise RegistryError("registry: row %d (%s): harness hermes requires hermes_health_url and "
                                    "hermes_socket, with or without run_as" % (i, name))
            if not _is_argv(row["launch_cmd"]):              # run directly, never through a shell or tmux
                raise RegistryError("registry: row %d (%s): hermes launch_cmd must be an argv string" % (i, name))
        if "tmux_socket" in row:
            sock = row["tmux_socket"]
            if (not isinstance(sock, str) or not sock.strip() or "\0" in sock
                    or ("/" in sock and not os.path.isabs(sock))):
                raise RegistryError("registry: row %d (%s): tmux_socket must be a socket name or an absolute "
                                    "path" % (i, name))
        if "tmux_cmd" in row:
            if not _is_argv(row["tmux_cmd"]):
                raise RegistryError("registry: row %d (%s): tmux_cmd must be an argv string" % (i, name))
            if not os.path.isabs(row.get("tmux_socket") or ""):
                raise RegistryError("registry: row %d (%s): tmux_cmd requires an absolute tmux_socket path"
                                    % (i, name))
        for key in ("inbox_cmd", "tree_cmd", "inflight_cmd"):
            if key in row and not _is_argv(row[key]):
                raise RegistryError("registry: row %d (%s): %s must be an argv string" % (i, name, key))
        for key in ("codex_state_dir", "codex_socket"):
            if row.get(key) is not None and not isinstance(row[key], str):
                raise RegistryError("registry: row %d (%s): %s must be a string or null" % (i, name, key))
        for key, least in (("hermes_peer_uid", 0), ("codex_context_window", 1), ("hermes_context_window", 1)):
            if key in row and (type(row[key]) is not int or row[key] < least):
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


def named_row(name):
    """Look up a local row for a one-shot caller. Refuse missing config, bad reads and unknown names rather
    than falling back to the default server for an agent that might live on another server."""
    loader = RegistryLoader()
    if not loader.path or not loader.host:
        raise RegistryError("fleetctl: set FLEETCTL_REGISTRY_PATH and BROKER_HOST")
    rows = loader.load()
    if loader.error:
        raise RegistryError("fleetctl: cannot load registry: %s" % loader.error)
    for row in rows:
        if row["name"] == name:
            return row
    raise RegistryError("fleetctl: unknown agent %r on host %s (valid names: %s)"
                        % (name, loader.host, ", ".join(sorted(r["name"] for r in rows)) or "none"))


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

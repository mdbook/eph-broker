"""fleetctl/registry.py: the standing-session registry, filtered to the sessions this broker's host owns.

The registry is a JSON file (`FLEETCTL_REGISTRY_PATH`): {"sessions": [row, ...]} or a bare list of rows. A row
is one standing agent session. Schema, checked on every read (a session supervisor's rules):

  name        required, non-empty string, unique across the file
  cwd         required, non-empty string
  launch_cmd  required, non-empty string; optional with watch_only
  watch_only  optional, bool (true: something else starts this session. The supervise loop checks it and pages when it
              stays down, but never starts it. Unlike stood_down, everything else works as for any row)
  stood_down  optional, bool (true: the session is retired here and must not be resurrected)
  stand_down_modes  optional, list of fleet modes (fleetctl/mode.py) in which load() returns the row as stood down
  respawn_on_mode  optional, bool (true: restarted once when a mode change gives it another model, see
              fleetctl/mode_restarts.py)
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
  restart_cmd  optional, argv string that restarts the running agent, run (through sudo with run_as) instead of ending
              its session. Without it hermes rows, and codex rows with run_as but no tmux_cmd, are never restarted
  heartbeat_interval_high, heartbeat_interval_normal, heartbeat_interval_lean
              optional, whole seconds or "off". Not checked here: fleetctl/heartbeat.py reports a bad value and uses
              its default
  bus_name    optional, the agent's name on the bus when it is not `name` (a borrowed bot), lowercase. See bus_names()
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

MODE: with a mode source configured (FLEETCTL_MODE_PATH), load() returns a row whose `stand_down_modes` lists the
current mode of its harness's axis with `stood_down` true, so every reader treats it like a retired row: it is not
restarted, and a session that is running is left alone. A mode that cannot be told stands nobody down. Only the
returned copies change, never the file or the last good set.

TEMPORARY AGENTS: `FLEETCTL_SESSIONS_DIR` (unset: off) is a folder with one `*.json` file per agent started for one job.
A file holds one row with the keys above, `temporary` (must be true) and optionally `expires_at` (Unix seconds). load()
adds this host's rows to the registry's. The folder is refused unless it is ours (or root's) and nobody else can write to
it. A bad file is logged and skipped, and so is a row that reuses a name, bus name or control socket of the registry
file. Of two rows with one name or control socket both are skipped. A row past its `expires_at`, or with an `ended_at`
(end() writes it once the session is gone), does not count any more. In the registry file itself `temporary` means nothing.

LEASED AGENTS: with `FLEETCTL_LEASED_PATH` set, a loader made with pool=leased.from_env adds one temporary row for each pool
bot that is lent to a session on this host (fleetctl/leased.py). bus_names() knows them too. A lease that reuses a name,
bus name or control socket of any row above is refused and logged, and so are two that share a bot or a session.
lease_refusals() says why a bot of the pool is nobody. These rows have no `cwd` and no `launch_cmd`.

The host predicates (host_matches, live_elsewhere) are shared with zulip_wake.py so the chat auto-reply and
the supervisor agree on who owns a session.
"""
import collections, contextlib, json, logging, os, re, shlex, stat, threading, time, urllib.parse

from fleetctl import leased, mode as fleet_mode
from fleetctl.bus import NAME_RE

log = logging.getLogger("eph-broker.fleetctl.registry")

REQUIRED_STR = ("name", "cwd")     # launch_cmd too, except with watch_only
MAX_ROW_BYTES = 65536           # one temporary agent's file

# Shared by every loader in the process (each fleetctl part has its own), so a change is logged once and not per part.
_mode_lock = threading.Lock()       # guards the two below and every read of the mode source
_mode_down = set()                  # (path, host, name) of the rows the mode stands down
_mode_env = (None, None)            # (the settings it was built from, the ModeSource or None)


def _mode_source():
    """The configured ModeSource, or None. Kept until its settings change, since it remembers what it has logged. Call
    with _mode_lock held."""
    global _mode_env
    settings = (os.getenv("FLEETCTL_MODE_PATH", ""), os.getenv("FLEETCTL_MODE_KEYS", ""))
    if _mode_env[0] != settings:
        _mode_env = (settings, fleet_mode.from_env())
    return _mode_env[1]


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
        for key in ("stood_down", "respawn_on_mode", "watch_only"):
            if key in row and not isinstance(row[key], bool):
                raise RegistryError("registry: row %d (%s): %s must be true or false" % (i, name, key))
        if "launch_cmd" in row or not is_watch_only(row):
            if not isinstance(row.get("launch_cmd"), str) or not row["launch_cmd"].strip():
                raise RegistryError("registry: row %d (%s): launch_cmd must be a non-empty string" % (i, name))
        if "stand_down_modes" in row:
            modes = row["stand_down_modes"]
            if not isinstance(modes, list) or not all(m in fleet_mode.MODES for m in modes):
                raise RegistryError("registry: row %d (%s): stand_down_modes must be a list with values from %s"
                                    % (i, name, ", ".join(fleet_mode.MODES)))
        if "bus_name" in row and not (isinstance(row["bus_name"], str) and re.fullmatch(NAME_RE, row["bus_name"])):
            raise RegistryError("registry: row %d (%s): bus_name must be lowercase letters, digits, '.', '_' or '-'"
                                % (i, name))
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
            if "launch_cmd" in row and not _is_argv(row["launch_cmd"]):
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
            # Run directly, never through a shell or tmux.
            if "launch_cmd" in row and not _is_argv(row["launch_cmd"]):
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
        for key in ("inbox_cmd", "tree_cmd", "inflight_cmd", "restart_cmd"):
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


def is_watch_only(row):
    """Whether something other than fleetctl starts the row's session. Such a row may have no launch_cmd."""
    return row.get("watch_only") is True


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


# ---- temporary agents ----
_told = {}                      # what a problem is about -> the problems logged, so that a sweep does not repeat them


def _tell(about, problems):
    for text in sorted(set(problems) - _told.get(about, set())):
        log.error("fleetctl registry: %s", text)
    _told[about] = set(problems)


def sessions_dir():
    """The folder of temporary agents (`FLEETCTL_SESSIONS_DIR`, read at call time). "" when unset."""
    return os.getenv("FLEETCTL_SESSIONS_DIR", "").strip()


def _check_private(fd, what):
    st = os.fstat(fd)
    if st.st_uid not in (os.geteuid(), 0) or st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise RegistryError("others can write to %s" % what)


@contextlib.contextmanager
def _open_folder(folder):
    """A descriptor of the folder, checked. Everything after goes through it, so the folder can't be swapped."""
    if not os.path.isabs(folder):
        raise RegistryError("not an absolute path")
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        _check_private(fd, "the folder")
        yield fd
    finally:
        os.close(fd)


def _row_files(folder_fd):
    return sorted(f for f in os.listdir(folder_fd) if f.endswith(".json") and not f.startswith("."))


@contextlib.contextmanager
def _open_row(folder_fd, file, flags=os.O_RDONLY, private=True):
    """(descriptor, content) of one agent's file. With `private` false the caller has to call _check_private() itself."""
    fd = os.open(file, flags | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder_fd)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise RegistryError("not a regular file")
        if private:
            _check_private(fd, "the file")
        raw = os.read(fd, MAX_ROW_BYTES + 1)
        if len(raw) > MAX_ROW_BYTES:
            raise RegistryError("larger than %d bytes" % MAX_ROW_BYTES)
        yield fd, raw
    finally:
        os.close(fd)


def _is_time(value):
    return type(value) in (int, float) and abs(value) < 1e12     # False for NaN and infinity too


def _is_over(row, now):
    return "ended_at" in row or (_is_time(row.get("expires_at")) and row["expires_at"] <= now)


def _bus_name(row):
    """The row's name on the bus, or "" for a row without a usable one. For rows that may not have been checked."""
    value = row.get("bus_name", row.get("name"))
    return value.strip().lower() if isinstance(value, str) else ""


def _sockets(row):
    """The paths that lead to the row's session."""
    return {row[key] for key in ("codex_socket", "codex_state_dir", "hermes_socket")
            if row.get(key) and isinstance(row[key], str)}


def _claims(row):
    """What no temporary row may share with a row of the registry file: names, and the sockets that lead to a session."""
    return {_bus_name(row), str(row.get("name")).strip().lower()} | _sockets(row)


def _temporary_rows(folder, standing):
    """(rows, blocked): the usable rows of the folder, any host, next to the registry file's rows `standing`. `blocked`
    holds the bus names of the skipped ones: such an agent may well run, so its DMs must not count as another row's."""
    if not folder:
        return [], set()
    now, taken = time.time(), set().union(*(_claims(r) for r in standing))
    found, problems, blocked = [], [], set()
    try:
        with _open_folder(folder) as folder_fd:
            for file in _row_files(folder_fd):
                row = None
                try:
                    with _open_row(folder_fd, file, private=False) as (fd, raw):
                        row = json.loads(raw)           # first, for its bus name: see `blocked`
                        _check_private(fd, "the file")  # before anything in the row is believed, even that it is over
                    if isinstance(row, dict) and _is_over(row, now):
                        continue
                    validate([row])
                    if row.get("temporary") is not True:
                        raise RegistryError("temporary must be true")
                    if leased.KEY in row:
                        raise RegistryError("%s is not a key for a file" % leased.KEY)
                    if "expires_at" in row and not _is_time(row["expires_at"]):
                        raise RegistryError("expires_at must be a time in Unix seconds")
                    if _claims(row) & taken:
                        raise RegistryError("the registry file already has %s" % ", ".join(sorted(_claims(row) & taken)))
                    found.append(row)
                except FileNotFoundError:               # removed since the listing
                    continue
                except (OSError, ValueError, RecursionError) as e:
                    problems.append("skipping %s in %s: %s" % (file, folder, e))
                    if isinstance(row, dict):
                        blocked.add(_bus_name(row))
    except (OSError, ValueError) as e:
        _tell(folder, ["no temporary agents, refusing FLEETCTL_SESSIONS_DIR=%s: %s" % (folder, e)])
        return [], set()
    names = collections.Counter(row["name"].strip().lower() for row in found)
    sockets = collections.Counter(path for row in found for path in _sockets(row))
    rows = [row for row in found if names[row["name"].strip().lower()] == 1
            and all(sockets[path] == 1 for path in _sockets(row))]
    blocked.update(_bus_name(row) for row in found if row not in rows)
    problems += ["skipping every row named %r in %s: there are %d" % (name, folder, n)
                 for name, n in names.items() if n > 1]
    problems += ["skipping every row with the socket or state folder %s in %s: there are %d" % (path, folder, n)
                 for path, n in sockets.items() if n > 1]
    _tell(folder, problems)
    return rows, blocked - taken


def _leased_rows(agents, host, standing, temporary, blocked):
    """(rows, refused) of a LeasedAgents (None: off) next to the other rows: a row for each bot lent to a session on this
    host, and {bus name: why} for every other bot of the pool."""
    if agents is None or not host:
        return [], {}
    about = ("leased", agents.source.about)
    try:
        bots = agents.source.bots()
    except (OSError, ValueError) as e:
        _tell(about, ["no leased agents, can't use FLEETCTL_LEASED_PATH=%s: %s" % (agents.source.about, e)])
        return [], {}
    taken = blocked.union(*(_claims(r) for r in standing + temporary))
    lent = [bot for bot in bots if bot.owner and bot.host == host]
    times = collections.Counter(bot.name for bot in bots)
    sessions = collections.Counter(bot.owner.lower() for bot in lent)
    refused = {bot.name: "the bot %s has no live lease on this host" % bot.name for bot in bots}
    rows, problems = [], []
    for bot in lent:
        try:
            row = agents.row(bot)
            validate([dict(row, cwd="/", watch_only=True)])     # the keys from the settings and the bus name
            if _claims(row) & taken:
                raise RegistryError("another agent already has %s" % ", ".join(sorted(_claims(row) & taken)))
            if times[bot.name] > 1 or sessions[bot.owner.lower()] > 1:
                raise RegistryError("the bot or the session is in more than one lease")
        except ValueError as e:
            problems.append("refusing the lease of %s to %s: %s" % (bot.name, bot.owner, e))
            refused[bot.name] = "the lease of %s was refused: %s" % (bot.name, e)
        else:
            rows.append(row)
            del refused[bot.name]
    _tell(about, problems)
    return rows, refused


def _bus_rows():
    """(standing, temporary, blocked) for the names on the bus, any host. Raises when the registry file can't be read."""
    with open(registry_path()) as f:
        standing = [r for r in session_rows(json.load(f))
                    if isinstance(r, dict) and isinstance(r.get("name"), str) and r["name"].strip()]
    return (standing,) + _temporary_rows(sessions_dir(), standing)


def lease_refusals():
    """{bus name: why} for the bots of the pool that are no agent's of this host right now. Raises as bus_names() does."""
    agents = leased.from_env()
    if agents is None or not registry_path():
        return {}
    return _leased_rows(agents, broker_host(), *_bus_rows())[1]


def bus_names():
    """{bus name: registry name} for every row, any host: who may send, and as which row. SenderMap maps each message
    through it, whatever the request word. A name that two live rows claim belongs to neither; a retired row only has
    its name while no live row uses it. Raises when the registry file can't be read."""
    if not registry_path():
        return {}
    standing, temporary, blocked = _bus_rows()
    claimed = {}
    for row in standing + temporary + _leased_rows(leased.from_env(), broker_host(), standing, temporary, blocked)[0]:
        claimed.setdefault(_bus_name(row), []).append(row)
    out, problems = {}, []
    for bus_name, rows in claimed.items():
        rows = [r for r in rows if r.get("stood_down") is not True] or rows
        if len(rows) == 1 and bus_name and bus_name not in blocked:
            out[bus_name] = rows[0]["name"]
        else:
            problems.append("nobody is %r on the bus, it is claimed by more than one row or by a bad one: %s"
                            % (bus_name, ", ".join(sorted(r["name"] for r in rows))))
    _tell("bus", problems)
    return out


def every_row():
    """The rows of every host as the files have them, with the temporary agents and without the mode. Raises when the
    registry can't be read: there is no last good copy here."""
    if not registry_path():
        raise RegistryError("fleetctl: set FLEETCTL_REGISTRY_PATH")
    with open(registry_path()) as f:
        standing = validate(json.load(f))
    return standing + _temporary_rows(sessions_dir(), standing)[0]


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
    call time; tests pass both. load() never raises: on any failure it logs and returns the last good set, with the
    current mode applied either way. The rows of temporary agents are read anew each time and have no last good copy.
    `pool`, a callable like leased.from_env, adds the leased agents; without it there are none."""

    def __init__(self, path=None, host=None, folder=None, pool=None):
        self._path = path
        self._host = host
        self._folder = folder       # of the temporary agents
        self._pool = pool or (lambda: None)
        self._standing = []         # every host's rows, from the read that gave self._good
        self._good = None           # last good host-filtered rows, None before the first good read
        self._good_key = None       # the (path, host) self._good was loaded under
        self.error = ""             # the last failure ("" after a good read), for status pages

    @property
    def path(self):
        return self._path if self._path is not None else registry_path()

    @property
    def host(self):
        return self._host if self._host is not None else broker_host()

    @property
    def folder(self):
        return self._folder if self._folder is not None else sessions_dir()

    def pin(self):
        """Stay with the paths and host of now, whatever the settings say later."""
        self._path, self._host, self._folder = self.path, self.host, self.folder
        pool = self._pool()
        self._pool = lambda: pool

    def end(self, row, now):
        """Mark a temporary agent as ended: write `ended_at` into its file, if that still holds exactly `row`. It is
        written in place, so a file that is replaced meanwhile, for a new agent, is left alone. True when it was
        marked."""
        folder, why = self.folder, "its file has changed or can't be used"
        try:
            with _open_folder(folder) as folder_fd:
                for file in _row_files(folder_fd):
                    try:
                        with _open_row(folder_fd, file, os.O_RDWR) as (fd, raw):
                            if json.loads(raw) == row:
                                # One write that covers the old content; JSON allows the spaces after it.
                                text = json.dumps(dict(row, ended_at=now)).encode().ljust(len(raw))
                                if os.pwrite(fd, text, 0) != len(text):
                                    raise OSError("short write")
                                _told.pop((folder, row["name"]), None)
                                return True
                    except (OSError, ValueError, RecursionError) as e:
                        why = "%s: %s" % (file, e)
        except (OSError, ValueError) as e:
            why = str(e)
        _tell((folder, row["name"]), ["could not mark %s as ended: %s" % (row["name"], why)])
        return False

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
            return self._with_mode(self._with_temporary(host), path, host)
        self._good = [{k: v for k, v in r.items() if k not in ("temporary", leased.KEY)} for r in ours(rows, host)]
        self._standing = rows
        self._good_key = (path, host)
        self.error = ""
        return self._with_mode(self._with_temporary(host), path, host)

    def _with_temporary(self, host):
        temporary, blocked = _temporary_rows(self.folder, self._standing)
        lent = _leased_rows(self._pool(), host, self._standing, temporary, blocked)[0]
        return (self._good or []) + ours(temporary, host) + lent

    def _with_mode(self, rows, path, host):
        """Copies of `rows`, with stood_down true on those whose stand_down_modes lists the current mode."""
        rows = [dict(r) for r in rows]
        with _mode_lock:
            source = _mode_source()
            if source is None:
                return rows
            for row in rows:
                key = (path, host, row["name"])
                if row.get("stood_down") is True:       # retired in the file: the mode has no say
                    _mode_down.discard(key)
                    continue
                mode, down = None, False
                if row.get("stand_down_modes"):
                    mode, error = source.for_row(row)
                    # An unreadable mode comes back as the default with an error, so that pair stands nobody down.
                    told = not (error and mode == fleet_mode.DEFAULT_MODE)
                    down = told and mode in row["stand_down_modes"]
                if down:
                    row["stood_down"] = True
                    if key not in _mode_down:
                        _mode_down.add(key)
                        log.info("fleetctl registry: %s is stood down by the mode (%s): not restarted, a running "
                                 "session is left alone", row["name"], mode)
                elif key in _mode_down:
                    _mode_down.discard(key)
                    log.info("fleetctl registry: %s is no longer stood down by the mode", row["name"])
        return rows

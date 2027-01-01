"""fleetctl/leased.py: agents that exist only as a lease on a pool bot, for clears and the context watcher.

Some other program lends the bots of a pool to helpers it starts itself and keeps a file about it. fleetctl only reads that
file, on every lookup, and each bot leased to this host gives one temporary row (fleetctl/registry.py builds and checks
it): named after the lease's owner, which is the helper's session, with the bot as its `bus_name`. The row is gone as soon
as the lease is. Only the clear driver and the context watcher ask for these rows. The supervise loop never sees them, so
nobody starts, restarts, checks or pages about one. Claude Code sessions only.

A LeaseSource says which bots there are and who has them. PoolFile reads this shape, other keys are ignored:

  {"bots": [{"id": "pool-1", "state": "leased", "leased_to": "helper-x", "host": "box-a"}, ...]}

`id` is the bot's name on the bus. A bot is leased when its `state` is `leased`. A row without `host` belongs to another
box. One bad row fails the whole read. A row may name the bot's env file: that is never used or opened.

Off by default: from_env() returns None unless FLEETCTL_LEASED_PATH is set. Settings are in docs/fleetctl.md.
"""
import abc
import collections
import fnmatch
import json
import os
import re
import shlex
import stat

MAX_BYTES = 1024 * 1024
KEY = "pool_lease"              # marks a row from here; the registry takes it from no file
DEFAULT_NAMES = "*"
DEFAULT_NUDGE = "Your context was cleared. Read the brief in your working folder again, then carry on with your work."
DEFAULT_FLOOR, DEFAULT_CEILING, DEFAULT_IDLE_S = 100000, 150000, 600.0
_SESSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")        # what the tmux runtime can address
_FOLDER_KEYS = ("tree_cmd", "inflight_cmd")                     # commands that are told the agent's folder

# One bot of the pool. owner is the session it is lent to, "" when it is not lent; host is "" when the source names none.
Bot = collections.namedtuple("Bot", "name owner host")
# The context watcher's limits for every leased agent: tokens, tokens, and the idle seconds past the ceiling.
Limits = collections.namedtuple("Limits", "floor ceiling idle_s")


class LeaseSource(abc.ABC):
    """Who has which bot right now."""

    about = ""          # names the source in log lines

    @abc.abstractmethod
    def bots(self):
        """Every Bot of the pool, lent or not, read anew. Raises OSError or ValueError when that can't be told."""


class PoolFile(LeaseSource):
    def __init__(self, path):
        self.path = self.about = path

    def bots(self):
        if not os.path.isabs(self.path):
            raise ValueError("not an absolute path")
        fd = os.open(self.path, os.O_RDONLY | os.O_NONBLOCK)        # a FIFO must not block
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("not a regular file")
            raw = f.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("larger than %d bytes" % MAX_BYTES)
        try:
            data = json.loads(raw)
        except RecursionError:
            raise ValueError("nested too deeply") from None
        rows = data.get("bots") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise ValueError("no 'bots' list")
        return [self._bot(i, row) for i, row in enumerate(rows)]

    @staticmethod
    def _bot(i, row):
        if not isinstance(row, dict):
            raise ValueError("row %d is not an object" % i)
        name, state, owner, host = (row.get(key) for key in ("id", "state", "leased_to", "host"))
        if not isinstance(name, str) or not name.strip() or not isinstance(state, str):
            raise ValueError("row %d needs an id and a state" % i)
        if host is not None and not isinstance(host, str):
            raise ValueError("row %d: host is not a text" % i)
        if state != "leased":
            owner = ""
        elif not isinstance(owner, str) or not owner.strip():
            raise ValueError("row %d is leased to nobody" % i)
        return Bot(name.strip().lower(), owner, host or "")


class LeasedAgents:
    """A LeaseSource with what the settings say about its agents. `names` is a shell pattern for their sessions, `keys` are
    the registry keys every row gets."""

    def __init__(self, source, names=DEFAULT_NAMES, keys=None):
        self.source, self.names, self.keys = source, names, dict(keys or {})

    def row(self, bot):
        """The row of a lent Bot, without a `cwd`: see with_folder(). ValueError when these settings don't allow it."""
        if not _SESSION.fullmatch(bot.owner):
            raise ValueError("%r is not a session name" % bot.owner)
        if not fnmatch.fnmatchcase(bot.owner, self.names):
            raise ValueError("%s does not match FLEETCTL_LEASED_NAMES" % bot.owner)
        for key in _FOLDER_KEYS:
            if "{cwd}" not in self.keys.get(key, "{cwd}"):      # it would answer for another agent's folder
                raise ValueError("FLEETCTL_LEASED_%s has no {cwd}" % key.upper())
        return dict(self.keys, name=bot.owner, host=bot.host, bus_name=bot.name, temporary=True, **{KEY: True})


def is_leased(row):
    return row.get(KEY) is True


def with_folder(row, cwd):
    """The row with its agent's folder, also in the commands that ask for it."""
    out = dict(row, cwd=cwd)
    for key in _FOLDER_KEYS:
        if key in row:
            out[key] = " ".join(shlex.quote(arg.replace("{cwd}", cwd)) for arg in shlex.split(row[key]))
    return out


# ---- config ----
def _text(key):
    return os.environ.get("FLEETCTL_LEASED_" + key, "").strip()


def from_env():
    """The configured LeasedAgents, or None when FLEETCTL_LEASED_PATH is unset (the default)."""
    path = _text("PATH")
    if not path:
        return None
    keys = {key: _text(key.upper()) for key in ("tmux_socket", "tmux_cmd") + _FOLDER_KEYS}
    return LeasedAgents(PoolFile(path), _text("NAMES") or DEFAULT_NAMES, {k: v for k, v in keys.items() if v})


def nudge_from_env():
    """The line typed after a clear of a leased agent, or None when there are none."""
    return (_text("NUDGE") or DEFAULT_NUDGE) if _text("PATH") else None

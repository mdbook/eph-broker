"""fleetctl/mode.py: which operating mode the fleet is in: high, normal, lean, min or zero.

A `ModeSource` answers read(axis) with the mode and an error text. An axis is one independent mode setting: a fleet
usually has one, and a harness on its own quota can have another. for_row(row) picks the axis from the row's harness.

`FileModeSource` reads lines like `FLEET_MODE: lean` from a text file that may hold anything else too. The key before
the colon is the axis. Only a line that starts with the key and holds nothing but one mode after it counts. A line with
extra text is never guessed at: it is left out and named in the error text.

Unlike the floors file (fleetctl/context.py) no last good copy is kept: when the mode cannot be told, it is `normal`
with an error text, so an old `zero` cannot outlive the file that said it. The file is read again on every call.

Off by default: FLEETCTL_MODE_PATH unset means from_env() returns None. The registry (fleetctl/registry.py) returns
rows that list the current mode in `stand_down_modes` as stood down, and fleetctl/mode_restarts.py restarts agents that
get another model. A new source is a `ModeSource` subclass.

A `ModeSink` changes the mode. `FileModeSink` edits three lines of one axis in that same file, `KEY: mode`,
`KEY_SINCE: date` and `KEY_BY: who`, and no other byte. It adds no line: each of the three has to be there once. The
command around it is fleetctl/mode_set.py.
"""
import abc, contextlib, fcntl, logging, os, re, shutil, tempfile, time

log = logging.getLogger("eph-broker.fleetctl.mode")

MODES = ("high", "normal", "lean", "min", "zero")
DEFAULT_MODE = "normal"
DEFAULT_KEY = "FLEET_MODE"
DEFAULT_HARNESS = "claude-code"         # a registry row without `harness`
_KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class ModeSource(abc.ABC):
    """Where the fleet's mode comes from. `keys` maps a harness to its axis; the others use DEFAULT_KEY."""

    def __init__(self, keys=None):
        self.keys = dict(keys or {})

    @abc.abstractmethod
    def read(self, axis):
        """(mode, error) for one axis, never raises. mode is always one of MODES: DEFAULT_MODE when it cannot be told.
        error is "" when all is well. A text next to a usable mode is a warning about the source."""

    def set_by(self, axis):
        """Who set the axis's mode, or None when that can't be told. The default can't tell."""
        return None

    def axes(self):
        """Every axis that a row can be on, DEFAULT_KEY first."""
        return [DEFAULT_KEY] + sorted(set(self.keys.values()) - {DEFAULT_KEY})

    def axis_for(self, row):
        """The axis of one registry row's harness."""
        return self.keys.get(row.get("harness", DEFAULT_HARNESS), DEFAULT_KEY)

    def for_row(self, row):
        """read() for one registry row, on its harness's axis."""
        return self.read(self.axis_for(row))


class FileModeSource(ModeSource):
    """Modes from `KEY: mode` lines in a file. Logs each distinct problem once, and again only if it comes back after
    a clean read."""

    def __init__(self, path, keys=None):
        super().__init__(keys)
        self.path = path
        self._logged = {}               # axis -> problems logged since its last clean read; None -> the file's own

    def read(self, axis):
        try:
            with open(self.path, encoding="utf-8", errors="replace") as f:
                values = [line[len(axis) + 1:].strip() for line in f if line.startswith(axis + ":")]
        except OSError as e:
            return self._report(None, DEFAULT_MODE, "mode file unusable: %s" % e)
        self._report(None, None, "")
        return self._report(axis, *self._pick(axis, values))

    def set_by(self, axis):
        """The value of the one `KEY_BY` line, None without exactly one."""
        try:
            with open(self.path, encoding="utf-8", errors="replace") as f:
                values = [line.partition(":")[2].strip() for line in f if line.startswith(axis + "_BY:")]
        except OSError:
            return None
        return values[0] if len(values) == 1 else None

    def _pick(self, axis, values):
        """(mode, error) from every value the file gives this axis."""
        good = [v for v in values if v in MODES]
        bad = [v for v in values if v not in MODES]
        problems = []
        if bad:
            problems.append("not exactly one of %s: %s" % ("/".join(MODES), ", ".join(repr(v[:80]) for v in bad[:3])))
        if not good:
            problems.insert(0, "no usable %s line" % axis)
        elif len(set(good)) > 1:
            problems.insert(0, "%s lines disagree (%s)" % (axis, ", ".join(good[:5])))
        elif len(good) > 1:
            problems.insert(0, "%s is listed %d times" % (axis, len(good)))
        mode = good[0] if len(set(good)) == 1 else DEFAULT_MODE
        return mode, "%s: %s" % (self.path, "; ".join(problems)) if problems else ""

    def _report(self, scope, mode, error):
        """Log a new problem, or the end of the old ones. Returns (mode, error) unchanged."""
        if not error:
            if self._logged.pop(scope, None):
                log.info("fleetctl mode: %s reads cleanly again", scope or self.path)
        elif error not in self._logged.setdefault(scope, set()):
            self._logged[scope].add(error)
            log.error("fleetctl mode: %s (using %s)", error, mode)
        return mode, error


class ModeError(ValueError):
    """The mode was not changed. The text says why."""


class ModeSink(abc.ABC):
    """Where a new mode is written."""

    @abc.abstractmethod
    def write(self, axis, mode, by, expected, dry_run=False):
        """Change one axis from the mode `expected` to `mode`, in the name of `by`. True when it was changed, False when
        it is `mode` already. Raises ModeError or OSError, with nothing changed, when it can't or when the mode is not
        `expected`. With `dry_run` the answer is the same, but nothing is written."""


class FileModeSink(ModeSink):
    """Edits the file that FileModeSource reads. The new content goes to a file next to it, which is checked and then
    renamed over it, so a reader sees the old file or the new one. Writers take turns with a lock on the file itself,
    which leaves no lock file behind. An editor doesn't take it, so the file is compared once more before the rename."""

    def __init__(self, path):
        self.path = path

    def write(self, axis, mode, by, expected, dry_run=False):
        if mode not in MODES or expected not in MODES:
            raise ModeError("the mode must be one of %s" % "/".join(MODES))
        by = by.strip()
        if not by or not by.isprintable():
            raise ModeError("who changes the mode must be one line of text")
        path = os.path.realpath(self.path)              # a rename over a symlink would replace the link
        with self._locked(path) as f:
            old = f.read()
            new = self._edit(old, axis, mode, by, expected)
            if new is not None and not dry_run:
                self._replace(path, os.fstat(f.fileno()), old, new, axis, mode)
        return new is not None

    @staticmethod
    @contextlib.contextmanager
    def _locked(path):
        """The open file, locked. Tried again when another writer has replaced it while this one waited."""
        while True:
            with open(path, "r+b") as f:                # NFS locks only a file that is open for writing
                fcntl.flock(f, fcntl.LOCK_EX)
                if os.path.samestat(os.fstat(f.fileno()), os.stat(path)):
                    yield f
                    return

    def _edit(self, old, axis, mode, by, expected):
        """The new content, or None when the mode is `mode` already."""
        lines = old.splitlines(keepends=True)           # bytes: at the same line ends as FileModeSource
        for key, value in ((axis, mode), (axis + "_SINCE", time.strftime("%Y-%m-%d")), (axis + "_BY", by)):
            head = key.encode() + b":"
            found = [i for i, line in enumerate(lines) if line.startswith(head)]
            if len(found) != 1:
                raise ModeError("%s: want exactly one %s line, found %d" % (self.path, key, len(found)))
            space, text, end = re.fullmatch(rb"([ \t]*)(.*?)(\s*)", lines[found[0]][len(head):], re.S).groups()
            if key == axis:
                current = text.decode("utf-8", "replace")
                if current != expected:
                    raise ModeError("%s is %r and not %s, not changing it" % (axis, current[:80], expected))
            lines[found[0]] = head + (space or b" ") + value.encode() + end
        return None if mode == expected else b"".join(lines)

    def _replace(self, path, st, old, new, axis, mode):
        """Put `new` in the place of the file, which had the status `st` and the content `old`."""
        folder, name = os.path.split(path)
        fd, tmp = tempfile.mkstemp(prefix=".%s." % name, suffix=".tmp", dir=folder)
        try:
            with os.fdopen(fd, "r+b") as f:
                f.write(new)
                f.flush()
                made = os.fstat(fd)
                if (made.st_uid, made.st_gid) != (st.st_uid, st.st_gid):
                    try:
                        os.fchown(fd, st.st_uid, st.st_gid)
                    except OSError as e:
                        raise ModeError("can't keep the owner and group of %s: %s" % (path, e)) from None
                shutil.copystat(path, tmp)              # the permissions, with ACLs
                os.utime(tmp)                           # but not the old time
                os.fsync(fd)
                f.seek(0)
                made = os.fstat(fd)
                if (f.read() != new or FileModeSource(tmp).read(axis) != (mode, "")
                        or (made.st_mode, made.st_uid, made.st_gid) != (st.st_mode, st.st_uid, st.st_gid)):
                    raise ModeError("the new copy of %s is not as it should be, not using it" % path)
            with open(path, "rb") as f:
                if not os.path.samestat(os.fstat(f.fileno()), st) or f.read() != old:
                    raise ModeError("%s was changed by something else meanwhile, not changing it" % path)
            os.replace(tmp, path)
        finally:
            with contextlib.suppress(FileNotFoundError):    # renamed
                os.unlink(tmp)
        with contextlib.suppress(OSError):              # changed already, and not every file system can do this
            fd = os.open(folder, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)


def parse_keys(text):
    """{harness: key} from `codex=CHATGPT_MODE,other=OTHER_MODE`. A bad entry, or a second one for the same harness,
    is logged and left out."""
    keys = {}
    for entry in filter(None, (e.strip() for e in text.split(","))):
        harness, _, key = (p.strip() for p in entry.partition("="))
        if not harness or not _KEY_RE.fullmatch(key) or harness in keys:
            log.error("fleetctl mode: FLEETCTL_MODE_KEYS entry %r ignored: want harness=KEY, each harness once", entry)
            continue
        keys[harness] = key
    return keys


def from_env():
    """The configured ModeSource, or None when FLEETCTL_MODE_PATH is unset (the default)."""
    path = os.getenv("FLEETCTL_MODE_PATH", "").strip()
    return FileModeSource(path, parse_keys(os.getenv("FLEETCTL_MODE_KEYS", ""))) if path else None

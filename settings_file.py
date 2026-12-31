"""settings_file.py: settings.json in CONFIG_DIR, what the Settings page saves. Reading, the last good copy, and undo.

    {"version": 1, "settings": {"CONCURRENCY": 5, "constraints.max_turns": 50, "routes": [...]}}

Every name is one of settings_table.py. A key that starts with _ is a comment and stays when the page saves. Without the
file the older ones count exactly as they did. With it, a setting in it wins over them, and one from the environment of
the service wins over everything (site_env.py).

FAIL CLOSED. The file is used as a whole or not at all: one unknown name, one setting that is only for the host or one
value of the wrong type makes it broken. Then the settings in force stay, and at startup the last good copy counts. With
a broken file and no copy the broker does not start.

Beside it lie settings.json.last-good and settings.json.history, the last saves with what was there before, for undo.
The broker makes all three with mode 0600. Nothing here imports more than the table: site_env.py reads the file first.
"""
import hashlib, json, logging, os, tempfile, threading, time

import config_paths
import settings_table

log = logging.getLogger("eph-broker.settings")

VERSION = 1
MAX_BYTES = 1024 * 1024
SAVES_KEPT = 20
HISTORY_BYTES = 4 * MAX_BYTES


class Broken(ValueError):
    """A settings.json that must not be used. The text never holds a value of it."""


class Changed(ValueError):
    """The file is not the one that the change was made for."""


def _pairs(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise Broken("%r is there twice" % key[:60])
        out[key] = value
    return out


def _no_constant(name):
    raise Broken("%s is not JSON" % name)


def parse(raw):
    """(the document, {name: clean value}) from the bytes of a settings file. Raises Broken."""
    if len(raw) > MAX_BYTES:
        raise Broken("the file is over %d bytes" % MAX_BYTES)
    try:
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_no_constant)
    except Broken:
        raise
    except json.JSONDecodeError as e:
        raise Broken("line %d: not JSON: %s" % (e.lineno, e.msg)) from None
    except (ValueError, RecursionError):
        raise Broken("not JSON that can be read") from None
    if not isinstance(doc, dict):
        raise Broken("the file must be an object")
    extra = [k for k in doc if not k.startswith("_") and k not in ("version", "settings")]
    if extra:
        raise Broken("unknown part %r" % extra[0][:60])
    if type(doc.get("version")) is not int or doc["version"] != VERSION:
        raise Broken("version must be %d" % VERSION)
    if not isinstance(doc.get("settings"), dict):
        raise Broken("settings must be an object")
    values = {}
    for name, value in doc["settings"].items():
        if not name.startswith("_"):
            why = settings_table.problem(name, value)
            if why:
                raise Broken("%s: %s" % (name[:80], why))
            values[name] = settings_table.clean(settings_table.find(name), value)
    return doc, values


def text_of(values, doc=None):
    """The file with these settings, as bytes. The comments of the old document `doc` stay."""
    doc = doc or {}
    comments = {k: v for k, v in (doc.get("settings") or {}).items() if k.startswith("_")}
    new = {**{k: v for k, v in doc.items() if k.startswith("_")}, "version": VERSION,
           "settings": {**comments, **dict(sorted(values.items()))}}
    return (json.dumps(new, indent=2, ensure_ascii=False) + "\n").encode("utf-8", "replace")


def revision_of(raw):
    """What tells one state of the file from another: "" when there is none."""
    return "" if raw is None else hashlib.sha256(raw).hexdigest()


def _read(path, most=MAX_BYTES + 1):
    """The bytes of a file, None when there is none. Raises OSError."""
    try:
        with open(path, "rb") as f:
            return f.read(most)
    except (FileNotFoundError, NotADirectoryError):
        return None


def _write(path, raw, still=None, mode=0o600):
    """Replace a file in one step. It keeps its mode, a new one gets `mode`; `still` is asked right before and may raise. A
    link stays a link. Raises OSError."""
    path = os.path.realpath(path)
    try:
        mode = os.stat(path).st_mode & 0o777
    except FileNotFoundError:
        pass
    fd, tmp = tempfile.mkstemp(prefix=".settings-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        if still:
            still()
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    _sync_folder(path)


def _sync_folder(path):
    fd = os.open(os.path.dirname(path), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _notes(saves):
    return json.dumps(saves, ensure_ascii=False).encode("utf-8", "replace")


class SettingsFile:
    def __init__(self, path=None):
        self.path = path or os.path.join(config_paths.config_dir(), "settings.json")
        self.lock = threading.RLock()           # the SIGHUP handler may come in between
        self.loaded = False
        self.values = None                      # the settings in force, None without a file
        self.doc = {}
        self.revision = ""                      # of the file as it is, broken or not
        self.problem = ""                       # why the file is not used, "" when it is
        self._raw = None                        # the bytes that `values` came from

    @property
    def copy(self):
        return self.path + ".last-good"

    @property
    def history(self):
        return self.path + ".history"

    def load(self, start=False):
        """Read the file and answer with the settings in force. Raises Broken only with `start`, when the file is broken
        and there is no good copy."""
        with self.lock:
            self.loaded = True
            raw = None
            try:
                raw = _read(self.path)
                doc, values = ({}, None) if raw is None else parse(raw)
            except (OSError, Broken) as e:
                problem = str(e) if isinstance(e, Broken) else "not readable (%s)" % type(e).__name__
                told, self.problem, self.revision = self.problem, problem, revision_of(raw or b"")
                if start:
                    self._use_copy(problem)
                if start or told != problem:
                    log.error("settings: %s is broken, %s: %s", self.path, problem,
                              "the last good copy counts" if start else "the settings in force stay")
                return self.values
            self.doc, self.values, self._raw, self.revision, self.problem = doc, values, raw, revision_of(raw), ""
            return self.values

    def _use_copy(self, problem):
        try:
            raw = _read(self.copy)
            if raw is None:
                raise Broken("there is none")
            self.doc, self.values = parse(raw)
            self._raw = raw
        except (OSError, Broken) as e:
            why = str(e) if isinstance(e, Broken) else type(e).__name__
            raise Broken("%s is broken, %s, and the last good copy can't be used: %s. Repair the file, or move it away "
                         "to go back to the older files" % (self.path, problem, why)) from None

    def trial(self, values):
        """Pretend that the file holds these settings: for the check whether a broker with them would start."""
        self.loaded, self.values = True, values

    def keep_copy(self):
        """Only the broker calls it, once the settings in force are in use. Never raises."""
        with self.lock:
            if self.problem:
                return
            try:
                if self._raw is None:
                    if os.path.lexists(self.copy):          # an old copy must not come back with a later file
                        os.unlink(self.copy)
                elif _read(self.copy) != self._raw:
                    _write(self.copy, self._raw)
            except OSError as e:
                log.error("settings: the last good copy %s was not written (%s): a restart with a broken file would not "
                          "start", self.copy, type(e).__name__)

    def writable(self):
        folder = os.path.dirname(os.path.realpath(self.path))
        return os.access(folder, os.W_OK | os.X_OK)

    @property
    def good(self):
        """The bytes that the settings in force came from."""
        return self._raw

    # ------------------------------------------------------------ saving

    def saves(self):
        """The last saves, the oldest first: {"at", "who", "names", "revision", "before"}. `revision` is what the save made,
        `before` the text that was there, None for no file."""
        try:
            raw = _read(self.history, HISTORY_BYTES)
            found = json.loads(raw.decode("utf-8")) if raw else []
            if not isinstance(found, list) or any(
                    not isinstance(s, dict) or not isinstance(s.get("revision"), str) or not isinstance(s.get("who"), str)
                    or not isinstance(s.get("before", 0), (str, type(None))) or not isinstance(s.get("names"), list)
                    for s in found):
                raise ValueError
            return found
        except (OSError, ValueError, RecursionError) as e:
            log.error("settings: %s is not readable (%s), so there is nothing to undo", self.history, type(e).__name__)
            return []

    def undoable(self, revision=None):
        """The saves that undo can go back, the oldest first: those up to the one that made the file as it is now."""
        saves, revision = self.saves(), self.revision if revision is None else revision
        while saves and saves[-1]["revision"] != revision:
            saves.pop()                         # changed by hand since, or not finished
        return saves

    def replace(self, raw, revision, who, names, undo=False):
        """Put `raw` in the place of the file, None to remove it. `revision` is the one the change was made for: Changed when
        the file is another by now. A save is noted for undo, an undo takes the last note away. Raises OSError."""
        with self.lock:
            before = _read(self.path)

            def still():
                if revision_of(_read(self.path)) != revision:
                    raise Changed("the settings were changed in the meantime")

            still()
            saves, broken = self.undoable(revision), bool(self.problem)
            if undo:
                saves = saves[:-1]
            else:
                saves.append({"at": round(time.time(), 3), "who": who, "names": sorted(names), "revision": revision_of(raw),
                              "before": None if before is None else before.decode("utf-8")})
                self._note(saves)               # first: a note without its save is skipped, a save needs its note
            if raw is None:
                os.unlink(self.path)
                _sync_folder(self.path)
            else:
                _write(self.path, raw, still)
            if undo and not broken:             # back from a broken file: the notes fit the good one again
                try:
                    self._note(saves)
                except OSError as e:
                    log.error("settings: %s was not written (%s)", self.history, type(e).__name__)
            self.load()

    def _note(self, saves):
        saves = saves[-SAVES_KEPT:]
        while len(saves) > 1 and len(_notes(saves)) > HISTORY_BYTES:
            saves = saves[1:]
        _write(self.history, _notes(saves))


FILE = SettingsFile()

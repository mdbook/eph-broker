"""access_file.py: the rules file on disk, its last good copy and the access log.

BROKER_ACCESS_FILE names the file, default access.json in CONFIG_DIR; "off" means never look. RULES.current() gives the
rules in force, or None when there are none and the group settings decide as they always did.

FAIL CLOSED. A file that is broken, unreadable or gone never opens anything: the last good rules stay in force. A copy
of them is kept in folder(), so that also holds after a restart. With no good copy either, nobody gets in but the
emergency admin (BROKER_ACCESS_ADMIN). Only a file that never existed means "no rules".

folder() lies beside BROKER_STATE_PATH and holds nothing else. The sandbox hides it from workers as a whole: a mask on a
single file is gone for a running worker as soon as the file is replaced.

The access log is a file of JSON lines in that folder, written only while rules are in force. It names agents and
people on purpose, and never holds a message text or a token.
"""
import hashlib, json, logging, os, tempfile, threading, time

import access
import config_paths

log = logging.getLogger("eph-broker.access")

CHECK_S = 1.0                   # look at the file at most this often
LOG_MAX_BYTES = 5 * 1024 * 1024     # then it becomes <name>.1, which replaces the older one
REFUSED_EVERY_S = 60            # one line per caller and permission in this time
REFUSED_KEPT = 1000             # callers and permissions remembered for that


class Changed(ValueError):
    """The rules file is not the one that the page has opened."""


def rules_path():
    """The rules file, or None with BROKER_ACCESS_FILE=off."""
    path = (os.getenv("BROKER_ACCESS_FILE") or "").strip()
    if path.lower() == "off":
        return None
    return os.path.abspath(os.path.expanduser(path or os.path.join(config_paths.config_dir(), "access.json")))


def folder():
    """Where the copy and the log are, and nothing else."""
    import oidc
    return os.path.join(oidc.state_folder(), "access")


def make_folder():
    """Called at startup, before the first worker: a folder that is made later is not hidden from those that run already.
    Raises OSError."""
    os.makedirs(os.path.dirname(folder()), mode=0o700, exist_ok=True)
    os.makedirs(folder(), mode=0o700, exist_ok=True)
    os.chmod(folder(), 0o700)


def copy_path():
    return os.path.join(folder(), "access-last-good.json")


def log_path():
    return os.path.join(folder(), "access-log.jsonl")


def _has_own_folder(path):
    """Whether nothing but the file lies in its folder, so that no worker can need it. Copies that an editor makes, such as
    access.json.bak, don't count."""
    where, name = os.path.split(path)
    try:
        return all(name in other and not os.path.isdir(os.path.join(where, other)) for other in os.listdir(where))
    except OSError:
        return False


def private_paths():
    """What a worker must not read, for the sandbox. folder() always, whether it is there or not. Of the rules file its
    folder too when it has one of its own, else only the file."""
    out, path = [folder()], rules_path()
    for one in dict.fromkeys((path, os.path.realpath(path))) if path else ():       # a link's own place and its target's
        out += [one] if os.path.lexists(one) else []
        out += [os.path.dirname(one)] if _has_own_folder(one) else []
    return out


def _write(path, text):
    """Replace `path` in folder() with `text` in one step, mode 0600. Raises OSError."""
    make_folder()
    fd, tmp = tempfile.mkstemp(prefix=".access-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _bytes(path):
    """What is in a file, as far as a rules file can be long. Raises OSError."""
    with open(path, "rb") as f:
        return f.read(4 * access.MAX_CHARS + 1)


def _read(path):
    """The text of a file. Raises OSError, or access.Broken when it is not UTF-8 or far too big."""
    raw = _bytes(path)
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as e:
        raise access.Broken("not UTF-8", raw.count(b"\n", 0, e.start) + 1) from None


def revision_of(raw):
    """What a save names to say which version it was made for, "" for no file."""
    return "" if raw is None else hashlib.sha256(raw).hexdigest()


def on_disk(path):
    """(bytes or None, when it was changed or None) of the rules file as it is now. Raises OSError."""
    try:
        return _bytes(path), os.stat(path).st_mtime
    except (FileNotFoundError, NotADirectoryError):
        return None, None


def _replace(path, raw, still=None):
    """Put `raw` in the place of a file outside folder(), in one step. It keeps its mode, a new one gets 0600, and a link
    stays a link. `still` is asked right before and may raise. -> the stamp of the new file. Raises OSError."""
    path = os.path.realpath(path)
    where, name = os.path.split(path)
    try:
        mode = os.stat(path).st_mode & 0o777
    except FileNotFoundError:
        mode = 0o600
    fd, tmp = tempfile.mkstemp(prefix=".%s." % name, dir=where)     # with the file's name in it: _has_own_folder()
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
            f.flush()
            os.fchmod(f.fileno(), mode)
            os.fsync(f.fileno())
            stamp = _stamp(os.fstat(f.fileno()))
        if still:
            still()
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    folder_fd = os.open(where, os.O_RDONLY)
    try:
        os.fsync(folder_fd)
    finally:
        os.close(folder_fd)
    return stamp


def _stamp(st):
    return st.st_mtime_ns, st.st_size, st.st_ino


# ---------------------------------------------------------------- the log

class Log:
    def __init__(self):
        self._lock = threading.Lock()
        self._refused = {}
        self._failed = False

    def write(self, who, what, **more):
        """One line. A log that can't be written never stops a request."""
        line = json.dumps({"ts": round(time.time(), 3), "who": who, "what": what, **more}) + "\n"
        path = log_path()
        with self._lock:
            try:
                make_folder()
                if os.path.exists(path) and os.path.getsize(path) + len(line) > LOG_MAX_BYTES:
                    os.replace(path, path + ".1")
                fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
                with os.fdopen(fd, "a", encoding="utf-8") as f:
                    f.write(line)
                self._failed = False
            except OSError as e:
                if not self._failed:
                    log.error("access log: %s not written (%s)", path, type(e).__name__)
                self._failed = True

    def last(self, keep, before=None, most=100):
        """The newest lines that `keep` says yes to, newest first, only those older than `before`."""
        out = []
        with self._lock:                        # not while write() moves a full log away
            texts = []
            for path in (log_path(), log_path() + ".1"):
                try:
                    with open(path, encoding="utf-8", errors="replace") as f:
                        texts.append(f.read())
                except OSError:
                    continue
        for text in texts:
            for line in reversed(text.splitlines()):
                try:
                    entry = json.loads(line)
                    if (before is None or entry["ts"] < before) and keep(entry):
                        out.append(entry)
                except (ValueError, TypeError, KeyError, RecursionError):      # a line that was cut off
                    continue
                if len(out) >= most:
                    return out
        return out

    def refused(self, who, permission, route, thing):
        """A refused try, at most one a minute per caller and permission."""
        now = time.monotonic()
        with self._lock:
            if len(self._refused) >= REFUSED_KEPT:
                self._refused = {k: at for k, at in self._refused.items() if now - at < REFUSED_EVERY_S}
            if now - self._refused.get((who, permission), float("-inf")) < REFUSED_EVERY_S \
                    or len(self._refused) >= REFUSED_KEPT:
                return
            self._refused[(who, permission)] = now
        self.write(who, "refused", permission=permission, route=route, **({"on": str(thing)[:200]} if thing else {}))


LOG = Log()


def note_action(user, verb, target, result):
    """An action that is audited, also in the access log while rules are in force."""
    if RULES.current() is not None:
        LOG.write("person:" + str(user)[:256], "action", verb=str(verb)[:40], target=str(target)[:240], result=result)


# ---------------------------------------------------------------- names that nobody knows

def _known_kinds():
    from routing_overrides import templates
    return {str(row).split("/")[0].lower() for row in templates()}


def _known_repos():
    """The folder names of the checkouts that the settings, the routing rows and the last repo listing name."""
    import repo_catalog
    import routing
    from routing_overrides import templates
    paths = [*routing.CODE_REPO_ALLOWLIST, *routing.GENERAL_REPO_ALLOWLIST, *routing.ISSUE_REPO_MAP.values(),
             *routing.infra_repo_map().values(), *repo_catalog.known_paths()]
    for row in templates().values():
        paths += [row.repo, row.publish.get("code_repo_path")]
    return {os.path.basename(p.rstrip("/")) for p in paths if p}


def _known_agents():
    from fleetctl import boxes, registry
    return {row["name"] for row in registry.every_row()} | {name for box in boxes.last_seen() for name in box.agents}


def _known_boxes():
    from fleetctl import boxes, registry
    return {row.get("host") for row in registry.every_row()} | {registry.broker_host()} | {
        box.host for box in boxes.last_seen()}


def _warn_unknown(rules):
    """A name in a rule or its except list that nobody knows: maybe a typo, maybe something that comes later. Never a reason
    to refuse. Asks no other machine."""
    named = {"kind": set(), "repo": set(), "box": set(), "agent": set()}
    for name in {n for r in rules.rules for n in r.work.names | r.agents.names}:
        what, colon, rest = name.partition(":")
        named[what if colon else "agent"].add(rest if colon else name)
    for what, known, says in (("kind", _known_kinds, "no routing row has the kind %r"),
                              ("repo", _known_repos, "the broker knows no repo %r"),
                              ("agent", _known_agents, "the fleet registry has no agent %r"),
                              ("box", _known_boxes, "the fleet registry has no box %r")):
        if not named[what]:
            continue
        try:
            unknown = named[what] - known()
        except Exception as e:                  # no registry, for one
            log.warning("access rules: could not compare the %s with what is known (%s)",
                        "boxes" if what == "box" else what + "s", type(e).__name__)
            continue
        for name in sorted(unknown):
            log.warning("access rules: " + says, name[:60])


# ---------------------------------------------------------------- the file

class RulesFile:
    def __init__(self):
        self._lock = threading.Lock()
        self._key = None
        self.reread = False                     # set by SIGHUP, which must not wait for the lock
        self._reset(None)

    def _reset(self, key):
        self._key, self._checked, self._stamp = key, float("-inf"), None
        self._good = None                       # the last good Rules
        self._in_force = False                  # False: no rules, the group settings decide
        self.problem, self.line = "", None      # why the file is broken, "" when it is not, and in which line
        self._unsaved = None                    # the text of good rules whose copy is not written yet
        self._taken = None                      # when that text came into force
        self._save_failed = False
        self._answer = None
        self._ended = set()                     # ended rules that the log has already

    def current(self):
        """The access.Rules in force with the emergency admins in them, or None. A caller keeps the answer for the whole
        request."""
        path = rules_path()
        if path is None:
            return None
        key = (path, copy_path(), os.getenv("BROKER_ACCESS_ADMIN") or "")
        with self._lock:
            now = time.monotonic()
            if key != self._key:
                self._reset(key)
            if self.reread:
                self.reread, self._stamp, self._checked = False, None, float("-inf")
            if now - self._checked >= CHECK_S:
                self._checked = now
                self._look(path, key[1])
                self._save_copy(key[1])
                self._note_ended()
            return self._answer

    def _look(self, path, copy):
        try:
            stamp = _stamp(os.stat(path))
        except (FileNotFoundError, NotADirectoryError):
            stamp = ("missing",)
        except OSError as e:
            stamp = ("unreadable", e.errno)
        if stamp == self._stamp:
            return
        self._stamp = stamp
        self._in_force = True                   # closed until it is known that there never were rules
        try:
            copied = self._good is None and self._load_copy(copy)
            if stamp == ("missing",) and self._good is None and not copied:
                self._in_force, self.problem, self.line = False, "", None
                return
            try:
                if stamp == ("missing",):
                    raise access.Broken("the file is gone")
                text = _read(path)
                self._take(path, text, access.parse(text))
            except Exception as e:              # whatever it is: a file that can't be used never opens anything
                self._broken(path, e)
        finally:
            self._set_answer()

    def _load_copy(self, copy):
        """Read the last good copy. True when there is one, also one that can't be used."""
        try:
            self._good = access.parse(_read(copy))
        except (FileNotFoundError, NotADirectoryError):
            return False
        except Exception as e:
            log.error("access rules: the last good copy %s can't be used (%s)", copy, _why(e))
        return True

    def _broken(self, path, error):
        self.problem, self.line = _why(error), getattr(error, "line", None)
        log.error("access rules: %s is broken, %s: %s", path, self.problem,
                  "the last good rules stay in force" if self._good else
                  "there are no last good rules, so only BROKER_ACCESS_ADMIN gets in")
        LOG.write("file", "rules broken", problem=self.problem)

    def good(self):
        """The last good access.Rules without the emergency admins, None when there are none."""
        with self._lock:
            return self._good

    def good_at(self):
        """When the last good rules came into force, None when there are none."""
        with self._lock:
            if self._good is None:
                return None
            if self._unsaved is not None:       # the copy is older, or not there
                return self._taken
            try:
                return os.stat(copy_path()).st_mtime
            except OSError:
                return None

    def save(self, text, revision, who, start=False, restore=False):
        """Put `text`, or with `restore` the last good version, in the place of the rules file and use it from now on. The caller
        has checked it. Changed when the file is another than `revision` by now. A broken file that is replaced by `restore`
        is kept as <name>.broken. `start`: these are the first rules. Raises access.Broken and OSError."""
        path = rules_path()
        with self._lock:
            def still():
                if revision_of(on_disk(path)[0]) != revision or start and (revision or self._good or self._in_force):
                    raise Changed("the rules file was changed in the meantime")

            still()
            if restore:
                # A copy that could not be written is older than the rules in force, and may allow more
                text = _read(copy_path()) if self._unsaved is None else self._unsaved
                was = on_disk(path)[0]
            rules = access.parse(text)
            if restore and was is not None:
                _replace(path + ".broken", was)
            self._stamp = _replace(path, text.encode("utf-8"), still)
            self._in_force = True
            self._take(path, text, rules, who, "back to the last good rules" if restore else "first rules" if start else None)
            self._set_answer()
            self._save_copy(copy_path())

    def _take(self, path, text, rules, who="file", how=None):
        before = (self._good or access.NO_RULES).source
        changed = {side: {part: [x for x in one.get(part, []) if x not in other.get(part, [])]
                          for part in ("roles", "rules")}
                   for side, one, other in (("before", before, rules.source), ("after", rules.source, before))}
        if self.problem or self._good is None or before != rules.source:
            log.info("access rules: %s read, %d rules in force", path, len(rules.rules))
            LOG.write(who, "rules changed", **changed, **({"how": how} if how else {}))
        self._ended = {i for i, r in enumerate(rules.rules) if r.until is not None and r.until <= time.time()}
        self._good, self.problem, self.line = rules, "", None
        self._unsaved, self._taken = text, time.time()
        _warn_unknown(rules)

    def _save_copy(self, copy):
        if self._unsaved is None:
            return
        try:
            try:
                same = _read(copy) == self._unsaved
            except (OSError, access.Broken):
                same = False
            if not same:
                _write(copy, self._unsaved)
        except OSError as e:
            if not self._save_failed:
                log.error("access rules: the last good copy %s was not written (%s), trying again: a restart with a "
                          "broken file would lock people out", copy, type(e).__name__)
            self._save_failed = True
            return
        self._unsaved, self._save_failed = None, False

    def _set_answer(self):
        if not self._in_force:
            self._answer = None
            return
        try:
            admins = access.emergency_admins(self._key[2])
        except ValueError as e:                 # refuses startup too (access_gate.check_config)
            log.error("%s", e)
            admins = ()
        rules = self._good or access.NO_RULES
        self._answer = rules._replace(rules=admins + rules.rules)

    def _note_ended(self):
        if not self._in_force or self._good is None:
            return
        for i, rule in enumerate(self._good.rules):
            if rule.until is not None and rule.until <= time.time() and i not in self._ended:
                self._ended.add(i)
                LOG.write("file", "rule ended", before=rule.source, after=None)


def _why(error):
    if isinstance(error, access.Broken):
        return ("line %d: " % error.line if error.line else "") + str(error)
    return "not readable (%s)" % type(error).__name__


RULES = RulesFile()

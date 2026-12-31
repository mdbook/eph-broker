"""access_people.py: who came by while rules are in force, for the Access page and "View as".

A broker with a login elsewhere has no list of people. So it keeps the name, the groups and the last visit of whoever signs
in, when each token was last used and when an agent was first seen, in one small file beside the access log
(access_file.folder()). Nothing here gives anybody a right, except that "View as" takes the groups of a person from it.

A lost or broken file is no problem: it fills up again.
"""
import json, logging, os, threading, time

import access_file
import identity

log = logging.getLogger("eph-broker.access")

MAX_NAMES = 1000                # of each kind, the ones not seen for the longest time go first
MAX_GROUPS, MAX_NAME = 200, 256
WRITE_EVERY_S = 60              # for a visit that changes nothing but the time
NEW_S = 7 * 86400               # so long an agent counts as new
AS_KINDS = ("group", "person", "token", "anyone")


def path():
    return os.path.join(access_file.folder(), "access-seen.json")


class Seen:
    def __init__(self):
        self._lock = threading.Lock()
        self._path, self._wrote, self._failed = None, float("-inf"), False
        self._people, self._tokens, self._agents = {}, {}, {}       # name -> {"groups", "at"}, at, since

    def _load(self):
        """Read the file once per path. Call with the lock held."""
        if self._path == path():
            return
        self._path, self._people, self._tokens, self._agents = path(), {}, {}, {}
        try:
            with open(self._path, encoding="utf-8") as f:
                found = json.load(f)
            self._people = {n: {"groups": [str(g) for g in p["groups"]], "at": float(p["at"])}
                            for n, p in found["people"].items()}
            self._tokens = {n: float(at) for n, at in found["tokens"].items()}
            self._agents = {n: float(at) for n, at in found["agents"].items()}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as e:
            log.warning("access: %s can't be used (%s), starting an empty one", self._path, type(e).__name__)
            self._people, self._tokens, self._agents = {}, {}, {}

    def _save(self, now):
        self._wrote = now
        try:
            access_file._write(self._path, json.dumps({"people": self._people, "tokens": self._tokens, "agents": self._agents}))
            self._failed = False
        except OSError as e:
            if not self._failed:
                log.error("access: %s was not written (%s)", self._path, type(e).__name__)
            self._failed = True

    def note(self, caller):
        """A visit of a person or a token. Written at once when it tells something new, else once a minute."""
        if caller.kind not in ("person", "token") or len(caller.name) > MAX_NAME:
            return
        now = time.time()
        with self._lock:
            self._load()
            if caller.kind == "token":
                news = caller.name not in self._tokens
                self._tokens[caller.name] = round(now)
            else:
                groups = sorted({g for g in caller.groups if g and len(g) <= MAX_NAME})[:MAX_GROUPS]
                news = (self._people.get(caller.name) or {}).get("groups") != groups
                self._people[caller.name] = {"groups": groups, "at": round(now)}
                if len(self._people) > MAX_NAMES:
                    del self._people[min(self._people, key=lambda n: self._people[n]["at"])]
            if news or not 0 <= now - self._wrote < WRITE_EVERY_S:
                self._save(now)

    def people(self):
        with self._lock:
            self._load()
            return {name: dict(p) for name, p in self._people.items()}

    def tokens(self):
        with self._lock:
            self._load()
            return dict(self._tokens)

    def new_agents(self, names):
        """Those of `names` that were first seen in the last days. The ones of the very first look are not new."""
        now = time.time()
        with self._lock:
            self._load()
            unseen = [n for n in names if n not in self._agents]
            if unseen:
                first = 0 if not self._agents else round(now)
                kept = {n: at for n, at in self._agents.items() if len(self._agents) <= MAX_NAMES or n in names}
                self._agents = {**kept, **{n: first for n in unseen}}
                self._save(now)
            return {n for n in names if now - self._agents[n] < NEW_S}


SEEN = Seen()


def viewer_as(target):
    """The identity.Viewer for the value of `?as=`: group:NAME, person:NAME, token:NAME or anyone. None for any other. A
    person has the groups of their last visit, and none when they never came by."""
    kind, colon, name = target.partition(":")
    if kind not in AS_KINDS or (kind == "anyone") is bool(colon) or colon and not name.strip() or len(name) > MAX_NAME:
        return None
    if kind == "person":
        return identity.Viewer("person", name, tuple((SEEN.people().get(name) or {}).get("groups", ())), None)
    if kind == "token":
        return identity.Viewer("token", name, (), None)
    return identity.Viewer("person", "", (name,) if colon else (), None)

"""places.py: where each run belongs, its kind and its repo, so that access rules can cover a run after it ends.

The adapter notes the place as soon as a run's repo is settled, before the run waits for a lock or a slot. It is kept with
the subject here and with the session in stream.py's history. A new run forgets the subject's old place first: the ticket may
name another repo by now, and what is not known is covered by a plain "all" only (docs/access-design.md).

With a journal the places survive a restart. A place that can't be written is only known until then.
"""
import collections, logging, os, threading

import access
from broker_state import StateError

log = logging.getLogger("eph-broker.places")

STATE_KEY = "run_places"
KEEP = 1000                     # subjects; the one that ran the longest ago goes first


def place(row, repo):
    """The access.Place of a run on the routing row `row`. `repo` is the path of its checkout, "" for work without one."""
    kind = row.split("/")[0].lower() if isinstance(row, str) else ""
    name = os.path.basename(repo.rstrip("/")) if isinstance(repo, str) else None
    return access.Place(kind or None, name if name or repo == "" else None)


def from_record(record):
    """The Place in a dict from a file, with None for what is missing or no text."""
    kind, repo = record.get("kind"), record.get("repo")
    return access.Place(kind if isinstance(kind, str) and kind else None, repo if isinstance(repo, str) else None)


class Places:
    def __init__(self, store=None):
        self._lock = threading.Lock()
        self._store = store
        saved = store.get(STATE_KEY, []) if store else []
        self._all = collections.OrderedDict(
            (r["key"], from_record(r)) for r in (saved if isinstance(saved, list) else [])
            if isinstance(r, dict) and isinstance(r.get("key"), str))

    def forget(self, key):
        """A new run starts on the subject."""
        with self._lock:
            if self._all.pop(key, None) is not None:
                self._save()

    def note(self, key, where):
        with self._lock:
            if self._all.get(key) == where:
                return
            self._all.pop(key, None)
            self._all[key] = where
            while len(self._all) > KEEP:
                self._all.popitem(last=False)
            self._save()

    def get(self, key):
        """The place of the subject's last run, or None."""
        with self._lock:
            return self._all.get(key)

    def _save(self):
        if self._store is None:
            return
        try:
            self._store.put(STATE_KEY, [{"key": k, "kind": p.kind, "repo": p.repo} for k, p in self._all.items()])
        except StateError as e:                 # the journal says so itself; a run never fails over this
            log.error("places: not saved (%s)", e)

"""connections.py: the connections of this broker. Which trackers it takes tickets from, what each may start, and when
something last came from or went out over each. What the Settings page shows of them is in settings_links.py.

The setting `trackers` is a list of {"name", "kind", "title", ...the fields of that provider}. The three connections from
before the list (vikunja, gitlab, github) are always there, with the settings, secrets and addresses they always had. An
entry with one of these names only adds to it: its own authors, or "off". Every other entry is a connection of its own. It
has its own secrets (TRACKER_<NAME>_...), its own address POST /tracker/<name> and nobody who may start work until it says so.

A provider is one file in trackers/ with an adapter in it. Everything else, the page too, works from what the adapter says
about itself (Tracker.about). When something is not clear, nothing starts.
"""
import importlib, logging, pkgutil, re, time

import site_env
import tickets
import trackers
from trackers import KINDS, Registry

log = logging.getLogger("eph-broker.connections")

for _module in pkgutil.iter_modules(trackers.__path__):       # each one puts its adapter in KINDS
    importlib.import_module("trackers." + _module.name)
MAX = 40
_NAME = re.compile(r"[a-z][a-z0-9-]{0,39}")
# The first part of a subject key says where work comes from, and LAST has a time for each name, so nothing else may be
# called one of these.
TAKEN = frozenset({"mr", "gmail", "mail", "zulip", "unknown", "event", "drill", "canary", "worker", "reject", "abort",
                    "gitlab-code", "mailboxes", "messages", "events", "log", "email", "webhook"})
# What an adapter's event may say. Anything else, a task id or a run id for one, is dropped: it would mean something here.
_EVENT = ("event_name", "repo", "issue", "title", "body", "web_url", "doer", "labels", "assignees")
STARTS = {"label": "issue.labeled", "person": "issue.assigned"}


class ConnectionsError(ValueError):
    """`trackers` is there but wrong. Raised at import, so the broker refuses to start."""


# ---------------------------------------------------------------- the list

def _field_problem(field, value):
    if field["as"] == "list":
        good = isinstance(value, list) and all(isinstance(v, str) and v.strip() == v and v and "," not in v for v in value)
        return "" if good else "must be a list of names"
    if not isinstance(value, str) or any(ord(c) < 32 or ord(c) == 127 for c in value) or len(value) > 2000:
        return "must be one line of text"
    if field["as"] in ("web", "link") and value and not re.fullmatch(r"https?://[^\s/@]+(/\S*)?", value):
        return "must be an address that starts with http:// or https://, without a login in it"
    return ""


def problem(entries):
    """What is wrong with the list, "" when nothing is."""
    if not isinstance(entries, list) or len(entries) > MAX:
        return "must be a list of at most %d connections" % MAX
    names, variables = set(), {}
    for n, entry in enumerate(entries):
        if not isinstance(entry, dict):
            return "connection %d must be an object" % (n + 1)
        name, kind = entry.get("name"), entry.get("kind")
        if not isinstance(name, str) or not _NAME.fullmatch(name) or name in TAKEN:
            return "connection %d needs a name of small letters, digits and dashes that nothing else has" % (n + 1)
        if name in names:
            return "%s is there twice" % name
        names.add(name)
        if not isinstance(kind, str) or kind not in KINDS:
            return "%s: kind must be one of %s" % (name, ", ".join(sorted(KINDS)))
        if name in tickets.TRACKERS and kind != name:
            return "%s is the name of the first connection to %s" % (name, KINDS[name].about["name"])
        about, first = KINDS[kind].about, name in tickets.TRACKERS
        if about.get("only") and not first:
            return "%s: there can be only one connection to %s" % (name, about["name"])
        fields = {f["f"]: f for f in about["fields"]}
        for key, value in entry.items():
            if key in ("name", "kind") or key == "off" and type(value) is bool:
                continue
            if key == "title" and isinstance(value, str) and value.strip() and len(value) <= 60 and value.isprintable():
                continue
            field = fields.get(key)
            if field is None:
                return "%s: %s is not a setting of this provider" % (name, key[:40]) if key not in ("off", "title") else \
                       "%s: %s is not usable" % (name, key)
            if first and field.get("setting"):
                return "%s: %s is set with %s" % (name, key, field["setting"])
            why = _field_problem(field, value)
            if why:
                return "%s: %s %s" % (name, key, why)
        missing = [f["f"] for f in about["fields"] if f.get("need") and not entry.get(f["f"]) and not (first and f.get("setting"))]
        if missing and not entry.get("off"):
            return "%s: %s is missing" % (name, ", ".join(missing))
        if not first:
            one = KINDS[kind](entry=entry)
            for secret in about["secrets"]:
                variable = one.env(secret["key"]) if secret.get("key") else None
                if variable and variables.setdefault(variable, name) != name:
                    return "%s: its secret %s would be the one of %s. Pick another name" % (name, variable, variables[variable])
    return ""


def build(entries):
    """name -> Tracker, the three first ones always. ConnectionsError when the list is wrong."""
    why = problem(entries)
    if why:
        raise ConnectionsError("trackers: " + why)
    by_name = {e["name"]: e for e in entries}
    out = {name: KINDS[name](entry=by_name.get(name)) for name in tickets.TRACKERS}
    out.update((name, KINDS[e["kind"]](entry=e)) for name, e in by_name.items() if name not in out)
    return out


ALL = {}


def use(entries):
    """Take this list. Once, at the start: the rows in routing.py are made from it."""
    ALL.clear()
    ALL.update(build(entries))
    tickets.MORE = frozenset(n for n in ALL if n not in tickets.TRACKERS)


_entries = site_env.section("trackers")
use([] if _entries is None else _entries)


def added(source):
    """The added connection that this event source (or subject key) belongs to, None for every other source."""
    name = str(source or "").strip().lower().partition(":")[0]
    return ALL[name] if name in tickets.MORE else None


def off(name):
    """Whether somebody removed this connection. Only the first ones can be off, an added one leaves the list."""
    return name in ALL and bool(ALL[name].entry.get("off"))


def registry(vikunja=None):
    """The trackers for the answers. `vikunja`: the one with the sinks of the caller."""
    return Registry([vikunja if n == "vikunja" and vikunja is not None else type(t)(entry=t.entry) for n, t in ALL.items()])


def plain(entry):
    """An entry without what only the page shows. Nothing at all when it says nothing about a connection that is there anyway."""
    entry = entry or {}
    if entry.get("name") in tickets.TRACKERS and not set(entry) - {"name", "kind", "title"}:
        return {}
    return {k: v for k, v in entry.items() if k != "title"}


# ---------------------------------------------------------------- "Last ticket", "Last mail" and "Last sent"

LAST, FAILED, TESTED = {}, set(), set()     # name: when it last worked. The names where the last try failed or a test passed
_kept = {}


def mark(name, ok=True):
    """Something came from this connection, or went out over it. In memory: keep() writes it down."""
    if ok:
        LAST[name] = int(time.time())
        FAILED.discard(name)
    else:
        FAILED.add(name)


def came(source):
    """An event got in from here."""
    if source in ("gmail", "mail"):
        mark("mailboxes")
    elif source in ALL:
        mark(source)


def tested(name, ok):
    (TESTED.add if ok else TESTED.discard)(name)
    (FAILED.discard if ok else FAILED.add)(name)


def remember(saved):
    for name, at in (saved if isinstance(saved, dict) else {}).items():
        if type(at) in (int, float):
            LAST[name] = _kept[name] = int(at)


def keep(state):
    """From the broker's tick: one write for all that came since the last one, at most every minute for each connection."""
    if any(at - _kept.get(name, 0) >= 60 for name, at in list(LAST.items())):
        now = dict(LAST)
        state.put("connections_last", now)
        _kept.update(now)


# ---------------------------------------------------------------- who and what may start work

def authors(name):
    """Whose tickets start work on this connection, in small letters. A first one without a list of its own keeps using
    ISSUE_AUTHOR_ALLOWLIST. An added one never does: it starts with nobody."""
    import routing
    tracker = ALL.get(name)
    if tracker is None:
        return set()
    if "authors" in tracker.entry:
        return {a.lower() for a in tracker.entry["authors"]}
    return routing.ISSUE_AUTHOR_ALLOWLIST if tracker.first else set()


def author_allowed(name, doer):
    import routing
    return not off(name) and routing.issue_author_allowed(doer, authors(name))


def _has_authors(tracker):
    return any(f["f"] == "authors" for f in tracker.about["fields"])


def by_label(name):
    """Whether a label or an assigned person can start work there: what `match.tracker` of a kind of work may name."""
    return name in ALL and not off(name) and bool({"label", "person"} & set(ALL[name].about["starts"]))


def by_ticket():
    """The added connections where a new ticket starts work. Only with a list of people: on a public tracker anybody can open one."""
    return [n for n in ALL if n in tickets.MORE and not off(n) and "new" in ALL[n].about["starts"] and _has_authors(ALL[n])]


def may_start(tracker, evt):
    """Whether this event of an added connection may start anything at all. The rows in routing.py decide what."""
    import routing
    kinds = {STARTS[s] for s in tracker.about["starts"] if s in STARTS}
    if _has_authors(tracker):
        kinds |= routing.ISSUE_TRIGGERING_EVENTS      # without a list of people, whoever opens a ticket would start work
    if off(tracker.name) or evt.get("event_name") not in kinds:
        return False
    if site_env.has_hold_label(evt.get("labels")):
        return False
    return not _has_authors(tracker) or author_allowed(tracker.name, evt.get("doer"))


def receive(tracker, headers, payload):
    """The events in one signed delivery to an added connection. Only what _EVENT names is taken over, the source is always
    this connection, and what may be the broker's own writing, or has nobody behind it, is dropped."""
    out = []
    for found in tracker.normalize(headers, payload):
        if not found.get("doer") or tracker.is_self(found):
            continue
        evt = {k: found[k] for k in _EVENT if found.get(k) is not None}
        evt["source"] = tracker.name
        if tickets.ref_from_key("%s:%s#%s" % (tracker.name, evt.get("repo"), evt.get("issue"))) is None \
                or not evt.get("repo") or evt.get("issue") in (None, ""):
            log.info("tracker/%s IGNORE an event without a usable ticket", tracker.name)
            continue
        out.append(evt)
    return out

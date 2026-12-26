"""fleetctl/heartbeat.py: plan the fleet heartbeat. Who is due, who has not answered, who gets a reminder.

plan() decides and remembers; it sends nothing. It returns Action tuples for a sender (fleetctl/heartbeat_sender.py):

  fire      the agent's interval is over: a new episode, with the id `hb-NAME-TIME` (TIME in whole Unix seconds)
  remind    the agent has not answered this episode, or deferred it a while ago
  escalate  the agent ignored every reminder; the last action of an episode

EPISODE: one fire and everything that follows from it. States:

  pending   fired, no answer. A reminder every reminder_s, max_reminders of them, then one escalation.
  deferred  the agent answered "later". One reminder reminder_s after that, then it rests until the next fire.
  complete  the agent answered. Nothing more until the next fire.
  settled   over without a `complete`: escalated, reminded after a deferral, or heartbeats went off for the agent.

A pending episode is chased to its end before the next fire, or an interval shorter than the chase would hide an
agent that never answers. answer() records what an agent said.

INTERVAL: from the agent's mode (Settings.intervals), or its registry row's `heartbeat_interval_<mode>`: whole seconds,
or "off". A bad value is reported once and the default is used, so one typo cannot fail the whole registry. Modes min
and zero, a stood-down row and "off" mean no heartbeat; an open episode is settled, so nobody is chased for it later.

SAVE FIRST: an action is returned only after the state that says it happened is saved. If the state cannot be read or
saved there is no action, so a full disk means silence and a log line, never the same message on every sweep. The
cost: an action whose send then fails counts as sent, unless the sender takes it back with put_back(). The bus may have
delivered such a message all the same, so the record keeps the episode of a fire that was taken back: an answer to it
counts, and the next fire uses its id again.

ONE ESCALATION PER SILENCE: after an escalation an agent still gets its heartbeats and reminders, but no other escalation
until it has answered once, was stood down, had its heartbeats off or was gone from the registry (forget_gone()). An
escalation is the one action that does not count until the sender says it went out, with escalation_sent(). Without that
(fleetctl ended before, or neither that nor put_back() could be saved) the next episode without an answer escalates
again: a late page, or a second one, but never none.

A saved time in the future (the clock was set back) is invalid: it becomes `now`, reported once. The agent then waits
a full interval, where firing at once would message the whole fleet after a clock change.

Reports are error lines in the log. plan(), answer(), put_back(), escalation_sent(), recheck() and forget_gone() read,
change and save records without a lock: call them for one store from one thread, or with a lock of your own.
"""
import abc
import collections
import copy
import json
import logging
import os
import tempfile
import urllib.parse

log = logging.getLogger("eph-broker.fleetctl.heartbeat")

FIRE, REMIND, ESCALATE = "fire", "remind", "escalate"
PENDING, COMPLETE, DEFERRED, SETTLED = "pending", "complete", "deferred", "settled"
STATES = (PENDING, COMPLETE, DEFERRED, SETTLED)
SENDING = "sending"                 # a record's `escalated` until the escalation went out; then True
READ, SAVE = "read its state", "save its state"     # what a store's problem() is told about
OFF = "off"
QUIET_MODES = ("min", "zero")       # no heartbeat for anyone, whatever the row says
DEFAULT_INTERVALS = {"high": 3600, "normal": 7200, "lean": 14400}
MODES = tuple(DEFAULT_INTERVALS) + QUIET_MODES
DEFAULT_REMINDER_S = 1800
DEFAULT_MAX_REMINDERS = 3

# What a sender should do. `reminder` is the reminder's number (on an escalation, how many went out; 0 on a fire).
Action = collections.namedtuple("Action", "kind name episode reminder")

# intervals: {"high", "normal", "lean"} -> whole seconds or OFF.
Settings = collections.namedtuple("Settings", "intervals reminder_s max_reminders",
                                  defaults=(DEFAULT_INTERVALS, DEFAULT_REMINDER_S, DEFAULT_MAX_REMINDERS))


class HeartbeatStore(abc.ABC):
    """Where each agent's record lives between plans. A record is a JSON-ready dict that only this module reads."""

    def __init__(self):
        self._problems = {}         # (name, what) -> the last problem logged

    @abc.abstractmethod
    def load(self, name):
        """The agent's record, or None when there is none. ValueError when the saved content is damaged (it is then
        replaced); any other exception means "cannot tell", and the agent is skipped."""

    @abc.abstractmethod
    def save(self, name, record):
        """Replace the agent's record, all or nothing. Must raise when it is not safely stored."""

    @abc.abstractmethod
    def names(self):
        """The names of all agents that have a record. May raise when it cannot tell."""

    def problem(self, name, what, text):
        """Log a problem once until it changes or clears (text ""), not on every sweep."""
        if text and self._problems.get((name, what)) != text:
            log.error("fleetctl heartbeat: %s: cannot %s, no heartbeat: %s", name, what, text)
        self._problems[(name, what)] = text

    def failing(self):
        """name -> why, for every agent whose state could not be read or saved the last time."""
        return {name: text for (name, what), text in self._problems.items() if text and what in (READ, SAVE)}


class FileHeartbeatStore(HeartbeatStore):
    """One JSON file per agent in `folder`, readable by the broker's user only and replaced atomically."""

    def __init__(self, folder):
        super().__init__()
        self.folder = folder

    def _path(self, name):
        return os.path.join(self.folder, urllib.parse.quote(name, safe="") + ".json")   # a name may hold a "/"

    def load(self, name):
        try:
            with open(self._path(name), encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return None

    def save(self, name, record):
        path = self._path(name)
        os.makedirs(self.folder, mode=0o700, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".heartbeat-", dir=self.folder)      # mode 0600
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(record, f, indent=1, sort_keys=True)
                f.flush()
                os.fsync(f.fileno())                     # some file systems report a full disk only here
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def names(self):
        try:
            files = os.listdir(self.folder)
        except FileNotFoundError:
            return []
        return [urllib.parse.unquote(file[:-len(".json")]) for file in files if file.endswith(".json")]


def plan(rows, modes, store, now, settings):
    """The actions due at `now` for the registry `rows`, in row order, at most one per agent. `modes` maps an agent's
    name to its mode, with "*" for every agent not named. An agent with no known mode is logged and left alone."""
    actions = []
    for row in rows:
        action = _plan_row(row, modes.get(row["name"], modes.get("*")), store, now, settings)
        if action is not None:
            actions.append(action)
    return actions


def answer(store, name, episode_id, state, now):
    """Record an agent's answer, COMPLETE or DEFERRED. True when it was saved; False when it changes nothing: another
    episode's id, a deferral of an episode that is no longer pending, or a record that cannot be read or saved."""
    if state not in (COMPLETE, DEFERRED):
        raise ValueError("heartbeat: an answer is %s or %s, not %r" % (COMPLETE, DEFERRED, state))
    try:
        record = _load(store, name)
    except ValueError:                                   # damaged: plan() starts it over
        return False
    if record is None:
        return False
    if (record.get("taken_back") or {}).get("id") == episode_id:      # it did arrive
        record["episode"] = record.pop("taken_back")
    episode = record["episode"]
    if not episode or episode["id"] != episode_id or episode["state"] == COMPLETE:
        return False
    escalated = record.pop("escalated", False)
    if state == DEFERRED and episode["state"] != PENDING:
        if escalated:                                    # too late to defer, but no longer silent
            _save(store, name, record)
        return False
    episode.update(state=state, last_at=now)
    return _save(store, name, record)


def episode_of(store, name):
    """The agent's saved episode, or None when it has none or it can't be read."""
    try:
        return (_load(store, name) or _new_record())["episode"]
    except ValueError:
        return None


def put_back(store, action, episode):
    """Undo an action that could not be sent, so that a later plan returns it again. `episode` is what episode_of() gave
    before that plan. Nothing changes when the agent has answered meanwhile: then the message did arrive."""
    try:
        record = _load(store, action.name)
    except ValueError:
        return
    now = record and record["episode"]
    if now and now["id"] == action.episode and now["state"] in (PENDING, SETTLED):
        if action.kind == ESCALATE and not record.pop("escalated", False):
            return                                       # a late deferral: it is not silent any more
        if action.kind == FIRE:
            record["taken_back"] = now
        record["episode"] = episode
        _save(store, action.name, record)


def escalation_sent(store, name):
    """Record that the agent's escalation went out: no other until it has answered. Nothing changes when it has answered
    meanwhile."""
    try:
        record = _load(store, name)
    except ValueError:
        return
    if record and record.get("escalated") == SENDING:
        record["escalated"] = True
        _save(store, name, record)


def recheck(store):
    """Read and save the state of every agent in failing() again, so that one leaves it as soon as that works and not
    only with its next planned action."""
    for name in store.failing():
        try:
            record = _load(store, name)
        except ValueError:                               # damaged: plan() starts it over
            continue
        if record is not None and name in store.failing():      # it can be read, so the last save had failed
            _save(store, name, record)


def forget_gone(store, names):
    """Drop the `escalated` flag of every agent that is not in `names`, all agents of the registry: the next one under
    its name may be another agent, and its silence has to be paged."""
    try:
        gone = set(store.names()) - set(names)
    except Exception:                                    # the agents' own records fail too then, and that is reported
        return
    for name in gone:
        try:
            record = _load(store, name)
        except ValueError:
            continue
        if record and record.pop("escalated", False):
            _save(store, name, record)


def _plan_row(row, mode, store, now, settings):
    name = row["name"]
    stood_down = row.get("stood_down") is True
    known = mode in MODES
    store.problem(name, "tell the mode", "" if known or stood_down else "unknown mode %r" % (mode,))
    if not known and not stood_down:
        return None
    reports = []
    try:
        record = _load(store, name)
    except ValueError as e:
        record = _new_record()
        reports.append("the saved state is damaged, starting over: %s" % e)
    if record is None:
        return None
    before = copy.deepcopy(record)
    interval = OFF if stood_down or mode in QUIET_MODES else _interval(row, mode, settings, record, reports)
    action = None
    if interval != OFF:
        action = _step(name, record, now, interval, settings, reports)
    else:
        record.pop("escalated", None)                    # the next agent under this name may be another one
        if record["episode"] and record["episode"]["state"] in (PENDING, DEFERRED):
            record["episode"]["state"] = SETTLED
    if record == before:
        return None
    if not _save(store, name, record):
        return None                                      # the reports wait too: the next plan finds them again
    for text in reports:
        log.error("fleetctl heartbeat: %s: %s", name, text)
    return action


def _interval(row, mode, settings, record, reports):
    """Seconds between fires, or OFF. The record remembers a bad row value, so a restart does not report it again."""
    key = "heartbeat_interval_" + mode
    value = row.get(key)
    if key not in row or value == OFF or (type(value) is int and value > 0):
        record["reported"].pop(key, None)
        return value if key in row else settings.intervals[mode]
    shown = repr(value)[:80]
    if record["reported"].get(key) != shown:
        record["reported"][key] = shown
        reports.append("%s must be a positive whole number of seconds or \"off\", not %s; using the default, %s"
                       % (key, shown, settings.intervals[mode]))
    return settings.intervals[mode]


def _step(name, record, now, interval, settings, reports):
    """Move the agent's episode on, in `record`. The Action that goes with it, or None."""
    episode = record["episode"]
    if episode:
        future = [key for key in ("fired_at", "last_at") if episode[key] > now]
        if future:
            episode.update(dict.fromkeys(future, now))
            reports.append("a saved time is in the future, reset to now (was the clock set back?)")
    waited = bool(episode) and now - episode["last_at"] >= settings.reminder_s
    if episode and episode["state"] == PENDING:
        if not waited:
            return None
        if episode["reminders"] >= settings.max_reminders:
            episode["state"] = SETTLED
            if record.get("escalated") is True:
                return None
            record["escalated"] = SENDING
            return Action(ESCALATE, name, episode["id"], episode["reminders"])
    elif not episode or now - episode["fired_at"] >= interval:
        taken_back = record.pop("taken_back", None)
        record["episode"] = {"id": taken_back["id"] if taken_back else "hb-%s-%d" % (name, now), "state": PENDING,
                             "fired_at": now, "last_at": now, "reminders": 0}
        return Action(FIRE, name, record["episode"]["id"], 0)
    elif episode["state"] == DEFERRED and waited:
        episode["state"] = SETTLED                       # its one reminder
    else:
        return None
    episode["reminders"] += 1
    episode["last_at"] = now
    return Action(REMIND, name, episode["id"], episode["reminders"])


def _new_record():
    return {"episode": None, "reported": {}}


def _load(store, name):
    """The agent's checked record (a new one when it has none), None when it cannot be read, ValueError when it is
    damaged."""
    try:
        record = store.load(name)
    except ValueError:
        raise
    except Exception as e:                               # one agent's file must not cost the others their heartbeat
        store.problem(name, READ, _cause(e))
        return None
    store.problem(name, READ, "")
    if record is None:
        return _new_record()
    if not isinstance(record, dict) or not isinstance(record.get("reported"), dict) or "episode" not in record:
        raise ValueError("not a heartbeat record")
    for episode in (record["episode"], record.get("taken_back")):
        if episode is not None and not (
                isinstance(episode, dict) and isinstance(episode.get("id"), str) and episode.get("state") in STATES
                and _is_time(episode.get("fired_at")) and _is_time(episode.get("last_at"))
                and type(episode.get("reminders")) is int and episode["reminders"] >= 0):
            raise ValueError("not a heartbeat episode")
    return record


def _is_time(value):
    return type(value) in (int, float) and abs(value) < 1e12     # False for NaN and infinity too


def _save(store, name, record):
    try:
        store.save(name, record)
    except Exception as e:                               # as in _load
        store.problem(name, SAVE, _cause(e))
        return False
    store.problem(name, SAVE, "")
    return True


def _cause(e):
    # Without the path: the temp file's random name would make every failure look new.
    return "%s: %s" % (type(e).__name__, getattr(e, "strerror", None) or e)

"""fleetctl/ratchet.py: switch the fleet to a cheaper mode when plan usage nears its limit, and back after the reset.

Every period a sweep takes each axis on its own: read its usage (a `UsageSource`), ask fleetctl/usage.py `decide` for the
mode, and write a change through the `ModeSink`. An axis that fails is logged and does not stop the others.

WHOSE MODE: a change is written with the fixed name usage.SET_BY. Only a mode that still has that name on it is loosened.
The write names the mode it starts from, so when a person changes the mode at the same moment, the write is refused and
the next sweep looks again. A mode a person set is still tightened when usage calls for it.

MEMORY: one JSON file per axis in FLEETCTL_STATE_DIR with the mode to go back to, the mode this file set and when.
Tightening twice keeps the first of them. A file that is missing, broken or about another mode than the current one means
that nothing is loosened. A file about another mode is deleted, so that it can't come true again later.

MESSAGES: one per change, and one per account and outage when one of its windows has had no usable reading for BLIND_S.
One that can't be sent is tried again in every sweep, until this process ends.

It never sets `high` or `zero`. It tells no agent about a change and does not run FLEETCTL_MODE_AFTER_CMD.

Off by default: FLEETCTL_RATCHET is off, log (only log what it would do: no write, no message, no file) or on. Settings
are in docs/fleetctl.md.
"""
import json
import logging
import os
import threading
import time

from fleetctl import mode as fleet_mode
from fleetctl import supervise, usage
from fleetctl.restarts import write_json

log = logging.getLogger("eph-broker.fleetctl.ratchet")

OFF, LOG, ON = "off", "log", "on"
DEFAULT_PERIOD_S = 300.0
BLIND_S = 3600.0
MAY_SET = (usage.NORMAL, usage.LEAN, usage.MIN)


class Ratchet:
    """`sources` maps each axis to its UsageSource. `modes` is a ModeSource and `sink` the ModeSink for the same place.
    connect() sets `folder` before start()."""

    def __init__(self, sources, modes, sink, page=None, live=False, limits=usage.DEFAULT_LIMITS, period=DEFAULT_PERIOD_S,
                 clock=time.time):
        self.sources, self.modes, self.sink = dict(sources), modes, sink
        self.page_sink = page or supervise.LogEscalation()
        self.live, self.limits, self.period, self.clock = live, limits, float(period), clock
        self.folder = None
        self._messages = []         # (subject, text) still to be sent, oldest first
        self._blind = {}            # axis -> {(account, name) of an unreadable window: since when, None once paged}
        self._paged = {}            # axis -> {account: wrote_at of its last page} while nothing newer was written
        self._said = {}             # axis, or (axis, "memory") for its file -> key of the last thing logged about it
        self._unsaved = set()       # axes whose last change could not be saved: their file is not about it
        self._stop = threading.Event()
        self._thread = None

    # ---- lifecycle ----
    def start(self):
        self._thread = threading.Thread(target=self._loop, name="fleetctl-ratchet", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def take_over(self, old):
        """Replace a stopped ratchet, before start()."""
        self._unsaved = old._unsaved
        if self.live == old.live:
            self._messages, self._said = old._messages, old._said
            self._blind = {axis: known for axis, known in old._blind.items() if axis in self.sources}
            self._paged = old._paged

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.sweep()
            except Exception as e:                      # a sweep bug must never kill the thread
                log.exception("fleetctl ratchet: sweep error: %s", e)
            self._stop.wait(self.period)

    # ---- one sweep ----
    def sweep(self):
        for axis, source in self.sources.items():
            if self._stop.is_set():
                return
            try:
                self._axis(axis, source, self.clock())
            except Exception:                           # must not cost the other axes
                log.exception("fleetctl ratchet: %s failed", axis)
        self._send()

    def _axis(self, axis, source, now):
        try:
            readings = list(source.read())
        except Exception as e:                          # a source must not raise, but usage is unknown either way
            log.error("fleetctl ratchet: reading the usage for %s failed: %s", axis, type(e).__name__)
            readings = []
        self._watch(axis, readings, now)
        mode, error = self.modes.read(axis)
        by = self.modes.set_by(axis)
        if error or by is None:
            return self._say(axis, "unreadable", "%s left alone: %s" % (axis, error or "can't tell who set the mode"),
                             logging.ERROR)
        record = self._recall(axis)
        if record is not None and (by != usage.SET_BY or record["set"] != mode):
            self._forget(axis)                          # somebody else has changed the mode since
            record = None
        remembered = record and usage.Remembered(record["mode"], record["set_at"])
        decision = usage.decide(readings, mode, by, remembered, now, self.limits)
        if decision.mode == mode:
            return self._say(axis, (mode, decision.reason), "%s stays %s: %s" % (axis, mode, decision.reason))
        self._change(axis, mode, decision, record, now)

    def _change(self, axis, mode, decision, record, now):
        new, r = decision.mode, decision.reading
        if new not in MAY_SET:
            raise ValueError("%s is not a mode to set" % new)
        text = "%s from %s to %s: %s of %s is at %g%%, resets at %s" % (
            axis, mode, new, r.window, r.account, r.percent, time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(r.resets_at)))
        try:
            self.sink.write(axis, new, usage.SET_BY, mode, dry_run=not self.live)
        except (fleet_mode.ModeError, OSError) as e:
            return self._say(axis, ("refused", str(e)), "%s not changed from %s to %s: %s" % (axis, mode, new, e),
                             logging.ERROR)
        if not self.live:
            return self._say(axis, ("would", mode, new), "log only: would change %s (%s)" % (text, decision.reason))
        self._said.pop(axis, None)
        log.info("fleetctl ratchet: changed %s (%s)", text, decision.reason)
        self._messages.append(("ratchet:" + axis, "MODE: changed " + text))
        if usage.MODES.index(new) > usage.MODES.index(mode):
            self._remember(axis, {"mode": record["mode"] if record else mode, "set": new, "set_at": now})
        else:
            self._forget(axis)

    def _watch(self, axis, readings, now):
        """Page about an account when one of its windows has had no usable reading for BLIND_S. The page names every
        window of the account that has none, and none of these is paged again until it had one. Another window that goes
        blind without a write since that page is the same outage, so it isn't paged either.

        A window that has just passed its reset has no usable reading. The next write gives it one well within BLIND_S,
        but only while the usage writer keeps running: without a write it is paged like any other."""
        blind = {(r.account, "%s of %s" % (r.window, r.account)): r.wrote_at for r in readings
                 if usage.projected(r, now, self.limits) is None}
        if not readings:
            blind = {(None, "every account"): None}
        before = self._blind.get(axis, {})
        known = {}
        for key in blind:
            since = before.get(key, now)
            known[key] = since if since is None else min(since, now)            # the clock may have been set back
        self._blind[axis] = known
        last = self._paged.get(axis, {})
        paged = self._paged[axis] = {r.account: r.wrote_at for r in readings
                                     if r.wrote_at is not None and last.get(r.account) == r.wrote_at}
        due = {key[0]: blind[key] for key, since in known.items()
               if since is not None and now - since >= BLIND_S and key[0] not in paged}
        if due:
            named = {key: now - since for key, since in known.items() if since is not None and key[0] in due}
            text = ", ".join(name if age >= BLIND_S else "%s for %d min" % (name, age // 60)
                             for (_, name), age in sorted(named.items(), key=lambda item: item[0][1]))
            self._messages.append(("ratchet-usage:" + axis, "USAGE: no usable reading for %s for %d min (%s). The mode "
                                   "is not loosened until there is one" % (axis, BLIND_S // 60, text)))
            known.update(dict.fromkeys(named))
            paged.update(due)

    def _send(self):
        while self._messages:
            subject, text = self._messages[0]
            if self.live:
                try:
                    delivered = self.page_sink.escalate(text, subject) is True
                except Exception as e:
                    log.warning("fleetctl ratchet: sending a message raised: %s", type(e).__name__)
                    delivered = False
                if not delivered:
                    return log.warning("fleetctl ratchet: %d messages not sent, trying again", len(self._messages))
            else:
                log.error("fleetctl ratchet: log only: would send: %s", text)
            del self._messages[0]

    def _say(self, axis, key, text, level=logging.INFO):
        """Log something about an axis once, not in every sweep that comes to the same."""
        if self._said.get(axis) != key:
            self._said[axis] = key
            log.log(level, "fleetctl ratchet: %s", text)

    # ---- the memory ----
    def _path(self, axis):
        return os.path.join(self.folder, "ratchet-%s.json" % axis)

    def _recall(self, axis):
        """The record of this axis, or None when there is none that can be used."""
        if axis in self._unsaved:
            return None
        try:
            with open(self._path(axis), encoding="utf-8") as f:
                record = json.load(f)
            if (not isinstance(record, dict) or record.get("mode") not in usage.MODES
                    or record.get("set") not in usage.MODES or usage._number(record.get("set_at")) is None):
                raise ValueError("not a record of a mode")
        except FileNotFoundError:
            record = None
        except (OSError, ValueError, TypeError, RecursionError) as e:
            # A slot of its own: _axis says something about the axis in the same sweep.
            self._say((axis, "memory"), str(e), "cannot use %s, not loosening %s: %s" % (self._path(axis), axis, e),
                      logging.ERROR)
            return None
        self._said.pop((axis, "memory"), None)          # broken again later is worth a new line
        return record

    def _remember(self, axis, record):
        try:
            write_json(self._path(axis), record)
            self._unsaved.discard(axis)
        except OSError as e:
            self._unsaved.add(axis)
            log.error("fleetctl ratchet: cannot save %s, %s will not be loosened: %s", self._path(axis), axis, e)

    def _forget(self, axis):
        if not self.live:
            return
        try:
            os.unlink(self._path(axis))
        except FileNotFoundError:
            pass
        except OSError as e:                            # the next sweep tries again
            log.error("fleetctl ratchet: cannot delete %s: %s", self._path(axis), e)


# ---- config ----
def _setting():
    return os.environ.get("FLEETCTL_RATCHET", "").strip().lower() or OFF


def enabled():
    return _setting() != OFF


def parse_files(text, axes):
    """{axis: {account: path}} from `FLEET_MODE:main=/path/usage.json,...`. Raises ValueError for any bad entry: an
    account left out would be one whose limit nobody watches."""
    files = {}
    for entry in filter(None, (e.strip() for e in text.split(","))):
        name, _, path = (p.strip() for p in entry.partition("="))
        axis, _, account = (p.strip() for p in name.partition(":"))
        if axis not in axes or not account or not os.path.isabs(path) or account in files.get(axis, {}):
            raise ValueError("entry %r: want KEY:account=/absolute/path, KEY one of %s and each account once" % (
                entry, ", ".join(axes)))
        files.setdefault(axis, {})[account] = path
    if not files:
        raise ValueError("no usage file is listed")
    return files


def from_env():
    """The configured Ratchet, or None when FLEETCTL_RATCHET is off (the default) or the settings are not valid. Call
    connect() and then start()."""
    if not enabled():
        return None
    if _setting() not in (LOG, ON):
        log.error("fleetctl config: FLEETCTL_RATCHET=%r is not off, log or on, the mode does not follow usage", _setting())
        return None
    modes = fleet_mode.from_env()
    if modes is None:
        log.error("fleetctl config: FLEETCTL_RATCHET is on but needs FLEETCTL_MODE_PATH, the mode does not follow usage")
        return None
    try:
        files = parse_files(os.environ.get("FLEETCTL_USAGE_FILES", ""), modes.axes())
    except ValueError as e:
        log.error("fleetctl config: FLEETCTL_USAGE_FILES: %s, the mode does not follow usage", e)
        return None
    return Ratchet({axis: usage.FileUsageSource(axis, paths) for axis, paths in files.items()}, modes,
                   fleet_mode.FileModeSink(modes.path),
                   page=supervise.escalation_from_env(key="FLEETCTL_RATCHET_PAGE_TO"), live=_setting() == ON,
                   limits=usage.limits_from_env(),
                   period=supervise._num("FLEETCTL_RATCHET_PERIOD_S", DEFAULT_PERIOD_S, 1))


def connect(ratchet, folder, old=None):
    """Give the ratchet, when there is one, the folder of its memory. `old` is the one that a reload replaces."""
    if ratchet is None:
        return
    ratchet.folder = folder
    if old is not None:
        ratchet.take_over(old)


def start_from_env(folder):
    """Build and start the ratchet when enabled. Returns it, or None (off, or misconfigured)."""
    ratchet = from_env()
    if ratchet is not None:
        connect(ratchet, folder)
        ratchet.start()
        log.info("fleetctl ratchet started (%s)", "on" if ratchet.live else "log only, nothing is changed")
    return ratchet

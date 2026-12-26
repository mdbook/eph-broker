"""fleetctl/mode_restarts.py: restart an agent once when the fleet's mode changes and the model table (fleetctl/models.py)
names another model for it. Only rows with `respawn_on_mode` take part. The launcher picks the model; this file only
decides when to call Supervisor.request_restart().

The supervisor calls sweep() on its own thread, right before it serves the queued restarts, so an idle reading is moments
old when the agent is ended. At most one agent is asked for per sweep, and only when no other restart is queued.

RECORD, one per agent, in a file, so a restart of fleetctl changes nothing:

  mode    the mode the agent was last lined up with
  tried   another mode it may have been started in since, or None. Saved before a restart is asked for: whatever happens
          then, the same mode change never causes a second one. It becomes `mode` once the agent is seen up.
  failed  the restart for `tried` failed. The supervisor has paged that; the next mode change starts over.
  target, since, paged   the mode it waits to be restarted for, since when, and whether that was paged

An agent that was started again for another reason after the change runs in the new mode already and is not restarted.
No answer from the table, an unreadable mode or an unusable record file mean that nothing happens this sweep.

Off by default: connect() does nothing unless FLEETCTL_RESPAWN_ON_MODE is on. Settings are in docs/fleetctl.md.
"""
import json
import logging
import os
import time

from fleetctl import drivers, models
from fleetctl import mode as fleet_mode
from fleetctl.panes import CLASSIFIERS, IDLE, PaneGate
from fleetctl.restarts import write_json
from fleetctl.runtime import runtime_for
from fleetctl.supervise import _TRUE

log = logging.getLogger("eph-broker.fleetctl.mode_restarts")

FILE_NAME = "mode-restarts.json"
REASON = "mode change"
PAGE_AFTER_S = 1800.0
RETRY_S = 300.0             # wait after a refused restart before asking again
RECHECK_S = 1.0             # an agent must read idle twice, this far apart: one read can fall between two steps
BUDGET_S = 10.0             # the table and the agents may be slow: after this long the rest waits for the next sweep
_UP = ("alive", "starting", "spawned")


def _record(mode):
    return {"mode": mode, "tried": None, "failed": False, "target": None, "since": None, "paged": False}


def _is_record(rec):
    return (isinstance(rec, dict) and set(rec) == set(_record("")) and isinstance(rec["mode"], str)
            and all(rec[key] is None or isinstance(rec[key], str) for key in ("tried", "target"))
            and type(rec["failed"]) is bool and type(rec["paged"]) is bool
            and (rec["since"] is None or (type(rec["since"]) in (int, float) and abs(rec["since"]) < 1e12)))


class ModeRestarts:
    """`table` is a ModelPolicy, `modes` a ModeSource, `path` the record file. With `dry_run` it only logs: no restart, no
    page, and the file is read but never written."""

    def __init__(self, supervisor, table, modes, path, dry_run=False, sleep=time.sleep):
        self.supervisor, self.table, self.modes, self.path = supervisor, table, modes, path
        self.dry_run, self.sleep = dry_run, sleep
        self._records = None        # name -> record; None until the file has been read
        self._unsaved = False
        self._file_error = ""
        self._seen = {}             # name -> (mode, last_spawn_at) when it was last seen up
        self._said = {}             # name -> key of the last decision logged
        self._retry = {}            # name -> (earliest next try, why the last one was refused)
        self._looked = {}           # name -> number of its last turn, so that a slow table starves nobody
        self._turn = 0

    def take_over(self, old):
        """Replace the one of a stopped supervisor. The records come from the file."""
        self._seen, self._retry = old._seen, old._retry
        if self.dry_run == old.dry_run:
            self._said = old._said

    # ---- one sweep ----
    def sweep(self, rows, sessions, clock):
        """`sessions` is the sweep's result by name, `clock` gives the current time."""
        if not self._load():
            return
        mine = [row for row in rows if row.get("respawn_on_mode") is True and row.get("temporary") is not True]
        if rows and not getattr(self.supervisor.loader, "error", ""):
            for name in set(self._records) - {row["name"] for row in mine}:     # seen as new if it ever comes back
                del self._records[name]
                self._unsaved = True
        due = []
        for row in mine:
            if row.get("stood_down") is True:
                continue
            name = row["name"]
            mode, error = self.modes.for_row(row)
            if error and mode == fleet_mode.DEFAULT_MODE:       # as in the registry: this pair means "cannot tell"
                self._say(name, "unreadable", "its mode can't be read, nothing is done until it can")
            elif self._note(name, mode, sessions[name]):
                due.append((row, mode))
        began = time.monotonic()
        for row, mode in sorted(due, key=lambda item: self._looked.get(item[0]["name"], 0)):
            if time.monotonic() - began > BUDGET_S:
                break
            self._turn += 1
            self._looked[row["name"]] = self._turn
            try:
                if self._decide(row, mode, clock):
                    break
            except Exception as e:                      # must not cost the others; its text may quote a pane: type only
                log.error("fleetctl mode restarts: looking at %s failed: %s", row["name"], type(e).__name__)
        if self._unsaved:
            self._save()

    def _note(self, name, mode, entry):
        """Take in what this sweep saw. True when there is something to decide about the agent now."""
        if entry["state"] not in _UP:                   # its next start is noted once it is up
            return False
        rec, spawn = self._records.get(name), entry["last_spawn_at"]
        seen_mode, seen_spawn = self._seen.get(name, (None, None))
        self._seen[name] = (mode, spawn)
        if rec is None:
            return True
        if spawn is not None and spawn != seen_spawn and not entry["last_error"]:
            # Started since the last look. Not in this sweep means right after that look, in the mode of then.
            started_in = mode if entry["state"] == "spawned" else seen_mode
            if started_in not in (None, rec["mode"]):
                rec.update(tried=started_in, failed=False)
                self._unsaved = True
            elif started_in is not None and rec["tried"] and not rec["failed"]:
                rec["tried"] = None
                self._unsaved = True
        if rec["tried"] == mode and not rec["failed"]:
            if entry["state"] == "alive" and not self.supervisor.coming_up(name):
                self._line_up(name, mode, "started again and up in mode %s" % mode)
            return False
        if mode == rec["mode"] and (rec["tried"] is None or rec["failed"]):
            if rec["target"]:
                self._line_up(name, mode, "the mode is back to %s, no restart needed" % mode)
            return False
        if rec["target"] != mode:
            if rec["failed"]:                           # that restart did not happen, and its mode is over
                rec.update(tried=None, failed=False)
            rec.update(target=mode, since=None, paged=False)
            self._retry.pop(name, None)
            self.supervisor.page_over("mode:" + name)
            self._unsaved = True
        return entry["state"] == "alive" and not rec["failed"]

    def _decide(self, row, mode, clock):
        """Act on an agent whose mode is not the one it was lined up with. True when its restart was asked for."""
        name = row["name"]
        rec = self._records.get(name)
        if rec is None:
            if self.table.stands_down(name, mode):      # no model to compare with later
                self._say(name, ("down", mode), "first seen in mode %s, in which it should not run; looking again in "
                          "another mode" % mode)
            else:
                self._line_up(name, mode, "first seen, in mode %s" % mode)
            return False
        choice = self.table.model_for(name, mode)
        before = [self.table.model_for(name, old) for old in sorted({rec["mode"], rec["tried"] or mode} - {mode})]
        if choice is None or None in before:
            self._say(name, ("no answer", mode), "no model to compare for mode %s, trying again every sweep" % mode)
            return False
        if all(old.model == choice.model for old in before):
            self._line_up(name, mode, "same model in mode %s, no restart" % mode)
            return False
        now = clock()
        if rec["since"] is None or rec["since"] > now:  # new, or the clock was set back
            rec["since"] = now
            self._unsaved = True
        retry_at, why = self._retry.get(name, (0, ""))
        if not now < retry_at <= now + RETRY_S:
            state = self._state(row)
            if state == IDLE:
                return self._restart(name, mode, clock)
            why = "its state is %s" % state
            self._say(name, ("wait", mode), "mode %s gives it another model, waiting until it is idle (%s)" % (mode, why))
        self._page(name, rec, why, now)
        return False

    def _state(self, row):
        """What the row's driver says the agent is doing; IDLE only when it says so twice."""
        gate = PaneGate(runtime_for(self.supervisor.runtime, row), CLASSIFIERS[drivers.DEFAULT_HARNESS]())
        look = drivers.ClearContext(gate, nudge="", clock=time.monotonic, sleep=self.sleep, confirm_s=0, submit_s=0,
                                    compact_s=0, submitted=None, cleared=None)
        driver = drivers.driver_for(row, self.supervisor.runtime)
        state = driver.observe(row, look).state
        if state == IDLE:
            self.sleep(RECHECK_S)
            state = driver.observe(row, look).state
        return state

    def _restart(self, name, mode, clock):
        if self.dry_run:
            self._line_up(name, mode, "would be restarted now for mode %s" % mode)
            return False
        rec = self._records[name]
        before = dict(rec)
        rec.update(tried=mode, failed=False)

        def refused(why):
            rec.update(before)
            self._save()
            self._retry[name] = (clock() + RETRY_S, "the restart was refused: " + why)
            self._say(name, ("refused", mode), "the restart for mode %s was refused, trying again: %s" % (mode, why))

        def failed(why):
            rec["failed"] = True
            self._save()
            self._say(name, ("failed", mode), "the restart for mode %s failed, not trying again: %s" % (mode, why))

        if not self._save():
            refused("its record can't be saved")
            return False
        if not self.supervisor.request_restart(name, REASON, refused=refused, failed=failed, alone=True):
            rec.update(before)                          # another restart is queued: the next sweep looks again
            self._save()
            return False
        self._say(name, ("restart", mode), "mode %s gives it another model and it is idle, restarting it" % mode)
        return True

    def _page(self, name, rec, why, now):
        if rec["paged"] or now - rec["since"] < PAGE_AFTER_S:
            return
        text = "RESTART: %s (%s), waiting for %d min: %s" % (name, REASON, (now - rec["since"]) // 60, why)
        if self.dry_run:
            log.info("fleetctl mode restarts (dry run): would page: %s", text)
        elif not self.supervisor.page_once("mode:" + name, text, now):
            return                                      # not delivered, so it is sent again
        rec["paged"] = self._unsaved = True

    def _line_up(self, name, mode, text):
        self._records[name] = _record(mode)
        self._unsaved = True
        self._retry.pop(name, None)
        self.supervisor.page_over("mode:" + name)
        self._say(name, ("lined up", mode, text), text)

    def _say(self, name, key, text):
        """Log a decision once, not on every sweep that comes to the same one."""
        if self._said.get(name) != key:
            self._said[name] = key
            log.info("fleetctl mode restarts%s: %s: %s", " (dry run)" if self.dry_run else "", name, text)

    # ---- the file ----
    def _load(self):
        if self._records is not None:
            return True
        try:
            with open(self.path, encoding="utf-8") as f:
                records = json.load(f)
            if not isinstance(records, dict) or not all(_is_record(rec) for rec in records.values()):
                raise ValueError("not a record of modes")
        except FileNotFoundError:
            records = {}
        except (OSError, ValueError, RecursionError) as e:
            self._file_problem("cannot read %s, no restarts on a mode change: %s" % (self.path, e))
            return False
        self._file_problem("")
        self._records = records
        return True

    def _save(self):
        """True when the file holds the records (or need not). A failed save is tried again every sweep."""
        if self.dry_run:
            self._unsaved = False
            return True
        try:
            write_json(self.path, self._records)
        except (OSError, ValueError) as e:
            self._unsaved = True
            self._file_problem("cannot save %s: %s" % (self.path, getattr(e, "strerror", None) or e))
            return False
        self._unsaved = False
        self._file_problem("")
        return True

    def _file_problem(self, text):
        if text and text != self._file_error:
            log.error("fleetctl mode restarts: %s", text)
        self._file_error = text


# ---- config ----
def _on(key):
    return os.environ.get(key, "").strip().lower() in _TRUE


def connect(supervisor, folder, old=None):
    """Give the supervisor its ModeRestarts, with the record in `folder`, when the setting is on and there is a mode and
    a model table to ask. `old` is the supervisor that a reload replaces."""
    if not _on("FLEETCTL_RESPAWN_ON_MODE"):
        return
    table, modes = models.from_env(), fleet_mode.from_env()
    if supervisor is None or table is None or modes is None:
        log.error("fleetctl config: FLEETCTL_RESPAWN_ON_MODE is on but needs FLEETCTL_SUPERVISE, FLEETCTL_MODE_PATH and "
                  "a model table, no restarts on a mode change")
        return
    supervisor.mode_restarts = ModeRestarts(supervisor, table, modes, os.path.join(folder, FILE_NAME),
                                            dry_run=_on("FLEETCTL_RESPAWN_ON_MODE_DRY_RUN"))
    if old is not None and old.mode_restarts is not None:
        supervisor.mode_restarts.take_over(old.mode_restarts)

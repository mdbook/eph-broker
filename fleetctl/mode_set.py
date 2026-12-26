"""fleetctl/mode_set.py: change the fleet's mode and tell the agents (`fleetctl mode set`).

Three steps: write the mode (a `ModeSink`, fleetctl/mode.py), run the site's own command, for example one that commits the
file, and DM `KEY: mode` to every agent of that axis that isn't stood down, on any host. The mode's file is the fleet's, so
its agents are too. An agent that the new mode stands down gets no message.

- A refused write raises and changes nothing. After the write nothing is undone: a step that fails is logged and the others
  still run.
- The messages go out with a pause between them, so that the agents don't all start working at once. The mode is read again
  before each one, and a mode that changed meanwhile ends the round: whoever changed it tells the agents.
- fleetctl knows nothing about git or a login. The command gets this process's environment and output.

Off by default: without FLEETCTL_MODE_PATH there is no mode to change. FLEETCTL_MODE_AFTER_CMD and FLEETCTL_BUS are optional.
"""
import logging
import os
import shlex
import subprocess
import time

from fleetctl import bus, registry
from fleetctl.mode import ModeError
from fleetctl.models import CommandModelPolicy

log = logging.getLogger("eph-broker.fleetctl.mode_set")

AFTER_TIMEOUT_S = 120.0
SEND_PAUSE_S = 5.0


def after_cmd_from_env():
    """The argv of FLEETCTL_MODE_AFTER_CMD, [] when it is unset. Raises ModeError when it is no command line."""
    command = os.environ.get("FLEETCTL_MODE_AFTER_CMD", "").strip()
    if command and not registry._is_argv(command):
        raise ModeError("FLEETCTL_MODE_AFTER_CMD is not a command line")
    return shlex.split(command)


def set_mode(source, sink, axis, mode, by, expected=None, dry_run=False, after=(), sleep=time.sleep):
    """Change one axis to `mode` and tell its agents. `expected` is the mode it has to have now, None for the one that
    `source` reads. Raises ModeError or OSError when nothing was changed. False when it was changed and a later step
    failed, which is logged."""
    if axis not in source.axes():
        raise ModeError("%s is not a mode of this fleet, want one of %s" % (axis, ", ".join(source.axes())))
    if expected is None:
        expected, error = source.read(axis)
        if error:
            raise ModeError(error)
    if not sink.write(axis, mode, by, expected, dry_run):
        log.info("fleetctl mode: %s is %s already, nothing to do", axis, mode)
        return True
    if dry_run:
        log.info("fleetctl mode: dry run, %s would change from %s to %s", axis, expected, mode)
        if after:
            log.info("fleetctl mode: dry run, would run %s", shlex.join(after))
        if _has_bus():
            log.info("fleetctl mode: dry run, would tell: %s", ", ".join(_agents(source, axis, mode)) or "nobody")
        return True
    log.info("fleetctl mode: %s changed from %s to %s by %s", axis, expected, mode, by)
    ran = _run_after(after)
    return _tell(source, axis, mode, sleep) and ran


def _run_after(argv):
    if not argv:
        return True
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, start_new_session=True)
        try:
            code = proc.wait(timeout=AFTER_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            CommandModelPolicy._kill(proc)
            raise ValueError("timed out after %gs" % AFTER_TIMEOUT_S) from None
        if code != 0:
            raise ValueError("failed with exit status %d" % code)
    except (OSError, ValueError) as e:
        log.error("fleetctl mode: the mode is changed, but FLEETCTL_MODE_AFTER_CMD: %s", e)
        return False
    return True


def _has_bus():
    if os.environ.get("FLEETCTL_BUS", "").strip():
        return True
    log.warning("fleetctl mode: FLEETCTL_BUS is not set, so no agent is told")
    return False


def _agents(source, axis, mode):
    """The names of the agents on `axis` that run in `mode`."""
    return [row["name"] for row in registry.every_row() if source.axis_for(row) == axis
            and row.get("stood_down") is not True and mode not in row.get("stand_down_modes", ())]


def _tell(source, axis, mode, sleep):
    if not _has_bus():
        return True
    try:
        names, sender = _agents(source, axis, mode), bus.from_env(registry.bus_names)
    except Exception as e:                              # the registry, or whatever a bus loads
        log.error("fleetctl mode: the mode is changed, but no agent was told: %s: %s", type(e).__name__, e)
        return False
    if sender is None:                                  # from_env() has logged why
        log.error("fleetctl mode: the mode is changed, but no agent was told: the bus is not usable")
        return False
    missed = []
    for i, name in enumerate(names):
        if i:
            sleep(SEND_PAUSE_S)
        now, error = source.read(axis)
        if error or now != mode:
            log.error("fleetctl mode: %s is no longer %s (%s), stopped before telling: %s", axis, mode, error or now,
                      ", ".join(names[i:]))
            return False
        if not sender.send_dm(name, "%s: %s" % (axis, mode)):
            missed.append(name)
    log.info("fleetctl mode: told %d of %d agents", len(names) - len(missed), len(names))
    if missed:
        log.error("fleetctl mode: not told: %s", ", ".join(missed))
    return not missed

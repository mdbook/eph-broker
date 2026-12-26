"""fleetctl/restarts.py: restarts on request. The limits on them, and the word `respawn-request`.

Supervisor.request_restart() (fleetctl/supervise.py) queues a restart and its sweep thread carries it out. This file has
what belongs around that:

- RestartLog remembers when agents were restarted on request, in a file, so that the limits outlive this process: one
  restart per agent in interval_s, and max_per_hour on this box. A time is saved before the agent is ended. A file that
  cannot be read or saved refuses every restart, because the limits could not be kept.
- RespawnWord answers an agent's DM. An agent can only restart itself: the name comes from the bus, never from the text.
  It is first told that unsaved work will be lost. When that message can't be sent, nothing is restarted.

connect() ties both to the running parts. The word is off unless FLEETCTL_RESPAWN is on. Settings are in
docs/fleetctl.md.
"""
import json
import logging
import os
import tempfile

from fleetctl.supervise import _TRUE, _num

log = logging.getLogger("eph-broker.fleetctl.restarts")

RESPAWN_VERB = "respawn-request"
ASK_INTERVAL_S = 30.0           # an agent that asks again sooner is ignored
DEFAULT_INTERVAL_S = 1800.0
DEFAULT_MAX_PER_HOUR = 3
HOUR_S = 3600.0
FILE_NAME = "restarts.json"
WARNING = ("Your respawn-request came in. Your process will be ended and started again within the next minutes, and work "
           "that is not saved will be lost. If the restart is refused or fails you get another message.")


class RestartLog:
    """The restarts of the last hour (or interval_s, when that is longer) in the JSON file `path`: [[name, time], ...].
    For one thread, the supervisor's."""

    def __init__(self, path, interval_s=DEFAULT_INTERVAL_S, max_per_hour=DEFAULT_MAX_PER_HOUR):
        self.path, self.interval_s, self.max_per_hour = path, float(interval_s), int(max_per_hour)

    def refusal(self, name, now):
        """Why `name` must not be restarted at `now`, or ""."""
        try:
            entries = self._load()
            if any(at > now for _, at in entries):      # the clock was set back: count from now, not from the future
                entries = [[who, min(at, now)] for who, at in entries]
                self._save(entries)
        except (OSError, ValueError) as e:
            log.error("fleetctl restarts: cannot use %s, no restarts on request: %s", self.path, e)
            return "the record of earlier restarts can't be used"
        left = max((at + self.interval_s - now for who, at in entries if who == name), default=0)
        if left > 0:
            return "it was restarted on request less than %.0f min ago (%.0f min left)" % (
                self.interval_s / 60, max(1, left / 60))
        if sum(now - at < HOUR_S for _, at in entries) >= self.max_per_hour:
            return "this box already had %d restarts on request in the last hour" % self.max_per_hour
        return ""

    def add(self, name, now):
        """Save that `name` is restarted at `now`. False when that failed: then it must not be."""
        try:
            keep = max(self.interval_s, HOUR_S)
            self._save([e for e in self._load() if now - e[1] < keep] + [[name, now]])
        except (OSError, ValueError) as e:
            log.error("fleetctl restarts: cannot save %s, no restarts on request: %s", self.path, e)
            return False
        return True

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                entries = json.load(f)
        except FileNotFoundError:
            return []
        if not isinstance(entries, list) or not all(
                isinstance(e, list) and len(e) == 2 and isinstance(e[0], str)
                and type(e[1]) in (int, float) and abs(e[1]) < 1e12 for e in entries):      # False for NaN too
            raise ValueError("not a list of restarts")
        return entries

    def _save(self, entries):
        write_json(self.path, entries)


def write_json(path, data):
    """Replace the JSON file `path`, all or nothing. Raises OSError when it is not safely stored."""
    folder = os.path.dirname(path)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".restarts-", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class RespawnWord:
    """The handler of `respawn-request`. `driver` is the ClearDriver, for its bus and its request threads."""

    def __init__(self, supervisor, driver):
        self.supervisor, self.driver = supervisor, driver

    def handle(self, name):
        if not self._dm(name, WARNING):
            log.warning("fleetctl restarts: %s could not be warned, so it is not restarted", name)
            return

        def tell(start):
            # Called on the sweep thread, which must not wait for the bus.
            return lambda why: self.driver.run(lambda: self._dm(name, start + why))

        if not self.supervisor.request_restart(name, RESPAWN_VERB, refused=tell("Your respawn-request was refused: "),
                                               failed=tell("Your respawn-request was tried but did not work: ")):
            log.info("fleetctl restarts: a restart of %s is already waiting", name)

    def _dm(self, name, text):
        try:
            sent = self.driver.bus.send_dm(name, text) is True
        except Exception as e:
            log.warning("fleetctl restarts: the message to %s raised: %s", name, type(e).__name__)
            return False
        if not sent:
            log.warning("fleetctl restarts: the message to %s was not delivered", name)
        return sent


def enabled():
    return os.environ.get("FLEETCTL_RESPAWN", "").strip().lower() in _TRUE


def connect(supervisor, driver, folder):
    """Give the supervisor its limits, kept in `folder`, and the clear driver it must not cross, and register the word
    when it is on. Either part may be None (off)."""
    if supervisor is not None:
        supervisor.clears = driver
        supervisor.restarts = RestartLog(
            os.path.join(folder, FILE_NAME),
            interval_s=_num("FLEETCTL_RESTART_INTERVAL_S", DEFAULT_INTERVAL_S, 0),
            max_per_hour=_num("FLEETCTL_RESTART_MAX_PER_HOUR", DEFAULT_MAX_PER_HOUR, 1, int))
    if not enabled():
        return
    if supervisor is None or driver is None:
        log.error("fleetctl config: FLEETCTL_RESPAWN is on but needs both FLEETCTL_SUPERVISE and FLEETCTL_CLEAR, "
                  "no respawn-request")
        return
    driver.verbs.register(RESPAWN_VERB, RespawnWord(supervisor, driver).handle, min_interval_s=ASK_INTERVAL_S)

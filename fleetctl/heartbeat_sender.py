"""fleetctl/heartbeat_sender.py: send the heartbeats that fleetctl/heartbeat.py plans, and take the answers.

Every PERIOD_S a sweep goes through this host's rows, one after the other: plan one agent, send its message, pause. So
an agent's state is saved right before its message goes out, and a restart of fleetctl loses at most that one message;
the next reminder or heartbeat makes up for it. A page about a silent agent counts only once it was delivered: if
fleetctl ends before that is saved, the page comes (again) after the agent's next heartbeat without an answer. The pause
keeps the fleet from waking all at once.

ANSWERS are the request words `TASKS_COMPLETE RUN_ID` and `TASKS_DEFERRED RUN_ID` (fleetctl/verbs.py), also in
backticks, with a colon or a line break before the id, or with the agent's own name there. Text after the id is ignored.
The sender's name comes from the bus and only that agent's own episode is looked at, so nobody can answer for another
agent, and an old id changes nothing.

SILENCE: after the last reminder one page goes out with the agent's name and the age of the heartbeat, and no other
about that agent until it has answered once, was stood down, had its heartbeats off or was gone from the registry.
Nobody is restarted for it.

LEFT ALONE: temporary agents, an agent whose clear, compact, start or restart is running (it is planned again in the
next sweep), and an agent whose mode can't be told.

FAILURES: a message that can't be sent is taken back and tried again after RETRY_S, doubling up to RETRY_MAX_S, or an
agent that never got one would be paged as silent. The sweep ends there, so a hanging bus costs one time-out per sweep.
One page goes out until every such message is through, and another when an agent joins that the last page did not name:
in an outage they join one by one. State that can't be read or saved is paged in the same way; the agents it is about
get no heartbeat until it can. It is tried again right before the page, which so never names one that works by then. Two
pages about the bus, or two about the state, are at least REPAGE_S apart, also when all was well in between. A registry
that can't be read is paged once, and nothing is sent until it can: without it the bus knows no names, so no answer
could come in either.

Off by default: from_env() returns None unless FLEETCTL_HEARTBEAT is on, and it needs the clear driver, whose bus and
request words it uses. Without FLEETCTL_HEARTBEAT_LIVE it is a dry run: it logs what would be sent to whom, sends no
message and no page, and keeps its state in memory only. Settings are in docs/fleetctl.md.
"""
import copy
import logging
import math
import os
import threading
import time

from fleetctl import heartbeat, supervise
from fleetctl import mode as fleet_mode
from fleetctl.registry import RegistryLoader

log = logging.getLogger("eph-broker.fleetctl.heartbeat_sender")

COMPLETE_VERB, DEFERRED_VERB = "tasks_complete", "tasks_deferred"
# The agent's own name if it wrote that, the id, then whatever else it wrote.
ANSWER_PATTERN = r"(?s)(?:{sender}[\s`*\"':,=<(-]+)?(hb-{sender}-[0-9]+)(?:[^\w-].*)?"
PERIOD_S = 60.0
DEFAULT_PAUSE_S = 5.0
RETRY_S = 60.0
RETRY_MAX_S = 1800.0
PAGE_RETRY_S = 300.0
REPAGE_S = 1800.0           # shortest time between two pages about the bus, or about the state
FOLDER_NAME = "heartbeats"
DEFAULT_TEXT = ("Heartbeat {run_id} (fleet mode: {mode}). Look at your open work and carry on with it. When you are done, or "
                "if there is nothing to do, send me the DM `TASKS_COMPLETE {run_id}`. If you can't do it now, send me "
                "`TASKS_DEFERRED {run_id}` and you get one more reminder.")


class DryRunStore(heartbeat.HeartbeatStore):
    """Starts from what `files` has saved and keeps every change in memory."""

    def __init__(self, files):
        super().__init__()
        self.files, self._records = files, {}

    def load(self, name):
        return copy.deepcopy(self._records[name]) if name in self._records else self.files.load(name)

    def save(self, name, record):
        self._records[name] = copy.deepcopy(record)

    def names(self):
        return set(self._records) | set(self.files.names())


class HeartbeatSender:
    """`driver` is the ClearDriver, for its bus, its request words and its running clears. `modes` is a ModeSource, None
    for a fleet without modes (always normal). connect() sets `store` and `supervisor` before start()."""

    def __init__(self, loader, driver, modes=None, page=None, live=False, text_path="", pause_s=DEFAULT_PAUSE_S,
                 settings=heartbeat.Settings(), host="", clock=time.time):
        self.loader, self.driver, self.modes = loader, driver, modes
        self.page_sink = page or supervise.LogEscalation()
        self.live, self.text_path, self.pause_s = live, text_path, float(pause_s)
        self.settings, self.host, self.clock = settings, host, clock
        self.store = self.supervisor = None
        self._lock = threading.Lock()       # around every use of the store: answers come in on threads of their own
        self._unsent = {}                   # name -> (next try, wait) of an agent whose last message could not be sent
        self._pages = {}                    # subject -> when it may be paged (again); infinity: not until it is over
        self._named = {}                    # subject -> the agents still affected that its last page has named
        self._text_error = ""
        self._stop = threading.Event()
        self._thread = None

    # ---- lifecycle ----
    def start(self):
        for word, state in ((COMPLETE_VERB, heartbeat.COMPLETE), (DEFERRED_VERB, heartbeat.DEFERRED)):
            self.driver.verbs.register(word, lambda name, run_id, state=state: self.answer(name, run_id, state),
                                       pattern=ANSWER_PATTERN, loose=True, usage=word.upper() + " RUN_ID")
        self._thread = threading.Thread(target=self._loop, name="fleetctl-heartbeat", daemon=True)
        self._thread.start()

    def stop(self):
        self.driver.verbs.unregister(COMPLETE_VERB)
        self.driver.verbs.unregister(DEFERRED_VERB)
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def take_over(self, old):
        """Replace a stopped sender, before start(). An answer may still be on its way through the old one."""
        self._lock = old._lock
        if self.live == old.live:
            self._unsent, self._pages, self._named = old._unsent, old._pages, old._named

    def _loop(self):
        while not self._stop.wait(PERIOD_S):
            try:
                self.sweep()
            except Exception as e:                      # a sweep bug must never kill the thread
                log.exception("fleetctl heartbeat: sweep error: %s", e)

    # ---- one sweep ----
    def sweep(self):
        rows = self.loader.load()
        error = getattr(self.loader, "error", "")
        if error:
            self._page("registry", "the registry can't be read, no heartbeats until it can: %s" % error)
            return
        self._pages.pop("registry", None)
        for gone in set(self._unsent) - {row["name"] for row in rows}:
            del self._unsent[gone]
        with self._lock:
            heartbeat.forget_gone(self.store, [row["name"] for row in rows if row.get("temporary") is not True])
        for row in rows:
            if self._stop.is_set():
                return
            try:
                sent = self._beat(row)
            except Exception as e:                      # one agent's failure must not cost the others
                log.error("fleetctl heartbeat: the heartbeat of %s failed: %s", row["name"], type(e).__name__)
                continue
            if sent is False:
                break
            if sent and self._stop.wait(self.pause_s):
                return
        self._page_agents("bus", set(self._unsent), "messages can't be sent, trying again: %s" % (
            ", ".join(sorted(self._unsent))))
        with self._lock:
            heartbeat.recheck(self.store)
            failing = self.store.failing()
        failing = {row["name"]: failing[row["name"]] for row in rows if row["name"] in failing}
        text = "the saved state can't be used, no heartbeats until it can: %s (%s)" % (
            ", ".join(sorted(failing)), "; ".join(sorted(set(failing.values()))))
        self._page_agents("state", set(failing), text)

    def _beat(self, row):
        """Plan one agent and send what is due. True when a message went out, False when it could not be sent, None when
        there was nothing to send."""
        name, now = row["name"], self.clock()
        if row.get("temporary") is True or self._interrupted(name):
            return None
        next_at, wait = self._unsent.get(name, (0, 0))
        if now < next_at <= now + RETRY_MAX_S:          # later than that: the clock was set back
            return None
        mode = self._mode(row)
        with self._lock:
            before = heartbeat.episode_of(self.store, name)
            actions = heartbeat.plan([row], {name: mode}, self.store, now, self.settings)
        if not actions:
            self._unsent.pop(name, None)
            return None
        action = actions[0]
        what = "%s %s" % (action.kind, action.episode)
        if action.kind == heartbeat.REMIND:
            what += " (reminder %d)" % action.reminder
        if not self.live:
            log.info("fleetctl heartbeat: dry run: would send to %s: %s",
                     "the page target" if action.kind == heartbeat.ESCALATE else name, what)
        elif not self._deliver(action, mode, before, now):
            with self._lock:
                heartbeat.put_back(self.store, action, before)
            wait = min(wait * 2 or RETRY_S, RETRY_MAX_S)
            self._unsent[name] = (now + wait, wait)
            log.warning("fleetctl heartbeat: %s: could not send %s, next try in %.0fs", name, what, wait)
            return False
        if action.kind == heartbeat.ESCALATE:
            with self._lock:
                heartbeat.escalation_sent(self.store, name)
        if self.live:
            self._unsent.pop(name, None)
            log.info("fleetctl heartbeat: %s: sent %s", name, what)
            return True
        return None

    def _interrupted(self, name):
        return self.driver.busy(name) or (self.supervisor is not None and self.supervisor.restarting(name))

    def _mode(self, row):
        """The agent's mode, or None when it can't be told: the plan then logs that and leaves the agent alone."""
        if self.modes is None:
            return fleet_mode.DEFAULT_MODE
        mode, error = self.modes.for_row(row)
        return None if error and mode == fleet_mode.DEFAULT_MODE else mode

    def _deliver(self, action, mode, before, now):
        name = action.name
        try:
            if action.kind == heartbeat.ESCALATE:
                return self.page_sink.escalate(
                    "HEARTBEAT%s: %s has not answered for %d min, after %d reminders; not restarting it" % (
                        " on " + self.host if self.host else "", name, (now - before["fired_at"]) // 60,
                        action.reminder), "heartbeat:" + name) is True
            text = self._template().replace("{name}", name).replace("{run_id}", action.episode).replace("{mode}", mode)
            return self.driver.bus.send_dm(name, text) is True
        except Exception as e:
            log.warning("fleetctl heartbeat: the message for %s raised: %s", name, type(e).__name__)
            return False

    def _template(self):
        """The text of the template file as it is now, or DEFAULT_TEXT when it can't be used. Logs each problem once."""
        if not self.text_path:
            return DEFAULT_TEXT
        text, error = "", ""
        try:
            with open(self.text_path, encoding="utf-8") as f:
                text = f.read().strip()
            if "{run_id}" not in text:                  # nobody could answer it
                error = "it has no {run_id}"
        except (OSError, ValueError) as e:
            error = getattr(e, "strerror", None) or type(e).__name__
        if error and error != self._text_error:
            log.error("fleetctl heartbeat: cannot use the text in %s, using the default: %s", self.text_path, error)
        self._text_error = error
        return DEFAULT_TEXT if error else text

    def _page_agents(self, subject, agents, text):
        """Page a problem that `agents` (a set, empty when it is over) have: when one of them was not in the last page,
        and at most every REPAGE_S. That time runs on when the problem is over, so one that comes and goes can't page
        more."""
        named = self._named[subject] = self._named.get(subject, set()) & agents
        if agents - named and self._page(subject, text, REPAGE_S):
            self._named[subject] = agents

    def _page(self, subject, text, again_s=math.inf):
        """Page a problem once until it is over, or at most every `again_s`. True when it was delivered now. An
        undelivered page is sent again after PAGE_RETRY_S."""
        now = self.clock()
        if now < self._pages.get(subject, 0) <= now + again_s:      # later than that: the clock was set back
            return False
        text = "fleetctl heartbeat%s: %s" % (" on " + self.host if self.host else "", text)
        try:
            if self.live:
                delivered = self.page_sink.escalate(text, "heartbeat-" + subject) is True
            else:
                delivered = True
                log.error("fleetctl heartbeat: dry run: would page: %s", text)
        except Exception as e:
            log.warning("fleetctl heartbeat: the page about the %s raised: %s", subject, type(e).__name__)
            delivered = False
        self._pages[subject] = now + (again_s if delivered else PAGE_RETRY_S)
        return delivered

    # ---- the request words' handler ----
    def answer(self, name, run_id, state):
        with self._lock:
            taken = heartbeat.answer(self.store, name, run_id, state, self.clock())
        if taken:
            log.info("fleetctl heartbeat: %s answered: %s", name, state)
        else:
            log.info("fleetctl heartbeat: ignored an answer from %s that fits no open heartbeat of its own", name)


# ---- config ----
def _on(key):
    return os.environ.get(key, "").strip().lower() in supervise._TRUE


def enabled():
    return _on("FLEETCTL_HEARTBEAT")


def from_env(driver):
    """The configured HeartbeatSender, or None when FLEETCTL_HEARTBEAT is off (the default) or there is no clear driver.
    Call connect() and then start()."""
    if not enabled():
        return None
    if driver is None:
        log.error("fleetctl config: FLEETCTL_HEARTBEAT is on but needs FLEETCTL_CLEAR and FLEETCTL_BUS to take the "
                  "answers, no heartbeats")
        return None
    return HeartbeatSender(RegistryLoader(), driver, modes=fleet_mode.from_env(),
                           page=supervise.escalation_from_env(key="FLEETCTL_HEARTBEAT_PAGE_TO"),
                           live=_on("FLEETCTL_HEARTBEAT_LIVE"),
                           text_path=os.environ.get("FLEETCTL_HEARTBEAT_TEXT_PATH", "").strip(),
                           pause_s=supervise._num("FLEETCTL_HEARTBEAT_PAUSE_S", DEFAULT_PAUSE_S, 0),
                           host=os.environ.get("BROKER_HOST", "").strip())


def connect(sender, supervisor, folder, old=None):
    """Give the sender, when there is one, its state in `folder` and the supervisor whose restarts it must not cross (or
    None). `old` is the sender that a reload replaces."""
    if sender is None:
        return
    files = heartbeat.FileHeartbeatStore(os.path.join(folder, FOLDER_NAME))
    sender.store = files if sender.live else DryRunStore(files)
    sender.supervisor = supervisor
    if old is not None:
        sender.take_over(old)


def start_from_env(driver, supervisor, folder):
    """Build and start the sender when enabled. Returns it, or None (off, or misconfigured)."""
    sender = from_env(driver)
    if sender is not None:
        connect(sender, supervisor, folder)
        sender.start()
        log.info("fleetctl heartbeat started (%s)", "live" if sender.live else "dry run, nothing is sent")
    return sender

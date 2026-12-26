"""fleet_launcher.py: start a ticket's interactive agent on another box, through that box's control plane.

On with LAUNCHER_BACKEND=fleet. LAUNCHER_FLEET_HOST names the box, FLEET_CONTROL_PLANES has its address, and the requests
are signed (fleetctl/fleet_api.py). app.Broker decides whether a ticket gets an agent and calls add(). From there:

- A start is journaled, with its request id and its whole text, before it is sent. The other box acts on an id only once,
  so after a lost answer or a broker restart the same request can be asked about, and sent again if it never arrived.
- tick() follows each start on a thread until it is ok, refused or unclear, and then calls `finished`. That call can come
  twice when the broker stops right after it.
- A start that waited, or that has to be sent again, first asks `unwanted` whether the ticket still wants an agent. Only
  one that was never sent is called off without a word. One that was sent may have arrived, whatever the box says later, so
  it ends as unclear: when the ticket no longer wants it, when the box has the agent but no record of the request, and when
  the box refuses it as it is sent again. That last one is only a refusal when every earlier try was turned down (503).
- 24 hours of failures in a row end a start, and so do 24 hours of `running`.

Nothing here runs the local launcher script: a box that doesn't answer is asked again.
"""
import hashlib
import json
import logging
import os
import re
import threading
import time

from coalescer import UNREAD_MAX_AGE, unread_delay
from fleetctl import boxes, fleet_api

log = logging.getLogger("eph-broker.fleet_launcher")

STATE_KEY = "fleet_launches"
OK, REFUSED, UNCLEAR = "ok", "refused", "unclear"
POLL_S = 5
RECHECK_S = 30              # a start not sent by then asks for its ticket and the box's sessions again
ARRIVES_S = 2 * fleet_api.MAX_AGE_S     # after this long the box refuses a request that is still on its way
SILENT_S = 30               # after a failed sessions() the box counts as silent for so long, and nobody waits for it
ALERT_AFTER = 5             # failed tries, a few minutes
RUNNING_MAX_S = 24 * 3600   # a start that is still `running` by then ends as unclear
REASON_MAX = 1000           # characters of the box's reason. The steps for freeing a bot name by hand have to fit.
BUS_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
# The box answers these before it does anything.
NOT_DONE = {400: "the box did not accept the request", 403: "the box does not allow `start` (FLEETCTL_API_ACTIONS)",
            404: "the box has no such address (are /fleet/v1/sessions and /fleet/v1/requests/ forwarded?)",
            409: "the box knows the request id already",
            413: "the ticket's text is too long for the box"}
TURNED_DOWN = (404, 503)    # a try that got one of these, and was not the end of the start, did nothing on the box
NO_RECORD = "answers 404 for the request (is /fleet/v1/requests/ forwarded?)"


def settings():
    """None for LAUNCHER_BACKEND=script, else (host, harness). RuntimeError for anything unusable: a typo must not start
    agents with the local script."""
    backend = os.environ.get("LAUNCHER_BACKEND", "").strip() or "script"
    if backend == "script":
        return None
    if backend != "fleet":
        raise RuntimeError("LAUNCHER_BACKEND must be script or fleet, refusing to start")
    host = os.environ.get("LAUNCHER_FLEET_HOST", "").strip()
    if not host:
        raise RuntimeError("LAUNCHER_BACKEND=fleet needs LAUNCHER_FLEET_HOST, refusing to start")
    return host, os.environ.get("LAUNCHER_FLEET_HARNESS", "").strip() or "claude-code"


class FleetLauncher:
    """`lock` is the scheduler lock and guards `jobs` (ticket key -> start). `store` is the journal or None.
    unwanted(key, names) gives a reason not to start, or None, and raises when the ticket can't be read.
    finished(key, job, outcome, reason, bus_name): the outcome is None when the start was called off."""

    def __init__(self, host, harness, lock, store, unwanted, finished, alert):
        self.host, self.harness, self.lock, self.store = host, harness, lock, store
        self._unwanted, self._finished, self._alert = unwanted, finished, alert
        self.thread = None                  # the last pass (tests join it)
        self._silent_at = 0                 # when sessions() last got no answer
        self._asking = threading.Lock()   # held by the one caller of sessions() that asks the box
        self._outage = None                 # None: the last sessions() was answered. Else is ops told: "due" or "told"
        self.reload()
        for box in sorted({host, *(job["host"] for job in self.jobs.values())}):
            try:
                boxes.client(box)
            except ValueError as e:
                log.warning("fleet launcher: no agent can be started or followed on %s: %s", box, e)

    def reload(self):
        """Take the starts from the journal, at startup and after an intake was rolled back."""
        self.jobs = self.store.get(STATE_KEY, {}) if self.store is not None else {}

    def sessions(self):
        """The names of the agents on the box, or None when it can't be asked. One failed question answers for every
        ticket in the next SILENT_S: each would wait for the timeout. While one caller asks, the box counts as silent for
        the others."""
        if not self._asking.acquire(blocking=False):
            return None
        try:
            if 0 <= time.time() - self._silent_at < SILENT_S:
                return None
            names = boxes.sessions(boxes.client(self.host))
            self._outage = None
            return names
        except (ValueError, fleet_api.FleetApiError) as e:
            self._silent_at, self._outage = time.time(), "due"
            log.warning("fleet launcher: cannot ask %s for its sessions: %s", self.host, e)
            return None
        finally:
            self._asking.release()

    def outage_alert(self):
        """For a ticket that sessions() gave None: True when its alert is the one for this silent period, False when
        that one is out already, None when no question failed and the box was only being asked. Hold the lock."""
        if self._outage is None:
            return None
        due, self._outage = self._outage == "due", "told"
        return due

    def add(self, key, evt, name, folder, prompt):
        """Journal a start. The caller holds the lock, and its transaction ends before a tick can send anything."""
        now = time.time()
        event = hashlib.sha256(json.dumps([evt, now], sort_keys=True, default=str).encode()).hexdigest()[:16]
        request = {"request_id": "ticket-%s-%s" % (key.rsplit(":", 1)[-1], event), "name": name, "harness": self.harness,
                   "folder": folder, "prompt": prompt}
        self._put(key, {"host": self.host, "request": request, "at": now, "sends": 0, "sent_at": 0, "fails": 0,
                        "next_at": 0})
        return request["request_id"]

    def tick(self):
        """Follow the starts that are due, on a thread. During a drain only those that were sent."""
        with self.lock:
            if not self.jobs or (self.thread is not None and self.thread.is_alive()):
                return
            if self.store is not None and self.store.error:
                return
            draining, now = self.store is not None and self.store.get("draining", False), time.time()
            due = [k for k, job in self.jobs.items() if job["next_at"] <= now and (job["sends"] or not draining)]
            if due:
                self.thread = threading.Thread(target=self._pass, args=(due,), name="fleet-launcher", daemon=True)
                self.thread.start()

    def _put(self, key, job, save=True):
        """Hold the lock. `job` None removes it."""
        jobs = {k: v for k, v in self.jobs.items() if k != key}
        if job is not None:
            jobs[key] = job
        if save and self.store is not None:
            self.store.put(STATE_KEY, jobs)
        self.jobs = jobs

    def _pass(self, keys):
        for key in keys:
            with self.lock:
                job = dict(self.jobs.get(key) or {})
            if not job:                     # gone with a reload()
                continue
            since = [job.get(k) for k in ("failed_at", "running_at")]
            try:
                try:
                    done = self._step(key, job)
                except Exception as e:      # FleetApiError and ValueError never quote the box
                    known = isinstance(e, (fleet_api.FleetApiError, ValueError))
                    done = self._failed(key, job, str(e) if known else type(e).__name__)
                if done is not None:
                    log.info("fleet launcher: start of %s on %s: %s: %r", job["request"]["name"], job["host"],
                             done[0] or "called off", done[1])      # %r: the box may have written the reason
                    self._finished(key, job, *done)
                # The two 24 hour limits have to count on over a broker restart.
                moved = since != [job.get(k) for k in ("failed_at", "running_at")]
                with self.lock:
                    self._put(key, None if done is not None else job, save=done is not None or moved)
            except Exception as e:          # the journal: the start is still in it
                log.error("fleet launcher: %s stays as it was: %s", key, type(e).__name__)

    def _step(self, key, job):
        """One look at a start. (outcome, reason, bus name) when it is over, None while it goes on."""
        client, request, now = boxes.client(job["host"]), job["request"], time.time()
        answer = None
        if job["sends"]:
            try:
                answer = client.request(request["request_id"])
            except fleet_api.FleetApiError as e:
                if e.status != 404:
                    raise
        if answer is None:                  # never sent, or it did not arrive
            if job["sends"] or now - job["at"] > RECHECK_S:
                names = boxes.sessions(client)
                if job["sends"] and request["name"] in names:
                    return UNCLEAR, "the box lists the agent, but it " + NO_RECORD, None
                why = self._unwanted(key, names)
                if why and now - job["sent_at"] > ARRIVES_S:
                    if job["sends"]:                # it may have arrived and only the answer got lost
                        return UNCLEAR, "%s, and the box %s" % (why, NO_RECORD), None
                    return None, why, None
                if why:
                    job.update(fails=0, failed_at=0, next_at=now + POLL_S)
                    return None
            # `turned_down` is about the last try and is saved as False before it goes out. So a try whose answer was lost,
            # also with a broker that stopped, counts as one that may have started the agent.
            job.update(sends=job["sends"] + 1, sent_at=now, turned_down=False,
                       may_run=bool(job.get("may_run") or (job["sends"] and not job.get("turned_down"))))
            with self.lock:
                self._put(key, dict(job))
            try:
                answer = client.start(**request)
            except fleet_api.FleetApiError as e:
                # After an earlier try a 404 or 409 says nothing about that one. Once the box said `running` it's over.
                if e.status in NOT_DONE and (job["sends"] == 1 or job.get("running_at") or e.status not in (404, 409)):
                    return self._refused(job, NOT_DONE[e.status])
                job["turned_down"] = e.status in TURNED_DOWN
                raise
        outcome, reason, bus_name = (answer.get(k) for k in ("outcome", "reason", "bus_name"))
        if outcome in (OK, REFUSED, UNCLEAR):
            if bus_name is not None and not (isinstance(bus_name, str) and BUS_NAME.fullmatch(bus_name)):
                log.warning("fleet launcher: %s sent an unusable bus name for %s: %.200r", job["host"], request["name"],
                            bus_name)
                bus_name = None
            if outcome == REFUSED:
                return self._refused(job, str(reason)[:REASON_MAX])
            return outcome, str(reason)[:REASON_MAX], bus_name
        if outcome != "running":
            raise ValueError("the box sent no outcome")
        job.update(fails=0, failed_at=0, running_at=job.get("running_at") or now, next_at=now + POLL_S)
        if now - job["running_at"] >= RUNNING_MAX_S:
            return UNCLEAR, "still running after %d hours" % (RUNNING_MAX_S // 3600), None
        return None

    @staticmethod
    def _refused(job, why):
        """The end of a start that the box refused. When a try before the last one said `running` or got no answer, the
        agent may run from that one, and may be why this one was refused."""
        if job.get("may_run"):
            return UNCLEAR, ("an earlier try may have started it, and the box refused the start as it was sent again: "
                             + why), None
        return REFUSED, why, None

    def _failed(self, key, job, why):
        now = time.time()
        job.update(fails=job["fails"] + 1, failed_at=job.get("failed_at") or now)
        if now - job["failed_at"] >= UNREAD_MAX_AGE:
            return UNCLEAR if job["sends"] else REFUSED, "no usable answer for %d hours (%s)" % (
                UNREAD_MAX_AGE // 3600, why), None
        job["next_at"] = now + unread_delay(job["fails"])
        log.warning("fleet launcher: start of %s on %s, failed try %d: %s", job["request"]["name"], job["host"],
                    job["fails"], why)
        if job["fails"] == ALERT_AFTER:
            try:
                self._alert("the start of %s on %s can't be followed (%s). The broker keeps trying."
                            % (job["request"]["name"], job["host"], why), subject="fleet-launch:" + key)
            except Exception as e:          # it must not undo the delay above
                log.warning("fleet launcher: the alert for %s failed: %s", key, type(e).__name__)
        return None

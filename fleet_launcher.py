"""fleet_launcher.py: start a ticket's interactive agent on another box, through that box's control plane.

On with LAUNCHER_BACKEND=fleet. LAUNCHER_FLEET_HOST names the box, FLEET_CONTROL_PLANES has its address, and the requests
are signed (fleetctl/fleet_api.py). app.Broker decides whether a ticket gets an agent and calls add(). From there:

- A start is journaled, with its request id and its whole text, before it is sent. The other box acts on an id only once,
  so after a lost answer or a broker restart the same request can be asked about, and sent again if it never arrived.
- tick() follows each start on a thread until it is ok, refused or unclear, and then calls `finished`. That call can come
  twice when the broker stops right after it.
- A start that waited, or that has to be sent again, first asks `unwanted` whether the ticket still wants an agent.

Nothing here runs the local launcher script: a box that doesn't answer is asked again.
"""
import hashlib
import json
import logging
import os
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
ALERT_AFTER = 5             # failed tries, a few minutes
# The box answers these before it does anything.
NOT_DONE = {400: "the box did not accept the request", 403: "the box does not allow `start` (FLEETCTL_API_ACTIONS)",
            404: "the box has no such address (is /fleet/v1/sessions forwarded?)",
            409: "the box knows the request id already",
            413: "the ticket's text is too long for the box"}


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
        self.reload()

    def reload(self):
        """Take the starts from the journal, at startup and after an intake was rolled back."""
        self.jobs = self.store.get(STATE_KEY, {}) if self.store is not None else {}

    def sessions(self):
        """The names of the agents on the box, or None when it can't be asked."""
        try:
            return boxes.sessions(boxes.client(self.host))
        except (ValueError, fleet_api.FleetApiError) as e:
            log.warning("fleet launcher: cannot ask %s for its sessions: %s", self.host, e)
            return None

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
            try:
                try:
                    done = self._step(key, job)
                except Exception as e:      # FleetApiError and ValueError never quote the box
                    known = isinstance(e, (fleet_api.FleetApiError, ValueError))
                    done = self._failed(key, job, str(e) if known else type(e).__name__)
                if done is not None:
                    log.info("fleet launcher: start of %s on %s: %s: %s", job["request"]["name"], job["host"],
                             done[0] or "called off", done[1])
                    self._finished(key, job, *done)
                with self.lock:
                    self._put(key, None if done is not None else job, save=done is not None)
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
                why = self._unwanted(key, boxes.sessions(client))
                if why and now - job["sent_at"] > ARRIVES_S:
                    return None, why, None
                if why:
                    job["next_at"] = now + POLL_S
                    return None
            job.update(sends=job["sends"] + 1, sent_at=now)
            with self.lock:
                self._put(key, dict(job))
            try:
                answer = client.start(**request)
            except fleet_api.FleetApiError as e:
                # After an earlier try a 404 or 409 says nothing about that one.
                if e.status in NOT_DONE and (job["sends"] == 1 or e.status not in (404, 409)):
                    return REFUSED, NOT_DONE[e.status], None
                raise
        outcome, reason, bus_name = (answer.get(k) for k in ("outcome", "reason", "bus_name"))
        if outcome in (OK, REFUSED, UNCLEAR):
            return outcome, str(reason)[:500], bus_name if isinstance(bus_name, str) else None
        if outcome != "running":
            raise ValueError("the box sent no outcome")
        job.update(fails=0, next_at=now + POLL_S)
        return None

    def _failed(self, key, job, why):
        now = time.time()
        job["fails"] += 1
        if now - job["at"] >= UNREAD_MAX_AGE:
            return UNCLEAR if job["sends"] else REFUSED, "no usable answer for %d hours (%s)" % (
                UNREAD_MAX_AGE // 3600, why), None
        job["next_at"] = now + unread_delay(job["fails"])
        log.warning("fleet launcher: start of %s on %s, failed try %d: %s", job["request"]["name"], job["host"],
                    job["fails"], why)
        if job["fails"] == ALERT_AFTER:
            self._alert("the start of %s on %s can't be followed (%s). The broker keeps trying."
                        % (job["request"]["name"], job["host"], why), subject="fleet-launch:" + key)
        return None

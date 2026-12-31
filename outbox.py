#!/usr/bin/env python3
"""outbox.py: keep a finished result until its ticket comment has posted.

A worker's summary exists only in the broker once the worker is gone, so a tracker outage at that moment used to
lose it. ResultOutbox writes the comment to the journal (broker_state, key "result_comments") BEFORE the first
try and drops it only after the tracker took it. A failed post is retried after RETRY_DELAYS_S, then hourly.
ALERT_AFTER failed tries alert ops, once: an alert that was not delivered is repeated with the next try.

Delivery is at-least-once: a restart between a successful post and its removal posts the comment again. Without a
journal (tests, no state path) the queue is in memory only. Nothing here raises into the worker path.
"""
import logging
import threading
import time
import uuid

import notify

log = logging.getLogger("eph-broker.outbox")

STATE_KEY = "result_comments"
RETRY_DELAYS_S = (60, 300, 900, 3600)   # the last one repeats until the comment posts
ALERT_AFTER = 3                         # failed tries, so about six minutes into an outage


class ResultOutbox:
    """send(ref, body, run_id) posts one comment: False (or an exception) means it did not post, None is a sink
    that gives no answer and counts as posted. alert(text, subject=...) returns True only on delivery."""

    def __init__(self, send, alert, clock=time.time):
        self._send, self._alert, self._clock = send, alert, clock
        self._store = None
        self._lock = threading.Lock()      # guards _items and _busy; never held across a send
        self._items = {}                   # id -> {ref, body, run_id, queued_at, failed, next_at, alerted}
        self._busy = set()                 # ids being sent right now
        self.thread = None                 # the last retry pass (tests join it)

    def attach(self, store):
        """Use this journal, and pick up what an earlier broker process still owed."""
        with self._lock:
            self._store = store
            if store is not None:
                self._items = {**store.get(STATE_KEY, {}), **self._items}

    def pending(self):
        with self._lock:
            return {k: dict(v) for k, v in self._items.items()}

    def sending(self):
        """Whether a comment is on its way now: a restart here could post it twice. One that waits for its next try is safe."""
        with self._lock:
            return bool(self._busy)

    def post(self, ref, body, run_id):
        """Journal the comment, then try it once now. True when it posted."""
        item_id, now = uuid.uuid4().hex, self._clock()
        with self._lock:
            self._items[item_id] = {"ref": ref, "body": body, "run_id": run_id, "queued_at": now,
                                    "failed": 0, "next_at": now, "alerted": False}
            self._busy.add(item_id)
            self._save()
        return self._try(item_id)

    def tick(self):
        """Start a retry pass when a comment is due. Sends run in their own thread: the caller is the scheduler."""
        with self._lock:
            now = self._clock()
            due = [k for k, v in self._items.items() if k not in self._busy and v["next_at"] <= now]
            if not due or (self.thread is not None and self.thread.is_alive()):
                return
            self._busy.update(due)
        self.thread = threading.Thread(target=self._retry, args=(due,), name="result-outbox", daemon=True)
        self.thread.start()

    def _retry(self, ids):
        for item_id in ids:
            self._try(item_id)

    def _try(self, item_id):
        with self._lock:
            item = dict(self._items[item_id])
        body = item["body"]
        if item["failed"]:                 # it may land after a newer run's comment, so say when it is from
            stamp = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(item["queued_at"]))
            body = f"<p><i>Posted late: this result is from {stamp}.</i></p>{body}"
        try:
            posted = self._send(item["ref"], body, item["run_id"]) is not False
        except Exception as e:
            log.warning("result outbox: comment on %s raised run_id=%s: %s", item["ref"], item["run_id"], e)
            posted = False
        if not posted:
            item["failed"] += 1
            delay = RETRY_DELAYS_S[min(item["failed"], len(RETRY_DELAYS_S)) - 1]
            item["next_at"] = self._clock() + delay
            log.warning("result outbox: comment on %s not posted run_id=%s (try %d), next try in %ds",
                        item["ref"], item["run_id"], item["failed"], delay)
            if item["failed"] >= ALERT_AFTER and not item["alerted"]:
                item["alerted"] = self._alert_ops(item)
        with self._lock:
            if posted:
                self._items.pop(item_id, None)
            else:
                self._items[item_id] = item
            self._busy.discard(item_id)
            self._save()
        return posted

    def _alert_ops(self, item):
        try:
            return notify.delivered(self._alert(
                f"result of run {item['run_id']} is not on {item['ref']}: the tracker refused the comment "
                f"{item['failed']} times. The broker keeps the result and tries again every hour.",
                subject=f"result-comment:{item['ref']}"))
        except Exception as e:
            log.warning("result outbox: alert for %s raised: %s", item["ref"], e)
            return False

    def _save(self):
        """Caller holds the lock. A journal failure is logged and the comment stays queued in memory."""
        if self._store is None:
            return
        try:
            self._store.put(STATE_KEY, self._items)
        except Exception as e:
            log.error("result outbox: could not journal %d comment(s): %s", len(self._items), e)

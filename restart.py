"""restart.py: the restart from the Settings page. It loses no work: the broker takes nothing new, waits for the runs that
are working, and leaves. The service manager of the host starts it again.

While it waits the broker is paused like by hand (Broker.set_drain), so new tickets and the waiting ones stay in the journal.
The next process ends the pause, unless somebody had paused the broker before. Until the broker decides to leave, a restart
can be cancelled, and Resume cancels it too.

Without a journal (BROKER_STATE_PATH) the queue is only in memory: the page says how many waiting tickets a restart loses.
Without a service manager that starts the broker again there is no button. BROKER_RESTART_BUTTON decides what the broker can't
find out: auto asks systemd, on trusts the host (a container with a restart policy), off never offers it.
"""
import logging
import math
import os
import re
import subprocess
import threading
import time
import uuid

import cd
from broker_state import StateError

log = logging.getLogger("eph-broker.restart")

EXIT_CODE = 75                          # not 0: Restart=on-failure starts a service again only after a failure
MANAGER_TTL_S = 60                      # how long the answer of systemd counts, a unit can change under a running broker


# ---------------------------------------------------------------- who starts it again

def _unit(cgroup):
    """(the systemd unit of this process, whether it is one of a user), from the text of /proc/self/cgroup."""
    path = next((line.split(":", 2)[2] for line in cgroup.splitlines() if line.startswith(("0::", "1:name=systemd:"))), "")
    parts = [p for p in path.split("/") if p.endswith(".service")]
    if not parts:
        return "", False
    return parts[-1], len(parts) > 1 and parts[-2].startswith("user@")


def _starts_again(shown, pid):
    """Whether systemd starts a unit again that leaves with EXIT_CODE, by the answer of `systemctl show`."""
    said = dict(line.split("=", 1) for line in shown.splitlines() if "=" in line)
    codes = lambda name: re.findall(r"\d+", said.get(name, ""))
    if said.get("MainPID") != str(pid) or str(EXIT_CODE) in codes("RestartPreventExitStatus"):
        return False
    return said.get("Restart") == "always" or (
        said.get("Restart") == "on-failure" and str(EXIT_CODE) not in codes("SuccessExitStatus"))


def _systemd_starts_again():
    try:
        with open("/proc/self/cgroup", encoding="utf-8") as f:
            unit, user = _unit(f.read())
        if not unit:
            return False
        shown = subprocess.run(["systemctl", *(["--user"] if user else []), "show", unit, "-p",
                                "MainPID,Restart,RestartPreventExitStatus,SuccessExitStatus"],
                               capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        log.info("restart: systemd could not be asked: %s", type(e).__name__)
        return False
    return shown.returncode == 0 and _starts_again(shown.stdout, os.getpid())


# ---------------------------------------------------------------- the restart

class Restart:
    """What Broker.restart is. `stop` ends the HTTP server, main() sets it and leaves with EXIT_CODE after it."""

    def __init__(self, broker):
        self.broker, self.boot = broker, uuid.uuid4().hex
        self.going = None                   # {"by", "at", "was_paused"} while one waits for the running work
        self.leaving = False                # decided: it can't be cancelled any more
        self.stop = None
        self._manager = (float("-inf"), False)

    def resume(self):
        """At the start: a restart that was asked for has happened. End the pause that belonged to it."""
        state = self.broker.state
        asked = state.get("restart") if state else None
        if asked:
            with state.atomic():
                state.put("restart", None)
                if not asked.get("was_paused"):
                    state.put("draining", False)
            log.info("restart: done, asked for by %s", asked.get("by") or "-")

    def possible(self):
        """Whether something starts the broker again after it left."""
        mode = os.getenv("BROKER_RESTART_BUTTON", "").strip().lower() or "auto"
        if mode != "auto":
            return mode == "on"
        at, answer = self._manager
        if time.monotonic() - at > MANAGER_TTL_S:
            answer = _systemd_starts_again()
            self._manager = time.monotonic(), answer
        return answer

    def _working(self):
        """The subjects a restart waits for. Caller holds coalescer.lock."""
        return [key for key, w in self.broker.coalescer.live.items() if w["state"] != "parking"]

    def _busy(self):
        """Whether anything would be cut off now. Caller holds coalescer.lock."""
        b = self.broker
        threads = [*b.adapter._threads.values(), b.notice_thread, b._cd_retry_thread]
        return bool(b.coalescer.live or b._canary_active or b._cd_retry_sending or cd.busy() or b.adapter.results.sending()
                    or any(t is not None and t.is_alive() for t in threads))

    def _minutes_left(self, keys):
        """How long the longest of these runs can still take, None when no run can tell."""
        now, left = time.time(), []
        for key in keys:
            worker, live = self.broker.adapter._workers.get(key), self.broker.coalescer.live[key]
            started, limit = getattr(worker, "turn_started", None), getattr(worker, "turn_wall_clock", None)
            if started and limit:
                left.append(started + limit - now)
            elif live["state"] == "open_idle":
                left.append(live["expire"] - now)       # it only waits for a follow-up
        return max(1, math.ceil(max(left) / 60)) if left else None

    def status(self):
        b, possible = self.broker, self.possible()      # asks systemd, so not under the lock
        with b.coalescer.lock:
            working = self._working()
            waiting = len(b.coalescer.pending) + len(b._kept_events)
            return {"ok": True, "boot": self.boot, "possible": possible, "saved": b.state is not None,
                    "going": self.going is not None, "leaving": self.leaving, "runs": len(working),
                    "minutes": self._minutes_left(working), "waiting": waiting}

    def start(self, user):
        if not self.possible():
            return 409, {"ok": False, "error": "nothing on this host starts the broker again, so restart it there"}
        b = self.broker
        with b.coalescer.lock:
            if self.going is None:
                try:
                    was = bool(b.state.get("draining", False)) if b.state else b.coalescer.stopped
                    asked = {"by": str(user)[:64], "at": time.time(), "was_paused": was}
                    if b.state:
                        with b.state.atomic():
                            b.state.put("restart", asked)
                            b.set_drain(True)
                    else:
                        b.coalescer.stopped = True
                except StateError as e:
                    return 409, {"ok": False, "error": "the queue can't be saved now: %s" % e}
                self.going = asked
                log.warning("restart: asked for by %s, %d run(s) are left", asked["by"], len(self._working()))
        return 200, self.status()

    def cancel(self):
        b = self.broker
        with b.coalescer.lock:
            if self.leaving:
                return 409, {"ok": False, "error": "it is too late to cancel, the broker restarts now"}
            if self.going is None:
                return 200, self.status()
            asked = self.going
            try:
                if not b.state:
                    b.coalescer.stopped = asked["was_paused"]
                    self.going = None
                elif asked["was_paused"]:
                    self.by_hand(False)                  # the pause from before stays
                else:
                    b.set_drain(False)                   # ends this restart too
            except StateError as e:
                return 409, {"ok": False, "error": str(e)}
            log.warning("restart: cancelled")
        return 200, self.status()

    def by_hand(self, paused):
        """Broker.set_drain asks here first. A pause while a restart waits outlives it, and a resume ends it. Caller holds
        coalescer.lock and, with it, one transaction of the journal."""
        if self.leaving and not paused:
            raise StateError("the broker restarts now")
        if self.going is None:
            return
        asked = {**self.going, "was_paused": True} if paused else None
        self.broker.state.put("restart", asked)
        self.going = asked

    def tick(self):
        """Leave once nothing runs any more. Called on every tick of the broker."""
        b = self.broker
        with b.coalescer.lock:
            if self.going is None or self.leaving or self._busy() or b.state and b.state.error:
                return
            b.coalescer._save_pending()
            self.leaving = True
        log.warning("restart: nothing runs any more, leaving with code %d so that the service manager starts the broker again",
                    EXIT_CODE)
        if self.stop is not None:
            threading.Thread(target=self.stop, name="restart", daemon=True).start()

    def leave(self):
        """The last step of main(). Threads that never end must not hold up the exit."""
        logging.shutdown()
        os._exit(EXIT_CODE)


def answer(broker, body, user, may_roles):
    """POST /actions/setup-restart {"do": "start" or "cancel"}."""
    do = body.get("do")
    if do not in ("start", "cancel"):
        return 400, {"ok": False, "error": "do must be start or cancel"}
    return broker.restart.start(user) if do == "start" else broker.restart.cancel()

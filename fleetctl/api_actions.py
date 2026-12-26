"""fleetctl/api_actions.py: start, stop, clear and restart an agent for a signed request from another box.

fleetctl/service.py checks the signature (fleetctl/fleet_api.py) and hands the request on to post() and get() here. Only the
actions in FLEETCTL_API_ACTIONS are taken, none by default.

- Each request has an id from its caller. It is saved, one file per id in `api-requests` in the state folder, before
  anything is done. The same id again only returns what is saved, also after a restart. The files are never deleted here,
  because a forgotten id could act twice.
- post() answers at once and a thread does the work. The outcome is `running`, `ok`, `refused` (nothing was done, or a
  failed start was undone; a clear says in its reason how far it got) or `unclear` (it may have been done, or something
  is left, and the reason says how to finish it). A saved `running` that no thread of this process works on was cut off,
  so it reads `unclear`.
- The work goes through the same calls as the request words and `fleetctl start`: ClearDriver.handle(),
  Supervisor.request_restart() and the Launcher, with all their checks and limits.
- A start takes names, a folder and the prompt's text. Any other field refuses it, so no command and no variable can come
  in. The text is kept in a private file in `api-prompts` until the agent is stopped.

The log has the key's name, the action, the agent and the outcome, never the prompt.
"""
import hashlib
import json
import logging
import os
import queue
import re
import threading
import time

from fleetctl import fleet_api, launcher
from fleetctl.leases import LeaseError
from fleetctl.registry import RegistryError
from fleetctl.restarts import write_json

log = logging.getLogger("eph-broker.fleetctl.api_actions")

START, STOP, CLEAR, RESTART = ACTIONS = ("start", "stop", "clear", "restart")
RUNNING, OK, REFUSED, UNCLEAR = "running", "ok", "refused", "unclear"
MAX_BODY_BYTES = 256 * 1024
MAX_RUNNING = 16
RESTART_WAIT_S = 900.0      # the supervise loop restarts one agent per sweep, so a request can wait for a few of them
START_FIELDS = {"id", "name", "harness", "folder", "prompt", "model", "effort", "slice"}
START_REQUIRED = {"id", "name", "harness", "folder", "prompt"}
CUT_OFF = "it was cut off or its outcome could not be saved, so it may have been done"
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{7,63}")
_AGENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.@-]{0,63}")
_ROUTE = re.compile(re.escape(fleet_api.SESSIONS_PATH) + r"(?:/([^/]+)/(stop|clear|restart))?")


def allowed_from_env():
    """The actions in FLEETCTL_API_ACTIONS. None at all when one of them is unknown."""
    names = set(os.environ.get("FLEETCTL_API_ACTIONS", "").replace(",", " ").split())
    if names - set(ACTIONS):
        log.error("fleet api: FLEETCTL_API_ACTIONS may only have %s, so no action is allowed", ", ".join(ACTIONS))
        return frozenset()
    return frozenset(names)


def route(path):
    """(action, agent name) for the path of a POST, with None as the name of a start, or None for any other path."""
    match = _ROUTE.fullmatch(path)
    return match and (match.group(2) or START, match.group(1))


def _error(code, text):
    return code, {"ok": False, "error": text}


def _fsync_folder(folder):
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class Actions:
    """The requests of one `serve` process. `parts` returns its current service.Parts, `key_name` is for the log."""

    def __init__(self, folder, key_name, parts):
        self.folder, self.prompts = os.path.join(folder, "api-requests"), os.path.join(folder, "api-prompts")
        self.key_name, self.parts = key_name, parts
        self.allowed = frozenset()
        self._lock = threading.Lock()
        self._running = set()       # ids that a thread of this process works on
        self._launching = set()     # names that one of them starts or stops

    # ---- answers: (HTTP status, dict) ----
    def get(self, request_id):
        with self._lock:
            record = self._load(request_id) if _ID.fullmatch(request_id) else None
        return self._answer(request_id, record) if record else _error(404, "no such request")

    def post(self, action, name, raw):
        """Answer a request whose signature is good. `raw` is its body."""
        checked = {}
        code, answer = self._post(action, name, raw, checked)
        if code >= 400:
            log.warning("fleet api: %s asked for a %s%s%s, answered %d: %s", self.key_name, action,
                        " of " + checked["name"] if "name" in checked else "",
                        " (request %s)" % checked["id"] if "id" in checked else "", code, answer["error"])
        return code, answer

    def _post(self, action, name, raw, checked):
        """`checked` gets the request's id and the agent's name once each is known to be one, and so safe to log."""
        try:
            body = json.loads(raw)
            if not isinstance(body, dict) or not all(isinstance(v, str) for v in body.values()):
                raise ValueError
            for value in body.values():
                value.encode("utf-8")               # half a surrogate pair can't be saved
        except (ValueError, RecursionError):
            return _error(400, "the body must be a JSON object with only strings in it")
        if _ID.fullmatch(body.get("id", "")):
            checked["id"] = body["id"]
        fields, required = (START_FIELDS, START_REQUIRED) if action == START else ({"id"}, {"id"})
        if set(body) - fields or required - set(body):
            return _error(400, "a %s needs %s and takes nothing but %s" % (
                action, ", ".join(sorted(required)), ", ".join(sorted(fields))))
        request_id = body.pop("id")
        name = body.pop("name") if action == START else name
        if "id" not in checked:
            return _error(400, "id must be 8 to 64 letters, digits, '_' and '-'")
        if not (launcher._NAME if action in (START, STOP) else _AGENT).fullmatch(name):
            return _error(400, "that is not an agent name")
        checked["name"] = name
        if action == START and not body["prompt"].strip():
            return _error(400, "the prompt is empty")
        digest = hashlib.sha256(json.dumps([action, name, body], sort_keys=True).encode("ascii")).hexdigest()
        with self._lock:
            record = self._load(request_id)
            if record is not None:
                if record.get("digest", digest) != digest:
                    return _error(409, "this id was used for another request")
                return self._answer(request_id, record)
            if action not in self.allowed:
                return _error(403, "%s is not allowed here" % action)
            if len(self._running) >= MAX_RUNNING:
                return _error(503, "too many requests are running, nothing was done")
            record = {"action": action, "name": name, "digest": digest, "at": time.time(), "outcome": RUNNING, "reason": ""}
            try:
                self._save(request_id, record)
            except OSError as e:
                log.error("fleet api: cannot save a request in %s: %s", self.folder, e.strerror)
                return _error(503, "the request could not be saved, nothing was done")
            self._running.add(request_id)
        log.info("fleet api: %s asks for a %s of %s (request %s)", self.key_name, action, name, request_id)
        try:
            threading.Thread(target=self._work, args=(request_id, dict(record), body), name="fleet-api-action",
                             daemon=True).start()
        except RuntimeError:
            self._finish(request_id, record, REFUSED, "no thread to be had")
        return self._answer(request_id, record)

    @staticmethod
    def _answer(request_id, record):
        shown = {key: record.get(key) for key in ("action", "name", "outcome", "reason")}
        if "bus_name" in record:
            shown["bus_name"] = record["bus_name"]
        return 202 if record["outcome"] == RUNNING else 200, dict(shown, ok=True, id=request_id)

    # ---- the saved requests; hold the lock ----
    def _path(self, request_id):
        return os.path.join(self.folder, request_id + ".json")

    def _load(self, request_id):
        """The saved request, or None when that id was never seen. One that can't be read counts as seen."""
        try:
            with open(self._path(request_id), encoding="utf-8") as f:
                record = json.load(f)
            if not isinstance(record, dict) or record.get("outcome") not in (RUNNING, OK, REFUSED, UNCLEAR):
                raise ValueError
        except FileNotFoundError:
            return None
        except (OSError, ValueError, RecursionError):
            log.error("fleet api: cannot read the saved request %s", request_id)
            return {"outcome": UNCLEAR, "reason": "its record can't be read"}
        if record["outcome"] == RUNNING and request_id not in self._running:
            record.update(outcome=UNCLEAR, reason=CUT_OFF)
        return record

    def _save(self, request_id, record):
        write_json(self._path(request_id), record)
        _fsync_folder(self.folder)          # a power cut must not lose the id either
        _fsync_folder(os.path.dirname(self.folder))

    # ---- the work, on a thread per request ----
    def _work(self, request_id, record, body):
        action, name = record["action"], record["name"]
        try:
            if action == CLEAR:
                outcome, reason = self._clear(name)
            elif action == RESTART:
                outcome, reason = self._restart(name)
            else:
                outcome, reason, *leased = self._launch(action, name, request_id, body)
                if leased:
                    record["bus_name"] = leased[0]
        except Exception as e:                  # its text can quote anything: type only
            outcome, reason = UNCLEAR, "internal error (%s)" % type(e).__name__
        self._finish(request_id, record, outcome, reason)

    def _finish(self, request_id, record, outcome, reason):
        record.update(outcome=outcome, reason=reason)
        with self._lock:
            try:
                self._save(request_id, record)
            except OSError as e:
                log.error("fleet api: cannot save the outcome of request %s: %s", request_id, e.strerror)
            self._running.discard(request_id)
        log.info("fleet api: %s of %s for %s (request %s): %s: %s", record["action"], record["name"], self.key_name,
                 request_id, outcome, reason)

    def _clear(self, name):
        driver = self.parts().clear
        if driver is None:
            return REFUSED, "the clear driver is off"
        result = driver.handle(name)
        if not result.ok and result.reason.startswith("internal error"):    # as for a restart: it may have been cleared
            return UNCLEAR, result.reason
        return OK if result.ok else REFUSED, result.reason

    def _restart(self, name):
        supervisor = self.parts().supervisor
        if supervisor is None:
            return REFUSED, "the supervise loop is off"
        told = queue.SimpleQueue()

        def tell(outcome):
            # The supervisor also calls a bug in the middle of a restart refused, but then the agent may have been ended.
            return lambda why: told.put((UNCLEAR if why.startswith("internal error") else outcome, why))
        if not supervisor.request_restart(name, "fleet api", refused=tell(REFUSED), failed=tell(UNCLEAR), started=tell(OK),
                                          ended=tell(UNCLEAR)):
            return REFUSED, "a restart of it is already waiting"
        try:
            return told.get(timeout=RESTART_WAIT_S)
        except queue.Empty:
            return UNCLEAR, "not done after %d min, but it may still be" % (RESTART_WAIT_S // 60)

    def _launch(self, action, name, request_id, body):
        with self._lock:            # a stop deletes the prompts of its name, also that of a start that overlaps it
            if name in self._launching:
                return REFUSED, "a start or stop of it is under way"
            self._launching.add(name)
        try:
            return self._start_or_stop(action, name, request_id, body)
        finally:
            with self._lock:
                self._launching.discard(name)

    def _start_or_stop(self, action, name, request_id, body):
        try:
            launch = launcher.from_env()
        except (ValueError, LeaseError) as e:
            return REFUSED, str(e)
        if launch is None:
            return REFUSED, "FLEETCTL_LAUNCH_PATH is not set"
        if action == START:
            return self._start(launch, name, request_id, body)
        try:
            launch.stop(name)
        except (launcher.Unclear, LeaseError) as e:     # a lease is only given back once the agent has ended
            return UNCLEAR, str(e)
        except launcher.LaunchError as e:
            return REFUSED, str(e)
        self._drop_prompts(name)
        return OK, "stopped"

    def _start(self, launch, name, request_id, body):
        path = os.path.join(self.prompts, "%s.%s.md" % (name, request_id))
        try:
            row = launcher.load_launch_file(launch.path)["harnesses"].get(body["harness"], {}).get("row", {})
            if "run_as" in row:
                return REFUSED, "an agent under another account can't read the prompt, start it on its own box"
            os.makedirs(self.prompts, mode=0o700, exist_ok=True)
            with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8") as f:
                f.write(body["prompt"])
        except OSError as e:
            return REFUSED, "the prompt can't be saved: %s" % e.strerror
        except launcher.LaunchError as e:
            return REFUSED, str(e)
        try:
            row = launch.start(launcher.SessionSpec(name=name, **dict(body, prompt=path)))
        except launcher.Unclear as e:
            return UNCLEAR, str(e)
        # Nothing was started and nothing is left: start() makes an Unclear of any other end, also of an OSError.
        except (launcher.LaunchError, LeaseError, RegistryError, OSError) as e:
            os.unlink(path)
            return REFUSED, str(e)
        self._drop_prompts(name, keep=path)             # of an earlier agent that was not stopped through here
        return OK, "started", row["bus_name"]

    def _drop_prompts(self, name, keep=""):
        try:
            for file in os.listdir(self.prompts):
                path = os.path.join(self.prompts, file)
                if file.startswith(name + ".") and path != keep:        # neither a name nor an id has a dot
                    os.unlink(path)
        except FileNotFoundError:
            pass
        except OSError as e:
            log.warning("fleet api: cannot delete an old prompt in %s: %s", self.prompts, e.strerror)

"""fleetctl/boxes.py: what the control planes on other boxes last said about their agents, for the dashboard.

FLEET_CONTROL_PLANES is a JSON list of {"host": BROKER_HOST of that box, "url": address of its control plane}. Unset is
off. The requests are signed (fleetctl/fleet_api.py), so FLEETCTL_API_KEY_ENV has to be set too.

poll() never waits: it starts one background thread per box, at most every PERIOD_S and never two for one box, and
returns what is known now. A box that fails keeps its last values and their time. Everything a box sends is untrusted:
only named fields of the expected type and range get past _read(), and nothing it sent is logged.

client() and sessions() are for fleet_launcher.py, which starts agents on such a box.
"""
import collections
import json
import logging
import math
import os
import threading

from fleetctl import fleet_api

log = logging.getLogger("eph-broker.fleetctl.boxes")

PERIOD_S = 15
MAX_SWEEP_AGE_S = 180       # sessions() believes no older sweep
MAX_AGENTS = 200
MAX_NAME = 200
MAX_COUNT = 10 ** 9
STATES = ("alive", "backoff", "spawned", "starting", "spawn_failed", "error", "unknown", "unchecked", "stood_down",
          "ended", "down")
PANE_STATES = ("idle", "busy", "dialog", "unsent")

# agents: name -> {"state", "pane_state", "attempts", "tokens", "floor", "ceiling"}, None for what is not known.
# at, context_at: when the box looked at its sessions and at their context sizes. failed: the last request got no
# usable answer.
Seen = collections.namedtuple("Seen", "host agents at context_at failed")


class _Box:
    def __init__(self, host, client):
        self.client = client
        self.seen = Seen(host, {}, None, None, False)       # replaced whole, never changed
        self.tried_at = None
        self.thread = None                                  # tests join it, nothing else does


_lock = threading.Lock()
_state = {"raw": None, "boxes": []}


def poll(now):
    """[Seen] in the order of the setting, [] when it is unset. Starts the requests that are due."""
    with _lock:
        for box in _current():
            if box.thread is not None and box.thread.is_alive():
                continue
            if box.tried_at is not None and 0 <= now - box.tried_at < PERIOD_S:
                continue
            box.tried_at = now
            thread = threading.Thread(target=_ask, args=(box, now), name="fleet-box", daemon=True)
            thread.start()
            box.thread = thread
        return [box.seen for box in _state["boxes"]]


def last_seen():
    """What poll() returns, without starting a request."""
    with _lock:
        return [box.seen for box in _current()]


def client(host):
    """The fleet_api.Client for the box `host` of the setting. Raises ValueError when it has no usable entry."""
    with _lock:
        for box in _current():
            if box.seen.host == host:
                return box.client
    raise ValueError("FLEET_CONTROL_PLANES has no usable entry for %s" % host)


def sessions(box_client):
    """The names of the agents that box looks after and has not seen end. Waits for the answer. Raises FleetApiError, or
    ValueError when the answer can't show that an agent is missing."""
    answer = box_client.status()
    agents, sweep = answer.get("agents"), answer.get("supervise")
    at = _swept_at(sweep, 0)
    if answer.get("ok") is not True or not isinstance(agents, dict) or at is None or -at > MAX_SWEEP_AGE_S:
        raise ValueError("no recent sweep of the supervise loop in the answer")
    if sweep.get("registry_error") is not False:
        raise ValueError("the box can't read its own registry")
    return [name for name, entry in agents.items() if not isinstance(entry, dict) or entry.get("state") != "ended"]


def _current():
    """The boxes of the setting as it is now. Hold the lock."""
    raw = os.environ.get("FLEET_CONTROL_PLANES", "").strip()
    if raw != _state["raw"]:
        _state.update(raw=raw, boxes=_configured(raw) if raw else [])
    return _state["boxes"]


def _configured(raw):
    """The boxes of the setting. A bad entry is left out with an error in the log, the others still work."""
    try:
        rows = json.loads(raw)
    except (ValueError, RecursionError):
        rows = None
    if not isinstance(rows, list):
        log.error("fleet boxes: off, FLEET_CONTROL_PLANES is not a JSON list")
        return []
    out = {}
    for number, row in enumerate(rows, 1):
        host, url = (row.get("host"), row.get("url")) if isinstance(row, dict) else (None, None)
        if not (isinstance(host, str) and host.strip() and isinstance(url, str)) or host.strip() in out:
            log.error("fleet boxes: FLEET_CONTROL_PLANES entry %d left out, it needs a url and a host of its own", number)
            continue
        host = host.strip()
        try:
            out[host] = _Box(host, fleet_api.Client.from_env(url.strip(), host))
        except ValueError as e:
            log.error("fleet boxes: FLEET_CONTROL_PLANES entry %d left out: %s", number, e)
    return list(out.values())


def _ask(box, now):
    """One request, on its own thread. Logs when a box stops answering and when it is back, not every try."""
    before = box.seen
    try:
        agents, at, context_at = _read(box.client.status(), now)
    except Exception as e:                  # whatever it is, the last values stay
        box.seen = before._replace(failed=True)
        if not before.failed:
            # FleetApiError never quotes the box. Anything else might.
            log.warning("fleet boxes: no status from %s: %s", before.host,
                        e if isinstance(e, fleet_api.FleetApiError) else "unusable answer (%s)" % type(e).__name__)
        return
    box.seen = Seen(before.host, agents, at, context_at, False)
    if before.failed:
        log.info("fleet boxes: %s answers again", before.host)


def _read(answer, now):
    """(agents, at, context_at) of a `GET /fleet/v1/status` answer. Raises ValueError when it says nothing about the
    agents, as before the first sweep: an empty list would then read as "all gone"."""
    agents = answer.get("agents")
    supervise, context = answer.get("supervise"), answer.get("context")
    context_at = _swept_at(context, now)
    at = context_at if supervise is None else _swept_at(supervise, now)
    if answer.get("ok") is not True or not isinstance(agents, dict) or at is None:
        raise ValueError("no finished sweep in the answer")
    out = {}
    for name, entry in agents.items():
        if len(out) >= MAX_AGENTS:
            break
        if not name.strip() or not isinstance(entry, dict):
            continue
        state = entry.get("state")
        if state is None and entry.get("context_state") == "stood_down":       # a box without the supervise loop
            state = "stood_down"
        out[name[:MAX_NAME]] = {"state": state if state in STATES else None,
                                "pane_state": entry.get("pane_state") if entry.get("pane_state") in PANE_STATES else None,
                                "attempts": _count(entry.get("attempts")), "tokens": _count(entry.get("tokens")),
                                "floor": _count(entry.get("floor"), 1), "ceiling": _count(entry.get("ceiling"), 1)}
    return out, at, context_at


def _swept_at(part, now):
    age = part.get("last_sweep_age_s") if isinstance(part, dict) else None
    if isinstance(age, bool) or not isinstance(age, (int, float)) or not 0 <= age <= MAX_COUNT or not math.isfinite(age):
        return None
    return now - age


def _count(value, minimum=0):
    return value if type(value) is int and minimum <= value <= MAX_COUNT else None

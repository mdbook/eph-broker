"""fleetctl/codex.py: Codex driver's command socket and bounded status reader.

The queue operation, not a pane footer or a usage counter, decides whether a reset is safe. The driver checks
again when executing /new, including plugin dispatch locks. Unknown replies always refuse.
"""
import json
import os

from fleetctl import control_socket
# The client moved to control_socket. verdict and the client's modules stay reachable here for callers and tests.
from fleetctl.control_socket import CONNECT_TIMEOUT_S, MAX_BYTES, socket, struct, time, verdict  # noqa: F401
from fleetctl.panes import BUSY, IDLE, TIMEOUT, UNKNOWN, Classification

NEW_TIMEOUT_S = 60
STATUS_MAX_AGE_S = 300


def command_socket(row):
    path = row.get("codex_socket")
    if not path and row.get("codex_state_dir"):
        path = os.path.join(row["codex_state_dir"], "codex-driver.sock")
    try:
        with open(path + ".path") as f:
            return f.read(MAX_BYTES).strip() or path
    except (FileNotFoundError, TypeError):
        return path
    except OSError:
        return None


def call(row, request, timeout=NEW_TIMEOUT_S, stop_on=None):
    """One request on the row's command socket: see control_socket.call for the reply contract."""
    return control_socket.call(command_socket(row), request, timeout, stop_on, row.get("hermes_peer_uid"))


def observe(row):
    lines, why = call(row, {"op": "queue"}, timeout=CONNECT_TIMEOUT_S)
    if lines is None:
        return Classification(UNKNOWN, None, why)
    if control_socket.queue_timed_out(lines):
        return Classification(TIMEOUT, None, control_socket.NO_ANSWER)
    queue = next((d for d in lines if d.get("type") == "queue"), {})
    if "busy" not in queue:
        return Classification(UNKNOWN, None, "queue op gave no busy flag")
    if queue["busy"]:
        return Classification(BUSY, None, "driver or queue is busy")
    return Classification(IDLE, "", "driver queue is idle")


def status(row):
    """Unvalidated status document, capped at 1 MiB. None for missing, oversized or malformed files."""
    return _status(row)[0]


def _status(row):
    """Keep absence distinct from unreadable state for safe resurrection decisions."""
    directory = row.get("codex_state_dir")
    if not directory:
        return None, "unconfigured"
    try:
        with open(os.path.join(directory, "status.json"), "rb") as f:
            raw = f.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            return None, "unusable"
        doc = json.loads(raw)
        return (doc, None) if isinstance(doc, dict) else (None, "unusable")
    except FileNotFoundError:
        return None, "missing"
    except (OSError, ValueError, TypeError):
        return None, "unusable"


def alive(row, now):
    """True: driver queue reply or fresh heartbeat. False: absent/refused socket and missing or stale
    heartbeat. None: permission errors, timeout, malformed/unconfigured state or future timestamps.
    Unknown must never authorize a spawn. No tmux access or cross-account process probing is needed.
    """
    lines, why = call(row, {"op": "queue"}, timeout=CONNECT_TIMEOUT_S)
    if any(d.get("type") == "queue" and type(d.get("busy")) is bool for d in lines or []):
        return True
    doc, error = _status(row)
    if doc is not None and fresh(doc, now):
        return True
    updated = (doc or {}).get("updated")
    stale = type(updated) is int and updated > 0 and now - updated > STATUS_MAX_AGE_S
    if why == "command socket absent" and (error == "missing" or stale):
        return False
    return None


def ready(row, now, started_at):
    """True: the queue answers and the status file was written after `started_at`. False: the socket is absent, or the
    queue answers but the status file is missing or older. None: anything else, or an unknown start time."""
    lines, why = call(row, {"op": "queue"}, timeout=CONNECT_TIMEOUT_S)
    if why == "command socket absent":
        return False
    if started_at is None or not any(d.get("type") == "queue" and type(d.get("busy")) is bool for d in lines or []):
        return None
    doc, error = _status(row)
    if error == "missing":
        return False
    updated = (doc or {}).get("updated")
    if type(updated) is not int or updated <= 0 or updated - now > 30:      # a time in the future proves nothing
        return None
    return updated > started_at


def thread_id(row):
    value = (status(row) or {}).get("thread_id")
    return value if isinstance(value, str) and value.strip() else None


def fresh(doc, now):
    updated = doc.get("updated")
    return type(updated) is int and updated > 0 and -30 <= now - updated <= STATUS_MAX_AGE_S

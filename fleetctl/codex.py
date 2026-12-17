"""fleetctl/codex.py: Codex driver's command socket and bounded status reader.

The queue operation, not a pane footer or a usage counter, decides whether a reset is safe. The driver checks
again when executing /new, including plugin dispatch locks. Unknown replies always refuse.
"""
import json
import os
import socket
import struct
import time

from fleetctl.panes import BUSY, IDLE, UNKNOWN, Classification

MAX_BYTES = 1 << 20
CONNECT_TIMEOUT_S = 5
NEW_TIMEOUT_S = 60
STATUS_MAX_AGE_S = 300


def command_socket(row):
    path = row.get("codex_socket")
    if not path and row.get("codex_state_dir"):
        path = os.path.join(row["codex_state_dir"], "codex-driver.sock")
    try:
        with open(path + ".path") as f:
            return f.read(MAX_BYTES).strip() or path
    except (OSError, TypeError):
        return path


def call(row, request, timeout=NEW_TIMEOUT_S, stop_on=None):
    """One JSON-line request. Return (dict replies, None), or (None, safe failure reason).

    done/timeout/closed are distinct. A stop_on reply is followed by a synthetic done, as in codex-driver's
    client contract. Both connect and reads are bounded, including a peer that never sends a newline.
    """
    path = command_socket(row)
    if not path:
        return None, "no command socket"
    raw = json.dumps(request).encode() + b"\n"
    if len(raw) > MAX_BYTES:
        return None, "command request over byte limit"
    out, pending = [], b""
    stops = (stop_on,) if isinstance(stop_on, str) else (stop_on or ())
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(CONNECT_TIMEOUT_S)
            sock.connect(path)
            uid = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]
            allowed = {os.getuid()}
            peer = row.get("hermes_peer_uid")
            if type(peer) is int:
                allowed.add(peer)
            if uid not in allowed:
                return None, "socket peer is another uid"
            sock.sendall(raw)
            deadline = time.monotonic() + timeout
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                sock.settimeout(left)
                try:
                    chunk = sock.recv(65536)
                except socket.timeout:
                    break
                except OSError:
                    return out + [{"type": "done", "reason": "closed"}], None
                if not chunk:
                    return out + [{"type": "done", "reason": "closed"}], None
                pending += chunk
                while b"\n" in pending:
                    line, pending = pending.split(b"\n", 1)
                    try:
                        reply = json.loads(line)
                    except (ValueError, UnicodeError):
                        continue
                    if not isinstance(reply, dict):
                        continue
                    out.append(reply)
                    kind = reply.get("type")
                    if kind == "done":
                        return out, None
                    if kind in stops:
                        return out + [{"type": "done", "reason": kind}], None
                if len(pending) > MAX_BYTES:
                    return out + [{"type": "done", "reason": "oversize"}], None
            return out + [{"type": "done", "reason": "timeout"}], None
    except (OSError, TypeError, ValueError):
        # Do not include arbitrary server or OS text (or pane contents) in pages.
        return None, "command socket unusable"


def observe(row):
    lines, why = call(row, {"op": "queue"}, timeout=CONNECT_TIMEOUT_S)
    if lines is None:
        return Classification(UNKNOWN, None, why)
    queue = next((d for d in lines if d.get("type") == "queue"), {})
    if "busy" not in queue:
        return Classification(UNKNOWN, None, "queue op gave no busy flag")
    if queue["busy"]:
        return Classification(BUSY, None, "driver or queue is busy")
    return Classification(IDLE, "", "driver queue is idle")


def verdict(lines):
    lines = lines or []
    accepted = any(d.get("type") == "accepted" for d in lines)
    error = next((str(d.get("error") or "error") for d in lines if d.get("type") == "error"), None)
    reason = next((d.get("reason") for d in lines if d.get("type") == "done"), None)
    return accepted, error, reason


def status(row):
    """Unvalidated status document, capped at 1 MiB. None for missing, oversized or malformed files."""
    directory = row.get("codex_state_dir")
    if not directory:
        return None
    try:
        with open(os.path.join(directory, "status.json"), "rb") as f:
            raw = f.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            return None
        doc = json.loads(raw)
        return doc if isinstance(doc, dict) else None
    except (OSError, ValueError, TypeError):
        return None


def thread_id(row):
    value = (status(row) or {}).get("thread_id")
    return value if isinstance(value, str) and value.strip() else None


def fresh(doc, now):
    updated = doc.get("updated")
    return type(updated) is int and updated > 0 and -30 <= now - updated <= STATUS_MAX_AGE_S

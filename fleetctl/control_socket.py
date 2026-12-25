"""fleetctl/control_socket.py: the bounded JSON-lines client for a harness's Unix command socket.

One request per connection. The peer's uid is checked before anything is sent, and connects, reads and bytes are
all bounded, so an unresponsive or foreign server can neither hang the control plane nor learn a request. Shared
by the Codex driver (fleetctl/codex.py) and the Hermes gateway (fleetctl/hermes.py).
"""
import json
import os
import socket
import struct
import time

MAX_BYTES = 1 << 20
CONNECT_TIMEOUT_S = 5
NO_ANSWER = "the agent's gateway did not answer in time"


def call(path, request, timeout, stop_on=None, peer_uid=None):
    """One JSON-line request. Return (dict replies, None), or (None, safe failure reason).

    done/timeout/closed are distinct. A stop_on reply is followed by a synthetic done, as in codex-driver's
    client contract. Both connect and reads are bounded, including a peer that never sends a newline. The server
    must run as this process's uid, or as `peer_uid` when that is an integer.
    """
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
            if type(peer_uid) is int:
                allowed.add(peer_uid)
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
    except (FileNotFoundError, ConnectionRefusedError):
        return None, "command socket absent"
    except (OSError, TypeError, ValueError):
        # Do not include arbitrary server or OS text (or pane contents) in pages.
        return None, "command socket unusable"


def queue_timed_out(lines):
    """True when a queue request was sent but its time ran out with neither a queue nor an error reply. A malformed
    queue reply or an error is an answer, even when the call then waited in vain for more."""
    return verdict(lines)[2] == "timeout" and not any(d.get("type") in ("queue", "error") for d in lines)


def verdict(lines):
    """(accepted, error text or None, done reason or None) out of one call's replies."""
    lines = lines or []
    accepted = any(d.get("type") == "accepted" for d in lines)
    error = next((str(d.get("error") or "error") for d in lines if d.get("type") == "error"), None)
    reason = next((d.get("reason") for d in lines if d.get("type") == "done"), None)
    return accepted, error, reason

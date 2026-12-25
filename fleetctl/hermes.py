"""fleetctl/hermes.py: a Hermes gateway's health endpoint, command socket and context state file.

A Hermes agent is a gateway service, not a terminal session, so nothing here (and nothing that handles a hermes
row) touches tmux. Three sources, each with one job:

- the health URL says whether the gateway is up. Only a refused connection means dead; anything unclear is
  unknown and must never authorize a start.
- the socket's queue operation says whether a reset is safe, and names the main session.
- <hermes_home>/state/context.json says how full that session's context is.
"""
import http.client
import json
import math
import os
import socket
import threading
import urllib.parse

from fleetctl import control_socket
from fleetctl.control_socket import CONNECT_TIMEOUT_S, MAX_BYTES
from fleetctl.panes import BUSY, IDLE, TIMEOUT, UNKNOWN, Classification

HEALTH_TIMEOUT_S = 5
HEALTH_MAX_BYTES = 65536
SAY_TIMEOUT_S = 20


# ---- liveness ----
def alive(row):
    """True: the health URL answers 200 with status ok. False: the connection is refused. None: everything else
    (timeout, another status, a redirect, bad JSON, a name that does not resolve)."""
    answer = _get(row["hermes_health_url"])
    if isinstance(answer, ConnectionRefusedError):
        return False
    if not isinstance(answer, tuple):
        return None
    status, raw = answer
    if status != 200 or len(raw) > HEALTH_MAX_BYTES:
        return None
    try:
        doc = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return True if isinstance(doc, dict) and doc.get("status") == "ok" else None


def _get(url):
    """(status, capped body) of one GET, the exception that ended it, or None past HEALTH_TIMEOUT_S.

    http.client rather than urllib: it follows no redirect and reads no proxy setting. It runs on its own thread
    because a socket timeout covers one read, not a name lookup or a server that sends a byte at a time, and a
    supervise sweep must not hang on either."""
    results, socks = [], []

    def run():
        conn = None
        try:
            parts = urllib.parse.urlsplit(url)
            cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
            # The port is always given: http.client would take the end of a bare IPv6 address for one.
            conn = cls(parts.hostname, parts.port or cls.default_port, timeout=HEALTH_TIMEOUT_S)
            conn.connect()
            socks.append(conn.sock)
            conn.request("GET", (parts.path or "/") + ("?" + parts.query if parts.query else ""),
                         headers={"Connection": "close"})
            reply = conn.getresponse()
            results.append((reply.status, reply.read(HEALTH_MAX_BYTES + 1)))
        except Exception as e:                      # judged by the caller: only a refusal has a meaning
            results.append(e)
        finally:
            if conn is not None:
                conn.close()

    thread = threading.Thread(target=run, name="fleetctl-hermes-health", daemon=True)
    thread.start()
    thread.join(HEALTH_TIMEOUT_S)
    if results:
        return results[0]
    for sock in socks:                              # end a slow read now, so its thread does not linger
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
    return None


# ---- the command socket ----
def call(row, request, timeout=SAY_TIMEOUT_S, stop_on=None):
    """One request on the row's command socket: see control_socket.call for the reply contract."""
    return control_socket.call(row.get("hermes_socket"), request, timeout, stop_on, row.get("hermes_peer_uid"))


def queue(row):
    """(queue reply, None), or (None, safe reason) unless the reply has a boolean busy flag."""
    lines, why = call(row, {"op": "queue"}, timeout=CONNECT_TIMEOUT_S, stop_on="queue")
    if lines is None:
        return None, why
    if control_socket.queue_timed_out(lines):
        return None, control_socket.NO_ANSWER
    reply = next((d for d in lines if d.get("type") == "queue"), {})
    if type(reply.get("busy")) is not bool:
        return None, "queue op gave no busy flag"
    return reply, None


def observe(row):
    reply, why = queue(row)
    if reply is None:
        return Classification(TIMEOUT if why == control_socket.NO_ANSWER else UNKNOWN, None, why)
    if reply["busy"]:
        return Classification(BUSY, None, "gateway is busy")
    return Classification(IDLE, "", "gateway is idle")


# ---- context ----
def home(row):
    return row.get("hermes_home") or os.path.dirname(row["hermes_socket"])


def context_tokens(row):
    """Prompt tokens of the main session, or None. The record must be the one for the session the queue reply
    names (others are side threads) and no older than gateway.pid, which each gateway process writes at start."""
    reply, _ = queue(row)
    session = (reply or {}).get("session_id")
    if not isinstance(session, str) or not session:
        return None
    try:
        with open(os.path.join(home(row), "state", "context.json"), "rb") as f:
            raw = f.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            return None
        doc = json.loads(raw)
        started = os.stat(os.path.join(home(row), "gateway.pid")).st_mtime
    except (OSError, ValueError, RecursionError):
        return None
    sessions = doc.get("sessions") if isinstance(doc, dict) else None
    record = sessions.get(session) if isinstance(sessions, dict) else None
    if not isinstance(record, dict):
        return None
    tokens, ts = record.get("prompt_tokens"), record.get("ts")
    if type(tokens) is not int or tokens < 0:
        return None
    if type(ts) is not int and not (type(ts) is float and math.isfinite(ts)):
        return None
    return tokens if ts >= started else None

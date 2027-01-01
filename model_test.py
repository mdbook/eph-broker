"""model_test.py: "Test it" on the Models tab, POST /actions/setup-model-test {"via", "url", "secret"}.

It asks an address which models it has (GET /v1/models) and which API it speaks: an empty request to /v1/messages and to
/v1/chat/completions is refused before any model runs, and the way it is refused tells whether the path is there. Nothing is
saved. For a login it only says whether the host is signed in.

The caller has broker.setup. Even so: only a secret that models may use is sent (models.allowed_secrets), a redirect is never
followed, no proxy of the environment is used, the whole test has a short limit (ALL_S) however slowly the other side writes,
and an answer names statuses and models, never what else the other side wrote.
"""
import contextlib
import http.client
import json
import logging
import os
import socket
import threading
import time
from urllib.parse import urlsplit

import models

log = logging.getLogger("eph-broker.settings")

STEP_S = 5                              # one request
ALL_S = 12                              # all three
MAX_BYTES = 1 << 20
MAX_MODELS = 500
TOOL = {"cc": ("Anthropic Messages API", "Claude Code"), "hermes": ("OpenAI chat API", "Hermes")}
LOGIN = {"claude": "Claude", "codex": "Codex"}


def _ask(url, headers, until, body=None):
    """(status, the start of the body), status 0 when nobody answers in time. The limit is for all of it: another thread
    asks, and what it still does after that is cut off. http.client follows no redirect and uses no proxy."""
    left = min(STEP_S, until - time.monotonic())
    if left <= 0:
        return 0, b""
    at = urlsplit(url)
    kind = http.client.HTTPSConnection if at.scheme == "https" else http.client.HTTPConnection
    late, got, held = threading.Event(), [], []         # held: http.client forgets its socket once an answer begins

    def ask():
        try:
            line.connect()
            held.append(line.sock)
            if late.is_set():               # nothing is sent any more, the key least of all
                return
            line.request("GET" if body is None else "POST", at.path, body=body, headers=headers)
            answer = line.getresponse()
            got.append((answer.status, answer.read(MAX_BYTES + 1) if body is None else b""))
        except (OSError, ValueError, http.client.HTTPException) as e:
            log.info("model test: %s (%s)", at.hostname, type(e).__name__)
        finally:
            line.close()

    try:
        line = kind(at.hostname, at.port, timeout=left)
        asking = threading.Thread(target=ask, name="model-test", daemon=True)
        asking.start()
    except (OSError, ValueError, RuntimeError, http.client.HTTPException) as e:
        log.info("model test: %s (%s)", at.hostname, type(e).__name__)
        return 0, b""
    asking.join(left)
    said = got[0] if got else (0, b"")      # before the line is cut: to the other thread that looks like the end of an answer
    if asking.is_alive():
        late.set()
        with contextlib.suppress(OSError):
            for sock in held:
                sock.shutdown(socket.SHUT_RDWR)         # ends a read that would go on for as long as bytes trickle in
    return said


def _listed(raw):
    """The names in an answer to GET /v1/models, None when it is no such list."""
    try:
        data = json.loads(raw)["data"]
        names = [m["id"] for m in data if isinstance(m["id"], str) and models._ID.fullmatch(m["id"])]
    except (ValueError, KeyError, TypeError, RecursionError):
        return None
    return list(dict.fromkeys(names))[:MAX_MODELS]


def _say(st, text, **more):
    return {"ok": True, "st": st, "text": text, **more}


def test(via, url="", secret=""):
    """{"st": ok, ask or fail, "text", and for a server "runs" (what fits) and "models"}."""
    if via in LOGIN:
        if models.signed_in()[via]:
            return _say("ok", "Signed in on the host.")
        return _say("fail", "The host is not signed in to %s." % LOGIN[via])
    if not url:
        return _say("ask", "Pick or type the address first.")
    why = models.address_problem(url)
    if why:
        return _say("ask", why[0].upper() + why[1:] + ".")
    if secret:
        why = models.secret_problem(secret)
        if why:
            return _say("fail", why[0].upper() + why[1:] + ".")
        if not os.environ.get(secret):
            return _say("fail", "It asks for a key, and %s is not set on the host yet." % secret)
    key = models.auth({"base_url": url, "secret": secret})
    headers = {"Accept": "application/json", "User-Agent": "eph-broker", "anthropic-version": "2023-06-01"}
    for name, value in key.items():
        if not value.isprintable() or not value.isascii():
            return _say("fail", "%s has characters in it that a key can't have." % secret)
        if name == "ANTHROPIC_API_KEY":
            headers["x-api-key"] = value
        elif secret:
            headers["Authorization"] = "Bearer " + value
    until, base = time.monotonic() + ALL_S, url.rstrip("/")
    status, raw = _ask(base + "/v1/models", headers, until)
    if not status:
        return _say("fail", "Nobody answers at %s." % url)
    names = _listed(raw) if status == 200 else None
    post = {**headers, "Content-Type": "application/json"}
    said = {"cc": _ask(base + "/v1/messages", post, until, b"{}")[0],
            "hermes": _ask(base + "/v1/chat/completions", post, until, b"{}")[0]}
    everything = {status, *said.values()}
    if everything <= {0, 401, 403}:
        return _say("fail", ("It refused the key in %s." % secret) if secret else "It asks for a key. Pick the name of its secret.")
    if all(300 <= s < 400 for s in everything):
        return _say("fail", "It sends every request to another address. Use that one here.")
    speaks = [tool for tool, s in said.items() if s and not 300 <= s < 400 and s not in (401, 403, 404, 405, 501)]
    has = "" if names is None else " and has %d model%s" % (len(names), "" if len(names) == 1 else "s")
    if not speaks:
        return _say("fail", "It answers%s, but speaks neither the Anthropic Messages API nor the OpenAI chat API here." % has,
                    models=names or [])
    if len(speaks) == 2:
        text = "It speaks both APIs, so it runs in Claude Code or in Hermes."
    else:
        text = "It speaks the %s, so it runs in %s." % TOOL[speaks[0]]
    return _say("ok", "It answers%s. %s" % (has, text), speaks=speaks, models=names or [])


def answer(broker, body, user, may_roles):
    """(code, answer) for the request, in the shape of settings_edit.save."""
    given = {k: body.get(k, "") for k in ("via", "url", "secret")}
    if set(body) - set(given) or not all(isinstance(v, str) and len(v) <= 2000 for v in given.values()) \
            or given["via"] not in ("claude", "codex", "own"):
        return 400, {"ok": False, "error": "send via (claude, codex or own), and for an own server url and secret"}
    return 200, test(**given)

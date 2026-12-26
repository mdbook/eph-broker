"""fleetctl/fleet_api.py: signed requests from one broker to the control plane on another box: the signature, the client.

`python3 -m fleetctl serve` answers `GET /fleet/v1/status`, and takes the actions of fleetctl/api_actions.py, when
FLEETCTL_API_KEY_ENV names a variable that holds a key of at least 32 bytes, the same one on both boxes. Off by
default, and off when the key is missing, short or the same as the `/event` key: whoever can send events must not be able
to ask here.

The signature is an HMAC-SHA256 over the method, the path as sent, the target's BROKER_HOST, the time, a random value
and the hash of the body, so a request can't be changed, sent to another box, kept for later or sent twice. verify()
looks at the signature first: nothing unsigned can fill the memory of random values. The answer is not signed, which
is why the client wants HTTPS.

Neither side logs or raises a key, a signature or text the other side sent. Settings are in docs/settings.md.
"""
import hashlib
import hmac
import http.client
import ipaddress
import json
import logging
import os
import queue
import re
import secrets
import socket
import ssl
import threading
import time
from urllib.parse import quote, urlsplit

log = logging.getLogger("eph-broker.fleetctl.fleet_api")

STATUS_PATH = "/fleet/v1/status"
SESSIONS_PATH = "/fleet/v1/sessions"
REQUESTS_PATH = "/fleet/v1/requests/"
TIME_HEADER, NONCE_HEADER, SIGNATURE_HEADER = "X-Fleet-Time", "X-Fleet-Nonce", "X-Fleet-Signature"
MIN_KEY_BYTES = 32
MAX_AGE_S = 60              # also how far ahead the sender's clock may be
DEFAULT_TIMEOUT_S = 5.0
DEFAULT_MAX_BYTES = 1024 * 1024
_TRUE = ("1", "true", "yes", "on")
_TIME = re.compile(r"[0-9]{1,12}")
_NONCE = re.compile(r"[0-9a-f]{32}")


class Refused(ValueError):
    """verify() turned the request down. The text is safe to log and to answer with."""


class FleetApiError(Exception):
    """The client got no usable answer. `status` is the HTTP status, or None when there was none."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


# ---- the key ----
def key_from_env():
    """The key as bytes, or None: not configured, or refused with an error in the log. The log never repeats the value
    of FLEETCTL_API_KEY_ENV, which could be the key itself, put there by mistake."""
    name = os.environ.get("FLEETCTL_API_KEY_ENV", "").strip()
    if not name:
        return None
    key = os.fsencode(os.environ.get(name, ""))
    event_key = os.fsencode(os.environ.get(os.environ.get("HMAC_SECRET_ENV") or "BROKER_HMAC_SECRET", ""))
    if not key:
        problem = "is not set"
    elif len(key) < MIN_KEY_BYTES:
        problem = "is shorter than %d bytes" % MIN_KEY_BYTES
    elif hmac.compare_digest(key, event_key):
        problem = "holds the /event key, it needs one of its own"
    else:
        return key
    log.error("fleet api: off, the variable named in FLEETCTL_API_KEY_ENV %s", problem)
    return None


# ---- signing ----
def _signature(key, method, path, host, sent, nonce, body):
    # A JSON list, so that no two different requests can be written the same way.
    text = json.dumps(["fleet-v1", method, path, host, sent, nonce, hashlib.sha256(body).hexdigest()])
    return hmac.new(key, text.encode("ascii"), hashlib.sha256).hexdigest()


def sign(key, method, path, host, body=b"", now=None):
    """The headers that sign one request. `host` is the BROKER_HOST of the box it is for."""
    sent, nonce = str(int(time.time() if now is None else now)), secrets.token_hex(16)
    return {TIME_HEADER: sent, NONCE_HEADER: nonce,
            SIGNATURE_HEADER: _signature(key, method, path, host, sent, nonce, body)}


class SeenNonces:
    """The random values of accepted requests, each kept until its request would be too old anyway."""

    def __init__(self):
        self._until = {}
        self._lock = threading.Lock()

    def add(self, nonce, until, now):
        """False when the value was there already."""
        with self._lock:
            self._until = {n: t for n, t in self._until.items() if t >= now}
            if nonce in self._until:
                return False
            self._until[nonce] = until
            return True


def verify(key, headers, method, path, host, body, seen, now=None):
    """Raise Refused unless the request was signed with `key` for this `host`, just now and for the first time.
    `path` is the raw request target, `seen` the server's SeenNonces."""
    now = time.time() if now is None else now
    sent, nonce = headers.get(TIME_HEADER) or "", headers.get(NONCE_HEADER) or ""
    got = (headers.get(SIGNATURE_HEADER) or "").encode("utf-8", "replace")
    if not (_TIME.fullmatch(sent) and _NONCE.fullmatch(nonce) and got):
        raise Refused("the request is not signed")
    if not hmac.compare_digest(_signature(key, method, path, host, sent, nonce, body).encode("ascii"), got):
        raise Refused("the signature does not match")
    if abs(now - int(sent)) > MAX_AGE_S:
        raise Refused("the request is more than %d seconds old or ahead, check both clocks" % MAX_AGE_S)
    if not seen.add(nonce, int(sent) + MAX_AGE_S, now):
        raise Refused("the request was sent before")


# ---- the client ----
def _loopback(hostname):
    try:
        return hostname == "localhost" or ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


class Client:
    """Asks the control plane at `url` (scheme, host and port only), on the box whose BROKER_HOST is `host`. Raises
    ValueError for a URL it must not use. It follows no redirect and uses no proxy from the environment."""

    def __init__(self, url, host, key, timeout_s=DEFAULT_TIMEOUT_S, max_bytes=DEFAULT_MAX_BYTES, allow_http=False):
        parts = urlsplit(url)
        if parts.scheme not in ("https", "http") or not parts.hostname or "@" in parts.netloc \
                or parts.path not in ("", "/") or parts.query or parts.fragment:
            raise ValueError("fleet api: the URL must be https://HOST or https://HOST:PORT and nothing more")
        if parts.scheme == "http" and not allow_http and not _loopback(parts.hostname):
            raise ValueError("fleet api: plain http is for loopback only, unless FLEETCTL_API_ALLOW_HTTP is on")
        if not host:
            raise ValueError("fleet api: the name of the target host is missing")
        if not key or len(key) < MIN_KEY_BYTES:
            raise ValueError("fleet api: no usable key")
        self.tls = parts.scheme == "https"
        self.address = (parts.hostname, parts.port or (443 if self.tls else 80))
        self.host, self.key, self.timeout_s, self.max_bytes = host, key, timeout_s, max_bytes

    @classmethod
    def from_env(cls, url, host, **limits):
        """A client with the key and the http rule from the settings."""
        allow_http = os.environ.get("FLEETCTL_API_ALLOW_HTTP", "").strip().lower() in _TRUE
        return cls(url, host, key_from_env(), allow_http=allow_http, **limits)

    def status(self):
        """The other box's `GET /fleet/v1/status` as a dict. Raises FleetApiError."""
        return self._send("GET", STATUS_PATH)

    def start(self, request_id, name, harness, folder, prompt, **optional):
        """Ask for a new agent. `prompt` is the text itself; `optional` may have model, effort and slice. Returns the
        request as a dict with its `outcome`, at first `running`. `request_id` is the caller's, 8 to 64 letters, digits,
        '_' and '-': after an error send the same one again, because the server acts on an id only once."""
        return self._send("POST", SESSIONS_PATH, dict(optional, id=request_id, name=name, harness=harness, folder=folder,
                                                      prompt=prompt))

    def act(self, request_id, action, name):
        """Ask for a `stop`, `clear` or `restart` of an agent. Answer and `request_id` as for start()."""
        # The server takes the path as sent, and a name may have an '@'.
        return self._send("POST", "%s/%s/%s" % (SESSIONS_PATH, quote(name, safe="@"), action), {"id": request_id})

    def request(self, request_id):
        """An earlier request with its `outcome`: running, ok, refused or unclear."""
        return self._send("GET", REQUESTS_PATH + quote(request_id, safe=""))

    def _send(self, method, path, body=None):
        # Socket timeouts count from the last byte, so a server that trickles could hold the caller for hours. The
        # request gets a thread, the caller waits timeout_s in all, and then cuts the connection under the thread.
        call = _Call(self, method, path, b"" if body is None else json.dumps(body).encode("ascii"))
        threading.Thread(target=call.run, name="fleet-api-client", daemon=True).start()
        try:
            result = call.result.get(timeout=self.timeout_s)
        except queue.Empty:
            call.cut()
            result = FleetApiError("no complete answer within %gs" % self.timeout_s)
        if isinstance(result, Exception):
            raise result
        return result


class _Call:
    """One request of a Client, on a thread of its own."""

    def __init__(self, client, method, path, body):
        self.client, self.method, self.path, self.body = client, method, path, body
        self.result = queue.SimpleQueue()       # the answer or an exception
        self.sock = None
        self.late = False

    def cut(self):
        self.late = True
        if self.sock is not None:
            try:
                # Not SSLSocket.shutdown, which drops the TLS state while the thread is still reading through it.
                socket.socket.shutdown(self.sock, socket.SHUT_RDWR)
            except OSError:
                pass

    def run(self):
        try:
            result = self._fetch()
        except FleetApiError as e:
            result = e
        except OSError as e:
            result = FleetApiError("no answer: %s" % e)
        except Exception as e:              # its text can quote what the server sent
            result = FleetApiError("no usable answer (%s)" % type(e).__name__)
        finally:
            if self.sock is not None:
                self.sock.close()
        self.result.put(result)

    def _fetch(self):
        client = self.client
        self.sock = socket.create_connection(client.address, timeout=client.timeout_s)
        kind = http.client.HTTPConnection
        if client.tls:
            kind = http.client.HTTPSConnection
            # The handshake comes after self.sock is set, so that cut() reaches it too.
            self.sock = ssl.create_default_context().wrap_socket(
                self.sock, server_hostname=client.address[0], do_handshake_on_connect=False)
        if self.late:
            raise FleetApiError("too late")
        if client.tls:
            self.sock.do_handshake()
        conn = kind(*client.address)
        conn.sock = self.sock
        conn.request(self.method, self.path, body=self.body or None,
                     headers=sign(client.key, self.method, self.path, client.host, self.body))
        with conn.getresponse() as response:
            if response.status not in (200, 202):      # a redirect too: the signature is for this host only
                raise FleetApiError("the server answered %d" % response.status, response.status)
            raw = response.read(client.max_bytes + 1)
        if len(raw) > client.max_bytes:
            raise FleetApiError("the answer is over %d bytes" % client.max_bytes, 200)
        answer = json.loads(raw)
        if not isinstance(answer, dict):
            raise FleetApiError("the answer is not a JSON object", 200)
        return answer

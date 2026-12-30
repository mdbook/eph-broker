"""oidc.py: the broker's own sign-in with an OpenID Connect provider, and the sessions it starts.

Used only with BROKER_AUTH_MODE=oidc (identity.py decides that); in the default header mode nothing here runs.

The login is the authorization code flow with PKCE:
  GET /auth/login?next=/path   remembers state, nonce and PKCE verifier on the server, ties them to this browser with a
                               cookie, and redirects to the provider.
  GET /auth/callback           takes the state back (once), trades the code for an id token, checks the token and
                               starts a session with a new id.
  GET /auth/logout             deletes the session on the server.

THE ID TOKEN'S SIGNATURE IS NOT CHECKED, on purpose. The token comes straight from the provider's token endpoint over
verified TLS, and OIDC Core 3.1.3.7 (6) allows the TLS check in place of the signature check in exactly that case. So
the broker needs no JWT library. It also means a token from anywhere else must never reach _claims(). Every endpoint has
to be https; plain http is accepted for a loopback issuer only, for tests.

A session is a random id in a cookie. The server keeps only a hash of the id, so the sessions file (mode 0600) holds
names and groups but nothing that signs anybody in. The user and groups are those of the sign-in: a change at the
provider counts from the next one, at the latest after BROKER_OIDC_SESSION_MAX_AGE_S.

Never logged: the client secret, codes, tokens, session ids and what the provider wrote in an error description.
"""
import base64, collections, hashlib, hmac, ipaddress, json, logging, math, os, re, secrets, ssl, tempfile, threading, time
import urllib.error, urllib.parse, urllib.request

log = logging.getLogger("eph-broker.oidc")

LOGIN, CALLBACK, LOGOUT = ROUTES = ("/auth/login", "/auth/callback", "/auth/logout")
HOME = "/dash.html"
# __Host-: the browser takes the cookie only with Secure, Path=/ and no Domain, so a sibling site can't plant one.
SESSION_COOKIE, LOGIN_COOKIE = "__Host-eph-session", "__Host-eph-login"
LOGIN_TTL_S = 600               # how long the person may take at the provider
LOGINS_MAX = 10000              # unfinished logins kept; anyone can start one, so the oldest go first
CLOCK_SKEW_S = 60
DISCOVERY_TTL_S = 3600
DISCOVERY_RETRY_S = 5           # after a failure, answer from memory this long instead of asking again
HTTP_TIMEOUT_S = 10
MAX_ANSWER_BYTES = 1024 * 1024
NEXT_MAX = 2000
_ID = re.compile(r"[A-Za-z0-9_-]{43}")          # secrets.token_urlsafe(32)
_PATH = re.compile(r"/(?!/)[!-\[\]-~]*")        # printable ASCII without a backslash, and never "//host"

Settings = collections.namedtuple("Settings", "issuer client_id secret public_url scopes user_claim groups_claim")


class Refused(Exception):
    """A sign-in that must not succeed. The text goes to the log and never holds a secret."""


class Unreachable(Refused):
    """The provider, or what is in front of it, did not answer or is not up, so trying again later may help."""


# ---------------------------------------------------------------- settings

def _url_ok(url, allow_loopback_http):
    try:
        u = urllib.parse.urlsplit(url)
        u.port                                  # raises on a malformed one
    except (ValueError, TypeError, AttributeError):
        return False
    if not u.hostname or u.username is not None or u.password is not None or u.fragment:
        return False
    if u.scheme == "https":
        return True
    try:
        return (u.scheme == "http" and allow_loopback_http
                and (u.hostname == "localhost" or ipaddress.ip_address(u.hostname).is_loopback))
    except ValueError:
        return False


def _setting(name, default=""):
    return (os.getenv(name) or "").strip() or default


def max_age():
    """Seconds a session lasts, from sign-in. Raises ValueError unless it is a positive number."""
    n = float(_setting("BROKER_OIDC_SESSION_MAX_AGE_S", "43200"))
    if not math.isfinite(n) or n <= 0:
        raise ValueError("expected a positive number")
    return n


def settings():
    """The validated settings. ValueError names the setting that is wrong, never a secret value."""
    issuer, client_id = _setting("BROKER_OIDC_ISSUER"), _setting("BROKER_OIDC_CLIENT_ID")
    public = _setting("BROKER_OIDC_PUBLIC_URL").rstrip("/")
    if not _url_ok(issuer, True) or urllib.parse.urlsplit(issuer).query:
        raise ValueError("BROKER_OIDC_ISSUER must be the provider's https:// issuer URL")
    if not client_id:
        raise ValueError("BROKER_OIDC_CLIENT_ID is not set")
    if not _url_ok(public, True) or urllib.parse.urlsplit(public).path or "?" in public:
        raise ValueError("BROKER_OIDC_PUBLIC_URL must be the broker's own address, https://host or https://host:port")
    secret = os.getenv(_setting("BROKER_OIDC_CLIENT_SECRET_ENV", "BROKER_OIDC_CLIENT_SECRET"))
    if not secret:
        raise ValueError("the variable named by BROKER_OIDC_CLIENT_SECRET_ENV is not set")
    scopes = _setting("BROKER_OIDC_SCOPES", "openid profile")
    if "openid" not in scopes.split():
        raise ValueError("BROKER_OIDC_SCOPES must contain openid")
    try:
        max_age()
    except ValueError:
        raise ValueError("BROKER_OIDC_SESSION_MAX_AGE_S must be a positive number of seconds") from None
    return Settings(issuer, client_id, secret, public, scopes, _setting("BROKER_OIDC_USER_CLAIM", "preferred_username"),
                    _setting("BROKER_OIDC_GROUPS_CLAIM", "groups"))


def state_folder():
    """Where the broker's journal goes, else eph-broker/ in the state home."""
    import coalescer
    beside = os.getenv("BROKER_STATE_PATH") or coalescer.COMPLETED_PATH
    return os.path.dirname(os.path.abspath(beside)) if beside else \
        os.path.join(os.getenv("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), "eph-broker")


def sessions_path():
    """BROKER_OIDC_SESSIONS_PATH, else oidc-sessions.json in state_folder()."""
    path = _setting("BROKER_OIDC_SESSIONS_PATH")
    return os.path.abspath(os.path.expanduser(path)) if path else os.path.join(state_folder(), "oidc-sessions.json")


# ---------------------------------------------------------------- cookies

def _cookie(headers, name):
    """The one well-formed value of our cookie, else None. Two copies are refused, not guessed between."""
    get_all = getattr(headers, "get_all", None)
    lines = (get_all("Cookie") or []) if get_all else [headers.get("Cookie") or ""]
    pairs = (part.partition("=") for line in lines for part in line.split(";"))
    found = [value.strip() for key, _, value in pairs if key.strip() == name]
    return found[0] if len(found) == 1 and _ID.fullmatch(found[0]) else None


def _set_cookie(name, value, age):
    return ("Set-Cookie", "%s=%s; Path=/; Max-Age=%d; Secure; HttpOnly; SameSite=Lax" % (name, value, age))


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


# ---------------------------------------------------------------- sessions

class Sessions:
    """digest of the session id -> {user, groups, created, issuer, client}, in memory and in sessions_path().

    A file that is there but can't be read may be fine a moment later. Until then it is read again on every use and never
    written, so nobody's session is lost: what happens meanwhile is kept in memory and added once the file can be read. A
    file that is no sessions file is renamed to <name>.unreadable, for an admin to look at."""

    def __init__(self):
        self._lock = threading.Lock()
        self._path = None
        self._all = {}
        self._loaded = False                    # on first use, and again while the file can't be read
        self._ended = set()                     # digests signed out while it couldn't
        self._told = False

    def _load(self):
        if self._loaded:
            return
        self._path, found = sessions_path(), {}
        try:
            with open(self._path, encoding="utf-8") as f:
                found = {k: r for k, r in json.load(f).items() if self._valid(r)}
        except FileNotFoundError:
            pass
        except OSError as e:
            if not self._told:
                log.error("oidc: sessions file %s not readable (%s). It is left alone and read again on the next request; "
                          "until then the people in it are signed out", self._path, type(e).__name__)
            self._told = True
            return
        except (ValueError, AttributeError, RecursionError) as e:
            self._set_aside(e)
        changed = bool(self._all or self._ended)
        self._all = {**{k: r for k, r in found.items() if k not in self._ended}, **self._all}
        self._loaded, self._ended = True, set()
        if changed:
            self._save()

    def _set_aside(self, why):
        aside = self._path + ".unreadable"
        try:
            os.replace(self._path, aside)
            kept = "It is kept as " + aside
        except OSError as e:
            kept = "It could not be renamed (%s)" % type(e).__name__
        log.error("oidc: sessions file %s is not one (%s), everybody has to sign in again. %s", self._path,
                  type(why).__name__, kept)

    @staticmethod
    def _valid(r):
        return (isinstance(r, dict) and isinstance(r.get("user"), str) and bool(r["user"])
                and isinstance(r.get("groups"), list) and all(isinstance(g, str) for g in r["groups"])
                and type(r.get("created")) in (int, float))

    @staticmethod
    def _left(r):
        """Seconds this session still has; 0 or less when it is over or belongs to another provider or client."""
        age = time.time() - r["created"]
        ours = r.get("issuer") == _setting("BROKER_OIDC_ISSUER") and r.get("client") == _setting("BROKER_OIDC_CLIENT_ID")
        return max_age() - age if ours and age >= -CLOCK_SKEW_S else 0

    def _save(self):
        if not self._loaded:
            return                              # it would replace the sessions that could not be read
        tmp = None
        try:
            os.makedirs(os.path.dirname(self._path), mode=0o700, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".oidc-sessions-", dir=os.path.dirname(self._path))   # mode 0600
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self._all, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self._path)
        except OSError as e:
            log.error("oidc: sessions file %s not saved (%s): after a restart sign-ins are lost and sign-outs undone",
                      self._path, type(e).__name__)
            if tmp and os.path.exists(tmp):
                os.unlink(tmp)

    def create(self, user, groups, issuer, client, replaces=None):
        """A new session; returns its id. `replaces` is the id this browser had before, which stops working."""
        sid = secrets.token_urlsafe(32)
        with self._lock:
            self._load()
            self._all = {k: r for k, r in self._all.items() if self._left(r) > 0}
            if replaces:
                self._forget(replaces)
            self._all[_digest(sid)] = {"user": user, "groups": groups, "created": time.time(), "issuer": issuer,
                                       "client": client}
            self._save()
        return sid

    def _forget(self, sid):
        """The record that is gone now, None when there was none."""
        if not self._loaded and len(self._ended) < LOGINS_MAX:      # anyone can ask for a sign-out, so there is a limit
            self._ended.add(_digest(sid))
        return self._all.pop(_digest(sid), None)

    def find(self, sid):
        """(record, seconds left) of a session that is still good, else (None, 0)."""
        with self._lock:
            self._load()
            record = self._all.get(_digest(sid))
        left = self._left(record) if record else 0
        return (record, left) if left > 0 else (None, 0)

    def delete(self, sid):
        """The user it belonged to, or None when there was no such session."""
        with self._lock:
            self._load()
            record = self._forget(sid)
            if record:
                self._save()
        return record["user"] if record else None


SESSIONS = Sessions()


def session(headers):
    """(record, seconds left) for the session cookie of a request, (None, 0) when nobody is signed in."""
    sid = _cookie(headers, SESSION_COOKIE)
    return SESSIONS.find(sid) if sid else (None, 0)


# ---------------------------------------------------------------- the provider

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        return None                             # the answer has to come from the endpoint we checked


def _fetch(url, data=None, headers=None):
    """One JSON object from the provider. Certificates are always verified. Raises Refused."""
    proxies = {k: v for k, v in urllib.request.getproxies().items() if k == "https"}   # TLS runs through it, unread
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler(proxies),
                                         urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    request = urllib.request.Request(url, data=data, headers={"Accept": "application/json", **(headers or {})})
    try:
        with opener.open(request, timeout=HTTP_TIMEOUT_S) as r:
            if r.status != 200:
                raise Refused("the provider answered %d" % r.status)
            raw = r.read(MAX_ANSWER_BYTES + 1)
    except Refused:
        raise
    except urllib.error.HTTPError as e:
        with e:
            kind = Unreachable if e.code in (502, 503, 504) else Refused
            raise kind("the provider answered %d%s" % (e.code, _error_code(e))) from None
    except Exception as e:                      # URLError, TLS, timeout, broken HTTP
        raise Unreachable("no answer from the provider (%s)" % type(getattr(e, "reason", e)).__name__) from None
    if len(raw) > MAX_ANSWER_BYTES:
        raise Refused("the provider's answer is too big")
    try:
        answer = json.loads(raw)
    except (ValueError, RecursionError):
        answer = None
    if not isinstance(answer, dict):
        raise Refused("the provider's answer is not a JSON object")
    return answer


def _error_code(response):
    """The OAuth error code of a refused request, such as invalid_client: what an admin needs to fix the setup."""
    try:
        code = json.loads(response.read(65536)).get("error")
    except Exception:
        return ""
    return " " + code if isinstance(code, str) and re.fullmatch(r"[a-z_]{1,64}", code) else ""


_discovery_lock = threading.Lock()
_discovery = {}                                 # issuer -> (good until, document or Refused); one issuer at a time


def discover(cfg):
    """The provider's discovery document, checked, from memory for DISCOVERY_TTL_S."""
    with _discovery_lock:                       # one request at a time, however many people wait
        until, found = _discovery.get(cfg.issuer, (0, None))
        if time.monotonic() >= until:
            try:
                found, ttl = _discover(cfg), DISCOVERY_TTL_S
            except Refused as e:
                found, ttl = e, DISCOVERY_RETRY_S
            _discovery.clear()
            _discovery[cfg.issuer] = (time.monotonic() + ttl, found)
    if isinstance(found, Refused):
        raise type(found)(str(found))
    return found


def _discover(cfg):
    doc = _fetch(cfg.issuer.rstrip("/") + "/.well-known/openid-configuration")
    if doc.get("issuer") != cfg.issuer:
        raise Refused("BROKER_OIDC_ISSUER is not the issuer the provider names (compare the trailing slash too): %r"
                      % str(doc.get("issuer"))[:200])
    loopback = cfg.issuer.startswith("http:")   # settings() let that through for loopback only
    for name in ("authorization_endpoint", "token_endpoint"):
        if not _url_ok(doc.get(name), loopback):
            raise Refused("the provider's %s is not an https URL" % name)
    return doc


def _trade(cfg, doc, code, verifier):
    """The id token for an authorization code."""
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": cfg.public_url + CALLBACK,
            "code_verifier": verifier}
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    methods = doc.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]     # the standard's default
    if "client_secret_basic" in methods:
        pair = "%s:%s" % (urllib.parse.quote_plus(cfg.client_id), urllib.parse.quote_plus(cfg.secret))
        headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
    elif "client_secret_post" in methods:
        form.update(client_id=cfg.client_id, client_secret=cfg.secret)
    else:
        raise Refused("the provider takes neither client_secret_basic nor client_secret_post")
    token = _fetch(doc["token_endpoint"], urllib.parse.urlencode(form).encode(), headers).get("id_token")
    if not isinstance(token, str):
        raise Refused("the provider sent no id token")
    return token


def _claims(token):
    """The claims of an id token that came straight from the token endpoint (see the top of this file)."""
    parts = token.split(".")
    try:
        if len(parts) != 3:
            raise ValueError
        claims = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except (ValueError, RecursionError):
        claims = None
    if not isinstance(claims, dict):
        raise Refused("the id token is not readable")
    return claims


def check_claims(cfg, claims, nonce, now=None):
    """(user, groups) from the claims of an id token. Raises Refused unless it is for us, for this login and in date."""
    now = time.time() if now is None else now
    if claims.get("iss") != cfg.issuer:
        raise Refused("the id token is from another issuer")
    audience = claims.get("aud")
    audience = [audience] if isinstance(audience, str) else audience
    if not isinstance(audience, list) or cfg.client_id not in audience:
        raise Refused("the id token is for another client")
    if claims.get("azp", None if len(audience) > 1 else cfg.client_id) != cfg.client_id:
        raise Refused("the id token was issued to another client")
    expires = claims.get("exp")
    if type(expires) not in (int, float) or not now - CLOCK_SKEW_S < expires < 1e12:     # NaN and Infinity fail too
        raise Refused("the id token has expired")
    got = claims.get("nonce")
    if not isinstance(got, str) or not hmac.compare_digest(got.encode("utf-8", "replace"), nonce.encode()):
        raise Refused("the id token has another nonce")
    user = claims.get(cfg.user_claim)
    user = user.strip() if isinstance(user, str) else ""
    # It goes into log lines and into a header for the dashboard modules, which HTTP limits to Latin-1.
    if not user or len(user) > 256 or not user.isprintable() or not user.isascii() and max(user) > "\xff":
        raise Refused("the id token has no usable %s claim (BROKER_OIDC_USER_CLAIM)" % cfg.user_claim)
    groups = claims.get(cfg.groups_claim)
    groups = [groups] if isinstance(groups, str) else groups if isinstance(groups, list) else []
    return user, [g for g in groups if isinstance(g, str) and g]


# ---------------------------------------------------------------- logins under way

_logins_lock = threading.Lock()
_logins = collections.OrderedDict()             # digest of the state -> (until, digest of the browser's id, nonce, verifier, next)


def _remember_login(state, *login):
    now = time.monotonic()
    with _logins_lock:
        while _logins and (len(_logins) >= LOGINS_MAX or next(iter(_logins.values()))[0] <= now):
            _logins.popitem(last=False)
        _logins[_digest(state)] = (now + LOGIN_TTL_S, *login)


def _take_login(state, browser):
    """(nonce, verifier, next) of the login `state` belongs to. Works once, and only in the browser that started it."""
    with _logins_lock:
        until, owner, *login = _logins.pop(_digest(state), (0, "", None))
    if time.monotonic() >= until:
        raise Refused("no login under way with this state (it is too old, or was used before)")
    if not browser or not hmac.compare_digest(owner, _digest(browser)):
        raise Refused("another browser started this login")
    return login


def safe_next(value):
    """Whether `value` is a path on this site that a sign-in may return to."""
    return (isinstance(value, str) and len(value) <= NEXT_MAX and bool(_PATH.fullmatch(value))
            and not value.startswith("/auth/"))


def login_url(path):
    """Where to send a browser that asked for `path` without a session."""
    return LOGIN + "?next=" + urllib.parse.quote(path if safe_next(path) else HOME, safe="")


# ---------------------------------------------------------------- routes

def _answer(handler, code, text, headers=()):
    body = (text + "\n").encode()
    handler.send_response(code)
    for name, value in (("Content-Type", "text/plain; charset=utf-8"), ("Content-Length", str(len(body))),
                        ("Cache-Control", "no-store"), ("Referrer-Policy", "no-referrer"), *headers):
        handler.send_header(name, value)
    handler._no_frame()
    handler.end_headers()
    handler.wfile.write(body)


def redirect(handler, location, headers=()):
    _answer(handler, 302, "Continue at " + location, [("Location", location), *headers])


def _query(handler):
    """The query as a dict. A parameter sent twice is left out, so nobody has to guess which copy counts."""
    found = urllib.parse.parse_qs(urllib.parse.urlsplit(handler.path).query)
    return {k: v[0] for k, v in found.items() if len(v) == 1}


def serve(handler, route):
    """GET on one of ROUTES. The caller has checked that the mode is oidc."""
    try:
        return {LOGIN: _login, CALLBACK: _callback, LOGOUT: _logout}[route](handler)
    except Unreachable as e:
        log.warning("oidc: sign-in not possible: %s", e)
        return _answer(handler, 503, "The sign-in provider does not answer. Open %s to try again in a moment." % HOME)
    except Refused as e:
        log.warning("oidc: sign-in refused: %s", e)
        return _answer(handler, 403, "Sign-in failed. Open %s to try again. The broker's log has the reason." % HOME)


def _login(handler):
    target = _query(handler).get("next", HOME)
    if not safe_next(target):
        return _answer(handler, 400, "The return address must be a path on this site.")
    cfg = settings()
    doc = discover(cfg)
    state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
    # Two tabs may sign in at once, so a browser keeps the id it has.
    browser = _cookie(handler.headers, LOGIN_COOKIE) or secrets.token_urlsafe(32)
    _remember_login(state, _digest(browser), nonce, verifier, target)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    query = urllib.parse.urlencode({
        "response_type": "code", "client_id": cfg.client_id, "redirect_uri": cfg.public_url + CALLBACK,
        "scope": cfg.scopes, "state": state, "nonce": nonce, "code_challenge": challenge,
        "code_challenge_method": "S256"})
    endpoint = doc["authorization_endpoint"]
    return redirect(handler, endpoint + ("&" if "?" in endpoint else "?") + query,
                    [_set_cookie(LOGIN_COOKIE, browser, LOGIN_TTL_S)])


def _callback(handler):
    query = _query(handler)
    nonce, verifier, target = _take_login(query.get("state", ""), _cookie(handler.headers, LOGIN_COOKIE))
    if "error" in query:
        code = query["error"]
        raise Refused("the provider said %s" % (code if re.fullmatch(r"[a-z_]{1,64}", code) else "no"))
    if not query.get("code"):
        raise Refused("the provider sent no code")
    cfg = settings()
    claims = _claims(_trade(cfg, discover(cfg), query["code"], verifier))
    user, groups = check_claims(cfg, claims, nonce)
    sid = SESSIONS.create(user, groups, cfg.issuer, cfg.client_id, replaces=_cookie(handler.headers, SESSION_COOKIE))
    log.info("oidc: sign-in user=%r groups=%d", user, len(groups))
    return redirect(handler, target, [_set_cookie(SESSION_COOKIE, sid, int(max_age()))])


def _logout(handler):
    if (handler.headers.get("Sec-Fetch-Site") or "none") not in ("none", "same-origin"):
        return _answer(handler, 403, "Another site asked to sign you out. Open %s yourself to do that." % LOGOUT)
    sid = _cookie(handler.headers, SESSION_COOKIE)
    user = SESSIONS.delete(sid) if sid else None
    if user:
        log.info("oidc: sign-out user=%r", user)
    return _answer(handler, 200, "Signed out of the broker. Open %s to sign in again." % HOME,
                   [_set_cookie(SESSION_COOKIE, "", 0)])

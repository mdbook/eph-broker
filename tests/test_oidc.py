#!/usr/bin/env python3
"""identity.py and oidc.py self-tests: the broker's own sign-in, against a fake provider on loopback.

stdlib assert only, same runner shape as test_events.py. The broker side is the real app.Handler on a loopback port.
"""
import base64, hashlib, http.client, http.server, itertools, json, os, stat, sys, tempfile, threading, time
import urllib.parse
from types import SimpleNamespace
from unittest.mock import Mock, patch

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
os.environ["BROKER_SITE_ENV"] = os.path.join(HERE, "fixtures", "site.test.conf")
os.environ["BROKER_CONFIG"] = os.path.join(HERE, "fixtures", "broker.test.json")
os.environ["BROKER_PROVENANCE_PATH"] = os.path.join(HERE, "fixtures", "provenance.test.json")
os.environ["BROKER_INBOX_ACCOUNTS"] = os.path.join(HERE, "fixtures", "inbox-accounts.test.json")
os.environ["CONFIG_DIR"] = os.path.join(HERE, "fixtures", "no-config")
import site_env  # noqa: F401

import actions
import app
import identity
import modhost
import oidc
import stream

PASS = []
CLIENT, SECRET = "eph-broker", "synthetic client+secret"
READ_TOKEN = "synthetic-read-token"
KEY = "vikunja:task:9001"
SID = "3f2b8c1e-9a4d-4e6f-8b7a-1c2d3e4f5a6b"
ACT = {"X-Broker-Action": "1", "Content-Type": "application/json"}
# What a client could send to pass for a signed-in operator in header mode.
FORGED = {"X-Auth-Username": "mallory", "X-Auth-Groups": "ops", "X-Broker-Proxy-Secret": "synthetic-proxy-secret"}


def ok(name):
    PASS.append(name); print(f"  PASS  {name}")


class Provider(http.server.BaseHTTPRequestHandler):
    """The fake provider. A test changes `claims`, `document` or `status` to make it misbehave."""

    def do_GET(self):
        self.answer({**self.server.document()})

    def do_POST(self):
        srv = self.server
        form = dict(urllib.parse.parse_qsl(self.rfile.read(int(self.headers["Content-Length"])).decode()))
        srv.trades.append((self.headers.get("Authorization"), form))
        login = srv.codes.pop(form.get("code"), None)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(form.get("code_verifier", "").encode()).digest())
        if srv.status != 200 or not login or login["code_challenge"] != challenge.rstrip(b"=").decode():
            return self.answer({"error": "invalid_grant", "error_description": "secret detail"}, max(srv.status, 400))
        claims = {"iss": srv.issuer, "aud": CLIENT, "sub": "1", "exp": time.time() + 300, "nonce": login["nonce"],
                  "preferred_username": "alice", "groups": ["users", "ops"], **srv.claims}
        body = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
        self.answer({"id_token": "e30." + body + ".c2ln", "access_token": "unused"})

    def answer(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class Broker:
    """app.Handler and the fake provider, both on loopback, with their settings in the environment."""

    def __init__(self, **env):
        self.env = env

    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.idp = self.listen(Provider)
        self.idp.issuer = "http://127.0.0.1:%d/app/" % self.idp.server_port
        self.idp.claims, self.idp.codes, self.idp.trades, self.idp.status = {}, {}, [], 200
        self.idp.extra = {}
        self.idp.document = lambda: {
            "issuer": self.idp.issuer, "authorization_endpoint": self.idp.issuer + "authorize?tenant=x",
            "token_endpoint": self.idp.issuer + "token", **self.idp.extra}
        self.web = self.listen(app.Handler)
        self.port = self.web.server_port
        env = {"BROKER_AUTH_MODE": "oidc", "BROKER_OIDC_ISSUER": self.idp.issuer, "BROKER_OIDC_CLIENT_ID": CLIENT,
               "BROKER_OIDC_CLIENT_SECRET": SECRET, "BROKER_OIDC_PUBLIC_URL": "http://127.0.0.1:%d" % self.port,
               "BROKER_OIDC_SESSIONS_PATH": os.path.join(self.tmp.name, "state", "sessions.json"),
               "BROKER_ACTIONS_ENABLED": "1", "BROKER_ACTIONS_GROUP": "ops", "BROKER_ACTIONS_AUDIT_HANDLE": "",
               "BROKER_ACTIONS_PROXY_SECRET": FORGED["X-Broker-Proxy-Secret"], "BROKER_STREAM_ENABLED": "1",
               "BROKER_STREAM_GROUP": "ops", "BROKER_STREAM_USER_HEADER": "X-Auth-Username",
               "BROKER_STREAM_GROUPS_HEADER": "X-Auth-Groups", **self.env}
        worker = SimpleNamespace(stream_session=SID)
        self.fake = SimpleNamespace(
            coalescer=SimpleNamespace(lock=threading.Lock(), live={KEY: {"state": "open_running"}}),
            adapter=SimpleNamespace(_lock=threading.Lock(), _workers={KEY: worker}),
            set_drain=Mock(return_value={"enabled": True}))
        self.patches = [patch.dict(os.environ, env), patch.object(app, "BROKER", self.fake),
                        patch.object(oidc, "SESSIONS", oidc.Sessions()), patch.object(stream, "POLL_S", 0.05),
                        patch.object(stream, "PROJECTS_DIR", self.tmp.name),
                        patch.object(app.dash, "snapshot", lambda *a, **kw: {"ok": True}),
                        patch.object(app.dash, "run_status", lambda *a: (200, {"ok": True})),
                        patch.object(actions.events, "emit")]
        for p in self.patches:
            p.start()
        oidc._discovery.clear()
        oidc._logins.clear()
        return self

    def __exit__(self, *a):
        for srv in (self.web, self.idp):
            srv.shutdown()
            srv.server_close()
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    @staticmethod
    def listen(handler):
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv

    def restart(self):
        """What a broker restart does to the sign-ins: only the file is left."""
        oidc.SESSIONS = oidc.Sessions()
        oidc._logins.clear()


class Browser:
    numbers = itertools.count()

    def __init__(self, broker):
        self.broker, self.jar = broker, {}

    def open(self, path, method="GET", body=None, **headers):
        """(response, body). `headers` in the names' own spelling through **{...}; cookies are kept as a browser does."""
        conn = http.client.HTTPConnection("127.0.0.1", self.broker.port, timeout=10)
        if self.jar:
            headers.setdefault("Cookie", "; ".join("%s=%s" % kv for kv in self.jar.items()))
        conn.request(method, path, body=body, headers=headers)
        r = conn.getresponse()
        for line in r.headers.get_all("Set-Cookie") or []:
            pair, *attributes = line.split("; ")
            assert {"Path=/", "Secure", "HttpOnly", "SameSite=Lax"} <= set(attributes), line
            assert pair.startswith("__Host-"), line
            name, _, value = pair.partition("=")
            self.jar[name] = value
            if "Max-Age=0" in attributes:
                del self.jar[name]
        if "event-stream" in (r.getheader("Content-Type") or ""):
            return r, conn
        data = r.read()
        conn.close()
        return r, data

    def start(self, path="/auth/login"):
        """Open the login and let the fake provider issue a code. Returns the parameters the provider got."""
        r, _ = self.open(path)
        assert r.status == 302, r.status
        url = urllib.parse.urlsplit(r.getheader("Location"))
        asked = dict(urllib.parse.parse_qsl(url.query))
        assert asked["tenant"] == "x" and url.path == "/app/authorize", url
        asked["code"] = "code/%d/" % next(self.numbers)       # a slash at the end must survive
        self.broker.idp.codes[asked["code"]] = asked
        return asked

    def callback(self, asked, **change):
        query = {"code": asked["code"], "state": asked["state"], **change}
        return self.open("/auth/callback?" + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None},
                                                                    safe="/"))

    def sign_in(self, path="/auth/login"):
        r, body = self.callback(self.start(path))
        assert r.status == 302 and oidc.SESSION_COOKIE in self.jar, (r.status, body)
        return r

    def signed_in(self):
        return self.open("/state")[0].status == 200


def refused(browser, r):
    assert r.status == 403 and oidc.SESSION_COOKIE not in browser.jar and not browser.signed_in(), r.status


def test_login_round_trip():
    with Broker() as b:
        me = Browser(b)
        r, _ = me.open("/dash.html?x=1")
        assert r.status == 302 and r.getheader("Location") == "/auth/login?next=%2Fdash.html%3Fx%3D1", r.getheader("Location")
        assert r.getheader("X-Frame-Options") == "DENY" and r.getheader("Cache-Control") == "no-store"
        asked = me.start(r.getheader("Location"))
        assert asked["response_type"] == "code" and asked["code_challenge_method"] == "S256"
        assert asked["client_id"] == CLIENT and asked["scope"] == "openid profile"
        assert asked["redirect_uri"] == "http://127.0.0.1:%d/auth/callback" % b.port
        r, _ = me.callback(asked)
        assert r.status == 302 and r.getheader("Location") == "/dash.html?x=1"
        (auth, form), = b.idp.trades
        assert base64.b64decode(auth.split()[1]).decode() == "eph-broker:synthetic+client%2Bsecret", auth
        assert form["redirect_uri"] == asked["redirect_uri"] and "client_secret" not in form
        assert me.signed_in() and me.open("/dash.html")[0].status == 200
        assert json.loads(me.open("/actions")[1]) == {"enabled": True, "allowed": True}
        (digest, record), = oidc.SESSIONS._all.items()
        assert (record["user"], record["groups"]) == ("alice", ["users", "ops"])
        assert digest == hashlib.sha256(me.jar[oidc.SESSION_COOKIE].encode()).hexdigest()
    ok("login: code flow with PKCE, state and nonce; back to the page the person came from")


def test_client_secret_post_when_basic_is_not_offered():
    with Broker() as b:
        b.idp.extra = {"token_endpoint_auth_methods_supported": ["client_secret_post"]}
        Browser(b).sign_in()
        (auth, form), = b.idp.trades
        assert auth is None and form["client_secret"] == SECRET and form["client_id"] == CLIENT
    ok("login: client_secret_post when the provider does not take client_secret_basic")


def test_bad_state_and_replay():
    with Broker() as b:
        for change in ({"state": "wrong"}, {"state": None}, {"code": None}, {"error": "access_denied"}):
            me = Browser(b)
            refused(me, me.callback(me.start(), **change)[0])
        assert b.idp.trades == [], "none of these may reach the token endpoint"
        me, other = Browser(b), Browser(b)
        asked = me.start()
        other.start()
        refused(other, other.callback(asked)[0])                # someone else's login (login CSRF)
        refused(me, me.callback(asked)[0])                      # and that try has used the state up
        asked = me.start()
        assert me.callback(asked)[0].status == 302
        b.idp.codes[asked["code"]] = asked                      # even if the provider took the code twice
        trades = len(b.idp.trades)
        me.jar.pop(oidc.SESSION_COOKIE)
        refused(me, me.callback(asked)[0])
        assert len(b.idp.trades) == trades
        asked = me.start()
        for k, v in oidc._logins.items():                       # took too long at the provider
            oidc._logins[k] = (0, *v[1:])
        refused(me, me.callback(asked)[0])
        tabs = me.start(), me.start()                           # two tabs of one browser both get in
        assert [me.callback(tab)[0].status for tab in tabs] == [302, 302]
    ok("callback: wrong, missing, foreign, old and replayed state are refused")


def test_bad_id_tokens():
    now = time.time()
    with Broker() as b:
        for claims in ({"nonce": "wrong"}, {"nonce": None}, {"nonce": 1}, {"aud": "other"}, {"aud": None}, {"aud": []},
                       {"aud": [CLIENT, "other"]}, {"aud": [CLIENT, "other"], "azp": "other"}, {"azp": "other"},
                       {"iss": "https://other.example.com/"}, {"iss": None}, {"iss": b.idp.issuer.rstrip("/")},
                       {"exp": now - 3600}, {"exp": None}, {"exp": str(now + 300)}, {"exp": float("nan")},
                       {"exp": float("inf")}, {"exp": True}, {"exp": 10 ** 400},
                       {"preferred_username": None}, {"preferred_username": " "}, {"preferred_username": "a\r\nb"},
                       {"preferred_username": "\u0142"}, {"preferred_username": ["alice"]}):
            b.idp.claims = claims
            me = Browser(b)
            refused(me, me.callback(me.start())[0])
        b.idp.claims = {}
        b.idp.status = 500
        me = Browser(b)
        with patch.object(oidc.log, "warning") as warning:
            refused(me, me.callback(me.start())[0])
        line = warning.call_args.args[0] % warning.call_args.args[1:]
        assert "500 invalid_grant" in line and "secret detail" not in line, line
        b.idp.status = 200
        for claims, groups in (({"aud": [CLIENT, "other"], "azp": CLIENT}, ["users", "ops"]), ({"groups": "ops"}, ["ops"]),
                               ({"groups": None}, []), ({"groups": ["a|ops", 7, ""]}, ["a|ops"])):
            b.idp.claims = claims
            me = Browser(b)
            me.sign_in()
            record, _ = oidc.SESSIONS.find(me.jar[oidc.SESSION_COOKIE])
            assert record["groups"] == groups, record
    ok("id token: wrong nonce, audience, issuer, expiry or user name is refused")


def test_claim_settings():
    with Broker(BROKER_OIDC_USER_CLAIM="email", BROKER_OIDC_GROUPS_CLAIM="https://example.com/roles",
                BROKER_OIDC_SCOPES="openid email") as b:
        b.idp.claims = {"email": "alice@example.com", "https://example.com/roles": ["r1"]}
        me = Browser(b)
        assert me.start()["scope"] == "openid email"
        me.sign_in()
        viewer = identity.who({"Cookie": "%s=%s" % (oidc.SESSION_COOKIE, me.jar[oidc.SESSION_COOKIE])})
        assert viewer[:3] == ("person", "alice@example.com", ("r1",)), viewer
    ok("settings: the user claim, the groups claim and the scopes")


def test_return_address_stays_on_this_site():
    with Broker() as b:
        for bad in ("https://evil.example.com/", "//evil.example.com", "/\\evil.example.com", "\\\\evil.example.com",
                    "/\t/evil.example.com", "javascript:alert(1)", "dash.html", "", "/a\r\nSet-Cookie: x=1", "/auth/logout",
                    "/" + "a" * 3000, "/\u0142"):
            assert not oidc.safe_next(bad), bad
            r, _ = Browser(b).open("/auth/login?" + urllib.parse.urlencode({"next": bad}))
            # An empty parameter counts as none, which means the dashboard.
            assert r.status == (302 if bad == "" else 400) and "evil" not in (r.getheader("Location") or ""), bad
        assert oidc.login_url("//evil.example.com") == "/auth/login?next=%2Fdash.html"
        me = Browser(b)
        assert me.sign_in("/auth/login?next=%2Fruns%2Fa%252Fb%3Fx%3D1").getheader("Location") == "/runs/a%2Fb?x=1"
    ok("login: a return address on another site is refused")


def test_provider_address_is_checked():
    with Broker() as b:
        for extra in ({"issuer": "https://other.example.com/"}, {"token_endpoint": "http://192.0.2.1/token"},
                      {"authorization_endpoint": "javascript:alert(1)"}, {"token_endpoint": None}):
            oidc._discovery.clear()
            b.idp.extra = extra
            assert Browser(b).open("/auth/login")[0].status == 403, extra
        b.idp.extra = {}
        assert Browser(b).open("/auth/login")[0].status == 403, "a failure is remembered for a moment"
    cfg = SimpleNamespace(issuer="https://idp.example.com")
    with patch.object(oidc, "_fetch", return_value={"issuer": cfg.issuer, "authorization_endpoint": "https://a.example.com/",
                                                    "token_endpoint": "http://127.0.0.1/token"}):
        try:
            oidc._discover(cfg)
            raise AssertionError("an https issuer must not name an http endpoint")
        except oidc.Refused:
            pass
    ok("discovery: another issuer or an endpoint without https is refused")


def test_config_refuses_startup():
    good = {"BROKER_AUTH_MODE": "oidc", "BROKER_OIDC_ISSUER": "https://idp.example.com/", "BROKER_OIDC_CLIENT_ID": "c",
            "BROKER_OIDC_CLIENT_SECRET": SECRET, "BROKER_OIDC_PUBLIC_URL": "https://broker.example.com"}
    with patch.dict(os.environ, good):
        identity.check_config()
        for bad in ({"BROKER_AUTH_MODE": "odic"}, {"BROKER_OIDC_ISSUER": ""}, {"BROKER_OIDC_ISSUER": "http://idp.example.com"},
                    {"BROKER_OIDC_ISSUER": "https://user@idp.example.com"}, {"BROKER_OIDC_CLIENT_ID": ""},
                    {"BROKER_OIDC_CLIENT_SECRET": ""}, {"BROKER_OIDC_PUBLIC_URL": "http://broker.example.com"},
                    {"BROKER_OIDC_PUBLIC_URL": "https://broker.example.com/sub"}, {"BROKER_OIDC_SCOPES": "profile"},
                    {"BROKER_OIDC_SESSION_MAX_AGE_S": "0"}, {"BROKER_OIDC_SESSION_MAX_AGE_S": "nan"},
                    {"BROKER_OIDC_SESSION_MAX_AGE_S": "12h"}):
            with patch.dict(os.environ, bad):
                try:
                    identity.check_config()
                except ValueError as e:
                    assert next(iter(bad)) in str(e) or "BROKER_OIDC_CLIENT_SECRET_ENV" in str(e), (bad, e)
                    assert SECRET not in str(e)
                else:
                    raise AssertionError(bad)
        with patch.dict(os.environ, {"BROKER_AUTH_MODE": "odic"}):
            assert identity.mode() == "oidc", "a typo must not fall back to trusting headers"
    with patch.dict(os.environ):
        os.environ.pop("BROKER_AUTH_MODE", None)
        assert identity.mode() == "headers"
        identity.check_config()
    ok("settings: an unknown mode, http issuer or missing value refuses startup; the default is header mode")


def test_client_headers_are_ignored():
    with Broker() as b:
        nobody = Browser(b)
        for path in ("/state", "/actions", "/actions/settings", "/stream/" + KEY, "/history/%s/%s" % (KEY, SID[:8])):
            assert nobody.open(path, **FORGED)[0].status == 401, path
        assert nobody.open("/actions/drain", "POST", '{"enabled": true}', **FORGED, **ACT)[0].status == 401
        b.idp.claims = {"groups": ["users"]}
        me = Browser(b)
        me.sign_in()
        assert json.loads(me.open("/actions", **FORGED)[1])["allowed"] is False
        assert me.open("/actions/drain", "POST", '{"enabled": true}', **FORGED, **ACT)[0].status == 403
        assert me.open("/stream/" + KEY, **FORGED)[0].status == 403
        b.fake.set_drain.assert_not_called()
    ok("oidc mode: identity headers and the proxy secret from a client do nothing, signed in or not")


def test_pages_need_a_session():
    pages = ("/dash", "/state", "/state?hist=5", "/state/", "/runs/x", "/stream/x", "/stream-status/x", "/history/x/y",
             "/viewer/agents/ui.js", "/viewer-status", "/actions", "/actions/settings", "/actions/rerun/9001",
             "/fleetctl/status", "/no-such-page", "//state")
    with Broker() as b:
        nobody = Browser(b)
        for path in pages:
            assert nobody.open(path)[0].status == 401, path
            r, _ = nobody.open(path, Accept="text/html,*/*")
            assert r.status == 302 and r.getheader("Location").startswith("/auth/login?next=%2F"), path
        assert nobody.open("/dash.html")[0].status == 302
        assert nobody.open("/")[0].getheader("Location") == "/dash.html"
        for path in ("/viewer/agents/send", "/actions/drain"):
            assert nobody.open(path, "POST", "{}", **ACT)[0].status == 401, path
        with patch.object(app, "BROKER", SimpleNamespace(drain_status=Mock(side_effect=app.StateError))):
            assert nobody.open("/health")[0].status == 503, "/health answers for itself"
        for path in ("/rerun", "/drain", "/message", "/reconcile", "/move-to-front", "/catalog/refresh", "/canary",
                     "/webhooks/gitlab"):
            r, body = nobody.open(path, "POST", "{}")
            assert r.status == 401 and b"bad or missing X-" in body, (path, body)
    ok("oidc mode: every human page needs a session, /health and the machine endpoints keep their own rules")


def test_read_tokens():
    bearer = lambda value: {"Authorization": "Bearer " + value}
    with Broker(BROKER_READ_TOKENS="n8n=EPH_TEST_READ_A, backup=EPH_TEST_READ_B,gone=EPH_TEST_READ_C",
                EPH_TEST_READ_A=READ_TOKEN, EPH_TEST_READ_B=READ_TOKEN + "-b", EPH_TEST_READ_C="short") as b:
        script = Browser(b)
        for value, name in ((READ_TOKEN, "n8n"), (READ_TOKEN + "-b", "backup")):
            assert identity.who(bearer(value), "127.0.0.1") == ("token", name, (), None)
            for path in ("/state", "/dash", "/runs/x"):
                assert script.open(path, **bearer(value))[0].status == 200, path
        token = bearer(READ_TOKEN)
        assert script.open("/fleetctl/status", **token)[0].status == 404          # let in, but fleetctl is off
        for path in ("/actions", "/actions/settings", "/stream/" + KEY, "/history/x/y", "/viewer-status", "/viewer/a/b"):
            assert script.open(path, **token)[0].status == 401, path
        assert script.open("/actions/drain", "POST", "{}", **token, **ACT)[0].status == 401
        for bad in (bearer("wrong"), bearer(""), bearer("short"), {"Authorization": READ_TOKEN},
                    {"Authorization": "Basic " + READ_TOKEN}):
            assert script.open("/state", **bad)[0].status == 401, bad
        for value in ("", "n8n=EPH_TEST_UNSET"):
            with patch.dict(os.environ, {"BROKER_READ_TOKENS": value}):
                assert script.open("/state", **token)[0].status == 401, value
        for value in (READ_TOKEN, "a=X,a=Y", "=X", "a=", "a b=X"):
            with patch.dict(os.environ, {"BROKER_READ_TOKENS": value}):
                try:
                    identity.check_config()
                except ValueError as e:
                    assert READ_TOKEN not in str(e)
                else:
                    raise AssertionError(value)
        with patch.dict(os.environ, {"BROKER_AUTH_MODE": "headers"}):
            assert identity.who(token).kind == "nobody"
    ok("read tokens: each named one opens the status JSON only; unset, short or wrong ones open nothing")


def test_who_names_the_kind():
    nobody = ("nobody", "", (), None)
    with Broker() as b:
        assert identity.who({}) == identity.who({}, "192.0.2.1") == nobody
        assert identity.who({}, "127.0.0.1") == identity.who({}, "::1") == ("local", "", (), None)
        assert identity.who({"X-Forwarded-For": "192.0.2.1"}, "127.0.0.1") == nobody, "came through a proxy"
        assert Browser(b).open("/state")[0].status == 401, "being local opens nothing"
        me = Browser(b)
        me.sign_in()
        viewer = identity.who({"Cookie": "%s=%s" % (oidc.SESSION_COOKIE, me.jar[oidc.SESSION_COOKIE])}, "127.0.0.1")
        assert viewer[:3] == ("person", "alice", ("users", "ops")) and abs(viewer.ends - time.time() - 43200) < 30, viewer
        with patch.dict(os.environ, {"BROKER_AUTH_MODE": "headers"}):
            assert identity.who(FORGED, "127.0.0.1") == ("person", "mallory", ("ops",), None)
            assert identity.who({}, "127.0.0.1").kind == "local"
    ok("who: person, token, local or nobody, with name, groups and the end of the session")


def test_actions_keep_the_browser_checks():
    with Broker() as b:
        me = Browser(b)
        me.sign_in()
        go = lambda **headers: me.open("/actions/drain", "POST", '{"enabled": true}', **headers)[0].status
        for bad in ({"Content-Type": "application/json"}, {**ACT, "Content-Type": "text/plain"},
                    {**ACT, "Sec-Fetch-Site": "cross-site"}, {**ACT, "Sec-Fetch-Site": "same-site"}):
            assert go(**bad) == 403, bad
        b.fake.set_drain.assert_not_called()
        with patch.dict(os.environ, {"BROKER_ACTIONS_PROXY_SECRET": ""}):
            assert go(**ACT) == 200, "the session takes the place of the proxy secret"
        b.fake.set_drain.assert_called_once_with(True)
    ok("actions: X-Broker-Action, JSON and same origin still count; a session replaces the proxy secret")


def test_modules_get_the_session_user():
    class Module(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({k: v for k, v in self.headers.items() if k.startswith("X-")}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    with Broker(BROKER_MODULE_AGENTS_GROUP="users") as b:
        srv = b.listen(Module)
        with patch.dict(os.environ, {"BROKER_MODULES": "agents", "BROKER_MODULE_AGENTS_CMD": "",
                                     "BROKER_MODULE_AGENTS_UPSTREAM": "http://127.0.0.1:%d" % srv.server_port}):
            b.fake.module_host = modhost.Host()
        b.fake.module_host.modules["agents"]._state("up")
        me = Browser(b)
        me.sign_in()
        r, body = me.open("/viewer/agents/x", **FORGED, **{"X-Viewer-User": "mallory"})
        assert json.loads(body) == {"X-Viewer-User": "alice", "X-Viewer-Can-Act": "1"}, body
        assert list(json.loads(me.open("/viewer-status")[1])) == ["agents"]
        b.idp.claims = {"groups": ["guests"]}
        me.sign_in()
        assert me.open("/viewer/agents/x")[0].status == 403
        srv.shutdown()
        srv.server_close()
    ok("modules: X-Viewer-User and X-Viewer-Can-Act come from the session")


def test_session_id_and_logout():
    with Broker() as b:
        me = Browser(b)
        me.jar[oidc.SESSION_COOKIE] = planted = "A" * 43
        assert not me.signed_in()
        me.sign_in()
        first = me.jar[oidc.SESSION_COOKIE]
        assert first != planted
        me.sign_in()
        second = me.jar[oidc.SESSION_COOKIE]
        assert second != first and me.signed_in()
        old = Browser(b)
        old.jar[oidc.SESSION_COOKIE] = first
        assert not old.signed_in(), "the id from before the new sign-in is dead"
        cookie = "%s=%s" % (oidc.SESSION_COOKIE, second)
        assert old.open("/state", Cookie=cookie)[0].status == 200
        assert old.open("/state", Cookie=cookie + "; " + cookie)[0].status == 401, "two copies"
        assert me.open("/auth/logout", **{"Sec-Fetch-Site": "cross-site"})[0].status == 403 and me.signed_in()
        assert me.open("/auth/logout")[0].status == 200 and oidc.SESSION_COOKIE not in me.jar
        assert old.open("/state", Cookie=cookie)[0].status == 401, "logout ends it on the server"
        b.restart()
        assert old.open("/state", Cookie=cookie)[0].status == 401, "and it stays ended after a restart"
    ok("session: a new id at every sign-in, dead after logout")


def test_session_survives_a_restart_and_ends_in_time():
    with Broker(BROKER_OIDC_SESSION_MAX_AGE_S="3600") as b:
        me = Browser(b)
        me.sign_in()
        path = oidc.sessions_path()
        with open(path) as f:
            text = f.read()
        assert me.jar[oidc.SESSION_COOKIE] not in text and SECRET not in text and "alice" in text
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
        b.restart()
        assert me.signed_in()
        with patch.dict(os.environ, {"BROKER_OIDC_CLIENT_ID": "other"}):
            assert not me.signed_in(), "a session belongs to one client at one provider"
        real = time.time
        with patch.object(oidc.time, "time", lambda: real() + 3590):
            assert me.signed_in()
        with patch.object(oidc.time, "time", lambda: real() + 3601):
            assert not me.signed_in()
            b.restart()
            assert not me.signed_in()
        with open(path, "w") as f:
            f.write("{broken")
        b.restart()
        with patch.object(oidc.log, "error") as error:
            assert not me.signed_in() and error.call_count == 1
        me.sign_in()
        assert me.signed_in()
    ok("session: survives a restart, ends at its maximum age, and a broken file only signs people out")


def test_a_sessions_file_that_can_not_be_read_is_kept():
    with Broker() as b:
        me, left = Browser(b), Browser(b)
        me.sign_in()
        left.sign_in()
        path, real = oidc.sessions_path(), open
        fails = lambda name, *a, **kw: (_ for _ in ()).throw(OSError(5, "I/O error")) if name == path else real(name, *a, **kw)
        b.restart()
        with patch.object(oidc, "open", fails, create=True), patch.object(oidc.log, "error") as error:
            assert not me.signed_in() and not left.signed_in()
            left.open("/auth/logout")
            new = Browser(b)
            new.sign_in()
            assert new.signed_in() and error.call_count == 1, "said once, and signing in works"
        gone = Browser(b)
        assert me.signed_in() and new.signed_in() and not gone.signed_in(), "nobody lost a session"
        b.restart()
        assert me.signed_in() and new.signed_in(), "both are in the file"
        assert len(oidc.SESSIONS._all) == 2, "the sign-out from meanwhile counts too"
        with open(path, "w") as f:
            f.write("{broken")
        b.restart()
        assert not me.signed_in()
        with open(path + ".unreadable") as f:
            assert f.read() == "{broken", "kept for an admin"
    ok("session: a file that can't be read for a moment is not overwritten, a broken one is kept aside")


def test_a_silent_provider_is_a_503():
    with Broker() as b:
        me = Browser(b)
        asked = me.start()
        with patch.object(oidc.urllib.request.OpenerDirector, "open", side_effect=TimeoutError()):
            r, body = me.callback(asked)
            assert r.status == 503 and b"does not answer" in body
            oidc._discovery.clear()
            assert [me.open("/auth/login")[0].status for _ in range(2)] == [503, 503], "from memory too"
        oidc._discovery.clear()
        for status in (502, 503, 504):          # what is in front of the provider answers
            b.idp.status = status
            assert me.callback(me.start())[0].status == 503, status
        b.idp.status = 200
        oidc._discovery.clear()
        me.sign_in()
        page = me.open("/dash.html")[1]
        assert b'href="/auth/logout"' in page
    ok("login: 503 while the provider does not answer, and the page has a sign-out link")


def test_stream_ends_with_the_session():
    with Broker(BROKER_OIDC_SESSION_MAX_AGE_S="2") as b:
        for how in ("logout", "age"):
            me = Browser(b)
            me.sign_in()
            r, conn = me.open("/stream/" + KEY)
            assert r.status == 200
            started = time.monotonic()
            if how == "logout":
                me.open("/auth/logout")
            assert r.read() == b"" and time.monotonic() - started < 5, how       # returns when the server closes
            conn.close()
            assert me.open("/stream/" + KEY)[0].status == 401
    ok("a live stream ends at logout and at the session's age")


def test_module_stream_ends_with_the_session():
    signed_in = iter((True, False))
    handler = Mock(path="/viewer/agents/events", command="GET", headers={})
    response = Mock(status=200)
    response.read1.side_effect = [b"one", b"two", b"three", b""]
    response.getheader.return_value = None
    with patch.dict(os.environ, {"BROKER_MODULES": "agents", "BROKER_MODULE_AGENTS_CMD": "",
                                 "BROKER_MODULE_AGENTS_UPSTREAM": "/unused.sock"}):
        host = modhost.Host()
    host.modules["agents"]._state("up")
    conn = Mock()
    conn.getresponse.return_value = response
    with patch.object(modhost, "allowed", return_value=(True, "alice")), patch.object(modhost, "can_act", return_value=False), \
            patch.object(host.modules["agents"], "connection", return_value=conn), \
            patch.object(modhost.identity, "still_valid", lambda headers: next(signed_in)):
        modhost.serve(handler, host)
    assert [c.args[0] for c in handler.wfile.write.call_args_list] == [b"one"]
    ok("a module's stream sends nothing more once the session is over")


def test_header_mode_has_no_login():
    with Broker(BROKER_AUTH_MODE="") as b:
        nobody = Browser(b)
        for route in oidc.ROUTES:
            assert nobody.open(route)[0].status == 404, route
        assert nobody.open("/state")[0].status == 200 and nobody.open("/dash.html")[0].status == 200
        assert json.loads(nobody.open("/actions")[1])["allowed"] is False
        assert json.loads(nobody.open("/actions", **FORGED)[1])["allowed"] is True
        assert b.idp.trades == [] and not os.path.exists(oidc.sessions_path())
    ok("header mode: no login routes, no session file, the trusted headers decide")


def test_unfinished_logins_are_bounded():
    with patch.object(oidc, "LOGINS_MAX", 3), patch.object(oidc, "_logins", type(oidc._logins)()):
        for i in range(5):
            oidc._remember_login(str(i), oidc._digest("b"), "n", "v", "/")
        assert len(oidc._logins) == 3
        try:
            oidc._take_login("0", "b")
            raise AssertionError("the oldest should be gone")
        except oidc.Refused:
            pass
        assert oidc._take_login("4", "b") == ["n", "v", "/"]
    ok("login: unfinished logins are bounded, the oldest go first")


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    print(f"running {len(tests)} sign-in self-tests...")
    failures = 0
    for t in tests:
        try:
            t()
        except Exception as e:
            failures += 1
            print(f"  FAIL  {t.__name__}: {type(e).__name__}: {e}")
    print(f"{len(PASS)} passed, {failures} failed")
    sys.exit(1 if failures else 0)

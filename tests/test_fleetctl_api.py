#!/usr/bin/env python3
"""Signed requests between two boxes (fleetctl/fleet_api.py): signing, the client against bad servers, and the endpoint
on the real `python3 -m fleetctl serve`. Keys are made up on every run."""
import contextlib
import http.client
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_fleetctl_service as TV      # sets the fixture env before site_env is imported
from fleetctl import fleet_api as A
from fleetctl import service as V

KEY, OTHER = secrets.token_hex(32).encode(), secrets.token_hex(32).encode()
NOW = 1_700_000_000
LOG = "eph-broker.fleetctl.fleet_api"


class Signing(unittest.TestCase):
    def check(self, headers, key=KEY, method="GET", path="/p?a=1", host="box-b", body=b"x", seen=None, now=NOW):
        A.verify(key, headers, method, path, host, body, seen or A.SeenNonces(), now)

    def signed(self, now=NOW):
        return A.sign(KEY, "GET", "/p?a=1", "box-b", b"x", now=now)

    def refused(self, reason, headers, **changed):
        with self.assertRaises(A.Refused) as e:
            self.check(headers, **changed)
        self.assertIn(reason, str(e.exception))

    def test_good_request(self):
        self.check(self.signed())

    def test_anything_changed_is_refused(self):
        for changed in (dict(key=OTHER), dict(method="POST"), dict(path="/p?a=2"), dict(path="/p"),
                        dict(host="box-c"), dict(body=b"y"), dict(body=b"")):
            with self.subTest(list(changed)):
                self.refused("does not match", self.signed(), **changed)
        for name, value in ((A.TIME_HEADER, str(NOW + 1)), (A.NONCE_HEADER, "0" * 32), (A.SIGNATURE_HEADER, "\xff")):
            with self.subTest(name):
                self.refused("does not match", dict(self.signed(), **{name: value}))

    def test_missing_or_malformed_headers(self):
        for name, value in ((A.TIME_HEADER, "nan"), (A.TIME_HEADER, "-1"), (A.NONCE_HEADER, "short"),
                            (A.SIGNATURE_HEADER, ""), (A.TIME_HEADER, None), (A.NONCE_HEADER, None),
                            (A.SIGNATURE_HEADER, None)):
            with self.subTest(name=name, value=value):
                self.refused("not signed", dict(self.signed(), **{name: value}))

    def test_old_and_future_times(self):
        for age in (60, -60):
            self.check(self.signed(NOW - age))
        for age in (61, -61):
            self.refused("60 seconds", self.signed(NOW - age))

    def test_a_repeat_is_refused_as_long_as_its_time_is_good(self):
        seen, headers = A.SeenNonces(), self.signed(NOW + 60)
        self.check(headers, seen=seen)
        for now in (NOW, NOW + 120):
            self.refused("sent before", headers, seen=seen, now=now)
        self.check(self.signed(NOW + 121), seen=seen, now=NOW + 121)
        self.assertEqual(len(seen._until), 1, "values that are too old are forgotten")

    def test_a_refused_request_is_not_remembered(self):
        seen, headers = A.SeenNonces(), self.signed()
        self.refused("does not match", headers, seen=seen, key=OTHER)
        self.assertEqual(seen._until, {})


class Key(unittest.TestCase):
    def key(self, **env):
        with patch.dict(os.environ, env, clear=True):
            return A.key_from_env()

    def test_good_and_off(self):
        self.assertEqual(self.key(FLEETCTL_API_KEY_ENV="K", K="k" * 32), b"k" * 32)
        self.assertIsNone(self.key(K="k" * 32))

    def test_refused_without_naming_the_value(self):
        text = KEY.decode()
        for env, reason in ((dict(FLEETCTL_API_KEY_ENV=text), "not set"),       # the key instead of its name
                            (dict(FLEETCTL_API_KEY_ENV="K", K=text[:31]), "shorter than 32"),
                            (dict(FLEETCTL_API_KEY_ENV="K", K=text, BROKER_HMAC_SECRET=text), "/event key"),
                            (dict(FLEETCTL_API_KEY_ENV="K", K=text, HMAC_SECRET_ENV="E", E=text), "/event key")):
            with self.subTest(reason), self.assertLogs(LOG, "ERROR") as logs:
                self.assertIsNone(self.key(**env))
                self.assertIn(reason, logs.output[0])
                self.assertNotIn(text[:31], logs.output[0])


class ClientRules(unittest.TestCase):
    def test_urls(self):
        for url in ("https://box-b.example.com", "https://box-b.example.com:8443/", "http://127.0.0.1:1",
                    "http://localhost:1", "http://[::1]:1"):
            A.Client(url, "box-b", KEY)
        for url in ("http://box-b.example.com", "http://192.0.2.1:80", "http://127.0.0.1.example.com", "ftp://127.0.0.1",
                    "box-b", "https://", "https://u:p@box-b.example.com", "https://box-b.example.com/x",
                    "https://box-b.example.com?x", "https://box-b.example.com:x"):
            with self.subTest(url), self.assertRaises(ValueError):
                A.Client(url, "box-b", KEY)

    def test_settings(self):
        env = dict(FLEETCTL_API_KEY_ENV="K", K=KEY.decode())
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(A.Client.from_env("https://box-b.example.com", "box-b").key, KEY)
            with self.assertRaises(ValueError):
                A.Client.from_env("http://192.0.2.1", "box-b")
            os.environ["FLEETCTL_API_ALLOW_HTTP"] = "1"
            A.Client.from_env("http://192.0.2.1", "box-b")
            del os.environ["FLEETCTL_API_KEY_ENV"]
            with self.assertRaises(ValueError):
                A.Client.from_env("https://box-b.example.com", "box-b")
        for host, key in (("", KEY), ("box-b", b"short"), ("box-b", None)):
            with self.assertRaises(ValueError):
                A.Client("https://box-b.example.com", host, key)


class BadServers(unittest.TestCase):
    """The client against servers that send whatever a case wants."""

    @contextlib.contextmanager
    def server(self, answer, context=None):
        """Run answer(connection, request bytes) for each connection. Yields (port, the requests so far)."""
        requests, stop = [], threading.Event()
        listener = socket.create_server(("127.0.0.1", 0))

        def loop():
            while True:
                try:
                    conn = listener.accept()[0]
                except OSError:
                    return
                if stop.is_set():
                    conn.close()
                    return
                with contextlib.suppress(OSError):
                    if context is not None:
                        conn = context.wrap_socket(conn, server_side=True)
                    requests.append(conn.recv(65536))
                    answer(conn, requests[-1])
                conn.close()

        thread = threading.Thread(target=loop, daemon=True)
        thread.start()
        port = listener.getsockname()[1]
        try:
            yield port, requests
        finally:
            stop.set()
            with contextlib.suppress(OSError):
                socket.create_connection(("127.0.0.1", port), timeout=5).close()    # wakes accept()
            thread.join(30)
            listener.close()
        self.assertFalse(thread.is_alive(), "the client left its connection open")

    def failure(self, port, scheme="http", **limits):
        with self.assertRaises(A.FleetApiError) as e:
            A.Client("%s://127.0.0.1:%d" % (scheme, port), "box-b", KEY, **dict(dict(timeout_s=20), **limits)).status()
        return e.exception

    def test_a_redirect_is_not_followed(self):
        with self.server(lambda c, r: None) as (target, reached):
            for code in (301, 302, 307, 308):
                head = "HTTP/1.1 %d X\r\nLocation: http://127.0.0.1:%d/\r\nContent-Length: 0\r\n\r\n" % (code, target)
                with self.server(lambda c, r: c.sendall(head.encode())) as (port, requests):
                    self.assertEqual(self.failure(port).status, code)
                    self.assertEqual(len(requests), 1)
            self.assertEqual(reached, [])

    def test_a_huge_answer_is_cut_off(self):
        sent = []

        def huge(conn, _request):
            conn.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
            for _ in range(2000):
                sent.append(conn.send(b" " * 65536))

        with self.server(huge) as (port, _):
            self.assertIn("over 1000 bytes", str(self.failure(port, max_bytes=1000)))
        self.assertLess(len(sent), 2000)

    def test_silent_and_trickling_servers(self):
        def silent(conn, _request):
            conn.recv(1)                        # until the client gives up

        def trickle(conn, _request):
            for _ in range(2000):               # never a pause as long as the time limit
                conn.sendall(b"H")
                time.sleep(0.05)

        for answer in (silent, trickle):
            for scheme in ("http", "https"):    # as https, the server never gets past the handshake
                with self.subTest(answer.__name__ + " " + scheme), self.server(answer) as (port, _):
                    start = time.monotonic()
                    error = str(self.failure(port, scheme, timeout_s=0.5))
                    self.assertLess(time.monotonic() - start, 15)
                    if (answer, scheme) != (trickle, "https"):      # that one is no TLS at all and fails sooner
                        self.assertRegex(error, r"0\.5s|timed out")     # the socket can give up just before the deadline does

    def test_a_server_that_repeats_the_request_gets_nothing_into_the_error(self):
        with self.server(lambda c, request: c.sendall(request.replace(b"GET", b"no http"))) as (port, requests):
            error = str(self.failure(port))
        signature = requests[0].split(A.SIGNATURE_HEADER.encode() + b": ")[1].split(b"\r\n")[0].decode()
        self.assertEqual(len(signature), 64)
        self.assertNotIn(signature, error)
        self.assertNotIn(A.STATUS_PATH, error)

    def test_answers_that_are_not_an_object(self):
        for body in (b"[]", b"{", b"\xff"):
            with self.subTest(body), self.server(
                    lambda c, r: c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(body) + body)) as (p, _):
                self.failure(p)

    def test_https(self):
        openssl = shutil.which("openssl")
        if not openssl:
            self.skipTest("no openssl command to make a certificate with")
        with tempfile.TemporaryDirectory() as tmp:
            cert, key = tmp + "/cert.pem", tmp + "/key.pem"
            subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=localhost",
                            "-addext", "subjectAltName=DNS:localhost", "-keyout", key, "-out", cert],
                           check=True, capture_output=True)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            with self.server(lambda c, r: c.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: 11\r\n\r\n{"ok":true}'),
                             context) as (port, _):
                client = A.Client("https://localhost:%d" % port, "box-b", KEY, timeout_s=20)
                with self.assertRaises(A.FleetApiError) as e:
                    client.status()
                self.assertIn("CERTIFICATE_VERIFY_FAILED", str(e.exception))
                with patch.dict(os.environ, SSL_CERT_FILE=cert):
                    self.assertEqual(client.status(), {"ok": True})
                    self.assertIn("mismatch", str(self.failure(port, "https")))     # 127.0.0.1 is not in it


class Endpoint(TV.Serve):
    """The real `serve` command."""
    # Only the helpers of the parent are wanted here, not its cases.
    test_idle_with_nothing_on_and_no_settings_then_sigterm = test_refusals = None
    test_good_and_bad_reloads = test_what_gets_imported = None

    def client(self, host="box-a", key=KEY):
        return A.Client("http://127.0.0.1:%d" % self.port, host, key, timeout_s=20)

    def raw(self, headers, method="GET", path=A.STATUS_PATH, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def test_signed_requests_only(self):
        self.configure(**self.all_on(FLEETCTL_API_KEY_ENV="FLEET_KEY"))
        p = self.up(FLEET_KEY=KEY.decode())
        answer = self.client().status()
        self.assertEqual((answer["ok"], answer["agents"], answer["clear"]), (True, {}, False))
        for client in (self.client(key=OTHER), self.client(host="box-b")):
            with self.assertRaises(A.FleetApiError) as e:
                client.status()
            self.assertEqual(e.exception.status, 401)
        self.assertEqual(self.raw({})[0], 401)
        headers = A.sign(KEY, "GET", A.STATUS_PATH, "box-a")
        self.assertEqual(self.raw(headers, path=A.STATUS_PATH + "?x=1")[0], 401)
        self.assertEqual(self.raw(headers, body=b"x")[0], 400)
        self.assertEqual(self.raw(dict(headers, **{"Transfer-Encoding": "chunked"}))[0], 400)
        self.assertEqual(self.raw(headers)[0], 200)
        self.assertEqual(self.raw(headers), (401, {"ok": False, "error": "the request was sent before"}))
        old = A.sign(KEY, "GET", A.STATUS_PATH, "box-a", now=time.time() - 100)
        self.assertEqual(self.raw(old)[0], 401)

        self.reload(p, ok=True)                 # the key is kept, and stays out of the environment
        self.assertEqual(self.raw(headers)[0], 401, "a reload must not forget what was sent")
        self.assertTrue(self.client().status()["ok"])
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(30), 0)
        log = self.log.read_text()
        self.assertIn("the signature does not match", log)
        for secret in (KEY.decode(), headers[A.SIGNATURE_HEADER], headers[A.NONCE_HEADER]):
            self.assertNotIn(secret, log)

    def test_off(self):
        short = "k" * 31
        for environ in ({}, dict(FLEETCTL_API_KEY_ENV="FLEET_KEY"), dict(FLEETCTL_API_KEY_ENV="FLEET_KEY", FLEET_KEY=short),
                        dict(FLEETCTL_API_KEY_ENV="FLEET_KEY", FLEET_KEY=KEY.decode(), BROKER_HOST="")):
            with self.subTest(sorted(environ)):
                p = self.up(**dict(dict(BROKER_HOST="box-a"), **environ))
                key = environ.get("FLEET_KEY", KEY.decode()).encode()
                headers = A.sign(key, "GET", A.STATUS_PATH, environ.get("BROKER_HOST", "box-a"))
                self.assertEqual(self.raw(headers), (404, {"ok": False, "error": "not found"}))
                p.send_signal(signal.SIGTERM)
                self.assertEqual(p.wait(30), 0)

    # assertFalse, because a failing assertNotIn prints the whole environment.
    def test_what_the_parts_start_does_not_inherit_the_key(self):
        with self.env(FLEETCTL_API_KEY_ENV="FLEET_KEY", FLEET_KEY=KEY.decode(), FLEETCTL_ROLE="separate"):
            service = V.Service(os.environ.copy())
            self.assertEqual(service.api_key, KEY)
            self.assertFalse("FLEET_KEY" in os.environ)
            (self.config / "site.conf").write_text("FLEET_KEY=%s\n" % KEY.decode())
            with patch.object(V.site_env, "SITE_ENV", str(self.config / "site.conf")):
                service.reload()
            self.assertIs(service.last_reload_ok, True)
            self.assertFalse("FLEET_KEY" in os.environ)

    def test_a_refused_key_is_not_inherited_either(self):
        with self.env(FLEETCTL_API_KEY_ENV="FLEET_KEY", FLEET_KEY="k" * 31, FLEETCTL_ROLE="separate"):
            service = V.Service(os.environ.copy())
            self.assertIsNone(service.api_key)
            self.assertFalse("FLEET_KEY" in os.environ)
            self.assertFalse("FLEET_KEY" in service.environ)


if __name__ == "__main__":
    unittest.main()

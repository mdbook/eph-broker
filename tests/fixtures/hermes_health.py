"""Scripted loopback health endpoint for the fleetctl hermes tests. Its command socket is codex_socket.CodexSocket:
both harnesses speak the same JSON-lines transport."""
import json
import socket
import threading

GOOD = {"status": "ok", "platform": "hermes-agent", "version": "0.21.5"}


def http_reply(doc=GOOD, status="200 OK", headers=""):
    body = doc if isinstance(doc, bytes) else json.dumps(doc).encode()
    return ("HTTP/1.1 %s\r\nContent-Length: %d\r\n%s\r\n" % (status, len(body), headers)).encode() + body


class HealthServer:
    """Answers every connection with `reply` (raw bytes). None accepts and never answers; `drip` seconds sends the
    reply one byte at a time, that far apart."""

    def __init__(self, reply=None, drip=0):
        self.reply, self.drip = reply, drip
        self.requests = []

    def __enter__(self):
        self.stop = threading.Event()
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        self.sock.settimeout(0.05)
        self.url = "http://127.0.0.1:%d/health" % self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()
        return self

    def serve(self):
        while not self.stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            with conn:
                conn.settimeout(2)
                try:
                    self.requests.append(conn.recv(65536).split(b"\r\n")[0].decode())
                    if self.reply is None:
                        self.stop.wait(5)
                    elif self.drip:
                        for i in range(len(self.reply)):
                            conn.sendall(self.reply[i:i + 1])
                            if self.stop.wait(self.drip):
                                break
                    else:
                        conn.sendall(self.reply)
                except OSError:                 # the client gave up first
                    pass

    def __exit__(self, *args):
        self.stop.set()
        self.thread.join(timeout=3)
        self.sock.close()
        assert not self.thread.is_alive(), "fake health server did not stop"


def refused_url():
    """A loopback URL nothing listens on."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return "http://127.0.0.1:%d/health" % sock.getsockname()[1]

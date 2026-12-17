"""Scripted same-uid Codex command socket for fleetctl tests. No driver, tmux or network service needed."""
import json
import os
import socket
import tempfile
import threading


class CodexSocket:
    def __init__(self, replies, before_reply=None):
        self.replies = replies
        self.before_reply = before_reply
        self.requests, self.errors = [], []

    def __enter__(self):
        self.directory = tempfile.TemporaryDirectory(prefix="codex-test-")
        self.path = os.path.join(self.directory.name, "driver.sock")
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(self.path)
        self.sock.listen()
        self.sock.settimeout(0.1)
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()
        return self

    def serve(self):
        try:
            for replies in self.replies:
                while not self.stop.is_set():
                    try:
                        conn, _ = self.sock.accept()
                        break
                    except socket.timeout:
                        continue
                else:
                    return
                with conn:
                    conn.settimeout(2)
                    with conn.makefile("rb") as f:
                        self.requests.append(json.loads(f.readline()))
                    if self.before_reply:
                        self.before_reply(len(self.requests))
                    for reply in replies:
                        line = reply if isinstance(reply, bytes) else json.dumps(reply).encode() + b"\n"
                        try:
                            conn.sendall(line)
                        except BrokenPipeError:      # stop_on intentionally hangs up early
                            break
        except Exception as e:
            self.errors.append(e)

    def __exit__(self, *args):
        self.stop.set()
        self.thread.join(timeout=3)
        self.sock.close()
        self.directory.cleanup()
        assert not self.thread.is_alive(), "fake socket did not stop"
        assert not self.errors, self.errors

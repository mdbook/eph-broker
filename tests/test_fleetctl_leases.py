#!/usr/bin/env python3
"""fleetctl identity leases (fleetctl/leases.py): two processes asking at once, a full pool, wrong tokens, expiry with
the owner gone, alive and unknown, broken or lost state, and that bot env files are never opened."""
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fleetctl import leases as L

LOGGER = "eph-broker.fleetctl.leases"
OPENED = []                         # every path this process opens, by any route (builtins.open, os.open, io)
sys.addaudithook(lambda event, args: OPENED.append(str(args[0])) if event == "open" else None)

# Takes identities until the pool is full, then prints their names.
TAKER = """
import sys
sys.path.insert(0, sys.argv[1])
from fleetctl.leases import FileLease, PoolFull
store, got = FileLease(sys.argv[2], sys.argv[3]), []
print("ready", flush=True)
try:
    while True:
        got.append(store.acquire("taker").name)
except PoolFull:
    print(" ".join(got))
"""


class LeaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="eph-leases-")
        self.addCleanup(tmp.cleanup)
        self.dir = os.path.realpath(tmp.name)
        self.pool = os.path.join(self.dir, "pool.json")
        self.state = os.path.join(self.dir, "state")
        self.state_file = os.path.join(self.state, "leases.json")
        self.now = 1000.0
        self.write_pool("helper-a", "helper-b")

    def env_path(self, name):
        return os.path.join(self.dir, name + ".bot")

    def write_pool(self, *names):
        Path(self.pool).write_text(json.dumps(
            {"identities": [{"name": n, "bot_env": self.env_path(n)} for n in names]}))

    def store(self, owner_gone=None):
        return L.FileLease(self.pool, self.state, ttl_s=60, owner_gone=owner_gone, clock=lambda: self.now)

    def test_acquire_release_and_full_pool(self):
        store = self.store()
        a, b = store.acquire("agent-1"), store.acquire("agent-2")
        self.assertEqual((a.name, a.bot_env, a.owner, a.expires),
                         ("helper-a", self.env_path("helper-a"), "agent-1", 1060.0))
        self.assertEqual(b.name, "helper-b")
        self.assertNotEqual(a.token, b.token)
        with self.assertRaises(L.PoolFull):
            store.acquire("agent-3")
        self.assertEqual([(x.name, x.owner, x.token) for x in self.store().list()],
                         [("helper-a", "agent-1", None), ("helper-b", "agent-2", None)])
        store.release(a.name, a.token)
        again = store.acquire("agent-3")
        self.assertEqual(again.name, "helper-a")
        with self.assertRaises(L.LeaseRefused):         # the earlier lease's token is dead
            store.release(a.name, a.token)
        for owner in ("", " ", None, 7, "a\nb"):
            with self.assertRaises(L.LeaseError):
                store.acquire(owner)

    def test_wrong_token_is_refused_and_changes_nothing(self):
        store = self.store()
        lease, other = store.acquire("agent-1"), store.acquire("agent-2")
        before = Path(self.state_file).read_bytes()
        self.now += 5
        digest = json.loads(before)["leases"][lease.name]["token_hash"]
        for name, token in ((lease.name, "wrong"), (lease.name, other.token), (lease.name, ""), (lease.name, None),
                            (lease.name, digest), (lease.name, "\udcff"), ("nobody", lease.token),
                            (None, lease.token)):
            for call in (store.release, store.renew):
                with self.assertRaises(L.LeaseRefused):
                    call(name, token)
        self.assertEqual(Path(self.state_file).read_bytes(), before)
        self.assertEqual(store.renew(lease.name, lease.token).expires, 1065.0)

    def test_two_processes_never_share_an_identity(self):
        for names in (["only"], ["n%d" % i for i in range(12)]):
            with self.subTest(names=len(names)):
                self.write_pool(*names)
                self.state = os.path.join(self.dir, "state-%d" % len(names))
                os.mkdir(self.state, 0o700)
                # Hold the lock until both are asking, so that they really do race for it.
                with open(os.path.join(self.state, "leases.lock"), "a") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    procs = [subprocess.Popen([sys.executable, "-c", TAKER, str(ROOT), self.pool, self.state],
                                              stdout=subprocess.PIPE, text=True) for _ in range(2)]
                    for p in procs:
                        self.assertEqual(p.stdout.readline(), "ready\n")
                    time.sleep(0.2)
                    self.assertEqual([p.poll() for p in procs], [None, None])
                    self.assertFalse(os.path.exists(os.path.join(self.state, "leases.json")))
                got = [p.communicate(timeout=30)[0].split() for p in procs]
                self.assertEqual([p.returncode for p in procs], [0, 0])
                self.assertEqual(sorted(got[0] + got[1]), sorted(names))

    def test_expired_lease_moves_only_when_the_owner_is_gone(self):
        self.write_pool("helper-a")
        old = self.store().acquire("agent-1")
        asked = []

        def answer(value):
            def check(lease):
                asked.append((lease.name, lease.owner, lease.token))
                if isinstance(value, Exception):
                    raise value
                return value
            return check

        with self.assertRaises(L.PoolFull):             # still running: the owner is not even asked about
            self.store(answer(True)).acquire("agent-2")
        self.assertEqual(asked, [])
        self.now = old.expires
        for value in (False, None, "yes", 1, OSError("cannot tell")):
            with self.assertRaises(L.PoolFull):
                self.store(answer(value)).acquire("agent-2")
        with self.assertRaises(L.PoolFull):             # no check at all: keep the lease
            self.store().acquire("agent-2")
        self.assertEqual(self.store().list()[0].owner, "agent-1")
        new = self.store(answer(True)).acquire("agent-2")
        self.assertEqual(set(asked), {("helper-a", "agent-1", None)})
        self.assertEqual((new.name, new.expires), ("helper-a", self.now + 60))
        with self.assertRaises(L.LeaseRefused):
            self.store().renew(old.name, old.token)

    def test_owner_that_renews_during_the_check_keeps_its_lease(self):
        self.write_pool("helper-a")
        old = self.store().acquire("agent-1")
        self.now += 61

        def check(lease):                               # also shows that the check runs outside the lock
            self.store().renew(old.name, old.token)
            return True
        with self.assertRaises(L.PoolFull):
            self.store(check).acquire("agent-2")
        self.assertEqual([(x.owner, x.expires) for x in self.store().list()], [("agent-1", self.now + 60)])

    def test_renamed_pool_row_does_not_free_a_leased_env_file(self):
        self.write_pool("helper-a")
        self.store().acquire("agent-1")
        link = os.path.join(self.dir, "link.bot")
        os.symlink(self.env_path("helper-a"), link)
        for path in (self.env_path("helper-a"), link):
            Path(self.pool).write_text(json.dumps([{"name": "renamed", "bot_env": path}]))
            with self.assertRaises(L.PoolFull):
                self.store().acquire("agent-2")
        self.now += 61
        self.assertEqual(self.store(lambda lease: True).acquire("agent-2").name, "renamed")
        self.assertEqual([x.name for x in self.store().list()], ["renamed"])

    def test_broken_or_lost_state_refuses_and_is_left_alone(self):
        store = self.store(lambda lease: True)
        lease = store.acquire("agent-1")
        good = json.loads(Path(self.state_file).read_text())
        record = good["leases"]["helper-a"]
        broken = ["", "{", "null", "[]", "{}", "\x00", "[" * 100000, json.dumps(dict(good, version=2)),
                  json.dumps(dict(good, leases=[]))]
        for bad in ({"expires": "soon"}, {"expires": float("nan")}, {"expires": True}, {"token_hash": "x"},
                    {"owner": ""}, {"bot_env": "relative"}, {"extra": 1}):
            broken.append(json.dumps(dict(good, leases={"helper-a": dict(record, **bad)})))
        calls = (lambda: store.acquire("agent-2"), store.list, lambda: store.renew(lease.name, lease.token),
                 lambda: store.release(lease.name, lease.token))
        for text in broken:
            Path(self.state_file).write_text(text)
            for call in calls:
                with self.subTest(state=text[:80]), self.assertRaises(L.LeaseError):
                    call()
            self.assertEqual(Path(self.state_file).read_text(), text)
        os.unlink(self.state_file)
        for call in calls:
            with self.assertRaisesRegex(L.LeaseError, "refusing to start empty"):
                call()
        self.assertFalse(os.path.exists(self.state_file))

    def test_crash_before_the_first_mark_is_repaired_by_the_next_call(self):
        lock = os.path.join(self.state, "leases.lock")
        with patch.object(L.FileLease, "_mark", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.store().acquire("agent-1")
        self.assertTrue(os.path.exists(self.state_file))
        self.assertEqual(os.path.getsize(lock), 0)
        self.assertEqual([x.owner for x in self.store().list()], ["agent-1"])   # a read is enough to set the mark
        self.assertGreater(os.path.getsize(lock), 0)
        os.unlink(self.state_file)
        for call in (self.store().list, lambda: self.store().acquire("agent-2")):
            with self.assertRaisesRegex(L.LeaseError, "refusing to start empty"):
                call()
        self.assertFalse(os.path.exists(self.state_file))

    def test_failed_write_lends_nothing(self):
        store = self.store()
        store.acquire("agent-1")
        before = Path(self.state_file).read_bytes()
        with patch.object(L.os, "replace", side_effect=OSError("disk full")), self.assertRaises(L.LeaseError):
            store.acquire("agent-2")
        self.assertEqual(Path(self.state_file).read_bytes(), before)
        self.assertEqual(store.acquire("agent-2").name, "helper-b")

    def fail_late(self, times):
        """The folder's fsync fails that often, after the new state file is in place."""
        real, left = os.fsync, [times]

        def fsync(fd):
            if os.path.isdir("/proc/self/fd/%d" % fd) and left[0]:
                left[0] -= 1
                raise OSError(5, "disk")
            real(fd)
        return patch.object(L.os, "fsync", fsync)

    def test_a_save_that_fails_late_is_taken_back(self):
        mark, marks = L.FileLease._mark, []

        def mark_fails_once(fd):
            marks.append(fd)
            if len(marks) == 1:
                raise OSError(28, "disk full")
            mark(fd)
        for late in (patch.object(L.FileLease, "_mark", staticmethod(mark_fails_once)), self.fail_late(1)):
            with late, self.assertRaisesRegex(L.LeaseError, "cannot write") as caught:
                self.store().acquire("agent-1")
            self.assertNotIsInstance(caught.exception, L.LeaseUnclear)
            self.assertEqual(json.loads(Path(self.state_file).read_text())["leases"], {})
        self.assertEqual(self.store().acquire("agent-1").name, "helper-a")

    def test_a_late_failure_that_cannot_be_taken_back_names_the_identity(self):
        self.store().acquire("agent-1")
        with self.fail_late(2), self.assertRaises(L.LeaseUnclear) as caught:
            self.store().acquire("agent-2")
        self.assertEqual(caught.exception.name, "helper-b")
        real, calls = os.replace, []

        def replace(*args):                             # the second save does not even get that far
            calls.append(args)
            if len(calls) == 2:
                raise OSError(28, "disk full")
            real(*args)
        with self.fail_late(1), patch.object(L.os, "replace", replace), self.assertRaises(L.LeaseUnclear) as caught:
            self.store().acquire("agent-2")
        self.assertEqual(caught.exception.name, "helper-b")
        self.assertEqual([(x.name, x.owner) for x in self.store().list()], [("helper-a", "agent-1"), ("helper-b", "agent-2")])

    def test_how_to_free_says_when_it_is_safe(self):
        for text in (self.store().how_to_free("helper-a", "agent-1"),
                     L.IdentityLease.how_to_free(self.store(), "helper-a", "agent-1")):
            self.assertIn("while no start or stop runs and no agent uses the bot name", text)

    def test_bad_pool_refuses(self):
        row = {"name": "a", "bot_env": "/srv/a"}
        for data in ({}, "x", ["a"], [{"name": "a"}], [dict(row, name=" ")], [dict(row, bot_env="a")],
                     [row, dict(row, bot_env="/srv/b")], [row, {"name": "b", "bot_env": "/srv/x/../a"}]):
            Path(self.pool).write_text(json.dumps(data))
            with self.subTest(pool=data), self.assertRaises(L.LeaseError):
                self.store().acquire("agent-1")
        os.unlink(self.pool)
        with self.assertRaises(L.LeaseError):
            self.store().acquire("agent-1")

    def test_state_is_private(self):
        self.store().acquire("agent-1")
        self.assertEqual(os.stat(self.state).st_mode & 0o777, 0o700)
        for name in os.listdir(self.state):
            self.assertEqual(os.stat(os.path.join(self.state, name)).st_mode & 0o777, 0o600, name)
        os.chmod(self.state, 0o750)
        with self.assertRaisesRegex(L.LeaseError, "0700"):
            self.store().list()

    def test_env_files_are_never_opened_and_tokens_never_shown(self):
        for name in ("helper-a", "helper-b"):
            Path(self.env_path(name)).write_text("KEY=placeholder\n")
        del OPENED[:]
        store = self.store(lambda lease: True)
        with self.assertLogs(LOGGER, "DEBUG") as logs:
            a, b = store.acquire("agent-1"), store.acquire("agent-2")
            store.renew(a.name, a.token)
            store.release(b.name, b.token)
            store.acquire("agent-3")
            self.now += 61
            c = store.acquire("agent-4")
            with self.assertRaises(L.LeaseRefused) as refused:
                store.release(a.name, b.token)
        self.assertIn(self.state_file, OPENED)          # the hook does see this module's opens
        self.assertEqual([p for p in OPENED if p.endswith(".bot")], [])
        shown = "\n".join(logs.output) + repr([a, b, c]) + str(refused.exception) + Path(self.state_file).read_text()
        for lease in (a, b, c):
            self.assertNotIn(lease.token, shown)

    def test_settings(self):
        def build(**env):
            with patch.dict(os.environ, env):
                for key in ("POOL_PATH", "STATE_DIR", "TTL_S"):
                    if "FLEETCTL_LEASE_" + key not in env:
                        os.environ.pop("FLEETCTL_LEASE_" + key, None)
                return L.from_env()
        self.assertIsNone(build())                      # off by default
        both = {"FLEETCTL_LEASE_POOL_PATH": self.pool, "FLEETCTL_LEASE_STATE_DIR": self.state}
        self.assertEqual(build(**both).ttl_s, L.DEFAULT_TTL_S)
        self.assertEqual(build(FLEETCTL_LEASE_TTL_S="90", **both).ttl_s, 90)
        with self.assertLogs("eph-broker.fleetctl", "ERROR"):
            self.assertEqual(build(FLEETCTL_LEASE_TTL_S="nan", **both).ttl_s, L.DEFAULT_TTL_S)
        for bad in ({"FLEETCTL_LEASE_POOL_PATH": self.pool}, dict(both, FLEETCTL_LEASE_STATE_DIR="state")):
            with self.assertLogs(LOGGER, "ERROR"):
                self.assertIsNone(build(**bad))
        self.assertFalse(os.path.exists(self.state))    # building the store touches nothing


if __name__ == "__main__":
    unittest.main()

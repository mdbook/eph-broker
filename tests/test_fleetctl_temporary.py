#!/usr/bin/env python3
"""fleetctl's temporary agents (FLEETCTL_SESSIONS_DIR): their rows in the registry loader, a borrowed bus name from the
sender's address to the right session, and what the supervise loop does with them. Also the agents that are only a
lease on a pool bot (FLEETCTL_LEASED_PATH): who gets a clear, who a refusal. The files are real, in a temp folder;
the bus transport, the panes and the session runtime are the fakes of the other fleetctl suites. No tmux, no network."""
import contextlib
import json
import logging
import os
from pathlib import Path
import shlex
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import test_fleetctl_supervise as sup_suite  # first: it points the settings at the test fixtures
import test_fleetctl_bus as bus_suite
import test_fleetctl_clear as clear_suite
from fleetctl import bus as B
from fleetctl import clear as C
from fleetctl import context as X
from fleetctl import leased as L
from fleetctl import registry as R
from fleetctl import supervise as S
from fleetctl import zulip_bus as Z
from fleetctl.panes import ClaudeCodeClassifier

HOST, DOMAIN = "box-a", "bus.example.com"


class Panes(clear_suite.FakePane):
    """One fake pane per agent, found through its row like a row's own tmux server."""

    def __init__(self, *names):
        super().__init__()
        self.panes = {name: clear_suite.FakePane() for name in names}

    def for_row(self, row):
        return self.panes[row["name"]]


class Floors:
    def load(self):
        return {}

    def for_name(self, name, table=None):
        return X.Floors(1000, 2000)


class Source:
    def read(self, name):
        return X.ContextReading(1500, None)


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.registry = os.path.join(tmp.name, "registry.json")
        self.folder = os.path.join(tmp.name, "sessions")
        os.mkdir(self.folder, 0o700)
        env = patch.dict(os.environ, {"BROKER_HOST": HOST, "FLEETCTL_REGISTRY_PATH": self.registry,
                                      "FLEETCTL_SESSIONS_DIR": self.folder})
        env.start()
        self.addCleanup(env.stop)
        R._told.clear()
        self.standing(self.row("builder"))

    def row(self, name, **kw):
        return dict({"name": name, "host": HOST, "cwd": "/srv/agents/" + name, "launch_cmd": "run-agent " + name}, **kw)

    def standing(self, *rows):
        Path(self.registry).write_text(json.dumps({"sessions": rows}))

    def put(self, name, file=None, raw=None, mode=0o600, **kw):
        path = os.path.join(self.folder, (file or name) + ".json")
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)
        fd = os.open(path, os.O_CREAT | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(self.row(name, temporary=True, **kw)) if raw is None else raw)
        os.chmod(path, mode)
        return path

    def names(self):
        return [r["name"] for r in R.RegistryLoader().load()]

    @contextlib.contextmanager
    def logs(self, text):
        with self.assertLogs("eph-broker.fleetctl.registry", logging.ERROR) as seen:
            yield
        self.assertIn(text, "\n".join(seen.output))


class FolderTests(Case):
    def test_rows_join_the_registry_rows_and_off_by_default(self):
        self.put("job-1", expires_at=time.time() + 60)
        self.put("job-2", host="box-b")
        self.assertEqual(self.names(), ["builder", "job-1"])
        self.assertIs(R.named_row("job-1")["temporary"], True)
        with patch.dict(os.environ, {"FLEETCTL_SESSIONS_DIR": ""}):
            self.assertEqual(self.names(), ["builder"])
            self.assertEqual(R.bus_names(), {"builder": "builder"})

    def test_a_folder_others_can_write_to_is_refused(self):
        self.put("job-1")
        for mode in (0o770, 0o707, 0o1777):
            os.chmod(self.folder, mode)
            R._told.clear()
            with self.logs("others can write to the folder"):
                self.assertEqual(self.names(), ["builder"])
            self.assertEqual(R.bus_names(), {"builder": "builder"})
        os.chmod(self.folder, 0o755)                                # others may read it
        self.assertEqual(self.names(), ["builder", "job-1"])
        for folder in ("sessions", os.path.join(self.folder, "missing")):
            with patch.dict(os.environ, {"FLEETCTL_SESSIONS_DIR": folder}), self.logs("no temporary agents"):
                self.assertEqual(self.names(), ["builder"])

    def test_a_bad_file_is_logged_once_and_skipped(self):
        self.put("job-1")
        os.symlink(self.registry, os.path.join(self.folder, "link.json"))
        os.mkfifo(os.path.join(self.folder, "fifo.json"), 0o600)
        self.put("half", raw='{"name": "half"')
        self.put("list", raw="[]")
        self.put("deep", raw="[" * 60000)
        self.put("large", raw=" " * (R.MAX_ROW_BYTES + 1))
        self.put("open", mode=0o666)
        self.put("no-flag", raw=json.dumps(self.row("no-flag")))
        self.put("no-cwd", cwd="")
        self.put("bad-time", expires_at="tomorrow")
        self.put("nan", expires_at=float("nan"))
        self.put("bad-bus", bus_name="Pool 1")
        loader = R.RegistryLoader()
        with self.assertLogs("eph-broker.fleetctl.registry", logging.ERROR) as seen:
            self.assertEqual([r["name"] for r in loader.load()], ["builder", "job-1"])
        self.assertEqual(len(seen.output), 12, seen.output)
        self.assertEqual(loader.error, "")
        with self.assertLogs("eph-broker.fleetctl.registry", logging.ERROR) as seen:
            loader.load()
            logging.getLogger("eph-broker.fleetctl.registry").error("nothing new")
        self.assertEqual(len(seen.output), 1)

    def test_the_registry_wins_every_clash(self):
        self.standing(self.row("builder", bus_name="crew-1"), self.row("coder", harness="codex", codex_socket="/run/c"),
                      self.row("retired", stood_down=True), self.row("elsewhere", host="box-b"))
        self.put("Builder", file="a")
        self.put("job-1", bus_name="crew-1")
        self.put("crew-1")
        self.put("job-2", bus_name="builder")
        self.put("job-3", harness="codex", codex_socket="/run/c")
        self.put("job-4", bus_name="retired")
        self.put("elsewhere")
        self.put("job-5", bus_name="spare-1")
        with self.logs("the registry file already has crew-1"):
            self.assertEqual(self.names(), ["builder", "coder", "retired", "job-5"])
        self.assertEqual(R.bus_names(), {"crew-1": "builder", "coder": "coder", "retired": "retired",
                                         "elsewhere": "elsewhere", "spare-1": "job-5"})

    def test_two_files_with_one_name_are_both_skipped(self):
        self.put("job-1", file="a", bus_name="spare-1")
        self.put("job-1", file="b", bus_name="spare-2")
        with self.logs("skipping every row named 'job-1'"):
            self.assertEqual(self.names(), ["builder"])
        self.assertEqual(R.bus_names(), {"builder": "builder"})

    def test_two_files_with_one_socket_are_both_skipped(self):
        for key in ("codex_socket", "codex_state_dir", "hermes_socket"):
            self.put("job-1", bus_name="spare-1", **{key: "/run/shared"})
            self.put("job-2", bus_name="spare-2", **{key: "/run/shared"})
            self.put("job-3", **{key: "/run/own"})
            R._told.clear()
            with self.logs("skipping every row with the socket or state folder /run/shared"):
                self.assertEqual(self.names(), ["builder", "job-3"])
            self.assertEqual(R.bus_names(), {"builder": "builder", "job-3": "job-3"})
        self.put("job-1", hermes_socket="/run/shared", ended_at=1)   # over: the other one has it alone
        self.assertEqual(self.names(), ["builder", "job-2", "job-3"])

    def test_expired_and_ended_rows_do_not_count(self):
        self.put("old", bus_name="spare-1", expires_at=time.time() - 1)
        self.put("older", bus_name="spare-1", ended_at=1)
        self.put("new", bus_name="spare-1", expires_at=time.time() + 60)
        self.assertEqual(self.names(), ["builder", "new"])
        self.assertEqual(R.bus_names()["spare-1"], "new")

    def test_an_unreadable_registry_keeps_the_last_names_and_lets_nobody_send(self):
        self.put("job-1")
        loader = R.RegistryLoader()
        loader.load()
        Path(self.registry).write_text("{")
        self.put("builder")
        self.assertEqual([r["name"] for r in loader.load()], ["builder", "job-1"])
        self.assertEqual(R.RegistryLoader().load(), [])              # nothing to check a clash against
        self.assertIsNone(B.SenderMap(R.bus_names, DOMAIN).name_for("job-1-bot@" + DOMAIN))

    def test_temporary_means_nothing_in_the_registry_file(self):
        self.standing(self.row("builder", temporary=True))
        self.assertNotIn("temporary", R.RegistryLoader().load()[0])

    def test_end_leaves_a_file_of_another_agent_alone(self):
        path = self.put("job-1", raw=json.dumps(self.row("job-1", temporary=True), indent=8))
        loader = R.RegistryLoader()
        row = loader.load()[1]
        self.put("job-1", bus_name="spare-1")
        before = Path(path).read_text()
        self.assertFalse(loader.end(row, 5))
        self.assertEqual(Path(path).read_text(), before)
        self.assertTrue(loader.end(loader.load()[1], 5))
        self.assertEqual(json.loads(Path(path).read_text())["ended_at"], 5)


class BusCase(Case):
    def driver(self, *names):
        self.panes, self.transport = Panes(*names), bus_suite.FakeTransport()
        clock = clear_suite.FakeClock()
        bus = Z.ZulipBus(B.SenderMap(S._all_registry_names, DOMAIN), self.transport)
        self.pager, self.mid = clear_suite.Pager(), 9000
        drv = C.ClearDriver(R.RegistryLoader(), self.panes, ClaudeCodeClassifier(), bus, page=self.pager, host=HOST,
                            run=lambda fn: fn(), clock=clock, sleep=clock.sleep, idle_wait_s=5, poll_s=1, compact=True)
        drv.start()
        return drv

    def dm(self, bot, text="clear-request"):
        self.mid += 1
        self.transport.on_event(bus_suite.event("%s-bot@%s" % (bot, DOMAIN), text, msg_id=self.mid))

    def typed(self):
        return {name: pane.submitted for name, pane in self.panes.panes.items() if pane.submitted}


class BorrowedNameTests(BusCase):
    def test_a_clear_by_borrowed_name_reaches_the_right_session(self):
        self.put("job-1", bus_name="spare-1")
        self.put("spare-2", bus_name="spare-3")
        self.driver("builder", "job-1", "spare-2")
        self.dm("job-1")                                             # not its name on the bus
        self.assertEqual(self.typed(), {})
        self.dm("spare-1")
        self.assertEqual(self.typed(), {"job-1": ["/clear", C.DEFAULT_NUDGE]})
        self.dm("spare-1")                                            # cooling down: the answer goes to the borrowed bot
        self.assertEqual(self.transport.sent[0][0], "spare-1-bot@" + DOMAIN)
        self.assertIn("cooling down", self.transport.sent[0][1])

    def test_a_standing_row_can_borrow_a_name_too(self):
        self.standing(self.row("builder", bus_name="crew-1"))
        self.driver("builder")
        self.dm("crew-1")
        self.assertEqual(self.typed(), {"builder": ["/clear", C.DEFAULT_NUDGE]})

    def test_the_other_words_and_the_watcher_know_the_row(self):
        self.put("job-1", bus_name="spare-1")
        drv = self.driver("builder", "job-1")
        seen = []
        drv.verbs.unregister(C.COMPACT_VERB)
        drv.verbs.register(C.COMPACT_VERB, seen.append)
        self.dm("spare-1", "compact-request")
        self.assertEqual(seen, ["job-1"])
        watcher = X.ContextWatcher(R.RegistryLoader(), Source(), Floors(), bus=drv.bus, clear=drv.force,
                                   observe=drv.observe, tree_clean=lambda row: row["name"] == "job-1", idle_s=60,
                                   verbs=drv.verbs)
        drv.verbs.register(X.CHECK_VERB, watcher.answer_check)
        self.dm("spare-1", "context-check")
        self.assertEqual(self.transport.sent[-1][0], "spare-1-bot@" + DOMAIN)
        self.assertIn("1500 tokens", self.transport.sent[-1][1])
        watcher.sweep(now=1000)
        self.assertEqual(watcher.sweep(now=1060)["agents"]["job-1"]["state"], "force_cleared")
        self.assertEqual(self.typed(), {"job-1": ["/clear", C.DEFAULT_NUDGE]})

    def test_a_name_passed_on_never_reaches_the_old_session(self):
        old = self.put("old", bus_name="spare-1")
        self.put("new", bus_name="spare-1")
        drv = self.driver("builder", "old", "new")
        with self.logs("nobody is 'spare-1' on the bus"):
            self.dm("spare-1")                                        # both rows are live: refused
        self.assertEqual(self.typed(), {})
        self.assertIs(drv.bus.send_dm("new", "hello"), False)
        self.put("new", bus_name="spare-1", cwd="")                   # its file is bad, but it may well be the sender
        self.dm("spare-1")
        self.assertEqual(self.typed(), {})
        self.put("new", bus_name="spare-1")
        loader = R.RegistryLoader()
        self.assertTrue(loader.end(next(r for r in loader.load() if r["name"] == "old"), 5))
        self.dm("spare-1")
        self.assertEqual(self.typed(), {"new": ["/clear", C.DEFAULT_NUDGE]})
        self.assertIn("ended_at", Path(old).read_text())
        self.assertFalse(drv.handle("old").ok)                       # not by its own name either

    def test_a_file_others_can_write_to_still_blocks_its_bus_name(self):
        self.put("old", bus_name="spare-1")
        self.driver("builder", "old", "new")
        for over in ({}, {"ended_at": 1}, {"expires_at": 1}):        # nothing in it is believed, so not that either
            path = self.put("new", bus_name="spare-1", mode=0o664, **over)
            before = Path(path).read_text()
            self.assertEqual(self.names(), ["builder", "old"])
            self.assertEqual(R.bus_names(), {"builder": "builder"})
            self.dm("spare-1")
            self.assertEqual(self.typed(), {})
            self.assertFalse(R.RegistryLoader().end(json.loads(before), 5))
            self.assertEqual(Path(path).read_text(), before)
        os.unlink(path)
        self.dm("spare-1")
        self.assertEqual(self.typed(), {"old": ["/clear", C.DEFAULT_NUDGE]})

    def test_a_retired_row_gives_its_name_to_a_live_one(self):
        self.standing(self.row("was", stood_down=True, bus_name="crew-1"), self.row("builder", bus_name="crew-1"))
        self.driver("was", "builder")
        self.dm("crew-1")
        self.assertEqual(self.typed(), {"builder": ["/clear", C.DEFAULT_NUDGE]})

    def test_a_page_still_goes_out_whatever_the_rows_say(self):
        self.put("job-1", bus_name="spare-1")
        self.assertEqual(S._escalation_names("job-1"), {"builder": "builder", "spare-1": "job-1"})
        self.assertEqual(S._escalation_names("ops")["ops"], "ops")
        Path(self.registry).write_text("{")
        self.assertEqual(S._escalation_names("ops"), {"ops": "ops"})


class LeasedTests(BusCase):
    """Agents that are only a lease on a pool bot (FLEETCTL_LEASED_PATH)."""

    def setUp(self):
        super().setUp()
        self.pool = os.path.join(os.path.dirname(self.registry), "pool.json")
        env = patch.dict(os.environ, {"FLEETCTL_LEASED_PATH": self.pool, "FLEETCTL_LEASED_NAMES": "job-*",
                                      "FLEETCTL_LEASED_TMUX_SOCKET": "helpers"})
        env.start()
        self.addCleanup(env.stop)
        self.lend(self.lease("loan-09", "job-1"), {"id": "loan-10", "state": "free"})

    def lease(self, bot, owner, **kw):
        return dict({"id": bot, "state": "leased", "leased_to": owner, "leased_at": 1796681399, "host": HOST,
                     "zbus_env": "/path/never/opened"}, **kw)

    def lend(self, *bots):
        Path(self.pool).write_text(json.dumps({"bots": bots}))

    def leased(self):
        return [r["name"] for r in R.RegistryLoader(pool=L.from_env).load() if L.is_leased(r)]

    def driver(self, *names):
        self.panes, self.transport = Panes(*names), bus_suite.FakeTransport()
        clock = clear_suite.FakeClock()
        bus = Z.ZulipBus(B.SenderMap(S._all_registry_names, DOMAIN, refusals=R.lease_refusals), self.transport)
        self.pager, self.mid = clear_suite.Pager(), 9000
        drv = C.ClearDriver(R.RegistryLoader(pool=L.from_env), self.panes, ClaudeCodeClassifier(), bus, page=self.pager,
                            host=HOST, run=lambda fn: fn(), clock=clock, sleep=clock.sleep, idle_wait_s=5, poll_s=1,
                            leased_nudge=L.nudge_from_env())
        drv.start()
        return drv

    def test_a_request_from_a_leased_bot_clears_its_session(self):
        drv = self.driver("builder", "job-1")
        self.dm("loan-09")
        self.assertEqual(self.typed(), {"job-1": ["/clear", L.DEFAULT_NUDGE]})
        self.assertEqual((self.transport.sent, drv._leases), ([], {}))
        row = next(r for r in drv.loader.load() if r["name"] == "job-1")
        self.assertEqual((row["tmux_socket"], row["bus_name"]), ("helpers", "loan-09"))
        self.assertNotIn("/path/never/opened", repr(row))
        self.dm("loan-09")                                            # the same cooldown and answer as for any agent
        self.assertEqual([to for to, _ in self.transport.sent], ["loan-09-bot@" + DOMAIN])
        self.assertIn("cooling down", self.transport.sent[0][1])
        self.dm("builder")                                            # and the registry's agents keep their own line
        self.assertEqual(self.typed()["builder"], ["/clear", C.DEFAULT_NUDGE])

    def test_without_a_live_lease_here_the_bot_is_told_once_and_strangers_are_not(self):
        self.driver("builder", "job-1")
        self.lend(self.lease("loan-09", "job-1", state="free"), self.lease("loan-11", "job-1", host="box-b"),
                  {"id": "loan-12", "state": "leased", "leased_to": "job-1"})
        for bot in ("loan-09", "loan-11", "loan-12"):
            self.transport.sent.clear()
            self.dm(bot, "hello there")                               # not a request: no answer
            self.assertEqual(self.transport.sent, [])
            self.dm(bot)
            self.assertEqual(self.transport.sent, [("%s-bot@%s" % (bot, DOMAIN), "Nothing done: the bot %s has no live "
                                                    "lease on this host" % bot)])
        self.transport.sent.clear()
        self.dm("stranger")
        self.assertEqual((self.typed(), self.transport.sent, self.leased()), ({}, [], []))

    def test_a_lease_that_ends_during_a_clear_does_not_send_the_rest_elsewhere(self):
        drv = self.driver("builder", "job-1")
        pane = self.panes.panes["job-1"]
        press = pane._enter

        def enter():
            press()
            self.lend()
        with patch.object(pane, "_enter", enter):
            self.assertTrue(drv.handle("job-1").ok)
        self.assertEqual(self.typed(), {"job-1": ["/clear", L.DEFAULT_NUDGE]})
        self.assertEqual(drv._rows(), drv.loader.load())
        self.assertFalse(drv.handle("job-1").ok)

    def test_every_clash_is_refused(self):
        self.standing(self.row("builder", bus_name="crew-1"), self.row("job-old", host="box-b", stood_down=True))
        self.put("job-7", bus_name="spare-1")
        self.driver("builder", "job-1")
        with patch.dict(os.environ, {"FLEETCTL_LEASED_NAMES": "*"}):
            for bot, owner in (("loan-09", "builder"), ("loan-09", "Builder"), ("builder", "job-1"), ("crew-1", "job-1"),
                               ("loan-09", "job-old"), ("spare-1", "job-1"), ("loan-09", "job-7")):
                self.lend(self.lease(bot, owner))
                R._told.clear()
                with self.subTest(bot=bot, owner=owner), self.logs("refusing the lease of %s to %s" % (bot, owner)):
                    self.assertEqual(self.leased(), [])
            self.assertEqual(R.bus_names(), {"crew-1": "builder", "job-old": "job-old", "spare-1": "job-7"})
            self.lend(self.lease("loan-09", "builder"))
            self.dm("loan-09")
        self.assertEqual(self.typed(), {})
        self.assertIn("another agent already has builder", self.transport.sent[-1][1])

    def test_leases_that_are_no_single_usable_session_are_refused(self):
        for rows in ([self.lease("loan-09", "other-1")], [self.lease("loan-09", "job-1:2")],
                     [self.lease("loan-09", "job-1"), self.lease("loan-10", "job-1")],
                     [self.lease("loan-09", "job-1"), self.lease("loan-09", "job-2", host="box-b")]):
            self.lend(*rows)
            R._told.clear()
            with self.subTest(rows=rows), self.logs("refusing the lease of loan-09"):
                self.assertEqual(self.leased(), [])
        self.lend(self.lease("loan-09", "job-1"))
        for key, value in (("TMUX_CMD", "sudo tmux"), ("TREE_CMD", "check /srv/one"), ("INFLIGHT_CMD", "check /srv/one")):
            with self.subTest(key=key), patch.dict(os.environ, {"FLEETCTL_LEASED_" + key: value}):
                self.assertEqual(self.leased(), [])
        self.assertEqual(self.leased(), ["job-1"])

    def test_a_broken_file_is_one_log_line_and_no_leased_agents(self):
        self.driver("builder", "job-1")
        for raw in ("{", "[]", '{"bots": {}}', '{"bots": [1]}', '{"bots": [{"id": "loan-09"}]}', "[" * 60000,
                    json.dumps({"bots": [self.lease("loan-09", "job-1"), self.lease("loan-10", None)]}), None):
            if raw is None:
                os.unlink(self.pool)
            else:
                Path(self.pool).write_text(raw)
            R._told.clear()
            with self.subTest(raw=(raw or "")[:40]), \
                    self.assertLogs("eph-broker.fleetctl.registry", logging.ERROR) as seen:
                loader = R.RegistryLoader(pool=L.from_env)
                self.assertEqual([r["name"] for r in loader.load()], ["builder"])
                loader.load()
                self.assertEqual(R.bus_names(), {"builder": "builder"})
                self.assertEqual(loader.error, "")
            self.assertEqual(len(seen.output), 1)
        self.dm("loan-09")
        self.assertEqual((self.typed(), self.transport.sent), ({}, []))
        self.dm("builder")
        self.assertEqual(self.typed(), {"builder": ["/clear", C.DEFAULT_NUDGE]})

    def test_off_means_nothing_changes(self):
        with patch.dict(os.environ, {"FLEETCTL_LEASED_PATH": ""}):
            self.driver("builder", "job-1")
            self.assertEqual((self.leased(), R.bus_names(), R.lease_refusals()), ([], {"builder": "builder"}, {}))
            self.assertIsNone(L.nudge_from_env())
            self.assertIsNone(X._leased_limits())
            self.dm("loan-09")
            self.assertEqual((self.typed(), self.transport.sent), ({}, []))

    def test_no_file_can_make_its_row_a_leased_one(self):
        self.standing(self.row("builder", pool_lease=True))
        self.put("job-5", pool_lease=True)
        with self.logs("pool_lease is not a key for a file"):
            self.assertFalse(any(L.is_leased(r) for r in R.RegistryLoader().load()))

    def test_the_supervise_loop_never_sees_one(self):
        runtime, sink = sup_suite.FakeRuntime(alive={"builder"}), sup_suite.FakeSink()
        with patch.dict(os.environ, {"FLEETCTL_SUPERVISE": "1", "FLEETCTL_WATCHDOG": ""}):
            sup = S.from_env(runtime=runtime, escalation=sink)
        for now in (1000, 5000):
            self.assertEqual(list(sup.sweep(now=now)["sessions"]), ["builder"])
        self.assertEqual((runtime.spawns, sink.sent), ([], []))

    def watcher(self, tokens, **kw):
        """A watcher next to a real clear driver, and the folders whose tree it checked."""
        drv, folders = self.driver("builder", "job-1"), []

        class Tokens:
            def read(self, name):
                return X.ContextReading(tokens[name], None)

        def tree_clean(row):
            folders.append(row["cwd"])
            return True
        kw = dict({"tree_clean": tree_clean, "folder": lambda row: X._pane_folder(self.panes, row)}, **kw)
        return X.ContextWatcher(drv.loader, Tokens(), X.FloorsLoader(os.devnull), bus=drv.bus, clear=drv.force,
                                observe=drv.observe, idle_s=5, urgent_tokens=1, churn_s=1,
                                leased_limits=X._leased_limits(), **kw), folders

    def test_idle_past_the_ceiling_is_cleared(self):
        tokens = {"builder": 900000, "job-1": 149000}
        watcher, folders = self.watcher(tokens)
        with patch.object(X.inflight_check, "check", return_value={"state": "clear", "reason": ""}) as check:
            for now in (1000, 2000):                                  # above the floor is not enough
                self.assertEqual(watcher.sweep(now=now)["agents"]["job-1"]["state"], "above_floor")
            tokens["job-1"] = 150000
            self.assertEqual(watcher.sweep(now=3000)["agents"]["job-1"]["state"], "nudged")
            watcher.sweep(now=3599)
            self.assertEqual(self.typed(), {})
            self.assertEqual(watcher.sweep(now=3600)["agents"]["job-1"]["state"], "force_cleared")
        self.assertEqual(self.typed(), {"job-1": ["/clear", L.DEFAULT_NUDGE]})
        self.assertEqual(folders, ["/srv/a"])                         # where its pane is
        self.assertEqual(check.call_args[0][:2], ("/srv/a", 600.0))
        self.assertEqual([to for to, _ in self.transport.sent], ["loan-09-bot@" + DOMAIN])
        watcher.answer_check("job-1")
        self.assertIn("Your floor is 100000 and your ceiling is 150000.", self.transport.sent[-1][1])

    def test_a_check_that_fails_or_cannot_run_leaves_it_alone(self):
        clear = {"state": "clear", "reason": ""}
        for answer, kw in ((clear, {"tree_clean": lambda row: False}), (clear, {"folder": lambda row: None}),
                           ({"state": "unknown", "reason": "no answer"}, {}),
                           ({"state": "inflight", "reason": "a timer"}, {})):
            watcher, _ = self.watcher({"builder": 0, "job-1": 200000}, **kw)
            with self.subTest(answer=answer, kw=list(kw)), \
                    patch.object(X.inflight_check, "check", return_value=answer):
                for now in (1000, 1600, 9000):
                    watcher.sweep(now=now)
                self.assertEqual(self.typed(), {})

    def test_the_folder_reaches_the_commands_as_one_argument(self):
        with patch.dict(os.environ, {"FLEETCTL_LEASED_TREE_CMD": "sudo -n tree-check {cwd}"}):
            row = L.with_folder(R.RegistryLoader(pool=L.from_env).load()[-1], "/srv/a b; c")
        self.assertEqual(shlex.split(row["tree_cmd"]), ["sudo", "-n", "tree-check", "/srv/a b; c"])

    def test_limits_from_the_settings(self):
        self.assertEqual(X._leased_limits(), L.Limits(100000, 150000, 600.0))
        with patch.dict(os.environ, {"FLEETCTL_LEASED_FLOOR": "5", "FLEETCTL_LEASED_CEILING": "9",
                                     "FLEETCTL_LEASED_IDLE_S": "60"}):
            self.assertEqual(X._leased_limits(), L.Limits(5, 9, 60.0))
        with patch.dict(os.environ, {"FLEETCTL_LEASED_FLOOR": "900000"}), \
                self.assertLogs("eph-broker.fleetctl.context", logging.ERROR):
            self.assertEqual(X._leased_limits(), L.Limits(100000, 150000, 600.0))

    def test_the_settings_reach_the_parts(self):
        with patch.dict(os.environ, {"FLEETCTL_CLEAR": "1", "FLEETCTL_CONTEXT": "1", "FLEETCTL_BUS": "zulip",
                                     "FLEETCTL_BUS_DOMAIN": DOMAIN, "FLEETCTL_BUS_BOT_ENV": "/nonexistent/control",
                                     "FLEETCTL_LEASED_NUDGE": "Read the brief."}):
            drv = C.from_env(runtime=Panes("builder", "job-1"))
            watcher = X.from_env(drv)
            self.assertEqual(drv.leased_nudge, "Read the brief.")
            self.assertIn("no live lease", drv.bus.sender_map.refusal_for("loan-10-bot@" + DOMAIN))
            self.assertEqual(watcher.leased_limits, L.Limits(100000, 150000, 600.0))
            self.assertEqual(watcher.folder(watcher.loader.load()[-1]), "/srv/a")
            drv.loader.pin()                                          # a reload under way changes nothing for the old part
            os.environ["FLEETCTL_LEASED_PATH"] = ""
            self.assertEqual([r["name"] for r in drv.loader.load()], ["builder", "job-1"])


class SuperviseTests(Case):
    def supervisor(self, *alive, **kw):
        self.rt, self.sink = sup_suite.FakeRuntime(alive=set(alive) | {"builder"}), sup_suite.FakeSink()
        return S.Supervisor(R.RegistryLoader(), self.rt, escalation=self.sink, host=HOST, **kw)

    def state(self, sup, now, name="job-1"):
        return sup.sweep(now=now)["sessions"].get(name, {}).get("state")

    def test_a_gone_session_is_marked_ended_and_never_restarted(self):
        path = self.put("job-1", bus_name="spare-1")
        sup = self.supervisor("job-1")
        self.assertEqual(self.state(sup, 1000), "alive")
        self.rt.alive.discard("job-1")
        self.assertEqual(self.state(sup, 1030), "ended")
        self.assertEqual(json.loads(Path(path).read_text())["ended_at"], 1030)
        self.assertIsNone(self.state(sup, 1060))
        self.assertNotIn("spare-1", R.bus_names())
        self.assertEqual((self.rt.spawns, self.sink.sent), ([], []))

    def test_a_new_one_gets_time_to_start(self):
        self.put("job-1")
        sup = self.supervisor()
        self.assertEqual(self.state(sup, 1000), "starting")
        self.assertEqual(self.state(sup, 1000 + S.TEMPORARY_START_S - 1), "starting")
        self.assertEqual(self.state(sup, 1000 + S.TEMPORARY_START_S), "ended")
        self.put("job-1", bus_name="spare-1")                         # the next agent under this name
        self.assertEqual(self.state(sup, 2000), "starting")
        self.assertEqual(self.rt.spawns, [])

    def test_no_clear_answer_marks_nobody(self):
        path = self.put("job-1")
        sup = self.supervisor("job-1")
        sup.sweep(now=1000)
        with patch.object(self.rt, "session_state", return_value=None):
            self.assertEqual(self.state(sup, 1030), "unknown")
        self.rt.server = None
        self.rt.alive.discard("job-1")
        self.assertEqual(self.state(sup, 1060), "unchecked")
        self.assertNotIn("ended_at", Path(path).read_text())

    def test_a_row_without_a_terminal_session_is_ended_after_two_misses_in_a_row(self):
        hermes = dict(harness="hermes", hermes_health_url="http://127.0.0.1:1/health", hermes_socket="/run/h")
        codex = dict(harness="codex", run_as="agent-user", codex_socket="/run/c")
        for module, keys in ((S.hermes, hermes), (S.codex, codex)):
            path = self.put("job-1", **keys)
            sup = self.supervisor()
            answers = [(True, "alive"), (False, "unknown"), (None, "unknown"), (False, "unknown"), (True, "alive"),
                       (False, "unknown"), (False, "ended")]
            for i, (alive, state) in enumerate(answers):
                self.assertNotIn("ended_at", Path(path).read_text())
                with patch.object(module, "alive", return_value=alive):
                    self.assertEqual(self.state(sup, 1000 + 30 * i), state, (keys["harness"], i))
            self.assertEqual(json.loads(Path(path).read_text())["ended_at"], 1180)
            self.assertEqual((self.rt.spawns, self.sink.sent), ([], []))

    def test_a_server_that_exits_with_its_last_temporary_agent_is_no_page(self):
        self.standing()
        self.put("job-1")
        sup = self.supervisor("job-1")
        sup.sweep(now=1000)
        self.rt.server, self.rt.alive = False, set()
        self.assertEqual(self.state(sup, 1030), "ended")
        self.assertEqual((self.rt.spawns, self.sink.sent), ([], []))

    def test_no_restart_on_request(self):
        # Through _restart(), which the stall check uses too.
        self.put("job-1", restart_cmd="restart-agent job-1")
        sup, told = self.supervisor("job-1"), []
        sup.restarts = type("Limits", (), {"refusal": lambda *a: "", "add": lambda *a: True})()
        self.assertTrue(sup.request_restart("job-1", "respawn-request", refused=told.append))
        with patch.object(sup, "_launch", side_effect=AssertionError("started")):
            self.assertEqual(self.state(sup, 1000), "alive")
        self.assertEqual(told, ["a temporary agent is never restarted"])

    def test_an_expired_agent_is_left_alone(self):
        path = self.put("job-1", expires_at=time.time() - 1)
        sup = self.supervisor("job-1")
        self.assertIsNone(self.state(sup, 1000))
        self.assertNotIn("ended_at", Path(path).read_text())
        self.assertEqual(self.rt.spawns, [])


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""access.py, access_file.py and access_gate.py self-tests: the rules, their file, who is asking and every broker route.

stdlib assert only, same runner shape as test_events.py. The broker side is the real app.Handler on a loopback port.
The cases for the check itself are in access-vectors.json, so another version of the check can run them too.
"""
import http.client, http.server, json, os, socket, stat, sys, tempfile, threading, time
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

import access
import access_file
import access_gate
import access_people
import actions
import app
import identity
import oidc
import pane_pass
import repo_catalog
import routing
import sandbox
import stream
from viewer import panes

PASS = []
PROXY = {"X-Broker-Proxy-Secret": "synthetic-proxy-secret"}
TOKEN = "synthetic-wall-token"
PANE_KEY = "synthetic-pane-key-" + "k" * 20
ACT = {"X-Broker-Action": "1", "Content-Type": "application/json", "Sec-Fetch-Site": "same-origin"}
KEY, MADE_UP = "vikunja:task:9001", "vikunja:task:9777"
SID = "3f2b8c1e-9a4d-4e6f-8b7a-1c2d3e4f5a6b"
KEEPER = {"group": "keepers", "role": "admin"}
FILE = {"version": 1, "roles": [{"id": "status", "may": ["agents.see", "work.see"]}], "rules": [
    KEEPER,
    {"group": "staff", "role": "operator"},
    {"group": "guests", "role": "read-only"},
    {"group": "lookers", "role": "status"},
    {"group": "elsewhere", "role": "operator", "where": {"agents": {"all": True, "except": ["willow"]},
                                                         "work": {"all": True, "except": ["repo:garden-site"]}}},
    {"token": "wall", "role": "read-only"}]}


def ok(name):
    PASS.append(name); print(f"  PASS  {name}")


def person(group, name="sam"):
    """The headers of somebody whom the proxy signed in. Everybody is in the module's group too."""
    return {**PROXY, "X-Auth-User": name, "X-Auth-Groups": group + "|viewers"}


CALLERS = {"nobody": {"X-Forwarded-For": "192.0.2.7"}, "local": {}, "token": {"Authorization": "Bearer " + TOKEN},
           "status": person("lookers"), "read-only": person("guests"), "operator": person("staff"),
           "admin": person("keepers"), "hidden": person("elsewhere")}


def text(doc=None, *rules):
    return json.dumps({**(doc or {"version": 1}), "rules": list(rules)} if rules else doc or FILE)


class Server(http.server.ThreadingHTTPServer):
    """Knows the requests it is still at, and hangs up on them when it closes."""
    daemon_threads = True

    def __init__(self, *a):
        self.running = {}                       # thread -> its connection
        super().__init__(*a)

    def process_request_thread(self, request, address):
        me = threading.current_thread()
        self.running[me] = request
        try:
            super().process_request_thread(request, address)
        finally:
            del self.running[me]

    def server_close(self):
        super().server_close()
        for connection in list(self.running.values()):
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:                     # it ended by itself
                pass


class Broker:
    """app.Handler on loopback with a made-up broker behind it: one live run in the repo garden-site, one module and a
    folder for the rules file and the state."""

    def __init__(self, rules=None, **env):
        self.first, self.env = rules, env

    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.rules = os.path.join(self.tmp.name, "config", "access.json")
        os.makedirs(os.path.dirname(self.rules))
        if self.first is not None:
            self.save(self.first)
        env = {"BROKER_AUTH_MODE": "", "BROKER_ACCESS_FILE": self.rules, "BROKER_ACCESS_ADMIN": "",
               "BROKER_ACCESS_TOKENS": "wall=WALL_TOKEN", "WALL_TOKEN": TOKEN, "BROKER_READ_TOKENS": "",
               "BROKER_STATE_PATH": os.path.join(self.tmp.name, "state", "broker.sqlite3"),
               "BROKER_ACTIONS_ENABLED": "1", "BROKER_ACTIONS_GROUP": "ops", "BROKER_ACTIONS_AUDIT_HANDLE": "",
               "BROKER_ACTIONS_PROXY_SECRET": PROXY["X-Broker-Proxy-Secret"], "BROKER_STREAM_ENABLED": "1",
               "BROKER_STREAM_GROUP": "ops", "BROKER_STREAM_USER_HEADER": "X-Auth-User",
               "BROKER_STREAM_GROUPS_HEADER": "X-Auth-Groups", "BROKER_STREAM_MAX_S": "0.01",
               "BROKER_PANE_PASS_KEY_ENV": "PANE_KEY", "PANE_KEY": PANE_KEY,
               "BROKER_MODULE_AGENTS_GROUP": "viewers", "WORKER_SANDBOX": "off", **self.env}
        live, row = {KEY: {"state": "open_running"}}, "code"
        worker = SimpleNamespace(stream_session=SID, repo="/srv/checkouts/garden-site")
        module = SimpleNamespace(config={"label": "Agents", "cmd": [], "group_var": "BROKER_MODULE_AGENTS_GROUP"},
                                 status=lambda: {"state": "up", "last_error": None})
        host = SimpleNamespace(modules={"agents": module}, reload=lambda name: (200, {"ok": True}))
        host.status = lambda headers, opens: {n: m.status() for n, m in host.modules.items() if opens(m)}
        done = lambda *a, **kw: (200, {"ok": True})
        self.fake = SimpleNamespace(
            coalescer=SimpleNamespace(lock=threading.Lock(), live=live, pending={}, deduped=0,
                                      forward_message=lambda key, *a: key in live),
            adapter=SimpleNamespace(_lock=threading.Lock(), _workers={KEY: worker}, repo_parked=lambda key: row),
            liveness=SimpleNamespace(cancel=lambda key, why: 0 if key in live else None),
            route_stamps={KEY: row}, module_host=host, set_drain=Mock(return_value={"enabled": True}), rejected=0,
            echo_guard=SimpleNamespace(dropped=0), ingest=Mock(return_value=None), move_to_front=done,
            restart=SimpleNamespace(status=lambda: {"ok": True}),
            reconcile_recovery=done, ops_rerun=Mock(side_effect=done), _ticket=lambda ref: SimpleNamespace(assignees=[], labels=[]),
            drain_status=lambda: {"error": "", "recovery_required": 0, "dispatching": False, "live_workers": 1,
                                  "recovery_subjects": [KEY]})
        fleet = {"agents": {"willow": {"state": "alive", "context_state": None}}}
        self.patches = [
            patch.dict(os.environ, env), patch.object(app, "BROKER", self.fake), patch.object(access_file, "CHECK_S", 0),
            patch.object(access_file, "RULES", access_file.RulesFile()), patch.object(access_file, "LOG", access_file.Log()),
            patch.dict(access_gate._nameless, {"day": None, "seen": set()}), patch.object(access_gate, "_announced", [False]),
            patch.object(access_people, "SEEN", access_people.Seen()), patch.dict(access_gate._viewed, clear=True),
            patch.dict(access_gate._unproven, clear=True),
            patch.object(stream, "PROJECTS_DIR", self.tmp.name), patch.object(stream, "HISTORY_PATH", ""),
            patch.object(stream, "_hist", None), patch.object(stream, "POLL_S", 0.01),
            patch.object(app.dash, "snapshot", lambda *a, **kw: {"ok": True}),
            patch.object(app.dash, "run_status", lambda broker, key, view=None: (200, {"ok": True, "subject_key": key})
                         if key in live else app.dash.unknown_run(key)),
            patch.object(app.fleet_status, "detail", lambda *a: fleet), patch.object(app.fleet_status, "summary", lambda *a: fleet),
            patch.object(app.modhost, "serve", lambda handler, host: handler._reply(200, {"ok": True})),
            patch.object(actions, "OVERRIDES", Mock(view=lambda: {}, edit=lambda *a: [])), patch.object(actions.events, "emit")]
        for p in self.patches:
            p.start()
        os.makedirs(os.path.join(self.tmp.name, "a-project"))
        with open(os.path.join(self.tmp.name, "a-project", SID + ".jsonl"), "w") as f:
            f.write('{"type": "user"}\n')
        stream.remember(KEY, SID)
        self.web = self.listen(app.Handler)
        return self

    def __exit__(self, *a):
        self.web.shutdown()
        with patch.object(access_gate.Request, "still_valid", lambda asked: False):     # ends the open streams
            self.web.server_close()
            for t in list(self.web.running):    # each may still write into the folder that goes away below
                t.join(10)
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    @staticmethod
    def listen(handler):
        srv = Server(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv

    def save(self, content):
        """Replace the file the way an editor does, so the inode is another one every time."""
        with open(self.rules + ".new", "w", encoding="utf-8") as f:
            f.write(content if isinstance(content, str) else json.dumps(content))
        os.replace(self.rules + ".new", self.rules)

    def restart(self):
        """What a restart does to the rules: only the files are left."""
        access_file.RULES = access_file.RulesFile()

    def open(self, path, headers=None, method="GET", body=None):
        """(status, body, headers) of one request. A POST has the headers of the dashboard's page."""
        conn = http.client.HTTPConnection("127.0.0.1", self.web.server_port, timeout=10)
        conn.putrequest(method, path)
        sent = {**(ACT if method == "POST" else {}), **(headers or {})}
        raw = json.dumps(body or {}).encode() if method == "POST" else b""
        for name, value in [*sent.items(), *([("Content-Length", str(len(raw)))] if raw else [])]:
            for one in value if isinstance(value, list) else [value]:
                conn.putheader(name, one)
        conn.endheaders(raw)
        r = conn.getresponse()
        out = r.read(), dict(r.headers)
        conn.close()
        return (r.status, *out)

    def code(self, path, headers=None, **kw):
        return self.open(path, headers, **kw)[0]

    def log(self):
        try:
            with open(access_file.log_path(), encoding="utf-8") as f:
                return [json.loads(line) for line in f]
        except FileNotFoundError:
            return []


# ---------------------------------------------------------------- the check

def test_vectors():
    with open(os.path.join(HERE, "access-vectors.json"), encoding="utf-8") as f:
        sets = json.load(f)["sets"]
    asked = 0
    for one in sets:
        rules = access.parse(json.dumps(one["file"]))
        for case in one["cases"]:
            who, on = case["who"], case.get("on")
            caller = identity.Viewer(who["kind"], who.get("name", ""), tuple(who.get("groups", ())), None)
            thing = {} if on is None else {"agent": on["agent"], "box": on.get("box")} if "agent" in on \
                else {"work": access.Place(on.get("kind"), on.get("repo"))}
            now = access._Reader({}).until(case["at"], ()) if "at" in case else 0
            assert access.can(caller, case["may"], rules, now=now, **thing) is case["yes"], (one["name"], case)
            if on is not None:
                rows = access.visible(caller, case["may"], ["row"], rules, lambda row: thing, now=now)
                assert rows == (["row"] if case["yes"] else []), (one["name"], case)
            asked += 1
    try:
        access.can(caller, "agents.sea", rules)
        raise AssertionError("an unknown permission is a mistake in the code")
    except ValueError:
        pass
    ok("the check: %d cases from access-vectors.json, visible() says the same" % asked)


def test_strict_reading():
    good = access.parse(json.dumps(FILE))
    assert good.roles["status"] == {"agents.see", "work.see"} and len(good.rules) == 6
    with_comments = access.parse('{"_note": "x", "version": 1, "rules": [{"_why": [1], "person": "kim", "role": "admin"}]}')
    assert with_comments.source == {"version": 1, "rules": [{"person": "kim", "role": "admin"}]}
    rule = lambda more: '{"version": 1,\n "rules": [{"person": "kim", "role": "admin"},\n  {%s}]}' % more
    role = lambda more: '{"version": 1,\n "roles": [{%s}],\n "rules": [{"person": "kim", "role": "admin"}]}' % more
    for bad, line, says in (
            ("", 1, "not JSON"), ("[]", 1, "must be an object"), ('{"version": 1}', 1, "no 'rules'"),
            ('{"version": 2, "rules": []}', 1, "version"), ('{"version": true, "rules": []}', 1, "version"),
            ('{"version": 1, "rules": {}}', 1, "list"), ('{"version": 1,\n "rulez": [],\n "rules": []}', 2, "'rulez'"),
            ('{"version": 1,\n "rules": [],\n "rules": []}', 3, "twice"), ('{"version": NaN, "rules": []}', None, "NaN"),
            ('{"version": 1,\n "rules": []}', 2, "broker.roles"),
            (rule('"person": "a", "group": "b", "role": "read-only"'), 3, "exactly one"),
            (rule('"role": "read-only"'), 3, "exactly one"), (rule('"person": "a"'), 3, "no 'role'"),
            (rule('"person": "a", "role": "boss"'), 3, "'boss'"), (rule('"person": "", "role": "read-only"'), 3, "person"),
            (rule('"person": " a", "role": "read-only"'), 3, "person"), (rule('"person": 7, "role": "read-only"'), 3, "person"),
            (rule('"person": "a", "role": "read-only", "role": "admin"'), 3, "twice"),
            (rule('"person": "a", "role": "read-only", "untill": "2030-01-31T23:59Z"'), 3, "'untill'"),
            (rule('"person": "a", "role": "read-only", "until": "2030-01-31"'), 3, "until"),
            (rule('"person": "a", "role": "read-only", "until": "2030-02-31T10:00Z"'), 3, "until"),
            (rule('"person": "a", "role": "read-only", "until": "2030-01-31T23:59"'), 3, "until"),
            (rule('"person": "a", "role": "read-only", "until": null'), 3, "until"),
            (rule('"anyone": false, "role": "read-only"'), 3, "anyone"), (rule('"anyone": true, "role": "admin"'), 3, "anyone"),
            (rule('"local": true, "role": "operator"'), 3, "local"), (rule('"token": "t", "role": "operator"'), 3, "token"),
            (rule('"person": "a", "role": "admin", "where": {"agents": "all"}'), 3, "where"),
            (rule('"person": "a", "role": "read-only", "where": {"agent": "all"}'), 3, "'agent'"),
            (rule('"person": "a", "role": "read-only", "where": {"agents": "atlas"}'), 3, "agents"),
            (rule('"person": "a", "role": "read-only", "where": {"agents": ["host:attic"]}'), 3, "host:attic"),
            (rule('"person": "a", "role": "read-only", "where": {"work": ["garden-site"]}'), 3, "repo:"),
            (rule('"person": "a", "role": "read-only", "where": {"work": {"all": true}}'), 3, "except"),
            (rule('"person": "a", "role": "read-only", "where": {"work": {"all": false, "except": []}}'), 3, "all"),
            (role('"id": "admin", "may": []'), 2, "built in"), (role('"id": "x"'), 2, "no 'may'"),
            (role('"id": "x", "may": ["agents.sea"]'), 2, "agents.sea"), (role('"id": "x", "may": "agents.see"'), 2, "list"),
            (role('"id": "x", "may": []}, {"id": "x", "may": []'), 2, "twice"),
            ("[" * 100000, None, "not JSON"), (" " * (access.MAX_CHARS + 1), None, "over"),
            ('{"version": 1, "rules": [{"person": "kim", "role": "admin", "until": "2030-01-31T23:59Z"}]}', 1, "end date"),
            ('{"version": 1, "rules": [{"anyone": true, "role": "read-only"}]}', 1, "broker.roles")):
        try:
            access.parse(bad)
        except access.Broken as e:
            assert says in str(e) and line in (None, e.line), (bad[:120], line, e.line, str(e))
        else:
            raise AssertionError("accepted: " + bad[:200])
    ok("reading: every mistake makes the file broken, with its line; comments are left out")


# ---------------------------------------------------------------- the file

def test_file_states():
    admin, staff = person("keepers"), person("staff")
    with Broker() as b:
        assert access_file.RULES.current() is None and b.code("/state", CALLERS["nobody"]) == 200, "no file, no rules"
        b.save("{broken")
        assert b.code("/state", admin) == b.code("/state", CALLERS["nobody"]) == 401, "broken at the first start"
        with patch.dict(os.environ, {"BROKER_ACCESS_ADMIN": "person:sam, group:rescue"}):
            assert b.code("/state", admin) == b.code("/state", person("rescue", "jo")) == 200, "the emergency admin gets in"
            assert b.code("/state", person("staff", "jo")) == 401
        os.unlink(b.rules)
        b.save(FILE)
        assert b.code("/state", staff) == 200 and access_file.RULES.problem == ""
        assert stat.S_IMODE(os.stat(access_file.copy_path()).st_mode) == 0o600
        for spoil in (lambda: b.save("{broken"), lambda: b.save(b'\xff'.decode("latin-1") * 3), lambda: os.unlink(b.rules)):
            spoil()
            for step in ("now", "after a restart"):
                assert (b.code("/state", staff), b.code("/state", CALLERS["nobody"])) == (200, 401), step
                assert access_file.RULES.problem, step
                b.restart()
        b.save(text(None, KEEPER))
        assert b.code("/state", staff) == 401 and b.code("/state", admin) == 200, "a new file counts at once"
        b.save(text(None, {"group": "staff", "role": "read-only"}))
        assert b.code("/state", staff) == 401 and b.code("/state", admin) == 200, "without an admin the file is broken"
        with open(access_file.copy_path(), "w") as f:
            f.write("{broken")
        b.restart()
        assert b.code("/state", admin) == 401, "file and copy are both broken"
        os.unlink(b.rules)
        assert b.code("/state", admin) == b.code("/state", CALLERS["nobody"]) == 401, "deleting the file opens nothing"
        with patch.dict(os.environ, {"BROKER_ACCESS_FILE": "off"}):
            assert access_file.RULES.current() is None and b.code("/state", CALLERS["nobody"]) == 200
    ok("file: broken, gone, restarted or without an admin, the last good rules stay; only off goes back")


def test_what_python_cannot_read_opens_nothing():
    """A nesting that the reader's own recursion can't follow, and any other exception while a file is read."""
    admin, staff, nobody = person("keepers"), person("staff"), CALLERS["nobody"]
    deep = [text % ("[" * 600 + "]" * 600) for text in (
        '{"version": 1, "rules": %s}', '{"version": 1, "rules": [], "more": %s}',
        '{"version": 1, "roles": [{"id": "x", "may": [%s]}], "rules": [{"person": "kim", "role": "admin"}]}')]
    for spoiled in deep:
        try:
            access.parse(spoiled)
            raise AssertionError("accepted: " + spoiled[:60])
        except access.Broken:
            pass
        with Broker() as b:
            assert b.code("/state", nobody) == 200, "no rules yet"
            b.save(spoiled)
            for step in ("a first file on a running broker", "at the next request", "after a restart", "and the next"):
                assert b.code("/state", admin) == b.code("/state", nobody) == 401, step
                assert access_file.RULES.problem, step
                if step == "at the next request":
                    b.restart()
            with patch.dict(os.environ, {"BROKER_ACCESS_ADMIN": "person:sam"}):
                assert b.code("/state", admin) == 200, "the emergency admin gets in"
            os.unlink(b.rules)
            b.save(FILE)
            assert b.code("/state", staff) == 200
            b.save(spoiled)
            for step in ("with good rules loaded", "with only their copy"):
                assert (b.code("/state", staff), b.code("/state", nobody)) == (200, 401), step
                assert access_file.RULES.problem, step
                b.restart()
            with open(access_file.copy_path(), "w") as f:
                f.write(spoiled)
            b.restart()
            assert b.code("/state", admin) == b.code("/state", nobody) == 401, "the copy too"
            os.unlink(b.rules)
            b.restart()
            assert b.code("/state", admin) == b.code("/state", nobody) == 401, "only a broken copy"
    with Broker(FILE) as b, patch.object(access_file, "_read", side_effect=RuntimeError("a surprise")), \
            patch.object(access_file.log, "error") as error:
        assert b.code("/state", admin) == b.code("/state", nobody) == 401
        assert any("is broken" in c.args[0] for c in error.call_args_list), "it is in the log"
    ok("file: nested too deep or any other surprise is a broken file, first, after a restart, over good rules and as copy")


def test_unknown_names_are_a_warning():
    where = lambda agents, work: {"group": "staff", "role": "operator", "where": {"agents": agents, "work": work}}
    with Broker() as b:
        registry = os.path.join(b.tmp.name, "registry.json")
        with open(registry, "w") as f:
            json.dump([{"name": "willow", "cwd": "/srv", "launch_cmd": "x", "host": "attic"}], f)
        cat = repo_catalog.Catalog([repo_catalog.Repo("example/listed", "listed")], tier_b=[], deny=[])
        env = {"FLEETCTL_REGISTRY_PATH": registry, "FLEETCTL_SESSIONS_DIR": "", "BROKER_HOST": "cellar",
               "FLEET_CONTROL_PLANES": "", "INFRA_REPO_MAP": "example/mapped=/srv/checkouts/mapped"}

        def warned(*rules):
            b.save(text(None, KEEPER, *rules))
            with patch.object(access_file.log, "warning") as warning:
                assert b.code("/state", person("keepers")) == 200, "never a reason to refuse"
            return [c.args[0] % c.args[1:] for c in warning.call_args_list]

        with patch.dict(os.environ, env), patch.object(repo_catalog, "_OVERRIDE", cat), \
                patch.object(routing, "CODE_REPO_ALLOWLIST", {"/srv/checkouts/garden-site/"}):
            known = ["repo:garden-site", "repo:listed", "repo:mapped", "kind:code"]
            assert warned(where(["willow", "box:attic", "box:cellar"], known)) == []
            assert warned(where({"all": True, "except": ["willow"]}, {"all": True, "except": known})) == []
            for agents, work in ((["wilow", "box:atic"], ["repo:garden-sit", "kind:cod"]),
                                 ({"all": True, "except": ["wilow", "box:atic"]},
                                  {"all": True, "except": ["repo:garden-sit", "kind:cod"]})):
                lines = warned(where(agents, work))
                assert len(lines) == 4 and all(any(repr(name) in line for line in lines)
                                               for name in ("wilow", "atic", "garden-sit", "cod")), lines
            os.unlink(registry)
            lines = warned(where(["willow"], ["repo:garden-site"]))
            assert len(lines) == 1 and "could not compare the agents" in lines[0], lines
    ok("file: a kind, repo, agent or box that nobody knows is a warning, in a list and in an except list")


def test_rules_stay_the_same_for_one_request():
    with Broker(FILE) as b:
        handler = SimpleNamespace(headers=person("staff"), client_address=("127.0.0.1", 1), path="/state")
        asked = access_gate.Request(handler, b.fake, "GET", "/state")
        b.save(text(None, KEEPER))
        assert asked.can("work.see") and not access_gate.Request(handler, b.fake, "GET", "/state").can("work.see")
        with patch.object(access_file, "CHECK_S", 3600):
            access_file.RULES.current()
            b.save(FILE)
            assert b.code("/state", person("staff")) == 401, "not looked at yet"
            with patch.object(app.log, "exception"):
                app._reload_on_hup()
            assert b.code("/state", person("staff")) == 200, "SIGHUP looks at once"
    ok("file: one request keeps its rules, SIGHUP reads the file at once")


def test_a_copy_that_cannot_be_written():
    with Broker(FILE) as b, patch.object(access_file, "_write", side_effect=OSError(28, "full")):
        with patch.object(access_file.log, "error") as error:
            assert b.code("/state", person("staff")) == b.code("/state", person("staff")) == 200
            assert sum("last good copy" in c.args[0] for c in error.call_args_list) == 1, "said once"
        assert not os.path.exists(access_file.copy_path())
    with Broker(FILE) as b:
        with patch.object(access_file, "_write", side_effect=OSError(28, "full")):
            assert b.code("/state", person("staff")) == 200
        assert b.code("/state", person("staff")) == 200 and os.path.exists(access_file.copy_path()), "tried again"
    ok("file: a last good copy that can't be written stops nobody and is tried again")


def test_settings_are_checked_at_startup():
    with Broker(FILE):
        for bad in ("kim", "person:", "token:wall"):
            with patch.dict(os.environ, {"BROKER_ACCESS_ADMIN": bad}):
                try:
                    access_gate.check_config()
                    raise AssertionError(bad)
                except ValueError:
                    pass
        access_gate.check_config()
        for bad in ("wall", "wall=A,wall=B", "a b=C", "wall=" + "not-a-variable-but-a-token"):
            with patch.dict(os.environ, {"BROKER_ACCESS_TOKENS": bad}):
                try:
                    identity.check_config()
                    raise AssertionError(bad)
                except ValueError as e:
                    assert "not-a-variable" not in str(e)
        identity.check_config()
        with patch.dict(os.environ, {"BROKER_READ_TOKENS": "wall=WALL_TOKEN,n8n=N8N_TOKEN"}):
            identity.check_config()             # the same name for the same variable
        with patch.dict(os.environ, {"BROKER_READ_TOKENS": "wall=OTHER_TOKEN"}):
            try:
                identity.check_config()
                raise AssertionError("one name, two variables")
            except ValueError as e:
                assert "wall" in str(e)
    ok("startup: a bad BROKER_ACCESS_ADMIN or BROKER_ACCESS_TOKENS is refused, without repeating a token")


# ---------------------------------------------------------------- who is asking

def test_who_is_asking():
    nobody = ("nobody", "")
    sam = person("staff")
    with Broker(FILE) as b:
        seen = []
        real = identity.caller
        with patch.object(identity, "caller", lambda *a: seen.append(real(*a)) or seen[-1]):
            def who(headers):
                b.open("/actions", headers)
                return seen[-1][:2]
            assert who(sam) == ("person", "sam") and seen[-1].groups == ("staff", "viewers")
            assert who({}) == ("local", "")
            assert who(CALLERS["token"]) == ("token", "wall")
            for name, headers in {
                    "a user header without the secret": {k: v for k, v in sam.items() if k not in PROXY},
                    "groups without the secret": {"X-Auth-Groups": "keepers"},
                    "an empty user header": {"X-Auth-User": ""},
                    "a wrong secret": {**sam, "X-Broker-Proxy-Secret": "wrong"},
                    "a wrong secret and nothing else": {"X-Broker-Proxy-Secret": "wrong"},
                    "a wrong secret with a good token": {**CALLERS["token"], "X-Broker-Proxy-Secret": "wrong"},
                    "the secret without a user": PROXY,
                    "the secret twice": {**sam, "X-Broker-Proxy-Secret": list(PROXY.values()) * 2},
                    "the user twice": {**sam, "X-Auth-User": ["sam", "kim"]},
                    "the groups twice": {**sam, "X-Auth-Groups": ["staff", "keepers"]},
                    "a wrong token": {"Authorization": "Bearer wrong"},
                    "a token twice": {"Authorization": ["Bearer " + TOKEN, "Bearer " + TOKEN]},
                    "another scheme": {"Authorization": "Basic d2FsbDp4"},
                    "Forwarded": {"Forwarded": "for=192.0.2.7"}, "X-Forwarded-For": {"X-Forwarded-For": "192.0.2.7"},
                    "X-Forwarded-Proto": {"X-Forwarded-Proto": "https"}, "X-Real-IP": {"X-Real-IP": "192.0.2.7"},
                    "an empty X-Forwarded-For": {"X-Forwarded-For": ""}}.items():
                assert who(headers) == nobody, name
            for var in ("WALL_TOKEN", "BROKER_ACTIONS_PROXY_SECRET"):
                with patch.dict(os.environ, {var: ""}):
                    assert who(CALLERS["token"] if var == "WALL_TOKEN" else sam) == nobody, var + " unset"
            with patch.dict(os.environ, {"BROKER_ACCESS_TOKENS": "", "BROKER_READ_TOKENS": "wall=WALL_TOKEN"}):
                assert who(CALLERS["token"]) == ("token", "wall"), "the older setting"
        assert identity.caller({}, "192.0.2.7")[:2] == identity.caller({}, None)[:2] == nobody, "not from this machine"
    with Broker(FILE, BROKER_AUTH_MODE="oidc") as b:
        me = {"Cookie": oidc.SESSION_COOKIE + "=x"}
        session = lambda headers: ({"user": "sam", "groups": ["staff"]}, 60) if "Cookie" in headers else (None, 0)
        with patch.object(oidc, "session", session):
            assert identity.caller(me, "127.0.0.1")[:3] == ("person", "sam", ("staff",))
            assert identity.caller({**me, **PROXY}, "127.0.0.1").kind == "person"
            assert identity.caller({**me, "X-Broker-Proxy-Secret": "wrong"}, "127.0.0.1").kind == "nobody"
            assert identity.caller({k: v for k, v in sam.items() if k not in PROXY}, "127.0.0.1").kind == "local", "ignored"
            assert identity.caller(sam, "127.0.0.1").kind == "nobody", "through the proxy, but not signed in"
            assert identity.caller(CALLERS["token"], "192.0.2.7")[:2] == ("token", "wall")
            assert identity.caller({}, "127.0.0.1").kind == "local"
            assert b.code("/state", me) == 200 and b.code("/state", sam) == 401
            code, _, headers = b.open("/dash.html", CALLERS["nobody"])
            assert (code, headers["Location"]) == (302, "/auth/login?next=%2Fdash.html"), "a page goes to the login"
            with patch.object(oidc, "session", lambda headers: ({"user": "jo", "groups": []}, 60)):
                code, page, _ = b.open("/dash.html", me)
                assert code == 401 and b"ask an admin" in page.lower(), "signed in already, so no second login"
    ok("who is asking: the whole table, in both modes")


# ---------------------------------------------------------------- the routes

EVERYBODY = (200,) * 8
# (method, path, body, the code for each of CALLERS in that order). `hidden` may do everything an operator may, but not
# see the run. OWN: the same answer for everybody, and the same as without a rules file.
OWN = None
CASES = (
    ("GET", "/health", None, EVERYBODY),
    ("GET", "/", None, (302,) * 8),
    ("GET", "/auth/login", None, (404,) * 8),               # they exist in login mode only (test_oidc.py)
    ("GET", "/auth/callback", None, (404,) * 8),
    ("GET", "/auth/logout", None, (404,) * 8),
    ("GET", "/dash.html", None, (401, 401, 200, 200, 200, 200, 200, 200)),
    ("GET", "/dash", None, (401, 401, 200, 200, 200, 200, 200, 200)),
    ("GET", "/state", None, (401, 401, 200, 200, 200, 200, 200, 200)),
    ("GET", "/runs/" + KEY, None, (401, 401, 200, 200, 200, 200, 200, 404)),
    ("GET", "/stream/" + KEY, None, (401, 401, 200, 403, 200, 200, 200, 404)),
    ("GET", "/stream-status/" + KEY, None, (401, 401, 200, 200, 200, 200, 200, 200)),
    ("GET", "/history/" + KEY + "/" + SID[:8], None, (401, 401, 200, 403, 200, 200, 200, 404)),
    ("GET", "/fleetctl/status", None, (401, 401, 200, 200, 200, 200, 200, 200)),
    ("GET", "/viewer-status", None, (401, 401, 200, 200, 200, 200, 200, 200)),
    ("GET", "/viewer/agents/api/agents", None, (401, 401, 404, 404, 200, 200, 200, 404)),
    ("POST", "/viewer/agents/api/x", {}, (401, 401, 404, 404, 403, 403, 200, 404)),
    ("GET", "/actions", None, (401, 401, 200, 200, 200, 200, 200, 200)),
    ("GET", "/actions/settings", None, (401, 401, 403, 403, 403, 403, 200, 403)),
    ("GET", "/actions/rerun/9001", None, (401, 401, 403, 403, 403, 200, 200, 404)),
    ("POST", "/actions/cancel", {"subject_key": KEY}, (401, 401, 403, 403, 403, 200, 200, 409)),
    ("POST", "/actions/message", {"subject_key": KEY, "text": "hi"}, (401, 401, 403, 403, 403, 200, 200, 409)),
    ("POST", "/actions/rerun", {"task_id": 9001}, (401, 401, 403, 403, 403, 200, 200, 409)),
    ("POST", "/actions/reconcile", {"subject_key": KEY, "decision": "retry"}, (401, 401, 403, 403, 403, 200, 200, 409)),
    ("POST", "/actions/move-to-front", {"subject_key": KEY}, (401, 401, 403, 403, 403, 200, 200, 409)),
    ("POST", "/actions/drain", {"enabled": True}, (401, 401, 403, 403, 403, 403, 200, 403)),
    ("POST", "/actions/settings", {"rows": {}}, (401, 401, 403, 403, 403, 403, 200, 403)),
    ("POST", "/actions/module_reload", {"name": "agents"}, (401, 401, 403, 403, 403, 403, 200, 403)),
    ("GET", "/actions/setup", None, (401, 401, 403, 403, 403, 403, 200, 403)),
    ("GET", "/actions/setup-lists", None, (401, 401, 403, 403, 403, 403, 200, 403)),
    ("GET", "/actions/setup-import", None, (401, 401, 403, 403, 403, 403, 200, 403)),
    # 409: the body names no revision, so the admin got as far as the file
    ("POST", "/actions/setup", {}, (401, 401, 403, 403, 403, 403, 409, 403)),
    ("POST", "/actions/setup-undo", {}, (401, 401, 403, 403, 403, 403, 409, 403)),
    ("POST", "/actions/setup-import", {}, (401, 401, 403, 403, 403, 403, 409, 403)),
    ("GET", "/actions/setup-restart", None, (401, 401, 403, 403, 403, 403, 200, 403)),
    ("POST", "/actions/setup-restart", {}, (401, 401, 403, 403, 403, 403, 400, 403)),       # it says neither start nor cancel
    ("POST", "/actions/setup-model-test", {}, (401, 401, 403, 403, 403, 403, 400, 403)),    # 400: it names no address
    ("POST", "/actions/setup-check", {"ticket": 7}, (401, 401, 403, 403, 403, 403, 400, 403)),
    ("POST", "/actions/setup-test", {"name": "nothing"}, (401, 401, 403, 403, 403, 403, 404, 403)),   # no such connection
    ("POST", "/actions/made-up", {}, (404,) * 8),
    ("POST", "/access/pane-pass", {"agent": "willow"}, (401, 401, 403, 403, 403, 200, 200, 404)),
    ("GET", "/access", None, (401, 401, 403, 403, 403, 403, 200, 403)),
    ("GET", "/access/file", None, (401, 401, 403, 403, 403, 403, 200, 403)),
    ("GET", "/access/log", None, (401, 401, 403, 403, 403, 403, 200, 403)),
    ("POST", "/access/start", {}, (401, 401, 403, 403, 403, 403, 409, 403)),        # there are rules already
    ("POST", "/access/save", {}, (401, 401, 403, 403, 403, 403, 400, 403)),         # and this body has nothing in it
    ("GET", "/web/frame.js", None, (401, 401, 200, 200, 200, 200, 200, 200)),
    ("POST", "/event", {"source": "x"}, OWN),
    ("POST", "/webhooks/gitlab", {}, OWN),
    ("POST", "/webhooks/github", {}, OWN),
    ("POST", "/forge/gitlab", {}, OWN),
    ("POST", "/tracker/github", {}, OWN),
    ("POST", "/rerun", {}, OWN),
    ("POST", "/message", {}, OWN),
    ("POST", "/reconcile", {}, OWN),
    ("POST", "/drain", {}, OWN),
    ("POST", "/move-to-front", {}, OWN),
    ("POST", "/canary", {}, OWN),
    ("GET", "/canary", None, OWN),
    ("POST", "/catalog/refresh", {}, OWN),
)


def test_every_route_for_every_caller():
    asked = [access.find(method, path)[0] for method, path, _, _ in CASES]
    assert set(asked) == set(access.ROUTES), "a line of access.ROUTES has no case here"
    with Broker() as b:
        before = {(m, p): b.code(p, h, method=m, body=body) for m, p, body, want in CASES if want is OWN
                  for h in [CALLERS["nobody"]]}
        assert set(before.values()) <= {400, 401, 403, 503}, before
    with Broker(FILE) as b:
        for method, path, body, want in CASES:
            codes = tuple(b.code(path, headers, method=method, body=body) for headers in CALLERS.values())
            assert codes == (want or (before[method, path],) * 8), (method, path, codes)
        for headers, code, reason in ((CALLERS["status"], 403, "forbidden"), (CALLERS["read-only"], 200, "ok"),
                                      (CALLERS["hidden"], 404, "gone")):
            answer = json.loads(b.open("/stream-status/" + KEY, headers)[1])
            assert (answer["status"], answer["reason"]) == (code, reason), answer
    ok("routes: %d requests, each as nobody, local, token, status, read-only, operator, admin and hidden" % len(CASES))


def test_code_and_table_have_the_same_routes():
    names = {r.name for r in access.ROUTES}
    methods = {n[len("_route_"):] for n in dir(app.Handler) if n.startswith("_route_")}
    assert names == methods, "only in one of them: %s" % sorted(names ^ methods)
    with Broker(FILE) as b:
        app.Handler._route_forgotten = lambda self, asked: self._reply(200, {"secret": True})
        try:
            for method, path in (("GET", "/forgotten"), ("POST", "/forgotten"), ("GET", "/forgotten/"), ("GET", "/state/x"),
                                 ("GET", "/access/made-up"), ("GET", "/_route_state"), ("GET", "/runs"), ("GET", "/actions/cancel")):
                for headers in CALLERS.values():
                    assert b.code(path, headers, method=method) == 404, path
            # the same without a rules file, and for a route of today whose line is gone
            without = tuple(r for r in access.ROUTES if r.name != "state")
            with patch.object(access, "ROUTES", without):
                assert b.code("/state", CALLERS["admin"]) == 404
                with patch.dict(os.environ, {"BROKER_ACCESS_FILE": "off"}):
                    assert b.code("/state") == b.code("/forgotten") == 404
        finally:
            del app.Handler._route_forgotten
    # app.Handler answers GET and POST in one place, so no path can go around the table
    assert [n for n in dir(app.Handler) if n.startswith("do_")] == ["do_GET", "do_POST"]
    ok("routes: the code and the table have the same ones; without a line it is a 404 for everybody")


def test_hidden_answers_like_a_made_up_name():
    asks = lambda key: (("GET", "/runs/" + key, None), ("GET", "/stream/" + key, None), ("GET", "/stream-status/" + key, None),
                        ("GET", "/history/" + key + "/" + SID[:8], None), ("GET", "/actions/rerun/" + key.split(":")[2], None),
                        ("POST", "/actions/cancel", {"subject_key": key}),
                        ("POST", "/actions/message", {"subject_key": key, "text": "hi"}),
                        ("POST", "/actions/rerun", {"task_id": key.split(":")[2]}),
                        ("POST", "/actions/rerun", {"task_id": int(key.split(":")[2]), "model": "x"}),
                        ("POST", "/actions/reconcile", {"subject_key": key, "decision": "retry"}),
                        ("POST", "/actions/move-to-front", {"subject_key": key}))
    with Broker(FILE) as b:
        for real, made_up in zip(asks(KEY), asks(MADE_UP)):
            (code, body, _), other = (b.open(path, CALLERS["hidden"], method=m, body=sent) for m, path, sent in (real, made_up))
            assert (code, body.replace(KEY.encode(), MADE_UP.encode())) == other[:2], real
            assert b"garden-site" not in body, real
        b.fake.ops_rerun.assert_not_called()
        # and somebody who sees everything gets the same for a name that does not exist
        for m, path, sent in asks(MADE_UP)[:4] + asks(MADE_UP)[5:7]:
            admin, limited = (b.open(path, CALLERS[who], method=m, body=sent)[:2] for who in ("admin", "hidden"))
            assert admin == limited, path
    ok("hidden: a run that somebody may not see answers exactly like one that does not exist")


def test_made_up_names_at_the_real_broker():
    """The answers that access_gate copies for hidden runs are the ones the real Broker gives."""
    import test_drain
    harness = test_drain.DrainTests()
    harness.setUp()
    try:
        b = harness.broker()
        with patch.object(b, "_ticket", return_value=None):
            for verb, body in (("cancel", {}), ("message", {"text": "hi"}), ("reconcile", {"decision": "retry"}),
                               ("move-to-front", {}), ("rerun", {"task_id": 9777})):
                asked = SimpleNamespace(route=access.find("POST", "/actions/" + verb)[0], path="/actions/" + verb)
                want = access_gate.Request._made_up(asked, MADE_UP)
                assert actions.run(b, verb, {"subject_key": MADE_UP, **body}, "sam") == want, verb
    finally:
        harness.tearDown()
    ok("hidden: the answers for a made-up name are the real broker's")


def test_unknown_place_is_hidden():
    with Broker(FILE) as b:
        limited, worker = CALLERS["hidden"], b.fake.adapter._workers[KEY]
        ask = lambda: b.code("/runs/" + KEY, limited)
        worker.repo = "/srv/checkouts/other-site"
        assert ask() == 200
        worker.repo = None
        assert ask() == 404, "no repo known yet"
        b.fake.adapter._workers.clear()
        assert ask() == 404 and b.code("/runs/" + KEY, CALLERS["operator"]) == 200, "only a plain all covers it"
        with patch("routing_overrides.templates", return_value={"inbox/mail": SimpleNamespace(capability="inbox"),
                                                                "code": SimpleNamespace(capability="code")}):
            assert access_gate.place_of(b.fake, KEY) == ("code", None)
            b.fake.route_stamps[KEY] = "Inbox/mail"
            assert access_gate.place_of(b.fake, KEY) == ("inbox", None), "a row that nobody knows"
            b.fake.route_stamps[KEY] = "inbox/mail"
            assert access_gate.place_of(b.fake, KEY) == ("inbox", "") and ask() == 200, "work without a repo goes by its kind"
        assert access_gate.place_of(b.fake, MADE_UP) == access_gate.place_of(b.fake, None) == (None, None)
    ok("place: a run whose repo is not known is only covered by a plain all")


def test_actions_keep_their_other_checks():
    admin = CALLERS["admin"]
    with Broker(FILE) as b:
        for bad in ({"X-Broker-Action": "0"}, {"Content-Type": "text/plain"}, {"Sec-Fetch-Site": "cross-site"}):
            for path in ("/actions/drain", "/viewer/agents/api/x"):
                assert b.code(path, {**admin, **bad}, method="POST", body={"enabled": True}) == 403, (path, bad)
        for var, paths in (("BROKER_ACTIONS_ENABLED", (("POST", "/actions/drain"), ("GET", "/actions/settings"),
                                                       ("POST", "/viewer/agents/api/x"))),
                           ("BROKER_STREAM_ENABLED", (("GET", "/stream/" + KEY), ("GET", "/history/%s/%s" % (KEY, SID[:8]))))):
            with patch.dict(os.environ, {var: ""}):
                for method, path in paths:
                    assert b.code(path, admin, method=method) == 404, (var, path)
        b.fake.set_drain.assert_not_called()
        b.save(text({"version": 1, "roles": [{"id": "again", "may": ["work.rerun"]}]}, KEEPER, {"group": "staff", "role": "again"}))
        staff, body = CALLERS["operator"], {"task_id": 9001}
        assert b.code("/actions/rerun", staff, method="POST", body=body) == 200
        for model in ("opus", "", 0, False):
            assert b.code("/actions/rerun", staff, method="POST", body={**body, "model": model}) == 403, "needs work.model"
        assert "model" not in json.loads(b.open("/actions/rerun/9001", staff)[1])
        assert "model" in json.loads(b.open("/actions/rerun/9001", admin)[1])
        assert json.loads(b.open("/actions", staff)[1]) == {"enabled": True, "allowed": True, "may": [], "sees": ["work"]}
        assert json.loads(b.open("/actions", admin)[1])["may"] == sorted(access.BROKER_PERMISSIONS)
    ok("actions: page checks and switches count for admins too, a model needs its own permission")


def test_health():
    with Broker(FILE) as b:
        for who in ("nobody", "local", "hidden"):
            assert b.open("/health", CALLERS[who])[:2] == (200, b'{"ok": true}'), who
        full = json.loads(b.open("/health", CALLERS["token"])[1])
        assert full["drain"]["recovery_subjects"] == [KEY] and full["fleetctl"]["agents"]
        b.save(text(None, KEEPER, {"group": "staff", "role": "read-only", "where": {"work": "all"}}))
        partly = json.loads(b.open("/health", CALLERS["operator"])[1])
        assert "drain" in partly and "fleetctl" not in partly, "the fleet block needs every agent"
        b.fake.drain_status = Mock(side_effect=app.StateError("x"))
        assert b.open("/health")[:2] == (503, b'{"ok": false}')
    ok("health: ok and the code for everybody, the rest only with work.see on all work")


def test_modules_are_closed_for_limited_callers():
    agents = lambda role, **where: {"group": "staff", "role": role, **({"where": where} if where else {})}
    all_agents = {"version": 1, "roles": [{"id": "every", "may": sorted(access.AGENT_PERMISSIONS)}]}
    path, staff = "/viewer/agents/x", CALLERS["operator"]
    with Broker(FILE) as b:
        for doc, rule, get, post in (
                (None, agents("read-only"), 200, 403), (None, agents("read-only", agents="all"), 200, 403),
                (None, agents("read-only", agents={"all": True, "except": ["willow"]}), 404, 404),
                (None, agents("read-only", agents=["atlas"]), 404, 404), (None, agents("read-only", work="all"), 404, 404),
                (all_agents, agents("every"), 200, 200), (all_agents, agents("every", agents=["atlas"]), 404, 404)):
            b.save(text(doc, KEEPER, rule))
            codes = b.code(path, staff), b.code(path, staff, method="POST")
            assert codes == (get, post), (rule, codes)
            assert (b'agents' in b.open("/viewer/made-up/x", staff)[1]) is False
        b.save(FILE)
        assert b.open(path, CALLERS["hidden"])[:2] == b.open("/viewer/made-up/x", CALLERS["hidden"])[:2]
        outside = {**PROXY, "X-Auth-User": "kim", "X-Auth-Groups": "keepers"}
        assert b.code(path, outside) == 404, "the module's own group stays in force"
        with patch.dict(os.environ, {"BROKER_MODULE_AGENTS_GROUP": ""}):
            assert b.code(path, CALLERS["admin"]) == 404
        assert json.loads(b.open("/viewer-status", outside)[1]) == {}
        pages = [b.open("/dash.html", CALLERS[who])[1] for who in ("admin", "hidden")]
        assert pages[0] != pages[1] == app.dash.PAGE.encode(), "the page lists only modules that open"
    ok("modules: open only with every agent, and acting only with every agent permission")


def test_the_page_says_why():
    with Broker(FILE) as b:
        stranger = person("strangers")
        code, page, _ = b.open("/dash.html", stranger)
        assert code == 401 and b"you have no access yet" in page.lower()
        assert json.loads(b.open("/state", stranger)[1]) == access_gate.NO_ACCESS
        assert json.loads(b.open("/state", CALLERS["nobody"])[1]) == access_gate.NOT_SIGNED_IN
        assert b.code("/state", {**stranger, "Accept": "text/html"}) == 401
    ok("401: a page says to ask an admin, a script gets JSON")


# ---------------------------------------------------------------- passes for the terminal

def may_of(answer):
    """What a pass says, read by the pane server's own reader."""
    assert answer[0] == 200, answer
    return panes.read_pass(json.loads(answer[1])["pass"], PANE_KEY.encode())


def test_pane_pass():
    path = "/access/pane-pass"
    ask = lambda b, headers, agent, **kw: b.open(path, headers, method="POST", body={"agent": agent}, **kw)[:2]
    roles = {"version": 1, "roles": [{"id": "watcher", "may": ["agents.pane"]}, {"id": "typist", "may": ["agents.type"]},
                                     {"id": "looker", "may": ["agents.read"]}]}
    staff = CALLERS["operator"]
    with Broker(FILE) as b:
        got = may_of(ask(b, CALLERS["admin"], "atlas"))
        assert (got.person, got.agent, got.may) == ("sam", "atlas", ["message", "pane", "type"])
        assert 50 < got.until - time.monotonic() <= 60 and got.id != may_of(ask(b, CALLERS["admin"], "atlas")).id
        assert may_of(ask(b, staff, "atlas")).may == ["message"], "an operator can't watch"
        with patch.dict(os.environ, {"BROKER_ACTIONS_ENABLED": ""}):
            assert may_of(ask(b, CALLERS["admin"], "atlas")).may == ["pane"], "actions are off: only looking"
            assert ask(b, staff, "atlas")[0] == 403
        for bad in ({"X-Broker-Action": "0"}, {"Content-Type": "text/plain"}, {"Sec-Fetch-Site": "cross-site"}):
            assert ask(b, {**CALLERS["admin"], **bad}, "atlas")[0] == 403, bad
        for body in ({}, {"agent": ""}, {"agent": 7}, {"agent": ["atlas"]}):
            assert b.code(path, CALLERS["admin"], method="POST", body=body) == 400, body
        b.save(text(roles, KEEPER, {"group": "staff", "role": "watcher", "where": {"agents": ["atlas"]}},
                    {"group": "staff", "role": "typist", "where": {"agents": ["maple"]}},
                    {"group": "staff", "role": "looker", "where": {"agents": ["birch"]}}))
        assert may_of(ask(b, staff, "atlas")).may == ["pane"] and may_of(ask(b, staff, "maple")).may == ["pane", "type"]
        assert ask(b, staff, "birch")[0] == 403, "seen, but neither pane nor message"
        assert ask(b, staff, "willow") == ask(b, staff, "made-up") == (404, b'{"ok": false, "error": "not found"}')
        refused = [r for r in b.log() if r["what"] == "refused" and r["route"] == "POST " + path]
        assert refused and PANE_KEY not in str(b.log()), "in the access log"
        for env in ({"BROKER_PANE_PASS_KEY_ENV": ""}, {"PANE_KEY": ""}, {"PANE_KEY": "k" * 31}):
            with patch.dict(os.environ, env), patch.object(pane_pass, "_warned", set()), \
                    patch.object(pane_pass.log, "error") as error:
                assert ask(b, CALLERS["admin"], "atlas")[0] == ask(b, staff, "made-up")[0] == 404, env
                assert error.call_count == ("PANE_KEY" in env), "said once"
    ok("pane pass: per agent, only what the rules give, hidden like made up, and none without a good key")


def test_pane_pass_by_box():
    with Broker(text({"version": 1, "roles": [{"id": "watcher", "may": ["agents.pane"]}]}, KEEPER,
                     {"group": "staff", "role": "watcher", "where": {"agents": ["box:cellar"]}})) as b:
        registry = os.path.join(b.tmp.name, "registry.json")
        with open(registry, "w") as f:
            json.dump([{"name": n, "cwd": "/srv", "launch_cmd": "x", "host": h}
                       for n, h in (("atlas", "cellar"), ("maple", "attic"))], f)
        with patch.dict(os.environ, {"FLEETCTL_REGISTRY_PATH": registry, "BROKER_HOST": "cellar", "FLEET_STATUS_PATH": ""}):
            codes = [b.code("/access/pane-pass", CALLERS["operator"], method="POST", body={"agent": n})
                     for n in ("atlas", "maple", "made-up")]
        assert codes == [200, 404, 404], codes
    ok("pane pass: a rule for a box covers the agents known to be on it")


def test_pane_pass_without_rules_and_with_a_session():
    ask = lambda b, headers: b.open("/access/pane-pass", headers, method="POST", body={"agent": "atlas"})[:2]
    with Broker() as b:
        got = may_of(ask(b, person("anything")))
        assert got.may is None and got.person == "sam", "no rights in it, the pane server asks its group"
        for headers in ({}, PROXY, {"X-Auth-User": "sam"}, {**person("ops"), "X-Broker-Action": "0"}, CALLERS["token"]):
            assert ask(b, headers)[0] == 403, headers
        with patch.dict(os.environ, {"BROKER_PANE_PASS_KEY_ENV": ""}):
            assert ask(b, person("anything"))[0] == ask(b, {})[0] == 404
    left = [600]
    with patch.object(oidc, "session", lambda h: ({"user": "sam", "groups": ["staff"]}, left[0]) if "Cookie" in h else (None, 0)):
        for rules, may in ((None, None), (FILE, ["message"])):
            with Broker(rules, BROKER_AUTH_MODE="oidc") as b:
                me = {"Cookie": oidc.SESSION_COOKIE + "=x"}
                left[0] = 600
                assert may_of(ask(b, me)).may == may
                left[0] = 20
                assert may_of(ask(b, me)).until - time.monotonic() < 21, "never longer than the session"
                assert ask(b, {})[0] == 401
    ok("pane pass: without rules it only says who asks; with a session it ends with it")


# ---------------------------------------------------------------- the log

def test_access_log():
    secret_text = "the text of the message"
    with Broker() as b:
        b.code("/actions/drain", person("ops"), method="POST", body={"enabled": True})
        assert b.log() == [] and not os.path.exists(access_file.log_path()), "nothing is written without rules"
        b.save(FILE)
        for _ in range(3):
            b.code("/runs/" + KEY, CALLERS["hidden"])
            b.code("/actions/drain", CALLERS["operator"], method="POST")
        b.code("/actions/message", CALLERS["operator"], method="POST", body={"subject_key": KEY, "text": secret_text})
        b.code("/state", {"Authorization": "Bearer wrong-" + TOKEN})
        lines = b.log()
        assert [(r["who"], r["what"]) for r in lines] == [
            ("file", "rules changed"), ("person:sam", "refused"), ("person:sam", "refused"), ("person:sam", "action"),
            ("nobody", "refused")], lines
        assert lines[0]["after"]["rules"] == FILE["rules"] and lines[0]["before"]["rules"] == []
        assert (lines[1]["permission"], lines[1]["on"], lines[1]["route"]) == ("work.see", KEY, "GET /runs/{rest}"), lines[1]
        assert lines[2]["permission"] == "broker.pause" and lines[3]["verb"] == "message" and lines[3]["target"] == KEY
        with open(access_file.log_path()) as f:
            raw = f.read()
        assert secret_text not in raw and TOKEN not in raw
        assert stat.S_IMODE(os.stat(access_file.log_path()).st_mode) == 0o600
        b.save(text(None, KEEPER))
        b.code("/health")
        b.save("{broken")
        b.code("/health")
        changed, broken = b.log()[-2:]
        assert changed["after"]["rules"] == [] and changed["before"]["rules"] == FILE["rules"][1:], changed
        assert broken["what"] == "rules broken" and broken["problem"].startswith("line 1"), broken
        until = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 1000))
        b.save(text(None, KEEPER, {"person": "alex", "role": "operator", "until": until}))
        b.code("/health")
        later = time.time() + 2000
        with patch.object(access_file.time, "time", lambda: later):
            b.code("/health"), b.code("/health")
        assert [r["what"] for r in b.log()[-2:]] == ["rules changed", "rule ended"], "said once"
        with patch.object(access_file, "LOG_MAX_BYTES", 10):
            access_file.LOG.write("file", "x")
            access_file.LOG.write("file", "y")
        assert len(b.log()) == 1 and os.path.exists(access_file.log_path() + ".1") \
            and not os.path.exists(access_file.log_path() + ".2")
    ok("log: changes, broken files, ended rules, actions and refused tries; no message text, no token, two files")


def test_nameless_callers_are_named_once_a_day():
    with Broker() as b, patch.object(access_gate.log, "warning") as warning:
        for _ in range(2):
            for path in ("/state", "/runs/" + KEY):
                b.code(path, {"User-Agent": "wall/1"})
        b.code("/state", {"User-Agent": "other/2"})
        b.code("/state", person("staff"))
        b.code("/health", {"User-Agent": "wall/1"})
        assert [c.args[1:] for c in warning.call_args_list] == [("/state", "wall/1"), ("/runs/<key>", "wall/1"),
                                                                ("/state", "other/2")]
        tomorrow = time.time() + 86400
        with patch.object(access_gate.time, "time", lambda: tomorrow):
            b.code("/state", {"User-Agent": "wall/1"})
        assert warning.call_count == 4
    ok("log: callers of /state and /runs without a name are said once a day, also without a rules file")


def test_the_folder_of_the_copy_and_the_log_is_always_hidden():
    with Broker() as b:
        folder = os.path.dirname(access_file.copy_path())
        assert folder == os.path.dirname(access_file.log_path()) != os.path.dirname(os.environ["BROKER_STATE_PATH"])
        assert not os.path.exists(folder) and os.path.realpath(folder) in sandbox.hidden_paths(), "before it exists"
        access_gate.check_config()
        assert stat.S_IMODE(os.stat(folder).st_mode) == 0o700 and os.listdir(folder) == [], "made at startup, without rules too"
        assert os.path.realpath(folder) in sandbox.hidden_paths(), "before either file exists"
        b.save(FILE)
        b.code("/state", CALLERS["hidden"])
        assert sorted(os.listdir(folder)) == ["access-last-good.json", "access-log.jsonl", "access-seen.json"]
        with patch.dict(os.environ, {"BROKER_ACCESS_FILE": "off"}):
            assert os.path.realpath(folder) in sandbox.hidden_paths()
        with patch.object(access_file, "make_folder", side_effect=OSError(30, "read-only")), \
                patch.object(access_gate.log, "error") as error:
            access_gate.check_config()
            assert error.called, "said, and no reason to stop"
    ok("sandbox: the folder of the copy and the log is there from startup and always hidden")


def test_the_folder_of_the_rules_file():
    with Broker() as b:
        folder = os.path.dirname(b.rules)
        hidden = lambda path: os.path.realpath(path) in sandbox.hidden_paths()
        assert hidden(folder), "before the file exists"
        b.save(FILE)
        for name in ("access.json.bak", ".access.json.swp"):
            open(os.path.join(folder, name), "w").close()
        assert hidden(folder), "an editor's copies are no reason to open it"
        other = os.path.join(folder, "tools")
        os.mkdir(other)
        assert not hidden(folder) and hidden(b.rules), "a worker may need the rest, so only the file"
        os.rmdir(other)
        link = os.path.join(b.tmp.name, "link.json")
        os.symlink(b.rules, link)
        with patch.dict(os.environ, {"BROKER_ACCESS_FILE": link}):
            assert hidden(folder) and not hidden(b.tmp.name), "behind a link"
    ok("sandbox: the rules file's folder is hidden while it holds nothing else, else only the file")


def test_workers_cannot_read_the_rules():
    with Broker(FILE) as b:
        assert os.path.realpath(b.rules) in sandbox.hidden_paths()
        b.code("/state", CALLERS["hidden"])
        for path in (access_file.copy_path(), access_file.log_path()):
            assert os.path.realpath(os.path.dirname(path)) in sandbox.hidden_paths(), path
    ok("sandbox: the rules file, its copy and the log are hidden from workers")


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    print(f"running {len(tests)} access self-tests...")
    failures = 0
    for t in tests:
        try:
            t()
        except Exception as e:
            failures += 1
            print(f"  FAIL  {t.__name__}: {type(e).__name__}: {e}")
    print(f"{len(PASS)} passed, {failures} failed")
    sys.exit(1 if failures else 0)

#!/usr/bin/env python3
"""The Settings page in a real browser, on a real broker (python3 app.py) with the made-up repos and people of the
mockup. What a test saves is looked for again after a reload of the page and a restart.

With ACCESS_SHOTS=<folder> it also takes the pictures for docs/screenshots.
"""
import hashlib, hmac, http.server, json, os, pathlib, re, socket, subprocess, sys, tempfile, threading, time, unittest, urllib.error, urllib.parse, urllib.request

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_access_browser as access_page
from viewer_support import BrowserTest

import settings_table
from broker_state import BrokerState
import web_files

ROOT = HERE.parent
WIDE, NARROW, ANSWER = access_page.WIDE, access_page.NARROW, access_page.ANSWER
ADMIN = {"BROKER_ACCESS_ADMIN": "person:kim"}
TOKEN, PUSH, TRACKER = "synthetic-gitlab-token", "synthetic-push-token", "synthetic-tracker-token"
# Made-up instructions for the pictures. They are signed in the folder of the test only.
PROMPTS = {"code/change-proposer": "You make one code change for one ticket.", "docs/writer": "You keep the handbook up to date.",
           "general/agent": "You do one task for one ticket.", "mr-review/agent": "You read one merge request and give one answer.",
           "research/read-only": "You look things up and answer in a comment.\n\nChange nothing. Name the source of every fact. Say it when you are not sure."}
TICKETS = {"VIKUNJA_URL": "http://tickets.example.com", "VIKUNJA_TOKEN": TRACKER}
AWAY = [("home/photo-wall", "Pictures on the wall"), ("lab/sensor-box", ""), ("lab/map-tiles", "Maps to look at offline"),
        ("home/recipes", ""), ("lab/weather-log", ""), ("home/budget", "")]
# What a run of each kind gets, asked of the broker's own code with the settings of a site
ASK_THE_BROKER = """
import json, app, coalescer, routing
from routing_overrides import templates
broker, out = app.Broker(), {}
for name, row in templates().items():
    run, who = row.with_model(), routing.worker_git_identity(row) if row.capability != 'read' else {}
    out[name] = {'cap': str(coalescer.row_concurrency().get(name.lower(), 'No limit')), 'fixes': str(routing.mr_iteration_max()),
                 'time': '%g' % round(broker.adapter.route_wall_clock(run, run.capability) / 60, 3), 'turns': str(broker.adapter.route_max_turns(run, run.capability)),
                 'model': run.backend if run.backend not in ('', 'claude') else run.model,
                 'git': who.get('GIT_AUTHOR_NAME'), 'mail': who.get('GIT_AUTHOR_EMAIL')}
print(json.dumps(out), flush=True)
import os; os._exit(0)
"""
# A small program for the module Agents: it only says that it is there.
MODULE = """
import http.server, os, socketserver
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = b'{"ok": true, "access": 1}' if self.path == '/healthz' else b'[]'
        self.send_response(200); self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
    def address_string(self): return ''
    def log_message(self, *a): pass
class S(socketserver.ThreadingMixIn, socketserver.UnixStreamServer): pass
S(os.environ['BROKER_MODULE_SOCKET'], H).serve_forever()
"""


class GitLab(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        path, query = urllib.parse.urlsplit(self.path).path.replace("/api/v4/", ""), dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))
        found = {"user": {"username": "eph-bot"}, "/me": {"name": "eph-bot"}, "namespaces": [{"full_path": n, "kind": "group"} for n in ("home", "lab", "archive")],
                 "projects": [{"path_with_namespace": p, "description": d, "default_branch": "main",
                               "http_url_to_repo": "https://gitlab.example.com/%s.git" % p} for p, d in
                              [("home/garden-site", "Plants and beds"), ("home/house-docs", "The handbook"), ("lab/tool-shed", ""), *AWAY]]}
        # the ticket tracker answers here too, at its own address
        found.update({"/api/v1/labels": [{"id": n, "title": t} for n, t in enumerate(("blocked", "eph:code-change", "eph:docs", "someday"), 1)],
                      "/api/v1/projects": [{"id": 1, "title": "Home"}],
                      "/api/v1/projects/1/projectusers": [{"id": n, "username": u, "name": ""} for n, u in enumerate(("eph", "eph-docs", "kim"), 1)]})
        if query.get("page") == "1":
            found["/api/v1/tasks"] = [{"id": int(n), "title": t["title"], "labels": [{"title": x} for x in t.get("labels", [])], "done": t.get("done", False)}
                                      for n, t in getattr(self.server, "tickets", {}).items() if query.get("s", "").lower() in t["title"].lower()]
        body = json.dumps(found.get(path, [])).encode()
        given = {self.headers.get("PRIVATE-TOKEN"), (self.headers.get("Authorization") or "")[7:]}
        self.send_response(200 if given & {TOKEN, TRACKER} else 401)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Site:
    """A folder with repos, settings and a broker that runs on them. `settings`: the first settings.json, None for no file,
    `older`: more files of the config folder by name, `env`: what the service sets."""

    def __init__(self, settings=(), older=None, **env):
        self.given, self.older, self.env = settings, older or {}, env

    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="eph-")
        self.root = pathlib.Path(self.tmp.name)
        self.config, self.git = self.root / "config", self.root / "git"
        self.path = self.config / "settings.json"
        for d in (self.config, self.git, self.root / "state"):
            d.mkdir()
        self.repo("garden-site", "home", {"package.json": '{"scripts": {"test": "x"}}', ".gitlab-ci.yml": ""})
        self.repo("house-docs", "home", {".gitlab-ci.yml": ""})
        self.repo("tool-shed", "lab", {"run-tests.sh": "", ".gitlab-ci.yml": ""})
        self.repo("photo-wall", "home", {"package.json": '{"scripts": {"test": "x"}}', ".gitlab-ci.yml": ""})
        now = time.time()
        (self.root / "history.jsonl").write_text("".join(json.dumps(
            {"key": "vikunja:task:%d" % (9100 + n), "sid": "3f2b8c1e-9a4d-4e6f-8b7a-1c2d3e4f5a6%d" % n, "ts": now - ago, "title": "A run",
             "kind": "code", "repo": repo}) + "\n" for n, (repo, ago) in enumerate((("tool-shed", 90000), ("house-docs", 3700), ("garden-site", 130)))))
        (self.root / "module.py").write_text(MODULE)
        self.gitlab = http.server.ThreadingHTTPServer(("127.0.0.1", 0), GitLab)
        threading.Thread(target=self.gitlab.serve_forever, daemon=True).start()
        if self.given is not None:
            self.path.write_text(json.dumps({"version": 1, "settings": self.settings() if self.given == () else self.given}))
        for name, text in self.older.items():
            (self.config / name).write_text(text)
        self.process = None
        self.start()
        return self

    def __exit__(self, *exc):
        self.stop()
        self.gitlab.shutdown()
        self.gitlab.server_close()
        self.tmp.cleanup()

    def repo(self, name, group, files):
        folder = self.git / name
        folder.mkdir()
        for file, text in files.items():
            (folder / file).write_text(text)
        for args in (["init", "-q"], ["remote", "add", "origin", "https://gitlab.example.com/%s/%s.git" % (group, name)]):
            subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True)

    def at(self, *names):
        return ":".join(str(self.git / n) for n in names)

    def settings(self, **more):
        return {"GITLAB_WEB_URL": "https://gitlab.example.com", "REPO_CATALOG_NS": "home,lab", "BROKER_PUSH_HOSTS": "gitlab.example.com",
                "CD_MR_AUTHOR": "eph-bot", "CODE_REPO_ALLOWLIST": self.at("garden-site", "tool-shed"),
                "GENERAL_REPO_ALLOWLIST": self.at("garden-site", "house-docs"), "GENERAL_REPO": self.at("house-docs"),
                "GENERAL_REPO_PATH": self.at("house-docs"),
                "ISSUE_REPO_MAP": "gitlab:home/garden-site=%s,gitlab:lab/tool-shed=%s" % (self.at("garden-site"), self.at("tool-shed")),
                "CODE_REPO_RUNNERS": "%s=npm,%s=none,%s=repo-test" % tuple(self.at(n) for n in ("garden-site", "house-docs", "tool-shed")),
                "CD_ENABLED": True, "CD_REPO_ALLOWLIST": "home/garden-site", "AUTO_MERGE_REPOS": "home/house-docs",
                "REPO_INFER_ENABLED": True, "REPO_DENY": "archive/*", "REPO_TIER_B": "",
                "repo-aliases": {"home/garden-site": {"aliases": ["garden", "plant site"]}, "home/house-docs": {"aliases": ["handbook"]}},
                "repo_model_pins": {self.at("tool-shed"): "opus"}, "DASH_INSTANCE_NAME": "Prototype", "CC_SHOW_THINKING_SUMMARIES": True,
                "AGENTDIR_QUICK_REPLIES": [{"label": "Yes", "text": "Yes, go ahead."}, {"label": "Not now", "text": "Not now, stop here."},
                                           {"label": "Explain", "text": "Explain that in one sentence."}],
                "BROKER_STREAM_ENABLED": True, "WORKER_AUTO_CONTINUE_ON_WALL_CLOCK": False, "WORKER_AUTO_SALVAGE_ON_WALL_CLOCK": False,
                "BROKER_MODULES": "agents,usage", "BROKER_MODULE_USAGE_LABEL": "Usage graphs", **more}

    def start(self):
        port = getattr(self, "port", None) or free_port()
        self.port, self.address = port, "http://127.0.0.1:%d/dash.html" % port
        proxy = access_page.base.PROXY["X-Broker-Proxy-Secret"]
        env = {"PATH": os.environ.get("PATH", ""), "HOME": str(self.root), "TMPDIR": str(self.root), "PORT": str(port),
               "PYTHONDONTWRITEBYTECODE": "1", "CONFIG_DIR": str(self.config), "WORKER_SANDBOX": "off",
               "BROKER_PROVENANCE_PATH": str(HERE / "fixtures/provenance.test.json"), "XDG_STATE_HOME": str(self.root / "state"),
               "BROKER_STREAM_HISTORY": str(self.root / "history.jsonl"), "GITLAB_API": "http://gitlab.example.com/api/v4",
               "http_proxy": "http://127.0.0.1:%d" % self.gitlab.server_port,       # so the made-up GitLab answers at that address
               "REPO_LOCAL_ROOTS": str(self.git), "GITLAB_MR_TOKEN": TOKEN, "GITLAB_PUSH_TOKEN": PUSH, "BROKER_ACTIONS_ENABLED": "1", "BROKER_ACTIONS_GROUP": "broker-admins",
               "BROKER_ACTIONS_PROXY_SECRET": proxy, "BROKER_STREAM_USER_HEADER": "X-Auth-User", "BROKER_STREAM_GROUP": "broker-admins",
               "BROKER_STREAM_GROUPS_HEADER": "X-Auth-Groups", "BROKER_MODULE_AGENTS_GROUP": "broker-admins",
               "BROKER_MODULE_AGENTS_CMD": "%s %s" % (sys.executable, self.root / "module.py"),
               "BROKER_MODULE_USAGE_UPSTREAM": "http://127.0.0.1:9", "BROKER_MODULE_USAGE_GROUP": "broker-admins", **ADMIN, **self.env}
        self.env_now = env
        with open(self.root / "broker.log", "a") as log:
            self.process = subprocess.Popen([sys.executable, str(ROOT / "app.py")], env=env, cwd=str(self.root), stdout=log, stderr=log)
        for _ in range(150):
            assert self.process.poll() is None, self.log()
            try:
                urllib.request.urlopen("http://127.0.0.1:%d/health" % port, timeout=2).close()
                return
            except OSError:
                time.sleep(0.1)
        raise AssertionError(self.log())

    def stop(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            self.process.wait(timeout=20)

    def prompts(self, texts):
        """Other instructions than the ones of this repo, from the next restart on."""
        for name, text in texts.items():
            path = self.root / "prompts" / (name + ".md")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        signed = self.root / "approved-prompts.json"
        signed.write_text(json.dumps({n: hashlib.sha256(t.encode()).hexdigest() for n, t in texts.items()}))
        self.env.update(PROMPTS_DIR=str(self.root / "prompts"), APPROVED_PROMPTS=str(signed))

    def restart(self):
        self.stop()
        self.start()

    def log(self):
        return (self.root / "broker.log").read_text()[-4000:]

    def saved(self):
        return json.loads(self.path.read_text())["settings"]


class connected_site(Site):
    """The connections of the mockup."""

    def __init__(self):
        boxes = {n: {"email": n + "@example.com", "ledger": "/var/lib/eph-broker/" + n, "posture": "Read only."} for n in ("home", "bills")}
        super().__init__((), {"inbox-accounts.json": json.dumps({"accounts": boxes})}, VIKUNJA_TOKEN="synthetic-vikunja", BROKER_HMAC_SECRET="synthetic-hmac",
                         GITLAB_WEBHOOK_TOKEN="synthetic-hook", GITLAB_MERGE_TOKEN="synthetic-merge", EVENTS_WEBHOOK_SECRET="synthetic-events")

    def settings(self, **more):
        return super().settings(
            VIKUNJA_URL="https://tickets.example.com", TICKET_URL_TEMPLATE="https://tickets.example.com/tasks/{}", ISSUE_AUTHOR_ALLOWLIST="kim,robin",
            NOTIFY_BACKEND="email", OPS_HANDLE="kim@example.com", NOTIFY_SMTP_HOST="smtp.example.com", NOTIFY_EMAIL_FROM="broker@example.com",
            EVENTS_WEBHOOK_URL="https://hooks.example.com/broker", trackers=[{"name": "github", "kind": "github", "authors": []}], **more)

    def start(self):
        self.env["BROKER_STATE_PATH"] = str(self.root / "state" / "broker.sqlite3")
        now = time.time()
        state = BrokerState(self.env["BROKER_STATE_PATH"])
        state.put("connections_last", {"vikunja": now - 180, "gitlab": now - 3 * 86400, "mailboxes": now - 1200, "messages": now - 720})
        state.close()
        super().start()


class bugs_site(Site):
    """A broker with one adapter more, that no file of the page knows."""

    def start(self):
        plug = self.root / "plug"
        plug.mkdir(exist_ok=True)
        (plug / "sitecustomize.py").write_text("import made_up_tracker\n")
        self.env["PYTHONPATH"] = os.pathsep.join(map(str, (plug, ROOT, HERE)))
        super().start()

    def deliver(self, name, body, secret):
        """One webhook, signed like the made-up provider does it. The status of the answer."""
        signed = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        request = urllib.request.Request("http://127.0.0.1:%d/tracker/%s" % (self.port, name), body, {"X-Bugs-Signature": signed})
        try:
            with urllib.request.urlopen(request, timeout=5) as answer:
                return answer.status
        except urllib.error.HTTPError as e:
            return e.code


BRIDGE = """#!%s
import json, pathlib, sys
asked = json.loads(sys.argv[3])["arguments"]
one = json.loads((pathlib.Path(__file__).parent / "tickets.json").read_text()).get(str(asked.get("id")))
if not one:
    sys.exit(1)
text = "**id:** %%s\\n**title:** %%s\\n**description:** %%s\\n**done:** %%s\\n" %% (asked["id"], one["title"], one.get("text", ""), str(one.get("done", False)).lower())
text += "**labels:** " + json.dumps([{"title": t} for t in one.get("labels", [])], indent=1) + "\\n"
text += "**created_by:** " + json.dumps({"username": one.get("by", "kim")}, indent=1) + "\\n"
print(json.dumps({"result": {"content": [{"type": "text", "text": text}]}}))
"""
WORKER = """#!%s
import json, os, pathlib, sys
said = sys.stdin.read()
with open(pathlib.Path(__file__).parent / "started.jsonl", "a") as f:
    f.write(json.dumps({"argv": sys.argv[1:], "said": said}) + chr(10))
print(json.dumps({"type": "result", "subtype": "success", "session_id": "x", "result": json.dumps({"status": "done", "summary": "Fine.", "wake": []})}))
"""


class working_site(Site):
    """A broker that can read tickets, with a stand-in for the program of a worker, which writes down what it was given."""

    def __init__(self, tickets, settings=(), **env):
        super().__init__(settings, **{**TICKETS, "WORKTREES_ROOT": "", **env})
        self.tickets = tickets

    def start(self):
        self.gitlab.tickets = self.tickets
        bin1 = self.root / "bin"
        bin1.mkdir(exist_ok=True)
        for name, text in (("bridge", BRIDGE), ("claude", WORKER)):
            (bin1 / name).write_text(text % sys.executable)
            (bin1 / name).chmod(0o755)
        (bin1 / "tickets.json").write_text(json.dumps(self.tickets))
        self.env.update(PATH="%s:%s" % (bin1, os.environ.get("PATH", "")), BROKER_MCP_SH=str(bin1 / "bridge"), BROKER_HMAC_SECRET="synthetic-hmac",
                        BROKER_STATE_PATH=str(self.root / "state" / "broker.sqlite3"), WORKTREES_ROOT=str(self.root / "work"))
        super().start()

    def event(self, number):
        """What the tracker sends when a ticket changes."""
        body = json.dumps({"source": "vikunja", "event_name": "task.updated", "task_id": number, "labels": self.tickets[str(number)]["labels"]}).encode()
        signed = hmac.new(self.env["BROKER_HMAC_SECRET"].encode(), body, hashlib.sha256).hexdigest()
        urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:%d/event" % self.port, body, {"X-Broker-HMAC": signed}), timeout=10).close()

    def started(self):
        """Everything that a worker was given so far, one text for each start."""
        path = self.root / "bin" / "started.jsonl"
        return path.read_text().splitlines() if path.exists() else []

    def idle(self):
        """Wait until no run is at work: a restart in the middle of one is another story."""
        def at_rest():
            with urllib.request.urlopen("http://127.0.0.1:%d/health" % self.port, timeout=5) as answer:
                return not json.load(answer).get("live_workers")
        return until(at_rest)

    def sign(self, name, answer="yes"):
        """A person at the terminal of this host."""
        import test_instructions
        return test_instructions.at_terminal([sys.executable, str(ROOT / "tools/eph-broker"), "sign", name], self.env_now, answer)


def until(done, seconds=30):
    end = time.time() + seconds
    while time.time() < end:
        if done():
            return True
        time.sleep(0.2)
    return False


class Page(access_page.Page):
    def __init__(self, test, site, size=WIDE, path="#settings", **more):
        super().__init__(test, site, size, path=path, **more)
        self.page.set_default_timeout(8000)

    def look(self, name, full=False):
        """A long page gets a longer screen, so what sticks to an edge isn't in the middle of the picture. A sheet scrolls in itself."""
        if full:
            tall = 2300 if self.size[0] <= 720 else 1500
            if not self.page.locator("dialog.fr[open]").count():
                tall = max(self.size[1], self.page.evaluate("document.documentElement.scrollHeight"))
            self.page.set_viewport_size({"width": self.size[0], "height": tall})
        if os.environ.get("ACCESS_SHOTS"):          # a picture shows no folder of whoever takes it
            self.page.evaluate("""root => { const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
              while (w.nextNode()) if (w.currentNode.data.includes(root)) w.currentNode.data = w.currentNode.data.replaceAll(root, '/srv'); }""",
                               str(self.world.root))
        super().look(name)
        if full:
            self.page.set_viewport_size({"width": self.size[0], "height": self.size[1]})

    def do(self, action, value=None):
        if action in ("setsave", "varsave", "varback", "move"):     # so done() can't see the message of the save before
            self.page.evaluate("document.querySelectorAll('.toast').forEach(e => { e.hidden = true; })")
        super().do(action, value)

    def ready(self, a="setsel"):
        # First the broker's answer, as long as that takes. The limit of the page only starts once it has something to draw.
        self.page.wait_for_function("() => { const t = document.querySelector('#settings-page').innerText.trim(); return t && !t.includes('Loading the settings'); }",
                                    timeout=ANSWER)
        self.at(a).wait_for()
        return self

    def tab(self, name):
        if self.size[0] <= 720:
            self.do("settabs")
            self.pick(name)
        else:
            self.page.locator("#tab-settings-" + name).click()
        self.page.wait_for_function("n => document.querySelector('#tab-settings-' + n)?.getAttribute('aria-selected') === 'true'", arg=name)

    def fill(self, form, field, text):
        box = self.page.locator("[id='f-%s-%s']" % (form, field)).last
        box.fill(text)
        return box

    def value(self, form, field):
        return self.page.locator("[id='f-%s-%s']" % (form, field)).last.input_value()

    def choose(self, form, field, value):
        self.do("setpick", form + "|" + field)
        self.pick(value)

    def token(self, form, field, text):
        self.fill(form, field, text).press("Enter")

    def save(self, form, says="Saved"):
        self.do("setsave", form)
        self.done(says)

    def done(self, says="Saved"):
        self.page.wait_for_function("t => { const e = document.querySelector('.toast.fr:not([hidden])'); return e && e.innerText.includes(t); }",
                                    arg=says, timeout=ANSWER)

    def refused(self, action, value):
        """A save that the broker has to say no to. Its answer is waited for, not a number of seconds."""
        with self.page.expect_response("**/actions/setup", timeout=ANSWER) as answer:
            self.do(action, value)
        self.test.assertEqual(answer.value.status, 400)

    def on(self, action, value):
        return self.at(action, value).get_attribute("aria-checked") == "true"

    def text(self):
        return self.page.locator("#v-settings").inner_text()

    def again(self):
        self.page.reload()


class SettingsPage(BrowserTest):
    def test_looks(self):
        for size, scheme in ((WIDE, "light"), (NARROW, "light"), (WIDE, "dark"), (NARROW, "dark")):
            with self.subTest(size=size, scheme=scheme), Site() as site:
                p = Page(self, site, size, scheme=scheme).ready()
                p.page.get_by_text("home/house-docs").first.wait_for()
                if not p.wide:
                    high = p.page.evaluate("[...document.querySelectorAll('#tabbar a:not([hidden]) > span:not(.tb-n)')].map(e => [e.innerText, e.offsetHeight, e.scrollWidth > e.clientWidth])")
                    self.assertIn("Usage graphs", [t for t, _, _ in high])
                    self.assertEqual((len({h for _, h, _ in high}), any(cut for _, _, cut in high)), (1, False), "each name on one line, none cut")
                self.every_tab(p)
                p.close()

    def every_tab(self, p):
        site, page = p.world, p.page
        shed = str(site.git / "tool-shed")
        close = lambda: None if p.wide else p.do("close")
        p.look("repos", full=True)
        p.do("setsel", str(site.git / "house-docs")); p.do("setpick", "repos|merge"); p.look("repo-merging"); p.escape(); close()
        p.do("setsel", shed); p.look("repo", full=True)
        p.do("setpick", "repos|test"); p.look("repo-tests"); p.escape()
        p.do("setpick", "repos|pin"); p.look("repo-model"); p.escape(); close()
        p.do("add"); p.do("addrepo", "home/photo-wall"); page.get_by_text("Tests found").wait_for(); p.look("add-repo")
        p.do("addrepo", "lab/map-tiles"); page.get_by_text("The host has no copy of it yet").wait_for(); p.look("no-copy")
        p.do("close"); page.locator(".askd").wait_for(); p.look("ask"); page.locator(".askd .btn", has_text="Drop").click()
        p.tab("work"); p.look("kinds"); p.do("worktab", "limits"); p.look("limits", full=True)
        page.locator("#f-limits-hold").click(); p.look("limits-hold"); p.escape()
        p.fill("limits", "all", "many"); page.locator("#f-limits-time").click(); page.evaluate("scrollTo(0, 0)"); p.look("mistake")
        p.do("setback", "limits")
        p.tab("modules"); page.locator("#settings-page").get_by_text("Running").first.wait_for(timeout=20000)
        page.locator("#settings-page").get_by_text("Not answering").first.wait_for(timeout=60000)
        p.do("setsel", "usage"); p.look("module", full=True); close()
        p.tab("display"); p.look("display", full=True)
        p.tab("all"); p.do("allat"); p.look("all-filter"); p.escape(); p.look("all")
        page.locator("#evq").fill("retry"); p.do("var", "CD_RETRY_MAX"); p.look("all-find")
        p.tab("access"); p.at("start").wait_for(); p.look("access")
        p.tab("work"); p.do("worktab", "limits"); p.token("limits", "hold", "on ice"); p.escape(); p.save("limits")
        page.evaluate("scrollTo(0, 0)"); p.look("restart")

    def test_the_restart(self):
        """The real broker leaves, this test starts it again like a service manager would. How many runs are left is made up."""
        said = {"ok": True, "possible": True, "saved": True, "going": False, "leaving": False, "runs": 4, "minutes": 40, "waiting": 2, "boot": "a"}
        for size, scheme in ((WIDE, "light"), (NARROW, "light"), (WIDE, "dark"), (NARROW, "dark")):
            with self.subTest(size=size, scheme=scheme), Site(BROKER_RESTART_BUTTON="on") as site:
                p = Page(self, site, size, path="#settings/work/limits", scheme=scheme).ready("setflip")
                page, bar, made, asked = p.page, p.page.locator(".note.slim"), dict(said), []

                def made_up(route):
                    if route.request.method == "POST":
                        asked.append(route.request.post_data_json["do"])
                        made["going"] = asked[-1] == "start"
                    route.fulfill(json=made)
                page.route("**/actions/setup-restart", made_up)
                p.token("limits", "hold", "on ice"); p.escape(); p.save("limits", "It counts after a restart"); page.evaluate("scrollTo(0, 0)")
                self.assertIn("4 runs are working, the longest can take 40 more minutes.", bar.inner_text())
                self.assertNotIn("lost", bar.inner_text())
                p.look("restart-waits")
                p.at("restart").focus(); page.keyboard.press("Enter"); p.at("nogo").wait_for()
                self.assertIn("4 runs are left, the longest can take 40 more minutes. New tickets wait in the queue.", bar.inner_text())
                page.wait_for_function("document.activeElement.dataset.a === 'nogo'")           # the keyboard stays at the button
                p.look("restart-going"); p.do("nogo"); p.at("restart").wait_for()
                # without a saved queue it asks first, and says what is lost
                made.update(saved=False); page.reload(); p.at("restart").wait_for()
                self.assertIn("the 2 waiting tickets are lost in a restart", bar.inner_text())
                p.do("restart"); page.locator(".askd").wait_for(); p.look("restart-loses"); self.assertEqual(asked, ["start", "cancel"])
                page.locator(".askd .btn", has_text="Restart and lose them").click(); p.at("nogo").wait_for(); self.assertEqual(asked[-1], "start")
                # without something that starts it again there is only the command
                made.update(possible=False, going=False, saved=True); page.reload(); page.get_by_text("sudo systemctl restart eph-broker").wait_for()
                self.assertEqual(p.at("restart").count(), 0); p.look("restart-command")
                page.unroute("**/actions/setup-restart"); page.reload(); p.at("restart").wait_for()
                self.assertIn("No run is working.", bar.inner_text()); p.do("restart")
                self.assertEqual(site.process.wait(20), 75)
                page.get_by_text("The broker restarts now").wait_for(); self.assertEqual(bar.locator(".cmd").count(), 0)
                # The minute counts from the first question without an answer. Once the page asks again it has seen that one.
                asks = lambda r: r.url.endswith("/actions/setup-restart")
                page.wait_for_event("requestfailed", asks, timeout=ANSWER); page.wait_for_event("request", asks)
                # a start that fails: after a minute the page shows the command, and it still sees the broker come back
                page.evaluate("() => { const now = Date.now; Date.now = () => now() + 61000; }")
                page.get_by_text("The broker is not back yet").wait_for()
                self.assertIn("sudo systemctl restart eph-broker", bar.inner_text()); p.look("restart-not-back")
                site.start()
                p.done("Restarted. All changes count now."); bar.wait_for(state="hidden"); p.close()

    def test_a_restart_that_leaves_at_once(self):
        """The broker can be gone right after the click, before the next question or even before its answer to the click."""
        said = {"ok": True, "possible": True, "saved": True, "going": False, "leaving": False, "runs": 0, "minutes": None, "waiting": 0, "boot": "a"}
        gone = lambda route: route.abort()
        with Site(BROKER_RESTART_BUTTON="on") as site:
            p = Page(self, site, path="#settings/work/limits").ready("setflip")
            page, bar, toast, now = p.page, p.page.locator(".note.slim"), p.page.locator(".toast.fr"), {}

            def made_up(route):
                if route.request.method == "POST":
                    now["asked"] += 1
                    now["ask"] = now["then"]
                    return now["post"](route)
                return now["ask"](route)
            page.route("**/actions/setup-restart", made_up)
            fine = lambda **more: lambda route: route.fulfill(json={**said, **more})
            now.update(ask=fine(), asked=0)
            p.token("limits", "hold", "on ice"); p.escape(); p.save("limits", "It counts after a restart"); p.at("restart").wait_for()
            for name, post in (("answered", fine(going=True)), ("no answer", gone), ("a proxy answers", lambda route: route.fulfill(status=502, body="Bad gateway"))):
                with self.subTest(name):
                    now.update(ask=fine(), then=gone, post=post, asked=0); page.reload(); p.at("restart").wait_for()
                    p.do("restart"); page.get_by_text("The broker restarts now").wait_for()
                    self.assertEqual((now["asked"], p.at("nogo").count()), (1, 0)); self.assertNotIn("did not work", toast.inner_text())
                    now["ask"] = fine(boot="b"); p.done("Restarted. All changes count now.")
            with self.subTest("the click got lost, the broker never left"):
                now.update(ask=fine(), then=fine(), post=gone); page.reload(); p.at("restart").wait_for()
                with page.expect_response(lambda r: r.url.endswith("setup-restart") and r.request.method == "GET"):
                    p.do("restart")
                p.at("restart").wait_for(); self.assertNotIn("Restarted", toast.inner_text())
            with self.subTest("a refusal"):
                now.update(then=fine(), post=lambda route: route.fulfill(status=409, json={"ok": False, "error": "the queue can't be saved now"}))
                p.do("restart"); p.done("That did not work: the queue can't be saved now."); p.at("restart").wait_for()
                self.assertNotIn("The broker restarts now", bar.inner_text())
            p.close()

    def test_looks_of_the_connections(self):
        for size, scheme in ((WIDE, "light"), (NARROW, "light"), (WIDE, "dark"), (NARROW, "dark")):
            with self.subTest(size=size, scheme=scheme), connected_site() as site:
                p = Page(self, site, size, path="#settings/links", scheme=scheme).ready()
                p.page.get_by_text("Connected", exact=True).first.wait_for()
                close = lambda: None if p.wide else p.do("close")
                p.do("setsel", "events"); p.do("test", "events"); p.page.get_by_text("The last one did not arrive").wait_for(timeout=40000)
                p.page.evaluate("scrollTo(0, 0)"); p.look("events"); close()
                p.do("setsel", "vikunja"); p.look("tickets", full=True); p.fill("links", "url", "https://tracker.example.com"); p.look("tickets-changed", full=True)
                self.assertEqual(p.value("links", "tmpl"), "https://tracker.example.com/tasks/{}"); p.do("setback", "links"); close()
                p.look("links", full=True)
                p.do("setsel", "github"); p.look("github", full=True)
                p.page.locator("#f-links-authors").click(); p.look("github-people"); p.escape(); p.do("combo", "links|bot"); p.look("github-ignore"); p.escape(); close()
                p.do("setsel", "gitlab"); p.look("gitlab-issues", full=True); close()
                p.do("setsel", "messages"); p.look("messages", full=True); p.do("setpick", "links|p"); p.look("messages-by"); p.escape()
                p.page.locator("#f-links-what").click(); p.look("messages-when"); p.escape(); close()
                p.do("setsel", "gitlab-code"); p.look("gitlab", full=True)
                # the first group is the one a short repo name means, so the order shows and can be changed
                chips = p.page.locator('[data-tk="links|groups"] .tk'); self.assertEqual(chips.all_inner_texts(), ["1\nhome", "2\nlab"])
                chips.nth(1).drag_to(chips.nth(0)); self.assertEqual(chips.all_inner_texts(), ["1\nlab", "2\nhome"]); p.escape(); p.do("setback", "links"); close()
                p.page.evaluate("scrollTo(0, 0)"); p.do("add", "conn"); p.look("add-connection"); p.do("addprov", "github"); p.look("add-github", full=True)
                p.close()

    def test_repos_survive_a_reload_and_a_restart(self):
        with Site() as site:
            p = Page(self, site).ready()
            garden, docs, shed, wall = (str(site.git / n) for n in ("garden-site", "house-docs", "tool-shed", "photo-wall"))
            p.page.get_by_text("home/house-docs").first.wait_for()
            first = site.saved()
            p.do("repokind", "repos|general"); p.token("repos", "aka", "beds"); p.choose("repos", "test", "pytest")
            p.choose("repos", "merge", "tests"); p.choose("repos", "pin", "opus"); p.choose("repos", "rpin", "haiku")
            p.save("repos")
            now = site.saved()
            self.assertEqual(now["GENERAL_REPO_ALLOWLIST"], docs)
            self.assertEqual(now["repo-aliases"]["home/garden-site"], {"aliases": ["garden", "plant site", "beds"]})
            self.assertIn(garden + "=pytest", now["CODE_REPO_RUNNERS"].split(","))
            self.assertEqual((now["AUTO_MERGE_REPOS"], now["CD_REPO_ALLOWLIST"]), ("home/house-docs,home/garden-site", ""))
            self.assertEqual(now["repo_model_pins"], {shed: "opus", garden: {"work": "opus", "review": "haiku"}})
            self.assertEqual({k: v for k, v in now.items() if first[k] != v}.keys(), {
                "GENERAL_REPO_ALLOWLIST", "repo-aliases", "CODE_REPO_RUNNERS", "AUTO_MERGE_REPOS", "CD_REPO_ALLOWLIST", "repo_model_pins"},
                "nothing else is written")
            # the rules for all repos, and one repo more
            p.do("setflip", "any|find"); p.choose("any", "home", ""); p.token("any", "deny", "home/diary"); p.token("any", "named", "lab/*")
            p.save("any")
            p.do("add"); p.do("addrepo", "home/photo-wall"); p.page.get_by_text("Tests found").wait_for()
            p.do("repokind", "add|issues"); p.do("setsave", "add"); p.done("added the repo photo-wall")
            now = site.saved()
            self.assertEqual((now["REPO_INFER_ENABLED"], now["GENERAL_REPO"], now["REPO_DENY"], now["REPO_TIER_B"]),
                             (False, "", "archive/*,home/diary", "lab/*"))
            self.assertIn(wall, now["CODE_REPO_ALLOWLIST"].split(":"))
            self.assertIn("gitlab:home/photo-wall=" + wall, now["ISSUE_REPO_MAP"].split(","))
            self.assertIn(wall + "=npm", now["CODE_REPO_RUNNERS"].split(","))
            for again in (p.again, site.restart):
                again()
                p.again(); p.ready(); p.page.get_by_text("home/photo-wall").first.wait_for()
                p.do("setsel", garden)
                side = p.page.locator("#set-side").inner_text()
                for words in ("beds", "pytest", "When the GitLab pipeline passes", "opus", "haiku"):
                    self.assertIn(words, side)
                self.assertEqual([p.on("repokind", "repos|" + k) for k in ("code", "general", "issues")], [True, False, True])
                self.assertFalse(p.on("setflip", "any|find"))
                self.assertIn("home/diary", p.text())
            # out again, and undo
            p.do("setsel", shed); p.do("repodrop", shed); p.page.locator(".askd .btn", has_text="Remove tool-shed").click(); p.done("removed the repo")
            self.assertNotIn(shed, json.dumps(site.saved()))
            p.do("undo"); p.done("Undone.")
            self.assertEqual(site.saved(), now)
            p.close()

    def test_limits_modules_and_display_survive(self):
        with Site() as site:
            p = Page(self, site, path="#settings/work/limits").ready("setflip")
            numbers = {"all": "3", "time": "7.5", "turns": "44", "ctime": "60", "cturns": "100", "first": "4", "warm": "50", "tries": "4",
                       "r1": "1", "r2": "3", "r3": "0"}
            for f, v in numbers.items():
                p.fill("limits", f, v)
            for f in ("order", "save", "again"):
                p.do("setflip", "limits|" + f)
            p.token("limits", "hold", "on ice")
            p.save("limits", "It counts after a restart")
            now = site.saved()
            self.assertEqual({k: now[k] for k in ("CONCURRENCY", "DISPATCH_PRIORITY", "constraints.wall_clock_s", "constraints.max_turns",
                                                  "constraints.wall_clock_by_capability", "windows", "hold_labels", "WORKER_TRY_LIMIT",
                                                  "API_OVERLOAD_RETRY_DELAYS_S", "WORKER_SAVE_COMMITS_ON_FAILURE",
                                                  "WORKER_AUTO_CONTINUE_ON_WALL_CLOCK", "WORKER_AUTO_SALVAGE_ON_WALL_CLOCK")},
                             {"CONCURRENCY": 3, "DISPATCH_PRIORITY": "fifo", "constraints.wall_clock_s": 450, "constraints.max_turns": 44,
                              "constraints.wall_clock_by_capability": {"inbox": 1800, "code": 3600}, "windows": {"initial": {"vikunja:task": 4},
                                                                                                  "receive": {"vikunja:task": 50}},
                              "hold_labels": ["blocked", "on ice"], "WORKER_TRY_LIMIT": 4, "API_OVERLOAD_RETRY_DELAYS_S": "60,180",
                              "WORKER_SAVE_COMMITS_ON_FAILURE": False, "WORKER_AUTO_CONTINUE_ON_WALL_CLOCK": True,
                              "WORKER_AUTO_SALVAGE_ON_WALL_CLOCK": True})
            p.page.get_by_text("1 change waits for a restart").wait_for()
            self.assertIn("Limits: labels that hold a ticket", p.text())
            p.tab("modules"); p.do("setsel", "usage"); p.fill("modules", "name", "Costs"); p.fill("modules", "streams", "12"); p.save("modules")
            p.do("setsel", "agents"); p.do("setflip", "modules|on"); p.save("modules")
            p.tab("display"); p.fill("display", "name", "Den"); p.do("rpx", "1"); p.do("rpadd")
            p.fill("display", "replies.2.b", "Later"); p.fill("display", "replies.2.t", "Do it later."); p.do("setflip", "display|think"); p.save("display")
            p.do("mark", "icon"); p.do("theme", "dark")
            now = site.saved()
            self.assertEqual((now["BROKER_MODULES"], now["BROKER_MODULE_USAGE_LABEL"], now["BROKER_MODULE_USAGE_MAX_STREAMS"], now["DASH_INSTANCE_NAME"]),
                             ("usage", "Costs", 12, "Den"))
            self.assertEqual([r["label"] for r in now["AGENTDIR_QUICK_REPLIES"]], ["Yes", "Explain", "Later"])
            for restarted in (False, True):
                if restarted:
                    site.restart()
                p.again()
                p.tab("work"); p.do("worktab", "limits")
                self.assertEqual({f: p.value("limits", f) for f in numbers}, numbers)
                self.assertEqual([p.on("setflip", "limits|" + f) for f in ("order", "save", "again")], [False, False, True])
                self.assertIn("on ice", p.text())
                self.assertEqual("wait for a restart" in p.text(), not restarted, "a restart takes the bar away")
                p.tab("modules")
                p.do("setsel", "usage"); self.assertEqual((p.value("modules", "name"), p.value("modules", "streams")), ("Costs", "12"))
                p.do("setsel", "agents"); self.assertFalse(p.on("setflip", "modules|on"))
                p.tab("display")
                self.assertEqual([p.value("display", f) for f in ("name", "replies.2.b", "replies.2.t")], ["Den", "Later", "Do it later."])
                self.assertFalse(p.on("setflip", "display|think"))
                self.assertEqual([p.at(*b).get_attribute("aria-pressed") for b in (("mark", "icon"), ("theme", "dark"))], ["true", "true"])
            self.assertIn("Costs", p.page.locator("nav.nav").inner_text())
            self.assertNotIn("Agents", p.page.locator("nav.nav").inner_text())
            # an empty field goes back to the default
            p.tab("work"); p.do("worktab", "limits"); p.fill("limits", "all", ""); p.fill("limits", "ctime", ""); p.save("limits")
            self.assertNotIn("CONCURRENCY", site.saved())
            self.assertEqual(p.value("limits", "all"), "5")
            p.close()

    def test_the_usual_runner_of_a_repo_in_the_seeds(self):
        with Site() as site:
            garden, docs, shed = (str(site.git / n) for n in ("garden-site", "house-docs", "tool-shed"))
            seeds = "%s=pytest,%s/=go,/srv/git/elsewhere=venv" % (garden, shed)
            start = site.settings(CODE_REPO_RUNNERS="%s=npm,%s=none" % (garden, docs))
            site.path.write_text(json.dumps({"version": 1, "settings": {**start, "CODE_REPO_RUNNER_SEEDS": seeds}}))
            site.restart()
            p = Page(self, site).ready()
            shown = lambda: p.at("setpick", "repos|test").inner_text()
            for folder, before in ((garden, "npm test"), (shed, "go test")):         # in both, and only in the seeds
                p.do("setsel", folder); self.assertEqual(shown(), before)
                p.choose("repos", "test", "")
                self.assertIn("This counts after a restart.", p.page.locator("#set-side").inner_text())
                p.save("repos", "It counts after a restart")
            now = site.saved()
            self.assertEqual((now["CODE_REPO_RUNNERS"], now["CODE_REPO_RUNNER_SEEDS"]), (docs + "=none", "/srv/git/elsewhere=venv"))
            for restarted in (False, True):
                if restarted:
                    site.restart()
                p.again(); p.ready()
                for folder in (garden, shed):
                    p.do("setsel", folder); self.assertEqual(shown(), "The usual one")
                self.assertEqual("Repos: how work is checked" in p.text(), not restarted, "the bar says what waits")
            p.close()
            # the last entry goes too, and another runner needs no change of the seeds
            site.path.write_text(json.dumps({"version": 1, "settings": {**start, "CODE_REPO_RUNNER_SEEDS": shed + "=go"}}))
            site.restart()
            p = Page(self, site).ready()
            p.do("setsel", shed); p.choose("repos", "test", "npm"); p.save("repos")
            self.assertEqual(site.saved()["CODE_REPO_RUNNER_SEEDS"], shed + "=go")
            p.choose("repos", "test", ""); p.save("repos"); site.restart(); p.again(); p.ready(); p.do("setsel", shed)
            self.assertEqual((shown(), site.saved()["CODE_REPO_RUNNER_SEEDS"]), ("The usual one", ""))
            p.close()
            # the service sets them: only its own repos are locked
            site.path.write_text(json.dumps({"version": 1, "settings": start}))
            site.env["CODE_REPO_RUNNER_SEEDS"] = "%s=pytest,%s=go" % (garden, shed)
            site.restart()
            p = Page(self, site).ready()
            for folder in (garden, shed):
                p.do("setsel", folder); self.assertTrue(p.at("setpick", "repos|test").is_disabled())
                field = p.page.locator('[data-fk="repos|test"]').inner_text()
                self.assertIn("The service on the host has an entry for this repo", field); self.assertIn("CODE_REPO_RUNNER_SEEDS", field)
            p.do("setsel", docs); p.choose("repos", "test", ""); p.save("repos")
            self.assertEqual(site.saved()["CODE_REPO_RUNNERS"], garden + "=npm")
            p.close()

    def test_numbers_with_a_separator(self):
        with Site() as site:
            p = Page(self, site, path="#settings/work/limits").ready("setflip")
            for f in ("all", "time", "r1"):
                before = site.path.read_text()
                for bad in ("1,00", "7,5", "1,000,00", "0,500", "1e3", "many"):
                    was = p.value("limits", f)
                    p.fill("limits", f, bad); p.do("setsave", "limits")
                    self.assertIn("This has to be a", p.page.locator('[data-fk="limits|%s"] .err' % f).inner_text(), (f, bad))
                    self.assertEqual(site.path.read_text(), before, "never saved")
                    p.fill("limits", f, was)
            for f, typed in (("all", "1,000"), ("time", "1,000"), ("turns", "1 000"), ("r1", "1,000"), ("first", "1,000")):
                p.fill("limits", f, typed)
            p.save("limits")
            now = site.saved()
            self.assertEqual([now[n] for n in ("CONCURRENCY", "constraints.wall_clock_s", "constraints.max_turns", "API_OVERLOAD_RETRY_DELAYS_S")],
                             [1000, 60000, 1000, "60000,300,600"])
            self.assertEqual(now["windows"]["initial"]["vikunja:task"], 1000)
            p.again(); p.ready("setflip")
            self.assertEqual([p.value("limits", f) for f in ("all", "time", "r1")], ["1000", "1000", "1000"])
            for bad in (".", "5.", ".8.1", "1.,000"):
                p.fill("limits", "time", bad); p.do("setsave", "limits")
                self.assertIn("This has to be a", p.page.locator('[data-fk="limits|time"] .err').inner_text(), bad)
            p.fill("limits", "time", ".8"); p.save("limits")          # the zero in front is not needed
            self.assertEqual((site.saved()["constraints.wall_clock_s"], p.value("limits", "time")), (48, "0.8"))
            p.tab("modules"); p.do("setsel", "usage"); p.fill("modules", "streams", "1,000"); p.save("modules")
            self.assertEqual(site.saved()["BROKER_MODULE_USAGE_MAX_STREAMS"], 1000)
            p.tab("all"); p.page.locator("#evq").fill("MAX_COMPLETED"); p.do("var", "MAX_COMPLETED")
            p.page.locator("#evi").fill("1,00"); p.do("varsave", "MAX_COMPLETED"); p.page.locator(".eve .err").wait_for()
            p.page.locator("#evi").fill("1,000"); p.do("varsave", "MAX_COMPLETED"); p.done("changed MAX_COMPLETED")
            self.assertEqual(site.saved()["MAX_COMPLETED"], 1000)
            p.close()

    def test_an_empty_waiting_time_shows_what_counts(self):
        with Site() as site:
            for more, want in (({}, ["3", "45"]), ({"INITIAL_WINDOWS": {"vikunja:task": 9}, "RECEIVE_WINDOWS": {"vikunja:task": 70}}, ["9", "70"])):
                site.path.write_text(json.dumps({"version": 1, "settings": site.settings(**more)}))
                site.restart()
                p = Page(self, site, path="#settings/work/limits").ready("setflip")
                self.assertEqual([p.page.locator("#f-limits-" + f).get_attribute("placeholder") for f in ("first", "warm")], want)
                self.assertIn("Normally %s." % want[0], p.text())
                p.close()

    def test_every_other_setting(self):
        with Site() as site:
            p = Page(self, site, path="#settings/all").ready("sec")
            find = lambda name: (p.page.locator("#evq").fill(name), p.do("var", name))
            find("CD_RETRY_MAX"); p.page.locator("#evi").fill("30"); p.page.keyboard.press("Enter"); p.done("Saved: changed CD_RETRY_MAX")
            find("REPO_INFER_SHADOW"); p.do("varflip", "REPO_INFER_SHADOW"); p.do("varsave", "REPO_INFER_SHADOW"); p.done("REPO_INFER_SHADOW")
            find("MODEL_BARE_LABELS"); p.page.locator("#evi").fill("sonnet"); p.do("varsave", "MODEL_BARE_LABELS"); p.done("MODEL_BARE_LABELS")
            find("model_denylist"); p.page.locator("#evi").fill("old-one, older-one"); p.do("varsave", "model_denylist"); p.done("model_denylist")
            find("deploy-paths"); p.page.locator("#evi").fill('{"a/b": '); p.do("varsave", "deploy-paths")
            p.page.get_by_text("This isn’t valid JSON yet.").wait_for()
            p.page.locator("#evi").fill('{"a/b": {"no_deploy_paths": ["docs/*"]}}'); p.do("varsave", "deploy-paths"); p.done("deploy-paths")
            find("<ROW>_GIT_IDENTITY_ENABLED"); p.page.locator("#evk").fill("general"); p.do("varflip", "<ROW>_GIT_IDENTITY_ENABLED")
            self.assertEqual(p.page.locator("#evi").get_attribute("aria-checked"), "false", "it starts from its default, on")
            p.do("varsave", "<ROW>_GIT_IDENTITY_ENABLED"); p.done("GENERAL_GIT_IDENTITY_ENABLED")
            find("TICK"); p.page.locator("#evi").fill("0"); p.refused("varsave", "TICK"); p.page.locator(".eve .err").wait_for()
            self.assertIn("more than 0", p.page.locator(".eve .err").inner_text())
            site.restart(); p.again(); p.ready("sec")
            want = {"CD_RETRY_MAX": 30, "REPO_INFER_SHADOW": not settings_table.find("REPO_INFER_SHADOW").default, "MODEL_BARE_LABELS": "sonnet",
                    "model_denylist": ["old-one", "older-one"], "deploy-paths": {"a/b": {"no_deploy_paths": ["docs/*"]}}, "GENERAL_GIT_IDENTITY_ENABLED": False}
            now = site.saved()
            self.assertEqual({k: now.get(k) for k in want}, want)
            for name, shown in (("CD_RETRY_MAX", "30"), ("model_denylist", "old-one, older-one"), ("GENERAL_GIT_IDENTITY_ENABLED", "off")):
                p.page.locator("#evq").fill(name)
                self.assertIn(shown, p.page.locator('[data-ev="%s"] .evv' % name).inner_text())
            find("CD_RETRY_MAX"); p.do("varback", "CD_RETRY_MAX"); p.done("back to its default")
            self.assertNotIn("CD_RETRY_MAX", site.saved())
            # a secret is only a name here, and what protects the host has no button
            p.do("allat"); p.pick("all"); p.page.locator("#evq").fill("GITLAB_PUSH_TOKEN_ENV")
            self.assertIn("GITLAB_PUSH_TOKEN is set", p.page.locator("#evl").inner_text())
            self.assertFalse(p.page.locator("#evl [data-a=var]").count())
            answers = p.page.evaluate("Promise.all(['', '-import', '-lists?lists=repos,secrets,account,hosts'].map(x => fetch('/actions/setup' + x).then(r => r.text())))")
            for word in (TOKEN, PUSH, access_page.base.PROXY["X-Broker-Proxy-Secret"]):
                self.assertNotIn(word, p.page.content() + "".join(answers))
            # what lives on another tab is changed there: the link lands on the field
            p.page.locator("#evq").fill("CONCURRENCY"); p.do("jump", "limits||all")
            p.page.wait_for_function("document.activeElement.id === 'f-limits-all'")
            self.assertEqual(p.page.evaluate("location.hash"), "#settings/work/limits")
            p.tab("all"); p.page.locator("#evq").fill("CD_MR_AUTHOR"); p.do("jump", "links|gitlab-code|author")
            p.page.wait_for_function("document.activeElement.dataset.v === 'links|author'")
            # a field of another way to send: that way is picked, and nothing is saved by the link
            p.tab("all"); p.page.locator("#evq").fill("NOTIFY_SMTP_HOST"); p.do("jump", "links|messages|host")
            p.page.wait_for_function("document.activeElement.id === 'f-links-host'")
            self.assertNotIn("NOTIFY_BACKEND", site.saved())
            p.close()

    def test_what_is_typed_stays_when_the_page_is_drawn_again(self):
        """The page draws itself again whenever it hears something new. Another width does that here, at a known moment."""
        with Site() as site:
            p, name = Page(self, site, path="#settings/all").ready("sec"), "<ROW>_GIT_IDENTITY_ENABLED"

            def drawn_again():
                for width in (1000, WIDE[0]):
                    p.page.evaluate("document.querySelector('#settings-page').firstElementChild.old = true")
                    p.page.set_viewport_size({"width": width, "height": WIDE[1]})
                    p.page.wait_for_function("!document.querySelector('#settings-page').firstElementChild.old")
            kind, switch = p.page.locator("#evk"), p.page.locator("#evi")
            p.page.locator("#evq").fill(name); p.do("var", name); p.do("varsave", name)
            p.page.get_by_text("Say which kind of work it is for.").wait_for()
            self.assertEqual(switch.get_attribute("aria-checked"), "true", "a mistake leaves the switch alone")
            kind.fill("general"); p.do("varflip", name); drawn_again()
            self.assertEqual((kind.input_value(), switch.get_attribute("aria-checked")), ("general", "false"))
            p.do("varsave", name); p.done("GENERAL_GIT_IDENTITY_ENABLED"); self.assertIs(site.saved()["GENERAL_GIT_IDENTITY_ENABLED"], False)
            p.do("var", name); self.assertEqual(kind.input_value(), "", "the next one starts empty")
            # a name that is not a chip yet
            p.tab("work"); p.do("worktab", "limits"); p.fill("limits", "hold", "on ic"); drawn_again()
            self.assertEqual(p.value("limits", "hold"), "on ic")
            p.close()

    def test_a_made_up_provider_needs_no_page_code(self):
        """Its form, its address, a test and a started run come from tests/made_up_tracker.py alone, and two of it live side by side."""
        with bugs_site() as site:
            p = Page(self, site, path="#settings/links").ready()
            p.do("add", "conn"); p.do("addprov", "bugs")
            sheet = p.page.locator("dialog.detail-sheet")
            for words in ("Whose issues start work", "The broker's account there", "Starts work on a label or a new bug", "Writes the result on the bug",
                          "It has no people", "Made up for the tests."):
                self.assertIn(words, sheet.inner_text())
            p.do("setsave", "add")
            self.assertIn("It needs an address", p.page.locator("dialog .err1").first.inner_text())
            url = "http://127.0.0.1:%d" % site.gitlab.server_port
            p.fill("add", "url", url); p.token("add", "authors", "kim")
            p.do("combo", "add|bot"); p.page.locator(".pop.fr:not(#sug) input").fill("bot"); p.page.keyboard.press("Enter")
            p.do("setsave", "add"); p.done("added the connection Bug tracker. It counts after a restart")
            self.assertEqual(site.saved()["trackers"], [{"name": "bugs", "kind": "bugs", "title": "Bug tracker", "url": url, "authors": ["kim"], "bot": "bot"}])
            # what is left to do, and which secrets it wants
            side = p.page.locator("#set-side").inner_text()
            for words in ("To finish", "TRACKER_BUGS_TOKEN is missing", "TRACKER_BUGS_WEBHOOK_SECRET is missing", "/tracker/bugs", "In the bug tracker under Hooks."):
                self.assertIn(words, side)
            p.do("test", "bugs"); p.page.get_by_text("Not yet: TRACKER_BUGS_TOKEN and TRACKER_BUGS_WEBHOOK_SECRET are missing on the host.").wait_for()
            # a second one of the same provider
            p.do("add", "conn"); p.do("addprov", "bugs"); self.assertEqual(p.value("add", "name"), "Bug tracker 2")
            p.fill("add", "name", "Bugs at work"); p.fill("add", "url", url); p.do("setsave", "add"); p.done("added the connection Bugs at work")
            self.assertIn("TRACKER_BUGS_AT_WORK_TOKEN is missing", p.page.locator("#set-side").inner_text())
            # the repo says which project is meant, with the words of the provider
            garden = str(site.git / "garden-site")
            p.do("setsel", "bugs"); p.do("jump", "repos|%s|from_bugs" % garden)
            p.page.wait_for_function("document.activeElement.id === 'f-repos-from_bugs'")
            p.token("repos", "from_bugs", "nonsense"); p.do("setsave", "repos")
            self.assertIn("is not a project there. Write it as team/project.", p.page.locator(".err1").last.inner_text())
            p.do("tkx", "repos|from_bugs|nonsense"); p.token("repos", "from_bugs", "team/app"); p.save("repos")
            self.assertIn("bugs:team/app=" + garden, site.saved()["ISSUE_REPO_MAP"].split(","))
            self.assertIn("gitlab:home/garden-site=" + garden, site.saved()["ISSUE_REPO_MAP"].split(","), "the others stay")
            site.env.update(TRACKER_BUGS_TOKEN=TOKEN, TRACKER_BUGS_WEBHOOK_SECRET="synthetic-bugs-secret")
            site.restart(); p.again(); p.tab("links"); p.do("setsel", "bugs")
            p.do("test", "bugs"); p.page.get_by_text("The bug tracker answers as eph-bot.").wait_for()
            self.assertNotIn(TOKEN, p.page.content())
            row = lambda name: p.page.locator('tr[data-v="%s"]' % name).inner_text()
            self.assertIn("Connected", row("bugs")); self.assertIn("Not finished", row("bugs-at-work"))
            # one signed delivery starts a run there, the same one is refused at the other address
            bug = json.dumps({"what": "opened", "project": "team/app", "number": 9301, "title": "Broken", "text": "Details", "who": "kim"}).encode()
            self.assertEqual(site.deliver("bugs", bug, "wrong"), 401)
            self.assertEqual(site.deliver("bugs-at-work", bug, "synthetic-bugs-secret"), 401)
            self.assertEqual(site.deliver("bugs", bug, "synthetic-bugs-secret"), 200)
            for _ in range(60):
                p.again(); p.at("setsel", "bugs").first.wait_for()
                if "Last bug" in row("bugs"):
                    break
                time.sleep(0.5)
            self.assertIn("Last bug just now", row("bugs"))
            self.assertIn("bugs:team/app#9301", site.log(), "it went into the queue")
            # out again: an added one is gone from the list, with what the repos say about it
            p.do("setsel", "bugs"); p.do("linkdrop", "bugs"); p.page.locator(".askd .btn", has_text="Remove it").click(); p.done("removed the connection Bug tracker")
            self.assertEqual([e["name"] for e in site.saved()["trackers"]], ["bugs-at-work"])
            self.assertNotIn("bugs:", site.saved()["ISSUE_REPO_MAP"])
            p.close()

    def test_connections_survive_a_reload_and_a_restart(self):
        with Site(GITHUB_TOKEN="synthetic-github", GITHUB_WEBHOOK_SECRET="synthetic-github-hook") as site:
            first = site.saved()
            p = Page(self, site, path="#settings/links").ready()
            # whose issues start work, on the connection from before the list
            p.do("setsel", "github"); p.token("links", "authors", "kim"); p.token("links", "authors", "robin"); p.do("combo", "links|bot")
            p.page.locator(".pop.fr:not(#sug) input").fill("robo"); p.page.locator(".pop.fr:not(#sug)").get_by_text("Use “robo”").click()
            p.save("links")
            now = site.saved()
            self.assertEqual((now["trackers"], now["GITHUB_BOT_LOGIN"]), ([{"name": "github", "kind": "github", "authors": ["kim", "robin"]}], "robo"))
            self.assertEqual({k for k in now if now[k] != first.get(k)}, {"trackers", "GITHUB_BOT_LOGIN"}, "nothing else is written")
            # a title is only for this page, so nothing waits because of it
            p.do("setsel", "gitlab"); p.fill("links", "name", "Issues at home"); p.save("links")
            self.assertIn("Issues at home", p.page.locator('tr[data-v="gitlab"]').inner_text())
            # messages: another way, its fields, and which ones
            p.do("setsel", "messages"); self.assertIn("Only in the log", p.page.locator('tr[data-v="messages"]').inner_text())
            p.do("setpick", "links|p"); chat = p.page.locator('.pop.fr [data-opt="zbus"]')
            self.assertTrue(chat.is_disabled(), "no chat program on this host"); self.assertIn("None is set up on the host", chat.inner_text())
            p.pick("email"); p.do("setsave", "links"); self.assertEqual(p.page.locator(".err1").count(), 3)
            p.fill("links", "to", "kim@example.com"); p.fill("links", "host", "https://smtp.example.com"); p.fill("links", "from", "broker@example.com")
            p.do("setsave", "links"); self.assertIn("Only the name of the server", p.page.locator(".err1").inner_text())
            p.fill("links", "host", "smtp.example.com"); p.do("tkx", "links|what|failed"); p.do("setflip", "links|tls"); p.save("links")
            now = site.saved()
            self.assertEqual({k: now.get(k) for k in ("NOTIFY_BACKEND", "OPS_HANDLE", "NOTIFY_SMTP_HOST", "NOTIFY_EMAIL_FROM", "NOTIFY_SMTP_STARTTLS", "NOTIFY_WHAT")},
                             {"NOTIFY_BACKEND": "email", "OPS_HANDLE": "kim@example.com", "NOTIFY_SMTP_HOST": "smtp.example.com", "NOTIFY_EMAIL_FROM": "broker@example.com",
                              "NOTIFY_SMTP_STARTTLS": False, "NOTIFY_WHAT": "answer,merge"})
            p.do("tkx", "links|what|answer"); p.do("tkx", "links|what|merge"); p.save("links")
            self.assertEqual(site.saved()["NOTIFY_WHAT"], "none", "an empty list means nothing, not the default")
            p.do("setsel", "events"); p.fill("links", "url", "http://hooks.example.com"); p.do("setsave", "links")
            self.assertIn("has to start with https://.", p.page.locator(".err1").inner_text())
            p.fill("links", "url", "https://hooks.example.com/broker"); p.page.locator("#f-links-which").click(); p.page.locator("#sug").get_by_text("Run ended").click(); p.save("links")
            self.assertEqual(site.saved()["EVENTS_WEBHOOK_KINDS"], "run.finished")
            # the ticket link follows the address until somebody writes their own
            p.do("add", "conn"); p.do("addprov", "vikunja"); p.fill("add", "url", "https://tickets.example.com"); self.assertEqual(p.value("add", "tmpl"), "https://tickets.example.com/tasks/{}")
            p.do("setsave", "add"); p.done("added the connection Vikunja")
            self.assertEqual(site.saved()["TICKET_URL_TEMPLATE"], "https://tickets.example.com/tasks/{}")
            for again in (p.again, site.restart):
                again(); p.again(); p.ready()
                p.do("setsel", "github"); self.assertIn("kim", p.page.locator("#set-side .tks").inner_text())
                p.do("setsel", "gitlab"); self.assertEqual(p.value("links", "name"), "Issues at home")
                p.do("setsel", "messages"); self.assertEqual(p.value("links", "host"), "smtp.example.com")
                self.assertFalse(p.page.locator('[data-tk="links|what"] .tk').count()); self.assertFalse(p.on("setflip", "links|tls"))
                p.do("setsel", "vikunja"); self.assertEqual(p.value("links", "url"), "https://tickets.example.com")
            # one from before the list is turned off, and can come back
            p.do("setsel", "github"); p.do("linkdrop", "github"); p.page.locator(".askd .btn", has_text="Remove it").click(); p.done("removed the connection GitHub issues")
            self.assertTrue(next(e for e in site.saved()["trackers"] if e["name"] == "github")["off"])
            self.assertFalse(p.at("setsel", "github").count())
            p.do("undo"); p.done("Undone."); p.at("setsel", "github").first.wait_for()
            p.close()

    def test_connections_with_the_keyboard(self):
        with Site() as site:
            p = Page(self, site, path="#settings/links").ready()
            key = p.page.keyboard.press
            focus = lambda: p.page.evaluate("document.activeElement.id || document.activeElement.dataset.a + '|' + document.activeElement.dataset.v")
            p.at("add", "conn").focus(); key("Enter"); p.at("addprov", "github").focus(); key("Enter")
            self.assertEqual(focus(), "f-add-name"); p.page.locator("#f-add-authors").focus(); p.page.keyboard.type("kim"); key("Enter"); self.assertEqual(focus(), "f-add-authors")
            key("Escape"); p.at("combo", "add|bot").focus(); key("Enter"); p.page.keyboard.type("robo"); key("ArrowDown"); key("Enter")
            self.assertEqual(focus(), "combo|add|bot"); self.assertIn("robo", p.at("combo", "add|bot").inner_text())
            key("Escape"); p.page.locator(".askd .btn", has_text="Drop it").click()
            p.page.wait_for_function("!document.querySelector('dialog.detail-sheet').open"); p.page.wait_for_function("document.activeElement.dataset.v === 'conn'")
            for name in ("gitlab", "gitlab-code", "messages", "events"):
                p.do("setsel", name)
                nameless = p.page.evaluate("""() => [...document.querySelectorAll('#settings-page :is(input,textarea,button,[role=switch],[role=checkbox])')]
                    .filter(e => !(e.getAttribute('aria-label') || e.labels?.length || e.innerText.trim())).map(e => e.outerHTML.slice(0, 90))""")
                self.assertEqual(nameless, [], name)
            p.close()

    def test_drafts_mistakes_and_two_people(self):
        for size in (WIDE, NARROW):
            with self.subTest(size=size), Site() as site:
                p = Page(self, site, size, path="#settings/work/limits").ready("setflip")
                ask = p.page.locator(".askd")
                box = p.fill("limits", "all", "many"); box.press("Tab")
                self.assertEqual(p.page.locator('[data-fk="limits|all"] .err').inner_text(), "This has to be a whole number.")
                self.assertEqual(box.get_attribute("aria-invalid"), "true")
                p.do("setsave", "limits"); self.assertEqual(p.page.evaluate("document.activeElement.id"), "f-limits-all")
                p.fill("limits", "all", "4"); self.assertEqual(p.page.locator(".err1").count(), 0)
                # leaving asks once, a reload of the data keeps what is typed
                p.page.evaluate("location.hash = '#settings/display'"); ask.wait_for()
                ask.locator(".btn", has_text="Keep editing").click(); self.assertEqual(p.value("limits", "all"), "4")
                p.page.evaluate("location.hash = '#now'"); p.page.evaluate("location.hash = '#settings/work/limits'")
                self.assertEqual(p.value("limits", "all"), "4", "a look at another view drops nothing")
                other = site.saved(); other["MAX_COMPLETED"] = 9
                site.path.write_text(json.dumps({"version": 1, "settings": other}))
                p.do("setsave", "limits"); p.done("Somebody changed the file in the meantime"); p.fill("limits", "turns", "40")
                second = Page(self, site, path="#settings/work/limits").ready("setflip")
                second.fill("limits", "turns", "30"); second.save("limits"); second.close()
                p.do("setsave", "limits"); p.done("kim saved in the meantime")
                self.assertEqual((p.value("limits", "all"), p.value("limits", "turns")), ("4", "40"), "the changes are still there")
                p.save("limits")
                now = site.saved()
                self.assertEqual((now["CONCURRENCY"], now["constraints.max_turns"], now["MAX_COMPLETED"]), (4, 40, 9))
                p.fill("limits", "all", "6"); p.page.evaluate("location.hash = '#settings/repos'"); ask.wait_for()
                ask.locator(".btn", has_text="Save").click(); p.done(); p.ready()
                self.assertEqual(site.saved()["CONCURRENCY"], 6)
                # what only the broker knows comes back to its field too
                p.do("setsel", str(site.git / "house-docs")); p.token("repos", "aka", "garden")
                p.do("setsave", "repos")
                self.assertIn("garden-site already has that name.", p.page.locator(".err1").last.inner_text())
                p.close()

    def test_keyboard_and_names_for_a_screen_reader(self):
        with Site() as site:
            p = Page(self, site).ready()
            key = p.page.keyboard.press
            focus = lambda: p.page.evaluate("document.activeElement.id || document.activeElement.dataset.a + '|' + document.activeElement.dataset.v")
            p.page.locator("#tab-settings-repos").focus(); key("ArrowRight")
            p.page.wait_for_function("location.hash === '#settings/work' && document.activeElement.id === 'tab-settings-work'")
            key("End"); p.page.wait_for_function("document.activeElement.id === 'tab-settings-all'")
            key("Home"); p.page.wait_for_function("document.activeElement.id === 'tab-settings-repos'")
            p.at("setpick", "repos|merge").focus(); key("Enter"); key("ArrowDown"); key("Enter")
            self.assertEqual(focus(), "setpick|repos|merge", "the focus is back on its button")
            box = p.page.locator("#f-repos-aka"); box.focus(); p.page.keyboard.type("beds"); key("Enter")
            self.assertEqual(focus(), "f-repos-aka"); key("Backspace"); key("Escape")
            self.assertNotIn("beds", p.page.locator("#set-side").inner_text())
            p.do("setback", "repos"); p.do("add"); p.page.locator("#rq").wait_for(); key("Escape")
            p.page.wait_for_function("!document.querySelector('.askd').open && !document.querySelector('dialog.detail-sheet').open")
            for tab in ("repos", "work", "work/limits", "links", "modules", "display", "all"):
                p.page.evaluate("t => { location.hash = '#settings/' + t; }", tab)
                if p.page.locator(".askd .btn", has_text="Drop them").is_visible():
                    p.page.locator(".askd .btn", has_text="Drop them").click()
                p.page.wait_for_function("t => document.querySelector('#tab-settings-' + t).getAttribute('aria-selected') === 'true'", arg=tab.partition("/")[0])
                nameless = p.page.evaluate("""() => [...document.querySelectorAll('#settings-page :is(input,textarea,button,[role=switch],[role=checkbox])')]
                    .filter(e => !(e.getAttribute('aria-label') || e.labels?.length || e.innerText.trim())).map(e => e.outerHTML.slice(0, 90))""")
                self.assertEqual(nameless, [], tab)
                self.assertEqual(p.page.evaluate("document.querySelectorAll('#settings-page select').length"), 0)
            p.close()

    def test_the_first_start(self):
        for size, scheme in ((WIDE, "light"), (NARROW, "light"), (WIDE, "dark"), (NARROW, "dark")):
            with self.subTest(size=size, scheme=scheme), Site({}) as site:
                p = Page(self, site, size, scheme=scheme).ready("goadd")
                p.look("first", full=True)
                self.assertIn("Four steps to the first run", p.text())
                p.do("jump", "links|gitlab-code|url"); p.fill("links", "url", "https://gitlab.example.com/"); p.save("links")
                if not p.wide:
                    p.do("close")
                self.assertEqual(site.saved(), {"GITLAB_WEB_URL": "https://gitlab.example.com"})
                p.tab("repos"); p.do("add"); p.page.locator("#rq").fill(str(site.git / "tool-shed")); p.do("addfolder")
                p.page.get_by_text("Tests found").wait_for(); p.do("setsave", "add"); p.done("added the repo tool-shed")
                self.assertEqual((site.saved()["CODE_REPO_ALLOWLIST"], site.saved()["CODE_REPO_RUNNERS"]),
                                 (str(site.git / "tool-shed"), str(site.git / "tool-shed") + "=repo-test"))
                p.close()

    def test_settings_in_old_files(self):
        older = {"site.conf": "CONCURRENCY=7\nMAX_COMPLETED=50\nWORKER_SANDBOX=off\nDASH_INSTANCE_NAME=Prototype\n",
                 "broker.json": json.dumps({"settings": {"CONCURRENCY": 4}, "hold_labels": ["blocked"]}),
                 "routing-overrides.json": '{"row_concurrency": {"code": 1}}'}
        for size, scheme in ((WIDE, "light"), (NARROW, "light"), (WIDE, "dark"), (NARROW, "dark")):
            with self.subTest(size=size, scheme=scheme), Site(None, older) as site:
                p = Page(self, site, size, scheme=scheme).ready("move")
                p.look("old", full=True)
                self.assertFalse(site.path.exists(), "a look at the page writes nothing")
                rows = lambda: p.page.locator("#settings-page :is(.subtabs, .setm):visible").count()
                for link, there in (("Kinds of work", "#s-rows"), ("Access", "#settings-access"), ("Display", "#settings-page [data-a=mark]")):
                    self.assertEqual(rows(), 0, "the card stands alone")
                    p.page.locator(".fst .hint a", has_text=link).click()
                    p.page.locator(there).first.wait_for()
                    self.assertEqual((rows(), p.page.locator("#settings-page .fst").count()), (1, 0), link)
                    self.assertTrue(p.page.evaluate("document.activeElement.matches('.subtabs a, .setm .dd')"), "the focus comes along")
                    if p.wide:
                        p.page.locator("#tab-settings-modules").click()
                    else:
                        p.do("settabs"); p.pick("modules")
                    p.at("move").wait_for()
                for tab in ("repos", "work/limits", "all"):
                    p.page.evaluate("t => { location.hash = '#settings/' + t; }", tab); p.at("move").wait_for()
                    self.assertEqual(rows(), 0, tab)
                p.do("stays"); p.page.locator(".askd").wait_for(); p.look("old-stays"); p.page.locator(".askd .btn").click()
                p.do("move"); p.done("this page and settings.json are the same thing")
                now = site.saved()
                self.assertEqual((now["CONCURRENCY"], now["hold_labels"], now["row_concurrency"]), (4, ["blocked"], {"code": 1}), "today's value moves")
                self.assertEqual({n: (site.config / n).read_text() for n in older}, older, "the old files stay as they are")
                p.tab("work"); p.do("worktab", "limits"); self.assertEqual(p.value("limits", "all"), "4")
                p.close()

    def test_old_files_link_only_where_the_role_may_go(self):
        rules = {"version": 1, "roles": [{"id": "setter", "name": "Setter", "may": ["agents.see", "work.see", "broker.setup"]}],
                 "rules": [{"group": "broker-admins", "role": "setter"}, {"person": "somebody", "role": "admin"}]}
        with Site(None, {"site.conf": "CONCURRENCY=7\n", "access.json": json.dumps(rules)}, BROKER_ACCESS_ADMIN="person:somebody") as site:
            p = Page(self, site).ready("move")
            self.assertEqual(p.page.locator(".fst .hint").inner_text(), "Display works without this step.")
            p.close()

    def test_without_the_right_for_it(self):
        with Site(BROKER_ACCESS_ADMIN="person:somebody") as site:
            p = Page(self, site, path="#settings/work")
            p.page.locator("#s-rows tr").first.wait_for()
            self.assertEqual(p.page.locator(".subtabs [role=tab]:visible").all_inner_texts()[:3], ["Work", "Modules", "Display"])
            self.assertIn("broker.setup", p.text())
            p.tab("display"); p.do("mark", "none"); self.assertEqual(p.page.evaluate("localStorage.getItem('agentdir.channelMark')"), "none")
            self.assertFalse(p.page.locator("[data-a=setsave]").count())
            p.tab("modules"); p.do("setsel", "agents"); p.at("reload", "agents").wait_for()
            p.close()

    def test_looks_of_the_kinds(self):
        for size, scheme in ((WIDE, "light"), (NARROW, "light"), (WIDE, "dark"), (NARROW, "dark")):
            with self.subTest(size=size, scheme=scheme), Site(None, **TICKETS) as site:
                garden, docs, shed = (str(site.git / n) for n in ("garden-site", "house-docs", "tool-shed"))
                site.path.write_text(json.dumps({"version": 1, "settings": site.settings(
                    CODE_REPO_ALLOWLIST=site.at("garden-site", "tool-shed", "house-docs"), ISSUE_AUTHOR_ALLOWLIST="kim,robin", MR_NOTE_AUTHOR_ALLOWLIST="kim",
                    MR_REVIEW_FULL_PATHS=".github/*,deploy/*", MR_REVIEW_STANDARD_MODEL="sonnet",
                    routes=[{"id": "docs", "match": {"label": "eph:docs"}, "prompt": "docs/writer", "capability": "code", "repos": [docs]},
                            {"id": "research", "match": {"label": "eph:research"}, "prompt": "research/read-only", "capability": "read", "repos": []}],
                    rows={"code": {"repos": [garden, shed], "model": "sonnet"}, "code/ui": {"repos": [garden]}, "code/issue": {"model": "opus"},
                          "mr-review": {"wall_clock_s": 1200}, "docs": {"name": "Docs writer", "about": "Keeps the handbook up to date", "model": "sonnet"},
                          "research": {"name": "Research", "about": "Looks things up and answers in a comment", "model": "opus", "wall_clock_s": 2700}},
                    row_concurrency={"code": 3, "code/ui": 1, "general": 2, "mr-review": 2, "code/issue": 1, "docs": 1})}))
                site.prompts(PROMPTS); site.restart()
                p = Page(self, site, size, scheme=scheme, path="#settings/work").ready()
                close = lambda: None if p.wide else p.do("close")
                p.page.wait_for_function("!document.querySelector('#settings-page').innerText.includes('…')")
                p.look("work", full=True)
                p.do("setsel", "code"); p.look("work-code", full=True); p.do("kindrepo", "code"); p.look("work-add-repo"); p.escape(); close()
                p.do("setsel", "mr-review"); p.look("work-review", full=True); close()
                p.do("setsel", "code/issue"); p.look("work-issues", full=True); close()
                p.do("setsel", "docs"); p.do("combo", "work|label"); p.page.locator(".pop input").fill("docs"); p.look("work-label"); p.escape()
                p.do("setpick", "work|prompt"); p.look("work-instructions"); p.escape(); p.do("setpick", "work|model"); p.look("work-model"); p.escape(); close()
                p.do("setsel", "research"); p.fill("work", "name", ""); p.page.locator("#f-work-about").last.click()
                p.do("setsel", "code") if p.wide else p.do("close")
                p.page.locator(".askd").wait_for(); p.look("work-ask"); p.page.locator(".askd .btn", has_text="Keep").click()
                p.do("setsave", "work"); p.look("work-mistake"); p.do("setback", "work"); close()
                p.do("add", "kind"); p.fill("add", "name", "Weekly report"); p.page.locator("#f-add-about").click(); p.look("work-new", full=True)
                p.do("setpick", "add|may"); p.look("work-may"); p.escape()
                p.choose("add", "prompt", "research/read-only"); p.do("setsave", "add"); p.done("made the kind of work Weekly report")
                if not p.wide:
                    p.page.evaluate("document.querySelector('.toast.fr').hidden = true; scrollTo(0, 9999)"); p.do("setsel", "weekly-report")
                p.look("work-made"); p.do("read"); p.page.locator(".askd pre").wait_for(); p.look("work-read"); p.page.locator(".askd .btn").click(); close()
                p.tab("repos"); p.do("setsel", garden); p.look("work-repo", full=True); close()
                p.do("setsel", docs); p.look("work-repo-comments", full=True)
                p.close()

    def test_the_kinds_of_work_survive(self):
        with Site(**TICKETS) as site:
            garden, docs, shed = (str(site.git / n) for n in ("garden-site", "house-docs", "tool-shed"))
            for old in ("#settings/workers", "#settings/groups"):
                p = Page(self, site, path=old).ready()
                self.assertEqual(p.page.locator("#tab-settings-work").get_attribute("aria-selected"), "true")
                self.assertFalse(p.page.locator("#s-rows").is_visible(), "one place for each setting")
                p.close()
            first = site.saved()
            p = Page(self, site, path="#settings/work").ready()
            for words in ("Code changes with a browser", "No browser is set up on the host", "Nobody may start it, so it is off", "Depends on the change"):
                self.assertIn(words, p.text())
            # a kind that comes with the broker
            p.do("setsel", "general")
            p.fill("work", "name", "Everything else"); p.fill("work", "about", "What is no code change"); p.do("setflip", "work|go")
            p.choose("work", "model", "opus"); p.do("setflip", "work|ask")
            for f, v in (("cap", "2"), ("time", "7.5"), ("turns", "60")):
                p.fill("work", f, v)
            p.do("combo", "work|git"); p.page.locator(".pop input").fill("eph-helper"); p.page.locator(".pop .mk").click()
            p.save("work", "changed General. It counts after a restart")
            now = site.saved()
            self.assertEqual(now["rows"], {"general": {"name": "Everything else", "about": "What is no code change", "paused": True,
                                                       "wall_clock_s": 450, "max_turns": 60, "model_pin": "opus"}})
            self.assertEqual((now["row_concurrency"], now["GENERAL_GIT_NAME"]), ({"general": 2}, "eph-helper"))
            self.assertEqual({k for k in now if now[k] != first.get(k)}, {"rows", "row_concurrency", "GENERAL_GIT_NAME"}, "nothing else is written")
            self.assertIn("Paused", p.text())
            # what starts it, and the reviews
            p.do("setsel", "code"); p.do("combo", "work|label"); p.pick("eph:docs"); p.save("work", "It counts after a restart")
            p.do("setsel", "mr-review"); p.fill("work", "smallMax", "500"); p.do("setsave", "work")
            self.assertEqual(p.page.locator(".err1").first.inner_text(), "Small has to stay under big.")
            p.fill("work", "smallMax", "30"); p.choose("work", "normal", "sonnet"); p.token("work", "care", "deploy/*"); p.save("work")
            now = site.saved()
            self.assertEqual([now[n] for n in ("CODE_ROW_LABEL", "MR_REVIEW_QUICK_MAX_DIFF_LINES", "MR_REVIEW_STANDARD_MODEL", "MR_REVIEW_FULL_PATHS")],
                             ["eph:docs", 30, "sonnet", "deploy/*"])
            for restarted in (False, True):
                if restarted:
                    site.restart()
                p.again(); p.ready(); p.do("setsel", "general")
                self.assertEqual([p.value("work", f) for f in ("name", "about", "cap", "time", "turns")],
                                 ["Everything else", "What is no code change", "2", "7.5", "60"])
                self.assertEqual((p.on("setflip", "work|go"), p.on("setflip", "work|ask")), (False, False))
                self.assertIn("eph-helper", p.at("combo", "work|git").inner_text())
                self.assertEqual("wait for a restart" in p.text(), not restarted)
            # back to what the broker comes with
            for f, v in (("name", "General"), ("about", ""), ("cap", ""), ("time", ""), ("turns", "")):
                p.fill("work", f, v)
            p.do("setflip", "work|go"); p.choose("work", "model", ""); p.do("setflip", "work|ask"); p.save("work")
            self.assertEqual((site.saved()["rows"], site.saved()["row_concurrency"]), ({}, {}))
            # a repo less for a kind that comes with the broker is a list of its own, the shared one stays
            p.do("jump", "repos|%s|kinds" % docs); p.do("setsel", shed); p.do("repokind", "repos|code/ui"); p.save("repos")
            now = site.saved()
            self.assertEqual((now["rows"], now["CODE_REPO_ALLOWLIST"]), ({"code/ui": {"repos": [garden]}}, first["CODE_REPO_ALLOWLIST"]))
            p.do("repokind", "repos|code/ui"); p.save("repos"); self.assertEqual(site.saved()["rows"], {})
            p.close()

    def test_new_instructions_wait_for_a_signature(self):
        """Text that nobody signed never reaches a worker: written on the page, after a restart, changed by hand, and changed on
        the page. Everything else works on, and a signature on the host is enough."""
        told = lambda n, label: {"title": "Ticket %d" % n, "labels": [label], "text": "Do it."}
        tickets = {str(n): told(n, "eph:weekly-report") for n in range(9001, 9010)}
        tickets["9050"] = told(9050, "eph:research")
        with working_site(tickets) as site:
            site.path.write_text(json.dumps({"version": 1, "settings": site.settings(windows={"initial": {"vikunja:task": 0}, "receive": {"vikunja:task": 0}}, routes=[
                {"id": "research", "match": {"label": "eph:research"}, "prompt": "research/read-only", "capability": "read", "repos": []}])}))
            site.prompts(PROMPTS); site.restart()
            p = Page(self, site, path="#settings/work").ready()
            p.page.wait_for_function("!document.querySelector('#settings-page').innerText.includes('…')")
            p.do("add", "kind"); p.fill("add", "name", "Weekly report"); p.choose("add", "prompt", "new")
            self.assertIn("after a restart, once you signed its instructions", p.page.locator("dialog.fr[open]").inner_text())
            p.do("setsave", "add"); self.assertIn("Write what the worker should do.", p.page.locator(".err1").all_inner_texts())
            p.fill("add", "text", "Quote the word MARMALADE.\u202e and hide"); p.do("setsave", "add")
            p.page.get_by_text("nobody can see (U+202E)").wait_for()
            self.assertFalse((site.config / "instructions").exists() and list((site.config / "instructions/yours").iterdir()), "nothing is left behind")
            p.fill("add", "text", "Quote the word MARMALADE."); p.save("add", "It waits for your signature")
            text = site.config / "instructions/yours/weekly-report.md"
            self.assertIn("## Your instructions\n\nQuote the word MARMALADE.\n\n## Hard constraints", text.read_text())
            self.assertEqual(site.saved()["routes"][-1]["prompt"], "yours/weekly-report")
            for word in ("Waits for your signature", "Not in use yet, its instructions need your signature", "sign yours/weekly-report"):
                self.assertIn(word, p.text())
            self.assertFalse((site.root / "approved-own-prompts.json").exists(), "a page can't sign")
            p.do("signed"); p.done("Not signed yet")
            # the broker starts with it, that kind waits and the others work
            site.restart(); site.event(9001); site.event(9050)
            self.assertTrue(until(lambda: site.started()), site.log())
            self.assertTrue(until(lambda: "ROW-UNSIGNED key=vikunja:task:9001" in (site.root / "broker.log").read_text()), site.log())
            self.assertTrue(site.idle(), site.log()); site.restart(); time.sleep(3)
            self.assertEqual(["You look things up" in s for s in site.started()], [True], "only the one that is signed")
            # no is no, and yes starts the ticket that waited, without a restart
            self.assertEqual(site.sign("yours/weekly-report", "no")[0], 1)
            code, seen = site.sign("yours/weekly-report"); self.assertEqual(code, 0, seen); self.assertIn("MARMALADE", seen)
            self.assertTrue(until(lambda: len(site.started()) == 2), site.log()); self.assertIn("MARMALADE", site.started()[1])
            p.again(); p.ready(); p.do("setsel", "weekly-report"); p.page.locator("#set-side").get_by_text("Signed", exact=True).wait_for()
            # changed by hand after it was signed
            good = text.read_text(); text.write_text(good.replace("MARMALADE", "RHUBARB"))
            site.event(9002); time.sleep(3); self.assertEqual(len(site.started()), 2)
            p.again(); p.ready(); p.do("setsel", "weekly-report"); p.page.get_by_text("Its instructions changed after you signed them").wait_for()
            text.write_text(good); self.assertTrue(until(lambda: len(site.started()) == 3), site.log())
            # changed on the page: it says so first, and waits from the save on, though the old text is signed
            p.again(); p.ready(); p.do("setsel", "weekly-report"); p.choose("work", "prompt", "new")
            self.assertEqual(p.value("work", "text"), "Quote the word MARMALADE.", "one starts from what is there")
            p.fill("work", "text", "Quote the word QUINCE."); self.assertIn("From this save on it waits", p.text())
            p.save("work", "It waits for your signature"); self.assertEqual(text.read_text(), good, "what is signed is never written over")
            self.assertEqual(site.saved()["routes"][-1]["prompt"], "yours/weekly-report-2")
            site.event(9003); time.sleep(3); self.assertEqual(len(site.started()), 3)
            self.assertTrue(site.idle(), site.log()); site.restart(); time.sleep(3); self.assertEqual(len(site.started()), 3, "a restart signs nothing")
            # undo goes back to the text that is signed
            p.again(); p.ready(); before = p.page.evaluate("async () => (await (await fetch('/actions/setup')).json()).revision")
            answer = p.page.evaluate("""async (r) => (await fetch('/actions/setup-undo', {method: 'POST', body: JSON.stringify({revision: r}),
              headers: {'Content-Type': 'application/json', 'X-Broker-Action': '1'}})).status""", before)
            self.assertEqual(answer, 200); site.restart(); self.assertTrue(until(lambda: len(site.started()) == 4), site.log())
            self.assertIn("MARMALADE", site.started()[3]); self.assertFalse([s for s in site.started() if "QUINCE" in s or "RHUBARB" in s])
            p.close()

    def test_looks_of_new_instructions(self):
        """The pictures of the mockup: a new kind of work with instructions of its own, how it waits, and the text to read."""
        for size, scheme in ((WIDE, "light"), (NARROW, "light"), (WIDE, "dark"), (NARROW, "dark")):
            with self.subTest(size=size, scheme=scheme), Site() as site:
                site.prompts(PROMPTS); site.restart()
                p = Page(self, site, size, path="#settings/work", scheme=scheme).ready()
                p.page.wait_for_function("!document.querySelector('#settings-page').innerText.includes('…')")
                p.do("add", "kind"); p.fill("add", "name", "Weekly report"); p.do("setpick", "add|prompt"); p.look("new-kind-picker")
                p.pick("new"); p.fill("add", "text", "Write a short report of the week."); p.look("new-kind", full=True)
                p.save("add", "It waits for your signature")
                if not p.wide: p.do("setsel", "weekly-report")
                p.page.get_by_text("Not in use yet, its instructions need your signature").wait_for()
                command = p.page.locator(".cmd code", has_text="sign yours/").locator("visible=true").first; self.assertTrue(command.inner_text().endswith(" sign yours/weekly-report"), command.inner_text())
                command.evaluate("e => { e.textContent = 'eph-broker sign yours/weekly-report'; }")     # an installed broker, not the folders of a test
                p.look("made"); p.do("read"); p.page.locator("dialog.askd[open]").get_by_text("Write a short report of the week.").wait_for()
                p.page.evaluate("""() => { const d = document.querySelector('dialog.askd[open]'), w = document.createTreeWalker(d, NodeFilter.SHOW_TEXT), r = document.createRange();
                  while(w.nextNode()){ const n = w.currentNode, at = n.data.indexOf('## Your instructions'); if(at < 0) continue; r.setStart(n, at); r.setEnd(n, at + 5);
                    let e = n.parentElement; while(e.scrollHeight <= e.clientHeight + 1) e = e.parentElement; e.scrollTop += r.getBoundingClientRect().top - e.getBoundingClientRect().top - 12; } }""")
                p.look("text"); p.page.keyboard.press("Escape"); p.close()

    def test_check_a_ticket(self):
        """The first thing that stops a ticket, with a link to the field, by the rules of a real start. Nothing starts."""
        one = lambda title, *labels, text="": {"title": title, "labels": list(labels), "text": text}
        tickets = {"9104": one("Update the backup guide", "eph:docs", "blocked", text="repo:house-docs"), "9107": one("Make the search box bigger", "eph:docs", text="repo:house-docs"),
                   "9108": one("Water the tomatoes", "garden"), "9110": one("Write the week up", "eph:weekly", text="Do it."),
                   "9111": one("Rename the old guide", "eph:docs", text="repo:garden-site"), "9112": one("Clean up the old scripts", "eph:docs"),
                   "9113": one("Look it up", "eph:research"), "9114": {**one("All done", "eph:docs"), "done": True}}
        with working_site(tickets) as site:
            docs = {"id": "docs", "match": {"label": "eph:docs"}, "prompt": "docs/writer", "capability": "code", "repos": [str(site.git / "house-docs"), str(site.git / "tool-shed")]}
            research = {"id": "research", "match": {"label": "eph:research"}, "prompt": "research/read-only", "capability": "read", "repos": []}
            weekly = {**research, "id": "weekly", "match": {"label": "eph:weekly"}, "prompt": "yours/weekly"}
            site.path.write_text(json.dumps({"version": 1, "settings": site.settings(routes=[docs, research, weekly], CODE_REPO_ALLOWLIST=site.at("garden-site", "tool-shed", "house-docs"),
                                                                                     rows={"docs": {"name": "Docs writer"}, "weekly": {"name": "Weekly report"}, "research": {"name": "Research"}})}))
            (site.config / "instructions/yours").mkdir(parents=True); (site.config / "instructions/yours/weekly.md").write_text("Nobody signed this.\n")
            site.prompts(PROMPTS); site.restart()
            files = lambda: sorted(str(x) for x in (site.root / "work").rglob("*")); before = files()
            for size, scheme in ((WIDE, "light"), (NARROW, "light"), (WIDE, "dark"), (NARROW, "dark")):
                with self.subTest(size=size, scheme=scheme):
                    p = Page(self, site, size, path="#settings/work", scheme=scheme).ready()
                    p.page.wait_for_function("!document.querySelector('#settings-page').innerText.includes('…')")
                    p.do("check"); sheet = p.page.locator("dialog.fr[open]"); p.at("chk", "9104").wait_for()
                    p.page.wait_for_timeout(300); p.look("check-list")
                    self.assertEqual(sheet.locator("[data-a=chk]").count(), 7, "the open ones"); said = lambda: sheet.locator(".ans p").inner_text()
                    for n, words, jump in (("9104", "It has the label blocked, which holds tickets back.", "limits||hold"), ("9108", "It has no label that starts a kind of work", "work|general|label"),
                                           ("9112", "It doesn’t say which repo", "any||find"), ("9111", "Docs writer may not work in garden-site.", "repos|%s|kinds" % (site.git / "garden-site")),
                                           ("9110", "Weekly report would take it, but can’t start: it waits for your signature.", "work|weekly|"), ("9107", "It starts Docs writer in house-docs with ", None), ("9113", "It starts Research with ", None)):
                        p.do("chk", n); sheet.locator(".ans").get_by_text("#" + n).wait_for(); self.assertEqual(p.page.evaluate("document.activeElement.dataset.v"), n, "the focus stays")
                        self.assertIn(words, said()); self.assertEqual(sheet.locator(".ans [data-a=jump]").get_attribute("data-v") if jump else sheet.locator(".ans [data-a=jump]").count(), jump or 0)
                        if n in ("9104", "9107", "9110"): p.look({"9104": "check-held", "9107": "check-starts", "9110": "check-unsigned"}[n])
                    box = p.page.locator("#chk"); box.fill("http://tickets.example.com/tasks/9114"); sheet.get_by_text("It is closed, and a closed ticket starts nothing.").wait_for()
                    box.fill("tomato"); p.page.wait_for_function("document.querySelectorAll('[data-a=chk]').length === 1"); self.assertEqual(p.page.evaluate("[document.activeElement.id, document.activeElement.value]"), ["chk", "tomato"])     # one step: the page may draw the box again in between
                    box.fill("9999"); sheet.get_by_text("The tracker has no ticket like that.").wait_for()
                    p.do("chk", "9104") if p.at("chk", "9104").count() else (box.fill("9104"), sheet.locator(".ans").wait_for())
                    p.at("jump", "limits||hold").click(); p.page.wait_for_function("location.hash === '#settings/work/limits'")
                    p.page.wait_for_function("document.activeElement?.closest('.ln')?.innerText.includes('Labels that hold a ticket back')"); p.close()
            self.assertEqual(site.started(), [], "a check starts nothing"); self.assertEqual(files(), before, "nor does it make a folder")
            # the same ticket for real: it does what the check said
            for n in (9110, 9113): site.event(n)
            self.assertTrue(until(lambda: len(site.started()) == 1), site.log()); self.assertIn("Look it up", site.started()[0])

    def test_a_ticket_that_waits_for_a_used_up_login(self):
        """A real run was refused by its login. The next ticket would wait with it, and the check says so."""
        look = lambda title: {"title": title, "labels": ["eph:research"], "text": ""}
        with working_site({"9120": look("Look it up"), "9121": look("Look up the other one")}) as site:
            research = {"id": "research", "match": {"label": "eph:research"}, "prompt": "research/read-only", "capability": "read", "repos": []}
            site.path.write_text(json.dumps({"version": 1, "settings": site.settings(routes=[research], rows={"research": {"name": "Research"}})}))
            site.prompts(PROMPTS); site.restart()
            refusal = json.dumps({"type": "result", "is_error": True, "result": "You've hit your limit. Try again in 3 hours.", "usage": {"input_tokens": 0}})
            (site.root / "bin/claude").write_text("#!%s\nprint(%r)\n" % (sys.executable, refusal))
            site.event(9120); self.assertTrue(until(lambda: "LOGIN-WAIT key=vikunja:task:9120" in site.log()), site.log())
            for size, scheme in ((WIDE, "light"), (NARROW, "light"), (WIDE, "dark"), (NARROW, "dark")):
                with self.subTest(size=size, scheme=scheme):
                    p = Page(self, site, size, path="#settings/work", scheme=scheme).ready(); p.do("check"); p.do("chk", "9121")
                    said = p.page.locator("dialog.fr[open] .ans p"); said.wait_for()
                    self.assertRegex(said.inner_text(), r"Research takes it, but it waits: the Claude login is used up until (\w+ \d+, )?\d+:\d\d\s[AP]M\.")
                    p.look("check-login"); p.do("jump", "pick||chain"); p.page.wait_for_function("location.hash === '#settings/models'"); p.close()

    def test_the_grey_values_are_what_the_broker_takes(self):
        """Every empty field of every kind shows in grey what a run gets. The broker itself says here what that is. A grey value
        in a field that this test doesn't know fails it: add the field, and what the broker takes for it."""
        examples = {"about", "label", "who", "fixers", "care", "skip"}         # an example, or a word for nothing
        with Site(older={"constraints.json": json.dumps({"max_turns": 44, "wall_clock_s": 1500, "max_turns_by_capability": {"code": 90, "mr-review": 33},
                                                         "wall_clock_by_capability": {"general": 2400, "mr-review": 660}})},
                  INBOX_ROW_SOURCE="gmail", **TICKETS) as site:       # a kind with limits built in; the public tree has none and only warns
            garden = str(site.git / "garden-site")
            more = {"CODE_GIT_NAME": "Code Person", "CODE_GIT_EMAIL": "code@example.com", "routes": [
                {"id": "research", "match": {"label": "eph:research"}, "prompt": "general/agent", "capability": "read", "repos": []},
                {"id": "docs", "match": {"label": "eph:docs"}, "prompt": "code/change-proposer", "capability": "code", "repos": [garden]}]}
            for code in ({}, {"wall_clock_s": 5400, "max_turns": 70, "model": "opus"}, {"max_turns": 71, "model_pin": "haiku"}):
                with self.subTest(code=code):
                    site.path.write_text(json.dumps({"version": 1, "settings": site.settings(**more, rows={"code": code} if code else {})}))
                    site.restart()
                    env = {**site.env_now, "XDG_STATE_HOME": str(site.root / "asked"), "PYTHONPATH": str(ROOT)}
                    asked = subprocess.run([sys.executable, "-c", ASK_THE_BROKER], env=env, cwd=str(site.root), capture_output=True, text=True)
                    self.assertEqual(asked.returncode, 0, asked.stderr[-3000:])
                    broker = json.loads(asked.stdout.splitlines()[-1])
                    p = Page(self, site, path="#settings/work").ready()
                    p.page.wait_for_function("!document.querySelector('#settings-page').innerText.includes('…')")
                    kinds = p.page.evaluate("[...document.querySelectorAll('#settings-page [data-a=setsel]')].map(e => e.dataset.v)")
                    self.assertLessEqual({"code", "code/issue", "general", "mr-review", "research", "docs"}, set(kinds))
                    for kind in kinds:
                        p.do("setsel", kind)
                        grey = p.page.evaluate("""() => Object.fromEntries([
                          ...[...document.querySelectorAll('#set-side [data-f]')].filter(e => e.placeholder && !e.value).map(e => [e.dataset.f, e.placeholder]),
                          ...[...document.querySelectorAll('#set-side .dd.un')].map(e => [e.dataset.v.split('|')[1], e.innerText.trim()])])""")
                        if p.at("setpick", "work|model").count() and "The default model" in p.at("setpick", "work|model").inner_text():
                            p.do("setpick", "work|model")
                            grey["model"] = p.page.locator(".pop [role=option]").first.inner_text().split("\n")[-1].replace(" today", "").strip()
                            p.escape()
                        for field in set(grey) - examples:
                            self.assertEqual(grey[field], broker[kind].get(field), (kind, field))
                        if kind != "code":
                            self.assertLessEqual({"cap", "time", "turns"}, set(grey), kind)
                        if kind == "code/issue":
                            self.assertLessEqual({"model", "git", "mail"}, set(grey))
                    p.close()

    def test_a_repo_says_where_comments_go(self):
        with Site(**TICKETS) as site:
            docs, says = str(site.git / "house-docs"), "Comments on a merge request always go to Code changes"
            p = Page(self, site).ready(); p.do("setsel", docs)
            side = p.page.locator("#set-side")
            self.assertTrue(p.on("repokind", "repos|general")); self.assertIn(says, side.inner_text())
            p.do("repokind", "repos|code"); self.assertNotIn(says, side.inner_text(), "the kind that answers them may work here")
            p.do("repokind", "repos|code"); p.do("repokind", "repos|general"); self.assertNotIn(says, side.inner_text(), "nobody opens one")
            p.do("setback", "repos"); p.tab("work"); p.do("add", "kind"); sheet = p.page.locator("dialog.detail-sheet")
            p.choose("add", "may", "code"); p.token("add", "repos", "garden-site"); self.assertNotIn(says, sheet.inner_text())
            p.token("add", "repos", "house-docs"); p.escape(); self.assertIn("That kind may not work in house-docs", sheet.inner_text())
            p.close()

    def test_a_kind_of_your_own(self):
        with Site(**TICKETS) as site:
            garden, docs, shed = (str(site.git / n) for n in ("garden-site", "house-docs", "tool-shed"))
            first = site.saved()
            p = Page(self, site, path="#settings/work").ready()
            p.page.wait_for_function("document.querySelector('#settings-page').innerText.includes('eph:code-change')")
            p.do("add", "kind"); p.do("setsave", "add")
            self.assertIn("It needs a name.", p.page.locator("dialog.detail-sheet").inner_text())
            self.assertIn("Pick a label or a person.", p.page.locator("dialog.detail-sheet").inner_text())
            p.fill("add", "name", "Code UI"); self.assertIn("eph:code-ui", p.at("combo", "add|label").inner_text(), "the label follows the name")
            p.do("setsave", "add"); self.assertIn("Code changes with a browser already starts on that.", p.page.locator("dialog.detail-sheet").inner_text())
            p.do("combo", "add|label"); p.page.locator(".pop input").fill("weekly"); p.page.locator(".pop .mk").click()
            p.do("combo", "add|who"); p.pick("eph-docs"); p.fill("add", "about", "Looks at both")
            p.choose("add", "may", "code"); self.assertIn("Code changes", p.at("setpick", "add|prompt").inner_text(), "instructions that fit")
            p.do("setsave", "add"); self.assertIn("To change code it needs a repo.", p.page.locator("dialog.detail-sheet").inner_text())
            p.token("add", "repos", "tool-shed"); p.token("add", "repos", "house-docs"); p.escape()
            p.do("setsave", "add"); p.done("made the kind of work Code UI. It counts after a restart.")
            now = site.saved()
            self.assertEqual(now["routes"], [{"id": "code-ui-2", "match": {"label": "weekly", "assignee": "eph-docs", "any": True},
                                              "prompt": "code/change-proposer", "capability": "code", "repos": [shed, docs]}], "never an id that is taken")
            self.assertEqual(now["CODE_REPO_ALLOWLIST"], ":".join((garden, shed, docs)))
            self.assertEqual(now["rows"], {"code-ui-2": {"name": "Code UI", "about": "Looks at both"}, "code": {"repos": [garden, shed]},
                                           "code/ui": {"repos": [garden, shed]}}, "the others get no repo more by it")
            self.assertEqual(now["row_concurrency"], {"code-ui-2": 1})
            for restarted in (False, True):
                if restarted:
                    site.restart()
                p.again(); p.ready(); p.do("setsel", "code-ui-2")
                side = p.page.locator("#set-side").inner_text()
                for words in ("Yours", "weekly", "eph-docs", "house-docs", "tool-shed", "Signed", "Delete this kind of work"):
                    self.assertIn(words, side)
                self.assertNotIn("garden-site", side)
            # the instructions to read, one repo more by the link, and a model a ticket may change
            p.do("read", "code/change-proposer"); p.page.locator(".askd pre").wait_for()
            self.assertGreater(len(p.page.locator(".askd pre").inner_text()), 200); p.page.locator(".askd .btn").click()
            p.do("kindrepo", "code-ui-2"); p.pick(garden); p.page.wait_for_function("location.hash === '#settings/repos'")
            self.assertTrue(p.on("repokind", "repos|code-ui-2")); p.save("repos", "It counts after a restart")
            p.tab("work"); p.do("setsel", "code-ui-2"); p.choose("work", "model", "opus")
            if not p.on("setflip", "work|ask"):
                p.do("setflip", "work|ask")
            p.save("work")
            now = site.saved()
            self.assertEqual((sorted(now["routes"][0]["repos"]), now["rows"]["code-ui-2"]["model"]), ([garden, docs, shed], "opus"))
            # a second one that only reads and has no repo; then both go, and everything is as it was
            p.do("add", "kind"); p.fill("add", "name", "Research"); p.do("setsave", "add")
            self.assertIn("Pick the instructions.", p.page.locator("dialog.detail-sheet").inner_text(), "never picked for you when none is meant for it")
            p.choose("add", "prompt", "general/agent"); p.do("setsave", "add"); p.done("made the kind of work Research")
            self.assertEqual({k: site.saved()["routes"][1][k] for k in ("id", "match", "capability", "repos")},
                             {"id": "research", "match": {"label": "eph:research"}, "capability": "read", "repos": []})
            site.restart(); p.again(); p.ready()
            for kind in ("research", "code-ui-2"):
                p.do("setsel", kind); p.do("kinddrop", kind); p.page.locator(".askd .btn", has_text="Delete it").click(); p.done("deleted the kind of work")
            now = site.saved()
            self.assertEqual({k: v for k, v in now.items() if v}, {k: v for k, v in first.items() if v})
            p.close()

    def test_a_list_that_does_not_arrive(self):
        """The lists are asked for again while somebody types, and the broker leaves before or in the middle of its answer, or
        it answers and can't read them. The kind here is in no setting, only in the list `kinds`, so without that list there
        is no form for its draft."""
        unread = {"ok": True, "lists": {n: {"error": "it could not be read"} for n in ("kinds", "prompts")}}
        for name, lost in (("cut off", {"status": 200, "body": '{"ok": true, "lists": {"kinds"'}), ("no broker", {"status": 503, "body": "gone"}),
                           ("lists with an error", {"status": 200, "body": json.dumps(unread)})):
            with self.subTest(name), Site(**TICKETS) as site:
                p, now = Page(self, site, path="#now"), {}

                def answer(route):
                    if now:
                        return route.fulfill(content_type="application/json", **now)
                    said = route.fetch().json()
                    if "kinds" in said["lists"]:
                        said["lists"]["kinds"]["items"].append({"id": "night-watch", "may": "read", "prompt": "night/watch", "starts": [{"label": "night"}]})
                        said["lists"]["prompts"]["items"].append({"name": "night/watch", "may": "read", "state": "new", "own": True})
                    route.fulfill(json=said)
                p.page.route("**/actions/setup-lists**", answer)
                p.page.evaluate("location.hash = '#settings/work'"); p.ready(); p.do("setsel", "night-watch")
                p.fill("work", "about", "Half a sentence")
                now.update(lost); p.do("signed", "night/watch"); p.says("That did not work")
                self.assertEqual(p.value("work", "about"), "Half a sentence", "what is typed stays")
                now.clear(); p.do("signed", "night/watch"); p.says("Not signed yet")
                self.assertEqual(p.value("work", "about"), "Half a sentence")
                p.close()

    def test_lists_that_fail_later(self):
        """Names from before can still be picked, so nothing says there are none. Whether GitLab answers is asked anew."""
        with Site(GITLAB_WEBHOOK_TOKEN="synthetic-hook", GITLAB_MERGE_TOKEN="synthetic-merge", **TICKETS) as site:
            p, now = Page(self, site, path="#now"), {"boot": "a", "fails": False}
            names = {"labels": "garden", "people": "robin", "account": "eph-bot"}

            def answer(route):
                said = route.fetch().json()
                for name in names.keys() & said["lists"].keys():
                    said["lists"][name] = {"error": "it does not answer"} if now["fails"] else {"items": [{"name": names[name]}]}
                route.fulfill(json=said)
            p.page.route("**/actions/setup-lists**", answer)
            p.page.route("**/actions/setup-restart", lambda route: route.fulfill(json={
                "ok": True, "possible": False, "saved": True, "going": False, "leaving": False, "runs": 0, "minutes": None, "waiting": 0, "boot": now["boot"]}))
            side, gitlab = p.page.locator("#set-side"), p.page.locator("#settings-page tr", has_text="GitLab")
            # both lists this test looks at again have to arrive once before they fail
            with p.page.expect_response(lambda r: "lists=labels,people" in urllib.parse.unquote(r.url), timeout=ANSWER):
                p.page.evaluate("location.hash = '#settings/links'")
            p.ready(); gitlab.get_by_text("Connected").wait_for()
            # another start of the broker makes the page ask for every list again
            now.update(boot="b", fails=True)
            p.page.evaluate("location.hash = '#settings/work/limits'"); p.at("setflip").wait_for()
            p.fill("limits", "all", "4")
            with p.page.expect_response(lambda r: "lists=labels,people" in urllib.parse.unquote(r.url), timeout=ANSWER):
                p.do("setsave", "limits")
            p.page.evaluate("location.hash = '#settings/links'"); gitlab.get_by_text("Not answering").wait_for()
            p.page.evaluate("location.hash = '#settings/work'"); p.do("setsel", "code")
            self.assertNotIn("No names to pick from", side.inner_text())
            p.do("combo", "work|label")
            p.page.locator(".pop [data-opt]", has_text="garden").wait_for(); p.escape()
            # never there at all
            p.again(); p.ready(); p.do("setsel", "code"); side.get_by_text("No names to pick from: it does not answer").wait_for()
            p.close()

    def test_a_save_without_an_answer(self):
        """The broker wrote it, and the page can't know."""
        unsure = "It may have been saved, reload to check."
        with Site() as site:
            p = Page(self, site, path="#settings/work/limits").ready("setflip")
            fault, now = p.page.locator("#set-fault"), {}

            def answer(route):
                if route.request.method == now.get("method"):
                    route.fetch()
                    return now["lost"](route)
                route.continue_()
            p.page.route("**/actions/setup", answer)
            cut = lambda route: route.fulfill(status=200, body='{"ok": true, "rev')
            for number, (name, lost) in enumerate((("cut off", cut), ("gone", lambda route: route.abort()),
                                                   ("a proxy answers", lambda route: route.fulfill(status=502, body="Bad gateway"))), 4):
                with self.subTest(name):
                    now.update(method="POST", lost=lost); p.fill("limits", "all", str(number)); p.do("setsave", "limits"); fault.wait_for(timeout=ANSWER)
                    self.assertIn("No answer came back", fault.inner_text()); self.assertIn(unsure, fault.inner_text())
                    self.assertNotIn("did not work", fault.inner_text())
                    self.assertEqual(p.value("limits", "all"), str(number), "what is typed stays")
                    now.clear(); p.again(); p.ready("setflip")
                    self.assertEqual((site.saved()["CONCURRENCY"], p.value("limits", "all")), (number, str(number)))
            now.update(method="GET", lost=cut); p.again(); fault.wait_for(timeout=ANSWER)
            self.assertIn("The settings did not load", fault.inner_text()); self.assertNotIn("saved", fault.inner_text())
            p.close()

    def test_the_kinds_and_the_connections_together(self):
        """Whose issues count is on each connection, and a kind that starts in one of them stays there when its label changes."""
        with bugs_site(TRACKER_BUGS_TOKEN=TOKEN, TRACKER_BUGS_WEBHOOK_SECRET="synthetic-bugs-secret", **TICKETS) as site:
            url = "http://127.0.0.1:%d" % site.gitlab.server_port
            route = {"id": "crashes", "match": {"label": "crash", "tracker": "bugs"}, "prompt": "general/agent", "capability": "read", "repos": []}
            site.path.write_text(json.dumps({"version": 1, "settings": site.settings(
                ISSUE_AUTHOR_ALLOWLIST="kim", routes=[route],
                trackers=[{"name": "bugs", "kind": "bugs", "title": "Bug tracker", "url": url, "authors": ["robin"], "bot": "bot"}])}))
            site.restart()
            p = Page(self, site, path="#settings/work").ready()
            p.do("setsel", "code/issue"); side = p.page.locator("#set-side")
            for words in ("GitLab issues", "Only by kim", "Bug tracker", "Only by robin"):
                self.assertIn(words, side.inner_text())
            p.do("setsel", "crashes"); self.assertIn("Only tickets in Bug tracker count", side.inner_text())
            p.do("combo", "work|label"); p.page.locator(".pop input").fill("broken"); p.page.locator(".pop .mk").click()
            p.save("work", "It counts after a restart")
            self.assertEqual(site.saved()["routes"][0]["match"], {"label": "broken", "tracker": "bugs"})
            site.restart(); p.again(); p.ready(); p.do("setsel", "crashes"); self.assertIn("Only tickets in Bug tracker count", side.inner_text())
            # from the kind to the people of the connection
            p.do("setsel", "code/issue"); p.do("jump", "links|bugs|authors")
            p.page.wait_for_function("document.activeElement.id === 'f-links-authors'")
            self.assertEqual(p.page.evaluate("location.hash"), "#settings/links")
            p.close()

    def test_a_page_that_does_not_load(self):
        with Site() as site:
            p = Page(self, site, path="#now")
            p.page.wait_for_function("can && lastState !== null")
            self.assertFalse([u for _, u in p.asked if "/web/settings" in u], "it is only loaded when somebody opens it")
            p.page.route("**/web/settings.js", lambda route: route.abort())
            p.page.evaluate("location.hash = '#settings'")
            p.page.get_by_text("This page did not load. Try again in a moment.").wait_for()
            self.assertTrue(p.page.locator("#s-rows").is_visible(), "the kinds of work don't need it")
            p.page.evaluate("location.hash = '#settings/access'"); p.at("start").wait_for()
            p.page.unroute("**/web/settings.js")
            p.page.evaluate("location.hash = '#settings/repos'"); p.ready()
            self.assertFalse(p.page.locator("#s-rows").is_visible() or p.page.locator("#settings-access").is_visible())
            p.close()

    def test_every_setting_has_its_words_and_its_place(self):
        with Site({}) as site:
            p = Page(self, site, path="#now")
            names, replies, places = p.page.evaluate("""Promise.all([import('/web/settings-names.js'), import('/web/settings-data.js')]).then(([n, d]) =>
                [[...n.NAMES].map(([k, v]) => [k, v.group, v.section, v.says]), d.REPLIES, [...n.NAMES.keys()].map(k => [k, d.placeOf(k)])])""")
            self.assertEqual({n[0] for n in names}, set(settings_table.SETTINGS))
            self.assertEqual([n for n in names if not all(n[1:])], [], "a group, a section and a sentence")
            self.assertEqual([n[0] for n in names if chr(0x2014) in n[3] or chr(0x2013) in n[3]], [])
            source = (ROOT / "viewer/server.py").read_text()
            for reply in replies:
                self.assertIn(reply["b"], source)
                self.assertIn(reply["t"], re.sub(r"['\"]\s*\n\s*['\"]", "", source))
            hosts = {n for n, s in settings_table.SETTINGS.items() if settings_table.on_host(s)}
            self.assertEqual([n for n, at in places if at and n in hosts], [], "no form for what only the host may change")
            p.close()
        for name in ("settings.js", "settings.css", "settings-data.js", "settings-models.js", "settings-names.js", "settings-work.js"):
            self.assertIn(name, web_files.NAMES)


if __name__ == "__main__":
    unittest.main()

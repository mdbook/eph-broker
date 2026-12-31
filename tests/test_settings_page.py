#!/usr/bin/env python3
"""The Settings page in a real browser, on a real broker (python3 app.py) with the made-up repos and people of the
mockup. What a test saves is looked for again after a reload of the page and a restart.

With ACCESS_SHOTS=<folder> it also takes the pictures for docs/screenshots.
"""
import http.server, json, os, pathlib, re, socket, subprocess, sys, tempfile, threading, time, unittest, urllib.parse, urllib.request

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_access_browser as access_page
from viewer_support import BrowserTest

import settings_table
import web_files

ROOT = HERE.parent
WIDE, NARROW = access_page.WIDE, access_page.NARROW
ADMIN = {"BROKER_ACCESS_ADMIN": "person:kim"}
TOKEN, PUSH = "synthetic-gitlab-token", "synthetic-push-token"
AWAY = [("home/photo-wall", "Pictures on the wall"), ("lab/sensor-box", ""), ("lab/map-tiles", "Maps to look at offline"),
        ("home/recipes", ""), ("lab/weather-log", ""), ("home/budget", "")]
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
        path = urllib.parse.urlsplit(self.path).path.replace("/api/v4/", "")
        found = {"user": {"username": "eph-bot"}, "namespaces": [{"full_path": n, "kind": "group"} for n in ("home", "lab", "archive")],
                 "projects": [{"path_with_namespace": p, "description": d, "default_branch": "main",
                               "http_url_to_repo": "https://gitlab.example.com/%s.git" % p} for p, d in
                              [("home/garden-site", "Plants and beds"), ("home/house-docs", "The handbook"), ("lab/tool-shed", ""), *AWAY]]}
        body = json.dumps(found.get(path, [])).encode()
        self.send_response(200 if self.headers.get("PRIVATE-TOKEN") == TOKEN else 401)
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

    def restart(self):
        self.stop()
        self.start()

    def log(self):
        return (self.root / "broker.log").read_text()[-4000:]

    def saved(self):
        return json.loads(self.path.read_text())["settings"]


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
        self.at(a).wait_for()
        self.page.wait_for_function("!document.querySelector('#settings-page').innerText.includes('Loading the settings')")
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
                                    arg=says, timeout=60000)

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
            find("USAGE_CAP_FALLBACK_CHAIN"); p.page.locator("#evi").fill("sonnet"); p.do("varsave", "USAGE_CAP_FALLBACK_CHAIN"); p.done("USAGE_CAP_FALLBACK_CHAIN")
            find("model_denylist"); p.page.locator("#evi").fill("old-one, older-one"); p.do("varsave", "model_denylist"); p.done("model_denylist")
            find("deploy-paths"); p.page.locator("#evi").fill('{"a/b": '); p.do("varsave", "deploy-paths")
            p.page.get_by_text("This isn’t valid JSON yet.").wait_for()
            p.page.locator("#evi").fill('{"a/b": {"no_deploy_paths": ["docs/*"]}}'); p.do("varsave", "deploy-paths"); p.done("deploy-paths")
            find("<ROW>_GIT_NAME"); p.page.locator("#evk").fill("general"); p.page.locator("#evi").fill("eph-helper")
            p.do("varsave", "<ROW>_GIT_NAME"); p.done("GENERAL_GIT_NAME")
            find("CD_MR_AUTHOR"); p.page.locator("#evi").fill(""); p.do("varuse", "eph-bot")
            self.assertEqual(p.page.locator("#evi").input_value(), "eph-bot")
            find("TICK"); p.page.locator("#evi").fill("0"); p.do("varsave", "TICK"); p.page.locator(".eve .err").wait_for()
            self.assertIn("more than 0", p.page.locator(".eve .err").inner_text())
            site.restart(); p.again(); p.ready("sec")
            want = {"CD_RETRY_MAX": 30, "REPO_INFER_SHADOW": not settings_table.find("REPO_INFER_SHADOW").default, "USAGE_CAP_FALLBACK_CHAIN": "sonnet",
                    "model_denylist": ["old-one", "older-one"], "deploy-paths": {"a/b": {"no_deploy_paths": ["docs/*"]}}, "GENERAL_GIT_NAME": "eph-helper"}
            now = site.saved()
            self.assertEqual({k: now.get(k) for k in want}, want)
            for name, shown in (("CD_RETRY_MAX", "30"), ("model_denylist", "old-one, older-one"), ("GENERAL_GIT_NAME", "eph-helper")):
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
            for tab in ("repos", "work", "modules", "display", "all"):
                p.page.evaluate("t => { location.hash = '#settings/' + t; }", tab)
                if p.page.locator(".askd .btn", has_text="Drop them").is_visible():
                    p.page.locator(".askd .btn", has_text="Drop them").click()
                p.page.wait_for_function("t => document.querySelector('#tab-settings-' + t).getAttribute('aria-selected') === 'true'", arg=tab)
                if tab == "work":
                    p.do("worktab", "limits")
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
                p.do("var1", "GITLAB_WEB_URL"); p.page.locator("#evi").fill("https://gitlab.example.com"); p.do("varsave", "GITLAB_WEB_URL"); p.done()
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

    def test_the_kinds_of_work_stay_as_they_were(self):
        with Site() as site:
            for old in ("#settings/workers", "#settings/groups"):
                p = Page(self, site, path=old)
                p.page.locator("#s-rows tr").first.wait_for()
                self.assertTrue(p.page.locator("#s-caps tr").first.is_visible())
                self.assertEqual(p.page.locator("#tab-settings-work").get_attribute("aria-selected"), "true")
                p.close()
            p = Page(self, site, path="#settings/work")
            p.page.locator('[data-set-row="general"][data-field="pin"]').select_option("true")
            p.page.locator("#toast:not([hidden])").wait_for()
            self.assertEqual(site.saved()["rows"], {"general": {"pin": True}})
            p.do("worktab", "limits"); p.fill("limits", "all", "2"); p.save("limits")      # it has seen the other save
            self.assertEqual((site.saved()["CONCURRENCY"], site.saved()["rows"]), (2, {"general": {"pin": True}}))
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
        for name in ("settings.js", "settings.css", "settings-data.js", "settings-names.js"):
            self.assertIn(name, web_files.NAMES)


if __name__ == "__main__":
    unittest.main()

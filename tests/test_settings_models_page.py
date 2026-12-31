#!/usr/bin/env python3
"""The Models tab of the Settings page in a real browser, on a real broker. What it saves for a broker with only a Codex login,
and for one with only its own servers, is what tests/test_models.py runs code work, a review and a fallback on.

With ACCESS_SHOTS=<folder> it also takes the pictures for docs/screenshots.
"""
import http.server, json, os, pathlib, sys, threading, unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_models as ready
import test_settings_page as base
from viewer_support import BrowserTest

WIDE, NARROW, Page = base.WIDE, base.NARROW, base.Page
KEY = "sk-attic-0123456789-made-up"
DEN = {"via": "own", "runs": "hermes", "url": "http://den.example.com:8000", "model": "qwen3-32b", "secret": "DEN_LOCAL_TOKEN", "slow": True, "names": ["local"]}
TABLE = {"den-local": DEN, "gpt-6.1": {"via": "codex", "model": "gpt-6.1", "names": ["gpt"]},
         "haiku 5.5": {"via": "claude", "model": "claude-haiku-5-5", "names": ["haiku"]},
         "opus 5.6": {"via": "claude", "model": "claude-opus-5-6", "names": ["opus", "big"], "who": ["kim"]},
         "sonnet 5.6": {"via": "claude", "model": "claude-sonnet-5-6", "names": ["sonnet"]}}


class Server(http.server.BaseHTTPRequestHandler):
    """A model server that speaks the OpenAI chat API."""

    def _any(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        listed = {"data": [{"id": "qwen3-32b"}, {"id": "glm-5-air"}]}
        known = self.headers.get("Authorization") in (None, "Bearer " + KEY)
        body = json.dumps(listed if self.path == "/v1/models" and known else {}).encode()
        self.send_response(401 if not known else 200 if self.path == "/v1/models" else 400 if self.path == "/v1/chat/completions" else 404)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    do_GET = do_POST = _any

    def log_message(self, *a):
        pass


class Site(base.Site):
    """`logins`: what the host is signed in to."""

    def __init__(self, settings=(), logins=("claude", "codex"), **env):
        super().__init__(settings, **{"MODEL_SECRETS": "DEN_LOCAL_TOKEN,ATTIC_TOKEN", "DEN_LOCAL_TOKEN": "sk-den-made-up", "ATTIC_TOKEN": KEY, **env})
        self.logins = logins

    def __enter__(self):
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.attic = "http://127.0.0.1:%d" % self.server.server_port
        return super().__enter__()

    def __exit__(self, *exc):
        super().__exit__(*exc)
        self.server.shutdown()
        self.server.server_close()

    def start(self):
        for name in self.logins:
            file = self.root / {"claude": ".claude/.credentials.json", "codex": "codex.json"}[name]
            file.parent.mkdir(exist_ok=True)
            file.write_text("{}")
        (self.root / "usage.json").write_text('{"five_hour_pct": 41, "seven_day_pct": 63}')
        self.env.update(CODEX_AUTH_FILE=str(self.root / "codex.json"), **({"FLEET_USAGE_FILE": str(self.root / "usage.json")} if "claude" in self.logins else {}))
        super().start()

    def settings(self, **more):
        return super().settings(**{
            "models": TABLE, "NATIVE_FALLBACK_MODEL": "gpt-6.1", "USAGE_CAP_FALLBACK_ENABLED": True, "USAGE_CAP_FALLBACK_CHAIN": "sonnet 5.6,den-local",
            "USAGE_CAP_FIVE_HOUR_THRESHOLD": 95, "USAGE_CAP_SEVEN_DAY_THRESHOLD": 98, "MR_REVIEW_QUICK_MODEL": "haiku 5.5",
            "MR_REVIEW_STANDARD_MODEL": "gpt-6.1", "MR_REVIEW_FULL_MODEL": "opus 5.6", "rows": {"code": {"model_pin": "sonnet 5.6"}},
            "repo_model_pins": {self.at("tool-shed"): "opus 5.6"}, **more})


class ModelsPage(BrowserTest):
    def combo(self, p, form, field, text):
        """Type a value that isn't in the list, and take it."""
        p.do("combo", form + "|" + field)
        p.page.locator(".pop .search").fill(text)
        p.page.locator('.pop [data-opt="%s"]' % text).click()

    def open(self, p):
        p.at("add", "models").wait_for()
        p.page.wait_for_function("!document.querySelector('#settings-page').innerText.includes('Loading the settings')")
        return p

    def shows(self, p, text):
        """What the tab says, with a random port made readable for the pictures."""
        p.page.evaluate("""([a, b]) => { for (const e of document.querySelectorAll('.fr')) { const w = document.createTreeWalker(e, NodeFilter.SHOW_TEXT);
            while (w.nextNode()) w.currentNode.data = w.currentNode.data.replaceAll(a, b); } }""", [p.world.attic, text])

    def test_looks(self):
        for size, scheme in ((WIDE, "light"), (NARROW, "light"), (WIDE, "dark"), (NARROW, "dark")):
            with self.subTest(size=size, scheme=scheme), Site(ATTIC_TOKEN="") as site:
                p = self.open(Page(self, site, size, scheme=scheme, path="#settings/models"))
                close = lambda: None if p.wide else p.do("close")
                p.look("models", full=True)
                self.assertIn("Now at 41%", p.text())
                self.assertIn("The broker can’t read its limits right now. It switches when a run is refused.", p.text())
                p.do("setpick", "pick|dflt"); p.look("models-default"); p.escape()
                p.page.locator("#f-pick-chain").click(); p.look("models-chain"); p.escape()
                p.do("setsel", "den-local"); p.look("model", full=True)
                p.do("setpick", "models|via"); p.look("model-via"); p.escape()
                p.do("combo", "models|secret"); p.look("model-secret"); p.escape(); close()
                p.do("setsel", "opus 5.6"); p.look("model-login", full=True)
                p.do("setpick", "models|by"); p.look("model-by"); p.escape(); close()
                p.do("add", "models"); p.look("add-model")
                self.combo(p, "add", "url", site.attic); p.do("mtest", "add")
                p.page.get_by_text("It answers and has 2 models. It speaks the OpenAI chat API, so it runs in Hermes.").wait_for()
                self.shows(p, "http://attic.example.com:8000"); p.look("model-answers", full=True)
                p.do("combo", "add|secret"); p.pick("ATTIC_TOKEN"); p.do("mtest", "add")
                p.page.get_by_text("It asks for a key, and ATTIC_TOKEN is not set on the host yet.").wait_for()
                self.shows(p, "http://attic.example.com:8000"); p.look("model-no-key", full=True)
                p.do("close"); p.page.locator(".askd .btn", has_text="Drop").click()
                p.tab("all"); p.page.locator("#evq").fill("trusted_creators"); p.do("vargo", "MODEL_LABEL_TRUSTED_CREATORS")
                p.page.locator("#evi").wait_for(); p.look("trusted-creators")
                p.close()

    def test_without_a_fallback_it_says_that_runs_wait(self):
        for size, scheme in ((WIDE, "light"), (NARROW, "light"), (WIDE, "dark"), (NARROW, "dark")):
            with self.subTest(size=size, scheme=scheme), Site() as site:
                p = self.open(Page(self, site, size, scheme=scheme, path="#settings/models"))
                p.do("setflip", "pick|full")
                p.page.get_by_text("Off: new runs wait for the reset", exact=True).wait_for(); p.look("models-off", full=True)
                p.close()
        with Site() as site:                             # and with the wait switched off it says what happens then
            values = json.loads(site.path.read_text())
            values["settings"].update(USAGE_CAP_RETRY_DELAYS_S="", USAGE_CAP_FALLBACK_ENABLED=False)
            site.path.write_text(json.dumps(values)); site.restart()
            p = self.open(Page(self, site, path="#settings/models"))
            p.page.get_by_text("Off: runs fail until the limit resets, and a ticket stops after 2 failed runs.").wait_for()
            p.close()

    def test_the_first_model(self):
        for size, scheme in ((WIDE, "light"), (NARROW, "light"), (WIDE, "dark"), (NARROW, "dark")):
            with self.subTest(size=size, scheme=scheme), Site({}, logins=()) as site:
                p = self.open(Page(self, site, size, scheme=scheme, path="#settings/models"))
                self.assertIn("No models yet", p.text())
                p.look("first-models")
                p.close()

    def test_only_a_codex_login(self):
        with Site({}, logins=("codex",), MODEL_SECRETS="", DEN_LOCAL_TOKEN="") as site:
            p = Page(self, site).ready("goadd")
            p.do("jump", "models||")                    # the third of the first four steps
            self.open(p)
            p.do("add", "models"); p.do("setpick", "add|via"); p.pick("codex"); p.do("mtest", "add")
            p.page.get_by_text("Signed in on the host.").wait_for()
            self.combo(p, "add", "real", "gpt-test-codex"); p.fill("add", "nick", "gpt-6.1"); p.do("setsave", "add"); p.done("added the model gpt-6.1")
            self.assertEqual(site.saved()["NATIVE_FALLBACK_MODEL"], "gpt-6.1", "the first one is the default")
            p.token("models", "aka", "gpt"); p.escape(); p.save("models")
            p.do("add", "models"); self.combo(p, "add", "url", ready.ATTIC["url"]); p.choose("add", "tool", "cc")
            self.combo(p, "add", "real", "glm-5-air"); p.fill("add", "nick", "attic"); p.do("setsave", "add"); p.done("added the model attic")
            p.do("setflip", "pick|full"); p.page.locator("#f-pick-chain").click(); p.page.locator('#sug [data-add1="attic"]').click(); p.escape(); p.save("pick")
            self.assertEqual(site.saved(), ready.CODEX_ONLY, "tests/test_models.py runs code work, a review and a fallback on exactly this")
            for again in (p.again, site.restart):
                again(); p.again(); self.open(p)
                for name in ("gpt-6.1", "attic"):
                    p.do("setsel", name)
                    if name == "gpt-6.1":
                        self.assertNotIn("Claude", p.text())
                self.assertIn("Codex login", p.text())
                self.assertIn("Switch before a login runs out", p.text())
            p.do("setsel", "gpt-6.1"); self.assertNotIn("Claude", p.page.locator("#settings-page").inner_text())
            p.close()

    def test_only_own_servers(self):
        with Site({}, logins=()) as site:
            p = self.open(Page(self, site, path="#settings/models"))
            p.do("add", "models"); self.assertNotIn("Claude", p.page.locator("dialog.fr[open]").inner_text())
            self.combo(p, "add", "url", ready.ATTIC["url"]); p.choose("add", "tool", "cc"); self.combo(p, "add", "real", "glm-5-air")
            p.fill("add", "nick", "attic"); p.do("setsave", "add"); p.done("added the model attic")
            p.do("add", "models"); self.combo(p, "add", "url", ready.DEN["url"]); p.do("combo", "add|secret"); p.pick("DEN_LOCAL_TOKEN")
            self.combo(p, "add", "real", "qwen3-32b"); p.do("setflip", "add|slow"); p.fill("add", "nick", "den"); p.do("setsave", "add"); p.done("added the model den")
            p.do("setflip", "pick|full"); p.page.locator("#f-pick-chain").click(); p.page.locator('#sug [data-add1="den"]').click(); p.escape(); p.save("pick")
            self.assertEqual(site.saved(), ready.OWN_ONLY)
            site.restart(); p.again(); self.open(p)
            p.do("setsel", "den")
            self.assertNotIn("Claude", p.text())
            self.assertNotIn("Switch before a login runs out", p.text(), "no login, no limit")
            self.assertNotIn("sk-den-made-up", p.page.content() + p.page.evaluate("fetch('/actions/setup').then(r => r.text())"))
            p.close()

    def test_changes_reach_everything_that_names_a_model(self):
        with Site() as site:
            shed = str(site.git / "tool-shed")
            p = self.open(Page(self, site, path="#settings/models"))
            side = p.page.locator("#set-side")
            p.do("setsel", "opus 5.6")
            self.assertIn("Used by Reviews and Repo tool-shed", side.inner_text())
            self.assertIn("model:opus", side.inner_text())
            p.do("setflip", "models|on"); p.do("setsave", "models")
            self.assertIn("Still in use: Reviews and Repo tool-shed. Pick another model there first.", side.inner_text())
            p.do("setflip", "models|on"); p.do("setflip", "models|code"); p.do("setsave", "models")
            self.assertIn("Changes code for Repo tool-shed.", side.inner_text())
            p.do("setflip", "models|code"); p.do("modeldrop", "opus 5.6"); p.page.get_by_text("opus 5.6 is still in use").wait_for(); p.page.locator(".askd .btn").click()
            p.fill("models", "nick", "opus"); p.do("setsave", "models"); p.done("Saved")
            now = site.saved()
            self.assertEqual((now["repo_model_pins"], now["MR_REVIEW_FULL_MODEL"]), ({shed: "opus"}, "opus"), "its new name is everywhere")
            self.assertEqual(now["models"]["opus"], TABLE["opus 5.6"])
            self.assertNotIn("opus 5.6", json.dumps(now))
            # the default and both fallbacks can be any model, and the order of the fallbacks counts
            p.choose("pick", "dflt", "den-local")
            p.at("tkx", "pick|chain|den-local").focus(); p.page.keyboard.press("Alt+ArrowLeft")
            self.assertEqual(p.page.evaluate("document.activeElement.dataset.v"), "pick|chain|den-local", "the focus moves along")
            p.fill("pick", "claude5", "101"); p.do("setsave", "pick"); self.assertIn("This has to be 0 to 100.", p.text())
            p.fill("pick", "claude5", "90"); p.save("pick")
            now = site.saved()
            self.assertEqual((now["NATIVE_FALLBACK_MODEL"], now["USAGE_CAP_FALLBACK_CHAIN"], now["USAGE_CAP_FIVE_HOUR_THRESHOLD"]), ("den-local", "den-local,sonnet 5.6", 90))
            # who may ask, and a model that nothing uses can go
            p.do("setsel", "den-local"); p.choose("models", "by", "some"); p.do("setsave", "models"); self.assertIn("Pick who may ask for it", side.inner_text())
            p.token("models", "who", "robin"); p.escape(); p.save("models")
            self.assertEqual(site.saved()["models"]["den-local"]["who"], ["robin"])
            p.do("add", "models"); p.do("setpick", "add|via"); p.pick("codex"); self.combo(p, "add", "real", "gpt-spare"); p.do("setsave", "add"); p.done("added the model gpt-spare")
            p.do("modeldrop", "gpt-spare"); p.page.locator(".askd .btn", has_text="Remove gpt-spare").click(); p.done("removed the model gpt-spare")
            self.assertNotIn("gpt-spare", site.saved()["models"])
            p.do("undo"); p.done("Undone."); self.assertIn("gpt-spare", site.saved()["models"])
            p.close()

    def test_the_kinds_of_work_use_the_same_table(self):
        with Site() as site:
            p = Page(self, site, path="#settings/work").ready()
            row = lambda name: p.page.locator('tr[data-v="%s"]' % name).inner_text()
            p.page.wait_for_function("document.querySelector('tr[data-v=\"general\"]').innerText.includes('gpt-6.1')")      # the default
            p.do("setsel", "general"); p.do("setpick", "work|model")
            self.assertEqual(p.page.locator(".pop [data-opt]").evaluate_all("l => l.map(e => e.dataset.opt)"), ["", *sorted(TABLE)], "what is on, by its name")
            p.pick("opus 5.6"); p.save("work")
            self.assertEqual(site.saved()["rows"]["general"], {"model": "opus 5.6"}, "a ticket may still ask for another one")
            p.tab("models"); p.do("setsel", "opus 5.6"); side = p.page.locator("#set-side")
            self.assertIn("Used by General, Reviews and Repo tool-shed", side.inner_text())
            p.do("setflip", "models|on"); p.do("setsave", "models"); self.assertIn("Still in use: General, Reviews and Repo tool-shed.", side.inner_text())
            p.do("setback", "models"); p.fill("models", "nick", "opus"); p.save("models")
            self.assertEqual(site.saved()["rows"], {"code": {"model_pin": "sonnet 5.6"}, "general": {"model": "opus"}}, "its new name is there too")
            p.do("setsel", "sonnet 5.6"); p.do("setflip", "models|code"); p.do("setsave", "models"); self.assertIn("Changes code for Code changes.", side.inner_text())
            p.do("setback", "models"); p.tab("work"); self.assertIn("opus", row("general"))
            # a review size that names no model of the table runs on the default, so nothing else is shown
            site.path.write_text(json.dumps({"version": 1, "settings": {**site.settings(MR_REVIEW_QUICK_MODEL="glm"), "repo_model_pins": {}}}))
            site.restart(); p.again(); p.ready(); p.do("setsel", "mr-review")
            self.assertEqual([p.at("setpick", "work|" + f).inner_text() for f in ("small", "normal", "big")], ["The default model", "gpt-6.1", "opus 5.6"])
            p.close()

    def test_mistakes_and_the_test_of_an_address(self):
        for size in (WIDE, NARROW):
            with self.subTest(size=size), Site() as site:
                p = self.open(Page(self, site, size, path="#settings/models"))
                sheet = p.page.locator("dialog.fr[open]")
                p.do("add", "models"); p.do("mtest", "add"); p.page.get_by_text("Pick or type the address first.").wait_for()
                p.do("setsave", "add")
                self.assertIn("The address has to start with http:// or https://.", sheet.inner_text()); self.assertIn("Pick the model.", sheet.inner_text())
                self.combo(p, "add", "url", site.attic + "/v1"); self.assertIn("Leave out /v1, the broker adds it.", sheet.inner_text())
                self.combo(p, "add", "url", "http://127.0.0.1:1"); p.do("mtest", "add"); p.page.get_by_text("Nobody answers at http://127.0.0.1:1.").wait_for()
                self.assertEqual(p.page.evaluate("document.activeElement.dataset.a"), "mtest", "the focus stays")
                self.combo(p, "add", "url", site.attic)
                self.assertFalse(sheet.get_by_text("Nobody answers").count(), "an answer about another address goes away")
                p.do("combo", "add|secret"); p.pick("DEN_LOCAL_TOKEN")
                p.do("mtest", "add"); p.page.get_by_text("It refused the key in DEN_LOCAL_TOKEN.").wait_for()
                # the host decides which secrets models may use, and the broker's own are never among them
                for name in ("OTHER_TOKEN", "GITLAB_MR_TOKEN"):
                    self.combo(p, "add", "secret", name)
                    self.assertIn(name + " is not set yet", sheet.inner_text()); self.assertIn("MODEL_SECRETS", sheet.inner_text())
                    p.do("setsave", "add"); self.assertIn("The host has to allow this name first.", sheet.inner_text())
                p.do("combo", "add|secret"); p.pick("ATTIC_TOKEN"); p.do("mtest", "add"); p.page.get_by_text("It answers and has 2 models.").wait_for()
                self.assertEqual((p.at("setpick", "add|tool").inner_text(), p.at("combo", "add|real").inner_text()), ("Hermes", "qwen3-32b"), "the answer fills in what fits")
                p.do("combo", "add|real"); p.pick("glm-5-air")
                p.fill("add", "nick", "opus"); p.do("setsave", "add"); self.assertIn("There is already a model with that name.", sheet.inner_text())
                p.fill("add", "nick", ""); p.do("setsave", "add"); p.done("added the model glm-5-air")
                self.assertEqual(site.saved()["models"]["glm-5-air"], {"via": "own", "runs": "hermes", "url": site.attic, "model": "glm-5-air", "secret": "ATTIC_TOKEN"})
                self.assertNotIn(KEY, site.log() + p.page.content())
                p.close()

    def test_keyboard_names_and_one_place_for_each_setting(self):
        with Site() as site:
            p = self.open(Page(self, site, path="#settings/models"))
            key = p.page.keyboard.press
            nameless = """() => [...document.querySelectorAll(':is(#settings-page, dialog.fr[open]) :is(input,textarea,button,[role=switch],[role=checkbox])')]
                .filter(e => !(e.getAttribute('aria-label') || e.labels?.length || e.innerText.trim())).map(e => e.outerHTML.slice(0, 90))"""
            self.assertEqual(p.page.evaluate(nameless), [])
            self.assertEqual(p.page.evaluate("document.querySelectorAll('#settings-page select').length"), 0)
            p.at("combo", "models|real").focus(); key("Enter")
            p.page.keyboard.type("qwen4"); key("ArrowDown"); key("Enter")
            self.assertEqual(p.page.evaluate("document.activeElement.dataset.v"), "models|real", "the focus is back on its button")
            self.assertEqual(p.at("combo", "models|real").inner_text(), "qwen4")
            p.do("setback", "models"); p.do("add", "models"); hint = "Anybody’s ticket can pick this model for code changes until you limit it."
            self.assertIn(hint, p.page.locator("dialog.fr[open]").inner_text()); p.do("setflip", "add|code"); self.assertNotIn(hint, p.page.locator("dialog.fr[open]").inner_text())
            p.do("setflip", "add|code"); self.assertEqual(p.page.evaluate(nameless), []); key("Escape")
            p.page.wait_for_function("!document.querySelector('dialog.detail-sheet').open")
            p.tab("all")
            for name, place in (("models", "models||"), ("NATIVE_FALLBACK_MODEL", "pick||dflt"), ("USAGE_CAP_FALLBACK_CHAIN", "pick||chain"),
                                ("CODEX_USAGE_CAP_SEVEN_DAY_THRESHOLD", "pick||codex7"),
                                ("MODEL_LABEL_ALIASES", "models||aka"), ("CODE_NONCLAUDE_OK", "models||code")):
                p.page.locator("#evq").fill(name); p.at("jump", place).wait_for()
                self.assertFalse(p.page.locator('#evl [data-a=var][data-v="%s"]' % name).count(), name)
            # who may get rights on the host is about more than models. It stays editable, in the one place that counts.
            for name, other in (("MODEL_LABEL_TRUSTED_CREATORS", "trusted_creators"), ("trusted_creators", "MODEL_LABEL_TRUSTED_CREATORS")):
                p.page.locator("#evq").fill(other); p.at("vargo", name).wait_for()
                self.assertFalse(p.page.locator('#evl [data-a=var][data-v="%s"]' % other).count(), other)
                self.assertIn("rights to change things on the host", p.page.locator("#evl").inner_text())
                p.do("vargo", name); p.page.wait_for_function("document.activeElement.id === 'evi'")
                p.page.locator("#evi").fill("kim, robin"); p.do("varsave", name); p.done("Saved")
                self.assertEqual(site.saved()[name], "kim, robin" if name.isupper() else ["kim", "robin"])
                if name.isupper():
                    site.path.write_text(json.dumps({"version": 1, "settings": {**site.saved(), "trusted_creators": ["kim"]}}))
                    site.restart(); p.again(); p.tab("all")
            p.page.locator("#evq").fill("CODE_NONCLAUDE_OK")
            p.do("jump", "models||code")
            p.page.wait_for_function("document.activeElement.dataset.v === 'models|code'")
            p.close()

    def test_the_first_save_takes_today_over(self):
        """Somebody without a table sees today's models. Nothing is written before a save, and that keeps what each one may do."""
        with Site(MODEL_LABEL_TRUSTED_CREATORS="kim") as site:
            start = {k: v for k, v in site.settings(repo_model_pins={}).items() if k not in ("models", "rows") and not k.startswith(("USAGE_CAP", "NATIVE", "MR_REVIEW"))}
            site.path.write_text(json.dumps({"version": 1, "settings": start}))
            (site.config / "spawn-models.json").write_text(json.dumps({"backends": {"den": {"kind": "cloud", "adapter": "hermes", "model": "qwen3-32b", "base_url": "http://den.example.com:8000", "secret_env": "X"}}}))
            site.env["SPAWN_MODELS_JSON"] = str(site.config / "spawn-models.json")
            site.restart()
            p = self.open(Page(self, site, path="#settings/models"))
            for name in ("opus", "sonnet", "haiku", "den"):
                self.assertTrue(p.at("setsel", name).count(), name)
            self.assertEqual(site.saved(), start)
            p.do("setsel", "den")
            side = p.page.locator("#set-side").inner_text()
            for words in ("Set up on the host", "qwen3-32b at http://den.example.com:8000", "SPAWN_MODELS_JSON", "Only reading, reviews and general work"):
                self.assertIn(words, side)
            self.assertFalse(p.at("mtest", "models").count(), "the broker can't test what the host sets up")
            p.do("setflip", "models|code"); p.save("models")
            now = site.saved()["models"]
            self.assertEqual(now["den"], {"via": "host", "model": "den", "who": ["kim"]})
            self.assertEqual(now["opus"]["model"], "opus")
            p.close()


if __name__ == "__main__":
    unittest.main()

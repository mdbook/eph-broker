#!/usr/bin/env python3
"""The Access page and "View as" in a real browser, on a broker with the made-up people, agents and runs of the mockup
(docs/mockups/access/data.js). Every menu is opened once, on a wide and on a narrow screen.

With ACCESS_SHOTS=<folder> it also takes the pictures for docs/screenshots.
"""
import json, os, sys, time, unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_access as base
import test_access_lists as lists
from viewer_support import BrowserTest

import access
import access_file
import access_people
import actions
import places
import stream
from access import Place
from fleetctl import boxes

WIDE, NARROW = (1440, 900), (390, 844)
ANSWER = 60000      # ms. Not a measure: the broker answers when it is done, and this only ends a test whose answer never comes.
AGENTS = {"atlas": ("den", "Research", "Comparing three backup tools"), "harbor": ("attic", "Backups", "Nightly copy finished"),
          "juniper": ("den", "Planner", "Splitting the garden site into tasks"),
          "kestrel": ("attic", "Builder", "Wants to run a database migration"),
          "maple": ("attic", "Tester", "Checking the search page on phones"),
          "willow": ("den", "Household", "Waiting for the next bill")}
RUNS = {9101: ("Add search to the garden site", "code", "garden-site"), 9102: ("Review the new color tokens", "review", "garden-site"),
        9103: ("Give willow read access to the bills folder", "general", "house-docs"), 9106: ("Sort the morning email", "email", "")}
WAITS = {9104: ("Update the backup guide", "docs", "house-docs")}
PEOPLE = {"kim": (["broker-admins"], 0), "robin": (["friends", "staff"], 1200), "alex": (["friends"], 7200),
          "jo": (["friends"], 90000), "sam": (["night-shift", "staff"], 3 * 86400)}
PILOT = sorted((access.AGENT_PERMISSIONS | access.WORK_PERMISSIONS | {"broker.usage"}))


def day(n):
    return (datetime.now(timezone.utc) + timedelta(days=n)).strftime("%Y-%m-%dT%H:%MZ")


def rules():
    but = lambda *names: {"all": True, "except": list(names)}
    return {"version": 1, "roles": [
        {"id": "status-only", "name": "Status only", "about": "Names and status, no transcripts", "may": ["agents.see", "work.see"]},
        {"id": "pilot", "name": "Pilot", "about": "Operator who may also answer and type", "may": PILOT}], "rules": [
        {"group": "broker-admins", "role": "admin"},
        {"group": "staff", "role": "operator", "where": {"agents": but("willow"), "work": "all"}},
        {"group": "friends", "role": "read-only", "where": {"agents": but("juniper", "willow")}},
        {"group": "night-shift", "role": "pilot", "where": {"agents": ["box:attic"]}, "until": day(13)},
        {"person": "alex", "role": "operator", "where": {"work": ["repo:garden-site"]}, "until": day(30)},
        {"person": "jo", "role": "operator", "where": {"agents": ["maple"]}, "until": day(-1)},
        {"token": "wall-screen", "role": "status-only", "where": {"agents": but("willow"), "work": "all"}}]}


def as_file(doc):
    """The layout of the mockup's file: one thing to a line."""
    return json.dumps(doc, indent=2) + "\n"


def headers(name, groups=None):
    return {**base.PROXY, "X-Auth-User": name, "X-Auth-Groups": "|".join(PEOPLE.get(name, ([],))[0] if groups is None else groups)}


class World(lists.Broker):
    def __init__(self, content=None, **env):
        super().__init__(as_file(rules()) if content is None else content or None,
                         **{"BROKER_ACCESS_TOKENS": "wall-screen=WALL_TOKEN", "BROKER_ACTIONS_GROUP": "broker-admins", **env})

    def __enter__(self):
        super().__enter__()
        now, fake = time.time(), self.fake
        key = lambda n: "vikunja:task:%d" % n
        fake.module_host = None
        fake.places = places.Places()
        fake.route_stamps = {key(n): kind for n, (_, kind, _) in {**RUNS, **WAITS}.items()}
        for n, (_, kind, repo) in {**RUNS, **WAITS}.items():
            if repo:
                fake.places.note(key(n), Place(kind, repo))
        coal = fake.coalescer
        coal.live.clear()
        coal.live.update({key(n): {"state": "open_running"} for n in RUNS})
        coal.pending = {key(n): {"events": [{"title": title}]} for n, (title, _, _) in WAITS.items()}
        coal.pending_held_by, coal.stopped_view = dict, list
        fake.adapter._workers = {key(n): SimpleNamespace(stream_session=None, repo=repo and "/srv/checkouts/" + repo, title=title,
                                                         tokens=12000) for n, (title, _, repo) in RUNS.items()}
        fake.adapter.waiting_reasons = dict
        fake.semaphore = SimpleNamespace(front=None)
        fake.state = SimpleNamespace(queued=lambda n: [])
        fake.drain_status = lambda: {"enabled": False, "durable": True, "error": "", "recovery_required": 0, "queued": 0,
                                     "dispatching": False, "live_workers": 4, "recovery_subjects": []}
        fake.zulip_wake = None
        actions.OVERRIDES.view = lambda: {"models": ["opus"], "rows": [], "groups": [], "writable": True}
        part = lambda name: SimpleNamespace(loader=SimpleNamespace(error=""), status=lambda: {
            "updated_at": time.time(), name: {n: {"state": "alive"} for n in AGENTS}})
        fake.fleet_supervisor, fake.fleet_context = part("sessions"), part("agents")
        self.write("fleet.json", {"generated_at": now, "agents": {
            n: {"status": doing, "alive": True, "role": role} for n, (_, role, doing) in AGENTS.items()}})
        self.write("registry.json", [{"name": n, "cwd": "/srv", "launch_cmd": "agent", "host": box, "role": role}
                                     for n, (box, role, _) in AGENTS.items()])
        seen = [boxes.Seen("attic", {}, now, None, False), boxes.Seen("den", {}, now, None, True)]
        row = lambda kind: SimpleNamespace(capability=kind)
        more = [patch.object(boxes, "poll", lambda now: seen), patch.object(boxes, "last_seen", lambda: seen),
                patch.dict(os.environ, {"BROKER_HOST": "attic"}), patch.object(stream, "_hist", None),
                patch.object(stream, "HISTORY_PATH", os.path.join(self.tmp.name, "none.jsonl")),
                patch.object(access_file, "_known_boxes", lambda: {"attic", "den"}),
                patch.object(access_file, "_known_repos", lambda: {"garden-site", "house-docs", "tool-shed"}),
                patch.object(access_file, "_known_kinds", lambda: {"code", "review", "docs", "email", "general", "research"}),
                patch("routing_overrides.templates", return_value={
                    **{k: row("inbox") for k in ("email", "general", "research")}, **{k: row("code") for k in ("code", "review", "docs")}})]
        for p in more:
            p.start()
        self.patches += more
        access_file.make_folder()
        with open(access_people.path(), "w") as f:
            json.dump({"people": {n: {"groups": g, "at": round(now - ago)} for n, (g, ago) in PEOPLE.items()},
                       "tokens": {"wall-screen": round(now - 65)},
                       "agents": {n: round(now) if n == "harbor" else 0 for n in AGENTS}}, f)
        access_people.SEEN = access_people.Seen()
        if self.first:
            self.history(now)
        self.address = "http://127.0.0.1:%d/dash.html" % self.web.server_port
        return self

    def history(self, now):
        """The lines of the mockup's log, oldest first, as the broker writes them."""
        after = rules()
        before = json.loads(json.dumps(after))
        before["rules"][2]["where"]["agents"]["except"] = ["willow"]
        no_alex = {**before, "rules": [r for r in before["rules"] if r.get("person") != "alex"]}
        hand = json.loads(json.dumps(no_alex))
        hand["rules"][1]["role"] = "read-only"
        for ago, who, what, more in (
                (3 * 86400, "person:kim", "rules changed", {"before": {**hand, "roles": hand["roles"][:1]}, "after": hand}),
                (2 * 86400, "person:sam", "action", {"verb": "cancel", "target": "vikunja:task:9102", "result": "ok"}),
                (90000, "broker", "rule ended", {"before": after["rules"][5]}),
                (89000, "file", "rules changed", {"before": hand, "after": no_alex}),
                (7300, "person:kim", "rules changed", {"before": no_alex, "after": before}),
                (3700, "person:robin", "action", {"verb": "rerun", "target": "vikunja:task:9105", "result": "ok"}),
                (2400, "person:alex", "refused", {"permission": "agents.message", "route": "POST /viewer/{rest}", "on": "atlas"}),
                (720, "person:kim", "rules changed", {"before": before, "after": after})):
            if "after" in more:                 # only what is new on each side, like RulesFile._take
                old, new = more["before"], more["after"]
                more = {side: {part: [x for x in one[part] if x not in other[part]] for part in ("roles", "rules")}
                        for side, one, other in (("before", old, new), ("after", new, old))}
            with patch.object(access_file.time, "time", lambda at=now - ago: at):
                access_file.LOG.write(who, what, **more)


CHECK = """() => { const out = [], de = document.documentElement;
  if (de.scrollWidth > innerWidth) out.push('page scrolls sideways ' + de.scrollWidth);
  for (const e of document.querySelectorAll('.fr button,.asb span')) if (e.offsetParent && e.scrollWidth > e.clientWidth + 1 && !e.matches('.care,.ck,.dd,.dd span')) out.push('clipped ' + e.textContent.slice(0, 30));
  if (matchMedia('(pointer:coarse)').matches) for (const e of document.querySelectorAll('.fr .btn,.fr .dd,.fr.pop [data-opt],.fr .ticks .ckl')) { const h = e.getBoundingClientRect().height; if (e.offsetParent && h < 43) out.push('low ' + Math.round(h) + ' ' + e.textContent.slice(0, 20)); }
  return out; }"""

# What a test waits for after a page load. Each is false, not an error, while the scripts of the page have not run yet:
# wait_for_function gives up at the first error.
READY = "typeof lastState !== 'undefined' && lastState !== null"
READY_CAN = READY + " && can"


def bar_as(who):
    """The bar of View as is there for `who` and its script has run, which adds the menu. A click before that does nothing."""
    return "window.brokerLooksAs?.as === '%s' && !!document.querySelector('.pop')" % who


def ready_as(who):
    return READY + " && " + bar_as(who)


class Page:
    """One browser page of somebody. A script error or a request to another address fails the test at the end."""

    def __init__(self, test, world, size=WIDE, who="kim", scheme="light", path="#settings/access", answers="Night helper"):
        self.test, self.world, self.size, self.scheme = test, world, size, scheme
        touch = size[0] < 721
        self.context = test.browser.new_context(viewport={"width": size[0], "height": size[1]}, has_touch=touch, is_mobile=touch,
                                                color_scheme=scheme, extra_http_headers=headers(who), service_workers="block")
        self.page = pg = self.context.new_page()
        pg.set_default_timeout(5000)
        pg.set_default_navigation_timeout(ANSWER)
        self.errors, self.asked = [], []
        pg.on("pageerror", lambda e: self.errors.append(str(e)))
        pg.on("dialog", lambda d: d.accept(answers))
        pg.on("request", lambda r: self.asked.append((r.method, r.url)))
        pg.goto(world.address + path)
        self.wide = size[0] > 1100

    def at(self, action, value=None):
        return self.page.locator('[data-a="%s"]%s:visible' % (action, "" if value is None else '[data-v="%s"]' % value)).first

    def do(self, action, value=None):
        self.at(action, value).click()

    def pick(self, value):
        self.page.locator('.pop [data-opt="%s"]' % value).click()

    def escape(self):
        self.page.keyboard.press("Escape")

    def says(self, words):
        self.page.wait_for_function("t => { const e = document.querySelector('.toast.fr:not([hidden])'); return e && e.innerText.includes(t); }",
                                    arg=words)

    def look(self, name, full=False):
        """What is wrong with how it looks now, and the picture when somebody wants it."""
        self.page.wait_for_timeout(60)
        wrong = self.page.evaluate(CHECK)
        self.test.assertEqual(wrong, [], name)
        folder = os.environ.get("ACCESS_SHOTS")
        if folder:
            os.makedirs(folder, exist_ok=True)
            self.page.screenshot(path=os.path.join(folder, "build-%s-%s%dx%d.png" % (
                name, "dark-" if self.scheme == "dark" else "", *self.size)), full_page=full)

    def close(self):
        self.context.close()
        self.test.assertEqual(self.errors, [])
        here = self.world.address.rpartition("/")[0]
        self.test.assertEqual([u for _, u in self.asked if not u.startswith((here, "data:", "blob:"))], [])


class AccessPage(BrowserTest):
    def test_waits_on_a_page_that_is_not_loaded(self):
        page = self.browser.new_page()
        self.addCleanup(page.close)
        for wait in (READY, READY_CAN, bar_as("anyone"), ready_as("group:staff")):
            self.assertIs(page.evaluate(wait), False, wait)

    def test_every_menu(self):
        for size, scheme in ((WIDE, "light"), (NARROW, "light"), (WIDE, "dark"), (NARROW, "dark")):
            with self.subTest(size=size, scheme=scheme), World() as world:
                self.every_menu(Page(self, world, size, scheme=scheme))

    def every_menu(self, p):
        p.at("sel", "g:friends").wait_for()
        p.look("who", full=True)
        if p.wide:
            p.do("sel", "g:staff"); p.do("sel", "g:friends")
        else:
            p.do("sel", "g:friends")
        p.do("role", "0"); p.look("role-menu"); p.escape()
        p.do("until", "0"); p.look("until-menu"); p.escape()
        p.do("addrole"); p.look("addrole-menu"); p.escape()
        self.assertEqual(p.page.locator(".pop:visible").count(), 0)
        p.do("tick", "0|agents|maple"); p.do("mode", "0|work|some")
        p.at("mode", "0|work|some").scroll_into_view_if_needed()
        p.look("panel-edited")
        p.do("revert")
        if not p.wide:
            p.do("close")
        p.do("give"); p.look("give-menu"); p.escape()
        p.do("asmenu"); p.look("as-menu"); p.escape()
        p.do("tab", "agents"); p.look("agents", full=True)
        p.do("tab", "roles"); p.look("roles", full=True)
        if not p.wide:
            p.do("roleSel"); p.look("role-pick"); p.pick("pilot")
        p.do("rolemenu", "pilot"); p.look("role-more"); p.escape()
        p.do("newrole"); p.look("newrole-menu"); p.escape()
        p.page.evaluate("scrollTo(0, 0)")
        care = p.page.locator(".care").nth(2 if p.wide else 1)
        care.scroll_into_view_if_needed()
        p.page.wait_for_timeout(100)                                # a page that scrolls hides the tip
        care.hover() if p.wide else care.tap()
        p.page.locator(".tip:visible").wait_for()
        p.look("careful")
        p.do("tab", "log")
        p.page.locator(".logs .h").first.wait_for()
        self.assertIn("kim changed the access of friends", p.page.locator(".logs").inner_text())
        self.assertIn("was refused “Message it” on atlas", p.page.locator(".logs").inner_text())
        p.look("log")
        p.do("logf"); p.look("log-menu"); p.pick("refused")
        p.page.wait_for_function("document.querySelectorAll('.logs .h').length === 1")
        p.close()

    def test_what_the_buttons_do(self):
        with World() as world:
            p = Page(self, world)
            page, doc = p.page, lambda: json.loads(open(world.rules).read())
            rule = lambda who: [r for r in doc()["rules"] if who in (r.get("group"), r.get("person"), r.get("token"))]
            p.do("sel", "g:friends")
            self.assertIn("robin still sees it through staff", page.locator("#acc-side").inner_text())
            p.do("tick", "0|agents|juniper"); p.do("save"); p.says("Saved: changed the access of friends")
            self.assertEqual(rule("friends")[0]["where"]["agents"], {"all": True, "except": ["willow"]})
            p.do("undo"); p.says("Undone.")
            self.assertEqual(doc(), json.loads(world.first))
            p.do("sel", "g:broker-admins"); p.do("drop"); p.do("save"); p.says("nobody could manage access")
            self.assertEqual(doc(), json.loads(world.first), "the last admin")
            p.do("revert")
            p.do("sel", "g:friends"); p.do("tick", "0|agents|juniper")
            world.save(world.first.replace('"Status only"', '"Only status"'))
            p.do("save"); p.says("in the meantime")
            self.assertEqual(rule("friends")[0]["where"]["agents"]["except"], ["juniper", "willow"])
            self.assertEqual(p.at("tick", "0|agents|juniper").get_attribute("aria-checked"), "true", "the changes are still open")
            p.do("save"); p.says("Saved")
            self.assertEqual((rule("friends")[0]["where"]["agents"]["except"], doc()["roles"][0]["name"]), (["willow"], "Only status"))
            p.do("give"); p.pick("t"); p.do("save"); p.says("Night helper")
            self.assertEqual(rule("Night helper"), [{"token": "Night helper", "role": "status-only"}])
            p.do("tab", "roles"); p.do("newrole"); p.pick("read-only"); p.says("made the role Night helper")
            p.do("perm", "agents.type|night-helper"); p.says("added")
            self.assertTrue({"agents.pane", "agents.type"} <= set(doc()["roles"][-1]["may"]), "what it needs comes with it")
            p.do("rolemenu", "night-helper"); p.pick("del"); p.says("deleted the role")
            p.do("tab", "agents"); page.locator('tr:has-text("willow") [data-a=goto][data-v="g:staff"]').click()
            self.assertEqual(page.locator("#acc-side h3").inner_text(), "staff")
            page.keyboard.press("Tab")
            p.close()

    def test_first_time_and_start(self):
        for size in (WIDE, NARROW):
            with self.subTest(size=size), World("", AGENTDIR_ANSWER_USERS="robin") as world:
                p = Page(self, world, size)
                p.at("start").wait_for()
                p.look("first", full=True)
                p.page.locator("#acc-term").fill("typists")
                p.do("start"); p.says("You are the first admin")
                self.assertTrue(json.loads(open(world.rules).read())["rules"])
                p.at("tab", "roles").wait_for()
                p.close()
        with World("") as world:
            p = Page(self, world, who="robin", path="#settings/access")
            p.page.wait_for_function(READY)
            self.assertFalse(p.page.locator("#tab-settings-access").is_visible(), "only whoever may act today")
            self.assertFalse([u for _, u in p.asked if "/web/access.js" in u])
            p.close()

    def test_turned_off(self):
        with World("", BROKER_ACCESS_FILE="off") as world:
            p = Page(self, world)
            p.page.wait_for_function(READY_CAN)
            p.page.locator("#tab-settings-work").wait_for()
            self.assertFalse(p.page.locator("#tab-settings-access").is_visible() or p.page.locator("#settings-access").is_visible())
            self.assertIn("logged with your name", p.page.locator("#foot").inner_text())
            self.assertFalse([u for _, u in p.asked if "/web/access.js" in u])
            p.close()

    def test_a_second_try(self):
        with World() as world:
            p = Page(self, world, path="#settings/display")
            p.page.wait_for_function(READY_CAN)
            p.page.route("**/web/access.js", lambda route: route.abort())
            p.page.evaluate("location.hash = '#settings/access'")
            p.page.get_by_text("This page did not load. Try again in a moment.").wait_for()
            p.look("not-loaded")
            p.page.evaluate("location.hash = '#settings/display'")
            p.page.evaluate("location.hash = '#settings/access'")
            p.at("sel", "g:friends").wait_for()
            self.assertEqual([u.rpartition("/")[2] for _, u in p.asked if "/access.js" in u], ["access.js", "access.js?try=2"])
            self.assertEqual(p.page.get_by_text("This page did not load").count(), 0)
            p.close()

    def test_a_mistake_in_the_file(self):
        for size in (WIDE, NARROW):
            with self.subTest(size=size), World() as world:
                self.assertEqual(world.code("/state", headers("kim")), 200)
                world.save(world.first.replace('"operator"', '"opertor"', 1))
                p = Page(self, world, size)
                p.at("lastgood").wait_for()
                self.assertIn("has a mistake on line", p.page.locator("#settings-access .note").inner_text())
                self.assertTrue(p.at("give").is_disabled())
                p.look("broken")
                self.assertFalse([u for _, u in p.asked if "vendor/" in u], "the editor is not loaded before it is opened")
                p.do("file")
                p.page.locator(".cm-content").wait_for()
                p.page.wait_for_function("document.querySelector('#edside').innerText.includes('There is no role')")
                p.look("file-mistake")
                p.do("edfix"); p.page.wait_for_function("!document.querySelector('#edside').innerText.includes('There is no role')")
                p.do("edadd"); p.look("file-menu"); p.escape()
                p.do("edsave"); p.says("Saved")
                self.assertEqual(json.loads(open(world.rules).read()), json.loads(world.first))
                p.do("edfind"); p.page.keyboard.type("willow"); p.look("file-find")
                p.do("close")
                self.assertEqual(p.page.locator("#settings-access .note").count(), 0)
                world.save("{broken")
                p.page.reload(); p.at("lastgood").wait_for(); p.do("lastgood"); p.says("Back to the rules")
                self.assertEqual(json.loads(open(world.rules).read()), json.loads(world.first))
                p.close()

    def test_view_as(self):
        for size in (WIDE, NARROW):
            with self.subTest(size=size), World() as world:
                p = Page(self, world, size)
                page, loads = p.page, []
                p.at("asmenu").wait_for(timeout=ANSWER)
                page.on("framenavigated", lambda frame: loads.append(len(p.asked)))     # how much was asked before each page
                p.do("asmenu"); p.pick("group:friends")
                page.wait_for_function(ready_as("group:friends"), timeout=ANSWER)
                self.assertIn("Viewing as the group friends", page.locator("#asb").inner_text())
                nav = page.locator("#tabbar" if size == NARROW else "nav.nav")
                self.assertEqual(nav.inner_text().split(), ["Now", "Fleet"])
                nav.locator("[data-view=fleet]").click()
                page.locator("#f-rows tr").first.wait_for()
                p.look("as-fleet")
                everything = page.content() + page.evaluate("JSON.stringify(lastState)")
                for hidden in ("juniper", "willow", "9101", "garden-site", "bills folder"):
                    self.assertNotIn(hidden, everything)
                # The same answer as for a real person of that group
                real = json.loads(world.open("/state", headers("lee", ["friends"]))[1])
                self.assertEqual(sorted(a["name"] for a in real["fleet"]["agents"]),
                                 sorted(page.evaluate("lastState.fleet.agents.map(a => a.name)")))
                page.evaluate("location.hash = '#settings/access'")
                self.assertFalse(page.locator("#v-settings").is_visible())
                p.do("asmenu"); page.locator('.pop [data-opt="group:staff"]').wait_for(); p.look("as-switch"); p.pick("group:staff")
                page.wait_for_function(ready_as("group:staff"), timeout=ANSWER)
                nav.locator("[data-view=runs]").click(); page.locator("#r-rows tr").first.wait_for(); p.look("as-runs")
                self.assertTrue(page.evaluate("can"), "staff may do something themselves")
                self.assertEqual(page.locator("#foot").inner_text(), "Read-only, refreshes every 5 seconds")
                # Nothing that changes something leaves the browser, whoever asks for it
                page.evaluate("act('cancel', {subject_key: 'vikunja:task:9101'}, 'x')")
                page.wait_for_function("document.querySelector('#toast').innerText.includes('Buttons do nothing')")
                for tried in ("fetch('/viewer/x', {method: 'POST'})", "fetch(new Request('/x', {method: 'PUT'}))",
                              "fetch('http://192.0.2.1/pane')"):
                    self.assertEqual(page.evaluate(tried + ".then(r => r.status)"), 403, tried)
                self.assertEqual(page.evaluate("(() => { try { new WebSocket('ws://192.0.2.1/'); return 1; } catch(e){ return 0; } })()"), 0)
                p.do("asmenu"); p.pick("anyone")
                page.wait_for_function(bar_as("anyone"), timeout=ANSWER); page.locator("#v-nothing").wait_for(); p.look("as-nobody")
                self.assertEqual(nav.inner_text().strip(), "")
                p.do("asmenu"); p.pick("person:alex")
                page.wait_for_function(ready_as("person:alex"), timeout=ANSWER)
                if size == WIDE:
                    self.assertIn("last here 2 hours ago", page.locator("#asb").inner_text())
                self.assertEqual({m for m, u in p.asked}, {"GET"})
                without = [u for _, u in p.asked[loads[0]:] if "/state" in u and "as=" not in u]
                p.do("asstop"); p.at("sel", "g:friends").wait_for(timeout=ANSWER)
                self.assertFalse(page.locator("#asb").count())
                self.assertEqual(without, [], "only from before View as")
                p.close()

    def test_tabs_of_limited_people(self):
        with World() as world:
            p = Page(self, world, who="jo", path="#runs")
            p.page.wait_for_function(READY)
            self.assertEqual(p.page.locator("nav.nav").inner_text().split(), ["Now", "Fleet"])
            self.assertTrue(p.page.locator("#v-now").is_visible())
            p.page.evaluate("location.hash = '#settings/access'")
            p.page.wait_for_function("!document.querySelector('#v-settings').hidden")
            self.assertFalse(p.page.locator("#tab-settings-access").is_visible() or p.page.locator("#settings-access").is_visible())
            p.close()


if __name__ == "__main__":
    unittest.main()

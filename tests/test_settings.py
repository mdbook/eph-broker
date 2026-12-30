#!/usr/bin/env python3
"""The settings file and the calls that save it: the table, the file, saving, undo and import."""
import contextlib, json, os, pathlib, re, subprocess, sys, tempfile, threading
from types import SimpleNamespace
from unittest.mock import patch

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
import settings_table as table

DOCS = (REPO / "docs" / "settings.md").read_text(encoding="utf-8")


def _documented():
    """(names, default) of every row in the tables of docs/settings.md, without the reload inventory at the end."""
    for line in DOCS.split("\n## Runtime settings and reload inventory")[0].splitlines():
        cells = re.split(r"(?<!\\)\|", line)
        if line.startswith("| `") and len(cells) >= 5:
            yield re.findall(r"`([A-Z][A-Z0-9_<>]*)`", cells[1]), cells[2].strip()


def test_every_documented_setting_is_in_the_table():
    rows = list(_documented())
    names = {name for found, _ in rows for name in found}
    assert len(names) > 300, len(names)
    missing = []
    for name in names:
        if "<" in name:                       # a placeholder in the docs stands for the names that are in the table
            shape = re.compile(re.sub("<[A-Z]+>", "[A-Z0-9_<>]+", name))
            if not any(shape.fullmatch(known) for known in table.SETTINGS):
                missing.append(name)
        elif table.find(name) is None:
            missing.append(name)
    assert not missing, sorted(missing)
    # a plain default in the docs is the default of the table
    wrong = []
    for found, default in rows:
        plain = re.fullmatch(r"`([^`]*)`", default)
        for name in found if len(found) == 1 else ():
            setting = table.find(name)
            if setting and setting.default is not None and (plain or default in ("on", "off")):
                words = plain.group(1) if plain else default
                if table.clean(setting, words) != setting.default:
                    wrong.append((name, words, setting.default))
    assert not wrong, wrong


def test_table_checks_every_type():
    def refused(name, value):
        try:
            table.clean(table.find(name), value)
        except ValueError as e:
            assert len(str(value)) < 4 or str(value) not in str(e), (name, value, str(e))
            return True
        return False

    def clean(name, value):
        return table.clean(table.find(name), value)

    assert clean("CONCURRENCY", "7") == 7 and clean("RECEIVE_DEFAULT", 1.5) == 1.5 and clean("CD_ENABLED", "on") is True
    assert clean("DISPATCH_PRIORITY", "FIFO") == "fifo" and clean("INITIAL_WINDOWS", '{"mail": 5}') == {"mail": 5}
    assert clean("OPS_HANDLE", " ops ") == "ops" and clean("GITLAB_WEB_URL", "https://git.example.com") and clean("GITLAB_WEB_URL", "") == ""
    for name, value in (("CONCURRENCY", 0), ("CONCURRENCY", 1.5), ("CONCURRENCY", True), ("CONCURRENCY", "nan"),
                        ("CONCURRENCY", None), ("TICK", 0), ("TICK", 61), ("USAGE_CAP_FIVE_HOUR_THRESHOLD", 101),
                        ("CD_ENABLED", "perhaps"), ("CD_ENABLED", None), ("DISPATCH_PRIORITY", "random"),
                        ("OPS_HANDLE", "a\nB=1"), ("OPS_HANDLE", "a\0b"), ("OPS_HANDLE", ["a"]),
                        ("GITLAB_WEB_URL", "ftp://git.example.com"), ("GITLAB_WEB_URL", "https://u:pw@git.example.com"),
                        ("GENERAL_REPO", "relative/dir"), ("GENERAL_REPO", "/srv/../etc"),
                        ("LAUNCHER_LEASE_PATTERN", "("), ("INITIAL_WINDOWS", "[]"), ("model_denylist", [""]),
                        ("routes", {}), ("windows", {"a": float("nan")})):
        assert refused(name, value), (name, value)
    assert table.find("CODE_CHANGE_GIT_NAME").where == "work" and table.find("BROKER_MODULE_MAIL_CMD").where == "run"
    for name in ("<ROW>_GIT_NAME", "NO_SUCH_SETTING", "LD_PRELOAD", "PATH", "", None, 5, "constraints", "constraints.nope"):
        assert table.find(name) is None, name


def test_what_protects_the_host_is_refused_by_name():
    for name in ("GITLAB_PUSH_TOKEN_ENV", "BROKER_READ_TOKENS", "VIKUNJA_TOKEN", "WORKTREES_ROOT", "ROUTES_PATH", "APPROVED_PROMPTS",
                 "PROMPTS_DIR", "WORKER_SANDBOX", "WORKER_SANDBOX_HIDE", "WORKER_ENV_PASSTHROUGH", "EXEC_GATE", "EXEC_GATE_COMMAND",
                 "WORKER_COMMANDS_UNBLOCKED", "EXTRA_SECRET_FILE_GLOBS", "EPH_GATE_NONSECRET_PATHS", "EPH_GATE_TEST_COMMANDS",
                 "BROKER_HMAC_MODE", "BROKER_ACTIONS_PROXY_HEADER", "BROKER_STREAM_USER_HEADER", "BROKER_AUTH_MODE",
                 "BROKER_ACCESS_ADMIN", "BROKER_ACCESS_FILE", "BROKER_MCP_SH", "BROKER_MODULE_MAIL_UPSTREAM", "HERMES_BIN",
                 "GENERAL_SETTING_SOURCES", "REPO_PUSH_BROAD_CRED_ENABLED", "FLEETCTL_REQUIRE_GATE", "BIND_HOST",
                 "capabilities", "provenance", "inbox-accounts"):
        assert table.problem(name, "x").startswith("can only be changed on the host"), name
    # whatever its place, a name that ends like a secret, a program or a program's file is never for the page
    for name, setting in table.SETTINGS.items():
        if re.search(r"_(TOKEN|SECRET|PASSWORD|KEY)_ENV$|^BROKER_\w*_TOKENS$|_(CMD|BIN|SH|WRAPPER|UPSTREAM|ZBUS|ZBUS_ENV)$|SANDBOX|^EXEC_GATE", name):
            assert table.on_host(setting), name


def test_live_in_the_table_is_what_a_reload_changes():
    import test_config
    import runtime_settings
    with test_config._live_broker() as (broker, _):
        parsers = broker.runtime_settings.parsers
    table_live = {name for name, s in table.SETTINGS.items() if s.live and table.in_environment(name)}
    assert table_live == set(parsers), (sorted(table_live - set(parsers)), sorted(set(parsers) - table_live))
    for name in table_live:                   # and the default is one the reload takes
        setting = table.SETTINGS[name]
        if setting.default not in (None, "") and name != "WORKER_SANDBOX":
            parsers[name](table.as_text(setting.default))


# ---------------------------------------------------------------- the file, saving, undo and import, in one process

@contextlib.contextmanager
def _page(text=None, start_check="", **old):
    """A running broker with its own folder and settings file: .save(), .undo(), .view() and so on, as the page calls them.
    `old` are more files in the folder by their name. The start check is a stub, but for one test of its own."""
    import test_config
    import access_file, repo_catalog, routing, routing_overrides, settings_edit, settings_file, settings_import, site_env
    page = SimpleNamespace(edit=settings_edit, file=settings_file.FILE, notes=[], checked=[], overrides=None)
    with test_config._live_broker() as (broker, broker_json):
        import app
        folder = pathlib.Path(app.CONFIG_DIR)
        page.broker, page.folder, page.broker_json, page.path = broker, folder, broker_json, folder / "settings.json"
        for name, content in old.items():
            (folder / (name + (".conf" if name == "site" else ".json")).replace("_", "-")).write_text(
                content if isinstance(content, str) else json.dumps(content))
        if text is not None:
            page.path.write_text(text)
        overrides = page.overrides = routing_overrides.RoutingOverrides(str(folder / "routing-overrides.json"))
        page.act = lambda do, body, roles=True, user="kim": do(broker, body, user, roles)
        page.save = lambda given=None, reset=(), revision=None, **kw: page.act(settings_edit.save, {
            "set": given or {}, "reset": list(reset), "revision": page.file.revision if revision is None else revision}, **kw)
        page.undo = lambda **kw: page.act(settings_edit.undo, {"revision": page.file.revision}, **kw)
        page.view = lambda: settings_edit.view(broker)
        page.one = lambda name: next(s for s in page.view()["settings"] if s["name"] == name)
        page.preview = lambda: settings_import.preview(broker)
        page.take = lambda body, **kw: page.act(settings_import.save, body, **kw)

        def check(values):
            page.checked.append(values)
            return start_check(values) if callable(start_check) else start_check

        keep = {k: getattr(page.file, k) for k in ("path", "loaded", "values", "doc", "revision", "problem", "_raw")}
        try:
            with patch.object(settings_edit, "start_problem", check), patch("routing_overrides.OVERRIDES", overrides), \
                    patch.object(site_env, "SITE_ENV", str(folder / "site.conf")), \
                    patch.object(routing, "ROUTES_PATH", str(folder / "routes.json")), patch.dict(os.environ), \
                    patch.object(repo_catalog, "ALIASES_FILE", str(folder / "repo-aliases.json")), \
                    patch.object(access_file.LOG, "write", lambda who, what, **more: page.notes.append((who, what, more))), \
                    patch.object(settings_edit.config_paths, "config_dir", lambda: str(folder)):
                os.environ.pop("ROUTES_PATH", None)
                for k, v in dict(path=str(page.path), values=None, doc={}, revision="", problem="", _raw=None).items():
                    setattr(page.file, k, v)
                broker.config.reload()
                yield page
        finally:
            for k, v in keep.items():
                setattr(page.file, k, v)


def test_save_is_checked_written_and_live():
    import app
    with _page() as page:
        assert page.view()["file"]["state"] == "missing" and page.one("CONCURRENCY")["source"] == "default"
        before = app.CONCURRENCY, page.broker.adapter.max_turns, page.broker.adapter.max_turns_by_capability
        code, out = page.save({"CONCURRENCY": "3", "constraints.max_turns": 44, "constraints.max_turns_by_capability": {"code": 70},
                               "CD_ENABLED": True, "FLEET_ASSIGNEE": "worker", "windows": {"receive": {"alert": 7}}})
        assert code == 200 and out["changed"] == sorted(out["changed"]) and out["restart"] == ["FLEET_ASSIGNEE"], out
        saved = json.loads(page.path.read_text())
        assert saved["version"] == 1 and saved["settings"]["CONCURRENCY"] == 3, "a number is saved as a number"
        assert page.path.stat().st_mode & 0o777 == 0o600
        import sandbox
        assert str(page.folder) in sandbox.hidden_paths(), "no worker can read or change it"
        import cd, coalescer
        assert app.CONCURRENCY == page.broker.semaphore.limit == 3 and cd.enabled() and coalescer.RECEIVE_WINDOWS["alert"] == 7
        assert page.broker.adapter.max_turns == 44 and page.broker.adapter.max_turns_by_capability == {"inbox": 15, "code": 70}
        one = page.one("CONCURRENCY")
        assert (one["value"], one["source"], one["default"], one["restart"], one["live"]) == (3, "settings.json", 5, False, True)
        one = page.one("FLEET_ASSIGNEE")
        assert (one["value"], one["source"], one["default"], one["restart"]) == ("worker", "settings.json", "eph", True)
        assert page.checked[-1] == saved["settings"], "the start check got what is saved"
        who, what, more = page.notes[-1]
        assert (who, what) == ("person:kim", "settings saved") and more["changes"]["CONCURRENCY"] == {"before": None, "after": "3"}
        assert page.save(reset=["CONCURRENCY", "constraints.max_turns", "constraints.max_turns_by_capability", "windows"])[0] == 200
        assert (app.CONCURRENCY, page.broker.adapter.max_turns, page.broker.adapter.max_turns_by_capability) == before
        assert coalescer.RECEIVE_WINDOWS["alert"] == coalescer.BUILT_IN_WINDOWS["RECEIVE_WINDOWS"]["alert"]


def test_comments_stay():
    text = '{"_why": "ours", "version": 1, "settings": {"_note": "asked by sam", "CONCURRENCY": 2}}'
    with _page(text) as page:
        assert page.save({"MAX_COMPLETED": 9})[0] == 200
        saved = json.loads(page.path.read_text())
        assert saved["_why"] == "ours" and saved["settings"] == {"_note": "asked by sam", "CONCURRENCY": 2, "MAX_COMPLETED": 9}


def test_a_refused_save_writes_nothing():
    with _page() as page:
        code, out = page.save({"CONCURRENCY": 0, "TICK": "x", "NO_SUCH": 1, "MAX_COMPLETED": 9})
        assert code == 400 and set(out["errors"]) == {"CONCURRENCY", "TICK", "NO_SUCH"}, out
        # what only the broker's own parsers know, each with the name of its field
        for name, value in (("CODE_REPO_RUNNERS", "/srv/git/app=typo"), ("ROW_CONCURRENCY", "Code=1"), ("ISSUE_REPO_MAP", "nonsense"),
                            ("CODE_REPO_ALLOWLIST", "relative"), ("CODE_CHANGE_BACKEND", "no-such-backend"),
                            ("constraints.max_turns_by_capability", {"code": 0}), ("constraints.model_prices", {"m": {}}),
                            ("windows", {"initial": {"alert": -1}}), ("rows", {"no-such-row": {}}),
                            ("row_concurrency", {"code": -1}), ("repo_model_pins", {"a/b": "no-such-model"}),
                            ("cd-tier", {"full_patterns": ["x"]}), ("deploy-paths", {"a/b": 1}), ("repo-aliases", {"a/b": "x"})):
            code, out = page.save({name: value, "MAX_COMPLETED": 9})
            assert code == 400 and name in out["errors"], (name, out)
        for body in ({"set": []}, {"reset": "x"}, {"set": {"TICK": 1}, "reset": ["TICK"]}, {"set": {}, "more": 1}, {"reset": [1]}):
            assert page.act(page.edit.save, {"revision": "", **body})[0] == 400, body
        assert not page.path.exists() and not page.notes and not page.checked
    with _page(start_check=lambda v: "route 'x': prompt not signed" if "routes" in v else "") as page:
        code, out = page.save({"routes": [{"id": "x"}], "MAX_COMPLETED": 9})
        assert code == 400 and "would not start" in out["errors"]["routes"] and not page.path.exists()


def test_host_only_and_service_settings_are_refused():
    import site_env
    host = [n for n, s in table.SETTINGS.items() if table.on_host(s) and "<" not in n]
    with _page() as page, patch.object(site_env, "SERVICE", site_env.SERVICE | {"TICK"}), \
            patch.dict(site_env.SERVICE_ENV, {"TICK": "2"}), patch.dict(os.environ, {"TICK": "2"}):
        code, out = page.save({**dict.fromkeys(host, "1"), "BROKER_MODULE_AGENTS_CMD": "sh"})
        assert code == 400 and set(out["errors"]) == {*host, "BROKER_MODULE_AGENTS_CMD"}
        assert all("only be changed on the host" in why for why in out["errors"].values())
        assert "only be changed on the host" in page.save(reset=["WORKER_SANDBOX"])[1]["errors"]["WORKER_SANDBOX"]
        assert page.save({"TICK": 3})[1]["errors"] == {"TICK": page.edit.IN_SERVICE}
        one = page.one("TICK")
        assert (one["value"], one["source"], one["service"]) == (2, "service", page.edit.IN_SERVICE)
        os.environ["ROUTES_PATH"] = "/srv/routes.json"
        assert "ROUTES_PATH" in page.save({"routes": []})[1]["errors"]["routes"]
        assert not page.path.exists()


def test_who_gets_in_needs_the_right_to_manage_access():
    with _page() as page:
        code, out = page.save({"BROKER_ACTIONS_GROUP": "everybody", "MAX_COMPLETED": 9}, roles=False)
        assert code == 400 and set(out["errors"]) == {"BROKER_ACTIONS_GROUP"} and not page.path.exists()
        assert page.save({"BROKER_ACTIONS_GROUP": "ops"})[0] == 200
        assert "BROKER_ACTIONS_GROUP" in page.undo(roles=False)[1]["errors"], "undo is no way around it"


def test_two_savers():
    with _page() as page:
        seen = page.file.revision
        assert page.save({"MAX_COMPLETED": 9}, revision=seen, user="kim")[0] == 200
        code, out = page.save({"CONCURRENCY": 2}, revision=seen, user="sam")
        assert code == 409 and out["last"]["who"] == "kim" and "kim saved" in out["error"] and out["revision"] == page.file.revision
        assert json.loads(page.path.read_text())["settings"] == {"MAX_COMPLETED": 9}
        # by hand counts too, also when it happens during the checks
        seen, by_hand = page.file.revision, '{"version": 1, "settings": {"MAX_COMPLETED": 11}}'
        page.path.write_text(by_hand)
        assert page.save({"CONCURRENCY": 2}, revision=seen)[0] == 409
        page.file.load()
        with patch.object(page.edit, "start_problem", lambda values: page.path.write_text(by_hand + "\n") and page.file.load() and ""):
            assert page.save({"CONCURRENCY": 2})[0] == 409
        assert page.path.read_text() == by_hand + "\n"
        # many at once with the same revision: one wins
        page.file.load()
        codes, seen = [], page.file.revision
        threads = [threading.Thread(target=lambda n=n: codes.append(page.save({"CONCURRENCY": n}, revision=seen)[0])) for n in range(1, 7)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert sorted(codes) == [200] + [409] * 5, codes


def test_undo_goes_back_step_by_step():
    import app
    with _page() as page:
        first = app.CONCURRENCY
        for n in (2, 3, 2):
            assert page.save({"CONCURRENCY": n}, user="user-%d" % n)[0] == 200
        assert [u["who"] for u in page.view()["undo"]] == ["user-2", "user-3", "user-2"]
        assert "before" not in page.view()["undo"][0]
        for expected in (3, 2, first):
            assert page.undo()[0] == 200 and app.CONCURRENCY == expected
        assert not page.path.exists(), "before the first save there was no file"
        assert page.undo()[0] == 409 and page.notes[-1][1] == "settings undone"
        page.save({"CONCURRENCY": 2})
        page.path.write_text('{"version": 1, "settings": {"CONCURRENCY": 4}}')
        page.file.load()
        code, out = page.undo()
        assert code == 409 and "by hand" in out["error"] and json.loads(page.path.read_text())["settings"] == {"CONCURRENCY": 4}
        assert page.act(page.edit.undo, {"revision": "old"})[0] == 409
        for n in range(1, 26):
            page.save({"MAX_COMPLETED": n})
        assert len(page.file.saves()) == 20


BROKEN = ("", "{", '{"version": 1, "settings": {"CONCURRENCY": 4', "[]", '{"settings": {}}', '{"version": 2, "settings": {}}',
          '{"version": true, "settings": {}}', '{"version": 1}', '{"version": 1, "settings": [], "x": 1}',
          '{"version": 1, "settings": {"CONCURRENCY": 4, "CONCURRENCY": 5}}', '{"version": 1, "settings": {"TICK": NaN}}',
          '{"version": 1, "settings": {"NO_SUCH": 4}}', '{"version": 1, "settings": {"WORKER_SANDBOX": "off"}}',
          '{"version": 1, "settings": {"CONCURRENCY": 0}}', '{"version": 1, "settings": {"hold_labels": [{}]}}', "[" * 100000)


def test_a_broken_file_keeps_the_last_good_settings():
    import app
    import logging
    with _page() as page:
        page.save({"CONCURRENCY": 3})
        good = page.path.read_text()
        assert pathlib.Path(page.file.copy).read_text() == good
        for text in BROKEN:
            page.path.write_text(text)
            with patch.object(logging.getLogger("eph-broker.settings"), "error") as error:
                page.broker.config.reload()
                assert error.called or text != BROKEN[0], text[:60]
            assert app.CONCURRENCY == 3 and page.view()["file"]["state"] == "broken" and page.file.problem, text[:60]
            assert page.save({"CONCURRENCY": 2})[0] == 409 and page.path.read_text() == text
            assert pathlib.Path(page.file.copy).read_text() == good
        code, out = page.undo()
        assert code == 200 and page.path.read_text() == good and page.view()["file"]["state"] == "ok", out
        assert page.undo()[0] == 200 and not page.path.exists(), "and the save before it can still be undone"
        assert not os.path.exists(page.file.copy), "a copy of a file that is gone must not come back"
    with _page() as page:                   # the first file is broken: the older ones go on
        before = app.CONCURRENCY
        page.path.write_text("{")
        page.broker.config.reload()
        assert app.CONCURRENCY == before and page.undo()[0] == 409 and page.path.read_text() == "{"
        # a file that is well-formed but that the broker can't use is no good copy either
        page.path.write_text('{"version": 1, "settings": {"CONCURRENCY": 2, "CODE_CHANGE_BACKEND": "no-such-backend"}}')
        page.broker.config.reload()
        shown = page.view()["file"]
        assert app.CONCURRENCY == before and shown["state"] == "refused" and "CODE_CHANGE_BACKEND" in shown["refused"]
        assert not os.path.exists(page.file.copy)


def test_no_secret_is_shown_saved_or_logged():
    secret, upper, login = "synthetic-value-of-a-token", "SYNTHETIC1VALUE2", "https://bot:synthetic-pw@git.example.com/x"
    with _page(site="GITLAB_PUSH_TOKEN_ENV=PUSH_TOKEN\nCODEX_BIN=run --key %s\nBROKER_READ_TOKENS=%s\nHERMES_BIN=%s\n"
                    "OPS_HANDLE=%s\n" % (secret, upper, login, login)) as page:
        os.environ.update(PUSH_TOKEN=secret, VIKUNJA_TOKEN="synthetic-tracker-token")
        text = json.dumps(page.view())
        for word in (secret, upper, "synthetic-pw", "synthetic-tracker-token"):
            assert word not in text, word
        assert page.one("GITLAB_PUSH_TOKEN_ENV")["secrets"] == {"PUSH_TOKEN": True} and page.one("VIKUNJA_TOKEN")["set"]
        assert page.one("GITHUB_TOKEN_ENV")["secrets"] == {"GITHUB_TOKEN": bool(os.environ.get("GITHUB_TOKEN"))}
        for name, value in (("OPS_HANDLE", secret), ("GITLAB_WEB_URL", login), ("DASH_INSTANCE_NAME", login),
                            ("rows", {"code": {"model_pin": "x" + secret}}), ("DASH_INSTANCE_NAME", "https://%s@x.example.com" % secret)):
            code, out = page.save({name: value})
            assert code == 400 and "secret" in out["errors"][name] and secret not in json.dumps(out), (name, out)
        with patch.object(page.edit, "start_problem", lambda v: "bad value " + secret):
            assert secret not in json.dumps(page.save({"MAX_COMPLETED": 9})[1])
        # one that is only known as a secret later is hidden in the log too
        page.save({"DASH_INSTANCE_NAME": "synthetic-later-one"})
        os.environ["LATER_TOKEN"] = "synthetic-later-one"
        page.save({"DASH_INSTANCE_NAME": "x"})
        assert "synthetic-later-one" not in json.dumps(page.notes[-1])
        assert page.edit.hide("ssh://git@git.example.com/x") == "ssh://git@git.example.com/x"


def test_import_shows_conflicts_and_changes_no_older_file():
    import app
    route = {"id": "x"}
    with _page(site="CONCURRENCY=7\nMAX_COMPLETED=5\nWORKER_SANDBOX=off\nTICK=nope\nNO_SUCH=1\n", routes={"_": "x", "routes": [route]},
               routing_overrides={"row_concurrency": {"code": 1}, "trusted_creators": ["kim"]}) as page:
        page.broker_json.write_text(json.dumps({"settings": {"CONCURRENCY": 4}, "constraints": {"max_turns": 33, "nope": 1},
                                                "capabilities": {}, "model_denylist": ["big"]}))
        page.broker.config.reload()
        older = {p: p.read_bytes() for p in [page.broker_json, *page.folder.iterdir()]}
        code, out = page.preview()
        items = {i["name"]: i for i in out["items"]}
        assert code == 200 and set(items) == {"CONCURRENCY", "MAX_COMPLETED", "constraints.max_turns", "model_denylist", "routes",
                                              "row_concurrency", "trusted_creators"}, items
        assert items["CONCURRENCY"] == {"name": "CONCURRENCY", "conflict": True, "pick": "broker.json", "choices": [
            {"source": "broker.json", "value": 4}, {"source": "site.conf", "value": 7}]}
        assert not items["MAX_COMPLETED"]["conflict"] and items["routes"]["choices"][0]["value"] == [route]
        skipped = {s["name"]: s["why"] for s in out["skipped"]}
        assert set(skipped) == {"WORKER_SANDBOX", "TICK", "NO_SUCH", "constraints.nope", "capabilities"}
        ask = {"revision": out["revision"], "hash": out["hash"]}
        assert not page.path.exists(), "a preview writes nothing"
        assert page.take({**ask, "hash": "old"})[0] == 409
        assert page.take({**ask, "choices": {"CONCURRENCY": "routes.json"}})[0] == 400
        assert page.take({**ask, "choices": {"TICK": "site.conf"}})[0] == 400
        # without a choice nothing changes for the broker, with one it does
        assert app.CONCURRENCY == 4 and page.take({**ask, "choices": {"routes": None}})[0] == 200 and app.CONCURRENCY == 4
        assert "routes" not in page.file.values and page.file.values["row_concurrency"] == {"code": 1}
        assert page.notes[-1][1] == "settings imported"
        out = page.preview()[1]
        items = {i["name"]: i for i in out["items"]}
        assert set(items) == {"CONCURRENCY", "routes"} and items["CONCURRENCY"]["pick"] == "settings.json"
        assert page.take({"revision": out["revision"], "hash": out["hash"], "choices": {"CONCURRENCY": "site.conf"}})[0] == 200
        assert app.CONCURRENCY == 7 and {p: p.read_bytes() for p in older} == older
        ask = page.preview()[1]
        (page.folder / "site.conf").write_text("CONCURRENCY=8\n")
        assert page.take({"revision": ask["revision"], "hash": ask["hash"]})[0] == 409, "an older file changed since"
        (page.folder / "routes.json").write_text("{")
        assert page.preview()[0] == 409


def test_overrides_come_from_the_file_and_the_card_saves_there():
    import repo_catalog
    with _page(routing_overrides={"row_concurrency": {"code": 1}, "trusted_creators": ["kim"]}, repo_aliases={"a/old": {}}) as page:
        assert page.overrides.reload() == {"row_concurrency": {"code": 1}, "trusted_creators": ["kim"]}
        page.save({"row_concurrency": {"code": 2}, "repo-aliases": {"a/new": {"aliases": ["n"]}}})
        assert page.overrides.reload() == {"row_concurrency": {"code": 2}, "trusted_creators": ["kim"]}
        assert list(repo_catalog._load_aliases()) == ["a/new"]
        old = (page.folder / "routing-overrides.json").read_bytes()
        assert page.overrides.edit(rows={"code": {"pin": True}}, row_concurrency={"code": None}, who="sam") == ["code.pin:True", "cap.code:default"]
        assert page.file.values["rows"] == {"code": {"pin": True}} and page.file.values["row_concurrency"] == {}
        assert page.overrides.reload()["row_concurrency"] == {} and page.view()["undo"][0]["who"] == "sam"
        assert (page.folder / "routing-overrides.json").read_bytes() == old
        page.path.write_text("{")
        try:
            page.overrides.edit(rows={"code": {"pin": False}})
            raise AssertionError("saved over a broken file")
        except ValueError:
            assert page.path.read_text() == "{"


def test_a_folder_that_cannot_be_written():
    with _page() as page:
        with patch.object(page.file, "writable", lambda: False):
            assert page.save({"MAX_COMPLETED": 9})[0] == 409 and not page.view()["file"]["writable"]
        with patch("settings_file.os.replace", side_effect=OSError("full")):
            assert page.save({"MAX_COMPLETED": 9})[0] == 409
        assert not page.path.exists() and page.file.values is None and not [p for p in page.folder.iterdir() if ".settings-" in p.name]


# ---------------------------------------------------------------- a real start, each in its own process

def _start(folder, code, **env):
    full = {"PATH": os.environ.get("PATH", ""), "HOME": str(folder), "PYTHONPATH": str(REPO), "CONFIG_DIR": str(folder),
            "BROKER_PROVENANCE_PATH": str(REPO / "tests/fixtures/provenance.test.json"), "TMPDIR": str(folder), "WORKER_SANDBOX": "off", **env}
    return subprocess.run([sys.executable, "-c", code], env=full, cwd=str(folder), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          encoding="utf-8", timeout=120)


# what a reload can change, after a start and a reload without a settings.json
STATE = """
import json, os, app, coalescer, routing, site_env
b = app.Broker()
AFTER
b.config.reload()
rs = b.runtime_settings
show = lambda v: sorted(map(str, v)) if isinstance(v, (set, frozenset)) else str(v)
rows = {r.row_key: str(r.effective_template()) for r, _ in rs.rows.values()}
env = {n: table.clean(table.find(n), v) if v is not None else table.find(n).default for n, v in ((n, os.environ.get(n)) for n in rs.parsers)} \
    if (table := __import__("settings_table")) else {}
print(json.dumps([{n: show(getattr(*t)) for n, t in rs.targets.items()}, rows, env, coalescer.INITIAL_WINDOWS, coalescer.RECEIVE_WINDOWS,
    {n: getattr(b.adapter, n) for n in rs.constraint_defaults}, b.liveness.progress_timeout, site_env.CONFIG.get("model_denylist", [])]))
"""
CHANGED = {"CONCURRENCY": 2, "TICK": 3, "CD_ENABLED": True, "WORKER_TRY_LIMIT": 9, "ISSUE_REPO_MAP": "a/b=/srv/a",
           "CODE_REPO_ALLOWLIST": "/srv/a", "MR_REVIEW_FULL_PATHS": "x/*", "MR_REVIEW_QUICK_PATHS": "y/*", "REPO_WEAK_NAMES": "z",
           "EVENTS_WEBHOOK_KINDS": "", "CODE_CHANGE_PIN": True, "CODE_CHANGE_ADAPTER": "codex", "CODE_TEST_RUNNER": "none",
           "INITIAL_WINDOWS": {"alert": 50}, "windows": {"receive": {"alert": 51}}, "model_denylist": ["big"],
           "constraints.max_turns": 77, "constraints.max_turns_by_capability": {"code": 78}, "constraints.wall_clock_s": 9000,
           "DISPATCH_PRIORITY": "fifo", "NATIVE_FALLBACK_MODEL": "claude-other"}


def test_settings_count_from_the_start_and_go_away_without_a_restart():
    with tempfile.TemporaryDirectory() as d:
        folder = pathlib.Path(d)
        (folder / "site.conf").write_text("CONCURRENCY=8\nTICK=4\nREPO_DENY=a/x\n")
        (folder / "constraints.json").write_text('{"max_turns_by_capability": {"read": 5}}')
        without = _start(folder, STATE.replace("AFTER", ""), TICK="5")
        assert without.returncode == 0, without.stderr
        (folder / "settings.json").write_text(json.dumps({"version": 1, "settings": CHANGED}))
        with_file = _start(folder, STATE.replace("AFTER", ""), TICK="5")
        assert with_file.returncode == 0, with_file.stderr
        now = json.loads(with_file.stdout)
        assert now[0]["CONCURRENCY"] == "2" and now[0]["TICK"] == "5.0", "over site.conf, under the service"
        assert now[2]["REPO_DENY"] == "a/x" and now[5]["max_turns_by_capability"] == {"inbox": 15, "code": 78}
        assert now[3]["alert"] == 50 and now[4]["alert"] == 51 and now[7] == ["big"]
        gone = _start(folder, STATE.replace("AFTER", "os.unlink(site_env.SAVED.path)"), TICK="5")
        assert gone.returncode == 0, gone.stderr
        for one, other in zip(json.loads(gone.stdout), json.loads(without.stdout)):
            assert one == other, {k: (one[k], other[k]) for k in one if one[k] != other[k]} if isinstance(one, dict) else (one, other)


def test_without_the_file_nothing_is_different():
    probe = "import site_env, json; print(json.dumps([site_env.CONFIG, site_env.CONFIG is site_env.BROKER_DOC, sorted(site_env.SAVED_AT_START)]))"
    with tempfile.TemporaryDirectory() as d:
        folder = pathlib.Path(d)
        (folder / "broker.json").write_text('{"settings": {"CONCURRENCY": 4}, "hold_labels": ["wait"]}')
        run = _start(folder, probe)
        assert run.returncode == 0, run.stderr
        assert json.loads(run.stdout) == [{"settings": {"CONCURRENCY": 4}, "hold_labels": ["wait"]}, True, []]
        _start(folder, "import app; app.Broker().config.reload(); app.site_env.SAVED.keep_copy()")
        assert not [p.name for p in folder.iterdir() if p.name.startswith("settings.json")], "no file is made on its own"
    with _page(site="MAX_COMPLETED=5\n") as page:
        page.view(), page.preview()
        assert not [p.name for p in page.folder.iterdir() if p.name.startswith("settings.json")]


def test_a_start_with_a_broken_file():
    probe = "import site_env; print(site_env.os.environ['CONCURRENCY'], bool(site_env.SAVED.problem))"
    with tempfile.TemporaryDirectory() as d:
        folder = pathlib.Path(d)
        (folder / "settings.json").write_text('{"version": 1, "settings": {"CONCUR')
        run = _start(folder, probe)
        assert run.returncode and "BrokerConfigError" in run.stderr and "settings.json is broken" in run.stderr
        (folder / "settings.json.last-good").write_text('{"version": 1, "settings": {"CONCURRENCY": 6}}')
        run = _start(folder, probe)
        assert run.stdout.split() == ["6", "True"] and "the last good copy counts" in run.stderr, run.stderr


def test_the_start_check_is_a_real_start():
    code = """
import json, sys, settings_edit
print(json.dumps([settings_edit.start_problem(v) for v in json.load(open("tries.json"))]))
"""
    with tempfile.TemporaryDirectory() as d:
        folder = pathlib.Path(d)
        route = {"id": "mine", "match": {"label": "eph:mine"}, "prompt": "mine/unsigned", "capability": "code", "repo": "/srv/a"}
        (folder / "tries.json").write_text(json.dumps([
            None, {"CONCURRENCY": 3}, {"CODE_REPO_ALLOWLIST": "/srv/a", "routes": [route]}, {"BROKER_MODULES": "nothing_there"},
            {"LAUNCHER_BACKEND": "fleet"}]))
        run = _start(folder, code)
        assert run.returncode == 0, run.stderr
        none, fine, routes, modules, fleet = json.loads(run.stdout)
        assert none == fine == "" and "mine" in routes and "BROKER_MODULE_NOTHING_THERE" in modules and fleet, run.stdout
        assert not (folder / "settings.json").exists()


# ---------------------------------------------------------------- the requests

def test_requests_with_and_without_rules():
    import test_access
    person = test_access.person
    with _page() as page:
        ask = {"revision": "", "set": {"MAX_COMPLETED": 9}}
        with test_access.Broker(BROKER_ACCESS_ADMIN="person:kim") as web:
            web.fake.config, web.fake.runtime_settings = page.broker.config, page.broker.runtime_settings
            # without rules: only the emergency admins, with the proxy's secret; the actions group is not enough
            for headers in ({}, person("ops", "sam"), {k: v for k, v in person("ops", "kim").items() if "Secret" not in k},
                            {**person("ops", "kim"), "X-Broker-Proxy-Secret": "wrong-synthetic-secret"}):
                for method, path in (("GET", "/actions/setup"), ("GET", "/actions/setup-import"), ("POST", "/actions/setup"),
                                     ("POST", "/actions/setup-undo"), ("POST", "/actions/setup-import")):
                    assert web.code(path, headers, method=method, body=ask) == 403, (path, headers)
            kim = person("x", "kim")
            assert web.code("/actions/setup", {**kim, "X-Broker-Action": "0"}, method="POST", body=ask) == 403
            assert web.code("/actions/setup", {**kim, "Sec-Fetch-Site": "cross-site"}, method="POST", body=ask) == 403
            with patch.dict(os.environ, {"BROKER_ACTIONS_ENABLED": "0"}):
                assert web.code("/actions/setup", kim) == web.code("/actions/setup", kim, method="POST", body=ask) == 404
            assert not page.path.exists()
            code, raw, _ = web.open("/actions/setup", kim, method="POST", body=ask)
            assert code == 200 and json.loads(raw)["changed"] == ["MAX_COMPLETED"], raw
            shown = json.loads(web.open("/actions/setup", kim)[1])
            assert shown["undo"][0]["who"] == "kim" and shown["revision"] == json.loads(raw)["revision"]
            assert [(n["who"], n["what"]) for n in web.log()] == [("person:kim", "settings saved")]
            assert web.code("/actions/setup-undo", kim, method="POST", body={"revision": shown["revision"]}) == 200
        rules = {**test_access.FILE, "roles": [*test_access.FILE["roles"], {"id": "setup", "may": ["broker.setup"]}],
                 "rules": [*test_access.FILE["rules"], {"group": "setters", "role": "setup"}]}
        with test_access.Broker(rules) as web:
            web.fake.config, web.fake.runtime_settings = page.broker.config, page.broker.runtime_settings
            assert web.code("/actions/setup", person("staff")) == 403 and web.code("/actions/setup", person("setters")) == 200
            code, raw, _ = web.open("/actions/setup", person("setters"), method="POST",
                                    body={"revision": "", "set": {"BROKER_ACTIONS_GROUP": "setters"}})
            assert code == 400 and "broker.roles" in json.loads(raw)["errors"]["BROKER_ACTIONS_GROUP"]
            assert web.code("/actions/setup", person("keepers"), method="POST",
                            body={"revision": "", "set": {"BROKER_ACTIONS_GROUP": "keepers"}}) == 200


def test_only_admin_has_broker_setup():
    import access
    assert [name for name, may in access.BUILT_IN.items() if "broker.setup" in may] == ["admin"]
    assert "broker.setup" not in access.READING


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_") and callable(test):
            test()
            print("ok", name)

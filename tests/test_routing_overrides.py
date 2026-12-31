#!/usr/bin/env python3
"""routing_overrides.py self-tests: hot-reloadable routing overrides.

stdlib assert only, same runner shape as test_routes.py/test_notify.py. Fixtures only: no harness or
notification subprocess runs here.
"""
import json
import os
import pathlib
import sys
import tempfile
import threading
from dataclasses import replace
from unittest.mock import patch
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
os.environ["BROKER_SITE_ENV"] = os.path.join(HERE, "fixtures", "site.test.conf")
os.environ["BROKER_CONFIG"] = os.path.join(HERE, "fixtures", "broker.test.json")
os.environ["BROKER_PROVENANCE_PATH"] = os.path.join(HERE, "fixtures", "provenance.test.json")
import site_env  # noqa: F401

import coalescer
import label_row  # noqa: F401
import notify
import routing
import unittest
import routing_overrides
from adapters import cc

PASS = []


def ok(name):
    PASS.append(name); print(f"  PASS  {name}")


def save(path, data):
    # Atomic replacement also exercises inode detection, without sleeps/mtime assumptions.
    next_path = path.with_suffix(".next")
    next_path.write_text(json.dumps(data))
    next_path.replace(path)


def test_adapter_override_warns_once_without_current_commit_proof():
    with _Overrides() as (path, loader), patch.object(routing_overrides.log, 'warning') as warning:
        loader.set_commit_canary_check(lambda harness: harness == 'cc')
        save(path, {'rows': {'code': {'adapter': 'codex'}}})
        loader.reload()
        warning.assert_called_once()
        assert warning.call_args.args[1:] == ('code', 'codex')
        assert 'no passing commit canary' in warning.call_args.args[0]
        assert loader.reload()['rows']['code']['adapter'] == 'codex'  # warn only, not an admission block
        loader.reload(force=True)
        assert warning.call_count == 1
        save(path, {'rows': {'code': {'adapter': 'cc'}}})
        loader.reload()
        assert warning.call_count == 1  # matching passing receipt suppresses the warning
        loader.set_commit_canary_check(lambda harness: False)
        save(path, {'rows': {'code': {'adapter': 'codex'}}})
        loader.reload()
        assert warning.call_count == 2
        save(path, {})  # removing an override also changes the effective harness
        loader.reload()
        assert warning.call_count == 3
    ok('adapter changes warn once without current commit proof, including removal; never block or warn on reload noise')


def test_initial_adapter_warning_waits_for_persisted_proof_checker():
    with _Overrides() as (path, loader), patch.object(routing_overrides.log, 'warning') as warning:
        save(path, {'rows': {'code': {'adapter': 'codex'}}})
        loader.reload()
        assert not warning.called
        loader.set_commit_canary_check(lambda harness: True)
        assert not warning.called
        assert loader._pending_canary_warnings == {}
    ok('initial adapter warning waits until persisted commit receipts are available')


class _Overrides:
    """Fresh RoutingOverrides backed by a tmp file, patched module-wide for one test block (the same
    substitutions the old pytest `overrides` fixture made): restores routing_overrides.OVERRIDES,
    routing.resolve_model and cc._backend_entry on exit. Use as `with _Overrides() as (path, loader):`."""
    def __enter__(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = pathlib.Path(self._tmp.name) / "routing.json"
        self.loader = routing_overrides.RoutingOverrides(str(self.path))
        self._old = (routing_overrides.OVERRIDES, routing.resolve_model, cc._backend_entry)
        routing_overrides.OVERRIDES = self.loader
        routing.resolve_model = lambda agent: "claude-test"
        cc._backend_entry = lambda name: {
            "kind": "cloud", "model": "test", "base_url": "https://example.com"
        } if name == "test-backend" else None
        return self.path, self.loader

    def __exit__(self, *a):
        routing_overrides.OVERRIDES, routing.resolve_model, cc._backend_entry = self._old
        self._tmp.cleanup()


class _Env:
    """Set env vars for one block, restore (or unset) after."""
    def __init__(self, **kw):
        self.kw = kw

    def __enter__(self):
        self.old = {k: os.environ.get(k) for k in self.kw}
        os.environ.update(self.kw)

    def __exit__(self, *a):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_write_grant_codex_fallback_spec():
    with _Overrides():
        route = replace(routing._INFRA_ROW, adapter="codex", backend="test-backend", model="claude-test")
        with _Env(EPH_WRITE_GRANT_CODEX_FALLBACK=""):
            assert routing_overrides.write_grant_codex_fallback(route) is route
        for fields, backend, model in (({"adapter": "cc"}, "", "claude-test"),
                                       ({"adapter": "cc", "model_pin": "SONNET"}, "", "sonnet"),
                                       ({"adapter": "cc", "model_pin": "test-backend"},
                                        "test-backend", routing._NATIVE_FALLBACK_MODEL)):
            with _Env(EPH_WRITE_GRANT_CODEX_FALLBACK=json.dumps(fields)):
                result = routing_overrides.write_grant_codex_fallback(route)
            assert result.adapter == "cc" and result.backend == backend and result.model == model
            assert result.backend_pinned == bool(fields.get("model_pin"))
            assert result.row_key == route.row_key and route.adapter == "codex"
        for bad in ("{", "[]", "null", '{"adapter":"codex"}', '{"adapter":"cc","capability":"general"}',
                    '{"adapter":"cc","backend":42}', '{"adapter":"cc","backend":"unknown-test-backend"}',
                    '{"adapter":"cc","model_pin":"unknown-test-model"}'):
            try:
                routing_overrides.parse_write_grant_codex_fallback(bad)
                assert False, bad
            except ValueError:
                pass
    ok("write-grant fallback accepts only a CC model/backend row, preserves identity and rejects invalid specs")


def test_wall_clock_per_row_override_and_inheritance():
    with _Overrides() as (path, loader):
        template = routing._CODE_ROW
        adapter = cc.CCAdapter(router=None, worktree_mgr=None, prompt_loader=None, envelope_parser=None,
                               wall_clock_s=100, wall_clock_by_capability={"code": 200})
        save(path, {"rows": {template.row_key: {"wall_clock_s": 5400}}})
        route = template.with_model()
        assert route.wall_clock_s == 5400 and adapter.route_wall_clock(route, "code") == 5400
        save(path, {"rows": {template.row_key: {"wall_clock_s": None}}})
        inherited = template.with_model()
        assert inherited.wall_clock_s is None and adapter.route_wall_clock(inherited, "code") == 200
        assert adapter.route_wall_clock(inherited, "read") == 100
        assert route.wall_clock_s == 5400, "already-running route retains launch policy"
        worker = cc.Worker("vikunja:task:9474", "killed", "/unused")
        worker.turn_wall_clock = route.wall_clock_s
        adapter._workers[worker.key] = worker
        assert adapter.turn_deadline_extra(worker.key) == 5300
        for bad in (True, False, 0, -1, "5400", float("nan"), float("inf")):
            try:
                loader._validate({"rows": {template.row_key: {"wall_clock_s": bad}}})
                assert False, "invalid wall clock must fail closed"
            except ValueError:
                pass
    ok("per-row wall-clock overrides inherit constraints, preserve running caps and reject invalid values")


def refuses(data, needle):
    try:
        routing_overrides.RoutingOverrides._validate(data)
    except ValueError as e:
        assert needle in str(e), (needle, str(e))
        return
    raise AssertionError(f"accepted: {data}")


def test_issue_row_of_its_own_keeps_what_code_gave_it():
    with _Overrides() as (path, _loader):
        issue, code = routing._ISSUE_CODE_ROW, routing._CODE_ROW
        assert (issue.row_key, issue.domain, code.row_key) == ("code/issue", "code", "code")
        save(path, {"rows": {"code": {"model_pin": "opus", "wall_clock_s": 5400, "max_turns": 70}}})
        got = issue.with_model()
        assert (got.model, got.backend_pinned, got.wall_clock_s, got.max_turns) == ("opus", True, 5400, 70)   # as before it had a row
        ui = routing._CODE_UI_ROW.with_model()
        assert (ui.wall_clock_s, ui.max_turns) == (None, None)                                # that one never took them
        save(path, {"rows": {"code": {"model_pin": "opus", "wall_clock_s": 5400, "max_turns": 70},
                             "code/issue": {"model": "haiku", "wall_clock_s": 600, "max_turns": 9}}})
        got = issue.with_model()
        assert (got.model, got.backend_pinned, got.wall_clock_s, got.max_turns) == ("haiku", False, 600, 9)
        assert code.with_model().model == "opus"
        with _Env(CODE_GIT_NAME="Code Person", CODE_GIT_EMAIL="code@example.com"):
            assert routing.worker_git_identity(issue) == routing.worker_git_identity(code)
            with _Env(CODE_ISSUE_GIT_NAME="Issue Person"):
                who = routing.worker_git_identity(issue)
                assert (who["GIT_AUTHOR_NAME"], who["GIT_AUTHOR_EMAIL"]) == ("Issue Person", "code@example.com")
        with _Env(CODE_GIT_NAME="x", CODE_GIT_EMAIL="x@example.com"):
            os.environ.pop("CODE_GIT_NAME"); os.environ.pop("CODE_GIT_EMAIL")
            assert routing.worker_git_identity(issue)["GIT_AUTHOR_NAME"] == "eph-code"
        # An issue that waited over the update has the stamp of the time before.
        rows = routing._profiles_to_rows([("gitlab", "gitlab", issue, routing._source_signal_predicates)])
        assert routing.Router(rows=rows, stamps={"gitlab:g/r#1": "code"}).route("gitlab:g/r#1", {}).row_key == "code/issue"
    ok("Issue fixes is a row of its own and keeps the model, minutes, turns, commit name and waiting work it had as code")


def test_a_number_for_a_row_below_never_lets_more_run():
    caps = {"code/issue": 5, "code": 2, "code/ui": 1}
    assert coalescer._cap_groups("code/issue", caps) == ["code", "code/issue"]
    assert coalescer._cap_groups("code", caps) == ["code"] and coalescer._cap_groups("general", caps) == []
    stamps = {"a": "code/issue", "b": "code", "c": "code/issue", "d": "code/ui", "e": "general"}
    with _Overrides() as (path, _loader):
        def capped(key, live, given):
            save(path, {"row_concurrency": given})
            c = coalescer.Coalescer(row_of=stamps.get, completed_path="")
            c.live = dict.fromkeys(live, {})
            return c._row_capped(key)
        for given in ({"code": 2}, caps):
            assert capped("c", ["a", "b"], given) and not capped("c", ["a"], given)     # issues still count in code
        assert not capped("d", ["b"], caps) and capped("d", ["d2", "b"], {"code": 1})
        assert capped("c", ["a"], {"code": 9, "code/issue": 1}) and not capped("b", ["a"], {"code": 9, "code/issue": 1})
        assert not capped("e", ["a", "b", "c", "d"], caps)
    ok("Issue fixes counts in the number of code as before, and a number of its own can only lower that")


def test_paused_row_waits_and_the_others_go_on():
    class Adapter:
        def __init__(self): self.spawns = []
        def spawn(self, key, brief): self.spawns.append(key)

    stamps = {"vikunja:task:9001": "code", "vikunja:task:9002": "code/ui", "vikunja:task:9003": "general"}
    windows = dict(coalescer.INITIAL_WINDOWS)
    with _Overrides() as (path, _loader), patch.object(coalescer, "_append_raw"):
        coalescer.INITIAL_WINDOWS["vikunja:task"] = 0
        try:
            save(path, {"rows": {"code": {"paused": True, "name": "Changes"}}, "row_concurrency": {"code": 3}})
            adapter = Adapter()
            c = coalescer.Coalescer(adapter=adapter, row_of=stamps.get, completed_path="")
            for n in (9001, 9002, 9003):
                c.on_event({"source": "vikunja", "task_id": n, "event_name": "task.updated"})
            for entry in c.pending.values():
                entry["spawn_at"] = 0
            c.tick()
            assert sorted(adapter.spawns) == ["vikunja:task:9002", "vikunja:task:9003"] and list(c.pending) == ["vikunja:task:9001"]
            save(path, {"rows": {"code": {"paused": False}}, "row_concurrency": {"code": 3}})     # the number stayed
            c.tick()
            assert adapter.spawns[-1] == "vikunja:task:9001" and not c.pending
        finally:
            coalescer.INITIAL_WINDOWS.clear(); coalescer.INITIAL_WINDOWS.update(windows)
    ok("a paused row keeps its work in the queue and its number, the other rows go on")


def test_default_model_turns_name_and_text_of_a_row():
    with _Overrides() as (path, loader):
        save(path, {"rows": {"code": {"model": "test-backend", "max_turns": 7, "name": "Changes", "about": "Small fixes"},
                             "general": {"model": "claude-test-9"}}})
        got = routing._CODE_ROW.with_model()
        assert (got.backend, got.backend_pinned, got.max_turns) == ("test-backend", False, 7)
        asked = routing.apply_model_label(got, ["model:haiku"], "anyone", lambda name: True)
        assert (asked.backend, asked.model, asked.max_turns) == ("claude", "haiku", 7)        # a ticket may change it
        assert routing._GENERAL_ROW.with_model().model == "claude-test-9"
        assert loader.extra("code") == {"name": "Changes", "about": "Small fixes"} and loader.extra(None) == {}
        a = cc.CCAdapter(router=None, worktree_mgr=None, prompt_loader=None, envelope_parser=None,
                         max_turns=15, max_turns_by_capability={"code": 60})
        assert a.route_max_turns(got, "code") == 7 and a.route_max_turns(routing._CODE_UI_ROW, "code") == 60
        argv = a.build_argv("p", "opus", "s", capability="code", max_turns=7)
        assert argv[argv.index("--max-turns") + 1] == "7"
        argv = a.build_argv("p", "opus", "s", capability="code")
        assert argv[argv.index("--max-turns") + 1] == "60"
    for fields, needle in (({"model": "opus", "model_pin": "opus"}, "not both"), ({"model": "nothing-like-it"}, "model"),
                           ({"max_turns": 0}, "max_turns"), ({"max_turns": True}, "max_turns"), ({"max_turns": 2.5}, "max_turns"),
                           ({"paused": "yes"}, "paused"), ({"name": " "}, "name"), ({"name": "a\nb"}, "one line"),
                           ({"about": "x" * 201}, "200"), ({"repos": ["app"]}, "absolute"), ({"nonsense": 1}, "accept")):
        refuses({"rows": {"code": fields}}, needle)
    refuses({"rows": {"code": {"name": "Same"}, "general": {"name": "same"}}}, "same name")
    refuses({"rows": {"mr-review": {"repos": []}}}, "built-in rows that change code")
    ok("a row can have a default model that a ticket may change, turns, a name and a text; wrong ones are refused")


def test_a_row_that_waits_for_the_restart_may_have_its_limits():
    values = {"routes": [{"id": "docs"}]}
    check = routing_overrides.RoutingOverrides._validate
    refuses({"rows": {"docs": {"max_turns": 3}}}, "unknown row")
    with patch.object(routing_overrides.settings_file.FILE, "values", values):
        check({"rows": {"docs": {"max_turns": 3, "model": "opus"}}})
        refuses({"rows": {"docs": {"repos": ["/srv/a"]}}}, "in routes")
    check({"rows": {"docs": {"max_turns": 3}}}, ["docs"])
    own = replace(routing._READ_ROW, row_id="docs", from_config=True)
    with patch.object(routing_overrides, "templates", lambda: {"docs": own, "code": routing._CODE_ROW}):
        check({"rows": {"docs": {"max_turns": 3}, "code": {"max_turns": 3}}})
        try:
            check({"rows": {"docs": {"max_turns": 3}}}, [])
            assert False, "a removed row kept its overrides"
        except ValueError as e:
            assert "unknown row" in str(e)
    ok("a new row may have limits before it is loaded, and a removed one has to take them with it")


def test_built_in_rows_narrow_the_shared_list_of_repos():
    from envelope import EnvelopeParser

    class Stop(Exception):
        pass

    class Trees:
        def __init__(self): self.made = []
        def make(self, key, **kw): self.made.append(kw["base_repo"]); raise Stop()
        def remove(self, key): pass

    one, two = "/srv/git/one-app", "/srv/git/two-app"

    def run(route, repo):
        trees, notes = Trees(), []
        a = cc.CCAdapter(router=SimpleNamespace(route=lambda key, brief: route.with_model()), worktree_mgr=trees,
                         prompt_loader=None, envelope_parser=EnvelopeParser(),
                         ticket_fetcher=lambda tid: f"**id:** 7\n**done:** false\n**description:** x\nrepo:{repo}\n",
                         alert_ops=lambda *a, **k: None, comment_poster=lambda *a, **k: notes.append(str(a)))
        a._run_worker("vikunja:task:7", {"task_id": 7, "n_events": 1}, "run-7")
        return trees.made, notes

    with _Overrides() as (path, _loader), patch.object(routing, "CODE_REPO_ALLOWLIST", {one, two}), \
            patch.object(routing, "GENERAL_REPO_ALLOWLIST", {one, two}):
        for route in (routing._CODE_ROW, routing._GENERAL_ROW):
            save(path, {})
            assert run(route, two)[0] == [two]                                       # no list of its own: as before
            save(path, {"rows": {route.row_key: {"repos": [one]}}})
            assert run(route, one)[0] == [one]
            made, notes = run(route, two)
            assert made == [] and one in notes[0] and "not a repo of this kind" in notes[0], notes
            save(path, {"rows": {route.row_key: {"repos": [one, "/srv/git/three-app"]}}})
            assert run(route, "/srv/git/three-app")[0] == []                          # it can't widen the shared list
    ok("a built-in row's own list of repos narrows the shared one and never widens it")


def test_shipped_example_is_valid():
    with _Overrides() as (_, loader):
        example = os.path.join(ROOT, "config", "routing-overrides.example.json")
        with open(example) as f:
            data = json.load(f)
        assert loader._validate(data) == data
    ok("the shipped config/routing-overrides.example.json passes RoutingOverrides._validate unchanged")


def test_cc_compatibility_controls_are_boolean_per_row_file_overrides():
    with _Overrides() as (path, loader):
        template = routing._INBOX_ROW
        save(path, {"rows": {template.row_key: {
            "cc_disable_thinking_local": False, "cc_fail_fast": False}}})
        route = template.with_model()
        assert not route.cc_disable_thinking_local and not route.cc_fail_fast
        picked = routing.apply_model_choice(route, "sonnet", True, lambda name: True)
        assert not picked.cc_disable_thinking_local and not picked.cc_fail_fast
        assert template.cc_disable_thinking_local and template.cc_fail_fast
        assert loader.apply(routing._CODE_ROW).cc_fail_fast
        for field in ("cc_disable_thinking_local", "cc_fail_fast"):
            for invalid in ("false", 0, None):
                try:
                    loader._validate({"rows": {template.row_key: {field: invalid}}})
                    assert False, "must reject non-boolean compatibility controls"
                except ValueError:
                    pass
    ok("CC compatibility switches are strict per-row booleans; default rows are not mutated")


def test_inbox_input_token_limit_is_nullable_per_row_override():
    with _Overrides() as (path, loader):
        template = routing._INBOX_ROW
        assert template.inbox_input_token_limit is None
        for value in (True, False, None):
            save(path, {"rows": {template.row_key: {"inbox_input_token_limit": value}}})
            route = template.with_model()
            assert route.inbox_input_token_limit is value
            picked = routing.apply_model_choice(route, "sonnet", True, lambda name: True)
            assert picked.inbox_input_token_limit is value
            assert template.inbox_input_token_limit is None
        for invalid in ("false", 0, 1):
            try:
                loader._validate({"rows": {template.row_key: {"inbox_input_token_limit": invalid}}})
                assert False, "must reject non-boolean token policies"
            except ValueError:
                pass
    ok("inbox token ceiling override survives model selection; boolean/null only, defaults unchanged")


def test_next_spawn_and_existing_route():
    with _Overrides() as (path, loader):
        template = routing._CODE_ROW
        router = routing.Router(rows=[("test:", lambda e: True, lambda e: True, template)])
        before = router.route("test:one", {})
        save(path, {"rows": {template.row_key: {
            "adapter": "codex", "backend": "test-backend", "model_pin": "opus", "repo_lock_scope": "run"}}})
        after = router.route("test:two", {})
        assert (after.adapter, after.backend, after.model) == ("codex", "test-backend", "opus")
        assert before.adapter == template.adapter
        assert before.backend == template.backend
        assert before.model == "claude-test"
        assert before.repo_lock_scope == "phases" and after.repo_lock_scope == "run"
        assert template.adapter != "codex"
    ok("a routing-overrides.json write lands on the NEXT spawn only; an already-routed/building row is untouched")


def test_backend_defaults_labels_and_explicit_pins():
    with _Overrides() as (path, loader):
        entries = {
            "sol": {"kind": "codex", "codex": {"model": "test-codex"}},
            "cloud": {"kind": "cloud", "model": "test", "base_url": "https://llm.example.com"},
            "hermes-cloud": {"kind": "cloud", "model": "test", "base_url": "https://llm.example.com",
                             "adapter": "hermes"},
        }
        with patch.object(cc, "_backend_entry", entries.get):
            # Migration: the existing backend+adapter shape loads as a default, without rewriting the file.
            data = {"rows": {"code": {"backend": "sol", "adapter": "codex"}}, "trusted_creators": ["operator"]}
            save(path, data)
            defaulted = routing._CODE_ROW.with_model()
            assert (defaulted.backend, defaulted.adapter, defaulted.backend_pinned) == ("sol", "codex", False)
            assert not routing.row_pinned("code") and loader.reload() == data
            view = next(r for r in loader.view()["rows"] if r["row"] == "code")
            assert not view["pin"] and not view["pinned"]
            for alias in ("opus", "sonnet", "haiku"):
                for label in (alias, "model:" + alias):
                    picked = routing.apply_model_label(defaulted, [label], "guest", routing_overrides.backend_ok)
                    assert (picked.backend, picked.model, picked.adapter) == ("claude", alias, "cc")
            for name, adapter in (("sol", "codex"), ("cloud", "cc"), ("hermes-cloud", "hermes")):
                picked = routing.apply_model_label(defaulted, ["model:" + name], "Operator", routing_overrides.backend_ok)
                assert (picked.backend, picked.adapter) == (name, adapter)
                try:
                    routing.apply_model_label(defaulted, ["model:" + name], "guest", routing_overrides.backend_ok)
                    raise AssertionError("an untrusted creator must not pick a registry backend")
                except ValueError as e:
                    assert "not in MODEL_LABEL_TRUSTED_CREATORS" in str(e)
            assert routing.apply_model_label(defaulted, ["deepseek"], "guest", lambda n: True) is defaulted
            assert (defaulted.backend, defaulted.adapter) == ("sol", "codex"), "choices never mutate the default"
            # An env-backed template has exactly the same semantics; explicit pin opts back into the old policy.
            template = replace(routing._GENERAL_ROW, backend="sol", adapter="codex")
            assert not template.with_model().backend_pinned
            with _Env(GENERAL_PIN="true"):
                template = replace(template, pin=routing._row_pin("GENERAL_PIN"))
            assert template.with_model().backend_pinned
            assert loader.edit(rows={"code": {"pin": True}}) == ["code.pin:True"]
            pinned = routing._CODE_ROW.with_model()
            assert pinned.backend_pinned and routing.row_pinned("code")
            assert routing.apply_model_label(pinned, ["opus"], "guest", lambda n: False) is pinned
            assert routing.apply_model_label(pinned, ["model:missing"], "guest", lambda n: False) is pinned
            view = next(r for r in loader.view()["rows"] if r["row"] == "code")
            assert view["pin"] and view["pinned"] and not view["default_pin"]
            loader.edit(rows={"code": {"pin": False}})
            assert not routing.row_pinned("code")
            loader.edit(rows={"code": {"pin": None, "model_pin": "opus"}})
            assert routing.row_pinned("code"), "model_pin remains a hard pin even without pin:true"
    ok("backend/adapter are defaults; native and trusted registry labels select their harness; only pin/model_pin block labels")


def test_model_choices_preserve_site_capability_rules():
    with _Overrides() as (path, _):
        save(path, {"trusted_creators": ["operator"]})
        entries = {name: {"kind": "cloud", "model": "test", "adapter": adapter,
                          "base_url": "https://llm.example.com"}
                   for name, adapter in (("hermes-cloud", "hermes"), ("codex-cloud", "codex"))}
        with patch.object(cc, "_backend_entry", entries.get):
            route = replace(routing._CODE_ROW.with_model(), backend="cloud", adapter="cc",
                            site_capability="docs-writer")
            for name, entry in entries.items():
                for choose in (lambda r: routing.apply_model_label(r, ["model:" + name], "operator",
                                                                  routing_overrides.backend_ok),
                               lambda r: routing.apply_model_choice(r, name, True, routing_overrides.backend_ok),
                               lambda r: routing.apply_adapter_label(r, [entry["adapter"]], "operator")):
                    before = dict(route.__dict__)
                    try:
                        choose(route)
                        raise AssertionError("accepted a non-cc harness on a site capability")
                    except ValueError as e:
                        assert "site capability 'docs-writer' runs on the cc harness only" in str(e), e
                    assert route.__dict__ == before, "refusal must not change the adapter/backend or other fields"
                    unrestricted = replace(route, site_capability="")
                    picked = choose(unrestricted)
                    assert picked.adapter == entry["adapter"]
            native = routing.apply_model_choice(route, "opus", True, routing_overrides.backend_ok)
            assert (native.adapter, native.backend, native.model) == ("cc", "claude", "opus")
    ok("model labels, dashboard choices and harness labels refuse non-cc site capabilities; "
       "the same choices without a site capability still switch")


def test_repo_pin_precedence_matching_and_reload():
    with _Overrides() as (path, loader):
        route = replace(routing._CODE_ROW.with_model(), backend="sol", adapter="codex", model="gpt-test",
                        pin=True, backend_pinned=True, model_pin="haiku")
        save(path, {"repo_model_pins": {"/srv/git/app*": "OPUS", "example/app*": "opus"}})
        pinned = routing.apply_repo_model_pin(route, repo="/srv/git/app/", project="example/app")
        assert (pinned.backend, pinned.adapter, pinned.model) == ("claude", "cc", "opus")
        assert pinned.backend_pinned and pinned.model_pin == "opus"
        assert routing.apply_repo_model_pin(route, repo="/srv/git/other") is route
        assert routing.apply_repo_model_pin(route, project="Example/app") is route, "case-sensitive globs"
        with patch.object(routing.log, "info") as info:
            assert routing.apply_model_label(pinned, ["model:missing", "sonnet"], "guest", lambda n: False) is pinned
            assert any("repo pin" in str(call) for call in info.call_args_list)
        assert routing.apply_adapter_label(pinned, ["hermes", "codex"], "guest") is pinned
        assert (route.backend, route.model, route.adapter) == ("sol", "gpt-test", "codex"), "no mutation"
        save(path, {"repo_model_pins": {"/srv/git/app*": "sonnet"}})
        assert routing.apply_repo_model_pin(route, repo="/srv/git/app-site").model == "sonnet"
        assert pinned.model == "opus", "running routes retain their launch model"
        save(path, {"repo_model_pins": {"/srv/git/*": "opus", "/srv/git/app": "sonnet"}})
        try:
            loader.repo_pin("/srv/git/app")
            raise AssertionError("conflicting repo floors must refuse, not depend on key order")
        except ValueError as e:
            assert "conflicting" in str(e)
        path.unlink()
        assert routing.apply_repo_model_pin(route, repo="/srv/git/app") is route
    ok("repo pins beat codex/sol and row pins, ignore ticket choices with a log, match globs and hot-reload")


def test_repo_pin_for_work_and_for_reviews():
    with _Overrides() as (path, loader):
        work, review = routing._CODE_ROW.with_model(), routing._MR_REVIEW_ROW.with_model()

        def models(pin):
            save(path, {"repo_model_pins": {"/srv/git/app": pin}})
            return [routing.apply_repo_model_pin(r, repo="/srv/git/app") for r in (work, review)]

        assert [r.model for r in models("opus")] == ["opus", "opus"], "a pin from before counts for both"
        both = models({"work": "haiku", "review": "opus"})
        assert [(r.model, r.backend_pinned) for r in both] == [("haiku", True), ("opus", True)]
        assert routing.apply_model_label(both[0], ["model:opus"], "guest", lambda n: False) is both[0], "exact, never a minimum"
        one = models({"review": "opus"})
        assert one[0] is work and one[1].model == "opus", "without a model for work the ordinary rules count"
        # two patterns only have to agree on what both of them say
        save(path, {"repo_model_pins": {"/srv/git/app": {"work": "haiku"}, "/srv/git/*": {"review": "opus"}}})
        assert [loader.repo_pin("/srv/git/app", job=j)[1] for j in ("work", "review")] == ["haiku", "opus"]
    ok("a repo pin may name one model for work and one for reviews; a plain one counts for both")


def test_repo_pin_backend_trust_capabilities_and_fallback():
    with _Overrides() as (path, _):
        route = routing._CODE_ROW.with_model()
        save(path, {"repo_model_pins": {"/srv/git/app": "test-backend"}, "trusted_creators": []})
        picked = routing.apply_repo_model_pin(route, repo="/srv/git/app")
        assert picked.backend == "test-backend" and picked.adapter == "cc", "operator config is trusted"
        save(path, {"repo_model_pins": {"/srv/git/app": "claude-opus-test"}})
        picked = routing.apply_repo_model_pin(route, repo="/srv/git/app")
        assert (picked.backend, picked.model, picked.adapter) == ("claude", "claude-opus-test", "cc")
        adapter = cc.CCAdapter(router=None, worktree_mgr=None, prompt_loader=None, envelope_parser=None)
        with patch.object(cc, "_usage_over_threshold", return_value=True), \
                patch.object(cc, "USAGE_CAP_FALLBACK_CHAIN", "test-backend"):
            assert adapter._usage_cap_chain(picked) == ["claude"], "repo floor survives proactive/reactive caps"
        with patch.object(cc, "_backend_entry", lambda n: {
                "codex": {"model": "gpt-test"}} if n == "sol" else None):
            save(path, {"repo_model_pins": {"/srv/git/app": "sol"}})
            assert routing.apply_repo_model_pin(route, repo="/srv/git/app").adapter == "codex"
            try:
                routing.apply_repo_model_pin(replace(route, site_capability="writer"), repo="/srv/git/app")
                raise AssertionError("repo pins must retain the site-capability harness guard")
            except ValueError as e:
                assert "cc harness only" in str(e)
    ok("repo pins trust operator backend choices, preserve capability guards and never change provider on usage caps")


def test_repo_pin_worker_uses_resolved_target_on_rerun_and_fix():
    with _Overrides() as (path, _):
        save(path, {"repo_model_pins": {"/srv/git/target": "opus"}})
        route = replace(routing._CODE_ROW.with_model(), repo="/srv/git/default", backend="sol", adapter="codex")
        ticket = SimpleNamespace(text="repo: /srv/git/target", labels=["model:missing", "sonnet", "codex"],
                                 creator="guest", title="test")
        seen = []

        def capture(picked, *args):
            seen.append(picked)
            raise RuntimeError("stop before worktree cut")

        adapter = cc.CCAdapter(router=SimpleNamespace(route=lambda *a: route), worktree_mgr=None,
                               prompt_loader=None, envelope_parser=None, alert_ops=lambda *a, **kw: None)
        with patch.object(adapter, "_tracker_fetch", return_value=ticket), \
                patch.object(routing, "code_repo_allowed", return_value=True), \
                patch.object(routing, "repo_infer_enabled", return_value=False), \
                patch.object(routing, "repo_infer_shadow", return_value=False), \
                patch.object(routing, "resolve_issue_repo", return_value="/srv/git/target"), \
                patch.object(routing, "mr_note_author_allowed", return_value=True), \
                patch.object(routing, "mr_iteration_max", return_value=3), \
                patch.object(routing, "apply_adapter_label", side_effect=capture), patch.object(cc.events, "emit"):
            for brief, choice in (({}, None), ({}, "haiku"), ({"event_names": ["mr.note"], "mr": {
                    "project": "example/app", "source_branch": "eph/code-change/fix", "target_ref": "main"}}, None)):
                if choice:
                    adapter.queue_model_choice("vikunja:task:9991", choice)
                adapter._run_worker("vikunja:task:9991", {"task_id": 9991, **brief}, "test-run")
        assert len(seen) == 3, seen
        assert all((r.backend, r.model, r.adapter) == ("claude", "opus", "cc") for r in seen)
        assert all(r.repo_model_pin == "/srv/git/target" for r in seen), "not the row's default repo"
        assert adapter._pop_model_choice("vikunja:task:9991") is None
    ok("worker repo resolution precedes label validation on initial runs, dashboard reruns and MR fix rounds")


def test_repo_pin_all_mr_tiers_dispatch_and_dash_reason():
    import dash
    with _Overrides() as (path, _):
        save(path, {"repo_model_pins": {"example/app*": "opus"}})
        route = replace(routing._MR_REVIEW_ROW.with_model(), model_pin="haiku", model="haiku",
                        backend="sol", adapter="codex", backend_pinned=True)
        wt = SimpleNamespace(make=lambda *a, **kw: str(path.parent), mr_diff=lambda *a, **kw: "a diff",
                             cut_sha=lambda *a: "a" * 40, remove=lambda *a: None)
        adapter = cc.CCAdapter(router=SimpleNamespace(route=lambda *a: route), worktree_mgr=wt,
                               prompt_loader=SimpleNamespace(load=lambda *a: "SYS"),
                               envelope_parser=None, alert_ops=lambda *a, **kw: None)
        seen = []

        def turn(worker, dispatched, *args, **kwargs):
            seen.append((dispatched.backend, dispatched.model, dispatched.adapter, dispatched.prompt_class))
            view = dash._worker_view(worker.key, worker, 0)
            assert view["model_reason"] == "repo pin: example/app*"
            worker.done = True
            return {"status": "pass", "summary": "test"}

        with patch.object(adapter, "_turn", side_effect=turn), patch.object(adapter, "_post_envelope"), \
                patch.object(adapter, "_post_mr_verdict"), patch.object(cc.events, "emit"):
            for tier in ("quick", "standard", "full"):
                with patch.object(routing, "select_mr_review_tier", return_value=(tier, "test tier")):
                    adapter._run_worker("mr:example/app!9991", {"mr": {"project": "example/app",
                        "mr_iid": 9991, "repo_path": str(path.parent), "source_branch": "eph/test",
                        "target_ref": "main"}}, "test-review")
        assert seen == [("claude", "opus", "cc", prompt) for prompt in ("quick", "agent", "agent")], seen
        assert "['Model reason', w.model_reason]" in dash.PAGE
    ok("repo pin beats reviewer row/tier models for quick, standard and full; dispatch and dashboard name the floor")


def test_bad_file_is_atomic_and_alerted_once():
    bad_cases = (
        {"rows": {"code": {"repo_lock_scope": "publish"}}},
        {"rows": {"wiki": {"repo_lock_scope": ""}}},
        {"rows": {"code": {"adapter": "typo"}}},
        {"rows": {"code": {"pin": "true"}}},
        {"rows": {"code": {"pin": 1}}},
        {"rows": {"code": {"backend": "missing"}}},
        {"rows": {"unknown-row": {"adapter": "cc"}}},
        {"rows": {"code": {"capability": "general"}}},
        {"trusted_creators": "operator"},
        {"row_concurrency": {"code": True}},
        {"row_concurrency": {"code": -1}},
        {"repo_model_pins": []},
        {"repo_model_pins": {"": "opus"}},
        {"repo_model_pins": {" /srv/git/app": "opus"}},
        {"repo_model_pins": {"/srv/git/app": "typo"}},
        {"repo_model_pins": {"/srv/git/app": "claude"}},
        {"repo_model_pins": {"/srv/git/app": "local"}},
        {"repo_model_pins": {"/srv/git/app": None}},
        {"repo_model_pins": {"/srv/git/app": ""}},
        {"repo_model_pins": {"/srv/git/app": {}}},
        {"repo_model_pins": {"/srv/git/app": {"work": "typo"}}},
        {"repo_model_pins": {"/srv/git/app": {"work": None}}},
        {"repo_model_pins": {"/srv/git/app": {"reviews": "opus"}}},
        [],
        "invalid json",
    )
    for bad in bad_cases:
        with _Overrides() as (path, loader):
            alerts = []
            sent = threading.Event()

            def alert(text):
                alerts.append(text)
                sent.set()
            old_wake_ops = notify.wake_ops
            notify.wake_ops = alert
            try:
                good = {"rows": {routing._CODE_ROW.row_key: {"model_pin": "opus"}},
                        "repo_model_pins": {"/srv/git/app": "opus"},
                        "trusted_creators": ["operator"], "row_concurrency": {"code": 1}}
                save(path, good)
                assert loader.reload() == good
                save(path, bad)
                assert loader.reload() == good
                assert sent.wait(2), bad
                assert loader.reload(force=True) == good
                assert len(alerts) == 1, (bad, alerts)
                assert routing.model_label_trusted_creators() == {"operator"}
                assert coalescer.row_concurrency()["code"] == 1
            finally:
                notify.wake_ops = old_wake_ops
    ok("a malformed routing-overrides.json keeps the last-good config, atomically, and alerts ops exactly once")


def test_env_defaults_and_removal():
    with _Overrides() as (path, loader):
        with _Env(MODEL_LABEL_TRUSTED_CREATORS="EnvUser", ROW_CONCURRENCY="code=3,general=2"):
            assert loader.reload() == {}
            assert routing.model_label_trusted_creators() == {"envuser"}
            assert coalescer.row_concurrency() == {"code": 3, "general": 2}
            template = routing._CODE_ROW
            assert template.with_model().adapter == template.adapter
            save(path, {"trusted_creators": [], "row_concurrency": {"code": 0}})
            assert routing.model_label_trusted_creators() == set()
            assert coalescer.row_concurrency() == {"code": 0, "general": 2}
            path.unlink()
            assert routing.model_label_trusted_creators() == {"envuser"}
            assert coalescer.row_concurrency()["code"] == 3
    ok("with no overrides file, MODEL_LABEL_TRUSTED_CREATORS/ROW_CONCURRENCY env defaults apply; a removed "
       "override file falls back to them row by row")


def test_hup_forces_reload_and_defers_when_busy():
    with _Overrides() as (path, loader):
        save(path, {"trusted_creators": ["first"]})
        loader.reload()
        st = path.stat()
        path.write_text(json.dumps({"trusted_creators": ["other"]}))
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
        assert loader.reload()["trusted_creators"] == ["first"]
        assert loader.reload(force=True, blocking=False)["trusted_creators"] == ["other"]
        held = threading.Event()
        release = threading.Event()

        def hold():
            with loader._lock:
                held.set()
                release.wait(2)
        thread = threading.Thread(target=hold)
        thread.start()
        assert held.wait(2)
        try:
            assert loader.reload(force=True, blocking=False)["trusted_creators"] == ["other"]
            assert loader._force
        finally:
            release.set()
            thread.join()
        loader.reload()
        assert not loader._force
    ok("SIGHUP (force=True) reloads even with an unchanged mtime/size/inode stamp; a reload under an active "
       "lock defers instead of blocking a spawn, and is picked up on the next unlocked reload")


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    print(f"running {len(tests)} routing-overrides self-tests...")
    FAILURES = []
    for t in tests:
        try:
            t()
        except unittest.SkipTest as e:
            print(f"  SKIP  {t.__name__}: {e}")
        except BaseException as e:   # noqa: BLE001 (keep going past one failing test, like test_broker.py)
            FAILURES.append((t.__name__, e))
            print(f"  FAIL  {t.__name__}: {type(e).__name__}: {e}")
    if FAILURES:
        print(f"\n{len(FAILURES)} of {len(tests)} CHECKS FAILED ({len(PASS)} passed):")
        for name, e in FAILURES:
            print(f"  - {name}: {type(e).__name__}: {e}")
        sys.exit(1)
    print(f"\nALL {len(PASS)} CHECKS PASSED")

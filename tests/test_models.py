#!/usr/bin/env python3
"""The table of models: any model from any provider can be the default, a fallback, or do any job. The harnesses are the fakes
of test_codex.py and test_hermes.py, the model servers are small HTTP servers of this file. No real model, login or key."""
import contextlib, http.server, json, os, pathlib, socket, stat, sys, tempfile, threading, time
from unittest.mock import patch

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
import test_codex as tc
import test_hermes as th
import test_settings as ts
import adapters.cc as cc
import model_test, models, routing, site_env
from adapters import codex, hermes
from adapters.cc import CCAdapter, Worker
from envelope import EnvelopeParser

KEY = "sk-den-0123456789-made-up"
DEN = {"via": "own", "runs": "hermes", "url": "http://den.example.com:8000", "model": "qwen3-32b", "secret": "DEN_LOCAL_TOKEN"}
ATTIC = {"via": "own", "runs": "cc", "url": "http://attic.example.com:8000", "model": "glm-5-air"}
GPT = {"via": "codex", "model": "gpt-test-codex", "names": ["gpt"]}
SONNET = {"via": "claude", "model": "claude-sonnet-5", "names": ["sonnet"]}
OPUS = {"via": "claude", "model": "claude-opus-5", "names": ["opus"], "who": ["kim"]}
# What the Models tab saves for a broker with only a Codex login, and for one with only its own servers. tests/test_settings_page.py
# clicks them together, the tests below run code work, a review and a fallback on them.
CODEX_ONLY = {"models": {"gpt-6.1": GPT, "attic": ATTIC}, "NATIVE_FALLBACK_MODEL": "gpt-6.1", "USAGE_CAP_FALLBACK_ENABLED": True, "USAGE_CAP_FALLBACK_CHAIN": "attic"}
OWN_ONLY = {"models": {"attic": ATTIC, "den": {**DEN, "slow": True}}, "NATIVE_FALLBACK_MODEL": "attic", "USAGE_CAP_FALLBACK_ENABLED": True, "USAGE_CAP_FALLBACK_CHAIN": "den"}


def refused(act, *words):
    try:
        act()
    except ValueError as e:
        assert all(w in str(e) for w in words), (words, str(e))
        return True
    return False


@contextlib.contextmanager
def _host(claude=False, codex_login=False, registry=None, **env):
    """What the host has: logins, a spawn registry, and the secrets in the environment of the service."""
    with tempfile.TemporaryDirectory() as d:
        home, auth = os.path.join(d, ".claude"), os.path.join(d, "codex-auth.json")
        os.mkdir(home)
        if claude:
            pathlib.Path(home, ".credentials.json").write_text("{}")
        if codex_login:
            pathlib.Path(auth).write_text("{}")
        spawn = os.path.join(d, "spawn-models.json")
        pathlib.Path(spawn).write_text(json.dumps({"backends": registry or {}}))
        given = {**dict(HOME=d, CODEX_AUTH_FILE=auth, MODEL_SECRETS=None, DEN_LOCAL_TOKEN=None, CODE_NONCLAUDE_OK=None,
                     CODEX_BACKEND=None, MODEL_LABEL_TRUSTED_CREATORS=None, EXEC_GATE="deny"), **env}
        with tc._Env(**given), patch.object(cc, "SPAWN_MODELS_JSON", spawn), patch.object(cc, "FLEET_USAGE_FILE", ""), \
                patch.object(models, "_codex", {}), patch.object(routing, "FLEET_MODEL_SH", ""), \
                patch.object(routing, "MODEL_LABEL_ALIASES", {}), patch.object(routing, "MODEL_BARE_LABELS", None):
            yield d


# ---------------------------------------------------------------- the table

def test_a_table_is_checked():
    good = {"den-local": {**DEN, "slow": True, "context": 32000, "code": False, "on": False, "effort": "high", "who": "none"},
            "big one": OPUS, "gpt-6.1": {"via": "codex", "model": "gpt-6.1", "effort": "xhigh"}, "attic": ATTIC,
            "from the host": {"via": "host", "model": "vLLM-Example"}}
    with _host(MODEL_SECRETS="DEN_LOCAL_TOKEN"):
        models.check(good)
        models.check({})
        for name, entry, words in (
                ("a,b", GPT, "without a comma"), (" x", GPT, "name"), ("", GPT, "name"), ("Claude", GPT, "another name"), ("-x", GPT, "name"),
                ("x", {}, "via"), ("x", {"via": "codex"}, "exact name"), ("x", {"via": "codex", "model": "a b"}, "exact name"),
                ("x", {"via": "claude", "model": "-p"}, "exact name"), ("x", {**GPT, "url": "http://a.example.com"}, "only a model"),
                ("x", {**GPT, "effort": "a lot"}, "effort"), ("x", {**GPT, "key": "abc"}, "not a field"), ("x", {**GPT, "on": 1}, "not of this kind"),
                ("x", {**DEN, "context": True}, "not of this kind"), ("x", {**DEN, "context": 5}, "tokens"), ("x", {**DEN, "runs": "codex"}, "runs"),
                ("x", {**DEN, "url": "den.example.com"}, "http://"), ("x", {**DEN, "url": "http://den.example.com/v1/"}, "leave out /v1"),
                ("x", {**DEN, "url": "http://a:b@den.example.com"}, "login"), ("x", {**DEN, "url": "http://den.example.com?k=1"}, "login"),
                ("x", {**DEN, "secret": "OTHER_KEY"}, "MODEL_SECRETS"), ("x", {**GPT, "who": []}, "who"), ("x", {**GPT, "who": "kim"}, "who"),
                ("x", {**GPT, "names": ["a,b"]}, "names"), ("x", {"via": "host", "model": "m", "effort": "low"}, "registry")):
            assert refused(lambda: models.check({name: entry}), words), (name, entry)
        # one name can only mean one model, however it is written
        for two in ({"gpt": GPT, "Gpt": {**GPT, "names": []}}, {"big one": {**GPT, "names": []}, "big-one": {**GPT, "names": []}},
                    {"a": {**GPT, "names": ["b"]}, "b": {**GPT, "names": []}}):
            assert refused(lambda: models.check(two), "both called"), two


def test_a_model_may_only_use_a_secret_that_the_host_lists():
    own = "VIKUNJA_TOKEN,GITLAB_MR_TOKEN,BROKER_HMAC_SECRET,HIDDEN_TOKEN,TRACKER_BUGS_TOKEN,TRACKER_BUGS_WEBHOOK_SECRET"
    with _host(MODEL_SECRETS="DEN_LOCAL_TOKEN, OPENROUTER_API_KEY," + own, DEN_LOCAL_TOKEN_2="x", BROKER_READ_TOKENS="dash=HIDDEN_TOKEN"):
        assert models.allowed_secrets() == ["DEN_LOCAL_TOKEN", "OPENROUTER_API_KEY"], "the broker's own never count, even when listed"
        for name in own.split(",") + ["NOTIFY_SMTP_PASSWORD_ENV", "MODEL_SECRETS", "PORT"]:
            assert "belongs to the broker" in models.secret_problem(name), name
        assert "MODEL_SECRETS" in models.secret_problem("DEN_LOCAL_TOKEN_2") and models.secret_problem("$(id)") and models.secret_problem("")
    with _host():
        assert models.allowed_secrets() == [], "nothing without the host saying so"
    with _host(MODEL_SECRETS="DEN_LOCAL_TOKEN"), models.trial({"den": DEN, "attic": ATTIC, "api": {**DEN, "runs": "cc", "url": "https://api.anthropic.com"}}):
        assert cc.load_backend("den") == (None, {}, None) and "not set on the host" in models.not_ready("den")
        os.environ["DEN_LOCAL_TOKEN"] = KEY
        model, env, _ = cc.load_backend("den")
        assert model == "qwen3-32b" and env["ANTHROPIC_AUTH_TOKEN"] == KEY and env["ANTHROPIC_BASE_URL"] == DEN["url"]
        # without a secret a placeholder is sent, so the worker never offers the login on the host to that address
        assert cc.load_backend("attic")[1]["ANTHROPIC_AUTH_TOKEN"] == models.NO_KEY
        assert cc.load_backend("api")[1]["ANTHROPIC_API_KEY"] == KEY
        os.environ["MODEL_SECRETS"] = ""
        assert cc.load_backend("den") == (None, {}, None), "a secret that the host takes off the list is not sent any more"


# ---------------------------------------------------------------- without the setting, and taking it over

REGISTRY = {"deepseek": {"kind": "cloud", "model": "deepseek-chat", "base_url": "https://llm.example.com", "env": "/nonexistent"},
            "chatgpt": {"kind": "codex", "codex": {"model": "gpt-test-codex"}},
            "claude-api": {"kind": "cloud", "model": "claude-opus-5", "base_url": "https://api.anthropic.com"},
            "broken": {"kind": "cloud"}}


def _picks(labels, creator):
    from routing_overrides import backend_ok
    try:
        r = routing.apply_model_label(routing._CODE_ROW.with_model(), labels, creator, backend_ok)
    except ValueError:
        return "refused"
    model, _, _ = cc.load_backend(r.backend)
    block = (cc._backend_entry(r.backend) or {}).get("codex") or {}
    first = CCAdapter(router=None, worktree_mgr=None, prompt_loader=None, envelope_parser=EnvelopeParser())._backend_first_party(r.backend)
    return model or block.get("model") or r.model, r.adapter, models.may_change_code(r.backend, first, r.model, r.adapter)


def test_without_the_setting_everything_stays_and_a_takeover_changes_nothing():
    cases = [(labels, who) for who in ("kim", "guest", None) for labels in (
        [], ["model:opus"], ["haiku"], ["model:deepseek"], ["deepseek"], ["model:chatgpt"], ["model:fast"], ["fast"], ["model:claude"],
        ["model:claude-api"], ["model:nope"], ["garden"], ["opus", "haiku"])]
    for nonclaude in ("0", "1"):
        with ts._page() as page, _host(claude=True, registry=REGISTRY, FAKE="1"), \
                patch.object(routing, "MODEL_LABEL_ALIASES", {"fast": "deepseek"}):
            os.environ.update(MODEL_LABEL_TRUSTED_CREATORS="Kim", CODE_NONCLAUDE_OK=nonclaude)
            assert models.table() is None and models.view()["saved"] is False
            row = routing._CODE_ROW.with_model()
            assert (row.backend, row.model, row.adapter) == ("", "claude-sonnet-5", "cc")
            before = {str(c): _picks(*c) for c in cases}
            assert before[str((["model:deepseek"], "kim"))] == ("deepseek-chat", "cc", nonclaude == "1")
            assert before[str((["model:deepseek"], "guest"))] == "refused"
            shown = models.today()
            assert set(shown) == {"opus", "sonnet", "haiku", "claude-sonnet-5", "deepseek", "chatgpt", "claude-api"}, shown
            assert shown["deepseek"] == {"via": "host", "model": "deepseek", "code": nonclaude == "1", "who": ["kim"], "names": ["fast"]}
            assert shown["claude-api"]["code"] is True
            code, out = page.save({"models": shown})
            assert code == 200, out
            assert models.view()["saved"] and models.table() == shown
            after = {str(c): _picks(*c) for c in cases}
            assert after == before, {k: (before[k], after[k]) for k in before if before[k] != after[k]}
    with _host(codex_login=True):
        assert models.today() == {}, "a broker without a Claude login gets no Claude names"


def _runs(row, tier=None):
    """What a row really runs on: (harness, exact model or the registry entry, pinned). `tier`: a diff, for a review."""
    r = row.with_model()
    if tier is not None:
        _, _, model, backend, pinned, _ = routing.resolve_mr_review_tier(r, tier)
        if models.table() is not None and backend != r.backend:
            r.adapter = routing.row_harness(row.effective_template(), backend)
        r.model, r.backend, r.backend_pinned = model, backend, pinned
    if r.adapter == "codex":
        return "codex", codex.codex_model(r.backend)[:2], r.backend_pinned
    entry = cc._backend_entry(r.backend)
    exact = cc.load_backend(r.backend)[0] or r.model if entry is None or entry.get("kind") == "claude" else tuple(sorted((k, str(v)) for k, v in entry.items()))
    return r.adapter, exact, r.backend_pinned


@contextlib.contextmanager
def _rows_are(**fields):
    """The built-in rows with what their environment settings would say: CODE_CHANGE_ADAPTER, CODE_CHANGE_BACKEND and so on."""
    rows = {"code": routing._CODE_ROW, "issues": routing._ISSUE_CODE_ROW, "general": routing._GENERAL_ROW, "review": routing._MR_REVIEW_ROW}
    before = {name: {k: getattr(row, k) for k in ("adapter", "backend", "model_pin", "pin")} for name, row in rows.items()}
    try:
        for name, row in rows.items():
            for k, v in {**dict(adapter="cc", backend="", model_pin="", pin=False), **fields.get(name, {})}.items():
                setattr(row, k, v)
        yield rows
    finally:
        for name, row in rows.items():
            for k, v in before[name].items():
                setattr(row, k, v)


SMALL, ORDINARY = "diff --git a/README.md b/README.md\n+x\n", "diff --git a/x.py b/x.py\n+x\n"
FULL = "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -0,0 +1,5000 @@\n" + "+x\n" * 5000
HARNESSES = {**REGISTRY, "den": {**REGISTRY["deepseek"], "model": "qwen3-32b", "adapter": "hermes"}}


def test_the_first_save_changes_the_harness_and_model_of_no_row():
    """A save that has nothing to do with the rows takes today's models over as a table. Every row runs on the same after it."""
    assert [routing.select_mr_review_tier(d)[0] for d in (SMALL, ORDINARY, FULL)] == ["quick", "standard", "full"]
    codex_row, hermes_row = dict(adapter="codex"), dict(adapter="hermes", backend="deepseek")
    for rows, script, file in (
            (dict(code=codex_row, review=codex_row), "", {}),
            (dict(code=dict(codex_row, model_pin="opus"), general=dict(codex_row, backend="deepseek")), "claude-opus-5", {}),
            (dict(code=hermes_row, general=hermes_row, review=hermes_row), "", {}),
            (dict(general=dict(adapter="hermes")), "deepseek", {}),
            (dict(code=dict(backend="den"), issues=codex_row, general=dict(model_pin="den"), review=dict(backend="den")), "", {}),
            (dict(code=dict(backend="deepseek", model_pin="opus")), "", {}),
            (dict(code=dict(backend="claude"), review=dict(backend="claude")), "claude-opus-5", {}),
            ({}, "den", {}), ({}, "claude-sonnet-5-5", {}), ({}, "deepseek", {}), ({}, "", {}),
            ({}, "", {"rows": {"code": {"adapter": "codex", "backend": "chatgpt"}, "general": {"adapter": "hermes", "backend": "deepseek", "wall_clock_s": 900}}})):
        case = (rows, script, file)
        for full in ("opus", "claude-opus-5-5", "den"):
            with ts._page(routing_overrides=file) as page, _host(claude=True, codex_login=True, registry=HARNESSES, CODEX_BACKEND="chatgpt", CODE_NONCLAUDE_OK="1"), \
                    _rows_are(**rows) as real, patch.object(routing, "fleet_answer", lambda agent: script), \
                    patch.object(routing, "FLEET_MODEL_SH", "a script" if script else ""), patch.object(routing, "MR_REVIEW_FULL_MODEL", full):
                look = lambda: [*(_runs(real[n]) for n in ("code", "issues", "general")), *(_runs(real["review"], d) for d in (SMALL, ORDINARY, FULL))]
                before = look()
                code, out = page.save({"models": models.today()})
                assert code == 200 and models.table() and page.file.values.keys() == {"models"}, (case, out)
                assert look() == before, (case, before, look())
                assert page.save({"models": {**models.table(), "gpt": GPT}})[0] == 200 and look() == before, "nor does the next one"
    with ts._page() as page, _host(registry=HARNESSES), _rows_are(code=dict(backend="deepseek")) as real:
        table = {"deep": {"via": "host", "model": "deepseek"}}
        assert page.save({"models": table, "NATIVE_FALLBACK_MODEL": "deep"})[0] == 200
        assert real["code"].with_model().backend == "deep", "it got another name in the same save"
        code, out = page.undo()
        assert code == 200 and models.table() is None and not page.file.values, out
    with ts._page() as page, _host(registry=HARNESSES):
        assert "via must be" in page.save({"models": {"x": {}}})[1]["errors"]["models"]


def test_a_codex_label_counts_what_the_codex_model_may_do():
    table = {"sonnet 5": SONNET, "chatgpt": {"via": "host", "model": "chatgpt", "code": False}}
    with _host(registry=HARNESSES, CODEX_BACKEND="chatgpt", MODEL_LABEL_TRUSTED_CREATORS="kim"), models.trial(table):
        with patch.object(routing, "model_label_trusted_creators", lambda: {"kim"}):
            r = routing.apply_adapter_label(routing.replace(routing._CODE_ROW, backend="sonnet 5"), ["codex"], "kim")
        assert (r.adapter, r.backend) == ("codex", "chatgpt") and refused(lambda: codex.codex_sandbox("code", r.backend), "may not change code")


def test_what_the_script_answers():
    table = {"gpt-6.1": GPT, "sonnet deep": {**SONNET, "model": "claude-sonnet-5-5"}}
    import logging
    seen = []
    handler = logging.Handler()
    handler.emit = lambda record: seen.append(record.getMessage())
    with _host() as d, models.trial(table), patch.object(models, "_warned", set()), \
            patch.object(routing, "FLEET_MODEL_SH", os.path.join(d, "model.sh")):
        def says(text):
            pathlib.Path(d, "model.sh").write_text(text)
            r = routing.replace(routing._CODE_ROW, backend="", model_pin="", adapter="cc").with_model()
            return r.backend, r.model, r.adapter
        models.log.addHandler(handler)
        try:
            assert says("echo claude-sonnet-5") == ("claude", "claude-sonnet-5", "cc"), "a full id stays, like in a pin"
            assert says("echo claude-sonnet-5-5") == ("sonnet deep", "claude-sonnet-5-5", "cc") and says("echo gpt")[0] == "gpt-6.1"
            assert says("echo") == says("exit 1") == ("gpt-6.1", "gpt-test-codex", "codex") and not seen
            assert says("echo nobody-knows") == says("echo nobody-knows") == ("gpt-6.1", "gpt-test-codex", "codex")
            assert len(seen) == 1 and "nobody-knows" in seen[0] and "gpt-6.1" in seen[0], seen
        finally:
            models.log.removeHandler(handler)


def test_the_table_alone_says_what_there_is():
    with _host(codex_login=True, registry=REGISTRY), models.trial({"gpt-6.1": GPT, "attic": {**ATTIC, "slow": True, "context": 32000}}):
        from routing_overrides import RoutingOverrides, backend_ok, model_choices
        assert model_choices() == ["gpt-6.1", "attic"] and backend_ok("GPT") and not backend_ok("deepseek")
        assert RoutingOverrides._pin_name("gpt") == "gpt-6.1" and refused(lambda: RoutingOverrides._pin_name("opus"), "not the name of a model")
        row = routing._CODE_ROW.with_model()
        assert (row.backend, row.model, row.adapter) == ("gpt-6.1", "gpt-test-codex", "codex"), "the first one, when the default isn't there"
        with patch.object(routing, "_NATIVE_FALLBACK_MODEL", "attic"):
            row = routing._MR_REVIEW_ROW.with_model()
            assert (row.backend, row.model, row.adapter) == ("attic", "glm-5-air", "cc")
            tier = routing.resolve_mr_review_tier(row, "diff --git a/x.py b/x.py\n+x\n")
            assert tier[2:4] == ("glm-5-air", "attic"), "the tier models that this broker doesn't have mean the default"
            with patch.object(routing, "MR_REVIEW_STANDARD_MODEL", "gpt"):
                assert routing.resolve_mr_review_tier(row, "diff --git a/x.py b/x.py\n+x\n")[2:4] == ("gpt-test-codex", "gpt-6.1")
        assert cc._is_local_backend("attic") and not cc._is_local_backend("gpt-6.1"), "a slow model gets more time"
        assert cc.load_backend("attic")[1]["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] == "32000"
    with _host(), models.trial({}):
        assert refused(lambda: routing._CODE_ROW.with_model(), "no model yet")


def test_who_may_ask_and_what_may_change_code():
    table = {"gpt-6.1": {**GPT, "who": "none"}, "big one": OPUS, "sonnet 5": {**SONNET, "code": False}}
    from routing_overrides import backend_ok
    base = routing.replace(routing._CODE_ROW, model="m", backend="sonnet 5")

    def ask(label, creator):
        got = routing.apply_model_label(base, [label], creator, backend_ok)
        return got.backend, got.adapter
    with _host(), models.trial(table):
        assert ask("model:big-one", "Kim") == ask("model:opus", "kim") == ask("OPUS", "kim") == ("big one", "cc")
        assert refused(lambda: ask("model:opus", "robin"), "robin", "may not ask") and ask("opus", "robin") == ("sonnet 5", "cc")
        assert ask("model:sonnet-5", None) == ("sonnet 5", "cc"), "anybody"
        assert refused(lambda: ask("model:gpt", "kim"), "may not ask") and refused(lambda: ask("model:claude-opus-5", "kim"), "not the name")
        assert routing.apply_model_choice(base, "gpt", True, backend_ok).adapter == "codex", "an operator on the page may always pick"
        assert routing.model_choice_error("gpt") is None and routing.model_choice_error("deepseek")
        for name, first in (("sonnet 5", True), ("gpt-6.1", False)):
            assert models.may_change_code(name, first) is (name != "sonnet 5"), name
        a = CCAdapter(router=None, worktree_mgr=None, prompt_loader=None, envelope_parser=EnvelopeParser())
        with tempfile.TemporaryDirectory() as d:
            assert refused(lambda: a._one_turn(Worker("k", "r", d), base, "SYS", "P", resume=False), "may not change code")
    with _host(), models.trial({"gpt-6.1": {**GPT, "code": False}, "den": {**DEN, "code": False}}):
        assert refused(lambda: codex.codex_sandbox("code", "gpt-6.1"), "may not change code") and codex.codex_sandbox("mr-review", "gpt-6.1")
        assert refused(lambda: hermes.hermes_toolsets("code", "den"), "may not change code") and hermes.hermes_toolsets("general", "den")


def test_switching_off_hits_only_that_model():
    table = {"sonnet 5": {**SONNET, "on": False}, "sonnet deep": {**SONNET, "names": [], "effort": "high"}, "gpt-6.1": GPT}
    from routing_overrides import backend_ok, model_choices
    with _host(), models.trial(table):
        assert model_choices() == ["sonnet deep", "gpt-6.1"]
        assert refused(lambda: routing.apply_model_choice(routing._CODE_ROW, "sonnet", True, backend_ok), "switched off")
        assert "switched off" in routing.model_choice_error("sonnet 5")
        assert models.off_problem("sonnet deep") == "" and models.off_problem("claude", "claude-sonnet-5") == "", "the same version is on elsewhere"
        a = CCAdapter(router=None, worktree_mgr=None, prompt_loader=None, envelope_parser=EnvelopeParser())
        with tempfile.TemporaryDirectory() as d:
            route = routing.replace(routing._CODE_ROW, backend="sonnet 5", model="claude-sonnet-5")
            try:
                a._one_turn(Worker("k", "r", d), route, "SYS", "P", resume=False)
                raise AssertionError("a model that is off must not start")
            except site_env.ModelDenied as e:
                assert "switched off" in str(e)
    with _host(), models.trial({"sonnet 5": {**SONNET, "on": False}, "sonnet 5.5": {**SONNET, "names": [], "model": "claude-sonnet-5-5"}}):
        assert models.off_problem("claude", "claude-sonnet-5") and not models.off_problem("sonnet 5.5"), "not everything with this text in it"


def test_a_model_in_use_stays():
    with ts._page() as page, _host(codex_login=True, MODEL_SECRETS="DEN_LOCAL_TOKEN"):
        both = {"gpt-6.1": GPT, "den": DEN}
        assert page.save({"models": both, "NATIVE_FALLBACK_MODEL": "gpt-6.1", "repo_model_pins": {"home/*": "den"}, "USAGE_CAP_FALLBACK_CHAIN": "den"})[0] == 200
        for change, setting, words in (
                ({"models": {**both, "den": {**DEN, "on": False}}}, "models", "in use"),
                ({"models": {**both, "gpt-6.1": {**GPT, "on": False}}}, "NATIVE_FALLBACK_MODEL", "switched off"),
                ({"models": {"den": DEN}}, "NATIVE_FALLBACK_MODEL", "not in the table"),
                ({"models": {"gpt-6.1": GPT}}, "repo_model_pins", "not the name"),
                ({"USAGE_CAP_FALLBACK_CHAIN": "den, opus"}, "USAGE_CAP_FALLBACK_CHAIN", "opus is not the name"),
                ({"NATIVE_FALLBACK_MODEL": "opus"}, "NATIVE_FALLBACK_MODEL", "not in the table")):
            code, out = page.save(change)
            assert code == 400 and words in out["errors"].get(setting, ""), (change, out)
        assert page.save({"models": {"gpt-6.1": GPT, "attic": ATTIC}, "repo_model_pins": {}, "USAGE_CAP_FALLBACK_CHAIN": "attic"})[0] == 200
        shown = page.view()["models"]
        assert shown["table"] == {"gpt-6.1": GPT, "attic": ATTIC} and shown["saved"] and shown["secrets"] == {"DEN_LOCAL_TOKEN": False}


def test_the_model_of_a_kind_of_work():
    """`rows.<row>.model`, which the Work tab saves, names a model of the table. A ticket may still ask for another one."""
    from routing_overrides import RoutingOverrides, backend_ok
    both = {"gpt-6.1": GPT, "den": DEN}
    with ts._page() as page, _host(codex_login=True, MODEL_SECRETS="DEN_LOCAL_TOKEN"):
        import settings_lists
        usual = lambda: {k["id"]: k.get("model") for k in settings_lists.kinds({})}["code"]
        assert page.save({"models": both, "NATIVE_FALLBACK_MODEL": "gpt-6.1"})[0] == 200
        assert usual() == "gpt-6.1", "the default of the table, by its name"
        code, out = page.save({"rows": {"code": {"model": "den"}, "mr-review": {"model": "den"}}})
        assert code == 200, out
        row = routing._CODE_ROW.with_model()
        assert (row.backend, row.model, row.adapter, row.backend_pinned) == ("den", DEN["model"], DEN["runs"], False)
        assert routing.apply_model_label(row, ["model:gpt-6.1"], "kim", backend_ok).backend == "gpt-6.1"
        assert usual() == "gpt-6.1", "what counts without the row's own"
        for diff in (SMALL, ORDINARY, FULL):
            with patch.object(routing, "MR_REVIEW_FULL_MODEL", "gpt-6.1"):
                assert routing.resolve_mr_review_tier(routing._MR_REVIEW_ROW.with_model(), diff)[3] == "den", "the row's own beats the size"
        code, out = page.save({"models": {**both, "den": {**DEN, "on": False}}})
        assert code == 400 and "in use by the row" in out["errors"]["models"], out
        code, out = page.save({"models": {"gpt-6.1": GPT}})
        assert code == 400 and "not the name" in out["errors"]["rows"], out
        # a file by hand may do it: the other overrides stay, and only this row starts nothing
        RoutingOverrides._validate({"models": {**both, "den": {**DEN, "on": False}}, "rows": {"code": {"model": "den"}}})
        assert page.save({"rows": {}, "models": {"gpt-6.1": GPT}})[0] == 200


def test_the_page_never_gets_a_secret():
    with ts._page() as page, _host(MODEL_SECRETS="DEN_LOCAL_TOKEN"):
        os.environ["DEN_LOCAL_TOKEN"] = KEY
        assert page.save({"models": {"den": DEN}, "NATIVE_FALLBACK_MODEL": "den"})[0] == 200
        seen = page.view()
        assert KEY not in json.dumps(seen) and seen["models"]["secrets"] == {"DEN_LOCAL_TOKEN": True}
        code, out = page.save({"models": {"den": {**DEN, "names": [KEY]}}})
        assert code == 400 and KEY not in json.dumps(out) and "secret in it" in out["errors"]["models"]
        assert KEY not in page.path.read_text() and KEY not in json.dumps([n[2] for n in page.notes])
        assert page.save({"MODEL_SECRETS": "VIKUNJA_TOKEN"})[0] == 400, "the page can't widen the list"


# ---------------------------------------------------------------- limits

def test_limits_count_per_login():
    with _host(CODEX_USAGE_CAP_SEVEN_DAY_THRESHOLD="90") as d, models.trial({"gpt-6.1": GPT, "opus 5": OPUS, "den": ATTIC}):
        assert models.reading("codex") is None and models.reading("claude") is None, "no reading, no percentage"
        assert not models.login_used_up("codex") and not models.login_used_up("claude")
        sessions = pathlib.Path(d, "home", "sessions", "2026")
        sessions.mkdir(parents=True)
        later = time.time() + 1000
        limits = {"primary": {"used_percent": 12.5, "window_minutes": 300, "resets_at": later},
                  "secondary": {"used_percent": 91, "window_minutes": 10080, "resets_at": later}}
        rows = [{"payload": {"type": "token_count", "info": None, "rate_limits": limits}}, {"payload": {"type": "token_count", "info": None}}]
        (sessions / ("rollout-x-%s.jsonl" % tc.TID)).write_text("\n".join(map(json.dumps, rows)) + "\nnot json token_count\n")
        models.note_codex(codex.rollout_limits(os.path.join(d, "home"), tc.TID))
        assert models.reading("codex") == {"five_hour": 12.5, "week": 91.0} and models.login_used_up("codex")
        assert not models.login_used_up("claude"), "the other login goes on"
        for junk in (None, {}, {"primary": 5}, {"primary": {"used_percent": "x", "window_minutes": 1}}):
            models.note_codex(junk)
        assert codex.rollout_limits(d, "../x") is None
        models.note_codex({"secondary": {"used_percent": 91, "window_minutes": 10080, "resets_at": time.time() - 5}})
        assert not models.login_used_up("codex") and models.reading("codex")["week"] == 0, "it reset"
        usage = pathlib.Path(d, "usage.json")
        usage.write_text(json.dumps({"five_hour_pct": 41, "seven_day_pct": 63}))
        with patch.object(cc, "FLEET_USAGE_FILE", str(usage)):
            assert models.reading("claude") == {"five_hour": 41.0, "week": 63.0}
        assert [models.login_of(n) for n in ("gpt", "opus", "den", "claude", "nope")] == ["codex", "claude", "", "claude", ""]


def test_only_an_error_says_that_a_key_is_used_up():
    for text, up in ((json.dumps({"error": "You've hit your usage limit. Try again later."}), True),
                     (json.dumps({"type": "result", "is_error": True, "result": "Credit balance is too low"}), True),
                     (json.dumps({"error": {"code": "insufficient_quota"}}), True), (json.dumps({"error": "HTTP 402: Insufficient credits"}), True),
                     (json.dumps({"type": "result", "result": "the docs say: insufficient_quota"}), False),
                     (json.dumps({"type": "result", "is_error": True, "result": "API Error: 429 overloaded"}), False),
                     ("I read that the credit balance is too low", False), ("", False), (None, False), ("[1]", False)):
        assert models.used_up(text) is up, text


# ---------------------------------------------------------------- whole runs, without Claude

FAKE_CLAUDE = """#!/usr/bin/env python3
import json, os, sys
with open(os.environ["FAKE_CLAUDE_RECORD"], "a") as f:
    f.write(json.dumps({"argv": sys.argv[1:], "url": os.environ.get("ANTHROPIC_BASE_URL"), "key": os.environ.get("ANTHROPIC_AUTH_TOKEN")}) + "\\n")
sys.stdin.read()
if os.environ.get("FAKE_CLAUDE_FAIL"):
    print(json.dumps({"type": "result", "is_error": True, "result": os.environ["FAKE_CLAUDE_FAIL"], "session_id": "s1"}))
else:
    status = "pass" if os.environ.get("FAKE_PASS") else "done"
    print(json.dumps({"type": "result", "result": json.dumps({"status": status, "summary": "s", "wake": []}), "session_id": "s1"}))
"""


def _all_harnesses(d):
    claude = os.path.join(d, "fake_claude.py")
    pathlib.Path(claude).write_text(FAKE_CLAUDE)
    os.chmod(claude, os.stat(claude).st_mode | stat.S_IEXEC)
    a = CCAdapter(router=None, worktree_mgr=None, prompt_loader=None, envelope_parser=EnvelopeParser(), claude_bin=claude,
                  codex=codex.CodexHarness(codex_bin=tc._fake_codex(d), home_root=os.path.join(d, "codex-homes"), sandbox_bin=tc._fake_sandbox_helper(d)),
                  hermes=hermes.HermesHarness(hermes_bin=th._fake_hermes(d), home_root=os.path.join(d, "hermes-homes")))
    a._alert_ops = lambda *args, **kw: None
    return a


def _run(a, d, row, capability, **env):
    """One turn of a row, the way _run_worker starts it: the row's model, then the turn with its fallbacks."""
    route = routing.replace(row, capability=capability, test_runner="pytest" if capability == "code" else "", mcp_config_path="", browser_mcp_config="",
                            env={"FAKE_CLAUDE_RECORD": os.path.join(d, "claude.jsonl"), **env}).with_model()
    if capability == "mr-review":
        text = json.dumps({"status": "pass", "summary": "<p>reviewed</p>", "wake": []})
        route.env.update(FAKE_TEXT=text, FAKE_PASS="1")
    w = Worker("vikunja:task:9401", "run-1", tc._git_repo(os.path.join(d, "wt")))
    return a._turn_with_envelope(w, route, "SYS", "{}", False, w.run_id), w, route


def _model_started(a, d, route):
    """The --model that Claude Code is started with for one turn on this route."""
    env = {"FAKE_CLAUDE_RECORD": os.path.join(d, "claude.jsonl"), **({"FAKE_PASS": "1"} if route.capability == "mr-review" else {})}
    route = routing.replace(route, test_runner="pytest" if route.capability == "code" else "", mcp_config_path="", browser_mcp_config="", env=env)
    w = Worker("vikunja:task:9403", "run-3", tc._git_repo(os.path.join(d, "wt")))
    assert a._turn_with_envelope(w, route, "SYS", "{}", False, w.run_id), route
    argv = tc._records(os.path.join(d, "claude.jsonl"))[-1]["argv"]
    assert w.model == argv[argv.index("--model") + 1]
    return w.model


def test_a_full_claude_id_starts_exactly_that_model():
    """Before and after the first save, wherever the id comes from. In the table of today() the default is also called claude."""
    exact = "claude-opus-5-5"

    def review(row):
        r = row.with_model()
        tier, _, r.model, r.backend, r.backend_pinned, _ = routing.resolve_mr_review_tier(r, FULL)
        assert tier == "full"
        return r
    for where in ("script", "row", "repo", "review"):
        with ts._page() as page, _host(claude=True) as d, _rows_are(code=dict(model_pin=exact) if where == "row" else {}) as rows, \
                patch.object(routing, "fleet_answer", lambda agent: exact if where == "script" else ""), \
                patch.object(routing, "FLEET_MODEL_SH", "a script" if where == "script" else ""), \
                patch.object(routing, "MR_REVIEW_FULL_MODEL", exact if where == "review" else "opus"):
            a = _all_harnesses(d)
            if where == "repo":
                assert page.save({"repo_model_pins": {"home/*": exact}})[0] == 200
            route = lambda: review(rows["review"]) if where == "review" else routing.apply_repo_model_pin(rows["code"].with_model(), project="home/garden")
            assert _model_started(a, d, route()) == exact, where
            code, out = page.save({"models": models.today()})
            assert code == 200, out
            assert "claude" in models.table()["claude-sonnet-5"]["names"] and route().backend == "claude"
            assert _model_started(a, d, route()) == exact, where
            # the entry that is called claude decides nothing for another model: not its right to change code, not that it is off
            sonnet, opus = models.table()["claude-sonnet-5"], models.table()["opus"]
            assert page.save({"models": {"opus": opus, "claude-sonnet-5": {**sonnet, "code": False}}})[0] == 200
            assert _model_started(a, d, route()) == exact, where
            assert page.save({"models": {"opus": opus, "claude-sonnet-5": {**sonnet, "on": False}}, "NATIVE_FALLBACK_MODEL": "opus"})[0] == 200
            assert _model_started(a, d, route()) == exact, where
            # a run that was routed before its model came into the table: the entry with this version decides
            old = route()
            for entry, words in (({"on": False}, "deep is switched off"), ({"code": False}, "'deep' may not change code")):
                with models.trial({"opus": opus, "deep": {"via": "claude", "model": exact, **entry}}):
                    try:
                        got = _model_started(a, d, old)
                    except (ValueError, site_env.ModelDenied) as e:
                        got = str(e)
                assert got == exact if where == "review" and "code" in entry else words in got, (where, got)


def test_claude_as_a_backend_is_the_login_and_in_a_ticket_a_name():
    from routing_overrides import backend_ok
    table = {"gpt-6.1": {**GPT, "names": ["claude"], "code": False}, "sonnet 5": SONNET, "gpt b": {**GPT, "model": "gpt-b", "names": []}}
    with _host(CODEX_BACKEND="gpt b"), models.trial(table):
        assert cc._backend_entry("claude") is None and cc.load_backend("claude") == (None, {}, None) and not cc._is_local_backend("claude")
        assert models.login_of("claude") == "claude" and models.may_change_code("claude", True, "claude-opus-5")
        assert models.for_codex("claude") == ("gpt b", "gpt-b") and codex.codex_model("claude")[0] == "gpt-b" and codex.codex_sandbox("code", "claude")
        assert routing.apply_model_choice(routing._CODE_ROW, "claude", True, backend_ok).backend == "gpt-6.1"


def test_a_granted_write_leaves_codex_on_a_claude_model():
    from routing_overrides import write_grant_codex_fallback
    for spec in ({"adapter": "cc"}, {"adapter": "cc", "backend": "claude"}):
        with ts._page() as page, _host(claude=True, codex_login=True, registry=REGISTRY, CODEX_BACKEND="chatgpt") as d, \
                tc._Env(EPH_WRITE_GRANT_CODEX_FALLBACK=json.dumps(spec)), _rows_are(code=dict(adapter="codex")) as rows:
            a = _all_harnesses(d)

            def started():
                route = rows["code"].with_model()
                assert route.adapter == "codex"
                return _model_started(a, d, write_grant_codex_fallback(route))
            assert started() == "claude-sonnet-5"
            rows["code"].backend = rows["code"].model_pin = "chatgpt"
            assert started() == "claude-sonnet-5", "the pin of a Codex row is no Claude model"
            rows["code"].backend = rows["code"].model_pin = ""
            table = models.today()
            assert page.save({"models": table})[0] == 200
            assert rows["code"].with_model().model != "claude-sonnet-5" and started() == "claude-sonnet-5"
            for pin in ("opus", "claude-opus-5-5"):
                os.environ["EPH_WRITE_GRANT_CODEX_FALLBACK"] = json.dumps({**spec, "model_pin": pin})
                assert started() == pin
            os.environ["EPH_WRITE_GRANT_CODEX_FALLBACK"] = json.dumps(spec)
            # the default is no Claude model: the first one in use on the Claude login, and without one the refusal stays
            table = {"chatgpt": table["chatgpt"], "sonnet": {**table["sonnet"], "on": False}, "big one": OPUS}
            code, out = page.save({"models": table, "NATIVE_FALLBACK_MODEL": "chatgpt"})
            assert code == 200 and started() == "claude-opus-5", out
            assert page.save({"models": {"chatgpt": table["chatgpt"]}})[0] == 200 and refused(started, "no model on the Claude login")


def test_an_overloaded_server_is_named():
    with _host() as d, models.trial({"den": DEN, "gpt-6.1": GPT, "sonnet 5": SONNET}):
        a, said = _all_harnesses(d), []
        a._post_ticket_note = lambda key, text, run_id: said.append(text)
        a._alert_ops = lambda text, **kw: said.append(text)
        for backend, adapter, who in (("sonnet 5", "cc", "Anthropic API"), ("claude", "cc", "Anthropic API"), ("den", "hermes", "Model den"),
                                      ("gpt-6.1", "codex", "Model gpt-6.1"), ("", "codex", "Model server")):
            said.clear()
            a._api_overload_giveup(Worker("vikunja:task:9404", "run-4", d), "run-4", 3, routing.replace(routing._CODE_ROW, backend=backend, adapter=adapter))
            assert len(said) == 2 and all(who + " overloaded" in t for t in said) and ("Anthropic" in "".join(said)) is (who[0] == "A"), said


def test_a_broker_with_only_a_codex_login():
    with ts._page() as page, _host(codex_login=True) as d:
        assert models.view()["table"] == {} and models.view()["signed_in"] == {"claude": False, "codex": True}
        table = CODEX_ONLY["models"]
        code, out = page.save(CODEX_ONLY)
        assert code == 200, out
        a = _all_harnesses(d)
        for capability, row, status in (("code", routing._CODE_ROW, "done"), ("mr-review", routing._MR_REVIEW_ROW, "pass")):
            result, w, route = _run(a, d, row, capability)
            assert result and result["status"] == status and route.adapter == "codex" and w.model == "gpt-test-codex", (capability, result)
            assert not getattr(w, "moved_to", None) and a._harness_of(w, route) == "codex"
        # the login is used up: the same run goes on with the other model, in its own harness, and stays there
        result, w, route = _run(a, d, routing._CODE_ROW, "code", FAKE_FAIL="You've hit your usage limit.")
        assert result and result["status"] == "done" and w.moved_to == ("attic", "glm-5-air", "cc") and a._harness_of(w, route) == "cc", result
        asked = tc._records(os.path.join(d, "claude.jsonl"))
        assert asked[-1]["url"] == ATTIC["url"] and asked[-1]["key"] == models.NO_KEY and "glm-5-air" in asked[-1]["argv"]
        assert a._turn_with_envelope(w, route, "SYS", "{}", True, w.run_id)["status"] == "done"
        assert "--resume" in tc._records(os.path.join(d, "claude.jsonl"))[-1]["argv"], "the next turn resumes the session of the fallback"
        # a repo with its own model never switches, and a model that may not change code is no fallback for code
        fixed = routing.replace(route, repo_model_pin="home/*")
        w = Worker("vikunja:task:9402", "run-2", tc._git_repo(os.path.join(d, "wt2")))
        assert a._turn_with_envelope(w, fixed, "SYS", "{}", False, w.run_id) is None and not getattr(w, "moved_to", None)
        assert page.save({"models": {**table, "attic": {**ATTIC, "code": False}}})[0] == 200
        assert _run(a, d, routing._CODE_ROW, "code", FAKE_FAIL="You've hit your usage limit.")[0] is None
        # at its limit by the reading, the login isn't even tried
        assert page.save({"models": table, "CODEX_USAGE_CAP_FIVE_HOUR_THRESHOLD": 95})[0] == 200
        models.note_codex({"primary": {"used_percent": 96, "window_minutes": 300, "resets_at": time.time() + 900}})
        rec = os.path.join(d, "codex.jsonl")
        result, w, _ = _run(a, d, routing._MR_REVIEW_ROW, "mr-review", FAKE_RECORD=rec)
        assert result["status"] == "pass" and w.moved_to[0] == "attic" and not tc._records(rec)


def test_a_broker_with_only_its_own_server():
    with ts._page() as page, _host(MODEL_SECRETS="DEN_LOCAL_TOKEN") as d:
        os.environ["DEN_LOCAL_TOKEN"] = KEY
        assert page.save(OWN_ONLY)[0] == 200
        assert models.view()["signed_in"] == {"claude": False, "codex": False}
        a, record = _all_harnesses(d), os.path.join(d, "claude.jsonl")
        for capability, row, status in (("code", routing._CODE_ROW, "done"), ("mr-review", routing._MR_REVIEW_ROW, "pass")):
            result, w, route = _run(a, d, row, capability)
            assert result and result["status"] == status and w.model == "glm-5-air", (capability, result)
            assert tc._records(record)[-1]["url"] == ATTIC["url"]
        assert a._harness_of(w, route) == "cc"
        # its key is used up: Hermes goes on with the other server, and gets the key that belongs to it
        rec = os.path.join(d, "hermes.jsonl")
        for capability, row in (("code", routing._CODE_ROW), ("mr-review", routing._MR_REVIEW_ROW)):
            text = json.dumps({"status": "pass" if capability == "mr-review" else "done", "summary": "s", "wake": []})
            result, w, route = _run(a, d, row, capability, FAKE_CLAUDE_FAIL="API Error: 402 insufficient credits", FAKE_RECORD=rec, FAKE_TEXT=text)
            assert result and w.moved_to == ("den", "qwen3-32b", "hermes") and a._harness_of(w, route) == "hermes", (capability, result)
            assert tc._records(rec)[-1]["key"] == KEY and w.turn_wall_clock > a.route_wall_clock(route, capability)
        # nothing left: it says so, and tries each one once
        tried = len(tc._records(record))
        said = []
        with patch.object(a, "_loud_fail_all_backends", lambda w, r, run, names: said.append(names)):
            assert _run(a, d, routing._CODE_ROW, "code", FAKE_CLAUDE_FAIL="Credit balance is too low", FAKE_ERROR="insufficient_quota", FAKE_EXIT_CODE="1")[0] is None
        assert said == [["attic", "den"]] and len(tc._records(record)) == tried + 1


# ---------------------------------------------------------------- Test it

@contextlib.contextmanager
def _server(answers, wait=0):
    """A model server: {path: (status, body, headers)}, 404 for anything else. Yields (its address, what it was asked). `wait`:
    seconds before each answer, and none comes any more once the test is done with it."""
    asked, done = [], threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def _any(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            asked.append((self.command, self.path, dict(self.headers), body))
            if wait and done.wait(wait):
                return
            status, out, headers = (answers.get(self.path) or (404, "nope", {}))
            self.send_response(status)
            for k, v in headers.items():
                self.send_header(k, v)
            self.end_headers()
            with contextlib.suppress(OSError):
                self.wfile.write(out.encode())
        do_GET = do_POST = _any

        def log_message(self, *args):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield "http://127.0.0.1:%d" % server.server_port, asked
    finally:
        done.set()
        server.shutdown()
        server.server_close()


@contextlib.contextmanager
def _trickles(start):
    """A server that sends `start`, then one byte after the other for 20 seconds. Yields (its address, set when it is hung up
    on before that)."""
    ended = threading.Event()

    def serve():
        with contextlib.suppress(OSError):
            line, _ = server.accept()
            with line:
                line.sendall(start)
                for _ in range(400):
                    line.sendall(b"x")
                    if ended.wait(0.05):
                        return
            return                      # it came to its own end, nobody hung up
        ended.set()
    with socket.create_server(("127.0.0.1", 0)) as server:
        threading.Thread(target=serve, daemon=True).start()
        try:
            yield "http://127.0.0.1:%d" % server.getsockname()[1], ended
        finally:
            ended.set()


LISTED = (200, json.dumps({"data": [{"id": "qwen3-32b"}, {"id": "glm-5-air"}, {"id": "bad id"}]}), {})


def test_test_it():
    def test(url, secret="", via="own"):
        return model_test.test(via, url, secret)
    with _host(MODEL_SECRETS="DEN_LOCAL_TOKEN", codex_login=True, HTTP_PROXY="http://127.0.0.1:1", http_proxy="http://127.0.0.1:1"):
        with _server({"/v1/models": LISTED[:2] + ({},), "/v1/chat/completions": (400, "{}", {})}) as (url, asked):
            # one name of the three has a space in it, so it is no name of a model
            got = test(url)
            assert got["text"] == "It answers and has 2 models. It speaks the OpenAI chat API, so it runs in Hermes.", got
            assert got["speaks"] == ["hermes"] and got["models"] == ["qwen3-32b", "glm-5-air"]
            assert not any("Authorization" in h or "x-api-key" in {k.lower() for k in h} for _, _, h, _ in asked)
            assert [(m, p, b) for m, p, _, b in asked if m == "POST"] == [("POST", "/v1/messages", b"{}"), ("POST", "/v1/chat/completions", b"{}")]
            assert test(url, "DEN_LOCAL_TOKEN")["text"].endswith("not set on the host yet.")
            os.environ["DEN_LOCAL_TOKEN"] = KEY
            asked.clear()
            assert test(url, "DEN_LOCAL_TOKEN")["st"] == "ok" and asked[0][2]["Authorization"] == "Bearer " + KEY
            asked.clear()
            for name in ("VIKUNJA_TOKEN", "BROKER_HMAC_SECRET", "PATH", "DEN_OTHER"):
                assert test(url, name)["st"] == "fail", name
            assert not asked, "nothing is sent with a secret that models may not use"
        with _server({"/v1/messages": (400, "{}", {})}) as (url, _):
            assert test(url)["text"] == "It answers. It speaks the Anthropic Messages API, so it runs in Claude Code."
        with _server({"/v1/models": LISTED, "/v1/messages": (422, "{}", {}), "/v1/chat/completions": (400, "{}", {})}) as (url, _):
            assert test(url)["speaks"] == ["cc", "hermes"]
        with _server({}) as (url, _):
            assert "speaks neither" in test(url)["text"]
        # what the other side writes is never shown, a key that it repeats least of all
        echo = {p: (401, "bad key " + KEY, {}) for p in ("/v1/models", "/v1/messages", "/v1/chat/completions")}
        with _server(echo) as (url, _):
            got = test(url, "DEN_LOCAL_TOKEN")
            assert got["text"] == "It refused the key in DEN_LOCAL_TOKEN." and KEY not in json.dumps(got)
            assert test(url)["text"].startswith("It asks for a key")
        with _server({}) as (other, reached):
            moved = {p: (307, "", {"Location": other + p}) for p in echo}
            with _server(moved) as (url, _):
                assert "another address" in test(url, "DEN_LOCAL_TOKEN")["text"] and not reached, "no redirect is followed"
        # Each limit by itself: the other one is longer than the server needs, so without the first its answer would arrive.
        with _server({"/v1/models": LISTED}, wait=20) as (url, _), patch.multiple(model_test, STEP_S=0.2, ALL_S=60):
            got = test(url)
            assert "Nobody answers" in got["text"], got
        # one that sends a byte now and then keeps no test waiting: not in the head, not in the body
        cut = socket.socket.shutdown

        def cut_and_wait(sock, how):
            cut(sock, how)
            for t in threading.enumerate():
                if t.name == "model-test":
                    t.join(10)
        for start in (b"", b"HTTP/1.0 200 OK\r\n\r\n"):
            # the second time the thread that asks is done with the cut line first, and what it got by then is no answer
            for shutdown in (cut, cut_and_wait):
                with _trickles(start) as (url, ended), patch.multiple(model_test, STEP_S=60, ALL_S=0.6), \
                        patch.object(socket.socket, "shutdown", shutdown):
                    got = test(url)
                    assert "Nobody answers" in got["text"], (start, got)
                    assert ended.wait(10), "the limit closes the connection, long before the server would"
        assert "Nobody answers" in test("http://127.0.0.1:1")["text"]
        assert test("")["st"] == "ask" and test("den.example.com")["st"] == "ask" and "/v1" in test("http://den.example.com/v1")["text"]
        assert test("", via="codex")["st"] == "ok" and test("", via="claude")["text"] == "The host is not signed in to Claude."
        for body in ({}, {"via": "host"}, {"via": "own", "url": 5}, {"via": "own", "more": "x"}):
            assert model_test.answer(None, body, "kim", True)[0] == 400, body


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("  PASS ", name)

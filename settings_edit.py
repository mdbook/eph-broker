"""settings_edit.py: what the Settings page reads and saves, GET and POST /actions/setup*.

Every change goes through commit(), the one way into settings.json from a request:

  1. the page names the revision it was made for. Another one by now is a 409 that says who saved, and nothing is lost
  2. each name and value is checked against settings_table.py. What is only for the host is refused by its name here,
     whatever was sent, and so is one that the service sets, or a value with a secret in it
  3. the broker's own parsers check the result, together with what the older files say
  4. a child process starts a broker with the new settings, up to the point where it would take work. A save can not
     leave a broker behind that no longer starts
  5. all of it is written in one step, or nothing. Then the settings reload, like with SIGHUP

A save, an undo and an import each write one line in the access log: who, and each setting before and after. Secrets are
known here by name only: whether one is set, never its value (hide).
"""
import json, logging, os, re, subprocess, sys, threading

import access_file
import config_paths
import instructions
import models
import settings_file
import settings_table as table
import site_env

log = logging.getLogger("eph-broker.settings")

FILE = settings_file.FILE
IN_SERVICE = "set in the service, change it there"
START_CHECK_S = 120
SHOWN = 300                             # characters of a value in the access log
_saving = threading.Lock()              # one change at a time, its checks too

_SECRET_NAME = re.compile(r"TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|API_?KEY|_KEY$", re.I)
# somebody:something@ in an address, for http also one of them alone
_LOGIN = re.compile(r"""(?:(?<=https://)|(?<=http://)|(?<=://)(?=[^/\s@]*:))[^/\s@"']+@""")
_VARIABLE = re.compile(r"[A-Z][A-Z0-9_]*")
HIDDEN = "(hidden)"


# ---------------------------------------------------------------- secrets

def secret_names():
    """The names in the environment that hold secrets: one that says so, and one that a setting such as
    GITLAB_PUSH_TOKEN_ENV points to."""
    names = {n for n in os.environ if _SECRET_NAME.search(n) and (table.find(n) is None or n == "VIKUNJA_TOKEN")}
    for name, setting in table.SETTINGS.items():
        if setting.where == "secret" and name != "VIKUNJA_TOKEN":
            names |= set(_VARIABLE.findall(os.environ.get(name) or setting.default or ""))
    names |= set(models.allowed_secrets())
    return names & set(os.environ)


def _secret_values():
    values = {os.environ[n] for n in secret_names()}
    return sorted((v for v in values if len(v) >= 8 and not v.startswith("/")), key=len, reverse=True)


def hide(value, secrets=None):
    """The value without any secret in it: what is shown, logged or sent goes through here."""
    secrets = _secret_values() if secrets is None else secrets
    if isinstance(value, dict):
        return {hide(k, secrets): hide(v, secrets) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [hide(v, secrets) for v in value]
    if not isinstance(value, str):
        return value
    for secret in secrets:
        value = value.replace(secret, HIDDEN)
    return _LOGIN.sub(HIDDEN + "@", value)


def _variables(setting, value):
    """{the name of a variable that a secret comes from: whether it is set}. A text that may be a secret itself, put there by
    mistake, is left out."""
    if setting.name == "VIKUNJA_TOKEN":
        return {}
    names = [entry.rpartition("=")[2].strip() for entry in str(value or setting.default or "").split(",")]
    return {n: bool(os.environ.get(n)) for n in names if _VARIABLE.fullmatch(n) and (
        n == setting.default or n in os.environ or _SECRET_NAME.search(n))}


def value_problem(name, value):
    """Why this can't be saved, "" when it can: the table, and that no secret is in it."""
    why = table.problem(name, value)
    if not why and hide(value) != value:
        why = "has a secret in it. A secret stays in the environment of the service"
    return why


# ---------------------------------------------------------------- what counts now

def in_service(name):
    """Why a saved value would not count, "" when it would."""
    if name == "routes" and os.getenv("ROUTES_PATH"):
        return "ROUTES_PATH names the file with the routes, change it there"
    return IN_SERVICE if table.in_environment(name) and name in site_env.SERVICE else ""


def _json_file(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError, RecursionError):
        return None


class Older:
    """The files from before settings.json, as they are now, and what they say about a setting."""

    def __init__(self, plain=None):
        import repo_catalog
        import routing
        from routing_overrides import OVERRIDES
        try:
            self.doc = site_env.read_config()
        except site_env.BrokerConfigError:
            self.doc = plain or {}
        if not isinstance(self.doc.get("settings", {}), dict):
            self.doc = {**self.doc, "settings": {}}
        self.site = {}
        try:
            site_env.load(site_env.SITE_ENV, self.site)
        except (OSError, UnicodeDecodeError):
            pass
        self.routes, self.overrides = routing.ROUTES_PATH, OVERRIDES.path
        self.aliases = repo_catalog.ALIASES_FILE

    def find(self, name):
        """(the file that has it, its value), or ("", None)."""
        broker = os.path.basename(site_env.BROKER_CONFIG)
        if table.in_environment(name):
            if name in self.doc.get("settings", {}):
                return broker, self.doc["settings"][name]
            return (os.path.basename(site_env.SITE_ENV), self.site[name]) if name in self.site else ("", None)
        part, dot, key = name.partition(".")
        if part in self.doc:
            source, found = broker, self.doc[part]
        elif part in ("model_denylist", "hold_labels", "capabilities", "trackers"):
            return "", None                     # these are only there
        elif part in ("rows", "row_concurrency", "repo_model_pins", "trusted_creators", "models"):
            source, found, dot, key = os.path.basename(self.overrides), _json_file(self.overrides), ".", part
        elif part == "routes":
            source, found, dot, key = os.path.basename(self.routes), _json_file(self.routes), ".", part
        else:
            path = self.aliases if part == "repo-aliases" else os.path.join(config_paths.config_dir(), part + ".json")
            source, found = os.path.basename(path), _json_file(path)
        if dot:
            return (source, found[key]) if isinstance(found, dict) and key in found else ("", None)
        return (source, found) if found is not None else ("", None)


def _same(setting, one, other):
    """Whether two values of a setting mean the same. None is unset, then the default counts."""
    def plain(value):
        if value is None:
            return setting.default
        try:
            return table.clean(setting, value)
        except ValueError:
            return value
    return plain(one) == plain(other)


def _counting(name, doc):
    """A part of the files as it counts. What a connection is called is only for the page, and that needs no restart."""
    import connections
    value = doc.get(name)
    if name != "trackers":
        return value
    return [e for e in (connections.plain(e) for e in value or [] if isinstance(e, dict)) if e]


def _entry(setting, older, saved, merged):
    name, why = setting.name, table.on_host(setting)
    out = {"name": name, "type": setting.kind, "default": setting.default, "live": setting.live, "where": setting.where}
    out.update({k: v for k, v in (("note", setting.note), ("choices", list(setting.choices)), ("min", setting.low),
                                  ("max", setting.high), ("more_than_min", setting.above), ("host", why)) if v not in ("", [], None)})
    if "<" in name:
        return out                              # it stands for many
    source, value = older.find(name)
    held = in_service(name)
    if held:
        out["service"] = held
    if name in site_env.SERVICE and table.in_environment(name):
        source, value = "service", site_env.SERVICE_ENV[name]
    elif name in saved and not held:
        source, value = "settings.json", saved[name]
    out["source"] = source or "default"
    if table.in_environment(name):
        out["restart"] = not _same(setting, value, os.environ.get(name))
    elif name in ("routes", "hold_labels", "trackers"):
        out["restart"] = _counting(name, merged) != _counting(name, site_env.CONFIG)
    else:
        out["restart"] = False
    if setting.where == "secret":
        out["secrets"] = _variables(setting, value)
        out["set"] = bool(os.environ.get(name)) if name == "VIKUNJA_TOKEN" else any(out["secrets"].values())
    elif why and (setting.kind in ("object", "list") or setting.where in ("run", "guard") and setting.kind == "text"):
        out["set"] = value not in (None, "")    # a command or a rule for the workers may have anything in it
    else:
        try:
            out["value"] = setting.default if value is None else table.clean(setting, value)
        except ValueError:
            out["value"], out["invalid"] = value, True
    return out


def view(broker):
    """GET /actions/setup: every setting with its value, where that comes from and how it can change, the connections and the
    file."""
    import settings_links
    config = getattr(broker, "config", None)
    older, saved = Older(getattr(config, "plain", None)), FILE.values or {}
    merged = site_env.with_saved(older.doc, FILE.values)
    named = {n for n in {*os.environ, *saved, *older.site, *older.doc.get("settings", {})}
             if n not in table.SETTINGS and table.find(n)}
    secrets = _secret_values()
    settings = [hide(_entry(table.find(n) or table.SETTINGS[n], older, saved, merged), secrets)
                for n in [*table.SETTINGS, *sorted(named)]]
    refused = problems(broker, saved, older.doc) if saved and not FILE.problem else {}
    saves = [{k: s.get(k) for k in ("at", "who", "names")} for s in reversed(FILE.undoable())]
    now = {s["name"]: s.get("value") for s in settings}
    return {"ok": True, "revision": FILE.revision, "settings": settings, "undo": saves, "models": hide(models.view(), secrets),
            "instructions": {"write": instructions.available(), "sign": hide(instructions.command(), secrets)},
            "connections": hide(settings_links.view(now.get, merged.get("trackers")), secrets),
            "file": {"state": "broken" if FILE.problem else "missing" if FILE.values is None else "refused" if refused else "ok",
                     "problem": FILE.problem, "refused": hide(refused, secrets), "writable": FILE.writable()}}


# ---------------------------------------------------------------- the checks

def _maps(value, inside):
    """Whether this is an object whose values all pass `inside`. Comments are left out."""
    return isinstance(value, dict) and all(k.startswith("_") or inside(v) for k, v in value.items())


def _globs(value):
    return isinstance(value, list) and all(isinstance(v, str) and v for v in value)


def _part_problem(broker, name, value, values):
    """What is wrong with a setting that is part of a JSON file. `values`: everything that is saved with it."""
    from routing_overrides import SAVED_KEYS, RoutingOverrides
    import connections
    import runtime_settings
    part, dot, key = name.partition(".")
    if dot:
        try:
            runtime_settings.constraints({key: value}, broker.runtime_settings.constraint_defaults)
        except (ValueError, TypeError, OverflowError) as e:
            return "the broker can't use this value: %s" % e
    elif name == "windows":
        return broker.config.windows_problem(value) or ""
    elif name == "trackers":
        return connections.problem(value)
    elif name in SAVED_KEYS:
        routes = values.get("routes")
        try:
            RoutingOverrides._validate({name: value}, None if routes is None else
                                       [r.get("id") for r in routes if isinstance(r, dict)])
        except (ValueError, TypeError) as e:
            return str(e)
    elif name == "cd-tier":
        shapes = {"full_patterns": lambda v: _maps(v, _globs), "extra_patterns": lambda v: _maps(v, _globs),
                  "repo_patterns": lambda v: _maps(v, lambda w: _maps(w, _globs)), "default_full_repos": lambda v: _maps(v, _globs)}
        for key, good in shapes.items():
            if key in value and not good(value[key]):
                return "%s must map names to lists of patterns" % key
    elif name == "deploy-paths":
        if not _maps(value, lambda v: isinstance(v, dict) and _globs(v.get("no_deploy_paths", []))):
            return "must map each repo to an object, and no_deploy_paths to a list of patterns"
    elif name == "repo-aliases" and not _maps(value, lambda v: isinstance(v, dict)):
        return "must map each repo to an object"
    return ""


def problems(broker, values, doc):
    """{setting: why} for settings that the running broker would refuse, with `doc` as the broker config below them."""
    if getattr(broker, "runtime_settings", None) is None:
        return {}
    from routing_overrides import OVERRIDES
    table_now = values.get("models", (_json_file(OVERRIDES.path) or {}).get("models"))
    with models.trial(table_now):               # the other settings name models of the table that would count then
        out = _problems(broker, values, doc)
        return out if out else _model_problems(broker, values)


def _model_problems(broker, values):
    """{setting: why} for a model that something still uses, and that is switched off or not there any more. The names in
    `rows` and `repo_model_pins` that don't exist are found by their own check."""
    import routing
    out, now = {}, models.table()
    fixed = values.get("NATIVE_FALLBACK_MODEL", broker.runtime_settings.defaults["NATIVE_FALLBACK_MODEL"])
    try:
        routing.check_default_model(str(fixed), now is not None)
    except ValueError as e:
        out["NATIVE_FALLBACK_MODEL"] = str(e)
    if now is None:
        return out
    chain = [n.strip() for n in str(values.get("USAGE_CAP_FALLBACK_CHAIN", "")).split(",") if n.strip()]
    for name in chain:
        if models.find(name) is None:
            out["USAGE_CAP_FALLBACK_CHAIN"] = "%s is not the name of a model" % name[:80]
    pins = [(pattern, pin) for pattern, pin in values.get("repo_model_pins", {}).items()]
    used = [(name, "the fallback models") for name in chain]
    used += [(name, "the repo " + pattern) for pattern, pin in pins for name in (pin.values() if isinstance(pin, dict) else [pin])]
    used += [(fields[f], "the row " + row) for row, fields in values.get("rows", {}).items()
             for f in ("backend", "model_pin", "model") if fields.get(f)]
    used += [(r["model"], "the row %s" % r.get("id")) for r in values.get("routes", []) if isinstance(r, dict) and r.get("model")]
    for name, by in used:
        hit = models.find(name)
        if hit and models.off_problem(hit[0]):
            out["models"] = "%s is still in use by %s. Pick another model there first" % (name, by)
    return out


def _problems(broker, values, doc):
    out = {name: why for name, why in ((n, _part_problem(broker, n, v, values)) for n, v in values.items()
                                       if not table.in_environment(n)) if why}
    out.update(broker.runtime_settings.problems(site_env.with_saved(doc, values)))
    return out


def start_problem(values):
    """Why a broker with these settings would not start, "" when it would. It is tried in a child process, which has what
    the service gave this one and nothing that a file set."""
    code = ("import json, sys; sys.path.insert(0, %r); import settings_file; settings_file.FILE.trial(json.load(sys.stdin)); "
            "import app; app.check_start()") % config_paths.HERE
    try:
        run = subprocess.run([sys.executable, "-c", code], cwd=config_paths.HERE, env=site_env.SERVICE_ENV, timeout=START_CHECK_S,
                             input=json.dumps(values), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, encoding="utf-8",
                             errors="replace")
    except (OSError, subprocess.SubprocessError) as e:
        return "the check did not finish (%s)" % type(e).__name__
    if run.returncode == 0:
        return ""
    lines = [line.strip() for line in run.stderr.splitlines() if line.strip()]
    return re.sub(r"^[\w.]+(Error|Exception|Exit|Broken): ", "", lines[-1] if lines else "no reason given")[:500]


# ---------------------------------------------------------------- the changes

def _last_save():
    saves = FILE.undoable()
    return {k: saves[-1].get(k) for k in ("at", "who", "names")} if saves else None


def not_now(body):
    """The answer when the file is not what the page has seen, or can't be changed; None when it can."""
    FILE.load()
    if body.get("revision") != FILE.revision:
        last = _last_save()
        return 409, {"ok": False, "revision": FILE.revision, "last": last,
                     "error": "%s in the meantime. Nothing was saved; load the settings again"
                              % ("%s saved" % last["who"] if last else "the file was changed")}
    if not FILE.writable():
        return 409, {"ok": False, "error": "the broker can't write in the folder of settings.json"}
    return None


def broken():
    if FILE.problem:
        return 409, {"ok": False, "error": "settings.json is broken (%s). Repair it, or undo to go back to the last good one"
                                           % FILE.problem}
    return None


def _shown(value):
    text = table.as_text(value) if value is not None else None
    return text if text is None or len(text) <= SHOWN else text[:SHOWN] + "..."


def commit(broker, new, revision, user, what, may_roles, raw=None, undo=False):
    """Check the settings `new` and put them in the place of those in the file; None stands for no file. `raw`: these exact
    bytes, for undo. `revision` is the one that the page has seen, not FILE.revision: the checks take seconds, and a SIGHUP
    can read another file in between. Call it with _saving held and after not_now(). -> (code, answer)."""
    old, doc = FILE.values or {}, FILE.doc
    after = new or {}
    names = sorted(n for n in {*old, *after} if old.get(n) != after.get(n) or (n in old) != (n in after))
    if not names and not undo:
        return 200, {"ok": True, "changed": [], "revision": FILE.revision}
    errors = {}
    if not may_roles:
        errors = {n: "decides who gets in, so it needs broker.roles too" for n in names if table.find(n).where == "access"}
    if not errors:
        errors = problems(broker, after, Older(broker.config.plain).doc)
    if not errors:
        why = start_problem(new)
        if why:
            field = next((n for n in names if n in why), "routes" if "routes" in names and "route" in why else "settings")
            errors = {field: "the broker would not start again: " + why}
    if errors:
        return 400, {"ok": False, "error": "nothing was saved", "errors": hide(errors)}
    changes = hide({n: {"before": old.get(n), "after": after.get(n)} for n in names})
    try:
        FILE.replace(settings_file.text_of(new, doc) if raw is None and new is not None else raw,
                     revision, str(user)[:256], names, undo)
    except settings_file.Changed:
        return 409, {"ok": False, "error": "the settings were changed in the meantime. Nothing was saved; load them again"}
    except OSError as e:
        log.error("settings: %s was not saved (%s)", FILE.path, type(e).__name__)
        return 409, {"ok": False, "error": "could not save settings.json (%s)" % type(e).__name__}
    log.info("settings: %s by %s: %s", what, json.dumps(str(user)[:64]), ", ".join(names))
    access_file.LOG.write("person:" + str(user)[:256], "settings " + what,
                          changes={n: {k: _shown(v) for k, v in c.items()} for n, c in changes.items()})
    reload(broker)
    return 200, {"ok": True, "changed": names, "revision": FILE.revision,
                 "restart": [n for n in names if not table.find(n).live]}


def reload(broker):
    """Use what the file has now, the way SIGHUP does. What needs a restart waits for one."""
    import repo_catalog
    from routing_overrides import OVERRIDES
    broker.config.reload()
    OVERRIDES.reload(force=True)
    repo_catalog.invalidate()


def _used(values):
    """The instructions that the routes of these settings name."""
    routes = (values or {}).get("routes")
    return {r["prompt"] for r in routes if isinstance(r, dict) and isinstance(r.get("prompt"), str)} if isinstance(routes, list) else set()


def _write_texts(texts, new):
    """Put new instructions down, for the kinds of work that get them with this save. -> ({name: its files}, errors)."""
    made = {}
    for name, text in texts.items():
        try:
            if not instructions.available():
                raise instructions.Refused("can't be written here, this installation can't build prompts")
            if name not in _used(new):
                raise instructions.Refused("belongs to no kind of work of this save")
            both = [text, instructions.clean(text.get("text"))]     # as it was sent and as it would be kept
            if hide(both) != both:
                raise instructions.Refused("has a secret in it. Workers get theirs from the host")
            made[name] = instructions.write(name, text.get("text"), text.get("may"))
        except (instructions.Refused, OSError) as e:
            _forget_texts(made, None)
            return {}, {"text": str(e) if isinstance(e, instructions.Refused) else "could not be saved (%s)" % type(e).__name__}
    return made, {}


def _forget_texts(made, values):
    """Take the files away again that no kind of work uses, because the save did not happen."""
    for name in set(made) - _used(values):
        instructions.drop(made[name])


def save(broker, body, user, may_roles):
    """POST /actions/setup {"revision", "set": {name: value}, "reset": [name]}: a reset takes the setting out of the file.
    With "texts": {"yours/report": {"text", "may"}} it also writes the new instructions that a route in "set" names. They
    are not signed, so that kind of work waits (instructions.py)."""
    given, reset, texts = body.get("set", {}), body.get("reset", []), body.get("texts", {})
    if not isinstance(texts, dict) or not all(isinstance(t, dict) and not set(t) - {"text", "may"} for t in texts.values()):
        return 400, {"ok": False, "error": "texts must map names to a text and what it may do"}
    if set(body) - {"revision", "set", "reset", "texts"} or not isinstance(given, dict) or not isinstance(reset, list) \
            or not all(isinstance(n, str) for n in reset) or set(given) & set(reset):
        return 400, {"ok": False, "error": "send revision, set (an object) and reset (a list), a name in only one of them"}
    with _saving:
        stop = not_now(body) or broken()
        if stop:
            return stop
        new, errors = dict(FILE.values or {}), {}
        for name in reset:
            setting = table.find(name)
            if setting is None or table.on_host(setting):
                errors[name[:80]] = table.problem(name, None)
            new.pop(name, None)
        for name, value in given.items():
            why = value_problem(name, value) or in_service(name)
            if why:
                errors[name[:80]] = why
            else:
                new[name] = table.clean(table.find(name), value)
        made = {}
        if not errors:                          # the files first: whether a broker with these settings starts needs them
            made, errors = _write_texts(texts, new)
        if errors:
            return 400, {"ok": False, "error": "nothing was saved", "errors": errors}
        try:
            return commit(broker, new, body["revision"], user, "saved", may_roles)
        finally:
            _forget_texts(made, FILE.values)


def undo(broker, body, user, may_roles):
    """POST /actions/setup-undo {"revision"}: back to what was there before the last save, again and again. With a broken file
    it is back to the last good one."""
    with _saving:
        stop = not_now(body)
        if stop:
            return stop
        if FILE.problem:
            if FILE.values is None:
                return 409, {"ok": False, "error": "there is no good settings.json to go back to. Repair the file by hand"}
            return commit(broker, FILE.values, body["revision"], user, "repaired", may_roles, raw=FILE.good, undo=True)
        saves = FILE.undoable()
        if not saves:
            return 409, {"ok": False, "error": "there is no save to undo" + (
                ", the file was changed by hand since the last one" if FILE.saves() else "")}
        before = saves[-1]["before"]
        try:
            values = None if before is None else settings_file.parse(before.encode("utf-8"))[1]
        except settings_file.Broken as e:
            return 409, {"ok": False, "error": "what was there before can't be used any more: %s" % e}
        return commit(broker, values, body["revision"], user, "undone", may_roles, undo=True,
                      raw=None if before is None else before.encode("utf-8"))


# ---------------------------------------------------------------- the requests

def show(handler, broker, asked):
    """GET /actions/setup, /actions/setup-lists, /actions/setup-import and /actions/setup-restart."""
    import settings_import
    import settings_lists
    if asked.route.name == "setup":
        return handler._reply(200, view(broker))
    if asked.route.name == "setup_lists":
        return handler._reply(*settings_lists.answer(asked.sent))
    if asked.route.name == "setup_restart":
        return handler._reply(200, broker.restart.status())
    return handler._reply(*settings_import.preview(broker))


def change(handler, broker, asked):
    """POST /actions/setup, -undo and -import, and -test, -model-test, -check and -restart, which save no setting. The caller
    is checked already (access_gate.py)."""
    import actions
    import model_test
    import restart
    import settings_import
    import settings_links
    import ticket_check
    raw = handler._body()
    if raw is None:
        return None
    verb = asked.rest_of_action()
    try:
        body = json.loads(raw or b"{}")
    except (ValueError, RecursionError):
        body = None
    if not isinstance(body, dict):
        actions.audit(asked.user, verb, "-", "bad-json")
        return handler._reply(400, {"ok": False, "error": "body must be a JSON object"})
    may_roles = asked.rules is None or asked.can("broker.roles")
    do = {"setup": save, "setup-undo": undo, "setup-import": settings_import.save, "setup-test": settings_links.test,
          "setup-model-test": model_test.answer, "setup-restart": restart.answer,
          "setup-check": lambda broker, body, user, may_roles: ticket_check.check(broker, body, asked)}[verb]
    try:
        code, out = do(broker, body, asked.user, may_roles)
    except BaseException as e:
        actions.audit(asked.user, verb, "-", "error-" + type(e).__name__)
        raise
    named = [body["name"]] if verb == "setup-test" and code not in (400, 404) else \
        [body["do"]] if verb == "setup-restart" and code != 400 else []
    actions.audit(asked.user, verb, ",".join(out.get("changed") or out.get("errors") or named) or "-",
                  "ok" if code < 300 else "refused-%d" % code)
    return handler._reply(code, out)

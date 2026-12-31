"""Atomic, last-good routing overrides; environment-backed Route templates remain defaults."""
import json
import fnmatch
import logging
import os
import re
import tempfile
import threading
import config_paths
import settings_file
from dataclasses import replace

log = logging.getLogger("eph-broker.routing-overrides")


def templates():
    """{row_key: Route template} for every built-in and routes.json row: the rows overrides may name."""
    import routing
    rows = {r.row_key: r for r in vars(routing).values() if isinstance(r, routing.Route)}
    rows.update({r.row_key: r for _, _, _, r in routing.Router().rows})
    return rows


def waiting_routes():
    """The ids of the routes in settings.json that this broker has not loaded: a kind of work that was added on the page has
    its limits, name and model from the same save, and the row itself after a restart."""
    routes = (settings_file.FILE.values or {}).get("routes")
    return {r["id"] for r in routes if isinstance(r, dict) and isinstance(r.get("id"), str)} \
        if isinstance(routes, list) else set()


def _text_problem(value, most):
    return not isinstance(value, str) or not value.strip() or len(value) > most or not value.isprintable()


def check_row(name, fields, route):
    """`route` with these overrides, or ValueError. `route` is None for a row that only counts after a restart."""
    import routing
    for field, most in EXTRA_TEXT.items():
        if field in fields and _text_problem(fields[field], most):
            raise ValueError(f"{field} must be one line of text, {most} characters at most")
    if type(fields.get("paused", False)) is not bool:
        raise ValueError("paused must be true or false")
    if fields.get("model") and fields.get("model_pin"):
        raise ValueError("set model, which a ticket may change, or model_pin, not both")
    if "repos" in fields:
        repos = fields["repos"]
        if route is None or route.from_config or route.capability not in ("code", "general"):
            raise ValueError("repos in rows is for built-in rows that change code; a row of your own has its list in routes")
        if not isinstance(repos, list) or not all(isinstance(r, str) and os.path.isabs(r) for r in repos):
            raise ValueError("repos must be a list of absolute paths")
    route = with_fields(route or replace(routing._READ_ROW, row_id=name, from_config=True), fields)
    if route.default_model:
        RoutingOverrides._pin_name(route.default_model)
        routing.on_row_model(route)          # a harness this row can't have is refused here
    return route


def with_fields(route, fields):
    """The template `route` with the overrides of its row. `model` is a default, so it takes the place of a pin."""
    fields = {k: v for k, v in fields.items() if k not in EXTRA_FIELDS}
    if "model" in fields:
        model = fields.pop("model")
        fields = {"model_pin": "", "pin": False, **fields, "default_model": model} if model else fields
    return replace(route, **fields)


def backend_ok(name):
    """True when `name` is a usable spawn-registry backend. Registry metadata only: never opens a backend's
    credential file, so it is safe on a reload or a request thread."""
    from adapters.cc import _backend_entry
    entry = _backend_entry(name)
    return isinstance(entry, dict) and bool(
        isinstance(entry.get("codex"), dict) and entry["codex"].get("model") or
        entry.get("kind") == "claude" or
        entry.get("kind") == "local" and entry.get("env") or
        entry.get("kind") == "cloud" and entry.get("model") and entry.get("base_url"))


def model_choices():
    """Names an operator may pick: the models of the table that are on, or without one the native aliases, then every usable
    spawn-registry backend (names only)."""
    import models
    import routing
    from adapters import cc
    if models.table() is not None:
        return [name for name, entry in models.table().items() if models.is_on(entry)]
    try:
        with open(cc.SPAWN_MODELS_JSON) as f:
            names = sorted(n for n in json.load(f).get("backends", {}) if backend_ok(n))
    except (OSError, ValueError, AttributeError):
        names = []
    return sorted(routing.NATIVE_MODEL_ALIASES) + names


def parse_write_grant_codex_fallback(value):
    """A JSON row spec for the opt-in Claude Code fallback, or {} when disabled."""
    if not value.strip():
        return {}
    fields = json.loads(value)
    if (not isinstance(fields, dict) or set(fields) - {"adapter", "backend", "model_pin"}
            or fields.get("adapter") != "cc" or any(not isinstance(v, str) for v in fields.values())):
        raise ValueError("expected a cc row with optional backend and model_pin strings")
    backend = fields.get("backend", "")
    if backend and backend != "claude" and not backend_ok(backend):
        raise ValueError("unresolvable fallback backend")
    if fields.get("model_pin"):
        fields["model_pin"] = RoutingOverrides._pin_name(fields["model_pin"])
    return fields


def write_grant_codex_fallback(route):
    """Replace only the resolved route's harness/model, never its capability, repo or routing identity.

    The caller checks the grant and selection precedence. Do not call with_model(): that would reapply
    routing overrides and turn the fallback back into the original Codex row.
    """
    import routing
    fields = parse_write_grant_codex_fallback(os.getenv("EPH_WRITE_GRANT_CODEX_FALLBACK", ""))
    if not fields:
        return route
    import models
    backend, pin = fields.get("backend", ""), fields.get("model_pin", "")
    if models.table() is not None:
        # As without a table, a backend of its own wins over the pin. The route has the name of a Codex model.
        name = backend if backend not in ("", "claude") else pin
        if name or models.is_claude(route.model):
            backend, model, _ = models.for_route(name or route.model)
        else:
            backend, model = models.native()
    elif pin:
        model = pin
        if not backend and routing._is_registry_backend(pin):
            backend, model = pin, routing._NATIVE_FALLBACK_MODEL
    else:                       # what FLEET_MODEL_SH said stays when it is a Claude model, a Codex row may have any other name
        native = route.model.startswith("claude-") or route.model.lower() in routing.NATIVE_MODEL_ALIASES
        model = route.model if native and not routing._is_registry_backend(route.model) else routing._NATIVE_FALLBACK_MODEL
    return replace(route, adapter="cc", backend=backend, model=model,
                   model_pin=fields.get("model_pin", ""), backend_pinned=bool(fields.get("model_pin")))


# What the overrides file may have. settings.json may have them too, and the Settings page changes them there.
SAVED_KEYS = ("rows", "trusted_creators", "row_concurrency", "repo_model_pins", "models")
PIN_JOBS = ("work", "review")           # a repo pin may name a model for each; a plain model name counts for both
# The fields of a row that edit(), the table under Work > Kinds, may change. adapter and repo_lock_scope change what a row's
# worker can do or how it locks, so they are not in that table.
EDITABLE_ROW_FIELDS = ("backend", "model_pin", "pin")
EXTRA_TEXT = {"name": 60, "about": 200}          # what the page calls the row and says about it, with the most characters
EXTRA_FIELDS = ("paused", *EXTRA_TEXT)           # about the row, not about how its worker runs: never on the Route
# What an issue row without its own value takes from the code row, which it was part of.
INHERITED = ("backend", "adapter", "model_pin", "pin", "repo_lock_scope", "cc_disable_thinking_local", "cc_fail_fast",
             "inbox_input_token_limit", "wall_clock_s", "max_turns")
_MODEL_FIELDS = ("backend", "adapter", "model_pin", "pin", "model")
CHANGE_AUDIT_MAX = 240                 # actions.audit's target width; a bigger change list is refused, not truncated
_CLAUDE_ID = re.compile(r"claude-[a-z0-9][a-z0-9.\-\[\]]*")


class RoutingOverrides:
    def __init__(self, path=None):
        self.path = path or os.getenv("ROUTING_OVERRIDES_FILE", os.path.join(
            config_paths.config_dir(),
            "routing-overrides.json"))
        self._lock = threading.Lock()
        self._edit_lock = threading.Lock()      # one dashboard edit at a time (read, merge, write, reload)
        self._stamp = None
        self._bad_stamp = None
        self._force = False
        self._data = {}
        self.commit_canary_check = None
        self._pending_canary_warnings = {}

    @staticmethod
    def _with_saved(data):
        """The overrides of the file with those that settings.json has in their place."""
        saved = settings_file.FILE.values
        return {**data, **{k: saved[k] for k in SAVED_KEYS if k in saved}} if saved else data

    def set_commit_canary_check(self, check):
        # Initial routing can load before the broker has opened its journal. Defer
        # that warning until persisted proof can actually be checked.
        with self._lock:
            self.commit_canary_check = check
            for name, harness in self._pending_canary_warnings.items():
                self._warn_commit_canary(name, harness)
            self._pending_canary_warnings.clear()

    def _warn_commit_canary(self, name, harness):
        if self.commit_canary_check is None:
            self._pending_canary_warnings[name] = harness
            return
        try:
            proven = self.commit_canary_check(harness)
        except Exception:
            proven = False  # diagnostics never block an otherwise valid override
        if not proven:
            log.warning("routing override: row=%s harness=%s has no passing commit canary for the installed version",
                        name, harness)

    @staticmethod
    def _validate(data, routes=None):
        """The overrides themselves, or ValueError. `routes`: the ids of all rows of the owner's after a save, when that
        save has `routes` too. A row that goes must take its overrides with it."""
        import models
        if not isinstance(data, dict) or set(data) - set(SAVED_KEYS):
            raise ValueError("expected rows, trusted_creators, row_concurrency, repo_model_pins and/or models")
        if "models" not in data:
            return RoutingOverrides._validate_with_models(data, routes)
        models.check(data["models"])
        with models.trial(data["models"]):      # what the rest names has to be in this table, not in the one that counts now
            return RoutingOverrides._validate_with_models(data, routes)

    @staticmethod
    def _validate_with_models(data, routes=None):
        pins = data.get("repo_model_pins", {})
        if not isinstance(pins, dict):
            raise ValueError("repo_model_pins must be an object")
        import routing
        for pattern, model in pins.items():
            if not isinstance(pattern, str) or not pattern or pattern != pattern.strip():
                raise ValueError("repo_model_pins keys must be nonempty repo paths or globs without surrounding spaces")
            if isinstance(model, dict) and model and not set(model) - set(PIN_JOBS):
                models = list(model.values())       # one model for work, one for reviews; without one the ordinary rules count
            else:
                models = [model]
            if not all(isinstance(m, str) for m in models):
                raise ValueError('repo_model_pins values must be model names, or {"work": model, "review": model}')
            for name in map(RoutingOverrides._pin_name, models):
                routing._model_adapter(name if backend_ok(name) else "claude")
        rows = data.get("rows", {})
        if not isinstance(rows, dict):
            raise ValueError("rows must be an object")
        rows_by_key, waiting = templates() if rows else {}, waiting_routes() if routes is None else set(routes)
        if routes is not None:
            rows_by_key = {k: r for k, r in rows_by_key.items() if not r.from_config or k in waiting}
        named = [f["name"].strip().casefold() for f in rows.values() if isinstance(f, dict) and isinstance(f.get("name"), str)]
        if len(set(named)) < len(named):
            raise ValueError("two rows have the same name")
        for name, fields in rows.items():
            if name not in rows_by_key and name not in waiting:
                raise ValueError("unknown row")
            if (not isinstance(fields, dict) or set(fields) - {"backend", "adapter", "model_pin", "repo_lock_scope", "pin",
                                                              "cc_disable_thinking_local", "cc_fail_fast",
                                                              "inbox_input_token_limit", "wall_clock_s", "max_turns",
                                                              "model", "repos", *EXTRA_FIELDS}
                    or any(False if k in ("repos", *EXTRA_FIELDS) else
                           (v is not None and type(v) is not int) if k == "max_turns" else
                           (v is not None and type(v) not in (int, float)) if k == "wall_clock_s" else
                           (v is not None and type(v) is not bool) if k == "inbox_input_token_limit" else
                           type(v) is not bool if k in ("pin", "cc_disable_thinking_local", "cc_fail_fast") else not isinstance(v, str)
                           for k, v in fields.items())):
                raise ValueError("row overrides accept backend, adapter, model, model_pin, repo_lock_scope strings "
                                 "and pin, cc_disable_thinking_local, cc_fail_fast, paused booleans; "
                                 "inbox_input_token_limit accepts a boolean or null; wall_clock_s and max_turns a number "
                                 "or null; repos a list; name and about a text")
            route = check_row(name, fields, rows_by_key.get(name))  # Route validates the harness.
            if route.backend and route.backend != "claude" and not backend_ok(route.backend):
                raise ValueError("unresolvable backend")
        creators = data.get("trusted_creators", [])
        if not isinstance(creators, list) or any(not isinstance(c, str) for c in creators):
            raise ValueError("trusted_creators must be a list of strings")
        caps = data.get("row_concurrency", {})
        if not isinstance(caps, dict) or any(
                not k or k != k.strip().lower() or type(v) is not int or v < 0
                for k, v in caps.items()):
            raise ValueError("row_concurrency must map lowercase groups to nonnegative integers")
        return data

    def reload(self, force=False, blocking=True):
        import models
        # A signal must not wait for a worker holding this lock; defer to the next spawn instead.
        if not self._lock.acquire(blocking=blocking):
            self._force = True
            return self._data
        alert = False
        try:
            try:
                st = os.stat(self.path)
                stamp = (st.st_mtime_ns, st.st_size, st.st_ino)
            except FileNotFoundError:
                stamp = ("missing",)
            except OSError as exc:
                stamp = ("stat-error", exc.errno)
            seen = (stamp, settings_file.FILE.values)
            if seen == self._stamp and not (force or self._force):
                return self._data
            self._force = False
            self._stamp = seen
            try:
                found = {}
                if stamp != ("missing",):
                    with open(self.path) as f:
                        found = json.load(f)
                    if not isinstance(found, dict):
                        raise ValueError("expected an object")
                candidate = self._with_saved(found)
                # The table of models that will count also decides about the file below settings.json. Never ask for the
                # current one here: that would wait for this lock.
                with models.trial(candidate.get("models")):
                    if stamp != ("missing",):
                        self._validate(found)
                    if candidate:
                        self._validate(candidate)
            except (OSError, ValueError, TypeError):
                # Do not echo file contents or parser errors into logs/alerts.
                log.error("routing overrides rejected; keeping last good config")
                alert = self._bad_stamp != stamp
                self._bad_stamp = stamp
            else:
                changed = sorted(k for k in set(candidate) | set(self._data)
                                 if candidate.get(k) != self._data.get(k))
                row_changes = sorted(k for k in set(candidate.get("rows", {})) | set(self._data.get("rows", {}))
                                     if candidate.get("rows", {}).get(k) != self._data.get("rows", {}).get(k))
                if changed:
                    log.info("routing overrides reloaded: keys=%s rows=%s", ",".join(changed), ",".join(row_changes))
                defaults = templates() if row_changes else {}
                for name in row_changes:
                    if name not in defaults:
                        continue
                    default = defaults[name].adapter
                    old = self._data.get("rows", {}).get(name, {}).get("adapter", default)
                    new = candidate.get("rows", {}).get(name, {}).get("adapter", default)
                    if old != new:
                        self._warn_commit_canary(name, new)
                self._data = candidate
                self._bad_stamp = None
            return self._data
        finally:
            self._lock.release()
            if alert:
                import notify
                threading.Thread(target=notify.wake_ops, args=(
                    "Routing overrides rejected; keeping last good config. Check the routing overrides file.",),
                    daemon=True).start()

    def _read_file(self, path=None):
        """(the file's current JSON validated or {} when missing, its stat or None). ValueError when it is
        unreadable or invalid."""
        path = path or self.path
        try:
            with open(path) as f:
                return self._validate(json.load(f)), os.fstat(f.fileno())
        except FileNotFoundError:
            return {}, None
        except (OSError, ValueError, TypeError):
            raise ValueError("the overrides file is unreadable or invalid; fix it by hand first") from None

    @staticmethod
    def _pin_name(value):
        """The model_pin as with_model will read it, or ValueError. Exactly what the pin path interprets: a native
        alias (lowercased), a usable spawn-registry backend, or a full claude-* model id. `local`/`claude` are
        label shorthands the pin path does not map, so they are refused rather than passed to --model."""
        import models
        import routing
        if models.table() is not None:
            hit = models.find(value, version=True)
            if hit or _CLAUDE_ID.fullmatch(value):
                return hit[0] if hit else value
            raise ValueError("%s is not the name of a model" % value[:80])
        if value.lower() in routing.NATIVE_MODEL_ALIASES:
            return value.lower()
        if backend_ok(value) or _CLAUDE_ID.fullmatch(value):
            return value
        raise ValueError("model_pin must be opus, sonnet, haiku, a claude-* model id or a spawn-registry backend")

    @staticmethod
    def _changes(before, after):
        """The effective change between two override dicts, as audit parts: code.model_pin:opus, cap.code:1,
        code.backend:default (removed). Only fields the dashboard may edit; no-ops never appear."""
        parts = []
        b_rows, a_rows = before.get("rows", {}), after.get("rows", {})
        for row in sorted(set(b_rows) | set(a_rows)):
            for field in EDITABLE_ROW_FIELDS:
                old, new = b_rows.get(row, {}).get(field), a_rows.get(row, {}).get(field)
                if old != new:
                    parts.append(f"{row}.{field}:{'default' if new is None else new}")
        b_caps, a_caps = before.get("row_concurrency", {}), after.get("row_concurrency", {})
        for group in sorted(set(b_caps) | set(a_caps)):
            if b_caps.get(group) != a_caps.get(group):
                parts.append(f"cap.{group}:{'default' if a_caps.get(group) is None else a_caps[group]}")
        return parts

    def edit(self, rows=None, row_concurrency=None, who=""):
        """Merge a dashboard edit into the file and publish it. `rows` = {row_key: {field: str/bool or None}} for
        EDITABLE_ROW_FIELDS; `row_concurrency` = {group: int or None}. None removes the entry (back to the
        environment default). With a settings.json the edit is saved in there instead, for `who`, and the overrides file
        stays as it is. The whole result goes through _validate, is written to a temp file next to the
        real target (a symlink is followed, never replaced) and renamed over it, then reloaded. Returns the
        effective change list (see _changes; [] = nothing changed, nothing written). ValueError = bad input
        (nothing written); OSError = could not write, or the file changed by hand during the edit."""
        with self._edit_lock:
            target = os.path.realpath(self.path)
            data, st = self._read_file(target)
            saved = settings_file.FILE
            if saved.values is not None:
                saved.load()
                if saved.problem:
                    raise ValueError("settings.json is broken; repair it or undo it on the Settings page first")
                data = self._with_saved(data)
            revision = saved.revision
            known = templates()
            new_rows = {k: dict(v) for k, v in data.get("rows", {}).items()}
            for name, fields in (rows or {}).items():
                if name not in known:
                    raise ValueError(f"unknown row {str(name)[:64]!r}")
                if not isinstance(fields, dict) or set(fields) - set(EDITABLE_ROW_FIELDS):
                    raise ValueError("only " + " and ".join(EDITABLE_ROW_FIELDS) + " are editable here")
                for field, value in fields.items():
                    if value is None:
                        new_rows.get(name, {}).pop(field, None)
                        continue
                    if field == "pin":
                        if type(value) is not bool:
                            raise ValueError("pin must be a boolean or null")
                        new_rows.setdefault(name, {})[field] = value
                        continue
                    if not isinstance(value, str):
                        raise ValueError(f"{field} must be a string or null")
                    value = value.strip()
                    if not value:
                        raise ValueError(f"{field} must not be empty; send null to go back to the default")
                    if field == "model_pin":
                        value = self._pin_name(value)
                    new_rows.setdefault(name, {})[field] = value
            caps = dict(data.get("row_concurrency", {}))
            for group, cap in (row_concurrency or {}).items():
                if cap is None:
                    caps.pop(group, None)
                elif type(cap) is not int:
                    raise ValueError("a concurrency cap must be a nonnegative integer or null")
                else:
                    caps[group] = cap
            out = {k: v for k, v in data.items() if k not in ("rows", "row_concurrency")}
            if any(new_rows.values()):
                out["rows"] = {k: v for k, v in new_rows.items() if v}
            if caps:
                out["row_concurrency"] = caps
            self._validate(out)
            changes = self._changes(data, out)
            if not changes:
                return changes
            if len(",".join(changes)) > CHANGE_AUDIT_MAX:     # the audit line must name every change, never a cut one
                raise ValueError("too many changes in one save; save fewer at a time")
            if saved.values is not None:
                own = {k: out.get(k, {}) for k in ("rows", "row_concurrency") if k in out or k in data}
                try:
                    saved.replace(settings_file.text_of({**saved.values, **own}, saved.doc), revision, who, own)
                except settings_file.Changed as e:
                    raise OSError(str(e)) from None
                self.reload(force=True)
                return changes
            if st is not None and not os.access(target, os.W_OK):
                raise OSError("the overrides file is read-only")
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(target), prefix=".routing-overrides.", suffix=".tmp")
            try:
                with os.fdopen(fd, "w") as f:
                    json.dump(out, f, indent=2, sort_keys=True)
                    f.write("\n")
                    f.flush()
                    os.fsync(f.fileno())
                os.chmod(tmp, st.st_mode & 0o777 if st is not None else 0o644)
                # A hand edit between our read and now would be silently overwritten: refuse instead.
                # shortcut: stat-compare, not a lock; a hand edit inside this last window still loses.
                try:
                    now = os.stat(target)
                except FileNotFoundError:
                    now = None
                if (st is None) != (now is None) or st is not None and (
                        (st.st_mtime_ns, st.st_size, st.st_ino) != (now.st_mtime_ns, now.st_size, now.st_ino)):
                    raise OSError("the overrides file changed during the edit")
                os.replace(tmp, target)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
            dfd = os.open(os.path.dirname(target), os.O_RDONLY)
            try:
                os.fsync(dfd)               # make the rename itself durable
            finally:
                os.close(dfd)
            if self.reload(force=True) != out:  # written; something newer replaced it already. Not a failed save.
                log.warning("routing overrides changed again right after a dashboard edit")
            return changes

    def view(self):
        """What the dashboard's Settings card shows: each row's harness, backend default and explicit pins
        (template default plus overrides), the per-group concurrency caps, the model names it may pick and
        whether an edit can be saved. Names and values only; never credential paths."""
        import coalescer
        data = self.reload()
        overridden = data.get("rows", {})
        rows = []
        for key, t in sorted(templates().items()):
            eff = t.effective_template()
            rows.append({"row": key, "adapter": eff.adapter, "backend": eff.backend, "model_pin": eff.model_pin,
                         "pin": eff.pin, "pinned": eff.pin or bool(eff.model_pin), "default_pin": t.pin,
                         "default_backend": t.backend, "default_model_pin": t.model_pin,
                         "overridden": sorted(f for f in overridden.get(key, {}) if f in EDITABLE_ROW_FIELDS)})
        groups = sorted({r["row"].split("/")[0].lower() for r in rows})
        caps, own = coalescer.row_concurrency(), data.get("row_concurrency", {})
        directory = os.path.dirname(os.path.abspath(self.path))
        if settings_file.FILE.values is not None:
            writable = settings_file.FILE.writable()
        else:
            writable = os.access(directory, os.W_OK) and (not os.path.exists(self.path) or os.access(self.path, os.W_OK))
        return {"rows": rows,
                "groups": [{"group": g, "cap": caps.get(g), "overridden": g in own} for g in groups],
                "models": model_choices(),
                "writable": writable,
                "rejected": self._bad_stamp is not None}

    def apply(self, route):
        fields = self.fields(route.row_key)
        return with_fields(route, fields) if fields else route

    def fields(self, row):
        """The overrides that count for a row. An issue row takes what it has none of its own for from the code row."""
        rows = self.reload().get("rows", {})
        own = rows.get(row, {})
        if row != "code/issue" or not rows.get("code"):
            return own
        given = {k: v for k, v in rows["code"].items() if k in INHERITED or k == "model"}
        if any(k in own for k in ("model", "model_pin", "backend")):          # its own model stands on its own
            given = {k: v for k, v in given.items() if k not in _MODEL_FIELDS}
        return {**given, **own}

    def extra(self, row):
        """{"name", "about", "paused"}, what of these the row has."""
        fields = self.reload().get("rows", {}).get(row or "", {})
        return {k: fields[k] for k in EXTRA_FIELDS if k in fields}

    def repo_pin(self, repo=None, project=None, job="work"):
        """(pattern, model) matching a resolved checkout path or forge namespace/project, for one of PIN_JOBS. Conflicting
        matches refuse the spawn rather than depending on JSON key order. No catalog/network lookup."""
        identities = [value.rstrip("/") for value in (repo, project) if value]
        pins = {pattern: model.get(job) if isinstance(model, dict) else model
                for pattern, model in self.reload().get("repo_model_pins", {}).items()}
        hits = [(pattern, self._pin_name(model)) for pattern, model in pins.items()
                if model and any(fnmatch.fnmatchcase(value, pattern) for value in identities)]
        if len({model for _, model in hits}) > 1:
            raise ValueError("repo_model_pins: conflicting matches (fail-closed)")
        return sorted(hits)[0] if hits else None


OVERRIDES = RoutingOverrides()

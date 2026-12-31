"""settings_import.py: take the settings of the older files over into settings.json, GET and POST /actions/setup-import.

It happens only when somebody asks for it. The preview lists what site.conf, the broker config, routes.json and
routing-overrides.json have, and where two of them differ. Without a choice the value that counts today wins, so an import
changes nothing by itself. The older files are only read. Afterwards settings.json wins over them.
"""
import hashlib, json, os

import settings_edit
import settings_table as table
import site_env

KEPT = "settings.json"
SECTIONS = ("model_denylist", "hold_labels", "trackers", "windows", "cd-tier", "deploy-paths", "routes", "capabilities", "provenance",
            "inbox-accounts", "zulip-wake", "pool-vikunja-ids")


def _broker_config(doc):
    settings, constraints = doc.get("settings"), doc.get("constraints")
    for name, value in settings.items() if isinstance(settings, dict) else ():
        yield name, value
    for name, value in constraints.items() if isinstance(constraints, dict) else ():
        if not name.startswith("_"):
            yield "constraints." + name, value
    for name in SECTIONS:
        if name in doc:
            yield name, doc[name]


def _offers():
    """Every (file, name, value) of the older files, the one that counts first. ValueError for a file that is broken."""
    import routing
    from routing_overrides import OVERRIDES
    doc = site_env.read_config()
    site = {}
    site_env.load(site_env.SITE_ENV, site)
    files = [(site_env.BROKER_CONFIG, _broker_config(doc)), (site_env.SITE_ENV, site.items())]
    for path in (routing.ROUTES_PATH, OVERRIDES.path):
        try:
            with open(path, encoding="utf-8") as f:
                found = json.load(f)
        except FileNotFoundError:
            continue
        except (ValueError, RecursionError):
            found = None
        if not isinstance(found, dict):
            raise ValueError("%s is not a JSON object" % os.path.basename(path))
        files.append((path, [(k, v) for k, v in found.items() if not k.startswith("_")]))
    return [(os.path.basename(path), name, value) for path, offered in files for name, value in offered]


def _look():
    """(items, skipped, hash). An item is {"name", "conflict", "choices": [(file, value), ...]}, the first choice counts today."""
    offers, items, skipped = _offers(), {}, []
    saved = settings_edit.FILE.values or {}
    for source, name, value in offers:
        why = settings_edit.value_problem(name, value) or settings_edit.in_service(name)
        if why:
            skipped.append({"name": str(name)[:80], "source": source, "why": why})
            continue
        items.setdefault(name, []).append((source, table.clean(table.find(name), value)))
    out = []
    for name, choices in sorted(items.items()):
        if name in saved:
            choices.insert(0, (KEPT, saved[name]))
        conflict = any(value != choices[0][1] for _, value in choices)
        if conflict or name not in saved:
            out.append({"name": name, "conflict": conflict, "choices": choices})
    seen = json.dumps([offers, saved], sort_keys=True).encode("utf-8", "replace")
    return out, skipped, hashlib.sha256(seen).hexdigest()


def _unreadable(error):
    why = type(error).__name__ if isinstance(error, (OSError, UnicodeDecodeError)) else str(error)
    return 409, {"ok": False, "error": settings_edit.hide("an older file can't be read: %s" % why)}


def preview(broker):
    """What an import would do. -> (code, answer)."""
    try:
        items, skipped, seen = _look()
    except (OSError, ValueError) as e:
        return _unreadable(e)
    return 200, settings_edit.hide({
        "ok": True, "revision": settings_edit.FILE.revision, "hash": seen, "skipped": skipped, "items": [
            {**item, "pick": item["choices"][0][0], "choices": [{"source": s, "value": v} for s, v in item["choices"]]}
            for item in items]})


def save(broker, body, user, may_roles):
    """POST {"revision", "hash", "choices": {name: file, or null to leave it out}}, the first two as the preview had them."""
    choices = body.get("choices", {})
    if set(body) - {"revision", "hash", "choices"} or not isinstance(choices, dict):
        return 400, {"ok": False, "error": "send revision, hash and choices (an object)"}
    with settings_edit._saving:
        stop = settings_edit.not_now(body) or settings_edit.broken()
        if stop:
            return stop
        try:
            items, _, seen = _look()
        except (OSError, ValueError) as e:
            return _unreadable(e)
        if body.get("hash") != seen:
            return 409, {"ok": False, "error": "the older files changed since the preview. Nothing was saved; look again"}
        new, known, errors = dict(settings_edit.FILE.values or {}), {i["name"]: i["choices"] for i in items}, {}
        for name in set(choices) - set(known):
            errors[name[:80]] = "is not in the preview"
        for name, offered in known.items():
            pick = choices.get(name, offered[0][0])
            if pick is None:
                continue
            found = [value for source, value in offered if source == pick]
            if found:
                new[name] = found[0]
            else:
                errors[name] = "that file does not have it"
        if errors:
            return 400, {"ok": False, "error": "nothing was saved", "errors": errors}
        return settings_edit.commit(broker, new, body["revision"], user, "imported", may_roles)

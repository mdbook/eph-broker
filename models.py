"""models.py: the one table of models, whoever makes them. Setting `models`, changed on the Models tab.

    {"den-local": {"via": "own", "runs": "hermes", "url": "http://den.example.com:8000", "model": "qwen3-32b",
                   "secret": "DEN_LOCAL_TOKEN", "slow": true, "names": ["local"], "who": ["kim"]},
     "big one":   {"via": "claude", "model": "claude-opus-5"},
     "gpt":       {"via": "codex", "model": "gpt-6.1", "effort": "high"}}

via      claude, codex: the login on the host. own: any address, with or without a secret. host: an entry of the spawn
         registry (SPAWN_MODELS_JSON) named by `model`; how to reach it stays in that file
runs     own only: cc (speaks the Anthropic Messages API) or hermes (the OpenAI chat API)
secret   own only: the NAME of a variable of the service, one of MODEL_SECRETS and never one of the broker's own
code     it may change code (true). on: workers may use it (true). slow: its runs get LOCAL_WALL_CLOCK_MULT times as long
names    what else a ticket may call it. who: whose tickets may ask for it: "all", "none" or a list of names

Without the setting there is no table, and everything works as before it existed: the built-in Claude names, the spawn
registry, MODEL_LABEL_ALIASES, trusted_creators and CODE_NONCLAUDE_OK. today() writes that down as a table, which is what
the page shows and takes over with its first save. With a table, it alone says which models there are.

The name of a model is what a Route carries as its `backend`; adapters/cc._backend_entry gives the harnesses the entry. The
backend "claude" is no name: it is the Claude login of the host, with the exact model of the Route. A ticket or a setting may
still use "claude" as a name of an entry. running() is for what a Route carries, find() for what somebody wrote.
"""
import contextlib
import datetime
import json
import logging
import os
import re
import threading
import time
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import settings_table

log = logging.getLogger("eph-broker.models")

VIA = ("claude", "codex", "own", "host")
LOGINS = ("claude", "codex")
RUNS = ("cc", "hermes")
EFFORTS = ("", "low", "medium", "high", "xhigh", "max")
FIELDS = {"via": str, "runs": str, "url": str, "model": str, "secret": str, "effort": str, "slow": bool, "context": int,
          "code": bool, "on": bool, "names": list, "who": (str, list)}
OWN_FIELDS = ("runs", "url", "secret", "context", "slow")
NO_KEY = "none"                         # sent to a server that asks for no key, so that nothing else is ever sent there
_ID = re.compile(r"[A-Za-z0-9][^\s\x00-\x1f\x7f]{0,199}")
_CODEX_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", re.ASCII)      # the same as adapters/codex.py takes
_VARIABLE = re.compile(r"[A-Z][A-Z0-9_]{0,127}")
_NAME = re.compile(r"[^\s,\x00-\x1f\x7f-][^,\x00-\x1f\x7f]{0,79}")
_trial = threading.local()
_warned = set()                         # answers of FLEET_MODEL_SH that the log has named already


# ---------------------------------------------------------------- the table

def table():
    """{name: entry}, or None while the setting is not there and everything works the older way."""
    tried = getattr(_trial, "table", ())
    if tried != ():
        return tried
    from routing_overrides import OVERRIDES
    return OVERRIDES.reload().get("models")


@contextlib.contextmanager
def trial(candidate):
    """Inside of it, table() is `candidate`, for this thread. The checks of a table and of what names its models run in
    one, before the table counts."""
    before = getattr(_trial, "table", ())
    _trial.table = candidate
    try:
        yield
    finally:
        _trial.table = before


def slug(name):
    """The name as it fits in a label: model:<slug>."""
    return re.sub(r"[^a-z0-9.]+", "-", name.strip().lower()).strip("-")


def called(name, entry):
    """All the names a ticket may use for it, in lower case."""
    return {name.lower(), slug(name), *(n.strip().lower() for n in entry.get("names", ()))} - {""}


def find(name, version=False):
    """(its name, its entry), or None. `version`: for a setting that is from before the table, the exact version of a model
    on the Claude login counts as a name too, and so does the name that a model has in the spawn registry. A ticket never
    uses that."""
    models, name = table() or {}, str(name or "").strip()
    if name in models:
        return name, models[name]
    low = name.lower()
    for key, entry in models.items():
        if low and low in called(key, entry):
            return key, entry
    if version and low:
        for key, entry in models.items():
            if entry["via"] == "claude" and entry["model"].lower() == low or entry["via"] == "host" and entry["model"] == name:
                return key, entry
    return None


def problem(name, entry):
    """Why this can't be a model, "" when it can. Shape only, nothing is asked."""
    if not isinstance(name, str) or not _NAME.fullmatch(name) or name != name.strip():
        return "a model needs a name of at most 80 characters, without a comma"
    if name.lower() == "claude":
        return "claude stands for the login itself, pick another name"
    if not isinstance(entry, dict) or entry.get("via") not in VIA:
        return "via must be one of " + ", ".join(VIA)
    via = entry["via"]
    for field, value in entry.items():
        kind = FIELDS.get(field)
        if kind is None or (type(value) is not bool if kind is bool else type(value) is bool or not isinstance(value, kind)):
            return "%s is not a field of a model, or not of this kind" % str(field)[:40]
    if via != "own" and set(entry) & set(OWN_FIELDS):
        return "only a model with via own has " + ", ".join(sorted(set(entry) & set(OWN_FIELDS)))
    if not (_CODEX_ID if via == "codex" else _ID).fullmatch(entry.get("model", "")):
        return "model must be the exact name of the model, without spaces"
    if entry.get("effort", "") not in EFFORTS:
        return "effort must be empty or one of " + ", ".join(EFFORTS[1:])
    if via == "host" and entry.get("effort"):
        return "the effort of this model is in the spawn registry"
    if via == "own":
        if entry.get("runs") not in RUNS:
            return "runs must be cc or hermes"
        why = address_problem(entry.get("url", ""))
        if why:
            return why
        if entry.get("secret") and secret_problem(entry["secret"]):
            return secret_problem(entry["secret"])
        if not 1000 <= entry.get("context", 1000) <= 10000000:
            return "context must be 1000 to 10000000 tokens"
    if not all(isinstance(n, str) and _NAME.fullmatch(n) and n == n.strip() for n in entry.get("names", [])):
        return "names must be a list of names without commas"
    who = entry.get("who", "all")
    if who not in ("all", "none") and not (isinstance(who, list) and who and all(
            isinstance(w, str) and w.strip() and "," not in w for w in who)):
        return "who must be all, none or a list of names"
    return ""


def check(candidate):
    """ValueError for a table that can't be used."""
    if not isinstance(candidate, dict):
        raise ValueError("models must be an object")
    taken = {}
    for name, entry in candidate.items():
        why = problem(name, entry)
        if why:
            raise ValueError("models: %s: %s" % (str(name)[:80], why))
        for word in called(name, entry):
            if word in taken:
                raise ValueError("models: %s and %s are both called %s" % (taken[word], name, word))
            taken[word] = name


def address_problem(url):
    """Why this is no address of a model server, "" when it is."""
    try:
        at = urlsplit(url)
        good = at.scheme in ("http", "https") and at.hostname and at.port != 0 and url == url.strip()
    except ValueError:
        return "the address is not a valid one"
    if not good or any(c.isspace() or ord(c) < 32 for c in url):
        return "the address must start with http:// or https://"
    if at.username is not None or at.password is not None or at.query or at.fragment:
        return "the address must not have a login, a ? or a # in it"
    if at.path.rstrip("/").endswith("/v1"):
        return "leave out /v1, the broker adds it"
    return ""


def running(backend, model="", harness="cc"):
    """(its name, its entry) of the model that a Route with this backend, model and harness really runs, or None when the
    table doesn't have it. On the login itself the exact version decides, and one that is on goes first."""
    if harness == "codex":
        real = for_codex(backend)
        return find(real[0]) if real else None
    if backend not in ("", "claude"):
        return find(backend, version=True)
    same = [(key, entry) for key, entry in (table() or {}).items() if entry["via"] == "claude" and entry["model"] == model]
    return next((hit for hit in same if is_on(hit[1])), same[0] if same else None)


# ---------------------------------------------------------------- what the rest of the broker asks

def backend(name):
    """The entry the way adapters/cc.py and the harnesses read the spawn registry, or None."""
    hit = find(name, version=True)
    if hit is None:
        return None
    entry = hit[1]
    effort = {"effort": entry["effort"]} if entry.get("effort") else {}
    if entry["via"] == "host":
        from adapters.cc import _registry_entry
        return _registry_entry(entry["model"])
    if entry["via"] == "claude":
        return {"kind": "claude", "adapter": "cc", "model": entry["model"], **effort}
    if entry["via"] == "codex":
        return {"adapter": "codex", "codex": {"model": entry["model"], **effort}}
    out = {"kind": "cloud", "adapter": entry["runs"], "model": entry["model"], "base_url": entry["url"].rstrip("/"),
           "secret": entry.get("secret", ""), "slow": entry.get("slow", False), **effort}
    if entry.get("context"):
        out["context_tokens"] = entry["context"]
    return out


def is_on(entry):
    return entry.get("on", True)


def default():
    """The name of the default model: NATIVE_FALLBACK_MODEL when the table has it, else the first one in use, else ""."""
    import routing
    hit = find(routing._NATIVE_FALLBACK_MODEL, version=True)
    return hit[0] if hit else next((name for name, entry in (table() or {}).items() if is_on(entry)), "")


def is_claude(name):
    """Whether this names a model on the Claude login: one of the table, or a full claude-* id that is not in it."""
    hit = find(name, version=True)
    return hit[1]["via"] == "claude" if hit else str(name or "").startswith("claude-")


def for_codex(name):
    """(backend, model) that Codex runs for this model: itself when Codex can run it, else the one that CODEX_BACKEND
    names. None when there is neither."""
    for wanted in (name, os.getenv("CODEX_BACKEND", "").strip()):
        hit = find(wanted, version=True) if wanted != "claude" else None         # the login, not an entry of that name
        if hit and isinstance((backend(hit[0]) or {}).get("codex"), dict):
            return hit[0], hit[1]["model"]
    return None


def for_route(name, answer=False):
    """(backend, model, harness) for a pin, a row's own model, or the default when `name` is "". A full claude-* id that the
    table doesn't have stays as it is. With `answer`, the name comes from FLEET_MODEL_SH, and any other one that the table
    doesn't have means the default, with a warning. Elsewhere it stays as it is and is refused when a worker should start."""
    if name == "claude" and find(name) is None:
        name = next((key for key, entry in table().items() if entry["via"] == "claude" and is_on(entry)), "")
    hit = find(name, version=True)
    if hit is None and name.startswith("claude-"):
        return "claude", name, "cc"
    if hit is None and name and not answer:
        return name, name, "cc"
    if hit is None:
        if name and name not in _warned:
            _warned.add(name)
            log.warning("FLEET_MODEL_SH answers %r, which is not in the table of models: the default model %r is used",
                        name[:80], default())
        name = default()
        hit = name and (name, table()[name])
        if not hit:
            raise ValueError("there is no model yet: add one on the Models tab of the Settings page (fail-closed)")
    import routing
    return hit[0], hit[1]["model"], routing._model_adapter(hit[0])


def native():
    """(backend, model) of the Claude model that a run gets when it has to use Claude Code and its own model can't: the default
    when that is one on the Claude login, else the first one in use there. ValueError when there is none."""
    import routing
    fixed = routing._NATIVE_FALLBACK_MODEL
    hit = find(fixed, version=True)
    if hit is None and fixed.startswith("claude-"):
        return "claude", fixed
    ours = [(key, entry["model"]) for key, entry in ([hit] if hit else []) + list((table() or {}).items())
            if entry["via"] == "claude" and is_on(entry)]
    if not ours:
        raise ValueError("there is no model on the Claude login in use")
    return ours[0]


def may_ask(name, creator):
    """Whether a ticket by `creator` may ask for this model."""
    hit = find(name)
    who = hit[1].get("who", "all") if hit else "none"
    return who == "all" or who != "none" and str(creator or "").strip().lower() in {w.strip().lower() for w in who}


def may_change_code(backend, first_party, model="", harness="cc"):
    """Whether a worker on what this Route runs (running) may change code. Without a table, or for a Claude model that a
    setting names by its version and the table doesn't have: a model of the first party may, any other one with
    CODE_NONCLAUDE_OK."""
    hit = running(backend, model, harness)
    if hit:
        return hit[1].get("code", True)
    return first_party or os.getenv("CODE_NONCLAUDE_OK", "0").strip().lower() in ("1", "true", "yes", "on")


def off_problem(backend, model="", harness="cc"):
    """Why no worker may start on what this Route runs (running) because it is switched off, "" when it isn't. Only this
    exact model: another entry with the same version that is on is not touched."""
    hit = running(backend, model, harness)
    return "" if hit is None or is_on(hit[1]) else "the model %s is switched off (Settings, Models)" % hit[0]


def not_ready(name):
    """Why no worker could start on this model now, "" when one could. It names the secret, never its value."""
    hit = find(name, version=True)
    if hit is None:
        return "there is no model called %r" % str(name)[:80]
    why = off_problem(hit[0])
    secret = hit[1].get("secret")
    if not why and secret:
        why = secret_problem(secret) or ("" if os.environ.get(secret) else "the secret %s is not set on the host" % secret)
    return why


# ---------------------------------------------------------------- secrets, by name

def own_secrets():
    """The variables with the broker's own secrets, and every setting. No model may ever use one."""
    names = {n for n in settings_table.SETTINGS if "<" not in n and "." not in n}
    for name, setting in settings_table.SETTINGS.items():
        if setting.where == "secret":
            for text in (os.environ.get(name), setting.default):
                names |= set(re.findall(r"[A-Z][A-Z0-9_]*", str(text or "")))
    return names


def _belongs_to_the_broker(name):
    """TRACKER_ is how the names of the secrets of every added connection start (trackers/__init__.py)."""
    return name.startswith("TRACKER_") or settings_table.find(name) is not None or name in own_secrets()


def allowed_secrets():
    """The names that models may use: what the host lists in MODEL_SECRETS, without the broker's own."""
    listed = [n.strip() for n in os.getenv("MODEL_SECRETS", "").split(",") if n.strip()]
    return [n for n in dict.fromkeys(listed) if _VARIABLE.fullmatch(n) and not _belongs_to_the_broker(n)]


def secret_problem(name):
    if not isinstance(name, str) or not _VARIABLE.fullmatch(name):
        return "a secret is the name of a variable of the service, like DEN_LOCAL_TOKEN"
    if name in allowed_secrets():
        return ""
    if _belongs_to_the_broker(name):
        return "%s belongs to the broker, no model may use it" % name
    return "models may not use %s: the host has to list it in MODEL_SECRETS" % name


def auth(entry):
    """{variable of the worker: value} for an own server. A placeholder where it asks for no key, so the login on the host
    never goes to another address. None when its secret can't be used."""
    variable = "ANTHROPIC_API_KEY" if urlsplit(entry["base_url"]).hostname == "api.anthropic.com" else "ANTHROPIC_AUTH_TOKEN"
    name = entry.get("secret")
    if not name:
        return {variable: NO_KEY}
    value = "" if secret_problem(name) else os.environ.get(name, "")
    return {variable: value} if value else None


# ---------------------------------------------------------------- limits, by login

LIMITS = (("five_hour", "CODEX_USAGE_CAP_FIVE_HOUR_THRESHOLD"), ("week", "CODEX_USAGE_CAP_SEVEN_DAY_THRESHOLD"))
_codex = {}                             # {"five_hour" or "week": (percent, resets at)}, from the last Codex turn


def note_codex(limits):
    """Keep what a Codex turn said about its login: {"primary": {used_percent, window_minutes, resets_at}, "secondary"}."""
    for part in ("primary", "secondary"):
        one = limits.get(part) if isinstance(limits, dict) else None
        try:
            percent, minutes = float(one["used_percent"]), float(one["window_minutes"])
            until = float(one.get("resets_at") or time.time() + minutes * 60)
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        _codex["five_hour" if minutes <= 24 * 60 else "week"] = (percent, until)


def reading(login):
    """{"five_hour": percent, "week": percent} of a login, None when the broker can't tell. A plan may have only one of the
    two. A limit that reset since is at 0."""
    if login == "codex":
        return {k: percent if until > time.time() else 0.0 for k, (percent, until) in _codex.items()} or None
    from adapters import cc
    try:
        with open(cc.FLEET_USAGE_FILE, encoding="utf-8") as f:
            usage = json.load(f)
        return {"five_hour": float(usage["five_hour_pct"]), "week": float(usage["seven_day_pct"])}
    except (OSError, ValueError, TypeError, KeyError):
        return None


def login_used_up(login):
    """Whether this login is at a limit that the owner set, as far as the broker can tell."""
    if login == "claude":
        from adapters.cc import _usage_over_threshold
        return _usage_over_threshold()
    for part, name in LIMITS:
        percent, until = _codex.get(part, (0, 0))
        try:
            limit = float(os.getenv(name, "") or 100)
        except ValueError:
            limit = 100.0
        if until > time.time() and percent >= limit:
            return True
    return False


def login_of(name):
    """claude or codex for a model on a login, "" for any other. Models on the same login run out together."""
    if name in ("", "claude"):
        return "claude"
    hit = find(name, version=True)
    if hit is None:
        return ""
    if hit[1]["via"] != "host":
        return hit[1]["via"] if hit[1]["via"] in LOGINS else ""
    return "codex" if isinstance((backend(name) or {}).get("codex"), dict) else ""


_USED_UP = re.compile(r"hit your (?:weekly |usage |session |5-hour |five-hour )?limit|(?:5|five)-hour limit reached|usage limit|credit balance is too low|insufficient[_ ](?:quota|credits|balance)"
                      r"|exceeded your current quota|payment required|(?<!\d)402(?!\d)", re.I)


def _reported(raw):
    """What the last record of a run without an answer reports as its errors, as texts. Never what a worker wrote."""
    for line in reversed(str(raw or "").strip().splitlines()):
        try:
            said = json.loads(line)
        except ValueError:
            continue
        if not isinstance(said, dict):
            continue
        errors = [e for e in (said.get("error"), said.get("result") if said.get("is_error") else None) if e]
        if errors or said.get("type") == "result" or "error" in said:
            return [json.dumps(e) if isinstance(e, (dict, list)) else str(e) for e in errors]
    return []


def used_up(raw):
    """Whether a run without an answer says that its key or login is used up. Only what the harness reports as an error
    counts, never what a worker wrote."""
    return any(_USED_UP.search(e) for e in _reported(raw))


_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_EPOCH = re.compile(r"limit reached\|(\d{10})(?!\d)")
_IN = re.compile(r"try again in ((?:\d+ (?:day|hour|minute)s?[, ]*(?:and )?)+)", re.I)
_AT = re.compile(r"(?:resets|try again) (?:at |on )?(?:(?P<day>mon|tue|wed|thu|fri|sat|sun)[a-z]*,? (?:at )?"
                 r"|(?P<month>%s)[a-z]*\.? (?P<date>\d{1,2})(?:st|nd|rd|th)?,? (?:(?P<year>20\d\d),? )?(?:at )?)?"
                 r"(?P<hour>\d{1,2})(?::(?P<minute>\d\d))? ?(?P<half>[ap])m(?: \((?P<zone>[\w+/-]+)\))?" % "|".join(_MONTHS), re.I)
RESET_MAX_S = 32 * 86400                # no login waits longer than its month; a later time was read wrong
RESET_MARGIN_S = 60                     # the clocks of the two sides differ a little


def _time_in(text, now):
    """The time a refusal says its login resets, or None. A time of day without a zone is the host's own."""
    hit = _EPOCH.search(text)
    if hit:
        return float(hit[1])
    hit = _IN.search(text)
    if hit:
        size = {"day": 86400, "hour": 3600, "minute": 60}
        return now + sum(int(n) * size[unit.lower()] for n, unit in re.findall(r"(\d+) (day|hour|minute)", hit[1], re.I))
    hit = _AT.search(text)
    if not hit:
        return None
    try:
        zone = ZoneInfo(hit["zone"]) if hit["zone"] else None
        today = datetime.datetime.fromtimestamp(now, zone)
        gone = today - datetime.timedelta(minutes=10)    # just past is this reset, not the one of the next day
        at = today.replace(hour=int(hit["hour"]) % 12 + (12 if hit["half"].lower() == "p" else 0),
                           minute=int(hit["minute"] or 0), second=0, microsecond=0)
        if hit["month"]:
            at = at.replace(year=int(hit["year"] or at.year), month=_MONTHS.index(hit["month"].lower()) + 1, day=int(hit["date"]))
            if not hit["year"] and at < today - datetime.timedelta(days=1):
                at = at.replace(year=at.year + 1)
        elif hit["day"]:
            at += datetime.timedelta(days=(_DAYS.index(hit["day"].lower()) - at.weekday()) % 7)
            at += datetime.timedelta(days=7 if at <= gone else 0)
        elif at <= gone:
            at += datetime.timedelta(days=1)
        return at.timestamp()
    except (ValueError, OverflowError, KeyError, OSError):   # no such date, or a zone this host doesn't know
        return None


def _full_until(login, now):
    """When the full limits of a login reset, by what Codex said last or FLEET_USAGE_FILE says. None when none is full."""
    if login == "codex":
        full = [until for percent, until in _codex.values() if percent >= 100]
    else:
        from adapters import cc
        try:
            with open(cc.FLEET_USAGE_FILE, encoding="utf-8") as f:
                usage = json.load(f)
            full = [_moment(usage[part + "_resets_at"]) for part in ("five_hour", "seven_day")
                    if float(usage.get(part + "_pct") or 0) >= 100]
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return None
    return max((t for t in full if t > now), default=None)


def _moment(value):
    """A time in a usage file: seconds since 1970, or ISO 8601."""
    if isinstance(value, (int, float)):
        return float(value)
    return datetime.datetime.fromisoformat(re.sub(r"Z$", "+00:00", str(value))).timestamp()


def resets_at(login, raw):
    """When this login can be used again after the refusal in `raw`, or None when nothing says it."""
    now = time.time()
    said = next((at for at in (_time_in(e, now) for e in _reported(raw)) if at), None) or _full_until(login, now)
    return said + RESET_MARGIN_S if said and now < said <= now + RESET_MAX_S else None


# ---------------------------------------------------------------- what counts without a table

def signed_in():
    """{login: whether the host is signed in}. It looks for the file, never into it."""
    codex = os.getenv("CODEX_AUTH_FILE", "").strip()
    claude = os.path.expanduser("~/.claude/.credentials.json")       # where a worker looks: it gets HOME and no CLAUDE_CONFIG_DIR
    return {"claude": os.path.exists(claude), "codex": bool(codex) and os.path.exists(codex)}


def today():
    """What the broker does without a table, written as one. The page shows it, and the first save takes it over."""
    import routing
    from adapters import cc
    from routing_overrides import backend_ok
    out = {}
    with trial(None):
        aliases = {}
        for label, target in routing.MODEL_LABEL_ALIASES.items():
            aliases.setdefault(target.lower() if target.lower() in routing.NATIVE_MODEL_ALIASES else target, []).append(label)
        if signed_in()["claude"]:
            for name in sorted(routing.NATIVE_MODEL_ALIASES):
                out[name] = {"via": "claude", "model": name}
            fixed = routing._NATIVE_FALLBACK_MODEL
            out.setdefault(fixed, {"via": "claude", "model": fixed})
            aliases.setdefault(fixed, []).append("claude")
        trusted = sorted(routing.model_label_trusted_creators())
        for name in cc._registry_names():
            if not backend_ok(name):
                continue
            entry = cc._registry_entry(name)
            first = entry.get("kind") == "cloud" and urlsplit(str(entry.get("base_url") or "")).hostname == "api.anthropic.com"
            out[name] = {"via": "host", "model": name, "code": may_change_code(name, first), "who": trusted or "none"}
        for name, entry in out.items():
            if aliases.get(name):
                entry["names"] = aliases[name]
    good, taken = {}, set()
    for name, entry in out.items():             # a registry may have what a table can't, such as two names that look alike
        words = called(name, entry)
        if problem(name, entry) or words & taken:
            log.warning("models: %r can't be taken over into the table", name)
            continue
        good[name] = entry
        taken |= words
    return good


def view():
    """What the page needs next to the settings: the table, whether it is saved, the logins with their limits, the secrets
    that models may use (whether each is set, never its value), and how the host's models are reached."""
    now = table()
    shown = today() if now is None else now
    host = {}
    with trial(shown):
        for name, entry in shown.items():
            if entry["via"] == "host":
                raw = backend(name) or {}
                codex = raw.get("codex") if isinstance(raw.get("codex"), dict) else {}
                host[name] = {"runs": raw.get("adapter") or ("codex" if codex else "cc"), "url": raw.get("base_url") or "",
                              "model": raw.get("model") or codex.get("model") or "", "found": bool(raw),
                              "slow": raw.get("kind") == "local"}
    import routing
    return {"table": shown, "saved": now is not None, "host": host, "signed_in": signed_in(),
            "known": {"claude": sorted(routing.NATIVE_MODEL_ALIASES)},
            "usage": {login: reading(login) for login in LOGINS},
            "secrets": {name: bool(os.environ.get(name)) for name in allowed_secrets()}}

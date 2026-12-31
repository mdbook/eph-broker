"""Site overlay. Code defaults are neutral; a deployment's own values live in broker.yaml or broker.json ($BROKER_CONFIG,
see read_config) and/or the older KEY=VALUE file $BROKER_SITE_ENV or site.conf in config_paths.config_dir() (site.env,
its old name, is read when site.conf is absent; private: the OSS export leaves these out and ships the .example files;
NOT export-ignore, CI builds the RPM from `git archive`).
Loaded on first import with setdefault: the real environment (systemd drop-ins, tests) always wins, then settings.json
when there is one (settings_file.py), then broker config settings, then site.conf. Import this before any module that
reads env at import time."""
import json
import logging
import os
import re
import config_paths
import settings_file
import settings_table

# What the service itself was started with, before any file is read: nothing in a file changes these.
SERVICE_ENV = dict(os.environ)
SERVICE = frozenset(SERVICE_ENV)
SAVED = settings_file.FILE              # settings.json, what the Settings page saves
_HERE = os.path.dirname(os.path.abspath(__file__))
SITE_FILE_NAME = "site.conf"
# Older installs named the file site.env. It is still read, but only when site.conf is absent, so a live install keeps
# working without a migration step. The .env name made a non-secret file look like a secret to agent tooling.
LEGACY_SITE_FILE_NAME = "site.env"


def default_site_file(config_dir=None):
    """The settings file to read when BROKER_SITE_ENV is unset: CONFIG_DIR/site.conf, else the legacy
    CONFIG_DIR/site.env when it is the only one present. Returns (path, ignored_legacy_path_or_None)."""
    d = config_dir or config_paths.config_dir()
    new, old = os.path.join(d, SITE_FILE_NAME), os.path.join(d, LEGACY_SITE_FILE_NAME)
    if os.path.exists(new):
        return new, (old if os.path.exists(old) else None)
    if os.path.exists(old):
        return old, None
    return new, None


_IGNORED_LEGACY = None
if os.getenv("BROKER_SITE_ENV"):
    SITE_ENV = os.getenv("BROKER_SITE_ENV")
else:
    SITE_ENV, _IGNORED_LEGACY = default_site_file()
# The single config file: explicit path, else YAML first, then JSON (no PyYAML needed).
BROKER_CONFIG = os.getenv("BROKER_CONFIG") or os.path.join(config_paths.config_dir(), "broker.yaml")
if not os.getenv("BROKER_CONFIG") and not os.path.exists(BROKER_CONFIG):
    _json_config = os.path.join(config_paths.config_dir(), "broker.json")
    if os.path.exists(_json_config):
        BROKER_CONFIG = _json_config
# Top-level keys of the broker config. `settings` feeds the environment; every other key is the content of the
# config/<key>.json file it replaces (routes: the rows list), except `capabilities` (routing.load_site_capabilities),
# which has no file, `model_denylist` / `hold_labels` (launch/intake policies) and `trackers` (connections.py).
# Anything else is a typo and stops the broker.
SECTIONS = frozenset({"settings", "routes", "capabilities", "constraints", "windows", "provenance", "inbox-accounts",
                      "zulip-wake", "cd-tier", "deploy-paths", "pool-vikunja-ids", "model_denylist", "hold_labels",
                      "trackers"})


class BrokerConfigError(ValueError):
    """The broker config is present but invalid. Raised at import, so the broker refuses to start."""


class ModelDenied(ValueError):
    """The final launch model is forbidden by site policy. Never retry on another model."""


def _yaml_load(text):
    try:
        import yaml
    except ImportError:
        raise BrokerConfigError("reading a YAML config needs PyYAML (python3-pyyaml); "
                                "or point BROKER_CONFIG at a .json file")

    class _Strict(yaml.SafeLoader):
        pass

    def _mapping(loader, node, deep=False):
        keys = [loader.construct_object(k, deep=deep) for k, _ in node.value]
        odd = [k for k in keys if not isinstance(k, str)]
        if odd:   # 1 and true would collide in the dict, and JSON has string keys only
            raise BrokerConfigError(f"key(s) {odd} must be strings, quote them (line {node.start_mark.line + 1})")
        dup = sorted({k for k in keys if keys.count(k) > 1})
        if dup:   # safe_load keeps the last silently; a repeated key is almost always a paste error
            raise BrokerConfigError(f"duplicate key(s) {dup} (line {node.start_mark.line + 1})")
        return loader.construct_mapping(node, deep=deep)

    _Strict.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)
    try:
        return yaml.load(text, Loader=_Strict)
    except yaml.YAMLError as e:
        raise BrokerConfigError(f"not valid YAML ({e})")


def _json_no_dups(pairs):
    """object_pairs_hook for json.loads: a repeated key is refused, the same as in YAML."""
    keys = [k for k, _ in pairs]
    dup = sorted({k for k in keys if keys.count(k) > 1})
    if dup:
        raise BrokerConfigError(f"duplicate key(s) {dup}")
    return dict(pairs)


def read_config(path=None):
    """-> {section: value} from the broker config. Missing default file = {}; an explicit BROKER_CONFIG that does not
    exist, a parse error, a non-mapping or an unknown section -> BrokerConfigError (message names the file)."""
    path = path or BROKER_CONFIG
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        if os.getenv("BROKER_CONFIG") and path == os.getenv("BROKER_CONFIG"):
            raise BrokerConfigError(f"BROKER_CONFIG={path} does not exist")
        return {}
    except (OSError, UnicodeDecodeError) as e:
        raise BrokerConfigError(f"{path}: unreadable ({e})")
    try:
        if path.endswith(".json"):
            try:
                doc = json.loads(text, object_pairs_hook=_json_no_dups)
            except BrokerConfigError:
                raise
            except ValueError as e:
                raise BrokerConfigError(f"not valid JSON ({e})")
        else:
            doc = _yaml_load(text)
    except BrokerConfigError as e:
        raise BrokerConfigError(f"{path}: {e}")
    if doc is None:
        return {}
    if not isinstance(doc, dict):
        raise BrokerConfigError(f"{path}: expected a mapping of sections")
    extra = sorted(str(k) for k in doc if k not in SECTIONS)
    if extra:
        raise BrokerConfigError(f"{path}: unknown section(s) {extra} (known: {', '.join(sorted(SECTIONS))})")
    empty = sorted(k for k, v in doc.items() if v is None)
    if empty:   # `constraints:` with nothing under it would otherwise fall back to the json file silently
        raise BrokerConfigError(f"{path}: section(s) {empty} are empty; remove them or fill them in")
    denylist = doc.get("model_denylist", [])
    if not isinstance(denylist, list) or any(not isinstance(s, str) or not s.strip() for s in denylist):
        raise BrokerConfigError(f"{path}: model_denylist must be a list of non-empty strings")
    holds = doc.get("hold_labels", ["blocked"])
    if not isinstance(holds, list) or any(not (
            isinstance(s, str) and s.strip() or type(s) is int and s > 0) for s in holds):
        raise BrokerConfigError(f"{path}: hold_labels must be a list of non-empty names or positive integer ids")
    try:        # plain data only, so every later copy (section()) can't fail: YAML reads 2026-10-18 as a date
        return json.loads(json.dumps(doc))
    except (TypeError, ValueError) as e:
        raise BrokerConfigError(f"{path}: a value isn't plain data, quote dates and times ({e})")


def _setting_value(key, v):
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, (int, float, str)):
        return str(v)
    # Scalars only for now: a list-shaped knob keeps its own separator (":" or ","), written as one string
    raise BrokerConfigError(f"{BROKER_CONFIG}: settings.{key} must be a string, number or true/false")


def load_settings(doc, environ=None):
    """setdefault every `settings:` entry into `environ`, by default the real environment (what is set there wins).
    Returns the keys set."""
    environ = os.environ if environ is None else environ
    settings = doc.get("settings") or {}
    if not isinstance(settings, dict):
        raise BrokerConfigError(f"{BROKER_CONFIG}: settings must be a mapping of NAME: value")
    out = []
    for k, v in settings.items():
        if not (isinstance(k, str) and k.isidentifier()):
            raise BrokerConfigError(f"{BROKER_CONFIG}: settings key {k!r} is not a variable name")
        v = _setting_value(k, v)
        if k not in environ:
            environ[k] = v
            out.append(k)
    return out


def with_saved(doc, saved):
    """The broker config `doc` with the settings of settings.json in it, the document itself when there is no such file.
    A setting that the service sets is left out. What is not in here (constraints, windows, routing overrides, repo
    aliases) is put in where it is read."""
    if saved is None:
        return doc
    settings = doc.get("settings") or {}
    if not isinstance(settings, dict):
        raise BrokerConfigError(f"{BROKER_CONFIG}: settings must be a mapping of NAME: value")
    names = [n for n in saved if settings_table.in_environment(n) and n not in SERVICE]
    return {**doc, **{k: saved[k] for k in ("model_denylist", "hold_labels", "routes", "trackers") if k in saved},
            "settings": {**settings, **{n: settings_table.as_text(saved[n]) for n in names}}}


BROKER_DOC = read_config()              # the broker config alone, as it was at the start
if not SAVED.loaded:
    try:
        SAVED.load(start=True)
    except settings_file.Broken as e:
        raise BrokerConfigError(str(e)) from None
CONFIG = with_saved(BROKER_DOC, SAVED.values)
SAVED_AT_START = frozenset(SAVED.values or ())


def section(name, config=None):
    """The broker config section `name` (a fresh copy), or None when the file doesn't set it. Callers fall back to
    their config/<name>.json file on None and log that the file is ignored otherwise."""
    if name not in SECTIONS:
        raise KeyError(name)
    doc = CONFIG if config is None else config
    return json.loads(json.dumps(doc[name])) if name in doc else None


def has_hold_label(labels, label_ids=()):
    """Exact case-insensitive names or numeric ids, never substring matches. Empty config disables holds.

    The usual tap sends label titles; id-aware taps can also send label_ids, or full label objects.
    Read at startup, like routes. No tracker-specific ids are built into the policy.
    """
    if isinstance(labels, str):
        labels = [labels]
    names, ids = set(), {str(i) for i in (label_ids or [])}
    for label in labels or []:
        if isinstance(label, dict):
            names.add(str(label.get("title") or "").strip().casefold())
            ids.add(str(label.get("id")))
        elif type(label) is int:
            ids.add(str(label))
        else:
            names.add(str(label).strip().casefold())
    return any(str(s) in ids if type(s) is int else s.strip().casefold() in names
               for s in CONFIG.get("hold_labels", ["blocked"]))


def require_model_allowed(model, env=None):
    """Last-launch guard for every harness: case-insensitive literal substrings, empty = no restriction.
    CC can remap aliases and auxiliary calls through its final environment, so check those model ids too.
    The broker publishes a validated policy on SIGHUP; an existing turn is never interrupted.
    """
    denylist = CONFIG.get("model_denylist", [])
    candidates = [("model", model)]
    for key, value in (env or {}).items():
        if key in ("ANTHROPIC_MODEL", "ANTHROPIC_SMALL_FAST_MODEL") or (
                key.startswith("ANTHROPIC_DEFAULT_") and key.endswith("_MODEL")):
            candidates.append((key, value))
    for source, value in candidates:
        for denied in denylist:
            if value and denied.casefold() in str(value).casefold():
                raise ModelDenied(f"model_denylist refuses {source} {value!r} (matches {denied!r}); "
                                  "no worker launched, no model fallback (fail-closed)")


def load(path=SITE_ENV, environ=None):
    """setdefault every KEY=VALUE line of `path` into `environ`, by default the real environment (blank lines and #
    comments skipped, one layer of matching quotes stripped). Missing file = no-op. Returns the keys it set."""
    environ = os.environ if environ is None else environ
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return []
    out = []
    for ln in lines:
        ln = ln.strip()
        if not ln or ln.startswith("#") or "=" not in ln:
            continue
        k, v = (s.strip() for s in ln.split("=", 1))
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        if k.isidentifier() and k not in environ:
            environ[k] = v
            out.append(k)
    return out


# An explicit BROKER_SITE_ENV that does not exist is a typo, not "no site": refuse to start
# (a silent no-op would drop every site allowlist/deny). If the default file is missing (an OSS install), warn once.
# Broker config settings load first, so they win over site.conf; the real environment wins over both.
if not os.path.exists(SITE_ENV):
    if os.getenv("BROKER_SITE_ENV"):
        raise FileNotFoundError(f"BROKER_SITE_ENV={SITE_ENV} does not exist")
    if not CONFIG and SAVED.values is None:
        logging.getLogger("eph-broker.site_env").warning(
            "no %s or %s: neutral defaults (see config/broker.example.yaml)", BROKER_CONFIG, SITE_ENV)
if _IGNORED_LEGACY:   # both present: an edit to the old file would silently stop applying
    logging.getLogger("eph-broker.site_env").warning(
        "%s is ignored because %s exists; merge it into %s and remove it", _IGNORED_LEGACY, SITE_ENV, SITE_FILE_NAME)
load_settings(CONFIG)
load()


def ticket_url(task_id):
    """Link for a tracker ticket: TICKET_URL_TEMPLATE (`{}` = global id) or plain `#<id>` when unset.
    Plain substitution, never str.format: a stray brace in the template must not raise mid-notify."""
    t = os.getenv("TICKET_URL_TEMPLATE", "")
    return t.replace("{}", str(task_id)) if "{}" in t else f"#{task_id}"


def ticket_id_regex():
    """Regex whose group 1 is the ticket id in a TICKET_URL_TEMPLATE link (scheme-less, so http/https both
    match); None when the template is unset or has no `{}`."""
    t = os.getenv("TICKET_URL_TEMPLATE", "")
    if "{}" not in t:
        return None
    head = re.sub(r"^[a-z]+://", "", t.split("{}", 1)[0])
    return re.compile(re.escape(head) + r"(\d+)")


def gitlab_web_url():
    """GitLab web root (no trailing /) from GITLAB_WEB_URL; "" when unset."""
    return os.getenv("GITLAB_WEB_URL", "").rstrip("/")


def gitlab_api_url():
    """GitLab REST root: GITLAB_API, else GITLAB_WEB_URL + /api/v4, else "" (GitLab features then fail closed)."""
    web = gitlab_web_url()
    return os.getenv("GITLAB_API") or (web + "/api/v4" if web else "")


_BARE_HOST = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*")


_PUSH_PORT = re.compile(r"[1-9][0-9]{0,4}")


def valid_push_host(entry):
    """Whether a BROKER_PUSH_HOSTS entry is a lowercase `host` or `host:port`, the only forms the guard can match."""
    host, colon, port = entry.partition(":")
    return bool(_BARE_HOST.fullmatch(host)) and (
        not colon or bool(_PUSH_PORT.fullmatch(port)) and int(port) <= 65535)


def bad_push_hosts():
    """BROKER_PUSH_HOSTS entries that can never match a push URL (scheme, path, userinfo, wildcard, bad port...),
    so these silently allow nothing."""
    return sorted(h for h in push_hosts() if not valid_push_host(h))


def push_hosts():
    """Allowlist: the ONLY hosts a worker branch may be pushed to (BROKER_PUSH_HOSTS, comma list of `host` or
    `host:port`). A bare host means the https port, so `host:443` is the same entry; any other port has to be
    named. Unset/empty = nothing may be pushed (fail closed)."""
    entries = (h.strip().lower() for h in os.getenv("BROKER_PUSH_HOSTS", "").split(","))
    return frozenset(h[:-4] if h.endswith(":443") and valid_push_host(h) else h for h in entries if h)


def push_host_of(url):
    """The push_hosts() entry a urlsplit() result needs: `host`, or `host:port` for a port other than 443.
    "" without a host. Raises ValueError on a malformed port."""
    if not url.hostname:
        return ""
    return url.hostname if url.port in (None, 443) else f"{url.hostname}:{url.port}"

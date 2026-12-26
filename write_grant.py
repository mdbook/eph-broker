#!/usr/bin/env python3
"""write_grant.py: opt-in live-write grants for the infra-eph rows.

At spawn of an infra row (routing._INFRA_ROW / _INFRA_GENERAL_ROW, domain "infra") the broker decides,
DETERMINISTICALLY and with ZERO LLM in the path, whether the worker gets a write grant. If so it writes a
grant file {ticket, bundles, nonce, expires} that the configured write wrappers
check before passing a write tool through. cc.capability_tool_grant allow-lists these wrappers ONLY
when a grant file was written for this worker; with no grant the wrapper token stays on the deny-floor.

Decision (make_grant), every input broker-side (never worker-derived):
  * the rollback flag EPH_WRITE_GRANTS_ENABLED is on (DEFAULT OFF until the canary; it rides the live
    20-flags.conf drop-in, read at call time so a drop-in edit plus restart flips it);
  * provenance is TRUSTED: the ticket's creator (off the fetched ticket's `created_by`) AND the event doer
    that assigned it (brief["last_doer"], when present) are each the owner or a named standing
    fleet agent.
    Trusted set = routing.model_label_trusted_creators() (site MODEL_LABEL_TRUSTED_CREATORS, the model-label
    check) + the named standing agents in provenance._HANDOFF_DOERS (the handoff check), MINUS the roster's
    untrusted_authors (e.g. a shared service account; pool TFAs write Vikunja as svc-agent, so it
    is not a trustworthy author for a live-write grant). An unknown or absent
    creator means NO grant (fail-closed);
  * the ticket does not carry the opt-out label `write:none`.
Then bundles = EPH_WRITE_BUNDLES (unset = none). Anything else gives None (no grant).

Value-free: identity NAMES only, no secrets. The grant file holds no credential; the wrapper owns auth.
"""
import json, os, re, secrets, subprocess, time, logging

import provenance
import routing

log = logging.getLogger("eph-broker.write-grant")

DEFAULT_BUNDLES = ()                     # bundle names are a deployment's own: none until EPH_WRITE_BUNDLES names them
OPT_OUT_LABEL = "write:none"
AUDIT_TAG = "mcp-rw"                     # default journal SYSLOG_IDENTIFIER
AUDIT_MAX_LINES = 50                     # cap on audit lines carried into the closing comment
DOCKER_SYNC_UNCONFIGURED = "docker-sync is unavailable: EPH_WRITE_DOCKER_SYNC_REPO is unset"
DOCKER_SYNC_NO_WRAPPER = "docker-sync is unavailable: EPH_WRITE_DOCKER_SYNC_WRAPPER is unset"
_UNTRUSTED_AUTHORS = provenance._UNTRUSTED_AUTHORS   # roster "untrusted_authors"


def _env_list(name, default):
    """Comma lists replace defaults; an explicitly empty list disables the surface."""
    raw = os.getenv(name)
    return tuple(dict.fromkeys(s.strip() for s in raw.split(",") if s.strip())) if raw is not None else default


def bundles():
    return _env_list("EPH_WRITE_BUNDLES", DEFAULT_BUNDLES)


def docker_sync_wrapper():
    """The write wrapper whose exact `sync` call may update EPH_WRITE_DOCKER_SYNC_REPO through the write relay
    (adapters/codex_write.py): on Codex, and on Claude Code in the sandbox. Unset = "" = no wrapper."""
    return os.getenv("EPH_WRITE_DOCKER_SYNC_WRAPPER", "").strip()


def log_startup():
    if enabled() and not bundles():
        log.warning("write grants: EPH_WRITE_GRANTS_ENABLED is on but EPH_WRITE_BUNDLES names no bundle; "
                    "grants will carry none")
    if "docker-sync" not in bundles():
        return
    if not docker_sync_wrapper():
        log.warning("write grants: EPH_WRITE_DOCKER_SYNC_WRAPPER is unset; no wrapper can sync the live checkout "
                    "through the write relay (Codex, and Claude Code in the sandbox)")
    elif not os.getenv("EPH_WRITE_DOCKER_SYNC_REPO", ""):
        log.warning("write grants: %s; %s sync will be refused", DOCKER_SYNC_UNCONFIGURED, docker_sync_wrapper())


def wrappers(protected_commands):
    """Bare script names only: never interpolate paths, shell syntax or permission wildcards into rules."""
    names = _env_list("EPH_WRITE_WRAPPERS", ("mcp-rw.sh",))
    if any(not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", n) for n in names):
        log.error("write grants: invalid EPH_WRITE_WRAPPERS; no write wrappers granted")
        return ()
    collisions = set(names) & set(protected_commands)
    if collisions:
        log.error("write grants: EPH_WRITE_WRAPPERS collides with deny-floor commands %s; using default wrappers",
                  ", ".join(sorted(collisions)))
        return ("mcp-rw.sh",)
    return names


MCP_WRAPPER = "mcp-rw.sh"     # The wrapper the infra modules describe for the MCP bundles
_NAME_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
_USAGE_MAX = 300


def wrapper_usage():
    """EPH_WRITE_WRAPPER_USAGE: a JSON object {"<wrapper>": {"usage": "<one line>", "bundles": [...]}}.

    The site layer names what each extra write wrapper does, so the infra prompts can say which wrapper owns
    which bundle. Core ships no entries. -> {name: (usage, bundles)}. Raises ValueError on a malformed value:
    it is read at prompt render time, an operator step that should fail loudly rather than drop a wrapper."""
    raw = os.getenv("EPH_WRITE_WRAPPER_USAGE", "").strip()
    if not raw:
        return {}
    try:
        doc = json.loads(raw)
    except ValueError as e:
        raise ValueError(f"EPH_WRITE_WRAPPER_USAGE is not JSON: {e}")
    if not isinstance(doc, dict):
        raise ValueError("EPH_WRITE_WRAPPER_USAGE must be a JSON object keyed by wrapper name")
    out = {}
    for name, entry in doc.items():
        if not _NAME_RE.fullmatch(name):
            raise ValueError(f"EPH_WRITE_WRAPPER_USAGE: invalid wrapper name {name!r}")
        usage = entry.get("usage") if isinstance(entry, dict) else None
        if not isinstance(usage, str) or not usage.strip() or "\n" in usage or len(usage) > _USAGE_MAX:
            raise ValueError(f"EPH_WRITE_WRAPPER_USAGE: {name} needs a one-line \"usage\" of at most "
                             f"{_USAGE_MAX} characters")
        owned = entry.get("bundles", [])
        if not isinstance(owned, list) or any(not isinstance(b, str) or not _NAME_RE.fullmatch(b) for b in owned):
            raise ValueError(f"EPH_WRITE_WRAPPER_USAGE: {name} \"bundles\" must be a list of bundle names")
        out[name] = (usage.strip(), tuple(dict.fromkeys(owned)))
    return out


def _code_list(items, sep):
    items = [f"`{i}`" for i in items]
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + f" {sep} " + items[-1]


def prompt_vars(granted_wrappers):
    """The {{var}} slots the infra prompt modules use to name the live-write wrappers.

    `granted_wrappers` is the startup snapshot the tool grant allows (adapters.cc._WRITE_WRAPPERS), so the prompt
    offers exactly the wrappers a granted worker can call. `mcp-rw.sh` keeps the modules' own MCP text. Every
    other wrapper needs a usage line in EPH_WRITE_WRAPPER_USAGE and is listed with the bundles it owns; a wrapper
    whose declared bundles are all absent from EPH_WRITE_BUNDLES is never granted a bundle, so it is not offered.
    With only `mcp-rw.sh` (the default) the slots render the original text exactly. Raises ValueError when the
    config cannot be rendered truthfully."""
    usage, granted_bundles = wrapper_usage(), set(bundles())
    if MCP_WRAPPER not in granted_wrappers:
        raise ValueError(f"the infra prompt modules describe {MCP_WRAPPER} for the MCP bundles, but it is not a "
                         "granted write wrapper (EPH_WRITE_WRAPPERS invalid, empty or without it); keep it or "
                         "override the infra modules under modules/site/")
    extra = []
    for name in granted_wrappers:
        if name == MCP_WRAPPER:
            continue
        if name not in usage:
            raise ValueError(f"EPH_WRITE_WRAPPERS grants {name} but EPH_WRITE_WRAPPER_USAGE has no usage line for it")
        line, owned = usage[name]
        if owned:
            owned = tuple(b for b in owned if b in granted_bundles)
            if not owned:
                continue                    # None of its bundles are granted: never offer it
        extra.append((name, line, owned))
    names = [MCP_WRAPPER] + [n for n, _, _ in extra]
    calls = [f"{MCP_WRAPPER} <bridge> …"] + [f"{n} …" for n in names[1:]]
    block = ""
    if extra:
        rows = [f"- `{n}`" + (f" (bundles {_code_list(owned, 'and')})" if owned else "") + f": {line}"
                for n, line, owned in extra]
        block = ("\n\nOther write wrappers own the bundles listed with them. Use each one ONLY for its own "
                 "bundles, on ordinary Bash, one call per command; the same grant, audit, and refusal rules "
                 "apply:\n" + "\n".join(rows))
    return {"write_wrappers": _code_list(names, "or"),
            "write_wrapper_calls": " or ".join(f"`{c}`" for c in calls),
            "write_wrapper_usage": block}


def audit_tags():
    return _env_list("EPH_WRITE_AUDIT_TAGS", (AUDIT_TAG,))


def enabled():
    """Rollback flag (DEFAULT OFF). Read at call time."""
    return os.getenv("EPH_WRITE_GRANTS_ENABLED", "0").strip().lower() in ("1", "true", "yes", "on")


def codex_enabled():
    """Whether a granted worker may run on Codex, its writes relayed by the broker (adapters/codex_write.py).
    DEFAULT OFF. Read at call time."""
    return os.getenv("EPH_WRITE_GRANT_CODEX_ENABLED", "0").strip().lower() in ("1", "true", "yes", "on")


def grant_dir():
    return os.getenv("EPH_WRITE_GRANT_DIR", os.path.expanduser("~/.local/state/eph-broker/write-grants"))


def relay_dir():
    """Relay state of Claude Code turns (adapters/cc.py _write_relay)."""
    return grant_dir().rstrip("/") + "-relay"


def codex_home_root():
    """Private homes of Codex workers (adapters/codex.py). The relay state of Codex turns lies beside them."""
    return os.getenv("CODEX_HOME_ROOT", os.path.expanduser("~/.cache/eph-codex-homes"))


def state_dirs(codex_writes=None):
    """The one list of live-write state that sandboxed workers must not see, on every harness: the grant files
    (always first), then the relay state of each harness that has a relay. A new relay's directory goes here.
    `codex_writes`: the Codex harness's own directory, when it was built with another home root."""
    return (grant_dir(), relay_dir(), codex_writes or os.path.abspath(codex_home_root()) + "-writes")


def make_state_dirs():
    """state_dirs(), created if missing: a mask needs an existing path at launch, and another worker's turn may
    create the directory later. A failure is only logged: a turn that needs its directory fails on its own."""
    dirs = state_dirs()
    for d in dirs:
        try:
            os.makedirs(d, mode=0o700, exist_ok=True)
        except OSError as e:
            log.warning("write grants: cannot create %s (%s)", d, e)
    return dirs


def grant_ttl_s():
    try:
        return max(60, int(os.getenv("EPH_WRITE_GRANT_TTL_S", "3600")))
    except ValueError:
        return 3600


def trusted_identities():
    return (set(routing.model_label_trusted_creators()) | set(provenance._HANDOFF_DOERS)) - _UNTRUSTED_AUTHORS


def trusted_provenance(creator, assigner=None):
    """True iff the creator is trusted AND the assigner (when known) is trusted. Pure, fail-closed."""
    trusted = trusted_identities()
    c = str(creator or "").strip().lower()
    if not c or c not in trusted:
        return False
    a = str(assigner or "").strip().lower()
    return not a or a in trusted


def make_grant(task_id, labels, creator, assigner=None, now=None):
    """-> grant dict {ticket, bundles, nonce, expires} or None. Pure apart from the nonce/clock + flag read."""
    if not enabled() or task_id is None:
        return None
    if OPT_OUT_LABEL in {str(l).strip().lower() for l in (labels or [])}:
        return None
    if not trusted_provenance(creator, assigner):
        return None
    now = time.time() if now is None else now
    return {"ticket": int(task_id), "bundles": list(bundles()),
            "nonce": secrets.token_hex(16), "expires": int(now + grant_ttl_s())}


def write_grant_file(grant, directory=None):
    """Atomically write the grant (mode 0600, dir 0700) as <dir>/<ticket>.json. -> path."""
    d = directory or grant_dir()
    os.makedirs(d, mode=0o700, exist_ok=True)
    path = os.path.join(d, f"{int(grant['ticket'])}.json")
    tmp = f"{path}.{grant['nonce']}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(grant, f)
    os.replace(tmp, path)
    return path


def remove_grant_file(path):
    """Best-effort revoke at worker teardown. Never raises."""
    try:
        if path:
            os.unlink(path)
    except OSError:
        pass


def apply_worker_env(env, path):
    """Install the wrapper's env pair from the broker-written file, never inherited env or ticket text.

    A missing/invalid granted file refuses launch rather than sending a partial grant to the wrapper.
    No grant clears both names, including any route/backend overrides.
    """
    env.pop("EPH_WRITE_GRANT_FILE", None)
    env.pop("EPH_WRITE_GRANT_NONCE", None)
    if not path:
        return
    path = os.path.abspath(path)
    with open(path, encoding="utf-8") as f:
        grant = json.load(f)
    nonce = grant.get("nonce") if isinstance(grant, dict) else None
    if not isinstance(nonce, str) or not nonce:
        raise ValueError("write grant file must contain a nonempty nonce")
    env.update(EPH_WRITE_GRANT_FILE=path, EPH_WRITE_GRANT_NONCE=nonce)


def _journal_reader(since_epoch):
    tags = audit_tags()
    if not tags:
        return ""                       # no -t would accidentally query the entire journal
    out = subprocess.run(["journalctl"] + [arg for tag in tags for arg in ("-t", tag)] +
                         ["--since", f"@{int(since_epoch)}",
                          "-o", "short-iso", "--no-pager", "-q"],
                         capture_output=True, text=True, timeout=15)
    return out.stdout if out.returncode == 0 else None


def audit_lines(task_id, nonce, since_epoch, reader=None):
    """This ticket's write audit lines since `since_epoch` (EPH_WRITE_AUDIT_TAGS), capped. A line belongs to
    the ticket if it carries the grant nonce or a `ticket=<id>` / `ticket: <id>` field. -> list[str], or None
    when the journal could not be read."""
    try:
        raw = (reader or _journal_reader)(since_epoch)
    except Exception as e:                                 # noqa: BLE001; an audit read never breaks a post
        log.warning("mcp-rw audit read failed task=%s: %s", task_id, e)
        return None
    if raw is None:
        return None
    tid_re = re.compile(rf"\bticket[=:]\s*#?{int(task_id)}\b")
    lines = [l for l in raw.splitlines() if l.strip() and ((nonce and nonce in l) or tid_re.search(l))]
    return lines[-AUDIT_MAX_LINES:]

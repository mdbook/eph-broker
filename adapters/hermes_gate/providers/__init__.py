"""Exec-gate providers: the judge eph-gate consults AFTER its own floors.

eph-gate (gate.py) is the broker's built-in floor: the capability grant from cc.capability_tool_grant, the secret
floor, worktree confinement. Where a capability also needs an outside judge (today: `general` on hermes), gate.judge()
asks the provider named by EXEC_GATE. Nothing about any one gate lives in gate.py; it all lives in a module here.

A provider module declares:
    NAME                  the EXEC_GATE value that selects it
    LABEL                 human name for reasons and operator alerts
    FLOOR_FILES           regex fragments: the gate's own policy files. A write to one is a hard floor deny, every
                          capability (matched case-insensitively against the path's tail)
    FLOOR_TERMS           regex fragments: a general terminal command that mentions one is a hard floor deny
    config(env)           BROKER side, at policy build: read the provider's EXEC_GATE_* keys from `env`, return a
                          JSON-safe dict (it rides in the per-turn policy file). Raise ValueError on a misconfig:
                          the turn is refused, never run ungated
    judge(request, cfg)   PLUGIN side, inside the worker's harness: one decision. request = {tool (Claude Code
                          shaped: Bash / Write / Edit), tool_input, cwd, session_id, capability, write_root}; cfg =
                          what config() returned plus the shared keys below. Returns {"decision": "allow" | "deny",
                          "reason": str, "token": str or None}. token = an override id the operator can grant
                          (Portcullis: the allow-once sha). gate.judge() turns ANY other outcome (an exception, a
                          non-dict, a missing decision) into a deny
    floor_terms(cfg)      optional, broker side: LITERAL names (escaped here) a general terminal command may not
                          mention, derived from the provider's own config (Portcullis: its home dir), so the
                          gate protects its own state with no extra site key
    override_hint(cfg)    optional, broker side: one line telling the operator how to override a deny that carries
                          a token. None = no override path
    NEEDS_AGENT           optional: True when the gate knows its callers by name. judge_config() then puts the
                          broker's name for this worker in cfg["agent"], through the provider's check_agent(name)
                          (ValueError on a missing or bad one)
    prepare_session(spec, env, save)
                          optional, LAUNCHER side (`fleetctl start`): set the gate up for one agent before it starts.
                          spec = {name, harness, account ("" when its row has no run_as), folder}; env = the settings.
                          Returns the extra env for the agent, or None when it is not configured. When there is
                          something to clean up later, call save(argv) once BEFORE setting anything up: an argument
                          list for clean_up(), saved as JSON. Raise ValueError to refuse the start. From save() on the
                          launcher runs the clean-up, also after a refusal. It may be run by another process, more than
                          once, and for a set-up that never began, stopped halfway or is still running: all of that must
                          be harmless

Shared keys every provider gets in cfg: provider (NAME), timeout (EXEC_GATE_TIMEOUT, seconds as a string, default
"5.0"), inherit_env (EXEC_GATE_INHERIT_ENV: env names a subprocess gate may inherit). EXEC_GATE_PROTECTED_TERMS adds
literal names to the terminal floor on top of the provider's own, whatever the provider.

STDLIB ONLY and Python 3.9-safe, like gate.py: this package is copied into the worker's plugin dir with it.
"""
import os, re

from . import command, deny, exec_cmd, none, portcullis, portcullis03

PROVIDERS = {m.NAME: m for m in (deny, none, exec_cmd, portcullis, portcullis03)}
DEFAULT = deny.NAME
DEFAULT_TIMEOUT = "5.0"
_TOKEN_RE = re.compile(r"[A-Za-z0-9._-]{1,128}")


def get(name):
    """Provider module for `name`; ValueError for anything not registered (a typo never runs ungated)."""
    try:
        return PROVIDERS[name]
    except (KeyError, TypeError):
        raise ValueError("unknown exec gate %r (known: %s)" % (name, ", ".join(sorted(PROVIDERS))))


def selected(env=None):
    env = os.environ if env is None else env
    return get(env.get("EXEC_GATE") or DEFAULT)


def judge_config(env=None, agent=None):
    """The `judge` block of a per-turn policy: the selected provider's config + the shared keys. ValueError on a
    misconfig. `agent` = the broker's name for this worker; only a NEEDS_AGENT provider uses it."""
    env = os.environ if env is None else env
    prov = selected(env)
    timeout = env.get("EXEC_GATE_TIMEOUT") or DEFAULT_TIMEOUT
    try:
        ok = float(timeout) > 0
    except ValueError:
        ok = False
    if not ok:
        raise ValueError("EXEC_GATE_TIMEOUT must be a positive number of seconds, got %r" % timeout)
    inherit_env = command.inherit_env(env)
    cfg = dict(prov.config(env))
    cfg.update(provider=prov.NAME, timeout=timeout, inherit_env=inherit_env)
    if getattr(prov, "NEEDS_AGENT", False):
        cfg["agent"] = prov.check_agent(agent)
    return cfg


def floor(env=None):
    """The provider-declared floors for a per-turn policy (every capability): {"files": [...], "terms": [...]},
    regex fragments. EXEC_GATE_PROTECTED_TERMS entries are literal and escaped here."""
    env = os.environ if env is None else env
    prov = selected(env)
    names = []
    fn = getattr(prov, "floor_terms", None)
    if fn:
        try:
            names = list(fn(prov.config(env)))
        except ValueError:
            pass                        # a misconfigured provider refuses every judged turn in judge_config()
    seen, literal = set(), []
    for t in names + command.csv(env.get("EXEC_GATE_PROTECTED_TERMS")):
        if t.lower() not in seen:
            seen.add(t.lower()); literal.append(re.escape(t))
    return {"files": list(prov.FLOOR_FILES), "terms": list(prov.FLOOR_TERMS) + literal}


def prepare_session(spec, save, env=None):
    """What the selected provider's prepare_session returns, None when it has no such hook. ValueError = do not start, and
    run the clean-up if `save` got one."""
    env = os.environ if env is None else env
    fn = getattr(selected(env), "prepare_session", None)
    return fn(spec, env, save) if fn else None


def clean_up(argv, env=None):
    """Run the clean-up that prepare_session saved. ValueError when it fails."""
    command.run(argv, os.environ if env is None else env)


def valid_token(tok):
    return tok if isinstance(tok, str) and _TOKEN_RE.fullmatch(tok) else None


def label(env=None):
    try:
        return selected(env).LABEL
    except ValueError:
        return "the exec gate"


def override_hint(env=None):
    """How the operator overrides a token-carrying deny, or None. Never raises (it only feeds an alert)."""
    try:
        prov = selected(env)
        fn = getattr(prov, "override_hint", None)
        return fn(prov.config(os.environ if env is None else env)) if fn else None
    except Exception:                   # noqa: BLE001 - a hint is cosmetic; a misconfig is refused elsewhere
        return None

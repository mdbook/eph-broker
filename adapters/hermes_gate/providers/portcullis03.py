"""`portcullis03`: a Portcullis 0.3 server, asked through its own Claude Code hook client. One hook run per judged call.

Config:
    EXEC_GATE_PORTCULLIS03_ADDRESS     the server, `unix:/absolute/socket` (required)
    EXEC_GATE_PORTCULLIS03_BIN         the `portcullis` command (default DEFAULT_BIN)

The hook gets a Claude Code PreToolUse event on stdin and answers with hookSpecificOutput, like the 0.2 wrapper.
What differs from `portcullis` (0.2):
    no gate dir      modes live on the server, per agent name. An agent in shadow mode gets NO output, which is a deny
                     here: only an explicit allow passes.
    agent name       `eph-general-<ticket>`, set by the broker (routing.portcullis_agent), never by the worker.
    questions        a question is a deny whose text holds its code and what to do next. The worker retries the same
                     call after a yes, so the text is passed on whole and there is no override token.
    time             the server may take 27.5 s. EXEC_GATE_TIMEOUT (default 5 s) is not used; TIMEOUT_S is.

settings() and command() are also the code lane's (routing.code_portcullis): one definition of a valid 0.3 setting.
"""
import json, os, re, shlex, subprocess

NAME = "portcullis03"
LABEL = "Portcullis"
NEEDS_AGENT = True                      # providers.judge_config puts the worker's agent name in cfg["agent"]
# Same policy file floor as 0.2: a worker never writes the gate's own policy input.
FLOOR_FILES = (r"AUTHORIZED\.md",)
FLOOR_TERMS = (r"authori[sz]ed\.md",)
DEFAULT_BIN = "/opt/portcullis/venv/bin/portcullis"
TIMEOUT_S = 30                          # above the server's 27.5 s; every timeout around the hook must exceed this
_ADDRESS_RE = re.compile(r"unix:/[^\s\x00-\x1f\x7f]+")
_AGENT_RE = re.compile(r"[a-z0-9][a-z0-9_.-]*")


def settings(env, address_key, bin_key):
    """(bin, address) from `env`, or None when the address is unset. ValueError on anything unusable: the caller
    refuses the turn, it never falls back to another gate."""
    address = (env.get(address_key) or "").strip()
    if not address:
        return None
    if not _ADDRESS_RE.fullmatch(address):
        raise ValueError("%s must be unix:/absolute/socket, got %r" % (address_key, address))
    binary = os.path.expanduser((env.get(bin_key) or "").strip() or DEFAULT_BIN)
    if not os.path.isabs(binary) or not os.path.isfile(binary) or not os.access(binary, os.X_OK):
        raise ValueError("%s must be an absolute path to an executable file, got %r" % (bin_key, binary))
    return binary, address


def check_agent(agent):
    if not isinstance(agent, str) or not _AGENT_RE.fullmatch(agent):
        raise ValueError("Portcullis 0.3 needs a valid agent name, got %r" % (agent,))
    return agent


def argv(binary, address, agent):
    return [binary, "hook", "--harness", "claude-code", "--agent", check_agent(agent), "--address", address]


def command(binary, address, agent):
    """The hook as one shell-quoted command line."""
    return " ".join(shlex.quote(a) for a in argv(binary, address, agent))


def config(env):
    found = settings(env, "EXEC_GATE_PORTCULLIS03_ADDRESS", "EXEC_GATE_PORTCULLIS03_BIN")
    if found is None:
        raise ValueError("EXEC_GATE=portcullis03 needs EXEC_GATE_PORTCULLIS03_ADDRESS")
    return {"bin": found[0], "address": found[1]}


def floor_terms(cfg):
    """A general terminal command may not name the server's socket or the client that talks to it."""
    return [cfg["address"][len("unix:"):], cfg["bin"]]


def _deny(reason):
    return {"decision": "deny", "reason": "eph-gate: DENIED by Portcullis, " + reason, "token": None}


def judge(request, cfg):
    try:
        cmd = argv(cfg["bin"], cfg["address"], cfg["agent"])
        root = request["write_root"]
        if not root or not os.path.isabs(root):
            raise ValueError("no worktree root")
    except (KeyError, TypeError, ValueError) as e:
        return _deny("%s: not configured (%s), fail-closed" % (request.get("tool"), type(e).__name__))
    env = {"PATH": "/usr/bin:/bin", "HOME": os.path.expanduser("~")}
    env.update({k: os.environ[k] for k in cfg.get("inherit_env") or () if os.environ.get(k)})
    env["CLAUDE_PROJECT_DIR"] = root    # last: from the broker's policy, whatever inherit_env names
    event = {"hook_event_name": "PreToolUse", "tool_name": request.get("tool"),
             "tool_input": request.get("tool_input"), "cwd": request.get("cwd"),
             "session_id": request.get("session_id")}
    try:
        r = subprocess.run(cmd, input=json.dumps(event), env=env, cwd=request.get("cwd"), capture_output=True,
                           text=True, timeout=TIMEOUT_S)
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        return _deny("%s: the hook did not run (%s), fail-closed" % (request.get("tool"), type(e).__name__))
    if r.returncode != 0:
        return _deny((r.stderr or "").strip()[:400] or "hook exit %s, fail-closed" % r.returncode)
    try:
        answer = json.loads(r.stdout)["hookSpecificOutput"]
        decision, reason = answer.get("permissionDecision"), answer.get("permissionDecisionReason")
    except (ValueError, KeyError, TypeError, AttributeError):
        decision, reason = None, None
    reason = reason if isinstance(reason, str) else ""
    if decision == "allow":
        return {"decision": "allow", "reason": "allowed by Portcullis: " + reason[:200], "token": None}
    return _deny(reason or "no decision (fail-closed)")

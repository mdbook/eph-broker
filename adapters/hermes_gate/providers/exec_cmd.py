"""`exec`: bring your own gate, in any language. EXEC_GATE_COMMAND is run once per judged call.

In:  the request as one JSON object on stdin: {"tool", "tool_input", "cwd", "session_id", "capability",
     "write_root"} (tool is Claude Code shaped: Bash / Write / Edit; tool_input is that tool's input).
Out: one JSON object on stdout: {"decision": "allow" | "deny", "reason": "..."}, exit 0.
Anything else is a deny: a non-zero exit, a timeout (EXEC_GATE_TIMEOUT), no output, non-JSON, a decision other than
"allow". The command runs with cwd = the call's cwd and a minimal env (PATH=/usr/bin:/bin, HOME, plus the names in
EXEC_GATE_INHERIT_ENV), never the worker's own env.

Optional, for agents that `fleetctl start` starts: EXEC_GATE_PREPARE_COMMAND runs before the start with four more
arguments, name, harness, account and folder, and prints {"env": {...}}. Only names in EXEC_GATE_PREPARE_ENV are accepted.
Anything else refuses the start. EXEC_GATE_CLEANUP_COMMAND gets the same arguments when the agent was stopped or its start
failed (command.py runs both).
"""
import json, os, shlex, subprocess

from . import command

NAME = "exec"
LABEL = "exec gate"
FLOOR_FILES = ()
FLOOR_TERMS = ()
_REASON_CAP = 400


def _argv(env, key):
    """The command in the setting `key` as a list, empty when it is unset."""
    try:
        argv = shlex.split(env.get(key) or "")
    except ValueError as e:
        raise ValueError("%s does not parse (%s)" % (key, e))
    if argv:
        argv[0] = os.path.expanduser(argv[0])
        if not os.path.isabs(argv[0]):
            raise ValueError("%s must start with an absolute path, got %r" % (key, argv[0]))
    return argv


def config(env):
    argv = _argv(env, "EXEC_GATE_COMMAND")
    if not argv:
        raise ValueError("EXEC_GATE=exec needs EXEC_GATE_COMMAND")
    return {"argv": argv}


def prepare_session(spec, env):
    argv, after = _argv(env, "EXEC_GATE_PREPARE_COMMAND"), _argv(env, "EXEC_GATE_CLEANUP_COMMAND")
    if not argv:
        return None
    args = [spec[k] for k in ("name", "harness", "account", "folder")]
    cleanup = after + args if after else None
    try:
        return _session_env(command.run(argv + args, env), command.csv(env.get("EXEC_GATE_PREPARE_ENV"))), cleanup
    except BaseException as e:          # it may have set up half of it
        if cleanup:
            try:
                command.run(cleanup, env)
            except ValueError as failed:
                raise ValueError("%s, and the clean-up failed too: %s" % (str(e) or type(e).__name__, failed)) from None
        raise


def _session_env(text, allowed):
    """The `env` map in the prepare command's answer. No value is ever named in an error."""
    try:
        out = json.loads(text)
    except (ValueError, RecursionError):
        out = None
    env = out.get("env") if isinstance(out, dict) else None
    if not isinstance(env, dict):
        raise ValueError("the prepare command printed no JSON object with an `env` map")
    bad = sorted(set(env) - set(allowed))
    if bad:
        raise ValueError("the prepare command set %r, which EXEC_GATE_PREPARE_ENV does not list" % bad[0])
    return env


def _deny(reason):
    return {"decision": "deny", "token": None, "reason": "eph-gate: DENIED by %s: %s" % (LABEL, reason)}


def judge(request, cfg):
    argv = cfg.get("argv")
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a for a in argv):
        return _deny("%s: no command configured, fail-closed" % request.get("tool"))
    env = {"PATH": "/usr/bin:/bin", "HOME": os.path.expanduser("~")}
    env.update({k: os.environ[k] for k in cfg.get("inherit_env") or () if os.environ.get(k)})
    try:
        r = subprocess.run(argv, input=json.dumps(request), env=env, cwd=request.get("cwd") or None,
                           capture_output=True, text=True, timeout=float(cfg.get("timeout") or 5.0))
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        return _deny("%s: the gate did not run (%s), fail-closed" % (request.get("tool"), type(e).__name__))
    if r.returncode != 0:
        return _deny("%s: gate exit %s (%s), fail-closed" % (
            request.get("tool"), r.returncode, (r.stderr or "").strip()[:_REASON_CAP]))
    try:
        out = json.loads(r.stdout)
    except ValueError:
        out = None
    if not isinstance(out, dict):
        return _deny("%s: the gate printed no JSON object, fail-closed" % request.get("tool"))
    reason = str(out.get("reason") or "")[:_REASON_CAP]
    if out.get("decision") == "allow":
        return {"decision": "allow", "token": None, "reason": "allowed by %s: %s" % (LABEL, reason)}
    return _deny(reason or "no decision, fail-closed")

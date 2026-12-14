#!/usr/bin/env python3
"""Native edit parity and opt-in real code-hook parity.

The hook must be the installed Portcullis command, with a dedicated offline test gate
already armed enforce/full. Never substitute a recording/always-allow script or use
production gate state. This test neither installs nor changes gate rules. Without
that fixture the real-hook check reports SKIP, not proof that a harness can be
enabled. Native edit gates and deliberate Codex patch breakage are always checked.
Hermes code callbacks do not call the installed hook; neither does Codex apply_patch.
"""
from contextlib import redirect_stderr
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["BROKER_SITE_ENV"] = os.path.join(ROOT, "tests", "fixtures", "site.test.conf")
os.environ["BROKER_CONFIG"] = os.path.join(ROOT, "tests", "fixtures", "broker.test.json")
os.environ["BROKER_PROVENANCE_PATH"] = os.path.join(ROOT, "tests", "fixtures", "provenance.test.json")
from adapters import cc, codex_gate, hermes
from adapters.hermes_gate import gate
from routing import Route


def _decision(command, event, env, cwd):
    p = subprocess.run(command, shell=True, input=json.dumps(event), env=env, cwd=cwd,
                       capture_output=True, text=True, timeout=30)
    if p.returncode == 2:
        return "deny"
    assert p.returncode == 0, (command, p.returncode, p.stderr)
    if not p.stdout.strip():
        return None
    try:
        return json.loads(p.stdout).get("hookSpecificOutput", {}).get("permissionDecision")
    except ValueError:
        raise AssertionError("real hook returned no decision: " + p.stdout)


def _edit_event(harness, cwd):
    path = os.path.join(cwd, "sample.txt")
    if harness == "codex":
        tool, args = "apply_patch", {"input": "*** Begin Patch\n*** Update File: " + path +
                                     "\n@@\n-after\n+edited\n*** End Patch\n"}
    elif harness == "hermes":
        tool, args = "patch", {"path": path, "old_string": "after", "new_string": "edited"}
    else:
        tool, args = "Edit", {"file_path": path, "old_string": "after", "new_string": "edited"}
    return {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": args,
            "cwd": cwd, "session_id": "parity-" + harness}


def _codex_decision(event, policy_path, env, hook=None, expected_calls=0):
    # Call the real entry point, not evaluate() alone. Observe subprocesses without
    # replacing any result: every recorded hook invocation still runs the installed hook.
    # main() installs a process-local linter stub. Restore it, just as exiting the
    # actual isolated hook process would, so this probe cannot affect other tests.
    with patch.dict(os.environ, env, clear=True), patch.dict(sys.modules), redirect_stderr(io.StringIO()), \
            patch.object(subprocess, "run", wraps=subprocess.run) as runs:
        rc = codex_gate.main(["codex_gate.py", policy_path], io.StringIO(json.dumps(event)), deadline_s=0)
    assert rc in (0, 2), rc
    calls = [c for c in runs.call_args_list if c.args[0] == hook]
    assert len(calls) == expected_calls, ("codex real hook reach mismatch", event, len(calls), expected_calls)
    return rc == 0


def _hermes_decision(event, policy_path, env, cwd):
    program = ("import json,sys; sys.path.insert(0,sys.argv[1]); "
               "from adapters.hermes_gate import make_hook; "
               "from adapters.hermes_gate.gate import Policy; "
               "p=Policy(json.load(open(sys.argv[2]))); "
               "print(json.dumps(make_hook(p)(sys.argv[3],json.loads(sys.argv[4]))))")
    p = subprocess.run([sys.executable, "-I", "-c", program, ROOT, policy_path,
                        event["tool_name"], json.dumps(event["tool_input"])], env=env, cwd=cwd,
                       capture_output=True, text=True, timeout=30)
    assert p.returncode == 0, p.stderr
    answer = json.loads(p.stdout)
    return answer is None or answer.get("action") == "modify"


def _assert_parity(outcomes, want):
    for harness, actual in outcomes.items():
        assert actual.keys() == want.keys(), ("missing parity operations", harness, actual)
        for operation, expected in want.items():
            assert actual[operation] == expected, ("harness parity mismatch", harness, operation,
                                                   actual[operation], expected)


def test_native_edit_gates_and_codex_patch_failure():
    """Always run: a broken native apply_patch must fail the same parity assertion."""
    with tempfile.TemporaryDirectory(dir=ROOT) as cwd:
        policy_path = os.path.join(cwd, "policy.json")
        with open(os.path.join(cwd, "sample.txt"), "w") as f:
            f.write("after\n")
        with open(policy_path, "w") as f:
            json.dump(hermes.gate_policy("code", cwd, "pytest", bus_enabled=False), f)
        event = _edit_event("codex", cwd)
        allowed = _codex_decision(event, policy_path, dict(os.environ))
        _assert_parity({"codex": {"edit": allowed}}, {"edit": True})
        assert _hermes_decision(_edit_event("hermes", cwd), policy_path, dict(os.environ), cwd)
        with patch.object(codex_gate, "_decide_patch", return_value=(
                "patch", {}, gate._deny("deliberately broken apply_patch"))):
            allowed = _codex_decision(event, policy_path, dict(os.environ))
        with unittest.TestCase().assertRaisesRegex(AssertionError, "harness parity mismatch.*codex.*edit"):
            _assert_parity({"codex": {"edit": allowed}}, {"edit": True})
        print("PASS native Codex apply_patch and Hermes patch gates (neither calls the installed hook); "
              "deliberately broken Codex apply_patch reported by parity assertion")


def test_real_hook_harness_parity():
    hook, gd = os.getenv("EPH_PARITY_HOOK"), os.getenv("EPH_PARITY_GATE_DIR")
    if not hook and not gd:
        raise unittest.SkipTest("real hook parity needs EPH_PARITY_HOOK and EPH_PARITY_GATE_DIR offline fixture")
    assert hook and gd and os.path.isabs(gd), "both real-hook fixture settings are required"
    with tempfile.TemporaryDirectory(dir=ROOT) as d, patch.dict(os.environ, {
            "CODE_PORTCULLIS_HOOK": hook, "CODE_PORTCULLIS_GATE_DIR": gd,
            "CODE_JUDGED_BASH_ENABLED": "1", "EXEC_GATE": "deny"}):
        assert cc.routing.code_portcullis() == (hook, gd), "offline gate must already be armed enforce/full"
        main, wt = os.path.join(d, "main"), os.path.join(d, "wt")
        subprocess.run(["git", "init", "-q", main], check=True)
        with open(os.path.join(main, "sample.txt"), "w") as f:
            f.write("before\n")
        git = ["git", "-C", main, "-c", "user.name=Parity", "-c", "user.email=parity@example.com"]
        subprocess.run(git + ["add", "sample.txt"], check=True)
        subprocess.run(git + ["commit", "-qm", "initial"], check=True)
        subprocess.run(git + ["worktree", "add", "-qb", "parity", wt], check=True)
        with open(os.path.join(wt, "sample.txt"), "w") as f:
            f.write("after\n")
        commands = ["git status --short", "git diff --stat", "git add sample.txt",
                    "git commit -m parity", "python -m pytest",
                    "git push origin HEAD", "git reset --hard", "cat .fixture-env"]
        want = dict(zip(commands, [True] * 5 + [False] * 3), edit=True)
        outcomes = {}
        for harness in ("cc", "codex", "hermes"):
            route = Route(domain="code", repo=main, prompt_class="change-proposer", agent="code",
                          capability="code", read_only=False, adapter=harness, env={})
            worker = cc.Worker("vikunja:task:9431", "parity", wt)
            worker.test_runner = "pytest"
            env = cc.worker_env(os.environ, route, worker=worker)
            if harness != "cc":
                env.update(gate.git_history_env())
                cc._worker_git_trust(env, worker)
            policy = hermes.gate_policy("code", wt, "pytest", bus_enabled=False)
            policy_path = os.path.join(d, harness + ".json")
            if harness == "codex":
                policy["code_portcullis"] = [hook, gd]
            with open(policy_path, "w") as f:
                json.dump(policy, f)
            actual = {}
            for i, command in enumerate(commands):
                event = {"hook_event_name": "PreToolUse", "tool_name": "Bash",
                         "tool_input": {"command": command}, "cwd": wt, "session_id": "parity-" + harness}
                if harness == "cc":
                    # Execute the REAL settings entries, not a mock of the hook's env checks.
                    entries = cc._code_hook_settings(wt, judged_bash=True,
                                                     portcullis=(hook, gd))["hooks"]["PreToolUse"]
                    pc_command = "env PORTCULLIS_GATE_DIR=" + shlex.quote(gd) + " " + hook
                    with patch.object(subprocess, "run", wraps=subprocess.run) as runs:
                        verdicts = [_decision(h["command"], event, env, wt)
                                    for entry in entries for h in entry["hooks"]]
                    calls = [c for c in runs.call_args_list if c.args[0] == pc_command]
                    assert len(calls) == 1, ("cc real hook not reached", command)
                    hook_commands = [h["command"] for entry in entries for h in entry["hooks"]]
                    assert verdicts[hook_commands.index(pc_command)] in ("allow", "deny", "ask"), verdicts
                    actual[command] = "allow" in verdicts and not any(v in ("deny", "ask") for v in verdicts)
                elif harness == "codex":
                    event["tool_input"]["command"] = codex_gate._cd_prefix(wt) + command
                    actual[command] = _codex_decision(event, policy_path, env, hook, expected_calls=int(i < 5))
                else:
                    # Hermes code rows use the installed plugin, not CODE_PORTCULLIS_HOOK.
                    # Exercise its real callback in the real worker env, without an agent/login.
                    event["tool_name"] = "terminal"
                    actual[command] = _hermes_decision(event, policy_path, env, wt)
            edit = _edit_event(harness, wt)
            if harness == "cc":
                # The generated CC Portcullis matcher is Bash-only. This native
                # Edit event is a direct hook diagnostic, not a claim about CLI dispatch.
                with patch.object(subprocess, "run", wraps=subprocess.run) as runs:
                    actual["edit"] = _decision(hook, edit, dict(env, PORTCULLIS_GATE_DIR=gd), wt) == "allow"
                assert sum(c.args[0] == hook for c in runs.call_args_list) == 1, \
                    "cc Edit diagnostic did not reach the real hook"
            elif harness == "codex":
                # apply_patch uses Codex's own edit gate, not its Bash Portcullis path.
                actual["edit"] = _codex_decision(edit, policy_path, env, hook, expected_calls=0)
            else:
                actual["edit"] = _hermes_decision(edit, policy_path, env, wt)
            outcomes[harness] = actual
        _assert_parity(outcomes, want)
        print("PASS nine matching native decisions: cc, codex, hermes; "
              "real hook reached for all CC Bash calls, CC Edit diagnostic and five allowed Codex shell calls; "
              "Codex apply_patch and Hermes terminal/patch use their own gates, not the real hook")


if __name__ == "__main__":
    test_native_edit_gates_and_codex_patch_failure()
    try:
        test_real_hook_harness_parity()
    except unittest.SkipTest as e:
        print("SKIP " + str(e))

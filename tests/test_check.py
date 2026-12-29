#!/usr/bin/env python3
"""The test gate itself: tools/check-skips.py, and that tools/check.sh and CI run every suite. Stdlib asserts only."""
import importlib.util
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOOL = os.path.join(ROOT, "tools", "check-skips.py")
_spec = importlib.util.spec_from_file_location("check_skips", TOOL)
check_skips = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_skips)


def _read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


def _gate(code, *options):
    return subprocess.run([sys.executable, TOOL, *options, sys.executable, "-c", code], capture_output=True, text=True)


def test_needed_skips_are_found_in_every_format():
    for line in (
            "test_bwrap_kernel_boundary_file (__main__.SandboxTests) ... skipped 'bubblewrap not installed'",
            "test_x (__main__.SandboxTests) ... skipped 'host disallows bubblewrap namespaces: denied'",
            'test_x (__main__.T) ... skipped "host disallows Unix socket binding: [Errno 1]"',
            "test_x (__main__.RealTmuxTests) ... skipped 'tmux not installed'",
            "skipped 'node unavailable; projection checked'",
            "  SKIP  dash_message_keys: node unavailable",
            "  SKIP  test_modhost.py: pytest unavailable",
            "SKIPPED [1] tests/test_modhost.py:9: node is required to execute the browser import retry regression",
            "SKIPPED [1] tests/test_modhost.py:9: sandbox blocks Unix socket creation/bind: denied",
            "setUpClass (test_viewer_ui.Pages) ... skipped 'Playwright unavailable; page checks not run'",
            "setUpClass (test_viewer_ui.Pages) ... skipped 'Chromium unavailable: no binary'",
            "  PASS  codex write masks SKIPPED (no bwrap)",
            "  PASS  codex relay real logger SKIPPED (no /usr/bin/logger installed)",
            "  PASS  real tmux session_state (skipped: no tmux)",
            "  PASS  sanitizer static invariants (node not installed - JS execution skipped)",
            "  PASS  Fleet unknown activity: static UI invariants (node absent; JS execution skipped)"):
        assert check_skips.needed_skip(line), line


def test_optional_skips_and_ordinary_lines_pass():
    for line in (
            "The page runs its node and socket code in Chromium ... skipped 'no codex binary'",
            "  SKIP  test_row: routing.ROW is not in this tree",
            "  PASS  codex offline probe SKIPPED (no codex binary on PATH; set CODEX_BIN)",
            "  PASS  YAML parity skipped (no PyYAML)",
            "  PASS  liveness: live tmux session -> skip respawn",
            "  PASS  every timeout -> ask (4B skipped when it is down); real socket/HTTP clients time out",
            "test_tmux_socket (__main__.T) ... ok"):
        assert not check_skips.needed_skip(line), line


def test_gate_streams_output_and_keeps_the_exit_status():
    r = _gate("print('  PASS  all good')")
    assert (r.returncode, r.stdout) == (0, "  PASS  all good\n"), r
    assert _gate("import sys; print('broken'); sys.exit(7)").returncode == 7
    assert _gate("import os; os.kill(os.getpid(), 9)").returncode == 1
    # stderr counts too: unittest reports there
    r = _gate("import sys; print(\"test_x ... skipped 'tmux not installed'\", file=sys.stderr)")
    assert r.returncode == 1 and "1 skipped here" in r.stdout, r
    assert subprocess.run([sys.executable, TOOL], capture_output=True).returncode == 2


def test_allowed_skips_pass_but_stay_listed():
    allow = ("--allow", "bubblewrap|bwrap")
    bwrap, tmux = "  PASS  codex write masks SKIPPED (no bwrap)", "test_x ... skipped 'tmux not installed'"
    r = _gate(f"print({bwrap!r})", *allow)
    assert r.returncode == 0 and "1 skipped here and allowed" in r.stdout, r
    assert r.stdout.endswith("\n  - " + bwrap.strip() + "\n") and "CI must run them" not in r.stdout, r
    assert _gate(f"print({bwrap!r})").returncode == 1
    # another tool still fails, on its own line or in the same skip, and each skip is under its own heading
    r = _gate(f"print({bwrap!r}); print({tmux!r})", *allow)
    allowed, refused = r.stdout.split("CI must run them:")
    assert r.returncode == 1 and "  - " + bwrap.strip() in allowed and refused == "\n  - " + tmux + "\n", r
    assert _gate("print('  SKIP  x: no bwrap and no tmux')", *allow).returncode == 1
    # the command's own failure still wins
    assert _gate(f"import sys; print({bwrap!r}); sys.exit(7)", *allow).returncode == 7
    for bad in (["--allow"], ["--allow", "bwrap"], ["--allow", "(", "true"]):
        assert subprocess.run([sys.executable, TOOL, *bad], capture_output=True).returncode == 2, bad


def test_check_sh_runs_every_suite():
    script = _read("tools", "check.sh")
    missing = [name for name in sorted(os.listdir(HERE)) if re.fullmatch(r"test_\w+\.py", name)
               and name != "test_codex_canary.py"             # spends a real model turn, opt-in by design
               and not name.startswith("test_viewer_")        # one discover pattern
               and not re.search(r"^[^#\n]*\b" + re.escape(name), script, re.M)]
    assert not missing, "not run by tools/check.sh: " + ", ".join(missing)
    assert "'test_viewer_*.py'" in script


PARTS = ["1/2", "2/2"]
STUB = """#!/bin/sh
# stands in for python3 and node: logs the call, runs nothing
echo "$(basename "$0") $*" >> "$STUB_LOG"
case "$*" in $STUB_FAIL) exit 7;; esac
"""


def _check_sh(*args, fail="no such command"):
    """Run the real tools/check.sh with python3 and node stubbed. Returns its exit status and the commands it ran."""
    with tempfile.TemporaryDirectory(prefix="check-sh-") as tmp:
        for name in ("python3", "node"):
            with open(os.path.join(tmp, name), "w", encoding="utf-8") as f:
                f.write(STUB)
            os.chmod(os.path.join(tmp, name), 0o755)
        log = os.path.join(tmp, "log")
        open(log, "w").close()
        env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"], TMPDIR=tmp, STUB_LOG=log, STUB_FAIL=fail)
        r = subprocess.run(["sh", os.path.join(ROOT, "tools", "check.sh"), *args], env=env, capture_output=True, text=True)
        with open(log, encoding="utf-8") as f:
            return r.returncode, f.read().splitlines()


def test_every_command_of_the_full_run_is_in_exactly_one_part():
    status, full = _check_sh()
    assert status == 0 and len(full) == len(set(full)), full
    split = []
    for part in PARTS:
        status, commands = _check_sh(part)
        assert status == 0 and commands, (part, status, commands)
        split += commands
    assert sorted(split) == sorted(full), (len(split), len(full), set(full) ^ set(split))
    # the stubs saw the real list, the conditional suites too
    for part in ("tests/test_broker.py", "tests/test_modhost.py", "test_viewer_*.py", "node --test"):
        assert any(part in ln for ln in full), part


def test_a_failing_suite_stops_its_shard():
    assert _check_sh(fail="tests/test_check.py")[0] == 7
    for fail in ("tests/test_check.py", "tests/test_broker.py", "*tests/test_modhost.py", "--test *"):
        assert 7 in (_check_sh("1/2", fail=fail)[0], _check_sh("2/2", fail=fail)[0]), fail


def test_an_unknown_argument_runs_nothing():
    unknown = [["3/2"], ["0/2"], ["1/3"], ["/"], [""], ["1"], ["all"], ["repo"], ["typo"], ["1/2", "2/2"]]
    if "export" not in PARTS:
        unknown.append(["export"])   # the public copy has no such part
    for args in unknown:
        assert _check_sh(*args) == (2, []), args


def test_unittest_suites_print_their_skip_reasons():
    """Without -v, unittest prints only a count, and check-skips.py cannot tell which tool was missing."""
    script = _read("tools", "check.sh")
    for name in sorted(os.listdir(HERE)):
        if not re.fullmatch(r"test_\w+\.py", name) or name in ("test_check.py", "test_modhost.py"):
            continue
        source = _read("tests", name)
        reasons = re.findall(r"skipTest\((.*)|skipUnless\((.*)", source)
        if "unittest.main()" not in source or not any(check_skips.NEEDED_RE.search("".join(r)) for r in reasons):
            continue
        name = "test_viewer_*.py" if name.startswith("test_viewer_") else name
        line = next(ln for ln in script.splitlines() if name in ln and not ln.startswith("#"))
        assert " -v" in line, line


def test_broker_suite_names_node_in_every_skip():
    source = _read("tests", "test_broker.py")
    blocks = re.findall(r"^    if not node:\n((?:        .*\n)+)", source, re.M)
    assert blocks
    for block in blocks:
        assert re.search(r"node (?:unavailable|absent|not installed)", block), block


def test_browser_suites_name_the_browser_in_every_skip():
    reasons = re.findall(r"SkipTest\((.*)\)", _read("tests", "viewer_support.py"))
    assert reasons
    for reason in reasons:
        assert check_skips.needed_skip("setUpClass (test_viewer_ui.Pages) ... skipped " + reason), reason


def test_ci_installs_the_tools_and_refuses_skips():
    if not os.path.exists(os.path.join(ROOT, ".gitlab-ci.yml")):
        raise unittest.SkipTest(".gitlab-ci.yml is not in this tree")
    job = _read(".gitlab-ci.yml").split("\ntest:\n", 1)[1].split("\npackage:\n", 1)[0]
    lines = [ln.strip() for ln in job.splitlines()]
    install = next(ln for ln in lines if "apt-get install" in ln)
    assert {"tmux", "nodejs"} <= set(install.split()), install
    # the runner refuses user namespaces, and an installed but refused bwrap fails tests instead of skipping them
    assert "bubblewrap" not in install and not any(ln.startswith("- bwrap ") for ln in lines), job
    assert any("pip install" in ln and "pytest==" in ln for ln in lines), job
    assert any("pip install" in ln and "playwright==" in ln for ln in lines), job
    assert any("playwright install --with-deps" in ln and ln.endswith(" chromium") for ln in lines), job
    gate = shlex.split(next(ln for ln in lines if "tools/check-skips.py" in ln))
    assert gate[:4] == ["-", "python3", "tools/check-skips.py", "--allow"], gate
    # every part of the gate, each in its own parallel job
    assert gate[5:] == ["sh", "tools/check.sh", "$PART"], gate
    matrix = next(ln for ln in lines if ln.startswith("- PART: ["))
    assert re.findall(r"[\w/]+", matrix.split("[", 1)[1]) == PARTS, matrix
    allow = re.compile(gate[4], re.I)
    for why in ("bubblewrap not installed", "no bwrap installed", "host disallows bubblewrap namespaces: denied"):
        assert not check_skips.needed_skip(f"  SKIP  x: {why}", allow), why
    for why in ("no tmux", "node unavailable", "pytest unavailable", "no /usr/bin/logger installed",
                "Playwright unavailable; page checks not run", "Chromium unavailable: no binary",
                "host disallows Unix socket binding: denied", "loopback sockets unavailable: denied"):
        assert check_skips.needed_skip(f"  SKIP  x: {why}", allow), why
    # without bwrap the real logger test skips over bwrap before it looks for the logger, so it is covered too
    probe = _read("tests", "test_codex_probe.py")
    assert 0 < probe.find("real logger SKIPPED (no bwrap installed)") < probe.find("real logger SKIPPED (no /usr/bin/logger")
    assert "allow_failure" not in job


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failures = 0
    for t in tests:
        try:
            t()
            print(f"  PASS  {t.__name__}")
        except unittest.SkipTest as e:
            print(f"  SKIP  {t.__name__}: {e}")
        except Exception as e:   # noqa: BLE001 - keep going, report all
            failures += 1
            print(f"  FAIL  {t.__name__}: {type(e).__name__}: {e}")
    sys.exit(1 if failures else 0)

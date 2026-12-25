#!/usr/bin/env python3
"""check-skips.py: run a test command and fail when it skipped a test over a missing host tool.

    python3 tools/check-skips.py sh tools/check.sh

The suites skip (and pass) where bubblewrap, tmux, Node, pytest, Playwright or its Chromium is missing or the host
refuses namespaces or sockets. That suits a laptop, but in CI it hides tests that never run. This streams the
command's output, keeps its exit status, and exits 1 when a skip names one of those. Skips over optional extras (an
agent CLI, PyYAML, files the public tree doesn't have) stay allowed.

    python3 tools/check-skips.py --allow 'bubblewrap|bwrap|namespaces?' sh tools/check.sh

--allow REGEX (before the command, any letter case) is for a host that cannot provide one of those tools. A matching
skip is listed at the end but does not fail the run, unless the rest of its text names another needed tool.
"""
import os
import re
import subprocess
import sys

# How the suites report a skip: a `SKIP name: why` line (also pytest -rs), `SKIPPED (why)`, `(skipped: why)`,
# unittest -v's `skipped 'why'`, and the "JS execution skipped" notes of test_broker.py.
SKIP_RE = re.compile(r"^\s*SKIP(?:PED)?\b.*|\bSKIPPED \(.*|\(skipped: .*|\bskipped ['\"].*"
                     r"|\([^()]*JS execution skipped\)")
NEEDED_RE = re.compile(r"\b(?:bubblewrap|bwrap|tmux|node|pytest|playwright|chromium|logger|namespaces?|sockets?)\b",
                       re.I)


def needed_skip(line, allow=None):
    """Whether this output line reports a skip over a tool or permission CI must have, `allow` matches aside."""
    m = SKIP_RE.search(line)
    # only the skip text counts: a test's name or docstring may mention a tool too
    text = m.group(0) if m else ""
    if allow:
        text = allow.sub(" ", text)   # what is left may still name a second tool
    return bool(NEEDED_RE.search(text))


def main(argv):
    allow = None
    if argv[:1] == ["--allow"] and len(argv) > 1:
        try:
            allow = re.compile(argv[1], re.I)
        except re.error as e:
            print(f"check-skips: bad --allow pattern: {e}", file=sys.stderr)
            return 2
        argv = argv[2:]
    if not argv or argv[0] == "--allow":
        print("usage: check-skips.py [--allow REGEX] COMMAND [ARG...]", file=sys.stderr)
        return 2
    # unbuffered, so stdout and stderr lines arrive whole and in order
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    found, allowed = [], []
    with subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          encoding="utf-8", errors="replace") as proc:
        for line in proc.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            if needed_skip(line):
                (found if needed_skip(line, allow) else allowed).append(line.strip())
    if allowed:
        print(f"\ncheck-skips: {len(allowed)} skipped here and allowed by --allow, so they did not run:")
        for line in allowed:
            print("  - " + line)
    if found:
        print(f"\ncheck-skips: {len(found)} skipped here, but CI must run them:")
        for line in found:
            print("  - " + line)
    if proc.returncode:
        return proc.returncode if proc.returncode > 0 else 1
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

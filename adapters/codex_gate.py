#!/usr/bin/env python3
"""eph-gate for the Codex CLI: the PreToolUse hook a codex worker runs every tool call through.

adapters/codex.py writes, per turn, a private CODEX_HOME with a hooks.json whose ONE PreToolUse entry (matcher "*")
runs this file as
    <broker python> -I <this file> <CODEX_HOME>/eph-gate-policy.json
with the Codex hook event (JSON) on stdin. The policy is the SAME per-turn eph-gate policy a hermes worker gets
(adapters/hermes.gate_policy, derived from cc.capability_tool_grant + cc._SECRET_FILE_GLOBS, never a copied list),
and every decision is adapters/hermes_gate/gate.py's. This file only translates Codex tool events onto it.

OUTPUT CONTRACT (Codex): a deny is exit 2 with the reason on stderr, the one blocking channel Codex honours whatever
the JSON shape. An allow is exit 0 with no output. This hook NEVER raises: any error is a deny (Codex fails OPEN on
a crashed hook). A hook that never starts, or a hooks file Codex skipped as untrusted, is outside this file: the
harness proves the hook is loaded, enabled and trusted (Codex's own hooks/list) and probes it before every turn.

TOOL MAPPING (anything else -> DENY, kind unmapped-tool):
    Bash /       the command MUST start with the exact literal `cd <abs worktree> || exit 1; ` (see WORKDIR
    exec_command BYPASS FIX below) and must contain no OTHER `cd` anywhere; a `workdir` / `cwd` argument is
                 NEVER honoured (denied outright, whatever it names - see below). Past that prefix, every segment
                 a READ command (READ_COMMANDS: cat head tail wc nl ls grep rg sed, bare names only, so a
                 worker-written ./cat never runs) -> the gate's Read/Grep/Glob rules: the capability must grant
                 the matching CC tool, every argument path stays inside read_root and off the secret floor, rg's
                 program-running options are denied and a grep/rg content search walks its trees like
                 search_files. This is how CC's Read/Grep/Glob tools map onto Codex, which reads through the
                 shell. Otherwise -> gate.decide("terminal") on the part AFTER the prefix (the CC Bash allow/deny
                 lists, the lexer ceiling, the general row's exec-gate judge, read-only capabilities hard-denied);
                 if that part does not even PARSE (H1 below), it is denied outright here instead
                 of reaching decide("terminal") at all - see WORKDIR BYPASS FIX below. `exec_command` is
                 the nested name a code_mode_only model's JS code uses (tools.exec_command(); the code-mode
                 gating fix); it is gated
                 identically to the classic `Bash` tool call, through the SAME function (_decide_exec), so a
                 code_mode_only model gets exactly the coverage a classic tool-calling one does. Either name is
                 ALSO hard-denied outright, in every capability, when the command (past the cd prefix) is a bare
                 stdin-reading interpreter (a shell or script interpreter given no script file / inline-code flag,
                 e.g. plain `bash` or `python3`): Codex never routes a later `write_stdin` to such a session
                 through PreToolUse (LOW-1 below), so the fix is to deny ever opening one, not to
                 try to gate write_stdin itself.
    apply_patch  every file the patch adds, updates, deletes or moves to -> gate.decide("write_file") (edits only
                 under acceptEdits, confined to the worker cwd, no .git, secret floor; general also asks the judge
                 per file, with the list of all files and the patch text as content). Headers are read as Codex
                 reads them (patch_paths); a line that only resembles one is refused. The same tool name under code mode, so already covered.
    update_plan / clockcurr_time (also clock__curr_time) allowed (no side effects).
    write_stdin  denied outright (see LOW-1 above: this hook may never even be asked, so the bare-interpreter
                 deny above is the real floor; denying the tool here too costs nothing and documents the intent).
    the probe    gate.PROBE_TOOL answers "eph-gate probe ok <nonce>" (as a deny), the harness's liveness proof.
A denial is appended to <policy dir>/eph-gate-denials.jsonl (hermes_gate.record_denial) and reported in the result.
NOT applied: the gate's modified_args (Codex `allow` without updatedInput is unsupported and fails open, so this
hook never answers allow; it stays silent). The checked paths are the ones Codex then uses (same-uid symlink-swap
race between check and use, as for hermes).

WORKDIR BYPASS FIX (HIGH, pre-existing on main whatever code_mode_host is): an offline real-binary probe report
    proved Codex 0.164.0 strips `workdir` (also `tty`,
    `shell`, `login`, `sandbox_permissions`) from the `tool_input` this hook sees - the event's `tool_input` is
    just `{"command": cmd}` - but still runs the command in that workdir; the event's top-level `cwd` is always
    the session cwd, never the real one. `exec_command({cmd:"cat hostname", workdir:"/etc"})` passed the gate and
    printed `/etc/hostname`: a RELATIVE path argument was checked against `policy.cwd` (the worktree) while the
    command actually ran somewhere else entirely, so the check proved nothing. Codex's own workdir/cwd fields
    cannot be trusted again (a call carrying either is denied outright, above), so confinement is enforced in the
    command TEXT itself: `_decide_exec` requires the literal prefix `cd <abs worktree> || exit 1; ` (exact
    string, built by `_cd_prefix`) before anything else, and denies any OTHER `cd` in the rest of the command.
    Whatever hidden directory Codex actually starts the shell in, an ABSOLUTE `cd` into the worktree moves it
    there before the rest of the command runs, and with no second `cd` available to leave again, every
    subsequent relative path really is relative to `policy.cwd`, exactly as `_decide_terminal` / `_read_segment`
    already assume. The worker is told the required literal prefix in its signed prompt
    (`worker_system_prompt`, below), appended by `adapters/codex.py` the same way `hermes.worker_system_prompt`
    appends `gate.PATCH_EDIT_RULE`.
    Portcullis gets the command without the prefix (`cwd` says the same): it can't resolve git's checkout after it.
    Its environment also drops the broker's own git history slots (_portcullis_env), for the same reason.
    H1: the prefix used to end `&& ` (a list AND-operator, not a
    statement terminator). bash parses `cd WT && A & B` as `(cd WT && A) &` followed by `B`: the backgrounded
    `(cd WT && A)` runs in a FORKED subshell, so its `cd` never touches the parent shell's directory at all, and
    `B` then runs in whatever hidden workdir Codex actually started the shell in - neither this hook nor the judge
    can see that, so the prefix proved nothing for `B`. Fix: end the prefix with `|| exit 1; ` (a statement
    terminator) instead, so the `cd` always runs - and completes - in the PARENT shell before any later `&`/`&&`/
    `;`/`|` is even parsed, whatever follows. Because `split_command` denies a bare `&` outright (Deny, "'&'
    (background...)"), a command using one never reaches the second-cd / bare-interpreter checks below as a
    parsed `segs` list either: `_decide_exec` denies outright the moment `split_command(rest)` raises, rather
    than silently treating an unparseable rest as `segs = []` and falling through to gate.decide("terminal")
    (which, for a judged capability, would ask the judge about the raw text alone) - the gate must not rely on a
    judge to catch a confinement break it cannot see, even when, as here, the fixed prefix already makes the
    break harmless; mechanical denial is the floor, the judge is not.
    N1 (general capability only - a judged capability has no mechanical floor under an
    unrecognised shape): the second-cd check used to require `cd` to be the segment's own argv[0], so `HOME=/etc
    cd`, `pushd`/`popd`, `builtin cd`, `command cd`, `eval cd`, `time cd`, `if cd /etc; then ...` (a compound-
    command keyword keeps its body in the SAME lexer segment) and `shopt -s autocd` all reached the judge instead
    of being denied mechanically (`_changes_dir`, below, strips any leading env-assignment/wrapper word first,
    stacked in any order, then checks cd/pushd/popd/autocd). A follow-up review round
    found the fix above still only covered a CLOSED list of wrapper words with no option-stripping, so `then cd`,
    `! cd`, `command -p cd`, `time -p cd` and `command` with a bare `--` before `cd` all still reached argv[1:] unrecognised - a closed
    list of prefix words will always miss one. `_changes_dir` now strips by CLASS instead of by name: the full
    bash reserved-word list (not just the ones a compound body can wear), every env-assignment word, and known
    wrapper/builtin words together with their OWN option words (and, where a wrapper takes an option argument or
    a mandatory positional before the real command, that argument too) - and treats a segment that cannot be
    reduced to a confident, unwrapped command word as a directory change too (fail-closed: unparseable denies,
    it never falls through to an allow).

CODE MODE RUNTIME (outside this file's reach): code_mode_host lets a code_mode_only model write JS that calls back
into `tools.*` instead of calling a tool directly; this hook sees and gates every one of those calls exactly like
a classic tool call (same event shape, same PreToolUse hook). What it CANNOT see or gate is the JS runtime itself -
whether the sandbox Codex runs that JS in has any ambient reach to the filesystem, network, processes or env
outside `tools.*`. That can only be checked against the real binary (tests/test_codex_canary.py); if it ever shows
such a reach, adapters/codex.py must go back to refusing code_mode_host, not trust this file to catch it.
"""
import collections, json, os, re, shlex, signal, socket, struct, subprocess, sys, threading, time, types, uuid

_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if _ROOT not in sys.path:                     # run as `python -I <file>`: the broker dir, never the worktree cwd
    sys.path.insert(0, _ROOT)

from adapters.hermes_gate import gate as _gate, record_denial  # noqa: E402
from adapters.hermes_gate.providers import portcullis03 as _portcullis03  # noqa: E402

READ_COMMANDS = {"cat": "Read", "head": "Read", "tail": "Read", "wc": "Read", "nl": "Read", "ls": "Glob",
                 "grep": "Grep", "rg": "Grep", "sed": "Read"}
CONTENT_SEARCH = ("grep", "rg")
# rg long options that run a program or decompress through one (`--pre`, `--pre-glob`, `--search-zip`,
# `--hostname-bin`); prefix-matched both ways like gate.GIT_DENY_LONG. Short `-z` (= --search-zip) too.
RG_DENY_LONG = ("pre", "pre-glob", "search-zip", "hostname-bin")
RG_DENY_SHORT = set("z")
# Codex fails OPEN on a hook that outlives its entry's timeout (adapters/codex.HOOK_TIMEOUT_S, test-pinned equal),
# so the hook denies itself DEADLINE_S into the call, before Codex would give up on it.
HOOK_TIMEOUT_S = 30
DEADLINE_S = HOOK_TIMEOUT_S - 5
# Every limit around one decision, outermost first: Codex's own for the hook entry, the hook's alarm, its wait for the
# broker-side relay, and the Portcullis process. A Portcullis 0.3 server may take 27.5 s, so all are longer there.
Timeouts = collections.namedtuple("Timeouts", "hook deadline relay portcullis")
_TIMEOUTS = Timeouts(HOOK_TIMEOUT_S, DEADLINE_S, DEADLINE_S - 1, DEADLINE_S - 1)
_TIMEOUTS_03 = Timeouts(*(_portcullis03.TIMEOUT_S + extra for extra in (15, 10, 5, 0)))


def timeouts(code_portcullis=None, judge=None):
    """The limits for one turn, from its policy. 0.3 is a code hook with no gate dir (routing.code_portcullis) or, on
    a general turn, the portcullis03 exec gate."""
    v03 = (code_portcullis and code_portcullis[1] is None) or (judge or {}).get("provider") == _portcullis03.NAME
    return _TIMEOUTS_03 if v03 else _TIMEOUTS


# `Bash` is the classic tool-calling shape; `exec_command` is the nested name a code_mode_only model's JS uses
# (tools.exec_command(), the code-mode gating fix). Both are gated by _decide_exec, so EXEC_KEYS covers both
# shapes' argument names (command/cmd, workdir/cwd); EXEC_KEYS was named BASH_KEYS before the code-mode gating
# fix. workdir/cwd stay recognised names (so a call carrying one gets _decide_exec's specific "never honoured"
# denial, not a generic "unexpected argument") but are never acted on since the workdir-bypass fix (see WORKDIR
# BYPASS FIX in the module docstring).
EXEC_TOOL_NAMES = frozenset({"Bash", "exec_command"})
EXEC_KEYS = frozenset({"command", "cmd", "workdir", "cwd", "timeout_ms", "timeout", "description", "justification"})
ESCALATION_KEYS = ("with_escalated_permissions", "sandbox_permissions")
ALLOWED_TOOLS = frozenset({"update_plan", "clockcurr_time", "clock__curr_time"})
# write_stdin feeds a running exec session; Codex never routes it through PreToolUse (LOW-1 below), so denying
# it here is belt only - the real floor is adapters/codex.codex_config's
# `unified_exec_tty = false` (the workdir-bypass fix), which makes every exec session's stdin closed; _is_interactive_bare below
# is a second, even older belt, never relied on alone.
DENIED_TOOLS = frozenset({"write_stdin"})
# Shells and script interpreters that drop into an interactive REPL reading stdin when given no script file and
# no inline-code flag. A script/file operand or inline code runs once and exits - fully gated like any other
# command - so only the truly BARE form (nothing but flags, or nothing at all) is denied here.
INTERACTIVE_PROGS = frozenset({"bash", "sh", "dash", "ksh", "mksh", "zsh", "csh", "tcsh", "fish",
                               "python", "python2", "python3", "node", "nodejs", "irb", "ruby", "perl", "php",
                               "lua"})
INLINE_CODE_FLAGS = frozenset({"-c", "-e", "-r", "--command", "--eval"})
# apply_patch file headers, matched on a line trimmed the way Codex trims it. Codex is written in Rust, whose trim()
# keeps \x1c-\x1f; Python's strip() would drop them and so check another path than the one Codex writes.
_CODEX_SPACE = "".join(c for c in map(chr, range(0x3001)) if c.isspace() and not "\x1c" <= c <= "\x1f")
_PATCH_HEADER = re.compile(r"\*\*\* (?:(?:Add|Update|Delete) File|Move to): (\S.*)")
# Anything close to a header that is not exactly one (spacing, case, no path): refused, never guessed at.
_PATCH_HEADER_LIKE = re.compile(r"\*\*\*\s*(?:(?:add|update|delete)\s+file|move\s+(?:file\s+)?to)\s*:", re.I)
# N1 (fail-closed rewrite): the second-cd check used to strip a CLOSED list of specific
# wrapper words (builtin/command/eval/time/if/elif/else/while/until/do) before looking for cd/pushd/popd. Any
# word outside that exact list - a reserved word the list happened to omit (`then`, `fi`, `for`, `in`, `case`,
# `esac`, `select`, `function`, `coproc`, `!`), or an option word glued to a wrapper the list DID cover
# (`command -p cd`, `command` with a bare `--` then `cd`, `time -p cd`) - walked straight past the strip loop
# and reached argv[0] of the REMAINING words unrecognised, exactly like the pre-N1 bug it was meant to close. A closed
# list of prefix words will always miss one; the fix below strips by CLASS instead: every
# bash reserved word, every env-assignment word, and every known wrapper/builtin word together with ITS OWN
# option words (and, where a wrapper takes a separate option argument or a mandatory positional before the real
# command - `timeout N cmd` - that argument too), repeating until nothing more strips. If the walk cannot reduce
# a segment down to a confident, unwrapped command word (nothing left, only flags left, or an arg-taking
# wrapper carries an option this function does not know how many words it consumes), the segment is treated as
# a directory change too: UNPARSEABLE MUST DENY, NEVER ALLOW - the gate has no way to tell such a segment apart
# from one that really does end in `cd`.
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# The full bash reserved-word list (POSIX grammar keywords) plus `!` (pipeline negation): none of these is ever
# itself a command, and bash's own grammar keeps whatever follows one in the SAME logical statement - which,
# since split_command only splits on `; \n && || |` and knows nothing of shell grammar, usually means the SAME
# lexer segment too (e.g. "then cd /etc", "do cd /etc", "fi cd /etc" with no separator between the keyword and
# the next command, "! cd /etc").
_BASH_RESERVED_WORDS = frozenset({
    "if", "then", "elif", "else", "fi", "do", "done", "while", "until", "for", "in",
    "case", "esac", "select", "function", "time", "coproc", "!",
})
# Wrapper/builtin words whose OWN options are flag-only (no option ever consumes a separate argument word), so
# any number of their "-"-prefixed option words (including the bare "--" end-of-options marker) can be stripped
# blindly: `command -p cd`, `command` with a bare `--` then `cd`, `time -p cd`, `builtin cd`, `eval cd`.
_CD_WRAPPER_FLAG_ONLY = frozenset({"builtin", "command", "eval", "time"})
# Wrapper/external commands whose options MAY consume a separate argument word (env -u NAME, nice -n ADJ,
# timeout -s SIG, stdbuf -oMODE, sudo -u USER, exec -a NAME, ...). This function does not model each one's
# exact getopt shape (a wrong guess there would be a silent miss, not a safe denial) - a confident reduction
# needs the wrapper to carry NO option words at all. `timeout` additionally takes one mandatory POSITIONAL
# (the duration) before the real command even with no options, which is not an option word and must still be
# consumed - `timeout 5 cd /etc` must deny exactly like `timeout -s TERM 5 cd /etc` (the latter is denied for
# carrying an option this function does not try to parse, per the rule above).
_CD_WRAPPER_ARG_TAKING = frozenset({"exec", "nohup", "env", "nice", "timeout", "stdbuf", "sudo"})
# Process-launcher words that, like _CD_WRAPPER_ARG_TAKING, routinely exec a trailing word as the real command -
# but whose own option grammar is NOT modelled here (unlike that set, carrying no option word is not enough to
# call them confidently reduced: ionice/chrt/taskset/setsid/xargs all take positionals or option-arguments this
# function does not try to parse). Rather than guess and risk a silent miss, any of these is cheaply fail-closed
# instead: a bare cd/pushd/popd token ANYWHERE later in the same simple command denies outright, whatever else
# surrounds it.
_CD_WRAPPER_UNKNOWN_SHAPE = frozenset({"setsid", "xargs", "ionice", "chrt", "taskset"})
# Commands that change the shell's working directory outright - `cd` reached via the stripping loop below, or
# one of these two (pushd/popd are never "wrapped": they ARE the directory-changing command, argv[0] itself).
_CD_COMMANDS = frozenset({"cd", "pushd", "popd"})


def _changes_dir(argv):
    """True if this ONE lexer segment changes the shell's working directory - `cd`/`pushd`/`popd` (plain,
    env-prefixed, reserved-word/wrapper-prefixed in any stacked combination, or via `shopt -s autocd`) - OR the
    segment cannot be reduced to a confident, unwrapped command word at all (fail-closed: an unrecognised or
    ambiguous prefix shape is treated as a directory change, never silently let through as one that is not)."""
    words = list(argv)
    while words:
        w = words[0]
        if _ENV_ASSIGN_RE.match(w):
            words.pop(0)
            continue
        base = os.path.basename(w)
        if base in _BASH_RESERVED_WORDS:
            words.pop(0)
            continue
        if base in _CD_WRAPPER_FLAG_ONLY:
            words.pop(0)
            while words and words[0].startswith("-"):
                words.pop(0)
            continue
        if base in _CD_WRAPPER_ARG_TAKING:
            words.pop(0)
            if words and words[0].startswith("-"):
                return True        # an option on an arg-taking wrapper: not confidently reducible - deny
            if base == "timeout":
                if not words:
                    return True    # "timeout" with nothing after it at all: unreducible - deny
                words.pop(0)       # the mandatory DURATION positional - never itself the command
            continue
        if base in _CD_WRAPPER_UNKNOWN_SHAPE:
            return any(os.path.basename(a) in _CD_COMMANDS for a in words[1:])
        break
    if not words or words[0].startswith("-"):
        return True                # stripped down to nothing, or only flags remain: unreducible - deny
    prog = os.path.basename(words[0])
    if prog in _CD_COMMANDS:
        return True
    return prog == "shopt" and "autocd" in words[1:]


def _is_interactive_bare(argv):
    """True if argv starts an INTERACTIVE_PROGS interpreter with no inline-code flag and no non-flag (script /
    file / '-') operand: it would sit reading stdin as an open-ended session rather than running once and
    exiting - exactly what a later write_stdin could then feed un-gated (LOW-1). BELT ONLY since the workdir-bypass
    fix: the real
    floor against a live write_stdin session is adapters/codex.codex_config's `unified_exec_tty = false`, which
    Codex itself enforces (every exec_command session gets closed stdin, tty:true is rejected outright) - this
    heuristic is kept as defence in depth, never relied on alone."""
    if not argv or os.path.basename(argv[0]) not in INTERACTIVE_PROGS:
        return False
    for a in argv[1:]:
        if a in INLINE_CODE_FLAGS or not a.startswith("-"):
            return False
    return True


def _cd_prefix(cwd):
    """The EXACT literal every Bash / exec_command command must start with (the workdir-bypass fix, HIGH): see
    the module docstring's WORKDIR BYPASS FIX section. `cwd` is always policy.cwd (the worktree, absolute,
    already realpath'd by Policy._abs).

    Ends with `|| exit 1; ` (a statement terminator), NOT `&& ` (H1 above): `cd WT && A & B`
    backgrounds `(cd WT && A)` into a forked subshell, so the `cd` never reaches the parent shell and `B` then
    runs in whatever hidden workdir Codex actually started the shell in. `cd WT || exit 1; ...` always runs the
    `cd` to completion in the PARENT shell first, whatever list/background operator follows it."""
    return "cd %s || exit 1; " % shlex.quote(cwd)


CD_PREFIX_RULE = (
    "\n\n## eph-gate command rule (codex harness, workdir-bypass fix)\n"
    "Codex hides `workdir` (and `tty`, `shell`, `login`, `sandbox_permissions`) from what this gate sees on every "
    "`Bash` / `exec_command` call, but still honours them when it actually runs the command - so the gate can "
    "never trust its own idea of where a command executes from a `workdir` argument alone. Every `Bash` / "
    "`exec_command` call you make MUST therefore start with exactly:\n"
    "    {prefix}\n"
    "immediately followed by the rest of the command on the same line, and must not contain any OTHER `cd` "
    "anywhere in it. A call missing this exact prefix, or containing a second `cd`, is denied; a `workdir` / "
    "`cwd` argument is denied outright, whatever it names.\n")


# probe report section 5(b): the nested `tools.*` surface codex_config() is expected to expose, given
# code_mode_host = true, unified_exec_tty = false, goals = false, sleep_tool = false and the rest of
# DISABLED_FEATURES (verified under --strict-config against the real binary, probe report "Recommended adapter
# changes" / runs/rec). tests/test_codex_probe.py asserts the REAL binary's nested `tools` object never exceeds
# this set - a Codex upgrade that adds a new nested tool must be triaged (mapped here, or added to DENIED_TOOLS /
# left to the unmapped-tool default-deny) before any codex row, not discovered live by a worker.
EXPECTED_NESTED_TOOLS = frozenset({"apply_patch", "clock__curr_time", "exec_command",
                                   "list_mcp_resource_templates", "list_mcp_resources", "read_mcp_resource",
                                   "write_stdin", "message_user__request_user_input"})


def worker_system_prompt(system_prompt, capability, cwd):
    """The signed prompt a codex worker gets: CD_PREFIX_RULE appended, naming the EXACT prefix _decide_exec will
    require, the same pattern as hermes.worker_system_prompt appending gate.PATCH_EDIT_RULE. Called by
    adapters/codex.py before writing the private home's instructions file.

    M1: EVERY capability gets this, mr-review included. gate.READ_ONLY_CAPABILITIES
    (write_file / patch / terminal hard-denied) does NOT mean "no Bash" here: Codex reads through the shell, and
    a read command (cat/head/.../rg, see READ_COMMANDS) past the required cd prefix is gated via Read/Grep/Glob,
    never via gate.decide("terminal") - so mr-review's reads need the prefix just like any other capability's.
    Leaving the prompt unchanged for it (the old behaviour) meant its first shell read was always denied for a
    missing prefix it was never told about."""
    return system_prompt + CD_PREFIX_RULE.format(prefix=_cd_prefix(cwd))


def _allow():
    return _gate.Verdict(True, "allowed")


def _rg_hard(argv):
    for a in argv[1:]:
        if a == "--":
            break
        if a.startswith("--"):
            name = a[2:].split("=", 1)[0]
            if name and any(d.startswith(name) or name.startswith(d) for d in RG_DENY_LONG):
                return "rg option %r runs a program" % a
        elif a.startswith("-") and len(a) > 1 and set(a[1:]) & RG_DENY_SHORT:
            return "rg option -z in %r (decompresses through a program)" % a
    return None


def _search_paths(argv):
    """(Literal paths, -f files, follows symlinks, rg globs, glob argv indexes); None keeps the old floor.

    Only model known option arities: guessing that an unknown option is flag-only could mistake its value
    for a path and miss an implicit cwd search. Unmodelled options deliberately keep the old floor.
    Collect positionals before dropping the default pattern: -e/-f may occur AFTER a path operand.
    """
    prog = argv[0]
    value_short = "ABCefm" + ("EjMrtTg" if prog == "rg" else "")
    flag_short = "FivwxcslLqnbHhIoa" + ("NFPUSu0" if prog == "rg" else "EGPZzUrR")
    value_long = {"after-context", "before-context", "context", "max-count", "regexp", "file"}
    flag_long = {"line-number", "ignore-case", "word-regexp", "line-regexp", "fixed-strings",
                 "invert-match", "only-matching", "count", "files-with-matches", "files-without-match",
                 "quiet", "no-messages", "with-filename", "no-filename", "text"}
    if prog == "grep":
        flag_long.update(("recursive", "dereference-recursive"))
    else:
        flag_long.add("follow")
        value_long.add("glob")
    paths, pattern_files, pattern_given, end, followlinks = [], [], False, False, False
    globs, glob_indexes = [], set()
    i = 1
    while i < len(argv):
        a = argv[i]
        if not end and a == "--":
            end = True
        elif not end and a.startswith("--"):
            name, eq, value = a[2:].partition("=")
            if prog == "rg" and name == "files" and not eq:
                pattern_given = True        # file listing has no pattern operand
            elif name in value_long:
                option_index = i
                pattern_given |= name in ("regexp", "file")
                if not eq:
                    i += 1
                    if i >= len(argv):
                        return None
                    value = argv[i]
                if name == "file":
                    pattern_files.append(value)
                elif name == "glob":
                    globs.append(value)
                    glob_indexes.update((option_index, i))
            elif name not in flag_long or eq:
                return None
            elif name == ("follow" if prog == "rg" else "dereference-recursive"):
                followlinks = True
        elif not end and a.startswith("-") and a != "-":
            for k, ch in enumerate(a[1:], 1):
                if ch in value_short:
                    option_index = i
                    pattern_given |= ch in "ef"
                    value = a[k + 1:]
                    if k == len(a) - 1:
                        i += 1
                        if i >= len(argv):
                            return None
                        value = argv[i]
                    if ch == "f":
                        pattern_files.append(value)
                    elif ch == "g":
                        globs.append(value)
                        glob_indexes.update((option_index, i))
                    break                  # the rest of this cluster is the option's value
                if ch not in flag_short:
                    return None
                if ch == ("L" if prog == "rg" else "R"):
                    followlinks = True
        else:
            paths.append(a)
        i += 1
    paths = paths if pattern_given else paths[1:]
    if any(set(p) & set("*?[]{}") for p in paths):
        return None
    return paths, pattern_files, followlinks, globs, glob_indexes


def _read_segment(policy, argv, cwd):
    """None if this one segment is an allowed read, else a reason."""
    prog = argv[0]
    need = READ_COMMANDS[prog]
    if not (policy.tool_allowed("Read") and policy.tool_allowed(need)):
        return "%s: %s is not granted for this capability" % (prog, need)
    if prog == "rg":
        why = _rg_hard(argv)
        if why:
            return why
    skip = set()
    operands = _search_paths(argv) if prog in CONTENT_SEARCH else None
    if operands is not None:
        skip.update(operands[4])       # parsed rg filters name no files, including negative globs
    if prog == "sed":
        why = _gate._sed_hard(argv)
        if why:
            return why
        skip = {1, 2}
    why = _gate._check_args_paths(policy, argv, cwd, skip)
    if why:
        return why
    if prog in CONTENT_SEARCH:
        globs = None
        if operands is None:                   # unmodelled / tree-scoped options: preserve the old floor
            paths = [cwd] + [a for a in argv[1:] if not a.startswith("-")]
            followlinks = True                 # unknown options may enable symlink traversal too
        else:
            paths, pattern_files, followlinks, globs, _ = operands
            for path in pattern_files:         # -f reads a file, even attached inside a short-option cluster
                _, why = _gate._check_read_path(policy, path, cwd)
                if why:
                    return why
        for path in paths or [cwd]:            # no explicit target: rg/recursive grep may search cwd
            r, why = _gate._check_read_path(policy, path, cwd)
            if why:
                return why
            if os.path.isdir(r):
                # Vet reachable files: rg -L/--follow and grep -R /
                # --dereference-recursive can read descendants behind in-worktree directory symlinks.
                why = _gate._walk_clean(policy, r, followlinks=followlinks, globs=globs)
                if why:
                    return why
    return None


def _decide_exec(tool, policy, ti):
    """-> (hermes tool name, args, Verdict). Shared by Codex's classic `Bash` tool call and the code_mode_only
    `exec_command` call (tools.exec_command() from the sandboxed JS, the code-mode gating fix): same rules either
    way.

    The workdir-bypass fix (HIGH): a `workdir` / `cwd` argument is never honoured (Codex strips it from what this
    hook sees but still honours it when it actually runs the command - see the module docstring's WORKDIR BYPASS
    FIX section), so it is denied outright here instead. Confinement is enforced in the command TEXT: the command
    must start with the exact literal `_cd_prefix(policy.cwd)` and contain no other `cd`, which forces the real
    execution into the worktree whatever hidden workdir Codex actually started the shell in, before anything
    past that prefix is evaluated against policy.cwd exactly as _read_segment / gate.decide("terminal") assume.

    H1: when the part AFTER the prefix does not even parse, this denies outright rather
    than treating it as an empty segment list - an unparseable rest (e.g. a bare `&`) must never silently skip
    the second-cd / bare-interpreter checks below, nor fall through to gate.decide("terminal") where a judged
    capability would have only the raw text, with no mechanical floor under it, to go on."""
    extra = set(ti) - EXEC_KEYS
    if any(ti.get(k) for k in ESCALATION_KEYS):
        return "terminal", ti, _gate._deny("%s: sandbox escalation is not allowed" % tool)
    if extra:
        return "terminal", ti, _gate._deny("%s: unexpected argument(s) %s" % (tool, sorted(extra)))
    if ti.get("workdir") or ti.get("cwd"):
        return "terminal", ti, _gate._deny(
            "%s: a workdir/cwd argument is never honoured (workdir-bypass fix: Codex hides the real "
            "workdir from this hook but still honours it) - the command itself must carry the required cd "
            "prefix instead" % tool)
    cmd = ti.get("command", ti.get("cmd"))
    if isinstance(cmd, list) and cmd and all(isinstance(w, str) for w in cmd):
        cmd = " ".join(shlex.quote(w) for w in cmd)          # an argv list: the lexer splits it back to the same words
    if not isinstance(cmd, str) or not cmd.strip():
        return "terminal", {"command": cmd}, _gate._deny("%s: empty or malformed command" % tool)
    args = {"command": cmd}
    prefix = _cd_prefix(policy.cwd)
    if not cmd.startswith(prefix):
        return "terminal", args, _gate._deny(
            "%s: command must start with exactly %r (workdir-bypass fix: Codex hides the real workdir "
            "from this hook but still honours it, so the command itself must force its own cwd into the "
            "worktree) - this one starts %r" % (tool, prefix, cmd[:len(prefix) + 40]))
    rest = cmd[len(prefix):]
    if not rest.strip():
        return "terminal", args, _gate._deny("%s: nothing after the required cd prefix" % tool)
    try:
        segs = _gate.split_command(rest)
    except _gate.Deny as e:
        # H1: deny outright - do NOT treat an unparseable rest as an empty segment list and fall through. That
        # would skip the second-cd and bare-interpreter checks below vacuously, and (for a judged capability)
        # hand the judge the raw text alone with no mechanical floor under it - exactly the bare-`&` shape that
        # escapes the cd prefix.
        return "terminal", args, _gate._deny(
            "%s: the command after the required cd prefix does not parse (%s) - denied outright (H1: an "
            "unparseable rest must not skip the second-cd / bare-interpreter checks)" % (tool, e))
    if any(argv and _changes_dir(argv) for argv in segs):
        return "terminal", args, _gate._deny(
            "%s: a second directory change (cd/pushd/popd - plain, env-prefixed, builtin/command/eval/time-"
            "wrapped, a compound-command body, or shopt -s autocd) is not allowed - the gate cannot see where "
            "it would then leave the command (workdir-bypass fix, N1)" % tool)
    bare = next((argv for argv in segs if _is_interactive_bare(argv)), None)
    if bare:                                  # LOW-1 belt: the real floor is unified_exec_tty=false (codex_config)
        return "terminal", args, _gate._deny(
            "%s: segment %r starts an interactive stdin-reading interpreter with no script / inline code - a "
            "later write_stdin would never reach PreToolUse (fail-closed)" % (tool, " ".join(bare)[:200]))
    if segs and all(argv and argv[0] in READ_COMMANDS for argv in segs):
        cwd = policy.cwd
        for argv in segs:
            why = _read_segment(policy, argv, cwd)
            if why:
                return "terminal", args, _gate._deny("%s: segment %r: %s" % (tool, " ".join(argv)[:200], why))
        return "terminal", args, _allow()
    return "terminal", args, _gate.decide("terminal", {"command": rest}, policy)


def patch_paths(text):
    """Every path a Codex apply_patch text adds, updates, deletes or moves to, in order (deduplicated).

    Lines end at a newline only and are trimmed before the match, as in Codex, so an indented header counts. Whether
    Codex reads an indented one as a header or as hunk context depends on where it stands; here it is always a header.
    Raises gate.Deny on a line that only resembles a header."""
    out = []
    for line in (text or "").split("\n"):
        line = line.strip(_CODEX_SPACE)
        m = _PATCH_HEADER.fullmatch(line)
        if m:
            if m.group(1) not in out:
                out.append(m.group(1))
        elif _PATCH_HEADER_LIKE.match(line.strip()):
            raise _gate.Deny("line %r looks like a file header but is not one Codex defines" % line[:200])
    return out


def _patch_text(ti):
    for k in ("input", "patch", "command"):
        v = ti.get(k)
        if isinstance(v, str) and v.strip():
            return v
        if isinstance(v, list):
            hits = [w for w in v if isinstance(w, str) and "*** Begin Patch" in w]
            if len(hits) == 1:
                return hits[0]
    return None


def _decide_patch(policy, ti):
    text = _patch_text(ti)
    try:
        paths = patch_paths(text)
    except _gate.Deny as e:
        return "patch", ti, _gate._deny("apply_patch: %s (fail-closed)" % e)
    if not paths:
        return "patch", ti, _gate._deny("apply_patch: no file headers found in the patch (fail-closed)")
    # The judge is asked once per file. Each question names the whole set, so no answer rests on one path alone.
    content = text if len(paths) == 1 else "Files in this patch:\n%s\n\n%s" % ("\n".join("- " + p for p in paths), text)
    for p in paths:
        v = _gate.decide("write_file", {"path": p, "content": content}, policy)
        if not v.allowed:
            return "patch", {"path": p}, v
    return "patch", {"paths": paths}, _allow()


def evaluate(event, policy):
    """One Codex PreToolUse event -> (hermes tool name, args, Verdict). Never raises."""
    try:
        if policy is None:
            return "?", {}, _gate._deny("no policy loaded - fail-closed")
        if not isinstance(event, dict):
            return "?", {}, _gate._deny("malformed hook event - fail-closed")
        tool = event.get("tool_name")
        ti = event.get("tool_input") if isinstance(event.get("tool_input"), dict) else {}
        if not isinstance(tool, str) or not tool:
            return "?", ti, _gate._deny("hook event has no tool_name - fail-closed")
        if tool == _gate.PROBE_TOOL:
            return tool, ti, _gate.decide(tool, ti, policy)
        if tool in EXEC_TOOL_NAMES:
            name, args, verdict = _decide_exec(tool, policy, ti)
            if verdict.allowed and policy.code_portcullis:
                verdict = _code_portcullis(policy, args, event.get("session_id"))
            return name, args, verdict
        if tool == "apply_patch":
            return _decide_patch(policy, ti)
        if tool in ALLOWED_TOOLS:
            return tool, ti, _allow()
        if tool in DENIED_TOOLS:
            return tool, ti, _gate._deny(
                "%s: denied outright (LOW-1: a running exec session's write_stdin never reaches PreToolUse; "
                "Bash/exec_command refuse to ever start a bare interactive session, so there is nothing live "
                "to feed)" % tool)
        return tool, ti, _gate._deny("unmapped-tool: %s (no eph-gate mapping for this Codex tool; default deny)"
                                     % tool, kind="unmapped-tool")
    except Exception as e:                                    # noqa: BLE001 - fail closed
        return "?", {}, _gate._deny("internal codex gate error (%s) - fail-closed" % type(e).__name__)


def _portcullis_env(environ):
    """`environ` without the broker's own git history hardening (gate.git_history_env, which adapters/codex.py puts
    on the codex process, so on this hook too). Portcullis does not know those slots, so it treats the whole inherited
    git config as unknown and asks about every git command. None of them can point git at another repository.

    Only the exact pinned pairs in their pinned positions, beside an EMPTY GIT_CONFIG_PARAMETERS, are removed; later
    slots (safe.directory) move down. Anything else - another value, a gap, a non-empty PARAMETERS, GIT_DIR,
    GIT_CONFIG_GLOBAL - is handed over as it is, for Portcullis to judge."""
    env = dict(environ)
    pinned = _gate._GIT_HISTORY_CONFIG
    count = env.get("GIT_CONFIG_COUNT", "")
    if env.get("GIT_CONFIG_PARAMETERS") != "" or not re.fullmatch(r"[0-9]{1,4}", count):
        return env
    names = [("GIT_CONFIG_KEY_%d" % i, "GIT_CONFIG_VALUE_%d" % i) for i in range(int(count))]
    present = {k for k in env if k.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_"))}
    if present != {n for pair in names for n in pair}:
        return env
    slots = [(env[k], env[v]) for k, v in names]
    if slots[:len(pinned)] != pinned:
        return env
    for name in present | {"GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT"}:
        del env[name]
    rest = slots[len(pinned):]
    for i, (key, value) in enumerate(rest):
        env["GIT_CONFIG_KEY_%d" % i], env["GIT_CONFIG_VALUE_%d" % i] = key, value
    if rest:
        env["GIT_CONFIG_COUNT"] = str(len(rest))
    return env


_RELAY_MAX = 256 * 1024


def _relay_read(conn):
    data = bytearray()
    while True:
        chunk = conn.recv(min(65536, _RELAY_MAX + 1 - len(data)))
        if not chunk:
            return json.loads(data)
        data.extend(chunk)
        if len(data) > _RELAY_MAX:
            raise ValueError("oversized Portcullis relay message")


class PortcullisRelay:
    """Run only the configured decision hook broker-side, never a requested shell command.

    The worker boundary has a read-only root and hides the journal. Running the hook there prevents it from
    recording decisions. An abstract Unix socket crosses that mount boundary without restoring any hidden path.
    The caller supplies only tool input and a session id, never the hook, cwd, environment or gate directory.
    """
    def __init__(self, policy, env):
        self.policy = _gate.Policy(dict(policy))
        self.env = dict(env)
        self.address = "eph-code-" + uuid.uuid4().hex
        self._stop = threading.Event()
        self._thread = None
        self._socket = None

    def start(self):
        self._socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._socket.bind("\0" + self.address)
        self._socket.listen(4)
        self._socket.settimeout(0.1)
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._socket.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with conn:
                try:
                    _, uid, _ = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                    if uid != os.getuid():
                        continue
                    conn.settimeout(1)
                    req = _relay_read(conn)
                    args, session = req["args"], req.get("session_id")
                    if not isinstance(args, dict) or not (session is None or isinstance(session, str)):
                        raise ValueError("malformed Portcullis relay request")
                    # Repeat the mechanical floor on the broker's pinned policy too. A raw socket request is
                    # only a request for a decision, but must not let a caller choose another capability.
                    _, args, verdict = _decide_exec("exec_command", self.policy, args)
                    if verdict.allowed:
                        verdict = _code_portcullis(self.policy, args, session, self.env)
                    response = {"allowed": verdict.allowed}
                    if not verdict.allowed:
                        response["reason"] = verdict.reason
                    conn.sendall(json.dumps(response).encode())
                except (OSError, ValueError, TypeError, KeyError, AttributeError):
                    pass                                    # no valid answer means deny at the client

    def close(self):
        self._stop.set()
        if self._socket:
            self._socket.close()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeouts(self.policy.code_portcullis).deadline)


def _code_portcullis(policy, args, session_id, environ=None):
    """Use the same configured CC hook, never treat silence or a failed hook as approval."""
    if policy.code_portcullis_relay:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
                conn.settimeout(timeouts(policy.code_portcullis).relay)
                conn.connect("\0" + policy.code_portcullis_relay)
                conn.sendall(json.dumps({"args": args, "session_id": session_id}).encode())
                conn.shutdown(socket.SHUT_WR)
                response = _relay_read(conn)
                if response.get("allowed") is True:
                    return _allow()
                reason = response.get("reason")
                if response.get("allowed") is False and isinstance(reason, str) and reason.strip():
                    return _gate.Verdict(False, reason, kind="judge")
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        return _gate._deny("code Portcullis relay did not allow the call (fail-closed)", kind="judge")
    command, gate_dir = policy.code_portcullis
    prefix = _cd_prefix(policy.cwd)
    if args["command"].startswith(prefix):
        rest = args["command"][len(prefix):]
        if not rest.strip():
            return _gate._deny("nothing after the required cd prefix")
        args = dict(args, command=rest)                       # a copy: what Codex runs is unchanged
    env = _portcullis_env(os.environ if environ is None else environ)
    if gate_dir is None:                                      # 0.3: the worktree root, from the broker's policy
        env["CLAUDE_PROJECT_DIR"] = policy.cwd
    else:
        env["PORTCULLIS_GATE_DIR"] = gate_dir
    event = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": args,
             "cwd": policy.cwd, "session_id": session_id}
    try:
        result = subprocess.run(command, shell=True, cwd=policy.cwd, env=env, input=json.dumps(event),
                                capture_output=True, text=True,
                                timeout=timeouts(policy.code_portcullis).portcullis)
        output = json.loads(result.stdout) if result.returncode == 0 else {}
        decision = output.get("hookSpecificOutput", {})
        if decision.get("permissionDecision") == "allow":
            return _allow()
        reason = decision.get("permissionDecisionReason")
        if not isinstance(reason, str):
            reason = ""
        if decision.get("permissionDecision") == "ask":
            return _gate.Verdict(False, "eph-gate: ASK - code Portcullis: %s | "
                                 "retry the same call unchanged after approval" % (reason or "approval required"),
                                 kind="judge")
        if decision.get("permissionDecision") == "deny" and reason.strip():
            # CC hooks can encode an ASK as a deny with approval details in the reason. Preserve those too.
            return _gate._deny("code Portcullis hook did not allow the call (fail-closed): " + reason, kind="judge")
    except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
        pass
    return _gate._deny("code Portcullis hook did not allow the call (fail-closed)", kind="judge")


def load_policy(path):
    try:
        with open(path, encoding="utf-8") as f:
            return _gate.Policy(json.load(f))
    except Exception:                                         # noqa: BLE001 - no/garbled policy: deny everything
        return None


def _arm(seconds, total):
    """Deny the call in `seconds`; `total` is the whole deadline, for the message."""
    signal.signal(signal.SIGALRM, lambda _signum, _frame: _deadline(total))
    signal.alarm(seconds)


def _deadline(total):
    """SIGALRM: the call took too long to decide -> deny and exit NOW (os._exit: no handler, cleanup or a blocked
    call in the main flow can turn it into an allow)."""
    try:
        sys.stderr.write("eph-gate: DENIED - codex hook deadline (%ss) exceeded (fail-closed)\n" % total)
        sys.stderr.flush()
    finally:
        os._exit(2)


def main(argv, stdin, deadline_s=DEADLINE_S):
    """The hook entry point -> exit code (0 allow, 2 deny). Deny reasons go to stderr."""
    started = time.monotonic()
    armed = bool(deadline_s) and hasattr(signal, "SIGALRM")
    if armed:
        _arm(deadline_s, deadline_s)
    try:
        # Codex runs no post-write linter (that table is hermes-only): an empty table keeps gate._shell_linted from
        # denying .js/.ts/.go/.rs edits here. Only in this hook process, never in the broker's own.
        stub = types.ModuleType(_gate.LINT_MODULE)
        stub.LINTERS = {}
        sys.modules[_gate.LINT_MODULE] = stub
        policy_path = argv[1] if len(argv) > 1 else ""
        policy = load_policy(policy_path) if policy_path else None
        total = timeouts(policy.code_portcullis, policy.judge).deadline if policy is not None else 0
        if armed and total > DEADLINE_S:                      # only the policy says that this is a 0.3 turn
            _arm(max(1, int(total - (time.monotonic() - started))), total)
        try:
            event = json.loads(stdin.read() or "null")
        except ValueError:
            event = None
        tool, args, v = evaluate(event, policy)
        if v.allowed:
            return 0
        if tool != _gate.PROBE_TOOL and policy is not None:
            record_denial(tool, args, v, home=os.path.dirname(policy_path))
        sys.stderr.write((v.reason or "eph-gate: DENIED") + "\n")
        return 2
    except BaseException:                                     # noqa: BLE001 - never fail open
        try:
            sys.stderr.write("eph-gate: DENIED - codex hook error (fail-closed)\n")
        except Exception:                                     # noqa: BLE001
            pass
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv, sys.stdin))

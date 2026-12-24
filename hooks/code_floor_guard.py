#!/usr/bin/env python3
"""PreToolUse(Bash) hard-floor guard for an ADJUDICATED code turn.

A PreToolUse hook's "allow" (e.g. Portcullis's) bypasses the harness's own --disallowedTools, so the code
lane's deny-floor must not depend on the adjudicator agreeing. This hook ACTIVELY answers permissionDecision
"deny" for any command matching the floor (adapters/cc.py _CODE_ADJUDICATED_DENIED, JSON on argv[1]).
Claude Code runs the matching PreToolUse hooks in PARALLEL, so there is no ordering between this hook and
Portcullis; the protection comes from a hook deny beating a hook allow. It gives no answer for anything else.

The match is deliberately NOT shell-aware (shell syntax cannot bypass it); it over-matches and a false deny
is the accepted cost:
  * the command (whitespace collapsed, quotes/backslashes also stripped as a second form) is cut into pieces
    on ; & | newline ( ) { } ` and `$(`; each piece has leading `! ( { $(`/backtick openers stripped and is
    matched against every floor pattern (so `true & rm -rf x`, `(rm -rf x)`, `{ git reset --hard; }` hit);
  * for every floor pattern of the plain "<command> *" shape, that command text appearing ANYWHERE in the
    command at a word boundary denies (`echo $(git push origin HEAD)`, `bash -c 'rm -rf src'`,
    `xargs rm`); `git rm` is exempt for the bare-word `rm` token (the code lane's own git-rm guard owns it);
  * QUOTED TEXT is data: unless the command contains an interpreter construct (`$(`, backtick, `<(`, eval,
    xargs, exec, sh/bash/zsh -c, python/perl/..., a command wrapper such as env/nohup/time), the token-anywhere
    scan ignores quoted strings that are not in command position, so `git commit -m "drop sudo usage"` and
    `grep -rn "rm" src` are not denied; with an interpreter construct the whole raw text is scanned as above.
    (Piece-start matching still sees quoted words, so `'rm' -rf x` is denied.);
  * program-name patterns ignore arguments of known non-executing git subcommands and pure readers.
    Only those patterns get an argument-stripped scan; git subcommand/option and other floors still see
    the original text. Unknown commands and interpreter constructs keep the over-matching scan (only
    sed -n with a literal numeric print script is treated as a reader);
  * git global options: `git -c ...`, `-C`, `--git-dir`, `--work-tree` (any `--x`) and a GIT_DIR=/GIT_WORK_TREE=
    assignment anywhere deny; harmless globals (--no-pager, -P, --bare, ...) are skipped before matching the
    floored subcommand, so `git --no-pager push origin HEAD` denies;
  * pieces are matched as written AND with single-dash option bundles split one letter per option
    (`curl -sSo f` is also seen as `curl -s -S -o f`, `nmap -sVC` as `nmap -s -V -C`), so an option floor
    catches the bundled spelling;
  * a command with a dynamic construct (`$(`, backtick, `<(`, `-c`, `eval`) is further denied when ALL the
    literal parts of ANY floor pattern appear in order anywhere in it (covers the mid-star patterns);
  * a floor carrying a {"curl_probe_options": [...]} entry (a probe row that lifts Bash(curl:*)) also denies
    every curl call that is not `curl -q <allowed options> <http(s) URL>`; this one is an ALLOWLIST, see
    curl_denied. A command line that mentions curl must be exactly that one simple, shell-literal call (no
    group, subshell, pipe, list, expansion, redirection or glob around or inside it), so the argv checked is
    the argv executed;
  * a floor carrying the secret-file Read denies also denies a `git diff` / `git log -p` that could print an env
    file's content (git_secret_denied): name/stat forms, an explicit non-env file list after `--`, the
    three env exclude pathspecs, and a plain index/HEAD diff in a repo that tracks no env file pass; the deny
    message names those forms;
  * a few exact forms are lifted from one floor rule: the whole command `ssh -V` (client version, no
    host), `git merge-base` (any git `merge-<x>` other than merge-base still denies while the floor names merge
    plumbing), and literal `-e|--extra-vars key=value` pairs on the ansible-syntax runner's
    `ansible-playbook --syntax-check -i /dev/null` call (every other floor rule still applies to that call).

  * a floor carrying a {"judged": [...], "run_only": [...], "readers": [...]} entry belongs to a turn whose every call Portcullis 0.3
    answers (adapters/cc.py floor_moves): see "rules handed to Portcullis" below.

FAILS CLOSED: any internal error (import failure, bad argv, parse error, non-string command) answers deny.
Reuses the pattern matcher of code_test_shaped_guard.
"""
import importlib.util
import json
import os
import re
import shlex
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))


def _shaped():
    spec = importlib.util.spec_from_file_location("_code_test_shaped_guard",
                                                  os.path.join(_HERE, "code_test_shaped_guard.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_PIECE_SPLIT = re.compile(r"&&|\|\||\$\(|[;&|\n(){}`]")
_OPENERS = re.compile(r"^[\s!({]+")
_DYNAMIC = re.compile(r"\$\(|`|<\(|(?<!\S)-[A-Za-z]*c(?!\S)|\beval\b")


def _forms(cmd):
    """The command as written, whitespace-collapsed, and with quotes/backslashes removed (`r''m`, `\\rm`)."""
    out = []
    for c in (cmd, re.sub(r"[\"'\\]", "", cmd)):
        c = re.sub(r"\s+", " ", c).strip()
        if c not in out:
            out.append(c)
    return out


_BUNDLE = re.compile(r"(?<!\S)-([A-Za-z0-9]{2,})")


def _split_bundles(form):
    """`form` with every single-dash option bundle split into one option per letter (`-sSo f` -> `-s -S -o f`,
    `-sVC` -> `-s -V -C`), so an option floor such as `curl * -o*` or `nmap * -C*` also catches the bundled
    spelling getopt accepts. Over-matches on single-dash long options (`-connect`); only option-shaped floor
    patterns can newly match, and a false deny is the accepted cost."""
    return _BUNDLE.sub(lambda m: " ".join("-" + c for c in m.group(1)), form)


def _patterns(floor):
    for entry in floor:
        if isinstance(entry, str) and entry.startswith("Bash(") and entry.endswith(")"):
            yield entry[len("Bash("):-1].replace(":*", "*")


def _token_regex(inner):
    """Regex for a trailing-star-only pattern's command text at a word boundary anywhere; else None."""
    parts = inner.split("*")
    if len(parts) != 2 or parts[1] or not parts[0].strip():
        return None
    tok = re.sub(r"\s+", " ", parts[0]).strip()
    rx = r"(?<![\w.-])" + ("(?<!git )" if not tok.startswith("git ") else "") + re.escape(tok)
    if tok[-1].isalnum() or tok[-1] == "_":
        rx += r"(?![\w-])"
    return re.compile(rx)


def _subseq_regex(inner):
    lits = [re.sub(r"\s+", " ", p).strip() for p in inner.split("*")]
    lits = [p for p in lits if p]
    return re.compile(".*".join(re.escape(p) for p in lits), re.DOTALL) if lits else None


# Constructs that run text the guard cannot see through (command substitution, eval, a shell/interpreter given
# code, xargs/exec, command wrappers). A command containing one is matched on its WHOLE raw text, quoted parts
# included; only a command free of them gets its quoted strings ignored by the token-anywhere match.
_INTERP = re.compile(
    r"\$\(|`|<\(|\beval\b|\bxargs\b|\bexec\b"
    r"|\b(?:env|nohup|command|time|nice|ionice|setsid|timeout|stdbuf|builtin|doas|busybox|flock|watch|parallel)\b"
    r"|\b(?:python[\d.]*|perl|ruby|node|php|lua|awk|gawk|sed)\b"
    r"|\b(?:ba|z|da|k|c|tc|fi)?sh\b[^;&|\n]*?\s-[A-Za-z]*c\b")
_QUOTED = re.compile(r"\"(?:[^\"\\]|\\.)*\"|'[^']*'")
_ASSIGN_TAIL = re.compile(r"(?:^|\s)\w+=(?:'[^']*'|\"[^\"]*\"|[^\s'\"]*)$")
_GIT_ENV = re.compile(r"(?<![\w.-])GIT_(?:DIR|WORK_TREE)=")
_GIT_WORD = re.compile(r"(?<![\w.-])git(?=\s)")
# git global options that are harmless to skip when looking for the subcommand; -c/-C/--git-dir/--work-tree
# (and the other path/config-redirecting ones) are denied outright instead.
_GIT_SKIP = frozenset({"--no-pager", "-P", "-p", "--paginate", "--bare", "--no-replace-objects",
                       "--literal-pathspecs", "--glob-pathspecs", "--noglob-pathspecs", "--icase-pathspecs",
                       "--no-optional-locks", "--no-advice"})


def _in_command_position(prefix):
    """True iff the next word after `prefix` would be a command word (start, after a separator or `!`, after
    leading VAR=value assignments)."""
    prefix = prefix.rstrip()
    while True:
        m = _ASSIGN_TAIL.search(prefix)
        if not m:
            break
        prefix = prefix[:m.start()].rstrip()
    return not prefix or prefix[-1] in ";&|(){}`\n!"


def _strip_quoted(text):
    """Remove standalone quoted strings (a whole word, or a `=value`) that are NOT in command position:
    `-m "drop sudo usage"`, `grep -rn "rm" src`. A quoted word in command position (`'rm' -rf x`) and quotes
    glued into a word (`r'm'`) are kept, so the caller's unquoted form still sees them."""
    out, pos = [], 0
    for m in _QUOTED.finditer(text):
        before = text[m.start() - 1] if m.start() else " "
        after = text[m.end()] if m.end() < len(text) else " "
        if (before.isspace() or before == "=") and (after.isspace() or after in ";&|)}") \
                and not _in_command_position(text[:m.start()]):
            out.append(text[pos:m.start()])
            pos = m.end()
    out.append(text[pos:])
    return "".join(out)


def _git_normalized(text):
    """For text starting with `git`: (True, None) when it uses a path/config-redirecting global option
    (-c, -C, --git-dir, --work-tree, --namespace, ...), else (False, 'git <subcommand> ...') with the harmless
    global options skipped. (False, None) when it is not a git command."""
    toks = text.split()
    while toks and re.match(r"^\w+=", toks[0]):
        toks = toks[1:]
    if not toks or toks[0] != "git":
        return False, None
    i = 1
    while i < len(toks) and toks[i].startswith("-"):
        t = toks[i]
        if t in _GIT_SKIP:
            i += 1
        elif t in ("--version", "--help", "-h", "-v"):
            break
        elif re.match(r"^-[cC]", t) or t.startswith("--"):
            return True, None   # -c/-C (any attached form), --git-dir/--work-tree/--namespace/... (any `--x[=y]`)
        else:
            break
    return False, " ".join(["git"] + toks[i:])


def _merge_plumbing_denied(norm, floor):
    """True iff `norm` ('git <subcommand> ...') runs git merge plumbing other than `git merge-base` while the floor
    carries a `git merge-<x>` rule. The grant names the plumbing it floors (merge-file, merge-tree,
    ...); this catches any other `git merge-<x>` too (git also dispatches a `git-merge-<x>` found on PATH), so only
    the read-only merge-base, which prints commit ids, is lifted."""
    words = norm.split()
    if len(words) < 2 or not words[1].startswith("merge-") or words[1] == "merge-base":
        return False
    return any(isinstance(e, str) and e.startswith("Bash(git merge-") for e in floor)


def _git_denied(text, floor):
    denies = _shaped()._floor_denies
    for m in _GIT_WORD.finditer(text):
        redirect, norm = _git_normalized(text[m.start():])
        if redirect or (norm and (denies(norm, floor) or _merge_plumbing_denied(norm, floor))):
            return True
    return False


def _data_command(piece):
    """Return the command word only for a recognisable, non-executing argument consumer.

    This is not an allow rule. It only prevents program-name floors from treating data as execution;
    all subcommand/option floors still apply. Uncertain shell syntax keeps the original scan.
    """
    if re.search(r"[$`<>\\\n\r#]", piece):
        return None
    try:
        toks = shlex.split(piece)
    except ValueError:
        return None
    if not toks:
        return None
    head = toks[0]
    if head in ("cat", "grep", "head", "tail", "wc", "diff"):
        return head
    if head == "rg" and not any(t.startswith(("--pre", "--hostname-bin")) for t in toks[1:]):
        return head
    if head == "sed" and len(toks) >= 4 and toks[1] == "-n" \
            and re.fullmatch(r"(?:\d+|\$)?(?:,(?:\d+|\$))?p", toks[2]) \
            and all(not t.startswith("-") for t in toks[3:]):
        return head   # no e/r/w commands, script files, extra scripts or options
    if head == "git":
        redirect, norm = _git_normalized(" ".join(toks))
        if redirect or not norm:
            return None
        words = norm.split()
        if len(words) < 2:
            return None
        sub, args = words[1], words[2:]
        options = args[:args.index("--")] if "--" in args else args
        if sub in ("add", "diff", "log", "show", "blame", "mv", "restore") \
                or (sub == "rm" and "--cached" in options) or (sub == "checkout" and "--" in args):
            return head
    return None


def _program_data_scan(cmd):
    """Strip data arguments only if the WHOLE command is free of interpreter constructs.

    Keep separators so a later invocation cannot disappear along with a reader's arguments. Splitting
    inside quotes may lose an exemption, never grant one: unbalanced pieces are not recognised.
    """
    parts = re.split("(" + _PIECE_SPLIT.pattern + ")", cmd)
    scan, interp_scan = list(parts), list(parts)
    for i in range(0, len(parts), 2):
        head = _data_command(parts[i])
        if head:
            scan[i] = head
            if head == "sed":
                interp_scan[i] = re.sub(r"^\s*sed\b", "reader", parts[i], count=1)
    if any(_INTERP.search(f) for f in _forms("".join(interp_scan))):
        return cmd
    return "".join(scan)


# ---- curl probe allowlist ----------------------------------------------------------------------
# A probe row that lifts Bash(curl:*) puts {"curl_probe_options": [<long option>, ...]} in its floor (adapters/cc.py
# _code_floor, from the row's <ROW>_CURL_PROBE_OPTIONS setting). Every curl call must then be exactly
# `curl -q|--disable <allowed options> <http(s) URL>...`. A deny-list of option prefixes cannot work: curl takes any
# unambiguous long-option abbreviation (`--upl`, `--data-b`, `--outp`), so options are matched exactly against the
# allowlist and anything else (an abbreviation, a `--no-` form, an unknown option, `--`, a non-URL word, a shell
# redirection token) denies. `-q`/`--disable` must be the FIRST argument: only then does curl skip its startup
# config file (~/.curlrc, $XDG_CONFIG_HOME/.curlrc, $CURL_HOME/.curlrc), which could add a body, upload or output
# file this guard never sees. This table holds curl's own facts (short letter, whether a value follows) and the
# value limits that keep an option read-only; the row's setting picks which of these options it allows.
_CURL_OPTIONS = {
    "--silent": ("s", False), "--show-error": ("S", False), "--fail": ("f", False), "--head": ("I", False),
    "--location": ("L", False), "--insecure": ("k", False), "--verbose": ("v", False), "--include": ("i", False),
    "--ipv4": ("4", False), "--ipv6": ("6", False), "--compressed": ("", False),
    "--max-time": ("m", True), "--connect-timeout": ("", True), "--header": ("H", True),
    "--user-agent": ("A", True), "--resolve": ("", True), "--output": ("o", True), "--write-out": ("w", True),
}
_CURL_NUMBER = re.compile(r"\d+(?:\.\d+)?").fullmatch
_CURL_VALUE_OK = {
    "--max-time": _CURL_NUMBER, "--connect-timeout": _CURL_NUMBER,
    "--output": lambda v: v == "/dev/null",                              # discard the body, never a file
    "--header": lambda v: not v.startswith("@"),                         # no header file
    "--write-out": lambda v: not v.startswith("@") and "%output" not in v.lower(),   # no format file, no %output{}
    "--resolve": re.compile(r"[\w.*+-]+:\d+:[\w.:\[\],-]+").fullmatch,
}
_CURL_LEAD = ("-q", "--disable")
_CURL_URL = re.compile(r"https?://\S+", re.IGNORECASE).fullmatch
_CURL_WORD = re.compile(r"(?<![\w.-])curl(?![\w-])")


def curl_option(spelling):
    """The long name of a curl option this guard knows (`-s` or `--silent` -> `--silent`), else None."""
    if spelling in _CURL_OPTIONS:
        return spelling
    return next((name for name, (short, _) in _CURL_OPTIONS.items()
                 if short and spelling == "-" + short), None)


def _curl_policy(floor):
    """The allowed long option names from the floor's curl_probe_options entry, or None when there is none (curl
    is then left to the Bash floor patterns and the adjudicator). Raises on a malformed entry (deny)."""
    for entry in floor:
        if isinstance(entry, dict) and "curl_probe_options" in entry:
            opts = entry["curl_probe_options"]
            if not isinstance(opts, list) or any(not isinstance(o, str) or o not in _CURL_OPTIONS for o in opts):
                raise ValueError("bad curl_probe_options")
            return frozenset(opts)
    return None


def _curl_argv_ok(args, allowed):
    """True iff `args` (curl's argv after the program name) is `-q|--disable`, then only allowed options with
    acceptable values, then at least one http(s) URL. Bundled short options and attached values are parsed as
    curl does (`-sSm5`)."""
    if not args or args[0] not in _CURL_LEAD:
        return False
    shorts = {_CURL_OPTIONS[n][0]: n for n in allowed if _CURL_OPTIONS[n][0]}
    rest, urls = list(args[1:]), 0
    while rest:
        tok = rest.pop(0)
        if tok.startswith("--"):
            if tok not in allowed:
                return False
            opts = [(tok, None)]
        elif tok.startswith("-") and len(tok) > 1:
            opts = []
            for j, ch in enumerate(tok[1:], 1):
                name = shorts.get(ch)
                if name is None:
                    return False
                if _CURL_OPTIONS[name][1]:
                    opts.append((name, tok[j + 1:] or None))
                    break
                opts.append((name, None))
        else:
            if not _CURL_URL(tok):
                return False
            urls += 1
            continue
        for name, value in opts:
            if not _CURL_OPTIONS[name][1]:
                continue
            if value is None:
                if not rest:
                    return False
                value = rest.pop(0)
            check = _CURL_VALUE_OK.get(name)
            if check is not None and not check(value):
                return False
    return urls > 0


# Outside quotes: expansion ($, backtick), escapes, redirection and process substitution (< >), job/pipe/list
# syntax, globs and brace expansion, history, comments and zsh extended-glob characters. Inside double quotes:
# expansion, escapes and history. Word-initial ~ (tilde) and = (zsh =cmd) also expand.
_SHELL_ACTIVE = frozenset("$`\\!<>&|;()*?[]{}#^")
_SHELL_ACTIVE_DQ = frozenset("$`\\!")


def _shell_literal(piece):
    """True iff the shell would pass `piece`'s words to the program unchanged, apart from removing quotes: only
    plain characters and single- or double-quoted strings with no expansion inside. Anything else, including an
    unbalanced quote, is uncertain and answers False, so the argv shlex sees is the argv curl runs with."""
    quote, word_start = None, True
    for c in piece:
        if quote == "'":
            quote = None if c == "'" else quote
        elif quote == '"':
            if c in _SHELL_ACTIVE_DQ:
                return False
            quote = None if c == '"' else quote
        elif c in "'\"":
            quote, word_start = c, False
        elif c.isspace():
            word_start = True
        elif c in _SHELL_ACTIVE or (word_start and c in "~="):
            return False
        else:
            word_start = False
    return quote is None


def curl_denied(cmd, allowed):
    """True iff `cmd` runs curl outside the allowlist `allowed` (None = no curl policy, never denies here).
    A command line that mentions curl anywhere must be exactly ONE simple curl call and nothing else: shell-literal
    as a whole (_shell_literal: no unquoted ( ) { } ; & | < > $ backtick, glob, escape or comment), no newline or
    other control character anywhere, curl itself as the command word and an argv _curl_argv_ok accepts. The line
    is never cut into pieces, so no group, subshell, pipe, list or redirection around the call can slip past the
    check. A line that mentions curl only as data (`grep -rn curl docs`, a commit message) denies too: failing
    closed is cheaper than telling data from a call."""
    if allowed is None or not any(_CURL_WORD.search(f) for f in _forms(cmd)):
        return False
    if any((ord(c) < 32 and c != "\t") or ord(c) == 127 for c in cmd) or not _shell_literal(cmd):
        return True
    try:
        toks = shlex.split(cmd)
    except ValueError:
        return True
    return not (toks and toks[0] == "curl" and _curl_argv_ok(toks[1:], allowed))


# ---- git diff/log secret floor -------------------------------------------------------------------------
# A floor that carries the secret-file Read denies (Read(//**/*-env)) also keeps env-file bytes out of `git diff` and
# `git log -p` output. What passes:
#   * `git merge-base` (any args) and name/stat forms: `git diff --stat|--numstat|--shortstat|--name-only|
#     --name-status|--dirstat`, `git log` without a patch option. They print paths and counts, never content;
#   * a content diff with an explicit file list after `--`, none of which is an env/secret file name, a directory,
#     a glob or other pathspec magic (a directory or glob could take an env file in with it). "Not a directory" is
#     proven with names-only git calls, not only today's worktree: every name the index and the history (the
#     command's own revisions plus --all --reflog, with the repo's config, so log.follow is honoured) ever held
#     under those paths must be exactly one of the listed files. A path that was a directory in a deleted tree, or
#     that a followed rename reaches back from, fails the check;
#   * any content diff carrying all three exclude pathspecs ':(exclude).env' ':(exclude)*.env' ':(exclude)*-env'
#     (`:!` and `:^` spell exclude too). Git's default pathspec `*` crosses `/`, so these cover nested files and
#     `.*-env`;
#   * plain `git diff`, `git diff --cached|--staged` and `git diff HEAD` (no revision range) when neither the index
#     nor HEAD tracks an env/secret file name: those forms only ever print tracked files.
# Everything else that prints file content is denied, as is a content form the shell would expand (`$`, backtick,
# glob, redirection...) apart from a literal `$(git merge-base ...)`, which prints only commit ids; one with a
# `GIT_*` variable or a pathspec-mode global option (--literal-/--glob-/--noglob-pathspecs change what the excludes
# match); and one after a `cd`/`pushd` (the file checks run in the worker's cwd). Any content form with an option
# that widens the patch past the pathspec or makes the pathspec pick commits (--full-diff, --follow, --pickaxe-all,
# ...) is denied, the excludes form included. git is recognised however the shell spells it (`g"i"t`, `\git`,
# `'git'`); a command word or subcommand the guard cannot resolve (`$G diff`, `git $SUB`) next to diff/log denies.
_SECRET_NAMES = (".env", "*.env", "*-env", ".pii-store", ".vault-password*", ".git-credentials", ".netrc", ".npmrc",
                 ".credentials.json")
_ENV_EXCLUDES = frozenset({".env", "*.env", "*-env"})
_EXCLUDE_MAGIC = (":(exclude)", ":!", ":^")
_PATHSPEC_GLOBALS = frozenset({"--literal-pathspecs", "--glob-pathspecs", "--noglob-pathspecs"})
_NAMES_LONG = frozenset({"stat", "numstat", "shortstat", "name-only", "name-status", "dirstat"})
_CONTENT_LONG = ("patch", "patch-with-stat", "patch-with-raw", "unified", "cc", "dd", "word-diff", "word-diff-regex",
                 "color-words", "function-context", "binary", "remerge-diff", "diff-merges")
_NOT_CONTENT_LONG = frozenset({"color"})   # exact names that are also a prefix of a content option
_CONTENT_SHORT = frozenset("puUcmL")
# Options that let a pathspec select commits instead of limiting the patch, or that widen the patch past it, or that
# feed revisions the history check cannot see. Matched as git does, an unambiguous prefix included.
_WIDENING_LONG = ("full-diff", "follow", "pickaxe-all", "find-copies-harder", "stdin", "alternate-refs",
                  "indexed-objects")
_GIT_ANY = re.compile(r"(?<![\w.-])git(?![\w-])")
_DIFF_LOG_WORD = re.compile(r"(?<![\w.-])(?:diff|log)(?![\w.-])")
_UNRESOLVED = re.compile(r"[$`(){}*?\[]")
_CD_WORD = re.compile(r"(?:^|[;&|(){}`\n!])\s*(?:builtin\s+|command\s+)?(?:cd|pushd)(?![\w.-])")
_MERGE_BASE_SUB = re.compile(r"\$\(\s*git\s+merge-base(?:\s+[\w./~@:+-]+)+\s*\)"
                             r"|`\s*git\s+merge-base(?:\s+[\w./~@:+-]+)+\s*`")
# Redirections that change no argument: stderr folded into stdout, output or input to/from /dev/null.
_HARMLESS_REDIRECT = re.compile(r"(?<=\s)(?:[12]?>&[12]|[12]?>\s*/dev/null|<\s*/dev/null)(?=\s|$)")
GIT_SECRET_DENY = ("code worker hard floor: this git diff/log prints file contents that could include an env file. "
                   "Use --stat, --name-only or --name-status; or list the files after `--` (no env files, "
                   "directories or globs); or end the command with `--`, `.` and the excludes "
                   "':(exclude).env' ':(exclude)*.env' ':(exclude)*-env'. A listed file must never have been a "
                   "directory or a followed rename in history, and --full-diff, --follow and the other options "
                   "that widen the patch past the pathspec deny any content form. git merge-base is allowed, also "
                   "as a literal $(git merge-base ...).")


def _secret_floor(floor):
    return any(isinstance(e, str) and e.startswith("Read(") and e.endswith("-env)") for e in floor)


def _secret_path(path):
    import fnmatch
    return any(fnmatch.fnmatchcase(part, pat) for part in path.split("/") for pat in _SECRET_NAMES)


def _segments(cmd):
    """`cmd` cut on unquoted ; & | ( ) { } backtick and newline. Quoted text stays whole, so `':(exclude).env'`
    survives; an unbalanced quote leaves a segment shlex cannot parse (denied by the caller). The segment before
    a backtick keeps it."""
    out, cur, quote, i = [], [], None, 0
    while i < len(cmd):
        c = cmd[i]
        if quote:
            cur.append(c)
            if c == quote:
                quote = None
            elif c == "\\" and quote == '"' and i + 1 < len(cmd):
                i += 1
                cur.append(cmd[i])
        elif c in "'\"":
            quote = c
            cur.append(c)
        elif c == "\\" and i + 1 < len(cmd):
            cur += [c, cmd[i + 1]]
            i += 1
        elif c in ";&|(){}`\n":
            # A backtick stays on the segment it closes or opens (as `$` of `$(` does), so that segment is not
            # shell-literal: `git diff --stat \`echo -p\`` must not look like a plain stat diff.
            out.append("".join(cur) + ("`" if c == "`" else ""))
            cur = []
        else:
            cur.append(c)
        i += 1
    out.append("".join(cur))
    return out


def _shows_content(sub, opts):
    """True iff `git <sub> <opts>` prints file content. Long options are matched as git does, an unambiguous prefix
    included (`--pat` is --patch); a short-option token holding any patch letter counts (over-matches on purpose)."""
    names = quiet = content = False
    for t in opts:
        if t in ("-s", "--no-patch"):
            quiet = True
        elif t.startswith("--"):
            n = t[2:].split("=", 1)[0]
            if n in _NAMES_LONG:
                names = True
            elif n and n not in _NOT_CONTENT_LONG and any(c.startswith(n) for c in _CONTENT_LONG):
                content = True
        elif t.startswith("-") and len(t) > 1 and _CONTENT_SHORT.intersection(t[1:]):
            content = True
    if content:
        return True
    return sub == "diff" and not names and not quiet


def _widens(opts):
    """True iff an option in `opts` widens the patch past the pathspec (see _WIDENING_LONG)."""
    for t in opts:
        if t.startswith("--"):
            n = t[2:].split("=", 1)[0]
            if n and any(w.startswith(n) for w in _WIDENING_LONG):
                return True
    return False


def _safe_path(path, cwd):
    """An explicit file pathspec that cannot pull an env file in: no magic, glob or escape, not an env/secret name
    and not an existing directory. History is checked separately (_names_only_safe)."""
    if not path or path.startswith(":") or any(c in path for c in "*?[\\") or path.endswith("/"):
        return False
    norm = os.path.normpath(path)
    return not _secret_path(norm) and not os.path.isdir(os.path.join(cwd, norm))


def _git_names(cwd, args):
    """stdout of a names-only `git <args>` at `cwd` split on NUL, or None when it fails (callers fail closed).
    GIT_* is dropped from the env and fsmonitor pinned off; the callers pass no option that runs a configured
    program (no diff driver, textconv or pager runs for a names-only listing)."""
    import subprocess
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    try:
        r = subprocess.run(["git", "-c", "core.fsmonitor=false"] + args, cwd=cwd, env=env, capture_output=True,
                           timeout=10)
    except Exception:
        return None
    if r.returncode:
        return None
    return [os.fsdecode(n) for n in r.stdout.split(b"\0") if n]


def _names_only_safe(paths, revs, cwd):
    """True iff every name the index or the history ever held under `paths` (cwd-relative literal file names) is
    exactly one of those files. History is the command's own revisions (`revs`, resolved by rev-parse so option
    values drop out) plus --all and --reflog; the repo's config applies, so log.follow reaches back across renames
    and the old name fails the check. Names only; no content is read. Any failed call answers False."""
    prefix = _git_names(cwd, ["rev-parse", "--show-prefix"])
    if prefix is None:
        return False
    prefix = prefix[0].strip() if prefix else ""
    want = set()
    for p in paths:
        top = os.path.normpath(os.path.join(prefix, p))
        if top.startswith("..") or top == ".":
            return False
        want.add(top)
    shas = []
    if revs:
        out = _git_names(cwd, ["rev-parse", "--revs-only", "--no-flags"] + revs)
        if out is None:
            return False
        shas = [s.lstrip("^") for line in out for s in line.split()]
        if any(not re.fullmatch(r"[0-9a-f]{40,64}", s) for s in shas):
            return False
    listings = (["ls-files", "--cached", "-z", "--full-name", "--"] + paths,
                ["log", "--format=", "--name-only", "-z", "-m", "--no-relative", "--no-textconv", "--no-ext-diff",
                 "--all", "--reflog"] + shas + ["--"] + paths)
    for args in listings:
        names = _git_names(cwd, args)
        if names is None or any(n.strip("\n") and n.strip("\n") not in want for n in names):
            return False
    return True


def _tracked_secret(cwd):
    """True iff the index or HEAD of the repo at `cwd` tracks an env/secret file name, or the check fails (fail
    closed). Names only; no content is read (_git_names)."""
    for args in (["ls-files", "--cached", "-z", "--full-name", "--", ":/"],
                 ["ls-tree", "-r", "-z", "--name-only", "--full-tree", "HEAD"]):
        names = _git_names(cwd, args)
        if names is None or any(_secret_path(n) for n in names):
            return True
    return False


def _unresolved_git(text):
    """True iff a diff/log word in `text` follows a command word the guard cannot resolve to (or rule out as) git:
    one with an expansion, substitution, brace or glob (`$G diff`, `${G} -P log`, `$(printf git) diff`). Option
    words between the two are skipped. Over-matches (`grep $X diff`) on purpose."""
    for form in _forms(text):
        for m in _DIFF_LOG_WORD.finditer(form):
            words = form[:m.start()].split()
            while words and words[-1].startswith("-"):
                words.pop()
            if words and _UNRESOLVED.search(words[-1]) and not re.fullmatch(r"(?:\S*/)?git", words[-1]):
                return True
    return False


def _git_call_secret_denied(toks, i, seg, cwd, risky):
    """The decision for the git invocation starting at toks[i] (see the section comment). `risky`: the command
    changes directory or sets a GIT_* variable somewhere."""
    j = i + 1
    while j < len(toks) and toks[j].startswith("-"):
        if toks[j] not in _GIT_SKIP:
            return False   # -c/-C/--git-dir/... deny through violates(); --version/--help print no content
        j += 1
    if j < len(toks) and _UNRESOLVED.search(toks[j]):
        return True   # `git $SUB ...`: the subcommand could be diff or log
    if j >= len(toks) or toks[j] not in ("diff", "log"):
        return False
    sub, args = toks[j], toks[j + 1:]
    opts, paths = (args[:args.index("--")], args[args.index("--") + 1:]) if "--" in args else (args, [])
    # A word before git (xargs, env, sudo, an assignment...) or a shell expansion may add arguments (`-p`, a path),
    # so even a name/stat form must be literal and in command position.
    if i or not _shell_literal(seg):
        return True
    if not _shows_content(sub, opts):
        return False
    if risky or _PATHSPEC_GLOBALS.intersection(toks[i + 1:j]) or _widens(opts):
        return True
    excludes = {p[len(m):] for p in paths for m in _EXCLUDE_MAGIC if p.startswith(m)}
    if _ENV_EXCLUDES <= excludes:
        return False
    includes = [p for p in paths if not p.startswith(_EXCLUDE_MAGIC)]
    if includes:
        revs = [o for o in opts if not o.startswith("-")]
        return not (all(_safe_path(p, cwd) for p in includes) and _names_only_safe(includes, revs, cwd))
    if sub == "diff" and not paths and all(o.startswith("-") or o == "HEAD" for o in opts):
        return _tracked_secret(cwd)
    return True


def git_secret_denied(cmd, cwd, depth=0):
    """True iff `cmd` runs a git diff/log that could print an env file's content (see the section comment). Every
    git word in every segment counts, not only a command-position one (`echo git diff` over-matches). With an
    interpreter construct (_INTERP) the quoted strings are checked as commands too (`bash -c 'git diff x'`). git is
    found after the same quote/backslash removal the structural floor uses (_forms: `g"i"t`, `\\git`); a command
    word it cannot resolve before diff/log denies (_unresolved_git)."""
    text = _HARMLESS_REDIRECT.sub(" ", _MERGE_BASE_SUB.sub(" MERGE_BASE ", cmd))
    if _unresolved_git(text):
        return True
    if not any(_GIT_ANY.search(f) for f in _forms(cmd)):
        return False
    risky = bool(_CD_WORD.search(text)) or "GIT_" in text
    for seg in _segments(text):
        if not any(_GIT_ANY.search(f) for f in _forms(seg)):
            continue
        try:
            toks = shlex.split(seg)
        except ValueError:
            return True
        for i, t in enumerate(toks):
            if (t == "git" or t.endswith("/git")) and _git_call_secret_denied(toks, i, seg, cwd, risky):
                return True
    if depth < 3 and _INTERP.search(cmd):
        for m in _QUOTED.finditer(cmd):
            if git_secret_denied(m.group(0)[1:-1], cwd, depth + 1):
                return True
    return False


# ---- exact forms lifted from a floor rule -----------------------------------------------------------
# `ssh -V` prints the local client version and reaches no host; the remote-exec floor (`Bash(ssh *)`) otherwise
# denies it. Only that exact whole command is lifted; any other ssh word anywhere still denies.
_EXACT_LIFTED = frozenset({"ssh -V"})

# The ansible-syntax runner's empty-inventory prefix (kept equal to adapters/cc.py _ANSIBLE_SYNTAX_PREFIX, a test
# checks it). Its floor rule denies any option after the prefix; a playbook that needs an extra var to parse may also
# pass literal `-e key=value` / `--extra-vars key=value` pairs. No @file, JSON, Jinja braces, spaces or shell syntax:
# the value is a plain word, so ansible never reads a file or templates it.
ANSIBLE_SYNTAX_PREFIX = "ansible-playbook --syntax-check -i /dev/null"
_ANSIBLE_EXTRA_VAR = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=[A-Za-z0-9_.,:/+-]*").fullmatch


def _ansible_syntax_extra_vars_ok(cmd):
    """True iff `cmd` is ONE shell-literal `ansible-playbook --syntax-check -i /dev/null` call whose further
    arguments are only `-e|--extra-vars key=value` pairs and at least one playbook path (no option of any other
    kind, so --vault-*, --ask-vault*, -v, a second -i and the rest stay on the floor)."""
    if any(ord(c) < 32 or ord(c) == 127 for c in cmd) or not _shell_literal(cmd):
        return False
    try:
        toks = shlex.split(cmd)
    except ValueError:
        return False
    if toks[:4] != ANSIBLE_SYNTAX_PREFIX.split():
        return False
    rest, playbooks = toks[4:], 0
    while rest:
        tok = rest.pop(0)
        if tok in ("-e", "--extra-vars"):
            if not rest or not _ANSIBLE_EXTRA_VAR(rest.pop(0)):
                return False
        elif tok.startswith("-"):
            return False
        else:
            playbooks += 1
    return playbooks > 0


def violates(cmd, floor):
    """True iff `cmd` hits the floor under the over-matching rules in the module docstring."""
    if cmd.strip() in _EXACT_LIFTED:
        return False
    if _ansible_syntax_extra_vars_ok(cmd):
        # Lift only the ansible syntax-check rule; every other floor rule still sees the command.
        floor = [e for e in floor if not (isinstance(e, str) and e.startswith("Bash(" + ANSIBLE_SYNTAX_PREFIX))]
    programs, other = [], []
    for entry in floor:
        inner = next(_patterns([entry]), "")
        # A literal executable name/path (optionally */-prefixed), not a subcommand or an option glob.
        target = programs if re.fullmatch(r"(?:\*/)?[\w./@+-]+ ?\*", inner) else other
        target.append(entry)
    return _violates(cmd, other) or _violates(_program_data_scan(cmd), programs)


def _violates(cmd, floor):
    """Original over-matching scan, shared by the structural and program-name floors."""
    denies = _shaped()._floor_denies
    pats = list(_patterns(floor))
    forms = _forms(cmd)
    interp = any(_INTERP.search(f) for f in forms)
    # token-anywhere scan texts: both forms of the raw text, except a plain command (no interpreter construct)
    # is scanned with its non-command-position quoted strings removed first (they are data, not commands).
    scans = forms if interp else [_forms(_strip_quoted(forms[0]))[-1]]
    for scan in scans:
        if _GIT_ENV.search(scan) or _git_denied(scan, floor):
            return True
        for inner in pats:
            rx = _token_regex(inner)
            if rx and rx.search(scan):
                return True
    for form in forms:
        pieces = []
        for f in dict.fromkeys((form, _split_bundles(form))):   # as written, then with bundles split
            pieces += [f] + [_OPENERS.sub("", p).strip() for p in _PIECE_SPLIT.split(f)]
        for p in pieces:
            if not p:
                continue
            redirect, norm = _git_normalized(p)   # piece-start git: global options skipped / denied
            if denies(p, floor) or redirect or (norm and (denies(norm, floor) or _merge_plumbing_denied(norm, floor))):
                return True
        if _DYNAMIC.search(form):
            for inner in pats:
                rx = _subseq_regex(inner)
                if rx and rx.search(form):
                    return True
    return False


# ---- rules handed to Portcullis ---------------------------------------------------------------------
# A turn whose calls all go to Portcullis 0.3 may carry {"judged": [...], "run_only": [...], "readers": [...]} in its floor (the settings
# CODE_FLOOR_JUDGED and CODE_FLOOR_RUN_ONLY, checked by adapters/cc.py floor_moves). A judged command's rules are
# already out of the floor. What is left for this hook:
#   * judged "git-diff-log": the secret check on git diff/log content is skipped;
#   * judged "git-branch-list" / "git-remote-list": the forms of git branch / git remote that only list pass;
#   * run_only: the rules of these commands deny a command that runs, not the same words in a quoted text, a commit
#     message or a file argument. Only programs known to take their arguments as data count for that (_reads_only).
# The last two only ever lift a deny that violates() already gave, and only when EVERY part of the command line is
# plain enough to tell (_reduced); anything else keeps the over-matching answer.
FORMS = {"git-diff-log": None, "git-branch-list": "git branch", "git-remote-list": "git remote"}
_KEYWORDS = frozenset({"!", "if", "then", "elif", "else", "do", "while", "until"})
# Programs that only read, compare or print what they are given: a name in their arguments is data. An allowlist, any
# other program may run its arguments (a launcher, `--pre`, `-exec`). _reads_only adds a few with their safe options.
_READERS = frozenset({"cat", "grep", "head", "tail", "wc", "diff", "ls", "echo", "printf", "type", "which", "test", "[", "stat", "basename", "dirname", "realpath",
                      "readlink", "cut", "tr", "cmp", "comm", "true", "false", "pwd", "cd", "zbus"})
_FIND_ACTS = ("-exec", "-ok", "-delete", "-fprint", "-fls")
_STDERR_REDIRECT = re.compile(_HARMLESS_REDIRECT.pattern.replace("(?=\\s|$)", "(?=[\\s;|&)]|$)"))   # `2>/dev/null; ls` too
_BRANCH_FLAGS = frozenset({"-a", "-r", "-v", "-vv", "--all", "--remotes", "--verbose", "--list", "--show-current",
                           "--no-color", "--no-column", "--merged", "--no-merged"})
_BRANCH_VALUES = frozenset({"--contains", "--no-contains", "--points-at"})


def rule_command(entry):
    """The command a Bash floor rule is about: its program, for git with the subcommand (`Bash(git commit * -F*)` ->
    `git commit`, `Bash(*/mcp.sh *)` -> `mcp.sh`, `Bash(git * --output*)` -> `git *`); None for any other entry."""
    words = next(_patterns([entry]), "").split()
    if not words:
        return None
    if words[0] == "git" and len(words) > 1:
        return "git " + (words[1].rstrip("*") or "*")
    return os.path.basename(words[0].rstrip("*")) or None


def _bare(cmd):
    """`cmd` with every quoted or escaped character as `x`: what is left of ; | < > # is shell syntax."""
    out, quote, i = [], None, 0
    while i < len(cmd):
        c = cmd[i]
        if c == "\\" and quote != "'":
            out.append("xx")
            i += 2
            continue
        if quote:
            quote = None if c == quote else quote
            c = "x"
        elif c in "'\"":
            quote, c = c, "x"
        out.append(c)
        i += 1
    return "".join(out)


def _reads_only(toks, readers):
    """True iff the command `toks` only reads, compares or prints: names in its arguments are data. readers: programs
    the site says so of (its read wrapper, which workers may run with any arguments)."""
    if toks[0] == "find":
        return not any(t.startswith(_FIND_ACTS) for t in toks)
    if toks[0] == "rg":
        return not any(t.startswith(("--pre", "--hostname-bin")) for t in toks)
    return toks[0] in _READERS or toks[0] in readers or _data_command(shlex.join(toks)) == "sed"


def _only_lists(sub, args):
    """True iff `git <sub> <args>` (branch or remote) only prints what exists."""
    if sub == "remote":
        return all(a in ("-v", "--verbose") for a in args)
    args = list(args)
    while args:
        a = args.pop(0)
        if a in _BRANCH_VALUES and args and not args[0].startswith("-"):
            args.pop(0)
        elif a not in _BRANCH_FLAGS and not a.startswith(("--sort=", "--format=", "--contains=", "--points-at=")):
            return False
    return True


def _reduced(cmd, listing, names, readers=()):
    """The commands of `cmd` without what is only data, for a second look by violates(): a program that only reads
    keeps just its name, git keeps its arguments without message texts, and a git call of a `listing` subcommand that
    only lists is dropped. None when any part can't be read for certain: a substitution, heredoc, comment or file
    redirection, an expansion in a command word, any other program that has one of `names` (commands such as
    "git push") anywhere in its words or that reads a pipe, or an assignment with such a name."""
    cmd = _STDERR_REDIRECT.sub(" ", cmd)
    bare = _bare(cmd)
    if re.search(r"\$[('\"]|`", cmd) or re.search(r"[<>]|(?:^|[\s;&|(){}])#", bare):
        return None
    piped, out = re.search(r"(?<!\|)\|(?!\|)", bare), []
    for seg in _segments(cmd):
        try:
            toks = shlex.split(seg)
        except ValueError:
            return None
        while toks and toks[0] in _KEYWORDS:
            toks.pop(0)
        if not toks:
            continue
        text = " ".join(toks)
        named = any(all(w in text for w in n.split()) for n in names)
        assigned = len(toks)
        while toks and re.match(r"[A-Za-z_]\w*=", toks[0]):
            toks.pop(0)
        assigned -= len(toks)
        if assigned and named:
            return None
        if not toks:
            continue
        if not re.fullmatch(r"[\w./+\[-]+", toks[0]):
            return None
        if toks[0] == "./run-tests.sh":   # the repo's own test entrypoint: file paths say what to test
            toks = [t for t in toks if t == toks[0] or "/" not in t or t.startswith("-")]
            named = any(all(w in " ".join(toks) for w in n.split()) for n in names)
        if toks[0] != "git":
            if (named or piped) and not _reads_only(toks, readers):
                return None
            out.append(toks[0])
            continue
        i = 1
        while i < len(toks) and toks[i] in _GIT_SKIP:
            i += 1
        if i >= len(toks) or not re.fullmatch(r"[a-z][a-z-]*", toks[i]):
            return None
        sub, args = toks[i], toks[i + 1:]
        if sub in listing and _shell_literal(seg) and _only_lists(sub, args):
            continue
        if sub == "commit":
            args = _without_messages(args)
        out.append(" ".join(["git", sub] + args))
    return out


def _without_messages(args):
    """git commit's arguments without its -m/--message texts and without the file names after `--`."""
    out, args = [], list(args)
    while args and args[0] != "--":
        a = args.pop(0)
        if a == "--message" or re.fullmatch(r"-[aqsvne]*m", a):
            del args[:1]
        elif not a.startswith("--message=") and not re.match(r"-[aqsvne]*m", a):
            out.append(a)
    return out


def floor_denies(cmd, floor, moves):
    """violates(), with the rules named in `moves` (run_only commands, listing forms) read as described above."""
    listing = {rule.split()[1] for form, rule in FORMS.items() if rule and form in moves["judged"]}
    soft = set(moves["run_only"]) | {"git " + s for s in listing}
    read = [e for e in floor if isinstance(e, str) and rule_command(e) in soft]
    if violates(cmd, [e for e in floor if e not in read]):
        return True
    if not read or not violates(cmd, read):
        return False
    commands = _reduced(cmd, listing, soft, moves.get("readers", ()))
    return commands is None or any(violates(c, read) for c in commands)


def _moves(floor):
    """The floor's {"judged", "run_only", "readers"} entry, or None. Raises on a malformed one (deny)."""
    for entry in floor:
        if isinstance(entry, dict) and "judged" in entry:
            if set(entry) != {"judged", "run_only", "readers"} or not all(
                    isinstance(v, list) and all(isinstance(x, str) for x in v) for v in entry.values()):
                raise ValueError("bad floor moves")
            return entry
    return None


def _deny(reason):
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


def decide(raw, floor_patterns):
    """None = no answer; else the deny payload. Raises on anything unparseable (main() turns that into deny)."""
    if not isinstance(floor_patterns, list) or not floor_patterns:
        raise ValueError("floor patterns missing")
    payload = json.loads(raw)
    cmd = (payload.get("tool_input") or {}).get("command")
    if not isinstance(cmd, str):
        raise ValueError("no command string")
    moves = _moves(floor_patterns) or {"judged": [], "run_only": [], "readers": []}
    if floor_denies(cmd, floor_patterns, moves):
        return _deny("code worker hard floor: this command matches the deny-floor (not adjudicable by Portcullis).")
    cwd = payload.get("cwd")
    cwd = cwd if isinstance(cwd, str) and cwd else os.getcwd()
    if "git-diff-log" not in moves["judged"] and _secret_floor(floor_patterns) and git_secret_denied(cmd, cwd):
        return _deny(GIT_SECRET_DENY)
    if curl_denied(cmd, _curl_policy(floor_patterns)):
        return _deny("code worker hard floor: curl probes must be `curl -q <allowed read-only options> <http(s) "
                     "URL>`; this call uses an option, spelling or shape outside the row's allowlist.")
    return None


def main(argv):
    raw = sys.stdin.read()
    try:
        out = decide(raw, json.loads(argv[0]) if argv else None)
    except Exception:
        out = _deny("code worker hard floor: guard error, failing closed.")
    if out:
        print(json.dumps(out))


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Exception:
        print(json.dumps(_deny("code worker hard floor: guard error, failing closed.")))

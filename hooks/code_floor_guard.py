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
    the argv executed.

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


def _git_denied(text, floor):
    denies = _shaped()._floor_denies
    for m in _GIT_WORD.finditer(text):
        redirect, norm = _git_normalized(text[m.start():])
        if redirect or (norm and denies(norm, floor)):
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


# ---- curl probe allowlist (ticket 3986) ----------------------------------------------------------------------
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


def violates(cmd, floor):
    """True iff `cmd` hits the floor under the over-matching rules in the module docstring."""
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
            if denies(p, floor) or redirect or (norm and denies(norm, floor)):
                return True
        if _DYNAMIC.search(form):
            for inner in pats:
                rx = _subseq_regex(inner)
                if rx and rx.search(form):
                    return True
    return False


def _deny(reason):
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


def decide(raw, floor_patterns):
    """None = no answer; else the deny payload. Raises on anything unparseable (main() turns that into deny)."""
    if not isinstance(floor_patterns, list) or not floor_patterns:
        raise ValueError("floor patterns missing")
    cmd = (json.loads(raw).get("tool_input") or {}).get("command")
    if not isinstance(cmd, str):
        raise ValueError("no command string")
    if violates(cmd, floor_patterns):
        return _deny("code worker hard floor: this command matches the deny-floor (not adjudicable by Portcullis).")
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

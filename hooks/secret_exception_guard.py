#!/usr/bin/env python3
"""secret_exception_guard.py: PreToolUse guard for a Claude Code turn with non-secret filename exceptions.

Claude Code's deny rules cannot carry an exception: `Read(//**/*.env)` also blocks a file the site declared harmless
in EPH_GATE_NONSECRET_PATHS. For a turn in such a repo, adapters/cc.py takes out only the deny rules a declared file
matches, and this hook answers "deny" for every other file those rules covered. A turn without an exception keeps the
plain deny rules and never runs this hook.

argv[1] is JSON the broker wrote: {"root": <worktree>, "secret": [regex, ...], "allow": [regex, ...],
"pinned": [path, ...]}. `secret` are the rules taken out, matched against absolute paths. `allow` are the site's
globs, matched against "/" + the path from the root. `pinned` are the secret-named files in the worktree that still
have a deny rule of their own, which keeps them out of a search's results.

  * Read: denied when the path as written or as resolved is secret-named and not excepted. The edit tools: the same,
    for a file that exists (they show its content; a new file has none).
  * Grep, Glob: the searched tree is walked. Denied when it holds a secret-named file that is neither excepted nor
    pinned, or when it is too big to check.
  * Bash, Monitor: a word that names such a file is denied, also after shell globbing and brace expansion. Like Claude
    Code's own rules this reads the command text: a program that opens files by itself is not covered. git calls are
    left to the git rules of the deny floor, except for files redirected into them and command substitutions.

An exception holds only inside the worktree, on both spellings of the path, and never for a dotfile or a path through
a dot-directory, the same as on the hermes and Codex gates. FAILS CLOSED: any error answers deny.
"""
import glob
import json
import os
import re
import shlex
import sys
import time

WALK_CAP = 200000
WALK_SECONDS = 10
EXPAND_CAP = 2000
EDITORS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
SHELLS = ("Bash", "Monitor")
MATCHER = "|".join(("Read", "Grep", "Glob") + EDITORS + SHELLS)
_OPERATOR = re.compile(r"[;&|()<>]+")
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=")
_BRACES = re.compile(r"\{([^{}]*)\}")
_RANGE = re.compile(r"(?:([A-Za-z])\.\.([A-Za-z])|-?\d+\.\.-?\d+)(?:\.\.-?\d+)?")
# These run their arguments as a command, so the words inside a quoted argument count too.
_RUNS_TEXT = frozenset({"sh", "bash", "zsh", "dash", "ksh", "eval", "xargs", "env", "timeout", "nohup",
                         "ash", "fish", "su", "watch", "script", "parallel"})
_MOVES = frozenset({"cd", "pushd", "popd", "-C", "--chdir", "--directory"})


class Rules:
    """The turn's exceptions. Also used by adapters/cc.py, so grant and hook read a path the same way."""

    def __init__(self, spec):
        self.root = spec["root"]
        if not (isinstance(self.root, str) and os.path.isabs(self.root) and spec["secret"] and spec["allow"]):
            raise ValueError("incomplete exception rules")
        self.secret = [re.compile(r, re.S) for r in spec["secret"]]
        self.allow = [re.compile(r, re.S) for r in spec["allow"]]
        self.pinned = frozenset(spec["pinned"])

    def named(self, path):
        return any(r.match(path) for r in self.secret)

    def excepted(self, path):
        for p in (path, os.path.realpath(path)):
            if not p.startswith(self.root.rstrip("/") + "/"):
                return False
            rel = os.path.relpath(p, self.root)
            if any(part.startswith(".") for part in rel.split("/")) or not any(r.match("/" + rel) for r in self.allow):
                return False
        return True

    def denied(self, path):
        return (self.named(path) or self.named(os.path.realpath(path))) and not self.excepted(path)


def absolute(raw, cwd):
    # strip: the file tools may drop blanks around a path, so "x.env " must count as "x.env"
    return os.path.normpath(os.path.join(cwd, os.path.expanduser(raw.strip())))


def walk(top):
    """Every path under `top`, links not followed (a search doesn't either). ValueError when there are too many."""
    seen, end = 0, time.monotonic() + WALK_SECONDS
    for base, dirs, files in os.walk(top):
        for name in dirs + files:
            seen += 1
            if seen > WALK_CAP or time.monotonic() > end:
                raise ValueError("too many files to check, search a smaller directory")
            yield os.path.join(base, name)


def _search_denied(rules, tool, args, cwd):
    top = absolute(args.get("path") or ".", cwd)
    pattern = args.get("pattern") if tool == "Glob" else args.get("glob")
    if isinstance(pattern, str) and (pattern.startswith(("/", "~")) or ".." in pattern.split("/")):
        # The pattern itself picks the directory: check from its last part without a wildcard.
        fixed = re.split(r"[*?\[{]", absolute(pattern, top) if ".." not in pattern else "/", maxsplit=1)[0]
        tops = [top, fixed if os.path.isdir(fixed) else os.path.dirname(fixed)]
    else:
        tops = [top]
    for t in tops:
        if rules.denied(t):
            return t
        real = os.path.realpath(t)
        for path in walk(real) if os.path.isdir(real) else ():
            # By name only: a search doesn't open what a link points to.
            if path not in rules.pinned and rules.named(path) and not rules.excepted(path):
                return path
    return None


def _spellings(word):
    """The parts of one shell word a program could open: the word, an option's value, the part after a colon, `@file`."""
    out = [word]
    if word.startswith("-") and not word.startswith("--") and len(word) > 2:
        out.append(word[2:])
    for sep in ("=", ":", ","):
        out += [part for w in list(out) if sep in w for part in w.split(sep)]
    out += [w[1:] for w in out if w.startswith("@")]
    return [w for w in dict.fromkeys(out) if w]


def _braces(word):
    """The words brace expansion makes of this one, a range as a wildcard. Quotes are already gone, so a quoted brace
    is expanded too. None when there are more than EXPAND_CAP."""
    todo, out = [word], []
    while todo:
        w = todo.pop()
        group = _BRACES.search(w)            # an innermost one
        if not group:
            out.append(w.replace("\0", "{").replace("\1", "}"))
            continue
        body = group[1]
        span = _RANGE.fullmatch(body)
        if "," in body:
            parts = body.split(",")
        elif span:
            parts = ["[%s-%s]" % tuple(sorted(span.groups())) if span[1] else "[-0-9]*"]
        else:
            parts = ["\0" + body + "\1"]     # not a list: these braces stay as they are
        todo += [w[:group.start()] + part + w[group.end():] for part in parts]
        if len(todo) + len(out) > EXPAND_CAP:
            return None
    return out


def _word_denied(rules, word, cwd, moved):
    expanded = _braces(word)
    if expanded is None:
        return word
    for w in dict.fromkeys(s for e in [word] + expanded for s in _spellings(e)):
        path = absolute(w, cwd)
        if rules.denied(path):
            return w
        if not (rules.named(path) or re.search(r"[*?\[]", w)):
            continue
        # An excepted name: it must mean the same file to the shell as it does here.
        if rules.named(path) and (re.search(r"[$`{]", w) or (moved and not os.path.isabs(w))):
            return w
        for n, hit in enumerate(glob.iglob(glob.escape(cwd) + "/" + w if not w.startswith(("/", "~"))
                                           else os.path.expanduser(w), recursive=True)):
            if n >= EXPAND_CAP or rules.denied(os.path.normpath(hit)):
                return w
    return None


def _command_denied(rules, cmd, cwd):
    lexer = shlex.shlex(cmd.replace("\\\n", "").replace("\n", " ; "), posix=True, punctuation_chars=";&|()<>")
    lexer.whitespace_split, lexer.commenters = True, ""
    try:
        words = list(lexer)
    except ValueError:                       # an open quote: read it as plain words, with nothing left out
        words = re.sub(r"[\"'\\;&|()<>`]", " ", cmd).split()
        return next((w for w in words if _word_denied(rules, w, cwd, True)), None)
    moved = bool(_MOVES.intersection(part for w in words for part in w.split("`")))
    program, redirect, substituted, runs = None, False, False, False
    for word in words:
        if _OPERATOR.fullmatch(word):
            redirect = "<" in word or ">" in word
            if not redirect or "(" in word:
                program, runs = None, False
            continue
        if program is None and not redirect and not _ASSIGNMENT.match(word):
            program = os.path.basename(word)
        # A substitution can cover several words: "$(grep "a b" x)" is read here as `$(grep a` and `b x)`, and an
        # operator between them may be inside it too. Quotes are gone, so where it closes is unknown: from the first
        # one on, every word of the command string counts.
        substituted = substituted or "$(" in word or "`" in word
        # Any word, not only the first: `exec bash -c`, `if bash -c`, `git bisect run bash -c`.
        runs = runs or os.path.basename(word) in _RUNS_TEXT
        if program == "git" and not redirect and not substituted and not runs:
            continue
        inner = re.split(r"[\s\"';&|()<>`]+", word) if runs or substituted else []
        moved = moved or bool(_MOVES.intersection(inner))
        for w in [word] + inner:
            if w and _word_denied(rules, w, cwd, moved):
                return w
        redirect = False
    return None


def decide(payload, spec):
    """None = no answer, else the reason to deny. Raises on anything it can't read (main() denies)."""
    rules, tool, args = Rules(spec), payload["tool_name"], payload["tool_input"]
    cwd = payload.get("cwd") or rules.root
    if tool in SHELLS:
        hit = _command_denied(rules, args["command"], cwd) if tool == "Bash" or "command" in args else None
    elif tool in ("Grep", "Glob"):
        hit = _search_denied(rules, tool, args, cwd)
    elif tool == "Read" or tool in EDITORS:
        raw = args.get("file_path") or args["notebook_path"]
        path = absolute(raw, cwd)
        hit = raw if rules.denied(path) and (tool == "Read" or os.path.lexists(path)) else None
    else:
        return None
    return None if hit is None else ("%r is on the secret-file list and is not one of this repo's declared non-secret "
                                     "files (EPH_GATE_NONSECRET_PATHS). Name a declared file by its path, without cd "
                                     "or a variable." % hit)


def main(argv):
    try:
        reason = decide(json.load(sys.stdin), json.loads(argv[0]))
    except Exception as e:
        reason = "secret-file guard could not check this call (%s), so it is blocked." % (
            e if type(e) is ValueError else type(e).__name__)
    if reason:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": reason}}))


if __name__ == "__main__":
    main(sys.argv[1:])

"""fleetctl/context.py: the context watcher. Reads how full each agent's context is and acts at two thresholds.

Two pieces:

- A `ContextSource` answers "how many tokens is this agent's context holding?" for a registry name.
  `RegistryContextSource` selects per-row sources. `PaneRegexContextSource` reads the Claude Code pane and matches a
  configurable regex against the bottom lines, by default the claude-hud status line (`Context 45% (90k/200k)`).
  Codex uses fresh status.json tokens/window, not cumulative rollout usage. Hermes uses the main session's record in
  the gateway's state file. Another harness is a new subclass, named by its driver (fleetctl/drivers.py).
- A `ContextWatcher` sweeps this host's registry rows on a timer. Each agent's limits come from a floors file
  (`load_floors`): a FLOOR, below which nothing happens, and a CEILING.

V1 rules, per agent and sweep:

1. Below the floor: nothing, and the agent's nudge and force-clear are re-armed (its context went down, so a
   later climb gets one of each again).
2. Above the floor, the pane idle for at least idle_s with the same token count, and the agent's working tree
   clean: one force-clear through the clear driver's path (fleetctl/clear.py, the same gates, cooldown and pages
   as a `clear-request`). A busy pane, a dialog, a tree with uncommitted work or one that cannot be checked is
   left alone. Untracked files count as uncommitted work: all of them, or only the recently changed ones when
   FLEETCTL_CONTEXT_UNTRACKED_S is set (git_tree_clean). Files named in FLEETCTL_CONTEXT_IGNORE_FILES do not count.
   A row with `tree_cmd` has its tree checked by that command instead, usually as the agent's own account
   (_CommandCheck). An idle agent held back by its tree is logged with the reason, once until the reason changes.
   With FLEETCTL_CONTEXT_INFLIGHT on, an agent with something still running, or where that cannot be told, is held
   back and logged the same way (fleetctl/inflight_check.py, or the row's `inflight_cmd`). The same such hold for
   HOLD_PAGE_S is paged once, to where the clear driver's refusals go. An agent above its ceiling for more than
   NOT_IDLE_LOG_S whose pane is not idle is logged with the pane's state, never pane text, and not paged.
3. At or above the ceiling: one nudge DM to the agent over the fleetctl bus, asking it to save its state and send
   `clear-request`.

Each of the two actions happens at most once per climb above the floor; a force-clear that the clear driver
refuses is paged by the driver and not retried. An agent with no floors row, or a reading that cannot be had, is
left alone, and a sweep that cannot read or observe an agent restarts its idle clock (it may have worked unseen). Nothing read from a pane is typed anywhere: the force-clear types only the clear driver's fixed text.

Settings that are off by default add to that:

- FLEETCTL_CONTEXT_RETRY_S: a refused force-clear may be tried again this long after the refusal was seen.
- FLEETCTL_CONTEXT_URGENT_TOKENS and FLEETCTL_CONTEXT_CHURN_S: an agent this far above its ceiling, or above it for this
  long without a break, is force-cleared at the first idle sweep, without the idle_s wait of rule 2. Everything else
  rule 2 asks for still holds. A sweep that cannot read or observe the agent is a break.
- FLEETCTL_CONTEXT_RENUDGE_TOKENS: the nudge is repeated each time the context grew by this much.
- FLEETCTL_CONTEXT_DRY_RUN: the sweep only logs which rule would clear or nudge whom. No clear, DM or page.

Leased agents (fleetctl/leased.py) share one floor, ceiling and idle time from the settings instead of the floors file.
They are force-cleared only past that ceiling, never by the urgent or churn rule, and always need the in-flight check's
`clear`. Their row has no folder, so the one their pane is in is checked; without it they are left alone.

An agent that stays unreadable for UNREADABLE_LOG_S while its session is alive is logged once, and once more when it
reads again: its name and how long, never pane text.

While the watcher runs with the clear driver, an agent can DM `context-check` (fleetctl/verbs.py) and is told its own
size, floor and ceiling, at most once per CHECK_INTERVAL_S.

Off by default: from_env() returns None unless FLEETCTL_CONTEXT is on. Settings are in docs/fleetctl.md.
"""
import abc
import collections
import errno
import json
import logging
import math
import os
import re
import selectors
import shlex
import stat
import subprocess
import threading
import time

from fleetctl.panes import IDLE
from fleetctl.registry import RegistryLoader
from fleetctl.runtime import runtime_for
from fleetctl import codex, drivers, hermes, inflight_check, leased
import worktree

log = logging.getLogger("eph-broker.fleetctl.context")

# The claude-hud status line: "Context 45% (90k/200k)", with an optional bar between the word and the percentage.
DEFAULT_PANE_REGEX = (r"Context\b[^\n(]*?(?:\d+(?:\.\d+)?%\s*)?"
                      r"\(\s*(?P<used>\d+(?:\.\d+)?\s*[kKmM]?)\s*/\s*(?P<limit>\d+(?:\.\d+)?\s*[kKmM]?)\s*\)")
DEFAULT_TAIL = 8
DEFAULT_PERIOD_S = 60.0
DEFAULT_IDLE_S = inflight_check.DEFAULT_IDLE_S
DEFAULT_GIT_TIMEOUT_S = 10.0
DEFAULT_UNTRACKED_S = 0.0       # 0: every untracked file blocks a force-clear, however old
TREE_CMD_TIMEOUT_S = DEFAULT_GIT_TIMEOUT_S + 5.0        # a tree_cmd's whole run: its git check, sudo and startup
TREE_CMD_WAIT_S = 2.0           # how long a sweep waits for a tree_cmd not known to be slow
TREE_CMD_LIMIT = 8192           # bytes of output; an answer from fleetctl/tree_check.py stays well below
                                # (all three also hold for an inflight_cmd)
HOLD_PAGE_S = 4 * 3600.0        # the same in-flight hold for this long is paged
# The status codes that mean only new content in a file: not a delete, rename, type change or merge conflict.
_CONTENT_CHANGES = (" M", "M ", "MM", "A ", " A", "AM", "??")
UNREADABLE_LOG_S = 1800.0       # an alive agent unreadable for this long is logged
NOT_IDLE_LOG_S = 1800.0         # above the ceiling for longer than this with a pane that is not idle is logged
DEFAULT_FLOORS_NAME = "context-floors.conf"
DEFAULT_NUDGE = ("Your context is at {tokens} tokens, past your ceiling of {ceiling}. Reach a clean stopping point, "
                 "save your state, then send clear-request.")
CHECK_VERB = "context-check"
CHECK_INTERVAL_S = 30.0         # one agent's context-check is answered at most this often
DEFAULT_ROW = "*"
_TRUE = ("1", "true", "yes", "on")
_COUNT = re.compile(r"^(\d+(?:\.\d+)?)\s*([kKmM]?)$")

# tokens = the context's size now; limit = the window it is measured against (None when the source has none).
ContextReading = collections.namedtuple("ContextReading", "tokens limit")
# One agent's thresholds, in tokens. floor <= ceiling.
Floors = collections.namedtuple("Floors", "floor ceiling")
DEFAULT_CODEX_PANE_REGEX = r"·\s+Context\s+(?P<percent>\d+)%\s+used"
_CODEX_THREAD = re.compile(r"^\s*[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\s+·\s+\S")


def parse_count(text):
    """A token count from `120000`, `120k`, `1.5M` (case-insensitive). None when it is not one."""
    m = _COUNT.match(str(text or "").strip())
    if not m:
        return None
    value = float(m.group(1)) * {"": 1, "k": 1000, "m": 1000000}[m.group(2).lower()]
    return int(value) if math.isfinite(value) else None


# ---- the source seam ----
class ContextSource(abc.ABC):
    """Where the watcher learns how full an agent's context is."""

    @abc.abstractmethod
    def read(self, name):
        """A ContextReading for the agent registered as `name`, or None when it cannot be told. Must not raise."""


class PaneRegexContextSource(ContextSource):
    """Reads the agent's pane and matches `regex` against its bottom `tail` lines. The regex must have a `used`
    group (the token count) and may have a `limit` group; both take the `120k` forms parse_count does. The lowest
    match wins, so transcript text further up cannot pose as the status line."""

    def __init__(self, runtime, regex=DEFAULT_PANE_REGEX, tail=DEFAULT_TAIL):
        self.runtime = runtime
        self.regex = re.compile(regex)          # re.error is a config error, raised to from_env
        if "used" not in self.regex.groupindex:
            raise ValueError("fleetctl config: the context pane regex needs a (?P<used>...) group")
        self.tail = int(tail)

    def read(self, name):
        try:
            text = self.runtime.capture_pane(name)
            if not text:
                return None
            for line in reversed(text.splitlines()[-self.tail:]):
                m = self.regex.search(line)
                if not m:
                    continue
                tokens = parse_count(m.group("used"))
                if tokens is None:
                    return None
                limit = parse_count(m.group("limit")) if "limit" in self.regex.groupindex else None
                return ContextReading(tokens, limit)
        except Exception as e:                  # a source bug must leave the agent alone, not kill the sweep
            log.warning("fleetctl context: reading %s failed: %s", name, e)
        return None


class CodexContextSource(ContextSource):
    """Context, not cumulative usage: fresh driver status tokens/window. Null tokens remain unmeasured.

    An optional pane-percent fallback requires an explicit codex_context_window in the registry. It is only
    used when the status document is unreadable/stale, never to override post-reset null tokens.
    """

    def __init__(self, loader, runtime, clock=time.time):
        self.loader, self.runtime, self.clock = loader, runtime, clock

    def read(self, name):
        try:
            row = next((r for r in self.loader.load() if r.get("name") == name), None)
            if row is None:
                return None
            doc = codex.status(row)
            if doc is not None and codex.fresh(doc, self.clock()):
                tokens, window = doc.get("tokens"), doc.get("window")
                ts = doc.get("last_turn_ts") or doc.get("updated")
                if (type(tokens) is not int or tokens < 0 or type(window) is not int or window <= 0
                        or type(ts) not in (int, float) or not math.isfinite(ts)):
                    return None
                return ContextReading(tokens, window)
            if row.get("run_as"):
                return None                      # this account's tmux is deliberately inaccessible
            window = row.get("codex_context_window")
            if type(window) is not int or window <= 0:
                return None
            regex = re.compile(row.get("codex_context_regex", DEFAULT_CODEX_PANE_REGEX))
            text = runtime_for(self.runtime, row).capture_pane(name)
            for line in reversed((text or "").splitlines()[-6:]):
                match = regex.search(line) if _CODEX_THREAD.match(line) else None
                if match:
                    percent = int(match.group("percent"))
                    return ContextReading(window * percent // 100, window) if 0 <= percent <= 100 else None
        except Exception as e:
            log.warning("fleetctl context: codex reading %s failed (%s)", name, type(e).__name__)
        return None


class HermesContextSource(ContextSource):
    """The main session's prompt tokens from the gateway's state file, against the row's hermes_context_window.
    No window, no reading: there is nothing to measure the count against."""

    def __init__(self, loader):
        self.loader = loader

    def read(self, name):
        try:
            row = next((r for r in self.loader.load() if r.get("name") == name), None)
            window = (row or {}).get("hermes_context_window")
            if type(window) is not int or window <= 0:
                return None
            tokens = hermes.context_tokens(row)
            return None if tokens is None else ContextReading(tokens, window)
        except Exception as e:                  # the text may quote the state file: type only
            log.warning("fleetctl context: hermes reading %s failed (%s)", name, type(e).__name__)
        return None


class RegistryContextSource(ContextSource):
    """Route by per-row harness. Extend sources with another ContextSource, without changing the watcher."""

    def __init__(self, loader, sources):
        self.loader, self.sources = loader, sources

    def read(self, name):
        row = next((r for r in self.loader.load() if r.get("name") == name), None)
        if row is None or row.get("stood_down") is True:
            return None
        source = self.sources.get(drivers.harness_of(row))
        return source.read(name) if source is not None else None


# ---- the floors file ----
def load_floors(path):
    """{name: Floors} from a floors file. One row per line: `name floor ceiling`, whitespace-separated, counts in
    the parse_count forms; `#` starts a comment; a `*` row is the default for every agent without its own row.
    Raises ValueError naming the line on a bad row, and OSError when the file cannot be read."""
    out = {}
    with open(path) as f:
        for n, raw in enumerate(f, 1):
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            parts = line.split()
            if len(parts) != 3:
                raise ValueError("%s line %d: want `name floor ceiling`, got %d field(s)" % (path, n, len(parts)))
            name = parts[0].lower()
            floor, ceiling = parse_count(parts[1]), parse_count(parts[2])
            if floor is None or ceiling is None:
                raise ValueError("%s line %d: floor and ceiling must be token counts (120000 or 120k)" % (path, n))
            if floor > ceiling:
                raise ValueError("%s line %d: floor %d is above ceiling %d" % (path, n, floor, ceiling))
            if name in out:
                raise ValueError("%s line %d: %s is listed twice" % (path, n, name))
            out[name] = Floors(floor, ceiling)
    return out


class FloorsLoader:
    """Re-reads the floors file on every load(). A missing or bad file logs once per distinct problem and keeps the
    last good copy (nothing at all before the first good read)."""

    def __init__(self, path):
        self.path = path
        self.error = ""
        self._good = {}

    def load(self):
        try:
            self._good = load_floors(self.path)
            if self.error:
                log.info("fleetctl context: floors file %s reads again", self.path)
            self.error = ""
        except (OSError, ValueError) as e:
            err = str(e)
            if err != self.error:
                log.error("fleetctl context: floors file unusable, keeping the last good copy: %s", err)
            self.error = err
        return self._good

    def for_name(self, name, table=None):
        table = self.load() if table is None else table
        return table.get(name.lower()) or table.get(DEFAULT_ROW)


# ---- clean tree ----
class TreeCheck(collections.namedtuple("TreeCheck", "clean reason")):
    """git_tree_clean's answer. True as a condition only when the tree is clean; else `reason` says why not."""
    __slots__ = ()

    def __bool__(self):
        return self.clean


class _GitFailed(Exception):
    """Git refused or failed, or could not see the whole tree."""


def git_tree_clean(cwd, timeout_s=DEFAULT_GIT_TIMEOUT_S, untracked_s=DEFAULT_UNTRACKED_S, clock=time.time,
                   ignore=()):
    """A TreeCheck, clean only when `cwd` is in a git work tree with no unsaved work. A change to a tracked file,
    staged or not, always counts. An untracked file counts too (whatever the repo's status.showUntrackedFiles
    says), unless `untracked_s` is above 0 and the file last changed longer ago than that: a clear does not touch
    files on disk, so only a file still being worked on is at risk. New or changed content in a file named in
    `ignore` (paths relative to the repo's top folder) does not count; deleting or renaming one does.

    Anything that cannot be told is not clean: a directory that is not a repo, a failed git, a folder git cannot
    look into, an untracked file that cannot be read, an untracked nested repo, or a check that takes longer than
    `timeout_s` in all. A linked worktree of the same repo that git lists as untracked is judged by its own status, as
    a submodule is, with every untracked file counting and no ignored names.

    The repo may belong to another account, whose config this process must not obey: see _TreeGit."""
    if not cwd:
        return TreeCheck(False, "no cwd to check")
    try:
        path = _unsaved_path(_repo_top(cwd), time.monotonic() + timeout_s, untracked_s, clock(), set(), ignore)
    except (subprocess.TimeoutExpired, TimeoutError):
        return TreeCheck(False, "the git check timed out after %gs" % timeout_s)
    except (OSError, subprocess.SubprocessError, _GitFailed) as e:
        return TreeCheck(False, "git failed: %s" % _printable(str(e)))
    if path is not None:
        return TreeCheck(False, "unsaved changes, first in %s" % _printable(path))
    return TreeCheck(True, "")


def _printable(text):
    """One bounded log line's worth of text from an agent's repo: no newlines or terminal escapes."""
    return "".join(c if c.isprintable() else "?" for c in text)[:300]


def _repo_top(cwd):
    """The folder git will find as the top of the repo holding `cwd`, found by looking for `.git` and not by asking
    git, which answers only for a folder already listed as safe. Without one it is `cwd`, for git to refuse.

    Raises OSError when `cwd` is not a folder that can be read, or when it cannot be told whether a folder on the way
    up holds a repo: going on to a parent repo then would answer for the wrong tree."""
    if not stat.S_ISDIR(os.stat(cwd).st_mode):
        raise NotADirectoryError(errno.ENOTDIR, os.strerror(errno.ENOTDIR), cwd)
    start = path = os.path.realpath(cwd)
    while True:
        dot = os.path.join(path, ".git")
        try:
            if not stat.S_ISREG(os.stat(dot).st_mode):
                os.lstat(os.path.join(dot, "HEAD"))
            return path
        except (FileNotFoundError, NotADirectoryError):
            pass            # no .git, or one without a HEAD, which is not a repo: git looks further up too
        parent = os.path.dirname(path)
        if parent == path:
            return start
        path = parent


class _TreeGit:
    """Read-only git calls in one repo that may belong to another account, all within one deadline.

    worktree._wt_argv trusts exactly this folder and turns off hooks and fsmonitor. Two more ways lead from a
    repo's own config to a program during a status, and are closed here: a lazy fetch of a missing object (a remote
    helper or ssh command), and filter drivers (`status` pipes a file through its clean filter). Drivers set in this
    account's global or system config, such as git-lfs, keep working unless the repo's config sets them too."""

    def __init__(self, top, deadline):
        self.top, self.deadline = top, deadline
        # No optional locks: a refreshed index would belong to this account. The ceiling keeps git from settling on
        # a parent repo. LC_ALL: status() reads the messages.
        self.env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_CEILING_DIRECTORIES=os.path.dirname(top),
                        GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="none", LC_ALL="C", EPH_GIT_EMPTY="")
        self.no_filters = self._no_repo_filters()
        self._worktrees = None                          # has_worktree() reads the list when it first needs it

    def run(self, *args, ok=(0,)):
        r = subprocess.run(worktree._wt_argv(self.top, *args), env=self.env, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=max(0.0, self.deadline - time.monotonic()), check=False)
        if r.returncode not in ok:
            lines = _lines(r.stderr)
            raise _GitFailed(next((x for x in lines if x.startswith(("fatal:", "error:"))),
                                  lines[0] if lines else "exit status %d" % r.returncode))
        return r

    def _no_repo_filters(self):
        """Options that empty every filter driver the repo's own config (or a file it includes) sets."""
        out = self.run("config", "--show-scope", "--name-only", "-z", "--get-regexp", r"^filter\.", ok=(0, 1)).stdout
        fields = os.fsdecode(out).split("\0")
        drivers = {key.rpartition(".")[0] for scope, key in zip(fields[::2], fields[1::2])
                   if scope not in ("global", "system")}
        # --config-env, because `-c` would split a driver name that has an "=" in it. Empty `required` is false.
        return ["--config-env=%s.%s=EPH_GIT_EMPTY" % (driver, var)
                for driver in sorted(drivers) for var in ("clean", "process", "required")]

    def status(self):
        """[(XY, path)] as `git status --porcelain` lists them. A rename or copy gives its new path."""
        # --untracked-files=all overrides status.showUntrackedFiles=no, which would otherwise hide untracked work.
        # Git would check a submodule under that submodule's config: _unsaved_path does it instead.
        r = self.run(*self.no_filters, "status", "--porcelain", "-z", "--untracked-files=all",
                     "--ignore-submodules=dirty")
        # Git skips what it has no permission to look into, says so and still exits 0. A config, ignore or attributes
        # file it cannot read ("unable to access") hides no work.
        unseen = [x for x in _lines(r.stderr) if not x.startswith("warning: unable to access")]
        if unseen:
            raise _GitFailed(unseen[0])
        fields = iter(r.stdout.split(b"\0")[:-1])
        entries = []
        for field in fields:
            entries.append((field[:2].decode("ascii"), os.fsdecode(field[3:])))
            if b"R" in field[:2] or b"C" in field[:2]:
                next(fields, None)                      # the old path
        return entries

    def root(self):
        """The folder status paths are relative to: `top`, unless the repo sets core.worktree."""
        return os.fsdecode(self.run("rev-parse", "--show-toplevel").stdout)[:-1]

    def submodules(self):
        """The paths of the submodules in the index."""
        out = os.fsdecode(self.run("ls-files", "--stage", "-z").stdout)
        return [entry.partition("\t")[2] for entry in out.split("\0") if entry.startswith("160000 ")]

    def has_worktree(self, path):
        """True when the folder at the real path `path` is a linked worktree of this repo. This repo's own list must
        name it, since anyone can write a `.git` file. The folder must also still be that worktree: a clone put in
        its place stays listed, and a core.worktree of its own would have git look at another folder."""
        if self._worktrees is None:
            out = os.fsdecode(self.run("worktree", "list", "--porcelain", "-z").stdout)
            self._worktrees = {os.path.realpath(field[len("worktree "):]) for field in out.split("\0")
                               if field.startswith("worktree ")}
        if path not in self._worktrees:
            return False
        common = os.fsdecode(self.run("rev-parse", "--git-common-dir").stdout)[:-1]
        linked = _TreeGit(path, self.deadline)
        git_dir = os.fsdecode(linked.run("rev-parse", "--absolute-git-dir").stdout)[:-1]
        return (os.path.dirname(os.path.realpath(git_dir))
                == os.path.join(os.path.realpath(os.path.join(self.top, common)), "worktrees")
                and os.path.realpath(linked.root()) == path)


def _lines(stderr):
    return [x.strip() for x in os.fsdecode(stderr).splitlines() if x.strip()]


def _unsaved_path(top, deadline, untracked_s, now, seen, ignore=()):
    """The first path with unsaved work in the repo at `top`, its submodules or the linked worktrees that its status
    lists, or None when there is none. `seen` collects the folders looked at, so no worktree leads back to one."""
    seen.add(top)
    git = _TreeGit(top, deadline)
    entries = [(xy, path) for xy, path in git.status() if not (path in ignore and xy in _CONTENT_CHANGES)]
    root = git.root()
    for xy, path in entries:
        if time.monotonic() >= deadline:
            raise TimeoutError()
        if xy == "??" and path.endswith("/"):         # a nested repo: git lists every other file by itself
            nested = os.path.realpath(os.path.join(root, path))
            if nested not in seen and git.has_worktree(nested):
                found = _unsaved_path(nested, deadline, 0, now, seen)
                if found is None:
                    continue
                return os.path.join(path, found)
        if xy != "??" or untracked_s <= 0 or not _old_file(os.path.join(root, path), now, untracked_s):
            return path
    for path in git.submodules():
        sub = os.path.join(root, path)
        try:
            os.lstat(os.path.join(sub, ".git"))
        except (FileNotFoundError, NotADirectoryError):
            continue                                    # not checked out: it holds no work
        # The untracked window and the ignored names are for the agent's own repo, not for the ones inside it.
        found = _unsaved_path(os.path.realpath(sub), deadline, 0, now, seen)
        if found is not None:
            return os.path.join(path, found)
    return None


def _old_file(path, now, age_s):
    """True when `path` is a readable file (or a symlink, judged as itself) last changed more than age_s ago. The
    inode change time counts as well as the modification time, so a new file carrying an old date (`cp -p`, an
    unpacked archive) is not old. A directory, which is how git lists an untracked nested repo, is never old."""
    try:
        st = os.lstat(path)
        if stat.S_ISDIR(st.st_mode) or not (stat.S_ISLNK(st.st_mode) or os.access(path, os.R_OK)):
            return False
    except OSError:
        return False
    return now - max(st.st_mtime, st.st_ctime) > age_s


# ---- clean tree and in-flight work, asked of a row's own command ----
def _tree_cmd_argv(command, untracked_s, ignore):
    """A row's `tree_cmd` with the watcher's settings appended, as fleetctl/tree_check.py reads them."""
    return (shlex.split(command) + ["--timeout-s=%r" % DEFAULT_GIT_TIMEOUT_S, "--untracked-s=%r" % untracked_s]
            + ["--ignore=" + name for name in ignore])


def _parse_answer(raw, what, verdict):
    """The TreeCheck in a command's output: `verdict` of its one line of JSON."""
    text = raw.decode("utf-8", "replace")
    if not text.strip():
        return TreeCheck(False, "the %s check printed nothing" % what)
    if "\n" in (text[:-1] if text.endswith("\n") else text):
        return TreeCheck(False, "the %s check printed more than one line" % what)
    try:
        doc = json.loads(text)
    except (ValueError, RecursionError):
        return TreeCheck(False, "the %s check's output is not JSON" % what)
    return verdict(doc)


def _inflight_verdict(doc):
    """The TreeCheck in fleetctl/inflight_check.py's answer. Clean only for the state `clear`."""
    if (not isinstance(doc, dict) or doc.get("state") not in inflight_check.STATES
            or not isinstance(doc.get("reason"), str)):
        return TreeCheck(False, "the in-flight check's answer has no known `state` with a `reason` text")
    if doc["state"] == inflight_check.CLEAR:
        return TreeCheck(True, "")
    return TreeCheck(False, _printable(doc["reason"]) or "the in-flight check gave no reason")


def _tree_verdict(doc):
    """The TreeCheck in fleetctl/tree_check.py's answer. Clean only when `clean` is exactly true."""
    if not isinstance(doc, dict) or type(doc.get("clean")) is not bool or not isinstance(doc.get("reason"), str):
        return TreeCheck(False, "the tree check's answer has no true or false `clean` with a `reason` text")
    if doc["clean"]:
        return TreeCheck(True, "")
    return TreeCheck(False, _printable(doc["reason"]) or "the tree check gave no reason")


class _CommandCheck:
    """One run of a row's `tree_cmd` or `inflight_cmd`, on its own thread. The sweep cannot run it itself: the broker
    often may not kill a sudo child that is past its time, and waiting for that child to exit has no end. The answer
    is there at the time limit at the latest; the thread then stays until the child is gone, and `stuck` is true
    until then. `what` names the check in messages, `verdict` turns its JSON into a TreeCheck."""

    def __init__(self, argv, what, verdict):
        self.what, self.verdict = what, verdict
        self.answer, self.answered = None, threading.Event()
        self.stuck = self.timed_out = self.slow = self.reported = False
        threading.Thread(target=self._run, args=(argv,), name="fleetctl-%s-check" % what, daemon=True).start()

    def _run(self, argv):
        started = time.monotonic()
        proc = None
        try:
            # From "/", like the account launcher: Popen would chdir as this account, before sudo.
            proc = subprocess.Popen(argv, cwd="/", stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL)
            answer = self._read(proc, started + TREE_CMD_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            self.timed_out = True
            answer = TreeCheck(False, "the %s check timed out after %gs" % (self.what, TREE_CMD_TIMEOUT_S))
        except Exception as e:                          # whatever it is, the sweep must get an answer
            answer = TreeCheck(False, "the %s check could not be run: %s" % (self.what, _printable(str(e))))
        self.slow = not self.timed_out and time.monotonic() - started > TREE_CMD_WAIT_S
        self.stuck = proc is not None and proc.poll() is None
        self.answer = answer
        self.answered.set()
        if proc is not None:
            proc.stdout.close()
            try:
                proc.kill()
            except OSError:
                pass                                    # another account's process: it has to end by itself
            proc.wait()
            self.stuck = False

    def _read(self, proc, deadline):
        """The TreeCheck from a running child. Raises TimeoutExpired at `deadline`."""
        raw = b""
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(proc.args, TREE_CMD_TIMEOUT_S)
                exited = proc.poll() is not None
                if selector.select(0 if exited else min(remaining, 0.1)):
                    chunk = os.read(proc.stdout.fileno(), 4096)
                    if not chunk:
                        break
                    raw += chunk
                    if len(raw) > TREE_CMD_LIMIT:
                        return TreeCheck(False, "the %s check printed more than %d bytes"
                                         % (self.what, TREE_CMD_LIMIT))
                elif exited:
                    break                               # a detached child can keep the pipe open
        code = proc.wait(timeout=max(0.0, deadline - time.monotonic()))
        if code != 0:
            return TreeCheck(False, "the %s check failed with exit status %d" % (self.what, code))
        return _parse_answer(raw, self.what, self.verdict)


# ---- liveness ----
def session_alive(runtime, row, now):
    """The supervisor's own liveness check for one row: True alive, False clearly absent, None could not tell."""
    return drivers.driver_for(row, runtime).alive(row, now)


# ---- the watcher ----
class ContextWatcher:
    """The context sweep. `loader` has load() (RegistryLoader: this host's rows), `source` is a ContextSource,
    `floors` has load() and for_name(name, table) (FloorsLoader).

    `bus` (a fleetctl Bus, send only) carries the ceiling nudge; None means no nudges. `clear(name)` starts one
    force-clear (the clear driver's path) and `observe(name)` returns the pane's Classification; with either None
    there are no force-clears. A force-clear is only retried when `clear` returned a fleetctl.clear.Attempt that ended
    in a refusal; the retry is `clear(name, retry=True)`. `tree_clean(row)` says whether the agent's work is all
    saved, as a TreeCheck or a plain bool; the default is git_tree_clean on the row's cwd with `untracked_s` and
    `ignore_files`. A row with `tree_cmd` is asked through that command instead. With `inflight` on, a force-clear also
    needs the answer that nothing is in flight, and `page(text, subject)` reports a long hold (True when delivered; None: only logged).
    `alive(row, now)` is True, False or None (cannot tell) for the agent's session; without it an unreadable agent
    is never logged. `verbs` (the clear driver's VerbRouter) gets the `context-check` word while the watcher runs.
    `leased_limits` (leased.Limits) are the limits of every leased agent, and `folder(row)` is the folder one works in, or
    None when that can't be told."""

    def __init__(self, loader, source, floors, bus=None, clear=None, observe=None, tree_clean=None,
                 nudge=DEFAULT_NUDGE, idle_s=DEFAULT_IDLE_S, period=DEFAULT_PERIOD_S, host="", clock=time.time,
                 untracked_s=DEFAULT_UNTRACKED_S, alive=None, ignore_files=(), inflight=False, page=None,
                 verbs=None, retry_s=0, urgent_tokens=0, churn_s=0, renudge_tokens=0, dry_run=False,
                 leased_limits=None, folder=None):
        self.loader = loader
        self.source = source
        self.floors = floors
        self.bus = bus
        self.clear = clear
        self.observe = observe
        self.untracked_s = float(untracked_s)
        self.ignore_files = tuple(ignore_files)
        self.tree_clean = tree_clean or (lambda row: git_tree_clean(row.get("cwd"), untracked_s=self.untracked_s,
                                                                    ignore=self.ignore_files))
        self.alive = alive
        self.inflight = inflight
        self.page = None if dry_run else page
        self.verbs = verbs
        self.retry_s = float(retry_s)                   # this and the next three: 0 is off
        self.urgent_tokens = urgent_tokens
        self.churn_s = float(churn_s)
        self.renudge_tokens = renudge_tokens
        self.dry_run = dry_run
        self.leased_limits = leased_limits
        self.folder = folder or (lambda row: None)
        self.nudge = nudge
        self.idle_s = float(idle_s)
        self.period = float(period)
        self.host = host
        self.clock = clock
        self._state = {}            # name -> what is remembered about the agent (the keys are in _sweep_row)
        self._unread = {}           # name -> {"since", "logged"} while the agent cannot be read
        self._tree_checks = {}      # name -> its last _CommandCheck
        self._inflight_checks = {}  # the same, for inflight_cmd
        self._status = {}
        self._stop = threading.Event()
        self._thread = None

    # ---- lifecycle ----
    def start(self):
        self._thread = threading.Thread(target=self._loop, name="fleetctl-context", daemon=True)
        self._thread.start()
        if self.verbs is not None and self.bus is not None:
            self.verbs.register(CHECK_VERB, self.answer_check, min_interval_s=CHECK_INTERVAL_S)

    def stop(self):
        if self.verbs is not None:
            self.verbs.unregister(CHECK_VERB)
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def _loop(self):
        while not self._stop.wait(self.period):
            try:
                self.sweep()
            except Exception as e:                       # a sweep bug must never kill the thread
                log.exception("fleetctl context sweep error: %s", e)

    def status(self):
        """The last sweep's status (a dict; {} before the first sweep)."""
        return self._status

    # ---- the context-check request ----
    def answer_check(self, name):
        """DM the agent its own context size, read now, with its floor and ceiling. It changes nothing the sweep uses."""
        row = {"name": name}
        if self.leased_limits is not None:
            row = next((r for r in self.loader.load() if r["name"] == name), row)
        reading, limits = self.source.read(name), self._limits(row)
        text = ("Your context size can't be read right now." if reading is None
                else "Your context is at %d tokens." % reading.tokens)
        text += (" No floor or ceiling is set for you." if limits is None
                 else " Your floor is %d and your ceiling is %d." % limits)
        if self.bus.send_dm(name, text) is not True:
            log.warning("fleetctl context: the context-check answer to %s was not delivered", name)

    def _limits(self, row, table=None):
        """The row's Floors, or None: the agent is not watched."""
        if not leased.is_leased(row):
            return self.floors.for_name(row["name"], table)
        return self.leased_limits and Floors(self.leased_limits.floor, self.leased_limits.ceiling)

    def _idle_s(self, row):
        return self.leased_limits.idle_s if leased.is_leased(row) else self.idle_s

    # ---- the sweep ----
    def sweep(self, now=None):
        now = self.clock() if now is None else now
        table = self.floors.load()
        agents = {}
        names = set()
        for row in self.loader.load():
            name = row["name"]
            names.add(name)
            try:
                agents[name] = self._sweep_row(row, table, now)
            except Exception as e:                       # one row's bug must not cost the other rows
                log.exception("fleetctl context: %s failed: %s", name, e)
                self._forget_idle(name)                  # unobserved, so the idle clock cannot vouch for this gap
                agents[name] = {"state": "error", "error": str(e)}
        for gone in set(self._state) - names:
            self._state.pop(gone, None)
        for gone in set(self._unread) - names:
            self._unread.pop(gone, None)
        for checks in (self._tree_checks, self._inflight_checks):
            for gone in set(checks) - names:
                if checks[gone].answered.is_set() and not checks[gone].stuck:
                    del checks[gone]            # else kept, so a row that comes back gets no second child
        self._status = {"updated_at": now, "host": self.host, "agents": agents}
        return self._status

    def _sweep_row(self, row, table, now):
        name = row["name"]
        if row.get("stood_down") is True:
            self._state.pop(name, None)
            self._unread.pop(name, None)
            return {"state": "stood_down"}
        limits = self._limits(row, table)
        if limits is None:
            self._state.pop(name, None)
            self._unread.pop(name, None)
            return {"state": "unmanaged"}
        reading = self.source.read(name)
        if reading is None:
            self._forget_idle(name)     # it may have worked unseen; a later idle reading starts a fresh interval
            self._note_unreadable(name, row, now)
            return {"state": "unknown", "floor": limits.floor, "ceiling": limits.ceiling}
        self._note_readable(name, now)
        out = {"tokens": reading.tokens, "floor": limits.floor, "ceiling": limits.ceiling}
        st = self._state.setdefault(name, {"nudged": False, "cleared": False, "idle_since": None, "tokens": None,
                                           "held": None, "held_at": None, "paged": False,
                                           "pane_held": None,       # the last logged reason of a pane not idle
                                           "nudged_at": 0,          # the token count the next nudge counts from
                                           "ceiling_since": None,   # above the ceiling without a break since then
                                           "attempt": None, "refused_at": None})        # the last force-clear
        changed = st["tokens"] != reading.tokens
        st["tokens"] = reading.tokens
        if reading.tokens < limits.ceiling:
            st["ceiling_since"] = None
        elif st["ceiling_since"] is None:
            st["ceiling_since"] = now
        if reading.tokens < limits.floor:
            st.update(nudged=False, cleared=False, idle_since=None, held=None, pane_held=None, attempt=None,
                      refused_at=None)
            return dict(out, state="below_floor")
        if self._force_clear(name, row, st, changed, limits, now):
            return dict(out, state="would_force_clear" if self.dry_run else "force_cleared")
        st["nudged_at"] = min(st["nudged_at"], reading.tokens)      # it shrank: growth counts from here
        due = not st["nudged"] or 0 < self.renudge_tokens <= reading.tokens - st["nudged_at"]
        if reading.tokens >= limits.ceiling and due and self.bus is not None:
            if self._send_nudge(name, reading.tokens, limits):
                st.update(nudged=True, nudged_at=reading.tokens)
                return dict(out, state="would_nudge" if self.dry_run else "nudged")
        return dict(out, state="above_ceiling" if reading.tokens >= limits.ceiling else "above_floor")

    def _note_unreadable(self, name, row, now):
        """Log once when an alive agent has been unreadable for UNREADABLE_LOG_S. A dead session restarts the time;
        one whose liveness cannot be told keeps it running but is not logged. Once logged, nothing more is checked
        or said until the agent reads again."""
        entry = self._unread.setdefault(name, {"since": now, "logged": False})
        if entry["logged"] or self.alive is None:
            return
        try:
            alive = self.alive(row, now)
        except Exception as e:                          # the check is only for the log: treat it as cannot tell
            log.warning("fleetctl context: checking whether %s is alive failed (%s)", name, type(e).__name__)
            alive = None
        if alive is False:
            self._unread.pop(name, None)
        elif alive and now - entry["since"] >= UNREADABLE_LOG_S:
            entry["logged"] = True
            log.warning("fleetctl context: %s has been unreadable for %d min while its session is alive",
                        name, (now - entry["since"]) // 60)

    def _note_readable(self, name, now):
        entry = self._unread.pop(name, None)
        if entry is not None and entry["logged"]:
            log.info("fleetctl context: %s is readable again after %d min", name, (now - entry["since"]) // 60)

    def _forget_idle(self, name):
        """Restart the agent's idle clock, and its time above the ceiling, after a sweep that could not see it. The
        one-shot nudged/cleared flags stay as they are: only a reading below the floor re-arms them."""
        st = self._state.get(name)
        if st is not None:
            st["idle_since"] = st["ceiling_since"] = None

    def _refused(self, st, now):
        """True when the last force-clear is known to have been refused and may be tried again some time."""
        result = getattr(st["attempt"], "result", None)
        if self.retry_s <= 0 or result is None or result.ok:
            return False
        if st["refused_at"] is None:
            st["refused_at"] = now
        return True

    def _rule(self, row, st, limits, now):
        """The rule that allows a force-clear of an agent that is idle now, or None: it has to sit idle longer."""
        if now - st["idle_since"] >= self._idle_s(row):
            return "idle"
        if leased.is_leased(row):
            return None
        if self.urgent_tokens > 0 and st["tokens"] >= limits.ceiling + self.urgent_tokens:
            return "urgent"
        if self.churn_s > 0 and st["ceiling_since"] is not None and now - st["ceiling_since"] >= self.churn_s:
            return "churn"
        return None

    def _force_clear(self, name, row, st, changed, limits, now):
        """True when this sweep started a force-clear: one per climb, and one more after each refusal with retry_s."""
        if self.clear is None or self.observe is None or (st["cleared"] and not self._refused(st, now)):
            return False
        if leased.is_leased(row) and st["tokens"] < limits.ceiling:
            st["idle_since"] = None                     # its idle time only counts past the ceiling
            return False
        pane = self.observe(name)
        if pane.state != IDLE:
            st["idle_since"] = None                     # busy, a dialog, unsent text: not idle, start over
            if st["ceiling_since"] is not None and now - st["ceiling_since"] > NOT_IDLE_LOG_S:
                self._note_held(name, st, "its pane reads %s" % pane.state, now, idle=False)
            return False
        if st["idle_since"] is None or changed:
            st["idle_since"] = now                      # idle now, or it did something since the last sweep
        if st["cleared"] and now - st["refused_at"] < self.retry_s:
            return False
        rule = self._rule(row, st, limits, now)
        if rule is None:
            return False
        if leased.is_leased(row):
            cwd = self.folder(row)
            if not cwd or not os.path.isabs(cwd):
                self._note_held(name, st, "its working folder can't be told", now)
                return False
            row = leased.with_folder(row, cwd)
        tree = self._command_tree(row) if "tree_cmd" in row else self.tree_clean(row)
        if tree is None:
            return False                                # the command has not answered yet: the next sweep asks again
        if not tree:
            self._note_held(name, st, getattr(tree, "reason", "") or "its tree is not clean", now)
            return False
        if self.inflight or leased.is_leased(row):
            flight = self._inflight(row, now)
            if flight is None:
                return False                            # as above
            if not flight:
                self._note_held(name, st, flight.reason, now)
                self._page_held(name, st, now)
                return False
        retry = st["cleared"]
        # One attempt: a refusal is paged by the driver and only retried with retry_s. The agent is not watched while
        # the attempt runs, so a retry needs a fresh idle clock.
        st.update(cleared=True, idle_since=None, attempt=None, refused_at=None)
        if self.dry_run:
            log.info("fleetctl context: dry run: the %s rule would force-clear %s at %d tokens", rule, name,
                     st["tokens"])
            return True
        log.info("fleetctl context: %s is idle above its floor with a clean tree, force-clearing (%s rule%s)", name,
                 rule, ", again after a refusal" if retry else "")
        st["attempt"] = self.clear(name, retry=True) if retry else self.clear(name)
        return True

    def _note_held(self, name, st, reason, now, idle=True):
        """Log why an agent is not force-cleared: once until the reason changes, not on every sweep. The reason of one
        that is not idle is kept apart, so a busy spell does not restart the time _page_held counts."""
        if not idle:
            if reason != st["pane_held"]:
                st["pane_held"] = reason
                log.warning("fleetctl context: %s has been above its ceiling for %d min but not force-cleared: %s",
                            name, (now - st["ceiling_since"]) // 60, reason)
        elif reason != st["held"]:
            st.update(held=reason, held_at=now, paged=False)
            log.warning("fleetctl context: %s is idle above its floor but not force-cleared: %s", name, reason)

    def _page_held(self, name, st, now):
        """Page once when the same in-flight hold has lasted HOLD_PAGE_S. An undelivered page is sent again."""
        if st["paged"] or self.page is None or now - st["held_at"] < HOLD_PAGE_S:
            return
        try:
            st["paged"] = self.page("fleetctl context: %s is above its floor and has not been force-cleared for %d h: %s"
                                    % (name, (now - st["held_at"]) // 3600, st["held"]), "context:" + name) is True
        except Exception as e:                          # paging must not cost the sweep
            log.warning("fleetctl context: page for %s raised (%s)", name, type(e).__name__)

    def _inflight(self, row, now):
        """Whether nothing is in flight for the row's agent, as a TreeCheck, or None when there is no answer yet."""
        harness, idle_s = drivers.harness_of(row), self._idle_s(row)
        if "inflight_cmd" in row:
            argv = shlex.split(row["inflight_cmd"]) + ["--idle-s=%r" % idle_s, "--harness=" + harness]
            return self._ask(self._inflight_checks, row["name"], argv, "in-flight", _inflight_verdict)
        if harness == inflight_check.CLAUDE_CODE and ("run_as" in row or "tmux_cmd" in row):
            # This account's own session files could answer for the wrong agent.
            return TreeCheck(False, "it runs under its own account and its row has no inflight_cmd")
        return _inflight_verdict(inflight_check.check(row["cwd"], idle_s, harness,
                                                      (row.get("env") or {}).get("CLAUDE_CONFIG_DIR"), now))

    def _command_tree(self, row):
        """The TreeCheck of the row's `tree_cmd`, or None when there is no answer yet."""
        return self._ask(self._tree_checks, row["name"],
                         _tree_cmd_argv(row["tree_cmd"], self.untracked_s, self.ignore_files), "tree", _tree_verdict)

    @staticmethod
    def _ask(checks, name, argv, what, verdict):
        """The TreeCheck from running a row's command, or None when there is no answer yet. `checks` holds the last
        _CommandCheck of this kind for each agent.

        The sweep waits only TREE_CMD_WAIT_S, so a command that hangs does not hold up the other agents, and it starts
        no second one while the first still runs. An answer that comes later is not used, because the agent may have
        worked since: the next sweep runs the command again and, now that it is known to be slow but to answer, waits
        for it. Only a time-out is reported late."""
        last = checks.get(name)
        if last is not None:
            if not last.answered.is_set():
                return None
            if last.stuck or (last.timed_out and not last.reported):
                last.reported = True
                return last.answer                      # never a clean one: that takes a child that has exited
        check = checks[name] = _CommandCheck(argv, what, verdict)
        slow = last is not None and last.slow
        if not check.answered.wait(TREE_CMD_TIMEOUT_S + 1 if slow else TREE_CMD_WAIT_S):
            return None
        check.reported = True
        return check.answer

    def _send_nudge(self, name, tokens, limits):
        """True when the nudge was delivered (or, in a dry run, logged)."""
        if self.dry_run:
            log.info("fleetctl context: dry run: %s is at %d tokens (ceiling %d) and would be nudged", name, tokens,
                     limits.ceiling)
            return True
        text = (self.nudge.replace("{name}", name).replace("{tokens}", str(tokens))
                .replace("{floor}", str(limits.floor)).replace("{ceiling}", str(limits.ceiling)))
        try:
            ok = self.bus.send_dm(name, text) is True
        except Exception as e:
            log.warning("fleetctl context: nudge to %s raised: %s", name, e)
            ok = False
        if ok:
            log.info("fleetctl context: %s is at %d tokens (ceiling %d), nudged", name, tokens, limits.ceiling)
        else:
            log.warning("fleetctl context: nudge to %s was not delivered, trying again next sweep", name)
        return ok


# ---- config ----
def enabled(key="FLEETCTL_CONTEXT"):
    return os.environ.get(key, "").strip().lower() in _TRUE


def _num(key, default, minimum):
    raw = os.environ.get(key, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        value = None
    if value is None or not math.isfinite(value) or value < minimum:
        log.error("fleetctl config: %s=%r is not a number >= %s, using %s", key, raw, minimum, default)
        return default
    return value


def _leased_limits():
    """The leased.Limits from the settings, or None when leased agents are off."""
    if leased.from_env() is None:
        return None
    floor = int(_num("FLEETCTL_LEASED_FLOOR", leased.DEFAULT_FLOOR, 0))
    ceiling = int(_num("FLEETCTL_LEASED_CEILING", leased.DEFAULT_CEILING, 0))
    if floor > ceiling:
        log.error("fleetctl config: FLEETCTL_LEASED_FLOOR=%d is above FLEETCTL_LEASED_CEILING=%d, using %d and %d", floor,
                  ceiling, leased.DEFAULT_FLOOR, leased.DEFAULT_CEILING)
        floor, ceiling = leased.DEFAULT_FLOOR, leased.DEFAULT_CEILING
    return leased.Limits(floor, ceiling, _num("FLEETCTL_LEASED_IDLE_S", leased.DEFAULT_IDLE_S, 0))


def _pane_folder(runtime, row):
    facts = runtime_for(runtime, row).pane_facts(row["name"])
    return None if facts is None else facts.path


def _ignore_files():
    """FLEETCTL_CONTEXT_IGNORE_FILES: comma-separated file names relative to the repo's top folder."""
    names = []
    for raw in os.environ.get("FLEETCTL_CONTEXT_IGNORE_FILES", "").split(","):
        if not raw.strip():
            continue
        name = os.path.normpath(raw.strip())
        if os.path.isabs(name) or name.split(os.sep)[0] in (".", ".."):
            log.error("fleetctl config: FLEETCTL_CONTEXT_IGNORE_FILES: %r is not a file name relative to the repo's "
                      "top folder, leaving it out", raw.strip())
            continue
        names.append(name)
    return tuple(names)


def floors_path():
    path = os.environ.get("FLEETCTL_CONTEXT_FLOORS_PATH", "").strip()
    if path:
        return path
    import config_paths
    return os.path.join(config_paths.config_dir(), DEFAULT_FLOORS_NAME)


def from_env(clear_driver=None, runtime=None, bus_factory=None):
    """The configured ContextWatcher, or None when FLEETCTL_CONTEXT is off (the default) or the config is invalid.
    Not started: call start(). `clear_driver` is the running ClearDriver (fleetctl.clear); without one there are
    nudges only. `bus_factory(known_names)` builds the send-only nudge bus (default fleetctl.bus.from_env)."""
    if not enabled():
        return None
    import fleetctl
    from fleetctl import supervise
    loader = RegistryLoader(pool=leased.from_env)
    try:
        if runtime is None:
            runtime = clear_driver.runtime if clear_driver is not None else fleetctl.session_runtime_from_env()
        pane_regex = os.environ.get("FLEETCTL_CONTEXT_PANE_REGEX", "").strip() or DEFAULT_PANE_REGEX
        source = RegistryContextSource(loader, drivers.context_sources(loader, runtime, pane_regex))
    except (ValueError, re.error) as e:
        log.error("fleetctl config: %s, context watcher disabled", e)
        return None
    if bus_factory is None:
        from fleetctl import bus as _bus
        bus_factory = _bus.from_env
    bus = bus_factory(supervise._all_registry_names)    # send only: never started, so it admits no sender
    if bus is None:
        log.error("fleetctl config: FLEETCTL_CONTEXT is on but no bus is configured (FLEETCTL_BUS), no nudges")
    clear = observe = page = verbs = None
    if clear_driver is not None:
        page = clear_driver.page_sink.escalate
        clear = clear_driver.force
        observe = clear_driver.observe
        verbs = clear_driver.verbs
    else:
        log.error("fleetctl config: FLEETCTL_CONTEXT is on but the clear driver is off (FLEETCTL_CLEAR), "
                  "no force-clears")
    nudge = os.environ.get("FLEETCTL_CONTEXT_NUDGE", "").strip() or DEFAULT_NUDGE
    return ContextWatcher(loader, source, FloorsLoader(floors_path()), bus=bus, clear=clear,
                          observe=observe, nudge=nudge,
                          idle_s=_num("FLEETCTL_CONTEXT_IDLE_S", DEFAULT_IDLE_S, 0),
                          period=_num("FLEETCTL_CONTEXT_PERIOD_S", DEFAULT_PERIOD_S, 1),
                          host=os.environ.get("BROKER_HOST", "").strip(),
                          untracked_s=_num("FLEETCTL_CONTEXT_UNTRACKED_S", DEFAULT_UNTRACKED_S, 0),
                          alive=lambda row, now: session_alive(runtime, row, now), ignore_files=_ignore_files(),
                          inflight=enabled("FLEETCTL_CONTEXT_INFLIGHT"), page=page, verbs=verbs,
                          retry_s=_num("FLEETCTL_CONTEXT_RETRY_S", 0, 0),
                          urgent_tokens=_num("FLEETCTL_CONTEXT_URGENT_TOKENS", 0, 0),
                          churn_s=_num("FLEETCTL_CONTEXT_CHURN_S", 0, 0),
                          renudge_tokens=_num("FLEETCTL_CONTEXT_RENUDGE_TOKENS", 0, 0),
                          dry_run=enabled("FLEETCTL_CONTEXT_DRY_RUN"), leased_limits=_leased_limits(),
                          folder=lambda row: _pane_folder(runtime, row))


def start_from_env(clear_driver=None):
    """Build and start the context watcher when enabled. Returns it, or None (off, or misconfigured)."""
    watcher = from_env(clear_driver)
    if watcher is not None:
        watcher.start()
        log.info("fleetctl context watcher started (period %.0fs)", watcher.period)
    return watcher

"""fleetctl/context.py: the context watcher. Reads how full each agent's context is and acts at two thresholds.

Two pieces:

- A `ContextSource` answers "how many tokens is this agent's context holding?" for a registry name.
  `RegistryContextSource` selects per-row sources. `PaneRegexContextSource` reads the Claude Code pane and matches a
  configurable regex against the bottom lines, by default the claude-hud status line (`Context 45% (90k/200k)`).
  Codex uses fresh status.json tokens/window, not cumulative rollout usage. Another harness is a new subclass.
- A `ContextWatcher` sweeps this host's registry rows on a timer. Each agent's limits come from a floors file
  (`load_floors`): a FLOOR, below which nothing happens, and a CEILING.

V1 rules, per agent and sweep:

1. Below the floor: nothing, and the agent's nudge and force-clear are re-armed (its context went down, so a
   later climb gets one of each again).
2. Above the floor, the pane idle for at least idle_s with the same token count, and the agent's working tree
   clean: one force-clear through the clear driver's path (fleetctl/clear.py, the same gates, cooldown and pages
   as a `clear-request`). A busy pane, a dialog, a tree with uncommitted work or one that cannot be checked is
   left alone.
3. At or above the ceiling: one nudge DM to the agent over the fleetctl bus, asking it to save its state and send
   `clear-request`.

Each of the two actions happens at most once per climb above the floor; a force-clear that the clear driver
refuses is paged by the driver and not retried. An agent with no floors row, or a reading that cannot be had, is
left alone, and a sweep that cannot read or observe an agent restarts its idle clock (it may have worked unseen). Nothing read from a pane is typed anywhere: the force-clear types only the clear driver's fixed text.

Off by default: from_env() returns None unless FLEETCTL_CONTEXT is on. Settings are in docs/fleetctl.md.
"""
import abc
import collections
import logging
import math
import os
import re
import subprocess
import threading
import time

from fleetctl.panes import IDLE
from fleetctl.registry import RegistryLoader
from fleetctl.runtime import RowRoutedRuntime, runtime_for
from fleetctl import codex

log = logging.getLogger("eph-broker.fleetctl.context")

# The claude-hud status line: "Context 45% (90k/200k)", with an optional bar between the word and the percentage.
DEFAULT_PANE_REGEX = (r"Context\b[^\n(]*?(?:\d+(?:\.\d+)?%\s*)?"
                      r"\(\s*(?P<used>\d+(?:\.\d+)?\s*[kKmM]?)\s*/\s*(?P<limit>\d+(?:\.\d+)?\s*[kKmM]?)\s*\)")
DEFAULT_TAIL = 8
DEFAULT_PERIOD_S = 60.0
DEFAULT_IDLE_S = 600.0
DEFAULT_GIT_TIMEOUT_S = 10.0
DEFAULT_FLOORS_NAME = "context-floors.conf"
DEFAULT_NUDGE = ("Your context is at {tokens} tokens, past your ceiling of {ceiling}. Reach a clean stopping point, "
                 "save your state, then send clear-request.")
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


class RegistryContextSource(ContextSource):
    """Route by per-row harness. Extend sources with another ContextSource, without changing the watcher."""

    def __init__(self, loader, sources):
        self.loader, self.sources = loader, sources

    def read(self, name):
        row = next((r for r in self.loader.load() if r.get("name") == name), None)
        if row is None or row.get("stood_down") is True:
            return None
        source = self.sources.get(row.get("harness", "claude-code"))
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
def git_tree_clean(cwd, timeout_s=DEFAULT_GIT_TIMEOUT_S):
    """True only when `cwd` is a git work tree with nothing uncommitted (untracked files count, whatever the repo's
    status.showUntrackedFiles says). Anything else, a directory that is not a repo included, is False: a clear must
    never cost an agent work it has not saved."""
    if not cwd:
        return False
    try:
        # --untracked-files=all overrides status.showUntrackedFiles=no, which would otherwise hide untracked work.
        r = subprocess.run(["git", "-C", cwd, "status", "--porcelain", "--untracked-files=all"],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout_s, check=False)
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("fleetctl context: git status in %s failed: %s", cwd, e)
        return False
    return r.returncode == 0 and not r.stdout.strip()


# ---- the watcher ----
class ContextWatcher:
    """The context sweep. `loader` has load() (RegistryLoader: this host's rows), `source` is a ContextSource,
    `floors` has load() and for_name(name, table) (FloorsLoader).

    `bus` (a fleetctl Bus, send only) carries the ceiling nudge; None means no nudges. `clear(name)` starts one
    force-clear (the clear driver's path) and `observe(name)` returns the pane's Classification; with either None
    there are no force-clears. `tree_clean(row)` says whether the agent's work is all committed."""

    def __init__(self, loader, source, floors, bus=None, clear=None, observe=None, tree_clean=None,
                 nudge=DEFAULT_NUDGE, idle_s=DEFAULT_IDLE_S, period=DEFAULT_PERIOD_S, host="", clock=time.time):
        self.loader = loader
        self.source = source
        self.floors = floors
        self.bus = bus
        self.clear = clear
        self.observe = observe
        self.tree_clean = tree_clean or (lambda row: git_tree_clean(row.get("cwd")))
        self.nudge = nudge
        self.idle_s = float(idle_s)
        self.period = float(period)
        self.host = host
        self.clock = clock
        self._state = {}            # name -> {"nudged", "cleared", "idle_since", "tokens"}
        self._status = {}
        self._stop = threading.Event()
        self._thread = None

    # ---- lifecycle ----
    def start(self):
        self._thread = threading.Thread(target=self._loop, name="fleetctl-context", daemon=True)
        self._thread.start()

    def stop(self):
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
        self._status = {"updated_at": now, "host": self.host, "agents": agents}
        return self._status

    def _sweep_row(self, row, table, now):
        name = row["name"]
        if row.get("stood_down") is True:
            self._state.pop(name, None)
            return {"state": "stood_down"}
        limits = self.floors.for_name(name, table)
        if limits is None:
            self._state.pop(name, None)
            return {"state": "unmanaged"}
        reading = self.source.read(name)
        if reading is None:
            self._forget_idle(name)     # it may have worked unseen; a later idle reading starts a fresh interval
            return {"state": "unknown", "floor": limits.floor, "ceiling": limits.ceiling}
        out = {"tokens": reading.tokens, "floor": limits.floor, "ceiling": limits.ceiling}
        st = self._state.setdefault(name, {"nudged": False, "cleared": False, "idle_since": None, "tokens": None})
        changed = st["tokens"] != reading.tokens
        st["tokens"] = reading.tokens
        if reading.tokens < limits.floor:
            st.update(nudged=False, cleared=False, idle_since=None)
            return dict(out, state="below_floor")
        if self._force_clear(name, row, st, changed, now):
            return dict(out, state="force_cleared")
        if reading.tokens >= limits.ceiling and not st["nudged"] and self.bus is not None:
            st["nudged"] = self._send_nudge(name, reading.tokens, limits)
            if st["nudged"]:
                return dict(out, state="nudged")
        return dict(out, state="above_ceiling" if reading.tokens >= limits.ceiling else "above_floor")

    def _forget_idle(self, name):
        """Restart the agent's idle clock after a sweep that could not see it. The one-shot nudged/cleared flags
        stay as they are: only a reading below the floor re-arms them."""
        st = self._state.get(name)
        if st is not None:
            st["idle_since"] = None

    def _force_clear(self, name, row, st, changed, now):
        """True when this sweep started the agent's one force-clear."""
        if st["cleared"] or self.clear is None or self.observe is None:
            return False
        pane = self.observe(name)
        if pane.state != IDLE:
            st["idle_since"] = None                     # busy, a dialog, unsent text: not idle, start over
            return False
        if st["idle_since"] is None or changed:
            st["idle_since"] = now                      # idle now, or it did something since the last sweep
        if now - st["idle_since"] < self.idle_s:
            return False
        if not self.tree_clean(row):
            return False
        st["cleared"] = True                            # one attempt: a refusal is paged by the driver, not retried
        log.info("fleetctl context: %s is idle above its floor with a clean tree, force-clearing", name)
        self.clear(name)
        return True

    def _send_nudge(self, name, tokens, limits):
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
def enabled():
    return os.environ.get("FLEETCTL_CONTEXT", "").strip().lower() in _TRUE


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
    loader = RegistryLoader()
    try:
        if runtime is None:
            runtime = clear_driver.runtime if clear_driver is not None else fleetctl.session_runtime_from_env()
        # The pane source only knows a name: route it to that row's own session server.
        pane_source = PaneRegexContextSource(RowRoutedRuntime(runtime, loader.load), os.environ.get("FLEETCTL_CONTEXT_PANE_REGEX", "").strip()
                                             or DEFAULT_PANE_REGEX)
        source = RegistryContextSource(loader, {"claude-code": pane_source,
                                                "codex": CodexContextSource(loader, runtime)})
    except (ValueError, re.error) as e:
        log.error("fleetctl config: %s, context watcher disabled", e)
        return None
    if bus_factory is None:
        from fleetctl import bus as _bus
        bus_factory = _bus.from_env
    bus = bus_factory(supervise._all_registry_names)    # send only: never started, so it admits no sender
    if bus is None:
        log.error("fleetctl config: FLEETCTL_CONTEXT is on but no bus is configured (FLEETCTL_BUS), no nudges")
    clear = observe = None
    if clear_driver is not None:
        clear = lambda name: clear_driver.run(lambda: clear_driver.handle(name))   # noqa: E731
        observe = clear_driver.observe
    else:
        log.error("fleetctl config: FLEETCTL_CONTEXT is on but the clear driver is off (FLEETCTL_CLEAR), "
                  "no force-clears")
    nudge = os.environ.get("FLEETCTL_CONTEXT_NUDGE", "").strip() or DEFAULT_NUDGE
    return ContextWatcher(loader, source, FloorsLoader(floors_path()), bus=bus, clear=clear,
                          observe=observe, nudge=nudge,
                          idle_s=_num("FLEETCTL_CONTEXT_IDLE_S", DEFAULT_IDLE_S, 0),
                          period=_num("FLEETCTL_CONTEXT_PERIOD_S", DEFAULT_PERIOD_S, 1),
                          host=os.environ.get("BROKER_HOST", "").strip())


def start_from_env(clear_driver=None):
    """Build and start the context watcher when enabled. Returns it, or None (off, or misconfigured)."""
    watcher = from_env(clear_driver)
    if watcher is not None:
        watcher.start()
        log.info("fleetctl context watcher started (period %.0fs)", watcher.period)
    return watcher

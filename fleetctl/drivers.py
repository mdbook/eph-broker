"""fleetctl/drivers.py: what fleetctl knows about each harness, one RuntimeDriver class per harness.

driver_for(row, runtime) picks the driver by the row's `harness` key (default claude-code). The supervise loop and the
context watcher both ask it whether an agent is alive, and the watcher gets its context sources from it. A harness
with no class here gets SessionDriver: its session's existence is checked, and its context is never read.

A new harness is one class listed in DRIVERS. See docs/fleetctl.md, "Harness drivers".
"""
import abc

from fleetctl import codex, hermes
from fleetctl.runtime import RowRoutedRuntime, runtime_for

DEFAULT_HARNESS = "claude-code"


class RuntimeDriver(abc.ABC):
    """One harness. `runtime` is the configured SessionRuntime; a row's own server is found from it (runtime_for).

    `assume_alive` picks the answer for an ordinary row whose session server does not reply in time. The supervise
    loop sets it and gets True (has_session); the context watcher does not and gets None (session_state)."""

    harness = None      # the registry's `harness` value

    def __init__(self, runtime, assume_alive=False):
        self.runtime, self.assume_alive = runtime, assume_alive

    @abc.abstractmethod
    def alive(self, row, now):
        """True alive, False clearly absent, None could not tell. None must never cause a start."""

    @abc.abstractmethod
    def uses_session_server(self, row):
        """Whether the row's session lives on a server the broker may only join, so the supervise loop has to see
        that server up before it checks or spawns the row."""

    @abc.abstractmethod
    def context_source(self, loader, pane_regex):
        """A fleetctl.context.ContextSource for this harness's rows, or None when their context cannot be read.
        `loader` has load() (this host's rows), `pane_regex` is the configured status line pattern."""

    def kind(self, row):
        """What alive() asks, for messages: `session`, or another word when it is not the row's terminal session. The
        supervise loop reads a pane only for `session`."""
        return "session"


class SessionDriver(RuntimeDriver):
    """Session existence only. Used as it is for a harness this file does not know."""

    def alive(self, row, now):
        rt = runtime_for(self.runtime, row)
        # A run_as launcher has no duplicate guard of the runtime's, so "could not tell" must stay visible there.
        if self.assume_alive and not row.get("run_as"):
            return rt.has_session(row["name"])
        return rt.session_state(row["name"])

    def uses_session_server(self, row):
        return not row.get("run_as")                    # a run_as launcher owns its account's server

    def context_source(self, loader, pane_regex):
        return None


class ClaudeCodeDriver(SessionDriver):
    harness = "claude-code"

    def context_source(self, loader, pane_regex):
        from fleetctl import context                    # here, because context.py imports this module
        # The pane source only knows a name: route it to that row's own session server.
        return context.PaneRegexContextSource(RowRoutedRuntime(self.runtime, loader.load), pane_regex)


class CodexDriver(SessionDriver):
    """An ordinary row is a session like any other. With run_as the account's tmux is deliberately inaccessible, so
    codex-driver's socket and heartbeat answer instead."""
    harness = "codex"

    def alive(self, row, now):
        return codex.alive(row, now) if row.get("run_as") else super().alive(row, now)

    def context_source(self, loader, pane_regex):
        from fleetctl import context
        return context.CodexContextSource(loader, self.runtime)

    def kind(self, row):
        return "driver" if row.get("run_as") else "session"


class HermesDriver(RuntimeDriver):
    """A gateway service: it has no tmux session, with or without run_as."""
    harness = "hermes"

    def alive(self, row, now):
        return hermes.alive(row)

    def uses_session_server(self, row):
        return False

    def context_source(self, loader, pane_regex):
        from fleetctl import context
        return context.HermesContextSource(loader)

    def kind(self, row):
        return "gateway"


DRIVERS = {cls.harness: cls for cls in (ClaudeCodeDriver, CodexDriver, HermesDriver)}


def harness_of(row):
    return row.get("harness", DEFAULT_HARNESS)


def driver_for(row, runtime, assume_alive=False):
    """The RuntimeDriver for one registry row."""
    return DRIVERS.get(harness_of(row), SessionDriver)(runtime, assume_alive)


def context_sources(loader, runtime, pane_regex):
    """{harness: ContextSource} for every harness whose context can be read. Raises ValueError or re.error on a bad
    `pane_regex`."""
    sources = {name: cls(runtime).context_source(loader, pane_regex) for name, cls in DRIVERS.items()}
    return {name: source for name, source in sources.items() if source is not None}

"""fleetctl/runtime.py: the SessionRuntime interface the fleet control plane drives long-lived agent sessions through.

A session runtime owns named, long-lived terminal sessions: it can tell whether one exists, start one, stop one,
read its screen, type into it, and report a few facts about its pane. The supervisor (and later the pane
classifier) only ever talks to this interface, so a site can swap tmux for another multiplexer or a container
runtime without touching the control logic.

Two pieces of spawn behavior are shared by every runtime and live here, not in the implementations:

- The env prefix. Extra environment variables for the session are set with `env K=V ...` in front of the
  command, so they apply to the agent process itself, not to the multiplexer server. Names must be valid shell
  identifiers; anything else is refused.
- The scope wrapper. When a spawn asks for a resource slice, the command runs under the configured wrapper
  (systemd-run by default). Before anything is started the wrapper is probed with `true`, under the same env
  prefix the real command gets; if the probe fails, times out, or the wrapper binary is missing, the spawn raises
  ScopeUnavailable and no session is created. The probe is only a fast pre-check: the real wrapper can still fail
  inside the session (a different environment, a slice that just went away). So the command the wrapper runs
  first writes an acknowledgement file and only then execs the agent, and the spawner waits (bounded by the
  runtime timeout) for that file. No acknowledgement means the session it just created is killed and the spawn
  raises ScopeUnavailable. It fails closed: a session that asked for a slice never runs unconfined.

Nothing here runs unless a caller builds a runtime, and nothing in the broker does yet (off by default).
"""
import abc
import collections
import logging
import os
import re
import shlex
import subprocess
import time

log = logging.getLogger("eph-broker.fleetctl")

# The wrapper used when a spawn asks for a slice. `{slice}` is replaced token by token; the command follows.
DEFAULT_SCOPE_CMD = "systemd-run --user --scope --quiet --slice={slice} --"

_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")

# Runs inside the scope wrapper: write the acknowledgement file ($1), then become the real command. If the file
# cannot be written the command never starts.
ACK_SHIM = ': > "$1" && shift && exec "$@"'
ACK_POLL_S = 0.05

# What pane_facts reports. `dead` is True when the pane's process has exited but the pane is still kept;
# `pid` is the pane's top process, `command` its current foreground command.
PaneFacts = collections.namedtuple("PaneFacts", "dead pid command width height path")

# What reap_dead answers about a session in which every pane is dead: it was ended; somebody else started it; it is the
# last session on its server.
REAPED, FOREIGN, LAST = "reaped", "foreign", "last"


class SessionError(Exception):
    """A session operation was refused or failed (bad name, duplicate session, runtime error)."""


class ScopeUnavailable(SessionError):
    """The requested resource slice cannot be applied, so the spawn was refused."""


class ServerNotRunning(SessionError):
    """A spawn with start_server=False found no server to join, so nothing was created and no server started."""


class SessionRuntime(abc.ABC):
    """Named long-lived sessions. Implementations must not raise from the read-side calls (has_session,
    capture_pane, pane_facts): they answer False / None on failure, so a supervisor loop keeps running. An
    invalid session name is a caller bug and raises SessionError from every call."""

    def __init__(self, scope_cmd=DEFAULT_SCOPE_CMD, timeout_s=5.0):
        self.scope_cmd = scope_cmd
        self.timeout_s = timeout_s

    @abc.abstractmethod
    def has_session(self, name):
        """True if the session exists. A runtime that cannot answer in time must say True (assume alive), so a
        slow multiplexer never causes a duplicate spawn."""

    def session_state(self, name):
        """has_session with a third answer, for a caller that starts the session without the runtime's own
        duplicate guard: True alive, False clearly absent, None could not tell. None must never cause a start.
        The default suits a runtime whose has_session never fails."""
        return self.has_session(name)

    @abc.abstractmethod
    def spawn(self, name, command, cwd=None, env=None, scope=None, start_server=True):
        """Start a detached session running `command` (an argv list, or a shell string). `env` adds variables
        through the env prefix, `scope` names a slice to run under. Raises SessionError (ScopeUnavailable for
        the slice) and creates nothing on failure. With start_server=False the create call itself must refuse,
        raising ServerNotRunning, when the runtime's server is not running, instead of starting one. A runtime
        with no server process can ignore it."""

    @abc.abstractmethod
    def kill(self, name):
        """Stop the session. True if it was stopped."""

    @abc.abstractmethod
    def capture_pane(self, name, lines=None):
        """The pane's visible text (plus `lines` of scrollback when given), or None if it cannot be read."""

    def capture_styled(self, name):
        """The pane's visible text with its attributes as escape sequences (style codes, OSC 8 links, SO/SI), or
        None if it cannot be read that way. The pane classifier reads this, to tell typed text from a dim
        suggestion. The default is None, so a runtime that cannot report attributes is refused by the pane gate:
        its plain text would let a suggestion pass for typed text."""
        return None

    @abc.abstractmethod
    def send_keys(self, name, *keys):
        """Send key names (`Enter`, `C-c`, `Escape`) to the pane. True on success."""

    @abc.abstractmethod
    def send_literal(self, name, text, enter=False):
        """Type `text` into the pane exactly as given, then press Enter when `enter` is set. True on success."""

    @abc.abstractmethod
    def pane_facts(self, name):
        """A PaneFacts for the session's active pane, or None if there is no such session."""

    def reap_dead(self, name, keep_last=False):
        """End the session if every pane in it is dead and this runtime's own spawn() started it. Both must hold at the
        moment it is ended. REAPED when it is gone; FOREIGN or LAST (only with `keep_last`) when every pane is dead but
        it was left alone; None when a pane is alive or the runtime could not tell. The default does nothing."""
        return None

    def server_running(self):
        """True when the runtime's server is up, so a spawn joins it instead of starting a new one. False when it
        is down, None when the runtime could not tell. The supervise loop only spawns on True, and then with
        start_server=False, so a server that dies between this probe and the create is still never started
        from the broker's own context. The default suits a runtime with no server process."""
        return True

    def session_count(self):
        """How many sessions the runtime's server holds, or None when it could not tell. A server may exit with its
        last session, so the supervise loop asks before it ends a live one on a server it must not start. The
        default is None, which refuses that restart."""
        return None

    def hosts_current_process(self):
        """True when this very process runs inside the runtime's server (for tmux: a pane of the same server).
        The supervise loop refuses to start then: a control plane must never run inside what it supervises. The
        default suits a runtime with no server process."""
        return False

    def for_row(self, row):
        """The runtime for one registry row's session. A runtime whose sessions all share one server returns
        itself (the default); tmux returns one bound to the row's own socket and command (`tmux_socket`,
        `tmux_cmd`), so an agent under its own account is reached on its own server and never another row's."""
        return self

    def exit_copy_mode(self, name):
        """Leave any scrollback or copy mode the pane is in, so typed keys reach the program. True when the pane
        is (now) in no such mode. Runtimes without one keep this default."""
        return True

    def attach(self, name):
        """Replace the operator's process with an interactive client, inheriting its terminal. Not called by
        the control plane. Runtimes without an interactive client refuse."""
        raise SessionError("attach: this session runtime has no interactive client")

    # Shared spawn helpers.

    def env_prefix(self, env):
        """`env K=V ...` argv for the session's extra variables, or [] when there are none."""
        if not env:
            return []
        out = ["env"]
        for key in sorted(env):
            if not isinstance(key, str) or not _ENV_NAME.match(key):
                raise SessionError("spawn: refusing environment variable name %r" % (key,))
            out.append("%s=%s" % (key, env[key]))
        return out

    def scope_prefix(self, scope):
        """The wrapper argv for slice `scope`, or [] when no slice was asked for."""
        if not scope:
            return []
        if not self.scope_cmd or not self.scope_cmd.strip():
            raise ScopeUnavailable("spawn: slice %r asked for but no scope wrapper is configured" % (scope,))
        if "{slice}" not in self.scope_cmd:
            raise ScopeUnavailable("spawn: scope wrapper has no {slice} placeholder")
        return [tok.replace("{slice}", scope) for tok in shlex.split(self.scope_cmd)]

    def check_scope(self, scope, env=None):
        """Probe the wrapper with `true`, behind the same env prefix the real command gets. Raises
        ScopeUnavailable unless it exits 0 in time."""
        argv = self.env_prefix(env) + self.scope_prefix(scope) + ["true"]
        try:
            r = subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                               timeout=self.timeout_s, check=False)
        except (OSError, subprocess.SubprocessError) as e:
            raise ScopeUnavailable("spawn: scope wrapper for slice %r failed: %s" % (scope, e))
        if r.returncode != 0:
            err = (r.stderr or b"").decode("utf-8", "replace").strip()[:200]
            raise ScopeUnavailable("spawn: scope wrapper for slice %r exited %s: %s" % (scope, r.returncode, err))

    def build_command(self, command, env=None, scope=None, ack=None):
        """The final command for the session: env prefix, then the scope wrapper, then (with `ack` and `scope`
        set) the shim that writes the acknowledgement file `ack`, then `command`. Returns an argv list, or
        `command` unchanged when it is a shell string with nothing to put in front of it."""
        prefix = self.env_prefix(env) + self.scope_prefix(scope)
        if scope and ack:
            prefix += ["sh", "-c", ACK_SHIM, "fleetctl-ack", ack]
        if isinstance(command, str):
            if not command.strip():
                raise SessionError("spawn: empty command")
            return prefix + ["sh", "-c", command] if prefix else command
        command = list(command or [])
        if not command:
            raise SessionError("spawn: empty command")
        return prefix + command

    def await_ack(self, name, ack):
        """Wait up to timeout_s for the acknowledgement file `ack`. False as soon as the session is gone or its
        pane is dead (the wrapper failed), or when the deadline passes."""
        deadline = time.monotonic() + self.timeout_s
        while True:
            if os.path.exists(ack):
                return True
            # Re-read the file after a gone/dead check: the command may have started and exited in between.
            if not self.has_session(name):
                return os.path.exists(ack)
            facts = self.pane_facts(name)
            if facts is not None and facts.dead:
                return os.path.exists(ack)
            if time.monotonic() >= deadline:
                return os.path.exists(ack)
            time.sleep(ACK_POLL_S)


def runtime_for(runtime, row):
    """`runtime.for_row(row)`, or `runtime` itself when it has no per-row hook (a test fake) or there is no row."""
    hook = getattr(runtime, "for_row", None)
    return hook(row) if hook is not None and row is not None else runtime


class RowRoutedRuntime(SessionRuntime):
    """A SessionRuntime that sends every name-keyed call to the runtime of that name's registry row
    (runtime_for). `rows` is a callable returning this host's rows (RegistryLoader.load). A name with no row
    goes to `base`, the single configured server, which is also every row's runtime when no row sets its own.

    The pane gate and the clear driver only know a session name; routing here is what keeps a call for one row
    off every other row's server. The row is looked up on each call, so a registry edit applies at once."""

    def __init__(self, base, rows):
        super().__init__(scope_cmd=getattr(base, "scope_cmd", DEFAULT_SCOPE_CMD),
                         timeout_s=getattr(base, "timeout_s", 5.0))
        self.base = base
        self.rows = rows

    def runtime(self, name):
        row = next((r for r in self.rows() or [] if isinstance(r, dict) and r.get("name") == name), None)
        return runtime_for(self.base, row)

    def for_row(self, row):
        return runtime_for(self.base, row)

    def has_session(self, name):
        return self.runtime(name).has_session(name)

    def session_state(self, name):
        return self.runtime(name).session_state(name)

    def spawn(self, name, command, cwd=None, env=None, scope=None, start_server=True):
        return self.runtime(name).spawn(name, command, cwd=cwd, env=env, scope=scope, start_server=start_server)

    def kill(self, name):
        return self.runtime(name).kill(name)

    def capture_pane(self, name, lines=None):
        rt = self.runtime(name)
        return rt.capture_pane(name) if lines is None else rt.capture_pane(name, lines)

    def capture_styled(self, name):
        return self.runtime(name).capture_styled(name)

    def send_keys(self, name, *keys):
        return self.runtime(name).send_keys(name, *keys)

    def send_literal(self, name, text, enter=False):
        rt = self.runtime(name)
        return rt.send_literal(name, text, enter=True) if enter else rt.send_literal(name, text)

    def pane_facts(self, name):
        return self.runtime(name).pane_facts(name)

    def reap_dead(self, name, keep_last=False):
        return self.runtime(name).reap_dead(name, keep_last=keep_last)

    def exit_copy_mode(self, name):
        return self.runtime(name).exit_copy_mode(name)

    def attach(self, name):
        return self.runtime(name).attach(name)

    def server_running(self):
        return self.base.server_running()

    def session_count(self):
        return self.base.session_count()

    def hosts_current_process(self):
        return self.base.hosts_current_process()

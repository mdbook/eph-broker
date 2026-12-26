"""fleetctl/tmux.py: the tmux SessionRuntime, on a configurable server socket.

Control-plane calls use one `tmux` subprocess with a timeout. Operator attach instead execs an interactive
client with inherited terminal streams and no timeout. The socket is either a name (`-L name`, under tmux's own
socket directory) or a path (`-S /path`); empty means the server a bare `tmux` would pick (the one named by
`$TMUX` inside a pane, else the default), always passed to tmux as an explicit `-S` path. Session names are limited to
letters, digits, `_` and `-`, and targets use tmux's `=` exact-match prefix, so `agent` never matches
`agent-2` and a name can't smuggle in a window or pane selector.

has_session treats a timeout as alive: a wedged or busy tmux server must not make the supervisor think a
session died and start a second copy. A missing tmux binary or a server that isn't running answers False.

Each spawn tags its session with a fresh owner id (the `@fleetctl_spawn_id` session option), set in the same
tmux command list as new-session, so the server applies both in one step and a rival session of the same name
is never tagged (a failed new-session aborts the rest of the list). When new-session times out (the server may
still have created the session) or a scoped session never acknowledges its start, cleanup reads the session's
id and owner tag in one call and kills it by that id only when the tag is ours. A session under the name that
someone else created between spawn's absence check and its create is left alone, and the error says so.

spawn(start_server=False) runs new-session with tmux's global `-N` flag (tmux 3.2 or later), so the create call
itself refuses when no server is running instead of starting one, and raises ServerNotRunning. A tmux without
`-N` refuses the command too, so the mode fails closed.

PER ROW: a registry row may name its own server (`tmux_socket`) and a command run in place of `tmux`
(`tmux_cmd`, for example `sudo -n -u <account> <wrapper>`), so each agent account keeps its own tmux server.
for_row() returns the runtime for a row; a row with neither field gets this runtime, the single configured
server. Every call then runs `<tmux_cmd argv> -S <tmux_socket> <subcommand ...>`. docs/fleetctl.md lists the
exact argv a wrapper must allow.
"""
import logging
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import uuid

from fleetctl.runtime import (DEFAULT_SCOPE_CMD, FOREIGN, LAST, REAPED, PaneFacts, ScopeUnavailable,
                              ServerNotRunning, SessionError, SessionRuntime)

log = logging.getLogger("eph-broker.fleetctl")

_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
_OWNER_OPT = "@fleetctl_spawn_id"
_OWNER_ID = re.compile(r"[0-9a-f]{32}\Z")                       # what spawn() sets it to
_PANES_DEAD = "#{W:#{P:#{pane_dead}}}"                          # one 1 or 0 per pane, over every window
_SESSIONS = "#{S:x}"                                            # one x per session on the server
_FACTS_FORMAT = "\t".join(["#{pane_dead}", "#{pane_pid}", "#{pane_current_command}",
                           "#{pane_width}", "#{pane_height}", "#{pane_current_path}"])


class TmuxRuntime(SessionRuntime):
    def __init__(self, socket="", timeout_s=5.0, scope_cmd=DEFAULT_SCOPE_CMD, tmux_bin="tmux",
                 width=200, height=50, cmd=()):
        super().__init__(scope_cmd=scope_cmd, timeout_s=timeout_s)
        self.socket = socket or ""
        self.tmux_bin = tmux_bin
        # cmd: an argv run in place of tmux_bin, for example a sudo wrapper that runs tmux as the agent's own
        # account. tmux under another uid resolves socket names and $TMUX against that account, so the socket
        # must then be an explicit absolute path: the one server the wrapper is allowed to reach.
        self.cmd = tuple(cmd or ())
        if self.cmd and not os.path.isabs(self.socket):
            raise ValueError("fleetctl tmux: a tmux command (%s) needs an absolute socket path, got %r"
                             % (self.cmd[0], self.socket))
        # Detached sessions started without a terminal get tmux's fallback size, which can be tiny; give new
        # sessions a usable size up front so agent TUIs don't render into a sliver.
        self.width = width
        self.height = height
        self._row_runtimes = {}     # (socket, cmd) -> TmuxRuntime, shared by every caller of for_row

    def for_row(self, row):
        """This runtime when the row sets neither `tmux_socket` nor `tmux_cmd` (the single configured server),
        else one runtime per distinct (socket, command), reused across calls. The row is expected to have passed
        the registry check; a `tmux_cmd` without an absolute `tmux_socket` raises ValueError."""
        socket = (row or {}).get("tmux_socket") or ""
        cmd = (row or {}).get("tmux_cmd") or ""
        if not socket and not cmd:
            return self
        key = (socket or self.socket, tuple(shlex.split(cmd)) if cmd else ())
        rt = self._row_runtimes.get(key)
        if rt is None:
            rt = self._row_runtimes.setdefault(key, TmuxRuntime(
                socket=key[0], timeout_s=self.timeout_s, scope_cmd=self.scope_cmd, tmux_bin=self.tmux_bin,
                width=self.width, height=self.height, cmd=key[1]))
        return rt

    def _base(self):
        # With no socket configured, pass the resolved path explicitly rather than a bare `tmux`, so the server
        # every command reaches is exactly the one socket_path() names (and hosts_current_process() checks).
        exe = list(self.cmd) if self.cmd else [self.tmux_bin]
        if self.socket and "/" not in self.socket:
            return exe + ["-L", self.socket]
        return exe + ["-S", self.socket_path()]

    def _run(self, args):
        """Run one tmux command. Lets TimeoutExpired and OSError through for the caller to classify."""
        return subprocess.run(self._base() + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=self.timeout_s, check=False)

    def _safe(self, what, args):
        """_run for calls that must not raise: returns None on timeout or OS error, logged."""
        try:
            return self._run(args)
        except subprocess.TimeoutExpired:
            log.warning("tmux %s: timed out after %ss", what, self.timeout_s)
        except OSError as e:
            log.warning("tmux %s: %s", what, e)
        return None

    @staticmethod
    def _session(name):
        if not isinstance(name, str) or not _NAME.match(name):
            raise SessionError("tmux: refusing session name %r" % (name,))
        return "=" + name

    def _pane(self, name):
        return self._session(name) + ":"

    def attach(self, name):
        argv = self._base() + ["attach-session", "-t", self._session(name)]
        os.execvp(argv[0], argv)

    def has_session(self, name):
        target = self._session(name)
        try:
            r = self._run(["has-session", "-t", target])
        except subprocess.TimeoutExpired:
            log.warning("tmux has-session %s: timed out after %ss, treating as alive", name, self.timeout_s)
            return True
        except OSError as e:
            log.warning("tmux has-session %s: %s", name, e)
            return False
        return r.returncode == 0

    def session_state(self, name):
        """True when has-session succeeds. False only when tmux itself says the session or the server on this
        socket is not there. Anything else (a timeout, sudo or a wrapper refusing, a permission error) is None:
        the exit status alone cannot tell those from a missing session."""
        target = self._session(name)
        try:
            r = self._run(["has-session", "-t", target])
        except subprocess.TimeoutExpired:
            log.warning("tmux has-session %s: timed out after %ss, state unknown", name, self.timeout_s)
            return None
        except OSError as e:
            log.warning("tmux has-session %s: %s", name, e)
            return None
        if r.returncode == 0:
            return True
        path = self.socket_path()
        for line in r.stderr.decode("utf-8", "replace").splitlines():
            if (line.startswith("can't find session:") or line == "no sessions"
                    or line == "no server running on %s" % path
                    or line == "error connecting to %s (No such file or directory)" % path):
                return False
        log.warning("tmux has-session %s: exited %s without saying the session is absent, state unknown",
                    name, r.returncode)
        return None

    def server_running(self):
        # list-sessions never starts a server (new-session would). A timeout is "can't tell", not "down".
        try:
            r = self._run(["list-sessions", "-F", "#{session_id}"])
        except subprocess.TimeoutExpired:
            log.warning("tmux list-sessions: timed out after %ss, server state unknown", self.timeout_s)
            return None
        except OSError as e:
            log.warning("tmux list-sessions: %s", e)
            return False
        return r.returncode == 0

    def session_count(self):
        # The same argv as server_running(), so a tmux_cmd wrapper has nothing new to allow.
        r = self._safe("list-sessions", ["list-sessions", "-F", "#{session_id}"])
        if r is None or r.returncode != 0:
            return None
        return len(r.stdout.decode("utf-8", "replace").split())

    def socket_path(self, environ=None):
        """The server socket this runtime talks to, resolved the way tmux does: a path as given; with no socket
        configured, the server named by `$TMUX` (its first field) when run inside a pane, as a bare `tmux` would
        pick; else `$TMUX_TMPDIR` (or /tmp) / `tmux-<uid>` / the name (`default` when empty)."""
        environ = os.environ if environ is None else environ
        if "/" in self.socket:
            return self.socket
        if not self.socket:
            inside = environ.get("TMUX", "").split(",", 1)[0].strip()
            if inside:
                return inside
        base = environ.get("TMUX_TMPDIR") or "/tmp"
        return os.path.join(base, "tmux-%d" % os.getuid(), self.socket or "default")

    def hosts_current_process(self, environ=None):
        # Inside a tmux pane, $TMUX is "<socket path>,<server pid>,<session>": same socket, same server.
        environ = os.environ if environ is None else environ
        inside = environ.get("TMUX", "").split(",", 1)[0].strip()
        if not inside:
            return False
        return os.path.realpath(inside) == os.path.realpath(self.socket_path(environ))

    def spawn(self, name, command, cwd=None, env=None, scope=None, start_server=True):
        target = self._session(name)
        self.build_command(command, env=env, scope=scope)      # validates before anything runs
        if scope:
            self.check_scope(scope, env=env)    # raises ScopeUnavailable before anything is created
        # Refuse a name that already exists (or that tmux can't answer for). This is only a fast check: another
        # caller can still create the name before our new-session, which is why cleanup checks the owner tag.
        if self.has_session(name):
            raise SessionError("tmux new-session %s: session exists or tmux did not answer" % name)
        owner = uuid.uuid4().hex
        ack_dir = tempfile.mkdtemp(prefix="fleetctl-ack-") if scope else None
        try:
            ack = os.path.join(ack_dir, "started") if ack_dir else None
            final = self.build_command(command, env=env, scope=scope, ack=ack)
            shell = final if isinstance(final, str) else " ".join(shlex.quote(a) for a in final)
            # -N is a global flag (it follows the socket flags): never start a server, not even for new-session.
            args = [] if start_server else ["-N"]
            args += ["new-session", "-d", "-s", target[1:], "-x", str(self.width), "-y", str(self.height)]
            if cwd:
                args += ["-c", cwd]
            args.append(shell)
            # Same command list, so the tag lands atomically with creation; skipped if new-session fails (for
            # example a duplicate name). No -t: a command after new-session in one list targets the new session.
            args += [";", "set-option", _OWNER_OPT, owner]
            try:
                r = self._run(args)
            except subprocess.TimeoutExpired:
                # The server may have created the session before the client gave up waiting.
                outcome = self._reap(name, owner, "new-session timed out")
                # Without the exception, whose text quotes the command, and with it the agent's environment.
                raise SessionError("tmux new-session %s: timed out after %g s (%s)"
                                   % (name, self.timeout_s, outcome)) from None
            except (OSError, subprocess.SubprocessError) as e:
                raise SessionError("tmux new-session %s: %s" % (name, e))
            if r.returncode != 0:
                err = r.stderr.decode("utf-8", "replace").strip()[:200]
                if not start_server and self.server_running() is False:
                    raise ServerNotRunning("tmux new-session %s: no server running and none started: %s"
                                           % (name, err))
                raise SessionError("tmux new-session %s: exited %s: %s" % (name, r.returncode, err))
            if ack and not self.await_ack(name, ack):
                outcome = self._reap(name, owner, "scope wrapper never started the command")
                raise ScopeUnavailable("spawn: scope wrapper for slice %r did not start the command in session %s"
                                       " within %ss (%s)" % (scope, name, self.timeout_s, outcome))
        finally:
            if ack_dir:
                shutil.rmtree(ack_dir, ignore_errors=True)
        log.info("tmux spawn: %s started%s", name, " in slice %s" % scope if scope else "")

    def _reap(self, name, owner, why):
        """Kill session `name` after a failed spawn, but only if it carries this spawn's owner tag. The session id
        and tag are read in one call and the kill targets that unique id, so a session someone else created under
        the same name is never touched. Logs and returns a short outcome for the error message; never raises."""
        r = self._safe("display-message", ["display-message", "-p", "-t", self._pane(name),
                                           "#{session_id}\t#{%s}" % _OWNER_OPT])
        if r is None:
            log.error("tmux spawn: %s: %s, and tmux did not answer; session state unknown", name, why)
            return "outcome indeterminate: tmux did not answer"
        if r.returncode != 0:
            return "no session was left behind"
        sid, _, tag = r.stdout.decode("utf-8", "replace").rstrip("\n").partition("\t")
        if tag != owner or not sid.startswith("$"):
            log.error("tmux spawn: %s: %s; the session under this name is not ours, left it alone", name, why)
            return "outcome indeterminate: a session under this name was not created by this spawn, left running"
        k = self._safe("kill-session", ["kill-session", "-t", sid])
        if k is not None and k.returncode == 0:
            log.warning("tmux spawn: %s: %s, killed the session it created", name, why)
            return "killed the session this spawn created"
        log.error("tmux spawn: %s: %s, and could not confirm the session is gone", name, why)
        return "outcome indeterminate: could not kill the session this spawn created"

    def kill(self, name):
        r = self._safe("kill-session", ["kill-session", "-t", self._session(name)])
        return r is not None and r.returncode == 0

    def reap_dead(self, name, keep_last=False):
        r = self._safe("display-message", ["display-message", "-p", "-t", self._pane(name), "\t".join(
            ["#{session_id}", _PANES_DEAD, _SESSIONS, "#{%s}" % _OWNER_OPT])])
        if r is None:
            return None
        parts = r.stdout.decode("utf-8", "replace").rstrip("\n").split("\t", 3)
        if r.returncode != 0 or len(parts) != 4 or not re.match(r"\$[0-9]+\Z", parts[0]):
            log.warning("tmux reap-dead %s: could not read the session's panes", name)
            return None
        sid, dead, sessions, owner = parts
        if not dead or set(dead) != {"1"}:
            return None
        if not _OWNER_ID.match(owner):                  # also keeps anything but our own tag out of the command below
            return FOREIGN
        if keep_last and len(sessions) < 2:
            return LAST
        # The server evaluates the condition and runs the kill in one go, so a pane revived, a tag changed or another
        # session ended since the read above keeps this one alive.
        still = "#{&&:#{==:#{%s},%s},#{==:%s,%s}}" % (_OWNER_OPT, owner, _PANES_DEAD, dead)
        if keep_last:
            still = "#{&&:%s,#{!=:%s,x}}" % (still, _SESSIONS)
        self._safe("if-shell", ["if-shell", "-F", "-t", sid + ":", still, "kill-session -t '%s'" % sid])
        if self.session_state(name) is False:
            log.warning("tmux reap-dead %s: every pane was dead, ended the session", name)
            return REAPED
        log.warning("tmux reap-dead %s: the session is still there or tmux did not answer", name)
        return None

    def capture_pane(self, name, lines=None):
        args = ["capture-pane", "-p", "-J", "-t", self._pane(name)]
        if lines:
            args += ["-S", "-%d" % int(lines)]
        return self._capture(args)

    def capture_styled(self, name):
        # -e keeps the attributes as escape sequences. A tmux_cmd wrapper has to allow it (docs/fleetctl.md).
        return self._capture(["capture-pane", "-p", "-e", "-J", "-t", self._pane(name)])

    def _capture(self, args):
        r = self._safe("capture-pane", args)
        if r is None or r.returncode != 0:
            return None
        return r.stdout.decode("utf-8", "replace")

    def send_keys(self, name, *keys):
        if not keys:
            return True
        r = self._safe("send-keys", ["send-keys", "-t", self._pane(name)] + list(keys))
        return r is not None and r.returncode == 0

    def send_literal(self, name, text, enter=False):
        r = self._safe("send-keys", ["send-keys", "-t", self._pane(name), "-l", "--", text])
        if r is None or r.returncode != 0:
            return False
        return self.send_keys(name, "Enter") if enter else True

    def exit_copy_mode(self, name):
        r = self._safe("display-message", ["display-message", "-p", "-t", self._pane(name), "#{pane_in_mode}"])
        if r is None or r.returncode != 0:
            return False
        if r.stdout.decode("utf-8", "replace").strip() != "1":
            return True
        c = self._safe("send-keys", ["send-keys", "-t", self._pane(name), "-X", "cancel"])
        return c is not None and c.returncode == 0

    def pane_facts(self, name):
        r = self._safe("display-message", ["display-message", "-p", "-t", self._pane(name), _FACTS_FORMAT])
        if r is None or r.returncode != 0:
            return None
        parts = r.stdout.decode("utf-8", "replace").rstrip("\n").split("\t", 5)
        if len(parts) != 6:
            log.warning("tmux pane facts %s: unexpected output %r", name, r.stdout[:200])
            return None
        dead, pid, command, width, height, path = parts

        def _int(v):
            try:
                return int(v)
            except ValueError:
                return None

        return PaneFacts(dead=dead == "1", pid=_int(pid), command=command, width=_int(width),
                         height=_int(height), path=path)

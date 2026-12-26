"""fleetctl/launcher.py: start and stop an agent for one job, from a short description.

start() takes a SessionSpec and works in this order: check the spec, lease a bot name, pick the model, let the command gate
prepare (the EXEC_GATE provider's prepare_session), write the agent's row into FLEETCTL_SESSIONS_DIR (fleetctl/registry.py),
start it, wait until its driver says it is ready. How each harness is started comes from a JSON file (FLEETCTL_LAUNCH_PATH,
format in docs/fleetctl.md). Placeholders are filled in argument by argument, and no value is ever read by a shell.

- A step that fails undoes the ones before it, last one first.
- Once the start was tried, only a clear "nothing runs" counts as failed. Anything else is Unclear: the row and the lease
  stay, someone is paged, and no other agent gets that bot name until stop() has seen the agent gone.
- The agent gets an allowlisted environment plus the template's own, never that of this process or of the tmux server.
- `.NAME.lease` next to the row (the registry skips it) holds the lease's token, and is locked while a start or stop runs.
  A line with a JSON list is the gate's clean-up command, for stop(). It is there before the gate sets anything up. From
  just before the launch the last line is `tried`, so that a row file that went missing is not read as "never started".
- A failed start that can't be undone is Unclear too. Once the token was safely in the claim file, stop() can finish it.
  Before that only a person can free the bot name, and the error says how (IdentityLease.how_to_free). stop() says the
  same when it finds no claim file, or one without a whole token, while a bot name is still leased to that agent.
- A gate that fails to prepare refuses the start. With FLEETCTL_REQUIRE_GATE so does one that has nothing to prepare.

Off by default: from_env() returns None without FLEETCTL_LAUNCH_PATH.
"""
import collections
import contextlib
import errno
import fcntl
import json
import logging
import os
import re
import shlex
import shutil
import time

from adapters.hermes_gate import providers
from fleetctl import leases, mode as fleet_mode, models, registry, supervise
from fleetctl.drivers import driver_for
from fleetctl.runtime import SessionError, runtime_for

log = logging.getLogger("eph-broker.fleetctl.launcher")

DEFAULT_READY_S = 120.0
# The supervise loop takes a row for ended TEMPORARY_START_S after it was written. A direct launch may use up LAUNCH_TIMEOUT_S
# of that before the wait begins, and the last 60 s are for the steps around the two.
MAX_READY_S = supervise.TEMPORARY_START_S - supervise.LAUNCH_TIMEOUT_S - 60
STOP_WAIT_S = 30.0          # how long an ended agent may take to be gone
POLL_S = 1.0
EXISTS = "%s exists already. If that agent has ended, run `fleetctl stop %s`, else use another name"
ENV_KEEP = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "TZ")
ENV_KEEP_PREFIX = ("LC_", "XDG_")
PANE_TERM = "screen-256color"       # what a tmux pane understands; the caller's TERM is another terminal's
PLACEHOLDERS = ("name", "folder", "prompt_file", "model", "effort", "slice", "bot_name", "bot_env")
TEMPLATE_KEYS = ("argv", "account_argv", "stop_argv", "env", "row")
# Row keys that start() sets itself, or that would make the row mean something else.
OWN_ROW_KEYS = {"name", "host", "cwd", "launch_cmd", "harness", "env", "temporary", "bus_name", "bot_env", "stop_cmd",
                "stood_down", "expires_at", "ended_at"}
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_SLICE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.@:-]*")
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_FIELD = re.compile(r"\{([a-z_]+)\}")


class LaunchError(ValueError):
    """The start or stop was refused or failed. Unless it is Unclear, a failed start left nothing behind."""


class Unclear(LaunchError):
    """Something is left, and the text says what to do. Either the agent may be running: its row and lease are kept, and
    stop() finishes it. Or it is not running, but a failed start could not be undone or stop() could not finish. Then stop()
    can be run (again), unless the lease's token was lost: a person has to free that bot name first."""


def _why(error):
    """The error's text, or only its type for one that is not known to be free of private values."""
    return str(error) if isinstance(error, (LaunchError, leases.LeaseError, registry.RegistryError, OSError)) else (
        type(error).__name__)


def _read_json(path, what):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError, RecursionError) as e:
        raise LaunchError("cannot read the %s %s: %s" % (what, path, e)) from None
    if not isinstance(data, dict):
        raise LaunchError("the %s %s is not an object" % (what, path))
    return data


class SessionSpec(collections.namedtuple("SessionSpec", "name harness folder prompt model effort slice",
                                         defaults=("", "", ""))):
    """What to start. `prompt` is the path of a file with the first prompt. An empty model asks the model table."""

    @classmethod
    def load(cls, path):
        data = {k: v for k, v in _read_json(path, "spec").items() if v is not None}
        unknown, missing = set(data) - set(cls._fields), {"name", "harness", "folder", "prompt"} - set(data)
        if unknown or missing:
            raise LaunchError("spec: %s %s" % ("unknown key" if unknown else "missing",
                                               ", ".join(sorted(unknown or missing))))
        return cls(**data)


# ---- the launch file ----
def _is_args(value):
    """A list of arguments. A list inside it is a group that is left out when one of its placeholders is empty."""
    return (isinstance(value, list) and bool(value) and isinstance(value[0], str) and bool(value[0])
            and value[0][0] != "-" and "=" not in value[0]          # `env` would take it for a variable
            and all(isinstance(w, str) and "\0" not in w for v in value for w in (v if isinstance(v, list) else [v])))


def _fields(value):
    """The placeholders used anywhere in a template."""
    if isinstance(value, str):
        return set(_FIELD.findall(value))
    parts = value.values() if isinstance(value, dict) else value if isinstance(value, list) else ()
    return set().union(*(_fields(v) for v in parts))


def _check_template(tpl):
    if not isinstance(tpl, dict) or set(tpl) - set(TEMPLATE_KEYS):
        return "want an object with only %s" % ", ".join(TEMPLATE_KEYS)
    for key in ("argv", "account_argv", "stop_argv"):
        if (key in tpl or key == "argv") and not _is_args(tpl.get(key)):
            return "%s must be a list of arguments that starts with a program" % key
    env, row = tpl.get("env", {}), tpl.get("row", {})
    if not isinstance(env, dict) or not all(_ENV_NAME.fullmatch(k) and isinstance(v, str) for k, v in env.items()):
        return "env must map variable names to strings"
    if not isinstance(row, dict) or OWN_ROW_KEYS & set(row):
        return "row must be an object without %s" % ", ".join(sorted(OWN_ROW_KEYS))
    if "run_as" in row and "account_argv" not in tpl or "tmux_cmd" in row and "run_as" not in row:
        return "a row with tmux_cmd needs run_as, and one with run_as an account_argv"
    unknown = _fields(tpl) - set(PLACEHOLDERS)
    return "unknown placeholder {%s}" % sorted(unknown)[0] if unknown else ""


def load_launch_file(path):
    """The checked launch file: {"roots", "ready_s", "harnesses"}. Raises LaunchError."""
    data = _read_json(path, "launch file")
    roots, harnesses, ready_s = data.get("roots"), data.get("harnesses"), data.get("ready_s", DEFAULT_READY_S)
    why = ""
    if set(data) - {"roots", "ready_s", "harnesses"}:
        why = "unknown key %s" % sorted(set(data) - {"roots", "ready_s", "harnesses"})[0]
    elif not isinstance(roots, list) or not roots or not all(isinstance(r, str) and os.path.isabs(r) for r in roots):
        why = "roots must be a list of absolute paths"
    elif type(ready_s) not in (int, float) or not 0 < ready_s <= MAX_READY_S:
        why = "ready_s must be a number of seconds up to %g" % MAX_READY_S
    elif not isinstance(harnesses, dict):
        why = "harnesses must be an object"
    for harness, tpl in harnesses.items() if not why else ():
        bad = _check_template(tpl)
        why = why or (bad and "%s: %s" % (harness, bad))
    if why:
        raise LaunchError("launch file %s: %s" % (path, why))
    return {"roots": roots, "ready_s": ready_s, "harnesses": harnesses}


def _text(text, values):
    empty = [f for f in _FIELD.findall(text) if not values[f]]
    if empty:
        raise LaunchError("the template needs {%s}, and there is none" % empty[0])
    return _FIELD.sub(lambda m: values[m.group(1)], text)       # one pass: a value is never searched for placeholders


def fill(args, values):
    out = []
    for arg in args:
        if not isinstance(arg, list):
            out.append(_text(arg, values))
        elif all(values[f] for f in _fields(arg)):
            out += [_text(word, values) for word in arg]
    return out


def child_env(base, extra):
    """The agent's whole environment: the allowlisted part of `base`, then the template's own variables."""
    env = {k: v for k, v in base.items() if k in ENV_KEEP or k.startswith(ENV_KEEP_PREFIX)}
    # An empty or relative part would let a file in the agent's folder stand in for a program.
    env["PATH"] = os.pathsep.join(p for p in env.get("PATH", "").split(os.pathsep) if os.path.isabs(p)) or os.defpath
    env["TERM"] = PANE_TERM
    env.update(extra)
    return env


class Launcher:
    def __init__(self, path, lease_store, runtime, policy=None, mode=None, escalation=None, clock=time.monotonic,
                 sleep=time.sleep):
        self.path, self.leases, self.runtime = path, lease_store, runtime
        self.policy, self.mode = policy, mode           # a models.ModelPolicy and a mode.ModeSource, or None
        self.escalation = escalation or supervise.LogEscalation()
        self.clock, self.sleep = clock, sleep

    # ---- start ----
    def start(self, spec):
        """Start the agent and return its row once it is ready. Raises LaunchError, LeaseError, OSError or RegistryError when
        nothing was started or all of it was undone, and Unclear when the agent may be running or the undo failed."""
        config = load_launch_file(self.path)
        tpl, folder = self._check(spec, config)
        with registry._open_folder(registry.sessions_dir()) as folder_fd, contextlib.ExitStack() as stack:
            try:
                lease = self.leases.acquire(spec.name)
            except leases.LeaseUnclear as e:
                text = "the start of %s failed (%s) and could not be undone. The bot name %s %s" % (
                    spec.name, e, e.name, self._by_hand(e.name, spec.name))
                self._page(spec.name, text)
                raise Unclear(text) from e
            undo, claimed, tried = [lambda: self.leases.release(lease.name, lease.token)], False, False
            try:
                self._check_unused(folder_fd, spec.name)
                claim = self._claim(folder_fd, spec.name, lease, undo, stack)
                claimed = True                          # from here on stop() has the token
                stack.callback(self._close, claim)
                row, env = self._prepare(spec, tpl, folder, lease)
                env.update(self._prepare_gate(row, claim.fileno(), undo))
                self._write_row(folder_fd, row, undo)
                self._mark_tried(claim.fileno(), undo)
                tried = True
                self._run(row, env, spec.slice, config["ready_s"])
            except BaseException as e:                  # the folder and the lock are still held
                if tried and (isinstance(e, Unclear) or not isinstance(e, LaunchError)):
                    why = e if isinstance(e, Unclear) else type(e).__name__
                    self._page(spec.name, "the start of %s is unclear (%s). Its row and the bot name %s are kept. Look at "
                               "it, then run `fleetctl stop %s`" % (spec.name, why, lease.name, spec.name))
                    if isinstance(e, (OSError, registry.RegistryError)):    # as such they mean that nothing was started
                        raise Unclear("the start is unclear (%s)" % type(e).__name__) from e
                    raise
                own_file = len(undo) > 1                # _claim() made the claim file, so nobody else has this name
                try:
                    while undo:
                        undo.pop()()
                except Exception as failed:             # the steps before it stay, so nobody else gets the bot name
                    # Without the claim, stop() would find no token, or end another agent that has this name.
                    what = ("may still be leased: run `fleetctl stop %s`" % spec.name if claimed else
                            self._by_hand(lease.name, spec.name))
                    if own_file and not claimed:
                        what += (". The claim file .%s.lease in the sessions folder stays too: once the bot name is free, run "
                                 "`fleetctl stop %s` to clear it" % (spec.name, spec.name))
                    text = "the start of %s failed (%s) and could not be undone (%s). The bot name %s %s" % (
                        spec.name, _why(e), _why(failed), lease.name, what)
                    self._page(spec.name, text)
                    if isinstance(e, Exception):        # not for a Ctrl-C
                        raise Unclear(text) from e
                raise
        log.info("fleetctl launcher: %s is up with the bot name %s", spec.name, lease.name)
        return row

    def _by_hand(self, bot_name, name):
        return "may still be leased, and `fleetctl stop` can't free it. Once the cause is gone, %s" % (
            self.leases.how_to_free(bot_name, name))

    def _check(self, spec, config):
        for field, value in spec._asdict().items():
            if not isinstance(value, str) or not value.isprintable():
                raise LaunchError("spec: %s must be printable text" % field)
        if not _NAME.fullmatch(spec.name):
            raise LaunchError("spec: name must be up to 64 letters, digits, '_' and '-'")
        for field in ("model", "effort"):
            value = getattr(spec, field)
            if value and (not models._is_word(value) or value == models.STAND_DOWN):
                raise LaunchError("spec: %s must be one word and not an option" % field)
        if spec.slice and not _SLICE.fullmatch(spec.slice):
            raise LaunchError("spec: slice is not a slice name")
        if not os.path.isabs(spec.prompt) or not os.path.isfile(spec.prompt):
            raise LaunchError("spec: prompt must be the absolute path of a file")
        folder = os.path.realpath(spec.folder)          # used from here on, so a link changed later has no effect
        if not os.path.isabs(spec.folder) or not os.path.isdir(folder):
            raise LaunchError("spec: folder must be the absolute path of a folder")
        roots = [os.path.realpath(root) for root in config["roots"]]
        if not any(folder != root and os.path.commonpath([folder, root]) == root for root in roots):
            raise LaunchError("spec: the folder %s is not below one of the roots" % folder)
        if "#" in folder or folder.endswith(";") or not folder.isprintable():
            raise LaunchError("spec: tmux would read a '#' or a last ';' in the folder's path as its own syntax")
        if spec.harness not in config["harnesses"]:
            raise LaunchError("spec: the launch file has no harness %r" % spec.harness)
        return config["harnesses"][spec.harness], folder

    def _check_unused(self, folder_fd, name):
        """Refuse a name that has a row already. Before the claim: with one, stop() would take that row for this start's."""
        taken = any(row["name"] == name for row in self._load_rows())
        with contextlib.suppress(FileNotFoundError):
            os.stat(name + ".json", dir_fd=folder_fd, follow_symlinks=False)    # also one that the registry skips
            taken = True
        if taken:
            raise LaunchError(EXISTS % (name, name))

    @staticmethod
    def _claim(folder_fd, name, lease, undo, stack):
        """Write `.NAME.lease` with the lease's token and return the open, locked file. It stays until stop(). When this
        fails, `stack` closes the file, so that it is locked until the undo is over and not any longer."""
        file = ".%s.lease" % name
        try:
            f = os.fdopen(os.open(file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=folder_fd), "w")
        except FileExistsError:
            raise LaunchError(EXISTS % (name, name)) from None
        undo.insert(0, lambda: os.unlink(file, dir_fd=folder_fd))       # undone last: a failed release needs the token
        try:
            fcntl.flock(f, fcntl.LOCK_EX)
            st = os.fstat(f.fileno())
            if st.st_nlink == 0:
                undo.pop(0)
            if st.st_nlink == 0 or st.st_size:          # a stop() got the lock first: see _lost_token()
                raise LaunchError("%s was stopped while it was starting" % name)
            json.dump({"name": lease.name, "token": lease.token}, f)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            stack.callback(Launcher._close, f)
            raise
        return f

    @staticmethod
    def _close(claim):
        """Close the claim file. An error here must not hide how the start went: what counts is on disk already."""
        try:
            claim.close()
        except OSError as e:
            log.warning("fleetctl launcher: closing a claim file: %s", e.strerror)

    @staticmethod
    def _append(fd, line, undo):
        """Add a line to the claim file, on disk when this returns."""
        size, data = os.fstat(fd).st_size, b"\n" + line.encode()
        undo.append(lambda: os.ftruncate(fd, size))
        if os.write(fd, data) != len(data):
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        os.fsync(fd)

    @classmethod
    def _prepare_gate(cls, row, fd, undo):
        """Let the command gate set itself up for this agent, and return the variables it wants the agent to have. Its
        clean-up goes into the claim file first: this process may be killed, and stop() runs in another one."""
        spec = {"name": row["name"], "harness": row["harness"], "account": row.get("run_as") or "", "folder": row["cwd"]}

        def save(cleanup):
            def clean():
                try:
                    providers.clean_up(cleanup)
                except ValueError as e:
                    raise LaunchError("the command gate's clean-up failed: %s" % e) from None
            cls._append(fd, json.dumps(cleanup), undo)
            undo.append(clean)                          # undone before the line is: one that fails is left for stop()
        try:
            env = providers.prepare_session(spec, os.environ, save)
        except ValueError as e:
            raise LaunchError("the command gate did not prepare the session: %s" % e) from None
        if env is None:
            # Any word but a clear "off" counts as on: a typo must not start an agent without its gate.
            if os.environ.get("FLEETCTL_REQUIRE_GATE", "").strip().lower() not in ("", "0", "false", "no", "off"):
                raise LaunchError("FLEETCTL_REQUIRE_GATE is on, and the gate EXEC_GATE=%s does not prepare sessions"
                                  % (os.environ.get("EXEC_GATE") or providers.DEFAULT))
            return {}
        for key, value in env.items():
            if not _ENV_NAME.fullmatch(key) or not isinstance(value, str) or not value.isprintable():
                raise LaunchError("the command gate's value for %r is not printable text for a variable" % key)
        return env

    @classmethod
    def _mark_tried(cls, fd, undo):
        """Add the line to the claim file that says the launch was tried. Undone first: without the row, the mark would keep
        the bot name for good."""
        cls._append(fd, "tried", undo)

    def _pick_model(self, spec, bot_name):
        """(model, effort). The table is asked for the bot name: those are fixed, an agent's name is new for each job."""
        if self.policy is None:
            return spec.model, spec.effort
        mode, error = self.mode.for_row({"harness": spec.harness}) if self.mode else (fleet_mode.DEFAULT_MODE, "")
        if error and mode == fleet_mode.DEFAULT_MODE:
            raise LaunchError("cannot tell the fleet's mode, so there is no model: %s" % error)
        if self.policy.stands_down(bot_name, mode):
            raise LaunchError("%s stands down in the mode %s" % (bot_name, mode))
        if spec.model:
            return spec.model, spec.effort
        choice = self.policy.model_for(bot_name, mode)
        if choice is None:
            raise LaunchError("the model table has no model for %s in the mode %s" % (bot_name, mode))
        return choice.model, spec.effort or choice.effort

    def _prepare(self, spec, tpl, folder, lease):
        """(row, environment), with everything checked that can be checked before the start."""
        model, effort = self._pick_model(spec, lease.name)
        values = dict(name=spec.name, folder=folder, prompt_file=spec.prompt, model=model, effort=effort,
                      slice=spec.slice, bot_name=lease.name, bot_env=lease.bot_env)
        argv = fill(tpl.get("account_argv", []), values) + fill(tpl["argv"], values)
        env = child_env(os.environ, {k: _text(v, values) for k, v in tpl.get("env", {}).items()})
        row = {k: _text(v, values) if isinstance(v, str) else v for k, v in tpl.get("row", {}).items()}
        row.update(name=spec.name, host=registry.broker_host(), cwd=folder, launch_cmd=shlex.join(argv),
                   harness=spec.harness, temporary=True, bus_name=lease.name.lower(), bot_env=lease.bot_env)
        if "stop_argv" in tpl:
            row["stop_cmd"] = shlex.join(fill(tpl["stop_argv"], values))
        registry.validate([row])
        driver = driver_for(row, self.runtime)
        in_session, used = driver.uses_session_server(row), _fields(tpl["argv"])
        if in_session or "slice" in _fields(tpl.get("account_argv")):       # the runtime or the command in front takes it
            used = used | {"slice"}
        for field in ("prompt_file", "model", "effort", "slice"):
            if values[field] and field not in used:     # the agent would never get it, without a word
                raise LaunchError("the argv for %s has no {%s}" % (spec.harness, field))
        if driver.kind(row) != "session" and "stop_cmd" not in row:
            raise LaunchError("the template for %s needs a stop_argv: it has no session to end" % spec.harness)
        if not in_session and shutil.which(argv[0], path=env["PATH"]) is None:
            raise LaunchError("no program %s" % argv[0])
        # Checked before the row is written: the registry skips both of two temporary rows that clash.
        for other in self._load_rows():
            clash = registry._claims(row) & registry._claims(other)
            if clash:
                raise LaunchError("%s already has %s" % (other["name"], ", ".join(sorted(clash))))
        if driver.alive(row, time.time()) is not False:
            raise LaunchError("something already runs as %s, or it can't be told" % spec.name)
        return row, env

    def _load_rows(self):
        loader = registry.RegistryLoader()
        rows = loader.load()
        if loader.error:
            raise LaunchError("cannot read the registry: %s" % loader.error)
        return rows

    def _write_row(self, folder_fd, row, undo):
        file, tmp = row["name"] + ".json", ".%s.tmp" % row["name"]
        fd = os.open(tmp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=folder_fd)
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(row, f)
                f.flush()
                os.fsync(f.fileno())
            os.link(tmp, file, src_dir_fd=folder_fd, dst_dir_fd=folder_fd)      # unlike a rename, never replaces a file
            undo.append(lambda: os.unlink(file, dir_fd=folder_fd))      # before the unlink below, which can fail too
        except FileExistsError:
            raise LaunchError("%s exists already in the sessions folder" % file) from None
        finally:
            os.unlink(tmp, dir_fd=folder_fd)
        seen = next((r for r in self._load_rows() if r["name"] == row["name"]), None)
        if seen is None or seen.get("stood_down") is True:
            raise LaunchError("the registry %s, see the log" % ("does not take the row" if seen is None else
                                                                "stands the agent down in this mode"))

    def _run(self, row, env, scope, ready_s):
        """Start the agent and wait until it is ready. LaunchError only when it is clear that nothing runs any more."""
        name, driver = row["name"], driver_for(row, self.runtime, started_at=time.time())
        in_session = driver.uses_session_server(row)
        try:
            if in_session:
                rt = runtime_for(self.runtime, row)
                # -i, because a session starts with the environment of the tmux server.
                rt.spawn(name, ["env", "-i"] + rt.env_prefix(env)[1:] + shlex.split(row["launch_cmd"]), cwd=row["cwd"],
                         scope=scope or None, start_server=False)
            else:                                       # with run_as the folder may be private to that account
                supervise.Supervisor._launch(row, [], "/" if row.get("run_as") else row["cwd"], "launch command", env=env)
        except SessionError as e:
            log.error("fleetctl launcher: starting %s: %s", name, e)
            why = getattr(e, "page_text", str(e))
            if "indeterminate" in why:
                raise Unclear(why) from None
            # A command that failed may have started an agent that doesn't answer yet, so end it. Not on a session server:
            # there the error can mean that someone else has a session of that name.
            over = self._end(row) if not in_session and "stop_cmd" in row else self._gone(row)
            raise (LaunchError if over else Unclear)(why) from None
        deadline, good, ready = self.clock() + ready_s, 0, None
        while self.clock() < deadline:
            ready = driver.ready(row, time.time())
            good = good + 1 if ready is True else 0
            if good == 2:                               # once may be a session that is about to end
                return
            if in_session and self._gone(row):
                raise LaunchError("%s ended right after its start" % name)
            self.sleep(POLL_S)
        if ready is False and self._end(row):
            raise LaunchError("%s was not ready after %gs, ended it" % (name, ready_s))
        raise Unclear("not known to be ready after %gs" % ready_s)

    # ---- stop ----
    def stop(self, name):
        """End a temporary agent, then remove its row and free its bot name. Raises Unclear, with everything kept, when the
        agent is not clearly gone, or when it is gone but the gate's clean-up failed or its bot name can't be freed, and
        LaunchError when it was refused. Can be run again."""
        if not _NAME.fullmatch(name):
            raise LaunchError("not an agent name: %r" % name)
        if any(r["name"] == name and r.get("temporary") is not True for r in self._load_rows()):
            raise LaunchError("%s is not a temporary agent, not stopping it" % name)
        file, claim = name + ".json", ".%s.lease" % name
        with registry._open_folder(registry.sessions_dir()) as folder_fd, contextlib.ExitStack() as stack:
            try:
                fd, _ = stack.enter_context(registry._open_row(folder_fd, claim, os.O_RDWR))
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except FileNotFoundError:
                by_hand = self._free_by_hand(name)      # a start can die between the lease and the claim file
                if by_hand:
                    raise Unclear("there is no claim file for %s, but a bot name is still leased to it, and `fleetctl stop` can't "
                                  "free that without the file. To free it, %s" % (name, by_hand)) from None
                raise LaunchError("%s is not a temporary agent that `fleetctl start` started" % name) from None
            except BlockingIOError:
                raise LaunchError("a start or stop of %s is running" % name) from None
            if os.fstat(fd).st_nlink == 0:              # stopped by another process since it was opened
                raise LaunchError("%s has just been stopped" % name)
            saved, *rest = os.pread(fd, registry.MAX_ROW_BYTES, 0).split(b"\n")     # under the lock
            cleanup = rest.pop(0) if rest and rest[0].startswith(b"[") else b""
            tried = b"".join(rest)
            row = None
            with contextlib.suppress(FileNotFoundError):
                with registry._open_row(folder_fd, file) as (_, text):
                    row = json.loads(text)
            if row is None and tried.strip():           # without the mark, the start died before it started anything
                why = ("the row file %s is missing, but %s was launched and may still run, so its bot name is kept. Once you "
                       "are sure that it is gone, delete the line `tried` from %s and run `fleetctl stop %s` again"
                       % (file, name, claim, name))
                self._page(name, why)
                raise LaunchError(why)
            if row is not None:
                registry.validate([row])
                if row.get("temporary") is not True or row["name"] != name or not registry.host_matches(
                        row, registry.broker_host()):
                    raise LaunchError("%s does not hold a temporary agent %s of this host" % (file, name))
                if not self._end(row):
                    raise Unclear("%s is not clearly gone, so its row and bot name are kept. Try again later" % name)
                # The mark goes first, so that a stop that fails below can be repeated.
                os.ftruncate(fd, len(saved) + (len(cleanup) + 1 if cleanup else 0))
                os.fsync(fd)
                os.unlink(file, dir_fd=folder_fd)
            held = self._held(saved)
            if held is None:
                self._lost_token(fd, name)
            else:
                try:
                    self.leases.release(held["name"], held["token"])
                except leases.LeaseRefused:             # an earlier stop got this far
                    log.warning("fleetctl launcher: %s no longer held the lease on %s", name, held["name"])
            if cleanup:                                 # after the release: a broken gate must not use up the bot names
                try:
                    argv = json.loads(cleanup)
                except ValueError:
                    # Cut off by a power cut. Skipping it is safe only because _append() syncs the whole line before the
                    # prepare command runs: with half a line that command never ran, so there is nothing to clean up.
                    log.warning("fleetctl launcher: the clean-up command in %s is cut off, so the gate was never prepared and "
                                "there is no clean-up", claim)
                    argv = None
                try:
                    if argv is not None:
                        providers.clean_up(argv)
                except ValueError as e:
                    raise Unclear("%s is gone and its bot name is free, but the command gate's clean-up failed (%s). "
                                  "Run `fleetctl stop %s` again" % (name, e, name)) from None
            os.unlink(claim, dir_fd=folder_fd)
        log.info("fleetctl launcher: stopped %s", name)

    @staticmethod
    def _held(saved):
        """The lease in the claim file's first line, or None when the start failed or died before all of it was there."""
        try:
            held = json.loads(saved)
        except (ValueError, RecursionError):
            return None
        whole = isinstance(held, dict) and isinstance(held.get("name"), str) and isinstance(held.get("token"), str)
        return held if whole else None

    def _lost_token(self, fd, name):
        """For a claim file without a whole token: raise Unclear while a bot name is still leased to this agent."""
        if not os.fstat(fd).st_size:
            os.ftruncate(fd, 1)     # tells a start that is just waiting for the lock to give up. Needs no disk space.
        by_hand = self._free_by_hand(name)
        if by_hand:
            raise Unclear("no agent %s runs, but its start failed before it had saved its lease, and `fleetctl stop` can't "
                          "free the bot name without that. To free it, %s. Then run `fleetctl stop %s` again"
                          % (name, by_hand, name))

    def _free_by_hand(self, name):
        """How a person frees every bot name that is still leased to this agent, "" when there is none."""
        return ", and ".join(self.leases.how_to_free(lease.name, name) for lease in self.leases.list() if lease.owner == name)

    def _gone(self, row):
        """True when the agent is clearly not there, in two looks: a gateway that restarts refuses one connection."""
        driver = driver_for(row, self.runtime)
        for wait in (POLL_S, 0):
            if driver.alive(row, time.time()) is not False:
                return False
            self.sleep(wait)
        return True

    def _end(self, row):
        """End the agent. True once it is clearly gone. A stop command runs even when nothing answers: a gateway that is
        still coming up doesn't either."""
        if "stop_cmd" in row:
            try:
                supervise.Supervisor._launch(row, [], "/", "stop command", key="stop_cmd",
                                              env=child_env(os.environ, {}))
            except SessionError as e:
                log.error("fleetctl launcher: stopping %s: %s", row["name"], e)
                return False
        elif driver_for(row, self.runtime).kind(row) == "session":
            runtime_for(self.runtime, row).kill(row["name"])
        else:
            return False
        deadline = self.clock() + STOP_WAIT_S
        while not self._gone(row):
            if self.clock() >= deadline:
                return False
            self.sleep(POLL_S)
        return True

    def _page(self, name, text):
        try:
            if self.escalation.escalate("fleetctl launcher: " + text, "launch:" + name) is True:
                return
        except Exception as e:
            log.error("fleetctl launcher: the page raised: %s", type(e).__name__)
        log.error("fleetctl launcher: not delivered: %s", text)


# ---- config ----
def from_env():
    """The configured Launcher, or None when FLEETCTL_LAUNCH_PATH is unset (the default). Raises ValueError when what it
    needs is missing or invalid."""
    path = os.environ.get("FLEETCTL_LAUNCH_PATH", "").strip()
    if not path:
        return None
    if not (registry.sessions_dir() and registry.registry_path() and registry.broker_host()):
        raise LaunchError("FLEETCTL_LAUNCH_PATH needs FLEETCTL_SESSIONS_DIR, FLEETCTL_REGISTRY_PATH and BROKER_HOST")
    store, policy = leases.from_env(), models.from_env()        # no owner_gone check: only stop() frees a bot name
    if store is None:
        raise LaunchError("FLEETCTL_LAUNCH_PATH needs valid FLEETCTL_LEASE_POOL_PATH and FLEETCTL_LEASE_STATE_DIR")
    if policy is None and any(os.environ.get(k, "").strip() for k in ("FLEETCTL_MODELS_PATH", "FLEETCTL_MODELS_CMD")):
        raise LaunchError("the FLEETCTL_MODELS_ settings are not valid")
    import fleetctl
    return Launcher(path, store, fleetctl.session_runtime_from_env(), policy, fleet_mode.from_env(),
                    supervise.escalation_from_env())

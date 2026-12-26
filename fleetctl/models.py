"""fleetctl/models.py: the model table. Says which model and effort an agent gets in each mode.

One `ModelPolicy` answers for every caller (a launcher, the supervise loop), so they cannot disagree. Two ship:

- `FileModelPolicy` reads a JSON file: agent, then mode, then `model` and an optional `effort`, or the text
  `stand-down` when the agent does not run in that mode. It is read again on every question. A missing or bad file
  is logged and the last good copy stays in use.
- `CommandModelPolicy` runs a site's own command with the agent and the mode added, under a time limit. It has to
  print one line: `model`, `model effort` or `stand-down`. Nothing is remembered between questions.

No answer is None, never a default model: an unknown agent, a mode the agent has no entry for, a command that fails.
Each is logged, once per agent and mode until the reason changes. Standing down is None too, so a caller that only
knows model_for() does not start the agent; stands_down() tells the two apart.

Off by default: from_env() returns None unless FLEETCTL_MODELS_PATH or FLEETCTL_MODELS_CMD is set, and with both set
it uses neither. Settings are in docs/fleetctl.md.
"""
import abc
import collections
import json
import logging
import math
import os
import shlex
import signal
import subprocess
import tempfile

from fleetctl.registry import _is_argv

log = logging.getLogger("eph-broker.fleetctl.models")

STAND_DOWN = "stand-down"
DEFAULT_CMD_TIMEOUT_S = 5.0
CMD_OUTPUT_LIMIT = 4096         # bytes; one line with a model and an effort stays well below
KILL_WAIT_S = 1.0               # how long to wait for a killed command to exit before leaving it behind

# effort is "" when the table names none: the caller then passes no effort at all.
ModelChoice = collections.namedtuple("ModelChoice", "model effort")


class ModelPolicy(abc.ABC):
    """Which model and effort an agent runs with in a mode. Neither method may raise."""

    @abc.abstractmethod
    def model_for(self, name, mode):
        """The ModelChoice for agent `name` in `mode`, or None: it stands down, or there is no answer (logged)."""

    @abc.abstractmethod
    def stands_down(self, name, mode):
        """True only when the policy says that `name` does not run in `mode`. False when there is no answer."""


class _NoAnswer(Exception):
    """The policy has no answer. The text is the reason, for the log."""


class _LoggedPolicy(ModelPolicy):
    """Both questions on top of one `_find`, with each missing answer logged once until its reason changes."""

    def __init__(self):
        self._logged = {}           # (name, mode) -> the reason last logged

    @abc.abstractmethod
    def _find(self, name, mode):
        """A ModelChoice or STAND_DOWN. Raises _NoAnswer with the reason."""

    def _answer(self, name, mode):
        try:
            found = self._find(name, mode)
        except _NoAnswer as e:
            if self._logged.get((name, mode)) != str(e):
                log.error("fleetctl models: no model for agent %r in mode %r: %s", name, mode, e)
            self._logged[(name, mode)] = str(e)
            return None
        self._logged.pop((name, mode), None)
        return found

    def model_for(self, name, mode):
        found = self._answer(name, mode)
        return None if found == STAND_DOWN else found

    def stands_down(self, name, mode):
        return self._answer(name, mode) == STAND_DOWN


def _is_word(value):
    """True for a model or effort that is safe as one launcher argument: printable, no spaces, not an option."""
    return isinstance(value, str) and value.isprintable() and bool(value) and " " not in value and value[0] != "-"


def _choice(model, effort=None):
    """A checked ModelChoice. Raises ValueError. `effort` None means that none was given."""
    if not _is_word(model) or model == STAND_DOWN:
        raise ValueError("model must be one word, not an option and not %r" % STAND_DOWN)
    if effort is not None and not _is_word(effort):
        raise ValueError("effort must be one word and not an option")
    return ModelChoice(model, effort or "")


# ---- the file ----
def _no_duplicates(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("%r is listed twice" % key)
        out[key] = value
    return out


def load_models(path):
    """{agent: {mode: ModelChoice or STAND_DOWN}} from a models file. One bad entry fails the whole read: raises
    ValueError naming the agent and mode, or OSError when the file cannot be read."""
    with open(path, encoding="utf-8") as f:
        try:
            data = json.load(f, object_pairs_hook=_no_duplicates)
        except RecursionError:
            raise ValueError("nested too deeply") from None
    if not isinstance(data, dict):
        raise ValueError("want an object of agents")
    table = {}
    for name, modes in data.items():
        if not isinstance(modes, dict):
            raise ValueError("agent %r: want an object of modes" % name)
        table[name] = {}
        for mode, entry in modes.items():
            where = "agent %r, mode %r: " % (name, mode)
            if entry == STAND_DOWN:
                table[name][mode] = STAND_DOWN
                continue
            if not isinstance(entry, dict):
                raise ValueError(where + "want an object with a model, or %r" % STAND_DOWN)
            unknown = sorted(set(entry) - {"model", "effort"})
            if unknown:
                raise ValueError(where + "unknown key %r" % unknown[0])
            if "effort" in entry and entry["effort"] is None:
                raise ValueError(where + "effort must be one word and not an option")
            try:
                table[name][mode] = _choice(entry.get("model"), entry.get("effort"))
            except ValueError as e:
                raise ValueError(where + str(e)) from None
    return table


class FileModelPolicy(_LoggedPolicy):
    """The JSON models file, read on every question so edits apply without a restart. A missing or bad file logs once
    per distinct problem and keeps the last good copy (no agents at all before the first good read)."""

    def __init__(self, path):
        super().__init__()
        self.path = path
        self.error = ""
        self._good = {}

    def load(self):
        try:
            self._good = load_models(self.path)
            if self.error:
                log.info("fleetctl models: %s reads again", self.path)
            self.error = ""
        except (OSError, ValueError) as e:
            err = str(e)
            if err != self.error:
                log.error("fleetctl models: %s is unusable, keeping the last good copy: %s", self.path, err)
            self.error = err
        return self._good

    def _find(self, name, mode):
        table = self.load()
        if name not in table:
            raise _NoAnswer("unknown agent")
        if mode not in table[name]:
            raise _NoAnswer("the agent has no entry for this mode")
        return table[name][mode]


# ---- the command ----
class CommandModelPolicy(_LoggedPolicy):
    """A site's command, run as `<argv> <name> <mode>` on every question. Anything but exit status 0 with one good
    line is no answer."""

    def __init__(self, argv, timeout_s=DEFAULT_CMD_TIMEOUT_S):
        super().__init__()
        self.argv = list(argv)
        self.timeout_s = timeout_s

    def _find(self, name, mode):
        for value in (name, mode):
            if not isinstance(value, str) or not value or value.startswith("-"):
                raise _NoAnswer("the agent and the mode must be non-empty and not look like an option")
        try:
            return self._parse(self._run(self.argv + [name, mode]))
        except (OSError, ValueError) as e:              # not startable, a NUL in an argument, or a bad line
            raise _NoAnswer("FLEETCTL_MODELS_CMD: %s" % e) from None

    def _run(self, argv):
        """The command's output. It goes to a file, not a pipe: a child of the command that outlives it would keep a
        pipe open and hold the caller past the time limit."""
        with tempfile.TemporaryFile() as out:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.DEVNULL,
                                    start_new_session=True)
            try:
                code = proc.wait(timeout=self.timeout_s)
            except subprocess.TimeoutExpired:
                self._kill(proc)
                raise ValueError("timed out after %gs" % self.timeout_s) from None
            if code != 0:
                raise ValueError("failed with exit status %d" % code)
            out.seek(0)
            raw = out.read(CMD_OUTPUT_LIMIT + 1)
        if len(raw) > CMD_OUTPUT_LIMIT:
            raise ValueError("printed more than %d bytes" % CMD_OUTPUT_LIMIT)
        return raw

    @staticmethod
    def _kill(proc):
        try:
            os.killpg(proc.pid, signal.SIGKILL)         # its own session, so this takes its children too
        except OSError:
            pass                                        # gone already, or another account's process (sudo)
        try:
            proc.wait(timeout=KILL_WAIT_S)
        except subprocess.TimeoutExpired:
            pass

    @staticmethod
    def _parse(raw):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("the output is not UTF-8") from None
        if not text.strip():
            raise ValueError("printed nothing")
        line = text[:-1] if text.endswith("\n") else text
        if "\n" in line:
            raise ValueError("printed more than one line")
        words = line.split()
        if words == [STAND_DOWN]:
            return STAND_DOWN
        if len(words) > 2:
            raise ValueError("want `model`, `model effort` or `%s`, got %d words" % (STAND_DOWN, len(words)))
        return _choice(*words)


# ---- config ----
def _cmd_timeout():
    raw = os.environ.get("FLEETCTL_MODELS_CMD_TIMEOUT_S", "").strip()
    if not raw:
        return DEFAULT_CMD_TIMEOUT_S
    try:
        value = float(raw)
    except ValueError:
        value = 0
    if not math.isfinite(value) or value <= 0:
        log.error("fleetctl config: FLEETCTL_MODELS_CMD_TIMEOUT_S=%r is not a finite positive number, using %s",
                  raw, DEFAULT_CMD_TIMEOUT_S)
        return DEFAULT_CMD_TIMEOUT_S
    return value


def from_env():
    """The configured ModelPolicy, or None when neither setting is set (the default) or the config is invalid.
    Keep the returned policy: the last good copy of the file lives in it."""
    path = os.environ.get("FLEETCTL_MODELS_PATH", "").strip()
    command = os.environ.get("FLEETCTL_MODELS_CMD", "").strip()
    if path and command:
        log.error("fleetctl config: FLEETCTL_MODELS_PATH and FLEETCTL_MODELS_CMD are both set, using neither")
        return None
    if path:
        return FileModelPolicy(path)
    if command:
        if not _is_argv(command):
            log.error("fleetctl config: FLEETCTL_MODELS_CMD is not a command line, no model policy")
            return None
        return CommandModelPolicy(shlex.split(command), timeout_s=_cmd_timeout())
    return None

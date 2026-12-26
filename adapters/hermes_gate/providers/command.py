"""command.py: run a gate's own program that sets up a session or cleans up after one (prepare_session, clean_up).

The program gets a minimal env (PATH=/usr/bin:/bin, HOME, plus the names in EXEC_GATE_INHERIT_ENV), cwd /, no stdin and
TIMEOUT_S seconds. Its stderr goes to ours, so whoever started the session can read why it refused.
"""
import os, signal, subprocess, tempfile

DEFAULT_INHERIT_ENV = ("TMPDIR", "LANG", "TZ")
TIMEOUT_S = 30.0
KILL_WAIT_S = 5.0           # how long a killed program may take to be gone
MAX_OUTPUT = 65536


def csv(v):
    return [x.strip() for x in (v or "").split(",") if x.strip()]


def inherit_env(env):
    """The names in EXEC_GATE_INHERIT_ENV, or the default ones. ValueError on a bad name."""
    raw = env.get("EXEC_GATE_INHERIT_ENV")
    names = csv(raw) if raw is not None else list(DEFAULT_INHERIT_ENV)
    bad = [k for k in names if not k.isidentifier()]
    if bad:
        raise ValueError("EXEC_GATE_INHERIT_ENV holds non-identifier name(s) %r" % bad)
    return names


def run(argv, env):
    """Run `argv` and return what it printed, as bytes. ValueError when it fails or takes too long."""
    child = {"PATH": "/usr/bin:/bin", "HOME": os.path.expanduser("~")}
    child.update({k: env[k] for k in inherit_env(env) if env.get(k)})
    # A file and not a pipe: a process it leaves behind can hold a pipe open, and reading would then never end.
    with tempfile.TemporaryFile() as out:
        try:
            proc = subprocess.Popen(argv, env=child, cwd="/", stdin=subprocess.DEVNULL, stdout=out,
                                    start_new_session=True)
        except (OSError, ValueError) as e:
            raise ValueError("%s did not run (%s)" % (argv[0], type(e).__name__)) from None
        try:
            code = proc.wait(timeout=TIMEOUT_S)
        except BaseException as e:
            ended = True
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except PermissionError:         # it runs as another account, and waiting for it could take for ever
                ended = False
            if ended:
                try:                        # killpg succeeds when it may signal only one process of the group
                    proc.wait(timeout=KILL_WAIT_S)
                except subprocess.TimeoutExpired:
                    ended = False
            if isinstance(e, subprocess.TimeoutExpired):
                raise ValueError("%s took longer than %gs%s" % (
                    argv[0], TIMEOUT_S, "" if ended else " and could not be ended, so it may still be running")) from None
            raise
        if code != 0:
            raise ValueError("%s exited %s" % (argv[0], code))
        text = os.pread(out.fileno(), MAX_OUTPUT + 1, 0)
    if len(text) > MAX_OUTPUT:
        raise ValueError("%s printed more than %d bytes" % (argv[0], MAX_OUTPUT))
    return text

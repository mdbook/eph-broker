"""worker_processes.py: end every process a worker run left behind.

Killing a harness, or even its process group, misses a command the harness started in a session of its own. So each
run gets a random mark, which adapters/cc.py puts in the environment of everything it launches. Child processes
inherit it, whatever their session, group or parent. end() finds them by that mark in /proc.

The mark is unique per run, so another worker, the broker and processes the worker didn't start never match. Children
of a marked process count too, also when they cleared their environment. What is missed: a process that cleared its
environment and whose marked parent is already gone. In the sandbox the kernel ends those with the PID namespace.

Linux only (/proc). Never raises.
"""
import logging
import os
import signal
import time
import uuid

log = logging.getLogger("eph-broker.worker_processes")

MARK_ENV = "EPH_WORKER_MARK"
END_TIMEOUT_S = 10      # how long end() waits for killed processes to be gone

# {(pid, start time): mark} of what an end() is killing. An exiting process loses its environment, and with it the
# mark, before it is gone, so a second end() of the same run can only learn here that it still has to wait.
_ending = {}


def new_mark():
    return uuid.uuid4().hex


def _stat(pid):
    """(state, parent pid, start time) of a process, or None if it is gone."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            fields = f.read().rsplit(b")", 1)[1].split()
        return fields[0], int(fields[1]), int(fields[19])
    except (OSError, IndexError, ValueError):
        return None


def _marked(pid, entry):
    try:
        with open(f"/proc/{pid}/environ", "rb") as f:
            return entry in f.read().split(b"\0")
    except OSError:             # gone, or another user's
        return False


def _find(mark):
    """{(pid, start time)} of the live processes that carry `mark`, and of their descendants."""
    entry = f"{MARK_ENV}={mark}".encode()
    children, found, pending = {}, set(), []
    for name in os.listdir("/proc"):
        stat = _stat(name) if name.isdigit() else None
        if stat is None or stat[0] in (b"Z", b"X"):
            continue
        process = (int(name), stat[2])
        children.setdefault(stat[1], []).append(process)
        if _marked(name, entry):
            pending.append(process)
    while pending:
        process = pending.pop()
        if process not in found and process[0] != os.getpid():
            found.add(process)
            pending += children.get(process[0], ())
    return found


def _alive(process):
    stat = _stat(process[0])
    return stat is not None and stat[2] == process[1] and stat[0] not in (b"Z", b"X")


def _kill(process):
    """SIGKILL exactly this process. The descriptor pins it, so a reused pid is never hit."""
    pid, fd = process[0], None
    try:
        try:
            fd = os.pidfd_open(pid)
        except (AttributeError, OSError):       # old kernel or a seccomp filter: check, then signal the pid
            pass
        if not _alive(process):
            return
        if fd is None:
            os.kill(pid, signal.SIGKILL)
        else:
            signal.pidfd_send_signal(fd, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except OSError as e:
        log.warning("worker processes: could not end pid %s: %s", pid, e)
    finally:
        if fd is not None:
            os.close(fd)


def end(mark, key=""):
    """End the processes of the run with this mark and wait until they are gone. Returns how many there were.
    Two threads may call it for one run: each waits also for what the other is killing.

    Call it only when the run is over: a warm worker's background commands may live on between its turns."""
    if not mark:
        return 0
    ended, clean, deadline = set(), 0, time.monotonic() + END_TIMEOUT_S
    try:
        while clean < 2:                        # twice: a process may fork and exit while one scan runs
            found = _find(mark) | {p for p, m in list(_ending.items()) if m == mark and _alive(p)}
            ended |= found
            _ending.update(dict.fromkeys(found, mark))      # before the kill, which can wake the other thread
            clean = 0 if found else clean + 1
            if found and time.monotonic() >= deadline:
                log.warning("worker processes: key=%s still running after %ss: %s", key, END_TIMEOUT_S,
                            sorted(pid for pid, _ in found))
                break
            for process in found:
                _kill(process)
            if found:
                time.sleep(0.02)
    except OSError as e:
        log.warning("worker processes: key=%s could not look for leftover processes: %s", key, e)
    for process in ended:
        if not _alive(process):
            _ending.pop(process, None)
    if ended:
        log.info("worker processes: key=%s ended %d process(es) of the finished run", key, len(ended))
    return len(ended)

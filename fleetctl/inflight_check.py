"""fleetctl/inflight_check.py: does an agent that looks idle still have something running? Asked before a force-clear.

    python3 -m fleetctl.inflight_check FOLDER [--idle-s S] [--harness NAME]

The context watcher calls check() itself, or runs this command through a registry row's `inflight_cmd`, usually a sudo
wrapper with the agent's folder fixed in it, for an agent under its own account. It prints one line of JSON,
{"state": "clear", "inflight" or "unknown", "reason": "..."}, and exits with 0 for all three.

Three checks, the last two for Claude Code only:

1. A file `.inflight` in the folder. Its first word may be an end time in epoch seconds. It never counts for longer
   than MARK_MAX_S after its own modification time.
2. A ScheduleWakeup call in one of the newest session files that is neither stopped nor due yet.
3. A session file written within the last `--idle-s` seconds.

What cannot be read is `unknown`, never `clear`. Session files hold the agent's conversation: a reason is one of the
fixed texts below, never anything read from a file. Standard library only and none of the broker's config, which the
agent's account often may not read.
"""
import argparse
import datetime
import errno
import json
import os
import re
import stat
import time

from fleetctl.tree_check import _seconds

CLEAR, INFLIGHT, UNKNOWN = STATES = ("clear", "inflight", "unknown")
CLAUDE_CODE = "claude-code"
DEFAULT_IDLE_S = 600.0
MARK_NAME = ".inflight"
MARK_MAX_S = 12 * 3600.0
SESSION_FILES = 5
SESSION_TAIL = 2 * 1024 * 1024                  # bytes read from the end of each session file
WAKEUP_MIN_S, WAKEUP_MAX_S = 60, 3600           # Claude Code moves a ScheduleWakeup delay into this range


def check(folder, idle_s=DEFAULT_IDLE_S, harness=CLAUDE_CODE, config_dir=None, now=None):
    """{"state", "reason"} for the agent working in `folder`. `config_dir` is its Claude Code config directory, by
    default this process's own."""
    now = time.time() if now is None else now
    state, reason = CLEAR, ""
    try:
        if _marked(folder, now):
            state, reason = INFLIGHT, "its folder has a current %s file" % MARK_NAME
    except OSError as e:
        state, reason = UNKNOWN, "its %s file cannot be checked: %s" % (MARK_NAME, e.strerror)
    if state == CLEAR and harness == CLAUDE_CODE:
        try:
            state, reason = _sessions(folder, idle_s, config_dir, now)
        except OSError as e:
            state, reason = UNKNOWN, "its session files cannot be read: %s" % e.strerror
    return {"state": state, "reason": reason}


def _marked(folder, now):
    """Whether the folder's mark file still counts. Raises OSError when that cannot be told."""
    try:
        fd = os.open(os.path.join(folder, MARK_NAME), os.O_RDONLY | os.O_NONBLOCK)     # a FIFO must not block
    except FileNotFoundError:
        os.stat(folder)                         # no mark is an answer, no folder is not
        return False
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(errno.EINVAL, "not a regular file")
        word = (os.read(fd, 256).split() or [b""])[0]
    finally:
        os.close(fd)
    end = st.st_mtime + MARK_MAX_S
    if re.fullmatch(rb"\d{10,20}(\.\d*)?", word):       # ten digits: the 3 in "3 builds running" is not a time
        end = min(end, float(word))
    return now < end


def _sessions(folder, idle_s, config_dir, now):
    """(state, reason) from the folder's Claude Code session files. Raises OSError when they cannot be read."""
    base = config_dir or os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    name = re.sub("[^A-Za-z0-9]", "-", os.path.realpath(folder))        # how Claude Code names the directory
    with os.scandir(os.path.join(base, "projects", name)) as entries:
        files = sorted(((e.stat().st_mtime, e.path) for e in entries if e.name.endswith(".jsonl") and e.is_file()),
                       reverse=True)
    if not files:
        return UNKNOWN, "it has no session files"
    for mtime, path in files[:SESSION_FILES]:
        if _wakeup_due(path, mtime) > now:
            return INFLIGHT, "a ScheduleWakeup timer is not due yet"
    if now - files[0][0] < idle_s:
        return INFLIGHT, "a session file was written in the last %gs" % idle_s
    return CLEAR, ""


def _wakeup_due(path, mtime):
    """When the last timer that is still set in a session file is due, in epoch seconds. 0 when none is set."""
    with open(path, "rb") as f:
        f.seek(max(0, f.seek(0, os.SEEK_END) - SESSION_TAIL))
        data = f.read(SESSION_TAIL)
    calls, failed = [], []
    for line in data.split(b"\n"):
        if b"ScheduleWakeup" not in line and b"is_error" not in line:
            continue
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError):
            continue                            # the first line is usually cut off
        message = entry.get("message") if isinstance(entry, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        for block in content if isinstance(content, list) else ():
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and block.get("name") == "ScheduleWakeup":
                args = block.get("input") if isinstance(block.get("input"), dict) else {}
                due = 0 if args.get("stop") is True else _due(entry.get("timestamp"), args.get("delaySeconds"), mtime)
                calls.append((block.get("id"), due))
            elif block.get("type") == "tool_result" and block.get("is_error") is True:
                failed.append(block.get("tool_use_id"))
    last = 0
    for call, due in calls:
        if call not in failed:                  # a refused call set or stopped nothing
            last = max(last, due) if due else 0
    return last


def _due(timestamp, delay, mtime):
    """A call's due time. A part that makes no sense is replaced by the latest it can be."""
    try:
        start = datetime.datetime.fromisoformat(timestamp.replace("Z", "+00:00")).timestamp()
    except (AttributeError, TypeError, ValueError, OverflowError):
        start = mtime
    if type(delay) not in (int, float) or delay != delay:
        delay = WAKEUP_MAX_S
    return start + min(max(delay, WAKEUP_MIN_S), WAKEUP_MAX_S)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="fleetctl.inflight_check", allow_abbrev=False,
                                     description="Say whether an agent that looks idle still has something running.")
    parser.add_argument("folder")
    parser.add_argument("--idle-s", type=_seconds, default=DEFAULT_IDLE_S)
    parser.add_argument("--harness", default=CLAUDE_CODE)
    args = parser.parse_args(argv)
    print(json.dumps(check(args.folder, args.idle_s, args.harness)))


if __name__ == "__main__":
    main()

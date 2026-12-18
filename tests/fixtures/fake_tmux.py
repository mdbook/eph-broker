#!/usr/bin/env python3
"""A fake tmux for the fleetctl per-row socket tests. Never starts a real server.

Called as `fake_tmux.py --as <account> -S <socket> [-N] <command list>`, the shape fleetctl gives a row's
`tmux_cmd`. Every call is appended to `<socket dir>/calls.jsonl` as {"as", "socket", "args"}. Each socket's
server is the file `<socket>.state` (a JSON list of session names): no file means no server running. Commands
in one list are split on a lone `;`, as tmux does.
"""
import json
import os
import sys


def main(argv):
    if argv[:1] != ["--as"] or argv[2:3] != ["-S"] or len(argv) < 5:
        sys.stderr.write("fake tmux: want --as ACCOUNT -S SOCKET ...\n")
        return 64
    who, sock, rest = argv[1], argv[3], argv[4:]
    with open(os.path.join(os.path.dirname(sock), "calls.jsonl"), "a") as f:
        f.write(json.dumps({"as": who, "socket": sock, "args": rest}) + "\n")
    no_start = rest[:1] == ["-N"]
    rest = rest[1:] if no_start else rest
    state = sock + ".state"
    if not os.path.exists(state):
        if no_start or rest[:1] != ["new-session"]:
            sys.stderr.write("no server running on %s\n" % sock)
            return 1
        sessions = []
    else:
        with open(state) as f:
            sessions = json.load(f)
    cmds, cur = [], []
    for arg in rest:
        if arg == ";":
            cmds.append(cur)
            cur = []
        else:
            cur.append(arg)
    cmds.append(cur)
    for cmd in cmds:
        code = run(cmd, sessions)
        if code:
            return code
    with open(state, "w") as f:
        json.dump(sessions, f)
    return 0


def _target(cmd):
    t = cmd[cmd.index("-t") + 1]
    return t[1:].rstrip(":") if t.startswith("=") else t


def run(cmd, sessions):
    verb = cmd[0]
    if verb == "list-sessions":
        print("\n".join("$%d" % i for i, _ in enumerate(sessions)))
        return 0
    if verb == "new-session":
        name = cmd[cmd.index("-s") + 1]
        if name in sessions:
            sys.stderr.write("duplicate session: %s\n" % name)
            return 1
        sessions.append(name)
        return 0
    if verb == "set-option":
        return 0
    name = _target(cmd)
    if name not in sessions:
        sys.stderr.write("can't find session: %s\n" % name)
        return 1
    if verb == "has-session":
        return 0
    if verb == "capture-pane":
        print("pane of %s" % name)
        return 0
    if verb == "display-message":
        fmt = cmd[-1]
        if fmt == "#{pane_in_mode}":
            print("0")
        else:
            print("\t".join(["0", "4242", "agent", "200", "50", "/srv/agents/" + name]))
        return 0
    if verb in ("send-keys", "kill-session"):
        if verb == "kill-session":
            sessions.remove(name)
        return 0
    sys.stderr.write("fake tmux: unknown command %s\n" % verb)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

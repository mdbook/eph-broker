"""fleetctl/__main__.py: operator commands for this host's registered sessions.

Run `python3 -m fleetctl attach NAME` from the operator's terminal. This does not start the control plane or
load credentials; registry and runtime settings come from the operator's environment.
"""
import argparse

from fleetctl import runtime_for, session_runtime_from_env
from fleetctl.registry import named_row
from fleetctl.runtime import SessionError


def main(argv=None):
    parser = argparse.ArgumentParser(prog="fleetctl", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    attach = commands.add_parser("attach", help="attach interactively to an agent on its row's tmux server")
    attach.add_argument("agent")
    args = parser.parse_args(argv)
    try:
        row = named_row(args.agent)
        if row.get("harness") == "hermes":
            raise SessionError("attach: %s is a hermes gateway service, it has no terminal session" % args.agent)
        runtime_for(session_runtime_from_env(), row).attach(args.agent)
    except (ValueError, SessionError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()

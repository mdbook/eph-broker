"""fleetctl/__main__.py: operator commands for this host's registered sessions, and the control plane's own process.

Run `python3 -m fleetctl attach NAME` from the operator's terminal. This does not start the control plane or
load credentials; registry and runtime settings come from the operator's environment.

`python3 -m fleetctl serve` runs the control plane without the broker (FLEETCTL_ROLE=separate, fleetctl/service.py). It
loads the broker's site config, so it belongs in a service unit, not in the operator's terminal.

`start --spec FILE` and `stop NAME` start and stop an agent for one job (fleetctl/launcher.py). They too take their
settings from the environment.

`mode show` prints the fleet's mode, and `mode set MODE --by WHO` changes it and tells the agents (fleetctl/mode_set.py).
Exit status 2 means that nothing was changed, 1 that the mode was changed but a step after it failed.
"""
import argparse
import logging
import os

from fleetctl import mode as fleet_mode, runtime_for, session_runtime_from_env
from fleetctl.leases import LeaseError
from fleetctl.registry import named_row
from fleetctl.runtime import SessionError


def _serve():
    # The zulip bus imports ticket modules that refuse to load without the site's agent roster. Nothing here reads it.
    os.environ.setdefault("BROKER_PROVENANCE_NEUTRAL", "1")
    environ = dict(os.environ)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    import site_env  # noqa: F401  loads the site config, before fleetctl.service imports what reads it
    from fleetctl import service
    service.serve(environ)


def _launch(args):
    os.environ.setdefault("BROKER_PROVENANCE_NEUTRAL", "1")     # for a page over the bus, as in _serve
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    from fleetctl import launcher
    launch = launcher.from_env()
    if launch is None:
        raise ValueError("%s is off: set FLEETCTL_LAUNCH_PATH" % args.command)
    if args.command == "stop":
        launch.stop(args.agent)
    else:
        launch.start(launcher.SessionSpec.load(args.spec))


def _mode(args):
    os.environ.setdefault("BROKER_PROVENANCE_NEUTRAL", "1")     # for the messages over the bus, as in _serve
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    source = fleet_mode.from_env()
    if source is None:
        raise ValueError("mode is off: set FLEETCTL_MODE_PATH")
    if args.action == "show":
        read = [(axis,) + source.read(axis) for axis in source.axes()]      # logs what is wrong with the file
        for axis, mode, _ in read:
            print("%s: %s" % (axis, mode))
        fine = not any(error for _, _, error in read)
    else:
        from fleetctl import mode_set
        fine = mode_set.set_mode(source, fleet_mode.FileModeSink(source.path), args.axis, args.mode, args.by, args.expect,
                                 args.dry_run, mode_set.after_cmd_from_env())
    if not fine:
        raise SystemExit(1)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="fleetctl", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    attach = commands.add_parser("attach", help="attach interactively to an agent on its row's tmux server")
    attach.add_argument("agent")
    commands.add_parser("serve", help="run the control plane as its own process (FLEETCTL_ROLE=separate)")
    commands.add_parser("start", help="start an agent for one job").add_argument("--spec", required=True, metavar="FILE")
    commands.add_parser("stop", help="stop an agent that `start` started").add_argument("agent")
    actions = commands.add_parser("mode", help="show or change the fleet's mode").add_subparsers(dest="action", required=True)
    actions.add_parser("show", help="print the mode of every axis")
    change = actions.add_parser("set", help="change the mode and tell the agents")
    change.add_argument("mode", choices=fleet_mode.MODES)
    change.add_argument("--by", required=True, metavar="WHO", help="who changes it, for the KEY_BY line")
    change.add_argument("--axis", default=fleet_mode.DEFAULT_KEY, metavar="KEY", help="default: %(default)s")
    change.add_argument("--expect", choices=fleet_mode.MODES, help="refuse unless this is the mode now")
    change.add_argument("--dry-run", action="store_true", help="check everything, but change and send nothing")
    args = parser.parse_args(argv)
    try:
        if args.command == "serve":
            return _serve()
        if args.command in ("start", "stop"):
            return _launch(args)
        if args.command == "mode":
            return _mode(args)
        row = named_row(args.agent)
        if row.get("harness") == "hermes":
            raise SessionError("attach: %s is a hermes gateway service, it has no terminal session" % args.agent)
        runtime_for(session_runtime_from_env(), row).attach(args.agent)
    except (ValueError, SessionError, LeaseError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()

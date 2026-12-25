"""fleetctl/tree_check.py: the context watcher's clean-tree check as a command, for an agent under its own account.

    python3 -m fleetctl.tree_check FOLDER [--timeout-s S] [--untracked-s S] [--ignore=NAME ...]

A registry row's `tree_cmd` is usually a sudo wrapper that ends in this command, with the agent's folder fixed in the
wrapper. The broker appends the options, because sudo drops the environment its settings are in. It runs
context.git_tree_clean on FOLDER and prints one line of JSON, {"clean": true or false, "reason": "..."}. The exit
status is 0 for both answers; anything else means there is no answer.

It reads none of the broker's config: the agent's account often may not, and the check needs none of it.
"""
import argparse
import json
import math
import os

NO_CONFIG_DIR = "/nonexistent"


def _seconds(text):
    value = float(text)
    if not math.isfinite(value) or value < 0:
        raise ValueError(text)
    return value


def main(argv=None):
    # Before the import below, which loads the broker's site config and fails on a file it may not read.
    for key in ("BROKER_CONFIG", "BROKER_SITE_ENV"):
        os.environ.pop(key, None)
    os.environ["CONFIG_DIR"] = NO_CONFIG_DIR
    from fleetctl import context

    parser = argparse.ArgumentParser(prog="fleetctl.tree_check", allow_abbrev=False,
                                     description="Say whether a folder's git tree holds unsaved work.")
    parser.add_argument("folder")
    parser.add_argument("--timeout-s", type=_seconds, default=context.DEFAULT_GIT_TIMEOUT_S)
    parser.add_argument("--untracked-s", type=_seconds, default=context.DEFAULT_UNTRACKED_S)
    parser.add_argument("--ignore", action="append", default=[], metavar="NAME")
    args = parser.parse_args(argv)
    tree = context.git_tree_clean(args.folder, timeout_s=args.timeout_s, untracked_s=args.untracked_s,
                                  ignore=args.ignore)
    print(json.dumps({"clean": tree.clean, "reason": tree.reason}))


if __name__ == "__main__":
    main()

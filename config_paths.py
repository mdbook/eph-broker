"""config_paths.py: locate operator config independently of the installed code.

BROKER_CONFIG_DIR selects operator config, not signed release content. It is a bootstrap
setting supplied by the service environment, not by a file inside the directory it selects.
Prompts and approvals default to the package; only PROMPTS_DIR and APPROVED_PROMPTS replace
those paths. Source checkouts retain their in-tree config defaults.

What the owner writes on the Settings page has two places of its own. The broker writes the text in the config directory.
Its signature is in a file that the broker only reads, beside the signatures of the package by default, where the user of
the service has no right to write in an RPM installation and where an upgrade leaves it alone.
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SEED_MARKER = ".eph-config-initialized"


def config_dir():
    return os.getenv("CONFIG_DIR") or os.getenv("BROKER_CONFIG_DIR") or os.path.join(HERE, "config")


def prompts_dir():
    return os.getenv("PROMPTS_DIR") or os.path.join(HERE, "prompts")


def approved_path():
    return os.getenv("APPROVED_PROMPTS") or os.path.join(HERE, "approved-prompts.json")


def own_prompts_dir():
    return os.path.join(config_dir(), "instructions")


def own_approved_path():
    return os.getenv("APPROVED_OWN_PROMPTS") or os.path.join(os.path.dirname(os.path.realpath(approved_path())),
                                                             "approved-own-prompts.json")


def ignored_site_prompt_copies():
    """Return (path, setting) for site prompt copies that exist but are not read.

    Older releases seeded prompts/ and approved-prompts.json into the site config directory.
    Those copies are ignored unless PROMPTS_DIR or APPROVED_PROMPTS points at them, so an
    operator edit made there silently stops applying after an upgrade.
    """
    site = config_dir()
    ignored = []
    for name, setting in (("prompts", "PROMPTS_DIR"), ("approved-prompts.json", "APPROVED_PROMPTS")):
        path = os.path.join(site, name)
        if not os.getenv(setting) and os.path.lexists(path):
            ignored.append((path, setting))
    return ignored


def _copy_missing(source, target):
    if not os.path.lexists(target):
        # Preserve ownership as well as modes, including symlinks. Never copy onto an
        # existing directory: cp -a would also change that directory's metadata.
        subprocess.run(["cp", "-a", "--", source, target], check=True)
    elif (os.path.isdir(source) and not os.path.islink(source)
          and os.path.isdir(target) and not os.path.islink(target)):
        for name in os.listdir(source):
            _copy_missing(os.path.join(source, name), os.path.join(target, name))


def seed_site_config(source, target):
    """Initialize once, merging only missing paths and preserving operator files and metadata.

    The RPM migrates an old installation before replacing its packaged files. This also lets
    source installs explicitly copy defaults once without making runtime readers write config.
    Prompts and approvals stay with the package, not in the site config seed.
    The parent may already hold an EnvironmentFile, so only the completion marker gates seeding.
    """
    marker = os.path.join(target, SEED_MARKER)
    if os.path.lexists(marker):
        return
    if os.path.islink(target):
        raise ValueError("config target must not be a symlink")
    _copy_missing(os.path.join(source, "config"), target)
    with open(marker, "x"):
        pass


if __name__ == "__main__":
    seed_site_config(HERE, sys.argv[1])

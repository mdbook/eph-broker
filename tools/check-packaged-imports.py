#!/usr/bin/env python3
"""check-packaged-imports.py: import packages from what the RPM spec actually ships, not from the checkout.

Copies every `cp -a <src> %{buildroot}/opt/eph-broker/` source named in packaging/eph-broker.spec into a temp
directory, then imports the given modules from there in an isolated interpreter. A package the spec forgets to
copy fails here instead of on an installed host.

    python3 tools/check-packaged-imports.py fleetctl fleetctl.tmux
"""
import glob
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "packaging" / "eph-broker.spec"
_CP = re.compile(r"^cp -a (\S+) %\{buildroot\}/opt/eph-broker/\s*$")


def stage(dest):
    sources = [m.group(1) for m in map(_CP.match, SPEC.read_text().splitlines()) if m]
    if not sources:
        sys.exit("check-packaged-imports: no `cp -a ... %%{buildroot}/opt/eph-broker/` lines in %s" % SPEC)
    for source in sources:
        for path in glob.glob(str(ROOT / source)):
            target = Path(dest) / os.path.basename(path)
            if os.path.isdir(path):
                shutil.copytree(path, target, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            else:
                shutil.copyfile(path, target)


def main(modules):
    if not modules:
        sys.exit("usage: check-packaged-imports.py MODULE [MODULE ...]")
    with tempfile.TemporaryDirectory(prefix="eph-pkg-") as dest:
        stage(dest)
        code = "import importlib, sys\nsys.path.insert(0, sys.argv[1])\nfor m in sys.argv[2:]:\n" \
               "    importlib.import_module(m)\n"
        r = subprocess.run([sys.executable, "-I", "-B", "-c", code, dest] + modules, check=False)
    if r.returncode != 0:
        sys.exit("check-packaged-imports: the packaged tree cannot import %s" % " ".join(modules))
    print("check-packaged-imports: ok (%s)" % " ".join(modules))


if __name__ == "__main__":
    main(sys.argv[1:])

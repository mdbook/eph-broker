#!/usr/bin/env python3
"""check-packaging.py: import modules from what the packages actually ship, not from the checkout.

For each package recipe (the RPM spec's `cp -a <src> %{buildroot}/opt/eph-broker/` lines and the Dockerfile's
`COPY <src> <dst>` lines) this stages exactly those files into a temp dir and imports the listed modules there
in a fresh interpreter. A package directory the recipe forgets to ship (for example fleetctl/) fails here
instead of on the installed host. The Docker copy also applies .dockerignore the way `docker build` does, so a
directory the Dockerfile copies but the default-deny .dockerignore never allows fails here too.

    python3 tools/check-packaging.py            # the default modules
    python3 tools/check-packaging.py mod ...    # other modules
"""
import glob, os, re, shutil, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPEC = os.path.join(ROOT, "packaging", "eph-broker.spec")
DOCKERFILE = os.path.join(ROOT, "Dockerfile")
DOCKERIGNORE = os.path.join(ROOT, ".dockerignore")
DEFAULT_MODULES = ("fleetctl.zulip_bus",)

_SPEC_CP = re.compile(r"^cp -a (\S+) %\{buildroot\}/opt/eph-broker/\s*$")
_DOCKER_COPY = re.compile(r"^COPY (\S+) (\S+)\s*$")


def spec_copies(path=SPEC):
    """[(src, dst)] from the spec's install section; dst is relative to the install root."""
    out = []
    with open(path) as f:
        for line in f:
            m = _SPEC_CP.match(line.strip())
            if m:
                out.append((m.group(1), "./"))
    return out


def docker_copies(path=DOCKERFILE):
    """[(src, dst)] from the Dockerfile's COPY lines (no --from or flags); dst is relative to WORKDIR."""
    out = []
    with open(path) as f:
        for line in f:
            m = _DOCKER_COPY.match(line.strip())
            if m:
                out.append((m.group(1), m.group(2)))
    return out


def _pattern_regex(pattern):
    """Regex for one .dockerignore pattern, following Docker's matcher: `*` and `?` stay inside one path
    segment, `**` spans any number of segments, `[...]` is a character class."""
    out, i = "", 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**", i):
            i += 2
            if pattern.startswith("/", i):
                out += "(.*/)?"
                i += 1
            else:
                out += ".*"
            continue
        if c == "*":
            out += "[^/]*"
        elif c == "?":
            out += "[^/]"
        elif c == "[" and pattern.find("]", i + 1) > 0:
            j = pattern.find("]", i + 1)
            cls = pattern[i + 1:j]
            out += "[" + ("^" + cls[1:] if cls.startswith(("!", "^")) else cls) + "]"
            i = j
        elif c == "\\" and i + 1 < len(pattern):
            i += 1
            out += re.escape(pattern[i])
        else:
            out += re.escape(c)
        i += 1
    return re.compile("^" + out + "$")


def dockerignore_rules(path=DOCKERIGNORE):
    """[(regex, is_exception)] from a .dockerignore, in file order. A missing file means no rules."""
    rules = []
    if not os.path.exists(path):
        return rules
    with open(path) as f:
        for line in f:
            pat = line.strip()
            if not pat or pat.startswith("#"):
                continue
            neg = pat.startswith("!")
            if neg:
                pat = pat[1:].strip()
            pat = os.path.normpath(pat).replace(os.sep, "/").lstrip("/")
            if pat in ("", "."):
                continue
            rules.append((_pattern_regex(pat), neg))
    return rules


def docker_ignored(rel, rules):
    """True when .dockerignore keeps checkout-relative path `rel` out of the build context. As in Docker, a
    pattern matches a path or any of its parent directories, and the last matching pattern wins."""
    parts = rel.replace(os.sep, "/").strip("/").split("/")
    candidates = ["/".join(parts[:n]) for n in range(1, len(parts) + 1)]
    ignored = False
    for rx, neg in rules:
        if any(rx.match(c) for c in candidates):
            ignored = not neg
    return ignored


def stage(copies, dest, ignored=None):
    """Copy each (src, dst) from the checkout into dest the way cp -a / COPY would. `ignored(rel)` drops
    checkout-relative files that never reach the build (the Docker context after .dockerignore); a source
    with nothing left after that is missing, as it is for `docker build`."""
    ignored = ignored or (lambda rel: False)

    def kept(path):
        return not ignored(os.path.relpath(path, ROOT))

    def survives(m):
        if not os.path.isdir(m):
            return kept(m)
        return any(kept(os.path.join(r, f)) for r, _, fs in os.walk(m) for f in fs)

    def skip(d, names):
        return {n for n in names if n == "__pycache__"
                or (not os.path.isdir(os.path.join(d, n)) and not kept(os.path.join(d, n)))}

    for src, dst in copies:
        matches = sorted(glob.glob(os.path.join(ROOT, src.rstrip("/"))))
        if not matches:
            raise FileNotFoundError(f"packaged path {src!r} does not exist in the checkout")
        matches = [m for m in matches if survives(m)]
        if not matches:
            raise FileNotFoundError(f"packaged path {src!r} is excluded from the build context")
        for m in matches:
            if os.path.isdir(m):
                into_root = dst.rstrip("/") in ("", ".")      # `cp -a adapters <root>/` lands at <root>/adapters
                target = os.path.join(dest, os.path.basename(m)) if into_root else os.path.join(dest, dst)
                shutil.copytree(m, target, dirs_exist_ok=True, ignore=skip)
            else:
                target = os.path.join(dest, dst)
                if dst.endswith("/"):
                    os.makedirs(target, exist_ok=True)
                    target = os.path.join(target, os.path.basename(m))
                else:
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                shutil.copy2(m, target)


def import_in(dest, modules):
    """Import `modules` with only `dest` on sys.path (isolated mode, no site config). Returns (ok, output)."""
    code = "import importlib, sys; sys.path.insert(0, sys.argv[1]); [importlib.import_module(m) for m in sys.argv[2:]]"
    # This checks packaging, not site agents: run without a provenance roster (none is staged from the checkout).
    env = dict(os.environ, BROKER_SITE_ENV=os.devnull, BROKER_PROVENANCE_NEUTRAL="1", PYTHONDONTWRITEBYTECODE="1")
    out = subprocess.run([sys.executable, "-I", "-c", code, dest] + list(modules), cwd=dest, env=env,
                         capture_output=True, text=True, timeout=60)
    return out.returncode == 0, (out.stdout + out.stderr).strip()


def check(modules=DEFAULT_MODULES):
    """Return a list of failure strings, empty when every recipe can import every module."""
    failures = []
    rules = dockerignore_rules()
    recipes = (("rpm spec", spec_copies(), None),
               ("Dockerfile", docker_copies(), lambda rel: docker_ignored(rel, rules)))
    for name, copies, ignored in recipes:
        with tempfile.TemporaryDirectory(prefix="eph-pkg-") as d:
            try:
                stage(copies, d, ignored)
            except (OSError, shutil.Error) as e:
                failures.append(f"{name}: staging failed: {e}")
                continue
            ok, output = import_in(d, modules)
            if not ok:
                failures.append(f"{name}: import {', '.join(modules)} failed:\n{output}")
    return failures


if __name__ == "__main__":
    mods = tuple(sys.argv[1:]) or DEFAULT_MODULES
    fails = check(mods)
    for f in fails:
        print(f"  FAIL  {f}")
    if fails:
        sys.exit(1)
    print(f"  PASS  packaged files import {', '.join(mods)} (rpm spec, Dockerfile + .dockerignore)")

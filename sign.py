"""sign.py: `eph-broker sign <kind>`, how a person signs the instructions of a worker on the host.

Workers follow only text whose sha256 is signed (prompts.py). This shows the whole text, asks, and writes the checksum of
exactly the bytes that were on the screen. It needs a terminal and a typed yes. There is no option that skips the question
and no request that gets here: nothing in the broker imports this file (tests/test_instructions.py checks it).

A signature goes where the broker looks for it: approved-prompts.json for the prompts of the package, approved-own-prompts.json
for the ones written on the Settings page (config_paths.py). Whoever runs it needs the right to write that file.
"""
import argparse, hashlib, json, os, sys

import config_paths
from prompts import OWN, PromptLoader, unseen


class Refused(Exception):
    """Why nothing was signed, for the person at the terminal."""


def visible(text):
    """The text with everything that a terminal would act on, or not show, written out: escape codes, a lone carriage return,
    characters without a width or that turn the direction. Nothing in it can hide a part of it."""
    return "".join(c if c in "\n\t" or not unseen(c) else c.encode("unicode_escape").decode("ascii") for c in text)


def _routes():
    """The kinds of work of the owner: [{"id", "prompt"}] of the settings as they are saved now."""
    import site_env
    rows = None if os.getenv("ROUTES_PATH") else site_env.section("routes")
    if rows is None:
        try:
            with open(os.getenv("ROUTES_PATH") or os.path.join(config_paths.config_dir(), "routes.json"), encoding="utf-8") as f:
                rows = json.load(f).get("routes")
        except (OSError, ValueError, AttributeError):
            rows = None
    return [r for r in rows if isinstance(r, dict) and isinstance(r.get("prompt"), str)] if isinstance(rows, list) else []


def _loader():
    return PromptLoader(config_paths.prompts_dir(), config_paths.approved_path())


def name_of(asked):
    """The "<domain>/<class>" that is meant: that name itself, or the name of a kind of work."""
    import routing
    if routing._CONFIG_ROUTE_PROMPT_RE.fullmatch(asked):
        domain, prompt_class = asked.split("/")
        if os.path.lexists(_loader().place(prompt_class, domain)[0]):
            return asked
    found = [r["prompt"] for r in _routes() if r.get("id") == asked] or [
        "%s/%s" % (e[2].domain, e[2].prompt_class) for e in routing.PROFILES if e[2].row_key == asked]
    if not found or not routing._CONFIG_ROUTE_PROMPT_RE.fullmatch(found[0]):
        raise Refused("There are no instructions and no kind of work called %s. Looked in %s and %s"
                      % (visible(asked)[:80], config_paths.prompts_dir(), config_paths.own_prompts_dir()))
    return found[0]


def _signatures(path):
    try:
        with open(path, encoding="utf-8") as f:
            found = json.load(f)
        if isinstance(found, dict):
            return found
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        pass
    raise Refused("%s can't be read. Repair it first, nothing was changed" % path)


def sign(asked):
    """Show, ask, write. -> the exit code."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise Refused("This needs a terminal: a person reads the text and answers")
    name = name_of(asked)
    domain, _, prompt_class = name.partition("/")
    path, signed = _loader().place(prompt_class, domain)
    if domain == OWN and (os.path.islink(path) or not os.path.isfile(path)):
        raise Refused("%s is not a file" % path)
    try:
        state, raw = _loader().read(prompt_class, domain)
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise Refused("%s can't be read (%s)" % (path, type(e).__name__)) from None
    if state == "ok":
        print("%s is signed already, as it is now in %s" % (name, path))
        return 0
    digest = hashlib.sha256(raw).hexdigest()
    _signatures(signed)                 # a file that can't be used is said before anybody reads the text
    line = "-" * 72
    print("%s\n%s\n%s\n%s" % (path, line, visible(text).rstrip("\n"), line))
    lines = text.count("\n") + (not text.endswith("\n"))
    print("%s, %s. %d lines, %d characters, sha256 %s"
          % (name, "never signed before" if state == "new" else "changed since it was signed", lines, len(text), digest))
    used = [str(r.get("id")) for r in _routes() if r["prompt"] == name]
    if used:
        print("Used by: %s" % visible(", ".join(used)))
    try:
        answer = input("Workers will follow this text. Type yes to sign it: ")
    except EOFError:
        answer = ""
    if answer.strip().lower() != "yes":
        print("Nothing was signed.")
        return 1
    from settings_file import _write
    doc = {**_signatures(signed), name: digest}
    try:
        _write(signed, (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8"), mode=0o644)
    except OSError as e:
        raise Refused("%s can't be written (%s). Run this as a user who may write there, on most hosts that is root"
                      % (signed, type(e).__name__)) from None
    print("Signed in %s" % signed)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="eph-broker", description="Commands for the host that the broker runs on.")
    sub = parser.add_subparsers(dest="command", metavar="command")
    signing = sub.add_parser("sign", help="read the instructions of a kind of work and sign them",
                             description="Shows the whole text, asks, and writes its checksum. Workers follow only signed text.")
    signing.add_argument("kind", help="the kind of work, or its instructions as <domain>/<class>")
    given = parser.parse_args(argv)
    if given.command != "sign":
        parser.print_help()
        return 2
    try:
        return sign(given.kind)
    except Refused as e:
        print(e, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nNothing was signed.", file=sys.stderr)
        return 1

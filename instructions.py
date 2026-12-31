"""instructions.py: the instructions that somebody writes on the Settings page.

The text goes through the same build as every other prompt (tools/render-prompts.py): it is one section of a manifest, and
modules/own.json says what stands around it for each thing that a kind of work may do. The rules and the way to answer come
after it. Manifest and prompt land in CONFIG_DIR/instructions/yours/.

Nothing here can sign. The prompt is a file like any other until somebody signs it on the host (`eph-broker sign`), and
until then no worker starts with it (prompts.py). A text is never written over another one: a change gets a new name, so
what is signed stays as it is and undo finds it again.
"""
import importlib.util, json, os, shlex, shutil, unicodedata

import config_paths
import site_env
from prompts import OWN, unseen

MOST = 20000                            # characters of a text
HEADING = "## Your instructions"
MAY = ("read", "code", "general")
FOLDERS = ("CONFIG_DIR", "BROKER_CONFIG_DIR", "BROKER_SITE_ENV", "BROKER_CONFIG", "PROMPTS_DIR", "APPROVED_PROMPTS",
           "APPROVED_OWN_PROMPTS", "ROUTES_PATH")


class Refused(ValueError):
    """Why this text can't be used, in words for the page that fit after "This"."""


def _at(*parts):
    return os.path.join(config_paths.HERE, *parts)


def _base(may):
    """{"sections", "vars"} that a text of this kind is built with."""
    with open(_at("modules", "own.json"), encoding="utf-8") as f:
        base = json.load(f)[may]
    if isinstance(base, str):
        with open(_at("workers", *base.split("/")) + ".json", encoding="utf-8") as f:
            base = json.load(f)
    return {"sections": list(base["sections"]), "vars": dict(base.get("vars", {}))}


def available():
    """Whether this installation can build prompts. A container image comes without the parts."""
    return os.path.isfile(_at("tools", "render-prompts.py")) and os.path.isfile(_at("modules", "own.json"))


def clean(text):
    """The text as it is kept. Raises Refused for one with something in it that a reader would not see."""
    if not isinstance(text, str):
        raise Refused("must be a text")
    text = "".join(" " if unicodedata.category(c) == "Zs" else c for c in text.replace("\r\n", "\n").replace("\r", "\n"))
    text = text.replace("\ufe0f", "")       # it only asks for the colored look of an emoji, which is there without it
    if not text.strip():
        raise Refused("needs some words")
    if len(text) > MOST:
        raise Refused("has room for %d characters, not %d" % (MOST, len(text)))
    odd = next((c for c in text if c not in "\n\t" and unseen(c)), "")
    if odd:
        raise Refused("has a character in it that nobody can see (U+%04X). Take it out" % ord(odd))
    return text.strip("\n")


def build(name, text, may):
    """(manifest, prompt) for the instructions "yours/<class>"."""
    if may not in MAY:
        raise Refused("can't be written for %s here" % str(may)[:40])
    base = _base(may)
    at = next((i for i, s in enumerate(base["sections"]) if isinstance(s, str) and s.startswith("constraints/")),
              len(base["sections"]))
    manifest = {"_comment": "Written on the Settings page. The broker reads the .md beside this file, and only once it is "
                            "signed: eph-broker sign " + name,
                "domain": OWN, "class": name.partition("/")[2], "may": may, "vars": base["vars"],
                "sections": [*base["sections"][:at], {"heading": HEADING, "text": text}, *base["sections"][at:]]}
    spec = importlib.util.spec_from_file_location("render_prompts", _at("tools", "render-prompts.py"))
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    try:
        return manifest, tool.compose(manifest, name)
    except SystemExit as e:             # the tool ends itself when a module needs something that is not set
        raise Refused("can't be built: %s" % e) from None


def _paths(name):
    import routing
    if not isinstance(name, str) or not routing._CONFIG_ROUTE_PROMPT_RE.fullmatch(name) or len(name) > 80 \
            or name.partition("/")[0] != OWN:
        raise Refused("needs a name like %s/report" % OWN)
    stem = os.path.join(config_paths.own_prompts_dir(), *name.split("/"))
    return stem + ".json", stem + ".md"


def _new_file(path, text):
    """Make a file that was not there. Never writes into one that is, or through a link."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o644)
    with os.fdopen(fd, "wb") as f:
        f.write(text.encode("utf-8"))
        f.flush()
        os.fsync(f.fileno())


def write(name, text, may):
    """Build the text and put it down, not signed. Returns the files that were made. Raises Refused or OSError."""
    paths = _paths(name)
    manifest, prompt = build(name, clean(text), may)
    if any(os.path.lexists(p) for p in (*paths, os.path.join(config_paths.prompts_dir(), *name.split("/")) + ".md")):
        raise Refused("needs another name, %s is taken" % name)
    os.makedirs(os.path.dirname(paths[0]), mode=0o755, exist_ok=True)
    made = []
    try:
        for path, words in zip(paths, (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", prompt)):
            _new_file(path, words)
            made.append(path)
    except BaseException:
        drop(made)
        raise
    return made


def drop(made):
    """Take files away that write() just made, for a save that did not happen."""
    for path in made:
        try:
            os.unlink(path)
        except OSError:
            pass


def about(name):
    """{"text": what somebody wrote, without what is built around it, "may": what for}, {} when it can't be told."""
    try:
        with open(_paths(name)[0], encoding="utf-8") as f:
            manifest = json.load(f)
        found = [s["text"] for s in manifest["sections"] if isinstance(s, dict) and s.get("heading") == HEADING]
        ok = len(found) == 1 and isinstance(found[0], str) and manifest["may"] in MAY
        return {"text": found[0], "may": manifest["may"]} if ok else {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def command():
    """What signs on this host, for the page to show with the name behind it. What only the service was told comes along,
    because a shell on the host would look somewhere else."""
    signed, service = config_paths.own_approved_path(), site_env.SERVICE_ENV
    here = os.access(signed if os.path.exists(signed) else os.path.dirname(signed), os.W_OK)
    told = ["%s=%s" % (n, shlex.quote(service[n])) for n in FOLDERS
            if service.get(n) and not (n == "BROKER_CONFIG_DIR" and service[n] == "/etc/eph-broker")]
    # a unit may have a short PATH, so the usual places count too
    found = shutil.which("eph-broker") or shutil.which("eph-broker", path="/usr/bin:/usr/local/bin")
    return " ".join([*([] if here else ["sudo"]), *(["env", *told] if told else []),
                     "eph-broker" if found else shlex.quote(_at("tools", "eph-broker")), "sign"])

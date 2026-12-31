#!/usr/bin/env python3
"""prompts.py: hash-gate packaged prompts or explicitly configured overrides.

config_paths selects package prompts and approved-prompts.json by default, independently of
the site config directory. Explicit overrides use the same gate, with no package fallback.

MECHANISM ONLY. The prompt CONTENT needs the owner's sign-off: a prompt file only RUNS if its
sha256 matches the approved digest in approved-prompts.json. A missing entry or a mismatch raises
PromptNotApproved and nothing spawns; changing a prompt means re-rendering it and signing the new
digest.

Instructions written on the Settings page are "yours/<class>". They and their signatures have a place of their own
(config_paths.py) and pass the same gate. The broker never writes a signature: sign.py on the host does.

Value-free: the gate compares hashes; it neither generates nor embeds a prompt.
"""
import hashlib, json, os, logging

import config_paths

log = logging.getLogger("eph-broker.prompts")


OWN = "yours"                           # the domain of what is written on the page


class PromptNotApproved(Exception):
    pass


# Characters that count as printable and still draw nothing: fillers, vowel signs without a shape, variation selectors.
# Not all of category Mn, normal accents are in it. viewer/ask.py is installed without this file and has the same list
# (tests/test_viewer_ask.py compares them).
UNSEEN = frozenset("\u034f\u115f\u1160\u17b4\u17b5\u180b\u180c\u180d\u180f\u2800\u3164\uffa0").union(
    map(chr, range(0xFE00, 0xFE10)), (chr(ord("\N{VARIATION SELECTOR-17}") + i) for i in range(240)))


def unseen(c):
    """Whether somebody who reads a text would not see this character. True for a line break and a tab too."""
    return not c.isprintable() or c in UNSEEN


def warn_ignored_site_copies(ignored, packaged_prompts_dir):
    """Startup diagnostic only: name stale site prompt copies the broker does not read."""
    if not ignored:
        return
    log.warning("stale site prompt copy ignored: %s; the broker reads the packaged prompts in %s. "
                "Diff the site copy against the package; to keep running it, set %s",
                ", ".join(path for path, _ in ignored), packaged_prompts_dir,
                " and ".join(f"{setting}={path}" for path, setting in ignored))


class PromptLoader:
    def __init__(self, prompts_dir, approved_path, domain="ansible"):
        self.prompts_dir = prompts_dir
        self.approved_path = approved_path
        self.domain = domain

    def _read_approved(self, path=None):
        try:
            with open(path or self.approved_path) as f:
                return json.load(f)          # {"<domain>/<class>": "<sha256>"}
        except (OSError, ValueError):
            return {}

    def warn_override_drift(self, packaged_approved_path):
        """Startup diagnostic only; never alter approvals or relax the per-launch gate."""
        if os.path.realpath(self.approved_path) == os.path.realpath(packaged_approved_path):
            return
        packaged = PromptLoader(self.prompts_dir, packaged_approved_path)._read_approved()
        override = self._read_approved()
        if not isinstance(packaged, dict) or not isinstance(override, dict):
            return
        drifted = sorted(key for key in packaged.keys() | override.keys()
                         if packaged.get(key) != override.get(key))
        if drifted:
            log.warning("APPROVED_PROMPTS %s: approved hashes differ from the package for %s; "
                        "diff the configured prompts against the package for stale copies",
                        self.approved_path, ", ".join(drifted))

    def place(self, prompt_class, domain=None):
        """(the file with the text, the file with its signature). A yours/ file in the prompts folder wins, as before the
        page could write any."""
        d = domain or self.domain
        path = os.path.join(self.prompts_dir, d, f"{prompt_class}.md")
        if d == OWN and not os.path.lexists(path):
            return os.path.join(config_paths.own_prompts_dir(), d, f"{prompt_class}.md"), config_paths.own_approved_path()
        return path, self.approved_path

    def sha256(self, prompt_class, domain=None):
        path, _ = self.place(prompt_class, domain)
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest(), path

    def read(self, prompt_class, domain=None):
        """(state, the bytes): "ok" is signed, "new" never was, "changed" is another text than the signed one. Raises OSError
        without a file."""
        path, signed = self.place(prompt_class, domain)
        with open(path, "rb") as f:
            raw = f.read()
        approved = self._read_approved(signed)
        want = approved.get(f"{domain or self.domain}/{prompt_class}") if isinstance(approved, dict) else None
        if want is None:
            return "new", raw
        return ("ok" if want == hashlib.sha256(raw).hexdigest() else "changed"), raw

    def load(self, prompt_class, domain=None):
        """Return the prompt text ONLY if its sha256 is the approved (signed-off) digest.

        domain defaults to self.domain (for single-domain callers). Multi-domain
        callers thread the route's domain so both the prompts/<domain>/<class>.md path and the
        <domain>/<class> approved-prompts.json key resolve from that domain, not the frozen one.
        The file is read once: the text that is returned is the text that was hashed.
        """
        d = domain or self.domain
        state, raw = self.read(prompt_class, d)
        if state != "ok":
            digest, signed = hashlib.sha256(raw).hexdigest(), self.place(prompt_class, d)[1]
            if state == "new":
                raise PromptNotApproved(
                    f"{d}/{prompt_class} has no approved sha256 in {signed} "
                    f"(operator sign-off required before this prompt can run). computed={digest}")
            raise PromptNotApproved(
                f"{d}/{prompt_class} sha256 mismatch: file={digest}, not the one approved in {signed} "
                f"- prompt changed since sign-off; refusing to run")
        return raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")

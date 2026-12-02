#!/usr/bin/env python3
"""prompts.py: hash-gate packaged prompts or explicitly configured overrides.

config_paths selects package prompts and approved-prompts.json by default, independently of
the site config directory. Explicit overrides use the same gate, with no package fallback.

MECHANISM ONLY. The prompt CONTENT needs the owner's sign-off: a prompt file only RUNS if its
sha256 matches the approved digest in approved-prompts.json. A missing entry or a mismatch raises
PromptNotApproved and nothing spawns; changing a prompt means re-rendering it and signing the new
digest.

Value-free: the gate compares hashes; it neither generates nor embeds a prompt.
"""
import hashlib, json, os, logging

log = logging.getLogger("eph-broker.prompts")


class PromptNotApproved(Exception):
    pass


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

    def _read_approved(self):
        try:
            with open(self.approved_path) as f:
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

    def sha256(self, prompt_class, domain=None):
        d = domain or self.domain
        path = os.path.join(self.prompts_dir, d, f"{prompt_class}.md")
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest(), path

    def load(self, prompt_class, domain=None):
        """Return the prompt text ONLY if its sha256 is the approved (signed-off) digest.

        domain defaults to self.domain (for single-domain callers). Multi-domain
        callers thread the route's domain so both the prompts/<domain>/<class>.md path and the
        <domain>/<class> approved-prompts.json key resolve from that domain, not the frozen one.
        """
        d = domain or self.domain
        digest, path = self.sha256(prompt_class, d)
        approved = self._read_approved().get(f"{d}/{prompt_class}")
        if approved is None:
            raise PromptNotApproved(
                f"{d}/{prompt_class} has no approved sha256 in {self.approved_path} "
                f"(operator sign-off required before this prompt can run). computed={digest}")
        if approved != digest:
            raise PromptNotApproved(
                f"{d}/{prompt_class} sha256 mismatch: file={digest} approved={approved} "
                f"- prompt changed since sign-off; refusing to run")
        with open(path, encoding="utf-8") as f:
            return f.read()

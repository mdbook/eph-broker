#!/usr/bin/env python3
"""Native GitHub Issues intake and summary comments.

This first increment only admits issues.opened. PRs, comments and reviews are deliberately
ignored until there is a separate, read-only PR route. No payload URL is used for API calls.
Secrets are looked up by environment-variable NAME at call time; missing secrets fail closed.
"""
import hashlib
import hmac
import json
import logging
import os
import re
import urllib.request

import gitlab_mr
import poster
import tickets
from ticket_fetch import MAX_TICKET_TEXT
import trackers
from trackers import Tracker

log = logging.getLogger("eph-broker.trackers.github")

GITHUB_WEBHOOK_SECRET_ENV = os.getenv("GITHUB_WEBHOOK_SECRET_ENV", "GITHUB_WEBHOOK_SECRET")
GITHUB_TOKEN_ENV = os.getenv("GITHUB_TOKEN_ENV", "GITHUB_TOKEN")
_NATIVE_RE = re.compile(r"([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#([1-9][0-9]*)", re.ASCII)
_NoRedirect = trackers.NoRedirect


def parse_ref(ref, name="github"):
    """(owner/repo, number), or None; refuse path/query injection and noncanonical numbers."""
    if tickets.tracker_of(ref) != name:
        return None
    m = _NATIVE_RE.fullmatch(ref.partition(":")[2])
    if not m or any(p in (".", "..") for p in m[1].split("/")):
        return None
    return m[1].lower(), int(m[2])


@trackers.provider
class GitHubTracker(Tracker):
    name = kind = "github"
    about = {
        "name": "GitHub issues", "noun": "issue", "starts": ["new"],
        "can": {"comment": True, "label": "Not built yet", "assign": "Not built yet"},
        "site": "github.com", "note": "Only github.com for now. Its merge requests open on GitLab.",
        "fields": [
            trackers.AUTHORS,
            {"f": "bot", "setting": "GITHUB_BOT_LOGIN", "as": "who", "label": "Ignore issues from", "none": "Nobody",
             "hint": "The account that writes the comments, so the broker never answers itself. Bot accounts are always "
                     "ignored."}],
        "maps": {"label": "Issues from these GitHub repos", "add": "Add a repo", "like": r"^[\w.-]+/[\w.-]+$",
                 "bad": "is not a repo. It looks like owner/name."},
        "secrets": [{"key": "token", "use": "Reads and writes issues", "env": "TOKEN"},
                    {"key": "webhook", "use": "Checks what GitHub sends, any long random text", "env": "WEBHOOK_SECRET"}],
        "hook": "/webhooks/github",
        "where": "In the repo on GitHub under Settings, Webhooks. Content type application/json, the same secret, only the "
                 "event Issues."}
    secrets_today = {"token": lambda: GITHUB_TOKEN_ENV, "webhook": lambda: GITHUB_WEBHOOK_SECRET_ENV}

    def test(self):
        me = trackers.ask("https://api.github.com/user", {"Authorization": "Bearer " + self.secret("token"),
                                                          "X-GitHub-Api-Version": "2022-11-28"}, "GitHub")
        return trackers.answers_as("GitHub", me.get("login") if isinstance(me, dict) else None)

    def verify(self, headers, raw):
        secret = self.secret("webhook")
        signature = headers.get("X-Hub-Signature-256")
        if not secret or not isinstance(signature, str) or not isinstance(raw, bytes):
            return False
        expected = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected.encode(), signature.encode())

    def normalize(self, headers, payload):
        """Opened issues only, using the actor (not the issue author) for the existing author gate."""
        if headers.get("X-GitHub-Event") != "issues" or not isinstance(payload, dict) \
                or payload.get("action") != "opened":
            return []
        issue, repo, sender = (payload.get(k) for k in ("issue", "repository", "sender"))
        if not all(isinstance(v, dict) for v in (issue, repo, sender)):
            return []
        n, project, doer = issue.get("number"), repo.get("full_name"), sender.get("login")
        if type(n) is not int or n <= 0 or not isinstance(project, str) \
                or not isinstance(doer, str) or not doer or len(doer) > 100 \
                or any(c.isspace() or ord(c) < 32 for c in doer):
            return []
        ref = f"{self.name}:{project.lower()}#{n}"
        if parse_ref(ref, self.name) is None or "pull_request" in issue or issue.get("state") != "open":
            return []
        title, body = issue.get("title"), issue.get("body")
        if not isinstance(title, str) or not isinstance(body, (str, type(None))):
            return []
        evt = {"source": self.name, "event_name": "issues.opened", "ref": ref,
               "repo": project.lower(), "issue": n, "title": title[:MAX_TICKET_TEXT],
               "body": (body or "")[:MAX_TICKET_TEXT], "web_url": self.url(ref),
               "doer": doer, "sender_type": sender.get("type")}
        return [] if self.is_self(evt) else [evt]

    def is_self(self, evt):
        bot = (os.getenv("GITHUB_BOT_LOGIN", "") if self.first else self.entry.get("bot") or "").lower()
        if not self.first and evt.get("sender_type") != "User":
            return True                    # GitHub always says what a sender is; an added connection refuses the rest
        return evt.get("sender_type") == "Bot" or bool(
            bot and str(evt.get("doer") or "").lower() == bot)

    def url(self, ref):
        p = parse_ref(ref, self.name)
        return f"https://github.com/{p[0]}/issues/{p[1]}" if p else ""

    def can_comment(self, ref):
        return parse_ref(ref, self.name) is not None and bool(self.secret("token"))

    def comment(self, ref, html_body, run_id):
        """Best-effort issue comment. No token, invalid ref or HTTP failure means no write.

        Keep the run marker for future comment intake; defuse mentions and cross-references just
        like GitLab issue notes. Never log response bodies, which may contain reflected input.
        """
        p, token = parse_ref(ref, self.name), self.secret("token")
        if p is None or not token:
            return False
        try:
            body = poster.stamp(gitlab_mr.defuse_text(gitlab_mr.break_refs(
                str(html_body or "")[:MAX_TICKET_TEXT])), run_id)
            req = urllib.request.Request(
                f"https://api.github.com/repos/{p[0]}/issues/{p[1]}/comments",
                data=json.dumps({"body": body}).encode(), method="POST",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                         "Content-Type": "application/json", "X-GitHub-Api-Version": "2022-11-28"})
            with urllib.request.build_opener(_NoRedirect()).open(req, timeout=15) as response:
                return response.status == 201
        except Exception as e:             # never wedge a broker turn on a lost comment
            log.warning("github comment failed for %s (%s)", ref, type(e).__name__)
        return False

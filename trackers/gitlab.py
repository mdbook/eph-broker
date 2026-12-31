#!/usr/bin/env python3
"""trackers/gitlab.py: write-back to GitLab issues (docs/trackers.md, step 3, write half).

Intake stays in forge.py (`POST /webhooks/gitlab`). This adapter only answers on the issue: `comment` posts an
issue note and `url` links it. The token is read by NAME at call time: `GITLAB_ISSUE_TOKEN`
(`GITLAB_ISSUE_TOKEN_ENV`), falling back to the MR token, so an install that opens MRs also comments without a
second secret. No token, no call. The write goes through gitlab_mr._api, which defuses quick actions and
@mentions.
Fetch, label and assign keep the fail-closed defaults.
"""
import logging
import os
import re
import urllib.error
import urllib.parse

import gitlab_mr
import poster
import site_env
import trackers
from trackers import Tracker

log = logging.getLogger("eph-broker.trackers.gitlab")

GITLAB_ISSUE_TOKEN_ENV = os.getenv("GITLAB_ISSUE_TOKEN_ENV", "GITLAB_ISSUE_TOKEN")   # NAME only
_REF_RE = re.compile(r"^gitlab:(?P<project>[^#]+)#(?P<iid>[0-9]+)$")


def parse_ref(ref):
    """(project, iid) for a `gitlab:group/app#7` ref, or None for anything else (never raises)."""
    m = _REF_RE.match(ref) if isinstance(ref, str) else None
    return (m.group("project"), int(m.group("iid"))) if m else None


def _token():
    return os.getenv(GITLAB_ISSUE_TOKEN_ENV) or os.getenv(gitlab_mr.GITLAB_MR_TOKEN_ENV)


def user_of(token):
    """One real call for "Test it": whose token this is. Also for the connection that opens merge requests."""
    api = site_env.gitlab_api_url()
    if not api:
        raise trackers.Refused("GitLab has no address yet.")
    if not token:
        raise trackers.Refused("The token is not set on the host.")
    me = trackers.ask(api.rstrip("/") + "/user", {"PRIVATE-TOKEN": token}, "GitLab")
    return trackers.answers_as("GitLab", me.get("username") if isinstance(me, dict) else None)


@trackers.provider
class GitLabTracker(Tracker):
    name = kind = "gitlab"
    about = {
        "name": "GitLab issues", "noun": "issue", "starts": ["new"], "uses": "gitlab-code",
        "only": "Connected already",
        "can": {"comment": True, "label": "Not built yet", "assign": "Not built yet"},
        "fields": [trackers.AUTHORS],
        "maps": {"label": "Issues from these GitLab projects", "add": "Add a project", "offer": "repos",
                 "like": r"^[\w.-]+(/[\w.-]+)+$",
                 "bad": "is not a project. It looks like group/name."},
        "secrets": [{"key": "token", "use": "Comments on issues", "env": "TOKEN",
                     "or": "Uses the one that opens merge requests"},
                    {"key": "webhook", "use": "Checks what GitLab sends", "env": "WEBHOOK_TOKEN"}],
        "hook": "/webhooks/gitlab",
        "where": "In each repo on GitLab under Settings, Webhooks. The same one as for merge requests, with Issues ticked "
                 "too."}
    secrets_today = {"token": lambda: GITLAB_ISSUE_TOKEN_ENV,
                     "webhook": lambda: os.getenv("GITLAB_WEBHOOK_TOKEN_ENV") or "GITLAB_WEBHOOK_TOKEN"}

    def test(self):
        return user_of(_token())

    def url(self, ref):
        p = parse_ref(ref)
        web = site_env.gitlab_web_url()
        return f"{web}/{p[0]}/-/issues/{p[1]}" if p and web else ""

    def can_comment(self, ref):
        return parse_ref(ref) is not None and bool(_token())

    def comment(self, ref, html_body, run_id):
        """Post `html_body` (GitLab renders the HTML subset the broker writes) as a note on the issue, stamped
        with the broker-run marker. The body's references are broken (gitlab_mr.break_refs) so a worker summary
        can't cross-link other issues or MRs; _api defuses quick actions and @mentions. False on a bad ref, no
        token or any API error; never raises."""
        p = parse_ref(ref)
        token = _token()
        if p is None or not token:
            if p is not None:
                log.info("gitlab comment skipped for %s: no %s or %s", ref, GITLAB_ISSUE_TOKEN_ENV,
                         gitlab_mr.GITLAB_MR_TOKEN_ENV)
            return False
        pid = urllib.parse.quote(p[0], safe="")
        try:
            gitlab_mr._api("POST", f"/projects/{pid}/issues/{p[1]}/notes", token,
                           {"body": poster.stamp(gitlab_mr.break_refs(html_body), run_id)})
            return True
        except urllib.error.HTTPError as e:
            log.error("gitlab comment: API %s for %s -> %s", e.code, ref, e.read().decode(errors="replace")[:300])
        except Exception as e:                     # never wedge a broker turn on a comment
            log.warning("gitlab comment failed for %s: %s", ref, e)
        return False

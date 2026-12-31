"""A provider that does not exist, for test_connections.py and test_settings_page.py: one adapter and nothing else. Its
webhook is JSON with X-Bugs-Signature, the hex HMAC-SHA256 of the raw body."""
import hashlib, hmac

import trackers


@trackers.provider
class BugsTracker(trackers.Tracker):
    name = kind = "bugs"
    about = {
        "name": "Bug tracker", "noun": "bug", "starts": ["label", "new"],
        "can": {"comment": True, "label": True, "assign": "It has no people"},
        "note": "Made up for the tests.",
        "fields": [{"f": "url", "as": "web", "label": "Address", "ph": "https://bugs.example.com", "need": True},
                   trackers.AUTHORS,
                   {"f": "bot", "as": "who", "label": "The broker's account there", "none": "Nobody"}],
        "maps": {"label": "Projects in the bug tracker", "add": "Add a project", "like": r"^[a-z]+/[a-z]+$",
                 "bad": "is not a project there. Write it as team/project."},
        "secrets": [{"key": "token", "use": "Reads and writes bugs", "env": "TOKEN"},
                    {"key": "webhook", "use": "Checks what the bug tracker sends", "env": "WEBHOOK_SECRET"}],
        "where": "In the bug tracker under Hooks."}
    said = []                                   # every comment that would have been sent

    def verify(self, headers, raw):
        secret, sent = self.secret("webhook"), headers.get("X-Bugs-Signature") or ""
        want = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
        return bool(secret) and hmac.compare_digest(want.encode(), sent.encode())

    def normalize(self, headers, payload):
        return [{"event_name": "issue." + payload["what"], "repo": payload["project"], "issue": payload["number"],
                 "title": payload.get("title", ""), "body": payload.get("text", ""), "doer": payload.get("who"),
                 "labels": payload.get("labels", []), **payload.get("extra", {})}]

    def is_self(self, evt):
        return not self.entry.get("bot") or evt.get("doer") == self.entry["bot"]

    def can_comment(self, ref):
        return bool(self.secret("token"))

    def comment(self, ref, html_body, run_id):
        self.said.append((self.name, ref, html_body))
        return True

    def test(self):
        me = trackers.ask(self.entry["url"] + "/me", {"Authorization": "Bearer " + self.secret("token")}, "The bug tracker")
        return trackers.answers_as("The bug tracker", me.get("name"))

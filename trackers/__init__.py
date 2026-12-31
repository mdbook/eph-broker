#!/usr/bin/env python3
"""trackers: the Tracker interface, the Ticket record and the registry (docs/trackers.md, step 2).

A tracker is addressed by a ticket ref (`tickets.py`): `vikunja:task:42`, `gitlab:group/app#7`. Every method
takes the ref and only the adapter parses its native half. Every default here FAILS CLOSED (False, [], None,
"", and True for is_self) and never raises, so a tracker that doesn't implement a method simply does nothing.
An adapter's own methods may raise (a sink or parse error in VikunjaTracker gets through), so callers keep
their try/except. Writes return bool, matching poster.py.
"""
import html
import json
import os
import re
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass, field

import tickets

TEST_TIMEOUT_S = 8


# The field every provider needs on which anybody may open a ticket. Without it a new ticket can't start work there.
AUTHORS = {"f": "authors", "as": "list", "label": "Whose issues start work", "none": "Nobody, so it is off",
           "add": "Add a person", "restart": True,
           "hint": "Their names there. Issues from anybody else are ignored."}


KINDS = {}                                # kind: its adapter


def provider(cls):
    """Put an adapter in KINDS: `@provider` in front of its class."""
    KINDS[cls.kind] = cls
    return cls


class Refused(Exception):
    """Why a test call failed, in a sentence for the Settings page. Written here, never what the other side sent."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None                       # never forward a token to a redirect target


def ask(url, headers, name):
    """One GET for a test, answered with JSON. No redirects, a short time limit, and Refused has only what is known here:
    no address, no header and nothing out of the answer, so no secret can be in it."""
    try:
        request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "eph-broker", **headers})
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=TEST_TIMEOUT_S) as r:
            return json.loads(r.read(256 * 1024))
    except urllib.error.HTTPError as e:
        why = {401: "says no (401). The token on the host is wrong or has expired",
               403: "says no (403). The token may not do this"}.get(e.code)
        if why is None:
            why = ("sends the broker to another address. Use the final one" if 300 <= e.code < 400
                   else "answers with an error (%d)" % e.code)
        raise Refused("%s %s." % (name, why)) from None
    except OSError as e:                    # URLError, a timeout, TLS
        late = isinstance(e, socket.timeout) or isinstance(getattr(e, "reason", None), socket.timeout)
        raise Refused("%s %s." % (name, "did not answer in %d seconds" % TEST_TIMEOUT_S if late
                                  else "can't be reached from the broker")) from None
    except Exception:                       # no JSON, http.client.HTTPException, a header that can't be sent
        raise Refused("%s does not answer the way it should." % name) from None


def answers_as(name, who):
    """The good answer of a test. `who` comes from the other side, so only something that looks like a name is shown."""
    good = isinstance(who, str) and re.fullmatch(r"[\w.@-]{1,64}", who)
    return "%s answers as %s." % (name, who) if good else "%s answers." % name


@dataclass
class Ticket:
    """One fetched ticket. `text` is the rendered block a worker's brief embeds; the fail-closed checks read
    the fields. `assignees` and `creator` are None when the tracker can't trust its own metadata (callers
    fail closed on None, never on [])."""
    ref: str
    title: str = ""
    body: str = ""
    done: bool = False
    labels: list = field(default_factory=list)
    assignees: list = None
    creator: str = None
    project: str = None
    url: str = ""
    is_pr: bool = False
    text: str = ""


class Tracker:
    """One connection to a ticket provider. `about` is what the provider says about itself. The Settings page draws its row,
    form, checks and steps from that and knows no provider by name (docs/trackers.md):

      name, noun    what it is called, and what a ticket is called there
      starts        what can start work: "label", "person" (an assigned person), "new" (a new ticket)
      can           comment, label, assign: True, or a sentence that says why not
      fields        the settings of one connection. `f` is its key in the list `trackers`, or with `setting` the older
                    setting that the first connection to this provider uses. `as` is one of web, link, text, list, who
      secrets       key: what env() finds it by. use: what it is for. env: the end of its name on the host. or: what
                    happens without it. login: no secret but a sign-in on the host
      where         where to put the broker's address over there. hook: that address, for a provider with one from before
      maps          its tickets name another repo, so each repo here says which one: label, add, like, bad, offer (repos)
      only          a sentence: there can be just one, and why
    """
    name = ""        # registry name, the ref prefix
    kind = ""        # implementation: "vikunja", "gitlab", "github"
    about = {}
    secrets_today = {}    # key: how the first connection called its secret before there was a list of connections

    def __init__(self, entry=None):
        self.entry = entry or {}
        self.name = self.entry.get("name") or self.name

    @property
    def first(self):
        """The connection from before the list: it keeps its address, its names of secrets and its settings."""
        return self.name == self.kind and self.name in tickets.TRACKERS

    def env(self, key):
        """The name of the variable a secret comes from. Every added connection has its own, and the fixed start of the name
        keeps a connection from being called something that reads another secret of the host."""
        if self.first:
            return self.secrets_today[key]() if callable(self.secrets_today[key]) else self.secrets_today[key]
        end = next(s["env"] for s in self.about["secrets"] if s.get("key") == key)
        return "TRACKER_%s_%s" % (self.name.upper().replace("-", "_"), end)

    def secret(self, key):
        return os.getenv(self.env(key)) or ""

    def test(self):
        """One real call with the token. The sentence to show, or Refused."""
        raise Refused("There is no test for this provider.")

    # intake
    def verify(self, headers, raw):
        return False

    def normalize(self, headers, payload):
        return []

    # read
    def fetch(self, ref):
        return None

    def url(self, ref):
        return ""

    # write back
    def can_comment(self, ref):
        """False when a comment can't post however often it is tried (no credentials), so nothing is queued for it."""
        return True

    def comment(self, ref, html_body, run_id):
        return False

    def label(self, ref, name):
        return False

    def assign(self, ref, user):
        return False

    def link_mr(self, ref, mr_url, title, run_id):
        """Default: a comment naming the MR, which is all the broker does today."""
        return self.comment(ref, f"<p>MR: <a href=\"{html.escape(str(mr_url or ''))}\">"
                                 f"{html.escape(str(title or mr_url or ''))}</a></p>", run_id)

    def review(self, ref, html_body, run_id):
        """Default: a plain comment. Only a pull-request tracker overrides it, and never to approve or block."""
        return self.comment(ref, html_body, run_id)

    def close(self, ref):
        return False                      # the broker never closes tickets

    # echo guard
    def is_self(self, evt):
        """True when the event is the broker's own write. Default True: a tracker that can't tell drops the event
        as an echo instead of spawning on it (fail closed); an adapter overrides this in step 3."""
        return True


class Registry:
    """The enabled trackers by registry name. `get(ref)` is the one lookup every caller uses."""

    def __init__(self, trackers=()):
        self._by_name = {t.name: t for t in trackers}

    def __iter__(self):
        return iter(self._by_name.values())

    def named(self, name):
        return self._by_name.get(name)

    def get(self, ref):
        """The tracker registered under the ref's prefix, or None (no ref, not a ticket, or not registered)."""
        return self._by_name.get(tickets.tracker_of(ref))

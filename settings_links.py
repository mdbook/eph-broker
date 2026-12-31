"""settings_links.py: the Connections tab. What each provider says about itself, the connections there are, "Test it".

The page draws every row, form, check and step from this and knows no provider by name. A tracker describes itself in its
own file (Tracker.about in trackers/__init__.py); what isn't a tracker is in OTHERS below, in the same shape:

  job       which part of the page it is on (JOBS)
  fields    f: the name on the page. setting: the setting it changes. as: web, link, text, list, who, num, flip, host, mail.
            need, empty (said while it is empty), empty1 (a hint then), opts (what a list offers), offer (a list of
            settings_lists.py that offers it), none, add, ph, hint, pair (two of them share a line), nothing (how an empty
            list is written down, when that is not the same as unset)
  secrets   use, env: its name on the host, or: what happens without it, when: only if that field is filled in
  sends     the field that says where to. A test sends a message there
  off       why it can't be picked. silent: it sends nothing

Only the name of a secret and whether it is set ever leaves this file. Nothing is offered here that the broker can't do.
"""
import logging, os, threading

import cd
import connections
import events
import forge
import gitlab_mr
import inbox_accounts
import notify
import tickets
import trackers
from trackers.gitlab import user_of

log = logging.getLogger("eph-broker.settings")
TEST_S = 25                               # for one whole test, whatever the other side does

JOBS = [
    {"id": "tickets", "name": "Tickets", "about": "Where work comes from, and where the results go", "many": True},
    {"id": "code", "name": "Code", "about": "Where the repos and merge requests are", "many": True},
    {"id": "mail", "name": "Mail", "about": "What Email triage reads"},
    {"id": "messages", "name": "Messages", "about": "Tells you when a run needs you", "by": "Send by",
     "pick": "NOTIFY_BACKEND", "fields": [
        {"f": "what", "setting": "NOTIFY_WHAT", "as": "list", "label": "Send a message when", "none": "Nothing", "add": "Add",
         "nothing": "none",
         "hint": "A merge request also gets its own comment on the ticket.", "opts": [
             ["answer", "Needs an answer", "A run waits for you"],
             ["failed", "Failed or gave up", "Crashed, ran out of time or tries, or was refused"],
             ["merge", "Needs a person to merge", "A review said no, or the broker may not merge it"],
             ["opened", "Merge request opened", "Every one of them"], ["passed", "Review passed", "Every one of them"]]}]},
    {"id": "events", "name": "Run events", "about": "Tells another program what happens to runs"},
]
_TO = {"f": "to", "setting": "OPS_HANDLE", "need": True}
OTHERS = [
    {"id": "gitlab-code", "job": "code", "name": "GitLab", "about": "Repos and merge requests", "only": "Connected already",
     "fields": [
         {"f": "url", "setting": "GITLAB_WEB_URL", "as": "web", "label": "Address", "ph": "https://gitlab.example.com",
          "need": True},
         {"f": "groups", "setting": "REPO_CATALOG_NS", "as": "list", "label": "Groups with your repos", "none": "None",
          "add": "Add a group", "offer": "groups", "order": True, "hint": "A short repo name in a ticket means the first group. The broker’s "
                                                           "account has to be a member of each."},
         {"f": "author", "setting": "CD_MR_AUTHOR", "as": "who", "label": "Account that opens merge requests",
          "none": "Nobody yet", "offer": "account", "hint": "The broker only merges what this account opened.",
          "empty": "Nothing merges by itself while this is empty."},
         {"f": "push", "setting": "BROKER_PUSH_HOSTS", "as": "list", "label": "The broker may push to", "none": "Nowhere",
          "add": "Add a host", "offer": "hosts", "hint": "Workers never push themselves.",
          "empty": "Workers can’t open merge requests while this is empty."}],
     "secrets": [{"use": "Opens merge requests", "env": lambda: gitlab_mr.GITLAB_MR_TOKEN_ENV},
                 {"use": "Merges", "env": lambda: cd.GITLAB_MERGE_TOKEN_ENV, "or": "Uses the one above"},
                 {"use": "Checks what GitLab sends", "env": lambda: forge.GITLAB_WEBHOOK_TOKEN_ENV},
                 {"use": "Pushes", "env": lambda: os.getenv("GITLAB_PUSH_TOKEN_ENV") or "GITLAB_PUSH_TOKEN",
                  "or": "Uses the Git login on the host"}],
     "hook": "/webhooks/gitlab",
     "where": "In each repo on GitLab under Settings, Webhooks, with Comments and Pipelines ticked."},
    {"id": "github-code", "job": "code", "name": "GitHub", "off": "The broker can’t open pull requests yet"},
    {"id": "mailboxes", "job": "mail", "name": "Mailboxes", "host": True, "fields": [
        {"f": "accts", "as": "seen", "label": "Reads", "count": "mailbox",
         "hint": "Mailboxes hold passwords, so you add them on the host:"}]},
    {"id": "log", "job": "messages", "name": "Only the broker’s log", "about": "Nothing is sent",
     "silent": "Only in the log"},
    {"id": "email", "job": "messages", "name": "Email", "about": "Through your mail server", "site": "host", "sends": "to",
     "fields": [
         {**_TO, "as": "mail", "label": "To", "ph": "you@example.com"},
         {"f": "host", "setting": "NOTIFY_SMTP_HOST", "as": "host", "label": "Mail server", "ph": "smtp.example.com",
          "need": True, "pair": True},
         {"f": "port", "setting": "NOTIFY_SMTP_PORT", "as": "num", "label": "Port", "ph": "587", "pair": True},
         {"f": "user", "setting": "NOTIFY_SMTP_USER", "as": "text", "label": "User name",
          "ph": "None, the server asks for no login"},
         {"f": "tls", "setting": "NOTIFY_SMTP_STARTTLS", "as": "flip", "label": "Encrypted (STARTTLS)",
          "on": "Anybody between the two can read the messages"},
         {"f": "from", "setting": "NOTIFY_EMAIL_FROM", "as": "mail", "label": "From", "ph": "broker@example.com",
          "need": True}],
     "secrets": [{"use": "Signs in to the mail server", "env": lambda: notify.NOTIFY_SMTP_PASSWORD_ENV, "when": "user"}]},
    {"id": "webhook", "job": "messages", "name": "A web address", "about": "Works with anything that takes JSON over https",
     "site": "hook", "sends": "hook", "fields": [
         {"f": "hook", "setting": "NOTIFY_WEBHOOK_URL", "as": "web", "label": "Send to",
          "ph": "https://hooks.example.com/messages", "need": True, "safe": True},
         {**_TO, "as": "text", "label": "For", "ph": "me", "hint": "Goes along with every message as “to”."}],
     "secrets": [{"use": "Signs every message", "env": lambda: notify.NOTIFY_WEBHOOK_SECRET_ENV,
                  "or": "Messages go out without a signature"}]},
    {"id": "zbus", "job": "messages", "name": "Chat program", "about": "The one that is set up on the host", "sends": "to",
     "site": "to", "fields": [{**_TO, "as": "text", "label": "To", "ph": "me"}]},
    {"id": "eventhook", "job": "events", "name": "A web address", "sends": "url", "fields": [
        {"f": "url", "setting": "EVENTS_WEBHOOK_URL", "as": "web", "label": "Send to", "safe": True,
         "ph": "https://hooks.example.com/broker", "empty1": "Empty, so nothing is sent."},
        {"f": "which", "setting": "EVENTS_WEBHOOK_KINDS", "as": "list", "label": "Which events", "none": "All of them",
         "add": "Add an event", "empty1": "Pick some to send only those.", "opts": [
             ["run.started", "Run started", ""], ["run.finished", "Run ended", "With or without a result"],
             ["run.escalated", "Needs a person", ""], ["mr.opened", "Merge request opened", ""],
             ["action.taken", "Button used", "Somebody pressed Cancel, Rerun or another button here"]]}],
     "secrets": [{"use": "Signs every event", "env": lambda: events.EVENTS_WEBHOOK_SECRET_ENV}]},
]
_PAGE = ("name", "noun", "starts", "can", "site", "note", "fields", "maps", "uses", "only", "hook", "where", "about", "job", "host",
         "off", "silent", "sends")


def _chat():
    return bool(notify.ZBUS)


def providers():
    """What can be picked, the first three trackers in front."""
    first = [k for k in ("vikunja", "gitlab", "github") if k in connections.KINDS]
    out = []
    for kind in [*first, *sorted(set(connections.KINDS) - set(first))]:
        out.append({"id": kind, "job": "tickets", "first": kind in tickets.TRACKERS,
                    **{k: v for k, v in connections.KINDS[kind].about.items() if k in _PAGE}})
    for p in OTHERS:
        out.append({"id": p["id"], **{k: v for k, v in p.items() if k in _PAGE}})
        if p["id"] == "zbus" and not _chat():
            out[-1].update(off="None is set up on the host", about="None is set up on the host")
    return out


def _secrets(listed, name_of):
    out = []
    for s in listed:
        name = name_of(s)
        out.append({"use": s["use"], "env": name, "set": bool(os.environ.get(name)), "or": s.get("or", ""),
                    "when": s.get("when", "")})
    return out


def _ticket_link(tracker, waits):
    about, name = tracker.about, tracker.name
    return {"id": name, "p": tracker.kind, "name": tracker.entry.get("title") or about["name"], "first": tracker.first,
            "secrets": _secrets(about["secrets"], lambda s: tracker.env(s["key"])),
            "hook": about["hook"] if tracker.first and about.get("hook") else "/tracker/" + name,
            "last": connections.LAST.get(name), "failed": name in connections.FAILED, "tested": name in connections.TESTED,
            "waits": waits}


def _in_use(tracker, value):
    """Whether a connection from before the list is used at all. One with an entry of its own always shows."""
    if tracker.entry:
        return not tracker.entry.get("off")
    mapped = any(x.strip().startswith(tracker.name + ":") for x in str(value("ISSUE_REPO_MAP") or "").split(","))
    if tracker.name == "vikunja":
        return bool(value("VIKUNJA_URL") or tracker.secret("token"))
    return mapped or bool(tracker.name == "github" and tracker.secret("webhook"))


def view(value, entries):
    """What the tab needs. `value(name)`: a setting as it is saved, `entries`: the saved list `trackers`."""
    try:
        saved = connections.build(entries or [])
    except connections.ConnectionsError:
        saved = connections.ALL                   # the list is refused, so what runs is all there is to show
    links = [_ticket_link(t, connections.plain(t.entry) != connections.plain(getattr(connections.ALL.get(n), "entry", None)))
             for n, t in saved.items() if _in_use(t, value)]

    def other(id, provider, **more):
        p = next(p for p in OTHERS if p["id"] == provider)
        links.append({"id": id, "p": provider, "name": p["name"], "first": True, "hook": p.get("hook", ""),
                      "secrets": _secrets(p.get("secrets", []), lambda s: s["env"]()), "last": connections.LAST.get(id),
                      "failed": id in connections.FAILED, "tested": id in connections.TESTED, "waits": False, **more})
    if value("GITLAB_WEB_URL") or os.environ.get(gitlab_mr.GITLAB_MR_TOKEN_ENV):
        other("gitlab-code", "gitlab-code")
    if inbox_accounts.ACCOUNTS:
        other("mailboxes", "mailboxes", values={"accts": ", ".join(sorted(a["email"] for a in inbox_accounts.ACCOUNTS.values()))},
              cmd="sudoedit " + inbox_accounts.ACCOUNTS_PATH)
    # The other ways to send need their secrets on the page too, for whoever switches
    try:
        what = notify.parse_what(value("NOTIFY_WHAT"))
    except ValueError:
        what = notify.NOTIFY_WHAT
    if what is None:                              # nobody chose yet: what goes out today
        what = set(notify.WHAT) - (set() if value("MR_ROUTINE_OPS_DM") else {"opened", "passed"})
    other("messages", str(value("NOTIFY_BACKEND") or "log"), name="Messages",
          values={"what": ", ".join(w for w in notify.WHAT if w in what)})
    other("events", "eventhook", name="Run events")
    ways = {p["id"]: _secrets(p.get("secrets", []), lambda s: s["env"]()) for p in OTHERS if p["job"] == "messages"}
    return {"jobs": JOBS, "providers": providers(), "links": links, "ways": ways, "taken": sorted(connections.TAKEN)}


# ---------------------------------------------------------------- "Test it"

_testing = threading.Lock()


def _call(name):
    if name in connections.ALL:
        return connections.ALL[name].test()
    if name == "gitlab-code":
        return user_of(os.environ.get(gitlab_mr.GITLAB_MR_TOKEN_ENV))
    if name == "messages":
        return notify.test()
    return events.test()


def test(broker, body, user, may_roles):
    """POST /actions/setup-test {"name"}: one real call with what the broker runs with now, never with what is only saved: a
    new address gets a token after a restart by whoever looks after the host, not from this page."""
    name = body.get("name")
    if set(body) != {"name"} or not isinstance(name, str):
        return 400, {"ok": False, "error": "send the name of one connection"}
    if name in connections.ALL and not connections.off(name) or name in ("gitlab-code", "messages", "events"):
        pass
    elif any(isinstance(e, dict) and e.get("name") == name for e in broker_entries()):
        return 409, {"ok": False, "error": "It counts after a restart of the broker. Test it then."}
    else:
        return 404, {"ok": False, "error": "there is no such connection"}
    if not _testing.acquire(blocking=False):
        return 409, {"ok": False, "error": "Another test is still running."}
    out = {}

    def run():
        try:
            out["says"] = _call(name)
        except trackers.Refused as e:
            out["error"] = str(e)
        except Exception as e:                    # what an adapter raises may have an address or a token in it
            log.warning("settings: the test of %s failed (%s)", name, type(e).__name__)
            out["error"] = "The test failed (%s)." % type(e).__name__
        finally:
            _testing.release()
    thread = threading.Thread(target=run, name="connection-test", daemon=True)
    thread.start()
    thread.join(TEST_S)
    good = "says" in out
    connections.tested(name, good)
    if good:
        return 200, {"ok": True, "says": out["says"]}
    return 502, {"ok": False, "error": out.get("error") or "It did not answer in %d seconds." % TEST_S}


def broker_entries():
    """The saved list, that may be newer than what runs."""
    import settings_edit
    import site_env
    return site_env.with_saved(settings_edit.Older().doc, settings_edit.FILE.values).get("trackers") or []

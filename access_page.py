"""access_page.py: what the Access page reads and saves, GET and POST /access* (docs/access-design.md).

access_gate.py has already looked at who asks. A save replaces the whole rules file, whether it was made by clicking or in
the file editor:

  1. the page names the version it has opened. Another one by now is a 409, and nothing is lost
  2. access.parse() checks the text, as strictly as when the broker reads the file by itself
  3. whoever saves keeps broker.roles, and a new rule for `local` needs the proxy secret on this very request
  4. it is written in one step and used at once. The access log gets who, and each rule and role before and after

With a broken file the page saves nothing but a text without mistakes, or goes back to the last good version.

Start writes the first file from the group settings of before, so that people keep what they have.
"""
import json, logging, os, time, urllib.parse

import access
import access_file
import access_gate
import access_people
import identity

log = logging.getLogger("eph-broker.access")

LOG_PAGE = 100                  # lines of the access log in one answer
SHOWS = {"all": lambda what: True, "refused": lambda what: what == "refused", "action": lambda what: what == "action",
         "access": lambda what: what not in ("refused", "action")}
CHANGED = {"ok": False, "error": "the rules file was changed in the meantime. Nothing was saved; load it again"}


def _name(path):
    return os.path.basename(path)


def _known(what, look):
    """Names from the settings or the registry. The page works without them."""
    try:
        return sorted(n for n in look() if n)
    except Exception as e:                      # no registry, for one
        log.warning("access page: the %s could not be read (%s)", what, type(e).__name__)
        return []


def _kinds():
    """The kinds of work without a repo, the only ones that a rule goes by."""
    from routing_overrides import templates
    return {str(name).split("/")[0].lower() for name, row in templates().items() if row.capability in access_gate.WITHOUT_REPO}


def _agents(asked):
    import dash
    boxes = asked.view.everybody()
    roles = {row["name"]: row.get("role") for row in dash.fleet_snapshot().get("agents") or ()}
    new = access_people.SEEN.new_agents(boxes)
    return [{"name": name, "boxes": boxes[name], "role": roles.get(name) or "", "new": name in new} for name in sorted(boxes)]


def _emergency():
    return ["%s:%s" % (r.kind, r.name) for r in access.emergency_admins(os.getenv("BROKER_ACCESS_ADMIN") or "")]


def show(handler, asked):
    """GET /access."""
    path = access_file.rules_path()
    me = asked.admin or asked.caller
    out = {"ok": True, "file": _name(path), "me": {"name": me.name, "groups": [g for g in me.groups if g]},
           "writable": os.access(os.path.dirname(os.path.realpath(path)), os.W_OK)}
    if asked.rules is None:
        return handler._reply(200, {**out, "state": "none", "start": _preview(handler, asked)})
    try:
        raw, saved = access_file.on_disk(path)
    except OSError as e:
        log.error("access page: %s can't be read (%s)", path, type(e).__name__)
        raw, saved = None, None
    problem, good = access_file.RULES.problem, access_file.RULES.good()
    out.update(state="broken" if problem else "ok", revision=access_file.revision_of(raw), saved=saved,
               text=(raw or b"").decode("utf-8", "replace"), emergency=_emergency())
    if problem:
        out.update(problem=problem, line=access_file.RULES.line, good=good.source if good else None,
                   good_at=access_file.RULES.good_at())
    people, used = access_people.SEEN.people(), access_people.SEEN.tokens()
    out.update(people=[{"name": n, **p} for n, p in sorted(people.items())],
               tokens=[{"name": n, "at": used.get(n)} for n in _known("tokens", identity.tokens)],
               agents=_agents(asked), boxes=_known("boxes", access_file._known_boxes),
               repos=_known("repos", access_file._known_repos), kinds=_known("kinds", _kinds))
    return handler._reply(200, out)


def look(page, asked):
    """GET /dash.html?as=: `page` as the one in `asked.looks_as` gets it, with the bar that says so."""
    import dash
    kind, _, name = asked.looks_as.partition(":")
    note = ""
    if kind == "person":
        seen = access_people.SEEN.people().get(name)
        note = "They were last here %s, in the groups they had then." % _ago(time.time() - seen["at"]) if seen else \
            "They never came by, so their groups are not known."
    words = {"group": "the group " + name, "person": name, "token": "the script " + name}
    nothing = not any(access.somewhere(asked.caller, p, asked.rules) for p in ("agents.see", "work.see"))
    return dash.look_page(page, asked.looks_as, words.get(kind, "somebody without a role"), note, nothing)


def _ago(seconds):
    for size, unit in ((86400, "day"), (3600, "hour"), (60, "minute")):
        n = int(seconds // size)
        if n >= 1:
            return "%d %s ago" % (n, unit + ("" if n == 1 else "s"))
    return "just now"


def show_file(handler, asked):
    """GET /access/file: the file as it is on the disk."""
    try:
        raw, saved = access_file.on_disk(access_file.rules_path())
    except OSError as e:
        return handler._reply(409, {"ok": False, "error": "the rules file can't be read (%s)" % type(e).__name__})
    return handler._reply(200, {"ok": True, "revision": access_file.revision_of(raw), "saved": saved,
                                "text": (raw or b"").decode("utf-8", "replace")})


def show_log(handler, asked):
    """GET /access/log?show=all|access|action|refused&before=<ts>, newest first."""
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(asked.sent).query)
    keep = SHOWS.get(query.get("show", ["all"])[0])
    try:
        before = float(query["before"][0]) if "before" in query else None
    except ValueError:
        keep = None
    if keep is None:
        return handler._reply(400, {"ok": False, "error": "show must be one of " + ", ".join(SHOWS) + ", before a time"})
    rows = access_file.LOG.last(lambda entry: keep(entry["what"]), before, LOG_PAGE + 1)
    return handler._reply(200, {"ok": True, "rows": rows[:LOG_PAGE], "more": len(rows) > LOG_PAGE})


# ---------------------------------------------------------------- saving

def _body(handler):
    """The JSON object of a POST, {} for anything else, None when an error was sent."""
    raw = handler._body()
    if raw is None:
        return None
    try:
        body = json.loads(raw or b"{}")
    except (ValueError, RecursionError):
        body = None
    return body if isinstance(body, dict) else {}


def _in_force(rules):
    return rules._replace(rules=access.emergency_admins(os.getenv("BROKER_ACCESS_ADMIN") or "") + rules.rules)


def refusal(asked, text):
    """Why this caller can't save these rules, as (code, answer), or None. Raises access.Broken."""
    rules = access.parse(text)
    if not access.can(asked.caller, "broker.roles", _in_force(rules)):
        return 409, {"ok": False, "error": "you would lose the right to manage access. Give it to somebody else first, and "
                                           "let them do this"}
    good = access_file.RULES.good()
    had = [r.source for r in good.rules] if good else []
    if any(r.kind == "local" and r.source not in had for r in rules.rules) and not identity.from_proxy(asked.headers):
        return 409, {"ok": False, "error": "a rule for scripts on this machine needs the proxy secret on every request, and "
                                           "this one came without it. Until then a visitor could look like a script"}
    return None


def _write(who, text, revision, **how):
    """Save, and say how it went as (code, answer)."""
    try:
        access_file.RULES.save(text, revision, "person:" + who[:256], **how)
    except access_file.Changed:
        return 409, CHANGED
    except access.Broken as e:
        return 409, {"ok": False, "error": "the last good rules can't be used any more: %s" % e}
    except OSError as e:
        log.error("access rules: %s was not saved (%s)", access_file.rules_path(), type(e).__name__)
        return 409, {"ok": False, "error": "the broker can't write %s (%s)" % (_name(access_file.rules_path()), type(e).__name__)}
    log.info("access rules: saved by %s", json.dumps(who[:64]))
    return 200, {"ok": True}


def save(handler, asked):
    """POST /access/save {"revision", "text"}, or {"revision", "restore": true} for the last good version."""
    body = _body(handler)
    if body is None:
        return None
    revision, text, restore = body.get("revision"), body.get("text"), body.get("restore")
    if set(body) - {"revision", "text", "restore"} or not isinstance(revision, str) \
            or (not isinstance(text, str) if restore is None else restore is not True or "text" in body):
        return handler._reply(400, {"ok": False, "error": "send revision, and text or restore: true"})
    if restore:
        if not access_file.RULES.problem or access_file.RULES.good() is None:
            return handler._reply(409, {"ok": False, "error": "there is no broken file with a good version before it"})
        return handler._reply(*_write(asked.user, None, revision, restore=True))
    try:
        text.encode("utf-8")
        refused = refusal(asked, text)
    except UnicodeEncodeError:
        return handler._reply(400, {"ok": False, "error": "nothing was saved: not UTF-8"})
    except access.Broken as e:
        return handler._reply(400, {"ok": False, "line": e.line, "error": "nothing was saved: %s%s"
                                    % ("line %d: " % e.line if e.line else "", e)})
    return handler._reply(*refused or _write(asked.user, text, revision))


# ---------------------------------------------------------------- Start

STATUS = {"id": "status-only", "name": "Status only", "about": "Names and status, no transcripts",
          "may": ["agents.see", "work.see"]}
PLUS = {"id": "operator-plus", "name": "Operator plus", "about": "Operator who may also pause and change worker settings",
        "may": [p for p in access.PERMISSIONS if p in access.BUILT_IN["operator"]]
        + ["broker.pause", "broker.settings", "broker.modules"]}
ANSWERS = {"id": "answers", "name": "Answers", "about": "Answers the questions of agents", "may": ["agents.see", "agents.answer"]}
TERMINAL = {"id": "terminal", "name": "Terminal", "about": "Watches the live terminal and types into it",
            "may": ["agents.see", "agents.message", "agents.pane", "agents.type"]}


def first_rules(me, terminal=""):
    """(the first rules file, a row per setting for the page) that say what the group settings say today. `me` becomes admin.
    `terminal`: the group of the pane server, which only the person who presses Start can know."""
    value = lambda name: (os.getenv(name) or "").strip()
    agents, stream, act = (value("BROKER_%s_GROUP" % n) for n in ("MODULE_AGENTS", "STREAM", "ACTIONS"))
    answer = list(dict.fromkeys(n for n in map(str.strip, value("AGENTDIR_ANSWER_USERS").split(",")) if n))
    rules, rows = [{"person": me, "role": "admin"}], []

    def add(setting, was, given, *new):
        rules.extend(new)
        rows.append({"setting": setting, "was": was, "becomes": given})
    add("", "all", [["anyone", "", "Status only"]])
    if agents:
        add("BROKER_MODULE_AGENTS_GROUP=" + agents, "agents", [["group", agents, "Read-only"]],
            {"group": agents, "role": "read-only", "where": {"agents": "all"}})
    if stream:
        add("BROKER_STREAM_GROUP=" + stream, "stream", [["group", stream, "Read-only"]],
            {"group": stream, "role": "read-only", "where": {"work": "all"}})
    if act:
        add("BROKER_ACTIONS_GROUP=" + act, "actions", [["group", act, PLUS["name"]]], {"group": act, "role": PLUS["id"]})
    if answer:
        add("AGENTDIR_ANSWER_USERS=" + ",".join(answer), "answer",
            [["person", n, "Admin" if n == me else ANSWERS["name"]] for n in answer],
            *({"person": n, "role": ANSWERS["id"], "where": {"agents": "all"}} for n in answer if n != me))
    if terminal:
        rules.append({"group": terminal, "role": TERMINAL["id"], "where": {"agents": "all"}})
    rules.append({"anyone": True, "role": STATUS["id"]})
    used = {r["role"] for r in rules}
    return {"version": 1, "roles": [r for r in (STATUS, PLUS, ANSWERS, TERMINAL) if r["id"] in used], "rules": rules}, rows


def text_of(doc):
    """A rules file with one line per role and rule."""
    lists = ['  %s: [\n%s\n  ]' % (json.dumps(key), ",\n".join("    " + json.dumps(x, ensure_ascii=False) for x in doc[key]))
             if doc[key] else '  %s: []' % json.dumps(key) for key in ("roles", "rules")]
    return "{\n  \"version\": 1,\n%s\n}\n" % ",\n".join(lists)


def _starter(handler, asked):
    """(who asks, as strictly as with rules, why they can't press Start or "")."""
    peer = getattr(handler, "client_address", None)
    me = identity.caller(asked.headers, peer[0] if isinstance(peer, tuple) and peer else None)
    if me.kind != "person":
        return me, "the broker doesn't know for sure who you are: this request came without the proxy secret or a session"
    if access_gate.unproven(me.name):
        return me, "the proxy sends its secret with this request, but not with every page. With rules nobody would get in"
    return me, ""


def _preview(handler, asked):
    me, why = _starter(handler, asked)
    return {"rows": first_rules(me.name)[1], "why": why,
            "nameless": [{"path": path, "agent": agent} for path, agent in access_gate.nameless()]}


def start(handler, asked):
    """POST /access/start {"terminal"?: the pane server's group}: write the first rules."""
    body = _body(handler)
    if body is None:
        return None
    terminal = body.get("terminal", "")
    if set(body) - {"terminal"} or not isinstance(terminal, str) or len(terminal) > access_people.MAX_NAME:
        return handler._reply(400, {"ok": False, "error": "send nothing but terminal, the name of a group"})
    if asked.rules is not None:
        return handler._reply(409, {"ok": False, "error": "there are rules already"})
    me, why = _starter(handler, asked)
    if why:
        return handler._reply(409, {"ok": False, "error": "nothing was written: " + why})
    text = text_of(first_rules(me.name, terminal.strip())[0])
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return handler._reply(400, {"ok": False, "error": "nothing was written: not UTF-8"})
    if not access.can(me, "broker.roles", access.parse(text)):
        return handler._reply(409, {"ok": False, "error": "nothing was written: you would not be an admin"})
    return handler._reply(*_write(me.name, text, "", start=True))

"""access.py: who may see and do what. Roles, rules, the one check and the table of routes (docs/access-design.md).

Everything here is a pure function over a caller, the rules and a thing: no files, no settings, no requests.
access_file.py reads the rules file and access_gate.py asks for each request.

A rule gives somebody a role, on some things, until some date. The answer to "may this caller do this, to this thing?"
is yes when ONE rule says so alone. Rules add up and none takes anything away. What is not known counts as out of reach:
only a rule for plain "all" covers a run whose repo or kind is unknown, and a check that names no thing at all.

parse() is strict. It raises Broken, with the line, for everything it does not know: a typo must never turn into more
access than was meant.
"""
import bisect, collections, datetime, json, re, time

# Permission -> the one it needs. A role that lists the first gets the second too.
PERMISSIONS = {
    "agents.see": None, "agents.read": "agents.see", "agents.message": "agents.see", "agents.stop": "agents.see",
    "agents.compact": "agents.see", "agents.answer": "agents.see", "agents.pane": "agents.see",
    "agents.type": "agents.pane",
    "work.see": None, "work.read": "work.see", "work.message": "work.see", "work.cancel": "work.see",
    "work.rerun": "work.see", "work.front": "work.see", "work.model": "work.rerun",
    "broker.usage": None, "broker.pause": None, "broker.settings": None, "broker.modules": None, "broker.log": None,
    "broker.setup": None, "broker.roles": None,
}
AGENT_PERMISSIONS = frozenset(p for p in PERMISSIONS if p.startswith("agents."))
WORK_PERMISSIONS = frozenset(p for p in PERMISSIONS if p.startswith("work."))
BROKER_PERMISSIONS = frozenset(p for p in PERMISSIONS if p.startswith("broker."))
# All that a token or a caller without a name can get: no browser protections and no person behind them.
READING = frozenset(("agents.see", "agents.read", "work.see", "work.read", "broker.usage"))

BUILT_IN = {
    "admin": frozenset(PERMISSIONS),
    "operator": WORK_PERMISSIONS | {"agents.see", "agents.read", "agents.message", "agents.stop", "agents.compact",
                                    "broker.usage"},
    "read-only": READING,
}
WHO = ("group", "person", "token", "anyone", "local")
MAX_CHARS = 256 * 1024

# all: everything but `names`; else only `names`.
Reach = collections.namedtuple("Reach", "all names")
EVERYWHERE, NOWHERE = Reach(True, frozenset()), Reach(False, frozenset())
# kind is one of WHO; until is in epoch seconds or None; source is the rule as the file has it.
Rule = collections.namedtuple("Rule", "kind name role may agents work until source")
# roles: id -> permissions, the built-in ones too. source: the document without comments.
Rules = collections.namedtuple("Rules", "roles rules source")
NO_RULES = Rules(BUILT_IN, (), {"version": 1, "roles": [], "rules": []})
# Where a run belongs. repo is "" for work without one. None means not known.
Place = collections.namedtuple("Place", "kind repo")


class Broken(ValueError):
    """A rules file that must not be used. `line` is where the mistake is, None when that is not known."""

    def __init__(self, text, line=None):
        super().__init__(text)
        self.line = line


# ---------------------------------------------------------------- the check

def _agent_in(reach, name, box):
    if reach == EVERYWHERE:
        return True
    if not name or name.startswith("box:"):
        return False
    on_box = box is not None and "box:" + box in reach.names
    if not reach.all:
        return name in reach.names or on_box
    if box is None and any(n.startswith("box:") for n in reach.names):
        return False                            # it could be on the box that is left out
    return name not in reach.names and not on_box


def _work_in(reach, place):
    if reach == EVERYWHERE:
        return True
    if place is None or place.repo is None or not (place.repo or place.kind):
        return False
    where = "repo:" + place.repo if place.repo else "kind:" + place.kind.lower()
    return (where in reach.names) != reach.all


def _names(rule, caller):
    if rule.kind == "group":
        return caller.kind == "person" and rule.name in caller.groups
    if rule.kind == "anyone":
        return caller.kind == "person"
    if rule.kind == "local":
        return caller.kind == "local"
    return caller.kind == rule.kind and caller.name == rule.name


def rules_for(caller, rules, now=None):
    """The rules that name this caller and have not ended."""
    now = time.time() if now is None else now
    return [r for r in rules.rules if (r.until is None or now < r.until) and _names(r, caller)]


def can(caller, permission, rules, agent=None, box=None, work=None, now=None):
    """May this caller do this? `agent` and `box` name the agent, `work` is the Place of the run. Without them the
    question is about all agents or all work, later ones too. A broker.* permission has no place."""
    if permission not in PERMISSIONS:
        raise ValueError("unknown permission %r" % permission)
    if caller.kind != "person" and permission not in READING:
        return False
    for rule in rules_for(caller, rules, now):
        if permission in rule.may and (permission in BROKER_PERMISSIONS
                                       or permission in AGENT_PERMISSIONS and _agent_in(rule.agents, agent, box)
                                       or permission in WORK_PERMISSIONS and _work_in(rule.work, work)):
            return True
    return False


def somewhere(caller, permission, rules, now=None):
    """Whether the caller has the permission on anything at all."""
    return (caller.kind == "person" or permission in READING) and any(
        permission in r.may and (permission in BROKER_PERMISSIONS
                                 or (r.agents if permission in AGENT_PERMISSIONS else r.work) != NOWHERE)
        for r in rules_for(caller, rules, now))


def for_module(caller, rules, agents, may=AGENT_PERMISSIONS, now=None):
    """What the caller may do with agents, for a module that checks it itself (viewer/access.py reads it): the value of the
    header X-Viewer-Access. A module doesn't know the boxes, so what a rule with "box:" gives is said by name.

    `agents()` gives {agent: the boxes it could be on} and is only asked for such a rule. An agent that it doesn't have is
    not covered by one. `may`: leave out all other permissions."""
    now = time.time() if now is None else now
    may = may if caller.kind == "person" else may & READING
    short = lambda permissions: sorted(p[len("agents."):] for p in permissions)
    out, boxed = [], False
    for rule in rules_for(caller, rules, now):
        if not rule.may & may or rule.agents == NOWHERE:
            continue
        if any(name.startswith("box:") for name in rule.agents.names):
            boxed = True
            continue
        names = sorted(rule.agents.names)
        out.append({"may": short(rule.may & may), **({"all": True, "except": names} if rule.agents.all else {"only": names})})
    by_rights = {}
    for name, hosts in sorted(agents().items()) if boxed else ():
        rights = tuple(short(p for p in may if all(can(caller, p, rules, agent=name, box=box, now=now) for box in hosts)))
        if rights:
            by_rights.setdefault(rights, []).append(name)
    out += [{"may": list(rights), "only": names} for rights, names in sorted(by_rights.items())]
    return {"v": 1, "rules": out}


def visible(caller, permission, rows, rules, thing, now=None):
    """The rows this caller has the permission on. `thing(row)` gives can()'s keywords for a row."""
    return [row for row in rows if can(caller, permission, rules, now=now, **thing(row))]


# ---------------------------------------------------------------- reading the file

_TOKEN = re.compile(r'\s*(?:("(?:[^"\\]|\\.)*")|([{}\[\],:])|[^\s{}\[\],:"]+)', re.S)
_UNTIL = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d)?(?:Z|[+-]\d\d:\d\d)", re.A)


def _lines(text):
    """{path of a value: its line}, for text that json.loads has accepted. Broken for a key that is there twice."""
    breaks = [m.start() for m in re.finditer("\n", text)]
    line = lambda pos: bisect.bisect_left(breaks, pos) + 1
    found = {}

    def value(pos, path):
        token = _TOKEN.match(text, pos)
        found[path] = line(token.end() - 1)
        opening, pos, seen = token[2], token.end(), 0
        keys = set()
        while opening in ("{", "["):
            token = _TOKEN.match(text, pos)
            if token[2] in ("}", "]") and token[2] is not None:
                return token.end()
            if token[2] == ",":
                pos = token.end()
            elif opening == "[":
                pos = value(pos, path + (seen,))
                seen += 1
            else:
                key = json.loads(token[1])
                if key in keys:
                    raise Broken("%r is there twice" % key[:60], line(token.end() - 1))
                keys.add(key)
                pos = value(_TOKEN.match(text, token.end()).end(), path + (key,))    # after the colon
        return pos

    value(0, ())
    return found


def _no_constant(name):
    raise Broken("%s is not JSON" % name)


def _without_comments(value):
    if isinstance(value, dict):
        return {k: _without_comments(v) for k, v in value.items() if not k.startswith("_")}
    return [_without_comments(v) for v in value] if isinstance(value, list) else value


def parse(text):
    """The Rules in the text of a rules file. Raises Broken."""
    if len(text) > MAX_CHARS:
        raise Broken("the file is over %d characters" % MAX_CHARS)
    try:
        doc = json.loads(text, parse_constant=_no_constant)
        lines = _lines(text)
        return _Reader(lines).document(_without_comments(doc))
    except json.JSONDecodeError as e:
        raise Broken("not JSON: " + e.msg, e.lineno) from None
    except Broken:
        raise
    except (ValueError, RecursionError):        # a number or a nesting that Python refuses
        raise Broken("not JSON that can be read") from None


class _Reader:
    def __init__(self, lines):
        self.lines = lines

    def bad(self, path, why):
        while path and path not in self.lines:
            path = path[:-1]
        raise Broken(why, self.lines.get(path))

    def object(self, value, path, what, known, needed=()):
        if not isinstance(value, dict):
            self.bad(path, "%s must be an object" % what)
        for key in value:
            if key not in known:
                self.bad(path + (key,), "unknown setting %r in %s" % (key[:60], what))
        for key in needed:
            if key not in value:
                self.bad(path, "%s has no %r" % (what, key))

    def list(self, value, path, what):
        if not isinstance(value, list):
            self.bad(path, "%s must be a list" % what)
        return value

    def text(self, value, path, what):
        if not isinstance(value, str) or not value or value != value.strip():
            self.bad(path, "%s must be a text without spaces around it" % what)
        return value

    def document(self, doc):
        self.object(doc, (), "the file", ("version", "roles", "rules"), ("version", "rules"))
        if type(doc["version"]) is not int or doc["version"] != 1:
            self.bad(("version",), "version must be 1")
        roles = dict(BUILT_IN)
        for i, role in enumerate(self.list(doc.get("roles", []), ("roles",), "roles")):
            self.role(role, ("roles", i), roles)
        rules = tuple(self.rule(rule, ("rules", i), roles)
                      for i, rule in enumerate(self.list(doc["rules"], ("rules",), "rules")))
        if not any(r.kind in ("group", "person") and r.until is None and "broker.roles" in r.may for r in rules):
            self.bad(("rules",), "no rule without an end date gives broker.roles to a group or a person, so nobody could "
                                 "manage access")
        return Rules(roles, rules, doc)

    def role(self, role, path, roles):
        self.object(role, path, "a role", ("id", "name", "about", "may"), ("id", "may"))
        name = self.text(role["id"], path + ("id",), "a role's id")
        if name in BUILT_IN:
            self.bad(path + ("id",), "the role %r is built in and can't be changed" % name)
        if name in roles:
            self.bad(path + ("id",), "the role %r is there twice" % name[:60])
        for key in ("name", "about"):
            if not isinstance(role.get(key, ""), str):
                self.bad(path + (key,), "a role's %s must be a text" % key)
        may = set()
        for i, permission in enumerate(self.list(role["may"], path + ("may",), "a role's may")):
            if not isinstance(permission, str) or permission not in PERMISSIONS:
                self.bad(path + ("may", i), "unknown permission %r" % str(permission)[:60])
            while permission:
                may.add(permission)
                permission = PERMISSIONS[permission]
        roles[name] = frozenset(may)

    def rule(self, rule, path, roles):
        self.object(rule, path, "a rule", WHO + ("role", "where", "until"), ("role",))
        who = [k for k in WHO if k in rule]
        if len(who) != 1:
            self.bad(path + tuple(who[1:2]), "a rule must name exactly one of " + ", ".join(WHO))
        kind, name = who[0], ""
        if kind in ("anyone", "local"):
            if rule[kind] is not True:
                self.bad(path + (kind,), "%s must be true" % kind)
        else:
            name = self.text(rule[kind], path + (kind,), "a rule's " + kind)
        role = rule["role"]
        if not isinstance(role, str) or role not in roles:
            self.bad(path + ("role",), "unknown role %r" % str(role)[:60])
        may = roles[role]
        if kind in ("token", "local") and may - READING:
            self.bad(path + ("role",), "a token or local can only get %s, and the role %r has more"
                     % (", ".join(sorted(READING)), role[:60]))
        if kind == "anyone" and "broker.roles" in may:
            self.bad(path + ("role",), "anyone can't get broker.roles")
        agents = work = EVERYWHERE
        if "where" in rule:
            if role == "admin":
                self.bad(path + ("where",), "admin can't have a where, it is everything on everything")
            where = rule["where"]
            self.object(where, path + ("where",), "where", ("agents", "work"))
            agents = self.reach(where, "agents", path + ("where", "agents"))
            work = self.reach(where, "work", path + ("where", "work"))
        until = None
        if "until" in rule:
            until = self.until(rule["until"], path + ("until",))
        return Rule(kind, name, role, may, agents, work, until, rule)

    def reach(self, where, area, path):
        if area not in where:
            return NOWHERE
        value = where[area]
        if value == "all":
            return EVERYWHERE
        if isinstance(value, dict):
            self.object(value, path, area, ("all", "except"), ("all", "except"))
            if value["all"] is not True:
                self.bad(path + ("all",), "all must be true")
            return Reach(True, self.entries(value["except"], area, path + ("except",)))
        if not isinstance(value, list):
            self.bad(path, '%s must be "all", {"all": true, "except": [...]} or a list' % area)
        return Reach(False, self.entries(value, area, path))

    def entries(self, value, area, path):
        out = set()
        for i, entry in enumerate(self.list(value, path, area)):
            prefix, colon, name = self.text(entry, path + (i,), "a name in " + area).partition(":")
            prefixes = ("box",) if area == "agents" else ("repo", "kind")
            if (colon or area == "work") and (prefix not in prefixes or not name or name != name.strip()):
                self.bad(path + (i,), "%r must be %s" % (entry[:60], "an agent's name or box:<host>" if area == "agents"
                                                         else "repo:<name> or kind:<group>"))
            out.add("kind:" + name.lower() if prefix == "kind" and colon else entry)
        return frozenset(out)

    def until(self, value, path):
        if isinstance(value, str) and _UNTIL.fullmatch(value):
            try:
                return datetime.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
            except (ValueError, OverflowError):
                pass
        self.bad(path, "until must be a date like 2030-01-31T23:59Z")


def emergency_admins(text):
    """The rules that BROKER_ACCESS_ADMIN stands for: a comma list of person:NAME and group:NAME. ValueError if bad."""
    out = []
    for entry in filter(None, (e.strip() for e in text.split(","))):
        kind, _, name = entry.partition(":")
        if kind not in ("person", "group") or not name.strip():
            raise ValueError("BROKER_ACCESS_ADMIN must be a comma list of person:NAME and group:NAME")
        out.append(Rule(kind, name.strip(), "admin", BUILT_IN["admin"], EVERYWHERE, EVERYWHERE, None, {}))
    return tuple(out)


# ---------------------------------------------------------------- the routes

# `needs` is one of these or a tuple of permissions.
NOTHING = "nothing"             # open to everybody
OWN = "own"                     # a machine endpoint with its own signature or token; the rules are never asked
ANY = "any rule"                # everybody with a rule
UNKNOWN = "unknown"             # there is no such thing: 404

# `on` says where the thing is in the request:
#   ""         the broker itself, or a list, which access_view.py filters
#   run        the rest of the path is a subject key;    session   the same, then /<session>
#   task       the rest of the path is a ticket id;      body      subject_key or task_id in the JSON body
#   module     the first part of the rest of the path
#   agent      agent in the JSON body. One of the permissions is enough, for the others all of them are needed
# `today` says who gets in without a rules file:
#   open, own  everybody
#   status     everybody; with the broker's own login, somebody signed in or a token
#   session    everybody; with the broker's own login, somebody signed in
#   login      these exist only with the broker's own login
#   stream, module, view, action   their group settings (access_gate.py)
#   pane       somebody signed in, from the page; the pane server then asks its own group
#   setup      only the people in BROKER_ACCESS_ADMIN
#   start      whoever passes the actions check, to look at what Start would write and to press it
#   none       nobody: without rules there is no such thing
# `query`: a query string is allowed. `switch`: the feature that has to be on.
Route = collections.namedtuple("Route", "method path name needs on today query switch")


def _route(method, path, name, needs, on="", today="own", query=False, switch=None):
    return Route(method, path, name, needs, on, today, query, switch)


# The first line that fits wins. {rest} takes everything after it, slashes too. `name` is the method of app.Handler that
# answers, without its "_route_". A path without a line here is a 404 for everybody.
ROUTES = (
    _route("GET", "/health", "health", NOTHING, today="open"),
    _route("GET", "/", "home", NOTHING, today="open"),
    _route("GET", "/auth/login", "sign_in", NOTHING, today="login", query=True),
    _route("GET", "/auth/callback", "sign_in", NOTHING, today="login", query=True),
    _route("GET", "/auth/logout", "sign_in", NOTHING, today="login", query=True),
    _route("GET", "/dash.html", "page", ANY, today="session"),
    _route("GET", "/dash", "state", ANY, today="status", query=True),
    _route("GET", "/state", "state", ANY, today="status", query=True),
    _route("GET", "/runs/{rest}", "run", ("work.see",), "run", "status", query=True),
    _route("GET", "/stream/{rest}", "stream", ("work.read",), "run", "stream", query=True, switch="stream"),
    # It always answers 200 with what /stream/<key> would say to this caller: forbidden, gone or ok.
    _route("GET", "/stream-status/{rest}", "stream_status", ANY, today="session", query=True),
    _route("GET", "/history/{rest}", "history", ("work.read",), "session", "stream", query=True, switch="stream"),
    _route("GET", "/fleetctl/status", "fleet_status", ANY, today="status", query=True),
    _route("GET", "/viewer-status", "viewer_status", ANY, today="session", query=True),
    _route("GET", "/viewer/{rest}", "viewer", ("agents.read",), "module", "module"),
    _route("POST", "/viewer/{rest}", "viewer", tuple(sorted(AGENT_PERMISSIONS)), "module", "module", switch="actions"),
    _route("GET", "/actions", "actions", ANY, today="session"),
    _route("GET", "/actions/settings", "settings", ("broker.settings",), today="view", switch="actions"),
    _route("GET", "/actions/rerun/{rest}", "rerun_options", ("work.rerun",), "task", "view", switch="actions"),
    _route("POST", "/actions/cancel", "action", ("work.cancel",), "body", "action", switch="actions"),
    _route("POST", "/actions/message", "action", ("work.message",), "body", "action", switch="actions"),
    _route("POST", "/actions/rerun", "action", ("work.rerun",), "body", "action", switch="actions"),
    _route("POST", "/actions/reconcile", "action", ("work.rerun",), "body", "action", switch="actions"),
    _route("POST", "/actions/move-to-front", "action", ("work.front",), "body", "action", switch="actions"),
    _route("POST", "/actions/drain", "action", ("broker.pause",), today="action", switch="actions"),
    _route("POST", "/actions/settings", "action", ("broker.settings",), today="action", switch="actions"),
    _route("POST", "/actions/module_reload", "action", ("broker.modules",), today="action", switch="actions"),
    _route("GET", "/actions/setup", "setup", ("broker.setup",), today="setup", switch="actions"),
    _route("GET", "/actions/setup-lists", "setup_lists", ("broker.setup",), today="setup", query=True, switch="actions"),
    _route("GET", "/actions/setup-import", "setup_import", ("broker.setup",), today="setup", switch="actions"),
    _route("POST", "/actions/setup", "setup_change", ("broker.setup",), today="setup", switch="actions"),
    _route("POST", "/actions/setup-undo", "setup_change", ("broker.setup",), today="setup", switch="actions"),
    _route("POST", "/actions/setup-import", "setup_change", ("broker.setup",), today="setup", switch="actions"),
    _route("POST", "/actions/setup-model-test", "setup_change", ("broker.setup",), today="setup", switch="actions"),
    _route("GET", "/actions/setup-restart", "setup_restart", ("broker.setup",), today="setup", switch="actions"),
    _route("POST", "/actions/setup-restart", "setup_change", ("broker.setup",), today="setup", switch="actions"),
    _route("POST", "/actions/setup-check", "setup_change", ("broker.setup",), today="setup", switch="actions"),
    _route("POST", "/actions/setup-test", "setup_change", ("broker.setup",), today="setup", switch="actions"),
    _route("POST", "/actions/{rest}", "unknown_action", UNKNOWN, today="action", switch="actions"),
    _route("POST", "/access/pane-pass", "pane_pass", ("agents.pane", "agents.message"), "agent", "pane", switch="panes"),
    _route("GET", "/access", "access", ("broker.roles",), today="start", switch="actions"),
    _route("GET", "/access/file", "access_file", ("broker.roles",), today="none", switch="actions"),
    _route("GET", "/access/log", "access_log", ("broker.log",), today="none", query=True, switch="actions"),
    _route("POST", "/access/start", "access_start", ("broker.roles",), today="start", switch="actions"),
    _route("POST", "/access/save", "access_save", ("broker.roles",), today="none", switch="actions"),
    _route("GET", "/web/{rest}", "web", ANY, today="session", query=True),      # ?try=2 after a load that failed
    _route("POST", "/event", "event", OWN),
    _route("POST", "/webhooks/gitlab", "webhook_gitlab", OWN),
    _route("POST", "/webhooks/github", "webhook_github", OWN),
    _route("POST", "/forge/gitlab", "webhook_gitlab_old", OWN),
    _route("POST", "/tracker/{rest}", "tracker", OWN),
    _route("POST", "/rerun", "rerun", OWN),
    _route("POST", "/message", "message", OWN),
    _route("POST", "/reconcile", "reconcile", OWN),
    _route("POST", "/drain", "drain", OWN),
    _route("POST", "/move-to-front", "move_to_front", OWN),
    _route("POST", "/canary", "canary", OWN),
    _route("GET", "/canary", "canary_result", OWN, query=True),
    _route("POST", "/catalog/refresh", "catalog_refresh", OWN),
)


def find(method, path, routes=None):
    """(the line for a request, what {rest} stands for), or (None, ""). `path` is as sent, without a slash at the end."""
    path = path or "/"
    for route in ROUTES if routes is None else routes:
        if route.method != method:
            continue
        asked = path.split("?", 1)[0] if route.query else path
        prefix, wildcard, _ = route.path.partition("{rest}")
        if asked == route.path if not wildcard else asked.startswith(prefix) and asked != prefix:
            return route, asked[len(prefix):] if wildcard else ""
    return None, ""

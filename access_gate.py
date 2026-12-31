"""access_gate.py: the one check in front of every broker route.

app.Handler makes a Request before it does anything else. It finds the line of the request in access.ROUTES, who asks and
the rules in force, and says in `refusal` what to answer instead, or None when the caller may go on. The rules are taken
once, so one request has the same ones from start to end. A path without a line is a 404 for everybody.

Without a rules file the same lookup answers with the group settings, as the broker always did (_today). With one, those
settings are not used, except a module's group, which stays in force on top.

What a caller may not see answers exactly like a name that does not exist (_made_up), before any work is done for it.
What they may see but not do is a 403. A caller without a name or without a rule gets a 401, and a page says why.

VIEW AS. `?as=group:friends` on a GET answers with the rights of that caller instead (docs/access-design.md, "View as"). Only
for somebody with broker.roles; for everybody else the parameter does not exist. It is always read from the request itself,
so each Request that is made for it later, for a stream for one, has it too.
"""
import collections, json, logging, math, os, re, threading, time, urllib.parse

import access
import access_file
import access_people
import access_view
import identity
import oidc
import pane_pass
import tickets

log = logging.getLogger("eph-broker.access")

# note: logs the refusal. read_body: the body is read first, so a bad one is still a 400 or 413.
Refusal = collections.namedtuple("Refusal", "code body note read_body")
NOT_SIGNED_IN = {"ok": False, "error": "not signed in"}
NO_ACCESS = {"ok": False, "error": "you have no access yet, ask an admin"}
NOT_HERE = {"ok": False, "error": "you may not do this here"}
NO_ACTION = {"ok": False, "error": "action not authorised"}
VIEWING = {"ok": False, "error": "you are viewing as somebody else, so nothing is changed"}
BAD_AS = {"ok": False, "error": "as must be one of group:NAME, person:NAME, token:NAME and anyone"}
NO_POST = {"error": "POST /event, /webhooks/gitlab, /webhooks/github, /rerun, /message, /reconcile, "
                    "/drain or /catalog/refresh only"}
# Rows whose work has no repo, so it goes by its kind. For any other row an unknown repo stays unknown.
WITHOUT_REPO = ("inbox", "inbox-chat")
IGNORED_SETTINGS = ("BROKER_STREAM_GROUP", "BROKER_ACTIONS_GROUP")
NAMELESS_KEPT = 100             # user agents logged per day
VIEW_AS_EVERY_S = 600           # one line in the access log per admin and whom they look as, in this time

_announced = [False]
_nameless_lock = threading.Lock()
_nameless = {"day": None, "seen": set()}
_viewed = {}                    # (admin, whom they looked as) -> when the access log got it
_unproven = {}                  # person -> whether their last page came without the proxy secret, while there are no rules


def _refusal(code, body, note=None, read_body=False):
    return Refusal(code, body, note, read_body)


def check_config():
    """Called once at startup, before any worker. ValueError for a bad BROKER_ACCESS_ADMIN; a broken rules file never stops
    the broker."""
    access.emergency_admins(os.getenv("BROKER_ACCESS_ADMIN") or "")
    pane_pass.enabled()                         # logs a key that is no good
    try:
        access_file.make_folder()
    except OSError as e:
        log.error("access rules: %s was not made (%s). Workers that start before it exists could read the last good rules and "
                  "the access log", access_file.folder(), type(e).__name__)
    rules = access_file.RULES.current()
    if rules is None:
        log.info("access rules: none, the group settings decide")
    else:
        _announce()


def _announce():
    """Say once what changes with a rules file."""
    if _announced[0]:
        return
    _announced[0] = True
    unused = [name for name in IGNORED_SETTINGS if os.getenv(name)]
    if unused:
        log.info("access rules: %s not used any more, the rules decide", ", ".join(unused))
    if identity.mode() == "headers" and not os.getenv(os.getenv("BROKER_ACTIONS_PROXY_SECRET_ENV")
                                                      or "BROKER_ACTIONS_PROXY_SECRET"):
        log.error("access rules: the proxy secret is not set (BROKER_ACTIONS_PROXY_SECRET_ENV), so nobody who comes "
                  "through the proxy has a name")


def _note_nameless(route, headers):
    """Once a day per path and user agent: who will need a token when there are rules."""
    agent, day = str(headers.get("User-Agent") or "-")[:200], int(time.time() // 86400)
    path = route.path.replace("{rest}", "<key>")
    with _nameless_lock:
        if _nameless["day"] != day:
            _nameless.update(day=day, seen=set())
        if (path, agent) in _nameless["seen"] or len(_nameless["seen"]) >= NAMELESS_KEPT:
            return
        _nameless["seen"].add((path, agent))
    log.warning("access: somebody without a name reads %s, user agent %r. With access rules a script needs a token "
                "(BROKER_ACCESS_TOKENS)", path, agent)


def nameless():
    """[(path, user agent)] of today's readers without a name: the scripts that need a token."""
    with _nameless_lock:
        return sorted(_nameless["seen"])


def _note_proof(name, headers):
    """Without rules a user header is enough to read. Remember whether the proxy secret came with it: with rules it must."""
    with _nameless_lock:
        if len(_unproven) >= 1000:
            _unproven.clear()
        _unproven[name] = not identity.from_proxy(headers)


def unproven(name):
    """Whether the last page of this person came without the proxy secret, so that rules would lock them out."""
    return identity.mode() == "headers" and _unproven.get(name, False)


def _note_view(admin, target):
    """A line in the access log when an admin starts to look as somebody."""
    now = time.monotonic()
    with _nameless_lock:
        for key in [k for k, at in _viewed.items() if now - at >= VIEW_AS_EVERY_S]:
            del _viewed[key]
        if (admin, target) in _viewed:
            return
        _viewed[(admin, target)] = now
    access_file.LOG.write("person:" + admin, "view as", target=target)


def _split_as(path):
    """(the values of `as` in the query, the path without them)."""
    base, mark, query = path.partition("?")
    values, rest = [], []
    for part in query.split("&"):
        name, _, value = part.partition("=")
        if urllib.parse.unquote_plus(name) == "as":
            values.append(urllib.parse.unquote_plus(value))
        else:
            rest.append(part)
    return values, base + (mark + "&".join(rest) if any(rest) else "") if values else path


def place_of(broker, key, waits=None):
    """The access.Place of a subject: of the run that is live now, else of its last one (places.py). What is not known for
    sure stays None. That is so for a run that waits, because its ticket may name another repo than last time. `waits` says
    whether to ask for that one, None to find out."""
    if not isinstance(key, str):
        return access.Place(None, None)
    row = (getattr(broker, "route_stamps", None) or {}).get(key)
    row = row if isinstance(row, str) else ""
    kind = row.split("/")[0].lower() or None
    adapter = getattr(broker, "adapter", None)
    lock, worker = getattr(adapter, "_lock", None), None
    if lock is not None:
        with lock:
            worker = adapter._workers.get(key)
    repo = getattr(worker, "repo", None)
    if isinstance(repo, str) and repo.strip("/") and not waits:
        return access.Place(kind, os.path.basename(repo.rstrip("/")))
    coalescer = getattr(broker, "coalescer", None)
    if waits is None:
        waits = key in (getattr(coalescer, "pending", None) or {}) and key not in (getattr(coalescer, "live", None) or {})
    known = getattr(broker, "places", None)
    last = known.get(key) if known and not waits else None
    if last and last.repo is not None and kind in (None, last.kind):    # another row by now: that was another kind of run
        return last
    if row:
        from routing_overrides import templates
        if getattr(templates().get(row), "capability", None) in WITHOUT_REPO:
            return access.Place(kind, "")
    return access.Place(kind, None)


def look_up(handler, broker, method, path):
    """The Request that app.Handler made for this, or a new one when a handler is called on its own."""
    made = vars(handler).get("_access")
    return made if isinstance(made, Request) and (method, path) in (made.key, (made.method, made.path)) \
        else Request(handler, broker, method, path)


class Request:
    def __init__(self, handler, broker, method, path):
        self.handler, self.broker = handler, broker
        self.method, self.path = self.key = (method, path)
        self.headers = getattr(handler, "headers", None) or {}
        self.rules = access_file.RULES.current()
        self.user = ""                          # the name for logs and modules, set by the check
        self._caller = None
        self.sent = getattr(handler, "path", None) or path      # the path with its query, without `as` when that counts
        self.looks_as = None                    # the value of `as`, when it counts
        self.admin = None                       # the caller behind it
        refusal = self._view_as() if self.rules is not None else None
        self.route, self.rest = access.find(method, self.path)
        self._view = None
        self._module_access = ()                # what module_access() gives, () until it is needed
        self._looked, self._valid = float("-inf"), True         # still_valid(): when it last looked, and what it found
        self.host = getattr(broker, "module_host", None)
        # Module.access is read once, like the rules: a health check in the middle of a request can change it, and who was
        # let in because the module filters must not then reach it without X-Viewer-Access.
        self._filtering = {id(m) for m in self.host.modules.values() if getattr(m, "access", False)} if self.host else set()
        on = self.route.on if self.route else ""
        self.module = self.host.modules.get(self.rest.partition("/")[0]) if self.host and on == "module" else None
        self.subject = self._subject(on)
        if self.rules is not None:
            _announce()
        self.refusal = refusal or (self._today() if self.rules is None else self._by_rules())
        if self.refusal is None and self.route.name in ("state", "run") and self.caller.kind in ("local", "nobody"):
            _note_nameless(self.route, self.headers)
        if self.rules is None and self.refusal is None and self.route.name in ("state", "page") and self.caller.kind == "person":
            _note_proof(self.caller.name, self.headers)

    def _view_as(self):
        """Take over `as` from the query when the caller may use it. A refusal when it can't be used, else None."""
        values, sent = _split_as(self.sent)
        if not values:
            return None
        path = _split_as(self.path)[1].rstrip("/")
        route = access.find(self.method, path)[0]
        if route is None or route.needs == access.OWN or route.today == "login" or not self.can("broker.roles"):
            return None
        self.path, self.sent, self.admin = path, sent, self.caller
        self.looks_as, self.user = ",".join(values)[:300], self.admin.name
        looked = access_people.viewer_as(values[0]) if len(values) == 1 else None
        if looked is None:                      # never the admin's own page in its place
            return _refusal(400, BAD_AS)
        if self.method != "GET":
            return _refusal(403, VIEWING)
        self._caller = looked
        _note_view(self.admin.name, self.looks_as)
        return None

    @property
    def caller(self):
        if self._caller is None:
            peer = getattr(self.handler, "client_address", None)
            ask = identity.who if self.rules is None else identity.caller
            self._caller = ask(self.headers, peer[0] if isinstance(peer, tuple) and peer else None)
        return self._caller

    @property
    def view(self):
        """What the caller may find in an answer (access_view.View), None without a rules file: then it is everything."""
        if self._view is None and self.rules is not None:
            self._view = access_view.View(self)
        return self._view

    def place_of(self, key, waits=None):
        return place_of(self.broker, key, waits)

    def _subject(self, on):
        """The subject key that the path names, None when it names none."""
        if on == "run":
            return urllib.parse.unquote(self.rest)
        if on == "session":
            return urllib.parse.unquote(self.rest.rpartition("/")[0])
        if on == "task" and re.fullmatch(r"[0-9]{1,20}", self.rest):
            return tickets.vikunja_ref(int(self.rest))
        return None

    # ------------------------------------------------------------ without a rules file

    def _today(self):
        """The refusal that the settings from before the rules give, or None."""
        label = self.route.today if self.route else None
        if label in ("open", "own"):
            return None
        if identity.mode() == "oidc" and label != "login":
            if self.method == "GET":
                kind = self.caller.kind
                if kind != "person" and not (kind == "token" and label == "status"):
                    return _refusal(401, NOT_SIGNED_IN)
            elif self.path.startswith(("/viewer/", "/actions/")) and not identity.signed_in(self.headers):
                return _refusal(401, NOT_SIGNED_IN, lambda: self._reject("", self.path.split("/")[2], "no-session"))
        if self.route is None or label == "login" and identity.mode() != "oidc":
            return self._not_found()
        ask = {"stream": self._today_stream, "module": self._today_module, "view": self._today_view,
               "action": self._today_action, "setup": self._today_setup, "pane": self._today_pane,
               "start": self._today_start, "none": self._not_found}.get(label)
        return ask() if ask else None

    def _today_stream(self):
        import stream
        if not stream.enabled():
            return _refusal(404, {"error": "not found"})
        allowed, self.user = stream.authorized(self.headers)
        if allowed:
            return None
        return _refusal(403, {"error": "forbidden"}, lambda: stream.log.warning(
            "%s DENY user=%r key=%r", self.route.name, self.user, self.subject))

    def _today_view(self):
        import actions
        refused = actions._view_refusal(self.handler)
        return _refusal(*refused) if refused else None

    def _today_action(self):
        import actions
        if not actions.enabled():
            return _refusal(404, {"error": "not found"})
        allowed, self.user, why = actions.check(self.headers)
        return None if allowed else _refusal(403, NO_ACTION, lambda: self._reject(self.user, self.rest_of_action(), why),
                                             read_body=True)

    def _today_pane(self):
        """A pass without rules has no rights in it: the pane server still asks for its own group."""
        import actions
        if not pane_pass.enabled():
            return self._not_found()
        self.user = self.caller.name
        why = identity.refusal(self.headers) or actions.not_from_the_page(self.headers) \
            or ("" if self.caller.kind == "person" else "identity")
        if not why:
            return None
        return _refusal(*((401, NOT_SIGNED_IN) if why == "no-session" else (403, NO_ACTION)),
                        lambda: self._reject(self.user, self._verb(), why), read_body=True)

    def _today_start(self):
        """Whoever passes the actions check, to press Start. Nothing with BROKER_ACCESS_FILE=off."""
        import actions
        if access_file.rules_path() is None or not actions.enabled():
            return self._not_found()
        allowed, self.user, why = actions.check(self.headers) if self.method == "POST" else \
            (actions.may_act(self.headers), self.caller.name, "identity")
        if allowed:
            return None
        return _refusal(*((401, NOT_SIGNED_IN) if why == "no-session" else (403, NO_ACTION)),
                        None if self.method == "GET" else lambda: self._reject(self.user, self._verb(), why),
                        read_body=self.method == "POST")

    def _today_setup(self):
        """Without rules nobody has broker.setup but the emergency admins: the actions group never could do that much. The
        caller is asked for as strictly as with rules, so the proxy secret or a session is needed for reading too."""
        import actions
        if not actions.enabled():
            return _refusal(404, {"error": "not found"})
        peer = getattr(self.handler, "client_address", None)
        self._caller = identity.caller(self.headers, peer[0] if isinstance(peer, tuple) and peer else None)
        self.user = self._caller.name
        admins = access.NO_RULES._replace(rules=access.emergency_admins(os.getenv("BROKER_ACCESS_ADMIN") or ""))
        why = "" if access.can(self._caller, "broker.setup", admins) else "identity"
        why = why or self.method == "POST" and actions.not_from_the_page(self.headers)
        if not why:
            return None
        return _refusal(403, NO_ACTION, lambda: self._reject(self.user, self.rest_of_action(), why))

    def _today_module(self):
        import actions
        import modhost
        if self.host is None:
            return self._not_found()
        if self.module is None:
            return _refusal(404, {"error": "not found"})
        allowed, self.user = modhost.allowed(self.headers, self.module)
        if not allowed:
            return _refusal(403, {"error": "forbidden"})
        if self.method == "POST":
            allowed, _, why = actions.check(self.headers)
            if not actions.enabled() or not allowed:
                return _refusal(403, {"error": "action not authorised"},
                                lambda: self._reject(self.user, "module_post", why or "disabled"))
        return None

    # ------------------------------------------------------------ with a rules file

    def can(self, permission, **thing):
        return access.can(self.caller, permission, self.rules, **thing)

    def _by_rules(self):
        """The refusal that the rules give, or None."""
        import actions
        import stream
        route = self.route
        if route is None or route.needs == access.UNKNOWN or route.today == "login" and identity.mode() != "oidc":
            return self._not_found()
        if route.needs in (access.NOTHING, access.OWN):
            return None
        self.user = self.caller.name
        if self.looks_as:                       # it goes into a header for modules, which can't be empty
            self.user = re.sub(r"[^ -~]", "?", self.user or self.looks_as)
            if route.name == "page":            # the page itself says that there is nothing to see for them
                return None
        else:
            access_people.SEEN.note(self.caller)
        if not access.rules_for(self.caller, self.rules):
            return self._denied(401, NO_ACCESS if self.caller.kind == "person" else NOT_SIGNED_IN, "no-rule")
        if route.switch and not {"stream": stream, "actions": actions, "panes": pane_pass}[route.switch].enabled():
            return _refusal(404, {"error": "not found"})
        if self.method == "POST":
            why = actions.not_from_the_page(self.headers)
            if why:
                return self._denied(403, NO_ACTION, why)
        if route.needs == access.ANY:
            return None
        if route.on == "module":
            if self.module is None or not self.opens(self.module):
                return self._denied(404, {"error": "not found"}, "hidden")
            return None if self.method == "GET" or self._filters(self.module) or self.may_act() \
                else self._denied(403, NOT_HERE, "no-permission")
        if route.on == "body":                  # refused_in() asks again once the body says which run
            allowed = all(access.somewhere(self.caller, p, self.rules) for p in route.needs)
        elif route.on == "agent":               # refused_agent() asks again once the body says which agent
            allowed = any(access.somewhere(self.caller, p, self.rules) for p in route.needs)
        elif route.on:
            return self.refused_on(self.subject, place=self._session_place() if route.on == "session" else None)
        else:
            allowed = all(self.can(p) for p in route.needs)
        return None if allowed else self._denied(403, NOT_HERE, "no-permission")

    def _session_place(self):
        """The place of the old run that the path names. The subject may be in another repo by now."""
        import stream
        return stream.past_place(self.subject, self.rest.rpartition("/")[2])

    def refused_on(self, key, extra=(), place=None):
        """The refusal for one run, or None. `place`: where it belongs, when that is not the subject's place now."""
        place = place or self.place_of(key)
        if not self.view.sees(key, place):
            return self._denied(*self._made_up(key), "hidden", key)
        missing = [p for p in self.route.needs + tuple(extra) if not self.can(p, work=place)]
        return self._denied(403, NOT_HERE, "no-permission", key, missing[0]) if missing else None

    def refused_in(self, body):
        """The same for an action, whose run is in its JSON body. None without a rules file: that check is done."""
        if self.rules is None or self.route.on != "body":
            return None
        if self.path != "/actions/rerun":
            return self.refused_on(body.get("subject_key"))
        try:
            key = "vikunja:task:%d" % int(body.get("task_id"))      # the number Broker.ops_rerun reads from it
        except (TypeError, ValueError, OverflowError):
            key = None
        return self.refused_on(key, () if body.get("model") is None else ("work.model",))

    def refused_agent(self, name):
        """The refusal for one agent, whose name is in the JSON body, or None. One of the permissions is enough."""
        if self.rules is None:
            return None
        rights = self.view.agent_rights(name)
        if "agents.see" not in rights:
            return self._denied(404, {"ok": False, "error": "not found"}, "hidden", name)
        return None if set(rights) & set(self.route.needs) else self._denied(403, NOT_HERE, "no-permission", name)

    def _made_up(self, key):
        """(code, body) that this route gives for a run that does not exist."""
        import dash
        import stream
        name = self.path[len("/actions/"):] if self.route.name == "action" else self.route.name
        if name == "run":
            return dash.unknown_run(key)
        return {"stream": (404, {"error": stream.GONE}),
                "history": (404, {"error": stream.NOT_RECORDED}),
                "rerun_options": (404, {"error": "Rerun model unavailable; no current row."}),
                "cancel": (409, {"ok": False, "error": "no live worker on that subject"}),
                "message": (409, {"ok": False, "error": "no live worker on that subject"}),
                "rerun": (409, {"ok": False, "error": "ticket unreadable (fail-closed): ticket fetch returned no body"}),
                "reconcile": (409, {"ok": False, "error": "no recovery entry for that subject"}),
                "move-to-front": (409, {"ok": False, "error": "subject is not pending or waiting for a worker slot"}),
                }[name]

    def _denied(self, code, body, why, thing=None, permission=None):
        """A refusal that the access log gets, and for a POST also the log of refused actions."""
        needs = self.route.needs
        permission = permission or (needs[0] if isinstance(needs, tuple) else needs)
        who = self.caller.kind + (":" + self.caller.name if self.caller.name else "")

        def note():
            if self.looks_as:                   # nobody tried anything
                return
            access_file.LOG.refused(who, permission, self.method + " " + self.route.path, thing or self.subject or self.rest)
            if self.method == "POST":
                self._reject(self.user, self._verb(), why)
        return _refusal(code, body, note, read_body=self.route.name in (
            "action", "setup_change", "pane_pass", "access_start", "access_save"))

    # ------------------------------------------------------------ for the handlers

    def _filters(self, module):
        """Whether a dashboard module goes by X-Viewer-Access itself, as its /healthz said when this request came in."""
        return id(module) in self._filtering

    def opens(self, module):
        """Whether the caller may open a dashboard module. With rules one that filters by agent (Module.access) opens for
        everybody who sees an agent. Any other can't hide one, so it takes the right to read every agent, later ones too.
        The module's own group stays in force on top."""
        if self.rules is None:
            import modhost
            return modhost.allowed(self.headers, module)[0]
        group = (os.getenv(module.config["group_var"]) or "").strip()
        allowed = access.somewhere(self.caller, "agents.see", self.rules) if self._filters(module) else self.can("agents.read")
        return allowed and self.caller.kind == "person" and bool(group) and group in self.caller.groups

    def may_act(self):
        """Whether the caller may act in a module that opens for them: with rules, only with every agent permission. One
        that filters by agent goes by module_access() instead."""
        import actions
        import modhost
        if self.rules is None:
            return modhost.can_act(self.headers)
        return actions.enabled() and all(self.can(p) for p in access.AGENT_PERMISSIONS)

    def module_access(self):
        """The value of X-Viewer-Access for this request, None when the module is not told: without rules, or because it
        doesn't know the header."""
        if self._module_access == ():
            self._module_access = json.dumps(self.view.module_access(), separators=(",", ":")) \
                if self.view and self.module and self._filters(self.module) else None
        return self._module_access

    def _has_session(self):
        return self.rules is None or (self.admin or self.caller).kind == "person"

    def still_valid(self):
        """Whether a long answer may go on. It may not once the session is over, or once the rules, as they are now, would
        refuse the same request. For a module the broker doesn't know which agent an answer is about, so there any change
        of what the module was told ends it: the browser asks again by itself. The rules are asked at most once in
        access_file.CHECK_S. A token or a local script has no session that could end."""
        if self._has_session() and not identity.still_valid(self.headers):
            return False
        now = time.monotonic()
        if self._valid and now - self._looked >= access_file.CHECK_S:
            self._looked = now
            if self.rules is not None or access_file.RULES.current() is not None:
                again = Request(self.handler, self.broker, self.method, self.path)
                self._valid = again.refusal is None and again.looks_as == self.looks_as \
                    and again.module_access() == self.module_access()
        return self._valid

    def time_left(self):
        return identity.time_left(self.headers) if self._has_session() else math.inf

    def _verb(self):
        """What the log of refused actions calls this POST."""
        return {"module": "module_post", "agent": "pane_pass"}.get(self.route.on) or \
            (self.route.name if self.route.name.startswith("access_") else self.rest_of_action())

    def rest_of_action(self):
        return self.path[len("/actions/"):]

    @staticmethod
    def _reject(user, verb, why):
        import actions
        actions.reject(user, verb, why)

    def _not_found(self):
        return _refusal(404, {"error": "not found"} if self.method == "GET" or self.path.startswith("/actions/") else NO_POST)

    def refuse(self, refusal=None):
        """Send the refusal."""
        refusal = refusal or self.refusal
        if refusal.read_body and self.refusal is refusal and self.handler._body() is None:
            return None                         # the 400 or 413 is sent
        if refusal.note:
            refusal.note()
        if refusal.code == 401 and self.method == "GET" and (
                self.path.split("?", 1)[0] == "/dash.html" or "text/html" in (self.headers.get("Accept") or "")):
            if identity.mode() == "oidc" and (self.admin or self.caller).kind != "person":
                return oidc.redirect(self.handler, oidc.login_url(self.handler.path))
            return oidc._answer(self.handler, 401, "You have no access yet. Ask an admin of this broker.")
        return self.handler._reply(refusal.code, refusal.body)

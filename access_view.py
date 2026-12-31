"""access_view.py: what one caller may find in the broker's answers when a rules file is in force.

access_gate.Request makes one View per request (`asked.view`, None without a rules file). Every list, count, error and free
text goes through it before it is counted or cut to a page (docs/access-design.md, "Where names could leak").

A run is seen with work.see on its place, and one in a chat with an agent also needs agents.see on that agent, whose name
is in the subject key. An agent is seen with agents.see on every box that it could be on.

The name in a chat's key is the handle of a bot, which can differ from the agent's name. View._names() knows every word an
agent goes by. A handle that fits several agents takes agents.see on all of them, and one that fits none takes it on every
agent, because the registry of the chats can be another file.

Free text is dropped when it has such a word of a hidden agent as a whole word. The words come from the registry, the other
boxes, the fleet status and the rules. While a registry that is configured can't be read, nobody knows them, so only
somebody who may see every agent gets free text and chats.
"""
import logging, re

import access
import coalescer
from fleetctl import boxes, registry

log = logging.getLogger("eph-broker.access")

LOOKING = frozenset(("agents.see", "agents.read", "agents.pane", "work.see", "work.read"))    # the rest are actions
RUN_TEXT = ("title", "waiting", "last", "model_reason")
AGENT_TEXT = ("ledger", "status", "role", "context", "pool_bot")
NOT_RUNNING = (None, "stood_down")
STORED_CUT = 200                # the length to which a run's title and its last failure are cut before they are stored


def _stem(word):
    """A name or a handle as _names() has it: in lower case and without the "-bot" at its end."""
    word = word.strip().lower() if isinstance(word, str) else ""
    return word[:-len("-bot")] if word.endswith("-bot") else word


class View:
    def __init__(self, asked):
        self.asked = asked
        self.all_work, self.all_agents = asked.can("work.see"), asked.can("agents.see")
        self._where = None                      # agent -> the boxes it could be on; None until it is needed
        self._also = {}                         # agent -> its other names in the registry: on the bus, and its bot's handle
        self._by_word = None                    # what _names() returns; None until it is needed
        self._known = set()                     # the agents that are more than a name in a rule
        self._unknown = False                   # the registry is configured and can't be read
        self._hidden = None                     # the words of hidden agents, and the pattern that finds them

    # ------------------------------------------------------------ agents

    def _agents(self):
        if self._where is not None:
            return self._where
        where, retired = {}, {}
        if registry.registry_path():
            import zulip_wake
            try:
                for row in registry.every_row():
                    (retired if row.get("stood_down") else where).setdefault(row["name"], set()).add(row.get("host"))
                    self._also[row["name"]] = row.get("bus_name"), zulip_wake.bot_handle(row.get("bot_env"))
            except Exception as e:              # a half-written file, for one
                log.error("access: the registry can't be read (%s), so names in free text can't be checked",
                          type(e).__name__)
                self._unknown = True
        for box in boxes.last_seen():
            for name, entry in box.agents.items():
                (retired if entry.get("state") in NOT_RUNNING else where).setdefault(name, set()).add(box.host)
        self._where = {**retired, **where}
        return self._where

    def everybody(self):
        """{agent: the boxes it could be on}, whether the caller sees it or not. For the Access page only."""
        hosts = self._hosts()
        return {name: sorted(filter(None, self._on(name, hosts.get(name, ())))) for name in {*self._agents(), *hosts}}

    def _names(self):
        """{word: the agents that go by it}, each word as _stem() gives it. The one place that says which agent a handle or
        a word in a text can mean."""
        if self._by_word is None:
            import dash
            listed = {row["name"] for row in dash.fleet_snapshot().get("agents") or ()}     # some are in no registry
            ruled = {n for rule in self.asked.rules.rules for n in rule.agents.names if not n.startswith("box:")}
            self._known = {*self._agents(), *listed}
            self._by_word = {}
            for name in self._known | ruled:
                for word in filter(None, map(_stem, (name, *self._also.get(name, ())))):
                    self._by_word.setdefault(word, set()).add(name)
        return self._by_word

    def _sees_handle(self, handle):
        agents = self._names().get(_stem(handle), set())
        return bool(agents & self._known) and not self._unknown and all(map(self.sees_agent, agents))

    def _on(self, name, hosts=()):
        """The boxes to ask about. [None] when the box is not known."""
        found = set(self._agents().get(name) or ()) | set(hosts)
        return found or {None if self._unknown else registry.broker_host() or None}

    def can_agent(self, permission, name, hosts=()):
        return all(self.asked.can(permission, agent=name, box=box) for box in self._on(name, hosts))

    def sees_agent(self, name, hosts=()):
        return self.all_agents or self.can_agent("agents.see", name, hosts)

    # ------------------------------------------------------------ runs

    def sees(self, key, place):
        if not self.asked.can("work.see", work=place):
            return False
        if self.all_agents or not isinstance(key, str) or not key.startswith("zulip:"):
            return True
        return self._sees_handle(key[len("zulip:"):].rpartition(":")[0])

    def sees_key(self, key, waits=None):
        return self.sees(key, self.asked.place_of(key, waits))

    def may_run(self, key, place):
        """What the caller can do with a row. Reading goes by the row's own place, an action by the subject's, like the
        check that the action meets."""
        import actions
        now = self.asked.place_of(key)
        acts = actions.enabled() and self.sees(key, now)
        return sorted(p for p in access.WORK_PERMISSIONS
                      if (p in LOOKING or acts) and self.asked.can(p, work=place if p in LOOKING else now))

    def may_agent(self, name, hosts=()):
        import actions
        acts = actions.enabled()
        return sorted(p for p in access.AGENT_PERMISSIONS if (p in LOOKING or acts) and self.can_agent(p, name, hosts))

    @staticmethod
    def _hosts():
        """{agent: the boxes that the fleet status names for it}"""
        import dash
        return {row["name"]: row.get("hosts") or () for row in dash.fleet_snapshot().get("agents") or ()}

    def agent_rights(self, name):
        """What the caller may do with the agent of this name, for a request that only has the name. One that nobody knows
        is on no known box, as for module_access()."""
        import actions
        hosts = self._hosts()
        known = name in self._agents() or name in hosts
        if known:
            return self.may_agent(name, hosts.get(name, ()))
        acts = actions.enabled()
        return sorted(p for p in access.AGENT_PERMISSIONS if (p in LOOKING or acts) and self.asked.can(p, agent=name))

    def module_access(self):
        """What a module that knows X-Viewer-Access is told, the same as may_agent() says for each agent."""
        import actions

        def agents():
            hosts = self._hosts()
            return {name: self._on(name, hosts.get(name, ())) for name in {*self._agents(), *hosts}}
        may = access.AGENT_PERMISSIONS if actions.enabled() else access.AGENT_PERMISSIONS & LOOKING
        return access.for_module(self.asked.caller, self.asked.rules, agents, may)

    def runs(self, rows, waits=None):
        """The rows the caller sees, each with its `may`. `waits` as in access_gate.place_of()."""
        return self.placed((row, self.asked.place_of(row["key"], waits)) for row in rows)

    def placed(self, pairs):
        """The same for (row, its place)."""
        return [self.run(row, place) for row, place in pairs if self.sees(row["key"], place)]

    def run(self, row, place):
        out = dict(self.clean(row, RUN_TEXT), may=self.may_run(row["key"], place))
        if "held_by" in out:
            out["held_by"] = [key for key in out["held_by"] if self.sees_key(key)]
        return out

    # ------------------------------------------------------------ text

    def text(self, value):
        """The text, or None when it names an agent that is hidden from the caller."""
        if self.all_agents or not isinstance(value, str) or not value:
            return value
        if self._hidden is None:
            words = sorted(w for w, agents in self._names().items() if not all(map(self.sees_agent, agents)))
            self._hidden = words, re.compile(r"(?<![^\W_])(?:%s)(?![^\W_])" % "|".join(map(re.escape, words)) if words
                                             else r"(?!)", re.I)
        whole = getattr(value, "whole", value)              # dash.Cut
        return None if self._unknown or self._hidden[1].search(whole) or self._ends_in_a_name(whole) else value

    def _ends_in_a_name(self, text):
        """Whether a text that was cut before it was stored can end in the first letters of a hidden agent's name."""
        text = text.lower() if len(text) == STORED_CUT else ""
        return any(text.endswith(word[:n]) and not text[:-n][-1:].isalnum()
                   for word in self._hidden[0] for n in range(1, len(word)))

    def clean(self, row, fields):
        return {k: self.text(v) if k in fields else v for k, v in row.items()}

    # ------------------------------------------------------------ whole answers

    def fleet(self, fleet):
        """The fleet block of /state."""
        rows = fleet.get("agents")
        if not isinstance(rows, list):
            return fleet
        seen = [row for row in rows if self.sees_agent(row["name"], row.get("hosts") or ())]
        out = dict(fleet, agents=[dict(self.clean(row, AGENT_TEXT), may=self.may_agent(row["name"], row.get("hosts") or ()))
                                  for row in seen])
        if "boxes" in out:
            used = {host for row in seen for host in self._on(row["name"], row.get("hosts") or ())}
            out["boxes"] = [box for box in out["boxes"] if self.all_agents or box["host"] in used]
        return out

    def drain(self, drain):
        """The drain status. It counts and names all work, so others only learn whether new runs are paused."""
        if drain is None or not self.all_work:
            return drain and {"enabled": bool(drain.get("enabled"))}
        out = self.recovery(drain)
        return dict(out, recovery_may={key: self.may_run(key, self.asked.place_of(key))
                                       for key in out.get("recovery_subjects") or ()})

    def recovery(self, status):
        """A drain status, or an answer that has one in it, for a caller who sees all work: without the chats with agents
        that are hidden from them. An answer without a drain status stays as it is."""
        if "recovery_subjects" not in status:
            return status
        seen = [key for key in status["recovery_subjects"] or () if self.sees_key(key)]
        return dict(status, recovery_subjects=seen, recovery_required=len(seen))

    def fleet_status(self, detail):
        """GET /fleetctl/status, with its state counts counted from the rows that are left."""
        if self.all_agents:
            return detail
        agents = {name: row for name, row in detail["agents"].items() if self.sees_agent(name)}
        out = dict(detail, agents=agents)
        for part, field in (("supervise", "state"), ("context", "context_state")):
            if out.get(part):
                states = [row[field] for row in agents.values() if row[field] is not None]
                out[part] = dict(out[part], states={state: states.count(state) for state in dict.fromkeys(states)})
        return out

    def modules(self, status):
        """GET /viewer-status. An error text can quote anything, so it needs the right to look after modules."""
        if self.asked.can("broker.modules"):
            return status
        return {name: {k: v for k, v in row.items() if k != "last_error"} for name, row in status.items()}

    def reply(self, verb, body):
        """The answer to an action. The ones about a queue would tell about work the caller may not see."""
        if verb == "drain" and body.get("drain"):
            return dict(body, drain=self.recovery(body["drain"]) if self.all_work else self.drain(body["drain"]))
        if verb == "reconcile" and body.get("ok"):
            return self.recovery(body) if self.all_work else \
                {k: body[k] for k in ("ok", "subject_key", "decision", "outcome") if k in body}
        if verb == "rerun":
            body = {k: v for k, v in body.items() if k != "queue_id" or self.all_work}
            error = str(body.get("error") or "")
            if error.startswith(coalescer.HELD_BEHIND):
                held_by = error[len(coalescer.HELD_BEHIND):].partition(") on this subject")[0].split(", ")
                if not self.all_work or not all(map(self.sees_key, held_by)):
                    body["error"] = coalescer.NO_DOUBLE_SPAWN
        return body

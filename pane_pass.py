"""pane_pass.py: passes for the live terminal, POST /access/pane-pass.

The pane server (viewer/panes.py) is a process of its own, maybe on another box, so it can't read the access rules. The
page asks the broker for a pass for one agent and shows it there (docs/access-design.md, "The pane server"). A pass has the
person, the agent, what they may do there, an end PASS_S seconds ahead and a random value, signed with HMAC-SHA256. The
key is known to the broker and the pane server only: BROKER_PANE_PASS_KEY_ENV names the variable that holds it.

FAIL CLOSED. Without a key, or with a short one, the route is a 404 and nobody gets a pass. Without a rules file a pass has
no list of rights (null): the pane server then asks its own group, as it did before there were passes.

The format is read by read_pass() in viewer/panes.py: base64url(JSON) + "." + hex HMAC of that text.
"""
import base64, hashlib, hmac, json, logging, os, secrets, time

log = logging.getLogger("eph-broker.access")

PASS_S = 60
KEY_MIN = 32
RIGHTS = ("agents.message", "agents.pane", "agents.type")       # what the pane server can do for somebody
_warned = set()


def _key():
    name = (os.getenv("BROKER_PANE_PASS_KEY_ENV") or "").strip()
    if not name:
        return None
    key = os.fsencode(os.getenv(name) or "").strip()
    if len(key) >= KEY_MIN:
        return key
    if name not in _warned:
        _warned.add(name)
        log.error("BROKER_PANE_PASS_KEY_ENV: %s is unset or under %d bytes, so nobody gets a pass for the terminal",
                  name, KEY_MIN)
    return None


def enabled():
    return _key() is not None


def issue(person, agent, may, ends=None):
    """A pass. `may` is a list of permissions, None without rules. `ends`: when the person's session does, if known."""
    until = time.time() + PASS_S
    data = {"v": 1, "person": person, "agent": agent, "ends": until if ends is None else min(until, ends),
            "may": None if may is None else [p[len("agents."):] for p in RIGHTS if p in may], "id": secrets.token_urlsafe(18)}
    text = base64.urlsafe_b64encode(json.dumps(data, separators=(",", ":")).encode())
    return text.decode() + "." + hmac.new(_key(), text, hashlib.sha256).hexdigest()


def serve(handler, asked):
    """POST /access/pane-pass {"agent"}. access_gate has already looked at who asks and that it came from the page."""
    raw = handler._body()
    if raw is None:
        return None
    try:
        body = json.loads(raw or b"{}")
    except (ValueError, RecursionError):
        body = None
    agent = body.get("agent") if isinstance(body, dict) else None
    if not isinstance(agent, str) or not agent:
        return handler._reply(400, {"ok": False, "error": "agent must be a non-empty string"})
    refused = asked.refused_agent(agent)
    if refused:
        return asked.refuse(refused)
    may = asked.view.agent_rights(agent) if asked.view else None
    return handler._reply(200, {"ok": True, "pass": issue(asked.caller.name, agent, may, asked.caller.ends)})

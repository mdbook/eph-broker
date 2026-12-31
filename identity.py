"""identity.py: who is asking. The one place that turns a request into a kind, a name and groups, or nobody.

stream.py, actions.py, modhost.py and app.py ask here and never read an identity header themselves. BROKER_AUTH_MODE
picks the source:

  headers  DEFAULT. A reverse proxy in front did the sign-in and sets the headers named by BROKER_STREAM_USER_HEADER
           and BROKER_STREAM_GROUPS_HEADER (BROKER_STREAM_GROUPS_SEP separates the groups). It must strip a client's
           own copies. For the dashboard's actions it also proves itself with the proxy secret, because anything on
           the host can reach the broker's loopback port and set headers.
  oidc     The broker signs people in itself (oidc.py) and only the session cookie counts. Identity headers and the
           proxy secret are not looked at, whoever sent them. A valid session takes the place of the proxy secret.

Any other value refuses startup (check_config), and counts as oidc until then: a typo never opens the dashboard.

who() answers with a Viewer:
  kind    person  signed in, by the proxy or by the broker
          token   a script with one of the tokens() (oidc mode only; access.ROUTES says which pages that opens)
          local   nobody, but the request comes straight from this machine
          nobody  everybody else
  name    of the person or the token, else ""
  groups  of the person, else ()
  ends    when the session ends (epoch seconds), None when that is not known

There "local" is a label and gives no rights. A proxy on this machine connects from loopback too, and one that adds no
forwarding header makes its visitors look local.

caller() gives the same Viewer for the rules file (docs/access-design.md, "Who is asking"), where "local" can have
rights. It is stricter: the proxy has to send its secret with every request, tokens work in both modes, and a wrong
secret, a wrong token or a trusted header sent twice makes the request nobody's.
"""
import collections, hmac, ipaddress, logging, math, os, re, time

import oidc

log = logging.getLogger("eph-broker.identity")

MODES = ("headers", "oidc")
SECRET_MIN = 16            # a shorter proxy secret or read token is refused (fail-closed), logged once
_TOKEN_ENTRY = re.compile(r"([A-Za-z0-9._-]{1,64})=([A-Za-z_][A-Za-z0-9_]*)")      # name=VARIABLE
_FORWARDED = ("X-Forwarded-For", "X-Forwarded-Host", "X-Real-IP", "Forwarded", "Via")
_CLIENT_HEADERS = {"host", "cookie", "user-agent", "referer", "origin", "authorization", "forwarded", "x-real-ip"}
_warned_no_group, _warned_unsafe, _warned_short = set(), set(), set()

Viewer = collections.namedtuple("Viewer", "kind name groups ends")


def _raw_mode():
    return (os.getenv("BROKER_AUTH_MODE") or "").strip().lower() or "headers"


def mode():
    return "headers" if _raw_mode() == "headers" else "oidc"


def check_config():
    """Called once at startup. Raises ValueError for an unknown mode or unusable OIDC settings."""
    if _raw_mode() not in MODES:
        raise ValueError("BROKER_AUTH_MODE must be one of " + ", ".join(MODES))
    if token_list("BROKER_ACCESS_TOKENS"):      # with the older list alone, only the oidc mode needs a good one
        tokens()
    if mode() == "oidc":
        oidc.settings()
        for name, var in tokens().items():
            if not os.getenv(var):
                log.error("BROKER_ACCESS_TOKENS or BROKER_READ_TOKENS: %s is not set, so the token %s opens nothing",
                          var, name)


# ---------------------------------------------------------------- trusted headers

def _identity_header(var):
    """The configured header name, or "" when unset or a client-settable name (fail-closed, logged once)."""
    name = (os.getenv(var) or "").strip()
    low = name.lower()
    if low in _CLIENT_HEADERS or low.startswith("x-forwarded-"):
        if (var, low) not in _warned_unsafe:
            _warned_unsafe.add((var, low))
            log.error("%s=%s is a client-settable header, refusing to trust it -> every request it guards 403s", var, name)
        return ""
    return name


def _long_enough(name, secret):
    if len(secret) >= SECRET_MIN:
        return True
    if name not in _warned_short:
        _warned_short.add(name)
        log.error("%s is under %d characters -> refused every time (fail-closed)", name, SECRET_MIN)
    return False


def _matches(name, got):
    """Constant-time compare of a header value with the secret in the variable `name`. False while that is unset."""
    secret = os.getenv(name)
    return bool(secret and _long_enough(name, secret) and got) and \
        hmac.compare_digest(secret.encode(), str(got).encode("utf-8", "replace"))


def _proxy_ok(headers):
    return _matches(os.getenv("BROKER_ACTIONS_PROXY_SECRET_ENV") or "BROKER_ACTIONS_PROXY_SECRET",
                    headers.get(os.getenv("BROKER_ACTIONS_PROXY_HEADER") or "X-Broker-Proxy-Secret"))


def from_proxy(headers):
    """Whether this request has the proxy's secret, in either mode."""
    return _proxy_ok(headers)


def duplicated(headers):
    """A trusted header sent twice. Lookups take the first copy, so a proxy that appends instead of replacing
    would let a client's own copy win. Refuse instead of guessing. In oidc mode no header is trusted."""
    get_all = getattr(headers, "get_all", None)
    if get_all is None or mode() == "oidc":
        return False
    names = (os.getenv("BROKER_ACTIONS_PROXY_HEADER") or "X-Broker-Proxy-Secret",
             os.getenv("BROKER_STREAM_USER_HEADER"), os.getenv("BROKER_STREAM_GROUPS_HEADER"))
    return any(n and len(get_all(n.strip()) or []) > 1 for n in names)


def _header_person(headers):
    user_h = _identity_header("BROKER_STREAM_USER_HEADER")
    groups_h = _identity_header("BROKER_STREAM_GROUPS_HEADER")
    user = (headers.get(user_h) or "").strip() if user_h else ""
    if not user:
        return None
    sep = os.getenv("BROKER_STREAM_GROUPS_SEP") or "|"
    groups = (headers.get(groups_h) or "").split(sep) if groups_h else ()
    return Viewer("person", user, tuple(g.strip() for g in groups), None)


# ---------------------------------------------------------------- tokens

def token_list(setting):
    """One list setting as {name: variable that holds the token}. ValueError for a bad list."""
    out = {}
    for entry in filter(None, (e.strip() for e in (os.getenv(setting) or "").split(","))):
        found = _TOKEN_ENTRY.fullmatch(entry)
        if not found or found[1] in out:        # don't repeat the entry: it could be a token, put there by mistake
            raise ValueError("%s must be a comma list of name=VARIABLE, each name once" % setting)
        out[found[1]] = found[2]
    return out


def tokens():
    """BROKER_ACCESS_TOKENS and the older BROKER_READ_TOKENS as one list. ValueError for a bad one, or for a name that
    means another variable in the other."""
    new, old = token_list("BROKER_ACCESS_TOKENS"), token_list("BROKER_READ_TOKENS")
    for name in new.keys() & old.keys():
        if new[name] != old[name]:
            raise ValueError("BROKER_ACCESS_TOKENS and BROKER_READ_TOKENS both have the name %s" % name)
    return {**old, **new}


def _token(headers):
    get_all = getattr(headers, "get_all", None)
    sent = (get_all("Authorization") or []) if get_all else [headers.get("Authorization") or ""]
    scheme, _, value = sent[0].partition(" ") if len(sent) == 1 else ("", "", "")
    if scheme.lower() != "bearer":
        return None
    names = [name for name, var in tokens().items() if _matches(var, value.strip())]
    return Viewer("token", names[0], (), None) if names else None


# ---------------------------------------------------------------- both modes

def _is_local(headers, peer):
    try:
        return ipaddress.ip_address(peer).is_loopback and not any(headers.get(h) for h in _FORWARDED)
    except ValueError:                          # no address given
        return False


def who(headers, peer=None):
    """The Viewer behind a request. `peer` is the address it came from; without it nobody is ever "local"."""
    if mode() == "oidc":
        record, left = oidc.session(headers)
        found = Viewer("person", record["user"], tuple(record["groups"]), time.time() + left) if record \
            else _token(headers)
    else:
        found = _header_person(headers)
    return found or Viewer("local" if _is_local(headers, peer) else "nobody", "", (), None)


def _copies(headers, name):
    get_all = getattr(headers, "get_all", None)
    return (get_all(name) or []) if get_all else [headers[name]] if name in headers else []


def _forwarded(headers):
    return any(k.lower().startswith("x-forwarded-") or k.lower() in ("forwarded", "x-real-ip", "via") for k in headers.keys())


def caller(headers, peer=None):
    """The Viewer behind a request while a rules file is in force. In doubt it is nobody."""
    nobody = Viewer("nobody", "", (), None)
    secret_header = (os.getenv("BROKER_ACTIONS_PROXY_HEADER") or "X-Broker-Proxy-Secret").strip()
    secrets_sent = _copies(headers, secret_header)
    if len(secrets_sent) > 1 or duplicated(headers) or secrets_sent and not _proxy_ok(headers):
        return nobody
    if mode() == "oidc":
        record, left = oidc.session(headers)
        if record:
            return Viewer("person", record["user"], tuple(record["groups"]), time.time() + left)
    else:
        person = _header_person(headers)
        if person:                              # without the secret: a proxy that forgot it, or somebody pretending
            return person if secrets_sent else nobody
        for var in ("BROKER_STREAM_USER_HEADER", "BROKER_STREAM_GROUPS_HEADER"):
            if _copies(headers, _identity_header(var)):     # an empty one also comes from a proxy
                return nobody
    if _copies(headers, "Authorization"):
        try:
            return _token(headers) or nobody
        except ValueError as e:                 # a bad BROKER_READ_TOKENS alone doesn't stop the header mode
            log.error("%s: no token is accepted", e)
            return nobody
    if secrets_sent or _forwarded(headers) or not _is_local(headers, peer):
        return nobody
    return Viewer("local", "", (), None)


def signed_in(headers):
    return who(headers).kind == "person"


def authorized(headers, group_var="BROKER_STREAM_GROUP"):
    """(allowed, username). Fail-closed on a missing group config, a missing username, or no exact match.
    `group_var` names the env var holding the allowed group (actions.py passes BROKER_ACTIONS_GROUP)."""
    viewer = who(headers)
    user = viewer.name if viewer.kind == "person" else ""
    group = (os.getenv(group_var) or "").strip()
    unset = [] if group else [group_var]
    if mode() == "headers":
        unset += [v for v in ("BROKER_STREAM_USER_HEADER", "BROKER_STREAM_GROUPS_HEADER") if not _identity_header(v)]
    if unset:
        if group_var not in _warned_no_group:
            _warned_no_group.add(group_var)
            log.error("%s unset -> every request that needs %s 403s (fail-closed)", " / ".join(unset), group_var)
        return False, user
    return viewer.kind == "person" and group in viewer.groups, user


def refusal(headers):
    """Why the source of this request's identity is not good enough for an action, or "". In header mode the proxy
    has to prove itself with its secret; in oidc mode the session is the proof."""
    if mode() == "oidc":
        return "" if signed_in(headers) else "no-session"
    if duplicated(headers):
        return "duplicate-header"
    return "" if _proxy_ok(headers) else "proxy-secret"


def still_valid(headers):
    """Whether a long response to this request may go on. In header mode the proxy checks again at the reconnect."""
    return mode() == "headers" or signed_in(headers)


def time_left(headers):
    """Seconds until the session behind this request ends; infinite in header mode."""
    return math.inf if mode() == "headers" else oidc.session(headers)[1]

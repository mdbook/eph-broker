"""bus.py: the fleetctl message bus seam. A `Bus` sends DMs to fleet agents and receives DMs sent to the
control-plane bot, each one tagged with the sender's REGISTRY NAME.

Identity comes only from the bus's authenticated sender address, mapped through `SenderMap`: a configurable
address pattern (FLEETCTL_BUS_ADDRESS_PATTERN, default `{name}-bot@`, the address shape Zulip gives a bot), a
required bus domain (FLEETCTL_BUS_DOMAIN) and the set of names the registry knows. A name written in a message
body is never read as identity; the body is opaque text handed through. Anything that does not map cleanly
(wrong domain, wrong shape, a name the registry does not know) is refused, never guessed.

Off by default: FLEETCTL_BUS unset means from_env() returns None and nothing listens or sends. An unknown
FLEETCTL_BUS value, a bad pattern or an unset domain also returns None and logs at error (fail closed).

Implementations: "zulip" (fleetctl/zulip_bus.py). A new bus is a `Bus` subclass registered in _IMPLS.
"""
import abc, collections, logging, os, re

log = logging.getLogger("eph-broker.fleetctl.bus")

DEFAULT_ADDRESS_PATTERN = "{name}-bot@"
# Registry and bus names: lowercase letters, digits, '.', '_' and '-', starting with a letter or digit.
NAME_RE = r"[a-z0-9][a-z0-9._-]*"

# One received DM. sender = the registry name derived from the authenticated address (never from text);
# address = that authenticated address; text = the body, untrusted; msg_id = the bus's message id (a string).
# sender is None only for a bot that is known but nobody's right now. Then refusal says why, and nothing may be done for it.
BusMessage = collections.namedtuple("BusMessage", "sender address text msg_id refusal", defaults=("",))


class SenderMap:
    """Registry name <-> bus address, both directions, from one pattern.

    `pattern` is the address local part with a `{name}` placeholder, ending in '@' (`{name}-bot@`). `domain` is
    the bus's own domain; an address on any other domain is refused. `known_names` is a callable returning
    {bus name: registry name} (fleetctl.registry.bus_names), or plain names for agents whose bus name is their registry
    name. It is re-read on every lookup, so a registry change applies without a restart. Every request word gets its
    sender from name_for(), so this is the only place where a borrowed bus name turns into a row's name.

    `refusals`, when given, is a callable returning {bus name: why} for bots that are known but nobody's right now
    (fleetctl.registry.lease_refusals). They are refused like any other, but may be told so."""

    def __init__(self, known_names, domain, pattern=DEFAULT_ADDRESS_PATTERN, refusals=None):
        pattern = str(pattern or "").strip().lower()
        if pattern.count("{name}") != 1 or not pattern.endswith("@") or pattern.count("@") != 1:
            raise ValueError("address pattern must hold one {name} and end in a single '@', got %r" % pattern)
        domain = str(domain or "").strip().lower().lstrip("@")
        if not domain or "@" in domain:
            raise ValueError("bus domain is required (FLEETCTL_BUS_DOMAIN)")
        self.pattern, self.domain, self._known = pattern, domain, known_names
        self._refusals = refusals or dict
        pre, post = pattern.split("{name}")
        self._re = re.compile("^" + re.escape(pre) + "(?P<name>" + NAME_RE + ")" + re.escape(post)
                              + re.escape(domain) + "$")

    def _names(self):
        """{bus name: registry name}, bus names in lower case."""
        try:
            known = self._known() or ()
            if isinstance(known, dict):
                return {str(bus_name).strip().lower(): name for bus_name, name in known.items()}
            return {n: n for n in (str(n).strip().lower() for n in known)}
        except Exception as e:                          # a registry read is I/O: refuse everyone, keep running
            log.warning("fleetctl bus: registry names unavailable (%s): every sender refused", e)
            return {}

    def name_for(self, address):
        """The registry name for an authenticated sender address, or None (refused)."""
        m = self._re.fullmatch(str(address or "").strip().lower())
        return self._names().get(m.group("name")) if m else None

    def refusal_for(self, address):
        """Why the known bot behind an address that name_for() refused is nobody, or "" for a stranger."""
        m = self._re.fullmatch(str(address or "").strip().lower())
        try:
            return self._refusals().get(m.group("name"), "") if m else ""
        except Exception as e:                          # as in _names(): I/O
            log.warning("fleetctl bus: the refusals are unavailable: %s", e)
            return ""

    def address_for(self, name):
        """The bus address for a registry name, or None (malformed or not in the registry)."""
        name = str(name or "").strip().lower()
        bus_name = next((b for b, known in self._names().items() if known.strip().lower() == name), "")
        if not re.fullmatch(NAME_RE, bus_name):
            return None
        return self.pattern.replace("{name}", bus_name) + self.domain


class Bus(abc.ABC):
    """The control plane's view of a message bus. Implementations own transport, dedup and freshness; callers
    only ever see registry names."""

    @abc.abstractmethod
    def send_dm(self, name, text):
        """DM `text` to the agent registered as `name`. True on apparent delivery, False on refusal or failure
        (logged, never raised)."""

    def answer(self, msg, text):
        """DM `text` to the sender of a received BusMessage that has a refusal and so no registry name. True and False as
        for send_dm(). Optional: a bus that never delivers such a message can keep this default."""
        return False

    @abc.abstractmethod
    def start(self, on_message):
        """Begin receiving DMs to the control-plane bot. Each admitted DM calls on_message(BusMessage)."""

    @abc.abstractmethod
    def stop(self):
        """Stop receiving. Safe to call more than once."""

    def is_self(self, address):
        """Whether `address` is the control-plane bot's own, which must never be answered. Optional: a bus that never
        delivers its own messages can keep this default."""
        return False

    # Optional: when did an agent last get a DM? The supervise loop's stall check asks (fleetctl/supervise.py).
    def watch_inboxes(self, inboxes):
        """Watch exactly these agents' own inboxes from now on: {registry name: source}. A source is the path of the
        agent's bot env file, a list (the argv to run as the listener, the row's `inbox_cmd`) or None. Called again with
        the current set on every sweep; an agent left out is no longer watched, {} watches nobody. Only arrival times
        may be kept, never a sender or text. The default watches nobody."""

    def waiting_dm(self, name, since):
        """When the oldest DM to `name`, from anyone but itself, that arrived after `since` arrived (both epoch
        seconds). 0.0 when there is none, None when the bus cannot tell. `since` never goes back for a name, so
        older arrivals may be forgotten. The default cannot tell."""
        return None


def _zulip_from_env(sender_map, **kw):
    from fleetctl import zulip_bus           # lazy: only a deployment that picks zulip loads its transport
    return zulip_bus.ZulipBus.from_env(sender_map, **kw)


_IMPLS = {"zulip": _zulip_from_env}


def from_env(known_names, refusals=None, **kw):
    """The configured Bus, or None when FLEETCTL_BUS is unset (the default) or the config is invalid.
    `known_names` is a callable returning the registry's agent names, `refusals` as in SenderMap. Extra keyword arguments go to the
    implementation (for example popen/state_dir for zulip)."""
    kind = os.getenv("FLEETCTL_BUS", "").strip().lower()
    if not kind:
        return None
    impl = _IMPLS.get(kind)
    if impl is None:
        log.error("fleetctl bus: FLEETCTL_BUS=%r is not one of %s, bus disabled", kind, sorted(_IMPLS))
        return None
    try:
        smap = SenderMap(known_names, os.getenv("FLEETCTL_BUS_DOMAIN", ""),
                         os.getenv("FLEETCTL_BUS_ADDRESS_PATTERN", DEFAULT_ADDRESS_PATTERN), refusals)
        return impl(smap, **kw)
    except ValueError as e:
        log.error("fleetctl bus: %s, bus disabled", e)
        return None

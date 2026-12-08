"""zulip_bus.py: the Zulip `Bus`. Sends and receives DMs as the control-plane bot, reusing the broker's existing
Zulip plumbing: the zulip_wake listener child (`zulip-mcp.py --channel`, MCP stdio) for receiving and the zbus
CLI (`zbus dm <address> --stdin`, the same argv notify builds) for sending. The send runs zbus itself, never
through notify.dm, so the broker's NOTIFY_BACKEND (webhook or email escalations) cannot reroute a bus DM.

Value-free like zulip_wake: the broker only hands the bot-env PATH (FLEETCTL_BUS_BOT_ENV) to the child and to
zbus as ZBUS_ENV and never opens it. FLEETCTL_BUS_BOT_ENV unset -> from_env() refuses (ValueError, so
bus.from_env() logs and returns None).

GUARDS on every received event, in order, each fail-closed:
  1. 1:1 DM only (kind == "dm" and no `recipients`; streams and group DMs are dropped).
  2. Sender identity from the listener's authenticated `sender` address only, through SenderMap. Not a known
     registry name -> dropped. The message body is never parsed for a name.
  3. msg_id dedup (DEDUP_TTL_S) and max age (FLEETCTL_BUS_MAX_AGE_S, default 300; unparseable age = stale;
     a NaN, infinite or negative setting is logged and the default is used).
Then on_message(BusMessage). A raising callback is logged and the listener keeps running.

The transport is injectable (`transport=`): anything with listen(on_event), send(address, text) and stop().
Tests use a fake one; the default is ZbusTransport.
"""
import logging, math, os, subprocess, threading, time

import notify
import zulip_wake
from fleetctl.bus import Bus, BusMessage

log = logging.getLogger("eph-broker.fleetctl.zulip_bus")

DEDUP_TTL_S = 3600
DEFAULT_MAX_AGE_S = 300.0
SEND_TIMEOUT_S = 30


def _max_age_s():
    raw = os.getenv("FLEETCTL_BUS_MAX_AGE_S", "")
    if not raw.strip():
        return DEFAULT_MAX_AGE_S
    try:
        v = float(raw)
    except ValueError:
        v = None
    # NaN compares False against every age, so it would let any message in; inf and negatives are nonsense too
    if v is None or not math.isfinite(v) or v < 0:
        log.error("fleetctl bus: FLEETCTL_BUS_MAX_AGE_S=%r is not a finite number >= 0, using %d",
                  raw, DEFAULT_MAX_AGE_S)
        return DEFAULT_MAX_AGE_S
    return v


class ZbusTransport:
    """The real transport: one zulip_wake listener child as the control-plane bot, and a direct zbus exec for
    sends (ZBUS_ENV = bot_env). `run` is injectable for tests and has subprocess.run's signature."""

    def __init__(self, bot_env, popen=subprocess.Popen, state_dir=None, run=subprocess.run, zbus=None):
        self.bot_env, self.popen, self.state_dir, self.run = bot_env, popen, state_dir, run
        self.zbus = notify.ZBUS if zbus is None else zbus       # the zbus binary (NOTIFY_ZBUS in site.conf)
        self.handle = zulip_wake.bot_handle(bot_env) or "fleetctl"
        self._listener = None

    def listen(self, on_event):
        if self._listener is not None:
            return
        self._listener = zulip_wake._Listener(self.handle, self.bot_env, "wake", lambda _bot, params: on_event(params),
                                            self.popen, self.state_dir)
        self._listener.start()

    def send(self, address, text):
        """`zbus dm <address> --stdin` as the control-plane bot. True on exit 0, False on any failure (logged).
        Deliberately not notify.dm: that follows NOTIFY_BACKEND, and a bus DM must stay on the bus."""
        try:
            out = self.run(notify.build_argv(self.zbus, address), input=text, env=notify.build_env(self.bot_env),
                           capture_output=True, text=True, timeout=SEND_TIMEOUT_S)
        except (OSError, subprocess.SubprocessError) as e:
            log.warning("fleetctl bus: zbus dm %s exec failed: %s", address, e)
            return False
        if out.returncode != 0:
            log.warning("fleetctl bus: zbus dm %s exit=%d stderr=%s",
                        address, out.returncode, (out.stderr or "").strip()[:500])
            return False
        return True

    def stop(self):
        li, self._listener = self._listener, None
        if li is not None:
            li.stop()


class ZulipBus(Bus):
    def __init__(self, sender_map, transport, clock=time.time):
        self.sender_map, self.transport, self.clock = sender_map, transport, clock
        self._on_message = None
        self._seen = {}                                 # msg_id -> first-seen ts
        self._lock = threading.Lock()
        self._ctr_lock = threading.Lock()               # not self._lock: _drop runs inside the dedup lock
        self.counters = {"events": 0, "not_1to1": 0, "unknown_sender": 0, "dup": 0, "stale": 0,
                         "delivered": 0, "callback_failed": 0, "not_started": 0}

    @classmethod
    def from_env(cls, sender_map, popen=subprocess.Popen, state_dir=None, transport=None, clock=time.time):
        if transport is None:
            bot_env = os.getenv("FLEETCTL_BUS_BOT_ENV", "").strip()
            if not bot_env:
                raise ValueError("FLEETCTL_BUS_BOT_ENV is required for the zulip bus")
            transport = ZbusTransport(bot_env, popen=popen, state_dir=state_dir)
        return cls(sender_map, transport, clock=clock)

    # ---- Bus ----
    def send_dm(self, name, text):
        address = self.sender_map.address_for(name)
        if address is None:
            log.warning("fleetctl bus: send REFUSED to %r (not a registry name)", name)
            return False
        try:
            return bool(self.transport.send(address, text))
        except Exception as e:
            log.warning("fleetctl bus: send to %s failed: %s", name, e)
            return False

    def start(self, on_message):
        self._on_message = on_message
        self.transport.listen(self.handle)

    def stop(self):
        self.transport.stop()

    # ---- receive guards (order matters, see module docstring) ----
    def handle(self, params):
        """One listener event -> "delivered" or the drop reason. Exposed for tests and for a caller that drives
        its own transport."""
        self._count("events")
        meta = (params or {}).get("meta") or {}
        address, mid = str(meta.get("sender") or ""), str(meta.get("msg_id") or "")
        if meta.get("kind") != "dm" or meta.get("recipients"):
            return self._drop("not_1to1", address, mid)
        name = self.sender_map.name_for(address)
        if name is None:
            return self._drop("unknown_sender", address, mid)
        now = self.clock()
        with self._lock:
            self._seen = {m: t for m, t in self._seen.items() if now - t < DEDUP_TTL_S}
            if not mid or mid in self._seen:
                return self._drop("dup", address, mid)
            self._seen[mid] = now
        age = zulip_wake.parse_age(meta.get("age"))
        if age is None or age > _max_age_s():
            return self._drop("stale", address, mid)
        cb = self._on_message
        if cb is None:
            return self._drop("not_started", address, mid)
        try:
            cb(BusMessage(name, address, str(params.get("content") or ""), mid))
        except Exception as e:
            log.warning("fleetctl bus: on_message failed sender=%s msg=%s: %s", name, mid, e)
            return self._drop("callback_failed", address, mid)
        self._count("delivered")
        return "delivered"

    def _count(self, k):
        with self._ctr_lock:
            self.counters[k] += 1

    def _drop(self, why, address, mid):
        self._count(why)
        log.info("fleetctl bus: DROP %s sender=%s msg=%s", why, address or "-", mid or "-")
        return why

    def health(self):
        with self._ctr_lock:
            return dict(self.counters)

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
     registry name -> dropped. The message body is never parsed for a name. A bot the SenderMap has a refusal for goes
     on without a name, so that its owner can be told (BusMessage.refusal).
  3. msg_id dedup (DEDUP_TTL_S) and max age (FLEETCTL_BUS_MAX_AGE_S, default 300; unparseable age = stale;
     a NaN, infinite or negative setting is logged and the default is used).
Then on_message(BusMessage). A raising callback is logged and the listener keeps running.

INBOX WATCH (watch_inboxes / waiting_dm, for the supervise loop's stall check): one more listener child per watched
agent, as that agent's own bot, next to the one the agent runs itself. It only notes when a 1:1 DM from someone
else arrived; sender, text and message id are dropped at once. The agent's bot env PATH goes to the child as ZBUS_ENV
and the broker never opens the file. No path, an unreadable file or a child that is not running: "cannot tell".
An agent given as an argv (its row's `inbox_cmd`) runs that instead, usually a sudo wrapper into the agent's own
account, which sets ZBUS_ENV itself: the broker neither has nor passes a path.

The transport is injectable (`transport=`): anything with listen(on_event), send(address, text) and stop(), plus
watch(bot_env, on_event) and watch_cmd(name, argv, on_event) for the inbox watch. Tests use a fake one; the default
is ZbusTransport.
"""
import collections, logging, math, os, subprocess, threading, time

import notify
import zulip_wake
from adapters.cc import scrub_worker_env
from fleetctl.bus import Bus, BusMessage

log = logging.getLogger("eph-broker.fleetctl.zulip_bus")

DEDUP_TTL_S = 3600
DEFAULT_MAX_AGE_S = 300.0
SEND_TIMEOUT_S = 30
MAX_ARRIVALS = 1000         # arrival times kept per watched inbox; the oldest go first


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


class _CommandListener(zulip_wake._Listener):
    """The shared listener with a row's own command as its child: same protocol, restart and backoff. The child may
    belong to another account (sudo), so a signal can be refused; the end of its input is what tells it to exit."""

    def __init__(self, name, argv, on_event, popen):
        super().__init__("inbox-" + name, None, "autoreply", on_event, popen, None)
        self.command = list(argv)

    def argv(self):
        return list(self.command)

    def env(self):
        # No bot env path and none of the site's extra names: the command sets what its listener needs.
        return scrub_worker_env(os.environ, passthrough=())

    def _spawn(self):
        # From "/", like the account launcher: Popen would chdir as this account, before sudo.
        return self.popen(self.argv(), env=self.env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True, bufsize=1, cwd="/")

    @staticmethod
    def _hang_up(p):
        for step in (p.stdin.close, p.terminate):
            try:
                step()
            except Exception:                           # already gone, or not ours to signal
                pass

    def stop(self):
        """Never waits for the child: the supervise sweep calls this."""
        self.stop_evt.set()
        p = self.proc
        if p is not None:
            self._hang_up(p)

    def _end(self, p):
        self.proc = None                                # nobody reads it any more, so it does not count as running
        self._hang_up(p)
        try:
            p.wait(timeout=10)
            return
        except subprocess.TimeoutExpired:
            log.warning("fleetctl bus: %s child pid=%s stays alive after its input was closed", self.bot, p.pid)
        while p.poll() is None and not self.stop_evt.wait(5):
            pass                                        # no second child next to one that cannot be ended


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

    def watch(self, bot_env, on_event):
        """A started listener as the bot of `bot_env`. Its own label keeps its debug log apart from the agent's, and
        the slower auto-reply poll is enough: arrival times are corrected by the message's age."""
        li = zulip_wake._Listener("inbox-" + (zulip_wake.bot_handle(bot_env) or "agent"), bot_env, "autoreply",
                                  lambda _bot, params: on_event(params), self.popen, self.state_dir)
        li.start()
        return li

    def watch_cmd(self, name, argv, on_event):
        """A started listener whose child is `argv`, for the agent registered as `name`."""
        li = _CommandListener(name, argv, lambda _bot, params: on_event(params), self.popen)
        li.start()
        return li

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


class _Inbox:
    """One watched agent: its source (bot env path, or the argv to run), its listener, and when DMs reached it.
    Nothing else about a DM is kept."""

    def __init__(self, source):
        self.source, self.listener = source, None
        self.handle = zulip_wake.bot_handle(source) if isinstance(source, str) else ""
        self.arrivals = collections.deque(maxlen=MAX_ARRIVALS)

    def up(self):
        proc = getattr(self.listener, "proc", None)
        return proc is not None and proc.poll() is None


class ZulipBus(Bus):
    def __init__(self, sender_map, transport, clock=time.time):
        self.sender_map, self.transport, self.clock = sender_map, transport, clock
        self._inboxes = {}                              # name -> _Inbox
        self._unwatched = set()                         # names already logged as having no usable bot env
        self._inbox_lock = threading.Lock()             # guards every _Inbox.arrivals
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
        return self._send(name, address, text)

    def answer(self, msg, text):
        return self._send(msg.address, msg.address, text)

    def _send(self, who, address, text):
        try:
            return bool(self.transport.send(address, text))
        except Exception as e:
            log.warning("fleetctl bus: send to %s failed: %s", who, e)
            return False

    def is_self(self, address):
        """The listener skips the bot's own messages already. This is the second check, by the bot's handle."""
        handle = getattr(self.transport, "handle", "")
        return bool(handle) and str(address or "").strip().lower().split("@")[0] == handle.lower()

    def start(self, on_message):
        self._on_message = on_message
        self.transport.listen(self.handle)

    def stop(self):
        self.watch_inboxes({})
        self.transport.stop()

    # ---- inbox watch (see module docstring) ----
    def watch_inboxes(self, inboxes):
        usable = {}
        for name, source in inboxes.items():
            # os.access asks about the file without opening it. The child would source a bad path and run on
            # without an identity, which looks like an inbox nobody writes to.
            if (isinstance(source, list) and source) or (
                    isinstance(source, str) and os.path.isabs(source) and os.path.isfile(source)
                    and os.access(source, os.R_OK)):
                usable[name] = source
                self._unwatched.discard(name)
            elif name not in self._unwatched:
                self._unwatched.add(name)
                log.warning("fleetctl bus: %s has no inbox_cmd and no readable bot_env, its waiting messages are "
                            "unknown", name)
        self._unwatched &= set(inboxes)
        for name in list(self._inboxes):
            if usable.get(name) != self._inboxes[name].source:
                self._inboxes.pop(name).listener.stop()
        for name, source in usable.items():
            if name not in self._inboxes:
                box = _Inbox(source)

                def on_event(params, name=name, box=box):
                    self._arrived(name, box, params)
                box.listener = (self.transport.watch_cmd(name, source, on_event) if isinstance(source, list)
                                else self.transport.watch(source, on_event))
                self._inboxes[name] = box

    def _arrived(self, name, box, params):
        meta = (params or {}).get("meta") or {}
        address = str(meta.get("sender") or "").strip().lower()
        if meta.get("kind") != "dm" or meta.get("recipients") or not address:
            return
        if self.sender_map.name_for(address) == name or address.split("@")[0] == box.handle:
            return                                      # the agent's own message
        age = zulip_wake.parse_age(meta.get("age"))
        if age is None or age > _max_age_s():
            return
        # When it was sent, not when this child polled it: the agent may have answered in between, and that answer
        # must not look older than the message. `age` is cut to whole seconds or minutes, so round it up.
        arrived = self.clock() - age - (60 if age >= 60 else 1)
        with self._inbox_lock:
            box.arrivals.append(arrived)

    def waiting_dm(self, name, since):
        box = self._inboxes.get(name)
        if box is None or not box.up():
            return None
        with self._inbox_lock:
            newer = [t for t in box.arrivals if t > since]
            box.arrivals.clear()
            box.arrivals.extend(newer)
        return min(newer, default=0.0)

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
        refusal = self.sender_map.refusal_for(address) if name is None else ""
        if name is None and not refusal:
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
            cb(BusMessage(name, address, str(params.get("content") or ""), mid, refusal))
        except Exception as e:
            log.warning("fleetctl bus: on_message failed sender=%s msg=%s: %s", name or address, mid, e)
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

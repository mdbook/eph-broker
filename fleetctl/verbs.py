"""fleetctl/verbs.py: the request words. An agent asks the control plane for something by DMing it one fixed word over
the fleetctl bus; a `VerbRouter` maps each word to its handler.

- Only an exact word counts (case and surrounding spaces aside). Anything else, prose with a word in it included, is
  logged and ignored, and its text is not logged.
- A near miss, an ignored message that has a request word in it, is never acted on, but `near_miss` can tell its sender
  what to send instead. At most one such answer per sender every NEAR_MISS_S, so that two bots can't answer each other
  in a loop.
- The sender is the registry name the bus derived from the authenticated address (fleetctl.bus), never read from the
  text. A message without one is ignored. When the bus knows why that bot is nobody (BusMessage.refusal), an exact request
  word without an argument goes to `refused`, which can tell it.
- A handler never gets the message body: it is called with the sender's name. A word that takes one argument is
  registered with a fixed pattern; its handler also gets the argument, only when all of it matches the pattern. When the
  pattern has a group, the handler gets what the group matched and nothing else. `{sender}` in a pattern stands for the
  sender's own name.
- A word registered as `loose` may also be written the way agents like to quote it: in backticks, asterisks or quotes, and
  with a colon, a line break or the like before its argument. Words that act on an agent are not loose.
- A handler that raises is logged, and the bus listener keeps running.

The clear driver (fleetctl/clear.py) owns the router and starts it, so there are no request words unless FLEETCTL_CLEAR
is on. Another part registers its word when it starts and removes it when it stops, as the context watcher does.
"""
import collections
import logging
import re
import threading
import time

log = logging.getLogger("eph-broker.fleetctl.verbs")

_WORD = re.compile(r"[a-z][a-z0-9_-]*")
_LOOSE = re.compile(r"(?s)[\s`*\"']*([A-Za-z][A-Za-z0-9_-]*)[\s`*\"':,=<(-]*(.*)")      # the word, then its argument
_TOKEN = re.compile(r"[\w-]+")
_Verb = collections.namedtuple("_Verb", "handler pattern min_interval_s last loose usage")
NEAR_MISS_S = 600.0         # shortest time between two answers to one sender's near misses


def _for_sender(pattern, sender):
    return re.compile(pattern.replace("{sender}", re.escape(sender)))


class VerbRouter:
    """The table of request words. `run(fn)` runs one request (default: on the bus listener's own thread, so an owner
    with slow handlers passes one that starts a thread). `clock` drives the rate limits. `near_miss(msg, answer)`, when
    given, is run for a near miss with the BusMessage and the text to send back; it decides whether the sender gets it.
    `refused(msg)`, when given, is run for a request from a bot that the bus refused with a reason."""

    def __init__(self, run=None, clock=time.monotonic, near_miss=None, refused=None):
        self.run = run or (lambda fn: fn())
        self.clock = clock
        self.near_miss = near_miss
        self.refused = refused
        self._lock = threading.Lock()
        self._verbs = {}
        self._answered = {}         # sender -> clock() of the last answer to a near miss

    def take_over(self, old):
        """Replace the router of a stopped driver: a reload must not allow another answer to a near miss early."""
        self._answered = old._answered

    def register(self, word, handler, pattern=None, min_interval_s=0, loose=False, usage=None):
        """Call handler(sender) for a DM that is exactly `word`. With `pattern` (a regex) the word takes one argument,
        `word argument`, and handler(sender, argument) is called when the whole argument matches; a pattern with a group
        passes on only the first group, and `{sender}` in it matches the sender's name. With `min_interval_s` one agent's
        requests that come sooner than that after its last accepted one are ignored. `loose`: see the module's text.
        `usage` is the form to show after a near miss (default: the word, and ARGUMENT when it takes one)."""
        if not _WORD.fullmatch(word):
            raise ValueError("fleetctl verbs: %r is not a request word" % word)
        if pattern is not None:
            _for_sender(pattern, "x")                    # a bad one fails here, not on the first message
        usage = usage or (word if pattern is None else word + " ARGUMENT")
        verb = _Verb(handler, pattern, float(min_interval_s), {}, loose, usage)
        with self._lock:
            if word in self._verbs:
                raise ValueError("fleetctl verbs: %r is registered twice" % word)
            self._verbs[word] = verb

    def unregister(self, word):
        """Remove a word. Safe when it is not registered."""
        with self._lock:
            self._verbs.pop(word, None)

    def on_message(self, msg):
        """A BusMessage from the bus listener."""
        sender = msg.sender
        text = str(msg.text or "").strip()
        if not sender:
            with self._lock:
                asked = text.lower() in self._verbs
            if asked and msg.refusal and self.refused is not None:
                log.warning("fleetctl verbs: refused %s from %s: %s", text.lower(), msg.address, msg.refusal)
                self.run(lambda: self._call(text.lower(), self.refused, (msg,)))
            else:
                log.warning("fleetctl verbs: ignored a DM without a known sender")
            return
        word, _, arg = text.partition(" ")
        word, arg = word.lower(), arg.strip()
        loose = _LOOSE.fullmatch(text)
        with self._lock:
            loose_verb = self._verbs.get(loose.group(1).lower()) if loose else None
            if loose_verb is not None and loose_verb.loose:
                word, arg = loose.group(1).lower(), loose.group(2)
            verb = self._verbs.get(word)
            match = verb and verb.pattern is not None and _for_sender(verb.pattern, sender).fullmatch(arg)
            if verb is None or (arg if verb.pattern is None else not match):
                known, wait, answer = False, 0, self._near_miss_answer(text, sender)
            else:
                known, wait, answer = True, self._wait(verb, sender), None
        if not known:
            log.info("fleetctl verbs: ignored a DM from %s that is not a request word", sender)
            if answer:
                self.run(lambda: self._call("a near miss", self.near_miss, (msg, answer)))
            return
        if wait > 0:
            log.info("fleetctl verbs: ignored %s from %s, asked again too soon (%.0fs left)", word, sender, wait)
            return
        if match and match.re.groups:
            arg = match.group(1)
        args = (sender,) if verb.pattern is None else (sender, arg)
        self.run(lambda: self._call(word, verb.handler, args))

    def _near_miss_answer(self, text, sender):
        """What to tell `sender` about an ignored message, which then counts as its last answer. None when there is no
        request word in it or the sender had an answer less than NEAR_MISS_S ago. Quotes no other part of the text."""
        if self.near_miss is None:
            return None
        # Whole words only, so not `clear-requests`. The strip is for Markdown, as in `_clear-request_`.
        tokens = (token.strip("_-") for token in _TOKEN.findall(text.lower()))
        word = next((token for token in tokens if token in self._verbs), None)
        now, last = self.clock(), self._answered.get(sender)
        if word is None or (last is not None and now - last < NEAR_MISS_S):
            return None
        self._answered[sender] = now
        verb = self._verbs[word]
        if verb.pattern is None:
            return "Nothing done: your message has more than the request word. Send only: " + verb.usage
        return "Nothing done: the argument of %s was not understood. Send only: %s" % (word, verb.usage)

    def _wait(self, verb, sender):
        """Seconds until `sender` may use the verb again, 0 when it may now (which then counts as its last use)."""
        if verb.min_interval_s <= 0:
            return 0
        now = self.clock()
        last = verb.last.get(sender)
        if last is not None and now - last < verb.min_interval_s:
            return verb.min_interval_s - (now - last)
        verb.last[sender] = now
        return 0

    @staticmethod
    def _call(word, handler, args):
        try:
            handler(*args)
        except Exception:                           # a handler's bug must not reach the bus listener
            log.exception("fleetctl verbs: %s from %s failed", word, getattr(args[0], "sender", args[0]))

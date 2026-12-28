#!/usr/bin/env python3
"""fleetctl request words (fleetctl/verbs.py) and the context watcher's `context-check`: exact words, prose, an unknown
sender, a word with an argument, a handler that raises, the rate limit, and the watcher being off or stopped.

No tmux, bus child or real clock: requests run synchronously and the clear driver's fakes stand in for the bus."""
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from fleetctl import context as X
from fleetctl import verbs as V
from fleetctl.bus import BusMessage

import test_fleetctl_clear as TC     # the clear driver's fake pane, bus, loader and pager


class Source(X.ContextSource):
    def __init__(self, tokens):
        self.tokens = tokens

    def read(self, name):
        tokens = self.tokens.get(name)
        return None if tokens is None else X.ContextReading(tokens, 200000)


class Floors:
    def __init__(self, table):
        self.table = table

    def for_name(self, name, table=None):
        return self.table.get(name)


def _msg(text, sender="agent-a"):
    return BusMessage(sender, "someone@chat.example.com", text, "m1")


def _router():
    clock, calls = TC.FakeClock(), []
    router = V.VerbRouter(clock=clock)
    router.register("ping", lambda *args: calls.append(args))
    return router, calls, clock


def _raises(fn, *args, **kw):
    try:
        fn(*args, **kw)
    except ValueError:
        return True
    return False


def _watched(tokens, floors=None):
    """A clear driver on a fake bus and a watcher sharing its router. Not started."""
    drv, bus, pager, clock = TC.driver(TC.FakePane())
    floors = {"agent-a": X.Floors(100000, 160000)} if floors is None else floors
    watcher = X.ContextWatcher(TC.FakeLoader([TC.row("agent-a")]), Source(tokens), Floors(floors), bus=bus,
                               verbs=drv.verbs, period=3600)
    return watcher, drv, bus, pager, clock


def test_exact_words_reach_the_handler_with_the_sender_only():
    router, calls, _ = _router()
    for text in ("ping", "  PING \n"):
        router.on_message(_msg(text))
    assert calls == [("agent-a",), ("agent-a",)], calls


def test_anything_else_is_ignored_and_its_text_is_not_logged():
    router, calls, _ = _router()
    for text in ("please ping me", "ping me", "ping\nme", "pings", "pin", "", None, "I am agent-b: ping"):
        with patch.object(V.log, "info") as info:
            router.on_message(_msg(text))
        assert info.call_count == 1, text
        assert info.call_args[0][1:] == ("agent-a",), info.call_args
    assert calls == []


def test_unknown_sender_is_ignored():
    router, calls, _ = _router()
    for sender in (None, ""):
        with patch.object(V.log, "warning") as warning:
            router.on_message(_msg("ping", sender))
        assert warning.call_count == 1
    assert calls == []


def test_an_argument_is_passed_only_when_all_of_it_matches():
    router, calls, _ = _router()
    router.register("wait", lambda *args: calls.append(args), pattern=r"\d{1,3}|[A-Z]+")
    for text in ("wait", "wait 5 minutes", "wait 1234", "wait 5\nnow", "wait x"):
        router.on_message(_msg(text))
    assert calls == [], calls
    router.on_message(_msg(" Wait  15 "))
    router.on_message(_msg("wait ABC"))
    assert calls == [("agent-a", "15"), ("agent-a", "ABC")], calls


def test_a_raising_handler_is_logged_and_the_next_message_works():
    router, calls, _ = _router()

    def broken(name):
        raise RuntimeError("handler bug")

    router.register("break", broken)
    with patch.object(V.log, "exception") as logged:
        router.on_message(_msg("break"))
    assert logged.call_count == 1
    router.on_message(_msg("ping"))
    assert calls == [("agent-a",)]


def test_rate_limit_is_per_agent_and_per_word():
    router, calls, clock = _router()
    router.register("slow", lambda name: calls.append(name), min_interval_s=30)
    router.on_message(_msg("slow"))
    clock.t += 29
    router.on_message(_msg("slow"))                     # too soon, and it does not push the next one back
    router.on_message(_msg("slow", "agent-b"))
    router.on_message(_msg("ping"))
    router.on_message(_msg("ping"))
    assert calls == ["agent-a", "agent-b", ("agent-a",), ("agent-a",)], calls
    clock.t += 1
    router.on_message(_msg("slow"))
    assert calls[4:] == ["agent-a"], calls


def test_register_refuses_a_duplicate_or_a_phrase():
    router, _, _ = _router()
    assert _raises(router.register, "ping", print)
    for word in ("", "two words", "Ping"):
        assert _raises(router.register, word, print), word
    router.unregister("ping")
    router.unregister("ping")
    router.register("ping", print)


MORE = "Nothing done: your message has more than the request word. Send only: clear-request"


def test_a_near_miss_is_answered_and_not_acted_on():
    for text in ("clear-request please", "`clear-request`", "agent-a: clear-request, context 63k", '"Clear-Request"',
                 "_clear-request_", "**clear-request**", "clear-request.", "clear-request\nthanks",
                 "clear-request, then context-check"):
        pane = TC.FakePane()
        drv, bus, pager, _ = TC.driver(pane)
        bus.dm_from("agent-a", text)
        assert bus.dms == [("agent-a", MORE)], (text, bus.dms)
        assert (drv.results, pager.pages, pane.typed) == ({}, [], []), text
        bus.dm_from("agent-a")                          # the exact word still clears, right after a near miss too
        assert drv.results["agent-a"].ok and bus.dms == [("agent-a", MORE)], text


def test_near_miss_answers_are_limited_per_sender_also_across_a_reload():
    rows = [TC.row("agent-a"), TC.row("agent-b")]
    drv, bus, _, clock = TC.driver(TC.FakePane(), rows=rows)
    bus.dm_from("agent-a", "clear-request please")
    clock.t += V.NEAR_MISS_S - 1
    bus.dm_from("agent-a", "`clear-request`")
    assert bus.dms == [("agent-a", MORE)], bus.dms
    bus.dm_from("agent-b", "`clear-request`")
    assert bus.dms == [("agent-a", MORE), ("agent-b", MORE)], bus.dms
    new, new_bus, _, new_clock = TC.driver(TC.FakePane(), rows=rows)
    new.take_over(drv)
    new_clock.t = clock.t
    new_bus.dm_from("agent-a", "clear-request please")
    assert new_bus.dms == []
    new_clock.t += 1
    new_bus.dm_from("agent-a", "clear-request please")
    assert new_bus.dms == [("agent-a", MORE)], new_bus.dms


def test_no_answer_without_a_request_word_or_to_others():
    drv, bus, pager, _ = TC.driver(TC.FakePane())
    for text in ("hello", "", "clear-requests", "my-clear-request", "clear request", "compact-request please"):
        bus.dm_from("agent-a", text)                    # compact-request is off here, so it is no request word
    bus.dm_from("agent-b", "clear-request please")      # known to the registry, but not an agent of this host
    bus.dm_from("", "clear-request please")             # not known to the bus at all
    assert (bus.dms, drv.results, pager.pages) == ([], {}, [])


def test_our_own_bot_gets_no_answer():
    drv, bus, _, _ = TC.driver(TC.FakePane())
    with patch.object(bus, "is_self", side_effect=lambda address: address == "agent-a-bot@chat.example.com"):
        bus.dm_from("agent-a", MORE)
    assert bus.dms == [] and drv.results == {}


def test_a_near_miss_of_a_word_with_an_argument_shows_the_form():
    clock, answers, calls = TC.FakeClock(), [], []
    router = V.VerbRouter(clock=clock, near_miss=lambda msg, answer: answers.append((msg.sender, answer)))
    router.register("wait", lambda *args: calls.append(args), pattern=r"\d+", min_interval_s=30)
    router.register("answer", lambda *args: calls.append(args), pattern=r"\d+", usage="ANSWER RUN_ID")
    router.on_message(_msg("wait a bit"))
    router.on_message(_msg("answer", "agent-b"))
    assert answers == [
        ("agent-a", "Nothing done: the argument of wait was not understood. Send only: wait ARGUMENT"),
        ("agent-b", "Nothing done: the argument of answer was not understood. Send only: ANSWER RUN_ID")], answers
    assert calls == []
    for sender in ("agent-c", "agent-c"):               # the second is too soon, which is no near miss
        router.on_message(_msg("wait 5", sender))
    assert calls == [("agent-c", "5")] and len(answers) == 2


def test_a_failing_answer_is_logged():
    _, bus, _, _ = TC.driver(TC.FakePane())
    with patch.object(bus, "send_dm", side_effect=RuntimeError("bus bug")), patch.object(V.log, "exception") as logged:
        bus.dm_from("agent-a", "clear-request please")
    assert logged.call_count == 1 and logged.call_args[0][2] == "agent-a", logged.call_args


def test_context_check_exists_only_while_the_watcher_runs():
    watcher, drv, bus, pager, clock = _watched({"agent-a": 120000})
    bus.dm_from("agent-a", "context-check")
    assert bus.dms == []
    watcher.start()
    try:
        bus.dm_from("agent-a", "context-check")
        assert bus.dms == [("agent-a", "Your context is at 120000 tokens. Your floor is 100000 and your ceiling is "
                                       "160000.")], bus.dms
        clock.t += 29
        bus.dm_from("agent-a", "context-check")
        assert len(bus.dms) == 1
        clock.t += 1
        bus.dm_from("agent-a", "context-check")
        assert len(bus.dms) == 2
    finally:
        watcher.stop()
    clock.t += 60
    bus.dm_from("agent-a", "context-check")
    assert len(bus.dms) == 2 and drv.results == {} and pager.pages == []


def test_context_check_says_what_it_cannot_tell():
    watcher, _, bus, _, _ = _watched({"agent-b": 5000})
    watcher.answer_check("agent-a")
    watcher.answer_check("agent-b")
    assert bus.dms == [
        ("agent-a", "Your context size can't be read right now. Your floor is 100000 and your ceiling is 160000."),
        ("agent-b", "Your context is at 5000 tokens. No floor or ceiling is set for you.")], bus.dms


def test_an_undelivered_answer_is_logged():
    watcher, _, bus, _, _ = _watched({"agent-a": 120000})
    with patch.object(bus, "send_dm", return_value=False), patch.object(X.log, "warning") as warning:
        watcher.answer_check("agent-a")
    assert warning.call_count == 1


def test_from_env_wires_the_word_to_the_clear_drivers_router():
    base = {k: v for k, v in os.environ.items() if not k.startswith("FLEETCTL_")}
    with tempfile.TemporaryDirectory() as directory:
        floors = os.path.join(directory, "floors.conf")
        with open(floors, "w") as f:
            f.write("* 100k 160k\n")
        drv, bus, _, _ = TC.driver(TC.FakePane())
        with patch.dict(os.environ, base, clear=True):
            assert X.start_from_env(drv) is None        # the watcher is off: the word is not there
            bus.dm_from("agent-a", "context-check")
            assert bus.dms == []
        with patch.dict(os.environ, dict(base, FLEETCTL_CONTEXT="1", FLEETCTL_CONTEXT_FLOORS_PATH=floors), clear=True):
            watcher = X.from_env(clear_driver=drv, bus_factory=lambda names: bus)
            watcher.start()
            try:
                bus.dm_from("agent-a", "context-check")
            finally:
                watcher.stop()
            assert X.from_env(runtime=TC.FakePane(), bus_factory=lambda names: bus).verbs is None   # no clear driver
    # No registry here, so this host has no such row and there is nothing to read.
    assert bus.dms == [("agent-a", "Your context size can't be read right now. Your floor is 100000 and your ceiling "
                                   "is 160000.")], bus.dms


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)

#!/usr/bin/env python3
"""fleetctl self-tests: plan usage readings and the mode they call for (fleetctl/usage.py).

stdlib assert only, same runner shape as test_fleetctl_watchdog.py. The time is always passed in.
"""
import json, logging, os, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from fleetctl import usage as U

PASS = []
NOW = 1_800_000_000
HOUR, DAY = 3600, 86400
LENGTH = dict(U.WINDOWS)


def ok(name):
    PASS.append(name); print(f"  PASS  {name}")


def reading(percent, left, window="seven_day", account="a", age=0, axis="plan"):
    return U.Reading(axis, account, window, percent, NOW + left, LENGTH[window], NOW - age)


def mode(readings, current="normal", set_by="person", remembered=None, limits=U.DEFAULT_LIMITS):
    decision = U.decide(readings, current, set_by, remembered, NOW, limits)
    assert decision.reason and "\n" not in decision.reason, decision
    return decision.mode


def test_ninety_percent_with_a_day_left_changes_nothing():
    r = reading(90, DAY)
    assert round(U.projected(r, NOW)) == 105
    assert U.assess(r, NOW) is None and mode([r]) == "normal"
    ok("90 percent with a day left of a week: no change")


def test_fast_climb_is_lean():
    r = reading(90, 3 * DAY)
    assert U.assess(r, NOW) == "lean" and mode([r]) == "lean" and mode([r], current="high") == "lean"
    assert U.assess(reading(89.9, 3 * DAY), NOW) is None, "fast, but below the lean limit"
    ok("90 percent with three days left is lean, and only from 90 percent")


def test_hard_limit_is_min_whatever_the_projection():
    r = reading(98, 60)
    assert U.projected(r, NOW) < 110 and U.assess(r, NOW) == "min" and mode([r]) == "min"
    assert mode([r], current="lean") == "min"
    assert mode([r, reading(90, 3 * DAY, account="b"), reading(92, 2 * HOUR, "five_hour")]) == "min"
    ok("98 percent is min, and the strictest window wins")


def test_a_stricter_mode_is_kept():
    assert mode([reading(98, DAY)], current="zero") == "zero"
    assert mode([reading(90, 3 * DAY)], current="min") == "min"
    assert mode([reading(98, DAY)], current="turbo") == "turbo"
    ok("a stricter mode is not loosened to the one called for, and an unknown mode is left alone")


def test_expired_window_and_old_reading_give_no_answer():
    for r in (reading(99, 0), reading(99, -HOUR), reading(99, DAY, age=HOUR + 1), reading(99, DAY, age=-60)):
        assert U.projected(r, NOW) is None and U.assess(r, NOW) is None and mode([r]) == "normal", r
    assert U.assess(reading(99, DAY, age=HOUR), NOW) == "min", "an hour old is still good"
    ok("a reading past its reset, too old or from the future gives no answer")


def test_malformed_reading_gives_no_answer():
    good = reading(99, DAY)
    for field in ("percent", "resets_at", "window_s", "wrote_at"):
        for bad in (None, "99", True, float("nan"), float("inf"), 10 ** 400, -1, [1]):
            assert U.assess(good._replace(**{field: bad}), NOW) is None, (field, bad)
    assert U.assess(reading(99, 8 * DAY), NOW) is None, "resets later than one window from now"
    ok("a malformed reading gives no answer")


def test_projection_runs_to_the_time_of_writing():
    # 91 percent after 4 h of 5: 114 percent. Counted up to now, 40 minutes later, it would look like 98.
    r = reading(91, 20 * 60, "five_hour", age=40 * 60)
    assert round(U.projected(r, NOW)) == 114 and U.assess(r, NOW) == "lean"
    assert U.projected(reading(0, 7 * DAY), NOW) == 0, "a window that just began, unused"
    assert U.assess(reading(90, 7 * DAY), NOW) == "lean", "a window that just began, nearly used up"
    ok("the projection uses the time the percentage was written")


def test_a_persons_mode_is_never_loosened():
    low, before = [reading(1, DAY)], U.Remembered("normal", NOW - DAY)
    for who in ("person", "", None):
        assert mode(low, "lean", who, before) == "lean", who
    assert mode([reading(98, DAY)], "lean", "person") == "min", "but it is tightened"
    ok("a mode set by a person is never loosened")


def test_loosens_after_a_reset():
    before = U.Remembered("normal", NOW - 1800)
    after = [reading(2, 4 * HOUR, "five_hour"), reading(60, 2 * DAY)]
    assert mode(after, "min", U.SET_BY, before) == "normal"
    assert mode(after, "min", U.SET_BY, U.Remembered("lean", NOW - 1800)) == "lean"
    assert mode(after, "min", U.SET_BY, U.Remembered("high", NOW - 1800)) == "normal", "never to high"
    assert mode(after, "normal", U.SET_BY, U.Remembered("high", NOW - 1800)) == "normal", "never to high"
    assert mode(after, "min", U.SET_BY, U.Remembered("normal", NOW - 1799)) == "min", "too soon"
    ok("after a reset the tool goes back to the remembered mode, after 30 minutes and never to high")


def test_what_blocks_loosening():
    before, low = U.Remembered("normal", NOW - DAY), reading(2, 4 * HOUR, "five_hour")
    assert mode([low, reading(85, DAY)], "lean", U.SET_BY, before) == "normal"
    assert mode([low, reading(85.1, DAY)], "lean", U.SET_BY, before) == "lean", "not 5 points below 90"
    # going back to lean is measured against the min limit
    was_lean = before._replace(mode="lean")
    assert mode([low, reading(93, DAY)], "min", U.SET_BY, was_lean) == "lean"
    assert mode([low, reading(93.1, DAY)], "min", U.SET_BY, was_lean) == "min"
    for unknown in (reading(10, DAY, age=2 * HOUR), reading(10, -1), reading(None, DAY)):
        assert mode([low, unknown], "lean", U.SET_BY, before) == "lean", unknown
    assert mode([], "lean", U.SET_BY, before) == "lean"
    for bad in (None, before._replace(mode="turbo"), before._replace(set_at=None), before._replace(mode="min")):
        assert mode([low], "lean", U.SET_BY, bad) == "lean", bad
    ok("a window near its limit, one that cannot be read and a missing memory all block loosening")


def test_two_accounts_use_the_highest_percent():
    calm, hot = reading(20, 3 * DAY, account="a"), reading(91, 3 * DAY, account="b")
    assert mode([calm, hot]) == mode([hot, calm]) == "lean"
    # the highest one decides: 95 percent lasts until its reset, the faster 91 percent does not overrule it
    assert mode([reading(95, HOUR, account="a"), hot]) == "normal"
    # on equal percentages the faster climb counts, in either order
    assert mode([reading(91, HOUR), hot]) == mode([hot, reading(91, HOUR)]) == "lean"
    # an old reading does not hide the other account
    assert mode([reading(97, HOUR, account="a", age=DAY), hot]) == "lean"
    before = U.Remembered("normal", NOW - DAY)
    assert mode([calm, reading(88, HOUR, account="b")], "lean", U.SET_BY, before) == "lean"
    ok("two accounts: the highest percent counts")


def test_file_source():
    logged = []
    handler = logging.Handler()
    handler.emit = lambda record: logged.append(record.getMessage())
    U.log.addHandler(handler)
    propagate, U.log.propagate = U.log.propagate, False
    try:
        with tempfile.TemporaryDirectory() as d:
            paths = {name: os.path.join(d, name + ".json") for name in ("a", "b")}
            doc = {"five_hour_pct": 12, "five_hour_resets_at": NOW + HOUR, "seven_day_pct": 99,
                   "seven_day_resets_at": NOW + DAY, "wrote_at": NOW}
            with open(paths["a"], "w") as f:
                json.dump(doc, f)
            source = U.FileUsageSource("plan", paths)
            got = source.read()
            assert got[:2] == [reading(12, HOUR, "five_hour"), reading(99, DAY)], got
            # the missing file still shows up, as windows nobody can judge
            assert [(r.account, r.window, r.percent) for r in got[2:]] == [("b", "five_hour", None),
                                                                           ("b", "seven_day", None)], got
            assert mode(got) == "min"
            source.read()
            assert len(logged) == 1, logged
            for bad in (b"{", b"[1]", b"\xff\xfe\xff", b"[" * 200000, b" " * U.MAX_BYTES + b"{}"):
                with open(paths["b"], "wb") as f:
                    f.write(bad)
                assert [r.percent for r in source.read()] == [12, 99, None, None], bad[:10]
            with open(paths["b"], "w") as f:
                json.dump(dict(doc, seven_day_pct=5), f)
            assert [r.percent for r in source.read()] == [12, 99, 12, 5], "read afresh"
            assert sorted(os.listdir(d)) == ["a.json", "b.json"], "nothing is written"
    finally:
        U.log.removeHandler(handler)
        U.log.propagate = propagate
    ok("the file source reads one file per account and lists the windows of a bad file as unknown")


def test_limits_are_settings():
    keys = ["FLEETCTL_USAGE_" + field.upper() for field in U.Limits._fields]
    saved = {k: os.environ.pop(k, None) for k in keys}
    disabled, U.log.disabled = U.log.disabled, True
    try:
        assert U.limits_from_env() == U.DEFAULT_LIMITS == (98, 90, 110, 3600, 1800, 5)
        os.environ.update(FLEETCTL_USAGE_MIN_PCT="80", FLEETCTL_USAGE_LEAN_PCT="50",
                          FLEETCTL_USAGE_LEAN_PROJECTED_PCT="100")
        limits = U.limits_from_env()
        assert limits[:3] == (80, 50, 100)
        assert mode([reading(80, HOUR)], limits=limits) == "min"
        assert mode([reading(50, 4 * DAY)], limits=limits) == "lean"
        for bad in ("soon", "nan", "inf", "-1"):
            os.environ["FLEETCTL_USAGE_MIN_PCT"] = bad
            assert U.limits_from_env().min_pct == 98, bad
    finally:
        U.log.disabled = disabled
        for k, v in saved.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v
    ok("every limit is a setting, and a bad value falls back to the default")


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    print(f"running {len(tests)} fleetctl usage self-tests...")
    FAILURES = []
    for t in tests:
        try:
            t()
        except BaseException as e:   # noqa: BLE001
            FAILURES.append((t.__name__, e))
            print(f"  FAIL  {t.__name__}: {type(e).__name__}: {e}")
    if FAILURES:
        print(f"\n{len(FAILURES)} FAILED, {len(PASS)} passed")
        sys.exit(1)
    print(f"\nall {len(PASS)} fleetctl usage self-tests passed")

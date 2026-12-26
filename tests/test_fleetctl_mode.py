#!/usr/bin/env python3
"""fleetctl mode self-tests: the ModeSource ABC, the mode file and its settings.

stdlib assert only, same runner shape as test_fleetctl_bus.py. Mode files live in a temp directory.
"""
import contextlib, logging, os, sys, tempfile
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
os.environ["BROKER_SITE_ENV"] = os.path.join(HERE, "fixtures", "site.test.conf")
os.environ["BROKER_CONFIG"] = os.path.join(HERE, "fixtures", "broker.test.json")
os.environ["BROKER_PROVENANCE_PATH"] = os.path.join(HERE, "fixtures", "provenance.test.json")
import site_env  # noqa: F401

from fleetctl import mode as M

PASS = []


def ok(name):
    PASS.append(name); print(f"  PASS  {name}")


def write(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


@contextlib.contextmanager
def mode_file(text=None, keys=None):
    """A FileModeSource on a temp file holding `text` (None: no file)."""
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "mode.md")
        if text is not None:
            write(path, text)
        yield M.FileModeSource(path, keys)


@contextlib.contextmanager
def logged():
    """The (level, message) pairs fleetctl.mode logs inside the block."""
    lines = []
    handler = logging.Handler()
    handler.emit = lambda r: lines.append((r.levelname, r.getMessage()))
    old = M.log.level, M.log.propagate
    M.log.addHandler(handler)
    M.log.setLevel(logging.INFO)
    M.log.propagate = False
    try:
        yield lines
    finally:
        M.log.removeHandler(handler)
        M.log.setLevel(old[0])
        M.log.propagate = old[1]


def env(**kw):
    """Exactly these FLEETCTL_MODE_* settings for one block."""
    clean = {k: v for k, v in os.environ.items() if not k.startswith("FLEETCTL_MODE_")}
    return mock.patch.dict(os.environ, dict(clean, **kw), clear=True)


def test_every_mode_reads():
    for mode in ("high", "normal", "lean", "min", "zero"):
        with mode_file("# Fleet\n\nSome prose.\nFLEET_MODE: %s\nMore prose.\n" % mode) as src, logged() as lines:
            assert src.read("FLEET_MODE") == (mode, "")
        assert lines == []
    ok("every_mode_reads")


def test_spaces_and_crlf_do_not_matter():
    for line in ("FLEET_MODE:lean", "FLEET_MODE:  lean  ", "FLEET_MODE: lean\r\n"):
        with mode_file(line) as src:
            assert src.read("FLEET_MODE") == ("lean", ""), line
    ok("spaces_and_crlf_do_not_matter")


def test_missing_file_is_normal_with_an_error():
    with mode_file() as src, logged() as lines:
        mode, error = src.read("FLEET_MODE")
        assert mode == "normal" and src.path in error, (mode, error)
        src.read("OTHER_MODE")                          # the same problem on another axis is not a new one
    assert [lv for lv, _ in lines] == ["ERROR"], lines
    ok("missing_file_is_normal_with_an_error")


def test_file_that_goes_away_does_not_keep_the_old_mode():
    with mode_file("FLEET_MODE: zero\n") as src, logged():
        assert src.read("FLEET_MODE") == ("zero", "")
        os.unlink(src.path)
        mode, error = src.read("FLEET_MODE")
        assert mode == "normal" and error
    ok("file_that_goes_away_does_not_keep_the_old_mode")


def test_missing_line_is_normal_with_an_error():
    for text in ("", "nothing here\n", "OLD_FLEET_MODE: zero\n", "FLEET_MODE_OLD: zero\n", "say FLEET_MODE: zero\n"):
        with mode_file(text) as src, logged():
            mode, error = src.read("FLEET_MODE")
            assert mode == "normal" and "no usable FLEET_MODE line" in error, (text, mode, error)
    ok("missing_line_is_normal_with_an_error")


def test_equal_duplicates_use_the_value_with_an_error():
    with mode_file("FLEET_MODE: lean\nx\nFLEET_MODE: lean\n") as src, logged() as lines:
        mode, error = src.read("FLEET_MODE")
        assert mode == "lean" and "listed 2 times" in error, (mode, error)
    assert len(lines) == 1, lines
    ok("equal_duplicates_use_the_value_with_an_error")


def test_conflicting_duplicates_are_normal_with_an_error():
    for text in ("FLEET_MODE: lean\nFLEET_MODE: zero\n", "FLEET_MODE: min\nFLEET_MODE: min\nFLEET_MODE: high\n"):
        with mode_file(text) as src, logged():
            mode, error = src.read("FLEET_MODE")
            assert mode == "normal" and "disagree" in error, (mode, error)
    ok("conflicting_duplicates_are_normal_with_an_error")


def test_value_with_extra_text_is_not_guessed_at():
    for value in ("lean (until Monday)", "lean # quota", "lean min", "leaner", "LEAN", "", "**lean**"):
        with mode_file("FLEET_MODE: %s\n" % value) as src, logged():
            mode, error = src.read("FLEET_MODE")
            assert mode == "normal" and repr(value) in error, (value, mode, error)
    # next to one good line it is left out, but still reported
    with mode_file("FLEET_MODE: zero means nobody works\nFLEET_MODE: lean\n") as src, logged():
        mode, error = src.read("FLEET_MODE")
        assert mode == "lean" and "zero means nobody works" in error, (mode, error)
    ok("value_with_extra_text_is_not_guessed_at")


def test_two_axes_are_independent():
    with mode_file("FLEET_MODE: lean\nCHATGPT_MODE: zero\n", {"codex": "CHATGPT_MODE"}) as src, logged() as lines:
        assert src.read("FLEET_MODE") == ("lean", "")
        assert src.read("CHATGPT_MODE") == ("zero", "")
        assert src.for_row({"name": "a", "harness": "codex"}) == ("zero", "")
        assert src.for_row({"name": "b", "harness": "hermes"}) == ("lean", "")
        assert src.for_row({"name": "c"}) == ("lean", "")
        assert lines == []
        write(src.path, "FLEET_MODE: lean\nCHATGPT_MODE: zero\nCHATGPT_MODE: high\n")
        assert src.read("FLEET_MODE") == ("lean", "")   # a problem on one axis stays there
        mode, error = src.read("CHATGPT_MODE")
        assert mode == "normal" and "CHATGPT_MODE" in error
    ok("two_axes_are_independent")


def test_row_without_harness_counts_as_claude_code():
    with mode_file("FLEET_MODE: high\nCLAUDE_MODE: min\n", {"claude-code": "CLAUDE_MODE"}) as src:
        assert src.for_row({"name": "a"}) == ("min", "")
        assert src.for_row({"name": "b", "harness": "codex"}) == ("high", "")
    ok("row_without_harness_counts_as_claude_code")


def test_each_distinct_problem_is_logged_once():
    with mode_file("") as src, logged() as lines:
        for text in ("", "FLEET_MODE: what\n", "", "FLEET_MODE: what\n"):
            write(src.path, text)
            assert src.read("FLEET_MODE")[1] and src.read("FLEET_MODE")[1]
        assert [lv for lv, _ in lines] == ["ERROR", "ERROR"], lines
        write(src.path, "FLEET_MODE: min\n")
        assert src.read("FLEET_MODE") == src.read("FLEET_MODE") == ("min", "")
        assert [lv for lv, _ in lines[2:]] == ["INFO"], lines
        write(src.path, "")                             # back after a clean read: worth a new line
        src.read("FLEET_MODE")
        assert [lv for lv, _ in lines[3:]] == ["ERROR"], lines
    ok("each_distinct_problem_is_logged_once")


def test_undecodable_bytes_do_not_raise():
    with mode_file("") as src:
        with open(src.path, "wb") as f:
            f.write(b"\xff\xfe junk\nFLEET_MODE: lean\n")
        assert src.read("FLEET_MODE") == ("lean", "")
    ok("undecodable_bytes_do_not_raise")


def test_from_env_is_off_without_a_path():
    for kw in ({}, {"FLEETCTL_MODE_PATH": "  "}, {"FLEETCTL_MODE_KEYS": "codex=CHATGPT_MODE"}):
        with env(**kw):
            assert M.from_env() is None, kw
    ok("from_env_is_off_without_a_path")


def test_from_env_reads_path_and_keys():
    with mode_file("FLEET_MODE: high\nCHATGPT_MODE: min\n") as src:
        with env(FLEETCTL_MODE_PATH=src.path):
            assert M.from_env().for_row({"harness": "codex"}) == ("high", "")
        with env(FLEETCTL_MODE_PATH=src.path, FLEETCTL_MODE_KEYS=" codex = CHATGPT_MODE , "):
            configured = M.from_env()
            assert configured.for_row({"harness": "codex"}) == ("min", "")
            assert configured.for_row({}) == ("high", "")
    ok("from_env_reads_path_and_keys")


def test_bad_key_entries_are_logged_and_left_out():
    with logged() as lines:
        keys = M.parse_keys("codex=A_MODE,hermes,=B_MODE,x=,y=TWO WORDS,codex=C_MODE,z=Z_MODE")
    assert keys == {"codex": "A_MODE", "z": "Z_MODE"}, keys
    assert [lv for lv, _ in lines] == ["ERROR"] * 5, lines
    ok("bad_key_entries_are_logged_and_left_out")


def test_mode_source_needs_read():
    try:
        M.ModeSource()
    except TypeError:
        pass
    else:
        raise AssertionError("incomplete ModeSource instantiated")
    ok("mode_source_needs_read")


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    print(f"running {len(tests)} fleetctl mode self-tests...")
    FAILURES = []
    for t in tests:
        try:
            t()
        except BaseException as e:   # noqa: BLE001
            FAILURES.append((t.__name__, e))
            print(f"  FAIL  {t.__name__}: {type(e).__name__}: {e}")
    if FAILURES:
        print(f"\n{len(FAILURES)} of {len(tests)} CHECKS FAILED ({len(PASS)} passed):")
        for name, e in FAILURES:
            print(f"  - {name}: {type(e).__name__}: {e}")
        sys.exit(1)
    print(f"\nALL {len(PASS)} CHECKS PASSED")

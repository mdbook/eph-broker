"""fleetctl/usage.py: reads plan usage and works out which fleet mode it calls for. It changes nothing.

Two pieces:

- A `UsageSource` answers "how much of each plan window is used?" with a list of `Reading`s. `FileUsageSource` reads
  one JSON snapshot per account. Another place to read from is a new subclass.
- `assess` judges one reading and `decide` all of them against the current mode. Both are pure: the caller passes
  the time, and applies the answer itself.

A high percentage alone is not a reason to tighten: 90 percent with a day left of a week lasts until the reset. So
lean needs a high percentage and a projection past the plan. Only the hard limit counts on its own.

Fail closed: a reading that is expired, old or malformed calls for no mode, and it also blocks loosening, because
nobody knows what that window holds. A mode somebody else set is tightened when needed and never loosened.

fleetctl/ratchet.py applies the answers. Settings are in docs/fleetctl.md.
"""
import abc
import collections
import json
import logging
import math
import os

from fleetctl.control_socket import MAX_BYTES

log = logging.getLogger("eph-broker.fleetctl.usage")

HIGH, NORMAL, LEAN, MIN, ZERO = MODES = ("high", "normal", "lean", "min", "zero")      # loosest first
SET_BY = "usage"                # the `set_by` of a mode this tool set; anything else is somebody else's mode
CLOCK_SKEW_S = 30               # how far in the future a writer's clock may be
WINDOWS = (("five_hour", 5 * 3600), ("seven_day", 7 * 86400))      # the snapshot's key prefixes and lengths

# One window of one account. `axis` is what a mode applies to, for example one provider. Times are epoch seconds.
# percent, resets_at and wrote_at are None when the source could not tell.
Reading = collections.namedtuple("Reading", "axis account window percent resets_at window_s wrote_at")
# The mode to go back to, and when this tool last set the current one.
Remembered = collections.namedtuple("Remembered", "mode set_at")
# mode is the current one when nothing should change; reason is one line for a log or a message. reading is the one that
# a change goes by: the one that calls for the tighter mode, or the highest percentage when loosening.
Decision = collections.namedtuple("Decision", "mode reason reading", defaults=(None,))
Limits = collections.namedtuple("Limits", "min_pct lean_pct lean_projected_pct max_age_s loosen_after_s loosen_margin_pct")
DEFAULT_LIMITS = Limits(min_pct=98.0, lean_pct=90.0, lean_projected_pct=110.0, max_age_s=3600.0,
                        loosen_after_s=1800.0, loosen_margin_pct=5.0)


def limits_from_env():
    """Limits from FLEETCTL_USAGE_<FIELD>. A value that is not a finite number of 0 or more is logged and the
    default is used."""
    values = {}
    for field, default in DEFAULT_LIMITS._asdict().items():
        key = "FLEETCTL_USAGE_" + field.upper()
        raw = os.environ.get(key, "").strip()
        try:
            value = float(raw) if raw else default
        except ValueError:
            value = math.nan
        if not math.isfinite(value) or value < 0:
            log.error("fleetctl config: %s=%r is not a number of 0 or more, using %g", key, raw, default)
            value = default
        values[field] = value
    return Limits(**values)


# ---- the source seam ----
class UsageSource(abc.ABC):
    """Where the usage numbers come from."""

    @abc.abstractmethod
    def read(self):
        """A list of Readings, one per account and window. Must not raise. A window that cannot be read is still
        listed, with percent None: leaving it out would look like there is nothing to wait for."""


class FileUsageSource(UsageSource):
    """One JSON object per account with five_hour_pct, five_hour_resets_at, seven_day_pct, seven_day_resets_at and
    wrote_at (epoch seconds). `paths` maps account names to files, all on one `axis`. Files are read afresh on every
    call and capped at 1 MiB. A file that cannot be used is logged once until the problem changes."""

    def __init__(self, axis, paths):
        self.axis, self.paths = axis, dict(paths)
        self._errors = {}

    def read(self):
        out = []
        for account, path in self.paths.items():
            doc = self._load(account, path)
            out.extend(Reading(self.axis, account, window, doc.get(window + "_pct"), doc.get(window + "_resets_at"),
                               window_s, doc.get("wrote_at")) for window, window_s in WINDOWS)
        return out

    def _load(self, account, path):
        doc, error = {}, ""
        try:
            with open(path, "rb") as f:
                raw = f.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                error = "too large"
            else:
                doc = json.loads(raw)
                if not isinstance(doc, dict):
                    doc, error = {}, "not a JSON object"
        except (OSError, ValueError, RecursionError) as e:      # the text may quote the file: type only
            error = type(e).__name__
        if error and error != self._errors.get(account):
            log.warning("fleetctl usage: the file for account %s is unusable (%s)", account, error)
        self._errors[account] = error
        return doc


# ---- judging ----
def _number(value):
    """A finite float, or None for anything else (bool and text included)."""
    if type(value) not in (int, float):
        return None
    try:
        value = float(value)
    except OverflowError:
        return None
    return value if math.isfinite(value) else None


def projected(reading, now, limits=DEFAULT_LIMITS):
    """Percent used at the reset if use goes on at the same rate, or None for a reading that must not be used:
    expired, too old or malformed. The time passed runs up to when the percentage was written, not up to `now`,
    so an ageing reading does not look slower than it was."""
    percent, resets_at, window_s, wrote_at = (_number(v) for v in (
        reading.percent, reading.resets_at, reading.window_s, reading.wrote_at))
    if None in (percent, resets_at, window_s, wrote_at) or percent < 0 or window_s <= 0:
        return None
    if now >= resets_at or not -CLOCK_SKEW_S <= now - wrote_at <= limits.max_age_s:
        return None
    passed = min(wrote_at, now) - (resets_at - window_s)
    if passed < -CLOCK_SKEW_S:
        return None                     # written before its own window began
    if passed <= 0:
        return math.inf if percent else 0.0
    return percent * window_s / passed


def assess(reading, now, limits=DEFAULT_LIMITS):
    """The mode one reading calls for: MIN, LEAN, or None when it calls for nothing or cannot be used."""
    projection = projected(reading, now, limits)
    if projection is None:
        return None
    if reading.percent >= limits.min_pct:
        return MIN
    if reading.percent >= limits.lean_pct and projection >= limits.lean_projected_pct:
        return LEAN
    return None


def decide(readings, current, set_by, remembered, now, limits=DEFAULT_LIMITS):
    """The Decision for a mode that covers all of `readings`. Pass one axis's readings for a mode per axis.

    current: the mode in force. set_by: who set it, SET_BY for this tool. remembered: a Remembered, or None.

    Tightens to the strictest mode any window calls for, going by the account with the highest percentage in that
    window. Loosens only a mode this tool set, only to the remembered one (normal when that is high), only
    `loosen_after_s` after it was set, and only once every window of every account is `loosen_margin_pct` below the
    limit that would tighten the remembered mode again."""
    if current not in MODES:
        return Decision(current, "the current mode is unknown")
    readings = list(readings)
    usable = [r for r in readings if projected(r, now, limits) is not None]
    highest = {}
    for r in usable:
        key = (r.axis, r.window)
        if key not in highest or _heat(r, now, limits) > _heat(highest[key], now, limits):
            highest[key] = r
    calls = [(MODES.index(mode), r) for r in highest.values() for mode in (assess(r, now, limits),) if mode]
    if calls:
        rank, r = max(calls, key=lambda call: call[0])
        if rank > MODES.index(current):
            return Decision(MODES[rank], "%s of %s is at %g%%, heading for %.0f%% at the reset" % (
                r.window, r.account, r.percent, projected(r, now, limits)), r)

    if set_by != SET_BY:
        return Decision(current, "no tighter mode is called for, and this tool did not set the current one")
    if remembered is None or remembered.mode not in MODES or _number(remembered.set_at) is None:
        return Decision(current, "there is no remembered mode to go back to")
    target = NORMAL if remembered.mode == HIGH else remembered.mode
    if MODES.index(target) >= MODES.index(current):
        return Decision(current, "the remembered mode is not looser")
    if now - remembered.set_at < limits.loosen_after_s:
        return Decision(current, "the mode was set less than %g minutes ago" % (limits.loosen_after_s / 60))
    if not readings or len(usable) < len(readings):
        return Decision(current, "not every window has a usable reading")
    limit = limits.lean_pct if MODES.index(target) < MODES.index(LEAN) else limits.min_pct
    if any(r.percent > limit - limits.loosen_margin_pct for r in usable):
        return Decision(current, "a window is not yet %g points below %g%%" % (limits.loosen_margin_pct, limit))
    return Decision(target, "every window is at least %g points below %g%%" % (limits.loosen_margin_pct, limit),
                    max(usable, key=lambda r: r.percent))


def _heat(reading, now, limits):
    """Orders one window's accounts: the highest percentage, then the faster climb."""
    return reading.percent, projected(reading, now, limits)

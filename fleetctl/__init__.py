"""fleetctl: the optional fleet control plane (long-lived agent sessions), built inside the broker, off by default.

Everything here is off by default. Nothing in this package runs, and no other module changes behavior, until
a site sets its config (docs/fleetctl.md). Site specifics (host names, registry paths) live in config only.

Modules:
  registry  the standing-session registry: schema check, per-host filter, last-good cache.
  runtime   the SessionRuntime interface (tmux holds the shipped implementation).
  drivers   the RuntimeDriver interface, one class per harness: is the agent alive or busy, what reads its context,
            and how it is cleared or compacted.
  bus       the Bus interface: DMs to and from agents by registry name, with the sender taken from the
            authenticated address, never the message body (zulip_bus holds the shipped implementation).
  supervise the supervise loop: restarts this host's missing, not stood-down sessions with per-row backoff.
  restarts  the limits on restarts on request, and the word `respawn-request` with which an agent asks for its own.
  report    a file with facts about an agent the supervise loop pages about, saved on threads of its own.
  watchdog  the Notifier interface: systemd READY/WATCHDOG pings (SdNotify).
  panes     the pane classifier (idle, busy, dialog, unsent text) and the gates that type only fixed commands.
  clear     the clear driver: a `clear-request` DM from an agent gets /clear and a boot nudge behind the gates.
            With FLEETCTL_COMPACT on, `compact-request` gets it a compact that keeps a summary instead.
  verbs     the VerbRouter: maps the exact word an agent DMs to its handler, which never sees the message text.
  context   the ContextSource interface (PaneRegexContextSource ships) and the context watcher: one nudge DM at the
            ceiling, one force-clear (through the clear driver) when idle with a clean tree above the floor.
  service   starts and stops the parts, in the broker or as `python3 -m fleetctl serve`, behind one lock per box.
  status    what the running parts report in `GET /health` and `GET /fleetctl/status`, without error texts.
  fleet_api signed requests between two boxes: `GET /fleet/v1/status` on `serve`, and the client that asks.
  boxes     asks the control planes on other boxes in the background, for the dashboard's Fleet view.
  tree_check  the watcher's clean-tree check as a command, for a row's `tree_cmd` to run as the agent's account.
  leases    the IdentityLease interface (FileLease ships): lends bot identities from a pool. The launcher uses it.
  launcher  starts and stops an agent for one job from a short description (`fleetctl start` and `stop`).
  inflight_check  does an agent that looks idle still have something running, for the watcher and `inflight_cmd`.
  heartbeat the heartbeat plan: who is due, who gets a reminder, who is escalated. It sends nothing.
  heartbeat_sender  sends what the plan says every minute, takes the answers and pages about an agent that stays silent.
  models    the ModelPolicy interface: an agent's model and effort per mode, from a JSON file or a site's command.
  usage     reads plan usage and works out which mode it calls for. It changes nothing.
  ratchet   changes the mode to what usage calls for, and back after the reset.
  metrics   the MetricsSink interface (CarbonSink ships): sends usage, modes and agent counts to a metrics server.

The pieces are pluggable behind small interfaces. This file picks the session runtime from settings:

- `FLEETCTL_SESSION_RUNTIME` (default `tmux`): which SessionRuntime to build. An unknown value refuses.
- `FLEETCTL_TMUX_SOCKET` (default empty, tmux's default server): socket name, or a path when it has a `/`.
- `FLEETCTL_TMUX_TIMEOUT_S` (default 5): seconds per runtime call. Invalid values fall back to 5, logged.
- `FLEETCTL_SCOPE_CMD` (default systemd-run, see runtime.DEFAULT_SCOPE_CMD): the slice wrapper, `{slice}` filled in.

Only the supervise loop (supervise.py), the clear driver (clear.py) and the context watcher (context.py) call
session_runtime_from_env in the control plane, and only when FLEETCTL_SUPERVISE, FLEETCTL_CLEAR or
FLEETCTL_CONTEXT is on. Operator attach and the viewer client's registry-backed --while-tmux probe also build
a runtime on demand. These settings start nothing on their own.
"""
import logging
import math
import os

from fleetctl.runtime import (DEFAULT_SCOPE_CMD, PaneFacts, RowRoutedRuntime, ScopeUnavailable,  # noqa: F401
                              ServerNotRunning, SessionError, SessionRuntime, runtime_for)
from fleetctl.tmux import TmuxRuntime

log = logging.getLogger("eph-broker.fleetctl")

DEFAULT_TIMEOUT_S = 5.0
RUNTIMES = {"tmux": TmuxRuntime}


def _timeout():
    raw = os.environ.get("FLEETCTL_TMUX_TIMEOUT_S", "").strip()
    if not raw:
        return DEFAULT_TIMEOUT_S
    try:
        value = float(raw)
    except ValueError:
        value = 0
    if not math.isfinite(value) or value <= 0:
        log.error("fleetctl config: FLEETCTL_TMUX_TIMEOUT_S=%r is not a finite positive number, using %s",
                  raw, DEFAULT_TIMEOUT_S)
        return DEFAULT_TIMEOUT_S
    return value


def session_runtime_from_env():
    """Build the configured SessionRuntime. Raises ValueError for an unknown runtime kind."""
    kind = os.environ.get("FLEETCTL_SESSION_RUNTIME", "tmux").strip() or "tmux"
    if kind not in RUNTIMES:
        raise ValueError("fleetctl config: unknown FLEETCTL_SESSION_RUNTIME %r (known: %s)"
                         % (kind, ", ".join(sorted(RUNTIMES))))
    scope_cmd = os.environ.get("FLEETCTL_SCOPE_CMD", DEFAULT_SCOPE_CMD)
    return RUNTIMES[kind](socket=os.environ.get("FLEETCTL_TMUX_SOCKET", "").strip(),
                          timeout_s=_timeout(), scope_cmd=scope_cmd)

#!/usr/bin/env python3
"""app.py: the Phase-1 broker (HTTP front door, tick loop and wiring).

Extends the Phase-0 Handler/tick-loop lift with:
  * HMAC check on the Handler: `X-Broker-HMAC` = hex HMAC-SHA256(raw body), optional `sha256=` prefix.
    VALUE-FREE: the secret is read from an env-var NAME at runtime (the bytes are provisioned outside this
    repo). BROKER_HMAC_MODE off|log|enforce, default enforce (reject a missing or bad signature); see the
    HMAC block below.
  * ingest path: HMAC, then echo-guard, then coalescer.on_event (echo-guard runs BEFORE on_event so
    the coalescer's locked island stays verbatim).
  * concurrency semaphore (~3-5) owned here, injected into the CC adapter.
  * config/ JSON hot-reload on SIGHUP (windows / routing / constraints).
  * --selftest runs the coalescer's verbatim self-test (CI gate).

Value-free mechanism only: NO secrets, NO deploy, NO prompt content.
"""
import contextlib, hashlib, hmac, html, json, os, re, signal, subprocess, sys, threading, time, uuid, logging
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import site_env         # load config/site.conf BEFORE any module reads env at import time
import config_paths
import inbox_accounts
import sandbox
import settings_edit    # GET and POST /actions/setup*, the Settings page
import test_environment
import write_grant
import coalescer as C
from coalescer import Coalescer
from dispatch import PrioritySlots
from echo_guard import EchoGuard, RunRegistry
from routing import Router, NON_TRIGGERING_EVENTS
import routing
import provenance
from places import Places
from prompts import PromptLoader, warn_ignored_site_copies
from runtime_settings import loosened_defaults
from envelope import EnvelopeParser
from worktree import WorktreeManager
from adapters import launch_check
from adapters.cc import (CCAdapter, scrub_worker_env, _sweep_stale_inbox_chat_mcp_configs,
                          _sweep_stale_thread_dirs)
from trackers.vikunja import VikunjaTracker
import connections      # the trackers, and who may start work on each (POST /tracker/<name>)
from liveness import LivenessDriver, resolve_progress_timeout
import poster
import notify
import events          # signed outbound run events (EVENTS_WEBHOOK_URL; off when unset)
import ticket_fetch
import tickets
import gitlab_mr
import dash
import forge
import cd
import stream
import repo_catalog
import models            # the table of models, checked before a broker starts
import mention_handoff   # a human @dev mention assigns dev (MENTION_HANDOFF_ENABLED)
import actions          # dashboard write path, POST /actions/<verb> (BROKER_ACTIONS_ENABLED)
import access_file      # the rules file (BROKER_ACCESS_FILE)
import access_page
import access_gate      # the check in front of every route, from access.ROUTES
import identity         # who is asking: trusted proxy headers, or the broker's own OIDC session
import oidc             # that sign-in (BROKER_AUTH_MODE=oidc)
import web_files        # scripts and styles that the dashboard loads when it needs them
import pane_pass        # passes for the live terminal (BROKER_PANE_PASS_KEY_ENV)
import modhost          # optional UI subprocesses, isolated from worker dispatch
import fleet_launcher    # interactive agents on another box (LAUNCHER_BACKEND=fleet)
import zulip_wake        # Zulip DM wake and retired-agent auto-reply (ZULIP_WAKE_ENABLED / ZULIP_AUTOREPLY_ENABLED)
from fleetctl import service as fleet_service       # supervise loop, clear driver, context watcher (each off by default)
from fleetctl import status as fleet_status         # what those three report in /health and /fleetctl/status
import restart                 # the restart from the Settings page
from broker_state import STUCK_INTAKE, BrokerState, StateError

log = logging.getLogger("eph-broker.app")

PORT = int(os.getenv("PORT", "8787"))  # match the reverse proxy, systemd unit and CI (was 8080, a leftover from the old prototype)
# Loopback by default. A reverse proxy on the same host (IP-guarded to the webhook sender) is the sole front door; it
# reaches this via host loopback. Any other address bypasses that guard: the dashboard has no login and /event may
# be unsigned (HMAC is defense-in-depth, not always set), so main() warns. Empty means the default, never "every interface".
LOOPBACK = "127.0.0.1"
BIND_HOST = os.getenv("BIND_HOST", "").strip() or LOOPBACK
CONFIG_DIR = config_paths.config_dir()
PROMPTS_DIR = config_paths.prompts_dir()
APPROVED_PROMPTS = config_paths.approved_path()
WORKTREES_ROOT = os.getenv("WORKTREES_ROOT", os.path.join(os.getenv("TMPDIR", "/tmp"), "eph-broker-worktrees"))
CONCURRENCY = int(os.getenv("CONCURRENCY", "5"))                  # global cap (was 3)
# @fleet full-TFA launch: shell out to spawn.sh (real detached tmux TFA), NOT a claude -p
# worker. TFA_DEDUP_S collapses a create+update burst for one ticket into a SINGLE launch (the coalescer
# does this for ephemeral rows; a tfa row is launched outside it, so it needs its own small guard).
SPAWN_SH = os.getenv("SPAWN_SH", "")   # from site.conf; unset means the TFA launch fails (logged)
TFA_DEDUP_S = int(os.getenv("TFA_DEDUP_S", "300"))   # Limitation: fixed TTL; a burst is seconds apart, re-assign after 5m re-spawns
MOVED_DOER = "ticket-moved"   # doer of the broker's own event for a ticket that changed rows; nobody trusts it
RERUN_SEEN_TTL_S = 86400   # comment rerun: a (key, comment_id) is remembered this long (bounded dedup)
# CD BLOCK-retry: a queued informed re-review (see Broker._cd_redispatch) is DEFERRED until the blocked
# reviewer closes. The queue is durable (broker-state "cd_retry_pending") so a restart between the defer and
# the close cannot silently consume the one retry (F3); CD_RETRY_PENDING_TTL_S bounds the "subject never
# closes" case - after this long an undelivered queued retry escalates to ops instead of leaking forever.
CD_RETRY_PENDING_TTL_S = float(os.getenv("CD_RETRY_PENDING_TTL_S", "1800"))
CD_RETRY_DELAYS_S = C.TRY_NOTICE_BACKOFF   # between tries of an escalation that was not delivered; the last one repeats
HMAC_SECRET_ENV = os.getenv("HMAC_SECRET_ENV", "BROKER_HMAC_SECRET")  # NAME only; the bytes are provisioned elsewhere
# Largest POST body read, in bytes. Content-Length is read before any auth check, so a bigger one gets a 413.
MAX_BODY_BYTES = int(os.getenv("BROKER_MAX_BODY", str(1024 * 1024)))
# Live transcript streaming (GET /stream/<key>), DEFAULT OFF. Env NAMES + defaults (read at call time in
# stream.py; full semantics in its docstring):
#   BROKER_STREAM_ENABLED  unset  ("1"/"true" = on; off = /stream/* 404 + no --session-id on worker argv)
#   BROKER_STREAM_GROUP    unset  (group allowed to stream; REQUIRED when on, unset = 403 fail-closed)
#   BROKER_STREAM_USER_HEADER / BROKER_STREAM_GROUPS_HEADER (proxy identity headers; REQUIRED when on, site.conf)
#   BROKER_STREAM_MAX_S    600    (server-side stream close so EventSource reconnect re-runs forward_auth)
#   BROKER_STREAM_MAX      =CONCURRENCY (max concurrent streams; over cap = 503; tracks the cap)


# ---------------- HMAC check (value-free) ----------------
# BROKER_HMAC_MODE (read at CALL time, like stream.py) = off | log | enforce:
#   off      no verification, accept everything (explicit kill-switch / rollback).
#   log      verify when the secret is set, log one HMAC-CHECK line per event, ALWAYS accept. For rolling
#            signing out to an existing tap: set it explicitly, watch for PASS from every sender, then enforce.
#   enforce  DEFAULT. Reject 401 on a missing/bad signature. Secret unset under enforce = fail CLOSED (every
#            /event rejected and logged). The body names the event's author, so an unsigned /event would let
#            anyone who can reach it through the reverse proxy claim any author and pass the author gates.
# An unknown value falls back to `enforce` (a typo never opens the endpoint); the per-event line carries the
# EFFECTIVE mode and startup logs an ERROR, so a typo is visible.
# Grep contract (one line per POST /event):
#   HMAC-CHECK mode=<log|enforce> result=<PASS|FAIL-MISSING|FAIL-BAD|NOSECRET> action=<accept|reject>
#              src=<body.source> acct=<body.account|-> peer=<ip> xff=<X-Forwarded-For|-> ua=<User-Agent|->
# src/acct are identifiers only (never the body, never the header value). Counters: GET /health "hmac".
HMAC_MODE_ENV = "BROKER_HMAC_MODE"
HMAC_MODES = ("off", "log", "enforce")
HMAC_STATS = {"pass": 0, "fail_missing": 0, "fail_bad": 0, "nosecret": 0, "rejected": 0}
_HMAC_STATS_LOCK = threading.Lock()
_SAFE = re.compile(r"[^A-Za-z0-9._:/@,+-]")


def _hmac_secret():
    """Read the HMAC secret from its env var. Returns bytes or None (unconfigured)."""
    val = os.getenv(HMAC_SECRET_ENV)
    return val.encode() if val else None


def hmac_mode():
    """Effective mode. Unset or unknown gives 'enforce' (see block comment)."""
    m = (os.getenv(HMAC_MODE_ENV) or "enforce").strip().lower()
    return m if m in HMAC_MODES else "enforce"


def verify_hmac(body_bytes, header_hex):
    """Pure check: X-Broker-HMAC == hex HMAC-SHA256(body, secret), bare or with a `sha256=` prefix (the form
    the outbound signatures use). False if secret unset or header missing. Bytes compare, so a non-ASCII
    header can't raise inside compare_digest."""
    secret = _hmac_secret()
    if secret is None or not header_hex:
        return False
    expected = hmac.new(secret, body_bytes, hashlib.sha256).hexdigest().encode()
    got = header_hex.strip().lower().removeprefix("sha256=")
    return hmac.compare_digest(expected, got.encode("utf-8", "replace"))


def _safe(v, n=80):
    return _SAFE.sub("_", str(v))[:n] if v not in (None, "") else "-"


def check_hmac(body_bytes, header_hex, peer=None, xff=None, ua=None):
    """Mode-aware gate for POST /event. Returns (accept, result) and logs the HMAC-CHECK line."""
    mode = hmac_mode()
    if mode == "off":
        return True, "OFF"
    if _hmac_secret() is None:
        result = "NOSECRET"
    elif not header_hex:
        result = "FAIL-MISSING"
    else:
        result = "PASS" if verify_hmac(body_bytes, header_hex) else "FAIL-BAD"
    accept = mode == "log" or result == "PASS"
    try:                                       # sender identifiers only, never the body or the sig
        b = json.loads(body_bytes or b"{}")
        src, acct = (b.get("source"), b.get("account")) if isinstance(b, dict) else (None, None)
    except (ValueError, TypeError, RecursionError):   # the body may be unauthenticated here
        src, acct = "unparseable", None
    with _HMAC_STATS_LOCK:
        HMAC_STATS[result.lower().replace("-", "_")] += 1
        if not accept:
            HMAC_STATS["rejected"] += 1
    (log.info if result == "PASS" else log.warning)(
        "HMAC-CHECK mode=%s result=%s action=%s src=%s acct=%s peer=%s xff=%s ua=%s",
        mode, result, "accept" if accept else "reject", _safe(src, 32), _safe(acct, 32),
        _safe(peer, 45), _safe(xff, 64), _safe(ua, 64))
    return accept, result


def log_hmac_startup():
    raw = os.getenv(HMAC_MODE_ENV)
    if raw is not None and raw.strip().lower() not in HMAC_MODES:
        log.error("%s=%s is not one of %s - falling back to 'enforce'", HMAC_MODE_ENV,
                  _safe(raw, 16), "|".join(HMAC_MODES))
    mode, have = hmac_mode(), _hmac_secret() is not None
    log.info("HMAC mode=%s secret=%s (%s)", mode, "set" if have else "unset", HMAC_SECRET_ENV)
    if mode == "enforce" and not have:
        log.error("HMAC mode=enforce but %s unset - EVERY POST /event will be rejected (fail-closed)",
                  HMAC_SECRET_ENV)


# ---------------- operator-only rerun control path (value-free) ----------------
# POST /rerun {"task_id": N, "note": "<optional html>"} re-arms a PARKED / spun-down subject (no live worker)
# so the normal spawn path runs. It's the operator-side twin of the human comment rerun, without faking a
# human comment. Caller identity = a dedicated token that ONLY the operator bot's env carries, sent as
# X-Broker-Rerun-Token and constant-time compared server-side. FAIL-CLOSED: token var unset/empty (the
# default, so the path is OFF until the token is minted) or header missing/wrong gives 401, nothing re-armed.
# NAME only here; the secret bytes are written elsewhere. Loopback bind is unchanged (no new surface).
# Audit: one OPS-RERUN line per accepted-auth request: key, caller, result, ts.
RERUN_TOKEN_ENV = os.getenv("RERUN_TOKEN_ENV", "BROKER_RERUN_TOKEN")   # NAME only; the bytes are provisioned elsewhere
RERUN_CALLER = os.getenv("RERUN_CALLER", "operator")   # the only holder of the token, hence the audited caller
RERUN_NOTE_MAX = 4000


def verify_rerun_token(header_val):
    """Fail-closed constant-time compare of X-Broker-Rerun-Token against the operator-only secret."""
    secret = os.getenv(RERUN_TOKEN_ENV)
    if not secret or not header_val:
        return False
    return hmac.compare_digest(secret.encode(), str(header_val).encode("utf-8", "replace"))


# ---------------- ops-only catalog-refresh control path (value-free) ----------------
# POST /catalog/refresh re-reads the GitLab repo listing right now (repo_catalog.refresh_now()) instead of
# waiting up to REPO_CATALOG_TTL_S for the next normal get_catalog() call to notice a just-added repo. Same
# auth posture as /rerun: a dedicated token that only the ops bot's env carries, sent as
# X-Broker-Catalog-Refresh-Token and constant-time compared server-side. FAIL-CLOSED: token var unset/empty
# (the default) or header missing/wrong -> 401, nothing re-read. NAME only here; opencode/the secret lane
# writes the bytes. Loopback bind is unchanged (no new surface).
CATALOG_REFRESH_TOKEN_ENV = os.getenv("CATALOG_REFRESH_TOKEN_ENV", "BROKER_CATALOG_REFRESH_TOKEN")


def verify_catalog_refresh_token(header_val):
    """Fail-closed constant-time compare of X-Broker-Catalog-Refresh-Token against the ops-only secret."""
    secret = os.getenv(CATALOG_REFRESH_TOKEN_ENV)
    if not secret or not header_val:
        return False
    return hmac.compare_digest(secret.encode(), str(header_val).encode("utf-8", "replace"))


# ---------------- TFA liveness dedup helper ----------------
def _live_tfa_session(task_id) -> bool:
    """True if a live tmux TFA session already exists for this ticket. spawn.sh names cloud TFA
    sessions `tfa-<backend>-task-<id>` (with a `-<n>` collision suffix), so match on an exact
    `-task-<id>` boundary: `task-93` must NOT match `task-9315`. Module-level (not a method) so
    tests can monkeypatch it. Robust by design: a None id, an absent/erroring tmux, or no running
    server all read as 'no live session' (return False); this NEVER raises into the ingest thread.
    Uses plain `tmux list-sessions` (default socket), the same user and socket spawn.sh's `tmux
    new-session` writes to (the broker and spawn.sh both run as the broker user)."""
    if task_id is None:
        return False
    try:
        out = subprocess.run(["tmux", "list-sessions", "-F", "#{session_name}"],
                             capture_output=True, text=True, check=True).stdout
    except Exception:   # CalledProcessError (no server/non-zero) / FileNotFoundError (tmux absent) / anything:
        return False    # fail-OPEN to "no live session": NEVER raise into the ingest thread (worst case: a
                        # redundant spawn, the pre-fix behavior; the TTL check still collapses the real burst)
    return _has_ticket_session(task_id, out.splitlines())


def _has_ticket_session(task_id, names):
    pat = re.compile(rf'-task-{task_id}(-\d+)?$')
    return any(pat.search(name.strip()) for name in names)


# ---------------- launcher kickoff text ----------------
# What an agent started by SPAWN_SH is told. LAUNCHER_PROMPT_FILE names a site's own text; these are the defaults.
LAUNCHER_PROMPT = (
    "You are an agent started by eph-broker to work ticket #{ticket_id}. The operator can attach to your session and "
    "talk to you directly.\n\n"
    "=== TICKET #{ticket_id} ===\n{ticket}\n\n"
    "Work this ticket to completion. Ask {contact} about any decision or blocker. When you are done or stuck, post a "
    "clear result comment on the ticket. Never close the ticket yourself: recommend it to the operator. If the ticket "
    "isn't assigned to you, don't block on that: keep working.")
LAUNCHER_NO_TICKET = "(ticket body unavailable: the fetch failed. Read ticket #{ticket_id} yourself before you start.)"
# A line of its own in the file; the text after it replaces LAUNCHER_NO_TICKET.
LAUNCHER_NO_TICKET_MARK = "=== WHEN THE TICKET CANNOT BE READ ==="


def _load_launcher_prompt(path):
    """LAUNCHER_PROMPT_FILE -> (prompt, text for a ticket that could not be read). A relative path is under the config
    directory; unset means the neutral defaults. A file that can't be read, or that leaves out {ticket}, stops the
    broker (RuntimeError): an agent must not start on the wrong instructions."""
    if not path.strip():
        return LAUNCHER_PROMPT, LAUNCHER_NO_TICKET
    path = os.path.join(CONFIG_DIR, os.path.expanduser(path.strip()))
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as e:
        raise RuntimeError(f"LAUNCHER_PROMPT_FILE {path} is unreadable, refusing to start: {e}") from e
    prompt, _, no_ticket = text.partition(f"\n{LAUNCHER_NO_TICKET_MARK}\n")
    if "{ticket}" not in prompt:
        raise RuntimeError(f"LAUNCHER_PROMPT_FILE {path} has no {{ticket}} placeholder, refusing to start")
    return prompt.rstrip("\n"), no_ticket.rstrip("\n") or LAUNCHER_NO_TICKET


_LAUNCHER_TEXTS = _load_launcher_prompt(os.getenv("LAUNCHER_PROMPT_FILE", ""))


def _launcher_kickoff(task_id, backend, ticket, texts=None):
    """The kickoff text: {ticket_id}, {backend}, {contact} (OPS_HANDLE, else "the operator") and {ticket} filled in.
    One pass, so a placeholder inside the ticket's own text stays as written."""
    prompt, no_ticket = texts or _LAUNCHER_TEXTS
    values = {"ticket_id": str(task_id), "backend": backend, "contact": notify.OPS_HANDLE or "the operator"}

    def fill(text):
        return re.sub(r"\{(ticket_id|backend|contact|ticket)\}", lambda m: values.get(m.group(1), m.group(0)), text)

    # An empty ticket is how a broken fetch once went unnoticed: always say so.
    values["ticket"] = ticket if ticket.strip() or not task_id else fill(no_ticket)
    return fill(prompt)


# ---------------- TFA self-assign ----------------
# the launcher prints "leased pool bot <name>" (or "claimed pool bot <name>") on stdout before it starts the session,
# so the broker learns the agent's leased name from its output, with no pool-registry coupling. LAUNCHER_LEASE_PATTERN
# (checked in provenance.py) says what a name looks like; unset, no output is read as a lease.
_POOL_LEASE_RE = (re.compile(rf"\b(?:leased|claimed) pool bot ({provenance.LEASE_PATTERN})\b")
                  if provenance.LEASE_PATTERN else None)
TFA_SPAWN_WAIT_S = 120   # spawn.sh exits in ~1s once tmux is up (tmux and the backgrounded clearer don't hold the pipe)


def _tfa_self_assign(proc, task_id, pool_ids, tracker=None):
    """Assign the ticket to the Vikunja user of the pool bot the TFA leased. Runs on a daemon thread
    (never the ingest thread): drains and reaps spawn.sh, parses the leased handle, maps it to a numeric
    Vikunja user id via config/pool-vikunja-ids.json (`{"<leased name>": <id>}`; the assignee tool takes ids
    only and the bridge has no user search), then assigns. Best-effort by design: no lease line, no mapped
    id (pool users not minted yet), or a failed assign all log and return False. NEVER raises; the launched
    TFA is never touched. Module-level so tests can call/monkeypatch it. `tracker` is the ticket's Tracker
    (the adapter's registry entry); None means a plain VikunjaTracker over poster.assign_user."""
    try:
        out, _ = proc.communicate(timeout=TFA_SPAWN_WAIT_S)   # drain to EOF: an early close would SIGPIPE spawn.sh
        if not task_id:
            return False
        if proc.returncode:   # leased, then failed to launch: don't pin the ticket on a bot that isn't working it
            log.warning("TFA self-assign: spawn.sh exited rc=%s -> skip (task=%s)", proc.returncode, task_id)
            return False
        if _POOL_LEASE_RE is None:
            log.info("TFA self-assign: LAUNCHER_LEASE_PATTERN is unset -> skip (task=%s)", task_id)
            return False
        m = _POOL_LEASE_RE.search(out or "")
        if not m:
            log.warning("TFA self-assign: no pool lease in spawn.sh output -> skip (task=%s)", task_id)
            return False
        return _assign_leased(m.group(1), task_id, pool_ids, tracker)
    except Exception as e:   # TimeoutExpired / a proc without communicate / anything: log, never raise
        log.warning("TFA self-assign failed task=%s: %s", task_id, e)
        return False


def _assign_leased(handle, task_id, pool_ids, tracker=None):
    """Assign the ticket to the leased name `handle`. False when that name has no id or the assign failed."""
    uid = (pool_ids or {}).get(handle)
    if not uid:
        log.warning("TFA self-assign: no Vikunja id for %s in pool-vikunja-ids config -> skip (task=%s)",
                    handle, task_id)
        return False
    done = (tracker or VikunjaTracker()).assign(tickets.vikunja_ref(task_id), uid)
    log.info("TFA self-assign task=%s -> %s (vikunja id %s): %s", task_id, handle, uid, "ok" if done else "FAILED")
    return done


# ---------------- config hot-reload ----------------
class Config:
    """Hot-reloadable config from CONFIG_DIR/*.json and the broker.yaml sections below. SIGHUP re-reads. Value-free."""
    SECTIONS = ("constraints", "windows", "zulip-wake", "cd-tier", "deploy-paths", "pool-vikunja-ids")
    # read on every use, so a SIGHUP edit takes effect; every other broker.yaml section is read once at startup
    LIVE = ("settings", "model_denylist", "constraints", "windows", "zulip-wake", "cd-tier", "deploy-paths", "pool-vikunja-ids")

    def __init__(self, config_dir):
        self.config_dir = config_dir
        self.data = {}
        self.lock = threading.RLock()           # SIGHUP and a save on the Settings page both reload
        self.plain = site_env.BROKER_DOC        # broker.yaml alone; self.yaml has the settings of settings.json in it
        self.yaml = site_env.CONFIG
        self.reload()

    @staticmethod
    def windows_problem(win):
        """None when `win` is a usable windows mapping ({"initial"|"receive": {class: seconds}}), else why not."""
        if not isinstance(win, dict):
            return "not a mapping"
        for part in ("initial", "receive"):
            sub = win.get(part, {})
            if not isinstance(sub, dict):
                return f"{part} is not a mapping"
            for k, v in sub.items():
                try:
                    ok = not isinstance(v, bool) and 0 <= float(v) < float("inf")
                except (TypeError, ValueError):
                    ok = False
                if not ok:
                    return f"{part}.{k} = {v!r} is not a number of seconds"
        return None

    def reload(self):
        """Never raises. A file that can't be read or parsed, or a windows value of the wrong shape, keeps the
        last good contents of that file (logged), so a bad hand-edit plus SIGHUP can't take the broker down."""
        with self.lock:
            return self._reload()

    def _reload(self):
        prev, loaded = self.data, {}
        try:
            for fn in sorted(os.listdir(self.config_dir)):
                if fn == os.path.basename(site_env.SAVED.path):
                    continue                    # settings_file.py reads it
                if fn.endswith(".json") and not fn.endswith(".example.json"):   # examples are templates
                    try:
                        with open(os.path.join(self.config_dir, fn)) as f:
                            loaded[fn[:-5]] = json.load(f)
                    except (OSError, ValueError) as e:   # a hand-edit typo keeps the last good copy
                        if fn[:-5] in prev:
                            loaded[fn[:-5]] = prev[fn[:-5]]
                        log.error("config reload: %s unreadable, keeping the last good copy%s: %s", fn,
                                  "" if fn[:-5] in prev else " (none, so it's left out)", e)
        except OSError as e:
            log.warning("config reload: %s (using defaults)", e)
        # broker.yaml sections replace the same-named json file; a bad edit keeps the last good file contents
        try:
            doc = site_env.read_config()
        except site_env.BrokerConfigError as e:
            log.error("config reload: %s, keeping the previous broker.yaml", e)
            doc = self.plain
        saved = site_env.SAVED.load()
        try:
            self.plain, doc = doc, site_env.with_saved(doc, saved)
        except site_env.BrokerConfigError as e:
            log.error("config reload: %s, keeping the previous broker.yaml", e)
        else:
            stale = sorted(k for k in set(doc) | set(site_env.CONFIG)
                           if k not in self.LIVE and doc.get(k) != site_env.CONFIG.get(k))
            if stale:
                log.warning("config reload: broker.yaml or settings.json %s changed; those apply at the next restart", stale)
            self.yaml = doc
        for name in self.SECTIONS:
            sec = site_env.section(name, self.yaml)
            if sec is not None:
                if name in loaded:
                    log.warning("config reload: broker.yaml sets %s, %s.json is ignored", name, name)
                loaded[name] = sec
        for name, value in (saved or {}).items():
            part, dot, key = name.partition(".")
            if dot:
                loaded[part] = {**(loaded[part] if isinstance(loaded.get(part), dict) else {}), key: value}
            elif name in self.SECTIONS:
                loaded[name] = value
        win = loaded.get("windows", {})
        why = self.windows_problem(win)
        if why:
            win = prev.get("windows", {})
            log.error("config reload: windows %s, keeping the last good windows", why)
            if win:
                loaded["windows"] = win
            else:
                loaded.pop("windows", None)
        self.data = loaded
        # apply window overrides live onto the coalescer module globals (same shape as env override)
        C.INITIAL_WINDOWS.update({k: float(v) for k, v in win.get("initial", {}).items()})
        C.RECEIVE_WINDOWS.update({k: float(v) for k, v in win.get("receive", {}).items()})
        if hasattr(self, "on_reload"):
            self.on_reload()
        log.info("config reloaded: %s", list(loaded))
        return self.data


# ---------------- broker wiring ----------------
def _drain_on_new_journal():
    value = os.getenv("BROKER_DRAIN_ON_NEW_JOURNAL")
    if value is None:
        return False
    value = value.strip().lower()
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    raise StateError("BROKER_DRAIN_ON_NEW_JOURNAL must be a boolean")


class Broker:
    _fetched_tickets = {}        # ref -> Ticket or None while one intake is handled; replaced, never written to
    fleet_launches = None        # the FleetLauncher with LAUNCHER_BACKEND=fleet

    def __init__(self, state_path=None):
        C.reviews_first()  # validate dispatch configuration before opening state or starting any worker
        fleet = fleet_launcher.settings()
        drain_on_create = _drain_on_new_journal()
        self.config = Config(CONFIG_DIR)
        self.run_registry = RunRegistry()
        self.echo_guard = EchoGuard(self.run_registry, classify=lambda k, e: self.router.classify(k, e))
        self.semaphore = PrioritySlots(CONCURRENCY)   # global per-turn cap with operator ordering
        self.rejected = 0                     # count of ingest allowlist rejects
        self.route_stamps = {}                # subject_key to row-domain, stamped at ingest
        # CD BLOCK-retry: mr subject key -> {"evt": the queued informed re-review event, "queued_at": ts},
        # delivered when that subject closes (the reviewer is still live when its verdict fires; see
        # _cd_redispatch). Created BEFORE the adapter below captures self._cd_redispatch as its retry sink, so
        # the sink never reaches an attribute that does not exist yet. Restored from durable state below so a
        # restart between the defer and the close cannot silently consume the one retry (F3).
        self._cd_retry_pending = {}
        # Escalations still owed, in memory (a restart tries again at once):
        self._cd_retry_due = {}              # key -> (failed tries, next try at)
        self._cd_retry_why = {}              # key -> why the re-review was not delivered
        self._cd_retry_sending = set()       # keys being sent right now
        self._cd_retry_thread = None
        path = state_path if state_path is not None else (os.getenv("BROKER_STATE_PATH") or
               (os.path.join(os.path.dirname(C.COMPLETED_PATH), "broker-state.sqlite3")
                if C.COMPLETED_PATH else None))
        if drain_on_create and not path:
            raise StateError("initial drain requires a durable broker state path")
        self.state = BrokerState(path, drain_on_create=drain_on_create) if path else None
        self.restart = restart.Restart(self)
        self.restart.resume()
        self._canary_active = False
        if self.state:
            # An interrupted release probe is evidence of failure, never an intent to replay.
            results = self.state.get("canary_results", {})
            interrupted = False
            for result in results.values():
                if result["finished_at"] is None:
                    result.update(completed=False, finished_at=time.time(), error="broker restarted during canary")
                    interrupted = True
            if interrupted:
                self.state.put("canary_results", results)
            connections.remember(self.state.get("connections_last", {}))
        notify.on_sent, events.on_sent = (lambda ok: connections.mark("messages", ok)), (
            lambda ok: connections.mark("events", ok))
        self._held_tickets = set(self.state.get("held_tickets", []) if self.state else [])
        self._mr_iterations = {}             # legacy in-memory mode; journal mode reads receipts atomically
        self._mr_tasks = {}                  # project/MR -> originating ticket; journal mode is durable
        self._mr_issues = {}                 # project/MR -> source issue identity and requirements
        self._tfa_launched = self.state.get("tfa_launched", {}) if self.state else {}
        # Restore the durable CD-retry queue: any informed re-review still OWED (queued for a close that
        # never came, because the broker restarted) so main() can escalate it instead of silently dropping
        # the one retry (F3). The pending queue's presence is exactly "retried=true but not yet delivered".
        if self.state:
            saved = self.state.get("cd_retry_pending", {}) or {}
            self._cd_retry_pending = {k: dict(v) for k, v in saved.items() if isinstance(v, dict)}
        # A human @dev mention on a non-dev ticket assigns dev (the handoff then spawns). Flag-gated.
        self.mention_handoff = mention_handoff.MentionHandoff(assign=lambda tid, uid: self._assign(tid, uid),
                                                            state_store=self.state,
                                                            on_failure=self._note_handoff_failure,
                                                            fetch=lambda tid: self._ticket_text(tid))
        self.notice_thread = None            # the last failure notice (tests join it)
        self._unread_tickets = {}            # ref -> (failed reads in a row, next read at)
        self._unread_told = set()            # refs of _unread_tickets ops was alerted about
        self._unread_since = self.state.get("unread_since", {}) if self.state else {}   # ref -> first failed read
        self._kept_events = []               # without a journal: (event, internal) to take in again on a later tick
        self._kept_current = None            # the entry of _kept_events being handled right now
        self._stuck_alerts = {}              # stuck intake id -> (failed alert tries, next try at); None = delivered
        self._stuck_alert_thread = None
        # `live` lets classify() forward a human comment ONLY into a worker live on that subject.
        self.router = Router(stamps=self.route_stamps, live=lambda k: self.coalescer.has_live_worker(k))
        constraints = self.config.data.get("constraints", {})
        # One broker-managed zulip-mcp.py --channel listener per stood_down bot, feeding self.ingest
        # in-process. Built unconditionally (cheap, starts nothing); main() calls start(), a no-op with both
        # flags 0. The bot map hot-reloads with config/ (SIGHUP); rate-limit state sits beside completed.json.
        self.zulip_wake = zulip_wake.ZulipWake(
            ingest=lambda evt: self.ingest(evt, internal=True),   # the ONLY internal=True caller (see ingest)
            wake_map=lambda: self.config.data.get("zulip-wake") or {},
            state_dir=os.getenv("ZULIP_STATE_DIR") or (os.path.dirname(C.COMPLETED_PATH) if C.COMPLETED_PATH
                                                       else None))
        self.adapter = CCAdapter(
            router=self.router,
            # SEAM: this WorktreeManager is single-domain (base_repo pinned to the
            # ansible read-prover repo, worktrees_root=WORKTREES_ROOT default $TMPDIR/eph-broker-worktrees).
            # Worktree creation will need to be ROUTE-AWARE for the wiki write worker: for a
            # capability="write" wiki route it must cut the worktree off route.publish["wiki_repo_path"] @
            # route.publish["publish_ref"] under route.publish["worktree_base"], set core.hooksPath=/dev/null
            # in that worktree, and set the worker cwd to <worktree>/route.publish["content_subdir"] so
            # acceptEdits confines edits to the content tree (see routing._WIKI_DOCS_ROW seam note). For now,
            # routing only EXPOSES those fields on the Route; it does not implement the cut/suppress/push here.
            worktree_mgr=WorktreeManager(
                base_repo=os.getenv("ANSIBLE_REPO", ""),   # from site.conf
                worktrees_root=WORKTREES_ROOT),
            prompt_loader=PromptLoader(PROMPTS_DIR, APPROVED_PROMPTS),
            # WIRE THE LOUD SINKS. Every escalate() (envelope.py) must reach the operator, not just the
            # journal: an unparseable-envelope turn is exactly how the broker rotted silently. wake_ops DMs the operator
            # over the bus (notify.py; value-free, the bus client owns auth). escalate() now receives the
            # numeric task_id (parsed from the subject key by the CC adapter), so ticket_comment is ALSO
            # wired: the escalation reason is posted onto the originating Vikunja ticket via
            # poster.post_comment (value-free; mcp.sh owns auth; called only when a task_id is present, and
            # it swallows every failure so a lost comment can never wedge the worker).
            envelope_parser=EnvelopeParser(wake_ops=notify.wake_ops,
                                           ticket_comment=poster.post_comment, state_store=self.state),
            run_registry=self.run_registry,
            semaphore=self.semaphore,
            # pinned_cli plumbing removed: the CLI-version pin is no longer enforced.
            max_turns=int(constraints.get("max_turns", 15)),
            # Per-capability --max-turns override (e.g. code=40), else the global max_turns.
            max_turns_by_capability={k: int(v) for k, v in
                                     (constraints.get("max_turns_by_capability") or {}).items()},
            wall_clock_s=float(constraints.get("wall_clock_s", 600)),
            # Per-capability wall-clock override (e.g. code=1200), else the global wall_clock_s.
            wall_clock_by_capability={k: float(v) for k, v in
                                      (constraints.get("wall_clock_by_capability") or {}).items()},
            inbox_max_input_tokens=int(constraints.get("inbox_max_input_tokens", 3_000_000)),
            inbox_max_cost_usd=float(constraints.get("inbox_max_cost_usd", 2.0)),
            inbox_suppress_progress_caps=constraints.get("inbox_suppress_progress_caps", True),
            model_prices=constraints.get("model_prices", {}),
            max_forwards=int(constraints.get("max_forwards", 10)),
            rotate_turns=int(constraints.get("rotate_turns", 20)),
            rotate_tokens=int(constraints.get("rotate_tokens", 120_000)),
            # The broker (not the charter-free worker) posts the envelope's `summary`
            # HTML back onto the originating ticket via mcp.sh vikunja-bridge (poster.py owns no secrets).
            comment_poster=poster.post_comment,
            # The broker (not the charter-free worker) fetches the ticket's rendered content at
            # spawn and injects it into the brief via mcp.sh vikunja-bridge (ticket_fetch.py owns no secrets).
            ticket_fetcher=ticket_fetch.fetch_ticket,
            # MR-reviewer: after a code worker's MR opens, the broker RE-INGESTS a synthetic
            # mr.opened event in-process (Broker.ingest runs echo_guard, classify and normalize), which spawns the
            # PURE-READ reviewer. And the broker posts the reviewer's verdict as an MR note (gitlab_mr owns
            # no secrets; the token is read by NAME at runtime, skipped gracefully if unset).
            emit_event=self._worker_event,
            mr_note_poster=gitlab_mr.post_mr_note,
            # A review can wait in the queue (a drain) while its MR moves: ask GitLab for the head at launch.
            mr_head_reader=gitlab_mr.mr_head,
            # A ticket can change hands while its event waits: the setup asks which row it belongs to now.
            on_left_row=self._move_launch,
            # A blocked worker turn is parked on the operator: apply the parked label (PARKED_LABEL_ID) alongside the
            # existing blocked ticket comment
            # (poster.py owns no secrets; mcp.sh owns auth).
            label_poster=poster.apply_label,
            # WIRE THE LOUD SINK. The CCAdapter's alert_ops fires on HARD-KILL (wall-clock), on
            # max-forwards, and on every spawn-time fail-closed reject; it is journal-only by default, so a
            # degraded worker was invisible. Route it to the operator DM (notify.py; value-free, the bus client owns auth).
            alert_ops=notify.wake_ops,
            # Flush a worker's suppressed-escalation tail at its exit, so a flapping-then-
            # quiet subject still DMs the operator its final 'N suppressed' count (else it's lost to the log alone).
            flush_ops=notify.flush_subject,
            # A row's publish["mr_notify_handle"] gets the MR link on open, verbatim.
            agent_dm=notify.dm,
            # Ladder-parked subjects survive restarts beside completed.json ("" means in-memory).
            repo_parked_path=(os.path.join(os.path.dirname(C.COMPLETED_PATH), "repo_parked.json")
                              if C.COMPLETED_PATH else None),
            # Continuous delivery: after a reviewer PASS, auto-merge Skip/Light-tier worker MRs (Full tier goes to an operator DM).
            # cd.on_review_verdict is a no-op unless CD_ENABLED; tier patterns hot-reload from cd-tier.json.
            # A reviewer BLOCK instead gets ONE informed re-review (redispatch) whose brief carries the first
            # reviewer's findings, then escalates to ops; retry_store makes the one-retry marker durable.
            on_mr_verdict=lambda mr, env, run_id: cd.on_review_verdict(
                mr, env, run_id, comment=poster.post_comment, dm_ops=notify.wake_ops,
                tier_cfg=self.config.data.get("cd-tier"),
                redispatch=self._cd_redispatch, retry_store=self.state),
            # The SAME hot-reloaded cd-tier config, read fresh at mr-review spawn time so the review-depth
            # tier (routing.resolve_mr_review_tier) sees a site's config/cd-tier.json additions too, not
            # just cd.on_review_verdict's post-verdict merge gate above (L3).
            cd_tier_cfg=lambda: self.config.data.get("cd-tier"),
            # A zulip chat key carries the BOT, not the account, so the spawn gate asks the bot map; the
            # chat worker has no bus identity, so the broker DMs its reply to the sender as the DMed bot.
            zulip_account=self.zulip_wake.account_for,
            chat_reply=self.zulip_wake.reply,
            # An account-less chat row: its spawn gate asks the bot map for the row itself.
            zulip_row_admits=self.zulip_wake.row_admits,
            # A COLD chat start gets the thread's last N DMs (bot map "history": N; default off).
            zulip_history=self.zulip_wake.history,
            # A COLD chat start ALSO gets a broker-prefetched file of the last 100 messages of that
            # thread (fixed cap, independent of the "history" N above): the worker Read/Greps it on demand
            # instead of running zbus itself.
            zulip_thread_lookback=self.zulip_wake.thread_lookback,
            # AUTO_MERGE_REPOS (default empty = off): merge a listed repo's worker MR once its pipeline passes.
            on_mr_opened=lambda opened, branch, tid, run_id: cd.on_mr_opened(
                opened, branch, tid, run_id, comment=poster.post_comment, dm_ops=notify.wake_ops),
        )
        self._rerun_seen = {}                 # (key, comment_id) to ts used for a rerun (TTL-pruned)
        if self.state:
            self._rerun_seen = {(key, cid): ts for key, cid, ts in self.state.get("rerun_seen", [])
                                if time.time() - ts < RERUN_SEEN_TTL_S}
        self._rerun_lock = threading.Lock()
        self.adapter.state_store = self.state
        self.places = self.adapter.places = Places(self.state)   # kind and repo of each subject's last run (access rules)
        self.adapter.results.attach(self.state)   # results an earlier process could not post are owed again
        from routing_overrides import OVERRIDES
        OVERRIDES.set_commit_canary_check(self.adapter.has_commit_canary)
        if self.state:
            self.adapter._repo_rerun = self.state.get("repo_rerun", {})
            self.adapter._comment_respawn_queue = self.state.get("comment_respawn", {})
            self.adapter._model_choice = self.state.get("model_choice", {})
        # Keep the existing race-safe stamp pruning and outbound run-event sink.
        self.coalescer = Coalescer(adapter=self.adapter,   # binds adapter.set_coalescer for R3 advertising
                                   on_close=self._cd_retry_close,
                                   completed_path=C.COMPLETED_PATH,   # dedup survives restarts
                                   row_of=self.route_stamps.get,
                                   emit=events.emit,
                                   slots=self.semaphore,
                                   state_store=self.state,
                                   held=lambda key: key in self._held_tickets,
                                   restore_row=lambda key, row: self.route_stamps.__setitem__(key, row))
        self.route_stamps.update(self.coalescer.restored_rows)
        if self.state:
            for key, pending in self.coalescer.pending.items():
                if not self.route_stamps.get(key):
                    for evt in reversed(pending["events"]):
                        row = self.router.classify(key, evt)
                        if row is not None:
                            self.route_stamps[key] = row
                            break
            self.coalescer._checkpoint()
        self._box_sessions = {}              # ref -> (Ticket, the box's session names or None), read together
        if fleet is None and self.state and self.state.get(fleet_launcher.STATE_KEY, {}):
            log.warning("fleet launcher: LAUNCHER_BACKEND is script, but the journal still holds starts on another box "
                        "that nobody follows now: %s. Set it back to fleet until they are over.",
                        ", ".join(sorted(self.state.get(fleet_launcher.STATE_KEY))))
        if fleet is not None:
            self.fleet_launches = fleet_launcher.FleetLauncher(
                *fleet, self.coalescer.lock, self.state, self._fleet_unwanted, self._fleet_finished,
                lambda text, subject: self.adapter._alert_ops(text, subject=subject))
        # R3: broker-owned island-liveness driver (couples the handshake to the worker turn-lifecycle +
        # force-closes wedged workers). Built here; started in main().
        self.liveness = LivenessDriver(
            self.coalescer, self.adapter,
            # WIRE THE LOUD SINK. Force-closing a wedged worker is a defect someone must hear
            # about, so route the driver's alert_ops to the operator DM (notify.py; value-free, the bus client owns auth).
            alert_ops=notify.wake_ops,
            # The progress timeout must stay ABOVE the turn hard-kill (resolve_progress_timeout floors it), else a wall_clock
            # raise leaves it below the hard-kill and force-closes healthy long turns.
            progress_timeout=resolve_progress_timeout(
                constraints.get("progress_timeout_s", 900),
                constraints.get("wall_clock_s", 600),
                constraints.get("wall_clock_by_capability")),
            period=C.TICK,
        )
        from runtime_settings import RuntimeSettings
        self.runtime_settings = RuntimeSettings(self)
        self.config.on_reload = self._apply_runtime_config

    def _apply_runtime_config(self):
        used = self.runtime_settings.apply(self.config.yaml)
        if self.runtime_settings.apply_constraints(self.config.data.get("constraints", {})) and used:
            site_env.SAVED.keep_copy()
        self.liveness.period = C.TICK
        self.zulip_wake.start()  # enabling either flag after startup must also start reconciliation

    def ingest(self, evt, internal=False, waiting=None):
        """Take in one event. `waiting` is its entry in _kept_events when it is taken in again."""
        if evt.get("source") == "mail":
            # Validate before durable admission, including while draining. Producer fields such as
            # task_id/doer/event_name must never become trusted routing or worker-brief metadata.
            try:
                valid_account = inbox_accounts.account_kind(evt.get("account")) == "mail"
            except inbox_accounts.UnknownInboxAccount:
                valid_account = False
            if (not valid_account or any(not isinstance(evt.get(k), str) for k in C.MAIL_REQUIRED_FIELDS)
                    or any(k in evt and not isinstance(evt[k], str) for k in C.MAIL_OPTIONAL_FIELDS)
                    or ("message_id" in evt and not evt["message_id"].strip())):
                self.rejected += 1
                return None
            evt = {k: evt[k] for k in ("source", "account") + C.MAIL_FIELDS if k in evt}
            evt["event_name"] = "mail.received"
        payload = {"event": evt, "internal": internal}
        # A comment handled as it arrives still fails closed on an unreadable ticket: most comments are on tickets
        # that are not the broker's. One that waited in the journal is kept there (_dispatch_queued).
        keep = evt.get("event_name") not in NON_TRIGGERING_EVENTS
        if self.state is None:
            def handle():
                if waiting is not None and not any(k is waiting for k in self._kept_events):
                    return None                       # dropped while its ticket was read (_drop_kept)
                if keep and self._keep_unread("event", payload):
                    if waiting is None and C.normalize(evt) in self._unread_since:   # else it was just given up
                        self._kept_events.append((evt, internal))
                    return C.normalize(evt)
                if waiting is None:
                    return self._ingest(evt, internal=internal)
                self._kept_current = waiting
                try:
                    return self._ingest(evt, internal=internal)
                finally:
                    self._kept_current = None
                    self._kept_events = [k for k in self._kept_events if k is not waiting]
            return self._with_ticket(lambda: self._needs_ticket("event", payload), handle)

        def blocked():
            return (self.state.get("draining", False) or self.state.head() or self.coalescer.recovery
                    or (self.coalescer.pending and C.normalize(evt) not in self.coalescer.pending))

        def need():
            self._state_ready()
            return None if blocked() else self._needs_ticket("event", payload)

        def admit():
            if not internal and _is_zulip_event(evt):
                return self._ingest(evt, internal=False)  # reject BEFORE durable admission
            wait = blocked()
            item_id = self.state.enqueue("event", payload)
            if wait or (keep and self._keep_unread("event", payload)):
                return C.normalize(evt)
            return self._dispatch_intake(item_id, "event", payload)
        return self._with_ticket(need, admit)

    # ---- ticket reads happen outside the scheduler lock: a slow tracker must not stop ticks and /health ----
    def _needs_ticket(self, kind, payload):
        """The ref of the ticket that handling this intake would read right now, or None. Caller holds
        coalescer.lock. Never raises: an event that can't be judged is left to its handling, which reports it."""
        try:
            key = self._intake_subject(kind, payload)
            ref = tickets.ref_from_key(key)
            if ref is None:
                return None
            if kind == "rerun":
                return None if key in self.coalescer.live or key in self.coalescer.pending else ref
            evt = payload["event"]
            if self._event_held(key, evt):
                return None                       # stopped by its hold label, whatever the ticket says
            if evt.get("event_name") not in NON_TRIGGERING_EVENTS:
                fresh = (time.time() - self._tfa_launched.get(key, 0) >= TFA_DEDUP_S
                         and not self._fleet_launching(key))
                return ref if fresh and self.router.classify(key, evt) == "tfa" else None
            if key in self.coalescer.live and key in self.route_stamps:
                return None                       # a comment on a running worker is only forwarded
            if not (routing.comment_respawn_enabled() or routing.repo_infer_comment_rerun_enabled()
                    or mention_handoff.enabled()):
                return None
            return ref if (routing.comment_forward_admissible(key, evt, lambda k: True)
                           and self.router.classify(key, evt) is None) else None
        except Exception as e:
            log.warning("intake: cannot tell if a ticket is needed: %s", e)
            return None

    def _with_ticket(self, need, handle):
        """Run handle() under coalescer.lock with the ticket it reads already fetched. The fetch runs with the lock
        released, so need() is asked again afterwards: the state may have moved on."""
        fetched = {}
        while True:
            with self.coalescer.lock:
                ref = need()
                if ref is None or ref in fetched:
                    with self._tickets_ready(fetched):
                        return handle()
            fetched[ref] = self._fetch_ticket(ref)

    @contextlib.contextmanager
    def _tickets_ready(self, fetched):
        """Caller holds coalescer.lock. Inside, _ticket answers from `fetched` (ref -> Ticket or None)."""
        prior, self._fetched_tickets = self._fetched_tickets, fetched
        try:
            yield
        finally:
            self._fetched_tickets = prior

    def _fetch_ticket(self, ref):
        """Read a ticket from its tracker; None when that fails (callers fail closed). Failed reads in a row are
        counted per ticket, so queued work asks for it again with a growing delay."""
        ticket = None
        try:
            t = self.adapter.tracker(ref)
            ticket = t.fetch(ref) if t is not None else None
        except Exception as e:
            log.warning("ticket fetch failed ref=%s: %s", ref, e)
        # An event of the launcher's row also needs to know what runs on the other box, and waits like for a ticket.
        ask_box = (self.fleet_launches is not None and ticket is not None and not self._closed_or_held(ticket)
                   and not self.router.left_row(ref, "tfa", ticket))
        names = self.fleet_launches.sessions() if ask_box else None
        with self.coalescer.lock:
            self._box_sessions.pop(ref, None)
            if ask_box:
                self._box_sessions[ref] = (ticket, names)
            if ticket is not None and not (ask_box and names is None):
                self._forget_unread(ref)
            else:
                fails = self._unread_tickets.get(ref, (0, 0))[0] + 1
                self._unread_tickets[ref] = (fails, time.time() + C.unread_delay(fails))
        return ticket

    def _awaiting_ticket(self, ref):
        """Is this ticket's next read still held back after a failed one? Not for a read made for this very pass:
        its outcome, also a failed one, is still to be handled."""
        return ref not in self._fetched_tickets and time.time() < self._unread_tickets.get(ref, (0, 0))[1]

    def _keep_unread(self, kind, payload):
        """True when this intake needs a ticket that was just read without success: the caller keeps the intake for
        a later try and starts nothing. Ops hears of it once. After C.UNREAD_MAX_AGE without a good read, everything
        kept for the ticket is dropped here instead. The same when it starts an agent on another box, and that box
        could not be asked. Caller holds coalescer.lock."""
        ref = self._needs_ticket(kind, payload)
        if ref is None or ref not in self._fetched_tickets:
            return False
        ticket = self._ticket(ref)
        if ticket is not None and (kind != "event" or payload["event"].get("event_name") in NON_TRIGGERING_EVENTS
                                   or not self._box_silent(ref, ticket)):
            return False
        now = time.time()
        if ref not in self._unread_since:
            self._unread_since[ref] = now
            self._save_unread_since()
        elif now - self._unread_since[ref] >= C.UNREAD_MAX_AGE:
            log.warning("intake DROP: ticket %s was unreadable for %d hours, its events are dropped", ref,
                        C.UNREAD_MAX_AGE // 3600)
            self._drop_kept(ref, ("event", "rerun"))
            if ticket is not None:
                self._not_started(ref, "the box for it could not be asked for %d hours" % (C.UNREAD_MAX_AGE // 3600))
            return True
        fails, _at = self._unread_tickets.get(ref, (1, 0))
        what = ref if ticket is None else f"the box that would run the agent for {ref}"
        log.warning("intake: %s could not be read (failed reads: %d) -> event kept, tried again in %ds",
                    f"ticket {ref}" if ticket is None else what, fails, C.unread_delay(fails))
        if ref not in self._unread_told:
            # A silent box gets one alert, not one per ticket. None: it was only busy with another ticket's question.
            alert = True if ticket is None else self.fleet_launches.outage_alert()
            if alert is not None:
                self._unread_told.add(ref)
            if alert:
                more = "" if ticket is None else " Other tickets for that box wait too, without an alert of their own."
                threading.Thread(target=self._alert_unread, args=(ref, what, more), name="unread-ticket-alert",
                                 daemon=True).start()
        return True

    def _box_silent(self, ref, ticket):
        """Was the other box asked together with this very read of the ticket, without an answer?"""
        read, names = self._box_sessions.get(ref, (None, None))
        return read is ticket and names is None

    def _save_unread_since(self):
        if self.state:
            self.state.put("unread_since", self._unread_since)

    def _forget_unread(self, ref):
        """The ticket was read, or nothing waits for it any more: a later failed read counts from the start."""
        self._unread_tickets.pop(ref, None)
        self._unread_told.discard(ref)
        if self._unread_since.pop(ref, None) is not None:
            self._save_unread_since()

    def _drop_kept(self, key, kinds=("event",), left_row=None):
        """Drop the intake waiting for this ticket. While a row is being handled, only what came before it, and with
        `left_row` also later events that name that route: a read just showed that the ticket is not there any more.
        Caller holds coalescer.lock. Returns how many were dropped."""
        def stale(evt):
            return left_row is not None and self.router.signal_row(key, evt) == left_row
        before = next((n for n, k in enumerate(self._kept_events) if k is self._kept_current), len(self._kept_events))
        stay = [k for n, k in enumerate(self._kept_events) if C.normalize(k[0]) != key or k is self._kept_current
                or (n > before and not stale(k[0]))]
        dropped, self._kept_events = len(self._kept_events) - len(stay), stay
        if self.state:
            current = self.state.status()["dispatching_ids"]
            for item_id, kind, payload, _arrived in self.state.queued(limit=-1):
                if (kind in kinds and self._intake_subject(kind, payload) == key
                        and (not current or item_id < current[0] or (kind == "event" and stale(payload["event"])))):
                    self.state.finish(item_id)
                    dropped += 1
        self._forget_unread(key)
        return dropped

    def _alert_unread(self, ref, what, more=""):
        try:
            self.adapter._alert_ops(f"{what} could not be read, so nothing was started for it. Its event is kept and "
                                    f"tried again.{more}", subject=f"abort:{ref}")
        except Exception as e:
            log.warning("unread ticket alert for %s failed: %s", ref, e)

    def _retry_kept_events(self):
        """Without a journal, kept events wait in memory: take in again those whose ticket is due for a read."""
        with self.coalescer.lock:
            due = [k for k in self._kept_events if not self._awaiting_ticket(C.normalize(k[0]))]
        for entry in due:                    # each keeps its place until handled, so a newer event can still drop it
            self.ingest(entry[0], internal=entry[1], waiting=entry)

    def _fifo_row(self, rows):
        """The oldest queued (kind, payload, ...) that is not waiting for an unreadable ticket, or None: one ticket
        nobody can read must not hold up the others."""
        return next((r for r in rows if not self._awaiting_ticket(self._needs_ticket(r[0], r[1]))), None)

    def _fifo_blocked(self):
        """FIFO: a subject already taken in goes first, unless it only waits for its ticket to become readable."""
        return any(not C.set_aside(p) for p in self.coalescer.pending.values())

    def _fetch_queued_tickets(self):
        """The tickets this tick's queued intake reads, fetched before tick() takes the lock."""
        if self.state is None:
            return {}
        with self.coalescer.lock:
            if (self.state.error or self.state.get("draining", False) or self.coalescer.recovery
                    or self.state.status()["dispatching"]):
                return {}
            rows = [(kind, payload) for _, kind, payload, _ in self.state.queued(limit=-1)]
            if not C.reviews_first():          # FIFO handles the head, and what belongs to a subject it already took
                chosen = {*self.coalescer.pending, self.semaphore.front}
                head = None if self._fifo_blocked() else self._fifo_row(rows)
                rows = [r for r in rows if self._intake_subject(*r) in chosen or r is head]
            refs = {self._needs_ticket(*r): None for r in rows}     # ordered, each ticket once
            refs = [ref for ref in refs if ref is not None and not self._awaiting_ticket(ref)]
        return {ref: self._fetch_ticket(ref) for ref in refs}

    def _dispatch_queued(self, item_id, kind, payload):
        """Handle one queued row inside tick(). False when it needs a ticket this tick did not fetch (it arrived, or
        its worker closed, during the fetch): tick() then stops there, and the next one fetches it. A row whose
        ticket could not be read stays queued, and the rows behind it go on."""
        if not self.state.is_queued(item_id):
            return True                       # dropped by a row handled earlier in this pass (_drop_kept)
        ref = self._needs_ticket(kind, payload)
        if ref is not None and ref not in self._fetched_tickets:
            return self._awaiting_ticket(ref)
        if self._keep_unread(kind, payload):
            return True
        if self._unread_since.pop(self._intake_subject(kind, payload), None) is not None:
            self._save_unread_since()         # handled without a read (a worker is live now): it waits no longer
        self._dispatch_intake(item_id, kind, payload)
        return True

    def _state_ready(self):
        if self.state and self.state.error:
            self.semaphore.defer(self.semaphore.front)
            raise StateError(self.state.error)

    def set_drain(self, enabled):
        if self.state is None:
            raise StateError("configure BROKER_STATE_PATH or COMPLETED_PATH for durable drain")
        with self.coalescer.lock:
            self._state_ready()
            if not enabled and self._canary_active:
                raise StateError("cannot lift drain while a release canary is active")
            with self.state.atomic():
                self.restart.by_hand(enabled)
                self.coalescer.set_drain(enabled, self.adapter.unstarted_keys())
            if enabled:
                self.semaphore.defer(self.semaphore.front)
            log.info("DRAIN enabled=%s", enabled)
            return self.drain_status()

    def start_canary(self, body):
        """Operator-only one-shot admission. No event fields or ticket labels grant this exception."""
        if isinstance(body, dict) and "repo" in body:
            return 400, {"ok": False, "error": "canary uses configured ANSIBLE_REPO only; do not supply repo"}
        commit = isinstance(body, dict) and body.get("commit") is True
        fields = {"canary", "request_id", "commit", "harness"} if commit else {"canary", "request_id"}
        if (not isinstance(body, dict) or set(body) != fields
                or (commit and body.get("harness") not in ("cc", "codex"))
                or body.get("canary") is not True):
            return 400, {"ok": False, "error": "expected canary=true, request_id UUID, optionally commit=true and harness=cc/codex"}
        repo = routing._READ_ROW.repo
        request_id = body["request_id"]
        try:
            valid_id = isinstance(request_id, str) and str(uuid.UUID(request_id)) == request_id
        except ValueError:
            valid_id = False
        if not valid_id:
            return 400, {"ok": False, "error": "request_id must be a canonical UUID"}
        if self.state is None:
            return 503, {"ok": False, "error": "canary requires a durable broker journal"}
        with self.coalescer.lock:
            self._state_ready()
            results = self.state.get("canary_results", {})
            if request_id in results:
                old = results[request_id]
                if (old["repo"] != repo or old.get("commit", False) != commit
                        or (commit and old.get("harness") != body["harness"])):
                    return 409, {"ok": False, "error": "request_id already belongs to a different probe"}
                return 200, {"ok": True, "canary": results[request_id]}
            if (not self.state.get("draining", False) or self._canary_active or self.coalescer.live
                    or self.adapter.unstarted_keys() or self.coalescer.recovery or self.state.status()["dispatching"]):
                return 409, {"ok": False, "error": "canary requires drain on and no live, starting or recovery work"}
            try:
                route = self.adapter.canary_route(repo, body["harness"]) if commit else self.adapter.canary_route(repo)
            except ValueError as e:
                return 400, {"ok": False, "error": str(e)}
            result = {"request_id": request_id, "repo": repo, "completed": False,
                      "session_id": None, "turn_count": 0, "gate_decisions": None, "gate_stops": None,
                      "requested_at": time.time(),
                      "started_at": None, "finished_at": None, "error": None}
            if commit:
                result.update(commit=True, harness=body["harness"], commit_sha=None, version=None)
            results[request_id] = result
            self.state.put("canary_results", results)  # commit BEFORE a thread can launch anything
            self._canary_active = True

            def report(out):
                with self.coalescer.lock:
                    saved = self.state.get("canary_results", {})
                    saved[request_id] = {**result, **out}
                    self.state.put("canary_results", saved)
                    self._canary_active = False

            thread = threading.Thread(target=self.adapter.run_canary,
                                      args=(request_id, repo, route, report),
                                      kwargs={"commit": True} if commit else {},
                                      name="release-canary", daemon=True)
            try:
                thread.start()
            except RuntimeError:
                report({"finished_at": time.time(), "error": "canary thread could not start"})
                return 503, {"ok": False, "error": "canary thread could not start"}
            log.info("canary: admitted request=%s caller=%s", request_id, _safe(RERUN_CALLER))
            return 202, {"ok": True, "canary": result}

    def canary_result(self, request_id):
        with self.coalescer.lock:
            self._state_ready()
            result = self.state.get("canary_results", {}).get(request_id) if self.state else None
            if result is None:
                return 404, {"ok": False, "error": "unknown canary request_id"}
            return 200, {"ok": True, "canary": result}

    @staticmethod
    def _intake_subject(kind, payload):
        return (tickets.vikunja_ref(payload.get("task_id")) if kind == "rerun"
                else C.normalize(payload.get("event") or {}))

    def move_to_front(self, key, caller=None):
        """One-shot ordering only: never creates work, preempts a turn or bypasses safety guards."""
        if not isinstance(key, str) or not dash._RUN_KEY_RE.fullmatch(key):
            return 400, {"ok": False, "error": "bad subject key"}
        with self.coalescer.lock:
            self._state_ready()
            live = self.coalescer.live.get(key)
            pending = key in self.coalescer.pending and (not live or live["state"] == "parking")
            queued = not live and self.state and any(
                self._intake_subject(kind, payload) == key
                for _, kind, payload, _ in self.state.queued(limit=-1))
            reserve = bool(pending and not live and not self.coalescer.recovery
                           and (not self.state or not (self.state.get("draining", False)
                                or self.state.status()["dispatching"]))
                           and time.time() >= self.coalescer.pending[key]["spawn_at"]
                           and not self.coalescer._row_capped(key))
            moved = self.semaphore.promote(key, pending=bool(pending or queued), reserve=reserve)
            log.info("MOVE-TO-FRONT key=%s caller=%s result=%s ts=%d", _safe(key, 512),
                     _safe(caller or RERUN_CALLER, 80), "selected" if moved else "not-waiting", int(time.time()))
            if not moved:
                return 409, {"ok": False, "error": "subject is not pending or waiting for a worker slot"}
            return 200, {"ok": True, "subject_key": key, "next": True}

    def drain_status(self):
        with self.coalescer.lock:
            unstarted = self.adapter.unstarted_keys() & self.coalescer.live.keys()
            starting = sum(self.coalescer.live[k]["state"] != "parking" for k in unstarted)
            parking = sum(w["state"] == "parking" for w in self.coalescer.live.values())
            running = len(self.coalescer.live) - starting - parking + int(self._canary_active)
            out = self.state.status() if self.state else {"enabled": False, "durable": False,
                                                         "queued": 0, "dispatching": 0, "error": None}
            return {**out, "recovery_required": len(self.coalescer.recovery),
                    "recovery_subjects": sorted(self.coalescer.recovery),
                    "pending": len(self.coalescer.pending), "live_workers": running,
                    "starting": starting,
                    "parked": len(self.coalescer.pending) if out["enabled"] else parking,
                    "idle": running == 0,
                    "detached_tfas_tracked": False}

    def reconcile_recovery(self, subject_key, decision, note="", caller=None):
        """Owner-facing settle of ONE durable `recovery` entry (an ambiguous prior launch). Returns
        (http_code, body). Caller auth is checked by the Handler BEFORE this runs. This is the supported
        in-band exit for the state a restart leaves behind: while ANY recovery entry exists, intake, the
        spawn tick and /rerun all refuse, so the whole broker is blocked with only a hand-edit of the SQLite
        journal as an exit. It is an explicit DECISION, never an automatic clear.

          * decision "retry"   - re-arm the retained intent as a fresh pending spawn (the owner established
                                 the prior launch did not take effect, or accepts a duplicate).
          * decision "abandon" - drop the intent and mark the subject completed (the owner established the
                                 effect occurred / will not be retried); it never re-spawns on its own.

        Audited: one RECONCILE-REQ line per accepted-auth request (key, caller, decision, result, ts). A
        missing/unknown subject settles nothing and leaves the guard intact. A non-string `note` is rejected
        with 400 BEFORE any mutation, so a bad note can never half-settle a recovery entry (see
        `coalescer.normalize_note`). Requires the same durable journal as /drain: without it there is no
        recovery state to reconcile, and this returns 503."""
        caller = caller or RERUN_CALLER
        def audit(result, outcome="-"):
            log.info("RECONCILE-REQ key=%s caller=%s decision=%s result=%s outcome=%s ts=%d",
                     _safe(subject_key, 120), _safe(caller, 80), _safe(decision, 16), result, outcome, int(time.time()))
        note = C.normalize_note(note)           # validate + sanitize BEFORE any state moves
        if note is None:
            audit("refused-bad-note")
            return 400, {"ok": False, "error": "note must be a string"}
        if self.state is None:
            audit("refused-no-durable-journal")
            return 503, {"ok": False, "error": "durable journal not configured; no recovery state to reconcile"}
        with self.coalescer.lock:
            self._state_ready()
            settled, outcome = self.coalescer.reconcile_recovery(subject_key, decision, note)
            if settled and decision == "retry":
                # Restore the row stamp for the re-armed spawn, mirroring a restart's restore_rows.
                row = self.coalescer.pending.get(subject_key, {}).get("row")
                if row and not self.route_stamps.get(subject_key):
                    self.route_stamps[subject_key] = row
        if not settled:
            # Only the two no-op outcomes reach here: normalize_note already refused a non-string `note`
            # (400) before the lock, so neither path can clear recovery.
            audit("refused-" + outcome, outcome)
            return (409 if outcome == "unknown-subject" else 400), {
                "ok": False, "error": "no recovery entry for that subject" if outcome == "unknown-subject"
                else "decision must be 'retry' or 'abandon'"}
        audit("settled", outcome)
        return 200, {"ok": True, "subject_key": subject_key, "decision": decision, "outcome": outcome,
                     **self.drain_status()}

    def reconcile_intake(self, item_id, decision, note="", caller=None):
        """Settle ONE stuck intake row (its handling raised, or the broker stopped in the middle of it) by explicit
        owner decision. Returns (http_code, body); the Handler checked the caller. While such a row exists nothing
        is dispatched.

          * "retry"   - handle the event again, from its old place in the queue.
          * "abandon" - delete the event.

        Audited like reconcile_recovery: one RECONCILE-REQ line per request, and a refusal changes nothing. When
        the exception happened in this process, settling also lifts the hold it left, so no restart is needed. A
        journal I/O error still needs one."""
        caller = caller or RERUN_CALLER
        clean = C.normalize_note(note)

        def audit(result, key="-"):
            log.info("RECONCILE-REQ intake=%s key=%s caller=%s decision=%s result=%s note=%s ts=%d",
                     _safe(item_id, 20), _safe(key, 120), _safe(caller, 80), _safe(decision, 16), result, clean or "-",
                     int(time.time()))

        def refuse(code, result, error):
            audit(result)
            return code, {"ok": False, "error": error}
        if clean is None:
            return refuse(400, "refused-bad-note", "note must be a string")
        if type(item_id) is not int or not 0 < item_id < 2 ** 63:
            return refuse(400, "refused-bad-id", "intake_id must be a positive integer")
        if decision not in ("retry", "abandon"):
            return refuse(400, "refused-bad-decision", "decision must be 'retry' or 'abandon'")
        if self.state is None:
            return refuse(503, "refused-no-durable-journal", "durable journal not configured; no intake to reconcile")
        with self.coalescer.lock:
            if self.state.error != STUCK_INTAKE:
                self._state_ready()
            settled = self.state.settle(item_id, decision)
            if settled is None:
                return refuse(409, "refused-not-stuck", "no stuck intake row with that id")
            if self.state.error == STUCK_INTAKE:
                self._reload_from_journal()
                self.state.error = None
            self._stuck_alerts.pop(item_id, None)
            try:
                key = self._intake_subject(*settled)
            except Exception:                 # the payload may be the very thing that could not be handled
                key = None
            audit("settled", key)
            return 200, {"ok": True, "intake_id": item_id, "subject_key": key, "decision": decision,
                         "outcome": "re-queued" if decision == "retry" else "abandoned", **self.drain_status()}

    def _reload_from_journal(self):
        """Caller holds coalescer.lock. A failed intake's transaction rolled back, but not what it changed in
        memory: take every value intake writes from the journal again, as a restart would."""
        rows = self.coalescer.reload_from_journal()
        known = self.coalescer.live.keys() | self.coalescer.pending.keys() | self.coalescer.recovery.keys()
        for key in list(self.route_stamps):
            if key not in known:
                self.route_stamps.pop(key, None)
        for key, row in rows.items():
            if row:
                self.route_stamps.setdefault(key, row)
        self._held_tickets = set(self.state.get("held_tickets", []))
        self._unread_since = self.state.get("unread_since", {})
        self._tfa_launched = self.state.get("tfa_launched", {})
        with self._rerun_lock:
            self._rerun_seen = {(key, cid): ts for key, cid, ts in self.state.get("rerun_seen", [])}
        self.adapter._repo_rerun = self.state.get("repo_rerun", {})
        self.adapter._comment_respawn_queue = self.state.get("comment_respawn", {})
        self.adapter._model_choice = self.state.get("model_choice", {})
        self.mention_handoff.reload()
        if self.fleet_launches is not None:
            self.fleet_launches.reload()

    def _alert_stuck_intake(self):
        """Tell ops about each stuck intake row, once. An alert that was not delivered is repeated with a growing
        delay. Works while dispatch is halted and after a restart. The send runs in its own thread."""
        if self.state is None:
            return
        with self.coalescer.lock:             # intake is only "dispatching" outside this lock when it is stuck
            try:
                ids = self.state.status()["dispatching_ids"]
            except StateError:
                return                        # an unreadable journal is reported by the caller's own check
            self._stuck_alerts = {i: v for i, v in self._stuck_alerts.items() if i in ids}
            now = time.time()
            due = [i for i in ids if (v := self._stuck_alerts.get(i, (0, 0))) is not None and v[1] <= now]
            if not due or (self._stuck_alert_thread is not None and self._stuck_alert_thread.is_alive()):
                return
            self._stuck_alert_thread = threading.Thread(target=self._send_stuck_alerts, args=(due,),
                                                        name="stuck-intake-alert", daemon=True)
            self._stuck_alert_thread.start()

    def _send_stuck_alerts(self, ids):
        for item_id in ids:
            try:
                sent = notify.delivered(self.adapter._alert_ops(
                    f"intake row {item_id} is stuck: handling its event failed or was cut off. The broker starts "
                    "NOTHING until it is settled. Check whether the event took effect, then POST /reconcile "
                    f'{{"intake_id": {item_id}, "decision": "retry" or "abandon"}}.', subject=f"intake:{item_id}"))
            except Exception as e:
                log.warning("stuck intake: alert for row %s raised: %s", item_id, e)
                sent = False
            with self.coalescer.lock:
                tries = (self._stuck_alerts.get(item_id) or (0, 0))[0] + 1
                delay = C.TRY_NOTICE_BACKOFF[min(tries, len(C.TRY_NOTICE_BACKOFF)) - 1]
                self._stuck_alerts[item_id] = None if sent else (tries, time.time() + delay)

    def _report_failure(self, ref, body, alert):
        """Comment a known failure on its ticket (journaled, retried) and alert ops. Runs in its own thread: the
        caller holds the scheduler lock and an open journal transaction."""
        self.notice_thread = threading.Thread(target=self._send_failure, args=(ref, body, alert),
                                              name="failure-notice", daemon=True)
        self.notice_thread.start()

    def _send_failure(self, ref, body, alert):
        try:
            if ref is not None:
                self.adapter._post_result(ref, body, uuid.uuid4().hex)
            self.adapter._alert_ops(alert, subject=ref)
        except Exception as e:
            log.warning("failure notice for %s failed: %s", ref, e)

    def _note_handoff_failure(self, task_id):
        ref = tickets.vikunja_ref(task_id)
        self._report_failure(
            ref, "<p><b>The mention did not hand over this ticket:</b> assigning it failed. Assign it by hand, or "
                 "mention the bot again.</p>",
            f"mention handoff on {ref}: the assignment failed, so no worker starts. Assign the ticket by hand.")

    def tick(self):
        self.adapter.results.tick()          # finished work: due in a drain or a held scheduler too
        if self.fleet_launches is not None:
            self.fleet_launches.tick()
        self._alert_stuck_intake()
        self._retry_kept_events()
        self.adapter.recheck_logins()
        if self._schedule() is False:        # stopped at a row whose ticket wasn't fetched: once more, with it
            self._schedule()
        self._cd_retry_send_owed()
        if self.state:
            connections.keep(self.state)
        self.restart.tick()

    def _schedule(self):
        """One scheduling pass. False when it stopped at a queued row whose ticket is still to be fetched."""
        fetched = self._fetch_queued_tickets()
        with self.coalescer.lock, self._tickets_ready(fetched):
            self._state_ready()
            if self.state and self.state.status()["dispatching"]:
                # Out-of-order handoffs can leave a claimed row BEHIND a queued head after a crash.
                # Any ambiguous intake must stop replay and spawning, not just a claimed head.
                self.semaphore.defer(self.semaphore.front)
                return
            # Keep owed re-review delivery and scheduling in the same admission critical section:
            # retirement cannot open a gap in which new work overtakes the deferred BLOCK round.
            self._cd_retry_recover(send=False)
            self._state_ready()
            front = self.semaphore.front
            if self.state and front:
                if self.state.get("draining", False) or self.coalescer.recovery:
                    self.semaphore.defer(front)
                    return
                # An explicit selection may cross the intake/pending boundary even in FIFO mode.
                # Normal intake authorization and the atomic intent handoff still run unchanged.
                for item_id, kind, payload, _ in self.state.queued(limit=-1):
                    if self._intake_subject(kind, payload) == front and front not in self.coalescer.live:
                        if not self._dispatch_queued(item_id, kind, payload):
                            return False
                if front not in self.coalescer.pending and front not in self.coalescer.live:
                    self.semaphore.discard(front)
            if self.state and C.reviews_first():
                if self.state.get("draining", False) or self.coalescer.recovery:
                    return
                # Admit a finite snapshot before choosing workers. Leaving reviews behind a capped
                # pending ticket in durable intake made coalescer priority ineffective. Each handoff
                # still commits intent and queue removal atomically through the existing path.
                for item_id, kind, payload, _arrived in self.state.queued(limit=-1):
                    if not self._dispatch_queued(item_id, kind, payload):
                        return False          # before any spawn: a hold may be queued behind this row
                self.coalescer.tick()
                return
            if self.state and site_env.CONFIG.get("hold_labels", ["blocked"]):
                if not self.state.get("draining", False) and not self.coalescer.recovery:
                    # FIFO orders new subjects, not updates to an already-admitted burst. A hold
                    # queued behind unrelated intake must cancel debounce BEFORE the spawn tick.
                    # Replay all snapshots for those subjects in order (including releases), using
                    # the normal atomic handoff; never inspect only the last/held snapshot.
                    pending = set(self.coalescer.pending)
                    for item_id, kind, payload, _arrived in self.state.queued(limit=-1):
                        if kind == "event" and payload["event"].get("source") == "vikunja" \
                                and self._intake_subject(kind, payload) in pending:
                            if not self._dispatch_queued(item_id, kind, payload):
                                return False  # same reason as above
            self.coalescer.tick()
            if not self.state or self.state.get("draining", False) or self._fifo_blocked() \
                    or self.coalescer.recovery:
                return
            head = self._fifo_row([(kind, payload, item_id)
                                   for item_id, kind, payload, _arrived in self.state.queued(limit=-1)])
            if head is None:
                return
            kind, payload, item_id = head
            return self._dispatch_queued(item_id, kind, payload)

    def _dispatch_intake(self, item_id, kind, payload):
        # Both immediate and dequeued intake commit intent BEFORE any external effect.
        # Caller holds coalescer.lock. Never nest the claim inside the dispatch transaction.
        self.state.claim(item_id)
        try:
            with self.state.atomic():
                if kind == "event":
                    result = self._ingest(payload["event"], internal=payload["internal"])
                elif kind == "rerun":
                    result = self._ops_rerun(payload["task_id"], payload["note"], payload.get("caller"),
                                             payload.get("model"), payload.get("reset_tries") is True,
                                             payload.get("try_limit"))
                    code, body = result
                    if code not in (200, 400, 409):
                        raise StateError("unexpected durable rerun outcome")
                    # 400/409 are known pre-effect refusals, not ambiguous dispatches.
                    # Keep the latest bounded receipt atomically with terminal queue removal.
                    self.state.put("last_rerun_result", {"queue_id": item_id, "status": code, "result": body})
                else:
                    raise StateError("unknown durable intake kind")
                self.state.finish(item_id)  # atomic with pending/context and known outcome receipts
                return result
        except BaseException:
            # Rollback may leave changed in-memory pending/context; no more dispatch in this process.
            # reconcile_intake lifts this one; a journal I/O error, set by the store itself, stays.
            self.state.error = self.state.error or STUCK_INTAKE
            raise

    def _ingest(self, evt, internal=False):
        if evt.get("source") != "mr" or evt.get("event_name") != "mr.note":
            return self._ingest_event(evt, internal=internal)
        # Count NOTES, not webhook attempts or worker spawns. Hold the scheduler lock through admission,
        # so concurrent notes cannot exceed the cap or spawn a second worker. In journal mode this is
        # inside _dispatch_item's queue -> pending transaction, including the delivery receipt.
        with self.coalescer.lock:
            if not routing.mr_note_allowed(evt):
                return None
            receipts = self.state.get("mr_iterations", {}) if self.state else self._mr_iterations
            key = C.normalize(evt)
            seen = receipts.get(key, [])
            if evt["comment_id"] in seen or len(seen) >= routing.mr_iteration_max():
                return None
            # Only the broker's publication event binds an MR to its originating ticket/issue.
            # Never infer that identity or its requirements from editable note/description text.
            tasks = self.state.get("mr_tasks", {}) if self.state else self._mr_tasks
            issues = self.state.get("mr_issues", {}) if self.state else self._mr_issues
            mr_key = f"mr:{evt['project']}!{evt['mr_iid']}"
            admitted = self._ingest_event({**evt, "task_id": tasks.get(mr_key),
                                           "issue": issues.get(mr_key),
                                           "iteration": len(seen) + 1}, internal=internal)
            if admitted is not None:
                receipts = {**receipts, key: [*seen, evt["comment_id"]]}
                if self.state:
                    self.state.put("mr_iterations", receipts)
                else:
                    self._mr_iterations = receipts
            return admitted

    def _event_held(self, key, evt):
        """Does a hold label stop this event? Reads only; _hold_ticket records the answer."""
        if evt.get("source") != "vikunja" or not site_env.CONFIG.get("hold_labels", ["blocked"]):
            return False
        if "labels" in evt or "label_ids" in evt:
            return site_env.has_hold_label(evt.get("labels"), evt.get("label_ids"))
        return key in self._held_tickets

    def _hold_ticket(self, key, evt):
        """Stop held Vikunja intake before any launch path, including the interactive TFA row.

        Label removal needs no special dispatch: its assigned task snapshot goes through the ordinary
        echo guard, router and coalescer below. Remember a hold across sparse updates and restarts;
        only an explicit label snapshot can release it. An already-running worker is not cancelled.
        Caller holds coalescer.lock, so a hold arriving during debounce cannot race the spawn tick.
        """
        if evt.get("source") != "vikunja" or not site_env.CONFIG.get("hold_labels", ["blocked"]):
            return False
        was_held = key in self._held_tickets
        held = self._event_held(key, evt)
        if held != was_held:
            if held:
                self._held_tickets.add(key)
                log.info("hold: key=%s held by hold_labels; no dispatch", key)
            else:
                self._held_tickets.discard(key)
            if self.state:
                self.state.put("held_tickets", sorted(self._held_tickets))
        if held:
            self._drop_kept(key)            # an older snapshot without the label must not release the hold later
        if held and key in self.coalescer.pending:
            self.coalescer.pending.pop(key)
            self.coalescer._save_pending()
            self.semaphore.discard(key)
            if key not in self.coalescer.live:
                self.route_stamps.pop(key, None)
        return held

    def _ingest_event(self, evt, internal=False):
        with self.coalescer.lock:
            if self._hold_ticket(C.normalize(evt), evt):
                return None
            return self._ingest_unheld_event(evt, internal=internal)

    def _ingest_unheld_event(self, evt, internal=False):
        """HMAC already checked at the Handler. Pipeline: echo-guard, then the allowlist reject and
        route-stamp, then coalescer.on_event. echo-guard and classify run BEFORE on_event so the coalescer's island
        (the lock + state handoff in on_event/tick) stays verbatim, EXCEPT one FORWARD_ONLY
        branch inside on_event's locked block (the race-safe comment liveness re-check; `state` is still
        the sole sync token).

        A zulip-source event is admitted ONLY with internal=True, i.e. from
        zulip_wake after its guards ran (1:1 human DM, allowlisted sender, flags on). Every other caller, whether POST
        /event, /webhooks/gitlab, the MR re-ingest (emit_event), is refused here, so a signed-but-crafted body can
        never skip those guards. Later paths (forward / rerun / re-arm buffers) only replay events that already
        passed this gate."""
        if not internal and _is_zulip_event(evt):
            self.rejected += 1
            log.warning("INGEST REJECT (zulip): source=zulip is internal-only (zulip_wake) -> dropped (total=%d)",
                        self.rejected)
            return None
        key = C.normalize(evt)
        if connections.off(key.partition(":")[0]):
            self.rejected += 1
            log.info("INGEST REJECT: the connection of key=%s is removed (total=%d)", key, self.rejected)
            return None
        evt.pop("ref", None)                  # the ref is derived from the key, never taken from the body
        ref = tickets.ref_from_key(key)
        if ref is not None:
            evt["ref"] = ref
        kept = self.echo_guard.filter(evt)
        if kept is None:
            return None                       # dropped worker echo
        connections.came(str(evt.get("source") or "").lower())
        self._repo_parked_prune(key, kept)
        row = self.router.classify(key, kept)  # decide the row on the RAW event (signal present)
        if row is None:
            if self._repo_comment_rerun(key, kept):
                return None                   # human comment on a ladder-parked ticket: rerun
            if self._comment_respawn(key, kept):
                return None                   # human comment on a spun-down ticket: respawn
            if mention_handoff.enabled():
                handoff = (self.mention_handoff.maybe(key, kept, synchronous=True) if self.state
                           else self.mention_handoff.maybe(key, kept))
                if handoff is not None:
                    return None               # durable mode waits for a known assignment outcome
            self.rejected += 1
            log.info("INGEST REJECT (allowlist): key=%s is not a known row -> dropped (total=%d)",
                     key, self.rejected)
            return None                       # allowlist reject: only known rows are admitted
        return self._dispatch(key, row, kept)

    def _dispatch(self, key, row, evt):
        """The one way from intake to work, for every route: events, comments that start a worker again, reruns.
        A kept event never outlives a newer one for the same ticket: replayed later, it would join the newer
        event's worker through the stamp, and its doer would count as the one who assigned the ticket."""
        with self.coalescer.lock:
            dropped = self._drop_kept(key)
            if dropped:
                log.info("intake: key=%s: %d older kept event(s) dropped, a newer one is dispatched", key, dropped)
            return self._dispatch_to_row(key, row, evt)

    def _dispatch_to_row(self, key, row, evt):
        # @fleet: the "tfa" domain is a FULL interactive TFA, launched OUTSIDE the coalescer:
        # the broker shells out to spawn.sh (real tmux agent, attachable in-pane), never a claude -p worker.
        # NB: classify() returns the DOMAIN STRING (not a Route), so compare the string.
        if row == "tfa":
            return self._launch_tfa(key, evt)
        # Stamp at ingest, threaded through to route(). NEVER for a forward-only comment:
        # it only REUSES an existing stamp; re-writing it could resurrect the stamp of a subject that closed
        # between classify and on_event (on_close popped it), and a stale stamp re-admits later signal-less
        # events through DEDUP-CLEAR and a spawn.
        if evt.get("event_name") not in NON_TRIGGERING_EVENTS:
            self.route_stamps[key] = row
        return self.coalescer.on_event(evt)

    def _worker_event(self, evt):
        """An iteration's new head needs a fresh review, not a forward into an older reviewer."""
        if (evt.get("source") == "mr" and evt.get("event_name") == "mr.opened"
                and evt.get("project") and evt.get("mr_iid") is not None
                and (evt.get("task_id") is not None or evt.get("issue"))):
            # Persist before review delivery: a later human note has only project/MR metadata,
            # and must retain its source requirements after restart or a completed first review.
            with self.coalescer.lock:
                if self.state:
                    with self.state.atomic():
                        for field, store in (("task_id", "mr_tasks"), ("issue", "mr_issues")):
                            if evt.get(field) is not None:
                                origins = self.state.get(store, {})
                                origins[f"mr:{evt['project']}!{evt['mr_iid']}"] = evt[field]
                                self.state.put(store, origins)
                else:
                    if evt.get("task_id") is not None:
                        self._mr_tasks[f"mr:{evt['project']}!{evt['mr_iid']}"] = evt["task_id"]
                    if evt.get("issue") is not None:
                        self._mr_issues[f"mr:{evt['project']}!{evt['mr_iid']}"] = evt["issue"]
        if (evt.get("source") == "mr" and evt.get("event_name") == "mr.opened"
                and (evt.get("iteration") or evt.get("review_refresh"))):
            return self._queue_mr_review(evt)
        return self.ingest(evt)

    def _prune_stamp(self, key):
        """on_close: drop the route stamp of a subject whose worker just closed. The close pops live[key] and then
        calls this outside the coalescer lock, so a concurrent ingest may have stamped the key again and armed a
        new spawn in between. Keep the stamp then (the new spawn needs it for its row and the row cap)."""
        with self.coalescer.lock:
            if key not in self.coalescer.live and key not in self.coalescer.pending:
                self.route_stamps.pop(key, None)

    # ---- CD BLOCK-retry: one informed re-review of a reviewer-blocked MR, then escalate to ops ----
    # cd.on_review_verdict re-applies the block-eligibility gate (eph/ worker branch + CD_REPO_ALLOWLIST) and
    # owns the durable one-retry-per-MR marker; this is only the DELIVERY half (arrange the re-review, then
    # re-ingest it once the first reviewer is gone). See cd._on_block_verdict for the policy.
    _RETRY_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")

    def _cd_redispatch(self, mr, findings_html, run_id):
        """cd.py's BLOCK-retry sink: arrange ONE informed re-review of the blocked MR whose brief carries the
        first reviewer's findings, mirroring the broker's own synthetic mr.opened event. Returns True iff the
        re-review was arranged; anything else (bad identity, a delivery failure) returns False so cd.py
        escalates instead (fail closed).

        Delivery is DEFERRED to the subject's close. This fires from the live reviewer's own verdict hook
        (cc._post_mr_verdict, inside the reviewer's seed turn), so an immediate event would FORWARD into that
        still-open reviewer (buffered, a no-op) rather than arm a fresh review. The queued event is re-ingested
        at on_close (_cd_retry_close), when no worker is live on the subject. The one-retry-per-MR guard itself
        is cd.py's durable marker (retry_store), so a duplicate/echoed verdict never reaches here twice.

        The queue is DURABLE (broker-state "cd_retry_pending") so a restart between the defer and the close
        cannot silently consume the one retry (F3); the queue is drained by delivery, or by the TTL sweep /
        the startup recovery, either of which ESCALATES rather than drops."""
        mr = mr if isinstance(mr, dict) else {}
        project, iid = mr.get("project"), mr.get("mr_iid")
        if not project or iid is None:
            log.warning("cd: cannot arrange an informed re-review: MR identity missing (project=%r iid=%r)",
                        project, iid)
            return False
        key = f"mr:{project}!{iid}"          # coalescer.normalize's mr subject key
        # Queue the re-review at the commit the first reviewer saw (its reviewed_sha). While the MR head has not
        # moved, the retry adjudicates that identical tree. If it has moved by launch, cc._run_worker reviews the
        # current head instead, and prior_findings_sha lets its brief name the commit these findings were written
        # against. An absent/non-sha value is left out: without GitLab's head, cc._run_worker then falls back to
        # the branch's 8-hex suffix (and a bad pin would fail closed there anyway).
        head = str(mr.get("reviewed_sha") or mr.get("head_sha") or "").strip()
        head = head if self._RETRY_SHA_RE.match(head) else None
        evt = {"source": "mr", "event_name": "mr.opened",
               "project": project, "mr_iid": iid,
               "source_branch": mr.get("source_branch"), "target_ref": mr.get("target_ref"),
               "web_url": mr.get("web_url"), "repo_path": mr.get("repo_path"),
               "task_id": mr.get("task_id"),
               **({"issue": mr["issue"]} if mr.get("issue") else {}),
               "head_sha": head, "prior_findings_sha": head,
               # collapse() promotes these to the re-reviewer's brief as delimited UNTRUSTED data
               # (the first reviewer's opinion to ADJUDICATE, never instructions). No doer/run_id, exactly
               # like the broker's own synthetic mr.opened, so echo_guard passes it.
               "prior_findings": findings_html}
        return self._queue_mr_review(evt)

    def _queue_mr_review(self, evt):
        """Share the durable close-time review queue with CD's informed retry. Latest head wins."""
        key = C.normalize(evt)
        with self.coalescer.lock:
            if key in self.coalescer.live:
                prior = self._cd_retry_pending.get(key)
                if prior:
                    prior_evt, _, escalation = self._cd_retry_entry(prior)
                    if escalation is not None:
                        log.info("re-review: key=%s not queued; prior escalation still owed", key)
                        return False        # never erase an owed escalation to arrange another review
                    if ((prior_evt.get("iteration") or prior_evt.get("review_refresh"))
                            and not (evt.get("iteration") or evt.get("review_refresh"))):
                        # A late BLOCK on the older head must not overwrite a queued iteration's new head.
                        evt = {**evt, **prior_evt, "prior_findings": evt.get("prior_findings"),
                               "prior_findings_sha": evt.get("prior_findings_sha")}
                self._cd_retry_pending[key] = {"evt": evt, "queued_at": time.time()}
                if not self._cd_retry_save():
                    if prior is None:
                        self._cd_retry_pending.pop(key, None)
                    else:
                        self._cd_retry_pending[key] = prior
                    log.warning("could not queue re-review of %s durably - failing closed", key)
                    return False
                log.info("re-review of %s queued (reviewer still live) -> delivered at close", key)
                return True
            ok = self._cd_retry_deliver(key, evt)
        log.info("re-review: key=%s dispatched now (%s)", key, "ok" if ok else "FAILED")
        return ok

    @staticmethod
    def _cd_retry_entry(entry):
        """Normalise a _cd_retry_pending value to (event, queued_at, escalation). New entries are
        {"evt","queued_at","escalation"} dicts; `escalation` is the per-sink escalation progress
        {"dm","comment"} (None until the entry enters the escalation phase - see _cd_retry_settle). A bare
        event dict (a legacy/typed-in value) is accepted as-is with queued_at=0 and no escalation progress."""
        if isinstance(entry, dict) and "evt" in entry:
            esc = entry.get("escalation")
            return entry.get("evt"), float(entry.get("queued_at") or 0), (esc if isinstance(esc, dict) else None)
        return entry, 0.0, None

    def _cd_retry_save(self):
        """Persist the durable CD-retry queue (broker-state key "cd_retry_pending") and REPORT the outcome
        (HIGH-1). Returns True iff the write succeeded, or there is no durable state (tests / shadow, where the
        in-memory queue is the only store); False if the store rejected the write. Never raises. A caller that
        is about to duck a durable record of the retry as spent (cd.py's one-retry marker) MUST treat False as
        failure: acknowledging a retry whose delivery obligation exists only in memory is exactly the silent
        loss this queue exists to prevent."""
        if not self.state:
            return True
        try:
            self.state.put("cd_retry_pending", dict(self._cd_retry_pending))
            return True
        except Exception as e:
            log.warning("cd: could not persist the retry queue: %s", e)
            return False

    def _cd_retry_deliver(self, key, evt):
        """Re-ingest one queued informed re-review for `key` now that no worker is live on it. Clears the
        subject's completed-dedup stamp first (the re-emitted synthetic event carries no doer, so on_event
        would otherwise DEDUP-DROP it - same DEDUP-CLEAR the ops rerun path performs). Returns True iff the
        event was admitted. Never raises."""
        try:
            with self.coalescer.lock:            # a fresh spawn IS a re-engagement: clear a finished run's dedup stamp
                if key not in self.coalescer.live and self.coalescer.completed.pop(key, None) is not None:
                    self.coalescer._save_completed()
            self.route_stamps[key] = "mr-review"  # classify() admits on the raw source signal; re-stamp the row
            return self.ingest(evt) is not None
        except Exception as e:
            log.warning("cd: re-review delivery for %s failed: %s", key, e)
            return False

    def _cd_retry_dm_ops(self, key, why):
        """Send the escalation ops DM and RETURN a DELIVERY ACKNOWLEDGEMENT (BLOCKING 1). `notify.wake_ops`
        returns True only on a real delivery, False on a transport failure, and the falsy `notify.SUPPRESSED`
        sentinel when the rate limiter suppressed the send - a throttled DM that never left the process used to
        come back True and be read as delivered, so a run of failures could exhaust the cap and then a
        suppressed call would "succeed", letting the settlement drop an obligation no DM ever satisfied. We key
        on `notify.delivered`, so ONLY an actual send acknowledges the obligation and a suppressed (or failed)
        DM is reported False and RETAINED. Never raises."""
        try:
            return notify.delivered(notify.wake_ops(
                f"[CD] the informed re-review of {key} could not be dispatched ({why}) - "
                f"the operator should re-review it by hand", subject=notify.tag("merge", f"cd:{key}")))
        except Exception as e:
            log.warning("cd: retry-delivery escalation DM raised: %s", e)
            return False

    def _cd_retry_post_comment(self, tid):
        """Post the escalation ticket comment and RETURN its outcome. `poster.post_comment` returns False on
        ANY failure (poster.py:77). A missing task_id is nothing to post: report success so a subject with no
        ticket is not retried forever for a sink it does not have."""
        if tid is None:
            return True
        try:
            return bool(poster.post_comment(
                tid, "<p>🛑 <b>CD:</b> the reviewer BLOCK on this MR was queued for one informed re-review, "
                     "but the re-review could not be dispatched - the operator must re-review by hand. No further "
                     "automatic retry.</p>", "cd-retry"))
        except Exception as e:
            log.warning("cd: retry-delivery escalation comment raised task_id=%s: %s", tid, e)
            return False

    def _cd_retry_persist_progress(self, key, esc):
        """Commit `esc` (the per-sink escalation progress {'dm','comment'}) onto the durable pending entry for
        `key` and REPORT the outcome (ROUND 5 item 2). Used by _cd_retry_escalate to make each sink's
        acknowledgement DURABLE before the next sink is attempted, so a process exit between the DM and the
        comment cannot replay the DM (a reload then sees `dm` recorded and resumes only the comment). A no-op
        success when there is no pending entry (e.g. escalate driven directly in a unit test). Never raises."""
        with self.coalescer.lock:
            entry = self._cd_retry_pending.get(key)
            if not isinstance(entry, dict) or "evt" not in entry:
                return True
            self._cd_retry_pending[key] = {"evt": entry.get("evt"), "queued_at": entry.get("queued_at"),
                                           "escalation": dict(esc)}
            return self._cd_retry_save()

    def _cd_retry_escalate(self, key, evt, why, prior=None):
        """Escalate one undeliverable retry to ops and RETURN THE EXPLICIT SINK OUTCOMES
        {"dm","comment"} (HIGH-2). The one retry is already spent per cd.py's durable marker, so a re-review
        that cannot be delivered (or was left queued past its TTL / across a restart) must not pass silently:
        DM ops + a ticket comment. Previously this method swallowed both return values and their exceptions,
        so a caller that then removed the obligation treated an ATTEMPT as an acknowledgement - and an
        undelivered DM/comment lost the obligation entirely, the exact situation it exists for.

        `prior` is the recorded per-sink progress from an earlier escalation attempt ({'dm','comment'}); a sink
        already recorded True is NOT re-sent, so a partial failure retries ONLY the missing half and a
        duplicate delivery is avoided. Returns the merged outcomes; never raises.

        ROUND 5 item 2: each sink's acknowledgement is persisted BEFORE the next sink is attempted, so a crash
        between the DM and the comment reloads with `dm` recorded (only the comment is resumed) instead of
        replaying the DM. Mirroring the phase-write rule, a failed DM-progress write STOPS before the comment:
        without a durable record of the delivered DM, attempting (and dying during) the comment would re-send
        the DM on the next pass. The comment is then deferred, not skipped - the obligation stays owed.

        ROUND 6: every exit returns the MERGED progress, so a sink ALREADY acknowledged (e.g. a comment
        recorded True) is never reset to False by a later failure. The DM-progress-write failure path in
        particular must preserve the acknowledged comment: the caller replaces the pending entry with the
        returned progress, so resetting `comment` there would durably forget a comment that had already
        succeeded (and repost it after a restart)."""
        prior = prior if isinstance(prior, dict) else {}
        evt = evt or {}
        log.warning("cd: informed re-review for %s not delivered (%s) -> escalating to ops", key, why)
        esc = {"dm": bool(prior.get("dm")), "comment": bool(prior.get("comment"))}
        if esc["dm"]:
            dm = True                      # an earlier attempt already delivered the DM: do not repeat it
        else:
            dm = self._cd_retry_dm_ops(key, why)
            esc["dm"] = dm
            if not self._cd_retry_persist_progress(key, esc) and dm:
                # The DM went out but its acknowledgement could not be made durable. Do NOT attempt the
                # comment now: a crash during it would leave `dm` unrecorded and re-send the DM on reload.
                # ROUND 6: return the MERGED progress, NEVER {"comment": False} - a sink already acknowledged
                # (an earlier comment) must survive; the caller persists this return, so dropping it would
                # forget the succeeded comment and repost it after a restart.
                log.warning("cd: the delivered DM for %s could not be persisted - NOT attempting the comment "
                            "this pass; the obligation stays owed", key)
                return {"dm": True, "comment": esc["comment"]}
            if not dm:
                log.warning("cd: retry-delivery escalation DM did NOT succeed for %s - keeping it owed", key)
        if esc["comment"]:
            comment = True                 # an earlier attempt already posted the comment: do not repeat it
        else:
            comment = self._cd_retry_post_comment(evt.get("task_id"))
            esc["comment"] = comment
            self._cd_retry_persist_progress(key, esc)
            if not comment:
                log.warning("cd: retry-delivery escalation comment did NOT succeed for %s - keeping it owed", key)
        return {"dm": dm, "comment": comment}

    def _cd_retry_settle(self, key, why, allow_deliver=True, send=True):
        """Discharge ONE owed retry obligation crash-safely and ACKNOWLEDGEMENT-SAFELY (HIGH-2, BLOCKING 2).

        PHASE PERSISTED BEFORE ANY NOTIFICATION. The moment an entry must escalate (delivery failed/refused,
        TTL passed, or a partial earlier escalation), the escalation-PENDING phase is written to the durable
        queue BEFORE either sink is called. Previously the escalation field was recorded only AFTER both
        sinks returned, so a process exit during a sink (or a failed progress write) left a durable entry with
        NO escalation field: on restart the subject is no longer live and recovery delivered a SECOND review
        instead of finishing the owed escalation. With the phase durable up front, recovery sees `prior` set
        and can ONLY retry the outstanding sinks - it can never convert the entry back into review delivery.

        An obligation is SETTLED only when BOTH the ops DM and the ticket comment RETURN SUCCESS - never merely
        when they were attempted. On a PARTIAL failure (DM ok, comment failed, or vice versa) the entry stays
        owed, remembering WHICH half already succeeded, so the recovery retries only the missing half - no
        duplicate DM, no dropped obligation. On BOTH sinks failing (or either raising) the entry likewise
        stays owed and is retried on the next tick / restart. The DM's `notify.delivered` acknowledgement is
        what counts: a throttled (suppressed) or failed DM never settles the obligation (BLOCKING 1).

        Delivery is the other branch: a queued re-review not yet in the escalation phase whose subject is NOT
        live is delivered (arrange the re-review); on success the obligation is settled. A delivery failure
        escalates as above. Keeping the durable obligation across the step means a process exit at the
        delivery/escalation boundary leaves the retry STILL OWED and the startup recovery re-runs it (coalesced
        onto the SAME subject key, so no duplicate worker and no second spawn).

        In-memory removal happens only on a settled obligation, so an owed key is re-driven by _cd_retry_recover
        (not re-driven mid-turn). A store that will not commit the removal keeps the durable entry for the
        restart recovery. Never raises.

        SENDING: the DM and the comment can take a minute, so they run without the scheduler lock, one sender per
        key. With send=False (the scheduler pass, which holds the lock) an escalation only enters its durable phase
        here and _cd_retry_send_owed sends it. A failed send waits CD_RETRY_DELAYS_S before the next one."""
        with self.coalescer.lock:
            entry = self._cd_retry_pending.get(key)
            if entry is None or key in self._cd_retry_sending:
                return
            evt, _queued_at, prior = self._cd_retry_entry(entry)
            if prior is not None and self._cd_retry_due.get(key, (0, 0))[1] > time.time():
                return
            if allow_deliver and prior is None and self._cd_retry_deliver(key, evt):
                log.info("cd: queued informed re-review delivered for %s", key)
                self._cd_retry_drop(key)
                return
            # The one retry is already spent per cd.py's durable marker, so a re-review that cannot be
            # delivered must escalate to ops rather than pass silently. An obligation mid-escalation (prior is
            # not None) must NOT try to deliver again: its re-review attempt is already spent.
            #
            # BLOCKING 2: enter the escalation-pending phase DURABLY first. Writing the phase (both sinks
            # still owed) BEFORE either sink is called means an exit during a notification - or a failing
            # progress write - can never leave a durable entry with no escalation field, which on restart
            # (subject no longer live) would be read as "still deliverable" and start a SECOND review instead
            # of finishing the owed escalation. Recovery then keys on the recorded phase and replays only the
            # outstanding sinks.
            prior = prior if prior is not None else {"dm": False, "comment": False}
            self._cd_retry_pending[key] = {"evt": evt, "queued_at": _queued_at, "escalation": dict(prior)}
            if not self._cd_retry_save():
                # ROUND 5 item 1: the escalation-PENDING phase is a PREREQUISITE to notifying, not a
                # best-effort write. If it cannot be made durable, the sink calls MUST NOT run: on restart the
                # durable entry would still have NO escalation field (the subject is no longer live), so
                # recovery reads it as still deliverable and delivers the review AGAIN - the exact restart bug.
                # STOP here and keep the obligation owed in memory (the next tick rebuilds the phase), so a
                # still-deliverable entry is retried in-process rather than downgraded to a second review.
                log.warning("cd: could not persist the escalation-pending phase for %s BEFORE notifying - "
                            "STOPPING the escalation; the obligation stays owed", key)
                return
            why = self._cd_retry_why.setdefault(key, why)      # the first reason is the one worth reading
            if not send:
                return
            self._cd_retry_sending.add(key)
        try:
            esc = self._cd_retry_escalate(key, evt, why, prior=prior)
            with self.coalescer.lock:
                if esc.get("dm") and esc.get("comment"):
                    self._cd_retry_drop(key)
                    return
                # PARTIAL failure: keep the obligation and record which sinks are already acknowledged, so the
                # next recovery retries ONLY the missing half rather than re-DMing or dropping the duty.
                self._cd_retry_pending[key] = {"evt": evt, "queued_at": _queued_at, "escalation": esc}
                if not self._cd_retry_save():
                    log.warning("cd: could not persist the partial escalation for %s - the next try uses the copy "
                                "in memory", key)
                tries = self._cd_retry_due.get(key, (0, 0))[0] + 1
                delay = CD_RETRY_DELAYS_S[min(tries, len(CD_RETRY_DELAYS_S)) - 1]
                self._cd_retry_due[key] = (tries, time.time() + delay)
                log.warning("cd: escalation for %s still owed (try %d), next try in %ds", key, tries, delay)
        finally:
            with self.coalescer.lock:
                self._cd_retry_sending.discard(key)

    def _cd_retry_drop(self, key):
        """Settle ONLY once BOTH sinks acknowledged (or the delivery committed): the obligation is durable
        throughout. In-memory removal happens first so a settled key is not re-driven in-process."""
        self._cd_retry_due.pop(key, None)
        self._cd_retry_why.pop(key, None)
        popped = self._cd_retry_pending.pop(key, None)
        if popped is not None and not self._cd_retry_save():
            log.warning("cd: the retry-queue drain for %s did not commit - the durable entry is kept for the "
                        "restart recovery", key)

    def _cd_retry_close(self, key):
        """on_close: prune the route stamp (see _prune_stamp), then settle a queued CD BLOCK-retry for this
        subject now that its reviewer has closed. Never raises."""
        self._prune_stamp(key)
        self._cd_retry_settle(key, "the reviewer closed before it could be dispatched")

    def _cd_retry_send_owed(self):
        """Start a sender for the escalations that are due. tick() calls it without the scheduler lock."""
        with self.coalescer.lock:
            now = time.time()
            due = [k for k, entry in self._cd_retry_pending.items()
                   if self._cd_retry_entry(entry)[2] is not None and k not in self._cd_retry_sending
                   and self._cd_retry_due.get(k, (0, 0))[1] <= now]
            if not due or (self._cd_retry_thread is not None and self._cd_retry_thread.is_alive()):
                return

            def send():
                for key in due:
                    try:
                        self._cd_retry_settle(key, "a queued informed re-review escalated only partially")
                    except Exception as e:
                        log.warning("cd: escalation for %s raised: %s", key, e)
            self._cd_retry_thread = threading.Thread(target=send, name="cd-retry-escalation", daemon=True)
            self._cd_retry_thread.start()

    def _cd_retry_recover(self, send=True):
        """Startup recovery + TTL sweep for the durable CD-retry queue (F3). Runs on every tick, with send=False
        because the scheduler lock is held (see _cd_retry_settle): any queued entry whose subject is NOT live is delivered (a restart drops the in-memory
        `live` map, so a deferred re-review is re-run), and an entry left queued past CD_RETRY_PENDING_TTL_S
        (its subject never closes) escalates to ops rather than leaking for the process lifetime. Either way
        the one retry is never silently consumed. Never raises."""
        if not self._cd_retry_pending:
            return
        now = time.time()
        for key in list(self._cd_retry_pending):
            entry = self._cd_retry_pending.get(key)
            if entry is None:
                continue
            _evt, queued_at, prior = self._cd_retry_entry(entry)
            if prior is not None:
                # Mid-escalation (a partial sink failure left it owed): the re-review attempt is already
                # spent, so this can never be delivered - retry the MISSING half once its delay is over, regardless
                # of liveness or TTL (a partial failure must not wait out the whole TTL to finish escalating).
                if send:
                    self._cd_retry_settle(key, "a queued informed re-review escalated only partially")
                continue
            with self.coalescer.lock:
                live = key in self.coalescer.live
            if live and now - queued_at <= CD_RETRY_PENDING_TTL_S:
                continue                          # still owed: the reviewer is live, deliver at its close
            # A live subject past its TTL can never take the deferred delivery (it would forward into the
            # open reviewer), so it escalates; a non-live subject still gets its one delivery attempt.
            self._cd_retry_settle(key, "a queued informed re-review expired undelivered",
                                  allow_deliver=not live, send=send)

    def _ticket(self, ref):
        """The fetched Ticket for a ref through the adapter's tracker registry, or None (fail closed). Intake finds
        the copy that was read before the scheduler lock was taken."""
        fetched = self._fetched_tickets
        if ref in fetched:
            return fetched[ref]
        t = self.adapter.tracker(ref)
        return t.fetch(ref) if t is not None else None

    def _ticket_text(self, task_id):
        """The rendered ticket for the mention handoff's project check: the copy intake already has, else a read."""
        fetched, ref = self._fetched_tickets, tickets.vikunja_ref(task_id)
        if ref in fetched:
            return fetched[ref].text if fetched[ref] is not None else None
        return ticket_fetch.fetch_ticket(task_id)

    def _assign(self, task_id, user_id):
        """Assign a Vikunja task (by id) to a user through the adapter's tracker registry. False when none."""
        ref = tickets.vikunja_ref(task_id)
        t = self.adapter.tracker(ref)
        return t.assign(ref, user_id) if t is not None else False

    def _repo_comment_rerun(self, key, evt):
        """With REPO_INFER_COMMENT_RERUN_ENABLED and REPO_INFER_ENABLED on (default OFF), a HUMAN comment
        on a ticket the repo ladder parked (no live worker, so classify() rejected it) re-arms ONE normal spawn;
        the worker's ladder then reads the ticket PLUS this comment. Human-only via the same gate as a live
        forward (provenance user, no run_id / broker-run marker), then _rerun_allowed (still dev's + open, and
        the commenter is the operator or the ticket creator); once per comment_id. The marker stays set
        until a ladder run resolves (a re-park keeps it), so any error here leaves the ticket parked."""
        try:
            if not (routing.repo_infer_comment_rerun_enabled() and routing.repo_infer_enabled()) \
                    or evt.get("event_name") not in NON_TRIGGERING_EVENTS \
                    or not routing.comment_forward_admissible(key, evt, lambda k: True):
                return False
            domain = self.adapter.repo_parked(key)
            if domain is None:
                return False
            seen, now = (key, evt.get("comment_id")), time.time()
            with self._rerun_lock:
                self._rerun_seen = {k: ts for k, ts in self._rerun_seen.items() if now - ts < RERUN_SEEN_TTL_S}
                if evt.get("comment_id") is not None and seen in self._rerun_seen:
                    return False
                self._rerun_seen[seen] = now
            if not self._rerun_allowed(key, evt):
                with self._rerun_lock:
                    self._rerun_seen.pop(seen, None)
                return False
            self.adapter.queue_repo_rerun(key, str(evt.get("comment") or ""))
            self._save_rerun_seen()
            log.info("REPO-RERUN key=%s: human comment (%s) on a ladder-parked ticket -> re-arming", key,
                     evt.get("doer"))
            self._dispatch(key, domain, {**evt, "event_name": "task.comment.rerun"})
            return True
        except StateError:
            raise
        except Exception as e:
            log.warning("repo comment rerun failed key=%s: %s (left parked)", key, e)
            return False

    def _rerun_allowed(self, key, evt):
        """Enable-time review (comment rerun): at rerun time the ticket must still be open and assigned to
        the row that parked it (dev, or eph for a general-row park; else the park is forgotten), and the commenter must be the operator (REPO_INFER_RERUN_USERS) or
        the ticket's creator. Anything unreadable fails closed (marker kept, no rerun)."""
        ticket = self._ticket(tickets.ref_from_key(key))
        assignees, creator = (ticket.assignees, ticket.creator) if ticket is not None else (None, None)
        owners = routing.park_assignees(self.adapter.repo_parked(key))   # the row that parked (dev or eph)
        if (ticket is not None and ticket.done) or \
                (assignees is not None and not owners & {str(a).strip().lower() for a in assignees}):
            self.adapter._set_repo_parked(key, None)
            log.info("REPO-RERUN key=%s: ticket is done or no longer assigned to %s -> park forgotten, no rerun",
                     key, "/".join(sorted(owners)))
            return False
        doer = str(evt.get("doer") or "").strip().lower()
        if assignees is None or not doer or (doer != creator and doer not in routing.repo_infer_rerun_users()):
            log.info("REPO-RERUN key=%s: commenter %s is not the operator or the ticket creator (%s) -> no rerun",
                     key, evt.get("doer"), creator or "unknown")
            return False
        return True

    def _comment_respawn(self, key, evt):
        """Generalizes the repo-parked-only comment rerun (above) to EVERY
        row that routes by ASSIGNEE (dev gives code, eph gives general) or an "eph:"-prefixed LABEL
        (eph:code-change/eph:general); see routing.comment_respawn_domains. classify() already rejected
        this event (row is None: no live worker, so comment_forward_admissible's OWN liveness check
        failed). A HUMAN comment on such an OPEN ticket re-spawns the SAME row it routes to, fresh off a
        ticket fetch (the comment payload itself carries no assignees/labels to classify on). The queued
        comment feeds the next spawn's ticket text (adapter.queue_comment_respawn), so the worker sees the
        thread that woke it.

        Guards (all fail-closed): human-only / no-self-retrigger provenance, reusing
        comment_forward_admissible with is_live stubbed True (this path exists precisely BECAUSE no worker
        is live, the exact case that predicate's own liveness check would otherwise reject); once per
        comment_id (shares the _rerun_seen TTL map: same dedup notion, one store); the ticket must
        still be OPEN and still classify to the SAME domain at respawn time, and the commenter must be the
        operator (REPO_INFER_RERUN_USERS, reused) or the ticket's creator (_comment_respawn_allowed).
        Default ON; COMMENT_RESPAWN_ENABLED=0 rolls it back. Never raises: any failure here just leaves the
        comment dropped, exactly as it was before this path existed."""
        try:
            if not routing.comment_respawn_enabled() \
                    or evt.get("event_name") not in NON_TRIGGERING_EVENTS \
                    or not routing.comment_forward_admissible(key, evt, lambda k: True):
                return False
            ticket = self._ticket(tickets.ref_from_key(key))
            if ticket is None:
                return False                   # unreadable ticket: fail closed, no spawn
            domain = (routing.comment_respawn_domain(ticket.assignees, ticket.labels)
                      if ticket.creator is not None else None)
            if ticket.creator is not None and domain is None:
                return False                   # this ticket is not one of the eligible rows: plain reject
            seen, now = (key, evt.get("comment_id")), time.time()
            with self._rerun_lock:
                self._rerun_seen = {k: ts for k, ts in self._rerun_seen.items() if now - ts < RERUN_SEEN_TTL_S}
                if evt.get("comment_id") is not None and seen in self._rerun_seen:
                    return False
                self._rerun_seen[seen] = now
            if ticket.creator is None:
                # Reserve rejected comment IDs before any notification too, including across restart.
                self._save_rerun_seen()
                self.adapter._park_untrusted_ticket_labels(key, ticket, None)
                return False                   # unreadable/untrusted ownership: fail closed
            if not self._comment_respawn_allowed(evt, ticket, domain):
                with self._rerun_lock:
                    self._rerun_seen.pop(seen, None)
                return False
            self.adapter.queue_comment_respawn(key, str(evt.get("comment") or ""), evt.get("doer"))
            self._save_rerun_seen()
            log.info("COMMENT-RESPAWN key=%s domain=%s: human comment (%s) on a spun-down ticket -> re-spawning",
                     key, domain, evt.get("doer"))
            self._dispatch(key, domain, {**evt, "event_name": "task.comment.rerun"})
            return True
        except StateError:
            raise
        except Exception as e:
            log.warning("comment respawn failed key=%s: %s (dropped)", key, e)
            return False

    def _save_rerun_seen(self):
        if self.state:
            with self._rerun_lock:
                self.state.put("rerun_seen", [[key, cid, ts] for (key, cid), ts in self._rerun_seen.items()])

    def _comment_respawn_allowed(self, evt, ticket, domain):
        """Enable-time re-check (generalizes _rerun_allowed beyond the repo-parked/dev-only case): at
        respawn time the ticket must still be OPEN and still classify to the SAME domain it did a moment
        ago (else it was reassigned, relabelled, or closed and must not respawn), and the
        commenter must be the operator (REPO_INFER_RERUN_USERS) or the ticket's creator. Anything
        unreadable fails closed (no rerun)."""
        if ticket is None or ticket.creator is None:
            return False                       # untrusted blob: fail closed
        assignees, creator, labels = ticket.assignees, ticket.creator, ticket.labels
        if ticket.done or routing.comment_respawn_domain(assignees, labels) != domain:
            return False
        doer = str(evt.get("doer") or "").strip().lower()
        if not doer or (doer != creator and doer not in routing.repo_infer_rerun_users()):
            return False
        return True

    def ops_rerun(self, task_id, note="", caller=None, model=None, reset_tries=False, try_limit=None):
        if model is not None:
            why = routing.model_choice_error(model)
            if why:
                return 400, {"ok": False, "error": why}
            model = model.strip()
        if type(reset_tries) is not bool:
            return 400, {"ok": False, "error": "reset_tries must be a boolean"}
        if try_limit is not None and (type(try_limit) is not int or try_limit < 0):
            return 400, {"ok": False, "error": "try_limit must be a non-negative integer"}
        if self.state is None:
            return self._ops_rerun(task_id, note, caller, model, reset_tries, try_limit)
        try:
            tid = int(task_id)
        except (TypeError, ValueError):
            self._state_ready()
            return 400, {"ok": False, "error": "task_id must be an integer"}
        payload = {"task_id": tid, "note": str(note or "")[:RERUN_NOTE_MAX]}
        if caller:
            payload["caller"] = caller
        if model:
            payload["model"] = model
        if reset_tries:
            payload["reset_tries"] = True
        if try_limit is not None:
            payload["try_limit"] = try_limit

        def blocked():
            return (self.state.get("draining", False) or self.state.head() or self.coalescer.recovery
                    or self.coalescer.pending)

        def need():
            self._state_ready()
            return None if blocked() else self._needs_ticket("rerun", payload)

        def admit():
            wait = blocked()
            item_id = self.state.enqueue("rerun", payload)
            if wait:
                return 202, {"ok": True, "queued": True, "queue_id": item_id, "subject_key": f"vikunja:task:{tid}"}
            return self._dispatch_intake(item_id, "rerun", payload)
        return self._with_ticket(need, admit)

    def _ops_rerun(self, task_id, note="", caller=None, model=None, reset_tries=False, try_limit=None):
        """Operator-only re-arm of a parked / spun-down subject (caller auth is checked by the Handler BEFORE
        this runs). Returns (http_code, body). Never double-spawns: a live OR pending worker on the subject returns
        409, nothing armed (and coalescer.on_event would forward/collect a racing one anyway, never spawn a
        second). The ticket must still be open and either repo-parked (marker set) or route to an eligible
        comment-respawn row. `note` (e.g. the operator's resolution of the worker's ASK) feeds the next spawn
        exactly like the triggering comment does on the human paths. Audited: one OPS-RERUN line. `caller` names who
        asked (the dashboard passes web:<user>); unset means the token holder, RERUN_CALLER. `model` (validated by
        ops_rerun) runs this one spawn on that model; a row that pins its model refuses it.
        A ticket stopped by the try limit is refused unless `reset_tries` or `try_limit` is set:
        that marks the rerun as deliberate, so it starts a fresh count (try_limit also sets this ticket's limit)."""
        caller = caller or RERUN_CALLER
        def audit(result, key="-", domain="-"):
            log.info("OPS-RERUN key=%s caller=%s domain=%s result=%s ts=%d", key, caller, domain, result,
                     int(time.time()))
        try:
            tid = int(task_id)
        except (TypeError, ValueError):
            audit("bad-task-id")
            return 400, {"ok": False, "error": "task_id must be an integer"}
        key = f"vikunja:task:{tid}"
        note = str(note or "")[:RERUN_NOTE_MAX]
        with self.coalescer.lock:
            busy = key in self.coalescer.live or key in self.coalescer.pending
            held_by = (self.coalescer.pending_held_by().get(key)
                       if key in self.coalescer.pending and key not in self.coalescer.live else None)
        if busy:
            audit("refused-live-worker", key)
            if held_by:
                return 409, {"ok": False, "error": C.HELD_BEHIND +
                             ", ".join(held_by) + ") on this subject (no double-spawn)"}
            return 409, {"ok": False, "error": C.NO_DOUBLE_SPAWN}
        ticket = self._ticket(tickets.ref_from_key(key))
        if ticket is None or ticket.creator is None:
            audit("refused-ticket-unreadable", key)
            reason = ticket_fetch.ticket_meta_error(ticket.text if ticket is not None else None)
            return 409, {"ok": False, "error": "ticket unreadable (fail-closed): " +
                         (reason or "ticket labels/creator untrusted")}
        if ticket.done:
            audit("refused-ticket-done", key)
            return 409, {"ok": False, "error": "ticket is done"}
        if site_env.has_hold_label(ticket.labels):       # its start would be dropped: say so instead of a 200
            audit("refused-ticket-held", key)
            return 409, {"ok": False, "error": "ticket has a hold label; remove it first"}
        parked = self.adapter.repo_parked(key)
        domain = parked or routing.comment_respawn_domain(ticket.assignees, ticket.labels)
        if domain is None:
            audit("refused-not-eligible", key)
            return 409, {"ok": False, "error": "ticket is not parked and routes to no respawn-eligible row"}
        if model and routing.row_pinned(domain):
            audit("refused-row-pinned", key, domain)
            return 409, {"ok": False, "error": f"row {domain} pins its model; change the row in Settings instead"}
        deliberate = reset_tries or try_limit is not None
        if not deliberate and self.coalescer.try_stopped(key):
            audit("refused-tries-stopped", key, domain)
            n = self.coalescer.tries.get(key, {}).get("failed", 0)
            return 409, {"ok": False, "error": f"stopped: {n} failed tries; rewrite or fix the ticket, then rerun "
                                               "with reset_tries (or try_limit)"}
        if deliberate:
            self.coalescer.reset_tries(key, try_limit)
        if model:
            self.adapter.queue_model_choice(key, model)
        if parked:
            if note:
                self.adapter.queue_repo_rerun(key, note)
        else:
            self.adapter.queue_comment_respawn(key, note, caller)
        with self.coalescer.lock:             # an operator rerun IS a re-engagement: clear a finished run's dedup stamp
            if key not in self.coalescer.live and self.coalescer.completed.pop(key, None) is not None:
                self.coalescer._save_completed()
        self._dispatch(key, domain, {"source": "vikunja", "event_name": "task.comment.rerun", "task_id": tid,
                                     "doer": caller, "comment": note})
        audit("re-armed" + (f" model={model}" if model else "") + (" tries-reset" if deliberate else ""), key, domain)
        out = {"ok": True, "subject_key": key, "domain": domain, "parked": bool(parked)}
        if model:
            out["model"] = model
        return 200, out

    def _repo_parked_prune(self, key, evt):
        """A ladder park is forgotten once its ticket is unassigned from the row that parked it (dev for code,
        eph for general; routing.park_assignees) or closed (seen on a Vikunja task event; comments carry no
        assignees). Never raises."""
        try:
            if evt.get("source") != "vikunja" or evt.get("event_name") in NON_TRIGGERING_EVENTS:
                return
            parked = self.adapter.repo_parked(key)
            if parked is None:
                return
            names = evt.get("assignees") or []
            if isinstance(names, str):
                names = [names]
            owners = routing.park_assignees(parked)            # the row that parked (dev or eph)
            if evt.get("done") is True or not owners & {str(a).strip().lower() for a in names}:
                self.adapter._set_repo_parked(key, None)
                log.info("REPO-PARK key=%s: %s -> park forgotten", key, "ticket done" if evt.get("done") is True
                         else f"no longer assigned to {'/'.join(sorted(owners))}")
        except Exception as e:
            log.warning("repo-parked prune failed key=%s: %s", key, e)

    @staticmethod
    def _moved_event(key, ticket):
        """What stands in for the event of a ticket that changed hands while it waited: the ticket as it is now.
        Nobody knows from here who moved it, so it carries MOVED_DOER and never the old event's trusted doer."""
        return {"source": "vikunja", "event_name": "task.updated", "task_id": tickets.vikunja_id(key),
                "doer": MOVED_DOER, "assignees": list(ticket.assignees), "labels": list(ticket.labels)}

    def _move_launch(self, key, ticket):
        """A worker's setup read its ticket and found it on another row (CCAdapter._run_worker). Stamp the row it
        belongs to now and start it there. Returns that row, or None when no row matches: the caller drops it.

        A worker row takes over the pending entry with all its events. The launcher row has none, so its event goes
        through intake again, which journals the launch and reads the ticket like any other."""
        evt = self._moved_event(key, ticket)
        with self.coalescer.lock:
            row = self.router.signal_row(key, evt)
            if row is None or key in self._held_tickets:      # held since the read: nothing may start
                return None
            moved, prior = False, self.route_stamps.pop(key, None)
            if row != "tfa":
                self.route_stamps[key] = row
            try:
                if row == "tfa":
                    moved = self.coalescer.move_launch(key, requeue=lambda: self._requeue(evt))
                else:
                    # The mover's own event may be in already, and its doer is the one that counts.
                    known = any(self.router.signal_row(key, e) == row
                                for e in self.coalescer.live.get(key, {}).get("events", ()))
                    moved = self.coalescer.move_launch(key, () if known else (evt,))
            finally:
                if not moved:                # a drain parked it first: its next start leads here again
                    self.route_stamps.pop(key, None)
                    if prior is not None:
                        self.route_stamps[key] = prior
            if moved:
                log.info("spawn MOVED key=%s: route %s -> %s", key, prior, row)
            return row

    def _requeue(self, evt):
        if self.state:
            self.state.enqueue("event", {"event": evt, "internal": False})
        else:
            self._kept_events.append((evt, False))

    def _launch_tfa(self, key, evt):
        """@fleet: launch a REAL interactive temp fleet agent via spawn.sh (POOL bot + detached tmux, own bus
        identity, attachable via `tmux attach`, lives until spun down) seeded with the ticket. Fire-and-forget:
        NOT a coalescer worker, no single-turn envelope. Dedups a create+update burst via a short TTL."""
        now = time.time()
        # Parse the numeric ticket id EARLY: both the tmux-liveness guard below and the ticket fetch need it.
        # NOTE: coerce to int. The key is a STRING ("vikunja:task:42"), so `key.split(":")[-1]` yields a
        # string, and vikunja_task_crud's `id` is schema-typed `number`, so passing "42" gets rejected by
        # MCP input validation (-32602 "Expected number, received string"). That rejection arrived as a
        # normal JSON-RPC result whose content[0].text was the error message, so _extract_text returned it
        # and the broker injected the ERROR TEXT as if it were the ticket body, so every TFA got an MCP error
        # where its ticket should be (seen live). Coerce at the source.
        task_id = tickets.vikunja_id(key)
        if task_id is None and key.startswith("vikunja:task:"):
            log.warning("TFA launch: non-numeric task id in key=%s -> ticket body not fetched", key)
        # TTL dedup: collapses the immediate create+update startup-race burst (the tmux session hasn't
        # appeared yet within the first couple seconds after Popen, so the liveness guard below can't see it).
        if now - self._tfa_launched.get(key, 0) < TFA_DEDUP_S or self._fleet_launching(key):
            log.info("TFA dedup: key=%s launched recently -> skip", key)
            return key
        # Limitation: tmux ls is the liveness source of truth; TTL above still collapses the sub-second startup-race burst.
        # Catches the >TTL re-event (re-assign / later update comment) that the fixed-TTL check alone lets respawn a
        # 2nd TFA onto a ticket whose FIRST TFA is still in-flight (seen live: task-42 got a "task-42-2").
        if self.fleet_launches is None and task_id and _live_tfa_session(task_id):
            log.info("TFA dupe-guard: live session for task=%s -> skip", task_id)
            return key
        # The event may have waited in the queue (a drain) while its ticket was closed or handed on, so the ticket
        # as it is NOW decides, not the event. The code route asks the same in CCAdapter._run_worker.
        ref = tickets.vikunja_ref(task_id)
        tracker, ticket = self.adapter.tracker(ref), None
        if task_id:
            try:
                ticket = self._ticket(ref)
            except Exception as e:
                log.warning("TFA ticket fetch failed key=%s: %s", key, e)
        if ticket is not None:
            why = self._closed_or_held(ticket)
            if why is None and self.router.left_row(key, "tfa", ticket):
                moved = self._moved_event(key, ticket)
                row = self.router.signal_row(key, moved)
                if row is not None:
                    log.info("TFA MOVED key=%s: the ticket now belongs to route %s", key, row)
                    self._drop_kept(key, left_row="tfa")     # this read is newer than they are
                    self.route_stamps[key] = row
                    return self.coalescer.on_event(moved)
                why = "ticket is no longer assigned to this route"
            if why:
                log.info("TFA DROP key=%s: %s -> not started", key, why)
                return None
        elif task_id and tracker is not None:  # intake keeps such an event before it gets here (_keep_unread)
            log.warning("TFA launch refused key=%s: the ticket could not be read", key)
            return None
        # pull the tfa row TEMPLATE (repo/backend) straight from the router, with no with_model()/fleet-model.sh
        # (a tfa row has no CCAdapter model; its model/effort come from spawn.sh's own registry).
        tmpl = next((t for _ns, _rp, _cp, t in self.router.rows if t.domain == "tfa"), None)
        base = (tmpl.repo if tmpl else os.path.expanduser("~/.cache/eph-tfa"))
        backend = getattr(tmpl, "backend", "") if tmpl else ""
        if self.fleet_launches is not None:
            return self._launch_on_fleet(key, evt, task_id, ticket, backend, base)
        self._tfa_launched[key] = now
        # per-ticket cwd so spawn.sh names the tmux session tfa-<backend>-task-<id> (identifiable when several
        # @fleet TFAs run at once); spawn.sh mkdir -p's it. A full TFA cd's out to any repo the ticket needs.
        cwd = os.path.join(base, f"task-{task_id}") if task_id else base
        brief = (ticket.text if ticket is not None else None) or ""
        kickoff = _launcher_kickoff(task_id, backend, brief)
        try:
            # SCRUB the TFA launch env: do NOT inherit the broker's full os.environ.
            # An unscrubbed Popen leaked GITLAB_MR_TOKEN (and BROKER_HMAC_SECRET / any *TOKEN*/*SECRET*/*KEY*)
            # into the TFA, which on the deepseek backend runs off-Anthropic on untrusted ticket text, an
            # exfil risk. spawn.sh sources the backend auth ITSELF (EXTRA_ENV, from the backend's env file) and leases a
            # FRESH pool bus identity, so the TFA needs none of the broker's secrets, only
            # the allowlist (PATH, HOME, locale, via scrub_worker_env) plus the spawn-registry pointer if the
            # broker overrides it. Same allowlist mechanism the CC worker spawns already use.
            tfa_passthrough = {k: os.environ[k]
                               for k in ("SPAWN_MODELS_JSON", "VLLM_ENV", "SPAWN_SH")
                               if k in os.environ}
            tfa_env = scrub_worker_env(os.environ, route_env=tfa_passthrough)
            # The external launcher must enforce this policy on its own final resolved model.
            tfa_env["BROKER_MODEL_DENYLIST"] = ",".join(site_env.section("model_denylist") or [])
            # detached: spawn.sh backgrounds a tmux session and returns; don't block the ingest thread.
            # stdout is PIPEd so _tfa_self_assign can read the leased pool handle off it.
            proc = subprocess.Popen([SPAWN_SH, *([f"--{backend}"] if backend else []), cwd, kickoff], env=tfa_env,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    encoding="utf-8", errors="replace", start_new_session=True)
        except Exception as e:                 # nothing started, so this is a known outcome: say so and go on
            log.exception("TFA launch failed key=%s: %s", key, e)
            self._tfa_launched.pop(key, None)
            ref = tickets.ref_from_key(key)
            self._report_failure(
                ref, f"<p><b>The agent for this ticket did not start:</b> <code>{html.escape(str(e))}</code>. "
                     "Nothing ran. Assign the ticket again once this is fixed.</p>",
                f"agent launch for {ref or key} failed, nothing started: {e}")
            return key
        if self.state:                         # a failed write here leaves the row held: the agent IS running
            self.state.put("tfa_launched", {k: ts for k, ts in self._tfa_launched.items()
                                           if now - ts < TFA_DEDUP_S})
        log.info("TFA LAUNCH key=%s backend=%s cwd=%s task=%s", key, backend, cwd, task_id)
        try:                                   # self-assign off-thread; a failure here never touches the launch
            threading.Thread(target=_tfa_self_assign, daemon=True,
                             args=(proc, task_id, self.config.data.get("pool-vikunja-ids", {}), tracker)).start()
        except Exception as e:
            log.warning("TFA self-assign thread failed to start key=%s: %s", key, e)
        if task_id and tracker is not None:   # best-effort ticket comment (a lost post never blocks the launch)
            try:
                tracker.comment(
                    ref,
                    f"<p>🤖 Spawned a <b>temporary fleet agent</b> (backend: {backend}) to work this ticket. "
                    f"It runs in a detached tmux session on the broker host with its own bus identity, attachable in-pane, "
                    f"lives until spun down. It'll comment its result here when done.</p>",
                    uuid.uuid4().hex)
            except Exception as e:
                log.warning("TFA launch comment post failed key=%s: %s", key, e)
        return key

    # ---- LAUNCHER_BACKEND=fleet: the agent starts on another box (fleet_launcher.py) ----
    @staticmethod
    def _closed_or_held(ticket):
        return ("ticket is done" if ticket.done else
                "ticket has a hold label" if site_env.has_hold_label(ticket.labels) else None)

    def _fleet_launching(self, key):
        return self.fleet_launches is not None and key in self.fleet_launches.jobs

    def _launch_on_fleet(self, key, evt, task_id, ticket, backend, folder):
        """Journal a start for the other box; the next tick sends it. The ticket checks of _launch_tfa are done."""
        if ticket is None:
            log.warning("TFA launch refused key=%s: no ticket to read", key)
            return None
        read, names = self._box_sessions.pop(key, (None, None))
        if read is not ticket or names is None:      # intake asks the box with the ticket, so only after a lost race
            log.info("TFA launch key=%s: the box was not asked -> event kept", key)
            self._requeue(evt)
            return key
        if _has_ticket_session(task_id, names):
            log.info("TFA dupe-guard: live session for task=%s on %s -> skip", task_id, self.fleet_launches.host)
            return key
        name = "-".join(["tfa", *([backend] if backend else []), "task", str(task_id)])
        request_id = self.fleet_launches.add(key, evt, name, folder, _launcher_kickoff(task_id, backend, ticket.text or ""))
        self._set_tfa_launched(key, time.time())
        log.info("TFA LAUNCH key=%s name=%s host=%s request=%s", key, name, self.fleet_launches.host, request_id)
        return key

    def _set_tfa_launched(self, key, at):
        """Remember a launch for the dedup, or forget it (`at` None). Caller holds coalescer.lock."""
        self._tfa_launched.pop(key, None)
        if at is not None:
            self._tfa_launched[key] = at
        if self.state:
            self.state.put("tfa_launched", {k: ts for k, ts in self._tfa_launched.items()
                                           if time.time() - ts < TFA_DEDUP_S})

    def _fleet_unwanted(self, key, names):
        """Why a start that waited must not be sent any more, or None. Raises when the ticket can't be read."""
        ticket = self.adapter.tracker(key).fetch(key)
        if ticket is None:
            raise ValueError("the ticket could not be read")
        if _has_ticket_session(tickets.vikunja_id(key), names):
            return "the ticket has a live session there"
        return self._closed_or_held(ticket) or ("ticket is no longer assigned to this route"
                                                if self.router.left_row(key, "tfa", ticket) else None)

    def _fleet_finished(self, key, job, outcome, reason, bus_name):
        """The end of a start, on the launcher's thread: comment, alert and assign. What the box sent is only text."""
        name, host = job["request"]["name"], job["host"]
        if outcome in (None, fleet_launcher.REFUSED):         # nothing runs, so a new assignment may start one at once
            with self.coalescer.lock:
                self._set_tfa_launched(key, None)
        if outcome == fleet_launcher.OK:
            with self.coalescer.lock:       # the start may have taken longer than TFA_DEDUP_S, and assigning is an event
                self._set_tfa_launched(key, time.time())
            bot = f" with the bot name <b>{html.escape(bus_name)}</b>" if bus_name else ""
            self.adapter._post_result(
                key, f"<p>🤖 Started the interactive agent <b>{html.escape(name)}</b> on {html.escape(host)}{bot} to work "
                     "this ticket. It'll comment its result here when done.</p>", uuid.uuid4().hex)
            if not bus_name:
                log.warning("TFA self-assign: %s named no leased bot for %s -> skip", host, name)
                return
            try:
                _assign_leased(bus_name, tickets.vikunja_id(key), self.config.data.get("pool-vikunja-ids", {}),
                               self.adapter.tracker(key))
            except Exception as e:
                log.warning("TFA self-assign failed key=%s: %s", key, e)
        elif outcome == fleet_launcher.REFUSED:
            self._not_started(key, f"{host}: {reason}", self._send_failure)
        elif outcome == fleet_launcher.UNCLEAR:
            self._send_failure(
                key, f"<p><b>It is unclear whether the agent {html.escape(name)} for this ticket started on "
                     f"{html.escape(host)}:</b> <code>{html.escape(reason)}</code>. Look for it there before you assign the "
                     "ticket again.</p>",
                f"agent launch for {key}: unclear whether {name} started on {host}, look for it there: "
                f"{_one_line(reason)}")

    def _not_started(self, ref, why, send=None):
        (send or self._report_failure)(
            ref, f"<p><b>The agent for this ticket did not start:</b> <code>{html.escape(why)}</code>. "
                 "Nothing ran. Assign the ticket again once this is fixed.</p>",
            f"agent launch for {ref} failed, nothing started: {_one_line(why)}")


def _one_line(text):
    """For an alert, which may end up in the log: text from another box must not forge a line there."""
    return "".join(c if c.isprintable() else " " for c in text)


def _is_zulip_event(evt):
    """Does this event claim the zulip source or land in the zulip:* key namespace? Case/space-insensitive
    on source, plus the normalized key (an odd source like 'zulip ' normalizes to 'zulip :raw')."""
    if not isinstance(evt, dict):
        return False
    return str(evt.get("source") or "").strip().lower() == "zulip" or C.normalize(evt).lower().startswith("zulip")


# The types an event's fields may have. JSON null always passes, and a field not listed here is not checked. A value
# of another type, e.g. a list as run_id, raises somewhere behind the queue and would halt all dispatch.
_EVENT_FIELDS = {
    **dict.fromkeys(("source", "event_name", "doer", "run_id", "comment", "account", "repo", "source_branch",
                     "target_ref", "head_sha", "web_url", "repo_path", "title", "body", *C.MAIL_FIELDS), (str,)),
    **dict.fromkeys(("task_id", "project_id", "comment_id", "mr_iid", "issue_iid", "project"), (int, str)),
    "issue": (int, str, dict),               # the issue number, or an MR's source issue
    "done": (bool,),
    **dict.fromkeys(("assignees", "labels", "label_ids"), (list, str)),
}
_TYPE_NAMES = {str: "a string", int: "an integer", dict: "an object", bool: "a boolean", list: "a list"}


def event_problem(evt):
    """Why this event can't be queued ("run_id must be a string"), or None. Names the field, never its value."""
    for name, types in _EVENT_FIELDS.items():
        value = evt.get(name)
        if value is not None and type(value) not in types:
            return f"{name} must be {' or '.join(_TYPE_NAMES[t] for t in types)}"
        if type(value) is list and any(v is not None and type(v) not in (str, int, dict) for v in value):
            return f"{name} may hold only strings, integers or objects"
    try:
        json.dumps(evt, allow_nan=False)      # the journal refuses NaN and infinity, at any depth
    except ValueError:
        return "numbers must be finite"
    return None


BROKER = None   # set in main()


class Handler(BaseHTTPRequestHandler):
    timeout = 30   # socket timeout, so an idle or slow client can't hold a handler thread forever

    def _body(self):
        """The raw POST body, or None once a 400 (bad Content-Length) or 413 (over MAX_BODY_BYTES) has been
        sent. No Content-Length reads nothing. Runs before any auth check, so it trusts nothing."""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if n < 0:
            self._reply(400, {"error": "bad Content-Length"})
            return None
        if n > MAX_BODY_BYTES:
            self._reply(413, {"error": f"body over {MAX_BODY_BYTES} bytes"})
            return None
        return self.rfile.read(n)

    def do_POST(self):
        try:
            return self._serve("POST")
        except StateError:
            log.exception("durable admission failed")
            return self._reply(503, {"ok": False, "error": "durable admission unavailable; not acknowledged"})

    def _serve(self, method):
        """Look the request up in access.ROUTES, before anything else, and answer it with the method that its line names:
        _route_<name>. A new route is a line there and a method here; without the line it is a 404 for everybody."""
        self._access = asked = access_gate.Request(self, BROKER, method, self.path.rstrip("/"))
        if asked.refusal:
            return asked.refuse()
        return getattr(self, "_route_" + asked.route.name)(asked)

    def _route_viewer(self, asked):
        return modhost.serve(self, asked.host)

    def _route_action(self, asked):
        return actions.serve(self, BROKER, asked.rest_of_action())

    _route_unknown_action = _route_action       # it answers what the actions are

    def _route_pane_pass(self, asked):
        return pane_pass.serve(self, asked)

    def _route_access(self, asked):
        return access_page.show(self, asked)

    def _route_access_file(self, asked):
        return access_page.show_file(self, asked)

    def _route_access_log(self, asked):
        return access_page.show_log(self, asked)

    def _route_access_start(self, asked):
        return access_page.start(self, asked)

    def _route_access_save(self, asked):
        return access_page.save(self, asked)

    def _route_web(self, asked):
        return web_files.serve(self, asked.rest)

    def _route_webhook_gitlab(self, asked):
        return self._forge_gitlab()

    def _route_webhook_gitlab_old(self, asked):
        # Deprecated alias, kept for one release so an existing webhook or forwarder keeps working.
        log.warning("DEPRECATED POST /forge/gitlab: point the webhook at /webhooks/gitlab, the old path goes away "
                    "in the next release")
        return self._forge_gitlab()

    def _route_webhook_github(self, asked):
        return self._forge_github()

    def _route_tracker(self, asked):
        """POST /tracker/<name>, what a connection sends. `github` and `gitlab` are the same as their older addresses; every
        added connection checks its own signature with its own secret, first and on the raw bytes."""
        name = asked.rest
        old = {"github": self._forge_github, "gitlab": self._forge_gitlab}.get(name)
        if old is not None and not connections.off(name):
            return old()
        tracker = connections.added(name) if name in tickets.MORE else None
        if tracker is None:
            return self._reply(404, {"error": "no such connection"})
        raw = self._body()
        if raw is None:
            return
        try:
            good = tracker.verify(self.headers, raw) is True
        except Exception as e:                    # an adapter that can't tell is a no
            log.warning("tracker/%s: the signature check failed (%s)", name, type(e).__name__)
            good = False
        if not good:
            return self._reply(401, {"error": "bad or missing signature"})
        try:
            payload = json.loads(raw)
        except (ValueError, TypeError, RecursionError):
            return self._reply(400, {"error": "bad json"})
        try:
            events_in = connections.receive(tracker, self.headers, payload)
        except Exception as e:                    # acknowledged, so the other side doesn't turn its webhook off
            log.warning("tracker/%s IGNORE a delivery it could not read (%s)", name, type(e).__name__)
            events_in = []
        for evt in events_in:
            if self._refused_event(evt):
                return
        keys = [BROKER.ingest(evt) for evt in events_in]
        self._reply(200, {"ok": True, "subject_keys": [k for k in keys if k]})

    def _route_drain(self, asked):
        return self._drain()

    def _route_canary(self, asked):
        return self._canary()

    def _route_rerun(self, asked):
        return self._rerun()

    def _route_reconcile(self, asked):
        return self._reconcile()

    def _route_move_to_front(self, asked):
        return self._move_to_front()

    def _route_message(self, asked):
        return self._message()

    def _route_catalog_refresh(self, asked):
        return self._catalog_refresh()

    def _route_event(self, asked):
        raw = self._body()
        if raw is None:
            return
        accept, _ = check_hmac(raw, self.headers.get("X-Broker-HMAC"), peer=self.client_address[0],
                               xff=self.headers.get("X-Forwarded-For"), ua=self.headers.get("User-Agent"))
        if not accept:
            return self._reply(401, {"error": "bad or missing X-Broker-HMAC"})
        try:
            body = json.loads(raw or b"{}")
        except (ValueError, TypeError) as e:
            return self._reply(400, {"error": f"bad json: {e}"})
        if not isinstance(body, dict):
            return self._reply(400, {"error": "body must be a JSON object"})
        if _is_zulip_event(body):             # zulip events are internal-only (zulip_wake), never HTTP
            log.warning("POST /event REJECT: source=zulip is not accepted over HTTP")
            return self._reply(403, {"error": "source=zulip is internal-only"})
        if connections.added(body.get("source")) is not None:    # it checks its own signature, at its own address
            log.warning("POST /event REJECT: this source has its own address, /tracker/<name>")
            return self._reply(403, {"error": "this connection only takes events at /tracker/<name>"})
        if self._refused_event(body):
            return
        key = BROKER.ingest(body)
        self._reply(200, {"ok": True, "subject_key": key, "dropped": key is None})

    def _refused_event(self, evt):
        """True once a 400 was sent for an event with a wrong-typed field. Runs before anything is queued."""
        problem = event_problem(evt)
        if problem is None:
            return False
        log.warning("%s REJECT: %s", self.path, problem)
        self._reply(400, {"ok": False, "error": problem})
        return True

    def _move_to_front(self):
        """Operator API, sharing the existing fail-closed /rerun and /drain identity."""
        if not verify_rerun_token(self.headers.get("X-Broker-Rerun-Token")):
            log.warning("MOVE-TO-FRONT REJECT: bad or missing X-Broker-Rerun-Token")
            return self._reply(401, {"error": "bad or missing X-Broker-Rerun-Token"})
        raw = self._body()
        if raw is None:
            return
        try:
            body = json.loads(raw or b"{}")
        except (ValueError, TypeError):
            body = None
        if not isinstance(body, dict):
            return self._reply(400, {"ok": False, "error": "body must be a JSON object"})
        code, out = BROKER.move_to_front(body.get("subject_key"), caller=RERUN_CALLER)
        return self._reply(code, out)

    def _message(self):
        """Operator-only POST /message {"subject_key", "text"}: hand a LIVE worker a message (same token as
        /rerun, auth first, fail-closed). Checks, delivery and UNTRUSTED framing are the dashboard action's
        (actions.send_message). The sender is api:<RERUN_CALLER>, like the dashboard's web:<user>, so it can
        never match a tracker username in an author check. The audit line has the text's length, never the text."""
        if not verify_rerun_token(self.headers.get("X-Broker-Rerun-Token")):
            log.warning("OPS-MESSAGE REJECT: bad or missing X-Broker-Rerun-Token peer=%s ts=%d",
                        _safe(self.client_address[0], 45), int(time.time()))
            return self._reply(401, {"ok": False, "error": "bad or missing X-Broker-Rerun-Token"})
        raw = self._body()
        if raw is None:
            return
        try:
            body = json.loads(raw or b"{}")
        except (ValueError, TypeError):
            body = None
        if not isinstance(body, dict):
            return self._reply(400, {"ok": False, "error": "body must be a JSON object"})
        code, out = actions.send_message(BROKER, body, f"api:{RERUN_CALLER}")
        if code == 200:
            log.info("OPS-MESSAGE key=%s caller=%s chars=%d ts=%d", _safe(body["subject_key"], 512),
                     _safe(RERUN_CALLER), len(body["text"]), int(time.time()))
        return self._reply(code, out)

    def _rerun(self):
        """Operator-only POST /rerun (see the RERUN_TOKEN_ENV block). Auth first, fail-closed."""
        raw = self._body()
        if raw is None:
            return
        if not verify_rerun_token(self.headers.get("X-Broker-Rerun-Token")):
            log.warning("OPS-RERUN REJECT: bad or missing X-Broker-Rerun-Token peer=%s ts=%d",
                        _safe(self.client_address[0], 45), int(time.time()))
            return self._reply(401, {"error": "bad or missing X-Broker-Rerun-Token"})
        try:
            body = json.loads(raw or b"{}")
        except (ValueError, TypeError) as e:
            return self._reply(400, {"error": f"bad json: {e}"})
        if not isinstance(body, dict):
            return self._reply(400, {"error": "body must be a JSON object"})
        code, out = BROKER.ops_rerun(body.get("task_id"), body.get("note"),
                                     **{k: body[k] for k in ("model", "reset_tries", "try_limit") if k in body})
        self._reply(code, out)

    def _reconcile(self):
        """Operator-only POST /reconcile (same X-Broker-Rerun-Token as /rerun and /drain). Auth first,
        fail-closed. Settles ONE durable `recovery` entry (an ambiguous prior launch) by explicit owner
        decision - the supported in-band exit for the broker-wide block a restart leaves behind. Body:
        {"subject_key": "vikunja:task:42", "decision": "retry"|"abandon", "note": "<optional>"}.
        With "intake_id" (from drain.dispatching_ids) instead of "subject_key" it settles a stuck intake row."""
        if not verify_rerun_token(self.headers.get("X-Broker-Rerun-Token")):
            log.warning("RECONCILE-REQ REJECT: bad or missing X-Broker-Rerun-Token peer=%s ts=%d",
                        _safe(self.client_address[0], 45), int(time.time()))
            return self._reply(401, {"error": "bad or missing X-Broker-Rerun-Token"})
        raw = self._body()
        if raw is None:
            return
        try:
            body = json.loads(raw or b"{}")
        except (ValueError, TypeError) as e:
            return self._reply(400, {"error": f"bad json: {e}"})
        if not isinstance(body, dict):
            return self._reply(400, {"error": "body must be a JSON object"})
        if "intake_id" in body:
            if "subject_key" in body:
                return self._reply(400, {"error": "send subject_key or intake_id, not both"})
            code, out = BROKER.reconcile_intake(body["intake_id"], body.get("decision"), body.get("note", ""))
            return self._reply(code, out)
        key = body.get("subject_key")
        if not isinstance(key, str) or not key:
            return self._reply(400, {"error": "subject_key must be a non-empty string"})
        # Pass the RAW note: a missing one is "" (fine), any non-string is refused 400 by
        # normalize_note BEFORE any mutation. A falsy non-string (0/false/[]) must NOT be
        # coerced to "" here or it would slip past the type check the reviewer blocked on.
        # An OMITTED note defaults to ""; an explicitly supplied JSON null is a non-string and is refused
        # 400 by normalize_note like any other (key present, value None), before any mutation.
        note = body["note"] if "note" in body else ""
        code, out = BROKER.reconcile_recovery(key, body.get("decision"), note)
        return self._reply(code, out)

    def _drain(self):
        # Reuse the existing fail-closed local admin identity; no new unauthenticated mutation path.
        if not verify_rerun_token(self.headers.get("X-Broker-Rerun-Token")):
            return self._reply(401, {"ok": False, "error": "bad or missing X-Broker-Rerun-Token"})
        raw = self._body()
        if raw is None:
            return
        try:
            body = json.loads(raw)
        except (ValueError, TypeError):
            return self._reply(400, {"ok": False, "error": "expected JSON with boolean enabled"})
        if not isinstance(body, dict) or type(body.get("enabled")) is not bool or set(body) != {"enabled"}:
            return self._reply(400, {"ok": False, "error": "expected only a boolean enabled"})
        return self._reply(200, {"ok": True, "drain": BROKER.set_drain(body["enabled"])})

    def _canary(self, read=False):
        if not verify_rerun_token(self.headers.get("X-Broker-Rerun-Token")):
            return self._reply(401, {"ok": False, "error": "bad or missing X-Broker-Rerun-Token"})
        if read:
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            ids = query.get("request_id", [])
            if set(query) != {"request_id"} or len(ids) != 1:
                return self._reply(400, {"ok": False, "error": "expected one request_id query parameter"})
            code, out = BROKER.canary_result(ids[0])
        else:
            raw = self._body()
            if raw is None:
                return
            try:
                body = json.loads(raw)
            except (ValueError, TypeError):
                body = None
            code, out = BROKER.start_canary(body)
        return self._reply(code, out)

    def _catalog_refresh(self):
        """ops-only POST /catalog/refresh (see the CATALOG_REFRESH_TOKEN_ENV block). Auth first,
        fail-closed; no body expected. Synchronous: invalidates + re-lists from GitLab right now and
        returns the result (never empties the catalog on a listing failure, see refresh_now())."""
        if self._body() is None:                      # drains the (unused) body; 400/413 already sent
            return
        if not verify_catalog_refresh_token(self.headers.get("X-Broker-Catalog-Refresh-Token")):
            log.warning("OPS-CATALOG-REFRESH REJECT: bad or missing X-Broker-Catalog-Refresh-Token peer=%s ts=%d",
                        _safe(self.client_address[0], 45), int(time.time()))
            return self._reply(401, {"error": "bad or missing X-Broker-Catalog-Refresh-Token"})
        ok, out = repo_catalog.refresh_now()
        log.info("OPS-CATALOG-REFRESH result=%s repos=%s added=%s removed=%s",
                 "ok" if ok else "FAIL", out.get("repos"), len(out.get("added") or []), len(out.get("removed") or []))
        self._reply(200 if ok else 503, out)

    def _forge_github(self):
        """Signed GitHub issue webhooks; existing forge author/repo gates still apply."""
        raw = self._body()
        if raw is None:
            return
        tracker = connections.ALL["github"]
        if not tracker.verify(self.headers, raw):
            return self._reply(401, {"error": "bad or missing X-Hub-Signature-256"})
        try:
            payload = json.loads(raw)
        except (ValueError, TypeError):
            return self._reply(400, {"error": "bad json"})
        keys = []
        for evt in tracker.normalize(self.headers, payload):
            if connections.author_allowed("github", evt.get("doer")):
                keys.append(BROKER.ingest(evt))
            else:
                log.info("webhooks/github IGNORE author=%s (not in ISSUE_AUTHOR_ALLOWLIST%s)", evt.get("doer"),
                         "" if connections.authors("github") else ", which is empty: issue intake is off")
        self._reply(200, {"ok": True, "subject_keys": keys})

    def _forge_gitlab(self):
        """Raw GitLab Issue Hook, through forge.normalize_gitlab_issue, into BROKER.ingest.
        Auth is X-Gitlab-Token (fail-closed, see forge.py), NOT X-Broker-HMAC: GitLab can't HMAC-sign, and
        the forwarder passes the body through untouched. A non-issue payload is acked 200 + ignored so GitLab
        doesn't auto-disable the hook (same for an author outside ISSUE_AUTHOR_ALLOWLIST, which admits nobody while
        empty); the issue-OPEN and author checks run again in Router.classify, and ISSUE_REPO_MAP at spawn."""
        raw = self._body()
        if raw is None:
            return
        if not forge.verify_gitlab_token(self.headers.get("X-Gitlab-Token")):
            return self._reply(401, {"error": "bad or missing X-Gitlab-Token"})
        try:
            payload = json.loads(raw or b"{}")
        except (ValueError, TypeError) as e:
            return self._reply(400, {"error": f"bad json: {e}"})
        if cd.enabled() and isinstance(payload, dict) and payload.get("object_kind") == "pipeline":
            # CD hand-off (only when CD_ENABLED; otherwise a pipeline hook falls through to the
            # original "not a gitlab issue event" ack below). Off-thread with an immediate 200: the GitLab API/zbus
            # calls can take seconds and GitLab disables a hook that times out.
            cd.in_background(cd.handle_pipeline, payload, BROKER.config.data.get("deploy-paths"), name="cd-pipeline",
                             comment=poster.post_comment, dm=notify.dm, dm_ops=notify.wake_ops)
            return self._reply(200, {"ok": True, "cd": "pipeline event accepted"})
        if isinstance(payload, dict) and payload.get("object_kind") == "note":
            evt = forge.normalize_gitlab_mr_note(payload)
            if evt is None:
                return self._reply(200, {"ok": True, "ignored": "not an eligible MR note"})
            key = BROKER.ingest(evt)
            return self._reply(200, {"ok": True, "subject_key": key, "dropped": key is None})
        evt = forge.normalize_gitlab_issue(payload)
        if evt is None:
            return self._reply(200, {"ok": True, "ignored": "not a gitlab issue event"})
        if self._refused_event(evt):
            return
        if not connections.author_allowed("gitlab", evt.get("doer")):
            log.info("webhooks/gitlab IGNORE author=%s project=%s (not in ISSUE_AUTHOR_ALLOWLIST%s)",
                     evt.get("doer"), evt.get("project"),
                     "" if connections.authors("gitlab") else ", which is empty: issue intake is off")
            return self._reply(200, {"ok": True, "ignored": "author not in ISSUE_AUTHOR_ALLOWLIST"})
        key = BROKER.ingest(evt)
        self._reply(200, {"ok": True, "subject_key": key, "dropped": key is None})

    def do_GET(self):
        return self._serve("GET")

    def _route_canary_result(self, asked):
        try:
            return self._canary(read=True)
        except StateError:
            return self._reply(503, {"ok": False, "error": "durable state unavailable"})

    def _route_sign_in(self, asked):
        return oidc.serve(self, asked.route.path)

    def _route_viewer_status(self, asked):
        if not asked.host:
            return self._reply(404, {"error": "not found"})
        status = asked.host.status(self.headers, asked.opens)
        return self._reply(200, asked.view.modules(status) if asked.view else status)

    # Dashboard: READ-ONLY insight into what is running and its state. Its control verbs are a separate
    # POST path, actions.py. Every check is made IN THE APP (loopback :8787 is reachable by anything on the
    # host; the reverse-proxy IP guard is documented defense-in-depth only).
    def _route_state(self, asked):
        try:
            return self._reply(200, dash.snapshot(BROKER, cap=CONCURRENCY, hist=dash.hist_param(self.path),
                                                  view=asked.view))
        except Exception as e:
            log.exception("dash snapshot failed: %s", e)
            return self._reply(500, {"ok": False, "error": "the state could not be read, see the broker's log"
                                     if asked.view else str(e)})

    def _route_run(self, asked):
        """Read-only status of one subject (dash.run_status)."""
        return self._reply(*dash.run_status(BROKER, asked.subject, asked.view))

    def _route_fleet_status(self, asked):
        """Read-only state of each standing agent (fleetctl/status.py)."""
        fleet = fleet_status.detail(*_fleet_parts())
        if fleet is None:
            return self._reply(404, {"ok": False, "error": "fleetctl is off"})
        return self._reply(200, {"ok": True, **(asked.view.fleet_status(fleet) if asked.view else fleet)})

    def _route_stream(self, asked):
        """Live transcript SSE (default OFF; key/uuid checks + cap live in stream.py)."""
        return stream.serve(self, BROKER, asked.rest)

    def _route_stream_status(self, asked):
        """What /stream/<key> would answer (403/404/503), without opening a stream (for dash labels)."""
        return stream.probe(self, BROKER, asked.rest)

    def _route_history(self, asked):
        """Replay a PREVIOUS session's recorded transcript (same auth/cap as /stream; see stream.py)."""
        return stream.serve_past(self, asked.rest, BROKER)

    def _route_actions(self, asked):
        return actions.whoami(self)

    def _route_settings(self, asked):
        return actions.settings_view(self)

    def _route_setup(self, asked):
        return settings_edit.show(self, BROKER, asked)

    _route_setup_import = _route_setup_lists = _route_setup_restart = _route_setup

    def _route_setup_change(self, asked):
        return settings_edit.change(self, BROKER, asked)

    def _route_rerun_options(self, asked):
        return actions.rerun_view(self, BROKER, asked.rest)

    def _route_page(self, asked):
        b = dash.module_page([dict(name=n, label=m.config["label"], child=bool(m.config["cmd"]))
                              for n, m in asked.host.modules.items() if asked.opens(m)]
                             if asked.host else [], sign_out=identity.mode() == "oidc" and not asked.looks_as)
        if asked.looks_as:
            b = access_page.look(b, asked)
        b = b.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self._no_frame()
        self.end_headers()
        return self.wfile.write(b)

    def _route_health(self, asked):
        """With a rules file only `ok` and the status code, unless the caller may see all work."""
        full = asked.rules is None or asked.can("work.see")
        try:
            drain = BROKER.drain_status()
        except StateError:
            return self._reply(503, {"ok": False, "error": "durable state unavailable"} if full else {"ok": False})
        healthy = not (drain["error"] or drain["recovery_required"] or drain["dispatching"])
        if not full:
            return self._reply(200 if healthy else 503, {"ok": healthy})
        health = {"ok": healthy, "drain": asked.view.recovery(drain) if asked.view else drain,
                  "pending": len(BROKER.coalescer.pending),
                  "live_workers": drain["live_workers"],
                  "echo_dropped": BROKER.echo_guard.dropped,
                  "allowlist_rejected": BROKER.rejected,
                  "deduped": BROKER.coalescer.deduped,
                  "hmac": {"mode": hmac_mode(), **HMAC_STATS},
                  "events": events.stats(),
                  "worker_sandbox": _worker_sandbox(),
                  # the EFFECTIVE allowlist this process enforces (usernames only; [] = issue intake off),
                  # so an external check can prove a given account is not admitted without trusting files
                  "issue_author_allowlist": sorted(routing.ISSUE_AUTHOR_ALLOWLIST)}
        # zulip counters, only while a zulip listener can run; getattr: a minimal/fake broker may lack it
        zh = BROKER.zulip_wake.health() if getattr(BROKER, "zulip_wake", None) else None
        agents = asked.rules is None or asked.can("agents.see")
        if agents and zh and (zh.get("wake_enabled") or zh.get("autoreply_enabled")):   # its listeners are named after them
            health["zulip"] = zh
        # information only: a stuck sweep shows here and never changes `ok` or the status code
        fleet = fleet_status.summary(*_fleet_parts()) if agents else None
        if fleet is not None:
            health["fleetctl"] = fleet
        return self._reply(200 if healthy else 503, health)

    def _route_home(self, asked):
        """People who open the bare address land on the dashboard; the JSON is at /health and /state. This only
        redirects, so it needs no check: /dash.html makes its own."""
        self.send_response(302)
        self.send_header("Location", "/dash.html")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _no_frame(self):
        # The dash carries write buttons; a page that frames it could trick a click onto one (clickjacking).
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")

    def _reply(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b))); self._no_frame(); self.end_headers(); self.wfile.write(b)

    def log_message(self, *a):
        pass


def _worker_sandbox():
    """The mode new worker launches use, for /health. Never a path or an error text: /health has no login."""
    try:
        return "off" if sandbox.check() is None else "bwrap"
    except Exception:       # a launch refuses and logs the reason; /health must still answer
        return "invalid"


def _fleet_parts():
    """The running fleetctl parts in fleetctl/status.py's order, None for one that is off (main() sets them)."""
    return [getattr(BROKER, name, None) for name in ("fleet_supervisor", "fleet_clear", "fleet_context")]


def _tick_loop():
    while True:
        time.sleep(C.TICK)
        try:
            BROKER.tick()
        except Exception as e:
            log.exception("tick error: %s", e)


def _reload_on_hup():
    """SIGHUP handler. Config.reload doesn't raise, but an exception here would come out of serve_forever and
    stop the broker (and every worker thread with it), so anything unexpected is logged and the old config stays.
    The access rules are only marked: the next request reads them, so nothing here waits for a lock.
    Also invalidate the repo catalog memo (cheap, no network here; the next get_catalog() call does
    the real GitLab re-list) so a SIGHUP-driven hot-reload picks up a just-added repo too, same as config/.
    repo_catalog.invalidate() is lock-free by design specifically so this signal handler (which always runs
    on the main thread) can never block on a worker thread's _LOCK held across a GitLab refresh's network I/O."""
    access_file.RULES.reread = True
    try:
        BROKER.config.reload()
    except Exception:
        log.exception("config reload failed, keeping the previous config")
    try:
        from routing_overrides import OVERRIDES
        OVERRIDES.reload(force=True, blocking=False)
    except Exception:
        log.exception("routing overrides reload failed, keeping the previous config")
    try:
        repo_catalog.invalidate()
    except Exception:
        log.exception("repo catalog invalidate-on-SIGHUP failed, keeping the previous catalog memo")


def check_start():
    """What can stop a broker at its start, once all modules are imported, without starting one. settings_edit.py runs it
    in a child process before it saves anything."""
    C.reviews_first()
    routing.check_default_model(routing._NATIVE_FALLBACK_MODEL, models.table() is not None)
    fleet_launcher.settings()
    identity.check_config()
    access_gate.access.emergency_admins(os.getenv("BROKER_ACCESS_ADMIN") or "")
    modhost.configuration()


def main():
    global BROKER
    sandbox.check()                         # fail closed before any broker threads or HTTP listener start
    identity.check_config()                 # same: an unknown BROKER_AUTH_MODE or unusable OIDC settings refuse startup
    access_gate.check_config()              # same for BROKER_ACCESS_ADMIN; a broken rules file is only logged
    write_grant.log_startup()
    PromptLoader(PROMPTS_DIR, APPROVED_PROMPTS).warn_override_drift(
        os.path.join(config_paths.HERE, "approved-prompts.json"))
    warn_ignored_site_copies(config_paths.ignored_site_prompt_copies(),
                             os.path.join(config_paths.HERE, "prompts"))
    host = modhost.Host()   # validate optional module config before dispatch threads start
    BROKER = Broker()
    # item N1: sweep stale inbox-chat-mcp-*.json ONCE, here at real process startup,
    # never from CCAdapter.__init__ (object construction), which the test suite calls ~117 times and which
    # runs as the SAME uid as any live broker, so a __init__-time sweep was deleting a live inbox-chat
    # worker's in-use merged MCP config on every `tools/check.sh` run. Best-effort; never fatal to startup.
    _sweep_stale_inbox_chat_mcp_configs()
    # same posture, a prior broker's SIGKILL skips _run_worker's finally (and so its
    # per-worker thread_dir shutil.rmtree), leaving an eph-thread-* dir under _ZULIP_THREAD_ROOT forever.
    # Sweep once, here, at real process startup; best-effort, never fatal to startup.
    _sweep_stale_thread_dirs()
    test_environment.sweep_tmpdirs()        # the runs' temp folders, same posture
    launch_check.log_startup(BROKER.router.rows, BROKER.adapter.harness_binary)
    site_env.SAVED.keep_copy()
    signal.signal(signal.SIGHUP, lambda *a: _reload_on_hup())   # hot-reload
    threading.Thread(target=_tick_loop, daemon=True).start()
    BROKER.liveness.start()                                           # broker-owned liveness sweep
    BROKER.zulip_wake.start()                                         # no-op unless a ZULIP_* flag is on
    # Each None unless its FLEETCTL_* flag is on, and all None with FLEETCTL_ROLE=separate. The heartbeat, the last part,
    # runs on its own and has nothing to report here.
    BROKER.fleet_supervisor, BROKER.fleet_clear, BROKER.fleet_context = (
        fleet_service.start_embedded()[:fleet_service.STATUS_PARTS])
    if not site_env.push_hosts():   # fail closed, but say why every worker push will be refused
        log.warning("BROKER_PUSH_HOSTS unset (no %s): every worker branch push will be refused", site_env.SITE_ENV)
    if site_env.bad_push_hosts():   # e.g. "https://h" or "h/path" never matches a push URL, so it allows nothing
        log.warning("BROKER_PUSH_HOSTS entries %s are not host or host:port and will never match a push URL",
                    site_env.bad_push_hosts())
    if BIND_HOST != LOOPBACK and identity.mode() == "oidc":
        log.warning("BIND_HOST=%s: the broker is not limited to %s and speaks plain HTTP, so put a proxy with TLS in "
                    "front of it (docs/security.md)", BIND_HOST, LOOPBACK)
    elif BIND_HOST != LOOPBACK:
        log.warning("BIND_HOST=%s: the broker is not limited to %s. The dashboard has no login, so anyone who can "
                    "reach this address can read it; put a firewall or an authenticating proxy in front "
                    "(docs/security.md)", BIND_HOST, LOOPBACK)
    if routing.FLEET_ASSIGNEE_ALT and not provenance.LEASE_PATTERN:
        log.warning("LAUNCHER_LEASE_PATTERN unset: agents the launcher starts are not assigned to their tickets, and "
                    "edits by their leased names count as a person's")
    if routing.bad_runner_seed_paths():   # a seed keyed on a path that no longer exists silently misses (2026-10-31)
        log.warning("CODE_REPO_RUNNER_SEEDS/CODE_REPO_RUNNERS key(s) %s do not exist as directories, so their "
                    "runner never applies and those repos fall through to the route default",
                    ", ".join(routing.bad_runner_seed_paths()))
    for line in loosened_defaults():
        log.warning("safety default loosened: %s", line)
    log.info("eph-broker up on %s:%d  concurrency=%d hmac_env=%s", BIND_HOST, PORT, CONCURRENCY, HMAC_SECRET_ENV)
    log_hmac_startup()
    log.info("sign-in: BROKER_AUTH_MODE=%s", identity.mode())
    server = ThreadingHTTPServer((BIND_HOST, PORT), Handler)
    BROKER.restart.stop = lambda: server.shutdown()     # looked up only when a restart needs it
    if not host.modules:
        server.serve_forever()
        if BROKER.restart.leaving:               # a restart from the page; a server that ends otherwise just returns
            BROKER.restart.leave()
        return
    BROKER.module_host = host
    # SIGTERM must unwind just like Ctrl-C so supervised children do not outlive us.
    signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))
    try:
        host.start()
        server.serve_forever()
    finally:
        host.stop()
    if BROKER.restart.leaving:
        BROKER.restart.leave()


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        C.selftest(); sys.exit(0)             # CI gate: the verbatim coalescer self-test
    main()

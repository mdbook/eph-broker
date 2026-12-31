#!/usr/bin/env python3
"""routing.py: subject_key to Route(domain, cwd/worktree base, env, prompt_class, model, read_only).

Phase-1 ships ONE row: `vikunja:task` assigned-to / labelled `ansible` routes to the ansible domain,
first worker READ/REPORT-ONLY (proving subject = ansible). model is resolved via `fleet-model.sh
ansible`, NOT hard-coded, so a fleet-mode change moves the worker's model too.

Value-free: no secrets. ZBUS_ENV / repo path are references, not credentials.
"""
import fnmatch, hashlib, os, re, html, json, subprocess, logging, math
from dataclasses import dataclass, field, replace
from typing import Optional

import provenance
import site_env  # noqa: F401  load the site overlay before the env reads below
import config_paths
import inbox_accounts
import runtime_settings
import tickets
import connections
import cd   # reused by the tiered MR review below for cd._patterns(tier_cfg, repo) - its Full-path glob
            # CATEGORIES, keyed fresh per call to the MR's own repo/site-config (never its
            # classify_paths()/DEFAULT_FULL_REPOS logic, a stricter deploy-MERGE-gate axis); no circular
            # import (cd.py imports gitlab_mr + site_env, never routing).

log = logging.getLogger("eph-broker.routing")
_RUNTIME_ROWS = {}   # id(startup template) -> live settings; resolved/running routes are never rewritten

FLEET_MODEL_SH = os.getenv("FLEET_MODEL_SH", "")   # from site.conf; unset means resolve_model uses the fallback model


def _zbus_env(name):
    """A row's bus identity is the bot-env PATH in env var `name` (site.conf). Unset means no ZBUS_ENV at all,
    so the worker has no bus identity (fail closed), never an empty one."""
    v = os.getenv(name, "")
    return {"ZBUS_ENV": v} if v else {}

# Built-in row triggers. An EMPTY trigger leaves its row out of PROFILES (nothing routes there). The rows the
# public tree ships a signed prompt for (code, general, mr-review, issues) default to eph-named triggers; every
# other built-in row needs site plumbing (its repo, accounts, launcher, prompt) and defaults to off, so a site
# turns it on by naming its trigger in site.conf / broker.yaml `settings`.
# Any other kind of worker is a row of your own in routes.json (docs/routes.md), with a prompt you wrote and signed.

# Base dir where per-account inbox MCP config files live (`<dir>/<account>.json`).
# EXPOSED so per-account google-workspace (and Hindsight) OAuth configs can be filled in out of band; this code
# NEVER authors those (secret bytes). An inbox row carries it as mcp_config_dir; cc.build_argv reads it.
INBOX_MCP_CONFIG_DIR = os.getenv("INBOX_MCP_CONFIG_DIR", os.path.expanduser("~/.config/eph-broker/inbox-mcp"))
# Compatibility alias for the operator escalation recipient; fleet DMs use AGENT_DM_RECIPIENTS.
INBOX_CHAT_OPS_DM = os.getenv("OPS_HANDLE", "")

# The label that DEFINES the code change-proposer write row (same env-override pattern
# as the ansible/wiki rows). A Vikunja ticket carrying this label routes to the code-capable profile; its
# absence stays read-only (capability is label-DECLARED, never inferred). See _CODE_ROW below.
CODE_ROW_LABEL = os.getenv("CODE_ROW_LABEL", "eph:code-change")
# A narrower UI label selects the browser-required Claude Code row before the generic code row.
CODE_UI_ROW_LABEL = os.getenv("CODE_UI_ROW_LABEL", "eph:code-ui")

# Assignee tier: the ASSIGNEE username that routes a Vikunja task to the code change-proposer
# row WITHOUT requiring the eph:code-change LABEL. Unlike the *_ROW_LABEL knobs (matched against the
# assignee+label UNION), this is matched against the event's ASSIGNEES ONLY, by EXACT membership
# (see _assignee_signal_predicates). Env-overridable, same spirit as the label knobs. Routed as a FALLBACK
# tier AFTER the narrow-label rows (an explicit label still wins first-match) and BEFORE the general row.
DEV_ASSIGNEE = os.getenv("DEV_ASSIGNEE", "eph-code")


# Assignee tier (general mirror of DEV_ASSIGNEE): the ASSIGNEE username that routes a Vikunja
# task to the GENERAL worker row WITHOUT requiring the eph:general LABEL. Matched assignee-ONLY, by EXACT
# membership (_assignee_signal_predicates), exactly like DEV_ASSIGNEE; an "eph" LABEL does NOT match here.
# Env-overridable. Routed as a FALLBACK tier AFTER the narrow-label + @dev rows and BEFORE the general LABEL
# row (both point at the identical _GENERAL_ROW, so order between them is stamp-insensitive).
# The default assignee is "eph", which matches the general worker's own bus identity, so you assign @eph.
FLEET_ASSIGNEE = os.getenv("FLEET_ASSIGNEE", "eph")
# A SECOND fleet assignee, but NOT a general-worker alias: @fleet routes to the interactive TFA row
# (_TFA_ROW, domain "tfa"; app.ingest launches spawn.sh, a long-lived tmux agent), NOT the general
# worker. (It first aliased @eph; it was later split out as the TFA trigger. See the PROFILES
# entry below.) Same assignee-ONLY, EXACT-membership predicate as FLEET_ASSIGNEE; env-overridable.
FLEET_ASSIGNEE_ALT = os.getenv("FLEET_ASSIGNEE_ALT", "")

# General-purpose worker: the label that DEFINES the general row. Routed
# LAST in PROFILES so the narrow labels (ansible/wiki/code) win first; a ticket carries this ONLY when a human
# deliberately hands it to a broad-tool worker. capability is label-DECLARED, never inferred.
GENERAL_ROW_LABEL = os.getenv("GENERAL_ROW_LABEL", "eph:general")

# The worktree-target repos a general worker may cut from: an explicit ALLOWLIST so the worktree target is
# BOUNDED even though the toolset isn't. A ticket's declared target repo (or the row
# default) must be in this set or the spawn fails closed (general_repo_allowed()). Env-overridable
# (colon-separated) so an operator widens it without a code change. Set in site.conf; unset means empty (admits nothing).
GENERAL_REPO_ALLOWLIST = set(filter(None, os.getenv("GENERAL_REPO_ALLOWLIST", "").split(":")))


def general_repo_allowed(repo_path):
    """True iff repo_path is in the general worker's worktree-target allowlist (fail-closed: unknown gives False)."""
    return repo_path in GENERAL_REPO_ALLOWLIST


def general_inferred_repo_allowed(repo_path):
    """The general row's gate for a repo the inference ladder resolved: the general allowlist,
    plus, while general_repo_infer_enabled, any non-denied repo_catalog repo's local checkout / cache clone
    (like code_repo_allowed). Used ONLY on that spawn path; routes.json validation and the config-row spawn
    gate keep general_repo_allowed, so they never widen or fetch the GitLab catalog."""
    if general_repo_allowed(repo_path):
        return True
    if repo_path and general_repo_infer_enabled():
        import repo_catalog
        return repo_catalog.path_allowed(repo_path)
    return False


def general_repo_infer_enabled():
    """The general row runs the repo inference ladder when a ticket has no `repo:` path: a
    confident pick cuts from that catalog repo, the row default is used only when the ticket names no repo at
    all. Needs REPO_INFER_ENABLED; GENERAL_REPO_INFER_ENABLED (default on) opts the general row back out."""
    return repo_infer_enabled() and _flag("GENERAL_REPO_INFER_ENABLED", "1")


# Directories a routes.json "read" row may name as its `workdir` (a persistent cwd that loads its own charter and
# .claude/ settings, see Route.workdir). Colon list; unset = none, so no row can run outside a worktree.
# Read at call time so a test or a unit restart sees the current env.
def route_workdir_allowed(path):
    """True iff path is in ROUTE_WORKDIR_ALLOWLIST (fail-closed: unset or unknown gives False)."""
    return bool(path) and path in set(filter(None, os.getenv("ROUTE_WORKDIR_ALLOWLIST", "").split(":")))


# The worktree-target repos the CODE worker may cut from. Sibling of GENERAL_REPO_ALLOWLIST. The code
# path previously had NO override at all: every Vikunja ticket cut the hardcoded
# `CODE_REPO_PATH` default (one fixed repo), so a ticket about any other repo produced a worker that
# correctly refused the mismatch and never reached an MR (four occurrences). The
# declared-repo mechanism already existed but was wired ONLY for the general row; this mirrors it onto the
# code row so a `repo:<abs-path>` token works there too. Env-overridable, fail-closed on anything unlisted.
CODE_REPO_ALLOWLIST = set(filter(None, os.getenv("CODE_REPO_ALLOWLIST", "").split(":")))


def code_repo_allowed(repo_path):
    """True iff repo_path is in the code worker's worktree-target allowlist (fail-closed: unknown gives False).
    With REPO_INFER_ENABLED on, the allowlist ALSO admits any non-denied repo_catalog repo's local
    checkout / cache clone (catalog unavailable means legacy list only, fail-closed)."""
    if repo_path in CODE_REPO_ALLOWLIST:
        return True
    if repo_infer_enabled():
        import repo_catalog
        return repo_catalog.path_allowed(repo_path)
    return False


# Repo auto-infer. DEFAULT OFF: with both flags unset the code row behaves byte-identically to before
# (no `repo:` line gives a fail-closed reject). SHADOW=1 (flag still off) logs what the ladder WOULD pick while
# still requiring the token. Read at call time so a test (or a unit restart) sees the current env.
# `default` lets a flag default ON (e.g. comment_respawn_enabled below) while every existing caller
# (bare `_flag(name)`) keeps its OFF-by-default behaviour unchanged.
def _flag(name, default="0"):
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


def repo_infer_enabled():
    return _flag("REPO_INFER_ENABLED")


def repo_infer_shadow():
    return _flag("REPO_INFER_SHADOW")


# A HUMAN comment on a ticket the ladder parked re-runs the ladder with the comment text.
# DEFAULT OFF; only acts with REPO_INFER_ENABLED also on (the rerun spawn goes through the same ladder).
def repo_infer_comment_rerun_enabled():
    return _flag("REPO_INFER_COMMENT_RERUN_ENABLED")


# Push with ONE namespace-wide token for any catalog repo that has no per-repo
# credential line. DEFAULT OFF: when off, repo_catalog.has_push_cred / ensure_clone / publish_mr are unchanged.
def repo_push_broad_cred_enabled():
    return _flag("REPO_PUSH_BROAD_CRED_ENABLED")


# Code rows (and their equivalents on hermes/codex) run CLASSIFIER-JUDGED Bash - the SAME
# `--permission-mode auto` + hard deny-floor mechanism the general row already uses (see
# adapters.cc.capability_tool_grant's "code" branch) - instead of being limited to a FIXED test-runner MENU
# (CODE_REPO_RUNNERS, else "none"/a guessed default). A repo's own declared test command stays a pre-allowed
# fast path (no judge round-trip); anything else now reaches the classifier instead of being flatly
# unreachable, which is what left every undeclared repo's code worker unable to run its tests at all.
# DEFAULT OFF (fix round 7): merging must not flip every native code turn on its own - ops enables it
# EXPLICITLY (CODE_JUDGED_BASH_ENABLED=1) after deploy, once the residual below is accepted. OFF (the
# default) restores the old fixed-menu-only, acceptEdits behaviour byte-for-byte (resolve_test_runner's
# catalog-none / marker-detect ladder is what the off path consults; see resolve_declared_test_runner below
# for the judged-mode resolver).
#
# RECORDED DESIGN RESIDUAL (ops decides on enable; NOT fixed here): every allowed runner executes
# worker-writable code (a repo's conftest.py, tests/*.sh), so write-then-run is judge-free exec as the broker
# uid - which can read the broker's env files and git credentials. Turning this flag on is gated on accepting
# (or separately mitigating) that.
def code_judged_bash_enabled():
    return _flag("CODE_JUDGED_BASH_ENABLED", "0")


# Portcullis (the PreToolUse Bash adjudicator) for the CODE worker. The code lane has no Bash allow-list: a
# small hard deny-floor (cc._CODE_ADJUDICATED_DENIED, also enforced actively by a floor-guard hook ordered
# alongside Portcullis) plus this hook decide every Bash call. Both knobs are deployment
# config, never hardcoded: CODE_PORTCULLIS_HOOK is the hook's shell command (e.g. "python3 /path/gate-hook.py")
# and CODE_PORTCULLIS_GATE_DIR is the worker-only gate dir the hook reads via PORTCULLIS_GATE_DIR. The dir
# must exist and hold BOTH a `mode` file = enforce AND a `full` file = on (enforce alone blocks every call,
# fail closed; a missing/off/shadow dir would leave the hook inert). Point it at an ephemeral-worker dir,
# NEVER a standing agent's. Read at call time. Returns (hook_cmd, gate_dir) or None when unset; a half-set
# pair or an unarmed dir is refused (warned) and the code lane keeps its legacy allow-list grant, so the
# allow-list is never removed without a live adjudicator in its place.
def _gate_file(gate, name):
    try:
        with open(os.path.join(gate, name), encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return None


# Portcullis 0.3 (opt-in, CODE_PORTCULLIS_ADDRESS): the hook asks a server. There is no gate dir and no mode/full
# file (modes live on the server, per agent name), and the two 0.2 settings above are not read. A bad 0.3 setting
# raises, so the spawn is refused. It never falls back to 0.2 or to the legacy allow-list grant.
def code_portcullis_03():
    """(bin, address) when CODE_PORTCULLIS_ADDRESS is set, None when it is not. ValueError on a bad setting."""
    from adapters.hermes_gate.providers import portcullis03
    try:
        return portcullis03.settings(os.environ, "CODE_PORTCULLIS_ADDRESS", "CODE_PORTCULLIS_BIN")
    except ValueError as e:
        raise ValueError(f"refusing to spawn: {e} (fail-closed)") from e


def portcullis_agent(route, key):
    """A worker's Portcullis 0.3 name, eph-<code|infra|general>-<ticket id>: from the row and the broker's own
    subject key, never from ticket text. A subject with no tracker ticket id (a forge issue, an MR note, a canary)
    gets `x` + a hash of its key instead, so it can't collide with a ticket id."""
    lane = "general" if route.capability == "general" else "infra" if route.domain == "infra" else "code"
    tid = tickets.vikunja_id(key)
    return f"eph-{lane}-{tid}" if tid is not None else \
        f"eph-{lane}-x{hashlib.sha256(str(key).encode()).hexdigest()[:12]}"


def code_portcullis(agent=None):
    """The code lane's hook as (command, gate_dir), or None for the legacy grant. With 0.3 configured the command is
    complete, gate_dir is None, and `agent` (portcullis_agent) is required."""
    v03 = code_portcullis_03()
    if v03:
        from adapters.hermes_gate.providers import portcullis03
        return portcullis03.command(*v03, agent), None
    cmd = os.getenv("CODE_PORTCULLIS_HOOK", "").strip()
    gate = os.path.expanduser(os.getenv("CODE_PORTCULLIS_GATE_DIR", "").strip())
    if not cmd and not gate:
        return None
    if not cmd or not os.path.isabs(gate):
        log.warning("CODE_PORTCULLIS_HOOK and an absolute CODE_PORTCULLIS_GATE_DIR must be set together; "
                    "code workers spawn WITHOUT the Portcullis hook (legacy allow-list grant)")
        return None
    if _gate_file(gate, "mode") != "enforce" or _gate_file(gate, "full") != "on":
        log.warning("CODE_PORTCULLIS_GATE_DIR %s is missing or not armed (needs mode=enforce and full=on); "
                    "code workers keep the legacy allow-list grant", gate)
        return None
    return cmd, gate


def resolve_declared_test_runner(repo_path, runner_map=None):
    """The PRE-ALLOWED (classifier-bypassed) test-runner KEY for a judged-mode code worker: an explicit
    CODE_REPO_RUNNERS/CODE_REPO_RUNNER_SEEDS map entry for repo_path (e.g. a checked-in `repo-test` /
    `./run-tests.sh` declaration, or any other reviewed key such as `venv`/`pytest`/`npm`), else None.

    Unlike resolve_test_runner (the legacy/rollback resolver below, still used when
    code_judged_bash_enabled() is off), this NEVER forces "none" for a repo admitted only by repo inference
    and NEVER marker-detects a default for an allowlisted repo (that guessing is exactly what produced the
    wrong runner for venv-dependent / shell-test repos). Under judged mode an UNDECLARED repo simply has no
    fast-path grant at all: the worker's Bash goes to the classifier instead (capability_tool_grant's judged
    arm), never a guessed runner. Pure function; runner_map threadable for tests (default: CODE_REPO_RUNNERS,
    i.e. the merged CODE_REPO_RUNNER_SEEDS + CODE_REPO_RUNNERS env maps)."""
    runner_map = CODE_REPO_RUNNERS if runner_map is None else runner_map
    return runner_map.get(repo_path)


def repo_infer_rerun_users():
    """Vikunja usernames (besides the ticket's creator) whose comment may re-run a parked ladder (the
    operator). REPO_INFER_RERUN_USERS, comma-separated; "" means the ticket creator only."""
    return {u.strip().lower() for u in os.getenv("REPO_INFER_RERUN_USERS", "").split(",") if u.strip()}


# Generalizes the repo-parked-only comment rerun: a HUMAN comment on
# ANY OPEN ticket that routes by ASSIGNEE or an "eph:"-prefixed LABEL (see comment_respawn_domains), with
# NO live worker for its key, re-spawns the same row (app.Broker._comment_respawn). DEFAULT ON, behind
# its own env flag for rollback: set COMMENT_RESPAWN_ENABLED=0 to
# disable. Read at call time, same spirit as every other flag here.
def comment_respawn_enabled():
    return _flag("COMMENT_RESPAWN_ENABLED", "1")


def comment_respawn_domains():
    """The row DOMAINS eligible for comment-respawn: every row whose ticket routes by
    ASSIGNEE (DEV_ASSIGNEE maps to code, FLEET_ASSIGNEE to general) or by an "eph:"-prefixed LABEL
    (CODE_ROW_LABEL=eph:code-change maps to code, GENERAL_ROW_LABEL=eph:general to general). FLEET_ASSIGNEE_ALT
    ("fleet" maps to tfa) is EXCLUDED on purpose: a TFA is a long-lived interactive tmux agent launched OUTSIDE
    the coalescer (app.Broker._launch_tfa): it does not "spin down" the way a one-shot ephemeral worker
    does, there is no coalescer liveness to check for it, and comment-respawn has no meaning there. Derived
    from PROFILES so the env knobs (DEV_ASSIGNEE, FLEET_ASSIGNEE, CODE_ROW_LABEL, GENERAL_ROW_LABEL, ...)
    stay the single source of truth; a future "eph:"-prefixed label row is automatically included."""
    domains = set()
    for entry in PROFILES:
        signal, tmpl = entry[1], entry[2]
        factory = entry[3] if len(entry) > 3 else _label_signal_predicates
        if tmpl.domain == "tfa":
            continue
        if factory in (_assignee_signal_predicates, _assignee_label_signal_predicates,
                       _assignee_or_label_signal_predicates, _exact_label_signal_predicates) or (
                factory is _label_signal_predicates and str(signal).strip().lower().startswith("eph:")):
            domains.add(tmpl.row_key)
    return domains


def park_assignees(row_key):
    """Lowercased assignees whose ticket keeps a repo-ladder park (adapter repo_parked marker = the parking
    row's key) alive: the trigger assignee(s) of the plain-assignee PROFILES rows for that row (DEV_ASSIGNEE
    for code, FLEET_ASSIGNEE for general). An unknown/legacy marker falls back to DEV_ASSIGNEE,
    the only row that parked before. Derived from PROFILES so the env knobs stay the source of truth."""
    out = {str(entry[1]).strip().lower() for entry in PROFILES
           if len(entry) > 3 and entry[3] is _assignee_signal_predicates and entry[2].row_key == row_key
           and str(entry[1]).strip()}
    return out or {DEV_ASSIGNEE.lower()}


def comment_respawn_domain(assignees, labels, rows=None):
    """Which comment-respawn-eligible domain (see comment_respawn_domains) a ticket with these FRESH
    assignees/labels routes to, or None if it matches none of them (including "no row at all"). `assignees`
    /`labels` are read off a ticket fetch taken AT RESPAWN time; the comment event itself carries neither
    (see app.Broker._comment_respawn). Reuses each row's own STRICT classify_pred against a synthetic evt,
    so the exact routing rule (whole assignee or label names) is defined ONCE in PROFILES,
    never duplicated here. `rows` is threadable for tests; default = the live PROFILES table."""
    eligible = comment_respawn_domains()
    evt = {"assignees": list(assignees or []), "labels": list(labels or [])}
    for _ns, _route_pred, classify_pred, tmpl in (rows if rows is not None else _profiles_to_rows(PROFILES)):
        if tmpl.row_key in eligible and classify_pred(evt):
            return tmpl.row_key
    return None


# The code worker's test runner is picked PER REPO, not per route. A route-level
# CODE_TEST_RUNNER=pytest ran system py3.9 pytest against every repo, so a Python repo with deps died on
# ModuleNotFoundError and shell/JS repos got the wrong runner. Value = a KEY into cc's reviewed runner menu
# (pytest/npm/go/venv/bash-n/bash-n+unittest/ansible-syntax/none), never a raw command. An unmapped repo uses the route default (unchanged).
# `venv` = the repo's OWN `<repo>/.venv`, provisioned out of band or through CODE_TEST_DEPS_CONFIG.
# If absent, the worker gets an explicit verification gap; it never falls back to system python.
# The site's seed map is CODE_REPO_RUNNER_SEEDS (site.conf, same `<abs-path>=<key>,...` shape); env
# CODE_REPO_RUNNERS overrides/extends it per path. With both unset, every repo uses the route default.


def parse_repo_runner_map(raw):
    """Parse CODE_REPO_RUNNERS (`<abs-path>=<runner-key>,...`) into a dict. Same shape/rules as
    parse_issue_repo_map: blank/malformed entries skipped (and logged), only an ABSOLUTE path key
    honoured."""
    m = {}
    for entry in (raw or "").split(","):
        entry = entry.strip()
        if not entry:
            continue
        path, sep, key = entry.partition("=")
        path, key = path.strip(), key.strip()
        if sep and key and path.startswith("/"):
            m[path] = key
        else:
            log.warning("CODE_REPO_RUNNERS: skipping malformed entry %r", entry)
    return m


_CODE_REPO_RUNNER_SEEDS = parse_repo_runner_map(os.getenv("CODE_REPO_RUNNER_SEEDS", ""))
CODE_REPO_RUNNERS = {**_CODE_REPO_RUNNER_SEEDS, **parse_repo_runner_map(os.getenv("CODE_REPO_RUNNERS", ""))}


def bad_runner_seed_paths(seeds=None):
    """The keys of CODE_REPO_RUNNER_SEEDS / CODE_REPO_RUNNERS whose absolute path is NOT an existing
    directory. Such a seed can never take effect: the worktree cut needs the directory, so the map lookup
    misses on the repo's real path and resolve_test_runner silently falls through to the route default
    (2026-10-31 incident: the seed keyed an old checkout path that no longer existed, so the repo's real
    path resolved to the infra row's `none` and the worker got no test Bash at all). Sibling of
    site_env.bad_push_hosts(): a warn-only signal, never fatal, because an NFS
    repo can be momentarily unmounted. `seeds` threadable for tests."""
    m = CODE_REPO_RUNNERS if seeds is None else seeds
    return sorted(p for p in m if not os.path.isdir(p))


# Repo markers that make an UNMAPPED repo pick its runner by itself. A Python marker wins (so a Python
# repo that also ships a package.json keeps today's resolution, unchanged); a JS/TS repo with only
# package.json gets the reviewed `npm` runner (npm ci + npm test). Detection yields a menu KEY, never a command.
_PYTHON_MARKERS = ("pyproject.toml", "pytest.ini", "setup.py", "setup.cfg", "tox.ini")


def detect_test_runner(repo_path):
    """Runner KEY implied by repo_path's top-level marker files, or None (no opinion: existing logic)."""
    if not repo_path:
        return None
    if any(os.path.isfile(os.path.join(repo_path, m)) for m in _PYTHON_MARKERS):
        return None
    if os.path.isfile(os.path.join(repo_path, "package.json")):
        return "npm"
    return None


def resolve_test_runner(repo_path, default, runner_map=None):
    """The runner KEY for a code worker cutting from repo_path: the per-repo map entry, else `none` for
    a repo admitted only by repo inference, else a marker-detected runner for a CODE_REPO_ALLOWLIST
    repo (package.json-only gives npm), else the route `default` (the original behaviour). runner_map threadable
    for tests."""
    runner_map = CODE_REPO_RUNNERS if runner_map is None else runner_map
    if repo_path in runner_map:
        return runner_map[repo_path]
    # A catalog repo nobody has mapped gets NO test Bash (`none`), never the route default; the default
    # (pytest) was tuned for the legacy allowlist, not for an arbitrary cloned repo. This floor runs BEFORE
    # marker detection, so an inferred-only repo with a package.json still gets `none`, never npm.
    if repo_infer_enabled() and repo_path not in CODE_REPO_ALLOWLIST:
        return "none"
    # Auto-detection (npm ci runs registry installs + install scripts) is for allowlisted repos ONLY.
    if repo_path in CODE_REPO_ALLOWLIST:
        detected = detect_test_runner(repo_path)
        if detected:
            return detected
    return default


def code_venv_python(repo_path):
    """The interpreter the `venv` runner uses: <repo>/.venv/bin/python in the BASE repo, not the worktree
    (the venv is gitignored, so a fresh worktree has none). `python -m pytest` run from the worktree cwd puts
    the worktree first on sys.path, so the worker's edits are what gets tested."""
    return os.path.join(repo_path, ".venv", "bin", "python")


# Per-ticket target-repo resolution. A ticket may declare which repo its worktree is cut
# from via a `repo:<absolute-path>` token line in its brief/description, instead of always using the route
# DEFAULT repo. Kept deliberately minimal: a one-line CONVENTION, not a config system.
def parse_repo_token(text):
    """Pure parser: pull the first `repo:<absolute-path>` declaration out of a ticket's rendered text.
    Returns the declared ABSOLUTE path (str) or None if no well-formed token is present. Only an absolute
    path (leading `/`) is honoured; a relative/garbage value is treated as "nothing declared" (None), so a
    bad token can never widen the target; the allowlist gate in resolve_target_repo is the fail-closed line.

    Tolerant of HTML-rendered ticket text: Vikunja's `ticket_fetch` returns the description verbatim as HTML,
    so the token arrives wrapped (`<p>repo:/abs/path</p>`) and possibly with logical lines joined by `<br>`.
    Sibling block elements are concatenated with NO newline between them (`</p><p>` on one physical line,
    as seen on a real ticket), so we split each physical line on `<br...>` AND on OPENING+closing block tags
    (`<p>`/`</p>`/`<div>`/`</div>`/`<li>`/`</li>`, with or without attrs) before stripping tags. In practice,
    the real `ticket_fetch` blob puts the token AFTER the field label on
    the SAME physical line: `**description:** <p>repo:/abs/path</p><p>next…</p>`, so we MUST also break on
    the OPENING `<p>` to separate the `**description:** ` label from the token; splitting on closing tags alone
    left the first fragment as `**description:** repo:/…` (label prefix defeats the anchor, so no match). We then
    strip tags, unescape entities, and normalise non-breaking spaces. Still strictly BARE-LINE anchored (cleaned
    fragment must START with `repo:`); a mid-sentence "…the repo: foo…" mention never routes a worker (an
    opening `<p>the repo:/x</p>` yields the fragment `the repo:/x`, which does NOT start with `repo:`). FIRST
    match wins."""
    for val in _repo_token_values(text):
        tok = _raw_first_token(val)                    # an absolute path is taken literally (no stripping)
        if tok.startswith("/"):
            return tok
    return None


def parse_repo_ref(text):
    """Like parse_repo_token (same bare-line anchoring + HTML tolerance) but ALSO accepts a catalog
    reference (`repo: owner/eph-broker` or `repo: eph-broker`).
    An absolute path is returned exactly as parse_repo_token would; anything else is its first word with
    wrapping backticks/quotes/trailing punctuation stripped. FIRST well-formed token wins. With
    REPO_INFER_ENABLED off, resolve_repo_name reads a short name through it."""
    for val in _repo_token_values(text):
        ref = _repo_ref_value(val)
        if ref:
            return ref
    return None


def resolve_repo_name(text, allowlist):
    """The repo that a ticket without a `repo:<absolute-path>` line names by its short name, like `repo: garden-site`:
    (path, None) when one folder of the allowlist is called that, (None, the paths) when several are, (None, None) else.
    For the time without a repo catalog; the ladder in adapters/cc.py asks Catalog.same_name."""
    ref = parse_repo_ref(text)
    if not ref or "/" in ref:
        return None, None
    ref = ref[:-len(".git")] if ref.endswith(".git") else ref
    found = sorted(p for p in allowlist if os.path.basename(p.rstrip("/")) == ref)
    return (found[0], None) if len(found) == 1 else (None, found or None)


def _repo_ref_value(val):
    """One `repo:` line value as parse_repo_ref reads it: an absolute path is its first whitespace-delimited
    token taken LITERALLY (no punctuation stripping, so `/srv/app.` stays `/srv/app.` and fails the allowlist
    instead of quietly becoming `/srv/app`); anything else is a well-formed catalog reference read through
    _first_token, else None."""
    raw = _raw_first_token(val)
    if raw.startswith("/"):
        return raw
    word = _first_token(val)
    return word if re.match(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$", word) else None


def _raw_first_token(val):
    """The first whitespace-delimited token of a declaration line's value, verbatim. Trailing prose is
    ignored, so `repo: /srv/app (the live stack)` reads as `/srv/app`."""
    return (str(val or "").split() or [""])[0]


def _first_token(val):
    """_raw_first_token with wrapping backticks/quotes/parens and trailing punctuation stripped, for NAMES
    (catalog refs, branches), never absolute paths. The allowlist/catalog/branch gates downstream stay the
    fail-closed line."""
    return re.sub(r"^[`'\"(]+|[`'\".,;:)]+$", "", _raw_first_token(val))


def declared_line(text, prefix):
    """The first bare-line `<prefix>` declaration (e.g. `repo:`) as the parser read it, rebuilt as
    `<prefix> <value>`, else None. Lets a refusal comment name the exact line it read."""
    for val in _line_token_values(text, prefix):
        return f"{prefix} {val}".rstrip()
    return None


def declared_repo_token(text):
    """The first bare-line `repo:` declaration's first token as the resolvers read it (see _repo_ref_value),
    else its raw first word when that is not well formed; "" for an empty `repo:` line, None with no line.
    Pairs with declared_line(text, "repo:") so a refusal can quote both the line and the token."""
    for val in _repo_token_values(text):
        return _repo_ref_value(val) or _raw_first_token(val)
    return None


_DESCRIPTION_LABEL_RE = re.compile(r'(?i)^\*\*description:\*\*\s*')
# Fixed fields in vikunja-bridge's get render, not arbitrary Markdown labels in a description.
_TICKET_FIELD_RE = re.compile(
    r'(?im)^\*\*(id|title|description|done|done_at|due_date|project_id|repeat_after|repeat_mode|'
    r'priority|start_date|end_date|assignees|labels|hex_color|percent_done|identifier|index|'
    r'related_tasks|cover_image_attachment_id|is_favorite|created|updated|bucket_id|position|'
    r'created_by):\*\*[ \t]*')


def _ticket_token_text(text):
    """Routing declarations belong to the ticket's OWN description, not its rendered related tasks.

    Accept bare descriptions too (e.g. issue bodies and the list fallback). Only a blob with both
    line-start id and description fields is a get envelope; its description ends at the next fixed field.
    Callers must keep queued comments separate from this input, even when description is the last field.
    """
    text = str(text)
    fields = list(_TICKET_FIELD_RE.finditer(text))
    if not {"id", "description"} <= {field.group(1).lower() for field in fields}:
        return text
    for i, field in enumerate(fields):
        name = field.group(1).lower()
        if name == "related_tasks":
            break
        if name == "description":
            end = fields[i + 1].start() if i + 1 < len(fields) else len(text)
            return text[field.end():end]
    return ""                       # rendered ticket without an own description declares nothing


def _repo_token_values(text):
    """Yield the value of every bare-line `repo:` token in ticket text (see parse_repo_token), in order."""
    return _line_token_values(text, "repo:")


# a fix-round ticket may CONTINUE an MR the broker already opened instead of opening a superseding one.
# A bare `continue-mr: <branch>` line (same bare-line anchoring + HTML tolerance as `repo:`) makes the code lane
# cut the worktree from that branch and push the worker's commits back onto it (fast-forward only, never a
# force-push), so the existing MR updates in place. Only branches under CONTINUE_MR_PREFIXES (colon-separated,
# default `eph/`, i.e. branches the broker itself created) are eligible; anything else is refused.
_BRANCH_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*")


def continue_mr_prefixes():
    """The branch prefixes a `continue-mr:` line may name (env CONTINUE_MR_PREFIXES, colon-separated, read at
    call time). Default `eph/`. Every prefix must end in `/` so `eph` can never admit `ephemeral-main`; a
    prefix without one is ignored (fail closed: an empty result admits nothing)."""
    raw = os.getenv("CONTINUE_MR_PREFIXES", "eph/")
    return tuple(p.strip() for p in raw.split(":") if p.strip().endswith("/") and len(p.strip()) > 1)


def parse_continue_mr(text):
    """Pure parser: the branch named by the first bare-line `continue-mr:` token in ticket text, else None.
    The value is its first word with wrapping backticks/quotes/trailing punctuation stripped. Eligibility is
    NOT checked here (see continue_mr_refusal); a mid-sentence mention never matches."""
    for val in _line_token_values(text, "continue-mr:"):
        word = _first_token(val)
        if word:
            return word
    return None


def continue_mr_refusal(branch, target_ref=None):
    """None when `branch` may be continued, else a human-readable refusal reason. Eligible = a well-formed
    branch name under one of continue_mr_prefixes() that is not the MR target ref. Fail closed."""
    prefixes = continue_mr_prefixes()
    allowed = ", ".join(prefixes) or "(none configured)"
    if not _valid_branch_name(branch):
        return f"continue-mr branch {branch!r} is not a valid branch name"
    if target_ref and branch == target_ref:
        return f"continue-mr branch {branch!r} is the MR target ref (only broker feature branches can be continued)"
    if not any(branch.startswith(p) for p in prefixes):
        return (f"continue-mr branch {branch!r} was not created by the broker (eligible prefixes: {allowed}); "
                f"only broker-created MR branches can be continued")
    return None


def _valid_branch_name(branch):
    """True iff `branch` is a conservative, well-formed git branch name (no `..`, `//`, `/.`, no leading `-`,
    no trailing `/`, `.` or `.lock`). Shared by continue-mr and base."""
    return bool(branch) and bool(_BRANCH_NAME_RE.fullmatch(branch)) and ".." not in branch \
        and "//" not in branch and not branch.endswith(("/", ".", ".lock")) and "/." not in branch


def mr_iteration_refusal(branch, target_ref=None):
    """Note iterations may update only broker feature branches, never a target/default ref."""
    prefix = cd.WORKER_BRANCH_PREFIX
    if not isinstance(branch, str) or not _valid_branch_name(branch):
        return "invalid MR iteration branch"
    if (not prefix or not prefix.endswith("/") or not branch.startswith("eph/")
            or not branch.startswith(prefix) or branch == target_ref):
        return "MR iterations require an eph/* broker feature branch, not the target ref"
    return None


def mr_iteration_max():
    """Invalid limits disable intake rather than admitting an unbounded number of notes."""
    try:
        return max(0, int(os.getenv("MR_ITERATION_MAX", "3")))
    except ValueError:
        return 0


def mr_note_author_allowed(username):
    authors = {a.strip().lower() for a in os.getenv("MR_NOTE_AUTHOR_ALLOWLIST", "").split(",") if a.strip()}
    return isinstance(username, str) and username.lower() in authors


def mr_note_allowed(evt):
    """Defense-in-depth for normalized notes, including signed /event callers and stamped subjects."""
    comment = evt.get("comment")
    return (evt.get("source") == "mr" and evt.get("event_name") == "mr.note"
            and mr_note_author_allowed(evt.get("doer"))
            and mr_iteration_max() > 0
            and isinstance(evt.get("project"), str) and bool(evt["project"])
            and type(evt.get("mr_iid")) is int and evt["mr_iid"] > 0
            and type(evt.get("comment_id")) is int and evt["comment_id"] > 0
            and isinstance(evt.get("target_ref"), str) and _valid_branch_name(evt["target_ref"])
            and not mr_iteration_refusal(evt.get("source_branch"), evt.get("target_ref"))
            and isinstance(evt.get("head_sha"), str) and bool(re.fullmatch(r"[0-9a-fA-F]{40}", evt["head_sha"]))
            and isinstance(comment, str) and bool(comment.strip())
            and not re.search(r"<!--\s*broker-run:", comment, re.I))


def _mr_note_signal_predicates(_signal):
    def route_pred(evt):
        return mr_note_allowed(evt) or ("mr.note" in evt.get("event_names", [])
                                       and mr_note_author_allowed(evt.get("last_doer"))
                                       and mr_iteration_max() > 0)
    return route_pred, mr_note_allowed


# A bare `base: <branch>` line (same bare-line anchoring + HTML tolerance as `repo:`) makes the code/general
# lane cut the worktree from origin/<branch> instead of the repo's default branch, and the worker's MR targets that
# branch. A branch missing on the remote is refused (no silent fallback to the default branch).
def parse_base_branch(text):
    """Pure parser: the branch named by the first bare-line `base:` token in ticket text, else None. The value is
    its first word with wrapping backticks/quotes/trailing punctuation stripped; a leading `origin/` is dropped
    (the cut is always from the remote). Validity is NOT checked here (see base_branch_refusal)."""
    for val in _line_token_values(text, "base:"):
        word = _first_token(val)
        if word.startswith("origin/"):
            word = word[len("origin/"):]
        if word.startswith("refs/heads/"):
            word = word[len("refs/heads/"):]
        if word:
            return word
    return None


def base_branch_refusal(branch):
    """None when `branch` may be used as a `base:` branch, else a human-readable refusal reason. Fail closed."""
    if not _valid_branch_name(branch):
        return f"base branch {branch!r} is not a valid branch name"
    return None


def _line_token_values(text, prefix):
    """Yield the value of every bare-line `<prefix>` token (e.g. `repo:`) in ticket text, in order."""
    if not text:
        return
    for raw in _ticket_token_text(text).splitlines():
        # A physical line can hold multiple logical lines AND a leading field label: joined by <br> (with/without
        # attrs), concatenated sibling blocks with no newline (</p><p>, </div>, </li>), or a `**label:** <p>token`
        # prefix. Split on OPENING and closing block tags + <br> so the label and each block separate cleanly.
        for frag in re.split(r'(?i)<br[^>]*>|</?p[^>]*>|</?div[^>]*>|</?li[^>]*>', raw):
            # Strip tags, unescape entities, normalise NBSP to space, then anchor exactly as the plain-text path.
            clean = html.unescape(re.sub(r'<[^>]+>', '', frag)).replace('\xa0', ' ').strip()
            # A PLAIN-TEXT description (API-created ticket, no <p>) renders as `**description:** repo:/abs`
            # on one line with no tag to split on, so strip that one leading field label, then anchor as usual
            # (still strictly start-anchored: `**description:** the repo:/x` does NOT route).
            clean = _DESCRIPTION_LABEL_RE.sub('', clean, count=1)
            if clean.lower().startswith(prefix):
                yield clean[len(prefix):].strip()


def infra_repo_map():
    """The infra rows' GitLab-slug to local-path map (env INFRA_REPO_MAP, read at call time), keyed lowercase.
    Same `<slug>=<abs-path>` comma-separated format as ISSUE_REPO_MAP, e.g.
    `group/infra=/srv/infra,group/ansible=/srv/ansible`. Empty by default: every slug then fails closed."""
    return {k.lower(): v for k, v in parse_issue_repo_map(os.getenv("INFRA_REPO_MAP", "")).items()}


def resolve_infra_repo(ticket_text, default, allowed_fn, repo_map=None):
    """The worktree-target repo for an INFRA row ticket. Unlike the code row, a missing `repo:` token is
    NOT a reject: the infra row has one natural target (its default, the infra repo), so nothing declared gives `default`.
    A declared token still wins IFF allowlisted. The token may be an absolute path or a GitLab slug
    (`repo: group/ansible`), which resolves through `repo_map` (default: infra_repo_map()). A slug the map does
    not know RAISES ValueError: a declared repo never falls back to the row default. FAIL-CLOSED either way: the
    resolved repo (declared OR default) must pass `allowed_fn` or this RAISES ValueError (the caller cuts NO
    worktree). The row default applies ONLY when the ticket has no bare `repo:` line at all. No inference ladder."""
    # Presence is decided by the bare `repo:` line itself, not by whether its value parses: the FIRST line
    # wins, and a present-but-unsupported value (a URL, an empty line, garbage) raises instead of quietly
    # meaning "nothing declared" and cutting the row default.
    lines = list(_repo_token_values(ticket_text))
    declared = _repo_ref_value(lines[0]) if lines else None
    if lines and not declared:
        raise ValueError(f"infra ticket has a repo: line with an unsupported value {lines[0]!r}; use an "
                         f"absolute path or a GitLab slug mapped in INFRA_REPO_MAP (fail-closed)")
    if declared and not declared.startswith("/"):
        repo_map = infra_repo_map() if repo_map is None else repo_map
        slug = declared.lower()
        slug = slug[:-len(".git")] if slug.endswith(".git") else slug
        path = repo_map.get(slug)
        if not path:
            known = ", ".join(sorted(repo_map)) or "(none configured)"
            raise ValueError(f"infra ticket names repo {declared!r}, which is not in INFRA_REPO_MAP "
                             f"(known: {known}); use an absolute repo: path or ask ops to map it (fail-closed)")
        declared = path
    target = resolve_target_repo(declared, default, allowed_fn)
    if not allowed_fn(target):
        raise ValueError(f"infra target repo {target!r} is not in the allowlist (fail-closed)")
    return target


def resolve_target_repo(declared, default, allowed_fn):
    """Resolve a worker's worktree-target repo. `declared` = a repo path a ticket declared via parse_repo_token
    (or None/empty if none). FAIL-CLOSED: a DECLARED repo MUST pass `allowed_fn` or this RAISES ValueError
    (the caller then spawns NO worker). With nothing declared, returns `default` (the row default; the caller
    still allowlist-checks that default itself, preserving the pre-existing fail-closed behaviour)."""
    if declared:
        if allowed_fn(declared):
            return declared
        raise ValueError(f"declared target repo {declared!r} is not in the allowlist (fail-closed)")
    return default


# GitHub/GitLab issue to code change-proposer: an external issue names its repo by an EXTERNAL
# identifier (github:owner/name or gitlab:group/project); the code worker needs a LOCAL clone path. This is
# the per-issue repo ALLOWLIST and resolver (repo allowlist, fail-closed on unknown).
# The map is env-overridable and DEFAULTS EMPTY, so EVERY issue fails closed until an operator populates it.
def parse_issue_repo_map(raw):
    """Parse the comma-separated ISSUE_REPO_MAP env into a dict. Each entry is
    `<source>:<repo_ident>=<local-abs-path>` (e.g. `github:owner/name=/srv/git/name`) gives
    {"github:owner/name": "/srv/git/name"}. Blank/malformed entries (no '=' or an empty side) are skipped;
    only an ABSOLUTE local path (leading '/') is honoured, so a bad/relative value can never widen the
    target; an unmapped or ill-formed repo simply fails closed in resolve_issue_repo. Pure function."""
    m = {}
    for entry in (raw or "").split(","):
        entry = entry.strip()
        if not entry or "=" not in entry:
            continue
        ident, path = entry.split("=", 1)
        ident, path = ident.strip(), path.strip()
        if ident and path.startswith("/"):
            m[ident] = path
    return m


# Parsed once at module load (env-overridable). EMPTY by default, so every issue fails closed until an operator
# populates ISSUE_REPO_MAP; the deployer must set it. Format is comma-separated
# `github:owner/name=/srv/git/name,gitlab:group/project=/srv/git/project` entries.
ISSUE_REPO_MAP = parse_issue_repo_map(os.getenv("ISSUE_REPO_MAP", ""))

# Who may start work by opening a GitHub/GitLab issue: comma-separated usernames. EMPTY (the default) admits
# NOBODY, so issue intake stays off until an operator lists the trusted authors. On a public project anyone can
# open an issue, and its body becomes the worker's task, so an open default is not acceptable. Checked in
# Router.classify for every forge source, which covers /webhooks/gitlab and a forge-shaped body on /event alike.
# GitHub and GitLab usernames are case-insensitive, so the list is compared lowercased.
def parse_issue_author_allowlist(raw):
    """Comma-separated usernames -> set of lowercased, stripped names; blanks dropped. Pure."""
    return set(filter(None, (x.strip().lower() for x in (raw or "").split(","))))


ISSUE_AUTHOR_ALLOWLIST = parse_issue_author_allowlist(os.getenv("ISSUE_AUTHOR_ALLOWLIST", ""))


def issue_author_allowed(username, allowlist=None):
    """True iff `username` is in the allowlist (default: ISSUE_AUTHOR_ALLOWLIST), compared lowercased.
    FAIL-CLOSED: an empty allowlist, a missing username or a non-string one gives False. Pure function
    (allowlist threadable for tests)."""
    allow = ISSUE_AUTHOR_ALLOWLIST if allowlist is None else allowlist
    if not isinstance(username, str) or not username:
        return False
    return username.lower() in {str(a).lower() for a in allow}


def resolve_issue_repo(source, repo_ident, repo_map=None):
    """Resolve an external issue's (source, repo identifier) to a LOCAL clone path. Builds the map KEY as
    `<source>:<repo_ident>` (e.g. "github:owner/name") and looks it up in `repo_map` (default: the module
    ISSUE_REPO_MAP parsed from env). FAIL-CLOSED: an unmapped repo RAISES ValueError and the caller cuts NO
    worker and alerts the operator (same fail-closed shape as resolve_target_repo's declared-repo gate and the inbox
    unknown-account reject). An empty map (the default) fails everything closed until an operator populates
    ISSUE_REPO_MAP. Pure function of its inputs (repo_map is threadable for tests)."""
    repo_map = ISSUE_REPO_MAP if repo_map is None else repo_map
    ident = f"{str(source).lower()}:{repo_ident}"
    path = repo_map.get(ident)
    if not path:
        raise ValueError(f"issue repo {ident!r} is not in ISSUE_REPO_MAP (fail-closed; ops must map it)")
    return path

# Echo-guard: event names that must NEVER trigger ingest admission, regardless of what
# allowlist signal (assignee/label) they happen to carry. Checked FIRST in Router.classify(), ahead of
# the per-row allowlist below.
#
# `task.comment.created` is INTENTIONALLY non-triggering. Phase-1 read-report workers are ONE-SHOT: they
# spawn on the assignee/label signal (`task.created`/`task.updated`), then read, report and exit. They never
# need a comment to TRIGGER a spawn, nor to feed a mid-run --resume forward. Comments are the domain of the
# separate @mention consumer, not this broker.
#
# The incident this closes was a self-loop: the broker posts its worker's report as a Vikunja
# comment via `mcp.sh vikunja-bridge` (poster.py), authored as doer `svc-agent`. That post emits a
# `task.comment.created` webhook which RE-ENTERED this broker's ingest, was admitted (the ticket still
# carried the `ansible` label), and got forwarded into the still-live worker, which posted again,
# in an unbounded ~15s loop. Two independent gaps let it through: (1) `is_fleet_bot()` (echo_guard.py) only
# matches `-bot`/`@<bus-domain>` doers, so it does not recognize the shared `svc-agent` service-account doer;
# (2) the raw `task.comment.created` ingest payload carries NO comment body, run_id marker, or comment_id
# (confirmed live from events.jsonl), so a run_id-marker ingest gate has nothing to match against even if
# one existed. Dropping the whole event class at ingest kills the loop at the root without needing either.
#
# HARD PREREQ: before any future phase re-admits `task.comment.created` as a
# comment-driven-forward trigger, (a) Path-A n8n tap-enrichment must add the comment BODY + a run_id marker
# + comment_id to the ingest payload, AND (b) ingest must gain a run_id-marker gate that uses that added data.
#
# That prerequisite is SATISFIED; comments are now FORWARD-ONLY, never triggering. (a) the tap now sends task_id
# (DB lookup, may be absent), comment (HTML body), comment_id, run_id (parsed from `<!-- broker-run:UUID -->`)
# and doer; (b) comment_forward_admissible() below is that gate. The event class is STILL non-triggering: a
# comment NEVER spawns a worker (not here, not via coalescer DEDUP-CLEAR, not via a close-time re-arm). It is
# admitted ONLY as a forward into a worker that is LIVE on that subject right now, and only when ALL hold:
#   1. task_id present (key is not `vikunja:task:?`);
#   2. provenance.classify(doer) == "user" (Phase-1 humans only: svc-agent/agent bots/empty doer drop;
#      closes gap (1) above; echo_guard also drops agent doers first);
#   3. no run_id stamp and no `broker-run:` marker in the body (the broker's own posts ALWAYS carry one;
#      closes gap (2); echo_guard separately drops an ACTIVE run_id);
#   4. the subject has a live worker (coalescer open_idle/open_running) AND a route stamp.
# Anything else drops exactly as before. Belt-and-braces downstream: Coalescer.on_event drops a comment if
# the worker vanished between classify and on_event (race), and rearm_pending never re-arms a comment left
# in fwd_buffer at close (it stays on the ticket). Only the event NAME set is shared; the gate is below.
NON_TRIGGERING_EVENTS = {"task.comment.created"}
_BROKER_RUN_MARKER_RE = re.compile(r"broker-run:", re.IGNORECASE)


def comment_forward_admissible(key, evt, is_live):
    """May this `task.comment.created` be FORWARDED into the live worker on `key`? Fail-closed
    (see the block above). `is_live` = key -> bool (Coalescer.has_live_worker); None means never admit."""
    if is_live is None or evt.get("task_id") is None or key.endswith(":?"):
        return False
    if provenance.classify(evt.get("doer")) != "user":
        return False
    if evt.get("run_id") or _BROKER_RUN_MARKER_RE.search(str(evt.get("comment") or "")):
        return False
    return bool(is_live(key))


# The default model: what a worker gets when FLEET_MODEL_SH is unset or fails. With a table of models (models.py) it is the
# name of any model in it, whoever makes it. Without one it must be a full claude-* id (with_model reads any other answer as
# a backend name), and it is also the `--model` that a backend-named answer falls back to.
_NATIVE_FALLBACK_MODEL = os.getenv("NATIVE_FALLBACK_MODEL", "claude-sonnet-5")


def check_default_model(name, tabled):
    """ValueError unless this can be the default model. With a table of models (models.py) any model of it can be one, by
    its name; without a table it is a claude-* model id."""
    import models
    if not tabled:
        if not name.startswith("claude-"):
            raise ValueError(f"NATIVE_FALLBACK_MODEL={name!r} must be a claude-* model id")
        return
    hit = models.find(name, version=True)
    if hit is None and not name.startswith("claude-"):
        raise ValueError(f"NATIVE_FALLBACK_MODEL={name!r} is not in the table of models")
    if hit and not models.is_on(hit[1]):
        raise ValueError(f"the default model {hit[0]} is switched off")


def _table_at_start():
    """Whether settings.json or the overrides file has a table of models. Only looked at here: the overrides themselves
    can't be read before this module is complete. app.check_start checks the default against the table."""
    import settings_file
    if "models" in (settings_file.FILE.values or {}):
        return True
    path = os.getenv("ROUTING_OVERRIDES_FILE") or os.path.join(config_paths.config_dir(), "routing-overrides.json")
    try:
        with open(path, encoding="utf-8") as f:
            return "models" in json.load(f)
    except (OSError, ValueError, TypeError):
        return False


if not _table_at_start():
    check_default_model(_NATIVE_FALLBACK_MODEL, False)


def fleet_answer(agent):
    """What FLEET_MODEL_SH says for this agent, "" when there is no script, no answer or an error."""
    if not FLEET_MODEL_SH:
        return ""
    try:
        out = subprocess.run(["bash", FLEET_MODEL_SH, agent], capture_output=True, text=True, timeout=15)
        return (out.stdout or "").strip()
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("fleet-model.sh %s failed (%s) -> falling back to %s", agent, e, _NATIVE_FALLBACK_MODEL)
    return ""


def resolve_model(agent):
    """Ask fleet-model.sh for the model this agent should launch with (mode-aware). Never hard-code."""
    return fleet_answer(agent) or _NATIVE_FALLBACK_MODEL   # fail-safe cheap, same spirit as the launcher's default


# The worker harnesses a Route.adapter may name (adapters/cc.py, adapters/hermes.py, adapters/codex.py).
# Default "cc". Every built-in worker row reads its own <ROW>_ADAPTER knob (default "cc"), see _row_adapter.
ADAPTERS = ("cc", "hermes", "codex")

# ---- the code lane's browser config validator ------------------------------------------------
# A worker driving a browser reaches whatever that browser holds, and the allowed browser_evaluate /
# browser_tabs tools expose it regardless of any tool exclusion. So the config the knob names must describe a
# FRESH, ISOLATED, LOGGED-OUT browser, never one attached to a human's sessions. Checked at Route load AND at
# spawn (cc.build_argv): exactly one stdio server keyed `playwright`, launched `--isolated` with
# `--allowed-origins`, and nothing that attaches to / persists a profile or loads outside config.
_BROWSER_MCP_SERVER = "playwright"
_BROWSER_MCP_ALLOWED_KEYS = frozenset({"type", "command", "args", "env"})
# Launch flags that attach to an existing browser, reuse/persist a profile or session, or pull in config the
# validator cannot see. Matched on the flag name (before any `=`).
_BROWSER_MCP_REFUSED_FLAGS = frozenset({
    "--cdp-endpoint", "--cdp-header", "--user-data-dir", "--storage-state", "--extension", "--config",
    "--browser-url", "--remote-debugging-port", "--allow-unrestricted-file-access", "--init-script",
    "--init-page", "--no-isolated",
})


def validate_browser_mcp_config(path):
    """Raise ValueError unless `path` is an absolute path to an MCP config holding exactly ONE stdio server
    keyed `playwright`, launched `--isolated` with a non-empty `--allowed-origins`, and none of the refused
    flags/transports (CDP endpoint, url/http transport, persistent profile, storage state, extension, --config).
    Fail-closed on a missing/unparseable file. Returns None."""
    def refuse(why):
        raise ValueError(f"browser_mcp_config {path!r} refused (fail-closed): {why}")
    if not isinstance(path, str) or not os.path.isabs(path):
        refuse("must be an ABSOLUTE path (a relative one would resolve against the worker's worktree)")
    try:
        with open(path, encoding="utf-8") as fh:
            cfg = json.load(fh)
    except (OSError, ValueError) as e:
        refuse(f"cannot read/parse the file ({e})")
    servers = cfg.get("mcpServers") if isinstance(cfg, dict) else None
    if not isinstance(servers, dict) or set(servers) != {_BROWSER_MCP_SERVER}:
        refuse(f"mcpServers must contain exactly one server keyed {_BROWSER_MCP_SERVER!r}")
    srv = servers[_BROWSER_MCP_SERVER]
    if not isinstance(srv, dict):
        refuse("the playwright server entry must be an object")
    extra = set(srv) - _BROWSER_MCP_ALLOWED_KEYS
    if extra:
        refuse(f"unsupported server keys {sorted(extra)} (url/http transports and the like are refused)")
    if srv.get("type", "stdio") != "stdio":
        refuse(f"transport {srv.get('type')!r} is not stdio")
    if not isinstance(srv.get("command"), str) or not srv["command"].strip():
        refuse("a stdio server needs a non-empty `command`")
    args = srv.get("args", [])
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        refuse("`args` must be a list of strings")
    env = srv.get("env", {})
    if not isinstance(env, dict):
        refuse("`env` must be an object")
    bad_env = sorted(k for k in env if str(k).upper().startswith("PLAYWRIGHT_MCP_"))
    if bad_env:
        refuse(f"env {bad_env} would override the reviewed launch flags")
    flags = [a.split("=", 1)[0] for a in args]
    bad = sorted({f for f in flags if f in _BROWSER_MCP_REFUSED_FLAGS})
    if bad:
        refuse(f"flag(s) {bad} attach to or persist a browser session")
    if "--isolated" not in args:
        refuse("`--isolated` is required (a fresh in-memory profile, never a persistent one)")
    origins = None
    for i, a in enumerate(args):
        if a.startswith("--allowed-origins="):
            origins = a.split("=", 1)[1]
        elif a == "--allowed-origins":
            origins = args[i + 1] if i + 1 < len(args) else ""
    if not (origins and origins.strip().strip(";")):
        refuse("`--allowed-origins` with a non-empty origin list is required")


def _row_adapter(name, default="cc"):
    """A built-in row's harness from its <ROW>_ADAPTER env knob (e.g. CODE_CHANGE_ADAPTER=codex). Unset = `default`
    ("cc", every row unchanged). An unknown value fails closed in Route.__post_init__ at import."""
    return os.getenv(name, default).strip() or default


def _row_pin(name, default=False):
    """Explicit operator opt-in to ignoring per-ticket model/harness choices."""
    value = os.getenv(name, "true" if default else "false").strip().lower()
    if value not in ("1", "true", "yes", "on", "0", "false", "no", "off"):
        raise ValueError(f"{name} must be a boolean")
    return value in ("1", "true", "yes", "on")


# The infra/general row's default read-only network probes (INFRA_GENERAL_NETWORK_PROBES overrides; "" = none).
# TLS and SSH key exchange are measured without logging in (openssl s_client, ssh-keyscan), so Bash(ssh:*) is
# deliberately NOT here and stays on the floor. nmap --script is floored for the row (cc._PROBE_NARROWED) and curl
# is held to an option allowlist (DEFAULT_CURL_PROBE_OPTIONS), so the nmap and curl allows stay read-only.
INFRA_GENERAL_DEFAULT_NETWORK_PROBES = ("Bash(openssl s_client:*)", "Bash(ssh-keyscan:*)", "Bash(nmap:*)",
                                        "Bash(curl:*)")

# The read-only curl options a probe row allows when its <ROW>_CURL_PROBE_OPTIONS knob is unset. The floor hook
# (hooks/code_floor_guard.py) accepts only `curl -q <these> <http(s) URL>`: any other option, abbreviation or
# spelling is denied. `-o` takes only /dev/null and `-w` never %output{}; the hook's table lists every option a
# site may add.
DEFAULT_CURL_PROBE_OPTIONS = ("--silent", "--show-error", "--fail", "--head", "--location", "--max-time",
                              "--connect-timeout", "--header", "--output", "--write-out", "--insecure",
                              "--verbose", "--resolve")


def _row_network_probes(name, default=()):
    """A built-in row's network probe rules from its <ROW>_NETWORK_PROBES env knob: comma-separated Bash rules.
    Unset = `default`; set but empty = none. cc.build_argv validates every rule at spawn (fail-closed): a
    malformed, broad, shell-admitting or non-liftable floored rule refuses the spawn."""
    raw = os.getenv(name)
    rules = tuple(default) if raw is None else tuple(r.strip() for r in raw.split(",") if r.strip())
    return tuple(dict.fromkeys(rules))


def _row_curl_probe_options(name, default=DEFAULT_CURL_PROBE_OPTIONS):
    """A built-in row's allowed curl probe options from its <ROW>_CURL_PROBE_OPTIONS env knob: comma-separated
    option spellings (`-s` or `--silent`). Unset = `default`; set but empty = none (only `curl -q URL`).
    cc.build_argv refuses the spawn on an option the floor hook does not know (fail-closed)."""
    raw = os.getenv(name)
    opts = tuple(default) if raw is None else tuple(o.strip() for o in raw.split(",") if o.strip())
    return tuple(dict.fromkeys(opts))


def _model_adapter(backend):
    """Harness for an explicit model choice, using registry metadata only, never credentials.
    Older CC entries need no new field; Codex-only entries already identify their harness."""
    if backend == "claude":
        return "cc"
    from adapters.cc import _backend_entry
    entry = _backend_entry(backend) or {}
    adapter = entry.get("adapter", "codex" if "codex" in entry else "cc")
    if adapter not in ADAPTERS:
        raise ValueError(f"backend {backend!r} has an unknown adapter (fail-closed)")
    return adapter


def row_harness(template, backend, chosen=True):
    """The harness that a row runs a model of the table in. `template`: the row with its overrides, before with_model().
    `chosen`: the row, a review tier or FLEET_MODEL_SH names this model, it is not just the default.

    A harness that the row has of its own (<ROW>_ADAPTER, or `adapter` in its overrides) stays. Without one the model brings
    it. A model of the spawn registry was there before the table, and Claude Code ran it on a row without a harness of its own
    whatever its entry says, so it still does. An entry only for Codex never could run there."""
    if template.adapter != "cc":
        return template.adapter
    import models
    hit = models.find(backend, version=True)
    if chosen and hit and hit[1]["via"] == "host":
        entry = models.backend(backend) or {}
        if entry.get("base_url") or entry.get("kind") == "local":
            return "cc"
    return _model_adapter(backend)


def _is_registry_backend(name):
    """True iff `name` is a spawn-registry backend NAME (adapters/cc._backend_entry, the same lookup
    load_backend uses) despite starting with "claude-" (e.g. "claude-api"), so with_model() treats a
    fleet-model.sh answer like that as a backend, not a `--model` id. The "claude" sentinel is native, never a
    backend here. Lazy import: adapters.cc imports this module at load. Unreadable registry / no cc gives False
    (the answer stays a model id, the existing behaviour)."""
    if not name or name == "claude":
        return False
    try:
        from adapters import cc
        return cc._backend_entry(name) is not None
    except Exception:                      # noqa: BLE001; fail-safe: never break routing on a registry problem
        return False


ISSUE_ROW = "code/issue"               # GitHub and GitLab issues, see _ISSUE_CODE_ROW


def worker_git_identity(route):
    """Per-row commit metadata, independent of the host config and push credentials.

    Settings are operator-owned, never derived from ticket text. Use row_key rather than
    prompt domain so config rows and infra/general have their own identities.
    """
    row = getattr(route, "row_key", None) or route.domain
    slug = re.sub(r"[^a-z0-9]+", "-", row.lower()).strip("-")
    prefix = slug.replace("-", "_").upper()
    if row == ISSUE_ROW:
        slug = "code"                   # what it was before it had a row of its own: the name of Code changes
    base = slug.replace("-", "_").upper()

    def knob(what, default):
        return os.getenv(f"{prefix}_{what}", os.getenv(f"{base}_{what}", default)).strip()

    enabled = knob("GIT_IDENTITY_ENABLED", "1").lower()
    if enabled in ("0", "false", "no", "off"):
        return {}                       # explicit compatibility opt-out for restrictive push rules
    if enabled not in ("1", "true", "yes", "on"):
        raise ValueError(f"{prefix}_GIT_IDENTITY_ENABLED must be a boolean")
    name, email = knob("GIT_NAME", f"eph-{slug}"), knob("GIT_EMAIL", f"eph-{slug}@noreply.invalid")
    if (not name or not email or any(c in name + email for c in "\r\n\0<>")
            or "@" not in email or any(c.isspace() for c in email)):
        raise ValueError(f"{prefix}_GIT_NAME and {prefix}_GIT_EMAIL must be a nonempty Git identity")
    return {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email,
            "GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": email}


@dataclass
class Route:
    domain: str
    repo: str                       # base repo the per-subject worktree forks off (charter-free cwd)
    prompt_class: str               # prompts/<domain>/<prompt_class>.md, sha256-gated
    agent: str                      # fleet-model.sh agent name, used to pick the model
    read_only: bool = True          # Phase-1 ansible proving worker = read/report-only FIRST
    env: dict = field(default_factory=dict)   # e.g. {"ZBUS_ENV": "..."}; a reference, not a secret
    model: str = ""                 # filled by resolve_model at route() time
    # capability is DECLARED on the row, never inferred from the prompt/domain.
    # adapters/cc.py::build_argv DERIVES the worker's tool grants from this field (--permission-mode
    # plus allow/deny tools). "read" or unknown means read-only (fail-closed); "write" means scoped
    # file-edit + git-commit (see cc.capability_tool_grant). Default "read" keeps every
    # existing row read-only and byte-identical in behaviour.
    capability: str = "read"
    # publish: seam config for the wiki write worker. This file and cc.build_argv enforce WHAT a
    # write worker may do; the git plumbing (cutting the worktree, suppressing the
    # wiki post-commit hook, and doing the ONLY push, cred-side) lives elsewhere. These are the config FIELDS this file
    # EXPOSES for that plumbing to FILL (NOT hardcoded paths). Empty on a read row. See _WIKI_DOCS_ROW for
    # the wiki values and the seam note.
    publish: dict = field(default_factory=dict)
    # Base dir where per-account MCP config files live (`<dir>/<account>.json`). ONLY
    # the inbox row uses it (see _INBOX_ROW + the inbox seam note): cc.build_argv turns it into a
    # `--mcp-config <dir>/<account>.json --strict-mcp-config` at spawn so an inbox worker loads ONLY that
    # ONE account's Gmail(+Hindsight) MCP and nothing from the broker host's ambient config. The per-account files are authored
    # out of band (they carry secret OAuth); this code only EXPOSES the base dir and fails closed
    # if the file is absent. Empty on every non-inbox row (default INBOX_MCP_CONFIG_DIR is only wired onto
    # _INBOX_ROW), so ansible/wiki rows are unaffected.
    mcp_config_dir: str = ""
    # A code route's per-repo test runner: a KEY into cc._CODE_TEST_RUNNERS (e.g.
    # "pytest"), NEVER a raw command. cc.build_argv passes it to capability_tool_grant, which adds ONLY that
    # runner's code-reviewed test-Bash to a capability=="code" grant. Empty/unknown means no test Bash
    # (fail-closed). Empty on every non-code row.
    test_runner: str = ""
    # General worker: the --setting-sources value for this row. Default ""
    # keeps every existing worker CHARTER-BLIND (no project/user CLAUDE.md). The general row sets "user"
    # to DELIBERATELY load ~/.claude/CLAUDE.md (the user-level rules) and ~/.claude/settings.json (the autoMode
    # classifier config). cc.build_argv reads it. Empty on every non-general row.
    setting_sources: str = ""
    # General worker: a SINGLE fixed non-secret Hindsight-ONLY --mcp-config path (not per-account like
    # mcp_config_dir). cc.build_argv fails closed if it is absent, so a general worker (which has NO
    # --allowedTools) can never fall back to the ambient account-connector tool surface (security
    # review). The file is placed at deploy time; the repo only points at it and gates on it.
    # Empty on every non-general row.
    mcp_config_path: str = ""
    # Run THIS row's worker on a NON-default inference backend (e.g. "deepseek"
    # / "glm" via a LiteLLM proxy to OpenRouter, 1M ctx) so the ephemeral fleet grinds on non-Anthropic budget.
    # Empty = default Anthropic cloud (every existing row unchanged). The backend's full launch recipe
    # (model + base_url + ctx + small-model routes + effort + auth-env file) is resolved AT SPAWN from the
    # shared registry /etc/site/spawn-models.json (adapters/cc.load_backend), one source of truth with
    # spawn.sh. The secret auth token is sourced by the broker (a local process) at spawn, by path.
    backend: str = ""
    # Let FLEET_MODE pick this row's backend. When True AND `backend` is empty, a
    # fleet-model.sh answer that is NOT a `claude-*` model id (e.g. "deepseek") is taken as a BACKEND NAME
    # and resolved at spawn through the same load_backend/spawn-models path an explicit backend uses (same
    # fail-closed-and-alert on an unresolvable name). Mode-name-agnostic: the broker never knows WHICH
    # mode produced the answer, only whether it is a claude model. An explicit `backend` (the row's own
    # `<ROW>_BACKEND` default, e.g. GENERAL_BACKEND) wins over fleet mode, but not ticket labels. EVERY worker row
    # sets this True; resolve_model(self.agent) is already asked on every spawn, so this just lets a
    # non-claude fleet-model.sh answer select a backend fleet-wide, not only on the general row. The TFA row
    # (_TFA_ROW) is the ONE exception: its model comes from spawn.sh's own registry (agent=""), not
    # resolve_model, so it stays False.
    backend_from_mode: bool = False
    # The HARNESS this row's worker runs on: "cc" (Claude Code, every existing row),
    # "hermes" (adapters/hermes.py: hermes-agent one-shot, same envelope/caps/sinks) or "codex" (adapters/codex.py:
    # the Codex CLI on its own ChatGPT login, `codex exec` per turn under the eph-gate hook). Validated at LOAD
    # (__post_init__): an unknown value raises, so a typo'd row never silently runs on the wrong harness.
    adapter: str = "cc"
    # Resolved by with_model: only explicit pin=True or model_pin ignores per-run choices.
    backend_pinned: bool = False
    # The row's ROUTING identity (the ingest stamp, classify()'s return, the dispatch/respawn sets) when
    # two rows share a `domain` (prompts/<domain>/ ... ), such as infra/stack-proposer vs infra/general. Empty means
    # the identity is `domain` (every other row, byte-unchanged). Read it via `row_key`, never directly.
    row_id: str = ""
    # A FIXED native model for this row in EVERY fleet mode (e.g. "opus"). When set, with_model() skips
    # resolve_model/fleet-model.sh and FLEET_MODE's backend pick, and a `model:` label never overrides it (the
    # route reports backend_pinned). An explicit `backend` still rides through. Empty (every other row) = unchanged.
    model_pin: str = ""
    # routes.json: True on a row loaded from the site's config/routes.json (load_config_routes), False on
    # every built-in row. cc._run_worker binds a config row to its own `repo`: a "read" row's worktree is cut
    # from it (not the broker-wide ANSIBLE_REPO), and a code/general row skips the ticket `repo:` / repo-infer
    # resolution (a differing `repo:` line is refused).
    from_config: bool = False
    # A site capability (broker.yaml `capabilities:`, see load_site_capabilities) this row runs. `capability` is
    # then the site capability's built-in base, so every branch keyed on capability behaves as for the base;
    # cc.build_argv adds the site capability's extra allow/deny rules on top of the base grant. Empty = none.
    site_capability: str = ""
    # A code route's OPT-IN browser: the path of a playwright MCP config file. Set (non-empty) on a
    # capability=="code" row, cc.build_argv loads ONLY that server via --strict-mcp-config and adds the
    # reviewed playwright tool ids (cc._PLAYWRIGHT_TOOLS) to the code grant, so the worker can DRIVE a
    # browser and return screenshot/console evidence for a UI change. Empty (every existing
    # row) = no browser, no MCP surface, byte-identical argv. Ignored by every non-code capability (a
    # read-only grant can never gain a browser id). FAIL-CLOSED: a set-but-missing path refuses the spawn.
    browser_mcp_config: str = ""
    # "phases": lock only shared cut/publish/remove operations; "run": single-flight the whole run.
    # Wiki opts into "run" for its shared publish branch; code/general keep independent edits parallel.
    repo_lock_scope: str = "phases"
    # A backend/adapter is a DEFAULT unless the operator explicitly opts into a hard pin.
    pin: bool = False
    # CC-only compatibility knobs, file-configurable per row through routing overrides.
    cc_disable_thinking_local: bool = True
    cc_fail_fast: bool = True
    # CC inbox cost-proxy ceiling: None = off for local backends, on otherwise.
    # Explicit booleans cover billed local endpoints and free hosted endpoints.
    inbox_input_token_limit: Optional[bool] = None
    # The operator-owned repo pattern that won model selection, also disables usage-cap fallback.
    repo_model_pin: str = ""
    # Generic mail triage shares inbox limits/output, but has NO mailbox connector or Gmail grants.
    mail_event_only: bool = False
    # routes.json `workdir`: a FIXED, persistent directory (an agent's home, not necessarily a git repo) the worker
    # runs in INSTEAD of a throwaway worktree, with `setting_sources="project"` so it loads that directory's own
    # CLAUDE.md and .claude/ (charter, conventions, skills). It deliberately waives constraint #5 (charter-free
    # cwd) for that one row, so load_config_routes admits it only on a "read" row (no edits to the live dir) whose
    # path is in ROUTE_WORKDIR_ALLOWLIST, and cc._run_worker re-checks both at spawn. Empty (every built-in row and
    # every repo row) = the worktree cut, unchanged.
    workdir: str = ""
    # Operator-owned per-row cap; None inherits constraints.wall_clock_by_capability/global.
    wall_clock_s: Optional[float] = None
    # A code row's extra read-only network probe Bash rules (e.g. "Bash(nmap:*)"), from a <ROW>_NETWORK_PROBES knob
    # (_row_network_probes). cc.build_argv appends them to the --allowedTools of a capability=="code" grant and
    # lifts ONLY a matching cc._PROBE_UNFLOORABLE entry (curl/wget) off the deny floor; any other floored rule
    # (Bash(ssh:*): remote exec with the broker user's keys) refuses the spawn. Granted ONLY on an adjudicated
    # turn (armed Portcullis judges each call); without one cc.build_argv keeps the restricted grant.
    # Empty (every row but infra/general) = the grant is byte-identical.
    network_probes: tuple = ()
    # Keep ssh (cc._PROBE_ROW_FLOORED) on this code row's deny floor (grant AND floor hooks) even on an adjudicated turn, where
    # other code rows leave ssh to Portcullis. Independent of network_probes, so emptying the probes never
    # drops it. False (every row but infra/general) = unchanged.
    ssh_floored: bool = False
    # The read-only curl options this row's curl probe may use (_row_curl_probe_options). The floor hook accepts
    # only `curl -q <these> <http(s) URL>` once Bash(curl:*) is reachable on a probe/ssh-floored row. None = the
    # generic DEFAULT_CURL_PROBE_OPTIONS; ignored by rows with neither network_probes nor ssh_floored.
    curl_probe_options: Optional[tuple] = None
    # The repos this kind of work may use, checked against the ticket at every start. The shared allowlists stay the
    # outer limit, this can only narrow them. None = no list of its own. An empty one is only for a "read" row of
    # routes.json: it works without a repo, in an empty folder.
    repos: Optional[tuple] = None
    # The model a run starts with unless its ticket asks for another one. model_pin is the one nobody can change.
    default_model: str = ""
    # Operator-owned per-row turn limit; None inherits constraints.max_turns_by_capability/global.
    max_turns: Optional[int] = None

    @property
    def row_key(self):
        return self.row_id or self.domain

    def __post_init__(self):
        if self.max_turns is not None and (type(self.max_turns) is not int or self.max_turns < 1):
            raise ValueError(f"Route {self.row_key!r}: max_turns must be a whole number from 1 or null")
        if self.repos is not None:
            if not isinstance(self.repos, (list, tuple)) or not all(
                    isinstance(r, str) and os.path.isabs(r) for r in self.repos):
                raise ValueError(f"Route {self.row_key!r}: repos must be a list of absolute paths")
            self.repos = tuple(self.repos)
        if self.wall_clock_s is not None and (type(self.wall_clock_s) not in (int, float)
                or not math.isfinite(self.wall_clock_s) or self.wall_clock_s <= 0):
            raise ValueError(f"Route {self.row_key!r}: wall_clock_s must be positive and finite or null")
        if type(self.pin) is not bool:
            raise ValueError(f"Route {self.row_key!r}: pin must be a boolean")
        for name in ("cc_disable_thinking_local", "cc_fail_fast", "mail_event_only"):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"Route {self.row_key!r}: {name} must be a boolean")
        if self.inbox_input_token_limit is not None and type(self.inbox_input_token_limit) is not bool:
            raise ValueError(f"Route {self.row_key!r}: inbox_input_token_limit must be a boolean or null")
        if self.repo_lock_scope not in ("phases", "run"):
            raise ValueError(f"Route {self.row_key!r}: repo_lock_scope must be 'phases' or 'run'")
        if self.adapter not in ADAPTERS:
            raise ValueError(f"Route {self.domain!r}: unknown adapter {self.adapter!r} "
                             f"(known: {', '.join(ADAPTERS)}) - refusing (fail-closed)")
        if self.row_key == "code/ui" and self.adapter != "cc":
            raise ValueError("Route 'code/ui': the UI browser row requires the cc harness (fail-closed)")
        if self.browser_mcp_config:
            # Fail at start, not mid-lane: the playwright grant is Claude Code only, and the
            # config it loads must be an isolated, logged-out, origin-restricted stdio server.
            if self.adapter != "cc":
                raise ValueError(f"Route {self.row_key!r}: browser_mcp_config is set but the row runs on the "
                                 f"{self.adapter!r} harness; the playwright grant is Claude Code only "
                                 "- refusing (fail-closed)")
            validate_browser_mcp_config(self.browser_mcp_config)

    def effective_template(self):
        """Live settings first, per-row routing overrides last. Never mutate a running route."""
        from routing_overrides import OVERRIDES
        fields = _RUNTIME_ROWS.get(id(self), {})
        return OVERRIDES.apply(replace(self, **fields) if fields else self)

    def _on_table_model(self):
        """with_model() for a broker with a table of models: the row's own model, the pin, what FLEET_MODEL_SH says, or the
        default. As without a table, a backend of its own wins over the pin, and the row keeps its harness (row_harness)."""
        import models
        if self.default_model and not self.model_pin:
            return replace(on_row_model(self), backend_pinned=self.pin)
        name = self.backend if self.backend not in ("", "claude") else self.model_pin or self.backend
        said = fleet_answer(self.agent) if name in ("", "claude") else ""
        if name == "claude":                 # any model on the Claude login, so an answer that names one counts
            name = said if models.is_claude(said) else name
        backend, model, _ = models.for_route(name or said, answer=not name)
        adapter = row_harness(self, backend, chosen=bool(name or models.find(said, version=True)))
        if adapter == "codex":               # a model that Codex can't run means the one of CODEX_BACKEND
            backend, model = models.for_codex(backend) or (backend, model)
        return replace(self, env=dict(self.env), publish=dict(self.publish), backend=backend, model=model,
                       adapter=adapter, backend_pinned=self.pin or bool(self.model_pin))

    def with_model(self):
        self = self.effective_template()
        import models
        if self.domain != "tfa" and models.table() is not None:      # spawn.sh has its own registry for that row
            return self._on_table_model()
        if self.model_pin:                   # pinned model, no mode lookup
            model, backend = self.model_pin, self.backend
            # a model_pin pins the MODEL only. If the pin NAMES a spawn-registry backend (e.g.
            # ROW_MODEL=some-backend), the bare name must be promoted to a backend, never handed to
            # Claude Code as a literal `--model`, `claude --model sol-astra` fails as a bogus model with no
            # useful error, so the row would look pin-correct and silently not work. Promoting it routes
            # through cc.load_backend exactly like an explicit `<ROW>_BACKEND` pin, which is what the pin
            # always meant. The /capability refusal still runs at spawn, so this cannot smuggle a
            # backend past the capability refusal.
            # Scope this to the PROMOTION. Rewriting `model` whenever `backend` is non-empty (the shape
            # the mode-driven branch below uses) is wrong here: it also fires on a row's PRE-EXISTING
            # backend, so `model_pin=opus` + `MR_REVIEWER_BACKEND=claude` silently became `claude-sonnet-5`
            #, the operator asks for opus and gets sonnet. A native pin must survive whatever backend the
            # row already carries (caught by the independent review). An explicitly-pinned non-native
            # backend needs no rewrite either: cc._one_turn resolves the backend's own model and that wins.
            if not backend and _is_registry_backend(model):
                backend = model
                model = _NATIVE_FALLBACK_MODEL   # the promoted backend supplies its own model
        else:
            model, backend = resolve_model(self.agent), self.backend
        if self.backend_from_mode and not self.model_pin and (
                not model.startswith("claude-") or _is_registry_backend(model)):
            if not backend:
                backend = model              # mode-driven backend name, resolved at spawn
            # never hand a backend NAME to `--model`: a resolved backend supplies its own registry model
            # (cc._one_turn), and an explicit native override (GENERAL_BACKEND=claude, or the fallback's
            # native rung) needs a real claude id, so use the same fail-safe cheap default resolve_model uses.
            model = _NATIVE_FALLBACK_MODEL
        route = Route(self.domain, self.repo, self.prompt_class, self.agent,
                     self.read_only, dict(self.env), model, self.capability,
                     dict(self.publish), self.mcp_config_dir, self.test_runner, self.setting_sources,
                     self.mcp_config_path, backend, self.backend_from_mode, self.adapter,
                     self.pin or bool(self.model_pin), self.row_id, self.model_pin,
                     self.from_config, self.site_capability, self.browser_mcp_config, self.repo_lock_scope, self.pin,
                     self.cc_disable_thinking_local, self.cc_fail_fast, self.inbox_input_token_limit,
                     self.repo_model_pin, self.mail_event_only, self.workdir, self.wall_clock_s,
                     tuple(self.network_probes), self.ssh_floored,
                     None if self.curl_probe_options is None else tuple(self.curl_probe_options),
                     self.repos, self.default_model, self.max_turns)
        return route if self.model_pin or not self.default_model else on_row_model(route)


# Per-ticket model selection via a `model:<name>` label. The name is either a native
# Claude alias (passed to `--model`, native Anthropic backend) or a spawn-registry backend name resolved through
# the SAME cc.load_backend / spawn-models.json path a <ROW>_BACKEND pin uses. Decisions:
#   * precedence: pin=True or model_pin WINS; the label beats the row default and FLEET_MODE.
#   * unknown name / two different model: labels raise ValueError (fail-closed: the spawn is refused and the operator alerted).
#   * a NON-Anthropic name is honoured only when the ticket's creator is in MODEL_LABEL_TRUSTED_CREATORS
#     (the same-uid residual, docs/security-residual-same-uid.md): a guest-created ticket cannot pick a
#     bypass-classifier backend. Native aliases are allowed for any creator. The code row's own
#     CODE_NONCLAUDE_OK gate (cc._one_turn) still applies on top.
MODEL_LABEL_PREFIX = "model:"
NATIVE_MODEL_ALIASES = frozenset({"opus", "sonnet", "haiku"})


def model_label_trusted_creators():
    """Ticket creators (Vikunja usernames) whose `model:` label may pick a NON-Anthropic backend.
    MODEL_LABEL_TRUSTED_CREATORS, comma-separated (site.conf); unset means nobody (fail closed). Read at call time."""
    from routing_overrides import OVERRIDES
    creators = OVERRIDES.reload().get("trusted_creators")
    if creators is None:
        creators = os.getenv("MODEL_LABEL_TRUSTED_CREATORS", "").split(",")
    return {u.strip().lower() for u in creators if u.strip()}


def parse_model_label_aliases(raw):
    """MODEL_LABEL_ALIASES (`label=model,...`) -> {lowercase label: model}. A malformed entry, or one that would
    redefine a native name, is logged and dropped."""
    out = {}
    for item in (raw or "").split(","):
        label, sep, target = (s.strip() for s in item.partition("="))
        if not label and not sep:
            continue
        if not label or not target or label.lower() in NATIVE_MODEL_ALIASES | {"claude"}:
            log.error("MODEL_LABEL_ALIASES: ignoring entry %r (expected label=model, and no native model name as "
                      "the label)", item.strip())
            continue
        out[label.lower()] = target
    return out


# Friendly aliases for a model label, and BARE labels accepted as model names (Vikunja
# quick-add `*haiku` == `*model:haiku`). Both come from the deployment's own settings, never from names in this
# file. An alias is resolved in apply_model_label, BEFORE the native/backend branches, so it still goes through the
# backend_resolvable + trusted-creator checks. MODEL_BARE_LABELS (None = unset) replaces the derived bare names,
# for a deployment whose backend names collide with ordinary labels; see _is_bare_model_label.
MODEL_LABEL_ALIASES = parse_model_label_aliases(os.getenv("MODEL_LABEL_ALIASES", ""))
MODEL_BARE_LABELS = (frozenset(s.strip().lower() for s in os.environ["MODEL_BARE_LABELS"].split(",") if s.strip())
                     if "MODEL_BARE_LABELS" in os.environ else None)


def _table_label(label):
    """(name, entry) in the table of models for a label's name, or None: not there, or no table."""
    import models
    return models.find(label) if models.table() is not None else None


def _is_bare_model_label(label):
    """True when a whole label with no `model:` prefix names a model: a native name always; then the names in
    MODEL_BARE_LABELS when set (case-insensitive), else every alias (case-insensitive) and every usable backend in
    the deployment's spawn registry (exact spelling). A harness label (`hermes`, `codex`) stays a harness label."""
    low = label.lower()
    import models
    if models.table() is not None:       # the table has all the names; MODEL_BARE_LABELS can still narrow the bare ones
        return bool(_table_label(label)) and (MODEL_BARE_LABELS is None or low in MODEL_BARE_LABELS)
    if low in NATIVE_MODEL_ALIASES:
        return True
    if MODEL_BARE_LABELS is not None:
        return low in MODEL_BARE_LABELS
    if low in MODEL_LABEL_ALIASES:
        return True
    from routing_overrides import backend_ok
    return low not in ADAPTER_LABELS and backend_ok(label)


def _model_key(name):
    """Dedupe key: native names and aliases compare case-insensitively (model:OPUS == model:opus; an alias ==
    its target). Any other name is a case-sensitive registry backend, so it keeps its exact spelling."""
    low = name.lower()
    if _table_label(name):
        return _table_label(name)[0]
    if low in NATIVE_MODEL_ALIASES:
        return low
    return MODEL_LABEL_ALIASES.get(low, name)


def _model_label_hits(labels, trusted=True, creator=None):
    """[(name, bare)] for the model labels on a ticket: `model:<name>` (case-insensitive prefix) or a bare
    model label (_is_bare_model_label). Duplicates collapse (see _model_key); the first spelling wins. A bare
    NON-Anthropic label on an UNTRUSTED ticket is IGNORED (log.info), dropped before the conflict check, so an
    ordinary label never refuses a spawn. Two DIFFERENT models raise ValueError (ambiguous, fail-closed)."""
    if isinstance(labels, str):
        labels = [labels]
    hits = []
    for lab in labels or []:
        s = str(lab).strip()
        if s.lower().startswith(MODEL_LABEL_PREFIX):
            name, bare = s[len(MODEL_LABEL_PREFIX):].strip(), False
            if not name:
                raise ValueError(f"empty model label {s!r} (fail-closed)")
        elif _is_bare_model_label(s):
            name, bare = s, True
            if _table_label(name):
                import models
                if not trusted and not models.may_ask(name, creator):
                    log.info("bare model label %r ignored: ticket creator %r may not ask for it", s, creator)
                    continue
            elif not trusted and name.lower() not in NATIVE_MODEL_ALIASES:
                log.info("bare model label %r ignored: ticket creator is not trusted for a non-Anthropic model", s)
                continue
        else:
            continue
        if _model_key(name) not in [_model_key(n) for n, _ in hits]:
            hits.append((name, bare))
    if len(hits) > 1:
        raise ValueError(f"conflicting model labels {[n for n, _ in hits]!r} (fail-closed)")
    return hits


def parse_model_label(labels):
    """The model name from a ticket's `model:<name>` label or bare model label (see _model_label_hits), or None
    if there is none. Case-insensitive prefix; the name keeps its case (registry names like `vLLM-Main` are
    case-sensitive). Two DIFFERENT model labels raise ValueError (ambiguous, fail-closed). Pure."""
    hits = _model_label_hits(labels)
    return hits[0][0] if hits else None


def apply_model_label(route, labels, creator, backend_resolvable):
    """Return `route` with a ticket's model label applied (see the model-label blocks above). `route` is a
    with_model() result; `backend_resolvable(name) -> bool` checks the spawn registry (cc.load_backend).
    No label, or a pinned row, returns `route` unchanged. Raises ValueError on an unknown name or a non-Anthropic
    name on a ticket whose creator is not trusted; a bare non-Anthropic label on an untrusted ticket is ignored."""
    if getattr(route, "repo_model_pin", ""):
        # A repo floor even beats malformed/conflicting labels, before label validation or trust checks.
        if labels:
            log.info("model labels ignored: repo pin %r wins (backend=%r model=%r)",
                     route.repo_model_pin, route.backend, route.model)
        return route
    import models
    # with a table each model says itself who may ask for it
    trusted = models.table() is None and str(creator or "").strip().lower() in model_label_trusted_creators()
    hits = _model_label_hits(labels, trusted, creator)
    if not hits:
        return route
    name = hits[0][0]
    if route.backend_pinned:
        log.info("model label %r ignored: row %s pin wins (backend=%r model=%r)",
                 name, route.row_key, route.backend, route.model)
        return route
    return apply_model_choice(route, name, trusted, backend_resolvable, creator)


def apply_model_choice(route, name, trusted, backend_resolvable, creator=None):
    """`route` on model `name` (a native name, `claude`, a MODEL_LABEL_ALIASES label or a registry backend). The core of
    apply_model_label, also used for an operator's pick from the dashboard (trusted=True). Ignores the pin;
    callers check route.backend_pinned first. Raises ValueError (fail-closed) like apply_model_label."""
    import models
    if models.table() is not None:
        hit = models.find(name)
        if not hit:
            raise ValueError(f"model label {name!r} is not the name of a model (Settings, Models) (fail-closed)")
        if not trusted and not models.may_ask(name, creator):
            raise ValueError(f"model label {name!r}: ticket creator {creator!r} may not ask for this model "
                             "(Settings, Models) (fail-closed)")
        if models.off_problem(hit[0]):
            raise ValueError(f"model label {name!r}: {models.off_problem(hit[0])} (fail-closed)")
        backend, model, adapter = models.for_route(hit[0])
        _check_site_capability_adapter(route, adapter, "model label")
        return replace(route, env=dict(route.env), publish=dict(route.publish),
                       backend=backend, model=model, adapter=adapter)
    if name.lower() in MODEL_LABEL_ALIASES:      # an alias becomes its target before any branch below
        name = MODEL_LABEL_ALIASES[name.lower()]
    low = name.lower()
    if low in NATIVE_MODEL_ALIASES:
        backend, model = "claude", low
    elif low == "claude":
        backend, model = "claude", route.model
    else:
        if not backend_resolvable(name):
            raise ValueError(f"model label {name!r} is not a known model or spawn-registry backend (fail-closed)")
        if not trusted:
            raise ValueError(f"model label {name!r} picks a non-Anthropic backend, but ticket creator "
                             f"{creator!r} is not in MODEL_LABEL_TRUSTED_CREATORS (fail-closed)")
        backend, model = name, _NATIVE_FALLBACK_MODEL
    adapter = _model_adapter(backend)
    _check_site_capability_adapter(route, adapter, "model label")
    return replace(route, env=dict(route.env), publish=dict(route.publish),
                   backend=backend, model=model, adapter=adapter)


def apply_repo_model_pin(route, repo=None, project=None):
    """Apply the operator's model for this repo AFTER target resolution, BEFORE ticket or one-run choices. It is an
    exact choice, one for reviews and one for all other work, never a minimum.
    Config is trusted, but registry resolution and capability/harness restrictions still fail closed."""
    from routing_overrides import OVERRIDES
    hit = OVERRIDES.repo_pin(repo, project, "review" if getattr(route, "capability", "") == "mr-review" else "work")
    if not hit:
        return route
    pattern, name = hit
    return replace(on_model(route, name), model_pin=name, backend_pinned=True, repo_model_pin=pattern)


def on_model(route, name):
    """`route` on the operator's model `name`: a native name, a claude-* id or a registry backend."""
    from routing_overrides import backend_ok
    if name.startswith("claude-") and not backend_ok(name):
        return replace(route, backend="claude", model=name, adapter=_model_adapter("claude"))
    return apply_model_choice(route, name, True, backend_ok)


def on_row_model(route):
    """`route` on its row's `model`, which a ticket may change. One that the table has switched off is not refused here, or it
    would take every other override with it: no worker starts on it, and the page doesn't switch off a model in use."""
    import models
    if models.table() is None:
        return on_model(route, route.default_model)
    backend, model, adapter = models.for_route(route.default_model)
    _check_site_capability_adapter(route, adapter, "model")
    return replace(route, env=dict(route.env), publish=dict(route.publish), backend=backend, model=model, adapter=adapter)


def _check_site_capability_adapter(route, adapter, source):
    """Refuse choices that would drop cc-only browser or site capability grants.
    Call before changing the route; the caller logs the refusal and aborts the spawn."""
    if adapter != "cc" and getattr(route, "row_key", None) == "code/ui":
        raise ValueError(f"{source}: the UI browser row requires the cc harness (fail-closed)")
    if adapter != "cc" and getattr(route, "site_capability", ""):
        raise ValueError(f"{source}: site capability {route.site_capability!r} runs on the cc harness only "
                         "(fail-closed)")


def model_choice_error(name):
    """None when `name` is a model an operator may pick for one run (POST /rerun `model`), else why not. Same
    names a model label accepts; a registry backend is checked against registry metadata only."""
    from routing_overrides import backend_ok
    if not isinstance(name, str) or not name.strip():
        return "model must be a non-empty string"
    low = name.strip().lower()
    import models
    if models.table() is not None:
        if not models.find(name):
            return "model is not one of the models of this broker"
        return models.off_problem(models.find(name)[0]) or None
    if low in NATIVE_MODEL_ALIASES or low == "claude" or low in MODEL_LABEL_ALIASES or backend_ok(name.strip()):
        return None
    return "model is not a known model or spawn-registry backend"


def row_pinned(row_key):
    """True when the row `row_key` pins its model or backend (env or routing overrides), so a per-run pick
    would be ignored at spawn. Unknown rows are not pinned."""
    from routing_overrides import templates
    t = templates().get(row_key)
    if t is None:
        return False
    t = t.effective_template()
    return t.pin or bool(t.model_pin)


# A bare `hermes` ticket label flips ONE ticket's worker onto the hermes harness
# (adapters/hermes.py). Same trust model as the model label: honoured only for MODEL_LABEL_TRUSTED_CREATORS
# (ignored + logged otherwise), never on a pinned row. The label may only flip a capability listed in
# HERMES_LABEL_CAPABILITIES; anything else is a fail-closed spawn REJECT (never a silent cc fallback).
# ACTIVATION: "general" first, and only because the general row's deny-first gate
# (eph-gate floors, then unmapped DENY, then the exec-gate judge, then deny-and-report) is merged
# AND verified live. "code" is also listed: the code lane's reviewed CODE_NONCLAUDE_OK=1 posture is live on the
# broker AND the hermes adapter re-checks it at call time (adapters/hermes.py hermes_toolsets), so a `hermes`
# code ticket runs under the SAME eph-gate posture as general instead of being a fail-closed spawn REJECT.
# Anything NOT listed stays a fail-closed REJECT; do not widen without a reviewed posture like this one.
# A code constant, not env, so widening it is always a reviewed diff.
HERMES_LABEL = "hermes"
HERMES_LABEL_CAPABILITIES = frozenset({"general", "code"})
# Hermes workers never get an Anthropic route (no API-credit spend). A native/empty or
# claude-* backend is a fail-closed REJECT (it used to map to the retired claude-api registry entries); the
# ticket must choose a non-Anthropic registry backend with a model label (e.g. `model:deepseek`).
# A bare `codex` label flips ONE ticket's worker onto the Codex harness (adapters/codex.py), under the SAME trust
# rules as `hermes` (trusted creator, unpinned row, listed capability, no site capability). Codex runs on its own
# ChatGPT login, so there is no Anthropic-backend check: the harness takes its model from the backend's `codex`
# block in the spawn registry (or CODEX_BACKEND) and refuses when there is none. Both labels on one ticket refuse.
CODEX_LABEL = "codex"
CODEX_LABEL_CAPABILITIES = frozenset({"general", "code"})
ADAPTER_LABELS = {HERMES_LABEL: HERMES_LABEL_CAPABILITIES, CODEX_LABEL: CODEX_LABEL_CAPABILITIES}


def worker_choice_labels(labels):
    """The labels that pick a worker's model or harness (`model:<name>`, a bare model label, `hermes`, `codex`), as
    written. No validation or trust check: for naming the labels a merge request review skips."""
    if isinstance(labels, str):
        labels = [labels]
    names = [str(lab).strip() for lab in labels or []]
    return [n for n in names if n.lower() in ADAPTER_LABELS or n.lower().startswith(MODEL_LABEL_PREFIX)
            or _is_bare_model_label(n)]


def apply_adapter_label(route, labels, creator, capabilities=None):
    """Return `route` with a ticket's harness label (`hermes` or `codex`, see the blocks above) applied. Run AFTER
    apply_model_label (its backend choice is kept when it is a registry backend). No label, untrusted creator,
    pinned row, or a row already on that harness, returns `route` unchanged. Raises ValueError (fail-closed) when
    both labels are present, or when the row's capability is not in `capabilities` (default: the label's own
    ADAPTER_LABELS set). Pure; never mutates `route`."""
    if getattr(route, "repo_model_pin", ""):
        return route
    if isinstance(labels, str):
        labels = [labels]
    names = {str(lab).strip().lower() for lab in labels or [] if not _table_label(str(lab))}   # a model may have that name
    hits = [h for h in (HERMES_LABEL, CODEX_LABEL) if h in names]
    if not hits:
        return route
    if str(creator or "").strip().lower() not in model_label_trusted_creators():
        log.info("%s label ignored: ticket creator %r is not in MODEL_LABEL_TRUSTED_CREATORS", hits[0], creator)
        return route
    if len(hits) > 1:
        raise ValueError(f"{hits[0]} label: conflicting harness labels {hits!r} on one ticket (fail-closed)")
    harness = hits[0]
    if route.adapter == harness:
        return route
    if route.backend_pinned:
        log.info("%s label ignored: row %s backend is pinned to %r", harness, route.domain, route.backend)
        return route
    allowed = ADAPTER_LABELS[harness] if capabilities is None else capabilities
    cap = getattr(route, "capability", "read")
    _check_site_capability_adapter(route, harness, f"{harness} label")
    if cap not in allowed:
        raise ValueError(f"{harness} label: capability {cap!r} is not enabled for the {harness} harness "
                         f"(enabled: {sorted(allowed) or 'none'}) (fail-closed)")
    backend = route.backend
    import models
    if harness == HERMES_LABEL and (not backend or backend == "claude" or backend.startswith("claude-")
                                    or models.login_of(backend) == "claude"):
        raise ValueError(f"hermes label: backend {backend or 'native'!r} is Anthropic - hermes workers never run on "
                         f"Anthropic API credits; add a non-Anthropic model label, e.g. model:deepseek (fail-closed)")
    out = Route(**{**route.__dict__, "env": dict(route.env), "publish": dict(route.publish)})
    if harness == CODEX_LABEL and models.table() is not None:      # what this model may do counts, not the one before it
        backend, out.model = models.for_codex(backend) or (backend, out.model)
    out.adapter, out.backend = harness, backend
    return out


# --- Declarative N-profile routing table --------------------------------------------------
# A row = (namespace, route_pred, classify_pred, Route-template). First match wins. Phase-1 hand-wrote
# ONE row with two bespoke predicates (`_assigned_or_labelled_ansible` / `_has_ansible_signal`); this table
# generalizes that into PROFILES, a plain declarative list of (namespace, trigger_label, Route), plus a
# single matcher FACTORY (`_label_signal_predicates`, below) that derives the (lenient, strict) predicate
# pair for ANY label. Dropping in a second profile is therefore exactly one more PROFILES entry, with no new
# hand-rolled predicate function required. `Router.__init__` builds its default `rows` from PROFILES via
# `_profiles_to_rows`.
# Not a row of its own (nothing routes here): what a routes.json "read" row copies its agent name and backend pin
# from, and where the release canary takes its repo (ANSIBLE_REPO).
_READ_ROW = Route(
    domain="read",
    repo=os.getenv("ANSIBLE_REPO", ""),
    prompt_class="n/a",             # never spawned: each routes.json row names its own signed prompt
    agent="read-worker",            # the name FLEET_MODEL_SH is asked about
    read_only=True,
    backend=os.getenv("ANSIBLE_BACKEND", ""),
    pin=_row_pin("ANSIBLE_PIN"),
    backend_from_mode=True,
)

# Matcher FACTORY for SOURCE/namespace-signalled rows. Defined here (ahead of PROFILES,
# which references it at module-load time); the label factory `_label_signal_predicates` below stays the
# default for label rows; this one is the explicit override the inbox row carries. A mail-tap event carries
# NO label/assignee (a per-account new-mail sweep, not a labelled ticket), so `_label_signal_predicates`
# would REJECT it at classify (no fields gives False). This admits when the event's `source` field
# equals `source`: a namespace match, no label needed. Unlike the label pair there is NO lenient/strict
# split: a mail-tap event either IS from this source or is not, and an ingest with the right source is a
# legitimate spawn trigger, so route_pred and classify_pred are the SAME source test. Kept SEPARATE (not a
# widening of `_label_signal_predicates`) so the label rows' strict/lenient semantics stay byte-unchanged.
def _source_signal_predicates(source):
    src = str(source).strip().lower()
    if not src:   # trigger knob off: match nothing (an empty source would admit every event that has none)
        return (lambda evt: False), (lambda evt: False)

    def source_pred(evt):
        return str(evt.get("source", "")).lower() == src

    return source_pred, source_pred


# Assignee tier: matcher FACTORY for an ASSIGNEE-ONLY row. Defined here (ahead of PROFILES,
# which references it at module-load time). Mirrors `_label_signal_predicates`'s lenient/strict split
# EXACTLY (route_pred: no signal gives the namespace fallback True; classify_pred: no signal gives a reject, False),
# but differs in the field set: it matches ONLY against the event's ASSIGNEES (never labels), by EXACT
# membership (a lowercased-username set test). Kept SEPARATE (not a widening of `_label_signal_predicates`) so
# (a) a LABEL that happens to equal the username never routes here, and (b) the label rows still match over
# the assignee+label union.
def _assignee_fields(evt):
    """The ASSIGNEE signal on this event/brief, coerced to a list (labels are NOT included; parallel to
    _routing_fields but assignee-ONLY, for the assignee-tier matcher)."""
    assignees = evt.get("assignees") or []
    if isinstance(assignees, str):
        assignees = [assignees]
    return list(assignees)


def _assignee_signal_predicates(username):
    """Matcher FACTORY: given a trigger ASSIGNEE username, return the (lenient route_pred, strict
    classify_pred) pair with the SAME lenient/strict semantics as `_label_signal_predicates`, but matching
    ONLY the event's ASSIGNEES by EXACT (lowercased) membership rather than assignees+labels.

    NOTE: "No signal" here means NO routing signal AT ALL, i.e. the ASSIGNEES+LABELS union is empty (the same
    notion `_label_signal_predicates` uses, via `_routing_fields`), NOT merely "no assignee". This matters
    for first-match ordering: a LABELLED-but-unassigned event (e.g. an `eph:general`-labelled ticket with no
    assignee) is NOT "no signal"; it must fall THROUGH this assignee row to a later label row, not be
    swallowed by a namespace fallback. Using assignee-emptiness as the fallback trigger would hijack every
    later label row for any unassigned ticket.

    route_pred: LENIENT (route() when unstamped): an empty assignees+labels union gives True (namespace fallback,
    dead in practice, since the ansible row owns that fallback first); else `username` is an EXACT member of the
    (lowercased) ASSIGNEES gives True (labels are NOT consulted for the match).
    classify_pred: STRICT (classify() at ingest): an empty union gives False (reject); else exact assignee member."""
    uname = str(username).strip().lower()
    if not uname:   # trigger knob off: match nothing (else a no-signal event would hit the namespace fallback)
        return (lambda evt: False), (lambda evt: False)

    def _members(evt):
        return [str(x).lower() for x in _assignee_fields(evt)]   # MATCH is assignee-ONLY, exact

    def route_pred(evt):
        if not _routing_fields(evt):          # no signal AT ALL (empty assignee+label union): namespace fallback
            return True                       # (dead behind the ansible row, kept for structural parity)
        return uname in _members(evt)         # else EXACT assignee membership (labels never match here)

    def classify_pred(evt):
        if not _routing_fields(evt):          # no signal at ingest: do NOT admit
            return False
        return uname in _members(evt)         # else EXACT assignee membership (a 'dev' LABEL does NOT admit)

    route_pred.namespace_fallback = True   # no signal = True; Router.route only lets that pick a read row
    return route_pred, classify_pred


def _assignee_label_signal_predicates(signal):
    """Matcher FACTORY: `signal` = (username, label). A row that needs BOTH an exact ASSIGNEE and an
    exact LABEL (the infra/general row: assignee infra-eph + label infra:general). Same lenient/strict split
    as `_assignee_signal_predicates` (route_pred: an empty assignee+label union gives the namespace fallback True;
    classify_pred: an empty union gives False). Both matches are EXACT lowercased membership (a label superstring
    like "infra:general-x" does NOT admit), so dropping either half falls through to the next row (the
    plain infra-eph assignee row, stack-proposer) deterministically."""
    uname, label = (str(s).strip().lower() for s in signal)
    if not (uname and label):   # either half off: match nothing
        return (lambda evt: False), (lambda evt: False)

    def _match(evt):
        labels = evt.get("labels") or []
        if isinstance(labels, str):
            labels = [labels]
        return (uname in [str(x).lower() for x in _assignee_fields(evt)]
                and label in [str(x).strip().lower() for x in labels])

    def route_pred(evt):
        if not _routing_fields(evt):
            return True
        return _match(evt)

    def classify_pred(evt):
        if not _routing_fields(evt):
            return False
        return _match(evt)

    route_pred.namespace_fallback = True   # no signal = True; Router.route only lets that pick a read row
    return route_pred, classify_pred


def _assignee_or_label_signal_predicates(signal):
    """Matcher FACTORY: `signal` = (username, label), for a routes.json row that starts on EITHER of them, whichever
    comes first. It is one entry in PROFILES, so a ticket with both is one subject with one stamp: never two runs."""
    by_name = _assignee_signal_predicates(signal[0])[1]
    by_label = _exact_label_signal_predicates(signal[1])[1]

    def classify_pred(evt):
        return by_name(evt) or by_label(evt)

    def route_pred(evt):
        return classify_pred(evt) if _routing_fields(evt) else True

    route_pred.namespace_fallback = True   # no signal = True; Router.route only lets that pick a read row
    return route_pred, classify_pred


# A PROFILES entry is (namespace_prefix, signal, Route-template[, predicate_factory]); the first match wins. `signal`
# is the label, assignee or event source that DEFINES the row (a config knob), and the optional 4th element is the
# matcher FACTORY for it, `_label_signal_predicates` by default.
# Only the label-routed UI row gets the playwright MCP. Ordinary code/issue rows must stay browser-free,
# even when they use codex and this knob is set. An unset knob parks UI tickets at spawn,
# not at import: the neutral quick start and every other row still work without a browser config.
CODE_BROWSER_MCP_CONFIG = os.getenv("CODE_BROWSER_MCP_CONFIG", "")

# The code change-proposer write row. Routes an `eph:code-change`-labelled ticket to
# the SIGNED change-proposer prompt (domain=code, class=change-proposer). capability="code" gives
# cc.build_argv teeth: acceptEdits + git add/commit + a NARROW per-repo test-Bash (test_runner KEY into
# cc._CODE_TEST_RUNNERS), with the FULL _WRITE_DENIED floor (no push/remote/config/history-rewrite, no
# destructive shell, no network). Cred-free: the worker commits in a throwaway worktree; the BROKER pushes a
# FEATURE BRANCH and opens an MR, NEVER main. Nothing auto-merges/deploys (human-gated MR).
#
# COUPLED SURFACE: agent="code-worker" selects the fleet-model.sh model tier. ADD a
#   `code-worker) claude-opus-4-8` entry to fleet-model.sh AND the fleet per-agent model table
#   (opus in normal/high, sonnet in lean/min), or it silently falls through the catch-all default.
# The repo is resolved per ticket; only the runner has an environment fallback.
#   NO capable run until prompts/code/change-
#   proposer.md is security-reviewed and the operator hash-signs its sha256 in approved-prompts.json.
_CODE_ROW = Route(
    domain="code",
    repo="",                           # tracker tickets must declare a repo (or resolve one via inference)
    prompt_class="change-proposer",     # prompts/code/change-proposer.md; SIGNED (hash-gated; unsigned until the operator signs)
    agent=os.getenv("CODE_AGENT", "code-worker"),   # fleet-model.sh code-worker (opus; coupled surface, see note above)
    read_only=False,
    capability="code",                  # ENFORCED by cc.build_argv: acceptEdits + git-commit + scoped test-Bash, NO push
    test_runner=os.getenv("CODE_TEST_RUNNER", "pytest"),   # KEY into cc._CODE_TEST_RUNNERS; FALLBACK only, CODE_REPO_RUNNERS per-repo wins
    env=_zbus_env("CODE_ZBUS_ENV"),   # LITERAL path (no slug resolution)
    publish={                           # filled by the publisher; code MRs push a FEATURE BRANCH and open an MR, NEVER push to main
        "code_repo_path": "",           # resolved per ticket before cutting a worktree
        "mr_target_ref": os.getenv("CODE_MR_TARGET_REF", "main"),   # MR target (worktree cut FROM this; NEVER pushed to directly)
        "branch_prefix": os.getenv("CODE_BRANCH_PREFIX", "eph/code-change"),        # feature-branch namespace for the MR
        "worktree_base": os.getenv("CODE_WORKTREE_BASE", os.path.expanduser("~/.cache/ew/c")),
    },
    # Per-row inference backend override (same pattern/resolution path as GENERAL_BACKEND). Empty
    # (default) = native Claude, UNCHANGED.
    backend=os.getenv("CODE_CHANGE_BACKEND", ""),
    pin=_row_pin("CODE_CHANGE_PIN"),
    backend_from_mode=True,             # every row follows FLEET_MODE; a pin wins
    adapter=_row_adapter("CODE_CHANGE_ADAPTER"),
)

# Reuse the signed prompt, agent and feature-branch MR shape, but not the generic row's harness/backend.
# A distinct stamp keeps collapsed briefs on the UI row and shares the code concurrency group.
_CODE_UI_ROW = replace(
    _CODE_ROW,
    row_id="code/ui",
    adapter="cc",                      # fixed, never CODE_CHANGE_ADAPTER (nor a per-ticket harness choice)
    browser_mcp_config=CODE_BROWSER_MCP_CONFIG,
    test_runner=os.getenv("CODE_UI_TEST_RUNNER", "pytest"),   # shared per-repo runner maps still win
    env=_zbus_env("CODE_UI_ZBUS_ENV"),
    publish={
        "code_repo_path": "",
        "mr_target_ref": os.getenv("CODE_UI_MR_TARGET_REF", "main"),
        "branch_prefix": os.getenv("CODE_UI_BRANCH_PREFIX", "eph/code-change"),
        "worktree_base": os.getenv("CODE_UI_WORKTREE_BASE", os.path.expanduser("~/.cache/ew/c")),
    },
    backend=os.getenv("CODE_UI_BACKEND", ""),
    pin=_row_pin("CODE_UI_PIN"),
)

# GitHub/GitLab issue to code change-proposer row. Unlike _CODE_ROW (a Vikunja LABEL row), an issue
# arrives from an external forge and carries NO vikunja label, so it is SOURCE-signalled like inbox/mr
# (matches the event `source` "github"/"gitlab" via _source_signal_predicates). It REUSES the code lane
# VERBATIM: domain="code" + prompt_class="change-proposer", the SAME signed prompts/code/change-proposer.md
# (NO new prompt, NO hash change), capability="code" (acceptEdits + git-commit + Hindsight + fail-closed
# test-Bash), agent=code-worker (SAME as _CODE_ROW, so no new fleet-model.sh coupled surface). The publish is
# a FEATURE-branch MR (branch_prefix "eph/issue", NEVER a default branch; the publish_mr assert holds). The
# cc._run_worker resolves the LOCAL repo per issue or MR note from ISSUE_REPO_MAP (fail-closed on an
# unmapped repo) and overrides code_repo_path with the resolved path. Neither row has a repo fallback.
_ISSUE_CODE_ROW = Route(
    domain="code",                      # REUSE the code lane's signed prompt (prompts/code/change-proposer.md)
    repo="",                           # resolved from ISSUE_REPO_MAP, never an environment fallback
    prompt_class="change-proposer",     # SAME signed prompt as _CODE_ROW (hash-gated; do NOT create a new one)
    agent=os.getenv("CODE_AGENT", "code-worker"),   # SAME agent as _CODE_ROW (fleet-model.sh code-worker, opus)
    read_only=False,
    capability="code",                  # ENFORCED by cc.build_argv: acceptEdits + git-commit + test-Bash, NO push
    test_runner=os.getenv("ISSUE_CODE_TEST_RUNNER", ""),   # per-issue repos vary; empty means no test Bash (fail-closed)
    env=_zbus_env("ISSUE_CODE_ZBUS_ENV"),   # LITERAL path
    publish={                           # feature-branch MR; target repo resolved per issue in cc
        "code_repo_path": "",
        "mr_target_ref": os.getenv("ISSUE_CODE_MR_TARGET_REF", "main"),   # MR target (worktree cut FROM it)
        "branch_prefix": os.getenv("ISSUE_CODE_BRANCH_PREFIX", "eph/issue"),   # feature-branch namespace; NEVER main
        "worktree_base": os.getenv("ISSUE_CODE_WORKTREE_BASE", os.path.expanduser("~/.cache/ew/i")),
    },
    # Per-row inference backend override (same pattern/resolution path as GENERAL_BACKEND). Empty
    # (default) = native Claude, UNCHANGED.
    backend=os.getenv("ISSUE_CODE_BACKEND", ""),
    pin=_row_pin("ISSUE_CODE_PIN"),
    backend_from_mode=True,             # every row follows FLEET_MODE; a pin wins
    adapter=_row_adapter("ISSUE_CODE_ADAPTER"),
    # A row of its own, below code: a limit for code still counts its runs too (coalescer.py), and what the overrides
    # file sets for code counts here until this row has its own (routing_overrides.apply).
    row_id=ISSUE_ROW,
)


# The event SOURCE strings that DEFINE the two issue rows (env-overridable, same spirit as MR_REVIEW_ROW_SOURCE).
GITHUB_ISSUE_SOURCE = os.getenv("GITHUB_ISSUE_SOURCE", "github")
GITLAB_ISSUE_SOURCE = os.getenv("GITLAB_ISSUE_SOURCE", "gitlab")

# Forge-event allowlist (defense-in-depth). The issue rows above are
# _source_signal_predicates (bare source match), so absent this gate, ANY github/gitlab event
# (issue_comment / issues.edited / .closed / .labeled, PR events) that carries a repo+issue would
# classify to the code lane and spawn a WRITE worker. Today only the external tap's issue-OPEN filter
# stands between a stray forge event and a bogus spawn. This allowlist makes the broker NOT depend on
# the tap alone: only an issue-OPEN event_name admits a forge event; every other forge event is rejected
# at classify. Env-overridable so an operator can match whatever event_name their tap emits; default covers the
# common github `issues`+action `opened` and the gitlab `issue`/open spellings.
ISSUE_TRIGGERING_EVENTS = set(filter(None, os.getenv(
    "ISSUE_TRIGGERING_EVENTS", "issues.opened,issue.opened,issue.open").split(",")))
# The forge SOURCES the gate is SCOPED to (reusing the row source constants, not hard-coded). Only an
# event whose `source` is one of these is subject to ISSUE_TRIGGERING_EVENTS; vikunja/gmail/mr events are
# never in this set, so the gate never fires for them.
_FORGE_SOURCES = {GITHUB_ISSUE_SOURCE.lower(), GITLAB_ISSUE_SOURCE.lower()}

# MR-reviewer ephemeral capability: an adversarial, PURE-READ reviewer of an MR the
# broker itself opened (code change-proposer / general-worker). Unlike ansible/wiki/code (Vikunja-label
# rows) it is SOURCE-signalled like inbox (MR events carry no vikunja label), so it matches on the event
# `source` ("mr") via _source_signal_predicates. A config knob keeps the source string out of hard-code.
MR_REVIEW_ROW_SOURCE = os.getenv("MR_REVIEW_ROW_SOURCE", "mr")
# Box-local scratch root for the throwaway review worktree (checked out at the MR SOURCE branch); off
# the broker host's home, NOT the $TMPDIR/=/tmp default that fills root. cc._run_worker reads the same env default.
MR_REVIEW_WORKTREE_BASE = os.getenv("MR_REVIEW_WORKTREE_BASE", os.path.expanduser("~/.cache/eph-mr-worktrees"))

# The MR-review row. capability="mr-review" gives cc.build_argv teeth: a PURE READ grant (Read/Grep/Glob;
# Edit/Write/Bash/git/network DENIED); the reviewer reads the checked-out MR branch + the broker-injected
# diff and emits a {status,summary} verdict; the BROKER posts that verdict as an MR note (the reviewer posts
# NOTHING itself and opens no MR, so there is no merge power and no side-effect loop). read_only=True,
# publish={} (no push/merge), env={} (cred-free/pure-compute). The per-event repo_path from the mr brief
# wins over `repo` at spawn; `repo` here is only the default when a brief lacks it.
#
# COUPLED SURFACE: agent="mr-reviewer" selects the fleet-model.sh model tier. ADD a
#   `mr-reviewer) claude-opus-4-8` entry to fleet-model.sh AND the fleet per-agent model table
#   (opus in normal/high, sonnet in lean/min, since it's a review agent), or it silently falls through the
#   catch-all default. That change lives outside this repo.
_MR_REVIEW_ROW = Route(
    domain="mr-review",
    repo=os.getenv("MR_REVIEW_REPO", ""),  # default; the per-event repo_path wins at spawn
    prompt_class="agent",           # prompts/mr-review/agent.md, sha256-gated
    agent=os.getenv("MR_REVIEW_AGENT", "mr-reviewer"),  # fleet-model.sh (opus; coupled surface, add it)
    read_only=True,
    capability="mr-review",
    env={},                         # cred-free/pure-compute: reviewer posts nothing; broker posts the note
    publish={},                     # no push, no merge
    # Per-row inference backend override (same pattern/resolution path as GENERAL_BACKEND). Empty
    # (default) = native Claude, UNCHANGED.
    backend=os.getenv("MR_REVIEWER_BACKEND", ""),
    pin=_row_pin("MR_REVIEWER_PIN"),
    backend_from_mode=True,             # every row follows FLEET_MODE; a pin wins
    # Worker harness for this row. Default "cc" = inert (unchanged native Claude Code review). "hermes"
    # ALSO requires MR_REVIEWER_BACKEND set to a non-native backend; hermes_provider refuses "" / "claude"
    # (adapters/hermes.py, no Claude Code OAuth path in hermes). "codex" reviews on the Codex CLI (read-only
    # sandbox, model from the backend's `codex` block or CODEX_BACKEND). Route.__post_init__ fail-closes any value
    # outside ADAPTERS (typo'd row never silently runs on the wrong harness). The original per-row knob; every
    # other worker row now has its own <ROW>_ADAPTER (_row_adapter).
    adapter=_row_adapter("MR_REVIEW_ADAPTER"),
    # Claude as a supported reviewer backend, flipped by config alone. Empty
    # (default) = UNCHANGED: FLEET_MODE / MR_REVIEWER_BACKEND decide (deepseek today). Set to a Claude model
    # (e.g. "opus") uses the model_pin path: native Claude Code on that model in EVERY
    # fleet mode, FLEET_MODE's backend pick skipped, `model:` labels ignored. Needs MR_REVIEW_ADAPTER=cc and
    # MR_REVIEWER_BACKEND unset (or "claude"); an explicit non-native backend pin still rides through.
    model_pin=os.getenv("MR_REVIEWER_MODEL", ""),
)

# Tiered MR review: the diff's OWN risk picks which model reviews it, so a docs-only
# tweak doesn't cost the same model as a change touching the gate; review depth stays proportional to
# risk. This is the REVIEWER'S OWN model choice, a different axis from cd.py's post-review deploy-risk
# tier (same name, unrelated code). Generic by design: no deployment-specific paths here, only
# shape-of-change rules (sensitive-looking path globs, diff size); a site narrows MR_REVIEW_FULL_PATHS
# for its own gate/engine layout via config/env, same seam as cd.py's config/cd-tier.json.
#
# Escalate, never downgrade: a diff matching ANY full-tier rule is full regardless of what else it looks
# like; quick needs EVERY rule to clear (small AND every path quick-shaped). Knobs unset keeps the
# built-in generic defaults below (so an OSS install tiers out of the box); MR_REVIEWER_MODEL or
# MR_REVIEWER_BACKEND, if set (today's existing single-model pin), OVERRIDES every tier's model
# unconditionally - an operator who already pinned the reviewer keeps that exact behaviour, unchanged.
# The tier is still computed and still named on the MR note either way (transparency costs nothing).
#
# Agent-instruction / prompt-shaped files: a file an AGENT reads as directives, not prose a human reads,
# so a worker's own rewrite of one can't ride the prose-extension allowlist below into quick OR stop at
# standard - it is the single highest-leverage class of file in this repo (fix round 4: a
# narrower quick allowlist alone still let CLAUDE.local.md / AGENTS.override.md / a .claude/commands/*.md
# slip through at a smaller scale, same class of bug as the prior B2). Matched like MR_REVIEW_FULL_PATHS
# below (full path AND basename, case-insensitive), so a nested CLAUDE.local.md is caught by the
# basename alone; `.claude/*`/`.codex/*`/`prompts/*` need the `*/…/*` pair since a directory component
# isn't a basename.
_MR_REVIEW_FULL_PATHS_BUILTIN = ",".join([
    "CLAUDE*.md", "AGENTS*.md", "FLEET.md", "GEMINI.md",
    ".claude/*", "*/.claude/*", ".codex/*", "*/.codex/*",
    "prompts/*", "*/prompts/*", "SKILL.md", "commands/*.md", "*/commands/*.md",
])
# MR_REVIEW_FULL_PATHS, when set, only ADDS globs onto the built-in list above (same add-only contract
# as cd.py's own config/cd-tier.json). A site that wants its own list instead says so with a second setting,
# MR_REVIEW_FULL_PATHS_REPLACE, so nobody drops the built-in list by adding a glob. Both are read from the
# broker's environment only: a ticket or a worker can't shrink its own review depth. cd.py's categories still apply.
MR_REVIEW_FULL_PATHS_REPLACE = runtime_settings.startup_flag("MR_REVIEW_FULL_PATHS_REPLACE")
MR_REVIEW_FULL_PATHS = ",".join(dict.fromkeys(
    [g.strip() for g in _MR_REVIEW_FULL_PATHS_BUILTIN.split(",") if g.strip() and not MR_REVIEW_FULL_PATHS_REPLACE] +
    [g.strip() for g in (os.getenv("MR_REVIEW_FULL_PATHS") or "").split(",") if g.strip()]))
MR_REVIEW_FULL_DIFF_LINES = int(os.getenv("MR_REVIEW_FULL_DIFF_LINES", "") or 400)
MR_REVIEW_QUICK_MAX_DIFF_LINES = int(os.getenv("MR_REVIEW_QUICK_MAX_DIFF_LINES", "") or 20)
# Quick is a NARROW ALLOWLIST of provably low-risk NAMES/DIRECTORIES, never a blanket by-extension rule.
# Fix round 5 (broker BLOCK): the round-4 allowlist (*.md/*.rst/*.txt, matched by
# EXTENSION alone) still admitted EVERY prose-looking file in the tree into quick just because it ended in
# .md/.rst/.txt - identities.md, a charters/*.md policy file, a random agents/*.txt note - with only the
# named agent-instruction globs (MR_REVIEW_FULL_PATHS, above) escalating out. Round 5 then rewrote this as
# README*/CHANGELOG*/LICENSE*/CONTRIBUTING* (a PREFIX glob) plus docs/doc by DIRECTORY ALONE (any
# extension inside).
#
# Fix round 6 (H1): round 5 was still too wide two ways. (1) fnmatch's `*` is a plain
# wildcard with no basename anchoring, so a *prefix* glob like "README*" also hits a basename that merely
# STARTS WITH readme - "readme_utils.py", "license_check.py" - and, matched against the FULL path too (the
# same `*` crosses `/`), even a directory prefix - "changelog/gen.py" matches "CHANGELOG*" as a full-path
# hit. (2) docs/doc admitting "any extension inside" let plain executable/config code (docs/build.sh,
# docs/conf.py, docs/Makefile, app/docs/routes.py) ride the directory alone into quick. Both are now a
# CLOSED set: the named files are ANCHORED exact-basename matches only (bare, or with one of the prose
# extensions below - "README.md" matches, "README-OLD.md" and "readme_utils.py" do not), and docs/doc
# content must ALSO carry a prose extension to qualify (directory-trust alone is gone; "docs/foo.md" is
# quick, "docs/build.sh" is not). Fix round 4 (H1)'s point about a test suite being
# executable code, never quick on its own, still holds below via MR_REVIEW_QUICK_EXCLUDE_PATHS's tests/*
# exclude (belt-and-braces: a tests/README.md would otherwise match README.md by basename). Config-driven:
# a site's config/cd-tier.json `quick_patterns` list is UNIONED onto this (add-only, same contract as
# cd.py's full_patterns/extra_patterns - see _quick_patterns below), so a site may only WIDEN the
# allowlist, never narrow away these defaults.
_MR_REVIEW_QUICK_PROSE_BASENAMES = ("README", "LICENSE", "CHANGELOG", "CONTRIBUTING", "COPYING", "NOTICE")
_MR_REVIEW_QUICK_PROSE_EXTS = (".md", ".txt", ".rst")
_MR_REVIEW_QUICK_PATHS_BUILTIN = ",".join(
    list(_MR_REVIEW_QUICK_PROSE_BASENAMES)                                      # bare, extensionless
    + [b + e for b in _MR_REVIEW_QUICK_PROSE_BASENAMES for e in _MR_REVIEW_QUICK_PROSE_EXTS]  # README.md, ...
    + [f"{d}/*{e}" for d in ("docs", "doc") for e in _MR_REVIEW_QUICK_PROSE_EXTS]              # docs/*.md, ...
    + [f"*/{d}/*{e}" for d in ("docs", "doc") for e in _MR_REVIEW_QUICK_PROSE_EXTS])           # */docs/*.md, ...
MR_REVIEW_QUICK_PATHS = os.getenv("MR_REVIEW_QUICK_PATHS", _MR_REVIEW_QUICK_PATHS_BUILTIN)
# Deliberate carve-outs FROM the allowlist above (add-only, like MR_REVIEW_FULL_PATHS - a site may only
# WIDEN this, never narrow it): a path that would otherwise match the allowlist above (by basename, e.g.
# tests/README.md, or by directory, e.g. docs/.github/x) but is provably NOT the low-risk thing the
# allowlist means to admit. Fix round 4 (H1): the prior exclude list was the earlier
# report's own examples copied literally (CLAUDE.md, AGENTS.md, SKILL.md, modules/, scopes/, skills/),
# not the CLASS they stood for, so a same-class file one character off (CLAUDE.local.md,
# AGENTS.override.md, GEMINI.md, FLEET.md, any dot-directory) still slipped through at the smaller
# scale the next review caught. Rewritten as the actual classes: tests-dir content of any extension
# (belt-and-braces beside dropping tests/* from the allowlist above - a tests/README.md must not get a
# free pass either); every dot-DIRECTORY (`.*/*`, `*/.*/*` - .claude/, .codex/, .github/, .cursor/, ...;
# agent-instruction names matched elsewhere by MR_REVIEW_FULL_PATHS - CLAUDE.md/AGENTS.md/etc - still hit
# full FIRST, escalate-never-downgrade, so listing a dot-dir here only matters for one NOT already full);
# a *.txt file that is build config, not prose (CMakeLists.txt), by exact name since no extension-based
# rule can tell a build script from a text file; and the prompt-module directories this repo's OWN
# prompts render from.
#
# Fix round 7 (N2, Full review): a pip requirements file is ALSO build config, not
# prose, same class as CMakeLists.txt - but it has no single fixed name (docs/doc-requirements.txt,
# docs/rtd_requirements.txt are both real Read-the-Docs conventions, neither starting with "requirements"
# the way an exact-name exclude could catch), and a docs BUILD executes it. docs/*.txt (and */docs/*.txt)
# above still admits it by directory+extension alone, so exclude by the "*requirements*.txt" shape
# instead of an exact name - basename-matched (_glob_hit checks the basename too), so it catches the file
# regardless of which directory it lives in.
_MR_REVIEW_QUICK_EXCLUDE_BUILTIN = ",".join([
    "tests/*", "*/tests/*",
    ".*/*", "*/.*/*",
    "CMakeLists.txt", "*/CMakeLists.txt",
    "*requirements*.txt",
    "*copilot-instructions*", "charters/*", "agents/*", "*/agents/*",
    "modules/*", "*/modules/*", "scopes/*", "*/scopes/*", "skills/*", "*/skills/*",
])
MR_REVIEW_QUICK_EXCLUDE_PATHS = ",".join(dict.fromkeys(
    [g.strip() for g in _MR_REVIEW_QUICK_EXCLUDE_BUILTIN.split(",") if g.strip()] +
    [g.strip() for g in (os.getenv("MR_REVIEW_QUICK_EXCLUDE_PATHS") or "").split(",") if g.strip()]))
# Per-tier model. "" (default) for standard/full means NO override: the row's existing resolution
# (MR_REVIEWER_MODEL / FLEET_MODE) decides, exactly as before this feature. Quick defaults to haiku (a
# cheap, fast sanity check matches a cheap model); MR_REVIEW_QUICK_MODEL_CODEX is its codex-harness
# counterpart (a cheap gpt-* id), since "haiku" means nothing to that harness; "" there also means no
# override (quick-on-codex then runs whatever model the row already resolves to).
MR_REVIEW_QUICK_MODEL = os.getenv("MR_REVIEW_QUICK_MODEL", "haiku")
MR_REVIEW_QUICK_MODEL_CODEX = os.getenv("MR_REVIEW_QUICK_MODEL_CODEX", "")
MR_REVIEW_STANDARD_MODEL = os.getenv("MR_REVIEW_STANDARD_MODEL", "")
MR_REVIEW_FULL_MODEL = os.getenv("MR_REVIEW_FULL_MODEL", "opus")

MR_REVIEW_TIERS = ("skip", "quick", "standard", "full")

# Skip tier: an MR whose EVERY changed path is a ledger/anchor or wiki-content markdown file gets NO
# reviewer at all (the broker posts a neutral "skipped" note instead). Narrow allowlist, markdown only;
# the full-review globs, the size/binary/unparseable-diff rules and the mode/link/rename guards all run
# FIRST and win, and MR_REVIEW_QUICK_EXCLUDE_PATHS (tests, dot-dirs, prompt-module dirs) carves out of it.
# MR_REVIEW_SKIP_PATHS only ADDS globs (same add-only contract as MR_REVIEW_FULL_PATHS). No own size
# cap: MR_REVIEW_FULL_DIFF_LINES already sends a huge diff to full before this is consulted.
_MR_REVIEW_SKIP_PATHS_BUILTIN = ",".join([
    "STATE.md", "TASKS.md", "*-archive.md",          # ledger/anchor files (STATE, TASKS, *-archive)
    "content/*.md", "*/content/*.md",                # wiki content markdown (any depth)
])
MR_REVIEW_SKIP_PATHS = ",".join(dict.fromkeys(
    [g.strip() for g in _MR_REVIEW_SKIP_PATHS_BUILTIN.split(",") if g.strip()] +
    [g.strip() for g in (os.getenv("MR_REVIEW_SKIP_PATHS") or "").split(",") if g.strip()]))

_BINARY_DIFF_RE = re.compile(r"^Binary files .* differ$|^GIT binary patch$", re.M)

# The pair regex only matches the PLAIN (unquoted) `diff --git a/X b/X` header shape. The line regex
# matches every `diff --git ` header LINE regardless of shape, including a C-quoted header (git falls
# back to wrapping a path in double quotes with octal escapes - e.g. `diff --git "a/odd\317\200.pem"
# "b/odd\317\200.pem"` - for a path with a space or other special byte, unless `-c core.quotepath=false`
# is in effect for that invocation). Comparing their counts is how _diff_header_mismatch below notices a
# header _diff_paths silently couldn't parse.
_DIFF_GIT_HEADER_PAIR_RE = re.compile(r"^diff --git a/(.+) b/(.+)$", re.M)
_DIFF_GIT_HEADER_LINE_RE = re.compile(r"^diff --git ", re.M)


def _diff_paths(diff_text):
    """Changed file paths (both sides, deduped) parsed from a unified `git diff`'s `diff --git a/X
    b/X` headers. Pure/best-effort: a diff with no such headers (unparseable, or not a git diff at all)
    yields []. worktree.mr_diff runs with `-c core.quotepath=false` so a non-ASCII path is never
    C-quoted/escaped in that header; this parse still fails closed (empty, not a guess) on anything else
    it can't read - select_mr_review_tier treats that as "full", never "standard". See
    _diff_header_mismatch for the case where SOME headers parse and others (e.g. a C-quoted one) don't -
    this function alone can't tell that apart from "no changed files at all", since both yield []."""
    return sorted({p for m in _DIFF_GIT_HEADER_PAIR_RE.finditer(diff_text or "") for p in m.groups() if p})


def _diff_header_mismatch(diff_text):
    """True iff `diff_text` declares MORE `diff --git ` header LINES than _diff_paths' pair regex could
    parse into paths - i.e. at least one changed file's header used a shape (e.g. C-quoted) the pair
    regex doesn't capture, so that file's path(s) were silently dropped from _diff_paths' output even
    though OTHER files in the same diff parsed fine (so `paths` comes back non-empty and the
    whole-diff-unparseable check below never fires). select_mr_review_tier fails this closed to "full",
    never a lower tier that only ever saw the paths it could parse: a diff mixing one ordinary header with
    one C-quoted sensitive-path header must never be rated by the ordinary path alone."""
    total = len(_DIFF_GIT_HEADER_LINE_RE.findall(diff_text or ""))
    parsed = len(_DIFF_GIT_HEADER_PAIR_RE.findall(diff_text or ""))
    return total > parsed


def _diff_changed_lines(diff_text):
    """A cheap, format-agnostic diff 'size': the count of added/removed content lines, counted ONLY
    inside a hunk body (after a `@@ ... @@` line, until the next `diff --git `). Fix round 4
    (L1): a line-prefix check alone (every line starting with `+`/`-`, except `+++`/`---`) silently
    miscounts hunk CONTENT that itself starts with `++`/`--` (C/JS `++i;`, a SQL/Lua `--` comment, or
    even a markdown `---` rule): the diff-added `+`/`-` prefix plus that content starts with `+++`/`---`,
    which the old check mistook for the `+++ b/file`/`--- a/file` extended-header line and silently
    dropped - exactly the shape probed in the review (60 added `++`-prefixed lines counted as 0). Hunk
    tracking sidesteps this: the real `+++`/`---` header lines always appear BEFORE the first `@@` of a
    file, so once inside a hunk every `+`/`-`-prefixed line is counted regardless of what follows. Lines
    end at a newline only, as in git: str.splitlines also breaks at a form feed and others, and the text
    after one could pose as a `diff --git ` line and end the hunk."""
    count = 0
    in_hunk = False
    for ln in (diff_text or "").split("\n"):
        if ln.startswith("@@"):
            in_hunk = True
        elif ln.startswith("diff --git "):
            in_hunk = False
        elif in_hunk and (ln.startswith("+") or ln.startswith("-")):
            count += 1
    return count


def _diff_has_binary(diff_text):
    """True iff the diff declares a binary (or `-diff`-attributed, e.g. via .gitattributes) file: git
    prints 'Binary files a/X and b/X differ' (or a binary patch block) instead of +/- content lines for
    one, so _diff_changed_lines silently undercounts it. A diff this shape can't be size-checked, so
    select_mr_review_tier treats it as full outright rather than risk a large change gaming the
    line-count threshold by hiding behind a binary/-diff attribute."""
    return bool(_BINARY_DIFF_RE.search(diff_text or ""))


# A symlink (120000), a submodule/gitlink (160000), or a chmod-only mode change (`old mode`/`new mode`,
# no content lines at all) every one escapes the plain-prose/tests allowlist's size+shape checks below:
# none of them necessarily show up as "content" at all, so a 0-line `chmod +x README.md`, a 1-line
# symlink pointing a `tests/*`-looking path at `/etc/passwd`, or a 1-line gitlink pointing `tests/vendor`
# at an arbitrary commit can all look like a tiny, quick-allowlisted docs/tests change. Fix round 4
# (M1, carried from a prior round that asked for this and didn't land it): git always
# renders one of these four line shapes for such a change, so rate ANY of them at least standard, in
# front of the quick check, regardless of the (fail-closed to full, not quick) is_regular_file-shaped
# contract the allowlist above already states.
#
# Fix round 5 (broker BLOCK): those four shapes still missed a RETARGET of an
# ALREADY-TRACKED symlink/gitlink - git emits no `new file mode` line for an existing path (that only
# appears when the path is newly created) and, for a gitlink whose body isn't rendered as `Subproject
# commit` (worktree.mr_diff's `git diff` calls now force `--ignore-submodules=none --submodule=short` -
# fix round 6, M2 - precisely because a committed .gitmodules `ignore = all` otherwise drops
# that path's diff entry ENTIRELY, header and all, not merely its hunk body; without that override the
# path would be invisible here no matter what this regex matches), no content line either. The ONLY mode
# signal left is the `index <old-sha>..<new-sha> <mode>` header line itself, which always carries the file
# mode for a symlink/gitlink. Matching that line too closes the gap for both a tracked-symlink retarget
# and a gitlink pointer update with no Subproject-commit body.
#
# Fix round 6 (M1): `100755` (an executable regular file) joins `120000`/`160000` in both the
# new/deleted-file-mode line and the index-line mode checks - a brand-new executable script (`new file
# mode 100755`) or an edit to an already-executable one (mode unchanged, so it shows up ONLY on the index
# line: `index <sha>..<sha> 100755`) must rate at least standard the same way a symlink/gitlink does.
_MODE_OR_LINK_RE = re.compile(
    r"^(?:new|deleted) file mode (?:120000|160000|100755)$|^(?:old|new) mode \d+$|^Subproject commit |"
    r"^index [0-9a-f]+\.\.[0-9a-f]+ (?:120000|160000|100755)$", re.M)


def _diff_has_mode_or_link_change(diff_text):
    """True iff the diff contains a symlink/submodule/executable file-mode line, an old/new chmod-only
    mode line, a submodule pointer-update `Subproject commit` line, or an `index <sha>..<sha>
    120000|160000|100755` header (a retarget of an ALREADY-TRACKED symlink/gitlink/executable carries the
    mode only there). select_mr_review_tier never rates such a diff quick, regardless of its apparent size
    or path shape (see _MODE_OR_LINK_RE)."""
    return bool(_MODE_OR_LINK_RE.search(diff_text or ""))


# Fix round 6 (L2): a 100%-similarity rename/copy (e.g. a plain `git mv` with no content or
# mode change) renders NEITHER a content hunk NOR any mode/index line at all - just `similarity index
# 100%` + `rename from `/`rename to ` (or `copy from `/`copy to `) - so a rename of a symlink or gitlink
# whose target is unchanged is indistinguishable, by shape alone, from an equally quiet rename of an
# ordinary 100644 text file. _diff_has_mode_or_link_change above can't catch this (there is no mode line
# to match), and the path alone can look exactly like a quick-allowlist member (e.g. a docs/ path).
# Fail closed instead of assuming "regular file": a rename/copy block must carry its own positive proof of
# regular-file-ness (a `100644` on its index/mode line) to stay eligible for quick; its absence escalates
# to at least standard, same spirit as every other guard in this section.
#
# Fix round 7 (N1, Full review): the first alternative had no `^` anchor, so it
# matched `index <sha>..<sha> 100644` ANYWHERE in the block, not just on its own header line - including
# inside a `rename to <path>` (or `diff --git a/x b/<path>`) line whose PATH happens to end in literal
# text shaped like that header (e.g. a symlink renamed to `docs/index 1234567..89abcde 100644`). That
# false "regular file" proof let a renamed symlink/gitlink rate quick whenever a site's quick_patterns
# widened to cover the destination directory (e.g. `docs/*`). Anchored to `^` like the second
# alternative already was, so only an actual index-line header - never a path substring - counts as proof.
_RENAME_OR_COPY_RE = re.compile(r"^(?:rename|copy) (?:from|to) ", re.M)
_REGULAR_FILE_MODE_RE = re.compile(r"(?:^index [0-9a-f]+\.\.[0-9a-f]+ 100644$|^(?:old|new) mode 100644$)", re.M)


def _diff_has_non_regular_rename_or_copy(diff_text):
    """True iff any single `diff --git ` block of `diff_text` carries a rename/copy header (`rename
    from`/`rename to`/`copy from`/`copy to`) WITHOUT also carrying an explicit `100644` (regular file)
    mode marker in that same block - i.e. a rename/copy whose file type can't be confirmed regular.
    select_mr_review_tier never rates such a diff quick (see the comment above _RENAME_OR_COPY_RE)."""
    blocks = re.split(r"(?=^diff --git )", diff_text or "", flags=re.M)
    return any(_RENAME_OR_COPY_RE.search(b) and not _REGULAR_FILE_MODE_RE.search(b) for b in blocks)


class _QuickPatternsConfigError(ValueError):
    """config/cd-tier.json `quick_patterns` is present but not a list (see _quick_patterns)."""


def _quick_patterns(tier_cfg):
    """Quick-allowlist globs: the built-in/env MR_REVIEW_QUICK_PATHS list UNION the site's
    config/cd-tier.json `quick_patterns` list (add-only - same contract as cd.py's own full_patterns/
    extra_patterns, see cd._patterns: a site may only WIDEN the quick allowlist, never narrow it away from
    the shipped defaults by setting config). `tier_cfg` is the same parsed cd-tier.json dict
    select_mr_review_tier already threads into cd._patterns; a missing/empty `quick_patterns` leaves the
    built-in list unchanged.

    Fix round 6 (L1): `quick_patterns` MUST be a list. A string value (an operator's typo
    for a one-glob list, e.g. `"quick_patterns": "*"`) is iterable too, so the old
    `for g in (tier_cfg...get("quick_patterns") or [])` silently split it CHARACTER BY CHARACTER instead
    of raising - `"*"` alone becomes the single-character glob `"*"`, which then `_glob_hit`-matches
    EVERY path in existence, fail OPEN to quick repo-wide; a longer string like `"*.md"` becomes
    `["*", ".", "m", "d"]`, same result. Raises _QuickPatternsConfigError instead, so the caller
    (select_mr_review_tier) can fail CLOSED to "standard" rather than silently admitting every path."""
    globs = [g.strip() for g in MR_REVIEW_QUICK_PATHS.split(",") if g.strip()]
    extra = (tier_cfg or {}).get("quick_patterns")
    if extra is not None and not isinstance(extra, list):
        raise _QuickPatternsConfigError(
            f"config/cd-tier.json quick_patterns must be a list, got {type(extra).__name__}")
    globs += [str(g).strip() for g in (extra or []) if str(g).strip()]
    return globs


def _glob_hit(path, globs):
    """The first glob (of `globs`) that matches `path`, tried against the full path and the basename,
    case-insensitively (same matching style as cd.py's classify_paths); None if none hit."""
    low = (path or "").lower()
    base = low.rsplit("/", 1)[-1]
    return next((g for g in globs if fnmatch.fnmatchcase(low, g.lower()) or fnmatch.fnmatchcase(base, g.lower())),
                None)


# PASS-WITH-PREREQ owner: who runs the evidence a sandboxed worker cannot produce (a live eval, held-out rows,
# a suite that needs gate or network access). MR_PREREQ_OWNERS maps a project glob to that owner
# (`<ns/name glob>=<owner>,...`, case-insensitive, first match wins); an unmatched project gets
# MR_PREREQ_DEFAULT_OWNER. The reviewer brief carries the result as `prereq_owner`, so the prompt names no
# site's people. Read at call time, so a test or a restart-free env change takes effect on the next review.
MR_PREREQ_DEFAULT_OWNER_FALLBACK = "the gate-holder"


def parse_prereq_owner_map(raw):
    """Parse MR_PREREQ_OWNERS (`<project-glob>=<owner>,...`) into an ordered [(glob, owner)] list. Blank and
    malformed entries are skipped (and logged)."""
    out = []
    for entry in (raw or "").split(","):
        entry = entry.strip()
        if not entry:
            continue
        glob, sep, owner = entry.partition("=")
        glob, owner = glob.strip(), owner.strip()
        if sep and glob and owner:
            out.append((glob, owner))
        else:
            log.warning("MR_PREREQ_OWNERS: skipping malformed entry %r", entry)
    return out


def mr_prereq_owner(project, raw=None, default=None):
    """The configured prereq owner for `project` (an MR's `ns/name`): the first MR_PREREQ_OWNERS glob that
    matches, else MR_PREREQ_DEFAULT_OWNER, else "the gate-holder"."""
    if raw is None:
        raw = os.getenv("MR_PREREQ_OWNERS", "")
    if default is None:
        default = (os.getenv("MR_PREREQ_DEFAULT_OWNER", "") or "").strip() or MR_PREREQ_DEFAULT_OWNER_FALLBACK
    low = str(project or "").strip().lower()
    for glob, owner in parse_prereq_owner_map(raw):
        if low and fnmatch.fnmatchcase(low, glob.lower()):
            return owner
    return default


def select_mr_review_tier(diff_text, paths=None, repo=None, tier_cfg=None):
    """Pick the mr-review tier purely from the diff: returns (tier, reason). `paths`, when given,
    skips the `diff --git` parse (so a test can feed a changed-path list directly without a full diff
    blob) and also skips the fail-closed unparseable-diff rule below (an explicit, deliberate path list
    is not a parse failure). `repo` is the MR's own GitLab project ("ns/name"); `tier_cfg` is the site's
    parsed `config/cd-tier.json` (or None): both are forwarded, fresh on every call, into
    `cd._patterns(tier_cfg, repo)` to build the full-review glob set (fix round 4, L2+L3) -
    cd.py's per-repo "engine" Full category (e.g. eph-broker's own adapters/*, routing.py, ...) then only
    escalates an MR actually against THAT repo, never a blanket union applied regardless of project, and
    a site's config/cd-tier.json full_patterns/repo_patterns additions reach this review-depth tier the
    same call they reach cd.py's own deploy-merge gate, instead of only the latter. Escalate, never
    downgrade, checked in this order:
      1. a changed path matches MR_REVIEW_FULL_PATHS (agent-instruction/prompt-file globs, see above) or
         one of cd.py's own Full-path glob categories for this `repo`/`tier_cfg` (its generic
         sensitive/deploy categories plus any repo-specific one, e.g. "engine") -> full, regardless of
         size. The reason names only the matching GLOB (e.g. "a changed path matches a full-review path
         glob '*secret*'"), never the path itself: that path can be worker-chosen (a file the worker's
         own diff introduces), and the reason is posted verbatim into the MR note (see adapters/cc.py's
         _post_mr_verdict) - a glob is site config, trusted; a path is untrusted diff content;
      2. the diff is bigger than MR_REVIEW_FULL_DIFF_LINES changed lines -> full;
      3. the diff declares a binary (or -diff-attributed) file, whose true size can't be trusted from
         the +/- line count -> full (fail-closed against line-count gaming);
      4. the diff has at least one `diff --git` header line that the pair regex couldn't parse into a
         path (see _diff_header_mismatch) - e.g. one ordinary header plus one C-quoted header - -> full,
         NEVER a lower tier computed from only the paths that DID parse: that file was effectively
         invisible to checks 1-3 above, so treating the diff as if it were only the paths that parsed
         would be silent trust, not a decision. This also covers the degenerate case of NO header parsing
         at all (an empty, foreign-format, or otherwise unreadable diff with changed content);
      5. the diff contains a symlink/submodule/executable mode-only-change line (see
         _diff_has_mode_or_link_change, now also 100755) -> at least standard, never quick: none of those
         necessarily show up as sized "content" at all, so a 0-line chmod or a 1-line symlink/gitlink
         could otherwise look like a tiny docs/tests change;
      6. the diff contains a rename/copy of anything not provably a regular (100644) file (see
         _diff_has_non_regular_rename_or_copy) -> at least standard: a 100%-similarity rename/copy shows
         no content and no mode line at all, so a renamed symlink/gitlink is otherwise indistinguishable
         from a renamed text file.
    Only once none of the above fired: "skip" when EVERY changed path matches MR_REVIEW_SKIP_PATHS (ledger/
    anchor + wiki-content markdown) and none matches MR_REVIEW_QUICK_EXCLUDE_PATHS (no reviewer is spawned);
    else "quick" when EVERY changed path matches the (narrow allowlist-only,
    see above) MR_REVIEW_QUICK_PATHS plus the site's cd-tier.json `quick_patterns` additions (_quick_patterns,
    add-only, same spirit as the full-path glob union above - a non-list `quick_patterns` is a config error
    and fails closed to "standard" rather than being admitted), none matches MR_REVIEW_QUICK_EXCLUDE_PATHS, and
    the diff is at or under MR_REVIEW_QUICK_MAX_DIFF_LINES changed lines; otherwise "standard" - the common
    case, ordinary code (including tests and build files) with no sensitive/instruction path and no
    mode/link change."""
    explicit_paths = paths is not None
    paths = paths if paths is not None else _diff_paths(diff_text)
    full_globs = [g.strip() for g in MR_REVIEW_FULL_PATHS.split(",") if g.strip()]
    full_globs += sorted({g for pats in cd._patterns(tier_cfg, repo).values() for g in pats})
    hit = next((p for p in paths if _glob_hit(p, full_globs)), None)
    size = _diff_changed_lines(diff_text)
    if hit:
        return "full", f"a changed path matches a full-review path glob {_glob_hit(hit, full_globs)!r}"
    if size > MR_REVIEW_FULL_DIFF_LINES:
        return "full", f"diff is {size} changed lines (over the {MR_REVIEW_FULL_DIFF_LINES}-line full-review threshold)"
    if _diff_has_binary(diff_text):
        return "full", "diff declares a binary/undiffable file (size can't be trusted, fail-closed to full)"
    if not explicit_paths and _diff_header_mismatch(diff_text):
        return "full", ("diff has a `diff --git` header that could not be parsed into a path "
                         "(fail-closed, never standard)")
    if not explicit_paths and not paths and (diff_text or "").strip():
        return "full", "diff has changed content but no `diff --git` path header could be parsed (fail-closed, never standard)"
    quick_exclude = [g.strip() for g in MR_REVIEW_QUICK_EXCLUDE_PATHS.split(",") if g.strip()]
    skip_globs = [g.strip() for g in MR_REVIEW_SKIP_PATHS.split(",") if g.strip()]
    if (paths and not _diff_has_mode_or_link_change(diff_text)
            and not _diff_has_non_regular_rename_or_copy(diff_text)
            and all(_glob_hit(p, skip_globs) and not _glob_hit(p, quick_exclude) for p in paths)):
        return "skip", f"only ledger/wiki markdown paths ({size} changed lines), no reviewer needed"
    try:
        quick_globs = _quick_patterns(tier_cfg)
    except _QuickPatternsConfigError as e:
        return "standard", f"{e} (failed closed to standard)"
    if (paths and size <= MR_REVIEW_QUICK_MAX_DIFF_LINES and not _diff_has_mode_or_link_change(diff_text)
            and not _diff_has_non_regular_rename_or_copy(diff_text)
            and all(_glob_hit(p, quick_globs) and not _glob_hit(p, quick_exclude) for p in paths)):
        return "quick", f"small diff ({size} changed lines), only plain-docs paths"
    return "standard", "ordinary code change"


def _mr_review_tier_model(tier, adapter):
    if tier == "quick":
        return MR_REVIEW_QUICK_MODEL_CODEX if adapter == "codex" else MR_REVIEW_QUICK_MODEL
    if tier == "full":
        return MR_REVIEW_FULL_MODEL
    return MR_REVIEW_STANDARD_MODEL


def resolve_mr_review_tier(route, diff_text, paths=None, repo=None, tier_cfg=None):
    """The full tiering decision for one MR review. Picks the tier from the diff
    (select_mr_review_tier, forwarded `repo`/`tier_cfg` unchanged - see its docstring for the L2/L3
    repo-keyed-engine-glob / site-cd-tier-config seam), then resolves that tier's model: unless the operator already pinned a
    single reviewer model or backend (MR_REVIEWER_MODEL / MR_REVIEWER_BACKEND - today's behaviour, left
    completely unchanged, every tier), the tier's model knob (empty = no override, keep `route`'s
    already-resolved model/backend) is resolved FRESH from the unresolved `_MR_REVIEW_ROW` template via
    `with_model()` - never by re-running `with_model()` on the already-resolved `route`, whose `.backend`
    may already carry a FLEET_MODE-promoted non-Claude backend name that a second pass would misread as
    an explicit pin. Returns (tier, reason, model, backend, backend_pinned, prompt_class); `prompt_class`
    is "quick" only on the quick tier (prompts/mr-review/quick.md, a lighter scope sized for a cheap
    model), else the row's own (`agent`).

    The per-tier model knob is a CLAUDE-only pick (haiku/opus): it goes through the SAME FLEET_MODE
    lookup the single-model path uses (`_MR_REVIEW_ROW.with_model()`, fresh from the template, never
    `route`) before applying, so a tier never fights the fleet's own mode. If that lookup already
    promoted mr-reviewer to a non-Claude backend (FLEET_MODE routes it off Anthropic entirely), the
    tier's Claude model pick is skipped and the mode's own choice wins - unset knobs already fall through
    to this same branch, so this generalizes "unset knobs = today's single-model behaviour" to the
    mode-promoted-backend case too, instead of silently overriding FLEET_MODE's policy with a literal
    `--model haiku`/`--model opus`."""
    tier, reason = select_mr_review_tier(diff_text, paths, repo=repo, tier_cfg=tier_cfg)
    model, backend, backend_pinned = route.model, route.backend, route.backend_pinned
    template = _MR_REVIEW_ROW.effective_template()
    if not (route.backend_pinned or template.model_pin or template.backend):
        mode_resolved = template.with_model()   # the FLEET_MODE lookup, same as the single-model path
        tier_model = _mr_review_tier_model(tier, route.adapter)
        import models
        by_mode = bool(mode_resolved.backend)
        if models.table() is not None:
            # A tier model that is not in the table (or off) means the default model, but a full Claude id stays one.
            hit = models.find(tier_model, version=True)
            tier_model = tier_model if (models.is_on(hit[1]) if hit else tier_model.startswith("claude-")) else ""
            by_mode = bool(template.default_model) or bool(FLEET_MODEL_SH) and models.login_of(mode_resolved.backend) != "claude"
        if tier_model and not by_mode:
            resolved = replace(template, model_pin=tier_model).with_model()
            model, backend, backend_pinned = resolved.model, resolved.backend, resolved.backend_pinned
    prompt_class = "quick" if tier == "quick" else _MR_REVIEW_ROW.prompt_class
    return tier, reason, model, backend, backend_pinned, prompt_class


# General-purpose worker: broad tools adjudicated by the auto-classifier
# (capability="general": cc runs --permission-mode auto with a deny-floor, NO allow-list), loading the user-level rules and
# the classifier config via setting_sources="user". Cred-free like code: commits in a throwaway worktree and
# the broker pushes a FEATURE BRANCH and opens the MR (publish_mr/open_mr, feature-branch-only); a no-commit
# ticket is a clean no-op whose only output is the envelope-derived comment. Worktree target is BOUNDED by
# GENERAL_REPO_ALLOWLIST even though the toolset isn't. Signed prompt is THIN+STABLE (ephemeral-oneshot
# framing only; no user-level rules embedded, so a mode flip never breaks the sha; the user-level rules ride setting-sources).
# COUPLED SURFACE: agent="general-worker" needs a fleet-model.sh entry and a model table row (opus normal/high).
# Bus identity = its own bot (own env file); routed LAST so every narrow label wins first.
_GENERAL_ROW = Route(
    domain="general",
    repo=os.getenv("GENERAL_REPO", ""),   # default worktree target (must be in GENERAL_REPO_ALLOWLIST)
    prompt_class="agent",               # prompts/general/agent.md; SIGNED (thin+stable; unsigned until the operator signs)
    agent=os.getenv("GENERAL_AGENT", "general-worker"),   # fleet-model.sh general-worker (opus; coupled surface)
    read_only=False,
    capability="general",               # ENFORCED by cc.build_argv: --permission-mode auto + deny-floor, NO allow-list
    setting_sources=os.getenv("GENERAL_SETTING_SOURCES", "user"),   # load the user-level rules + autoMode classifier config
    mcp_config_path=os.getenv("GENERAL_MCP_CONFIG",     # strict-mcp-config, Hindsight-ONLY (fail-closed if absent)
                              os.path.expanduser("~/.config/eph-broker/general-mcp.json")),
    env=_zbus_env("GENERAL_ZBUS_ENV"),   # scoped bus identity
              # The worker may DM the operator with a blocker/status via the zbus CLI. It
              # authenticates WITH the file (never Reads it; the .*-env secret-read floor still blocks that).
    publish={                           # cred-free feature-branch MR (reuses the code publish_mr/open_mr), NEVER main
        "code_repo_path": os.getenv("GENERAL_REPO_PATH", ""),
        "mr_target_ref": os.getenv("GENERAL_MR_TARGET_REF", "main"),
        "branch_prefix": os.getenv("GENERAL_BRANCH_PREFIX", "eph/general"),
        "worktree_base": os.getenv("GENERAL_WORKTREE_BASE", os.path.expanduser("~/.cache/eph-general-worktrees")),
    },
    # @eph + @fleet general workers run on this backend (resolved from
    # /etc/site/spawn-models.json at spawn). "" (unset) = MODE-DRIVEN default (via
    # backend_from_mode below): fleet-model.sh general-worker is asked at EVERY spawn; a `claude-*` answer
    # (high/normal opus, lean sonnet) = native Anthropic with that model, any other answer (e.g. "deepseek"
    # in the cheapest mode) = that backend name, resolved and fail-closed exactly like GENERAL_BACKEND=<name>.
    # A mode flip therefore takes effect on the NEXT spawn, no broker restart. Setting GENERAL_BACKEND (in
    # ~/.config/eph-broker/eph-broker.env) PINS the backend regardless of mode ("claude" pins native).
    # Reversible: unset + restart.
    # TIER-2 (cheap-cloud: OpenRouter DeepSeek/Qwen-MoE via a litellm proxy) = THIS knob (explicit pin)
    # OR the mode-driven default above (fleet-model.sh answering a non-claude backend name).
    #   enable:  GENERAL_BACKEND=deepseek   (or any `kind:"cloud"` registry name: qwen-moe, glm, ...)
    #   effect:  --model <registry model> + --effort, base_url/ctx/small-model routes + the backend's auth
    #            key (allowlisted, sourced BY PATH from the registry's env file, with no new secret sourcing),
    #            and bypass_classifier=True (non-Anthropic backends can't run the auto classifier; the
    #            _GENERAL_DENIED floor still applies). Operator-gated, as with any backend enable.
    #   misconfig: a value that won't resolve (typo / missing registry entry) FAILS CLOSED: the turn is
    #            refused and the operator alerted, never silently re-run on native Anthropic. "claude" = native.
    backend=os.getenv("GENERAL_BACKEND", ""),
    pin=_row_pin("GENERAL_PIN"),
    backend_from_mode=True,             # unset GENERAL_BACKEND means FLEET_MODE decides (see with_model)
    adapter=_row_adapter("GENERAL_ADAPTER"),
)

# @fleet: a FULL INTERACTIVE temp fleet agent, NOT an ephemeral `claude -p` worker. The
# distinction: @eph = headless ephemeral worker (above, _GENERAL_ROW); @fleet = a real TFA a person can
# INTERACT WITH IN-PANE. Handled OUTSIDE the coalescer/CCAdapter (app.Broker._launch_tfa): the broker shells
# out to /opt/site/bin/spawn.sh --<backend> which leases a POOL bot and launches a DETACHED TMUX session (own bus
# identity, attachable via `tmux attach`, lives until spun down), seeded with the ticket. domain="tfa" is the
# marker app.ingest branches on BEFORE the coalescer. This row carries only what the launch needs (backend +
# cwd); the CCAdapter fields (prompt_class/agent/capability/mcp) are unused for a tfa row.
_TFA_ROW = Route(
    domain="tfa",
    repo=os.getenv("TFA_CWD_BASE", os.path.expanduser("~/.cache/eph-tfa")),  # BASE; _launch_tfa appends task-<id> (spawn.sh auto-mkdirs). A full TFA navigates out from here.
    prompt_class="n/a",                                   # unused (no prompt render for a tfa row)
    agent="",                                             # unused (model/effort come from spawn.sh's registry)
    backend=os.getenv("TFA_BACKEND", ""),                 # spawn.sh --<backend>; unset = no flag (spawn.sh default)
    pin=_row_pin("TFA_PIN"),
)

# Every row now carries a per-row inference backend override, resolved through the SAME path as
# GENERAL_BACKEND (cc.load_backend / spawn-models registry, cc._one_turn); empty (default) = native Claude,
# unchanged.
# Env knobs: CODE_CHANGE_BACKEND, CODE_UI_BACKEND, ISSUE_CODE_BACKEND, MR_REVIEWER_BACKEND, GENERAL_BACKEND
# (mode-driven), TFA_BACKEND, and ANSIBLE_BACKEND for routes.json "read" rows.
# MR_REVIEWER_MODEL pins the reviewer to a native Claude model (see _MR_REVIEW_ROW).
# Harness knobs, same rows (default cc, see _row_adapter): CODE_CHANGE_ADAPTER, ISSUE_CODE_ADAPTER, MR_REVIEW_ADAPTER,
# GENERAL_ADAPTER. A harness that can't run a row's capability refuses the spawn (fail-closed).

def _build_profiles():
    """The PROFILES table."""
    return list(_BASE_PROFILES)


def _exact_label_signal_predicates(label):
    """LABEL-only matcher for UI and config rows. Same lenient/strict split as `_label_signal_predicates`,
    but EXACT lowercased membership in LABELS only: a superstring or same-named assignee never admits."""
    want = str(label).strip().lower()

    def _match(evt):
        labels = evt.get("labels") or []
        if isinstance(labels, str):
            labels = [labels]
        return want in [str(x).strip().lower() for x in labels]

    def route_pred(evt):
        if not _routing_fields(evt):
            return True
        return _match(evt)

    def classify_pred(evt):
        if not _routing_fields(evt):
            return False
        return _match(evt)

    route_pred.namespace_fallback = True   # no signal = True; Router.route only lets that pick a read row
    return route_pred, classify_pred


_BASE_PROFILES = [
    ("vikunja:task", CODE_UI_ROW_LABEL, _CODE_UI_ROW, _exact_label_signal_predicates),
    ("vikunja:task", CODE_ROW_LABEL, _CODE_ROW),
    # @dev ASSIGNEE (no label) routes to the SAME code change-proposer row. Assignee-ONLY, exact
    # membership (_assignee_signal_predicates). Placed AFTER the narrow-label rows so an explicit label
    # still wins first-match, and BEFORE the general row so assignee is the FALLBACK tier, not the catch-all.
    ("vikunja:task", DEV_ASSIGNEE, _CODE_ROW, _assignee_signal_predicates),
    # FLEET_ASSIGNEE (@eph, no label) gives the general worker row. Assignee-ONLY, exact membership
    # (_assignee_signal_predicates), the general mirror of the @dev row above. Placed AFTER the @dev assignee
    # row and BEFORE the eph:general LABEL row (both give the identical _GENERAL_ROW, so order between them is
    # stamp-insensitive); AFTER all narrow-label + @dev rows so an explicit narrow label still wins first.
    ("vikunja:task", FLEET_ASSIGNEE, _GENERAL_ROW, _assignee_signal_predicates),
    # @fleet ASSIGNEE (no label) gives a FULL INTERACTIVE TFA, NOT the headless general worker.
    # domain="tfa" makes app.ingest launch spawn.sh (real tmux TFA) instead of enqueuing a coalescer worker.
    ("vikunja:task", FLEET_ASSIGNEE_ALT, _TFA_ROW, _assignee_signal_predicates),
    # appended so first-match order for the existing vikunja rows is unchanged; source-signalled like inbox.
    # Separate subject from the reviewer: a human note must never become a reviewer forward.
    ("mr:note:", "mr", _CODE_ROW, _mr_note_signal_predicates),
    ("mr", MR_REVIEW_ROW_SOURCE, _MR_REVIEW_ROW, _source_signal_predicates),
    # GitHub/GitLab issue gives a code change-proposer. Source-signalled (github/gitlab namespaces); both give
    # the SAME _ISSUE_CODE_ROW (code lane reused). Distinct namespaces from every vikunja row, so first-match
    # order for the vikunja rows is untouched.
    ("github", GITHUB_ISSUE_SOURCE, _ISSUE_CODE_ROW, _source_signal_predicates),
    ("gitlab", GITLAB_ISSUE_SOURCE, _ISSUE_CODE_ROW, _source_signal_predicates),
    ("vikunja:task", GENERAL_ROW_LABEL, _GENERAL_ROW),   # routed LAST: narrow labels win first
]


def _trigger_on(entry):
    """False when the row's trigger is empty (an unset knob): an assignee+label row needs both halves."""
    sig = entry[1]
    return all(str(s).strip() for s in sig) if isinstance(sig, tuple) else bool(str(sig).strip())


_BASE_PROFILES = [e for e in _BASE_PROFILES if _trigger_on(e)]
# An older config may still name the trigger of a row that is not part of this tree. Say so: nothing would start.
for _knob in ("ANSIBLE_ROW_LABEL", "WIKI_ROW_LABEL", "INFRA_ASSIGNEE", "INBOX_ROW_SOURCE", "ZULIP_ROW_SOURCE"):
    if os.getenv(_knob, "").strip():
        log.warning("routing: %s is set, but there is no built-in row for it; add your own in routes.json "
                    "(docs/routes.md)", _knob)
# routes.json: site-defined agent types. A deployment adds its own rows in CONFIG_DIR/routes.json without
# touching this file: each row names a trigger (an exact label and/or assignee on a tracker ticket), a signed
# prompt and one of the capabilities below (or a site capability built on one, see load_site_capabilities). Tool
# grants stay in code (cc.capability_tool_grant); a row can only pick from this menu, and each entry's plumbing (publish target, MCP config, setting sources, bus env) is copied
# from the built-in row that already runs that capability. "read" = the read-only grant in a throwaway worktree
# of the row's repo (agent and backend pin from _READ_ROW). Other capabilities need per-row code (inbox
# accounts, wiki publish, MR events) and are refused.
CONFIG_ROUTE_CAPABILITIES = {"read": _READ_ROW, "code": _CODE_ROW, "general": _GENERAL_ROW}
# prompt domains cc.py/app.py branch on by name (tfa launch, inbox account gate, infra grants): a config row
# reusing one would inherit that special handling, so they are refused.
CONFIG_ROUTE_RESERVED_DOMAINS = frozenset({"tfa", "inbox", "infra"})
_CONFIG_ROUTE_KEYS = {"id", "match", "prompt", "capability", "repo", "repos", "workdir", "agent", "model",
                      "repo_lock_scope", "wall_clock_s"}


def route_repo_allowed(capability, repo):
    """True iff the shared allowlists let a routes.json row of this capability use `repo`."""
    if capability == "code":
        return code_repo_allowed(repo)
    if capability == "general":
        return general_repo_allowed(repo)
    return code_repo_allowed(repo) or general_repo_allowed(repo)


def pick_route_repo(repos, text):
    """The repo of `repos` that a ticket names with a `repo:` line, by its folder or its name: (repo, None), or
    (None, why not). A row with a single repo needs no line. A line that names something else is never ignored."""
    if not repos:
        return None, "this kind of work has no repo yet"
    ref = parse_repo_token(text) or parse_repo_ref(text)
    if not ref:
        if declared_line(text, "repo:"):
            return None, "its repo: line names no repo"
        if len(repos) == 1:
            return repos[0], None
        return None, "the ticket doesn't say which repo"
    if ref in repos:
        return ref, None
    path, several = resolve_repo_name(text, repos)
    if several:
        return None, f"more than one repo is called {ref!r}"
    return (path, None) if path else (None, f"{ref!r} is not a repo of this kind of work")

# Every capability name cc.capability_tool_grant knows. A site capability may not reuse one.
BUILTIN_CAPABILITIES = frozenset({"read", "write", "code", "general", "inbox", "inbox-chat", "mr-review",
                                  })
# One permission rule as Claude Code writes it: `Tool` or `Tool(spec)`, no nested parens, no commas, one line.
_TOOL_RULE_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]*(\([^(),\x00-\x1f]+\))?")
# A Bash allow rule that admits every command (bare, `*`-led, or `:*`): it would make the grant shell access.
_BROAD_BASH_RE = re.compile(r"Bash(\(\s*(\*.*|:\*)\s*\))?")
# ...and so does allowing a shell, an interpreter, a command runner or a wrapper, whatever follows it
# (`Bash(bash:*)`). The head is the first word once quotes, VAR=value prefixes and `command`/`builtin` (and their
# flags) are stripped, so `Bash("bash" -c:*)`, `Bash(X=1 sh:*)` and `Bash(command -p bash:*)` are caught too; a head
# with a glob, `$`, `{` or `~` in it is refused outright (`Bash($SHELL:*)`, `Bash(/bin/ba?h:*)`). A listed head
# with a version suffix is refused too (`tclsh8.6`, `ksh93`, `python3.11`). So is a script runner (`make`,
# `npm run`, `tox`): it runs files the worker can edit. Best effort: find, sed and git stay allowed (they can run
# commands too; docs/routes.md says so), broker.yaml is the operator's.
_SHELL_HEADS = frozenset({
    "sh", "bash", "rbash", "dash", "zsh", "ksh", "mksh", "pdksh", "oksh", "yash", "ash", "fish", "csh", "tcsh",
    "rc", "es", "elvish", "nu", "xonsh", "pwsh", "busybox", "toybox",
    "awk", "gawk", "mawk", "nawk", "tclsh", "wish", "expect", "osascript",
    "python", "pypy", "perl", "ruby", "php", "lua", "luajit",
    "node", "nodejs", "deno", "bun", "bunx", "npx", "pnpx", "uvx",
    "make", "tox", "nox",
    "env", "xargs", "exec", "eval", "source", ".", "sudo", "su", "doas", "pkexec", "runuser", "setpriv", "nohup",
    "timeout", "nice", "ionice", "chrt", "taskset", "stdbuf", "time", "setsid", "flock", "unshare", "nsenter",
    "chroot", "script", "watch", "parallel", "strace", "ltrace", "gdb", "systemd-run", "bwrap", "firejail"})
# One explicit name per listed head, plus an optional version suffix: `(sh|bash|...)[0-9.]*`.
_SHELL_HEAD_RE = re.compile("(" + "|".join(re.escape(h) for h in sorted(_SHELL_HEADS)) + r")[0-9.]*")
_SHELL_HEAD_GLOB = re.compile(r"[$*?\[{~]")
_SHELL_RUNNERS = frozenset({("uv", "run"), ("npm", "exec"), ("npm", "x"), ("npm", "run"), ("pnpm", "exec"),
                            ("pnpm", "dlx"), ("pnpm", "run"), ("yarn", "dlx"), ("yarn", "run"), ("bun", "run"),
                            ("poetry", "run"), ("pipenv", "run"), ("pdm", "run"), ("cargo", "run"), ("go", "run")})


def _allows_a_shell(rule):
    """True when a Bash allow rule's head is a shell, an interpreter or a command runner."""
    m = re.fullmatch(r"Bash\((.*)\)", rule)
    if not m:
        return False
    words = [w for w in (re.sub(r"[\"'`\\]", "", w) for w in re.split(r"[\s:]+", m.group(1))) if w]
    after_command = False
    while words and (re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", words[0]) or words[0] in ("command", "builtin")
                     or (after_command and words[0].startswith("-"))):
        after_command = after_command or words[0] in ("command", "builtin")
        words.pop(0)
    if not words or _SHELL_HEAD_GLOB.search(words[0]):
        return True
    head = os.path.basename(words[0]).lower()
    return (bool(_SHELL_HEAD_RE.fullmatch(head))
            or tuple(w.lower() for w in words[:2]) in _SHELL_RUNNERS)


class CapabilitiesConfigError(ValueError):
    """broker.yaml `capabilities:` is invalid. Raised at import, so the broker refuses to start (fail-closed)."""


def load_site_capabilities(doc=None):
    """broker.yaml `capabilities:` -> {name: {"base", "allow", "deny"}} (tuples). A site capability is one of the
    CONFIG_ROUTE_CAPABILITIES bases plus extra rules: `allow` entries are added to the base's --allowedTools and
    `deny` entries to its --disallowedTools. The base's deny floor stays as is and deny always wins, so a site
    capability can never lift a base deny. `general` takes no `allow` (an allow entry skips the auto-mode
    classifier). No section -> {} (nothing changes)."""
    caps = site_env.section("capabilities") if doc is None else doc
    if caps is None:
        return {}
    where = f"{site_env.BROKER_CONFIG}: capabilities"
    if not isinstance(caps, dict):
        raise CapabilitiesConfigError(f"{where}: expected a mapping of name: {{base, allow, deny}}")
    out = {}
    for name, spec in caps.items():
        at = f"{where}.{name}"
        if not isinstance(name, str) or not _CONFIG_ROUTE_ID_RE.fullmatch(name):
            raise CapabilitiesConfigError(f"{at}: name must be lowercase letters, digits and dashes (max 40)")
        if name in BUILTIN_CAPABILITIES:
            raise CapabilitiesConfigError(f"{at}: clashes with a built-in capability")
        if not isinstance(spec, dict):
            raise CapabilitiesConfigError(f"{at}: expected {{base, allow, deny}}")
        extra = {k for k in spec if not str(k).startswith("_")} - {"base", "allow", "deny", "description"}
        if extra:
            raise CapabilitiesConfigError(f"{at}: unknown key(s) {sorted(extra)}")
        base = spec.get("base")
        if base not in CONFIG_ROUTE_CAPABILITIES:
            raise CapabilitiesConfigError(f"{at}: base must be one of {', '.join(sorted(CONFIG_ROUTE_CAPABILITIES))}")
        rules = {}
        for k in ("allow", "deny"):
            v = spec.get(k, [])
            if not isinstance(v, list) or not all(isinstance(x, str) and _TOOL_RULE_RE.fullmatch(x) for x in v):
                raise CapabilitiesConfigError(f'{at}: {k} must be a list of rules like "Read" or "Bash(wc -w:*)"')
            rules[k] = tuple(dict.fromkeys(v))
        if base == "general" and rules["allow"]:
            raise CapabilitiesConfigError(f"{at}: base general takes no allow rules (they would skip the "
                                          "auto-mode classifier); use deny only")
        broad = [r for r in rules["allow"] if _BROAD_BASH_RE.fullmatch(r) or _allows_a_shell(r)]
        if broad:
            raise CapabilitiesConfigError(f"{at}: allow {broad} admits every shell command; name the commands")
        out[name] = {"base": base, "allow": rules["allow"], "deny": rules["deny"]}
    return out
_CONFIG_ROUTE_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")             # always .fullmatch (a "$" admits "x\n")
_CONFIG_ROUTE_PROMPT_RE = re.compile(r"([a-z0-9][a-z0-9_-]*)/([a-z0-9][a-z0-9_-]*)")
_CONFIG_ROUTE_NAME_RE = re.compile(r"[A-Za-z0-9._:-]{1,80}")
_HERE = os.path.dirname(os.path.abspath(__file__))
ROUTES_PATH = os.getenv("ROUTES_PATH", os.path.join(config_paths.config_dir(),
                                                    "routes.json"))


class RoutesConfigError(ValueError):
    """routes.json is present but invalid. Raised at import, so the broker refuses to start (fail-closed)."""


def _builtin_row_keys():
    keys = {e[2].row_key for e in _build_profiles()}
    return keys | {_TFA_ROW.row_key}


def load_config_routes(path=None, prompts_dir=None, approved_path=None, site_caps=None):
    """Read routes.json (or the broker.yaml `routes:` list) and return its rows as PROFILES entries, in file order.
    No file -> [] (the built-in table, unchanged). Any problem -> RoutesConfigError naming the row and field; nothing is half-loaded.
    A row whose prompt is not signed, or was changed afterwards, is loaded and waits: it still takes its tickets, so none
    falls through to a row with other rights, and the queue keeps them (waits_for_signature). Every spawn passes the same
    sha256 gate again."""
    from prompts import PromptLoader, PromptNotApproved
    site_caps = SITE_CAPABILITIES if site_caps is None else site_caps
    rows = None if path or os.getenv("ROUTES_PATH") else site_env.section("routes")   # an explicit path wins
    if rows is not None:
        path = site_env.SAVED.path if "routes" in site_env.SAVED_AT_START else site_env.BROKER_CONFIG
        if os.path.exists(ROUTES_PATH):
            log.warning("routes: %s sets the routes, %s is ignored", os.path.basename(path), ROUTES_PATH)
        if not isinstance(rows, list):
            raise RoutesConfigError(f"{path}: routes must be a list of rows")
        doc = {"routes": rows}
    else:
        path = path or ROUTES_PATH
        try:
            with open(path, encoding="utf-8") as f:
                raw = f.read()
        except FileNotFoundError:
            return []
        except (OSError, UnicodeDecodeError) as e:
            raise RoutesConfigError(f"{path}: unreadable ({e})")
        try:
            doc = json.loads(raw)
        except ValueError as e:
            raise RoutesConfigError(f"{path}: not valid JSON ({e})")
    if not isinstance(doc, dict) or not isinstance(doc.get("routes"), list):
        raise RoutesConfigError(f'{path}: expected {{"routes": [...]}}')
    extra = {k for k in doc if not k.startswith("_")} - {"routes"}
    if extra:
        raise RoutesConfigError(f"{path}: unknown top-level key(s) {sorted(extra)}")
    loader = PromptLoader(prompts_dir or config_paths.prompts_dir(),
                          approved_path or config_paths.approved_path())
    reserved_ids, seen, entries = _builtin_row_keys(), set(), []
    # every built-in tracker row, wherever it sits: a config row whose own signal one of them also matches would
    # be pre-empted (narrow rows ahead of the splice, possibly with MORE capability) or would take over a
    # built-in fallback trigger (@eph, @fleet, eph:general) after it.
    builtin_rows = [r for r in _profiles_to_rows(_build_profiles()) if r[0] == "vikunja:task"]
    for n, row in enumerate(doc["routes"]):
        where = f"{path}: routes[{n}]"
        if not isinstance(row, dict):
            raise RoutesConfigError(f"{where}: expected an object")
        rid = row.get("id")
        if isinstance(rid, str):
            where = f"{path}: route {rid!r}"
        extra = {k for k in row if not k.startswith("_")} - _CONFIG_ROUTE_KEYS
        if extra:
            raise RoutesConfigError(f"{where}: unknown key(s) {sorted(extra)}")
        missing = [k for k in ("id", "match", "prompt", "capability") if k not in row]
        places = [k for k in ("repo", "repos", "workdir") if k in row]
        if not places:
            missing.append("repo")
        if missing:
            raise RoutesConfigError(f"{where}: missing {missing}")
        if not isinstance(rid, str) or not _CONFIG_ROUTE_ID_RE.fullmatch(rid):
            raise RoutesConfigError(f"{where}: id must be lowercase letters, digits and dashes (max 40)")
        if rid in reserved_ids:
            raise RoutesConfigError(f"{where}: id clashes with a built-in row")
        if rid in seen:
            raise RoutesConfigError(f"{where}: duplicate id")
        seen.add(rid)
        match = row["match"]
        words = {k: v for k, v in match.items() if k != "any"} if isinstance(match, dict) else {}
        halves = set(words) & {"label", "assignee"}
        if not halves or set(words) - {"label", "assignee", "tracker"} or not all(
                isinstance(v, str) and v.strip() for v in words.values()):
            raise RoutesConfigError(f'{where}: match must be {{"label": "..."}}, {{"assignee": "..."}} or both')
        if type(match.get("any", False)) is not bool or match.get("any") and len(halves) < 2:
            raise RoutesConfigError(f'{where}: match any must be true or false, and it needs a label and an assignee')
        tracker = match.get("tracker", "vikunja")
        if not connections.by_label(tracker):
            raise RoutesConfigError(f"{where}: match.tracker {tracker!r} is not a connection where a label or an assigned "
                                    f"person can start work")
        cannot = [k for k, s in (("label", "label"), ("assignee", "person"))
                  if k in match and s not in connections.ALL[tracker].about["starts"]]
        if cannot:
            raise RoutesConfigError(f"{where}: {tracker} can't start work by {cannot[0]}")
        own = tracker != "vikunja"         # then the built-in rows, which all count in Vikunja, can't be in its way
        cap, site_cap = row["capability"], ""
        if isinstance(cap, str) and cap in site_caps:
            cap, site_cap = site_caps[cap]["base"], cap
        if not isinstance(cap, str) or cap not in CONFIG_ROUTE_CAPABILITIES:
            raise RoutesConfigError(f"{where}: unknown capability {cap!r} "
                                    f"(allowed: {', '.join(sorted(CONFIG_ROUTE_CAPABILITIES) + sorted(site_caps))})")
        m = _CONFIG_ROUTE_PROMPT_RE.fullmatch(row["prompt"]) if isinstance(row["prompt"], str) else None
        if not m:
            raise RoutesConfigError(f'{where}: prompt must be "<domain>/<class>" (prompts/<domain>/<class>.md)')
        domain, prompt_class = m.groups()
        if domain in CONFIG_ROUTE_RESERVED_DOMAINS:
            raise RoutesConfigError(f"{where}: prompt domain {domain!r} is reserved for a built-in row")
        try:
            loader.load(prompt_class, domain)
        except PromptNotApproved:
            log.warning("routes: %s waits, its instructions need a signature. Run on the host: eph-broker sign %s", rid,
                        row["prompt"])
        except (OSError, UnicodeDecodeError) as e:
            raise RoutesConfigError(f"{where}: prompt file missing or unreadable ({e})")
        workdir, repos = row.get("workdir"), row.get("repos")
        if len(places) > 1:
            raise RoutesConfigError(f"{where}: set {places[0]} or {places[1]}, not both")
        if workdir is not None:
            # A persistent cwd that loads its own charter (Route.workdir): read-only rows only, allowlisted.
            if not isinstance(workdir, str) or not os.path.isabs(workdir) or os.path.normpath(workdir) != workdir:
                raise RoutesConfigError(f"{where}: workdir must be a normalized absolute path")
            if cap != "read" or site_cap:
                raise RoutesConfigError(f"{where}: workdir is only allowed on a capability read row")
            if not route_workdir_allowed(workdir):
                raise RoutesConfigError(f"{where}: workdir {workdir!r} is not in ROUTE_WORKDIR_ALLOWLIST")
            repo = workdir                 # shown as the row's location; no worktree is cut from it
        elif "repos" in row:
            if not isinstance(repos, list) or not all(isinstance(r, str) and os.path.isabs(r) for r in repos):
                raise RoutesConfigError(f"{where}: repos must be a list of absolute paths")
            if len(set(repos)) < len(repos):
                raise RoutesConfigError(f"{where}: repos names one of them twice")
            bad = [r for r in repos if not route_repo_allowed(cap, r)]
            if bad:
                raise RoutesConfigError(f"{where}: repos {bad} are not in " + {
                    "code": "CODE_REPO_ALLOWLIST", "general": "GENERAL_REPO_ALLOWLIST"}.get(
                        cap, "CODE_REPO_ALLOWLIST or GENERAL_REPO_ALLOWLIST"))
            repo = repos[0] if len(repos) == 1 else ""       # with several the ticket says which one
        else:
            repo = row["repo"]
            if not isinstance(repo, str) or not os.path.isabs(repo):
                raise RoutesConfigError(f"{where}: repo must be an absolute path")
            if cap == "code" and not code_repo_allowed(repo):
                raise RoutesConfigError(f"{where}: repo {repo!r} is not in CODE_REPO_ALLOWLIST")
            if cap == "general" and not general_repo_allowed(repo):
                raise RoutesConfigError(f"{where}: repo {repo!r} is not in GENERAL_REPO_ALLOWLIST")
            if cap == "read" and not (code_repo_allowed(repo) or general_repo_allowed(repo)):
                raise RoutesConfigError(f"{where}: repo {repo!r} is in neither CODE_REPO_ALLOWLIST nor "
                                        "GENERAL_REPO_ALLOWLIST")
        for k in ("agent", "model"):
            if k in row and not (isinstance(row[k], str) and _CONFIG_ROUTE_NAME_RE.fullmatch(row[k])):
                raise RoutesConfigError(f"{where}: {k} must be a plain name")
        label, assignee = match.get("label", "").strip(), match.get("assignee", "").strip()
        either = match.get("any") is True
        probes = [{"source": tracker, "labels": [lb] if lb else [], "assignees": [who] if who else []}
                  for lb, who in ([(label, ""), ("", assignee)] if either else [(label, assignee)])]
        for _ns, _rp, classify_pred, other in builtin_rows:
            if not own and any(map(classify_pred, probes)):
                raise RoutesConfigError(f"{where}: match {match} is also matched by built-in row "
                                        f"{other.row_key!r}; pick a label/assignee no built-in row matches")
        ns = f"{tracker}:" if own else "vikunja:task"
        for taken, signal, other, factory in entries:
            if taken == ns and any(map(factory(signal)[1], probes)):
                raise RoutesConfigError(f"{where}: match {match} is already taken by route {other.row_key!r} "
                                        "(earlier in the file; this row would never run)")
        tmpl = CONFIG_ROUTE_CAPABILITIES[cap]
        if row.get("repo_lock_scope", tmpl.repo_lock_scope) not in ("phases", "run"):
            raise RoutesConfigError(f"{where}: repo_lock_scope must be 'phases' or 'run'")
        # agent + backend pin come from the template row, so fleet-model.sh and an operator's <ROW>_BACKEND pin
        # apply as they do to the built-in worker of that capability
        fields = dict(domain=domain, repo=repo, prompt_class=prompt_class, agent=row.get("agent", tmpl.agent),
                      capability=cap, row_id=rid, model_pin=row.get("model", ""), backend=tmpl.backend, pin=tmpl.pin,
                      backend_from_mode=True, from_config=True, site_capability=site_cap,
                      repo_lock_scope=row.get("repo_lock_scope", tmpl.repo_lock_scope),
                      wall_clock_s=row.get("wall_clock_s"), repos=repos)
        if cap != "read":
            fields.update(read_only=False, env=dict(tmpl.env), test_runner=tmpl.test_runner,
                          setting_sources=tmpl.setting_sources, mcp_config_path=tmpl.mcp_config_path,
                          publish={**tmpl.publish, "code_repo_path": repo, "branch_prefix": f"eph/{rid}"})
        if workdir is not None:
            fields.update(workdir=workdir, setting_sources="project")   # load the dir's own CLAUDE.md + .claude/
        try:
            route = Route(**fields)
        except ValueError as e:
            raise RoutesConfigError(f"{where}: {e}") from e
        both = _assignee_or_label_signal_predicates if either else _assignee_label_signal_predicates
        signal, factory = ((assignee, label), both) if label and assignee else \
            (assignee, _assignee_signal_predicates) if assignee else (label, _exact_label_signal_predicates)
        entries.append((ns, signal, route, _only_from(tracker, factory) if own else factory))
    return entries


def waits_for_signature(row_key):
    """The name of the instructions that this row waits for, "" when it can start. Only the rows from the config wait, a
    built-in one refuses at its start. It is asked again each time, so a signature counts at once. Instructions that were
    saved for the row and only count after a restart hold it too: nobody has read them yet."""
    from prompts import PromptLoader
    names = ["%s/%s" % (e[2].domain, e[2].prompt_class) for e in PROFILES if e[2].from_config and e[2].row_key == row_key]
    if not names:
        return ""
    saved = (site_env.SAVED.values or {}).get("routes")
    names += [r["prompt"] for r in saved if isinstance(r, dict) and r.get("id") == row_key and isinstance(r.get("prompt"), str)
              ] if isinstance(saved, list) and not os.getenv("ROUTES_PATH") else []
    loader = PromptLoader(config_paths.prompts_dir(), config_paths.approved_path())
    for name in dict.fromkeys(names):
        domain, _, prompt_class = name.partition("/")
        try:
            if loader.read(prompt_class, domain)[0] != "ok":
                return name
        except OSError:
            return name
    return ""


def _only_from(name, factory):
    """The matcher of `factory`, for events of one added connection. Without a source, or from another one, it never
    matches: a label that means something in one tracker says nothing in the next."""
    def made(signal):
        _lenient, strict = factory(signal)

        def pred(evt):
            return evt.get("source") == name and strict(evt)
        return pred, pred
    made.within = factory                # settings_lists.py asks what the signal means
    return made


def _new_ticket_predicates(name):
    """A new ticket on an added connection. Who opened it is checked in Router.classify."""
    def pred(evt):
        return evt.get("source") == name and evt.get("event_name") in ISSUE_TRIGGERING_EVENTS
    return pred, pred


def connection_rows():
    """The rows for the added connections where a new ticket starts work: the one for issues, like GitHub and GitLab."""
    return [(f"{name}:", name, _ISSUE_CODE_ROW, _new_ticket_predicates) for name in connections.by_ticket()]


def _with_config_routes(rows, extra):
    """Splice config rows in AFTER every built-in narrow row and BEFORE the general fallbacks (the first
    _GENERAL_ROW entry, i.e. the @eph assignee row, then @fleet and the eph:general label). A built-in label or
    assignee still wins first-match; a config row wins over the catch-alls. No config rows -> `rows` itself."""
    if not extra:
        return rows
    i = next((n for n, e in enumerate(rows) if e[2] is _GENERAL_ROW), len(rows))
    return rows[:i] + list(extra) + rows[i:]


def assignee_dispatch_domains(evt):
    """The row domains the event's ASSIGNEES name via the assignee-tier PROFILES rows (@dev gives code,
    @eph gives general, @fleet gives tfa). echo_guard admits an agent handoff only if classify() lands in this set,
    i.e. the event routes to the row its assignee actually dispatches to. The code assignee also dispatches
    to code/ui when its exact label wins; other narrow label rows still drop. Derived from PROFILES, so
    the env knobs stay the single source of truth."""
    members = {str(a).strip().lower() for a in _assignee_fields(evt)}
    out = set()
    for e in PROFILES:
        factory = e[3] if len(e) > 3 else None
        if factory is _assignee_signal_predicates and str(e[1]).strip().lower() in members:
            out.add(e[2].row_key)
        elif (factory in (_assignee_label_signal_predicates, _assignee_or_label_signal_predicates)
              and str(e[1][0]).strip().lower() in members):
            out.add(e[2].row_key)          # the assignee half names it; classify() still needs the label of an "and" row
    if _CODE_ROW.row_key in out:
        out.add(_CODE_UI_ROW.row_key)     # UI is a code specialization; classify() still needs its exact label
    return out


def label_dispatch_domains(evt):
    """The row keys of the config routes (routes.json) that the event's label alone starts: the label half of
    assignee_dispatch_domains, for echo_guard's agent handoff. Built-in label rows and config rows that also
    need an assignee are left out. Derived from PROFILES with each row's own matcher, so there is no label list
    to keep in sync."""
    out = set()
    for e in PROFILES:
        factory = e[3] if len(e) > 3 and e[2].from_config else None
        label = (e[1] if factory is _exact_label_signal_predicates else
                 e[1][1] if factory is _assignee_or_label_signal_predicates else None)
        if label and _exact_label_signal_predicates(label)[1](evt):
            out.add(e[2].row_key)
    return out


def _routing_fields(evt):
    """The assignee/label signal available on this event/brief (may be empty for collapsed briefs)."""
    assignees = evt.get("assignees") or []
    if isinstance(assignees, str):
        assignees = [assignees]
    labels = evt.get("labels") or []
    if isinstance(labels, str):
        labels = [labels]
    return list(assignees) + list(labels)


def _label_signal_predicates(label):
    """Matcher FACTORY: given a trigger LABEL, return the (lenient route_pred, strict classify_pred) pair
    with EXACTLY the original ansible-row semantics, generalized so a second (third, ...) profile needs no
    new hand-written predicate function.

    route_pred: LENIENT, used ONLY by Router.route() when unstamped: no signal on `evt` gives True
    (namespace fallback: an unstamped test caller, or a legitimately-collapsed post-ingest brief that
    already lost its signal after ingest correctly classified it); else `label` is the whole name of
    one of the assignees or labels (any letter case) gives True.

    classify_pred: STRICT, used ONLY by Router.classify() at INGEST admission (the allowlist):
    no signal on `evt` gives False (reject, e.g. a bare pre-assign `task.created` webhook,
    fired before the label/assignee is attached, must NOT be admitted); else the same whole-name match.

    Do not conflate the two: using the lenient predicate for ingest admission would wrongly admit a
    no-signal event; using the strict predicate for route() would break the unstamped fallback
    for unstamped/collapsed callers.

    Never part of a name: a `team-wiki` label must not start the `wiki` row, which can write.
    An empty label (a row whose trigger knob is off) matches nothing, not even the no-signal fallback."""
    want = str(label).strip().lower()
    if not want:
        return (lambda evt: False), (lambda evt: False)

    def _match(fields):
        return want in [str(x).strip().lower() for x in fields]

    def route_pred(evt):
        fields = _routing_fields(evt)
        if not fields:
            return True                       # no stamp, no signal: route by namespace (fallback)
        return _match(fields)

    def classify_pred(evt):
        fields = _routing_fields(evt)
        if not fields:
            return False                      # no signal at ingest: do NOT admit
        return _match(fields)

    route_pred.namespace_fallback = True   # no signal = True; Router.route only lets that pick a read row
    return route_pred, classify_pred


def _profiles_to_rows(profiles):
    """Expand a PROFILES-shaped list into Router's `rows` shape (namespace, route_pred, classify_pred,
    Route), generating each row's matcher pair via its predicate FACTORY. An entry is
    (namespace, signal, Route), where factory defaults to `_label_signal_predicates` (so the ansible/wiki rows
    are byte-unchanged), OR (namespace, signal, Route, factory) to override it (the inbox row uses
    `_source_signal_predicates`). This is the seam that lets a new profile drop in as one declarative
    PROFILES entry, label-signalled or source-signalled."""
    rows = []
    for entry in profiles:
        ns, signal, tmpl = entry[0], entry[1], entry[2]
        factory = entry[3] if len(entry) > 3 else _label_signal_predicates
        rows.append((ns, *factory(signal), tmpl))
    return rows


# routes.json: built here, below every matcher factory, because load_config_routes() runs them at import.
SITE_CAPABILITIES = load_site_capabilities()
PROFILES = _with_config_routes(_build_profiles(), load_config_routes())
PROFILES = PROFILES + connection_rows()


class Router:
    def __init__(self, rows=None, stamps=None, live=None):
        # rows: list of (namespace_prefix, route_predicate, classify_predicate, Route). Default = built
        # from PROFILES via _profiles_to_rows(). route_predicate is LENIENT
        # (no signal gives the namespace fallback, used by route() only when unstamped); classify_predicate is
        # STRICT (no signal gives a reject, used by classify() at ingest).
        self.rows = rows if rows is not None else _profiles_to_rows(PROFILES)
        # Shared subject_key to row-domain stamp map, written at ingest (raw event), read by route().
        # None (default) means no stamping (predicate fallback), which keeps direct-on_event callers working.
        self.stamps = stamps
        # key to bool: "is a worker live on this subject right now" (Coalescer.has_live_worker).
        # None (default) means comments are never forwarded (they are dropped).
        self.live = live

    def classify(self, key, evt):
        """Decide the route ROW on the RAW event at INGEST (where the assignee/label signal
        lives), returning the row's domain, or None when nothing matches. app.ingest uses None as the
        allowlist REJECT: only KNOWN rows are admitted; everything else is dropped at ingest.

        Uses each row's STRICT `classify_pred` (from `_label_signal_predicates`, not the lenient
        `route_pred`): a no-signal event (e.g. a bare pre-assign `task.created` webhook) must NOT be
        admitted here, or it spawns a bogus worker ahead of the real assign/label event.

        `task.comment.created` is handled FIRST, before the per-row allowlist even runs, so
        a comment that happens to carry the ansible label/assignee never re-triggers via row signal.
        It is admitted ONLY through comment_forward_admissible() (human doer, no broker-run marker,
        live worker) and then only via the subject's EXISTING stamp; everything else is rejected as before.
        See NON_TRIGGERING_EVENTS above for the incident writeup + gate.

        A subject that is CURRENTLY STAMPED (admitted at least once and not yet
        closed; see app.Broker.ingest / Coalescer's on_close pop) is a KNOWN row by definition. It is
        the SAME notion of "known" that route() already treats as authoritative. Before this fix,
        classify() re-derived the row from the RAW event's OWN signal on every single call, so a legit
        follow-up event for an already-admitted, still-open subject (e.g. an unassign, or any update whose
        delta payload happens to omit assignees/labels) was dropped as "not a known row" even though the
        subject demonstrably already routed (seen live: INGEST REJECT fired after the
        same key had already ROUTED and SPAWNED). Consulting the stamp here, AFTER the NON_TRIGGERING_EVENTS
        and forge gates above, so those gates are untouched, admits exactly that known-subject case
        without widening admission for any event that was never stamped in the first place (a
        bare pre-assign `task.created` still correctly rejects, since no prior admission means no stamp)."""
        # Forge-event allowlist (defense-in-depth). SCOPED to forge sources (github/gitlab):
        # a forge event only triggers on an issue-OPEN event_name by a listed author; any other forge event
        # (comment/edited/closed/labeled, PR events, an unlisted or missing author) is REJECTED first, before
        # the comment-forward branch below and before the source-signalled issue rows can match, so a
        # forge-shaped comment can't forward into a live worker and the broker does not depend on the external
        # tap alone. vikunja/gmail/mr events are NOT in _FORGE_SOURCES and are unaffected.
        if key.startswith("mail:") or evt.get("source") == "mail":
            try:
                if evt.get("source") != "mail" or inbox_accounts.account_kind(evt.get("account")) != "mail":
                    return None
            except inbox_accounts.UnknownInboxAccount:
                return None
            if key != f"mail:{evt['account']}":
                return None
        if key.startswith("mr:note:") or (evt.get("source") == "mr" and evt.get("event_name") == "mr.note"):
            if not mr_note_allowed(evt):
                return None
        src = str(evt.get("source", "")).lower()
        if src in _FORGE_SOURCES \
                and (evt.get("event_name") not in ISSUE_TRIGGERING_EVENTS or not connections.author_allowed(
                    "github" if src == GITHUB_ISSUE_SOURCE.lower() else "gitlab", evt.get("doer"))):
            return None
        added = connections.added(key) or connections.added(src)
        if added is not None and (src != added.name or not key.startswith(added.name + ":")
                                  or not connections.may_start(added, evt)):
            return None
        if evt.get("event_name") in NON_TRIGGERING_EVENTS:
            # comment.created never triggers; it is forward-only into a live worker, via its stamp.
            if not comment_forward_admissible(key, evt, self.live):
                return None
            return self.stamps.get(key) if self.stamps is not None else None
        # A subject already stamped (still open/pending; the stamp is popped at close, see
        # Coalescer's on_close) is admitted via its EXISTING stamp, regardless of whether THIS particular
        # raw event carries fresh assignee/label signal. Scoped tightly: only a key that was ALREADY
        # admitted once (and hasn't closed since) benefits; a brand-new/never-stamped key still needs
        # real signal from the per-row checks below.
        if self.stamps is not None:
            stamp = self.stamps.get(key)
            if stamp is not None:
                return stamp
        return self.signal_row(key, evt)

    def signal_row(self, key, evt):
        """The first row this event's own assignees, labels or source start, whatever the subject is stamped with,
        or None."""
        for ns, _route_pred, classify_pred, tmpl in self.rows:
            if key.startswith(ns) and classify_pred(evt):
                return tmpl.row_key          # equals domain except for rows that share one (infra/general)
        return None

    def left_row(self, key, row_key, ticket):
        """True when a freshly read ticket no longer carries the assignee or label that starts `row_key`.
        The row's own strict matcher decides, so a ticket that would match an earlier row first still counts as
        this row's. False when the tracker could not vouch for the assignees (None: a fallback or cut-off read)
        and for a row no ticket field starts: neither shows that the ticket left."""
        if ticket.assignees is None:
            return False
        evt = {"source": "vikunja", "assignees": ticket.assignees, "labels": ticket.labels}
        preds = [classify_pred for ns, _route_pred, classify_pred, tmpl in self.rows
                 if key.startswith(ns) and tmpl.row_key == row_key and classify_pred is not None]
        return bool(preds) and not any(pred(evt) for pred in preds)

    def route(self, key, evt):
        # If the row was stamped at ingest, it is authoritative (the raw-event signal was captured
        # there, before collapse() dropped it). Otherwise fall back to the per-row LENIENT predicate on
        # `evt` (no signal gives the namespace fallback); this keeps unstamped/direct-on_event test callers and
        # legitimately-collapsed post-ingest briefs routing as before; only classify()/ingest is strict.
        stamp = self.stamps.get(key) if self.stamps is not None else None
        for ns, route_pred, _classify_pred, tmpl in self.rows:
            if not key.startswith(ns):
                continue
            # An unstamped event with no label or assignee at all may only take a label/assignee row's namespace
            # fallback onto a read row: with the site's label rows off (neutral defaults) the first vikunja:task row
            # is the code row, and a blind fallback must not hand out write tools. The TFA launcher row is "read" by
            # default but starts a full agent, so it doesn't count. No read row means NoRoute
            # (dead in practice: ingest always stamps). Source rows match on their source, not a fallback.
            # An issue that waited while the broker was updated still has the stamp of the time before ISSUE_ROW.
            if (stamp is not None and (tmpl.row_key == stamp or tmpl.row_key == ISSUE_ROW and stamp == "code")) or (
                    stamp is None and route_pred(evt) and (not getattr(route_pred, "namespace_fallback", False)
                                                           or _routing_fields(evt)
                                                           or (tmpl.capability == "read" and tmpl.domain != "tfa"))):
                return tmpl.with_model()     # resolve model fresh (mode-aware) at route time
        raise NoRoute(f"no route for key={key} (no PROFILES row matches this namespace/signal)")


class NoRoute(Exception):
    pass

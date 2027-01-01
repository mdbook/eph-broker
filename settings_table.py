"""settings_table.py: the one table of every setting. Type, default, live or after a restart, and where it is changed.

settings_file.py reads the saved settings with it and settings_edit.py checks every change against it, so what is not in
here can't be saved, and what is marked for the host is refused whatever a page sends. Nothing here reads a file or the
environment, so site_env.py can import it before anything else.

A line is `NAME | type | default | live or restart | where`. Lines that start with # are left out.

  type     text, flag, folder (an absolute path), url, regex, object (JSON), list (JSON), names (a JSON list of names),
           labels (a JSON list of names or ids),
           `one of A B` (- is the empty text), `int MIN..MAX` or `num MIN..MAX` (either end may be left out; `num >0` is
           more than 0)
  default  what counts when nobody sets it: `-` is unset, `~ words` describes one that has no plain value
  live     a save or SIGHUP applies it. runtime_settings.py does that for the environment settings
  where    a tab of the Settings page (TABS), `all` for the All settings list, or why it is changed only on the host (HOST)

An upper-case name is an environment variable. The others are parts of the JSON files (constraints.json, windows.json,
routing-overrides.json and so on). <ROW> and <NAME> stand for the name of a row or a module.
"""
import collections, json, math, os, re, urllib.parse

TABS = ("limits", "repos", "any", "work", "links", "pick", "models", "modules", "display", "access")
HOST = {
    "secret": "it belongs to a secret",
    "path": "it is a path on this host",
    "run": "it is a command that the broker runs",
    "net": "it is about ports and processes on this host",
    "guard": "it protects this host from the workers",
    "sign": "it decides who may sign in and do what",
    "auto": "the broker or a program next to it sets it",
}

_TABLE = """
# Process and files
PORT | int 0..65535 | 8787 | restart | net
BIND_HOST | text | 127.0.0.1 | restart | net
CONCURRENCY | int 1..1000 | 5 | live | limits
BROKER_CONFIG_DIR | text | - | restart | path
CONFIG_DIR | text | ~ BROKER_CONFIG_DIR, else config/ next to app.py | restart | path
PROMPTS_DIR | text | ~ prompts/ next to app.py | restart | path
APPROVED_PROMPTS | text | ~ approved-prompts.json next to app.py | restart | path
APPROVED_OWN_PROMPTS | text | ~ approved-own-prompts.json beside APPROVED_PROMPTS | restart | path
BROKER_CONFIG | text | ~ broker.yaml or broker.json in CONFIG_DIR | restart | path
BROKER_SITE_ENV | text | ~ site.conf in CONFIG_DIR | restart | path
BROKER_PROVENANCE_PATH | text | ~ provenance.json in CONFIG_DIR | restart | path
BROKER_PROVENANCE_NEUTRAL | text | - | restart | path
ROUTES_PATH | text | ~ routes.json in CONFIG_DIR | restart | path
ROUTE_WORKDIR_ALLOWLIST | text | - | restart | guard
ROUTING_OVERRIDES_FILE | text | ~ routing-overrides.json in CONFIG_DIR | restart | path
REPO_COMPANIONS_FILE | text | ~ repo-companions.json in CONFIG_DIR | restart | path
EVENTS_LOG | text | ~ eph-broker/events.jsonl in TMPDIR | restart | path
EVENTS_LOG_MAX_BYTES | int 0.. | 52428800 | live | all
COMPLETED_PATH | text | ~ completed.json next to EVENTS_LOG | restart | path
BROKER_STATE_PATH | text | ~ broker-state.sqlite3 beside an explicit COMPLETED_PATH | restart | path
BROKER_DRAIN_ON_NEW_JOURNAL | flag | off | restart | path
BROKER_RESTART_BUTTON | one of auto on off | auto | restart | run
MAX_COMPLETED | int 1.. | 2000 | live | all
PENDING_MAX_AGE | num 0.. | 3600 | restart | path
WORKTREES_ROOT | text | ~ eph-broker-worktrees in TMPDIR | restart | path
WORKER_READ_WRAPPER | text | - | restart | guard
WORKER_ENV_PASSTHROUGH | text | - | live | guard
WORKER_SANDBOX | one of bwrap off | bwrap | live | guard
WORKER_SANDBOX_EXTRA_RO | text | - | restart | guard
WORKER_SANDBOX_HIDE | text | - | restart | guard
WORKER_SANDBOX_SECRET_ROOTS | text | - | restart | guard
EXTRA_SECRET_FILE_GLOBS | list | [] | restart | guard
WORKER_COMMANDS_UNBLOCKED | text | - | restart | guard
WORKER_KEEP_REPO_INSTRUCTIONS | flag | off | restart | all
WORKER_MCP_SSH_CONFIG | text | ~/.ssh/config | restart | guard
WORKER_MCP_SSH_CONTROL_BASE | text | /tmp | restart | guard
WORKER_MCP_SSH_FILES | text | ~ known_hosts, id_ed25519 and id_rsa beside that config | restart | guard
WORKER_MCP_RESOLVER_FILES | text | /etc/resolv.conf:/etc/hosts:/etc/nsswitch.conf | restart | guard
WORKER_MCP_SERVER_PATHS | object | - | restart | guard
SESSION_ARCHIVE_DIR | text | - | restart | path
TURN_CAPTURE_DIR | text | ~ turn-captures/ next to EVENTS_LOG | restart | path
TURN_CAPTURE_KEEP | int 1.. | 200 | live | all
TURN_CAPTURE_MAX_AGE_S | num >0 | 604800 | live | all
TURN_CAPTURE_MAX_CHARS | int 1.. | 65536 | live | all
GIT_CONFIG_GLOBAL | text | ~ Git's default | restart | path

# Batching and limits
WORKER_AUTO_SALVAGE_ON_WALL_CLOCK | flag | off | live | limits
WORKER_AUTO_CONTINUE_ON_WALL_CLOCK | flag | off | live | limits
WORKER_SALVAGE_EXCLUDE_GLOBS | text | scratch/**,*/scratch/**,.scratch/**,*/.scratch/**,tmp/**,*/tmp/**,.env,*/.env,.env.*,*/.env.*,.*-env,*/.*-env | restart | all
WIP_INCLUDE_UNTRACKED | flag | on | restart | all
WIP_UNTRACKED_MAX_BYTES | int 0.. | 1048576 | restart | all
INITIAL_DEFAULT | num 0.. | 3 | live | all
RECEIVE_DEFAULT | num 0.. | 45 | live | all
INITIAL_WINDOWS | object | {} | live | all
RECEIVE_WINDOWS | object | {} | live | all
TICK | num >0..60 | 1 | live | all
ROW_CONCURRENCY | text | - | live | work
DISPATCH_PRIORITY | one of reviews-first fifo | reviews-first | live | limits
DISPATCH_METADATA_WAIT | num 0.. | 5 | live | all
MAX_SPAWNS_PER_HOUR | int 1.. | 60 | live | all
WORKER_TRY_LIMIT | int 0.. | 2 | live | limits
API_OVERLOAD_RETRY_DELAYS_S | text | 120,300,600 | live | limits
HARDKILL_REPROMPT_CAP_S | num >0 | 60 | live | all
WORKER_SILENT_START_S | num 0.. | 300 | live | all
LOCAL_WALL_CLOCK_MULT | num >0 | 4 | live | all

# Tracker tickets
BROKER_MCP_SH | text | - | restart | run
MAX_TICKET_TEXT | int 1.. | 20000 | restart | all
VIKUNJA_URL | url | - | restart | links
VIKUNJA_TOKEN | text | - | restart | secret
TICKET_URL_TEMPLATE | text | - | live | links
DASH_INSTANCE_NAME | text | - | live | display
PARKED_LABEL_ID | int 1.. | - | restart | all
MR_ROUTINE_OPS_DM | flag | off | live | links
COMMENT_RESPAWN_ENABLED | flag | on | live | all
RERUN_CALLER | text | operator | restart | all
MODEL_LABEL_TRUSTED_CREATORS | text | - | live | all
MODEL_LABEL_ALIASES | text | - | restart | models
MODEL_BARE_LABELS | text | - | restart | all
MENTION_HANDOFF_ENABLED | flag | off | live | all
MENTION_HANDOFF_USER | text | ~ DEV_ASSIGNEE | restart | all
MENTION_HANDOFF_UID, DEV_VIKUNJA_UID | int 1.. | - | restart | all
MENTION_HANDOFF_PROJECTS | text | - | live | all
MENTION_HANDOFF_DEDUP_S | num 0.. | 300 | live | all

# Webhooks and secrets
BROKER_HMAC_MODE | one of off log enforce | enforce | live | guard
HMAC_SECRET_ENV | text | BROKER_HMAC_SECRET | restart | secret
BROKER_MAX_BODY | int 1024..268435456 | 1048576 | live | all
GITLAB_WEBHOOK_TOKEN_ENV | text | GITLAB_WEBHOOK_TOKEN | restart | secret
GITHUB_WEBHOOK_SECRET_ENV | text | GITHUB_WEBHOOK_SECRET | restart | secret
GITHUB_TOKEN_ENV | text | GITHUB_TOKEN | restart | secret
GITHUB_BOT_LOGIN | text | - | restart | links
RERUN_TOKEN_ENV | text | BROKER_RERUN_TOKEN | restart | secret
GITLAB_MR_TOKEN_ENV | text | GITLAB_MR_TOKEN | restart | secret
GITLAB_ISSUE_TOKEN_ENV | text | GITLAB_ISSUE_TOKEN | restart | secret
GITLAB_MERGE_TOKEN_ENV | text | GITLAB_MERGE_TOKEN | restart | secret
GITLAB_PUSH_TOKEN_ENV | text | GITLAB_PUSH_TOKEN | restart | secret
CATALOG_REFRESH_TOKEN_ENV | text | BROKER_CATALOG_REFRESH_TOKEN | restart | secret
BROKER_OIDC_CLIENT_SECRET_ENV | text | BROKER_OIDC_CLIENT_SECRET | restart | secret
BROKER_READ_TOKENS | text | - | restart | secret
EVENTS_WEBHOOK_SECRET_ENV | text | EVENTS_WEBHOOK_SECRET | restart | secret
NOTIFY_WEBHOOK_SECRET_ENV | text | NOTIFY_WEBHOOK_SECRET | restart | secret
NOTIFY_SMTP_PASSWORD_ENV | text | NOTIFY_SMTP_PASSWORD | restart | secret

# GitLab and pushes
GITLAB_WEB_URL | url | - | restart | links
GITLAB_API | url | ~ GITLAB_WEB_URL and /api/v4 | restart | all
GITLAB_MR_TIMEOUT | num >0 | 15 | live | all
BROKER_PUSH_HOSTS | text | - | live | links
REPO_CRED_FILE | text | ~/.git-credentials | restart | path
<ROW>_GIT_NAME | text | ~ eph- and the name of the row | restart | work
<ROW>_GIT_EMAIL | text | ~ the commit name at noreply.invalid | restart | work
<ROW>_GIT_IDENTITY_ENABLED | flag | on | restart | all
CODE_GIT_NAME | text | eph-code | restart | work
CODE_GIT_EMAIL | text | eph-code@noreply.invalid | restart | work
CODE_GIT_IDENTITY_ENABLED | flag | on | restart | all

# Issue intake
ISSUE_REPO_MAP | text | - | live | repos
ISSUE_AUTHOR_ALLOWLIST | text | - | live | links
ISSUE_TRIGGERING_EVENTS | text | issues.opened,issue.opened,issue.open | live | all
GITLAB_ISSUE_SOURCE | text | gitlab | restart | all
GITHUB_ISSUE_SOURCE | text | github | restart | all
ISSUE_CODE_TEST_RUNNER | text | - | live | all
ISSUE_CODE_MR_TARGET_REF | text | main | restart | all
ISSUE_CODE_BRANCH_PREFIX | text | eph/issue | restart | all
ISSUE_CODE_WORKTREE_BASE | text | ~/.cache/ew/i | restart | path
ISSUE_CODE_BACKEND | text | - | live | work
ISSUE_CODE_ZBUS_ENV | text | - | restart | path

# Code worker
CODE_ROW_LABEL | text | eph:code-change | restart | work
DEV_ASSIGNEE | text | eph-code | restart | work
CODE_REPO_ALLOWLIST | text | - | live | repos
CODE_REPO_RUNNER_SEEDS | text | - | restart | repos
CONTINUE_MR_PREFIXES | text | eph/ | live | all
TURN_CAP_PUBLISH_CLEAN_COMMIT | flag | on | live | all
WORKER_SAVE_COMMITS_ON_FAILURE | flag | on | live | limits
CODE_REPO_RUNNERS | text | - | live | repos
CODE_TEST_RUNNER | text | pytest | live | all
EPH_GATE_TEST_ENV_ALLOW | text | - | live | guard
EPH_GATE_TEST_COMMANDS | object | {} | live | guard
EPH_GATE_GIT_HISTORY_FORMS | list | ["git diff", "git log", "git show"] | restart | guard
GIT_EXTERNAL_DIFF | text | - | restart | auto
CODE_TEST_DEPS_CONFIG | text | - | restart | path
CODE_MR_TARGET_REF | text | main | restart | all
CODE_BRANCH_PREFIX | text | eph/code-change | restart | all
CODE_WORKTREE_BASE | text | ~/.cache/ew/c | restart | path
WORKER_ANSIBLE_TEMP_PREFIX | text | ansible- | restart | all
CODE_AGENT | text | code-worker | restart | all
CODE_CHANGE_BACKEND | text | - | live | work
CODE_NONCLAUDE_OK | flag | off | live | models
MODEL_SECRETS | text | - | restart | guard
CODE_BROWSER_MCP_CONFIG | text | - | restart | path
CODE_JUDGED_BASH_ENABLED | flag | off | live | guard
CODE_PORTCULLIS_HOOK, CODE_PORTCULLIS_GATE_DIR, CODE_PORTCULLIS_ADDRESS | text | - | restart | guard
CODE_PORTCULLIS_BIN | text | /opt/portcullis/venv/bin/portcullis | restart | guard
CODE_FLOOR_JUDGED, CODE_FLOOR_RUN_ONLY | text | - | restart | guard
CODE_ZBUS_ENV | text | - | restart | path
CODE_UI_ROW_LABEL | text | eph:code-ui | restart | work
CODE_UI_TEST_RUNNER | text | pytest | live | all
CODE_UI_ZBUS_ENV | text | - | restart | path
CODE_UI_BACKEND | text | - | live | work
CODE_UI_PIN | flag | off | live | work
CODE_UI_BRANCH_PREFIX | text | eph/code-change | restart | all
CODE_UI_MR_TARGET_REF | text | main | restart | all
CODE_UI_WORKTREE_BASE | text | ~/.cache/ew/c | restart | path

# General worker
FLEET_ASSIGNEE | text | eph | restart | work
GENERAL_ROW_LABEL | text | eph:general | restart | work
GENERAL_REPO_ALLOWLIST | text | - | live | repos
GENERAL_REPO, GENERAL_REPO_PATH | folder | - | restart | any
GENERAL_MCP_CONFIG | text | ~/.config/eph-broker/general-mcp.json | restart | path
GENERAL_SETTING_SOURCES | text | user | live | guard
GENERAL_MR_TARGET_REF | text | main | restart | all
GENERAL_BRANCH_PREFIX | text | eph/general | restart | all
GENERAL_WORKTREE_BASE | text | ~/.cache/eph-general-worktrees | restart | path
GENERAL_AGENT | text | general-worker | restart | all
GENERAL_BACKEND | text | - | live | work
GENERAL_ZBUS_ENV | text | - | restart | path

# Merge requests
MR_NOTE_AUTHOR_ALLOWLIST | text | - | live | work
MR_ITERATION_MAX | int 0.. | 3 | live | work
CD_WORKER_BRANCH_PREFIX | text | eph/ | live | all
MR_REVIEW_ROW_SOURCE | text | mr | restart | work
MR_REVIEW_REPO | folder | - | restart | all
MR_REVIEW_WORKTREE_BASE | text | ~/.cache/eph-mr-worktrees | restart | path
MR_REVIEW_AGENT | text | mr-reviewer | restart | all
MR_REVIEWER_MODEL, MR_REVIEWER_BACKEND | text | - | live | auto
MR_REVIEW_ADAPTER | text | cc | live | auto
MR_REVIEW_QUICK_MODEL | text | haiku | live | work
MR_REVIEW_QUICK_MODEL_CODEX | text | - | live | auto
MR_REVIEW_STANDARD_MODEL | text | - | live | work
MR_REVIEW_FULL_MODEL | text | opus | live | work
MR_REVIEW_QUICK_PATHS | text | ~ readme, license, changelog and docs files | live | all
MR_REVIEW_QUICK_EXCLUDE_PATHS | text | ~ a built-in list, yours is added to it | live | all
MR_REVIEW_QUICK_MAX_DIFF_LINES | int 1.. | 20 | live | work
MR_REVIEW_FULL_PATHS | text | ~ a built-in list, yours is added to it | live | work
MR_REVIEW_FULL_PATHS_REPLACE | flag | off | restart | all
MR_PREREQ_OWNERS | text | - | restart | all
MR_PREREQ_DEFAULT_OWNER | text | the gate-holder | restart | all
MR_REVIEW_FULL_DIFF_LINES | int 1.. | 400 | live | work
MR_REVIEW_SKIP_PATHS | text | ~ a built-in list, yours is added to it | live | work

# Models and backends
FLEET_MODEL_SH | text | - | restart | run
NATIVE_FALLBACK_MODEL | text | claude-sonnet-5 | live | pick
SPAWN_MODELS_JSON | text | - | restart | path
VLLM_CC_ENV | text | - | restart | path
CC_PRELOAD_MCP_TOOLS_NONANTHROPIC | flag | on | restart | all
USAGE_CAP_FALLBACK_ENABLED | flag | off | live | pick
USAGE_CAP_FALLBACK_CHAIN | text | - | live | pick
USAGE_CAP_RETRY_DELAYS_S | text | 300,900,1800,3600 | live | all
FLEET_USAGE_FILE | text | - | restart | path
USAGE_CAP_FIVE_HOUR_THRESHOLD, USAGE_CAP_SEVEN_DAY_THRESHOLD | num 0..100 | 100 | live | pick
CODEX_USAGE_CAP_FIVE_HOUR_THRESHOLD, CODEX_USAGE_CAP_SEVEN_DAY_THRESHOLD | num 0..100 | 100 | live | pick

# Harnesses
HERMES_BIN | text | ~/.local/share/eph-hermes/venv/bin/hermes | restart | run
HERMES_HOME_ROOT | text | ~/.cache/eph-hermes-homes | restart | path
EPH_GATE_NONSECRET_PATHS | object | {} | live | guard
CD_ACCEPT_HERMES | flag | on | live | all
CD_REVIEW_HARNESSES | text | cc,hermes,codex | live | all
EXEC_GATE | text | deny | restart | guard
EXEC_GATE_COMMAND, EXEC_GATE_PREPARE_COMMAND, EXEC_GATE_PREPARE_ENV, EXEC_GATE_CLEANUP_COMMAND | text | - | restart | guard
EXEC_GATE_PORTCULLIS_WRAPPER, EXEC_GATE_PORTCULLIS_HOOK, EXEC_GATE_PORTCULLIS_PYTHON | text | - | restart | guard
EXEC_GATE_PORTCULLIS_DIR, EXEC_GATE_PORTCULLIS03_ADDRESS | text | - | restart | guard
EXEC_GATE_PORTCULLIS_PROJECT_DIR | text | ~ EXEC_GATE_PORTCULLIS_DIR | restart | guard
EXEC_GATE_PORTCULLIS03_BIN | text | /opt/portcullis/venv/bin/portcullis | restart | guard
EXEC_GATE_TIMEOUT | num >0 | 5.0 | restart | guard
EXEC_GATE_INHERIT_ENV | text | TMPDIR,LANG,TZ | restart | guard
EXEC_GATE_PROTECTED_TERMS | text | - | restart | guard
CODE_CHANGE_ADAPTER, ISSUE_CODE_ADAPTER, GENERAL_ADAPTER | text | cc | live | models
CODE_CHANGE_PIN, ISSUE_CODE_PIN, GENERAL_PIN, MR_REVIEWER_PIN, TFA_PIN | flag | off | live | work
CODEX_AUTH_FILE | text | - | restart | path
CODEX_BACKEND | text | - | live | all
CODEX_BIN | text | codex | restart | run
CODEX_ALLOW_PRERELEASE | flag | off | live | all
CODEX_HOME_ROOT | text | ~/.cache/eph-codex-homes | restart | path
CODEX_REASONING_SUMMARY | one of - auto concise detailed none | - | live | all
CODEX_SANDBOX_NETWORK | flag | off | live | guard

# Notifications
NOTIFY_BACKEND | one of log zbus webhook email | log | live | links
NOTIFY_WHAT | text | - | live | links
OPS_HANDLE | text | - | restart | links
OPERATOR_DM_HANDLE | text | - | restart | all
AGENT_DM_RECIPIENTS | text | *-bot@* | live | all
AGENT_DM_DENY | text | *-driver-bot@* | live | all
NOTIFY_WEBHOOK_URL | url | - | restart | links
NOTIFY_SMTP_HOST | text | - | restart | links
NOTIFY_SMTP_PORT | int 1..65535 | 587 | restart | links
NOTIFY_SMTP_USER | text | - | restart | links
NOTIFY_SMTP_STARTTLS | flag | on | live | links
NOTIFY_EMAIL_FROM | text | - | restart | links
NOTIFY_ZBUS | text | - | restart | run
NOTIFY_ZBUS_ENV | text | - | restart | path
CD_ANSIBLE_HANDLE, INFRA_MR_NOTIFY_HANDLE | text | - | restart | all
MR_REVIEWER_OF_RECORD | text | the reviewer of record | live | all
EVENTS_WEBHOOK_URL | url | - | restart | links
EVENTS_WEBHOOK_KINDS | text | - | live | links

# Merging and deploys
CD_ENABLED | flag | off | live | repos
CD_REPO_ALLOWLIST | text | - | live | repos
CD_MR_AUTHOR | text | - | restart | links
AUTO_MERGE_REPOS | text | - | live | repos
AUTO_MERGE_POLLS | int 1.. | 12 | live | all
AUTO_MERGE_POLL_S | num >0 | 10 | live | all
CD_RETRY_MAX | int 1.. | 2000 | live | all
CD_RETRY_PENDING_TTL_S | num >0 | 1800 | live | all

# Sign-in and access
BROKER_AUTH_MODE | one of headers oidc | headers | restart | sign
BROKER_OIDC_ISSUER, BROKER_OIDC_CLIENT_ID, BROKER_OIDC_PUBLIC_URL | text | - | restart | sign
BROKER_OIDC_SCOPES | text | openid profile | restart | sign
BROKER_OIDC_USER_CLAIM | text | preferred_username | restart | sign
BROKER_OIDC_GROUPS_CLAIM | text | groups | restart | sign
BROKER_OIDC_SESSION_MAX_AGE_S | num >0 | 43200 | restart | sign
BROKER_OIDC_SESSIONS_PATH | text | ~ oidc-sessions.json next to the journal | restart | path
BROKER_ACCESS_FILE | text | ~ access.json in CONFIG_DIR | restart | sign
BROKER_ACCESS_ADMIN | text | - | restart | sign
BROKER_ACCESS_TOKENS | text | - | restart | secret
BROKER_PANE_PASS_KEY_ENV | text | - | restart | secret

# Live transcripts and the dashboard
BROKER_STREAM_ENABLED | flag | off | live | all
CC_SHOW_THINKING_SUMMARIES | flag | off | live | display
BROKER_STREAM_GROUP | text | - | restart | access
BROKER_STREAM_USER_HEADER, BROKER_STREAM_GROUPS_HEADER | text | - | restart | sign
BROKER_STREAM_GROUPS_SEP | text | ~ a vertical bar | restart | sign
BROKER_STREAM_MAX_S | num >0 | 600 | live | all
BROKER_STREAM_MAX | int 1.. | ~ CONCURRENCY | live | all
BROKER_STREAM_HISTORY | text | ~ stream-history.jsonl next to EVENTS_LOG | restart | path
BROKER_ACTIONS_ENABLED | flag | off | live | all
BROKER_ACTIONS_GROUP | text | - | restart | access
BROKER_ACTIONS_PROXY_SECRET_ENV | text | BROKER_ACTIONS_PROXY_SECRET | restart | secret
BROKER_ACTIONS_PROXY_HEADER | text | X-Broker-Proxy-Secret | restart | sign
BROKER_ACTIONS_AUDIT_HANDLE | text | - | restart | all
BROKER_STEER_MID_TURN | flag | on | live | all
BROKER_STEER_ROOT | text | ~ steer/ next to EVENTS_LOG | restart | path
FLEET_STATUS_PATH, FLEET_MD_PATH, SUPERVISOR_STATUS_PATH | text | - | restart | path
FLEET_STATUS_GEN | text | - | restart | run
FLEET_CONTAINER_SOURCE | text | - | restart | path
FLEET_CONTROL_PLANES | list | - | restart | all
BROKER_MODULES | text | - | restart | modules
XDG_STATE_HOME | text | ~/.local/state | restart | path
BROKER_MODULE_<NAME>_CMD, BROKER_MODULE_<NAME>_UPSTREAM | text | - | restart | run
BROKER_MODULE_<NAME>_SOCKET | text | ~ modules/<name>.sock in the state folder | restart | net
BROKER_MODULE_<NAME>_MAX_STREAMS | int 1.. | 8 | restart | modules
BROKER_MODULE_<NAME>_ENV | text | - | restart | path
BROKER_MODULE_<NAME>_LABEL | text | ~ the name of the module | restart | modules
BROKER_MODULE_<NAME>_GROUP | text | - | restart | access
BROKER_MODULE_<NAME>_VERSION_FILE, BROKER_MODULE_<NAME>_DISABLED_FILE | text | - | restart | path
AGENTDIR_AGENT_BIND | text | 127.0.0.1:8790 | restart | net
AGENTDIR_TAIL_LINES | int 1.. | 2000 | restart | all
AGENTDIR_MESSAGE_MAX_AGE_S | num >0 | 3600 | restart | all
AGENTDIR_QUICK_REPLIES | list | ~ three built-in replies | restart | display
AGENTDIR_ANSWER_USERS | text | - | restart | access
AGENTDIR_CONTEXT_WINDOWS | text | - | restart | all
AGENTDIR_WAKE_CHANNELS | object | {} | restart | all
AGENTDIR_WAKE_ZBUS | text | - | restart | run
AGENTDIR_WAKE_ZBUS_ENV | text | - | restart | path
AGENTDIR_DM_CHANNELS | object | {} | restart | all
AGENTDIR_DM_PREFIX | text | From {doer} via broker view: | restart | all
AGENTDIR_PANE_HOSTS | list | [] | restart | all
AGENTDIR_AGENT_MAX_CONNECTIONS | int 1.. | 64 | restart | all

# Other built-in rows
ANSIBLE_BACKEND | text | - | restart | all
ANSIBLE_PIN | flag | off | restart | all
ANSIBLE_REPO | folder | - | restart | all
INFRA_REPO_MAP | text | - | restart | all
INFRA_GENERAL_NETWORK_PROBES, INFRA_GENERAL_CURL_PROBE_OPTIONS | text | ~ a built-in list | restart | guard
EPH_WRITE_GRANTS_ENABLED | flag | off | live | guard
EPH_WRITE_GRANT_DIR | text | ~/.local/state/eph-broker/write-grants | restart | guard
EPH_WRITE_GRANT_TTL_S | int 1.. | 3600 | live | guard
EPH_WRITE_GRANT_CODEX_ENABLED | flag | off | live | guard
EPH_WRITE_RELAY_HIDE | text | ~ WORKER_SANDBOX_HIDE | restart | guard
EPH_WRITE_RELAY_SECRET_ROOTS | text | ~ WORKER_SANDBOX_SECRET_ROOTS | restart | guard
EPH_WRITE_RELAY_SSH_CONFIG | text | ~ WORKER_MCP_SSH_CONFIG | restart | guard
EPH_WRITE_RELAY_SSH_FILES | text | ~ WORKER_MCP_SSH_FILES | restart | guard
EPH_WRITE_RELAY_VISIBLE, EPH_WRITE_DOCKER_SYNC_WRAPPER, EPH_WRITE_DOCKER_SYNC_REPO | text | - | restart | guard
EPH_WRITE_DOCKER_SYNC_CLONE_ROOT | text | ~/.cache/ew/s | restart | guard
EPH_WRITE_GRANT_CODEX_FALLBACK | object | - | live | guard
EPH_WRITE_GRANT_FILE, EPH_WRITE_GRANT_NONCE | text | - | restart | auto
EPH_WRITE_BUNDLES | text | - | restart | guard
EPH_WRITE_WRAPPERS | text | mcp-rw.sh | restart | guard
EPH_WRITE_WRAPPER_USAGE | object | - | restart | guard
EPH_WRITE_AUDIT_TAGS | text | mcp-rw | restart | guard
INBOX_PUSH_ENABLED | flag | off | live | all
INBOX_MCP_CONFIG_DIR | text | ~/.config/eph-broker/inbox-mcp | restart | path
BROKER_INBOX_ACCOUNTS | text | ~ inbox-accounts.json in CONFIG_DIR | restart | path
BROKER_MAIL_ACCOUNT, BROKER_MAIL_TOOL, BROKER_MAIL_ARCHIVE | text | - | restart | auto
FLEET_ASSIGNEE_ALT | text | - | restart | all
SPAWN_SH | text | - | restart | run
TFA_BACKEND | text | - | live | all
TFA_CWD_BASE | text | ~/.cache/eph-tfa | restart | path
TFA_DEDUP_S | int 0.. | 300 | live | all
LAUNCHER_BACKEND | one of script fleet | script | restart | all
LAUNCHER_FLEET_HOST | text | - | restart | all
LAUNCHER_FLEET_HARNESS | text | claude-code | restart | all
LAUNCHER_PROMPT_FILE | text | - | restart | path
LAUNCHER_LEASE_PATTERN | regex | - | restart | all
EPH_WIKI_SKILLS_ENABLED | flag | off | live | all
EPH_WIKI_SKILLS_DIR | text | ~/.eph-broker/wiki-skills | restart | path


# Chat wake
ZULIP_WAKE_ENABLED, ZULIP_AUTOREPLY_ENABLED | flag | off | live | all
ZULIP_WAKE_SENDERS, ZULIP_WAKE_BOT_SENDERS, ZULIP_AUTOREPLY_EXCLUDE | text | - | live | all
ZULIP_AUTOREPLY_TEXT | text | ~ a neutral line | live | all
ZULIP_AUTOREPLY_WINDOW_S | num 0.. | 86400 | live | all
ZULIP_REGISTRY_PATH | text | - | restart | path
ZULIP_MCP_SCRIPT | text | - | restart | run
ZULIP_UV_BIN | text | ~ uv on PATH | restart | run
ZULIP_STATE_DIR | text | ~ next to COMPLETED_PATH | restart | path
ZULIP_LIVE_REGISTRY_PATH | text | ~ FLEETCTL_REGISTRY_PATH | restart | path
ZULIP_WAKE_POLL | num >0 | 2 | live | all
ZULIP_AUTOREPLY_POLL | num >0 | 10 | live | all
ZULIP_RECONCILE_S | num 0.. | 60 | live | all
ZULIP_MAX_AGE_S | num 0.. | 300 | live | all
ZULIP_HISTORY_TIMEOUT_S | num 0.. | 3 | live | all
ZULIP_REGISTRY_TTL_S | num 0.. | 300 | live | all
ZULIP_BOT_CACHE_TTL_S | num 0.. | 3600 | live | all
DM_HISTORY_MAX_CHARS | int 1.. | 4000 | live | all
ZULIP_THREAD_ROOT | text | ~/.cache/eph-thread-files | restart | path

# Repo inference
REPO_INFER_ENABLED | flag | off | live | any
GENERAL_REPO_INFER_ENABLED | flag | on | restart | all
REPO_INFER_SHADOW, REPO_INFER_COMMENT_RERUN_ENABLED | flag | off | live | all
REPO_INFER_RERUN_USERS | text | - | live | all
REPO_CATALOG_NS | text | - | restart | links
REPO_TIER_B, REPO_DENY | text | - | live | any
REPO_LOCAL_ROOTS, REPO_LOCAL_DIRS | text | - | restart | path
REPO_LOCAL_MAP | text | - | restart | all
REPO_CLONE_ROOT | text | ~/.cache/eph-repo-cache | restart | path
REPO_CATALOG_CACHE | text | ~/.cache/eph-broker/repo-catalog.json | restart | path
REPO_CATALOG_TTL_S | num 0.. | 3600 | live | all
REPO_CATALOG_HTTP_TIMEOUT | num >0 | 15 | live | all
REPO_ALIASES_FILE | text | ~ repo-aliases.json in CONFIG_DIR | restart | path
REPO_SUBPROJECT_REPOS | text | - | live | all
REPO_SUBPROJECT_STOPWORDS | text | scripts,caddy,jenkins,docker,build,wiki,ops,fleet,agents,config,configs,data,backup,backups,test,tests,docs,web,www,app,api,lib,tmp,old,archive,shared,common,nginx,traefik,postgres,redis,mysql,monitoring,logs,src,tools,cron,gitlab,proxy,dns,mail | live | all
REPO_WEAK_NAMES | text | docker,build,scripts,agents,wiki,ops,fleet | live | all
REPO_INFER_SHORTLIST_K | int 1.. | 8 | live | all
REPO_PUSH_BROAD_CRED_ENABLED | flag | off | live | guard
LAYA_PICK_SOCK | text | ~/.eph-broker/laya-pick.sock | restart | net
LAYA_MODEL | text | convaiinnovations/laya | restart | auto
LAYA_PYTHONPATH | text | - | restart | auto
REPO_INFER_LAYA_TOP | num 0..1 | 0.6 | live | all
REPO_INFER_LAYA_MARGIN | num 0..1 | 0.3 | live | all
REPO_INFER_LAYA_TIMEOUT | num >0 | 20 | live | all
REPO_INFER_LAYA_TEXT_CHARS | int 1.. | 1000 | live | all
REPO_INFER_4B_URL | url | - | restart | all
REPO_INFER_4B_MODEL | text | qwen3-4b-classifier | live | all
REPO_INFER_4B_TIMEOUT | num >0 | 45 | live | all
REPO_INFER_4B_MAX_TOKENS | int 1.. | 600 | live | all
REPO_INFER_4B_TEXT_CHARS | int 1.. | 2000 | live | all
REPO_INFER_SHADOW_LOG | text | ~/.cache/eph-broker/repo-infer-shadow.jsonl | restart | path

# Fleet control plane
FLEETCTL_BUS | one of - zulip | - | restart | all
FLEETCTL_BUS_DOMAIN | text | - | restart | all
FLEETCTL_BUS_ADDRESS_PATTERN | text | {name}-bot@ | restart | all
FLEETCTL_BUS_BOT_ENV | text | - | restart | path
FLEETCTL_BUS_MAX_AGE_S | num >0 | 300 | restart | all
BROKER_HOST | text | - | restart | net
FLEETCTL_REGISTRY_PATH, FLEETCTL_SESSIONS_DIR, FLEETCTL_LAUNCH_PATH | text | - | restart | path
FLEETCTL_REQUIRE_GATE | flag | off | restart | guard
FLEETCTL_ROLE | one of embedded separate | embedded | restart | net
FLEETCTL_STATE_DIR | text | ~/.local/state/fleetctl | restart | path
FLEETCTL_BIND_HOST | text | 127.0.0.1 | restart | net
FLEETCTL_PORT | int 0..65535 | 8788 | restart | net
FLEETCTL_API_KEY_ENV | text | - | restart | secret
FLEETCTL_API_ACTIONS | text | - | restart | guard
FLEETCTL_API_ALLOW_HTTP | flag | off | restart | guard
FLEETCTL_SESSION_RUNTIME | text | tmux | restart | net
FLEETCTL_TMUX_SOCKET | text | - | restart | net
FLEETCTL_TMUX_TIMEOUT_S | num >0 | 5 | restart | all
FLEETCTL_SCOPE_CMD | text | ~ systemd-run in a user scope, with the slice | restart | run
FLEETCTL_SUPERVISE, FLEETCTL_SUPERVISE_STALL_RESTART, FLEETCTL_SUPERVISE_REAP_DEAD | flag | off | restart | all
FLEETCTL_SUPERVISE_PERIOD_S, FLEETCTL_SUPERVISE_BACKOFF_S | num >0 | 30 | restart | all
FLEETCTL_SUPERVISE_BACKOFF_MAX_S | num >0 | 900 | restart | all
FLEETCTL_SUPERVISE_ESCALATE_AFTER | int 1.. | 3 | restart | all
FLEETCTL_SUPERVISE_ESCALATE_TO | text | - | restart | all
FLEETCTL_SUPERVISE_DIALOG_PAGE_S | num 0.. | 180 | restart | all
FLEETCTL_SUPERVISE_STALL_S, FLEETCTL_SUPERVISE_AUTOMODE_S, FLEETCTL_SUPERVISE_READY_S | num 0.. | 0 | restart | all
FLEETCTL_RESPAWN | flag | off | restart | all
FLEETCTL_RESTART_INTERVAL_S | num 0.. | 1800 | restart | all
FLEETCTL_RESTART_MAX_PER_HOUR | int 1.. | 3 | restart | all
FLEETCTL_RESTART_WAIT_S | num 0.. | 300 | restart | all
FLEETCTL_REPORT_DIR, FLEETCTL_SUPERVISE_STATUS_PATH | text | - | restart | path
FLEETCTL_WATCHDOG | flag | off | restart | all
FLEETCTL_PANE_CLASSIFIER | one of claude-code | claude-code | restart | all
FLEETCTL_IDLE_WAIT_S | num 0.. | 30 | restart | all
FLEETCTL_CLEAR, FLEETCTL_COMPACT, FLEETCTL_CONTEXT | flag | off | restart | all
FLEETCTL_CLEAR_COOLDOWN_S | num 0.. | 600 | restart | all
FLEETCTL_CLEAR_CONFIRM_S | num >0 | 30 | restart | all
FLEETCTL_CLEAR_SUBMIT_S | num >0 | 10 | restart | all
FLEETCTL_CLEAR_NUDGE | text | Your context was cleared. Run your startup steps, then carry on with your work. | restart | all
FLEETCTL_CLEAR_PAGE_TO, FLEETCTL_CLEAR_MARKER_TO | text | - | restart | all
FLEETCTL_CLEAR_MARKER_TEXT | text | {name} is clearing its context (clear-request) | restart | all
FLEETCTL_COMPACT_WAIT_S | num >0 | 600 | restart | all
FLEETCTL_CONTEXT_FLOORS_PATH | text | ~ context-floors.conf in the config directory | restart | path
FLEETCTL_CONTEXT_PERIOD_S | num >0 | 60 | restart | all
FLEETCTL_CONTEXT_IDLE_S | num 0.. | 600 | restart | all
FLEETCTL_CONTEXT_UNTRACKED_S, FLEETCTL_CONTEXT_RETRY_S, FLEETCTL_CONTEXT_CHURN_S | num 0.. | 0 | restart | all
FLEETCTL_CONTEXT_URGENT_TOKENS, FLEETCTL_CONTEXT_RENUDGE_TOKENS | int 0.. | 0 | restart | all
FLEETCTL_CONTEXT_IGNORE_FILES | text | - | restart | all
FLEETCTL_CONTEXT_INFLIGHT, FLEETCTL_CONTEXT_DRY_RUN | flag | off | restart | all
FLEETCTL_CONTEXT_NUDGE | text | Your context is at {tokens} tokens, past your ceiling of {ceiling}. Reach a clean stopping point, save your state, then send clear-request. | restart | all
FLEETCTL_CONTEXT_PANE_REGEX | regex | ~ the claude-hud status line | restart | all
FLEETCTL_LEASE_POOL_PATH, FLEETCTL_LEASE_STATE_DIR | text | - | restart | path
FLEETCTL_LEASE_TTL_S | num >0 | 3600 | restart | all
FLEETCTL_LEASED_PATH | text | - | restart | path
FLEETCTL_LEASED_NAMES | text | * | restart | guard
FLEETCTL_LEASED_TMUX_SOCKET | text | ~ FLEETCTL_TMUX_SOCKET | restart | net
FLEETCTL_LEASED_TMUX_CMD, FLEETCTL_LEASED_TREE_CMD, FLEETCTL_LEASED_INFLIGHT_CMD | text | - | restart | run
FLEETCTL_LEASED_NUDGE | text | Your context was cleared. Read the brief in your working folder again, then carry on with your work. | restart | all
FLEETCTL_LEASED_FLOOR | int 0.. | 100000 | restart | all
FLEETCTL_LEASED_CEILING | int 0.. | 150000 | restart | all
FLEETCTL_LEASED_IDLE_S | num 0.. | 600 | restart | all
FLEETCTL_USAGE_MIN_PCT | num 0.. | 98 | restart | all
FLEETCTL_USAGE_LEAN_PCT | num 0.. | 90 | restart | all
FLEETCTL_USAGE_LEAN_PROJECTED_PCT | num 0.. | 110 | restart | all
FLEETCTL_USAGE_MAX_AGE_S | num >0 | 3600 | restart | all
FLEETCTL_USAGE_LOOSEN_AFTER_S | num 0.. | 1800 | restart | all
FLEETCTL_USAGE_LOOSEN_MARGIN_PCT | num 0.. | 5 | restart | all
FLEETCTL_USAGE_FILES | text | - | restart | path
FLEETCTL_RATCHET | one of off log on | off | restart | all
FLEETCTL_RATCHET_PERIOD_S | num >0 | 300 | restart | all
FLEETCTL_RATCHET_PAGE_TO | text | - | restart | all
FLEETCTL_METRICS | one of - off carbon | - | restart | all
FLEETCTL_METRICS_HOST | text | - | restart | all
FLEETCTL_METRICS_PORT | int 1..65535 | 2003 | restart | all
FLEETCTL_METRICS_PREFIX | text | fleetctl | restart | all
FLEETCTL_METRICS_PERIOD_S | num >0 | 60 | restart | all
FLEETCTL_MODE_PATH, FLEETCTL_MODELS_PATH | text | - | restart | path
FLEETCTL_MODE_KEYS | text | - | restart | all
FLEETCTL_MODE_AFTER_CMD, FLEETCTL_MODELS_CMD | text | - | restart | run
FLEETCTL_MODELS_CMD_TIMEOUT_S | num >0 | 5 | restart | all
FLEETCTL_RESPAWN_ON_MODE, FLEETCTL_RESPAWN_ON_MODE_DRY_RUN | flag | off | restart | all
FLEETCTL_HEARTBEAT, FLEETCTL_HEARTBEAT_LIVE | flag | off | restart | all
FLEETCTL_HEARTBEAT_TEXT_PATH | text | - | restart | path
FLEETCTL_HEARTBEAT_PAUSE_S | num 0.. | 5 | restart | all
FLEETCTL_HEARTBEAT_PAGE_TO | text | - | restart | all

# Not environment variables: parts of constraints.json, windows.json, broker.yaml, routing-overrides.json, routes.json,
# repo-aliases.json, cd-tier.json and deploy-paths.json
constraints.max_turns | int 1.. | 15 | live | limits
constraints.max_turns_by_capability | object | {"inbox": 15} | live | limits
constraints.wall_clock_s | num >0 | 600 | live | limits
constraints.wall_clock_by_capability | object | {"inbox": 1800} | live | limits
constraints.progress_timeout_s | num >0 | 900 | live | all
constraints.max_forwards | int 1.. | 10 | live | all
constraints.rotate_turns | int 1.. | 20 | live | all
constraints.rotate_tokens | int 1.. | 120000 | live | all
constraints.inbox_max_input_tokens | int 1.. | 3000000 | live | all
constraints.inbox_max_cost_usd | num >0 | 2.0 | live | all
constraints.inbox_suppress_progress_caps | flag | on | live | all
constraints.model_prices | object | {} | live | all
windows | object | {} | live | limits
models | object | {} | live | models
model_denylist | names | [] | live | models
hold_labels | labels | ["blocked"] | restart | limits
repo_model_pins | object | {} | live | repos
trusted_creators | names | ~ MODEL_LABEL_TRUSTED_CREATORS | live | all
row_concurrency | object | {} | live | work
rows | object | {} | live | work
repo-aliases | object | {} | live | repos
routes | list | [] | restart | work
trackers | list | [] | restart | links
deploy-paths | object | {} | live | all
cd-tier | object | {} | live | all
capabilities | object | {} | restart | guard
provenance | object | {} | restart | guard
inbox-accounts | object | {} | restart | guard
zulip-wake | object | {} | live | guard
pool-vikunja-ids | object | {} | live | guard
"""

# default: the value, None when it is unset or has no plain value. note: the words for that. kind: the first word of the type.
Setting = collections.namedtuple("Setting", "name kind low high above choices default note live where")
MAX_TEXT = 64 * 1024
_NUMBER = re.compile(r"(>?)(-?[0-9.]*?)(?:\.\.([0-9]*))?")


def _line(line):
    names, kind, default, live, where = (part.strip() for part in line.split(" | "))
    kind, _, rest = kind.partition(" ")
    low = high = above = None
    choices = ()
    if kind == "one":
        kind, choices = "choice", tuple("" if c == "-" else c for c in rest.split()[1:])
    elif rest:
        more, least, most = _NUMBER.fullmatch(rest).groups()
        low, high, above = float(least), float(most) if most else None, bool(more)
    if live not in ("live", "restart") or where not in TABS + ("all",) + tuple(HOST):
        raise ValueError("bad line in the settings table: " + line)
    for name in names.split(", "):
        made = Setting(name, kind, low, high, above, choices, None, "", live == "live", where)
        if default.startswith("~ "):
            made = made._replace(note=default[2:])
        elif default != "-":
            made = made._replace(default=clean(made, default))
        elif kind == "choice":
            made = made._replace(default="")
        yield made


def clean(setting, value):
    """The value as it is saved: a number, a bool, a text, a dict or a list. ValueError says in a sentence what is wrong;
    it never repeats the value."""
    kind = setting.kind
    if kind == "flag":
        word = {"1": True, "true": True, "yes": True, "on": True, "0": False, "false": False, "no": False, "off": False}
        if type(value) is bool:
            return value
        if type(value) in (str, int) and str(value).strip().lower() in word:
            return word[str(value).strip().lower()]
        raise ValueError("must be on or off")
    if kind in ("int", "num"):
        return _number(setting, value)
    if kind in ("object", "list", "names", "labels"):
        return _json(kind, value)
    if type(value) in (int, float):             # a ticket label or a name may well be a number
        value = str(value)
    if not isinstance(value, str):
        raise ValueError("must be a text")
    value = value.strip()
    if len(value) > MAX_TEXT or any(ord(c) < 32 and c not in "\t\n" or ord(c) == 127 for c in value):
        raise ValueError("must be a text without control characters, at most %d long" % MAX_TEXT)
    if kind == "choice":
        found = [c for c in setting.choices if c.lower() == value.lower()]
        if not found:
            raise ValueError("must be one of " + ", ".join(c or "nothing" for c in setting.choices))
        return found[0]
    if "\n" in value:
        raise ValueError("must be one line")
    if value and kind == "folder" and (not os.path.isabs(value) or os.path.normpath(value) != value):
        raise ValueError("must be a full path, from / on")
    if value and kind == "url":
        _url(value)
    if value and kind == "regex":
        try:
            re.compile(value)
        except (re.error, RecursionError, OverflowError):
            raise ValueError("must be a regular expression that works") from None
    return value


def _number(setting, value):
    try:
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            raise ValueError
        number = float(value)
        if not math.isfinite(number) or setting.kind == "int" and number != int(number):
            raise ValueError
    except (ValueError, OverflowError):
        raise ValueError("must be a whole number" if setting.kind == "int" else "must be a number") from None
    if number < setting.low or setting.above and number == setting.low:
        raise ValueError("must be %s %g" % ("more than" if setting.above else "at least", setting.low))
    if setting.high is not None and number > setting.high:
        raise ValueError("must be at most %d" % setting.high)
    return int(number) if number == int(number) and (setting.kind == "int" or not isinstance(value, float)) else number


def _json(kind, value):
    if isinstance(value, str):                  # the environment and site.conf have JSON as a text
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            raise ValueError("must be JSON") from None
    if not isinstance(value, dict if kind == "object" else list):
        raise ValueError("must be a JSON " + ("object" if kind == "object" else "list"))
    if kind == "names" and any(not isinstance(v, str) or not v.strip() for v in value):
        raise ValueError("must be a list of names")
    if kind == "labels" and any(not (isinstance(v, str) and v.strip() or type(v) is int and v > 0) for v in value):
        raise ValueError("must be a list of names or ids")
    try:
        text = json.dumps(value, allow_nan=False)
    except (ValueError, TypeError, RecursionError):
        raise ValueError("must be plain JSON") from None
    if len(text) > 4 * MAX_TEXT:
        raise ValueError("is too long")
    return json.loads(text)


def _url(value):
    try:
        url = urllib.parse.urlsplit(value)
        good = url.scheme in ("http", "https") and url.hostname and url.port != 0 and not re.search(r"\s", value)
    except ValueError:
        good = False
    if not good:
        raise ValueError("must be an address that starts with http:// or https://")
    if "@" in url.netloc:
        raise ValueError("must not have a login in it, that is a secret")


SETTINGS = {}
for _text in _TABLE.splitlines():
    if _text.strip() and not _text.startswith("#"):
        for _one in _line(_text):
            if _one.name in SETTINGS:
                raise ValueError("twice in the settings table: " + _one.name)
            SETTINGS[_one.name] = _one

# <NAME> before <ROW>, so that a module can't be taken for a row.
_PATTERNS = [(re.compile(re.escape(s.name).replace("<NAME>", "[A-Z][A-Z0-9_]*").replace("<ROW>", "[A-Z][A-Z0-9_]*")), s)
             for s in sorted((s for s in SETTINGS.values() if "<" in s.name), key=lambda s: "<ROW>" in s.name)]


def find(name):
    """The Setting with this name, None when there is none. A name that stands for many, like <ROW>_GIT_NAME, is only found
    by a real one, and the answer has that name."""
    if not isinstance(name, str) or "<" in name:
        return None
    if name in SETTINGS:
        return SETTINGS[name]
    return next((s._replace(name=name) for pattern, s in _PATTERNS if pattern.fullmatch(name)), None)


def in_environment(name):
    """Whether the setting is an environment variable, else it is part of a JSON file."""
    return name[:1].isupper()


def on_host(setting):
    """Why the setting is changed only on the host, "" when a page may change it."""
    return HOST.get(setting.where, "")


def as_text(value):
    """A saved value the way the environment has it."""
    if isinstance(value, bool):
        return "1" if value else "0"
    return value if isinstance(value, str) else json.dumps(value)


def problem(name, value):
    """Why the setting can't be saved with this value, "" when it can. The one place that decides it."""
    setting = find(name)
    if setting is None:
        return "there is no such setting"
    if on_host(setting):
        return "can only be changed on the host, because " + on_host(setting)
    try:
        clean(setting, value)
    except ValueError as e:
        return str(e)
    return ""

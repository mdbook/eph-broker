// settings-names.js: what each setting means in one sentence, for All settings. Type, default, range and value come from the
// broker (settings_table.py), so they are not repeated here. `= group`, `- section`, `NAME, NAME | unit | sentence`;
// a line with # is left out. tests/test_settings_page.py checks that every setting of the broker has its line.
const TEXT = `
= Repos
- Merging
CD_ENABLED || Whether anything merges by itself. Set on each repo.
CD_REPO_ALLOWLIST || Repos that merge after a passed review.
CD_MR_AUTHOR || The GitLab account that opens merge requests. The broker merges nothing else.
AUTO_MERGE_REPOS || Repos that merge when the pipeline passes.
AUTO_MERGE_POLLS || How many times the broker looks whether the pipeline is done.
AUTO_MERGE_POLL_S | seconds | How long it waits between two looks at the pipeline.
CD_RETRY_MAX || How many refused merge requests the broker remembers.
CD_RETRY_PENDING_TTL_S | seconds | How long a second review may wait before a person is asked.
deploy-paths || Files of a repo that change nothing on a server, so a merge of only these needs no deploy.
cd-tier || Which files need more care before a merge.
- Models of a repo
repo_model_pins || The model a repo always uses.
- Finding the repo from a ticket
REPO_INFER_ENABLED || Finds the repo from the words in a ticket.
GENERAL_REPO_INFER_ENABLED || General also finds its repo from the words in a ticket.
REPO_INFER_SHADOW || Only writes the repo it would pick into the log.
REPO_INFER_COMMENT_RERUN_ENABLED || A comment on a waiting ticket makes the broker look for the repo again.
REPO_INFER_RERUN_USERS || Who can do that, besides whoever made the ticket.
REPO_CATALOG_NS || GitLab groups with your repos, the main one first.
REPO_TIER_B || Repos a worker only touches when a ticket names them in full.
REPO_DENY || Repos no worker may ever touch.
REPO_LOCAL_ROOTS || Folders that hold your repos.
REPO_LOCAL_DIRS || Folders that are a repo themselves.
REPO_LOCAL_MAP || Folder on the host of each repo, where the broker doesn’t find it itself.
REPO_CLONE_ROOT || Where repos without a checkout are cloned.
REPO_CATALOG_CACHE || File that keeps the list of repos.
REPO_CATALOG_TTL_S | seconds | How long the list of repos from GitLab is kept.
REPO_CATALOG_HTTP_TIMEOUT | seconds | How long the broker waits for that list.
REPO_ALIASES_FILE || File with the extra names of repos.
repo-aliases || Extra names for repos.
REPO_SUBPROJECT_REPOS || Repos whose folder names also count as names for the repo.
REPO_SUBPROJECT_STOPWORDS || Folder names that never count.
REPO_WEAK_NAMES || Repo names that are too common to count on their own.
REPO_INFER_SHORTLIST_K || How many repos the model may choose between.
REPO_PUSH_BROAD_CRED_ENABLED || One token for the pushes of a whole group.
LAYA_PICK_SOCK || Where the small classifier listens.
LAYA_MODEL || Model of the small classifier.
LAYA_PYTHONPATH || Where the small classifier finds its code.
REPO_INFER_LAYA_TOP || How sure the small classifier has to be, from 0 to 1.
REPO_INFER_LAYA_MARGIN || How far its first choice has to be ahead of the second, from 0 to 1.
REPO_INFER_LAYA_TIMEOUT | seconds | How long the classifier may take.
REPO_INFER_LAYA_TEXT_CHARS | characters | How much of a ticket the classifier reads.
REPO_INFER_4B_URL || Address of a model that gives a second opinion. Empty: the broker asks on the ticket instead.
REPO_INFER_4B_MODEL || Name of that model.
REPO_INFER_4B_TIMEOUT | seconds | How long that model may take.
REPO_INFER_4B_MAX_TOKENS | tokens | How long its answer may be.
REPO_INFER_4B_TEXT_CHARS | characters | How much of a ticket that model reads.
REPO_INFER_SHADOW_LOG || Where the repos it would pick are logged.

= Work
- Saving stopped work
WORKER_AUTO_SALVAGE_ON_WALL_CLOCK || Saves the work of a run that ran out of time. The same switch turns on both.
WORKER_AUTO_CONTINUE_ON_WALL_CLOCK || Continues a run that ran out of time, once.
WORKER_SALVAGE_EXCLUDE_GLOBS || New files that are left out when the work of a stopped run is saved.
WIP_INCLUDE_UNTRACKED || When a run stops at its turn limit, also save new files it never added to git.
WIP_UNTRACKED_MAX_BYTES | bytes | New files larger than this are left out when work is saved. 0 is no limit.
- Queue and waiting times
INITIAL_DEFAULT | seconds | How long to collect changes before a worker starts, for events that aren’t tickets.
RECEIVE_DEFAULT | seconds | How long a finished worker waits for a follow-up, for events that aren’t tickets.
INITIAL_WINDOWS || How long to collect changes, per kind of event.
RECEIVE_WINDOWS || How long a finished worker waits, per kind of event.
TICK | seconds | How often the queue looks for work to start.
ROW_CONCURRENCY || Most runs at the same time, per kind of work. The older place for it.
DISPATCH_PRIORITY || Reviews and fixes start before new tickets.
DISPATCH_METADATA_WAIT | seconds | How long the queue waits to find out which repo a ticket is about before it goes on.
MAX_SPAWNS_PER_HOUR || Writes a line in the log when more runs than this start in one hour. Nothing is stopped.
WORKER_TRY_LIMIT || After how many failed runs in a row the broker gives up on a ticket. 0 never does.
API_OVERLOAD_RETRY_DELAYS_S | seconds | How long to wait before each new try when the model is overloaded.
HARDKILL_REPROMPT_CAP_S | seconds | How long a run that was out of time gets to write down its result.
WORKER_SILENT_START_S | seconds | A worker that shows no sign of life for this long after its start is started once more.
LOCAL_WALL_CLOCK_MULT || How many times longer a run may take on a model marked as slow.
- Name on the commits
<ROW>_GIT_NAME || Name on the commits of a kind of work.
<ROW>_GIT_EMAIL || Email on the commits of a kind of work.
<ROW>_GIT_IDENTITY_ENABLED || Puts the worker’s own name on its commits. Turn it off only if the Git server refuses unknown names.
CODE_GIT_NAME || Name on the commits of Code changes.
CODE_GIT_EMAIL || Email on the commits of Code changes.
CODE_GIT_IDENTITY_ENABLED || Puts the worker’s own name on the commits of Code changes.
- Issue fixes
ISSUE_REPO_MAP || Which repo the issues of a GitHub or GitLab project belong to.
ISSUE_AUTHOR_ALLOWLIST || Whose issues may start work on a connection without a list of its own. Empty: nobody.
ISSUE_TRIGGERING_EVENTS || What has to happen to an issue before work starts.
GITLAB_ISSUE_SOURCE || Name of the event that brings in GitLab issues. Empty turns them off.
GITHUB_ISSUE_SOURCE || Name of the event that brings in GitHub issues. Empty turns them off.
ISSUE_CODE_TEST_RUNNER || How Issue fixes checks its work in a repo without a setting of its own.
ISSUE_CODE_MR_TARGET_REF || Branch that Issue fixes merges into when the broker can’t find the default branch.
ISSUE_CODE_BRANCH_PREFIX || What the branches of Issue fixes start with.
ISSUE_CODE_WORKTREE_BASE || Folder for the working copies of Issue fixes.
ISSUE_CODE_BACKEND || Model for Issue fixes.
ISSUE_CODE_PIN || Tickets can’t ask for another model in Issue fixes.
ISSUE_CODE_ZBUS_ENV || File with the chat login for Issue fixes.
- Code changes
CODE_ROW_LABEL || The label that starts Code changes.
DEV_ASSIGNEE || The user that starts Code changes when a ticket is assigned to it.
CODE_REPO_ALLOWLIST || Repos that Code changes may work in.
CODE_REPO_RUNNER_SEEDS || Older place for how workers check their work, per repo.
CONTINUE_MR_PREFIXES || What a branch has to start with before a ticket may continue it. Empty: none can be continued.
TURN_CAP_PUBLISH_CLEAN_COMMIT || A run that was stopped still opens a merge request when everything it did is committed.
WORKER_SAVE_COMMITS_ON_FAILURE || Saves the commits of a failed run on a branch of their own.
CODE_REPO_RUNNERS || How workers check their work, per repo.
CODE_TEST_RUNNER || How Code changes checks its work in a repo without a setting of its own.
EPH_GATE_TEST_ENV_ALLOW || More environment variables that a worker may set for its tests.
EPH_GATE_TEST_COMMANDS || More test commands that a worker may run, per repo.
EPH_GATE_GIT_HISTORY_FORMS || Which git commands may read the history in Hermes and Codex.
GIT_EXTERNAL_DIFF || Tells Git which program shows differences.
CODE_TEST_DEPS_CONFIG || File with the Python packages that the tests of a repo need.
CODE_MR_TARGET_REF || Branch that Code changes merges into when the broker can’t find the default branch.
CODE_BRANCH_PREFIX || What the branches of Code changes start with.
CODE_WORKTREE_BASE || Folder for the working copies of Code changes.
WORKER_ANSIBLE_TEMP_PREFIX || What the scratch folders for Ansible checks start with.
CODE_AGENT || Name the script that picks models gets for Code changes.
CODE_CHANGE_BACKEND || Model for Code changes.
CODE_CHANGE_PIN || Tickets can’t ask for another model in Code changes.
CODE_BROWSER_MCP_CONFIG || File that sets up the browser of Code changes with a browser.
CODE_JUDGED_BASH_ENABLED || A judge decides about each command of Code changes, instead of a fixed list.
CODE_PORTCULLIS_HOOK || The command that asks that judge.
CODE_PORTCULLIS_GATE_DIR || Folder in which that judge keeps its state.
CODE_PORTCULLIS_ADDRESS || Address of a judge that runs as a server.
CODE_PORTCULLIS_BIN || The program that talks to that server.
CODE_FLOOR_JUDGED || Forbidden commands that the judge may decide about.
CODE_FLOOR_RUN_ONLY || Commands that stay forbidden but may be named in a text.
CODE_ZBUS_ENV || File with the chat login for Code changes.
- Code changes with a browser
CODE_UI_ROW_LABEL || The label that starts Code changes with a browser.
CODE_UI_TEST_RUNNER || How Code changes with a browser checks its work in a repo without a setting of its own.
CODE_UI_ZBUS_ENV || File with the chat login for Code changes with a browser.
CODE_UI_BACKEND || Model for Code changes with a browser.
CODE_UI_PIN || Tickets can’t ask for another model in Code changes with a browser.
CODE_UI_BRANCH_PREFIX || What the branches of Code changes with a browser start with.
CODE_UI_MR_TARGET_REF || Branch that Code changes with a browser merges into when the broker can’t find the default branch.
CODE_UI_WORKTREE_BASE || Folder for the working copies of Code changes with a browser.
- General
FLEET_ASSIGNEE || The user that starts General when a ticket is assigned to it.
GENERAL_ROW_LABEL || The label that starts General.
GENERAL_REPO_ALLOWLIST || Repos that General may work in.
GENERAL_REPO || Where General works when a ticket names no repo.
GENERAL_REPO_PATH || Folder of the repo General works in when a ticket names none.
GENERAL_MCP_CONFIG || File with the tools that General gets.
GENERAL_SETTING_SOURCES || Which Claude Code settings General loads.
GENERAL_MR_TARGET_REF || Branch that General merges into when the broker can’t find the default branch.
GENERAL_BRANCH_PREFIX || What the branches of General start with.
GENERAL_WORKTREE_BASE || Folder for the working copies of General.
GENERAL_AGENT || Name the script that picks models gets for General.
GENERAL_BACKEND || Model for General.
GENERAL_PIN || Tickets can’t ask for another model in General.
GENERAL_ZBUS_ENV || File with the chat login for General.
- Comments on merge requests
MR_NOTE_AUTHOR_ALLOWLIST || Who may ask for changes in a comment on a merge request.
MR_ITERATION_MAX || How many times a worker changes one merge request after comments.
CD_WORKER_BRANCH_PREFIX || What a branch has to start with before a comment on its merge request can start a fix.
- Reviews
MR_REVIEW_ROW_SOURCE || Name of the event that starts a review. Empty: merge requests get none.
MR_REVIEW_REPO || Repo for a review when the merge request doesn’t name one.
MR_REVIEW_WORKTREE_BASE || Folder for the working copies of Reviews.
MR_REVIEW_AGENT || Name the script that picks models gets for Reviews.
MR_REVIEWER_MODEL || One model for every review.
MR_REVIEWER_BACKEND || Default model for reviews.
MR_REVIEWER_PIN || Nothing can ask for another model in Reviews.
MR_REVIEW_ADAPTER || The program reviews run in.
MR_REVIEW_QUICK_MODEL || Model that reviews small text changes.
MR_REVIEW_QUICK_MODEL_CODEX || Model for small reviews in Codex.
MR_REVIEW_STANDARD_MODEL || Model that reviews everything between small and big.
MR_REVIEW_FULL_MODEL || Model that reviews big changes.
MR_REVIEW_QUICK_PATHS || The text files that can count as a small text change.
MR_REVIEW_QUICK_EXCLUDE_PATHS || Files that never count as a small text change, on top of the built-in ones.
MR_REVIEW_QUICK_MAX_DIFF_LINES | lines | Most changed lines of a small text change.
MR_REVIEW_FULL_PATHS || Files that make every change big.
MR_REVIEW_FULL_PATHS_REPLACE || Your list of files that count as big replaces the built-in one, instead of adding to it.
MR_PREREQ_OWNERS || Who runs the checks a worker can’t run itself, per repo.
MR_PREREQ_DEFAULT_OWNER || Who runs those checks in every other repo.
MR_REVIEW_FULL_DIFF_LINES | lines | More changed lines than this make a change big.
MR_REVIEW_SKIP_PATHS || No review when only these files change.
- Other kinds of work
rows || Models of each kind of work, as set under Work.
row_concurrency || Most runs at the same time, per kind of work.
routes || Your own kinds of work.
ANSIBLE_BACKEND || Model for your own read-only kinds that don’t name one.
ANSIBLE_PIN || Tickets can’t ask for another model in your own read-only kinds.
ANSIBLE_REPO || The repo that the test after an update runs in.
INFRA_REPO_MAP || Short names for the repos of infrastructure tickets, and the folder of each.
INFRA_GENERAL_NETWORK_PROBES || Commands that look at the network and are allowed for infrastructure work.
INFRA_GENERAL_CURL_PROBE_OPTIONS || Options of curl a worker for the infrastructure may use.
EPH_WRITE_GRANTS_ENABLED || Lets some workers change the infrastructure for a limited time.
EPH_WRITE_GRANT_DIR || Folder with those permissions.
EPH_WRITE_GRANT_TTL_S | seconds | How long such a permission lasts.
EPH_WRITE_GRANT_CODEX_ENABLED || Lets such a worker run in Codex.
EPH_WRITE_RELAY_HIDE || Files that stay hidden from those changes.
EPH_WRITE_RELAY_SECRET_ROOTS || Folders that are searched for secrets to hide from them.
EPH_WRITE_RELAY_SSH_CONFIG || SSH settings for them.
EPH_WRITE_RELAY_SSH_FILES || SSH files for them.
EPH_WRITE_RELAY_VISIBLE || Files they may read although the name looks like a secret.
EPH_WRITE_DOCKER_SYNC_WRAPPER || The script that may update a folder with Docker files.
EPH_WRITE_DOCKER_SYNC_REPO || That folder.
EPH_WRITE_DOCKER_SYNC_CLONE_ROOT || Folder for its working copies.
EPH_WRITE_GRANT_CODEX_FALLBACK || Which model takes such a ticket when it would run in Codex.
EPH_WRITE_GRANT_FILE || Tells a worker where its permission to change the infrastructure is.
EPH_WRITE_GRANT_NONCE || Proves that this permission belongs to the run.
EPH_WRITE_BUNDLES || Names of the groups of rights in such a permission.
EPH_WRITE_WRAPPERS || Scripts that check such a permission before they change anything.
EPH_WRITE_WRAPPER_USAGE || What each of those scripts is for.
EPH_WRITE_AUDIT_TAGS || Where the changes of those scripts are logged.
INBOX_PUSH_ENABLED || Saves the notes of a mail worker to its own repo after every run.
INBOX_MCP_CONFIG_DIR || Folder with the tools for each mail account.
BROKER_INBOX_ACCOUNTS || File with the mail accounts.
inbox-accounts || The mail accounts that a worker may read.
BROKER_MAIL_ACCOUNT || Tells a mail worker its account.
BROKER_MAIL_TOOL || Tells a mail worker the program for its mail.
BROKER_MAIL_ARCHIVE || Tells a mail worker if it may archive.
FLEET_ASSIGNEE_ALT || Tickets assigned to this name go to your own script instead of a worker.
SPAWN_SH || Your own script that starts an agent for a ticket.
TFA_BACKEND || Model that script gets.
TFA_PIN || Tickets can’t ask for another model for that script.
TFA_CWD_BASE || Folder those agents work in.
TFA_DEDUP_S | seconds | A second ticket event within this time doesn’t start that script again.
LAUNCHER_BACKEND || Whether that script runs here or the agent starts on another machine.
LAUNCHER_FLEET_HOST || The other machine the agent starts on.
LAUNCHER_FLEET_HARNESS || The program the agent runs in on that machine.
LAUNCHER_PROMPT_FILE || File with the text that agent starts on.
LAUNCHER_LEASE_PATTERN || Which names belong to agents that script starts.
EPH_WIKI_SKILLS_ENABLED || Gives workers a folder with your own skills.
EPH_WIKI_SKILLS_DIR || The folder with your own skills.
pool-vikunja-ids || Which tracker user belongs to which agent.

= Models
- All models
models || Every model workers may run on, how each is reached, and who may ask for it.
MODEL_SECRETS || Names of the secrets that models may use, separated by commas. The broker’s own are never among them.
FLEET_MODEL_SH || Script that names a model for each agent.
NATIVE_FALLBACK_MODEL || The model for every kind of work without one of its own.
SPAWN_MODELS_JSON || File with the list of models.
VLLM_CC_ENV || File with the address of a model of your own.
model_denylist || Models no worker may use.
MODEL_LABEL_TRUSTED_CREATORS, trusted_creators || Whose tickets may get rights to change things on the host, and may ask for a run in Hermes or Codex. Until a model is saved under Models, also whose may ask for one that isn’t from Claude.
MODEL_LABEL_ALIASES || Short names of a model in tickets.
MODEL_BARE_LABELS || Which labels pick a model without model: in front.
CODE_NONCLAUDE_OK || Models that aren’t from Claude may change code too.
CC_PRELOAD_MCP_TOOLS_NONANTHROPIC || Claude Code loads all its tools at the start when the model comes from another provider.
USAGE_CAP_FALLBACK_ENABLED || Goes on with another model when one is used up.
USAGE_CAP_FALLBACK_CHAIN || The models to go on with, in order.
USAGE_CAP_RETRY_DELAYS_S | seconds | How long to wait before each new try when a login is used up and nobody knows when it resets. Empty: such a run fails.
FLEET_USAGE_FILE || File with how full your plans are. Something else on the host has to write it.
USAGE_CAP_FIVE_HOUR_THRESHOLD | % | Switches before the 5-hour limit of the Claude login is reached.
USAGE_CAP_SEVEN_DAY_THRESHOLD | % | Switches before the weekly limit of the Claude login is reached.
CODEX_USAGE_CAP_FIVE_HOUR_THRESHOLD | % | Switches before the 5-hour limit of the Codex login is reached.
CODEX_USAGE_CAP_SEVEN_DAY_THRESHOLD | % | Switches before the weekly limit of the Codex login is reached.
CODE_CHANGE_ADAPTER || The program Code changes runs in, whatever its model. With cc it is the one that its model needs.
ISSUE_CODE_ADAPTER || The program Issue fixes runs in, whatever its model. With cc it is the one that its model needs.
GENERAL_ADAPTER || The program General runs in, whatever its model. With cc it is the one that its model needs.
- Hermes
HERMES_BIN || The Hermes program.
HERMES_HOME_ROOT || Folder for the private settings of each Hermes worker.
EPH_GATE_NONSECRET_PATHS || Files that workers may read although the name looks like a secret.
CD_ACCEPT_HERMES || A review done outside Claude Code counts for an automatic merge. With the list below, only Hermes is meant.
CD_REVIEW_HARNESSES || The programs whose reviews count for an automatic merge: cc, hermes, codex, or none.
EXEC_GATE || Who judges the commands of General.
EXEC_GATE_COMMAND || A program of your own that judges them.
EXEC_GATE_PREPARE_COMMAND || The command that sets that up for a standing agent.
EXEC_GATE_PREPARE_ENV || What that command may set for the agent.
EXEC_GATE_CLEANUP_COMMAND || The command that takes it away again.
EXEC_GATE_PORTCULLIS_WRAPPER || The script around the Portcullis judge.
EXEC_GATE_PORTCULLIS_HOOK || The script that asks it.
EXEC_GATE_PORTCULLIS_PYTHON || The Python it runs in.
EXEC_GATE_PORTCULLIS_DIR || Folder in which it keeps its state.
EXEC_GATE_PORTCULLIS_PROJECT_DIR || Folder with its rules.
EXEC_GATE_PORTCULLIS03_ADDRESS || Address of a judge that runs as a server.
EXEC_GATE_PORTCULLIS03_BIN || The program that talks to that server.
EXEC_GATE_TIMEOUT | seconds | How long the judge may take.
EXEC_GATE_INHERIT_ENV || Environment variables that the judge gets.
EXEC_GATE_PROTECTED_TERMS || Words that no command of General may have in it.
- Codex
CODEX_AUTH_FILE || File with the Codex login.
CODEX_BACKEND || Model for a run in Codex when its own model can’t run there.
CODEX_BIN || The Codex program.
CODEX_ALLOW_PRERELEASE || Allows test versions of the Codex program.
CODEX_HOME_ROOT || Folder for the private settings of each Codex worker.
CODEX_REASONING_SUMMARY || How much of its thinking Codex shows in a transcript.
CODEX_SANDBOX_NETWORK || Lets workers in Codex use the network.

= Connections
- Tickets
trackers || Connections to ticket trackers, with whose tickets may start work on each.
BROKER_MCP_SH|| The script that talks to the ticket tracker.
MAX_TICKET_TEXT | characters | How much of a ticket’s text a worker gets.
VIKUNJA_URL || Address of the ticket tracker.
VIKUNJA_TOKEN || Token for the ticket tracker.
TICKET_URL_TEMPLATE || Link to a ticket. {} is where its number goes.
PARKED_LABEL_ID || Id of the label a ticket gets when its worker needs an answer.
MR_ROUTINE_OPS_DM || Also sends a message about every opened merge request and passed review. Counts while NOTIFY_WHAT is empty.
COMMENT_RESPAWN_ENABLED || A comment by a person restarts a ticket whose worker is gone.
RERUN_CALLER || Name in the log for a run that was started again from the outside.
MENTION_HANDOFF_ENABLED || Naming the code worker in a comment assigns it the ticket.
MENTION_HANDOFF_USER || The user name to look for in such a comment.
MENTION_HANDOFF_UID || Id of the user the ticket is assigned to after such a comment.
DEV_VIKUNJA_UID || Older name of MENTION_HANDOFF_UID.
MENTION_HANDOFF_PROJECTS || Projects in which such a comment counts.
MENTION_HANDOFF_DEDUP_S | seconds | A second such comment within this time is ignored.
- Incoming calls and secrets
BROKER_HMAC_MODE || Whether incoming events need a valid signature.
HMAC_SECRET_ENV || Name of the secret that signs incoming events.
BROKER_MAX_BODY | bytes | Largest incoming call the broker accepts.
GITLAB_WEBHOOK_TOKEN_ENV || Name of the secret for calls from GitLab.
GITHUB_WEBHOOK_SECRET_ENV || Name of the secret for calls from GitHub.
GITHUB_TOKEN_ENV || Name of the token that writes on GitHub issues.
GITHUB_BOT_LOGIN || Issues by this account are ignored.
RERUN_TOKEN_ENV || Name of the token that starts a run again from the outside.
GITLAB_MR_TOKEN_ENV || Name of the token that reads and writes merge requests.
GITLAB_ISSUE_TOKEN_ENV || Name of the token that comments on GitLab issues.
GITLAB_MERGE_TOKEN_ENV || Name of the token that merges.
GITLAB_PUSH_TOKEN_ENV || Name of the token that pushes for a whole group.
CATALOG_REFRESH_TOKEN_ENV || Name of the token that refreshes the list of repos.
BROKER_READ_TOKENS || Names of the tokens that programs read the dashboard with.
EVENTS_WEBHOOK_SECRET_ENV || Name of the secret that signs run events.
NOTIFY_WEBHOOK_SECRET_ENV || Name of the secret that signs messages.
NOTIFY_SMTP_PASSWORD_ENV || Name of the password for the mail server.
- GitLab
GITLAB_WEB_URL || Address of GitLab.
GITLAB_API || Address of the GitLab API, when it isn’t the usual one.
GITLAB_MR_TIMEOUT | seconds | How long the broker waits for an answer from GitLab.
BROKER_PUSH_HOSTS || Git servers the broker may push to.
REPO_CRED_FILE || File with the logins the broker pushes with.
- Messages
NOTIFY_BACKEND || How messages are sent.
NOTIFY_WHAT || When a message is sent.
OPS_HANDLE || Who gets the messages.
OPERATOR_DM_HANDLE || The person who gets messages about mail, also login codes.
AGENT_DM_RECIPIENTS || Who workers may write to in the chat. Empty: nobody.
AGENT_DM_DENY || Who workers may never write to in the chat, even when the list above allows it.
NOTIFY_WEBHOOK_URL || Web address the messages go to.
NOTIFY_SMTP_HOST || The mail server.
NOTIFY_SMTP_PORT || Port of the mail server.
NOTIFY_SMTP_USER || User name for the mail server.
NOTIFY_SMTP_STARTTLS || Encrypts the connection to the mail server.
NOTIFY_EMAIL_FROM || The address messages come from.
NOTIFY_ZBUS || The program that sends chat messages.
NOTIFY_ZBUS_ENV || File with the login of that program.
CD_ANSIBLE_HANDLE || Who gets the message that a merged change is ready to deploy.
INFRA_MR_NOTIFY_HANDLE || Who gets the link to a merge request for the infrastructure.
MR_REVIEWER_OF_RECORD || Name in the message that says who has to look at a merge request.
- Run events
EVENTS_WEBHOOK_URL || Web address the run events go to.
EVENTS_WEBHOOK_KINDS || Which run events are sent. Empty: all of them.
- Chat that starts work
ZULIP_WAKE_ENABLED || A direct message to a bot starts a worker that answers in the chat.
ZULIP_AUTOREPLY_ENABLED || A message to a bot that is gone gets one fixed answer.
ZULIP_WAKE_SENDERS || Ids of the people who may start work from the chat. Empty: nobody.
ZULIP_WAKE_BOT_SENDERS || Ids of the bots that may start work from the chat.
ZULIP_AUTOREPLY_EXCLUDE || Bots that never send the fixed answer.
ZULIP_AUTOREPLY_TEXT || The fixed answer.
ZULIP_AUTOREPLY_WINDOW_S | seconds | Nobody gets the fixed answer twice within this time.
ZULIP_REGISTRY_PATH || File with the list of chat bots.
ZULIP_MCP_SCRIPT || The program that listens to the chat.
ZULIP_UV_BIN || The program that runs the chat listener.
ZULIP_STATE_DIR || Folder in which the chat listener keeps its state.
ZULIP_LIVE_REGISTRY_PATH || A second list of bots, for agents that moved.
ZULIP_WAKE_POLL | seconds | How often the broker looks for new chat messages.
ZULIP_AUTOREPLY_POLL | seconds | How often it looks for messages to bots that are gone.
ZULIP_RECONCILE_S | seconds | How often it checks which bots to listen for.
ZULIP_MAX_AGE_S | seconds | Chat messages older than this are ignored.
ZULIP_HISTORY_TIMEOUT_S | seconds | How long it waits for the earlier messages of a chat.
ZULIP_REGISTRY_TTL_S | seconds | How long the list of bots is kept before it is read again.
ZULIP_BOT_CACHE_TTL_S | seconds | How long the details of one bot are kept.
DM_HISTORY_MAX_CHARS | characters | How much of the earlier chat a worker gets.
ZULIP_THREAD_ROOT || Folder for the files of a chat.
zulip-wake || Which bot starts which kind of work.

= Modules
- Modules
BROKER_MODULES || Which modules are on.
XDG_STATE_HOME || Folder in which modules keep their state.
BROKER_MODULE_<NAME>_CMD || The command that starts a module.
BROKER_MODULE_<NAME>_UPSTREAM || Address of a module that runs on its own.
BROKER_MODULE_<NAME>_SOCKET || Where a module that the broker starts listens.
BROKER_MODULE_<NAME>_MAX_STREAMS || Most open connections of a module.
BROKER_MODULE_<NAME>_ENV || Environment variables a module also gets.
BROKER_MODULE_<NAME>_LABEL || Name of a module in the menu.
BROKER_MODULE_<NAME>_GROUP || Who may open a module.
BROKER_MODULE_<NAME>_VERSION_FILE || File that restarts a module when it changes.
BROKER_MODULE_<NAME>_DISABLED_FILE || File that turns a module off while it is there.

= Dashboard
- Look
DASH_INSTANCE_NAME || Name next to the logo.
- Live transcripts
BROKER_STREAM_ENABLED || Shows what a worker does while it works.
CC_SHOW_THINKING_SUMMARIES || Shows short summaries of what a worker thinks.
BROKER_STREAM_GROUP || Who may watch workers live.
BROKER_STREAM_USER_HEADER || Header in which your login proxy sends the user name.
BROKER_STREAM_GROUPS_HEADER || Header in which your login proxy sends the groups.
BROKER_STREAM_GROUPS_SEP || What stands between two groups in that header.
BROKER_STREAM_MAX_S | seconds | How long one live transcript stays connected before the page connects again.
BROKER_STREAM_MAX || How many live transcripts can be open at once.
BROKER_STREAM_HISTORY || File with the past sessions you can replay.
BROKER_ACTIONS_ENABLED || Buttons like Cancel and Rerun on the dashboard. This page needs them too.
BROKER_ACTIONS_GROUP || Who may use the buttons.
BROKER_ACTIONS_PROXY_SECRET_ENV || Name of the secret your proxy adds.
BROKER_ACTIONS_PROXY_HEADER || Header that carries the proxy secret.
BROKER_ACTIONS_AUDIT_HANDLE || Who also gets a message about every button somebody uses.
BROKER_STEER_MID_TURN || A message to a worker arrives while it works. Off, it waits until the worker is done with its turn.
BROKER_STEER_ROOT || Folder for the messages to workers.
FLEET_STATUS_PATH || File with the state of every agent, for the Fleet page.
FLEET_MD_PATH || File with the list of agents, for the Fleet page.
SUPERVISOR_STATUS_PATH || File that says which agents wait for somebody at the terminal.
FLEET_STATUS_GEN || Program that writes the file with the state of every agent.
FLEET_CONTAINER_SOURCE || File with the agents that run in containers.
FLEET_CONTROL_PLANES || Other machines whose agents the Fleet page shows too.
- Sign-in and access
BROKER_AUTH_MODE || Whether your proxy signs people in, or the broker does with OpenID Connect.
BROKER_OIDC_ISSUER || Address of the sign-in server.
BROKER_OIDC_CLIENT_ID || Name of the broker on that server.
BROKER_OIDC_PUBLIC_URL || Address of this dashboard, for the way back after signing in.
BROKER_OIDC_SCOPES || What the broker asks that server for.
BROKER_OIDC_USER_CLAIM || Where the answer has the user name.
BROKER_OIDC_GROUPS_CLAIM || Where the answer has the groups.
BROKER_OIDC_SESSION_MAX_AGE_S | seconds | How long somebody stays signed in.
BROKER_OIDC_SESSIONS_PATH || File with who is signed in.
BROKER_OIDC_CLIENT_SECRET_ENV || Name of the secret for the sign-in server.
BROKER_ACCESS_FILE || File with the rules from Access.
BROKER_ACCESS_ADMIN || Who always gets in, whatever the rules say.
BROKER_ACCESS_TOKENS || Names of the tokens that the rules know.
BROKER_PANE_PASS_KEY_ENV || Name of the secret for the terminals of agents.
- Agents page
AGENTDIR_AGENT_BIND || Address agents connect to.
AGENTDIR_TAIL_LINES | lines | How many lines of an agent’s transcript the Agents page keeps ready.
AGENTDIR_MESSAGE_MAX_AGE_S | seconds | How long a message to a busy agent may wait before it counts as not delivered.
AGENTDIR_QUICK_REPLIES || Buttons with a fixed answer under the message box of an agent.
AGENTDIR_ANSWER_USERS || Who may answer the questions of an agent.
AGENTDIR_CONTEXT_WINDOWS || How much text each model can keep in mind, for programs that don’t say so themselves.
AGENTDIR_WAKE_CHANNELS || How to wake each agent that sits idle.
AGENTDIR_WAKE_ZBUS || The program that wakes an agent over the chat.
AGENTDIR_WAKE_ZBUS_ENV || File with the login of that program.
AGENTDIR_DM_CHANNELS || Where a message goes when an idle agent can’t be woken.
AGENTDIR_DM_PREFIX || First line of such a message.
AGENTDIR_PANE_HOSTS || Which server shows the terminal of which agent.
AGENTDIR_AGENT_MAX_CONNECTIONS || How many agents can be connected at once.

= The broker itself
- Files and start
PORT || Port the broker listens on.
BIND_HOST || Address the broker listens on.
CONCURRENCY || Most runs at the same time.
BROKER_CONFIG_DIR || Folder with the settings.
CONFIG_DIR || Older name for the folder with the settings.
PROMPTS_DIR || Folder with the instructions for workers.
APPROVED_PROMPTS || File that says which instructions you signed.
APPROVED_OWN_PROMPTS || File that says which instructions from this page you signed.
BROKER_CONFIG || File with settings of the broker.
BROKER_SITE_ENV || File with settings, one per line.
BROKER_PROVENANCE_PATH || File that says which accounts are agents.
BROKER_PROVENANCE_NEUTRAL || Starts without that file, with only the built-in names.
provenance || Which accounts belong to agents.
ROUTES_PATH || File with your own kinds of work.
ROUTE_WORKDIR_ALLOWLIST || Folders your own read-only kinds may run in.
capabilities || Extra tool rules for your own kinds of work.
ROUTING_OVERRIDES_FILE || File with the models and limits of each kind of work.
REPO_COMPANIONS_FILE || File that says which other repos a worker may read.
EVENTS_LOG || File with every event that came in.
EVENTS_LOG_MAX_BYTES | bytes | Size at which the events log starts a new file. 0 never does.
COMPLETED_PATH || File where older versions kept the finished tickets.
BROKER_STATE_PATH || File in which the broker keeps the queue.
BROKER_DRAIN_ON_NEW_JOURNAL || Starts with an empty queue and takes no work yet.
BROKER_RESTART_BUTTON || Whether this page may restart the broker. auto asks systemd, on trusts the host.
MAX_COMPLETED || How many finished tickets the broker remembers, so it doesn’t start them again.
PENDING_MAX_AGE | seconds | Waiting tickets from an old version that are older than this are dropped.
WORKTREES_ROOT || Folder for working copies without a folder of their own.
WORKER_READ_WRAPPER || A script of yours that workers may run to read things.
WORKER_ENV_PASSTHROUGH || More environment variables that workers get.
WORKER_SANDBOX || Whether workers run in a sandbox.
WORKER_SANDBOX_EXTRA_RO || More files that workers can read in the sandbox.
WORKER_SANDBOX_HIDE || More files that the sandbox hides.
WORKER_SANDBOX_SECRET_ROOTS || Folders that are searched for secrets to hide.
EXTRA_SECRET_FILE_GLOBS || More files that workers may never read.
WORKER_COMMANDS_UNBLOCKED || Forbidden commands that workers may run after all.
WORKER_KEEP_REPO_INSTRUCTIONS || Leaves the instruction files of a repo, like AGENTS.md, where they are. Off, a worker gets them as read-only copies.
WORKER_MCP_SSH_CONFIG || SSH settings for workers with tools.
WORKER_MCP_SSH_CONTROL_BASE || Folder for their SSH connections.
WORKER_MCP_SSH_FILES || SSH files they can use.
WORKER_MCP_RESOLVER_FILES || Files that tell them where servers are.
WORKER_MCP_SERVER_PATHS || Files and folders that the tools of a worker may use.
SESSION_ARCHIVE_DIR || Folder that keeps the sessions of finished workers.
TURN_CAPTURE_DIR || Folder with the output of failed turns.
TURN_CAPTURE_KEEP || How many saved outputs of failed turns are kept.
TURN_CAPTURE_MAX_AGE_S | seconds | How long the saved output of a failed turn is kept.
TURN_CAPTURE_MAX_CHARS | characters | How much of the output of a failed turn is saved.
GIT_CONFIG_GLOBAL || File with the settings of Git.
- Rules in the settings file
constraints.max_turns || Most turns of one run.
constraints.wall_clock_s | seconds | Most time one run gets.
constraints.max_turns_by_capability || Most turns of a run, per kind of right. Runs that change code are code.
constraints.wall_clock_by_capability || Most seconds of a run, per kind of right. Runs that change code are code.
constraints.progress_timeout_s | seconds | How long a run may show nothing new before it is stopped.
constraints.max_forwards || How many follow-ups one worker takes before a new one starts.
constraints.rotate_turns | turns | When a long conversation starts fresh.
constraints.rotate_tokens | tokens | When a long conversation starts fresh.
constraints.inbox_max_input_tokens | tokens | Most a mail run may read.
constraints.inbox_max_cost_usd | dollars | Most a mail run may cost.
constraints.inbox_suppress_progress_caps || Mail runs aren’t stopped when they show nothing new.
constraints.model_prices || Price of each model, for the cost limit of mail runs.
windows || How long to collect changes to a ticket, and how long a finished worker stays ready.
hold_labels || Labels that hold a ticket back.

= Standing agents
- Chat for standing agents
FLEETCTL_BUS || The chat that standing agents use.
FLEETCTL_BUS_DOMAIN || Domain of that chat. Senders from anywhere else are refused.
FLEETCTL_BUS_ADDRESS_PATTERN || How the name of an agent becomes an address in that chat.
FLEETCTL_BUS_BOT_ENV || File with the chat login of the program for standing agents.
FLEETCTL_BUS_MAX_AGE_S | seconds | Messages older than this are dropped.
- Restart, clear and modes
BROKER_HOST || Name of this machine in the list of agents.
FLEETCTL_REGISTRY_PATH || File with the list of standing agents.
FLEETCTL_SESSIONS_DIR || Folder with one file for each temporary agent.
FLEETCTL_LAUNCH_PATH || File that says how an agent is started.
FLEETCTL_REQUIRE_GATE || Starts an agent only when its commands are judged.
FLEETCTL_ROLE || Whether the broker looks after the agents, or a program of its own.
FLEETCTL_STATE_DIR || Folder in which that program keeps its state.
FLEETCTL_BIND_HOST || Address the program for standing agents listens on.
FLEETCTL_PORT || Port the program for standing agents listens on.
FLEETCTL_API_KEY_ENV || Name of the secret for calls between machines.
FLEETCTL_API_ACTIONS || What such calls may do besides reading.
FLEETCTL_API_ALLOW_HTTP || Lets such calls go without encryption.
FLEETCTL_SESSION_RUNTIME || The program that agents run in.
FLEETCTL_TMUX_SOCKET || Which tmux server the agents run in.
FLEETCTL_TMUX_TIMEOUT_S | seconds | How long one call to the terminal program may take.
FLEETCTL_SCOPE_CMD || The command that limits how much of the machine an agent uses.
FLEETCTL_SUPERVISE || Restarts standing agents that are gone.
FLEETCTL_SUPERVISE_PERIOD_S | seconds | How often the standing agents are checked.
FLEETCTL_SUPERVISE_BACKOFF_S | seconds | How long to wait after the first restart of an agent. It doubles every time.
FLEETCTL_SUPERVISE_BACKOFF_MAX_S | seconds | The longest wait between two restarts of an agent.
FLEETCTL_SUPERVISE_ESCALATE_AFTER || After this many failed restarts in a row somebody is told.
FLEETCTL_SUPERVISE_ESCALATE_TO || Who is told when an agent has a problem. Empty: only the log.
FLEETCTL_SUPERVISE_DIALOG_PAGE_S | seconds | How long an agent may wait at a question before somebody is told. 0 is off.
FLEETCTL_SUPERVISE_STALL_S | seconds | How long a message may wait for an idle agent before somebody is told. 0 is off.
FLEETCTL_SUPERVISE_STALL_RESTART || Also restarts such an agent.
FLEETCTL_SUPERVISE_AUTOMODE_S | seconds | How long an agent may sit at the “Auto mode is unavailable” line of Claude Code before it is woken. 0 is off.
FLEETCTL_SUPERVISE_READY_S | seconds | How long a started agent may take to come up before somebody is told. 0 is off.
FLEETCTL_SUPERVISE_REAP_DEAD || Ends an agent whose terminal is dead, and starts it again.
FLEETCTL_RESPAWN || An agent can ask for its own restart.
FLEETCTL_RESTART_INTERVAL_S | seconds | How long an agent has to wait before it can ask for another restart.
FLEETCTL_RESTART_MAX_PER_HOUR || How many restarts agents can ask for in one hour, all together.
FLEETCTL_RESTART_WAIT_S | seconds | How long such a restart may take before somebody is told.
FLEETCTL_REPORT_DIR || Folder with a report about each agent that had a problem.
FLEETCTL_SUPERVISE_STATUS_PATH || File with the state of every agent after each check.
FLEETCTL_WATCHDOG || Restarts the broker when the check of the agents hangs.
FLEETCTL_PANE_CLASSIFIER || Which program’s screen the broker can read.
FLEETCTL_IDLE_WAIT_S | seconds | How long to wait for an agent to be idle before somebody is told.
FLEETCTL_CLEAR || An agent can ask to have its context cleared.
FLEETCTL_CLEAR_COOLDOWN_S | seconds | How long after a clear the same agent can’t be cleared again.
FLEETCTL_CLEAR_CONFIRM_S | seconds | How long a clear may take before somebody is told.
FLEETCTL_CLEAR_SUBMIT_S | seconds | How long the first message after a clear may stay in the input line.
FLEETCTL_CLEAR_NUDGE || What is typed to an agent after a clear.
FLEETCTL_CLEAR_PAGE_TO || Who is told when a clear was refused. Empty: only the log.
FLEETCTL_CLEAR_MARKER_TO || Who is told that an agent was cleared. Empty: nobody.
FLEETCTL_CLEAR_MARKER_TEXT || What that message says.
FLEETCTL_COMPACT || An agent can ask for a summary of its context instead of a clear.
FLEETCTL_COMPACT_WAIT_S | seconds | How long a summary may take before somebody is told.
FLEETCTL_CONTEXT || Tells an agent when its context is nearly full, and clears it when it sits idle.
FLEETCTL_CONTEXT_FLOORS_PATH || File with how full the context of each agent may get.
FLEETCTL_CONTEXT_PERIOD_S | seconds | How often the size of the contexts is checked.
FLEETCTL_CONTEXT_IDLE_S | seconds | How long an agent has to be idle before it is cleared.
FLEETCTL_CONTEXT_UNTRACKED_S | seconds | A new file stops a clear only if it changed within this time. 0: any new file does.
FLEETCTL_CONTEXT_IGNORE_FILES || Files whose changes don’t count as unsaved work.
FLEETCTL_CONTEXT_INFLIGHT || Waits with a clear while the agent has unfinished work.
FLEETCTL_CONTEXT_RETRY_S | seconds | How long to wait before a refused clear is tried again. 0 never does.
FLEETCTL_CONTEXT_URGENT_TOKENS | tokens | Clears an agent right away when it is this far over its limit. 0 is off.
FLEETCTL_CONTEXT_CHURN_S | seconds | Clears an agent that has been over its limit for this long. 0 is off.
FLEETCTL_CONTEXT_RENUDGE_TOKENS | tokens | The agent is told again every time its context grew by this much. 0 is off.
FLEETCTL_CONTEXT_DRY_RUN || Only writes into the log what it would clear.
FLEETCTL_CONTEXT_NUDGE || The message to an agent whose context is nearly full.
FLEETCTL_CONTEXT_PANE_REGEX || How the size of the context is read from the terminal.
FLEETCTL_LEASE_POOL_PATH || File with the names that temporary agents can borrow.
FLEETCTL_LEASE_STATE_DIR || Folder that says who borrowed which name.
FLEETCTL_LEASE_TTL_S | seconds | How long a temporary agent keeps its name without a sign of life.
FLEETCTL_LEASED_PATH || File of another program that says which helper has which bot. Empty: off.
FLEETCTL_LEASED_NAMES || Pattern for the names of those helpers.
FLEETCTL_LEASED_TMUX_SOCKET || The tmux server those helpers run on.
FLEETCTL_LEASED_TMUX_CMD || Command that is run instead of tmux for those helpers.
FLEETCTL_LEASED_TREE_CMD || Command that checks a helper’s folder for unsaved work.
FLEETCTL_LEASED_INFLIGHT_CMD || Command that checks whether a helper still has something running.
FLEETCTL_LEASED_NUDGE || What is typed to such a helper after a clear.
FLEETCTL_LEASED_FLOOR | tokens | Below this size a helper’s context is left alone.
FLEETCTL_LEASED_CEILING | tokens | From this size on a helper is told, and cleared when it sits idle.
FLEETCTL_LEASED_IDLE_S | seconds | How long a helper over its limit has to be idle before it is cleared.
FLEETCTL_USAGE_MIN_PCT | % | How full a plan has to be before only the most needed agents run.
FLEETCTL_USAGE_LEAN_PCT | % | How full a plan has to be before agents switch to cheaper models.
FLEETCTL_USAGE_LEAN_PROJECTED_PCT | % | How full the plan would be at its reset before that switch happens.
FLEETCTL_USAGE_MAX_AGE_S | seconds | A reading of the plan older than this doesn’t count.
FLEETCTL_USAGE_LOOSEN_AFTER_S | seconds | How long such a switch lasts at least.
FLEETCTL_USAGE_LOOSEN_MARGIN_PCT | % | How far below the limit the plan has to be before it goes back.
FLEETCTL_USAGE_FILES || Files with how full your plans are.
FLEETCTL_RATCHET || Switches agents to cheaper models by itself when a plan fills up.
FLEETCTL_RATCHET_PERIOD_S | seconds | How often the plan is looked at for that.
FLEETCTL_RATCHET_PAGE_TO || Who is told when that happens. Empty: only the log.
FLEETCTL_METRICS || Sends numbers about the agents to a metrics server.
FLEETCTL_METRICS_HOST || Name or address of the metrics server.
FLEETCTL_METRICS_PORT || Port of the metrics server.
FLEETCTL_METRICS_PREFIX || What the name of every number starts with.
FLEETCTL_METRICS_PERIOD_S | seconds | How often the numbers are sent.
FLEETCTL_MODE_PATH || File with the mode the agents run in.
FLEETCTL_MODE_KEYS || Which programs have a mode of their own.
FLEETCTL_MODE_AFTER_CMD || Command that runs after a change of mode.
FLEETCTL_MODELS_PATH || File with the model of each agent in each mode.
FLEETCTL_MODELS_CMD || Command that is asked for that instead of a file.
FLEETCTL_MODELS_CMD_TIMEOUT_S | seconds | How long the command that picks models may take.
FLEETCTL_RESPAWN_ON_MODE || Restarts an idle agent when a change of mode gives it another model.
FLEETCTL_RESPAWN_ON_MODE_DRY_RUN || Only writes into the log which agents that would restart.
FLEETCTL_HEARTBEAT || Sends every agent a regular message to see if it still answers.
FLEETCTL_HEARTBEAT_LIVE || Really sends those messages. Off, they are only in the log.
FLEETCTL_HEARTBEAT_TEXT_PATH || File with that message.
FLEETCTL_HEARTBEAT_PAUSE_S | seconds | How long to wait between two of those messages.
FLEETCTL_HEARTBEAT_PAGE_TO || Who is told when an agent doesn’t answer. Empty: only the log.
`;

// {group, section, unit, says} of each name, in the order of the page.
export const NAMES = new Map();
export const GROUPS = [];
{
  let group = '', section = '';
  for(const line of TEXT.split('\n')){
    if(!line || line[0] === '#') continue;
    if(line[0] === '=') GROUPS.push(group = line.slice(2));
    else if(line[0] === '-') section = line.slice(2);
    else { const [names, unit, says] = line.split('|').map((x) => x.trim()); for(const n of names.split(', ')) NAMES.set(n, {group, section, unit, says}); }
  }
}
// A name like DOCS_GIT_NAME stands under the one with <ROW> in it.
const LIKE = [...NAMES.keys()].filter((n) => n.includes('<')).sort((a, b) => b.includes('<NAME>') - a.includes('<NAME>')).map((n) => [new RegExp('^' + n.replace(/<\w+>/, '[A-Z][A-Z0-9_]*') + '$'), n]);
export const about = (name) => NAMES.get(name) || NAMES.get((LIKE.find(([re]) => re.test(name)) || [])[1]) || {group: 'The broker itself', section: 'Other', unit: '', says: ''};

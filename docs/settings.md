# All settings

Every environment variable the broker's code reads, with its default and what it does. Set them in
`config/settings.json` ([the file of the Settings page](configuration.md#the-settings-page-and-its-file)), `config/site.conf`,
the `settings` section of `broker.yaml`, or the real environment
([configuration.md](configuration.md) explains which wins). Secrets only ever go in the environment.

Most people need the first few sections. Everything from [Other built-in rows](#other-built-in-rows) down
belongs to features that are off by default, and several were built for the original deployment.

Variables the broker only passes through to workers (`PATH`, `HOME`, `LANG`, `TMPDIR` and so on) aren't listed.
Harness-owned runtime variables such as `HERMES_HOME` are not operator settings either.
Flags count as on for `1`, `true`, `yes` or `on`, unless the row says otherwise.
For reload classification see [the reload inventory](#runtime-settings-and-reload-inventory) at the end of this page.
Runtime policy in `broker.yaml` settings applies on SIGHUP, overriding startup environment defaults.
Removing an entry restores its startup value. Bootstrap paths, ports and identities still require restart.

## Process and files

| Variable | Default | Meaning |
|---|---|---|
| `PORT` | `8787` | Port the broker listens on. Compose passes it on too: `PORT=8788 docker compose up -d`. |
| `BIND_HOST` | `127.0.0.1` | IPv4 address the broker listens on. Any other value logs a warning at startup, because by default the dashboard has no login: put a firewall or an authenticating proxy in front ([security.md](security.md#what-comes-in)). `0.0.0.0` is every interface; empty means the default. Compose does not pass it on. |
| `CONCURRENCY` | `5` | Most active turns at once. Positive integer; SIGHUP resizes the existing gate. Growth wakes waiters immediately; shrink never kills holders. |
| `BROKER_CONFIG_DIR` | unset in source; `/etc/eph-broker` in the RPM service | Bootstrap root for site JSON, broker config and `site.conf`, not prompts or approvals. Set in the process environment, not in the file it selects. Existing sites are never overwritten or filled in by upgrades. |
| `CONFIG_DIR` | `BROKER_CONFIG_DIR`, else `config/` next to `app.py` | Legacy override for site JSON, broker config and `site.conf`; does not move prompts or approvals. |
| `PROMPTS_DIR` | `prompts/` next to `app.py` | Explicit override for rendered worker prompts, independent of site config. Missing override files never fall back to the package. When unset, startup warns once if a stale `prompts/` copy sits in the site config directory. |
| `APPROVED_PROMPTS` | `approved-prompts.json` next to `app.py` | Explicit override for signed prompt hashes. Startup warns once with keys whose override hashes differ from the package (including missing or extra keys). The sha256 gate still refuses missing or mismatched approvals. |
| `APPROVED_OWN_PROMPTS` | `approved-own-prompts.json` beside the file of `APPROVED_PROMPTS` | The signatures of the instructions that were written on the Settings page. `eph-broker sign` writes it, the broker only reads it. Keep it where the user of the service has no right to write ([prompts.md](prompts.md#instructions-written-on-the-page)). |
| `BROKER_CONFIG` | `CONFIG_DIR/broker.yaml`, else `CONFIG_DIR/broker.json` if it exists | The optional single config file. YAML takes precedence when both exist. An explicit path that doesn't exist stops the broker. |
| `BROKER_SITE_ENV` | `CONFIG_DIR/site.conf`, else `CONFIG_DIR/site.env` if only that exists | The settings file. `site.env` is its old name, still read so existing installs keep working; when both exist `site.conf` wins and startup warns that `site.env` is ignored. An explicit path that doesn't exist stops the broker. |
| `BROKER_PROVENANCE_PATH` | `CONFIG_DIR/provenance.json` | Which accounts are agents ([configuration.md](configuration.md#who-counts-as-an-agent)). |
| `BROKER_PROVENANCE_NEUTRAL` | unset | `1` lets the broker start without a provenance file, with only built-in agent names. |
| `ROUTES_PATH` | `CONFIG_DIR/routes.json` | Your own agent types ([routes.md](routes.md)). |
| `ROUTE_WORKDIR_ALLOWLIST` | unset | Colon list of directories a `read` row in routes.json may run in as its `workdir`, loading that directory's own project settings ([routes.md](routes.md#running-in-an-agents-home-directory)). Unset: none. |
| `ROUTING_OVERRIDES_FILE` | `CONFIG_DIR/routing-overrides.json` | Atomic, last-good dashboard routing overrides. |
| `REPO_COMPANIONS_FILE` | `CONFIG_DIR/repo-companions.json` | Optional per-code-repo read-only source checkouts. Re-read on each cut; an explicit missing file refuses the run. See [configuration.md](configuration.md#companion-source-repositories). |
| `EVENTS_LOG` | `$TMPDIR/eph-broker/events.jsonl` | Every accepted event, one JSON line each. Its directory also holds the state files below. Only the broker's own user can read it (mode 0600). |
| `EVENTS_LOG_MAX_BYTES` | `52428800` | Size at which the events log is renamed to `events.jsonl.1`, replacing the previous one, and a new file starts. `0` never rotates. |
| `COMPLETED_PATH` | `completed.json` next to `EVENTS_LOG` | Where older versions listed the tickets that finished a run; imported once. Its directory is where the journal goes by default (next row). |
| `BROKER_STATE_PATH` | `broker-state.sqlite3` beside an explicit `COMPLETED_PATH` | Private local journal for durable drain, FIFO intake and scheduler state. Without either path drain control returns 503. See [drain.md](drain.md). |
| `BROKER_DRAIN_ON_NEW_JOURNAL` | off | Startup-only bootstrap for a logically uninitialized journal. Commits initial drain with its schema before scheduling/listeners. Accepts `1/true/yes/on` or `0/false/no/off`, case-insensitive with surrounding whitespace ignored; unset is off, any other value (including empty) refuses startup. Enabled without durable storage also refuses startup. Existing journals retain their drain state, including implicit false when absent. See [drain.md](drain.md#starting-with-a-new-journal). |
| `BROKER_RESTART_BUTTON` | `auto` | Whether the Settings page may restart the broker. `auto`: only when systemd starts it again after it left. `on`: always, for a container with a restart policy or another service manager, which the broker can't check. `off`: never, the page shows the command instead. Set it on the host. Restart required. See [operations.md](operations.md#restarting-from-the-settings-page). |
| `MAX_COMPLETED` | `2000` | How many finished subjects are remembered. |
| `PENDING_MAX_AGE` | `3600` | Seconds. Legacy JSON pending entries older than this are dropped during import. Journaled pending work has no age expiry. |
| `WORKTREES_ROOT` | `$TMPDIR/eph-broker-worktrees` | Where worktrees for rows without their own base go. Its `t` folder holds the temp folder (`TMPDIR`) of every run; when this is unset, that is `~/.cache/ew/t` instead, never `/tmp`. Keep the path short, because Unix socket paths are limited to 108 bytes. One broker per root: only the first one cleans up leftovers at startup. |
| `WORKER_READ_WRAPPER` | unset (no grant) | Bare name of a read-only script of yours that code, general and mail workers may run with any arguments, for example `read-tools.sh` for looking things up in a shared memory. The broker ships none and can't check it, so the script itself must refuse writes. Put it next to `BROKER_MCP_SH` or on the workers' `PATH`; a worker that is granted it and can't find it raises an alert. Workers are only told about it if your prompt modules mention it. A path, shell syntax, a shell or command runner, a command on the deny list or a write wrapper is logged as an error and grants nothing. On Codex the grant also turns on network for those workers. Hermes and Codex check file paths inside a JSON argument more strictly for names other than `mcp-ro.sh`. Restart required. |
| `WORKER_ENV_PASSTHROUGH` | unset | Comma list of extra environment variable names a worker keeps from the broker env, on top of the fixed allowlist. Names containing `TOKEN`, `SECRET`, `KEY` or `PASSWORD` are refused. File edits apply on SIGHUP. |
| `WORKER_SANDBOX` | `bwrap` | Bubblewrap OS boundary for every worker harness. Missing bwrap or an unknown value refuses startup; `off` explicitly disables isolation. File edits apply on SIGHUP to future launches; invalid modes or unavailable bwrap retain the old setting. See [security.md](security.md#os-boundary-on-by-default). |
| `WORKER_SANDBOX_EXTRA_RO` | unset | Colon-separated absolute paths to bind read-only (also accepts `~`). Cannot restore host `/proc` or `/dev`. |
| `WORKER_SANDBOX_HIDE` | unset | Colon-separated absolute paths to hide in addition to the default secret paths. Hides always win; files become empty read-only files, directories empty tmpfs mounts. Include any external systemd env-file directory and sibling secrets. |
| `WORKER_SANDBOX_SECRET_ROOTS` | unset | Colon-separated absolute directories (`~` accepted) to search, four levels deep, for files on the secret-file list, which the sandbox then hides. The home directory and the worker's base checkout are always searched. Name the directories that hold bot env files. See [security.md](security.md#os-boundary-on-by-default). |
| `EXTRA_SECRET_FILE_GLOBS` | `[]` | JSON list of extra file globs workers may not read, added to the built-in secret-file deny list on every harness, e.g. `["//**/example-signing.key", "//srv/example-keys/**"]`. It only adds; to let workers read a harmless file the list matches, use `EPH_GATE_NONSECRET_PATHS`. Each glob starts with `//` (the filesystem root); `*`, `**` and `?` are the only wildcards. End a directory with `/**`. Startup is refused for anything that is not a JSON list (an empty value included), and for an entry that is not a string, does not start with `//`, has an empty, `.` or `..` path component, or holds a comma, space, parenthesis, bracket, brace, backslash or control character. Restart after changing it. See [security.md](security.md#os-boundary-on-by-default). |
| `WORKER_COMMANDS_UNBLOCKED` | unset | Comma list of commands to take off the built-in deny list of every worker that has a shell, for example `rm,git checkout`. See [Unblocking a command](configuration.md#unblocking-a-command). An unknown name refuses startup. Restart required. |
| `WORKER_KEEP_REPO_INSTRUCTIONS` | off | `1` leaves root `CLAUDE.md`, `AGENTS.md` and `*-AGENT.md` in the worker checkout instead of moving them to read-only copies ([prompts.md](prompts.md#charter-free-worktrees)). Restart required. |
| `WORKER_MCP_SSH_CONFIG` | `~/.ssh/config` | Broker user's SSH config for MCP-granted workers. The managed launcher uses `ssh -F` with this file, or `/dev/null` when absent. Absolute path, `~` accepted. |
| `WORKER_MCP_SSH_CONTROL_BASE` | `/tmp` | Existing absolute parent directory (`~` accepted) for broker-owned per-worker `eph-ssh-*` directories, mode `0700`. Independent of `TMPDIR`. Keep this path short: the expanded socket path (40-byte `%C` hash), OpenSSH's temporary suffix and terminating NUL must fit in 104 bytes. An unavailable or overlong location disables multiplexing (`ControlMaster=no`, `ControlPath=none`), without removing SSH/resolver binds or network access. |
| `WORKER_MCP_SSH_FILES` | `known_hosts`, `id_ed25519`, `id_rsa` beside that config | Colon-separated individual files to bind read-only for MCP-granted workers. Set this to the actual known-hosts, identity, certificate and Include files your SSH config needs. Missing files are skipped. Directories, `.env`, `.*-env`, and broker config/env files are refused, including symlink targets. |
| `WORKER_MCP_RESOLVER_FILES` | `/etc/resolv.conf:/etc/hosts:/etc/nsswitch.conf` | Colon-separated resolver files restored read-only for MCP-granted workers, including symlink targets under private `/tmp`. Same file restrictions as `WORKER_MCP_SSH_FILES`. |
| `WORKER_MCP_SERVER_PATHS` | unset (none) | JSON object, row name to what that row's MCP servers may use in the sandbox: `read` lists files, `write` lists folders. Example: `{"inbox": {"read": ["/srv/mail-login/client.json"], "write": ["/srv/mail-login/accounts"]}}`. Bound into that row's launches only, and only when they load an MCP config file. Absolute paths, `~` accepted, all must exist. Refused: anything in a hidden folder, and a folder that holds the home directory, the worktree or the broker's own code or state. A bad entry stops only its row; text that isn't such an object stops every row that loads an MCP config file. See [security.md](security.md#mcp-configs-and-the-files-a-server-needs). |
| `SESSION_ARCHIVE_DIR` | unset (off) | Absolute folder (`~` accepted) where the broker saves the session of each Codex and Hermes worker before it deletes the worker's private home. See [worker-runtime.md](worker-runtime.md#saved-sessions). Restart required. |
| `TURN_CAPTURE_DIR` | `turn-captures/` next to `EVENTS_LOG` | Size-capped stdout and stderr of failed turns, for debugging. Off when `EVENTS_LOG` isn't set. |
| `TURN_CAPTURE_KEEP` | `200` | Captures kept. |
| `TURN_CAPTURE_MAX_AGE_S` | 7 days | Captures older than this are removed. |
| `TURN_CAPTURE_MAX_CHARS` | `65536` | Characters kept per stream. |
| `GIT_CONFIG_GLOBAL` | Git's default | Ambient global Git config path. The explicit legacy safe-directory cleanup honors this path and skips `/dev/null`. Spawns and teardown never write global config; broker worktree Git operations disable ambient config separately. |

## Batching and limits

Turn caps and time limits per capability are in `config/constraints.json`, not here.
Per-route `wall_clock_s` overrides are also available in `routes.json` and routing overrides, and `max_turns`, a default
`model`, `repos` and `paused` per row in [routing overrides](routing-overrides.md) or under Settings > Work > Kinds.
See [wall-clock recovery](wall-clock-recovery.md) for cap precedence and recovery settings.

| Variable | Default | Meaning |
|---|---|---|
| `WORKER_AUTO_SALVAGE_ON_WALL_CLOCK` | off | If normal clean-commit publication did not succeed, snapshot killed `code` workers, including new source files, and push an unreviewed WIP branch before teardown. Salvage itself never opens an MR. |
| `WORKER_AUTO_CONTINUE_ON_WALL_CLOCK` | off | With auto-salvage and a durable journal, continue a ticket once from its saved SHA. A second kill alerts the owner instead. |
| `WORKER_SALVAGE_EXCLUDE_GLOBS` | `scratch/**,*/scratch/**,.scratch/**,*/.scratch/**,tmp/**,*/tmp/**,.env,*/.env,.env.*,*/.env.*,.*-env,*/.*-env` | Comma-separated, case-sensitive repo-relative globs for new salvage paths, including staged additions. Defaults exclude scratch directories and secret-looking files at any depth. Tracked edits/deletions are preserved regardless of these globs. Empty includes all new paths except broker metadata and root charters. |
| `WIP_INCLUDE_UNTRACKED` | on | Turn-cap WIP saves also commit new files the worker never `git add`ed, as long as git does not ignore them (`git ls-files --others --exclude-standard`). Root charters and `.eph/` are never included; `WORKER_SALVAGE_EXCLUDE_GLOBS` matches and nested repositories are skipped. Set `0` to commit tracked edits and already-staged files only. |
| `WIP_UNTRACKED_MAX_BYTES` | `1048576` | Per-file size cap for those new files. A larger file is left out. Set `0` for no cap. |

New files a turn-cap WIP save leaves out (over the size cap, matched by an exclude glob, or a nested
repository) are named by path and reason in the WIP commit message, the ticket comment and the ops alert,
so the next run and the operator know what is missing. The list is bounded: the first 50 paths, then
"and N more". It names what is missing; it is not a full manifest. The ticket comment and ops alert carry
the list even when no WIP commit is made, for example when the skipped files were the only new work, or
when the worker had already committed everything else. Gitignored files are neither saved nor listed.

`WORKER_SALVAGE_EXCLUDE_GLOBS` replaces the entire default list. Globs use Python `fnmatch` semantics:
`*` also matches `/`, so a root pattern plus its `*/` variant covers every depth. These are generic
precautions, not a secret scanner. Put site-specific exclusions in site configuration. For example,
append `,.pii-store/**,*/.pii-store/**` to the full default list in `broker.json` settings if your
deployment uses that private store. It is not a core default. Both salvage switches remain off by default.

### Inbox run guardrails (Claude Code)

To pause scheduled inbox launches for maintenance without losing wakes, configure
durable storage with `BROKER_STATE_PATH` and enable the existing `POST /drain`
switch. Drain-off resumes held wakes, including after restart. This covers all
accounts and both dispatch policies; see [scheduled inbox wakes](drain.md#scheduled-inbox-wakes).

The `inbox` triage capability defaults to 15 CLI turns and 1800 seconds per
invocation, independent of other rows. Override these with
`max_turns_by_capability.inbox` and `wall_clock_by_capability.inbox`.
`LOCAL_WALL_CLOCK_MULT` does not multiply the inbox time limit. `inbox-chat` and
all other rows retain their existing limits.

Each account in `inbox-accounts.json` (or `broker.yaml`'s `inbox-accounts`
section) accepts `batch_size`: an integer from 1 to 6, default `3` unseen
messages per run. The runtime brief tightens the signed prompt's six-message
ceiling, using batches of at most three. Stricter account posture still wins.
After one bounded pass the worker exits; remaining mail waits for the next
scheduled wake, rather than draining the backlog through warm forwards.
This is a model work bound, not a guarantee that arbitrary mail fits the turn
or time limit; those hard limits remain in force. Account changes apply on
broker restart.

`constraints.inbox_suppress_progress_caps` defaults to `true` (SIGHUP reload).
A turn or wall-clock cap still produces a truthful `blocked` receipt, but no
ops alert when the broker verifies distinct new ledger IDs since spawn.
Set it to `false` to alert on every cap as before. The broker reads the account's
JSONL ledger before and after the run, accepting string `id`, `gmail_id` or
`message_id` fields. Duplicate IDs, verdict/timestamp-only edits, removed IDs,
unreadable files and malformed/unknown records cannot establish progress and
still alert. Missing files start empty. No message contents or IDs are sent to
ops for this check. Usage ceilings, upstream errors and ordinary blocked
results still alert, even when mail was processed.

Terminal inbox runs do not advertise idle or accept another warm turn. During
cleanup the worker thread is still alive even after its `done` flag is set,
avoiding a false dead-thread FORCE-CLOSE. Both self-settle and real force-close
leave `gmail:*` keys eligible for the next wake, never completed-deduped.

`inbox_max_input_tokens` (default `3000000`) and `inbox_max_cost_usd` (default `2.0`)
are positive per-worker-run ceilings in the constraints section of
`config/constraints.json` or `broker.yaml`. Send SIGHUP to apply changes. Usage is
cumulative across forwards, retries and session rotation. Input includes uncached
input, cache reads and cache creation, not output tokens or context-window size.
The broker polls CC stream-json usage once a second, without needing dashboard
streaming. Dollar cost is computed by the broker from token usage and
`constraints.model_prices`, never CC's `total_cost_usd` or default Claude rates.
CC's wrapper-priced `--max-budget-usd` is not passed, including on local routes.
The broker kills paid invocations when their table-priced usage reaches the cap.
Limits can overshoot by an in-flight API response and polling delay.

`model_prices` maps exact launch and observed model ids (including backend remapping,
fallbacks and CC's internal routing) to USD per million tokens for all four fields: `input_tokens`,
`output_tokens`, `cache_read_input_tokens`, `cache_creation_input_tokens`.
Each rate must be finite and nonnegative. Configure all four as `0` for a free
local endpoint. There is no implicit free-local policy or default rate: a missing
launch model entry raises a clear error naming the model before the CLI launches.
Every model observed in assistant messages or the final `modelUsage` breakdown is
also validated. An unconfigured internally selected model raises a named error;
if the CLI is still running, the broker kills and reaps it first.
The `<synthetic>` placeholder needs no price entry when all token counts are zero; nonzero usage raises an error.
The shipped table is an example, not a live provider catalog. Review rates and
add every inbox model you use, including aliases and internally selected tiers,
then send SIGHUP. Existing configs
without a table must add one before inbox triage can run. Stream usage is deduplicated
per request and priced at each request's model rates. Final per-model token counts
fill gaps without double charging streamed usage; counts never decrease for an
identified model. A free launch model cannot make internally routed paid usage free.
For older wrappers without model identities, unattributed tokens use launch-model
rates until a final per-model breakdown is available. Without that breakdown, only
unaccounted aggregate tokens use launch-model rates. Use explicit model pins rather
than aliases that change pricing over time. These estimates are not provider invoices.

The input-token ceiling is a cost proxy, not a context-window limit. It defaults
off for spawn-registry backends with `kind: "local"`, where cumulative context
re-reads do not represent spend, and on for native, cloud and unknown backends.
For a billed local endpoint or a free hosted endpoint, set the per-row
`inbox_input_token_limit` in [routing overrides](routing-overrides.md) to `true`
or `false` respectively. Omit it or use `null` for automatic policy. For example:
`{"rows": {"inbox": {"inbox_input_token_limit": true}}}`.
Automatic policy uses the backend selected for each invocation, including
fallbacks, not the row's original default. Usage telemetry remains cumulative
across all backends even when enforcement is off; a later priced invocation
checks that total. Wall clock, CLI turn caps and the dollar ceiling remain active
regardless of the token policy. No backend credential files are read for this policy.

Previously inbox inherited the raised global 50-turn/1800-second limits (7200
seconds on a local backend with the default multiplier). A turn cap emits a CLI
error wrapper, not the worker's final envelope; SIGKILL can stop mid-tool-use with
no wrapper at all. Asking that capped session for JSON cannot guarantee recovery.
Inbox now ends on a turn, time or usage limit with a broker-generated `blocked`
envelope, no further model calls, and a warning to check partially applied mail
and ledger changes. Ordinary parse misses still get one recovery invocation,
limited to one CLI turn and `HARDKILL_REPROMPT_CAP_S` seconds.

Envelope escalations are reserved once per run id before either notification
sink. This is at-most-once notification *attempts*, not guaranteed delivery; a
failed sink or crash after reservation is not retried. Reservations survive
restart when the broker state journal is enabled; otherwise dedupe lasts for the
broker process. Subject rate limits remain separate and do not create duplicate
run escalations or suppression-tail DMs for duplicate calls.

### Batching environment settings

| Variable | Default | Meaning |
|---|---|---|
| `INITIAL_DEFAULT` | `3` | Seconds to collect a burst before a worker starts, when `windows.json` has no entry. |
| `RECEIVE_DEFAULT` | `45` | Seconds a warm worker waits for a follow-up, when `windows.json` has no entry. |
| `INITIAL_WINDOWS`, `RECEIVE_WINDOWS` | `{}` | JSON maps of subject type to seconds (for example `{"vikunja:task": 5}`), on top of the defaults. |
| `TICK` | `1` | Seconds between scheduler passes. |
| `ROW_CONCURRENCY` | unset | Per-row caps, `<row>=<n>,...`. A worker over its row's cap waits in the queue. A cap for `code` also counts `code/ui` and `code/issue`, and with a cap of its own such a row needs a place under both. |
| `DISPATCH_PRIORITY` | `reviews-first` | Pending MR reviews (including reruns) and valid `continue-mr:` fix rounds precede new tickets on the same repo. Repos are served fairly; a capped/debouncing repo does not hold unrelated repos. `fifo` restores strict durable FIFO and FIFO checkout-lock admission. Other values refuse startup. See [configuration.md](configuration.md#dispatch-priority). |
| `DISPATCH_METADATA_WAIT` | `5` | Seconds of grace from lookup start before ordinary admission falls back to unknown-target ordering while eligible same-row metadata is still resolving. Shared row-cap groups share the grace; known follow-ups and other rows can dispatch. `0` disables the grace. Only applies to `reviews-first`. |
| `MAX_SPAWNS_PER_HOUR` | `60` | Warning only: past it, each start logs `BREAKER-WOULD-TRIP`. Nothing is stopped. |
| `WORKER_TRY_LIMIT` | `2` | Failed worker tries in a row after which a Vikunja ticket is no longer dispatched (crash, wall-clock kill, or exit without a result). The stop comments on the ticket, alerts ops and shows under **Needs you** on the dashboard. `/rerun` with `reset_tries` or `try_limit` starts it again. `0` turns the limit off; a bad value logs an error and keeps `2`. Read live. |
| `API_OVERLOAD_RETRY_DELAYS_S` | `120,300,600` | Back-off in seconds when the model API answers 429 or 529. Existing adapters read the live schedule when a retry sequence begins; an in-progress sequence keeps its schedule. Removing the setting restores the startup default. |
| `HARDKILL_REPROMPT_CAP_S` | `60` | Time limit for the one re-prompt after a worker was killed for running too long. A killed review gets no re-prompt: its MR note says "timed out, not reviewed". |
| `WORKER_SILENT_START_S` | `300` | A Claude Code worker that has written no transcript line and no output this many seconds after its launch is stopped and started once more. If the second launch is silent too, it counts as a wall-clock kill. `0` turns this off; do that if your workers keep their transcripts outside `~/.claude/projects`, where the broker can't see them. Hermes and Codex workers are not covered. |
| `LOCAL_WALL_CLOCK_MULT` | `4` | Time limit multiplier for a `local` registry backend. |

## Tracker tickets

| Variable | Default | Meaning |
|---|---|---|
| `BROKER_MCP_SH` | unset | The tracker script ([tracker-script.md](tracker-script.md)). Unset: no tracker ticket can start a worker. |
| `MAX_TICKET_TEXT` | `20000` | Positive integer character cap for rendered ticket text, read at startup. Invalid values log an error and use 20000. Related-task embeds are summarized first. Long descriptions that reach this cap disable label/creator trust, even if their metadata fits before the cut. Labelled tickets with untrusted metadata park with a ticket comment and ops alert instead of using the row default. A matching operator-owned repo model pin still runs on its pin without trusting labels. Ownership checks remain fail-closed for comment respawn and `/rerun`; `/rerun` returns 409 with the cause. Shorten the description or increase the cap and restart, then re-trigger. Duplicate fields and fallback renderings also fail closed; raising the cap does not make those trusted. |
| `VIKUNJA_URL` | unset | API root used by the optional `tools/vikunja_bridge.py` tracker bridge. Required when using that bridge. The Settings page also reads labels and people from it. |
| `VIKUNJA_TOKEN` | unset | Token used by that bridge and for those two lists. Required, secret: provision only through the environment. |
| `TICKET_URL_TEMPLATE` | unset | Ticket link, `{}` is the id. Unset: plain `#<id>`. |
| `DASH_INSTANCE_NAME` | unset | Label shown next to the logo on the dashboard. |
| `PARKED_LABEL_ID` | unset | Tracker label id added when a worker returns `blocked`. Its title also belongs in `handoff_parked_labels`. |
| `MR_ROUTINE_OPS_DM` | `0` | `0`: no ops DM for "MR opened" or a quick-tier review PASS when the ticket comment posted (the comment is the record). FAIL/BLOCK, Full-tier PASS, review-skipped, worker errors, ticket-less MRs and a failed comment post still DM. `1`: rollback, DM every MR-opened and verdict. Counts only while `NOTIFY_WHAT` is unset. |
| `COMMENT_RESPAWN_ENABLED` | on | A human comment can restart a ticket whose worker exited ([agent-refire.md](agent-refire.md)). `0` turns it off. |
| `RERUN_CALLER` | `operator` | The name `/rerun` calls are logged and commented as. |
| `MODEL_LABEL_TRUSTED_CREATORS` | unset | Ticket creators whose tickets may get a live-write grant, and whose `hermes` and `codex` labels count. Until there is a [table of models](configuration.md#the-table-of-models), also whose `model:` label may pick a model that is not from Claude. |
| `MODEL_LABEL_ALIASES` | unset | Comma list of `label=model` short names for model labels, for example `fast=my-local`. The model is a backend in `SPAWN_MODELS_JSON` or a native name. Works as `model:fast` and, unless `MODEL_BARE_LABELS` says otherwise, as a bare `fast` label. An entry that is malformed or redefines `opus`, `sonnet`, `haiku` or `claude` is logged and ignored. Restart required. |
| `MODEL_BARE_LABELS` | unset | Which labels name a model without the `model:` prefix. `opus`, `sonnet` and `haiku` always do. Unset: also every alias, and every usable backend in `SPAWN_MODELS_JSON` spelled exactly as there. Set: only the names in this comma list, for when a backend name is also an ordinary label on your tracker. Empty: none besides the native three. Restart required. |
| `MENTION_HANDOFF_ENABLED` | off | A human's mention of the code worker's user in a comment assigns it the ticket. |
| `MENTION_HANDOFF_USER` | `DEV_ASSIGNEE` | The user name to look for in the mention. |
| `MENTION_HANDOFF_UID`, `DEV_VIKUNJA_UID` | unset | The tracker user id to assign. Unset: no hand-off. |
| `MENTION_HANDOFF_PROJECTS` | unset | Comma list of project ids where a mention may hand off. Unset: none. |
| `MENTION_HANDOFF_DEDUP_S` | `300` | Seconds a repeated mention on one ticket is ignored. |

## Webhooks and secrets

The secrets themselves are in [configuration.md](configuration.md#secrets). These variables only rename them.

| Variable | Default | Meaning |
|---|---|---|
| `BROKER_HMAC_MODE` | `enforce` | `/event` signature check: `enforce`, `log` (check and log, accept everything) or `off`. |
| `HMAC_SECRET_ENV` | `BROKER_HMAC_SECRET` | Name of the variable holding the `/event` secret. |
| `BROKER_MAX_BODY` | `1048576` | Largest POST body in bytes; a bigger one gets 413, a bad `Content-Length` gets 400. |
| `GITLAB_WEBHOOK_TOKEN_ENV` | `GITLAB_WEBHOOK_TOKEN` | Name of the variable holding the GitLab webhook token. |
| `GITHUB_WEBHOOK_SECRET_ENV` | `GITHUB_WEBHOOK_SECRET` | Name of the HMAC-SHA256 secret for native `/webhooks/github`; unset secret refuses every delivery. |
| `GITHUB_TOKEN_ENV` | `GITHUB_TOKEN` | Name of the GitHub Issues write token; unset secret skips summary comments. |
| `GITHUB_BOT_LOGIN` | unset | Extra GitHub echo guard for a normal-user bot account (case-insensitive). GitHub Bot senders are always ignored. See [GitHub Issues](github-issues.md). |
| `RERUN_TOKEN_ENV` | `BROKER_RERUN_TOKEN` | Name of the variable holding the `/rerun` token. |
| `GITLAB_MR_TOKEN_ENV` | `GITLAB_MR_TOKEN` | Name of the variable holding the GitLab API token. |
| `GITLAB_ISSUE_TOKEN_ENV` | `GITLAB_ISSUE_TOKEN` | Name of the variable holding the GitLab issue-comment token (optional). |
| `GITLAB_MERGE_TOKEN_ENV` | `GITLAB_MERGE_TOKEN` | Name of the variable holding the merge token (CD and auto-merge). |
| `GITLAB_PUSH_TOKEN_ENV` | `GITLAB_PUSH_TOKEN` | Name of the variable holding the namespace push token ([repo-push-cred.md](repo-push-cred.md)). |
| `CATALOG_REFRESH_TOKEN_ENV` | `BROKER_CATALOG_REFRESH_TOKEN` | Name of the variable holding the `/catalog/refresh` token. |
| `BROKER_OIDC_CLIENT_SECRET_ENV` | `BROKER_OIDC_CLIENT_SECRET` | Name of the variable holding the OpenID Connect client secret. |
| `BROKER_READ_TOKENS` | unset (none) | Comma list of `name=VARIABLE`: tokens that let scripts read `/state`, `/dash`, `/runs/*` and `/fleetctl/status` in `oidc` mode, sent as `Authorization: Bearer`. The variable holds the token, at least 16 characters; an unset or shorter one opens nothing. A malformed list refuses startup in that mode, and in both when `BROKER_ACCESS_TOKENS` is set too. The older name of `BROKER_ACCESS_TOKENS`: both lists count together. |
| `EVENTS_WEBHOOK_SECRET_ENV` | `EVENTS_WEBHOOK_SECRET` | Name of the variable holding the run event signing secret. |
| `NOTIFY_WEBHOOK_SECRET_ENV` | `NOTIFY_WEBHOOK_SECRET` | Name of the variable holding the notification webhook secret. |
| `NOTIFY_SMTP_PASSWORD_ENV` | `NOTIFY_SMTP_PASSWORD` | Name of the variable holding the SMTP password. |

## GitLab and pushes

| Variable | Default | Meaning |
|---|---|---|
| `GITLAB_WEB_URL` | unset | GitLab web root. Unset: no MRs and no repo catalog. |
| `GITLAB_API` | `<GITLAB_WEB_URL>/api/v4` | GitLab API root. |
| `GITLAB_MR_TIMEOUT` | `15` | Seconds per GitLab API call. |
| `BROKER_PUSH_HOSTS` | unset | Comma list of hosts a worker branch may be pushed to, each `host` or `host:port`, always over https. A bare host allows port 443 only. Unset: no pushes. |
| `REPO_CRED_FILE` | `~/.git-credentials` | The credential store the broker pushes with ([repo-push-cred.md](repo-push-cred.md)). |

### Worker commit identity

Workers use bot metadata for both Git author and committer on every harness, including resumed turns.
Broker WIP commits and wiki rebase retries retain the same row identity. This does not change the push
credential, remote, branch permissions or URL checks, and it does not rewrite existing commits.

Replace `<ROW>` below with the routing row key, uppercased with punctuation replaced by underscores:
`code` becomes `CODE`, `infra/general` becomes `INFRA_GENERAL`, and a config row `docs-writer` becomes
`DOCS_WRITER`. The default bot slug is the lowercase row key with punctuation replaced by dashes.

| Variable | Default | Meaning |
|---|---|---|
| `<ROW>_GIT_NAME` | `eph-<row-slug>` | Both `GIT_AUTHOR_NAME` and `GIT_COMMITTER_NAME`. |
| `<ROW>_GIT_EMAIL` | `eph-<row-slug>@noreply.invalid` | Both `GIT_AUTHOR_EMAIL` and `GIT_COMMITTER_EMAIL`. Use a server-approved bot address if push rules require one. |
| `<ROW>_GIT_IDENTITY_ENABLED` | on | Explicit per-row compatibility opt-out. Set off only if the existing push credential/server rules cannot accept bot metadata. Off preserves the previous identity behavior, including host Git config. Invalid boolean/identity values refuse the run, rather than silently using the operator. |
| `CODE_GIT_NAME` | `eph-code` | Code row's Git author and committer name. |
| `CODE_GIT_EMAIL` | `eph-code@noreply.invalid` | Code row's Git author and committer email. |
| `CODE_GIT_IDENTITY_ENABLED` | on | Code row's identity override; same validation and opt-out rules as above. |
| `CODE_ISSUE_GIT_NAME` | that of `code` | Git author and committer name for work on issues. |
| `CODE_ISSUE_GIT_EMAIL` | that of `code` | Git author and committer email for work on issues. |
| `CODE_ISSUE_GIT_IDENTITY_ENABLED` | that of `code` | Identity override for work on issues. |

These settings are operator configuration, not ticket fields. They override ambient, route and backend
identity environment variables. They are read at worker launch; restart after changing a settings file.
For example, `CODE_GIT_NAME=eph-code` and `CODE_GIT_EMAIL=eph-code@example.com` customize the code row.
Git metadata is not authenticated provenance: author names alone must not be used to trust a diff.
After rollout, check `git log -1 --format='%an <%ae> / %cn <%ce>'` and a broker-published feature branch
on your server; a local transport test cannot check server-specific author/email push rules.

## Issue intake

| Variable | Default | Meaning |
|---|---|---|
| `ISSUE_REPO_MAP` | unset | `<source>:<project>=<local path>,...`. Unset: every issue is refused. |
| `ISSUE_AUTHOR_ALLOWLIST` | unset | Users whose new issues may start a worker. For GitHub and GitLab, unless the connection has `authors` of its own in `trackers`; never for a connection you added. Unset: nobody. `GET /health` reports the list the running process uses as `issue_author_allowlist` (sorted, lowercased, `[]` when unset), so a check can confirm an account is not admitted without reading config files that the environment may override. |
| `trackers` | `[]` | More places tickets come from, and people of their own for GitHub and GitLab. A list, so it goes in `settings.json` or as a section of the config file, not in `site.conf` ([trackers.md](trackers.md#add-a-connection)). A wrong one stops the broker. |
| `ISSUE_TRIGGERING_EVENTS` | `issues.opened,issue.opened,issue.open` | Issue events that start work. |
| `GITLAB_ISSUE_SOURCE`, `GITHUB_ISSUE_SOURCE` | `gitlab`, `github` | The event `source` of each issue row. Empty turns the row off. |
| `ISSUE_CODE_TEST_RUNNER` | unset | Test runner for issue workers when `CODE_REPO_RUNNER_SEEDS` has none for the repo. Unset: no test command. |
| `ISSUE_CODE_MR_TARGET_REF` | `main` | Fallback MR target; the repo's own default branch is used when known. |
| `ISSUE_CODE_BRANCH_PREFIX` | `eph/issue` | Branch name prefix. |
| `ISSUE_CODE_WORKTREE_BASE` | `~/.cache/ew/i` | Short root for issue worktrees; keep overrides short. Nested paths such as pytest `tmp_path` can still exceed AF_UNIX limits. |
| `ISSUE_CODE_BACKEND` | unset | Default registry backend for issue workers. Unset: `FLEET_MODEL_SH` decides. |
| `ISSUE_CODE_ZBUS_ENV` | unset | Chat identity file handed to the worker (zbus only). |

## Code worker

`CODE_REPO`, `CODE_REPO_PATH`, `ISSUE_CODE_REPO` and `ISSUE_CODE_REPO_PATH` are unused for tracker
code tickets: they are not fallback repositories. A tracker ticket must name a `repo:` token (unless the
explicitly enabled experimental repo-inference flow resolves it). GitLab/GitHub issues use `ISSUE_REPO_MAP`.
These four retired variables are no longer read, even when set. MR-note iterations also resolve through
`ISSUE_REPO_MAP`; `routes.json` code rows use their configured repo. Infra and general rows retain their
own separate repo settings.

| Variable | Default | Meaning |
|---|---|---|
| `CODE_ROW_LABEL` | `eph:code-change` | Label that starts the code row. Empty turns that trigger off. |
| `DEV_ASSIGNEE` | `eph-code` | Assignee that starts the code row. Empty turns that trigger off. |
| `CODE_REPO_ALLOWLIST` | unset | Colon list of repo paths it may work in. Unset: none. |
| `CODE_REPO_RUNNER_SEEDS` | unset | Test runner per repo, `<path>=<runner>,...` (`repo-test` runs the repo's own `./run-tests.sh`). The key must be the repo's real absolute path: a key on a path that does not exist as a directory never applies (the broker warns at startup and the repo falls through to the route default `CODE_TEST_RUNNER`). |
| `CONTINUE_MR_PREFIXES` | `eph/` | Colon list of branch prefixes a `continue-mr:` line may name. Each must end in `/`. Empty: nothing can be continued. |
| `TURN_CAP_PUBLISH_CLEAN_COMMIT` | `1` | Across all harnesses, publish a clean commit ahead of the cut through normal MR/review gates on any stop, including a wall-clock kill, turn cap, crash or lost result envelope. Clean excludes uncommitted tracked/staged changes, but ignores never-staged untracked files (including test scratch). Only committed HEAD is pushed. `0`: restore WIP-only recovery for unsuccessful runs. The historical flag name now covers all stop reasons; requires restart. |
| `WORKER_SAVE_COMMITS_ON_FAILURE` | `1` | Before removing an unsuccessful write worker's worktree, if normal publication did not succeed, push existing commits ahead of its cut to a separate ticket WIP branch and comment with branch/SHA links. Never stages or commits edits. `0`: disable this fallback recovery. Applies to all harnesses, including hard-kills, crashes, parse misses and failed publishes. |
| `CODE_REPO_RUNNERS` | unset | Same format; overrides the seeds per path. |
| `CODE_TEST_RUNNER` | `pytest` | Runner for a repo that's in neither map. |
| `EPH_GATE_TEST_ENV_ALLOW` | unset | Comma list of extra reviewed, exact environment names allowed before a code worker's granted test runner on hermes/Codex, on top of the benign defaults ([hermes.md](hermes.md#test-runner-environment-assignments-hermes-and-codex)). No wildcard patterns. Values remain confined. |
| `EPH_GATE_TEST_COMMANDS` | `{}` | JSON object of absolute repo path to a list of extra test commands for code workers with the `repo-test` runner on hermes/Codex ([hermes.md](hermes.md#extra-test-commands-per-repo-hermes-and-codex)). Exact scripts, arguments and environment values. A malformed value refuses the turn. |
| `EPH_GATE_GIT_HISTORY_FORMS` | `["git diff", "git log", "git show"]` | JSON list selecting parsed read-only Git history families on every Hermes/Codex row. `[]` disables the extension. Unknown families refuse the turn. Path, secret and helper floors cannot be disabled ([hermes.md](hermes.md#read-only-git-history-hermes-and-codex)). |
| `GIT_EXTERNAL_DIFF` | unset | Runtime Git helper selector, not a broker setting. Eph-gate requires explicit `--no-ext-diff --no-textconv` for history inspection when this is present. |
| `CODE_TEST_DEPS_CONFIG` | unset | Operator-owned JSON map of absolute repo paths to Python package requirements. Mapped repos use the `venv` runner; the broker provisions `<repo>/.venv` before starting them. Setup failures are verification gaps, not pre-start refusals. |
| `CODE_MR_TARGET_REF` | `main` | Fallback MR target; the repo's own default branch is used when known. |
| `CODE_BRANCH_PREFIX` | `eph/code-change` | Branch name prefix. |
| `CODE_WORKTREE_BASE` | `~/.cache/ew/c` | Short root for code worktrees. The worker's `TMPDIR` is elsewhere, see `WORKTREES_ROOT`. Keep overrides short; nested paths such as pytest `tmp_path` can still exceed AF_UNIX limits. |
| `WORKER_ANSIBLE_TEMP_PREFIX` | `ansible-` | Directory-name prefix for private Ansible scratch inside a code worker's `TMPDIR` when its resolved runner is `ansible-syntax` (including `infra/general`). Must start with a letter, digit, `_` or `-` and contain only letters, digits, `_`, `-` or `.`. Both `ANSIBLE_LOCAL_TEMP` and `ANSIBLE_REMOTE_TEMP` point there, overriding inherited settings. Created before launch, reused on resume and removed with worker scratch at exit. Uses the existing scratch bind; no additional sandbox write access. |
| `CODE_AGENT` | `code-worker` | Agent name passed to `FLEET_MODEL_SH`. |
| `CODE_CHANGE_BACKEND` | unset | Default registry backend. Unset: `FLEET_MODEL_SH` decides. |
| `CODE_NONCLAUDE_OK` | off | Lets a code worker run on a non-Anthropic backend or on hermes. |
| `CODE_BROWSER_MCP_CONFIG` | unset | Isolated, validated Playwright stdio MCP config for the `code/ui` row only. Unset parks UI tickets with a waiting-on-you note and parked label before launch; other code/issue rows never inherit it. Invalid files still fail closed. |
| `CODE_JUDGED_BASH_ENABLED` | off | Opt into adjudicated code shell calls instead of the legacy allowlist. See the same-UID security tradeoffs in [security-residual-same-uid.md](security-residual-same-uid.md). |
| `CODE_PORTCULLIS_HOOK` | unset | Hook command for code shell adjudication on Claude Code and Codex. Codex keeps its mechanical floors and additionally requires an explicit hook allow. Set together with the gate directory; missing/invalid configuration retains the legacy allowlist, but release canaries refuse it. |
| `CODE_PORTCULLIS_GATE_DIR` | unset | Absolute worker-only gate state directory, armed with `mode=enforce` and `full=on`; required with the hook. |
| `CODE_PORTCULLIS_ADDRESS` | unset | Opt in to a Portcullis 0.3 server for code and infra workers: `unix:/absolute/socket`. Replaces the hook and gate directory above, which are then not read. A bad value refuses the spawn. See [Portcullis 0.3](configuration.md#portcullis-03). |
| `CODE_PORTCULLIS_BIN` | `/opt/portcullis/venv/bin/portcullis` | Absolute path of the `portcullis` command for that server. It must be an executable file. |
| `CODE_FLOOR_JUDGED` | unset | Comma list of deny-floor commands that a Portcullis 0.3 server judges instead of the broker, for example `rm,git-diff-log`. Counts only on turns whose shell calls go to that server; every other turn keeps the whole floor. An unknown name refuses the spawn. See [Letting 0.3 judge part of the floor](configuration.md#letting-03-judge-part-of-the-floor). |
| `CODE_FLOOR_RUN_ONLY` | unset | Comma list of deny-floor commands that stay forbidden but may be named in a text or a file argument, for example `git push,sudo`. Same turns and same check of the names. |
| `CODE_ZBUS_ENV` | unset | Chat identity file handed to the worker (zbus only). |

### UI code worker

The `code/ui` row matches before generic code labels/assignees. It reuses the signed `code/change-proposer`
prompt and code capability, shares the code repo allowlist and per-repo runner maps, and publishes only a
feature-branch MR for human review. Its harness is fixed to `cc`, never `CODE_CHANGE_ADAPTER`; there is no
`CODE_UI_ADAPTER` setting. Non-cc harness overrides/choices are refused. See
[The code worker's browser](configuration.md#the-code-workers-browser).

Agent handoffs work when the ticket has both the exact UI label and the code assignee (`DEV_ASSIGNEE`).
The UI label alone does not admit an agent handoff, and events still drop while a worker runs on the subject.

| Variable | Default | Meaning |
|---|---|---|
| `CODE_UI_ROW_LABEL` | `eph:code-ui` | Exact label that selects the browser-required row. Assignees do not match. Empty disables it. |
| `CODE_UI_TEST_RUNNER` | `pytest` | Fallback runner key when the repo is in neither shared runner map. |
| `CODE_UI_ZBUS_ENV` | unset | UI worker chat identity file (zbus only). |
| `CODE_UI_BACKEND` | unset | Independent backend default; unset follows `FLEET_MODEL_SH`. |
| `CODE_UI_PIN` | `false` | Hard pin for model/backend choices, like `CODE_CHANGE_PIN`; the harness is always fixed to cc. |
| `CODE_UI_BRANCH_PREFIX` | `eph/code-change` | Feature-branch namespace, never a direct push to main. |
| `CODE_UI_MR_TARGET_REF` | `main` | Fallback MR target; the repo's own default branch wins when known. |
| `CODE_UI_WORKTREE_BASE` | `~/.cache/ew/c` | Short worktree root for UI code workers. |

## General worker

| Variable | Default | Meaning |
|---|---|---|
| `FLEET_ASSIGNEE`, `GENERAL_ROW_LABEL` | `eph`, `eph:general` | The assignee and label that start it. Empty turns that trigger off. |
| `GENERAL_REPO_ALLOWLIST` | unset | Colon list of repo paths it may work in. Unset: none. |
| `GENERAL_REPO`, `GENERAL_REPO_PATH` | unset | Its default repo when the ticket has no `repo:` line. Must be on the allowlist. |
| `GENERAL_MCP_CONFIG` | `~/.config/eph-broker/general-mcp.json` | The only MCP config it loads. Missing: it refuses to start. |
| `GENERAL_SETTING_SOURCES` | `user` | Which Claude Code settings it loads; empty loads none ([configuration.md](configuration.md#the-general-worker)). |
| `GENERAL_MR_TARGET_REF` | `main` | Fallback MR target. |
| `GENERAL_BRANCH_PREFIX` | `eph/general` | Branch name prefix. |
| `GENERAL_WORKTREE_BASE` | `~/.cache/eph-general-worktrees` | Where its worktrees go. |
| `GENERAL_AGENT` | `general-worker` | Agent name passed to `FLEET_MODEL_SH`. |
| `GENERAL_BACKEND` | unset | Default registry backend, overridable by ticket model labels. |
| `GENERAL_ZBUS_ENV` | unset | Chat identity file handed to the worker (zbus only). |

## MR comment iteration

Enable GitLab **Comments** events on the same authenticated `/webhooks/gitlab` hook used for issues.
An accepted note starts the existing code worker on the MR source branch. Notes arriving while it is live
are forwarded to that worker. The broker pushes follow-up commits onto the same branch, posts a marked
summary note, and requests a new review at the pushed SHA. It opens no new MR and never merges.

| Variable | Default | Meaning |
|---|---|---|
| `MR_NOTE_AUTHOR_ALLOWLIST` | empty (off) | Comma-separated GitLab usernames allowed to request follow-ups, case-insensitive. Separate from `ISSUE_AUTHOR_ALLOWLIST`. |
| `MR_ITERATION_MAX` | `3` | Maximum distinct accepted notes per project/MR, including warm forwards. The fourth note is ignored by default. Zero, negative or invalid values disable intake. Delivery retries of the same note ID do not consume another slot. Receipts survive restart with `BROKER_STATE_PATH`; without a journal they are in memory only. |
| `CD_WORKER_BRANCH_PREFIX` | `eph/` | Reused branch filter. Only valid `eph/*` branches under this prefix qualify; the MR target ref never qualifies. No dependency on `CD_ENABLED`. |

The project must have a local repo in `ISSUE_REPO_MAP` (`gitlab:group/project`), just like GitLab issues.
Notes cannot select a local path, branch, runner or tool grant. System notes, issue/commit notes, edited
notes, closed MRs, fork MRs, broker-marked notes and non-allowlisted authors are acknowledged with 200 and
ignored. A stale head pin, missing branch or non-fast-forward push fails closed. A re-review waits for any
older reviewer to close, using the existing durable re-review queue; the latest queued head wins.

The broker records the originating ticket ID by project/MR when publishing a code worker's `mr.opened`
event. That binding survives restart with `BROKER_STATE_PATH` (process-local without a journal). Iteration
and re-review workers use it to fetch the current ticket text; editable notes and MR descriptions cannot
change the binding. Notes also carry the MR title and description as context, including ticket-less MRs.

## MR reviewer

| Variable | Default | Meaning |
|---|---|---|
| `MR_REVIEW_ROW_SOURCE` | `mr` | Event source of the reviewer row. Empty turns review off. |
| `MR_REVIEW_REPO` | unset | Default repo; the MR's own repo wins. |
| `MR_REVIEW_WORKTREE_BASE` | `~/.cache/eph-mr-worktrees` | Where review checkouts go. |
| `MR_REVIEW_AGENT` | `mr-reviewer` | Agent name passed to `FLEET_MODEL_SH`. |
| `MR_REVIEWER_MODEL`, `MR_REVIEWER_BACKEND`, `MR_REVIEW_ADAPTER` | unset, unset, `cc` | The reviewer's model pin, backend default and harness default (`cc`, `hermes` or `codex`; [configuration.md](configuration.md#choosing-the-reviewers-model)). A model pin overrides every review tier. |
| `MR_REVIEW_QUICK_MODEL`, `MR_REVIEW_QUICK_MODEL_CODEX` | `haiku`, unset | Quick-tier reviewer model; the codex one is used instead on the Codex harness. |
| `MR_REVIEW_STANDARD_MODEL` | unset | Standard-tier reviewer model; unset keeps the row's existing resolution. |
| `MR_REVIEW_FULL_MODEL` | `opus` | Full-tier reviewer model. |
| `MR_REVIEW_QUICK_PATHS` | `README`, `LICENSE`, `CHANGELOG`, `CONTRIBUTING`, `COPYING` and `NOTICE` files, bare or ending in `.md`, `.txt` or `.rst`, plus files with those endings under a `docs/` or `doc/` directory | Comma globs; a quick-tier diff's changed paths must ALL match one (narrow prose-extension allowlist; add-only). |
| `MR_REVIEW_QUICK_EXCLUDE_PATHS` | `tests/*,*/tests/*,.*/*,*/.*/*,CMakeLists.txt,*/CMakeLists.txt,*copilot-instructions*,charters/*,agents/*,*/agents/*,modules/*,*/modules/*,scopes/*,*/scopes/*,skills/*,*/skills/*` | Comma globs; a path matching one of these is excluded from the quick allowlist above even if it also matches a quick extension (add-only, site may widen, never narrow). |
| `MR_REVIEW_QUICK_MAX_DIFF_LINES` | `20` | Changed-line ceiling for the quick tier. |
| `MR_REVIEW_FULL_PATHS` | `CLAUDE*.md,AGENTS*.md,FLEET.md,GEMINI.md,.claude/*,*/.claude/*,.codex/*,*/.codex/*,prompts/*,*/prompts/*,SKILL.md,commands/*.md,*/commands/*.md`, plus cd.py's own Full-path glob categories (generic sensitive/deploy categories and any repo-specific one for the MR's own repo), read fresh per review | Comma globs; any changed path matching one forces the full tier. Adds to the default list, unless `MR_REVIEW_FULL_PATHS_REPLACE` is on. |
| `MR_REVIEW_FULL_PATHS_REPLACE` | off | `1` makes `MR_REVIEW_FULL_PATHS` the whole list instead of an addition to the default globs; if that is unset too, the list is empty. cd.py's own categories, `config/cd-tier.json` and the size and file-type rules still apply. Restart required. |
| `MR_PREREQ_OWNERS` | unset | Who runs evidence a sandboxed worker cannot produce (a live eval, held-out rows, a suite that needs gate or network access), per repo: `<ns/name glob>=<owner>,...`, case-insensitive, first match wins. The reviewer brief carries the match as `prereq_owner`, and a reviewer that passes the code but finds only such an evidence gap returns PASS-WITH-PREREQ (`status` pass plus `prereq: {who, what}`). The MR note and ticket comment then read "PASS (prereq: who runs what)", and CD never auto-merges it. Read per review. |
| `MR_PREREQ_DEFAULT_OWNER` | `the gate-holder` | `prereq_owner` for a repo that no `MR_PREREQ_OWNERS` glob matches. |
| `MR_REVIEW_FULL_DIFF_LINES` | `400` | Changed-line floor above which the diff forces the full tier. |
| `MR_REVIEW_SKIP_PATHS` | `STATE.md,TASKS.md,*-archive.md,content/*.md,*/content/*.md` | Additional comma globs unioned with these built-ins. All paths must qualify to skip review; Full rules, Quick exclusions and diff-safety guards still win. |

## Models and backends

CC local-thinking and upstream fail-fast switches are per-row booleans in `routing-overrides.json`:
`cc_disable_thinking_local` and `cc_fail_fast`, both default `true`. See
[local backend compatibility](configuration.md#claude-code-compatibility-with-local-backends).

| Variable | Default | Meaning |
|---|---|---|
| `FLEET_MODEL_SH` | unset | Script that prints a model id or backend name per agent ([configuration.md](configuration.md#models-and-backends)). |
| `NATIVE_FALLBACK_MODEL` | `claude-sonnet-5` | The default model, when the script is unset or fails. With a [table of models](configuration.md#the-table-of-models) it is the name of any model in it, else it must start with `claude-`. |
| `SPAWN_MODELS_JSON` | unset | The backend registry file. |
| `MODEL_SECRETS` | unset | Comma list of the variables that models of the table may use as their key, for example `DEN_LOCAL_TOKEN,OPENROUTER_API_KEY`. Exact names, and never one that holds a secret of the broker or a setting: such a name is left out. Set it on the host. Restart required. |
| `VLLM_CC_ENV` | unset | Env file a `local` backend reads its URL, token and model from, when its entry has no `env`. |
| `CC_PRELOAD_MCP_TOOLS_NONANTHROPIC` | on | Set `ENABLE_TOOL_SEARCH=false` for resolved non-Anthropic Claude Code turns so configured MCP tools load up front. `0` leaves CLI behavior unchanged. Native and first-party Anthropic turns, Hermes and Codex are unchanged. |
| `USAGE_CAP_FALLBACK_ENABLED` | off | Go on with another model when one is used up. Without a table of models only when the Claude account hits its usage limit. |
| `USAGE_CAP_FALLBACK_CHAIN` | unset | Comma list of registry backends to try, in order. With a table of models: the names of any models in it. |
| `USAGE_CAP_RETRY_DELAYS_S` | `300,900,1800,3600` | When a login is used up and no fallback is left, new runs on it wait for its reset. These are the seconds between tries when nobody knows the time of the reset; the last one repeats. Empty: nothing waits, such a run fails. See [configuration.md](configuration.md#when-no-model-is-left). |
| `FLEET_USAGE_FILE` | unset | A JSON usage snapshot (`five_hour_pct`, `seven_day_pct`, ...) you write. At the thresholds below, the Claude attempt is skipped. |
| `USAGE_CAP_FIVE_HOUR_THRESHOLD`, `USAGE_CAP_SEVEN_DAY_THRESHOLD` | `100`, `100` | Percentages of the Claude login for the snapshot check. |
| `CODEX_USAGE_CAP_FIVE_HOUR_THRESHOLD`, `CODEX_USAGE_CAP_SEVEN_DAY_THRESHOLD` | `100`, `100` | The same for the Codex login, 0 to 100. The broker reads its use from what Codex says in each run, so it knows nothing until the first run after a start. Counts only with a table of models. |

## hermes harness

| Variable | Default | Meaning |
|---|---|---|
| `HERMES_BIN` | `~/.local/share/eph-hermes/venv/bin/hermes` | The broker's own hermes install ([hermes.md](hermes.md)). |
| `HERMES_HOME_ROOT` | `~/.cache/eph-hermes-homes` | Where each hermes worker's private config home is created. |
| `EPH_GATE_NONSECRET_PATHS` | `{}` | JSON object of exact catalog `namespace/repo` keys to repo-relative non-secret path globs that workers may read although the secret-file list matches their names. Works on every harness ([hermes.md](hermes.md#non-secret-filename-exceptions)). |
| `CD_ACCEPT_HERMES` | on | `0` goes back to the older CD rule: only a `cc` reviewer's PASS auto-merges. With `CD_REVIEW_HARNESSES` set it only takes `hermes` off that list. |
| `CD_REVIEW_HARNESSES` | `cc,hermes,codex` | The harnesses whose reviewer PASS may auto-merge under CD, a comma list. `none` accepts no review ([cd-deploy-paths.md](cd-deploy-paths.md#which-reviews-count)). |
| `EXEC_GATE` | `deny` | Who judges a general worker's shell and write calls: `deny`, `none`, `exec`, `portcullis` or `portcullis03` ([hermes.md](hermes.md#plugging-in-your-own-exec-gate-general-worker-only)). |
| `EXEC_GATE_COMMAND` | unset | With `exec`: the program that gets each request as JSON on stdin. |
| `EXEC_GATE_PREPARE_COMMAND` | unset (off) | With `exec`: command that sets the gate up for an agent before `fleetctl start` starts it ([contract](fleetctl.md#preparing-the-command-gate)). |
| `EXEC_GATE_PREPARE_ENV` | unset (none) | Comma list of the env names that command may set for the agent. |
| `EXEC_GATE_CLEANUP_COMMAND` | unset (off) | Command that undoes it after `fleetctl stop` or a failed start. |
| `EXEC_GATE_PORTCULLIS_WRAPPER` | unset (required) | With `portcullis`: absolute path of the hook-mode wrapper. |
| `EXEC_GATE_PORTCULLIS_HOOK` | unset (required) | Absolute path of the hook script. |
| `EXEC_GATE_PORTCULLIS_PYTHON` | unset (required) | Absolute path of the hook's interpreter. |
| `EXEC_GATE_PORTCULLIS_DIR` | unset (required) | Absolute gate state directory. |
| `EXEC_GATE_PORTCULLIS_PROJECT_DIR` | `EXEC_GATE_PORTCULLIS_DIR` | Neutral judge policy directory, outside the worker's write root. |
| `EXEC_GATE_PORTCULLIS03_ADDRESS` | unset (required) | With `portcullis03`: the Portcullis 0.3 server, `unix:/absolute/socket`. |
| `EXEC_GATE_PORTCULLIS03_BIN` | `/opt/portcullis/venv/bin/portcullis` | Absolute path of the `portcullis` command. It must be an executable file. |
| `EXEC_GATE_TIMEOUT` | `5.0` | Seconds per gate decision. Not used by `portcullis03`, which always waits up to 30. |
| `EXEC_GATE_INHERIT_ENV` | `TMPDIR,LANG,TZ` | Comma list of env names the gate process may inherit. |
| `EXEC_GATE_PROTECTED_TERMS` | unset | Extra literal names a general terminal command may never mention. |

## Codex harness

| Variable | Default | Meaning |
|---|---|---|
| `<ROW>_ADAPTER` | `cc` | A built-in row's harness: `cc`, `hermes` or `codex` ([configuration.md](configuration.md#choosing-a-rows-harness)). |
| `<ROW>_PIN` | `false` | Explicit hard pin: ignore per-ticket model/harness labels and refuse dashboard rerun model picks. Settings: `ANSIBLE_PIN`, `WIKI_DOCS_PIN`, `INBOX_TRIAGE_PIN`, `INBOX_CHAT_PIN`, `CODE_CHANGE_PIN`, `CODE_UI_PIN`, `ISSUE_CODE_PIN`, `INFRA_PIN`, `INFRA_GENERAL_PIN`, `MR_REVIEWER_PIN`, `GENERAL_PIN`, `TFA_PIN`. `INFRA_GENERAL_PIN` inherits `INFRA_PIN`. Accepts `1/true/yes/on` and `0/false/no/off`; invalid values stop startup. A row's `model_pin` remains pinned regardless. |
| `CODEX_AUTH_FILE` | unset | Absolute path of the Codex login file, symlinked into each worker's home, never read. Unset refuses every Codex worker ([configuration.md](configuration.md#the-codex-harness)). |
| `CODEX_BACKEND` | unset | Registry backend whose `codex` block gives the model when the row's backend has none. |
| `CODEX_BIN` | `codex` | The Codex CLI. |
| `CODEX_ALLOW_PRERELEASE` | off | Allow prerelease Codex CLI versions past the version guard. Stable minimum-version checks still apply. |
| `CODEX_HOME_ROOT` | `~/.cache/eph-codex-homes` | Where each Codex worker's private `CODEX_HOME` is created. |
| `CODEX_REASONING_SUMMARY` | empty | Codex `model_reasoning_summary` for every turn: `auto`, `concise`, `detailed` or `none`. Codex only reports a thought when the model returns a summary, so set this to put thoughts in the live transcript. Empty leaves the key out (Codex's default); any other value refuses every Codex turn with an error naming the knob. Check your model accepts it with one turn before rolling it out. |
| `CODEX_SANDBOX_NETWORK` | off | `1` enables network inside Codex's workspace-write sandbox. An explicit MCP wrapper allow rule also enables it; auto grants and recall-only grants do not. |

A Codex reviewer's PASS counts under CD like any other. `CD_REVIEW_HARNESSES=cc,hermes` leaves Codex out.

## Notifications

Workers with a configured `ZBUS_ENV` may DM fleet bots using `AGENT_DM_RECIPIENTS` (default `*-bot@*`), except `AGENT_DM_DENY` (default `*-driver-bot@*`, deny wins). This does not create bus identities or allow channel posts. The Hermes general arm allows a valid DM before the exec judge; other commands still go through the judge.

| Variable | Default | Meaning |
|---|---|---|
| `NOTIFY_BACKEND` | `log` | `log` (the broker's log only, nothing is sent), `webhook`, `email` or `zbus` ([configuration.md](configuration.md#notifications)). Anything else stops the broker. |
| `NOTIFY_WHAT` | unset | Which messages go to `OPS_HANDLE`: a comma list of `answer`, `failed`, `merge`, `opened`, `passed`, or `none` ([configuration.md](configuration.md#notifications)). Unset: the first three, and the other two while `MR_ROUTINE_OPS_DM` is on. An unknown word stops the broker. |
| `OPS_HANDLE` | unset | Who gets escalations. Unset: they're only logged. |
| `OPERATOR_DM_HANDLE` | unset | Human operator's private bus DM handle for inbox triage notifications, including OTPs. Always added to triage's allowed recipients, independently of `OPS_HANDLE` and `AGENT_DM_RECIPIENTS`. Set this to the human recipient named in your triage prompts. Restart after changing. |
| `AGENT_DM_RECIPIENTS` | `*-bot@*` | Comma-separated handles or `*` globs for workers with `ZBUS_ENV`, plus existing operator recipients. Empty disables bot DMs. No channel posts, absolute paths, chaining or expansion. In the Hermes general arm a valid DM is allowed before the exec judge. Restart after changing. |
| `AGENT_DM_DENY` | `*-driver-bot@*` | Comma-separated handles or `*` globs, validated like `AGENT_DM_RECIPIENTS`. Deny wins over bot and operator allowances in CC and the shared Hermes/Codex gate, including general before its exec judge. Recipients must be lowercase; allow/deny patterns are case-insensitive. Wrapped, substituted and newline/CR-separated bus calls are detected but never granted. The default excludes driver/control bots. Empty removes recipient exclusions, not the single-plain-call restrictions. Restart after changing. |
| `NOTIFY_WEBHOOK_URL` | unset | Where `webhook` posts. `https`, or `http` to localhost. |
| `NOTIFY_SMTP_HOST`, `NOTIFY_SMTP_PORT`, `NOTIFY_SMTP_USER`, `NOTIFY_SMTP_STARTTLS`, `NOTIFY_EMAIL_FROM` | unset, `587`, unset, on, unset | The `email` channel. |
| `NOTIFY_ZBUS`, `NOTIFY_ZBUS_ENV` | unset | The `zbus` chat CLI and its credentials file path. |
| `CD_ANSIBLE_HANDLE`, `INFRA_MR_NOTIFY_HANDLE` | unset | Recipients of the CD deploy hand-off line and of infra-row MR links. |
| `MR_REVIEWER_OF_RECORD` | `the reviewer of record` | Name used in the MR-opened DM to a row's `mr_notify_handle` (e.g. the infra deployer): who the MR is waiting on for review + merge. That DM never tells the handle to merge it themselves; deploy is theirs only after it merges. |

## Run events

| Variable | Default | Meaning |
|---|---|---|
| `EVENTS_WEBHOOK_URL` | unset | Where signed run events go ([events.md](events.md)). Unset: off. |
| `EVENTS_WEBHOOK_KINDS` | all | Comma list of the events to send. An unknown name stops the broker. |

## Merging and deploys

| Variable | Default | Meaning |
|---|---|---|
| `CD_ENABLED` | off | Turns on the CD module ([cd-deploy-paths.md](cd-deploy-paths.md)). |
| `CD_REPO_ALLOWLIST` | unset | Repos (`ns/name`) CD may merge. |
| `CD_MR_AUTHOR` | unset | GitLab user that opens worker MRs. Required for any automatic merge. |
| `CD_WORKER_BRANCH_PREFIX` | `eph/` | Only MRs from branches under this prefix can merge. |
| `AUTO_MERGE_REPOS` | unset | Repos whose worker MRs merge on a green pipeline with no reviewer. |
| `AUTO_MERGE_POLLS`, `AUTO_MERGE_POLL_S` | `12`, `10` | How many times, and how many seconds apart, the pipeline is checked. |
| `CD_RETRY_MAX` | `2000` | FIFO cap on remembered per-MR BLOCK retry/escalation records, not the number of retries per MR. |
| `CD_RETRY_PENDING_TTL_S` | `1800` | Seconds before an undelivered queued re-review expires and escalates. |

`config/deploy-paths.json` also accepts a per-repo `no_deploy_paths` list (default absent, no skipping),
for example `["docs/*", "tests/*", "README*"]`. These are case-sensitive full-path `fnmatch` globs,
including both old and new rename paths. A verified green default-branch pipeline skips its hand-off
only if every path changed since that repo's last successful hand-off matches. Skips are logged with
the full SHA, without DMs or ticket comments, and do not advance the baseline. Unknown baseline (also
after restart), invalid config or an inconclusive compare keeps deploying as before. Hot-reloaded on
SIGHUP; see [CD deploy paths](cd-deploy-paths.md#configdeploy-pathsjson) for comparison safety checks.

## Sign-in

[configuration.md](configuration.md#signing-in-with-openid-connect) has an example. All of these need a restart.

| Variable | Default | Meaning |
|---|---|---|
| `BROKER_AUTH_MODE` | `headers` | Who says which user is asking: `headers` (your proxy, with the headers below) or `oidc` (the broker signs people in itself and ignores those headers). Any other value refuses startup. The other rows count only with `oidc`. |
| `BROKER_OIDC_ISSUER` | unset | The provider's issuer URL, exactly as its discovery document has it. Required. https, except on loopback. |
| `BROKER_OIDC_CLIENT_ID` | unset | The client id. Required. |
| `BROKER_OIDC_PUBLIC_URL` | unset | The broker's address in the browser, `https://host` or `https://host:port` without a path. Required. The redirect URL is this plus `/auth/callback`. |
| `BROKER_OIDC_SCOPES` | `openid profile` | Scopes to ask for, separated by spaces. Must contain `openid`. |
| `BROKER_OIDC_USER_CLAIM` | `preferred_username` | The id token claim with the user name. A sign-in without it is refused. |
| `BROKER_OIDC_GROUPS_CLAIM` | `groups` | The id token claim with the groups, a list or one string. Without it the user has no groups. |
| `BROKER_OIDC_SESSION_MAX_AGE_S` | `43200` | Seconds from sign-in until a session ends. |
| `BROKER_OIDC_SESSIONS_PATH` | `oidc-sessions.json` next to the journal | Where the sessions are kept (mode 0600). Without a journal the default is `eph-broker/` under `XDG_STATE_HOME`. |

## Access rules

Who may see and do what ([configuration.md](configuration.md#access-rules)). Without a rules file the groups below decide.

| Variable | Default | Meaning |
|---|---|---|
| `BROKER_ACCESS_FILE` | `CONFIG_DIR/access.json` | The rules file, read again when it changes. `off`: never look for one, the group settings decide. Elsewhere, give it a folder of its own: [running workers can read it](security.md#access-rules) after an edit when other files lie next to it. |
| `BROKER_ACCESS_ADMIN` | unset | Emergency admin while there are rules: a comma list of `person:NAME` and `group:NAME`. Without rules the same people may use the [settings API](configuration.md#the-settings-api), and nobody else may. A malformed list refuses startup. |
| `BROKER_ACCESS_TOKENS` | unset (none) | Comma list of `name=VARIABLE`: named tokens for scripts, sent as `Authorization: Bearer`. The variable holds the token, at least 16 characters; an unset or shorter one opens nothing. With rules a token can do what the rules for its name say, in both sign-in modes. Without rules it opens the same as `BROKER_READ_TOKENS`, only in `oidc` mode. A malformed list refuses startup, and so does a name that `BROKER_READ_TOKENS` has with another variable, in both modes. |
| `BROKER_PANE_PASS_KEY_ENV` | unset (no passes) | Name of the variable with the key for [terminal passes](agent-directory.md#passes-from-the-broker), at least 32 bytes. Every pane server gets the same key in its config. With an unset or shorter key nobody gets a pass, and the log says so. |

## Live transcripts and the dashboard

| Variable | Default | Meaning |
|---|---|---|
| `BROKER_STREAM_ENABLED` | off (`1` or `true` only) | Live worker transcripts on the dashboard ([configuration.md](configuration.md#live-transcripts)). |
| `CC_SHOW_THINKING_SUMMARIES` | off | Request Claude Code API-side thinking summaries in worker transcripts (`1`, `true`, `yes`, `on`). See [configuration.md](configuration.md#thinking-summaries). |
| `BROKER_STREAM_GROUP` | unset | The group allowed to watch. Required when streaming is on. |
| `BROKER_STREAM_USER_HEADER`, `BROKER_STREAM_GROUPS_HEADER` | unset | Headers your auth proxy sets. Required when streaming is on. |
| `BROKER_STREAM_GROUPS_SEP` | `\|` | Separator in the groups header. |
| `BROKER_STREAM_MAX_S` | `600` | Longest a single stream connection stays open, in seconds. |
| `BROKER_STREAM_MAX` | `CONCURRENCY` | Most streams open at once. |
| `BROKER_STREAM_HISTORY` | `stream-history.jsonl` next to `EVENTS_LOG` | Past sessions you can replay, with each one's ticket title and, once it ends, its model, harness, token total and end time. |
| `BROKER_ACTIONS_ENABLED` | off (`1` or `true` only) | Buttons on the dashboard that act on runs ([configuration.md](configuration.md#dashboard-actions)). |
| `BROKER_ACTIONS_GROUP` | unset | The group allowed to act. Required when actions are on. |
| `BROKER_ACTIONS_PROXY_SECRET_ENV` | `BROKER_ACTIONS_PROXY_SECRET` | Name of the variable holding the secret your proxy adds. Required when actions are on. |
| `BROKER_ACTIONS_PROXY_HEADER` | `X-Broker-Proxy-Secret` | Header that carries the proxy secret. |
| `BROKER_ACTIONS_AUDIT_HANDLE` | unset | Where each action is also sent as a message. |
| `BROKER_STEER_MID_TURN` | on | Deliver dashboard messages at the next main-agent tool call on supported harnesses. `0/false/no/off` waits until the turn boundary. |
| `BROKER_STEER_ROOT` | `steer/` next to `EVENTS_LOG` | Private per-subject message delivery state. Keep outside workers' writable paths when OS isolation is off. |
| `FLEET_STATUS_PATH`, `FLEET_MD_PATH`, `SUPERVISOR_STATUS_PATH` | unset | Sources for the optional Fleet view ([configuration.md](configuration.md#the-dashboard)). The Agents tab also reads `SUPERVISOR_STATUS_PATH` for **Needs you at the pane**. |
| `FLEET_STATUS_GEN` | unset | Executable the broker runs (background, at most once/60s, 30s timeout) as `FLEET_STATUS_GEN <FLEET_STATUS_PATH>` to refresh `FLEET_STATUS_PATH`; it must write argv[1], not its own default. Unset (either knob): nothing refreshes it for you. |
| `FLEET_CONTAINER_SOURCE` | unset | Opt-in Docker TFA discovery JSON file. See [configuration.md](configuration.md#container-tfas) and `config/fleet-containers.example.json`. Unset: no Docker calls or changes to the Fleet API output. |
| `FLEET_CONTROL_PLANES` | unset (off) | JSON list of `{"host", "url"}`: control planes on other boxes whose agents the Fleet view shows too ([configuration.md](configuration.md#agents-on-other-boxes)). Needs `FLEETCTL_API_KEY_ENV`. Needs a restart. |

### Optional dashboard modules

Module configuration is read at startup. Replace `<NAME>` with an enabled module's uppercase name.

| Variable | Default | Meaning |
|---|---|---|
| `BROKER_MODULES` | unset (off) | Comma list of unique lowercase module names, starting with a letter, using letters, digits and underscores. |
| `XDG_STATE_HOME` | `~/.local/state` | Module state base when `BROKER_STATE_PATH` is unset; module state goes under `eph-broker/`. Otherwise the journal's parent is used. |
| `BROKER_MODULE_<NAME>_CMD` | unset | Child command; configure exactly one of this or `UPSTREAM`. |
| `BROKER_MODULE_<NAME>_UPSTREAM` | unset | External absolute Unix socket or loopback HTTP URL; mutually exclusive with `CMD`. |
| `BROKER_MODULE_<NAME>_SOCKET` | `<state>/modules/<name>.sock` | Socket endpoint for a managed child. |
| `BROKER_MODULE_<NAME>_MAX_STREAMS` | `8` | Positive concurrent stream limit per module. |
| `BROKER_MODULE_<NAME>_ENV` | unset | Comma list of broker environment variables the child also gets. See [modules.md](modules.md#module-server-contract) for what it gets without this. |
| `BROKER_MODULE_<NAME>_LABEL` | title-cased name | Dashboard label. |
| `BROKER_MODULE_<NAME>_GROUP` | unset | Auth-proxy group required to access this module; unset denies access. |
| `BROKER_MODULE_<NAME>_VERSION_FILE` | unset | Optional file watched for version changes to restart the child. |
| `BROKER_MODULE_<NAME>_DISABLED_FILE` | unset | Optional marker file that disables the module while present. |

### Agent directory listener

The optional [agent directory](agent-directory.md#listeners-and-authentication) reads these at startup.

| Variable | Default | Meaning |
|---|---|---|
| `AGENTDIR_AGENT_BIND` | `127.0.0.1:8790` | Agent API TCP listener, separate from the UI socket. |
| `AGENTDIR_TAIL_LINES` | `2000` | Per-agent in-memory transcript ring, 1..10000 lines. Each line is at most 24 KiB. Invalid values refuse startup. Restart to apply. The tail client's separate `--lines` replay ring also defaults to 2000. |
| `AGENTDIR_MESSAGE_MAX_AGE_S` | `3600` | Seconds a message from the Agents tab may wait for the agent's next tool call before it shows "Not delivered: expired" and is withdrawn. `0` never expires. Invalid values refuse startup. Restart to apply. |
| `AGENTDIR_QUICK_REPLIES` | three defaults | One-tap replies under the message box: a JSON list of up to 8 items, each a string or `{"label": "...", "text": "..."}` (label up to 40 characters, text up to 4000). `[]` turns them off. Invalid values log an error and use the defaults (Ask for status, Wrap up, Pause after this step). Restart to apply. |
| `AGENTDIR_ANSWER_USERS` | unset (nobody) | Not used while there are [access rules](configuration.md#access-rules), `agents.answer` decides then. Comma-separated names of the people who may answer an agent's questions and permission requests in the Agents tab, compared exactly with the signed-in name. They need the actions permission too. See [questions and permissions](agent-directory.md#questions-and-permissions). Restart to apply. |
| `AGENTDIR_CONTEXT_WINDOWS` | unset | Context size by model, for harnesses that do not write it down (Claude Code): `pattern=tokens`, comma-separated, first match counts, for example `claude-opus-*=1000000,claude-*=200000`. Unset shows tokens without a percentage. Invalid values refuse startup. Restart to apply. |
| `AGENTDIR_WAKE_CHANNELS` | `{}` | Administrator-owned JSON map from directory name to its `wake` field: `null` or `"none"` disables waking; `{"kind":"zulip-dm","handle":"demo-bot@chat.example.com"}` sends idle-agent messages by DM instead of the tool-call inbox. Agents cannot supply or override recipients at registration. Invalid maps log an error and disable waking. Requires `steer-pull` registration. See [idle-agent delivery](agent-directory.md#idle-agent-delivery). Restart to apply. |
| `AGENTDIR_WAKE_ZBUS` | unset | Path to the `zbus` executable used by the optional `zulip-dm` wake transport. No shell; message text is passed on stdin. Unset or failed transport produces a visible not-delivered state. Each send has a four-second timeout; one that times out shows as "May have been sent" and is not repeated. |
| `AGENTDIR_WAKE_ZBUS_ENV` | unset | Optional credentials-file path passed to the transport as `ZBUS_ENV`, never read by the directory. Unset inherits the directory process's `ZBUS_ENV` or the CLI default. Use a sender identity admitted by the target's bus listener. |
| `AGENTDIR_DM_CHANNELS` | `{}` | Administrator-owned JSON map, same format as `AGENTDIR_WAKE_CHANNELS`, naming each agent's bot for the DM fallback. When an idle agent's wake cannot be sent, the message goes as a plain DM through the same transport and shows **Sent**. An agent missing here falls back to its wake channel's handle. See [idle-agent delivery](agent-directory.md#idle-agent-delivery). Restart to apply. |
| `AGENTDIR_DM_PREFIX` | `From {doer} via broker view:` | First line of a fallback DM. `{doer}` is replaced with the dashboard user who sent it, on one line and cut to letters, digits, spaces and `._@+:-`. The message follows in the same untrusted frame a wake uses. |
| `AGENTDIR_PANE_HOSTS` | `[]` | JSON list of `{"match": "PATTERN", "url": "/pane/box-a"}`: which [pane server](agent-directory.md#live-panes) shows which agent's terminal. `match` is a regular expression for the whole agent name, first match wins. `url` is a path on the dashboard's own host. Add `"messages": true` if that server has `message` set up, so messages to an idle agent go through it, and `"sender"` and `"prefix"` so the page [shows them as yours](agent-directory.md#messages-to-an-idle-agent). Invalid values log an error and turn panes off. Restart to apply. |
| `AGENTDIR_AGENT_MAX_CONNECTIONS` | `64` | Positive maximum concurrent agent API connections, including idle and keep-alive connections. Excess connections close immediately without an HTTP response. Invalid values log an error and use 64. Each connection has a 10-second socket idle timeout from setup, covering request lines, headers and bodies. UI listeners are unchanged. Restart to apply. |

## Other built-in rows

Rows for other jobs (an infrastructure proposer, a docs writer, mail triage) are yours to add in
[routes.json](routes.md), with a prompt you wrote and signed. The settings below belong to the external launcher and
to parts of the broker such rows can use. Setting an old trigger (`ANSIBLE_ROW_LABEL`, `WIKI_ROW_LABEL`,
`INFRA_ASSIGNEE`, `INBOX_ROW_SOURCE`, `ZULIP_ROW_SOURCE`) starts nothing and logs a warning.

| Variable | Default | Meaning |
|---|---|---|
| `ANSIBLE_REPO` | unset | Repo the release canary runs in ([drain.md](drain.md)). |
| `ANSIBLE_BACKEND`, `ANSIBLE_PIN` | unset, `false` | Default backend and pin of `read` rows in `routes.json`. |
| `INFRA_REPO_MAP` | unset | Comma-separated `<gitlab-slug>=<absolute-path>` entries (e.g. `group/ansible=/srv/ansible`) so an infrastructure ticket can name its repo by slug (`repo: group/ansible`). A slug that is not mapped parks the ticket with a comment instead of falling back to `INFRA_REPO_PATH`. The resolved path must still pass `CODE_REPO_ALLOWLIST`. |
| `INFRA_GENERAL_NETWORK_PROBES` | `Bash(openssl s_client:*),Bash(ssh-keyscan:*),Bash(nmap:*),Bash(curl:*)` | Comma-separated read-only network probe rules for the generalist (Claude Code harness). They are added to its allow-list, so Claude Code's own permission check stops asking about them; the gate below still sees each one. The probes are granted only when an armed Portcullis judges each call (`CODE_PORTCULLIS_HOOK` and `CODE_PORTCULLIS_GATE_DIR` set, gate in `mode=enforce` and `full=on`); without one the row keeps its restricted grant (logged at info). `ssh` always stays denied for this row, in the grant and the floor hooks (`ssh-keyscan` is not caught by it), whether or not probes are set, because the worker holds the broker user's keys and `ssh host cmd` is remote execution; measure SSH key exchange with `ssh-keyscan`. The one exception is the exact command `ssh -V`, which prints the client version and reaches no host. `openssl s_client -connect <host>:<port>` with `-servername`, `-brief`, `-showcerts` and stdin from `/dev/null` passes the floor hook. The same floor denies the rest of that class (`scp`, `sftp`, `rsync`, `sshfs`, `slogin`, `autossh`, `mosh`, `pdsh`, `pssh`, `parallel-ssh`, git's `--upload-pack`/`--receive-pack`/`--exec`/`clone -u`/`ls-remote -u`, and `GIT_SSH*`, `GIT_PROXY_COMMAND`, `GIT_CONFIG*`) and keeps nmap read-only: its Lua options (`--script` in any spelling, `-sC`, `-A`, `--resume`) are denied, bundled short options included (`nmap -sVC`). It over-matches on purpose: the ACK scan `-sA` and ping `-PA` are denied too, so probe with a plain nmap port or version scan. curl is held to the allowlist in `INFRA_GENERAL_CURL_PROBE_OPTIONS` below. Empty disables the probes (the floor stays). A shell, a broad rule or another floored rule refuses the spawn. |
| `INFRA_GENERAL_CURL_PROBE_OPTIONS` | `--silent,--show-error,--fail,--head,--location,--max-time,--connect-timeout,--header,--output,--write-out,--insecure,--verbose,--resolve` | Comma-separated curl options the generalist's curl probe may use (`-s` or `--silent` both name the same option). When curl is reachable on this row, the floor hook accepts only `curl -q <these options> <http(s) URL>...`: `-q` (or `--disable`) must be the first argument so curl skips its startup config file (`~/.curlrc`), and any other option, any abbreviation of a long option (`--upl`, `--data-b`), a `--no-` form, a wrapper (`env curl`), a redirection or a non-http(s) URL is denied. The call must also be shell-literal: no `$`, backtick, backslash, glob, brace or redirection the shell would apply before curl runs, so put headers and `-w` formats in single or double quotes (no `$` or backtick inside). A command line that mentions curl anywhere must be exactly one simple curl call: no group or subshell, pipe, `;`, `&&` or newline, and nothing before or after it, so `(curl -q ...) > f` and `curl -q ... | tee f` are denied, and so is a line that only mentions curl as data (`grep -rn curl docs`, a commit message). Some options are limited further: `-o` takes only `/dev/null`, `-w` and `-H` never read a `@file` and `-w` never uses `%output{}`, `-m` and `--connect-timeout` take a number. Options a site may add: `--include`, `--ipv4`, `--ipv6`, `--compressed`, `--user-agent`. An unknown option refuses the spawn. Empty allows only `curl -q URL`. Example probes: `curl -q -sI https://host.example/`, `curl -q -s -o /dev/null -w '%{http_code}' https://host.example/`. |
| `EPH_WRITE_GRANTS_ENABLED`, `EPH_WRITE_GRANT_DIR`, `EPH_WRITE_GRANT_TTL_S` | off, `~/.local/state/eph-broker/write-grants`, `3600` | Time-limited live-write grant files for the infrastructure rows. |
| `EPH_WRITE_GRANT_CODEX_ENABLED` | off | `1` lets a granted worker run on Codex: the broker runs the write wrapper outside Codex's sandbox. Needs `WORKER_SANDBOX=bwrap`. Turns the fallback below off. Reloadable; see [security.md](security.md#granted-writes-on-codex). |
| `EPH_WRITE_RELAY_HIDE` | unset (`WORKER_SANDBOX_HIDE`) | Hidden paths for write relays only, the broker-side runs of write wrappers. Same format as the worker setting and replaces it completely, also when set to an empty value, so repeat what the wrappers must not see either. The broker's own config, env file and git credential file stay hidden in every case. An invalid path refuses the relay and names the setting. Restart after a change. See [security.md](security.md#separate-settings-for-write-relays). |
| `EPH_WRITE_RELAY_SECRET_ROOTS` | unset (`WORKER_SANDBOX_SECRET_ROOTS`) | The same for the directories searched for secret-named files. The home directory is still searched. |
| `EPH_WRITE_RELAY_SSH_CONFIG` | unset (`WORKER_MCP_SSH_CONFIG`) | The same for the SSH config file. Empty: SSH runs without a config file. |
| `EPH_WRITE_RELAY_SSH_FILES` | unset (`WORKER_MCP_SSH_FILES`) | The same for the individual SSH files bound read-only. Empty: none. If neither setting is set, the default names beside the relay's SSH config are used. |
| `EPH_WRITE_RELAY_VISIBLE` | unset (none) | Colon-separated absolute files (`~` allowed) that stay readable, read-only, in write relays although their name is on the secret-file list, such as a wrapper's own login file. Workers still can't read them. A folder, a missing file or a file under a path hidden from relays refuses the relay and names the setting. Restart after a change. See [security.md](security.md#separate-settings-for-write-relays). |
| `EPH_WRITE_DOCKER_SYNC_WRAPPER` | unset (none) | Bare name of the write wrapper (also listed in `EPH_WRITE_WRAPPERS`) whose exact `sync` call may update the checkout below through the write relay (Codex workers, and Claude Code workers in the sandbox), for example `docker-rw.sh`. Unset: no wrapper gets the writable mounts, and startup warns if the `docker-sync` bundle is enabled. Restart after a change. See [security.md](security.md#docker-sync-relay-contract). |
| `EPH_WRITE_DOCKER_SYNC_REPO` | unset (sync refused) | Absolute standalone live checkout for the docker sync contract of the write relay, on Codex and on Claude Code in the sandbox. Only the exact `sync` call with a current `docker-sync` bundle gets writable git metadata and working-tree mounts. When unset, startup warns if the bundle is enabled and the relay refuses sync before running the wrapper. Set to the same checkout the installed wrapper uses, never a worker worktree. Restart after configuration changes; snapshotted when a relay is created. While it is set, granted workers for that repo are cut from a separate clone (next row). A missing or non-git checkout refuses only the sync. See [security.md](security.md#docker-sync-relay-contract). |
| `EPH_WRITE_DOCKER_SYNC_CLONE_ROOT` | `~/.cache/ew/s` | Used only while `EPH_WRITE_DOCKER_SYNC_REPO` is set. Holds the broker's separate clone of that repo, made from its `origin` on first use, and granted workers' worktrees (`w/`) when their usual root is inside the live checkout. Must be absolute, outside the live checkout and not under a hidden path. Keep it short: worker temp directories sit beside the worktrees and unix socket paths are limited. Restart after a change. See [security.md](security.md#separate-clone-for-granted-workers). |
| `EPH_WRITE_GRANT_CODEX_FALLBACK` | unset (refuse) | JSON row spec for granted tickets whose default route is Codex, e.g. `{"adapter":"cc","backend":"claude","model_pin":"sonnet"}`. Labels/choices and pins win. Invalid values retain refusal. Reloadable; see [security.md](security.md). |
| `EPH_WRITE_GRANT_FILE`, `EPH_WRITE_GRANT_NONCE` | broker-managed | Worker-only wrapper contract for all harnesses: absolute grant path and matching nonce read from that file. Both absent without a grant; inherited or route/backend values cannot supply authority. |
| `EPH_WRITE_BUNDLES` | unset (none) | Comma-separated bundle names in new live-write grants: the names your own write wrapper checks. Startup warns when grants are enabled with no bundle. |
| `EPH_WRITE_WRAPPERS` | `mcp-rw.sh` | Comma-separated bare script names. Allow-listed only for granted code routes; path forms always denied. Independent deny-floor command collisions reject the override, log an error and use the default list. Restart required. |
| `EPH_WRITE_WRAPPER_USAGE` | unset | JSON object giving each extra write wrapper a one-line `usage` and the `bundles` it owns, so the infra prompts name it. Read at prompt render time; re-render and re-sign after a change. See [configuration.md](configuration.md#naming-extra-wrappers-in-the-infra-prompts). |
| `EPH_WRITE_AUDIT_TAGS` | `mcp-rw` | Comma-separated journal tags read for closing-comment audits; one shared 50-line cap. |
| `INBOX_PUSH_ENABLED` | off | After each mail worker run the broker pushes the worker's own repo, fast-forward only ([repo-push-cred.md](repo-push-cred.md#pushing-the-mail-workers-own-repo)). |
| `INBOX_MCP_CONFIG_DIR` | `~/.config/eph-broker/inbox-mcp` | One MCP config per mail account. |
| `BROKER_INBOX_ACCOUNTS` | `CONFIG_DIR/inbox-accounts.json` | Mail account configuration. |
| `BROKER_MAIL_ACCOUNT`, `BROKER_MAIL_TOOL`, `BROKER_MAIL_ARCHIVE` | unset | Broker-generated worker-only facts for a configured `kind: mail` run: account, command path, and archive opt-in (`0` or `1`). Not operator settings or config-file selectors; other rows receive none. |
| `FLEET_ASSIGNEE_ALT`, `SPAWN_SH`, `TFA_BACKEND`, `TFA_CWD_BASE`, `TFA_DEDUP_S` | unset, unset, unset, `~/.cache/eph-tfa`, `300` | The external launcher row: hands a ticket to your own script instead of starting a worker. |
| `LAUNCHER_BACKEND` | `script` | `script` runs `SPAWN_SH`. `fleet` starts the agent on another box and never runs the script ([configuration.md](configuration.md#interactive-agents-on-another-box)). Any other value refuses startup. Needs a restart, like the next two. |
| `LAUNCHER_FLEET_HOST` | unset | With `fleet`: the `BROKER_HOST` of that box, which needs an entry in `FLEET_CONTROL_PLANES`. Unset refuses startup. |
| `LAUNCHER_FLEET_HARNESS` | `claude-code` | With `fleet`: the harness in that box's launch file. |
| `LAUNCHER_PROMPT_FILE` | unset (short built-in text) | File with the text the launcher's agent starts on. A relative path is under the config directory. It must contain `{ticket}`; `{ticket_id}`, `{backend}` and `{contact}` (`OPS_HANDLE`, else "the operator") are filled in too. Text after a line reading `=== WHEN THE TICKET CANNOT BE READ ===` replaces `{ticket}` when there is no ticket text. A ticket that cannot be read starts no agent; its event is kept and tried again. An unreadable file, or one without `{ticket}`, refuses startup. |
| `LAUNCHER_LEASE_PATTERN` | unset (no name is a lease) | Regex for the names your launcher leases to agents, for example `agent-[0-9]+`. A matching name counts as an agent everywhere, and one printed as `leased pool bot <name>` gets the ticket assigned to it ([configuration.md](configuration.md#built-in-rows)). An invalid regex, or one that also matches ordinary names, refuses startup. The broker places it inside a larger pattern, so it can't start with an inline flag like `(?i)` or use numbered backreferences like `\1`. Avoid backslashes when a systemd `EnvironmentFile` loads the setting: it drops them. |
| `EPH_WIKI_SKILLS_ENABLED`, `EPH_WIKI_SKILLS_DIR` | off, `~/.eph-broker/wiki-skills` | Passes a Claude Code plugin directory of skills to workers. |

Harness selection uses the exact routing names below (all default to `cc`): `CODE_CHANGE_ADAPTER`,
`ISSUE_CODE_ADAPTER`, `GENERAL_ADAPTER` and `MR_REVIEW_ADAPTER`.


## Chat wake

Built for the original deployment's Zulip setup and inert without its `config/zulip-wake.json`. All off by
default.

| Variable | Default | Meaning |
|---|---|---|
| `ZULIP_WAKE_ENABLED`, `ZULIP_AUTOREPLY_ENABLED` | off | A direct message to a mapped bot starts a chat worker; a message to a retired bot gets one canned reply. Enabling either flag on reload starts reconciliation even if both were off at startup. Repeated reloads reuse the same loop; disabling stops listeners on the next reconciliation. |
| `ZULIP_WAKE_SENDERS`, `ZULIP_WAKE_BOT_SENDERS` | unset | Human user ids, and bot user ids, allowed to wake a bot (comma-separated). Unset means nobody. `*` in `ZULIP_WAKE_BOT_SENDERS` (not in `ZULIP_WAKE_SENDERS`) means any bot the bus lists as a bot, except a wake-mapped bot and the broker's own identities (`NOTIFY_ZBUS_ENV`, `FLEETCTL_BUS_BOT_ENV`). `*` needs `NOTIFY_ZBUS_ENV` to be a path named `.<handle>-env`, where `<handle>` is the part before `@` in the bot's email: if an excluded bot's user id can't be found, every bot `*` would admit is refused and a warning is logged. |
| `ZULIP_AUTOREPLY_EXCLUDE`, `ZULIP_AUTOREPLY_TEXT`, `ZULIP_AUTOREPLY_WINDOW_S` | unset, a neutral line, `86400` | The auto-reply's exclusions, text (`{bot}` is replaced) and once-per window. |
| `ZULIP_REGISTRY_PATH`, `ZULIP_MCP_SCRIPT`, `ZULIP_UV_BIN`, `ZULIP_STATE_DIR` | unset, unset, `uv` on `PATH`, next to `COMPLETED_PATH` | The bot registry, the listener script, its runner and the state directory. A bot whose registry row names a `host` and is not stood down is never listened for, and with `BROKER_HOST` set only that host's rows count ([fleetctl.md](fleetctl.md#chat-wake-and-hosts)). |
| `ZULIP_LIVE_REGISTRY_PATH` | `FLEETCTL_REGISTRY_PATH` | A second registry, read for agents that moved: a bot with a row there that is not stood down is never listened for ([fleetctl.md](fleetctl.md#chat-wake-and-hosts)). |
| `ZULIP_WAKE_POLL`, `ZULIP_AUTOREPLY_POLL`, `ZULIP_RECONCILE_S`, `ZULIP_MAX_AGE_S`, `ZULIP_HISTORY_TIMEOUT_S`, `ZULIP_REGISTRY_TTL_S`, `ZULIP_BOT_CACHE_TTL_S` | `2`, `10`, `60`, `300`, `3`, `300`, `3600` | Timings, in seconds. |
| `DM_HISTORY_MAX_CHARS` | `4000` | Earlier messages added to a chat worker's first turn. |
| `ZULIP_THREAD_ROOT` | `~/.cache/eph-thread-files` | Per-subject chat thread input files. |

## Fleet control plane bus

The `fleetctl` message bus, off by default. Details in [fleetctl.md](fleetctl.md).

| Variable | Default | Meaning |
|---|---|---|
| `FLEETCTL_BUS` | unset (off) | Bus implementation: `zulip`. Unset means no bus. An unknown value disables the bus and logs an error. |
| `FLEETCTL_BUS_DOMAIN` | unset | The bus's own domain, for example `chat.example.com`. Required: unset disables the bus. A sender on any other domain is refused. |
| `FLEETCTL_BUS_ADDRESS_PATTERN` | `{name}-bot@` | How a registry name maps to a bus address: the local part with one `{name}`, ending in `@`. The default is Zulip's bot address shape. Only an address that matches it, on `FLEETCTL_BUS_DOMAIN`, for a name the registry knows, is accepted as a sender. |
| `FLEETCTL_BUS_BOT_ENV` | unset | Zulip bus: path to the control-plane bot's zbus env file, passed to zbus and the listener as `ZBUS_ENV` and never opened by the broker. Required for `zulip`. The listener reuses `ZULIP_MCP_SCRIPT`, `ZULIP_UV_BIN` and `ZULIP_WAKE_POLL` from [Chat wake](#chat-wake). |
| `FLEETCTL_BUS_MAX_AGE_S` | `300` | Received messages older than this, in seconds, are dropped. A value that is not a finite number of 0 or more (NaN, inf, negative, text) is logged and `300` is used. |

## Repo inference (experimental)

Only read with `REPO_INFER_ENABLED=1` ([repo-push-cred.md](repo-push-cred.md#repo-inference-experimental)). Built
for the original deployment and still experimental.

| Variable | Default | Meaning |
|---|---|---|
| `REPO_INFER_ENABLED` | off | The code worker may pick a repo when the ticket has no `repo:` line. Worker MR pushes keep `ci.skip` unless the repo is CODE/CD-allowlisted and its CI config is unchanged ([details](repo-push-cred.md#worker-ci-with-inference-enabled)). |
| `GENERAL_REPO_INFER_ENABLED` | on | With `REPO_INFER_ENABLED=1`, the general worker also picks a repo when the ticket has no `repo:` path; its default repo is used only when the ticket names none. Off: the general row always uses its default repo. |
| `REPO_INFER_SHADOW` | off | Log the pick it would make, change nothing. |
| `REPO_INFER_COMMENT_RERUN_ENABLED` | off | A human comment on a parked ticket runs the pick again. |
| `REPO_INFER_RERUN_USERS` | unset | Users besides the ticket's creator whose comment may do that. |
| `REPO_CATALOG_NS` | unset | GitLab group listed as the catalog, or a comma list of groups with the main one first ([details](configuration.md#repo-catalog-groups)). Unset: no catalog. |
| `REPO_TIER_B`, `REPO_DENY` | required | Globs: repos reachable only by explicit name, and repos never reachable. Empty is allowed, unset isn't. |
| `REPO_LOCAL_ROOTS`, `REPO_LOCAL_DIRS`, `REPO_LOCAL_MAP` | unset | Where existing checkouts are found (`REPO_LOCAL_MAP` is `ns/name=/path,...`). |
| `REPO_CLONE_ROOT` | `~/.cache/eph-repo-cache` | Where repos without a checkout are cloned. |
| `REPO_CATALOG_CACHE`, `REPO_CATALOG_TTL_S`, `REPO_CATALOG_HTTP_TIMEOUT` | `~/.cache/eph-broker/repo-catalog.json`, `3600`, `15` | Catalog cache and GitLab timeout. |
| `REPO_ALIASES_FILE` | `CONFIG_DIR/repo-aliases.json` | Extra names for repos. |
| `REPO_SUBPROJECT_REPOS`, `REPO_SUBPROJECT_STOPWORDS` | unset, a built-in list | Repos whose subdirectory names count as aliases, and words never used as one. |
| `REPO_WEAK_NAMES` | a built-in list | Repo names too common to count as a match on their own. |
| `REPO_INFER_SHORTLIST_K` | `8` | Candidates passed to the model steps. |
| `REPO_PUSH_BROAD_CRED_ENABLED` | off | One namespace token for pushes ([repo-push-cred.md](repo-push-cred.md)). |
| `LAYA_PICK_SOCK` | `~/.eph-broker/laya-pick.sock` | Socket of the local classifier `tools/laya_pick_daemon.py`. |
| `LAYA_MODEL`, `LAYA_PYTHONPATH` | `convaiinnovations/laya`, unset | Read by the daemon, not the broker. |
| `REPO_INFER_LAYA_TOP`, `REPO_INFER_LAYA_MARGIN`, `REPO_INFER_LAYA_TIMEOUT`, `REPO_INFER_LAYA_TEXT_CHARS` | `0.6`, `0.3`, `20`, `1000` | The classifier's pick needs this probability and this lead over the runner-up. |
| `REPO_INFER_4B_URL` | unset | OpenAI-compatible endpoint for the second opinion. Unset: that step is skipped and the ticket asks. |
| `REPO_INFER_4B_MODEL`, `REPO_INFER_4B_TIMEOUT`, `REPO_INFER_4B_MAX_TOKENS`, `REPO_INFER_4B_TEXT_CHARS` | `qwen3-4b-classifier`, `45`, `600`, `2000` | Its model name and limits. |
| `REPO_INFER_SHADOW_LOG` | `~/.cache/eph-broker/repo-infer-shadow.jsonl` | Where shadow picks are logged. |

## Fleet control plane

The `fleetctl/` package runs long-lived agent sessions. It is off by default: the broker only builds a session
runtime when `FLEETCTL_SUPERVISE`, `FLEETCTL_CLEAR` or `FLEETCTL_CONTEXT` is on, so these settings change nothing on their own. See [fleetctl.md](fleetctl.md). Nothing
reads the registry until both `BROKER_HOST` and `FLEETCTL_REGISTRY_PATH` are set.

| Variable | Default | Meaning |
|---|---|---|
| `BROKER_HOST` | unset | This broker's host name as registry rows spell it in their `host` field. Only matching rows are this broker's sessions; rows with no `host` are never its own. Also filters the chat wake registry. Unset: owns no sessions, and chat wake reads the registry as before. |
| `FLEETCTL_REGISTRY_PATH` | unset | The standing-session registry JSON. Unset: no sessions. |
| `FLEETCTL_SESSIONS_DIR` | unset (off) | Absolute path of a folder with one JSON file per [temporary agent](fleetctl.md#temporary-agents). Refused when others can write to it. Needs the two settings above. |
| `FLEETCTL_LAUNCH_PATH` | unset (off) | JSON file that says how `fleetctl start` starts an agent of each harness, and below which folders ([format](fleetctl.md#starting-one)). Needs the settings above, `FLEETCTL_LEASE_POOL_PATH` and `FLEETCTL_LEASE_STATE_DIR`. |
| `FLEETCTL_REQUIRE_GATE` | unset (off) | Refuses `fleetctl start` unless the `EXEC_GATE` provider [prepares the session](fleetctl.md#preparing-the-command-gate). Anything but `0`, `false`, `no` or `off` turns it on. |
| `FLEETCTL_ROLE` | `embedded` | Which process runs the control plane: `embedded` is the broker, `separate` is `python3 -m fleetctl serve` ([fleetctl.md](fleetctl.md#its-own-process)). With an unknown value neither does. Needs a restart. |
| `FLEETCTL_STATE_DIR` | `~/.local/state/fleetctl` | Absolute path of the folder with the control plane's lock file and its record of restarts on request. Give the broker and `serve` the same one. Needs a restart. |
| `FLEETCTL_BIND_HOST`, `FLEETCTL_PORT` | `127.0.0.1`, `8788` | Address `serve` listens on. It has no login, so any other host logs a warning. Needs a restart. |
| `FLEETCTL_API_KEY_ENV` | unset (off) | Name of the variable with the key for [signed status requests between boxes](security.md#status-requests-from-another-box), never the key itself. The key needs at least 32 bytes and must not be the `/event` key; otherwise an error is logged and `GET /fleet/v1/status` stays off. `serve` needs a restart. |
| `FLEETCTL_API_ACTIONS` | unset (none) | What signed requests may do besides reading: any of `start`, `stop`, `clear` and `restart`, separated by commas ([fleetctl.md](fleetctl.md#actions-from-another-box)). With an unknown word in it nothing is allowed. |
| `FLEETCTL_API_ALLOW_HTTP` | unset (off) | `1`, `true`, `yes` or `on` lets the client of those requests use plain http to a host that is not loopback. |
| `FLEETCTL_SESSION_RUNTIME` | `tmux` | Which session runtime to build. An unknown value refuses. |
| `FLEETCTL_TMUX_SOCKET` | unset | tmux server socket. A value containing `/` is a socket path (`tmux -S`), anything else a socket name (`tmux -L`). Unset uses the server a bare `tmux` would pick (the `$TMUX` server inside a pane, else the default), passed explicitly as `-S`. |
| `FLEETCTL_TMUX_TIMEOUT_S` | `5` | Seconds allowed for each tmux call, for the scope probe, and for a scoped session to acknowledge it started under the wrapper. Invalid, non-positive or non-finite (`nan`, `inf`) values log an error and use 5. |
| `FLEETCTL_SCOPE_CMD` | `systemd-run --user --scope --quiet --slice={slice} --` | Wrapper used when a spawn asks for a resource slice. `{slice}` is replaced with the slice name and the agent command follows. Probed with `true` before every scoped spawn; a failing probe, a missing binary, an empty value or a value without `{slice}` refuses the spawn. |
| `FLEETCTL_SUPERVISE` | unset (off) | `1`, `true`, `yes` or `on` starts the supervise loop, which restarts this host's missing, not stood-down sessions ([fleetctl.md](fleetctl.md#the-supervise-loop)). |
| `FLEETCTL_SUPERVISE_PERIOD_S` | `30` | Seconds between sweeps (at least 1). |
| `FLEETCTL_SUPERVISE_BACKOFF_S` | `30` | Per-row wait after the first restart attempt, doubling with each further attempt. |
| `FLEETCTL_SUPERVISE_BACKOFF_MAX_S` | `900` | Longest wait between attempts, and how long a session must stay up before its attempt count resets. |
| `FLEETCTL_SUPERVISE_ESCALATE_AFTER` | `3` | Restart attempts without staying up before a crash loop is escalated. |
| `FLEETCTL_SUPERVISE_ESCALATE_TO` | unset | Name to DM escalations to over the fleetctl bus. Unset, or no bus configured: escalations go to the broker log only. |
| `FLEETCTL_SUPERVISE_DIALOG_PAGE_S` | `180` | Seconds an agent may sit on a dialog or permission prompt before one escalation goes out, with its name and the duration only. `0` turns it off ([fleetctl.md](fleetctl.md#stuck-dialogs)). |
| `FLEETCTL_SUPERVISE_STALL_S` | `0` (off) | Seconds a direct message may wait for an agent that is alive and idle but does nothing, before one escalation goes out with its name and the waiting time. Set it longer than any time a message bridge holds messages. Needs `FLEETCTL_BUS` and a `bot_env` or `inbox_cmd` in the agent's registry row; try it on one agent first ([fleetctl.md](fleetctl.md#stalled-sessions)). |
| `FLEETCTL_SUPERVISE_STALL_RESTART` | unset (off) | `1`, `true`, `yes` or `on` also restarts such a session, at most once per episode, and reports it ([fleetctl.md](fleetctl.md#restarting-a-stalled-session)). |
| `FLEETCTL_SUPERVISE_AUTOMODE_S` | `0` (off) | Seconds an agent may sit idle under Claude Code's "Auto mode is unavailable" banner before it is sent one fixed wake message, repeated at most every 30 minutes. `300` is a good value. Needs `FLEETCTL_BUS` ([fleetctl.md](fleetctl.md#agents-stopped-by-auto-mode)). |
| `FLEETCTL_SUPERVISE_READY_S` | `0` (off) | Seconds an agent the loop started may take to come up before one escalation goes out for that start. Its session is not ended ([fleetctl.md](fleetctl.md#agents-that-start-but-do-not-come-up)). |
| `FLEETCTL_SUPERVISE_REAP_DEAD` | unset (off) | `1`, `true`, `yes` or `on` ends a session fleetctl created when every pane in it is dead, and starts it again. A dead session it did not create is escalated once and left alone ([fleetctl.md](fleetctl.md#dead-panes)). |
| `FLEETCTL_RESPAWN` | unset (off) | `1`, `true`, `yes` or `on` lets an agent restart itself with the DM `respawn-request` ([fleetctl.md](fleetctl.md#restarts-on-request)). Needs `FLEETCTL_SUPERVISE` and `FLEETCTL_CLEAR`; without them it logs an error. |
| `FLEETCTL_RESTART_INTERVAL_S` | `1800` | Seconds between two restarts on request of the same agent. `0` is no limit. |
| `FLEETCTL_RESTART_MAX_PER_HOUR` | `3` | Most restarts on request on this box in one hour (at least 1). |
| `FLEETCTL_RESTART_WAIT_S` | `300` | Seconds an agent restarted on request may take to be up again before one escalation goes out (at least 1). |
| `FLEETCTL_REPORT_DIR` | unset (off) | Folder (absolute path) where the supervise loop saves a file with facts about each agent it pages about. No arguments, environment, pane text or message text. At most 100 files and 14 days ([fleetctl.md](fleetctl.md#fact-sheets)). |
| `FLEETCTL_SUPERVISE_STATUS_PATH` | unset | JSON status file replaced after every sweep. Unset: no file. |
| `FLEETCTL_WATCHDOG` | unset (off) | `1`, `true`, `yes` or `on` makes the supervise thread send systemd `READY=1` after its first sweep and `WATCHDOG=1` after every sweep, so a hung sweep gets the broker restarted. Needs `FLEETCTL_SUPERVISE` and a `Type=notify` unit with `WatchdogSec`; `python3 -m fleetctl serve` without the supervise loop reports by itself. Without `NOTIFY_SOCKET` it logs and sends nothing ([fleetctl.md](fleetctl.md#watchdog-systemd)). |
| `FLEETCTL_PANE_CLASSIFIER` | `claude-code` | Which harness's screen the pane gates read ([details](fleetctl.md#pane-classifier-and-gates)). Only `claude-code` ships. An unknown value refuses. |
| `FLEETCTL_IDLE_WAIT_S` | `30` | Seconds to wait for an idle pane prompt or Codex queue before refusing and paging. Invalid, non-positive or non-finite values log an error and use 30. |
| `FLEETCTL_CLEAR` | unset (off) | `1`, `true`, `yes` or `on` starts the clear driver: an agent on this host DMs `clear-request` over the fleetctl bus and gets `/clear` and a boot nudge typed into its pane behind the pane gates ([fleetctl.md](fleetctl.md#the-clear-driver)). Needs `FLEETCTL_BUS`; without it the driver stays off and logs an error. |
| `FLEETCTL_CLEAR_COOLDOWN_S` | `600` | Seconds after a submitted `/clear` before the same agent may be cleared again. A request inside the window is refused and paged. |
| `FLEETCTL_CLEAR_CONFIRM_S` | `30` | Seconds to wait, after `/clear` is submitted, for the pane to show an empty idle prompt (at least 1). |
| `FLEETCTL_CLEAR_SUBMIT_S` | `10` | Seconds to wait for the boot nudge to leave the prompt after Enter, before one more Enter and then a page (at least 1). |
| `FLEETCTL_CLEAR_NUDGE` | `Your context was cleared. Run your startup steps, then carry on with your work.` | The fixed line typed after a clear. It must be one printable line; anything else disables the driver and logs an error. |
| `FLEETCTL_CLEAR_PAGE_TO` | unset | Name to DM every clear refusal to over the fleetctl bus. Unset, or no bus: refusals go to the broker log only. |
| `FLEETCTL_CLEAR_MARKER_TO` | unset | Name to DM the compacting marker to once a clear is confirmed. Unset: no marker. |
| `FLEETCTL_CLEAR_MARKER_TEXT` | `{name} is clearing its context (clear-request)` | The marker text. `{name}` becomes the agent's registry name. |
| `FLEETCTL_COMPACT` | unset (off) | `1`, `true`, `yes` or `on` lets an agent DM `compact-request` to have its context summarized instead of cleared ([fleetctl.md](fleetctl.md#compacting-instead-of-clearing)). Shares the clear driver's cooldown, pages and marker. Needs `FLEETCTL_CLEAR`; without it it logs an error. |
| `FLEETCTL_COMPACT_WAIT_S` | `600` | Seconds a Claude Code compact may take before it is paged as not confirmed (at least 1). |
| `FLEETCTL_CONTEXT` | unset (off) | `1`, `true`, `yes` or `on` starts the context watcher: one nudge DM when an agent's context reaches its ceiling, and one force-clear through the clear driver when it sits idle above its floor with a clean working tree ([fleetctl.md](fleetctl.md#the-context-watcher)). Nudges need `FLEETCTL_BUS`, force-clears need `FLEETCTL_CLEAR`. |
| `FLEETCTL_CONTEXT_FLOORS_PATH` | `context-floors.conf` in the config directory | The floors file: `name floor ceiling` per line, a `*` row as the default ([format](fleetctl.md#the-floors-file)). Missing: no agent is watched. |
| `FLEETCTL_CONTEXT_PERIOD_S` | `60` | Seconds between context sweeps (at least 1). |
| `FLEETCTL_CONTEXT_IDLE_S` | `600` | Seconds an agent above its floor must sit idle, with an unchanged token count, before the force-clear. `0`: the first idle read is enough. |
| `FLEETCTL_CONTEXT_UNTRACKED_S` | `0` | An untracked file in the agent's working tree blocks the force-clear only if it changed within this many seconds. `0`: any untracked file blocks. Changes to tracked files always block, except those in `FLEETCTL_CONTEXT_IGNORE_FILES` ([details](fleetctl.md#the-context-watcher)). |
| `FLEETCTL_CONTEXT_IGNORE_FILES` | empty | Comma-separated file names, relative to the repo's top folder, whose changed content does not count as unsaved work, for example a status file an agent keeps rewriting. A deleted or renamed one still counts ([details](fleetctl.md#the-context-watcher)). |
| `FLEETCTL_CONTEXT_INFLIGHT` | unset (off) | `1`, `true`, `yes` or `on` holds back a force-clear while the agent has a current `.inflight` file, a pending `ScheduleWakeup` timer or a freshly written session file, or when that cannot be told ([details](fleetctl.md#holding-back-while-something-is-running)). |
| `FLEETCTL_CONTEXT_RETRY_S` | `0` (never) | Seconds after a refused force-clear before the watcher tries again ([details](fleetctl.md#retries-and-agents-that-never-sit-still)). |
| `FLEETCTL_CONTEXT_URGENT_TOKENS` | `0` (off) | An agent at its ceiling plus this many tokens is force-cleared at the first idle sweep, without the idle wait. |
| `FLEETCTL_CONTEXT_CHURN_S` | `0` (off) | The same for an agent at or above its ceiling for this many seconds without a break. |
| `FLEETCTL_CONTEXT_RENUDGE_TOKENS` | `0` (off) | The ceiling DM is repeated each time the context grew by this many tokens. |
| `FLEETCTL_CONTEXT_DRY_RUN` | unset (off) | `1`, `true`, `yes` or `on`: the context watcher only logs which rule would clear or nudge whom, and sends nothing. |
| `FLEETCTL_CONTEXT_NUDGE` | `Your context is at {tokens} tokens, past your ceiling of {ceiling}. Reach a clean stopping point, save your state, then send clear-request.` | The ceiling DM. `{name}`, `{tokens}`, `{floor}` and `{ceiling}` are filled in. |
| `FLEETCTL_CONTEXT_PANE_REGEX` | the claude-hud status line (`Context 45% (90k/200k)`) | Regex the pane context source matches against the pane's bottom 8 lines. Needs a `(?P<used>...)` group; an invalid one keeps the watcher off and logs an error. |
| `FLEETCTL_LEASE_POOL_PATH` | unset (off) | JSON file of bot identities that temporary agents can borrow ([format](fleetctl.md#identity-leases)). `fleetctl start` uses it. |
| `FLEETCTL_LEASE_STATE_DIR` | unset (off) | Private folder (mode 0700) for the lease state. Needed with `FLEETCTL_LEASE_POOL_PATH`. |
| `FLEETCTL_LEASE_TTL_S` | `3600` | Seconds until a lease that is not renewed expires (at least 1). An expired lease is lent again only when its owner is known to be gone. |
| `FLEETCTL_LEASED_PATH` | unset (off) | Absolute path of another program's JSON file about a pool of bots. Each session on this host that it lends a bot to can ask for clears and is seen by the context watcher ([format](fleetctl.md#leased-agents)). Only read. Needs `BROKER_HOST` and `FLEETCTL_REGISTRY_PATH`. |
| `FLEETCTL_LEASED_NAMES` | `*` | Shell pattern that such a session's name must match, for example `helper-*`. Any other lease is refused. |
| `FLEETCTL_LEASED_TMUX_SOCKET` | `FLEETCTL_TMUX_SOCKET` | The tmux server of these sessions, as `tmux_socket` in a registry row. |
| `FLEETCTL_LEASED_TMUX_CMD` | unset | Command run in place of `tmux` for them, as `tmux_cmd` in a registry row. Needs an absolute socket path. |
| `FLEETCTL_LEASED_TREE_CMD`, `FLEETCTL_LEASED_INFLIGHT_CMD` | unset | As `tree_cmd` and `inflight_cmd` in a registry row. Each must contain `{cwd}`, which becomes the agent's folder. |
| `FLEETCTL_LEASED_NUDGE` | `Your context was cleared. Read the brief in your working folder again, then carry on with your work.` | The fixed line typed after a clear of a leased agent. The rules of `FLEETCTL_CLEAR_NUDGE` apply. |
| `FLEETCTL_LEASED_FLOOR`, `FLEETCTL_LEASED_CEILING` | `100000`, `150000` | Tokens. The one floor and ceiling of every leased agent; the floors file does not count for them. |
| `FLEETCTL_LEASED_IDLE_S` | `600` | Seconds a leased agent must sit idle past its ceiling before the force-clear. |
| `FLEETCTL_USAGE_MIN_PCT`, `FLEETCTL_USAGE_LEAN_PCT`, `FLEETCTL_USAGE_LEAN_PROJECTED_PCT` | `98`, `90`, `110` | Plan usage that calls for min; for lean; and the projected use at the reset that lean also needs ([fleetctl.md](fleetctl.md#plan-usage)). |
| `FLEETCTL_USAGE_MAX_AGE_S` | `3600` | A usage reading older than this many seconds is not used. |
| `FLEETCTL_USAGE_LOOSEN_AFTER_S`, `FLEETCTL_USAGE_LOOSEN_MARGIN_PCT` | `1800`, `5` | Seconds a mode set by usage stays at least, and how many points below its limit every window must be before it is loosened. |
| `FLEETCTL_USAGE_FILES` | unset | Comma-separated `KEY:account=/absolute/path` entries: the usage snapshots that count for each mode line, for example `FLEET_MODE:main=/run/eph-broker/usage.json`. A bad entry logs an error, keeps `FLEETCTL_RATCHET` off and turns all metrics (`FLEETCTL_METRICS`) off too, not only those about usage. |
| `FLEETCTL_RATCHET` | `off` | `on` tightens and loosens the mode by plan usage ([fleetctl.md](fleetctl.md#letting-usage-change-the-mode)), `log` only logs what it would do. Needs `FLEETCTL_MODE_PATH` and `FLEETCTL_USAGE_FILES`. Any other value logs an error and counts as off. |
| `FLEETCTL_RATCHET_PERIOD_S` | `300` | Seconds between two looks at the usage (at least 1). |
| `FLEETCTL_RATCHET_PAGE_TO` | unset | Name to DM about a mode change or usage that can't be read. Unset, or no bus: the broker log only. |
| `FLEETCTL_METRICS` | unset (off) | `carbon` sends usage, modes and agent counts to a metrics server over Carbon's plaintext protocol ([fleetctl.md](fleetctl.md#sending-numbers-to-a-metrics-server)). `off` is off; any other value logs an error and counts as off. |
| `FLEETCTL_METRICS_HOST` | unset | The metrics server's name or address. Needed with `FLEETCTL_METRICS`. |
| `FLEETCTL_METRICS_PORT` | `2003` | Its port. An invalid one logs an error and nothing is sent. |
| `FLEETCTL_METRICS_PREFIX` | `fleetctl` | What every path starts with. Dots separate levels, for example `fleet.box-a`. |
| `FLEETCTL_METRICS_PERIOD_S` | `60` | Seconds between two deliveries (at least 1). |
| `FLEETCTL_MODE_PATH` | unset (off) | Text file with the fleet's operating mode on a line like `FLEET_MODE: lean` ([fleetctl.md](fleetctl.md#the-fleet-mode)). Agents that list the mode in `stand_down_modes` are [not restarted](fleetctl.md#standing-an-agent-down-by-mode). |
| `FLEETCTL_MODE_KEYS` | unset | Comma-separated `harness=KEY` pairs for harnesses with their own mode line, for example `codex=CHATGPT_MODE`. Every other harness uses `FLEET_MODE`. A bad entry is logged and left out. |
| `FLEETCTL_MODE_AFTER_CMD` | unset | Command that `fleetctl mode set` runs after a change, without a shell or arguments, for example a script that commits the mode file ([fleetctl.md](fleetctl.md#changing-the-mode)). If it fails, the change stays. |
| `FLEETCTL_MODELS_PATH` | unset (off) | JSON file with each agent's model and effort per mode ([format](fleetctl.md#the-model-table)), read again on every question. Setting this and `FLEETCTL_MODELS_CMD` logs an error and uses neither. |
| `FLEETCTL_MODELS_CMD` | unset (off) | Command to ask instead of a file, run without a shell with the agent and the mode added. It must print one line: `model`, `model effort` or `stand-down`. |
| `FLEETCTL_MODELS_CMD_TIMEOUT_S` | `5` | Seconds `FLEETCTL_MODELS_CMD` may take. Invalid, non-positive or non-finite values log an error and use 5. |
| `FLEETCTL_RESPAWN_ON_MODE` | unset (off) | `1`, `true`, `yes` or `on` restarts an agent once, when it is idle, after a mode change that gives it another model ([fleetctl.md](fleetctl.md#restarts-on-a-mode-change)). Only rows with `respawn_on_mode`. Needs `FLEETCTL_SUPERVISE`, `FLEETCTL_MODE_PATH` and a model table; without them it logs an error. |
| `FLEETCTL_RESPAWN_ON_MODE_DRY_RUN` | unset (off) | `1`, `true`, `yes` or `on`: only log what `FLEETCTL_RESPAWN_ON_MODE` would do. |
| `FLEETCTL_HEARTBEAT` | unset (off) | `1`, `true`, `yes` or `on` runs the [fleet heartbeat](fleetctl.md#sending-heartbeats). Needs `FLEETCTL_CLEAR` and `FLEETCTL_BUS`; without them it logs an error. A dry run until the next setting is on too. |
| `FLEETCTL_HEARTBEAT_LIVE` | unset (dry run) | `1`, `true`, `yes` or `on` really sends the heartbeats. Otherwise they are only logged. |
| `FLEETCTL_HEARTBEAT_TEXT_PATH` | unset (a neutral text) | Text file with the message. `{run_id}` is required, `{name}` and `{mode}` are filled in too. |
| `FLEETCTL_HEARTBEAT_PAUSE_S` | `5` | Seconds to wait after each heartbeat message before the next one. |
| `FLEETCTL_HEARTBEAT_PAGE_TO` | unset | Name to DM about a silent agent, a failing bus or an unreadable registry. Unset, or no bus: the broker log only. |

## Runtime settings and reload inventory

Edit `settings:` in `config/broker.yaml` (or `broker.json`, selected by `BROKER_CONFIG`), then send
the broker **SIGHUP**. No restart or deployment tooling is needed. The existing example is
[`config/broker.example.yaml`](../config/broker.example.yaml). `config/settings.json` works the same way and is read on
SIGHUP too; a save on the Settings page or through its API reloads by itself. Startup precedence is the real environment, then `settings.json` when
there is one, then broker config, then `site.conf`. What the real environment sets, `settings.json` never changes. After startup, the file's runtime settings win, including over
environment defaults. Removing a runtime entry restores its startup value. `site.conf` itself is not re-read.
An invalid settings block is rejected as a whole, logged by setting name without values, and the last
good settings stay active. Malformed config files also keep the last good copy. Constraints are validated
as a separate block and retain their previous applied values on rejection.

`CONCURRENCY` resizes the **same** per-turn slot gate: growth wakes waiting turns immediately; shrink
never kills holders and only admits new turns once active ownership is below the new cap. FIFO order,
operator promotion, drain, repo locks and group caps still apply. Already launched processes keep their
timeout and grants; fresh turns/routes use live policy. Routing overrides are the final per-row layer,
above the runtime settings defaults. Reviewer model and backend settings survive full-tier selection.

This is the import/startup `os.getenv` lifecycle inventory,
checked against main. Each group shares one lifecycle; the sections above list
defaults and dynamic row/module names. In the middle column, "On demand" means the code re-reads the environment
variable when it needs it; it says nothing about whether a file reload applies.

| Settings / owner | Before runtime reload | Reload behavior now |
|---|---|---|
| `CONCURRENCY` (`app`, `dispatch`) | Fixed gate | **Hot**: in-place resize, next available turn |
| `BROKER_MAX_BODY`, `TFA_DEDUP_S`, `CD_RETRY_PENDING_TTL_S` (`app`) | Startup snapshots | **Hot** |
| `INITIAL_DEFAULT`, `RECEIVE_DEFAULT`, `INITIAL_WINDOWS`, `RECEIVE_WINDOWS`, `TICK`, `MAX_SPAWNS_PER_HOUR`, `MAX_COMPLETED`, `DM_HISTORY_MAX_CHARS`, `EVENTS_LOG_MAX_BYTES` (`coalescer`) | Startup snapshots; `windows` section already live | **Hot**; `windows` section takes precedence over window settings |
| `ROW_CONCURRENCY`, `DISPATCH_PRIORITY`, `DISPATCH_METADATA_WAIT` | On demand; group overrides already file/mtime live | **Hot** through settings too; existing row override precedence retained |
| `constraints`: turn, forward, rotation, inbox usage/price and wall-clock budgets, `progress_timeout_s` | Data re-read, consumers startup-only | **Hot**: applied to adapter/coalescer/liveness; positive fractional seconds preserved |
| `windows`, `zulip-wake`, `cd-tier`, `deploy-paths`, `pool-vikunja-ids` sections | Already SIGHUP live (`Config.LIVE`) | **Hot**, existing implementation retained |
| `model_denylist` | Startup only | **Hot**: final-launch guard, not a running-process kill switch |
| `<ROW>_BACKEND`, `<ROW>_ADAPTER`, `<ROW>_PIN`, `MR_REVIEWER_MODEL` | Startup defaults; `routing-overrides.json` already live | **Hot** for built-in templates; resolved/running routes unchanged |
| `CODE_TEST_RUNNER`, `ISSUE_CODE_TEST_RUNNER`, `INFRA_TEST_RUNNER`, `CODE_REPO_RUNNERS`, `GENERAL_SETTING_SOURCES` | Startup snapshots | **Hot** for new routes |
| `GENERAL_REPO_ALLOWLIST`, `CODE_REPO_ALLOWLIST`, `ISSUE_REPO_MAP`, `ISSUE_AUTHOR_ALLOWLIST`, `ISSUE_TRIGGERING_EVENTS`, `NATIVE_FALLBACK_MODEL`, `BROKER_PUSH_HOSTS` | Mixed startup/on-demand | **Hot** |
| `MR_REVIEW_FULL_PATHS`, `MR_REVIEW_FULL_DIFF_LINES`, `MR_REVIEW_QUICK_MAX_DIFF_LINES`, `MR_REVIEW_QUICK_PATHS`, `MR_REVIEW_QUICK_EXCLUDE_PATHS`, `MR_REVIEW_SKIP_PATHS`, `MR_REVIEW_QUICK_MODEL`, `MR_REVIEW_QUICK_MODEL_CODEX`, `MR_REVIEW_STANDARD_MODEL`, `MR_REVIEW_FULL_MODEL` | Startup snapshots | **Hot**; built-in sensitive/skip/exclusion globs retained (the sensitive ones unless `MR_REVIEW_FULL_PATHS_REPLACE` is on) |
| `TURN_CAPTURE_MAX_CHARS`, `TURN_CAPTURE_KEEP`, `TURN_CAPTURE_MAX_AGE_S`, `LOCAL_WALL_CLOCK_MULT`, `HARDKILL_REPROMPT_CAP_S`, `WORKER_SILENT_START_S`, `API_OVERLOAD_RETRY_DELAYS_S`, `TURN_CAP_PUBLISH_CLEAN_COMMIT`, `USAGE_CAP_FALLBACK_ENABLED`, `USAGE_CAP_FALLBACK_CHAIN`, `USAGE_CAP_RETRY_DELAYS_S`, `USAGE_CAP_SEVEN_DAY_THRESHOLD`, `USAGE_CAP_FIVE_HOUR_THRESHOLD`, `CODEX_USAGE_CAP_SEVEN_DAY_THRESHOLD`, `CODEX_USAGE_CAP_FIVE_HOUR_THRESHOLD`, `WORKER_ENV_PASSTHROUGH`, `MR_REVIEWER_OF_RECORD` (`cc`) | Startup snapshots | **Hot**; shared Hermes time multiplier updated too |
| `CODEX_REASONING_SUMMARY`, `CODEX_BACKEND`, `CODEX_ALLOW_PRERELEASE`, `CODEX_SANDBOX_NETWORK`, `CC_SHOW_THINKING_SUMMARIES`, `CODE_NONCLAUDE_OK`, `EPH_WIKI_SKILLS_ENABLED`, `CODE_JUDGED_BASH_ENABLED` | Mixed startup/on-demand | **Hot** for future launches |
| `CD_ENABLED`, `CD_ACCEPT_HERMES`, `CD_REVIEW_HARNESSES`, `CD_REPO_ALLOWLIST`, `CD_WORKER_BRANCH_PREFIX`, `CD_RETRY_MAX`, `AUTO_MERGE_REPOS`, `AUTO_MERGE_POLLS`, `AUTO_MERGE_POLL_S` | Mixed startup/on-demand; live cd-tier already wired to review depth | **Hot**; no change to merge authorization checks |
| `WORKER_TRY_LIMIT`, `WORKER_SAVE_COMMITS_ON_FAILURE`, `WORKER_AUTO_CONTINUE_ON_WALL_CLOCK`, `WORKER_AUTO_SALVAGE_ON_WALL_CLOCK` | On demand | **Hot**: the next failed try, kill or cleanup |
| `MR_ROUTINE_OPS_DM`, `COMMENT_RESPAWN_ENABLED`, `CONTINUE_MR_PREFIXES`, `MR_ITERATION_MAX`, `MR_NOTE_AUTHOR_ALLOWLIST`, `MODEL_LABEL_TRUSTED_CREATORS`, `REPO_INFER_RERUN_USERS` | On demand | **Hot** through settings |
| `NOTIFY_BACKEND`, `NOTIFY_WHAT`, `NOTIFY_SMTP_STARTTLS`, `EVENTS_WEBHOOK_KINDS`, `GITLAB_MR_TIMEOUT` | Startup snapshots | **Hot** |
| `REPO_CATALOG_TTL_S`, `REPO_CATALOG_HTTP_TIMEOUT`, `REPO_SUBPROJECT_REPOS`, `REPO_SUBPROJECT_STOPWORDS`, `REPO_WEAK_NAMES`, `REPO_INFER_SHORTLIST_K`, `REPO_INFER_LAYA_TIMEOUT`, `REPO_INFER_LAYA_TOP`, `REPO_INFER_LAYA_MARGIN`, `REPO_INFER_LAYA_TEXT_CHARS`, `REPO_INFER_4B_MODEL`, `REPO_INFER_4B_TIMEOUT`, `REPO_INFER_4B_MAX_TOKENS`, `REPO_INFER_4B_TEXT_CHARS` | Startup snapshots | **Hot**; existing SIGHUP catalog invalidation retained |
| `REPO_INFER_ENABLED`, `REPO_INFER_SHADOW`, `REPO_INFER_COMMENT_RERUN_ENABLED`, `REPO_PUSH_BROAD_CRED_ENABLED`, `INBOX_PUSH_ENABLED`, `REPO_DENY`, `REPO_TIER_B`, `EPH_WRITE_GRANTS_ENABLED`, `EPH_WRITE_GRANT_CODEX_ENABLED`, `EPH_WRITE_GRANT_TTL_S` | On demand | **Hot** |
| `MENTION_HANDOFF_ENABLED`, `MENTION_HANDOFF_DEDUP_S`, `MENTION_HANDOFF_PROJECTS` | Mixed startup/on-demand | **Hot** |
| `ZULIP_WAKE_ENABLED`, `ZULIP_AUTOREPLY_ENABLED`, `ZULIP_WAKE_SENDERS`, `ZULIP_WAKE_BOT_SENDERS`, `ZULIP_AUTOREPLY_EXCLUDE`, `ZULIP_AUTOREPLY_TEXT`, `ZULIP_AUTOREPLY_WINDOW_S`, `ZULIP_WAKE_POLL`, `ZULIP_AUTOREPLY_POLL`, `ZULIP_RECONCILE_S`, `ZULIP_MAX_AGE_S`, `ZULIP_HISTORY_TIMEOUT_S`, `ZULIP_REGISTRY_TTL_S`, `ZULIP_BOT_CACHE_TTL_S` | On demand | **Hot** on next reconciliation/listener launch; enabling after an all-off startup starts one reconciliation loop; existing listeners keep launch arguments |
| `BROKER_HMAC_MODE`, `BROKER_STREAM_ENABLED`, `BROKER_STREAM_MAX`, `BROKER_STREAM_MAX_S`, `BROKER_ACTIONS_ENABLED`, `BROKER_STEER_MID_TURN`, `TICKET_URL_TEMPLATE`, `DASH_INSTANCE_NAME`, `AGENT_DM_RECIPIENTS`, `AGENT_DM_DENY` | On demand | **Hot**; new requests/turn grants only |
| `PORT`, `BIND_HOST`, `BROKER_CONFIG_DIR`, `BROKER_CONFIG`, `BROKER_SITE_ENV`, `CONFIG_DIR`, `PROMPTS_DIR`, `APPROVED_PROMPTS`, `APPROVED_OWN_PROMPTS`, `ROUTES_PATH`, `ROUTING_OVERRIDES_FILE`, `BROKER_PROVENANCE_PATH`, `BROKER_PROVENANCE_NEUTRAL`, `BROKER_INBOX_ACCOUNTS`, `BROKER_STATE_PATH`, `BROKER_DRAIN_ON_NEW_JOURNAL`, `BROKER_RESTART_BUTTON`, `EVENTS_LOG`, `COMPLETED_PATH`, `PENDING_MAX_AGE`, `BROKER_MODULES`, `BROKER_MODULE_<NAME>_*`, `XDG_STATE_HOME` | Bootstrap | **Needs restart**: listener, journal recovery, prompt authority and child-process wiring; not runtime policy |
| `WORKTREES_ROOT`, `TMPDIR`, `SESSION_ARCHIVE_DIR`, `TURN_CAPTURE_DIR`, `FLEET_USAGE_FILE`, `SPAWN_MODELS_JSON`, `VLLM_CC_ENV`, `FLEET_MODEL_SH`, `SPAWN_SH`, `BROKER_MCP_SH`, `NOTIFY_ZBUS`, `NOTIFY_ZBUS_ENV`, `HERMES_BIN`, `HERMES_HOME_ROOT`, `CODEX_BIN`, `CODEX_HOME_ROOT`, `CODEX_AUTH_FILE`, `ZULIP_THREAD_ROOT`, `ZULIP_STATE_DIR`, `ZULIP_REGISTRY_PATH`, `ZULIP_MCP_SCRIPT`, `ZULIP_UV_BIN` | Bootstrap paths | **Needs restart**: executable, credential and storage roots stay fixed |
| Row `*_REPO`, `*_REPO_PATH`, `*_WORKTREE_BASE`, `*_MCP_CONFIG`, `INBOX_MCP_CONFIG_DIR`, `CODE_BROWSER_MCP_CONFIG`, `WIKI_CONTENT_SUBDIR`, `*_PUBLISH_REF`, `*_MR_TARGET_REF`, `*_BRANCH_PREFIX`, `CODE_REPO_RUNNER_SEEDS`, `TFA_CWD_BASE` | Bootstrap repo wiring | **Needs restart**: repository/publish authority and filesystem roots |
| Row `*_AGENT`, `*_ASSIGNEE`, `*_ROW_LABEL`, `*_ROW_SOURCE`, `*_ZBUS_ENV`, `INFRA_GENERAL_LABEL`, `GITHUB_ISSUE_SOURCE`, `GITLAB_ISSUE_SOURCE`, `GITHUB_BOT_LOGIN`, `<ROW>_GIT_NAME`, `<ROW>_GIT_EMAIL`, `<ROW>_GIT_IDENTITY_ENABLED`, `DEV_VIKUNJA_UID`, `MENTION_HANDOFF_USER`, `MENTION_HANDOFF_UID`, `RERUN_CALLER`, `PARKED_LABEL_ID` | Bootstrap identities | **Needs restart**: routing, provenance and audit identity must stay consistent |
| `OPS_HANDLE`, `OPERATOR_DM_HANDLE`, `CD_ANSIBLE_HANDLE`, `INFRA_MR_NOTIFY_HANDLE`, `CD_MR_AUTHOR`, `NOTIFY_SMTP_USER`, `NOTIFY_EMAIL_FROM`, `NOTIFY_SMTP_HOST`, `NOTIFY_SMTP_PORT`, `NOTIFY_WEBHOOK_URL`, `EVENTS_WEBHOOK_URL`, `GITLAB_API`, `GITLAB_WEB_URL`, `REPO_CATALOG_NS`, `REPO_INFER_4B_URL`, `BROKER_STREAM_GROUP`, `BROKER_STREAM_USER_HEADER`, `BROKER_STREAM_GROUPS_HEADER`, `BROKER_STREAM_GROUPS_SEP`, `BROKER_ACTIONS_GROUP`, `BROKER_ACTIONS_PROXY_HEADER`, `BROKER_ACTIONS_AUDIT_HANDLE` | Bootstrap endpoints/identities | **Needs restart**: external endpoint and trusted-proxy identity wiring |
| `BROKER_AUTH_MODE`, `BROKER_OIDC_ISSUER`, `BROKER_OIDC_CLIENT_ID`, `BROKER_OIDC_PUBLIC_URL`, `BROKER_OIDC_SCOPES`, `BROKER_OIDC_USER_CLAIM`, `BROKER_OIDC_GROUPS_CLAIM`, `BROKER_OIDC_SESSION_MAX_AGE_S`, `BROKER_OIDC_SESSIONS_PATH` | Bootstrap sign-in | **Needs restart**: checked once at startup |
| `BROKER_ACCESS_FILE`, `BROKER_ACCESS_ADMIN`, `BROKER_ACCESS_TOKENS` | Bootstrap access | **Needs restart**: only the contents of the rules file are read live |
| `REPO_CATALOG_CACHE`, `REPO_CLONE_ROOT`, `REPO_ALIASES_FILE`, `REPO_CRED_FILE`, `REPO_LOCAL_ROOTS`, `REPO_LOCAL_DIRS`, `REPO_LOCAL_MAP`, `REPO_COMPANIONS_FILE`, `REPO_INFER_SHADOW_LOG`, `LAYA_PICK_SOCK`, `EPH_WRITE_GRANT_DIR`, `EPH_WIKI_SKILLS_DIR`, `BROKER_STREAM_HISTORY`, `BROKER_STEER_ROOT`, `FLEET_STATUS_PATH`, `FLEET_MD_PATH`, `SUPERVISOR_STATUS_PATH`, `FLEET_STATUS_GEN` | Bootstrap paths | **Needs restart**: cache, journal, IPC and checkout locations; file contents may have their own reload contract |
| `WORKER_READ_WRAPPER`, `LAUNCHER_BACKEND`, `LAUNCHER_FLEET_HOST`, `LAUNCHER_FLEET_HARNESS`, `LAUNCHER_PROMPT_FILE`, `LAUNCHER_LEASE_PATTERN`, `MODEL_LABEL_ALIASES`, `MODEL_BARE_LABELS`, `MODEL_SECRETS`, `EPH_WRITE_DOCKER_SYNC_WRAPPER` | Startup; worker grants and label names are built once | **Needs restart** |
| `trackers` | Startup: the rows and addresses are built once | **Needs restart** |
| `EPH_WRITE_BUNDLES`, `EPH_WRITE_WRAPPERS`, `EPH_WRITE_AUDIT_TAGS` | Infrastructure live-write policy | **Needs restart**: comma lists of grant bundles (default none), bare wrapper names (default `mcp-rw.sh`) and journal tags (default `mcp-rw`); [defaults and examples](configuration.md#infrastructure-live-write-grants) |
| `EPH_WRITE_WRAPPER_USAGE` | Usage line and owned bundles per extra write wrapper | **Needs re-render and re-sign**: the infra prompts list each granted wrapper with its line; [how to add a wrapper](configuration.md#naming-extra-wrappers-in-the-infra-prompts) |
| `WORKER_SANDBOX`, `EPH_GATE_NONSECRET_PATHS`, `EPH_GATE_TEST_ENV_ALLOW`, `EPH_GATE_TEST_COMMANDS` | On demand | **Hot** for future launches; unavailable bubblewrap, invalid path-exception policy and invalid test commands are rejected |
| `EXTRA_SECRET_FILE_GLOBS`, `WORKER_COMMANDS_UNBLOCKED` | Startup; deny lists are built once | **Needs restart**: an invalid value refuses startup |
| `WORKER_KEEP_REPO_INSTRUCTIONS`, `MR_REVIEW_FULL_PATHS_REPLACE` | Startup | **Needs restart**: a value that is not a boolean is logged as an error and keeps the default |
| `WORKER_SANDBOX_EXTRA_RO`, `WORKER_SANDBOX_HIDE`, `WORKER_SANDBOX_SECRET_ROOTS`, `WORKER_MCP_SSH_CONFIG`, `WORKER_MCP_SSH_CONTROL_BASE`, `WORKER_MCP_SSH_FILES`, `WORKER_MCP_RESOLVER_FILES`, `WORKER_MCP_SERVER_PATHS`, `EPH_WRITE_RELAY_HIDE`, `EPH_WRITE_RELAY_SECRET_ROOTS`, `EPH_WRITE_RELAY_SSH_CONFIG`, `EPH_WRITE_RELAY_SSH_FILES`, `EPH_WRITE_RELAY_VISIBLE`, `CODE_PORTCULLIS_HOOK`, `CODE_PORTCULLIS_GATE_DIR`, `CODE_PORTCULLIS_ADDRESS`, `CODE_PORTCULLIS_BIN`, `CODE_FLOOR_JUDGED`, `CODE_FLOOR_RUN_ONLY`, `GIT_CONFIG_GLOBAL` | Bootstrap paths | **Needs restart**: filesystem/exec roots remain fixed |
| `HMAC_SECRET_ENV`, `RERUN_TOKEN_ENV`, `CATALOG_REFRESH_TOKEN_ENV`, `GITLAB_MR_TOKEN_ENV`, `GITLAB_WEBHOOK_TOKEN_ENV`, `GITLAB_ISSUE_TOKEN_ENV`, `GITLAB_MERGE_TOKEN_ENV`, `GITLAB_PUSH_TOKEN_ENV`, `GITHUB_TOKEN_ENV`, `GITHUB_WEBHOOK_SECRET_ENV`, `EVENTS_WEBHOOK_SECRET_ENV`, `NOTIFY_WEBHOOK_SECRET_ENV`, `NOTIFY_SMTP_PASSWORD_ENV`, `BROKER_ACTIONS_PROXY_SECRET_ENV`, `BROKER_OIDC_CLIENT_SECRET_ENV`, `BROKER_READ_TOKENS`, `BROKER_PANE_PASS_KEY_ENV` | Bootstrap credential variable names | **Needs restart**: names only, not secret bytes |
| The variables named by those credential selectors, `VIKUNJA_TOKEN`, backend auth variables | Secret values, already read at use/launch | **Secret**: environment/credential provisioning only, never broker config |

`routes`, `capabilities`, `provenance` and `inbox-accounts` sections are bootstrap definitions, not live policy.
Standalone bridges, CLI tools, worker hooks and optional viewer processes have their own environments;
their `VIKUNJA_URL`, `LAYA_MODEL`, `LAYA_PYTHONPATH` and harness-owned/pass-through variables do not configure
the running broker. Bootstrap/unknown keys in a reload are logged when changed and are not applied.

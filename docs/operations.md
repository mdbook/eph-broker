# Operations

For a planned restart, use the button on the [Settings page](#restarting-from-the-settings-page), or the authenticated
[durable drain](drain.md) by hand: enable it,
wait on the documented health values while current workers finish, restart with
the same journal, verify the persisted flag, then disable it. New intake waits
durably. Queued/pending work may be nonzero during a safe coalesced-worker restart;
detached TFAs need separate accounting. This workflow requires the drain-capable
version and configured persistent storage.

If a restart leaves `drain.recovery_required` nonzero (an interrupted worker launch
was held), dispatch is blocked broker-wide until you settle it with
`POST /reconcile` (see [drain.md](drain.md#settling-an-interrupted-launch-post-reconcile)).
A restart is a `one-way door` into that state: the remedy the runbook gives for a
wedge is exactly what creates it. Note also that `Restart=on-failure` does NOT
restart the unit after a clean SIGTERM, so killing a stuck broker leaves the unit
`inactive (dead)` and needing a manual start.

Day-to-day running: where the logs go, what to reload and how, what the dashboard shows, and how to re-run a
ticket by hand. Installation is in [install.md](install.md).

## Restarting from the Settings page

When a change waits for a restart, the bar on the Settings page has the button **Restart when they are done**. The broker then
takes no new work, waits until the running work is done, saves the queue and leaves with exit code 75, and the service manager
starts it again. The bar shows how many runs are left. **Cancel the restart** works until the broker leaves, and so does
**Resume** on the dashboard. New tickets wait in the queue meanwhile and start after the restart. A broker that was paused
before is paused afterwards too.

It also waits for a merge that is being decided, a pipeline that is being handed on and a result that is being posted, so it can
take some minutes more after the last run. When the broker doesn't answer for a minute after it left, the page shows the command
that starts it.

- **systemd:** the broker asks systemd whether it starts the unit again, so the unit needs `Restart=on-failure`, as in the
  shipped one, or `Restart=always`. It also needs 75 to count as a failure: not in `RestartPreventExitStatus`, nor in
  `SuccessExitStatus` with `on-failure`. More than `StartLimitBurst` starts in `StartLimitIntervalSec` (5 in 300 seconds in the
  shipped unit) keep it down.
- **A container or another service manager:** the broker can't see whether something starts it again, so there is no button, only
  the command. With a restart policy such as `restart: unless-stopped`, set `BROKER_RESTART_BUTTON=on`.
- **Without a saved queue** (no `BROKER_STATE_PATH`) the waiting tickets are lost. The page says how many and asks first.
- `BROKER_RESTART_BUTTON=off` takes the button away.

Agents that the launcher started outside the broker keep running and are not waited for. Restarting needs `broker.setup`, and
each start and cancel is logged with the name of who did it.

## Logs

The broker logs to stderr, one line per event, as `<timestamp> <message>`. Under the shipped systemd unit
that's the journal.

```sh
journalctl -u eph-broker -f
```

Most lines start with an upper-case tag, so they're easy to grep for.

An admitted worker that has not launched its first harness turn after five minutes emits
`NO-FIRST-TURN key=...` and alerts ops once per spawn. Time spent waiting for a free turn slot or a
repository lock does not count: a waiting subject never alerts, and the five minutes start again when its
wait ends. The seconds in the alert count from that point, or from admission if the subject never waited.
Only confirmed delivery marks the alert sent. Failed or rate-limited sends retry after 30 seconds,
doubling the delay up to five minutes, with at most one send in flight per spawn. Each worker subject
has its own notification throttle bucket. Retries stop if the first harness turn launches or the worker closes.
It does not kill the worker or flag a healthy long first turn; the wall-clock and liveness
backstops remain separate. When this alert fires, look for a stuck setup step (worktree cut, ticket fetch,
test environment), not a queue. The dashboard and `GET /runs/<subject_key>` show queued subjects as waiting.
Echo and completed-run dedup drops name the subject and their refusal reason at INFO level.
After a `continue-mr:` push, the broker queues a review pinned to the new head, waiting for
an older live reviewer to close rather than forwarding into it.

| Tag | Meaning |
|---|---|
| `INGEST` | an event was accepted or rejected at the door |
| `echo-guard DROP` / `echo-guard ADMIT` | an agent-authored event was dropped, or let through as a handoff |
| `ROUTE key=... decision=...` | what the coalescer did with an event: spawn, forward, collect or drop |
| `SPAWN` | a worker is starting |
| `DEDUP-DROP` / `DEDUP-CLEAR` | an event for an already-finished ticket was dropped, or a human re-armed it |
| `TURN-CAP`, `HARD-KILL` | a worker hit its turn cap, or was killed for running too long or showed no sign of life twice |
| `SILENT-START` | a Claude Code worker showed no sign of life after its launch and is started once more (`WORKER_SILENT_START_S`) |
| `COMMENT-RESPAWN` | a human comment restarted a ticket |
| `OPS-RERUN` | a `/rerun` request, accepted or refused |
| `OPS-MESSAGE` / `OPS-MESSAGE REJECT` | a `/message` request that was queued (caller, subject key and text length, never the text), or one with a bad or missing token |
| `RECONCILE-REQ` | a `/reconcile` request settling an interrupted launch or a stuck event, accepted or refused |
| `WEB-ACTION` / `WEB-ACTION REJECT` | a dashboard action: who, what, on which run, and the result (or why it was refused) |
| `WORKER CANCEL` | a run was cancelled from the dashboard |
| `HMAC-CHECK` | the signature result for a `/event` call, in `log` and `enforce` modes |

Escalations (an unparseable worker result or a refused start, for example) also go to `OPS_HANDLE` through
the channel `NOTIFY_BACKEND` picks (webhook, email or zbus; see
[configuration.md](configuration.md#notifications)). By default, or without a working channel, they're only in
the log.

## When the tracker or GitLab is down

A worker's result is written to the journal (`BROKER_STATE_PATH`) before the broker comments it on the ticket, and
stays there until the comment posts. A failed comment is tried again after 1, 5 and 15 minutes, then every hour, also
after a restart and during a drain. The third failure alerts ops. A late comment says when its result is from. A
restart at the wrong moment can post the same comment twice. The log lines start with `result outbox:`. Without a
journal the queue is in memory only. A GitLab or GitHub issue whose token is not set gets no comment and no retry.

If GitLab answers 5xx or not at all when a merge request is opened, the broker tries four more times in about a
minute. If that or anything else stops the merge request, ops gets an alert and the ticket a comment, both with the
branch name. The branch is already pushed: open the merge request by hand. With no GitLab token set, only the ticket
comment is made.

## State on disk

| File | What it is |
|---|---|
| `EVENTS_LOG` | Every event that passed the echo guard and the routing check, one JSON object per line with `ts` and `subject_key`. Useful for seeing exactly what your tap sent. Mode 0600; at `EVENTS_LOG_MAX_BYTES` it becomes `events.jsonl.1`, replacing the previous one. |
| `broker-state.sqlite3` (`BROKER_STATE_PATH`) | The journal: queued events, workers armed or running, tickets that already finished a run (what stops agents from re-firing them), the drain switch, results still to be posted, and the kind and repo of each ticket's last run. Mode 0600, one broker per file. See [drain.md](drain.md). |
| `oidc-sessions.json` (`BROKER_OIDC_SESSIONS_PATH`) | Who is signed in, only with `BROKER_AUTH_MODE=oidc`. Mode 0600. Without it everybody has to sign in again. While it can't be read, the broker leaves it alone and tries again. A broken one is renamed to `oidc-sessions.json.unreadable`. |
| `access/access-last-good.json` beside the journal | The last good [access rules](configuration.md#access-rules), only when there is a rules file. Mode 0600. They stay in force while the file is broken or gone, so don't delete it to fix a mistake in the file. |
| `access/access-log.jsonl` beside the journal | Who changed or used access, one JSON object per line, only when there is a rules file. Mode 0600; at 5 MB it becomes `access-log.jsonl.1`, replacing the previous one. The folder `access` has mode 0700, is made at startup also without a rules file, and is hidden from sandboxed workers. |
| `access/access-seen.json` beside the journal | Who came by, for the Access page and "View as": name, groups and last visit, when each token was last used, when an agent was first seen. Only with a rules file. Mode 0600. Delete it any time, it fills up again. |
| `completed.json`, `pending.json` | What older versions kept instead. The first start with a journal imports them, and after that they are neither read nor written. |

The journal lives next to `EVENTS_LOG` when you set `EVENTS_LOG` explicitly, which you should (the shipped
unit uses `/var/lib/eph-broker/`). With neither path set there is no journal, and all of this is lost at a restart. Worktrees go under `WORKTREES_ROOT` and per-row directories such as
`~/.cache/eph-general-worktrees`, and are removed when the worker exits. So is each run's temp folder
([worker-runtime.md](worker-runtime.md)).

Several brokers, also on other machines or under other accounts, can share a base repo. A broker removes only the
worktree entry at its own subject's path and never runs `git worktree prune` there, because prune drops every entry
whose folder isn't visible from that machine and account. Give each broker its own worktree roots, with paths that
differ. If somebody deletes worktree folders by hand, their entries stay until that subject runs again or until you
prune on a machine that can see all checkouts of the repo.

### Git ownership and legacy safe-directory cleanup

Every harness receives `safe.directory=<worktree root>` through `GIT_CONFIG_COUNT`, `GIT_CONFIG_KEY_N`
and `GIT_CONFIG_VALUE_N`. This command-scope setting trusts only that worker's canonical repository root, including
on resumed turns, without racing on `~/.gitconfig.lock`. Existing harness history-signature safeguards
remain in force. The broker neither appends nor removes global entries during spawn or teardown.
Wiki workers retain trust in their worktree root while running in a content subdirectory. Persistent
read-only `workdir` rows get no extra Git trust.

After upgrading from global registration, run this one-time cleanup as the broker service user, from the
installed source directory. Supply all your configured worktree roots, including per-row overrides:

```sh
python3 worktree.py --prune-safe-directories /var/cache/eph-broker/worktrees /var/cache/eph-broker/reviews
```

Only nonexistent paths strictly below those roots are removed. Live paths, symlinks, wildcard entries,
the roots themselves and unrelated settings stay intact. Duplicate stale values are removed together.
The command honors `GIT_CONFIG_GLOBAL` (and skips `/dev/null`), retries config-lock contention briefly,
then fails visibly if it cannot update the file. Rerunning it is safe. No cleanup is needed for new workers.

## Reloading config

`SIGHUP` re-reads every `config/*.json` except the `*.example.json` templates, which the broker never reads.

```sh
systemctl kill -s HUP eph-broker
```

| File (or broker.yaml section) | On `SIGHUP` |
|---|---|
| `windows.json` | Applies right away |
| `zulip-wake.json`, `pool-vikunja-ids.json` | Applies right away |
| `cd-tier.json`, `deploy-paths.json` | Applies right away |
| Runtime `settings`, `model_denylist` in broker config | Applies to future requests/turns/routes; environment values are startup defaults |
| `constraints.json` or `constraints` section | Applies to adapter/coalescer/liveness; fractional durations stay fractional, running invocations keep their timeout |
| `approved-prompts.json`, `approved-own-prompts.json` | Read at every worker start, so no reload or restart needed |
| Bootstrap settings, `routes.json`, provenance, inbox accounts, `config/site.conf` and the environment | Restart the broker. See [the lifecycle inventory](settings.md#runtime-settings-and-reload-inventory) |

A bad edit never takes the broker down. A file that can't be read or parsed, or a `windows` value that isn't a
number of seconds, is logged as an error and the broker keeps the last good copy of that file. A broken
broker.yaml keeps the whole previous broker.yaml. Invalid runtime settings or constraints keep the previous
applied block. A malformed explicit broker config refuses startup; it is not silently ignored.

## Health and the dashboard

`GET /health` returns counters as JSON: pending and live workers, events dropped by the echo guard, events
rejected by routing, deduplicated events, the HMAC mode with its pass and fail counts, and the run event
counters ([events.md](events.md)). A `zulip` block with the listener counters is there only when
`ZULIP_WAKE_ENABLED` or `ZULIP_AUTOREPLY_ENABLED` is on. A `fleetctl` block is there only while a part of the fleet
control plane runs; `GET /fleetctl/status` has the state of each agent ([fleetctl.md](fleetctl.md#health-and-status)).
`worker_sandbox` is the mode new worker launches use right now: `bwrap`, `off`, or `invalid` when the sandbox check fails.

The dashboard is at `/dash.html` (a bare `/` redirects there). `/dash` and `/state` return the same data as
JSON. It's read-only and by default has no login, so put it behind your proxy's auth or turn on
[the broker's own sign-in](configuration.md#signing-in-with-openid-connect).

`GET /runs/<subject_key>` answers for one ticket or chat, for scripts and n8n that want to check on a run. URL-encode
the key (`github:owner/repo#45` is `/runs/github:owner%2Frepo%2345`, since a bare `#` never reaches the server).

```json
{"ok": true, "subject_key": "vikunja:task:42", "status": "running", "row": "code",
 "live": {"key": "vikunja:task:42", "state": "open_running", "forwards": 0, "events": 1, "buffered": 0, "expire_in": 41.2},
 "pending": null,
 "worker": {"key": "vikunja:task:42", "run_id": "0f3c9a1e", "session": "5b1f0c2e", "turns": 3, "tokens": 48211,
            "forwards": 0, "in_turn": true, "done": false, "turn_age": 12.4},
 "completed_at": null}
```

`status` is `pending` (collecting a burst before the worker starts), `waiting` (queued on a repo lock or
the global turn cap; `live.waiting` names the reason), `running` (in a turn), `idle` (warm, waiting
for follow-ups), `closing`, or `completed` (finished and not started again since). `row` is the routing row while
the subject is pending or live. A subject the broker doesn't know gets a 404 with `status: unknown`, and a key that
isn't printable ASCII or is over 512 characters gets a 400. `completed` is remembered for the most recent
subjects only (the same list that stops a closed ticket from starting again), and it survives a restart when
the broker has a journal ([State on disk](#state-on-disk)). Like the dashboard it has no login, so it sits behind the same proxy.

The dashboard has Now, Runs, Queue and Fleet views plus a full Settings page. Desktop navigation keeps
Settings in the header gear beside the theme button. On phones, a bottom tab bar holds every view
and any configured viewer modules; Settings stays in the top bar gear and holds the theme switch.
Underlined sub-tabs keep their selection in the URL hash for reload, back and forward. Use Tab to reach
the selected sub-tab, then Left/Right or Home/End to change it.

- **Now** keeps the count strip and Needs you above Running / Queue / Recent sub-tabs
  (`#now/running`, `#now/queue`, `#now/recent`). Queue counts link to the full Queue view. Its short preview
  shows up to three items per stage with ticket, available title, source, age and held reason. Titles come
  from intake metadata or known sessions; missing titles and legacy ages are not guessed. Broker counters
  sit behind **Details**; the raw JSON is at `/state`.
- **Runs** lists running, waiting and finished runs, with search and a details panel. A run opens at
  `#run/<key>` in the same view as an [agent](agent-directory.md), also without the Agents module: the live transcript
  (needs `BROKER_STREAM_ENABLED`) with a message box and **Cancel run**, or the recording of a run that has ended with
  **Run again** and the model for it. Without a session in the address a run that has ended opens its newest recording.
  Each step is one line, opened it has the arguments and the whole result. **Run details** has the
  ticket, the merge request the worker opened, status, times, tokens, the model and why it was picked, and the other
  sessions of the ticket. **Everything** adds session and turn bookkeeping, the backend, step count and session id. The page
  shows no raw JSON: values are fields, tables or an indented outline.
  An ended run says **Ended**, whether the work succeeded or not: the worker's comment on the ticket says which. A merge
  request shows only if it was opened after the update to this version.
  **Running** only ever means a real worker. A subject queued on a repo lock or turn slot shows **Waiting** with
  the reason, and setup before a worker is registered shows **Starting up**. Repo lock scope is
  [configurable per route](routing-overrides.md).
- **Queue** is the full queue and control surface, with Next up / Waiting to start / By source sub-tabs
  (`#queue/next`, `#queue/waiting`, `#queue/source`). Next up is arrived but not admitted, including events
  still coalescing. Waiting to start is admitted without a worker, with each item's blocker in words.
  Each launch appears in only one stage. Follow-up work for a ticket whose previous worker is closing,
  closed or parking stays in Next up, labelled as waiting for the previous worker to tear down (or for
  draining to end). Durable intake requires `BROKER_STATE_PATH`.
- Set `DASH_INSTANCE_NAME` to label the page (for example `staging`), and `TICKET_URL_TEMPLATE` to an http(s)
  URL to get **Open ticket** links.
- **Fleet** is optional and only useful if you also run long-lived agents with their own status file; see
  [configuration.md](configuration.md#the-dashboard). It contains the agent table, not worker settings.
- **Settings** has Repos, Work (kinds of work and limits), Modules, Display, Access and All settings, see
  [configuration.md](configuration.md#the-settings-page-and-its-file).

## Finding the result of a GitLab issue

The broker comments on the issue with the worker's summary after each turn, `blocked` reasons included, and
says so when it can't start a worker because the project isn't in `ISSUE_REPO_MAP`. The MR quotes the same
summary and closes the issue when it's merged. Comments need `GITLAB_ISSUE_TOKEN` or `GITLAB_MR_TOKEN`; with
neither, nothing is posted.

A few things still only show up off the issue: a worker that crashed or returned no result, and the reviewer's
verdict (a note on the MR). For those, look at `/runs/<key>` (for example `/runs/gitlab:group%2Fapp%237`), the
dashboard, the broker's log, and the `run.finished` and `run.escalated` run events ([events.md](events.md)).

## Re-running a ticket

`/rerun` and comment re-runs work for tracker tickets only. To run a GitLab issue again, open a new issue.

A ticket that finished a run won't start again from agent activity. A human can edit or reassign it in the
tracker, or comment on it ([agent-refire.md](agent-refire.md) has the rules). You can also call `/rerun`
yourself.

```sh
curl -s -X POST 127.0.0.1:8787/rerun \
  -H "X-Broker-Rerun-Token: $BROKER_RERUN_TOKEN" \
  -d '{"task_id": 42, "note": "The config file is in /etc/app, try again"}'
```

The ticket has to be open, readable through `BROKER_MCP_SH`, and routed to a row that supports re-runs (the
code, general and infrastructure assignee rows, or the `eph:` labels). Otherwise, or if a worker is already
live or pending on it, the call returns 409 and arms nothing. The note is passed to the new worker along with
the ticket. Add `"model": "opus"` (any name a `model:` label accepts) to run just this run on that model; a row that
pins its model refuses it with 409.

A ticket with `WORKER_TRY_LIMIT` (default 2) failed tries in a row is stopped: the broker no longer dispatches
it, comments on it once, alerts ops, and lists it under **Needs you** on the dashboard as
`stopped: N failed tries`. A failed try is a launched worker that crashed, hit the wall-clock timeout, or ended
without a result envelope (a turn-cap stop included). Any result, `done` or `blocked`, clears the count. A plain
`/rerun` on a stopped ticket returns 409. After you rewrite or fix the ticket, add `"reset_tries": true` to start
a fresh count, or `"try_limit": 5` to also give this ticket its own limit (`0` = no limit) until a run returns a
result. The dashboard's **Reset and run again** button sends `reset_tries`. The log lines are `TRY`, `TRY-STOP`
and `TRY-RESET`, and `GET /runs/<key>` answers `status: stopped` with the reason. A stop caused by a change to the
limit itself (a lowered `WORKER_TRY_LIMIT`, the limit turned back on, or a per-ticket limit the count already
reaches) gets the same single comment and alert on the next scheduler pass. The ledger records a delivery ack
for the comment and for the alert separately. The comment goes first and its ack is written as soon as it went
out, before the alert is tried, so a restart in the middle of the alert repeats only the alert. The alert counts
only as a real delivery: a send the notify rate limiter suppressed stays pending. A sink that fails is
retried on a later pass (backoff 1, 5, 15, then every 60 minutes, logged as `TRY-STOP ... not delivered`)
without repeating the one that worked, and a stop still undelivered at a restart is delivered after it. Only Vikunja tickets are counted for now, since `/rerun` and the
dashboard reset reach only those; GitLab and GitHub issue keys are never stopped.

## Messaging a running worker (`/message`)

`POST /message` hands a message to a worker that is already running, for a script or an agent lead that has no
dashboard login. It takes the same `X-Broker-Rerun-Token` as `/rerun`.

```sh
curl -s -X POST 127.0.0.1:8787/message \
  -H "X-Broker-Rerun-Token: $BROKER_RERUN_TOKEN" \
  -d '{"subject_key": "vikunja:task:42", "text": "Please cover the empty-list case too"}'
```

| Status | Meaning |
|---|---|
| 200 | `{"ok": true, "subject_key": "vikunja:task:42", "queued": true}`: queued for the worker |
| 400 | the body is not a JSON object, `subject_key` or `text` is missing or empty, or `text` is over 4000 characters |
| 401 | the token is missing or wrong, or `BROKER_RERUN_TOKEN` is unset |
| 409 | no live worker on that subject; the message is not kept (use `/rerun` with a `note` instead) |

Delivery is the same as the dashboard's **Message** action, UNTRUSTED framing included: after the worker's next
tool call where the harness supports it, otherwise at its next turn (see
[Dashboard actions](configuration.md#dashboard-actions)). The worker and the conversation view see it as sent by
`api:<RERUN_CALLER>`. It works whether or not `BROKER_ACTIONS_ENABLED` is set.

## Settling an interrupted launch (`/reconcile`)

A restart between a committed worker launch and its external effect leaves the launch held in
`coalescer.recovery`, reported as `drain.recovery_required` / `drain.recovery_subjects`. It is a hard guard:
while any entry exists, intake, the spawn tick and `/rerun` all refuse, so one ambiguous launch blocks all
dispatch. `POST /reconcile` is the supported exit (same `X-Broker-Rerun-Token` as `/rerun` and `/drain`).

```sh
curl -s -X POST 127.0.0.1:8787/reconcile \
  -H "X-Broker-Rerun-Token: $BROKER_RERUN_TOKEN" \
  -d '{"subject_key": "vikunja:task:42", "decision": "retry", "note": "no MR opened, safe to retry"}'
```

Decide from the evidence: `retry` re-arms the retained intent (the launch did not take effect, or you accept
a duplicate); `abandon` drops it and marks the subject completed so it never re-spawns on its own. An unknown
subject is 409 and a bad decision is 400; both leave the guard intact. An optional `note` must be a string (a
non-string is 400 and, being validated before any state moves, leaves recovery untouched). It is a decision,
never an automatic clear - the durable ambiguous state is deliberate, so nothing here ever duplicates an
ambiguous prior launch on its own. Full detail in
[drain.md](drain.md#settling-an-interrupted-launch-post-reconcile).

### A stuck event

An event whose handling fails in an unexpected way, or is cut off by a restart, also stops all dispatch. Ops gets one
alert with its number, `/health` answers 503 and lists it in `drain.dispatching_ids`. Look in the log for the cause and
check whether the event took effect, then settle it by that number:

```sh
curl -s -X POST 127.0.0.1:8787/reconcile \
  -H "X-Broker-Rerun-Token: $BROKER_RERUN_TOKEN" \
  -d '{"intake_id": 17, "decision": "abandon", "note": "the ticket was already assigned"}'
```

`retry` handles the event again, `abandon` deletes it. Dispatch goes on at once, without a restart.

A launcher that does not start and a mention whose assignment fails do not stop anything: the ticket gets a comment,
ops gets an alert, and other tickets keep running.

## Continuing an open MR (fix rounds)

A code or general ticket normally gets a worktree cut from the target branch, and its commits land on a fresh
feature branch with a new MR. To make a fix round update an MR the broker already opened, add a bare line
`continue-mr: <branch>` to the ticket description (its own line, parsed like the `repo:` line). The broker then
cuts the worktree from that branch and pushes the worker's commits back onto it, so the existing MR updates in
place and no new MR is opened. The push is a plain fast-forward push, never forced: if the branch moved after the
cut, the push is rejected and `OPS_HANDLE` is alerted. Only branches under `CONTINUE_MR_PREFIXES` (default `eph/`,
the namespace the broker publishes to) are eligible, and never the MR target branch. Any other branch, or one that
cannot be fetched, is refused before a worker is spawned, with a comment on the ticket.

## Which commit an MR review covers

A review can wait in the queue, for example through a drain, while someone pushes to its MR. When it launches, the
broker asks GitLab for the MR's state and current head (with `GITLAB_MR_TOKEN`) and reviews that commit. The
worktree must be cut at exactly that sha, and the verdict is recorded for it.

- If the cut doesn't match, the broker reads the head once more and tries one more cut if it changed. If it still
  doesn't match, it posts "Review skipped: diff unavailable" on the MR and alerts ops.
- If GitLab can't be asked, the review uses the head it was queued with.
- A closed or merged MR is skipped with a log line only (`MR is merged -> review skipped`). It isn't marked
  completed, so it can be reviewed again if the MR is reopened.
- The automatic re-review after a BLOCK follows the same rule. If the head moved, its brief names the commit the
  earlier findings were written against.

## Working from a non-default branch (`base:`)

By default a code or general worktree is cut from the repo's default branch. To start from another branch, for
example to fix review findings on an open MR's branch or to merge `main` into a release branch, add a bare line
`base: <branch>` to the ticket description (its own line, parsed like the `repo:` line; a leading `origin/` is
ignored). The broker fetches that branch from `origin` with an explicit refspec and cuts the worktree from it, and
the worker's new MR targets that branch instead of the default branch. The default branch's tracking ref
(`origin/<default>`) is refreshed too, so the worker can merge it. If the branch name is invalid or the branch does
not exist on the remote, no worker is spawned and the ticket gets a comment. The broker never quietly falls back to
the default branch. `base:` can be used together with `continue-mr:`: the worktree is cut from the `continue-mr:`
branch and the commits are pushed back onto it.

Code workers may run `git merge` and `git cherry-pick` on refs that are already in the repo, inside their own
worktree. They still cannot fetch, pull, push, reset, rebase or check out. The broker's push rules are unchanged:
it pushes only a fresh feature branch or an eligible `continue-mr:` branch. To resolve a merge conflict, the worker
edits the files, then runs `git add` and `git commit -m`. Forms of `git merge` that read a file into the commit
message (`-F` / `--file`) are denied, as is `git merge-file` and the other merge plumbing. Because that deny is a
plain pattern, any `git merge` command with an uppercase `F` in it is refused, so merge a ref with an `F` in its name
by its SHA instead. `git merge-base` is allowed with any arguments.

On a gated (Portcullis) turn the floor hook also keeps env-file contents out of `git diff` and `git log -p`. These
pass: `--stat`, `--name-only` and `--name-status` forms; a content diff with an explicit file list after `--` that
names no env file, directory or glob; any content diff that ends with `--`, `.` and the three env exclude
pathspecs `':(exclude).env' ':(exclude)*.env' ':(exclude)*-env'`; and plain
`git diff`, `git diff --cached` or `git diff HEAD` when the repo tracks no env file. A literal
`$(git merge-base origin/main HEAD)` may stand in for a revision. Other content diffs over a revision range are
denied, and the deny message names the forms that pass.

## Refreshing the repo catalog

With repo inference on, the repo catalog is cached for `REPO_CATALOG_TTL_S`. `SIGHUP` drops the cached copy, and
`POST /catalog/refresh` re-lists GitLab right now and returns what was added and removed. It needs the token in
the variable named by `CATALOG_REFRESH_TOKEN_ENV` (default `BROKER_CATALOG_REFRESH_TOKEN`), sent as
`X-Broker-Catalog-Refresh-Token`; with the variable unset every call gets a 401. A failed GitLab listing answers
503 and keeps the previous catalog.

## Other harnesses and the CD module

- [hermes.md](hermes.md) covers running workers on hermes-agent instead of Claude Code, including the venv
  check that fails closed after a careless `uv sync`.
- [adapters.md](adapters.md) covers how a route picks its harness and what adding another one takes.
- [cd-deploy-paths.md](cd-deploy-paths.md) covers auto-merge and the deploy hand-off, both off by default.

## Upgrading

After pulling a new version, run `sh tools/check.sh`. If any module or manifest changed, the prompt hashes
change too and those classes stop starting until you read the new prompts and sign them
([prompts.md](prompts.md#signing)). Your `modules/site/` overrides are left alone.

The RPM owns every file it ships under `/opt/eph-broker`, and an upgrade replaces them. That includes
`approved-prompts.json` and the `config/*.json` files the package ships (`constraints.json`, `windows.json`,
`cd-tier.json` and the others), so an edit to one of those is lost on `dnf upgrade`. Keep your own copies
outside the package and point the broker at them: `APPROVED_PROMPTS` for your signatures, `CONFIG_DIR` for the
JSON config (a directory of your own with every `config/*.json` you use), `BROKER_SITE_ENV` for `site.conf`. Files the package doesn't ship, such as `config/site.conf`,
`config/provenance.json` and `config/routes.json`, are left alone.

### Upgrade notes

- A row in `routes.json` whose prompt is not signed no longer stops the broker from starting. The row waits and the others work.
  If you relied on the refusal, look for `ROW-UNSIGNED` in the log or at Settings > Work > Kinds.
- GitHub Issues intake adds `POST /webhooks/github` (off until `GITHUB_WEBHOOK_SECRET` is set). Summary comments use `GITHUB_TOKEN` by default (rename with `GITHUB_TOKEN_ENV`). If a GitHub tap of yours already exports `GITHUB_TOKEN`, the broker will start posting summary comments on those issues after you upgrade; set `GITHUB_TOKEN_ENV` to another name first if you don't want that.
- The GitLab webhook endpoint is now `POST /webhooks/gitlab`. The old path, `POST /forge/gitlab`, still works
  for one more release and logs a `DEPRECATED POST /forge/gitlab` warning on every call. Point your GitLab
  project webhook (or your forwarder) at the new path before then. The token check and everything after it are
  the same on both paths.

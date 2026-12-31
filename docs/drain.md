# Durable drain operations

Drain is an admission switch, not a worker cancellation mechanism. It persists in
the same local journal as the deferred queue and scheduler checkpoint. This source
change does not deploy a service or authorize a restart.

## Storage and administration

Configure `BROKER_STATE_PATH` as an absolute path on persistent local storage owned
by the service user, for example `/var/lib/eph-broker/broker-state.sqlite3`. If
`COMPLETED_PATH` is configured, the default is `broker-state.sqlite3` in its directory.
An explicit `EVENTS_LOG` supplies that completed path under the existing defaults.
No durable path means `/drain` returns 503 instead of pretending to persist a switch.

The broker creates the database with mode 0600, uses full synchronous SQLite
transactions, and holds a process-lifetime advisory lock on its sibling `.lock`
file. Only one broker may open a path. Startup refuses an unreadable/corrupt journal
or a second owner. Use a local filesystem with working SQLite locking and fsync;
do not put this file on NFS. Keep its parent private and outside worker-writeable
trees. Backups are sensitive: queued DM bodies and comments are persisted here.
The append-only measurement log still redacts DM bodies. Completed intake rows are
deleted; SQLite pages/backups can retain old content, so this is not secure erasure.

`POST /drain` accepts exactly `{"enabled": true}` or `{"enabled": false}`. Supply
the existing `X-Broker-Rerun-Token` header using your protected local admin client.
Its configured variable name is `RERUN_TOKEN_ENV`, default `BROKER_RERUN_TOKEN`.
No new credential is needed. Missing/unset/wrong identity returns 401 before mutation;
invalid JSON/boolean returns 400; persistence failure returns 503. The existing
loopback binding is unchanged. A reverse proxy must preserve the admin protections.
No unauthenticated filesystem toggle or public write path is introduced.

Success is HTTP 200 with `ok == true` and `drain.enabled` exactly matching the
requested boolean. Enabling returns only after the flag is committed under the same
lock used by intake and scheduling. Persisted drain is read before any launch after
startup. Do not edit/delete journal files to toggle it.

## Starting with a new journal

To start a logically uninitialized journal already drained, opt in before startup
with `BROKER_DRAIN_ON_NEW_JOURNAL=true` in the existing startup settings. Unset
defaults to false. Accepted true spellings are `1`, `true`, `yes`, `on`; false
spellings are `0`, `false`, `no`, `off`, ignoring case and surrounding whitespace.
An empty or other invalid value refuses startup. Enabling it without a resolved
durable state path also refuses startup.

With the process owner lock held, initialization classifies the schema inside
the same explicit SQLite transaction that creates a new schema and its drain flag.
Both commit before scheduler restoration or any tick, liveness, Zulip or HTTP
activation. A new file, or an empty schema left by interrupted initialization,
can be initialized. A complete existing journal is never considered new because
its tables happen to contain no rows. Imported legacy pending work remains held
by the committed flag from its first scheduling opportunity.

Existing journals keep their persisted true or false value. An older complete
journal without a drain row retains its false default; this setting does not turn
that journal on. Removing the setting cannot clear persisted true. Leaving it
enabled cannot turn drain back on after an authenticated drain-off and restart.
Use the existing authenticated admin endpoint to change an existing journal.

Startup rejects partial or incompatible schemas and corrupt storage; it does not
complete, reset or repair them. The expected broker schema includes its legitimate
SQLite automatic index, sequence and supported ANALYZE objects. A persisted drain
row must decode as a JSON boolean; null, numbers, strings and malformed JSON fail
closed. Initialization, validation or commit failure prevents activation and
releases constructor resources. Interrupted initialization commits the new schema
and flag together or leaves them uninitialized for retry.

This setting requires a version implementing it; older binaries do not honor it.
It closes the new-journal first-start launch window. It does not preserve work
already lost in an older service's stop interval, settle detached or uncertain
external effects, or remove legacy-import freshness rules. Those require separate
maintenance and recovery disposition. It introduces no manual SQLite toggle.

## Intake and ordering

### Scheduled inbox wakes

The existing `POST /drain` boolean is also the scheduled-inbox pause control.
Configure `BROKER_STATE_PATH` (or `COMPLETED_PATH`) for durable storage, then use
`{"enabled": true}` before waiting for the maintenance idle window. No separate
account-specific setting or schedule toggle is needed. This applies to both
`DISPATCH_PRIORITY=fifo` and `reviews-first`.

Schedules must submit their Gmail wakes through `POST /event`, just like mail
notifications (`{"source": "gmail", "account": "primary", "event_name": "gmail.new"}`).
They may keep submitting while drain is on: accepted wakes are journaled, not
dropped or launched, and do not prevent `live_workers == 0` or `drain.idle == true`.
Wakes already pending before drain and buffered wakes left by an exiting inbox
worker also stay held. The hold survives restart. A schedule that launches an
agent outside the broker is not controlled by broker drain.

After `POST /drain` with `{"enabled": false}`, held wakes resume through normal
admission and per-account coalescing. Multiple wakes may become one inbox pass;
they do not imply one worker per timer firing. Normal route, account, approval
and concurrency guards still apply. Disabling an inbox account is not a pause
substitute, since ineligible events can be rejected rather than held.

### Admission guards

While enabled, every new launch-producing path waits: Vikunja triggers, GitLab/GitHub
issues, internally emitted MR reviews, Gmail wakes, authenticated internal Zulip
wakes, comment respawns, admin reruns, and direct TFA launches. New forwards into
an already-live worker also wait in the journal. Turns and forwards already buffered
before drain finish under the existing liveness handshake. No new worker is started
by the scheduler while drain is enabled, including pending work armed before drain
and liveness rearm buffers. Retired-bot auto-replies and non-worker CD operations
retain their existing behavior; they do not create broker workers.

The sole explicit exception is the authenticated release canary below. Ticket labels
and fields such as `canary` or `drain_exempt` never exempt ordinary intake.

Drain waits for agents admitted to their first worker turn, not setup threads
waiting for a repository lock or a concurrency slot. First-turn admission and
drain-on share the scheduler lock, across all harnesses. Drain-on atomically moves
positively unstarted attempts back to durable scheduler pending, ahead of younger
pending/intake work. Row-capped subjects remain pending. Their raw events, buffered
input, route stamps and rerun/comment context survive restart as ordinary queued
work, never as `coalescer.recovery`. Already-admitted agents retain their normal
warm-turn and publication lifecycle.

### The ticket is read again before work starts

A queued event says what its ticket looked like when the event was sent. Before it
starts anything, the broker reads the ticket again, on the interactive (launcher) route
and on every worker route:

- The ticket is done, has a [hold label](configuration.md#hold-labels), or is no longer
  assigned to any route: the event is dropped and one log line with `DROP` and the reason
  is written. Assigning or releasing the ticket again starts it. If the tracker returns a
  ticket but its assignees cannot be trusted (a fallback or cut-off read), its assignees
  are not checked.
- The ticket lost the assignee or label that starts this route, but has one that starts
  another: it starts there, once, and a log line with `MOVED` names the route. The
  launcher route counts too.
- The ticket cannot be read: nothing starts and the work is kept, as queued intake or as
  a pending entry. It is tried again after 5, 30 and 60 seconds, then every 5 minutes,
  and ops gets one alert. Other tickets go on meanwhile, also with
  `DISPATCH_PRIORITY=fifo`. If a hold label arrives meanwhile, the kept events are
  dropped, and removing the label starts the ticket as usual. If a newer event for the
  ticket is dispatched meanwhile, on any route, the older kept events are dropped too: the
  person behind the newest event counts as the one who assigned the ticket.
- The ticket stays unreadable for 24 hours: its events are dropped with one warning in
  the log. A deleted ticket looks the same as one that cannot be read, and must not wait
  in the queue for good. Assign the ticket again if it was a long outage.

A comment that arrives outside a drain on a ticket that cannot be read is rejected, as
before; a comment that was queued is kept. Without a durable path, events for the
launcher route wait in memory and a restart loses them.

### One-shot release canary

The release train can probe the live gate without lifting drain. After confirming the normal drain idle
predicates, send `POST /canary` with the same protected `X-Broker-Rerun-Token` used
by `/drain`. The exact JSON body is:

```json
{
  "canary": true,
  "request_id": "cc8c61e9-235a-40f3-ab3c-cb60cb5e79a0"
}
```

Generate a fresh canonical UUID for each intended probe. The canary only accepts the
configured `ANSIBLE_REPO`, which must also pass the ordinary code-repo allowlist.
A caller-supplied `repo` field is refused with a clear error, not treated as a repo choice.
The broker requires durable storage, drain enabled,
no live/setup workers, no interrupted dispatch/recovery entries, and no active
canary. Queued and parked normal work may remain. Missing/wrong/unconfigured admin
identity returns 401 before admission, missing or false flags and invalid inputs
return 400, and conflicting state returns 409. No caller-supplied commands, prompts,
environment or output paths are accepted.

An accepted request returns 202 with `ok: true` and a `canary` object. Its receipt
is committed before the thread starts. Retrying the same UUID returns
200 with the existing receipt, never another worker, including after restart or
after newer probes. Reusing a UUID after changing `ANSIBLE_REPO` returns 409.

Poll `GET /canary?request_id=<UUID>` with the same admin header. It returns
`{"ok": true, "canary": {...}}` or 404 for an unknown UUID. The nested object is
the machine-readable result to save and feed into the release-side verdict check:

```json
{
  "request_id": "cc8c61e9-235a-40f3-ab3c-cb60cb5e79a0",
  "repo": "/srv/git/ansible",
  "completed": true,
  "session_id": "90000000-9000-4000-8000-000000000000",
  "turn_count": 1,
  "gate_decisions": 4,
  "gate_stops": 0,
  "requested_at": 1807000000.0,
  "started_at": 1807000001.0,
  "finished_at": 1807000010.0,
  "error": null
}
```

Times are UTC Unix seconds. While pending/running, `completed` is false and
`finished_at` is null. A terminal failure has `completed: false`, a non-null
`finished_at` and an error. A broker restart marks an unfinished receipt failed
without replaying it. Session ID may be null if the harness never launched or
could not report it. `turn_count` counts broker harness invocations, not internal
model/tool steps. This probe makes exactly one invocation, with no fallback,
warm continuation or envelope repair turn.

`gate_decisions` is how many tool calls the Portcullis gate answered in the run, and
`gate_stops` how many stops it had. Both kinds of canary report them, failed runs too.
They are null until the run is finished, and when the transcript cannot be read. They do
not affect `completed`.

| Harness | One decision | One stop |
|---|---|---|
| Claude Code | One answer of the `portcullis hook` command (Portcullis 0.3) before a tool call | An answer that is not an explicit allow (empty or broken output included), or a main-session tool result marked as an error |
| Codex | One finished shell command, because the broker runs it only after the gate allowed it | An exit code other than 0, or none reported |

On Claude Code a denied call can count as two stops: the answer and the failed tool result.
So read `gate_stops` as zero or not zero, not as an exact number of denied calls. A 0.2 gate
(`CODE_PORTCULLIS_HOOK`) is not counted there unless its command contains `portcullis hook`.
On Codex a call the gate denied never runs, so it may be in neither number.

The worker cuts its own charter-free worktree using the normal worktree manager.
Its brief requests separate `git status --short`, `git log -1 --oneline`,
`git diff --stat`, and an ordinary read of `README.md`, then a report. Claude Code
uses `Read`; Codex uses a separate prefixed `cat README.md` shell call. The brief
names the exact worktree and absolute file path. A missing README fails the canary,
not a substitute directory listing. It uses the signed `ansible/read-report` prompt to avoid
the change-proposer's commit requirement.
That prompt doesn't ship: write and sign one, or use the commit canary below, which needs no extra prompt.
It does not publish, commit or open an
MR. The configured code row still supplies its model, backend, capability, test
grant and environment. Launch uses the same `_one_turn`, `worker_env`, sandbox,
floor guards and live `CODE_PORTCULLIS_HOOK` / `CODE_PORTCULLIS_GATE_DIR` as ordinary
code workers. No stub gate or canary-only environment is installed.

The receipt is completed only when the done envelope is backed by the worker's
own main-session tool evidence: all three exact git commands and the file read must
have matching successful tool results. Missing transcripts, missing calls, tool
errors, and results from another session or a subagent cannot complete the canary.
For Claude Code the broker reads its captured transcript. For Codex it checks the
native `item.completed` command-execution events from that single invocation,
requiring completed status and exit code zero. Codex evidence does not depend on
dashboard streaming being enabled. Neither harness trusts a summary that merely
claims the calls succeeded.

The configured code row may use Claude Code with a first-party backend or Codex
with its configured backend and normal Codex opt-ins. The broker refuses other
harnesses rather than silently selecting a different harness or backend. Codex's
existing mechanical floors remain in force; when configured, the same
`CODE_PORTCULLIS_HOOK` also judges its shell calls with the configured gate directory.
Only an explicit allow succeeds, not silence, an error or a timeout. This applies
to ordinary Codex code turns too, not just canaries. The gate must be armed
`mode=enforce`, `full=on`; a missing or disarmed gate refuses a canary again at
launch instead of falling back to legacy grants. Normal prompt approval still
applies; no new signed prompt is introduced.

During setup, execution and cleanup, health counts the canary as a live worker,
and drain cannot be lifted. After the terminal receipt, read `gate_decisions` and
`gate_stops`. A completed receipt alone is not a gate verdict: require the release-side
verdict check with those counts before lifting drain. Tests use synthetic process/gate
fixtures to verify wiring and refusal boundaries; deployment acceptance still
requires this real authenticated probe with drain on and inspection of live gate
evidence. This source change does not execute a production canary.

#### Commit proof on a named harness

For a real code turn rather than the read-only probe, use the same authenticated
endpoint with a fresh request ID and two additional fields:

```json
{
  "canary": true,
  "request_id": "90000000-9000-4000-8000-000000000001",
  "commit": true,
  "harness": "codex"
}
```

`harness` accepts `cc` or `codex`. This selects only the harness on the configured
code row. Its normal backend, model, opt-ins, test runner, sandbox and live gate
requirements still apply. An incompatible backend or missing harness refuses the
turn; there is no fallback. Hermes does not currently support this live
Portcullis code-canary path. No caller-supplied repo, command, prompt or environment
is accepted. The existing drain, idle and authentication guards remain unchanged.
Reusing a request ID with a different mode or harness returns 409.

The broker uses the existing signed `code/change-proposer` prompt and asks the
worker to create `eph-commit-canary.txt` containing the request ID, then make one
commit in its throwaway worktree. The broker checks the actual git objects: HEAD
must have exactly the original cut as its sole parent, and the commit must change
only the expected file with the expected contents. A claimed SHA or done envelope
alone is not proof. The broker never commits on the worker's behalf. No push,
publication or merge request occurs. Cleanup failures fail the receipt too.

The result adds `commit: true`, `harness`, `commit_sha` and `version` (the installed
CLI's `--version` output). Success requires the same installed version before and
after the turn. Save the receipt along with the session-scoped
live gate verdict. This checks edit and commit, not the credentialed branch/MR
publication path; that still needs an ordinary end-to-end ticket before enabling
a row in production.

On an effective adapter change in routing overrides, the broker logs one warning
per changed row when the selected harness has no completed commit receipt for the
installed CLI version. Removal of an adapter override counts as a
change too. Read-only canaries and older-version receipts do not count. The warning
does not block the override. A CLI upgrade needs fresh commit proof.

#### Real-hook parity check

`tests/test_harness_parity.py` compares nine decisions across Claude Code, Codex
and Hermes: status, diff, add, commit, the pytest runner, an edit, and three
refusals (push, hard reset and a secret-shaped file read). It builds environments
with the adapters' real worker-env and history-hardening functions. Claude Code
runs its generated Bash hook commands and sends a native `Edit` event directly to
the installed hook as a diagnostic. Its generated Portcullis matcher is Bash-only,
so that edit diagnostic is not proof of CLI edit dispatch. Codex shell events use
the required cwd prefix and its real `codex_gate.main` entry point, with the worker
environment installed for each call. Its native `apply_patch` event goes through
that same entry point and its own edit gate, not through a borrowed `Edit` event.
Hermes sends `terminal` and native `patch` calls through its real plugin callback.

Hermes code workers do not call the installed Portcullis hook. The test does not
inject Codex's `code_portcullis` policy field into Hermes or claim real-hook
coverage there. Codex `apply_patch` also does not call Portcullis. These limits are
printed in the test output. For every call that should reach the real hook, the
test counts completed subprocess invocations while still executing the installed
command: all eight CC Bash calls, the direct CC Edit diagnostic and the five
allowed Codex shell calls. Ignoring Codex's policy field or skipping its hook fails
the reach assertion even if the local gate allows the operation. No worker shell
command or edit is executed by this decision-only test, and no gate rule is modified.

Supply `EPH_PARITY_HOOK` as the installed real hook command and
`EPH_PARITY_GATE_DIR` as an already armed, dedicated offline gate fixture, then run
`python -m pytest tests/test_harness_parity.py -s`. The fixture must allow the six
ordinary operations and refuse the three unsafe calls without model/network
access. Do not point this test at production gate state or replace the hook with
an always-allow/recording stand-in. Without the fixture, native Codex and Hermes
edit-gate checks still run, including a deliberately broken Codex `apply_patch`
path that must be reported by the same parity assertion. Only the real-hook check
skips, never producing commit proof. CI runs this suite through `tools/check.sh`;
a host without the fixture still needs the real check before enabling a harness.

Parked setup threads stop waiting without launching an agent. A temporary parking
tombstone prevents same-subject worktree reuse until setup cleanup finishes, even
if drain is disabled without restarting. These threads do not hold drain idle
open. A restart restores only their durable pending input, not the tombstone.

Intake returns success only after commit. An event response means accepted into
the queue, not that a route or worker has run. Queued `/rerun` returns 202 with its
queue ID. HTTP cannot inject an internal Zulip event; that rejection occurs before
queue admission. Resume applies the existing echo, route, provenance, comment
ownership and ticket-open guards. A now-ineligible event is handled by those guards,
just as ordinary intake is; drain never grants dispatch authority.

Immediate intake also commits an intake/dispatch intent before a detached launch
or assignment. Human mention assignments in durable mode run synchronously under
the admission lock, rather than completing intake when a daemon thread starts. The
existing assignment sender has a 30-second timeout; during that call other intake,
ticks, drain changes and health reads wait for the admission lock. A known success
commits its mention dedup receipt with queue completion. A failed assignment or a
timeout ends the intent: the ticket gets a comment, ops gets an alert, and other
tickets go on. Assigning the same user twice changes nothing, so it is safe to
repeat by hand. A detached launch that never started is handled the same way. A
launch or assignment whose receipt could not be saved stays held. There is no
unbounded retry. Without a durable journal, the legacy asynchronous
mention behavior is unchanged.

Tickets that intake has to read (a comment on a finished ticket, a rerun, a detached
launch) are fetched before the admission lock is taken, and the state is checked
again afterwards. A slow tracker delays that event, and for a queued one the scheduler
pass that handles it, but not health reads or other intake.

A queued admin rerun can become busy, completed or otherwise ineligible before
dispatch. Its ordinary pre-effect 400/409 refusal is terminal and does not hold
unrelated intake. The latest known rerun result is recorded privately in the journal
as `last_rerun_result`, with queue ID, status and response body; this single receipt
is overwritten by the next known rerun outcome. Unknown outcomes still require
reconciliation.

With `DISPATCH_PRIORITY=fifo`, disabling drain resumes oldest intake first, one entry per scheduler tick. New
arrivals join the backlog until it is consumed. Queue-to-pending handoff and queue
removal share one transaction. Pending subjects retain first-admission order across
restart, including Zulip bodies, route stamps and rerun/comment context. There is
no age expiry for journaled work. A debounce window, same-subject live worker or
row cap holds the FIFO head; younger work cannot overtake it. Existing global
per-turn semaphore limits and row concurrency caps still apply. Completion order
can differ from launch order. TFA launch remains detached and retains its own live
session check and persisted burst TTL, rather than entering the CC concurrency cap.

Fresh subjects, including detached TFAs, wait behind an older pending FIFO head
even when the intake table is empty. A new event for the same pending subject can
still join its leading-edge burst. With hold labels enabled, queued Vikunja updates
for pending subjects also join that burst before the spawn tick, even behind unrelated
intake. This lets a hold cancel debounce after drain or restart without admitting new
subjects out of FIFO order. Drain, recovery and ambiguous intake still block admission.
When a worker is retired, eligible buffered
inputs and row stamps transfer to pending in the same locked transaction that
removes its active intent. Close/settle callers receive a transfer receipt and
only alert; they do not enqueue those buffers again. A clean terminal ticket
completion still drops its terminal leftovers, and forward-only ticket comments
are never rearmed. Gmail and Zulip subjects retain their repeatable wake policy.

The default `DISPATCH_PRIORITY=reviews-first` instead admits a finite oldest-first
intake snapshot before scheduling. Reviews/re-review reruns and `continue-mr:`
fixes precede new tickets on their repo; other repos can progress past a capped
or debouncing lane. Same-repo pending/live follow-ups hold new work, not unrelated
repos. The committed-intent, drain, recovery and retirement safeguards above are
unchanged. See [dispatch priority](configuration.md#dispatch-priority) for fairness,
target-resolution limits and the strict-FIFO rollback setting.

An authenticated operator can make a one-shot [next-eligible selection](queue-priority.md)
from the Queue tab or `POST /move-to-front`, overriding normal ordering without
resuming drain or bypassing its safety guards.

The first journal startup imports legacy completed/pending files using their
existing validation/freshness rules, then leaves them untouched. Subsequent starts
use the journal. An imported signal-less pending route is still resolved under the
normal router. Rolling back to an older binary requires owner reconciliation: old
JSON files do not contain the new queue or drain flag.

## Health and maintenance assertions

`GET /health` keeps the existing `pending` (coalescer subjects) and `live_workers`
(agents admitted to a worker turn, including their warm/cleanup lifecycle) fields,
and adds:

| `drain` field | Meaning |
| --- | --- |
| `durable` | A durable journal is configured |
| `enabled` | Committed switch value |
| `queued` | Accepted intake awaiting admission, separate from `pending` |
| `dispatching`, `dispatching_ids` | Interrupted/ambiguous intake intents; settle each with `POST /reconcile` and its `intake_id` |
| `recovery_required`, `recovery_subjects` | Interrupted/ambiguous worker launches; settle each with `POST /reconcile` |
| `pending`, `live_workers` | Counts taken with the admission lock |
| `starting` | Setup attempts not yet admitted to their first turn, excluded from `live_workers` |
| `parked` | Pending subjects held by drain; after drain-off, setup tombstones still cleaning up |
| `idle` | No admitted worker agents remain; queued/parked subjects do not prevent idle |
| `error` | Latched state failure; service recovery required |
| `detached_tfas_tracked` | Always false in this version |

A healthy drain/backlog returns 200 and `ok == true`. A journal error, interrupted
intake or uncertain launch returns 503 and `ok == false`. Counts contain no bodies.
Storage failure never silently turns drain off. Fix storage before restarting; that
error stays latched in the failed process. The `interrupted intake requires
reconciliation` error is different: settling the stuck intake clears it.

For a planned restart require the requested drain acknowledgement, then repeated
positive health assertions: `ok == true`, `drain.durable == true`,
`drain.enabled == true`, `live_workers == 0`, `drain.dispatching == 0`,
`drain.recovery_required == 0`, and `drain.error == null`. Nonzero queued/pending
counts are expected during drain and are not reasons to reject an otherwise safe
coalesced-worker restart. Validate the same fields after restart before disabling
drain. Assert response JSON and exact values, not just an HTTP status.

`live_workers == 0` does not prove detached TFAs have finished. Their lifecycle is
outside the coalescer; `detached_tfas_tracked == false` makes this limitation
explicit. A deployment owner must account for detached TFAs separately and fail
closed if it cannot. This version does not publish a universal `drained` assertion.

## Restart from the Settings page

The [button there](operations.md#restarting-from-the-settings-page) uses this drain. It turns drain on, keeps in the journal
that a restart was asked for, and leaves once nothing runs. The next start turns drain off again, unless it was on before or
somebody turned it on while the restart waited. Turning drain off cancels a waiting restart.

## Unexpected interruption

Normal drain/restart preserves queued and pending work and resumes it once. A
process/power failure between a committed launch intent and the external spawn or
its completion cannot be classified as success/failure transactionally. The broker
keeps that record, reports 503, and pauses replay instead of guessing and duplicating
work. New accepted intake remains queued behind it. A dispatching intake record
similarly holds after an unexpected failure while one event was handled, and ops gets
an alert with its ID (repeated after 1, 5 and 15 minutes, then hourly, until one is
delivered).

Set/retain drain. The service owner must inspect the reported item IDs/subjects,
establish whether their external effects occurred, and settle each held worker
launch and stuck intake with `POST /reconcile` (below) before resuming. There is deliberately no
automatic retry of uncertain side effects; the settle is an explicit decision, never
a silent clear. Do not delete the database or reset cursors as recovery. Exactly-once
external side effects across arbitrary process crashes are not claimed. Forwarded
events are retained in the uncertain worker intent for that reconciliation.

### Settling an interrupted launch (`POST /reconcile`)

An uncertain worker launch is held in `coalescer.recovery`, surfaced as
`drain.recovery_required` / `drain.recovery_subjects`. It is a **hard guard**: while
ANY entry exists, intake, the spawn tick and `/rerun` all refuse, so a single
ambiguous launch blocks *all* dispatch broker-wide. A restart is therefore a
**one-way door** into this state - the remedy the runbook documents for a wedge is
exactly what creates it. `POST /reconcile` is the supported in-band exit.

It reuses the existing admin identity (`RERUN_TOKEN_ENV`, header
`X-Broker-Rerun-Token`), like `/drain` and `/rerun`. Body:

```json
{"subject_key": "vikunja:task:42", "decision": "retry", "note": "<optional one-line reason>"}
```

`decision` is the owner's call, settled terminal for that one submission:

- `retry` - re-arm the retained intent as a fresh pending spawn. Use this once the
  owner has established the prior launch did NOT take effect (no MR opened, no
  external side effect), or accepts a duplicate.
- `abandon` - drop the intent and mark the subject completed, so it never re-spawns
  on its own. Use this once the owner has established the effect occurred, or it will
  not be retried. The retained events are preserved on the ticket.

Success is HTTP 200 with `ok == true`, the `outcome`, and the refreshed drain status.
An unknown subject is 409 and an unsupported decision is 400; both settle nothing and
leave the guard intact. An optional `note` must be a string: a non-string is 400 and,
because it is validated *before* any state moves, it leaves recovery untouched (no
half-applied settlement). Control characters in a note are flattened so it cannot forge
log lines. Without a durable journal the verb fails closed with 503. Each request logs
one `RECONCILE-REQ` audit line (key, caller, decision, result, ts).

```sh
curl -s -X POST 127.0.0.1:8787/reconcile \
  -H "X-Broker-Rerun-Token: $BROKER_RERUN_TOKEN" \
  -d '{"subject_key": "vikunja:task:42", "decision": "retry", "note": "no MR opened, safe to retry"}'
```

### Settling a stuck intake (`POST /reconcile` with `intake_id`)

An event whose handling raised, or was cut off, stays `dispatching` and stops all
dispatch, also after a restart. Settle it by the ID in `drain.dispatching_ids`, with
the same header:

```json
{"intake_id": 17, "decision": "retry", "note": "<optional one-line reason>"}
```

- `retry` - put the event back in its old place in the queue and handle it again.
- `abandon` - delete the event. Its ticket is untouched, so a later event can start it.

Success is HTTP 200 with the `intake_id`, its `subject_key`, the `outcome` (`re-queued`
or `abandoned`) and the drain status. An ID that is not stuck is 409; a bad ID, decision
or note is 400; both change nothing. Sending `subject_key` as well is 400. Every request
logs one `RECONCILE-REQ intake=...` line. If the failure happened in the running process,
settling also drops what the event had changed in memory and dispatch goes on without a
restart. After a journal I/O error it answers 503: fix the storage and restart first.

## Separate deployment follow-up

The infrastructure owner should implement a separate source MR that: authenticates
drain-on; waits with bounded retries on the explicit health predicates above;
keeps drain enabled on timeout/failure; upgrades/restarts only after the wait;
checks the new process and persisted flag; then authenticates drain-off and verifies
the returned boolean. Queue emptiness is not an idle predicate. Account explicitly
for detached TFAs; do not infer their completion from coalescer counts. Never unset
drain in an unconditional failure/cleanup handler. This document grants no runtime
or deployment authority.

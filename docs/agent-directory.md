# Agent directory

Python 3.9+ and the source checkout are sufficient. No packages, broker credentials or
agent account required. The optional RPM `eph-broker-viewer` installs the same `viewer/`
package under `/opt/eph-broker`, with its own `VERSION` and no service-restart scriptlets.
Run the commands below from the checkout (or `/opt/eph-broker`).

## Ten-minute standalone setup

Create a private directory, a stable random enrollment key and a basic-auth credential file:

```sh
mkdir -m 700 agentdir-state
umask 077
python3 -c "import secrets; open('agentdir-state/enroll.key', 'wb').write(secrets.token_bytes(32))"
printf 'demo:replace-with-a-long-password\n' > agentdir-state/basic
export AGENTDIR_ENROLL_KEY_FILE="$PWD/agentdir-state/enroll.key"
export AGENTDIR_BASIC_AUTH_FILE="$PWD/agentdir-state/basic"
python3 -m viewer --standalone --port 8791 --state-dir agentdir-state
```

Open `http://127.0.0.1:8791/` and log in. In another terminal in the same directory:

```sh
export AGENTDIR_ENROLL_KEY_FILE="$PWD/agentdir-state/enroll.key"
python3 -m viewer.clients.agentdir mint --name demo --ttl 600 |
  python3 -m viewer.clients.agentdir --state agentdir-state/demo.json enroll --name demo
python3 -m viewer.clients.agentdir --state agentdir-state/demo.json register --kind generic --ttl 30
python3 -m viewer.clients.agentdir --state agentdir-state/demo.json status busy
python3 -m viewer.clients.agentdir --state agentdir-state/demo.json beat --every 10
```

Only the minting administrator needs the enrollment key. Give a remote agent its name-bound
one-time token, not the key. Enroll also accepts `--token`, but stdin avoids shell-history and
process-list exposure. The client stores the returned kid and key in the given 0600 state file.
Stop beats with Ctrl-C to deregister and revoke the kid. Abrupt termination instead greys the
entry after 30 seconds and removes it after 90. `beat --while-pid PID` or `--while-tmux SESSION`
exits and deregisters when the owner disappears. With `FLEETCTL_REGISTRY_PATH` set, `--while-tmux` looks up
the session as a local fleetctl registry name (`BROKER_HOST` is also required) and probes its row's
`tmux_socket` / `tmux_cmd`, falling back to the configured runtime only for a row without those fields.
Unknown names or a bad registry are errors, never probes on another server. Without a fleetctl registry,
the client keeps its local tmux behavior, including `$TMUX` when run inside a pane.
The session name must match in full: `dev-2` does not keep `--while-tmux dev` running.
`status idle` sends a signed beat;
`deregister` explicitly removes the entry and revokes the kid. A signed
`POST /v1/deregister {"revoke": false}` removes the entry but keeps the kid, for agents that
restart with the same stored key (the Hermes plugin does this on shutdown). Re-enrollment needs a fresh token.
Temporary heartbeat transport errors and HTTP 408, 429 or 5xx responses are retried without
revoking the identity. Retries back off from one second (or the beat interval if shorter),
doubling up to the smaller of 30 seconds and the beat interval, and reset after success.
Other unexpected errors exit without deregistering, preserving credentials for a restart.

## In the broker dashboard (Agents tab)

Add the module to the broker's environment and restart the broker once:

```sh
BROKER_MODULES=agents
BROKER_MODULE_AGENTS_CMD='python3 -m viewer'
BROKER_MODULE_AGENTS_LABEL=Agents
BROKER_MODULE_AGENTS_GROUP=viewers
BROKER_MODULE_AGENTS_VERSION_FILE=/opt/eph-broker/viewer/VERSION
AGENTDIR_ENROLL_KEY_FILE=/var/lib/eph-broker/agentdir/enroll.key
AGENTDIR_STATE_DIR=/var/lib/eph-broker/agentdir
```

The key file must be a 0600 file holding at least 32 random bytes, readable by the broker's
user. The tab appears for SSO users in `viewers`: name your proxy's identity headers in
`BROKER_STREAM_USER_HEADER` and `BROKER_STREAM_GROUPS_HEADER` too (see
[modules](modules.md)), or every module request gets a 403. Agents enroll and beat against
`127.0.0.1:8790` exactly as in the standalone steps above. `/fleet-index` lists every
registered name, so a Fleet row with the same name gets a Quick view. A row that is stood down
on this host shows the live status instead while the agent reports from another host. Upgrading the
`eph-broker-viewer` package changes `viewer/VERSION`, which restarts only the module.
Without `AGENTDIR_STATE_DIR`, state lives in `<name>-state` beside the module socket.

The tab lists agents on the left and shows the picked one on the right (on a phone, the list
first, then the agent with a back link). The address bar follows the pick
(`#module/agents/NAME`, plus the session and a message id), so links to an agent, a session or
a message work. A `hermes` agent with a view shows its live view, below.

An agent's page opens with one header row: name, status, harness, model and tokens, for a Hermes
view also the host and the session picker, files and search icons, **Hide steps**, and a `⋯` menu
(**Copy link**). Hovering the status shows what the agent says it is doing now. On a phone or in the
quick view the header is one compact row (back, name, status dot, `⋯`) over one line with harness and
session; the header tools and the session list move into `⋯`. Status
and the doing-now line come from the Fleet view when it lists the agent (see `agentSummary` in
[modules](modules.md)); otherwise the header shows directory presence only. Model and context size
come from the transcript of a tailing Claude Code or Codex agent, on whatever host it runs, and from
the Fleet view for the others. The size is what the last model request held, its answer included;
the menu says how old that is. After a clear or a compaction it stays blank until the next answer. A
limit shows when the Fleet view has a ceiling or window for the agent, or when Codex wrote its
window down. The page follows the dashboard theme and type scale; the design reference is
[docs/mockups/agent-view.html](mockups/agent-view.html), and for the shared transcript rows
[docs/mockups/unified-transcript.html](mockups/unified-transcript.html). In the dashboard the tab
fills the window exactly: the page never scrolls and has no title (the tab names it), only the
transcript and a long agent list scroll, and the header and message box always stay on screen.

Right above the message box one live line says what the agent is doing: a word that changes now and then, the call that
runs and for how long, or "Idle since 10:46 AM", "Compacting…", "Waiting for you at the pane", "Offline".
While the agent works, [**Stop**](#stop) at its end ends the turn. Browsers set to reduced motion get a still line that always says "Working…".

An agent that keeps a to-do list has a ring with "2 of 5 done" in the live line; a click opens the list. It is read from the
transcript: Claude Code's task tools and its older `TodoWrite`, Codex plans, and Hermes' to-do tool. A finished list goes
away with the next message. The calls themselves show only under **Everything**. Claude Code leaves these tools off with its
newer models: start the agent with `CLAUDE_CODE_ENABLE_TODO_TOOLS=1` to turn them on.

Every agent kind uses the same transcript rows: a `hermes` session from its view sidecar, a
Claude Code or Codex session from its tail. Messages that arrived over a chat channel (a
`<channel ...>` prompt, as the Zulip channel plugin writes them) show as messages from their
sender, with where they came from ("Direct message", "#channel › topic", "Mentioned you in
#channel › topic"), not as raw markup. Several messages held while the agent was idle show under
one "N messages, delivered together" divider, one row each. Text longer than eight lines
folds behind **Show N more lines**, with a table, code or headings later.

Messages show as formatted text: headings, lists, tables, quotes, code with **Copy**, links, and the names and channels of a
Zulip message. A `#` with a number links to that ticket when the broker has a `TICKET_URL_TEMPLATE`. Nothing in a message
is read as HTML, and links go to `http` and `https` addresses only. [Pictures](#pictures-in-messages) show below their
message and open at full size; other files show their name.

A channel message is marked with a dashed rule by default;
**Settings › Display** switches that to a small icon or nothing, per browser. For a tailing agent,
**Everything** in the header also shows harness records and routine system events (hooks,
compaction) and says how many are hidden; errors always show. Each opens to its fields.

Every tool call is one line: what was called, its main argument, what came of it and when. A click opens it: the arguments as
fields, then the result, as fields when it is JSON and in a box of its own that scrolls when it is text (the first 20,000
characters). Reads, searches and listings in a row share one line ("Looked around: 3 files, 1 search"), and so do edits, with a
diff per file. A test run says its result on the line, a failed call says why in red, and every call without an answer yet says
"running". The line shortens a command (no `cd` into the agent's own folder, no folder in front of its files); opened, it is the
exact command that ran. A command counts as looking around only when nothing in it can write, delete or run something else, and
otherwise the line shows the command. **Hide steps** in the header, or on one turn,
folds the lines away. What is open or scrolled stays that way when the agent goes on. A message or a result that is HTML is
never shown as such: its text, lists, code and `http(s)` links are built again as plain elements, and when a tag or an attribute
is left out, a line says so and opens the source. A plan that waits for a yes is always shown as it was written, never as fields.

The log follows the newest line until you scroll up; **Latest** jumps back. A message
box is docked at the bottom for a Hermes view and for agents that take messages at their next tool call
([below](#mid-turn-steering-posttooluse)); sent messages appear in the
transcript as queued, then delivered. They stay there after a reload in the same browser tab, for as long as the directory
reports on them (the newest 32 per agent).

Only messages sent from the page are marked "you". A prompt typed in the agent's pane shows as "pane, typed", because a
launcher types there too. Lines the harness writes in the user's name are system events under **Everything**. An interrupt
shows as one quiet line with its time, and the call it stopped counts as interrupted, not failed.

On the Fleet page, **Quick view** on a listed agent opens a card (a bottom sheet on a phone). The
card's own header names the agent; under it sit the view's compact header row (status, kind,
session, and `⋯`), what it is doing and waiting on, its newest turns in the same
transcript rows as the Agents tab, and the same live line and message box with one-tap quick replies
(`AGENTDIR_QUICK_REPLIES` in [settings](settings.md); behind the `···` control on a phone). For a
`hermes` agent with a view the box sends messages: **Send** starts a turn. While the agent works the
live line has **Stop** (ends the turn), and the box offers **Queue**: a queued message waits in a list above the box,
with **Interrupt** (ends the turn and sends it now) and **Remove**, and is sent when the turn ends. What you typed and queued is kept per agent in the browser tab's session storage: after a
reload or a look at another agent the text is back in the box and the queue is back as **Not sent**,
and nothing goes out until you press **Send again**. Closing the tab drops it. A queued message that fails stays
in the list as **Not sent** and holds the ones after it until you press **Send again** or
**Remove**: it may have arrived, so it is never repeated by itself. **Full view** opens the agent's
page. The box is disabled with a hint for viewers without the broker actions permission or agents
that do not take messages (a Hermes view without `steer`, any other agent without `steer-pull`).
Closing the card closes its stream, so a tab holds at most one.

## Mid-turn steering (PostToolUse)

Claude Code, Codex and other hook-capable agents can receive a message at their next tool
call without an inbound listener or a live view. Start with enrollment above, enable the
Agents module, and grant senders the broker's existing actions permission as described in
[module permissions](modules.md). Standalone mode stays read-only, even with a forged
`X-Viewer-Can-Act` header.

From the checkout or `/opt/eph-broker`, register a private directory unique to
this agent (use absolute paths):

```sh
python3 -m viewer.clients.agentdir --state agentdir-state/demo.json register \
  --kind claude-code --ttl 30 --steer-dir "$PWD/agentdir-state/demo-steer"
python3 -m viewer.clients.agentdir --state agentdir-state/demo.json beat --every 10
```

The CLI advertises `steer-pull` only when it has a configured steer directory and consumes messages on beats. The
existing `steer` cap is for sidecar actions, not pull delivery. To turn messages off, run `register` again without
`--steer-dir`: messages the hook has not taken are removed from the inbox and show **Not delivered: expired** once
`AGENTDIR_MESSAGE_MAX_AGE_S` is over. A running `beat` or `tail` follows at its next call. Every `register` needs the
flag for as long as you want messages. Hermes plugin registrations with only `view,steer` get no next-tool-call
composer and cannot queue pull messages. Sidecar controls are unchanged.

Install this command as the main agent's **PostToolUse** hook, replacing the paths with
your installation and the directory passed to `--steer-dir`:

```text
python3 -I /opt/eph-broker/viewer/steer.py /absolute/path/agentdir-state/demo-steer
```

For Claude Code, the corresponding settings fragment is:

```json
{"hooks":{"PostToolUse":[{"matcher":"","hooks":[{"type":"command","command":"python3 -I /opt/eph-broker/viewer/steer.py /absolute/path/agentdir-state/demo-steer"}]}]}}
```

Use the same command in a Codex harness that supports PostToolUse. Hook installation for
broker-spawned workers is separate; this feature does not alter their launch settings.
`viewer/steer.py` ships with the viewer subpackage as a standalone hook, so it runs in
isolated mode without importing the broker or its configuration. Its output-confirmation
ordering supports retry-safe pull delivery; the broker's own hook is separate and follows the same order.
Keep that script read-only to the agent. The sandbox must allow the hook to read and write
only this agent's steer directory. Use one beat process per state file, and never share a
state file or steer directory between agents or runs.

In the Agents tab, pick the registered agent and use the message box or a quick reply.
The composer accepts up to 4000 characters. Busy agents show **Waiting for the next tool call**, then **Read**
after the hook's log record reaches the directory on a beat. Idle agents use their configured
wake channel instead, as described below; without one (and without a [DM fallback](#dm-fallback) or an interrupt command)
the UI says **Not delivered. NAME can't be reached right now.** and offers **Retry**. There is no Stop-hook injection. To deliver sooner, see
[Interrupt](#interrupt).
The hook labels each message as operator feedback sent via the Agents tab, with the sender
and UTC queue time, separately from the tool's output. Existing permissions and constraints
still apply. Message delimiters are neutralised in the body, and sender metadata is kept
on one line. This framing does not authenticate local files: anyone who can write the steer
directory can impersonate an operator. Keep it private.

For Claude Code, the hook emits JSON on stdout using
`hookSpecificOutput.additionalContext` with `hookEventName: "PostToolUse"`. This is the
[PostToolUse model-context channel](https://code.claude.com/docs/en/hooks#posttooluse-decision-control),
not plain stdout (which is only visible in verbose mode). Hooks cannot create a user-role
turn; the explicit attribution identifies who sent the feedback without claiming a higher
instruction priority. Queue time comes from the inbox filename's nanosecond prefix and
stays the same on retries; missing or invalid times are shown as `unknown`.

To have the live line say "Compacting…" while Claude Code sums up its context, install the same command as the agent's
**PreCompact** and **PostCompact** hooks too:

```json
{"hooks":{
  "PreCompact":[{"matcher":"","hooks":[{"type":"command","command":"python3 -I /opt/eph-broker/viewer/steer.py /absolute/path/agentdir-state/demo-steer"}]}],
  "PostCompact":[{"matcher":"","hooks":[{"type":"command","command":"python3 -I /opt/eph-broker/viewer/steer.py /absolute/path/agentdir-state/demo-steer"}]}]}}
```

The first leaves an empty file `compacting` in the steer directory and prints nothing, so the summary is not affected. The
second removes it. So do the next tool call, the next prompt and `status idle`, because a compaction that is cut off may
not reach PostCompact. Beats carry its age as `steer_compacting`, and after five minutes the page ignores it.

The hook ignores subagent calls carrying `agent_id` and always exits successfully.
Hermes sidecar Send and Interrupt controls are a separate mechanism;
use the next-tool-call composer only for agents running this hook and beat client.

Protocol and recovery:

* Action-gated `POST /api/agents/NAME/steer` accepts JSON `{text: "..."}` and returns
  `{ok: true, id: "...", state: "...", via?: "wake", reason?: "..."}`; agents without `steer-pull` receive 403. The authenticated host supplies the sender identity, not the
  request body. There are at most 32 outstanding messages and 32 recent status records
  per registration; a full queue returns 409. Queue entries are bound to the enrolled kid,
  so a replacement agent with the same name does not receive the old agent's messages.
* For the tool-call path, signed beat responses include `steer: [{id, ns, text, doer, expires_in?}]` until acknowledged. The
  client first saves the pending messages in its 0600 state file, then writes
  `<steer dir>/inbox/<ns>-<id>.msg` as JSON `{id, doer, text, expires?}`, which the hook reads
  like a file from `steer.enqueue`: dotfile, fsync, atomic rename, 0700 directories and 0600 files.
  All steer-path components refuse symlinks. The next beat includes `steer_queued: [id]`.
* The client tails `log.jsonl` and reports `steer_delivered: [id]` on the beat. List
  snapshots expose `steer_messages: [{id, state, via?, reason?, interrupt?, note?}]`, not message text or sender names.
  The hook prints and flushes context first, then writes a delivered record with
  `output_confirmed: true`, then removes its `.delivered` claim. A normal delivery is
  once, including retrying a lost beat response. Delivery across crashes is at-least-once:
  a hook killed after output but before logging can cause a duplicate. After observing a
  leftover claim for 30 seconds the client returns it to `.msg`; missing files without
  an output-confirmed record are recreated. Legacy delivered records without output
  confirmation are not sufficient to acknowledge a message. No message is acknowledged
  before hook output. Partial inbox writes are retried as well.
* A message the hook has not taken within an hour (`AGENTDIR_MESSAGE_MAX_AGE_S`, `0` for never) shows **Not delivered:
  expired** and frees its place in the queue, so an instruction does not reach the agent long after it was meant.
  The beat response carries the remaining time as `expires_in`; the client then takes the file out of the inbox, and
  the hook drops one that outlived its client. A hook that was already reading it wins: its receipt still shows
  **Delivered**. Clients from before this setting do not take the file out. Messages sent to an idle agent's wake
  channel do not expire, but one without a receipt frees its place in the queue after an hour.
* While the agent is idle and has a wake or DM channel, beat responses include `steer_withdraw: [id]` for messages still
  in the inbox. The client takes those files out, unless the hook claimed them first, and names them once in
  `steer_withdrawn: [id]` on its next beat. The directory then sends them as a wake, or offers them to the hook again if
  the agent is busy by then. Older clients ignore the field and keep the messages for the hook.
* While the agent is idle without either channel but with an [interrupt command](#interrupt), beat responses include
  `steer_resume: true` as long as messages wait. The client runs that command with `resume`, once per message; when the
  command refuses, it tries again after 15 seconds.
* `POST /api/agents/NAME/steer` with `or_pane: true` answers `{ok: true, state: "idle"}`, without keeping the message, when
  the turn has ended and nothing here wakes the agent. The page then sends it through the agent's pane server.
* Pending local state and the server's private `steering.json` survive restarts. Reaping
  presence hides the agent but retains its queue for re-registration with the same kid.
  Explicit deregistration clears that registration's server queue; finish outstanding
  deliveries first. Treat both state directories as private message storage and remove
  obsolete local steer directories when retiring an agent.

### Skills, files and pictures

Type `/` at the start of a message to pick one of the agent's skills, or `@` anywhere to pick a file in the folder it works
in. Arrow keys move, Enter or Tab takes the entry, Escape closes the list. Both lists come from a client that
[tails](#transcript-tail-claude-code-codex-and-other-harnesses) the session, and it only looks when somebody uses the message box, so the first list can take a
few seconds. The skills are the ones the session itself was given. Built-in commands such as `/clear` are not
listed: a message reaches the agent as text, and only its own prompt runs those. Files are what git tracks or does not
ignore, or a short walk of a folder without git.

Pictures (PNG, JPEG, GIF, WebP) go with a message through the clip button or by pasting, up to four at a time. The page
draws a picture over 700 KB smaller before it sends it. The agent's client saves each one under `pictures/` in the steer
directory and puts its path at the start of the message, so the agent has to be able to read that folder. This needs an
[interrupt command](#interrupt), because an idle agent gets a message with pictures by starting a turn: a wake, a DM and
the pane server carry text only. Leaving the agent's page drops pictures that were not sent yet.

* Clients say what they can do in `steer_box: ["lists", "details", "pictures"]` on a beat; the agent list shows it as `can_list`,
  `can_detail` and `can_attach`. With clients from before this, they stay off.
* Action-gated `GET /api/agents/NAME/lists` returns `{ok, ready, commands: [{name, note}], files: [...]}`. While `ready` is
  false the beat response carries `want_lists: true`, and the client answers with a signed `POST /v1/lists`
  `{commands, files}`, at most 256 KB. The lists stay in memory and are asked for again after 30 seconds.
* Action-gated `POST /api/agents/NAME/picture` takes `{data: "<base64>"}` and returns `{ok, id}`. `POST .../steer` then names
  them in `pictures: [id]`. The type comes from the first bytes. The client fetches each with a signed `POST /v1/picture`
  `{id}`. The directory deletes a picture once its message is read or has failed, and after ten minutes if no message
  took it; the client deletes its copy after seven days.

### Pictures in messages

A chat message names its pictures by a path on the agent's box (`image_path` in its `<channel ...>` tag). The page asks for
one when it scrolls into view, and the client that [tails](#transcript-tail-claude-code-codex-and-other-harnesses) the
session brings it on its next beat, so the first look takes a moment. A picture that cannot be shown stays a chip with its
name, with the reason as its tooltip. Pictures sent from the message box come back the same way after a reload, until the
client deletes its copy.

Whoever may read the transcript may see its pictures. Text in a transcript is masked where it looks like a secret; a picture
cannot be. The client decides what leaves the box, not the directory: only a file that the tag of a channel message in this
transcript names, or one from the message box in the steer directory, and only if it is a PNG, JPEG, GIF or WebP by its first
bytes and at most 8 MB. A path further on in a message does not count. The tag counts only at the very start of a message,
where the harness puts it. If your harness stores what a person types without a tag of its own, that person can type one and
name any picture the agent's account can read; readers of the page would see it. This needs a client with a steer directory.

* Clients offer it with `show` in `steer_box`; the agent list shows it as `can_show`.
* `GET /api/agents/NAME/picture?of=PATH` returns the picture, 202 `{"ready": false}` while it is on its way, or 404 with the
  reason. The beat response names up to four in `want_pictures`. The client answers with signed `POST /v1/show`
  `{ref, at, size, data}`, one request per 180 KB, or `{ref, error}`. The directory keeps pictures in memory for ten minutes,
  64 MB for all agents together.

### Details

The model and context in the header open a panel beside the transcript (key `d`; on a narrow view it lies over it):

* **Session:** context used, model, effort, permissions, working time, cost, folder, branch, merge request, plan limits.
* **Changes:** the files the session edited, with the edits.
* **Running:** the to-do list, helpers (subagents) with their last words, background commands with the end of their output.
* **Memory:** the session's skills, and the agent's own notes if it shares them.

Any agent that [tails](#transcript-tail-claude-code-codex-and-other-harnesses) its session and has a steer directory gets it,
without a setting. The numbers come from the records the harness writes, so a line that a harness does not write is left out:

* Claude Code names no context window. Set `AGENTDIR_CONTEXT_WINDOWS` for the directory to see a percentage, for example
  `claude-opus-*=1000000,claude-*=200000` (use the sizes your plan has; the first match counts). It writes the cost only when a
  session closes, and no plan limits at all.
* Codex has no cost, helpers or background commands here.
* Of a session file over 8 MB the middle is not read. Its sums say "at least".

**Who sees it:** everybody who may read the transcript. It is made of the same records, with secrets masked the same way,
plus the end of the output of background commands, which the transcript has only when the agent looks at it. Notes are private
until the agent's tail runs with `--share-memory DIR`: then the names and descriptions of the Markdown files directly in that
directory show, never the text.

`GET /api/agents/NAME/details` returns `{ok, ready, details}`. While `ready` is false the beat response carries
`want_details: true`, and the client answers with a signed `POST /v1/details`. So nothing is collected or sent unless a panel
is open. The report stays in memory only.

### Interrupt

A message to a busy agent waits for its next tool call. During a long command that can take minutes. With an interrupt
command on the agent's side, the page offers **Interrupt** on the waiting message while the agent works. It ends the turn
the agent is in and starts a new one that reads every waiting message, oldest first. It is off by default: no command, no button.

For a Claude Code agent in tmux, add the shipped command to its registration:

```sh
python3 -m viewer.clients.agentdir --state agentdir-state/demo.json register \
  --kind claude-code --ttl 30 --steer-dir "$PWD/agentdir-state/demo-steer" \
  --interrupt-command "python3 -m viewer.clients.tmux_turn --socket /path/to/tmux.sock --session demo"
```

Leave out `--socket` for your own default tmux server. Then install the same `steer.py` command as above as the agent's
**UserPromptSubmit** hook too, so that the new turn gets the message at once instead of at its first tool call:

```json
{"hooks":{"UserPromptSubmit":[{"hooks":[{"type":"command","command":"python3 -I /opt/eph-broker/viewer/steer.py /absolute/path/agentdir-state/demo-steer"}]}]}}
```

As that hook it also hands over anything that still waits whenever a turn starts. With nothing waiting it prints nothing.

What happens on a click:

1. The directory marks the message, and the agent's client sees that on its next pull (every second with `tail` while the
   agent works).
   The client takes the waiting files out of the inbox first, because a hook that runs while its turn is cut off would
   confirm a message the agent never sees. If the hook already had the message, nothing is interrupted.
2. The client runs the command with `stop` added. `tmux_turn` reads the pane, presses Escape once if a turn is running,
   and waits for it to end. A turn that ended by itself is fine.
3. The files go back into the inbox, whatever the command answered.
4. After a successful `stop`, the client runs the command with `resume` added. `tmux_turn` reads the pane again, types one
   fixed line (`--prompt` changes it) and presses Enter. The message itself is never typed into the pane.

`tmux_turn` refuses when a question or permission dialog is open (Escape would answer it), when the prompt holds unsent
text, and when it cannot read the pane. The message then stays queued and its row says why. The same goes for a command
that fails, or an agent that does not answer within a minute.

Any other command works as well, for another harness or terminal. It runs without a shell, as the account of the client,
with a 20 second limit per step. Exit 0 means the step worked. The first line it prints is shown on the page when a step
fails. It never gets the message or the sender.

Whoever may send messages may interrupt; the server checks it the same way. On the wire, `POST /api/agents/NAME/interrupt`
takes `{id: "..."}`, and `/steer` takes `interrupt: true` with the text. Beat responses carry `steer_interrupt: [id]` until
the client reports `steer_interrupted: {id: {ok, note}}`. Upgrade the directory before the clients: an older directory
refuses to register an agent with the `interrupt` cap.

### Stop

An agent with an [interrupt command](#interrupt) can also be stopped without a message: **Stop** on the live line ends
the turn and leaves the agent idle. It runs the same command with `stop`, under the same rules, so it refuses on an open
question too. The reason then shows under the message box. A message that still waits is not lost: it starts the next turn.

`POST /api/agents/NAME/stop` answers `{ok: true, state: "asked"}`, or `"idle"` when no turn runs. Beat responses carry
`steer_stop: true` until the client reports `steer_stopped: {ok, note}`, the turn ends by itself, or a minute has passed.
The client says that it knows this with `steer_stops: true` in its beats. Without it the page shows no button, so the
directory and the clients can be upgraded in any order. A stop is not kept over a restart of the directory.

### Compact and Clear

The [Details](#details) panel can have two buttons under the context meter: **Compact** types `/compact` into the agent's
pane, **Clear** asks first and then types `/clear`. Both are off by default. Name the ones you want when the agent registers,
next to its [interrupt command](#interrupt): `--page-commands compact,clear`. Whoever may send messages may press them, and
Clear drops the whole conversation, so leave it out for an agent that has to save its notes first.

They work only for an idle agent with an empty prompt, no open question and no message waiting. Nothing else can be typed this
way: the page sends one of the two words, and the client checks it against its own list. The client runs the interrupt command
with `compact` or `clear` added, under the same rules as `stop`. A click is typed once at most. It is dropped when the agent
starts on something else first, and it is not kept over a restart of the directory.

`tmux_turn` looks at the pane once more before it presses Enter. When a turn has started meanwhile, or the prompt does not hold
exactly the word, it deletes its own word again and says why. Text somebody else types stays. Clear is also refused while a
background command runs, and in a pane too short to show whether a turn has started (about 11 rows). After Enter it waits for
the prompt to let go of the word. If the pane does not show that, the panel says "Sent, but its pane did not show whether it was
taken".

`POST /api/agents/NAME/command` takes `{what: "compact"}` and answers `{ok: true, state: "asked"}`. Beat responses carry
`steer_command: {id, what}` until the client reports `steer_commanded: {id, ok, note}`. A note with `ok: true` means sent, but
not seen to be taken; an interrupt command of your own says that with a line of output and exit 0. The client names what it allows in
`steer_box`, and the agent list shows that as `can_command`. The directory and the clients can be upgraded in any order.

### Questions and permissions

When a Claude Code agent asks something in its pane, the page can show it in place of the message box: a command or an
edit to allow, a question with its options, or a plan. Whoever is listed answers with a click, the option's number key or
their own words. The pane shows the same dialog all the while, and the first answer counts. It is off by default, and takes
two steps:

1. Install this command as the agent's **PermissionRequest** hook, with the directory passed to `--steer-dir`:

   ```json
   {"hooks":{"PermissionRequest":[{"matcher":"","hooks":[{"type":"command","timeout":86400,"command":"python3 -I /opt/eph-broker/viewer/ask.py /absolute/path/agentdir-state/demo-steer"}]}]}}
   ```

   The hook waits for as long as the dialog is open, so give it a long `timeout` (in seconds; Claude Code's default is 600).
   After that the question leaves the page and only the pane can answer it. Leave the hook out of settings that `claude -p`
   runs use: such a run denies a call that nobody can approve, but with this hook it waits for the `timeout` first.
2. Name the people who may answer in the directory process's environment: `AGENTDIR_ANSWER_USERS=kim,sam`. The names are the
   ones your proxy or the dashboard signs in, compared exactly. They need the actions permission as well. Everybody else who
   can open the page reads the question and gets no buttons.

A yes on this page runs a command on the agent's machine, so give this to fewer people than the message box. What a yes can do:

* It allows this one call, exactly as shown. The answers come after all of the text, and a number key works only while its
  answer is in view. It adds no permission rule and leaves the permission mode alone, unless you
  turn on the [standing answers](#standing-answers) below.
* A deny rule in the agent's settings still wins.
* It works once, for the question it was given to. A yes that the agent did not take within 20 seconds is dropped, and the
  page offers the buttons again.
* A no can carry words, which the agent reads as the reason.

Some questions can be read here but only answered in the pane, and the card says so: several questions at once, one that
takes more than one option, one with more than 12,000 characters, and a call that a rule or another hook stopped although the
agent runs with permission checks off. The same goes for one with a part that looks like a secret: the page hides that part
like in the transcript, so nobody could know there what a yes allows. A subagent's question stays in the pane alone, and so
does everything another harness asks: this hook is Claude Code's.

#### Standing answers

The pane often offers more than yes and no, such as "Yes, and don't ask again". To have that on the page, add
`--offer-rules` after the directory in the hook's command. It is set per agent, because it says what a click may change
for good on that agent.

The page then also offers what Claude Code itself suggests for the call at hand, and names it: the allow rule, such as
`Bash(npm test:*)`, and where it is kept (until the session ends, for this folder, or for every folder). For an edit or a
plan that can be to ask, or not to ask, before edits. The hook passes Claude Code's own suggestion on word for word;
nobody can type a rule here. It leaves out the modes that turn permission checks off, and any suggestion that it cannot
spell out in full.

Think about it before you turn it on: a rule that is saved to a settings file stays after the session, and lets every later
call that fits it run without asking anybody. To take it back, remove it from the settings file or with `/permissions` in the
pane. The list on the page can differ from the one in the pane, because Claude Code builds that one separately.

#### How it works

Without an answer the hook prints nothing, and the pane decides. The same goes for any error. Hook and client share
`asks/` in the steer directory (`<id>.json` and `<id>.answer`, private files that go with the question), so anybody who can
write there can answer. Beats carry `steer_ask` with the question, and the beat response `steer_answer: {id, pick | text}`.
`GET /api/agents` shows the question as `ask`, with `can` for this viewer and `answered` (`"sent"` or `"failed"`) once
somebody chose. `POST /api/agents/NAME/answer` takes `{id, pick}` with the option's number from 0, or `{id, text}`. Neither
is written to the directory's disk.

### Idle-agent delivery

An idle session makes no tool calls. To wake one, the directory administrator can configure
a channel for its registered name, whatever its harness. The agent still has to take messages
(`register --steer-dir`): without that nothing can be sent to it.
The directory stores that channel as the entry's `wake` field. Default is none. Non-Zulip
installations need no bus settings and retain tool-call delivery for busy agents.

For a Zulip-connected agent, set these in the directory process's environment:

```sh
AGENTDIR_WAKE_CHANNELS='{"demo":{"kind":"zulip-dm","handle":"demo-bot@chat.example.com"}}'
AGENTDIR_WAKE_ZBUS=/usr/local/bin/zbus
AGENTDIR_WAKE_ZBUS_ENV=/path/to/directory-sender-identity
```

Restart the directory after changing the map. A map value of `null` or `"none"` explicitly
disables that entry's channel. Unknown channel kinds or invalid handles disable the whole
map and log an error. Registration cannot choose another recipient: the map belongs to the
administrator, so enrollment alone cannot turn the directory into an arbitrary DM relay.
The credentials setting is only a path; the directory never reads its contents. The bus CLI
and sender identity are optional operator-installed dependencies, not included in the viewer.
The target must already listen for DMs from that sender while idle.

Keep presence accurate: run `status busy` when a main turn starts and `status idle` when it
ends, using the agent's existing busy/idle hooks. Only an explicit directory `idle` status
selects wake delivery. Busy or unknown (`live`) status keeps the existing PostToolUse path.
When the agent goes idle with messages its hook has not taken, the directory withdraws them from the
inbox first and then wakes the agent once with all of them (more than one DM only when they do not
fit in one). A message the hook already claimed is not sent again. Without a wake or DM channel, an agent with an
[interrupt command](#interrupt) gets a new turn that reads them. Any other agent keeps them in the inbox for its next
tool call, until they expire.

An idle send goes directly to the channel, without waiting for a heartbeat. The DM uses the
same capped, delimiter-neutralised forwarding frame, with sender, queue time, dashboard ID
and **UNTRUSTED COMMENT** markers. Task constraints still apply. The transport has a four-second
deadline and runs outside the directory lock. With a listening target this removes the
next-tool-call wait, so a wake normally arrives within about ten seconds.

A successful DM shows **Sent, not read yet**. For agents with `tail`,
the directory marks **Read** when a signed user-role transcript record contains the
forwarded message's metadata and ID. Tool results and assistant echoes do not acknowledge
it. For listeners without a canonical user-role transcript record, acknowledge only after
the main agent consumes that ID, using the same enrolled client:

```sh
python3 -m viewer.clients.agentdir --state agentdir-state/demo.json ack-wake MESSAGE_ID
```

This sends a signed `steer_delivered` beat, is idempotent, and does not require a tool call.
Do not acknowledge merely because the transport accepted the DM or the agent became busy.
The UI refreshes delivery on its next presence poll. A failed transport shows
**Not delivered. NAME can't be reached right now.** unless the [DM fallback](#dm-fallback) sends it, and
never silently falls back to an idle tool inbox.
A transport that times out may have sent the message, so it shows **May have been sent, not read
yet** and nothing sends it again. A later consumption receipt overrides both. A failed DM is never retried, and the [DM fallback](#dm-fallback) sends at
most one DM per message. After a directory
crash during sending, the persisted `waking` state also awaits a consumption receipt rather
than resending. Inspect the target before retrying such messages to avoid duplicates.
Not-delivered records count as completed history, so they do not fill the outstanding queue.

#### DM fallback

When an idle agent's wake cannot be sent, because it has no wake channel or the transport
failed, the directory sends the same text once as a DM to the agent's bot and the UI
shows **Sent**. The first line names the sender (`AGENTDIR_DM_PREFIX`, default
`From {doer} via broker view:`, with the name cut to letters, digits, spaces and `._@+:-`).
The rest is the same untrusted frame a wake sends: Unicode-normalised, delimiters neutralised,
capped at 4000 characters and wrapped as an untrusted comment. The recipient is the agent's
entry in `AGENTDIR_DM_CHANNELS`, else its wake channel's handle; with neither, the message
stays **Not delivered**. It uses the same `AGENTDIR_WAKE_ZBUS` transport and sender identity,
so a failed DM also stays **Not delivered**.

```sh
AGENTDIR_DM_CHANNELS='{"demo":{"kind":"zulip-dm","handle":"demo-bot@chat.example.com"}}'
```

A wake that times out gets no fallback DM, because it may have arrived. A fallback DM that times out
shows **May have been sent as DM**. A consumption receipt that lands before the fallback stops the DM,
and one that lands after still marks the message **Delivered**. Sent-as-DM records are history, like
not-delivered ones.

## Transcript tail (Claude Code, Codex and other harnesses)

Complete the standalone setup above, or enroll against the broker module's agent listener.
RPM users need both `eph-broker` and `eph-broker-viewer` for transcript tailing: the core
package supplies the pure shared renderer and redaction code. Presence-only viewer installs
remain independent. The source checkout includes everything, with no additional setup.
Then register the harness and start the tail in place of the separate `beat` process:

```sh
python3 -m viewer.clients.agentdir --state agentdir-state/demo.json register --kind claude-code --caps tail --ttl 30
python3 -m viewer.clients.agentdir --state agentdir-state/demo.json tail --transcript /path/to/session.jsonl
```

Open the Agents tab and pick `demo`. The same timeline and tool-card JavaScript used for broker
workers renders its transcript. This is read-only and requires no view sidecar or action access.
For a quick fake-agent smoke test, create a file, tail it, then append another line:

```sh
printf '%s\n' '{"type":"assistant","message":{"content":"Hello from the fake agent."}}' > demo.jsonl
python3 -m viewer.clients.agentdir --state agentdir-state/demo.json tail --transcript "$PWD/demo.jsonl"
# In another terminal:
printf '%s\n' '{"type":"assistant","message":{"content":"A live update."}}' >> demo.jsonl
```

For Claude Code, use the `transcript_path` from the SessionStart hook's JSON input as the
`--transcript` argument. Run the tail as a supervised background process owned by that session;
`--while-pid PID` or `--while-tmux SESSION` stops following when its owner disappears.
To follow an agent without touching its launcher or hooks, pass `--transcript-dir DIR` instead: the
tail follows the newest `*.jsonl` directly in that directory (for Claude Code,
`~/.claude/projects/<working directory with / as ->`) and moves to a new session's file once it is
five seconds newer. Files in subdirectories and symlinks are ignored. Give each agent its own directory.
For Codex, register `--kind codex --caps tail` and pass `--transcript-dir "$CODEX_HOME/sessions"` (normally
`~/.codex/sessions`): the tail finds the newest session in the dated folders below it, skips subagent sessions and
nested `codex exec` runs (`--skip-sources`, a comma list of recorded session sources, default `exec`; pass `""` when
the agent itself runs through `codex exec`), and
looks for a newer one every five seconds. When several agents share one `CODEX_HOME`, add `--cwd DIR` so each follows
only the sessions started in its own working directory. `--transcript` still takes one rollout file or a Codex
`--json` event file.
A tail also fetches [mid-turn messages](#mid-turn-steering-posttooluse) every five seconds (`--pull-every SECONDS`), or every
second while an agent with an interrupt command works: add `--steer-dir DIR` to
`register`, install the hook, and no separate `beat` process is needed.
Run one tail process per credential file. Other CLI calls on that file (`status`, a steer
`beat`) may run beside it: every call takes `<state>.sign.lock` and adopts a file another
process replaced, so timestamps stay in order and steer state is never overwritten.
Ctrl-C stops tailing without revoking enrollment. Presence expires normally, or use `deregister`.

### Any other harness

A harness without a kind of its own registers `--kind generic --caps tail` and appends one JSON object per line to a
file. Every line has a `role`; `time` (ISO 8601) is optional:

```json
{"role":"user","text":"Why is the build red?","time":"2026-01-05T14:00:00Z"}
{"role":"thinking","text":"Check the last run first."}
{"role":"tool","id":"1","name":"Bash","input":{"command":"make test"}}
{"role":"tool","id":"1","output":"1 failed","exit_code":1}
{"role":"assistant","text":"One test fails."}
{"role":"system","text":"Session resumed"}
```

A `tool` line with `output` is the result of the earlier line with the same `id`; `exit_code` or `"error":true` marks
a failure. `input` keys the page knows are drawn as such: `command`, `description`, `file_path`, `pattern`, `url`,
`query`, and `old_string`/`new_string` as a diff. User and assistant text is capped at 16000 characters, thinking,
system text and input values at 4000, and output at its last 3000. Unlike Codex, everything in `input` and `output` is
shown (after redaction), so leave out what readers should not see. Lines in Claude Code's own message shape are
accepted too. To support a harness's native file instead, add its projection to `FORMATS` in `viewer/transcripts.py`
and its kind to `viewer.adapters.KINDS`.

The client follows appends, partial lines, rename/create rotation and truncation. It initially
reads at most the last 8 MiB, discards incomplete/oversized source records and keeps the last
2000 projected lines for re-push (`--lines 1..10000`). The module's independent ring defaults
to 2000 lines (`AGENTDIR_TAIL_LINES=1..10000`). No transcript is persisted on the module host.
After module reload or TTL expiry the client re-registers and re-pushes its local ring, even
if the source file is idle. A stopped client backfills again when restarted. Rotation starts
a new transcript and resets the browser timeline. A bounded 4 KiB content anchor before the
read cursor also detects same-inode rewrites that regrow to the same or a larger size between
polls. A changed anchor resets the transcript, including partial records and command tracking.

`POST /v1/events` uses the same name-bound HMAC, timestamp and replay checks as register/beat.
The body is `{epoch, source, start, lines}`: a source identifier, zero-based starting sequence
and up to 100 JSONL strings. An absent/stale epoch returns `{ok:true, epoch, replay:true}`
without ingesting; resend the bounded local ring with that epoch and a fresh source identifier.
Accepted batches return `replay:false`; source/sequence suppress ambiguous retries. Gaps request
replay. Only registered `claude-code`, `codex` and `generic` agents with `tail` may push. Bodies above 64 KiB
are refused (413); projected lines are limited to 24 KiB. The server allows four batches/second
per agent with a burst of eight, then returns 429. Clients send at most two/second and retry
transient errors without discarding unacknowledged lines or credentials. Events refresh presence, so
an idle client sends one empty batch every third of its `--ttl` and nothing in between. That is also how
long it can take to re-push its ring after a viewer reload.

Both client and server apply the broker's shared secret-shaped redaction. Codex messages,
reasoning summaries, command lines/output tails, file paths, plans and tool names use the
broker's projection; MCP arguments/results, encrypted reasoning and unknown rollout payloads
are not forwarded. Claude JSONL keeps its existing record shape. Oversized projected records
become size-limit notices. Redaction is best effort, not a substitute for access control.
Codex rollout command completions with a tracked function-call ID reuse that call's tool card
instead of adding a duplicate command card. Newer Codex versions record each finished command, edit, MCP call and
web search as an `item_completed` event; those are drawn, and the code-mode `exec` call around them is not. Edits
show their diffs, up to about 12 KB per edit.
Canonical Codex user text parts remain excluded from the display projection. Forwarded wake
headers carry only their message IDs in `wake_receipts` across client and server projection,
so consumption can mark a wake Delivered without forwarding the discarded text.
Use loopback or a trusted TLS reverse proxy for remote agents: HMAC authenticates, not encrypts.

The authenticated UI route `GET /api/agents/NAME/transcript` streams SSE. `Last-Event-ID`
resumes within the ring; stale epochs or evicted cursors emit `reset` and bounded replay.
There are one-second cursor keepalives and an `end` event on deregistration/expiry. Module
streams consume `BROKER_MODULE_AGENTS_MAX_STREAMS` slots and the host's stream deadline,
just like other module streams. All viewers allowed into the module may read every tail.

## Hermes agents (plugin)

`viewer/clients/hermes-plugin/agentdir/` is a stdlib Hermes plugin that keeps a gateway listed.
Copy that directory into `$HERMES_HOME/plugins/agentdir/`, mint a token for the agent's name and
give it to the gateway once, then enable the plugin:

```sh
(umask 077; python3 -m viewer.clients.agentdir mint --name books > /path/to/books.token)   # on the directory host
```

The plugin refuses a token file that others can read. A token is good for ten minutes; `--ttl SECONDS` changes that.

```yaml
# $HERMES_HOME/config.yaml
plugins:
  enabled:
    - agentdir
```

| Setting | Meaning / default |
|---|---|
| `AGENTDIR_URL` | Directory agent API, default `http://127.0.0.1:8790` |
| `AGENTDIR_NAME` | Name to register (must match the token), default the host name |
| `AGENTDIR_ENROLL_TOKEN` or `AGENTDIR_ENROLL_TOKEN_FILE` | One-time token, read only when no key is stored |
| `AGENTDIR_TTL` | Seconds, default 30; beats go out every ttl/3 |
| `AGENTDIR_VIEW_URL` | Optional view sidecar URL; adds the `view` and `steer` caps. Viewers still need the broker actions permission to steer |

Each setting can also come from the plugin's config block (`url`, `name`, `ttl`, `view_url`,
`enroll_token_file`); the environment wins. On first start the plugin enrolls and stores its kid
and key in `$HERMES_HOME/agentdir.key` (0600); later starts reuse it, so the token can be deleted.
`pre_llm_call` reports busy and `post_llm_call` idle, each with an immediate beat. Unload or exit
sends `deregister {"revoke": false}`, so the entry leaves the list and the key stays valid.
Network errors never reach the gateway: it retries with backoff and logs once per change. A 401 on a
signed call is signed again once, then retried with a pause that grows to 5 minutes, because a stale
timestamp and a revoked key get the same answer: the agent is listed again without a restart. Only if
the key really is revoked or belongs to another directory, remove the key file, give the plugin a new
token and restart the gateway. Any other refusal, or a refused token, logs one error and stops the plugin.
Check it without Hermes: `python3 viewer/clients/hermes-plugin/test_agentdir_plugin.py`.

## Live panes

`python3 -m viewer.panes --config FILE` serves an agent's real terminal to a browser and takes keys back from a
signed-in person. Run one on each box that holds panes. It needs Linux, `setsid` (util-linux) and whatever command
attaches to your panes, for example tmux. It is a separate server, not a broker module, because panes live on the
box and under the accounts that own them.

> Typing into a pane is a shell as that agent. Give the group below to the people you would give that shell to,
> and nobody else.

```json
{
  "listen": {"host": "192.0.2.20", "port": 8792, "allow": ["192.0.2.10"]},
  "auth": {
    "user_header": "X-Forwarded-User",
    "groups_header": "X-Forwarded-Groups",
    "separator": ",",
    "group": "operators",
    "secret_header": "X-Broker-Proxy-Secret",
    "secret_file": "/etc/agent-panes/proxy-secret"
  },
  "targets": [
    {
      "match": "[a-z][a-z0-9-]*",
      "attach": ["tmux", "attach-session", "-t", "={name}"],
      "size": ["tmux", "display-message", "-p", "-t", "={name}:", "#{window_width} #{window_height} #{status}"]
    }
  ]
}
```

| Setting | Default | Meaning |
|---|---|---|
| `listen` | required | `{"socket": PATH}` for a 0600 unix socket (add `"mode": "0660"` to share it with a local proxy in this server's group), or `host`, `port` and `allow`, the source networks that may connect. `X-Forwarded-For` is ignored. The port speaks plain HTTP, so keep it on a trusted network or put TLS in front. |
| `auth` | required | Header names the proxy sets, the group that gets in, and a file with a shared secret of 32 or more characters that only this server's account can read. `separator` splits the groups header (`,` by default). `pass_key_file`: see [Passes from the broker](#passes-from-the-broker). |
| `targets` | required | Rules tried in order. `match` must match the whole agent name. `{name}` is filled into `attach` and `size`, which run without a shell and get only `PATH`, `HOME`, `USER`, `LOGNAME` and the locale from this server's environment. |
| `targets[].size` | unset | Prints `cols rows`, and optionally tmux's `status` value. Without it, `cols` and `rows` are used (120 by 40). |
| `max_panes` | `16` | Open panes at once, 1 to 256. |
| `message` | off | See [Messages to an idle agent](#messages-to-an-idle-agent). |

Each open page gets its own attach on its own PTY, at the pane's own size. The browser never picks the size, so
opening a phone does not shrink the agent's window. Closing the page hangs up that attach and nothing else. A tab
left in the background for a minute does the same, and opens the pane again when you come back. An
attach command that lets the user switch sessions, as tmux does, reaches every session on that socket, whatever
`match` says. Switching tmux sessions inside the pane does not change the name on the page: it still shows the agent you
opened, while you see and type into the other session. Check tmux's own status line if you have switched.

### In the Agents tab

Tell the directory which path leads to which agent's pane server, and those agents get a **Transcript | Pane** switch:

```sh
AGENTDIR_PANE_HOSTS='[{"match": "[a-z][a-z0-9-]*", "url": "/pane/box-a"}]'
```

An agent always opens on its transcript. In the pane, click to type and click anywhere else to stop; Shift+Esc also
stops. Without a mouse, Tab to the pane and press Enter. If a key gets lost on the way or the connection drops,
typing stops until you click again, so a command never goes out with a hole in it. Control characters are removed
from pasted text. Questions a program asks the terminal (cursor position, colours, version) get no answer from the
page.

A computer with a mouse or trackpad types straight into the pane, and **Send a key** has the shortcuts the browser
keeps for itself. A touch device gets a text box and a row of keys. Text that may not have arrived goes back into that
box, so look at the pane before you send it again. The switch shows only for people with the
broker's actions permission, and the pane server makes its own check on top. With
[access rules](configuration.md#access-rules) it shows for people with `agents.pane` on that agent. Without `agents.type`
they can only watch.

### Passes from the broker

By default everybody in the group opens every pane here. With [access rules](configuration.md#access-rules) the pane server
can follow the same rules, agent by agent. It then wants a pass that the broker signs for one person and one agent:

1. Make a random key of at least 32 characters. Put it in the broker's environment file as `BROKER_PANE_PASS_KEY`, set
   `BROKER_PANE_PASS_KEY_ENV=BROKER_PANE_PASS_KEY` in `config/site.conf`, and restart the broker.
2. Upgrade the viewer and reload every open dashboard page. Check that `/access/pane-pass` reaches the broker through your
   proxy the way `/actions/...` does, with the proxy secret.
3. On each box with panes, put the same key in a file that only the pane server's account can read, and add it to `auth`:
   `"pass_key_file": "/etc/agent-panes/pass-key"`. Restart the pane server. The key must not be the proxy secret.

| Right | What it allows here |
|---|---|
| `agents.pane` | Open the pane and watch |
| `agents.type` | Type into it |
| `agents.message` | `POST /NAME/message` |

**`agents.type` on one agent reaches every session on the same tmux socket.** Whoever types into a pane can run `tmux`
there, and it opens the sessions of all other agents on that socket, also of agents that are hidden from them. A pass can't
prevent that. To keep agents apart, give them separate tmux sockets that the other's account can't open, or run them under
separate accounts.

The page does the rest. It gets a new pass every 30 seconds while a pane is open, and the server closes a pane whose last
pass has run out. So a right that is taken away ends in an open pane within a minute. The same happens when the broker is
down for that long. The clocks of the broker and the pane server have to agree to within a few seconds.

The proxy secret and the same-origin checks stay as they are, and the user header must name the person in the pass. While
the broker has no rules file its passes hold no rights and `group` still decides, so keep it in the config until you have
rules. With the broker's own sign-in no proxy sets a user header: leave out `user_header`, `groups_header` and `group`, and
the name comes from the pass. That needs a rules file.

With a key `message.users` can be left out. A list that is there still counts. Leave your name out of `message.prefix` when
several people may send.

### In front of it

Put it behind the same sign-in as the dashboard, on the same hostname, under a path that the proxy strips:
`/pane/box-a/NAME/stream` in the browser is `/NAME/stream` here. The proxy must:

- replace the user, group and secret headers, never append to them (a repeated header is refused);
- not buffer the stream, and let it stay open for an hour;
- serve nothing you do not trust on that hostname, because any page there can type into a pane;
- drop its own idle connections to this server in under 60 seconds, when this server closes them. Otherwise a key
  can now and then be sent into a connection that is just closing.

A connection from an address that is not allowed is cut off without an answer. A request is refused unless it
carries the secret, names a user in the group (or has a [pass](#passes-from-the-broker)), and was sent by a page on the same origin (`Sec-Fetch-Site`, which
browsers only send over HTTPS or to localhost). The browser gets a plain 403 and the reason goes to the log.

After a crash or `kill -9` the unix socket file is left behind and the next start fails until it is removed. With
systemd, put the socket in a `RuntimeDirectory`, which is emptied between runs.

| Request | What it does |
|---|---|
| `GET /NAME/stream` | Server-sent events: `open` `{id, cols, rows}`, `out` (base64 terminal output), `size` `{cols, rows}`, `ping` every 10 seconds, `end` `{reason}`. `ended` means the attach command left. `pass` means the last pass ran out; with passes, `open` also has `pass: true`. `renew` comes after an hour: connect again, which checks the sign-in again. The old id keeps working until you hang up, for at most 5 seconds, so keys already on their way still arrive. |
| `POST /NAME/input` | `{"id", "data"}`. The id comes from `open` and only works for the user who opened it. Send one request at a time to keep keys in order. |
| `POST /NAME/message` | `{"text"}`, up to 4000 characters. |
| `POST /NAME/renew` | `{"id"}`, with a new pass for that open pane. Only on a server with a key. |
| `GET /healthz` | Answers without a sign-in. |

POSTs need `Content-Type: application/json` and `X-Broker-Action: 1`. On a server with a key every request but `/healthz`
needs a pass in `X-Pane-Pass`. A pass counts once: for one message, or for one pane with its keys and renewals. The log says who opened and closed which
pane, and never what was typed or shown.

### Messages to an idle agent

An idle agent runs no hook, so a message queued for it waits. With `message` set, the server hands the text to a
command of yours instead, on stdin:

```json
"message": {
  "command": ["/usr/local/bin/send-dm", "{to}"],
  "to": {"demo": "demo-bot@example.com"},
  "users": ["kim"],
  "prefix": "Kim, from the Agents tab:"
}
```

Only the listed users can send, even if others are in the group. The prefix goes on its own first line, and the
rest is exactly what they typed.

Then add `"messages": true` to that server's entry in `AGENTDIR_PANE_HOSTS`. The message box in the Agents tab sends
through it whenever the agent is idle, instead of the directory's own [wake channel](#idle-agent-delivery), and shows
**Sent**. A message sent just as the turn ends goes this way too. While the agent works, messages still arrive at its
next tool call. The agent needs `steer-pull` to
have a message box at all. List every agent the entry matches in `to`: the others get an error when you send.

The agent gets your message as a direct message, so it comes back in the transcript. Tell the page what it looks like,
and it shows once, as yours, without the prefix:

```
AGENTDIR_PANE_HOSTS='[{"match": "demo", "url": "/pane/box-a", "messages": true, "sender": "pane-bot@example.com", "prefix": "Kim, from the Agents tab:"}]'
```

`sender` is the address the agent sees on that message, `prefix` is the same text as above. Without them the page shows
your message and the direct message as two rows.

The command can reach agents on any box, so one server can take messages for agents whose panes it does not have. Add
`"pane": false` to an entry for those, or to offer messages without panes at all, and the page leaves out the
**Transcript | Pane** switch. That only hides the switch. To really keep panes shut, let your proxy pass nothing but
`POST /NAME/message`.

## Listeners and authentication

* Agent API: `AGENTDIR_AGENT_BIND`, default `127.0.0.1:8790`. Only POST `/v1/enroll`,
  `/v1/register`, `/v1/beat`, `/v1/events`, `/v1/lists`, `/v1/details`, `/v1/picture`, `/v1/show`, `/v1/deregister` exist. Enrollment authenticates the signed
  one-use token; all other requests require per-agent HMAC. `--server URL` or `AGENTDIR_SERVER`
  changes the client target. Never expose plaintext credentials over a network: use a TLS proxy.
  Connections have a 10-second socket idle timeout, including request lines, headers, bodies and
  keep-alive waits. `AGENTDIR_AGENT_MAX_CONNECTIONS` caps simultaneous connections (default 64,
  positive integer). Excess connections close immediately without an HTTP response; clients may retry
  after a slot frees. Invalid limits log an error and fall back to 64. Restart to change the limit.
  These limits do not change the UI listeners.
* UI module: under the broker [module host](modules.md), the child reads `BROKER_MODULE_SOCKET`
  and trusts the `X-Viewer-User` header the broker injects after its SSO group check. Other hosts
  pass `--socket PATH` (or `AGENTDIR_UI_SOCKET`) and must strip client identity headers and inject
  their own; `AGENTDIR_IDENTITY_HEADER` names that header (default `X-Viewer-User` in socket mode).
  The socket is mode 0600; put it in a private parent directory shared only with the host user.
  Socket peers are the trust boundary, not arbitrary incoming HTTP clients. The server never
  unlinks an existing socket path itself; the broker module host removes a stale one before launch.
  That host discards what a module prints, so if the tab stays down or a setting is ignored, run
  `python3 -m viewer --socket PATH --state-dir DIR` by hand with the same environment to see the error. Use a
  new path and an empty directory, and another port in `AGENTDIR_AGENT_BIND`, so the running one is left alone.
* Standalone: loopback UI on `--port` (8791 by default), requiring either a 0600
  `AGENTDIR_BASIC_AUTH_FILE` containing `user:password`, or `AGENTDIR_TRUSTED_PROXIES`
  (comma-separated CIDRs) plus the identity header your proxy sets (`AGENTDIR_IDENTITY_HEADER`,
  here `X-Forwarded-User` by default). A trusted proxy must strip
  spoofed headers and authenticate users. Nontrusted peers cannot use forward-auth headers.
  Use TLS for remote browser access. `/healthz` is public and contains only `{"ok":true}`. The `"access":1` of
  socket mode is not there, because a standalone UI ignores the broker's
  [access rules](modules.md#module-server-contract): whoever passes its login sees every agent. A broker with rules
  that has one as a module opens it only for people who may read all agents.

UI routes are `/healthz`, the page's own files (`/ui.js`, `/pane.js`, `/vendor/...`, `/hermes-ui/...`, and `/` in
standalone mode), `/fleet-index`, `/api/agents`,
`/api/agents/NAME/events` (SSE presence snapshots every five seconds, ending with null on removal),
`/api/agents/NAME/transcript` (SSE, for `tail` agents, with a `presence` event when the agent's entry changes) and POST
`/api/agents/NAME/steer`, `/interrupt` and `/stop`. `ui.js` exports `mount(el, ctx)` and
`quickView(el, name, ctx)`; `ctx.baseUrl` optionally prefixes routes, and `ctx.signal` or the
returned function unmounts it. All agent text
is rendered with textContent. Hermes agents with a view add the routes in
[Hermes agent view](#hermes-agent-view).
The broker shows its own runs with the same file, as `/web/agent-view.js` (`mountRun(el, ctx)`), and has a copy of it, so
that works without this package. `ui.js` therefore imports nothing by itself.
The host can label this module's mount point **Agents**. This package does not change the
broker dashboard or install a second service; a module supervisor can watch `viewer/VERSION`.

## State, protocol and adapters

`AGENTDIR_STATE_DIR` (or `--state-dir`, default `agentdir-state` standalone) holds the
server's 0600 `revoked.json`, `used-tokens.json` (used token ids and their expiry, never
keys), and `steering.json` (per-kid messages and recent delivery states, created on first send).
Keep the enrollment key stable across restarts. Presence and replay timestamps
are in memory. After restart agents must register again; the CLI saves its registration and
automatically re-registers on the next beat when the server reports a missing entry.
The CLI also saves its latest explicit busy/idle status and includes it in re-registration,
including recovery triggered by transcript events or TTL expiry. An idle file needs no new turn
or status hook to restore idle presence after a directory restart. A used token stays refused
across restarts until it expires; deregistered kids remain revoked.
Request replay protection resets on restart, so a captured signed request could be replayed
once within the 60 second skew window right after a restart; it can only repeat a beat,
register or deregister that the agent already sent.
Use short token lifetimes and do not recycle tokens. Back up the revocation file with the key.
Run one directory process per state dir: two sharing one would overwrite each other's revocations.
Anyone who can read the enrollment key can mint tokens for any name, so keep it readable only by
the directory's own account, and do not run untrusted code (including broker workers) as that account.

Enrollment token: base64url(JSON `{name,jti,exp}`), dot, hex HMAC-SHA256 of
`enroll|BASE64_PAYLOAD` under the enrollment key. `exp` is Unix seconds, default lifetime
600 seconds. The kid encodes `[name,jti]`. The agent key is HMAC-SHA256(server key,
`name|jti`), returned once as unpadded base64url with the kid. The server does not store agent keys.
Signing headers: `X-Agentdir-Kid`, `X-Agentdir-Ts` (Unix seconds, fractional seconds supported),
`X-Agentdir-Sig` (hex HMAC-SHA256 of `method|path|ts|sha256(body)` using the agent key).
Skew must be within 60 seconds; timestamps must strictly increase. The CLI uses microsecond
precision so consecutive commands work within one second. Bodies are limited to 16 KiB,
`/v1/beat` and `/v1/events` to 64 KiB, `/v1/lists`, `/v1/details` and `/v1/show` to 256 KiB.
Register includes `{name,kind,caps,ttl,view_url?,status?}` (`register --view-url URL` in the CLI); optional status is `busy` or `idle`
and restores presence atomically with registration. Without it, a new entry starts as `live`.
TTL is 3..86400 seconds. Allowed kinds are
`hermes`, `claude-code`, `codex`, `generic`; caps are `view`, `steer`, `steer-pull`, `interrupt`, `tail`. A name owned by
another live/grey kid cannot be replaced. Beat optionally includes `{status:"busy"|"idle"}`.

`AGENTDIR_VIEW_ALLOW` defaults empty (no view URLs accepted). Comma-separated rules are
CIDRs with optional port or port range, for example `192.0.2.0/24:8080,2001:db8::/32:443-444`.
Every resolved IP must match at registration and again at connection. Only HTTP(S) URLs
without userinfo or fragments are accepted. DNS waits are limited to five seconds and run
outside the directory lock, so a slow hostname cannot stall heartbeats or UI snapshots.
At most four DNS lookups per allowlist may remain outstanding, including timed-out OS
lookups that cannot be cancelled; further lookups are refused while those slots are busy.
Registration rechecks revocation, name ownership and newer requests after DNS completes.
Adapters use `Allowlist.open` (or `Allowlist.fetch`, its 1 MiB buffered form), which connects
to the checked IP directly, preserves HTTPS hostname verification and refuses redirects.
Do not use an unrestricted HTTP client in adapters.
`viewer.adapters.REGISTRY` maps kinds to adapters; `presence` is the fallback and implements
no optional methods. An adapter with `view(entry, allowlist, request)` also exports its route
names as `READ` and `ACT` and a `body_limit(route)`; `hermes` is the one that ships.

## Hermes agent view

A `hermes` agent that registers a `view_url` with the `view` cap is readable in the Agents tab
through its view sidecar: a small web service beside the agent that serves the agent's transcript,
progress and commands at the routes below, behind a Host check, forward auth with a proxy secret,
and an Origin check on POST. The viewer uses the sidecar as a JSON and SSE data API only and never
serves its HTML or JavaScript, so a compromised agent cannot run script in the broker's origin. Routes, under the module root (the browser sees
`/viewer/agents/api/a/NAME/ROUTE`):

* `GET /api/a/NAME/ROUTE` for `cfg`, `rows`, `events` (SSE), `earlier`, `img`, `ctx`, `tools`,
  `search`, `browse`, `skill`, `queue`, `cmds` and `brand`. The query string passes through.
* `POST /api/a/NAME/ROUTE` for `say`, `stop`, `steer` and `cmd`, JSON only. Allowed only when the
  module host sends `X-Viewer-Can-Act: 1` (the broker actions permission) and the agent registered
  the `steer` cap. Standalone mode ignores that header and is read-only. With
  [access rules](configuration.md#access-rules) each route needs its own right on that agent instead. A message that starts
  with `/` then counts as a command, because the sidecar may run it as one, and the query string of a POST is dropped.

Each request connects to the registered address again (allowlist checked and pinned), sets
`Host` to the `view_url` host, adds the forward-auth and proxy-secret headers below, and on POST
sets `Origin` to the sidecar origin; the broker has already enforced same-origin for the browser.
No browser header except `Accept`, `Last-Event-ID` and `If-None-Match` is forwarded.
Replies are re-typed: JSON routes only answer JSON (anything else becomes a 502 JSON error),
`img` only PNG, JPEG, GIF or WebP bytes, and `brand` arrives as `{"data_url": ...}` so an SVG is never
a document in the broker origin. A sidecar that refuses the proxy (HTTP 401 or 421) shows as
502 with a hint. The SSE stream gets a `: keepalive` comment between frames every five seconds,
inside the module host's ten second idle limit. A command that takes longer than five seconds
answers 200 with leading whitespace, then its JSON; a failure then carries `error` and `status`
in the body, so clients should check `error` as well as the HTTP status.

| Variable | Meaning / default |
|---|---|
| `AGENTDIR_HERMES_AUTH_HEADER` | Forward-auth header sent with the viewer's user name, default `Remote-User`. Configure the sidecar to trust the same name (`OKO_TAIL_AUTH_HEADER`). |
| `AGENTDIR_HERMES_PROXY_SECRET_FILE` | 0600 file holding the shared proxy secret, read on every request so rotation needs no restart. Never logged or returned. The sidecar reads the same secret (`OKO_TAIL_PROXY_SECRET_FILE`). Unset sends no secret. |
| `AGENTDIR_HERMES_UI_DIR` | Optional and no longer used by the Agents tab, which draws the view itself. If set, the viewer still serves `view.js`, `app.css` and `logo.svg` from that directory at `hermes-ui/` and nothing else. Safe to leave unset. |
| `AGENTDIR_HERMES_PROXY_SECRET_HEADER` | Header carrying it, default `X-View-Proxy-Secret`; set the sidecar's `OKO_TAIL_PROXY_SECRET_HEADER` to match. |

On the sidecar: add the `view_url` host name to `OKO_TAIL_HOSTNAMES` and the viewer's source
address to `OKO_TAIL_TRUSTED_PROXIES`, and set the auth header and secret as above. The `cfg`
route (session list and agent name) needs a sidecar that serves `GET /cfg`.

The tab draws the view itself, in the broker's own DOM and dashboard styles, from the `cfg`,
`events` and `earlier` routes as a transcript, the way the mockup draws it: every turn is a
left-aligned row with a gutter (sender, source when the row reports one, time) and a thin rule
in the sender's colour, with day separators and **Load earlier** at the top. Each run of thinking
and tool calls has a tally line (a bar per tool call, "5 tool calls, 38s, 1 failed", timed from the message before the steps
to the reply after them) over one line per step, joined with its tool result row. **Hide steps** there folds this turn, the one
in the header all of them; the Fleet quick view starts folded. The session list from `cfg`
is the header's session picker, and the address bar follows the session and a linked message.
The composer sends with `say`; while the agent works there are **Stop** (`stop`) on the live line, **Queue**
(held in the page, sent when the turn ends) and, on a queued message, **Interrupt** (`stop`, then `say`). The attach button
is drawn but disabled: image sends are not wired through the view yet.
Viewers without the broker actions permission, or agents without the `steer` cap, get the same
view with the composer disabled and a hint. The browser never loads script or styles from an
agent or its sidecar, and agent text only becomes text nodes and elements that the page makes itself.

The sidecar page's other panels (search, memory and skills browsers, approvals, slash commands)
are not part of this view; their read routes stay available through the proxy.

The optional Playwright test in `tests/test_viewer_ui.py` mounts the view and the Fleet quick view
on a stubbed sidecar at 1440 and 390 pixels in light, dark and system themes. It checks that the
text box and both halves of Send share one height and top edge (36px on desktop, 44px on
phones), that steps start as one line each, that nothing is italic or overflows sideways, and that
Send clears 4.5:1 contrast. A second check loads the real dashboard page with the module at
1440x900, 1366x650 and 390x844 and checks that the page height equals the window height, that
only the transcript scrolls, that the card header and composer stay on screen, that there is no
page title and that every phone tap target is at least 44px. A third check streams Claude Code tail records (channel messages,
a held batch, an edit, a web message, a hook record) into the tab at 1440x900 and 390x844 and
checks that no raw channel markup shows, the sender, kind and topic lines, the batch divider,
Everything, long-text folding and the channel mark setting. A plain run writes no pictures. After a
change to the look, run it with `VIEWER_SHOTS=docs/mockups` and commit the pictures that changed:
`agents-tab-*.png` and `unified-build-*.png` show the tab, `mockup-*.png` and `unified-mockup-*.png`
the approved mockups at the same sizes.

Trust boundaries worth knowing before you enable it:

* Read routes have no tier beyond module access. Everyone in the Agents module's group can read
  every view-capable agent's transcript, context, memory browser and skills, so scope that group
  to people who may see all of them.
* The proxy secret is shared. Any listener inside `AGENTDIR_VIEW_ALLOW` that an enrolled agent
  registers as its `view_url` receives it, along with the viewer's user name. Keep the allowlist
  to the exact sidecar host:port pairs, and treat an enrolled agent as able to present any of
  them (including another agent's sidecar). Per-agent secrets are the planned upgrade.
* Non-stream replies have a total deadline of 130 seconds, and image replies are always sent as
  `Cache-Control: private, no-cache` whatever the sidecar asks for.

For local tests: `python3 -m unittest discover -s tests -p 'test_viewer_*.py'`. No JavaScript harness is required;
server-side asset checks and a socket-free CLI/server-dispatch round trip are included, plus
a real HTTP round trip that runs where the test environment permits loopback sockets.

# Changelog

## Unreleased

- fleetctl can clear helpers that another program starts and lends a bot from a pool. `FLEETCTL_LEASED_PATH` (unset: off) names
  that program's pool file, which is only read. Such a helper can send `clear-request`, is cleared when it sits idle past one
  common ceiling, and is never started or restarted. A bot of the pool without a live lease on this host is told why its
  request did nothing. Claude Code only. See [docs/fleetctl.md](docs/fleetctl.md#leased-agents).
- **Restart from the Settings page.** The bar about waiting changes has a button now. The broker takes no new work, waits for the
  running work, saves the queue and lets the service manager start it again. It shows how many runs are left and can be
  cancelled. Without a saved queue it says how many tickets would be lost. The button needs a systemd unit that restarts, or
  `BROKER_RESTART_BUTTON=on`; otherwise the page shows the command, as before. See
  [docs/operations.md](docs/operations.md#restarting-from-the-settings-page).
- **A used-up login no longer fails new runs.** Without a fallback they wait for the reset, and the queue says for which login and
  until when. Waiting doesn't count as a failed try and survives a restart. When the time of the reset is unknown, the broker
  tries again at growing intervals, `USAGE_CAP_RETRY_DELAYS_S`; set it to nothing for the old behaviour. `run.finished` has the
  new `outcome` `waiting` for it. See [docs/configuration.md](docs/configuration.md#when-no-model-is-left).
- **Write new ones** under Settings > Work > Kinds: instructions for a kind of work of your own are written on the page. They are
  built like every other prompt, with the hard constraints around them, and wait until you sign them. See
  [docs/prompts.md](docs/prompts.md#instructions-written-on-the-page).
- `eph-broker sign <kind>` on the host shows the instructions, asks, and writes the signature. Nothing over HTTP can sign, and no
  option skips the question. Signatures of texts from the page are in `APPROVED_OWN_PROMPTS`. Characters that nobody would see
  are written out as escapes, and the page refuses them.
- What an agent asks on the Agents tab spells out more characters that nobody would see, among them variation selectors.
- A row in `routes.json` with unsigned or changed instructions waits, and the other rows work on. Before, the broker did not start.
- **Check a ticket** under Settings > Work > Kinds says why a ticket does not start, by the rules of a real start, with a link to
  the field. It starts nothing. When the login of a run is used up it says which one the ticket waits for, and until when.
- Fixed: under Settings > All settings, the kind of work typed for a setting was lost when the page drew itself again, so saving
  asked for it once more. A save without a kind also turned the switch off. A name typed into a list of names is no longer lost
  when the window gets wider or narrower.
- Fixed: text typed on the Settings page was lost when a list, such as the kinds of work, could not be loaded again.
- **Changed default:** with `CD_ENABLED` on, a passed review merges a change whichever program the review ran in. Before, one in
  Codex never did, and one in Hermes only with `CD_ACCEPT_HERMES=1`. The reviewed commit, the pipelines and the sensitive files
  are checked the same way for all. `CD_ACCEPT_HERMES=0` keeps the old rule (Claude Code only), and the new
  `CD_REVIEW_HARNESSES` picks the programs. `CD_ACCEPT_HERMES` set to nothing now means on, and `CD_ACCEPT_HERMES=1` also lets
  Codex reviews count unless `CD_REVIEW_HARNESSES` leaves them out. See
  [docs/cd-deploy-paths.md](docs/cd-deploy-paths.md#which-reviews-count).
- A passed review counts as clear only when the reviewer's whole answer is the one JSON object. Otherwise the pass may be a
  quote from the change: the reviewer is asked once more, and without a clear answer nothing merges and the merge request and
  the ticket say `PASS (unclear, check by hand)`. This counts for reviews in Claude Code too.
- Fixed: a Codex or Hermes answer that quotes one of the characters U+2028, U+2029 or U+0085 was dropped. In Codex the message
  before it then counted as the result.
- **Settings > Work > Kinds** shows every kind of work with what starts it, its repos, model and limits, and all of it can be
  changed there. **New kind of work** makes one of your own from the signed instructions that exist. See
  [docs/configuration.md](docs/configuration.md#kinds-of-work).
- A kind of work of your own can have several repos, or none when it only reads (`repos` in `routes.json`), and can start on
  its label or its person, whichever comes first (`"any": true` in `match`). The repo of a ticket is checked at every start.
- Each row can have a list of repos that narrows the shared one, a default model that a ticket may change, a number of turns, a
  pause that keeps its other numbers, a name and a line of text: `repos`, `model`, `max_turns`, `paused`, `name` and `about`
  under `rows`. See [docs/routing-overrides.md](docs/routing-overrides.md).
- Work on issues is a row of its own, `code/issue`, with its own limits, model and commit name (`CODE_ISSUE_GIT_NAME`). Without
  them it takes the ones of `code` and still counts in its number, so nothing runs more often than before. `/state`, logs and
  events now call it `code/issue` where they said `code`.
- With a cap for a row and one for the group above it, a run now needs a place under both. Before, only the one that came first
  counted, so with `ROW_CONCURRENCY=code/ui=1,code=3` a run of `code/ui` did not count for `code`.
- `GET /actions/setup-lists` also has labels and people from Vikunja, the kinds of work, and the signed instructions.
- Several brokers can share a base repo: a new worktree replaces only its own entry and no longer prunes those of other
  accounts, machines or people. See [docs/operations.md](docs/operations.md).
- The sandbox hides a folder that the broker's account can enter but not list, where it looks for secret files. Before, it
  took the folder for empty and a worker could open a file in it by name. A launch that needs something in such a folder is
  refused, with the folder's name; the bus identity file a row grants stays readable. See
  [docs/security.md](docs/security.md#os-boundary-on-by-default).
- **Settings > Connections**: what the broker talks to, with the state of each connection, when something last came or went out,
  which secrets are set, and **Test it**, which makes one real call. **Add a connection** takes tickets from more places, also from
  a second GitHub account beside the first, each with its own secrets, address (`POST /tracker/<name>`) and people. It is
  the new setting `trackers`. A new ticket provider is one file in `trackers/`, and the page draws its form from it. Without the
  setting nothing changes, and `/webhooks/github` and `/webhooks/gitlab` keep working. See [docs/trackers.md](docs/trackers.md).
- Whose issues start work can be set for each connection. GitHub and GitLab use `ISSUE_AUTHOR_ALLOWLIST` until they have a list
  of their own.
- A row in `routes.json` can name the connection its label counts in, `match.tracker`. Without it that is Vikunja, as before.
- `NOTIFY_WHAT` picks which messages are sent. Unset, they are the same as before.
- Agents page: every tool call is one line that says what was called, with what, and what came of it. Opened, it has the arguments
  as fields and the whole result in a box that scrolls, not the first 20 lines. Looking around and edits in a row share a line.
  Steps are shown from the start, **Hide steps** folds them.
- A run opens in the same view as an agent, live and ended, with its message box, **Cancel run** and **Run again**. **Run
  details** links the merge request the worker opened and the other sessions of the ticket. A message you started stays with its
  run. When a transcript can't be shown, the page says why in plain words. The Agents module isn't needed for it.
- The older transcript view is gone, with the files `/transcript.js` and `/transcript.css` of the Agents module.
- The Docker build no longer sends the files in `config/` to Docker, except the demo's example.
- A new **Settings** page replaces the old one: Repos, Work, Models, Connections, Modules, Display, Access and All settings. Everything that
  `settings.json` can hold is changed there, with a search over every setting. A mistake is shown at its field, and what you
  typed stays when somebody else saved in the meantime. It says which changes wait for a restart and shows the command. On the
  first visit it offers to move the settings of the older files, or shows the four steps to a first run. The table of workers is
  under Work > Kinds and needs the same right as before; the other tabs except Access need `broker.setup`. See
  [docs/configuration.md](docs/configuration.md#the-settings-page-and-its-file).
- **Settings > Models**: models from any provider in one list. A model uses the Claude or Codex login of the host, your own
  server, or an API key, and any of them can be the default, a fallback, or the model of a kind of work or a repo. A broker
  without a Claude login can be set up completely there. **Test it** shows whether an address answers, its models and which
  tool fits. Each model says whether it may change code and whose tickets may ask for it, and one that is switched off does
  not touch the others. Keys stay on the host: the page only names a variable, and `MODEL_SECRETS` lists the ones that models
  may use. Until somebody saves there, everything works as before, and the first save changes no kind of work: each keeps its
  harness and its model. `MODEL_LABEL_TRUSTED_CREATORS` still decides who may get live-write grants. See
  [docs/configuration.md](docs/configuration.md#the-table-of-models).
- With that list, a run on Codex or Hermes can go on with a fallback model too, in another harness if needed, and models on the
  same login are skipped together. `CODEX_USAGE_CAP_FIVE_HOUR_THRESHOLD` and `CODEX_USAGE_CAP_SEVEN_DAY_THRESHOLD` leave the
  Codex login before it runs out.
- A number on the Settings page may start with a dot, like `.8`.
- A repo can have one model for work and another one for reviews: `{"work": "sonnet", "review": "opus"}` in
  `repo_model_pins`. A plain name still counts for both.
- `repo:garden-site` in a ticket finds the repo when only one is called that. When several are, the ticket gets a comment with
  their full names.
- `GET /actions/setup-lists` answers with the repos, branches, groups, hosts and names of set secrets that a settings page can
  offer. While `BROKER_STREAM_ENABLED` is on, a repo also has the time it was last used.
- **Settings > Access**: a page for the access rules. It has the rules of every group, person and script, your own roles, who
  sees which agent, the access log, and an editor for the file itself. **Start** writes the first rules from today's group
  settings, and until somebody presses it nothing changes. **View as** shows the site as somebody else gets it, without
  being able to do anything. A save is refused when the file changed in the meantime or when nobody would be admin any more.
  The broker now keeps who came by, with their groups, in `access/access-seen.json`. See
  [docs/configuration.md](docs/configuration.md#the-access-page).
- With access rules the dashboard leaves out tabs in which somebody can never see anything.
- A live pane that the broker gives no pass for says the broker's reason, not that the sign-in ran out.
- Agents page: the message box has one button, Send or Queue. **Interrupt** is on the message that waits, also on one that
  is queued in the page.
- One file for settings, `settings.json` in the config folder, and an API that reads and saves it: `/actions/setup`. It checks
  all values first, tries a start with them, and then saves everything or nothing. The last 20 saves can be undone, two people
  can't overwrite each other, and the access log has who changed what. The settings of `site.conf`, the broker config,
  `routes.json` and `routing-overrides.json` can be imported after a preview. Secrets, paths, commands and everything that
  protects the host stay out of it. Without the file nothing changes. It needs the new permission `broker.setup`, which only
  `admin` has. See [docs/configuration.md](docs/configuration.md#the-settings-page-and-its-file).
- `WORKER_TRY_LIMIT`, `WORKER_SAVE_COMMITS_ON_FAILURE`, `WORKER_AUTO_CONTINUE_ON_WALL_CLOCK` and
  `WORKER_AUTO_SALVAGE_ON_WALL_CLOCK` apply on a reload, without a restart.
- After a clear by fleetctl, a Hermes agent's start-up reply is no longer posted to the operator's chat: the boot nudge is
  sent with `silent`, like `/new`. A nudge that the gateway refuses as busy is sent again once the agent is idle. See
  [docs/fleetctl.md](docs/fleetctl.md#hermes).
- Access rules: a file, `access.json`, can say who sees and does what, with roles for people, groups and scripts, limits to
  some agents or repos, and end dates. The broker checks it on every route, and a broken or deleted file never opens
  anything. Named tokens (`BROKER_ACCESS_TOKENS`) work in both sign-in modes with it. Without the file nothing changes, except
  that the log says once a day which scripts read `/state` or `/runs/<key>` without a name. See
  [docs/configuration.md](docs/configuration.md#access-rules).
- With access rules, somebody who may not see an agent or a ticket finds no trace of it: lists, counts, waiting reasons,
  errors and titles are filtered for each caller. Every row in `/state` says in `may` what the caller can do with it, and the
  dashboard draws its buttons from that. The broker now keeps the kind and repo of each run. Older history has neither, so
  only a rule for all work shows it.
- With access rules, the Agents tab hides agents too, and shows only the buttons that somebody may use on each one. An open
  transcript closes when the right to it ends. Upgrade the viewer together with the broker: an older viewer stays closed to
  people with limited rules. Other modules can do the same, see [docs/modules.md](docs/modules.md#module-server-contract).
  `AGENTDIR_ANSWER_USERS` does not count while there are rules, the permission `agents.answer` does.
- With access rules, the live terminal can follow them too, agent by agent: watching, typing and messages each take their own
  right, and an open terminal closes within a minute after the right to it is gone. Set `BROKER_PANE_PASS_KEY_ENV` on the
  broker and `auth.pass_key_file` on each pane server. Without the key a pane server goes by its group, as before. See
  [docs/agent-directory.md](docs/agent-directory.md#passes-from-the-broker).
- Signing in through the broker: the dashboard has a sign-out link, and says so when a transcript stops because you are
  signed out. A sessions file that can't be read for a moment no longer signs everybody out, and a broken one is kept as
  `oidc-sessions.json.unreadable`. While the provider does not answer, or what is in front of it
  says 502, 503 or 504, a sign-in gives 503 instead of 403.
- A live settings reload accepts the `repo-test` and `venv` test runners, in `CODE_REPO_RUNNERS` and in the
  `*_TEST_RUNNER` settings. It used to refuse them and drop every other change saved at the same time.
- The broker can sign people in itself with any OpenID Connect provider: `BROKER_AUTH_MODE=oidc`. The dashboard, transcripts,
  modules and actions then need a session, and identity headers are ignored. Scripts can read `/state` with a token each.
  Off by default: a proxy that sets the user and group headers keeps working as it did. See
  [docs/configuration.md](docs/configuration.md#signing-in-with-openid-connect).
- When an agent's reporter does not answer, the Agents page says so after five seconds, in the Details panel and in place of
  the transcript. It used to say "Loading…" for up to 13 seconds, and "Nothing said yet." in the transcript.
- A picked tab, agent or run is filled instead of having a bar on one side, and the box of a failed command has a red border all around.
- `agentdir --while-tmux` also takes a session name that starts with `=`. It used to end at once, as if the session were gone.
- The release canary's result has two new fields, `gate_decisions` and `gate_stops`: how many tool calls the Portcullis gate
  answered in the run, and how many stops it had. See [docs/drain.md](docs/drain.md#one-shot-release-canary).
- The Details panel on the Agents page can have **Compact** and **Clear** buttons for an idle Claude Code agent. Off until the
  agent registers with `--page-commands compact,clear`. A word that is not submitted is deleted from the prompt again, also for
  messages that start a turn. See [docs/agent-directory.md](docs/agent-directory.md#compact-and-clear).
- The Agents page has a Details panel (the model and context in the header, or `d`): context, model, effort, permissions,
  time, cost, folder and branch, the files the session changed with the edits, its helpers and background commands, and its
  skills. An agent's notes show only with `agentdir tail --share-memory DIR`. `AGENTDIR_CONTEXT_WINDOWS` adds a percentage for
  Claude Code. Upgrade the directory before the clients. See [docs/agent-directory.md](docs/agent-directory.md#details).
- The text of a transcript no longer jumps when the "Latest" button comes or goes; a click at that moment could miss.
- The live line on the Agents page says "Compacting…" while a Claude Code agent sums up its context, and for how long. Off
  until the agent runs the `steer.py` hook on PreCompact and PostCompact too. See
  [docs/agent-directory.md](docs/agent-directory.md#mid-turn-steering-posttooluse).
- The Agents page can show what a Claude Code agent asks, in place of the message box: a command or an edit to allow, a
  question, or a plan. The people in `AGENTDIR_ANSWER_USERS` answer it there, by click, number key or in their own words, and a
  yes is for that one call only. With `--offer-rules` on an agent's hook the page also offers Claude Code's own "don't ask
  again" suggestions. Off until the agent has the new `ask.py` hook. Upgrade the directory before the clients. See
  [docs/agent-directory.md](docs/agent-directory.md#questions-and-permissions).
- The live line on the Agents page shows the agent's to-do list as a ring with a count, and the list itself on a click, for
  Claude Code, Codex and Hermes. Claude Code needs `CLAUDE_CODE_ENABLE_TODO_TOOLS=1` with its newer models.
- Messages on the Agents page show their formatting: headings, tables, nested lists, quotes, code with a copy button, names
  and channels, and ticket numbers as links (`TICKET_URL_TEMPLATE`). Pictures that came with a message show as pictures and
  open at full size; the agent's own client brings them. Upgrade the directory before the clients. See
  [docs/agent-directory.md](docs/agent-directory.md#pictures-in-messages).
- The message box on the Agents page completes `/` with the agent's skills and `@` with the files in its folder, and sends
  pictures: attach them or paste them, up to four per message. Pictures need an interrupt command on the agent's side.
  Upgrade the directory before the clients. See [docs/agent-directory.md](docs/agent-directory.md#skills-files-and-pictures).
- The Agents page has a live line above the message box, in the quick view too: what the agent is doing, for how long, and
  **Stop**, which now also works for Claude Code agents with an interrupt command. A turn that starts or ends shows within
  about a second instead of five. The live state in the header moved there. See
  [docs/agent-directory.md](docs/agent-directory.md#stop).
- The dashboard header and the browser tab show the ticket icon from `assets/icon/` instead of the old two-bar square. The icon is a tilted blue ticket on a dark tile.
- The Agents page can interrupt a busy Claude Code agent: **Interrupt** on a waiting message
  ends its turn and delivers the message right away. Off until the agent registers with `--interrupt-command`.
  Upgrade the directory before the clients. See [docs/agent-directory.md](docs/agent-directory.md#interrupt).
- A message sent from the Agents page just as the agent's turn ends is no longer dropped with "agent idle, no wake channel".
  It goes out through the pane server, or starts a new turn when the agent has an interrupt command. The same new turn picks
  up messages whose turn ended before another tool call. A message that really was not delivered has a **Retry** button.
- On the Agents page only messages sent from the page carry "you". A prompt typed in the agent's pane says "pane, typed",
  since a launcher types there too, and lines from the harness moved to **Everything**. An interrupt leaves one line,
  "Interrupted, 1:34 PM", and the call it stopped counts as interrupted, not failed.
- Chat messages held for an agent show on the Agents page as one message each again, with their own sender, time and channel.
  Since the channel server began to write them as JSON lines, all of them showed as one raw block under the newest sender.
- Messages sent from the Agents page, and their **Interrupt** button, are still there after a page reload in the same
  browser tab.
- On the Agents page a message that still waits stands on a light strip, with one line saying what it waits for and a real
  button at the end (below the text on a phone). Once it is read, the strip goes and a small "Read" stays.
- On the Agents page a short message is centered next to its colored bar. It used to sit at the top.
- The new `SESSION_ARCHIVE_DIR` names a folder where the broker saves each Codex and Hermes worker's session before it
  deletes the worker's private home. Off by default. See [docs/worker-runtime.md](docs/worker-runtime.md#saved-sessions).
- A secret in quotes, or at the start of a line, is now masked in held channel messages and in captured streams of JSON
  lines, as it already was in a single message. The escaped quote or line break hid it before.
- The code and inbox workers' prompts now tell them to save fewer facts to shared memory, and which ones to leave out.
- An agent whose DM to fleetctl has a request word such as `clear-request` in it, but also other text, is now told that
  nothing was done and what to send. Before, the DM was dropped with only a log line. See
  [docs/fleetctl.md](docs/fleetctl.md#request-words).
- A Claude Code worker with a prompt over 64 KB, such as a review of a big diff, no longer hangs until its time limit.
  When the CLI was slow to start, the broker stopped sending the prompt after one second and never closed the input.
- A review that is killed no longer posts a BLOCK. The MR and the ticket get "timed out, not reviewed", ops is told, and
  the review can be triggered again. A review follow-up without a session to resume gets the full prompt.
- Ops gets an alert again when a later turn of a running review is killed, not only when its first turn is.
- The new `WORKER_SILENT_START_S` (300) stops a Claude Code worker that shows no sign of life after its launch and starts
  it once more. See [docs/settings.md](docs/settings.md#batching-environment-settings).
- On the Fleet page the Quick view buttons line up at the right edge of the Agent column, and at the right edge of the row
  on a phone. A row with the button is as tall as one without it.
- Workers get the repo's rules again when root `AGENTS.md` or `CLAUDE.md` is a symlink, for example to `docs/AGENTS.md`.
  The copy in `.eph/repo-rules/` has the target's text, and the target is hidden from the checkout like the link itself.
  Only links to a tracked `.md` file in the same repo are followed. See
  [docs/prompts.md](docs/prompts.md#charter-free-worktrees).
- The broker starts faster with the worker sandbox on, and so does each launch: the search for secret-named files takes a
  fraction of the time, more so on a network disk, and the startup check of all rows reads each directory once. What is
  hidden stays the same. A new log line says how long the startup check took.
- The new `EPH_WRITE_RELAY_VISIBLE` names files, such as a write wrapper's own login file, that the write relay can read.
- fleetctl can watch an agent that something else starts: with `watch_only` in its registry row it is checked and paged as
  down, but never started, and needs no `launch_cmd`. Clears and heartbeats work as before. See
  [docs/fleetctl.md](docs/fleetctl.md#sessions-that-fleetctl-does-not-start).
- fleetctl logs one line for every clear or compact that worked, also for Hermes and Codex agents. Before, only Claude Code
  agents got one.
- General and mail workers start in the sandbox again: each run gets a private copy of its MCP config. The new
  `WORKER_MCP_SERVER_PATHS` names the files and folders a row's MCP server may use, and the broker logs at startup which
  row's files are missing or hidden. See [docs/security.md](docs/security.md#mcp-configs-and-the-files-a-server-needs).
- `GET /health` has a `worker_sandbox` field with the mode new worker launches use: `bwrap`, `off` or `invalid`.
- Smaller fixes for `LAUNCHER_BACKEND=fleet`: a start that the box first turned down with a 503 and later refuses reads as not
  started, and one whose first answer was lost, also in a broker crash, reads `unclear`. Several webhooks at once ask a
  hanging box once, and a silent box gets one alert, not one per ticket.
- More fixes for `LAUNCHER_BACKEND=fleet`: a start that may have reached the other box never ends without a comment, and
  none that the box said was `running` ends as "nothing ran" after a repeat. A box that is down is asked once in 30 seconds.
- fleetctl's pages and graphs stay true after a disk error, a reload or a removed agent. A state folder that works again is
  no longer paged. A new agent under the name of a removed one is paged about when it stays silent. An account whose usage
  file is no longer written gets one page that names its windows, not two. An agent state that empties during a reload is
  still sent as 0 to the metrics server. See [docs/fleetctl.md](docs/fleetctl.md#sending-heartbeats).
- The last gaps after a `fleetctl start` or `stop` that goes half wrong. A bot name whose lease was saved but then reported as
  failed is given back, or the start reads `unclear` and pages. `fleetctl stop` says how to free a bot name when the start
  died before it made its claim file, and no longer gets stuck on a clean-up command that a power cut left half written.
  `exists already` now says what to do about an agent that has ended, the advice for freeing a bot name by hand is complete,
  and a ticket comment shows up to 1000 characters of the reason. Gate providers: the wrapper `providers.prepare_session`
  takes `(spec, env, save)`, like the hook. See [docs/fleetctl.md](docs/fleetctl.md#starting-one).
- A `fleetctl start` or `stop` that goes half wrong now cleans up or says what is left. The gate's clean-up command is saved
  before the prepare command runs, so `fleetctl stop` can finish a start that was killed. A failed start that can't be
  undone reads `unclear` instead of `refused` and says what to do, and so does a `stop` that can't free the bot name.
  A prepare command that can't be killed after its time limit gets a clear error, and the log of refused API requests has
  the request id. Gate providers: `prepare_session` now takes a third argument, `save`. See
  [docs/fleetctl.md](docs/fleetctl.md#preparing-the-command-gate).
- fleetctl's heartbeats are safer to turn on. A reload no longer ends `python3 -m fleetctl serve` when the clear driver is
  on. Answers in backticks, with a colon or with the agent's name count, and so does an answer to a message that the bus
  reported as failed. A silent agent is paged about once until it answers, is stood down or has its heartbeats off, and a
  restart of fleetctl doesn't lose that page. A bus or a state folder that fails is paged, and again when more agents are
  affected, at most every 30 minutes. An agent that is being started gets no heartbeat until it is up. Heartbeats stay off
  by default. See [docs/fleetctl.md](docs/fleetctl.md#sending-heartbeats).
- Fixes for `LAUNCHER_BACKEND=fleet`: a start that the other box took always ends with a comment on its ticket, also when
  the box lost its record or reports `running` for 24 hours. A box that is down no longer delays every waiting ticket,
  what it sends is checked and escaped in the log, and startup warns about starts or a box that can't be followed.
- fleetctl can send plan usage, modes, agent counts, context sizes and the age of its last sweeps to a metrics server, for
  graphs. Off by default: `FLEETCTL_METRICS=carbon` and `FLEETCTL_METRICS_HOST` turn it on. See
  [docs/fleetctl.md](docs/fleetctl.md#sending-numbers-to-a-metrics-server).
- fleetctl can switch the fleet to a cheaper mode when plan usage nears its limit, and back after the reset. It only goes
  back from a mode it set itself, and sends one message per change. Off by default: `FLEETCTL_RATCHET=log` only logs what
  it would do, `on` does it. It needs `FLEETCTL_MODE_PATH` and `FLEETCTL_USAGE_FILES`. See
  [docs/fleetctl.md](docs/fleetctl.md#letting-usage-change-the-mode).
- The launcher row can start a ticket's interactive agent on another box, through the signed API of `fleetctl serve`. The
  broker follows the start, also after a restart, and comments on the ticket how it went. Off by default:
  `LAUNCHER_BACKEND=fleet` and `LAUNCHER_FLEET_HOST`. See
  [docs/configuration.md](docs/configuration.md#interactive-agents-on-another-box).
- fleetctl can send every agent a regular heartbeat, remind the ones that don't answer and page once about an agent that
  stays silent. Agents answer with the DMs `TASKS_COMPLETE RUN_ID` and `TASKS_DEFERRED RUN_ID`. Off by default:
  `FLEETCTL_HEARTBEAT` turns it on and only logs until `FLEETCTL_HEARTBEAT_LIVE` is on too. See
  [docs/fleetctl.md](docs/fleetctl.md#sending-heartbeats).
- `python3 -m fleetctl serve` can start, stop, clear and restart agents for signed requests from another box. Each request
  has an id from its caller and is acted on once, also after a restart of `serve`. Off by default: `FLEETCTL_API_ACTIONS`
  lists the allowed actions. See [docs/fleetctl.md](docs/fleetctl.md#actions-from-another-box).
- `fleetctl mode set MODE --by WHO` changes the fleet's mode in the mode file, runs a site command
  (`FLEETCTL_MODE_AFTER_CMD`, for example to commit the file) and tells the agents. `fleetctl mode show` prints it. Both need
  `FLEETCTL_MODE_PATH`. See [docs/fleetctl.md](docs/fleetctl.md#changing-the-mode).
- `fleetctl start --spec FILE` starts an agent for one job from a short description: it lends the agent a bot name, picks
  its model, writes its row and waits until it is ready, and undoes all of it when a step fails. `fleetctl stop NAME` ends
  it. Off by default: `FLEETCTL_LAUNCH_PATH` names the JSON file that says how each harness is started. See
  [docs/fleetctl.md](docs/fleetctl.md#starting-one).
- `fleetctl start` can let the command gate set itself up for an agent first. With `EXEC_GATE=exec` it runs
  `EXEC_GATE_PREPARE_COMMAND`, hands the agent the variables that `EXEC_GATE_PREPARE_ENV` lists, and runs
  `EXEC_GATE_CLEANUP_COMMAND` after a stop or a failed start. `FLEETCTL_REQUIRE_GATE` refuses a start without such a gate.
  All are off by default. See [docs/fleetctl.md](docs/fleetctl.md#preparing-the-command-gate).
- fleetctl can look after agents that were started for one job: each has a JSON file in the folder `FLEETCTL_SESSIONS_DIR`
  (unset: off). They can ask for a clear, a compact and their context size like any other agent, and are never restarted.
  With the new row key `bus_name` an agent can use a bot whose name is not its session's. See
  [docs/fleetctl.md](docs/fleetctl.md#temporary-agents).
- fleetctl can save a file with facts about an agent it pages about (state, pane, processes, context size), so that a
  restart does not wipe them. The page names the file. Arguments, environments and pane text are never in it. Off by
  default: `FLEETCTL_REPORT_DIR` names the folder. See [docs/fleetctl.md](docs/fleetctl.md#fact-sheets).
- An agent can ask fleetctl to compact its context: it DMs `compact-request` to the control-plane bot and keeps a summary
  of its work instead of losing all context. Off by default (`FLEETCTL_COMPACT`, which needs `FLEETCTL_CLEAR`). It shares
  the clear's cooldown. See [docs/fleetctl.md](docs/fleetctl.md#compacting-instead-of-clearing).
- fleetctl can restart an agent when the fleet's mode changes and the model table names another model for it: once per
  change, and only while the agent is idle. Off by default: it needs `FLEETCTL_RESPAWN_ON_MODE` and the new row key
  `respawn_on_mode`. `FLEETCTL_RESPAWN_ON_MODE_DRY_RUN` only logs. See
  [docs/fleetctl.md](docs/fleetctl.md#restarts-on-a-mode-change).
- An agent can ask fleetctl for a fresh process: it DMs `respawn-request` to the control-plane bot. Off by default
  (`FLEETCTL_RESPAWN`), at most once per agent in 30 minutes and three times per box in an hour. Hermes rows, and Codex
  rows under their own account without a `tmux_cmd`, need the new row key `restart_cmd`. See
  [docs/fleetctl.md](docs/fleetctl.md#restarts-on-request).
- The Fleet view can show agents that a control plane on another box looks after: state, flags, context size and the box
  name. It warns when two boxes both say an agent is alive. Off by default: `FLEET_CONTROL_PLANES` lists the boxes. See
  [docs/configuration.md](docs/configuration.md#agents-on-other-boxes).
- The fleetctl context watcher can retry a refused force-clear (`FLEETCTL_CONTEXT_RETRY_S`), clear an agent far above
  its ceiling or above it for long without the idle wait (`FLEETCTL_CONTEXT_URGENT_TOKENS`, `FLEETCTL_CONTEXT_CHURN_S`),
  repeat its nudge (`FLEETCTL_CONTEXT_RENUDGE_TOKENS`) and only log what it would do (`FLEETCTL_CONTEXT_DRY_RUN`). All
  are off by default. See [docs/fleetctl.md](docs/fleetctl.md#retries-and-agents-that-never-sit-still).
- An agent can ask fleetctl how full its context is: it DMs `context-check` to the control-plane bot and gets its size,
  floor and ceiling back, at most once every 30 seconds. This needs `FLEETCTL_CLEAR` and `FLEETCTL_CONTEXT`. See
  [docs/fleetctl.md](docs/fleetctl.md#request-words).
- fleetctl can check that an agent it started really came up. With `FLEETCTL_SUPERVISE_READY_S` the agent reads
  `starting` until it is ready and is paged once if it isn't in time. With `FLEETCTL_SUPERVISE_REAP_DEAD` a session
  whose panes are all dead is ended and started again. Both are off by default, and the second needs two more tmux
  commands in a `tmux_cmd` wrapper. See [docs/fleetctl.md](docs/fleetctl.md#agents-that-start-but-do-not-come-up).
- The RPM ships `eph-fleetctl.service` for `python3 -m fleetctl serve`. It is installed disabled, and an upgrade never
  restarts it. `serve` now reports to systemd by itself while the supervise loop is off. See
  [docs/fleetctl.md](docs/fleetctl.md#the-packaged-unit).
- `python3 -m fleetctl serve` can answer signed status requests from a broker on another box, at `GET /fleet/v1/status`.
  Off by default: `FLEETCTL_API_KEY_ENV` names the variable with the shared key. `serve` now also drops a client that
  sends nothing for 30 seconds. See [docs/security.md](docs/security.md#status-requests-from-another-box).
- A fleetctl registry row can list the fleet modes in which its agent must not run (`stand_down_modes`). In those modes
  the agent is not restarted, but a running session is not ended. Without the key or `FLEETCTL_MODE_PATH` nothing
  changes. See [docs/fleetctl.md](docs/fleetctl.md#standing-an-agent-down-by-mode).
- When a worker's run is over, the broker ends every process the worker started, including background commands in a
  session of their own, before it removes the worktree. When an earlier run's worktree folder can't be removed, the
  rejection now says so instead of blaming the fetch. See
  [docs/worker-runtime.md](docs/worker-runtime.md#processes-a-worker-leaves-behind).
- The broker no longer sends a `NO-FIRST-TURN` alert for a ticket that is waiting for a free turn slot or a repository
  lock. The five minutes to start count again from the end of the wait.
- fleetctl has a store that lends bot identities from a pool to temporary agents, never one identity to two agents. It
  is off by default and nothing uses it yet. See [docs/fleetctl.md](docs/fleetctl.md#identity-leases).
- fleetctl can wake an agent that Claude Code's "Auto mode is unavailable" banner left idle: it sends the agent one
  fixed message, at most every 30 minutes, and the Fleet view shows since when it stands still. Off by default:
  `FLEETCTL_SUPERVISE_AUTOMODE_S` sets the wait and it needs a bus. See
  [docs/fleetctl.md](docs/fleetctl.md#agents-stopped-by-auto-mode).
- fleetctl can read plan usage files and work out which mode the usage calls for (`fleetctl/usage.py`). Nothing uses
  the answer yet. See [docs/fleetctl.md](docs/fleetctl.md#plan-usage).
- The Fleet view reads fleetctl's own status file. With `SUPERVISOR_STATUS_PATH` set to the file at
  `FLEETCTL_SUPERVISE_STATUS_PATH`, it now flags agents that are being restarted, can't be started or don't answer a
  health probe, and shows Working or Idle. See [docs/fleetctl.md](docs/fleetctl.md#status-file).
- fleetctl can read the fleet's operating mode (`high`, `normal`, `lean`, `min` or `zero`) from a text file. The new
  `FLEETCTL_MODE_PATH` names the file and `FLEETCTL_MODE_KEYS` gives a harness its own line in it. It is off by default
  and nothing acts on the mode yet. See [docs/fleetctl.md](docs/fleetctl.md#the-fleet-mode).
- While live-write grants are on, sandboxed workers on Claude Code, Codex and hermes all have the same directories
  hidden: the grant files and the relay state of every harness. A granted hermes worker still sees the grant directory,
  because its wrapper reads the grant there. The docs now say that hiding the journal socket from workers also needs
  `EPH_WRITE_RELAY_HIDE`, and that docker sync works for sandboxed Claude Code workers too.
- You can hide the Docker socket, the user's systemd sockets and SSH keys from workers without breaking write wrappers.
  The new `EPH_WRITE_RELAY_HIDE`, `EPH_WRITE_RELAY_SECRET_ROOTS`, `EPH_WRITE_RELAY_SSH_CONFIG` and
  `EPH_WRITE_RELAY_SSH_FILES` replace the matching worker settings for the wrappers the broker runs; unset, nothing
  changes. **With the sandbox on, a granted Claude Code worker's wrapper calls now run in the broker's write relay**, as
  on Codex: in an empty directory and without standard input. With `WORKER_SANDBOX=off` they run as before. See
  [docs/security.md](docs/security.md#granted-writes-on-claude-code).
- The broker can push the mail workers' own repo after each run: one branch, fast-forward only, with one alert when it
  fails. Off by default: `INBOX_PUSH_ENABLED`. The workers themselves only commit; the triage worker's short-lived
  permission to run `git push` is gone again. The triage prompt changed, so `approved-prompts.json` carries its new
  hash. See [docs/repo-push-cred.md](docs/repo-push-cred.md#pushing-the-mail-workers-own-repo).
- The code worker's prompt says how to find a Python package without searching the whole disk.
- fleetctl has a model table: which model and effort each agent gets in each mode, from a JSON file
  (`FLEETCTL_MODELS_PATH`) or a site command (`FLEETCTL_MODELS_CMD`). Off by default, and nothing in the broker asks it
  yet. See [docs/fleetctl.md](docs/fleetctl.md#the-model-table).
- Every worker run on every route now has its own temp folder as `TMPDIR`, below `WORKTREES_ROOT` instead of `/tmp`.
  The broker removes it when the run ends, and removes leftovers of a killed broker at startup. The shared worker rules
  gained one line about it, so **every worker prompt needs a new signature** before its class starts again.
- A site can loosen four safety defaults. Without the settings nothing changes, only site config can set them, and
  startup logs a line for each one in use. `EPH_GATE_NONSECRET_PATHS` now also works on Claude Code: **if you already
  set it for hermes or Codex, Claude Code workers in those repos can read the declared files after the upgrade**
  ([docs/hermes.md](docs/hermes.md#on-claude-code)). `WORKER_COMMANDS_UNBLOCKED` takes commands such as `rm` off the
  deny list ([docs/configuration.md](docs/configuration.md#unblocking-a-command)). `WORKER_KEEP_REPO_INSTRUCTIONS=1`
  leaves `CLAUDE.md` and `AGENTS.md` in worker checkouts. `MR_REVIEW_FULL_PATHS_REPLACE=1` makes
  `MR_REVIEW_FULL_PATHS` the whole list of paths that force a full review.
- `sh tools/check.sh 1/2` and `sh tools/check.sh 2/2` each run one half of the test gate, so the halves can run side by
  side. Without an argument the script still runs everything.
- A push to a branch with an open merge request starts only the merge request pipeline. Tests that wait for a worker
  thread allow 30 seconds, so a busy CI runner no longer fails them.
- The fleetctl context watcher can check an idle agent's git tree as the agent's own account. The new registry row key
  `tree_cmd` names the command, usually a sudo wrapper around the new `python3 -m fleetctl.tree_check <folder>`, so the
  broker's account needs no read access to the agent's files. The wrapper picks the folder, which may differ from the
  row's `cwd`. Rows without the key work as before. An example wrapper is in
  [docs/fleetctl.md](docs/fleetctl.md#checking-a-tree-as-the-agents-own-account).
- The fleetctl context watcher can hold back a force-clear while an agent that looks idle still has something running: a
  current `.inflight` file, a pending `ScheduleWakeup` timer or a freshly written session file. Turn it on with
  `FLEETCTL_CONTEXT_INFLIGHT`; it is off by default. **Claude Code agents on their own account then need the new row key
  `inflight_cmd`**, or they are never force-cleared. See
  [docs/fleetctl.md](docs/fleetctl.md#holding-back-while-something-is-running).
- fleetctl's liveness checks and context reading for Claude Code, Codex and Hermes sit behind one driver class per
  harness in `fleetctl/drivers.py`. Nothing behaves differently. To add a harness, see
  [docs/fleetctl.md](docs/fleetctl.md#harness-drivers).
- fleetctl's clear and its busy check go through the same driver classes. Nothing behaves differently.
- New module `fleetctl/heartbeat.py` plans fleet heartbeats: who is due, who gets a reminder and who is escalated.
  Nothing calls it yet and it sends nothing. See [docs/fleetctl.md](docs/fleetctl.md#the-heartbeat-plan).
- A clean linked git worktree inside an agent's repo no longer makes the fleetctl context watcher call that repo dirty.
  Unsaved work in the worktree still holds back the force-clear, and so does any other nested repo. See
  [docs/fleetctl.md](docs/fleetctl.md#the-context-watcher).
- A fleetctl clear for a Hermes or Codex agent is no longer refused because one status reply was slow. The broker asks
  again until `FLEETCTL_IDLE_WAIT_S` is over, and still sends `/new` only after an idle answer. If the time runs out
  on a slow reply, the refusal says that the agent's gateway did not answer in time.
- A monitor can see whether fleetctl is sweeping. While a part of it runs, `GET /health` has a `fleetctl` block with the
  age of the last sweep, the number of agents per state and whether the registry could be read. It never changes the
  status code. The new `GET /fleetctl/status` adds one entry per agent. Neither contains an error text. See
  [docs/fleetctl.md](docs/fleetctl.md#health-and-status).
- The fleet control plane can run as its own process, so a broker restart leaves it alone: set `FLEETCTL_ROLE=separate`
  and run `python3 -m fleetctl serve`. The default, `embedded`, keeps it in the broker. In both roles it now takes a
  lock file in `FLEETCTL_STATE_DIR`, and a second control plane on the box refuses to start. See
  [docs/fleetctl.md](docs/fleetctl.md#its-own-process).
- The turn time limit test in `tests/test_config.py` no longer needs bubblewrap, so CI passes again.
- `sh tools/check.sh` passes on a fresh public checkout with no site config, and CI runs that whole gate on the public
  tree.
- `BROKER_PUSH_HOSTS` takes `host:port` for a GitLab on another port. Pushes stay HTTPS only, and a bare host still
  allows port 443 only.
- New setting `BIND_HOST` (default `127.0.0.1`). Any other address logs a warning at startup.
- `PORT` works with Compose, health check included.
- The [first merge request guide](docs/first-merge-request.md) sets up the checkout directory and the push credential
  before the clone. [SECURITY.md](SECURITY.md) says how to report a security hole privately.
- The worker sandbox closes three gaps. A worker can commit but no longer change the shared `.git/config`, hooks,
  attributes or worktree pointers. Its `~/.claude` settings, hooks, plugins, skills, agents and commands are read-only,
  while the login and sessions stay writable. Files on the secret-file list are hidden in the home directory, the base
  checkout and the new `WORKER_SANDBOX_SECRET_ROOTS`; list the directories with your bots' env files there. **Before
  you turn the sandbox on**, replace symlinks among those `~/.claude` entries with the real files, because a launch
  is refused otherwise, and run the canary in [docs/security.md](docs/security.md#turning-the-sandbox-on-the-canary).
  **If you use granted Codex writes**, the new masks reach them right after the upgrade, also with
  `WORKER_SANDBOX=off`: a write wrapper that reads its login from a secret-named file in a searched place finds it
  empty. Make one test write per wrapper.
- A worker whose working directory is below the worktree's root can commit inside the sandbox.
- A dashboard module gets a short list of environment variables instead of the broker's whole environment with its
  tokens. The Agents module needs no change. **If you run your own module**, name what else it reads in the new
  `BROKER_MODULE_<NAME>_ENV`. See [docs/modules.md](docs/modules.md#module-server-contract).
- A ticket that was closed or unassigned while its event waited in a drain no longer gets an agent. The launcher route
  started one without looking at the ticket's state, and the worker routes did not notice a lost assignment. If the
  ticket cannot be read, the event is now kept and tried again: before, the launcher started an agent anyway and the
  worker routes lost the event. After 24 hours it is dropped with a warning. A ticket that moved to another route
  while it waited starts there, once. An event kept for an unreadable ticket is dropped when a newer one for that ticket
  is dispatched. A ticket with a hold label never starts, and `/rerun` now refuses it with a 409.
  See [docs/drain.md](docs/drain.md#the-ticket-is-read-again-before-work-starts).
- The fleetctl context watcher force-clears an idle agent whose folder belongs to another account; git used to refuse
  that folder and the agent was never cleared. It runs no program the agent's repo config names. When the tree holds
  back a force-clear, the log says why, once until the reason changes. New setting `FLEETCTL_CONTEXT_IGNORE_FILES`
  (default empty): files, such as a status file, whose changed content is not unsaved work. See
  [docs/fleetctl.md](docs/fleetctl.md#the-context-watcher).
- A label trigger such as `CODE_ROW_LABEL` matches a whole label or assignee name, in any letter case. Before, part of
  a name was enough, so a ticket labelled `team-wiki` started the `wiki` worker. **If you relied on a partial match,
  use the full name.** A `config/routes.json` row may now use a name that only contains a built-in trigger.
- CI runs the browser tests of the Agents page and the panes, and fails when one skips. `tools/check-skips.py` now
  counts a missing Playwright or Chromium as a needed tool.
- The message box on a run page keeps one draft per run. Before, text typed for one run was still in the box when you
  opened another, and could go to the wrong one. Enter does nothing while a message is being sent, so it no longer goes
  out twice, and text you change during the send stays in the box.
- The Agents page also stays open when a status check gets a 401, a 429 or an empty answer from a proxy. Only a 403 or
  a 404 closes it.
- The Codex gate reads `apply_patch` file headers the way Codex does, so an indented header can no longer name a
  protected file unseen. A line that only resembles a header refuses the patch. For a patch with several files, each
  question to the exec gate now lists all of them.
- The size check for merge request reviews ends a line at a newline only. A form feed in a changed line could hide the
  rest of a file from the count and get a large diff a lighter review.
- A fleetctl clear no longer hits an agent that works under a long task list, or a prompt someone is typing in. The
  spinner is found above a task list of any length, and unsent text that is still changing is waited on. If the typing
  goes on past `FLEETCTL_IDLE_WAIT_S`, the clear is refused and paged. See [docs/fleetctl.md](docs/fleetctl.md#states).
- `agentdir --while-tmux dev` without a fleetctl registry stops when the session `dev` ends. Before, a session named
  `dev-2` kept it running.
- One failed step no longer stops the broker. A launcher that does not start and a mention whose assignment fails are
  told to the ticket and ops, and other tickets keep running. An event that gets stuck for another reason alerts ops,
  and `POST /reconcile` with its `intake_id` retries or abandons it without a restart. `POST /event` answers 400 to a
  field of the wrong type. A slow tracker no longer holds up `/health` and new events while a ticket is read, and the alert
  for a review that could not be repeated is retried with a growing delay instead of every second. See
  [docs/drain.md](docs/drain.md#settling-a-stuck-intake-post-reconcile-with-intake_id).
- A finished result is no longer lost when the tracker or GitLab is down. The summary stays in the journal until its
  ticket comment posts, with retries and one ops alert. Opening a merge request is retried on a 5xx or a timeout; if it
  still fails, the ticket and ops get the branch name. See
  [docs/operations.md](docs/operations.md#when-the-tracker-or-gitlab-is-down).
- The events log is readable by the broker's user only and rotates at `EVENTS_LOG_MAX_BYTES` (50 MiB, one old file
  kept). If another account reads `events.jsonl`, it no longer can.
- The dashboard keeps the Agents page, an open pane and the message being typed when a check of the module's status
  gets no answer. Before, one lost request rebuilt the page and the typed text was gone. The same happened up to
  5 seconds after a page load when the permission check finished late.
- In a pane on a phone, text that may not have arrived goes back into the text box, with a line above the pane that
  says so. Before, the text was gone. Ctrl plus a letter no longer deletes the word you were typing, and never sends a
  key when you delete a letter.
- Typing into a pane goes on across the hourly reconnect. Before, a key typed in that moment could be lost and the pane
  stopped typing. A held arrow key no longer lags behind on a slow connection.
- A very long paste into a pane can no longer leave the agent waiting for the end of the paste.
- A Hermes view that sends its answer a byte at a time is cut off at the time limit. Before, it could hold a thread of
  the viewer for as long as it liked.
- An idle agent that never confirms its wake messages no longer ends up with a full queue. Before, 32 of them
  made the Agents page refuse every further message to that agent. They now free their place after an hour.
- An old "Could not send" line under the message box goes away once you change the text.
- An agent's beat or transcript process no longer ends when a proxy in front of the directory answers with an empty or
  HTML page while the directory is away. It tries again, as it does after a 502.
- On the Agents page a queued message that fails is no longer sent again every few seconds. It stays as "Not sent",
  with **Send again** and **Remove**, and the ones after it wait.
- On the Agents page what you typed and queued for an agent survives a reload or a look at another agent, in the same
  browser tab. Queued messages come back as "Not sent" and wait for **Send again**.
- A message to an idle agent whose transport times out shows "May have been sent" and is not sent a second time as a DM.
  Each send now has 4 seconds, not 5, so the page gets its answer within 10 even when the fallback DM hangs too.
- When an agent goes idle before its hook took a message, the directory takes the message back and wakes the agent with
  it, once. This needs a wake or DM channel for the agent, and the updated client on the agent's side.
- A message to a running worker is no longer lost when its hook is killed just before it prints. The hook now prints,
  logs and only then removes the message, so a crash can repeat one but not drop it.
- A line in a held chat message that looks like a batch header no longer shows as a message from somebody else, unless
  it is exactly the next announced one.
- On the Agents page Escape no longer throws away what you typed or queued, leaving during an interrupt still sends the
  message, long text you opened stays open, menus and the agent list keep the keyboard's place, numbered lists keep
  their numbers, and an agent that is no longer registered says so.
- Dropdowns, number fields and the run search on the dashboard follow the theme, open lists included where the browser
  allows it. On phones they are 44px tall and no longer make iPhones zoom in, and the section tabs are easier to hit.
- On phones a picked run no longer shows a stray bar over its number, the message box lines up with Send, and the
  Details arrow is back on the screen. Screen readers get a page heading, and Fleet rows open from a real button.
- CI now runs the tmux, Node and module host tests it used to skip. New `tools/check-skips.py` runs the
  test gate and fails when one of them skips. `tools/check.sh` also runs `tests/test_modhost.py` where pytest is
  installed. The bubblewrap tests still skip in CI, whose runner refuses user namespaces. The job lists them at the
  end (`--allow`), and they need a run on a host that allows namespaces.
- The **Quick view** button is back on Fleet rows. A change to the row's markup had dropped it.
- A Portcullis 0.3 server can judge parts of the code worker's deny floor, off by default. `CODE_FLOOR_JUDGED` names
  the commands the server answers for alone, `CODE_FLOOR_RUN_ONLY` the ones that stay forbidden but may appear in a
  text or a file name. Turns that don't ask a 0.3 server keep the whole floor. See
  [docs/configuration.md](docs/configuration.md#letting-03-judge-part-of-the-floor).
- The fleetctl stall check can watch an agent's inbox as the agent's own account. The new registry row key `inbox_cmd`
  names the command to run as the listener, for example `sudo -n -u agent-helper /usr/local/libexec/inbox-listener`.
  Such a row needs no `bot_env`, and the broker's account needs no read access to the agent's bot file. Rows with only
  `bot_env` work as before. An example wrapper is in [docs/fleetctl.md](docs/fleetctl.md#watching-an-inbox-as-the-agents-own-account).
- The docker sync relay no longer masks regular files that git tracks, such as a versioned `config.env`. The mask
  made a clean checkout look modified, so the sync was refused. Untracked and ignored secret files stay masked.
- A merge request review ignores the model and harness labels (`model:`, `hermes`, `codex`) on its source ticket and
  runs on the review row's own harness. Before, some of them stopped the review without a word. A review that is still
  refused before it starts gets one comment on the ticket saying nobody reviewed the merge request, and why.
- Broken sync clones stay in place while a linked worktree still exists or their worktree metadata cannot
  be checked safely. Stale worktree entries still allow replacement. Changes to `sync_clone.py`, `sandbox.py`
  and `write_grant.py` now receive full review as engine code.
- New example `config/cd-tier.example.json` for your own review-tier paths. The public tree ships it instead of one
  site's `config/cd-tier.json`; the built-in lists in `cd.py` still apply without that file.
- One site's rows and launcher wording are out of the defaults. **If you use the external launcher, set
  these before you upgrade**, in the config your broker actually reads:
  - `LAUNCHER_PROMPT_FILE` names a file with the launcher's kickoff text. Unset: a short neutral text.
  - `LAUNCHER_LEASE_PATTERN` is a regex for the names your launcher leases. Unset: they count as people and tickets are
    not assigned to them. Before, one naming scheme was built in.
  - `wiki` is no longer always treated as a bot. If you have an agent with that name, add it to `agent_basenames` in
    `config/provenance.json`.
- A worker refuses to start when a script in `hooks/` that its tool checks run is missing. A bare `sync`
  call on the Codex relay is refused, naming the setting, when the `docker-sync` bundle and checkout are set but
  `EPH_WRITE_DOCKER_SYNC_WRAPPER` is not. `WORKER_READ_WRAPPER` no longer accepts command runners such as `npm`.
- Messages say "the operator" and "the deployer" instead of one site's agent names.
- `routing.py` no longer has rows whose prompts don't ship (infrastructure, docs wiki, mail). Add your own in
  `config/routes.json`; see [docs/routes.md](docs/routes.md).
- A fresh install no longer assumes one site's tools. **If you relied on the old defaults, set these
  before you upgrade**, in the `site.conf` your broker actually reads (an RPM install reads
  `/etc/eph-broker/site.conf`, which upgrades do not change):
  - `NOTIFY_BACKEND` defaults to `log`. Set `zbus` to keep sending through that CLI.
  - `WORKER_READ_WRAPPER` names the read-only script code, general and mail workers may run. Before, `mcp-ro.sh` was
    built in. Unset: no grant and no "memory broken" alert.
  - `EPH_WRITE_BUNDLES` defaults to none, and `EPH_WRITE_DOCKER_SYNC_WRAPPER` names the wrapper that may sync a live
    checkout on Codex (before: `docker-rw.sh`).
  - `MODEL_LABEL_ALIASES` replaces the built-in `local` label. Bare model labels now come from your own backend
    registry; `MODEL_BARE_LABELS` limits them to a list. See [docs/settings.md](docs/settings.md).
- Extra test commands for a repo are now a setting. `EPH_GATE_TEST_COMMANDS` lists the scripts, arguments
  and environment values that code workers with the `repo-test` runner may use on hermes and Codex. Before, one
  site's scripts were built into the gate. The default is none, so **a site that relied on the built-in
  `PORTCULLIS_PYTHON` or parser suites has to list them**. See
  [docs/hermes.md](docs/hermes.md#extra-test-commands-per-repo-hermes-and-codex).
- The shipped worker prompts no longer carry one site's house rules. `scopes/fleet-rules` is now a short
  generic set and `capabilities/fleet-dm` is an empty slot. **If you rely on the old text, put it in `modules/site/`
  under the same path before you re-render.** See [docs/prompts.md](docs/prompts.md#site-overrides).
- Setting `EPH_WRITE_DOCKER_SYNC_REPO` no longer stops granted workers on that repo. They are cut from a
  separate clone under the new `EPH_WRITE_DOCKER_SYNC_CLONE_ROOT` (default `~/.cache/ew/s`), so nothing they can write
  is shared with the live checkout. A missing or non-git live checkout now refuses only the sync. See
  [docs/security.md](docs/security.md#separate-clone-for-granted-workers).
- The Agents tab shows model and context size for every Claude Code and Codex agent with a live transcript, on any
  host. Before, only agents this host's fleet file measured had them. Codex agents need the new
  `agentdir tail` too; update the viewer first.
- The Agents tab and the Fleet tab show the live status of an agent that runs on another host. Before, they
  said "Stood down" when this host's fleet file had the agent stood down. The Fleet tab needs the new viewer too.
- fleetctl supports agents on a Hermes gateway: a registry row with `harness: "hermes"` is checked through
  its health URL, started with its `launch_cmd` when the connection is refused, cleared with `/new` over its command
  socket, and its context is read from the gateway's state file. No tmux call is made for it. Such a row now needs
  `hermes_health_url` and `hermes_socket`: **a registry that already has a `hermes` row without them is refused**, on
  every host that reads it. See [docs/fleetctl.md](docs/fleetctl.md#hermes).
- Any harness can show a live transcript in the Agents tab: register `--kind generic --caps tail` and
  write the small JSON line format in
  [docs/agent-directory.md](docs/agent-directory.md#any-other-harness). Claude Code and Codex work as before.
  Codex transcripts now show what current Codex versions record: commands run in code mode, edits with their diffs,
  plans, web searches and failures. Before, those were empty cards.
  `agentdir tail --transcript-dir ~/.codex/sessions` finds the current Codex session by itself, and `--cwd DIR` tells
  agents apart that share one Codex home.
  Tool output that is itself JSON no longer shows as empty, for every kind of agent.
  `agentdir tail` also fetches messages sent from the Agents tab when the agent registered `--steer-dir`, so it needs
  no second `beat` process.
- New server `python3 -m viewer.panes`: an agent's live terminal over HTTP, for typing into it from the
  browser. Nothing starts it by default. With `AGENTDIR_PANE_HOSTS` set, the Agents tab gets a Transcript | Pane switch
  for the agents it covers, and with `"messages": true` messages to an idle agent go through that server. Read who can
  get in before you run it: [docs/agent-directory.md](docs/agent-directory.md#live-panes).
  After lost keys the key buttons also wait for a click in the pane, a quick return to the pane keeps the key order,
  and the warning about the last keys shows in the agent list too.
  `"pane": false` in an `AGENTDIR_PANE_HOSTS` entry offers messages without the switch.
  A browser tab left in the background for a minute closes its pane, so forgotten tabs do not use up `max_panes`. A page
  left open during a viewer upgrade loads the new pane code. An `AGENTDIR_PANE_HOSTS` url with `.` or `..` in it is refused.
- Messages from the Agents tab no longer wait for ever: one the agent has not taken within an hour shows
  "Not delivered: expired" and is withdrawn. `AGENTDIR_MESSAGE_MAX_AGE_S` sets the time, `0` turns it off. Update the
  viewer before the clients. A message with a broken character no longer hangs on "Sent, awaiting consumption".
- `agentdir tail` keeps going when one session file is unreadable or its message inbox is broken, still
  fetches messages while transcript pushes fail, and writes its state file once per call instead of up to four times.
  `--pull-every` sets how often it looks for messages. For Codex it ignores `codex exec` runs started by the agent;
  if your agent itself runs through `codex exec`, pass `--skip-sources ""`.
- `agentdir tail` retries when the viewer answers 408, 429 or 5xx, for example during a broker restart.
  Before, it exited with status 2.
- `agentdir register` without `--steer-dir` turns messages off: undelivered ones are withdrawn. Before, the
  old directory stayed in use. **If you register again by hand or from a script, pass `--steer-dir` every time.**
- The repo catalog can cover several GitLab groups: `REPO_CATALOG_NS` takes a comma list, main group
  first. A bare repo name means the first group that has it, a full path always means that exact repo, and the deny,
  control-plane and push credential rules apply to every group. One value works as before. See
  [docs/configuration.md](docs/configuration.md#repo-catalog-groups).
- Workers can ask a Portcullis 0.3 server, off by default. `CODE_PORTCULLIS_ADDRESS` turns it on for code
  and infra workers on Claude Code and Codex, and the new exec gate `EXEC_GATE=portcullis03` for general workers on
  hermes and Codex. Each worker gets its own name, such as `eph-code-<ticket id>`. A bad 0.3 setting refuses the spawn.
  With the settings unset nothing changes. See [docs/configuration.md](docs/configuration.md#portcullis-03).
  A stopped server, a crashed hook or a hook timeout blocks the call on Claude Code too.
- fleetctl supervise can page about an agent that is alive and idle but no longer reacts to its messages, and restart
  it once. Off by default: `FLEETCTL_SUPERVISE_STALL_S` sets how long a direct message may wait, and
  `FLEETCTL_SUPERVISE_STALL_RESTART` allows the restart. It needs a bus and a `bot_env` in the agent's registry row,
  and runs a second listener on that agent's bot, so test it on one agent first. See
  [docs/fleetctl.md](docs/fleetctl.md#stalled-sessions).
- An idle `agentdir tail` sends one empty batch every third of its `--ttl` instead of two a second, so
  many quiet agents no longer fill the proxy's access log. New lines are still sent within half a second.
- `agentdir tail --transcript-dir DIR` follows the newest session file in a directory, so a service can
  show a running agent in the Agents tab without a change to its launcher or hooks. See
  [docs/agent-directory.md](docs/agent-directory.md#transcript-tail-claude-code-codex-and-other-harnesses).
- The fleetctl context watcher logs an agent it cannot read: one warning after 30 minutes unreadable
  with its session alive, and one line when it reads again. Name and duration only, no page. New setting
  `FLEETCTL_CONTEXT_UNTRACKED_S` (default `0`, no change): an untracked file blocks a force-clear only if it changed
  within that many seconds, so old untracked files no longer keep an idle agent from being cleared. Changes to
  tracked files always block. See [docs/fleetctl.md](docs/fleetctl.md#the-context-watcher).
- fleetctl supervise pages once when an agent sits on a dialog or permission prompt:
  `PROMPT stuck: <agent> (<minutes> min)`, never any pane text. On by default with the supervise loop, after 180
  seconds; `FLEETCTL_SUPERVISE_DIALOG_PAGE_S` changes that and `0` turns it off. Claude Code rows with `run_as` now
  get `pane_state` too, so the dashboard shows their state. Panes are read on their own threads, so a slow one
  no longer holds up the sweep, and without a status file when the page is on. See
  [docs/fleetctl.md](docs/fleetctl.md#stuck-dialogs).
- fleetctl reads an empty Claude Code prompt as empty again, so idle agents can be cleared. Plain
  spaces at the end of a prompt line are padding, and prompt text that is dim from end to end is Claude Code's
  suggestion, not typed text. A command that is partly dim after typing is never submitted. The pane classifier now
  captures with attributes: **a `tmux_cmd` wrapper that checks its arguments must allow `capture-pane -p -e -J`**, or
  every clear for that agent is refused. The context watcher's capture is unchanged. A custom session runtime must
  implement `capture_styled`. See [docs/fleetctl.md](docs/fleetctl.md#the-wrapper-contract).
- fleetctl reads the current Claude Code screen again: the prompt marker may be followed by a
  non-breaking space, and `esc to interrupt` in the footer below the prompt means busy. A background task in the
  footer (`1 shell`) also counts as busy, so that agent is not cleared until the task ends. An agent whose
  `clear-request` is refused now gets a DM with the reason.
- Agent view: the copy-to-attach chip copies `fleetctl attach <agent>` instead of a bare
  `tmux attach`. An agent on a harness dialog or with unsent prompt text shows **Needs you at the pane**
  instead of Working, in the Fleet table and the Agents tab list and header, from the supervisor status
  (`pane_state`, or the older `prompt_dialog`). The fleetctl supervise sweep now writes `pane_state` from one
  pane-classifier read per sweep, with no new polling. The old "stuck on a dialog" Fleet flag becomes this
  state and is now a warning, not an error. When a message cannot wake an idle agent, the directory sends it
  once as a DM to the agent's bot, in the same untrusted frame as a wake under a `From ... via broker view:`
  line, and shows **Sent as DM** (new `AGENTDIR_DM_CHANNELS` and `AGENTDIR_DM_PREFIX`, see
  [docs/agent-directory.md](docs/agent-directory.md#dm-fallback)).
- Chat wake no longer answers "no longer in use" for an agent that moved and whose live row is only in the
  fleetctl registry. It also reads `ZULIP_LIVE_REGISTRY_PATH` (default `FLEETCTL_REGISTRY_PATH`) and skips any
  bot with a row there that is not stood down.
- fleetctl supervise starts a `run_as` launcher from `/` instead of the row's `cwd`, so a directory private to
  the agent no longer makes the launch fail. A launcher that relied on inheriting the directory must now set it
  itself.
- fleetctl `run_as` rows may use `harness: claude-code` as well as `codex`. The row also needs `tmux_cmd` and
  `tmux_socket`; it is launched through the same sudo argv and checked with `has-session` on its own server, and
  an answer that does not clearly say the session is absent never launches it. See
  [docs/fleetctl.md](docs/fleetctl.md#claude-code-under-a-separate-account).
- fleetctl registry rows can name their own tmux server (`tmux_socket`) and a command run in place of `tmux`
  (`tmux_cmd`, a narrow sudo wrapper into the agent's account), so agents under separate accounts each keep
  their own server. Resurrect, the pane classifier, `/clear`, the boot nudge and the context watcher all reach
  each row on its own server only, and each server is probed and escalated on its own. Rows without the fields
  use the configured server as before. The wrapper contract is in
  [docs/fleetctl.md](docs/fleetctl.md#agents-on-their-own-tmux-server).
- New setting `EPH_WRITE_GRANT_CODEX_ENABLED` (off by default): a ticket with a live-write grant can run on a
  Codex row. The broker runs the write wrapper outside Codex's sandbox, after checking the grant, so it audits
  and fails closed as it does for Claude Code. The sandbox follows the grant: granted Codex runs and their
  wrappers require bubblewrap even with `WORKER_SANDBOX=off`, including the masks and a writable git directory
  snapshotted before the worker runs. Missing bubblewrap refuses the launch. Other launches are unchanged.
  With `WORKER_SANDBOX=off`, ungranted workers run as the same user without this boundary, so the masks do not
  cover them. This is already true for granted Claude Code workers today. See
  [docs/security.md](docs/security.md#granted-writes-on-codex).
- Codex code workers can run git again with the code Portcullis hook on. The hook inherited the broker's own git
  history settings, which Portcullis does not recognise, so it asked about every git command. The broker now leaves
  exactly those settings out of the hook's environment. Tool shells keep them, and any other git setting is still
  passed on to Portcullis.
- Hermes workers can run inline scripts such as `python3 -c` again. On a gated turn the private config now sets
  `approvals.mode: off`, so eph-gate alone judges each tool call. Before, hermes's own dangerous-command check
  refused some calls that nobody was there to approve. Ungated turns are unchanged, and hermes's hard blocks stay.
- The code worker prompt no longer suggests `git stash` for the base check. All worker checkouts of a repo share one
  stash list, so a worker could drop another worker's saved edits. The check now runs in a clone in the worker's own
  scratch folder, with the path written out because the gate refuses `$TMPDIR` there; if the harness or the gate
  refuses the clone, the failure is reported as unclassified. The `portcullis/triage` prompt now finds decision rows
  by `ts` or `subject_sha`, because the log holds no PC ids. Both prompts changed, so `approved-prompts.json` carries
  their new hashes.
- A config route that matches on a label alone now starts when a trusted agent (an account in `handoff_doers`)
  creates or updates a ticket carrying that label. Before, the echo guard dropped those events and only a person or
  `/rerun` could start it. Assignee handoffs are unchanged, and a ticket that completed a run is still not
  restarted by agents. See [docs/routes.md](docs/routes.md#starting-a-row-from-an-agent).
- New endpoint `POST /message` with `{"subject_key", "text"}` sends a message to a worker that is already running,
  using the same `X-Broker-Rerun-Token` as `/rerun`. Checks, delivery and untrusted framing are the dashboard
  **Message** action's. Each queued message logs one `OPS-MESSAGE` line with the text's length, never the text. See
  [docs/operations.md](docs/operations.md#messaging-a-running-worker-message).
- New setting `EXTRA_SECRET_FILE_GLOBS`: a JSON list of root-anchored globs (`["//**/example-signing.key"]`)
  added to the built-in list of secret files workers may not read, on Claude Code, hermes and Codex. It only adds
  and is empty by default. A bad value refuses startup, and a change needs a restart. See
  [docs/settings.md](docs/settings.md#process-and-files).
- An MR review that waited in the queue, for example through a drain, is no longer skipped when someone pushed to
  the MR meanwhile. At launch the broker asks GitLab for the MR's state and head, then cuts, reviews and records
  the verdict on that commit. A closed or merged MR is skipped with a log line only. If GitLab can't be asked,
  the queued head is used as before. A re-review after a BLOCK also takes the current head when the MR has
  moved, and its brief names the commit the earlier findings were written against.
- A turn-cap WIP save no longer drops new files the worker never `git add`ed. Besides tracked edits it now
  commits every new file git does not ignore, except root charters and `.eph/`. Files matched by
  `WORKER_SALVAGE_EXCLUDE_GLOBS`, nested repositories and files over `WIP_UNTRACKED_MAX_BYTES` (default 1 MiB)
  are left out and listed by path in the WIP commit message, the ticket comment and the ops alert.
  `WIP_INCLUDE_UNTRACKED=0` restores the old tracked-only staging.
- The infra stack-proposer prompt (`infra/stack-proposer`) now has the same read-only live diagnosis over
  `mcp-ro.sh` as `infra/general` (every read bridge that row lists, now plus gitlab, and n8n, playwright or
  LibreNMS when the wrapper has a bridge for them), so stack workers read logs instead of stopping.
  Hindsight stays recall-only there. Both infra prompts can now deploy an already-merged compose change when the
  runtime brief's write grant covers `docker-rw.sh`: `docker-rw.sh sync` first, then `apply`, `restart` or
  `unit-restart`, one call per command, reporting each return code and the old and new checkout SHA. Without a
  grant the old rule holds and nothing deploys; merging, pushing and deploy gates stay off limits either way.
  Both infra prompts changed, so `approved-prompts.json` carries their new hashes.
- A ticket's bare `repo:` or `base:` line now reads only its first word and ignores trailing prose, so
  `repo: /srv/app (the live stack)` targets `/srv/app` instead of being rejected. When that word still does
  not resolve (a repo outside the allowlist or catalog, an invalid or missing branch), the broker posts one
  ticket comment quoting the line it read, the word it used and why it failed, instead of an ops-only reject.
  An absolute path is taken literally (`/srv/app.` stays `/srv/app.`). With the inference ladder on, a declared
  `repo:` word that resolves to nothing parks with that comment rather than falling through to inference; only
  an empty `repo:` line counts as nothing declared. The infra row's refusal comment quotes the line too.
  Exact-form lines behave as before.
- Three false denies in the code floor hook (`hooks/code_floor_guard.py`) are fixed. `git merge-base` (any
  arguments) is no longer caught by the merge floor; the merge `-F`/`--file` closers and every other
  `git merge-<x>` still deny. The floor hook now keeps env-file contents out of `git diff` and `git log -p`
  directly: name/stat forms, an explicit non-env file list after `--`, the three env excludes
  (`':(exclude).env' ':(exclude)*.env' ':(exclude)*-env'`) and a plain index/HEAD diff in a repo that tracks no
  env file pass, and the deny message names those forms. An unscoped content diff over a revision range
  (`git diff origin/main`) is denied. On the infra generalist row the exact command `ssh -V` passes (any ssh
  with a host stays floored), and the ansible-syntax runner accepts literal `-e key=value` /
  `--extra-vars key=value` pairs on a gated turn (no `@file`, JSON or shell syntax; `--vault-*`, `-v` and every
  other option stay denied).
- The infra generalist row (`infra/general`) now floors the rest of the remote-exec class next to `ssh`: `scp`,
  `sftp`, `rsync`, `sshfs`, the ssh wrappers, git's `--upload-pack`/`--receive-pack`/`--exec`/`-u` and the
  `GIT_SSH*`, `GIT_PROXY_COMMAND` and `GIT_CONFIG*` variables. The network probes stay read-only: nmap's Lua
  options (`--script`, `-sC`, `-A`, `--resume`) are floored in the grant and both floor hooks, and
  `hooks/code_floor_guard.py` now also matches bundled short options (`-sVC` as `-s -V -C`). curl is held to an
  allowlist in the floor hook instead of a deny-list, because curl accepts abbreviated long options (`--upl`,
  `--data-b`): every curl call must be `curl -q <allowed options> <http(s) URL>`, with `-q` (or `--disable`)
  first so curl never reads a `~/.curlrc`. Any other option, abbreviation or shape is denied, and so is a curl
  call with anything the shell would change before curl runs (`$`, backticks, redirections, globs, braces,
  escapes), so quote headers and `-w` formats in single or double quotes. A command line that mentions curl
  must be exactly one simple curl call: no group, subshell, pipe, `;`/`&&` list or redirection around it, and
  a line that only mentions curl as data (`grep -rn curl docs`, a commit message) is denied too. The allowed options
  are a per-row setting, `INFRA_GENERAL_CURL_PROBE_OPTIONS` (default `-s -S -f -I -L -m --connect-timeout -H -o
  -w -k -v --resolve`; `-o` takes only `/dev/null`). The probe set (`curl -q` GET, `openssl s_client`,
  `ssh-keyscan`, a plain nmap scan) still works; `nmap --script ssh2-enum-algos` and a curl probe without `-q`
  no longer do. See [docs/settings.md](docs/settings.md).

- New read-only worker class `portcullis/triage`: it investigates Portcullis gate denials and false asks named on
  a ticket, finds the config line behind each verdict, and reports a fix per class for the gate owner to decide.
  It runs from a site `routes.json` read row once the operator signs its prompt. It is a deployment lane, so the
  public export leaves it out.

- Every worker prompt now has a `scopes/fleet-names` section for a site glossary. The generic module is empty
  and `tools/render-prompts.py` leaves out a module that renders to nothing, so a site defines its fleet names
  in `modules/site/scopes/fleet-names.md` and a tree without one renders no glossary. The quick review prompt now
  says what the standard and full tiers and the sensitive-path list are. See
  [docs/prompts.md](docs/prompts.md#site-overrides).

- The public source export passes its own test suite again. Tests that need a lane or overlay the export leaves
  out now skip there, and tests of generic behaviour no longer borrow a lane's routing row or site modules.
  `tools/check.sh` now exports `HEAD` and runs `tests/test_broker.py` in that tree, so a test that breaks the
  export fails the gate.

- The infra prompts now name every granted write wrapper, not only `mcp-rw.sh`. A site gives each extra wrapper in
  `EPH_WRITE_WRAPPERS` a usage line and its bundles in the new `EPH_WRITE_WRAPPER_USAGE` setting, and
  `tools/render-prompts.py` lists them in the live-write section and the shell constraint lines. A wrapper none of
  whose bundles are granted is not offered, and a granted wrapper without a usage line stops the render. The
  default config renders the infra prompts unchanged, so no re-sign is needed until a site adds a wrapper. See
  [docs/configuration.md](docs/configuration.md#naming-extra-wrappers-in-the-infra-prompts).

- The infra generalist row (`infra/general`) can now measure the network for read-only diagnosis: `openssl
  s_client`, `ssh-keyscan`, `nmap` and `curl` are allowed. The probes are granted only when an armed Portcullis
  judges each call; otherwise the row keeps its restricted grant. `ssh` stays denied for this row in both the
  grant and the floor hooks, even with the probes disabled, without catching `ssh-keyscan`. The list is a
  per-row knob, `INFRA_GENERAL_NETWORK_PROBES` (see [docs/settings.md](docs/settings.md)); other rows are
  unchanged.

- The settings file is now `config/site.conf` (example: `config/site.example.conf`). It holds no secrets, and the
  old `.env` name made agent tooling treat it as one. The old `config/site.env` is still read when `site.conf` is
  absent, so existing installs need no migration; if both exist, `site.conf` wins and startup warns.

- Non-Gmail mail sources: signed `source: "mail"` events now carry an optional `message_id` (the ID a
  configured `mail_tool read <id>` takes), and `snippet` is optional. The worker reads a supplied
  `message_id` directly instead of listing, so a read-only mail command works. New step-by-step guide and
  event contract in [docs/configuration.md](docs/configuration.md#non-gmail-mail-sources).

- Agents tab: one transcript renderer for every agent kind. Claude Code and Codex sessions now use
  the same rows as `hermes` sessions, and messages that arrived over a chat channel show their
  sender, kind, channel and topic (held batches as one row per message) instead of raw markup.
  New **Everything** toggle for system events and a **Settings › Display** option for how channel
  messages are marked. Code and tool wells follow the light theme.
- Clarify that the `repo-test` runner passes arguments to the repo's `run-tests.sh`, including suite names
  for subset runs, without changing its permissions.

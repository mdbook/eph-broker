# Access design: who sees and does what

Status: built, see [What is built](#what-is-built). It covers roles, the rules file, the check on every route and what
a person without access can find out. Signing in is a separate piece: this design starts where the broker knows who is asking.

## What is built

The check (`access.py`), the rules file with its last good copy and the log (`access_file.py`), who is asking
(`identity.caller`), the lookup in `access.ROUTES` before every broker route that exists today (`access_gate.py`), the
filter for lists, counts, errors and free text in the broker's own answers (`access_view.py`), the kind and repo of every
run (`places.py`, and `stream.py` for the history), the header for modules with the filter in the Agents module
(`access.for_module`, `viewer/access.py`), open streams that end with the right to them (`Request.still_valid`), passes
for the terminal (`pane_pass.py`, checked in `viewer/panes.py`), the Access page with Start and the log (`access_page.py`,
`web/access.js`, the file editor in `web/access-file.js`), and "View as" (`access_gate.py`, `access_people.py`,
`dash.look_page`). `web/frame.js` and `web/frame.css` are the parts that a settings page is made of. They know nothing
about access.

What to know about it:

- **A run that waits has no known repo**, because its ticket may name another one than last time. Neither has one that
  ended before the broker recorded it. Only a plain `"all"` covers those. The repo is the name of the checkout's folder.
- **A chat with an agent** (`zulip:<bot>:<sender>`) has the handle of the agent's bot in its key, so seeing it also takes
  `agents.see` on that agent. The handle is looked up by the registry's `bot_env`, `name` and `bus_name`, each with and
  without `-bot`. One that fits several agents takes the right on all of them, one that fits none takes it on every agent.
- **An agent that could be on several boxes** is seen only with `agents.see` on all of them.
- **While the fleet registry can't be read**, nobody knows the names of the hidden agents. Free text and chats are then
  left out for everybody who can't see all agents.
- **The fleet view stops at 200 agents**, before the filter. In a bigger fleet somebody with limited rules can miss agents
  they may see.
- **A pane server without a key** still goes by its own group. There `agents.pane` only decides whether the page shows the
  switch, and `agents.message` whether it offers to send through that server.
- **The access log has no line for what a module refuses**, only for what the broker does.
- **A rule that ends while the broker is off** is not in the log. One that ended before is logged a second time after a
  restart while the file is broken or gone, because the broker then only has the copy.

## Before the rules

- The broker has no login. A proxy in front signs people in and passes the user and the groups as headers.
- Three settings each open one thing to one group: `BROKER_STREAM_GROUP` (run transcripts), `BROKER_ACTIONS_GROUP` (every
  action) and `BROKER_MODULE_<NAME>_GROUP` (a module, such as the Agents tab, with everything in it).
  `AGENTDIR_ANSWER_USERS` names who may answer an agent's questions. The pane server has a group of its own.
- `/dash.html`, `/dash`, `/state`, `/runs/<key>`, `/fleetctl/status` and `/health` have no check at all.

So nobody can be given "read-only", and no agent can be hidden from anyone.

## The model

A **rule** gives somebody a **role**, on some **things**, until some **date**.

- **Who**: a group from the login, one person, everyone who is signed in (`anyone`), a script with a named token, or
  callers on the broker's own machine without a name (`local`).
- **Role**: a list of permissions. `admin`, `operator` and `read-only` are built in and can't be changed. Your own roles
  sit next to them.
- **Where**: which agents, which tickets and runs, and whether the broker itself is included.
- **Until**: optional end date. The rule stops counting at that minute.

One question decides everything: *may this caller do this, to this thing?* The answer is yes when **one** rule says so
alone: it names the caller, it has not ended, its role has the permission, and it covers the thing. Permissions of one
rule never combine with the reach of another.

**Rules add up.** There is no "deny" rule. In two groups, a person can do what either group can. To hide an agent from
somebody, leave it out of every rule that reaches them. The page shows which rule still lets them in.

### Permissions

| Key | In plain words | Needs |
|---|---|---|
| `agents.see` | Name, status, model and what it is working on | |
| `agents.read` | Transcript, details, pictures | `agents.see` |
| `agents.message` | Send it text and pictures | `agents.see` |
| `agents.stop` | End the current turn, also to send a message now | `agents.see` |
| `agents.compact` | Compact or clear it | `agents.see` |
| `agents.answer` | Answer its questions. Can approve a command | `agents.see` |
| `agents.pane` | Watch the live terminal. Nothing is masked there | `agents.see` |
| `agents.type` | Type into it. As good as a shell on that agent's account | `agents.pane` |
| `work.see` | Tickets and runs: title, status, model, tokens, queue place | |
| `work.read` | Logs and transcripts of runs | `work.see` |
| `work.message` | Message a running worker | `work.see` |
| `work.cancel` | Cancel | `work.see` |
| `work.rerun` | Rerun, and settle a run that a restart cut off | `work.see` |
| `work.front` | Move to the front of the queue | `work.see` |
| `work.model` | Choose the model for a rerun | `work.rerun` |
| `broker.usage` | Usage and cost of the whole broker | |
| `broker.pause` | Pause new work | |
| `broker.settings` | Worker settings: models and limits | |
| `broker.setup` | Change repos, kinds of work, models and connections. Only in `admin` | |
| `broker.modules` | Reload modules | |
| `broker.log` | Read the log. It names hidden agents and people | |
| `broker.roles` | Manage access. As good as `admin` | |

A role that lists a permission without what it needs gets the missing one added when the file is read.

| Built-in role | Has |
|---|---|
| `admin` | Everything, on everything |
| `operator` | See, read, message, stop and compact agents. Everything under `work`. `broker.usage`. Not: answer, watch the terminal, type, pause new work |
| `read-only` | `agents.see`, `agents.read`, `work.see`, `work.read`, `broker.usage` |

### Where

- No `where`: everywhere. With `where`, only what it names: agents left out means no agents.
- `agents`: `"all"`, `{"all": true, "except": ["willow"]}`, or a list of names and `box:<host>`.
- `work`: `"all"`, `{"all": true, "except": [...]}`, or a list of `repo:<name>` and `kind:<group>`. The kind is the part
  of the routing row before the slash, as in the concurrency settings. **A run has one place:** work in a repo goes by its
  repo, whatever its kind. Work without a repo, such as email triage, goes by its kind. So a name that is not ticked is
  hidden, and no second list brings it back. The price: "only the reviews in this repo" can't be said.
- The broker itself has no place. A `broker.*` permission counts whenever the role has it, however small the rest of
  the rule is. That is why `operator` can't pause new work: somebody with `operator` on one repo would stop everybody's.
- **Unknown counts as out of reach.** A run whose kind or repo is not known yet is only covered by a plain `"all"`. The
  same goes for `box:` and an agent whose box is not known.
- "All" and "all except" include agents that are added later, a list of names does not. On the page this is one tick,
  "New agents too", and "New ones too" for repos and kinds.
- **There is one way to hide an agent:** it is not ticked in that rule. The Agents tab of the page only shows the result.
  There is no "private" mark on the agent as a second way. Another rule can still show it, because rules add up. The page
  says so at the tick that is off: "robin still sees it through staff".

## The rules file

`access.json` in `CONFIG_DIR`. The page and a text editor change the same file.

```json
{
  "version": 1,
  "roles": [
    {"id": "pilot", "name": "Pilot", "about": "May also answer and type",
     "may": ["agents.read", "agents.message", "agents.stop", "agents.answer", "agents.type"]}
  ],
  "rules": [
    {"group": "broker-admins", "role": "admin"},
    {"group": "staff", "role": "operator",
     "where": {"agents": {"all": true, "except": ["willow"]}, "work": "all"}},
    {"group": "friends", "role": "read-only", "where": {"agents": ["atlas", "box:attic"]}},
    {"person": "alex", "role": "operator", "where": {"work": ["repo:garden-site"]}, "until": "2030-01-31T23:59Z"},
    {"token": "wall-screen", "role": "read-only", "where": {"agents": "all", "work": "all"}}
  ]
}
```

- **Read** like the routing overrides: the broker compares time, size and inode, at most once a second, and on `SIGHUP`.
  No restart. One request uses one version of the rules from start to end.
- **Strict.** An unknown setting, role or permission, a key that is there twice, two "who" in one rule or a date that
  can't be read makes the file **broken**. A typo in `until` must not turn into access that never ends. Keys that start
  with `_` are ignored, for comments, and kept when the page saves.
- An unknown agent, kind or repo is a warning, not a mistake: it may not have started yet.
- Names of people and groups match exactly, upper and lower case included.
- The file holds no secrets. For a token it has the name only.

### When the file is broken

The last good rules stay in force. A copy of them is kept in the folder `access` beside `BROKER_STATE_PATH`, so a restart changes nothing. The
Access page and the log name the line and the mistake, and the page saves nothing until it is fixed or an admin goes
back to the last good version.

- **The file is gone, but there is a last good copy:** that is broken too. Deleting a file must not open the broker up.
- **Broken at the first start, no copy:** only the emergency admin (below) gets in.
- **Back to the group settings, on purpose:** `BROKER_ACCESS_FILE=off` and a restart.

### Nobody can lock everybody out

- At least one rule without an end date must give `broker.roles` on the broker to a group or a person. A file without
  one is broken, also after an edit by hand.
- A save is refused when the person saving would lose `broker.roles` themself. Another admin has to do that.
- `anyone`, `local` and tokens can't get `broker.roles`. `local` and tokens can only get `see`, `read` and
  `broker.usage`: they have no browser protections and no person behind them.
- `admin` can't have a `where`. It would look limited without being so.
- **Emergency admin:** `BROKER_ACCESS_ADMIN=person:kim` (or `group:...`, a comma list) on the host is always admin. It is
  for a group that turns out to be empty or was renamed at the login provider, which the broker can't see.

### Saving from the page

Same steps as the routing overrides: check, write a temporary file, `fsync`, rename. The save carries the hash of the
version the page had opened. If the file changed on disk since then, it is refused with 409 and nothing is lost.

## Who is asking

The sign-in work adds one module that turns a request into a caller. This design needs these fields from it and reads no
identity header itself:

`kind` (`person`, `token`, `local` or nobody), `name`, `groups`, `ends` (when the session does, if known).

| Request | Header mode (a proxy signs people in) | Login mode (OIDC in the broker) |
|---|---|---|
| Valid proxy secret and a user header | that person | headers are ignored |
| Valid session cookie | not used | that person |
| Token header that matches | that token | that token |
| None of these, from the same machine | `local` | `local` |
| Wrong secret, a trusted header twice, a wrong token | nobody | nobody |
| Anything else | nobody | nobody, a page goes to the login |

**Scripts and visitors both arrive from loopback.** What tells them apart is the proxy secret, which today only guards
actions. With a rules file the proxy sends it on **every** request, in both modes. Then "no secret" means "did not come
through the proxy".

- A request that has a forwarding header (`Forwarded`, `X-Forwarded-*`, `X-Real-IP`) but no secret is nobody, never
  `local`. It catches a proxy that forgot the secret. Not every proxy sends such a header, so there is a second guard:
- The page only saves a `local` rule when that very save came with a valid secret. That proves the proxy sends it.
- `local` also needs a loopback peer. In a container the caller has another address, so use a token there.

**What a caller without a name gets:** nothing but the short `/health`, until a rule names `local`. Every account and
every process on the machine counts as `local`, so a named token is the better choice for a script. Tokens are listed as
`BROKER_ACCESS_TOKENS=wall-screen=WALL_SCREEN_TOKEN`, name and environment variable, and sent as
`Authorization: Bearer`. The read token of the sign-in work becomes one entry in this list.

**Machine endpoints keep their own check.** `/event`, the webhooks and everything behind `X-Broker-Rerun-Token` or the
catalog token work as today and never look at the rules. Whoever has the rerun token is an operator for all tickets.

## One check, on every route

```python
access.can(caller, "agents.read", agent="atlas")            # True or False
access.can(caller, "work.cancel", subject="vikunja:task:9101")
access.visible(caller, "work.see", rows)                    # the rows this caller may see
```

It is a pure function over the caller, the rules and the thing. No route has a check of its own next to it.

**The route table is code, not only this page.** `access.ROUTES` lists method, path pattern, permission and where the
thing is in the request. The handler looks a request up there first. A route without a line answers 404 to everybody, so
a new route that somebody forgot can't leak. Tests walk the same table.

**No, or not there?**

- The caller may not **see** the thing: exactly what this route answers for a made-up name. Same code, same body, and
  the check comes before any work, so the time doesn't tell either.
- The caller may see it but not do this: 403 with "you may not do this here".
- Nobody (no name, no rule): 401 for the API. A page goes to the login, or says "you have no access yet, ask an admin".

### Broker routes

| Route | Needs | Notes |
|---|---|---|
| `GET /health` | nothing | Without a name: only `{"ok": ...}` and the status code. The full answer needs `work.see` on all work; its `fleetctl` block needs `agents.see` on every agent |
| `GET /` | nothing | Redirect only |
| Login, callback and logout | nothing | From the sign-in work |
| `GET /dash.html` | any rule | Lists only modules the caller may open |
| `GET /dash`, `/state` | any rule | Filtered, see [Where names could leak](#where-names-could-leak) |
| `GET /runs/<key>` | `work.see` on it | |
| `GET /stream/<key>` | `work.read` on it | |
| `GET /stream-status/<key>` | `work.see` on it | Says `forbidden` without `work.read`, `gone` when hidden |
| `GET /history/<key>/<session>` | `work.read` on it | |
| `GET /fleetctl/status` | any rule | Rows by `agents.see`. State counts are counted from those rows |
| `GET /viewer-status` | any rule | Only modules the caller may open. `last_error` needs `broker.modules` |
| `GET /viewer/<module>/...` | see [Modules](#modules) | |
| `POST /viewer/<module>/...` | see [Modules](#modules) | Browser protections as today |
| `GET /actions` | any rule | Keeps `enabled` and `allowed`, adds `may` for the broker-wide permissions and `sees` for whether there are agents or work to see. The page leaves out tabs that would always be empty. With `BROKER_ACCESS_FILE=off` it says `access: false`, and there is no Access tab |
| `GET /actions/settings` | `broker.settings` | |
| `GET /actions/setup`, `/actions/setup-import`, `/actions/setup-lists` | `broker.setup` | The Settings page. Names of secrets, never a value |
| `GET /actions/rerun/<id>` | `work.rerun` on it | The model is left out without `work.model` |
| `POST /actions/cancel` | `work.cancel` on it | |
| `POST /actions/message` | `work.message` on it | |
| `POST /actions/rerun` | `work.rerun` on it | With `model` also `work.model` |
| `POST /actions/reconcile` | `work.rerun` on it | |
| `POST /actions/move-to-front` | `work.front` on it | |
| `POST /actions/drain` | `broker.pause` | |
| `POST /actions/settings` | `broker.settings` | |
| `POST /actions/setup`, `/actions/setup-undo`, `/actions/setup-import` | `broker.setup` | A setting that says who gets in also needs `broker.roles` |
| `GET /actions/setup-restart`, `POST /actions/setup-restart` | `broker.setup` | What a restart waits for, and starting or cancelling it |
| `POST /actions/setup-check` | `broker.setup` | Why a ticket does not start. A ticket whose kind and repo aren't in reach of `work.see` gets the answer of one that doesn't exist, and only people with `work.see` on everything can search for tickets |
| `POST /actions/setup-test` | `broker.setup` | One real call with a connection's token. The answer never has a secret in it |
| `POST /actions/module_reload` | `broker.modules` | |
| `GET /access`, `/access/file` | `broker.roles` | New: the data of the page, and the file as it is |
| `GET /access/log` | `broker.log` | New |
| `POST /access/start`, `/access/save` | `broker.roles` | New. `start` see [Upgrade](#upgrade) |
| `GET /web/<file>` | any rule | The scripts and styles of the page, only the names listed in `web_files.py`. Without a file whoever is signed in |
| `POST /access/pane-pass` | `agents.pane` or `agents.message` on it | New, see [The pane server](#the-pane-server) |
| `POST /event`, `/webhooks/gitlab`, `/webhooks/github`, `/forge/gitlab` | own signature or token | Unchanged |
| `POST /tracker/<name>` | own signature or token | New: the address of a [connection](trackers.md). Each checks its own secret, and an unknown name is a 404 |
| `POST /rerun`, `/message`, `/reconcile`, `/drain`, `/move-to-front`, `/canary`, `GET /canary` | rerun token | Unchanged |
| `POST /catalog/refresh` | catalog token | Unchanged |

All `POST /actions/*` and `POST /access/*` keep the browser protections: `X-Broker-Action: 1`, JSON only, same origin.
`BROKER_ACTIONS_ENABLED` and `BROKER_STREAM_ENABLED` stay switches for the whole feature. Off is off for admins too.

### Routes of the Agents module

"On it" is the agent in the path. All of them first need the module to be open to the caller.

| Route | Needs |
|---|---|
| `GET /healthz` | nothing, asked by the broker only |
| `GET /ui.js`, `/pane.js`, `/vendor/*`, `/hermes-ui/*` | nothing more: the same files for everybody |
| `GET /api/agents`, `/fleet-index` | rows by `agents.see` |
| `GET /api/agents/<name>/events` | `agents.see` on it |
| `GET /api/agents/<name>/transcript`, `/details`, `/picture` | `agents.read` on it |
| `GET /api/agents/<name>/lists` | `agents.message` on it |
| `POST /api/agents/<name>/steer`, `/picture` | `agents.message` on it. `steer` with `interrupt` also `agents.stop` |
| `POST /api/agents/<name>/interrupt`, `/stop` | `agents.stop` on it |
| `POST /api/agents/<name>/command` | `agents.compact` on it |
| `POST /api/agents/<name>/answer` | `agents.answer` on it |
| `GET /api/a/<name>/<any read route>` | `agents.read` on it |
| `POST /api/a/<name>/say`, `/steer` | `agents.message` on it |
| `POST /api/a/<name>/stop` | `agents.stop` on it |
| `POST /api/a/<name>/cmd` | Compact and clear: `agents.compact`. Approve and deny: `agents.answer`. Any other command: both, and `agents.message` |
| `POST /v1/*` (agent listener) | the agent's own signature, unchanged |

A Hermes `say` or `steer` that starts with `/` counts as that `cmd`, and needs `agents.message` too. What becomes of such a
message is up to the agent's sidecar, which is not part of this project: some pass it on as plain text, but the broker can't
tell. A body without a text in `message` counts as "any other command". For compact and clear, `compress` is a name too.

A row in `/api/agents` without `agents.read` has name, status, model and the one line about its work. The question an
agent asks, the text of queued messages and the context reading need `agents.read`. What the agent's client answered to a message, a stop
or a command is also there for whoever may do that.

Every row in `/state` and `/api/agents` gets `may`, the list of what this caller can do with it. The page draws its
buttons from that and never works out permissions itself.

### Modules

The broker sends the caller's agent rights to a module in one header, `X-Viewer-Access`, and the module filters itself:

```json
{"v": 1,
 "rules": [{"may": ["see", "read"], "all": true, "except": ["willow"]},
           {"may": ["see", "read", "message"], "only": ["atlas", "maple"]}]}
```

- The broker resolves `box:` to names first, because a module doesn't know the boxes. Ended rules are not in it. An agent
  that no registry, box or fleet status names has no known box, so a rule with a `box:` in it, also after `except`, leaves
  it out.
- `X-Viewer-User` stays. `X-Viewer-Can-Act` stays for old modules. Client copies of all three are dropped, as today.
- A header over 32 KB is not cut: the request fails with 503 and the log says why.
- The check in the module is about ten lines. One file of test cases, `tests/access-vectors.json`, runs against both the
  broker's and the module's version, so they can't drift apart.

**A module that doesn't know the header** can't hide anything. A module says that it does with `"access": 1` in its
`/healthz` answer. Without that, it is open only to callers who may read **all** agents, later ones too, and may act
only for callers with every agent permission. Its `BROKER_MODULE_<NAME>_GROUP` stays in force on top. This also covers
an upgrade in the wrong order: a new broker with an old viewer shows less, never more.

A viewer that runs alone, without the broker in front, has no rules. Whoever passes its login sees everything.

### Long streams

A stream is checked when it opens and again while it runs: before it sends something, and at most once a second, it asks
whether the same request would still be let in. So it closes when the rules change so that the caller no longer has that
right, when a rule or the session ends, or when `box:` now means other agents. Module streams run through the broker, so
the same goes for them. There the broker doesn't know which agent a stream is about, and closes it whenever the caller's
header would now be another one. The browser reconnects by itself and gets the new answer.

### The pane server

The pane server is a process of its own and may be on another box, so it can't read the rules.

1. The page asks the broker for a pass for one agent: `POST /access/pane-pass`.
2. The pass has the person, the agent, what they may do there (`message`, `pane`, `type`), an end time 60 seconds ahead
   and a random value, signed with HMAC-SHA256. The key is known to the broker and the pane server only.
3. The page sends the pass as a header when it opens the terminal, sends a message or types.
4. While a terminal is open the page gets a new pass every 30 seconds. The pane server closes a terminal whose pass has
   run out.

So access that is taken away ends in an open terminal within a minute. The proxy secret, the user header (it must match
the pass) and the browser protections stay. In login mode there is no user header, and the name comes from the pass.
Without a key in its config the pane server uses its group, as today.

- **A pass counts once:** for one message, or for one terminal, the keys typed into it and its renewal. So a copied pass
  opens nothing. The pane server remembers used passes for two minutes, and forgets them when it restarts.
- **Without a rules file** a pass has no list of rights, only the person and the agent. The pane server then asks its group
  too, so the key can be set up before the first rules. For that it needs both headers and the group in its config.
- `message.users` of the pane server becomes optional. A list that is there still counts, on top of the pass.
- A pass never outlasts the session behind it, and with `BROKER_ACTIONS_ENABLED` off it only allows watching.
- The page learns that a pane server wants passes from its first refusal, so one without a key costs no extra request.
- While the broker is down there are no new passes, so open terminals close within a minute.
- The clocks of both boxes have to agree. A pass that ends more than 65 seconds ahead is refused, and the log says why.

## Where names could leak

"Hidden" has to hold for somebody who reads the raw answers, not only the page.

| Place | What happens |
|---|---|
| Lists: `live`, `pending`, `workers`, `stopped`, `history`, `queue`, fleet rows, `/api/agents` | Hidden rows are left out on the server, before anything is counted or cut to a page |
| Counts: `history_total`, `in_use`, tab numbers, state counts | Counted from the rows that are left |
| Whole-broker counters: `counters`, `drain`, `/health` | Only with `work.see` on all work. `drain` also names subjects in `recovery_subjects`: a chat with a hidden agent is left out there and in `recovery_required`, also in the answers to `/actions/drain` and `/actions/reconcile`. The verdict and the status code of `/health` still count it. Others only get whether new work is paused |
| `held_by`, `next_subject` | A hidden subject is left out. The run just says "waiting" |
| Fleet `boxes`, `hosts`, flags | Only boxes that have an agent the caller sees |
| Errors in the fleet block | Name no box or agent. The full text goes to the log |
| Free text in lists: ticket title, "now" line, waiting reason, last failure | If it has a name of an agent hidden from the caller (its bot's handle and its bus name too), as a whole word, the text is left out. That is checked before a text is cut to length. The row looks like one that never had a title |
| Search | Runs in the browser over what `/state` sent, so it finds nothing hidden. A search on the server has to filter first |
| Live streams | Checked on opening and while running, see above |
| Error answers and response times | Same as for a made-up name |
| Picture addresses | The agent's name is in the path, so it needs `agents.read` on that agent. The picture itself is found only under its own agent |
| `/fleet-index`, `/fleetctl/status`, `/viewer-status` | Filtered like the lists |
| Browser history and old tabs | An address with a hidden name opens the same page as a made-up name |
| The access log | Shows everything. That is why `broker.log` is its own permission, and the page says so |
| Run events (`EVENTS_WEBHOOK_URL`) and the audit messages | Go to addresses the operator set, unfiltered |

**Known limits**

- **Transcripts are not filtered.** If a visible agent talks about a hidden one, its transcript says so. The same goes
  for the live terminal. Give `see` without `read` where that matters.
- A word that is also a hidden agent's name removes some titles for no reason. That is the safe direction.
- A person can notice that the queue is slower than the visible runs explain.
- Pictures stay in the browser cache of somebody who has already seen them, for up to an hour.
- Whoever may message an agent can ask it for anything the agent itself can reach. Rules limit the broker, not what an
  agent agrees to do.
- `fleetctl serve` has its own port, and its `/health` and `/fleetctl/status` have no login. Keep it on loopback.
- A process that runs as the broker's own user can change the rules file, like every other config file
  ([same-user limits](security-residual-same-uid.md)). The worker sandbox hides the copy
  and the log, and the rules file as far as its folder allows ([security.md](security.md#access-rules)).

### What the broker has to start recording

Kind and repo decide who sees a run, and today both are gone once it ends. The broker saves them with the subject and in
the session history when a run starts. Older history lines don't have them, so only a plain `"all"` shows those.

## View as

An admin can look at the site as a group, a person or a token: `?as=group:friends` on any `GET`, streams included.

- Only with `broker.roles`. For everybody else the parameter does not exist.
- The server answers with the rights of that caller, not a filtered view of the admin's page. What it shows is true.
- Read only: a `POST` with `as` gets 403, and `may` is what *they* could press.
- For a person the broker uses the groups from their last visit, and says when that was. It keeps name, groups and last
  visit beside its state file (`access/access-seen.json`).
- The pages send `as` with every question. A `POST`, a request to another address and a terminal are stopped in the page
  already. A pane server doesn't know `as`, so there is no terminal while it is on.
- The page of somebody else has no Settings, and its scripts load with the admin's own rights: they are the same for
  everybody.
- The log names the admin and whom they looked as, once in ten minutes for each.

## The log

One line per change in a JSON lines file, in the folder `access` beside the state file: when, who, what, before and after. It has changes from
the page, edits by hand (seen when the file is read; "who" is then the file), rules that ended, refused tries, view as,
and the actions that are audited today. Refused tries are limited to one a minute per caller and permission. The file is
cut at 5 MB and one older file is kept. No message text and no tokens.

## Upgrade

**Without a rules file nothing changes.** The same check runs, with today's settings as its answer:

| Permission | Answer without a file |
|---|---|
| `agents.see`, `work.see` in `/state`, `/runs`, `/fleetctl/status`; full `/health` | yes, as today |
| `work.read` | `BROKER_STREAM_GROUP` |
| Everything in a module | `BROKER_MODULE_<NAME>_GROUP`, and for `POST` also the actions check |
| `agents.answer` | also `AGENTDIR_ANSWER_USERS` |
| `/actions/*` | proxy secret and `BROKER_ACTIONS_GROUP` |
| Terminal | the pane server's own group |
| `broker.roles` | whoever passes the actions check, only to press Start |
| `broker.setup` | `BROKER_ACCESS_ADMIN`, with the proxy secret or a session. The actions group is not enough |

In login mode without a file, the sign-in work decides who gets in, and the same settings decide the rest.

**Start** on the Access page writes the first file from these settings, so that people keep what they have:

| Setting | First rule |
|---|---|
| None | `anyone`: status only (an own role with `agents.see` and `work.see`) |
| `BROKER_MODULE_AGENTS_GROUP`, `BROKER_STREAM_GROUP` | that group: `read-only`, limited to agents or to work |
| `BROKER_ACTIONS_GROUP` | that group: an own role, `operator` plus `broker.pause`, `broker.settings` and `broker.modules` |
| `AGENTDIR_ANSWER_USERS` | each person: an own role with `agents.answer` |
| The pane server's group | not known to the broker. The page says so and asks |
| Whoever presses Start | `admin` |

Before it writes, Start checks that its own request came with the proxy secret, or a session in login mode. Without
that, everybody would be locked out a second later.

**What stops working on Start:** scripts that read `/state` or `/runs/<key>` without a name. From this version on, the
broker logs such callers once a day with path and user agent, also without a rules file. Give each a token first.

After Start the old group settings are not used any more, with the one exception under [Modules](#modules). The broker
logs once which ones it ignores.

**Order:** proxy secret on every route, then the broker, the viewer and the pane server, then tokens for scripts, then
Start.

## New settings

| Setting | Default | Meaning |
|---|---|---|
| `BROKER_ACCESS_FILE` | `CONFIG_DIR/access.json` | The rules file. `off`: never look, the group settings decide |
| `BROKER_ACCESS_ADMIN` | unset | Emergency admin: `person:NAME` or `group:NAME`, comma list |
| `BROKER_ACCESS_TOKENS` | unset | Named tokens for scripts: `name=ENV_VAR`, comma list |
| `BROKER_PANE_PASS_KEY_ENV` | unset | Name of the variable with the key for pane passes, at least 32 bytes. The pane server gets the same key in its config |

## Tests that decide whether it is done

1. Every line of the route table, called by: nobody, `local`, a token, status only, `read-only`, `operator`, `admin`,
   and somebody from whom the thing is hidden. The expected code is part of the table.
2. A route in the code that is not in the table fails the test, and answers 404 when it is called.
3. One agent and one ticket are hidden under names that appear nowhere else. A caller without access walks every `GET`
   and opens every stream. The names must not be in any byte. The same walk with a made-up name gives equal answers.
4. No rules file: all existing tests stay green, unchanged.
5. Broken file, deleted file, restart with a broken file, file changed during a save, a save that removes the last admin.
6. A stream that is open while its rule is removed, ends by date, or its session ends.
7. A forged `X-Viewer-Access`, a proxy without the secret, an old viewer behind a new broker, an expired or changed pass.

## Building it

Each step works on its own and changes nothing until a rules file exists.

1. The check, the file with last good copy and the route table, on the broker's own routes. Kind and repo recorded.
2. Module header, the viewer's filter, streams that close.
3. Pane passes.
4. The Access page with the log and "View as", from the approved mockup. The file editor is CodeMirror 6, about 420 KB,
   kept in the repo like the terminal's vendor files and loaded only when the editor opens.

Runs and agents may later share one list. The check doesn't change: a run asks for `work.*` and an agent for `agents.*`,
wherever they are drawn.

## Left out on purpose

Deny rules, roles inside roles, name patterns (`build-*`), requests for access, a second approval for changes, and
filtering transcript text. Each can be added without a new file version, except deny rules, which would change what
every existing rule means.

## Looked at

[Portainer](https://docs.portainer.io/admin/user/roles) shows what a person can really reach, with the rule behind it.
[Grafana](https://grafana.com/docs/grafana/latest/administration/roles-and-permissions/access-control/) has fixed roles
next to your own, and permissions as action plus scope. [GitLab](https://docs.gitlab.com/user/project/members/) lets the
highest role win and gives memberships an end date. This design takes these three ideas.

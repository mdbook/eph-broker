# Security model

The design rests on one split. The broker holds every credential and does every write that leaves the host.
Workers hold nothing and can only change files in their own worktree. Most of the controls below exist to keep
that split intact, and the last section is about where it leaks.

## What comes in

The broker binds to 127.0.0.1 unless you set `BIND_HOST`, so anything from outside goes through your reverse proxy.
Another address skips that proxy, and by default the dashboard has no login of its own, so startup logs a warning.
The table below is for that default. [The broker's own sign-in](#the-brokers-own-sign-in) changes its last three rows.

| Endpoint | Check |
|---|---|
| `POST /event` | HMAC-SHA256 of the raw body in `X-Broker-HMAC`, keyed by `BROKER_HMAC_SECRET` (format below). Enforced by default: an unsigned or badly signed call gets 401, and so does every call while the secret is unset. The body says who the author is, so an unsigned `/event` would let anyone who reaches it claim any author. `BROKER_HMAC_MODE=log` accepts everything and only records the result; use it briefly while you add signing to an existing tap. |
| `POST /webhooks/gitlab` (and its deprecated alias `/forge/gitlab`) | `X-Gitlab-Token` must equal `GITLAB_WEBHOOK_TOKEN`. Refused while that's unset. The issue's author must also be in `ISSUE_AUTHOR_ALLOWLIST` (case-insensitive), which is empty by default, because anyone who can open an issue on the project would otherwise be handing the worker its task. `GET /health` shows the effective list as `issue_author_allowlist` (usernames only), so a bot that mirrors untrusted issues can prove it is not on it. |
| `POST /webhooks/github` | `X-Hub-Signature-256` must be the HMAC-SHA256 of the raw body keyed by `GITHUB_WEBHOOK_SECRET` (constant-time compare). Refused with 401 while that's unset. Only newly opened issues start work, and the sender must be in `ISSUE_AUTHOR_ALLOWLIST`, the same list GitLab uses, so a bare username means the same person on both forges only if you make it so. GitHub `Bot` senders and `GITHUB_BOT_LOGIN` are ignored. See [GitHub Issues](github-issues.md). |
| `POST /tracker/<name>` | The address of a [connection](trackers.md). `github` and `gitlab` are the two rows above. Every other one checks the signature its provider uses with a secret that only it has (`TRACKER_<NAME>_...`), on the raw body, before anything is parsed. Refused while the secret is unset, and on any error in the check. An unknown name gets 404. Its tickets start work only for the people in its own `authors`, empty by default; `ISSUE_AUTHOR_ALLOWLIST` does not count for it. The event's source is always that connection, whatever the payload says, and `/event` refuses events that claim to be from it. |
| `POST /rerun` | `X-Broker-Rerun-Token` must equal `BROKER_RERUN_TOKEN`. Refused while that's unset. An optional `model` runs that one run on any native model or spawn-registry backend, whoever created the ticket. |
| `POST /message` | Same token check as `/rerun`. Puts text in front of a worker that is already running, delimited as UNTRUSTED data exactly like the dashboard's **Message** action. It never starts a worker itself. |
| `GET /dash.html`, `/dash`, `/state`, `/health`, `/runs/<key>`, `/fleetctl/status`, `/stream-status/<key>`, `/actions` | No auth and no write actions. Put an authenticating proxy in front. |
| `POST /actions/<verb>` | Off unless `BROKER_ACTIONS_ENABLED`. Then all of: the proxy secret header, the user and group headers naming `BROKER_ACTIONS_GROUP`, `X-Broker-Action: 1` with a JSON body, and no cross-site `Sec-Fetch-Site`. `GET /actions/settings` makes the same proxy, duplicate-header and group check. See [Dashboard actions](configuration.md#dashboard-actions). |
| `GET /stream/*`, `/history/*` | Off unless `BROKER_STREAM_ENABLED`. Then the user and group headers your proxy sets must name `BROKER_STREAM_GROUP`. |

Treat everyone in `BROKER_ACTIONS_GROUP` and anyone holding `BROKER_RERUN_TOKEN` as an operator. Both can
route a ticket, including one a guest created, to a non-Anthropic backend: a rerun's `model` is applied as
trusted, and **Worker settings** can put a whole row on any registry backend. `MODEL_LABEL_TRUSTED_CREATORS`
does not limit them, and neither does "whose tickets may ask for it" in the [table of models](configuration.md#the-table-of-models).
The spawn-time floors (`CODE_NONCLAUDE_OK`, or "it may change code" in that table, and the classifier-bypass refusal) still apply.

The `/event` header is `X-Broker-HMAC: <hex sha256 HMAC of the raw body>`, hex (either case), with an optional
`sha256=` prefix (the form the outbound signatures use). To sign a body from a shell:

```sh
openssl dgst -sha256 -hmac "$SECRET" -r < body.json | cut -d' ' -f1
```

The signature covers the body only, with no timestamp, so anyone who captures a signed call can replay it. Keep
the hop to your reverse proxy on TLS.

All three POST paths refuse a bad `Content-Length` with 400 and a body over `BROKER_MAX_BODY` bytes (default
1 MiB) with 413, before any auth check. A client that goes quiet for 30 seconds is disconnected. That timeout is per read, not per request, and the
broker starts a thread per connection with no cap, so a client that trickles bytes can still hold threads. Keep
the broker on 127.0.0.1 behind a reverse proxy that buffers request bodies and limits slow clients.

The author check looks at whoever triggered the event, which is the issue's author only for a newly opened
issue. If you add a reopen event to `ISSUE_TRIGGERING_EVENTS`, a listed user reopening someone else's issue
hands that issue's text to a worker. GitHub's own issue webhook goes straight to `/webhooks/github`, which only takes
newly opened issues. If you send GitHub issues to `/event` through a tap of your own instead, the tap must put the
webhook's `sender.login` in `doer` and sign the event; [configuration.md](configuration.md#github-issues) has the event
shape.

Ticket text and comments are written by people, so they're handled as untrusted input. Comments forwarded to
a running worker are wrapped and labelled as data. Authors listed in `untrusted_authors` in
`config/provenance.json` are never trusted for write grants, even if they're also handoff doers. Only creators in
`MODEL_LABEL_TRUSTED_CREATORS` can get a live-write grant for a ticket, or use a `hermes` or `codex` label to move it to that
harness. A `model:` label for a non-Anthropic backend needs the same list until there is a
[table of models](configuration.md#the-table-of-models). With the table each model says whose tickets may ask for it, and the
list keeps the other rights.

Codex's per-exec sandbox cannot access the syslog socket required by the `mcp-rw` intent audit.
By default, workers with a live-write grant (`worker.write_grant_path` set) are refused on Codex before
harness dispatch, with a blocked ticket comment that says why.

### The broker's own sign-in

`BROKER_AUTH_MODE` says where a user and their groups come from. `identity.py` is the only code that decides it.

- `headers` (default): the headers your proxy sets, as in the table above.
- `oidc`: a session the broker started after a sign-in at your OpenID Connect provider
  ([setup](configuration.md#signing-in-with-openid-connect)). Identity headers and the proxy secret are ignored. Any
  other value stops the broker at startup.

In `oidc` mode:

- **Every page a person opens needs a session**: the dashboard, `/dash`, `/state`, `/runs/*`, `/stream/*`,
  `/stream-status/*`, `/history/*`, `/viewer/*`, `/viewer-status`, `/actions*`, `/fleetctl/status`, and any other `GET`
  path. A browser page goes to the login, everything else gets a 401. `/health` stays open, and `/` only redirects.
  Endpoints with a check of their own (`/event`, `/webhooks/*`, `/rerun`, `/drain`, `/message`, `/reconcile`, `/canary` and
  so on) don't change.
- **Everyone the provider lets in can read the dashboard.** The groups only decide about transcripts, actions and modules.
  Limit who may use the client at the provider.
- **Actions keep their browser checks**: `X-Broker-Action: 1`, a JSON body and no cross-site `Sec-Fetch-Site`. The session
  only replaces the proxy secret.
- **The login** is the authorization code flow with PKCE, state and nonce. A state works once, for 10 minutes, in the
  browser that started the login. The return address must be a path on the broker.
- **The id token's signature is not checked.** The token comes straight from the provider's token endpoint over verified
  TLS, and OpenID Connect Core 3.1.3.7 allows the TLS check in place of the signature check there. So the issuer and both
  endpoints must be https. Plain http works only for an issuer on loopback, for tests. Issuer, audience, expiry and nonce
  are always checked.
- **The user name** comes from `preferred_username` unless you name another claim. Audit lines and modules use it, so if
  your provider lets people change that name themselves, pick a claim they can't change.
- **The session** is a random id in a `Secure`, `HttpOnly`, `SameSite=Lax` cookie, new at each sign-in. Its data is in a
  file with mode 0600 that holds names, groups and a hash of each id, so reading the file signs nobody in. A process
  that can write as the broker's user could add a session to it, which counts after the next restart
  ([same-uid residual](security-residual-same-uid.md)).
- **Changes at the provider come late.** Groups are those of the sign-in, and a disabled user stays signed in until the
  session ends. Shorten `BROKER_OIDC_SESSION_MAX_AGE_S` if 12 hours is too long.
- **Live streams** end within about a second of a logout or the session's end. A module's stream sends nothing more after it.
- **Read tokens** (`BROKER_READ_TOKENS`, sent as `Authorization: Bearer`) open `/state`, `/dash`, `/runs/*` and
  `/fleetctl/status` for scripts. One that is unset or under 16 characters opens nothing.
- **A request from the broker's own machine** gets no extra rights. A proxy there connects from loopback too.

The broker still speaks plain HTTP, so keep a proxy with TLS in front of it. The browser drops the cookie without https.

### Access rules

`access.ROUTES` lists every path the broker answers and what it needs. A request is looked up there before anything else,
and a path without a line is a 404 for everybody. Without a rules file the lookup answers with the group settings. With one
([setup](configuration.md#access-rules), [design](access-design.md)):

- **Who is asking** is decided strictly. In header mode a user header counts only together with the proxy secret. A wrong
  secret, a trusted header sent twice, a wrong token, or a forwarding header without the secret makes the caller nobody.
- **Nobody gets only the short `/health`** and the redirect at `/`. So does a caller on the broker's own machine without a
  token, until a rule names `local`. Every account and every process there counts as `local`, a named token is better.
- **Tokens and `local` can only read**, whatever the file says. A rule that gives them more makes the file broken.
- **What somebody may not see answers like a name that does not exist.** What they may see but not do is a 403.
- **Lists are filtered on the server**, before anything is counted or cut to a page. Free text that names a hidden agent is
  left out. Transcripts are not filtered: whoever may read one reads all of it.
- **It fails closed.** A broken, unreadable or deleted file leaves the last good rules in force, also after a restart.
- **Endpoints with a check of their own** (`/event`, `/webhooks/*`, `/rerun`, `/drain` and so on) never ask the rules.
  Whoever has the rerun token can act on every ticket.
- **A stream that is open** is checked again before it sends something, at most once a second, and ends with the right to it.
- **The Agents module filters by agent itself**, from the rights that the broker sends in `X-Viewer-Access`. A client's own
  copy of that header is dropped. A module that does not say it can do this is open only to who may read every agent. The
  broker learns that from the health check every 10 seconds, so don't replace an external module by an older version
  while limited people use it: stop it first.
- **The live terminal follows the rules once the pane server has a key** ([setup](agent-directory.md#passes-from-the-broker)).
  It then wants a pass that the broker signed, for one person and one agent. A pass ends within a minute and counts once.
  Whoever has the key can make passes for everybody, so it belongs to the broker and the pane servers only, never to the
  proxy. Without a key the pane server's own group decides, whatever the rules say.
- **"View as" is worked out by the broker**, for people with `broker.roles` only. It gives the answers that the other person
  would get, refuses every `POST`, and the log says who looked as whom. For everybody else the parameter does nothing.
- **A save from the Access page** has the checks of every other action (proxy secret or session, same origin), carries the
  version it was made for, and is refused when it would leave nobody, or not you, in charge of access.
- **`access/access-seen.json` beside the journal** names the people who came by, with their groups and last visit. No secret
  is in it. Mode 0600, in the same hidden folder as the log.
- **Repos go by their folder's name**, so two checkouts with the same name are one repo to the rules.
- **The access log** (`access/access-log.jsonl` beside the journal) has every change of the rules, every action and refused
  tries. It names agents and people, and never holds a message text or a token.
- **Workers in the bwrap sandbox can't read the log or the last good copy.** Both are in the folder `access` beside the
  journal, which the broker makes at startup and always hides as a whole.
- **Keep the rules file in a hidden folder.** `CONFIG_DIR` is one when `site.conf` or the broker config is read from there,
  and so is `/etc/eph-broker`. A folder that holds nothing but the rules file is hidden too. In any other folder only the
  file itself is hidden, because workers may need the rest: **after an edit, workers that are already running can read a
  rules file outside a hidden folder.** The same goes for one that is created there while they run. Workers that start later
  can't. If the folder has to hold other things, and no worker needs them, list it in `WORKER_SANDBOX_HIDE`.
- **A process that runs as the broker's own user** outside the sandbox can change the file, the copy and the log
  ([same-uid residual](security-residual-same-uid.md)).

### Status requests from another box

`python3 -m fleetctl serve` can answer `GET /fleet/v1/status`, the same fields as `/fleetctl/status`, to a broker on
another box. That only reads; [actions](#actions-from-another-box) are a setting of their own. It is off (404) until
`BROKER_HOST` is set and `FLEETCTL_API_KEY_ENV` names a variable that holds a key of at least 32 bytes. Use the same key on
both boxes, and not the `/event` key: `serve` refuses that one when it can see it in its own environment.

- **What is signed.** An HMAC-SHA256 covers the method, the path, the target's `BROKER_HOST`, the time, a random value
  and the hash of the body. The answer is 401 when any of them was changed, when the request is more than 60 seconds old
  or ahead, or when it was sent before. Keep both clocks in sync.
- **What is not.** The answer is not signed, and a restart of `serve` forgets which requests it has seen, so one caught
  in the last 60 seconds could be sent again. Put HTTPS between the boxes.
- **The proxy.** Leave `serve` on loopback and let the proxy forward only `/fleet/v1/status`, with the path unchanged.
  `/health` and `/fleetctl/status` on the same port have no login.
- **The client** (`fleetctl/fleet_api.py`) stops after 5 seconds in all or 1 MiB, follows no redirect, uses no proxy
  from the environment, and refuses plain http to anything but loopback unless `FLEETCTL_API_ALLOW_HTTP` is on.

Neither side logs the key or a signature. `serve` takes the key out of its environment at startup, so the agents and
commands it starts don't inherit it. Anyone with the key can read the status of every box that uses it.

A broker that shows other boxes (`FLEET_CONTROL_PLANES`) or starts agents there (`LAUNCHER_BACKEND=fleet`) needs the key too, and keeps it in its environment. Ticket workers
don't get it, but `FLEET_STATUS_GEN` and agents started by a supervisor inside that broker do.

### Actions from another box

With `FLEETCTL_API_ACTIONS` set, the same key also starts, stops, clears or restarts agents on that box
([fleetctl.md](fleetctl.md#actions-from-another-box)). Allow only what the other box needs. With `start`, whoever has the
key can have an agent do anything that the launch file's templates let it do, in any folder below its `roots`. All boxes
that share the key have this power over each other, and so does everything that can read the key there.

A start can't bring a command or a variable: those come from the launch file on the box itself. The proxy has to forward
`/fleet/v1/sessions` and `/fleet/v1/requests/` too. A caught request that is sent again after a restart of `serve` does not
act twice, because its id is saved. The log names the key's variable, the action, the agent and the outcome, not the prompt.

### Granted writes on Codex

`EPH_WRITE_GRANT_CODEX_ENABLED=1` (default off) lets a granted ticket run on the Codex row it is configured for.
The write wrapper then runs outside Codex's sandbox:

1. The broker puts a stand-in for each granted wrapper first on the worker's `PATH`, read-only to the worker.
2. The stand-in drops a request file in a spool that belongs to this turn and waits.
3. A broker thread checks the grant file, the nonce, the expiry and the wrapper name, then runs the real,
   unchanged wrapper inside a required bubblewrap boundary, with the
   broker's own SSH launcher and an empty working directory. Only this broker-side launch opts in to a
   `/dev/log` symlink to `/run/systemd/journal/dev-log`, after the private `/dev` mount. Worker launches do not
   get that symlink, and their journal directory stays masked. The wrappers and their audit checks are unchanged.

The broker-side boundary binds this turn's grant file read-only, so grants stored under `/tmp` survive its
private tmpfs. It does not expose the grant directory to the worker or change its masks. The relay logs request
and outcome metadata (worker key, run id, ticket, allowed wrapper and return code, refusal reason or exception
type) through the broker logger, never arguments, output, grant contents or nonce. These diagnostic lines do
not replace the wrapper's intent and result audit.

Set `EPH_WRITE_GRANT_DIR` to a broker-owned directory with mode `0700` whose real path is outside every
hidden path. Check symlinked parents too: a state directory that resolves into `~/.config/eph-broker` is
hidden even when its configured name is elsewhere. Relay setup logs an error and raises `SandboxError` if
a runtime read-only path or `WORKER_SANDBOX_EXTRA_RO` entry resolves to or beneath a hidden path. It checks
again before each wrapper launch. Secret masks remain last; moving binds after them could expose secrets.
The default grant directory is unchanged; deployments with hidden symlink targets must override it.

The wrapper writes the same intent and result lines under the same journal tags as for Claude Code, and still
refuses the write when it cannot, so the ticket's audit block lists a Codex worker's calls too. A request is used
once, and a write still running when a turn ends gets 30 seconds (none after a hard kill) before it is killed.

The sandbox follows the grant: a granted Codex turn and its broker-side wrapper always require bubblewrap,
even with `WORKER_SANDBOX=off`. A missing `bwrap` refuses the launch, never launches it unwrapped. The writable
git directory comes from the trusted snapshot taken before the worker runs, not a pointer re-read on resume.
Other runs still follow `WORKER_SANDBOX`, with unchanged launch arguments.

While the setting is on and the boundary is active, Codex turns have these hidden: the grant directory,
the relay state of all other runs on any harness, `/run/systemd/journal`, `/run/systemd/private`, `/run/dbus`
and the user bus.
The journal sockets matter: with network access on, Codex's sandbox can otherwise connect to them and write
lines under any tag. A granted worker gets the nonce but not the grant file. While `WORKER_SANDBOX=off`,
ungranted workers still run as the same OS user without this boundary, so these masks do not cover them.
That lack of a boundary is already true for granted Claude Code workers in off mode today. This change
does not isolate those other runs or protect grants from them.

Code Portcullis hooks need writable decision state and host audit channels. Running the hook inside the worker's
read-only root and masked journal prevents it from recording a decision. Codex therefore relays these decisions
on every code turn to a per-turn broker thread over an abstract Unix socket, without adding writable mounts or
restoring hidden paths. The worker-side hook keeps its mechanical floors. The relay repeats those floors using
the broker's pinned policy, then runs only the configured Portcullis hook, with the pinned worktree and worker
environment (including the existing git-environment normalization). It never executes the requested shell command.
Only the session id and tool input come from the caller, not a hook, gate directory, cwd or environment. The socket
accepts only the broker's OS uid, carries bounded JSON, returns only an allow boolean, and closes at turn end.
Requests from other processes under the same uid remain possible, as with the other same-uid residuals, but grant
no execution authority. Missing, malformed, timed-out or non-allow replies fail closed, with no local fallback.
The worker still cannot read grants or reach the journal/service-manager sockets. The current-time clock tool
(`clockcurr_time`, also `clock__curr_time`) is mapped read-only; sleep and other unmapped tools stay denied.
With Portcullis 0.3 the relay also sets the hook's `CLAUDE_PROJECT_DIR` to the pinned worktree, and the agent name in
the hook command comes from the broker's row and ticket id. Neither can come from the caller.

Limits:

- As on Claude Code, code the worker runs through its test runner can call a granted wrapper without a per-call
  gate decision. The call is still checked against the grant and audited.
- A wrapper gets no relative file paths from the worktree: it runs in an empty directory.
- A write that outlasts Codex's command wait can finish after the model has stopped reading it. The worker is
  told never to repeat a write whose output is missing.

#### Granted writes on Claude Code

With the sandbox on (`WORKER_SANDBOX=bwrap`), a granted Claude Code worker uses the same relay: the stand-ins, the
check of the grant on every call and the broker-side boundary are the ones described above. No setting turns it on,
and `EPH_WRITE_GRANT_CODEX_ENABLED` has no part in it. With `WORKER_SANDBOX=off` the worker calls the wrapper from its
own shell, as before.

- The wrapper runs in an empty directory and gets no standard input, so it needs absolute paths. The worker's brief
  says so, and that a call can take up to 10 minutes.
- The relay's state is in the grant directory's name plus `-relay`, by default
  `~/.local/state/eph-broker/write-grants-relay`. If `WORKER_SANDBOX_HIDE` covers it, the launch is refused.
- While `EPH_WRITE_GRANTS_ENABLED` is on, the grant directory, this relay directory and the Codex one (`CODEX_HOME_ROOT`
  plus `-writes`) are hidden from every sandboxed worker on all three harnesses, except a granted worker's own request
  queue.
- Unlike on Codex, the journal and service-manager sockets are not hidden for you. Put them on the
  [hide list](#hidden-paths-and-deny-lists), and then also set `EPH_WRITE_RELAY_HIDE`
  ([below](#separate-settings-for-write-relays)) to a list without them, or to an empty value. Unset, the relay copies
  the worker's list, loses its system log socket, and every write is refused.
- A granted worker on the hermes harness has no relay. Its wrapper runs inside the worker's sandbox and reads its grant
  file there, so the grant directory stays readable for that worker. The relay directories are hidden from it.

#### Separate settings for write relays

A wrapper that restarts containers or logs in to other servers needs things a worker should not have. These settings
apply only to write relays, on Codex and on Claude Code:

| Write relay | Worker setting it replaces |
|---|---|
| `EPH_WRITE_RELAY_HIDE` | `WORKER_SANDBOX_HIDE` |
| `EPH_WRITE_RELAY_SECRET_ROOTS` | `WORKER_SANDBOX_SECRET_ROOTS` |
| `EPH_WRITE_RELAY_SSH_CONFIG` | `WORKER_MCP_SSH_CONFIG` |
| `EPH_WRITE_RELAY_SSH_FILES` | `WORKER_MCP_SSH_FILES` |

A setting that is not set leaves the worker's in force. One that is set counts alone, even if it is empty: nothing is
added from the worker's, so list again what the wrappers must not see either. For example, this hides the Docker
socket from workers and leaves it to the wrappers, while both lose `/srv/private`:

```sh
WORKER_SANDBOX_HIDE=/run/docker.sock:/srv/private
EPH_WRITE_RELAY_HIDE=/srv/private
```

A wrapper that calls `systemctl --user` needs the user manager's private socket, `/run/user/<uid>/systemd/private`, in
`EPH_WRITE_RELAY_HIDE`. That socket doesn't answer from inside the relay. With it hidden, systemctl uses the session bus,
which works.

The broker's own config, env file and git credential file stay hidden from relays whatever these settings say, and so
do secret-named files in the home directory. `WORKER_SANDBOX_EXTRA_RO` and `WORKER_MCP_RESOLVER_FILES` apply to both.
An invalid path refuses the relay with the setting's name, never falls back to the worker's.

A wrapper may need a secret-named file of its own, such as its login file. The relay puts `/dev/null` over that file
too, so name it in `EPH_WRITE_RELAY_VISIBLE`, a colon-separated list of absolute files (`~` works):

```sh
EPH_WRITE_RELAY_VISIBLE=~/.config/example-wrapper/login.env
```

- Every wrapper the relay runs can read a listed file, but not write it. Sandboxed workers still see `/dev/null` there,
  and other secret-named files stay masked in the relay.
- A folder, a missing file, or a file under a path that is hidden from the relay refuses the relay: hides always win.
- It lifts only the mask for secret-named files. The relay's `/tmp` is private, and the
  [docker sync checkout](#docker-sync-relay-contract) keeps its own masks.

#### Docker sync relay contract

For installations with a write wrapper that updates a live checkout, name the wrapper in
`EPH_WRITE_DOCKER_SYNC_WRAPPER` (called `docker-rw.sh` below) and set `EPH_WRITE_DOCKER_SYNC_REPO` to the absolute
checkout it updates, for example `/srv/containers`. There is no built-in name or path. Without the wrapper name, no
wrapper gets the mounts described here; if the checkout is set and the `docker-sync` bundle granted, the relay
refuses a bare `sync` call to any wrapper. Without the checkout, the live
filesystem stays read-only and the relay refuses `docker-rw.sh sync`. Both refusals name the missing setting and
come before the wrapper runs. If the `docker-sync` bundle is enabled without either setting, broker startup logs one
warning. This is operator configuration, not a route environment override or a worker argument.
The checkout must have a real `.git` directory, not a worktree pointer or symlink. If it is missing or has no
usable `.git`, only the sync is refused, with the reason in the relay's answer; the worker and its other writes
carry on. The checkout must not overlap worker-writable paths: an overlap refuses the whole turn. The relay
snapshots the configured location at setup and refuses redirected paths.

##### Separate clone for granted workers

A worktree shares the `.git` of the repo it is cut from, so a worker cut from the live checkout could write the
hooks and config the sync trusts. While `EPH_WRITE_DOCKER_SYNC_REPO` is set, a worker with a write grant (on any
harness) whose repo overlaps that checkout is cut from a separate clone under
`EPH_WRITE_DOCKER_SYNC_CLONE_ROOT` (default `~/.cache/ew/s`). Its worktree also goes there, under `w/`, if the
row's worktree root is inside the live checkout. Without the setting, and for workers without a grant or on
another repo outside the checkout, nothing changes.

- The clone is made from the checkout's `origin` on first use, never from the checkout itself, whose object files
  git would hardlink. Each cut copies `origin`'s fetch and push URLs and the commit identity from the live
  checkout. No other repo-local git config is copied.
- Each worktree starts from a freshly fetched `origin/<base>`. If the clone or the fetch fails, no worker starts
  and the ticket says why.
- A clone that is no longer a usable git directory is renamed to `<name>.broken-<time>`, logged, and cloned
  again only when none of the paths in its `.git/worktrees/*/gitdir` files still exist. This check does not
  need working git commands. Stale entries do not prevent replacement. If the clone or its `.git` is a
  symlink, `.git` has a `commondir` entry, or the worktree metadata is unreadable or malformed, replacement
  is refused without following redirected metadata: live worktrees cannot safely be ruled out. The clone
  stays in place and no new worker starts. Delete a renamed copy once you have looked at it.
- Push credentials and the CI policy are still looked up by the live checkout's path, and cleanup removes the
  worktree from the clone.

Workers without a grant are still cut from the live checkout. With the sandbox off they can write its whole `.git`.
In the sandbox they can write only its data, not the config and hooks
([what stays read-only](#what-stays-read-only-in-git-and-claude)).

Only `docker-rw.sh sync` with exactly that one argument and a current `docker-sync` grant bundle gets the
additional writable mounts: the checkout's `.git` and working tree. Fetch needs to write git metadata;
fast-forward also needs working-tree directories, including the root, to create, delete and rename entries.
The grant file is re-read before each mount decision. Other wrappers, other commands, extra arguments and
grants without that bundle get no additional writable mounts. These mounts are never added to the worker itself.

The relay first asks git for ignored paths using
`git ls-files --others --ignored --exclude-standard --directory -z` with ambient git configuration disabled
and hooks and fsmonitor suppressed. It masks ignored files and whole ignored directories, without walking
their contents, so unreadable service data and backups do not prevent sync. A failed git query refuses sync.
The working-tree mount does not unmask secrets. The relay masks other existing checkout paths matching the shared
secret-file deny floor, plus `.env` and `.env.*`, without reading their contents or descending into secret
directories. Descendants-only denies also mask their directory roots.

Regular files that git tracks (`git ls-files -z`, same clean context, and a failed query also refuses sync) are
not masked, whatever their name: every clone already has their content, and a mask would make git report them
as modified. A secret directory that holds tracked files is walked, and everything in it except those tracked
files is masked. Symlinks with a secret-looking name stay masked even when tracked, and the mask covers the
link's target. If that target is a tracked file, git still sees it as modified.

Directory symlinks are masked
wholesale, including their resolved targets, because their external descendants cannot be classified by
the checkout walk. This can prevent sync from replacing a directory symlink. Configured sandbox hides
still apply last and always win; use `WORKER_SANDBOX_HIDE` for secret paths with other names.
Sync fails closed if it needs to replace a
masked file. Keep secrets untracked and outside versioned update paths. The wrapper's grant checks,
intent/result audit, hook suppression, required bubblewrap boundary and host networking are unchanged.

The fixture regression in `tests/test_codex.py` exercises real fetch and fast-forward, including root
rename and directory creation, inside the relay boundary. It also checks read-only mounts for other
wrappers and missing bundles, secret file masks and environment scrubbing. It needs bubblewrap and skips
when it is not installed. The first production proof remains a successful sync on a subsequent deploy ticket.

Ops measured **codex-cli 0.164.0** on 2026-12-14, using the pinned binary the broker launches
(`CODEX_VERIFIED_VERSION`, checked exactly before launch). To repeat the socket and relay probes without a
login or a live service, run:

```sh
CODEX_BIN=/path/to/pinned/codex WORKER_SANDBOX=off python3 tests/test_codex_probe.py
```

All 10 checks passed. With network off, `/run/systemd/journal/socket` and `/run/systemd/journal/dev-log`
refused connections (`PermissionError`). With network on, both connected, so the masks matter. With network
on behind the broker's masks, neither existed (`FileNotFoundError`). There was no `/dev/log` in any of the
three cases. A granted write went through the relay, and the real `logger` delivered its intent and result
lines.

The real-boundary regression uses `/usr/bin/logger` and a test-owned syslog receiver mounted at the journal
path inside bubblewrap, never the host journal. It checks delivery of intent and result, a refused write when
the receiver is gone, and no `/dev/log` or journal socket in the worker launch. It skips with a message when
bubblewrap is absent. This regression passed here, without needing a Codex binary.

#### Post-release check and rollback

Ops runs this once after release, before enabling the feature broadly:

1. Install bubblewrap and confirm the host permits its user/PID namespaces. Leave `WORKER_SANDBOX` as configured
   (including `off`): the granted Codex run requires its own boundary. Enable `EPH_WRITE_GRANTS_ENABLED=1` and
   `EPH_WRITE_GRANT_CODEX_ENABLED=1`, and use an infra test ticket created and assigned by trusted identities.
   Route it explicitly to Codex 0.164.0. Confirm the run has a grant, not `write:none`.
   Confirm its shell calls produce real Portcullis decision rows in the configured gate directory's
   `decisions.jsonl`, matched to the worktree and session. A turn with no rows is a failed canary even if its
   hooks/list and deny probes pass. The regression tests exercise the actual hook entry point across a required
   bubblewrap boundary with a test-owned decision hook; ops must still check the installed hook on the live canary.
2. Ask for exactly one harmless granted write: update only the description of a disposable, disabled test
   workflow with a unique canary marker through `mcp-rw.sh` and the `n8n-workflow-edit` bundle. Identify the
   test workflow and the exact field/value in the ticket first. Do not activate it, deploy anything, or use a
   production workflow. Use the installed wrapper's documented update call, not an ungranted tracker write.
3. Read the description back with the read-only wrapper. In the test ticket's closing **mcp-rw audit** summary
   (or the configured `EPH_WRITE_AUDIT_TAGS` heading), expect the wrapper's intent line before the update and
   its result line with successful return code after it. Both must identify this ticket or its grant nonce
   and this single call. Check the journal under the same configured tags if either is missing. Missing intent,
   missing result, or a nonzero return code is a failed canary, not a reason to retry the write blindly.
4. Roll back by setting `EPH_WRITE_GRANT_CODEX_ENABLED=0` and reloading settings (or restarting for an environment
   change). New granted Codex launches again refuse or use the configured Claude fallback. This does not cancel
   a write already running: let the canary finish or stop the run and check its result before any retry.

To route granted tickets from a Codex row to Claude Code automatically, set
`EPH_WRITE_GRANT_CODEX_FALLBACK` to a JSON row spec, for example
`{"adapter":"cc","backend":"claude","model_pin":"sonnet"}`. It uses the routing-overrides row field
names: `adapter` must be `cc`; optional `backend` and `model_pin` accept the same backend/model names.
Omitting `backend` selects native Claude; omitting `model_pin` keeps the resolved
model when it is a Claude one, and otherwise takes the default Claude model, never the name of a Codex model. No other row
fields are accepted, so the fallback cannot change the ticket's repo, capability or prompt.
The broker decides the grant from fetched ticket provenance before model/harness selection and logs
each reroute with the ticket key. Ticket model/harness labels and operator choices still win over this
fallback, subject to existing trust checks and row/repo pins. An explicit Codex selection still gets the
refusal note; pins are never bypassed. The setting can be reloaded through `broker.yaml` `settings`.

The fallback applies only while `EPH_WRITE_GRANT_CODEX_ENABLED` is off.
Unset or empty keeps today's refusal. An invalid environment value logs an error and keeps that refusal
too; a rejected settings reload keeps the last-good settings.
Audit failures remain fail-closed. Ungranted tickets keep their selected harness, and
`EPH_WRITE_GRANTS_ENABLED` still defaults off. No `mcp-rw` permission or audit requirement is relaxed.

MR note iteration is separately opt-in through `MR_NOTE_AUTHOR_ALLOWLIST` (empty means off), behind the same
GitLab webhook token check. Only new, non-system notes on open, same-project broker MRs under
`CD_WORKER_BRANCH_PREFIX` and `eph/` qualify. The broker's own `broker-run:` notes are ignored even if its
username is allowlisted. Each distinct accepted note consumes one of `MR_ITERATION_MAX` slots (default 3);
delivery retries do not. The broker journal persists these receipts and the cap across restarts. Without
durable state they last only for the process lifetime.

Note text is fenced with the existing untrusted-comment delimiter, with delimiter look-alikes neutralized.
It cannot choose a repo, branch, runner or capability. The operator-owned GitLab project map chooses the
local repo; authenticated MR metadata chooses the branch and pins the cut SHA. The worker stays cred-free.
`publish_iteration` refuses main/non-broker branches, fetches the existing feature branch, checks ancestry
and leases the push to that exact fetched tip. Deletion or any ref movement between fetch and push is
refused, not recreated, rebased or overwritten. The ancestry check still requires a fast-forward. The existing
MR receives a marked summary and a fresh review of the new SHA, not a new MR or an automatic merge.

## What a worker gets

Every worker gets these, whichever harness runs it ([adapters.md](adapters.md)).

- A fresh git worktree, with root `CLAUDE.md`, `AGENTS.md` and `*-AGENT.md` removed so repo instructions
  can't steer it. If one is a symlink to a tracked `.md` file, that file is removed too.
  Hidden tracked paths are marked skip-worktree in that worktree's index, so `git commit -a` and `git add -A` do not record their removal. Code MR publication also refuses committed root-charter
  deletions before pushing or opening the MR, including earlier fix-round changes when the target ref is
  available locally. This conservative guard does not infer permission from ticket prose: intentional charter
  deletions need a human-controlled publication path. `WORKER_KEEP_REPO_INSTRUCTIONS=1` leaves the files in place
  ([prompts.md](prompts.md#charter-free-worktrees)).
- The signed prompt, checked before every start against `approved-prompts.json`, or against `approved-own-prompts.json` for
  [instructions written on the Settings page](prompts.md#instructions-written-on-the-page). The text that is checked is the text
  that is used, the file is read once. No request can sign: that takes `eph-broker sign` in a terminal on the host.
- An environment with the broker's secrets removed (`scrub_worker_env` in `adapters/cc.py`).
- A tool grant built from its row's `capability`. The allow and deny lists live in `adapters/cc.py`, and both
  harnesses enforce the same lists. A deny entry always wins.

### OS boundary (on by default)

`sandbox.py` wraps Claude Code, hermes and Codex launches in bubblewrap. `WORKER_SANDBOX` is `bwrap` by default;
`off` is the only opt-out, except granted Codex runs and their write relays always require the boundary.
An unknown value or missing `bwrap` in an enabled or required boundary fails closed, and every launch checks
again. Install the `bubblewrap` package (an RPM requirement). Namespace/mount failures fail the worker; there
is no unsandboxed retry. Hosts must permit bubblewrap user/PID namespaces.

The wrapper read-only binds `/`, read-write binds the worktree and the data parts of its base repo's common
`.git` directory ([below](#what-stays-read-only-in-git-and-claude)), uses a new PID namespace with a fresh `/proc`, a
private `/dev` and `/tmp`, and dies with its parent. Only broker-created per-worker scratch and the harness's state
are additionally writable: Claude Code's existing `~/.claude` and `~/.claude.json` (login/session state is
deliberately kept), or the private hermes/Codex home. When mid-turn steering is enabled, Claude Code and Codex also
get a writable bind of **only their subject's delivery directory** (inbox and delivery log), created before launch.
Neither the steer root, other subjects' inboxes nor the events/state directory is made writable. This works with the
default private `/tmp` too. The common git directory is snapshotted before the first turn, never re-resolved from a
worker-edited pointer.

Workers granted MCP bridges (including the recall-only helper and classifier-judged bridge calls) also get
a private per-run SSH ControlPath directory, reused across warm turns and removed at teardown. The managed
SSH launcher overrides the host ControlPath so it never connects to the broker's existing multiplexing socket.
Only that directory is writable, not `~/.ssh` or the launcher directory. The launcher, SSH config, configured
identity/known-hosts files and resolver files are bound read-only. Set `WORKER_MCP_SSH_CONFIG`,
`WORKER_MCP_SSH_FILES` and `WORKER_MCP_RESOLVER_FILES` for your installation; no bridge hostname or account
is built in. List any custom identities, certificates and SSH Include files explicitly, not their directories.
File sources are resolved on the host before launch. Outside `/tmp`, binds use the resolved destination so
symlinked `/etc` files work with bubblewrap. Configured names under the private `/tmp` are restored as regular
read-only file binds with fresh parent directories, without replaying symlink hops or exposing other host
temporary files. Hiding a resolved source also hides any restored configured name.
Env files and broker configuration cannot be added through these binds. Hides still win over every bind.
Bubblewrap continues to share host networking; Codex's inner sandbox also enables networking and permits
the private ControlPath directory for these grants. Workers without a bridge grant keep their existing mounts
and network policy.

`~/.git-credentials`, `~/.config/eph-broker`, `/etc/eph-broker` (the conventional secret env-file directory),
the directories containing `BROKER_SITE_ENV` and
`BROKER_CONFIG` (including their default locations), and the [access rules](#access-rules) with their copy and log are
hidden. Directories get empty tmpfs mounts; files get
read-only `/dev/null` mounts, since tmpfs cannot mount on a regular file. Symlink targets are masked too,
including env/config file symlinks whose targets lie outside their hidden parent directories.
Missing paths are skipped, with no host placeholder files created.

Set `WORKER_SANDBOX_EXTRA_RO` for explicit read-only binds and `WORKER_SANDBOX_HIDE` for additional secret
paths (colon-separated absolute paths, `~` accepted). Hides are applied last and always win. Extra read-only
binds cannot restore the host's `/proc` or `/dev`. The root path and relative paths are refused. If your
systemd `EnvironmentFile=` is outside these directories, you **must** list its directory in `WORKER_SANDBOX_HIDE`;
the broker cannot infer systemd's source from inherited environment variables. Also hide sibling bot env files,
alternate credential stores and any other sensitive paths: this is a denylist of reads, not an allowlist.

Files and directories on the secret-file list (`_SECRET_FILE_GLOBS` in `adapters/cc.py` plus
`EXTRA_SECRET_FILE_GLOBS`) are hidden too: `~/.ssh`, `~/.netrc`, `~/.npmrc`, `*.env` and the rest. A `**` glob covers
the whole disk, which can't be searched on every launch, so the search goes four directory levels deep in the
broker user's home, in the checkout the worktree was cut from, and in each directory of
`WORKER_SANDBOX_SECRET_ROOTS`. **List the directories that hold your bots' env files there**: outside the searched
places, and deeper, only the harness's own deny rules apply. Not hidden: anything in the worktree itself or in other
workers' checkouts, the Claude login file for a Claude Code worker, and the bus identity file the worker's row
grants. The SSH files named above are put back one by one into the hidden `~/.ssh`, so list every file your SSH
config includes. A link named like a secret that leads to a directory is left alone unless the list names it as a
directory.

A folder in the searched places that the broker's account can enter but not list (mode `0311`, or an ACL like it) is
hidden whole: a file in it still opens by its name, and the search can't tell which are secret. The bus identity file
the row grants is put back into it, unless its real file is under a path that is always hidden. If the folder holds
something else the launch mounts, such as the worktree, its base repo or a `WORKER_SANDBOX_EXTRA_RO` path, the worker
doesn't start, and the error names the folder. Give the account read permission on it then.

#### MCP configs and the files a server needs

An MCP config file may stay in a hidden folder, where the default paths put it. For each sandboxed turn the broker
copies the files that the launch passes with `--mcp-config` into the run's private temp folder (mode `0600`) and
passes the copy's path. The hidden folder stays hidden, and the copy is removed with the run. The harness's
secret-file rules keep the model's file tools away from the copy, and other workers don't see the run's folder.

A local MCP server runs inside the worker's sandbox, so the same mounts hold for it: the disk is read-only, and files
on the secret-file list are empty. A server that reads a client secret and saves refreshed logins needs both named in
`WORKER_MCP_SERVER_PATHS`, by row:

```sh
WORKER_MCP_SERVER_PATHS={"inbox": {"read": ["/srv/mail-login/client.json"], "write": ["/srv/mail-login/accounts"]}}
```

- Use the paths that the server's own `env` names, `GOOGLE_CLIENT_SECRET_PATH` and `GOOGLE_MCP_CREDENTIALS_DIR` for
  example. Name a folder that holds nothing else.
- Hides win here too, so a path below `~/.config/eph-broker` is refused. Move the login out of it and change the
  server's `env`.
- The worker shares the server's sandbox. A command it is allowed to run can read these files as well, so list only
  what the server needs.
- The broker can't tell that a folder needs to be writable. If you leave it out, the server starts, but the login it
  refreshes is not saved.

When the broker starts, it checks for every enabled row that the harness binary, the MCP config files and the paths
an MCP server's entry names are there and visible in the sandbox. Each problem is one log line that starts with
`sandbox: row`, with the setting and the path. That row refuses its launches with the same text until it is fixed;
the others keep working. A path in a server's `args` or `env` that doesn't exist is not reported, and neither is a
missing or hidden chat identity file (`*_ZBUS_ENV`): the worker starts without it. The check runs before the broker
listens, and one more line says how long it took:
`sandbox: startup check of 9 rows took 1.2 s, 5000 directories searched`. The rows share one
search for secret-named files there. Every launch searches again, so a file created later is hidden as well.

#### What stays read-only in .git and ~/.claude

A worker needs to commit, but anything it plants in the shared `.git` would later run as the broker. In the
sandbox that directory is a private, empty one with the real entries mounted into it. `objects`, `refs`, `logs`
(and `reftable`, `lfs`, `rr-cache` if present) and the worktree's own directory are writable. Everything else is
read-only: `config`, `hooks`, `info`, `packed-refs`, the other worktrees. So are the worktree's pointer files
(`.git`, `gitdir`, `commondir`) and its `config.worktree`. New files a worker creates at the top of `.git` vanish
with the sandbox. This also holds when `git config` replaces the file on the host during a turn. Two effects:

- The broker creates an empty `packed-refs` in a base repo that has none.
- If git on the host packs the refs during a turn, that worker can no longer resolve the packed names until its
  next turn. Its commits are not affected.

A row that works in a live checkout (the chat rows) has no separate worktree directory, so the top of `.git` stays
writable there and `config`, `config.worktree`, `hooks`, `info`, `worktrees` and `modules` are bound read-only over it.
Each submodule's git directory below `modules` is writable again, with the same names in it read-only, so a worker can
commit in a submodule but not add one, and it can't add a worktree. Missing ones are created empty. `worktrees` also
gets a locked entry named `eph-broker-keep`, because git deletes that directory when it is empty; leave it there. A
symlink among them, or a `commondir` file, refuses the launch. If your git template links `.git/hooks` to a shared
directory, set `core.hooksPath` to that directory in each live checkout: git then ignores `.git/hooks`, and the launch
is allowed. A submodule or a `--separate-git-dir` checkout can't be the live checkout itself: the launch is refused
with that reason.

In `~/.claude`, `settings.json`, `settings.local.json`, `hooks`, `plugins`, `skills`, `agents` and `commands` are
read-only; the login file and session state stay writable. The broker creates the missing ones, empty, because a
file that isn't there can't be protected. If one of them is a symlink the launch is refused, naming it. Files in them
that are on the secret-file list are hidden, down to the search depth above.

What this does not cover:

- For `~/.claude` and live checkouts, a protected file that somebody on the host replaces during a turn loses its
  protection for the rest of that turn. That is how the kernel treats a mounted file that is renamed over.
- `~/.claude.json` holds login state and MCP servers in one file and stays writable.
- `~/.claude/CLAUDE.md` stays writable. A worker could put instructions there that the same user's later Claude Code
  sessions read.
- A script elsewhere in `~/.claude` that your settings run, a status line for example, stays writable. Keep it in
  `hooks`, or list it in `WORKER_SANDBOX_EXTRA_RO`.
- A worker in a live checkout could create `.git/commondir`. The broker refuses the next launch there, but a
  person's git in that checkout would follow it.
- A submodule's `.git` pointer file lies in the working tree and stays writable, so a worker can point it at a git
  directory of its own.
- A secret file that is deleted in the moment between the search and the start of bubblewrap fails that launch. The
  checkouts the broker has cut since it started are never searched, so they can't cause it.

#### Turning the sandbox on: the canary

If you ran with `WORKER_SANDBOX=off`, check one real worker of each harness you use before you remove it, and of the
general and the mail row too, not just code: only those load an MCP config file. The tests cover the mounts, not a
model turn or a real MCP server.

**Granted Codex writes get the new masks as soon as you upgrade**, also with `WORKER_SANDBOX=off`, because those runs
and their write relays always use the sandbox. If you use them, do step 2 right after the upgrade. On the broker's
host:

1. Run `python3 tests/test_sandbox.py -v`. No test may skip.
2. If `EPH_WRITE_GRANT_CODEX_ENABLED` is on, make one harmless granted write through each write wrapper
   ([how](#post-release-check-and-rollback)). If granted tickets run on Claude Code, do the same there after step 3:
   the sandbox moves those writes [into the relay](#granted-writes-on-claude-code). A wrapper that reads its login from a file on the secret-file list, in
   a searched place, now finds it empty. Move that file out of the searched places.
3. While nothing else is running, restart the broker with `WORKER_SANDBOX=bwrap`. Look for log lines that start with
   `sandbox: row` and fix what they name. A launch that is refused names the path too.
4. Give it a small code ticket. Check that the worker logs in, runs its tests, commits, and that the merge request
   opens. Check that your hooks and exec gate recorded its calls.
5. Give the general row a small ticket whose answer needs a tool of its MCP server, if its config names one.
6. If you use the mail rows, let one run on a test mail for each account. Check that it read the mailbox, and after
   the login's next refresh that the file in the server's login folder is newer
   ([settings](#mcp-configs-and-the-files-a-server-needs)).
7. Comment on the ticket while the worker is still warm. It has to resume the same session.
8. Stop a running worker and check that no process of it is left.
9. Check that the Claude login still works after its next token refresh.

Set `WORKER_SANDBOX=off` again to go back. That does not turn off the masks for granted Codex writes; for those, set
`EPH_WRITE_GRANT_CODEX_ENABLED=0`.

#### Hidden paths and deny lists

Keep secret directories separate from code and runtime homes: hiding a parent hides those children too. Knobs are trusted operator configuration, never ticket input; restart after changes.
With `WORKER_SANDBOX=off`, only granted Codex runs and their write relays require this boundary. Ungranted
workers and granted Claude Code workers remain unwrapped, running as the same user, and are not covered by
the masks.

**Hide the Docker socket and the user's systemd sockets from workers.** A read-only mount does not stop a process from
connecting to a socket. Through a visible Docker socket (`/run/docker.sock`), or the sockets in `/run/user/<uid>`, a
sandboxed worker can have a process started outside the sandbox, with none of its limits. If the broker's user may use
them, put both on the worker's hide list, with the numeric user id:

```sh
WORKER_SANDBOX_HIDE=/run/docker.sock:/run/user/1000
```

A write wrapper that needs one of them gets it back through
[settings of its own](#separate-settings-for-write-relays).

The built-in list of secret files goes by common names (env files, SSH keys and similar). If your site keeps a
key under another name, add it with `EXTRA_SECRET_FILE_GLOBS` ([settings.md](settings.md#process-and-files)).
On Claude Code that covers the file tools, not every shell command. The sandbox hides matching files in the places
it searches; hide one that lies elsewhere with `WORKER_SANDBOX_HIDE`.

The deny lists (`_READ_DENIED`, `_WRITE_DENIED`, `_CODE_DENIED`, `_GENERAL_DENIED`) cover reading secret files,
writing under `.git`, `git push` and other ref or remote changes, and destructive shell commands. A site can take
whole commands off with `WORKER_COMMANDS_UNBLOCKED` ([configuration.md](configuration.md#unblocking-a-command)) and
declare harmless files with `EPH_GATE_NONSECRET_PATHS` ([hermes.md](hermes.md#non-secret-filename-exceptions)). The code
worker's only shell access is its test runner, chosen from a fixed table by key, never a command from the
ticket. The `npm` runner can download packages with `npm ci --ignore-scripts`, or regenerate lockfiles with
`npm install --package-lock-only --ignore-scripts` / `npm audit fix --package-lock-only --ignore-scripts`.
These are exact grants with no extra arguments or `--force`; install lifecycle scripts are disabled.
Registry access and repo `.npmrc` still apply, and `npm test` runs repo-owned code, so use this runner
only for repos you trust. Its cache uses private per-worktree scratch, not the broker's home cache.

### With the Claude Code harness

- The signed prompt is the entire system prompt (`--system-prompt`, which replaces Claude Code's default).
- No user or project Claude Code settings (`--setting-sources ''`). The general worker is the exception and
  loads user-level settings by default (`GENERAL_SETTING_SOURCES=user`).
- The allowlist and the deny list are passed as `--allowedTools` and `--disallowedTools`.
- The general worker explicitly allows only the script named by `WORKER_READ_WRAPPER`, and nothing when that is
  unset (the default). A code worker gets the same rule only when the gate hook doesn't judge its commands; with the
  hook judging every call there is no explicit rule for the script, and the gate decides. The broker can't check
  what the script does, so it has to refuse writes itself. A path, a shell, a command runner (`npm`, `uv`) or a
  command on the deny list is refused as a value. On native Claude the general worker runs in Claude Code's `auto`
  permission mode, where a classifier judges other actions, with the deny list on top. On a
  non-Anthropic backend that classifier doesn't work, so the worker runs with `--dangerously-skip-permissions`
  and the same grants and deny list. Treat a general worker
  on another backend as having shell access, and see the residual below.
- The general worker loads only the MCP config named by `GENERAL_MCP_CONFIG` (`--strict-mcp-config`), and
  refuses to start without it.

### With the hermes harness

Details are in [hermes.md](hermes.md); the security-relevant parts are these.

- The signed prompt goes in as hermes' `agent.system_prompt`, but hermes adds its own identity and tool text
  before it and a runtime block after it. Unlike Claude Code, the model sees some text you didn't sign.
- `--ignore-rules` skips `AGENTS.md`, `CLAUDE.md`, `.cursorrules`, `SOUL.md` and hermes' memory, and each worker
  gets a private `HERMES_HOME` that is swept down to its session store and logs before every turn.
- hermes grants tools by toolset only, so every call goes through the broker's `eph-gate` plugin
  (`adapters/hermes_gate/`). It applies the same allow and deny lists from `adapters/cc.py`, plus its own hard
  denies: worktree confinement, git options that read files, the secret floor and `.git` writes. A pre-flight
  probe proves the gate is loaded before each turn, and a sentinel proves it ran; if either fails, the turn is
  refused or its result thrown away.
- The general worker goes through the gate's floors and then your exec gate ([hermes.md](hermes.md#plugging-in-your-own-exec-gate-general-worker-only)).
  No gate configured, a timeout or any unclear answer means deny. The Portcullis provider keeps one shared state
  directory, so more than one general worker on hermes at a time isn't supported with it. The general worker only reaches hermes through a `hermes`
  ticket label.
- Only `mr-review` (read-only), `write`, `code` (with `CODE_NONCLAUDE_OK=1`) and `general` run on hermes. Every
  other capability is refused, as is a native Claude backend.
- The hermes interpreter is checked before every turn for editable-install or relative `sys.path` entries that a
  file in the worktree could shadow.

## What goes out

Only the broker publishes. Before a push it resolves the remote URL and refuses unless it's `https://` on a
host (and port, if not 443) in `BROKER_PUSH_HOSTS`, and it refuses if repo-local `insteadOf` or `pushInsteadOf` rules would rewrite
that URL again. Code and general workers are pushed to a fresh `eph/...` branch, and an assertion in
`worktree.publish_mr` stops any push to the MR's target branch. MRs are opened with `GITLAB_MR_TOKEN`; the
worker never sees it. GitLab runs quick actions such as `/merge` or `/approve` that start a line in a note or
description, as the token's user, so every body the broker sends to GitLab gets a zero-width space before a
line-leading `/` (`gitlab_mr._api`). Worker and reviewer text can't trigger one. An `@` that starts a mention
gets one too, so it can't ping anyone, and a worker summary posted on an issue or quoted in an MR has its
references broken, so it can't link or close other issues. The worker's commit messages are left as they are:
a `Fixes #7` in one still closes that issue when you merge the MR, so read them as part of the review.

Three paths go further, and all three are off unless you set them up:

- The optional CD module (`CD_ENABLED=1`) can merge a reviewed MR in an allowlisted repo after re-checking it
  against what the reviewer saw ([cd-deploy-paths.md](cd-deploy-paths.md)).
- `AUTO_MERGE_REPOS` merges a worker MR in a listed repo once its pipeline is green, **with no reviewer verdict
  and no tier check**. It's independent of `CD_ENABLED` and meant for content-only repos such as a docs wiki,
  where the pipeline is the check. Only list a repo where you'd accept any change a worker makes
  ([cd-deploy-paths.md](cd-deploy-paths.md#auto-merge-without-a-reviewer-auto_merge_repos)).
- The `write` capability, built for a docs wiki and not used by any shipped class, pushes the worker's commit
  straight to its row's `publish_ref`.

The broker's own git calls inside worker worktrees ignore global and system git config, disable hooks and
fsmonitor, skip external diff and textconv drivers, and stop if the worktree's `.git` pointer has changed
since it was created.


## Where it leaks

For evaluation, prefer the [non-root Docker preview](docker.md), which mounts no host credentials.
It uses host networking and is not a worker sandbox. A worker-enabled deployment should use a dedicated
account with only the repo and login state it needs. Putting the whole broker in a container limits host
filesystem exposure, but does not separate workers from credentials mounted into that same container.

Workers still run as the same OS user as the broker. With `WORKER_SANDBOX=off`, any shell access can read that
user's secret files and `/proc/<broker-pid>/environ`; harness tool grants alone are not an OS boundary.
With bubblewrap on, hidden files and the broker process are inaccessible, but other host-readable files remain
readable. Git config and hooks are read-only, with the limits listed
[above](#what-stays-read-only-in-git-and-claude).
Egress is unrestricted: the worker can contact network services (including host services), and a read-only bind
does not stop connections to visible Unix sockets. Hide sensitive socket paths too. Model login credentials
intentionally accessible to the harness are not broker credentials and are not protected from that worker.

A separate worker uid/container with a filesystem and network allowlist remains stronger isolation.
[security-residual-same-uid.md](security-residual-same-uid.md) details the planted-config risk, opt-out exposure,
git hardening and HMAC rollout.

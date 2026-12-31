# Configuration reference

Settings are environment variables, and most of them can also live in a file. Code defaults are empty, and most
features stay off (fail closed) until you set them. [settings.md](settings.md) lists every variable the code
reads.

## Files you'll touch

| File | What it's for | Do you need it? |
|---|---|---|
| `config/site.conf` | Settings, one `KEY=VALUE` per line ([below](#the-settings-file)). Start from `config/site.example.conf`. | Yes. The quick start only uses this. |
| `config/provenance.json` | Which accounts are bots, so their edits don't start work ([below](#who-counts-as-an-agent)). | Yes. The broker won't start without it. |
| The broker's environment file, e.g. `/etc/eph-broker/eph-broker.env` | [Secrets](#secrets). Never in `site.conf`. | Yes |
| `approved-prompts.json` | The hashes of prompts you've signed ([prompts.md](prompts.md)). | Ships filled in for the shipped prompts. |
| `~/.git-credentials` of the broker's user | Push credentials ([repo-push-cred.md](repo-push-cred.md)). | For any MR |
| `~/.config/eph-broker/general-mcp.json` | The general worker's MCP servers ([below](#the-general-worker)). | For the general worker |
| `config/constraints.json`, `config/windows.json` | [Limits and batching](#limits-and-batching). | No, the defaults are fine. |
| `config/routes.json` | Your own agent types ([routes.md](routes.md)). | No |
| `config/repo-companions.json` | Read-only source dependencies per code repo ([below](#companion-source-repositories)). Start from `config/repo-companions.example.json`. | No |
| `BROKER_MCP_SH`, a script you write | Reading and commenting on tracker tickets ([tracker-script.md](tracker-script.md)). | For tracker tickets |
| `FLEET_MODEL_SH`, `SPAWN_MODELS_JSON` | Which model and backend a worker runs on ([below](#models-and-backends)). | No |
| `config/broker.yaml` or `config/broker.json` | All the config above in one file, as an alternative ([below](#the-config-file)). | No |
| `config/settings.json` | What the Settings page saves. It wins over the files above ([below](#the-settings-page-and-its-file)). | No |

## Companion source repositories

Use `config/repo-companions.json` (or `REPO_COMPANIONS_FILE`, an operator-owned JSON path) when a code
repo's tests need sources from another repo. For example:

```json
{"example/widget-site": [{"repo": "example/widget-core", "ref": "main", "as": "core",
                          "test_env": {"PORTCULLIS_SRC": "src"}}]}
```

Keys and `repo` values are full catalog namespace/repo names. `as` is a unique lowercase snake_case
name within that list; it becomes `.companions/core` and `COMPANION_CORE`. `ref` is a branch, tag or
commit SHA. Configure the repo catalog and its local mappings even if repo inference is disabled;
denied, archived or unknown companions are refused. The broker uses catalog origin/clone URLs and its own
fetch credentials, never worker credentials or ticket-supplied URLs.

If the repo's tests find the companion's source through the `PORTCULLIS_SRC` variable, the optional
`test_env: {"PORTCULLIS_SRC": "src"}` sets it to `<worktree>/.companions/core/src`. This is the only reviewed `test_env` name; arbitrary
runtime or loader variables are refused. Values must be relative directory paths within that companion,
without `.` or `..` components or escaping symlinks. Duplicate bindings across companions are refused.
The binding reaches the worker and test shells on all harnesses, including warm turns, so the worker runs
`./run-tests.sh` without an env prefix or a global `EPH_GATE_TEST_ENV_ALLOW` change. On hermes and Codex,
an explicit `PORTCULLIS_SRC=<literal path from the brief> ./run-tests.sh` is also allowed, but only for
that pinned value and the granted test runner. Read-root, secret-file and companion write denies still apply.
Use `ref: "main"` for core main, or set `ref` to a reviewed ticket's core commit SHA in this operator-owned
row before the cut. Tickets cannot supply arbitrary checkouts. The brief and run record retain the resolved
SHA; include it and the suite summary in the MR so reviewers can identify the tested core.

The file is re-read on each code worktree cut, not on warm forwards. An absent default file disables
companions. An explicitly named missing file, invalid configuration, checkout failure or an existing
`.companions` entry refuses that run rather than using stale sources. Each ref is shallow-fetched once,
detached at its resolved SHA, stripped of git metadata and made read-only. There is no submodule fetch.
See [worker-runtime.md](worker-runtime.md#companion-sources) for worker access and provenance.

## Infrastructure live-write grants

`EPH_WRITE_GRANTS_ENABLED` stays **off by default**. When enabled, the infrastructure rows still require
trusted ticket creator/assigner provenance, honor `write:none`, and use the existing grant expiry
(`EPH_WRITE_GRANT_TTL_S`, default `3600`). The following comma lists configure the write surface without
changing those checks:

| Variable | Default | Meaning |
|---|---|---|
| `EPH_WRITE_BUNDLES` | none | Bundles written into new grant files: the names your own write wrapper checks. |
| `EPH_WRITE_WRAPPERS` | `mcp-rw.sh` | Bare script names allowed only when the code route has a write grant. Absolute/path forms remain denied, including the original `mcp-rw.sh` and raw `mcp.sh` gateways. |
| `EPH_WRITE_AUDIT_TAGS` | `mcp-rw` | Journal tags queried together for the closing comment. Only this ticket's nonce/id matches are included, with one shared 50-line cap. |

Unset means use the default. Set lists replace defaults, trim whitespace, ignore empty entries and remove
duplicates. An explicitly empty value selects no bundles, wrappers or audit tags respectively. Empty audit
tags never cause an unfiltered journal read. Wrapper names may contain only ASCII letters, digits, `_`, `.`,
and `-`, and must start with a letter, digit or `_`; paths, shell syntax and wildcards are rejected. An invalid
wrapper list logs an error and grants no write wrappers. Removing `mcp-rw.sh` from the list does not remove
its deny-floor protection. Names that collide with independent deny-floor commands (for example `mcp.sh`,
`sudo`, `git` or `bash`) reject the whole override, log the reason and use the default `mcp-rw.sh` list.
A write grant never lifts an independent deny. Wrappers themselves must enforce the grant's bundles and expiry; configuring a
name does not install a script or credentials.

For example, in your broker environment or `config/site.conf`:

```ini
EPH_WRITE_BUNDLES=grafana-edit,docker-cycle
EPH_WRITE_WRAPPERS=mcp-rw.sh,docker-rw.sh
EPH_WRITE_AUDIT_TAGS=mcp-rw,docker-rw
```

Restart after changing these settings. Wrapper permission floors are snapshotted at startup; bundles and
audit tags are read when used. These knobs are not hot-reload settings. This example does not turn on the
master flag or authorize any new creator/assigner.

### Naming extra wrappers in the infra prompts

A worker only uses a wrapper its prompt tells it about. The infra prompts (`infra/general` and
`infra/stack-proposer`) describe `mcp-rw.sh` for the MCP bundles and list every other granted wrapper with a
usage line you supply. Give each extra wrapper in `EPH_WRITE_WRAPPERS` an entry in `EPH_WRITE_WRAPPER_USAGE`,
a JSON object keyed by wrapper name:

```ini
EPH_WRITE_WRAPPER_USAGE='{"docker-rw.sh": {"usage": "`docker-rw.sh restart <stack> <service>` or `docker-rw.sh apply <stack> <service>`", "bundles": ["docker-cycle"]}}'
```

- `usage` is required: one line, at most 300 characters, shown to the worker as written.
- `bundles` is optional: the bundles this wrapper owns. The prompt lists the ones also in
  `EPH_WRITE_BUNDLES`. If none of them are, the wrapper is not offered at all.

The prompts are rendered and signed ahead of time, so these settings are read by
`python3 tools/render-prompts.py`, not at worker start. After changing `EPH_WRITE_WRAPPERS`,
`EPH_WRITE_WRAPPER_USAGE` or `EPH_WRITE_BUNDLES`, re-render in the deployment's config and re-sign the two infra
prompts ([prompts.md](prompts.md)). The render refuses, naming the problem, when a granted wrapper has no usage
line, the usage value is malformed, or `mcp-rw.sh` is not a granted wrapper (for example an invalid
`EPH_WRITE_WRAPPERS`). To drop `mcp-rw.sh`, override the infra modules under `modules/site/` instead. With the
defaults (only `mcp-rw.sh`) the prompts render exactly as shipped. In every case a wrapper is still offered only
when the worker's brief carries a `write_grant`, and the tool grant allows it only then.

## The config file

Paths below use the source checkout layout. The RPM service instead uses `BROKER_CONFIG_DIR=/etc/eph-broker`:
replace `config/` with that directory. Signed prompts and `approved-prompts.json` remain release content next
to `app.py`; site config does not shadow them. Set `PROMPTS_DIR` and/or `APPROVED_PROMPTS` explicitly for
[custom prompt overrides](prompts.md). Individual path settings take precedence.
See [installation](install.md) for first-upgrade migration and permissions.

The config file is optional. Without it the broker reads `config/site.conf` and the json files in `config/`, which
is all the quick start needs. `config/broker.yaml` (start from `config/broker.example.yaml`, which starts the
broker as is), or any file named by `BROKER_CONFIG`, gathers them into one file. When `BROKER_CONFIG` is unset,
the broker uses `config/broker.yaml` if it exists, otherwise `config/broker.json` if it exists. If neither exists,
it uses the separate files as before. An existing invalid YAML file is never bypassed for JSON. A YAML file needs PyYAML
(`python3-pyyaml`); a path ending in `.json` is read as JSON and needs nothing extra. An explicit path that doesn't
exist stops the broker, and so does an unknown section, a repeated key or a parse error.

| Section | What it is | Replaces |
|---|---|---|
| `settings` | The environment settings below, as `NAME: value`. Strings, numbers or `true`/`false` (`true` becomes `1`). | `config/site.conf` |
| `routes` | Your own agent types, a list of rows ([routes.md](routes.md)) | `config/routes.json` |
| `capabilities` | Your own capabilities: a built-in base plus extra allow and deny rules ([routes.md](routes.md#site-capabilities)) | (new) |
| `hold_labels` | Labels that hold assigned Vikunja tickets, default `["blocked"]`; `[]` disables holds ([below](#hold-labels)) | (new) |
| `constraints`, `windows` | [Limits and batching](#limits-and-batching) | `config/constraints.json`, `config/windows.json` |
| `provenance` | [Who counts as an agent](#who-counts-as-an-agent) | `config/provenance.json` |
| `inbox-accounts`, `zulip-wake`, `cd-tier`, `deploy-paths`, `pool-vikunja-ids` | The content of that json file, as is | `config/<name>.json` |

Which value wins:

- At startup the real environment (systemd drop-ins, tests) wins over `settings`, and `settings` win over `site.conf`.
- A section wins over its json file; the broker logs that the file is ignored.
- An explicit path variable (`ROUTES_PATH`, `BROKER_PROVENANCE_PATH`, `BROKER_INBOX_ACCOUNTS`) wins over the section.

`settings` runtime policy, `constraints`, `model_denylist`, `windows`, `zulip-wake`, `cd-tier`, `deploy-paths`
and `pool-vikunja-ids` are applied on `SIGHUP`. Runtime settings in the file then win over startup defaults,
including environment values. Bad settings/constraints keep their last good applied values (logged).
Paths, ports, identities and other bootstrap definitions still require restart. The classification inventory
is in [settings.md](settings.md#runtime-settings-and-reload-inventory). The section table is in
[operations.md](operations.md#reloading-config). Quote dates and times (`"2026-10-18"`): YAML reads them as dates, and the
broker only takes strings, numbers, true/false, lists and mappings. Never put secrets in it, see
[Secrets](#secrets).

## Hold labels

An assignee is the owner, even when work is waiting on another merge. Keep the ticket assigned and add
`blocked` to hold broker dispatch. Top-level `hold_labels` in `broker.yaml` or `broker.json` defaults to
`["blocked"]`. Use another list of exact, case-insensitive label names or positive integer label ids,
or `[]` to disable this gate. Invalid lists stop startup. Restart after changing this policy.

The gate applies to Vikunja intake before routing, including interactive workers. Repeated held snapshots
log `hold: ... held by hold_labels` once per hold interval (remembered across restarts with a durable
journal), without a worker or MR. A hold added during debounce removes the pending launch. It does not
cancel an already-running worker. Maintenance drain, admission rules and completion dedup still apply.
Existing provenance `handoff_parked_labels` remain a separate agent-echo restriction.

Send `task.updated` when labels change, with the ticket's current `assignees` and `labels`, including an
explicit empty list when the last label is removed. A missing label snapshot cannot release a known hold.
Removing the last matching hold label uses the normal assignment/coalescer path, not a separate launcher.
The bundled n8n tap sends label names. For id matching, your tap must also send `label_ids: [123]`, or
full label objects in `labels` with `id` and `title`; names are sufficient with the bundled tap.

The broker checks the label once more on the ticket it reads right before a start, by name only: a label id
in `hold_labels` is matched on events, not there. `/rerun` refuses a ticket that has a hold label (409).

## The settings file

`site_env.py` also loads `config/site.conf` (start from `config/site.example.conf`), or any file named by
`BROKER_SITE_ENV`; an explicit path that doesn't exist stops the broker. You can keep using it, or move its lines
into `settings`.

The file used to be called `config/site.env`. The old name is still read when `config/site.conf` doesn't exist, so
an existing install needs no migration step. To move over, rename the file. If both exist, `site.conf` wins and
startup logs a warning that `site.env` is ignored. The new name keeps tooling that treats `*.env` files as secrets
from refusing to touch a file that holds none.

- One `KEY=VALUE` per line. It's not a shell file: `export K=V` lines and inline `# comments` don't work.
- One layer of matching quotes is stripped.
- The real environment (systemd drop-ins, tests) always wins over the file.
- Never put secrets in it, see [Secrets](#secrets).

## The Settings page and its file

The gear on the dashboard opens it. It has these tabs:

- **Repos:** which kinds of work may use a repo, its other names, its issues, its test runner, how it merges, and one model for
  work and one for reviews. Below the list: how a ticket finds its repo, and what stays out. **Add a repo** lists the repos
  that the broker can see and says what is still missing for one.
- **Work:** **Kinds** has every [kind of work](#kinds-of-work), with what starts it, its repos, model and limits. **Limits for all** has the number of runs at the
  same time, time and turns of a run, the labels that hold a ticket back, and what happens after a failed run.
- **Models:** what workers may run on, from any provider: a login, your own server or an API key. Each model has a form with a
  test of its address. Below the list: the default model, the fallback models and when to leave a login. See
  [the table of models](#the-table-of-models).
- **Connections:** what the broker talks to: where tickets come from, the code, mailboxes, messages and run events. Each shows
  its state, when something last came or went out, and which secrets are set. **Test it** makes one real call. **Add a connection**
  lists the steps for the other side ([trackers.md](trackers.md#add-a-connection)).
- **Modules:** the state of each [module](modules.md), its name in the menu, and on or off.
- **Display:** the name next to the logo, quick replies, and what only this browser remembers.
- **Access:** the [access rules](#the-access-page).
- **All settings:** every setting, with a search and a filter. What has a place on another tab links there. What is only for
  the host is listed with the reason.

All of them except Access need `broker.setup`, see [below](#the-settings-api). Somebody who may only change worker settings gets
a table of backends, models and numbers under Kinds instead.

A clock beside a field means that it counts after a restart. After such a save a bar offers the restart, which
waits for the running work first ([how it works](operations.md#restarting-from-the-settings-page)). Where nothing starts the
broker again, the bar shows the command instead. Nothing restarts by itself.

On the first visit without `settings.json` the page lists what the older files hold. **Move them into settings.json** takes
over the values that count today and changes nothing in the old files. Until then nothing else can be changed there except
under Kinds, Access and what Display keeps in the browser. The card links to those.

`settings.json` in `CONFIG_DIR` holds everything that is changed on that page. Without the file nothing
changes: the files above count as they always did. The broker makes it at the first save, or you write it by hand and send
SIGHUP:

```json
{"version": 1, "settings": {"CONCURRENCY": 5, "constraints.max_turns": 50, "windows": {"initial": {"alert": 2}}}}
```

- The names are those of [settings.md](settings.md), and for the other files: `constraints.<key>`, `windows`, `model_denylist`,
  `hold_labels`, `trackers`, `routes`, `rows`, `row_concurrency`, `repo_model_pins`, `trusted_creators`, `models`, `repo-aliases`,
  `cd-tier` and `deploy-paths`. `settings_table.py` lists them all with type, range, default, and whether a restart is needed.
- What the service's own environment sets wins over the file. With `ROUTES_PATH` set, the routes come from there.
- A setting in the file replaces the one of the older file as a whole, so `rows` there means that the `rows` of
  `routing-overrides.json` don't count. Settings > Work > Kinds saves in `settings.json` too.
- Secrets, paths on the host, commands, ports, the sandbox, the command gate, signatures, sign-in and proxy trust
  can't be in it. They stay in the older files or the service.
- A key that starts with `_` is a comment. A save keeps it.
- To go back to the older files, remove `settings.json` and send SIGHUP.

**A broken file is not used at all.** One unknown name, one value of the wrong type or one setting that is only for the host
is enough. The settings in force stay, the log says why, and the API shows it. After a restart the last good copy counts
(`settings.json.last-good`). Without a copy the broker refuses to start.

The broker needs to write in `CONFIG_DIR` to save. It puts `settings.json.last-good` and `settings.json.history` (the last 20
saves, for undo) beside the file. Keep that folder away from workers; the sandbox hides it.

### Kinds of work

**Settings > Work > Kinds** lists what the broker can do: the built-in kinds that have a trigger, and your own. A kind says what
starts it, which repos it may use, with which instructions, model and limits, and what is on its commits. Everybody gets the
same fields; what is part of the broker, such as the instructions of a built-in kind, is only shown.

- **New kind of work** makes one of your own. It starts on a label, on a person, or on whichever of the two comes first, and
  while that run waits or works the other one starts no second run. Once it has ended, a later edit of the ticket by a person
  starts the ticket again, as with every kind. A new kind gets an id from its name that no other kind has, and one run at a time
  until you change that.
- **May do** is one of three: only read, change code, or general work. What each may do in detail is fixed, see
  [routes.md](routes.md#capabilities).
- **Instructions** are the ones that exist, or **Write new ones**. The page signs nothing: a kind with new or changed text waits
  until you ran `eph-broker sign` on the host, see [prompts.md](prompts.md#instructions-written-on-the-page).
- **Check a ticket** says why a ticket does not start, with a link to the field, or which kind takes it, in which repo and on
  which model. It goes through the code of a real start up to the point where a worktree would be made, and starts, writes and
  sends nothing. When the login that a run needs is used up, it says which one it waits for and until when. It only knows what
  the broker runs with now, not what waits for a restart, and it checks tickets of Vikunja.
  For a ticket that names no repo it may ask the model that infers one, if you turned that on. With access rules, a ticket
  whose kind or repo you may not see gets the same answer as one that is not there.
- **Works in** is set on each repo, under Settings > Repos. The broker checks it against the ticket at every start, and
  `CODE_REPO_ALLOWLIST` and `GENERAL_REPO_ALLOWLIST` stay the outer limit. A kind that only reads can do without a repo: it
  works in an empty folder and only knows its ticket.
- **Comments on merge requests** always run as Code changes, whichever kind opened the merge request. In a repo that Code changes
  may not use, such a comment starts no run: the broker logs it and tells `OPS_HANDLE`, and the merge request itself gets no
  answer. The page warns about it where you tick a repo for another kind only.
- **Model** is where its runs start. With **A ticket may ask for another model** a `model:` label can change it, without it
  nobody can, except the [model of a repo](#repository-model-pins).
- **Start new runs** pauses a kind and keeps its numbers. Its tickets wait, and what runs goes on.
- **Issue fixes** has its own limits, model and commit name. Whatever it has none of comes from Code changes, and its runs count
  in the number of Code changes too, as they always did. Whose issues count is set on each connection, under
  Settings > Connections, and the page lists them here with a link.
- A kind whose row has `match.tracker` in `routes` only starts on tickets of that connection. The page shows it and keeps it, and
  it is changed in `settings.json` ([routes.md](routes.md#fields)).

What starts a kind, what it may do and the names on commits count after a restart. The page says so beside each field.
In `settings.json` your own kinds are in `routes`, with the fields of [routes.md](routes.md#fields), and everything that can
change while the broker runs is in `rows` and `row_concurrency`, see [routing-overrides.md](routing-overrides.md):

```json
{"version": 1, "settings": {
  "CODE_REPO_ALLOWLIST": "/srv/git/app:/srv/git/handbook",
  "routes": [{"id": "docs", "match": {"label": "eph:docs", "assignee": "docs-bot", "any": true},
              "prompt": "code/change-proposer", "capability": "code", "repos": ["/srv/git/handbook"]}],
  "rows": {"docs": {"name": "Docs writer", "about": "Keeps the handbook up to date", "model": "sonnet"},
           "code": {"repos": ["/srv/git/app"]}},
  "row_concurrency": {"docs": 1}}}
```

### The settings API

It needs `BROKER_ACTIONS_ENABLED`, and the permission `broker.setup`, which only the role `admin` has
([access rules](#access-rules)). Without access rules only the people and groups in `BROKER_ACCESS_ADMIN` get in, with the
proxy secret or a session; `BROKER_ACTIONS_GROUP` is not enough. Give it only to people you trust with the whole broker:
who can change the address of GitLab or the mail server decides where the broker sends its tokens. The settings that say who
gets in, such as `BROKER_ACTIONS_GROUP`, need `broker.roles` too.

| Call | What it does |
|---|---|
| `GET /actions/setup` | Every setting: `value`, `source`, `default`, `live`, `restart` (saved, but it waits for one), `host` (why it is changed only there), `service` (it is set there). Also `revision`, the state of the file and the saves that can be undone. Of a secret it has the name of the variable and whether it is set |
| `POST /actions/setup` | `{"revision": "...", "set": {"CONCURRENCY": 4}, "reset": ["TICK"]}`. A reset takes the setting out of the file. `"texts": {"yours/weekly": {"text": "...", "may": "read"}}` writes new instructions that a row in `set` uses, never over a text that is there, and never signed |
| `POST /actions/setup-undo` | `{"revision": "..."}`. Back to what was there before the last save, up to 20 times. With a broken file, back to the last good one |
| `GET /actions/setup-restart` | Whether the page may restart the broker (`possible`), whether the queue is saved (`saved`), how many runs are working (`runs`), how many minutes the longest can still take (`minutes`), how many tickets wait (`waiting`), and whether a restart waits for the runs (`going`) or can't be cancelled any more (`leaving`). `boot` is another one after each start |
| `POST /actions/setup-restart` | `{"do": "start"}` or `{"do": "cancel"}`. The answer is the one of the `GET`. 409 when nothing on the host starts the broker again, or when it is too late to cancel |
| `POST /actions/setup-model-test` | `{"via": "own", "url": "http://den.example.com:8000", "secret": "DEN_LOCAL_TOKEN"}`, or only `via` for a login. The answer has `st` (`ok`, `ask` or `fail`), `text`, and for a server `models` and `speaks` (`cc`, `hermes`). It saves nothing, sends only a secret of `MODEL_SECRETS`, and follows no redirect |
| `GET /actions/setup-import` | What the older files have, where they differ (`conflict`), and what can't be taken over and why |
| `POST /actions/setup-import` | `{"revision": "...", "hash": "...", "choices": {"CONCURRENCY": "site.conf", "TICK": null}}`. Without a choice the value that counts today is taken, `null` leaves it out |
| `GET /actions/setup-lists?lists=repos,account` | What the page offers to pick from: `repos`, `folder` (one, `&folder=/srv/repos/x`), `branches` (`&repo=owner/name`), `groups`, `account` (whose token the broker uses), `hosts`, `secrets` (names of the ones that are set), `labels` and `people` (from Vikunja, with `VIKUNJA_URL` and `VIKUNJA_TOKEN`), `kinds` (every kind of work and what counts for it now), `prompts` (which instructions are there, and whether they are signed), `prompt` (the text of one, `&prompt=code/change-proposer`) and `files` (`&pattern=deploy/*`: how many files of each repo it hits). Each list has `items` or an `error` with the reason, so one that fails takes nothing else with it. A repo has `used`, the time of the last run in it, as long as `BROKER_STREAM_ENABLED` is on: only then the broker keeps that |
| `POST /actions/setup-check` | `{"ticket": "31"}`, a link to a ticket, or words. `ticket`, `stop` (why it does not start, `""` when it does), `detail`, `kind`, `repo` and `model`. When it waits for a used-up login, `stop` is `login`, `detail` the login, `until` the time in Unix seconds, and `known` is false when the broker guessed that time. For words `list` has the tickets with them in the title. Nothing is saved or started |
| `POST /actions/setup-test` | `{"name": "github-work"}`: one real call of that connection with the token on the host, or one test message or event for `messages` and `events`. 200 has `says`, 502 an `error` in plain words, never an address, a secret or what the other side sent. It follows no redirect and gives up after some seconds. One test at a time. Only what the broker runs with now is tested: a connection that waits for a restart gets a 409 |

A `POST` checks everything first and then saves all of it or nothing. A 400 has `errors` with a reason for each setting. The
last check starts a broker with the new settings in a separate process, up to where it would take work, so a save takes some
seconds and can't leave a broker that no longer starts. `revision` is the one from the `GET`: when somebody else saved since,
the answer is a 409 that says who, and nothing is lost.

The import reads `site.conf`, the broker config, `routes.json` and `routing-overrides.json`, and changes none of them.
Each save, undo and import is one line in the access log, `access/access-log.jsonl` beside the journal: who, and each setting
before and after. That line is written without access rules too.

## Settings

| Key | Meaning | If unset |
|---|---|---|
| `BROKER_PUSH_HOSTS` | Comma list of hosts a worker branch may be pushed to, each `host` or `host:port` (https only; a bare host means port 443). | No pushes |
| `GITLAB_WEB_URL` / `GITLAB_API` | GitLab web root; the API defaults to `<web>/api/v4`. | No MRs, no repo catalog |
| `TICKET_URL_TEMPLATE` | Ticket link format, `{}` is the ticket id, e.g. `https://tracker.example.com/tasks/{}`. | Plain `#<id>` |
| `BROKER_MCP_SH` | Absolute path of the script you write for tracker ticket reads, comments and labels ([tracker-script.md](tracker-script.md)). | No tracker ticket can start a worker |
| `GENERAL_REPO_ALLOWLIST` | Colon list of repo paths the general worker may cut worktrees from. | Admits nothing |
| `GENERAL_REPO`, `GENERAL_REPO_PATH` | Default repo for the general worker and the checkout it is published from. | |
| `CODE_REPO_ALLOWLIST` | Colon list of repo paths the code worker may use. A tracker code ticket names its repo with a `repo:/absolute/path` line, and that path has to be on this list. The name of the folder is enough (`repo:app`) when no other repo on the list has it. | Admits nothing |
| `CODE_REPO`, `CODE_REPO_PATH` | Row defaults the code worker no longer falls back to: a tracker code ticket without a `repo:` line is refused with a comment (unless repo inference is on). You can leave them unset. | |
| `CODE_REPO_RUNNER_SEEDS` | Test runner per repo, `<path>=<runner>,...` (`pytest`, `npm`, `go`, `venv`, `bash-n`, `bash-n+unittest`, `ansible-syntax`, `repo-test`, `none`; `repo-test` runs the repo's own `./run-tests.sh` from the worktree; `bash-n+unittest` is `bash -n` plus `python3 -m unittest`). | Detected from the repo |
| `CODE_TEST_DEPS_CONFIG` | Path to an operator-owned JSON object mapping absolute repo paths to package requirement lists. Mapped repos use `venv`, with broker-side setup, never worker-side installs. | Unset; no installs |
| `ISSUE_REPO_MAP` | Which local checkout each GitLab or GitHub project's issues work in, `gitlab:group/app=/srv/git/app,...` ([GitHub issues](#github-issues) need a tap). | Every issue is refused |
| `ISSUE_AUTHOR_ALLOWLIST` | Comma list of usernames whose new issues may start a worker, compared case-insensitively. Anyone else's issue is ignored. A connection with `authors` of its own ([trackers.md](trackers.md#add-a-connection)) doesn't use it. | Nobody, so issue intake is off |
| `CONTINUE_MR_PREFIXES` | Colon-separated branch prefixes a `continue-mr:` line may name ([operations.md](operations.md#continuing-an-open-mr-fix-rounds)). Each must end in `/`. | `eph/`; empty continues nothing |
| `TURN_CAP_PUBLISH_CLEAN_COMMIT` | `1`: a code worker that hits its turn cap with a clean commit ahead of the base gets that commit published as a normal MR. `0` keeps WIP-branch-only behaviour. | `1` |
| `MR_REVIEW_REPO` | Default repo for the reviewer (the repo in the event wins). | |
| `MR_REVIEWER_MODEL`, `MR_REVIEWER_BACKEND`, `MR_REVIEW_ADAPTER` | Which model reviews MRs, see [below](#choosing-the-reviewers-model). | |
| `MR_REVIEW_QUICK_MODEL`, `MR_REVIEW_STANDARD_MODEL`, `MR_REVIEW_FULL_MODEL`, `MR_REVIEW_QUICK_MODEL_CODEX` | Per-tier reviewer model, see [Tiered MR review](#tiered-mr-review). | `haiku`, unset, `opus`, unset |
| `MR_REVIEW_QUICK_PATHS`, `MR_REVIEW_FULL_PATHS`, `MR_REVIEW_QUICK_MAX_DIFF_LINES`, `MR_REVIEW_FULL_DIFF_LINES` | Which diffs count as `quick`/`full`, see [Tiered MR review](#tiered-mr-review). | Generic built-in globs/thresholds |
| `OPS_HANDLE` | Who gets escalations: a chat handle, the webhook's `to`, or an email address, depending on `NOTIFY_BACKEND`. | Escalations are only logged |
| `NOTIFY_BACKEND` | How escalations and hand-off messages go out: `log`, `webhook`, `email` or `zbus`, see [Notifications](#notifications). Anything else stops the broker. | `log`: they're only in the broker's log |
| `NOTIFY_WHAT` | Which messages go to `OPS_HANDLE`, a comma list, see [Notifications](#notifications). | `answer`, `failed` and `merge` |
| `NOTIFY_ZBUS`, `NOTIFY_ZBUS_ENV` | With `zbus`: the chat CLI the original deployment used, and the path of the sender's credentials file (the broker never reads it). | Messages are only logged |
| `EVENTS_WEBHOOK_URL`, `EVENTS_WEBHOOK_KINDS` | Where signed run events go, and which ones, see [events.md](events.md). | Off |
| `RERUN_CALLER` | The name `/rerun` calls are logged and commented as. | `operator` |
| `FLEET_MODEL_SH` | Script that prints the model for an agent name: a full `claude-...` id or a backend name, see [Models and backends](#models-and-backends). | `NATIVE_FALLBACK_MODEL` |
| `NATIVE_FALLBACK_MODEL` | The `claude-*` model a worker gets when `FLEET_MODEL_SH` is unset or fails. | `claude-sonnet-5` |
| `TFA_BACKEND` | Backend flag passed to `SPAWN_SH` as `--<name>` when the external launcher row starts an agent. | No flag |
| `USAGE_CAP_FALLBACK_CHAIN` | Comma list of registry backends a usage-capped worker retries on (with `USAGE_CAP_FALLBACK_ENABLED`). | No fallback: new runs [wait](#when-no-model-is-left) |
| `FLEET_USAGE_FILE` | Usage snapshot JSON; at the thresholds the capped Anthropic attempt is skipped up front. | Not read |
| `WORKER_ENV_PASSTHROUGH` | Comma list of extra environment variable names a worker keeps from the broker env, on top of the fixed allowlist (`PATH`, `HOME`, locale, ...), e.g. the interpreter a repo's test runner reads. Names containing `TOKEN`, `SECRET`, `KEY` or `PASSWORD` (any case) are refused. File changes apply on SIGHUP for future turns. | Allowlist only |
| `PARKED_LABEL_ID` | Tracker label id added when a worker returns `blocked`. | No label |
| `FLEET_ASSIGNEE`, `GENERAL_ROW_LABEL` | Assignee and label that start the general worker, see [Built-in rows](#built-in-rows). | `eph`, `eph:general` |
| `DEV_ASSIGNEE`, `CODE_ROW_LABEL` | Assignee and label that start the code worker. | `eph-code`, `eph:code-change` |
| `GENERAL_SETTING_SOURCES` | Which Claude Code settings the general worker loads (Claude Code harness only). | `user` |
| `GENERAL_MCP_CONFIG` | The only MCP config file the general worker may load (`--strict-mcp-config`, Claude Code harness only), see [The general worker](#the-general-worker). | `~/.config/eph-broker/general-mcp.json`; the worker refuses to start if it's missing |
| `CODE_PORTCULLIS_HOOK` + `CODE_PORTCULLIS_GATE_DIR` | Set BOTH to put the code worker (Claude Code harness only) on the `general` posture: no Bash allow-list, `--permission-mode auto`, a small hard deny-floor (`curl`/`wget`/`ssh` no longer floored), and a PreToolUse(Bash) hook adjudicating every call. The hook is the shell command in `CODE_PORTCULLIS_HOOK`; `CODE_PORTCULLIS_GATE_DIR` (absolute) is passed to it as `PORTCULLIS_GATE_DIR`. The dir must be a worker-only dir holding `mode` = `enforce` AND `full` = `on` (`enforce` alone blocks every call). Unset or half-set: the legacy allow-list grant, unchanged. codex/hermes code workers always keep the allow-list. | Unset (off) |
| `CODE_PORTCULLIS_ADDRESS`, `CODE_PORTCULLIS_BIN` | Send code and infra worker calls to a Portcullis 0.3 server instead, see [Portcullis 0.3](#portcullis-03). | Unset (off) |
| `CODE_BROWSER_MCP_CONFIG` | Playwright MCP config loaded only by the label-routed UI code row (`--strict-mcp-config`, Claude Code only). Unset: UI tickets park; ordinary code/issue workers are unchanged. See [The code worker's browser](#the-code-workers-browser). | Unset |
| `AUTO_MERGE_REPOS` | Repos (`ns/name` list) whose worker MRs merge once the pipeline is green, **with no reviewer**. See [cd-deploy-paths.md](cd-deploy-paths.md#auto-merge-without-a-reviewer-auto_merge_repos). | Off |
| `CODE_NONCLAUDE_OK` | `1` lets a code worker run on a non-Anthropic backend. Any code worker on the hermes or Codex harness needs it too. | Such a code worker is refused |
| `<ROW>_ADAPTER` | The harness a built-in row's workers run on: `cc`, `hermes` or `codex`, see [Choosing a row's harness](#choosing-a-rows-harness). Runtime file changes apply to new routes on SIGHUP; invalid values keep the previous policy. | `cc` |
| `CODEX_AUTH_FILE`, `CODEX_BACKEND`, `CODEX_BIN`, `CODEX_HOME_ROOT`, `CODEX_SANDBOX_NETWORK` | The Codex harness, see [The Codex harness](#the-codex-harness). | Codex workers are refused |

Process settings read by `app.py`: `PORT` (8787), `BIND_HOST` (127.0.0.1), `CONCURRENCY` (5), `CONFIG_DIR`, `PROMPTS_DIR`,
`APPROVED_PROMPTS`, `APPROVED_OWN_PROMPTS`, `WORKTREES_ROOT`, `EVENTS_LOG`, `BROKER_MAX_BODY` (largest POST body in bytes, 1048576).
`routing.py` reads `ROUTES_PATH` (default
`CONFIG_DIR/routes.json`), the file with your own agent types ([routes.md](routes.md)). Everything else is in
[settings.md](settings.md).

### Repo catalog groups

`REPO_CATALOG_NS` names the GitLab groups whose repos a ticket may use when
[repo inference](repo-push-cred.md#repo-inference-experimental) is on. It takes one group or a comma list, for
example `REPO_CATALOG_NS=you,team`. Spaces, empty items and repeats are ignored. Unset or empty means there is no
catalog.

- The first group is the main one. A bare name (`repo: app`) works when only one repo is called that. When several are, the
  ticket parks with a comment that lists their full names. If the main group's repo is denied, it parks too, instead of
  using another group's repo.
- A full path (`repo: team/app`) always means that exact repo.
- When two groups have a repo with the same name, the matchers see the later one by its full path.
- Only whole group names match: `team` does not admit `team-other/app`. Subgroups of a listed group are included.
- `REPO_DENY`, `REPO_TIER_B` and the push credential check apply to every group. A glob without a group, such as
  `infra`, matches that name in all of them.
- The broker account has to be a member of the projects in each group.

A change needs a restart. The cached listing belongs to one exact list, so a changed list is read from GitLab again.

## Limits and batching

| File | What's in it | Defaults |
|---|---|---|
| `config/constraints.json` | Turn caps, wall-clock limits, forwards, session rotation | 50 turns and 1800 s (code: 100 turns and 3600 s), 10 forwards, rotate after 20 turns or 120k tokens of context |
| `config/windows.json` | How long to collect a burst before starting a worker, and how long a worker stays warm | 3 s and 45 s for tracker tickets |

`windows.json` and `constraints.json` are applied on `SIGHUP`
(see [operations.md](operations.md#reloading-config)). Wall-clock durations accept positive fractional seconds;
running invocations keep their current timeout, and future turns use the new limits.

### Dispatch priority

`DISPATCH_PRIORITY=reviews-first` (default) gives pending MR reviews, informed
BLOCK re-reviews, operator review reruns, and valid `continue-mr:` fix rounds
priority over new tickets **in the same repo**. Pending/live follow-ups hold new
work for that repo until they finish; already-running workers are not preempted.
Reviews and fixes share one FIFO follow-up class. New work remains FIFO within
its repo. Checkout-lock waiters use the same classes, including workers already
waiting when a review arrives. Row caps and the global turn cap still apply.
Checkout waiters retain one queue position throughout a cancellable wait; drain
checks do not re-queue them or change FIFO order within their class.

The durable intake queue hands a finite oldest-first snapshot to the coalescer
before it selects workers, so a review cannot be hidden behind a capped ticket.
Each handoff retains its original committed-intent/atomic-removal safeguards.
The scheduler interleaves repo lanes, preferring repos served less recently;
continuous reviews on one repo cannot monopolize a shared row cap ahead of
another repo's older work. A debounce, live subject, or row cap is skipped rather
than blocking unrelated lanes. Drain and ambiguous-intent recovery still stop
all new admission.

Repo grouping is advisory, not permission: the broker reads the ticket's explicit
`repo:` declaration, configured row repo, or issue repo map; MR events identify
their own repo. Explicit catalog names can resolve to local/clone paths, but
scheduling never invokes inference models or clones a repo. Up to four background
daemon lookups start at intake/rearm, using the debounce window to populate an
advisory cache; the scheduler never waits for tracker/catalog I/O or holds its lock
for it. `DISPATCH_METADATA_WAIT` (default `5` seconds, `0` disables the grace) holds
ordinary admission while an eligible same-row entry's lookup is younger than this
bound. Rows sharing a concurrency-cap group share this grace. Known follow-ups and
other rows remain dispatchable. After the bound, unresolved/failed/unknown targets
use independent FIFO slots, so stalled sources cannot indefinitely stop admission.
An initial tick can therefore defer work without attempting a spawn. Once a
durable launch is attempted, a spawn exception still propagates and retains its
committed intent in recovery, blocking all dispatch until explicit reconciliation.
Metadata is cached while the pending event burst is unchanged. A late result for
an already-admitted burst updates its live worker's repo/follow-up hint, so a live
review/fix still holds new same-repo work. Results for changed, removed, or re-armed
bursts cannot overwrite a different burst's metadata. Spawn still re-fetches the ticket and
applies every existing target/branch/allowlist gate. Thus an inferred-only target
cannot receive repo-local scheduling priority until its target is known at run
time. Scheduling does not wait indefinitely for an MR to be merged externally:
the hold ends when its review/fix worker retires, and a subsequent queued round
again has priority.

Set `DISPATCH_PRIORITY=fifo` in the environment or startup settings to restore
the previous strict durable FIFO (including head-of-line blocking) and FIFO
checkout-lock admission. Other values refuse startup. No site-specific repo
names or merge/deploy policy are embedded in this setting.

## Built-in rows

Each built-in row starts on one trigger, and each trigger is a setting. An empty value takes the row out of the
routing table, so nothing goes there. The worker rows all ship a signed prompt and start on. The external launcher
needs a script of yours, so it stays off until you name its trigger.

| Row | Trigger setting | Default |
|---|---|---|
| code worker | `CODE_ROW_LABEL` (label), `DEV_ASSIGNEE` (assignee) | `eph:code-change`, `eph-code` |
| general worker | `FLEET_ASSIGNEE` (assignee), `GENERAL_ROW_LABEL` (label) | `eph`, `eph:general` |
| MR reviewer, issue intake | `MR_REVIEW_ROW_SOURCE`, `GITHUB_ISSUE_SOURCE`, `GITLAB_ISSUE_SOURCE` (event sources) | `mr`, `github`, `gitlab` |
| external launcher (`SPAWN_SH`) | `FLEET_ASSIGNEE_ALT` | off |

A label trigger matches the whole name of one of the ticket's labels or assignees, in any letter case; an assignee
trigger matches a whole assignee name only. To add a kind of worker of your own (an infrastructure proposer, a docs
writer, mail triage), use [routes.md](routes.md).

A worker row refuses to start when its prompt isn't signed, or when a script in `hooks/` that its tool checks run is
missing.

The external launcher runs your `SPAWN_SH` script with a kickoff text and leaves the session to it.
`LAUNCHER_PROMPT_FILE` names a file with your own text. If the script leases a name for each agent, print it as
`leased pool bot <name>` and set `LAUNCHER_LEASE_PATTERN` to a regex for those names (for example `agent-[0-9]+`).
Then the broker assigns the ticket to that name (ids in `config/pool-vikunja-ids.json`), and treats its later edits
as an agent's. Without the pattern those names count as people, whose edits start workers; startup warns about it.
See [settings.md](settings.md#other-built-in-rows).

### Interactive agents on another box

With `LAUNCHER_BACKEND=fleet` the launcher row starts its agent on the box `LAUNCHER_FLEET_HOST`, through the
[signed API](fleetctl.md#actions-from-another-box) of `python3 -m fleetctl serve` there. `SPAWN_SH` is then never run, also
not when that box is down.

```sh
LAUNCHER_BACKEND=fleet
LAUNCHER_FLEET_HOST=box-b
FLEET_CONTROL_PLANES=[{"host": "box-b", "url": "https://box-b.example.com"}]
TFA_CWD_BASE=/srv/agents/tickets
```

The broker needs `FLEETCTL_API_KEY_ENV` and the key. The other box needs `start` in `FLEETCTL_API_ACTIONS`, the supervise loop
and a launch file with the harness `LAUNCHER_FLEET_HARNESS`. All agents share the folder `TFA_CWD_BASE`: it has to exist on
that box, below one of the launch file's `roots`. That box also picks the model, so the broker's `model_denylist` does not
apply there.

- The agent is called `tfa-BACKEND-task-ID`, with `TFA_BACKEND` as the backend. No second one is started while the box has a
  live agent for that ticket. When the box can't be asked, or its last sweep is more than 3 minutes old, the event is kept and
  tried again for up to 24 hours. After a failed question the broker doesn't ask the box about new tickets for 30 seconds, and
  ops gets one alert for all tickets that arrive in that time. Starts that are already under way still ask on their own
  schedule: 5, 30, 60 and then every 300 seconds after a failure.
- The broker follows each start, also after its own restart, and comments on the ticket: started with the agent's name, not
  started and why, or unclear. In the last two cases it also alerts ops. Set `BROKER_STATE_PATH` or `COMPLETED_PATH`: without
  a journal a restart forgets starts that are under way. A start ends as unclear after 24 hours without an outcome. So
  does one that was sent and that the box has no record of, when the box lists the agent, when it refuses the start as it is
  sent again, or when the ticket no longer wants an agent. A refused repeat reads as not started only when the box turned
  down every try before it with a 503: one that it answered with `running`, or whose answer never reached the broker, may
  have started the agent. A proxy in front of the box has to forward `/fleet/v1/requests/` as well as `/fleet/v1/sessions`.
- Before you change `LAUNCHER_BACKEND` or `LAUNCHER_FLEET_HOST`, let running starts and agents finish first.
- The ticket is assigned to the bot name that the box leased, if `config/pool-vikunja-ids.json` has an id for it.
- An agent that ended keeps its name until `fleetctl stop NAME` on its box. Until then a new start for the ticket is refused,
  and the comment says so.

## The general worker

The general worker gets the broadest grant: most tools, a fixed deny list, and Claude Code's auto permission
mode judging each action. Two things come from the broker user's home directory rather than from the repo.

- MCP servers. The worker loads only the file named by `GENERAL_MCP_CONFIG` (default
  `~/.config/eph-broker/general-mcp.json`) and refuses to start without it. A file with no servers is fine:

  ```json
  {"mcpServers": {}}
  ```

- User settings. With `GENERAL_SETTING_SOURCES=user` (the default), the worker loads the user-level Claude Code
  settings (`~/.claude/settings.json`) and `~/.claude/CLAUDE.md`, and its prompt tells it to follow them. An
  empty value loads neither.

So run the broker as a dedicated service user (the RPM creates `eph-broker`), and keep that user's
`~/.claude/settings.json` and `CLAUDE.md` short and intentional. Anything in them applies to every general
worker.

## Portcullis 0.3

Set `CODE_PORTCULLIS_ADDRESS=unix:/run/portcullis/sock` to send the shell calls of code and infra workers to a
Portcullis 0.3 server. For general workers on hermes or Codex set `EXEC_GATE=portcullis03` and
`EXEC_GATE_PORTCULLIS03_ADDRESS`. Unset both to go back: the 0.2 settings are not touched or read while 0.3 is on.

- **Names.** The server knows each worker as `eph-code-<ticket id>`, `eph-infra-<ticket id>` or
  `eph-general-<ticket id>`, built from the row and the broker's own ticket id. A worker without a tracker ticket id (a
  forge issue, an MR note, a release canary) gets `x` and a hash in place of the id, like `eph-code-x1f2e3d4c5b6a`.
- **Modes live on the server.** The broker reads no `mode` or `full` file, so it can't tell whether an agent is
  enforced. In shadow mode the hook prints nothing. Codex and hermes then deny the call. Claude Code falls back to its
  own permission mode, with the broker's deny floors still in place, and `INFRA_GENERAL_NETWORK_PROBES` run without a
  gate decision. Enforce the names on the server before you turn this on.
- **A stopped server, a crashed hook or a timeout** blocks the call on every harness. On Claude Code the timeout part
  needs version 2.1.295 or later. A hook that exits 0 with no answer or bad output is a deny on Codex and hermes. On
  Claude Code an empty answer is a deny only while one of the two settings below is set.
- **Questions** come back as a deny whose text says what to do. The worker retries the same call after a yes.
- **A bad setting refuses the spawn**: an address that isn't `unix:/absolute/socket`, or a `CODE_PORTCULLIS_BIN` /
  `EXEC_GATE_PORTCULLIS03_BIN` that isn't an executable file. It never falls back to 0.2 or to the allow-list grant.
- **Not covered**, as with 0.2: code workers on hermes, and code workers on a non-Anthropic backend on Claude Code. They
  keep the allow-list grant.

### Letting 0.3 judge part of the floor

The broker has its own list of commands a code worker may never run (the deny floor). It matches text, so it also stops
harmless calls: `git diff` in a repo that tracks an env file, or a commit message with the words "git push" in it. Two
settings hand parts of that list to the 0.3 server. Both are off by default.

```ini
CODE_FLOOR_JUDGED=rm,dd,shred,truncate,git-diff-log,git-branch-list,git-remote-list
CODE_FLOOR_RUN_ONLY=git push,git remote,git config,git commit,mcp.sh,sudo
```

- **`CODE_FLOOR_JUDGED`**: the broker no longer stops these commands, **the server's answer is the only one**. Before you
  add a name, ask your server about the calls you never want to see run and check that it says no. Besides the floor's
  own commands there are three names for a part of git: `git-diff-log` (the secret-file check on `git diff` and
  `git log`), `git-branch-list` and `git-remote-list` (the forms that only list; creating, renaming and deleting stay
  forbidden).
- **`CODE_FLOOR_RUN_ONLY`**: these commands stay forbidden, but their names no longer count inside a quoted text, a
  commit message or a file argument. That goes only for programs known to read or print their arguments (`grep`, `rg`,
  `cat`, `ls`, `echo`, `find` without an action, your `WORKER_READ_WRAPPER` and a few more), git, and file paths given to
  `./run-tests.sh`. Any other program, a heredoc, `$(...)` or output into a file is stopped as before.
- **Only turns that ask the 0.3 server.** With 0.2, with no gate, or on a worker that doesn't ask, the whole floor stays.
- **No answer is a no.** With either setting on, a Claude Code call the server gives no answer for is blocked.
- **Codex** uses only `git-diff-log`. Its secret-path checks, `--no-index` and `--output` rules stay, and so does its
  allow-list for everything else.
- A name that isn't on the floor refuses the spawn, and the error lists the valid ones.

### Unblocking a command

`WORKER_COMMANDS_UNBLOCKED` takes commands off the broker's deny list without a Portcullis 0.3 server. It is empty by
default.

```ini
WORKER_COMMANDS_UNBLOCKED=rm,git checkout
```

You can name `curl`, `dd`, `rm`, `shred`, `ssh`, `sudo`, `truncate`, `wget`, and `git` with `branch`, `checkout`,
`config`, `push`, `rebase`, `remote`, `reset` or `worktree`. Anything else refuses startup.

- **Off the list is not a yes.** The turn's normal check then decides: the auto-mode classifier, Portcullis or your exec
  gate. A worker on a plain allow-list (code workers without Portcullis or `CODE_JUDGED_BASH_ENABLED`, and code workers
  on hermes and Codex) still can't run it.
- **It applies to every worker that has a shell**, not to one row. A row that blocks `ssh` by itself, such as one with
  network probes, keeps doing so.
- **What can't be unblocked**: single forms that read or write files behind a harmless command (`git commit -F`,
  `git diff --no-index`), `git -C`, edits under `.git`, and the MCP gateway scripts.
- **Think before `git push`, `git config` or `git remote`.** The broker publishes a worker's commits itself; with these
  open, a worker that finds a login on the host can publish past the review.

Startup logs one `safety default loosened` line for this setting, and one each for `EPH_GATE_NONSECRET_PATHS`,
`WORKER_KEEP_REPO_INSTRUCTIONS` and `MR_REVIEW_FULL_PATHS_REPLACE` when they are in use. All four come from site config
only: a ticket, a prompt or a worker can't set them.

## The code worker's browser

Label a Vikunja UI-change ticket `eph:code-ui` (override with `CODE_UI_ROW_LABEL`) and set
`CODE_BROWSER_MCP_CONFIG` to the **absolute** path of a Playwright MCP config file. This selects the `code/ui`
row before the generic code label or assignee row, even when both labels are present. The label must match
exactly; an assignee with that name does not select it. An empty `CODE_UI_ROW_LABEL` disables the trigger.
The UI worker can navigate, click, type, screenshot, read console/network logs and resize, so it checks a UI
change by looking at it instead of only reasoning about it.

This row always uses Claude Code (`cc`), independently of `CODE_CHANGE_ADAPTER`. Harness labels, model choices
or routing overrides that select another harness are refused, not silently run without a browser. It reuses
the same signed `code/change-proposer` prompt, `code-worker` agent, code capability and feature-branch MR
publish path: no new prompt or signature, no push to main, no merge or deploy. The deny list is unchanged.
Ordinary code, issue, MR-note, infra and config-file rows never inherit the browser knob, so setting it does
not break codex code rows.

The UI row has independent `CODE_UI_TEST_RUNNER` (default `pytest`, shared per-repo runner maps still win),
`CODE_UI_ZBUS_ENV` (unset), `CODE_UI_BACKEND` (unset, follows fleet mode), and `CODE_UI_PIN` (false) settings.
Its publish knobs are `CODE_UI_BRANCH_PREFIX` (default `eph/code-change`), `CODE_UI_MR_TARGET_REF` (`main`,
repo default wins when known), and `CODE_UI_WORKTREE_BASE` (`~/.cache/ew/c`). The existing code repo allowlist
and per-ticket repo resolution apply.

With `CODE_BROWSER_MCP_CONFIG` unset, the broker starts normally and non-UI tickets work as before, including
the README quick start. A UI ticket instead parks before any worktree or worker launch, with a waiting-on-you
comment, the configured parked label and an operator alert. Configure the file, restart and re-trigger it.
A set but invalid config is still refused fail-closed at route load; other harnesses still refuse browser grants.

The worker's MCP surface is exactly that one server (`--strict-mcp-config`), and only an enumerated list of
Playwright tools is allowed. Every other Playwright tool (arbitrary code, file upload, cookies and storage,
request interception, PDF and trace output) is explicitly denied in both permission modes, so none of them
reach the auto-mode judge.

The allowed `browser_evaluate` and `browser_tabs` reach everything the browser holds, whatever tools are
excluded. So the config must point at a **fresh, isolated, logged-out browser**, never at one a person uses.
The broker validates the file when the route loads and again on every spawn, and refuses anything other than:

- exactly one server, keyed `playwright`, using the `stdio` transport (a `url`, `http` or `sse` server is refused);
- `--isolated` in its arguments (a throwaway in-memory profile);
- `--allowed-origins` with a non-empty list, so the browser can only reach the origins you name;
- none of `--cdp-endpoint`, `--cdp-header`, `--user-data-dir`, `--storage-state`, `--extension`, `--config`,
  `--browser-url`, `--remote-debugging-port`, `--allow-unrestricted-file-access`, `--init-script` or
  `--init-page`, and no `PLAYWRIGHT_MCP_*` variable in the server's `env`.

```json
{"mcpServers": {"playwright": {"command": "npx",
  "args": ["@playwright/mcp@latest", "--isolated", "--headless",
           "--allowed-origins", "http://localhost:3000"]}}}
```

## GitHub issues

[Native GitHub opened-issue intake](github-issues.md) uses `/webhooks/github`, with HMAC-SHA256 verification
and summary comments. PRs and comment intake are not supported. Follow that guide for configuration,
permissions, the shared author allowlist and the GitLab mirror requirement.

An existing tap can still send a signed normalized `POST /event` like this one:

```json
{"source": "github", "event_name": "issues.opened", "repo": "owner/app", "issue": 45,
 "title": "Fix the date parser", "body": "The parser drops the time zone.",
 "web_url": "https://github.com/owner/app/issues/45", "doer": "octocat"}
```

- `source` must equal `GITHUB_ISSUE_SOURCE` (default `github`), and `event_name` must be in
  `ISSUE_TRIGGERING_EVENTS` (default `issues.opened`, `issue.opened`, `issue.open`).
- `doer` is the webhook's `sender.login`, and it must be in `ISSUE_AUTHOR_ALLOWLIST`.
- `repo` and `issue` make the subject (`github:owner/app#45`), and `ISSUE_REPO_MAP` needs a
  `github:owner/app=/srv/git/app` entry for it.
- The worker works from `title` and `body`. The change comes back as a GitLab merge request, so the local
  checkout needs a GitLab https origin. With `GITHUB_TOKEN` configured, summaries are posted on the GitHub issue.

## non-Gmail mail sources

A poller for Outlook, IMAP, a school or work portal, or another mailbox can send `source: "mail"` to the
existing signed `/event`. Add its account key with `"kind": "mail"` and a posture in
`config/inbox-accounts.json` (see the [example](../config/inbox-accounts.example.json)); omitted `kind` still
means Gmail. Use the existing inbox repo, notification identity and model settings. No mailbox credentials or
MCP config are needed for a mail account, and it is excluded from Gmail chat access. Unknown accounts, wrong
kinds, missing required fields and non-string fields are dropped, fail closed (`dropped: true` in the
response).

### Mail event contract

POST one JSON object per newly observed message to `/event`, signed like every other event: the header
`X-Broker-HMAC` carries the hex HMAC-SHA256 of the exact raw body under `BROKER_HMAC_SECRET`, bare or with a
`sha256=` prefix. A bad or missing signature gets `401`.

| Field | Required | Value |
|---|---|---|
| `source` | yes | Always `"mail"`. |
| `account` | yes | An account key from `inbox-accounts.json` whose `kind` is `mail`. |
| `message_id` | yes for new producers | The source's opaque message ID, the exact argument the account's `mail_tool read <id>` takes. Accepted as optional only so older producers keep working; without it the worker cannot read the body directly. |
| `from` | yes | Sender, as text. |
| `subject` | yes | Subject line, as text. |
| `received_at` | yes | Receipt time, ISO 8601 recommended (`2026-11-24T16:00:00Z`). |
| `snippet` | no | A short preview of the body. |

Every present field must be a JSON string; a present `message_id` must not be empty or whitespace-only.
Any other key is discarded at admission, so a producer cannot set
ticket ids, doers or event names. The reply is `{"ok": true, "subject_key": "mail:<account>", "dropped": false}`
on acceptance and `"dropped": true` with a null `subject_key` on a fail-closed drop. All fields reach the
worker fenced as UNTRUSTED data, with CR and LF escaped as literal `\r` and `\n` inside each value so text
cannot forge another field line. They are redacted from `events.jsonl` and spawn logs.

### Adding a mail source, step by step

1. Add the account to `config/inbox-accounts.json` with `"kind": "mail"`, an `email`, a `ledger` path (kept
   for schema symmetry, unused by mail wakes) and a `posture`. For a source with a slow read command, keep
   `allow_archive` off:

   ```json
   "school": {
     "kind": "mail",
     "email": "student@school.example.test",
     "ledger": "/var/lib/eph-broker/inbox/seen-ledger-school.jsonl",
     "mail_tool": "/usr/local/bin/school-mail",
     "posture": "School mail. Surface anything from teachers or about grades, schedules or deadlines; digest newsletters. Recommend actions only."
   }
   ```

2. Install the read command (here `/usr/local/bin/school-mail`) outside broker config and secret paths. It
   needs only `read <id>` for this path; see `mail_tool` below for the full verb contract.
3. Restart the broker. Inbox accounts are bootstrap config, and the `mail` row turns on once any account has
   `kind: mail`.
4. Point the poller at `/event` with the contract above and send one event per new message, then check
   `/health` and the broker log for `mail:<account>` spawns.

By default the inbox/triage worker classifies only the supplied sender, subject, receipt time and snippet,
all fenced as UNTRUSTED data. It cannot read back or change this mailbox. It recommends actions and notifies according to the
account posture using the usual triage outputs. Events coalesce per `mail:<account>`, single-flight with the
existing spawn-rate accounting; after completion the next event starts a fresh pass. The producer should send
only newly observed mail, not replay its backlog on every poll.

A `kind: mail` account may optionally set `mail_tool` to a normalized absolute path such as
`/usr/local/bin/mail-tool` (letters, digits, `_`, `.`, `-`, `/` only). The operator installs and trusts this
command; no device-specific adapter or credentials belong in the broker. Its contract is exactly `list`,
`read <id>`, `archive <id>`, JSON on stdout, exit 2 for unknown verbs and exit 3 when busy. When an event
carries `message_id`, the worker reads that ID directly and does not list, so a read-only command (for
example a slow, OCR based reader) can implement just `read <id>` and answer exit 2 to the rest. List results,
where supported, must provide opaque IDs and enough metadata to match an event without `message_id`
unambiguously. The worker reads bodies only when fields cannot classify, reads each message at most once,
and leaves ambiguous matches untouched. Grants name only the broker-owned `hooks/mail_tool_fence.py` wrapper, run with the
broker's Python interpreter in isolated mode and a fixed account, never the raw configured command.
The broker resolves the account, command and posture before sandbox launch and passes only those facts
in the run's environment. The wrapper never loads operator config; broker config and secret paths stay
masked. Config loading rejects a command located under a sandbox-hidden path, including symlink targets
and the private `/tmp`, `/proc` and `/dev` mounts. Install the command outside those paths.
The wrapper exposes only list/read; the optional boolean posture flag
`allow_archive` (default false) adds
archive, still subject to account archive-mode, bucket rules and prerequisites. Without a tool the flag
cannot be true. A hook enforces one standalone command with exactly one non-option ID, canonically
shell-quoted if necessary, no extra arguments or shell operators. Tool responses are untrusted like mail
fields; the wrapper captures stdout and stderr and emits only one delimiter-safe, sanitized fence on
success or failure, preserving exit codes. It checks the argv account against the run's account and enforces
the broker-resolved archive posture before execution. The hook
only enforces argv; it does not add a duplicate result copy. No compose/reply/send/delete verbs or other
device access are granted. Unset `mail_tool` preserves
classify-only behavior. This changes the signed inbox/triage prompt: merging requires operator approval
and ops re-signing `approved-prompts.json`.

With `BROKER_HMAC_SECRET` already provisioned in the sender's environment, sign the exact bytes sent by curl:

```sh
body='{"source":"mail","account":"external","message_id":"msg-9001","from":"sender@example.test","subject":"Review requested","received_at":"2026-11-24T16:00:00Z","snippet":"Please review the attached proposal."}'
signature=$(printf '%s' "$body" | python3 -c 'import hashlib,hmac,os,sys; print(hmac.new(os.environ["BROKER_HMAC_SECRET"].encode(),sys.stdin.buffer.read(),hashlib.sha256).hexdigest())')
curl --fail-with-body http://127.0.0.1:8787/event \
  -H 'Content-Type: application/json' -H "X-Broker-HMAC: sha256=$signature" --data-binary "$body"
```

## Notifications

Worker escalations go to `OPS_HANDLE`; hand-offs (the CD deploy line, infra MR links) go to their own handle. All
of them use one channel, picked by `NOTIFY_BACKEND`. A failed send is logged and never stops the worker.
The default, `log`, sends nothing, so set `NOTIFY_BACKEND` and `OPS_HANDLE` to hear about escalations. Most
installs want `webhook` or `email`.

`NOTIFY_WHAT` picks what goes to `OPS_HANDLE`: `answer` (a run needs an answer), `failed` (failed or gave up), `merge` (a person has
to merge), `opened` (every merge request opened) and `passed` (every review passed), as a comma list, or `none`. Unset, it is as it
always was: the first three, and the other two while `MR_ROUTINE_OPS_DM` is on. What is left out still goes out as a
[run event](events.md). Hand-offs with a handle of their own are not part of this.

- `log` (the default): one warning line per message in the broker's own log. It never counts as delivered.
- `webhook`: a JSON `POST` of `{"to": <handle>, "kind": "escalation" or "dm", "text": ...}` to
  `NOTIFY_WEBHOOK_URL`. It has to be `https`, or `http` to localhost. With `NOTIFY_WEBHOOK_SECRET` set, the body
  is signed: `X-Eph-Signature: sha256=<hex HMAC-SHA256 of the body>`. Any non-2xx answer counts as a failure.
- `email`: one message per notification through `NOTIFY_SMTP_HOST` (`NOTIFY_SMTP_PORT`, default 587) from
  `NOTIFY_EMAIL_FROM`, so every handle has to be an email address. STARTTLS is on unless `NOTIFY_SMTP_STARTTLS=0`,
  and the server's certificate and host name are checked against the system CA store. It logs in when
  `NOTIFY_SMTP_USER` and `NOTIFY_SMTP_PASSWORD` are both set. With STARTTLS off and a login configured, nothing
  is sent (logged as an error), so the password never goes out in clear.
- `zbus`: `NOTIFY_ZBUS dm <handle> --stdin`, message on stdin. This is the chat CLI the original deployment used;
  you probably don't have it. Without `NOTIFY_ZBUS` it only logs.

## Secrets

The broker reads each secret from an environment variable at run time; the code only knows the variable's name.
You can rename any of them with the `*_ENV` variable in parentheses.

| Secret | Used for |
|---|---|
| `BROKER_HMAC_SECRET` (`HMAC_SECRET_ENV`) | Checking `/event` signatures |
| `GITLAB_WEBHOOK_TOKEN` (`GITLAB_WEBHOOK_TOKEN_ENV`) | Checking `/webhooks/gitlab` calls |
| `GITHUB_WEBHOOK_SECRET` (`GITHUB_WEBHOOK_SECRET_ENV`) | Checking native `/webhooks/github` HMAC-SHA256 signatures |
| `GITHUB_TOKEN` (`GITHUB_TOKEN_ENV`) | Posting summary comments; repo-scoped fine-grained PAT with Issues: write |
| `TRACKER_<NAME>_TOKEN`, `TRACKER_<NAME>_WEBHOOK_SECRET` | A [connection](trackers.md#add-a-connection) you added: writing there, and checking what it sends. An adapter can name others |
| `BROKER_RERUN_TOKEN` (`RERUN_TOKEN_ENV`) | Checking `/rerun` calls |
| `NOTIFY_WEBHOOK_SECRET` (`NOTIFY_WEBHOOK_SECRET_ENV`) | Signing notification webhooks (optional) |
| `NOTIFY_SMTP_PASSWORD` (`NOTIFY_SMTP_PASSWORD_ENV`) | Logging in to the SMTP server (optional) |
| `EVENTS_WEBHOOK_SECRET` (`EVENTS_WEBHOOK_SECRET_ENV`) | Signing run events (required when `EVENTS_WEBHOOK_URL` is set) |
| `GITLAB_MR_TOKEN` (`GITLAB_MR_TOKEN_ENV`) | Opening MRs and posting notes. Scope `api`, and at least the Developer role on each project. With repo inference it also lists the catalog groups. |
| `GITLAB_ISSUE_TOKEN` (`GITLAB_ISSUE_TOKEN_ENV`) | Optional. Comments on GitLab issues; falls back to `GITLAB_MR_TOKEN` when unset. Scope `api`, and at least the Reporter role on the issue's project. |
| `GITLAB_MERGE_TOKEN` (`GITLAB_MERGE_TOKEN_ENV`) | Only with the CD module or `AUTO_MERGE_REPOS`; falls back to `GITLAB_MR_TOKEN` when unset. Scope `api`, and a role that may merge into the target branch (Maintainer, or whatever the protected-branch rule requires). |
| `BROKER_OIDC_CLIENT_SECRET` (`BROKER_OIDC_CLIENT_SECRET_ENV`) | Only with the broker's [own sign-in](#signing-in-with-openid-connect): the client secret from your provider |
| The variables named in `BROKER_READ_TOKENS` | Optional, same mode only: each lets a script read `/state` without signing in |
| `GITLAB_PUSH_TOKEN` | Only with `REPO_PUSH_BROAD_CRED_ENABLED`, see [repo-push-cred.md](repo-push-cred.md) |

Push credentials aren't environment variables: they live in the broker user's `~/.git-credentials`, see
[repo-push-cred.md](repo-push-cred.md).

The shipped unit has no `EnvironmentFile=`. Add one in a drop-in under `eph-broker.service.d/`, for example
`EnvironmentFile=/etc/eph-broker/eph-broker.env`, root-owned, mode 0600, and keep it out of `site.conf` and out
of git. `/event` enforces signatures by default, so set `BROKER_HMAC_SECRET` and have your sender sign.
`BROKER_HMAC_MODE=log` accepts everything and only logs `HMAC-CHECK` lines; use it only while you add signing to
a sender that doesn't sign yet.

## Signing a prompt

The prompt text is the thing you're trusting, so you approve its hash yourself.

```sh
$EDITOR modules/scopes/general.md                 # or a manifest in workers/<domain>/<class>.json
python3 tools/render-prompts.py                   # rewrites prompts/<domain>/<class>.md
tools/eph-broker sign general/agent               # shows the rendered text and asks: this is your review and your sign-off
```

[prompts.md](prompts.md) explains manifests, modules, site overrides, inline sources and the render check.

## Models and backends

`FLEET_MODEL_SH` names a script the broker runs as `bash <script> <agent>` before each worker starts. The agent
names are `code-worker`, `general-worker` and `mr-reviewer` (renamed with `CODE_AGENT`, `GENERAL_AGENT` and
`MR_REVIEW_AGENT`), or a config row's `agent`. The script prints one line:

- a full Claude model id starting with `claude-` (for example `claude-sonnet-5`): native Claude Code on that
  model;
- or the name of a backend in the registry file below: the worker runs on that backend.

Anything else, an alias like `opus` included, is read as a backend name, and a name the registry doesn't have
stops the worker from starting (logged and escalated). Empty output, an error, a timeout (15 seconds) or an unset
`FLEET_MODEL_SH` gives `NATIVE_FALLBACK_MODEL`. A `model` pinned on a config row skips the script and goes to
`--model` as it is, so an alias works there.

### The table of models

The easy way to set models up is Settings > Models. It works the same for every provider: a Claude or Codex login on the host,
your own server, or a paid API with a key. Any model can be the default, a fallback, or the model of a kind of work or a repo.

The page saves the setting `models`, in `settings.json`:

```json
{"version": 1, "settings": {
  "models": {
    "gpt": {"via": "codex", "model": "gpt-6.1", "effort": "high"},
    "den-local": {"via": "own", "runs": "hermes", "url": "http://den.example.com:8000", "model": "qwen3-32b",
                  "secret": "DEN_LOCAL_TOKEN", "slow": true, "names": ["local"], "who": ["kim"]}
  },
  "NATIVE_FALLBACK_MODEL": "gpt",
  "USAGE_CAP_FALLBACK_ENABLED": true,
  "USAGE_CAP_FALLBACK_CHAIN": "den-local"
}}
```

| Key | Meaning |
|---|---|
| `via` | `claude` or `codex`: the login on the host. `own`: an address. `host`: the backend of `SPAWN_MODELS_JSON` that `model` names; how to reach it stays in that file |
| `model` | The exact name of the model |
| `runs` | Only `own`. `cc` when the server speaks the Anthropic Messages API, `hermes` when it speaks the OpenAI chat API. A Codex model runs in Codex |
| `url` | Only `own`. The address without `/v1` |
| `secret` | Only `own`. The name of the variable with the key. Leave it out when the server asks for none |
| `slow`, `context` | Only `own`. `slow` gives its runs `LOCAL_WALL_CLOCK_MULT` times as long. `context` is the context size in tokens |
| `effort` | `low`, `medium`, `high`, `xhigh` or `max` |
| `code` | `false`: it may not change code. Without the key it may, see [below](#who-may-change-code) |
| `on` | `false`: no worker starts on it. Another entry with the same model that is on keeps working |
| `names` | Other names that a ticket may use, as `model:<name>` or just `<name>` |
| `who` | Whose tickets may ask for it: `"all"` (also without the key), `"none"`, or a list of names. It counts who made the ticket |

**Without the setting nothing changes.** The Claude names, `SPAWN_MODELS_JSON`, `MODEL_LABEL_ALIASES`,
`MODEL_LABEL_TRUSTED_CREATORS` and `CODE_NONCLAUDE_OK` then count as the rest of this section says. The page shows them as a
table, and the first save takes them over. From then on the table alone says which models there are, whose tickets may ask for
one and whether it may change code. Only a model with `via` `host` is still looked up in `SPAWN_MODELS_JSON`.
`MODEL_BARE_LABELS` still limits which names work without `model:`. The external launcher row keeps its own models.

**The first save changes no row.** Each kind of work goes on with the model and the harness it had:

- A harness of its own (`<ROW>_ADAPTER`, or `adapter` in its [overrides](routing-overrides.md)) still counts, for each model.
  On `codex` with a model that Codex can't run, `CODEX_BACKEND` still names the one to use. On `hermes` with a model that
  Hermes can't run, no worker starts, as before.
- Without one (`cc`, the default), the model brings the harness that it needs. The exception is a model with `via` `host` that
  the row, a review tier or `FLEET_MODEL_SH` names: it runs in Claude Code, as before, whatever `adapter` its entry has. As
  the default model, or for a label on a ticket, it runs in the harness of its entry.
- A `<ROW>_BACKEND` still wins over a `model_pin`.
- `FLEET_MODEL_SH` still counts. A full `claude-*` id that is not in the table is used as it is. Any other name that is not in
  the table means the default model, and the log names it once.

**`MODEL_LABEL_TRUSTED_CREATORS` stays.** `trusted_creators` is the same list and wins when it is there. The table takes over
what it says about models, but it still decides whose tickets may get a [live-write grant](#infrastructure-live-write-grants)
and whose `hermes` and `codex` labels count. Change it under Settings > All settings, which offers the one of the two that
counts. Taking somebody off a model there does not take these rights away.

**The secret.** The page never sees a key. You put it in the environment file of the service and add its name to
`MODEL_SECRETS`, then restart. The broker sends a key only to the address of the model that names it, and refuses the name of
one of its own secrets. A server without a secret gets the word `none` as its key, never the login of the host.

**Test it** asks the address for its list of models and which of the two APIs it speaks. No model runs. For a login it looks
whether the host is signed in, not whether the login still works. After 12 seconds at most it gives up.

**When a model is used up,** a run goes on with the first fallback model that is not. Models on the same login are skipped
together. The next model starts the turn from the beginning, with the same rights as the one before, so one that may not
change code is skipped for code work, and a run with a live-write grant only goes on in the same harness. A model on a server
or key is used up when the other side says so. A login is also left before that, at the percentages on the page: the Claude
login needs `FLEET_USAGE_FILE` for it, the Codex login says it in each run. A repo with its own model never switches.

#### When no model is left

When a login is used up and no fallback is left, new runs on that login wait for its reset. Waiting is not a failed run and
doesn't count towards `WORKER_TRY_LIMIT`. The Queue says which login a ticket waits for and until when, `OPS_HANDLE` gets one
message, and runs on other logins go on. The waiting survives a restart when the queue is saved
([drain.md](drain.md#storage-and-administration)). When the login doesn't say when it resets, the broker tries again after 5, 15
and 30 minutes and then every hour (`USAGE_CAP_RETRY_DELAYS_S`). A new model, or a fallback switched on, counts for the
waiting ones at once.

A run that already did some work when the login ran out still fails with a message, and so does one on a server or an API key.
With an empty `USAGE_CAP_RETRY_DELAYS_S` nothing waits.

#### Who may change code

`code` is about trust. A worker that changes code runs tests, and those run as the user of the broker. Allow it only for a
model and a server that you trust with that. A model taken over from before keeps what `CODE_NONCLAUDE_OK` said.

### Row defaults and explicit pins

A row's `backend` and `adapter` in `routing-overrides.json` (or its `<ROW>_BACKEND` and
`<ROW>_ADAPTER` environment settings) are defaults, not pins. Precedence is:

1. A matching repository model pin (see below).
2. Explicit row `"pin": true`, or a nonempty `model_pin`.
3. An operator's one-run model pick on dashboard **Run again**.
4. A ticket's `model:<name>` or supported bare model label.
5. The row's backend/harness default, then `FLEET_MODEL_SH` when no backend is set.

`opus`, `sonnet` and `haiku` labels select native Claude Code (`cc`), even when the row defaults to
another harness. Registry backend choices select the entry's `adapter` if present (`cc`, `hermes` or
`codex`); otherwise a `codex` block selects Codex and other entries select `cc`. An explicit ticket
harness label can still select a different harness after a model label. An operator's model pick
takes precedence over both ticket model and harness labels. Existing capability checks and
`CODE_NONCLAUDE_OK` still apply at spawn. Non-Anthropic model labels still require a creator in
`MODEL_LABEL_TRUSTED_CREATORS`; untrusted bare non-Anthropic labels are ignored as before.

A bare label (no `model:` prefix) names a model when it is `opus`, `sonnet` or `haiku`, a short name you define in
`MODEL_LABEL_ALIASES`, or a usable backend in your `SPAWN_MODELS_JSON`. `MODEL_BARE_LABELS` replaces the last two
with a list of your own ([settings.md](settings.md)).

To ignore ticket choices, set `"pin": true` on the row, or `<ROW>_PIN=true` alongside its backend
environment setting (for example `CODE_CHANGE_PIN=true`, `GENERAL_PIN=true`, `MR_REVIEWER_PIN=true`).
The prefix matches the backend setting, including `INFRA_GENERAL_PIN` (inherits `INFRA_PIN`).
Environment pins are startup defaults. Pins in broker config settings apply on SIGHUP;
file routing overrides remain the final per-row layer.
`pin:false` allows choices again unless `model_pin` is still set. No migration edit is needed:
existing backend/adapter rows without `pin` remain their defaults and now accept labels.

Dashboard Settings and `GET /actions/settings` expose the effective `pin`, `pinned` (including
`model_pin`) and `default_pin` alongside the backend and model pin. Each spawn logs a
`model selection` line naming the winner (`label`, `operator choice`, `row default` or `pin`),
backend, model and adapter. Ignored model labels also log that the pin won.

### Repository model pins

Set the models of a repo under Settings > Repos, or the `repo_model_pins` map in `routing-overrides.json`, to enforce a model across worker
rows, fix rounds, reruns and all MR review tiers:

```json
{
  "repo_model_pins": {
    "/srv/git/example-project*": "opus",
    "example/example-project*": "opus"
  }
}
```

Keys are case-sensitive shell globs (`*`, `?`, `[abc]`) or exact names. Workers match their **resolved
local checkout path**, not the disposable worktree or a ticket's unresolved `repo:` text. MR reviews
also match the forge `namespace/project`; issue workers and MR fix rounds also match their event's
project identifier. Include both local and forge forms when you need either form to match independently;
there is no implicit basename, URL or catalog expansion. Trailing slashes on identities are ignored.
If multiple patterns match, they must name the same model; conflicting models refuse the spawn rather
than depending on map order.

A value can also name one model for work and one for reviews: `{"work": "sonnet", "review": "opus"}`. A plain name
counts for both. Leave one out and the ordinary rules pick that model. Both are exact choices, never a minimum.

Models accept `opus`, `sonnet`, `haiku`, a full `claude-*` model id, or a usable spawn-registry backend.
Invalid values reject the entire reload, retaining the last good configuration. Config is operator-owned,
so registry backend pins are trusted without a ticket creator allowlist. The chosen model determines the
harness through registry metadata, including switching a Codex row to `cc` for `opus`. Capability and
`CODE_NONCLAUDE_OK` checks still apply. Pins override row pins, ticket model/harness labels, dashboard
one-run picks and review-tier model defaults. Ignored ticket model labels are logged. Usage-cap fallback
cannot switch a pinned repository to another provider. A tier that skips review still skips it.

The map reloads on the next spawn or SIGHUP like other routing overrides; running sessions retain their
launch route. The dashboard run detail's **Model reason** and the `model selection` log name the matching
repo pin. The row editor under Settings > Work keeps the map as it is.

`SPAWN_MODELS_JSON` names the registry file. Each backend is an entry under `backends`:

```json
{
  "backends": {
    "my-gateway": {
      "kind": "cloud",
      "model": "my-model-id",
      "base_url": "https://llm.example.com",
      "env": "/etc/eph-broker/my-gateway.env",
      "context_tokens": 200000,
      "effort": "high"
    }
  }
}
```

| Key | Meaning |
|---|---|
| `kind` | `cloud`, or `local` for a slow self-hosted model (its time limit is multiplied by `LOCAL_WALL_CLOCK_MULT`, default 4). Anything else isn't usable. |
| `model` | The model id sent to the backend. Required for `cloud`. Claude Code's opus, sonnet and haiku tiers all map to it. |
| `base_url` | Required for `cloud`. It becomes the worker's `ANTHROPIC_BASE_URL`, so the backend has to speak the Anthropic Messages API. |
| `env` | Optional path to a `KEY=VALUE` file the broker reads at spawn. Only `ANTHROPIC_AUTH_TOKEN` and `ANTHROPIC_API_KEY` are passed on to the worker. A `local` backend also reads its base URL and model from this file (or from `VLLM_CC_ENV`). |
| `context_tokens` | Optional. Sets `CLAUDE_CODE_MAX_CONTEXT_TOKENS`. |
| `effort` | Optional. Passed as `--effort`. |
| `adapter` | Optional harness for an explicit model/backend choice: `cc`, `hermes` or `codex`. Without it, a `codex` block selects Codex; otherwise `cc`. Does not change a row's default harness. |

`claude` always means native Claude Code and can't be redefined. A `cloud` backend whose `base_url` is exactly
`https://api.anthropic.com` counts as first-party: the code worker may run on it and the general worker keeps
the auto permission mode. That's also the way to run workers on an API key instead of the stored login. Any
other backend is non-Anthropic: the code worker refuses it unless `CODE_NONCLAUDE_OK=1`, and the general worker
loses the auto mode classifier ([security.md](security.md)).

Non-Anthropic Claude Code turns also get `ENABLE_TOOL_SEARCH=false`: their MCP tools must load up front
because these models cannot use Claude Code's ToolSearch to discover deferred tools. This applies to every
CC row, including inbox triage, inbox chat and the code browser, using the resolved backend on fresh,
resumed and fallback turns. Strict MCP configs and tool permissions are unchanged; no ambient connectors
are enabled. Native Claude and first-party Anthropic API turns keep the CLI's default behavior.
Set `CC_PRELOAD_MCP_TOOLS_NONANTHROPIC=0` in the broker environment to opt out and leave tool-search behavior
unchanged. The default is `1`. Hermes and Codex are unaffected.

### Claude Code compatibility with local backends

For CC turns whose resolved registry backend has `kind: "local"`, the broker sets
`MAX_THINKING_TOKENS=0`. This prevents CC from requesting extended-thinking content blocks that some
local Messages bridges reject. It applies to resumed turns and fallback turns too. Native and hosted
Claude turns retain their existing thinking settings; Hermes and Codex are unchanged.

CC also checks both process streams once a second for upstream HTTP 400 or `unrecognized_model`
diagnostics. It kills and reaps a stuck CLI on the first recognized rejection, captures the failed turn,
and returns a terminal failure instead of spending the wall clock or launching a warm re-prompt.
It does not treat ordinary assistant/tool output quoting an error as an API diagnostic. HTTP 429/529
still use the existing overload retry path. A failure does not imply rollback of any earlier tool work.

Both behaviors are configurable per row in `routing-overrides.json` (file-only, not ticket fields or
dashboard edits), and take effect on the next spawn:

```json
{"rows": {"inbox": {"cc_disable_thinking_local": true, "cc_fail_fast": true}}}
```

Both switches default to `true`; set either to `false` to opt that row out. The thinking switch is ignored
unless the turn actually uses a local backend, regardless of the row's default model/backend.

The compatibility setting is not a diagnosis of every rejected content type. Confirm a deployment's
specific rejection with a supervised CC verbose/debug turn and upstream request logs before declaring
the incident resolved. Do not put raw request content or credentials in ticket comments.

## Choosing the reviewer's model

`MR_REVIEW_ADAPTER` picks the reviewer's harness, `cc` (the default), `hermes` or `codex`. The hermes harness
needs a non-Anthropic backend for the reviewer; the Codex harness needs a Codex model
([The Codex harness](#the-codex-harness)).

By default the reviewer asks `FLEET_MODEL_SH` for agent `mr-reviewer`, so a non-Claude answer runs it on that
backend. `MR_REVIEWER_BACKEND` sets a backend default instead (`claude` means native Claude Code on the default model).

To review on native Claude Code with a model you pick, whatever `FLEET_MODEL_SH` says:

1. Set `MR_REVIEWER_MODEL` to a Claude model, e.g. `opus`.
2. Leave `MR_REVIEWER_BACKEND` unset, or set it to `claude`.
3. Set `MR_REVIEW_ADAPTER=cc`, because the hermes harness refuses native Claude.

A per-ticket `model:` label can't override this. To go back, remove the file pin (restores its startup default).
Set these in `broker.yaml` settings and send SIGHUP; the pin wins even for a full-tier review. This doesn't touch
`GENERAL_BACKEND`, which must stay unset (see [security-residual-same-uid.md](security-residual-same-uid.md)).

## Tiered MR review

With `MR_REVIEWER_MODEL` and `MR_REVIEWER_BACKEND` both unset, the reviewer's model is picked per MR from
the diff instead of being the same for every review, so review depth is proportional to risk:

| Tier | Default model | When it applies |
|---|---|---|
| `quick` | `haiku` (`MR_REVIEW_QUICK_MODEL_CODEX` on the Codex harness) | The diff is small (`MR_REVIEW_QUICK_MAX_DIFF_LINES`, default 20 changed lines), has no symlink/submodule/mode-only change, and EVERY changed path matches `MR_REVIEW_QUICK_PATHS` (a narrow plain-prose allowlist, by default `README`, `LICENSE`, `CHANGELOG`, `CONTRIBUTING`, `COPYING` and `NOTICE` files, bare or ending in `.md`, `.txt` or `.rst`, plus files with those endings under a `docs/` or `doc/` directory) and none matches `MR_REVIEW_QUICK_EXCLUDE_PATHS` (tests/build/dot-directory/prompt-module carve-outs excluded even on a prose extension, by default `tests/*,*/tests/*,.*/*,*/.*/*,CMakeLists.txt,*/CMakeLists.txt,*copilot-instructions*,charters/*,agents/*,*/agents/*,modules/*,*/modules/*,scopes/*,*/scopes/*,skills/*,*/skills/*`). Runs a short "does this break anything?" prompt instead of the full adversarial review. |
| `standard` | unchanged (`MR_REVIEWER_MODEL` / `FLEET_MODEL_SH`) | Everything that is neither `quick` nor `full`: ordinary code, including tests and build files. |
| `full` | `opus` | Any changed path matches `MR_REVIEW_FULL_PATHS` (agent-instruction/prompt-file globs, default `CLAUDE*.md,AGENTS*.md,FLEET.md,GEMINI.md,.claude/*,*/.claude/*,.codex/*,*/.codex/*,prompts/*,*/prompts/*,SKILL.md,commands/*.md,*/commands/*.md`) or one of cd.py's own Full-path glob categories for the MR's own repo (its generic sensitive/deploy categories plus any repo-specific one, e.g. eph-broker's "engine" category - read fresh per review via `cd._patterns`, so a site's `config/cd-tier.json` additions reach this tier too), or the diff is bigger than `MR_REVIEW_FULL_DIFF_LINES` (default 400 changed lines). |

Escalate, never downgrade: a `full` rule wins outright regardless of size or the quick-path list; `quick`
needs every rule to clear. Override a tier's model with `MR_REVIEW_QUICK_MODEL`, `MR_REVIEW_STANDARD_MODEL`
or `MR_REVIEW_FULL_MODEL`; widen the path lists with `MR_REVIEW_QUICK_PATHS` / `MR_REVIEW_QUICK_EXCLUDE_PATHS` /
`MR_REVIEW_FULL_PATHS` (comma-separated globs, matched against the full path and the basename,
case-insensitively; each env var ADDS onto its built-in list, and `MR_REVIEW_FULL_PATHS_REPLACE=1` makes
`MR_REVIEW_FULL_PATHS` the whole list instead); adjust the size
cutoffs with `MR_REVIEW_QUICK_MAX_DIFF_LINES` / `MR_REVIEW_FULL_DIFF_LINES`. `MR_REVIEWER_MODEL` or
`MR_REVIEWER_PIN=true`, if set, overrides every tier's model unconditionally. A backend default keeps
its backend instead of using a tier's native model. The tier is still computed and named on the MR note. An
operator's one-run model pick wins over a tier's model (an explicit choice beats a computed one). These can be
edited in broker config settings and applied with SIGHUP.

A `model:`, bare model, `hermes` or `codex` label on the MR's source ticket picks the worker for the ticket's own work.
The review ignores it, logs one `ticket labels skipped` line and runs on the review row's own harness and model. If a
review is refused before its reviewer starts, the broker comments on the source ticket that nobody reviewed the MR,
and why. A retry refused for the same reason does not comment again until a review has run or the broker restarts.

The `quick` tier's lighter prompt (`prompts/mr-review/quick.md`) needs its own operator sign-off
([prompts.md](prompts.md#signing)) before it runs; until then, a `quick`-tier review automatically falls back
to the standard review prompt (the full adversarial scope) while still using the tier's cheaper model.

## Choosing a row's harness

Every built-in worker row reads its own harness setting, `cc` (Claude Code) unless you set it:

| Row | Setting |
|---|---|
| code worker, issue intake | `CODE_CHANGE_ADAPTER`, `ISSUE_CODE_ADAPTER` |
| general worker | `GENERAL_ADAPTER` |
| MR reviewer | `MR_REVIEW_ADAPTER` |

A harness that can't run a row's capability refuses every spawn on that row and alerts; it never falls back to
`cc`. Hermes and Codex run every built-in worker row. Rows from `config/routes.json` always run on `cc`. Built-in
row harness settings
in broker config apply on SIGHUP for new routes.

For one ticket instead of a whole row, a `hermes` or `codex` label moves that ticket's worker, under the same
rules: only from a creator in `MODEL_LABEL_TRUSTED_CREATORS`, never on a row with a pinned backend, only for
`general` and `code`, and never both labels on one ticket.

## The Codex harness

The `codex` harness runs a worker's turns on the Codex CLI with its own ChatGPT login, instead of routing a
ChatGPT model through Claude Code. Each turn is one headless `codex exec --json` in the worktree, brief on stdin;
a forwarded event or the envelope re-prompt continues the same thread with `codex exec resume <thread id>`. The
worktree, branch, MR, test runner and result envelope are the same as on `cc`. How it works in detail is in
[adapters.md](adapters.md#the-codex-harness).

| Key | Meaning | If unset |
|---|---|---|
| `CODEX_ALLOW_PRERELEASE` | `1` lets `codex --version` match `CODEX_VERIFIED_VERSION` with a prerelease suffix attached (`0.164.0-rc1`), instead of refusing it outright. | A prerelease version is refused (fail-closed) |
| `CODEX_AUTH_FILE` | Absolute path of the Codex login file to use (normally the broker user's `~/.codex/auth.json` after `codex login`). Each worker's private home gets a symlink to it; the broker never reads or copies it. | Every Codex worker is refused |
| `CODEX_BACKEND` | The registry backend whose `codex` block gives the model when the row's own backend has none (see below). | The row's backend must have one |
| `CODEX_BIN` | The `codex` executable. | `codex` on `PATH` |
| `CODEX_HOME_ROOT` | Where the per-worker private `CODEX_HOME` directories go. Local disk: Codex keeps its thread files there. | `~/.cache/eph-codex-homes` |
| `CODEX_SANDBOX_NETWORK` | `1` gives write, code and general workers network access inside Codex's sandbox. An explicit allow rule for the `WORKER_READ_WRAPPER` script, `mcp-ro.sh`, `mcp-rw.sh` or `mcp.sh` also enables it unless denied. Auto grants and recall-only grants do not. The gate still judges every command. | Network off without an explicit MCP wrapper allow rule |

The model and reasoning effort come from a `codex` block on a backend in the registry file
([Models and backends](#models-and-backends)):

```json
{
  "backends": {
    "chatgpt": {"kind": "codex", "codex": {"model": "my-codex-model", "effort": "high"}}
  }
}
```

The harness uses the row's backend if that entry has a `codex` block, and otherwise the entry `CODEX_BACKEND`
names, so a row can be on `codex` while `FLEET_MODEL_SH` answers with a Claude model. `effort` is optional. A
malformed block, or no block at all, refuses the worker. A `codex`-only entry isn't usable by `cc` or hermes.

What each capability gets: `mr-review` runs in Codex's read-only sandbox; `write`, `code` and `general` run in
the workspace-write sandbox (writes confined to the worktree plus `/tmp` and `$TMPDIR`, network enabled
by an explicit MCP wrapper allow or `CODEX_SANDBOX_NETWORK=1`). Code and general explicitly allow the
`WORKER_READ_WRAPPER` script when one is set, which turns their network on; without one, or with auto/classifier
grants alone, it stays off.
Approvals are always off (`never`), since nobody could answer one. `code` also needs `CODE_NONCLAUDE_OK=1`, and
`general` sends every effectful call to the exec gate (`EXEC_GATE`), exactly as on hermes ([hermes.md](hermes.md)).
Anything else is refused. Codex has no per-turn tool-call cap, so the capability's time limit is the only hard cap.

Every tool call goes through eph-gate, the same rules a Claude Code worker of that capability gets, as a Codex
`PreToolUse` hook. Codex silently skips a hook it doesn't trust and lets a call through when a hook never answers,
so before each turn the broker records trust for exactly its own hook, asks Codex (`codex app-server`,
`hooks/list`) to confirm the hook is loaded, enabled and trusted, and runs the hook once to see it deny. If any
of that fails, the turn is refused and you get an alert. A Codex worker on a row with `USAGE_CAP_FALLBACK_ENABLED`
never takes the fallback chain, unless there is a [table of models](#the-table-of-models): then any model may have a fallback.

## Who counts as an agent

`config/provenance.json` (template `config/provenance.example.json`, loaded by `provenance.py`) decides which
ticket authors are agents rather than people, so the broker doesn't treat its own comments as human input. It
needs all five keys (empty lists are fine): `agent_basenames`, `handoff_doers`, `agent_pattern`,
`untrusted_authors`, `handoff_parked_labels`. An unknown key or a malformed file stops the broker.

## Signing in with OpenID Connect

By default the broker has no login. A proxy in front signs people in and sets the user and group headers named under
[Live transcripts](#live-transcripts). With `BROKER_AUTH_MODE=oidc` the broker does it itself, with any OpenID Connect
provider. Your proxy then only has to do TLS, and identity headers count for nothing, whoever sends them.

1. At your provider, add a confidential client (one with a secret) for the authorization code flow. Its redirect URL is
   the broker's public address plus `/auth/callback`, here `https://broker.example.com/auth/callback`. The provider
   decides who may sign in to this client, and everyone it lets in can read the dashboard. So limit the client to the
   right people there.
2. Make sure the **id token** has the user's name and groups. The broker doesn't ask the userinfo endpoint. Some
   providers need an extra scope or a claim mapping for the groups.
3. Put the settings in `config/site.conf`:

   ```sh
   BROKER_AUTH_MODE=oidc
   BROKER_OIDC_ISSUER=https://idp.example.com/realms/main
   BROKER_OIDC_CLIENT_ID=eph-broker
   BROKER_OIDC_PUBLIC_URL=https://broker.example.com
   BROKER_STREAM_GROUP=broker-viewers
   BROKER_ACTIONS_GROUP=broker-admins
   ```

   and the client secret in the broker's environment file as `BROKER_OIDC_CLIENT_SECRET`.
4. Restart the broker and open the dashboard. A wrong or missing setting stops the broker at startup and says which one.

`BROKER_OIDC_ISSUER` has to match the `issuer` in the provider's `/.well-known/openid-configuration` exactly, also the
slash at the end. When a sign-in fails, the page only says so (503 while the provider does not answer).
The reason is in the log, on a line that starts with
`oidc:`. A provider certificate from your own CA has to be in the system's trust store, or in the file `SSL_CERT_FILE`
names.

The groups work as before: `BROKER_STREAM_GROUP`, `BROKER_ACTIONS_GROUP` and `BROKER_MODULE_<NAME>_GROUP` each name one
group. The header settings and the proxy secret are not used in this mode.

A session lasts 12 hours (`BROKER_OIDC_SESSION_MAX_AGE_S`) and survives a restart. "Sign out" at the bottom of the
page (`/auth/logout`) ends it. That signs you out of the broker, not of the provider. To sign
everybody out, stop the broker, delete its sessions file
(`BROKER_OIDC_SESSIONS_PATH`) and start it again.

Scripts that read the broker's status can't sign in, so give each one a token. List them in `config/site.conf` as
`name=VARIABLE`, and put the tokens themselves (at least 16 characters) in the environment file under those variables:

```sh
BROKER_READ_TOKENS=n8n=N8N_READ_TOKEN,backup=BACKUP_READ_TOKEN
```

```sh
curl -H "Authorization: Bearer $N8N_READ_TOKEN" https://broker.example.com/state
```

A token opens `/state`, `/dash`, `/runs/<key>` and `/fleetctl/status`, nothing else. With [access rules](#access-rules) it
opens what the rules for its name say.

**To turn it off again**, remove `BROKER_AUTH_MODE` (or set it to `headers`) and restart. First put the sign-in back in
your proxy: in header mode the dashboard is open to everyone who can reach it, unless there are access rules.

## Access rules

By default three kinds of settings each open one thing to one group: transcripts, actions and modules. Everything else is
open to whoever reaches the broker. A rules file replaces that: a **rule** gives a person, a group or a script a **role**,
on some agents and work, until some date. [access-design.md](access-design.md) has all roles and permissions.

### The Access page

**Settings > Access** on the dashboard makes and changes the rules. Without a rules file it is there for whoever may press the
action buttons, and it lists what your group settings do today and which first rules they become. **Start with these rules**
writes the file, with you as the first admin. Nothing changes for anybody until then. Do steps 1 to 3
[below](#the-rules-file-by-hand) first: the page refuses to start when the proxy secret doesn't come with every request, and
it names the scripts that would stop working. With `BROKER_ACCESS_FILE=off` there is no Access tab.

With rules it is there for people with `broker.roles`:

- **Who:** each group, person and script with its roles, where they count and when they end. The panel says in plain words
  what somebody can do in all. People show up once they came by, and you can add a name before that.
- **Agents:** who sees which agent.
- **Roles:** your own roles, made as a copy of another one.
- **Log:** every change with who made it, refused tries, and actions. It has its own permission, `broker.log`.
- **View as:** the site as a group, a person or a script gets it. The broker answers with their rights, and nothing can be
  changed or sent while it is on. For a person it uses the groups from their last visit.
- **Edit the file:** the same file as text, with mistakes marked at the line. Comments (keys that start with `_`) stay.

A save is refused when the file changed in the meantime, when it has a mistake, or when you would lose `broker.roles`
yourself. Undo puts the version from before back. The broker has to be able to write in the folder of the file. If it
can't, the page only shows the rules.

For this the broker keeps a small file, `access/access-seen.json` beside its journal: name, groups and last visit of the
people who came by, when each token was last used, and when an agent was first seen. Delete it any time, it fills up again.

### The rules file by hand

Before you write the file:

1. **With a proxy that signs people in**, let it send the proxy secret on every request, not only for actions
   (`BROKER_ACTIONS_PROXY_SECRET_ENV`, `BROKER_ACTIONS_PROXY_HEADER`), and strip a client's own copy. A user header without
   the secret counts for nothing once there are rules. With `BROKER_AUTH_MODE=oidc` the proxy needs no secret.
2. **Give each script a token.** Scripts that read `/state` or `/runs/<key>` without a name stop working. The log says
   which ones do it, once a day. List the tokens in `config/site.conf`, and put the tokens themselves (at least 16
   characters) in the environment file:

   ```sh
   BROKER_ACCESS_TOKENS=wall-screen=WALL_SCREEN_TOKEN
   BROKER_ACCESS_ADMIN=person:kim
   ```

   `BROKER_ACCESS_ADMIN` is always admin while there are rules, for the day a group turns out to be empty.
3. Restart the broker.

Then write `access.json` in `CONFIG_DIR` (or where `BROKER_ACCESS_FILE` says, best a folder with nothing else in it, so that
[workers can't read it](security.md#access-rules)):

```json
{
  "version": 1,
  "rules": [
    {"group": "broker-admins", "role": "admin"},
    {"group": "staff", "role": "operator"},
    {"person": "alex", "role": "operator", "where": {"work": ["repo:garden-site"]}, "until": "2030-01-31T23:59Z"},
    {"token": "wall-screen", "role": "read-only"}
  ]
}
```

The broker reads it within a second, and again after every change. Write a temporary file and rename it, so that it never
sees half of one. At least one rule without an end date has to make a person or a group `admin`.

- **A mistake never opens anything.** With a typo in the file, or when it is gone, the last good rules stay in force, also
  after a restart. The log names the line. If there never were good rules, only `BROKER_ACCESS_ADMIN` gets in.
- **A name that nobody knows is a warning in the log**, not a mistake: a kind without a routing row, a repo that no setting
  or listing has, an agent or box that is not in the fleet registry. Look for these after an edit, above all in an `except`
  list, where a typo hides nothing.
- **To go back to the group settings**, set `BROKER_ACCESS_FILE=off` and restart. Deleting the file is not enough.
- **Limited rules hide without a trace.** Somebody whose rules leave out an agent or some work finds neither in any list,
  count or error of the broker. A title or status line that names a hidden agent is left out. A ticket that waits has no
  known repo yet, so with rules for some repos it shows up once its run starts.
- **The Agents tab follows the same rules**, for each agent and each button. Its own group (`BROKER_MODULE_AGENTS_GROUP`)
  still decides who gets the tab at all, and `AGENTDIR_ANSWER_USERS` is not used any more: give `agents.answer`. Upgrade the
  viewer together with the broker. An older one, or [another module](modules.md#module-server-contract) that can't filter,
  stays closed to people with limited rules. The live terminal follows them too once its server has a
  [key for passes](agent-directory.md#passes-from-the-broker). Until then the pane server's own group decides.
- **An open transcript closes within seconds** when the right to it ends.
- `BROKER_STREAM_GROUP` and `BROKER_ACTIONS_GROUP` are not used any more, the log says so once. A module's own group still
  counts on top of the rules.

## Live transcripts

Streaming a running worker's transcript to the dashboard is off by default. For Claude Code the stream reads
the CLI's own session file under `~/.claude/projects/`. For Codex the broker writes its own record as events
arrive: what the agent says, its reasoning summaries (only when `CODEX_REASONING_SUMMARY` asks for them), the
command lines it runs with their exit codes and the last 3000 characters of their output, a diff for each file
it edits inside the worktree, its plan items and the names of the MCP tools it calls. Every piece goes through
the same secret redaction as failure captures; diffs are taken between the redacted old and new file, so a
secret split across hunks is still caught. MCP tool arguments and results are never written. That is the same
audience and roughly the same content as the Claude Code session file, which is served as is. Hermes workers
show no transcript.

| Key | Meaning |
|---|---|
| `BROKER_STREAM_ENABLED` | `1` or `true` turns on `/stream/*` and gives each worker a session id. |
| `BROKER_STREAM_GROUP` | The group allowed to watch. Required when streaming is on; unset means every request gets a 403. |
| `BROKER_STREAM_USER_HEADER`, `BROKER_STREAM_GROUPS_HEADER` | The headers your auth proxy sets for the user name and group list. Required; your proxy must strip client-sent copies. |
| `BROKER_STREAM_GROUPS_SEP` | Separator for the group list (default `\|`). |

### Thinking summaries

Set `CC_SHOW_THINKING_SUMMARIES=1` in the **broker's** environment to add
`"showThinkingSummaries": true` to every Claude Code worker's `--settings` JSON, including resumed turns.
Unset, `0`, or other non-true values omit the key entirely; this does not override a deliberately loaded
user setting. Accepted true values are `1`, `true`, `yes`, `on` (case-insensitive).

The OSS default is **off**: not every user wants additional model summaries retained in session files or
shown to transcript viewers. Opt in when that debugging visibility is useful. This requests API-side
summaries, not raw private reasoning, and does not enable dashboard streaming or change its authorization.
The dashboard already renders non-empty thinking as expandable cards; empty/signature-only and redacted
blocks remain plain “Thought” rows. Enabling it cannot recover text from old empty blocks.

Codex has its own knob, `CODEX_REASONING_SUMMARY` (also off by default, see [settings](settings.md)): set it to
`auto`, `concise` or `detailed` and the broker's Codex transcript records the summaries Codex returns. An
unknown value refuses every Codex turn before Codex starts, with an error naming the knob. Hermes is unchanged.
Codex's parser takes final `agent_message` events, and
hermes' parser takes the final `result`; their failure captures filter other record types rather than
providing thinking to this dashboard. Hermes supports a backend `supports_reasoning` override, but that is
not a thinking-summary setting.

#### Post-merge ops canary

Ops reports installed Claude Code **2.1.318**. The checked-in JSONL regression fixture exercises replay and
dashboard rendering; it is representative test data, **not live installed-CLI evidence**. After merge,
ops must run the following as the dedicated broker OS user in a disposable directory, using its existing
Claude Code login (this makes a paid model call):

```sh
claude --version
sid=$(python -c 'import uuid; print(uuid.uuid4())')
claude -p --model sonnet --effort high --max-turns 2 --session-id "$sid" \
  --setting-sources '' --settings '{"showThinkingSummaries":true}' --output-format json \
  'Without tools: solve SEND + MORE = MONEY with distinct digits and explain how you checked it.'
python - "$sid" <<'PY'
import glob, json, os, sys
paths = glob.glob(os.path.expanduser("~/.claude/projects/*/" + sys.argv[1] + ".jsonl"))
assert len(paths) == 1, paths
blocks = [b for line in open(paths[0]) for b in
          (json.loads(line).get("message", {}).get("content", []) or []) if isinstance(b, dict)]
summaries = [b["thinking"] for b in blocks
             if b.get("type") == "thinking" and str(b.get("thinking", "")).strip()]
assert summaries, "No non-empty thinking summary: do not enable fleet-wide"
print("non-empty thinking summaries:", len(summaries), "lengths:", [len(s) for s in summaries])
PY
```

Record the version and the nonzero summary count/lengths in the MR/ticket (not signatures or sensitive
transcript content). Then set `CC_SHOW_THINKING_SUMMARIES=1` for the broker, restart it through the normal
ops procedure, and run a harmless CC worker ticket. With streaming configured, open its dashboard
transcript, expand **Thinking**, and confirm readable non-empty text; replay the completed session and
confirm the same text. An empty row, signature alone, or successful final answer is **not** a passing
canary. If it fails, leave the knob off and report the CLI version and result. Unset the knob to roll back.

## Dashboard actions

Off by default, and the dashboard stays read-only until you turn them on. With them on, someone in
`BROKER_ACTIONS_GROUP` gets buttons to cancel a run, send a live run a message, run a finished ticket again
(on its usual model or one you pick), pause and resume new runs, retry or abandon a launch a restart left
unsettled, and change each row's backend, model and concurrency cap. Each one goes through
`POST /actions/<verb>`.

With the broker's [own sign-in](#signing-in-with-openid-connect) you need only `BROKER_ACTIONS_ENABLED` and
`BROKER_ACTIONS_GROUP`, because the session takes the place of the headers and the secret. The proxy setup from here on
is for the default header mode.

The broker listens on 127.0.0.1 by default, but anything else on that host can still reach it and set any header it
wants, so trusting a username header alone isn't enough. Your proxy also sends a secret the broker checks, which
proves the request came through the proxy's SSO-protected route.

That last part matters. The secret only tells the broker "this came through the proxy", not "this person logged
in". Webhooks (`/event`, `/webhooks/gitlab`, `/webhooks/github`) can't sit behind SSO, so if the same proxy fronts them:

- Add the secret ONLY on the route that runs your SSO check. Never on a route that skips it.
- On every route that skips SSO, strip the username and groups headers a client might send.

Otherwise anyone who can reach the webhook route can claim to be in `BROKER_ACTIONS_GROUP`.

| Key | Meaning |
|---|---|
| `BROKER_ACTIONS_ENABLED` | `1` or `true` turns the actions on. |
| `BROKER_ACTIONS_GROUP` | The group allowed to act. Required; unset means every action gets a 403. Uses the same `BROKER_STREAM_USER_HEADER`, `BROKER_STREAM_GROUPS_HEADER` and `BROKER_STREAM_GROUPS_SEP` as live transcripts. |
| `BROKER_ACTIONS_PROXY_SECRET` (`BROKER_ACTIONS_PROXY_SECRET_ENV`) | The secret your proxy adds on its SSO-protected route. Required, at least 16 characters; unset or shorter means every action gets a 403. |
| `BROKER_ACTIONS_PROXY_HEADER` | The header that carries it (default `X-Broker-Proxy-Secret`). |
| `BROKER_ACTIONS_AUDIT_HANDLE` | Optional. Every action is also sent here as a message through `notify` (see [Notifications](#notifications)). |

With Caddy and an SSO forward-auth, the broker's site block looks like this. The webhook route skips SSO, so it
gets no secret and drops any identity headers a client sent. The SSO route drops a client's copy of the secret
and adds its own:

```caddy
broker.example.com {
	@webhooks path /event /webhooks/* /forge/*
	handle @webhooks {
		request_header -X-Auth-Username
		request_header -X-Auth-Groups
		request_header -X-Broker-Proxy-Secret
		reverse_proxy 127.0.0.1:8787
	}
	handle {
		forward_auth sso:9000 {
			uri /auth/verify
			copy_headers X-Auth-Username X-Auth-Groups
		}
		request_header -X-Broker-Proxy-Secret
		reverse_proxy 127.0.0.1:8787 {
			header_up X-Broker-Proxy-Secret {env.BROKER_ACTIONS_PROXY_SECRET}
		}
	}
}
```

This needs Caddy 2.11.2 or newer. Caddy 2.10.0 through 2.11.1 keep a client's own `X-Auth-Groups` when the SSO
server answers without one, so a logged-in user outside the group could add themselves to it
([Caddy advisory GHSA-7r4p-vjf4-gxv4](https://github.com/caddyserver/caddy/security/advisories/GHSA-7r4p-vjf4-gxv4)). The same goes
for live transcripts, which trust these headers too. On another proxy, make sure the SSO step replaces those
headers rather than appending to them: the broker refuses a request that carries any of them twice.

The dashboard and every JSON reply send `X-Frame-Options: DENY` and `Content-Security-Policy: frame-ancestors
'none'`, so another site can't frame the dashboard and trick a click onto a button.

Then set `BROKER_STREAM_USER_HEADER=X-Auth-Username`, `BROKER_STREAM_GROUPS_HEADER=X-Auth-Groups`, and
the same secret in the broker's environment.

Every action is logged as a `WEB-ACTION user=... verb=... target=... result=...` line, sent as an
`action.taken` event when the [events webhook](events.md) is on, and sent to `BROKER_ACTIONS_AUDIT_HANDLE` when
that is set. One that fails partway is recorded as `error-<what went wrong>`. A refused one always logs
`WEB-ACTION REJECT` with the reason, and at most one refusal a minute also goes to the event and the handle, so
someone probing shows up without flooding either.

What each action does:

- **Cancel run** kills the worker's turn and closes it. The ticket counts as finished, so later edits don't start
  it again on their own, and any update that arrived during the turn is dropped. **Run again** starts it.
- **Message** reaches the worker right after its next tool call, framed like a ticket comment from you. Claude
  Code and Codex workers get a `PostToolUse` hook each turn that adds the message to the model's context; a
  message the worker never sees mid-turn (the turn ends first, or the harness is Hermes, which has no such hook)
  arrives at the start of its next turn instead, never both. The conversation view shows each message as
  **Queued** until the worker reads it, then moves it to the moment it landed. Set `BROKER_STEER_MID_TURN=0` to
  always wait for the next turn. Queued messages and their delivery records live under `BROKER_STEER_ROOT`
  (default: a `steer` folder beside `EVENTS_LOG`), one folder per ticket; the records stay so an ended run's
  conversation still shows them. Put that folder outside `/tmp` and `$TMPDIR` (the default is under `$TMPDIR`):
  a Codex sandbox can write there, and so could reach other tickets' inboxes
  ([same-uid residual](security-residual-same-uid.md)). A message only goes to the main agent: a tool call made
  inside a Claude Code subagent never takes it, so it waits for the main agent's next tool call or the next turn.
  Each message includes its id and asks for a short reply. The broker attaches the first nonempty assistant
  text after delivery beneath the message as **Worker reply**, with a **Replied** pill. This is automatic
  attribution, not proof the worker followed the feedback. Messages delivered together share that next text;
  tools, reasoning and empty output do not count. No text leaves the message read but unanswered. Replies
  are plain text, capped at 4000 characters, recorded once per message as `state: "reply"` in the same
  `log.jsonl`, and retained for history alongside older queued/delivered-only records. Claude Code uses the
  timestamped main-session transcript regardless of `BROKER_STREAM_ENABLED`; Codex uses completed
  agent-message events. Neither requires an open viewer. Hermes assembles the first assistant message's
  text deltas through its tool-use boundary or completed result, then records it at the end of the next turn.
  Unanswered messages expire with the worker, not into a later run. No worker-supplied reply id is accepted:
  the broker selects only ids it queued for that subject. The inbound text remains delimited UNTRUSTED data.
- **Run again**, **pause new runs** and **retry / abandon** use the same code as `/rerun`, `/drain` and
  `/reconcile`. The model menu next to **Run again** runs that one run on the model or backend you pick, ahead
  of any `model:` label on the ticket. A row that pins its model (`pin:true`, `<ROW>_PIN` or `model_pin`) refuses
  the pick; change the row instead.
- The table under **Settings > Work > Kinds**, for somebody without `broker.setup` or before the settings of the older files
  moved, edits the [routing overrides file](routing-overrides.md): each row's
  default `backend`, `model_pin` and explicit `pin` policy. It distinguishes **Overridable default** from **Pinned**.
  Below the table is the `row_concurrency` cap per group. **Default** removes your change and puts
  back the environment value. New runs pick the change up; running ones keep what they started with. The
  broker needs write access to that file and its directory, otherwise the card says so and stays read-only.
  The harness and the repository lock scope can only be changed in the file itself, since they change what a worker may do.
  `trusted_creators` is under All settings, which needs `broker.setup`. A `model_pin` must be `opus`, `sonnet`, `haiku`, a full `claude-*`
  id or a registry backend; an empty value is refused (send `null` for the default). The audit line names
  what the file actually changed, for example `target=code.model_pin:opus,cap.code:1`; a save too big to fit
  that line is refused. The settings group can move any row onto a non-Anthropic backend, so only put
  operators in it ([security.md](security.md)).
- Settings edits refuse to overwrite a hand edit that landed while they ran (reload and try again), and follow
  a symlinked overrides file to its target. The rewritten file keeps its mode but takes the broker's owner
  and group.

## The dashboard

Optional native UI tabs can run as separate supervised processes. Set
`BROKER_MODULES` and each module's `BROKER_MODULE_<NAME>_CMD` or `_UPSTREAM`,
`_GROUP`, and optionally `_SOCKET`, `_LABEL`, `_MAX_STREAMS`, `_VERSION_FILE`,
`_DISABLED_FILE`. All unset means no routes, tabs or threads. The complete
[module configuration and authoring guide](modules.md) includes a runnable
stdlib example, proxy/auth requirements, hot reload and the Fleet quick-view hook.

`/dash` is read-only unless [dashboard actions](#dashboard-actions) are on. The **Now**, **Runs** and **Queue** views cover the broker's own work
([operations.md](operations.md)). The **Fleet** view is optional, for long-running agents you operate yourself; it reads:

- `FLEET_STATUS_PATH`: one JSON status file for all agents, written by your own generator;
- the `FLEET_MODE:` line in the file at `FLEET_MD_PATH`;
- `SUPERVISOR_STATUS_PATH` if set, for health flags.

A supervisor session with `"pane_state": "dialog"` (or the older `"prompt_dialog": true`) or
`"pane_state": "unsent"` shows **Needs you at the pane** (a warning) instead of Working, in the Fleet
table and in the Agents tab list and detail header. These follow the pane classifier's names
([fleetctl.md](fleetctl.md#pane-classifier-and-gates)): a harness dialog such as a permission prompt or
menu, or text typed into the prompt and never sent. The fleetctl supervise sweep writes `pane_state`
for its Claude Code sessions ([status file](fleetctl.md#status-file)), so point `SUPERVISOR_STATUS_PATH`
at `FLEETCTL_SUPERVISE_STATUS_PATH`, or at a supervisor that writes the same field. The Agents tab
reads the same file in the viewer module (`SUPERVISOR_STATUS_PATH` in its environment) on each
presence poll and ignores a file older than 180 seconds. A session reported dead (`"alive": false`)
never shows it. The copy-to-attach chip copies
`fleetctl attach <agent>`, which reaches the agent on its own tmux server.

### Agents on other boxes

The Fleet view can also show the agents that `python3 -m fleetctl serve` looks after on other boxes. Set up the
[signed status requests](security.md#status-requests-from-another-box) first: the broker needs `FLEETCTL_API_KEY_ENV` and
the key as well. Then list the boxes, each with its `BROKER_HOST` and the address of its control plane:

```sh
FLEET_CONTROL_PLANES=[{"host": "box-b", "url": "https://box-b.example.com"}]
```

While something polls `/state`, the broker asks each box in the background, at most every 15 seconds. The page never waits
for a box, so another box's agents appear a few seconds after the first load. Rows are merged by agent name:

- An agent another box looks after replaces a local row that is stood down, down or unknown. The role, configured model
  and notes stay those of the local row. An agent alive here keeps its local row.
- When two boxes both say an agent is alive, the row names both and warns **Running on 2 boxes**. Set `BROKER_HOST` here
  too, or this box is called "this box".
- When a box doesn't answer, or its last sweep is more than 3 minutes old, its agents keep their last values with their
  age, such as "Working, 5m old". Flags go after 3 minutes. Such an agent is never shown as down.

A bad entry is left out and logged as an error. Everything a box sends is treated as untrusted text. Changes to the setting
or the key need a restart.

### Container TFAs

Set `FLEET_CONTAINER_SOURCE` to a JSON file based on `config/fleet-containers.example.json` to add
running Hermes containers alongside the existing status-file (tmux) source. Leave it unset to keep
the existing Fleet API output and perform no Docker discovery. TFA rows show a `tmux` or `container`
badge, pool bot when provided, configured model, NOW.md line and age when available.

The source requires a `label` selector (`key` or `key=value`), a literal `name_prefix`, or both
(both must match). There is no built-in site name or image filter. `pool_label` optionally names the
Docker label holding the pool bot. `config_path` is the absolute container path to Hermes `config.yaml`;
`workspace` is its absolute workspace directory. The JSON file is reread after the 15-second Fleet
cache expires; changing the configured source path takes effect immediately.

Discovery uses only `docker ps` and a field-projected `docker inspect`, each with a three-second
timeout. It never executes inside containers, requests their environment, or modifies Docker state.
Only files exposed through local mounts are readable: `model.default` from config.yaml and the first
non-empty, non-heading line of workspace/NOW.md. Symlink escapes from mounts are refused. YAML uses
the broker's existing optional PyYAML loader; without it a JSON-formatted config.yaml still works,
otherwise the model is unknown and a warning is logged. Missing mounts/files leave fields unknown,
not inferred. Image-only files cannot supply these fields. Use a local Docker daemon, not a remote
context: mount sources are resolved on the broker host. Make those sources readable to the broker.
Docker access itself is privileged; this
feature does not change daemon permissions or grant workers Docker access.

Container age is time since start; the table's last-edit age is NOW.md's mtime. Models from config are
configured, not evidence of the running model. Container rows do not inherit tmux supervisor verdicts
or attach commands. Discovery failure leaves the status-file rows visible and shows a source error.
Container rows can also be displayed without a status file. A container replaces a same-name legacy
TFA row; a standing agent's identity always wins a name collision. The combined view retains the
200-agent limit. Merging, releasing and enabling a deployment's selector remain operator actions.

### Models in the dashboard

Both the run views and Fleet show a model, and both are careful about what that model means.

- **Runs** shows the model the broker actually launched that worker with, recorded when the turn starts
  (the resolved one, after any backend or per-ticket model selection). The harness and backend ride along
  when they are set. A worker from a payload that predates this reads `model unknown`.
- **Fleet** can only show what its status file tells it. An agent row's `model` is the model your generator
  reports as the configured, mode-resolved one; the dashboard says so in the chip's tooltip rather than
  presenting it as a running process. To show what an agent is *actually* running, have your generator add
  `runtime_model` (and optionally `runtime_model_at`, epoch seconds or ISO-8601) to each row. The dashboard
  then shows that model, and falls back to the configured one (tagged `stale` when the reading or the whole
  file is older than `FLEET_STALE_S`, 300 seconds) otherwise. An agent with neither field shows a dash. Neither field is required, and a row that lacks them renders exactly as before.

Apart from the opt-in Docker inventory above, nothing in the dashboard probes a process itself: it never
runs host `ps`, reads a transcript or calls a model. It renders the metadata it is given, and shows a
quiet dash when it has none.

The status file's `agents` list includes both standing agents and temporary fleet agents (TFAs).
Producers mark rows with `agent_type: "standing"` or `agent_type: "tfa"`; omitted types retain the
legacy standing-agent behavior. TFA `name` is the session owner, not the pool bot identity. Merge
active session leases into this list, excluding free leases and non-session owners, and deduplicate
owners (standing registry entries take precedence). A lease establishes identity only: leave
`running`, `runtime`, `model`, context and status fields null unless current authoritative metadata
supplies them. Never derive health from process existence or expose lease env paths or private prompts.
The Fleet view can filter standing agents and TFAs. A TFA without liveness or activity metadata reads
**Unknown**, not Idle or No session; stale roster data clears TFA liveness. Stood-down agents fold into a
"Show N stood-down agents" row.

**Working on** shows each row's `status` (or `state`) line. Add `status_source: "now"` when that line is the
agent's own one-line note written for humans (for example a `NOW.md` it keeps in its working directory), or
`status_source: "state"` when your generator scraped it from `STATE.md`; the dashboard mutes a `state` line so
you can tell a real status from a guess. The context bar fills against `context_ceiling` (or
`context_window` when there is no ceiling), with a tick at `context_floor`; send `context_tokens` as an
absolute count, and a row with only a percentage shows the percentage.

The broker can own keeping `FLEET_STATUS_PATH` fresh for you: set `FLEET_STATUS_GEN` to an executable that
(re)writes it, and the broker runs it in the background (never on the request thread) at most once every 60
seconds, with a 30s timeout, whenever something polls `/state`. The broker invokes it as
`FLEET_STATUS_GEN <FLEET_STATUS_PATH>`: the generator must write its output to `argv[1]`, not to some
default path of its own (a generator whose own default output path is relative resolves it against the
*broker's* cwd, which is not `FLEET_STATUS_PATH`). A slow, failing or hanging generator is logged
and otherwise ignored; the fleet tab just keeps showing whatever it last wrote (or "stale"/"not configured"
as before). Unset `FLEET_STATUS_GEN`, or unset `FLEET_STATUS_PATH`: nothing runs it, same as before this
existed, so bring your own timer/cron, or have an external job write the file directly.

Each agent is expected to keep a `STATE.md` (and optionally a `TASKS.md`) in its working directory. An agent
that stays busy for 3 hours without touching either file is flagged as silent. The dashboard has no login of its
own by default, so put an authenticating proxy in front of it or turn on [the broker's sign-in](#signing-in-with-openid-connect).

## Other examples in `config/`

- `routes.example.json`: a starting point for `routes.json`, your own agent types ([routes.md](routes.md)).
- `inbox-accounts.example.json`: mail accounts for a mail-triage row. No such row or prompt ships, so nothing reads
  mail until you build one.
- `deploy-paths.example.json`: maps repos to a deploy hand-off; only read when `CD_ENABLED` is on
  ([cd-deploy-paths.md](cd-deploy-paths.md)).
- `cd-tier.example.json`: path globs that force the strictest review tier (no auto-merge) in `cd.py`. Copy it to
  `cd-tier.json` and put in your own repos and paths ([cd-deploy-paths.md](cd-deploy-paths.md)).

<p align="center"><img src="assets/icon/eph-broker.svg" alt="" width="96" height="96"></p>

<h1 align="center">eph-broker</h1>

<p align="center">
  <b>Turn a ticket into a merge request you can review.</b><br>
  A short-lived coding agent makes a commit, the broker opens the merge request, and a second agent reviews it. You decide whether to merge.
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#features">Features</a> ·
  <a href="docs/install.md">Install guide</a> ·
  <a href="#configuration">Configuration</a> ·
  <a href="#docs">Docs</a>
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-GPL--3.0--or--later-blue" alt="License: GPL-3.0-or-later"></a>
  <img src="https://img.shields.io/badge/python-3.9%2B-blue" alt="Python 3.9+">
  <img src="https://img.shields.io/badge/docker-compose-blue" alt="Runs with Docker Compose">
</p>

```text
 ticket or GitLab issue                         you
          |                                      ^
          v   webhook                            | merge, or ask for changes
  +----------------+  batch, route   +----------------------+
  |   eph-broker   | --------------> |  worker (throwaway   |
  | (one process,  |                 |  git worktree, one   |
  |  stdlib only)  | <-------------- |  agent CLI session)  |
  +----------------+   local commit  +----------------------+
          |
          | pushes a fresh branch, opens the MR
          v
     GitLab merge request  --->  second agent reviews it
```

It is for people who already file work as tickets and want an agent to take a first pass at the small ones. It runs on one Linux host, uses only the Python standard library, and keeps you in charge of every merge. Workers never push; only the broker does, and only to a fresh branch.

**Real code changes need a paid or otherwise funded agent account.** The default agent is [Claude Code](https://www.anthropic.com/claude-code), installed and logged in as the broker's OS user. [hermes-agent](docs/hermes.md) is also supported. The preview below needs no account, repo or token.

Workers with a configured `ZBUS_ENV` may DM fleet bots using `AGENT_DM_RECIPIENTS` (default `*-bot@*`), except `AGENT_DM_DENY` (default `*-driver-bot@*`, deny wins). This does not create bus identities or allow channel posts. The Hermes general arm allows a valid DM before the exec judge; other commands still go through the judge. See [settings](docs/settings.md).

## Quick start

You need Linux, git, and either Python 3.9+ or [Docker Engine](https://docs.docker.com/engine/install/) with the [Compose plugin](https://docs.docker.com/compose/install/linux/). Allow about 10 minutes.

```sh
git clone https://github.com/mdbook/eph-broker
cd eph-broker
docker compose up --build -d
```

Open [the dashboard](http://127.0.0.1:8787/dash.html). [Health](http://127.0.0.1:8787/health) should show `"ok": true` and no live workers. If `docker compose ps` is not healthy, check `docker compose logs broker`. Port 8787 must be free. Stop with `docker compose down`; add `-v` to delete the preview state.

No Docker? From the same checkout, no packages needed:

```sh
BROKER_SITE_ENV=/dev/null BROKER_CONFIG=config/demo/broker.example.json python3 app.py
```

Use the same links, Ctrl-C to stop. State goes in `demo-state/`. Run it from a clean shell without broker tokens, because real environment variables override the example.

**This previews the service, not a first merge request.** It uses the shipped [demo config](config/demo/broker.example.json) with no secrets, no repo access and no agent CLI. Webhooks are refused while their tokens are unset, and nothing is sent to an AI provider. There is no published image yet, so Compose builds locally. More in the [Docker guide](docs/docker.md).

### Going further: real code changes

The shortest supported path uses GitLab issues. It needs more than a service start:

- [bubblewrap](https://github.com/containers/bubblewrap) (`bwrap`) on the host. It sandboxes the workers, and the broker refuses to start without it.
- Claude Code logged in for a dedicated broker user, on an account that can pay for workers.
- A GitLab project and a bot with Developer access and an `api` token.
- A local checkout of that project with an HTTPS origin, a push credential and a git identity.
- Your allowed issue authors, bot account names and approved worker prompts.
- A reverse proxy and a GitLab issue webhook.

The [first merge request checklist](docs/first-merge-request.md) walks through every step and check. Allow 30 to 60 minutes once the accounts are ready, plus agent run time. I don't promise a ten-minute first MR. Vikunja users also need the bridge and an n8n workflow, covered in the same guide.

## Configuration

Settings are environment variables plus a few JSON files in `config/`. Start from the examples (`config/site.example.conf`, `config/provenance.example.json`) and keep secrets out of `site.conf` and git. An older install's `site.env` (the file's previous name) is still read when there is no `site.conf`.

**Operator config is separate from code.** The RPM sets `BROKER_CONFIG_DIR=/etc/eph-broker` in the service.
That directory holds `broker.yaml` or `broker.json`, `site.conf` and all site JSON files (including constraints
and routes). The first upgrade from an older RPM copies the existing `/opt/eph-broker/config` there
**before** replacing packaged files. Signed prompts and `approved-prompts.json` stay with the package,
so prompt releases take effect without copying files into site config. Old seeded prompt copies are ignored.
New installs copy shipped defaults once. Initialization merges only missing paths, preserving existing operator
files and their modes/ownership, including an EnvironmentFile already in that directory. The completion marker
`.eph-config-initialized` prevents later upgrades from writing config, even if a file has been removed. Keep this
marker when backing up or restoring config. Review new packaged defaults explicitly rather than restoring
constraints after upgrades.

For source installs, in-repo paths remain the working defaults. To opt into a separate directory, seed it once:

```sh
python3 config_paths.py /path/to/site-config
BROKER_CONFIG_DIR=/path/to/site-config python3 app.py
```

Set the directory in the process environment (a systemd drop-in for RPM installs), not inside its own config.
Keep it writable only by trusted operators; grant the broker write access to `routing-overrides.json` and its
parent only if dashboard editing is enabled. For custom prompts, explicitly set `PROMPTS_DIR` to your rendered
prompt directory and `APPROVED_PROMPTS` to your operator-approved SHA256 list. These independent overrides
never fall back to package files when missing. At startup, one warning lists override approval keys that differ
from the package, so stale overrides are visible. Unset both settings to follow package releases again.
Both files are read on every launch, so content edits need no restart for built-in rows. Routes are validated
at startup, so restart after changing prompts used by site-defined routes.
Unsigned or changed prompts still refuse to run. JSON policies reload on SIGHUP; `site.conf` and bootstrap paths
require restart. See [installation](docs/install.md) and [prompts](docs/prompts.md).

Set top-level `model_denylist: ["restricted-family"]` in `broker.yaml` (see
[`config/broker.example.yaml`](config/broker.example.yaml)) to forbid model ids containing any listed
case-insensitive literal substring. The default is `[]`. Reload with SIGHUP after changing it. Every worker harness
checks the final resolved model immediately before launch, after route pins, mode/backend selection and
environment remapping. A match refuses the launch and comments the ticket with the reason, without
silently falling back to another model. External TFA launchers receive the comma-joined list in
`BROKER_MODEL_DENYLIST` (empty when unrestricted). They must enforce the same case-insensitive literal
substring policy on their final resolved model and refuse matching launches without silently falling
back to another model. Invalid lists stop broker startup.

**Keep waiting tickets assigned.** Vikunja tickets with the `blocked` label do not start a worker or
open an MR. Remove the label when the dependency is ready: the assigned ticket then follows the normal
dispatch and dedup path. Configure top-level `hold_labels: [blocked]` in `broker.yaml` (or JSON), or `[]`
to disable holds. Restart after config changes. See [hold labels](docs/configuration.md#hold-labels).

**A failing ticket stops after two tries.** `WORKER_TRY_LIMIT` (default `2`, `0` turns it off, read live) caps
failed worker tries in a row on one Vikunja ticket (other trackers' tickets are not counted yet). A failed try is a launched worker that crashed, hit the wall-clock
timeout, or ended without a result (no PASS, verdict or result envelope, a turn-cap stop included). A run that
returns any result, even `blocked`, clears the count; spawn-time rejects and API-overload give-ups never count.
When the limit is reached the broker stops dispatching that ticket, comments on it and alerts ops once (also when a
lowered or re-enabled limit causes the stop; a comment or alert that fails is retried until it goes out), and the
dashboard lists it under **Needs you** as `stopped: 2 failed tries`. Rewrite, fix or drop the ticket, then use
**Reset and run again** or `POST /rerun` with `"reset_tries": true`. Add `"try_limit": N` to set that ticket's own
limit (`0` = none) until a run returns a result. Either one marks the rerun as deliberate, so it starts a fresh
count. The count is kept in the durable broker state. See [re-running a ticket](docs/operations.md#re-running-a-ticket).

| What | Where |
|---|---|
| Every environment variable and its default | [docs/settings.md](docs/settings.md) |
| The files you touch, secrets, limits, models | [docs/configuration.md](docs/configuration.md) |
| Your own worker types | [docs/routes.md](docs/routes.md) |
| Which prompts workers may run | [docs/prompts.md](docs/prompts.md) |

Which settings a SIGHUP reloads and which need a restart: [reload inventory](docs/settings.md#runtime-settings-and-reload-inventory).

## Features

- **Ticket to MR.** A webhook starts a worker in its own git worktree. It commits locally, and the broker pushes a fresh branch and opens the merge request.
- **Built-in review.** A second agent session reviews each MR. Merging stays manual unless you turn on the optional [auto-merge path](docs/cd-deploy-paths.md).
- **Burst batching.** Saving a ticket fires several webhooks. The broker waits a few seconds so they become one worker with one brief, and follow-up comments reach the same worker.
- **Pluggable agents.** Claude Code by default, [hermes-agent](docs/hermes.md) and other CLIs through [adapters](docs/adapters.md), with [custom worker types](docs/routes.md).
- **Your tracker.** GitLab issues and [GitHub opened issues](docs/github-issues.md) work natively (signed intake and summary comments; no GitHub PR support yet). [Vikunja](https://vikunja.io) and others plug in through a [small script](docs/tracker-script.md) and [n8n](https://n8n.io) workflows ([ready-made](docs/n8n.md)).
- **Dashboard and events.** Tabbed worker and queue views, a separate Settings page and a phone bottom tab bar
  ([dashboard guide](docs/operations.md#health-and-the-dashboard)), [operator messages with worker replies](docs/configuration.md#dashboard-actions),
  plus [signed run events](docs/events.md) for your own automation.
- **Optional UI modules.** [Add a tab](docs/modules.md#try-it-in-ten-minutes) without embedding another app in the broker.
- **Agent directory.** An optional [Agents tab](docs/agent-directory.md) lists agents that enroll once and send signed heartbeats, including agents the broker did not start. [Mid-turn steering](docs/agent-directory.md#mid-turn-steering-posttooluse) sends a message to a registered agent at its next tool call, using a local PostToolUse hook and outbound beats only. Claude Code, Codex and [any other harness](docs/agent-directory.md#any-other-harness) can push a read-only live transcript with `python3 -m viewer.clients.agentdir --state agentdir-state/demo.json tail --transcript /path/to/session.jsonl` after registering `--caps tail`. Follow the [ten-minute setup and transcript steps](docs/agent-directory.md#transcript-tail-claude-code-codex-and-other-harnesses).

![The dashboard's worker view](docs/images/dashboard-workers.png)

See [Refreshing screenshots](CONTRIBUTING.md#refreshing-screenshots) for the repeatable capture command, including the Now overview.

## Security

Run it isolated, with only the repos and credentials it needs, not your everyday login. **A container around the broker does not isolate workers from broker credentials**: workers run as the broker's OS user, and tool permissions are not a sandbox. The dashboard has no built-in login, so keep it on loopback and use an authenticating reverse proxy for remote access. Read the [security model](docs/security.md) before enabling webhooks.

## Limits

- Merge requests are GitLab only. Native issue webhooks support GitLab and [GitHub opened issues](docs/github-issues.md); there is no GitHub PR support yet.
- One host runs the broker. Durable maintenance queues use local SQLite; other state is memory and JSON files.

## Docs

The full index is [docs/README.md](docs/README.md). Highlights:

- [Concepts](docs/concepts.md): follow one ticket from webhook to merge request.
- [Install guide](docs/install.md): from source, RPM and systemd, and wiring webhooks.
- [Operations](docs/operations.md): logs, `/health`, reloads, re-running a ticket, upgrading.
- [Agent CLIs](docs/adapters.md) and [prompt architecture](docs/prompts.md).
- [Maintenance drain](docs/drain.md), [live routing overrides](docs/routing-overrides.md), [test runners and worktrees](docs/worker-runtime.md).
- [GitHub Issues intake](docs/github-issues.md) and [other trackers](docs/tracker-script.md).
- [Adding a non-Gmail mail source](docs/configuration.md#non-gmail-mail-sources): a poller POSTs signed mail events to inbox triage.
- [FAQ and costs](docs/faq.md).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Short version: `sh tools/check.sh` runs the full test gate without real agents.

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).

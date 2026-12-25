# A first merge request (manual setup)

The shortest path uses a GitLab issue as the ticket, so you don't need tracker glue yet. Allow 30 to 60
minutes for configuration once accounts and the CLI are ready, plus the agent's run time.
This is an estimate from reading the steps, not a timed install. You need these first:

- a Linux host with Python 3.9+, git and [bubblewrap](https://github.com/containers/bubblewrap) (package
  `bubblewrap`, command `bwrap`). It sandboxes the workers, and the broker refuses to start without it. The host
  must allow user and PID namespaces ([security.md](security.md#os-boundary-on-by-default));
- [Claude Code](https://www.anthropic.com/claude-code) installed, on the `PATH` of the user the broker will run as
  and logged in as that user (run `claude` once and sign in), on an account that can pay for workers. An API key in
  the broker's environment is not passed to workers;
- a GitLab project, and a GitLab bot user with a token (below);
- a checkout of that project on the host with an https `origin` ([below](#check-out-the-repo-the-worker-will-change)).

Run everything below as the user the broker will run as.

```sh
git clone https://github.com/mdbook/eph-broker
cd eph-broker
# Public source checkout: create your own settings from the examples.
cp config/provenance.example.json config/provenance.json
cp config/site.example.conf config/site.conf
```

**Make the GitLab bot token.** Create a bot user (or use a project access token) with the Developer role on the
project, and give it a token with scope `api`. That token is `GITLAB_MR_TOKEN` below, and it also goes in the
credential line in the next section. Make up a second random string for `GITLAB_WEBHOOK_TOKEN`.

## Check out the repo the worker will change

First make a directory for checkouts that the broker's user owns. Skip this if `/srv/git` already exists and that
user can write to it. If the user has no `sudo`, have an admin run it with the user's name and group filled in:

```sh
sudo install -d -o "$(id -un)" -g "$(id -gn)" /srv/git
```

Then create the credential file, readable by you only:

```sh
touch ~/.git-credentials
chmod 600 ~/.git-credentials
```

Open it in an editor and add one line for exactly this repo's path. `<user>` is the token's user name
([repo-push-cred.md](repo-push-cred.md) has the details):

```text
https://<user>:<token>@gitlab.example.com/group/app.git
```

Now clone. The two `-c` options are saved in this checkout only, so the broker's later fetches find the credential too:

```sh
git clone -c credential.helper=store -c credential.useHttpPath=true https://gitlab.example.com/group/app.git /srv/git/app
```

If GitLab refuses the login, git removes the line from `~/.git-credentials`, so add it again before you retry.

## Configure and start the broker

`provenance.json` lists your bot and service accounts, so the broker ignores the edits they make. Put your
GitLab bot user in it ([configuration.md](configuration.md#who-counts-as-an-agent)); a minimal file is:

```json
{"agent_basenames": ["eph-bot"], "handoff_doers": [], "agent_pattern": "(-bot\\b)",
 "untrusted_authors": [], "handoff_parked_labels": []}
```

All five keys are required (empty lists are fine); `config/provenance.example.json` explains each one.

Now set these in `config/site.conf`, with your own values in place of the examples. The copied file already has a
line for each one, so edit those lines instead of pasting this block: `GITLAB_WEB_URL` and `BROKER_PUSH_HOSTS` are
already set to example values, and the others are commented out (remove the `#`). If a key appears twice, the first
one wins and the second is silently ignored. This is a complete working set for the GitLab path; every other
setting has a default.

```sh
GITLAB_WEB_URL=https://gitlab.example.com
BROKER_PUSH_HOSTS=gitlab.example.com
ISSUE_REPO_MAP=gitlab:group/app=/srv/git/app
# who may start work by opening an issue; nobody can until you list them
ISSUE_AUTHOR_ALLOWLIST=your-gitlab-username
# optional: lets the worker run this repo's tests (pytest, npm, go, ...)
CODE_REPO_RUNNER_SEEDS=/srv/git/app=pytest
# the event log; the broker's saved state goes in the same directory
EVENTS_LOG=/home/owner/.local/state/eph-broker/events.jsonl
```

Set `EVENTS_LOG` to a path that survives a reboot: the default is in a temp folder, and without it the broker
forgets which tickets it already finished when it restarts. Write the full path, because `~` and `$HOME` are not
expanded in `site.conf`. Keep it out of `~/.config/eph-broker`, which is for secrets.

Two secrets go in the broker's environment rather than `site.conf`. Put them in `~/.config/eph-broker/`, which the
worker sandbox hides by default. A file elsewhere in your home directory would be readable by workers. Create it
so only you can read it:

```sh
mkdir -p ~/.config/eph-broker
chmod 700 ~/.config/eph-broker
touch ~/.config/eph-broker/eph-broker.env
chmod 600 ~/.config/eph-broker/eph-broker.env
```

Then put these two lines in it:

```sh
GITLAB_MR_TOKEN=<the bot token above>
GITLAB_WEBHOOK_TOKEN=<the random string>
```

`GITLAB_MR_TOKEN` opens MRs and posts notes, and `GITLAB_WEBHOOK_TOKEN` is the value GitLab must send as
`X-Gitlab-Token`. A third, `BROKER_HMAC_SECRET`, only matters once a tracker tap sends `POST /event`: the broker
refuses unsigned events, so it has to be set and the tap has to sign.

The user the broker runs as also needs:

- a git identity for the worker's commits (`git config --global user.name` and `user.email`);
- write access to the checkout's `.git`, because each worker gets a `git worktree` of it. If you cloned it as that
  user, you have this already.

Read the four shipped prompts in `prompts/`. The public source already includes their hashes in
`approved-prompts.json`; keep those hashes if the prompts are unchanged, or sign your own ([docs/prompts.md](prompts.md)). Start the broker with the secrets in its environment
(`set -a; . ~/.config/eph-broker/eph-broker.env; set +a; python3 app.py`), put a reverse proxy in front of
`127.0.0.1:8787`, and add a GitLab project webhook for issue events pointing at `/webhooks/gitlab` with the same
secret token. Open an issue. A few seconds later a worker starts; when it finishes you get an `eph/issue/...`
branch, an MR that closes the issue when you merge it, a review note on the MR, and the worker's summary as a
comment on the issue. If no MR shows up, the comment says why; `/runs/<key>`, the dashboard and the broker's
log have the rest ([docs/operations.md](operations.md#finding-the-result-of-a-gitlab-issue)).

## The same thing from a Vikunja ticket

Tickets from a tracker need two more pieces, both shipped. The broker reads and comments on tickets through
`tools/mcp.sh`, a ready-made [Vikunja](https://vikunja.io) bridge. Events come in through a tap: the importable
n8n flow in [docs/n8n-vikunja-tap.json](n8n-vikunja-tap.json) ([docs/n8n.md](n8n.md)).

1. In Vikunja, make an API token (Settings, API Tokens) with task read and write access, and a user for the bot.
2. Add to `config/site.conf`: `BROKER_MCP_SH=/abs/path/to/eph-broker/tools/mcp.sh` (a wrapper around the bridge; point at `mcp.sh`, not at
   `vikunja_bridge.py`, because the worker deny floor matches the name `mcp.sh`).
3. Add to `~/.config/eph-broker/eph-broker.env`: `VIKUNJA_URL=https://vikunja.example.com`, `VIKUNJA_TOKEN=<the API token>` and
   `BROKER_HMAC_SECRET=<a random string>` (the same one goes in the tap's signing step), then restart the broker.
4. Import and activate the linked n8n flow, configuring its broker URL and signing secret as described in
   [n8n.md](n8n.md).
5. Create a ticket whose description starts with `repo:/srv/git/app`, and assign it to the bot user (or give it
   the label `eph:code-change`). The default bot username is `eph-code`; for a different username set
   `DEV_ASSIGNEE` in `config/site.conf`, or use the label instead. The repo also needs an entry in
   `CODE_REPO_ALLOWLIST` for tracker tickets; the GitLab issue map alone does not grant it.
6. The tap posts the event, the worker runs, and you get an MR plus a comment on the ticket with the summary.

Details, including the exact script contract if you want a different tracker, are in
[docs/tracker-script.md](tracker-script.md).

[docs/install.md](install.md) covers the RPM, systemd and the tracker path.

## Check each stage

- Before opening an issue, `GET /health` should return `ok: true`, and `issue_author_allowlist` should
  contain your username. An empty list means issue intake is off.
- In the GitLab webhook page, send an issue-event test. A 401 means the webhook tokens do not match;
  a 200 response with `ignored` is not proof that a worker started. Check the response's reason.
- Open a new issue as an allowed user in the mapped project. A prompt approval error needs a prompt
  review, not a bypass of the hash check. A push failure needs the repo-scoped credential and host allowlist.
- For Vikunja, verify the bridge can read a ticket, the imported flow is active, its HMAC secret matches
  the broker's, and events carry the expected bot assignee or label. There is no native Vikunja webhook
  receiver or single-command integration check yet.

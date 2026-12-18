# Changelog

## Unreleased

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

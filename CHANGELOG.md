# Changelog

## Unreleased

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

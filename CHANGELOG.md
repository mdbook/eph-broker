# Changelog

## Unreleased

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

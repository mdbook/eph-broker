# Changelog

## Unreleased

- Agents tab: one transcript renderer for every agent kind. Claude Code and Codex sessions now use
  the same rows as `hermes` sessions, and messages that arrived over a chat channel show their
  sender, kind, channel and topic (held batches as one row per message) instead of raw markup.
  New **Everything** toggle for system events and a **Settings › Display** option for how channel
  messages are marked. Code and tool wells follow the light theme.
- Clarify that the `repo-test` runner passes arguments to the repo's `run-tests.sh`, including suite names
  for subset runs, without changing its permissions.

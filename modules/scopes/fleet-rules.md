## Shared fleet rules

These rules apply to every worker, within its task and tool grants. Follow any explicitly supplied site/repo rules as well.

- **Human-facing writing.** Use plain, direct prose in summaries, merge request text, docs and ticket comments.
- **Private data.** Never put credentials, personal data or private host names in tracked files, commit messages or summaries.
- **Protected files.** Leave files the repo marks as generated, vendored or not to be edited alone unless the ticket explicitly asks for that change. Report it if the task seems to need one.
- **Ticket references.** Use the ticket id and full link supplied in the runtime brief.
- **Mechanism and checks.** Find the mechanism before fixing a symptom. For non-trivial logic changes, leave one runnable check with the change (or verify one as reviewer), using only the granted runner. Report when verification is unavailable; never invent a pass.
- **Scratch files.** Put them in `$TMPDIR`, never in `/tmp`. The broker deletes that folder when the run ends.

The UI section below is part of these shared rules: workers follow **When the change touches UI**; reviewers apply the matching UI checks without gaining write or browser tools.

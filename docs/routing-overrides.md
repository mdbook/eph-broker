# Live routing overrides

To change an existing row's harness, backend, model or repo lock scope without restarting the broker, copy
`config/routing-overrides.example.json` to `config/routing-overrides.json` and edit it. This optional file
lives under `CONFIG_DIR` (the repo's `config/` directory by default); `ROUTING_OVERRIDES_FILE` selects a
different path. Unlike `routes.json`, it changes existing rows only, not triggers, prompts or tool grants. The same `rows` and
`row_concurrency` can be in `settings.json`, where **Settings > Work > Kinds** saves them
([configuration.md](configuration.md#kinds-of-work)); then the ones of this file don't count.

The file accepts four optional top-level keys:

- `repo_model_pins`: an operator-owned map from resolved local repo paths or forge `namespace/project`
  names (case-sensitive globs allowed) to models, or to `{"work": model, "review": model}`. These choices beat row pins,
  ticket labels, one-run picks and all MR review model tiers. See
  [repository model pins](configuration.md#repository-model-pins) for matching, trust and conflict rules. Settings > Repos
  saves them in `settings.json`; an edit of the worker rows leaves them alone.
- `rows`: an object keyed by an existing route's row key (`row_id` when set, otherwise its `domain`, such
  as `code`). Each entry accepts string fields `backend`, `adapter`, `model_pin` and `repo_lock_scope`,
  booleans `pin`, `cc_disable_thinking_local` and `cc_fail_fast`, and nullable boolean
  `inbox_input_token_limit`. Adapters are
  `cc`, `hermes` or `codex`; a nonempty backend other than `claude` must resolve in the spawn registry.
  `backend` and `adapter` are overridable defaults: ticket model labels or a dashboard one-run model pick
  replace them, including switching harnesses to match the model. Set `pin:true` to ignore ticket choices;
  absent `pin` keeps the environment's `<ROW>_PIN` (false by default). Existing backend/adapter-only rows
  need no file migration. `model_pin` still pins the model (for example `opus`) and skips fleet-mode model selection. Existing harness
  and capability restrictions still apply; selecting a harness here does not grant new tools.
  `repo_lock_scope` is `phases` (code/general default: serialize fetch/worktree cut, publish and removal,
  but allow independent edit/test turns up to the global cap) or `run` (whole-run single-flight).
  The wiki write route defaults to `run` to preserve its shared-branch behaviour; its publish-side
  rebase/retry remains enabled even if you select `phases`. Every scope uses the same per-repo lock,
  so cut and publish cannot overlap one another. The dashboard and `/runs/<key>` report `waiting`
  while a subject is queued on this lock or on the global turn cap, without changing coalescer state.
  The CC-only switches `cc_disable_thinking_local` and `cc_fail_fast` default to `true`: disable extended
  thinking on resolved local backends, and stop on upstream 400/model rejection diagnostics rather than
  waiting for the wall clock. Set either to `false` to opt out for that row. They are file-only settings;
  see [local backend compatibility](configuration.md#claude-code-compatibility-with-local-backends).
  `inbox_input_token_limit` controls the CC inbox cumulative input-token ceiling:
  `true` enables it, `false` disables it, and absent/`null` disables it only for
  resolved local backends. Use an explicit value when the backend's billing differs
  from that default. It does not disable wall-clock, turn or dollar limits. See
  [inbox run guardrails](settings.md#inbox-run-guardrails-claude-code).
- `trusted_creators`: a list of ticket-creator usernames whose tickets may get a live-write grant, and whose `hermes` and
  `codex` labels count. Until there is a [table of models](configuration.md#the-table-of-models), they may also select
  non-Anthropic backends with `model:` labels. It replaces `MODEL_LABEL_TRUSTED_CREATORS`; an empty list trusts nobody. Usernames are
  matched case-insensitively.
- `row_concurrency`: an object mapping lowercase row groups to nonnegative integer caps. Entries override
  the corresponding `ROW_CONCURRENCY` values; omitted groups keep their environment defaults. A group
  covers its exact row key and all `<group>/...` rows. When several groups cover a row, it needs a free place in each of
  them, so a number for `code/issue` can only lower what `code` allows. Zero pauses new workers in that group; pending
  work stays queued and existing workers are not stopped. To pause a row and keep its number, use `paused`.

Rows also accept `wall_clock_s`: positive, finite seconds, or `null` to inherit capability/global
constraints. For example, `{"rows":{"code":{"wall_clock_s":5400}}}` caps the code row at 90 minutes.
This is operator policy, not a ticket-supplied grant. See [wall-clock recovery](wall-clock-recovery.md).

And these, for built-in rows and for your own:

| Field | Meaning |
|---|---|
| `max_turns` | Turns per run, a whole number from 1, or `null` for the limit of the capability. Codex doesn't count turns, there only the time stops a run. |
| `model` | The model a run starts with, when its ticket asks for no other one. `model_pin` is the one nobody can change, so a row has only one of the two. |
| `repos` | The repos this row may use, a list of absolute paths. Only for built-in rows that work in a repo of the shared lists, such as `code`, `code/ui`, `code/issue` and `general`. It can only narrow `CODE_REPO_ALLOWLIST` or `GENERAL_REPO_ALLOWLIST`. Without it the whole shared list counts. A row of your own has its list in [routes.json](routes.md#where-a-row-works). |
| `paused` | `true`: no new runs of this row. Its tickets wait, other rows go on, and what runs already goes on too. |
| `name` | What the page calls it, up to 60 characters. Two rows can't have the same name. |
| `about` | One line about what it does, up to 200 characters. |

An issue from GitLab or GitHub is a row of its own, `code/issue`. What it has no value for comes from the `code` row, so a file from
before it had its own row keeps its meaning: the model, backend, time, turns and lock scope of `code` count for issues too, and
its runs count in the number for `code`. As soon as it has a model of its own, no model setting of `code` counts for it.

Omitted row fields keep their environment-backed defaults. An empty string explicitly clears `backend`
or `model_pin` (but is not a valid `adapter` or `repo_lock_scope`); removing the field restores its default. Removing the
overrides file restores all environment defaults.
The example pins the code row to Claude Code with `opus`, lets issues start with `sonnet` and shorter limits, pauses general
work, trusts nobody for non-Anthropic model labels, and limits the code group to one worker; adapt those choices before using it.

The broker checks the file's modification time, size and inode when routing new work and reading the
live creator/concurrency settings. Write a replacement file and rename it atomically over the target to
avoid partial reads. `SIGHUP` forces a reread even when those attributes are unchanged; if the loader is
busy, the signal defers that reread to the next access rather than waiting on its lock. New workers use
the updated routing; already-running workers, including resumed turns, retain their launch route.

With [dashboard actions](configuration.md#dashboard-actions) on, somebody who may change worker settings but has no
`broker.setup` gets a table under **Settings > Work > Kinds** that edits
`backend`, `model_pin`, `pin` and `row_concurrency` in this file. The table identifies defaults
versus pins; `GET /actions/settings` reports `pin`, effective `pinned`, and environment `default_pin`.
It validates the whole result the same way,
writes a temporary file next to the target and renames it over, so the broker needs write access to the file
and its directory. A symlinked file is followed, and the temporary file goes next to the real target. Every other key in the file is kept as it is.

Reloading validates the whole file before publishing it. Malformed JSON, unknown rows or fields, invalid
adapters, unresolved backends, invalid repo model pins and invalid creator/cap values reject the entire update. The broker keeps
its last good overrides (environment defaults if none loaded), logs the rejection without file contents,
and sends one operator alert per rejected file version. Successful reload logs identify changed top-level
keys and row names, not values. Keep credentials out of this file; backend validation reads registry
metadata, not credential files.

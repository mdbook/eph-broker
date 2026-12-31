# Your own agent types (routes.json)

The broker ships with a fixed set of rows in `routing.py`. You can add your own (an infrastructure proposer, a docs
writer, a read-only report) in `config/routes.json` without touching code. Each row says which tickets it picks up, which signed prompt the worker runs, and
which of the built-in capabilities it gets. Start from `config/routes.example.json`. The same rows can go in the
`routes:` list of `config/broker.yaml` instead ([configuration.md](configuration.md#the-config-file)). The easiest way is
**Settings > Work > New kind of work** on the dashboard, which writes the same rows to `settings.json`
([configuration.md](configuration.md#kinds-of-work)).

```json
{
  "routes": [
    {
      "id": "docs",
      "match": {"label": "eph:docs"},
      "prompt": "code/change-proposer",
      "capability": "code",
      "repo": "/srv/git/docs-site"
    }
  ]
}
```

## Fields

| Field | Required | Meaning |
|---|---|---|
| `id` | yes | Row name. Lowercase letters, digits and dashes, up to 40 characters. Can't reuse a built-in row's name. |
| `match` | yes | `{"label": "..."}`, `{"assignee": "..."}` or both. Matching is exact and case-insensitive. With both, the ticket needs the assignee and the label. With `"any": true` beside them, one of the two is enough: the row starts on whichever comes first, and while that run waits or works the other one starts no second run. Once it has ended, a later edit of the ticket by a person starts the ticket again, as with every row, also when that edit adds the other one. `"tracker": "<connection>"` beside them names the [connection](trackers.md) they count in, Vikunja without it. A label never starts work from another connection. |
| `prompt` | yes | `<domain>/<class>`, which means `prompts/<domain>/<class>.md`. `yours/<name>` is one that was [written on the Settings page](prompts.md#instructions-written-on-the-page). The file has to be there; until it is signed the row waits. |
| `capability` | yes | `read`, `code` or `general` (below), or one of your own [site capabilities](#site-capabilities). |
| `repo` | yes, or one of the next two | Absolute path to the repo the worker gets a throwaway worktree of. It has to be in `CODE_REPO_ALLOWLIST` or `GENERAL_REPO_ALLOWLIST` (see below). |
| `repos` | instead of `repo` | A list of absolute paths, when a row may work in more than one repo, or in none ([below](#where-a-row-works)). Each one has to be in the same allowlists. |
| `workdir` | instead of `repo` | Run a `read` row in this fixed directory instead of a worktree, loading its own `CLAUDE.md` and `.claude/` ([below](#running-in-an-agents-home-directory)). Set only one of `repo`, `repos` and `workdir`. |
| `agent` | no | Name passed to `FLEET_MODEL_SH` to pick a model. Defaults to the built-in worker of the same capability (`CODE_AGENT`, `GENERAL_AGENT`, or the built-in read-only row's agent name for `read`). |
| `model` | no | Pin a model for this row (for example `opus`), skipping `FLEET_MODEL_SH`. For a default that a ticket may change, set `model` of the row in the [routing overrides](routing-overrides.md) or on the page. |
| `repo_lock_scope` | no | `phases` (default): same-repo workers edit/test in parallel, while cut, publish and removal are mutually exclusive. `run`: serialize the whole worker run for that repo. Applies to publishing routes. |
| `wall_clock_s` | no | Positive, finite seconds for this row; absent or `null` inherits the capability/global constraint. Applies to all harnesses. |

Keys starting with `_` are ignored, so you can leave `_comment` notes.

Each row gets its own bot Git author and committer, even when it shares another row's prompt domain.
Configure them with the row's `<ROW>_GIT_NAME`, `<ROW>_GIT_EMAIL` and, only for incompatible push rules,
`<ROW>_GIT_IDENTITY_ENABLED` settings ([worker commit identity](settings.md#worker-commit-identity)).

## Capabilities

The tool grants for each built-in capability are defined in `adapters/cc.py` and a config row can't change them;
a [site capability](#site-capabilities) can only add rules on top. There is no field for tools, permissions,
publish targets or the harness on a row, and an unknown key is an error. Config rows run on the default Claude Code harness; see
[adapters.md](adapters.md#how-a-route-picks-its-harness) for the one label that can move a ticket to hermes.

- `read`: read-only tools (read, search, list) in a worktree of `repo`. The result is a ticket comment.
  `repo` must be in either allowlist.
- `code`: the same grant as the built-in code worker. It can edit files, commit and run the repo's test
  runner, and the broker pushes a branch named `eph/<id>/...` and opens an MR. `repo` must be in
  `CODE_REPO_ALLOWLIST`.
- `general`: the same grant and MCP config as the built-in general worker. `repo` must be in
  `GENERAL_REPO_ALLOWLIST`.

The other capabilities (wiki, inbox, MR review and so on) depend on code specific to their row, so a config
row can't use them. Prompt domains the broker treats specially by name (`tfa`, `inbox`, `infra`) are also
refused.

## Site capabilities

The `capabilities:` section of `config/broker.yaml` defines your own capabilities. Each one is a built-in base
plus extra permission rules, written the way Claude Code writes them (`Read`, `Bash(wc -w:*)`,
`mcp__server__tool`):

```yaml
capabilities:
  docs-writer:
    base: code                 # read, code or general
    allow: ["Bash(wc -w:*)"]   # added to the base's --allowedTools
    deny: [WebFetch]           # added to the base's --disallowedTools
```

A row that names `docs-writer` runs exactly like a `code` row (same allowlist, plumbing, limits in
`constraints` and backend pin), and the worker's argv is the `code` grant with these rules appended. The base's
own deny list stays as it is and a deny always wins, so an `allow` can't lift something the base denies; it
only does anything for a tool the base doesn't already deny. An `allow` rule is a security decision, the same as
signing a prompt: read it before you add it.

The broker refuses to start when a name reuses a built-in capability, the base isn't `read`, `code` or
`general`, a rule is malformed, `general` gets an `allow` (an allowed tool skips the auto-mode classifier), or
an `allow` admits every shell command (`Bash`, `Bash(*)`, `Bash(:*)`, or a shell, interpreter or command runner
such as `Bash(bash:*)`, `Bash(python3.11:*)`, `Bash(tclsh8.6:*)`, `Bash(npx:*)`, `Bash(npm x:*)` or
`Bash(env:*)`, also when quoted or behind `VAR=value`, `command` or `builtin`, or a wrapper like `stdbuf`,
`ionice`, `doas` or `systemd-run`, or a script runner like `make`, `npm run`, `poetry run`, `tox` or
`cargo run`). A first word with `$`, a glob, `{` or `~` in it is refused too. That list is best effort: it catches the
obvious cases, not every way a command can run another one, and it's there to stop mistakes, not a hostile
config (`broker.yaml` is yours and trusted). So name exact commands. Anything that runs files the worker can
edit is as good as a shell on a code worker: `make` runs the Makefile, `npm run` runs package.json, a test
runner runs the tests, and the worker can change all of them in its worktree. `find`, `sed` and `git` aren't
refused, but they're as good as a shell too (`find -exec`, sed's `e` command, git hooks and aliases), so only
allow them with fixed arguments. The test-runner commands a code row needs (`npm test`, `npm start`,
`yarn <script>`, `cargo build`, `cargo test` and the like) aren't refused either, since a code worker can't do
its job without them. They run files in the worktree too, so treat them as a known gap, not a boundary. A ticket's `hermes` label is refused on a site capability, because hermes has
no allow and deny lists to add the rules to. The section is read once at startup.

## Where a row works

A config row always works in its own `repo` (or its `workdir`, see the next section). A `repo:` line in the ticket that names a different repo makes
the broker refuse the ticket, and the repo inference used by the built-in code worker is skipped. The
allowlist is checked again at every spawn.

With `repos` the row may work in each repo of the list:

```json
{"id": "docs", "match": {"label": "eph:docs", "assignee": "docs-bot", "any": true}, "prompt": "code/change-proposer",
 "capability": "code", "repos": ["/srv/git/docs-site", "/srv/git/handbook"]}
```

- The ticket says which one, with `repo:/srv/git/handbook` or `repo:handbook`. With a single repo in the list it needs no
  line. A ticket that names none, or one that isn't in the list, is refused and gets a comment that says so.
- `CODE_REPO_ALLOWLIST` and `GENERAL_REPO_ALLOWLIST` stay the outer limit. The list can only narrow them, and the broker looks at
  both again at every start.
- An empty list (`"repos": []`) lets a `read` row work without a repo, in an empty folder of its own that goes away after the run. It
  only knows the ticket. A row that changes code can have an empty list too, but every ticket is refused until it has a repo.

That is the same with `match.tracker`: a ticket that starts the row from another [connection](trackers.md) is worked on in the
row's `repo`, whatever project it is in over there. With several `repos` the `repo:` line in the text of that ticket says which
one. `ISSUE_REPO_MAP` picks the repo only for the built-in worker for issues, the one that a new ticket by one of the
connection's `authors` starts.

A row also inherits the built-in worker's backend pin (`CODE_CHANGE_BACKEND`, `GENERAL_BACKEND`, or
`ANSIBLE_BACKEND` for `read`), so a site-wide pin applies to your rows too.

## Running in an agent's home directory

Some lanes need an agent's own context rather than a repo: a design reviewer that should follow the design
agent's charter, conventions and skills, for example. A `read` row can name that directory as its `workdir`:

```json
{
  "id": "design-eph",
  "match": {"assignee": "design-eph"},
  "prompt": "design/review",
  "capability": "read",
  "workdir": "/srv/agents/design",
  "model": "opus"
}
```

Such a worker:

- runs with the directory itself as its cwd. No worktree is cut, so the directory doesn't have to be a git repo,
  and nothing is removed when the worker exits. Under the bwrap sandbox the directory stays read-only, `.git`
  included.
- runs Claude Code with `--setting-sources project`, so it loads the directory's `CLAUDE.md`,
  `.claude/settings.json`, `.claude/skills/` and the rest of its project settings. Every other row stays
  charter-blind.
- keeps the read-only grant. Edit, Write, Bash and web tools stay denied, and a deny on the command line wins
  over any allow in the directory's settings.
- can't pick up the directory's MCP servers or subagents. The broker always passes an empty
  `--mcp-config '{"mcpServers":{}}' --strict-mcp-config`, so a `.mcp.json` or `enableAllProjectMcpServers` there
  loads nothing, and it adds `mcp__*`, `Task` and `Agent` to the deny list. `Skill` stays available.
- runs with an explicit `--permission-mode default`. The command-line mode outranks a `permissions.defaultMode`
  in the directory's settings, so the directory can't switch the worker to `bypassPermissions` or `acceptEdits`.
- keeps its broker scratch (the SSH launcher dir) under `$TMPDIR/eph-broker`, never next to the directory. That
  parent must be a plain directory owned by the broker user with no group or other write bit; if it can't be
  created, or fails that check, the spawn is refused.

Rules:

- Only `capability: "read"` rows may set `workdir`; a site capability is refused. A row that could edit would be
  editing the agent's live home.
- The path must be absolute and normalized (no trailing `/`, no `..`), and it must be listed in
  `ROUTE_WORKDIR_ALLOWLIST` ([settings.md](settings.md#process-and-files)). Unset, no row may use a workdir.
- The allowlist and the directory's existence are checked again at every spawn. A miss rejects the ticket and
  alerts the operator.
- A ticket `repo:` line is ignored on these rows.

The directory's project settings are trusted the way `broker.yaml` is. Its hooks run as the broker's user, and
its permission allow rules apply on top of the read grant (they can't lift the deny list, the mode or the MCP
pin above). Only allowlist a directory whose owner you trust, and
review its `.claude/` the same way you review a site capability's `allow` rules.

## Ordering

Config rows are checked after all the built-in label and assignee rows and before the general fallbacks
(the `eph` assignee, the launcher assignee if you set one, and the `eph:general` label). A ticket labelled `eph:code-change`
still goes to the built-in code worker even if it also carries one of your labels. Among config rows the first
match in file order wins.

So that every row can actually run, the broker refuses a file where a row's own label or assignee is also
matched by a built-in row that is on, or by an earlier config row. Names match whole, in any letter case, and most
built-in label rows also match an assignee of that name: with `CODE_ROW_LABEL=code` set, the label `code` and the
assignee `code` are both refused because the built-in code row would take those tickets, while `code-audit` is
free to use. A config row can't claim the fallback triggers either (the `eph`
assignee, the launcher assignee and the `eph:general` label). If you have a narrow row and a broad one on the same label, list the narrow one (assignee and label)
first.

## Starting a row from an agent

A person's edit starts any row the ticket matches. The broker drops most events from agent accounts, so a worker
can't restart itself, but a trusted agent can start a row that matches on a label alone: when an account listed
in `handoff_doers` (`config/provenance.json`) creates or updates a ticket carrying the row's label, the worker
starts. The label can be there from the start or added later, by the same agent or another one, and the ticket
needs no assignee. It applies to every loaded label-only row, so there is nothing else to configure.

The event is still dropped when the ticket is done, carries a label from `handoff_parked_labels`, already has a
worker running, or routes to a different row (a built-in label that wins first, for example). Once a worker has
completed a run on the ticket, later agent updates don't start it again, even with the label still on; a person's
edit or a `/rerun` does. A row with an `assignee` in its `match` is not started this way, unless it has `"any": true`: then its label is enough.
[agent-refire.md](agent-refire.md) has the exact conditions.

## Loading and signing

The file is read once at startup. Restart the broker after you change it; `SIGHUP` doesn't reload it.

Every problem stops the broker from starting, with a message naming the row and the field. That includes
an unknown capability, a prompt that is not there, a repo outside the allowlist,
a label or assignee another row already matches, and a malformed file. Nothing is half-loaded. To check a
file before a restart:

```sh
ROUTES_PATH=config/routes.json python3 -c "import routing"
```

A row whose prompt is not signed, or was edited since it was signed, is loaded and waits. It never starts a worker: its tickets
stay in the queue, the log has a `ROW-UNSIGNED` line, and every other row works on. Sign it with `eph-broker sign <domain>/<class>`
([prompts.md](prompts.md#signing)) and the waiting tickets start, without a restart. The check runs again at every start of a
worker, so a prompt edited after startup makes its row wait too rather than running the new text.

Without a `routes.json` the routing table is exactly the built-in one.

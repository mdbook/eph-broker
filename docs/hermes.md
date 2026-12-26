# Running workers on hermes-agent

By default every worker runs on the Claude Code harness (`cc`, `adapters/cc.py`). A built-in row (in code) or
the reviewer, through `MR_REVIEW_ADAPTER`, can switch to the
[hermes-agent](https://github.com/NousResearch/hermes-agent) harness instead by setting its adapter to `hermes`
(`adapters/hermes.py`), and a trusted `hermes` ticket label can do the same for one general or code ticket. Rows in
`config/routes.json` can't switch. Hermes is only allowed with a non-Claude backend, so you also need a
[backend registry](configuration.md#models-and-backends) entry for it to run on. Its tool calls go through the `eph-gate` plugin
(`adapters/hermes_gate/`), which applies the same allow and deny rules as the Claude Code grant.
[adapters.md](adapters.md) compares the two harnesses and covers adding another;
[security.md](security.md#with-the-hermes-harness) has what changes for security.

## Installing

The broker uses its own hermes install, never a shared one. Run these as the broker's user:

```sh
git clone https://github.com/NousResearch/hermes-agent ~/.local/share/eph-hermes/src
git -C ~/.local/share/eph-hermes/src checkout <a commit you have tested>
uv venv ~/.local/share/eph-hermes/venv
scripts/hermes-venv-reinstall.sh            # from the broker checkout, see below
```

The script installs exactly what the checkout's `uv.lock` pins. No hermes release is pinned in this repo, so
pin the checkout to a commit you've tested and upgrade it on purpose. `HERMES_BIN` (default
`~/.local/share/eph-hermes/venv/bin/hermes`) points the broker at the binary, and `HERMES_HOME_ROOT` (default
`~/.cache/eph-hermes-homes`) is where each worker gets a private config home.

## Saved terminal output

When Hermes saves long command output, `read_file` and `search_files` can read this run's own
`cache/terminal-output/` folder. The broker pins that exact folder in the per-turn policy. This does not
grant writes there, terminal operands or working directories there, access to the rest of the private
home, or access to another run's output. Paths are resolved before comparison, so escaping symlinks and
`..` paths stay denied. The existing secret-file floor and capability grants still apply.

Changes to this gate boundary require independent Full-tier review before merging.

## Read-only Git history (hermes and Codex)

Every row, including `mr-review`, can inspect history through a parsed read-only extension:

Example command strings:

```json
[
  "git diff --stat HEAD~2 HEAD",
  "git diff HEAD~2..HEAD -- src docs",
  "git log --since=1.week --stat -- . ':(exclude)*-env' ':(exclude)*restricted*'",
  "git show HEAD:src/main.py"
]
```

`EPH_GATE_GIT_HISTORY_FORMS` is a JSON config list, defaulting to
`["git diff", "git log", "git show"]`. Use `[]` to disable the extension, or select a subset.
Unknown entries or malformed JSON refuse the turn. It selects read families, not arbitrary Bash rules.
Existing capability grants and explicit command denies still apply. `mr-review` keeps its write and
arbitrary-terminal denies; only parsed history commands bypass its blanket Bash deny. General still needs
its exec judge's approval. Claude Code's native grants are unchanged.

Diff accepts one revision/range or two revisions, with `--stat`, `--name-only` or `--numstat`.
Log accepts a revision/range, `--since` (separate value or `=`), `--stat`, `--oneline` and `--format`
(separate value or `=`). Show accepts one revision or `revision:path`, with an existing historical blob
and an unambiguous repository-relative path (no `./` spelling). Revisions must resolve to commits.
After `--`, literal files and directories (including `.`) and quoted `:(exclude)` pathspecs are supported.
Other pathspec magic and positive wildcards remain denied, as do paths outside the worktree.

Content output is checked against Git's NUL-delimited filename metadata, including deleted historical
files and policy-specific Read denies. A directory cannot hide a secret. Use explicit safe files or
exclusions covering every secret-floor file. Diff/show checks conservatively include endpoint history,
so a secret deleted before the selected revision can still require exclusion. Names/stat-only forms do
not print file contents and need no whole-tree content floor. Metadata errors fail closed.

Global Git options (`-c`, `-C`), output-file options, external-diff and textconv opt-ins stay denied.
If Git config names a diff/textconv helper, or `GIT_EXTERNAL_DIFF` is set, include both
`--no-ext-diff --no-textconv`. This avoids executing default helpers without relying on tool-input
rewrites, which Codex cannot apply. Config checks inspect names only, never helper values.

Signature verification is disabled in every gate Git subprocess and both harnesses' tool shells:
`log.showSignature=false`, `gpg.program=/bin/false`, and the OpenPGP/X.509/SSH program overrides also
point to `/bin/false`. Tool shells pin these via Git's command-scope config environment, replacing
inherited `GIT_CONFIG_PARAMETERS` and `GIT_CONFIG_COUNT`. This also covers configured pretty formats.
`--show-signature` (including abbreviations) and `--format`/`--pretty` values containing `%G` signature
placeholders are denied, including the space/plus/minus formatting modifiers. Ordinary formats such as
`git log '--format=%H %s'` still work. No worker-supplied `-c` config is permitted.

## Test-runner environment assignments (hermes and Codex)

For code workers, eph-gate allows environment assignments only before the granted test runner.
The default name allow-list is `PYTHONDONTWRITEBYTECODE`, `NO_COLOR`, `CI`, `TERM`, `LANG` and `LC_*` locale
variables. Every other name is denied, including unknown runtime configuration
knobs. Values still undergo the existing read-root and secret-file checks; the runner and its arguments
still undergo all normal checks.

Set `EPH_GATE_TEST_ENV_ALLOW=SITE_TEST_MODE,SITE_TEST_SHARD` in the broker's site settings to add reviewed,
exact, case-sensitive names (no wildcard patterns). These ride in the per-turn policy's `test_env_allow`
list, not the worker's environment. Only add benign test flags: adding a runtime/loader configuration name
would explicitly trust that variable to change how tests execute. Invalid names refuse the code turn.

For a repo-specific `PORTCULLIS_SRC` selector, prefer a [companion `test_env` binding](configuration.md#companion-source-repositories).
It exports the pinned source path to test shells and allows only that exact value in a runner prefix,
without adding a global environment-name exception for other repos.

## Extra test commands per repo (hermes and Codex)

A repo that uses the `repo-test` runner gets `./run-tests.sh` and nothing else. If its workers also need to run
single test scripts, list them in `EPH_GATE_TEST_COMMANDS`, a JSON object on one line. Unset or empty means no extra
commands. Spread out for reading:

```json
{"/srv/git/app": [
  {"script": "run-tests.sh", "args": "any", "env": {"APP_PYTHON": ["/opt/app-test/bin/python"]}},
  {"script": "tools/compare.py", "interpreters": ["python3", "/opt/app-test/bin/python"], "args": "any",
   "refuse_options": ["--sample"], "write_options": ["--output"]},
  {"script": "check.py", "interpreters": ["python3"], "args": [["--selftest"], ["--selftest", "--slow"]]}
]}
```

The key is the absolute path of the repo's checkout, as in `CODE_REPO_RUNNER_SEEDS`. Worktrees of that checkout
match through its shared Git directory. A repo that isn't listed, or doesn't use the `repo-test` runner, gets nothing.

| Key | Meaning | Left out |
|---|---|---|
| `script` | Path of the script from the repo root. Must exist inside the worktree. | required |
| `interpreters` | Words allowed in front of the script: program names or absolute paths. `./script` always works. | only `./script` |
| `args` | `"any"`, or a list of exact argument lists. | no arguments |
| `refuse_options` | Long options to refuse with `"args": "any"`. Matched as written: list short spellings too if the script accepts them. | none |
| `write_options` | Long options whose value is a file the script writes. The path must be writable for the worker. Shortened spellings are checked too. | none |
| `env` | Variables allowed in front of this command, each with its exact values. A value may point outside the worktree. | only the names in the section above |

Arguments still pass the worktree and secret-file checks, and deny rules still win. An entry for `run-tests.sh` is how
you allow a variable in front of the runner itself.

A malformed value refuses every code turn on hermes and Codex, with an error that names `EPH_GATE_TEST_COMMANDS` and
the bad entry, so no extra command is ever granted by mistake. On a reload the last good settings stay. Every entry
lets workers run a script they can edit, so review a change to this list like a change to the gate.

## Non-secret filename exceptions

The secret-name floor is intentionally conservative. An operator may declare reviewed, non-secret files
with otherwise protected names in the broker's site settings, for example:

```yaml
EPH_GATE_NONSECRET_PATHS: '{"example/module-box":["modules/*/module.env"]}'
```

Core defaults to `{}`. Keys are exact full repo names in the admitted repo catalog, not basenames or repo
globs. The broker binds the current worktree to the catalog checkout by its shared Git directory; a changed
origin URL cannot select another repo's exceptions. If the catalog is unavailable, no exceptions are
granted: turns still run with the existing secret-name floor.
Malformed configuration refuses the turn. Site values belong in deployment config, never core defaults.

Paths are relative to the worktree root. `*` and `?` match within one component; `**` can cross directories.
Absolute paths, empty components and `.`/`..` components are invalid. Both the requested and resolved paths
must match inside that worktree. Dotfiles and paths through dot-directories (including `.env`, `.secrets-env`
and `.pii-store`) can never be excepted, even with broad globs. Escaping symlinks stay denied, including for
new write targets. Capability grants, read-only review, write-root confinement, other explicit deny rules
and the exec judge still apply. Non-excepted names keep their existing denial messages.

This is a security boundary change: require independent Full-tier review before merging changes to this
mechanism or expanding a deployment's exceptions. It does not change a harness's own independent file
restrictions. Only site config sets it: a ticket, a prompt or a worker can't. Startup logs the repos that have one.

### On Claude Code

The same setting works there, by another route. Claude Code's deny rules can't hold an exception, so for a turn in a
listed repo the broker takes out the rules that match a declared file (for `module.env` that is `Read(//**/*.env)`)
and `hooks/secret_exception_guard.py` blocks every other file those rules covered. All other deny rules stay, and
turns in repos you don't list are unchanged. In a listed repo:

- **Searches** are blocked when the searched directory holds a secret-named file the worker brought in during the run,
  or, outside the worktree, any secret-named file or more files than the hook can check.
- **Shell commands** that name a non-declared secret file are blocked, whatever they do with it. Name a declared file
  by its path, not after a `cd` or through a variable. As with Claude Code's own rules this reads the command's text:
  a script that opens files by itself isn't covered. The [sandbox](security.md#os-boundary-on-by-default) is what
  limits that. Braces are expanded first, also quoted ones, so `app.{env,txt}` is blocked, and so is a word that
  expands to more than 2000. Known limit: a wildcard or a brace range after a `cd` is looked up in the directory the
  command started in, so `cd DIR && cat app.en?` isn't blocked.
- **Commit messages** may mention a secret file's name (`git commit -m 'drop prod.env'`), but not in or
  after an argument with a `$(...)` or a backtick, anywhere in the same command string, because the shell could then
  read the file into the message.
- **`git diff` and `git log -p`** keep their own env-file check on turns judged by Portcullis, so a declared file still
  needs `--stat` or `--name-only` there.
- **`@path` mentions** in the ticket are sent as plain text (`CLAUDE_CODE_DISABLE_ATTACHMENTS=1`), because Claude Code
  would read them without asking the hook.
- The mail workers still can't edit a declared file, only read it.
- If the worktree holds more than 200 other secret-named files, or one whose name a deny rule can't hold (a space, for
  example), the exception isn't applied and the broker logs why.

## Plugging in your own exec gate (general worker only)

Claude Code's general worker has the auto permission mode judging each action. On hermes the general worker has no
allow-list, so after eph-gate's own floors (the capability grant, the secret floor, worktree-confined writes, the
general deny list) every `terminal`, `write_file` and `patch` call also needs a yes from an **exec gate**. The broker
doesn't care which one. You pick it with `EXEC_GATE` in your site config:

| `EXEC_GATE` | what judges | you set |
|---|---|---|
| unset or `deny` | nothing: every judged call is denied. The safe default | nothing |
| `none` | nothing: eph-gate's floors only. You have to ask for this explicitly | nothing |
| `exec` | your program, in any language | `EXEC_GATE_COMMAND` |
| `portcullis` | Portcullis, the reference gate, through its hook-mode wrapper | `EXEC_GATE_PORTCULLIS_WRAPPER`, `_HOOK`, `_PYTHON`, `_DIR`, optionally `_PROJECT_DIR` |
| `portcullis03` | a Portcullis 0.3 server, through its hook client | `EXEC_GATE_PORTCULLIS03_ADDRESS` (`unix:/absolute/socket`), optionally `_BIN` |

`portcullis03` has no gate directory: modes live on the server, for the name the broker gives each worker
(`eph-general-<ticket id>`). A question comes back as a deny that says what to do, and the worker retries the same call
after a yes, so there is no allow-once token. Only an explicit allow passes: an agent in shadow mode gets no output,
which is a deny here. See [Portcullis 0.3](configuration.md#portcullis-03) for the code and infra workers.

Shared knobs: `EXEC_GATE_TIMEOUT` (seconds per decision, default 5.0; `portcullis03` always waits up to 30), `EXEC_GATE_INHERIT_ENV` (env names the gate may
inherit, default `TMPDIR,LANG,TZ`) and `EXEC_GATE_PROTECTED_TERMS` (extra literal names a general terminal command
may never mention; `portcullis` already protects its own home dir without it). `config/site.example.conf` has a
commented block for all of them.

**The `exec` contract.** The broker runs `EXEC_GATE_COMMAND` once per judged call, with the call's cwd and a minimal
env (`PATH=/usr/bin:/bin`, `HOME`, plus `EXEC_GATE_INHERIT_ENV`). It writes one JSON object to stdin:

```json
{"tool": "Bash", "tool_input": {"command": "make test"}, "cwd": "/path/to/worktree",
 "session_id": "eph-<nonce>", "capability": "general", "write_root": "/path/to/worktree"}
```

`tool` is Claude Code shaped (`Bash`, `Write`, `Edit`) so a gate written for Claude Code hooks reads it as-is.
Print `{"decision": "allow", "reason": "..."}` and exit 0 to allow. Anything else is a deny: `"deny"`, a non-zero
exit, a timeout, no output, output that isn't a JSON object.

**Writing a provider module** (when `exec` isn't enough, say you want an override token like Portcullis'
allow-once). Add a stdlib-only module to `adapters/hermes_gate/providers/` and register it in that package's
`PROVIDERS`. The package docstring is the full interface: `NAME`, `LABEL`, `FLOOR_FILES`, `FLOOR_TERMS`,
`config(env)` (broker side, raise `ValueError` on a bad config) and `judge(request, cfg)` (runs inside the worker's
harness, returns `{"decision", "reason", "token"}`), plus the optional `floor_terms(cfg)` (names your gate's own
state, so the floor protects it with no extra site key), `override_hint(cfg)` and `prepare_session(spec, env, save)` (sets the
gate up before `fleetctl start` starts an agent, see [fleetctl.md](fleetctl.md#preparing-the-command-gate)).
`providers/portcullis.py` is the worked example.

**It fails closed, every way.** An unknown `EXEC_GATE` refuses every hermes turn. A judged turn with missing or
relative paths is refused before it starts. A provider that crashes, hangs or returns garbage is a deny. A gate
going missing never turns into an open door. The code worker and the reviewer don't use the exec gate.

Claude Code workers aren't routed through this: they run under Claude Code's own permission modes plus whatever
`PreToolUse` hooks your Claude settings load, so a gate that speaks Claude Code hooks (Portcullis does) plugs in
there directly.

## The hermes venv must be a non-editable install

The broker uses a private hermes venv (`~/.local/share/eph-hermes/venv`) built from a checkout
(`~/.local/share/eph-hermes/src`).

A check in `adapters/hermes.py` (`_PATH_GUARD`) refuses every hermes turn whose interpreter
has a relative `sys.path` entry or an `__editable__` finder. An editable install (`uv sync` or `pip install -e`,
uv's default) adds exactly that kind of entry. With the worker's worktree as the current directory, it would let
a file the worker planted shadow hermes itself.

A routine `uv sync` in the checkout without `--no-editable` quietly makes the venv editable again.
From then on every hermes turn is refused. Because it fails closed, it looks like a hermes outage rather than
a security hole. Nothing keeps the venv non-editable automatically: run the reinstall again every time you re-sync the
checkout.

## Reinstalling

Run as the broker user:

```sh
scripts/hermes-venv-reinstall.sh [SRC_DIR] [VENV_DIR]
#   SRC_DIR  defaults to ~/.local/share/eph-hermes/src   (the hermes checkout; left as-is apart from build/)
#   VENV_DIR defaults to ~/.local/share/eph-hermes/venv  (the broker's private hermes venv)
```

The script runs `HERMES_NIX_BUILD=1 UV_PROJECT_ENVIRONMENT=$VENV_DIR uv sync --no-editable --frozen --inexact
--extra anthropic` in `SRC_DIR`, then removes `SRC_DIR/build/`:

| Flag | Why |
|---|---|
| `HERMES_NIX_BUILD=1` | Without it, upstream's `setup.py` refuses `bdist_wheel`, so `--no-editable` can't build. Build time only. |
| `--frozen` | Install exactly what `uv.lock` pins, no re-resolve. |
| `--inexact` | Keep packages that aren't in the lock (e.g. boto3 for the bedrock and s3 backends). A plain sync removes them. |
| `--extra anthropic` | Installs the optional `anthropic` SDK that the adapter's `anthropic_messages` transport needs. |

## Checking it worked

Both must pass:

1. `direct_url.json` reports `editable: false`. This must print `False`:

   ```sh
   python -c "import json, glob; print(json.load(open(glob.glob('$HOME/.local/share/eph-hermes/venv/lib*/python*/site-packages/hermes_agent-*.dist-info/direct_url.json')[0]))['dir_info']['editable'])"
   ```

2. There is no `__editable__*` file under the venv's `site-packages`.

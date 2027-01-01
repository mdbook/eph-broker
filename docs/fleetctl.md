# Fleet control plane (fleetctl)

`fleetctl/` is the start of a control plane for long-lived agent sessions: agents that run in a terminal
multiplexer for hours or days, rather than the broker's one-ticket workers. It is off by default: with no
fleetctl settings, the broker behaves exactly as it does without the package. The broker only builds a session
runtime when the supervise loop (`FLEETCTL_SUPERVISE=1`), the clear driver (`FLEETCTL_CLEAR=1`) or the context
watcher (`FLEETCTL_CONTEXT=1`) is turned on, so installing this code changes nothing until then.
Operator commands also build a runtime on demand, without starting those services.

Each part is a small interface with one shipped implementation, so a site can swap it out. This page covers the
session registry and its per-host filter, the session runtime, the message bus, the supervise loop, the pane
classifier and gates, the clear driver, and the context watcher.

## Operator attach

`fleetctl attach <agent>` opens an interactive tmux client for a registered session on this host. Use
`python3 -m fleetctl` from the checkout root, or with the installation directory on `PYTHONPATH`
(`/opt/eph-broker` for the RPM). An operator shell alias provides the short name:

```sh
alias fleetctl='python3 -m fleetctl'
export FLEETCTL_REGISTRY_PATH=/etc/fleet/sessions.json
export BROKER_HOST=box-a
fleetctl attach helper
```

Run this only from the human operator's own account and terminal, never from an agent or the broker service.
It inherits the terminal, with no capture or timeout; detach with tmux's usual `Ctrl-b d`. No session is created
or restarted. Export the registry and runtime settings in that shell; the command does not load broker config
or credentials. Unknown names are refused with the valid names for `BROKER_HOST`.

The row's `tmux_socket` and `tmux_cmd` route attach through the same runtime as other fleetctl operations.
Without those fields it uses `FLEETCTL_TMUX_SOCKET`, or tmux's default server (including `$TMUX` inside a pane).
The operator already needs access to that socket or permission to run the row's wrapper. If a wrapper is used,
allow `attach-session -t =NAME` for the operator only, not the broker or agent accounts. Interactive access gives
full manual control of the session; this command does not grant or widen socket or sudo permissions.

## The registry

A JSON file listing standing agent sessions. Point `FLEETCTL_REGISTRY_PATH` at it.

```json
{
  "sessions": [
    {"name": "helper", "host": "box-a", "cwd": "/srv/agents/helper", "launch_cmd": "run-agent helper"},
    {"name": "archivist", "host": "box-a", "cwd": "/srv/agents/archivist", "launch_cmd": "run-agent archivist",
     "stood_down": true},
    {"name": "old-agent", "cwd": "/srv/agents/old", "launch_cmd": "run-agent old"}
  ]
}
```

A bare list of rows also works. Each row:

| Field | Required | Meaning |
|---|---|---|
| `name` | yes | Non-empty string, unique in the file. |
| `cwd` | yes | Non-empty string: the session's working directory. |
| `launch_cmd` | unless `watch_only` | Non-empty string: the command that starts the session. |
| `watch_only` | no | `true` or `false`. `true` means something else starts the session: fleetctl checks it and pages when it stays down, but never starts it. See [Sessions that fleetctl does not start](#sessions-that-fleetctl-does-not-start). |
| `stood_down` | no | `true` or `false`. `true` means the session is retired and must not be restarted. |
| `stand_down_modes` | no | List of fleet modes (`high`, `normal`, `lean`, `min`, `zero`) in which the agent is treated as stood down, for example `["min", "zero"]`. Needs `FLEETCTL_MODE_PATH`. See [Standing an agent down by mode](#standing-an-agent-down-by-mode). |
| `respawn_on_mode` | no | `true` or `false`. `true` lets a mode change that gives the agent another model restart it. Needs `FLEETCTL_RESPAWN_ON_MODE`. See [Restarts on a mode change](#restarts-on-a-mode-change). |
| `host` | no | Non-empty string: the host that owns the session. |
| `bus_name` | no | The agent's name on the bus when it is not `name`: lowercase letters, digits, `.`, `_` and `-`. See [Borrowed bus names](#borrowed-bus-names). |
| `env` | no | Object of string to string: extra environment for the session. |
| `harness` | no | `claude-code` (default), `codex` or `hermes`. Selects the busy gate, clear path and context source per row. An unsupported name cannot clear or supply context. |
| `run_as` | no | Account name matching `[A-Za-z_][A-Za-z0-9_-]{0,63}[$]?`. Requires an explicit `harness`: `codex`, `hermes`, or `claude-code` with `tmux_cmd` and `tmux_socket`. Launches through non-interactive sudo into that account's own tmux (Hermes: its service), never the broker's server. See [Codex](#codex-under-a-separate-account), [Claude Code](#claude-code-under-a-separate-account) and [Hermes](#hermes). |
| `tmux_socket` | no | This row's own tmux server: a socket name, or an absolute path. Unset means the configured `FLEETCTL_TMUX_SOCKET` server. See [Agents on their own tmux server](#agents-on-their-own-tmux-server). |
| `tmux_cmd` | no | Argv string run in place of `tmux` for this row, usually a sudo wrapper into the agent's account. Requires an absolute `tmux_socket`. |
| `bot_env` | no | Absolute path of the env file of the agent's own chat bot. The [stalled-session check](#stalled-sessions) needs it, or `inbox_cmd`, to see waiting messages. |
| `inbox_cmd` | no | Argv string run as the stalled-session check's inbox listener for this row, usually a sudo wrapper into the agent's account. Used instead of `bot_env`, which the row then does not need. See [Watching an inbox as the agent's own account](#watching-an-inbox-as-the-agents-own-account). |
| `tree_cmd` | no | Argv string run in place of the context watcher's own git check for this row, usually a sudo wrapper into the agent's account. See [Checking a tree as the agent's own account](#checking-a-tree-as-the-agents-own-account). |
| `inflight_cmd` | no | Argv string run in place of the context watcher's own check for something still running, usually a sudo wrapper into the agent's account. See [Holding back while something is running](#holding-back-while-something-is-running). |
| `restart_cmd` | no | Argv string that restarts the running agent, run instead of ending its session. Hermes rows need it to be restarted at all, and so do Codex rows with `run_as` but no `tmux_cmd`. See [Restarts on request](#restarts-on-request). |
| `codex_state_dir` | no | Codex driver's state directory, containing `status.json` and, by default, `codex-driver.sock`. |
| `codex_socket` | no | Override the Codex command socket path. A non-empty `<socket>.path` pointer takes precedence. |
| `hermes_peer_uid` | no | Optional non-negative integer peer uid allowed in addition to the broker's uid for the command socket (Codex and Hermes). |
| `hermes_health_url` | with `hermes` | The gateway's health URL, `http` or `https`, without credentials. |
| `hermes_socket` | with `hermes` | Absolute path of the gateway's command socket. |
| `hermes_home` | no | Absolute path of the gateway's home, holding `gateway.pid` and `state/context.json`. Default: the folder of `hermes_socket`. |
| `hermes_context_window` | no | Positive integer: the model's context window in tokens. Unset means no context reading. |
| `codex_context_window` | no | Positive integer window for the optional Codex pane-percent fallback. Unset disables the fallback. |
| `codex_context_regex` | no | Optional fallback regex with a named `percent` group. Default: `·\s+Context\s+(?P<percent>\d+)%\s+used`. |
| `heartbeat_interval_high`, `heartbeat_interval_normal`, `heartbeat_interval_lean` | no | Whole seconds between heartbeats in that mode, or `"off"`. See [The heartbeat plan](#the-heartbeat-plan). |

Other keys are kept as they are. One bad row fails the whole read: the broker logs the row number and field
and keeps using the last good copy. If the very first read fails, it has no sessions.

A Codex row can sit beside Claude Code rows, for example:

```json
{"name": "coder", "host": "box-a", "cwd": "/srv/agents/coder",
 "harness": "codex", "launch_cmd": "run-agent coder",
 "codex_state_dir": "/srv/agents/coder/state"}
```

Here `run-agent` is the site's launch wrapper for codex-driver. The supervisor remains harness-independent:
resurrection uses the row's existing `launch_cmd`, `cwd` and `env`,
with the same host, stood-down, backoff and no-new-server guards. It never infers a launch command from a harness.

### Codex under a separate account

For an agent with its own unprivileged account, add `run_as`:

```json
{"name": "coder", "host": "box-a", "cwd": "/srv/agents/coder",
 "harness": "codex", "run_as": "agent-user",
 "launch_cmd": "/opt/codex-driver/spawn-codex.sh /etc/agents/coder.conf --tmux",
 "codex_state_dir": "/srv/agents/coder/state", "hermes_peer_uid": 1201}
```

Use the actual numeric uid of `agent-user` for `hermes_peer_uid`. Despite its historical name, this existing
field also allows the Codex socket's peer uid, in addition to the broker's own uid. The peer check stays on;
group membership alone does not authenticate a socket server.

Provision these prerequisites through your deployment tooling, not fleetctl:

1. Create the dedicated agent account and a control group, for example `agent-control`. Set the driver's
   `control_group` to that group and add the control-plane account, for example `fleet-control`, to it.
   Restart the control-plane service after membership changes. The driver must grant the group socket access
   and status-file reads. Parent directories and any socket pointer path also need traversal/read access.
   Do not share the agent's tmux socket, grant root, or open permissions to everyone.
2. Install a root-owned launcher and config that neither account can modify. Allow only that exact launcher
   and argument list in sudoers, validated by the site's normal sudoers checks. For this example:

   ```sudoers
   fleet-control ALL=(agent-user) NOPASSWD: /opt/codex-driver/spawn-codex.sh /etc/agents/coder.conf --tmux
   ```

   Do not grant a shell, `ALL`, or wildcard arguments. The launcher must create the session under the target
   account with `--tmux` and return, refusing duplicate sessions. Configure its own tmux socket and process
   lifecycle there. Sudo changes uid, not the service cgroup: deployment must arrange that account's session
   lifetime independently of control-plane restarts.
3. Set `launch_cmd` to the launcher and arguments using shell-style quoting only for argument boundaries.
   fleetctl splits it into argv and executes `sudo -n -u <run_as>`, then `--`, then the argv, with `shell=False`, a 60-second
   timeout. No expansions, pipelines, redirections or shell operators are evaluated.
   The command starts in `/`, not in the row's `cwd`, so the control-plane account needs no access to the
   agent's directory. The launcher must set the session's working directory itself (for example
   `tmux new-session -c`), and use absolute paths.
   The row's `env` is added to sudo's input environment, but sudo's environment policy still applies. Put
   required agent settings in the launcher's config rather than granting unrestricted environment preservation.

Among `run_as` rows, only Codex uses driver liveness. A queue reply with a boolean `busy` flag, or a status heartbeat with
`updated` within 300 seconds (at most 30 seconds ahead), means **alive**, including busy agents. A missing or
connection-refused command socket plus a missing status file or a valid heartbeat older than 300 seconds means
**dead** and permits resurrection with the existing per-row backoff. Missing status and socket allow first boot.
Timeouts, permission failures, malformed or unconfigured status, and future timestamps mean **unknown** unless
another signal establishes alive. Unknown never spawns or resets backoff; it escalates once until resolved,
with the existing five-minute failed-delivery retry. A stale heartbeat alone never permits a restart while the
socket is unresponsive. Check permissions and driver health when an unknown row is escalated.

All `run_as` rows are checked even if the broker's tmux server is down. When every row has `run_as`, the runtime server
is not probed and status reports `server: not_used`. Mixed registries still apply the original server guards
to ordinary rows only. Rows without `run_as` behave as before. For Codex rows, clear uses the same driver queue and `/new` socket
operation. Context uses fresh status tokens/window; the optional pane fallback is disabled for `run_as` rows
because the control plane cannot reach that account's tmux.

### Claude Code under a separate account

A Claude Code agent with its own account needs two things: a launcher that sudo runs to start it, and the tmux
wrapper that lets fleetctl see and type into its session.

```json
{"name": "helper", "host": "box-a", "cwd": "/srv/agents/helper",
 "harness": "claude-code", "run_as": "agent-helper",
 "launch_cmd": "/usr/local/libexec/spawn-claude /etc/agents/helper.conf",
 "tmux_socket": "/run/fleet-tmux/helper/tmux.sock",
 "tmux_cmd": "sudo -n -u agent-helper /usr/local/libexec/fleetctl-tmux"}
```

`harness` must be written out, and `tmux_cmd` with an absolute `tmux_socket` is required. Provision both:

- The launcher. fleetctl runs `sudo -n -u <run_as>`, then `--`, then the `launch_cmd` argv, under the same
  rules as the Codex one above (root-owned, exact sudoers line, no shell, 60-second timeout, the row's `env`,
  started in `/`). It starts a detached session named exactly as the row's `name` on the row's `tmux_socket`,
  in the agent's working directory, starting that tmux server if needed, refuses duplicates, and returns.
  `spawn-claude` is a placeholder for your own script.
- The tmux wrapper and its sudoers line, as in [the wrapper contract](#the-wrapper-contract). It must pass
  through tmux's exit status and error output unchanged. The supervisor never runs `new-session` for these
  rows, so the wrapper does not need to allow it or `set-option`.

The supervisor asks `has-session` on the row's own server:

| Answer | State |
|---|---|
| Exit status 0 | **alive** |
| tmux reports no such session, no sessions, no server on that socket, or no socket file | **dead**: the launcher runs, with the usual per-row backoff |
| Anything else: a timeout, sudo or the wrapper refusing, a permission error | **unknown**: escalated once, never launched |

As with any tmux row, alive means the session exists, whatever its pane shows. Clear, context reads, the
supervisor's [`pane_state` reading](#status-file) and `fleetctl attach <agent>` go through `tmux_cmd` and `tmux_socket`. The context watcher's force-clear also needs
a clean tree, which it checks by running `git status` in `cwd` as the control-plane account. That account needs
read access to the whole tree, `.git` included; without it there is no force-clear and the log says why, while the
ceiling nudge and the agent's own `clear-request` still work. To keep the tree private, let the agent's account run
the check with [`tree_cmd`](#checking-a-tree-as-the-agents-own-account). The tree may belong to another account: the check trusts
that one folder for its own calls only and [runs nothing the repo's config names](#whose-tree-it-is). Do not add the
tree to the control-plane account's git `safe.directory` list: the agent controls that repository's config, and any
other git command run there could then run the agent's programs as the control plane.

### Hermes

A Hermes agent is a gateway service, not a terminal session. Nothing changes until a row says `harness: "hermes"`:

```json
{"name": "concierge", "host": "box-a", "cwd": "/srv/agents/concierge",
 "harness": "hermes", "run_as": "agent-concierge",
 "launch_cmd": "/usr/local/libexec/start-gateway concierge",
 "hermes_health_url": "http://127.0.0.1:8700/health",
 "hermes_socket": "/srv/agents/concierge/control.sock",
 "hermes_peer_uid": 1202, "hermes_context_window": 200000}
```

fleetctl never makes a tmux call for such a row, so it works with the tmux server down, any `tmux_socket` or
`tmux_cmd` on it is ignored, and `fleetctl attach` refuses it. It has no `pane_state`, and the stuck-dialog and
stalled-session checks do not cover it.

**Liveness.** Each sweep sends one GET to `hermes_health_url`, with a 5-second limit for the whole request. It follows
no redirect and uses no proxy.

| Answer | State |
|---|---|
| 200 with a JSON object whose `status` is `ok` | **alive** |
| Connection refused | **dead**: `launch_cmd` runs, with the usual per-row backoff and escalation |
| Anything else: a timeout, another status, a redirect, bad JSON, a host that does not resolve | **unknown**: escalated once, never started |

Use an address such as `127.0.0.1`, not `localhost`: a name with several addresses only counts as refused when the
last address tried refuses. Put the health endpoint of each agent on its own port, since fleetctl cannot tell whose
gateway answered.

**Start.** `launch_cmd` must start a service and return within 60 seconds. It is split into argv and run without a
shell. With `run_as` it runs through sudo from `/`, under the same rules as the
[Codex launcher](#codex-under-a-separate-account). Without `run_as` it runs directly as the broker's account, in `cwd`,
with the broker's environment plus the row's `env`. Have it ask a service manager to start the gateway
(`systemctl start <unit>`). A process it leaves in the background would keep the broker's environment, secrets
included, and would stop with the broker's unit.

**Busy, clear and context** use the command socket, one JSON line per request, with the same peer uid check, connect
limit and byte cap as Codex:

- `{"op":"queue"}` must answer `type: "queue"` with a boolean `busy`, else the state is unknown and nothing is cleared.
  Its `session_id` names the main session.
- A clear waits up to `FLEETCTL_IDLE_WAIT_S` for idle, asking again when a reply takes over 5 seconds, then sends
  `{"op":"say","text":"/new","when":"idle","silent":true}` with a 20-second limit. `finished` or `held` without an error
  means the reset was accepted. `held` means a turn started in between and `/new` runs when that turn ends. The boot
  nudge then goes out as a second `say`, also with `"when":"idle","silent":true`, so the agent's start-up reply is not
  posted to the operator's chat. An agent that has something to say sends the message itself. `accepted` or `held` means
  the nudge was taken. When it is refused with `busy:`, fleetctl waits up to `FLEETCTL_IDLE_WAIT_S` for idle and sends it
  again. A nudge that is not taken pages once.
- An error starting with `busy:` refuses the clear and starts no cooldown. Any other answer refuses it and starts the
  cooldown, since the reset may have run. A socket that cannot be used refuses it without a cooldown. Every refusal
  pages once, and never with the gateway's own text.
- Context comes from `<hermes_home>/state/context.json`, at most 1 MiB:

  ```json
  {"sessions": {"<session id>": {"prompt_tokens": 12345, "ts": 1797984002}}}
  ```

  Only the main session's record counts. There is no reading when it is missing or malformed, when its `ts` is older
  than the modification time of `<hermes_home>/gateway.pid` (an earlier process wrote it), when that file is missing,
  or without `hermes_context_window`.

**What the site must provide**, for an agent under its own account:

1. Socket access. The control-plane account (here `fleet-control`) needs write permission on `hermes_socket` and
   traversal rights on its parent folders, for example through a shared control group. Set `hermes_peer_uid` to the
   numeric uid the gateway runs as. Group access alone does not pass the peer check.
2. State access. The same account needs to read `<hermes_home>/state/context.json`, and to traverse `<hermes_home>` so
   it can see the modification time of `gateway.pid`. The gateway must replace `gateway.pid` on every start and keep
   these permissions when it rewrites the state file. Do not open the rest of its home.
3. A root-owned launcher that neither account can modify, and an exact sudoers line for it and its arguments:

   ```sudoers
   fleet-control ALL=(agent-concierge) NOPASSWD: /usr/local/libexec/start-gateway concierge
   ```

   No shell, no `ALL`, no wildcards. `start-gateway` is a placeholder for your own script. It must do nothing when the
   gateway is already running.

### Agents on their own tmux server

When each agent runs under its own account, each one has its own tmux server, and tmux before 3.3 has no
server access lists, so the broker cannot share one server with them. Instead a row names its server and the
command that reaches it:

```json
{"name": "helper", "host": "box-a", "cwd": "/srv/agents/helper", "launch_cmd": "run-agent helper",
 "tmux_socket": "/run/fleet-tmux/helper/tmux.sock",
 "tmux_cmd": "sudo -n -u agent-helper /usr/local/libexec/fleetctl-tmux"}
```

Every control-plane tmux call fleetctl makes for that row (the supervise loop's liveness check and resurrect, the pane
classifier's reads, the clear driver's `/clear` and boot nudge, the context watcher's pane reads and its
force-clear) runs as `<tmux_cmd argv> -S <tmux_socket> <subcommand ...>`, with `shell=False` and the
`FLEETCTL_TMUX_TIMEOUT_S` timeout. Rows without these fields use the configured server, exactly as before, and
two rows never share a call: each name is routed to its own row's server. Each distinct server is probed on its
own, so one account's server being down holds back only that account's rows. It is escalated under the
subject `server:<socket path>` and listed in the status file's `servers` map.

`tmux_socket` alone (no `tmux_cmd`) points a row at another server of the broker's own account. `tmux_cmd`
needs an absolute `tmux_socket`: tmux started under another account would resolve socket names in that
account's directory, and the wrapper should only ever reach one fixed path.

#### The wrapper contract

Install the wrapper and its sudoers line through your deployment tooling. fleetctl only runs it. The wrapper
is root-owned, not writable by either account, and runs `tmux -S <socket>` with the arguments it was given
after checking them. It must refuse any socket other than the one fixed for that account, and should refuse
any subcommand not listed below. A sudoers line for the example row:

```sudoers
fleet-control ALL=(agent-helper) NOPASSWD: /usr/local/libexec/fleetctl-tmux -S /run/fleet-tmux/helper/tmux.sock *
```

The `*` is unavoidable here (session commands and key text vary), which is why the wrapper, not sudoers, does
the argument check. These are the control-plane argv forms fleetctl sends after `-S <socket>`. `NAME` matches
`[A-Za-z0-9_-]{1,64}`; other upper-case words are values:

| Used by | Argv after `-S <socket>` |
|---|---|
| server probe, session count | `list-sessions -F #{session_id}` |
| liveness (every row but Codex `run_as`) | `has-session -t =NAME` |
| resurrect | `-N new-session -d -s NAME -x WIDTH -y HEIGHT [-c CWD] COMMAND ; set-option @fleetctl_spawn_id OWNER` |
| resurrect cleanup | `display-message -p -t =NAME: #{session_id}<TAB>#{@fleetctl_spawn_id}`, then `kill-session -t $ID` |
| kill (restart of a [stalled session](#stalled-sessions), `run_as` rows included) | `kill-session -t =NAME` |
| [dead panes](#dead-panes), only with `FLEETCTL_SUPERVISE_REAP_DEAD` | `display-message -p -t =NAME: #{session_id}<TAB>#{W:#{P:#{pane_dead}}}<TAB>#{S:x}<TAB>#{@fleetctl_spawn_id}`, then `if-shell -F -t $ID: CONDITION COMMAND`. `CONDITION` is `#{&&:#{==:#{@fleetctl_spawn_id},OWNER},#{==:#{W:#{P:#{pane_dead}}},ONES}}`, for a row without `run_as` wrapped as `#{&&:...,#{!=:#{S:x},x}}`. `COMMAND` is one word: `kill-session -t '$ID'` |
| pane classifier, context, started and dead-pane checks | `display-message -p -t =NAME: #{pane_dead}<TAB>#{pane_pid}<TAB>#{pane_current_command}<TAB>#{pane_width}<TAB>#{pane_height}<TAB>#{pane_current_path}` |
| pane classifier | `capture-pane -p -e -J -t =NAME:` |
| context | `capture-pane -p -J -t =NAME:` (optionally followed by `-S -LINES`) |
| copy mode | `display-message -p -t =NAME: #{pane_in_mode}`, then `send-keys -t =NAME: -X cancel` |
| `/clear`, boot nudge, force-clear | `send-keys -t =NAME: -l` followed by the words `--` and `TEXT`; and `send-keys -t =NAME: KEY...` (`Enter`, and the classifier's clear keys: `C-e C-k DC C-u BSpace` for Claude Code) |

A wrapper that checks its arguments must allow `-e` on `capture-pane`. If it refuses, the pane classifier cannot
read that agent's pane, so every clear for it is refused with "pane could not be read", and the supervisor can
neither show its `pane_state` nor page when it is [stuck on a dialog](#stuck-dialogs).

`if-shell` can run any tmux command, and without `-F` a shell command. A wrapper should allow only the exact form in the
table, where `OWNER` is 32 hex digits, `ONES` is one or more `1`, and `$ID` is `$` and a number, the same both times. A
wrapper that refuses it only loses the dead-pane restart: the broker log then says the session is still there.

The separate operator-only attach command uses `attach-session -t =NAME`. It inherits the terminal and has no
timeout. Do not add interactive attach to the control-plane account's wrapper permissions.

`COMMAND` is the row's `launch_cmd` (with its `env` prefix), so `new-session` runs a command as the agent
account. That is the point of resurrect, but it means the wrapper grants exactly what that account can do:
keep the account unprivileged. A wrapper that also wants to pin `COMMAND` can compare it with the launch
command it expects. Sudo changes uid, not cgroup, as with `run_as` above: arrange the agent server's lifetime
outside the control plane. The supervisor never starts that server (`-N`), so start it from the account's own
unit or login session.

## Hosts

Set `BROKER_HOST` to the name your rows use for this machine. A broker only treats rows whose `host` equals
its `BROKER_HOST` as its own. In the example above, a broker with `BROKER_HOST=box-a` owns `helper` and
`archivist`. `old-agent` has no `host`: it is a legacy row from before hosts existed and belongs to no
fleetctl broker. With `BROKER_HOST` unset, a broker owns nothing.

This lets two machines share one registry while agents move from one to the other: give a moved agent a new
row with the new `host`, and stand the old row down.

## Temporary agents

An agent started for one job has no row in the registry file. Set `FLEETCTL_SESSIONS_DIR` to a folder and give each such
agent its own `*.json` file there with one row. It needs the registry settings too. The file name does not matter.

```json
{"name": "job-a", "host": "box-a", "cwd": "/srv/agents/job-a", "launch_cmd": "run-agent job-a",
 "temporary": true, "bus_name": "spare-c", "expires_at": 1765000000}
```

The row follows the same rules as a registry row, and two more keys count:

| Field | Required | Meaning |
|---|---|---|
| `temporary` | yes | Must be `true`. In the registry file itself the key has no effect. |
| `expires_at` | no | Unix seconds. From then on the row does not count, even if the session still runs. |

Clears, compacts, `context-check` and the context watcher treat these agents like any other. The supervise loop watches
them but never starts or restarts one, and refuses their `respawn-request`. When the session is clearly gone, it writes
`ended_at` into the file, and the row does not count any more. A row without a terminal session (Hermes, or Codex with
`run_as`) has to be gone in two sweeps in a row. It deletes no files. A control plane that does not run as root can't mark
a file owned by root, so that row keeps its bus name until the file is removed or `expires_at` passes. An agent that has
not been seen yet reads `starting` and has 5 minutes to come up, so write the file first and then start the session.

- The folder must be an absolute path and belong to the control plane's account or root, and nobody else may be able to
  write to it (no group write either). Otherwise it is refused as a whole. The same goes for each file.
- A bad file is logged and skipped. The other rows still count.
- The registry file wins. A temporary row that reuses a name, a bus name, `codex_socket`, `codex_state_dir` or
  `hermes_socket` from any of its rows, stood down or not, is skipped. When two files have the same
  `name`, or share one of those three paths, both are.
- Write a file under another name and rename it into place, so that a half-written one is never read.

### Starting one

`fleetctl start --spec FILE` does all of this from a short description, and `fleetctl stop NAME` ends the agent, removes
its file and frees its bot name. Both are off until `FLEETCTL_LAUNCH_PATH` is set. They also need the registry settings,
`FLEETCTL_SESSIONS_DIR` and the [identity leases](#identity-leases), all exported in the shell as for
[attach](#operator-attach). Run them as the control plane's account.

```json
{"name": "job-a", "harness": "claude-code", "folder": "/srv/agents/job-a", "prompt": "/srv/prompts/job-a.md",
 "model": null, "effort": "high", "slice": "agents.slice"}
```

`model`, `effort` and `slice` are optional; `prompt` is the path of a file with the first prompt. Without a model, the
[model table](#the-model-table) is asked for the leased bot name in the current mode. No answer refuses the start, and so
does `stand-down`, even next to a model in the spec. With no model table either, the harness uses its own default.

The launch file has one template per harness. `config/fleet-launch.example.json` has one for each that fleetctl knows.

| Key | Meaning |
|---|---|
| `roots` | Absolute paths. An agent's folder must be below one of them once all symlinks are resolved. |
| `ready_s` | Seconds an agent may take to be ready (default 120, at most 180). |
| `harnesses.H.argv` | The command, one argument per item. |
| `harnesses.H.account_argv` | Optional command in front of it, such as `sudo -n -u helper --`. |
| `harnesses.H.stop_argv` | Command that ends the agent. Required without a terminal session (Hermes, or Codex with `run_as`); otherwise the session is ended. It must succeed when nothing runs, and also end an agent that is still coming up: it runs after a failed direct launch too. |
| `harnesses.H.env` | Extra variables. |
| `harnesses.H.row` | More keys for the agent's row, such as `tmux_socket`, `run_as` or `hermes_socket`. |

- Placeholders: `{name}`, `{folder}`, `{prompt_file}`, `{model}`, `{effort}`, `{slice}`, `{bot_name}` and `{bot_env}` (the
  path of the bot's env file). They are filled in inside each argument, so spaces and quotes in a value do no harm. A
  list within `argv`, like `["--model", "{model}"]`, is left out when its value is empty. A prompt, model, effort
  or slice that `argv` has no place for refuses the start (for the slice, `account_argv` counts too).
- The agent's environment is `PATH`, `HOME`, `USER`, `LOGNAME`, `SHELL`, `LANG`, `TZ`, `LC_*`, `XDG_*`, a `TERM` for tmux
  and the template's `env`, nothing else. sudo drops most of that, so hand such an agent its values as arguments.
- A row with `run_as` needs `account_argv`. That command and a Hermes one are run directly and must return within 60
  seconds. Everything else gets a session on its tmux server, which must be running. `slice` puts that session in the
  slice; a command that is run directly has to take `{slice}` itself.
- When a step fails, the earlier ones are undone. When it is not clear whether the agent runs, its file and its bot name
  are kept and someone is paged (`FLEETCTL_SUPERVISE_ESCALATE_TO`). Look at it, then run `fleetctl stop NAME`. When the
  undo fails, the error and the page give both reasons and say what to do once the cause is gone. Mostly that is
  `fleetctl stop NAME`. When the start failed before it had saved its lease, for example because the name is in use or the
  disk is full, `stop` can't free the bot name: [free it by hand](#identity-leases). When the error also names a claim file
  (`.NAME.lease` in the sessions folder) that stays behind, run `stop` after that to clear it.
- A name that `exists already` may belong to an agent that has ended. Then `fleetctl stop NAME` frees it. Don't stop one that
  still runs, that would end the other agent: use another name.
- When `stop` finds that the start never saved its whole lease, or was killed before it made its claim file, and a bot name
  is still leased to that agent, it fails and names the bot. Free it by hand. If there is a claim file, run `stop` again.
- `stop` only takes agents that `start` started, and keeps everything until the agent is clearly gone. Run it for an agent
  that ended by itself too: nothing else frees its bot name. A Codex driver counts as gone 5 minutes after the last
  update of its `status.json`, or at once when `stop_argv` removes that file.
- When an agent was launched but its row file is missing, `stop` can't tell whether it runs: it keeps the bot name and
  pages. Once you are sure the agent is gone, delete the line `tried` from `.NAME.lease` in the sessions folder and run
  `stop` again.

### Preparing the command gate

Some command gates need a folder or a registration for each agent. With `EXEC_GATE=exec`, `fleetctl start` runs
`EXEC_GATE_PREPARE_COMMAND` once it has the lease and before it starts anything. The command gets four more arguments: the
agent's name, its harness, its account (the row's `run_as`, empty without one) and its folder. It prints one JSON object:

```json
{"env": {"GATE_DIR": "/run/my-gate/job-a"}}
```

- The agent gets these variables on top of its environment. Only names listed in `EXEC_GATE_PREPARE_ENV` are accepted.
  Values must be printable text. They show up in the process list, so pass the path of a secret and never the secret.
- sudo drops them. With an `account_argv` it has to be told to keep them (`--preserve-env=GATE_DIR`), or the gate must find
  its folder by the agent's name.
- fleetctl can't tell whether a variable reached the gate. A gate that needs one must itself refuse every call when it is
  missing.
- A command that fails, takes longer than 30 seconds, prints something else or sets another name refuses the start. After
  30 seconds it is killed. One that runs as root can't be, and then the error says that it may still be running. A shell
  script that calls `sudo` is different: the script is killed, but the root child it started can go on running, and the
  error does not say so.
- `EXEC_GATE_CLEANUP_COMMAND` gets the same arguments. It runs in `stop` once the agent is gone, and after a failed start,
  even when the prepare command itself failed. When it fails, run `stop` again until it succeeds. After a failed `stop` the
  bot name is free but the agent's name is not, after a failed start both are taken.
- The start saves the clean-up command before it runs the prepare command, so `stop` can also clean up after a start that
  was killed. A changed setting counts from the next start. When a power cut left only a part of that saved command, the
  prepare command never ran: `stop` logs it and skips the clean-up.
- The clean-up must be harmless, and succeed, when the prepare command never ran or never finished, and when it runs a
  second time. The prepare command can even still be running: it outlives a start that was killed, and one that runs as
  root outlives the time limit. If yours can take long, let the clean-up end it or wait for it first, or it may finish
  its set-up after the clean-up.
- Both commands run in `/` with only `PATH`, `HOME` and the names in `EXEC_GATE_INHERIT_ENV`. Their stderr is shown.
- With `FLEETCTL_REQUIRE_GATE=1` a start is refused when the gate is `none`, or any other that doesn't prepare sessions,
  `exec` without a prepare command included.

Export these settings in the shell like the others. A provider module can do the same with its own `prepare_session`
([hermes.md](hermes.md#plugging-in-your-own-exec-gate-general-worker-only)).

### Borrowed bus names

`bus_name` is for an agent whose bot has another name than its session. It works in the registry file too. With
`"bus_name": "spare-c"` a DM from `spare-c-bot@chat.example.com` counts as this row's, answers go back to that bot, and the
row's own `name` is no longer accepted as a sender.

When the bot goes to the next agent, the old row must stop counting first: through its `ended_at`, its `expires_at`, or by
deleting the file. While two live rows have the same bus name, or a skipped file claims it as well, requests from that bot
are refused for both, so a clear does not reach the old session. That includes a file skipped because others can write to
it, even when its row says it is over.

There is one exception: the bus name in a file that has broken JSON, is too large or can't be read is not known. If the
old row is still live then, a clear from the new agent reaches the old session. So write each file under another name and
rename it into place, and end the old row first. Without the supervise loop nothing writes `ended_at`.

### Leased agents

Another program may start helpers on this host and lend each one a bot from a pool. With `FLEETCTL_LEASED_PATH` set to that
program's pool file, such a helper can send `clear-request`, `compact-request` and `context-check`, and the context watcher
looks after it. Claude Code sessions only. It is off by default and needs the registry settings and `FLEETCTL_CLEAR`.

```json
{"bots": [
  {"id": "loan-1", "state": "leased", "leased_to": "helper-x", "host": "box-a"},
  {"id": "loan-2", "state": "free"}
]}
```

| Field | Meaning |
|---|---|
| `id` | The bot's name on the bus: `loan-1` sends from `loan-1-bot@`, by `FLEETCTL_BUS_ADDRESS_PATTERN`. |
| `state` | `leased` while the bot is lent. Any other text means that it is not. |
| `leased_to` | The tmux session of the agent that has the bot. |
| `host` | Must equal `BROKER_HOST`. A lease without it, or with another one, belongs to another box. |

Other fields are ignored, and a path to a bot's env file is never used or opened. fleetctl only reads the file, again on
every lookup, so an agent is known exactly as long as its lease. Have the other program rename a finished file into place.
A file that can't be read or has a bad row means no leased agents and one log line; the registry's agents carry on. Whoever
can write to the file decides which sessions can be cleared, so keep `FLEETCTL_LEASED_NAMES` narrow.

- **Clears.** A request goes through the same checks, cooldown and pages as any other. The line typed afterwards is
  `FLEETCTL_LEASED_NUDGE`. A clear that has begun is finished, even when the lease ends in the middle of it.
- **Refusals.** A bot that is in the file but has no live lease on this host gets one DM with the reason for each request
  word it sends. A bot that is in neither list is logged and gets nothing.
- **Clashes.** The registry and the files in `FLEETCTL_SESSIONS_DIR` win. A lease whose bot or session has a name from
  there, whatever its host and also when stood down, is refused with a log line. So are leases that share a bot or a session,
  and a session that doesn't match `FLEETCTL_LEASED_NAMES`.
- **The context watcher** uses one floor and ceiling for all of them, not the floors file. At the ceiling the agent gets the
  usual DM. After `FLEETCTL_LEASED_IDLE_S` idle seconds past the ceiling it is force-cleared. The urgent and churn rules don't
  apply. The tree check and the [in-flight check](#holding-back-while-something-is-running) must both pass, whether or not
  `FLEETCTL_CONTEXT_INFLIGHT` is on. If one can't run, the agent is left alone.
- **Its folder** is the one its tmux pane is in, which for Claude Code is the folder it was started in.
- **The supervise loop** doesn't know these agents. They are never started, restarted or reported as missing, and a
  `respawn-request` is refused.

Helpers under an account of their own need `FLEETCTL_LEASED_TMUX_CMD` ([the wrapper contract](#the-wrapper-contract)) and,
for force-clears, `FLEETCTL_LEASED_INFLIGHT_CMD` and usually `FLEETCTL_LEASED_TREE_CMD`. They work like the row keys
[`tree_cmd`](#checking-a-tree-as-the-agents-own-account) and `inflight_cmd`, except that one command serves every helper:
`{cwd}` in it becomes the agent's folder, as one argument. The wrapper should refuse folders outside the helpers' own.

| Variable | Default | Meaning |
|---|---|---|
| `FLEETCTL_LEASED_PATH` | unset (off) | The pool file, an absolute path. |
| `FLEETCTL_LEASED_NAMES` | `*` | Shell pattern for the session names, such as `helper-*`. |
| `FLEETCTL_LEASED_TMUX_SOCKET` | `FLEETCTL_TMUX_SOCKET` | Their tmux server, a socket name or an absolute path. |
| `FLEETCTL_LEASED_TMUX_CMD` | unset | Run in place of `tmux`. Needs an absolute socket path. |
| `FLEETCTL_LEASED_TREE_CMD`, `FLEETCTL_LEASED_INFLIGHT_CMD` | unset | The two checks as commands. Each must contain `{cwd}`. |
| `FLEETCTL_LEASED_NUDGE` | `Your context was cleared. Read the brief in your working folder again, then carry on with your work.` | The line typed after a clear. One printable line, or the clear driver stays off. |
| `FLEETCTL_LEASED_FLOOR`, `FLEETCTL_LEASED_CEILING` | `100000`, `150000` | Tokens. A floor above the ceiling is logged, and both defaults are used. |
| `FLEETCTL_LEASED_IDLE_S` | `600` | Idle seconds past the ceiling before the force-clear. |

`fleetctl/leased.py` reads the file through a small interface, `LeaseSource`, with one method that lists the bots and who
has them. Another source is a subclass of it. fleetctl's own [identity leases](#identity-leases) are not one yet.

## Chat wake and hosts

The chat wake auto-reply ([settings.md](settings.md#chat-wake)) reads the same kind of registry from
`ZULIP_REGISTRY_PATH` and uses the same host rules:

- A bot whose row names a `host` and is not stood down is live on that host. No other broker listens for it,
  even if an older row for the same bot is stood down. This holds with or without `BROKER_HOST`, so a
  broker never answers for an agent that moved away.
- With `BROKER_HOST` set, only rows with that `host` count, so legacy rows are ignored.
- With `BROKER_HOST` unset and no `host` in any row, nothing changes.

An agent's live row may be in a different file from the one chat wake reads, for example after a move to a
machine with its own registry. Chat wake therefore also reads `ZULIP_LIVE_REGISTRY_PATH`, which defaults to
`FLEETCTL_REGISTRY_PATH`. A bot with a row there that is not stood down, on any host, is not listened for. A row
claims a bot by its `bot_env`, or by `name`: the same name as the chat registry row, or the bot handle with or
without `-bot`. If the file is configured but cannot be read, the last good set is kept, and if there has been
no good read nothing listens.

Chat wake does not apply the schema check above; it keeps its own looser rules for the rows it reads.

## Session runtime

`fleetctl.runtime.SessionRuntime` is the interface for named sessions:

| Call | What it does |
|---|---|
| `has_session(name)` | True if the session exists. A call that times out answers True: a slow multiplexer must never look like a dead session and cause a second copy to start. |
| `spawn(name, command, cwd=None, env=None, scope=None, start_server=True)` | Starts a detached session. `command` is an argv list or a shell string. `env` adds variables, `scope` names a resource slice. Raises `SessionError` and creates nothing on failure. With `start_server=False` the create call itself refuses when the runtime's server is not running and raises `ServerNotRunning`, instead of starting a server. tmux does this with its `-N` flag (tmux 3.2 or later; an older tmux refuses the command, so it still fails closed). |
| `kill(name)` | Stops the session. True if it was stopped. |
| `capture_pane(name, lines=None)` | The pane's text, with `lines` of scrollback when given, or None. |
| `capture_styled(name)` | The pane's visible text with its attributes as escape sequences, or None. The pane classifier reads this. A runtime that does not implement it answers None, and the pane gate refuses its sessions. |
| `send_keys(name, *keys)` | Sends key names such as `Enter` or `C-c`. |
| `send_literal(name, text, enter=False)` | Types `text` exactly as given, then Enter if asked. |
| `pane_facts(name)` | A `PaneFacts(dead, pid, command, width, height, path)` for the active pane, or None. |
| `server_running()` | True when the runtime's server is up, False when it is down, None when it could not tell. The default (for a runtime with no server) is True. tmux asks with `list-sessions`, which never starts a server. |
| `session_count()` | How many sessions the runtime's server holds, or None (the default) when it could not tell. Asked before a [stalled session](#stalled-sessions) is ended; tmux uses the same `list-sessions` call. |

The read-side calls never raise on a runtime failure; they answer False or None so a supervise loop keeps
going. An invalid session name is a caller bug and raises `SessionError`.

### Environment and slices

Extra variables go in front of the command as `env K=V ...`, so they reach the agent process and not the
multiplexer server. Names must be valid shell identifiers.

When `scope` is set, the command runs under the wrapper in `FLEETCTL_SCOPE_CMD` (systemd-run by default), which
puts the agent in that slice. Before the session is created the wrapper is run once with `true`, behind the same
`env K=V` prefix the real command gets. If that probe fails, times out, or the wrapper is missing or empty, the
spawn raises `ScopeUnavailable` and no session is created.

The probe alone does not prove the real wrapper worked inside the session, so the wrapper's command first writes
an acknowledgement file in a fresh temp directory and only then execs the agent. The spawner waits up to
`FLEETCTL_TMUX_TIMEOUT_S` for that file. If the session exits, its pane dies, or the time runs out first, the
session it just created is killed and the spawn raises `ScopeUnavailable`. A wrapper that switches user or
filesystem view so the file cannot be written therefore refuses too. A session that asked for a slice never runs
without one.

### Failed spawns

`spawn` refuses a name that already exists, or that the runtime cannot answer for in time. That check alone can't
prove a session found later is ours, since another caller can create the same name between the check and our
create. So each spawn tags its session with a fresh owner id (the tmux session option `@fleetctl_spawn_id`), set
in the same tmux command list as `new-session` so it lands atomically with creation and never on someone else's
session. When `new-session` times out (the server may still have created the session before the client gave up)
or a scoped session never acknowledges its start, the spawner reads the session's id and owner tag in one call
and kills it by that id only when the tag matches. Otherwise it leaves the session running and the raised error
says the outcome is indeterminate. A session that was already running under that name is never touched.

### tmux

`fleetctl.tmux.TmuxRuntime` is the shipped runtime. It runs one `tmux` command per call, each with the
`FLEETCTL_TMUX_TIMEOUT_S` timeout, on the server picked by `FLEETCTL_TMUX_SOCKET`. Session names are limited to
letters, digits, `_` and `-` (up to 64), and targets use tmux's exact-match form, so `agent` never matches
`agent-2`. New sessions start at 200x50 so agent interfaces don't render into tmux's small fallback size.

Build the configured runtime with:

```python
import fleetctl

rt = fleetctl.session_runtime_from_env()
rt.spawn("agent-a", ["my-agent", "--resume"], cwd="/srv/agents/a",
         env={"AGENT_NAME": "agent-a"}, scope="agents-a.slice")
```

## The bus

A `Bus` (`fleetctl/bus.py`) does three things:

- `send_dm(name, text)`: DM the agent registered as `name`.
- `start(on_message)`: receive DMs sent to the control-plane bot. Each one arrives as a `BusMessage` with
  `sender` (a registry name), `address`, `text` and `msg_id`.
- `stop()`.

Two more calls are optional and serve the [stalled-session check](#stalled-sessions). `watch_inboxes({name: source})`
names the agents whose own inboxes to watch (a source is the row's `bot_env` path, or its `inbox_cmd` as a list), and
`waiting_dm(name, since)` answers when the oldest DM to that agent after `since` arrived: `0.0` for none, None when the
bus cannot tell. A bus without them answers None, so nobody is judged stalled.

`is_self(address)` is optional too: true for the control-plane bot's own address, which never gets an answer. A bus that
can deliver the bot's own messages needs it.

Callers only ever deal in registry names. The bus turns them into addresses and back.

### Who sent this?

The sender's name comes only from the address the bus server authenticated, never from the message text. A
message that says "I am builder" is just text. The mapping:

1. The address must match `FLEETCTL_BUS_ADDRESS_PATTERN` on `FLEETCTL_BUS_DOMAIN`. With the default pattern
   `{name}-bot@` and domain `chat.example.com`, `builder-bot@chat.example.com` maps to `builder`.
2. The name must be one the registry knows right now: a row's `bus_name`, or its `name` when it has none. The registry is
   passed in as a callable and read on every lookup. The result is always the row's `name`.

Anything else is dropped: another domain, a lookalike domain such as `chat.example.com.evil.example.net`, an
address of the wrong shape, or a name the registry does not know. If the registry cannot be read, every
sender is refused. Sends use the same mapping, so a DM can only go to a registered name.

### Zulip

`FLEETCTL_BUS=zulip` (`fleetctl/zulip_bus.py`) reuses the broker's existing Zulip plumbing:

- Receiving runs the same listener child as [chat wake](settings.md#chat-wake) (`ZULIP_MCP_SCRIPT`), as the
  control-plane bot. It starts at the newest message and skips the bot's own messages.
- Sending runs `zbus dm <address> --stdin` directly, as the control-plane bot, with the zbus binary from
  `NOTIFY_ZBUS`. `NOTIFY_BACKEND` does not apply: a bus DM always goes over zbus, even when escalations go
  to a webhook or email.
- The broker only passes the path in `FLEETCTL_BUS_BOT_ENV` to those children as `ZBUS_ENV`. It never opens
  the file.
- Watching inboxes runs one more listener child per watched agent, as that agent's bot (its row's `bot_env`), at the
  `ZULIP_AUTOREPLY_POLL` rate. The broker keeps only the times messages arrived. The listener script's own debug log
  is `zulip-channel-inbox-<bot>.log` in the temp directory. A row with `inbox_cmd` runs that command as the child
  instead, and the command sets the bot env path, the poll rate and the debug log itself.

Each received event goes through these checks in order, and the first failure drops it: a 1:1 DM only (no
streams, no group DMs), a sender that maps to a registry name, a message id not seen in the last hour, and an
age no older than `FLEETCTL_BUS_MAX_AGE_S`. An exception in `on_message` is logged and the listener keeps
running.

### Bus settings

All in [settings.md](settings.md#fleet-control-plane-bus). A minimal Zulip setup:

```sh
FLEETCTL_BUS=zulip
FLEETCTL_BUS_DOMAIN=chat.example.com
FLEETCTL_BUS_BOT_ENV=/etc/eph-broker/bots/.control-bot-env
ZULIP_MCP_SCRIPT=/usr/local/lib/chat-listener.py
```

`FLEETCTL_BUS_DOMAIN` has no default on purpose: without it the bus stays off, so it can never accept a
sender from a domain nobody chose.

### Adding a bus

Subclass `fleetctl.bus.Bus`, give it a `from_env(sender_map, **kw)` constructor, and register it in `_IMPLS`
in `fleetctl/bus.py`. Use `SenderMap` for identity so the spoofing rules stay the same. Tests drive a bus with
a fake transport; see `tests/test_fleetctl_bus.py`.

## Harness drivers

`fleetctl/drivers.py` holds what fleetctl knows about each harness, one `RuntimeDriver` class per harness. The
supervise loop, the context watcher and the clear driver look it up by the row's `harness` key (default `claude-code`):

| Driver method | Answers |
|---|---|
| `alive(row, now)` | `True`, `False`, or `None` when it cannot tell. `None` never starts anything. |
| `ready(row, now)` | Whether the agent inside [really came up](#agents-that-start-but-do-not-come-up): `True`, `False`, or `None` when it cannot tell. Asks `alive` unless overridden. |
| `uses_session_server(row)` | Whether the row's session lives on a server the broker may only join. False for `run_as` rows and Hermes. |
| `context_source(loader, pane_regex)` | The harness's [context source](#context-sources), or `None` when its context cannot be read. |
| `kind(row)` | What `alive` asks, for log lines and pages: `session` unless overridden. Panes are read only for `session`. |
| `observe(row, ctx)` | Whether the agent is idle or busy, as a `Classification`. Anything unclear is `unknown`, never idle. |
| `clear(row, ctx)` | Resets the agent's context and sends the boot nudge. Returns a `ClearOutcome`. |
| `compact(row, ctx)` | Has the harness [summarize the context](#compacting-instead-of-clearing). Returns a `ClearOutcome`; refuses unless overridden. |

`ctx` is a `ClearContext`: the pane gate, the nudge, the clock and the waits, plus `submitted()`, which starts the
cooldown, and `cleared()`, which posts the compacting marker. The checks that are the same for every harness stay in
[the clear driver](#the-clear-driver).

A harness without a driver gets the existence check of its session and no context reading. A clear for it is refused,
and nothing is typed or sent.

To add a harness:

1. Write its class in `fleetctl/drivers.py`, set `harness`, and add the class to `DRIVERS`. Subclass `SessionDriver`
   when the agent runs in a terminal session the runtime can see, and override only what differs. Subclass
   `RuntimeDriver` when it does not, as Hermes does: `launch_cmd` is then run directly instead of in a session.
2. Return `False` from `alive` only when the agent is clearly gone. A timeout, a permission error or a reply you
   cannot read is `None`.
3. For context reading, write a [context source](#context-sources) and return it from `context_source`.
4. For clearing, write `observe` and `clear`. Call `ctx.submitted()` as soon as the reset may have run, and send only
   fixed commands and `ctx.nudge`. Without them a `SessionDriver` subclass refuses every clear.
5. If the harness needs its own row keys, or should be allowed with `run_as`, extend `validate` in
   `fleetctl/registry.py`.
6. Add it to `tests/test_fleetctl_drivers.py`.

The pane gates are not behind the driver: see [Pane classifier and gates](#pane-classifier-and-gates).

## The supervise loop

`fleetctl/supervise.py` restarts this host's standing sessions when they go missing. Turn it on with
`FLEETCTL_SUPERVISE=1`. It also needs `BROKER_HOST` and `FLEETCTL_REGISTRY_PATH`, since without them the broker
owns no rows. It runs as a thread in the broker, once at startup and then every `FLEETCTL_SUPERVISE_PERIOD_S`.

Each sweep:

1. Reads this host's rows from the registry (keeping the last good copy on a bad read).
2. For ordinary rows (no `run_as`, not [Hermes](#hermes)), asks the session runtime whether its server is running (each row's own
   server when it sets `tmux_socket` or `tmux_cmd`, each server once). If the answer is no, or the runtime does
   not answer, none of that server's rows is spawned this sweep. tmux starts a new server
   when you create a session and none is running, and a
   server started by the broker would be a child of the broker, with its user, environment and cgroup, and would
   go away with it. Start the agents' server from its own unit or login session. The check alone is not the
   guard, since the server can die right after it, so every spawn from the loop also uses
   `start_server=False`: the create call refuses rather than start a server. That row is reported as
   `unchecked`, the remaining ordinary rows spawn nothing, the server is reported `down` and escalated, and the
   refused create does not count toward the row's backoff. tmux exits when its last
   session ends, so a site that wants restarts to work after every agent has died should keep one placeholder
   session on that server.
3. For each row: a `stood_down` row is skipped. A row whose session exists is fine. A row whose session is
   missing is spawned with its `launch_cmd`, `cwd` and `env`, unless it is waiting out its backoff or its row has
   [`watch_only`](#sessions-that-fleetctl-does-not-start).

For ordinary rows the only check is whether the session exists. The loop does not look for a heartbeat, and what
a pane shows never causes a restart unless you turn on [restarts of stalled sessions](#stalled-sessions) or of
sessions with [dead panes](#dead-panes). It can also check that an agent it started
[really came up](#agents-that-start-but-do-not-come-up).
Separate-account rows instead use the signals described above. Once every row has been checked, the sweep reads the
panes of live Claude Code sessions for the [status file](#status-file), the [stuck-dialog page](#stuck-dialogs),
the [stalled-session check](#stalled-sessions) and the [auto-mode wake message](#agents-stopped-by-auto-mode).

### Backoff

Backoff is kept per row. Every spawn counts as an attempt, whether it failed or the session died later, so a
session that starts and dies at once backs off like one that cannot start. After attempt k the next try waits
`FLEETCTL_SUPERVISE_BACKOFF_S * 2^(k-1)` seconds, up to `FLEETCTL_SUPERVISE_BACKOFF_MAX_S` (the wait stops
growing at that cap, however many attempts pile up). A row that hits an unexpected error is reported as `error`
and the rest of the sweep, and the status file, carry on. A session seen alive
`FLEETCTL_SUPERVISE_BACKOFF_MAX_S` or more after its last spawn counts as stable, and its count goes back to zero.

### Escalation

The loop reports what it cannot fix to an escalation sink:

- a spawn that failed,
- a session restarted `FLEETCTL_SUPERVISE_ESCALATE_AFTER` times without becoming stable,
- a `watch_only` session that stays down ([below](#sessions-that-fleetctl-does-not-start)),
- a session server that is not running (only when this host has rows),
- a registry that failed to read,
- a row the runtime refuses (for example a name tmux does not allow),
- a session that sits on a dialog ([below](#stuck-dialogs)),
- a session that no longer reacts to its messages, and its restart ([below](#stalled-sessions), off by default).

Each one is sent once, and sent again only after it has cleared. A send that fails is retried after five
minutes. By default escalations go to the broker log at error level. Set `FLEETCTL_SUPERVISE_ESCALATE_TO` to a
name and, with a bus configured ([The bus](#the-bus)), they are also sent to that name as a DM. The name must map
to an address through `FLEETCTL_BUS_ADDRESS_PATTERN` like any registry name, but it does not have to be one of
this host's rows. It stays reachable when the registry is missing or unreadable, so the alert about that failure
still reaches it. Name an agent whose bus name is its registry name (no other `bus_name`): the name itself is the address
used when the registry can't be read. This only widens who the supervisor may send to; who the bus accepts messages from
is still checked against the registry alone. A different sink is a subclass of `fleetctl.supervise.Escalation`.

Separate-account launcher failures keep a secret-shaped-text-redacted stderr tail (at most 400 UTF-8 bytes,
flattened to one line) in the spawn warning and `last_error`. Escalation pages keep only the exit summary.
Stdout is discarded and no environment dump is recorded. Stderr is drained with a 64 KiB in-memory capture
limit; larger output is omitted with a marker rather than redacting a cut input that could lose a secret's
prefix. Raw stderr is never written to disk.

### Sessions that fleetctl does not start

Some agents are started by something else, such as a systemd unit or a container's restart policy, and are in the
registry for clears and heartbeats. Give such a row `watch_only`. It then needs no `launch_cmd`, and one that is there
never runs:

```json
{"name": "librarian", "host": "box-a", "cwd": "/srv/agents/librarian", "watch_only": true,
 "harness": "hermes", "hermes_health_url": "http://127.0.0.1:8650/health",
 "hermes_socket": "/run/librarian/control.sock"}
```

- A missing session reads `down` in the [status file](#status-file). It is paged once, after the time that
  `FLEETCTL_SUPERVISE_ESCALATE_AFTER` starts with their [backoff](#backoff) would take: 90 seconds with the defaults.
- The page clears as soon as the session is seen alive. The next outage is paged again.
- An ordinary row is checked this way also while its session server is down, and does not count in the page about that
  server.
- Clears, heartbeats and the other checks work as for any row. That is the difference to `stood_down`.
- fleetctl never ends such a session itself, since nothing here would start it again. With a `restart_cmd`,
  [restarts](#restarts-on-request) run that command. Without one they are refused. A session with
  [dead panes](#dead-panes) is paged and left alone.

```
fleetctl supervise on box-a: session librarian is down, for 2 min now. fleetctl only watches it and does not start it: look at what does
```

### Stuck dialogs

An agent that stops at a menu or permission prompt waits until a person answers it. When a live session's pane
reads `dialog` for `FLEETCTL_SUPERVISE_DIALOG_PAGE_S` seconds (default 180, `0` turns this off), the loop sends
one page to the escalation sink:

```
PROMPT stuck: helper (3 min)
```

The page holds the agent's name and the time on the dialog, nothing else. Pane text can be private, so it never
goes into a page, a log line or the status file.

- There is one page per episode. The episode ends when a sweep reads `idle`, `busy` or `unsent`, or when the
  session is gone or stood down. The next dialog is a new episode with its own page.
- A sweep that reads `unknown`, or cannot read the pane, neither ends the episode nor counts toward the time.
- A page that fails to send is tried again after five minutes, like any other escalation, while the dialog is
  still up.
- It needs no status file. It covers rows the pane classifier can read, so Claude Code rows, with or without
  `run_as`. Codex rows are not covered.

Each pane is read on its own thread, through the row's own `tmux_cmd` and `tmux_socket`, after every row has been
checked and restarted. A sweep waits at most two seconds for all of its reads together. A slower one is
used by the next sweep if it has finished by then, and dropped otherwise. An agent whose read hangs gets no second
one until the first returns, so it only loses its own `pane_state`.

### Stalled sessions

A session can be alive, with an idle-looking pane, and still no longer react to its messages. The loop can notice
that, page about it, and restart the session if you allow it. Both are off by default. This example pages after an
hour and restarts the session once:

```sh
FLEETCTL_SUPERVISE=1
FLEETCTL_SUPERVISE_ESCALATE_TO=oncall
FLEETCTL_SUPERVISE_STALL_S=3600
FLEETCTL_SUPERVISE_STALL_RESTART=1
FLEETCTL_BUS=zulip
FLEETCTL_BUS_DOMAIN=chat.example.com
FLEETCTL_BUS_BOT_ENV=/etc/eph-broker/bots/.control-bot-env
ZULIP_MCP_SCRIPT=/usr/local/lib/chat-listener.py
```

Each agent to watch also needs its own bot's env file in its registry row:

```json
{"name": "helper", "host": "box-a", "cwd": "/srv/agents/helper", "launch_cmd": "run-agent helper",
 "bot_env": "/etc/agents/bots/.helper-bot-env"}
```

An agent under its own account can name an [`inbox_cmd`](#watching-an-inbox-as-the-agents-own-account) instead, so the
broker's account never needs to read that file.

A session is stalled when all of these hold:

- It is alive and its pane reads `idle`. A `busy`, `dialog`, `unsent` or `unknown` pane never counts.
- A 1:1 DM to the agent's bot, from anyone but itself, arrived more than `FLEETCTL_SUPERVISE_STALL_S` seconds ago.
- The agent has done nothing since that DM arrived. A busy pane is activity, and so is any change in the last lines
  above the prompt since the sweep before. Only a digest of those lines is kept, in memory.

A quiet agent with no message waiting is healthy, however long it is quiet. The page holds the name and the waiting
time, plus a fixed word or two about a restart. Message and pane text never go into a page, a log line or the status
file:

```
STALLED: helper (61 min)
```

There is one page per episode. The episode ends when the agent does something again, and the next stall is a new one.

**Set the wait longer than any delay in delivery.** A chat bridge may hold a message for a while before it gives it
to the agent, for example to collect a burst. During that hold the message is waiting and the agent rightly does
nothing. The wait must be longer than the longest such hold, with room to spare, or healthy agents are paged and
restarted.

**Test it on one agent first.** To learn when a message arrives, the bus runs a second listener as the agent's own
bot, next to the one the agent runs itself. Before you turn this on everywhere, give one agent a `bot_env` or an
`inbox_cmd`, and check that it still gets every message once and that the chat server accepts both listeners. Rows
with neither are not judged, so you can add agents one by one. With chat wake in use, a row's `bot_env` also marks that
bot as live ([Chat wake and hosts](#chat-wake-and-hosts)).

When a source cannot be read, the answer is "unknown": no page and no restart. That covers a row with
neither `bot_env` nor `inbox_cmd`, a `bot_env` file the broker's account cannot read (logged once per agent), a
listener that is not running, and a pane that cannot be read. The broker passes the file's path to the listener and
never opens the file itself. An agent under its own account usually keeps that file private. Use `inbox_cmd` for it:
read access to the file would let the broker's account act as the agent's bot.

The check prefers to miss a stall over paging a healthy agent. It does not see:

- a message that arrived while the listener was down, or before the broker started,
- a message that arrived in the same sweep period as the agent's last activity (the next message is seen),
- a DM older than `FLEETCTL_BUS_MAX_AGE_S` when the listener hands it over,
- Codex rows.

An agent that answers within one sweep period, and leaves exactly the same lines above the prompt as before, looks
as if it did nothing. Keep `FLEETCTL_SUPERVISE_PERIOD_S` short.

#### Watching an inbox as the agent's own account

With `inbox_cmd` the listener runs under the agent's account, and the bot's key stays there:

```json
{"name": "helper", "host": "box-a", "cwd": "/srv/agents/helper", "launch_cmd": "run-agent helper",
 "inbox_cmd": "sudo -n -u agent-helper /usr/local/libexec/inbox-listener"}
```

The broker splits it into argv and runs it without a shell, from `/`. It passes no `ZBUS_ENV` and no path, so the
wrapper sets everything its listener needs. An example, with placeholder paths:

```sh
#!/bin/sh
export ZBUS_ENV=/etc/agents/bots/.helper-bot-env
set -a; . "$ZBUS_ENV"; set +a
# After the env file, so that it cannot override these.
export ZULIP_CHANNEL_POLL=10
export CHANNEL_DEBUG_LOG=/dev/null
export ZULIP_CHANNEL_INBOX="$HOME/.local/state/inbox-listener/inbox"
export ZULIP_CHANNEL_IMAGES=0
export ZULIP_CHANNEL_HOLD=0
export WAKE_GOVERNOR=off
unset ZULIP_CHANNEL_IDLE_FILE ZULIP_CHANNEL_FOLLOW WAKE_GOVERNOR_LOG
exec /usr/local/bin/uv run /usr/local/lib/chat-listener.py --channel
```

```sudoers
fleet-control ALL=(agent-helper) NOPASSWD: /usr/local/libexec/inbox-listener ""
```

- Install the wrapper owned by root and not writable by either account. The `""` in sudoers means "no arguments".
- It must speak the listener's protocol on stdin and stdout (MCP over stdio, as `ZULIP_MCP_SCRIPT` does). Nothing else
  may go to stdout. `exec` keeps the listener on the pipes the broker opened.
- **The listener must exit when its stdin closes.** The broker often may not signal a process of another account, so it
  closes stdin to stop one, and does not wait for it. A listener that stays alive keeps running until you end it. If it
  only closed its output, that is logged, and no second one is started until it is gone.
- **The listener must not share state files with the agent's own listener.** It runs next to that one, under the same
  account. A listener that keeps held messages or downloads on disk can otherwise deliver and delete messages meant for
  the agent. Point it at its own state folder and turn off any holding or batching. The `ZULIP_CHANNEL_*` and
  `WAKE_GOVERNOR*` names in the example are the ones the zulip-mcp listener uses.
- The agent's bot address must match `FLEETCTL_BUS_ADDRESS_PATTERN`. A row with `inbox_cmd` has no file name to fall
  back on, so otherwise the agent's own messages can count as waiting.
- Run the command by hand once, as the broker's account, before turning it on. The broker discards its error output, so
  a refused sudo only shows as repeated "exited" and restart lines in the log.
- A command that fails or exits is started again with the same growing delay as any other listener. Until it runs, the
  agent's waiting messages are unknown, so nobody is paged.

#### Restarting a stalled session

With `FLEETCTL_SUPERVISE_STALL_RESTART=1` the loop reads the pane and the inbox once more, right before acting. If
the session is still stalled, it ends it (`kill-session` on the row's own server, through its `tmux_cmd` if it has
one) and starts it again the way it starts a missing session, with the same launch command, launcher and
[backoff](#backoff). The page then says what happened:

```
STALLED: helper (61 min), restarted
```

- There is one attempt per episode, and it is always reported. A report that fails to send is retried until it gets
  through.
- The restarted session does not get the old message again unless your bridge replays it.
- A booting agent is busy too, so activity alone does not end the episode after a restart. It ends when the agent
  reacts to a DM that arrived after the new session had settled. If a later DM is left waiting instead, one more
  page goes out (`STALLED again after a restart: ...`) and the session is not restarted again.
- A session without `run_as` is not ended when it may be the only one on its server. That server could exit with
  it, and the broker must not start one. The page says so. Keep a placeholder session on that server to allow the
  restart. A `run_as` launcher starts its account's own server, so those rows have no such limit.
- A row still waiting out its backoff is paged, and restarted when the backoff is over if it is still stalled.
- A session that [auto mode stopped](#agents-stopped-by-auto-mode) is paged, never restarted, while the banner stands.

### Agents stopped by auto mode

Claude Code sometimes ends a turn with a banner that starts with "Auto mode is unavailable". The agent then sits idle
until someone writes to it. The loop can send it one fixed message that asks it to carry on. It is off by default. This
example sends it after five minutes:

```sh
FLEETCTL_SUPERVISE=1
FLEETCTL_SUPERVISE_AUTOMODE_S=300
FLEETCTL_BUS=zulip
FLEETCTL_BUS_DOMAIN=chat.example.com
FLEETCTL_BUS_BOT_ENV=/etc/eph-broker/bots/.control-bot-env
```

The message comes from the bot in `FLEETCTL_BUS_BOT_ENV`, so that bot must be allowed to wake your agents. The agent's
address must match `FLEETCTL_BUS_ADDRESS_PATTERN`.

- An agent counts as stopped when its pane reads `idle` and the banner starts one of the last 15 lines above the
  prompt.
- The message is repeated at most every 30 minutes per agent, even when the agent worked in between and stopped again.
- A message that fails to send is tried again after 60 seconds. The wait doubles up to 30 minutes. After a failure the
  other agents wait for the next sweep, so a hanging bus cannot hold a sweep up for long.
- A `busy` pane, or any other screen without the banner, ends the stop. A pane that reads `unknown` or cannot be read
  neither ends it nor counts toward the wait.
- The session is never restarted for this and nothing is typed into its pane. The message, the log and the status
  file never hold pane text.
- With the [stalled-session check](#stalled-sessions) on, a wake message the agent ignores counts as a waiting DM, so
  that check pages about it.
- The times are kept in memory, so a broker restart starts the wait again.

### Agents that start but do not come up

A session exists as soon as it is created, even when the agent inside stops at a login screen or never starts. Set
`FLEETCTL_SUPERVISE_READY_S=300` and the loop checks every agent it starts. The agent's `state` is `starting` until it
is ready. If it clearly is not ready after 300 seconds, one page goes out for that start. The session is not ended.

| Harness | Ready when |
|---|---|
| Claude Code | `claude` is the pane's foreground program and the pane reads `idle`, `busy`, `dialog` or `unsent` |
| Codex | the command socket answers the queue request and `updated` in `status.json` is later than the start |
| Hermes | the health URL answers with status `ok` |
| any other, or Codex without `codex_state_dir` | the session exists |

- A check that gets no clear answer, such as a timeout or a screen it cannot read, leaves the agent `starting` and never
  pages.
- Once an agent has been ready, it is not checked again until the next start. Agents that were already running when the
  broker started are not checked.
- A session that is gone reads `backoff` and is started again as usual. A Hermes gateway or Codex driver that is not
  answering yet reads `starting` during its backoff.
- If `launch_cmd` is a script that stays in the foreground, the foreground program is the shell and Claude Code never
  counts as ready. End the script with `exec claude`.

### Dead panes

With tmux's `remain-on-exit` on, a session stays after its program has exited, and the loop takes it for alive. Set
`FLEETCTL_SUPERVISE_REAP_DEAD=1` and the loop ends such a session and starts it again with the usual [backoff](#backoff).

- Every pane in every window of the session must be dead.
- The session must carry the `@fleetctl_spawn_id` tag that fleetctl sets on each session it creates. Without it the
  session is paged once and left alone. That includes sessions a `run_as` launcher creates.
- Both are checked again in the same tmux command that ends the session.
- For a row without `run_as`, the last session on its server is paged and left alone, because the server could exit
  with it.
- A dead session that was left alone has `"pane_dead": true` in the [status file](#status-file).

Both checks look at the agents on the threads that read the panes, so a slow answer does not hold up the sweep.

### Restarts on request

An agent can ask for a fresh process, for example after its tools have changed. It sends the control-plane bot a DM that
is exactly `respawn-request`. This is off by default and needs the supervise loop and the clear driver:

```sh
FLEETCTL_SUPERVISE=1
FLEETCTL_CLEAR=1
FLEETCTL_RESPAWN=1
```

The agent is first told that work it has not saved will be lost. If that DM can't be sent, nothing happens. The next
sweep then restarts it, even in the middle of a turn. At most one agent is restarted per sweep. An agent can only
restart itself.

How it is restarted depends on its row:

| Row | Without `restart_cmd` | With `restart_cmd` |
|---|---|---|
| Claude Code, or Codex without `run_as` | Its session is ended and started again with `launch_cmd` | The command runs |
| Claude Code or Codex with `run_as` and `tmux_cmd` | The same, through its `tmux_cmd` and its launcher | The command runs through sudo |
| Codex with `run_as`, no `tmux_cmd` | Refused | The command runs through sudo |
| Hermes | Refused | The command runs, through sudo with `run_as` |

```json
{"name": "concierge", "harness": "hermes", "run_as": "agent-concierge",
 "restart_cmd": "/usr/local/libexec/restart-gateway concierge"}
```

(Shortened; the row needs its [other Hermes fields](#hermes) too.) `restart_cmd` follows the rules of a
[launcher](#codex-under-a-separate-account): argv without a shell, 60 seconds, from `/` with `run_as` and an exact sudoers
line. It must return only after the old process has ended, or the old one can pass for the new one. After it has run,
`launch_cmd` is held back for `FLEETCTL_RESTART_WAIT_S`, so that a slow start does not get a second copy. A
[stalled session](#restarting-a-stalled-session) with a `restart_cmd` is restarted with it too.

A request is refused, and the agent gets a DM with the reason, when:

- the agent is stood down, is not on this host, or its state is not clear,
- a clear or compact for it is running (and none starts while it is restarted),
- its session may be the only one on a server that the broker must not start, or its row leads to the broker's own server,
- it is still in [backoff](#backoff),
- it was restarted on request in the last 30 minutes, or this box had three such restarts in the last hour.

The times of the last restarts are in `restarts.json` in `FLEETCTL_STATE_DIR`, so restarting fleetctl does not reset the
limits. If that file can't be read or saved, every request is refused. When it is damaged, look at it and delete it.
Restarts of missing or stalled sessions do not count.

An agent that is not up again in time is paged once, and so is a restart that failed:

```
RESTART: helper (respawn-request), not up again after 5 min
```

When its session could not be ended or its `restart_cmd` failed, the agent gets a DM too. A restart on request starts
the [backoff](#backoff) count again.

Other parts of fleetctl restart an agent with `Supervisor.request_restart(name, reason)`, with the same checks and limits.

| Variable | Default | Meaning |
|---|---|---|
| `FLEETCTL_RESPAWN` | unset (off) | `1`, `true`, `yes` or `on` turns the word `respawn-request` on. |
| `FLEETCTL_RESTART_INTERVAL_S` | `1800` | Seconds between two restarts of the same agent. `0` is no limit. |
| `FLEETCTL_RESTART_MAX_PER_HOUR` | `3` | Most restarts on this box in one hour. At least 1. |
| `FLEETCTL_RESTART_WAIT_S` | `300` | Seconds until an agent that is not up again is paged. |

### Restarts on a mode change

An agent keeps the model it was started with. When the [fleet mode](#the-fleet-mode) changes and the
[model table](#the-model-table) names another model for the agent in the new mode, the supervise loop can restart it, so
that its launcher picks the new one. This is off by default. It needs the mode file, a model table and a key in the row:

```sh
FLEETCTL_SUPERVISE=1
FLEETCTL_MODE_PATH=/var/lib/eph-broker/fleet-mode.md
FLEETCTL_MODELS_PATH=/etc/eph-broker/fleet-models.json
FLEETCTL_RESPAWN_ON_MODE=1
```

```json
{"name": "helper", "host": "box-a", "cwd": "/srv/agents/helper", "launch_cmd": "run-agent helper",
 "respawn_on_mode": true}
```

fleetctl does not pass the model on: `launch_cmd` must choose it from the same mode and table.

- The first time an agent is seen, only its mode is remembered.
- With the same model in both modes nothing is restarted. Another `effort` alone does not count.
- With another model, the agent is restarted as soon as its [driver](#harness-drivers) says twice in a row that it is
  idle. A busy agent, one on a dialog, one with unsent text and one that can't be read are left alone. After 30 minutes
  of waiting one page goes out, and it keeps waiting. Idle means its prompt or queue: a background job that it left
  running does not hold the restart back.
- Each mode change restarts an agent at most once. If that restart fails, it is paged and not tried again until the mode
  changes again. An agent that was started again for another reason meanwhile is not restarted.
- When the table has no answer, the agent stands down in the new mode, or the mode can't be read, nothing happens and the
  next sweep looks again.

The checks and limits of [restarts on request](#restarts-on-request) apply. A refused restart is tried again every five
minutes. With the default of three restarts per hour a large fleet takes hours to change over, so raise
`FLEETCTL_RESTART_MAX_PER_HOUR` if that is too slow.

What is remembered is in `mode-restarts.json` in `FLEETCTL_STATE_DIR`, so a restart of fleetctl changes nothing. If that
file can't be read, no agent is restarted for a mode change; when it is damaged, look at it and delete it.

| Variable | Default | Meaning |
|---|---|---|
| `FLEETCTL_RESPAWN_ON_MODE` | unset (off) | `1`, `true`, `yes` or `on` turns this on for rows with `respawn_on_mode`. |
| `FLEETCTL_RESPAWN_ON_MODE_DRY_RUN` | unset (off) | The same values: only log each decision. No restart, no page, and nothing is saved. |

### Fact sheets

A restart wipes most of what could explain why an agent got stuck. Set `FLEETCTL_REPORT_DIR` to a folder, as an absolute
path, and every page of the loop about one agent (a failed start, a crash loop, a dialog, a stall, dead panes, an agent
that did not come up, a restart on request that failed) saves a JSON file there and ends with its name:

```
PROMPT stuck: helper (3 min); facts: fleetctl-report-20260102T030405Z-helper-dialog-1a2b3c4d.json
```

| Field | Meaning |
|---|---|
| `agent`, `reason` | The agent's name and one of a few fixed reasons. |
| `noticed_at`, `read_at` | When the loop noticed, and when `pane` and `processes` had been read (epoch seconds; `null`: not in time). |
| `state`, `pane_state`, `attempts`, `last_spawn_at`, `next_retry_at` | As in the [status file](#status-file). |
| `context_tokens` | The [context watcher](#the-context-watcher)'s last reading, or `null`. |
| `pane` | `dead`, `pid`, `program`, `width`, `height` and `path` (its folder), or `null` when there is no pane to read. |
| `processes` | The pane's process and all below it, parents first, at most 300: `pid`, `parent`, `state` (the letter `ps` shows), `age_s` and `program`. |

- Command arguments, environments, pane text, message text and error texts are never in it.
- There is one file per episode. A stall, its restart and a second stall right after it are one episode. A reload of
  `serve` pages again for what still stands, and that gets a new file.
- Only the account fleetctl runs as can read the files. It creates the folder if needed.
- Neither the page nor a restart waits for the file. A stalled agent's facts are asked for before it is restarted, but a
  slow answer can come from after the restart: compare `read_at` and `age_s`. After 10 seconds the file is written
  without what is missing. When it can't be saved, for example on a full disk, the log says why, and the page names a file
  that does not exist.
- At most 100 files are kept, for at most 14 days. The clean-up only deletes files whose name has the form above, so other
  files in the folder are safe.

### Status file

Set `FLEETCTL_SUPERVISE_STATUS_PATH` and every sweep replaces that file (atomically) with JSON like:

```json
{"updated_at": 1765000000.0, "host": "box-a", "server": "up", "registry_error": "",
 "sessions": {"helper": {"state": "alive", "attempts": 0, "next_retry_at": null, "last_spawn_at": null,
                         "last_error": ""}}}
```

`server` is `up`, `down`, `unknown`, or `not_used` (only separate-account and Hermes rows). With rows on their own tmux
servers it sums them up (`up` only when every server is up, `down` when any is down) and a `servers` map gives
each server's state, keyed `default` for the configured one and by socket path for the rest. A session's `state` is one of
`alive`, `spawned`, `starting` ([not up yet](#agents-that-start-but-do-not-come-up)), `backoff`, `spawn_failed`, `stood_down`, `error`, `unknown` (liveness cannot be
determined, no restart), `unchecked` (the runtime server was not up, so an ordinary row was not looked at), `down` (a missing
[`watch_only`](#sessions-that-fleetctl-does-not-start) session), or `ended` (a
[temporary agent](#temporary-agents) whose session is gone; the next sweep leaves it out).

An `alive` session also has `pane_state` when its row's harness matches `FLEETCTL_PANE_CLASSIFIER` (Claude Code
by default): the [pane classifier](#pane-classifier-and-gates)'s reading of its pane (`idle`, `busy`, `dialog`,
`unsent` or `unknown`), from one capture per sweep. Separate-account Claude Code rows have it too, read on their
own server. It is left out for Codex rows and a pane that cannot be read in time. The sweep reads panes only when
a status file is set, or the [stuck-dialog page](#stuck-dialogs), the [stalled-session check](#stalled-sessions) or
the [auto-mode wake message](#agents-stopped-by-auto-mode) is on. The dashboard shows `dialog`
and `unsent` as **Needs you at the pane** ([configuration.md](configuration.md#the-dashboard)).

With `FLEETCTL_SUPERVISE_AUTOMODE_S` set, a session stopped by auto mode also has `automode_stop_since`, the time
(epoch seconds) the stop was first seen. The Fleet view shows it as "auto-mode stopped Nm ago".

With `SUPERVISOR_STATUS_PATH` set to this file, the dashboard's Fleet view shows for each `state`:

| `state` | Fleet view |
|---|---|
| `alive` | Working or Idle from `pane_state` `busy` or `idle`, or **Needs you at the pane** |
| `backoff`, `spawned`, `starting` | "resurrecting, attempt N", once there has been an attempt |
| `spawn_failed`, `error` | "supervisor can't start the session" |
| `down` | "down, not started by fleetctl" |
| `unknown` | "health probe unanswered" |
| `stood_down`, `unchecked`, `ended` | no flag |

A `server` that is `down` shows as "tmux server down". A file whose `updated_at` is older than 180 seconds gives no
flags, only its age. `last_error` is never shown, because it can quote a launcher's output: read it in this file.

### Supervise settings

| Variable | Default | Meaning |
|---|---|---|
| `FLEETCTL_SUPERVISE` | unset (off) | `1`, `true`, `yes` or `on` starts the loop. |
| `FLEETCTL_SUPERVISE_PERIOD_S` | `30` | Seconds between sweeps. At least 1. |
| `FLEETCTL_SUPERVISE_BACKOFF_S` | `30` | Wait after a row's first attempt; doubles with each further attempt. |
| `FLEETCTL_SUPERVISE_BACKOFF_MAX_S` | `900` | The longest wait, and how long a session must stay up to count as stable. |
| `FLEETCTL_SUPERVISE_ESCALATE_AFTER` | `3` | Attempts without becoming stable before a crash loop is escalated. |
| `FLEETCTL_SUPERVISE_ESCALATE_TO` | unset (log only) | Name to DM escalations to over the bus. Without a bus, escalations stay in the log. |
| `FLEETCTL_SUPERVISE_DIALOG_PAGE_S` | `180` | Seconds a session's pane must read `dialog` before one page goes out ([Stuck dialogs](#stuck-dialogs)). `0` turns it off. |
| `FLEETCTL_SUPERVISE_STALL_S` | `0` (off) | Seconds a DM may wait for an idle agent that does nothing before it is paged ([Stalled sessions](#stalled-sessions)). Must be longer than any time a message bridge holds messages. Needs a bus and `bot_env` or `inbox_cmd` in the row. |
| `FLEETCTL_SUPERVISE_STALL_RESTART` | unset (off) | `1`, `true`, `yes` or `on` also restarts a stalled session, once per episode. No effect while `FLEETCTL_SUPERVISE_STALL_S` is `0`. |
| `FLEETCTL_SUPERVISE_AUTOMODE_S` | `0` (off) | Seconds an agent may sit idle under Claude Code's auto-mode banner before it is sent a wake message ([Agents stopped by auto mode](#agents-stopped-by-auto-mode)). `300` is a good value. Needs a bus. |
| `FLEETCTL_SUPERVISE_READY_S` | `0` (off) | Seconds a started agent may take to come up before one page goes out ([Agents that start but do not come up](#agents-that-start-but-do-not-come-up)). |
| `FLEETCTL_SUPERVISE_REAP_DEAD` | unset (off) | `1`, `true`, `yes` or `on` ends and restarts a session of ours in which every pane is dead ([Dead panes](#dead-panes)). |
| `FLEETCTL_REPORT_DIR` | unset (off) | Folder (absolute path) for a file with facts about each agent that is paged about ([Fact sheets](#fact-sheets)). |
| `FLEETCTL_SUPERVISE_STATUS_PATH` | unset (no file) | JSON status file, replaced every sweep. |
| `FLEETCTL_WATCHDOG` | unset (off) | `1`, `true`, `yes` or `on` sends systemd `READY=1` after the first sweep and `WATCHDOG=1` after every sweep, from the sweep thread only ([Watchdog](#watchdog-systemd)). Needs a `Type=notify` unit and, in the broker, `FLEETCTL_SUPERVISE`; `serve` without the loop [reports by itself](#the-packaged-unit). |

A value that is not a number in range is logged and the default is used.

### Watchdog (systemd)

A broker that supervises agent sessions is itself something to supervise. `fleetctl/watchdog.py` lets a
systemd unit do that. Turn it on with `FLEETCTL_WATCHDOG=1` next to `FLEETCTL_SUPERVISE=1`. Then the supervise
thread, and only that thread, talks to systemd over `NOTIFY_SOCKET` (sd_notify(3), plain socket code, no
libsystemd):

- `READY=1` once, after the first sweep has finished, so `Type=notify` counts the broker as started only when the
  control plane has swept once.
- `WATCHDOG=1` after every sweep. A sweep that hangs (a stuck runtime call, a deadlock) never returns, so the
  pings stop and systemd kills and restarts the broker after `WatchdogSec`. Nothing else pings, so an HTTP
  thread that still answers cannot hide a control plane that has stopped. A sweep that raises an error is
  logged and still pings: the thread is alive and the next sweep runs.

With `FLEETCTL_WATCHDOG` on but no `NOTIFY_SOCKET` (the broker was not started by a `Type=notify` unit), the
broker logs a warning and sends nothing. With no `WATCHDOG_USEC` (no `WatchdogSec`), it sends readiness only. A
`FLEETCTL_SUPERVISE_PERIOD_S` above half of `WatchdogSec` is logged as an error at startup, since the watchdog
would then restart a healthy broker between sweeps. Pick `WatchdogSec` well above the period plus the longest
sweep: each row can take a few runtime calls of up to `FLEETCTL_TMUX_TIMEOUT_S` each.

**The control plane never runs inside a tmux server it supervises.** A broker started from an agent's pane dies
with that server and is restarted by nobody, and its own agents can kill it. So the supervise loop refuses to
start (and logs an error) when the broker's `$TMUX` points at the same server as `FLEETCTL_TMUX_SOCKET`. With
`FLEETCTL_TMUX_SOCKET` unset, the runtime talks to the server a bare `tmux` would, which inside a pane is the
`$TMUX` server, so a broker started from any pane is refused. A row's own server (`tmux_socket`) gets the same
check on every sweep: when the broker's `$TMUX` points at it, that server's rows are reported as `error`, nothing
is checked or spawned on it, its entry in the status file's `servers` map is `hosts_broker`, and it is
escalated under `server:<socket path>`. The other servers' rows are swept as usual. Run the
broker from its own unit, and start the agents' tmux server from a separate unit or login session.

An example unit, for a broker installed under `/opt/eph-broker` with its state on a separate mount. Adjust the
paths, user and page command for your site:

```ini
# /etc/systemd/system/eph-broker.service (example)
[Unit]
Description=eph-broker with the fleetctl control plane
After=network-online.target
Wants=network-online.target
# Do not start until the state and registry mount is there.
RequiresMountsFor=/var/lib/eph-broker
# Page someone when the unit fails for good (see the note below).
OnFailure=fleetctl-page@%n.service
# Five restarts in ten minutes counts as failed and fires OnFailure.
StartLimitIntervalSec=600
StartLimitBurst=5

[Service]
Type=notify
# Only the broker's own pid may notify, not the workers it starts (they inherit NOTIFY_SOCKET).
NotifyAccess=main
User=eph-broker
ExecStart=/usr/bin/python3 /opt/eph-broker/app.py
Environment=BROKER_CONFIG_DIR=/etc/eph-broker
Environment=FLEETCTL_SUPERVISE=1 FLEETCTL_WATCHDOG=1 FLEETCTL_SUPERVISE_PERIOD_S=30
# Several times the sweep period: two missed sweeps in a row and then some.
WatchdogSec=120
# READY=1 comes after the first sweep.
TimeoutStartSec=120
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

```ini
# /etc/systemd/system/fleetctl-page@.service (example page hook)
[Unit]
Description=Page the operator: %i failed

[Service]
Type=oneshot
# Any command that reaches a person: a chat webhook, a mail, a pager CLI.
ExecStart=/usr/local/bin/page-operator "%i failed on %H, see journalctl -u %i"
```

For the broker, `Type=notify` needs both `FLEETCTL_SUPERVISE=1` and `FLEETCTL_WATCHDOG=1`. Without them `READY=1` never
comes and systemd gives up on the start after `TimeoutStartSec`. The same happens with `FLEETCTL_ROLE=separate` and when
another process holds the [control plane's lock](#its-own-process), because the broker then runs no supervise loop.
A broker without the control plane keeps the packaged `Type=simple` unit. `OnFailure=` runs when the unit ends up in the
failed state, which with `Restart=always` means the start limit was hit after repeated watchdog kills or crashes; check
your systemd version's `systemd.unit(5)` for whether it also fires on each automatic restart. A unit that hosts the
agents' tmux server is a separate unit; the broker's unit must not start it.

## Pane classifier and gates

`fleetctl/panes.py` decides whether an agent's pane is safe to type into, and types only fixed text. The clear
driver ([below](#the-clear-driver)) is what uses it.

### States

A `PaneClassifier` reads captured pane text and answers one of:

| State | Meaning |
|---|---|
| `idle` | An empty prompt and nothing running. |
| `busy` | The agent is working (Claude Code: a spinner line above the prompt, with or without a task list under it, or `esc to interrupt` in the footer below it), or the footer shows a background task (`1 shell`). Text queued in the prompt while busy is still `busy`. |
| `dialog` | A menu or permission prompt is up, so there is no prompt to type into. |
| `unsent` | An idle prompt with text in it that was never sent. |
| `unknown` | Anything else: an empty pane, a shell, a screen the classifier does not recognize. |

`ClaudeCodeClassifier` handles both prompt styles Claude Code draws: the boxed prompt and the newer prompt
between two horizontal rules. It only treats a screen as a dialog when no prompt is showing, since Claude Code
hides the prompt while a dialog is up. So a numbered list in the transcript, or `1. Yes` typed into the prompt,
is never read as a menu. `esc to interrupt` counts only in the footer or on a spinner line, so the same words in
the transcript or typed into the prompt do not look busy. The dim `Try "..."` hint in a fresh session's prompt
counts as empty.

The task list between the spinner and the prompt may be any length. If it runs off the top of the screen, the spinner
may be out of sight, so the pane is `unknown` unless the footer says it is busy.

A background task in the footer (a shell, monitor or agent still running, or the `↓ to manage` hint) makes the
pane `busy` for every clear, one the agent asked for included, because clearing could lose track of that work. An
agent that wants to be cleared stops its background tasks first.

The prompt text keeps its leading and inner spaces, non-breaking spaces and line breaks: a prompt holding blank
lines is `unsent`, not `idle`. Only the UI's own padding is removed: the marker and its separator (a normal or a
non-breaking space), the continuation indent, the box border, and plain spaces at the end of a line. Claude Code
draws such spaces after an empty prompt, so a prompt holding only plain spaces is `idle`, and typed trailing spaces
are not seen. That is harmless: `/clear` runs the same with spaces after it, and spaces typed before it show up as
leading spaces when `deliver` checks what it typed. Readings of the boxed prompt are marked inexact, and `deliver`
refuses on it.

When a turn ends, Claude Code may draw a dim suggestion for the next prompt in the empty box. The classifier reads
the pane with its attributes (`capture_styled`): prompt text that is dim from end to end counts as empty, and text
with any character that is not dim is `unsent`. Only the text after the marker is judged, since the marker itself is
dim while the agent works. Style codes, OSC 8 links and SO/SI shifts are stripped before anything else is matched.
Any other or broken escape sequence makes the screen `unknown`.

Text typed into the prompt can never pose as the prompt itself. The rules, box borders and the prompt marker only
count at the start of a line, where Claude Code never puts typed text (it indents every line after the first). A
prompt holding text that looks like a rule or a box corner is marked inexact, and a screen that shows a second
rule-and-marker pair above the prompt is `unknown`. Either way `deliver` refuses and pages instead of guessing.

It assumes Claude Code's default prompt keys. A vim-mode prompt is not supported. The clear keys (`C-e C-k DC
C-u BSpace`) empty a multiline prompt wherever the cursor is.

### The gate

`PaneGate(runtime, classifier, page=...)` drives one session through the session runtime:

- `observe(name)` refuses (`unknown`) when the session is missing, its pane is dead, or its foreground process is
  not the harness (for Claude Code: `claude`, `node`, or a bare version number such as `2.1.30`), and otherwise
  classifies the screen.
- `wait_idle(name)` polls until two reads in a row agree on `idle` or `unsent`, returns early on a dialog seen
  twice, and answers `timeout` after `FLEETCTL_IDLE_WAIT_S` unless two reads agreed. A single idle read at the
  deadline is a timeout, and `deliver` refuses and pages on it. Unsent text that changed between two reads means
  someone is typing, so those reads do not agree and the wait goes on.
- `force_clear(name)` takes the pane out of copy mode and sends the classifier's fixed clear keys until the prompt
  reads empty. If a pass changes nothing, it refuses.
- `deliver(name, text)` is the whole sequence: refuse unless `text` is one of the fixed commands (`/clear` by
  default), leave copy mode, wait for idle, clear unsent text, type the text, check the prompt holds exactly that
  text with no part of it dim (`/cl` completed by a dim `ear` is not `/clear`), then press Enter. If the prompt holds
  anything else it is cleared and nothing is submitted.

Every refusal calls `page(name, reason)` once and returns a `GateResult(ok=False, state, reason)`. The default
`page` only logs; the caller wires it to the bus or a pager. Reasons never include pane text or the refused input.

Unsent text that nobody is typing and copy mode never block an action: they are cleared. A dialog, a busy pane that never goes idle, or
anything unknown always refuses. Nothing read from a pane, a message or the registry is ever typed.

Build one from settings with `fleetctl.panes.pane_gate_from_env(runtime, page=...)`.

### Adding a harness

Subclass `PaneClassifier`: set `harness`, `clear_keys` (keys that are harmless on an empty prompt) and
`process_re`, implement `classify(text)`, and register it in `CLASSIFIERS` in `fleetctl/panes.py`. Add fixture
panes under `tests/fixtures/panes/<harness>/` and their expected states to the test table. Override `stopped(text)` if
the harness can end a turn early and leave the agent idle until someone writes to it.

A runtime with a scrollback mode overrides `SessionRuntime.exit_copy_mode`; the tmux runtime cancels copy mode
when `#{pane_in_mode}` is set.

Codex does not infer idle from a captured pane. `ClearDriver.observe(name)` routes Codex rows to the command
socket's `queue` operation. A missing socket, peer-uid mismatch, failed connection, or reply without `busy` is
`unknown`, never idle. A busy driver or queued work is `busy`. The context watcher uses this same per-row
observer, not the global Claude Code classifier. Observers, clears and context sources come from the
[harness drivers](#harness-drivers).

## The clear driver

`fleetctl/clear.py` lets an agent ask for its own context to be cleared. The agent sends the control-plane bot a
DM over the bus ([The bus](#the-bus)) whose whole text is `clear-request`, at a point where it is safe to lose its
context. Turn it on with `FLEETCTL_CLEAR=1`. It needs a bus (`FLEETCTL_BUS` and its settings), `BROKER_HOST` and
`FLEETCTL_REGISTRY_PATH`; without a bus it stays off and logs an error.

For each request, in order:

1. The requester is the registry name the bus took from the authenticated sender address. The text must be
   exactly `clear-request` (case and surrounding spaces are ignored). Any other text is logged and ignored, not
   paged, so a chatty DM never turns into a clear. One with the word in it [gets an answer](#request-words).
2. The requester must be one of this host's registry rows and not stood down.
3. No clear for that agent may already be running, and its last `/clear` must be more than
   `FLEETCTL_CLEAR_COOLDOWN_S` ago.
4. `/clear` goes in through the pane gate's `deliver`: copy mode left, an idle wait, unsent text cleared, the typed
   command checked, Enter pressed ([The gate](#the-gate)).
5. The clear is confirmed: within `FLEETCTL_CLEAR_CONFIRM_S` the pane must show an empty, idle prompt on two reads
   in a row. A dialog seen twice ends the wait early. The cooldown starts as soon as `/clear` was submitted, so a
   clear that went in but could not be confirmed still cools down.
6. With `FLEETCTL_CLEAR_MARKER_TO` set, the compacting marker (`FLEETCTL_CLEAR_MARKER_TEXT`) is DMed to that name.
   A marker that fails to send is logged and the clear carries on.
7. The boot nudge (`FLEETCTL_CLEAR_NUDGE`, one fixed line) goes in through `deliver` too, and is then checked as
   submitted: within `FLEETCTL_CLEAR_SUBMIT_S` the prompt must be empty, idle or busy. A busy pane that still shows
   the nudge in its prompt has only queued it and does not count. If the prompt still holds exactly the nudge, Enter is pressed once more and checked again. Enter is
   never pressed on anything else, a dialog included.

A clear or compact that worked logs one line with the agent's name and the outcome, for every harness, such as
`fleetctl clear: NAME: cleared and nudged`.

Every refusal along the way pages once: a sender that is not this host's, a stood-down row, a clear already
running, the cooldown, any gate refusal (busy, dialog, wrong process, dead pane, a garbled echo), a clear that is
not confirmed, and a nudge that is not submitted. Pages go to `FLEETCTL_CLEAR_PAGE_TO` over the bus, or to the
broker log when that is unset. They name the agent and the reason and never carry pane text.

The agent that sent the `clear-request` also gets a DM with the reason, for both harnesses. A DM that fails to send
is logged. A force-clear from the context watcher has no requester, so it only pages. Its
[retries](#retries-and-agents-that-never-sit-still) page less often.

Only two strings are ever typed: `/clear` and the configured nudge ([leased agents](#leased-agents) have their own), plus `/compact` and its fixed resume line while
[compacting](#compacting-instead-of-clearing) is on. Nothing from a message, a pane or the registry is. Each request runs
on its own thread, so a slow pane does not hold up the bus listener.

A different page sink is a subclass of `fleetctl.supervise.Escalation`; a different marker is any callable that
takes the agent name, passed as `marker=` to `ClearDriver`.

### Request words

An agent asks the control plane for something by sending the control-plane bot a DM that is exactly one of these words:

| Word | Available when | What the agent gets |
|---|---|---|
| `clear-request` | `FLEETCTL_CLEAR` is on | Its context cleared, as described above. |
| `compact-request` | `FLEETCTL_COMPACT` and `FLEETCTL_CLEAR` are on | Its context replaced by a summary of it. See [Compacting instead of clearing](#compacting-instead-of-clearing). |
| `context-check` | `FLEETCTL_CLEAR` is on and the [context watcher](#the-context-watcher) runs | A DM with its context size in tokens, its floor and its ceiling, or one saying that the size can't be read. At most one answer per agent every 30 seconds; a request before that is logged and ignored. |
| `respawn-request` | `FLEETCTL_RESPAWN`, `FLEETCTL_CLEAR` and `FLEETCTL_SUPERVISE` are on | A fresh process, after a DM that warns about unsaved work. See [Restarts on request](#restarts-on-request). |
| `TASKS_COMPLETE RUN_ID`, `TASKS_DEFERRED RUN_ID` | `FLEETCTL_HEARTBEAT` and `FLEETCTL_CLEAR` are on | Its [heartbeat](#sending-heartbeats) answered. Text after the id is ignored. |

Case and surrounding spaces do not matter. Any other text is logged, without the text itself, and ignored. An agent can
only ask about itself: the name comes from the bus, never from the message.

A DM that is ignored but has one of the words in it, such as `clear-request please` or the word in backticks, does
nothing either, but its sender is told so: `Nothing done: your message has more than the request word. Send only:
clear-request`. For a word with an argument the answer shows the form. Only agents of this host get such an answer, each
at most one every 10 minutes, and the control-plane bot never answers itself.

The table is a `VerbRouter` (`fleetctl/verbs.py`), which the clear driver owns as `verbs`. To add a word, call
`register(word, handler)` on it. The handler is called with the agent's registry name and never gets the message text.
For a word with one argument, pass `pattern=`: the handler also gets the argument, and only when all of it matches. A
pattern with a group passes on only what the group matched, and `{sender}` in a pattern stands for the agent's own name.
`loose=True` also accepts the word in backticks or quotes and a colon or line break after it, as the heartbeat answers do.
`min_interval_s=` limits how often each agent can use the word. `usage=` is the form shown to an agent whose DM was not
understood (default: the word, followed by `ARGUMENT` when it takes one). A handler that raises is logged.

### Codex clear requests

For `harness: "codex"`, the same sender, host, stood-down, single-request and cooldown guards apply, but no pane
keys are sent. The driver polls `{"op":"queue"}` until idle, waiting up to `FLEETCTL_IDLE_WAIT_S` for a busy
turn or queue to finish (each peek has 5-second connect/read timeouts). A peek whose reply times out is repeated
until the same deadline. A busy timeout, no reply in time or unknown state refuses and pages once. This lets an
agent send `clear-request` as its last action before ending its turn. Once idle, it sends exactly:

```json
{"op":"say","text":"/new","when":"idle","boot":"<configured boot nudge>"}
```

The socket uses AF_UNIX stream JSON lines, one request per connection, with peer credentials checked before
sending. Connects time out after 5 seconds; `/new` replies after 60 seconds. `codex_socket` wins over
`codex_state_dir/codex-driver.sock`; empty or null socket fields also use that default. Either path follows its
`.path` pointer when present. No socket means no clear.
The server itself refuses turns, plugin dispatches, drafts, dialogs and copy mode, including races after the idle
peek. Unlike Claude Code's pane gate, Codex never force-clears a draft.

A `boot` reply confirms the reset and queued boot even if a later error or timeout occurs. No separate nudge is
sent in that case. Without `boot`, an error or non-finished/non-held verdict fails unless a previously readable
status thread id changed. A confirmed reset without a boot acknowledgement sends one plain `say` containing the
nudge, stopping at `accepted`. `held` is handled as the protocol's queued-reset response. Accepted resets start
the cooldown even if subsequent confirmation fails. Every refusal pages once, without echoing server errors
that could contain composer text. The marker is posted after reset and boot confirmation.

Hermes rows follow the same guards with their own socket requests: see [Hermes](#hermes).

### Compacting instead of clearing

With `FLEETCTL_COMPACT=1` next to `FLEETCTL_CLEAR=1`, an agent can send `compact-request` to keep a summary of its work
instead of losing its whole context. Without the setting the word is ignored and the pane gate refuses `/compact`.

A compact has the same sender check, paging, refusal DM and marker as a clear. Only one of the two runs for an agent at a
time, and they share the cooldown: after either one was submitted, both are refused for `FLEETCTL_CLEAR_COOLDOWN_S`. A
[restart on request](#restarts-on-request) is refused while a compact runs too. For Codex and Hermes a compact counts as
running only until the command is accepted, so a restart asked for while the summary is being written is not refused.

| Harness | What is sent | Confirmed when |
|---|---|---|
| Claude Code | `/compact` through the pane gate, then a fixed resume line through the same gate | The pane goes busy within `FLEETCTL_CLEAR_CONFIRM_S` and is idle again, on two reads in a row, within `FLEETCTL_COMPACT_WAIT_S` of the command. The resume line is checked like the boot nudge. |
| Codex | `{"op":"say","text":"/compact","when":"idle"}` once the queue is idle | The driver answers `accepted`, `held` or `finished`. fleetctl then stops listening and does not see how the compact ends. |
| Hermes | `{"op":"say","text":"/compress","when":"idle","silent":true}` once the queue is idle | The same answers from the gateway. |

Codex and Hermes get no resume line. Claude Code's screen only shows that the agent worked and stopped, so a `/compact`
that ends in an error of its own also counts as confirmed.

A compact that is not confirmed is paged and nothing more is sent, not even when it finishes later. It never turns into
a clear. A Claude Code agent then sits idle until someone writes to it.

| Variable | Default | Meaning |
|---|---|---|
| `FLEETCTL_COMPACT` | unset (off) | `1`, `true`, `yes` or `on` turns the word `compact-request` on. |
| `FLEETCTL_COMPACT_WAIT_S` | `600` | Seconds a Claude Code compact may take before it counts as not confirmed (at least 1). The cooldown starts when `/compact` is sent, so raise `FLEETCTL_CLEAR_COOLDOWN_S` along with it. |

The other settings are the ones for a clear, below. With no `FLEETCTL_CLEAR_MARKER_TEXT` the marker for a compact reads
`{name} is compacting its context (compact-request)`.

### Clear settings (all harnesses)

| Variable | Default | Meaning |
|---|---|---|
| `FLEETCTL_CLEAR` | unset (off) | `1`, `true`, `yes` or `on` starts the clear driver. |
| `FLEETCTL_CLEAR_COOLDOWN_S` | `600` | Seconds after a submitted `/clear` before the same agent may be cleared again. |
| `FLEETCTL_CLEAR_CONFIRM_S` | `30` | Seconds to wait for the empty idle prompt after `/clear` (at least 1). |
| `FLEETCTL_CLEAR_SUBMIT_S` | `10` | Seconds to wait for the nudge to leave the prompt, before one more Enter and then a page (at least 1). |
| `FLEETCTL_CLEAR_NUDGE` | `Your context was cleared. Run your startup steps, then carry on with your work.` | The line typed after a clear. It must be one printable line, or the driver stays off. |
| `FLEETCTL_CLEAR_PAGE_TO` | unset (log only) | Name to DM every refusal to over the bus. It does not have to be one of this host's rows. |
| `FLEETCTL_CLEAR_MARKER_TO` | unset (no marker) | Name to DM the compacting marker to once a clear is confirmed. |
| `FLEETCTL_CLEAR_MARKER_TEXT` | `{name} is clearing its context (clear-request)` | The marker text; `{name}` becomes the agent's registry name. |

The pane gate's own settings (`FLEETCTL_PANE_CLASSIFIER`, `FLEETCTL_IDLE_WAIT_S`) apply too. A value that is not a
number in range is logged and the default is used. The classifier applies only to Claude Code rows;
`FLEETCTL_IDLE_WAIT_S` also bounds the Codex busy wait before the socket reset above.

A site whose agents DM a bot called `control` might set:

```sh
FLEETCTL_BUS=zulip
FLEETCTL_BUS_DOMAIN=chat.example.com
FLEETCTL_BUS_BOT_ENV=/etc/eph-broker/bots/.control-bot-env
FLEETCTL_CLEAR=1
FLEETCTL_CLEAR_PAGE_TO=operator
```

and tell each agent, in its own instructions: when you are at a clean stopping point and your context is large,
DM `control-bot@chat.example.com` the text `clear-request`.

## The context watcher

`fleetctl/context.py` watches how full each agent's context is and acts at two thresholds read from a floors file.
Turn it on with `FLEETCTL_CONTEXT=1`. It needs `BROKER_HOST` and `FLEETCTL_REGISTRY_PATH` (it only watches this
host's rows), a floors file, a bus for the nudge, and the clear driver (`FLEETCTL_CLEAR=1`) for the force-clear.
Without a bus it sends no nudges; without the clear driver it never force-clears. Each logs an error saying so.

Every `FLEETCTL_CONTEXT_PERIOD_S`, for each of this host's agents that is not stood down:

1. Its context size is read from a context source (below). No reading, or no floors row for the agent: it is left
   alone.
2. Below its floor: nothing happens, and its nudge and force-clear are re-armed.
3. Above its floor, with the pane idle (an empty prompt, [States](#states)) for at least `FLEETCTL_CONTEXT_IDLE_S`
   while the token count did not change, and a clean working tree in the row's `cwd`: one force-clear. It runs
   through the clear driver exactly as a `clear-request` would ([The clear driver](#the-clear-driver)), so the
   same gates, cooldown, boot nudge and pages apply. A busy pane, a dialog, unsent text or a token count that moved
   restarts the idle clock.
4. At or above its ceiling: one DM to the agent over the bus (`FLEETCTL_CONTEXT_NUDGE`) asking it to save its state
   and send `clear-request`. A DM that fails to send is tried again on the next sweep. When the force-clear fires in
   the same sweep, the nudge is skipped.

Each action happens at most once per climb above the floor. A force-clear the clear driver refuses is paged by the
driver and not retried until the agent's context has gone below its floor again. The settings
[below](#retries-and-agents-that-never-sit-still) can change both.

A clean tree means `git status` in the row's `cwd` lists nothing, untracked files included. A `cwd` that is not a
git work tree, or a check that fails or takes longer than 10 seconds in all, counts as not clean, so that agent is
nudged but never force-cleared. A row can have its tree checked
[as the agent's own account](#checking-a-tree-as-the-agents-own-account), or in another folder than `cwd`.

An agent that keeps old untracked files around would never have a clean tree. A clear does not touch files on disk,
so `FLEETCTL_CONTEXT_UNTRACKED_S` can let old ones pass: with it set above `0`, an untracked file blocks the
force-clear only if it changed within that many seconds. The newer of its modification and inode change times
counts, so a file just copied or unpacked with an old date still blocks. These always block, whatever the setting:

- a change to a tracked file, staged or not, unless the file is in `FLEETCTL_CONTEXT_IGNORE_FILES` (below)
- an untracked file that cannot be read
- an untracked git repo inside the tree. Git lists it as one directory and does not look inside. Add it to
  `.gitignore` or `.git/info/exclude` if it should not count. A linked worktree of the same repo is the exception
  (below).
- any unsaved work inside a submodule, untracked files included, whatever its `ignore` setting in `.gitmodules`
- any unsaved work inside a linked worktree that the repo does not ignore, untracked files included

A linked worktree (`git worktree add`) inside the tree is checked by its own `git status`, within the same 10
seconds. A clean one does not hold back the force-clear, and unsaved work in one is named with the worktree's folder in
front. The repo's own `git worktree list` must name the folder: a `.git` file that only points at the repo is not
enough, and a clone or a worktree of another repo still blocks. A worktree that cannot be read is a failed check. One
that the repo ignores is not looked at. This needs git 2.36 or newer; with an older git, a linked worktree that is not
ignored is a failed check.

Some agents rewrite a small status file all the time without committing it. Name such files in
`FLEETCTL_CONTEXT_IGNORE_FILES`, separated by commas and relative to the repo's top folder (not to `cwd`):
`NOW.md,notes/status.md`. New content in one of them, committed before or not, then does not count as unsaved work.
Deleting or renaming one still does. Names are matched exactly: no wildcards, and `NOW.md` does not cover
`notes/NOW.md`.

When an agent has been idle long enough but its tree holds back the force-clear, the log says why. It is one line per
agent when the reason first appears and one each time it changes, not one per sweep. The memory of it starts over when
the agent's context goes below its floor.

```
fleetctl context: helper is idle above its floor but not force-cleared: unsaved changes, first in STATE.md
fleetctl context: helper is idle above its floor but not force-cleared: git failed: fatal: not a git repository (or any of the parent directories): .git
fleetctl context: helper is idle above its floor but not force-cleared: the git check timed out after 10s
```

An agent that has been above its ceiling for more than 30 minutes while its pane is not idle is logged the same way.
The line names the state the pane reads as (`busy`, `dialog`, `unsent` or `unknown`), never pane text, and nobody is
paged. A sweep that cannot read the agent restarts the 30 minutes.

```
fleetctl context: helper has been above its ceiling for 31 min but not force-cleared: its pane reads busy
```

An agent that cannot be read for 30 minutes while its session is alive is logged once as a warning, and once more
when it reads again. The lines give its name and how long, never pane text, and nobody is paged. A session that is
not running restarts the 30 minutes. When the broker cannot tell whether it is running, the time keeps counting but
nothing is logged until it can. A Codex agent whose token count stays null after a reset counts as unreadable too.

#### Whose tree it is

The watcher may run as another account than the owner of the agent's folder. Git refuses such a folder by default, so
each check passes `safe.directory` for the repo's top folder on the command line. No git config file is changed. The
agent controls the repo's config, so the check also keeps that config from running a program: hooks, `core.fsmonitor`
and fetching of missing objects are off, and so are filter drivers the repo's config sets. A driver from the watcher
account's own global or system config, such as git-lfs, still works. A file that needs a repo-set driver can look
changed, which blocks the force-clear.

The filter drivers are read just before `git status` runs. A process of the agent that adds one between the two calls
could still have it run, so where agents are not trusted with the watcher's account, leave the force-clear off or
use `tree_cmd` (next).

#### Checking a tree as the agent's own account

When the broker's account may not read an agent's files, give the row a `tree_cmd`. The check then runs under the
agent's account, and the files stay private:

```json
{"name": "helper", "host": "box-a", "cwd": "/srv/agents/helper", "launch_cmd": "run-agent helper",
 "tree_cmd": "sudo -n -u agent-helper /usr/local/libexec/tree-check"}
```

An example wrapper:

```sh
#!/bin/sh
cd /opt/eph-broker && exec /usr/bin/python3 -m fleetctl.tree_check /srv/agents/helper-work "$@"
```

```sudoers
fleet-control ALL=(agent-helper) NOPASSWD: /usr/local/libexec/tree-check
```

- Install the wrapper owned by root and not writable by either account. The agent's account must be able to read the
  broker's code, but not its config: `fleetctl.tree_check` reads none.
- The wrapper names the folder, so it can be another one than the row's `cwd`: use the folder the agent saves its work
  in. A second folder in the arguments is refused.
- The broker splits `tree_cmd` into argv and runs it without a shell, from `/`, with no input. Sudo drops the
  environment, so it appends the settings as arguments: `--timeout-s=10.0`, `--untracked-s=` with
  `FLEETCTL_CONTEXT_UNTRACKED_S`, and one `--ignore=` for each name in `FLEETCTL_CONTEXT_IGNORE_FILES`. The wrapper must
  pass them on (`"$@"`), and the sudoers line must allow arguments, so it does not end in `""`.
- The command prints one line of JSON and exits with 0, also when the tree is not clean:
  `{"clean": false, "reason": "unsaved changes, first in STATE.md"}`. Only `clean` set to exactly `true` counts as
  clean. Any other exit status, no output, more than one line, more than 8192 bytes or anything that is not such an
  answer holds back the force-clear, and the log line says which it was.
- The command has 15 seconds in all. A sweep waits 2 seconds for it. If the answer comes later, the next sweep asks
  again and waits until the slow command is done. The broker often may not end a process of another account, so one
  that hangs keeps running until you end it. The other agents are still checked, and no second one is started for that
  agent until it is gone.
- Run the command by hand once, as the broker's account, before turning it on. The broker discards its error output, so
  a refused sudo only shows as an exit status in the log.

#### Holding back while something is running

An agent can look idle while it waits for a timer or a reply. With `FLEETCTL_CONTEXT_INFLIGHT=1` the watcher checks
for that after the tree check, and only the answer `clear` allows the force-clear. The agent's own `clear-request` is
not affected. An agent counts as having something in flight when:

1. Its `cwd` holds a file `.inflight`. The first word may be an end time in epoch seconds. Without one, or with a later
   one, the file counts for 12 hours after its own modification time. Keep it out of git with `.git/info/exclude`,
   because an untracked file already blocks the force-clear.
2. One of its 5 newest Claude Code session files has, in its last 2 MiB, a `ScheduleWakeup` call that is neither
   stopped nor due yet.
3. A session file was written within `FLEETCTL_CONTEXT_IDLE_S`.

For other harnesses only the first check runs. The session files are looked up in `projects/` below the
`CLAUDE_CONFIG_DIR` of the row's `env`, else of the broker, else `~/.claude`. A missing or unreadable session folder
means the answer is unknown, which holds back the force-clear too. The log gives the reason once until it changes, never
session text. When the same reason has held for 4 hours, one page goes where the clear driver's refusals go
(`FLEETCTL_CLEAR_PAGE_TO`). Time the agent spends working in between counts.

A Claude Code agent with `run_as` or `tmux_cmd` has its session files in another account, so its row needs an
`inflight_cmd`, without which it is never force-cleared:

```json
{"inflight_cmd": "sudo -n -u agent-helper /usr/local/libexec/inflight-check"}
```

```sh
#!/bin/sh
cd /opt/eph-broker && exec /usr/bin/python3 -m fleetctl.inflight_check /srv/agents/helper "$@"
```

The rules for `tree_cmd` above apply: ownership, sudoers line, time limits and what counts as an answer. Three things
differ. The folder must be the row's `cwd`, because Claude Code names the session folder after it. The broker appends
`--idle-s=` and `--harness=`. The answer is `{"state": "inflight", "reason": "..."}` with `clear`, `inflight` or
`unknown`. If the agent sets `CLAUDE_CONFIG_DIR`, export it in the wrapper.

#### Retries and agents that never sit still

These settings are all off by default. Each works on its own.

- `FLEETCTL_CONTEXT_RETRY_S`: after a refused force-clear the watcher tries again. The time counts from the first sweep
  that sees the refusal, and the agent must sit idle again as for the first try. A retry that is refused pages only when
  the reason is not the one last paged for that agent, or 4 hours after that page. The log has every refusal.
- `FLEETCTL_CONTEXT_URGENT_TOKENS`: an agent at its ceiling plus this many tokens is force-cleared at the first sweep
  that finds it idle, without waiting `FLEETCTL_CONTEXT_IDLE_S`.
- `FLEETCTL_CONTEXT_CHURN_S`: the same for an agent that has been at or above its ceiling for this long without a break.
  A lower reading is a break, and so is a sweep that could not read or observe the agent.
- `FLEETCTL_CONTEXT_RENUDGE_TOKENS`: the ceiling DM is sent again each time the context has grown by this much since
  the last one.
- `FLEETCTL_CONTEXT_DRY_RUN`: the sweep logs which rule (`idle`, `urgent` or `churn`) would force-clear whom, and who
  would be nudged, once per climb. It sends no clear, DM or page. An agent's own `context-check` and `clear-request` are
  still answered.

The urgent and churn rules skip only the idle wait. The pane must be idle, the tree clean and, with
`FLEETCTL_CONTEXT_INFLIGHT` on, nothing in flight. That check also counts a Claude Code session file written within
`FLEETCTL_CONTEXT_IDLE_S`, so with it on these rules still wait that long after the agent's last turn. If your agents are
woken more often than that, lower `FLEETCTL_CONTEXT_IDLE_S`.

### The floors file

One agent per line: its registry name, its floor and its ceiling, separated by spaces. Counts are tokens, written
`120000`, `120k` or `1.2M`. `#` starts a comment. A `*` row applies to every agent without its own row; with no
`*` row, unlisted agents are not watched.

```
# name    floor  ceiling
helper    120k   200k
archivist 300k   600k
*         150k   250k
```

The file is read on every sweep, so edits apply without a restart. A bad line (wrong field count, a count that is
not a number, a floor above its ceiling, a name listed twice) fails the whole read: the error names the line, it
is logged once, and the last good copy stays in use. A starting point is in `config/context-floors.example.conf`.

### Context sources

A context source is a subclass of `fleetctl.context.ContextSource` with one method, `read(name)`, returning a
`ContextReading(tokens, limit)` or `None`. The shipped `PaneRegexContextSource` reads the agent's pane through the
session runtime and matches `FLEETCTL_CONTEXT_PANE_REGEX` against its bottom 8 lines. The lowest match wins, so
text further up in the transcript does not count. The default matches the claude-hud status line, for example
`Context 45% (90k/200k)`. A custom regex must have a `(?P<used>...)` group for the token count and may have a
`(?P<limit>...)` group; both take the `120k` forms above.

`RegistryContextSource` selects that pane source for rows without a harness (or with `claude-code`). Codex rows
use `CodexContextSource`: `<codex_state_dir>/status.json`, capped at 1 MiB, must be a JSON object with an integer
`updated` heartbeat greater than zero, no more than 300 seconds old or 30 seconds in the future. Context used is
`tokens` (non-negative integer, not bool), and window is `window` (positive integer, not bool). The timestamp is
`last_turn_ts` or `updated`. Null tokens mean not measured since `/new` or compaction and yield unknown, not zero.
Old model-turn timestamps are fine when the writer heartbeat is fresh. Rollout cumulative usage counters and
`usage` in status are never substituted for context. Status state/health do not establish idle: only the socket
queue gate does.

If status is missing, malformed, oversized or stale, an optional fallback converts pane percent to tokens using
the explicitly configured `codex_context_window`. It only matches a UUID-prefixed status line in the last six
pane lines with the default regex above. The footer contract is otherwise unspecified, so sites may override
`codex_context_regex`; there is no guessed `NN.NK used` parser. The fallback is off without a window, cannot
override fresh post-reset null tokens, and never establishes idle. Anything unreadable stays unknown.

Hermes rows use `HermesContextSource`, which reads the gateway's state file: see [Hermes](#hermes).

### Context settings

| Variable | Default | Meaning |
|---|---|---|
| `FLEETCTL_CONTEXT` | unset (off) | `1`, `true`, `yes` or `on` starts the context watcher. |
| `FLEETCTL_CONTEXT_FLOORS_PATH` | `context-floors.conf` in the config directory | The floors file. Missing: no agent is watched, and an error is logged once. |
| `FLEETCTL_CONTEXT_PERIOD_S` | `60` | Seconds between sweeps (at least 1). |
| `FLEETCTL_CONTEXT_IDLE_S` | `600` | Seconds an agent above its floor must sit idle, with an unchanged token count, before the force-clear. `0` means the first idle read is enough. |
| `FLEETCTL_CONTEXT_UNTRACKED_S` | `0` | An untracked file blocks the force-clear only if it changed within this many seconds. `0`: any untracked file blocks. |
| `FLEETCTL_CONTEXT_IGNORE_FILES` | empty | Comma-separated file names, relative to the repo's top folder, whose changed content does not count as unsaved work. A deleted or renamed one still counts. An absolute name or one outside the repo is logged and left out. |
| `FLEETCTL_CONTEXT_INFLIGHT` | unset (off) | `1`, `true`, `yes` or `on` holds back a force-clear while the agent [still has something running](#holding-back-while-something-is-running), or when that cannot be told. |
| `FLEETCTL_CONTEXT_RETRY_S` | `0` (never) | Seconds after a refused force-clear before [another try](#retries-and-agents-that-never-sit-still). |
| `FLEETCTL_CONTEXT_URGENT_TOKENS` | `0` (off) | At the ceiling plus this many tokens, force-clear at the first idle sweep without the idle wait. |
| `FLEETCTL_CONTEXT_CHURN_S` | `0` (off) | The same after this many seconds at or above the ceiling without a break. |
| `FLEETCTL_CONTEXT_RENUDGE_TOKENS` | `0` (off) | Repeat the ceiling DM each time the context grew by this many tokens. |
| `FLEETCTL_CONTEXT_DRY_RUN` | unset (off) | `1`, `true`, `yes` or `on`: only log which rule would clear or nudge whom, and send nothing. |
| `FLEETCTL_CONTEXT_NUDGE` | `Your context is at {tokens} tokens, past your ceiling of {ceiling}. Reach a clean stopping point, save your state, then send clear-request.` | The ceiling DM. `{name}`, `{tokens}`, `{floor}` and `{ceiling}` are filled in. |
| `FLEETCTL_CONTEXT_PANE_REGEX` | the claude-hud status line | The pane source's regex. One that does not compile or has no `used` group keeps the watcher off and logs an error. |

A value that is not a number in range is logged and the default is used.

## Identity leases

`fleetctl/leases.py` lends bot identities from a pool to temporary agents, never one identity to two agents. It is
only the store, and [`fleetctl start`](#starting-one) uses it. `IdentityLease` is the interface (`acquire(owner)`,
`release(name, token)`, `renew(name, token)`, `list()`) and `FileLease` ships. The pool is a JSON file:

```json
{"identities": [
  {"name": "helper-1", "bot_env": "/etc/eph-broker/bots/.helper-1-bot-env"},
  {"name": "helper-2", "bot_env": "/etc/eph-broker/bots/.helper-2-bot-env"}
]}
```

The store passes `bot_env` paths on and never opens the files. Two rows with the same name or file refuse the pool.

- `acquire` returns a lease with a random token, which release and renew need. The state file holds only the token's
  hash, and the token is never logged.
- When saving a new lease fails after the state file was replaced, `acquire` takes the lease out again. If that fails too it
  raises `LeaseUnclear` with the identity's name, and `fleetctl start` pages someone and ends as unclear.
- An expired lease goes to someone else only when the `owner_gone` check the caller passed in returns `True`. If the
  check says no, can't tell or fails, or there is none, the owner keeps the lease and may still renew it. `fleetctl start`
  passes none, so waiting never frees a bot name.
- To free an identity whose token is lost, make sure that no `fleetctl start` or `stop` runs and that no agent uses it. Then
  delete its entry from `leases` in `leases.json` in the state folder. The entry's `owner` is the agent's name. Keep the
  file, even when `leases` is then empty (`{}`).
- A state file that is damaged, or gone after its first write, refuses every call. To start over, stop every agent
  that holds a lease, then delete the whole state folder.

| Variable | Default | Meaning |
|---|---|---|
| `FLEETCTL_LEASE_POOL_PATH` | unset (off) | The pool file, an absolute path. |
| `FLEETCTL_LEASE_STATE_DIR` | unset (off) | Absolute path of the private state folder, created with mode 0700 if its parent exists. Every process that lends from one pool must use the same folder and account. |
| `FLEETCTL_LEASE_TTL_S` | `3600` | Seconds until a lease that is not renewed expires (at least 1). |

## Plan usage

`fleetctl/usage.py` works out which mode (high, normal, lean, min or zero) the current plan usage calls for. It
changes nothing itself; [the ratchet](#letting-usage-change-the-mode) acts on it.

A `UsageSource` returns readings. The shipped `FileUsageSource` reads one JSON file per account, with times in epoch
seconds:

```json
{"five_hour_pct": 41, "five_hour_resets_at": 1800003600, "seven_day_pct": 90, "seven_day_resets_at": 1800086400, "wrote_at": 1800000000}
```

`assess` judges one reading. Projected use at the reset is the percentage times the window length, divided by the
part of the window that had passed when the file was written.

- 98 percent or more calls for min.
- 90 percent or more calls for lean, but only when the projection is 110 percent or more. 90 percent with a day left
  of a week projects to 105, so nothing changes.
- A reading past its reset, more than an hour old or malformed gives no answer.

`decide` compares all readings with the current mode. For each window the account with the highest percentage counts,
and the strictest window wins. It tightens any mode. It loosens only a mode this tool set, back to the remembered
one, 30 minutes or more after it was set. Every window must then be 5 points below its limit: the lean limit when
going back to normal, the min limit when going back to lean. A window without a usable reading blocks loosening. When
the remembered mode is high, it goes back to normal.

The numbers are the `FLEETCTL_USAGE_` settings in [settings.md](settings.md#fleet-control-plane).

### Letting usage change the mode

`fleetctl/ratchet.py` asks `decide` every 5 minutes and writes the answer into [the mode file](#the-fleet-mode), for each
mode line on its own. The file needs the three lines that [`mode set`](#changing-the-mode) needs. Start with `log`:

```sh
FLEETCTL_RATCHET=log
FLEETCTL_USAGE_FILES=FLEET_MODE:main=/run/eph-broker/usage.json,FLEET_MODE:second=/run/eph-broker/usage-2.json
FLEETCTL_RATCHET_PAGE_TO=operator
```

`log` says what `on` would do, also when the mode file would refuse the change. It writes, sends and saves nothing.

- **Whose mode.** It writes `usage` as `KEY_BY` and loosens only while that name still stands there with the mode it set.
  A change by a person at the same moment wins. Give your own name with `--by`, not `usage`.
- **A looser mode set by a person is tightened again** at the next look while usage still calls for it. To keep it, set
  `FLEETCTL_RATCHET` to `log` first.
- **Memory.** The mode to go back to is in `ratchet-KEY.json` in `FLEETCTL_STATE_DIR`, so a restart changes nothing.
  Without a usable file nothing is loosened: set the mode yourself.
- **Messages.** One message per change goes to `FLEETCTL_RATCHET_PAGE_TO` with the old and new mode, the window, its
  percentage and its reset time. An account is paged when one of its windows has had no usable reading for an hour. That
  hour starts when the last reading gets too old, so with the default settings the page comes about two hours after the
  last write. It starts earlier when a window's reset passes first. The page names every window of the account without a
  usable reading, and there is no other until the usage file is written again. A window that is still missing then is
  paged on its own, unless a page has named it already. An unsent message is tried again at every look.
- It never sets `high` or `zero`. Unlike `mode set`, it doesn't tell the agents and doesn't run `FLEETCTL_MODE_AFTER_CMD`.
- Run it on one box only when several share a mode file: the memory is per box.

## The fleet mode

`fleetctl/mode.py` reads which operating mode the fleet is in: `high`, `normal`, `lean`, `min` or `zero`. It is off
until `FLEETCTL_MODE_PATH` is set. The registry uses it to
[stand agents down](#standing-an-agent-down-by-mode), and the supervise loop to
[restart agents that get another model](#restarts-on-a-mode-change).

The file can be any text file, such as a status page people also read. The mode is a line that starts with the key and
holds nothing but the mode after it:

```
FLEET_MODE: lean
CHATGPT_MODE: zero
```

Each key is its own axis. Every harness uses `FLEET_MODE` unless `FLEETCTL_MODE_KEYS` gives it another key, for
example when it runs on a separate quota. A registry row without a harness counts as `claude-code`.

The file is read on every call. Each read gives a mode and an error text:

| The file | Mode | Error text |
|---|---|---|
| One line for the key | its value | none |
| Missing or unreadable, or no line for the key | `normal` | yes |
| Two lines for the key that disagree | `normal` | yes |
| Two equal lines for the key | their value | yes |
| Only a line with extra text or an unknown value, such as `FLEET_MODE: lean until Monday` | `normal` | yes |
| Such a line next to a good one | the good line's value | yes |

No last good mode is kept, so a mode never outlives the file. Each distinct problem is logged once, and again only if it
comes back after a clean read.

A mode source is a subclass of `fleetctl.mode.ModeSource` with `read(axis)`, returning `(mode, error)`. For
[the ratchet](#letting-usage-change-the-mode) it also needs `set_by(axis)`, returning who set the mode, or `None` when
that can't be told. The inherited one always returns `None`, and then the ratchet leaves the mode alone.
`for_row(row)` reads the axis of a registry row's harness, and `from_env()` builds the configured source, or returns
`None` when no path is set.

| Variable | Default | Meaning |
|---|---|---|
| `FLEETCTL_MODE_PATH` | unset (off) | The mode file. |
| `FLEETCTL_MODE_KEYS` | unset (`FLEET_MODE` for every harness) | Comma-separated `harness=KEY` pairs, for example `codex=CHATGPT_MODE`. A bad entry, or a second one for the same harness, is logged and left out. |
| `FLEETCTL_MODE_AFTER_CMD` | unset | A command that [`fleetctl mode set`](#changing-the-mode) runs after a change. |

### Changing the mode

```sh
fleetctl mode show
fleetctl mode set lean --by alice
fleetctl mode set zero --by alice --axis CHATGPT_MODE --expect lean --dry-run
```

`mode set` (`fleetctl/mode_set.py`) needs three lines in the file for the axis, each exactly once. It never adds one:

```
FLEET_MODE: normal
FLEET_MODE_SINCE: 2030-01-01
FLEET_MODE_BY: alice
```

1. It replaces the values of these three lines and no other byte. The new file is written next to the old one, checked and
   renamed over it, with the same owner and permissions. An account that can't keep the owner and group is refused.
2. It runs `FLEETCTL_MODE_AFTER_CMD`, for example a script that commits and pushes the file. The command gets no arguments
   and no shell, runs in the caller's folder and environment, and may take 2 minutes. fleetctl itself never uses git or a
   login.
3. It DMs `FLEET_MODE: lean` to every agent of that axis in the registry, on any host, that isn't stood down, with 5 seconds
   between two messages. Agents that the new mode stands down get none. Before each message it reads the file again, and it
   stops if the mode has changed. This needs [the bus](#the-bus); without `FLEETCTL_BUS` nobody is told, and it says so.

Two commands at once take turns. `--expect` names the mode that the change starts from, by default the one in the file when
the command starts. If the mode is another one by the time of the write, or an editor saved the file in between, the command
refuses. Setting the mode that is already there does nothing.

`--dry-run` makes the same checks and prints what would happen. It changes, runs and sends nothing.

| Exit status | Meaning |
|---|---|
| 0 | Done. |
| 1 | The mode is changed, but the command failed or not every agent was told. Nothing is undone. For `mode show`: the file has a problem. |
| 2 | Refused, nothing is changed. |

Another place to keep the mode is a subclass of `fleetctl.mode.ModeSink` with one method, `write()`.

### Standing an agent down by mode

A registry row can list the modes in which its agent must not run:

```json
{"name": "helper", "host": "box-a", "cwd": "/srv/agents/helper", "launch_cmd": "run-agent helper",
 "stand_down_modes": ["min", "zero"]}
```

While the mode of the row's harness is in the list, the supervise loop, the clear driver and the context watcher treat
the row as if it had `"stood_down": true`. The registry file itself is never changed.

- **A running session is not ended.** The agent is only not restarted once its session is gone. Until then it gets no
  clears and no context nudges. To stop it at once, end its session yourself.
- When the mode leaves the list, the next sweep restarts a missing agent, with its backoff starting from zero.
- When the mode can't be read, nobody is stood down. That covers every row of the table above that gives `normal` with
  an error text, also for an agent that lists `normal`.
- Each change is logged once per agent, when the mode stands it down and when it no longer does.
- `fleetctl attach` still finds the agent.

## The heartbeat plan

`fleetctl/heartbeat.py` holds the logic of a fleet heartbeat: a regular message that asks each agent to look at its
work and answer. It only decides; [the sender](#sending-heartbeats) acts on it. `plan(rows, modes, store, now, settings)`
returns what to do: `fire`, `remind` or `escalate`, at most one per agent.

`modes` maps an agent's name to its mode, with `*` for the rest. The mode sets the time between heartbeats:

| Mode | Default | Registry row key |
|---|---|---|
| `high` | 1 hour | `heartbeat_interval_high` |
| `normal` | 2 hours | `heartbeat_interval_normal` |
| `lean` | 4 hours | `heartbeat_interval_lean` |
| `min`, `zero` | no heartbeat | none |

A row key takes whole seconds, or `"off"` for no heartbeat in that mode. A bad value is logged once and the default is
used; it does not fail the registry read. A stood-down row gets no heartbeat.

Each fire opens an episode, `hb-NAME-TIME`, with `TIME` in Unix seconds:

- No answer: a reminder after 30 minutes, at most 3, then one escalation 30 minutes after the last. The next fire waits
  until then, even when the interval is shorter. After an escalation the agent still gets its heartbeats, but there is no
  other escalation until it has answered once, was stood down, had its heartbeats off or was gone from the registry. The
  sender reports a delivered escalation with `escalation_sent()`; one without that report doesn't count, and the next
  silent episode escalates again.
- Answered "complete": nothing until the next fire.
- Answered "deferred": one reminder 30 minutes later, then nothing until the next fire.
- Heartbeats turned off, or the row stood down: the episode ends without another message.

`FileHeartbeatStore` keeps one private JSON file per agent. The new state is saved before an action is returned, and
if it cannot be read or saved there is no action. So a full disk causes a log line and no messages, not the same
message again and again. A saved time in the future is set to the current time and logged once. A damaged file is
logged once and replaced, and that agent gets a new heartbeat.

### Sending heartbeats

With `FLEETCTL_HEARTBEAT=1`, `fleetctl/heartbeat_sender.py` runs the plan every minute for this host's agents. It needs the
[clear driver](#the-clear-driver) (`FLEETCTL_CLEAR` and `FLEETCTL_BUS`), which receives the answers; without it there are
no heartbeats and an error is logged. Without `FLEETCTL_MODE_PATH` every agent counts as `normal`.

**Start with the dry run.** Until `FLEETCTL_HEARTBEAT_LIVE=1` is set too, the log says what would be sent to whom, and
nothing is sent, paged or saved. Nobody answers in a dry run, so it shows every reminder and page of a silent fleet.

The message is `FLEETCTL_HEARTBEAT_TEXT_PATH`, a text file with `{name}`, `{run_id}` and `{mode}`, or a neutral default. The
file is read for every message. One that can't be read or has no `{run_id}` is logged, and the default is used. A reminder
is the same text with the same id. An agent answers with a DM to the control-plane bot:

| Answer | Meaning |
|---|---|
| `TASKS_COMPLETE RUN_ID` | Done. Nothing more until the next heartbeat. |
| `TASKS_DEFERRED RUN_ID` | Not now. One reminder follows after 30 minutes. |

Anything after the id is ignored. Backticks around the message or the id, a colon or a line break before the id, and the
agent's own name before it (`TASKS_COMPLETE NAME RUN_ID`) are fine too. An agent can only answer its own latest
heartbeat: another agent's id or an old one is logged and changes nothing.

- **Pause.** After each message the sender waits `FLEETCTL_HEARTBEAT_PAUSE_S`, so that the fleet doesn't wake at once.
- **Silence.** 30 minutes after the last reminder one page with the agent's name and the age of the heartbeat goes to
  `FLEETCTL_HEARTBEAT_PAGE_TO`. The agent is not restarted, and not paged about again until it has answered once, was
  stood down, had its heartbeats off or was gone from the registry.
- **Left alone:** [temporary agents](#temporary-agents), an agent whose mode can't be read, and, until it is over, one whose
  clear, compact, start or restart is running.
- **Failures.** A message that can't be sent is tried again after 1 minute, then at growing gaps up to 30 minutes, and does
  not count as sent. If it did arrive, an answer to it counts, and the next try has the same id. The failure is paged once
  until every such message is through, and again when another agent joins the list. A state folder that can't be read or
  written is paged in the same way: the agents named in the page get no heartbeat until it can. Two pages about the bus,
  or two about the state folder, are at least 30 minutes apart, also when it worked in between. A registry that can't be
  read is paged once, and nothing is sent until it can.
- **Restarts of fleetctl.** Open heartbeats are in `heartbeats` in `FLEETCTL_STATE_DIR` and go on where they were. An
  answer sent while fleetctl restarts or reloads is lost. That costs the agent one reminder, which it can answer. When
  fleetctl ends in the middle of a page about a silent agent, the page comes after the agent's next heartbeat without an
  answer. If the first one did get out, that is a second page.

| Variable | Default | Meaning |
|---|---|---|
| `FLEETCTL_HEARTBEAT` | unset (off) | Run the heartbeat. |
| `FLEETCTL_HEARTBEAT_LIVE` | unset (dry run) | Really send. |
| `FLEETCTL_HEARTBEAT_TEXT_PATH` | unset | The template file. |
| `FLEETCTL_HEARTBEAT_PAUSE_S` | `5` | Seconds between two messages. |
| `FLEETCTL_HEARTBEAT_PAGE_TO` | unset (log only) | Who is paged. |

## The model table

One place that says which model and effort each agent gets in each mode (`fleetctl/models.py`). It is off until one
of the settings below is set. [Restarts on a mode change](#restarts-on-a-mode-change) and
[`fleetctl start`](#starting-one) ask it; worker routing does not. A caller builds the policy once with `fleetctl.models.from_env()` and asks `model_for(name, mode)`,
which returns a `ModelChoice(model, effort)` or `None`. An `effort` of `""` means that none is given.

`FLEETCTL_MODELS_PATH` names a JSON file: agent, then mode, then the entry. Mode names are your own.

```json
{
  "helper": {
    "normal": {"model": "large-model", "effort": "high"},
    "saving": {"model": "small-model"}
  },
  "archivist": {
    "normal": {"model": "small-model"},
    "saving": "stand-down"
  }
}
```

`stand-down` means the agent does not run in that mode: `model_for` returns `None` and `stands_down(name, mode)`
returns true. The file is read on every question, so edits apply without a restart. A bad entry fails the whole read:
the error names the agent and mode, it is logged once, and the last good copy stays in use. A starting point is in
`config/fleet-models.example.json`.

`FLEETCTL_MODELS_CMD` names a command instead, for a site that already has a script for this. It is split into
arguments, run without a shell, and gets the agent and the mode as its last two arguments. It must exit with status 0
and print exactly one line: `model`, `model effort` or `stand-down`. Any other output or exit status, or running past
the time limit, is no answer. It runs on every question and no earlier answer is reused.

There is no default model and no `*` row. For an unknown agent, a mode the agent has no entry for, or a command
without a good answer, `model_for` returns `None`, `stands_down` returns false, and the reason is logged once per agent
and mode until it changes. With both the file and the command set, an error is logged and neither is used.

| Variable | Default | Meaning |
|---|---|---|
| `FLEETCTL_MODELS_PATH` | unset (off) | The JSON models file. |
| `FLEETCTL_MODELS_CMD` | unset (off) | The command to ask instead of a file. |
| `FLEETCTL_MODELS_CMD_TIMEOUT_S` | `5` | Seconds the command may take. An invalid value is logged and 5 is used. |

## Health and status

While the supervise loop, the clear driver or the context watcher runs, `GET /health` has a `fleetctl` block:

```json
{"supervise": {"last_sweep_age_s": 12.4, "registry_error": false, "states": {"alive": 3, "backoff": 1}},
 "context": {"last_sweep_age_s": 41.0, "registry_error": false, "states": {"below_floor": 3, "unknown": 1}},
 "clear": true}
```

`supervise` and `context` are `null`, and `clear` is `false`, for a part that is not running: off, or refused at
startup because of its settings. `last_sweep_age_s` is the number of seconds since the last finished sweep began, and
`null` until the first one has finished. Alert when it is more than a few sweep periods, or stays `null` that long. The
block is information only: it never changes `ok` or the HTTP status code. With all three parts off it is not there.

`GET /fleetctl/status` returns the same fields plus `agents`, with one entry per agent, or 404 when all three parts are
off:

```sh
curl -s 127.0.0.1:8787/fleetctl/status
```

```json
{"helper": {"state": "alive", "pane_state": "idle", "attempts": 0, "context_state": "below_floor",
            "tokens": 90000, "floor": 120000, "ceiling": 200000, "last_clear_ok": true}}
```

| Field | Meaning |
|---|---|
| `state`, `pane_state`, `attempts` | From the last supervise sweep, as in the [status file](#status-file). |
| `context_state` | From the last context sweep: `below_floor`, `above_floor`, `above_ceiling`, `nudged`, `force_cleared`, `would_nudge` and `would_force_clear` (a dry run held that action back), `unknown` (the context could not be read), `unmanaged` (no row in the floors file), `stood_down` or `error`. |
| `tokens`, `floor`, `ceiling` | The agent's context size and its two limits. |
| `last_clear_ok` | Whether the last clear since the broker started worked. |

A field is `null` when it is not known or its part is off. The agents are the ones in the last sweeps. With only the
clear driver on, they are the ones that asked for a clear.

Error texts and refusal reasons are never in either answer, because they can hold a launcher's output. Read them in
the broker log. Like the dashboard, both endpoints have no login ([security.md](security.md)).

### Sending numbers to a metrics server

`fleetctl/metrics.py` sends its numbers once a minute to a server that takes Carbon's plaintext protocol, one
`path value time` line per number over TCP:

```sh
FLEETCTL_METRICS=carbon
FLEETCTL_METRICS_HOST=metrics.example.com
FLEETCTL_METRICS_PREFIX=fleetctl
```

| Path after the prefix | Value |
|---|---|
| `usage.KEY.ACCOUNT.WINDOW` | Percent used, for each account in `FLEETCTL_USAGE_FILES`. The window is `five_hour` or `seven_day`. |
| `mode.KEY` | The mode of each [mode line](#the-fleet-mode): 0 high, 1 normal, 2 lean, 3 min, 4 zero. |
| `agents.supervise.STATE`, `agents.context.STATE` | Number of agents in each state of the last sweep. A state that no agent is in any more is sent as 0. |
| `tokens.AGENT` | The agent's context size. |
| `sweep_age_s.supervise`, `sweep_age_s.context` | Seconds since the last finished sweep began. |

- A number that is not known is left out: a usage reading that is [too old or malformed](#plan-usage), a mode line with
  any problem, a part that is off or has not finished a sweep.
- In names, everything but ASCII letters, digits, `-` and `_` becomes `_`, so `a.b` and `a_b` share a path.
- Connecting and sending get 5 seconds together. Looking up the server's host name comes before that and is outside this
  limit: it takes as long as the system's resolver allows. All of it is on a thread of its own, so the server never
  delays a sweep. Values that can't be delivered are dropped. The log says so once, and once more when it works again.
- Give each box its own prefix, for example `fleet.box-a`. Otherwise their numbers land on the same paths.
- The lines are not encrypted and hold agent and account names. Keep them on a network you trust.

Another protocol is a new `MetricsSink` subclass with an entry in `SINKS`.

## Its own process

By default the supervise loop, the clear driver, the context watcher, the heartbeat, the usage ratchet and the metrics run
inside the broker, so restarting it restarts them too. To keep them apart:

1. If the broker's unit is `Type=notify` ([Watchdog](#watchdog-systemd)), set it back to `Type=simple` and take out
   `WatchdogSec` first (after editing a unit file by hand, run `systemctl daemon-reload`). A broker that does not run the supervise loop never reports ready and never pings, so systemd
   would stop it. Then set `FLEETCTL_ROLE=separate` in the site config and restart the broker. It then starts none of
   them, and its `/health` has no `fleetctl` block any more. Check that before you go on.
2. Run `python3 -m fleetctl serve` from the installation directory, as the same account and with the same environment
   as the broker (`BROKER_CONFIG_DIR` in particular). It reads the same site config and starts nothing of the ticket
   side. It must not run inside a tmux server it supervises. The RPM has a unit for it, see
   [The packaged unit](#the-packaged-unit).

```sh
curl -s 127.0.0.1:8788/health
```

```json
{"ok": true, "role": "separate", "idle": false, "last_reload_ok": null,
 "parts": {"supervise": "on", "clear": "refused", "context": "off", "heartbeat": "off", "ratchet": "off", "metrics": "off"}, "fleetctl": {"...": "as in the broker"}}
```

`refused` is a part that is turned on but could not start because of its settings; the log says why. With nothing turned
on, `serve` stays up and `idle` is `true`. `GET /fleetctl/status` answers as it does in the broker, whose own `/health`
and `/fleetctl/status` no longer show the control plane. Both listen on `FLEETCTL_BIND_HOST` and `FLEETCTL_PORT` and
have no login. The dashboard's Fleet view keeps working through the [status file](#status-file).

For a broker on another box, `serve` can also answer `GET /fleet/v1/status`, to signed requests only
([security.md](security.md#status-requests-from-another-box)). It is off until `FLEETCTL_API_KEY_ENV` is set. It can take
[actions](#actions-from-another-box) from there too.

**One control plane per box.** Whichever process runs the parts holds a lock on `control-plane.lock` in
`FLEETCTL_STATE_DIR` until it exits. If the lock is taken, `serve` exits with an error, and a broker logs an error and
serves tickets without the control plane. The default folder is in the account's home, so two accounts need the setting
to share a lock. A broker with no usable folder and no `FLEETCTL_STATE_DIR` logs a warning and runs without the lock.

**Reload.** On `SIGHUP`, `serve` reads the site config again, `site.conf` included, and builds new parts. Only if every
part that is turned on is valid, and the registry and floors file can be read, does it stop the old ones, wait for their
last sweep and start the new ones. Without a supervise loop no watchdog ping goes out during that wait, so a sweep that
hangs past `WatchdogSec` makes systemd restart `serve`, which then reads the new config. Otherwise the old ones keep running, the log says why and `last_reload_ok` is
`false`. The new parts start as after a restart, without the old nudge history, but clears that are running
and their cooldowns carry over.
A reload does not reset [backoff](#backoff), and restarts that are waiting or under way carry over too.
The role, the lock folder, the listening address and settings without the `FLEETCTL_`
prefix, except `BROKER_HOST`, need a restart, and so does the key for signed requests. The broker's own
`SIGHUP` still does not rebuild its embedded parts.

`SIGTERM` stops the parts and exits with 0. The agents' sessions are not touched.

### Actions from another box

`serve` can also start, stop, clear and restart agents for [signed requests](security.md#actions-from-another-box).
`FLEETCTL_API_ACTIONS` lists what is allowed, such as `clear,restart`. The default is nothing. A reload reads it again.

| Request | JSON body | What it does |
|---|---|---|
| `POST /fleet/v1/sessions` | `id`, `name`, `harness`, `folder`, `prompt`, and if wanted `model`, `effort`, `slice` | [Starts](#starting-one) an agent for one job. `prompt` is the text, not a path. |
| `POST /fleet/v1/sessions/NAME/stop` | `id` | Stops an agent that was started like that. |
| `POST /fleet/v1/sessions/NAME/clear` | `id` | Like the agent's own `clear-request`. |
| `POST /fleet/v1/sessions/NAME/restart` | `id` | Like `respawn-request`, but the agent is not warned, so work it has not saved is lost. |
| `GET /fleet/v1/requests/ID` | none | The outcome. |

A body has strings only, at most 256 KiB, and any other field refuses it. The caller makes up the `id`: 8 to 64 letters,
digits, `_` and `-`. The answer comes at once, with 202 while the work is under way:

```json
{"ok": true, "id": "request-1", "action": "start", "name": "job-a", "outcome": "running", "reason": ""}
```

`ok` only says that the request was understood. Ask for the `outcome` until it is no longer `running`. A start that is `ok`
also has a `bus_name`, the bot name the agent was lent.

| Outcome | Meaning |
|---|---|
| `ok` | It was done. A restarted agent may still be coming up. |
| `refused` | It was not done, and a failed start was undone. A clear can also be refused halfway, `reason` says where. |
| `unclear` | It may have been done, for example when `serve` was stopped in the middle, or only half: a restart ended the session, but no start was seen. Look at the agent. Also when a failed start could not be undone, or a `stop` could not free the bot name or the command gate's clean-up failed: `reason` says what to do. Mostly another `stop` finishes it, but a bot name may have to be [freed by hand](#identity-leases). |

- An id is saved before anything is done, in `api-requests` in `FLEETCTL_STATE_DIR`. The same request with the same id
  gets the first result and never acts again, also after a restart, so send it again when no answer came. Another request
  with that id gets a 409. To try something again after `refused`, use a new id. The files are never deleted: remove old
  ones yourself, once nobody can send those ids any more.
- A request that is not allowed (403), is malformed (400), or comes during a reload or while 16 others run (503) is not
  saved, so its id is still free. A 503 that says the request could not be saved is different: nothing was done, but the id
  may be taken already and then reads `unclear`. Use a new id after that one.
- While a start or stop of an agent is under way, another one for the same name is `refused`.
- Cooldowns, limits and stood-down agents hold as for the [request words](#request-words). `clear` needs the clear driver,
  `restart` the supervise loop, and `start` and `stop` the settings of `fleetctl start`. `FLEETCTL_RESPAWN` can be off.
- The prompt is kept in `api-prompts` in the same folder until the agent is stopped through the API or its name is used
  again. Only the control plane's account can read it, so a harness whose row has `run_as` is refused, and an
  `account_argv` alone must lead to an account that can.

`fleet_api.Client` in `fleetctl/fleet_api.py` has a method for each: `start()`, `act()` and `request()`.
The broker's launcher row can [use it for tickets](configuration.md#interactive-agents-on-another-box).

### The packaged unit

The RPM installs `eph-fleetctl.service`, disabled. It is `Type=notify` with `FLEETCTL_WATCHDOG=1` and `WatchdogSec=180`.
With the supervise loop on, readiness and pings come from its sweeps, as in the broker. With it off or refused,
`serve` sends them itself, so the unit also works with only the clear driver or the context watcher, or with nothing on.

**From embedded to separate.** Before step 2 above, copy what the control plane needs from the broker's drop-ins into a
drop-in of its own (`systemctl edit eph-fleetctl`): `User=` and `Group=`, `BROKER_CONFIG_DIR`, `EnvironmentFile=`,
`RequiresMountsFor=`, and every `Environment=` line with a `FLEETCTL_` setting or `BROKER_HOST` (or move those to the
site config). The new unit does not read `eph-broker.service.d/`, and without them it runs but supervises nobody. Then
start it, and check that `idle` is `false` and the parts you use are `on`:

```sh
sudo systemctl enable --now eph-fleetctl
curl -s 127.0.0.1:8788/health
```

**Back to embedded.** Stop the unit before the broker takes over. The other way round, two control planes could run at
once, or the broker would find the lock taken and run without one.

1. `sudo systemctl disable --now eph-fleetctl`
2. Remove `FLEETCTL_ROLE` from the site config. If the broker's unit was `Type=notify` with `WatchdogSec`, put both back.
3. Restart the broker. Its `/health` has the `fleetctl` block again.

**The lock folder.** The unit keeps its lock in `/var/lib/eph-fleetctl`, on the box itself, because a home folder shared
between boxes would share the lock between them. The broker uses `FLEETCTL_STATE_DIR` from its own settings, so by
default the two do not see each other's lock, and only the role and the order of the steps keep them apart. To have the
lock cover both, give the broker the same folder in its drop-in:

```ini
[Service]
StateDirectory=eph-fleetctl
Environment=FLEETCTL_STATE_DIR=/var/lib/eph-fleetctl
```

**Upgrades.** An RPM upgrade restarts the broker, never `eph-fleetctl`. The old code keeps running until you restart it
with `sudo systemctl restart eph-fleetctl`. Do that before the next reload (`systemctl reload eph-fleetctl` sends
`SIGHUP`), because a reload can load changed files into the old process. Removing the package stops and disables the unit.

## Settings

These are the registry and session runtime settings; the bus settings are under [Bus settings](#bus-settings).
All of these have working defaults. They are listed with the rest in [settings.md](settings.md#fleet-control-plane).

| Variable | Default | Meaning |
|---|---|---|
| `BROKER_HOST` | unset | This broker's host name in registry `host` fields. |
| `FLEETCTL_REGISTRY_PATH` | unset | The registry file. |
| `FLEETCTL_SESSIONS_DIR` | unset (off) | The folder with the rows of [temporary agents](#temporary-agents). |
| `FLEETCTL_LAUNCH_PATH` | unset (off) | How `fleetctl start` [starts](#starting-one) such an agent. |
| `FLEETCTL_SESSION_RUNTIME` | `tmux` | Which session runtime to build. |
| `FLEETCTL_TMUX_SOCKET` | unset (the server a bare `tmux` picks: `$TMUX`'s inside a pane, else the default) | tmux socket name, or a path when it has a `/`. |
| `FLEETCTL_TMUX_TIMEOUT_S` | `5` | Seconds per runtime call. |
| `FLEETCTL_SCOPE_CMD` | `systemd-run --user --scope --quiet --slice={slice} --` | The slice wrapper. |
| `FLEETCTL_PANE_CLASSIFIER` | `claude-code` | Which harness's screen the pane gates read. |
| `FLEETCTL_IDLE_WAIT_S` | `30` | Seconds to wait for an idle pane prompt or Codex queue before refusing. |

`BROKER_HOST` and `FLEETCTL_REGISTRY_PATH` are read when used, so a config reload picks up changes. Example
values are in `config/site.example.conf`.

A site that keeps its agents on their own tmux server and in per-agent slices might set, in `config/site.conf`:

```sh
FLEETCTL_TMUX_SOCKET=fleet
FLEETCTL_TMUX_TIMEOUT_S=10
```

## Tests

`tests/test_fleetctl.py` covers the registry: host match, rows with no host, a bad file, the last-good copy and
standing an agent down by mode.
`tests/test_fleetctl_temporary.py` covers temporary agents: the folder's checks, bad files, name clashes, expiry, a clear
by borrowed bus name, a bus name passed on to the next agent, and that none is ever restarted. It also covers leased agents:
a clear, each refusal and who is told, clashes, a broken pool file, the watcher's limits and checks, and the feature off.
`tests/test_fleetctl_runtime.py` covers command building, the slice refusal, timeout-as-alive and a real tmux
server on a throwaway socket in a temp directory. The tmux cases skip on a host without tmux and never touch the
default tmux server.
`tests/test_fleetctl_bus.py` covers the bus with a fake transport, including a spoofed sender name in the
message body.
`tests/test_fleetctl_supervise.py` covers the supervise loop with a fake runtime: a dead session, a stood-down
row, per-row backoff, a down or silent server, escalation and the status file. One case uses a real tmux on a
throwaway socket to show that a down server is never started.
`tests/test_fleetctl_restarts.py` covers restarts on request: each harness with and without `restart_cmd`, every
refusal, the limits across a restart of fleetctl, an agent that stays away, and the word `respawn-request`.
`tests/test_fleetctl_mode_restarts.py` covers restarts on a mode change: the same and another model, busy, a dialog, no
answer, an unreadable mode, quick changes, a restart of fleetctl in between, refusals, the dry run and the default off.
`tests/test_fleetctl_report.py` covers the fact sheets: one file per episode, permissions, the clean-up, a full disk, a
slow read, and that arguments and pane text never appear.
`tests/test_fleetctl_drivers.py` covers the harness drivers: which driver each harness gets, a harness without one, and
that a liveness answer of `None` never starts anything.
`tests/test_fleetctl_panes.py` classifies the Claude Code fixture panes in `tests/fixtures/panes/claude-code/`
(idle, busy, dialog, unsent text, and the look-alikes above) and drives the gate against a fake runtime: busy then
idle, never idle, a first idle read at the deadline, a dialog, a clear that does not take, a garbled or
whitespace-altered echo, a multiline clear from every cursor position, and text outside the fixed set.
`tests/test_fleetctl_clear.py` runs the clear driver end to end with a fake bus and a fake Claude Code pane: a
clear with its nudge, unsent text cleared first, a lost Enter on the nudge, the marker, and every refusal (another
host, stood down, cooldown, a clear already running, busy, dialog, wrong process, dead pane, garbled echo, a clear
not confirmed, a nudge never submitted), each paging exactly once, plus the settings and the off-by-default case.
It also covers compacts: success and refusal for each harness, busy, a dialog, no reaction, a late finish, a clear asked
for during a compact, the shared cooldown, and the gate refusing `/compact` while the setting is off.
`tests/test_fleetctl_verbs.py` covers the request words: exact words, prose, an unknown sender, an argument, a handler
that raises, the rate limit, the answer to a DM with more than the word, and `context-check` with the watcher on, off and
stopped.
`tests/test_fleetctl_context.py` covers the context watcher: the floors file (default row, bad lines, last good
copy), the claude-hud pane source, below the floor, one nudge at the ceiling, one force-clear when idle with a
clean tree, a busy pane, a dirty tree, linked worktrees and other nested repos, the idle clock restarting, a
force-clear run through the real clear driver against a fake pane, a row's `tree_cmd` (a clean answer, each bad one, a
child that cannot be killed), the check for something still running (each check, its `inflight_cmd`, the page after 4
hours), the settings and the off-by-default case.
`tests/test_fleetctl_mode.py` covers the fleet mode: every mode, a missing file or line, equal and conflicting
duplicates, extra text on the line, two axes, logging once and the settings.
`tests/test_fleetctl_mode_set.py` covers changing the mode: each axis, every other byte and the permissions kept, missing and
double lines, two writers at once, a failing command, a second change during the messages and the dry run.
`tests/test_fleetctl_models.py` covers the model table: the file and its last good copy, stand-down, an unknown agent,
the command with each bad answer and a hanging one, the settings and the off-by-default case.
`tests/test_fleetctl_watchdog.py` covers the watchdog: a sweep that stalls stops the pings and they resume when
it returns, readiness goes out once, `SdNotify` against a real datagram socket, the settings, and the refusal to
run inside the supervised tmux server.
`tests/test_fleetctl_leases.py` covers the identity leases: two processes asking at once, a full pool, wrong tokens,
expiry with the owner gone, alive and unknown, broken and lost state, and that no bot env file is opened.
`tests/test_fleetctl_launcher.py` covers starting and stopping a temporary agent: each harness, a failure at every step
with its undo, unclear outcomes, and on a real tmux that every argument arrives unchanged and no broker secret does. It also
covers preparing the command gate: its values, each refusal, the clean-up and `FLEETCTL_REQUIRE_GATE`.
`tests/test_fleetctl_usage.py` covers plan usage: the limits, unusable readings, loosening and two accounts.
`tests/test_fleetctl_heartbeat.py` covers the heartbeat plan: each mode, row overrides, reminders up to the escalation,
deferral, a stood-down row, a folder that cannot be written, a full disk, a damaged file and a time in the future.
`tests/test_fleetctl_heartbeat_sender.py` covers sending them: the dry run, answers, silence up to the page, the pause, a
failing bus and registry, the template and a restart in the middle of an episode.
`tests/test_fleetctl_ratchet.py` covers the mode by plan usage: log mode, tightening once and twice, loosening, a person's
change before and during a write, a restart, lost memory, old readings, two axes and two accounts.
`tests/test_fleetctl_metrics.py` covers the metrics: the lines a fake server gets, a server that is down, one that hangs,
odd characters in names, unknown numbers, the settings and the default off.
`tests/test_fleetctl_service.py` covers both roles, the lock, and the real `serve` command: idle, good and bad reloads,
SIGTERM, a start with no ticket settings and systemd pings without a supervise loop. It also checks the packaged unit and
the spec's lines for it, with `systemd-analyze verify` where that exists.
`tests/test_fleetctl_api.py` covers the signed requests: what makes one invalid, the key, the client against bad servers
and the endpoint on the real `serve` command.
`tests/test_fleetctl_boxes.py` covers other boxes' agents in the Fleet view: the merge, two boxes with one agent, a box
that doesn't answer, old values, bad answers, HTML in a name and the setting unset.
`tests/test_fleetctl_status.py` covers `/health` and `/fleetctl/status` over HTTP: everything off, supervise only, all
parts on, before the first sweep, and that no error text gets out.
The Hermes cases sit in the registry, supervise, clear and context suites. They use a fake health server and a fake
Unix socket, and a runtime that fails the test on any tmux call.

The clear and context suites also exercise Codex with `tests/fixtures/codex_socket.py` (a same-uid fake Unix
socket server) and `tests/fixtures/codex-status.json`: exact reset requests, busy and plugin-dispatch refusal,
peer credentials, pointer sockets, boot confirmation, thread-change recovery, separate-nudge fallback, unknown
and stale context, optional pane percent, mixed harness rows and a force-clear through the real dispatch path.
The supervise suite includes resurrection and stood-down cases for a Codex row. These are protocol fakes, not
live Codex integration; prove that separately on a canary before enabling a deployment.

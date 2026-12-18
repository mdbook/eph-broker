# Fleet control plane (fleetctl)

`fleetctl/` is the start of a control plane for long-lived agent sessions: agents that run in a terminal
multiplexer for hours or days, rather than the broker's one-ticket workers. It is off by default: with no
fleetctl settings, the broker behaves exactly as it does without the package. The broker only builds a session
runtime when the supervise loop (`FLEETCTL_SUPERVISE=1`), the clear driver (`FLEETCTL_CLEAR=1`) or the context
watcher (`FLEETCTL_CONTEXT=1`) is turned on, so installing this code changes nothing until then.

Each part is a small interface with one shipped implementation, so a site can swap it out. This page covers the
session registry and its per-host filter, the session runtime, the message bus, the supervise loop, the pane
classifier and gates, the clear driver, and the context watcher.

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
| `launch_cmd` | yes | Non-empty string: the command that starts the session. |
| `stood_down` | no | `true` or `false`. `true` means the session is retired and must not be restarted. |
| `host` | no | Non-empty string: the host that owns the session. |
| `env` | no | Object of string to string: extra environment for the session. |
| `harness` | no | `claude-code` (default) or `codex`. Selects the busy gate, clear path and context source per row. An unsupported name cannot clear or supply context. |
| `run_as` | no | Account name matching `[A-Za-z_][A-Za-z0-9_-]{0,63}[$]?`. Requires explicit `harness: codex`. Launches through non-interactive sudo into that account's own tmux, never the broker's server. |
| `tmux_socket` | no | This row's own tmux server: a socket name, or an absolute path. Unset means the configured `FLEETCTL_TMUX_SOCKET` server. See [Agents on their own tmux server](#agents-on-their-own-tmux-server). |
| `tmux_cmd` | no | Argv string run in place of `tmux` for this row, usually a sudo wrapper into the agent's account. Requires an absolute `tmux_socket`. |
| `codex_state_dir` | no | Codex driver's state directory, containing `status.json` and, by default, `codex-driver.sock`. |
| `codex_socket` | no | Override the Codex command socket path. A non-empty `<socket>.path` pointer takes precedence. |
| `hermes_peer_uid` | no | Optional non-negative integer peer uid allowed in addition to the broker's uid for the command socket. |
| `codex_context_window` | no | Positive integer window for the optional Codex pane-percent fallback. Unset disables the fallback. |
| `codex_context_regex` | no | Optional fallback regex with a named `percent` group. Default: `·\s+Context\s+(?P<percent>\d+)%\s+used`. |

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
   timeout, and the row's `cwd`. No expansions, pipelines, redirections or shell operators are evaluated.
   The row's `env` is added to sudo's input environment, but sudo's environment policy still applies. Put
   required agent settings in the launcher's config rather than granting unrestricted environment preservation.

Only `run_as` rows use driver liveness. A queue reply with a boolean `busy` flag, or a status heartbeat with
`updated` within 300 seconds (at most 30 seconds ahead), means **alive**, including busy agents. A missing or
connection-refused command socket plus a missing status file or a valid heartbeat older than 300 seconds means
**dead** and permits resurrection with the existing per-row backoff. Missing status and socket allow first boot.
Timeouts, permission failures, malformed or unconfigured status, and future timestamps mean **unknown** unless
another signal establishes alive. Unknown never spawns or resets backoff; it escalates once until resolved,
with the existing five-minute failed-delivery retry. A stale heartbeat alone never permits a restart while the
socket is unresponsive. Check permissions and driver health when an unknown row is escalated.

These rows are checked even if the broker's tmux server is down. When every row has `run_as`, the runtime server
is not probed and status reports `server: not_used`. Mixed registries still apply the original server guards
to ordinary rows only. Rows without `run_as` behave as before. Clear uses the same driver queue and `/new` socket
operation. Context uses fresh status tokens/window; the optional pane fallback is disabled for `run_as` rows
because the control plane cannot reach that account's tmux.

### Agents on their own tmux server

When each agent runs under its own account, each one has its own tmux server, and tmux before 3.3 has no
server access lists, so the broker cannot share one server with them. Instead a row names its server and the
command that reaches it:

```json
{"name": "helper", "host": "box-a", "cwd": "/srv/agents/helper", "launch_cmd": "run-agent helper",
 "tmux_socket": "/run/fleet-tmux/helper/tmux.sock",
 "tmux_cmd": "sudo -n -u agent-helper /usr/local/libexec/fleetctl-tmux"}
```

Every tmux call fleetctl makes for that row (the supervise loop's liveness check and resurrect, the pane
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
the argument check. These are the only argv forms fleetctl sends after `-S <socket>`. `NAME` matches
`[A-Za-z0-9_-]{1,64}`; other upper-case words are values:

| Used by | Argv after `-S <socket>` |
|---|---|
| server probe | `list-sessions -F #{session_id}` |
| liveness | `has-session -t =NAME` |
| resurrect | `-N new-session -d -s NAME -x WIDTH -y HEIGHT [-c CWD] COMMAND ; set-option @fleetctl_spawn_id OWNER` |
| resurrect cleanup | `display-message -p -t =NAME: #{session_id}<TAB>#{@fleetctl_spawn_id}`, then `kill-session -t $ID` |
| kill | `kill-session -t =NAME` |
| pane classifier, context | `display-message -p -t =NAME: #{pane_dead}<TAB>#{pane_pid}<TAB>#{pane_current_command}<TAB>#{pane_width}<TAB>#{pane_height}<TAB>#{pane_current_path}` |
| pane classifier, context | `capture-pane -p -J -t =NAME:` (optionally followed by `-S -LINES`) |
| copy mode | `display-message -p -t =NAME: #{pane_in_mode}`, then `send-keys -t =NAME: -X cancel` |
| `/clear`, boot nudge, force-clear | `send-keys -t =NAME: -l` followed by the words `--` and `TEXT`; and `send-keys -t =NAME: KEY...` (`Enter`, and the classifier's clear keys: `C-e C-k DC C-u BSpace` for Claude Code) |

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

## Chat wake and hosts

The chat wake auto-reply ([settings.md](settings.md#chat-wake)) reads the same kind of registry from
`ZULIP_REGISTRY_PATH` and uses the same host rules:

- A bot whose row names a `host` and is not stood down is live on that host. No other broker listens for it,
  even if an older row for the same bot is stood down. This holds with or without `BROKER_HOST`, so a
  broker never answers for an agent that moved away.
- With `BROKER_HOST` set, only rows with that `host` count, so legacy rows are ignored.
- With `BROKER_HOST` unset and no `host` in any row, nothing changes.

Chat wake does not apply the schema check above; it keeps its own looser rules for the rows it reads.

## Session runtime

`fleetctl.runtime.SessionRuntime` is the interface for named sessions:

| Call | What it does |
|---|---|
| `has_session(name)` | True if the session exists. A call that times out answers True: a slow multiplexer must never look like a dead session and cause a second copy to start. |
| `spawn(name, command, cwd=None, env=None, scope=None, start_server=True)` | Starts a detached session. `command` is an argv list or a shell string. `env` adds variables, `scope` names a resource slice. Raises `SessionError` and creates nothing on failure. With `start_server=False` the create call itself refuses when the runtime's server is not running and raises `ServerNotRunning`, instead of starting a server. tmux does this with its `-N` flag (tmux 3.2 or later; an older tmux refuses the command, so it still fails closed). |
| `kill(name)` | Stops the session. True if it was stopped. |
| `capture_pane(name, lines=None)` | The pane's text, with `lines` of scrollback when given, or None. |
| `send_keys(name, *keys)` | Sends key names such as `Enter` or `C-c`. |
| `send_literal(name, text, enter=False)` | Types `text` exactly as given, then Enter if asked. |
| `pane_facts(name)` | A `PaneFacts(dead, pid, command, width, height, path)` for the active pane, or None. |
| `server_running()` | True when the runtime's server is up, False when it is down, None when it could not tell. The default (for a runtime with no server) is True. tmux asks with `list-sessions`, which never starts a server. |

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

Callers only ever deal in registry names. The bus turns them into addresses and back.

### Who sent this?

The sender's name comes only from the address the bus server authenticated, never from the message text. A
message that says "I am builder" is just text. The mapping:

1. The address must match `FLEETCTL_BUS_ADDRESS_PATTERN` on `FLEETCTL_BUS_DOMAIN`. With the default pattern
   `{name}-bot@` and domain `chat.example.com`, `builder-bot@chat.example.com` maps to `builder`.
2. The name must be one the registry knows right now. The registry is passed in as a callable and read on
   every lookup.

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

## The supervise loop

`fleetctl/supervise.py` restarts this host's standing sessions when they go missing. Turn it on with
`FLEETCTL_SUPERVISE=1`. It also needs `BROKER_HOST` and `FLEETCTL_REGISTRY_PATH`, since without them the broker
owns no rows. It runs as a thread in the broker, once at startup and then every `FLEETCTL_SUPERVISE_PERIOD_S`.

Each sweep:

1. Reads this host's rows from the registry (keeping the last good copy on a bad read).
2. For ordinary rows without `run_as`, asks the session runtime whether its server is running (each row's own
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
   missing is spawned with its `launch_cmd`, `cwd` and `env`, unless it is waiting out its backoff.

For ordinary rows the only check is whether the session exists. The loop does not read their pane or look for
a heartbeat. Separate-account rows instead use the driver signals described above.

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
- a session server that is not running (only when this host has rows),
- a registry that failed to read,
- a row the runtime refuses (for example a name tmux does not allow).

Each one is sent once, and sent again only after it has cleared. A send that fails is retried after five
minutes. By default escalations go to the broker log at error level. Set `FLEETCTL_SUPERVISE_ESCALATE_TO` to a
name and, with a bus configured ([The bus](#the-bus)), they are also sent to that name as a DM. The name must map
to an address through `FLEETCTL_BUS_ADDRESS_PATTERN` like any registry name, but it does not have to be one of
this host's rows. It stays reachable when the registry is missing or unreadable, so the alert about that failure
still reaches it. This only widens who the supervisor may send to; who the bus accepts messages from is still
checked against the registry alone. A different sink is a subclass of `fleetctl.supervise.Escalation`.

Separate-account launcher failures keep a secret-shaped-text-redacted stderr tail (at most 400 UTF-8 bytes,
flattened to one line) in the spawn warning and `last_error`. Escalation pages keep only the exit summary.
Stdout is discarded and no environment dump is recorded. Stderr is drained with a 64 KiB in-memory capture
limit; larger output is omitted with a marker rather than redacting a cut input that could lose a secret's
prefix. Raw stderr is never written to disk.

### Status file

Set `FLEETCTL_SUPERVISE_STATUS_PATH` and every sweep replaces that file (atomically) with JSON like:

```json
{"updated_at": 1765000000.0, "host": "box-a", "server": "up", "registry_error": "",
 "sessions": {"helper": {"state": "alive", "attempts": 0, "next_retry_at": null, "last_spawn_at": null,
                         "last_error": ""}}}
```

`server` is `up`, `down`, `unknown`, or `not_used` (only separate-account rows). With rows on their own tmux
servers it sums them up (`up` only when every server is up, `down` when any is down) and a `servers` map gives
each server's state, keyed `default` for the configured one and by socket path for the rest. A session's `state` is one of
`alive`, `spawned`, `backoff`, `spawn_failed`, `stood_down`, `error`, `unknown` (driver liveness cannot be
determined, no restart), or `unchecked` (the runtime server was not up, so an ordinary row was not looked at).

### Supervise settings

| Variable | Default | Meaning |
|---|---|---|
| `FLEETCTL_SUPERVISE` | unset (off) | `1`, `true`, `yes` or `on` starts the loop. |
| `FLEETCTL_SUPERVISE_PERIOD_S` | `30` | Seconds between sweeps. At least 1. |
| `FLEETCTL_SUPERVISE_BACKOFF_S` | `30` | Wait after a row's first attempt; doubles with each further attempt. |
| `FLEETCTL_SUPERVISE_BACKOFF_MAX_S` | `900` | The longest wait, and how long a session must stay up to count as stable. |
| `FLEETCTL_SUPERVISE_ESCALATE_AFTER` | `3` | Attempts without becoming stable before a crash loop is escalated. |
| `FLEETCTL_SUPERVISE_ESCALATE_TO` | unset (log only) | Name to DM escalations to over the bus. Without a bus, escalations stay in the log. |
| `FLEETCTL_SUPERVISE_STATUS_PATH` | unset (no file) | JSON status file, replaced every sweep. |
| `FLEETCTL_WATCHDOG` | unset (off) | `1`, `true`, `yes` or `on` sends systemd `READY=1` after the first sweep and `WATCHDOG=1` after every sweep, from the sweep thread only ([Watchdog](#watchdog-systemd)). Needs `FLEETCTL_SUPERVISE` and a `Type=notify` unit. |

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

`Type=notify` needs both `FLEETCTL_SUPERVISE=1` and `FLEETCTL_WATCHDOG=1`. Without them `READY=1` never comes and
systemd gives up on the start after `TimeoutStartSec`. A broker without the control plane keeps the packaged
`Type=simple` unit. `OnFailure=` runs when the unit ends up in the failed state, which with `Restart=always`
means the start limit was hit after repeated watchdog kills or crashes; check your systemd version's
`systemd.unit(5)` for whether it also fires on each automatic restart. A unit that hosts the agents' tmux server
is a separate unit; the broker's unit must not start it.

## Pane classifier and gates

`fleetctl/panes.py` decides whether an agent's pane is safe to type into, and types only fixed text. The clear
driver ([below](#the-clear-driver)) is what uses it.

### States

A `PaneClassifier` reads captured pane text and answers one of:

| State | Meaning |
|---|---|
| `idle` | An empty prompt and nothing running. |
| `busy` | The agent is working (Claude Code: an `esc to interrupt` hint or a spinner line just above the prompt). Text queued in the prompt while busy is still `busy`. |
| `dialog` | A menu or permission prompt is up, so there is no prompt to type into. |
| `unsent` | An idle prompt with text in it that was never sent. |
| `unknown` | Anything else: an empty pane, a shell, a screen the classifier does not recognize. |

`ClaudeCodeClassifier` handles both prompt styles Claude Code draws: the boxed prompt and the newer prompt
between two horizontal rules. It only treats a screen as a dialog when no prompt is showing, since Claude Code
hides the prompt while a dialog is up. So a numbered list in the transcript, or `1. Yes` typed into the prompt,
is never read as a menu. It reads only the bottom of the pane, so transcript text that mentions `esc to
interrupt` does not look busy. The dim `Try "..."` hint in a fresh session's prompt counts as empty.

The prompt text keeps its spaces and line breaks: a prompt holding only spaces or blank lines is `unsent`, not
`idle`. Only the UI's own padding is removed (the marker and its separator space, the continuation indent, the
box border and fill). The boxed prompt pads every line out to its border, so typed trailing spaces cannot be told
from the padding there; its readings are marked inexact, and `deliver` refuses on a boxed prompt.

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
  deadline is a timeout, and `deliver` refuses and pages on it.
- `force_clear(name)` takes the pane out of copy mode and sends the classifier's fixed clear keys until the prompt
  reads empty. If a pass changes nothing, it refuses.
- `deliver(name, text)` is the whole sequence: refuse unless `text` is one of the fixed commands (`/clear` by
  default), leave copy mode, wait for idle, clear unsent text, type the text, check the prompt holds exactly that
  text, then press Enter. If the prompt holds anything else it is cleared and nothing is submitted.

Every refusal calls `page(name, reason)` once and returns a `GateResult(ok=False, state, reason)`. The default
`page` only logs; the caller wires it to the bus or a pager. Reasons never include pane text or the refused input.

Unsent text and copy mode never block an action: they are cleared. A dialog, a busy pane that never goes idle, or
anything unknown always refuses. Nothing read from a pane, a message or the registry is ever typed.

Build one from settings with `fleetctl.panes.pane_gate_from_env(runtime, page=...)`.

### Adding a harness

Subclass `PaneClassifier`: set `harness`, `clear_keys` (keys that are harmless on an empty prompt) and
`process_re`, implement `classify(text)`, and register it in `CLASSIFIERS` in `fleetctl/panes.py`. Add fixture
panes under `tests/fixtures/panes/<harness>/` and their expected states to the test table.

A runtime with a scrollback mode overrides `SessionRuntime.exit_copy_mode`; the tmux runtime cancels copy mode
when `#{pane_in_mode}` is set.

Codex does not infer idle from a captured pane. `ClearDriver.observe(name)` routes Codex rows to the command
socket's `queue` operation. A missing socket, peer-uid mismatch, failed connection, or reply without `busy` is
`unknown`, never idle. A busy driver or queued work is `busy`. The context watcher uses this same per-row
observer, not the global Claude Code classifier. New backends can extend `ClearDriver.handlers` and
`ClearDriver.observers`; context routing accepts a map of harness names to `ContextSource` instances.

## The clear driver

`fleetctl/clear.py` lets an agent ask for its own context to be cleared. The agent sends the control-plane bot a
DM over the bus ([The bus](#the-bus)) whose whole text is `clear-request`, at a point where it is safe to lose its
context. Turn it on with `FLEETCTL_CLEAR=1`. It needs a bus (`FLEETCTL_BUS` and its settings), `BROKER_HOST` and
`FLEETCTL_REGISTRY_PATH`; without a bus it stays off and logs an error.

For each request, in order:

1. The requester is the registry name the bus took from the authenticated sender address. The text must be
   exactly `clear-request` (case and surrounding spaces are ignored). Any other text is logged and ignored, not
   paged, so a chatty DM never turns into a clear.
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

Every refusal along the way pages once: a sender that is not this host's, a stood-down row, a clear already
running, the cooldown, any gate refusal (busy, dialog, wrong process, dead pane, a garbled echo), a clear that is
not confirmed, and a nudge that is not submitted. Pages go to `FLEETCTL_CLEAR_PAGE_TO` over the bus, or to the
broker log when that is unset. They name the agent and the reason and never carry pane text.

Only two strings are ever typed: `/clear` and the configured nudge. Nothing from a message, a pane or the registry
is. Each request runs on its own thread, so a slow pane does not hold up the bus listener.

A different page sink is a subclass of `fleetctl.supervise.Escalation`; a different marker is any callable that
takes the agent name, passed as `marker=` to `ClearDriver`.

### Codex clear requests

For `harness: "codex"`, the same sender, host, stood-down, single-request and cooldown guards apply, but no pane
keys are sent. The driver polls `{"op":"queue"}` until idle, waiting up to `FLEETCTL_IDLE_WAIT_S` for a busy
turn or queue to finish (each peek has 5-second connect/read timeouts). A busy timeout or unknown state refuses
and pages once. This lets an agent send `clear-request` as its last action before ending its turn. Once idle,
it sends exactly:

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

### Clear settings (both harnesses)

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
driver and not retried until the agent's context has gone below its floor again.

A clean tree means `git status --porcelain` in the row's `cwd` prints nothing, untracked files included. A `cwd`
that is not a git work tree, or a `git` that fails or takes longer than 10 seconds, counts as not clean, so that
agent is nudged but never force-cleared.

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

### Context settings

| Variable | Default | Meaning |
|---|---|---|
| `FLEETCTL_CONTEXT` | unset (off) | `1`, `true`, `yes` or `on` starts the context watcher. |
| `FLEETCTL_CONTEXT_FLOORS_PATH` | `context-floors.conf` in the config directory | The floors file. Missing: no agent is watched, and an error is logged once. |
| `FLEETCTL_CONTEXT_PERIOD_S` | `60` | Seconds between sweeps (at least 1). |
| `FLEETCTL_CONTEXT_IDLE_S` | `600` | Seconds an agent above its floor must sit idle, with an unchanged token count, before the force-clear. `0` means the first idle read is enough. |
| `FLEETCTL_CONTEXT_NUDGE` | `Your context is at {tokens} tokens, past your ceiling of {ceiling}. Reach a clean stopping point, save your state, then send clear-request.` | The ceiling DM. `{name}`, `{tokens}`, `{floor}` and `{ceiling}` are filled in. |
| `FLEETCTL_CONTEXT_PANE_REGEX` | the claude-hud status line | The pane source's regex. One that does not compile or has no `used` group keeps the watcher off and logs an error. |

A value that is not a number in range is logged and the default is used.

## Settings

These are the registry and session runtime settings; the bus settings are under [Bus settings](#bus-settings).
All of these have working defaults. They are listed with the rest in [settings.md](settings.md#fleet-control-plane).

| Variable | Default | Meaning |
|---|---|---|
| `BROKER_HOST` | unset | This broker's host name in registry `host` fields. |
| `FLEETCTL_REGISTRY_PATH` | unset | The registry file. |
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

`tests/test_fleetctl.py` covers the registry: host match, rows with no host, a bad file and the last-good copy.
`tests/test_fleetctl_runtime.py` covers command building, the slice refusal, timeout-as-alive and a real tmux
server on a throwaway socket in a temp directory. The tmux cases skip on a host without tmux and never touch the
default tmux server.
`tests/test_fleetctl_bus.py` covers the bus with a fake transport, including a spoofed sender name in the
message body.
`tests/test_fleetctl_supervise.py` covers the supervise loop with a fake runtime: a dead session, a stood-down
row, per-row backoff, a down or silent server, escalation and the status file. One case uses a real tmux on a
throwaway socket to show that a down server is never started.
`tests/test_fleetctl_panes.py` classifies the Claude Code fixture panes in `tests/fixtures/panes/claude-code/`
(idle, busy, dialog, unsent text, and the look-alikes above) and drives the gate against a fake runtime: busy then
idle, never idle, a first idle read at the deadline, a dialog, a clear that does not take, a garbled or
whitespace-altered echo, a multiline clear from every cursor position, and text outside the fixed set.
`tests/test_fleetctl_clear.py` runs the clear driver end to end with a fake bus and a fake Claude Code pane: a
clear with its nudge, unsent text cleared first, a lost Enter on the nudge, the marker, and every refusal (another
host, stood down, cooldown, a clear already running, busy, dialog, wrong process, dead pane, garbled echo, a clear
not confirmed, a nudge never submitted), each paging exactly once, plus the settings and the off-by-default case.
`tests/test_fleetctl_context.py` covers the context watcher: the floors file (default row, bad lines, last good
copy), the claude-hud pane source, below the floor, one nudge at the ceiling, one force-clear when idle with a
clean tree, a busy pane, a dirty tree, the idle clock restarting, a force-clear run through the real clear driver
against a fake pane, the settings and the off-by-default case.
`tests/test_fleetctl_watchdog.py` covers the watchdog: a sweep that stalls stops the pings and they resume when
it returns, readiness goes out once, `SdNotify` against a real datagram socket, the settings, and the refusal to
run inside the supervised tmux server.

The clear and context suites also exercise Codex with `tests/fixtures/codex_socket.py` (a same-uid fake Unix
socket server) and `tests/fixtures/codex-status.json`: exact reset requests, busy and plugin-dispatch refusal,
peer credentials, pointer sockets, boot confirmation, thread-change recovery, separate-nudge fallback, unknown
and stale context, optional pane percent, mixed harness rows and a force-clear through the real dispatch path.
The supervise suite includes resurrection and stood-down cases for a Codex row. These are protocol fakes, not
live Codex integration; prove that separately on a canary before enabling a deployment.

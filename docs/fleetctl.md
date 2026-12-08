# Fleet control plane (fleetctl)

`fleetctl/` is the start of a control plane for long-lived agent sessions: agents that run in a terminal
multiplexer for hours or days, rather than the broker's one-ticket workers. It is off by default: with no
fleetctl settings, the broker behaves exactly as it does without the package. Nothing in the broker builds or
calls the session runtime yet, so installing this code changes nothing until a later piece (such as a supervise
loop) is enabled in config.

Each part is a small interface with one shipped implementation, so a site can swap it out. This page covers the
session registry and its per-host filter, the session runtime, and the message bus.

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

Other keys are kept as they are. One bad row fails the whole read: the broker logs the row number and field
and keeps using the last good copy. If the very first read fails, it has no sessions.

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
| `spawn(name, command, cwd=None, env=None, scope=None)` | Starts a detached session. `command` is an argv list or a shell string. `env` adds variables, `scope` names a resource slice. Raises `SessionError` and creates nothing on failure. |
| `kill(name)` | Stops the session. True if it was stopped. |
| `capture_pane(name, lines=None)` | The pane's text, with `lines` of scrollback when given, or None. |
| `send_keys(name, *keys)` | Sends key names such as `Enter` or `C-c`. |
| `send_literal(name, text, enter=False)` | Types `text` exactly as given, then Enter if asked. |
| `pane_facts(name)` | A `PaneFacts(dead, pid, command, width, height, path)` for the active pane, or None. |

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

## Settings

These are the registry and session runtime settings; the bus settings are under [Bus settings](#bus-settings).
All of these have working defaults. They are listed with the rest in [settings.md](settings.md#fleet-control-plane).

| Variable | Default | Meaning |
|---|---|---|
| `BROKER_HOST` | unset | This broker's host name in registry `host` fields. |
| `FLEETCTL_REGISTRY_PATH` | unset | The registry file. |
| `FLEETCTL_SESSION_RUNTIME` | `tmux` | Which session runtime to build. |
| `FLEETCTL_TMUX_SOCKET` | unset (tmux's default server) | tmux socket name, or a path when it has a `/`. |
| `FLEETCTL_TMUX_TIMEOUT_S` | `5` | Seconds per runtime call. |
| `FLEETCTL_SCOPE_CMD` | `systemd-run --user --scope --quiet --slice={slice} --` | The slice wrapper. |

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

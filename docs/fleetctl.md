# Fleet control plane (fleetctl)

`fleetctl/` is the start of a control plane for long-lived agent sessions: agents that run in a terminal
multiplexer for hours or days, rather than the broker's one-ticket workers. It is off by default. Nothing in the
broker builds or calls it yet, so installing this code changes nothing until a later piece (such as a supervise
loop) is enabled in config.

Each part is a small interface with one shipped implementation, so a site can swap it out.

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

## Settings

All settings have working defaults. They are listed with the rest in [settings.md](settings.md#fleet-control-plane).

| Variable | Default |
|---|---|
| `FLEETCTL_SESSION_RUNTIME` | `tmux` |
| `FLEETCTL_TMUX_SOCKET` | unset (tmux's default server) |
| `FLEETCTL_TMUX_TIMEOUT_S` | `5` |
| `FLEETCTL_SCOPE_CMD` | `systemd-run --user --scope --quiet --slice={slice} --` |

A site that keeps its agents on their own tmux server and in per-agent slices might set, in `config/site.conf`:

```sh
FLEETCTL_TMUX_SOCKET=fleet
FLEETCTL_TMUX_TIMEOUT_S=10
```

## Tests

`tests/test_fleetctl_runtime.py` covers command building, the slice refusal, timeout-as-alive and a real tmux
server on a throwaway socket in a temp directory. The tmux cases skip on a host without tmux and never touch the
default tmux server.

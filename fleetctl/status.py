"""fleetctl/status.py: the control plane's state for monitors, as plain dicts for `GET /health` and
`GET /fleetctl/status`.

It only reads what the running parts already hold in memory (Supervisor.status(), ContextWatcher.status(),
ClearDriver.results). It never sweeps, reads the registry file or asks a session server, so a request answers at once
even while a sweep hangs.

Both functions take the parts as app.py holds them, None for one that is off, and return None when all are off.

Error texts are left out: `last_error`, a context row's `error`, the registry error and a clear's refusal reason can
hold a launcher's output or a path. Entries are built from named fields, never copied whole, so a field added to a
part's status later stays private until it is named here. Where an error matters, the answer is true or false.
"""
import collections
import time


def summary(supervisor=None, clear=None, context=None, now=None):
    """{"supervise": sweep or None, "context": sweep or None, "clear": bool}. A sweep has `last_sweep_age_s` (None
    before the first sweep has finished), `registry_error` (bool) and `states` (state -> number of agents)."""
    if supervisor is None and clear is None and context is None:
        return None
    now = time.time() if now is None else now
    return {"supervise": _sweep(supervisor, "sessions", now), "context": _sweep(context, "agents", now),
            "clear": clear is not None}


def detail(supervisor=None, clear=None, context=None, now=None):
    """The summary plus `agents`: name -> one entry, always with the same keys, None for what is not known. The names
    are those of the last sweeps. With only the clear driver on there is no sweep, so they are the agents that asked
    for a clear."""
    out = summary(supervisor, clear, context, now)
    if out is None:
        return None
    sessions = supervisor.status().get("sessions", {}) if supervisor is not None else {}
    contexts = context.status().get("agents", {}) if context is not None else {}
    results = dict(clear.results) if clear is not None else {}      # a copy: clears finish on their own threads
    if supervisor is None and context is None:
        names = set(results)
    else:
        names = set(sessions) | set(contexts)
    out["agents"] = {name: _agent(sessions.get(name, {}), contexts.get(name, {}), results.get(name))
                     for name in sorted(names)}
    return out


def _sweep(part, rows_key, now):
    if part is None:
        return None
    status = part.status()
    at = status.get("updated_at")
    return {"last_sweep_age_s": None if at is None else round(max(now - at, 0.0), 1),
            "registry_error": bool(getattr(part.loader, "error", "")),
            "states": dict(collections.Counter(row["state"] for row in status.get(rows_key, {}).values()))}


def _agent(session, context, result):
    return {"state": session.get("state"), "pane_state": session.get("pane_state"),
            "attempts": session.get("attempts"),
            "context_state": context.get("state"), "tokens": context.get("tokens"),
            "floor": context.get("floor"), "ceiling": context.get("ceiling"),
            "last_clear_ok": None if result is None else result.ok}

"""launch_check.py: are the files a row's launch needs there, and would its worker see them in the sandbox?

Two callers, one text: log_startup() writes one line per problem when the broker starts, and refuse() stops a launch
of that row with the same words (CCAdapter._one_turn, before any harness). Other rows keep working, and a fixed file
counts from the next launch. With WORKER_SANDBOX=off nothing is checked.

Looked at: the harness binary, the Codex login, the hooks and skills folders, the MCP config files, and the paths an
MCP server's own entry names. An MCP config may lie in a hidden folder, because sandbox.wrap() copies it. A path in a
server's `args` or `env` counts only if it exists and would be hidden: the broker cannot know what a missing one is
for, and a value that is no path may be a secret, so it is never repeated.
"""
import json
import logging
import os
import shutil
import time

import inbox_accounts
import sandbox

log = logging.getLogger("eph-broker.launch-check")

_HOOKS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks")
# Capabilities that work in a worktree cut for the run. Every other one works in the row's own live checkout.
_CUT = ("read", "write", "code", "general", "mr-review")


def _config_files(route, account=None):
    """[(setting, path)] of the MCP config files a Claude Code launch passes. No account: those of every account."""
    capability = getattr(route, "capability", "read")
    if getattr(route, "mail_event_only", False):
        return []                                   # an inline, empty config
    if capability in ("inbox", "inbox-chat"):
        accounts = [account] if account and capability == "inbox" else sorted(inbox_accounts.gmail_accounts())
        return [("INBOX_MCP_CONFIG_DIR", os.path.join(route.mcp_config_dir, a + ".json")) for a in accounts]
    if capability == "code":
        return [("CODE_BROWSER_MCP_CONFIG", route.browser_mcp_config)] if route.browser_mcp_config else []
    if capability in _CUT and capability != "general":
        return []
    own = route.domain.upper().replace("-", "_") + "_MCP_CONFIG"    # a row without one uses the general row's
    return [(own if own in os.environ else "GENERAL_MCP_CONFIG", route.mcp_config_path)]


def _in_hidden_folder(path):
    path = os.path.realpath(path)
    parent = next((p for p in (*sandbox.hidden_paths(), "/tmp") if sandbox._under(path, [p])), None)
    return parent and f"is in {parent}, which the sandbox hides; move it out"


def _server_problems(setting, config, row, cwd, gitdir, listings=None):
    """[(setting, path, why)] for one MCP config file and what its servers name."""
    try:
        with open(config, encoding="utf-8") as f:
            servers = json.load(f)["mcpServers"]
        servers = [s for s in servers.values() if s.get("command")]
    except OSError as e:
        return [(setting, config, f"cannot be read ({e.strerror})")]
    except (ValueError, KeyError, TypeError, AttributeError):
        return [(setting, config, "is not a JSON file with an mcpServers object")]
    files, folders = sandbox.mcp_server_paths(row, [p for p in (cwd, gitdir) if p])
    shown = [*files, *folders, *([os.path.realpath(cwd)] if cwd else [])]
    problems, masks = [], None
    for server in servers:
        env = server.get("env") if isinstance(server.get("env"), dict) else {}
        args = server.get("args") if isinstance(server.get("args"), list) else []
        for name, value in (("command", server["command"]), *(("args", a) for a in args), *env.items()):
            if not isinstance(value, str) or not os.path.isabs(value):
                continue
            path, name = os.path.realpath(value), f"{name} in {config}"
            if not os.path.exists(path):
                if name.startswith("command "):
                    problems.append((name, value, "does not exist"))
                continue
            why = None if path != "/" and sandbox._under(path, shown) else _in_hidden_folder(path)
            if not why and path != "/":
                if masks is None:                   # searches the home directory, so only when a server names a path
                    masks = sandbox._secret_masks(cwd and os.path.realpath(cwd), gitdir, None, folders, files, (),
                                                  listings=listings)
                if sandbox._under(path, masks):
                    why = ("is on the secret-file list, so the sandbox hides it; add it to "
                           f"{sandbox.MCP_SERVER_PATHS} for this row")
                    try:                            # would a launch with it added start?
                        sandbox._secret_masks(cwd and os.path.realpath(cwd), gitdir, None, folders, [*files, path], (),
                                              listings=listings)
                    except sandbox.SandboxError as e:
                        why = (f"is hidden: {e}. If it is on the secret-file list, then also add it to "
                               f"{sandbox.MCP_SERVER_PATHS} for this row")
            if why:
                problems.append((name, value, why))
    return problems


def problems(route, binary, account=None, cwd=None, gitdir=None, listings=None):
    """One line for each thing that would stop this row's launches in the sandbox, naming row, setting and path.

    `binary`: the harness command. At startup there is no account and no cwd yet: every account counts, and a row
    that works in a live checkout has its own repo as cwd.
    """
    harness = getattr(route, "adapter", "cc")
    row = route.row_key
    found = []
    try:
        real = shutil.which(binary) if binary else None
        named = {"cc": "claude command", "codex": "CODEX_BIN", "hermes": "HERMES_BIN"}[harness]
        why = _in_hidden_folder(real) if real else "is not an executable file"
        found.append((named, real or binary, why))
        if harness == "codex":
            auth = os.path.expanduser(os.getenv("CODEX_AUTH_FILE", "").strip())
            found.append(("CODEX_AUTH_FILE", auth or "(unset)",
                          _in_hidden_folder(auth) if os.path.isfile(auth) else "is not an existing file"))
        found.append(("the broker's hooks folder", _HOOKS, _in_hidden_folder(_HOOKS)))
        if harness == "cc":
            from .cc import _wiki_skills_plugin_dir         # lazy: cc.py imports this module
            skills = _wiki_skills_plugin_dir()
            if skills:
                found.append(("EPH_WIKI_SKILLS_DIR", skills, _in_hidden_folder(skills)))
            if cwd is None and route.capability not in _CUT:
                cwd = route.repo or None
            for setting, path in _config_files(route, account):
                found += _server_problems(setting, path, row, cwd, gitdir, listings)
    except sandbox.SandboxError as e:                       # its text names the setting and the path
        found.append((None, None, str(e)))
    return list(dict.fromkeys(f"row {row}: " + (f"{setting}: {path} {why}" if setting else why)
                              for setting, path, why in found if why))


def refuse(route, binary, **launch):
    """Raise SandboxError with the row's problems, if there are any."""
    if sandbox.check() is None:
        return
    found = problems(route, binary, **launch)
    if found:
        raise sandbox.SandboxError("; ".join(found))


def log_startup(rows, binary):
    """One error line per problem of every enabled row. `rows`: Router.rows, which has only enabled ones.
    `binary`: harness name -> command. Never raises. It runs before the HTTP listener opens, so its time is logged,
    and the rows share one reading of the directories searched. A launch never uses that one: it reads them again."""
    try:
        if sandbox.check() is None:
            return
        started, listings = time.monotonic(), {}
        templates = {id(route): route for *_, route in rows}.values()           # one row can have several triggers
        routes = [r.effective_template() for r in templates if r.domain != "tfa"]   # that row starts no worker here
        lines = [line for route in routes for line in problems(route, binary(route.adapter), listings=listings)]
        try:
            known = {r.row_key for r in routes}
            unknown = set(sandbox.mcp_server_rows()) - known - ({"code"} if "code/issue" in known else set())
            lines += [f"row {name}: {sandbox.MCP_SERVER_PATHS}: no enabled row has this name" for name in unknown]
        except sandbox.SandboxError as e:
            lines.append(str(e))
        for line in dict.fromkeys(lines):
            log.error("sandbox: %s", line)
        log.info("sandbox: startup check of %d rows took %.1f s, %d directories searched", len(routes),
                 time.monotonic() - started, len(listings))
    except Exception:                                       # a failed check must not keep the broker down
        log.exception("sandbox: the check of the rows' files failed")

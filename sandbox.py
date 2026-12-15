"""Bubblewrap worker boundary. Knobs are operator-owned, never taken from a ticket.

The root is readable, not writable; secrets are overmounted and /proc belongs to a
new PID namespace. Network access is deliberately unchanged. See docs/security.md.
"""
import os
import shutil


class SandboxError(OSError):
    """Invalid sandbox configuration: refuse startup/launch, never fall back to off."""


def check(*, required=False):
    """Validate at startup and every launch. A required boundary cannot opt out."""
    mode = os.getenv("WORKER_SANDBOX", "bwrap").strip().lower()
    if mode == "off" and not required:
        return None
    if mode not in ("bwrap", "off"):
        raise SandboxError("WORKER_SANDBOX must be bwrap or off")
    binary = shutil.which("bwrap")
    if not binary:
        if required:
            raise SandboxError("required sandbox needs bubblewrap; refusing an unwrapped launch")
        raise SandboxError("WORKER_SANDBOX=bwrap requires bubblewrap; refusing to start "
                           "(WORKER_SANDBOX=off explicitly disables isolation)")
    return os.path.abspath(binary)      # Popen changes cwd; never re-resolve a relative PATH hit in the worktree


def _path(value):
    value = os.path.expanduser(os.fspath(value))
    if not os.path.isabs(value):
        raise SandboxError("sandbox paths must be absolute")
    value = os.path.realpath(value)
    if value == "/":
        raise SandboxError("sandbox path must not be the filesystem root")
    return value


def _paths(knob):
    return [_path(p) for p in os.getenv(knob, "").split(os.pathsep) if p]


def mcp_ssh_config(home):
    """The managed launcher's config, from broker-owned settings, never a ticket."""
    config = os.path.expanduser(os.getenv("WORKER_MCP_SSH_CONFIG", os.path.join(home, ".ssh", "config")))
    _path(config)                        # validate, retaining the original path for ssh -F
    return config


def _mcp_files(config):
    import site_env

    secrets = {_path(site_env.SITE_ENV), _path(site_env.BROKER_CONFIG)}
    directory = os.path.dirname(config)
    defaults = os.pathsep.join(os.path.join(directory, name) for name in
                               ("known_hosts", "id_ed25519", "id_rsa"))
    files = [config]
    for knob, default in (("WORKER_MCP_SSH_FILES", defaults),
                          ("WORKER_MCP_RESOLVER_FILES",
                           "/etc/resolv.conf:/etc/hosts:/etc/nsswitch.conf")):
        files.extend(p for p in os.getenv(knob, default).split(os.pathsep) if p)
    for original in dict.fromkeys(files):
        original = os.path.expanduser(original)
        path = _path(original)
        if path in secrets:
            raise SandboxError("MCP SSH binds must not include broker configuration")
        # Do not let a convenience bind expose an env file (including a symlink to one),
        # directory of credentials, or the old broker's multiplexing socket.
        for name in (original, path):
            if any(part == ".env" or (part.startswith(".") and part.endswith("-env"))
                   for part in name.split(os.sep)):
                raise SandboxError("MCP SSH binds must not include secret env files")
            if name == "/proc" or name.startswith("/proc/") or name == "/dev" or name.startswith("/dev/"):
                raise SandboxError("MCP SSH files must not be under /proc or /dev")
        if not os.path.exists(path):
            continue                    # optional default identities/config may not exist
        if not os.path.isfile(path):
            raise SandboxError("MCP SSH binds must be individual regular files")
        # Outside the private /tmp, bind onto the resolved destination, never a
        # host symlink (bwrap refuses those). Inside /tmp the configured name is
        # fresh: restore the resolved file there, not the host's symlink chain.
        target = original if original.startswith("/tmp/") else path
        yield path, target


def gitdir(worktree):
    """Snapshot the common git dir BEFORE a worker runs; never execute repo config.

    Call only on the freshly broker-created worktree, not again on a resumed turn:
    a worker can rewrite its .git pointer. Non-git live working directories have no
    extra writable git mount.
    """
    if not worktree:
        return None
    dotgit = os.path.join(worktree, ".git")
    if os.path.islink(dotgit):
        raise SandboxError("refusing a symlink .git")
    if os.path.isdir(dotgit):
        return _path(dotgit)
    try:
        with open(dotgit, encoding="utf-8") as f:
            pointer = f.read().strip()
    except FileNotFoundError:
        return None
    if not pointer.startswith("gitdir: "):
        raise SandboxError("invalid worktree .git pointer")
    directory = os.path.realpath(os.path.join(worktree, pointer[len("gitdir: "):]))
    try:
        with open(os.path.join(directory, "commondir"), encoding="utf-8") as f:
            common = f.read().strip()
    except FileNotFoundError:
        return _path(directory)
    return _path(os.path.join(directory, common))


def hidden_paths():
    """Shared secret masks for launch and broker-side executable validation, including symlink targets."""
    import site_env

    hidden = [os.path.expanduser("~/.git-credentials"), os.path.expanduser("~/.config/eph-broker"),
              "/etc/eph-broker",
              os.path.dirname(site_env.SITE_ENV), os.path.dirname(site_env.BROKER_CONFIG),
              site_env.SITE_ENV, site_env.BROKER_CONFIG,
              *_paths("WORKER_SANDBOX_HIDE")]
    return sorted(set(_path(p) for p in hidden), key=lambda p: (p.count("/"), p))


def check_readonly_paths(paths):
    """Refuse required read-only binds that the final secret masks would hide.

    Includes operator EXTRA_RO binds. Never restore a bind after a secret mask.
    """
    hidden = hidden_paths()
    for path in [*(_path(p) for p in paths), *_paths("WORKER_SANDBOX_EXTRA_RO")]:
        if any(path == parent or path.startswith(parent + os.sep) for parent in hidden):
            raise SandboxError("read-only path resolves under a hidden path; "
                               "check EPH_WRITE_GRANT_DIR and sandbox read-only paths")


def wrap(argv, worktree, base_repo_gitdir, *, writable_paths=(), readonly_paths=(),
         ssh_config=None, ssh_control_dir=None, masked=(), exposed=(), syslog=False, required=False):
    """Return a launch argv (off: an unchanged copy), without mutating the host.

    writable_paths/readonly_paths are broker-created per-worker runtime state,
    not arbitrary operator/ticket grants. EXTRA_RO/HIDE are colon-separated paths.
    Hides always win, including over a worktree or an EXTRA_RO entry. Files are
    masked by /dev/null (tmpfs mounts require directories); directories by tmpfs.
    ssh_config marks an MCP bridge grant. ssh_control_dir is broker-created,
    per-run state, omitted when multiplexing is unavailable. Only individual
    SSH/resolver files are restored read-only. `masked` paths are hidden from this
    launch only; `exposed` are broker-created dirs bound back writable inside them.
    `syslog` restores /dev/log for broker-side write wrappers only, never workers.
    `required` enforces the boundary even when WORKER_SANDBOX is off.
    """
    binary = check(required=required)
    if binary is None:
        return list(argv)
    out = [binary, "--die-with-parent", "--new-session", "--unshare-user", "--unshare-pid",
           "--cap-drop", "ALL", "--ro-bind", "/", "/", "--tmpfs", "/tmp"]
    for path in dict.fromkeys(_path(p) for p in (worktree, base_repo_gitdir, *writable_paths,
                                               ssh_control_dir) if p):
        if path == "/proc" or path.startswith("/proc/") or path == "/dev" or path.startswith("/dev/"):
            raise SandboxError("runtime paths must not be under /proc or /dev")
        out += ["--bind", path, path]
    for path in [*(_path(p) for p in readonly_paths), *_paths("WORKER_SANDBOX_EXTRA_RO")]:
        out += ["--ro-bind", path, path]
    mcp_binds = []
    if ssh_config:
        for source, target in _mcp_files(ssh_config):
            if target.startswith("/tmp/"):
                out += ["--dir", os.path.dirname(target)]
            out += ["--ro-bind", source, target]
            mcp_binds.append((source, target))
    # Mount these AFTER any configured bind so EXTRA_RO cannot restore host /proc.
    out += ["--dev", "/dev", "--proc", "/proc"]
    if syslog:
        out += ["--symlink", "/run/systemd/journal/dev-log", "/dev/log"]
    for path in (_path(p) for p in masked):
        if os.path.isdir(path):
            out += ["--tmpfs", path]
        elif os.path.exists(path):
            out += ["--ro-bind", "/dev/null", path]
    for path in (_path(p) for p in exposed):     # before the secret hides below, which still win
        out += ["--bind", path, path]
    # Resolve the files too: a file symlink can escape its hidden parent directory.
    # The parents mask the original locations; realpath masks targets exposed by the readable root.
    covered = []
    hidden = hidden_paths()
    for path in hidden:
        if any(path.startswith(parent + "/") for parent in covered):
            continue
        if not os.path.exists(path):    # absent secrets need no mount; no host placeholders are created
            continue
        if os.path.isdir(path):
            out += ["--tmpfs", path]
            covered.append(path)
        else:
            out += ["--ro-bind", "/dev/null", path]
    # A restored /tmp name is now a separate bind, not a symlink to the source.
    # Mask it too when the resolved source is hidden, including by a parent hide.
    for source, target in mcp_binds:
        if source != target and any(source == path or source.startswith(path + "/") for path in hidden):
            out += ["--ro-bind", "/dev/null", target]
    return [*out, "--", *argv]

"""Bubblewrap worker boundary. Knobs are operator-owned, never taken from a ticket.

The root is readable, not writable; secrets are overmounted and /proc belongs to a
new PID namespace. Network access is deliberately unchanged. See docs/security.md.
"""
import fnmatch
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

# What a commit, merge, cherry-pick or stash writes in the shared git directory. Data only: nothing here is run.
_GIT_WRITABLE = ("objects", "refs", "logs", "reftable", "lfs", "rr-cache")
# What git reads as configuration or runs, and the pointer files that say where to look for it.
_GIT_PROTECTED = ("config", "config.worktree", "hooks", "info", "gitdir", "commondir", "worktrees")
# A locked entry without a checkout. `git worktree prune` deletes an empty worktrees directory, and its mount with
# it, but it keeps a locked entry. Every other git command skips one that has no gitdir file.
_GIT_KEEP = "eph-broker-keep"
# What a later Claude Code session of the same user loads or runs. The rest of ~/.claude is login and session state.
_CLAUDE_FILES = ("settings.json", "settings.local.json")
_CLAUDE_DIRS = ("hooks", "plugins", "skills", "agents", "commands")
_SECRET_DEPTH = 4      # directory levels searched below each root for secret-named files, on every launch
_SEARCH_THREADS = 16   # threads that read directories for it once the disk turns out to be slow
_SEARCH_PATIENCE = 0.02     # seconds one search waits for the disk before it uses them
# Worker setting -> the one that replaces it for a write relay (adapters/codex_write.py). Unset: the worker's counts.
_RELAY_KNOBS = {"WORKER_SANDBOX_HIDE": "EPH_WRITE_RELAY_HIDE",
                "WORKER_SANDBOX_SECRET_ROOTS": "EPH_WRITE_RELAY_SECRET_ROOTS",
                "WORKER_MCP_SSH_CONFIG": "EPH_WRITE_RELAY_SSH_CONFIG",
                "WORKER_MCP_SSH_FILES": "EPH_WRITE_RELAY_SSH_FILES"}
RELAY_VISIBLE = "EPH_WRITE_RELAY_VISIBLE"        # files a write relay may read despite their name (relay_visible_files)
MCP_SERVER_PATHS = "WORKER_MCP_SERVER_PATHS"     # row -> what its MCP servers may read and write (mcp_server_paths)
# Resolved paths of the checkouts worktree.py has cut and not removed yet. The secret search stays out of them: they
# come and go while it runs, and a mask on a path that is gone fails the launch.
checkouts = set()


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


def _setting(knob, relay=False, default=""):
    """(name, value) of the setting that counts. A write relay's own knob wins as soon as it is set, even if empty."""
    name = _RELAY_KNOBS.get(knob, knob) if relay else knob
    if name not in os.environ:
        name = knob
    return name, os.getenv(name, default)


def _named_path(name, value):
    """_path(), with the setting's name in the refusal."""
    try:
        return _path(value)
    except SandboxError as e:
        raise SandboxError(f"{name}: {e}") from None


def _paths(knob, relay=False):
    name, value = _setting(knob, relay)
    return [_named_path(name, p) for p in value.split(os.pathsep) if p]


def mcp_ssh_config(home, relay=False):
    """The managed launcher's config, from broker-owned settings, never a ticket."""
    name, config = _setting("WORKER_MCP_SSH_CONFIG", relay, os.path.join(home, ".ssh", "config"))
    if not config and name != "WORKER_MCP_SSH_CONFIG":
        return os.devnull                # the relay's own knob is empty: ssh runs without a config file
    config = os.path.expanduser(config)
    _named_path(name, config)            # validate, retaining the original path for ssh -F
    return config


def relay_ssh_configured():
    """Did the operator give write relays SSH files of their own?"""
    return any(_setting(knob, relay=True)[0] != knob for knob in ("WORKER_MCP_SSH_CONFIG", "WORKER_MCP_SSH_FILES"))


def _under(path, parents):
    return any(path == parent or path.startswith(parent.rstrip("/") + "/") for parent in parents)


def _create(path, content="", mode=0o666):
    """Create a missing file, mode under the umask; one that exists is left as it is."""
    try:
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode), "w", encoding="utf-8") as f:
            f.write(content)
    except FileExistsError:
        pass


def _mcp_files(config, masks=(), relay=False):
    """(source, target) binds. `masks`: secret directories hidden before these binds, such as ~/.ssh."""
    import site_env

    secrets = {_path(site_env.SITE_ENV), _path(site_env.BROKER_CONFIG), _path(site_env.SAVED.path)}
    directory = os.path.dirname(config)
    files = {config: _setting("WORKER_MCP_SSH_CONFIG", relay)[0]}
    defaults = os.pathsep.join(os.path.join(directory, name) for name in
                               ("known_hosts", "id_ed25519", "id_rsa"))
    if relay and config == os.devnull:      # mcp_ssh_config(): no config, so nothing lies beside it either
        files, defaults = {}, ""
    for knob, default in (("WORKER_MCP_SSH_FILES", defaults),
                          ("WORKER_MCP_RESOLVER_FILES",
                           "/etc/resolv.conf:/etc/hosts:/etc/nsswitch.conf")):
        knob, value = _setting(knob, relay, default)
        for p in value.split(os.pathsep):
            if p:
                files.setdefault(p, knob)
    for original, knob in files.items():
        original = os.path.expanduser(original)
        path = _named_path(knob, original)
        if path in secrets:
            raise SandboxError(f"{knob}: MCP SSH binds must not include broker configuration")
        # Do not let a convenience bind expose an env file (including a symlink to one),
        # directory of credentials, or the old broker's multiplexing socket.
        for name in (original, path):
            if any(part == ".env" or (part.startswith(".") and part.endswith("-env"))
                   for part in name.split(os.sep)):
                raise SandboxError(f"{knob}: MCP SSH binds must not include secret env files")
            if name == "/proc" or name.startswith("/proc/") or name == "/dev" or name.startswith("/dev/"):
                raise SandboxError(f"{knob}: MCP SSH files must not be under /proc or /dev")
        if not os.path.exists(path):
            continue                    # optional default identities/config may not exist
        if not os.path.isfile(path):
            raise SandboxError(f"{knob}: MCP SSH binds must be individual regular files")
        # Outside the private /tmp, bind onto the resolved destination, never a
        # host symlink (bwrap refuses those). Inside /tmp the configured name is
        # fresh: restore the resolved file there, not the host's symlink chain.
        # A symlink inside a masked directory is gone too, so its own name gets the file back.
        name = os.path.join(os.path.realpath(os.path.dirname(original)), os.path.basename(original))
        target = original if original.startswith("/tmp/") else name if _under(name, masks) else path
        yield path, target
        if target != path and _under(path, masks):
            yield path, path                    # the config may name it by its real path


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


def _submodules(directory):
    """The submodule git directories below <directory>/modules. A submodule's name may contain slashes."""
    pending, found = [os.path.join(directory, "modules")], []
    while pending:
        parent = pending.pop()
        if os.path.islink(parent) or not os.path.isdir(parent):
            continue
        for name in sorted(os.listdir(parent)):
            path = os.path.join(parent, name)
            if os.path.islink(path):
                continue                        # stays read-only with its parent
            (found if os.path.isfile(os.path.join(path, "HEAD")) else pending).append(path)
    return found


def _prepare_live(directory):
    """Create what _git_mounts() protects in a git directory whose top stays writable, and in its submodules."""
    for name in ("hooks", "info", "modules", "worktrees"):
        if not os.path.lexists(os.path.join(directory, name)):
            os.makedirs(os.path.join(directory, name), exist_ok=True)
    _create(os.path.join(directory, "config.worktree"))
    if not os.path.islink(os.path.join(directory, "worktrees")):
        keep = os.path.join(directory, "worktrees", _GIT_KEEP)
        os.makedirs(keep, exist_ok=True)
        _create(os.path.join(keep, "locked"), "keeps this directory, see sandbox.py in eph-broker\n")
    for path in _submodules(directory):
        _prepare_live(path)


def prepare_git(worktree):
    """(common, own) git directories for wrap(); `own` is None unless this is a linked worktree.

    Same rule as gitdir(): call it before the worker's first turn, never again. It creates the missing files
    _git_mounts() needs a mount point for. All are valid empty: git treats them as if they were absent.
    """
    common = gitdir(worktree)
    if common is None:
        return None, None
    dotgit = os.path.join(worktree, ".git")
    if not os.path.isdir(dotgit):
        with open(dotgit, encoding="utf-8") as f:
            own = _path(os.path.join(worktree, f.read().strip()[len("gitdir: "):]))
        if own == common:
            raise SandboxError(f"{worktree} is a submodule or a --separate-git-dir checkout: its .git file points to "
                               f"{own}, and the sandbox cannot protect that layout. Use a normal clone, or a "
                               "worktree of one")
        _create(os.path.join(common, "packed-refs"))
        _create(os.path.join(own, "config.worktree"))
        return common, own
    _prepare_live(common)
    return common, None


def _hooks_path_set(directory):
    """Does this git directory's own config set core.hooksPath? Reads one file and runs nothing from it."""
    result = subprocess.run(["git", "config", "--file", os.path.join(directory, "config"), "--get", "core.hooksPath"],
                            capture_output=True, text=True, timeout=10)
    return result.returncode == 0 and bool(result.stdout.strip())


def _git_mounts(worktree, common, own):
    """Let git commit in the worktree without letting the worker change what the broker's git later runs.

    For a linked worktree the shared directory becomes a private tmpfs with the real entries mounted into it:
    _GIT_WRITABLE and the worktree's own directory writable, all others read-only. A read-only bind over `config`
    in a writable directory would not hold: the kernel drops it from running sandboxes as soon as somebody on the
    host replaces the file, which every `git config` does, and a file that does not exist yet cannot be bound.
    New files in the tmpfs (packed-refs.lock) let git work and never reach the host.
    """
    pointer = os.path.join(worktree, ".git") if worktree else None
    linked = bool(pointer) and os.path.isfile(pointer) and not os.path.islink(pointer)
    out = []

    def protect(directory):
        for name in _GIT_PROTECTED:
            path = os.path.join(directory, name)
            if os.path.islink(path):            # cannot be mounted over, only replaced by the worker
                if name == "hooks" and _hooks_path_set(directory):
                    continue                    # git never looks at it, and the config saying so is read-only
                raise SandboxError(f"{path} is a symlink, which the sandbox cannot protect" + (
                    "; set core.hooksPath in that checkout to the directory it points to" if name == "hooks" else ""))
            if os.path.exists(path):
                out.extend(("--ro-bind", path, path))

    def live(directory):
        """Git replaces index and HEAD in the top directory, so that has to stay writable."""
        if os.path.lexists(os.path.join(directory, "commondir")):
            raise SandboxError(f"refusing a standalone git directory with a commondir file: {directory}")
        out.extend(("--bind", directory, directory))
        protect(directory)
        modules = os.path.join(directory, "modules")
        if os.path.islink(modules):
            raise SandboxError(f"{modules} is a symlink, which the sandbox cannot protect")
        if os.path.isdir(modules):
            # Read-only first: a worker could otherwise rename a submodule's directory, with the mounts inside it,
            # and put its own in that place. A directory that is itself a mount cannot be renamed.
            out.extend(("--ro-bind", modules, modules))
            for path in _submodules(directory):
                live(path)

    if common and not own:
        if linked:
            raise SandboxError("a linked worktree needs its git directories from before its first turn")
        live(common)
    elif common:
        if os.path.dirname(own) != os.path.join(common, "worktrees"):
            raise SandboxError("the worktree's git directory is not below the shared one")
        packed = os.path.join(common, "packed-refs")
        if os.path.islink(packed) or not os.path.isfile(packed):
            # With no mount there, `git pack-refs` would write the tmpfs and then delete the host's loose refs.
            raise SandboxError("the shared git directory has no regular packed-refs file")
        out += ["--tmpfs", common]
        for name in sorted(os.listdir(common)):
            path = os.path.join(common, name)
            if os.path.islink(path):
                out += ["--symlink", os.readlink(path), path]
            elif name.endswith(".lock") or not (os.path.isdir(path) or os.path.isfile(path)):
                continue                        # another git's lock, or a socket
            elif name in _GIT_WRITABLE:
                out += ["--bind", path, path]
            else:                               # -try: a git on the host may remove a short-lived file meanwhile
                out += ["--ro-bind" if path == packed else "--ro-bind-try", path, path]
        out += ["--bind", own, own]
        protect(own)
    if linked:
        out += ["--ro-bind", pointer, pointer]
    return out


def claude_config():
    """The parts of ~/.claude to bind read-only over its writable bind. Creates the missing ones, empty.

    A missing settings.json cannot be protected by a mount, and a worker could write one with hooks that the
    user's next session runs. A symlink cannot be mounted over either, only replaced by the worker: refuse it.
    """
    directory = os.path.realpath(os.path.expanduser("~/.claude"))
    if check() is None or not os.path.isdir(directory):
        return ()
    paths = []
    for name in (*_CLAUDE_FILES, *_CLAUDE_DIRS):
        path = os.path.join(directory, name)
        if os.path.islink(path):
            raise SandboxError(f"~/.claude/{name} is a symlink, which the sandbox cannot protect; "
                               "replace it with the real file or directory")
        if name in _CLAUDE_DIRS:
            os.makedirs(path, mode=0o700, exist_ok=True)
        else:
            _create(path, "{}\n", 0o600)
        paths.append(path)
    return tuple(paths)


def granted_files(env):
    """Secret-named files a worker is given on purpose: the bus identity its row grants."""
    return tuple(p for p in (env.get("ZBUS_ENV"),) if p)


def _secret_matcher(globs):
    """path -> None, or whether a `/**` glob names it as a directory. None: on no glob of the list.

    Nearly every path is on none, and trying each glob on each path took most of a search. So look first for a piece
    of text that a glob's matches always hold, its longest one without a wildcard, and try the globs only then.
    """
    matches = [re.compile(fnmatch.translate(g)).match for g in globs]
    directories = [re.compile(fnmatch.translate(g[:-3])).match for g in globs if g.endswith("/**")]
    named = [(g[:-3] if g.endswith("/**") else g).lstrip("/") for g in globs]       # every path starts with //
    pieces = {"" if "[" in g else max(re.split(r"[*?]", g), key=len) for g in named}

    def match(path):
        path = "/" + path
        for piece in pieces:
            if piece in path:
                break
        else:
            return None
        listed = any(m(path) for m in directories)
        return listed if listed or any(m(path) for m in matches) else None
    return match


def _read_directories(directories, match, deeper):
    """{directory: (deeper, [(path, match(path), is a directory)])}, only the entries a search has a use for.

    Without `deeper` nobody goes further down, and asking for the type can cost a request per file on a network disk.
    None instead of the list: the directory can't be listed, but a file in it still opens by its name (mode 0311, or
    an ACL like it). A directory that is not there, or that we can't enter either, has nothing a worker could read.
    """
    out = {}
    for directory in directories:
        try:
            with os.scandir(directory) as found:
                entries = list(found)
        except PermissionError:
            if os.access(directory, os.X_OK):
                out[directory] = (deeper, None)
                continue
            entries = []
        except OSError:
            entries = []
        useful = []
        for entry in entries:
            listed, is_dir = match(entry.path), deeper and entry.is_dir(follow_symlinks=False)
            if is_dir or listed is not None:
                useful.append((entry.path, listed, is_dir))
        out[directory] = (deeper, useful)
    return out


def _read_level(directories, match, deeper, pool, waited):
    """(_read_directories() of them all, seconds the search has waited for the disk so far).

    One after the other until the search has waited _SEARCH_PATIENCE seconds, then the rest at the same time. On a
    network disk nearly all of the time is waiting. On a fast one threads only fight over the interpreter: slower.
    """
    out, done, size = {}, 0, 8
    while done < len(directories) and waited < _SEARCH_PATIENCE:
        wall, busy = time.monotonic(), time.thread_time()
        out.update(_read_directories(directories[done:done + size], match, deeper))
        waited += max(0, time.monotonic() - wall - (time.thread_time() - busy))
        done += size
    parts = [directories[i:i + size] for i in range(done, len(directories), size)]
    for read in pool.map(lambda part: _read_directories(part, match, deeper), parts):
        out.update(read)
    return out, waited


def _secret_masks(worktree, common, own, writable, readonly, visible, relay=False, listings=None, unlisted=None):
    """Existing files and directories on the adapters' secret-file deny list, symlinks resolved.

    A `**` glob covers the whole disk, which nobody can search on every launch. Searched to _SECRET_DEPTH levels:
    the home directory, the checkout the worktree was cut from and WORKER_SANDBOX_SECRET_ROOTS. A glob with a
    fixed directory (//srv/example-keys/**) is looked up there. Left alone: the worktree (its tracked files must
    stay as committed), other workers' checkouts, this launch's own mounted paths, and the `visible` files. The
    inside of a `readonly` directory is searched: ~/.claude/skills belongs to the user, not to this launch.

    A directory we can enter but not list is masked whole, since nobody can tell what is in it. wrap() puts the
    `visible` files in it back. With one of this launch's mounted paths in it, the launch is refused.
    `unlisted`: a set that receives these directories, without those the secret-file list hides anyway.

    `listings`: a dict that keeps the directories read, for several searches in one go (launch_check.log_startup).
    Never pass one for a launch: a secret file created since would stay readable.
    """
    from adapters.cc import _SECRET_FILE_GLOBS

    mounted = [p for p in (*writable, common, *readonly) if p]
    named = [os.path.expanduser(p) for p in visible]
    visible = {os.path.realpath(p) for p in named}
    roots = [os.path.realpath(os.path.expanduser("~")), *_paths("WORKER_SANDBOX_SECRET_ROOTS", relay)]
    if common and os.path.basename(common) == ".git" and os.path.dirname(common) != worktree:
        roots.append(os.path.dirname(common))
    masks, closed = set(), set()

    def handled(path, listed_directory):
        """Mask `path`, or leave it alone on purpose. False: search inside it instead."""
        target = os.path.realpath(path)
        if target in visible or not os.path.exists(target) or (worktree and _under(target, [worktree])):
            return True
        # A link that only looks like a secret may lead to a whole tool directory (a virtualenv, /usr).
        if os.path.islink(path) and os.path.isdir(target) and not listed_directory:
            return True
        if any(_under(p, [target]) for p in (*mounted, *visible)):
            return False                        # it holds something this launch needs
        masks.add(target)
        return True

    for glob in _SECRET_FILE_GLOBS:
        parts = glob[2:].split("/")
        fixed = next((i for i, part in enumerate(parts) if "*" in part or "?" in part), len(parts))
        if fixed:
            path = "/" + "/".join(parts[:fixed])
            if parts[fixed:] not in ([], ["**"]) or not handled(path, True):
                roots.append(os.path.realpath(path))
    # A login file in a mounted directory (~/.claude) stays visible, but not its secret-named neighbours.
    # Both the directory that names it and the one it lies in: the login file may be a symlink.
    kept = {os.path.dirname(p) for p in visible} | {os.path.realpath(os.path.dirname(p)) for p in named}
    unsearched = [p for p in writable if p not in kept]
    skip = {"/proc", "/sys", "/dev", common, *checkouts, *unsearched}
    # Checkouts next to this one that are not in `checkouts`: left over from before a broker restart. Only next to a
    # checkout the broker cut: the neighbours of a live checkout are other repos, with secret files of their own.
    siblings = os.path.dirname(worktree) if worktree and (own or worktree in checkouts) else None
    if siblings and any(_under(root, [siblings]) for root in roots):
        siblings = None
    match = _secret_matcher(_SECRET_FILE_GLOBS)
    listings = {} if listings is None else listings
    # A live checkout listed as a root is not searched: its tracked files must stay.
    level = [root for root in roots if not _under(root, unsearched)]
    waited = 0
    # Level by level, so that the directories of one level can be read at the same time (_read_level).
    with ThreadPoolExecutor(_SEARCH_THREADS) as pool:       # starts no thread before it is given work
        for depth in range(_SECRET_DEPTH, 0, -1):
            level, deeper = list(dict.fromkeys(level)), depth > 1
            unread = [d for d in level if d not in listings or (deeper and not listings[d][0])]
            read, waited = _read_level(unread, match, deeper, pool, waited)
            listings.update(read)
            below = []
            for directory in level:
                found = listings[directory][1]
                if found is None:
                    held = next((p for p in (*mounted, *_paths("WORKER_SANDBOX_EXTRA_RO"))
                                 if _under(p, [directory])), None)
                    if held:
                        raise SandboxError(
                            f"the broker's account can enter {directory} but not list it, so the sandbox can't find the "
                            f"secret files in it, and can't hide it whole because this launch needs {held}. Let the "
                            f"account list the folder (setfacl -m u:ACCOUNT:rx {directory}), or move one of the two")
                    closed.add(directory)
                    continue
                for path, listed, is_dir in found:
                    if path in skip or (listed is not None and handled(path, listed)):
                        continue
                    if is_dir and directory != siblings:
                        below.append(path)
            level = below
    if unlisted is not None:
        unlisted.update(d for d in closed if not _under(d, masks))
    # Overlapping roots can find something below an unlisted directory: that one's mask covers it.
    return sorted(p for p in masks | closed if not _under(os.path.dirname(p), closed))


def _granted_binds(visible, unlisted):
    """(source, target) binds for the `visible` files in the `unlisted` directories, which _secret_masks() hid whole.

    Under each name the launch may use. No other mask is opened: a link in one that could be listed stays hidden.
    """
    for name in visible:
        name = os.path.abspath(os.path.expanduser(name))
        real = os.path.realpath(name)
        if os.path.isfile(real):
            linked = os.path.join(os.path.realpath(os.path.dirname(name)), os.path.basename(name))
            for target in dict.fromkeys((real, linked, name)):
                if _under(target, unlisted):
                    yield real, target


def hidden_paths(relay=False):
    """Shared secret masks for launch and broker-side executable validation, including symlink targets.

    A write relay's own hide list replaces the operator's worker entries, never the broker's own paths.
    """
    import access_file
    import site_env

    hidden = [os.path.expanduser("~/.git-credentials"), os.path.expanduser("~/.config/eph-broker"),
              "/etc/eph-broker", *access_file.private_paths(),
              os.path.dirname(site_env.SITE_ENV), os.path.dirname(site_env.BROKER_CONFIG),
              site_env.SITE_ENV, site_env.BROKER_CONFIG,
              *([os.path.dirname(site_env.SAVED.path)] if site_env.SAVED.values is not None else ()),
              *_paths("WORKER_SANDBOX_HIDE", relay)]
    return sorted(set(_path(p) for p in hidden), key=lambda p: (p.count("/"), p))


def check_relay(paths, ssh_config):
    """Refuse a write relay whose settings are invalid or hide what it needs, before a worker asks for a write."""
    check_readonly_paths(paths, relay=True)
    _paths("WORKER_SANDBOX_SECRET_ROOTS", relay=True)
    relay_visible_files()
    if ssh_config:
        list(_mcp_files(ssh_config, relay=True))


def relay_visible_files():
    """The files a write relay passes to wrap() as `visible`, such as a wrapper's own login file. Workers never get them.

    Existing files only: a folder would open everything in it. Hides win over `visible`, so a hidden one is refused.
    """
    files = _paths(RELAY_VISIBLE)
    hidden = hidden_paths(relay=True)
    for path in files:
        parent = next((p for p in hidden if _under(path, [p])), None)
        if parent:
            raise SandboxError(f"{RELAY_VISIBLE}: {path} is under {parent}, which is always hidden from a write relay")
        if not os.path.isfile(path):
            raise SandboxError(f"{RELAY_VISIBLE}: {path} is not an existing file")
    return files


def check_readonly_paths(paths, relay=False):
    """Refuse required read-only binds that the final secret masks would hide.

    Includes operator EXTRA_RO binds. Never restore a bind after a secret mask.
    """
    hidden = hidden_paths(relay)
    for path in [*(_path(p) for p in paths), *_paths("WORKER_SANDBOX_EXTRA_RO")]:
        if any(path == parent or path.startswith(parent + os.sep) for parent in hidden):
            raise SandboxError("read-only path resolves under a hidden path; "
                               "check EPH_WRITE_GRANT_DIR and sandbox read-only paths")


def _broker_state():
    """What no MCP server's folder may hold: the hidden paths, the broker's code, and where it keeps state and runs."""
    import steer
    import test_environment
    import write_grant

    files = [p for p in (os.getenv("EVENTS_LOG"), os.getenv("BROKER_STATE_PATH")) if p]
    archive = [p for p in (os.getenv("SESSION_ARCHIVE_DIR", "").strip(),) if p]
    return [*hidden_paths(), *(os.path.realpath(os.path.expanduser(p)) for p in (*archive,
        os.path.dirname(os.path.abspath(__file__)), os.path.dirname(test_environment.tmp_root()), steer.root(),
        *write_grant.state_dirs(), write_grant.codex_home_root(),
        os.getenv("HERMES_HOME_ROOT") or "~/.cache/eph-hermes-homes", *map(os.path.dirname, files)))]


def mcp_server_rows():
    """WORKER_MCP_SERVER_PATHS as {row: {"read": [files], "write": [folders]}}, only its shape checked."""
    raw = os.getenv(MCP_SERVER_PATHS, "").strip()
    try:
        rows = json.loads(raw) if raw else {}
    except ValueError:
        rows = None
    if not isinstance(rows, dict) or not all(
            isinstance(entry, dict) and set(entry) <= {"read", "write"} and all(
                isinstance(paths, list) and all(isinstance(p, str) for p in paths) for paths in entry.values())
            for entry in rows.values()):
        raise SandboxError(MCP_SERVER_PATHS + ' must be a JSON object like {"inbox": {"read": ["/path/file"], '
                           '"write": ["/path/folder"]}}')
    return rows


def mcp_server_paths(row, launch=()):
    """(files, folders) that the MCP servers of this row's launches may read and write, resolved.

    `launch`: paths of this launch that no folder may hold, such as the worktree. A folder that holds one of those,
    the home directory or the broker's state would open far more than one server's login, so it is refused. So is
    anything under a hidden path: hides win over every bind, and the server would find nothing there.
    """
    rows = mcp_server_rows()
    entry = rows.get(row, rows.get("code", {}) if row == "code/issue" else {})     # issues were part of code before
    hidden = hidden_paths()
    out = {"read": [], "write": []}
    for kind, exists in (("read", os.path.isfile), ("write", os.path.isdir)):
        for value in entry.get(kind, ()):
            path = _named_path(MCP_SERVER_PATHS, value)
            why = None
            parent = next((p for p in hidden if _under(path, [p])), None)
            if parent:
                why = f"is in {parent}, which the sandbox always hides; move it out"
            elif _under(path, ("/proc", "/dev")):
                why = "is under /proc or /dev"
            elif not exists(path):
                why = "is not an existing file" if kind == "read" else "is not an existing folder"
            elif kind == "write":
                held = next((p for p in (os.path.realpath(os.path.expanduser("~")), *launch, *_broker_state())
                             if p and _under(p, [path])), None)
                why = held and f"holds {held}; name a folder of its own"
            if why:
                raise SandboxError(f"{MCP_SERVER_PATHS}: {value} {why}")
            out[kind].append(path)
    return tuple(out["read"]), tuple(out["write"])


def mcp_config_files(argv):
    """Positions in a harness's argv that hold the path of an MCP config file (inline JSON is no file)."""
    return [i + 1 for i, arg in enumerate(argv[:-1])
            if arg == "--mcp-config" and not argv[i + 1].lstrip().startswith("{")]


def _copy_mcp_configs(argv, run_dir):
    """argv with every MCP config file replaced by a copy in run_dir, the run's private directory.

    The default place of these files is a hidden directory, and no mount may come back after a mask. A fresh
    directory each turn: an earlier turn could have left a symlink under a name it knew. It ends like the broker's
    own config directory, so the harness's secret-file rules keep the model from reading the copy.
    """
    argv = list(argv)
    for i in mcp_config_files(argv):
        try:
            with open(argv[i], "rb") as f:
                content = f.read()
            directory = os.path.join(tempfile.mkdtemp(prefix="mcp-", dir=run_dir), ".config", "eph-broker")
            os.makedirs(directory, mode=0o700)
            copy = os.path.join(directory, os.path.basename(argv[i]))
            with os.fdopen(os.open(copy, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
                f.write(content)
        except OSError as e:
            raise SandboxError(f"cannot copy the MCP config {argv[i]} into the run's directory: {e.strerror}") from e
        argv[i] = copy
    return argv


def wrap(argv, worktree, base_repo_gitdir, *, worktree_gitdir=None, writable_paths=(), readonly_paths=(),
         visible=(), ssh_config=None, ssh_control_dir=None, masked=(), exposed=(), syslog=False, required=False,
         relay=False, run_dir=None, row=None):
    """Return a launch argv (off: an unchanged copy). On the host it only writes into run_dir.

    `run_dir` is a worker's private temp folder (test_environment.apply_tmpdir), removed with the run. It is bound
    writable, the MCP config files in argv are copied into it, and other runs' folders next to it are hidden.
    Never pass it for a write relay: a worker chooses that argv.
    `row` is the route's row_key. A launch that passes an MCP config file also gets what WORKER_MCP_SERVER_PATHS
    names for that row: the files read-only, the folders writable.

    base_repo_gitdir and worktree_gitdir come from prepare_git(); _git_mounts() says what of them stays writable.
    `visible` files stay readable although their name is on the secret-file list (_secret_masks): the harness's
    own login, an identity file the row grants, what relay_visible_files() names for a write relay.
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
    `relay` is for broker-side write wrappers only: their own settings (_RELAY_KNOBS) replace the worker's.
    """
    binary = check(required=required)
    if binary is None:
        return list(argv)
    out = [binary, "--die-with-parent", "--new-session", "--unshare-user", "--unshare-pid",
           "--cap-drop", "ALL", "--ro-bind", "/", "/", "--tmpfs", "/tmp"]
    worktree, common, own = (_path(p) if p else None for p in (worktree, base_repo_gitdir, worktree_gitdir))
    writable = list(dict.fromkeys(_path(p) for p in (worktree, *writable_paths, run_dir, ssh_control_dir) if p))
    if any(_under(p, ("/proc", "/dev")) for p in (*writable, common, own) if p):
        raise SandboxError("runtime paths must not be under /proc or /dev")
    server_files = ()
    if run_dir:
        if row and mcp_config_files(argv):
            server_files, folders = mcp_server_paths(row, (worktree, common, own, _path(run_dir)))
            writable = list(dict.fromkeys((*writable, *folders)))
        argv = _copy_mcp_configs(argv, run_dir)
        runs = os.path.dirname(_path(run_dir))
        if runs in checkouts:                   # the broker's own root of run folders, which hold such copies
            out += ["--tmpfs", runs]
    for path in writable:
        out += ["--bind", path, path]
    out += _git_mounts(worktree, common, own)
    readonly = [*(_path(p) for p in readonly_paths), *server_files]
    for path in [*readonly, *_paths("WORKER_SANDBOX_EXTRA_RO")]:
        out += ["--ro-bind", path, path]
    # After every bind above, before the individual SSH files below: those come back out of a hidden ~/.ssh.
    unlisted = set()
    secrets = _secret_masks(worktree, common, own, writable, readonly, visible, relay, unlisted=unlisted)
    for path in secrets:
        if os.path.isdir(path):
            out += ["--tmpfs", path]
        elif os.path.exists(path):              # gone since the search: nothing to hide, and no mount point
            out += ["--ro-bind", "/dev/null", path]
    restored = list(_granted_binds(visible, unlisted))      # (source, target) of each file put back over a mask
    for source, target in restored:
        out += ["--ro-bind", source, target]
    if ssh_config:
        for source, target in _mcp_files(ssh_config, secrets, relay):
            if target.startswith("/tmp/"):
                out += ["--dir", os.path.dirname(target)]
            out += ["--ro-bind", source, target]
            restored.append((source, target))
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
    hidden = hidden_paths(relay)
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
    # A restored name (in /tmp or in a masked directory) is now a separate bind, not a symlink to the source.
    # Mask it too when the resolved source is hidden, including by a parent hide.
    for source, target in restored:
        if source != target and any(source == path or source.startswith(path + "/") for path in hidden):
            out += ["--ro-bind", "/dev/null", target]
    return [*out, "--", *argv]

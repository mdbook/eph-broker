"""lists.py: what the message box in the Agents tab can complete, read on the agent's own box.

"/" offers the skills the agent's session lists for itself in its transcript (Claude Code's skill_listing record), so
it needs no configuration, includes plugins, and leaves out what the agent may not start on its own. Built-in commands
(/clear, /model) are left out on purpose: a message does not go through the prompt that runs them.
"@" offers the files of the folder the session is in: what git knows there, else a short walk.
"""
import json
import os
import subprocess
import time

COMMANDS, FILES = 400, 3000
NOTE_CHARS = 160
LIST_BYTES = 160000    # of file names, so that a report stays far below the directory's limit
WALK_S, GIT_S = 2, 5
SKIP = {'node_modules', '__pycache__', 'venv', 'dist', 'build'}


class Session:
    """The skills and the folder of the session a tail follows, picked up from its raw records."""
    def __init__(self):
        self.reset()

    def reset(self):
        self.commands, self.last = {}, None

    def see(self, raw):
        if b'"skill_listing"' in raw:
            self.listing(raw)
        if b'"cwd"' in raw:
            self.last = raw   # parsed only when somebody asks

    def listing(self, raw):
        try:
            found = json.loads(raw)
            found = found.get('attachment') if found.get('type') == 'attachment' else None
            if not isinstance(found, dict) or found.get('type') != 'skill_listing':
                return
            names, content = found.get('names'), found.get('content')
        except (ValueError, AttributeError):
            return
        if not isinstance(names, list) or not isinstance(content, str):
            return
        notes = {}
        for line in content.splitlines():
            # The longest name: a plugin's skills are called plugin:skill. An alias follows a name in brackets.
            fits = [n for n in names if isinstance(n, str) and line.startswith(('- %s:' % n, '- %s (' % n))]
            if fits:
                name = max(fits, key=len)
                notes[name] = line[len(name) + 2:].partition(': ')[2].strip()
        if found.get('isInitial'):
            self.commands = {}
        self.commands.update((n, notes.get(n, '')) for n in names if isinstance(n, str) and n)

    def folder(self):
        try:
            record = json.loads(self.last or b'{}')
            payload = record.get('payload')   # codex keeps it one level down
            folder = record.get('cwd') or (payload.get('cwd') if isinstance(payload, dict) else None)
        except (ValueError, AttributeError):
            return None
        return folder if isinstance(folder, str) and os.path.isabs(folder) else None

    def skills(self):
        return [dict(name=n[:100], note=short(note)) for n, note in sorted(self.commands.items())][:COMMANDS]

    def report(self):
        return dict(commands=self.skills(), files=files(self.folder()))


def short(note):
    note = ' '.join(note.split())
    return note if len(note) <= NOTE_CHARS else note[:NOTE_CHARS - 1].rstrip() + '…'


def files(folder):
    if not folder or not os.path.isdir(folder):
        return []
    try:
        done = subprocess.run(['git', '-c', 'core.fsmonitor=false', '-C', folder, 'ls-files', '-z', '-co', '--exclude-standard'],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=GIT_S)
        found = os.fsdecode(done.stdout).split('\0') if done.returncode == 0 else walk(folder)
    except (OSError, subprocess.SubprocessError):
        found = walk(folder)
    # Past the limits the deepest files are missing; search on the agent's side if that ever hurts
    kept, size = [], 0
    for name in sorted({n for n in found if n and n.isprintable()}, key=lambda n: (n.count('/'), n)):
        size += len(json.dumps(name)) + 1
        if len(kept) >= FILES or size > LIST_BYTES:
            break
        kept.append(name)
    return sorted(kept)


def walk(folder):
    found, end = [], time.monotonic() + WALK_S
    for root, dirs, names in os.walk(folder):
        below = os.path.relpath(root, folder)
        dirs[:] = sorted(d for d in dirs if d not in SKIP and not d.startswith('.')) if below.count('/') < 3 else []
        found += [os.path.normpath(os.path.join(below, n)) for n in names if not n.startswith('.')]
        if len(found) >= FILES or time.monotonic() >= end:
            break
    return found

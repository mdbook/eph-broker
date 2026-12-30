"""tail.py: follow a local transcript and re-push its bounded tail after viewer reloads.

Reads only the explicitly supplied regular file, or the newest *.jsonl directly inside the
explicitly supplied directory (a harness that starts a new file per session; for Codex,
anywhere below it). Never sends raw Codex payloads, partial lines or records larger than the protocol budget. No checkpoint on disk:
starting again backfills the file, and a running process retains its replay ring.
"""
import http.client
import json
import os
import stat
import sys
import time
import uuid
from collections import deque

from .. import ask, transcripts
from . import show
from .details import Details, memory
from .errors import APIError
from .lists import Session

READ_BYTES = 1 << 20
BACKFILL_BYTES = 8 << 20
ANCHOR_BYTES = 4096
SWITCH_S = 5  # a session file must be this much newer than the followed one to replace it


class Newest:
    """The newest *.jsonl directly in a directory; None while there is none.

    Limit: two sessions writing the same directory at once show whichever started last or
    outlives the other by SWITCH_S; pass --transcript when one agent runs several.
    """
    def __init__(self, directory):
        self.directory, self.current = directory, None

    def __call__(self):
        found = {}
        try:
            with os.scandir(self.directory) as entries:
                for entry in entries:
                    try:
                        if entry.name.endswith('.jsonl') and entry.is_file(follow_symlinks=False):
                            found[entry.path] = entry.stat(follow_symlinks=False).st_mtime
                    except FileNotFoundError:
                        continue  # Removed between the listing and its stat.
        except FileNotFoundError:
            return self.current  # The harness creates the directory with its first session.
        return self.pick(found)

    def pick(self, found):
        while found:
            newest = max(found, key=lambda path: (found[path], path))
            if self.current in found and found[newest] - found[self.current] < SWITCH_S:
                newest = self.current
            if readable(newest):
                self.current = newest
                break
            del found[newest]  # One bad file must not hide the sessions beside it.
        return self.current


def readable(path):
    try:
        os.close(os.open(path, os.O_RDONLY | os.O_NONBLOCK))
        return True
    except OSError:
        return False


class NewestCodex(Newest):
    """The newest session under $CODEX_HOME/sessions, which files them by start date, for one working directory.

    Subagent sessions share the tree and are skipped, and so are sessions whose recorded source is in `skip`:
    a `codex exec` an agent runs in its own directory is not the agent. A session that has no complete first
    line yet is retried.
    """
    def __init__(self, directory, cwd=None, clock=time.monotonic, skip=('exec',)):
        super().__init__(directory)
        self.cwd, self.clock, self.skip = cwd and os.path.realpath(cwd), clock, skip
        self.wanted, self.rescan = {}, float('-inf')
        self.passed = None  # the source of a session left out only because of `skip`

    def wants(self, path):
        if path not in self.wanted:
            with open(path, 'rb') as session:
                line = session.readline(READ_BYTES)
            if not line.endswith(b'\n'):
                return False
            try:
                meta = json.loads(line)['payload']
                source, cwd = meta.get('source'), meta.get('cwd')
                own = (not (isinstance(source, dict) and 'subagent' in source) and
                       (self.cwd is None or isinstance(cwd, str) and os.path.realpath(cwd) == self.cwd))
                skipped = isinstance(source, str) and source in self.skip
                if own and skipped:
                    self.passed = source
                self.wanted[path] = own and not skipped
            except (ValueError, KeyError, TypeError, AttributeError):
                self.wanted[path] = False
        return self.wanted[path]

    def __call__(self):
        # The tree keeps every past session, so it is not walked on each poll.
        if self.clock() < self.rescan:
            return self.current
        self.rescan = self.clock() + SWITCH_S
        found = {}
        for root, _, names in os.walk(self.directory):
            for name in names:
                path = os.path.join(root, name)
                try:
                    info = os.lstat(path)
                    if name.endswith('.jsonl') and stat.S_ISREG(info.st_mode) and self.wants(path):
                        found[path] = info.st_mtime
                except OSError:
                    continue  # Removed meanwhile, or not readable: looked at again on the next walk.
        if self.passed and not found and self.current is None:
            print('agentdir tail: the only sessions here are from %r, which --skip-sources leaves out' % self.passed,
                  file=sys.stderr)
            self.passed = None
        return self.pick(found)


class Follower:
    def __init__(self, path, kind, lines=2000):
        """path: a file, or a callable returning the file to follow now (None: nothing yet)."""
        self.locate = path if callable(path) else lambda: path
        self.search = callable(path)
        self.path, self.kind = None, kind
        self.lines = deque(maxlen=lines)
        self.calls = deque(maxlen=500)
        self.session, self.details = Session(), Details()
        self.file, self.identity = None, None
        self.anchor = b''
        self.partial, self.discard = b'', False
        self.source, self.sequence = uuid.uuid4().hex, 0

    def close(self):
        if self.file:
            self.file.close()
            self.file = None

    def poll(self):
        self.path = self.locate()
        if self.path is None:
            return 0
        try:
            return self.read()
        except OSError:
            if not self.search:
                raise  # The one file the operator named: say so instead of showing nothing.
            self.close()  # A found session that went bad: keep what was read, open it (or its successor) again.
            return 0

    def read(self):
        try:
            info = os.stat(self.path)
        except FileNotFoundError:
            return 0  # The rename/create window must not lose the old cursor.
        identity = info.st_dev, info.st_ino
        if (self.file is None or identity != self.identity or info.st_size < self.file.tell()
                or os.pread(self.file.fileno(), len(self.anchor), self.file.tell() - len(self.anchor))
                != self.anchor):
            # Size alone misses copy-truncate files that regrow between polls.
            self.close()
            try:
                fd = os.open(self.path, os.O_RDONLY | os.O_NONBLOCK)
            except FileNotFoundError:
                return 0  # Rotation raced the stat, retry on the next poll.
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                os.close(fd)
                raise ValueError('--transcript must name a regular file')
            self.file = os.fdopen(fd, 'rb', buffering=0)
            self.anchor = b''
            self.identity = info.st_dev, info.st_ino
            self.source, self.sequence = uuid.uuid4().hex, 0
            self.lines.clear()
            self.calls.clear()
            self.session.reset()
            self.details.reset()
            self.partial, self.discard = b'', False
            offset = max(0, info.st_size - BACKFILL_BYTES)
            if offset:   # a session lists its skills near its start
                start = min(READ_BYTES, offset)
                for raw in os.pread(self.file.fileno(), start, 0).split(b'\n')[:-1]:
                    self.session.see(raw)
                    self.details.see(raw)
                self.details.partial = offset > start
            self.file.seek(offset)
            self.discard = offset > 0
        chunk = self.file.read(READ_BYTES)
        self.anchor = (self.anchor + chunk)[-ANCHOR_BYTES:]
        data = self.partial + chunk
        parts = data.split(b'\n')
        self.partial = parts.pop()
        added = 0
        for raw in parts:
            if self.discard:
                self.discard = False
                continue
            if len(raw) > READ_BYTES:
                continue
            self.session.see(raw)
            self.details.see(raw)
            line = transcripts.normalize(raw, self.kind, self.calls)
            if line is not None:
                self.lines.append((self.sequence, line))
                self.sequence += 1
                added += 1
        if len(self.partial) > READ_BYTES:
            self.partial, self.discard = b'', True
        return added


class Pusher:
    def __init__(self, client, follower):
        self.client, self.follower = client, follower
        self.epoch, self.source, self.acked = None, None, -1

    def pending(self):
        """Something to send now: a new source, or a line the server has not acknowledged."""
        lines = self.follower.lines
        return self.source != self.follower.source or bool(lines) and lines[-1][0] > self.acked

    def step(self):
        """At most one size-bounded signed batch per step, including epoch probes."""
        follower = self.follower
        if self.source != follower.source:
            self.source, self.acked = follower.source, -1
        if follower.lines and self.acked >= 0 and self.acked < follower.lines[0][0] - 1:
            # Offline longer than the ring: replace rather than promise a gapless
            # sequence we no longer hold. SSE clients get a reset.
            follower.source = uuid.uuid4().hex
            self.source, self.acked = follower.source, -1
        pending = [(n, line) for n, line in follower.lines if n > self.acked]
        data = dict(epoch=self.epoch, source=self.source,
                    start=pending[0][0] if pending else self.acked + 1, lines=[])
        for _, line in pending[:transcripts.BATCH_LINES]:
            trial = dict(data, lines=data['lines'] + [line])
            if len(json.dumps(trial, separators=(',', ':')).encode()) > transcripts.BATCH_BYTES:
                break
            data = trial
        result = self.client.call('events', data)
        self.epoch = result['epoch']
        if result['replay']:
            follower.source = uuid.uuid4().hex
            self.source, self.acked = follower.source, -1
        elif data['lines']:
            self.acked = data['start'] + len(data['lines']) - 1


PULL_SECONDS = 5  # how long a message from the Agents tab may wait before the hook can see it
BUSY_PULL_S = 1   # while a turn runs that can be stopped from there, or a question is open: somebody may be waiting


def open_question(client):
    """The id of the question the agent waits on, or None. A folder that cannot be read is reported by the beat."""
    try:
        found = client.state.get('steer_dir') and ask.current(client.state['steer_dir'])
    except (OSError, ValueError):
        return None
    return found['id'] if found else None


def follow(client, path, alive, interval=0.5, lines=2000, pull_every=PULL_SECONDS, memory_dir=None):
    registration = client.state.get('registration', {})
    if not transcripts.can_tail(registration):
        raise ValueError('register --caps tail first, with --kind ' + ', '.join(transcripts.FORMATS))
    try:
        transcripts.require_shared()
    except ImportError:
        raise ValueError('transcript tail needs the core eph-broker package or a source checkout') from None
    follower = Follower(path, registration['kind'], lines)
    pusher = Pusher(client, follower)
    # An idle push only refreshes presence and notices a viewer reload, so it runs at the beat rate.
    idle, refresh = registration.get('ttl', 60) / 3, 0
    pull, trouble, asking = 0, None, None
    try:
        while alive():
            follower.poll()
            try:
                if pusher.pending() or time.monotonic() >= refresh:
                    pusher.step()  # Events also refresh presence, no separate beat process.
                    refresh = time.monotonic() + idle
            except (OSError, http.client.HTTPException, APIError) as exc:
                if isinstance(exc, APIError):
                    if exc.status not in (408, 429) and not 500 <= exc.status < 600:
                        raise
                # Keep credentials and the unacked ring. A new timestamp signs the
                # retry; source + sequence make an ambiguous HTTP reply idempotent.
            # Only a beat carries operator messages, and an agent that tails has no other beat process. It has its
            # own try: a refused transcript push must not hold messages back, nor a bad inbox end the transcript.
            asked = open_question(client)
            if client.state.get('steer_dir') and (time.monotonic() >= pull or asked != asking):
                hurry = asked or client.state.get('status') == 'busy' and client.state.get('interrupt_command')
                asking = asked
                pull = time.monotonic() + min(idle, pull_every, BUSY_PULL_S if hurry else pull_every)
                try:
                    reply = client.call('beat')
                    if client.interrupts(reply):   # first: a refused report below must not cost a Stop
                        pull = time.monotonic() + 1   # the hook reads the message now: show that soon
                    if reply.get('want_lists'):
                        client.call('lists', follower.session.report())
                    if reply.get('want_details'):
                        client.call('details', follower.details.report(
                            follower.path, follower.session.skills(), memory(memory_dir) if memory_dir else None))
                    if reply.get('want_pictures'):   # last, because they can take seconds
                        show.send(client, reply['want_pictures'], [line for _, line in follower.lines])
                        pull = time.monotonic() + 1   # a message often has more than one
                    trouble = None
                except (OSError, http.client.HTTPException, ValueError) as exc:
                    if str(exc) != trouble:
                        trouble = str(exc)
                        print('agentdir tail: cannot fetch messages, will retry: ' + trouble, file=sys.stderr)
            time.sleep(interval)
    finally:
        follower.close()

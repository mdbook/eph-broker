"""In-memory presence with durable revocation and steering queues; clock injected for reaping."""
import base64
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from decimal import Decimal, InvalidOperation
from fnmatch import fnmatchcase
from pathlib import Path

from . import adapters, auth, pictures, transcripts, wake
from .allowlist import Allowlist
from .steer import TEXT_MAX_CHARS

log = logging.getLogger('eph-broker.viewer')
MESSAGE_LIMIT = 32
# Ids one beat may acknowledge. Clients from before messages expired keep every message their hook never took, so
# they hold more than the queue does; refusing their list would end them for good.
ACK_LIMIT = 4096
EXPIRED = 'expired'
# Reasons a message counts as not delivered although a late receipt may still prove otherwise.
DOUBTFUL = ('wake channel failed', EXPIRED)
# dm_sent: the wake could not be sent and the fallback DM to the agent's bot went out. It carries no receipt
# frame, so it is history, not an outstanding message.
TERMINAL = ('delivered', 'not_delivered', 'dm_sent')
INTERRUPT_S = 60     # an interrupt or a stop the agent's client has not answered by then has failed
COMMANDS = ('compact', 'clear')   # what the page can have typed for an agent that allows it
COMPACT_S = 300      # a compaction takes about half a minute; a note older than this was left behind
LISTS_S = 30         # older than this, the lists of a message box are asked for again
DETAILS_S = 4        # the same for the Details panel, which a reader keeps open
LISTS_BYTES = 262144  # one request: lists, details, a part of a picture, or a beat with a long question
SHOWN_BYTES = 64 << 20   # pictures of transcripts kept in memory, all agents together
SHOWN_S = 600
SHOW_AGAIN_S = 30    # after the agent's client said why it cannot bring one
SHOW_WAITING = 32    # per agent
SHOW_PER_BEAT = 4
NOTE_CHARS = 120     # its one-line answer, shown next to the message
WAKE_HOLD_S = 3600   # a wake without a receipt holds its place in the queue this long
# The supervisor status file (SUPERVISOR_STATUS_PATH) is rewritten every sweep; older than this, its pane readings
# are history and the agent shows its own busy/idle again (same bound as the dash's Fleet flags).
PANE_STALE_S = 180
ASK_CHARS = 60000   # one question of an agent, as its client sends it
ANSWER_S = 20       # for the agent to take an answer; then the page may try again
PANE_NEEDS = ('dialog', 'unsent')   # fleetctl/panes.py DIALOG and UNSENT: a person has to act in the pane


def pane_states(path, now, cache=None):
    """{agent name: 'dialog'|'unsent'} from the supervisor status file, for agents a person must go to.

    Reads `pane_state` (the pane classifier's names) or the older `prompt_dialog`. A session reported dead, a stale
    or unreadable file, or no path gives nothing. `cache` keeps the last parse until the file changes, so a
    presence poll costs one stat, not a JSON parse. `cache` is a one-item list, swapped whole so concurrent
    snapshots never see half an update. Never raises."""
    if not path:
        return {}
    try:
        st = os.stat(path)
        key = (st.st_mtime_ns, st.st_size)
        parsed = cache[0] if cache else None
        if parsed is None or parsed['key'] != key:
            with open(path, encoding='utf-8') as f:
                data = json.load(f)
            sessions = data.get('sessions') if isinstance(data, dict) else None
            panes = {}
            for name, s in (sessions.items() if isinstance(sessions, dict) else ()):
                if not isinstance(s, dict) or s.get('stood_down') is True or s.get('alive') is False:
                    continue
                pane = 'dialog' if s.get('prompt_dialog') is True else s.get('pane_state')
                if pane in PANE_NEEDS:
                    panes[str(name)] = pane
            parsed = {'key': key, 'panes': panes}
            if cache is not None:
                cache[:] = [parsed]
    except (OSError, ValueError):
        return {}
    # The supervisor rewrites the file every sweep, so its age is the reading's age.
    return parsed['panes'] if now - st.st_mtime <= PANE_STALE_S else {}


def pane_hosts(raw=None):
    """AGENTDIR_PANE_HOSTS: which pane server (viewer/panes.py) has whose pane, first match wins.

    A URL is a path on this dashboard's own host, because the pane server only answers pages of the same origin.
    "messages": true says that server also takes messages for these agents while they are idle.
    "pane": false leaves the Pane switch out of the page, for a server that only takes messages. It hides, it does
    not lock: the proxy and the pane server decide what gets through.
    "sender" and "prefix" say how those messages look when they reach the agent (its address for the server, and
    the server's message.prefix), so the page can show them as the reader's own."""
    try:
        value = json.loads((os.environ.get('AGENTDIR_PANE_HOSTS', '') if raw is None else raw) or '[]')
        if not isinstance(value, list):
            raise ValueError('expected a JSON list')
        hosts = []
        for item in value:
            if (not isinstance(item, dict) or set(item) - {'messages', 'pane', 'sender', 'prefix'} != {'match', 'url'} or
                    not isinstance(item['match'], str) or
                    not all(isinstance(item.get(k, False), bool) for k in ('messages', 'pane')) or
                    not all(isinstance(item.get(k, 'x'), str) and item.get(k, 'x').strip() for k in ('sender', 'prefix')) or
                    ('prefix' in item and 'sender' not in item) or
                    not isinstance(item['url'], str) or not re.fullmatch(r'(?:/(?!\.\.?(?:/|$))[A-Za-z0-9._-]+)+', item['url'])):
                raise ValueError('each item needs match, a pattern for agent names, and url, a path such as /pane/box-a; '
                                 'messages and pane are true or false; sender and prefix are text, prefix only with sender')
            sent_as = {'sender': item['sender'], 'prefix': item.get('prefix', '')} if 'sender' in item else None
            hosts.append((re.compile(item['match']), item['url'], item.get('messages', False), item.get('pane', True), sent_as))
        return hosts
    except (ValueError, re.error) as exc:
        log.error('AGENTDIR_PANE_HOSTS: %s; panes are off', exc)
        return []


def message_max_age():
    value = float(os.environ.get('AGENTDIR_MESSAGE_MAX_AGE_S', '3600'))
    if not 0 <= value < float('inf'):
        raise ValueError('AGENTDIR_MESSAGE_MAX_AGE_S must be 0 (never) or a number of seconds')
    return value


def same_json(a, b):
    """Whether two texts are JSON with the same content in the same order, a key that is there twice included."""
    try:
        return json.loads(a, object_pairs_hook=tuple) == json.loads(b, object_pairs_hook=tuple)
    except (ValueError, RecursionError):
        return False


def one_line(note):
    """An agent's own words, fit to show next to a control."""
    return ' '.join(''.join(c if c.isprintable() else ' ' for c in note).split())[:NOTE_CHARS]


def session_details(data):
    """A client's details report (clients/details.py) as the page may have it: known fields only, texts redacted."""
    def words(value, cap):
        return transcripts._redact_secretish(value)[:cap] if isinstance(value, str) else ''

    def count(value):
        return round(value) if type(value) in (int, float) and 0 <= value < 1e15 else 0

    def rows(field, most):
        found = data.get(field) or []
        if not isinstance(found, list) or len(found) > most or not all(isinstance(r, dict) for r in found):
            raise Refused('invalid details')
        return found

    def ran(row):
        return dict(running=row.get('running') is True, failed=row.get('failed') is True, **({'ran': count(row['ran'])} if 'ran' in row else {}))

    report = {k: words(data.get(k), 500) for k in ('model', 'effort', 'mode', 'folder', 'branch') if data.get(k)}
    report.update(
        partial=data.get('partial') is True, work_s=count(data.get('work_s')),
        limits=[{k: count(r.get(k)) for k in ('minutes', 'used', 'resets_in')} for r in rows('limits', 4)],
        helpers=[dict(name=words(r.get('name'), 200), model=words(r.get('model'), 80), said=words(r.get('said'), 2000), **ran(r))
                 for r in rows('helpers', 100)],
        jobs=[dict(cmd=words(r.get('cmd'), 600), out=words(r.get('out'), 4000), **ran(r)) for r in rows('jobs', 100)],
        files=[dict(path=words(r.get('path'), 500), plus=count(r.get('plus')), minus=count(r.get('minus')), cut=r.get('cut') is True,
                    diff=words(r.get('diff'), 32000)) for r in rows('files', 500)])
    for field in ('skills', 'memory'):
        if data.get(field) is not None:   # memory is only there when the agent shares it
            report[field] = [dict(name=words(r.get('name'), 100), note=words(r.get('note'), 300)) for r in rows(field, 500)]
    cost, request = data.get('cost'), data.get('request')
    if isinstance(cost, dict) and type(cost.get('usd')) in (int, float) and 0 <= cost['usd'] < 1e9:
        report['cost'] = dict(usd=cost['usd'], age=None if cost.get('age') is None else count(cost['age']))
    if isinstance(request, dict) and re.match('https?://', str(request.get('url'))):
        report['request'] = dict(label=words(request.get('label'), 40), url=words(request['url'], 500))
    return report


def context_windows(raw=None):
    """AGENTDIR_CONTEXT_WINDOWS: 'model pattern=tokens', comma-separated, the first match counts. For harnesses whose
    transcript does not say how large the model's context is (Claude Code)."""
    found = []
    for item in (os.environ.get('AGENTDIR_CONTEXT_WINDOWS', '') if raw is None else raw).split(','):
        if item.strip():
            pattern, _, size = item.strip().rpartition('=')
            if not pattern.strip() or not size.strip().isdigit() or int(size) < 1:
                raise ValueError("AGENTDIR_CONTEXT_WINDOWS: 'model pattern=tokens' expected, not %r" % item.strip())
            found.append((pattern.strip(), int(size)))
    return found


class Refused(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class Directory:
    def __init__(self, key, state_dir, allowlist=None, clock=time.time, wake_sender=None, dm_sender=None,
                 pane_path=None):
        if len(key) < 32:
            raise ValueError('enrollment key must contain at least 32 bytes')
        self.key, self.clock = key, clock
        # The supervisor's per-sweep pane readings: an agent on a dialog or holding unsent text needs a person at its
        # pane, whatever its own busy beat says. Read on demand, no polling of its own.
        self.pane_path = os.environ.get('SUPERVISOR_STATUS_PATH', '') if pane_path is None else pane_path
        self._pane_cache = []
        self.windows = context_windows()
        self.pane_hosts = pane_hosts()
        self.wake_channels = wake.channels()
        self.wake_sender = wake_sender or wake.send
        # Fallback recipients when a wake cannot be sent; an agent with a wake channel falls back to its handle.
        self.dm_channels = wake.channels('AGENTDIR_DM_CHANNELS')
        self.dm_sender = dm_sender or wake.send_dm
        self.allowlist = allowlist if allowlist is not None else Allowlist()
        self.lock = threading.RLock()
        self.entries, self.seen, self.timestamps = {}, {}, {}
        self.tails = {}
        self.tail_lines = transcripts.line_limit()
        self.max_age = message_max_age()
        auth.private_dir(state_dir)
        self.revocation_path = Path(state_dir) / 'revoked.json'
        try:
            revoked = json.loads(auth.private_read(self.revocation_path))
            if not isinstance(revoked, list) or not all(isinstance(k, str) for k in revoked):
                raise ValueError('invalid revocation file')
            self.revoked = set(revoked)
        except FileNotFoundError:
            self.revoked = set()
        # Used token ids survive a restart so a captured token cannot re-derive its key.
        self.seen_path = Path(state_dir) / 'used-tokens.json'
        try:
            seen = json.loads(auth.private_read(self.seen_path))
            if not isinstance(seen, dict) or not all(
                    isinstance(j, str) and type(e) is int for j, e in seen.items()):
                raise ValueError('invalid used-token file')
            self.seen = seen
        except FileNotFoundError:
            pass
        self.pictures = pictures.Pictures(Path(state_dir) / 'pictures', clock)
        self.steering_path = Path(state_dir) / 'steering.json'
        try:
            self.steering = json.loads(auth.private_read(self.steering_path))
            if not isinstance(self.steering, dict) or not all(
                    isinstance(k, str) and isinstance(v, list) and len(v) <= MESSAGE_LIMIT
                    for k, v in self.steering.items()):
                raise ValueError('invalid steering queue file')
        except FileNotFoundError:
            self.steering = {}
        self.pictures.sweep(self._wanted_pictures())

    def reap(self):
        with self.lock:
            now = self.clock()
            self.entries = {n: e for n, e in self.entries.items()
                            if now - e['last_beat'] < 3 * e['ttl']}
            self.tails = {n: t for n, t in self.tails.items() if n in self.entries}
            self.seen = {j: exp for j, exp in self.seen.items() if exp > now}
            # Timestamps older than the skew window can no longer be replayed.
            self.timestamps = {k: ts for k, ts in self.timestamps.items() if ts >= now - 60}

    def enroll(self, data):
        claims = auth.verify_token(self.key, data.get('token', ''), data.get('name'), self.clock())
        self.reap()
        if claims['jti'] in self.seen:
            raise Refused('enrollment token already used', 401)
        kid = auth.make_kid(claims['name'], claims['jti'])
        if kid in self.revoked:
            raise Refused('revoked kid', 401)
        seen = dict(self.seen, **{claims['jti']: claims['exp']})
        auth.private_write(self.seen_path, json.dumps(seen, sort_keys=True).encode())
        self.seen = seen
        return {'kid': kid, 'key': auth.encode(auth.agent_key(self.key, kid))}

    def authenticate(self, path, body, headers):
        kid = headers.get('X-Agentdir-Kid', '')
        ts = headers.get('X-Agentdir-Ts', '')
        try:
            if not re.fullmatch(r'-?[0-9]{1,12}(?:\.[0-9]{1,9})?', ts):
                raise ValueError()
            stamp = Decimal(ts)
            if not stamp.is_finite() or abs(Decimal(str(self.clock())) - stamp) > 60:
                raise ValueError()
            if kid in self.revoked or stamp <= self.timestamps.get(kid, -1):
                raise ValueError()
            name = auth.kid_name(kid)
            expected = auth.signature(auth.agent_key(self.key, kid), 'POST', path, ts, body)
            if not hmac.compare_digest(expected, headers.get('X-Agentdir-Sig', '')):
                raise ValueError()
        except (ValueError, TypeError, InvalidOperation):
            raise Refused('bad signature, revoked kid, stale or replayed timestamp', 401) from None
        self.timestamps[kid] = stamp
        return kid, name

    def request(self, path, body, headers):
        """Single dispatch seam shared by HTTP and socket-free protocol tests."""
        try:
            if path == '/v1/events' and len(body) > transcripts.BATCH_BYTES:
                raise Refused('transcript batch exceeds 64 KiB', 413)
            data = json.loads(body)
            if not isinstance(data, dict):
                raise Refused('expected a JSON object')
            with self.lock:
                if path == '/v1/enroll':
                    return self.enroll(data)
                kid, name = self.authenticate(path, body, headers)
                self.reap()
                if path == '/v1/register':
                    stamp = self.timestamps[kid]
                elif path == '/v1/events':
                    return self._events(kid, name, data)
                elif path == '/v1/beat':
                    entry = self.entries.get(name)
                    if entry is None or entry['kid'] != kid:
                        raise Refused('register before beating', 409)
                    if 'status' in data:
                        if data['status'] not in ('busy', 'idle'):
                            raise Refused('status must be busy or idle')
                        entry['status'] = data['status']
                        if data['status'] == 'idle' and entry.get('stop', {}).get('state') == 'asked':
                            del entry['stop']   # the turn is over: it must not end the next one
                        if data['status'] == 'busy' and self._command(entry).get('state') == 'asked':
                            entry['command'].update(state='failed', note='it started on something else')
                    entry['last_beat'] = self.clock()
                    return self._beat_messages(entry, data)
                elif path in ('/v1/lists', '/v1/details', '/v1/picture', '/v1/show'):
                    entry = self.entries.get(name)
                    if entry is None or entry['kid'] != kid:
                        raise Refused('register first', 409)
                    return {'/v1/lists': self._take_lists, '/v1/details': self._take_details, '/v1/picture': self._give_picture,
                            '/v1/show': self._take_shown}[path](entry, data)
                elif path == '/v1/deregister':
                    # {"revoke": false} only removes the entry, for agents that restart with their key.
                    if type(data.get('revoke', True)) is not bool:
                        raise Refused('revoke must be true or false')
                    if data.get('revoke', True):
                        revoked = self.revoked | {kid}
                        auth.private_write(self.revocation_path, json.dumps(sorted(revoked)).encode())
                        self.revoked = revoked
                    if name in self.entries and self.entries[name]['kid'] == kid:
                        del self.entries[name]
                        self.tails.pop(name, None)
                    if kid in self.steering:
                        self._save_messages(kid, [])
                else:
                    raise Refused('unknown agent endpoint', 404)
                if path != '/v1/register':
                    return {'ok': True}
            return self._register(kid, name, data, stamp)
        except Refused:
            raise
        except RecursionError:
            raise Refused('JSON nested too deeply') from None
        except (ValueError, TypeError, KeyError) as exc:
            raise Refused(str(exc)) from None

    def _register(self, kid, name, data, stamp):
        ttl = data.get('ttl', 60)
        caps = data.get('caps', [])
        if 'status' in data and data['status'] not in ('busy', 'idle'):
            raise Refused('status must be busy or idle')
        if (data.get('name') != name or data.get('kind') not in adapters.KINDS or
                type(ttl) is not int or not 3 <= ttl <= 86400 or
                not isinstance(caps, list) or
                not all(c in ('view', 'steer', 'steer-pull', 'interrupt', 'tail') for c in caps)):
            raise Refused('invalid name, kind, caps, or ttl (3..86400 seconds)')
        url = data.get('view_url')
        if transcripts.can_tail(data):
            try:
                transcripts.require_shared()
            except ImportError:
                raise Refused('transcript tail needs the core eph-broker package or a source checkout', 503) from None
        if url is not None:
            if not isinstance(url, str) or len(url) > 2048:
                raise Refused('invalid view_url')
            # DNS has its own deadline and must never hold the directory lock.
            self.allowlist.resolve(url)
        with self.lock:
            self.reap()
            if kid in self.revoked:
                raise Refused('revoked kid', 401)
            if self.timestamps.get(kid) != stamp:
                raise Refused('registration superseded by a newer request', 409)
            if name in self.entries and self.entries[name]['kid'] != kid:
                raise Refused('name is registered to another kid', 409)
            messages = self.steering.get(kid, [])
            previous = self.entries.get(name)
            if previous and (previous['kind'] != data['kind'] or 'tail' not in caps):
                self.tails.pop(name, None)
            self.entries[name] = dict(name=name, kid=kid, kind=data['kind'], caps=caps,
                                      view_url=url, ttl=ttl,
                                      status=data.get('status', previous['status'] if previous else 'live'),
                                      last_beat=self.clock(), messages=messages, wake=self.wake_channels.get(name),
                                      **{k: previous[k] for k in ('box', 'lists', 'want_lists', 'details', 'want_details', 'shown')
                                         if previous and k in previous})
        return {'ok': True}

    def _box(self, name, what):
        """The entry of an agent whose client can do `what` for the page: 'lists', 'details', 'pictures' or 'show'."""
        self.reap()
        entry = self.entries.get(name)
        if entry is None:
            raise Refused('agent not found', 404)
        if not self._offers(entry, what):
            raise Refused('this agent does not offer ' + what, 403)
        return entry

    @staticmethod
    def _offers(entry, what):
        return 'steer-pull' in entry['caps'] and what in entry.get('box', ()) and (
            what != 'pictures' or 'interrupt' in entry['caps'])

    def lists(self, name):
        """The skills and files the message box completes. Only somebody typing asks, so only then does the agent's
        client look: this answers with what is known and `ready` false while newer lists are on their way."""
        with self.lock:
            entry = self._box(name, 'lists')
            known = entry.get('lists')
            ready = bool(known) and self.clock() - known['at'] < LISTS_S
            if not ready:
                entry['want_lists'] = True
            return dict(ok=True, ready=ready, commands=known['commands'] if known else [], files=known['files'] if known else [])

    def _take_lists(self, entry, data):
        commands, files = data.get('commands'), data.get('files')
        if (not isinstance(commands, list) or not isinstance(files, list) or not all(isinstance(f, str) for f in files) or
                not all(isinstance(c, dict) and isinstance(c.get('name'), str) and isinstance(c.get('note'), str)
                        for c in commands)):
            raise Refused('invalid lists')
        entry['lists'] = dict(at=self.clock(), files=files, commands=[
            dict(name=c['name'], note=transcripts._redact_secretish(c['note'])) for c in commands])
        entry.pop('want_lists', None)
        return {'ok': True}

    def details(self, name):
        """What the Details panel shows of an agent's session. Like lists(): only an open panel asks. Read from the
        records its transcript is made of, so whoever may read the transcript may see it."""
        with self.lock:
            entry = self._box(name, 'details')
            known = entry.get('details')
            ready = bool(known) and self.clock() - known['at'] < DETAILS_S
            if not ready:
                entry['want_details'] = True
            return dict(ok=True, ready=ready, details=known and known['report'])

    def _take_details(self, entry, data):
        """Checked for its shape here, so that no page has to; every text is redacted, diffs and output included."""
        entry['details'] = dict(at=self.clock(), report=session_details(data))
        entry.pop('want_details', None)
        return {'ok': True}

    def _wanted_pictures(self):
        return {p['id'] for messages in self.steering.values() for m in messages
                if m['state'] in ('pending', 'queued') for p in m.get('pictures', [])}

    def add_picture(self, name, data):
        """Keep a picture for the next message to this agent. Action-gated like queue_message."""
        try:
            data = base64.b64decode(data, validate=True) if isinstance(data, str) else b''
        except ValueError:
            data = b''
        with self.lock:
            entry = self._box(name, 'pictures')
            return dict(ok=True, id=self.pictures.add(entry['kid'], data, self._wanted_pictures())['id'])

    def _give_picture(self, entry, data):
        found = next((p for m in entry['messages'] for p in m.get('pictures', []) if p['id'] == data.get('id')), None)
        try:
            if found:
                return dict(ok=True, ext=found['ext'], data=base64.b64encode(auth.private_read(self.pictures.path(found))).decode())
        except FileNotFoundError:
            pass
        raise Refused('picture not found', 404)

    def show(self, name, ref):
        """A picture of the agent's transcript as (type, bytes), None while its client is asked for it. Whoever may read
        the transcript may see it: the client gives out only what the transcript names (clients/show.py)."""
        with self.lock:
            entry = self._box(name, 'show')
            shown = entry.setdefault('shown', {})
            if not isinstance(ref, str) or not 0 < len(ref) <= 1024:
                raise Refused('name one picture')
            now = self.clock()
            for old in [r for r, p in shown.items() if now - p['at'] >= (SHOW_AGAIN_S if p['state'] == 'failed' else SHOWN_S)]:
                del shown[old]
            picture = shown.get(ref)
            if picture is None:
                if sum(p['state'] == 'asked' for p in shown.values()) >= SHOW_WAITING:
                    raise Refused('too many pictures are on their way', 503)
                shown[ref] = dict(state='asked', at=now, data=b'')
            elif picture['state'] == 'failed':
                raise Refused(picture['why'], 404)
            elif picture['state'] == 'here':
                return pictures.kind(picture['data']), picture['data']
            return None

    def _take_shown(self, entry, data):
        """One part of a picture the page asked for, or why there is none. A client that starts over begins at 0."""
        picture = entry.get('shown', {}).get(data.get('ref')) if isinstance(data.get('ref'), str) else None
        if picture is None or picture['state'] != 'asked':
            return {'ok': True}   # two clients of one agent, or nobody waits any more
        if isinstance(data.get('error'), str):
            picture.update(state='failed', why=one_line(data['error']), at=self.clock(), data=b'')
            return {'ok': True}
        at, size = data.get('at'), data.get('size')
        part = base64.b64decode(data.get('data'), validate=True)
        if at == 0:
            picture['data'] = b''
        if (type(at) is not int or type(size) is not int or at != len(picture['data']) or not part or
                not at + len(part) <= size <= SHOWN_BYTES // 4):
            raise Refused('invalid picture part')
        picture['data'] += part
        if len(picture['data']) == size:
            if not pictures.kind(picture['data']):
                picture.update(state='failed', why='it is not a picture', data=b'')
            else:
                picture.update(state='here', at=self.clock())
        held = [(p['at'], e['name'], ref, len(p['data'])) for e in self.entries.values() for ref, p in e.get('shown', {}).items()]
        over = sum(size for *_, size in held) - SHOWN_BYTES
        for _, name, ref, size in sorted(held):
            if over > 0 and size and self.entries[name]['shown'][ref] is not picture:
                del self.entries[name]['shown'][ref]
                over -= size
        return {'ok': True}

    def queue_message(self, name, text, doer, interrupt=False, or_pane=False, picture_ids=()):
        """Called only by the action-gated module listener. IDs belong to this registration, not the browser.

        interrupt: also end the turn a busy agent is in, so that it reads this now. An idle agent has none.
        or_pane: the page can also send through the agent's pane server. It chose this way on a status that may be
        seconds old: when the turn has ended since and nothing here wakes the agent, state "idle" sends it there."""
        from . import steer
        with self.lock:
            self.reap()
            entry = self.entries.get(name)
            if entry is None:
                raise Refused('agent not found', 404)
            if 'steer-pull' not in entry['caps']:
                raise Refused('this agent does not accept pull steering', 403)
            if interrupt and 'interrupt' not in entry['caps']:
                raise Refused('this agent cannot be interrupted from here', 403)
            attached = []
            if picture_ids:
                attached = self.pictures.take(self._box(name, 'pictures')['kid'], picture_ids)
            if not isinstance(text, str) or not (text.strip() or attached) or len(text) > TEXT_MAX_CHARS:
                raise Refused('message must contain 1..4000 characters')
            # A lone surrogate is valid JSON but cannot be encoded for the wake transport or the agent's own API.
            text = re.sub('[\ud800-\udfff]', '\ufffd', text)
            messages = self._aged(entry['messages'])
            if sum(map(self._holds, messages)) >= MESSAGE_LIMIT:
                raise Refused('agent message queue is full', 409)
            message = dict(id=steer.new_id(), ns=str(time.time_ns()), text=text,
                           doer=str(doer)[:64], state='pending', at=self.clock())
            idle = entry['status'] == 'idle'
            if attached:
                message['pictures'] = attached
            channel = entry['wake'] if idle and not attached else None
            # When the wake cannot be sent, the text goes as a plain DM to the agent's bot.
            fallback = (self.dm_channels.get(name) or channel) if idle and not attached else None
            if idle and not (channel or fallback):
                if or_pane and not attached:
                    return dict(ok=True, state='idle')
                if 'interrupt' not in entry['caps']:   # else its client starts a turn for it (_beat_messages)
                    message.update(state='not_delivered', via='wake', reason='agent idle, no wake channel')
            elif idle:
                # Persist before sending; a fast consumption receipt can race the transport reply.
                message.update(state='waking', via='wake')
            elif interrupt:
                message.update(interrupt='asked', asked=self.clock())
            messages.append(message)
            # Keep a bounded recent history without evicting undelivered messages.
            while len(messages) > MESSAGE_LIMIT:
                messages.remove(next(m for m in messages if not self._holds(m)))
            self._save_messages(entry['kid'], messages)
            self.pictures.taken(attached)
            entry['messages'] = messages
            kid = entry['kid']
        if channel or fallback:
            messages = self._wake(name, kid, [message], channel, fallback)
            message = next((m for m in messages if m['id'] == message['id']), message)
        return dict(ok=True, **{k: message[k] for k in ('id', 'state', 'via', 'reason', 'interrupt') if k in message})

    def interrupt(self, name, mid):
        """End the agent's turn for a message that still waits for its hook. Action-gated like queue_message.

        This only marks the message. The agent's client sees it on its next beat, runs its own configured command
        and reports back in steer_interrupted (_beat_messages)."""
        with self.lock:
            self.reap()
            entry = self.entries.get(name)
            if entry is None:
                raise Refused('agent not found', 404)
            if 'interrupt' not in entry['caps']:
                raise Refused('this agent cannot be interrupted from here', 403)
            messages = self._aged(entry['messages'])
            message = next((m for m in messages if m['id'] == mid), None)
            if message is None or message['state'] not in ('pending', 'queued'):
                raise Refused('this message is no longer waiting', 409)
            if message.get('interrupt') != 'asked':
                message.pop('note', None)
                message.update(interrupt='asked', asked=self.clock())
                self._save_messages(entry['kid'], messages)
                entry['messages'] = messages
            return dict(ok=True, id=mid, state=message['state'], interrupt='asked')

    def stop(self, name):
        """End the agent's turn, with no message for it. Action-gated like queue_message.

        Like an interrupt, this only marks it and the agent's client acts on its next beat (_beat_messages). It is
        kept in memory: after a restart of the directory nobody should lose a turn to an old click."""
        with self.lock:
            self.reap()
            entry = self.entries.get(name)
            if entry is None:
                raise Refused('agent not found', 404)
            if not self._can_stop(entry):
                raise Refused('this agent cannot be stopped from here', 403)
            if entry['status'] != 'busy':
                return dict(ok=True, state='idle')
            if self._stop(entry).get('state') != 'asked':
                entry['stop'] = dict(state='asked', at=self.clock())
            return dict(ok=True, state='asked')

    def command(self, name, what):
        """Have one of COMMANDS typed into the idle agent's prompt. Action-gated like queue_message.

        Marked like a stop, and like a stop not kept over a restart. The id lets the client run it once at most."""
        with self.lock:
            if what not in COMMANDS:
                raise Refused('unknown command')
            entry = self._box(name, what)
            if entry['status'] == 'busy' or 'compacting' in entry or 'ask' in entry:
                raise Refused('it is working: wait until it is idle', 409)
            if any(m['state'] in ('pending', 'queued', 'waking') for m in self._aged(entry['messages'])):
                raise Refused('a message still waits for it', 409)
            now = self._command(entry)
            if now.get('state') != 'asked':
                entry['command'] = dict(id=secrets.token_hex(8), what=what, state='asked', at=self.clock())
            elif now['what'] != what:
                raise Refused('it has not done the last command yet', 409)
            return dict(ok=True, state='asked')

    def _command(self, entry):
        """The last command from the page, {} without one or once it worked. `sent`: typed, but nobody saw it taken."""
        command = entry.get('command', {})
        if command.get('state') == 'sent' and self.clock() - command['at'] >= INTERRUPT_S:
            del entry['command']
            return {}
        if command.get('state') == 'asked' and self.clock() - command['at'] >= INTERRUPT_S:
            command.update(state='failed', note='no answer from the agent')
        return command

    @staticmethod
    def _asked(ask):
        """What an agent asks, checked and with secrets masked like in its transcript. `masked` says that some were."""
        if ask is None:
            return None
        if not isinstance(ask, dict) or len(json.dumps(ask, ensure_ascii=False)) > ASK_CHARS:
            raise Refused('invalid question')
        options = ask.get('options')
        if (not isinstance(ask.get('id'), str) or not re.fullmatch('[a-f0-9]{16}', ask['id']) or
                not isinstance(options, list) or len(options) > 9 or not all(isinstance(o, dict) for o in options) or
                type(ask.get('age')) not in (int, float) or not 0 <= ask['age'] < 10 ** 9):
            raise Refused('invalid question')
        masked = []

        def text(source, key):
            value = source.get(key)
            if not isinstance(value, str) or not value:
                return {}
            clean = transcripts._redact_secretish(value)
            if clean == value or same_json(clean, value):
                return {key: value}
            masked.append(key)
            return {key: clean}
        result = {'id': ask['id'], 'free': ask.get('free') is True, 'diff': ask.get('diff') is True,
                  'options': [dict(text(o, 'label'), **text(o, 'note'), **({'no': True} if o.get('no') is True else {}))
                              for o in options]}
        for key in ('kind', 'title', 'why', 'cmd', 'detail', 'plan', 'pane'):
            result.update(text(ask, key))
        if masked:   # the mask can swallow what a command runs, so nobody could know what a yes allows
            result.update(options=[], pane=('Part of this is hidden because it looks like a secret. ' + result.get('pane', '')).strip())
        return dict(result, masked=bool(masked))

    def answer(self, name, data):
        """An answer to what the agent asks now, for its client to hand over. The caller has checked who may do this.

        Kept in memory only, for ANSWER_S: an old yes must never reach a later question."""
        with self.lock:
            self.reap()
            entry = self.entries.get(name)
            if entry is None:
                raise Refused('agent not found', 404)
            ask = self._ask(entry)
            if ask is None or ask['id'] != data.get('id'):
                raise Refused('this question is no longer open', 409)
            if ask.get('answered') == 'sent':
                raise Refused('it already has an answer', 409)
            pick, text = data.get('pick'), data.get('text')
            if isinstance(text, str) and text.strip():
                if len(text) > 4000 or not ask['options']:
                    raise Refused('this cannot be answered from here')
                given = {'text': text.strip()}
            elif type(pick) is int and 0 <= pick < len(ask['options']):
                given = {'pick': pick}
            else:
                raise Refused('choose an answer')
            entry['answer'] = dict(given, id=ask['id'], at=self.clock())
            return {'ok': True}

    def _ask(self, entry):
        """What the agent asks now, for the page, or None. `answered` is "sent" while an answer is on its way, and
        "failed" when the agent did not take it in time."""
        ask, given = entry.get('ask'), entry.get('answer')
        if ask is None:
            return None
        ask = dict(ask, age=max(0, self.clock() - ask['at']))
        del ask['at']
        if given and given['id'] == ask['id']:
            ask['answered'] = 'sent' if self.clock() - given['at'] < ANSWER_S else 'failed'
        return ask

    @staticmethod
    def _can_stop(entry):
        return 'steer-pull' in entry['caps'] and 'interrupt' in entry['caps'] and bool(entry.get('stops'))

    def _stop(self, entry):
        """The last stop of this turn, {} without one. Nobody answered in time: it failed."""
        stop = entry.get('stop', {})
        if stop.get('state') == 'asked' and self.clock() - stop['at'] >= INTERRUPT_S:
            stop.update(state='failed', note='no answer from the agent')
        return stop

    def _wake(self, name, kid, batch, channel, fallback):
        """Send messages saved as waking, in one wake, and save how that went. Returns the kid's messages.

        Never hold the directory lock across external I/O: beats and consumption receipts must progress."""
        ids = {m['id'] for m in batch}
        sent = self.wake_sender(channel, *batch) if channel else False
        dm = False
        # None is a timeout: it may have been sent, so nothing sends it again.
        if sent is not None and not sent and fallback:
            # A consumption receipt can land while the wake transport fails; then nothing is resent.
            with self.lock:
                left = [m for m in self.steering.get(kid, []) if m['id'] in ids and m['state'] == 'waking']
            if left:
                dm = self.dm_sender(fallback, *left)
        with self.lock:
            messages = [dict(m) for m in self.steering.get(kid, [])]
            for current in messages:
                if current['id'] not in ids or current['state'] != 'waking':
                    continue
                if sent:
                    current['state'] = 'sent'
                elif sent is None:
                    current.update(state='sent', reason=wake.UNSURE)
                elif dm:
                    current.update(state='dm_sent', via='dm')
                elif dm is None:
                    current.update(state='dm_sent', via='dm', reason=wake.UNSURE)
                else:
                    current.update(state='not_delivered', reason='wake channel failed' if channel
                                   else 'agent idle, no wake channel')
            self._save_messages(kid, messages)
            entry = self.entries.get(name)
            if entry and entry['kid'] == kid:
                entry['messages'] = messages
            return messages

    def _wake_all(self, name, kid, messages, channel, fallback):
        for batch in wake.batches(messages):
            self._wake(name, kid, batch, channel, fallback)

    def _age(self, message):
        """Messages stored before `at` existed carry only their ns."""
        return self.clock() - message.get('at', int(message['ns']) / 1e9)

    def _left(self, message):
        """Seconds a message for the hook has left."""
        return self.max_age - self._age(message)

    def _holds(self, message):
        """Whether it takes a place in the queue. An old wake gives its place up but keeps its state: it did go out,
        and a receipt can still come."""
        return (message['state'] not in TERMINAL and
                not (message['state'] in ('waking', 'sent') and self._age(message) >= WAKE_HOLD_S))

    def _aged(self, messages):
        """Copies, with messages the hook did not take in time marked as expired, and interrupts nobody answered as
        failed. Wakes keep their own states."""
        messages = [dict(m, state='not_delivered', reason=EXPIRED)
                    if self.max_age and m['state'] in ('pending', 'queued') and self._left(m) <= 0 else dict(m)
                    for m in messages]
        for message in messages:
            if message.get('interrupt') == 'asked' and self.clock() - message['asked'] >= INTERRUPT_S:
                message.update(interrupt='failed', note='no answer from the agent')
        return messages

    def _save_messages(self, kid, messages):
        updated = dict(self.steering)
        if messages:
            updated[kid] = messages
        else:
            updated.pop(kid, None)
        auth.private_write(self.steering_path, json.dumps(updated).encode())
        self.steering = updated
        self.pictures.sweep(self._wanted_pictures())

    def _beat_messages(self, entry, data):
        """Take the client's receipts and answer with what it has to do.

        An idle agent runs no hook, so with a way to wake it its hook messages move to a wake. One the client never
        got (pending: every beat names those it has) goes out now. One in the hook's inbox (queued) is asked back
        with steer_withdraw on every idle beat, until the client says it took the file away (steer_withdrawn) or the
        hook had it first. It then counts as pending again: the wake takes it, or the hook if the agent is busy by
        then. Clients from before this ignore steer_withdraw and keep their messages for the hook.

        Without a way to wake it, a client that can start a turn (cap interrupt) is asked to with steer_resume, on every
        idle beat while something waits: the turn a message was queued for may have ended without a tool call."""
        if 'steer-pull' not in entry['caps']:
            return {'ok': True}
        reports = {}
        for field in ('steer_queued', 'steer_delivered', 'steer_withdrawn'):
            ids = data.get(field, [])
            if (not isinstance(ids, list) or len(ids) > ACK_LIMIT or
                    not all(isinstance(mid, str) and len(mid) <= 64 for mid in ids)):
                raise Refused('invalid steering acknowledgement')
            reports[field] = set(ids)
        ask = self._asked(data.get('steer_ask'))
        if ask:
            entry['ask'] = dict(ask, at=self.clock() - data['steer_ask']['age'])
        else:
            entry.pop('ask', None)
            entry.pop('answer', None)
        compacting = data.get('steer_compacting')
        if type(compacting) in (int, float) and 0 <= compacting < COMPACT_S:
            entry['compacting'] = self.clock() - compacting
        else:
            entry.pop('compacting', None)
        interrupted = data.get('steer_interrupted', {})
        if (not isinstance(interrupted, dict) or len(interrupted) > ACK_LIMIT or
                not all(isinstance(r, dict) and type(r.get('ok')) is bool and isinstance(r.get('note', ''), str)
                        for r in interrupted.values())):
            raise Refused('invalid interrupt report')
        # Not a cap: a directory from before this refuses caps it does not know, and ignores a field like this.
        entry['stops'] = data.get('steer_stops', entry.get('stops')) is True
        box = data.get('steer_box', entry.get('box', []))
        entry['box'] = [what for what in ('lists', 'details', 'pictures', 'show', *COMMANDS) if isinstance(box, list) and what in box]
        stopped = data.get('steer_stopped')
        if stopped is not None:
            if (not isinstance(stopped, dict) or type(stopped.get('ok')) is not bool or
                    not isinstance(stopped.get('note', ''), str)):
                raise Refused('invalid stop report')
            if stopped['ok']:
                entry.pop('stop', None)
            elif self._stop(entry).get('state') == 'asked':
                entry['stop'].update(state='failed', note=one_line(stopped.get('note', '')))
        commanded = data.get('steer_commanded')
        if commanded is not None:
            if (not isinstance(commanded, dict) or type(commanded.get('ok')) is not bool or
                    not isinstance(commanded.get('note', ''), str)):
                raise Refused('invalid command report')
            if commanded.get('id') == entry.get('command', {}).get('id'):
                note = one_line(commanded.get('note', ''))
                if commanded['ok'] and note:
                    entry['command'].update(state='sent', note=note, at=self.clock())
                elif commanded['ok']:
                    entry.pop('command', None)
                else:
                    entry['command'].update(state='failed', note=note)
        messages = [dict(m) for m in entry['messages']]
        for message in messages:
            result = interrupted.get(message['id'])
            if result and message.get('interrupt') == 'asked':
                message.update(interrupt='done' if result['ok'] else 'failed')
                note = one_line(result.get('note', ''))
                if note:
                    message['note'] = note
            if (message['id'] in reports['steer_delivered'] and
                    (message['state'] != 'not_delivered' or message.get('reason') in DOUBTFUL)):
                message['state'] = 'delivered'
                message.pop('reason', None)
            elif message['id'] in reports['steer_queued'] and message['state'] == 'pending':
                message['state'] = 'queued'
            elif message['id'] in reports['steer_withdrawn'] and message['state'] == 'queued':
                message['state'] = 'pending'
        messages = self._aged(messages)
        channel = entry['wake']
        fallback = self.dm_channels.get(entry['name']) or channel
        wakes = entry['status'] == 'idle' and bool(channel or fallback)
        # A wake is one text, so a message with pictures always goes through the client.
        waking = [m for m in messages if wakes and m['state'] == 'pending' and not m.get('pictures')]
        for message in waking:
            message.update(state='waking', via='wake')
        if messages != entry['messages']:
            self._save_messages(entry['kid'], messages)
            entry['messages'] = messages
        if waking:   # saved first, so no later beat sends them again; the beat itself does not wait for the transport
            threading.Thread(target=self._wake_all, daemon=True, args=(
                entry['name'], entry['kid'], [dict(m) for m in waking], channel, fallback)).start()
        reply = {'ok': True}
        pending = [dict({k: m[k] for k in ('id', 'ns', 'text', 'doer', 'pictures') if k in m},
                        **({'expires_in': self._left(m)} if self.max_age else {}))
                   for m in messages if m['state'] == 'pending']
        withdraw = [m['id'] for m in messages if wakes and m['state'] == 'queued' and not m.get('pictures')]
        asked = [m['id'] for m in messages if m.get('interrupt') == 'asked' and m['state'] in ('pending', 'queued')]
        if pending:
            reply['steer'] = pending
        if asked:
            reply['steer_interrupt'] = asked
        elif self._stop(entry).get('state') == 'asked':
            reply['steer_stop'] = True
        elif self._command(entry).get('state') == 'asked':
            reply['steer_command'] = {k: entry['command'][k] for k in ('id', 'what')}
        if withdraw:
            reply['steer_withdraw'] = withdraw
        if (entry['status'] == 'idle' and 'interrupt' in entry['caps'] and
                any(m['state'] in ('pending', 'queued') and (m.get('pictures') or not (channel or fallback)) for m in messages)):
            reply['steer_resume'] = True
        if ask and (self._ask(entry) or {}).get('answered') == 'sent':
            reply['steer_answer'] = {k: v for k, v in entry['answer'].items() if k != 'at'}
        if entry.get('want_lists') and self._offers(entry, 'lists'):
            reply['want_lists'] = True
        if entry.get('want_details') and self._offers(entry, 'details'):
            reply['want_details'] = True
        wanted = [ref for ref, p in entry.get('shown', {}).items() if p['state'] == 'asked' and self.clock() - p['at'] < SHOWN_S]
        if wanted and self._offers(entry, 'show'):
            reply['want_pictures'] = wanted[:SHOW_PER_BEAT]
        return reply

    def _events(self, kid, name, data):
        entry = self.entries.get(name)
        if entry is None or entry['kid'] != kid:
            raise Refused('register before pushing events', 409)
        if not transcripts.can_tail(entry):
            raise Refused('agent requires tail capability and a transcript harness', 403)
        lines, source, start = data.get('lines'), data.get('source'), data.get('start')
        if (not isinstance(lines, list) or len(lines) > transcripts.BATCH_LINES or
                not all(isinstance(s, str) and len(s.encode()) <= transcripts.LINE_BYTES for s in lines) or
                not isinstance(source, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', source) or
                type(start) is not int or not 0 <= start <= 2 ** 53):
            raise Refused('invalid transcript source, start or lines')
        tail = self.tails.setdefault(name, transcripts.Buffer(self.tail_lines))
        if not tail.admit(self.clock()):
            raise Refused('transcript rate limit (4 batches/s, burst 8)', 429)
        if data.get('epoch') != tail.epoch:
            return dict(ok=True, epoch=tail.epoch, replay=True)
        normalized = [transcripts.normalize(line, entry['kind']) for line in lines]
        if not tail.append(source, start, normalized):
            return dict(ok=True, epoch=tail.epoch, replay=True)
        # Clients carry receipt IDs across projection. Native rollout messages also need
        # their normalized user-role form; raw canonical records remain supported.
        consumed = wake.consumed_ids(lines) | wake.consumed_ids(normalized)
        messages = [dict(m) for m in entry['messages']]
        for message in messages:
            if (message['id'] in consumed and (message['state'] in ('waking', 'sent', 'dm_sent') or
                    message.get('reason') == 'wake channel failed')):
                message['state'] = 'delivered'
                message.pop('reason', None)
        if messages != entry['messages']:
            self._save_messages(kid, messages)
            entry['messages'] = messages
        entry['last_beat'] = self.clock()
        return dict(ok=True, epoch=tail.epoch, replay=False)

    def snapshot(self):
        panes = pane_states(self.pane_path, self.clock(), self._pane_cache)   # file I/O stays outside the lock
        with self.lock:
            self.reap()
            now = self.clock()
            result = []
            for entry in sorted(self.entries.values(), key=lambda e: e['name']):
                public = {k: v for k, v in entry.items() if k not in (
                    'kid', 'view_url', 'messages', 'stops', 'stop', 'box', 'lists', 'want_lists', 'shown', 'ask', 'answer',
                    'compacting', 'details', 'want_details', 'command')}
                public['steer_messages'] = [{k: m[k] for k in ('id', 'state', 'via', 'reason', 'interrupt', 'note')
                                             if k in m}
                                            for m in self._aged(entry['messages'])]
                public['age'] = max(0, now - entry['last_beat'])
                if public['age'] >= entry['ttl']:
                    public['status'] = 'grey'
                elif entry['name'] in panes:
                    public['pane'] = panes[entry['name']]
                if public['status'] != 'grey' and self._ask(entry):
                    public['ask'] = self._ask(entry)
                if public['status'] != 'grey' and 'compacting' in entry and now - entry['compacting'] < COMPACT_S:
                    public['compacting'] = max(0, now - entry['compacting'])   # for how long, in seconds
                adapter = adapters.get(entry['kind'])
                public['can_view'] = bool(entry['view_url'] and 'view' in entry['caps'] and
                                          callable(getattr(adapter, 'view', None)))
                public['can_steer'] = 'steer' in entry['caps']
                public['can_steer_pull'] = 'steer-pull' in entry['caps']
                public['can_interrupt'] = 'steer-pull' in entry['caps'] and 'interrupt' in entry['caps']
                public['can_stop'] = self._can_stop(entry)
                public['can_list'], public['can_attach'] = self._offers(entry, 'lists'), self._offers(entry, 'pictures')
                public['can_show'], public['can_detail'] = self._offers(entry, 'show'), self._offers(entry, 'details')
                if self._stop(entry):
                    public['stop'] = {k: v for k, v in entry['stop'].items() if k != 'at'}
                public['can_command'] = [what for what in COMMANDS if self._offers(entry, what)]
                if self._command(entry):
                    public['command'] = {k: v for k, v in entry['command'].items() if k not in ('at', 'id')}
                public['can_dm'] = bool(self.dm_channels.get(entry['name']) or entry['wake'])
                public['can_tail'] = transcripts.can_tail(entry)
                context = entry['name'] in self.tails and self.tails[entry['name']].context
                if context:
                    # `age` of the reading, so that a page need not compare its clock with the agent's.
                    window = context['window'] or next(
                        (size for pattern, size in self.windows if context['model'] and fnmatchcase(context['model'], pattern)), None)
                    public['context'] = dict(model=context['model'], used=context['used'], window=window,
                                             age=None if context['at'] is None else max(0, now - context['at']))
                public['pane_url'], public['pane_messages'], public['pane_open'], public['pane_from'] = next(
                    (rest for match, *rest in self.pane_hosts if match.fullmatch(entry['name'])), (None, False, False, None))
                result.append(public)
            return result

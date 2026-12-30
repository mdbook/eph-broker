"""panes.py: live terminal panes for the Agents tab, one small server per box.

    python3 -m viewer.panes --config FILE

Each open page gets its own attach command (for example `tmux attach-session`) on its own PTY. Output goes out as
server-sent events, keys come back as POSTs. Whoever passes the checks below can type into the pane, which is a
shell as that agent, so everything fails closed:

- the listener is a private unix socket, or a TCP port that only answers listed source networks;
- every request needs the proxy's shared secret, one copy of each identity header, and the configured group;
- with auth.pass_key_file it needs a pass from the broker (pane_pass.py) instead of the group. A pass is for one person
  and one agent, says what they may do there and ends within a minute. It counts once: for one message, or for one
  terminal and the keys typed into it. A terminal closes when its last pass has run out;
- every request must come from a page on the same origin, and POSTs must be JSON with X-Broker-Action: 1.

It logs who opened and closed which pane, never what was typed or shown. The config format is in
docs/agent-directory.md. Not a broker module on purpose: it runs on the box that holds the panes, under an account
of its own.
"""
import argparse
import base64
import collections
import fcntl
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import select
import signal
import socket
import socketserver
import stat
import struct
import subprocess
import termios
import threading
import time
from http.server import BaseHTTPRequestHandler
from urllib.parse import unquote, urlsplit

from .auth import name_ok

log = logging.getLogger('eph-broker.viewer.panes')

SECRET_MIN = 32
BODY_BYTES = 65536
MESSAGE_CHARS = 4000
PING_S = 10
SIZE_S = 5        # how often the pane's own size is read again
COMMAND_S = 5     # deadline for the size command, and for the pane to take a batch of keys
SEND_S = 20       # a browser that takes no output for this long is gone
BODY_S = 10       # for a whole accepted body
DRAIN_S = 2       # for the rest of a refused one
STREAM_S = 3600   # then the page reconnects, so the sign-in is checked again
SLOT_S = 1        # a page that reconnects may be a moment ahead of its old pane closing
RENEW_S = 5       # for keys already on their way; the page hangs up as soon as they have arrived
SPARE_REQUESTS = 32
PASS_HEADER = 'X-Pane-Pass'
PASS_S = 60       # the longest that a pass counts here
SKEW_S = 5        # how far this clock may be behind the broker's
# What each request takes, by the names in a pass.
NEEDS = {'stream': 'pane', 'renew': 'pane', 'input': 'type', 'message': 'message'}

# may: None when the broker has no rules, so the group decides. until: when it runs out, on the monotonic clock.
Pass = collections.namedtuple('Pass', 'person agent may until id')


class Refused(Exception):
    def __init__(self, status, message, wants_pass=False):
        super().__init__(message)
        self.status, self.wants_pass = status, wants_pass


# ---- config ----

def _keys(value, where, required, optional=()):
    if not isinstance(value, dict):
        raise ValueError('%s must be an object' % where)
    missing, unknown = set(required) - set(value), set(value) - set(required) - set(optional)
    if missing or unknown:
        raise ValueError('%s: %s %s' % (where, 'missing' if missing else 'unknown',
                                        ', '.join(sorted(missing or unknown))))
    return value


def _text(value, where):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('%s must be a non-empty string' % where)
    return value


def _strings(value, where):
    if not isinstance(value, list) or not value:
        raise ValueError('%s must be a non-empty list of strings' % where)
    return [_text(v, where) for v in value]


def _number(value, where, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError('%s must be a whole number from %d to %d' % (where, low, high))
    return value


def read_secret(path, setting='auth.secret_file'):
    """The proxy's shared secret, or the key for passes. The file may be 0600 or 0400 (systemd credentials), never open to
    anyone else."""
    with open(path, 'rb') as source:
        mode = os.fstat(source.fileno()).st_mode
        if not stat.S_ISREG(mode) or stat.S_IMODE(mode) & 0o077:
            raise ValueError('%s must be a regular file only its owner can read' % setting)
        secret = source.read().strip()
    if len(secret) < SECRET_MIN:
        raise ValueError('%s must hold at least %d characters' % (setting, SECRET_MIN))
    return secret


def load(path):
    with open(path, encoding='utf-8') as source:
        raw = _keys(json.load(source), 'config', ('listen', 'auth', 'targets'), ('max_panes', 'message'))

    listen = _keys(raw['listen'], 'listen', (), ('socket', 'mode', 'host', 'port', 'allow'))
    if 'socket' in listen:
        _keys(listen, 'listen with a socket', ('socket',), ('mode',))
        if listen.get('mode', '0600') not in ('0600', '0660'):
            raise ValueError('listen.mode must be "0600" or "0660"')
        listen = {'socket': _text(listen['socket'], 'listen.socket'), 'mode': int(listen.get('mode', '0600'), 8)}
    else:
        _keys(listen, 'listen with a port', ('host', 'port', 'allow'))
        # An address with host bits set is refused here, so a typo cannot open a whole network.
        listen = {'host': str(ipaddress.ip_address(listen['host'])),
                  'port': _number(listen['port'], 'listen.port', 0, 65535),
                  'allow': [ipaddress.ip_network(v) for v in _strings(listen['allow'], 'listen.allow')]}

    # With passes the name can come from the pass, and the group only counts while the broker has no rules.
    who, keyed = ('user_header', 'groups_header', 'group'), isinstance(raw['auth'], dict) and 'pass_key_file' in raw['auth']
    auth = _keys(raw['auth'], 'auth', ('secret_header', 'secret_file') + (() if keyed else who),
                 ('separator',) + (('pass_key_file',) + who if keyed else ()))
    if ('group' in auth) != ('groups_header' in auth) or 'group' in auth and 'user_header' not in auth:
        raise ValueError('auth: group needs groups_header and user_header')
    auth = {k: _text(v, 'auth.' + k) for k, v in auth.items()}
    auth.setdefault('separator', ',')
    auth['secret'] = read_secret(auth.pop('secret_file'))
    if keyed:
        auth['pass_key'] = read_secret(auth.pop('pass_key_file'), 'auth.pass_key_file')
        if auth['pass_key'] == auth['secret']:
            raise ValueError('auth.pass_key_file must not hold the proxy secret: the proxy could then make passes')

    if not isinstance(raw['targets'], list) or not raw['targets']:
        raise ValueError('targets must be a non-empty list')
    targets = []
    for i, item in enumerate(raw['targets']):
        where = 'targets[%d]' % i
        _keys(item, where, ('match', 'attach'), ('size', 'cols', 'rows'))
        targets.append({
            'match': re.compile(_text(item['match'], where + '.match')),
            'attach': _strings(item['attach'], where + '.attach'),
            'size': _strings(item['size'], where + '.size') if 'size' in item else None,
            'cols': _number(item.get('cols', 120), where + '.cols', 20, 500),
            'rows': _number(item.get('rows', 40), where + '.rows', 5, 300)})

    message = raw.get('message')
    if message is not None:
        _keys(message, 'message', ('command', 'to') + (() if keyed else ('users',)), ('prefix', 'users'))
        if not isinstance(message['to'], dict) or not all(name_ok(k) for k in message['to']):
            raise ValueError('message.to must map agent names to recipients')
        message = {'command': _strings(message['command'], 'message.command'),
                   'to': {k: _text(v, 'message.to') for k, v in message['to'].items()},
                   'users': _strings(message['users'], 'message.users') if 'users' in message else None,
                   'prefix': _text(message['prefix'], 'message.prefix') if 'prefix' in message else ''}
    return {'listen': listen, 'auth': auth, 'targets': targets, 'message': message,
            'max_panes': _number(raw.get('max_panes', 16), 'max_panes', 1, 256)}


# ---- one pane ----

def _argv(template, **values):
    """Each value lands inside one argument. There is no shell, and names cannot start with a dash."""
    result = []
    for part in template:
        for key, value in values.items():
            part = part.replace('{' + key + '}', value)
        result.append(part)
    return result


def _environment():
    keep = {k: os.environ[k] for k in ('PATH', 'HOME', 'USER', 'LOGNAME', 'LANG', 'LC_ALL') if k in os.environ}
    keep.setdefault('LANG', 'C.UTF-8')   # tmux draws non-ASCII as underscores without a UTF-8 locale
    return dict(keep, TERM='xterm-256color')


def pane_size(target, name):
    """(cols, rows) for the PTY: the pane window's own size plus its status lines, so attaching never resizes it.

    The size command prints `cols rows` and optionally tmux's status setting (off, on, or a number of lines)."""
    if target['size'] is None:
        return target['cols'], target['rows']
    try:
        done = subprocess.run(_argv(target['size'], name=name), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=COMMAND_S, env=_environment())
        found = re.fullmatch(rb'\s*([0-9]{1,4})\s+([0-9]{1,4})(?:\s+(off|on|[2-5]))?\s*', done.stdout)
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning('panes: size command for %s: %s', name, type(exc).__name__)
        return None
    if done.returncode or not found:
        return None
    status = {None: 0, b'off': 0, b'on': 1}.get(found[3])
    cols, rows = int(found[1]), int(found[2]) + (int(found[3]) if status is None else status)
    return (cols, rows) if 1 <= cols <= 1000 and 1 <= rows <= 1000 else None


class Pane:
    """One viewer's attach command on its own PTY."""

    def __init__(self, target, name, user):
        self.target, self.name, self.user = target, name, user
        self.id = secrets.token_urlsafe(24)
        self.until = None              # when its last pass runs out; None without passes
        self.lock = threading.Lock()   # guards the fd: a late key must never reach a reused descriptor
        self.size = pane_size(target, name)
        if self.size is None:
            raise Refused(404, 'this agent has no pane here')
        self.fd, child = os.openpty()
        try:
            self._winsize()
            os.set_blocking(self.fd, False)
            # setsid -c makes the PTY the controlling terminal without running Python code after fork in a
            # threaded server. start_new_session would make setsid itself fork, and we would lose the child.
            self.process = subprocess.Popen(['setsid', '-c'] + _argv(target['attach'], name=name), stdin=child,
                                            stdout=child, stderr=child, env=_environment(), cwd='/')
        except OSError as exc:
            os.close(self.fd)
            log.error('panes: attach command for %s: %s', name, exc)
            raise Refused(502, 'the attach command did not start') from None
        finally:
            os.close(child)

    def _winsize(self):
        cols, rows = self.size
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack('HHHH', rows, cols, 0, 0))

    def resized(self):
        """Follow the pane's own size. True when it changed."""
        size = pane_size(self.target, self.name)
        if size is None or size == self.size:
            return False
        self.size = size
        self._winsize()
        return True

    def read(self):
        """Output bytes, None when there is nothing yet, b'' when the attach command is gone."""
        try:
            return os.read(self.fd, 32768)
        except BlockingIOError:
            return None
        except OSError:   # EIO: the last process on the PTY closed it
            return b''

    def write(self, data):
        deadline = time.monotonic() + COMMAND_S
        with self.lock:
            while data:
                if self.fd is None:
                    raise Refused(410, 'this pane is closed')
                left = deadline - time.monotonic()
                if left <= 0:
                    raise Refused(503, 'the pane is not taking input')
                if not select.select([], [self.fd], [], left)[1]:
                    continue
                try:
                    data = data[os.write(self.fd, data):]
                except BlockingIOError:
                    continue
                except OSError:
                    raise Refused(410, 'this pane is closed') from None

    def close(self):
        """Hang up the PTY: the attach command gets SIGHUP and leaves, the pane itself carries on."""
        with self.lock:
            fd, self.fd = self.fd, None
        if fd is not None:
            os.close(fd)
        try:
            self.process.wait(COMMAND_S)
        except subprocess.TimeoutExpired:
            try:
                self.process.kill()
            except PermissionError:   # a sudo child belongs to root
                log.error('panes: attach command for %s ignored the hangup (pid %d)', self.name, self.process.pid)
            self.process.wait()


# ---- HTTP ----

def allowed(listen, peer):
    return listen.get('allow') is None or any(ipaddress.ip_address(peer) in net for net in listen['allow'])


def read_pass(text, key):
    """The Pass in a header value, or Refused. Nothing in it is looked at before its signature is known to be good."""
    text, _, signature = text.partition('.')
    good = hmac.new(key, text.encode('utf-8', 'replace'), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(good.encode(), signature.encode('utf-8', 'replace')):
        raise Refused(403, 'a pass that was changed, or made with another key')
    try:
        data = json.loads(base64.urlsafe_b64decode(text))
        person, agent, may, ends, name = (data[k] for k in ('person', 'agent', 'may', 'ends', 'id'))
        left = ends - time.time()
        if data['v'] != 1 or not all(isinstance(v, str) and v for v in (person, agent, name)) or \
                may is not None and not isinstance(may, list):
            raise ValueError
    except (ValueError, TypeError, KeyError):
        raise Refused(403, 'a pass in a format that is not known here') from None
    if not left > 0:
        raise Refused(403, 'a pass that has run out')
    if left > PASS_S + SKEW_S:
        raise Refused(403, 'a pass that ends too late: compare the clock here with the broker\'s')
    return Pass(person, agent, may, time.monotonic() + min(left, PASS_S), name)


class Panes:
    def __init__(self, config):
        self.config = config
        self.slots = threading.BoundedSemaphore(config['max_panes'])
        self.lock = threading.Lock()
        self.open = {}
        self.used = {}   # id of a pass -> (when to forget it, the terminal it is for or None)

    def in_group(self, headers):
        auth = self.config['auth']
        return 'group' in auth and auth['group'] in [
            g.strip() for g in headers[auth['groups_header']].split(auth['separator'])]

    def check(self, headers, peer, post):
        """The signed-in user, or Refused. Pure over its arguments, so tests can drive it directly. With passes admit() has
        the rest of the check, and the user is '' when no header is set up to name one."""
        if not allowed(self.config['listen'], peer):
            raise Refused(403, 'source address')
        auth = self.config['auth']
        values = {}
        for key in [k for k in ('secret_header', 'user_header', 'groups_header') if k in auth]:
            found = headers.get_all(auth[key]) or []
            if len(found) != 1:   # a proxy that appends would let a client's own copy through
                raise Refused(403, 'missing or repeated ' + key)
            values[key] = found[0].strip()
        if not hmac.compare_digest(values['secret_header'].encode('utf-8', 'replace'), auth['secret']):
            raise Refused(403, 'proxy secret')
        if 'user_header' in auth and not values['user_header'] or 'pass_key' not in auth and not self.in_group(headers):
            raise Refused(403, 'user or group')
        if headers.get_all('Sec-Fetch-Site') != ['same-origin']:
            raise Refused(403, 'not same-origin')
        kinds = [v.split(';')[0].strip().lower() for v in headers.get_all('Content-Type') or []]
        if post and (headers.get_all('X-Broker-Action') != ['1'] or kinds != ['application/json']):
            raise Refused(403, 'not a page action')
        return values.get('user_header', '')

    def admit(self, headers, user, name, action):
        """(user, their Pass) for a request that passed check(), or Refused. The Pass is None without a key."""
        key = self.config['auth'].get('pass_key')
        if key is None:
            return user, None
        found = headers.get_all(PASS_HEADER) or []
        if len(found) != 1:
            raise Refused(403, 'no pass, or more than one', wants_pass=not found)
        got = read_pass(found[0].strip(), key)
        if user and user != got.person:
            raise Refused(403, 'a pass for another person')
        if got.agent != name:
            raise Refused(403, 'a pass for another agent')
        if not self.in_group(headers) if got.may is None else NEEDS[action] not in got.may:
            raise Refused(403, 'a pass without the right to this')
        return got.person, got

    def claim(self, got, pane_id=None):
        """Use a pass: once, or again for the terminal that it was used for."""
        if got is None:
            return
        now = time.monotonic()
        with self.lock:
            self.used = {k: v for k, v in self.used.items() if v[0] > now}
            if got.id in self.used and (pane_id is None or self.used[got.id][1] != pane_id):
                raise Refused(403, 'a pass that was used before')
            self.used[got.id] = now + 2 * PASS_S, pane_id

    def extend(self, pane, got):
        """Let a terminal stay open for as long as this pass lasts."""
        if got is None:
            return
        with self.lock:
            self.used[got.id] = time.monotonic() + 2 * PASS_S, pane.id
            pane.until = max(pane.until or 0, got.until)

    def attach(self, name, user):
        target = next((t for t in self.config['targets'] if t['match'].fullmatch(name)), None)
        if target is None:
            raise Refused(404, 'this agent has no pane here')
        if not self.slots.acquire(timeout=SLOT_S):
            raise Refused(503, 'too many open panes')
        try:
            pane = Pane(target, name, user)
        except BaseException:
            self.slots.release()
            raise
        with self.lock:
            self.open[pane.id] = pane
        return pane

    def detach(self, pane):
        with self.lock:
            self.open.pop(pane.id, None)
        try:
            pane.close()
        finally:
            self.slots.release()

    def find(self, name, user, pane_id):
        with self.lock:
            pane = self.open.get(pane_id)
        if pane is None or pane.name != name or pane.user != user:
            raise Refused(410, 'this pane is closed')
        return pane

    def renew(self, name, user, data, got):
        """A new pass for an open terminal."""
        if not isinstance(data.get('id'), str):
            raise Refused(400, 'send id')
        self.extend(self.find(name, user, data['id']), got)

    def type(self, name, user, data):
        text = data.get('data')
        if not isinstance(text, str) or not text or not isinstance(data.get('id'), str):
            raise Refused(400, 'send id and data')
        pane = self.find(name, user, data['id'])
        pane.write(text.encode('utf-8', 'replace'))

    def message(self, name, user, data):
        """Hand one message to the configured command on stdin, for an agent that is idle."""
        config = self.config['message']
        if config is None or name not in config['to']:
            raise Refused(404, 'messages are not set up for this agent')
        if config['users'] is not None and user not in config['users']:
            raise Refused(403, 'you cannot send messages')
        text = data.get('text')
        if not isinstance(text, str) or not text.strip() or len(text) > MESSAGE_CHARS:
            raise Refused(400, 'message must contain 1..%d characters' % MESSAGE_CHARS)
        body = (config['prefix'] + '\n' if config['prefix'] else '') + text
        try:
            done = subprocess.run(_argv(config['command'], to=config['to'][name]),
                                  input=body.encode('utf-8', 'replace'), stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, timeout=SEND_S)
            result = 'sent' if done.returncode == 0 else 'exit %d' % done.returncode
        except (OSError, subprocess.SubprocessError) as exc:
            result = type(exc).__name__
        log.info('panes: message to %s from %r: %s', name, user, result)
        if result != 'sent':
            raise Refused(502, 'the send command took too long, the message may have gone out anyway'
                          if result == 'TimeoutExpired' else 'the message could not be sent')


def handler(panes):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'
        timeout = 60   # idle keep-alive and slow headers

        def log_message(self, *args):
            pass

        def reply(self, status, data):
            data = json.dumps(data).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            # Only a POST that got its 200 has had its whole body read. On any other connection a leftover body would
            # become the start of the next request, and a proxy may send another person's down the same connection.
            if status != 200 or self.command != 'POST':
                self.send_header('Connection', 'close')
                self.close_connection = True
            self.end_headers()
            self.wfile.write(data)

        def refuse(self, exc):
            """Send a Refused. A page that has no pass is told that it needs one."""
            self.reply(exc.status, dict({'ok': False, 'error': str(exc)}, **({'pass': True} if exc.wants_pass else {})))

        def guard(self, check, *args):
            try:
                return check(*args)
            except Refused as exc:
                log.warning('panes: refused a request: %s', exc)
                raise Refused(403, 'forbidden', exc.wants_pass) from None   # the reason is for the log only

        def route(self, post):
            peer = self.client_address[0] if isinstance(self.client_address, tuple) else ''
            user = self.guard(panes.check, self.headers, peer, post)
            parts = urlsplit(self.path).path.split('/')
            name = unquote(parts[1]) if len(parts) == 3 else ''
            actions = ('input', 'message') + (('renew',) if 'pass_key' in panes.config['auth'] else ()) if post else ('stream',)
            if not name_ok(name) or parts[2] not in actions:
                raise Refused(404, 'not found')
            user, got = self.guard(panes.admit, self.headers, user, name, parts[2])
            return user, name, parts[2], got

        def take(self, seconds, keep=True):
            """What arrives of the unread body before a total deadline. The socket timeout alone is per read, so a
            byte a minute would hold this thread for days."""
            deadline, parts = time.monotonic() + seconds, []
            try:
                while self.unread:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        break
                    self.connection.settimeout(left)
                    part = self.rfile.read1(self.unread)
                    if not part:
                        break
                    self.unread -= len(part)
                    if keep:
                        parts.append(part)
            except OSError:   # timed out, or the peer is gone
                pass
            self.connection.settimeout(self.timeout)
            return b''.join(parts)

        def body(self):
            raw = self.take(BODY_S)
            if self.unread:
                raise Refused(408, 'the body did not arrive in time')
            try:
                data = json.loads(raw)
            except (ValueError, RecursionError):
                raise Refused(400, 'expected JSON') from None
            if not isinstance(data, dict):
                raise Refused(400, 'expected a JSON object')
            return data

        def do_POST(self):
            length = self.headers.get_all('Content-Length') or []
            framed = ('Transfer-Encoding' not in self.headers and len(length) == 1 and
                      re.fullmatch('[0-9]{1,6}', length[0]))
            self.unread = int(length[0]) if framed else 0
            try:
                user, name, action, got = self.route(True)
                if not framed or self.unread > BODY_BYTES:
                    raise Refused(413, 'body must have Content-Length, at most %d bytes' % BODY_BYTES)
                data = self.body()
                self.guard(panes.claim, got, None if action == 'message' else data.get('id'))
                if action == 'renew':
                    panes.renew(name, user, data, got)
                else:
                    (panes.type if action == 'input' else panes.message)(name, user, data)
                self.reply(200, {'ok': True})
            except Refused as exc:
                self.refuse(exc)
                self.take(DRAIN_S, keep=False)   # closing on a body still under way can lose the answer

        def do_GET(self):
            if self.path == '/healthz':
                return self.reply(200, {'ok': True})
            try:
                user, name, _, got = self.route(False)
                self.guard(panes.claim, got)
                pane = panes.attach(name, user)
            except Refused as exc:
                return self.refuse(exc)
            panes.extend(pane, got)
            log.info('panes: %r opened %s', user, name)
            reason = 'closed'
            try:
                reason = self.stream(pane)
            except OSError:   # the browser went away
                pass
            finally:
                panes.detach(pane)
                log.info('panes: %r closed %s (%s)', user, name, reason)

        def event(self, name, data):
            self.wfile.write(('event: %s\ndata: %s\n\n' % (name, data)).encode())

        def stream(self, pane):
            self.close_connection = True
            self.connection.settimeout(SEND_S)
            self.send_response(200)
            for key, value in (('Content-Type', 'text/event-stream'), ('Cache-Control', 'no-store'),
                               ('X-Content-Type-Options', 'nosniff'), ('X-Accel-Buffering', 'no'),
                               ('Connection', 'close')):
                self.send_header(key, value)
            self.end_headers()

            def size():
                return {'cols': pane.size[0], 'rows': pane.size[1]}
            self.event('open', json.dumps(dict(size(), id=pane.id, **({} if pane.until is None else {'pass': True}))))
            start = ping = sized = time.monotonic()
            while True:
                now = time.monotonic()
                if pane.until is not None and now >= pane.until:
                    self.event('end', json.dumps({'reason': 'pass'}))
                    return 'the pass ran out'
                if now - start >= STREAM_S:
                    self.event('end', json.dumps({'reason': 'renew'}))
                    select.select([self.connection], [], [], RENEW_S)
                    return 'renew'
                if now - ping >= PING_S:
                    ping = now
                    self.event('ping', '{}')
                if now - sized >= SIZE_S:
                    if pane.resized():
                        self.event('size', json.dumps(size()))
                    sized = time.monotonic()
                ready = select.select([pane.fd, self.connection], [], [], min(1, SIZE_S))[0]
                if self.connection in ready and not self.connection.recv(1024):
                    return 'closed'
                if pane.fd in ready:
                    data = pane.read()
                    if data == b'':
                        self.event('end', json.dumps({'reason': 'ended'}))
                        return 'ended'
                    if data:
                        self.event('out', base64.b64encode(data).decode())

    return Handler


class _Bounded(socketserver.ThreadingMixIn):
    """Cap connections before a thread starts, idle keep-alive peers included."""
    daemon_threads = True

    def verify_request(self, request, client_address):
        """Other sources are cut off here, before they can take a connection slot."""
        if 'allow' not in self.listen or allowed(self.listen, client_address[0]):
            return True
        log.warning('panes: refused a connection: source address')
        return False

    def process_request(self, request, client_address):
        if not self.connections.acquire(blocking=False):
            return self.shutdown_request(request)
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.connections.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.connections.release()

    def handle_error(self, request, client_address):
        log.warning('panes: request failed', exc_info=True)


class TCPServer(_Bounded, socketserver.TCPServer):
    allow_reuse_address = True


class UnixServer(_Bounded, socketserver.UnixStreamServer):
    pass


def server(config):
    listen, handle = config['listen'], handler(Panes(config))
    if 'socket' in listen:
        # Never unlink an existing path: it may belong to a running server. The mask closes the gap before a chmod.
        mask = os.umask(0o777 & ~listen['mode'])
        try:
            result = UnixServer(listen['socket'], handle)
        finally:
            os.umask(mask)
    else:
        kind = type('Server', (TCPServer,), {
            'address_family': socket.AF_INET6 if ':' in listen['host'] else socket.AF_INET})
        result = kind((listen['host'], listen['port']), handle)
    result.listen = listen
    result.connections = threading.BoundedSemaphore(config['max_panes'] + SPARE_REQUESTS)
    return result


def stop(signum, frame):
    raise SystemExit(0)


def main():
    parser = argparse.ArgumentParser(description='Live terminal panes for the Agents tab.')
    parser.add_argument('--config', required=True)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(message)s')
    try:
        config = load(args.config)
        listener = server(config)
    except (OSError, ValueError, re.error) as exc:
        parser.error(str(exc))
    signal.signal(signal.SIGTERM, stop)
    try:
        listener.serve_forever()
    finally:
        listener.server_close()
        if 'socket' in config['listen']:
            os.unlink(config['listen']['socket'])


if __name__ == '__main__':
    main()

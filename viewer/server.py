"""Separate UI and agent listeners. No broker configuration or secrets imported."""
import base64
import hmac
import ipaddress
import json
import logging
import os
import socketserver
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from . import access, adapters, assets, transcripts
from .directory import LISTS_BYTES, Refused
from .pictures import PICTURE_BYTES

ASSETS = Path(__file__).parent
log = logging.getLogger('eph-broker.viewer')
# The agent view's renderer files (fixed names; nothing else is served from AGENTDIR_HERMES_UI_DIR).
# logo.svg is the stylesheet's own mark: operator-installed like the rest, never anything an agent sends.
VIEW_UI = {'/hermes-ui/view.js': 'text/javascript; charset=utf-8', '/hermes-ui/app.css': 'text/css; charset=utf-8',
           '/hermes-ui/logo.svg': 'image/svg+xml'}
# The Agents tab's own files. ui.js loads pane.js and the terminal (vendor/README.md) only when a pane is opened; a
# vendor file name carries its version, so browsers may keep it.
SCRIPTS = {'/ui.js': 'text/javascript; charset=utf-8', '/pane.js': 'text/javascript; charset=utf-8'}
VENDOR = {'/vendor/xterm-6.0.0.mjs': 'text/javascript; charset=utf-8', '/vendor/xterm-6.0.0.css': 'text/css; charset=utf-8'}
PAGE = b'''<!doctype html><meta charset="utf-8"><title>Agents</title>
<style>:root{color-scheme:light dark}body{font:16px system-ui;margin:2rem}
td,th{text-align:left;padding:.5rem}table{border-collapse:collapse}</style>
<h1>Agents</h1><main id="agents"></main><script type="module">
import {mount} from '/ui.js'; mount(document.getElementById('agents'), {});
</script>'''


# One-tap messages offered beside the composer. AGENTDIR_QUICK_REPLIES is a JSON list of strings (the label is
# the message) or {"label", "text"} objects; [] turns them off. A bad value logs once and keeps the defaults.
QUICK_REPLIES = [
    {'label': 'Ask for status', 'text': 'Reply with a short status: what you are doing now and what you are waiting on.'},
    {'label': 'Wrap up', 'text': 'Wrap up at the next clean point and report what is done and what is left.'},
    {'label': 'Pause after this step', 'text': 'Pause after the current step and wait for my next message.'},
]
_quick_cache = [None, QUICK_REPLIES]


def quick_replies(raw=None):
    raw = os.environ.get('AGENTDIR_QUICK_REPLIES') if raw is None else raw
    if raw == _quick_cache[0]:
        return _quick_cache[1]
    value = QUICK_REPLIES
    if raw is not None and raw.strip():
        try:
            items = json.loads(raw)
            if not isinstance(items, list) or len(items) > 8:
                raise ValueError('expected a JSON list of at most 8 items')
            value = []
            for item in items:
                if isinstance(item, str):
                    item = {'label': item, 'text': item}
                if not (isinstance(item, dict) and isinstance(item.get('label'), str) and isinstance(item.get('text'), str)
                        and 0 < len(item['label'].strip()) <= 40 and 0 < len(item['text'].strip()) <= 4000):
                    raise ValueError('each item needs a label up to 40 characters and a text up to 4000')
                value.append({'label': item['label'].strip(), 'text': item['text'].strip()})
        except ValueError as e:
            log.error('AGENTDIR_QUICK_REPLIES: %s; using the defaults', e)
            value = QUICK_REPLIES
    _quick_cache[:] = [raw, value]
    return value


def may_answer(user):
    """Whether this person may answer what an agent asks, which can approve a command. Nobody, unless
    AGENTDIR_ANSWER_USERS (comma-separated) names them."""
    return bool(user) and user in [u.strip() for u in os.environ.get('AGENTDIR_ANSWER_USERS', '').split(',')]


class UIAuth:
    def __init__(self, socket_peer=True, header='X-Forwarded-User', proxies='', basic=None):
        self.socket_peer, self.header, self.basic = socket_peer, header, basic
        self.proxies = [ipaddress.ip_network(v.strip()) for v in proxies.split(',') if v.strip()]

    def trusted(self, peer):
        try:
            return any(ipaddress.ip_address(peer) in net for net in self.proxies)
        except ValueError:
            return False

    def user(self, headers, peer=''):
        """The authenticated name accepts() admitted: the identity header from a trusted source, else the basic user."""
        name = headers.get(self.header, '').strip() if self.socket_peer or self.trusted(peer) else ''
        if not name and self.basic and not self.socket_peer:
            name = self.basic.split(b':', 1)[0].decode('utf-8', 'replace')
        return name

    def can_act(self, headers):
        # Only the broker module host (socket mode) sets this; a standalone client could forge it.
        return self.socket_peer and headers.get('X-Viewer-Can-Act', '') == '1'

    def access(self, headers):
        """The access rules of the broker for this request, None when there are none. Socket mode only, like can_act."""
        return access.of(headers) if self.socket_peer else None

    def accepts(self, headers, peer):
        if self.socket_peer:
            return bool(headers.get(self.header, '').strip())
        if self.trusted(peer) and headers.get(self.header, '').strip():
            return True
        if self.basic:
            expected = b'Basic ' + base64.b64encode(self.basic)
            # Bytes: compare_digest refuses non-ASCII str, and headers arrive latin-1 decoded.
            return hmac.compare_digest(headers.get('Authorization', '').encode('latin-1', 'replace'), expected)
        return False


def handler(directory, agent_api=False, auth=None, standalone=False):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'
        timeout = 10 if agent_api else None

        def log_message(self, *args):
            pass  # Do not log enrollment tokens, signed bodies or query strings.

        def send(self, status, data, content_type='application/json', headers=None):
            if not isinstance(data, bytes):
                data = json.dumps(data).encode()
            headers = headers or {}
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', headers.get('Cache-Control', 'no-store'))
            if headers.get('ETag'):
                self.send_header('ETag', headers['ETag'])
            self.send_header('X-Content-Type-Options', 'nosniff')
            if status == 401 and not agent_api:
                self.send_header('WWW-Authenticate', 'Basic realm="Agent directory"')
            self.end_headers()
            self.wfile.write(data)

        def view_ui(self, path):
            # The agent view's renderer, from an operator-installed directory (the view sidecar's web/ at a release).
            root = os.environ.get('AGENTDIR_HERMES_UI_DIR', '')
            if not root:
                return self.send(404, {'error': 'the agent view UI is not installed (AGENTDIR_HERMES_UI_DIR)'})
            try:
                data = (Path(root) / path.rsplit('/', 1)[1]).read_bytes()
            except OSError:
                return self.send(404, {'error': 'the agent view UI is missing ' + path.rsplit('/', 1)[1]})
            return self.send(200, data, VIEW_UI[path], {'Cache-Control': 'no-cache'})

        def peer(self):
            return self.client_address[0] if isinstance(self.client_address, tuple) else ''

        def authorized(self):
            if not auth or not auth.accepts(self.headers, self.peer()):
                self.send(401, {'error': 'authentication required'})
                return False
            return True

        def allowed(self, segment, *needs):
            """(the agent's name in a path, whether to go on). An agent that this person may not see gives '', which no
            agent is called, so every route answers for it as for a made-up name. Seen, but without a right in `needs`:
            the 403 is sent."""
            name, rules = unquote(segment), auth.access(self.headers)
            if rules is None:
                return name, True
            with directory.lock:
                directory.reap()
                known = name in directory.entries
            if not known or not rules.can('see', name):
                return '', True
            if all(rules.can(what, name) for what in needs):
                return name, True
            self.close_connection = self.close_connection or self.command == 'POST'   # its body is still unread
            self.send(403, {'ok': False, 'error': 'you may not do this here'})
            return name, False

        def acting(self):
            """Whether a POST may go on as far as the host's one answer for all agents counts. With rules, allowed() asks."""
            return auth.access(self.headers) is not None or auth.can_act(self.headers)

        def may_answer(self):
            return auth.can_act(self.headers) and may_answer(auth.user(self.headers, self.peer()))

        def agent_view(self, method):
            """/api/a/NAME/ROUTE: the agent's adapter view, read routes GET and actions POST."""
            parts = urlsplit(self.path)
            segments = parts.path.split('/')
            if len(segments) != 5 or segments[:3] != ['', 'api', 'a']:
                return self.send(404, {'error': 'not found'})
            route = segments[4]
            name, go_on = self.allowed(segments[3], *(('read',) if method == 'GET' else ()))
            if not go_on:
                return None
            with directory.lock:
                directory.reap()
                entry = dict(directory.entries.get(name) or {})
            adapter = adapters.get(entry.get('kind'))
            if not entry or not entry['view_url'] or 'view' not in entry['caps'] or not hasattr(adapter, 'READ'):
                self.close_connection = method == 'POST'
                return self.send(404, {'error': 'agent has no view'})
            body, query = b'', parts.query
            if method == 'POST':
                self.close_connection = True  # a refusal below leaves the body unread on the socket
                if route not in adapter.ACT:
                    return self.send(404, {'error': 'not found'})
                if not self.acting():
                    return self.send(403, {'error': 'read-only viewer'})
                if 'steer' not in entry['caps']:
                    return self.send(403, {'error': 'this agent does not accept actions'})
                body = self.body(adapter.body_limit(route))
                if body is None:
                    return None
                if self.headers.get('Content-Type', '').split(';')[0].strip().lower() != 'application/json':
                    return self.send(415, {'error': 'send application/json'})
                if auth.access(self.headers) is not None:
                    try:
                        data = json.loads(body)
                        if not isinstance(data, dict):
                            raise ValueError()
                    except (ValueError, RecursionError):
                        return self.send(400, {'error': 'expected a JSON object'})
                    if not self.allowed(segments[3], *access.hermes_needs(route, data))[1]:
                        return None
                    # Only what was checked goes on: one value for a key that was there twice, and no query string.
                    body, query = json.dumps(data).encode(), ''
            elif route not in adapter.READ:
                return self.send(404, {'error': 'not found'})
            reply = adapter.view(entry, directory.allowlist, dict(
                route=route, method=method, query=query, body=body, user=auth.user(self.headers, self.peer()),
                headers={k: self.headers[k] for k in ('Accept', 'Last-Event-ID', 'If-None-Match') if self.headers.get(k)}))
            if reply.stream is None:
                return self.send(reply.status, reply.body, reply.content_type, reply.headers)
            self.send_response(reply.status)
            self.send_header('Content-Type', reply.content_type)
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('X-Accel-Buffering', 'no')
            self.send_header('Connection', 'close')
            self.end_headers()
            self.close_connection = True
            try:
                for chunk in reply.stream:
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionError, OSError):
                pass
            finally:
                reply.stream.close()

        def body(self, limit):
            self.connection.settimeout(30)
            length = int(self.headers.get('Content-Length', '-1')) if (
                self.headers.get('Content-Length', '').isdigit()) else -1
            if (self.headers.get('Transfer-Encoding') or
                    len(self.headers.get_all('Content-Length', [])) != 1 or not 0 <= length <= limit):
                self.close_connection = True
                self.send(413, {'error': 'body must have Content-Length, at most %d bytes' % limit})
                return None
            data = self.rfile.read(length)
            if len(data) != length:
                self.close_connection = True
                self.send(400, {'error': 'incomplete body'})
                return None
            return data

        def agents(self):
            """The directory's snapshot, for this viewer."""
            rules, found = auth.access(self.headers), directory.snapshot()
            if rules is None:
                can = self.may_answer()
                return [dict(a, ask=dict(a['ask'], can=can)) if 'ask' in a else a for a in found]
            return [rules.row(dict(a, ask=dict(a['ask'], can=rules.can('answer', a['name']))) if 'ask' in a else a)
                    for a in found if rules.can('see', a['name'])]

        def do_POST(self):
            if not agent_api:
                if not self.authorized():
                    return None
                segments = urlsplit(self.path).path.split('/')
                if len(segments) == 5 and segments[:3] == ['', 'api', 'agents'] and segments[4] in ('steer', 'interrupt', 'stop', 'command', 'picture', 'answer'):
                    self.close_connection = True
                    if not self.acting():
                        return self.send(403, {'ok': False, 'error': 'read-only viewer'})
                    name, go_on = self.allowed(segments[3], {'interrupt': 'stop', 'stop': 'stop', 'command': 'compact',
                                                             'answer': 'answer'}.get(segments[4], 'message'))
                    if not go_on:
                        return None
                    if self.headers.get('Content-Type', '').split(';')[0].strip().lower() != 'application/json':
                        return self.send(415, {'ok': False, 'error': 'send application/json'})
                    # 4000 characters, including escaped surrogate pairs; a picture is base64
                    body = self.body(PICTURE_BYTES * 4 // 3 + 1024 if segments[4] == 'picture' else 65536)
                    if body is None:
                        return None
                    try:
                        data = json.loads(body)
                        if not isinstance(data, dict):
                            raise Refused('expected a JSON object')
                        if segments[4] == 'steer' and data.get('interrupt') is True and not self.allowed(segments[3], 'stop')[1]:
                            return None
                        if segments[4] == 'interrupt':
                            return self.send(200, directory.interrupt(name, data.get('id')))
                        if segments[4] == 'answer':
                            if auth.access(self.headers) is None and not self.may_answer():
                                raise Refused('you cannot answer for this agent', 403)
                            return self.send(200, directory.answer(name, data))
                        if segments[4] == 'stop':
                            return self.send(200, directory.stop(name))
                        if segments[4] == 'command':
                            return self.send(200, directory.command(name, data.get('what')))
                        if segments[4] == 'picture':
                            return self.send(200, directory.add_picture(name, data.get('data')))
                        return self.send(200, directory.queue_message(
                            name, data.get('text'), auth.user(self.headers, self.peer()),
                            interrupt=data.get('interrupt') is True, or_pane=data.get('or_pane') is True,
                            picture_ids=data.get('pictures') or ()))
                    except (ValueError, RecursionError) as exc:
                        return self.send(getattr(exc, 'status', 400), {'ok': False, 'error': str(exc)})
                    except OSError:
                        return self.send(503, {'ok': False, 'error': 'steering queue storage unavailable'})
                return self.agent_view('POST')
            if self.path not in ('/v1/enroll', '/v1/register', '/v1/beat', '/v1/deregister', '/v1/events', '/v1/lists', '/v1/details', '/v1/picture', '/v1/show'):
                self.close_connection = True
                return self.send(404, {'error': 'not found'})
            try:
                limit = {'/v1/events': transcripts.BATCH_BYTES, '/v1/beat': LISTS_BYTES,
                         '/v1/lists': LISTS_BYTES, '/v1/details': LISTS_BYTES, '/v1/show': LISTS_BYTES}.get(self.path, 16384)
                length = int(self.headers.get('Content-Length', '-1'))
                if (self.headers.get('Transfer-Encoding') or
                        len(self.headers.get_all('Content-Length', [])) != 1 or not 0 <= length <= limit):
                    raise Refused('body must have Content-Length, at most %d bytes' % limit, 413)
                body = self.rfile.read(length)
                if len(body) != length:
                    raise Refused('incomplete body')
                try:
                    result = directory.request(self.path, body, self.headers)
                except OSError:
                    self.close_connection = True
                    return self.send(503, {'ok': False, 'error': 'agent directory storage unavailable'})
                self.send(200, result)
            except (Refused, ValueError) as exc:
                self.close_connection = True
                self.send(getattr(exc, 'status', 400), {'error': str(exc)})

        def do_GET(self):
            if agent_api:
                return self.send(404, {'error': 'not found'})
            path = urlsplit(self.path).path
            if path == '/healthz':
                # `access`: it goes by X-Viewer-Access. On its own it doesn't (UIAuth.access), so there it must not say so.
                return self.send(200, {'ok': True, 'access': 1} if auth and auth.socket_peer else {'ok': True})
            if not self.authorized():
                return None
            if path.startswith('/api/a/'):
                return self.agent_view('GET')
            box = path.split('/')
            if len(box) == 5 and box[:3] == ['', 'api', 'agents']:
                name, go_on = self.allowed(box[3], *{'transcript': ('read',), 'details': ('read',), 'picture': ('read',),
                                                     'lists': ('message',)}.get(box[4], ()))
                if not go_on:
                    return None
            if len(box) == 5 and box[:3] == ['', 'api', 'agents'] and box[4] == 'lists':
                if not self.acting():   # it makes the agent's client look, and only a sender needs it
                    return self.send(403, {'error': 'read-only viewer'})
                try:
                    return self.send(200, directory.lists(name))
                except Refused as exc:
                    return self.send(exc.status, {'error': str(exc)})
            if len(box) == 5 and box[:3] == ['', 'api', 'agents'] and box[4] == 'details':
                try:
                    return self.send(200, directory.details(name))
                except Refused as exc:
                    return self.send(exc.status, {'error': str(exc)})
            if len(box) == 5 and box[:3] == ['', 'api', 'agents'] and box[4] == 'picture':
                try:
                    found = directory.show(name, (parse_qs(urlsplit(self.path).query).get('of') or [''])[0])
                except Refused as exc:
                    return self.send(exc.status, {'error': str(exc)})
                if found is None:
                    return self.send(202, {'ready': False})
                return self.send(200, found[1], 'image/' + {'jpg': 'jpeg'}.get(found[0], found[0]), {'Cache-Control': 'private, max-age=3600'})
            if path in SCRIPTS or path in VENDOR:
                kind, keep = SCRIPTS.get(path) or VENDOR[path], 'private, max-age=31536000, immutable'
                return self.send(200, (ASSETS / path[1:]).read_bytes(), kind, {'Cache-Control': keep} if path in VENDOR else None)
            if path == '/transcript.js':
                try:
                    script = assets.transcript_module().encode()
                except ImportError:
                    return self.send(503, {'error': 'install the core eph-broker package for transcript rendering'})
                return self.send(200, script, 'text/javascript; charset=utf-8')
            if path == '/transcript.css':
                try:
                    css = assets.transcript_css().encode()
                except ImportError:
                    return self.send(503, {'error': 'install the core eph-broker package for transcript rendering'})
                return self.send(200, css, 'text/css; charset=utf-8')
            if path in VIEW_UI:
                return self.view_ui(path)
            if path == '/' and standalone:
                return self.send(200, PAGE, 'text/html; charset=utf-8')
            if path == '/api/agents':
                return self.send(200, {'agents': self.agents(), 'quick_replies': quick_replies()})
            if path == '/fleet-index':
                # Module host contract: names this viewer can show in a Fleet quick view.
                # The objects say which of them are alive; a host that only knows names skips them.
                entries = self.agents()
                return self.send(200, [e['name'] for e in entries] +
                                 [{'name': e['name'], 'status': e['status']} for e in entries if e['status'] != 'grey'])
            if len(box) == 5 and box[:3] == ['', 'api', 'agents']:
                action = box[4]
                entries = [e for e in self.agents() if e['name'] == name]
                if not entries:
                    return self.send(404, {'error': 'agent not found'})
                if action == 'transcript':
                    if not entries[0]['can_tail']:
                        return self.send(403, {'error': 'agent has no tail capability'})
                    return self.tail_stream(name)
                if action == 'events':
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/event-stream')
                    self.send_header('Cache-Control', 'no-store')
                    self.send_header('X-Accel-Buffering', 'no')
                    self.send_header('Connection', 'close')
                    self.end_headers()
                    self.close_connection = True
                    try:
                        while True:
                            current = next((e for e in self.agents() if e['name'] == name), None)
                            self.wfile.write(('event: presence\ndata: ' + json.dumps(current) + '\n\n').encode())
                            self.wfile.flush()
                            if current is None:
                                return
                            time.sleep(5)
                    except (BrokenPipeError, ConnectionError, OSError):
                        return
            self.send(404, {'error': 'not found'})

        def tail_stream(self, name):
            # The module host owns the stream semaphore and lifetime deadline, just
            # as for adapter SSE. Keepalive stays below its upstream idle timeout.
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Accel-Buffering', 'no')
            self.send_header('Connection', 'close')
            self.end_headers()
            self.close_connection = True
            cursor, told = self.headers.get('Last-Event-ID', '')[:128], None
            try:
                while True:
                    # The page polls the whole list every few seconds. Its open agent has a live line and a Stop
                    # button, so what changed about that one comes along here, within a second.
                    agent = next((a for a in self.agents() if a['name'] == name), None)
                    now = agent and dict(agent, age=0, last_beat=0, context=None, ask=dict(agent.get('ask') or {}, age=0),
                                              compacting='compacting' in agent)
                    if agent and now != told:
                        self.wfile.write(('event: presence\ndata: ' + json.dumps(agent) + '\n\n').encode())
                        told = now
                    with directory.lock:
                        directory.reap()
                        entry = directory.entries.get(name)
                        available = entry and transcripts.can_tail(entry)
                        tail = directory.tails.get(name)
                        reset, frames, next_cursor = tail.replay(cursor) if tail else (False, [], '')
                    if not available:
                        self.wfile.write(b'event: end\ndata: {}\n\n')
                        self.wfile.flush()
                        return
                    if reset:
                        self.wfile.write(b'event: reset\ndata: {}\n\n')
                    for event_id, line in frames:
                        self.wfile.write(('id: %s\ndata: %s\n\n' % (event_id, line)).encode())
                    # Advance even on an empty buffer. A reset frame also carries
                    # a cursor so reconnects do not repeatedly reset an empty view.
                    self.wfile.write(('id: %s\nevent: cursor\ndata: {}\n\n' % next_cursor).encode())
                    self.wfile.flush()
                    cursor = next_cursor
                    time.sleep(1)
            except (BrokenPipeError, ConnectionError, OSError):
                return

    return Handler


class UnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


class AgentServer(ThreadingHTTPServer):
    """Bound agent connections before starting threads, including idle keep-alive peers."""
    def __init__(self, address, request_handler):
        try:
            limit = int(os.environ.get('AGENTDIR_AGENT_MAX_CONNECTIONS', '64'))
            if limit < 1:
                raise ValueError()
        except ValueError:
            log.error('agent listener: invalid AGENTDIR_AGENT_MAX_CONNECTIONS; using 64')
            limit = 64
        self._slots = threading.BoundedSemaphore(limit)
        super().__init__(address, request_handler)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            # No worker owns this slot if thread creation fails.
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


def serve(directory, socket_path=None, bind=('127.0.0.1', 8790), port=None, auth=None):
    agent = AgentServer(bind, handler(directory, agent_api=True))
    ui = None
    try:
        if port is None:
            # Never unlink an existing path: it may belong to a running module.
            ui = UnixServer(socket_path, handler(directory, auth=auth))
            os.chmod(socket_path, 0o600)
        else:
            ui = ThreadingHTTPServer(('127.0.0.1', port), handler(directory, auth=auth, standalone=True))
        threading.Thread(target=agent.serve_forever, daemon=True).start()
        ui.serve_forever()
    finally:
        agent.server_close()
        if ui:
            ui.server_close()
            if port is None:
                os.unlink(socket_path)

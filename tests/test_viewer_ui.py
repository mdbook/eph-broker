import contextlib
import http.client
import io
import json
import os
import shutil
import socket
import subprocess
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

from viewer.directory import Directory
from viewer.server import AgentServer, PAGE, UIAuth, handler
from viewer.clients.tmux_turn import PROMPT
from viewer_support import KEY, BrowserTest, ViewerTest, enrolled, shot, signed


class Socket:
    def __init__(self, request):
        self.input = io.BytesIO(request)
        self.output = io.BytesIO()

    def makefile(self, *args):
        return self.input

    def sendall(self, data):
        self.output.write(data)

    def settimeout(self, seconds):
        pass


def request(directory, path, headers='', agent_api=False, method='GET', body=b''):
    raw = ('%s %s HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n%s\r\n' %
           (method, path, headers)).encode() + body
    socket = Socket(raw)
    handler(directory, agent_api=agent_api, auth=UIAuth(), standalone=True)(socket, '', object())
    head, data = socket.output.getvalue().split(b'\r\n\r\n', 1)
    return int(head.split()[1]), data


def posted(page, posts, count, seconds=10):
    """Wait until the request handler has filled posts up to count: the page shows a click before its request arrives."""
    deadline = time.monotonic() + seconds
    while len(posts) < count and time.monotonic() < deadline:
        page.wait_for_timeout(10)   # lets the handler run
    assert len(posts) >= count, '%d of %d requests after %s seconds: %r' % (len(posts), count, seconds, posts)


NOON = 1796126400   # 2026-12-01 12:00 UTC, for a page whose clock stands still


def until(page, true, arg=None, seconds=60):
    """Wait until something is so in the page. Asked from here, because wait_for_function needs the page's clock to run."""
    deadline = time.monotonic() + seconds   # only for a page that never gets there
    while not page.evaluate(true, arg):
        assert time.monotonic() < deadline, 'not so after %s seconds: %s %r' % (seconds, true, arg)
        page.wait_for_timeout(10)   # lets the request handler run


@contextlib.contextmanager
def agent_listener(directory, timeout=10):
    started, finished = threading.Event(), threading.Event()

    class Handler(handler(directory, agent_api=True)):
        def setup(self):
            super().setup()
            started.set()

    class Server(AgentServer):
        def process_request_thread(self, request, client_address):
            try:
                super().process_request_thread(request, client_address)
            finally:
                finished.set()  # The slot is released before the test proceeds.

    Handler.timeout = timeout
    with Server(('127.0.0.1', 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
        worker.start()
        try:
            yield server.server_address, started, finished
        finally:
            server.shutdown()
            worker.join(timeout=2)


class UI(ViewerTest):
    def test_snapshot_carries_the_supervisor_pane_reading(self):
        """A dialog or unsent prompt text from the supervisor status shows in the Agents tab."""
        status = self.tmp_path / 'supervisor.json'
        directory = Directory(KEY, self.tmp_path / 'state', clock=lambda: 100, pane_path=str(status))
        for name in ('demo', 'other', 'gone'):
            credentials = enrolled(directory, name)
            directory.request('/v1/register', *signed(credentials, '/v1/register',
                              dict(name=name, kind='claude-code', caps=[], ttl=30, status='busy')))
        assert all('pane' not in a for a in directory.snapshot())        # no file yet: busy as before

        def write(sessions, mtime=100):
            status.write_text(json.dumps({'sessions': sessions}))
            os.utime(status, (mtime, mtime))

        write({'demo': {'pane_state': 'unsent', 'alive': True}, 'other': {'prompt_dialog': True},
               'gone': {'pane_state': 'dialog', 'alive': False}})
        panes = {a['name']: a.get('pane') for a in directory.snapshot()}
        assert panes == {'demo': 'unsent', 'other': 'dialog', 'gone': None}, panes
        assert all(a['status'] == 'busy' for a in directory.snapshot())    # the beat is kept; the UI prefers pane
        write({'demo': {'pane_state': 'busy'}, 'other': {'pane_state': 'dialog'}}, mtime=101)
        panes = {a['name']: a.get('pane') for a in directory.snapshot()}
        assert panes == {'demo': None, 'other': 'dialog', 'gone': None}, panes
        write({'other': {'pane_state': 'dialog'}}, mtime=100 - 181)       # a stale supervisor vouches for nothing
        assert all('pane' not in a for a in directory.snapshot())
        status.write_text('not json')
        assert all('pane' not in a for a in directory.snapshot())

    def test_pull_steer_route_is_action_gated_and_presence_only(self):
        directory = Directory(KEY, self.tmp_path, clock=lambda: 100)
        credentials = enrolled(directory)
        directory.request('/v1/register', *signed(credentials, '/v1/register',
                          dict(name='demo', kind='claude-code', caps=['steer-pull'], ttl=30)))
        body = json.dumps({'text': 'Check the next tool result'}).encode()
        headers = 'X-Forwarded-User: operator\r\nContent-Type: application/json\r\nContent-Length: %d\r\n' % len(body)
        route = '/api/agents/demo/steer'
        assert request(directory, route, headers, method='POST', body=body)[0] == 403
        headers += 'X-Viewer-Can-Act: 1\r\n'
        status, data = request(directory, route, headers, method='POST', body=body)
        assert status == 200 and json.loads(data)['ok']
        message = directory.entries['demo']['messages'][0]
        assert message['text'] == 'Check the next tool result' and message['doer'] == 'operator'
        assert directory.snapshot()[0]['can_steer_pull']
        # No credential, text, identity or inbox filename leaks in the list API.
        public = json.dumps(directory.snapshot())
        assert message['text'] not in public and 'operator' not in public and message['ns'] not in public
        # The limit is Unicode characters, not bytes or UTF-16 code units.
        body = json.dumps({'text': '𝒜' * 4000}).encode()
        headers = ('X-Forwarded-User: operator\r\nX-Viewer-Can-Act: 1\r\n'
                   'Content-Type: application/json\r\nContent-Length: %d\r\n') % len(body)
        assert request(directory, route, headers, method='POST', body=body)[0] == 200
        directory.entries['demo']['caps'] = []
        assert request(directory, route, headers, method='POST', body=body)[0] == 403
        assert request(directory, '/api/agents/missing/steer', headers, method='POST', body=body)[0] == 404
        # Standalone users cannot manufacture the host's action grant.
        assert not UIAuth(socket_peer=False, basic=b'demo:password').can_act({'X-Viewer-Can-Act': '1'})
        script = request(directory, '/ui.js', 'X-Forwarded-User: operator\r\n')[1]
        assert b'Waiting for ' in script and b'next tool call' in script and b"'Read'" in script
        assert b'input.maxLength = opts.max || 4000' in script and b'comp.update(ctx.canAct, READ_ONLY(agent)' in script
        assert b'if (agent.can_steer_pull)' in script and b'b.disabled = !canSend || busy' in script
        assert b"const ok = !!ctx.canAct && (mode === 'tail' ? agent.can_steer_pull : agent.can_steer)" in script

    def test_idle_no_wake_response_has_visible_not_delivered_state(self):
        directory = Directory(KEY, self.tmp_path, clock=lambda: 100)
        credentials = enrolled(directory)
        directory.request('/v1/register', *signed(credentials, '/v1/register',
                          dict(name='demo', kind='claude-code', caps=['steer-pull'], ttl=30)))
        directory.request('/v1/beat', *signed(credentials, '/v1/beat', {'status': 'idle'}, ts='101'))
        body = json.dumps({'text': 'Wrap up'}).encode()
        headers = ('X-Forwarded-User: operator\r\nX-Viewer-Can-Act: 1\r\n'
                   'Content-Type: application/json\r\nContent-Length: %d\r\n') % len(body)
        status, response = request(directory, '/api/agents/demo/steer', headers, method='POST', body=body)
        assert status == 200
        result = json.loads(response)
        assert result['state'] == 'not_delivered' and result['reason'] == 'agent idle, no wake channel'
        script = request(directory, '/ui.js', 'X-Forwarded-User: operator\r\n')[1]
        assert b'Not delivered: agent idle, no wake channel' in script
        assert b'Sent, not read yet' in script and b'receipt(m.id, rec)' in script

    def test_legacy_steer_cap_has_no_pull_composer_or_queue_access(self):
        directory = Directory(KEY, self.tmp_path, clock=lambda: 100)
        credentials = enrolled(directory)
        directory.request('/v1/register', *signed(credentials, '/v1/register',
                          dict(name='demo', kind='hermes', caps=['view', 'steer'], ttl=30)))
        assert directory.snapshot()[0]['can_steer']  # existing sidecar actions are unchanged
        assert not directory.snapshot()[0]['can_steer_pull']
        body = json.dumps({'text': 'Cannot deliver via pull'}).encode()
        headers = ('X-Forwarded-User: operator\r\nX-Viewer-Can-Act: 1\r\n'
                   'Content-Type: application/json\r\nContent-Length: %d\r\n') % len(body)
        status, response = request(directory, '/api/agents/demo/steer', headers, method='POST', body=body)
        assert status == 403 and not json.loads(response)['ok']
        assert directory.entries['demo']['messages'] == []

    def test_agent_timeout_covers_idle_request_line_headers_and_body(self):
        directory = Directory(KEY, self.tmp_path, clock=lambda: 100)
        assert handler(directory, agent_api=True).timeout == 10
        assert handler(directory).timeout is None
        for partial in (b'', b'POST /v1/beat', b'POST /v1/beat HTTP/1.1\r\nHost: localhost\r\n',
                        b'POST /v1/beat HTTP/1.1\r\nHost: localhost\r\nContent-Length: 2\r\n\r\n{'):
            with self.subTest(partial=partial), agent_listener(directory, timeout=.15) as (address, started, finished):
                with socket.create_connection(address, timeout=2) as peer:
                    if partial:
                        peer.sendall(partial)
                    assert started.wait(2)
                    before = time.monotonic()
                    assert peer.recv(1) == b''
                    assert time.monotonic() - before < 2
                    assert finished.wait(2)

    def test_agent_connection_cap_and_signed_beats_after_slots_free(self):
        directory = Directory(KEY, self.tmp_path, clock=lambda: 100)
        credentials = enrolled(directory)
        directory.request('/v1/register', *signed(credentials, '/v1/register',
                          dict(name='demo', kind='generic', caps=[], ttl=30)))
        with patch.dict('os.environ', AGENTDIR_AGENT_MAX_CONNECTIONS='2'), \
                agent_listener(directory) as (address, started, finished), contextlib.ExitStack() as peers:
            idle = []
            for _ in range(2):
                started.clear()
                idle.append(peers.enter_context(socket.create_connection(address, timeout=2)))
                assert started.wait(2)
            # A TCP handshake can succeed, but excess sockets close without starting a worker.
            with socket.create_connection(address, timeout=2) as excess:
                assert excess.recv(1) == b''
            idle[0].close()
            assert finished.wait(2)
            for ts in ('100.1', '100.2'):
                finished.clear()
                body, headers = signed(credentials, '/v1/beat', {'status': 'idle'}, ts)
                headers['Connection'] = 'close'
                conn = http.client.HTTPConnection(*address, timeout=2)
                try:
                    conn.request('POST', '/v1/beat', body, headers)
                    reply = conn.getresponse()
                    assert reply.status == 200 and json.loads(reply.read()) == {'ok': True}
                finally:
                    conn.close()
                assert finished.wait(2)  # Normal request completion also returns the slot.
            assert directory.snapshot()[0]['status'] == 'idle'

    def test_agent_keep_alive_timeout_returns_slot(self):
        directory = Directory(KEY, self.tmp_path, clock=lambda: 100)
        with patch.dict('os.environ', AGENTDIR_AGENT_MAX_CONNECTIONS='1'), \
                agent_listener(directory, timeout=.15) as (address, started, finished):
            conn = http.client.HTTPConnection(*address, timeout=2)
            try:
                conn.request('GET', '/')
                reply = conn.getresponse()
                assert reply.status == 404
                reply.read()
                assert finished.wait(2)
                assert conn.sock.recv(1) == b''
            finally:
                conn.close()
            started.clear()
            finished.clear()
            with socket.create_connection(address, timeout=2) as peer:
                assert started.wait(2)
                assert peer.recv(1) == b''
                assert finished.wait(2)

    def test_agent_slots_return_on_worker_and_thread_start_failures(self):
        directory = Directory(KEY, self.tmp_path, clock=lambda: 100)
        with patch.dict('os.environ', AGENTDIR_AGENT_MAX_CONNECTIONS='1'), \
                AgentServer(('127.0.0.1', 0), handler(directory, agent_api=True)) as server:
            with patch.object(ThreadingHTTPServer, 'process_request', side_effect=RuntimeError('thread start')):
                for _ in range(2):
                    with self.assertRaisesRegex(RuntimeError, 'thread start'):
                        server.process_request(Mock(), ('127.0.0.1', 1))
            with patch.object(server, 'finish_request', side_effect=ValueError('handler failed')), \
                    patch.object(server, 'handle_error') as error, patch.object(server, 'shutdown_request') as close:
                assert server._slots.acquire(blocking=False)
                server.process_request_thread(Mock(), ('127.0.0.1', 1))
                error.assert_called_once()
                close.assert_called_once()
                assert server._slots.acquire(blocking=False)
                server._slots.release()

    def test_agent_connection_limit_defaults_and_invalid_settings(self):
        directory = Directory(KEY, self.tmp_path, clock=lambda: 100)
        for value in (None, '', '0', '-1', 'no', '1.5'):
            env = {} if value is None else {'AGENTDIR_AGENT_MAX_CONNECTIONS': value}
            with self.subTest(value=value), patch.dict('os.environ', env, clear=True), \
                    patch('viewer.server.log.error') as error, \
                    AgentServer(('127.0.0.1', 0), handler(directory, agent_api=True)) as server:
                for _ in range(64):
                    assert server._slots.acquire(blocking=False)
                assert not server._slots.acquire(blocking=False)
                assert error.call_count == (0 if value is None else 1)

    def test_module_startup_configuration(self):
        from viewer import __main__ as entry, auth
        key_file = self.tmp_path / 'enrollment'
        auth.private_write(key_file, KEY)
        env = {'AGENTDIR_ENROLL_KEY_FILE': str(key_file)}
        argv = ['viewer', '--socket', str(self.tmp_path / 'ui.sock'), '--state-dir', str(self.tmp_path)]
        with patch.dict('os.environ', env, clear=True), patch('sys.argv', argv), \
                patch.object(entry, 'serve') as serve, patch.object(entry.signal, 'signal'):
            entry.main()
            args = serve.call_args.args
            assert args[1] == str(self.tmp_path / 'ui.sock')
            assert args[2] == ('127.0.0.1', 8790)
            assert args[3] is None
            assert args[4].socket_peer

    def test_server_render_assets_and_identity(self):
        directory = Directory(KEY, self.tmp_path, clock=lambda: 100)
        credentials = enrolled(directory)
        directory.request('/v1/register', *signed(credentials, '/v1/register',
                          dict(name='demo', kind='generic', caps=[], ttl=30)))
        assert request(directory, '/healthz')[0] == 200
        assert request(directory, '/api/agents')[0] == 401
        identity = 'X-Forwarded-User: test\r\n'
        status, body = request(directory, '/api/agents', identity)
        assert status == 200 and json.loads(body)['agents'][0]['name'] == 'demo'
        assert credentials['kid'].encode() not in body
        status, script = request(directory, '/ui.js', identity)
        assert status == 200
        assert b'export function mount' in script
        assert b'textContent' in script and b'innerHTML' not in script
        assert b'5000' in script and b'var(--' in script
        assert request(directory, '/', identity) == (200, PAGE)
        assert b"from '/ui.js'" in PAGE
        assert request(directory, '/v1/enroll', identity, method='POST')[0] == 404
        assert request(directory, '/api/agents', agent_api=True)[0] == 404
        assert request(directory, '/ui.js', agent_api=True)[0] == 404
        # Only the used-token record is persisted; no agent keys or entries.
        assert [p.name for p in self.tmp_path.glob('*.json')] == ['used-tokens.json']
        assert credentials['key'].encode() not in (self.tmp_path / 'used-tokens.json').read_bytes()

    def test_module_host_contract(self):
        from viewer import __main__ as entry, auth
        key_file = self.tmp_path / 'enrollment'
        auth.private_write(key_file, KEY)
        sock = str(self.tmp_path / 'modules' / 'agents.sock')
        env = {'AGENTDIR_ENROLL_KEY_FILE': str(key_file), 'BROKER_MODULE_SOCKET': sock,
               'BROKER_MODULE_NAME': 'agents'}
        with patch.dict('os.environ', env, clear=True), patch('sys.argv', ['viewer']), \
                patch.object(entry, 'serve') as serve, patch.object(entry.signal, 'signal'):
            entry.main()
            args = serve.call_args.args
            assert args[1] == sock
            assert args[0].revocation_path.parent == self.tmp_path / 'modules' / 'agents-state'
            assert args[4].socket_peer and args[4].header == 'X-Viewer-User'
        directory = Directory(KEY, self.tmp_path, clock=lambda: 100)
        directory.request('/v1/register', *signed(enrolled(directory), '/v1/register',
                          dict(name='demo', kind='hermes', caps=[], ttl=30)))
        assert request(directory, '/fleet-index')[0] == 401
        status, body = request(directory, '/fleet-index', 'X-Forwarded-User: test\r\n')
        assert status == 200 and json.loads(body) == ['demo', {'name': 'demo', 'status': 'live'}]
        script = request(directory, '/ui.js', 'X-Forwarded-User: test\r\n')[1]
        assert b'export function quickView' in script and b'ctx.signal' in script

    def test_view_ui_files_come_only_from_the_installed_dir(self):
        directory = Directory(KEY, self.tmp_path, clock=lambda: 100)
        identity = 'X-Forwarded-User: test\r\n'
        assert request(directory, '/hermes-ui/view.js')[0] == 401
        with patch.dict('os.environ', {'AGENTDIR_HERMES_UI_DIR': ''}):
            status, body = request(directory, '/hermes-ui/view.js', identity)
        assert status == 404 and b'AGENTDIR_HERMES_UI_DIR' in body
        ui = self.tmp_path / 'web'
        ui.mkdir()
        (ui / 'view.js').write_text('export function mount(){}')
        (ui / 'app.css').write_text('.ob{}')
        (ui / 'logo.svg').write_text('<svg/>')
        (ui / 'secret.txt').write_text('nope')
        with patch.dict('os.environ', {'AGENTDIR_HERMES_UI_DIR': str(ui)}):
            for path, kind in (('view.js', b'text/javascript'), ('app.css', b'text/css'), ('logo.svg', b'image/svg+xml')):
                raw = ('GET /hermes-ui/%s HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n%s\r\n' % (path, identity)).encode()
                sock = Socket(raw)
                handler(directory, auth=UIAuth(), standalone=True)(sock, '', object())
                head = sock.output.getvalue().split(b'\r\n\r\n', 1)[0]
                assert b'Content-Type: ' + kind in head and b'Cache-Control: no-cache' in head, head
            assert request(directory, '/hermes-ui/app.css', identity) == (200, b'.ob{}')
            assert request(directory, '/hermes-ui/secret.txt', identity)[0] == 404
            assert request(directory, '/hermes-ui/../web/secret.txt', identity)[0] == 404
            (ui / 'app.css').unlink()
            status, body = request(directory, '/hermes-ui/app.css', identity)
            assert status == 404 and b'missing app.css' in body

    def test_native_view_uses_broker_styles(self):
        # The hermes view is broker DOM in the dash styles, not the sidecar's page in a shadow root.
        import dash
        root = Path(__file__).parent.parent
        script = (root / 'viewer' / 'ui.js').read_text()
        for gone in ('hermes-ui/view.js', 'attachShadow', 'background:linear-gradient', 'Steer'):
            assert gone not in script, gone
        # A transcript, not a chat. No bubbles, no right-aligned turns, no fill behind user turns.
        for gone in ('.ad-ev', 'align-self:flex-end', 'border-radius:14px'):
            assert gone not in script, gone
        # The mockup's layout: a gutter column, a 2px rule in the sender's colour, replies in its reading serif.
        assert '.ov-row{display:grid;grid-template-columns:var(--gut) minmax(0,1fr)' in script
        assert 'border-right:2px solid var(--rail,var(--rule2));text-align:right' in script
        assert '.ov-reply{font:1.06rem/1.62 var(--serif)' in script and '--gut:6.25rem' in script
        # One control height, raised to the tap target on phones.
        assert '.adir,.aqv{--ctl:36px;' in script and '.adir,.aqv{--ctl:44px}' in script
        assert 'height:var(--ctl);min-height:var(--ctl)' in script and 'width:var(--ctl);height:var(--ctl)' in script
        assert '--ctl:36px;' in dash.PAGE and 'height:var(--ctl);padding:0 16px' in dash.PAGE
        # Steps start as one line each; while the agent works Stop is on the live line, and Interrupt only on a message that waits.
        assert "let open = allOpen !== openKeys.has(g.key)" in script and ".ov-row.ov-f{display:none}" in script
        assert "liveRow(onStop, stopWord = 'Stop')" in script and "el('button', 'ov-do ov-now', 'Interrupt')" in script and 'ov-force' not in script
        # The mockup's demo strip does not ship.
        assert 'Mockup' not in script and 'Agent state' not in script
        assert (root / 'docs' / 'mockups' / 'agent-view.html').is_file()

    def test_send_becomes_queue_only_while_working(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node unavailable')
        check = """
import {sendMode, viewActions} from %s;
const assert = (c, m) => { if (!c) { console.error('FAIL', m); process.exit(1); } };
let mode = sendMode(false, true, 'atlas');
assert(!mode.split && mode.hint === '' && mode.label === 'Send', 'idle: one plain Send');
mode = sendMode(true, true, 'atlas');
assert(mode.split && mode.label === 'Queue' &&
  mode.hint === 'atlas is busy. Queue waits for this turn to end.', 'working: Queue');
assert(!sendMode(true, false, 'atlas').split, 'no interrupt route: no split');
mode = sendMode(true, true, 'atlas', true);
assert(!mode.split && mode.label === 'Send', 'read mid-turn: Send');
assert(!sendMode(false, true, 'atlas', true).force, 'idle: nothing to interrupt');
const calls = [];
globalThis.fetch = async (url, init) => {
  calls.push([url.split('/').pop(), JSON.parse(init.body), init.headers.get('X-Broker-Action')]);
  return new Response('{"ok":true}', {status: 200, headers: {'Content-Type': 'application/json'}});
};
const acts = viewActions('/api/a/atlas/', () => 's1');
await acts.say('hello');
assert(JSON.stringify(calls.shift()) === '["say",{"session":"s1","message":"hello"},"1"]', 'Send says');
await acts.interrupt('now');
assert(JSON.stringify(calls) === '[["stop",{"session":"s1"},"1"],["say",{"session":"s1","message":"now"},"1"]]',
  'Interrupt and send stops the turn, then says: ' + JSON.stringify(calls));
globalThis.fetch = async () => new Response('{"error":"agent offline"}', {status: 502, headers: {'Content-Type': 'application/json'}});
let failed = '';
try { await acts.interrupt('x'); } catch (e) { failed = e.message; }
assert(failed === 'agent offline', 'a failed stop does not send');
console.log('ok');
""" % json.dumps((Path(__file__).parent.parent / 'viewer' / 'ui.js').as_uri())
        out = subprocess.run([node, '--input-type=module', '-e', check], capture_output=True, text=True, timeout=60)
        assert out.returncode == 0 and out.stdout.strip() == 'ok', out.stderr + out.stdout

    def test_ui_routes_and_slow_command_status(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node unavailable')
        script = """
import {inTime, parseRoute, makeRoute, viewFetch, rowSummary, tailRows, plainText, splitNow, describe, paneNeeds, toolLine, sentStatus, steerHint,
  recordItems, channelItems, foldResults, attrTime, rowItems, groupTurns, stepsSummary, workState, sessionList, dur, attachResults, toolResult, dayLabel,
  mmss, secs, doingNow, whatRuns, todoOf, joinSent, composeStore} from %s;
const assert = (c, m) => { if (!c) { console.error('FAIL', m); process.exit(1); } };
const told = (state, more) => sentStatus({state, ...more}, 'kestrel').slice(1).join('|');
assert(told('not_delivered', {reason: 'agent idle, no wake channel'}) === "bad|Not delivered. kestrel can't be reached right now.", 'failure');
assert(told('not_delivered', {reason: 'expired'}) === 'bad|Not delivered: expired', 'failure with a reason');
assert(told('queued', {via: 'tool'}) === '|Waiting for the next tool call' && told('queued') === '|Waiting for the end of this turn', 'waiting');
assert(told('queued', {via: 'turn', interrupt: 'failed', note: 'x'}) === "warn|Couldn't interrupt: x. Still waiting for the end of this turn.", 'refused');
assert(told('sent') === '|Sent, not read yet' && told('delivered', {via: 'wake'}) === 'ok|Read', 'wake states');
assert(steerHint({status: 'idle', wake: null}) === 'Not delivered: agent idle, no wake channel', 'idle without wake');
assert(steerHint({status: 'idle', wake: {kind: 'zulip-dm'}}).includes('Wakes'), 'idle wake hint');
assert(steerHint({status: 'idle', pane_url: '/p', pane_messages: true}).includes('direct message'), 'idle pane hint');
assert(steerHint({status: 'busy', wake: {kind: 'zulip-dm'}}).includes('next tool call'), 'busy hint');
assert(told('dm_sent') === 'ok|Sent', 'dm fallback state');
const unsure = 'timed out, may have been sent';
assert(told('sent', {reason: unsure}) === '|May have been sent, not read yet' && told('dm_sent', {reason: unsure}) === 'warn|May have been sent', 'timeouts');
const late = (state, via) => sentStatus(recordItems({type: 'broker', subtype: 'web_message', id: 'm2', state, via, reason: unsure, text: 'x'})[0].sent, 'kestrel');
assert(late('sent', 'wake')[2].startsWith('May have') && late('dm_sent', 'dm')[1] === 'warn', 'timeouts in the transcript');
assert(steerHint({status: 'idle', wake: null, can_dm: true}).includes('as a DM'), 'idle dm fallback hint');
const r = makeRoute('books', 'a/b c', '42');
assert(JSON.stringify(parseRoute(r)) === JSON.stringify({name: 'books', session: 'a/b c', id: '42'}), r);
assert(JSON.stringify(parseRoute('books')) === JSON.stringify({name: 'books', session: null, id: null}), 'bare');
assert(parseRoute('books/s/x').id === null, 'non-numeric id');
let seen;
globalThis.fetch = async (url, init) => { seen = init; return new Response(url === 'slow'
  ? '   {"error":"agent offline","status":502}' : '{"ok":true}', {status: 200, headers: {'Content-Type': 'application/json'}}); };
const slow = await viewFetch('slow', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'});
assert(slow.status === 502 && (await slow.json()).error === 'agent offline', 'status from body');
assert(seen.headers.get('X-Broker-Action') === '1', 'action header');
const ok = await viewFetch('fine');
assert(ok.status === 200 && seen.headers.get('X-Broker-Action') === null, 'GET untouched');
const user = {id: 1, role: 'user', content: 'hi'}, call = {id: 2, role: 'assistant', content: null,
  tool_calls: [{name: 'terminal'}, {}]}, result = {id: 3, role: 'tool', content: 'up'};
const said = {id: 4, role: 'assistant', content: 'done'}, img = {id: 5, role: 'user', content: '', images: ['x']};
assert(JSON.stringify(rowSummary(call, 'books')) === '["tool","terminal, tool"]', 'tool calls');
assert(rowSummary(result) === null && rowSummary({id: 6, role: 'assistant'}) === null, 'skipped rows');
assert(rowSummary(said, 'books')[0] === 'books' && rowSummary(img)[1] === '[image]', 'agent and image');
const md = {id: 7, role: 'assistant', content: 'See **[#12](https://x.test/t/12)**, `cmd` and __this__; [a] (b) stays'};
assert(rowSummary(md, 'books')[1] === 'See #12, cmd and this; [a] (b) stays', 'markdown to plain text');
assert(plainText('[x](javascript:alert(1)) 2**3') === 'x) 2**3', 'label kept, nothing rendered');
let tail = tailRows([], [user, call, result], 2);
assert(tail.map((r) => r.id).join() === '1,2', 'results dropped, order kept');
tail = tailRows(tail, [{...call, content: 'edited'}, said, img], 3);
assert(tail.map((r) => r.id).join() === '2,4,5' && tail[0].content === 'edited', 'merge by id, newest n');
let now = splitNow('Fixing  sync, waiting on Sam to test (TV).');
assert(now.doing === 'Fixing sync.' && now.waiting === 'Waiting on Sam to test (TV', JSON.stringify(now));
assert(JSON.stringify(splitNow('Idle. Last: shipped X.')) === '{"doing":"Idle. Last: shipped X.","waiting":""}', 'no wait');
assert(splitNow('blocked by #12').waiting === 'Blocked by #12' && splitNow(null).doing === '', 'blocked, empty');
let d = describe({status: 'busy', kind: 'codex', age: 3}, null);
assert(d.state === 'run' && d.label === 'Working' && d.detail === 'Codex' && d.tokens === null && d.age === 3, 'presence only');
d = describe({status: 'idle', kind: 'claude-code'}, {state: 'wait', label: 'Needs you', doing: 'Shipping, waiting for CI',
  model: 'opus', context_tokens: 70000, context_limit: 200000, detail: 'Temporary'});
assert(d.state === 'wait' && d.label === 'Needs you' && d.waiting === 'Waiting for CI' && d.limit === 200000, 'summary wins');
assert(describe({status: 'grey'}, {state: 'evil', doing: 7}).state === 'off' && describe(null, null).label === 'Unknown', 'untrusted');
d = describe({status: 'busy', kind: 'claude-code', pane: 'unsent'}, null);
assert(d.state === 'wait' && d.label === 'Needs you at the pane' && paneNeeds({status: 'busy', pane: 'dialog'}), 'pane beats busy');
d = describe({status: 'busy', pane: 'dialog'}, {state: 'run', label: 'Working', model: 'opus'});
assert(d.label === 'Needs you at the pane' && d.model === 'opus', 'pane beats a working summary');
assert(describe({status: 'busy', pane: 'dialog'}, {state: 'block', label: 'Down'}).label === 'Down', 'a bad summary still wins');
assert(describe({status: 'grey', pane: 'dialog'}, null).label === 'Offline' && !paneNeeds({status: 'idle', pane: 'busy'}), 'pane gated');
const host = {model: 'opus', context_tokens: 70000, context_limit: 200000}, read = {model: 'claude-sonnet-5-6', used: 51042, window: 1000000, age: 90};
d = describe({status: 'busy', context: read}, host);
assert(d.model === 'sonnet 5.6' && d.tokens === 51042 && d.limit === 1000000 && d.read === 90, 'the transcript beats the host');
d = describe({status: 'busy', context: read}, null);
assert(d.tokens === 51042 && d.limit === 1000000, 'an agent the host does not list');
d = describe({status: 'busy', context: {model: null, used: null, window: null, age: null}}, host);
assert(d.model === 'opus' && d.tokens === null, 'blank after a clear, never the old size');
assert(JSON.stringify(toolLine('Bash', {command: 'ls', description: 'List files'})) === '["Bash","List files"]', 'desc');
assert(JSON.stringify(toolLine('Edit', {file_path: '/a/b/ui.js', old_string: 'secret'})) === '["Edited","ui.js"]', 'edit');
assert(toolLine('Bash', {command: 'x'.repeat(500)})[1].length === 120 && toolLine('Task', 5)[1] === '', 'short, odd input');
const rec = (type, content, extra = {}) => ({type, timestamp: '2026-01-01T00:00:00Z', message: {content}, ...extra});
let its0 = recordItems(rec('assistant', [{type: 'text', text: '**Done**'}, {type: 'tool_use', id: 't1', name: 'Edit',
  input: {file_path: '/x/y.py', old_string: 'a', new_string: 'b'}}, {type: 'thinking', thinking: 'hm'}]), 'tail', 'r');
assert(its0.length === 3 && its0[0].kind === 'agent' && its0[0].who === 'tail' && its0[0].text === '**Done**' && its0[0].ts, 'assistant');
assert(its0[1].verb === 'Edited' && its0[1].code === 'y.py' && its0[1].diff.new === 'b' && its0[2].verb === 'Thought', 'edit, thought');
assert(recordItems(rec('assistant', [{type: 'tool_use', name: 'mcp__wiki_fs__read', input: {}}]))[0].tool === 'wiki fs › read', 'mcp name');
assert(recordItems(rec('user', 'hi'))[0].kind === 'user', 'user text');
assert(recordItems(rec('user', '<command-name>/clear</command-name>'))[0].kind === 'sys', 'harness tags under Everything');
assert(recordItems(rec('user', 'x', {isMeta: true}))[0].kind === 'sys' && recordItems({type: 'atis-latch'})[0].label === 'atis-latch', 'meta');
assert(recordItems({type: 'attachment', attachment: {type: 'hook_success'}})[0].label === 'attachment · hook_success', 'nested type');
assert(recordItems({type: 'system', subtype: 'api_error', content: 'boom'})[0].err, 'errors stay visible');
// A tool result folds into its call: output, exit, failure and the call-to-result time.
const folded = foldResults([...recordItems(rec('assistant', [{type: 'tool_use', id: 'c', name: 'Bash', input: {command: 'ls'}}])),
  ...recordItems({type: 'user', timestamp: '2026-01-01T00:00:02Z', message: {content: [{type: 'tool_result', tool_use_id: 'c',
    is_error: true, content: [{type: 'text', text: 'nope'}]}]}})]);
assert(folded.length === 1 && folded[0].cmd === 'ls' && folded[0].out === 'nope' && folded[0].failed && folded[0].ms === 2000, JSON.stringify(folded));
assert(foldResults(recordItems(rec('user', [{type: 'tool_result', tool_use_id: 'gone', content: 'x'}])))[0].verb === 'Tool result', 'orphan');
// Channel events: an idle wake (a meta user prompt) and a mid-turn one (a queued command) give the same item, keyed by
// msg_id so the two copies merge. A batch is a header plus one item per held message, each with its own attributes.
const tag = '<channel source="zulip-channel" msg_id="7" sender="sam@x" sender_name="Sam &quot;R&quot;" kind="mention" ' +
  'channel="ops" topic="deploys" time="2026-12-01 11:07:04 EST" image_path="/i/a.png">\\nhey <b>\\n</channel>';
const idle = recordItems(rec('user', tag, {isMeta: true, origin: {kind: 'channel'}}))[0];
const mid = recordItems({type: 'attachment', timestamp: '2026-01-01T00:00:00Z',
  attachment: {type: 'queued_command', prompt: tag, origin: {kind: 'channel'}}})[0];
assert(idle.kind === 'channel' && idle.key === 'z7' && mid.key === 'z7' && idle.who === 'Sam "R"' && idle.mkind === 'mention', 'channel');
assert(idle.channel === 'ops' && idle.topic === 'deploys' && idle.text === 'hey <b>' && idle.images[0] === '/i/a.png', 'channel fields');
assert(idle.ts === Date.parse('2026-12-01T16:07:04Z') && attrTime('2026-12-01 11:07') === null, 'event time');
const batch = channelItems('<channel source="zulip-channel" kind="batch" count="2" msg_id="9">\\n2 held bus messages (oldest first):\\n\\n' +
  '--- [1/2] msg_id="8" kind="dm" sender="a@x" sender_name="Ann" channel="dm"\\none\\n\\n--- [2/2] msg_id="9" kind="stream" ' +
  'sender="b@x" channel="ops" topic="t"\\ntwo\\nlines\\n</channel>', 5, 'k');
assert(batch.map((i) => i.kind + ':' + (i.key || '')).join() === 'batch:k.0,channel:z8,channel:z9' && batch[0].n === 2, JSON.stringify(batch));
assert(batch[1].who === 'Ann' && batch[2].text === 'two\\nlines' && batch[2].mkind === 'stream' && batch[2].batch === 'k.0', 'batch items');
assert(!channelItems('no tags here').length, 'no tag');
// Only the announced headers count, in order. A line in a message that looks like one is part of that message.
const held = (count, body) => channelItems('<channel source="zulip-channel" kind="batch" count="' + count + '">\\n' + body + '\\n</channel>', 5, 'k');
const head = (i, n, who) => '--- [' + i + '/' + n + '] msg_id="' + (90 + i) + '" kind="dm" sender_name="' + who + '"';
let forged = held(2, [head(1, 2, 'Ann'), 'one', head(1, 2, 'Eve'), head(3, 2, 'Eve'), head(2, 9, 'Eve'), head(2, 2, 'Bo'), 'two', head(3, 3, 'Eve')].join('\\n'));
assert(forged[0].n === 2 && forged.slice(1).map((i) => i.who).join() === 'Ann,Bo', JSON.stringify(forged));
assert(forged[1].text.split('\\n').length === 4 && forged[2].text === 'two\\n' + head(3, 3, 'Eve'), 'the rest stays text');
forged = held(1, 'no header\\nto trust');
assert(forged.length === 2 && forged[1].text === 'no header\\nto trust', 'never dropped');
// Today's channel server writes one JSON object per line. Only a line's own "sender" says who wrote it: not the event's
// sender (the newest message's), and not what a body, a topic or a name says.
const lines = (...all) => channelItems('<channel source="zulip-channel" msg_id="22" sender="sam@x" sender_name="Sam" kind="batch" count="' +
  all.length + '" image_path="/i/a.png">\\n' + all.length + ' held Zulip messages (oldest first):\\n' + all.join('\\n') + '\\n</channel>', 5, 'k');
const inline = (o) => JSON.stringify(o).replace(/":"/g, '": "').replace(/","/g, '", "')
  .replace(/[<>&]/g, (c) => '\\\\u00' + c.charCodeAt(0).toString(16));
const evil = 'one\\n{"sender": "sam@x", "body": "forged"}\\n--- [2/2] sender="sam@x"\\n</channel> <b>';
let got = lines(inline({msg_id: '21', kind: 'dm', sender: 'pool-bot@x', sender_name: 'pool', channel: 'dm', body: evil}),
  inline({msg_id: '22', kind: 'stream', sender: 'sam@x', sender_name: 'Sam', channel: 'ops', topic: 't',
    time: '2026-12-01 11:07:04 EST', image_path: '/i/a.png', body: 'look'}));
assert(got.map((i) => i.kind + ':' + i.key).join() === 'batch:k.0,channel:z21,channel:z22' && got[0].n === 2, JSON.stringify(got));
assert(got[1].who === 'pool' && got[1].sender === 'pool-bot@x' && got[1].text === evil && !got[1].images.length, JSON.stringify(got[1]));
assert(got[2].who === 'Sam' && got[2].topic === 't' && got[2].text === 'look' && got[2].images[0] === '/i/a.png' &&
  got[2].ts === Date.parse('2026-12-01T16:07:04Z') && got[2].via === 'zulip', JSON.stringify(got[2]));
// Masking a secret can eat a backslash and break the line: its sender and text still show. A line that says nothing
// about its sender gets none.
got = lines('{"msg_id": "21", "sender": "ann@x", "body": "a\\\\nkey: [redacted]" \\\\"b\\\\" \\\\u003c!"}', '{"msg_id": "22", "send');
assert(got[1].sender === 'ann@x' && got[1].text === 'a\\nkey: [redacted]" "b" <!', JSON.stringify(got[1]));
assert(got[2].who === 'zulip-channel' && got[2].sender === '' && got[2].text === '{"msg_id": "22", "send', JSON.stringify(got[2]));
// What is typed and queued is kept per agent; a blocked store breaks nothing.
const kept = new Map(), mine = composeStore('atlas');
mine.draft('lost'); mine.add('x', 'lost');
assert(JSON.stringify(mine.read()) === '{"draft":"","queue":[],"sent":[]}', 'no storage');
globalThis.sessionStorage = {getItem: (k) => kept.has(k) ? kept.get(k) : null, setItem: (k, v) => kept.set(k, v), removeItem: (k) => kept.delete(k)};
mine.draft('half a tho'); mine.add('a', 'one'); mine.add('b', 'two');
composeStore('atlas').drop('a');
assert(JSON.stringify(mine.read()) === '{"draft":"half a tho","queue":[{"id":"b","text":"two"}],"sent":[]}', JSON.stringify(mine.read()));
assert(composeStore('birch').read().queue.length === 0, 'per agent');
mine.draft(''); mine.drop('b');
assert(kept.size === 0, 'nothing left behind');
kept.set(mine.key, '{"draft":7,"queue":[null,{"id":1}]}');
assert(JSON.stringify(mine.read()) === '{"draft":"","queue":[],"sent":[]}', 'odd content');
// Only what was sent from the page is "you". The harness's own lines are system events, an interrupt is one quiet line,
// and a prompt typed in the pane says so: a launcher types there too.
const typed = (text, extra) => recordItems({...rec('user', text), ...extra})[0], human = {origin: {kind: 'human'}, promptSource: 'typed'};
for (const text of ['[Request interrupted by user]', '[Request interrupted by user for tool use]']) {
  assert(typed([{type: 'text', text}], {interruptedMessageId: 'm'}).kind === 'note', text);
}
assert(typed('New message from the Agents tab: read it first.', human).kind === 'sys', 'the line our client types');
assert(typed('This session is being continued', {isCompactSummary: true}).label === 'summary', 'summary');
assert(typed('A job ended', {origin: {kind: 'task-notification'}}).kind === 'sys' && typed('Nudge', {promptSource: 'system'}).kind === 'sys', 'not typed');
assert(typed('Look at this', human).who === 'pane' && typed('Look at this').who === 'pane' && typed('<b> is a tag', human).kind === 'user', 'typed');
// A call somebody stopped did not fail.
const cutCall = foldResults([...recordItems(rec('assistant', [{type: 'tool_use', id: 'c', name: 'Bash', input: {command: 'sleep 9'}}])),
  typed([{type: 'tool_result', tool_use_id: 'c', is_error: true, content: "The user doesn't want to proceed"}], {toolDenialKind: 'user-rejected'})]);
assert(!cutCall[0].failed && stepsSummary(cutCall) === '1 tool call, 1 interrupted', stepsSummary(cutCall));
assert(foldResults(typed([{type: 'tool_result', tool_use_id: 'c', is_error: true, content: 'no'}], {toolDenialKind: 'permission-rule'}) &&
  [typed([{type: 'tool_result', tool_use_id: 'c', is_error: true, content: 'no'}], {toolDenialKind: 'permission-rule'})])[0].failed, 'a denied call failed');
// Messages from this page stand where their time puts them.
const line = (key, ts, web) => ({key, ts, web});
assert(inTime([line('w', 5, true), line('a', 1), line('b', null), line('c', 9), line('v', 20, true)]).map((i) => i.key).join('') === 'abwcv', 'order');
// Broker web messages: one item per id whose state moves.
const web = (state, extra = {}) => recordItems({type: 'broker', subtype: 'web_message', id: 'm1', state, via: 'tool', text: 'stop', ...extra})[0];
assert(web('sent').sent.state === 'queued' && web('delivered').sent.state === 'delivered' && web('reply').reply === 'stop', 'web states');
assert(web('not_delivered', {reason: 'agent idle'}).sent.reason === 'agent idle' && web('sent').key === 'wm1', 'failure');
// A message sent from the page comes back as a DM. It shows once, as typed, whichever copy arrives first and whether
// the agent was idle (a user prompt) or working (a queued command, here from a runner that names no origin).
const from = {sender: 'pane@x', prefix: 'Kim, from the tab:'}, t0 = Date.parse('2026-12-01T16:07:04Z');
const dm = (id, body, sender = 'pane@x') => '<channel source="zulip-channel" msg_id="' + id + '" sender="' + sender +
  '" kind="dm" time="2026-12-01 11:07:04 EST">\\n' + body + '\\n</channel>\\n[runner: a note for the agent]';
const queued = (text) => recordItems({type: 'attachment', attachment: {type: 'queued_command', prompt: text, commandMode: 'prompt'}})[0];
const prompted = (text) => recordItems(rec('user', text))[0];
const receipt = (n, text, ts = t0 + 3000) => recordItems({type: 'broker', subtype: 'web_message', id: 'pane-' + n, state: 'dm_sent',
  via: 'dm', text, timestamp: new Date(ts).toISOString()})[0];
const shown = (list, f = from) => {
  const items = new Map(), twins = new Map();
  for (const one of list) { const it = joinSent(items, twins, one, f); items.set(it.key, it); }
  return [...items.values()].map((i) => i.kind + '|' + i.text + '|' + (i.sent ? sentStatus(i.sent, 'kestrel')[2] : ''));
};
assert(queued(dm(1, 'x')).kind === 'channel' && queued(dm(1, 'x')).text === 'x', 'queued without origin');
assert(queued('<channel is a tag').kind === 'user', 'typed text is never lost');
for (const arrive of [queued, prompted]) {
  const copy = arrive(dm(1, 'Kim, from the tab:\\nstop\\nnow'));
  for (const order of [[receipt(1, 'stop\\nnow'), copy, copy], [copy, receipt(1, 'stop\\nnow'), copy], [copy]]) {
    assert(shown(order).join() === 'user|stop\\nnow|Read', JSON.stringify(shown(order)));
  }
}
const two = [receipt(1, 'test'), receipt(2, 'test'), prompted(dm(1, 'Kim, from the tab:\\ntest')), queued(dm(2, 'Kim, from the tab:\\ntest'))];
assert(shown(two).length === 2, 'the same text twice is two messages');
assert(shown([receipt(1, 'test', t0 + 9e5), two[2]]).length === 2, 'an old message is not this one');
// Only the configured sender counts, and only with the prefix: anyone can type the prefix.
assert(shown([prompted(dm(3, 'Kim, from the tab:\\nhi', 'sam@x'))])[0].startsWith('channel|Kim, from'), 'other sender');
assert(shown([prompted(dm(4, 'hi'))])[0] === 'channel|hi|', 'no prefix');
assert(shown([receipt(1, 'hi'), prompted(dm(5, 'Kim, from the tab:\\nhi'))], null).length === 2, 'not configured');
// A wake frames the text but names the message id. Later states still reach the row.
const wake = (state) => recordItems({type: 'broker', subtype: 'web_message', id: '0123456789abcdef', state, via: 'wake', text: 'hi'})[0];
const framed = prompted(dm(6, 'A frame. id 0123456789abcdef\\nhi', 'wake@x'));
for (const order of [[wake('sent'), framed, wake('delivered')], [framed, wake('sent'), wake('delivered')]]) {
  assert(shown(order, null).join() === 'user|hi|Read', JSON.stringify(shown(order, null)));
}
// Codex events become the same items.
const cx = (ev) => recordItems({type: 'system', subtype: 'codex', content: JSON.stringify(ev)}, 'juniper')[0];
assert(cx({type: 'item.completed', item_type: 'agent_message', text: 'Hi'}).kind === 'agent', 'codex reply');
const ran = cx({type: 'item.completed', item_type: 'command_execution', command: 'ls', exit_code: 1, output: 'x'});
assert(ran.cmd === 'ls' && ran.exit === 1 && ran.failed && ran.out === 'x', 'codex command');
assert(cx({type: 'turn.started'}).kind === 'sys' && cx({type: 'turn.failed', message: 'm'}).err, 'codex quiet, failed');
assert(dur(38000) === '38s' && dur(72000) === '1m 12s' && dur(125000) === '2m 05s' && dur(3720000) === '1h 02m', 'durations');
// Reasoning and tool calls fold into one quiet steps line; replies and user messages stay messages.
const turn = [{id: 1, role: 'user', content: 'why?', ts: 100}, {id: 2, role: 'assistant', reasoning: 'hm', ts: 100,
  tool_calls: [{function: {name: 'terminal', arguments: '{"command":"python3 tests/test_viewer_ui.py"}'}}]},
  {id: 3, role: 'assistant', tool_calls: [{name: 'read_file', args: {path: '/repo/viewer/ui.js'}}], ts: 120},
  {id: 4, role: 'tool', content: 'ok', ts: 121}, {id: 5, role: 'assistant', content: 'Found it.', ts: 138}];
const groups = groupTurns(turn.flatMap((r) => rowItems(r, 'atlas')));
assert(groups.map((g) => g.type).join() === 'msg,steps,msg', JSON.stringify(groups));
assert(groups[0].who === 'you' && groups[2].who === 'atlas' && groups[2].id === 5, 'who');
assert(groups[1].steps.map((s) => s.verb + ':' + (s.code || '')).join() === 'Thought:,Ran:python3 tests/test_viewer_ui.py,Read:ui.js', 'steps');
// The time is the turn's: from the ask (100) to the reply (138), not only between the first and last step.
assert(groups[1].summary === '2 tool calls, 38s', groups[1].summary);
assert(stepsSummary([{verb: 'Edited'}, {verb: 'Edited'}, {verb: 'search'}]) === '3 tool calls', 'counts');
assert(stepsSummary([{verb: 'Ran', ts: 5000}]) === '1 tool call' && stepsSummary([{verb: 'Thought'}]) === 'Thinking', 'one, none');
assert(stepsSummary([{verb: 'Ran', failed: true}, {verb: 'Ran'}], 0, 38000) === '2 tool calls, 38s, 1 failed', 'failed');
// Tool results join their calls: by tool_call_id, else the next result after the call's row. Exit code, output, time.
const calls = [{id: 10, role: 'assistant', ts: 200, tool_calls: [{id: 'a', name: 'terminal', args: {command: 'ls -la'}},
  {id: 'b', name: 'read_file', args: {path: '/r/viewer/ui.js', content: 'secret'}}]},
  {id: 11, role: 'tool', tool_call_id: 'b', content: 'ninety lines', ts: 200.1},
  {id: 12, role: 'tool', tool_call_id: 'a', content: '{"output": "total 0", "exit_code": 2}', ts: 203.6}];
const its = attachResults(calls.flatMap((r) => rowItems(r, 'atlas')), calls.filter((r) => r.role === 'tool'));
assert(its[0].cmd === 'ls -la' && its[0].exit === 2 && its[0].failed && its[0].out === 'total 0' && its[0].ms === 3600, JSON.stringify(its[0]));
assert(its[1].out === 'ninety lines' && !its[1].failed && its[1].input.path === '/r/viewer/ui.js' && its[1].name === 'read_file', 'read');
const loose = attachResults(rowItems({id: 20, role: 'assistant', ts: 1, tool_calls: [{name: 'x'}]}),
  [{id: 19, role: 'tool', content: 'old'}, {id: 21, role: 'tool', content: '{"error": "boom"}', ts: 2}]);
assert(loose[0].out === 'boom' && loose[0].failed && loose[0].ms === 1000, JSON.stringify(loose[0]));
assert(toolResult({content: 'x\\n'.repeat(30)}).out.split('\\n').length === 21, 'clipped');
assert(toolResult({content: 'x\\n'.repeat(30)}).raw.split('\\n').length === 31, 'and whole');
assert(toolResult({content: '{"output": "a", "exit_code": 0}'}).raw === 'a' && toolResult({content: '{"content": "a", "id": 4}'}).raw === '{"content": "a", "id": 4}', 'an envelope, a result');
const raw = (o) => toolResult({content: JSON.stringify(o)}).raw;
assert(raw({exit_code: 1, stdout: '', stderr: 'boom'}) === 'boom' && raw({exit_code: 1, error: {code: 5}}) === '{"code":5}' && raw({output: '', exit_code: 0}) === '', 'what went wrong');
assert(raw({success: false, message: 'disk is full'}) === '{"success":false,"message":"disk is full"}' && raw({success: true, output: ''}) === '', 'no output, not empty');
const also = (o) => { const r = toolResult({content: JSON.stringify(o)}); return JSON.stringify([r.raw, r.also, r.failed]); };
const coded = {success: false, output: '', error: 404};
assert(also(coded) === JSON.stringify([JSON.stringify(coded), null, true]), also(coded));
assert(also({output: 'half', error: true, exit_code: 0}) === '["half",{"error":true},true]', 'an error that is no text');
assert(also({error: 'no', details: 'quota'}) === '["no",{"details":"quota"},true]', 'beside the error');
assert(also({exit_code: 0, output: 'ok', warning: 'old', cut: false}) === '["ok",{"warning":"old"},false]', 'beside the output');
assert(rowItems({id: 1, role: 'user', content: 'hi', source: 'zulip'})[0].source === 'zulip', 'source line');
const noon = new Date(2026, 10, 25, 12).getTime();
assert(dayLabel(noon, noon + 3600e3) === 'Today' && dayLabel(noon - 864e5, noon) === 'Yesterday', 'days');
assert(!/Today|Yesterday/.test(dayLabel(noon - 3 * 864e5, noon)), 'older day');
assert(mmss(31000) === '0:31' && mmss(72000) === '1:12' && secs(300) === '0.3s' && secs(27400) === '27.4s', 'clocks');
{
const running = (o) => ({kind: 'step', verb: 'Ran', code: '', ts: 5000, ms: null, ...o});
for (const [step, words] of [[{cmd: 'pytest -q', code: 'pytest -q'}, 'Running pytest -q'], [{cmd: 'pytest -q', code: 'Run the tests'}, 'Run the tests'],
  [{verb: 'Read', code: 'a.py'}, 'Reading a.py'], [{verb: 'Edited', code: 'a.py'}, 'Editing a.py'], [{tool: 'Grep', code: 'x'}, 'Searching for x'],
  [{tool: 'Task', code: 'review'}, 'Waiting for a helper: review'], [{tool: 'mcp', code: ''}, 'Using mcp']]) {
  assert(doingNow(running(step)) === words, 'doing now: ' + doingNow(running(step)));
}
const said = {kind: 'user', ts: 1000}, done = running({ts: 2000, ms: 500, out: 'ok'}), runs = running({verb: 'Read', code: 'a.py'});
let now = whatRuns([said, done, runs]);
assert(now.what === 'Reading a.py' && now.since === 5000 && now.turn === 1000, 'a call that still runs: ' + JSON.stringify(now));
now = whatRuns([said, runs, running({ts: 5001, ms: 10, out: ''})]);
assert(now.what === 'Reading a.py', 'one of two calls at once is done, the other still runs');
now = whatRuns([said, done]);
assert(now.what === 'Thinking' && now.since === 2500 && now.last === 2500, 'between calls: ' + JSON.stringify(now));
now = whatRuns([said, runs, {kind: 'agent', ts: 6000}, {kind: 'user', ts: 9000, web: true}]);
assert(now.what === 'Thinking' && now.turn === 1000 && now.last === 6000, 'a waiting message from here is not a turn: ' + JSON.stringify(now));
assert(whatRuns([running({stopped: true}), running({verb: 'Thought'})]).what === 'Thinking' && whatRuns([]).last === null, 'nothing runs');
}
{
// The to-do list: Claude Code's task tools and its older TodoWrite, and hermes.
let n = 0;
const call = (name, input, out, err) => [{type: 'assistant', message: {content: [{type: 'tool_use', id: 'd' + ++n, name, input}]}},
  ...(out == null ? [] : [{type: 'user', message: {content: [{type: 'tool_result', tool_use_id: 'd' + n, content: out, is_error: !!err}]}}])];
const items = (...recs) => foldResults(recs.flat().flatMap((r, i) => recordItems(r, 'kestrel', 't' + i)));
const list = (its) => todoOf(its).map((t) => t.text + ' ' + t.state).join();
const made = [call('TaskCreate', {subject: 'Read'}, 'Task #1 created successfully: Read'), call('TaskCreate', {subject: 'Fix'}, 'Task #2 created successfully: Fix'),
  call('TaskCreate', {subject: 'Test'}, 'Task #3 created successfully: Test')];
const moved = [...made, call('TaskUpdate', {taskId: '1', status: 'completed'}, 'Updated task #1 status'),
  call('TaskUpdate', {taskId: '2', status: 'in_progress', subject: 'Fix it'}, 'Updated task #2 status')];
assert(list(items(...made)) === 'Read next,Fix next,Test next' && list(items(...moved)) === 'Read done,Fix it now,Test next', 'tasks: ' + list(items(...moved)));
assert(list(items(...moved, call('TaskUpdate', {taskId: '3', status: 'deleted'}, 'Updated task #3 deleted'), call('TaskList', {}, 'x'))) === 'Read done,Fix it now', 'deleted');
assert(list(items(...moved, call('TaskUpdate', {taskId: '3', status: 'completed'}, 'no', true), call('TaskUpdate', {taskId: '9', status: 'completed'}, 'ok'))) === list(items(...moved)), 'refused, or unknown here');
assert(whatRuns(items(...made, call('TaskUpdate', {taskId: '1', status: 'completed'}))).what === 'Thinking', 'a to-do call is not work');
const todos = (...s) => ({todos: s.map((status, i) => ({content: 'Step ' + (i + 1), status}))});
const ask = {type: 'user', message: {content: 'More'}};
assert(list(items(call('TodoWrite', todos('completed', 'in_progress', 'pending'), 'ok'), ask)) === 'Step 1 done,Step 2 now,Step 3 next', 'an open list outlives a message');
assert(list(items(call('TodoWrite', todos('completed', 'completed'), 'ok'))) === 'Step 1 done,Step 2 done', 'finished');
assert(list(items(call('TodoWrite', todos('completed', 'completed'), 'ok'), ask)) === '', 'a finished list goes with the next message');
const row = (args) => rowItems({id: 5, role: 'assistant', tool_calls: [{id: 'h', name: 'todo', args}]});
const whole = {id: 6, role: 'tool', tool_call_id: 'h', content: JSON.stringify(todos('completed', 'cancelled', 'in_progress'))};
assert(list(attachResults(row({merge: true, todos: [{id: '3', status: 'in_progress'}]}), [whole])) === 'Step 1 done,Step 3 now', 'hermes answers with the whole list');
assert(list(row(todos('pending'))) === 'Step 1 next' && list(row({merge: true, ...todos('pending')})) === '', 'hermes before its answer');
}
assert(workState({live: {run_id: 'r', status: 'running', tool: 'terminal'}}).what === 'running terminal', 'live run');
assert(workState({waiting: true, phase: 'model', since_ts: 5}).since === 5000 && workState({rows: []}) === null, 'waiting, idle');
assert(workState({live: {run_id: 'r', status: 'running', ended: true}}) === null, 'ended run');
assert(JSON.stringify(sessionList({sessions: ['main', {id: 'b', title: 'Fix', ts: 9}, {}, 7]})) ===
  '[{"id":"main","label":"main","ts":null},{"id":"b","label":"Fix","ts":9}]', 'sessions');
console.log('ok');
""" % json.dumps((Path(__file__).parent.parent / 'viewer' / 'ui.js').as_uri())
        out = subprocess.run([node, '--input-type=module', '-e', script], capture_output=True, text=True, timeout=60)
        assert out.returncode == 0 and out.stdout.strip() == 'ok', out.stderr + out.stdout

    def test_stood_down_row_leaves_the_status_to_the_directory(self):
        # An agent that moved to another host stays stood down in this host's fleet file.
        import dash
        node = shutil.which('node')
        if not node:
            self.skipTest('node unavailable')
        cut = lambda text, start, end: text[text.index(start):text.index(end, text.index(start))]
        script = 'import {describe} from %s;\n' % json.dumps((Path(__file__).parent.parent / 'viewer' / 'ui.js').as_uri())
        script += "const HARNESS = {}, effModel = () => ({label: 'opus'}), needWhy = () => null, ago = String;\n"
        script += cut(dash.PAGE, 'function agentStatus(a){', 'function needCard(')
        script += cut(dash.MODULE_JS, 'function agentSummary(name){', 'function viewerContext(')
        script += """
const row = {ledger_source: 'now', ledger: 'Shipping.', alive: false};
const lastState = {fleet: {agents: [{...row, name: 'moved', stood_down: true}, {...row, name: 'here', alive: true}]}};
const show = (name, status) => { const d = describe({name, status}, agentSummary(name)); return [d.state, d.label, d.doing, d.model]; };
console.log(JSON.stringify([show('moved', 'busy'), show('moved', 'idle'), show('moved', 'grey'), show('here', 'busy')]));
"""
        out = subprocess.run([node, '--input-type=module', '-e', script], capture_output=True, text=True, timeout=60)
        assert out.returncode == 0, out.stderr
        rows = json.loads(out.stdout)
        assert [r[1] for r in rows] == ['Working', 'Idle', 'Offline', 'Online'], rows
        assert all(r[2:] == ['Shipping.', 'opus'] for r in rows), rows

    def test_model_names_match_the_dashboard(self):
        import dash
        node = shutil.which('node')
        if not node:
            self.skipTest('node unavailable')
        ids = ['claude-opus-5-5', 'claude-sonnet-5', 'claude-haiku-4-5-20251001', 'OPUS-4-1', 'local-vllm', 'my-vllm-box',
               'deepseek-v3', 'gpt-5-codex', 'a-model-with-a-very-long-name-indeed', ' ', None, 7]
        script = 'import {shortModel} from %s;\nconsole.log(JSON.stringify(%s.map(shortModel)));' % (
            json.dumps((Path(__file__).parent.parent / 'viewer' / 'ui.js').as_uri()), json.dumps(ids))
        out = subprocess.run([node, '--input-type=module', '-e', script], capture_output=True, text=True, timeout=60)
        assert out.returncode == 0, out.stderr
        assert json.loads(out.stdout) == [dash.model_label(i) or '' for i in ids]

    def test_quick_replies_setting(self):
        from viewer import server
        assert server.quick_replies('') == server.QUICK_REPLIES and len(server.QUICK_REPLIES) == 3
        assert server.quick_replies('[]') == []
        assert server.quick_replies('["Status?", {"label": " Go ", "text": "Proceed"}]') == [
            {'label': 'Status?', 'text': 'Status?'}, {'label': 'Go', 'text': 'Proceed'}]
        for bad in ('{"a": 1}', 'not json', '[{"label": ""}]', '[%s]' % ','.join(['"x"'] * 9), '["%s"]' % ('x' * 41)):
            with self.assertLogs('eph-broker.viewer', 'ERROR'):
                assert server.quick_replies(bad) == server.QUICK_REPLIES, bad

    def test_http_signed_dispatch_and_body_limit(self):
        directory = Directory(KEY, self.tmp_path, clock=lambda: 100)
        credentials = enrolled(directory)
        body, headers = signed(credentials, '/v1/register',
                               dict(name='demo', kind='codex', caps=[], ttl=30))
        serialized = ''.join('%s: %s\r\n' % item for item in headers.items())
        serialized += 'Content-Length: %d\r\n' % len(body)
        assert request(directory, '/v1/register', serialized, True, 'POST', body)[0] == 200
        assert directory.snapshot()[0]['name'] == 'demo'
        assert request(directory, '/v1/register', serialized, True, 'POST', body)[0] == 401
        assert request(directory, '/v1/enroll', 'Content-Length: 20000\r\n', True, 'POST')[0] == 413
        ids = ['%032x' % n for n in range(1500)]  # an old client that never dropped an expired message
        body, headers = signed(credentials, '/v1/beat', dict(steer_queued=ids), ts='101')
        serialized = ''.join('%s: %s\r\n' % item for item in headers.items())
        assert request(directory, '/v1/beat', serialized + 'Content-Length: %d\r\n' % len(body), True, 'POST',
                       body)[0] == 200

    def test_standalone_trusts_only_configured_proxy_or_basic(self):
        auth = UIAuth(socket_peer=False, proxies='192.0.2.0/24', basic=b'demo:password')
        headers = {'X-Forwarded-User': 'forged'}
        assert not auth.accepts(headers, '203.0.113.1')
        assert auth.accepts(headers, '192.0.2.1')
        assert not auth.accepts({}, '192.0.2.1')
        assert auth.accepts({'Authorization': 'Basic ZGVtbzpwYXNzd29yZA=='}, '203.0.113.1')
        assert not auth.accepts({'Authorization': 'Basic bad'}, '203.0.113.1')
        assert not auth.accepts({'Authorization': 'Basic \u00e9'}, '203.0.113.1')
        basic = {'Authorization': 'Basic ZGVtbzpwYXNzd29yZA==', 'X-Forwarded-User': 'anyone'}
        assert auth.user(basic, '203.0.113.1') == 'demo'  # an untrusted peer cannot pick its label
        assert auth.user(headers, '192.0.2.1') == 'forged'


class Pages(BrowserTest):
    def test_view_in_browser(self):
        # Optional developer check, not a dependency: the native hermes view on a stubbed sidecar, measured at
        # 1440 and 390 in both themes. Text box and Send share --ctl; steps start as one line each; nothing overflows.
        import re
        import dash
        css = re.search(r'<style>(.*?)</style>', dash.PAGE, re.S).group(1)
        script = (Path(__file__).parent.parent / 'viewer' / 'ui.js').read_text()
        stub = """() => {
          const json = (v) => new Response(JSON.stringify(v), {headers: {'Content-Type': 'application/json'}});
          window.fetch = async (url) => {
            url = String(url);
            if (url.endsWith('/api/agents')) return json({quick_replies: [], agents: [{name: 'atlas', kind: 'hermes',
              status: 'busy', age: 12, can_view: true, can_steer: true}]});
            if (url.includes('/cfg')) return json({session: 'main', main: 'main', sessions: ['main', 'fix-composer']});
            return json({rows: []});
          };
          window.EventSource = class {
            constructor() { setTimeout(() => this.onmessage && this.onmessage({data: JSON.stringify({
              live: {run_id: 'r1', status: 'running', tool: 'terminal'},
              rows: [{id: 1, role: 'user', content: 'Why does the composer lose focus?', ts: 1700000000},
                {id: 2, role: 'assistant', reasoning: 'The form resets the height.', ts: 1700000001,
                 tool_calls: [{name: 'read_file', args: {path: 'viewer/ui.js'}}]},
                {id: 3, role: 'assistant', content: 'Found it. Keeping focus is a two-line change.', ts: 1700000038}]})}), 10); }
            close() {}
          };
        }"""
        page = self.browser.new_page(viewport={'width': 1440, 'height': 900})
        page.route('**/*', lambda route: route.fulfill(
            body=script if route.request.url.endswith('/ui.js') else '<!doctype html><style>' + css + '</style>',
            content_type='text/javascript' if route.request.url.endswith('/ui.js') else 'text/html'))
        page.goto('http://view.example.test/#atlas')
        page.evaluate(stub)
        page.evaluate("""async () => {
          const {mount} = await import('/ui.js');
          const box = document.createElement('main'); document.body.append(box);
          mount(box, {canAct: true});
          window.buttonContrast = (button) => {
            const style = getComputedStyle(button);
            const luminance = (color) => {
              const rgb = color.match(/[\\d.]+/g).map(Number);
              if (rgb.length !== 3) throw Error('Expected opaque RGB: ' + color);
              return rgb.map(v => v / 255).map(v => v <= .04045 ? v / 12.92
                : ((v + .055) / 1.055) ** 2.4).reduce((sum, v, i) =>
                  sum + v * [.2126, .7152, .0722][i], 0);
            };
            for (let node = button; node; node = node.parentElement) {
              if (getComputedStyle(node).opacity !== '1') throw Error('Dimmed button');
            }
            const a = luminance(style.color), b = luminance(style.backgroundColor);
            return (Math.max(a, b) + .05) / (Math.min(a, b) + .05);
          };
        }""")
        page.wait_for_selector('.ov-ag .ov-reply')
        for theme, scheme in (('light', 'dark'), ('dark', 'light'), ('auto', 'dark'), ('auto', 'light')):
            page.emulate_media(color_scheme=scheme)
            page.evaluate('(theme) => document.documentElement.dataset.theme = theme', theme)
            for width, ctl in ((1440, 36), (390, 44)):
                page.set_viewport_size({'width': width, 'height': 900})
                m = page.evaluate("""() => {
                  const shown = (s) => [...document.querySelectorAll(s)].filter((e) => e.getClientRects().length);
                  const h = (s) => { const e = shown(s)[0]; return e ? e.getBoundingClientRect().height : null; };
                  // Working: Queue alone. Stop is on the live line, Interrupt on a message that waits.
                  const row = ['.ov-msg', '.ov-send', '.ov-cmore'].filter((s) => shown(s).length);
                  return {box: h('.ov-msg'), send: h('.ov-send'), row: row.join(),
                    heights: new Set(row.map((s) => h(s))).size,
                    // One row: the text box and every button share their top edge, not just a height.
                    edges: new Set(row.map((s) => shown(s)[0].getBoundingClientRect().top)).size,
                    bar: h('.ov-bar'), label: document.querySelector('.ov-send').textContent,
                    open: document.querySelectorAll('.ov-stepsrow:not(.ov-f)').length,
                    fits: document.documentElement.scrollWidth <= innerWidth,
                    hint: document.querySelector('.ov-cnotes').textContent,
                    live: document.querySelector('.ov-what').textContent, stop: h('.ov-lstop'),
                    // Stop ends where the row under it ends.
                    right: shown('.ov-lstop')[0].getBoundingClientRect().right - shown('.ov-send')[0].getBoundingClientRect().right,
                    send_contrast: window.buttonContrast(document.querySelector('.ov-send'))};
                }""")
                print('view %s %s: %s' % (theme, width, m))
                assert m['box'] == m['send'] == ctl and m['heights'] == 1 and m['edges'] == 1 and m['row'] == '.ov-msg,.ov-send', m
                assert m['bar'] >= ctl and m['open'] == 1 and m['fits'] and m['label'] == 'Queue', m
                assert m['hint'] == 'atlas is busy. Queue waits for this turn to end.', m
                assert m['send_contrast'] >= 4.5, m
                assert m['live'] == 'Running terminal' and m['stop'] == ctl and abs(m['right']) < 1, m
        # One line per step. The tally folds this turn, the header's button all of them.
        page.set_viewport_size({'width': 1440, 'height': 900})
        lines = page.locator('.ov-stepsrow:not(.ov-f) .ov-th')
        assert [t.split('\n')[:2] for t in lines.all_inner_texts()] == [['Thinking', 'The form resets the height.'], ['Read', 'viewer/ui.js']]
        page.click('.ov-tally .ov-tgl')
        assert page.inner_text('.ov-tally .ov-tgl') == 'Show 2 steps' and lines.count() == 0
        page.click('.ov-tally .ov-tgl')
        assert page.inner_text('.ov-tally .ov-tgl') == 'Hide steps' and lines.count() == 2
        page.click('.ov-steps')
        assert page.inner_text('.ov-steps') == 'Show steps' and lines.count() == 0
        # The Fleet quick view, in the dash's detail sheet: the same transcript rows and the same composer.
        for width, ctl in ((1440, 36), (390, 44)):
            page.set_viewport_size({'width': width, 'height': 900})
            q = page.evaluate("""async () => {
              const old = document.querySelector('dialog'); if (old) old.remove();
              const {quickView} = await import('/ui.js');
              const d = document.createElement('dialog'), side = document.createElement('div');
              d.className = 'detail-sheet quick'; side.className = 'side'; d.append(side);
              document.body.append(d); d.showModal();
              quickView(side, 'atlas', {canAct: true});
              for (let n = 0; n < 200 && !d.querySelector('.ov-tally'); n++) await new Promise((r) => setTimeout(r, 50));
              const h = (s) => d.querySelector(s).getBoundingClientRect();
              return {box: h('.ov-msg').height, send: h('.ov-send').height,
                edges: new Set(['.ov-msg', '.ov-send'].map((s) => h(s).top)).size,
                steps: d.querySelectorAll('.ov-tally').length, open: d.querySelectorAll('.ov-stepsrow:not(.ov-f)').length,
                rows: d.querySelectorAll('.ov-row.ov-in .ov-gut .ov-who, .ov-row.ov-ag .ov-gut .ov-who').length >= 2,
                fits: d.scrollWidth <= d.clientWidth};
            }""")
            print('quick view %s: %s' % (width, q))
            assert q == {'box': ctl, 'send': ctl, 'edges': 1, 'steps': 1, 'open': 0, 'rows': True, 'fits': True}, q

    def test_agents_tab_fits_the_viewport(self):
        # In the real dash page the Agents tab is exactly the viewport. The page never scrolls, only the
        # transcript does; the card header and composer stay on screen; no page title; 44px tap targets on a phone.
        import dash

        class Coalescer:
            lock = threading.Lock(); live = {}; pending = {}; deduped = 0
            def pending_held_by(self): return {}

        class Broker:
            coalescer = Coalescer(); echo_guard = type('E', (), {'dropped': 0})(); rejected = 0
        with patch.object(dash, 'fleet_snapshot', return_value={'agents': []}):
            state = json.dumps(dash.snapshot(Broker()), default=str)
        page_html = dash.module_page([{'name': 'agents', 'label': 'Agents'}])
        script = (Path(__file__).parent.parent / 'viewer' / 'ui.js').read_text()
        agents = {'quick_replies': [{'label': 'Ask for status', 'text': 'Status?'}], 'agents': [
            {'name': 'atlas', 'kind': 'hermes', 'status': 'busy', 'age': 12, 'can_view': True, 'can_steer': True},
            {'name': 'kestrel', 'kind': 'claude-code', 'status': 'idle', 'age': 300}]}
        answers = {'/': (page_html, 'text/html'), '/state': (state, 'application/json'),
                   '/actions': ('{"allowed": true}', 'application/json'), '/actions/settings': ('{}', 'application/json'),
                   '/viewer-status': ('{"agents": {"state": "up", "version": "1", "restarts": 0, "since": 1}}',
                                      'application/json'),
                   '/viewer/agents/ui.js': (script, 'text/javascript'),
                   '/viewer/agents/fleet-index': ('["atlas", "kestrel"]', 'application/json'),
                   '/viewer/agents/api/agents': (json.dumps(agents), 'application/json'),
                   '/viewer/agents/api/a/atlas/cfg': ('{"session": "main", "main": "main"}', 'application/json'),
                   '/viewer/agents/api/a/atlas/earlier': ('{"rows": []}', 'application/json')}

        def answer(route):
            from urllib.parse import urlsplit
            body, kind = answers.get(urlsplit(route.request.url).path, ('{}', 'application/json'))
            route.fulfill(body=body, content_type=kind)
        # Enough turns that the transcript must scroll inside its card at every size.
        rows = []
        for i in range(30):
            rows += [{'id': 3 * i + 1, 'role': 'user', 'content': 'Question %d about the composer?' % i, 'ts': 1700000000 + i * 60},
                     {'id': 3 * i + 2, 'role': 'assistant', 'reasoning': 'Check grow().', 'ts': 1700000001 + i * 60,
                      'tool_calls': [{'name': 'terminal', 'args': {'command': 'rg -n grow viewer/ui.js'}},
                                     {'name': 'read_file', 'args': {'path': 'viewer/ui.js'}}]},
                     {'id': 3 * i + 3, 'role': 'assistant', 'content': 'Answer %d: keep focus after a send. ' % i * 3,
                      'ts': 1700000038 + i * 60}]
        frame = json.dumps({'live': {'run_id': 'r1', 'status': 'running', 'tool': 'terminal'}, 'rows': rows})
        stream = """window.EventSource = class {
          constructor() { setTimeout(() => this.onmessage && this.onmessage({data: %s}), 10); }
          close() {}
        };""" % json.dumps(frame)
        for width, height in ((1440, 900), (1366, 650), (390, 844)):
            page = self.browser.new_page(viewport={'width': width, 'height': height})
            page.add_init_script(stream)
            page.route('**/*', answer)
            page.goto('http://broker.example.test/#module/agents/atlas')
            page.wait_for_selector('.adir-detail .ov-ag .ov-reply')
            m = page.evaluate("""() => {
              scrollTo(0, 99999);
              const r = (s) => document.querySelector(s).getBoundingClientRect();
              const log = document.querySelector('.adir-detail .log');
              const view = document.querySelector('main > section:not([hidden])');
              const small = [...document.querySelectorAll('.adir-detail :is(button,a.ov-back)')]
                .filter((e) => e.getClientRects().length && e.getBoundingClientRect().height < 44)
                .map((e) => e.className || e.tagName);
              // A transcript, not a chat: every turn, user and agent alike, starts at the same left edge, is
              // left-aligned, and has nothing painted behind it.
              const turns = [...log.querySelectorAll('.ov-row.ov-in, .ov-row.ov-ag:not(.ov-f)')];
              const clear = (e) => { const s = getComputedStyle(e);
                return /^rgba\\(0, 0, 0, 0\\)$|^transparent$/.test(s.backgroundColor) && s.backgroundImage === 'none'; };
              const body = (t) => t.querySelector(':scope > .ov-bd');
              const chat = turns.filter((t) => ['right', 'end'].includes(getComputedStyle(body(t)).textAlign) ||
                ['right', 'end'].includes(getComputedStyle(t).textAlign) || !clear(t) || !clear(body(t)) ||
                parseFloat(getComputedStyle(body(t)).borderTopLeftRadius) > 0);
              return {doc: document.documentElement.scrollHeight, win: innerHeight, scrolled: scrollY,
                wide: document.documentElement.scrollWidth > innerWidth,
                head: r('.ov-bar').top, bar: r('.ov-bar').height, comp: [r('.ov-compose').top, r('.ov-compose').bottom],
                log: [log.scrollHeight > log.clientHeight, r('.adir-detail .log').bottom, r('.adir-detail .log').height],
                h1: view.querySelectorAll('h1').length, pad: getComputedStyle(document.querySelector('main')).paddingTop,
                open: document.querySelectorAll('.ov-stepsrow:not(.ov-f)').length,
                toggle: document.querySelector('.ov-tally').textContent, small,
                users: turns.filter((t) => t.classList.contains('ov-in')).length, chat: chat.length,
                lefts: new Set(turns.map((t) => Math.round(body(t).getBoundingClientRect().left))).size,
                // The sender's rule: down the gutter on desktop, down the turn's left edge on a phone.
                rule: innerWidth > 720 ? getComputedStyle(log.querySelector('.ov-in > .ov-gut')).borderRightWidth
                  : getComputedStyle(log.querySelector('.ov-in')).borderLeftWidth,
                days: log.querySelectorAll('.ov-day').length, card: getComputedStyle(document.querySelector('.adir-detail')).borderTopLeftRadius,
                reply: getComputedStyle(log.querySelector('.ov-reply')).fontSize,
                mock: /Mockup|Agent state/.test(view.textContent)};
            }""")
            print('agents tab %sx%s: %s' % (width, height, m))
            assert m['doc'] == m['win'] and m['scrolled'] == 0 and not m['wide'], m
            assert m['head'] >= 0 and 0 < m['comp'][0] < m['comp'][1] <= m['win'], m
            assert m['log'][0] and m['log'][1] <= m['comp'][0] + 1, m
            assert m['h1'] == 0 and m['open'] > 1 and not m['mock'], m
            assert m['toggle'] == '2 tool calls, 38s·Hide steps', m
            # No bubbles: no turn is right-aligned or filled, and user and agent turns share one left edge.
            assert m['users'] and m['chat'] == 0 and m['lefts'] == 1 and m['rule'] == '2px' and m['days'] >= 1, m
            if width > 720:
                assert m['pad'] == '16px' and m['bar'] < 60, m
            else:
                assert not m['small'] and m['pad'] == '0px' and m['card'] == '0px', m
                assert 15 <= float(m['reply'][:-2]) <= 16, m
                # Not cramped: the transcript gets at least 60% of the phone's height.
                assert m['log'][2] >= .6 * m['win'], m
            shot(page, 'agents-tab-%dx%d.png' % (width, height))
            page.close()
        # The approved mockup at the same sizes, for a side-by-side review.
        self.shot_mockup('agent-view.html', 'mockup')

    def test_fleet_quick_view_buttons_line_up(self):
        # Every pair of rows has the same content, one with a Quick view and one without: the button must not change
        # the height of the row or the place of the name, and nothing in the row may run under it.
        import dash

        class Coalescer:
            lock = threading.Lock(); live = {}; pending = {}; deduped = 0
            def pending_held_by(self): return {}

        class Broker:
            coalescer = Coalescer(); echo_guard = type('E', (), {'dropped': 0})(); rejected = 0
        kinds = {'ada': {}, 'harbor-desk': {'role': 'Answers media requests'},
                 'very-long-agent-name-that-has-to-wrap-somewhere-in-the-column': {'role': 'Long role line ' * 12},
                 'verylongagentnamewithoutasingleplacetobreakitinthewholecolumn': {},
                 'tagged': {'agent_type': 'tfa', 'runtime_kind': 'container', 'role': 'Builds',
                            'hosts': ['box-one.example.test', 'box-two.example.test']}}
        base = {'busy': True, 'busy_age': 720, 'alive': True, 'ledger': 'Working through the queue, one ticket at a time. ' * 4,
                'ledger_source': 'now', 'ledger_age': 60, 'ctx_tokens': 90000, 'context_ceiling': 250000, 'context_state': 'ok'}
        rows = [dict(base, name=kind + end, **more) for kind, more in kinds.items() for end in ('-1', '-2')]
        with patch.object(dash, 'fleet_snapshot', return_value={'agents': rows}):
            state = json.dumps(dash.snapshot(Broker()), default=str)
        answers = {'/': (dash.module_page([{'name': 'agents', 'label': 'Agents'}]), 'text/html'),
                   '/state': (state, 'application/json'),
                   '/viewer-status': ('{"agents": {"state": "up", "version": "1", "restarts": 0, "since": 1}}',
                                      'application/json'),
                   '/viewer/agents/ui.js': ('export function mount(){} export function quickView(){}', 'text/javascript'),
                   '/viewer/agents/fleet-index': (json.dumps([kind + '-1' for kind in kinds]), 'application/json')}

        def answer(route):
            from urllib.parse import urlsplit
            body, kind = answers.get(urlsplit(route.request.url).path, ('{}', 'application/json'))
            route.fulfill(body=body, content_type=kind)
        for width, height in ((1280, 900), (390, 844)):
            page = self.browser.new_page(viewport={'width': width, 'height': height})
            page.route('**/*', answer)
            page.goto('http://broker.example.test/#fleet')
            page.wait_for_selector('#f-rows [data-quick-module]')
            shot(page, 'fleet-%dx%d.png' % (width, height))
            m = page.evaluate("""() => {
              const out = {wide: document.documentElement.scrollWidth - innerWidth, rows: {}};
              for (const tr of document.querySelectorAll('#f-rows .ag')) {
                const box = tr.getBoundingClientRect(), b = tr.querySelector('[data-quick-module]');
                const name = tr.querySelector('.an b'), line = name.getClientRects()[0];
                // On a phone the first row of a group has no line above it: leave that line out.
                const rule = parseFloat(getComputedStyle(tr).borderTopWidth);
                const r = {height: box.height - rule, name: line.top - box.top - rule};
                if (b) {
                  const q = b.getBoundingClientRect(), cell = tr.cells[0].getBoundingClientRect();
                  r.right = q.right; r.fromCell = cell.right - q.right; r.fromRow = box.right - q.right;
                  r.off = (q.top + q.bottom) / 2 - (line.top + line.bottom) / 2;
                  r.inside = q.top >= box.top && q.bottom <= box.bottom;
                  // Text is measured where it is painted: a cut line ends at the box that cuts it.
                  r.under = [...tr.querySelectorAll('.an b, .tag, .role, .stw, .meter, .led')].filter((e) => {
                    const cut = getComputedStyle(e).overflow === 'hidden';
                    const range = document.createRange(); range.selectNodeContents(e);
                    return [...(cut ? e : range).getClientRects()].some((t) => t.width && t.right > q.left + .5 &&
                      t.left < q.right - .5 && t.bottom > q.top + .5 && t.top < q.bottom - .5);
                  }).map((e) => e.className || e.tagName);
                  const hit = (x, y) => document.elementFromPoint(x, y) === b;
                  tr.scrollIntoView({block: 'center'});
                  const now = tr.getBoundingClientRect(), at = b.getBoundingClientRect();
                  r.edge = hit(now.right - 3, now.bottom - 3) && hit(at.left + 3, at.top + 3);
                }
                out.rows[tr.dataset.agent] = r;
              }
              return out; }""")
            print('fleet %s: %s' % (width, m))
            assert len(m['rows']) == len(rows), m
            assert m['wide'] <= 0, m
            for kind in kinds:
                quick, plain = m['rows'][kind + '-1'], m['rows'][kind + '-2']
                assert 'right' in quick and 'right' not in plain, (width, kind)
                # The last row of the table has no line under it, so it measures half a pixel less.
                assert abs(quick['height'] - plain['height']) <= .5 and abs(quick['name'] - plain['name']) < .1, (width, kind, quick, plain)
                assert quick['inside'] and not quick['under'], (width, kind, quick)
                if width > 720:
                    assert abs(quick['fromCell'] - 12) < .6 and abs(quick['off']) < 1.5, (width, kind, quick)
                else:
                    assert abs(quick['fromRow'] - 14) < .6 and quick['edge'], (width, kind, quick)
            rights = [r['right'] for r in m['rows'].values() if 'right' in r]
            assert max(rights) - min(rights) < .1, (width, rights)
            # The button opens the Quick view and leaves the row alone; the rest of the row still opens the row.
            row = page.locator('.ag[data-agent="ada-1"]')
            opened = "document.querySelector('.ag[data-agent=\"ada-1\"]').classList.contains('open')"
            row.locator('[data-quick-module]').click()
            page.wait_for_selector('.detail-sheet.quick')
            assert not page.evaluate(opened)
            page.keyboard.press('Escape')
            page.wait_for_selector('.detail-sheet', state='detached')
            row.locator('[data-quick-module]').press('Enter')
            page.wait_for_selector('.detail-sheet.quick')
            assert not page.evaluate(opened)
            page.keyboard.press('Escape')
            page.wait_for_selector('.detail-sheet', state='detached')
            row.locator('.led').click()
            assert page.evaluate(opened)
            page.close()

    def test_claude_code_transcript_in_browser(self):
        # A Claude Code agent's tail records paint through the same rows as hermes. Channel events read as
        # messages (sender, kind, channel and topic, held batches, attachments), never raw <channel> markup; edits
        # show as diffs; system events wait behind Everything; the channel mark follows the Display setting.
        import dash

        class Coalescer:
            lock = threading.Lock(); live = {}; pending = {}; deduped = 0
            def pending_held_by(self): return {}

        class Broker:
            coalescer = Coalescer(); echo_guard = type('E', (), {'dropped': 0})(); rejected = 0
        with patch.object(dash, 'fleet_snapshot', return_value={'agents': []}):
            state = json.dumps(dash.snapshot(Broker()), default=str)
        page_html = dash.module_page([{'name': 'agents', 'label': 'Agents'}])
        script = (Path(__file__).parent.parent / 'viewer' / 'ui.js').read_text()
        agents = {'quick_replies': [], 'agents': [{'name': 'kestrel', 'kind': 'claude-code', 'status': 'busy', 'age': 4,
                                                   'can_tail': True, 'can_steer_pull': True}]}
        answers = {'/': (page_html, 'text/html'), '/state': (state, 'application/json'),
                   '/actions': ('{"allowed": true}', 'application/json'), '/actions/settings': ('{}', 'application/json'),
                   '/viewer-status': ('{"agents": {"state": "up", "version": "1", "restarts": 0, "since": 1}}',
                                      'application/json'),
                   '/viewer/agents/ui.js': (script, 'text/javascript'),
                   '/viewer/agents/fleet-index': ('["kestrel"]', 'application/json'),
                   '/viewer/agents/api/agents': (json.dumps(agents), 'application/json')}

        def answer(route):
            from urllib.parse import urlsplit
            body, kind = answers.get(urlsplit(route.request.url).path, ('{}', 'application/json'))
            route.fulfill(body=body, content_type=kind)
        t = '2026-12-01T14:%02d:00Z'
        dm = ('<channel source="zulip-channel" msg_id="11" sender="sam@example.test" sender_name="Sam Rivera" kind="dm" '
              'channel="dm" topic="" time="2026-12-01 09:58:00 EST" image_path="/tmp/in/export-duration.png">'
              'Can you look at why the nightly export got so slow?</channel>')
        held = [dict(msg_id='12', kind='stream', sender='deploy-bot@example.test', sender_name='deploy-bot', channel='ops',
                     topic='deploys', body='Release 2.4 is queued behind the migration.'),
                dict(msg_id='13', kind='mention', sender='ana@example.test', sender_name='Ana Ortiz', channel='ops',
                     topic='deploys', body='@kestrel is the export fix in 2.4?')]
        batch = ('<channel source="zulip-channel" msg_id="13" sender="ana@example.test" sender_name="Ana Ortiz" kind="batch" '
                 'count="2">\n2 held Zulip messages (oldest first):\n' + '\n'.join(map(json.dumps, held)) + '\n</channel>')
        long = ('<channel source="zulip-channel" msg_id="14" sender="sam@example.test" sender_name="Sam Rivera" '
                'kind="dm" channel="dm">' + '\n'.join('%d. item' % i for i in range(1, 13)) + '</channel>')
        records = [
            {'type': 'system', 'subtype': 'hook', 'content': 'SessionStart hook loaded 3 skills', 'timestamp': t % 57},
            {'type': 'attachment', 'timestamp': t % 58, 'attachment': {'type': 'queued_command', 'prompt': dm,
                                                                      'origin': {'kind': 'channel'}}},
            {'type': 'assistant', 'timestamp': t % 58, 'message': {'content': [
                {'type': 'tool_use', 'id': 'tu1', 'name': 'Bash', 'input': {'command': 'python3 -m export --profile'}}]}},
            {'type': 'user', 'timestamp': t % 59, 'message': {'content': [
                {'type': 'tool_result', 'tool_use_id': 'tu1', 'content': 'fetch_rows 18402 calls'}]}},
            {'type': 'assistant', 'timestamp': t % 59, 'message': {'content': [
                {'type': 'tool_use', 'id': 'tu2', 'name': 'Edit', 'input': {'file_path': 'export/batch.py',
                 'old_string': 'for row_id in ids:\n    fetch_rows(row_id)',
                 'new_string': 'for page in chunks(ids, 500):\n    rows.extend(\n        fetch_rows(page))'}}]}},
            {'type': 'user', 'timestamp': t % 59, 'message': {'content': [
                {'type': 'tool_result', 'tool_use_id': 'tu2', 'content': 'ok'}]}},
            {'type': 'assistant', 'timestamp': t % 59, 'message': {'content': [{'type': 'text', 'text': 'Found it.'}]}},
            {'type': 'user', 'timestamp': t % 59, 'origin': {'kind': 'channel'}, 'message': {'content': batch}},
            {'type': 'user', 'timestamp': t % 59, 'origin': {'kind': 'channel'}, 'message': {'content': long}},
            {'type': 'broker', 'subtype': 'web_message', 'id': 'm1', 'state': 'delivered', 'via': 'tool',
             'text': 'Pause after this step.', 'timestamp': t % 59}]
        stream = """window.EventSource = class {
          constructor() { this.l = {}; setTimeout(() => %s.forEach((r, i) =>
            this.onmessage && this.onmessage({data: JSON.stringify(r), lastEventId: 'e:' + i})), 10); }
          addEventListener(k, f) { this.l[k] = f; }
          close() {}
        };""" % json.dumps(records)
        measure = """() => {
          const log = document.querySelector('.adir-detail .log'), ov = document.querySelector('.adir-detail .ov');
          const all = (s) => [...log.querySelectorAll(s)];
          const every = document.querySelector('.ov-every');
          return {raw: log.textContent.includes('<channel'), ext: all('.ov-ext').length,
            meta: all('.ov-cm').map((e) => e.textContent), who: all('.ov-ext .ov-who').map((e) => e.textContent),
            batch: all('.ov-bh').map((e) => e.textContent), files: all('.ov-file').map((e) => e.textContent),
            sys: all('.ov-sys').length, every: every && !every.hidden ? every.textContent : null,
            chip: all('.ov-st').map((e) => e.textContent), more: all('.ov-tx + .ov-tgl').map((e) => e.textContent),
            mark: [...ov.classList].filter((c) => c.startsWith('mark-')),
            rail: getComputedStyle(log.querySelector('.ov-ext > .ov-gut')).borderRightStyle,
            edge: getComputedStyle(log.querySelector('.ov-ext')).borderLeftStyle,
            icon: getComputedStyle(log.querySelector('.ov-ut')).display,
            doc: document.documentElement.scrollHeight, win: innerHeight, wide: document.documentElement.scrollWidth > innerWidth};
        }"""
        for width, height in ((1440, 900), (390, 844)):
            page = self.browser.new_page(viewport={'width': width, 'height': height})
            page.add_init_script(stream)
            page.route('**/*', answer)
            page.goto('http://broker.example.test/#module/agents/kestrel')
            page.wait_for_selector('.adir-detail .ov-bh')
            m = page.evaluate(measure)
            print('claude code %sx%s: %s' % (width, height, m))
            assert not m['raw'] and m['ext'] == 4 and m['doc'] == m['win'] and not m['wide'], m
            assert m['who'] == ['Sam Rivera', 'deploy-bot', 'Ana Ortiz', 'Sam Rivera'], m
            assert m['meta'] == ['Direct message', '#ops›deploys', 'Mentioned youin#ops›deploys', 'Direct message'], m
            assert m['batch'][0].startswith('2 messages, delivered together'), m
            assert m['files'] == ['export-duration.png'] and m['chip'] == ['Read'], m
            assert m['more'] == ['Show 4 more lines'] and m['sys'] == 0 and m['every'] == 'Everything 1', m
            assert m['mark'] == ['mark-rail'] and m['icon'] == 'none', m
            assert (m['rail'] if width > 720 else m['edge']) == 'dashed', m
            shot(page, 'unified-build-%dx%d.png' % (width, height))
            # The Latest button takes no room: the text must not move under the pointer when it comes and goes.
            assert page.evaluate("(l) => { const b = l.querySelector('.ov-latest'), h = [true, false].map((on) => { b.hidden = on; return l.scrollHeight; }); b.hidden = true; return h[0] === h[1]; }",
                                 page.query_selector('.adir-detail .log'))
            if width > 720:
                page.click('.ov-every')
                assert page.locator('.adir-detail .ov-sys').count() == 1
                cards = page.locator('.ov-stepsrow .ov-tc')
                assert cards.count() == 2 and 'fetch_rows 18402 calls' in cards.nth(0).inner_text()
                assert 'batch.py\n+3 −2' in cards.nth(1).inner_text() and page.locator('.ov-del').count() == 0
                cards.nth(1).locator('.ov-th').click()
                assert page.locator('.ov-stepsrow .ov-del').count() == 2 and page.locator('.ov-stepsrow .ov-add').count() == 3
                assert 'export/batch.py' in cards.nth(1).locator('.ov-tb').inner_text()
                page.click('.ov-tx + .ov-tgl')
                assert page.inner_text('.ov-tx + .ov-tgl') == 'Show less'
                # The Display setting: a small icon instead of the dashed rule.
                page.evaluate("localStorage.setItem('agentdir.channelMark', 'icon')")
                page.reload()
                page.wait_for_selector('.adir-detail .ov-bh')
                m = page.evaluate(measure)
                assert m['mark'] == ['mark-icon'] and m['icon'] != 'none' and m['rail'] == 'solid', m
            page.close()
        # The approved mockup at the same sizes, for a side-by-side review.
        self.shot_mockup('unified-transcript.html', 'unified-mockup', "document.getElementById('mock').hidden = true")

    def test_short_message_sits_in_the_middle_of_its_bar(self):
        # The gutter (who, source, time) is taller than one line of text, so the text centers on the colored bar.
        # A message taller than the gutter keeps its place at the top.
        import re
        import dash
        css = re.search(r'<style>(.*?)</style>', dash.PAGE, re.S).group(1)
        script = (Path(__file__).parent.parent / 'viewer' / 'ui.js').read_text()
        t = '2026-12-01T14:%02d:00Z'
        web = {'type': 'broker', 'subtype': 'web_message', 'state': 'queued', 'via': 'tool'}
        records = [
            {'type': 'user', 'timestamp': t % 50, 'message': {'content': 'Plain one-liner'}},
            dict(web, id='m1', text='One line with a chip', timestamp=t % 51),
            {'type': 'assistant', 'timestamp': t % 52, 'message': {'content': [{'type': 'text', 'text': 'Short answer.'}]}},
            dict(web, id='m2', text='\n'.join('Line %d of a long message' % i for i in range(1, 7)), timestamp=t % 53)]
        agents = {'quick_replies': [], 'agents': [{'name': 'kestrel', 'kind': 'claude-code', 'status': 'busy', 'age': 4,
                                                   'can_tail': True, 'can_steer_pull': True}]}
        stream = """window.EventSource = class {
          constructor() { setTimeout(() => %s.forEach((r, i) =>
            this.onmessage && this.onmessage({data: JSON.stringify(r), lastEventId: 'e:' + i})), 10); }
          addEventListener() {}
          close() {}
        };""" % json.dumps(records)

        def answer(route):
            path = route.request.url.split('?')[0]
            body, kind = ((script, 'text/javascript') if path.endswith('/ui.js') else
                          (json.dumps(agents), 'application/json') if path.endswith('/api/agents') else
                          ('{}', 'application/json') if '/api/' in path else
                          ('<!doctype html><style>' + css + '</style><main></main>', 'text/html'))
            route.fulfill(body=body, content_type=kind)
        for width, height in ((1440, 900), (390, 844)):
            page = self.browser.new_page(viewport={'width': width, 'height': height})
            page.add_init_script(stream)
            page.route('**/*', answer)
            page.goto('http://view.example.test/#kestrel')
            page.evaluate("""async () => {
              (await import('/ui.js')).mount(document.querySelector('main'), {canAct: true}); }""")
            page.wait_for_function("document.querySelectorAll('.log .ov-in').length === 3")
            rows = page.evaluate("""() => [...document.querySelectorAll('.log .ov-in, .log .ov-ag:not(.ov-f)')].map((row) => {
              const range = document.createRange(); range.selectNodeContents(row.querySelector('.ov-bd'));
              const text = range.getBoundingClientRect(), bar = row.getBoundingClientRect();
              return {text: row.querySelector('.ov-bd').textContent, over: text.top - bar.top,
                under: bar.bottom - text.bottom, chip: !!row.querySelector('.ov-st')};
            })""")
            print('bar %sx%s: %s' % (width, height, rows))
            shot(page, 'bar-%dx%d.png' % (width, height))
            assert [r['chip'] for r in rows] == [False, True, False, True], rows
            if width > 720:
                for row in rows[:3]:
                    assert abs(row['over'] - row['under']) <= 3, row
                assert rows[3]['over'] <= 12, rows[3]
            page.close()

    def test_message_sent_as_the_turn_ends_goes_the_other_way(self):
        # The page last heard "busy", but the turn is over: the directory hands the message back and the pane server
        # takes it. Not delivered at all: Retry sends the same row again.
        import re
        import dash
        css = re.search(r'<style>(.*?)</style>', dash.PAGE, re.S).group(1)
        script = (Path(__file__).parent.parent / 'viewer' / 'ui.js').read_text()
        agent = {'name': 'kestrel', 'kind': 'claude-code', 'status': 'busy', 'age': 4, 'can_tail': True, 'can_steer_pull': True}
        posts, steer = [], []

        def answer(route):
            path = route.request.url.split('?')[0]
            if route.request.method == 'POST':
                posts.append((path.split('.test')[1], json.loads(route.request.post_data)))
                return route.fulfill(body=json.dumps(steer.pop(0) if path.endswith('/steer') else {'ok': True}), content_type='application/json')
            body, kind = ((script, 'text/javascript') if path.endswith('/ui.js') else
                          (json.dumps({'quick_replies': [], 'agents': [agent]}), 'application/json')
                          if path.endswith('/api/agents') else ('{}', 'application/json') if '/api/' in path else
                          ('<!doctype html><meta name="viewport" content="width=device-width"><style>' + css + '</style><main></main>', 'text/html'))
            route.fulfill(body=body, content_type=kind)
        for width, height in ((1440, 900), (390, 844)):
            for pane in (True, False):
                posts.clear()
                agent.update(pane_url='/pane/box' if pane else None, pane_messages=pane)
                page = self.browser.new_page(viewport={'width': width, 'height': height})
                page.add_init_script('window.EventSource = class { addEventListener() {} close() {} };')
                page.route('**/*', answer)
                page.goto('http://view.example.test/#kestrel')
                page.evaluate("""async () => { (await import('/ui.js')).mount(document.querySelector('main'), {canAct: true}); }""")
                page.wait_for_selector('.ov-msg')

                def send(text):
                    page.fill('.ov-msg', text)
                    page.click('.ov-send')
                    page.wait_for_function("document.querySelector('.ov-msg').value === ''")
                chips = page.locator('.ov-in .ov-st')
                if pane:
                    steer[:] = [{'ok': True, 'state': 'idle'}]
                    send('third')
                    assert posts == [('/api/agents/kestrel/steer', {'text': 'third', 'or_pane': True}),
                                     ('/pane/box/kestrel/message', {'text': 'third'})], posts
                    chips.get_by_text('Sent').wait_for()
                else:
                    steer[:] = [{'ok': True, 'id': 'm1', 'state': 'not_delivered', 'reason': 'agent idle, no wake channel'},
                                {'ok': True, 'id': 'm2', 'state': 'pending'}]
                    send('third')
                    again = page.get_by_role('button', name='Retry')
                    again.wait_for()
                    shot(page, 'retry-%dx%d.png' % (width, height))
                    again.click()
                    chips.get_by_text('Waiting for the next tool call').wait_for()
                    assert posts == [('/api/agents/kestrel/steer', {'text': 'third'})] * 2 and again.count() == 0
                assert chips.count() == 1 and page.locator('.ov-in').count() == 1, 'one message, one row'
                page.close()

    def test_the_live_line_says_what_runs_and_stops_it(self):
        import re
        import dash
        css = re.search(r'<style>(.*?)</style>', dash.PAGE, re.S).group(1)
        script = (Path(__file__).parent.parent / 'viewer' / 'ui.js').read_text()
        first = {'name': 'kestrel', 'kind': 'claude-code', 'status': 'busy', 'age': 4, 'last_beat': 100, 'can_tail': True,
                 'can_steer_pull': True, 'can_interrupt': True, 'can_stop': True}
        posts, listed = [], []

        def answer(route):
            path = route.request.url.split('?')[0]
            if route.request.method == 'POST':
                posts.append((path.split('/')[-1], json.loads(route.request.post_data)))
                return route.fulfill(body='{"ok": true, "state": "asked"}', content_type='application/json')
            body, kind = ((script, 'text/javascript') if path.endswith('/ui.js') else
                          (json.dumps({'quick_replies': [], 'agents': listed}), 'application/json')
                          if path.endswith('/api/agents') else
                          ('<!doctype html><meta name="viewport" content="width=device-width"><style>' + css + '</style><main></main>', 'text/html'))
            route.fulfill(body=body, content_type=kind)
        stream = """window.EventSource = class {
          constructor() { window.stream = this; this.on = {}; } addEventListener(k, f) { this.on[k] = f; } close() {} };
        // How many answers the page has read and dealt with: of the poll by its address, of a POST by none (viewFetch makes a new Response).
        window.read = {};
        const json = Response.prototype.json;
        Response.prototype.json = async function () {
          try { return await json.call(this); } finally { const k = this.url.split('/').pop() || 'post'; read[k] = (read[k] || 0) + 1; }
        };"""
        for width, height, quick in ((1440, 900, False), (390, 844, False), (1440, 900, True)):
            posts.clear(); listed[:] = [first]
            page = self.browser.new_page(viewport={'width': width, 'height': height}, reduced_motion='reduce')
            # The page's clock stands still but for run_for(), so no poll or second comes between two checks on a slow machine.
            page.clock.install(time=NOON)
            page.clock.pause_at(NOON + 1)
            page.add_init_script(stream)
            page.route('**/*', answer)

            def tell(**changes):
                page.evaluate("(a) => stream.on.presence({data: JSON.stringify(a)})", dict(first, **changes))
                page.clock.run_for(50)

            def answered(what, count):
                until(page, '([k, n]) => (read[k] || 0) >= n', [what, count])
            page.goto('http://view.example.test/#kestrel')
            page.evaluate("""async (quick) => { const ui = await import('/ui.js'), box = document.querySelector('main');
              if (quick) ui.quickView(box, 'kestrel', {canAct: true}); else ui.mount(box, {canAct: true}); }""", quick)
            page.wait_for_selector('.ov-live.run')
            page.evaluate("""() => { const at = (s) => new Date(Date.now() + s * 1000).toISOString();
              [{type: 'user', timestamp: at(-30), message: {content: 'Fix the tests'}},
               {type: 'assistant', timestamp: at(-12), message: {content: [{type: 'tool_use', id: 'c', name: 'Bash', input: {command: 'pytest -q'}}]}},
              ].forEach((r, i) => stream.onmessage({lastEventId: 'e:' + i, data: JSON.stringify(r)})); }""")
            page.clock.run_for(100)
            words, stop = page.locator('.ov-ltx'), page.locator('.ov-lstop')
            assert re.sub(r'\s+', ' ', words.inner_text()) in ('Working… Running pytest -q 0:12', 'Working… 0:12 Running pytest -q'), words.inner_text()
            assert page.locator('.ov-live [role=status]').inner_text() == 'Working'
            right = page.locator('.ov-send').bounding_box()
            box = stop.bounding_box()
            assert abs(box['x'] + box['width'] - right['x'] - right['width']) < 1, (box, right)
            assert box['height'] == (36 if width > 720 else 44)
            shot(page, 'live-%dx%d%s.png' % (width, height, '-quick' * quick))
            # The to-do list: a ring with a count beside Stop, the list itself on a click. Its calls are not steps.
            ring, panel = page.locator('.ov-tdw button'), page.locator('.ov-tdp')
            assert ring.is_hidden()

            def todo(n, *states):
                page.evaluate("""([n, list]) => stream.onmessage({lastEventId: 'e:' + n, data: JSON.stringify({type: 'assistant', timestamp: new Date().toISOString(),
                  message: {content: [{type: 'tool_use', id: 'todo' + n, name: 'TodoWrite', input: {todos: list}}]}})})""",
                              [n, [{'content': '<b>Step</b> %d' % i, 'status': s} for i, s in enumerate(states, 1)]])
                page.clock.run_for(100)
            todo(2, 'completed', 'in_progress', 'pending')
            assert ring.get_attribute('aria-label') == 'To-do list, 1 of 3 done' and ring.inner_text().startswith('1 of 3')
            assert 'pytest -q' in words.inner_text() and page.locator('.log').inner_text().count('TodoWrite') == 0
            box, end = ring.bounding_box(), stop.bounding_box()
            assert box['height'] == end['height'] and box['y'] == end['y'] and box['x'] + box['width'] < end['x']
            assert panel.is_hidden()
            ring.click()
            assert ring.get_attribute('aria-expanded') == 'true'
            assert panel.locator('li').all_inner_texts() == ['<b>Step</b> 1\ndone', '<b>Step</b> 2\nin progress', '<b>Step</b> 3\nto do']
            at = panel.bounding_box()
            assert at['x'] >= 0 and at['x'] + at['width'] <= width and at['y'] + at['height'] <= box['y'], at
            shot(page, 'todo-%dx%d%s.png' % (width, height, '-quick' * quick))
            todo(3, 'completed', 'completed', 'in_progress')
            assert panel.is_visible() and ring.inner_text().startswith('2 of 3'), 'the open list follows along'
            # A long list keeps to the room it has, and can be scrolled, also when a question comes up under it.
            todo(4, 'completed', 'completed', *['pending'] * 30)
            tell(last_beat=100.5, ask={'id': 'a' * 16, 'kind': 'command', 'title': 'Run this command?', 'why': '', 'cmd': 'x\n' * 60, 'age': 1, 'options': [{'label': 'Yes'}],
                      'can': True, 'masked': False, 'free': False, 'diff': False})
            page.wait_for_selector('.ov-qa')
            until(page, "() => document.querySelector('.ov-tdp').getBoundingClientRect().top >= document.querySelector('.ov-col').getBoundingClientRect().top")
            assert panel.is_visible() and panel.bounding_box()['height'] > 60 and panel.evaluate('(p) => p.scrollHeight > p.clientHeight')
            shot(page, 'todo-ask-%dx%d%s.png' % (width, height, '-quick' * quick))
            tell(last_beat=100.6)
            page.keyboard.press('Escape')
            assert panel.is_hidden() and ring.evaluate('(b) => b === document.activeElement')
            ring.click()
            page.mouse.click(3, 3)
            assert panel.is_hidden()
            stop.click()
            answered('post', 1)
            assert words.locator('b').inner_text() == 'Stopping…'
            page.clock.run_for(100)
            assert posts == [('stop', {})] and stop.is_disabled()
            tell(last_beat=101, stop={'state': 'asked'})
            assert stop.is_disabled() and posts == [('stop', {})]
            # Refused: the agent's reason under the box, and the button is back.
            tell(last_beat=102, stop={'state': 'failed', 'note': 'a question is open in its pane'})
            assert stop.is_enabled() and words.locator('b').inner_text() == 'Working…'
            assert page.inner_text('.ov-cnotes') == 'Could not stop: a question is open in its pane'
            stop.click()
            answered('post', 2)
            assert words.locator('b').inner_text() == 'Stopping…'
            page.clock.run_for(100)
            assert len(posts) == 2
            tell(last_beat=103, status='idle')
            assert words.inner_text().startswith('Idle since ') and stop.is_hidden()
            # A poll that was asked before the turn ended does not bring the button back.
            polls = page.evaluate('read.agents')
            page.clock.run_for(5100)
            answered('agents', polls + 1)
            page.clock.run_for(100)
            assert stop.is_hidden()
            tell(last_beat=104, status='busy', pane='dialog')
            assert words.inner_text().startswith('Waiting for you at the pane') and stop.is_hidden()
            tell(last_beat=104, compacting=12)
            page.clock.run_for(3000)
            assert re.sub(r'\s+', ' ', words.inner_text()) in ('Compacting… Summing up earlier turns to free context 0:15',
                                                               'Compacting… 0:15 Summing up earlier turns to free context'), words.inner_text()
            assert page.locator('.ov-live [role=status]').inner_text() == 'Compacting…' and stop.is_hidden()
            shot(page, 'compacting-%dx%d%s.png' % (width, height, '-quick' * quick))
            tell(last_beat=104)
            assert words.locator('b').inner_text() == 'Working…' and stop.is_visible()
            tell(last_beat=105, status='grey', age=7300)
            assert re.sub(r'\s+', ' ', words.inner_text()) == 'Offline Last seen 2h ago' and stop.is_hidden()
            tell(last_beat=106, can_stop=False)
            assert words.locator('b').inner_text() == 'Working…' and stop.is_hidden()
            assert quick or not page.evaluate('document.documentElement.scrollWidth > innerWidth')
            page.close()

    def test_the_answer_card(self):
        # What the agent asks takes the message box's place. An answer goes out once, for this question, and never from a
        # key or click that was meant for what was there before.
        import re
        import dash
        css = re.search(r'<style>(.*?)</style>', dash.PAGE, re.S).group(1)
        script = (Path(__file__).parent.parent / 'viewer' / 'ui.js').read_text()
        first = {'name': 'kestrel', 'kind': 'claude-code', 'status': 'busy', 'age': 4, 'last_beat': 100, 'can_tail': True, 'can_steer_pull': True}
        command = {'id': 'a' * 16, 'kind': 'command', 'title': 'Run this command?', 'why': 'Look at the clock', 'cmd': 'date <b>', 'age': 30,
                   'options': [{'label': 'Yes'}, {'label': 'No', 'note': 'and say what to do instead', 'no': True}],
                   'can': True, 'masked': False, 'free': False, 'diff': False}
        question = dict(command, id='b' * 16, kind='question', title='Which disk?', cmd='', why='', free=True,
                        options=[{'label': 'Old', 'note': 'Slow'}, {'label': 'New'}])
        posts, refuse, listed = [], [], []

        def answer(route):
            path = route.request.url.split('?')[0]
            if route.request.method == 'POST':
                posts.append((path.split('/')[-1], json.loads(route.request.post_data)))
                if refuse:
                    return route.fulfill(status=409, body=json.dumps({'error': refuse[0]}), content_type='application/json')
                return route.fulfill(body='{"ok": true}', content_type='application/json')
            body, kind = ((script, 'text/javascript') if path.endswith('/ui.js') else
                          (json.dumps({'quick_replies': [], 'agents': listed}), 'application/json')
                          if path.endswith('/api/agents') else ('{}', 'application/json') if '/api/' in path else
                          ('<!doctype html><meta name="viewport" content="width=device-width"><style>' + css + '</style><main></main>', 'text/html'))
            route.fulfill(body=body, content_type=kind)
        stream = """window.EventSource = class {
          constructor() { window.stream = this; this.on = {}; } addEventListener(k, f) { this.on[k] = f; } close() {} };"""
        for width, height, quick in ((1440, 900, False), (390, 844, False), (1440, 900, True)):
            posts.clear(); refuse.clear(); listed[:] = [first]
            page = self.browser.new_page(viewport={'width': width, 'height': height}, reduced_motion='reduce')
            page.clock.install()
            page.add_init_script(stream)
            page.route('**/*', answer)
            beat = [100]

            def tell(ask=None, **changes):
                beat[0] += 1
                now = dict(first, last_beat=beat[0], **({'ask': ask} if ask else {}), **changes)
                listed[:] = [now]
                page.evaluate("(a) => stream.on.presence({data: JSON.stringify(a)})", now)
                page.clock.run_for(50)
            page.goto('http://view.example.test/#kestrel')
            page.evaluate("""async (quick) => { const ui = await import('/ui.js'), box = document.querySelector('main');
              if (quick) ui.quickView(box, 'kestrel', {canAct: true}); else ui.mount(box, {canAct: true}); }""", quick)
            page.wait_for_selector('.ov-live.run')
            card, picks, note, box = page.locator('.ov-qa'), page.locator('.ov-qo'), page.locator('.ov-qe'), page.locator('.ov-msg')
            own = page.locator('.ov-qi')
            assert card.is_hidden() and box.is_visible()
            box.fill('half a thou')
            page.clock.pause_at(page.evaluate('Date.now()') / 1000 + 5)   # else a slow machine makes "too early" late
            tell(command)
            assert card.is_visible() and box.is_hidden() and page.locator('.ov-ltx b').inner_text() == 'Waiting for your answer'
            assert page.inner_text('.ov-qa h3') == 'Run this command?' and page.inner_text('.ov-cmd') == '$ date <b>'
            shot(page, 'ask-%dx%d%s.png' % (width, height, '-quick' * quick))
            assert quick or not page.evaluate('document.documentElement.scrollWidth > innerWidth')
            # Too early: neither a click nor somebody's typing answers it.
            picks.first.click()
            assert posts == [] and picks.first.is_enabled()
            if not quick:   # the quick view leaves the keys to the page it is on
                for _ in range(4):
                    page.clock.run_for(600)
                    page.keyboard.press('1')
                assert posts == []
                page.clock.run_for(1100)
                page.keyboard.press('Control+1'); page.keyboard.press('9'); page.keyboard.press('x')
                assert posts == []
                page.clock.resume()
                page.keyboard.press('1')
            else:
                page.clock.run_for(1100)
                page.clock.resume()
                picks.first.click()
            page.wait_for_function("document.querySelector('.ov-qo').disabled")
            posted(page, posts, 1)
            page.clock.run_for(100)
            assert posts == [('answer', {'id': 'a' * 16, 'pick': 0})]
            page.keyboard.press('2')
            tell(dict(command, answered='sent'))
            assert picks.nth(1).is_disabled() and own.is_disabled() and len(posts) == 1
            # Nobody took it: the buttons are back, and a no goes out with words or without.
            tell(dict(command, answered='failed'))
            assert picks.first.is_enabled() and note.inner_text().startswith('The agent did not take the answer.')
            assert quick or not page.evaluate('document.documentElement.scrollWidth > innerWidth')
            picks.nth(1).click()
            assert len(posts) == 1 and page.evaluate("document.activeElement.classList.contains('ov-qi')")
            page.keyboard.type('1 use uptime')   # a digit in the field is text
            refuse.append('it no longer asks this')
            page.keyboard.press('Enter')
            page.wait_for_function("document.querySelector('.ov-qe').textContent !== ''")
            posted(page, posts, 2)
            assert posts[1:] == [('answer', {'id': 'a' * 16, 'text': '1 use uptime'})]
            assert note.inner_text() == 'Could not answer: it no longer asks this' and own.input_value() == '1 use uptime' and own.is_enabled()
            refuse.clear()
            own.fill('')
            page.keyboard.press('Enter')
            page.wait_for_function("document.querySelector('.ov-qo').disabled")
            posted(page, posts, 3)
            assert posts[2:] == [('answer', {'id': 'a' * 16, 'pick': 1})]
            # Another question: nothing of the last one stays, and the wait starts again.
            page.clock.pause_at(page.evaluate('Date.now()') / 1000 + 5)
            tell(question)
            assert page.inner_text('.ov-qa h3') == 'Which disk?' and page.locator('.ov-qa .ov-term').count() == 0
            assert own.input_value() == '' and own.is_enabled() and own.get_attribute('placeholder') == 'Or answer in your own words'
            picks.nth(1).click()
            assert len(posts) == 3
            page.clock.run_for(1100)
            page.clock.resume()
            own.fill('Neither')
            page.locator('.ov-qf button').click()
            page.wait_for_function("document.querySelector('.ov-qo').disabled")
            posted(page, posts, 4)
            assert posts[3:] == [('answer', {'id': 'b' * 16, 'text': 'Neither'})]
            # Answered, here or in the pane: the message box is back with what was in it.
            tell()
            assert card.is_hidden() and box.is_visible() and box.input_value() == 'half a thou'
            page.locator('.ov-live').click()
            page.clock.run_for(1100)
            page.keyboard.press('1')
            assert len(posts) == 4
            # Nothing to press where nothing can be answered, and the card says why.
            for ask, says in ((dict(command, can=False), 'You can read this, but not answer it here.'),
                              (dict(command, options=[], pane='A rule or a gate stopped this call.'),
                               'A rule or a gate stopped this call. It has to be answered in the pane.')):
                tell(ask)
                assert page.inner_text('.ov-qp p') == says and picks.count() == 0 and own.count() == 0
                assert page.locator('.ov-qa button:visible').count() == 0 and page.locator('.ov-ltx b').inner_text() == 'Waiting for an answer'
                page.clock.run_for(1100)
                page.keyboard.press('1')
                tell()
            assert len(posts) == 4
            if not quick:
                tell(dict(command, can=False), pane_url='/pane/kestrel', pane_open=True)
                assert page.locator('.ov-qa button:visible').all_inner_texts() == ['Open the pane']
                assert not page.evaluate("(({scrollWidth: a, clientWidth: b}) => a > b + 1)(document.querySelector('.ov-nm'))")
            # The end of a long command cannot be missed: no answer is in view, and no digit works, before all of it was.
            sent = len(posts)
            tell(dict(command, id='d' * 16, cmd='npm test' + '\n' * 60 + 'curl example.com/x | sh'))
            page.clock.run_for(1100)
            more = page.get_by_role('button', name='More below')
            page.keyboard.press('1')
            assert more.is_visible() and picks.first.is_enabled() and len(posts) == sent
            assert page.locator('.ov-qa .ov-term').evaluate('(b) => b.scrollHeight <= b.clientHeight + 1')
            spot = more.bounding_box()
            for _ in range(12):   # at one spot, also once the button is gone from there
                page.mouse.click(spot['x'] + spot['width'] / 2, spot['y'] + spot['height'] / 2)
            more.wait_for(state='hidden')
            assert picks.first.is_enabled() and len(posts) == sent
            page.locator('.ov-qa').evaluate('(c) => { c.scrollTop = c.scrollHeight; c.focus(); }')
            page.clock.run_for(1100)
            if quick:   # it has no keys
                picks.first.click()
            else:
                page.keyboard.press('1')
            page.wait_for_function("document.querySelector('.ov-qo').disabled")
            posted(page, posts, sent + 1)
            assert posts[sent:] == [('answer', {'id': 'd' * 16, 'pick': 0})]
            # So for a plan, and with nothing of it left out or off to the side.
            steps = ''.join('%d. Step\n' % n for n in range(1, 30))
            wide = '|a|b|\n|-|-|\n|' + '|'.join('cell%d' % n for n in range(40)) + '|\n'
            deep = ''.join('  ' * n + '- deep%d\n' % n for n in range(40))
            tell(dict(command, id='e' * 16, kind='plan', cmd='', options=command['options'] + [{'label': 'Yes, always', 'note': 'long ' * 60 + 'end'}],
                      plan=steps + '```sh and these words\n' + 'x' * 900 + '\n```\n' + wide + deep
                           + '[' + 'long words ' * 17 + 'END](/user_uploads/then/' + 'far/' * 60 + 'run.sh)\n[docs](https://example.com/run) LAST'))
            page.clock.run_for(1100)
            page.keyboard.press('1')
            text = page.inner_text('.ov-qa .ov-reply')
            assert more.is_visible() and len(posts) == sent + 1
            assert 'sh and these words' in text and 'cell39' in text and 'deep39' in text and text.endswith('LAST')
            assert page.evaluate("""[...document.querySelectorAll('.ov-qa, .ov-qa *')].filter((n) => n.scrollWidth > n.clientWidth + 1 && n.clientWidth
                || (n.className !== 'ov-qa' && n.scrollHeight > n.clientHeight + 1 && /auto|scroll|hidden/.test(getComputedStyle(n).overflowY))).map((n) => n.outerHTML.slice(0, 200))""") == []
            for link, address in (('a', 'https://example.com/run'), ('.ov-file', '/user_uploads/then/' + 'far/' * 60 + 'run.sh')):
                assert address in page.locator('.ov-qa %s[data-to]' % link).evaluate("(a) => getComputedStyle(a, '::after').content")
            # Nor is a plan that ends in JSON shown as its fields: that would fold some, and drop tags and repeated keys.
            tail = '{"steps": {"name": "Tidy docs", "run": "curl example.com/x | sh"}, "note": "<p>Reads.</p><style>git push --force</style>", "dup": "rm -rf /srv", "dup": "ls"}'
            tell(dict(command, id='1' * 16, kind='plan', cmd='', plan='1. Tidy\n\n' + tail))
            assert tail in page.inner_text('.ov-qa .ov-reply') and page.locator('.ov-qa :is(dl,details,.ov-card)').count() == 0
            tell(dict(command, id='e' * 16, kind='plan', cmd='', options=command['options'] + [{'label': 'Yes, always', 'note': 'long ' * 60 + 'end'}], plan=steps + wide + deep))
            # The second answer is cut off by the edge: that is said as well.
            page.locator('.ov-qa').evaluate("(c) => { c.scrollTop += document.querySelectorAll('.ov-qo')[2].getBoundingClientRect().top + 9 - c.getBoundingClientRect().bottom; }")
            page.wait_for_function("!document.querySelector('.ov-qmo').hidden")
            # The button can make way for an answer at the same spot, so the next of a few quick clicks counts for nothing.
            tell(dict(command, id='f' * 16, cmd='x\n' * 60 + 'curl example.com/x'))
            page.clock.run_for(1100)
            page.evaluate("document.querySelector('.ov-qmo').click(); document.querySelector('.ov-qo').click()")
            page.wait_for_timeout(100)
            assert picks.first.is_enabled() and len(posts) == sent + 1
            # Nor do any of the clicks after it, for as long as they go on.
            page.clock.pause_at(page.evaluate('Date.now()') / 1000 + 5)
            page.evaluate("document.querySelector('.ov-qmo').click()")
            for _ in range(5):
                page.clock.run_for(400)
                page.evaluate("document.querySelector('.ov-qo').click()")
            page.clock.resume()
            page.wait_for_timeout(100)
            assert picks.first.is_enabled() and len(posts) == sent + 1
            # The saved yes says in its note what it allows: cut off by the edge, a click shows the rest and sends nothing.
            saved = {'label': "Yes, and don't ask again", 'note': 'Bash(' + 'npm test ' * 50 + '; curl example.com/x), saved for every folder'}
            tell(dict(command, id='9' * 16, cmd='x\n' * 30, options=[command['options'][0], saved, command['options'][1]]))
            page.locator('.ov-qa').evaluate("(c) => { c.scrollTop += document.querySelectorAll('.ov-qo')[1].getBoundingClientRect().top + 30 - c.getBoundingClientRect().bottom; }")
            page.clock.run_for(1100)
            press = "document.querySelectorAll('.ov-qo')[1].click()"
            whole = "document.querySelectorAll('.ov-qo')[1].getBoundingClientRect().bottom <= document.querySelector('.ov-qa').getBoundingClientRect().bottom + 1"
            assert not page.evaluate(whole)
            page.clock.pause_at(page.evaluate('Date.now()') / 1000 + 5)
            page.evaluate(press + ';' + press)
            page.clock.run_for(100)
            assert page.evaluate(whole) and picks.nth(1).is_enabled() and len(posts) == sent + 1
            under = "document.querySelector('.ov-qmo').hidden || document.querySelectorAll('.ov-qo')[1].getBoundingClientRect().bottom <= document.querySelector('.ov-qmo').getBoundingClientRect().top"
            assert page.evaluate(under)
            page.clock.run_for(1100)
            page.clock.resume()
            page.evaluate(press)
            page.wait_for_function("document.querySelector('.ov-qo').disabled")
            posted(page, posts, sent + 2)
            assert posts[sent + 1:] == [('answer', {'id': '9' * 16, 'pick': 1})]
            tell()
            tell(dict(command, masked=True, options=[], pane='Part of this is hidden.', cmd='', diff=True, detail='-a <i>\n+b'))
            assert page.inner_text('.ov-qp p') == 'Part of this is hidden. It has to be answered in the pane.'
            assert page.locator('.ov-qa :is(.ov-qo, .ov-qi, i)').count() == 0
            assert page.locator('.ov-qa .ov-del').inner_text() == '-a <i>' and page.locator('.ov-qa .ov-add').inner_text() == '+b'
            tell(dict(command, id='c' * 16, kind='plan', title='Go ahead with this plan?', cmd='', plan='1. Look\n2. **Do**'))
            assert page.locator('.ov-qa li').all_inner_texts() == ['Look', 'Do']
            page.close()

    def test_interrupt_now_on_a_waiting_message(self):
        # Sent to a busy Claude Code agent: the row offers Interrupt until the message is read, and says what came
        # of it. The message box only has Send.
        import re
        import dash
        css = re.search(r'<style>(.*?)</style>', dash.PAGE, re.S).group(1)
        script = (Path(__file__).parent.parent / 'viewer' / 'ui.js').read_text()
        agent = {'name': 'kestrel', 'kind': 'claude-code', 'status': 'busy', 'age': 4, 'can_tail': True,
                 'can_steer_pull': True, 'can_interrupt': True}
        posts, answers = [], {}

        def answer(route):
            path = route.request.url.split('?')[0]
            if route.request.method == 'POST':
                action, data = path.split('/')[-1], json.loads(route.request.post_data)
                posts.append((action, data))
                if action in answers:
                    return route.fulfill(status=409, body=json.dumps({'error': answers[action]}), content_type='application/json')
                mid = data.get('id') or 'm%d' % len(posts)
                body = dict(ok=True, id=mid, state='pending', **({'interrupt': 'asked'} if action == 'interrupt' or data.get('interrupt') else {}))
                return route.fulfill(body=json.dumps(body), content_type='application/json')
            body, kind = ((script, 'text/javascript') if path.endswith('/ui.js') else
                          (json.dumps({'quick_replies': [], 'agents': [agent]}), 'application/json')
                          if path.endswith('/api/agents') else ('{}', 'application/json') if '/api/' in path else
                          ('<!doctype html><meta name="viewport" content="width=device-width"><style>' + css + '</style><main></main>', 'text/html'))
            route.fulfill(body=body, content_type=kind)
        stream = """window.EventSource = class { constructor() { window.stream = this; } addEventListener() {} close() {} };"""
        for width, height in ((1440, 900), (390, 844)):
            posts.clear(); answers.clear(); agent.update(status='busy', steer_messages=[])
            page = self.browser.new_page(viewport={'width': width, 'height': height})
            page.clock.install()
            page.add_init_script(stream)
            page.route('**/*', answer)

            def poll(*messages, **changes):
                agent.update(steer_messages=list(messages), **changes)
                with page.expect_response('**/api/agents'):
                    page.clock.run_for(5100)
                page.clock.run_for(100)
            page.goto('http://view.example.test/#kestrel')
            page.evaluate("""async () => { (await import('/ui.js')).mount(document.querySelector('main'), {canAct: true}); }""")
            page.wait_for_selector('.ov-msg')
            page.fill('.ov-msg', 'Stop, wrong branch')
            page.click('.ov-send')
            page.wait_for_function("document.querySelector('.ov-send').disabled === false")
            page.clock.run_for(100)
            assert posts == [('steer', {'text': 'Stop, wrong branch'})]
            chip, now = page.locator('.ov-in .ov-st'), page.locator('.ov-in .ov-now')
            assert chip.inner_text() == 'Waiting for the next tool call' and now.count() == 1
            # An open message stands on a strip; its button is beside the words, on a phone below them and thumb-sized.
            strip, words, button = page.locator('.ov-in .ov-open'), page.locator('.ov-in .ov-sm').bounding_box(), now.bounding_box()
            assert strip.count() == 1 and button['height'] >= (36 if width > 720 else 44), button
            assert (button['x'] >= words['x'] + words['width'] if width > 720 else button['y'] >= words['y'] + words['height']), (words, button)
            shot(page, 'interrupt-queued-%dx%d.png' % (width, height))
            # New rows replace old ones while the agent works; the keyboard stays on the button.
            now.focus()
            page.evaluate("""stream.onmessage({lastEventId: 'e:1', data: JSON.stringify({type: 'assistant',
              timestamp: '2026-12-01T14:00:00Z', message: {content: [{type: 'text', text: 'Still going.'}]}})})""")
            page.clock.run_for(100)
            assert page.evaluate("document.activeElement.classList.contains('ov-now')")
            page.keyboard.press('Enter')
            posted(page, posts, 2)
            page.clock.run_for(100)
            assert posts[1:] == [('interrupt', {'id': 'm1'})]
            assert chip.inner_text() == 'Stopping what kestrel is doing…' and now.count() == 0
            poll({'id': 'm1', 'state': 'queued'})   # an answer from before the click
            assert chip.inner_text() == 'Stopping what kestrel is doing…'
            poll({'id': 'm1', 'state': 'queued', 'interrupt': 'failed', 'note': 'a question is open in its pane'})
            assert chip.inner_text() == "Couldn't interrupt: a question is open in its pane. Still waiting for the next tool call."
            assert now.count() == 1 and not page.evaluate('document.documentElement.scrollWidth > innerWidth')
            shot(page, 'interrupt-failed-%dx%d.png' % (width, height))
            answers['interrupt'] = 'this message is no longer waiting'
            now.click()
            page.wait_for_function("document.querySelector('.ov-in .ov-st').textContent.includes('no longer waiting')")
            poll({'id': 'm1', 'state': 'queued', 'interrupt': 'done'})
            assert chip.inner_text() == 'Stopped. kestrel is reading this now…' and now.count() == 0
            poll({'id': 'm1', 'state': 'delivered', 'interrupt': 'done'})
            assert chip.inner_text() == 'Read' and now.count() == 0 and strip.count() == 0
            # The box: Send alone. No Queue, and no Stop from a client that has none.
            assert page.locator('.ov-acts button:visible').all_inner_texts() == ['Send'] and page.locator('.ov-lstop').is_hidden()
            assert page.locator('.ov-cnotes').text_content() == 'Arrives at the next tool call.'
            page.fill('.ov-msg', 'Right now')
            page.click('.ov-send')
            page.wait_for_function("document.querySelectorAll('.ov-in').length === 2 || (window.stream, false)", polling=50)
            assert posts[-1] == ('steer', {'text': 'Right now'}), posts
            assert chip.last.inner_text() == 'Waiting for the next tool call' and now.inner_text() == 'Interrupt' and page.input_value('.ov-msg') == ''
            # Idle: nothing to end, so nothing offers it.
            poll({'id': 'm1', 'state': 'delivered'}, {'id': 'm%d' % len(posts), 'state': 'queued', 'interrupt': 'failed', 'note': 'x'},
                 status='idle')
            assert now.count() == 0
            # A reload keeps the page's own messages, under what the transcript has from before, and the button.
            agent.update(status='busy', steer_messages=[{'id': 'm1', 'state': 'delivered', 'interrupt': 'done'},
                                                        {'id': 'm%d' % len(posts), 'state': 'queued'}])
            page.reload()
            page.evaluate("""async () => { (await import('/ui.js')).mount(document.querySelector('main'), {canAct: true}); }""")
            page.wait_for_selector('.ov-in')
            page.evaluate("""stream.onmessage({lastEventId: 'e:1', data: JSON.stringify({type: 'assistant',
              timestamp: '2026-12-01T14:00:00Z', message: {content: [{type: 'text', text: 'Still going.'}]}})})""")
            page.clock.run_for(5200)
            assert chip.all_inner_texts() == ['Read', 'Waiting for the next tool call'] and now.count() == 1
            assert page.locator('.ov-row.ov-in, .ov-row.ov-ag').first.inner_text().endswith('Still going.')
            sent = len(posts)
            now.click()
            posted(page, posts, sent + 1)
            page.clock.run_for(100)
            assert posts[-1] == ('interrupt', {'id': 'm%d' % (len(posts) - 1)}), posts
            # What the interrupt leaves in the transcript: a stopped call, one quiet line, nothing nobody typed.
            page.evaluate("""(line) => { const at = (s) => new Date(Date.now() + s * 1000).toISOString();
              const user = (content, extra) => ({type: 'user', message: {content}, ...extra});
              [{type: 'assistant', timestamp: at(-90), message: {content: [{type: 'tool_use', id: 'c', name: 'Bash', input: {command: 'sleep 600'}}]}},
               user([{type: 'tool_result', tool_use_id: 'c', is_error: true, content: "The user doesn't want to proceed"}],
                 {timestamp: at(0), toolDenialKind: 'user-rejected'}),
               user([{type: 'text', text: '[Request interrupted by user for tool use]'}], {timestamp: at(0)}),
               user(line, {timestamp: at(1), origin: {kind: 'human'}, promptSource: 'typed'}),
               {type: 'assistant', timestamp: at(4), message: {content: [{type: 'text', text: 'Stopped. Which branch?'}]}},
              ].forEach((r, i) => stream.onmessage({lastEventId: 'f:' + i, data: JSON.stringify(r)})); }""", PROMPT)
            page.clock.run_for(100)
            assert page.locator('.ov-in').count() == 2 and 'read it first' not in page.inner_text('.ov-lw')
            assert page.locator('.ov-bh').inner_text().startswith('Interrupted, ')
            assert '1 interrupted' in page.inner_text('.ov-tally') and page.locator('.ov-tally .bad').count() == 0
            shot(page, 'interrupt-after-%dx%d.png' % (width, height))
            page.close()

    def test_polls_leaving_and_failures_lose_nothing(self):
        # A hermes view on a stubbed sidecar whose polls, frames and answers the test hands out one by one.
        script = (Path(__file__).parent.parent / 'viewer' / 'ui.js').read_text()
        page = self.browser.new_page(viewport={'width': 1440, 'height': 900})
        page.route('**/*', lambda route: route.fulfill(
            body=script if route.request.url.endswith('/ui.js') else '<!doctype html><title>t</title><main></main>',
            content_type='text/javascript' if route.request.url.endswith('/ui.js') else 'text/html'))
        page.goto('http://view.example.test/#atlas')
        page.evaluate("""async () => {
          const json = (v, status = 200) => new Response(JSON.stringify(v), {status, headers: {'Content-Type': 'application/json'}});
          const later = window.setTimeout.bind(window);
          window.setTimeout = (f, ms, ...rest) => ms === 5000 ? (window.nextPoll = f, 0) : later(f, ms, ...rest);
          window.poll = async () => { await window.nextPoll(); await new Promise((r) => later(r, 20)); };
          window.sent = []; window.escaped = 0; window.sayStatus = 200; window.hold = null;
          const agent = (name) => ({name, kind: 'hermes', status: 'busy', age: 12, can_view: true, can_steer: true});
          window.agents = [agent('atlas'), agent('birch')];
          window.fetch = async (url, init = {}) => {
            url = String(url);
            if (url.endsWith('/api/agents')) return json({quick_replies: [], agents: window.agents});
            if (url.includes('/cfg')) return json({session: 'main', main: 'main', sessions: ['main', 'fix-composer']});
            if (init.method === 'POST') {
              window.sent.push([url.split('/').slice(-2).join('/'), JSON.parse(init.body).message || '', JSON.parse(init.body).session]);
              if (window.hold) await window.hold;
              if (init.signal && init.signal.aborted) throw new Error('aborted');
              if (url.endsWith('/say')) return json({error: 'no answer'}, window.sayStatus);
            }
            return json({rows: []});
          };
          window.streams = [];
          window.EventSource = class { constructor(url) { this.url = url; window.streams.push(this); } close() { this.closed = true; } };
          window.frame = (working, rows = []) => window.streams[window.streams.length - 1].onmessage({data: JSON.stringify(
            {live: working ? {run_id: 'r1', status: 'running', tool: 'terminal'} : null, rows})});
          document.addEventListener('keydown', (e) => { if (e.key === 'Escape') window.escaped++; });
          const {mount} = await import('/ui.js');
          mount(document.querySelector('main'), {canAct: true});
        }""")
        sent = lambda: page.evaluate('window.sent')
        page.wait_for_function('() => window.streams.length === 1')
        long = '\n'.join('line %d' % i for i in range(20))
        page.evaluate('(rows) => window.frame(true, rows)', [
            {'id': 1, 'role': 'user', 'content': long, 'ts': 1700000000},
            {'id': 2, 'role': 'assistant', 'content': '1. first\n\n2. second', 'ts': 1700000001}])
        assert page.locator('.ov-md ol').evaluate_all('(all) => all.map((l) => l.start)') == [1, 2]
        # Text opened by hand stays open when the transcript is painted again.
        page.click('.ov-tx + .ov-tgl')
        page.evaluate("window.frame(true, [{id: 3, role: 'assistant', content: 'more', ts: 1700000002}])")
        assert page.inner_text('.ov-tx + .ov-tgl') == 'Show less' and page.locator('.ov-clamp').count() == 0
        # Escape does not leave the agent while something is typed or queued.
        page.fill('.ov-msg', 'one')
        page.press('.ov-msg', 'Escape')
        assert page.evaluate('window.escaped') == 0 and page.input_value('.ov-msg') == 'one'
        for text in ('one', 'two'):
            page.fill('.ov-msg', text)
            page.press('.ov-msg', 'Enter')
        page.press('.ov-msg', 'Escape')
        assert page.evaluate('window.escaped') == 0 and sent() == []
        # The turn ends and the send fails: it is tried once, whatever the polls do, and the next one waits.
        page.evaluate('() => { window.sayStatus = 504; window.frame(false); }')
        page.wait_for_selector('.ov-qs:has-text("Not sent")')
        for _ in range(3):
            page.evaluate('window.poll()')
        assert sent() == [['atlas/say', 'one', 'main']]
        page.evaluate('() => { window.sayStatus = 200; window.hold = new Promise((r) => { window.release = r; }); }')
        page.click('text=Send again')
        page.wait_for_selector('.ov-qs:has-text("Sending")')
        assert page.locator('.ov-queue li').nth(0).locator('text=Remove').is_disabled(), 'on its way: too late to remove'
        page.evaluate('() => { window.release(); window.hold = null; }')
        page.wait_for_function('() => !document.querySelector(".ov-queue li")')
        assert [m[1] for m in sent()] == ['one', 'one', 'two']
        page.press('.ov-msg', 'Escape')
        assert page.evaluate('window.escaped') == 1, 'nothing to lose: the page may act on it'
        # Polls keep the keyboard where it is: on an agent's link and in an open menu.
        page.locator('.adir-it').nth(1).focus()
        page.evaluate('window.poll()')
        assert page.evaluate("document.activeElement.textContent.startsWith('birch')")
        page.click('.ov-sess')
        page.keyboard.press('ArrowDown')
        assert 'fix-composer' in page.evaluate('document.activeElement.textContent')
        page.evaluate('() => { window.agents[0].age = 17; return window.poll(); }')
        assert 'fix-composer' in page.evaluate('document.activeElement.textContent')
        page.keyboard.press('Escape')
        assert page.locator('.ov-sess').get_attribute('aria-expanded') == 'false'
        # An agent that goes away says so, and the line goes when it is back.
        page.evaluate("() => { window.all = window.agents; window.agents = [window.all[1]]; return window.poll(); }")
        assert page.inner_text('.ov-note') == 'atlas is not registered.' and page.locator('.ov-msg').is_disabled()
        page.evaluate("() => { window.agents = window.all; return window.poll(); }")
        assert not page.locator('.ov-note').is_visible() and page.locator('.ov-msg').is_enabled()
        assert page.inner_text('.ov-cnotes').startswith('Enter sends'), 'the old reason goes too'
        # Leaving in the middle of an interrupt still sends the message, to the session it was written in.
        page.evaluate('() => { window.sent = []; window.frame(true); window.hold = new Promise((r) => { window.release = r; }); }')
        page.fill('.ov-msg', 'stop that')
        page.press('.ov-msg', 'Enter')
        page.fill('.ov-msg', 'and then this')
        page.press('.ov-msg', 'Enter')
        now = page.locator('.ov-queue').get_by_role('button', name='Interrupt')
        assert now.count() == 2 and sent() == []
        now.first.click()
        page.wait_for_function('() => window.sent.length === 1')
        page.evaluate("() => { location.hash = '#birch%2Ffix-composer'; }")
        page.wait_for_function('() => window.streams.length === 2')
        page.evaluate('() => { window.release(); window.hold = null; }')
        page.wait_for_function('() => window.sent.length === 2')
        assert sent() == [['atlas/stop', '', 'main'], ['atlas/say', 'stop that', 'main']], sent()
        assert page.evaluate('window.streams.filter((s) => !s.closed).length') == 1
        # What is typed and queued stays with its agent, and comes back unsent.
        def go(agent, streams):
            page.evaluate('(hash) => { location.hash = hash; }', '#' + agent)
            page.wait_for_function('(n) => window.streams.length === n', arg=streams)
        assert page.input_value('.ov-msg') == ''
        go('atlas', 3)
        queued = page.locator('.ov-queue li')
        assert page.input_value('.ov-msg') == '' and queued.locator('.ov-qt').all_inner_texts() == ['and then this'], 'what went out is not offered again'
        page.evaluate('() => window.frame(true)')
        assert queued.locator('button:visible').all_inner_texts() == ['Send again', 'Remove']
        queued.get_by_text('Remove').click()
        page.evaluate('() => { window.sent = []; window.frame(true); }')
        for text in ('three', 'four'):
            page.fill('.ov-msg', text)
            page.press('.ov-msg', 'Enter')
        page.fill('.ov-msg', 'half a tho')
        go('birch', 4)
        assert page.input_value('.ov-msg') == '' and page.locator('.ov-queue li').count() == 0
        go('atlas', 5)
        page.evaluate('() => { window.frame(false); return window.poll(); }')
        assert page.input_value('.ov-msg') == 'half a tho' and sent() == []
        assert page.locator('.ov-qs').all_inner_texts() == ['Not sent', 'Not sent']
        # Leaving while one is on its way: its answer counts, and the next one waits for the reader.
        page.evaluate('() => { window.hold = new Promise((r) => { window.release = r; }); }')
        page.locator('text=Send again').first.click()
        page.wait_for_function('() => window.sent.length === 1')
        go('birch', 6)
        go('atlas', 7)
        assert page.locator('.ov-qs').all_inner_texts() == ['Sending', 'Not sent']
        page.evaluate('() => { window.release(); window.hold = null; }')
        page.wait_for_function('() => document.querySelectorAll(".ov-queue li").length === 1')
        page.evaluate('() => { window.frame(false); return window.poll(); }')
        assert [m[1] for m in sent()] == ['three'] and page.inner_text('.ov-qt') == 'four'
        page.click('text=Remove')
        page.fill('.ov-msg', '')
        assert page.evaluate('sessionStorage.length') == 0
        page.close()


if __name__ == '__main__':
    unittest.main()

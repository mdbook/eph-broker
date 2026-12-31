"""The pane server against a stand-in attach program: no tmux, no network beyond loopback, no real agent."""
import base64
import email.message
import http.client
import json
import os
import socket
import stat
import sys
import threading
import time
import types
import unittest
from unittest.mock import patch

import pane_pass
from viewer import panes
from viewer_support import ViewerTest

SECRET = 's' * 40
PASS_KEY = 'k' * 40
# Prints its terminal size on start and on every resize, echoes each line it reads, and leaves a mark on hangup.
ATTACH = '''
import os, signal, sys, time
def size(*a):
    s = os.get_terminal_size(0); print("SIZE %dx%d" % (s.columns, s.lines), flush=True)
def hup(*a):
    open(sys.argv[2], "w").close(); os._exit(0)
signal.signal(signal.SIGWINCH, size); signal.signal(signal.SIGHUP, hup)
print("PANE", sys.argv[1], os.ttyname(0) == os.ttyname(1), os.tcgetpgrp(0) == os.getpgrp(), flush=True); size()
try:
    for line in sys.stdin:
        if line.strip() == "quit": sys.exit()
        print("GOT", line.strip(), flush=True)
except OSError: pass
while True: time.sleep(0.05)   # the input can end just before the SIGHUP comes: stay for it, or the mark is missing
'''


class UnixHTTP(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__('localhost', timeout=10)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(10)
        self.sock.connect(self.path)


class Stream:
    def __init__(self, response, connection):
        self.response, self.connection, self.text = response, connection, ''

    def event(self):
        name = self.response.readline().decode().strip()[7:]
        data = self.response.readline()[6:].strip().decode()
        self.response.readline()
        return name, data if name == 'out' else json.loads(data)

    def until(self, want):
        """Read on until this event name arrives, or this text shows up in the output."""
        while want not in self.text:
            name, data = self.event()
            if name == 'out':
                self.text += base64.b64decode(data).decode()
            elif name == want:
                return data
        return None

    def close(self):
        self.response.close()
        self.connection.close()


class PaneServer(ViewerTest):
    def setUp(self):
        super().setUp()
        # The server's threads are daemons, so stopping it does not wait for the attach commands, and those write
        # into the temp folder on hangup. Registered here, this runs after the streams close and before the folder goes.
        self.attached, attach = [], panes.Panes.attach

        def record(*args):
            pane = attach(*args)
            self.attached.append(pane)
            return pane
        recording = patch.object(panes.Panes, 'attach', record)
        recording.start()
        self.addCleanup(recording.stop)
        self.addCleanup(self.wait_for_attached)
        self.secret, self.size, self.mark = (self.tmp_path / n for n in ('secret', 'size', 'hangup'))
        self.secret.write_text(SECRET + '\n')
        self.secret.chmod(0o400)
        self.size.write_text('90 30 on')
        self.config = {
            'listen': {'socket': str(self.tmp_path / 'p.sock')},
            'auth': {'user_header': 'X-User', 'groups_header': 'X-Groups', 'separator': '|', 'group': 'operators',
                     'secret_header': 'X-Proxy-Secret', 'secret_file': str(self.secret)},
            'targets': [{'match': 'demo(-[a-z]+)?', 'size': ['cat', str(self.size)],
                         'attach': [sys.executable, '-c', ATTACH, '{name}', str(self.mark)]}]}

    def wait_for_attached(self):
        for pane in self.attached:
            pane.process.wait(10)

    def load(self, **changes):
        path = self.tmp_path / 'panes.json'
        path.write_text(json.dumps(dict(self.config, **changes)))
        return panes.load(str(path))

    def serve(self, **changes):
        config = self.load(**changes)
        listener = panes.server(config)
        threading.Thread(target=listener.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True).start()
        self.addCleanup(listener.server_close)
        self.addCleanup(listener.shutdown)
        self.listener = listener
        return listener

    def connect(self):
        address = self.listener.server_address
        return UnixHTTP(address) if isinstance(address, str) else http.client.HTTPConnection(*address, timeout=10)

    def headers(self, user='kim', **changes):
        base = {'X-User': user, 'X-Groups': 'staff|operators', 'X-Proxy-Secret': SECRET,
                'Sec-Fetch-Site': 'same-origin', 'X-Broker-Action': '1', 'Content-Type': 'application/json'}
        base.update({k.replace('_', '-'): v for k, v in changes.items()})
        return {k: v for k, v in base.items() if v is not None}

    def post(self, path, data, headers=None):
        connection = self.connect()
        self.addCleanup(connection.close)
        connection.request('POST', path, json.dumps(data), headers or self.headers())
        response = connection.getresponse()
        return response.status, json.loads(response.read())

    def get(self, path, headers=None):
        connection = self.connect()
        connection.request('GET', path, headers=headers or self.headers())
        response = connection.getresponse()
        if response.status != 200 or path == '/healthz':
            body = json.loads(response.read())
            connection.close()
            return response.status, body
        stream = Stream(response, connection)
        self.addCleanup(stream.close)
        return stream

    def wait(self, check):
        deadline = time.monotonic() + 10
        while not check():
            assert time.monotonic() < deadline, 'timed out'
            time.sleep(0.02)

    # ---- the pane itself ----

    def test_type_into_a_pane_and_hang_up(self):
        self.serve()
        stream = self.get('/demo/stream')
        opened = stream.until('open')
        assert (opened['cols'], opened['rows']) == (90, 31)   # the window plus one status line
        stream.until('SIZE 90x31')
        assert 'PANE demo True True' in stream.text   # a real controlling terminal, in the foreground
        assert self.post('/demo/input', {'id': opened['id'], 'data': 'h\u00e9llo\r'}) == (200, {'ok': True})
        stream.until('GOT h\u00e9llo')
        stream.close()
        self.wait(self.mark.exists)   # closing the page hangs up the attach command
        self.wait(lambda: self.post('/demo/input', {'id': opened['id'], 'data': 'x'})[0] == 410)

    def test_the_pane_size_is_followed_never_set_by_the_browser(self):
        self.addCleanup(setattr, panes, 'SIZE_S', panes.SIZE_S)
        panes.SIZE_S = 0.1
        self.serve()
        stream = self.get('/demo/stream')
        stream.until('SIZE 90x31')
        self.size.write_text('120 50 2')
        assert stream.until('size') == {'cols': 120, 'rows': 52}
        stream.until('SIZE 120x52')

    def test_the_stream_ends_with_the_command_and_renews_on_time(self):
        self.addCleanup(setattr, panes, 'STREAM_S', panes.STREAM_S)
        self.serve()
        stream = self.get('/demo/stream')
        opened = stream.until('open')
        self.post('/demo/input', {'id': opened['id'], 'data': 'quit\r'})
        assert stream.until('end') == {'reason': 'ended'}
        panes.STREAM_S = 0
        stream = self.get('/demo/stream')
        opened = stream.until('open')
        assert stream.until('end') == {'reason': 'renew'}
        assert self.post('/demo/input', {'id': opened['id'], 'data': 'x'})[0] == 200, 'a key on its way at the renewal'

    def test_keys_need_the_stream_id_its_owner_and_its_agent(self):
        self.serve()
        opened = self.get('/demo/stream').until('open')
        good = {'id': opened['id'], 'data': 'x'}
        assert self.post('/demo/input', good, self.headers(user='lee'))[0] == 410
        assert self.post('/demo-two/input', good)[0] == 410
        assert self.post('/demo/input', dict(good, id='guess'))[0] == 410
        for bad in ({'id': opened['id']}, dict(good, data=''), dict(good, data=3), dict(good, id=None), []):
            assert self.post('/demo/input', bad)[0] == 400
        assert self.post('/demo/input', dict(good, data='x' * panes.BODY_BYTES))[0] == 413

    def test_unknown_agents_missing_panes_and_the_cap(self):
        self.serve(max_panes=1)
        for path in ('/other/stream', '/demo1/stream', '/-demo/stream', '/demo%2Fx/stream', '/demo/shell', '/demo', '/'):
            assert self.get(path)[0] == 404, path
        self.size.write_text('no such session')
        assert self.get('/demo/stream')[0] == 404
        self.size.write_text('90 30')
        stream = self.get('/demo/stream')
        assert stream.until('open')['rows'] == 30
        assert self.get('/demo/stream')[0] == 503
        stream.close()
        self.wait(lambda: isinstance(self.get('/demo/stream'), Stream))   # the slot comes back

    def test_the_folder_outlives_a_slow_hangup(self):
        """Cleanup waits for an attach command that is still busy with its hangup when the test is over."""
        inner = PaneServer()
        inner.setUp()
        slow = ATTACH.replace('def hup(*a):\n', 'def hup(*a):\n    import time; time.sleep(0.5)\n')
        assert slow != ATTACH
        inner.config['targets'][0]['attach'] = [sys.executable, '-c', slow, '{name}', str(self.mark)]
        try:
            inner.serve()
            inner.get('/demo/stream').until('SIZE')   # from here on it handles a hangup
        finally:
            clean = inner.doCleanups()
        assert clean and not inner.tmp_path.exists()
        assert self.mark.exists(), 'the folder went before the attach command had ended'

    # ---- who gets in ----

    def test_every_check_refuses_on_its_own(self):
        self.serve()
        bad = [dict(X_User=None), dict(X_User=' '), dict(X_Groups=None), dict(X_Groups='staff'),
               dict(X_Groups='operators-not'), dict(X_Groups='staff,operators'), dict(X_Proxy_Secret=None),
               dict(X_Proxy_Secret='wrong'), dict(X_Proxy_Secret=''), dict(Sec_Fetch_Site=None),
               dict(Sec_Fetch_Site='same-site'), dict(Sec_Fetch_Site='cross-site')]
        refused = (403, {'ok': False, 'error': 'forbidden'})
        for change in bad:
            assert self.get('/demo/stream', self.headers(**change)) == refused, change
            assert self.post('/demo/input', {}, self.headers(**change)) == refused, change
        for change in (dict(X_Broker_Action=None), dict(Content_Type='text/plain'), dict(Content_Type=None)):
            assert self.post('/demo/input', {}, self.headers(**change)) == refused, change
        assert self.get('/healthz', {'X-None': '1'}) == (200, {'ok': True})

    def talk(self, head, body, trickle=b''):
        """Send raw bytes, then `trickle` again and again. Everything the server says until it hangs up."""
        connection = self.connect()
        self.addCleanup(connection.close)
        connection.connect()
        connection.sock.sendall('\r\n'.join(head).encode() + b'\r\n\r\n' + body)
        connection.sock.settimeout(0.05)
        said, deadline = b'', time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                part = connection.sock.recv(65536)
                if not part:
                    return said
                said += part
            except socket.timeout:
                try:
                    if trickle:
                        connection.sock.sendall(trickle)
                except OSError:
                    trickle = b''   # the server hung up, but its answer may still be waiting to be read
            except ConnectionError:
                return said
        raise AssertionError('the connection stayed open')

    def test_talk_reads_an_answer_that_lands_just_before_a_failed_send(self):
        """The server answers and hangs up after talk() gave up waiting, but before it sends the next byte."""
        ours, server = socket.socketpair()
        self.addCleanup(server.close)
        answer = b'HTTP/1.1 408 Request Timeout\r\n\r\nslow'

        class Late:
            sendall, settimeout = ours.sendall, ours.settimeout

            def recv(self, size):
                try:
                    return ours.recv(size)
                except socket.timeout:
                    server.sendall(answer)
                    server.close()
                    raise

        self.connect = lambda: types.SimpleNamespace(sock=Late(), connect=lambda: None, close=ours.close)
        assert self.talk(['POST / HTTP/1.1'], b'{', trickle=b'x') == answer

    def test_a_leftover_body_never_becomes_the_next_request(self):
        """A proxy sends several people's requests down one connection."""
        self.serve()
        second = b'GET /healthz HTTP/1.1\r\nHost: x\r\n\r\n'
        for path in ('/healthz', '/demo/nothing'):
            for size in ('Content-Length: %d' % len(second), 'X-None: 1'):
                said = self.talk(['GET %s HTTP/1.1' % path, 'Host: x', size], second)
                assert said.count(b'HTTP/1.1 ') == 1, said

    def test_a_slow_body_cannot_hold_a_connection(self):
        for name in ('BODY_S', 'DRAIN_S'):
            self.addCleanup(setattr, panes, name, getattr(panes, name))
            setattr(panes, name, 0.3)
        self.serve()
        for change, status in ((dict(X_Groups='staff'), b'403'), ({}, b'408')):
            head = ['POST /demo/input HTTP/1.1', 'Host: x', 'Content-Length: 60000']
            head += ['%s: %s' % item for item in self.headers(**change).items()]
            start = time.monotonic()
            said = self.talk(head, b'{', trickle=b'x')
            assert said.startswith(b'HTTP/1.1 ' + status) and said.count(b'HTTP/1.1 ') == 1, said
            assert time.monotonic() - start < 5

    def test_a_repeated_header_is_refused(self):
        checker = panes.Panes(self.load())
        message = email.message.Message()
        for key, value in self.headers().items():
            message[key] = value
        assert checker.check(message, '', True) == 'kim'
        for key in self.headers():
            twice = email.message.Message()
            for k, value in list(message.items()) + [(key, message[key])]:
                twice[k] = value
            with self.assertRaises(panes.Refused):
                checker.check(twice, '', True)

    def test_the_socket_is_private_and_a_port_answers_only_its_sources(self):
        """Other accounts on the box cannot open the socket. On a port, a local caller is refused by address, even
        one that somehow has the secret."""
        self.serve()
        assert stat.S_IMODE(os.stat(self.listener.server_address).st_mode) == 0o600
        shared = str(self.tmp_path / 'shared.sock')
        self.serve(listen={'socket': shared, 'mode': '0660'})   # for a proxy in this server's group
        assert stat.S_IMODE(os.stat(shared).st_mode) == 0o660
        with self.assertRaises(ValueError):
            self.load(listen={'socket': shared, 'mode': '0666'})
        self.serve(listen={'host': '127.0.0.1', 'port': 0, 'allow': ['192.0.2.10']})
        for path in ('/demo/stream', '/healthz'):
            with self.assertRaises(ConnectionError):   # cut off without an answer
                self.get(path, self.headers(X_Forwarded_For='192.0.2.10'))
        self.serve(listen={'host': '127.0.0.1', 'port': 0, 'allow': ['127.0.0.1']})
        assert self.get('/demo/stream').until('open')

    # ---- messages ----

    def test_a_message_goes_to_the_configured_recipient_as_typed(self):
        out = self.tmp_path / 'sent'
        code = 'import sys; open(sys.argv[1], "w").write(sys.argv[2] + "|" + sys.stdin.read())'
        message = {'command': [sys.executable, '-c', code, str(out), '{to}'], 'to': {'demo': 'demo-bot@example.com'},
                   'users': ['kim'], 'prefix': 'Kim, from the Agents tab:'}
        self.serve(message=message)
        assert self.post('/demo/message', {'text': 'go on {to}\nplease'}) == (200, {'ok': True})
        assert out.read_text() == 'demo-bot@example.com|Kim, from the Agents tab:\ngo on {to}\nplease'
        out.unlink()
        # In the group, but not on the list.
        assert self.post('/demo/message', {'text': 'hi'}, self.headers(user='lee'))[0] == 403
        assert self.post('/demo-two/message', {'text': 'hi'})[0] == 404
        for text in ('', ' \n', None, 'x' * 4001):
            assert self.post('/demo/message', {'text': text})[0] == 400
        assert not out.exists()

    def test_a_failed_message_says_so_and_messages_are_off_by_default(self):
        self.serve(message={'command': ['false'], 'to': {'demo': 'x'}, 'users': ['kim']})
        assert self.post('/demo/message', {'text': 'hi'})[0] == 502
        os.unlink(self.listener.server_address)
        self.serve()
        assert self.post('/demo/message', {'text': 'hi'})[0] == 404

    # ---- passes ----

    def keyed(self, *without, **changes):
        """A server with the key for passes, and without these settings of auth."""
        key = self.tmp_path / 'pass-key'
        key.write_text(PASS_KEY + '\n')
        key.chmod(0o400)
        self.enterContext_(patch.dict(os.environ, {'BROKER_PANE_PASS_KEY_ENV': 'PANE_KEY', 'PANE_KEY': PASS_KEY}))
        auth = {k: v for k, v in self.config['auth'].items() if k not in without}
        return self.serve(auth=dict(auth, pass_key_file=str(key)), **changes)

    def enterContext_(self, context):   # unittest has its own from Python 3.11 on
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)

    def ticket(self, *may, person='kim', agent='demo', **changes):
        """The headers of somebody outside the group, with a pass for these rights."""
        made = pane_pass.issue(person, agent, ['agents.' + m for m in may])
        return self.headers(**{'X_Groups': 'staff', 'X_Pane_Pass': made, **changes})

    def test_a_pass_replaces_the_group(self):
        self.keyed()
        first = self.ticket('pane', 'type')
        stream = self.get('/demo/stream', first)
        opened = stream.until('open')
        assert opened['pass'] is True
        for _ in range(2):   # the pass that opened it covers every key
            assert self.post('/demo/input', {'id': opened['id'], 'data': 'hi\r'}, first)[0] == 200
        stream.until('GOT hi')
        assert self.post('/demo/input', {'id': opened['id'], 'data': 'x'}, self.ticket('pane'))[0] == 403, 'only watching'
        assert self.get('/demo/stream', self.ticket('message'))[0] == 403
        assert self.get('/demo/stream', self.ticket())[0] == 403

    def test_a_pass_that_is_no_good(self):
        """Expired, changed, for another agent, for another person, replayed: number 7 of the design's tests."""
        self.keyed()
        refused = (403, {'ok': False, 'error': 'forbidden'})
        good = lambda **kw: self.ticket('pane', 'type', 'message', **kw)
        assert self.get('/demo/stream', self.headers()) == (403, dict(refused[1], **{'pass': True})), 'none at all'
        with patch.object(pane_pass.time, 'time', lambda: 1000.0):
            old = good()
        with patch.object(pane_pass, 'PASS_S', 3600):
            late = good()
        with patch.dict(os.environ, {'PANE_KEY': 'x' * 40}):
            other_key = good()
        whole = good()['X-Pane-Pass']
        text, signature = whole.split('.')
        data = json.loads(base64.urlsafe_b64decode(text))
        forged = base64.urlsafe_b64encode(json.dumps(dict(data, agent='demo-two')).encode()).decode()
        bad = {'expired': old, 'ends too late': late, 'another key': other_key, 'another agent': good(agent='demo-two'),
               'another person': good(person='lee'), 'nobody': good(person=''),
               'no signature': self.headers(X_Pane_Pass=text), 'empty': self.headers(X_Pane_Pass=''),
               'half a signature': self.headers(X_Pane_Pass=whole[:-1]), 'not a pass': self.headers(X_Pane_Pass='\xe9.\xe9'),
               'changed': self.headers(X_Pane_Pass=forged + '.' + signature)}
        for name, headers in bad.items():
            assert self.get('/demo/stream', headers) == refused, name
            for route in ('input', 'renew', 'message'):
                assert self.post('/demo/' + route, {'id': 'x', 'data': 'x', 'text': 'x'}, headers) == refused, (name, route)
        assert self.get('/demo-two/stream', self.headers(X_Pane_Pass=forged + '.' + signature)) == refused, 'changed'
        for change in (dict(X_Proxy_Secret='wrong'), dict(X_User=None), dict(Sec_Fetch_Site='cross-site')):
            assert self.get('/demo/stream', good(**change))[0] == 403, 'a pass replaces the group and nothing else'
        assert not self.panes_of(self.listener).open

    def panes_of(self, listener):
        """The Panes behind a server: the handler class closes over it."""
        return next(cell.cell_contents for cell in listener.RequestHandlerClass.route.__closure__
                    if isinstance(cell.cell_contents, panes.Panes))

    def test_a_pass_counts_once(self):
        out = self.tmp_path / 'sent'
        code = 'import sys; open(sys.argv[1], "a").write(sys.stdin.read() + "|")'
        self.keyed(message={'command': [sys.executable, '-c', code, str(out)], 'to': {'demo': 'x'}})
        opens = self.ticket('pane', 'type', 'message')
        opened = self.get('/demo/stream', opens).until('open')
        assert self.get('/demo/stream', opens)[0] == 403, 'a second terminal'
        assert self.post('/demo/message', {'text': 'hi'}, opens)[0] == 403, 'the pass of a terminal sends no message'
        second = self.get('/demo/stream', self.ticket('pane', 'type')).until('open')
        assert self.post('/demo/input', {'id': second['id'], 'data': 'x'}, opens)[0] == 403, 'keys for another terminal'
        assert self.post('/demo/renew', {'id': second['id']}, opens)[0] == 403
        once = self.ticket('message')
        assert self.post('/demo/message', {'text': 'hi'}, once)[0] == 200, 'no list of users: the right is enough'
        assert self.post('/demo/message', {'text': 'hi'}, once)[0] == 403
        assert out.read_text() == 'hi|'
        fresh = self.ticket('pane', 'type')
        assert self.post('/demo/renew', {'id': opened['id']}, fresh) == (200, {'ok': True})
        assert self.get('/demo/stream', fresh)[0] == 403, 'nor does the pass that renewed one open another'
        for bad, status in (({'id': 'guess'}, 410), ({}, 400), ({'id': 3}, 400)):
            assert self.post('/demo/renew', bad, self.ticket('pane'))[0] == status, bad

    def test_the_list_of_users_still_counts_with_a_pass(self):
        self.keyed(message={'command': ['true'], 'to': {'demo': 'x'}, 'users': ['lee']})
        assert self.post('/demo/message', {'text': 'hi'}, self.ticket('message'))[0] == 403
        assert self.post('/demo/message', {'text': 'hi'}, self.ticket('message', person='lee', X_User='lee'))[0] == 200

    def test_a_terminal_closes_when_its_pass_runs_out(self):
        self.enterContext_(patch.object(panes, 'PASS_S', 2))
        self.enterContext_(patch.object(pane_pass, 'PASS_S', 2))
        self.keyed()
        start = time.monotonic()
        stream = self.get('/demo/stream', self.ticket('pane', 'type'))
        opened = stream.until('open')
        time.sleep(1)
        renewed = time.monotonic()
        last = self.ticket('pane', 'type')
        assert self.post('/demo/renew', {'id': opened['id']}, last)[0] == 200
        # The right is taken away here: the broker gives no more passes, and one without the right renews nothing.
        assert self.post('/demo/renew', {'id': opened['id']}, self.ticket('message'))[0] == 403
        assert stream.until('end') == {'reason': 'pass'}
        assert time.monotonic() - start > 2.5 and 1.5 < time.monotonic() - renewed < 5
        self.wait(self.mark.exists)
        assert self.post('/demo/input', {'id': opened['id'], 'data': 'x'}, last)[0] == 403

    def test_without_rules_a_pass_leaves_it_to_the_group(self):
        self.keyed()
        by_group = lambda **kw: self.headers(X_Pane_Pass=pane_pass.issue('kim', 'demo', None), **kw)
        stream = self.get('/demo/stream', by_group())
        opened = stream.until('open')
        assert self.post('/demo/input', {'id': opened['id'], 'data': 'x'}, by_group())[0] == 200
        assert self.get('/demo/stream', by_group(X_Groups='staff'))[0] == 403

    def test_the_name_can_come_from_the_pass(self):
        """With the broker's own login no proxy sets a user header."""
        self.keyed('user_header', 'groups_header', 'group')
        nameless = dict(X_User=None, X_Groups=None)
        assert self.get('/demo/stream', self.headers(X_Pane_Pass=pane_pass.issue('kim', 'demo', None), **nameless))[0] == 403
        with self.assertLogs(panes.log, 'INFO') as logs:
            opened = self.get('/demo/stream', self.ticket('pane', **nameless)).until('open')
        assert "'kim' opened demo" in ''.join(logs.output)
        assert self.post('/demo/input', {'id': opened['id'], 'data': 'x'},
                         self.ticket('pane', 'type', person='lee', **nameless))[0] == 410, "another person's terminal"

    def test_a_server_without_a_key_does_not_know_passes(self):
        self.serve()
        opened = self.get('/demo/stream', self.headers(X_Pane_Pass='anything')).until('open')
        assert 'pass' not in opened
        assert self.post('/demo/renew', {'id': opened['id']})[0] == 404
        assert self.get('/demo/stream', self.headers(X_Groups='staff')) == (403, {'ok': False, 'error': 'forbidden'})

    def test_a_bad_key_never_starts(self):
        key, auth = self.tmp_path / 'pass-key', self.config['auth']
        keyed = dict(auth, pass_key_file=str(key))
        for content, mode in (('short', 0o600), (SECRET, 0o600), (PASS_KEY, 0o644)):
            key.write_text(content)
            key.chmod(mode)
            with self.assertRaises(ValueError, msg=content):
                self.load(auth=keyed)
        key.chmod(0o600)
        self.load(auth=keyed)
        for gone in (('group',), ('groups_header',), ('user_header',), ('secret_file',), ('secret_header',)):
            with self.assertRaises(ValueError, msg=str(gone)):
                self.load(auth={k: v for k, v in keyed.items() if k not in gone})

    # ---- what the log holds ----

    def test_the_log_names_the_pane_and_never_the_text(self):
        self.serve()
        with self.assertLogs(panes.log, 'INFO') as logs:
            stream = self.get('/demo/stream')
            opened = stream.until('open')
            self.post('/demo/input', {'id': opened['id'], 'data': 'hunter2\r'})
            stream.until('GOT hunter2')
            stream.close()
            self.wait(lambda: 'closed' in ''.join(logs.output))
        text = ''.join(logs.output)
        assert "'kim' opened demo" in text and 'hunter2' not in text and opened['id'] not in text

    # ---- config ----

    def test_a_bad_config_never_starts(self):
        auth, target = self.config['auth'], self.config['targets'][0]
        port = {'host': '127.0.0.1', 'port': 0, 'allow': ['192.0.2.0/24']}
        self.load(listen=port)
        for change in (dict(listen={}), dict(listen=dict(port, allow=[])),
                       dict(listen=dict(port, allow=['192.0.2.1/24'])),
                       dict(listen={'host': '127.0.0.1', 'port': 0}), dict(listen=dict(port, socket='/x')),
                       dict(targets=[]), dict(targets=[dict(target, attach=[])]),
                       dict(targets=[dict(target, attach='x y')]),
                       dict(targets=[dict(target, atach=['x'])]), dict(auth=dict(auth, group='')),
                       dict(auth={k: v for k, v in auth.items() if k != 'group'}), dict(max_panes=0), dict(extra=1),
                       dict(message={'command': ['x'], 'to': {}, 'users': []})):
            with self.assertRaises(ValueError, msg=str(change)):
                self.load(**change)
        self.secret.chmod(0o440)
        with self.assertRaises(ValueError):
            self.load()
        self.secret.chmod(0o600)
        self.secret.write_text('short')
        with self.assertRaises(ValueError):
            self.load()


if __name__ == '__main__':
    unittest.main()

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

from viewer import panes
from viewer_support import ViewerTest

SECRET = 's' * 40
# Prints its terminal size on start and on every resize, echoes each line it reads, and leaves a mark on hangup.
ATTACH = '''
import os, signal, sys
def size(*a):
    s = os.get_terminal_size(0); print("SIZE %dx%d" % (s.columns, s.lines), flush=True)
def hup(*a):
    open(sys.argv[2], "w").close(); os._exit(0)
signal.signal(signal.SIGWINCH, size); signal.signal(signal.SIGHUP, hup)
print("PANE", sys.argv[1], os.ttyname(0) == os.ttyname(1), os.tcgetpgrp(0) == os.getpgrp(), flush=True); size()
for line in sys.stdin:
    if line.strip() == "quit": break
    print("GOT", line.strip(), flush=True)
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

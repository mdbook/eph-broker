"""The Pane side of the Agents tab in a real browser, against the real pane server and a stand-in terminal program."""
import hashlib
import json
import re
import shutil
import subprocess
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import dash
import pane_pass
from viewer import directory, panes
from viewer.server import SCRIPTS, VENDOR
from viewer_support import BrowserTest, shot

VIEWER = Path(__file__).parent.parent / 'viewer'
SECRET = 's' * 40
# A full-screen program like a harness: raw keys in, each read shown as one [chunk], mouse reporting asked for.
PROGRAM = r'''
import os, sys, tty
tty.setraw(0)
def out(s): os.write(1, s.encode())
out("\x1b[?1049h\x1b[2J\x1b[H\x1b[?1002h\x1b[?1006h\x1b[?1004h\x1b[1mdemo harness\x1b[0m\r\n")
out("\x1b[31mred\x1b[0m \x1b[38;2;250;250;250mpale\x1b[0m " + "x" * 80 + "END\r\n")
while True:
    data = os.read(0, 4096)
    if data == b"\x04": break
    if data == b"Q":   # every question a terminal answers, bracketed paste on, mouse modes hidden among others
        out("\x1b[c\x1b[>c\x1b[5n\x1b[6n\x1b[?6n\x1b[4$p\x1b[?2004$p\x1bP$qm\x1b\\\x1b[18t")
        out("".join("\x1b]%s;?\x07" % n for n in ("4;1", "10", "11", "12")))
        out("\x1b[?2004h\x1b[?25;1002;1006hasked")
        continue
    out("[" + data.decode("utf-8", "replace").encode("unicode_escape").decode() + "]")
'''
BASE = '/viewer/agents/'


def node(script):
    done = subprocess.run(['node', '--input-type=module', '-e', script], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, timeout=30, cwd=str(VIEWER))
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


class PaneLogicTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'node unavailable')
    def test_keys_batches_and_events(self):
        result = node('''
import {keyData, nextBatch, pieces, sender, eventParser} from './pane.js';
const drain = (q) => { const out = []; while (q.length) out.push(nextBatch(q)); return out; };
const posts = [], events = [];
let release; const gate = new Promise((r) => { release = r; });
const s = sender(async (d) => { posts.push(d); if (posts.length === 1) await gate; }, () => {});
'one'.split('').forEach((c) => s.push(c)); s.push('\\r'); release();
await new Promise((r) => setTimeout(r, 20));
let failures = 0, tried = 0;
const f = sender(async () => { tried++; throw new Error('gone'); }, () => { failures++; });
f.push('a'); f.push('b'); await new Promise((r) => setTimeout(r, 20));
const kept = [], h = sender(async (d) => { kept.push(d); await new Promise((r) => setTimeout(r, 10)); }, () => {});
h.push('a'); const quiet = h.hold(); h.push('b'); await quiet; h.push('c');
const before = [...kept], waiting = h.pending(); h.release(); await new Promise((r) => setTimeout(r, 30));
const parse = eventParser((n, d) => events.push([n, d]));
parse('event: open\\nda'); parse('ta: {"id":1}\\n\\nevent: out\\ndata: aGk=\\n'); parse('\\n');
const long = 'x'.repeat(9999) + '\\ud83d\\ude00' + 'y';
console.log(JSON.stringify({
  keys: ['Esc', 'STab', 'Up', 'C-c', 'C-w', 'C-1', 'nope'].map(keyData),
  batches: drain(['h', 'i', '\\r', 'a', '\\x7f', '\\x7f', 'b', '\\x1b[A', '\\x1b[A', '\\x1b[B', '\\x1bOB', '\\x1bOB', '\\r', '\\r']),
  mark: [1, 5, 6, 7].map((n) => pieces('x'.repeat(10000 - n) + '\x1b[201~' + 'y')).map((p) => p.some((x) => x.includes('\x1b[201~'))),
  before, waiting, kept, posts, failures, tried, events, cut: pieces(long).map((p) => p.length), whole: pieces(long).join('') === long}));
''')
        assert result['keys'] == ['\x1b', '\x1b[Z', '\x1b[A', '\x03', '\x17', '', ''], result
        # Enter never rides along with text: a harness would take the pair for a paste and not submit it.
        assert result['batches'] == ['hi', '\r', 'a', '\x7f\x7f', 'b', '\x1b[A\x1b[A', '\x1b[B', '\x1bOB\x1bOB', '\r', '\r'], result
        assert result['before'] == ['a'] and result['waiting'] and result['kept'] == ['a', 'bc'], result
        assert result['posts'] == ['o', 'ne', '\r'], result
        assert result['failures'] == 1 and result['tried'] == 1, 'keys that may have arrived are never sent again'
        assert result['events'] == [['open', '{"id":1}'], ['out', 'aGk=']], result
        assert result['cut'] == [9999, 3] and result['whole'], result
        assert result['mark'] == [True] * 4, 'half of the mark that ends a paste would leave the agent waiting for the rest'

    def test_vendored_files_are_the_listed_ones(self):
        readme = (VIEWER / 'vendor' / 'README.md').read_text()
        for path in VENDOR:
            name = path.rsplit('/', 1)[1]
            digest = hashlib.sha256((VIEWER / 'vendor' / name).read_bytes()).hexdigest()
            assert re.search(re.escape(name) + r'`.*' + digest, readme), name
        assert "'vendor/xterm-6.0.0.mjs'" in (VIEWER / 'pane.js').read_text()

    def test_pane_hosts_setting(self):
        hosts = directory.pane_hosts('[{"match": "a-.*", "url": "/pane/a"}, {"match": ".*", "url": "/pane/b"}]')
        assert [rest for match, *rest in hosts if match.fullmatch('a-1')] == [['/pane/a', False, True, None], ['/pane/b', False, True, None]]
        assert directory.pane_hosts('[{"match": "a", "url": "/pane/a", "messages": true}]')[0][2] is True
        assert directory.pane_hosts('[{"match": "a", "url": "/pane/a", "messages": true, "pane": false}]')[0][1:] == ('/pane/a', True, False, None)
        assert directory.pane_hosts('[{"match": "a", "url": "/pane/a", "sender": "b@example.com", "prefix": "Kim:"}]')[0][4] == {
            'sender': 'b@example.com', 'prefix': 'Kim:'}
        for bad in ('"prefix": "Kim:"', '"sender": ""', '"sender": 5'):
            with self.assertLogs('eph-broker.viewer', 'ERROR'):
                assert directory.pane_hosts('[{"match": "a", "url": "/pane/a", %s}]' % bad) == [], bad
        assert directory.pane_hosts('') == []
        for bad in ('{}', '[1]', '[{"match": "a"}]', '[{"match": "a", "url": "/pane", "messages": "yes"}]', '[{"match": "a", "url": "/pane", "pane": 0}]',
                    '[{"match": "(", "url": "/pane"}]', 'nope',
                    '[{"match": "a", "url": "/pane/../api"}]', '[{"match": "a", "url": "/pane/.."}]', '[{"match": "a", "url": "/./pane"}]',
                    '[{"match": "a", "url": "https://other.example.test/"}]', '[{"match": "a", "url": "//other.example.test"}]'):
            with self.assertLogs('eph-broker.viewer', 'ERROR'):
                assert directory.pane_hosts(bad) == [], bad


class PanePageTest(BrowserTest):
    def setUp(self):
        super().setUp()
        secret, program = self.tmp_path / 'secret', self.tmp_path / 'program.py'
        secret.write_text(SECRET)
        secret.chmod(0o600)
        program.write_text(PROGRAM)
        config = self.tmp_path / 'panes.json'
        config.write_text(json.dumps({
            'listen': {'host': '127.0.0.1', 'port': 0, 'allow': ['127.0.0.1']},
            'auth': {'user_header': 'X-User', 'groups_header': 'X-Groups', 'group': 'ops', 'secret_header': 'X-Secret',
                     'secret_file': str(secret)},
            'targets': [{'match': 'kestrel', 'attach': [sys.executable, str(program)], 'cols': 100, 'rows': 32}],
            'message': {'command': [sys.executable, '-c', 'import sys; open(sys.argv[1], "a").write(sys.stdin.read() + "|")',
                                    str(self.tmp_path / 'sent')], 'to': {'kestrel': 'x'}, 'users': ['kim']}}))
        loaded = panes.load(str(config))
        self.panes = panes.Panes(loaded)
        pane_handler, test = panes.handler(self.panes), self
        self.pane_needs, self.signed_in, self.can, self.may = None, True, True, None
        self.status, self.steered, self.pane_open = 'idle', [], True
        self.got, self.fault, into_pane = [], lambda data: None, self.panes.type
        self.before = lambda path: None
        self.rights, self.passes = None, 0     # what the broker's passes say; None: it has no key

        def type_keys(name, user, data):
            self.fault(data['data'])
            into_pane(name, user, data)
            self.got.append(data['data'])
        self.panes.type = type_keys

        class Coalescer:
            lock, live, pending, deduped = threading.Lock(), {}, {}, 0

            def pending_held_by(self):
                return {}

        class Broker:
            coalescer, echo_guard, rejected = Coalescer(), type('E', (), {'dropped': 0})(), 0
        with patch.object(dash, 'fleet_snapshot', return_value={'agents': []}):
            state = json.dumps(dash.snapshot(Broker()), default=str)
        page = dash.module_page([{'name': 'agents', 'label': 'Agents'}])
        up = json.dumps({'agents': {'state': 'up', 'version': '1', 'restarts': 0, 'since': 1}})

        class Host(pane_handler):
            """The page, the directory and the pane path on one origin, as the sign-in proxy serves them."""
            def serve(self, body, kind, status=200):
                self.send_response(status)
                self.send_header('Content-Type', kind)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def proxied(self, method):
                if not test.signed_in:
                    self.send_response(302)
                    self.send_header('Location', 'http://sign-in.example.test/')
                    self.send_header('Content-Length', '0')
                    return self.end_headers()
                self.path = self.path[len('/pane/box'):]
                for key, value in (('X-User', 'kim'), ('X-Groups', 'ops'), ('X-Secret', SECRET)):
                    self.headers[key] = value
                return method(self)

            def do_POST(self):
                if self.path == BASE + 'api/agents/kestrel/steer':
                    test.steered.append(json.loads(self.rfile.read(int(self.headers['Content-Length'])))['text'])
                    return self.serve(b'{"ok": true, "id": "0123456789abcdef", "state": "pending"}', 'application/json')
                if self.path == '/access/pane-pass' and test.rights is not None:
                    test.passes += 1
                    name = json.loads(self.rfile.read(int(self.headers['Content-Length'])))['agent']
                    if test.rights == 'no rule':        # access_gate.NO_ACCESS
                        return self.serve(b'{"ok": false, "error": "you have no access yet, ask an admin"}', 'application/json', 401)
                    if not test.rights:
                        return self.serve(b'{"ok": false}', 'application/json', 404)
                    return self.serve(json.dumps({'ok': True, 'pass': pane_pass.issue('kim', name, test.rights)}).encode(),
                                      'application/json')
                return self.proxied(pane_handler.do_POST)

            def do_GET(self):
                if self.path.startswith('/pane/box/'):
                    return self.proxied(pane_handler.do_GET)
                path = self.path.split('?')[0]
                test.before(path)
                if path == '/':
                    return self.serve(page.encode(), 'text/html')
                if path == BASE + 'api/agents':
                    agents = [{'name': n, 'kind': 'claude-code', 'status': test.status, 'age': 5, 'pane': test.pane_needs,
                               'can_steer_pull': n != 'atlas', 'pane_messages': n != 'atlas', 'pane_open': n != 'atlas' and test.pane_open,
                               'pane_url': '/pane/box' if n != 'atlas' else None,
                               **({} if test.may is None else {'may': test.may})} for n in ('atlas', 'juniper', 'kestrel')]
                    return self.serve(json.dumps({'agents': agents}).encode(), 'application/json')
                file = path[len(BASE) - 1:] if path.startswith(BASE) else ''
                if file in SCRIPTS or file in VENDOR:
                    return self.serve((VIEWER / file[1:]).read_bytes(), SCRIPTS.get(file) or VENDOR[file])
                body = {'/state': state, '/viewer-status': up, BASE + 'fleet-index': '["kestrel"]',
                        '/actions': json.dumps({'allowed': test.can})}.get(path)
                if body is None:
                    return self.send_error(404)
                self.serve(body.encode(), 'application/json')

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Host)
        self.server.daemon_threads = True
        # Pages leave with requests open. A traceback printed for one while Python shuts down aborts the whole run.
        self.server.handle_error = lambda request, address: None
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = 'http://127.0.0.1:%d/#module/agents/' % self.server.server_port

    def browse(self, run, width=1280, height=800, touch=False, scheme='light', browser=None):
        context = (browser or self.browser).new_context(viewport={'width': width, 'height': height}, has_touch=touch,
                                                        is_mobile=touch, color_scheme=scheme)
        try:
            page, errors = context.new_page(), []
            page.set_default_timeout(8000)
            page.on('pageerror', lambda e: errors.append(str(e)))
            run(page)
            assert not errors, errors
        finally:
            context.close()

    def shot(self, page, name):
        shot(page, name + '.png')

    TEXT = "() => [...document.querySelectorAll('.ov-grid .xterm-rows > div')].map((r) => r.textContent).join('\\n')"

    def shows(self, page, text):
        page.wait_for_function('(want) => (' + self.TEXT + ')().includes(want)', arg=text, timeout=8000)

    def typed(self, page, last):
        """What the program read, once it ends with `last`. Where one read stops and the next starts is up to the system."""
        joined = "(" + self.TEXT + ")().replace(/^[^[]*/, '').trimEnd().replaceAll('][', '')"
        page.wait_for_function('(last) => ' + joined + ".endsWith(last + ']')", arg=last, timeout=8000)
        return page.evaluate(joined)[1:-1]

    def typing(self, page):
        return page.evaluate("document.querySelector('.ov-scr').classList.contains('on')")

    def open(self, page, name='kestrel'):
        page.goto(self.url + name)
        page.click('.ov-seg button:has-text("Pane")')

    def test_keyboard(self):
        def run(page):
            page.goto(self.url + 'kestrel')
            page.wait_for_selector('.ov-seg')
            assert page.locator('.ov-pane').count() == 0 and not self.panes.open, 'opens on the transcript'
            page.click('.ov-seg button:has-text("Pane")')
            self.shows(page, 'demo harness')
            assert not self.typing(page), 'a pane opens as watching'
            page.keyboard.type('zz')
            page.click('.ov-scr')
            assert self.typing(page)
            page.keyboard.type('hello')
            page.keyboard.press('Enter')
            page.keyboard.press('ArrowUp')
            text = self.typed(page, '\\x1b[A')
            assert text == 'hello\\r\\x1b[A', text      # and no z from before the click
            self.shot(page, 'desktop-typing')
            page.click('.ov-sendkey > button')
            self.shot(page, 'desktop-keys')
            page.click('.ov-key:has-text("Ctrl W")')
            self.typed(page, '\\x17')
            assert self.typing(page), 'the strip under the pane keeps the focus'
            page.keyboard.press('Escape')      # closes the key list, then belongs to the agent, never to the dashboard
            assert not page.locator('.ov-keypop').is_visible()
            page.keyboard.press('Escape')
            self.typed(page, '\\x1b')
            page.mouse.wheel(0, 300)
            page.keyboard.press('Shift+Escape')
            assert not self.typing(page)
            page.click('.ov-scr')
            page.click('.ov-idn')
            assert not self.typing(page), 'a click outside stops typing'
            # Neither the clicks, the wheel nor the focus changes reached the pane.
            page.wait_for_timeout(200)
            assert '\\x1b[<' not in page.evaluate(self.TEXT) and '\\x1b[I' not in page.evaluate(self.TEXT)
            page.click('.ov-seg button:has-text("Transcript")')
            assert page.locator('.ov-pane').count() == 0
            self.wait(lambda: not self.panes.open)
        self.browse(run)

    def hint_line(self, page, text, **wait):
        page.wait_for_selector('.ov-cin [role=status]:has-text("%s")' % text, **wait)

    def hint(self, page, text):
        page.wait_for_selector('.ov-ptxt:has-text("%s")' % text)

    def test_a_lost_key_stops_the_typing(self):
        def fault(data):
            if '/' in data and not failed:
                failed.append(data)
                raise panes.Refused(502, 'lost')
        failed, self.fault = [], fault

        def run(page):
            self.open(page)
            self.shows(page, 'demo harness')
            page.click('.ov-scr')
            page.keyboard.type('rm -rf /tmp/a/b', delay=60)
            page.keyboard.press('Enter')
            self.hint(page, 'may not have arrived')
            page.wait_for_timeout(300)
            assert failed and ''.join(self.got) == 'rm -rf ' and not self.typing(page), self.got
            self.hint(page, 'may not have arrived')
            assert page.is_disabled('.ov-sendkey > button')
            page.click('.ov-scr')
            self.hint(page, 'Typing to kestrel')
            page.keyboard.type('x')
            self.wait(lambda: self.got[-1] == 'x')
        self.browse(run)

    def test_key_buttons_wait_for_a_click_after_a_lost_key(self):
        def fault(data):
            if data == '\x1b':
                raise panes.Refused(502, 'lost')
        self.fault = fault

        def run(page):
            self.open(page)
            self.shows(page, 'demo harness')
            page.click('.ov-sendkey > button')
            page.click('.ov-key:has-text("Esc")')
            self.hint(page, 'may not have arrived')
            page.click('.ov-key:has-text("Ctrl D")', force=True)
            page.wait_for_timeout(300)
            assert self.got == [] and not self.typing(page), self.got
            assert page.evaluate("document.querySelector('.ov-pane').contains(document.activeElement)")
            page.click('.ov-scr')
            page.click('.ov-sendkey > button')
            page.click('.ov-key:has-text("Ctrl C")')
            self.wait(lambda: self.got == ['\x03'])
        self.browse(run)

    def test_keys_never_arrive_late(self):
        held, release = [], threading.Event()

        def fault(data):
            if data in 'ab':
                held.append(data)
                release.wait(20)
                raise panes.Refused(502, 'held')

        def drop():
            raise OSError('connection lost')
        self.fault = fault
        self.addCleanup(release.set)

        def run(page):
            # The page's own limit on a hung request, shortened for the test.
            source = (VIEWER / 'pane.js').read_text()
            assert 'KEY_MS = 15000' in source
            page.route('**/pane.js?*', lambda route: route.fulfill(
                body=source.replace('KEY_MS = 15000', 'KEY_MS = 1500'), content_type='text/javascript'))
            self.open(page)
            self.shows(page, 'demo harness')
            page.click('.ov-scr')
            page.keyboard.press('a')
            self.wait(lambda: held)
            page.keyboard.type('yes')
            page.keyboard.press('Enter')
            self.hint(page, 'may not have arrived')
            assert not self.typing(page)
            page.click('.ov-scr')
            page.keyboard.press('b')
            self.wait(lambda: len(held) == 2)
            page.keyboard.type('yes')
            next(iter(self.panes.open.values())).resized = drop      # the stream breaks while a key hangs
            page.wait_for_selector('.ov-notice:has-text("Connection dropped")')
            page.keyboard.type('yes')
            self.hint(page, 'may not have arrived')                  # connected again
            page.keyboard.type('yes')
            page.keyboard.press('Enter')
            release.set()
            page.wait_for_timeout(300)
            assert self.got == [] and not self.typing(page), self.got
        with patch.object(panes, 'SIZE_S', .2):
            self.browse(run)

    def test_a_background_tab_gives_its_pane_back(self):
        def run(page):
            source, asked = (VIEWER / 'pane.js').read_text(), []
            assert 'HIDDEN_MS = 60000' in source

            def serve(route):
                asked.append(route.request.url)
                route.fulfill(body=source.replace('HIDDEN_MS = 60000', 'HIDDEN_MS = 600'), content_type='text/javascript')
            page.route('**/pane.js?*', serve)

            def look(hidden):
                page.evaluate('''(hidden) => { Object.defineProperty(document, 'hidden', {configurable: true, get: () => hidden});
                    document.dispatchEvent(new Event('visibilitychange')); }''', hidden)
            self.open(page)
            self.shows(page, 'demo harness')
            assert len(asked) == 1 and 'v=1' in asked[0], 'pane.js follows the version of ui.js: %s' % asked
            first = list(self.panes.open)
            look(True)
            page.wait_for_timeout(200)
            look(False)
            page.wait_for_timeout(700)
            assert list(self.panes.open) == first, 'a short look elsewhere keeps the pane'
            page.click('.ov-scr')
            assert self.typing(page)
            look(True)
            self.wait(lambda: not self.panes.open)
            page.wait_for_timeout(1200)
            assert not self.panes.open, 'nothing is opened again while nobody looks'
            look(False)
            self.wait(lambda: self.panes.open)
            self.shows(page, 'demo harness')
            self.hint(page, 'Watching.')
            assert not self.typing(page), 'typing starts with a new click'
        self.browse(run)

    def test_leaving_the_pane_sends_the_last_keys_or_says_so(self):
        self.fault = lambda data: time.sleep(.4)

        def run(page):
            self.open(page)
            self.shows(page, 'demo harness')
            page.click('.ov-scr')
            page.keyboard.type('y')
            page.keyboard.press('Enter')
            page.click('.ov-seg button:has-text("Transcript")')
            self.wait(lambda: self.got == ['y', '\r'])
            self.wait(lambda: not self.panes.open)
            assert not page.locator('text=may not have arrived').is_visible()
            self.fault = lambda data: time.sleep(3)
            page.click('.ov-seg button:has-text("Pane")')
            self.shows(page, 'demo harness')
            page.click('.ov-scr')
            page.keyboard.type('n')
            page.click('.ov-seg button:has-text("Transcript")')
            page.wait_for_selector('text=The last keys typed to kestrel may not have arrived')
            page.click('.ov-seg button:has-text("Pane")')
            self.shows(page, 'demo harness')
            page.click('.ov-scr')
            page.keyboard.type('n')
            page.evaluate("location.hash = '#module/agents'")         # to the list, where no agent is open
            page.wait_for_selector('.adir-unsent:has-text("The last keys typed to kestrel may not have arrived")')
            self.open(page)
            page.wait_for_selector('.adir-unsent', state='hidden')
        self.browse(run)

    def test_typing_goes_on_across_the_hourly_renewal(self):
        self.addCleanup(setattr, panes, 'STREAM_S', panes.STREAM_S)
        self.fault = lambda data: time.sleep(.3)   # so that a key is on its way when the renewal comes
        opened, attach, text = [], self.panes.attach, 'the quick brown fox jumps over'

        def attached(name, user):
            panes.STREAM_S = 3600 if opened else 1.5
            time.sleep(.3 if opened else 0)
            opened.append(name)
            return attach(name, user)
        self.panes.attach = attached

        def run(page):
            self.open(page)
            self.shows(page, 'demo harness')
            page.click('.ov-scr')
            page.keyboard.type(text, delay=100)
            self.wait(lambda: ''.join(self.got) == text)
            assert len(opened) == 2, opened
            assert self.typing(page) and not page.locator('text=may not have arrived').is_visible()
        self.browse(run)

    def test_keys_stay_in_order_across_a_quick_return(self):
        self.fault = lambda data: time.sleep(1 if data == 'a' else 0)

        def run(page):
            self.open(page)
            self.shows(page, 'demo harness')
            page.click('.ov-scr')
            page.keyboard.type('a')
            page.click('.ov-seg button:has-text("Transcript")')
            page.click('.ov-seg button:has-text("Pane")')
            self.shows(page, 'demo harness')
            page.click('.ov-scr')
            page.keyboard.type('b')
            self.wait(lambda: len(self.got) == 2)
            assert self.got == ['a', 'b'], self.got
        self.browse(run)

    def test_output_and_pastes_cannot_type(self):
        def run(page):
            self.open(page)
            self.shows(page, 'demo harness')
            page.click('.ov-scr')
            page.keyboard.type('Q')
            self.shows(page, 'asked')
            page.wait_for_timeout(200)
            page.click('.ov-scr')
            page.mouse.down()
            page.mouse.move(500, 400)
            page.mouse.up()
            page.wait_for_timeout(200)
            assert self.got == ['Q'], self.got
            page.evaluate("""() => { const d = new DataTransfer();
              d.setData('text/plain', 'one\\ttwo\\nhi \\x1b[201~ rm x\\x9b201~\\r\\x03');
              document.querySelector('.ov-grid textarea').dispatchEvent(new ClipboardEvent('paste', {clipboardData: d, bubbles: true, cancelable: true})); }""")
            self.wait(lambda: len(self.got) > 1)
            page.wait_for_timeout(200)
            assert ''.join(self.got[1:]) == '\x1b[200~one\ttwo\rhi [201~ rm x201~\r\x1b[201~', self.got
        self.browse(run)

    def test_keyboard_only(self):
        def run(page):
            focused = "document.activeElement.classList.contains('ov-scr')"
            self.open(page)
            self.shows(page, 'demo harness')
            page.focus('.ov-scr')
            for _ in range(2):
                page.keyboard.press('Tab')
            page.keyboard.press('Shift+Tab')
            assert not self.typing(page) and self.got == [], 'Tab walks past the pane'
            page.focus('.ov-sendkey > button')
            page.keyboard.press('Enter')
            page.keyboard.press('Tab')
            page.keyboard.press('Enter')
            self.wait(lambda: self.got == ['\x03'])
            page.keyboard.press('Escape')
            assert page.evaluate("document.activeElement.textContent") == 'Send a key'
            page.focus('.ov-scr')
            page.keyboard.press('Enter')
            self.hint(page, 'Shift+Esc')
            page.keyboard.type('k')
            page.keyboard.press('Tab')
            self.wait(lambda: self.got == ['\x03', 'k', '\t'])
            page.keyboard.press('Shift+Escape')
            assert page.evaluate(focused) and not self.typing(page)
        self.browse(run)

    def test_touch(self):
        def run(page):
            self.open(page)
            self.shows(page, 'demo harness')
            self.shot(page, 'phone-pane')
            assert page.locator('.ov-pbox').count() == 1 and not page.locator('.ov-key').first.is_visible()
            page.tap('.ov-scr')
            assert self.typing(page) and page.locator('.ov-key').first.is_visible()
            page.fill('.ov-pbox', 'hi there')
            page.tap('.ov-pline button:has-text("Type")')
            self.typed(page, 'hi there')
            page.tap('.ov-key:has-text("Tab")')
            self.typed(page, '\\t')
            page.fill('.ov-pbox', 'go')
            page.tap('.ov-pline button:has-text("Send")')
            self.typed(page, 'go\\r')
            page.tap('.ov-key[aria-pressed]')
            page.locator('.ov-pbox').press_sequentially('r')
            self.typed(page, '\\x12')
            assert page.input_value('.ov-pbox') == ''
            self.shot(page, 'phone-typing')
            small = page.evaluate("""() => [...document.querySelectorAll('.ov-bar button,.ov-pfoot button,.ov-pfoot input')]
              .filter((e) => e.getClientRects().length && e.getBoundingClientRect().height < 43.5).map((e) => e.textContent)""")
            assert not small, small
            assert page.evaluate(self.LAYOUT) == []
            assert page.evaluate("document.querySelector('.ov-scr').scrollWidth > document.querySelector('.ov-scr').clientWidth")
            page.tap('.ov-bar > .ad-menu-w > button')
            page.tap('.ad-menu button:has-text("Show the whole pane")')
            page.wait_for_function("""() => { const s = document.querySelector('.ov-scr'); return s.scrollWidth <= s.clientWidth + 1; }""")
            page.tap('.ov-idn')
            assert not self.typing(page)
            page.keyboard.press('ArrowUp')
            assert page.locator('.ov-pbox').count() == 0, 'a real key brings the keyboard controls'
        self.browse(run, 390, 844, touch=True)

    def test_touch_text_survives(self):
        def fault(data):
            if data == 'long words' and not failed:
                failed.append(data)
                raise panes.Refused(502, 'lost')
        failed, self.fault = [], fault

        def run(page):
            box, value = page.locator('.ov-pbox'), lambda: page.input_value('.ov-pbox')
            self.open(page)
            self.shows(page, 'demo harness')
            box.tap()
            # A phone keyboard composes: each event carries the whole word, also when a letter was deleted.
            compose = page.context.new_cdp_session(page)

            def word(text):
                compose.send('Input.imeSetComposition', {'text': text, 'selectionStart': len(text), 'selectionEnd': len(text)})
            word('ad')
            page.tap('.ov-key[aria-pressed]')
            word('a')
            page.wait_for_timeout(200)
            assert self.got == [] and value() == 'a', (self.got, value())
            word('ar')
            self.wait(lambda: self.got == ['\x12'])
            assert value() == 'a', value()
            page.fill('.ov-pbox', 'one two')
            box.evaluate('(b) => b.setSelectionRange(3, 3)')
            page.tap('.ov-key[aria-pressed]')
            page.keyboard.type('u')
            self.wait(lambda: self.got == ['\x12', '\x15'])
            assert value() == 'one two', value()
            page.fill('.ov-pbox', 'long words')
            page.tap('.ov-pline button:has-text("Send")')
            page.wait_for_selector('.ov-notice:has-text("may not have arrived")')
            assert value() == 'long words' and self.got == ['\x12', '\x15'], (value(), self.got)
            assert page.is_disabled('.ov-pline button:has-text("Send")')
            self.shot(page, 'phone-unsure')
            page.tap('.ov-scr')
            page.wait_for_selector('.ov-notice', state='hidden')
            page.tap('.ov-pline button:has-text("Send")')
            self.wait(lambda: self.got[2:] == ['long words', '\r'])
            assert value() == '', value()
        self.browse(run, 390, 844, touch=True)

    def test_states_and_who_gets_the_switch(self):
        def run(page):
            page.goto(self.url + 'atlas')
            page.wait_for_selector('.ov-nm')
            page.wait_for_timeout(100)
            assert not page.locator('.ov-seg').is_visible(), 'no pane server has this agent'
            page.goto('about:blank')
            self.can = False
            page.goto(self.url + 'kestrel')
            page.wait_for_selector('.ov-nm')
            page.wait_for_timeout(100)
            assert not page.locator('.ov-seg').is_visible(), 'a read-only viewer gets no pane'
            page.goto('about:blank')
            self.can, self.pane_needs = True, 'dialog'
            page.goto(self.url + 'kestrel')
            page.click('.ov-ask button')
            self.shows(page, 'demo harness')
            page.click('.ov-scr')
            page.keyboard.press('Control+d')   # the program leaves: the page says so and finds the next one by itself
            page.wait_for_selector('.ov-blank h3:has-text("no pane for kestrel")')
            self.shot(page, 'no-pane')
            page.wait_for_function("() => !document.querySelector('.ov-scr').hidden", timeout=10000)
            self.shows(page, 'demo harness')
            page.goto('about:blank')
            self.open(page, 'juniper')         # matched by the directory, unknown to the pane server
            page.click('.ov-blank button:has-text("Open the transcript")')
            assert page.locator('.ov-pane').count() == 0
            self.signed_in = False
            page.click('.ov-seg button:has-text("Pane")')
            page.wait_for_selector('.ov-blank h3:has-text("sign-in ran out")')
        self.browse(run)

    def with_passes(self, *rights):
        """From here on the pane server wants passes, and the broker gives them for these rights."""
        env = patch.dict('os.environ', {'BROKER_PANE_PASS_KEY_ENV': 'PANE_KEY', 'PANE_KEY': 'k' * 40})
        env.start()
        self.addCleanup(env.stop)
        self.panes.config['auth']['pass_key'] = b'k' * 40
        self.rights = ['agents.' + r for r in rights]

    def quick(self, page):
        """Passes that last 3 seconds, and a page that gets a new one every second."""
        source = (VIEWER / 'pane.js').read_text()
        assert 'PASS_MS = 30000' in source
        page.route('**/pane.js?*', lambda route: route.fulfill(
            body=source.replace('PASS_MS = 30000', 'PASS_MS = 1000'), content_type='text/javascript'))

    def test_an_open_terminal_ends_with_the_right(self):
        self.with_passes('pane', 'type', 'message')

        def run(page):
            self.quick(page)
            self.open(page)
            self.shows(page, 'demo harness')
            first = list(self.panes.open)
            page.click('.ov-scr')
            page.keyboard.type('one')
            self.typed(page, 'one')
            page.wait_for_timeout(4500)
            assert list(self.panes.open) == first and self.passes >= 4, 'new passes keep the same terminal open'
            page.keyboard.type('two')          # with a pass that came later than the terminal
            self.typed(page, 'onetwo')
            self.rights = []
            page.wait_for_selector('.ov-blank h3:has-text("You cannot open this pane")', timeout=10000)
            self.wait(lambda: not self.panes.open)
            self.shot(page, 'pass-gone')
        with patch.object(pane_pass, 'PASS_S', 3):
            self.browse(run)

    def test_the_broker_says_why_there_is_no_pass(self):
        self.with_passes('pane', 'message')

        def run(page):
            self.open(page)
            self.shows(page, 'demo harness')
            page.goto('about:blank')
            self.rights = 'no rule'
            self.open(page)
            page.wait_for_selector('.ov-blank:has-text("The broker says: you have no access yet, ask an admin.")')
            assert not page.locator('text=sign-in ran out').count()
            page.click('.ov-blank button:has-text("Open the transcript")')
            page.fill('.ov-cin textarea', 'hello')
            page.click('.ov-cin button[type=submit]')
            page.wait_for_selector('text=you have no access yet, ask an admin')
        self.browse(run)

    def test_a_message_goes_with_a_pass(self):
        self.with_passes('message')

        def run(page):
            page.goto(self.url + 'kestrel')
            page.wait_for_selector('.ov-cin textarea:enabled')
            for text in ('first', 'second'):
                page.fill('.ov-cin textarea', text)
                page.click('.ov-cin button[type=submit]')
                self.wait(lambda: (self.tmp_path / 'sent').exists() and (self.tmp_path / 'sent').read_text().endswith(text + '|'))
            assert (self.tmp_path / 'sent').read_text() == 'first|second|' and self.passes == 2, 'one pass each'
        self.browse(run)

    def test_watching_without_typing(self):
        self.with_passes('pane')
        self.may = ['agents.pane', 'agents.read', 'agents.see']

        def run(page, touch=False):
            self.open(page)
            self.shows(page, 'demo harness')
            page.click('.ov-scr')
            page.keyboard.type('zz')
            self.hint(page, 'You may not type into this pane')
            page.wait_for_timeout(300)
            assert not self.typing(page) and not self.got and not page.locator('.ov-pfoot button, .ov-pfoot input').count()
            self.shot(page, 'watch-only-touch' if touch else 'watch-only')
        self.browse(run, 1440, 900)
        self.browse(lambda page: run(page, True), 390, 844, touch=True)

    def test_messages_to_an_idle_agent_go_through_the_pane_server(self):
        def send(page, text):
            page.fill('.ov-cin textarea', text)
            page.click('.ov-cin button[type=submit]')

        def run(page):
            page.goto(self.url + 'kestrel')
            page.wait_for_selector('.ov-cin textarea:enabled')
            send(page, 'go on')
            page.wait_for_selector('.ov-st.ok:has-text("Sent")')
            assert (self.tmp_path / 'sent').read_text() == 'go on|' and not self.steered
            self.shot(page, 'idle-message')
            self.signed_in = False
            send(page, 'again')
            page.wait_for_selector('text=your sign-in ran out')
            assert page.input_value('.ov-cin textarea') == 'again', 'what was typed stays'
            self.signed_in, self.status = True, 'busy'
            self.hint_line(page, 'your sign-in ran out')
            page.fill('.ov-cin textarea', 'later')         # a new text takes the old error away
            self.hint_line(page, 'Arrives at the next tool call', timeout=15000)
            page.click('.ov-cin button[type=submit]')
            self.wait(lambda: self.steered == ['later'])
            assert (self.tmp_path / 'sent').read_text() == 'go on|'
            page.goto('about:blank')
            self.status, self.pane_open = 'idle', False    # "pane": false: messages work, the switch is gone
            page.goto(self.url + 'kestrel')
            page.wait_for_selector('.ov-cin textarea:enabled')
            assert not page.locator('.ov-seg').is_visible()
            send(page, 'no switch')
            self.wait(lambda: (self.tmp_path / 'sent').read_text() == 'go on|no switch|')
            page.goto('about:blank')
            self.pane_open = True
            page.goto(self.url + 'juniper')    # the directory says yes, the pane server has no recipient
            page.wait_for_selector('.ov-cin textarea:enabled')
            send(page, 'hello')
            page.wait_for_selector('text=messages are not set up for this agent')
        self.browse(run)

    def test_a_missed_status_poll_keeps_the_page(self):
        def run(page):
            answers = []
            page.route('**/viewer-status', lambda route: route.continue_() if not answers else
                       route.abort() if answers[0] is None else route.fulfill(status=answers[0], body='{}'))
            page.goto(self.url + 'kestrel')
            page.wait_for_selector('.ov-cin textarea:enabled')
            page.fill('.ov-cin textarea', 'half a thought')
            for answer in (None, 502):
                answers[:] = [answer]
                page.evaluate('async () => { while (viewerBusy) await new Promise((r) => setTimeout(r, 20)); await pollViewers(); }')
                assert page.locator('.ov-cin textarea').count() == 1, answer
                assert page.input_value('.ov-cin textarea') == 'half a thought', answer
            answers[:] = [404]     # refused is an answer: the view goes
            page.wait_for_selector('h2:has-text("Agent viewer is down")')
            assert page.locator('.ov-cin').count() == 0
        self.browse(run)

    def test_a_permission_that_arrives_during_the_load_builds_the_page_once(self):
        asked, answered = threading.Event(), threading.Event()

        def before(path):
            if path == BASE + 'ui.js':
                asked.set()
                assert answered.wait(10)
                time.sleep(.5)      # the page has read the permission before the code arrives
            elif path == '/actions':
                asked.wait(10)
            elif path == '/actions/settings':
                answered.set()      # asked for only once the permission is known
        self.before = before

        def run(page):
            page.goto(self.url + 'kestrel')
            page.wait_for_selector('.ov-cin textarea:enabled')
            page.fill('.ov-cin textarea', 'half a thought')
            page.evaluate('async () => { while (viewerBusy) await new Promise((r) => setTimeout(r, 20)); await pollViewers(); }')
            assert page.input_value('.ov-cin textarea') == 'half a thought'
        self.browse(run)

    # The page never scrolls, nothing in the view's rows leaves its row or overlaps, touch targets are 44px.
    LAYOUT = """() => {
      const bad = [], vis = (e) => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
      const doc = document.documentElement;
      if (doc.scrollWidth > innerWidth || doc.scrollHeight > innerHeight + 1) bad.push('page scrolls ' + doc.scrollWidth + 'x' + doc.scrollHeight);
      for (const q of ['.ov-bar', '.ov-prow', '.ov-pfoot', '.ov-ask', '.adir-detail']) for (const row of document.querySelectorAll(q)) {
        if (!vis(row)) continue;
        const R = row.getBoundingClientRect(), kids = [...row.children].filter((e) => vis(e) && !['absolute', 'fixed'].includes(getComputedStyle(e).position));
        if (R.right > innerWidth + 1 || R.bottom > innerHeight + 1) bad.push(q + ' off screen');
        kids.forEach((a, i) => {
          const A = a.getBoundingClientRect();
          if (A.right > R.right + 1 || A.left < R.left - 1) bad.push(q + ' child out: ' + a.className);
          for (const b of kids.slice(i + 1)) { const B = b.getBoundingClientRect();
            if (Math.min(A.right, B.right) - Math.max(A.left, B.left) > 1 && Math.min(A.bottom, B.bottom) - Math.max(A.top, B.top) > 1)
              bad.push(q + ' overlap ' + a.className + ' / ' + b.className); }
        });
      }
      for (const e of document.querySelectorAll('.ov-nm,.ov-cb,.ov-key,.ov-seg button')) if (vis(e) && e.scrollWidth > e.clientWidth + 1) bad.push('clipped ' + e.textContent);
      if (matchMedia('(pointer:coarse)').matches) for (const e of document.querySelectorAll('.ov-bar button,.ov-pfoot button,.ov-pfoot input,.ov-ask button'))
        if (vis(e) && e.getBoundingClientRect().height < 43.5) bad.push('small target ' + e.textContent);
      const pane = document.querySelector('.ov-scr');
      if (pane && pane.clientHeight < 120) bad.push('pane only ' + pane.clientHeight + 'px high');
      return bad; }"""

    def test_fits_every_size(self):
        self.pane_needs = 'dialog'
        sizes = [('phone-small', 320, 568, 1), ('phone', 390, 844, 1), ('phone-side', 844, 390, 1), ('tablet', 768, 1024, 1),
                 ('tablet-side', 1024, 768, 1), ('narrow', 480, 900, 0), ('w8', 800, 900, 0), ('w9', 900, 900, 0),
                 ('w10', 1000, 700, 0), ('laptop', 1280, 720, 0), ('desktop', 1440, 900, 0), ('wide', 2560, 1440, 0), ('short', 1280, 480, 0)]
        found = {}

        def check(browser, name, width, height, touch):
            def run(page):
                page.goto(self.url + 'kestrel')
                page.wait_for_selector('.ov-ask', state='visible')
                self.shot(page, name + '-ask')
                bad = page.evaluate(self.LAYOUT)
                page.click('.ov-ask button')
                self.shows(page, 'demo harness')
                page.click('.ov-scr')
                self.shot(page, name + '-typing')
                found[name] = bad + page.evaluate(self.LAYOUT)
            self.browse(run, width, height, touch=bool(touch), browser=browser)

        def share(some):   # Playwright objects stay in the thread that made them
            with self.playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                for size in some:
                    check(browser, *size)
        with ThreadPoolExecutor(3) as pool:
            list(pool.map(share, [sizes[i::3] for i in range(3)]))
        assert len(found) == len(sizes) and not any(found.values()), {k: v for k, v in found.items() if v}

    def test_themes_keep_text_readable(self):
        for scheme, light in (('light', True), ('dark', False)):
            def run(page):
                self.open(page)
                self.shows(page, 'pale')
                self.shot(page, 'theme-' + scheme)
                ink, well = page.evaluate("""() => { const sum = (c) => c.match(/\\d+/g).slice(0, 3).reduce((a, b) => a + +b, 0);
                  const pale = [...document.querySelectorAll('.xterm-rows span')].find((s) => s.textContent.includes('pale'));
                  return [sum(getComputedStyle(pale).color), sum(getComputedStyle(document.querySelector('.ov-pane')).backgroundColor)]; }""")
                assert (well > 600) == light and abs(well - ink) > 250, (scheme, ink, well)
            self.browse(run, scheme=scheme)

    def wait(self, check):
        for _ in range(100):
            if check():
                return
            threading.Event().wait(.05)
        raise AssertionError('timed out')


if __name__ == '__main__':
    unittest.main()

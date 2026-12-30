"""The message box: skills and files it completes, pictures it sends (directory, client, tail)."""
import base64
import json
import os
import re
import struct
import subprocess
import sys
import zlib
from pathlib import Path
from unittest.mock import patch

from viewer import auth, pictures, steer
from viewer.clients import lists
from viewer.clients.agentdir import Client
from viewer.clients.tail import Follower
from viewer.directory import LISTS_BYTES, LISTS_S, Directory, Refused
from viewer_support import KEY, BrowserTest, ViewerTest, shot

PNG = b'\x89PNG\r\n\x1a\n' + b'0' * 40


def b64(data):
    return base64.b64encode(data).decode()


def listing(names, content, first=True):
    return json.dumps(dict(type='attachment', attachment=dict(type='skill_listing', names=names, content=content, isInitial=first)),
                      separators=(',', ':'))


class Box(ViewerTest):
    def agent(self, interrupt=True, environ=None):
        self.now = 100
        with patch.dict(os.environ, environ or {}):
            self.wakes = []
            directory = Directory(KEY, self.tmp_path / 'server', clock=lambda: self.now,
                                  wake_sender=lambda *a: self.wakes.append(a) or True)
        client = Client(self.tmp_path / 'demo.json', transport=directory.request, clock=lambda: self.now * 10 ** 9)
        client.call('enroll', dict(name='demo', token=auth.mint(KEY, 'demo', clock=lambda: 100)))
        client.state['steer_dir'] = str(self.tmp_path / 'steer')
        if interrupt:
            client.state['interrupt_command'] = ['turn']
        client.call('register', dict(name='demo', kind='claude-code', caps=['tail'], ttl=30))
        client.call('beat', {'status': 'busy'})
        return directory, client

    def refuses(self, status, call, *args, **kwargs):
        with self.assertRaises((Refused, ValueError)) as caught:
            call(*args, **kwargs)
        assert getattr(caught.exception, 'status', 400) == status, caught.exception
        return str(caught.exception)

    def stored(self):
        folder = self.tmp_path / 'server' / 'pictures'
        return sorted(p.name for p in folder.iterdir()) if folder.exists() else []

    def hook(self, client):
        done = subprocess.run([sys.executable, '-I', steer.__file__, client.state['steer_dir']],
                              input=json.dumps({'hook_event_name': 'PostToolUse'}), capture_output=True, text=True, timeout=10)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)['hookSpecificOutput']['additionalContext']

    # ---- lists

    def test_lists_are_read_only_when_somebody_asks_and_kept_for_a_while(self):
        directory, client = self.agent()
        assert directory.snapshot()[0]['can_list']
        assert 'want_lists' not in client.call('beat')
        assert directory.lists('demo') == dict(ok=True, ready=False, commands=[], files=[])
        # A hook's beat is told too and does nothing with it: the tail's beat still gets the question.
        assert client.call('beat')['want_lists'] and client.call('beat')['want_lists']
        client.call('lists', dict(commands=[dict(name='deploy', note='Ship it')], files=['a.py']))
        assert 'want_lists' not in client.call('beat')
        assert directory.lists('demo') == dict(ok=True, ready=True, commands=[dict(name='deploy', note='Ship it')], files=['a.py'])
        assert not {'lists', 'box', 'want_lists'} & set(directory.snapshot()[0])
        client.call('register', client.state['registration'])   # a reporter that restarts
        assert directory.lists('demo')['ready']
        self.now += LISTS_S
        assert directory.lists('demo') == dict(ok=True, ready=False, commands=[dict(name='deploy', note='Ship it')], files=['a.py'])
        assert client.call('beat')['want_lists']

    def test_an_agent_from_before_offers_nothing(self):
        directory, client = self.agent()
        directory.entries['demo'].pop('box')
        public = directory.snapshot()[0]
        assert not public['can_list'] and not public['can_attach']
        self.refuses(403, directory.lists, 'demo')
        self.refuses(403, directory.add_picture, 'demo', b64(PNG))
        self.refuses(404, directory.lists, 'nobody')
        for bad in ({}, dict(commands=[1], files=[]), dict(commands=[dict(name='x')], files=[]), dict(commands=[], files=[1])):
            self.refuses(400, client.call, 'lists', bad)

    def test_session_reads_skills_and_folder_from_the_transcript(self):
        path, folder = self.tmp_path / 's.jsonl', self.tmp_path / 'work'
        folder.mkdir()
        (folder / 'notes.md').write_text('x')
        lines = [listing(['box', 'box:setup', 'ship', 'bare'],
                         '- box: The box\n- box:setup: Set it up: all of it\n- ship (send): ' + 'long ' * 60 + '\n- bare\nTrailer: text'),
                 json.dumps(dict(type='user', cwd=str(folder), message=dict(content='"skill_listing" is only a word here')),
                            separators=(',', ':'))]
        path.write_text('\n'.join(lines) + '\n')
        follower = Follower(str(path), 'claude-code')
        follower.poll()
        report = follower.session.report()
        notes = {c['name']: c['note'] for c in report['commands']}
        assert list(notes) == ['bare', 'box', 'box:setup', 'ship']
        assert notes['box'] == 'The box' and notes['box:setup'] == 'Set it up: all of it' and notes['bare'] == ''
        assert len(notes['ship']) <= lists.NOTE_CHARS and notes['ship'].endswith('…')
        assert report['files'] == ['notes.md']
        with path.open('a') as out:
            out.write(listing(['later'], '- later: Added', first=False) + '\n')
        follower.poll()
        assert 'later' in follower.session.commands and 'box' in follower.session.commands
        with patch('viewer.clients.tail.BACKFILL_BYTES', 50):   # a long session: its start is past what is read
            again = Follower(str(path), 'claude-code')
            again.poll()
        assert 'box' in again.session.commands
        path.with_name('new').write_text(lines[1] + '\n')
        os.replace(path.with_name('new'), path)
        follower.poll()
        assert follower.session.commands == {}
        follower.close(), again.close()

    def test_files_are_what_git_knows_or_a_short_walk_within_the_limit(self):
        repo = self.tmp_path / 'repo'
        (repo / 'src').mkdir(parents=True)
        for name in ('src/a.py', 'new file.txt', 'secret.log', '.gitignore'):
            (repo / name).write_text('*.log\n')
        env = dict(os.environ, GIT_CONFIG_GLOBAL='/dev/null')
        subprocess.run(['git', 'init', '-q', str(repo)], check=True, env=env)
        assert lists.files(str(repo)) == ['.gitignore', 'new file.txt', 'src/a.py']
        plain = self.tmp_path / 'plain'
        (plain / 'node_modules').mkdir(parents=True)
        (plain / 'node_modules' / 'x.js').write_text('')
        (plain / '.hidden').write_text('')
        (plain / 'b.md').write_text('')
        with patch.dict(os.environ, GIT_CEILING_DIRECTORIES=str(self.tmp_path)):
            assert lists.files(str(plain)) == ['b.md']
        assert lists.files(None) == lists.files('/does/not/exist') == []
        with patch('viewer.clients.lists.subprocess.run', side_effect=OSError), \
                patch('viewer.clients.lists.walk', return_value=['d/%d/%s' % (n, 'x' * 200) for n in range(5000)]):
            report = lists.files(str(plain))
        assert 0 < len(report) < 3000 and len(json.dumps(report)) < LISTS_BYTES

    # ---- pictures

    def test_a_picture_reaches_the_agent_as_a_file_and_leaves_the_server(self):
        directory, client = self.agent()
        assert directory.snapshot()[0]['can_attach']
        one, two = (directory.add_picture('demo', b64(PNG + n))['id'] for n in (b'1', b'2'))
        assert len(self.stored()) == 2
        directory.queue_message('demo', 'look here ' + 'x' * 3900, 'operator', picture_ids=[one, two])
        client.call('beat')
        text = self.hook(client)
        paths = [Path(line) for line in text.splitlines() if line.startswith(str(self.tmp_path))]
        assert [p.read_bytes() for p in paths] == [PNG + b'1', PNG + b'2'] and 'look here' in text
        assert all(p.stat().st_mode & 0o777 == 0o600 for p in paths)
        client.call('beat')
        assert directory.snapshot()[0]['steer_messages'][-1]['state'] == 'delivered' and self.stored() == []

    def test_an_idle_agent_is_started_not_woken_and_text_may_be_empty(self):
        for environ in ({}, {'AGENTDIR_WAKE_CHANNELS': json.dumps({'demo': 'bot@example.com'})}):
            with self.subTest(environ):
                directory, client = self.agent(environ=environ)
                client.call('beat', {'status': 'idle'})
                picture = directory.add_picture('demo', b64(PNG))['id']
                sent = directory.queue_message('demo', '', 'operator', or_pane=True, picture_ids=[picture])
                assert sent['state'] == 'pending' and not self.wakes
                reply = client.call('beat')
                assert reply['steer_resume'] and not self.wakes
                reply = client.call('beat')   # in the hook's inbox now: nothing asks it back for a wake
                assert reply['steer_resume'] and 'steer_withdraw' not in reply and not self.wakes
                assert '/pictures/' in self.hook(client)
                for path in self.tmp_path.glob('demo.json*'):
                    path.unlink()

    def test_what_a_picture_may_be_and_whose_it_is(self):
        directory, client = self.agent()
        assert 'not a PNG' in self.refuses(400, directory.add_picture, 'demo', b64(b'<svg onload=x>'))
        for bad in (None, 5, 'no base64!'):
            self.refuses(400, directory.add_picture, 'demo', bad)
        assert 'over' in self.refuses(400, directory.add_picture, 'demo', b64(PNG + b'0' * pictures.PICTURE_BYTES))
        ids = [directory.add_picture('demo', b64(PNG))['id'] for _ in range(5)]
        for bad in (ids, ['../../etc'], [ids[0]] * 2, 'x', [1]):
            self.refuses(400, directory.queue_message, 'demo', 'x', 'operator', picture_ids=bad)
        self.refuses(400, directory.queue_message, 'demo', ' ', 'operator')
        self.refuses(404, client.call, 'picture', dict(id=ids[0]))   # no message carries it
        directory.queue_message('demo', 'x', 'operator', picture_ids=ids[:1])
        self.refuses(400, directory.queue_message, 'demo', 'x', 'operator', picture_ids=ids[:1])   # once only
        self.now += pictures.UPLOAD_S
        client.call('beat')
        directory.queue_message('demo', 'y', 'operator')
        assert self.stored() == [ids[0] + '.png']   # uploads nobody sent are gone
        again = Directory(KEY, self.tmp_path / 'server', clock=lambda: self.now)
        assert self.stored() == [ids[0] + '.png'] and again.steering

    def test_without_an_interrupt_command_there_are_no_pictures(self):
        directory, _ = self.agent(interrupt=False)
        public = directory.snapshot()[0]
        assert public['can_list'] and not public['can_attach']
        self.refuses(403, directory.add_picture, 'demo', b64(PNG))

    def test_a_lost_answer_brings_the_message_again_and_a_missing_picture_does_not_stop_it(self):
        directory, client = self.agent()
        picture = directory.add_picture('demo', b64(PNG))['id']
        directory.queue_message('demo', 'look', 'operator', picture_ids=[picture])

        def broken(path, body, headers):
            if path == '/v1/picture':
                raise OSError('connection lost')
            return directory.request(path, body, headers)
        client.transport = broken
        with self.assertRaises(OSError):
            client.call('beat')
        client.transport = directory.request
        (self.tmp_path / 'server' / 'pictures' / (picture + '.png')).unlink()

        def wire(path, body, headers):   # as over HTTP: a refusal is an APIError with the status
            from viewer.clients.errors import APIError
            try:
                return directory.request(path, body, headers)
            except Refused as exc:
                raise APIError(exc.status, str(exc)) from None
        client.transport = wire
        client.call('beat')
        text = self.hook(client)
        assert 'no longer there' in text and 'look' in text


def png(width, height, noise=False):
    row = (lambda: bytes(100 + b % 32 for b in os.urandom(width * 3))) if noise else (lambda: b'\x28\x57\xc9' * width)

    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)) +
            chunk(b'IDAT', zlib.compress(b''.join(b'\0' + row() for _ in range(height)), 1)) + chunk(b'IEND', b''))


class Page(BrowserTest):
    """The message box in a browser, on made-up answers."""
    def open(self, width=1440, height=900, **agent):
        import dash
        css = re.search(r'<style>(.*?)</style>', dash.PAGE, re.S).group(1)
        script = (Path(__file__).parent.parent / 'viewer' / 'ui.js').read_text()
        self.agent = dict({'name': 'kestrel', 'kind': 'claude-code', 'status': 'busy', 'age': 4, 'can_tail': True, 'can_steer_pull': True,
                           'can_interrupt': True, 'can_list': True, 'can_attach': True, 'steer_messages': []}, **agent)
        self.posts, self.answers = [], {}
        self.lists = [dict(ok=True, ready=True, files=['docs/search.md', 'src/search/index.py', 'src/warm.py'], commands=[
            dict(name='deploy-notes', note='Write the notes for a release'), dict(name='ship', note='Ship it'), dict(name='box:ship', note='')])]
        self.asked = 0

        def answer(route):
            path = route.request.url.split('?')[0].split('.test')[1]
            if route.request.method == 'POST':
                what = path.split('/')[-1]
                self.posts.append((what, json.loads(route.request.post_data)))
                waiting = self.answers.get(what)
                status, body = waiting.pop(0) if waiting else (200, {'ok': True, 'id': '%s%d' % (what, len(self.posts)), 'state': 'pending'})
                return route.fulfill(status=status, body=json.dumps(body), content_type='application/json')
            if path.endswith('/lists'):
                self.asked += 1
                return route.fulfill(body=json.dumps(self.lists.pop(0) if len(self.lists) > 1 else self.lists[0]), content_type='application/json')
            body, kind = ((script, 'text/javascript') if path == '/ui.js' else
                          (json.dumps({'quick_replies': [], 'agents': [self.agent]}), 'application/json') if path.endswith('/api/agents') else
                          ('<!doctype html><meta name="viewport" content="width=device-width"><style>' + css + '</style><main></main>', 'text/html'))
            route.fulfill(body=body, content_type=kind)
        page = self.browser.new_page(viewport={'width': width, 'height': height}, has_touch=width < 720)
        self.addCleanup(page.close)
        page.set_default_timeout(8000)
        page.add_init_script('window.EventSource = class { addEventListener() {} close() {} };')
        page.route('**/*', answer)
        page.goto('http://view.example.test/#kestrel')
        self.mount(page)
        return page

    def mount(self, page):
        page.evaluate("""async () => { (await import('/ui.js')).mount(document.querySelector('main'), {canAct: true}); }""")
        page.wait_for_selector('.ov-msg')

    def attach(self, page, *files):
        page.set_input_files('.ov-cin input[type=file]', [dict(name=n, mimeType=t, buffer=b) for n, t, b in files])

    def sent(self, page):
        page.wait_for_function("document.querySelector('.ov-msg').value === '' && !document.querySelector('.ov-up')")

    def test_slash_and_at_complete_from_the_keyboard(self):
        page = self.open()
        self.lists.insert(0, dict(ok=True, ready=False, commands=[], files=[]))
        box, listed, on = page.locator('.ov-msg'), page.locator('.ov-sug button'), page.locator('.ov-sug [aria-selected=true]')
        assert self.asked == 0, 'nobody types yet'
        box.press_sequentially('/')
        page.get_by_text('Getting its skills…').wait_for()
        listed.first.wait_for()
        assert listed.locator('b').all_inner_texts() == ['/deploy-notes', '/ship', '/box:ship'] and self.asked == 2, self.posts
        assert box.get_attribute('aria-activedescendant') == on.get_attribute('id')
        box.press('ArrowUp')
        assert on.inner_text() == '/box:ship'
        box.press('ArrowDown')
        box.press('ArrowDown')
        assert on.inner_text().split() == ['/ship', 'Ship', 'it']
        shot(page, 'box-slash.png')
        box.press('Enter')
        assert box.input_value() == '/ship ' and self.posts == [] and page.locator('.ov-sug').is_hidden()
        box.press_sequentially('see @wa')
        assert listed.all_inner_texts() == ['@src/warm.py']
        box.press('Tab')
        assert box.input_value() == '/ship see @src/warm.py ' and box.evaluate('(e) => e === document.activeElement')
        # In the middle of the text only the word at the cursor changes, and a slash there is just a slash.
        box.fill('read  and stop')
        box.evaluate('(e) => e.setSelectionRange(5, 5)')
        box.press_sequentially('@index')
        listed.first.click()
        assert box.input_value() == 'read @src/search/index.py  and stop'
        box.fill('')
        box.press_sequentially('yes /')
        assert page.locator('.ov-sug').is_hidden()
        # Escape closes the list, not the agent; without a match Enter sends as always.
        box.fill('')
        box.press_sequentially('@')
        listed.first.wait_for()
        box.press('Escape')
        assert page.locator('.ov-sug').is_hidden() and box.input_value() == '@' and page.url.endswith('#kestrel')
        box.press_sequentially('nothing')
        box.press('Enter')
        self.sent(page)
        assert self.posts == [('steer', {'text': '@nothing'})] and self.asked == 2

    def wait_in_line(self, page):
        """Send one message to the busy agent and see Interrupt on it."""
        page.fill('.ov-msg', 'read this')
        page.press('.ov-msg', 'Enter')
        page.locator('.ov-now').wait_for()
        self.agent = dict(self.agent, steer_messages=[{'id': 'steer%d' % len(self.posts), 'state': 'queued'}])

    def test_buttons_follow_what_the_broker_says_this_reader_may_do(self):
        every = ['agents.' + what for what in ('see', 'read', 'message', 'stop', 'compact')]
        extra = dict(can_stop=True, can_detail=True, can_command=['compact'], status='busy')
        page = self.open(may=every, **extra)
        box, stop = page.locator('.ov-msg'), page.get_by_role('button', name='Stop', exact=True)
        stop.first.wait_for()
        self.wait_in_line(page)
        box.fill('half a thought')
        # No agents.stop: the message still waits, but nothing here ends the turn for it.
        self.agent = dict(self.agent, may=['agents.see', 'agents.read', 'agents.message'], can_stop=False, can_command=[])
        page.locator('.ov-now').wait_for(state='detached')
        page.get_by_text('Waiting for the next tool call').wait_for()
        assert box.is_enabled() and box.input_value() == 'half a thought' and not stop.count()
        assert not page.get_by_role('button', name='Interrupt').count()
        self.agent = dict(self.agent, may=['agents.see', 'agents.read'], can_list=False, can_attach=False)
        page.wait_for_function("document.querySelector('.ov-msg').disabled")
        page.get_by_text('Read-only: you may not send messages to kestrel.').first.wait_for()
        assert not page.get_by_text('broker actions permission').count()
        self.agent = dict(self.agent, may=['agents.see'], can_tail=False, can_detail=False)
        page.get_by_text('but not read it').wait_for()
        # Without all agents' rights the host says canAct false; what counts is the agent's own `may`.
        page = self.open(may=every, **extra)
        page.evaluate("""async () => { (await import('/ui.js')).mount(document.querySelector('main'), {canAct: false}); }""")
        page.wait_for_function("document.querySelector('.ov-msg') && !document.querySelector('.ov-msg').disabled")

    def test_the_quick_view_follows_them_too(self):
        every = ['agents.see', 'agents.read', 'agents.message', 'agents.stop']
        views = (dict(can_stop=True), dict(kind='hermes', can_tail=False, can_steer_pull=False, can_interrupt=False, can_view=True, can_steer=True))
        for kind in views:
            page = self.open(may=every, **kind)
            page.route('**/cfg', lambda route: route.fulfill(body='{"session": "main", "main": "main"}', content_type='application/json'))
            page.evaluate("""async () => { sessionStorage.clear();
              window.EventSource = class { constructor() { window.stream = this; } addEventListener() {} close() {} };
              window.work = () => stream.onmessage({data: '{"live": {"run_id": "r1", "status": "running", "tool": "terminal"}, "rows": []}'});
              (await import('/ui.js')).quickView(document.querySelector('main'), 'kestrel', {canAct: true}); }""")
            page.wait_for_selector('.aqv .ov-msg:enabled')
            box, hermes = page.locator('.ov-msg'), kind.get('kind') == 'hermes'
            interrupt = page.get_by_role('button', name='Interrupt')
            if hermes:      # its messages queue in the page
                page.wait_for_function('!!(window.stream && stream.onmessage)')
                page.evaluate('work()')
                box.fill('read this')
                box.press('Enter')
                page.locator('.ov-queue').get_by_role('button', name='Interrupt').wait_for()
            else:
                self.wait_in_line(page)
            box.fill('half a thought')
            page.evaluate("document.querySelector('.aqv .ov').dataset.first = '1'")
            page.wait_for_timeout(5500)     # a poll with the same rights draws nothing anew
            assert page.locator('.aqv .ov[data-first]').count() == 1
            page.evaluate('window.stream = null')
            self.agent = dict(self.agent, may=every[:3], can_stop=False)
            page.wait_for_selector('.aqv .ov:not([data-first]) .ov-msg:enabled')
            assert page.locator('.aqv .ov').count() == 1 and box.input_value() == 'half a thought'
            if hermes:      # the queued row is back from the store, and the agent still works
                page.wait_for_function('!!(window.stream && stream.onmessage)')
                page.evaluate('work()')
                page.locator('.ov-queue').get_by_text('read this').wait_for()
                assert page.locator('.ov-send').inner_text() == 'Send'      # nothing new queues for an Interrupt either
            else:
                page.get_by_text('Waiting for the next tool call').wait_for()
            assert not interrupt.count() and not page.locator('.ov-lstop:visible').count()
            self.agent = dict(self.agent, may=every[:2])
            page.get_by_text('Read-only: you may not send messages to kestrel.').first.wait_for()
            assert box.is_disabled()

    def test_an_agent_that_offers_neither(self):
        page = self.open(can_list=False, can_attach=False)
        page.locator('.ov-msg').press_sequentially('/ship')
        assert self.asked == 0 and page.locator('.ov-sug').is_hidden() and page.locator('.ov-attach').is_disabled()

    def test_pictures_attach_paste_and_go_with_the_message(self):
        for width, height in ((1440, 900), (390, 844)):
            with self.subTest(width):
                page = self.open(width, height)
                chips, note = page.locator('.ov-upn'), page.locator('.ov-cnotes')
                self.attach(page, ('one.png', 'image/png', png(40, 30)), ('notes.txt', 'text/plain', b'x'))
                assert chips.all_inner_texts() == ['one.png'] and note.inner_text() == 'Only pictures can be attached.'
                paste = """(what) => { const d = new DataTransfer();
                  d.items.add(new File([Uint8Array.from(atob(what.png), (c) => c.charCodeAt(0))], 'pasted.png', {type: 'image/png'}));
                  if (what.text) d.setData('text/plain', what.text);
                  document.querySelector('.ov-msg').dispatchEvent(new ClipboardEvent('paste', {clipboardData: d, bubbles: true, cancelable: true})); }"""
                page.evaluate(paste, {'png': b64(png(30, 40))})
                page.evaluate(paste, {'png': b64(png(30, 40)), 'text': 'a table from a spreadsheet'})
                assert chips.all_inner_texts() == ['one.png', 'pasted.png'] and note.inner_text() != 'Only pictures can be attached.'
                self.attach(page, *[('more%d.png' % n, 'image/png', png(8, 8)) for n in range(3)])
                assert chips.count() == 4 and note.inner_text() == 'At most 4 pictures go with one message.'
                for name in ('one.png', 'more0.png', 'more1.png'):
                    page.get_by_role('button', name='Remove ' + name).click()
                assert chips.all_inner_texts() == ['pasted.png']
                # Refused: text and pictures stay where they are.
                self.answers['picture'] = [(400, {'ok': False, 'error': 'too many pictures are waiting, try again later'})]
                page.fill('.ov-msg', 'Look at this')
                page.click('.ov-send')
                page.get_by_text('too many pictures are waiting').wait_for()
                assert chips.count() == 1 and page.input_value('.ov-msg') == 'Look at this'
                self.posts.clear()
                shot(page, 'box-pictures-%d.png' % width)
                page.click('.ov-send')
                self.sent(page)
                assert self.posts == [('picture', {'data': b64(png(30, 40))}), ('steer', {'text': 'Look at this', 'pictures': ['picture1']})]
                picture = page.locator('.ov-in .ov-pic img')
                assert picture.get_attribute('alt') == 'pasted.png' and picture.evaluate('(i) => i.decode().then(() => i.naturalWidth)') == 30
                assert not page.evaluate('document.documentElement.scrollWidth > innerWidth')
                # After a reload the page has the name only.
                self.agent['steer_messages'] = [{'id': 'steer2', 'state': 'not_delivered', 'reason': 'expired'}]
                page.reload()
                self.mount(page)
                page.locator('.ov-in').get_by_text('pasted.png').wait_for()
                assert picture.count() == 0 and page.get_by_role('button', name='Retry').count() == 0

    def test_a_picture_alone_to_an_idle_agent_skips_the_pane_and_can_go_again(self):
        page = self.open(status='idle', pane_url='/pane/box', pane_messages=True)
        self.answers['steer'] = [(200, {'ok': True, 'id': 'm1', 'state': 'not_delivered', 'reason': 'expired'})]
        self.attach(page, ('one.png', 'image/png', png(40, 30)))
        page.click('.ov-send')
        page.get_by_role('button', name='Retry').click()
        page.get_by_role('button', name='Retry').wait_for(state='detached')
        assert [what for what, _ in self.posts] == ['picture', 'steer'] * 2, self.posts
        assert self.posts[1][1] == {'text': '', 'pictures': ['picture1']} and self.posts[3][1] == {'text': '', 'pictures': ['picture3']}
        assert page.locator('.ov-in').count() == 1 and page.locator('.ov-pic img').count() == 1
        self.posts.clear()
        page.fill('.ov-msg', 'text only')
        page.click('.ov-send')
        self.sent(page)
        assert self.posts == [('message', {'text': 'text only'})]

    def test_a_big_picture_is_drawn_smaller_and_a_broken_one_says_so(self):
        page = self.open()
        big = png(2400, 1200, noise=True)
        assert len(big) > pictures.PICTURE_BYTES
        self.attach(page, ('big.png', 'image/png', big))
        page.click('.ov-send')
        self.sent(page)
        data = self.posts[0][1]['data']
        raw = base64.b64decode(data)
        assert pictures.kind(raw) == 'jpg' and len(raw) <= pictures.PICTURE_BYTES
        width, height = page.evaluate("""async (d) => { const i = new Image(); i.src = 'data:image/jpeg;base64,' + d; await i.decode();
          return [i.naturalWidth, i.naturalHeight]; }""", data)
        assert width == 2 * height and 900 <= width <= 2000, (width, height)
        self.posts.clear()
        self.attach(page, ('broken.heic', 'image/heic', b'not a picture'))
        page.click('.ov-send')
        page.get_by_text('broken.heic cannot be opened as a picture').wait_for()
        assert self.posts == [] and page.locator('.ov-up').count() == 1

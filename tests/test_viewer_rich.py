"""Messages on the Agents page: formatted text, and pictures brought from the agent's own box."""
import json
import re
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

import test_viewer_box as box
from viewer import directory as directory_module
from viewer import transcripts
from viewer.clients import show
from viewer.directory import SHOW_AGAIN_S, SHOWN_S
from viewer.server import UIAuth, handler
from viewer_support import BrowserTest, ViewerTest, shot

PNG, png = box.PNG, box.png


def heard(tag, body='Look', **record):
    return json.dumps(dict({'type': 'user', 'message': {'content': '<channel source="zulip-channel" %s>\n%s\n</channel>' % (tag, body)}}, **record))


class Pictures(ViewerTest):
    agent, refuses = box.Box.agent, box.Box.refuses

    def bring(self, client, *lines):
        """One round of what the tail does."""
        reply = client.call('beat')
        show.send(client, reply.get('want_pictures', []), lines)
        return reply.get('want_pictures', [])

    def test_a_picture_of_the_transcript_comes_in_parts_and_is_kept_for_a_while(self):
        directory, client = self.agent()
        assert not directory.snapshot()[0]['can_attach'] is None and directory.snapshot()[0]['can_show']
        big = self.tmp_path / 'big.png'
        big.write_bytes(PNG + b'1' * 400000)
        line = heard('msg_id="1" image_path="%s,/gone/two.png"' % big)
        assert 'want_pictures' not in client.call('beat')
        assert directory.show('demo', str(big)) is None and directory.show('demo', '/gone/two.png') is None
        sent, wire = [], client.transport
        client.transport = lambda path, body, headers: sent.append((path, len(body))) or wire(path, body, headers)
        assert self.bring(client, line) == [str(big), '/gone/two.png']
        parts = [size for path, size in sent if path == '/v1/show']
        assert len(parts) == 4 and max(parts) < directory_module.LISTS_BYTES
        assert directory.show('demo', str(big)) == ('png', big.read_bytes())
        assert self.refuses(404, directory.show, 'demo', '/gone/two.png') == 'the file is gone'
        assert self.bring(client, line) == [] and 'shown' not in directory.snapshot()[0]
        client.call('register', client.state['registration'])   # a reporter that restarts
        assert directory.show('demo', str(big))
        for _ in range(SHOW_AGAIN_S // 10):
            self.now += 10
            client.call('beat')
        assert directory.show('demo', '/gone/two.png') is None, 'asked for once more'
        for _ in range(SHOWN_S // 10):
            self.now += 10
            client.call('beat')
        assert directory.show('demo', str(big)) is None
        for _ in range(SHOWN_S // 10):   # never brought, and no page asks any more
            self.now += 10
            wanted = client.call('beat').get('want_pictures')
        assert wanted is None

    def test_pictures_do_not_hold_up_the_next_beat(self):
        client = Mock(state={'steer_dir': self.tmp_path})
        with patch.object(show.time, 'monotonic', side_effect=[0, .5, 1.5]):
            show.send(client, ['/a.png', '/b.png', '/c.png'], [])
        assert [c.args[1]['ref'] for c in client.call.call_args_list] == ['/a.png', '/b.png']
        with patch.object(show.time, 'monotonic', side_effect=[0]):
            show.send(client, ['/c.png'], [])   # one always goes
        assert client.call.call_args.args[1]['ref'] == '/c.png'

    def test_only_what_the_transcript_names_as_attached_leaves_the_box(self):
        directory, client = self.agent()
        good, private, text = (self.tmp_path / n for n in ('a&b.png', 'private.png', 'notes.png'))
        good.write_bytes(PNG), private.write_bytes(PNG), text.write_text('no picture')
        link = self.tmp_path / 'link.png'
        link.symlink_to(private)
        row = {'msg_id': '2', 'image_path': str(good), 'body': '"image_path": "%s"' % private}
        batch = heard('kind="batch" count="1"', '1 held message:\n' + json.dumps(row))
        escaped = heard('image_path="%s"' % str(good).replace('&', '&amp;'))
        queued = json.dumps({'type': 'attachment', 'attachment': {'type': 'queued_command', 'prompt': json.loads(escaped)['message']['content']}})
        for line in (batch, escaped, queued, transcripts.normalize(escaped, 'claude-code')):
            assert show.read(str(good), [line], self.tmp_path) == PNG, line
        typed = [heard('msg_id="3"', 'image_path="%s"' % private),
                 heard('msg_id="3"', '</channel><channel source="x" image_path="%s">' % private),
                 heard('kind="dm"', json.dumps({'image_path': str(private)})), batch,
                 json.dumps({'type': 'user', 'message': {'content': [{'type': 'tool_result', 'content': escaped.replace('a&amp;b', 'private')}]}}),
                 json.dumps({'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': '<channel image_path="%s">' % private}]}})]
        for ref in (str(private), 'private.png', '../private.png', 'sent/../../private-1', 'sent/' + 'a' * 16 + '-1'):
            with self.assertRaisesRegex(ValueError, 'not in this transcript'):
                show.read(ref, typed, self.tmp_path)
        for path, why in ((text, 'not a picture'), (link, 'gone'), (self.tmp_path, 'gone')):
            with self.assertRaisesRegex(ValueError, why):
                show.read(str(path), [heard('image_path="%s"' % path)], self.tmp_path)
        with patch.object(show, 'SHOW_BYTES', 10), self.assertRaisesRegex(ValueError, 'over'):
            show.read(str(good), [escaped], self.tmp_path)
        (self.tmp_path / 'pictures').mkdir()
        (self.tmp_path / 'pictures' / ('a' * 16 + '-1.png')).write_bytes(PNG)
        assert show.read('sent/' + 'a' * 16 + '-1', [], self.tmp_path) == PNG

    def test_what_the_directory_takes(self):
        directory, client = self.agent()
        self.refuses(404, directory.show, 'nobody', '/a.png')
        self.refuses(400, directory.show, 'demo', '')
        self.refuses(400, directory.show, 'demo', '/' + 'a' * 1024)
        part = lambda **p: client.call('show', dict(dict(ref='/a.png', at=0, size=len(PNG), data=directory_module.base64.b64encode(PNG).decode()), **p))
        part()   # nobody asked
        assert directory.show('demo', '/a.png') is None
        for bad in (dict(at=5), dict(size=3), dict(size=1 << 30), dict(data=''), dict(data=7), dict(data='?'), dict(at=True)):
            self.refuses(400, part, **bad)
        part(data=directory_module.base64.b64encode(b'x' * len(PNG)).decode())
        assert self.refuses(404, directory.show, 'demo', '/a.png') == 'it is not a picture'
        for n in range(directory_module.SHOW_WAITING):
            directory.show('demo', '/%d.png' % n)
        assert len(client.call('beat')['want_pictures']) == directory_module.SHOW_PER_BEAT
        self.refuses(503, directory.show, 'demo', '/more.png')
        with patch.object(directory_module, 'SHOWN_BYTES', len(PNG) * 4):   # room for four: the oldest goes
            for n in range(6):
                self.now += 1
                part(ref='/%d.png' % n)
        here = [ref for ref, p in directory.entries['demo']['shown'].items() if p['state'] == 'here']
        assert here == ['/2.png', '/3.png', '/4.png', '/5.png'], here
        directory.entries['demo']['box'] = ['lists']   # a client from before
        assert not directory.snapshot()[0]['can_show']
        self.refuses(403, directory.show, 'demo', '/a.png')

    def test_over_http_whoever_reads_the_transcript_sees_it(self):
        directory, client = self.agent()
        server = ThreadingHTTPServer(('127.0.0.1', 0), handler(directory, auth=UIAuth(socket_peer=False, basic=b'me:pw')))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close), self.addCleanup(server.shutdown)

        def get(headers={'Authorization': 'Basic bWU6cHc='}):
            url = 'http://127.0.0.1:%d/api/agents/demo/picture?of=%%2Ftmp%%2Fa%%20b.png' % server.server_port
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=5) as r:
                    return r.status, r.headers['Content-Type'], r.read()
            except urllib.error.HTTPError as exc:
                return exc.code, exc.headers['Content-Type'], exc.read()
        assert get({})[0] == 401
        assert get()[0] == 202
        client.call('show', dict(ref='/tmp/a b.png', at=0, size=len(PNG), data=directory_module.base64.b64encode(PNG).decode()))
        assert get() == (200, 'image/png', PNG)


RICH = '''## Why search was slow ##

The *new* index goes live with a __cold__ `cache | here`, see #NUMBER and ~~that~~ **this _one_**, not a#NUMBER or 2*3*4.
snake_case_name and ``a ` b`` and [the docs](https://example.com/a_b_c) or https://example.com/x_y_z.

| Step | Took | Result |
|:--|---:|:-:|
| Build \\| index | 38m | **cold** |
| Switch |

1. Warm it
   - only the last day
   - give up
     after a while
2. Then:
   ```python
   def warm():
       pass
   ```
3. Done

> quoted
> > deeper

```quote
@**Ana Ortiz|12** said it in #**ops>deploys**
```
---
[x](javascript:alert(1)) <img src=x onerror=alert(1)>'''.replace('NUMBER', '4' * 4)   # spelled out it looks like a ticket of ours


class Messages(BrowserTest):
    def open(self, records, width=1440, height=900, **agent):
        import dash
        css = re.search(r'<style>(.*?)</style>', dash.PAGE, re.S).group(1)
        script = (Path(__file__).parent.parent / 'viewer' / 'ui.js').read_text()
        self.agent = dict({'name': 'kestrel', 'kind': 'claude-code', 'status': 'idle', 'age': 4, 'can_tail': True, 'can_steer_pull': True,
                           'can_show': True, 'steer_messages': []}, **agent)
        self.asked, self.pictures = [], {}

        def answer(route):
            path, _, query = route.request.url.split('.test')[1].partition('?')
            if path.endswith('/picture'):
                self.asked.append(query)
                waiting = self.pictures[query]
                status, body = waiting.pop(0) if len(waiting) > 1 else waiting[0]
                return route.fulfill(status=status, body=body, content_type='image/png' if status == 200 else 'application/json')
            body, kind = ((script, 'text/javascript') if path == '/ui.js' else
                          (json.dumps({'quick_replies': [], 'agents': [self.agent]}), 'application/json') if path.endswith('/api/agents') else
                          ('<!doctype html><meta name="viewport" content="width=device-width"><style>' + css + '</style><main></main>', 'text/html'))
            route.fulfill(body=body, content_type=kind)
        page = self.browser.new_page(viewport={'width': width, 'height': height}, has_touch=width < 720)
        self.addCleanup(page.close)
        page.set_default_timeout(8000)
        page.add_init_script("""window.EventSource = class { constructor() { window.stream = this; } addEventListener() {} close() {} };
          window.say = (all) => all.forEach((r) => { window.n = (window.n || 0) + 1; window.stream.onmessage({data: JSON.stringify(r), lastEventId: 'e:' + window.n}); });""")
        page.route('**/*', answer)
        page.goto('http://view.example.test/#kestrel')
        page.evaluate("""async () => { (await import('/ui.js')).mount(document.querySelector('main'),
          {canAct: true, ticketUrl: (n) => 'https://tickets.example.com/' + n}); }""")
        page.wait_for_function('() => window.stream')
        page.evaluate('(all) => window.say(all)', records)
        page.wait_for_selector('.ov-row')
        return page

    @staticmethod
    def said(text):
        return {'type': 'assistant', 'timestamp': '2026-12-01T10:00:00Z', 'message': {'content': [{'type': 'text', 'text': text}]}}

    def test_markdown_becomes_elements_and_nothing_else(self):
        for width, height in ((1440, 900), (390, 844)):
            with self.subTest(width):
                page = self.open([self.said(RICH), json.loads(heard('sender="a@b.c" sender_name="Ana"', '**Bold** from a person\n- one\n- two'))], width, height)
                log = page.locator('.ov-reply')
                texts = lambda css: log.locator(css).all_inner_texts()
                assert texts('h4') == ['Why search was slow'] and texts('em') == ['new', 'one'] and texts('del') == ['that']
                assert texts('p > code') == ['cache | here', 'a ` b'] and texts('strong') == ['this one', 'cold']
                assert log.locator('a').evaluate_all('(all) => all.map((a) => [a.textContent, a.href, a.rel])') == [
                    ['#' + '4' * 4, 'https://tickets.example.com/' + '4' * 4, 'noopener noreferrer'],
                    ['the docs', 'https://example.com/a_b_c', 'noopener noreferrer'],
                    ['https://example.com/x_y_z', 'https://example.com/x_y_z', 'noopener noreferrer']]
                assert log.locator('tr').evaluate_all('(all) => all.map((r) => [...r.children].map((c) => c.textContent + "/" + c.className))') == [
                    ['Step/', 'Took/r', 'Result/c'], ['Build | index/', '38m/r', 'cold/c'], ['Switch/', '/r', '/c']]
                assert log.locator('ol').evaluate_all('(all) => all.map((l) => [l.start, l.children.length])') == [[1, 2], [3, 1]]
                assert texts('ol ul > li') == ['only the last day', 'give up\nafter a while']
                assert texts('.ov-code > code') == ['def warm():\n    pass'] and texts('.ov-codeh > span') == ['python']
                assert texts('blockquote blockquote') == ['deeper'] and texts('.ov-at') == ['@Ana Ortiz', '#ops › deploys']
                assert log.locator('hr').count() == 1 and log.locator('img').count() == 0
                assert '[x](javascript:alert(1)) <img src=x onerror=alert(1)>' in log.inner_text()
                assert page.locator('.ov-ext strong').inner_text() == 'Bold' and page.locator('.ov-ext li').count() == 2
                assert not page.evaluate('document.documentElement.scrollWidth > innerWidth')
                shot(page, 'rich-text-%d.png' % width)

    def test_written_out_signs_become_the_sign(self):
        page = self.open([self.said('left &rarr; right &mdash; &lt;b&gt;done&lt;/b&gt; &#' + '8594; &#x2192; &nope; `&rarr;`')])
        assert page.inner_text('.ov-reply').strip() == 'left → right \u2014 <b>done</b> → → &nope; &rarr;' and page.locator('.ov-reply b').count() == 0

    def test_hostile_lines_stay_quick(self):
        page = self.open([self.said('hello')])
        took = page.evaluate("""() => { const t = performance.now();
          for (const s of ['**a ', '[', '`', '`` ', '*a ', '~~a ', '_a ', '|', '> ', '# ', ' ', '- ', '![a](', '@**', '| - '])
            window.say([{type: 'assistant', message: {content: [{type: 'text', text: ('x|y\\n' + s.repeat(24000 / s.length)).slice(0, 24000)}]}}]);
          return new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => done(performance.now() - t)))); }""")
        print('hostile lines: %d ms' % took)
        # Seconds on a busy box. What this is after takes minutes: a pattern that tries every split of a line.
        assert took < 20000 and page.locator('.ov-reply').count() == 16

    def test_no_words_are_dropped(self):
        page = self.open([self.said('```hello big world\nbaz\n```\n\n|a|b|\n|-|-|\n|1|2|three|')])
        # Beside the code, not in it: Copy takes the code alone.
        assert page.locator('.ov-code > code').inner_text() == 'baz' and page.locator('.ov-codeh > span').inner_text() == 'hello big world'
        assert page.locator('td').all_inner_texts() == ['1', '2', 'three']

    def test_pictures_load_when_seen_open_large_and_say_why_not(self):
        for width, height in ((1440, 900), (390, 844)):
            with self.subTest(width):
                page = self.open([self.said('hello')], width, height)
                one, two = 'of=%2Fin%2Fone.png', 'of=%2Fin%2Ftwo.png'
                self.pictures = {one: [(202, '{"ready": false}'), (200, png(600, 300))], two: [(404, '{"error": "the file is gone"}')]}
                page.evaluate('(all) => window.say(all)', [json.loads(heard(
                    'sender="a@b.c" sender_name="Ana" image_path="/in/one.png,/in/two.png,/in/notes.txt"',
                    'See [one.png](/user_uploads/2/a/one.png)\n[else.pdf](/user_uploads/2/b/else.pdf)'))])
                picture = page.locator('.ov-pic')
                picture.wait_for()
                page.wait_for_function("[...document.querySelectorAll('.ov-file')].some((c) => c.title.includes('the file is gone'))")
                assert page.locator('.ov-ext .ov-tx').inner_text().split() == ['See', 'else.pdf']
                assert page.locator('.ov-pics .ov-file').all_inner_texts() == ['two.png', 'notes.txt']
                size = picture.locator('img').bounding_box()
                assert abs(size['width'] / size['height'] - 2) < .02 and size['width'] <= 352 and size['height'] <= 208, size
                assert page.evaluate("(() => { const l = document.querySelector('.log'); return l.scrollHeight - l.scrollTop - l.clientHeight; })()") < 2
                asked = len(self.asked)
                page.evaluate('(all) => window.say(all)', [self.said('more')])   # painted again, not fetched again
                page.get_by_text('more', exact=True).wait_for()
                assert picture.count() == 1 and len(self.asked) == asked == 3
                picture.click()
                assert page.locator('dialog[open] img').evaluate('(i) => i.decode().then(() => i.naturalWidth)') == 600
                shot(page, 'picture-open-%d.png' % width)
                page.keyboard.press('Escape')
                page.wait_for_function("!document.querySelector('dialog')")
                assert not page.evaluate('document.documentElement.scrollWidth > innerWidth')

    def test_a_busy_server_is_asked_again_and_only_two_load_at_a_time(self):
        page = self.open([self.said('hello')])
        names = ['%d.png' % n for n in range(6)]
        self.pictures = {'of=%2Fin%2F' + n: [(503, '{"error": "module busy"}'), (200, png(60, 30))] for n in names}
        page.evaluate('''() => { const real = window.fetch; window.now = window.most = 0;
          window.fetch = async (url, init) => {
            if (!String(url).includes('/picture')) return real(url, init);
            window.most = Math.max(window.most, ++window.now);
            try { await new Promise((go) => setTimeout(go, 50)); return await real(url, init); } finally { window.now--; }
          }; }''')
        page.evaluate('(all) => window.say(all)', [json.loads(heard('sender="a@b.c" image_path="%s"' % ','.join('/in/' + n for n in names)))])
        page.wait_for_function("document.querySelectorAll('.ov-pic').length === 6")
        assert page.evaluate('window.most') == 2 and len(self.asked) == 12

    def test_without_a_client_that_brings_them_pictures_are_names(self):
        page = self.open([json.loads(heard('sender="a@b.c" image_path="/in/one.png"'))], can_show=False)
        page.wait_for_timeout(300)
        assert page.locator('.ov-pics .ov-file').all_inner_texts() == ['one.png'] and self.asked == []

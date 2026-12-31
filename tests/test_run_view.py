"""A worker run in the view of an agent: dash.py opens it (runContext), viewer/ui.js shows it (mountRun)."""
import json
import os
import re
import unittest
from pathlib import Path
from unittest.mock import patch

import dash
import stream
import web_files
from viewer_support import BrowserTest

ROOT = Path(__file__).parent.parent
LIVE, DONE, WAITS = 'vikunja:task:9001', 'vikunja:task:9002', 'vikunja:task:9003'
NOW = 1_796_000_000
MR = {'label': 'garden-site !7', 'url': 'https://git.example.test/garden-site/7'}
FAKES = """
window.posts = []; window.streams = []; window.modelList = {writable: true, models: ['opus', 'haiku'], rows: [], groups: []};
window.rerun = {row: 'code', model: 'sonnet', pinned: false}; window.why = {status: 404, max: 4};
const say = (data, status = 200) => Promise.resolve(new Response(JSON.stringify(data), {status}));
window.fetch = (url, init = {}) => {
  const path = String(url).split('?')[0];
  if (init.method === 'POST') { posts.push([path.split('/').pop(), JSON.parse(init.body)]); return window.refuse ? say({error: refuse}, 409) : say({ok: true}); }
  if (path === '/state') return say(state);
  if (path === '/actions') return window.reader ? say({}, 404) : say({allowed: true});
  if (path === '/actions/settings') return say(modelList);   // not `settings`: the page has a variable of that name
  if (path.startsWith('/actions/rerun/')) return say(rerun);
  if (path.startsWith('/stream-status/')) return why === 401 ? say({}, 401) : say(why);
  return say({}, 404);
};
window.EventSource = class {
  static CLOSED = 2;
  constructor(url) { this.url = url; this.on = {}; this.readyState = 0; streams.push(this); }
  addEventListener(k, f) { this.on[k] = f; }
  close() { this.readyState = 2; }
};
window.line = (r) => { const s = streams[streams.length - 1]; s.onmessage({lastEventId: '', data: JSON.stringify(r)}); };
"""


def said(role, text, second=0):
    return {'type': role, 'timestamp': '2026-12-01T10:00:%02dZ' % second, 'message': {'content': [{'type': 'text', 'text': text}]}}


def state(**more):
    run = {'state': 'open_running', 'forwards': 0, 'events': 1, 'buffered': 0}
    return {**dict(
        ok=True, now=NOW, stream_enabled=True, concurrency={'cap': 4, 'in_use': 1}, pending=[], stopped=[], queue=[], next_subject=None,
        live=[{**run, 'key': LIVE, 'title': 'Sort the inbox', 'route': 'inbox'}, {**run, 'key': WAITS, 'title': 'Paint the fence', 'route': 'code', 'waiting': 'concurrency'}],
        workers=[dict(key=LIVE, session='aaaaaaaa', turns=14, tokens=86000, items=31, last_activity=NOW - 4, in_turn=True, turn_age=20, model='claude-haiku-5-5',
                      model_label='haiku 5.5', backend='claude', harness='cc', model_reason='Set for inbox work', title='Sort the inbox', route='inbox')],
        history=[dict(key=LIVE, session='aaaaaaaa', ts=NOW - 200, title='Sort the inbox'),
                 dict(key=DONE, session='bbbbbbbb', ts=NOW - 5000, ended=NOW - 4155, title='Search finds nothing', model='sonnet 5.6', harness='codex', tokens=412000, mr=MR),
                 dict(key=DONE, session='cccccccc', ts=NOW - 90000, ended=NOW - 89000, title='Search finds nothing', model='claude-haiku-5-5', harness='cc')],
        history_total=3, counters={}, fleet={'agents': []}, drain=None, instance='', ticket_url='https://tickets.example.test/{}'), **more}


class RunView(BrowserTest):
    def open(self, key, past='', width=1440, before='', **more):
        page = self.browser.new_page(viewport={'width': width, 'height': 800}, has_touch=width < 720)
        self.addCleanup(page.close)
        page.set_default_timeout(5000)
        self.errors = []
        page.on('pageerror', lambda e: self.errors.append(str(e)))
        page.add_init_script(FAKES + 'window.state = %s;%s' % (json.dumps(state(**more)), before))

        def answer(route):
            path = route.request.url.split('.test')[1].split('?')[0]
            if path == '/':
                return route.fulfill(body=dash.PAGE, content_type='text/html')
            if path == '/web/agent-view.js':
                return route.fulfill(body=(ROOT / 'viewer/ui.js').read_text(), content_type='text/javascript')
            route.fulfill(status=404, body='')
        page.route('**/*', answer)
        page.goto('http://broker.example.test/' + self.hash(key, past))
        page.wait_for_selector('#v-run .ov')
        return page

    @staticmethod
    def hash(key, past=''):
        return '#run/' + key.replace(':', '%3A') + (past and '/' + past)

    def start(self, page, *lines):
        page.evaluate('() => { const s = streams[streams.length - 1]; s.readyState = 1; s.onopen(); }')
        for r in lines:
            page.evaluate('(r) => line(r)', r)
        page.evaluate('() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)))')

    def refuse(self, page, why):
        page.evaluate('(w) => { window.why = w; const s = streams[streams.length - 1]; s.readyState = 2; s.onerror(); }', why)

    def details(self, page):
        return dict(page.locator('.ov-det .ov-kv').evaluate_all('(all) => all.map((r) => [...r.children].map((c) => c.textContent))'))

    def test_live_run_is_read_messaged_and_cancelled(self):
        page = self.open(LIVE)
        assert page.evaluate('() => streams.map((s) => s.url)') == ['/stream/vikunja%3Atask%3A9001']
        self.start(page, said('user', 'Go through the inbox'), said('assistant', 'On it', 5), said('user', 'A new comment came in', 9))
        head = page.locator('.ov-bar').inner_text()
        assert '9001' in head and 'Sort the inbox' in head and 'Running' in head, head
        assert [t.split('\n')[0] for t in page.locator('.ov-lw .ov-row:is(.ov-in,.ov-ag)').all_inner_texts()] == ['ticket', 'worker', 'ticket']
        assert 'kickoff' in page.locator('.ov-lw').inner_text() and 'typed' not in page.locator('.ov-lw').inner_text()
        got = self.details(page)
        assert (got['Status'], got['Kind of work'], got['Turns'], got['Model'], got['Why this one'], got['Runs in']) == (
            'Running', 'inbox', '14', 'haiku 5.5', 'Set for inbox work', 'Claude Code'), got
        assert 'Session' not in got
        page.locator('.ov-every').click()
        got = self.details(page)
        assert (got['Backend'], got['Steps'], got['Session']) == ('claude', '31', 'aaaaaaaa'), got

        # A reconnect sends everything again: the lines come back once.
        self.start(page, said('user', 'Go through the inbox'), said('assistant', 'On it', 5))
        assert page.locator('.ov-lw').inner_text().count('On it') == 1

        box = page.locator('.ov-msg')
        page.evaluate("() => { window.refuse = 'no live worker on that subject'; }")
        box.fill('Skip the photos')
        page.keyboard.press('Enter')
        page.wait_for_selector('.ov-cnotes.ov-err')
        assert 'no live worker' in page.locator('.ov-cnotes').inner_text() and box.input_value() == 'Skip the photos', 'a refused message stays'
        page.evaluate('() => { window.refuse = ""; }')
        page.keyboard.press('Enter')
        page.wait_for_function("() => document.querySelector('.ov-msg').value === ''")
        assert page.evaluate('() => posts.slice(1)') == [['message', {'subject_key': LIVE, 'text': 'Skip the photos'}]]

        stop = page.locator('.ov-lstop')
        stop.click()
        page.get_by_role('button', name='Keep it running').click()
        assert page.evaluate('() => posts.length') == 2, 'nothing without a yes'
        stop.click()
        page.locator('.ov-dlg').get_by_role('button', name='Cancel run').click()
        page.wait_for_function('() => posts.length === 3')
        assert page.evaluate('() => posts[2]') == ['cancel', {'subject_key': LIVE}]
        assert page.locator('.ov-live').inner_text().startswith('Cancelling')
        assert not self.errors, self.errors

    def test_a_draft_belongs_to_its_run(self):
        more = state()
        other = {**more['workers'][0], 'key': DONE, 'session': 'dddddddd'}
        page = self.open(LIVE, live=more['live'] + [{**more['live'][0], 'key': DONE}], workers=more['workers'] + [other])
        page.locator('.ov-msg').fill('for one')
        page.evaluate('(h) => { location.hash = h; }', self.hash(DONE))
        page.wait_for_function("() => document.querySelector('.ov-nm').textContent.endsWith('9002')")
        assert page.locator('.ov-msg').input_value() == ''
        page.go_back()
        page.wait_for_function("() => document.querySelector('.ov-nm').textContent.endsWith('9001')")
        assert page.locator('.ov-msg').input_value() == 'for one'
        assert page.evaluate('() => streams.map((s) => s.readyState)') == [2, 2, 0], 'a run that is left has no stream'

    def test_finished_run_and_run_again(self):
        page = self.open(DONE, 'bbbbbbbb')
        assert page.evaluate('() => streams[0].url') == '/history/vikunja%3Atask%3A9002/bbbbbbbb'
        self.start(page, said('user', 'Fix the search'), said('assistant', 'Fixed', 5))
        page.evaluate("() => streams[0].on.end()")
        page.wait_for_timeout(1200)   # one more round of the page's own clock
        assert page.evaluate('() => streams.length') == 1 and page.locator('.ov-note').is_hidden(), 'an ended recording is not asked for again'
        got = self.details(page)
        assert (got['Status'], got['Ran for'], got['Tokens'], got['Merge request'], got['Runs in']) == ('Ended', '14m 05s', '412k', MR['label'], 'Codex'), got
        assert page.locator('.ov-det a').evaluate_all('(all) => all.map((a) => a.href)') == ['https://tickets.example.test/9002', MR['url']]
        assert page.locator('.ov-compose').is_hidden() and page.locator('.ov-lstop').is_hidden()
        assert 'Ended at' in page.locator('.ov-live').inner_text()

        pick, go = page.locator('.ov-pick'), page.get_by_role('button', name='Run again')
        page.wait_for_function("() => document.querySelector('.ov-pick').textContent === 'Default, sonnet'")
        pick.click()
        page.get_by_role('menuitem', name='opus').click()
        assert pick.inner_text() == 'opus'
        go.click()
        page.wait_for_function('() => posts.length === 1')
        assert page.evaluate('() => posts[0]') == ['rerun', {'task_id': 9002, 'model': 'opus'}]
        assert page.locator('.ov-again .ov-pri').inner_text() == 'Queued' and page.locator('.ov-again .ov-pri').is_disabled()

        page.locator('.ov-det .ov-lr').click()
        page.wait_for_function('() => streams.length === 2')
        assert page.evaluate('() => streams[1].url') == '/history/vikunja%3Atask%3A9002/cccccccc'
        page.wait_for_function("() => /Other sessions/.test(document.querySelector('.ov-det').textContent)")
        assert not self.errors, self.errors

    def test_pinned_model_is_said(self):
        page = self.open(DONE, 'bbbbbbbb', before="window.rerun = {row: 'code', model: 'sonnet', pinned: true};")
        page.wait_for_function("() => document.querySelector('.ov-pick').textContent === 'Default, sonnet'")
        page.locator('.ov-pick').click()
        assert 'always uses sonnet' in page.locator('.ov-again .ad-menu').inner_text()

    def test_why_there_is_no_transcript(self):
        page = self.open(DONE)
        self.refuse(page, {'status': 404, 'max': 4})
        page.wait_for_function('() => streams.length === 2')
        assert page.evaluate('() => [streams[1].url, location.hash]') == ['/history/vikunja%3Atask%3A9002/bbbbbbbb', self.hash(DONE, 'bbbbbbbb')], 'an ended run opens its recording'
        for why, words in ((401, 'signed out'), ({'status': 404}, 'no longer there'), ({'status': 503, 'max': 4}, 'Too many transcripts are open right now (4)')):
            self.refuse(page, why)
            page.wait_for_function('(w) => document.querySelector(".ov-note").textContent.includes(w)', arg=words)
        page = self.open(LIVE)
        self.refuse(page, {'status': 403})
        page.wait_for_function('() => /not allowed/.test(document.querySelector(".ov-note").textContent)')
        page = self.open(WAITS)
        self.refuse(page, {'status': 404})
        page.wait_for_function('() => /has not started/.test(document.querySelector(".ov-note").textContent)')
        assert 'All worker slots are busy' in self.details(page)['Status']
        page = self.open(LIVE, stream_enabled=False)
        assert 'BROKER_STREAM_ENABLED' in page.locator('.log').inner_text() and page.evaluate('() => streams.length') == 0

    def test_who_may_not_act_gets_no_buttons(self):
        for key, past in ((LIVE, ''), (DONE, 'bbbbbbbb')):
            page = self.open(key, past, before='window.reader = true;')
            for box in ('.ov-lstop', '.ov-compose', '.ov-again'):
                assert page.locator(box).is_hidden(), (key, box)

    def test_fits_the_window(self):
        for width in (1440, 800, 390, 320):
            page = self.open(LIVE, width=width)
            self.start(page, *[said('assistant', 'Line %d. ' % i + 'word ' * 60, i) for i in range(20)])
            got = page.evaluate("""() => ({wide: document.documentElement.scrollWidth - innerWidth, high: document.documentElement.scrollHeight - innerHeight,
                box: document.querySelector('.ov-compose').getBoundingClientRect().bottom - innerHeight, bar: document.querySelector('.ov-bar').getBoundingClientRect().top,
                tabs: getComputedStyle(document.getElementById('tabbar')).display, log: document.querySelector('.log').clientHeight, open: !document.querySelector('.ov-det').hidden})""")
            assert got['wide'] <= 0 and got['high'] <= 0 and got['box'] <= 0 and got['bar'] > 0 and got['log'] > 200, (width, got)
            assert got['tabs'] == 'none' and got['open'] == (width > 1000), (width, got)


class Served(unittest.TestCase):
    def test_the_broker_has_the_view_without_the_viewer_package(self):
        assert web_files.path_of('agent-view.js') == str(ROOT / 'viewer/ui.js')
        with patch.object(web_files, 'FOLDER', str(ROOT / 'viewer')), patch.dict(web_files.ORIGINALS, {'agent-view.js': 'x'}):
            assert web_files.path_of('agent-view.js') == 'x', 'the original only without a copy'
        assert 'COPY viewer/ui.js ./web/agent-view.js' in (ROOT / 'Dockerfile').read_text()
        spec = ROOT / 'packaging/eph-broker.spec'
        if spec.exists():
            assert 'viewer/ui.js %{buildroot}/opt/eph-broker/web/agent-view.js' in spec.read_text()
        # Whatever it imports by itself would be missing there.
        assert not re.search(r'^import ', (ROOT / 'viewer/ui.js').read_text(), re.M)

    def test_merge_request_of_a_run(self):
        import tempfile
        sid = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee'
        with tempfile.TemporaryDirectory() as d, patch.object(stream, 'HISTORY_PATH', os.path.join(d, 'h.jsonl')), \
                patch.object(stream, '_hist', None), patch.object(stream, '_hist_appends', 0):
            stream.remember(DONE, sid, now=1.0)
            for bad in (None, {'web_url': 'javascript:alert(1)', 'iid': 1, 'project': 'a/b'}, {'web_url': None, 'iid': 1, 'project': 'a/b'}):
                stream.opened(DONE, sid, bad)
            assert 'mr' not in stream.history()[0]
            stream.opened(DONE, sid, {'web_url': MR['url'], 'iid': 7, 'project': 'group/garden-site'})
            stream.finish(DONE, sid, model='sonnet', now=2.0)
            for _ in range(2):
                row = stream.history()[0]
                assert row['mr'] == MR and row['ended'] == 2.0, row
                stream._hist = None      # and again from the file


if __name__ == '__main__':
    unittest.main()

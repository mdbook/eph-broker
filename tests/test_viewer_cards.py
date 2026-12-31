"""Tool cards: one line per call in a transcript, opened in place (viewer/ui.js)."""
import json
import re
import unittest
from pathlib import Path

from viewer_support import BrowserTest

LONG = 'message_with_a_name_' + 'that_goes_on_and_' * 8 + 'ends'
GAPS = """() => { const out = [], lines = [...document.querySelectorAll('.ov-ln')].filter((e) => e.getClientRects().length);
  for (const line of lines) {
    const head = line.closest('.ov-th').getBoundingClientRect(), kids = [...line.children].map((c) => [c, c.getBoundingClientRect()]);
    kids.forEach(([c, b], i) => {
      if (i && b.left - kids[i - 1][1].right < 9.5) out.push('no gap before ' + c.textContent);
      if (b.right > head.right || b.width < 1) out.push('outside its line: ' + c.textContent);
      if (c.matches('.going,.ov-pm') && c.scrollWidth > c.clientWidth + 1) out.push('cut: ' + c.textContent);
    });
    for (const other of line.closest('.ov-th').querySelectorAll(':scope > b, :scope > time')) {
      const a = other.getBoundingClientRect(), b = line.getBoundingClientRect();
      if (a.left < b.right - 1 && b.left < a.right - 1 && a.top < b.bottom - 2 && b.top < a.bottom - 2) out.push('overlap: ' + other.textContent);
    }
  }
  return {lines: lines.length, out, wide: document.documentElement.scrollWidth > innerWidth}; }"""

# How a tracker tool prints a ticket: "**key:** value" lines, some with JSON over many lines.
TICKET = """## ✅ Success

Retrieved task "Example task title"

**Operation:** get-task

**success:** true
**id:** 42
**title:** Example task title
**done:** false
**done_at:** 0001-01-01T00:00:00Z
**assignees:** [
  {
    "id": 13,
    "name": "",
    "username": "dev"
  }
]
**labels:** [
  {
    "id": 20,
    "title": "opus {x}",
    "hex_color": "8338ec",
    "created_by": {
      "id": 7,
      "name": "",
      "username": "ops"
    }
  }
]
**hex_color:**
**percent_done:** 0
**identifier:** #42
**related_tasks:** {}
**created_by:** {
  "id": 7,
  "name": "",
  "username": "ops"
}
"""


class Cards(BrowserTest):
    def open(self, width=1440, status='busy'):
        import dash
        css = re.search(r'<style>(.*?)</style>', dash.PAGE, re.S).group(1)
        script = (Path(__file__).parent.parent / 'viewer' / 'ui.js').read_text()
        self.n = 0
        agent = dict(name='kestrel', kind='claude-code', status=status, age=4, can_tail=True, steer_messages=[])

        def answer(route):
            path = route.request.url.split('?')[0].split('.test')[1]
            body, kind = ((script, 'text/javascript') if path == '/ui.js' else
                          (json.dumps({'quick_replies': [], 'agents': [agent]}), 'application/json') if path.endswith('/api/agents') else
                          ('<!doctype html><meta name="viewport" content="width=device-width"><style>' + css + '</style><main></main>', 'text/html'))
            route.fulfill(body=body, content_type=kind)
        page = self.browser.new_page(viewport={'width': width, 'height': 800}, has_touch=width < 720)
        self.addCleanup(page.close)
        page.set_default_timeout(5000)
        page.add_init_script('window.EventSource = class { constructor() { window.stream = this; } addEventListener() {} close() {} };')
        page.route('**/*', answer)
        page.goto('http://view.example.test/#kestrel')
        page.evaluate("async () => { (await import('/ui.js')).mount(document.querySelector('main'), {canAct: true}); }")
        page.wait_for_function('!!(window.stream && stream.onmessage)')
        return page

    def send(self, page, *records):
        batch = []
        for r in records:
            self.n += 1
            batch.append({'lastEventId': 'e:%d' % self.n, 'data': json.dumps(dict(timestamp='2026-12-01T10:00:%02dZ' % (self.n % 60), **r))})
        page.evaluate('(all) => { for (const m of all) stream.onmessage(m); }', batch)
        page.evaluate('() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)))')

    def call(self, name, input_, out=None, bad=False, cwd='/srv/work'):
        self.calls = getattr(self, 'calls', 0) + 1
        key = 'c%d' % self.calls
        got = [dict(type='assistant', cwd=cwd, message={'content': [dict(type='tool_use', id=key, name=name, input=input_)]})]
        if out is not None:
            got.append(self.result(key, out, bad))
        return got

    def result(self, key, out, bad=False):
        blocks = isinstance(out, list) and all(isinstance(x, dict) and 'type' in x for x in out)
        return dict(type='user', message={'content': [dict(type='tool_result', tool_use_id=key, content=out if isinstance(out, str) or blocks else json.dumps(out), is_error=bad)]})

    def say(self, text):
        return dict(type='assistant', message={'content': [dict(type='text', text=text)]})

    def lines(self, page):
        # name, argument, what came of it: without the time
        return [t.split('\n')[:-1] for t in page.locator('.ov-th').all_inner_texts()]

    def test_what_a_line_says(self):
        page = self.open()
        self.send(page, *self.call('Read', {'file_path': '/srv/work/a.py'}, '1\tx\n2\ty'), *self.call('Bash', {'command': 'rg -n "wake" src'}, 'Exit code 1', True),
                  *self.call('Bash', {'command': 'cd /srv/work && python3 -m pytest -q'}, '.....\n5 passed in 0.10s'),
                  *self.call('Edit', {'file_path': '/srv/work/a.py', 'old_string': 'x', 'new_string': 'y\nz'}, 'ok'),
                  *self.call('Write', {'file_path': '/srv/work/b.py', 'content': 'x'}, 'ok'),
                  dict(type='assistant', message={'content': [dict(type='thinking', thinking='Look at **both**.'), dict(type='thinking', thinking='')]}),
                  *self.call('mcp__tickets__get_task', {'operation': 'get', 'id': 42}, {'id': 42, 'title': 'Fix the lock', 'due': None}),
                  *self.call('mcp__tickets__get_task', {'id': 43}, 'Error: no such task', True),
                  *self.call('Bash', {'command': 'cd /elsewhere && ls'}, 'x'), *self.call('Bash', {'command': 'sleep 9'}))
        assert self.lines(page) == [
            ['Looked around', '1 file, 1 search'], ['Ran tests', 'python3 -m pytest -q', '5 passed in 0.10s'],
            ['Edited 2 files', 'a.py, b.py', '+3 −1'], ['Thinking', 'Look at both.'], ['tickets › get_task', 'get · id 42', '#42 Fix the lock'],
            ['tickets › get_task', 'id 43', 'Error: no such task'], ['Ran', 'cd /elsewhere && ls', 'x'], ['Ran', 'sleep 9', 'running']], self.lines(page)
        assert page.locator('.ov-tc.bad').count() == 1      # a search that found nothing is no error
        card = page.locator('.ov-tc', has_text='#42')
        card.locator('.ov-th').click()
        assert card.locator('dt').all_inner_texts() == ['operation', 'id', 'id', 'title', 'due']      # what went in, then what came back
        page.locator('.ov-th', has_text='Looked around').click()
        assert page.locator('.ov-tc.deep').count() == 2 and 'no matches' in page.locator('.ov-tc.deep').nth(1).inner_text()

    def test_state_and_argument_never_touch(self):
        for width in (320, 390, 440, 720, 1440):
            page = self.open(width)
            for name, args in (('Bash', {'command': 'make ' + LONG}), ('mcp__google-workspace__get_gmail_message_content', {'message_id': '1a2bf003ca5', 'query': LONG}),
                               ('Read', {'file_path': '/x/' + LONG}), ('Edit', {'file_path': LONG, 'old_string': 'a', 'new_string': 'b\n' * 1200})):
                self.send(page, *self.call(name, args, LONG), self.say('and'), *self.call(name, args, 'Exit code 1\n' + LONG, True), self.say('and'), *self.call(name, args, 'x'), self.say('and'))
            self.send(page, dict(type='system', subtype='codex', content=json.dumps(dict(type='item.completed', item_type='command_execution', command='make ' + LONG, output='no', exit_code=127))), self.say('and'),
                      *self.call('mcp__google-workspace__get_gmail_message_content', {'message_id': '1a2bf003ca5', 'query': LONG}))
            m = page.evaluate(GAPS)
            assert m == {'lines': 14, 'out': [], 'wide': False}, (width, m)
            assert page.locator('.going').inner_text() == 'running' and page.get_by_text('exit 127').count() == 1, width

    def test_open_scrolled_and_focused_stays_so(self):
        page = self.open()
        rows = '\n'.join('row %d' % i for i in range(200))
        self.send(page, *self.call('mcp__db__query', {'q': 'all', 'opts': {'id': 1, 'name': 'wide'}}, rows), *self.call('Bash', {'command': 'sleep 9'}))
        first = page.locator('.ov-tc').first
        first.locator('.ov-th').click()
        first.locator('summary').click()
        box = first.locator('pre.ov-tbx').last
        box.evaluate('(b) => { b.scrollTop = 700; b.focus(); }')
        state = """() => { const c = document.querySelector('.ov-tc'), b = [...c.querySelectorAll('pre.ov-tbx')].pop();
          return [c.classList.contains('open'), c.querySelector('details').open, b.scrollTop, document.activeElement === b]; }"""
        assert page.evaluate(state) == [True, True, 700, True]
        self.send(page, self.result('c%d' % self.calls, 'done'), self.say('Next'), *self.call('Bash', {'command': 'make'}, 'ok'))
        assert page.evaluate(state) == [True, True, 700, True] and page.locator('.ov-th').count() == 3
        # The line of a call that ends is a new one: still open, and the keyboard is still on it.
        self.send(page, *self.call('Bash', {'command': 'sleep 10'}))
        last = page.locator('.ov-th').last
        last.click()
        self.send(page, self.result('c%d' % self.calls, 'slept'))
        assert last.get_attribute('aria-expanded') == 'true' and 'slept' in page.locator('.ov-tb').last.inner_text()
        assert page.evaluate("() => document.activeElement === [...document.querySelectorAll('.ov-th')].pop()")

    def test_an_opened_line_is_not_scrolled_away(self):
        page = self.open()
        for i in range(30):
            self.send(page, self.say('Line %d' % i), *self.call('Bash', {'command': 'make %d' % i}, 'row\n' * 40))
        line = page.locator('.ov-th').last
        line.click()
        page.wait_for_timeout(60)
        top = line.bounding_box()['y']
        self.send(page, self.say('More'), self.say('And more'))
        assert abs(page.locator('.ov-th').last.bounding_box()['y'] - top) < 2

    def test_only_an_agent_that_works_has_a_running_call(self):
        page = self.open(status='idle')
        self.send(page, *self.call('Bash', {'command': 'sleep 9'}))
        assert self.lines(page) == [['Ran', 'sleep 9']] and page.locator('.ov-tick.go').count() == 0

    def test_search_finds_what_a_closed_line_holds(self):
        page = self.open()
        self.send(page, *self.call('Bash', {'command': 'make'}, 'row\n' * 30 + 'needle'), self.say('Done'))
        page.get_by_role('button', name='Search this session').click()
        page.fill('.ov-search input', 'needle')
        assert page.inner_text('.ov-qn') == '1 match'

    def test_a_result_is_never_run_or_rendered_as_the_agents_html(self):
        page = self.open()
        bad = ('<p>Hi <b>you</b><img src=x onerror="window.hit=1"><script>window.hit=1</script><a href="javascript:window.hit=1">a</a>'
               '<a href="https://example.test/x" onclick="window.hit=1">b</a><iframe src="https://example.test"></iframe><svg onload="window.hit=1"></svg></p>')
        self.send(page, *self.call('mcp__x__y', {'html': bad, 'link': 'javascript:window.hit=1'}, bad), *self.call('mcp__x__z', {}, {'summary': bad, 'a': 1}),
                  self.say(json.dumps({'status': 'done', 'summary': bad})))
        for i in range(2):
            page.locator('.ov-th').nth(i).click()
        found = page.evaluate("() => [window.hit || 0, document.querySelectorAll('.log :is(img,script,iframe,[onclick],[onerror],[onload])').length, [...new Set([...document.querySelectorAll('.log a')].map((a) => a.href))]]")
        assert found == [0, 0, ['https://example.test/x']], found
        assert page.locator('.ov-card dt').all_inner_texts() == ['status', 'summary'] and page.locator('.log b', has_text='you').count() == 4

    def test_no_html_gets_a_script_or_an_address_past_the_view(self):
        page = self.open()
        for html in ('<p>ok</p><script>window.hit=1</script><img src=x onerror="window.hit=1">', '<a href=" JaVaScRiPt:window.hit=1">y</a><p>ok</p>',
                     "<p onmouseover='window.hit=1'>ok</p><a href='jav&#x61;script:window.hit=1' onclick='window.hit=1'>z</a>",
                     '<p>ok</p><svg onload=window.hit=1><script>window.hit=1</script></svg><iframe src="https://example.test"></iframe>',
                     '<p>ok</p><a href="data:text/html,<script>window.hit=1</script>">d</a><!-- <script>window.hit=1</script> -->',
                     '<p>ok &lt;script&gt;x&lt;/script&gt;</p><style>*{display:none}</style><script>window.hit=1'):
            self.send(page, *self.call('mcp__x__y', {}, html), self.say(json.dumps({'status': 'done', 'summary': html})), self.say('and'))
            page.locator('.ov-th').last.click()
            assert 'ok' in page.locator('.ov-tb').last.inner_text(), html
        assert page.evaluate("() => [window.hit || 0, document.querySelectorAll('.log :is(script,style,iframe,img[src],[onclick],[onerror],[onload],[onmouseover])').length, document.querySelectorAll('.log a').length]") == [0, 0, 0]
        assert '<script>x</script>' in page.locator('.ov-tb').last.inner_text()

    def test_a_printed_ticket_is_a_record(self):
        page = self.open()
        self.send(page, *self.call('mcp__tickets__crud', {'operation': 'get-task', 'id': 42}, TICKET))
        assert self.lines(page) == [['tickets › crud', 'get-task · id 42', '#42 Example task title']], self.lines(page)
        page.locator('.ov-th').click()
        got = page.locator('.ov-tb dl').last
        names = got.locator('> dt').all_inner_texts()
        assert names[:5] == ['Operation', 'success', 'id', 'title', 'done'] and 'labels' in names and 'due' not in names, names
        inside = page.locator('.ov-tb').inner_text()
        assert 'opus {x} #20' in inside and 'dev #13' in inside and 'ops #7' in inside and '3 empty: done_at, hex_color, related_tasks' in inside and '"id"' not in inside, inside

    def test_thinking_shows_its_words_and_no_signature(self):
        page = self.open()
        record = json.loads((Path(__file__).parent / 'fixtures' / 'cc-thinking-summary.jsonl').read_text())
        del record['timestamp']      # send() gives it one
        self.send(page, record)
        assert self.lines(page) == [['Thinking', 'I will compare both options; literal <example> stays text.']], self.lines(page)     # the empty and the hidden one are gone
        page.locator('.ov-th').click()
        assert page.locator('.ov-tb strong').inner_text() == 'both options' and '<example>' in page.locator('.ov-tb').inner_text()
        assert 'fixture-' not in page.content().split('<main', 1)[1]

    def test_a_codex_run(self):
        page = self.open()
        z = lambda c: "/bin/zsh -c 'cd /w/t || exit 1; " + c + "'"
        done = lambda kind, **more: dict(type='item.completed', item_type=kind, **more, **({'cwd': '/w/t'} if kind == 'command_execution' else {}))
        diff = lambda path, kind, body, added, removed: dict(path=path, kind=kind, added=added, removed=removed, diff=body)
        self.send(page, *[dict(type='system', subtype='codex', content=json.dumps(ev)) for ev in (
            dict(type='thread.started', thread_id='t1'), dict(type='turn.started'), dict(type='item.started', item_type='command_execution'),
            done('reasoning', text='**Finding the fallback**'), done('command_execution', command=z('rg -n tokenless src'), exit_code=0, output='src/a.py:3:x'),
            done('command_execution', command=z('sed -n 1,80p src/a.py'), exit_code=0), done('command_execution', command=z('rg -n nothing src'), exit_code=1),
            done('file_change', files=[diff('src/a.py', 'update', '@@ -1 +1,2 @@\n-a\n+b\n+c', 2, 1)]), done('file_change', files=[diff('tests/t.py', 'add', '@@ -0,0 +1,3 @@\n+x\n+y\n+z', 3, 0)]),
            done('command_execution', command=z('./run-tests.sh'), exit_code=1, output='1 failed', output_lines=40), done('mcp_tool_call', tool='gh.search'),
            done('todo_list', todo=[dict(text='find it', done=True), dict(text='fix it', done=False)]), done('agent_message', text='All green.'),
            dict(type='turn.completed', usage=dict(input_tokens=12000, output_tokens=3000)), dict(type='turn.failed', message='model overloaded'), dict(type='future.event'))])
        assert self.lines(page) == [['Thinking', 'Finding the fallback'], ['Looked around', '1 file, 2 searches'], ['Edited 2 files', 'a.py, t.py', '+5 −1'],
                                    ['Ran tests', './run-tests.sh', 'exit 1, 1 failed'], ['gh.search']], self.lines(page)
        page.locator('.ov-th', has_text='Ran tests').click()
        assert page.locator('pre.cmd').inner_text() == '$ ' + z('./run-tests.sh') + '\n1 failed' and 'last 1 of 40 lines' in page.locator('.ov-tb').inner_text()
        text = page.locator('.log').inner_text()
        assert 'All green.' in text and 'model overloaded' in text and 'item.' not in text and '{' not in text and 'future.event' not in text, text

    def shown(self, command, cwd='/srv/work', out='x'):
        """The closed line of one command, then the command in the opened card."""
        self.send(self.page, self.say('and'), *self.call('Bash', {'command': command}, out, cwd=cwd))
        line = self.page.locator('.ov-tc').last
        head = ' '.join(self.lines(self.page)[-1][:2])
        line.locator('.ov-th').click()
        return head, line.locator('pre.cmd').inner_text()

    def test_an_opened_command_is_the_one_that_ran(self):
        self.page = self.open()
        for command, cwd, line in (
                ('cp /srv/work/a /mnt/srv/work/b', '/srv/work', 'Ran cp a /mnt/srv/work/b'),
                ('cat /backup/srv/work/a.py', '/srv/work', 'Read /backup/srv/work/a.py'),
                ('cat /srv/work2/a /srv/work/b "/srv/work/c d"', '/srv/work', 'Read /srv/work2/a, b, c d'),
                ('cd /etc && rm -rf nginx', '', 'Ran cd /etc && rm -rf nginx'),
                ('cat /mnt/etc/x', '', 'Read /mnt/etc/x'),
                ('cd /srv/work && make', '/srv/work', 'Ran make'),
                ('cd /srv/work || rm -rf x', '/srv/work', 'Ran cd /srv/work || rm -rf x'),
                ('cd /tmp && rm -rf /srv/work/src', '/srv/work', 'Ran cd /tmp && rm -rf /srv/work/src'),
                ('(cd /etc; cat /srv/work/shadow)', '/srv/work', 'Ran (cd /etc; cat /srv/work/shadow)'),
                ('cd /srv/work && make -C /srv/work/cd', '/srv/work', 'Ran make -C cd'),
                ('rm -rf /srv/work/ /srv/work//etc', '/srv/work', 'Ran rm -rf . /srv/work//etc'),
                ('rm -rf /home/owner/x /home/dev/x', '/home/owner/src', 'Ran rm -rf ~/x /home/dev/x'),
                ('rm -rf /home/owner/x /home/dev/x', '/srv/work', 'Ran rm -rf /home/owner/x /home/dev/x'),
                ('make a\nmake b', '/srv/work', 'Ran make a …'),
                ("/bin/bash -lc 'make c'", '', 'Ran make c')):
            head, opened = self.shown(command, cwd)
            assert head == line and opened == '$ ' + command + '\nx', (command, head, opened)

    def test_only_a_command_that_only_looks_is_looking_around(self):
        page, acts = self.open(), ('find . -delete', "find /srv/data -name '*.log' -delete", "find . -name '*.log' -exec rm -rf {} +", 'find . -fprint /etc/x',
                        "find . -not -name '*.js'", 'echo "key" >> ~/.ssh/authorized_keys; ls', 'cat payload | tee /etc/cron.d/x', 'cat a > b', 'sort -o /etc/passwd x; cat y',
                        'sort -uo x x; cat y', 'uniq a b; ls', 'ls `rm -rf build`', 'ls $(rm -rf build)', 'ls "$(rm -rf build)"', 'ls $FLAGS', 'ls\nrm -rf build', 'ls & rm -rf build',
                        'cat <<EOF > x\nls\nEOF', 'cat <(rm x)', "sed -n -i 's/a/b/' x", "sed -n 'w out' x", "sed -n '1e rm x' y", "sed -i '1,3p' x", 'fd log -x rm', 'fd -tf log -X rm',
                        'git branch -D main', 'git branch new', 'git branch -m a b', 'git remote add x https://example.test', 'git remote -v remove x', 'git diff --output=x',
                        'git --git-dir status commit', 'git -C log push', 'git grep -Ovi x', 'git grep -nOrm x', 'tree -RL 1 -H .', 'bat cache --clear', 'rg --pre ./run x', 'rg -e wake src', 'tree -o x', 'less -o x y', './ls', '/tmp/cat x',
                        "ls 'open", 'ls {a,b}', '(ls)', 'ls | xargs rm', 'ls && rm x', 'test -f x && make')
        looks = (('ls', 'Listed .'), ('ls a b 2>/dev/null', 'Listed a, b'), ('ls -la a 2>&1 | head -5', 'Listed a'), ('cat a # rm x', 'Read a'), ("sed -n '1,80p' a.py", 'Read a.py'),
                              ("sed -n '/^def x/,/^}/p;9p' a.py", 'Read a.py'), ("find . -name '*.py' | sort", 'Searched for files named "*.py"'), ('rg "a\\.b$" src | sort -u | wc -l', 'Searched for "a\\.b$" in src'),
                              ('git -C /srv/work log --oneline', 'Looked at git -C . log --oneline'), ('git branch -a', 'Looked at git branch -a'), ('git branch --merged main', 'Looked at git branch --merged main'),
                              ('git remote -v', 'Looked at git remote -v'), ('/usr/bin/cat a', 'Read a'), ('ls \\\n  a', 'Listed a'))
        want = [(c, 'Ran ' + c.split('\n')[0] + (' …' if '\n' in c else '')) for c in acts] + list(looks)
        self.send(page, *[r for c, _ in want for r in [self.say('and'), *self.call('Bash', {'command': c}, 'x')]])
        got = [' '.join(x[:2]) for x in self.lines(page)]
        assert len(got) == len(want) and not [(w, g) for w, g in zip(want, got) if w[1] != g], [(w, g) for w, g in zip(want, got) if w[1] != g]

    def test_a_result_without_output_is_not_empty(self):
        page = self.open()
        self.send(page, *self.call('mcp__disk__save', {'id': 1}, {'success': False, 'message': 'disk is full'}), self.say('and'),
                  *self.call('mcp__notes__list', {}, {'success': True, 'entries': ['a', 'b'], 'message': '2 notes'}), self.say('and'),
                  *self.call('mcp__notes__drop', {}, {'success': True, 'output': ''}), self.say('and'),
                  *self.call('mcp__notes__count', {}, {'a': 1, 'failed': 0, 'due': None, 'id': 9}), self.say('and'),
                  *self.call('mcp__notes__find', {}, '{"id": 12345678901234567890, "title": "Far"}'), self.say('and'),
                  *self.call('mcp__notes__sync', {}, {'success': True}), self.say('and'),
                  *self.call('ToolSearch', {'query': 'select:WebFetch'}, [{'type': 'tool_reference', 'tool_name': 'WebFetch'}, {'type': 'resource', 'resource': {}}]))
        assert [x[1:] for x in self.lines(page)] == [['id 1', 'disk is full'], ['2 notes'], [], ['43 B'], ['#' + '12345678901234567890 Far'], [], ['select:WebFetch', 'WebFetch']], self.lines(page)
        for i in range(7):
            page.locator('.ov-th').nth(i).click()
        inside = page.locator('.ov-tb').all_inner_texts()
        assert 'empty' not in inside[0] and '"message":"disk is full"' in inside[0].replace('": "', '":"'), inside[0]
        assert 'a, b' in inside[1] and '2 notes' in inside[1] and 'empty' not in inside[1], inside[1]
        assert 'WebFetch\n[resource]' in inside[6] and 'empty' not in inside[6], inside[6]
        assert 'success' in inside[5] and 'empty' not in inside[5], inside[5]
        assert 'empty' in inside[2] and '12345678901234567890' in inside[4], (inside[2], inside[4])
        assert page.locator('.ov-tb').nth(3).locator('dt').all_inner_texts() == ['a', 'failed', 'id'] and '1 empty: due' in inside[3], inside[3]

    def test_what_is_beside_an_error_or_an_output_is_shown(self):
        page = self.open()
        self.send(page, *self.call('mcp__notes__add', {}, {'success': False, 'output': '', 'reason': 'quota'}), self.say('and'),
                  *self.call('mcp__notes__get', {}, {'error': 'no such note', 'details': 'dropped in May'}), self.say('and'),
                  *self.call('Bash', {'command': 'make'}, {'exit_code': 0, 'output': 'ok', 'warning': 'old compiler'}))
        assert [x[-1] for x in self.lines(page)] == ['quota', 'no such note', 'ok'], self.lines(page)
        for i in range(3):
            page.locator('.ov-th').nth(i).click()
        inside = page.locator('.ov-tb').all_inner_texts()
        assert 'dropped in May' in inside[1] and 'old compiler' in inside[2], inside

    def test_long_runs_of_spaces_do_not_hold_up_the_page(self):
        page = self.open()
        self.send(page, *[r for i in range(3) for r in self.call('Read', {'file_path': '/srv/work/%d' % i}, 'a' + ' ' * 200000 + 'b')], self.say('x' + '\n' * 100000 + '}'))
        # With /\s+$/ one of these results takes minutes. The limit is wide because the machine can be busy.
        page.evaluate('(m) => { const t = performance.now(); stream.onmessage(m); window.took = performance.now() - t; }',
                      {'lastEventId': 'e:900', 'data': json.dumps(dict(timestamp='2026-12-01T10:01:00Z', **self.say('Next')))})
        page.wait_for_function("document.body.textContent.includes('Next')")
        assert page.evaluate('() => window.took') < 4000

    def test_every_call_without_an_answer_is_running(self):
        page = self.open()
        calls = [self.call('Bash', {'command': 'sleep %d' % i}) for i in range(3)]
        self.send(page, *[r for c in calls for r in c])
        assert [x[-1] for x in self.lines(page)] == ['running'] * 3 and page.locator('.ov-tick.go').count() == 3
        self.send(page, self.result('c3', 'done'))
        assert [x[-1] for x in self.lines(page)] == ['running', 'running', 'done'] and page.locator('.ov-tick.go').count() == 2
        self.send(page, self.result('c1', 'done'), self.result('c2', 'done'), self.say('All done'))
        assert page.locator('.going').count() == 0

    def test_what_is_left_out_of_html_is_said(self):
        page = self.open()
        lost = '<script>steal()</script><p onclick="go()">hello</p><img src=x>'
        table = '<table><tr><th>Name</th><td>Price</td></tr></table><h1>Head</h1><div class="a">one</div><div>two</div>'
        self.send(page, *self.call('mcp__x__write', {'html': lost, 'table': table}, 'ok'))
        page.locator('.ov-th').click()
        text = page.locator('.ov-tb').inner_text()
        assert '3 parts of this HTML are left out' in text and text.count('left out') == 1 and 'steal' not in text, text
        assert re.search(r'Name\s+Price\s+Head\s+one\s+two', text), text
        page.locator('.ov-tb summary').click()
        # The browser lays the opened source out a moment after the click.
        page.wait_for_function('t => document.querySelector(".ov-tb").innerText.includes(t)', arg=lost)
        assert page.locator('.log :is(img,script,[onclick])').count() == 0

    def test_a_failed_call_in_a_shared_line_is_said(self):
        page = self.open()
        self.send(page, *self.call('Edit', {'file_path': '/srv/work/a.py', 'old_string': 'x', 'new_string': 'y'}, 'ok'),
                  *self.call('Edit', {'file_path': '/srv/work/b.py', 'old_string': 'x', 'new_string': 'y'}, 'no match', True))
        assert self.lines(page) == [['Edited 2 files', 'a.py, b.py', '+1 −1', '1 failed']], self.lines(page)


if __name__ == '__main__':
    unittest.main()

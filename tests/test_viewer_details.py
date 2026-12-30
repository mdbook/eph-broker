"""The Details panel: what a session's own records say about it (client, directory, page)."""
import json
import os
import re
from pathlib import Path
from unittest.mock import patch

from viewer import auth
from viewer.clients import details
from viewer.clients.agentdir import Client
from viewer.clients.tail import Follower
from viewer.directory import DETAILS_S, LISTS_BYTES, Directory, Refused, context_windows, session_details
from viewer_support import ONE_SIDED, KEY, BrowserTest, ViewerTest, shot

AT = '2026-12-29T22:%02d:00.000Z'
SECRET = 'glpat-' + 'a1B2c3D4e5F6g7H8i9J0'


def user(minute, content, **more):
    return dict(type='user', timestamp=AT % minute, cwd='/work/search', gitBranch='fix/warm', permissionMode='acceptEdits',
                message=dict(role='user', content=content), **more)


def called(minute, call, name, **given):
    return dict(type='assistant', timestamp=AT % minute, cwd='/work/search', effort='high',
                message=dict(role='assistant', content=[dict(type='tool_use', id=call, name=name, input=given)]))


def answered(minute, call, result, error=False):
    return user(minute, [dict(type='tool_result', tool_use_id=call, content='x', is_error=error)], toolUseResult=result)


def notice(task, status):
    return '<task-notification>\n<task-id>%s</task-id>\n<status>%s</status>\n<summary>s</summary>\n<result>All of it read.</result>\n</task-notification>' % (task, status)


def seen(*records):
    found = details.Details()
    for record in records:
        found.see(json.dumps(record).encode())
    return found


NOW = details.stamp(AT % 30)


class Collect(ViewerTest):
    def test_a_claude_code_session(self):
        out = self.tmp_path / 'out'
        out.write_text('ready on port 5173\n')
        report = seen(
            user(0, 'Warm the index'),
            called(1, 't1', 'Bash', command='make serve', run_in_background=True),
            answered(1, 't1', dict(stdout='', backgroundTaskId='b1', backgroundOutputPath=str(out))),
            called(2, 't2', 'Edit', file_path='/work/search/src/warm.py'),
            answered(2, 't2', dict(filePath='/work/search/src/warm.py', structuredPatch=[
                dict(oldStart=4, oldLines=1, newStart=4, newLines=2, lines=[' a', '-b', '+c', '+d'])])),
            answered(3, 't3', dict(type='create', filePath='/elsewhere/new.md', content='one\ntwo', structuredPatch=[])),
            answered(4, 't4', dict(stdout='', bashEditDiff=dict(files=[dict(filePath='/work/search/src/warm.py', hunks=[
                dict(newStart=9, lines=['-e'])])]))),
            dict(type='system', subtype='turn_duration', timestamp=AT % 5, durationMs=61000),
            dict(type='system', subtype='turn_duration', timestamp=AT % 6, durationMs=59000),
            dict(type='cost-state', totalCostUSD=1.918),
            dict(type='pr-link', prNumber=12, prUrl='https://example.com/merge/12'),
        ).report(now=NOW)
        assert (report['work_s'], report['effort'], report['mode'], report['branch']) == (120, 'high', 'Accept edits', 'fix/warm')
        assert report['cost'] == dict(usd=1.92, age=24 * 60) and report['request']['label'] == '#12'
        assert [(f['path'], f['plus'], f['minus']) for f in report['files']] == [('src/warm.py', 2, 2), ('/elsewhere/new.md', 2, 0)]
        assert report['files'][0]['diff'] == '@@ line 4\n a\n-b\n+c\n+d\n@@ line 9\n-e'
        assert report['jobs'] == [dict(cmd='make serve', out='ready on port 5173\n', running=True, failed=False, ran=29 * 60)]
        assert 'model' in report and report['limits'] == [] and report['memory'] is None

    def test_tasks_end_with_their_notification_and_never_with_words_that_look_like_one(self):
        start = [called(1, 't1', 'Bash', command='make'), answered(1, 't1', dict(backgroundTaskId='b1', backgroundOutputPath='/no/such')),
                 called(1, 'h1', 'Agent', description='Read the log'),
                 answered(1, 'h1', dict(status='async_launched', agentId='a1', resolvedModel='claude-haiku-5-5'))]
        state = lambda *more: [(j['running'], j['failed'], j['ran']) for j in seen(*start, *more).report(now=NOW)['jobs']]
        assert state() == [(True, False, 29 * 60)]
        typed = notice('b1', 'completed')
        assert state(user(3, typed)) == state(user(3, typed, origin=dict(kind='human'))) == [(True, False, 29 * 60)]
        origin = dict(kind='task-notification')
        assert state(user(3, typed, origin=origin)) == [(False, False, 120)]
        late = dict(type='attachment', timestamp=AT % 4, attachment=dict(type='queued_command', prompt=notice('b1', 'failed'), origin=origin))
        assert state(late) == [(False, True, 180)]
        assert state(user(3, '<task-id>b1</task-id><event>still going</event>', origin=origin)) == [(True, False, 29 * 60)]
        assert state(called(2, 't9', 'TaskStop', task_id='b1')) == [(False, False, 60)]
        helper = seen(*start, user(6, notice('a1', 'completed'), origin=origin)).report(now=NOW)['helpers'][0]
        assert helper == dict(name='Read the log', model='claude-haiku-5-5', said='All of it read.', running=False, failed=False, ran=300)

    def test_a_running_helper_says_its_last_words_and_a_waited_for_one_its_answer(self):
        transcript = self.tmp_path / 's.jsonl'
        folder = self.tmp_path / 's' / 'subagents'
        folder.mkdir(parents=True)
        said = lambda text: json.dumps(dict(type='assistant', message=dict(content=[dict(type='text', text=text)])))
        (folder / 'agent-a1.jsonl').write_text(said('First') + '\n' + said('Two searches stand out') + '\n{"type":"user"}\n{"cut')
        report = seen(called(1, 'h1', 'Agent', description='Read'), answered(1, 'h1', dict(status='async_launched', agentId='a1')),
                      called(2, 'h2', 'Agent', description='Check'),
                      answered(4, 'h2', dict(status='completed', agentId='a2', content=[dict(type='text', text='None would catch it')])),
                      called(5, 'h3', 'Agent', description='Out'), answered(5, 'h3', dict(status='async_launched', agentId='../../x')),
                      ).report(str(transcript), now=NOW)
        assert [(h['name'], h['running'], h['said']) for h in report['helpers']] == [
            ('Out', True, ''), ('Check', False, 'None would catch it'), ('Read', True, 'Two searches stand out')]

    def test_a_codex_session(self):
        line = lambda kind, payload, minute=1: dict(type=kind, timestamp=AT % minute, payload=payload)
        change = {'/work/a.py': dict(type='update', unified_diff='@@ -1 +1 @@\n-x\n+y'), '/work/b.py': dict(type='delete', content='gone')}
        limit = lambda used, minutes, left: dict(used_percent=used, window_minutes=minutes, resets_at=NOW + left)
        report = seen(
            line('session_meta', dict(cwd='/work', git=dict(branch='main'))),
            line('turn_context', dict(cwd='/work', model='gpt-6-sol', effort='medium', approval_policy='on-request')),
            line('event_msg', dict(type='patch_apply_end', call_id='c1', success=True, changes=change)),
            line('event_msg', dict(type='item_completed', item=dict(type='FileChange', id='c1', changes=change))),
            line('event_msg', dict(type='patch_apply_end', call_id='c2', success=False, changes=change)),
            line('event_msg', dict(type='token_count', info=None, rate_limits=dict(primary=limit(42.4, 300, 3600), secondary=limit(61, 10080, -5)))),
            line('event_msg', dict(type='task_complete', duration_ms=4000)),
        ).report(now=NOW)
        assert (report['model'], report['effort'], report['mode'], report['branch'], report['work_s']) == ('gpt-6-sol', 'medium', 'Ask when needed', 'main', 4)
        assert report['limits'] == [dict(minutes=300, used=42, resets_in=3600)]   # the other one has started over since
        assert {f['path']: (f['plus'], f['minus']) for f in report['files']} == {'a.py': (1, 1), 'b.py': (0, 1)}

    def test_odd_records_cost_only_themselves(self):
        found = details.Details()
        for raw in (b'', b'[]', b'{"type":"user","message":7}', b'{"type":"pr-link"}', b'{"type":"cost-state","totalCostUSD":"x"}',
                    b'{"type":"assistant","message":{"content":[{"type":"tool_use","name":"Agent"}]}}',
                    b'{"type":"user","message":{"content":[]},"toolUseResult":{"bashEditDiff":{"files":[1]}}}',
                    b'{"payload":{"type":"patch_apply_end","changes":{"a":3}}}', b'[' * 100000):
            found.see(raw)
        assert found.report()['files'] == []

    def test_long_edits_keep_the_newest_part_and_the_report_fits_one_request(self):
        edit = lambda path, text: answered(1, 'x', dict(filePath=path, structuredPatch=[dict(newStart=1, lines=['+' + text])]))
        report = seen(edit('/a', 'old ' * 2500), edit('/a', 'new ' * 2500)).report()
        assert report['files'][0]['cut'] and 'new' in report['files'][0]['diff'] and 'old' not in report['files'][0]['diff']
        assert report['files'][0]['plus'] == 2
        full = seen(*(edit('/f%d' % n, chr(0x4e2d) * 9000) for n in range(230))).report(skills=[dict(name='s' * 100, note='n' * 160)] * 400)
        assert len(full['files']) == details.FILES and full['files'][-1] == dict(path='/f30', plus=1, minus=0, cut=True, diff='')
        assert len(json.dumps(full)) < LISTS_BYTES

    def test_a_report_of_other_scripts_fits_too_and_loses_its_oldest_words_first(self):
        records, box = [], chr(0x2500)
        for n in range(40):
            out = self.tmp_path / ('out%d' % n)
            out.write_text((box * 60 + '\n') * 60)
            minute = n + 10
            records += [called(minute, 't%d' % n, 'Bash', command='make %d' % n),
                        answered(minute, 't%d' % n, dict(backgroundTaskId='b%d' % n, backgroundOutputPath=str(out))),
                        called(minute, 'h%d' % n, 'Agent', description='Read %d' % n),
                        answered(minute, 'h%d' % n, dict(status='completed', content=[dict(type='text', text=box * 1200)]))]
        records += [answered(55, 'x', dict(filePath='/f%d' % n, structuredPatch=[dict(newStart=1, lines=['+' + box * 900])])) for n in range(200)]
        found, rows = seen(*records), lambda count, size: [dict(name='n', note=box * size) for _ in range(count)]
        report = found.report()
        assert details.REPORT_BYTES * .9 < len(json.dumps(report)) <= details.REPORT_BYTES
        assert not any(f['diff'] for f in report['files']) and all(f['cut'] for f in report['files'])
        for key, field in (('jobs', 'out'), ('helpers', 'said')):   # newest first
            kept = [bool(row[field]) for row in report[key]]
            assert len(kept) == 40 and kept[0] and not kept[-1] and kept == sorted(kept, reverse=True), kept
        report = found.report(skills=rows(80, 160), notes=rows(200, 300))   # too much even without them
        assert len(json.dumps(report)) <= details.REPORT_BYTES and len(report['jobs']) == len(report['helpers']) == 40

    def test_a_secret_across_the_cut_is_not_shown(self):
        out = self.tmp_path / 'out'
        value = 'q7' * 40
        for size, cut in (('OUT_BYTES', 60), ('OUT_CHARS', 30)):
            with patch.object(details, size, cut):
                out.write_text('start\n' + 'TOKEN=' + value + '\nready\n')
                shown = details.output(str(out))
                assert shown.endswith('ready\n') and 'q7' not in shown, (size, shown)
                out.write_text('TOKEN=' + value)   # no line begins in what is read
                assert 'q7' not in details.output(str(out)), size
        dashes = '-' * 5
        key = '%sBEGIN %s%s\n%s\n' % (dashes, 'PRIVATE ' + 'KEY', dashes, '\n'.join(['q7' * 32] * 50))
        out.write_text('start\n' + key)   # its first line lies before the part that is shown
        assert len(key) > details.OUT_CHARS and 'q7' not in details.output(str(out))

    def test_output_is_only_read_from_plain_files_of_this_account(self):
        real, link = self.tmp_path / 'real', self.tmp_path / 'link'
        real.write_text('ab\ncd\nef')
        link.symlink_to(real)
        os.mkfifo(self.tmp_path / 'pipe')
        assert details.tail_of(str(real), 5) == 'ef' and details.tail_of(str(real), 4, first=True) == 'ab\nc'
        for other in (str(link), str(self.tmp_path / 'pipe'), str(self.tmp_path), '/no/such', None, 'a\0b'):
            assert details.tail_of(other, 3) == ''
        with patch('viewer.clients.details.os.geteuid', return_value=os.geteuid() + 1):
            assert details.tail_of(str(real), 3) == ''

    def test_memory_notes(self):
        (self.tmp_path / 'MEMORY.md').write_text('- index')
        (self.tmp_path / 'a.md').write_text('---\nname: phones-first\ndescription: "Check at phone width"\nmetadata:\n  type: feedback\n---\n\nLong text')
        (self.tmp_path / 'b.md').write_text('# Repo layout\nTests sit next to the code')
        (self.tmp_path / 'c.txt').write_text('no')
        assert details.memory(str(self.tmp_path)) == [dict(name='phones-first', note='Check at phone width'), dict(name='b', note='Repo layout')]
        assert details.memory(str(self.tmp_path / 'none')) == []

    def test_a_long_session_says_that_its_middle_was_not_read_and_counts_nothing_twice(self):
        turn = json.dumps(dict(type='system', subtype='turn_duration', durationMs=1000)) + '\n'
        path = self.tmp_path / 's.jsonl'
        path.write_text(turn * 100)
        for read, backfill, turns, partial in ((1 << 20, 8 << 20, 100, False), (1 << 20, len(turn) * 50, 98, False), (len(turn) * 10, len(turn) * 50, 59, True)):
            with patch('viewer.clients.tail.READ_BYTES', read), patch('viewer.clients.tail.BACKFILL_BYTES', backfill):
                follower = Follower(str(path), 'claude-code')
                for _ in range(20):
                    follower.poll()
                assert abs(follower.details.report()['work_s'] - turns) <= 1 and follower.details.partial is partial
                follower.close()


class Route(ViewerTest):
    def agent(self, environ=None):
        self.now = 100
        with patch.dict(os.environ, environ or {}):
            directory = Directory(KEY, self.tmp_path / 'server', clock=lambda: self.now)
        client = Client(self.tmp_path / 'demo.json', transport=directory.request, clock=lambda: self.now * 10 ** 9)
        client.call('enroll', dict(name='demo', token=auth.mint(KEY, 'demo', clock=lambda: 100)))
        client.state['steer_dir'] = str(self.tmp_path / 'steer')
        client.call('register', dict(name='demo', kind='claude-code', caps=['tail'], ttl=30))
        client.call('beat', {'status': 'busy'})
        return directory, client

    def test_only_an_open_panel_makes_the_client_look(self):
        directory, client = self.agent()
        assert directory.snapshot()[0]['can_detail'] and 'want_details' not in client.call('beat')
        assert directory.details('demo') == dict(ok=True, ready=False, details=None)
        assert client.call('beat')['want_details']
        client.call('details', seen(user(0, 'x')).report())
        assert 'want_details' not in client.call('beat')
        got = directory.details('demo')
        assert got['ready'] and got['details']['folder'] == '/work/search' and 'memory' not in got['details']
        assert not {'details', 'want_details'} & set(directory.snapshot()[0])
        self.now += DETAILS_S
        assert not directory.details('demo')['ready'] and directory.details('demo')['details'] and client.call('beat')['want_details']

    def test_an_agent_from_before_offers_nothing(self):
        directory, client = self.agent()
        directory.entries['demo']['box'] = ['lists']
        assert not directory.snapshot()[0]['can_detail']
        for name in ('demo', 'nobody'):
            with self.assertRaises(Refused):
                directory.details(name)

    def test_every_text_is_masked_and_every_field_checked(self):
        secret = 'token ' + SECRET
        ran = dict(running=True, ran=5)
        report = dict(folder=secret, branch=secret, helpers=[dict(name=secret, said=secret, **ran)], jobs=[dict(cmd=secret, out=secret, **ran)],
                      files=[dict(path=secret, plus=1, minus=0, diff='+' + secret)], skills=[dict(name='a', note=secret)],
                      memory=[dict(name=secret, note=secret)], request=dict(label=secret, url='https://example.com/' + SECRET), surprise=secret)
        clean = session_details(report)
        assert SECRET not in json.dumps(clean) and 'surprise' not in clean and clean['jobs'][0]['ran'] == 5
        assert 'request' not in session_details(dict(request=dict(label='x', url='javascript:alert(1)')))
        assert session_details(dict(work_s='x', cost=dict(usd='x'), files=[{}]))['files'] == [dict(path='', plus=0, minus=0, cut=False, diff='')]
        for bad in (dict(files=7), dict(jobs=[1]), dict(limits=[{}] * 5)):
            with self.assertRaises(Refused):
                session_details(bad)

    def test_a_context_window_for_models_whose_transcript_names_none(self):
        assert context_windows('claude-opus-*=1000000, *=200000,') == [('claude-opus-*', 1000000), ('*', 200000)]
        for bad in ('x', 'x=', '=5', 'x=0', 'x=1k'):
            with self.assertRaises(ValueError):
                context_windows(bad)
        directory, client = self.agent({'AGENTDIR_CONTEXT_WINDOWS': 'claude-opus-*=1000000'})
        epoch = client.call('events', dict(epoch=None, source='s', start=0, lines=[]))['epoch']
        said = lambda model: json.dumps(dict(type='assistant', timestamp=AT % 1, message=dict(model=model, usage=dict(input_tokens=5), content=[])))
        for n, (model, window) in enumerate((('claude-opus-5-6', 1000000), ('claude-haiku-5-5', None))):
            client.call('events', dict(epoch=epoch, source='s', start=n, lines=[said(model)]))
            assert directory.snapshot()[0]['context']['window'] == window


REPORT = dict(
    partial=False, model=None, effort='high', mode='Ask first', folder='~/src/search', branch='fix/warm', work_s=1440,
    cost=dict(usd=1.92, age=600), request=dict(label='#12', url='https://example.com/merge/12'),
    limits=[dict(minutes=300, used=42, resets_in=7200), dict(minutes=10080, used=85, resets_in=200000)],
    helpers=[dict(name='Read the slow queries', model='claude-haiku-5-5', said='Two searches stand out.', running=True, failed=False, ran=48)],
    jobs=[dict(cmd='make serve', out='ready on http://127.0.0.1:5173\n', running=True, failed=False, ran=2280)],
    files=[dict(path='src/search/warm.py', plus=3, minus=2, cut=True, diff='@@ line 4\n-pass\n+<b>x</b>'), dict(path='config.toml', plus=1, minus=1, cut=False, diff='-a\n+b')],
    skills=[dict(name='deploy-notes', note='Write the notes')])


class Page(BrowserTest):
    def open(self, width=1440, answers=None, **agent):
        import dash
        css = re.search(r'<style>(.*?)</style>', dash.PAGE, re.S).group(1)
        script = (Path(__file__).parent.parent / 'viewer' / 'ui.js').read_text()
        self.agent = dict({'name': 'kestrel', 'kind': 'claude-code', 'status': 'idle', 'age': 4, 'can_tail': True, 'can_steer_pull': True, 'can_detail': True,
                           'steer_messages': [], 'context': dict(model='claude-opus-5-6', used=124000, window=200000, age=3)}, **agent)
        self.answers, self.asked = answers or [(200, dict(ok=True, ready=True, details=REPORT))], 0

        self.commands, self.command_answer = [], (200, dict(ok=True, state='asked'))

        def answer(route):
            path = route.request.url.split('?')[0].split('.test')[1]
            if path.endswith('/command'):
                self.commands.append(json.loads(route.request.post_data)['what'])
                return route.fulfill(status=self.command_answer[0], body=json.dumps(self.command_answer[1]), content_type='application/json')
            if path.endswith('/details'):
                self.asked += 1
                status, body = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
                return route.fulfill(status=status, body=json.dumps(body), content_type='application/json')
            body, kind = ((script, 'text/javascript') if path == '/ui.js' else
                          (json.dumps({'quick_replies': [], 'agents': [self.agent]}), 'application/json') if path.endswith('/api/agents') else
                          ('<!doctype html><meta name="viewport" content="width=device-width"><style>' + css + '</style><main></main>', 'text/html'))
            route.fulfill(body=body, content_type=kind)
        page = self.browser.new_page(viewport={'width': width, 'height': 900 if width > 720 else 844}, has_touch=width < 720)
        self.addCleanup(page.close)
        page.set_default_timeout(8000)
        page.add_init_script("""window.EventSource = class {
          constructor() { this.on = {}; window.stream = this; }
          addEventListener(kind, run) { this.on[kind] = run; }
          tell(kind, lastEventId, data = {}) { (kind === 'message' ? this.onmessage : this.on[kind]).call(this, {lastEventId, data: JSON.stringify(data)}); }
          close() {} };""")
        page.route('**/*', answer)
        page.goto('http://view.example.test/#kestrel')
        page.evaluate("""async () => { (await import('/ui.js')).mount(document.querySelector('main'), {canAct: true}); }""")
        page.wait_for_selector('.ov-msg')
        return page

    def tab(self, page, name):
        page.get_by_role('tab', name=name).click()
        return page.locator('.ov-db').inner_text()

    def test_the_four_tabs(self):
        page = self.open()
        assert page.locator('.ov-stats').inner_text().split() == ['opus', '5.6,', '62%'] and not self.asked
        page.locator('.ov-stats').click()
        page.get_by_text('Working time').wait_for()
        text = page.locator('.ov-db').inner_text()
        for words in ('124k of 200k used', 'opus 5.6', 'high', 'Ask first', '24 min', '$1.92, 10m ago', '+4 −3', '~/src/search', 'fix/warm',
                      '42% used, resets in 2 h', 'This week'):
            assert words in text, words
        assert page.get_by_role('link', name='#12').get_attribute('href') == 'https://example.com/merge/12'
        shot(page, 'details-session-wide.png')
        assert '2 files on fix/warm' in self.tab(page, 'Changes')
        row = page.get_by_role('button', name='src/search/warm.py')
        row.click()
        assert row.get_attribute('aria-expanded') == 'true' and page.evaluate("document.activeElement.dataset.k") == 'fsrc/search/warm.py'
        assert page.locator('.ov-db .ov-add').inner_text() == '+<b>x</b>' and 'not shown' in page.locator('.ov-db pre').inner_text()
        page.get_by_role('button', name='Ask about this file').click()
        assert page.locator('.ov-msg').input_value() == '@src/search/warm.py ' and page.locator('.ov-det').is_visible()
        text = self.tab(page, 'Running')
        assert 'haiku 5.5, running for 48s' in text and 'make serve' in text and 'running for 38 min' in text and 'ready on' in text
        page.get_by_role('button', name='Read the slow queries').click()
        assert page.get_by_text('Two searches stand out.').is_visible()
        assert 'deploy-notes' in self.tab(page, 'Memory')
        page.get_by_role('button', name='Memory', exact=True).last.click()
        assert 'does not share its memory' in page.locator('.ov-db').inner_text()

    def test_compact_and_clear(self):
        for width in (1440, 390):
            with self.subTest(width):
                page = self.open(width, can_command=['compact', 'clear'])
                page.locator('.ov-stats' if width > 720 else '.ov-cx').click()
                compact, clear = page.get_by_role('button', name='Compact'), page.get_by_role('button', name='Clear…')
                compact.wait_for()
                shot(page, 'details-commands-%d.png' % width)
                clear.click()
                box = page.locator('dialog[open]')
                assert 'Clear kestrel?' in box.inner_text() and page.evaluate('document.activeElement.textContent') == 'Cancel'
                shot(page, 'details-clear-%d.png' % width)
                page.keyboard.press('Enter')
                page.wait_for_function("!document.querySelector('dialog')")
                assert self.commands == []
                self.command_answer = (409, dict(ok=False, error='a message still waits for it'))
                compact.click()
                page.get_by_text('Not done: a message still waits for it.').wait_for()
                self.command_answer = (200, dict(ok=True, state='asked'))
                clear.click()
                page.locator('dialog[open]').get_by_role('button', name='Clear', exact=True).click()
                page.get_by_role('button', name='Clearing…').wait_for()
                assert compact.is_disabled() and self.commands == ['compact', 'clear']
                self.agent['command'] = dict(what='clear', state='failed', note='there is unsent text in its prompt')
                page.get_by_text('Not done: there is unsent text in its prompt.').wait_for()
                self.agent['command'] = dict(what='clear', state='sent', note='its pane did not show whether it was taken')
                page.get_by_text('Sent, but its pane did not show whether it was taken.').wait_for()
                assert compact.is_enabled()
                self.agent['status'] = 'busy'
                page.wait_for_function("[...document.querySelectorAll('.ov-db .ov-btns button')].every((b) => b.disabled)")
                assert page.evaluate('document.documentElement.scrollWidth') == width
        page = self.open()
        page.locator('.ov-stats').click()
        page.get_by_text('Working time').wait_for()
        assert page.get_by_role('button', name='Compact').count() == 0

    def test_keys_and_focus(self):
        page = self.open()
        page.locator('body').press('d')
        page.locator('.ov-det').wait_for()
        assert page.evaluate("document.activeElement.textContent") == 'Session'
        page.keyboard.press('ArrowRight')
        assert page.evaluate("document.activeElement.getAttribute('aria-selected') + document.activeElement.textContent").startswith('trueChanges')
        page.keyboard.press('Escape')
        assert page.locator('.ov-det').is_hidden()
        page.locator('.ov-stats').click()
        page.keyboard.press('Escape')
        assert page.evaluate("document.activeElement.classList.contains('ov-stats')")
        page.locator('.ov-msg').click()
        page.keyboard.press('d')
        assert page.locator('.ov-msg').input_value() == 'd' and page.locator('.ov-det').is_hidden()

    def test_it_waits_for_the_client_and_stops_asking_when_closed(self):
        page = self.open(answers=[(200, dict(ok=True, ready=False, details=None)), (200, dict(ok=True, ready=True, details=REPORT))])
        page.locator('.ov-stats').click()
        assert page.locator('.ov-db').inner_text() == 'Loading…'
        page.get_by_text('Working time').wait_for()
        page.get_by_role('button', name='Close details').click()
        asked = self.asked
        page.wait_for_timeout(5600)
        assert asked == self.asked == 2

    def test_a_silent_reporter_is_said_beside_and_in_the_transcript(self):
        page = self.open(answers=[(200, dict(ok=True, ready=False, details=None))])
        page.locator('.ov-stats').click()
        silent = 'kestrel has not answered yet. The reporter that runs beside it may have stopped.'
        assert page.locator('.ov-db').inner_text() == page.locator('.log .ov-empty').inner_text() == 'Loading…'
        page.wait_for_function('(t) => [".ov-db", ".log .ov-empty"].every((q) => document.querySelector(q).innerText === t)', arg=silent, timeout=7500)
        shot(page, 'details-silent.png')
        page.evaluate("stream.tell('cursor', '')")   # what the directory sends while it has no transcript at all
        page.wait_for_timeout(100)
        assert page.locator('.log .ov-empty').inner_text() == silent
        page.evaluate("stream.tell('cursor', 'e:0')")
        page.get_by_text('Nothing said yet.').wait_for()
        self.answers = [(200, dict(ok=True, ready=True, details=REPORT))]
        page.get_by_text('Working time').wait_for(timeout=3000)   # it keeps asking every second

    def test_no_border_on_one_side_of_something_rounded(self):
        for width in (1440, 390):
            page = self.open(width)
            page.evaluate("""() => { stream.tell('message', 'e:1', {type: 'assistant', message: {content: [{type: 'tool_use', id: 't', name: 'Bash', input: {command: 'make'}}]}});
              stream.tell('message', 'e:2', {type: 'user', message: {content: [{type: 'tool_result', tool_use_id: 't', is_error: true, content: 'Exit code 2'}]}}); }""")
            page.locator('.ov-tally').first.wait_for()
            page.locator('.ov-tally button').first.click()
            page.locator('.ov-term.failed').wait_for()
            assert page.evaluate(ONE_SIDED) == []
            page.locator('.ov-stats' if width > 720 else '.ov-cx').click()
            page.get_by_text('Working time').wait_for()
            for name in ('Session', 'Changes', 'Running', 'Memory'):
                self.tab(page, name)
                assert page.evaluate(ONE_SIDED) == [], name

    def test_a_refusal_is_said(self):
        page = self.open(answers=[(403, dict(error='this agent does not offer details'))])
        page.locator('.ov-stats').click()
        page.get_by_text('Could not load this: this agent does not offer details').wait_for()

    def test_an_agent_from_before_keeps_the_menu(self):
        page = self.open(can_detail=False)
        assert page.get_by_role('button', name='Changed files').count() == 0
        page.locator('.ov-stats').click()
        assert page.locator('.ov-stats').get_attribute('aria-expanded') == 'true' and page.locator('.ov-det').is_hidden()
        page.keyboard.press('Escape')
        page.locator('body').press('d')
        assert page.locator('.ov-det').is_hidden() and not self.asked

    def test_phone(self):
        page = self.open(390)
        page.locator('.ov-cx').click()
        page.get_by_text('Working time').wait_for()
        box = page.locator('.ov-det').bounding_box()
        assert box['x'] <= 1 and box['width'] >= 388   # the card's own border
        assert page.evaluate('document.documentElement.scrollWidth') == 390
        shot(page, 'details-session-phone.png')
        self.tab(page, 'Changes')
        page.get_by_role('button', name='config.toml').click()
        page.get_by_role('button', name='Ask about this file').click()
        assert page.locator('.ov-det').is_hidden() and page.locator('.ov-msg').input_value() == '@config.toml '
        page.get_by_role('button', name='More actions').click()
        page.get_by_role('menuitem', name='Running').click()
        assert 'make serve' in page.locator('.ov-db').inner_text()

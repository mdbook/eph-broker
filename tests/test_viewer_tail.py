"""Signed push, bounded replay, file following and shared renderer contracts."""
import base64
import io
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import unittest
from collections import deque
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from viewer import assets, auth, steer, transcripts, wake
from viewer.clients.agentdir import APIError, Client
from viewer.clients.tail import Follower, Newest, NewestCodex, Pusher, follow
from viewer.directory import Directory, Refused
from viewer.server import handler
from viewer_support import KEY, ViewerTest
from test_viewer_ui import request


def message(text):
    return json.dumps(dict(type='assistant', message={'content': text}))


class Tail(ViewerTest):
    def client(self, kind='claude-code', caps=None):
        self.now = 100
        self.directory = Directory(KEY, self.tmp_path, clock=lambda: self.now)
        client = Client(self.tmp_path / 'demo.json', transport=self.directory.request,
                        clock=lambda: int(self.now * 1000000000))
        from viewer import auth
        client.call('enroll', dict(name='demo', token=auth.mint(KEY, 'demo', clock=lambda: self.now)))
        client.call('register', dict(name='demo', kind=kind, caps=['tail'] if caps is None else caps, ttl=30))
        return client

    def pump(self, pusher, times=1):
        for _ in range(times):
            self.now += 1
            pusher.step()

    def test_follow_partial_rotate_truncate_and_bounds(self):
        path = self.tmp_path / 'session.jsonl'
        path.write_text(message('first') + '\n' + message('partial')[:20])
        follower = Follower(path, 'claude-code', lines=2)
        self.addCleanup(follower.close)
        assert follower.poll() == 1
        with path.open('a') as out:
            out.write(message('partial')[20:] + '\n' + message('third') + '\n')
        assert follower.poll() == 2
        assert len(follower.lines) == 2 and 'partial' in follower.lines[0][1]
        old_source = follower.source
        path.rename(self.tmp_path / 'old.jsonl')
        assert follower.poll() == 0  # rotation's missing-path window
        path.write_text(message('rotated') + '\n')
        assert follower.poll() == 1 and follower.source != old_source
        assert len(follower.lines) == 1 and 'rotated' in follower.lines[0][1]
        old_source = follower.source
        path.write_text(message('x') + '\n')
        assert follower.poll() == 1 and follower.source != old_source
        assert '"x"' in follower.lines[0][1]

    def test_follow_newest_session_in_directory(self):
        root = self.tmp_path / 'sessions'
        follower = Follower(Newest(str(root)), 'claude-code')
        self.addCleanup(follower.close)
        assert follower.poll() == 0  # the harness has not created the directory yet
        root.mkdir()
        assert follower.poll() == 0

        def write(name, text, mtime):
            (root / name).write_text(message(text) + '\n')
            os.utime(str(root / name), (mtime, mtime))
        write('a.jsonl', 'first', 1000)
        write('notes.txt', 'ignored', 9000)
        (root / 'sub.jsonl').mkdir()
        (root / 'link.jsonl').symlink_to(root / 'notes.txt')
        assert follower.poll() == 1 and 'first' in follower.lines[0][1]
        source = follower.source
        write('b.jsonl', 'second', 1002)
        assert follower.poll() == 0 and follower.source == source  # two live files do not flap
        os.utime(str(root / 'b.jsonl'), (1010, 1010))
        assert follower.poll() == 1 and follower.source != source
        assert len(follower.lines) == 1 and 'second' in follower.lines[0][1]
        (root / 'b.jsonl').unlink()
        assert follower.poll() == 1 and 'first' in follower.lines[0][1]

    def test_unreadable_session_does_not_hide_the_others(self):
        good, bad = self.tmp_path / 'good.jsonl', self.tmp_path / 'bad.jsonl'
        good.write_text(message('first') + '\n')
        bad.write_text(message('secret') + '\n')
        os.utime(str(good), (1000, 1000))
        real = os.open

        def refuse(path, *args, **kwargs):
            if str(path) == str(bad):
                raise PermissionError(13, 'Permission denied')
            return real(path, *args, **kwargs)
        follower = Follower(Newest(str(self.tmp_path)), 'claude-code')
        self.addCleanup(follower.close)
        with patch('viewer.clients.tail.os.open', side_effect=refuse):
            assert follower.poll() == 1 and follower.path == str(good)
            with self.assertRaises(PermissionError):  # the one file the operator named still fails loudly
                Follower(str(bad), 'claude-code').poll()
        assert follower.poll() == 1 and follower.path == str(bad)  # readable again
        with patch('viewer.clients.tail.os.stat', side_effect=OSError(116, 'Stale file handle')):
            assert follower.poll() == 0 and len(follower.lines) == 1
        assert follower.poll() == 1

    def test_codex_skips_a_nested_exec_session(self):
        for name, mtime, source in (('main', 1000, 'cli'), ('nested', 2000, 'exec')):
            path = self.tmp_path / (name + '.jsonl')
            path.write_text(json.dumps(dict(type='session_meta', payload=dict(cwd='/srv/work', source=source))) + '\n')
            os.utime(str(path), (mtime, mtime))
        assert NewestCodex(str(self.tmp_path))() == str(self.tmp_path / 'main.jsonl')
        assert NewestCodex(str(self.tmp_path), skip=())() == str(self.tmp_path / 'nested.jsonl')
        (self.tmp_path / 'main.jsonl').unlink()
        now, said = [0], io.StringIO()
        find = NewestCodex(str(self.tmp_path), clock=lambda: now[0])
        with patch('sys.stderr', said):
            for _ in range(3):
                assert find() is None
                now[0] += 5
        assert said.getvalue().count('--skip-sources') == 1  # says why the transcript stays empty, once

    def test_codex_finds_its_own_newest_session(self):
        root, work, now = self.tmp_path / 'sessions', self.tmp_path / 'work', [0]
        work.mkdir()

        def write(name, mtime, cwd=work, source='cli', end='\n'):
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(dict(type='session_meta', payload=dict(cwd=str(cwd), source=source))) + end)
            os.utime(str(path), (mtime, mtime))
            return str(path)

        def look(find):
            now[0] += 5
            return find()
        find = NewestCodex(str(root), str(work), clock=lambda: now[0])
        assert look(find) is None  # no session yet
        first = write('2026/01/05/a.jsonl', 1000)
        assert find() is None and look(find) == first
        write('2026/01/06/other.jsonl', 2000, cwd=self.tmp_path)
        write('2026/01/06/sub.jsonl', 2000, source=dict(subagent='review'))
        starting = write('2026/01/06/b.jsonl', 2000, end='')
        (root / '2026/01/06/bad.jsonl').write_text('[]\n')
        assert look(find) == first
        assert write('2026/01/06/b.jsonl', 2000) == starting and find() == first
        assert look(find) == starting
        os.utime(first, (3000, 3000))  # an older session was resumed
        assert look(find) == first
        assert look(NewestCodex(str(root), clock=lambda: now[0])) == first

    def test_cli_picks_the_session_finder_by_kind(self):
        from viewer.clients import agentdir
        for kind, extra, finder in (('codex', ['--cwd', '/srv/work'], NewestCodex), ('claude-code', [], Newest)):
            self.client(kind)
            args = ['--state', str(self.tmp_path / 'demo.json'), 'tail', '--transcript-dir', '/srv/sessions']
            with patch('viewer.clients.tail.follow') as run:
                agentdir.main(args + extra)
            path = run.call_args[0][1]
            assert type(path) is finder and path.directory == '/srv/sessions'
            (self.tmp_path / 'demo.json').unlink()
        self.client('claude-code')
        with patch('viewer.clients.tail.follow') as run, self.assertRaises(SystemExit):
            agentdir.main(args + ['--cwd', '/srv/work'])
        assert not run.called

    def test_follow_large_lines_are_discarded_without_fragments(self):
        from viewer.clients.tail import READ_BYTES
        path = self.tmp_path / 'session.jsonl'
        path.write_bytes(b'x' * (READ_BYTES * 3) + b'\n' + message('safe').encode() + b'\n')
        follower = Follower(path, 'claude-code')
        self.addCleanup(follower.close)
        for _ in range(5):
            follower.poll()
        assert len(follower.lines) == 1 and 'safe' in follower.lines[0][1]

    def follow_rewrite(self, extra):
        path = self.tmp_path / 'session.jsonl'
        old = json.dumps(dict(type='response_item', payload=dict(
            type='function_call', call_id='old-call', name='exec_command',
            arguments=json.dumps({'cmd': 'echo old'})))) + '\n' + message('unfinished')[:20]
        path.write_text(old)
        follower = Follower(path, 'codex')
        self.addCleanup(follower.close)
        assert follower.poll() == 1
        assert follower.partial and list(follower.calls) == ['old-call']
        old_source, old_inode = follower.source, path.stat().st_ino
        replacement = (message('new') + '\n' + message('second')).ljust(len(old) - 1) + '\n' + extra
        path.write_text(replacement)
        assert path.stat().st_ino == old_inode
        assert path.stat().st_size == len(old) + len(extra)
        expected = ['new', 'second'] + (['third'] if extra else [])
        assert follower.poll() == len(expected)
        assert follower.source != old_source
        assert follower.sequence == len(expected)
        assert not follower.partial and not follower.discard and not follower.calls
        assert [n for n, _ in follower.lines] == list(range(len(expected)))
        assert [json.loads(line)['message']['content'] for _, line in follower.lines] == expected
        new_source = follower.source
        assert follower.poll() == 0 and follower.source == new_source
        with path.open('a') as out:
            out.write(message('appended') + '\n')
        assert follower.poll() == 1 and follower.source == new_source
        assert follower.lines[-1][0] == len(expected)
        assert json.loads(follower.lines[-1][1])['message']['content'] == 'appended'

    def test_follow_same_size_rewrite(self):
        self.follow_rewrite('')

    def test_follow_larger_rewrite(self):
        self.follow_rewrite(message('third') + '\n')

    def test_codex_interleaved_commands_render_once(self):
        calls = deque(maxlen=500)

        def project(typ, **payload):
            return transcripts.normalize(json.dumps(dict(type=typ, payload=payload)), 'codex', calls)

        cards = []
        for call in ('first', 'second'):
            line = project('response_item', type='function_call', call_id=call, name='exec_command',
                           arguments=json.dumps({'cmd': 'echo ' + call}))
            cards.append(json.loads(line)['message']['content'][0])
        for call in ('second', 'first'):
            assert project('event_msg', type='exec_command_end', call_id=call, command='echo ' + call,
                           aggregated_output=call, exit_code=0) is None
            line = project('response_item', type='function_call_output', call_id=call, output=call)
            result = json.loads(line)['message']['content'][0]
            assert result == dict(type='tool_result', tool_use_id=call, content=call)
        assert [card['id'] for card in cards] == ['first', 'second']
        assert all(card['type'] == 'tool_use' and card['name'] == 'Bash' for card in cards)
        # Backfill may start after a command's function_call. Keep that standalone completion.
        line = project('event_msg', type='exec_command_end', call_id='earlier', command='echo earlier',
                       aggregated_output='earlier', exit_code=0)
        view = json.loads(json.loads(line)['content'])
        assert view['item_type'] == 'command_execution' and view['command'] == 'echo earlier'

    def test_codex_rollout_projection_and_redaction(self):
        calls = deque(maxlen=500)
        rollout = lambda payload: json.dumps(dict(type='response_item', payload=payload))
        project = lambda payload: transcripts.normalize(rollout(payload), 'codex', calls)
        secret = 'ghp_' + 'q' * 24
        line = project(dict(type='message', role='assistant', content=[dict(type='output_text', text=secret)]))
        assert secret not in line and '[redacted]' in line
        line = project(dict(type='function_call', call_id='c', name='exec_command',
                            arguments=json.dumps({'cmd': 'printf ' + secret})))
        assert secret not in line and 'command' in line
        line = project(dict(type='function_call_output', call_id='c', output='begin\n' + secret + '\n' + 'x' * 4000))
        assert len(json.loads(line)['message']['content'][0]['content']) <= 3000
        assert secret not in line
        assert project(dict(type='function_call', call_id='m', name='mcp__test', arguments=secret))
        assert project(dict(type='function_call_output', call_id='m', output='private MCP result')) is None
        assert project(dict(type='reasoning', encrypted_content='private blob', summary=[dict(text='A thought')]))
        assert project(dict(type='unknown', data='private')) is None
        assert transcripts.normalize('{bad', 'codex') is None
        raw = json.dumps(dict(type='item.completed', item=dict(type='mcp_tool_call', server='test', tool='tool',
                                                             arguments='private args', result='private result')))
        assert 'private' not in transcripts.normalize(raw, 'codex')
        command = dict(type='command_execution', command='echo ' + secret, aggregated_output='ok\n' + secret,
                       exit_code=0)
        line = transcripts.normalize(json.dumps(dict(type='item.completed', item=command)), 'codex')
        view = json.loads(json.loads(line)['content'])
        from transcript_codex import item_detail
        assert view['command'] == item_detail(command)['command']
        assert secret not in line
        normalized = json.loads(transcripts.normalize(line, 'codex'))
        assert json.loads(normalized['content']) == view
        large = transcripts.normalize(message('x' * 30000), 'claude-code')
        assert 'size limit' in large and len(large.encode()) < transcripts.LINE_BYTES

    def test_generic_format_reaches_the_directory_and_folds_in_the_page(self):
        secret = 'ghp_' + 'q' * 24
        records = [dict(role='user', text='Why is it red?', time='2026-01-05T14:00:00Z'),
                   dict(role='thinking', text='Check the last run'),
                   dict(role='tool', id='1', name='Bash', input=dict(command='make ' + secret, timeout=5)),
                   dict(role='tool', id='1', output='x' * 5000 + '\n1 failed', exit_code=1),
                   dict(role='tool', id='2', name='Lookup'),
                   dict(role='tool', id='2', output=dict(rows=2), error=True),
                   dict(role='assistant', text='One test fails.'),
                   dict(role='system', text='Session resumed'),
                   dict(role='other', text='dropped'), dict(type='unknown', text='dropped')]
        path = self.tmp_path / 'session.jsonl'
        path.write_text(''.join(json.dumps(r) + '\n' for r in records))
        follower = Follower(path, 'generic')
        self.addCleanup(follower.close)
        assert follower.poll() == 8
        self.pump(Pusher(self.client('generic'), follower), 2)
        assert self.directory.snapshot()[0]['can_tail']
        stored = [line for _, line in self.directory.tails['demo'].lines]
        assert stored == [line for _, line in follower.lines]  # the second projection changes nothing
        assert secret not in ''.join(stored)
        node = shutil.which('node')
        if not node:
            self.skipTest('node unavailable; projection checked')
        module = self.tmp_path / 'ui.mjs'  # too long for a data: URL on the command line
        module.write_text((Path(__file__).parents[1] / 'viewer/ui.js').read_text())
        script = '''const {recordItems, foldResults, toolResult} = await import(%s);
const items = foldResults(%s.flatMap((r, i) => recordItems(r, 'demo', 'k' + i)));
const shown = (content) => toolResult({content}).out;
if (shown('{"name":"demo"}') !== '{"name":"demo"}') throw Error('printed JSON is output');
if (shown('{"output":"","exit_code":0}') || shown('{"success":true}')) throw Error('an empty envelope stays empty');
if (shown('{"error":"nope"}') !== 'nope') throw Error('an error envelope shows its error');
console.log(JSON.stringify(items));''' % (json.dumps(module.as_uri()), '[' + ','.join(stored) + ']')
        result = subprocess.run([node, '--input-type=module', '-e', script], capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, result.stderr[-2000:]
        user, thought, bash, lookup, reply, note = json.loads(result.stdout)
        assert (user['kind'], user['text']) == ('user', 'Why is it red?') and user['ts']
        assert (thought['verb'], thought['text']) == ('Thought', 'Check the last run')
        assert bash['verb'] == 'Ran' and bash['cmd'].startswith('make ') and bash['exit'] == 1 and bash['failed']
        assert lookup['verb'] == 'Lookup' and lookup['failed'] and 'rows' in lookup['out']
        assert (reply['kind'], reply['text']) == ('agent', 'One test fails.')
        assert (note['kind'], note['text']) == ('sys', 'Session resumed')

    def test_only_kinds_with_a_format_tail(self):
        client = self.client('hermes')
        assert not self.directory.snapshot()[0]['can_tail']
        with self.assertRaises(Refused) as error:
            client.call('events', dict(source='test', start=0, lines=[]))
        assert error.exception.status == 403
        with self.assertRaisesRegex(ValueError, 'generic'):
            follow(client, self.tmp_path / 'none', lambda: False)

    def codex_views(self, *payloads):
        def decode(line):
            record = json.loads(line)
            return json.loads(record['content']) if record['type'] == 'system' else record

        calls, views = deque(maxlen=500), []
        for typ, payload in payloads:
            line = transcripts.normalize(json.dumps(dict(type=typ, payload=payload)), 'codex', calls)
            if line is not None:
                view, again = map(decode, (line, transcripts.normalize(line, 'codex')))
                assert again == view, (view, again)  # the directory projects it again
                views.append(view)
        return views

    def test_codex_session_items_show_commands_edits_and_tools(self):
        secret = 'ghp_' + 'q' * 24
        item = lambda native, **data: ('event_msg', dict(type='item_completed', item=dict(type=native, id=native, **data)))
        views = self.codex_views(
            ('response_item', dict(type='custom_tool_call', name='exec', call_id='w', input='wrapper script')),
            ('response_item', dict(type='reasoning', summary=[])),
            item('AgentMessage', content=[dict(type='Text', text='drawn from its response_item')]),
            item('CommandExecution', command=['zsh', '-lc', 'make ' + secret], status='failed', exit_code=2,
                 aggregated_output='boom'),
            item('FileChange', status='completed', changes={
                'src/a.py': dict(type='update', unified_diff='@@ -1,2 +1,2 @@\n keep\n-old\n+new ' + secret + '\n',
                                 move_path=None),
                'src/b.py': dict(type='add', content='one\ntwo\n')}),
            item('McpToolCall', server='mail', tool='search', arguments=dict(q='private args'), status='failed',
                 error=dict(message='private error')),
            item('Extension', kind='web', query='codex rollout', results=[dict(text='private result')]),
            item('ImageView', path='/tmp/shot.png'))
        assert [v['item_type'] for v in views] == ['command_execution', 'file_change', 'mcp_tool_call', 'web_search',
                                                   'image_view']
        command, edit, tool, search, _ = views
        assert command['command'] == 'make [redacted]' and command['exit_code'] == 2 and command['failed']
        assert [(f['path'], f['added'], f['removed']) for f in edit['files']] == [('src/a.py', 1, 1), ('src/b.py', 2, 0)]
        assert edit['files'][1]['diff'] == '+one\n+two' and 'failed' not in edit
        assert tool['tool'] == 'mail.search' and tool['failed'] and search['query'] == 'codex rollout'
        assert 'private' not in json.dumps(views) and secret not in json.dumps(views)

    def test_codex_patch_and_plan_calls(self):
        patch_text = ('*** Begin Patch\n*** Update File: a.py\n@@ def f():\n-old\n+new\n'
                      '*** Add File: b.py\n+one\n*** End Patch\n')
        call = ('response_item', dict(type='custom_tool_call', name='apply_patch', call_id='p', input=patch_text))
        end = lambda ok: ('event_msg', dict(type='patch_apply_end', call_id='p', success=ok, stderr='no match',
                                            changes={'a.py': dict(type='update', unified_diff='-old\n+new')}))
        edit, = self.codex_views(call, end(True))
        assert [(f['path'], f['kind'], f['added'], f['removed']) for f in edit['files']] == [
            ('a.py', 'update', 1, 1), ('b.py', 'add', 1, 0)]
        edit, failure = self.codex_views(call, end(False))
        result = failure['message']['content'][0]
        assert result['tool_use_id'] == edit['id'] == 'p' and result['is_error'] and result['content'] == 'no match'
        edit, = self.codex_views(end(True))  # the backfill began after the call
        assert edit['files'][0]['path'] == 'a.py'
        plan, = self.codex_views(('response_item', dict(type='function_call', name='update_plan', arguments=json.dumps(
            dict(plan=[dict(step='Read', status='completed'), dict(step='Fix', status='in_progress')])))))
        assert plan['todo'] == [dict(text='Read', done=True), dict(text='Fix', done=False, now=True)]
        node = shutil.which('node')
        if node:
            module = self.tmp_path / 'ui.mjs'
            module.write_text((Path(__file__).parents[1] / 'viewer/ui.js').read_text())
            records = [dict(type='system', subtype='codex', content=json.dumps(v)) for v in (edit, plan)] + [failure]
            script = '''const {recordItems, foldResults, todoOf} = await import(%s);
const [edit, plan] = foldResults(%s.flatMap((r, i) => recordItems(r, 'demo', 'k' + i)));
if (edit.patches.length !== 1 || !edit.failed || edit.out !== 'no match') throw Error(JSON.stringify(edit));
if (plan.verb !== 'Plan' || plan.code !== '1 of 2 done') throw Error(JSON.stringify(plan));
if (todoOf([plan]).map((t) => t.text + ' ' + t.state).join() !== 'Read done,Fix now') throw Error(JSON.stringify(todoOf([plan])));''' % (
                json.dumps(module.as_uri()), json.dumps(records))
            result = subprocess.run([node, '--input-type=module', '-e', script], capture_output=True, text=True, timeout=30)
            assert result.returncode == 0, result.stderr[-2000:]
        for bad in ('{bad', '{"plan":3}', '[]', '{"plan":[3]}'):
            assert 'update_plan' in transcripts.normalize(json.dumps(dict(type='response_item', payload=dict(
                type='function_call', name='update_plan', arguments=bad))), 'codex')

    def test_codex_large_edits_fit_one_record(self):
        for text in ('x' * 90 + '\n', '"\\\t' * 20 + '\n', chr(0x4e2d) * 60 + '\n', 'y' * 200000):
            changes = {'%s%d.txt' % ('d' * 290, n): dict(type='add', content=text * (400 if len(text) < 999 else 1))
                       for n in range(25)}
            edit, = self.codex_views(('event_msg', dict(type='item_completed', item=dict(
                type='FileChange', id='big', changes=changes))))
            assert len(edit['files']) == 20 and edit['files'][0]['cut'] and edit['files'][0]['added'] >= 1

    def test_codex_canonical_wake_receipt_survives_follower_and_pusher(self):
        client = self.client('codex')
        client.state['steer_dir'] = str(self.tmp_path / 'steer')
        client.call('register', dict(client.state['registration'], caps=['tail', 'steer']))
        self.directory.entries['demo']['wake'] = dict(kind='zulip-dm', handle='demo@example.com')
        sent = []
        self.directory.wake_sender = lambda channel, message: sent.append(wake.frame(message)) or True
        client.call('beat', {'status': 'idle'})
        mid = self.directory.queue_message('demo', 'private operator body', 'operator')['id']
        body = sent[0] + '\nprivate user text'
        path = self.tmp_path / 'session.jsonl'
        path.write_text(json.dumps(dict(type='user', message=dict(content=[dict(type='text', text=body)]))) + '\n')
        follower = Follower(path, 'codex')
        self.addCleanup(follower.close)
        assert follower.poll() == 1
        projected = follower.lines[0][1]
        assert json.loads(projected)['wake_receipts'] == [mid]
        assert 'private' not in projected and 'operator' not in projected
        assert json.loads(projected)['message']['content'] == []
        pusher = Pusher(client, follower)
        self.pump(pusher)
        assert self.directory.snapshot()[0]['steer_messages'] == [dict(id=mid, state='sent', via='wake')]
        self.pump(pusher)
        assert self.directory.snapshot()[0]['steer_messages'] == [dict(id=mid, state='delivered', via='wake')]
        stored = self.directory.tails['demo'].lines[0][1]
        assert json.loads(stored)['wake_receipts'] == [mid] and 'private' not in stored

    def test_codex_projected_receipts_only_keep_user_header_ids(self):
        body = wake.frame(dict(id='0123456789abcdef', ns='123456', text='private body', doer='operator'))
        forged_body = body.replace('private body', '\nDashboard message id: fedcba9876543210.')
        records = [dict(type='assistant', message=dict(content=[dict(type='text', text=body)])),
                   dict(type='user', message=dict(content=[dict(type='tool_result', content=body)]))]
        for record in records:
            record['wake_receipts'] = ['fedcba9876543210'] if record['type'] == 'assistant' else []
            projected = transcripts.normalize(json.dumps(record), 'codex')
            assert not wake.consumed_ids([projected])
        record = dict(type='user', message=dict(content=[dict(type='text', text=forged_body)]))
        projected = transcripts.normalize(json.dumps(record), 'codex')
        assert wake.consumed_ids([projected]) == {'0123456789abcdef'}
        assert 'private' not in projected and 'fedcba9876543210' not in projected
        record = dict(type='user', wake_receipts=['0123456789abcdef', 'private', 3], message=dict(content=[]))
        projected = transcripts.normalize(json.dumps(record), 'codex')
        assert json.loads(projected)['wake_receipts'] == ['0123456789abcdef'] and 'private' not in projected

    def test_unsigned_oversize_caps_rate_and_signing(self):
        client = self.client()
        assert request(self.directory, '/v1/events', 'Content-Length: 2\r\n', True, 'POST', b'{}')[0] == 401
        assert request(self.directory, '/v1/events', 'Content-Length: 65537\r\n', True, 'POST')[0] == 413
        data = dict(source='test', start=0, lines=[message('hello')])
        epoch = client.call('events', data)['epoch']
        client.call('events', dict(data, epoch=epoch))
        assert 'hello' in self.directory.tails['demo'].lines[0][1]
        transport = client.transport
        client.transport = lambda path, body, headers: transport(path, body.replace(b'hello', b'other'), headers)
        with self.assertRaises(Refused) as error:
            client.call('events', dict(data, epoch=epoch))
        assert error.exception.status == 401  # The signature covers every batch byte.
        client.transport = transport
        with self.assertRaises(Refused) as error:
            client.call('events', dict(data, lines=['x' * 65536]))
        assert error.exception.status == 413
        for _ in range(6):
            client.call('events', dict(data, epoch=epoch))
        with self.assertRaises(Refused) as error:
            client.call('events', dict(data, epoch=epoch))
        assert error.exception.status == 429
        self.now += 1
        client.call('events', dict(data, epoch=epoch))
        client.call('register', dict(name='demo', kind='claude-code', caps=[], ttl=30))
        with self.assertRaises(Refused) as error:
            client.call('events', data)
        assert error.exception.status == 403 and not self.directory.tails
        with patch.dict('os.environ', AGENTDIR_TAIL_LINES='0'), self.assertRaises(ValueError):
            Directory(KEY, self.tmp_path)

    def context(self, kind, sessions):
        """What the directory says after each batch of records; a new list is a new session file."""
        client = self.client(kind)
        path, seen, pusher = self.tmp_path / 'session.jsonl', [], None
        for batches in sessions:
            path.write_text('')
            follower = Follower(path, kind)
            self.addCleanup(follower.close)
            if pusher:
                pusher.follower = follower
            else:
                pusher = Pusher(client, follower)
            for batch in batches:
                with path.open('a') as out:
                    out.write(''.join(json.dumps(r) + '\n' for r in batch))
                follower.poll()
                self.pump(pusher, 2)
                seen.append(self.directory.snapshot()[0].get('context'))
        return seen

    def test_context_from_a_claude_code_transcript(self):
        def answer(model='claude-opus-5-5', **extra):
            return dict(type='assistant', timestamp='1970-01-01T00:01:30.000Z', message=dict(
                model=model, content='ok', usage=dict(input_tokens=2, cache_creation_input_tokens=1000,
                                                      cache_read_input_tokens=50000, output_tokens=40)), **extra)
        user = dict(type='user', message=dict(content='hi'))
        seen = self.context('claude-code', [
            [[user], [answer()], [answer('claude-haiku-5-5', isSidechain=True), answer('<synthetic>'), user],
             [dict(type='system', subtype='compact_boundary', content='Conversation compacted')],
             [answer('claude-sonnet-5-6')]],
            [[user], [answer()]]])
        assert seen[0] is None  # nothing known yet: the page keeps what the host says
        assert (seen[1]['model'], seen[1]['used'], seen[1]['window']) == ('claude-opus-5-5', 51042, None)
        assert seen[2]['used'] == 51042 and seen[2]['model'] == 'claude-opus-5-5'  # no subagent, no notice
        assert seen[2]['age'] == seen[1]['age'] + 2 == self.now - 90 - 8  # the record's time, not the push's
        assert seen[3]['used'] is None and seen[3]['model'] == 'claude-opus-5-5'
        assert seen[4]['used'] == 51042 and seen[4]['model'] == 'claude-sonnet-5-6'
        assert seen[5] == dict(model=None, used=None, window=None, age=None)  # a new session after /clear
        assert seen[6]['used'] == 51042

    def test_context_from_a_codex_session_file(self):
        count = lambda info: dict(type='event_msg', timestamp='1970-01-01T00:01:30Z',
                                  payload=dict(type='token_count', info=info))
        said = dict(type='response_item', payload=dict(type='message', role='assistant',
                                                       content=[dict(type='output_text', text='hi')]))
        seen = self.context('codex', [[
            [said], [dict(type='turn_context', payload=dict(model='gpt-5-codex', cwd='/private'))],
            [count(None), count(dict(total_token_usage=dict(input_tokens=900000, output_tokens=5),
                                     last_token_usage=dict(input_tokens=31000, output_tokens=500, total_tokens=31500),
                                     model_context_window=272000))],
            [dict(type='compacted', payload=dict(message='private'))]]])
        assert seen[0] is None and seen[1]['model'] == 'gpt-5-codex' and seen[1]['used'] is None
        assert (seen[2]['model'], seen[2]['used'], seen[2]['window']) == ('gpt-5-codex', 31500, 272000)
        assert seen[3]['used'] is None and seen[3]['window'] == 272000
        assert len(self.directory.tails['demo'].lines) == 1  # the page has nothing to draw for these records

    def test_context_ignores_odd_records(self):
        known = dict(model='opus', used=5, window=None, at=1.0)
        for record in (dict(type='assistant', message=dict(usage='x')), dict(type='assistant', message='usage'),
                       dict(type='assistant', message=dict(usage=dict(input_tokens=True))),
                       dict(type='user', message=dict(usage=dict(input_tokens=1))),
                       dict(type='system', subtype='codex', content='"context" usage'),
                       dict(type='system', subtype='codex', content=json.dumps(['context']))):
            assert transcripts.read_context(json.dumps(record), known) == (known, False), record
        odd = dict(type='assistant', timestamp='soon', message=dict(model=7, usage=dict(input_tokens=1, output_tokens=-4)))
        assert transcripts.read_context(json.dumps(odd), None) == (dict(model=None, used=1, window=None, at=None), False)

    def test_bounded_push_idempotency_replay_and_module_reload(self):
        with patch.dict('os.environ', AGENTDIR_TAIL_LINES='3'):
            client = self.client()
        path = self.tmp_path / 'session.jsonl'
        path.write_text(''.join(message(str(i)) + '\n' for i in range(5)))
        follower = Follower(path, 'claude-code', lines=4)
        self.addCleanup(follower.close)
        follower.poll()
        pusher = Pusher(client, follower)
        self.pump(pusher, 2)  # epoch negotiation, then signed upload
        tail = self.directory.tails['demo']
        assert [json.loads(s)['message']['content'] for _, s in tail.lines] == ['2', '3', '4']
        reset, frames, cursor = tail.replay(None)
        assert reset and len(frames) == 3
        assert tail.replay(cursor)[:2] == (False, [])
        assert len(tail.replay(frames[0][0])[1]) == 2
        assert tail.replay(tail.epoch + ':0')[0]  # evicted cursor
        serial = tail.serial
        pusher.acked = 0  # ambiguous reply: resend the same source and sequence
        self.pump(pusher)
        assert tail.serial == serial and len(tail.lines) == 3
        old_epoch = tail.epoch
        self.directory = Directory(KEY, self.tmp_path, clock=lambda: self.now)
        client.transport = self.directory.request
        self.pump(pusher, 2)  # auto-register and replay an idle file
        tail = self.directory.tails['demo']
        assert tail.epoch != old_epoch and len(tail.lines) == 4
        assert self.directory.snapshot()[0]['can_tail']
        sizes = []
        dispatch = client.transport

        def capture(path, body, headers):
            sizes.append(len(body))
            return dispatch(path, body, headers)

        client.transport = capture
        with path.open('a') as out:
            for _ in range(8):
                out.write(message('x' * 20000) + '\n')
        follower.poll()
        self.pump(pusher, 3)
        assert len(tail.lines) == 4 and all(n <= transcripts.BATCH_BYTES for n in sizes)
        assert sum(n > 20000 for n in sizes) == 2  # The replay ring needed two bounded batches.

    def test_idle_follow_pushes_at_the_beat_rate_and_new_lines_at_once(self):
        path = self.tmp_path / 'idle.jsonl'
        path.write_text(message('first') + '\n')
        client = self.client()  # ttl 30, so an idle push every 10 seconds
        pushes, fail, start = [], [], self.now
        transport = client.transport

        def record(url, body, headers):
            if url == '/v1/events':
                pushes.append((self.now - start, len(json.loads(body)['lines'])))
                if fail:
                    raise fail.pop()
            return transport(url, body, headers)

        def sleep(seconds):
            self.now += seconds
            if self.now - start == 25:
                with path.open('a') as out:
                    out.write(message('second') + '\n')
            if self.now - start == 34:
                fail.append(OSError('viewer restarting'))
            if self.now - start == 40:  # a reloaded viewer has forgotten the agent and its lines
                self.directory = Directory(KEY, self.tmp_path, clock=lambda: self.now)
                client.transport = record
                nonlocal transport
                transport = self.directory.request
        client.transport = record
        with patch('viewer.clients.tail.time') as clock:
            clock.monotonic.side_effect = lambda: self.now
            clock.sleep.side_effect = sleep
            follow(client, path, lambda: self.now - start < 60)
        times = [at for at, _ in pushes]
        assert (25, 1) in pushes, pushes  # a new line does not wait for the idle push
        assert 35 in times and 35.5 in times, pushes  # a failed push is retried on the next poll
        assert max(b - a for a, b in zip(times, times[1:])) <= 10, pushes  # presence stays inside the ttl
        assert pushes[-1][0] >= 50 and len(pushes) < 20, pushes
        entry, = self.directory.snapshot()
        assert entry['name'] == 'demo'
        assert [n for at, n in pushes if at > 40 and n] == [2], pushes  # the ring is replayed after the reload

    def steer_client(self):
        client = self.client()
        client.state['steer_dir'] = str(self.tmp_path / 'demo-steer')
        client.call('register', dict(name='demo', kind='claude-code', caps=['tail'], ttl=30))
        return client, self.tmp_path / 'demo-steer' / 'inbox'

    def run_tail(self, client, path, seconds, each=lambda at: None, **options):
        start = self.now

        def sleep(interval):
            self.now += interval
            each(self.now - start)
        with patch('viewer.clients.tail.time') as clock:
            clock.monotonic.side_effect = lambda: self.now
            clock.sleep.side_effect = sleep
            follow(client, path, lambda: self.now - start < seconds, **options)

    def states(self):
        entry, = self.directory.snapshot()
        return [m['state'] for m in entry['steer_messages']]

    def test_message_survives_refused_pushes_and_a_session_switch(self):
        sessions = self.tmp_path / 'sessions'
        sessions.mkdir()
        old, new = sessions / 'old.jsonl', sessions / 'new.jsonl'
        old.write_text(message('first') + '\n')
        os.utime(str(old), (1000, 1000))
        client, inbox = self.steer_client()
        transport, refuse = client.transport, [True]

        def flaky(url, body, headers):
            if url == '/v1/events' and refuse:
                raise OSError('refused')
            return transport(url, body, headers)

        def each(at):
            if at == 1:
                self.directory.queue_message('demo', 'try the other branch', 'alice')
            if at == 12:
                assert len(list(inbox.glob('*.msg'))) == 1  # fetched although no push got through
                refuse.clear()
                new.write_text(message('second') + '\n')
        client.transport = flaky
        self.run_tail(client, Newest(str(sessions)), 25, each)
        assert self.states() == ['queued'] and len(list(inbox.glob('*.msg'))) == 1
        line, = self.directory.tails['demo'].lines
        assert 'second' in line[1], line

    def test_message_survives_a_restart_of_both_sides(self):
        path = self.tmp_path / 'restart.jsonl'
        path.write_text(message('first') + '\n')
        client, inbox = self.steer_client()
        self.directory.queue_message('demo', 'try the other branch', 'alice')
        self.run_tail(client, path, 6)
        self.directory = Directory(KEY, self.tmp_path, clock=lambda: self.now)
        client = Client(self.tmp_path / 'demo.json', transport=self.directory.request,
                        clock=lambda: int(self.now * 1000000000))
        self.now += 1
        self.run_tail(client, path, 12)
        assert self.states() == ['queued'] and len(list(inbox.glob('*.msg'))) == 1
        subprocess.run([sys.executable, '-I', steer.__file__, client.state['steer_dir']],
                       input='{}', text=True, check=True, stdout=subprocess.DEVNULL)
        self.run_tail(client, path, 12)
        assert self.states() == ['delivered'] and not list(inbox.iterdir())

    def test_broken_inbox_does_not_end_the_transcript(self):
        path = self.tmp_path / 'broken.jsonl'
        path.write_text(message('first') + '\n')
        client, inbox = self.steer_client()
        self.directory.queue_message('demo', 'try the other branch', 'alice')
        (inbox.parent / 'log.jsonl').mkdir(parents=True, exist_ok=True)  # not a regular file: inbox.sync raises ValueError

        def each(at):
            if at == 12:
                with path.open('a') as out:
                    out.write(message('second') + '\n')
            if at == 15:
                (inbox.parent / 'log.jsonl').rmdir()
        with patch('sys.stderr', new_callable=io.StringIO) as err:
            self.run_tail(client, path, 30, each)
        assert err.getvalue().count('cannot fetch messages') == 1, err.getvalue()  # once, not every five seconds
        assert self.states() == ['queued']

    def test_a_refused_report_does_not_cost_a_stop(self):
        path = self.tmp_path / 'stop.jsonl'
        path.write_text(message('first') + '\n')
        client, _ = self.steer_client()
        call, acted = client.call, []

        def refuse(action, *args, **more):
            if action in ('lists', 'details'):
                raise APIError(413, 'too large')
            reply = call(action, *args, **more)
            return dict(reply, want_lists=True, want_details=True, steer_stop=True) if action == 'beat' else reply
        with patch.object(client, 'call', refuse), patch.object(client, 'interrupts', lambda reply: acted.append(reply['steer_stop'])), \
                patch('sys.stderr', new_callable=io.StringIO) as err:
            self.run_tail(client, path, 12)
        assert len(acted) >= 2 and 'too large' in err.getvalue(), (acted, err.getvalue())

    def test_quiet_agent_writes_its_state_once_per_call(self):
        from viewer import auth
        path = self.tmp_path / 'quiet.jsonl'
        path.write_text(message('first') + '\n')
        client, _ = self.steer_client()
        self.run_tail(client, path, 10)
        with patch('viewer.clients.agentdir.auth.private_write', wraps=auth.private_write) as write:
            self.run_tail(client, path, 60, pull_every=10)
        assert write.call_count <= 14, write.call_count  # six beats, six idle pushes, one timestamp each
        assert json.loads((self.tmp_path / 'demo.json').read_text()) == client.state

    def test_tail_also_delivers_messages_for_the_hook(self):
        path = self.tmp_path / 'steer.jsonl'
        path.write_text(message('first') + '\n')
        client = self.client()
        client.state['steer_dir'] = str(self.tmp_path / 'demo-steer')
        client.call('register', dict(name='demo', kind='claude-code', caps=['tail'], ttl=30))
        inbox, start, seen = self.tmp_path / 'demo-steer' / 'inbox', self.now, []

        def sleep(seconds):
            self.now += seconds
            if self.now - start == 7:
                self.directory.queue_message('demo', 'try the other branch', 'alice')
            if not seen and list(inbox.glob('*.msg')):
                seen.append(self.now - start)
                subprocess.run([sys.executable, '-I', steer.__file__, client.state['steer_dir']],
                               input='{}', text=True, check=True, stdout=subprocess.DEVNULL)
        with patch('viewer.clients.tail.time') as clock:
            clock.monotonic.side_effect = lambda: self.now
            clock.sleep.side_effect = sleep
            follow(client, path, lambda: self.now - start < 30)
        assert seen and seen[0] <= 13, seen
        entry, = self.directory.snapshot()
        assert [m['state'] for m in entry['steer_messages']] == ['delivered'], entry

    def start_cli_tail(self, path, status, failures):
        """Start `python3 -m viewer.clients.agentdir ... tail`; the server refuses its first pushes with status."""
        directory, refused = Directory(KEY, self.tmp_path), []

        class Stub(handler(directory, agent_api=True)):
            def do_POST(self):
                if self.path == '/v1/events' and len(refused) < failures:
                    refused.append(status)
                    self.rfile.read(int(self.headers['Content-Length']))
                    self.send_response(status)
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                super().do_POST()
        try:
            server = ThreadingHTTPServer(('127.0.0.1', 0), Stub)
        except PermissionError as exc:
            self.skipTest('loopback sockets unavailable: ' + str(exc))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        state, url = self.tmp_path / 'demo.json', 'http://127.0.0.1:%d' % server.server_port
        client = Client(state, url)
        client.call('enroll', dict(name='demo', token=auth.mint(KEY, 'demo')))
        client.call('register', dict(name='demo', kind='claude-code', caps=['tail'], ttl=30))
        process = subprocess.Popen([sys.executable, '-m', 'viewer.clients.agentdir', '--state', str(state),
                                    '--server', url, 'tail', '--transcript', str(path)],
                                   cwd=str(Path(__file__).resolve().parents[1]), text=True,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        self.addCleanup(process.communicate)
        self.addCleanup(process.kill)
        return directory, refused, process

    def test_cli_tail_survives_a_502(self):
        # In-process tests cannot see this: only under -m is agentdir.py loaded as __main__.
        path = self.tmp_path / 'session.jsonl'
        path.write_text(message('first') + '\n')
        directory, refused, process = self.start_cli_tail(path, 502, 2)

        def delivered(text):
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                assert process.poll() is None, process.communicate(timeout=20)[1]
                tail = directory.tails.get('demo')
                if tail and any(text in line[1] for line in list(tail.lines)):
                    return True
                time.sleep(0.05)
            return False
        assert delivered('first') and refused == [502, 502]
        with path.open('a') as out:
            out.write(message('second') + '\n')
        assert delivered('second') and process.poll() is None

    def test_cli_tail_still_exits_on_a_refusal(self):
        path = self.tmp_path / 'session.jsonl'
        path.write_text(message('first') + '\n')
        _, refused, process = self.start_cli_tail(path, 403, 1)
        _, err = process.communicate(timeout=20)
        assert process.returncode == 2 and refused == [403] and 'refused request (403)' in err, err

    def test_http_sse_live_resume_reset_and_auth(self):
        client = self.client()
        path = self.tmp_path / 'session.jsonl'
        path.write_text(message('first') + '\n')
        follower = Follower(path, 'claude-code')
        self.addCleanup(follower.close)
        follower.poll()
        pusher = Pusher(client, follower)
        self.pump(pusher, 2)
        tail = self.directory.tails['demo']
        cursor = tail.replay(None)[2]
        assert request(self.directory, '/api/agents/demo/transcript')[0] == 401
        count = [0]

        def live(_):
            count[0] += 1
            if count[0] == 1:
                with path.open('a') as out:
                    out.write(message('second') + '\n')
                follower.poll()
                self.pump(pusher)
            else:
                raise BrokenPipeError()

        with patch('viewer.server.time.sleep', side_effect=live):
            status, body = request(self.directory, '/api/agents/demo/transcript', 'X-Forwarded-User: reader\r\n')
        assert status == 200 and b'event: reset' in body and b'first' in body and b'second' in body
        with patch('viewer.server.time.sleep', side_effect=BrokenPipeError):
            status, body = request(self.directory, '/api/agents/demo/transcript',
                                   'X-Forwarded-User: reader\r\nLast-Event-ID: %s\r\n' % cursor)
        assert b'first' not in body and b'second' in body and b'event: reset' not in body
        with patch('viewer.server.time.sleep', side_effect=BrokenPipeError):
            _, body = request(self.directory, '/api/agents/demo/transcript',
                              'X-Forwarded-User: reader\r\nLast-Event-ID: old:0\r\n')
        assert b'event: reset' in body and b'first' in body
        with patch('viewer.server.time.sleep', side_effect=lambda _: client.call('deregister')):
            _, body = request(self.directory, '/api/agents/demo/transcript', 'X-Forwarded-User: reader\r\n')
        assert b'event: end' in body and not self.directory.tails

    def test_stream_tells_when_the_agent_changes_and_only_then(self):
        client = self.client()
        steps = [lambda: None, lambda: client.call('beat', {'status': 'busy'}), lambda: client.call('beat', {'status': 'busy'}),
                 lambda: client.call('beat', {'status': 'idle'})]

        def live(_):
            if not steps:
                raise BrokenPipeError()
            self.now += 1
            steps.pop(0)()
        with patch('viewer.server.time.sleep', side_effect=live):
            _, body = request(self.directory, '/api/agents/demo/transcript', 'X-Forwarded-User: reader\r\n')
        told = [json.loads(frame.split(b'data: ')[1]) for frame in body.split(b'\n\n') if b'event: presence' in frame]
        assert [a['status'] for a in told] == ['live', 'busy', 'idle'] and told[-1] == self.directory.snapshot()[0]

    def test_a_stop_reaches_a_working_agent_within_a_second(self):
        path = self.tmp_path / 'stop.jsonl'
        path.write_text(message('first') + '\n')
        client, _ = self.steer_client()
        client.state['interrupt_command'] = ['turn']
        client.call('register', dict(name='demo', kind='claude-code', caps=['tail'], ttl=30))
        client.call('beat', {'status': 'busy'})
        start, stopped = self.now, []

        def each(at):
            if at == 7:
                self.directory.stop('demo')

        def run(step):
            stopped.append((self.now - start, step))
            return True, ''
        with patch.object(client, 'run_interrupt', run):
            self.run_tail(client, path, 20, each)
        assert len(stopped) == 1 and stopped[0][1] == 'stop' and 7 <= stopped[0][0] <= 8, stopped
        assert self.directory.snapshot()[0]['status'] == 'idle'

    def test_shared_assets_are_authenticated_and_renderer_mounts(self):
        client = self.client()
        for path in ('/transcript.js', '/transcript.css'):
            assert request(self.directory, path)[0] == 401
            assert request(self.directory, path, 'X-Forwarded-User: reader\r\n')[0] == 200
        import dash
        assert assets.transcript_renderer().strip() in dash.PAGE
        assert assets.transcript_text().strip() in dash.PAGE
        assert assets.transcript_css().strip() in dash.PAGE
        ui = (Path(__file__).parents[1] / 'viewer/ui.js').read_text()
        assert "import(base + 'transcript.js')" not in ui and 'function tailView(' in ui
        node = shutil.which('node')
        if not node:
            self.skipTest('node unavailable; shared source identity checked')
        url = 'data:text/javascript;base64,' + base64.b64encode(assets.transcript_module().encode()).decode()
        script = r'''
const {mount} = await import(URL);
function mk(tag) { return {tag, children: [], className: '', textContent: '', scrollTop: 0,
  scrollHeight: 0, clientHeight: 0, setAttribute() {}, addEventListener(k, fn) {this.on = fn;},
  querySelectorAll() {return [];},
  get childNodes() {return this.children;},
  append(...nodes) {for (const n of nodes) this.appendChild(n);},
  appendChild(n) {this.children.push(n); n.parent = this; return n;},
  replaceChildren(...nodes) {this.children = []; this.append(...nodes);},
  set innerHTML(s) {this.markup = s; if (!s) this.children = [];},
  get classList() {return {toggle: () => true, contains: () => false};}
}; }
globalThis.document = {createElement: mk};
globalThis.requestAnimationFrame = fn => fn();
let stream;
let reconnect;
globalThis.setTimeout = fn => {reconnect = fn; return 1;};
globalThis.clearTimeout = () => {reconnect = null;};
globalThis.EventSource = class {
  static CLOSED = 2;
  constructor(url) {this.url = url; this.listeners = {}; stream = this;}
  addEventListener(k, fn) {this.listeners[k] = fn;}
  close() {this.closed = true;}
};
const host = mk('host'); host.attachShadow = () => host;
const mounted = mount(host, {url: '/live', css: '/transcript.css'});
stream.onopen();
const log = host.children.at(-2), latest = host.children.at(-1);
if (latest.textContent !== 'Latest') throw Error('Latest pill follows the log');
log.scrollHeight = 500; log.clientHeight = 100;
stream.onmessage({data: JSON.stringify({type:'assistant', message:{content:'hello <script>bad()</script>'}})});
stream.onmessage({data: JSON.stringify({type:'system', subtype:'codex', content:JSON.stringify({
  type:'item.completed', item_type:'agent_message', text:'Codex says hello'})})});
stream.onmessage({data: JSON.stringify({type:'system', subtype:'codex', content:JSON.stringify({
  type:'turn.completed', usage:{input_tokens:12, output_tokens:4}})})});
if (log.children.length !== 3) throw Error('both harnesses and usage render live');
if (log.scrollTop !== 500) throw Error('follows the newest line until the reader scrolls up');
log.scrollTop = 100; log.on();
stream.onmessage({data: JSON.stringify({type:'assistant', message:{content:'later'}})});
if (log.scrollTop !== 100 || latest.hidden) throw Error('scrolled up: stay put, offer Latest');
log.children.pop();
const body = log.children[0].children.at(-1);
if (body.markup.includes('<script>') || !body.markup.includes('&lt;script&gt;')) throw Error('escape first');
stream.listeners.reset();
if (log.children.length) throw Error('replay resets timeline');
const oldStream = stream;
stream.readyState = EventSource.CLOSED; stream.onerror();
if (!reconnect) throw Error('retry a reload gap that closed EventSource');
reconnect();
if (!oldStream.closed || stream === oldStream) throw Error('one new stream after reload gap');
mounted.destroy();
if (!stream.closed || reconnect) throw Error('unmount closes stream and retry timer');
console.log('ok');
'''.replace('import(URL)', 'import(' + json.dumps(url) + ')')
        result = subprocess.run([node, '--input-type=module', '-e', script], capture_output=True, text=True, timeout=30)
        assert result.returncode == 0 and result.stdout.strip() == 'ok', result.stderr[-2000:]


if __name__ == '__main__':
    unittest.main()

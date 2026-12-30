"""Interrupt now: a waiting message ends the agent's turn and is delivered once (directory, client, tmux command)."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

from fleetctl.panes import ClaudeCodeClassifier
from fleetctl.runtime import PaneFacts
from viewer import auth, steer
from viewer.clients import tmux_turn
from viewer.clients.agentdir import Client, main
from viewer.directory import COMPACT_S, INTERRUPT_S, Directory, Refused
from viewer_support import KEY, ViewerTest

PANES = Path(__file__).parent / 'fixtures' / 'panes' / 'claude-code'
PROMPT = tmux_turn.PROMPT


class Interrupt(ViewerTest):
    def agent(self, command=True):
        self.now = 100
        directory = Directory(KEY, self.tmp_path, clock=lambda: self.now)
        client = Client(self.tmp_path / 'demo.json', transport=directory.request, clock=lambda: self.now * 10 ** 9)
        client.call('enroll', dict(name='demo', token=auth.mint(KEY, 'demo', clock=lambda: 100)))
        client.state['steer_dir'] = str(self.tmp_path / 'steer')
        if command:
            # Records each step with the inbox and what a hook would get at that moment.
            client.state['interrupt_command'] = ['turn']
        client.call('register', dict(name='demo', kind='claude-code', caps=['interrupt'], ttl=30))
        client.call('beat', {'status': 'busy'})
        self.steps, self.answers = [], {'stop': (0, b''), 'resume': (0, b'')}
        return directory, client

    def pull(self, client):
        return client.interrupts(client.call('beat'))

    def run_command(self, client, during=None):
        def run(argv, **kwargs):
            step = argv[-1]
            self.steps.append((argv, len(list((Path(client.state['steer_dir']) / 'inbox').glob('*.msg')))))
            if during:
                during(step)
            code, out = self.answers[step]
            return subprocess.CompletedProcess(argv, code, out)
        return patch('viewer.clients.agentdir.subprocess.run', run)

    def hook(self, client, event='UserPromptSubmit'):
        done = subprocess.run([sys.executable, '-I', steer.__file__, client.state['steer_dir']],
                              input=json.dumps({'hook_event_name': event}), capture_output=True, text=True, timeout=10)
        assert done.returncode == 0, done.stderr
        return done.stdout

    def message(self, directory):
        return directory.snapshot()[0]['steer_messages'][-1]

    def test_compacting_shows_until_any_sign_that_it_is_over(self):
        directory, client = self.agent()
        note = Path(client.state['steer_dir']) / 'compacting'

        def shown():
            client.call('beat')
            return 'compacting' in directory.snapshot()[0]
        assert not shown()
        for over in ('PostCompact', 'PostToolUse', 'UserPromptSubmit'):
            assert self.hook(client, 'PreCompact') == '', 'Claude Code would add it to the summary'
            assert shown() and 0 <= directory.snapshot()[0]['compacting'] < 30
            self.hook(client, over)
            assert not shown(), over
        # Cut off: the turn ends without a hook of its own.
        self.hook(client, 'PreCompact')
        client.call('beat', {'status': 'idle'})
        assert not note.exists() and not shown()
        # A message that waits is neither handed over nor lost meanwhile.
        client.call('beat', {'status': 'busy'})
        directory.queue_message('demo', 'after this', 'operator')
        assert not shown()
        assert self.hook(client, 'PreCompact') == '' == self.hook(client, 'PostCompact')
        assert 'after this' in self.hook(client, 'PostToolUse')
        # Left behind: it runs out, on the page and in the next beat.
        self.hook(client, 'PreCompact')
        assert shown()
        self.now += 20
        assert directory.snapshot()[0]['compacting'] >= 20
        os.utime(note, (time.time() - COMPACT_S - 1,) * 2)
        assert not shown()
        for wrong in ('12', True, -1, float('nan'), None):
            directory._beat_messages(directory.entries['demo'], {'steer_compacting': wrong})
            assert 'compacting' not in directory.snapshot()[0], wrong

    def test_interrupt_delivers_every_waiting_message_once_oldest_first(self):
        directory, client = self.agent()
        assert directory.snapshot()[0]['can_interrupt']
        first = directory.queue_message('demo', 'first', 'operator')['id']
        self.pull(client)
        self.pull(client)
        second = directory.queue_message('demo', 'second', 'operator')['id']
        assert self.steps == [] and self.message(directory) == dict(id=second, state='pending')
        assert directory.interrupt('demo', second) == dict(ok=True, id=second, state='pending', interrupt='asked')
        assert self.message(directory)['interrupt'] == 'asked'
        seen = []
        with self.run_command(client, lambda step: seen.append(self.message(directory)['interrupt'])):
            assert self.pull(client)
        # No file is there for a hook of the turn that is being cut off; both are back for the new one.
        assert self.steps == [(['turn', 'stop'], 0), (['turn', 'resume'], 2)] and seen == ['asked', 'asked']
        assert self.message(directory) == dict(id=second, state='queued', interrupt='done')
        out = json.loads(self.hook(client))['hookSpecificOutput']
        assert out['hookEventName'] == 'UserPromptSubmit'
        text = out['additionalContext']
        assert text.startswith('Message from the operator via the Agents tab.\n')
        assert 0 < text.index('\nfirst\n') < text.index('\nsecond\n') and text.count('\nsecond\n') == 1
        assert self.hook(client) == '' and self.hook(client, 'PostToolUse') == ''   # nothing waits: nothing printed
        with self.run_command(client):
            assert not self.pull(client)
        assert [m['state'] for m in directory.snapshot()[0]['steer_messages']] == ['delivered'] * 2
        assert len(self.steps) == 2 and first != second

    def test_a_refused_interrupt_leaves_the_message_queued(self):
        directory, client = self.agent()
        mid = directory.queue_message('demo', 'now', 'operator', interrupt=True)['id']
        self.answers['stop'] = (1, b'a question is open in its pane\nmore\n')
        with self.run_command(client):
            self.pull(client)
            self.pull(client)   # reported once, so not tried again
        assert [argv[-1] for argv, _ in self.steps] == ['stop']
        assert self.message(directory) == dict(id=mid, state='queued', interrupt='failed',
                                               note='a question is open in its pane')
        assert directory.snapshot()[0]['status'] == 'busy'
        assert '\\nnow\\n' in self.hook(client, 'PostToolUse')
        self.pull(client)
        assert self.message(directory)['state'] == 'delivered'

    def test_a_turn_that_ended_but_did_not_restart_is_idle(self):
        directory, client = self.agent()
        directory.queue_message('demo', 'now', 'operator', interrupt=True)
        self.answers['resume'] = (1, b'\x1b[1mit went on\x07 with something else ' + b'x' * 300)
        with self.run_command(client):
            self.pull(client)
        got = self.message(directory)
        assert (got['state'], got['interrupt'], len(got['note'])) == ('queued', 'failed', 120)
        assert got['note'].startswith('[1mit went on with something else')
        assert directory.snapshot()[0]['status'] == 'idle'

    def test_a_message_that_outlived_its_turn_starts_a_new_one_once(self):
        directory, client = self.agent()
        first = directory.queue_message('demo', 'first', 'operator')['id']
        self.pull(client)
        client.call('beat', {'status': 'idle'})   # no tool call took it
        second = directory.queue_message('demo', 'second', 'operator')   # just after the turn ended
        assert second == dict(ok=True, id=second['id'], state='pending') and first != second['id']
        self.answers['resume'] = (1, b'a question is open in its pane')
        with self.run_command(client):
            assert not self.pull(client) and not self.pull(client)   # refused: a pause before the next try
            assert self.steps == [(['turn', 'resume'], 2)]
            self.answers['resume'], client.resume_at = (0, b''), 0
            assert self.pull(client) and not self.pull(client)       # started: the hook is on it, no second line
        assert self.steps == [(['turn', 'resume'], 2)] * 2
        text = json.loads(self.hook(client))['hookSpecificOutput']['additionalContext']
        assert 0 < text.index('\nfirst\n') < text.index('\nsecond\n')
        self.pull(client)
        assert [m['state'] for m in directory.snapshot()[0]['steer_messages']] == ['delivered'] * 2

    def test_the_page_can_take_a_message_for_an_idle_agent_back(self):
        for command in (True, False):
            directory, client = self.agent(command)
            assert directory.queue_message('demo', 'x', 'operator', or_pane=True)['state'] == 'pending'
            client.call('beat', {'status': 'idle'})
            assert directory.queue_message('demo', 'y', 'operator', or_pane=True) == dict(ok=True, state='idle')
            assert len(directory.snapshot()[0]['steer_messages']) == 1   # not kept here: it goes out over there
            got = directory.queue_message('demo', 'z', 'operator')['state']
            assert got == ('pending' if command else 'not_delivered')
            for path in self.tmp_path.iterdir():
                if path.is_file():
                    path.unlink()

    def test_no_interrupt_for_a_message_the_hook_already_has(self):
        directory, client = self.agent()
        mid = directory.queue_message('demo', 'now', 'operator')['id']
        self.pull(client)
        self.pull(client)
        assert '\\nnow\\n' in self.hook(client, 'PostToolUse')
        directory.interrupt('demo', mid)
        with self.run_command(client):
            self.pull(client)
        assert self.steps == [] and self.message(directory)['state'] == 'delivered'
        with self.assertRaisesRegex(Refused, 'no longer waiting'):
            directory.interrupt('demo', mid)

    def test_a_command_that_cannot_run_and_an_agent_that_never_answers(self):
        directory, client = self.agent()
        mid = directory.queue_message('demo', 'now', 'operator', interrupt=True)['id']
        with patch('viewer.clients.agentdir.subprocess.run', side_effect=FileNotFoundError):
            self.pull(client)
        assert self.message(directory)['note'] == 'the interrupt command did not run'
        directory.interrupt('demo', mid)   # a second try starts clean
        assert self.message(directory) == dict(id=mid, state='queued', interrupt='asked')
        self.now += INTERRUPT_S
        assert self.message(directory)['note'] == 'no answer from the agent'
        with self.run_command(client):
            self.pull(client)
        assert self.steps == []   # too late to end a turn for it

    def test_hook_beats_do_not_act_and_idle_agents_have_no_turn_to_end(self):
        directory, client = self.agent()
        directory.queue_message('demo', 'now', 'operator', interrupt=True)
        with self.run_command(client):
            assert client.call('beat', {'status': 'busy'})['steer_interrupt']
            assert self.steps == []
        client.call('beat', {'status': 'idle'})
        assert 'interrupt' not in directory.queue_message('demo', 'later', 'operator', interrupt=True)

    def test_only_agents_with_a_command_and_people_who_may_act(self):
        from test_viewer_ui import request
        directory, client = self.agent(command=False)
        assert not directory.snapshot()[0]['can_interrupt']
        mid = directory.queue_message('demo', 'now', 'operator')['id']
        for refused in (lambda: directory.interrupt('demo', mid),
                        lambda: directory.queue_message('demo', 'x', 'operator', interrupt=True)):
            with self.assertRaisesRegex(Refused, 'cannot be interrupted'):
                refused()
        directory.entries['demo']['caps'].append('interrupt')

        def post(route, data, act=True):
            body = json.dumps(data).encode()
            headers = 'X-Forwarded-User: operator\r\nContent-Type: application/json\r\nContent-Length: %d\r\n' % len(body)
            return request(directory, '/api/agents/demo/' + route, headers + 'X-Viewer-Can-Act: 1\r\n' * act,
                           method='POST', body=body)
        assert post('interrupt', {'id': mid}, act=False)[0] == 403
        assert 'interrupt' not in self.message(directory)
        assert post('interrupt', {'id': 'f' * 16})[0] == 409 and post('interrupt', {})[0] == 409
        status, body = post('interrupt', {'id': mid})
        assert status == 200 and json.loads(body)['interrupt'] == 'asked'
        status, body = post('steer', {'text': 'also', 'interrupt': True})
        assert status == 200 and json.loads(body)['interrupt'] == 'asked'
        for bad in ([], {'x': 1}, {'x': {'ok': 1}}, {'x': {'ok': True, 'note': 3}}):
            with self.assertRaisesRegex(ValueError, 'invalid interrupt report'):
                client.call('beat', {'steer_interrupted': bad})

    def test_register_sets_and_drops_the_command(self):
        directory, client = self.agent(command=False)

        def register(*flags):
            with patch('viewer.clients.agentdir.Client',
                       lambda path, server: Client(path, server, client.transport, client.clock)):
                main(['--state', str(client.path), 'register', '--kind', 'claude-code', '--ttl', '30', *flags])
        self.now += 1
        register('--steer-dir', client.state['steer_dir'], '--interrupt-command', "turn --prompt 'read it'")
        assert Client(client.path).state['interrupt_command'] == ['turn', '--prompt', 'read it']
        assert Client(client.path).state['page_commands'] == []
        for flags in (('--interrupt-command', 'turn', '--page-commands', 'clear,model'), ('--page-commands', 'clear')):
            with self.assertRaises(SystemExit), open(os.devnull, 'w') as quiet, patch('sys.stderr', quiet):
                register('--steer-dir', client.state['steer_dir'], *flags)
        self.now += 1
        register('--steer-dir', client.state['steer_dir'], '--interrupt-command', 'turn', '--page-commands', 'compact,clear')
        assert Client(client.path).state['page_commands'] == ['compact', 'clear']
        assert directory.snapshot()[0]['can_interrupt']
        self.now += 1
        register('--steer-dir', client.state['steer_dir'])
        assert not directory.snapshot()[0]['can_interrupt'] and directory.snapshot()[0]['can_steer_pull']
        with self.assertRaises(SystemExit), open(os.devnull, 'w') as quiet, patch('sys.stderr', quiet):
            register('--interrupt-command', 'turn')

    def test_stop_ends_the_turn_and_a_waiting_message_starts_the_next(self):
        directory, client = self.agent()
        self.pull(client)
        assert directory.snapshot()[0]['can_stop'] and 'stop' not in directory.snapshot()[0]
        mid = directory.queue_message('demo', 'then this', 'operator')['id']
        self.pull(client)
        assert directory.stop('demo') == dict(ok=True, state='asked') == directory.stop('demo')
        assert directory.snapshot()[0]['stop'] == {'state': 'asked'}
        with self.run_command(client):
            assert client.call('beat', {'status': 'busy'})['steer_stop'] and self.steps == []   # a hook does not act
            assert self.pull(client)
            # Nothing is there for a hook of the turn that is being cut off.
            assert self.steps == [(['turn', 'stop'], 0)]
            now = directory.snapshot()[0]
            assert now['status'] == 'idle' and 'stop' not in now and self.message(directory) == dict(id=mid, state='queued')
            assert self.pull(client)
        assert self.steps[1:] == [(['turn', 'resume'], 1)]
        assert '\\nthen this\\n' in self.hook(client)
        assert directory.stop('demo') == dict(ok=True, state='idle')   # no turn, nothing asked
        with self.run_command(client):
            assert not self.pull(client)

    def test_a_stop_that_fails_says_why_and_one_that_comes_late_ends_nothing(self):
        directory, client = self.agent()
        self.pull(client)
        directory.stop('demo')
        self.answers['stop'] = (1, b'a question is open\x07 in its pane\n')
        with self.run_command(client):
            assert self.pull(client) and not self.pull(client)
        assert directory.snapshot()[0]['stop'] == {'state': 'failed', 'note': 'a question is open in its pane'}
        assert directory.snapshot()[0]['status'] == 'busy'
        directory.stop('demo')   # again: starts clean
        assert directory.snapshot()[0]['stop'] == {'state': 'asked'}
        self.now += INTERRUPT_S
        assert directory.snapshot()[0]['stop'] == {'state': 'failed', 'note': 'no answer from the agent'}
        directory.stop('demo')
        client.call('beat', {'status': 'idle'})   # it ended by itself
        client.call('beat', {'status': 'busy'})
        self.steps.clear()
        with self.run_command(client):
            assert not self.pull(client)
        assert self.steps == [] and 'stop' not in directory.snapshot()[0]
        for bad in ([], {'ok': 1}, {'ok': True, 'note': 3}):
            with self.assertRaisesRegex(ValueError, 'invalid stop report'):
                client.call('beat', {'steer_stopped': bad})

    def test_stop_needs_a_client_that_knows_it_and_a_person_who_may_act(self):
        from test_viewer_ui import request
        directory, client = self.agent()
        del directory.entries['demo']['stops']   # a client from before Stop never says so
        assert not directory.snapshot()[0]['can_stop'] and directory.snapshot()[0]['can_interrupt']
        with self.assertRaisesRegex(Refused, 'cannot be stopped'):
            directory.stop('demo')
        self.pull(client)

        def post(act):
            headers = 'X-Forwarded-User: operator\r\nContent-Type: application/json\r\nContent-Length: 2\r\n'
            return request(directory, '/api/agents/demo/stop', headers + 'X-Viewer-Can-Act: 1\r\n' * act, method='POST', body=b'{}')[0]
        assert post(False) == 403 and 'stop' not in directory.snapshot()[0]
        assert post(True) == 200 and directory.snapshot()[0]['stop'] == {'state': 'asked'}
        assert not self.agent_without_command()['can_stop']

    def test_a_command_is_typed_once_for_an_idle_agent_that_allows_it(self):
        directory, client = self.agent()
        self.pull(client)
        assert directory.snapshot()[0]['can_command'] == []
        with self.assertRaisesRegex(Refused, 'does not offer clear'):
            directory.command('demo', 'clear')
        client.state['page_commands'] = ['compact']
        self.answers.update(compact=(0, b''), clear=(0, b''))
        self.pull(client)
        assert directory.snapshot()[0]['can_command'] == ['compact']
        for what, why in (('clear', 'does not offer clear'), ('model', 'unknown command'), ({}, 'unknown command'), ('compact', 'is working')):
            with self.assertRaisesRegex(Refused, why):
                directory.command('demo', what)
        client.call('beat', {'status': 'idle'})
        assert directory.command('demo', 'compact') == dict(ok=True, state='asked') == directory.command('demo', 'compact')
        assert directory.snapshot()[0]['command'] == dict(what='compact', state='asked')
        reply = client.call('beat')   # a hook does not act
        with self.run_command(client):
            with patch.object(client, 'call', side_effect=OSError), self.assertRaises(OSError):
                client.interrupts(reply)   # typed, but the report is lost
            assert self.steps == [(['turn', 'compact'], 0)] and self.pull(client) and not self.pull(client)
        assert len(self.steps) == 1 and 'command' not in directory.snapshot()[0]
        # The directory cannot have more typed than the agent allows.
        with self.run_command(client):
            client.interrupts({'steer_command': {'id': 'x', 'what': 'clear'}})
        assert len(self.steps) == 1 and client.state['commanded']['note'] == 'this agent does not allow it'
        directory.command('demo', 'compact')
        reply = client.call('beat')
        with patch.object(client, 'run_interrupt', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            client.interrupts(reply)   # the process ends in the middle: not typed a second time
        assert self.pull(client) and directory.snapshot()[0]['command']['note'] == 'nobody knows whether it was typed'

    def test_a_command_waits_for_nothing_else(self):
        directory, client = self.agent()
        client.state['page_commands'] = ['compact', 'clear']
        self.answers['clear'] = (1, b'there is unsent text in its prompt\n')
        client.call('beat', {'status': 'idle'})
        failed = lambda: directory.snapshot()[0]['command']
        directory.command('demo', 'clear')
        with self.assertRaisesRegex(Refused, 'last command'):
            directory.command('demo', 'compact')
        with self.run_command(client):
            self.pull(client)
        assert failed() == dict(what='clear', state='failed', note='there is unsent text in its prompt')
        directory.command('demo', 'clear')
        client.call('beat', {'status': 'busy'})   # an old click must not hit what it does next
        client.call('beat', {'status': 'idle'})
        assert failed()['note'] == 'it started on something else' and 'steer_command' not in client.call('beat')
        directory.command('demo', 'clear')
        self.now += INTERRUPT_S
        client.call('beat', {'status': 'idle'})
        assert failed()['note'] == 'no answer from the agent'
        directory.queue_message('demo', 'read this first', 'operator')
        entry = directory.entries['demo']
        for state in ('pending', 'queued', 'waking'):
            entry['messages'][-1]['state'] = state
            with self.assertRaisesRegex(Refused, 'message still waits'):
                directory.command('demo', 'clear')
        entry['messages'].clear()
        for key in ('compacting', 'ask'):
            entry[key] = {}
            with self.assertRaisesRegex(Refused, 'it is working'):
                directory.command('demo', 'clear')
            del entry[key]
        assert directory.command('demo', 'clear')['state'] == 'asked'
        for bad in ([], {'ok': 1}, {'ok': True, 'note': 3}):
            with self.assertRaisesRegex(ValueError, 'invalid command report'):
                client.call('beat', {'steer_commanded': bad})

    def test_a_command_nobody_saw_taken_is_only_sent(self):
        directory, client = self.agent()
        client.state['page_commands'] = ['compact']
        client.call('beat', {'status': 'idle'})
        shown = lambda: directory.snapshot()[0].get('command')
        self.answers['compact'] = (0, b'its pane did not show whether it was taken\n')
        directory.command('demo', 'compact')
        first = directory.entries['demo']['command']['id']
        with self.run_command(client):
            assert self.pull(client) and not self.pull(client)
        assert shown() == dict(what='compact', state='sent', note='its pane did not show whether it was taken')
        assert directory.command('demo', 'compact')['state'] == 'asked'   # it does not stand in the way of the next one
        client.call('beat', {'steer_commanded': {'id': first, 'ok': True, 'note': ''}})
        assert shown() == dict(what='compact', state='asked'), 'the report of an older click'
        with self.run_command(client):
            self.pull(client)
        assert shown()['state'] == 'sent'
        self.now += INTERRUPT_S
        client.call('beat', {'status': 'idle'})
        assert shown() is None

    def test_a_command_needs_a_person_who_may_act(self):
        from test_viewer_ui import request
        directory, client = self.agent()
        client.state['page_commands'] = ['clear']
        client.call('beat', {'status': 'idle'})
        body = b'{"what": "clear"}'

        def post(act, kind='application/json'):
            headers = 'X-Forwarded-User: operator\r\nContent-Type: %s\r\nContent-Length: %d\r\n' % (kind, len(body))
            return request(directory, '/api/agents/demo/command', headers + 'X-Viewer-Can-Act: 1\r\n' * act, method='POST', body=body)[0]
        assert post(False) == 403 and post(True, 'text/plain') == 415 and 'command' not in directory.snapshot()[0]
        assert post(True) == 200 and directory.snapshot()[0]['command'] == dict(what='clear', state='asked')

    def agent_without_command(self):
        (self.tmp_path / 'other').mkdir()
        self.tmp_path = self.tmp_path / 'other'
        directory, client = self.agent(command=False)
        self.pull(client)
        return directory.snapshot()[0]


class Pane:
    """A Claude Code pane: screens by name, then its prompt once something is typed. `typed_screen` names a recording to
    show meanwhile, `above` is what stands over the prompt by then, `enter` is what Enter leaves in the prompt."""
    def __init__(self, *screens, after=(), echo=None, copy=True, typed_screen=None, above=None, enter='', style='%s'):
        self.screens, self.after, self.echo, self.copy = list(screens), list(after), echo, copy
        self.typed_screen, self.above, self.enter, self.style = typed_screen, above, enter, style
        self.keys, self.typed = [], ''

    def pane_facts(self, name):
        return PaneFacts(dead=False, pid=1, command='claude', width=80, height=24, path='/')

    def exit_copy_mode(self, name):
        return self.copy

    def capture_styled(self, name):
        def screen(name):
            return (PANES / (name + '.txt')).read_text(encoding='utf-8').replace('{NBSP}', '\u00a0')
        if self.typed and self.typed_screen:
            return screen(self.typed_screen)
        if self.typed:
            above = self.above or ClaudeCodeClassifier().above_prompt(screen(self.screens[-1]))
            return above + '\n' + '─' * 40 + '\n❯ ' + self.style % self.typed + '\n' + '─' * 40 + '\n'
        return screen(self.screens.pop(0) if len(self.screens) > 1 else self.screens[0])

    def send_keys(self, name, *keys):
        self.keys += keys
        if keys == ('Escape',) and self.after:
            self.screens = self.after
        elif 'BSpace' in keys:
            self.typed = self.typed[:-len(keys)]
        elif keys == ('Enter',):
            self.typed = self.enter
        return True

    def send_literal(self, name, text):
        self.keys.append(text)
        self.typed = text if self.echo is None else self.echo
        return True


class TmuxTurn(ViewerTest):
    def turn(self, pane, step):
        clock = iter(range(1000))
        try:
            return getattr(tmux_turn.Turn(pane, 'demo', clock=lambda: next(clock), sleep=lambda s: None), step)()
        except tmux_turn.Refused as exc:
            return str(exc)

    def test_escape_only_on_a_running_turn(self):
        pane = Pane('busy-ruled', after=['busy-ruled', 'idle-ruled'])
        assert self.turn(pane, 'stop') is None and pane.keys == ['Escape']
        pane = Pane('idle-ruled')
        assert self.turn(pane, 'stop') is None and pane.keys == []
        for screen, why in (('dialog-permission', 'a question is open in its pane'),
                            ('dialog-question', 'a question is open in its pane'),
                            ('unsent-ruled', 'there is unsent text in its prompt'),
                            ('unknown-shell', 'its pane could not be read')):
            for step in ('stop', 'resume'):
                pane = Pane(screen)
                assert self.turn(pane, step) == why and pane.keys == [], (screen, step)
        assert self.turn(Pane('busy-ruled', copy=False), 'stop') == 'its pane could not be reached'

    def test_a_turn_that_does_not_end_gets_one_escape(self):
        pane = Pane('busy-ruled')
        assert self.turn(pane, 'stop') == 'it kept working after the interrupt' and pane.keys == ['Escape']
        pane = Pane('busy-ruled', after=['dialog-permission'])
        assert self.turn(pane, 'stop') == 'a question is open in its pane' and pane.keys == ['Escape']

    def test_a_background_task_is_not_a_turn(self):
        pane = Pane('idle-ruled')
        with patch.object(pane, 'capture_styled', lambda name: '─' * 40 + '\n❯ ' + pane.typed + '\n' + '─' * 40 + '\n  1 shell\n'):
            assert self.turn(pane, 'stop') is None and pane.keys == []
            assert self.turn(pane, 'resume') is None and pane.keys == [PROMPT, 'Enter']

    def test_resume_submits_only_its_own_line(self):
        pane = Pane('idle-ruled')
        assert self.turn(pane, 'resume') is None and pane.keys == [PROMPT, 'Enter']
        assert self.turn(Pane('busy-ruled'), 'resume') == 'it went on with something else'
        # Half a line is ours to take back; with somebody else's words in it the prompt is left alone.
        pane = Pane('idle-ruled', echo=PROMPT[:9])
        assert 'did not take the line' in self.turn(pane, 'resume')
        assert 'Enter' not in pane.keys and 'BSpace' in pane.keys
        pane = Pane('idle-ruled', echo='my own words ' + PROMPT)
        assert 'did not take the line' in self.turn(pane, 'resume') and pane.keys == [PROMPT]

    def test_compact_and_clear_go_only_into_an_empty_idle_prompt(self):
        for step in ('compact', 'clear'):
            pane = Pane('idle-ruled')
            assert self.turn(pane, step) is None and pane.keys == ['/' + step, 'Enter']
            for screen in ('busy-ruled', 'dialog-permission', 'unsent-ruled', 'unknown-shell'):
                pane = Pane(screen)
                assert self.turn(pane, step) and pane.keys == [], (screen, step)
            pane = Pane('idle-ruled', echo='/clear-something-else')
            assert 'did not take the line' in self.turn(pane, step) and 'Enter' not in pane.keys

    def test_a_refusal_takes_back_exactly_its_own_word(self):
        # As recorded: the list of commands hides the prompt's upper rule in a pane of 9 rows.
        pane = Pane('idle-before-command-list', typed_screen='unsent-command-list')
        assert self.turn(pane, 'compact') is None and pane.keys == ['/compact', 'Enter']
        pane = Pane('idle-before-command-list', typed_screen='unknown-command-list-short')
        assert self.turn(pane, 'compact') == 'its prompt did not take the line'
        assert pane.keys == ['/compact'] + ['BSpace'] * 8 and pane.typed == ''
        # Not exactly the word, or partly drawn dim: no Enter.
        for style in ('\x1b[2m/\x1b[0m%.0s\x1b[39mcompact', '%s\n─── x'):
            pane = Pane('idle-ruled', style=style)
            assert self.turn(pane, 'compact') == 'its prompt did not take the line' and 'Enter' not in pane.keys, style
        # Older versions draw a box around the prompt, where its exact text cannot be read.
        pane = Pane('idle-boxed')
        box = '╭' + '─' * 40 + '╮\n│ > %-37s │\n╰' + '─' * 40 + '╯\n'
        with patch.object(pane, 'capture_styled', lambda name: '● Done.\n' + box % pane.typed):
            assert self.turn(pane, 'compact') == 'its prompt did not take the line' and 'Enter' not in pane.keys
        # Somebody else is typing there: nothing of theirs is touched, and half a command may be theirs too.
        for echo in ('hello/compact', '/compact now', '/c'):
            pane = Pane('idle-ruled', echo=echo)
            assert self.turn(pane, 'compact') == 'its prompt did not take the line'
            assert pane.keys == ['/compact'] and pane.typed == echo
        # A program that is not Claude Code gets no keys, whatever is still on its screen.
        pane = Pane('idle-ruled', typed_screen='unknown-command-list-short')
        facts = [pane.pane_facts('demo')]
        with patch.object(pane, 'pane_facts', lambda name: facts[0]._replace(command='bash' if pane.typed else 'claude')):
            assert self.turn(pane, 'compact') and pane.keys == ['/compact']

    def test_no_enter_once_a_turn_has_started(self):
        # As recorded: with text in the prompt neither the footer nor a spinner says that an answer is being written.
        pane = Pane('idle-before-command-list', typed_screen='unsent-command-list-in-a-turn')
        assert self.turn(pane, 'compact') == 'it went on with something else'
        assert pane.keys == ['/compact'] + ['BSpace'] * 8 and pane.typed == ''
        pane = Pane('idle-ruled')
        capture = pane.capture_styled
        with patch.object(pane, 'capture_styled', lambda name: capture(name) + ('  esc to interrupt\n' if pane.typed else '')):
            assert self.turn(pane, 'compact') == 'it went on with something else' and 'Enter' not in pane.keys
        for step, count in (('clear', 6), ('resume', len(PROMPT))):
            for above in ('❯ go on\n\n✻ Pondering…', '❯ go on\n\n● Sure.'):
                pane = Pane('idle-ruled', above=above)
                assert self.turn(pane, step) == 'it went on with something else', (step, above)
                assert 'Enter' not in pane.keys and pane.keys[1:] == ['BSpace'] * count

    def test_clear_needs_to_see_that_nothing_runs(self):
        assert self.turn(Pane('busy-background-shell'), 'compact') is None
        pane = Pane('busy-background-shell')
        assert self.turn(pane, 'clear') == 'a background command still runs in it' and pane.keys == []
        assert self.turn(Pane('idle-ruled', above='\n'), 'compact') is None
        pane = Pane('idle-ruled', above='\n')
        assert self.turn(pane, 'clear') == 'its pane is too short to see what it does'
        assert 'Enter' not in pane.keys and pane.typed == ''

    def test_a_command_counts_as_taken_only_when_the_prompt_let_go_of_it(self):
        pane = Pane('idle-ruled', enter='/compact')
        assert self.turn(pane, 'compact') == 'its prompt kept the line after Enter'
        assert pane.keys == ['/compact', 'Enter'] + ['BSpace'] * 8
        assert self.turn(Pane('idle-ruled', enter='next thing'), 'compact') is None
        for left in ('dialog-permission', 'unknown-shell'):
            pane = Pane('idle-ruled')
            capture = pane.capture_styled
            with patch.object(pane, 'capture_styled', lambda name: Pane(left).capture_styled(name) if 'Enter' in pane.keys else capture(name)):
                assert self.turn(pane, 'compact') == 'its pane did not show whether it was taken'
            assert pane.keys == ['/compact', 'Enter']

    def test_the_page_knows_the_line(self):
        # Else the line that starts a turn shows as a message somebody typed.
        script = (Path(tmux_turn.__file__).parent.parent / 'ui.js').read_text()
        assert "const RESUME_LINE = '%s';" % PROMPT in script

    def test_command_line(self):
        import contextlib
        import io
        out = io.StringIO()
        with patch('fleetctl.tmux.TmuxRuntime', lambda socket: Pane('dialog-question')), contextlib.redirect_stdout(out):
            assert tmux_turn.main(['--socket', '/run/x.sock', '--session', 'demo', 'stop']) == 1
            for note in (None, 'its pane did not show whether it was taken'):
                with patch.object(tmux_turn.Turn, 'compact', lambda self: note):
                    assert tmux_turn.main(['--session', 'demo', 'compact']) == 0
        assert out.getvalue() == 'a question is open in its pane\nits pane did not show whether it was taken\n'
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            tmux_turn.main(['--session', 'demo', '--prompt', 'two\nlines', 'resume'])

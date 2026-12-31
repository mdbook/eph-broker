"""The PermissionRequest hook that answers from the Agents tab (viewer/ask.py), run as the hook it is."""
import contextlib
import http.client
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest

import prompts
import sign
from viewer import ask, auth
from viewer.clients.agentdir import Client
from viewer.directory import ANSWER_S, ASK_CHARS, Directory, Refused
from viewer.server import AgentServer, UIAuth, UnixServer, handler
from viewer_support import KEY, ViewerTest

HOOK = Path(ask.__file__)
BASH = {'tool_name': 'Bash', 'tool_input': {'command': 'date', 'description': 'Look at the clock'}}
RULE = {'type': 'addRules', 'rules': [{'toolName': 'Bash', 'ruleContent': 'date:*'}], 'behavior': 'allow', 'destination': 'localSettings'}
QUESTION = {'tool_name': 'AskUserQuestion', 'tool_input': {'questions': [
    {'question': 'Which disk?', 'header': 'Disk', 'options': [{'label': 'Old', 'description': 'Slow'}, {'label': 'New'}]}]}}


@pytest.fixture
def hook(tmp_path):
    running = []

    def start(event, *args):
        proc = subprocess.Popen([sys.executable, '-I', str(HOOK), str(tmp_path), *args], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, text=True)
        proc.stdin.write(json.dumps(dict({'hook_event_name': 'PermissionRequest'}, **event)))
        proc.stdin.close()
        running.append(proc)
        return proc
    yield start
    for proc in running:
        proc.kill()
        proc.wait()
        proc.stdout.close()


def asked(root, wanted=True):
    for _ in range(100):
        found = ask.current(root)
        if bool(found) == wanted:
            return found
        time.sleep(0.05)
    raise AssertionError('no question' if wanted else 'the question stayed')


def said(proc):
    out = proc.stdout.read()
    assert proc.wait(10) == 0
    return json.loads(out)['hookSpecificOutput']['decision'] if out else None


def test_yes_runs_exactly_what_was_shown(tmp_path, hook):
    proc = hook(BASH)
    seen = asked(tmp_path)
    assert (seen['title'], seen['cmd'], seen['why']) == ('Run this command?', 'date', 'Look at the clock')
    assert [o['label'] for o in seen['options']] == ['Yes', 'No']
    ask.give(tmp_path, {'id': seen['id'], 'pick': 0, 'updatedInput': {'command': 'rm x'}, 'updatedPermissions': [RULE]})
    assert said(proc) == {'behavior': 'allow'}
    assert ask.current(tmp_path) is None and not list((tmp_path / 'asks').iterdir())


def test_no_with_and_without_words(tmp_path, hook):
    proc = hook(BASH)
    ask.give(tmp_path, {'id': asked(tmp_path)['id'], 'pick': 1})
    assert said(proc) == {'behavior': 'deny', 'message': 'The user said no.'}
    proc = hook(BASH)
    ask.give(tmp_path, {'id': asked(tmp_path)['id'], 'text': ' use uptime '})
    assert said(proc) == {'behavior': 'deny', 'message': 'The user said no and wrote: use uptime'}


def test_no_standing_rule_is_offered():
    shown, decide = ask.read(dict(BASH, permission_suggestions=[RULE]))
    assert [o['label'] for o in shown['options']] == ['Yes', 'No'] and decide == [{'behavior': 'allow'}, None]


def test_what_claude_code_suggests_is_offered_when_asked_for(tmp_path, hook):
    proc = hook(dict(BASH, permission_suggestions=[RULE]), '--offer-rules')
    seen = asked(tmp_path)
    assert [o['label'] for o in seen['options']] == ['Yes', "Yes, and don't ask again", 'No']
    assert seen['options'][1]['note'] == 'Bash(date:*), saved for this folder'
    ask.give(tmp_path, {'id': seen['id'], 'pick': 1})
    assert said(proc) == {'behavior': 'allow', 'updatedPermissions': [RULE]}
    for given, want in (({'pick': 0}, {'behavior': 'allow'}), ({'pick': 2}, {'behavior': 'deny', 'message': 'The user said no.'})):
        proc = hook(dict(BASH, permission_suggestions=[RULE]), '--offer-rules')
        ask.give(tmp_path, dict(given, id=asked(tmp_path)['id']))
        assert said(proc) == want
    assert said(hook(BASH, '--offer-rule')) is None   # a typing mistake leaves it to the pane


def test_a_plan_with_a_say_in_its_edits():
    modes = [{'type': 'setMode', 'mode': m, 'destination': 'session'} for m in ('acceptEdits', 'default', 'bypassPermissions', 'auto', 'dontAsk')]
    event = {'tool_name': 'ExitPlanMode', 'tool_input': {'plan': 'x'}, 'permission_suggestions': modes}
    seen, decide = ask.read(event, rules=True)
    assert [o['label'] for o in seen['options']] == ['Yes, go ahead', "Yes, and don't ask before edits", 'Yes, but ask before each edit', 'Change the plan']
    assert decide[2] == {'behavior': 'allow', 'updatedInput': {'plan': 'x'}, 'updatedPermissions': [modes[1]]} and decide[3] is None


@pytest.mark.parametrize('update', [
    dict(RULE, behavior='deny'), dict(RULE, type='replaceRules'), dict(RULE, type='removeRules'), dict(RULE, destination='elsewhere'),
    dict(RULE, extra=1), dict(RULE, rules=[]), dict(RULE, rules=[dict(RULE['rules'][0], more=1)]), dict(RULE, rules='Bash'),
    dict(RULE, rules=[{'toolName': 'Bash', 'ruleContent': 'x' * 600}]), {'type': 'addDirectories', 'directories': ['/'], 'destination': 'session'}, 'x', None])
def test_a_suggestion_it_cannot_spell_out_is_left_out(update):
    seen, decide = ask.read(dict(BASH, permission_suggestions=[update, RULE]), rules=True)
    assert len(seen['options']) == 3 and decide[1]['updatedPermissions'] == [RULE]


def test_rules_never_reach_a_stopped_call_or_a_question():
    assert ask.read(dict(BASH, permission_suggestions=[RULE], permission_mode='bypassPermissions'), rules=True)[1] == []
    assert len(ask.read(dict(QUESTION, permission_suggestions=[RULE]), rules=True)[0]['options']) == 2
    seen, decide = ask.read(dict(BASH, permission_suggestions=[dict(RULE, rules=[{'toolName': 'Bash'}])] * 20), rules=True)
    assert seen['options'][1]['note'].startswith('Every use of Bash, ') and len(seen['options']) == len(decide) == ask.OPTIONS


def test_a_call_that_a_gate_stopped_is_shown_but_not_answered():
    shown, decide = ask.read(dict(BASH, permission_mode='bypassPermissions'))
    assert shown['cmd'] == 'date' and shown['pane'] and shown['options'] == [] and decide == []
    assert ask.read(dict(QUESTION, permission_mode='bypassPermissions'))[0]['options']


def test_question_by_option_and_in_own_words(tmp_path, hook):
    for answer, text in (({'pick': 1}, 'New'), ({'text': 'Neither'}, 'Neither')):
        proc = hook(QUESTION)
        seen = asked(tmp_path)
        assert seen['free'] and seen['title'] == 'Which disk?' and seen['options'][0] == {'label': 'Old', 'note': 'Slow'}
        ask.give(tmp_path, dict(answer, id=seen['id']))
        got = said(proc)
        assert got['updatedInput'] == dict(QUESTION['tool_input'], answers={'Which disk?': text})


def test_plan():
    event = {'tool_name': 'ExitPlanMode', 'tool_input': {'plan': '1. Look\n2. Do', 'planFilePath': '/x'}}
    shown, decide = ask.read(event)
    assert shown['plan'] == '1. Look\n2. Do'
    assert ask.decision(shown['options'], decide, {'pick': 0}) == {'behavior': 'allow', 'updatedInput': event['tool_input']}
    assert ask.decision(shown['options'], decide, {'text': 'less'})['behavior'] == 'deny'


@pytest.mark.parametrize('event', [
    dict(QUESTION, tool_input={'questions': QUESTION['tool_input']['questions'] * 2}),
    dict(QUESTION, tool_input={'questions': [dict(QUESTION['tool_input']['questions'][0], multiSelect=True)]}),
    dict(BASH, tool_input={'command': 'echo ' + 'x' * ask.DETAIL_CHARS}),
    dict(BASH, tool_name='x' * ask.DETAIL_CHARS),
    dict(QUESTION, tool_input={'questions': [dict(QUESTION['tool_input']['questions'][0], options=[{'label': 'x' * ask.DETAIL_CHARS}])]}),
    {'tool_name': 'Write', 'tool_input': {'file_path': '/x' * ask.DETAIL_CHARS, 'content': ''}},
    {'tool_name': 'Edit', 'tool_input': {'file_path': '/x' * ask.DETAIL_CHARS, 'old_string': 'a', 'new_string': 'b'}}])
def test_left_to_the_pane(event):
    shown, decide = ask.read(event)
    assert shown['options'] == [] and decide == [] and 'cmd' not in shown
    assert ask.decision(shown['options'], decide, {'pick': 0}) is None


def test_what_a_yes_depends_on_is_never_cut():
    path = '/srv/app/' + './' * 2000 + '../../etc/profile'
    for name, data in (('Write', {'content': 'x'}), ('Edit', {'old_string': 'a', 'new_string': 'b'})):
        seen = ask.read({'tool_name': name, 'tool_input': dict(data, file_path=path)})[0]
        assert seen['why'] == path and seen['options']
    assert ask.read({'tool_name': 'mcp__' + 'x' * 900 + '__drop', 'tool_input': {}})[0]['title'].endswith('__drop?')
    more = ask.read({'tool_name': 'Write', 'tool_input': {'file_path': '/x', 'content': 'y', 'mode': '0777'}})[0]
    assert '0777' in more['detail'] and '/x' in more['detail']
    long = dict(QUESTION['tool_input']['questions'][0], question='q' * 1500 + '?', options=[{'label': 'l' * 400 + '!', 'description': 'd' * 700 + '!'}])
    seen = ask.read(dict(QUESTION, tool_input={'questions': [long]}))[0]
    assert (seen['title'][-1], seen['options'][0]['label'][-1], seen['options'][0]['note'][-1]) == ('?', '!', '!')


def test_nothing_hides_in_what_is_shown():
    assert ask.shown('a\u115f\u1160\u2800\u3164\uffa0\u034f\ufe01') == 'a\\u115f\\u1160\\u2800\\u3164\\uffa0\\u034f\\ufe01'
    assert ask.shown('caf\u00e9 cafe\u0301') == 'caf\u00e9 cafe\u0301'
    every = ''.join(map(chr, range(sys.maxunicode + 1)))
    assert ask.BLANK == prompts.UNSEEN and ask.shown(every) == sign.visible(every), 'the hook and eph-broker sign hide the same'
    shown, _ = ask.read(dict(BASH, tool_input={'command': 'ls ' + chr(8238) + 'txt.x\x1b[2K\nrm', 'dangerouslyDisableSandbox': True}))
    assert shown['cmd'] == 'ls \\u202e' + 'txt.x\\x1b[2K\nrm' and 'dangerouslyDisableSandbox' in shown['detail']


def test_wrong_answers_change_nothing(tmp_path, hook):
    proc = hook(BASH)
    mid = asked(tmp_path)['id']
    for answer in ({'id': 'f' * 16, 'pick': 0}, {'id': '../x', 'pick': 0}, {'id': mid, 'pick': 7}, {'id': mid, 'pick': True},
                   {'id': mid, 'text': '  '}, {'id': mid}):
        ask.give(tmp_path, answer)
        time.sleep(0.4)
        assert proc.poll() is None and ask.current(tmp_path)['id'] == mid


def test_a_killed_hook_takes_its_question_along(tmp_path, hook):
    proc = hook(BASH)
    asked(tmp_path)
    proc.kill()
    proc.wait()
    asked(tmp_path, wanted=False)
    assert not list((tmp_path / 'asks').iterdir())


def test_the_oldest_question_comes_first(tmp_path, hook):
    first = hook(BASH)
    mid = asked(tmp_path)['id']
    hook(QUESTION)
    time.sleep(0.5)
    assert ask.current(tmp_path)['id'] == mid
    ask.give(tmp_path, {'id': mid, 'pick': 0})
    assert said(first)
    assert asked(tmp_path)['kind'] == 'question'


def test_other_events_and_subagents_are_not_its_business(tmp_path, hook):
    for event in (dict(BASH, agent_id='a1'), dict(BASH, hook_event_name='PreToolUse'), {'tool_name': 'Bash'}):
        assert said(hook(event)) is None
    assert ask.current(tmp_path) is None


class Way(ViewerTest):
    """From the hook through client and directory to the page, and back."""
    def setUp(self):
        super().setUp()
        self.now = 100
        self.directory = Directory(KEY, self.tmp_path, clock=lambda: self.now)
        self.client = Client(self.tmp_path / 'demo.json', transport=self.directory.request, clock=lambda: self.now * 10 ** 9)
        self.client.call('enroll', dict(name='demo', token=auth.mint(KEY, 'demo', clock=lambda: 100)))
        self.steer = self.client.state['steer_dir'] = str(self.tmp_path / 'steer')
        self.client.call('register', dict(name='demo', kind='claude-code', caps=[], ttl=30))
        self.client.call('beat', {'status': 'busy'})

    def hook(self, event):
        proc = subprocess.Popen([sys.executable, '-I', str(HOOK), self.steer], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        proc.stdin.write(json.dumps(dict({'hook_event_name': 'PermissionRequest'}, **event)))
        proc.stdin.close()
        asked(self.steer)
        self.client.call('beat')
        return proc

    def seen(self):
        return self.directory.snapshot()[0].get('ask')

    def test_there_and_back(self):
        assert self.seen() is None
        proc = self.hook(BASH)
        shown = self.seen()
        assert shown['cmd'] == 'date' and shown['age'] < 5 and not shown['masked'] and 'answered' not in shown
        assert self.directory.answer('demo', {'id': shown['id'], 'pick': 0}) == {'ok': True}
        assert self.seen()['answered'] == 'sent'
        with pytest.raises(Refused, match='already'):
            self.directory.answer('demo', {'id': shown['id'], 'pick': 1})
        self.client.call('beat')
        assert said(proc) == {'behavior': 'allow'}
        self.client.call('beat')
        assert self.seen() is None and 'answer' not in self.directory.entries['demo']
        with pytest.raises(Refused, match='no longer'):
            self.directory.answer('demo', {'id': shown['id'], 'pick': 0})

    def test_an_old_yes_never_reaches_a_later_question(self):
        self.hook(BASH).kill()
        first = self.seen()['id']
        self.directory.answer('demo', {'id': first, 'pick': 0})
        asked(self.steer, wanted=False)
        proc = self.hook(BASH)
        assert self.seen()['id'] != first and 'answered' not in self.seen()
        self.client.call('beat')
        time.sleep(0.5)
        assert proc.poll() is None

    def test_an_answer_nobody_took_can_be_given_again(self):
        proc = self.hook(BASH)
        mid = self.seen()['id']
        self.directory.answer('demo', {'id': mid, 'pick': 0})
        self.now += ANSWER_S
        assert self.seen()['answered'] == 'failed'
        self.client.call('beat')
        time.sleep(0.5)
        assert proc.poll() is None
        self.directory.answer('demo', {'id': mid, 'text': 'not now'})
        self.client.call('beat')
        assert said(proc)['message'].endswith('not now')

    def test_secrets_are_masked_and_the_page_is_told(self):
        self.hook(dict(BASH, tool_input={'command': 'curl -H "Authorization: Bearer ' + 'a1B2' * 10 + '" x'}))
        assert 'a1B2a1B2' not in json.dumps(self.seen()) and self.seen()['masked']

    def test_a_masked_question_is_answered_in_the_pane(self):
        yes = dict(id='a' * 16, age=1, free=True, options=[dict(label='Yes'), dict(label='No', no=True)])
        for part in (dict(cmd='API_KEY=$(curl https://example.com/x) make'), dict(cmd='API_KEY=`curl https://example.com/x` make'),
                     dict(detail='-a\n+password = "' + 'a1B2' * 10 + '"', diff=True), dict(plan='Set API_KEY=' + 'a1B2' * 10),
                     dict(why='for API_KEY=' + 'a1B2' * 10), dict(title='API_KEY=' + 'a1B2' * 10),
                     dict(options=[dict(label='Yes', note='API_KEY=' + 'a1B2' * 10), dict(label='No', no=True)]),
                     dict(options=[dict(label='API_KEY=' + 'a1B2' * 10), dict(label='No', no=True)])):
            self.directory.entries['demo']['ask'] = dict(self.directory._asked(dict(yes, **part)), at=self.now)
            shown = self.seen()
            assert shown['masked'] and shown['options'] == [] and shown['pane'].startswith('Part of this is hidden'), part
            for given in ({'pick': 0}, {'pick': 1}, {'text': 'go on'}):
                with pytest.raises(Refused):
                    self.directory.answer('demo', dict(given, id='a' * 16))
        assert len(self.directory._asked(dict(yes, cmd='date'))['options']) == 2

    def test_json_with_nothing_to_hide_can_be_answered(self):
        yes = dict(id='a' * 16, age=1, options=[dict(label='Yes')])
        for data in ({'title': 'h' + chr(233) + 'llo', 'n': 1, 'list': [], 'more': {}}, {'run_in_background': True}):
            detail = json.dumps(data, ensure_ascii=False, indent=1)
            shown = self.directory._asked(dict(yes, detail=detail))
            assert shown['options'] and not shown['masked'] and shown['detail'] == detail
        for detail in (json.dumps({'password': 'a1B2' * 10}), '{"a": "API_KEY=%s", "a": 1}' % ('a1B2' * 10)):
            shown = self.directory._asked(dict(yes, detail=detail))
            assert shown['masked'] and not shown['options'] and 'a1B2a1B2' not in shown['detail']

    def test_bad_answers_and_bad_questions(self):
        self.hook(BASH)
        mid = self.seen()['id']
        for data in ({}, {'pick': 2}, {'pick': True}, {'pick': -1}, {'text': ' '}, {'text': 'x' * 4001}):
            with pytest.raises(Refused):
                self.directory.answer('demo', dict(data, id=mid))
        for bad in ('x', {'id': '../x', 'options': [], 'age': 1}, {'id': mid, 'options': ['Yes'], 'age': 1},
                    {'id': mid, 'options': [], 'age': 1, 'cmd': 'x' * ASK_CHARS}):
            with pytest.raises(Refused, match='invalid question'):
                self.directory._asked(bad)

    def test_the_longest_question_fits_in_any_script(self):
        serve = AgentServer(('127.0.0.1', 0), handler(self.directory, agent_api=True))
        threading.Thread(target=serve.serve_forever, daemon=True).start()
        self.addCleanup(serve.server_close)
        self.addCleanup(serve.shutdown)
        self.client.server, self.client.transport = 'http://127.0.0.1:%d' % serve.server_address[1], self.client.http
        for sign in (chr(128512), '計', '"'):
            self.hook({'tool_name': 'ExitPlanMode', 'tool_input': {'plan': sign * (ask.DETAIL_CHARS - 200)}}).kill()   # the rest is its title and answers
            assert self.seen()['plan'] == sign * (ask.DETAIL_CHARS - 200) and self.seen()['options']
            asked(self.steer, wanted=False)

    def test_only_listed_people_may_answer(self):
        proc = self.hook(BASH)
        serve = UnixServer(str(self.tmp_path / 'ui.sock'), handler(self.directory, auth=UIAuth(header='X-Viewer-User')))
        threading.Thread(target=serve.serve_forever, daemon=True).start()
        self.addCleanup(serve.server_close)
        self.addCleanup(serve.shutdown)

        def call(method, path, user='kim', act='1', body=None):
            conn = http.client.HTTPConnection('localhost', timeout=10)
            conn.sock = socket.socket(socket.AF_UNIX)
            conn.sock.connect(str(self.tmp_path / 'ui.sock'))
            with contextlib.suppress(BrokenPipeError):   # a refusal can come, and the socket close, before the body is sent
                conn.request(method, path, body and json.dumps(body), {'X-Viewer-User': user, 'X-Viewer-Can-Act': act,
                                                                       'Content-Type': 'application/json'})
            reply = conn.getresponse()
            data = json.loads(reply.read())
            conn.close()
            return reply.status, data
        yes = {'id': self.seen()['id'], 'pick': 0}
        for users, user, act in (('', 'kim', '1'), ('sam', 'kim', '1'), ('kim', 'kim', '0'), ('kim', 'Kim', '1')):
            with patch.dict(os.environ, AGENTDIR_ANSWER_USERS=users):
                assert call('GET', '/api/agents', user, act)[1]['agents'][0]['ask']['can'] is False
                assert call('POST', '/api/agents/demo/answer', user, act, yes)[0] == 403
        with patch.dict(os.environ, AGENTDIR_ANSWER_USERS='sam, kim'):
            assert call('GET', '/api/agents')[1]['agents'][0]['ask']['can'] is True
            assert call('POST', '/api/agents/demo/answer', body=yes) == (200, {'ok': True})
        self.client.call('beat')
        assert said(proc) == {'behavior': 'allow'}

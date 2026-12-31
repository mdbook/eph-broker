#!/usr/bin/env python3
"""ask.py: answer a Claude Code permission dialog, question or plan from the Agents tab.

    python3 -I /opt/eph-broker/viewer/ask.py STEER_DIR [--offer-rules]        (the agent's PermissionRequest hook)

Claude Code runs this hook when it is about to ask in the pane. The hook puts what is asked into STEER_DIR/asks, waits
there for an answer, and prints it as the decision. The agent directory's client (viewer/clients/agentdir.py) carries the
question to the page and the answer back.

- No answer means no output, and then only the pane decides. Any error ends that way too.
- An answer is the number of an option, or text. It belongs to the one process that waits with this one call, works once,
  and is gone with it. What it does is known only here, so nobody on the way can turn a "yes" into another command.
- A yes is for this call only, unless the hook runs with --offer-rules. Then the page also offers what Claude Code itself
  suggested for this call: an allow rule, or to ask or not ask before edits. It is passed on word for word.
- A deny rule still wins. With permission checks off (bypassPermissions) a call only gets this far because a rule or
  another hook stopped it, so the page shows it but the answer is left to the pane.
- A subagent's call is left to the pane, and so are several questions at once.

    STEER_DIR/asks/<id>.json     the question; its hook holds a lock on it for as long as it waits
    STEER_DIR/asks/<id>.answer   {"pick": n} or {"text": "..."}, written by the client

stdlib only: the hook runs isolated, without the package.
"""
import fcntl
import json
import os
import re
import secrets
import sys
import time

POLL_S = 0.3
DETAIL_CHARS = 12000   # more than this cannot be judged on the page, so it is left to the pane
# Printable, but nobody sees them. The same list as UNSEEN in the broker's prompts.py: this hook is installed without the
# broker and runs isolated, so it can't import it. tests/test_viewer_ask.py compares the two.
BLANK = frozenset('\u034f\u115f\u1160\u17b4\u17b5\u180b\u180c\u180d\u180f\u2800\u3164\uffa0').union(
    map(chr, range(0xFE00, 0xFE10)), (chr(ord('\N{VARIATION SELECTOR-17}') + i) for i in range(240)))
TEXT_CHARS = 4000
OPTIONS = 9            # one key each
_FLAGS = os.O_NOFOLLOW | os.O_CLOEXEC
_ID = re.compile('[a-f0-9]{16}')


def shown(value, limit=None):
    """Text for the page. Characters that could hide or reorder a part of it are spelled out. A limit is only for words
    that a yes does not depend on; everything else is shown whole or not answered here (read)."""
    text = ''.join(c if (c.isprintable() and c not in BLANK) or c in '\n\t' else c.encode('unicode_escape').decode() for c in str(value or ''))
    return text if limit is None or len(text) <= limit else text[:limit - 1] + '…'


# ---- what is asked: (question for the page, what each option decides)

def question(event):
    asked = event['tool_input']['questions']
    if len(asked) != 1 or asked[0].get('multiSelect') or not 0 < len(asked[0]['options']) <= OPTIONS:
        titles, one = '\n'.join(q['question'] for q in asked), len(asked) == 1
        return {'kind': 'question', 'title': 'It has a question' if one else 'It has several questions', 'why': shown(titles, 1000), 'options': [],
                'pane': 'It can take more than one answer.' if one else 'They are answered together.'}, []
    one = asked[0]
    def answer(text):
        return {'behavior': 'allow', 'updatedInput': dict(event['tool_input'], answers={one['question']: text})}
    return ({'kind': 'question', 'title': shown(one['question']), 'free': True,
             'options': [{'label': shown(o['label']), 'note': shown(o.get('description'))} for o in one['options']]},
            [answer(o['label']) for o in one['options']] + [answer])


def plan(event):
    return ({'kind': 'plan', 'title': 'Go ahead with this plan?', 'plan': shown(event['tool_input'].get('plan')),
             'options': [{'label': 'Yes, go ahead'}, {'label': 'Change the plan', 'note': 'and say what to change', 'no': True}]},
            [{'behavior': 'allow', 'updatedInput': event['tool_input']}, None])   # without the input it would still ask


def tool(event):
    name, data = event['tool_name'], event['tool_input']
    ask = {'kind': 'tool', 'title': 'Use %s?' % shown(name), 'why': shown(data.get('description'), 600)}
    path = data.get('file_path') or data.get('notebook_path')
    if name == 'Bash':
        ask.update(kind='command', title='Run this command?', cmd=shown(data['command']))
        rest = {k: v for k, v in data.items() if k not in ('command', 'description', 'timeout')}
        if rest:   # for example a command that asks to run outside the sandbox
            ask['detail'] = shown(json.dumps(rest, ensure_ascii=False, indent=1))
    elif name == 'Edit' and set(data) <= {'file_path', 'old_string', 'new_string', 'replace_all'}:
        lines = ['-' + s for s in data['old_string'].split('\n')] + ['+' + s for s in data['new_string'].split('\n')]
        ask.update(title='Edit this file?', diff=True, why=shown(path), detail=shown('\n'.join(lines)))
        if data.get('replace_all'):
            ask['why'] += ', everywhere it occurs'
    elif name == 'Write' and set(data) <= {'file_path', 'content'}:
        ask.update(title='Write this file?', why=shown(path), detail=shown(data.get('content')))
    else:
        ask['detail'] = shown(json.dumps(data, ensure_ascii=False, indent=1))
    if event.get('permission_mode') == 'bypassPermissions':
        return dict(ask, options=[], pane='A rule or a gate stopped this call.'), []
    return dict(ask, options=[{'label': 'Yes'}, {'label': 'No', 'note': 'and say what to do instead', 'no': True}]), [
        {'behavior': 'allow'}, None]


KEPT = {'session': 'until this session ends', 'localSettings': 'saved for this folder', 'userSettings': 'saved for every folder',
        'projectSettings': 'saved for this folder and everybody who works in it'}
MODES = {'acceptEdits': "Yes, and don't ask before edits", 'default': 'Yes, but ask before each edit',
         'manual': 'Yes, but ask before each edit'}


def standing(event):
    """[(option, permission update)] for the updates Claude Code suggests with this call. The option says all that the
    update does; one that is of another kind or too long for that is left out."""
    found = []
    for update in event.get('permission_suggestions') or []:
        try:
            kept, kind = KEPT[update['destination']], update['type']
            if kind == 'addRules' and update['behavior'] == 'allow' and set(update) == {'type', 'rules', 'behavior', 'destination'}:
                if not update['rules'] or any(set(rule) - {'toolName', 'ruleContent'} for rule in update['rules']):
                    continue
                rules = ['%s(%s)' % (rule['toolName'], rule['ruleContent']) if rule.get('ruleContent') else 'Every use of ' + rule['toolName']
                         for rule in update['rules']]
                option = {'label': "Yes, and don't ask again", 'note': shown(', '.join(rules)) + ', ' + kept}
            elif kind == 'setMode' and set(update) == {'type', 'mode', 'destination'}:
                option = {'label': MODES[update['mode']], 'note': kept}
            else:
                continue
        except (KeyError, TypeError, AttributeError):
            continue
        if len(option['note']) <= 600:
            found.append((option, update))
    return found


def read(event, rules=False):
    """(question for the page, decisions). Each decision belongs to the option of the same number. One more at the end is
    a function for an answer in the person's own words; without it such text is a no."""
    ask, decide = {'AskUserQuestion': question, 'ExitPlanMode': plan}.get(event['tool_name'], tool)(event)
    words = [part.get(k) for part in [ask] + ask['options'] for k in ('title', 'why', 'cmd', 'detail', 'plan', 'label', 'note')]
    if sum(len(w or '') for w in words) > DETAIL_CHARS:
        ask = {'kind': ask['kind'], 'title': shown(ask['title'], 300), 'options': [], 'pane': 'It is too long to show here in full.'}
    if rules and ask['options'] and ask['kind'] != 'question':
        more = standing(event)[:OPTIONS - len(decide)]
        ask['options'][1:1] = [option for option, _ in more]
        decide[1:1] = [dict(decide[0], updatedPermissions=[update]) for _, update in more]
    return ask, decide if ask['options'] else []


def decision(options, decide, answer):
    """The hook's decision for {"pick": n} or {"text": "..."}, None when that is not an answer to this question."""
    text, pick = answer.get('text'), answer.get('pick')
    if isinstance(text, str) and text.strip():
        if len(decide) > len(options):
            return decide[-1](text.strip()[:TEXT_CHARS])
        return {'behavior': 'deny', 'message': 'The user said no and wrote: ' + text.strip()[:TEXT_CHARS]}
    if type(pick) is not int or not 0 <= pick < len(options):
        return None
    return decide[pick] or {'behavior': 'deny', 'message': 'The user said no.'}


# ---- the folder both sides share

def _folder(root, create=False):
    """An open descriptor of STEER_DIR/asks, or None. Never through a link, and only when it is private."""
    path = os.path.join(root, 'asks')
    if create:
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            pass
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | _FLAGS)
    except FileNotFoundError:
        return None
    info = os.fstat(fd)
    if info.st_uid != os.geteuid() or info.st_mode & 0o077:
        os.close(fd)
        raise ValueError('the asks folder must be private')
    return fd


def _write(folder, name, data):
    """Write a whole file under its final name; returns the descriptor, which the caller closes."""
    fd = os.open('.' + name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | _FLAGS, 0o600, dir_fd=folder)
    try:
        if name.endswith('.json'):
            fcntl.flock(fd, fcntl.LOCK_EX)
        os.write(fd, json.dumps(data).encode())
        os.rename('.' + name, name, src_dir_fd=folder, dst_dir_fd=folder)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _load(folder, name):
    with os.fdopen(os.open(name, os.O_RDONLY | os.O_NONBLOCK | _FLAGS, dir_fd=folder), 'rb') as source:
        return json.loads(source.read(1 << 20))


def _drop(folder, name):
    try:
        os.unlink(name, dir_fd=folder)
    except FileNotFoundError:
        pass


def current(root):
    """The client's side: the question that has waited longest, or None. What a dead hook left behind is removed."""
    folder = _folder(root)
    if folder is None:
        return None
    try:
        found = []
        for name in os.listdir(folder):
            if not (name.endswith('.json') and _ID.fullmatch(name[:-5])):
                continue
            try:
                fd = os.open(name, os.O_RDWR | _FLAGS, dir_fd=folder)
            except FileNotFoundError:
                continue
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                try:
                    found.append(_load(folder, name))
                except (FileNotFoundError, ValueError):
                    pass
            else:
                _drop(folder, name)
                _drop(folder, name[:-5] + '.answer')
            finally:
                os.close(fd)
        return min(found, key=lambda ask: ask['at']) if found else None
    finally:
        os.close(folder)


def give(root, answer):
    """The client's side: hand an answer to the hook that waits for it. For one that is gone, nothing happens."""
    mid = answer.get('id')
    if not isinstance(mid, str) or not _ID.fullmatch(mid):
        return
    folder = _folder(root)
    if folder is None:
        return
    try:
        if mid + '.json' in os.listdir(folder):
            os.close(_write(folder, mid + '.answer', {k: answer[k] for k in ('pick', 'text') if k in answer}))
    finally:
        os.close(folder)


def wait(root, event, rules=False, clock=time.time, sleep=time.sleep):
    """The hook's side: ask, and return the decision, or None when the pane has to decide."""
    ask, decide = read(event, rules)
    mid, parent = secrets.token_hex(8), os.getppid()
    folder = _folder(root, create=True)
    if folder is None:
        return None
    lock = None
    try:
        lock = _write(folder, mid + '.json', dict(ask, id=mid, at=clock()))
        while os.getppid() == parent:   # else Claude Code is gone
            try:
                answer = _load(folder, mid + '.answer')
            except FileNotFoundError:
                sleep(POLL_S)
                continue
            _drop(folder, mid + '.answer')
            found = decision(ask['options'], decide, answer) if isinstance(answer, dict) else None
            if found:
                return found
        return None
    finally:
        _drop(folder, mid + '.json')
        _drop(folder, mid + '.answer')
        if lock is not None:
            os.close(lock)
        os.close(folder)


def main(argv):
    try:
        event = json.loads(sys.stdin.read())
        rules = argv[2:] == ['--offer-rules']
        if (rules or len(argv) == 2) and event.get('hook_event_name') == 'PermissionRequest' and not event.get('agent_id'):
            found = wait(argv[1], event, rules)
            if found:
                print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PermissionRequest', 'decision': found}}), flush=True)
    except Exception as exc:   # the pane still asks
        print('ask.py: %s' % type(exc).__name__, file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))

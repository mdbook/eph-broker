"""details.py: what the Details panel of the Agents tab shows about a session, kept while a tail reads its transcript.

Running sums, because the tail itself keeps only its last lines. Everything here is what the harness wrote down: Claude
Code's session records and Codex's rollout. A number the records do not hold is left out of the report, never guessed.
The directory redacts the report before anybody sees it.
"""
import json
import os
import re
import stat
import time
from collections import OrderedDict, deque
from datetime import datetime

from .. import transcripts

FILES, HELPERS, JOBS, CALLS, NOTES = 200, 40, 40, 400, 200
DIFF_CHARS = 12000      # per file, the newest edits
SAID_CHARS, OUT_CHARS = 1200, 2000
OUT_BYTES = 16384       # read of a job's output, so that a secret of several lines is seen from its start
REPORT_BYTES = 200000   # stays below the directory's limit for one request; fit() says what goes first
MODES = {'default': 'Ask first', 'acceptEdits': 'Accept edits', 'plan': 'Plan only', 'auto': 'Auto',
         'dontAsk': 'Never ask', 'bypassPermissions': 'No checks',
         'untrusted': 'Ask first', 'on-request': 'Ask when needed', 'on-failure': 'Ask after a failure', 'never': 'Never ask'}


def stamp(value):
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()
    except (ValueError, TypeError, AttributeError):
        return None


def number(value):
    return value if type(value) in (int, float) and 0 <= value < 1e15 else 0


def text(value, cap):
    return value[:cap] if isinstance(value, str) else ''


def tag(content, name):
    found = re.search('<%s>(.*?)</%s>' % (name, name), content, re.S)
    return found[1].strip() if found else ''


def tail_of(path, size, first=False):
    """The last (or first) bytes of a plain file of this account, as text; '' for anything else. The last
    ones begin with a whole line: a value without the name before it would not be masked."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except (OSError, ValueError, TypeError):
        return ''
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
            return ''
        start = 0 if first else max(0, info.st_size - size)
        found = os.pread(fd, size, start)
        return (found.partition(b'\n')[2] if start else found).decode(errors='replace')
    except OSError:
        return ''
    finally:
        os.close(fd)


def output(path):
    """The end of a job's output in whole lines, masked before it is cut."""
    words = transcripts._redact_secretish(tail_of(path, OUT_BYTES))
    return words if len(words) <= OUT_CHARS else words[-OUT_CHARS:].partition('\n')[2]


def memory(folder):
    """The notes an agent keeps, one Markdown file each: its name and description, or its first line."""
    try:
        names = sorted(n for n in os.listdir(folder) if n.endswith('.md') and n != 'MEMORY.md')
    except OSError:
        return []
    notes = []
    for name in names[:NOTES]:
        words = tail_of(os.path.join(folder, name), 4096, first=True)
        head = re.match(r'---\n(.*?)\n---\n?(.*)', words, re.S)
        given = dict(re.findall(r'^(name|description): *(.+)$', head[1], re.M)) if head else {}
        body = [line.strip('# \t') for line in (head[2] if head else words).splitlines() if line.strip('# \t')]
        notes.append(dict(name=given.get('name', name[:-3]).strip('"\'')[:100],
                          note=(given.get('description') or (body[0] if body else '')).strip('"\'')[:300]))
    return notes


class Details:
    def __init__(self):
        self.reset()

    def reset(self):
        self.partial = False    # the middle of a long session was not read: sums are "at least"
        self.work_ms, self.at, self.cost, self.cost_at = 0, None, None, None
        self.model = self.effort = self.mode = self.folder = self.branch = self.request = None
        self.limits = []
        self.files, self.helpers, self.jobs = OrderedDict(), OrderedDict(), OrderedDict()
        self.calls = OrderedDict()   # tool call id -> what a later record needs of it

    def see(self, raw):
        try:
            record = json.loads(raw)
            if not isinstance(record, dict):
                return
            if isinstance(record.get('payload'), dict):
                self.codex(record, record['payload'])
            else:
                self.claude(record)
        except (ValueError, TypeError, AttributeError, KeyError, RecursionError):
            pass   # one odd record costs its own numbers only

    # ---- Claude Code

    def claude(self, record):
        kind, at = record.get('type'), stamp(record.get('timestamp'))
        if kind == 'cost-state':
            self.cost, self.cost_at = number(record.get('totalCostUSD')), self.at   # it has no time of its own
        elif kind == 'pr-link':
            self.request = dict(label='#%d' % record['prNumber'], url=text(record.get('prUrl'), 500))
        elif kind == 'attachment':   # what arrived while a turn ran
            late = record.get('attachment') or {}
            if late.get('type') == 'queued_command':
                self.ended(late, late.get('prompt'), at)
        self.at = at or self.at
        if record.get('isSidechain'):
            return
        if isinstance(record.get('cwd'), str):
            self.folder = record['cwd']
            branch = record.get('gitBranch')
            self.branch = branch if isinstance(branch, str) and branch != 'HEAD' else None
        self.mode = record.get('permissionMode') or self.mode
        if kind == 'system' and record.get('subtype') == 'turn_duration':
            self.work_ms += number(record.get('durationMs'))
        message = record.get('message')
        content = message.get('content') if isinstance(message, dict) else None
        if kind == 'assistant':
            self.effort = record.get('effort') or self.effort
            for part in content if isinstance(content, list) else []:
                if isinstance(part, dict) and part.get('type') == 'tool_use':
                    self.call(part, at)
        elif kind == 'user':
            self.ended(record, content, at)
            for part in content if isinstance(content, list) else []:
                if isinstance(part, dict) and part.get('type') == 'tool_result':
                    self.result(part, record.get('toolUseResult'), at)

    def call(self, part, at):
        name, given = part.get('name'), part.get('input') or {}
        if name in ('Agent', 'Task'):
            self.keep(self.helpers, part['id'], dict(name=text(given.get('description'), 200) or 'Helper', at=at, running=True), HELPERS)
        elif name in ('Bash', 'Monitor'):
            self.keep(self.calls, part['id'], dict(cmd=text(given.get('command'), 600)), CALLS)
        elif name in ('TaskStop', 'KillShell'):
            self.over(given.get('task_id') or given.get('shell_id'), 'stopped', at)

    def result(self, part, result, at):
        call = part.get('tool_use_id')
        helper = self.helpers.get(call)
        if helper and not (isinstance(result, dict) and result.get('status') == 'async_launched'):
            done = result if isinstance(result, dict) else {}
            said = '\n'.join(p.get('text', '') for p in done.get('content') or [] if isinstance(p, dict) and p.get('type') == 'text')
            helper.update(running=False, end=at, said=said[:SAID_CHARS], failed=part.get('is_error') is True)
        if not isinstance(result, dict):
            return
        if helper:
            helper.update(id=result.get('agentId'), model=text(result.get('resolvedModel'), 80))
        if result.get('backgroundTaskId'):
            self.keep(self.jobs, result['backgroundTaskId'], dict(cmd=self.calls.get(call, {}).get('cmd', ''), at=at, running=True,
                                                                  path=result.get('backgroundOutputPath')), JOBS)
        if isinstance(result.get('structuredPatch'), list) and isinstance(result.get('filePath'), str):
            hunks = result['structuredPatch']
            if not hunks and result.get('type') == 'create' and isinstance(result.get('content'), str):
                hunks = [dict(lines=['+' + line for line in result['content'].splitlines()])]
            self.edited(result['filePath'], hunks)
        shell = result.get('bashEditDiff')
        for file in shell.get('files') or [] if isinstance(shell, dict) else []:
            self.edited(file['filePath'], file.get('hunks') or [])

    def ended(self, record, content, at):
        """A task notification, told by its origin and never by its text. One without a status is news from a task
        that goes on."""
        origin = record.get('origin')
        if not isinstance(origin, dict) or origin.get('kind') != 'task-notification' or not isinstance(content, str):
            return
        status = tag(content, 'status')
        if status:
            self.over(tag(content, 'task-id'), status, at, tag(content, 'result'))

    def over(self, task, status, at, said=''):
        for one in [self.jobs.get(task), next((h for h in self.helpers.values() if task and h.get('id') == task), None)]:
            if one and one['running']:
                one.update(running=False, end=at, failed=status not in ('completed', 'stopped', 'killed'))
                if said:
                    one['said'] = said[:SAID_CHARS]

    # ---- Codex

    def codex(self, record, payload):
        kind, typ, at = record.get('type'), payload.get('type'), stamp(record.get('timestamp'))
        if kind in ('session_meta', 'turn_context'):
            self.folder = payload.get('cwd') or self.folder
            git = payload.get('git')
            self.branch = text(git.get('branch'), 200) or None if isinstance(git, dict) else self.branch
        if kind == 'turn_context':
            self.model, self.effort = payload.get('model') or self.model, payload.get('effort') or self.effort
            self.mode = payload.get('approval_policy') if isinstance(payload.get('approval_policy'), str) else self.mode
        elif typ == 'task_complete':
            self.work_ms += number(payload.get('duration_ms'))
        elif typ == 'token_count' and isinstance(payload.get('rate_limits'), dict):
            limits = [payload['rate_limits'].get(k) for k in ('primary', 'secondary')]
            self.limits = [dict(minutes=number(x.get('window_minutes')), used=round(number(x.get('used_percent'))), resets_at=number(x.get('resets_at')))
                           for x in limits if isinstance(x, dict)]
        else:
            item = payload.get('item') if typ == 'item_completed' else payload if typ == 'patch_apply_end' else None
            if (isinstance(item, dict) and isinstance(item.get('changes'), dict) and item.get('success') is not False and
                    item.get('status') != 'failed'):
                call = item.get('id') or payload.get('call_id')
                if call in self.calls:
                    return   # the same edit, told twice
                self.keep(self.calls, call, {}, CALLS)
                for path, change in item['changes'].items():
                    diff, whole = change.get('unified_diff'), change.get('content')
                    if isinstance(diff, str):
                        self.edited(path, [dict(lines=diff.splitlines())])
                    elif isinstance(whole, str):
                        sign = '-' if change.get('type') == 'delete' else '+'
                        self.edited(path, [dict(lines=[sign + line for line in whole.splitlines()])])

    # ---- both

    @staticmethod
    def keep(where, key, value, most):
        where[key] = value
        while len(where) > most:
            where.popitem(last=False)

    def edited(self, path, hunks):
        file = self.files.pop(path, None) or dict(plus=0, minus=0, diff=deque(), size=0, cut=False)
        for hunk in hunks:
            lines = [line for line in hunk.get('lines') or [] if isinstance(line, str)]
            file['plus'] += sum(line.startswith('+') for line in lines)
            file['minus'] += sum(line.startswith('-') for line in lines)
            head = ['@@ line %d' % hunk['newStart']] if type(hunk.get('newStart')) is int else []
            whole = '\n'.join(head + lines)
            file['cut'] = file['cut'] or len(whole) > DIFF_CHARS
            file['diff'].append(whole[:DIFF_CHARS])
            file['size'] += len(file['diff'][-1])
            while file['size'] > DIFF_CHARS and len(file['diff']) > 1:
                file['size'] -= len(file['diff'].popleft())
                file['cut'] = True
        if hunks:
            self.keep(self.files, path, file, FILES)

    def short(self, path):
        """As a person would write it: from the session's folder, else from home."""
        for root, sign in ((self.folder, ''), (os.path.expanduser('~'), '~/')):
            if root and path.startswith(root.rstrip('/') + '/'):
                return sign + path[len(root.rstrip('/')) + 1:]
        return path

    def report(self, transcript=None, skills=(), notes=None, now=None):
        now = now or time.time()
        since = lambda at: None if at is None else max(0, round(now - at))

        def ran(one):
            out = dict(running=one['running'], failed=one.get('failed', False))
            if one.get('at') is not None:
                out['ran'] = max(0, round((now if one['running'] else one.get('end') or one['at']) - one['at']))
            return out

        def said(helper):
            if helper.get('said') or not helper.get('id') or not transcript or not re.fullmatch(r'[\w-]{1,80}', str(helper['id'])):
                return helper.get('said', '')
            return last_words(tail_of('%s/subagents/agent-%s.jsonl' % (os.path.splitext(transcript)[0], helper['id']), 65536))

        folder = self.folder and (self.short(self.folder) if self.folder != os.path.expanduser('~') else '~')
        report = dict(
            partial=self.partial, model=self.model, effort=text(self.effort, 40) or None,
            mode=MODES.get(self.mode, text(self.mode, 40)) or None,
            work_s=round(self.work_ms / 1000), folder=folder, branch=self.branch, request=self.request,
            cost=None if self.cost is None else dict(usd=round(self.cost, 2), age=since(self.cost_at)),
            limits=[dict(minutes=x['minutes'], used=x['used'], resets_in=max(0, round(x['resets_at'] - now))) for x in self.limits if x['resets_at'] > now],
            skills=list(skills), memory=notes,
            helpers=[dict(name=h['name'], model=h.get('model', ''), said=said(h), **ran(h)) for h in reversed(self.helpers.values())],
            jobs=[dict(cmd=j['cmd'], out=output(j['path']), **ran(j)) for j in reversed(self.jobs.values())],
            files=[dict(path=self.short(path)[:500], plus=f['plus'], minus=f['minus'], cut=f['cut'], diff='\n'.join(f['diff']))
                   for path, f in reversed(self.files.items())])
        told = [(one.get('at') or 0, row, key) for key, rows, kept in (('out', report['jobs'], self.jobs), ('said', report['helpers'], self.helpers))
                for row, one in zip(rows, reversed(kept.values()))]
        return fit(report, [(row, key) for _, row, key in sorted(told, key=lambda t: t[0])])


def fit(report, told):
    """Down to REPORT_BYTES as sent: first the oldest diffs go, then the oldest output and helpers' words (`told`),
    then whole rows."""
    over = len(json.dumps(report)) - REPORT_BYTES
    for row, key in [(file, 'diff') for file in reversed(report['files'])] + told:
        if over > 0 and row[key]:
            over -= len(json.dumps(row[key])) - 2
            row[key] = ''
            if key == 'diff':
                row['cut'] = True
    for rows in (report['skills'], report['memory'] or [], report['files'], report['jobs'], report['helpers']):
        while over > 0 and rows:
            over -= len(json.dumps(rows.pop()))
    return report


def last_words(lines):
    for raw in reversed(lines.split('\n')):
        try:
            record = json.loads(raw)
            if record.get('type') == 'assistant':
                parts = [p['text'] for p in record['message']['content'] if p.get('type') == 'text' and p.get('text')]
                if parts:
                    return '\n'.join(parts)[:SAID_CHARS]
        except (ValueError, TypeError, AttributeError, KeyError):
            continue
    return ''

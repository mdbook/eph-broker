"""transcripts.py: bounded, redacted transcript projection and in-memory SSE replay.

Only signed agents with tail capability can write. Buffers and rate budgets belong
to registrations, never disk. Epoch negotiation requests a re-push after a reload.
"""
import json
import os
import re
import shlex
import uuid
from collections import deque
from datetime import datetime

from . import wake

BATCH_BYTES = 65536
LINE_BYTES = 24576
BATCH_LINES = 100
DIFF_BYTES = 12000  # all diffs of one edit together, so the record stays inside LINE_BYTES


def require_shared():
    # The core RPM owns these pure modules. Presence-only installations of the
    # optional viewer still work without it; refuse tail registration clearly.
    import transcript_assets
    import transcript_codex
    import transcript_redaction


def _redact_secretish(text):
    from transcript_redaction import _redact_secretish as redact
    return redact(text)


def item_detail(item):
    from transcript_codex import item_detail as detail
    return detail(item)


def line_limit():
    value = int(os.environ.get('AGENTDIR_TAIL_LINES', '2000'))
    if not 1 <= value <= 10000:
        raise ValueError('AGENTDIR_TAIL_LINES must be 1..10000')
    return value


def _text(value, cap=4000):
    return _redact_secretish(value)[:cap] if isinstance(value, str) else ''


def _count(value):
    return value if type(value) is int and 0 <= value < 10 ** 9 else None


def _command(value):
    if isinstance(value, list) and all(isinstance(s, str) for s in value):
        # Codex runs ["zsh", "-lc", "<what the model wrote>"].
        return value[2] if len(value) == 3 and value[1] in ('-c', '-lc') else ' '.join(map(shlex.quote, value))
    return value


def _patch_changes(patch):
    """An apply_patch envelope as Codex's own {path: change} form."""
    changes, change = {}, {}
    for line in patch.splitlines():
        header = re.match(r'\*\*\* (Add|Update|Delete) File: (.+)', line)
        if header:
            change = changes[header[2]] = dict(type=header[1].lower(), unified_diff='')
        elif change and not line.startswith('*** '):
            change['unified_diff'] += line + '\n'
    return changes


def _files(changes):
    """{path: {type, unified_diff | content}} as the page's file list, whole redacted diffs before the cut."""
    files, left = [], DIFF_BYTES
    for path, change in list(changes.items())[:20]:
        if not isinstance(change, dict):
            continue
        kind, diff, content = change.get('type'), change.get('unified_diff'), change.get('content')
        if isinstance(diff, str):
            diff = _redact_secretish(diff)
        elif isinstance(content, str):
            sign = '-' if kind == 'delete' else '+'
            diff = '\n'.join(sign + line for line in _redact_secretish(content).splitlines())
        else:
            diff = ''
        lines, kept = diff.rstrip('\n').split('\n') if diff else [], []
        for line in lines:
            left -= len(json.dumps(json.dumps(line)))
            if left < 0:
                break
            kept.append(line)
        cut = len(lines) - len(kept)
        files.append(dict(path=_text(path, 300), kind=_text(kind, 20), diff='\n'.join(kept), cut=cut,
                          added=sum(s.startswith('+') for s in lines),
                          removed=sum(s.startswith('-') for s in lines)))
    return files


def _codex_item(item, call, stamp):
    """A finished item of a Codex session file. Messages and reasoning are drawn from their response_item."""
    typ, view = item.get('type'), None
    if typ == 'CommandExecution':
        view = dict(item_type='command_execution', **item_detail(dict(
            item, type='command_execution', command=_command(item.get('command')))))
    elif typ == 'FileChange' and isinstance(item.get('changes'), dict):
        view = dict(item_type='file_change', files=_files(item['changes']))
    elif typ == 'McpToolCall':
        view = dict(item_type='mcp_tool_call', **item_detail(dict(item, type='mcp_tool_call')))
    elif typ == 'Extension' and isinstance(item.get('query'), str):
        view = dict(item_type='web_search', query=_text(item['query'], 300))
    elif typ == 'ImageView':
        view = dict(item_type='image_view', paths=[_text(item.get('path'), 300)])
    if view is None:
        return None
    if item.get('status') == 'failed' or item.get('success') is False:
        view['failed'] = True
        if typ != 'CommandExecution' and isinstance(item.get('stderr'), str):
            view['output'] = _redact_secretish(item['stderr'])[-3000:]
    return _view(dict(type='item.completed', id=_text(call, 200), **view), stamp)


def _codex(record, calls):
    typ, payload = record.get('type'), record.get('payload')
    stamp = record.get('timestamp')
    if typ == 'response_item' and isinstance(payload, dict):
        typ = payload.get('type')
        if typ == 'message' and payload.get('role') in ('user', 'assistant'):
            content = payload.get('content', [])
            text = '\n'.join(p.get('text', '') for p in content if isinstance(p, dict)
                             and p.get('type') in ('input_text', 'output_text') and isinstance(p.get('text'), str))
            return dict(type=payload['role'], timestamp=stamp, message={'content': _text(text)})
        if typ == 'reasoning':
            text = '\n'.join(p.get('text', '') for p in payload.get('summary', [])
                             if isinstance(p, dict) and isinstance(p.get('text'), str))
            # Most summaries are empty: nothing to draw.
            return _view(dict(type='item.completed', item_type='reasoning', text=_text(text)), stamp) if text else None
        if typ in ('function_call', 'custom_tool_call'):
            name = payload.get('name', '')
            inp = {}
            if name in ('exec', 'wait'):
                return None  # Code mode's wrapper: each command and edit inside it is an item of its own.
            if name == 'apply_patch' and isinstance(payload.get('input'), str):
                if isinstance(payload.get('call_id'), str):
                    calls.append(payload['call_id'])  # Its patch_apply_end only adds a failure.
                return _codex_item(dict(type='FileChange', changes=_patch_changes(payload['input'])),
                                   payload.get('call_id'), stamp)
            if name == 'update_plan':
                try:
                    plan = json.loads(payload.get('arguments', '{}'))['plan']
                    items = [dict(text=p.get('step'), completed=p.get('status') == 'completed',
                                  now=p.get('status') == 'in_progress') for p in plan]
                    return _view(dict(type='item.completed', item_type='todo_list',
                                      **item_detail(dict(type='todo_list', items=items))), stamp)
                except (ValueError, TypeError, KeyError, AttributeError):
                    pass
            if name in ('shell', 'shell_command', 'exec_command'):
                if isinstance(payload.get('call_id'), str):
                    calls.append(payload['call_id'])
                try:
                    args = json.loads(payload.get('arguments', '{}'))
                    command = args.get('command', args.get('cmd'))
                    if isinstance(command, list):
                        command = ' '.join(str(s) for s in command)
                    inp = {'command': _text(command, 2000)}
                except (ValueError, TypeError, AttributeError):
                    pass
            return dict(type='assistant', timestamp=stamp, message={'content': [dict(
                type='tool_use', id=payload.get('call_id'), name='Bash' if inp else _text(name, 160), input=inp)]})
        if typ == 'function_call_output':
            # A patch is not a shell call: its result is patch_apply_end.
            if payload.get('call_id') not in calls:
                return None  # Never forward MCP results.
            output = _redact_secretish(payload.get('output', ''))
            return dict(type='user', timestamp=stamp, message={'content': [dict(
                type='tool_result', tool_use_id=payload.get('call_id'), content=output[-3000:])]})
        return None
    if typ == 'turn_context' and isinstance(payload, dict):
        return _view(dict(type='context', model=_text(payload.get('model'), 80)), stamp)
    if typ == 'compacted':
        return _view(dict(type='context', used=None), stamp)
    if typ == 'event_msg' and isinstance(payload, dict) and payload.get('type') == 'token_count':
        # The last request, not the session's running total. No key says "token": the redaction would blank it.
        info = payload.get('info')
        last = info.get('last_token_usage') if isinstance(info, dict) else None
        if not isinstance(last, dict) or _count(last.get('input_tokens')) is None:
            return None
        return _view(dict(type='context', used=last['input_tokens'] + (_count(last.get('output_tokens')) or 0),
                          window=_count(info.get('model_context_window'))), stamp)
    if typ == 'event_msg':
        # Messages/reasoning also appear in response_item; do not draw them twice.
        if not isinstance(payload, dict):
            return None
        typ, call = payload.get('type'), payload.get('call_id')
        if typ == 'item_completed' and isinstance(payload.get('item'), dict):
            item = payload['item']
            call = item.get('id')
        else:
            native = {'exec_command_end': 'CommandExecution', 'patch_apply_end': 'FileChange',
                      'web_search_end': 'Extension'}.get(typ)
            if native is None:
                return None
            item = dict(payload, type=native)
        if call in calls:
            if typ == 'patch_apply_end' and payload.get('success') is False:
                return dict(type='user', timestamp=stamp, message={'content': [dict(
                    type='tool_result', tool_use_id=call, is_error=True,
                    content=_redact_secretish(str(payload.get('stderr') or 'The edit failed.'))[-3000:])]})
            return None  # The call already owns this card.
        return _codex_item(item, call, stamp)
    if typ in ('item.completed', 'item.started', 'item.updated') and isinstance(record.get('item'), dict):
        item = record['item']
        detail = item_detail(item) if typ == 'item.completed' else {}
        return _view(dict(type=typ, item_type=_text(item.get('type'), 80), **detail), stamp)
    if typ == 'turn.completed':
        usage = record.get('usage') or {}
        usage = {k: usage[k] for k in ('input_tokens', 'output_tokens')
                 if isinstance(usage, dict) and type(usage.get(k)) is int and usage[k] >= 0}
        return _view(dict(type=typ, usage=usage), stamp)
    if typ in ('thread.started', 'turn.started', 'turn.failed', 'error'):
        return _view(dict(type=typ, message=_text(record.get('message') or
                     (record.get('error') or {}).get('message'))), stamp)
    if typ == 'system' and record.get('subtype') == 'codex':
        view = json.loads(record.get('content', '{}'))
        # Already projected by this client. Keep only the broker's display fields.
        if not isinstance(view, dict):
            return None
        keys = ('type', 'id', 'item_type', 'failed', 'text', 'command', 'exit_code', 'output', 'output_lines',
                'paths', 'files', 'tool', 'todo', 'query', 'message', 'usage', 'model', 'used', 'window')
        return _view({k: view[k] for k in keys if k in view}, stamp)
    if typ in ('assistant', 'user'):
        # Canonical rollout message/tool cards. Only shell commands, never MCP args.
        content = (record.get('message') or {}).get('content')
        if isinstance(content, list):
            parts = []
            for p in content:
                if isinstance(p, dict) and p.get('type') == 'tool_use':
                    parts.append(dict(type='tool_use', id=p.get('id'), name=_text(p.get('name'), 160),
                                      input={'command': _text((p.get('input') or {}).get('command'), 2000)}))
                elif isinstance(p, dict) and p.get('type') == 'tool_result':
                    parts.append(dict(type='tool_result', tool_use_id=p.get('tool_use_id'),
                                      content=_redact_secretish(p.get('content', ''))[-3000:],
                                      **({'is_error': True} if p.get('is_error') is True else {})))
            content = parts
        elif isinstance(content, str):
            content = _text(content)
        else:
            return None
        return dict(type=typ, timestamp=stamp, message={'content': content})
    return None


def _generic(record, calls):
    """The documented harness-neutral format, as the message records the renderer already draws."""
    role, stamp = record.get('role'), record.get('time')
    if role is None:  # Already projected by the client, or written in the message shape to begin with.
        return record if record.get('type') in ('user', 'assistant', 'system') else None
    if role in ('user', 'assistant'):
        return dict(type=role, timestamp=stamp, message={'content': _text(record.get('text'), 16000)})
    if role == 'thinking':
        return dict(type='assistant', timestamp=stamp, message={'content': [dict(
            type='thinking', thinking=_text(record.get('text')))]})
    if role == 'system':
        return dict(type='system', timestamp=stamp, content=_text(record.get('text')))
    if role != 'tool':
        return None
    if 'output' not in record:
        inp = record.get('input') if isinstance(record.get('input'), dict) else {}
        return dict(type='assistant', timestamp=stamp, message={'content': [dict(
            type='tool_use', id=record.get('id'), name=_text(record.get('name'), 160),
            input={k: _text(v) if isinstance(v, str) else v for k, v in inp.items()})]})
    output = record['output'] if isinstance(record['output'], str) else json.dumps(record['output'])
    output, code = _redact_secretish(output)[-3000:], record.get('exit_code')
    # Always wrapped: the page reads JSON output as a result envelope, and this text may be JSON itself.
    output = json.dumps(dict(output=output, **(dict(exit_code=code) if type(code) is int else {})))
    return dict(type='user', timestamp=stamp, message={'content': [dict(
        type='tool_result', tool_use_id=record.get('id'), content=output, is_error=record.get('error') is True)]})


# Harness kind -> projection of one parsed record, given the ids of the shell calls seen so far. None drops
# the record. Both ends run it, so a projection must accept its own output. Supporting another harness is one entry
# here and its kind in adapters.KINDS; a harness that can write the generic format needs neither.
FORMATS = {
    'claude-code': lambda record, calls: record,  # The renderer's own shape.
    'codex': _codex,
    'generic': _generic,
}


def can_tail(entry):
    return 'tail' in entry.get('caps', []) and entry.get('kind') in FORMATS


def _view(view, stamp):
    return dict(type='system', subtype='codex', timestamp=stamp, content=json.dumps(view))


def normalize(line, kind, calls=None):
    """One raw transcript record of a kind in FORMATS to a safe line."""
    try:
        record = json.loads(line)
        if not isinstance(record, dict):
            return None
        # A projection may drop text parts (Codex's canonical ones). Preserve only receipt IDs
        # before projection, including on the second pass at the directory.
        receipts = wake.consumed_ids([line]) if kind == 'codex' else None
        record = FORMATS[kind](record, calls if calls is not None else deque(maxlen=500))
        if record is not None and record.get('type') == 'user' and receipts:
            record['wake_receipts'] = sorted(receipts)
        if record is None:
            return None
        result = _redact_secretish(json.dumps(record))
        if len(result.encode()) > LINE_BYTES:
            return json.dumps(dict(type='system', content='Transcript record omitted: size limit.'))
        return result
    except (ValueError, TypeError, AttributeError, RecursionError):
        return None


def _stamp(value):
    """An ISO time as epoch seconds, or None."""
    try:
        when = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return when.timestamp() if when.tzinfo else None
    except (ValueError, TypeError, AttributeError, OverflowError, OSError):
        return None


def read_context(line, last):
    """(what a normalized record says about the agent's model and context, whether the record is only that).

    The size is what the last request of the main thread held, its answer included, as the broker counts it for
    its own workers. A compaction empties it until the next request; `last` comes back for every other record."""
    if not any(s in line for s in ('"usage"', '"compact_boundary"', '\\"context\\"')):
        return last, False
    record = json.loads(line)
    typ, sub, at = record.get('type'), record.get('subtype'), _stamp(record.get('timestamp'))
    now = dict(last or dict(model=None, used=None, window=None, at=None))
    if typ == 'system' and sub == 'compact_boundary':
        return dict(now, used=None, at=at), False
    if typ == 'system' and sub == 'codex':
        try:
            view = json.loads(record.get('content', ''))
        except (ValueError, TypeError):
            return last, False
        if not isinstance(view, dict) or view.get('type') != 'context':
            return last, False
        if isinstance(view.get('model'), str) and view['model']:
            now['model'] = view['model'][:80]
        if 'used' in view:
            now.update(used=_count(view['used']), at=at)
        if _count(view.get('window')):
            now['window'] = view['window']
        return now, True
    message = record.get('message')
    usage = message.get('usage') if isinstance(message, dict) else None
    if typ != 'assistant' or record.get('isSidechain') or not isinstance(usage, dict):
        return last, False
    model = message.get('model')
    if model == '<synthetic>':  # The harness's own notice (an API error), not an answer.
        return last, False
    counts = [_count(usage.get(k)) for k in ('input_tokens', 'cache_creation_input_tokens',
                                             'cache_read_input_tokens', 'output_tokens')]
    if counts[0] is None:
        return last, False
    return dict(now, model=model[:80] if isinstance(model, str) and model else now['model'],
                used=sum(n or 0 for n in counts), at=at), False


class Buffer:
    def __init__(self, lines):
        self.context = None  # Never set: this transcript does not say. Set with used None: not known right now.
        self.epoch = uuid.uuid4().hex
        self.lines = deque(maxlen=lines)
        self.source, self.sequence = None, -1
        self.serial = 0
        self.tokens, self.updated = 8.0, None

    def admit(self, now):
        if self.updated is not None:
            self.tokens = min(8, self.tokens + max(0, now - self.updated) * 4)
        self.updated = now
        if self.tokens < 1:
            return False
        self.tokens -= 1
        return True

    def append(self, source, start, lines):
        if source != self.source:
            if self.source is not None:
                self.epoch = uuid.uuid4().hex
                self.serial = 0
            self.lines.clear()
            self.context = self.context and dict(model=None, used=None, window=None, at=None)
            self.source, self.sequence = source, start - 1
        if start > self.sequence + 1:
            return False
        for seq, line in enumerate(lines, start):
            if seq <= self.sequence:
                continue
            self.sequence = seq
            if line is not None:
                self.context, only = read_context(line, self.context)
                if only:
                    continue
                self.serial += 1
                self.lines.append((self.serial, line))
        return True

    def replay(self, cursor):
        """Cursor is epoch:serial. A gap/reload requests a reset and bounded replay."""
        epoch, _, number = (cursor or '').partition(':')
        serial = int(number) if number.isdigit() and len(number) < 20 else -1
        oldest = self.lines[0][0] if self.lines else self.serial + 1
        reset = epoch != self.epoch or serial < oldest - 1 or serial > self.serial
        if reset:
            serial = -1
        frames = [(self.epoch + ':' + str(n), line) for n, line in self.lines if n > serial]
        return reset, frames, self.epoch + ':' + str(self.serial)

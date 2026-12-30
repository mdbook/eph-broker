"""show.py: a picture of the transcript, read on the agent's own box for the page that shows the transcript.

The directory only passes on what the page asks for, so the decision is made here: a picture that a channel message in
this very transcript names as its attachment, or one that came from the Agents tab and lies in the steer directory.
Nothing else is read, and only files that are pictures by their first bytes leave the box.
"""
import base64
import html
import json
import os
import re
import stat
import time
from pathlib import Path

from .. import pictures

SHOW_BYTES = 8 << 20
SEND_S = 1   # no further picture after this long in one beat: messages and Stop wait behind them
PART_BYTES = 180 * 1024   # as base64 in JSON below the directory's limit for one request
SENT = re.compile('sent/([0-9a-f]{16}-[1-9])')
# The event's own tag at the start of the text. A tag further on can be something a person typed.
TAG = re.compile(r'\s*<channel\s([^>]*)>')
ATTACHED = re.compile(r'(?:^|\s)image_path="([^"]*)"')


def texts(record):
    if record.get('type') == 'attachment':
        attachment = record.get('attachment')
        return [attachment.get('prompt')] if isinstance(attachment, dict) else []
    message = record.get('message')
    if record.get('type') != 'user' or not isinstance(message, dict):
        return []
    content = message.get('content')
    if isinstance(content, str):
        return [content]
    return [b.get('text') for b in content if isinstance(b, dict) and b.get('type') == 'text'] if isinstance(content, list) else []


def attached(line):
    """The attachments a transcript line names: one event's image_path, or that of each message in a held batch."""
    if 'image_path' not in line:
        return set()
    found = []
    for text in texts(json.loads(line)):
        tag = TAG.match(text) if isinstance(text, str) else None
        if not tag:
            continue
        found += [html.unescape(v) for v in ATTACHED.findall(tag[1])]
        if 'kind="batch"' in tag[1]:   # one JSON object per line; only the channel server starts a line
            for row in text[tag.end():].splitlines():
                try:
                    own = json.loads(row) if row.startswith('{') else {}
                except (ValueError, RecursionError):
                    continue
                if isinstance(own.get('image_path'), str):
                    found.append(own['image_path'])
    return {path.strip() for value in found for path in value.split(',')}


def find(ref, lines, steer_dir):
    sent = SENT.fullmatch(ref)
    if sent:
        return next((path for ext in ('png', 'jpg', 'gif', 'webp')
                     if os.path.isfile(path := Path(steer_dir) / 'pictures' / (sent[1] + '.' + ext))), None)
    return ref if os.path.isabs(ref) and any(ref in attached(line) for line in lines) else None


def read(ref, lines, steer_dir):
    """The picture's bytes; ValueError with the reason when it cannot be shown."""
    path = find(ref, lines, steer_dir)
    if path is None:
        raise ValueError('it is not in this transcript any more')
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        raise ValueError('the file is gone') from None
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_size > SHOW_BYTES:
        os.close(fd)   # fdopen refuses a directory without closing it
        raise ValueError('it is over %d MB' % (SHOW_BYTES >> 20) if stat.S_ISREG(info.st_mode) else 'the file is gone')
    with os.fdopen(fd, 'rb') as stream:
        data = stream.read(SHOW_BYTES)
    if not pictures.kind(data):
        raise ValueError('it is not a picture')
    return data


def send(client, refs, lines):
    """Bring what the directory asked for, in parts. One that cannot be shown is answered with the reason. What there is
    no time for is asked for again in the next beat."""
    until = time.monotonic() + SEND_S
    for n, ref in enumerate(refs):
        if n and time.monotonic() >= until:
            return
        try:
            data = read(ref, lines, client.state['steer_dir'])
        except ValueError as exc:
            client.call('show', dict(ref=ref, error=str(exc)))
            continue
        for at in range(0, len(data), PART_BYTES):
            client.call('show', dict(ref=ref, at=at, size=len(data), data=base64.b64encode(data[at:at + PART_BYTES]).decode()))

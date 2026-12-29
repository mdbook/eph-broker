"""pictures.py: pictures sent with a message, kept on disk only until the agent's client has fetched them.

One private file per picture. The type comes from the first bytes, never from what the browser says, and nothing here
decodes an image. A picture that no message took within UPLOAD_S, or whose message is over, is deleted (sweep).
"""
import os
import re
import secrets
from pathlib import Path

from . import auth

PICTURE_BYTES = 700 * 1024   # as base64 in JSON it stays inside the broker's 1 MiB request limit; the page scales down
PER_MESSAGE = 4
STORED = 64                  # all agents together
UPLOAD_S = 600
TYPES = ((b'\x89PNG\r\n\x1a\n', 'png'), (b'\xff\xd8\xff', 'jpg'), (b'GIF87a', 'gif'), (b'GIF89a', 'gif'))


def kind(data):
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'webp'
    return next((ext for magic, ext in TYPES if data.startswith(magic)), None)


class Pictures:
    def __init__(self, root, clock):
        self.root, self.clock = Path(root), clock
        self.uploads = {}   # id -> {owner, ext, at}: not in a message yet

    def path(self, picture):
        if not re.fullmatch('[0-9a-f]{16}', picture['id']) or picture['ext'] not in ('png', 'jpg', 'gif', 'webp'):
            raise ValueError('invalid picture')
        return self.root / (picture['id'] + '.' + picture['ext'])

    def add(self, owner, data, keep):
        ext = kind(data)
        if not ext:
            raise ValueError('not a PNG, JPEG, GIF or WebP picture')
        if len(data) > PICTURE_BYTES:
            raise ValueError('picture is over %d KB' % (PICTURE_BYTES // 1024))
        self.sweep(keep)
        if len(keep) + len(self.uploads) >= STORED:
            raise ValueError('too many pictures are waiting, try again later')
        auth.private_dir(self.root)
        picture = {'id': secrets.token_hex(8), 'ext': ext}
        auth.private_write(self.path(picture), data)
        self.uploads[picture['id']] = dict(owner=owner, ext=ext, at=self.clock())
        return picture

    def take(self, owner, ids):
        """The uploads a new message names. Each goes with one message of the agent it was sent for."""
        if (not isinstance(ids, list) or len(ids) > PER_MESSAGE or not all(isinstance(i, str) for i in ids) or
                len(set(ids)) != len(ids)):
            raise ValueError('a message takes at most %d pictures' % PER_MESSAGE)
        if any(self.uploads.get(i, {}).get('owner') != owner for i in ids):
            raise ValueError('a picture is gone, attach it again')
        return [dict(id=i, ext=self.uploads[i]['ext']) for i in ids]

    def taken(self, pictures):
        for picture in pictures:
            self.uploads.pop(picture['id'], None)

    def sweep(self, keep):
        """keep: the ids that waiting messages still need. After a restart nothing else is wanted either."""
        self.uploads = {i: u for i, u in self.uploads.items() if self.clock() - u['at'] < UPLOAD_S}
        try:
            names = os.listdir(self.root)
        except FileNotFoundError:
            return
        for name in names:
            if name.split('.')[0] not in keep and name.split('.')[0] not in self.uploads:
                try:
                    os.unlink(self.root / name)
                except FileNotFoundError:
                    pass

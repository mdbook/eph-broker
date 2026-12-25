"""wake.py: optional, operator-configured wake channels for idle directory agents.

No broker imports or credentials are needed for presence-only installations. A successful
DM means sent, not consumed. Only the enrolled agent can acknowledge consumption.

When a wake cannot be sent (no wake channel, or the transport failed), the directory may fall back to a
DM to the agent's bot (send_dm): a one-line sender prefix, then the same untrusted frame a wake sends, through
the same transport, shown as "Sent as DM". The recipient comes from AGENTDIR_DM_CHANNELS, else the wake channel.

A send answers True (sent), False (not sent) or None: the transport timed out, so the message may have been sent
and nothing may send it again.
"""
import json
import logging
import os
import re
import subprocess

from . import steer

log = logging.getLogger('eph-broker.viewer.wake')


DM_PREFIX = 'From {doer} via broker view:'
UNSURE = 'timed out, may have been sent'
# A wake and its fallback DM run one after the other while the browser waits, and the module host gives up at 10.
TIMEOUT_S = 4
DM_MAX_CHARS = 9000   # Zulip cuts a message at 10000 characters


def channels(variable='AGENTDIR_WAKE_CHANNELS'):
    """Administrator-owned name -> channel map. Agents cannot select arbitrary DM recipients."""
    try:
        value = json.loads(os.environ.get(variable, '{}'))
        if not isinstance(value, dict):
            raise ValueError('expected an object keyed by agent name')
        for name, channel in value.items():
            if channel is None or channel == 'none':
                continue
            if (not isinstance(channel, dict) or channel.get('kind') != 'zulip-dm' or
                    not isinstance(channel.get('handle'), str) or
                    not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+@:-]{0,253}', channel['handle'])):
                raise ValueError('expected none or {kind: zulip-dm, handle: recipient}')
        return {name: c for name, c in value.items() if isinstance(c, dict)}
    except ValueError as exc:
        log.error('%s: %s; channels disabled', variable, exc)
        return {}


def frame(message, *more):
    """One frame per message. consumed_ids() reads only what stands before the first body, so the ids of the
    others are named there too."""
    return (''.join(steer.reply_hint(m['id']) for m in more) +
            '\n\n'.join(steer.frame(m['text'], m['doer'], m['id'], m['ns'], untrusted=True)
                        for m in (message,) + more))


def batches(messages):
    """Messages grouped so that each group fits one DM."""
    group = []
    for message in messages:
        if group and len(dm_text(*group, message)) > DM_MAX_CHARS:
            yield group
            group = []
        group.append(message)
    if group:
        yield group


def dm_text(message, *more):
    """The fallback DM body: a one-line sender prefix (AGENTDIR_DM_PREFIX), then the same untrusted frame a wake
    sends (steer.frame: NFKC, delimiter neutralising, the TEXT_MAX_CHARS cap, the untrusted wrapper).

    The doer is cut to frame()'s safe character set and substituted literally, so a name cannot add lines, braces
    or delimiters to the prefix."""
    doer = steer.sender(' '.join(str(message.get('doer') or '').split())) or 'the operator'
    prefix = ' '.join(os.environ.get('AGENTDIR_DM_PREFIX', '').split()) or DM_PREFIX
    return prefix.replace('{doer}', doer) + '\n' + frame(message, *more)


def send(channel, *messages):
    """Bounded argv-only transport. The credentials path is passed through, never opened here."""
    return _transport(channel, frame(*messages), 'wake')


def send_dm(channel, *messages):
    """The fallback when a wake cannot be sent: a framed DM to the agent's bot, same transport and deadline."""
    return _transport(channel, dm_text(*messages), 'dm fallback')


def _transport(channel, body, what):
    executable = os.environ.get('AGENTDIR_WAKE_ZBUS', '')
    if not executable or channel.get('kind') != 'zulip-dm':
        return False
    env = os.environ.copy()
    credentials = os.environ.get('AGENTDIR_WAKE_ZBUS_ENV', '')
    if credentials:
        env['ZBUS_ENV'] = credentials
    try:
        result = subprocess.run([executable, 'dm', channel['handle'], '--stdin'], input=body,
                                text=True, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                timeout=TIMEOUT_S)
        if result.returncode == 0:
            return True
        log.warning('%s: DM transport exit=%s', what, result.returncode)
    except subprocess.TimeoutExpired:
        log.warning('%s: DM transport timed out; the message may have been sent', what)
        return None
    except (OSError, ValueError, subprocess.SubprocessError) as exc:  # ValueError: text that cannot be encoded
        log.warning('%s: DM transport failed (%s)', what, type(exc).__name__)
    return False


def consumed_ids(lines):
    """Receipt evidence from signed user-role transcript records, never tool results or assistant echoes.

    IDs must be in the forwarded metadata, not in the untrusted message body. Client projections
    carry only these IDs in wake_receipts when canonical text parts are discarded. The directory
    additionally checks that each ID belongs to this enrollment and was sent through a wake channel.
    """
    result = set()
    for line in lines:
        if line is None:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict) or record.get('type') != 'user':
            continue
        receipts = record.get('wake_receipts', [])
        if isinstance(receipts, list):
            result.update(mid for mid in receipts if isinstance(mid, str) and re.fullmatch(r'[a-f0-9]{16}', mid))
        message = record.get('message')
        if not isinstance(message, dict):
            continue
        content = message.get('content')
        if isinstance(content, str):
            texts = [content]
        elif isinstance(content, list):
            texts = [p.get('text', '') for p in content if isinstance(p, dict) and p.get('type') == 'text']
        else:
            continue
        for text in texts:
            if not isinstance(text, str):
                continue
            header, separator, _ = text.partition('<<<BEGIN UNTRUSTED COMMENT>>>')
            if separator and steer.FORWARD_PREFACE in header:
                result.update(re.findall(r'^Dashboard message id: ([a-f0-9]{16})\.', header, re.M))
    return result


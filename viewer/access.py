"""What the person behind a request may do with which agent: the header X-Viewer-Access.

The broker's module host sends it while it has a rules file (docs/access-design.md, "Modules"), and access.for_module() in
the broker writes it. The check here has to give the same answers as access.can() there: tests/access-vectors.json runs
against both. Without the header there are no rules, and whoever may open the module sees everything.

    {"v": 1, "rules": [{"may": ["see", "read"], "all": true, "except": ["willow"]},
                       {"may": ["see", "message"], "only": ["atlas"]}]}
"""
import json
import logging

log = logging.getLogger('eph-broker.viewer')
HEADER = 'X-Viewer-Access'
KEYS = ({'may', 'all', 'except'}, {'may', 'only'})
# What the page reads of an agent, and the right that it takes.
FLAGS = {'read': ('can_tail', 'can_view', 'can_detail', 'can_show'), 'message': ('can_list', 'can_attach', 'pane_messages'),
         'stop': ('can_stop',), 'pane': ('pane_open',)}
# Commands of a hermes agent that need one right. Any other needs all of OTHER_COMMAND.
COMMANDS = {'compact': 'compact', 'compress': 'compact', 'clear': 'compact', 'approve': 'answer', 'deny': 'answer'}
OTHER_COMMAND = ('compact', 'answer', 'message')


def _names(value):
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError('expected a list of names')
    return frozenset(value)


class Access:
    """The rules of one header. Anything it does not understand gives no rights at all."""

    def __init__(self, text):
        self.rules = []
        try:
            data = json.loads(text)
            if not isinstance(data, dict) or set(data) != {'v', 'rules'} or type(data['v']) is not int or data['v'] != 1:
                raise ValueError('not version 1')
            rules = []
            for rule in data['rules']:
                if set(rule) not in KEYS or rule.get('all', True) is not True:
                    raise ValueError('unknown rule')
                rules.append((_names(rule['may']), 'all' in rule, _names(rule['except' if 'all' in rule else 'only'])))
            self.rules = rules
        except (ValueError, TypeError, RecursionError) as exc:
            log.error('%s is not usable, so it gives no rights: %s', HEADER, type(exc).__name__)

    def can(self, what, name):
        """Whether one rule alone gives `what` ("read", say) on this agent."""
        return any(what in may and (name in names) != every for may, every, names in self.rules)

    def row(self, agent):
        """An agent of the list as this person may have it: with `may`, and without what takes a right they lack."""
        name = agent['name']
        may = {what for allowed, _, _ in self.rules for what in allowed if self.can(what, name)}
        out = dict(agent, may=sorted('agents.' + what for what in may))
        for what, flags in FLAGS.items():
            if what not in may:
                out.update({flag: False for flag in flags if flag in out})
        if 'compact' not in may:
            out['can_command'] = []
        if not (out.get('pane_open') or out.get('pane_messages')):
            out['pane_url'] = None
        if 'read' not in may:
            out.pop('ask', None)
            if out.get('context'):          # the model is no secret, how full it is is
                out['context'] = dict(model=out['context']['model'], used=None, window=None, age=None)
            # The agent's own words in here answer to what somebody asked of it, so they go to whoever may ask.
            if 'message' not in may:
                out.update(steer_messages=[], wake=None, pane_from=None)
            if 'stop' not in may:
                out.pop('stop', None)
            if 'compact' not in may:
                out.pop('command', None)
        return out


def of(headers):
    """The Access of a request, None without the header."""
    found = headers.get_all(HEADER) or []
    return Access(found[0] if len(found) == 1 else '') if found else None


def hermes_needs(route, data):
    """The rights that a POST to a hermes agent's sidecar takes. What a sidecar does with a message that starts with "/" is
    not known here, and it can run it as a command. So such a message, or one that is no text, counts as that command."""
    if route == 'stop':
        return ('stop',)
    word = data.get('name' if route == 'cmd' else 'message')
    text = word.strip() if isinstance(word, str) else None
    if route != 'cmd' and text is not None and not text.startswith('/'):
        return ('message',)
    first = (text or '').lstrip('/').split()[:1]
    one = COMMANDS.get(first[0].lower()) if first else None
    needs = (one,) if one else OTHER_COMMAND
    return needs if route == 'cmd' else tuple(dict.fromkeys(('message', *needs)))

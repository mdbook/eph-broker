"""Run with python3 -m viewer.clients.agentdir; credentials never printed except mint."""
import argparse
import base64
import contextlib
import fcntl
import http.client
import json
import os
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.request

from .. import adapters, ask, auth
from . import inbox
from .errors import APIError


INTERRUPT_TIMEOUT_S = 20   # for each of the two calls of the interrupt command
RESUME_RETRY_S = 15        # after the command could not start a turn for a waiting message


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Client:
    def __init__(self, state, server='http://127.0.0.1:8790', transport=None, clock=time.time_ns):
        self.path, self.server, self.clock = state, server.rstrip('/'), clock
        self.transport = transport or self.http
        self.seen = None
        self.resume_at = 0
        self.load()

    def identity(self):
        try:
            info = os.stat(self.path)
        except FileNotFoundError:
            return None
        return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size

    def load(self):
        seen = self.identity()
        try:
            self.state = json.loads(auth.private_read(self.path))
        except FileNotFoundError:
            self.state = {}
        self.seen, self.saved = seen, seen and json.dumps(self.state).encode()

    @contextlib.contextmanager
    def locked(self):
        """Serialize calls from every process sharing this state file (a tail beside busy/idle beats).

        The server refuses a timestamp at or below the kid's last one, and each save replaces the
        whole file, so unserialized processes would refuse each other or drop steer state. A file
        another process replaced since this one last read or wrote it is adopted first. The lock
        is a separate file because the state is replaced atomically on every save.
        """
        fd = os.open(str(self.path) + '.sign.lock', os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            if self.identity() != self.seen:
                self.load()
            yield
        finally:
            os.close(fd)

    def http(self, path, body, headers):
        request = urllib.request.Request(self.server + path, body, headers, method='POST')
        # Local API traffic should not leak through ambient HTTP proxy settings.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        try:
            with opener.open(request, timeout=10) as response:
                data = response.read()
        except urllib.error.HTTPError as exc:
            raise APIError(exc.code, 'agent API refused request (%s): %s' %
                           (exc.code, exc.read(16384).decode(errors='replace'))) from None
        try:
            return json.loads(data)
        except ValueError:
            # A proxy in front answers 200 with an empty or HTML page while the directory is away: worth a retry.
            raise APIError(502, 'agent API sent a reply that is not JSON') from None

    def save(self):
        state = json.dumps(self.state).encode()
        if state == self.saved:
            return  # Every write is synced to disk, and most beats of a quiet agent change only the timestamp.
        auth.private_write(self.path, state)
        self.seen, self.saved = self.identity(), state

    def steer_off(self):
        """Forget the steer directory and withdraw what the hook has not taken; return delivered ids to report."""
        with self.locked():
            messages = self.state.pop('steer_pending', {})
            path = self.state.pop('steer_dir', None)
            if path:
                for message in messages.values():
                    message['expires'] = 0
                try:
                    inbox.sync(path, messages)
                except (OSError, ValueError) as exc:
                    # A broken inbox must not keep messaging on.
                    print('agentdir: messages may be left in %s: %s' % (path, exc), file=sys.stderr)
                self.save()
            return [mid for mid, m in messages.items() if m['state'] == 'delivered']

    def interrupts(self, reply):
        """Act on the interrupts in a beat's reply. Only for the one long-running process: hooks beat too, and must not."""
        if not (self.state.get('interrupt_command') and self.state.get('steer_dir')):
            return False
        asked = reply.get('steer_interrupt', [])
        if asked:
            self.interrupt(asked)
            return True
        if reply.get('steer_stop'):
            self.stop()
            return True
        if reply.get('steer_command'):
            self.command(reply['steer_command'])
            return True
        return bool(reply.get('steer_resume')) and self.resume()

    def resume(self):
        """Start a turn for messages that wait on an idle agent. The command refuses on a pane that is not free, so
        that is tried again after a pause. Once started, a message is not tried again: without the hook that hands
        it over, every beat would type the line once more."""
        if time.monotonic() < self.resume_at:
            return False
        with self.locked():
            waiting = [mid for mid, m in self.state.get('steer_pending', {}).items()
                       if m['state'] == 'queued' and not m.get('resumed')]
        if not waiting:
            return False
        ok, _ = self.run_interrupt('resume')
        if not ok:
            self.resume_at = time.monotonic() + RESUME_RETRY_S
            return False
        with self.locked():
            for mid in waiting:
                if mid in self.state.get('steer_pending', {}):
                    self.state['steer_pending'][mid]['resumed'] = True
            self.save()
        return True

    def interrupt(self, asked):
        """End the agent's turn and start a new one that reads its waiting messages."""
        taken = self.take_inbox()
        ended, ok, note = False, True, ''
        if {message['id'] for message in taken} & set(asked):   # else the hook has them, and there is nothing to end
            ended, note = self.run_interrupt('stop')
            self.fill_inbox()
            ok = ended
            if ended:
                ok, note = self.run_interrupt('resume')
        report = {'steer_interrupted': {mid: {'ok': ok, 'note': note} for mid in asked}}
        if ended and not ok:
            report['status'] = 'idle'   # its turn is over and no hook says so
        self.call('beat', report)

    def stop(self):
        """End the agent's turn. A message that waits stays, and starts the next one (resume)."""
        self.take_inbox()
        ok, note = self.run_interrupt('stop')
        self.fill_inbox()
        report = {'steer_stopped': {'ok': ok, 'note': note}}
        if ok:
            report['status'] = 'idle'   # no hook says so
        self.call('beat', report)

    def command(self, asked):
        """Type one of the commands this agent allows, once for each click: when the report of it is lost, the directory
        asks again, and gets the first answer."""
        if self.state.get('commanded', {}).get('id') != asked['id']:
            if asked['what'] in self.state.get('page_commands', []):
                self.commanded(asked['id'], False, 'nobody knows whether it was typed')   # in case this process ends here
                self.commanded(asked['id'], *self.run_interrupt(asked['what']))
            else:
                self.commanded(asked['id'], False, 'this agent does not allow it')
        self.call('beat', {'steer_commanded': self.state['commanded']})

    def commanded(self, cid, ok, note):
        with self.locked():
            self.state['commanded'] = {'id': cid, 'ok': ok, 'note': note}
            self.save()

    def take_inbox(self):
        """Take the inbox files away before a turn is cut off, until fill_inbox: a hook that runs just then would
        confirm a message the agent never sees. Returns the messages the hook had not taken."""
        with self.locked():
            messages, path = self.state.setdefault('steer_pending', {}), self.state['steer_dir']
            for message in messages.values():
                message['withdraw'] = True
            inbox.sync(path, messages)
            taken = [message for message in messages.values() if message['state'] == 'withdrawn']
            for message in messages.values():
                message.pop('withdraw', None)
            for message in taken:
                message['state'] = 'pending'
            self.save()
            return taken

    def fill_inbox(self):
        with self.locked():
            inbox.sync(self.state['steer_dir'], self.state.setdefault('steer_pending', {}))
            self.save()

    def run_interrupt(self, step):
        """(worked, the first line it printed) for one call of the configured command."""
        try:
            done = subprocess.run(self.state['interrupt_command'] + [step], stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, timeout=INTERRUPT_TIMEOUT_S)
        except (OSError, subprocess.SubprocessError) as exc:
            print('agentdir: interrupt command (%s): %s' % (step, type(exc).__name__), file=sys.stderr)
            return False, 'the interrupt command did not run'
        lines = done.stdout.decode(errors='replace').strip().splitlines()
        if done.returncode:
            print('agentdir: interrupt command (%s): exit %d' % (step, done.returncode), file=sys.stderr)
        return done.returncode == 0, lines[0][:200] if lines else ''

    def fetch(self, mid, number, picture):
        """Store one picture of a message beside the inbox and return its path. No answer from the directory ends
        this beat before the message is saved, so the next one brings it again."""
        try:
            reply = self._call('picture', {'id': picture['id']}, recover=False)
        except APIError as exc:
            if exc.status != 404:
                raise
            return '(a picture that is no longer there)'
        return inbox.store_picture(self.state['steer_dir'], mid, number, reply['ext'], base64.b64decode(reply['data']))

    def call(self, action, data=None, recover=True):
        with self.locked():
            return self._call(action, data, recover)

    def _call(self, action, data=None, recover=True):
        data = dict(data or {})
        if action == 'beat' and data.get('status') in ('busy', 'idle'):
            # Saved with the signing timestamp before I/O, so hooks and tail processes share
            # the latest explicit intent even after a lost reply or directory restart.
            self.state['status'] = data['status']
            if data['status'] == 'idle' and self.state.get('steer_dir'):
                inbox.compacted(self.state['steer_dir'])   # the turn is over, and so is what it was in
        if action == 'register':
            if self.state.get('status') in ('busy', 'idle'):
                data['status'] = self.state['status']
            # Only this beat consumer with a local inbox can promise pull delivery.
            data['caps'] = [cap for cap in data.get('caps', []) if cap not in ('steer-pull', 'interrupt')]
            if self.state.get('steer_dir'):
                data['caps'].append('steer-pull')
                if self.state.get('interrupt_command'):
                    data['caps'].append('interrupt')
        delivered, withdrawn = [], []
        if action == 'beat' and self.state.get('steer_dir'):
            messages = self.state.setdefault('steer_pending', {})
            inbox.sync(self.state['steer_dir'], messages)
            self.save()
            data['steer_stops'] = bool(self.state.get('interrupt_command'))
            # What its message box can offer. Pictures need a way to start a turn: no wake carries them.
            data['steer_box'] = (['lists', 'show', 'details'] if 'tail' in self.state.get('registration', {}).get('caps', []) else []) + (
                ['pictures'] + self.state.get('page_commands', []) if self.state.get('interrupt_command') else [])
            asked = ask.current(self.state['steer_dir'])
            if asked:
                at = asked.pop('at')   # relative on the wire, so the two hosts' clocks need not agree
                data['steer_ask'] = dict(asked, age=max(0, time.time() - at))
            since = inbox.compacting(self.state['steer_dir'])
            if since is not None:
                data['steer_compacting'] = max(0, time.time() - since)
            data['steer_queued'] = [mid for mid, m in messages.items() if m['state'] == 'queued']
            delivered = [mid for mid, m in messages.items() if m['state'] == 'delivered']
            data['steer_delivered'] = list(dict.fromkeys(data.get('steer_delivered', []) + delivered))
            withdrawn = [mid for mid, m in messages.items() if m['state'] == 'withdrawn']
            if withdrawn:
                data['steer_withdrawn'] = withdrawn
        path = '/v1/' + action
        body = json.dumps(data or {}, separators=(',', ':')).encode()
        headers = {'Content-Type': 'application/json'}
        if action != 'enroll':
            if not self.state:
                raise ValueError('enroll first')
            stamp = max(self.clock() // 1000, self.state.get('last_us', 0) + 1)
            ts = '%d.%06d' % divmod(stamp, 1000000)
            headers.update({'X-Agentdir-Kid': self.state['kid'], 'X-Agentdir-Ts': ts,
                            'X-Agentdir-Sig': auth.signature(auth.decode(self.state['key']),
                                                            'POST', path, ts, body)})
            self.state['last_us'] = stamp
            self.save()
        try:
            result = self.transport(path, body, headers)
        except ValueError as exc:
            if (action in ('beat', 'events') and recover and getattr(exc, 'status', None) == 409 and
                    self.state.get('registration')):
                # The server intentionally forgets entries on restart or TTL expiry.
                self._call('register', self.state['registration'])
                return self._call(action, data, recover=False)
            raise
        if action == 'enroll':
            self.state = dict(result, name=data['name'])
            self.save()
        elif action == 'register':
            self.state['ttl'] = data['ttl']
            self.state['registration'] = data
            self.save()
        elif action == 'beat' and self.state.get('steer_dir'):
            if isinstance(result.get('steer_answer'), dict):
                ask.give(self.state['steer_dir'], result['steer_answer'])
            messages = self.state.setdefault('steer_pending', {})
            for mid in delivered + withdrawn:
                messages.pop(mid, None)
            for mid, message in messages.items():
                message['withdraw'] = mid in result.get('steer_withdraw', [])
            for message in result.get('steer', []):
                if message['id'] not in messages:
                    pictures = message.pop('pictures', [])
                    if pictures:   # first, because the hook cuts a long text at its end
                        paths = [self.fetch(message['id'], n, p) for n, p in enumerate(pictures, 1)]
                        message['text'] = '\n'.join(['Pictures with this message, open them to see them:', *paths, '',
                                                     message['text']]).rstrip()
                    messages[message['id']] = message = dict(message, state='pending')
                    # Relative on the wire, so the two hosts' clocks need not agree.
                    if 'expires_in' in message:
                        message['expires'] = time.time() + message.pop('expires_in')
            # Save before publishing files: a crash must not forget an unacknowledged delivery.
            self.save()
            inbox.sync(self.state['steer_dir'], messages)
            self.save()
        elif action == 'deregister':
            self.state = {}
            self.save()
        return result


def alive(pid=None, tmux=None):
    if pid is not None:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            pass
    if tmux is not None:
        tmux = tmux[1:] if tmux.startswith('=') else tmux   # a caller's own exact-match mark; it is added below
        # Standalone clients keep their local tmux behavior. On a fleetctl host, the same session name may
        # exist on several servers: resolve the registry row instead of probing the broker's default server.
        if os.environ.get('FLEETCTL_REGISTRY_PATH', '').strip():
            from fleetctl import runtime_for, session_runtime_from_env
            from fleetctl.registry import named_row
            return runtime_for(session_runtime_from_env(), named_row(tmux)).has_session(tmux)
        # "=" matches the whole name. Without it tmux takes dev-2 for dev once dev is gone.
        return subprocess.run(['tmux', 'has-session', '-t', '=' + tmux],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state', help='0600 credential file, required except for mint')
    parser.add_argument('--server', default=os.environ.get('AGENTDIR_SERVER', 'http://127.0.0.1:8790'))
    commands = parser.add_subparsers(dest='command', required=True)
    mint = commands.add_parser('mint')
    mint.add_argument('--name', required=True)
    mint.add_argument('--ttl', type=int, default=600)
    enroll = commands.add_parser('enroll')
    enroll.add_argument('--name', required=True)
    enroll.add_argument('--token', help='or read token from stdin')
    register = commands.add_parser('register')
    register.add_argument('--kind', choices=adapters.KINDS, default='generic')
    register.add_argument('--caps', default='', help='comma-separated view,steer,tail')
    register.add_argument('--view-url')
    register.add_argument('--ttl', type=int, default=60)
    register.add_argument('--steer-dir', help='private per-agent inbox/log directory for the PostToolUse '
                          'hook; without it, messages are turned off and undelivered ones withdrawn')
    register.add_argument('--interrupt-command', type=shlex.split, help='ends and restarts the agent\'s turn for '
                          'an urgent message, for example viewer.clients.tmux_turn; run without a shell, with "stop" '
                          'and then "resume" added; needs --steer-dir')
    register.add_argument('--page-commands', default='', help='comma-separated compact,clear: buttons on the page for '
                          'whoever may send messages; run through --interrupt-command with that word added (default: none)')
    beat = commands.add_parser('beat')
    beat.add_argument('--every', type=float, help='defaults to registered ttl/3')
    lifetime = beat.add_mutually_exclusive_group()
    lifetime.add_argument('--while-pid', type=int)
    lifetime.add_argument('--while-tmux')
    status = commands.add_parser('status')
    status.add_argument('status', choices=('busy', 'idle'))
    ack = commands.add_parser('ack-wake', help='acknowledge a dashboard wake after the agent consumes it')
    ack.add_argument('id')
    tail = commands.add_parser('tail', help='follow and push a session transcript')
    source = tail.add_mutually_exclusive_group(required=True)
    source.add_argument('--transcript', help='the session file')
    source.add_argument('--transcript-dir', help='follow the newest *.jsonl directly in this directory '
                        '(codex: anywhere below it, normally $CODEX_HOME/sessions)')
    tail.add_argument('--cwd', help='codex with --transcript-dir: only sessions started in this directory')
    tail.add_argument('--skip-sources', default='exec', help='codex with --transcript-dir: comma-separated session '
                      'sources to ignore (default: exec, so a nested "codex exec" is not taken for the agent; '
                      '"" follows every source)')
    tail.add_argument('--pull-every', type=float, default=5, help='seconds between checks for messages from the '
                      'Agents tab, with a steer directory (default 5, at most ttl/3)')
    tail.add_argument('--share-memory', metavar='DIR', help='show the names and descriptions of the Markdown notes in this '
                      'directory to everyone who may read the transcript (default: not shared)')
    tail.add_argument('--lines', type=int, default=2000, help='local replay ring (1..10000)')
    owner = tail.add_mutually_exclusive_group()
    owner.add_argument('--while-pid', type=int)
    owner.add_argument('--while-tmux')
    commands.add_parser('deregister')
    args = parser.parse_args(argv)
    try:
        if args.command == 'mint':
            key = auth.private_read(os.environ['AGENTDIR_ENROLL_KEY_FILE'])
            print(auth.mint(key, args.name, args.ttl))
            return
        if not args.state:
            raise ValueError('--state FILE is required')
        client = Client(args.state, args.server)
        if args.command == 'enroll':
            client.call('enroll', {'name': args.name, 'token': args.token or input().strip()})
        elif args.command == 'register':
            data = dict(name=client.state.get('name'), kind=args.kind,
                        caps=list(filter(None, args.caps.split(','))), ttl=args.ttl)
            if args.view_url is not None:
                data['view_url'] = args.view_url
            if args.interrupt_command and not args.steer_dir:
                raise ValueError('--interrupt-command needs --steer-dir')
            page_commands = list(filter(None, args.page_commands.split(',')))
            if set(page_commands) - {'compact', 'clear'}:
                raise ValueError('--page-commands takes compact and clear')
            if page_commands and not args.interrupt_command:
                raise ValueError('--page-commands needs --interrupt-command')
            if args.steer_dir:
                if client.state.get('steer_pending') and client.state.get('steer_dir') != os.path.abspath(args.steer_dir):
                    raise ValueError('cannot move steer directory with pending messages')
                inbox.sync(args.steer_dir, {})
                client.state['steer_dir'] = os.path.abspath(args.steer_dir)
                client.state['interrupt_command'] = args.interrupt_command or []
                client.state['page_commands'] = page_commands
                client.save()
            delivered = [] if args.steer_dir else client.steer_off()
            if delivered:  # before registering: the server takes receipts only while messages are on
                client.call('beat', {'steer_delivered': delivered})
            client.call('register', data)
        elif args.command == 'ack-wake':
            client.call('beat', {'steer_delivered': [args.id]})
        elif args.command == 'beat':
            interval = args.every if args.every is not None else client.state.get('ttl', 60) / 3
            if not 0 < interval <= client.state.get('ttl', 60) / 3:
                raise ValueError('--every must be positive and at most ttl/3')
            if args.while_pid is not None and args.while_pid <= 0:
                raise ValueError('--while-pid must be positive')
            retry_limit = min(interval, 30)
            retry_delay = min(retry_limit, 1)
            try:
                while alive(args.while_pid, args.while_tmux):
                    try:
                        client.interrupts(client.call('beat'))
                    except (OSError, http.client.HTTPException, APIError) as exc:
                        if isinstance(exc, APIError) and not (exc.status in (408, 429) or
                                                              500 <= exc.status < 600):
                            raise
                        time.sleep(retry_delay)
                        retry_delay = min(retry_delay * 2, retry_limit)
                    else:
                        retry_delay = min(retry_limit, 1)
                        time.sleep(interval)
            except KeyboardInterrupt:
                pass
            # Only a deliberate interrupt or owner disappearance revokes the kid.
            # Unexpected errors must leave credentials intact for a later restart.
            client.call('deregister')
        elif args.command == 'status':
            client.call('beat', {'status': args.status})
        elif args.command == 'tail':
            from .tail import Newest, NewestCodex, follow
            if not 1 <= args.lines <= 10000:
                raise ValueError('--lines must be 1..10000')
            if not args.pull_every > 0:
                raise ValueError('--pull-every must be positive')
            if args.while_pid is not None and args.while_pid <= 0:
                raise ValueError('--while-pid must be positive')
            codex = client.state.get('registration', {}).get('kind') == 'codex'
            if args.cwd and not (codex and args.transcript_dir):
                raise ValueError('--cwd needs --transcript-dir and an agent registered as --kind codex')
            skip = tuple(filter(None, args.skip_sources.split(',')))
            path = args.transcript or (NewestCodex(args.transcript_dir, args.cwd, skip=skip) if codex
                                       else Newest(args.transcript_dir))
            follow(client, path, lambda: alive(args.while_pid, args.while_tmux), lines=args.lines,
                   pull_every=args.pull_every, memory_dir=args.share_memory)
        else:
            client.call('deregister')
    except KeyboardInterrupt:
        return
    except (ValueError, OSError, KeyError, EOFError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()

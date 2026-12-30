"""tmux_turn.py: end the turn of a Claude Code agent in tmux, start a new one with one fixed line, or type a command.

    python3 -m viewer.clients.tmux_turn --socket PATH --session NAME [--prompt LINE] stop|resume|compact|clear

The agent directory's client runs this for the Agents tab (`register --interrupt-command`):

- `stop` presses Escape once, and only when the pane shows a running turn. A turn that has already ended is fine.
  On an open question Escape would answer it, so that refuses, and so does a prompt with unsent text in it.
- `resume` types the fixed line and Enter into the empty prompt. The message itself is never typed: the agent's
  UserPromptSubmit hook (viewer/steer.py) hands it over with that line.
- `compact` and `clear` type /compact or /clear and Enter, also only into the empty prompt of an idle agent.

Exit 0 means done. Otherwise the first line of output says why not, in words for the page.
"""
import argparse
import sys
import time

PROMPT = 'New message from the Agents tab: read it first.'
STOP_S = 6     # how long a turn may take to end after Escape
POLL_S = 0.3


class Refused(Exception):
    pass


class Turn:
    def __init__(self, runtime, name, prompt=PROMPT, clock=time.monotonic, sleep=time.sleep):
        from fleetctl import panes
        self.panes, self.runtime, self.name, self.prompt = panes, runtime, name, prompt
        self.clock, self.sleep = clock, sleep
        self.gate = panes.PaneGate(runtime, panes.ClaudeCodeClassifier(), allowed=(prompt,), poll_s=POLL_S, sleep=sleep)

    def read(self):
        """Whether a turn is running. Refuses on a pane where neither Escape nor typing is safe."""
        seen = self.gate.observe(self.name)
        if seen.state == self.panes.DIALOG:
            raise Refused('a question is open in its pane')
        if seen.composer:
            raise Refused('there is unsent text in its prompt')
        if seen.state == self.panes.UNKNOWN:
            raise Refused('its pane could not be read')
        return seen.state == self.panes.BUSY and seen.detail != self.panes.BACKGROUND_TASK

    def leave_copy_mode(self):
        if not self.runtime.exit_copy_mode(self.name):
            raise Refused('its pane could not be reached')

    def stop(self):
        self.leave_copy_mode()
        if not self.read():
            return
        if not self.runtime.send_keys(self.name, 'Escape'):
            raise Refused('its pane could not be reached')
        deadline, ended = self.clock() + STOP_S, 0
        while ended < 2:   # two reads in a row: the screen may be half drawn
            if self.clock() >= deadline:
                raise Refused('it kept working after the interrupt')
            self.sleep(POLL_S)
            ended = 0 if self.read() else ended + 1

    def resume(self):
        self.type(self.prompt)

    def compact(self):
        self.type('/compact')

    def clear(self):
        self.type('/clear')

    def type(self, line):
        self.leave_copy_mode()
        if self.read():
            raise Refused('it went on with something else')
        if not self.runtime.send_literal(self.name, line):
            raise Refused('its pane could not be reached')
        for _ in range(3):   # until the prompt is redrawn
            self.sleep(POLL_S)
            typed = self.gate.observe(self.name)
            if typed.composer == line and typed.exact and not typed.dim:
                break
        else:
            if line.startswith(typed.composer or ''):   # else somebody else is typing there too: leave it
                self.gate.force_clear(self.name)
            raise Refused('its prompt did not take the line')
        if not self.runtime.send_keys(self.name, 'Enter'):
            raise Refused('its pane could not be reached')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--socket', default='', help="the tmux server's socket path (default: your own server)")
    parser.add_argument('--session', required=True)
    parser.add_argument('--prompt', default=PROMPT, help='one short line (default: %(default)s)')
    parser.add_argument('step', choices=('stop', 'resume', 'compact', 'clear'))
    args = parser.parse_args(argv)
    if not args.prompt.strip() or not args.prompt.isprintable():
        parser.error('--prompt must be one line of text')
    try:
        from fleetctl.tmux import TmuxRuntime
    except ImportError:
        parser.error('this needs the core eph-broker package or a source checkout')
    try:
        getattr(Turn(TmuxRuntime(socket=args.socket), args.session, args.prompt.strip()), args.step)()
    except Refused as exc:
        print(exc)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())

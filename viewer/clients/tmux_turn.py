"""tmux_turn.py: end the turn of a Claude Code agent in tmux, start a new one with one fixed line, or type a command.

    python3 -m viewer.clients.tmux_turn --socket PATH --session NAME [--prompt LINE] stop|resume|compact|clear

The agent directory's client runs this for the Agents tab (`register --interrupt-command`):

- `stop` presses Escape once, and only when the pane shows a running turn. A turn that has already ended is fine.
  On an open question Escape would answer it, so that refuses, and so does a prompt with unsent text in it.
- `resume` types the fixed line and Enter into the empty prompt. The message itself is never typed: the agent's
  UserPromptSubmit hook (viewer/steer.py) hands it over with that line.
- `compact` and `clear` type /compact or /clear and Enter, also only into the empty prompt of an idle agent, and look
  whether the prompt took it. `clear` drops the conversation, so it also refuses while a background command runs (nobody would
  be left to read it) and on a pane too short to see whether a turn has started.

A line that is typed but not submitted is taken back, unless somebody else's text is in the prompt too.

Exit 0 means done. A line of output with it means sent, but the pane did not show whether it was taken. Otherwise the
first line of output says why not. Both are in words for the page.
"""
import argparse
import sys
import time

PROMPT = 'New message from the Agents tab: read it first.'
STOP_S = 6     # how long a turn may take to end after Escape
TAKEN_S = 3    # how long the prompt may take to empty after Enter
POLL_S = 0.3


class Refused(Exception):
    pass


class Turn:
    def __init__(self, runtime, name, prompt=PROMPT, clock=time.monotonic, sleep=time.sleep):
        from fleetctl import panes
        self.panes, self.runtime, self.name, self.prompt = panes, runtime, name, prompt
        self.clock, self.sleep = clock, sleep
        self.gate = panes.PaneGate(runtime, panes.ClaudeCodeClassifier(), allowed=(prompt,), poll_s=POLL_S, sleep=sleep)

    def read(self, sure=False):
        """Whether a turn is running. Refuses on a pane where neither Escape nor typing is safe, and with `sure`
        also while a background command runs."""
        seen = self.gate.observe(self.name)
        if seen.state == self.panes.DIALOG:
            raise Refused('a question is open in its pane')
        if seen.composer:
            raise Refused('there is unsent text in its prompt')
        if seen.state == self.panes.UNKNOWN:
            raise Refused('its pane could not be read')
        if sure and seen.detail == self.panes.BACKGROUND_TASK:
            raise Refused('a background command still runs in it')
        return self.running(seen)

    def running(self, seen):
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
        return self.taken('/compact')

    def clear(self):
        # Only this first look can tell: the list of commands covers the footer once the word is typed.
        self.type('/clear', sure=True)
        return self.taken('/clear')

    def type(self, line, sure=False):
        self.leave_copy_mode()
        before = self.above()
        if self.read(sure):
            raise Refused('it went on with something else')
        if not self.runtime.send_literal(self.name, line):
            raise Refused('its pane could not be reached')
        why = 'its prompt did not take the line'
        for _ in range(3):   # until the prompt is redrawn
            self.sleep(POLL_S)
            typed = self.gate.observe(self.name)
            if typed.composer == line and typed.exact and not typed.dim:
                # With text in the prompt the footer no longer says that a turn runs, and while an answer is written
                # there is no spinner either. But a turn that starts always adds lines above the prompt.
                now = self.above()
                if self.running(typed) or before[len(before) - len(now):] != now:
                    why = 'it went on with something else'
                    break
                if sure and not now:
                    why = 'its pane is too short to see what it does'
                    break
                if self.runtime.send_keys(self.name, 'Enter'):
                    return
                why = 'its pane could not be reached'
                break
        self.take_back(line, why)

    def above(self):
        """The lines above the prompt. The list of commands can push some off the top, so compare from the end."""
        return (self.gate.classifier.above_prompt(self.runtime.capture_styled(self.name)) or '').rstrip().splitlines()

    def taken(self, line):
        """After Enter: None once the prompt is free of the line, or a note when the pane does not show it."""
        for _ in range(int(TAKEN_S / POLL_S)):
            self.sleep(POLL_S)
            held = self.held()
            if held is not None and line not in held:
                return None
        if held == line:
            self.take_back(line, 'its prompt kept the line after Enter')
        return 'its pane did not show whether it was taken'

    def held(self):
        """What the prompt holds, or None when that cannot be read. In a short pane the list of commands pushes the
        prompt's upper rule off the screen, so this also reads a prompt that starts on the top row."""
        seen = self.gate.observe(self.name)
        if seen.composer is None and seen.state != self.panes.DIALOG:
            facts, text = self.runtime.pane_facts(self.name), self.runtime.capture_styled(self.name)
            if text and facts and not facts.dead and self.gate.classifier.is_harness(facts.command):
                seen = self.gate.classifier.classify('─' * 8 + '\n' + text)
        return None if seen.composer is None else ' '.join(seen.composer.split())   # a long line may be wrapped

    def take_back(self, line, why):
        """Refuse, with our own line out of the prompt again: else it would block every later click and `resume`.
        It went into an empty prompt, so its length in backspaces removes just that. With anything else in the
        prompt somebody is typing there, and it is left alone. Half a sentence is still ours, half a command may not be."""
        for _ in range(3):
            held = self.held()
            if not held or not (held == line or ' ' in held and line.startswith(held)):
                break
            if not self.runtime.send_keys(self.name, *['BSpace'] * len(line)):
                break
            self.sleep(POLL_S)
        raise Refused(why)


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
        note = getattr(Turn(TmuxRuntime(socket=args.socket), args.session, args.prompt.strip()), args.step)()
    except Refused as exc:
        print(exc)
        return 1
    if note:
        print(note)
    return 0


if __name__ == '__main__':
    sys.exit(main())

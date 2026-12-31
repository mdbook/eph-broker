"""A 401 on a signed agentdir call never ends the beat loop; the directory is a stub, so nothing uses the network."""

import importlib.util
import json
import logging
import threading
from pathlib import Path

import pytest


HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("agentdir", HERE / "agentdir" / "__init__.py")
P = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(P)


class Directory:
    """Answers each call with the next scripted status for its action, or 200; checks every signature."""

    def __init__(self, **script):
        self.script = script
        self.calls = []

    def __call__(self, url, body, headers):
        path = url[len("http://directory.example.com"):]
        action = path.rsplit("/", 1)[1]
        ts = headers.get("X-Agentdir-Ts")
        if action != "enroll":
            assert headers["X-Agentdir-Sig"] == P.signature(b"key", "POST", path, ts, body)
        self.calls.append((action, ts))
        statuses = self.script.get(action)
        status = statuses.pop(0) if statuses else 200
        if status != 200:
            raise P.Refused(status, f"directory refused ({status})")
        return {"ok": True}

    def actions(self):
        return [action for action, _ in self.calls]


def make_agent(tmp_path, directory, stored=True):
    key_file = tmp_path / "agentdir.key"
    if stored:
        key_file.write_text(json.dumps({"name": "helper", "kid": "k1", "key": "a2V5"}))
        key_file.chmod(0o600)
    config = dict(url="http://directory.example.com", name="helper", ttl=30, view_url=None,
                  token="one-time", token_file=None, key_file=str(key_file))
    # A frozen clock: only the plugin's own guard can make the second timestamp newer.
    return P.Agent(config, post=directory, clock=lambda: 1_700_000_000_000_000_000)


def run_rounds(agent, monkeypatch, rounds):
    """Run the beat loop on this thread and stop it after the given number of waits."""
    waits = []

    def wait(timeout=None):
        waits.append(timeout)
        if len(waits) >= rounds:
            agent.stopping.set()

    monkeypatch.setattr(agent.wake, "wait", wait)
    agent.run()
    return len(waits)


@pytest.mark.parametrize("action", ["register", "beat", "deregister"])
def test_single_401_is_signed_again_and_the_loop_goes_on(tmp_path, monkeypatch, caplog, action):
    directory = Directory(**{action: [401]})
    assert run_rounds(make_agent(tmp_path, directory), monkeypatch, 2) == 2
    expected = ["register", "beat", "beat", "deregister"]
    expected.insert(expected.index(action), action)
    assert directory.actions() == expected
    stamps = [float(ts) for _, ts in directory.calls]
    assert all(earlier < later for earlier, later in zip(stamps, stamps[1:]))
    assert not [record for record in caplog.records if record.levelno >= logging.WARNING]


def test_each_stale_beat_gets_its_own_retry(tmp_path, monkeypatch):
    directory = Directory(beat=[401, 200, 401, 200])
    assert run_rounds(make_agent(tmp_path, directory), monkeypatch, 2) == 2
    assert directory.actions().count("beat") == 4


def record_pauses(agent, monkeypatch, stop_after=None):
    """Make the pause after a refused round instant and return the list of requested lengths."""
    pauses = []

    def wait(timeout=None):
        pauses.append(timeout)
        if len(pauses) == stop_after:
            agent.stopping.set()
        return agent.stopping.is_set()

    monkeypatch.setattr(agent.stopping, "wait", wait)
    return pauses


def test_refused_rounds_then_accepted_lists_again_without_a_restart(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    # Listed, then three refused rounds; the entry was reaped meanwhile, so the next beat gets a 409.
    directory = Directory(beat=[200] + [401] * 6 + [409])
    agent = make_agent(tmp_path, directory)
    pauses = record_pauses(agent, monkeypatch)
    assert run_rounds(agent, monkeypatch, 3) == 3
    assert pauses == [1, 2, 4]
    assert directory.actions() == ["register"] + ["beat"] * 8 + ["register", "beat", "beat", "deregister"]
    errors = [record.getMessage() for record in caplog.records if record.levelno == logging.ERROR]
    assert len(errors) == 1
    assert "no restart needed" in errors[0]
    assert "key may still be valid" in errors[0]
    assert "only if the key was revoked" in errors[0]
    assert [record.getMessage() for record in caplog.records].count("agentdir: listed as helper") == 2


def test_refused_registration_keeps_trying_too(tmp_path, monkeypatch):
    directory = Directory(register=[401] * 4)
    agent = make_agent(tmp_path, directory)
    pauses = record_pauses(agent, monkeypatch)
    assert run_rounds(agent, monkeypatch, 1) == 1
    assert pauses == [1, 2]
    assert directory.actions() == ["register"] * 5 + ["beat", "deregister"]


def test_refused_pause_grows_to_the_cap_and_stays_there(tmp_path, monkeypatch, caplog):
    directory = Directory(beat=[401] * 24)
    agent = make_agent(tmp_path, directory)
    pauses = record_pauses(agent, monkeypatch, stop_after=12)
    assert run_rounds(agent, monkeypatch, 1) == 0
    assert pauses == [1, 2, 4, 8, 16, 32, 64, 128, 256, 300, 300, 300]
    assert len([record for record in caplog.records if record.levelno == logging.ERROR]) == 1


def test_stop_ends_the_thread_during_a_long_refused_pause(tmp_path, monkeypatch):
    agent = make_agent(tmp_path, Directory(beat=[401, 401]))
    paused = threading.Event()
    real_wait = agent.stopping.wait

    def wait(timeout=None):
        paused.set()
        return real_wait(300)

    monkeypatch.setattr(agent.stopping, "wait", wait)
    agent.start()
    assert paused.wait(5)
    agent.busy()  # a status change does not cut the pause short
    agent.thread.join(0.2)
    assert agent.thread.is_alive()
    agent.stop()
    assert not agent.thread.is_alive()


def test_clock_that_ran_ahead_does_not_block_recovery(tmp_path, monkeypatch):
    now = 1_700_000_000
    offsets = [0, 0, 3600, 3600]  # register and one beat, then a beat and its retry an hour ahead
    accepted = []

    def directory(url, body, headers):
        ts = float(headers["X-Agentdir-Ts"])
        if abs(ts - now) > 60 or (accepted and ts <= accepted[-1]):
            raise P.Refused(401, "directory refused (401)")
        accepted.append(ts)
        return {"ok": True}

    agent = make_agent(tmp_path, directory)
    agent.clock = lambda: (now + (offsets.pop(0) if offsets else 0)) * 10**9
    pauses = record_pauses(agent, monkeypatch, stop_after=5)
    assert run_rounds(agent, monkeypatch, 2) == 2
    assert pauses == [1]


def test_retry_that_finds_the_entry_gone_registers_again(tmp_path, monkeypatch):
    directory = Directory(beat=[401, 409])
    assert run_rounds(make_agent(tmp_path, directory), monkeypatch, 1) == 1
    assert directory.actions() == ["register", "beat", "beat", "register", "beat", "deregister"]


@pytest.mark.parametrize("status", [400, 403])
def test_other_refusals_are_not_retried(tmp_path, monkeypatch, status):
    directory = Directory(register=[status])
    assert run_rounds(make_agent(tmp_path, directory), monkeypatch, 5) == 0
    assert directory.actions() == ["register"]


def test_refused_enrollment_token_is_not_sent_twice(tmp_path, monkeypatch, caplog):
    directory = Directory(enroll=[401])
    assert run_rounds(make_agent(tmp_path, directory, stored=False), monkeypatch, 5) == 0
    assert directory.actions() == ["enroll"]
    assert "mint a new token" in caplog.text
    assert "key may still be valid" not in caplog.text

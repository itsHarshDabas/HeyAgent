"""Talking over the agent stops it, and the rest of that reply stays quiet."""

import threading
import time
from types import SimpleNamespace

import numpy as np

from heyagent.speech.echo import BANDS, HOP_S, EchoGuard, Played
from tests_helpers import make_engine


class ListMic:
    """A microphone that plays back a list of frame loudness values, then goes quiet."""

    def __init__(self, levels, frame=480):
        self.frames = [np.full(frame, lv, np.float32) * np.where(np.arange(frame) % 2, 1, -1) for lv in levels]
        self.done = threading.Event()

    def start(self):
        pass

    def stop(self):
        pass

    def read(self, timeout=0.1):
        if self.frames:
            return self.frames.pop(0)
        self.done.set()
        time.sleep(0.01)
        return None


class Playing:
    """Stands in for the player: 'busy' for as long as the test says, and records stops."""

    def __init__(self):
        self.playing = threading.Event()
        self.stops = 0
        self.played = Played()

    def play(self, audio, sr):
        return True

    def stop(self):
        self.stops += 1


def run_loop(monkeypatch, tmp_path, fake_cli, levels, starts_at=0):
    engine, bus, _ = make_engine(monkeypatch, tmp_path, fake_cli)
    player = Playing()
    if not starts_at:
        player.playing.set()  # our voice is playing the whole time
    engine.player = engine.speaker.player = player
    mic = levels if isinstance(levels, ListMic) else ListMic(levels)
    read, frames = mic.read, len(mic.frames)

    def read_and_play(timeout=0.1):
        if frames - len(mic.frames) == starts_at:
            player.playing.set()
        return read(timeout)

    mic.read = read_and_play
    monkeypatch.setattr("heyagent.engine.Microphone", lambda *a, **k: mic)
    engine.audio_enabled = True
    engine.active = "claude"
    engine._last_activity = time.monotonic() + 999
    events = []
    bus.subscribe(lambda ev: events.append(ev))
    engine._on_utterance = lambda audio: None
    t = threading.Thread(target=engine.run, daemon=True)
    t.start()
    assert mic.done.wait(10)
    engine.stop()
    t.join(5)
    return engine, player, [e["type"] for e in events]


SR = 16000


def voice(seconds, pitch, seed, loud):
    """Something like speech: a buzz with its overtones, in syllables, with a different sound for each."""
    rng, n = np.random.default_rng(seed), int(seconds * SR)
    out, t, i = np.zeros(n), np.arange(n) / SR, 0
    while i < n:
        long, gap = int(rng.uniform(0.12, 0.3) * SR), int(rng.uniform(0.02, 0.1) * SR)
        part, tone = t[i:i + long], pitch * rng.uniform(0.85, 1.2)
        peaks = rng.uniform((300, 900, 2300), (800, 2200, 3400))
        syllable = sum(np.sin(2 * np.pi * tone * k * part) * sum(np.exp(-((tone * k - f) / 250) ** 2) for f in peaks)
                       for k in range(1, int(5000 / tone)))
        out[i:i + long] = syllable * np.hanning(len(part))
        i += long + gap
    return (out * loud / np.sqrt(np.mean(out ** 2))).astype(np.float32)


def talk_over(echo, you, at=4.0, late=0.15):
    """Seconds after `at` until the guard notices you, or None. Negative: it took our own voice for you."""
    ours, rng = voice(8, 210, 1, 0.07), np.random.default_rng(3)
    mic = rng.standard_normal(len(ours)).astype(np.float32) * 0.002
    d = int(late * SR)
    room = np.convolve(ours, np.r_[1, np.zeros(400), 0.4, np.zeros(900), 0.2])[: len(ours) - d]
    mic[d:] += room * (echo / 0.07)
    if you:
        said = voice(2, 120, 2, you)
        mic[int(at * SR):int(at * SR) + len(said)] += said
    played = Played()
    guard, rows = EchoGuard(played), Played.analyse(ours, SR)
    for i in range(0, len(ours) - 480, 480):
        now = 100 + (i + 480) / SR
        played.add(rows[i // 160:i // 160 + 3], now - 480 / SR)
        if guard.feed(mic[i:i + 480], now, 0.008):
            return now - 100 - at
    return None


def test_our_own_voice_from_the_speakers_is_not_you():
    for echo in (0.0, 0.01, 0.03, 0.08):
        for late in (0.05, 0.15, 0.4):
            assert talk_over(echo, 0, late=late) is None, (echo, late)


def test_you_are_heard_over_our_voice_from_the_speakers():
    # Also when you are no louder than the speakers: the old rule needed twice their loudness.
    for echo, you in ((0.0, 0.02), (0.02, 0.03), (0.04, 0.04), (0.06, 0.08)):
        after = talk_over(echo, you)
        assert after is not None and 0 < after < 0.8, (echo, you, after)


def test_what_was_cut_off_is_not_expected_back():
    played = Played()
    played.add(np.ones((50, BANDS)), now=10.0)
    played.cut(now=10.1)
    assert not played.grid(10.5, 0.3).any()
    assert played.grid(10.5, 0.5).any()
    played.add(np.ones((5, BANDS)), now=10.2)  # the next sound starts right away, not after the rest of the old
    assert played.grid(10.2 + 5 * HOP_S, 0.05).any()


def test_talking_already_when_the_agent_begins_stops_it(monkeypatch, tmp_path, fake_cli):
    """Only the start of an utterance used to interrupt: whoever was talking by then was talked over."""
    mic = ListMic([0.05] * 60)
    engine, player, types = run_loop(monkeypatch, tmp_path, fake_cli, mic, starts_at=20)
    assert types.index("user_speaking") < types.index("barge_in")
    assert types.count("barge_in") == 1 and player.stops >= 1


def test_voice_over_quiet_echo_interrupts(monkeypatch, tmp_path, fake_cli):
    # Headphones: almost no echo, then the user talks at a normal level.
    _, player, types = run_loop(monkeypatch, tmp_path, fake_cli, [0.004] * 40 + [0.05] * 15 + [0.004] * 40)
    assert "barge_in" in types
    assert player.stops >= 1


def test_short_noise_does_not_interrupt(monkeypatch, tmp_path, fake_cli):
    _, _, types = run_loop(monkeypatch, tmp_path, fake_cli, [0.002] * 60 + [0.2] * 3 + [0.002] * 60)  # 90 ms: a click
    assert "barge_in" not in types


def test_rest_of_reply_is_hushed_after_interrupt(monkeypatch, tmp_path, fake_cli):
    engine, bus, fake_tts = make_engine(monkeypatch, tmp_path, fake_cli)
    said = []
    engine.speaker.say = lambda text, voice=None: said.append(text)
    engine.speaker.feed = lambda text, voice=None: said.append(text)
    engine.speaker.flush = lambda voice=None: said.append("<flush>")

    def ask(text, on_chunk, on_activity):
        on_chunk("First sentence. ")
        engine._hush()  # the user talks over it here
        on_chunk("Second sentence that should not be spoken. ")
        return "First sentence. Second sentence that should not be spoken."

    agent = SimpleNamespace(name="claude", ask=ask, session_id=None, label="Claude Code")
    engine._run_turn(agent, "hi")
    assert said == ["First sentence. "]
    # The next turn speaks normally again.
    said.clear()
    engine._run_turn(SimpleNamespace(name="claude", session_id=None, label="Claude Code",
                                     ask=lambda t, on_chunk, on_activity: (on_chunk("Hello. "), "Hello.")[1]), "again")
    assert said == ["Hello. ", "<flush>"]


def test_stop_command_hushes_too(monkeypatch, tmp_path, fake_cli):
    engine, _, _ = make_engine(monkeypatch, tmp_path, fake_cli)
    engine._turn_seq = 4
    engine._handle_command({"cmd": "stop"})
    assert engine._hushed_turn == 4

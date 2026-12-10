"""Answering an approval question by voice: the quick "yes" that used to get lost."""

import time

import numpy as np
import pytest

from heyagent.engine import APPROVAL_HINT, classify_approval
from heyagent.speech.vad import Segmenter

FRAME = 480  # 30 ms at 16 kHz


def _frame(level, rng):
    return (rng.standard_normal(FRAME) * level).astype(np.float32)


def _say_yes_after_our_voice(learn_noise_while_talking: bool, yes_ms=330, gap_ms=150, min_speech_ms=250):
    """Quiet room, 3 s of our own voice echoing at 0.02 RMS, a short gap, then a quick "yes"."""
    rng = np.random.default_rng(1)
    s = Segmenter(min_speech_ms=min_speech_ms)
    for _ in range(100):
        s.feed(_frame(0.002, rng))
    for _ in range(100):
        s.feed(_frame(0.02, rng), boost=4.0, learn_noise=learn_noise_while_talking)
    for _ in range(gap_ms // 30):
        s.feed(_frame(0.002, rng), learn_noise=learn_noise_while_talking)
    events = []
    for _ in range(yes_ms // 30):
        events.append(s.feed(_frame(0.03, rng)))
    for _ in range(40):
        events.append(s.feed(_frame(0.002, rng)))
    return [e for e in events if e and e.kind == "end" and e.audio is not None]


def test_our_own_voice_is_not_learnt_as_background_noise():
    rng = np.random.default_rng(2)
    s = Segmenter()
    for _ in range(100):
        s.feed(_frame(0.002, rng))
    quiet = s.noise
    for _ in range(100):
        s.feed(_frame(0.02, rng), boost=4.0)  # while talking
    for _ in range(20):
        s.feed(_frame(0.006, rng), learn_noise=False)  # echo tail just after
    assert s.noise == pytest.approx(quiet)
    # Before the fix the echo raised the noise floor and the "yes" never started a segment.
    assert _say_yes_after_our_voice(learn_noise_while_talking=False)


def test_a_quick_yes_is_kept_at_an_approval():
    assert not _say_yes_after_our_voice(False, yes_ms=180)  # normal floor: a 180 ms "yes" is a click
    assert _say_yes_after_our_voice(False, yes_ms=180, min_speech_ms=100)


@pytest.mark.parametrize("text,decision", [
    ("Yeah, no problem", "allow"), ("sure, no worries", "allow"), ("I don't mind", "allow"),
    ("why not", "allow"), ("go for it!", "allow"), ("Yep, run it", "allow"), ("Mm-hmm.", "allow"),
    ("uh huh", "allow"), ("sounds good", "allow"), ("Perfect.", "allow"), ("Haan.", "allow"), ("do it", "allow"),
    ("don't do it", "deny"), ("not now", "deny"), ("yes, but wait", "deny"), ("nah", "deny"),
    ("Yes or no?", "deny"),
    ("what do you mean", None), ("please explain that", None), ("good question, what is it", None), ("", None),
])
def test_classify_more_ways_of_saying_it(text, decision):
    assert classify_approval(text) == decision


def _engine(monkeypatch, tmp_path, fake_cli, heard):
    from tests_helpers import make_engine

    engine, bus, fake = make_engine(monkeypatch, tmp_path, fake_cli)

    class STT:
        hints = []

        def transcribe(self, audio, sr=16000, hint=None):
            self.hints.append(hint)
            return heard.pop(0)

    engine._stt = STT()
    engine._approvals.append({"id": "r1", "agent": "claude", "tool": "Bash", "summary": "Running npm test"})
    engine._ask_current_approval()
    return engine, bus, fake


def _wait_spoken(fake, needle, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if any(needle in s for s, _ in fake.spoken):
            return True
        time.sleep(0.02)
    return False


def test_question_has_no_yes_word_and_whisper_is_primed_for_answers(monkeypatch, tmp_path, fake_cli):
    engine, bus, fake = _engine(monkeypatch, tmp_path, fake_cli, ["Yes."])
    assert _wait_spoken(fake, "Yes or no?")
    assert classify_approval(engine._approval_said.split(". ")[-1]) != "allow"
    engine._on_utterance(np.zeros(1600, np.float32))
    assert engine._stt.hints == [APPROVAL_HINT]
    res = [e for e in bus.history if e.get("type") == "approval_result"][-1]
    assert res["decision"] == "allow" and not engine._approvals


def test_our_question_echoing_back_is_ignored(monkeypatch, tmp_path, fake_cli):
    engine, bus, _ = _engine(monkeypatch, tmp_path, fake_cli, ["Yes or no?", "yes"])
    engine._seg_over_us = True
    engine._on_utterance(np.zeros(1600, np.float32))
    assert engine._approvals, "the echo must not answer the question"
    engine._seg_over_us = False
    engine._on_utterance(np.zeros(1600, np.float32))
    assert not engine._approvals


def test_unclear_answer_asks_again_only_once(monkeypatch, tmp_path, fake_cli):
    engine, bus, fake = _engine(monkeypatch, tmp_path, fake_cli, ["hmm", "erm", "sure"])
    engine._on_utterance(np.zeros(1600, np.float32))
    engine._on_utterance(np.zeros(1600, np.float32))
    assert _wait_spoken(fake, "didn't catch that")
    time.sleep(0.2)
    assert sum("didn't catch that" in s for s, _ in fake.spoken) == 1
    assert engine._approvals
    engine._on_utterance(np.zeros(1600, np.float32))
    assert not engine._approvals

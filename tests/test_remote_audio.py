"""Push-to-talk audio sent from the HeyRemote phone app."""

import base64
import io
import wave

import numpy as np

from heyagent.speech.remote_audio import decode
from test_engine_control import make_engine, wait_for


def wav_b64(seconds=0.5, sr=44100, channels=2):
    n = int(seconds * sr)
    tone = (np.sin(np.arange(n) * 440 * 2 * np.pi / sr) * 8000).astype("<i2")
    pcm = np.repeat(tone[:, None], channels, axis=1).tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm)
    return base64.b64encode(buf.getvalue()).decode()


def test_decode_wav_resamples_to_mono_16k():
    audio = decode(wav_b64(), 16000)
    assert audio.dtype == np.float32 and abs(len(audio) - 8000) < 50


def test_decode_rejects_junk():
    import pytest

    for bad in ("", "!!!", base64.b64encode(b"x" * (3 * 1024 * 1024)).decode()):
        with pytest.raises(ValueError):
            decode(bad)


class FakeSTT:
    def __init__(self, text):
        self.text = text
        self.calls = 0

    def transcribe(self, audio, sr=16000):
        self.calls += 1
        return self.text

    def maybe_unload(self):
        pass


def test_phone_audio_talks_to_the_chosen_agent_without_a_wake_word(monkeypatch, tmp_path, fake_cli):
    engine, bus, _ = make_engine(monkeypatch, tmp_path, fake_cli)
    engine._wake_stt = engine._stt = FakeSTT("check the build please")
    engine._handle_command({"cmd": "audio", "agent": "codex", "format": "wav", "data": wav_b64()})
    assert engine.active == "codex"
    assert wait_for(lambda: any(e.get("role") == "agent" for e in bus.history))
    user = [e for e in bus.history if e.get("type") == "transcript" and e.get("role") == "user"][0]
    assert user["text"] == "check the build please" and user["agent"] == "codex"


def test_bad_phone_audio_reports_an_error(monkeypatch, tmp_path, fake_cli):
    engine, bus, _ = make_engine(monkeypatch, tmp_path, fake_cli)
    engine._handle_command({"cmd": "audio", "agent": "codex", "data": "bm90IGF1ZGlv"})
    assert any(e.get("type") == "error" for e in bus.history)
    assert engine.active is None

import time

import numpy as np

from heyagent import config
from heyagent.control import ControlClient, ControlServer
from heyagent.engine import Engine
from heyagent.events import EventBus
from heyagent.speech import tts as tts_mod


class FakeTTS(tts_mod.TTS):
    name = "fake"
    voices = {"v1": "one"}

    def __init__(self):
        self.spoken = []

    def synth(self, text, voice=None):
        self.spoken.append((text, voice))
        return np.zeros(10, np.float32), 16000


class FakePlayer:
    import threading

    playing = threading.Event()

    def play(self, audio, sr):
        return True

    def stop(self):
        pass


def make_engine(monkeypatch, tmp_path, fake_cli):
    cfg = config.load(tmp_path / "none.toml")
    cfg["general"]["chimes"] = False
    cfg["general"]["thinking_filler_after"] = 0
    cfg["general"]["approvals"] = "off"
    for kind in ("claude", "codex", "gemini", "opencode", "cline"):
        cfg["agents"][kind]["command"] = fake_cli(kind)
        cfg["agents"][kind]["workdir"] = str(tmp_path)
    fake = FakeTTS()
    monkeypatch.setattr("heyagent.engine.build_tts", lambda cfg, log=None: fake)
    monkeypatch.setattr("heyagent.engine.Player", lambda device=None: FakePlayer())
    bus = EventBus()
    return Engine(cfg, bus, audio=False), bus, fake


def wait_for(pred, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


def test_text_turn_through_control_server(monkeypatch, tmp_path, fake_cli):
    engine, bus, fake = make_engine(monkeypatch, tmp_path, fake_cli)
    server = ControlServer(bus, engine.command, engine.snapshot, port=0)
    server.start()
    import threading

    t = threading.Thread(target=engine.run, daemon=True)
    t.start()
    client = ControlClient()
    assert client.hello["type"] == "hello"
    assert {a["name"] for a in client.hello["agents"]} == {"claude", "codex", "gemini", "opencode", "cline"}

    client.send({"cmd": "text", "agent": "codex", "text": "check the build"})
    assert wait_for(lambda: any(e.get("role") == "agent" for e in bus.history))
    agent_ev = [e for e in bus.history if e.get("type") == "transcript" and e.get("role") == "agent"][0]
    assert agent_ev["agent"] == "codex" and "check the build" in agent_ev["text"]
    assert wait_for(lambda: fake.spoken)
    assert fake.spoken[0][1] == "am_michael"  # Codex's own voice

    client.send({"cmd": "set_voice", "agent": "codex", "voice": "bm_george"})
    assert wait_for(lambda: config.load_prefs().get("agents", {}).get("codex", {}).get("voice") == "bm_george")

    client.send({"cmd": "shutdown"})
    t.join(timeout=5)
    client.close()
    server.close()
    assert not t.is_alive()


def test_wake_utterance_starts_conversation(monkeypatch, tmp_path, fake_cli):
    engine, bus, fake = make_engine(monkeypatch, tmp_path, fake_cli)

    class FakeSTT:
        def __init__(self, text):
            self.text = text

        def transcribe(self, audio, sr=16000):
            return self.text

        def maybe_unload(self):
            pass

    engine._wake_stt = engine._stt = FakeSTT("Hey Gemini, what's the weather like")
    engine._on_utterance(np.zeros(16000, np.float32))
    assert engine.active == "gemini"
    assert wait_for(lambda: any(e.get("role") == "agent" for e in bus.history))

    engine._stt = FakeSTT("okay bye")
    engine._turn_thread.join()
    engine._on_utterance(np.zeros(16000, np.float32))
    assert engine.active is None


def test_ignores_speech_without_wake_word(monkeypatch, tmp_path, fake_cli):
    engine, bus, fake = make_engine(monkeypatch, tmp_path, fake_cli)

    class FakeSTT:
        def transcribe(self, audio, sr=16000):
            return "I think Claude is great"

    engine._wake_stt = engine._stt = FakeSTT()
    engine._on_utterance(np.zeros(16000, np.float32))
    assert engine.active is None

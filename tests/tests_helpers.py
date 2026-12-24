import numpy as np

from heyagent import config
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
    cfg["general"]["preload"] = False
    for kind in ("claude", "codex", "gemini", "opencode", "cline"):
        cfg["agents"][kind]["command"] = fake_cli(kind)
        cfg["agents"][kind]["workdir"] = str(tmp_path)
    fake = FakeTTS()
    monkeypatch.setattr("heyagent.engine.build_tts", lambda cfg, log=None: fake)
    monkeypatch.setattr("heyagent.engine.Player", lambda device=None: FakePlayer())
    bus = EventBus()
    return Engine(cfg, bus, audio=False), bus, fake



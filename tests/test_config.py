from heyagent import config
from heyagent.speech.tts import agent_voice


def test_load_defaults_without_file(tmp_path):
    cfg = config.load(tmp_path / "missing.toml")
    assert cfg["tts"]["backend"] == "kokoro"
    assert cfg["wake"]["engine"] == "whisper"
    assert cfg["stt"]["backend"] == "faster-whisper"


def test_user_file_merges_and_disables(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('[tts]\nspeed = 1.2\n[agents.gemini]\nenabled = false\n[agents.jarvis]\ntype = "anthropic"\n')
    cfg = config.load(p)
    assert cfg["tts"]["speed"] == 1.2 and cfg["tts"]["backend"] == "kokoro"
    assert "gemini" not in cfg["agents"] and "jarvis" in cfg["agents"]


def test_template_is_valid_toml(tmp_path):
    p = config.write_template(tmp_path / "c.toml")
    cfg = config.load(p)
    assert cfg["agents"]["claude"]["voice"] == "af_heart"


def test_prefs_override(tmp_path):
    config.save_pref(["agents", "claude", "voice"], "bm_george")
    cfg = config.load(tmp_path / "missing.toml")
    assert cfg["agents"]["claude"]["voice"] == "bm_george"


def test_agent_voices_are_distinct_and_backend_aware(tmp_path):
    cfg = config.load(tmp_path / "missing.toml")
    voices = {agent_voice(cfg, n, a) for n, a in cfg["agents"].items()}
    assert len(voices) == len(cfg["agents"])
    cfg["tts"]["backend"] = "openai"
    assert agent_voice(cfg, "claude", cfg["agents"]["claude"]) == "alloy"

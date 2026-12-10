"""Configuration: built-in defaults deep-merged with the user's config.toml."""

from __future__ import annotations

import copy
import sys
from pathlib import Path
from typing import Any

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

from heyagent import paths

DEFAULTS: dict[str, Any] = {
    "general": {
        "default_agent": "claude",
        # After a reply, keep listening this many seconds without needing the wake word again.
        "conversation_timeout": 12.0,
        "end_phrases": ["bye", "goodbye", "that's all", "thats all", "stop listening", "hang up", "thank you bye"],
        # Interrupt the agent's voice by talking over it (works best with headphones).
        "barge_in": True,
        # Say a short filler ("One sec.") when the agent takes longer than this to answer. 0 disables.
        "thinking_filler_after": 2.5,
        "thinking_fillers": ["One sec.", "Let me check.", "Give me a moment."],
        "chimes": True,
        # Ask out loud before an agent runs commands or edits files ("voice") or leave it to the
        # agent's own permission settings ("off"). Voice approvals currently work with Claude Code.
        "approvals": "voice",
        "approval_timeout": 90,
        "control_port": 47821,
    },
    "audio": {
        "enabled": True,  # false = text only (TUI typing), handy on machines without a mic
        "input_device": None,
        "output_device": None,
        "sample_rate": 16000,
        "frame_ms": 30,
        # Speech detection: a frame is speech if its loudness is above both of these.
        "vad_threshold": 0.008,  # absolute RMS floor (0..1)
        "vad_ratio": 3.0,  # times the measured background noise
        "barge_in_ratio": 4.0,  # extra multiplier while HeyAgent is speaking (echo guard)
        "silence_ms": 800,  # this much silence ends your turn
        "min_speech_ms": 250,
        "max_utterance_s": 30,
    },
    "wake": {
        # "whisper": free, local, any wake word, runs only when someone is speaking (default)
        # "openwakeword": always-on tiny neural detector, needs one model per wake word
        # "none": no wake word; use push-to-talk from the TUI
        "engine": "whisper",
        "greetings": ["hey", "hi", "hello", "okay", "ok", "yo", "hay", "a"],
        "openwakeword_models": {},  # e.g. { claude = "C:/models/hey_claude.onnx" }
        "openwakeword_threshold": 0.5,
        "max_wake_utterance_s": 8,
    },
    "stt": {
        "backend": "faster-whisper",  # "faster-whisper" (local) | "openai" (cloud)
        # small.en is far more accurate than base/tiny (names like "Claude" especially) and still
        # runs comfortably on a CPU. Using the same model for wake words shares one copy in memory.
        # Lighter: "base.en". Even better on a fast machine or GPU: "medium.en", "distil-large-v3".
        "model": "small.en",
        "wake_model": "small.en",
        "beam_size": 5,
        "device": "cpu",
        "compute_type": "int8",
        "language": "en",
        "unload_after_idle_s": 600,
        "openai_model": "gpt-4o-mini-transcribe",
    },
    "tts": {
        # "kokoro" (default): natural open voices, local and free.
        # "piper" | "system" (also local) | "openai" | "elevenlabs" (cloud, paid)
        "backend": "kokoro",
        "voice": "af_heart",  # default voice; each agent can set its own `voice`
        "speed": 1.05,
        "kokoro_model": "full",  # "full" (best), "fp16", or "int8" (lightest)
        "kokoro_dir": "",
        "piper_voice": "",
        "system_rate": 185,
        "system_voice": "",
        "openai_model": "gpt-4o-mini-tts",
        "openai_voice": "alloy",
        "elevenlabs_voice_id": "JBFqnCBsd6RMkjVDRZzb",
        "elevenlabs_model": "eleven_flash_v2_5",
    },
    "agents": {
        "claude": {
            "type": "claude-code",
            "label": "Claude Code",
            "voice": "af_heart",
            "wake_words": ["claude", "cloud", "clod", "claud", "clawed"],
            "command": "claude",
            "workdir": "~",
            "extra_args": [],
            "timeout": 600,
        },
        "codex": {
            "type": "codex",
            "label": "Codex",
            "voice": "am_michael",
            "wake_words": ["codex", "codecs", "codex's", "kodak's"],
            "command": "codex",
            "workdir": "~",
            "extra_args": [],
            "timeout": 600,
        },
        "gemini": {
            "type": "gemini",
            "label": "Gemini",
            "voice": "bf_emma",
            "wake_words": ["gemini", "jiminy", "gemine", "germany"],
            "command": "gemini",
            "workdir": "~",
            "extra_args": [],
            "timeout": 600,
        },
        "opencode": {
            "type": "opencode",
            "label": "OpenCode",
            "voice": "am_fenrir",
            "wake_words": ["open code", "opencode", "open coat"],
            "command": "opencode",
            "workdir": "~",
            "extra_args": [],
            "timeout": 600,
        },
        "cline": {
            "type": "cline",
            "label": "Cline",
            "voice": "af_bella",
            "wake_words": ["cline", "klein", "kline", "clyne"],
            "command": "cline",
            "workdir": "~",
            "extra_args": [],
            "timeout": 600,
        },
    },
}


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


# Lines that older versions wrote into config.toml as plain defaults. If a user's file still has
# them word for word they were never edited, so they follow the newer, better defaults instead of
# pinning the old ones (base.en recognized "Hey Claude" poorly).
_UNTOUCHED_OLD_DEFAULTS = {
    ("stt", "model"): 'model = "base.en"            # "small.en" is more accurate, "tiny.en" is lighter',
    ("audio", "vad_threshold"): "vad_threshold = 0.010",
    ("audio", "silence_ms"): "silence_ms = 700",
}


def _drop_untouched_old_defaults(user: dict[str, Any], raw: str) -> None:
    lines = {line.strip() for line in raw.splitlines()}
    for (section, key), line in _UNTOUCHED_OLD_DEFAULTS.items():
        if line in lines and isinstance(user.get(section), dict):
            user[section].pop(key, None)


def load(path: Path | None = None) -> dict[str, Any]:
    path = path or paths.config_path()
    user: dict[str, Any] = {}
    if path.exists():
        raw = path.read_bytes()
        user = tomllib.loads(raw.decode("utf-8-sig"))
        _drop_untouched_old_defaults(user, raw.decode("utf-8-sig", errors="replace"))
    cfg = deep_merge(DEFAULTS, user)
    # Choices made in the TUI (like an agent's voice) live in prefs.json and win over the file.
    cfg = deep_merge(cfg, load_prefs())
    # Agents explicitly disabled in the user's file are dropped.
    cfg["agents"] = {k: v for k, v in cfg["agents"].items() if v.get("enabled", True)}
    return cfg


TEMPLATE = '''# HeyAgent configuration. Everything here is optional; delete what you don't change.
# Full reference: https://github.com/itsHarshDabas/HeyAgent#configuration

[general]
default_agent = "claude"
conversation_timeout = 12.0   # seconds HeyAgent keeps listening after a reply
barge_in = true               # talk over the agent to interrupt it (best with headphones)
approvals = "voice"           # Claude Code asks "run npm test, yes or no?" and you answer yes / no / always

[audio]
# input_device = "Microphone (USB)"   # run `heyagent devices` to list names or numbers
# output_device = "Speakers"
vad_threshold = 0.008   # raise if background noise wakes it up, lower if it misses you
silence_ms = 800        # how long a pause ends your turn

[wake]
engine = "whisper"   # "whisper" (default, free, local) | "openwakeword" | "none"

[stt]
backend = "faster-whisper"   # local and free. Cloud: "openai" (needs OPENAI_API_KEY)
model = "small.en"           # most accurate on a normal CPU. Lighter: "base.en". GPU: "distil-large-v3"

[tts]
backend = "kokoro"   # natural local voices (free). Also: "piper", "system", "openai", "elevenlabs"
speed = 1.05
# Preview voices with `heyagent voices --play`. Favourites: af_heart, af_bella, am_michael,
# am_fenrir, bf_emma, bm_george (very Jarvis), bm_fable


[agents.claude]
voice = "af_heart"
type = "claude-code"
wake_words = ["claude", "cloud", "clod"]
workdir = "~"            # folder the agent works in
# extra_args = ["--permission-mode", "acceptEdits"]

[agents.codex]
voice = "am_michael"
type = "codex"
wake_words = ["codex", "codecs"]
workdir = "~"

[agents.gemini]
voice = "bf_emma"
type = "gemini"
wake_words = ["gemini", "jiminy"]
workdir = "~"

[agents.opencode]
voice = "am_fenrir"
type = "opencode"
wake_words = ["open code", "opencode"]
workdir = "~"
# model = "anthropic/claude-sonnet-5-5"
# extra_args = ["--auto"]   # auto-approve permissions

[agents.cline]
voice = "af_bella"
type = "cline"
wake_words = ["cline", "klein", "kline"]
workdir = "~"
# Note: Cline runs in auto-approve ("yolo") mode by default when headless.
# extra_args = ["--auto-approve", "false"]

# Optional: talk to Claude through the API instead of a CLI (pay per use, needs ANTHROPIC_API_KEY)
# [agents.jarvis]
# type = "anthropic"
# label = "Claude (API)"
# wake_words = ["jarvis"]
# model = "claude-opus-5-5"
# tools = ["github_issues"]   # read-only tools it may call; [] turns them off
'''


def load_prefs() -> dict[str, Any]:
    import json

    p = paths.config_dir() / "prefs.json"
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_pref(section_path: list[str], value: Any) -> None:
    """Persist one setting, e.g. save_pref(["agents", "claude", "voice"], "bm_george")."""
    import json

    prefs = load_prefs()
    node = prefs
    for key in section_path[:-1]:
        node = node.setdefault(key, {})
    node[section_path[-1]] = value
    p = paths.config_dir() / "prefs.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(prefs, indent=2), encoding="utf-8")


def write_template(path: Path | None = None, force: bool = False) -> Path:
    path = path or paths.config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and not force:
        raise FileExistsError(str(path))
    path.write_text(TEMPLATE, encoding="utf-8")
    return path

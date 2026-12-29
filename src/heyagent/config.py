"""Configuration: built-in defaults deep-merged with the user's config.toml."""

from __future__ import annotations

import copy
import sys
import threading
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
        # Say a short filler ("One sec.") when the agent takes longer than this to answer, in seconds. A
        # reply that comes sooner is spoken without one. 0 disables.
        "thinking_filler_after": 6.0,
        "thinking_fillers": ["One sec.", "Let me check.", "Give me a moment."],
        "chimes": True,
        # Ask out loud before an agent runs commands or edits files ("voice") or leave it to the
        # agent's own permission settings ("off"). Voice approvals currently work with Claude Code.
        "approvals": "voice",
        "approval_timeout": 90,
        # Load the speech models when HeyAgent starts, instead of when you first speak.
        "preload": True,
        # Start the agent's program before you finish talking, and keep Claude Code open during a call.
        "keep_ready": True,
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
        # Whisper fills up everything to 30 seconds. 20 takes a third less work with the same result.
        "window_s": 20,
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
    "team": {
        # Agents may write to each other, over text, when you name another one: "Hey Claude, have Codex
        # review this". They only do it for your request, and both limits start over when you speak.
        "enabled": True,
        "max_messages": 6,  # messages to other agents for one request
        "max_minutes": 20,
    },
    "local_models": {
        # Models that Ollama and LM Studio serve on this computer, in the same list as the agent's own.
        "enabled": True,
        "ollama_url": "",  # default: http://127.0.0.1:11434, or OLLAMA_HOST if you set that
        "lmstudio_url": "",  # default: http://127.0.0.1:1234
    },
    "bubble": {
        # The floating agent bubble (`heyagent bubble`). These keys work from any app.
        "next_agent_key": "ctrl+alt+h",
        "prev_agent_key": "ctrl+alt+shift+h",
        "size": 60,  # its size in pixels
        "position": "top",  # "top" (center) or "top-right"; dragging it remembers where you left it
    },
    "web": {
        # The HeyAgent page in your browser (`heyagent web`). Only this computer can open it.
        "enabled": True,
        "port": 4392,  # H-E-Y-A on a phone's keypad
    },
    "tray": {
        # The HeyAgent icon next to the clock on Windows, there for as long as HeyAgent runs.
        "enabled": True,
    },
    # Let agents read the screen and use your apps, each with a cursor of its own, through Cua Driver
    # (free, open source: https://github.com/trycua/cua). Off by default. Looking is free, every click and
    # keystroke is asked out loud first, unless you picked "Approve all" for the agent.
    "computer_use": {
        "enabled": False,
        "command": "cua-driver",
        "args": ["mcp"],
        "env": {},
        # Some apps only take input from your real mouse. "ask" you every time, or "never" use it.
        "real_mouse": "ask",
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
        "kilo": {
            "type": "kilo",
            "label": "Kilo Code",
            "voice": "bm_george",
            "wake_words": ["kilo", "kilo code", "keelo", "kila"],
            "command": "kilo",
            "only_if_installed": True,  # shows up by itself; a section in config.toml always shows it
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
        "copilot": {
            "type": "copilot",
            "label": "Copilot",
            "voice": "am_puck",
            "wake_words": ["copilot", "co-pilot", "co pilot"],
            "command": "copilot",
            "only_if_installed": True,
            "workdir": "~",
            "extra_args": [],
            "timeout": 600,
        },
        "qwen": {
            "type": "qwen",
            "label": "Qwen Code",
            "voice": "af_nicole",
            "wake_words": ["qwen", "quen", "kwen", "qwen code", "quinn"],
            "command": "qwen",
            "only_if_installed": True,
            "workdir": "~",
            "extra_args": [],
            "timeout": 600,
        },
        "droid": {
            "type": "droid",
            "label": "Droid",
            "voice": "af_aoede",
            "wake_words": ["droid", "droyd"],
            "command": "droid",
            "only_if_installed": True,
            "workdir": "~",
            "extra_args": [],
            "timeout": 600,
        },
        "pi": {
            "type": "pi",
            "label": "Pi",
            "voice": "am_echo",
            "wake_words": ["pi", "pie"],
            "command": "pi",
            "only_if_installed": True,
            "workdir": "~",
            "extra_args": [],
            "timeout": 600,
        },
        "omp": {
            "type": "omp",
            "label": "Oh My Pi",
            "voice": "bm_fable",
            "wake_words": ["oh my pi", "oh my pie"],
            "command": "omp",
            "only_if_installed": True,
            "workdir": "~",
            "extra_args": [],
            "timeout": 600,
        },
        "hermes": {
            "type": "hermes",
            "label": "Hermes Agent",
            "voice": "bm_lewis",
            "wake_words": ["hermes", "hermies"],
            "command": "hermes",
            "only_if_installed": True,
            "workdir": "~",
            "extra_args": [],
            "timeout": 600,
        },
        "openclaw": {
            "type": "openclaw",
            "label": "OpenClaw",
            "voice": "bf_isabella",
            "wake_words": ["open claw", "openclaw"],
            "command": "openclaw",
            "only_if_installed": True,
            "workdir": "~",
            "extra_args": [],
            "timeout": 600,
        },
        "dsh": {
            "type": "dsh",
            "label": "DeepSeek",
            "voice": "af_sarah",
            "wake_words": ["deepseek", "deep seek"],
            "command": "dsh",
            "only_if_installed": True,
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


class ConfigError(RuntimeError):
    """config.toml can't be used; the message says what to change."""


def _parse(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_bytes().decode("utf-8-sig", errors="replace")
        user = tomllib.loads(raw)
    except OSError as e:
        raise ConfigError(f"Can't read {path}: {e}") from e
    except tomllib.TOMLDecodeError as e:
        hint = ""
        if "\\" in raw:
            hint = " Write Windows paths with forward slashes, like \"C:/Users/you/project\"."
        raise ConfigError(f"There is a mistake in {path}: {e}.{hint}") from e
    for section, default in DEFAULTS.items():
        if section in user and isinstance(default, dict) and not isinstance(user[section], dict):
            raise ConfigError(f"There is a mistake in {path}: '{section}' must be a section, written as [{section}].")
    for name, agent in user.get("agents", {}).items():
        if not isinstance(agent, dict):
            raise ConfigError(f"There is a mistake in {path}: agents need a section, written as [agents.{name}].")
    _drop_untouched_old_defaults(user, raw)
    return user


def load(path: Path | None = None) -> dict[str, Any]:
    path = path or paths.config_path()
    user = _parse(path) if path.exists() else {}
    cfg = deep_merge(DEFAULTS, user)
    for name in user.get("agents", {}):
        if "only_if_installed" not in user["agents"][name]:
            cfg["agents"][name]["only_if_installed"] = False
    # Choices made in the TUI (like an agent's voice) live in prefs.json and win over the file. A voice
    # saved for an agent that has since been removed from the file must not bring half of it back.
    prefs = load_prefs()
    if isinstance(prefs.get("agents"), dict):
        prefs["agents"] = {k: v for k, v in prefs["agents"].items() if k in cfg["agents"] and isinstance(v, dict)}
    cfg = deep_merge(cfg, prefs)
    # Agents explicitly disabled in the user's file are dropped.
    cfg["agents"] = {k: v for k, v in cfg["agents"].items() if v.get("enabled", True)}
    # A single phrase may be written without the brackets.
    for section, key in (("general", "end_phrases"), ("general", "thinking_fillers"), ("wake", "greetings")):
        if isinstance(cfg[section].get(key), str):
            cfg[section][key] = [cfg[section][key]]
    return cfg


TEMPLATE = '''# HeyAgent configuration. Everything here is optional; delete what you don't change.
# Full reference: https://github.com/itsHarshDabas/HeyAgent#configuration

[general]
default_agent = "claude"
conversation_timeout = 12.0   # seconds HeyAgent keeps listening after a reply
barge_in = true               # talk over the agent to interrupt it (best with headphones)
approvals = "voice"           # Claude Code asks "run npm test, yes or no?" and you answer yes / no / always
                              # change what one agent may do in HeyAgent (F4) or with `permission` below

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

[team]
# "Hey Claude, have Codex review this": agents write to each other over text, never by voice
enabled = true
max_messages = 6   # messages to other agents for one request, then they have to stop

[computer_use]
# Let agents read your screen and use your apps, each with a cursor of its own (needs Cua Driver:
# irm https://cua.ai/driver/install.ps1 | iex). Every click and keystroke is asked out loud first.
enabled = false
real_mouse = "ask"   # some apps only take your real mouse: "ask" every time, or "never" use it

[web]
port = 4392   # the page in your browser, http://127.0.0.1:4392 (open it with `heyagent web`)

[local_models]
# Models from Ollama and LM Studio show up in the list of models when they run
enabled = true
# ollama_url = "http://127.0.0.1:11434"
# lmstudio_url = "http://127.0.0.1:1234"

[agents.claude]
voice = "af_heart"
type = "claude-code"
wake_words = ["claude", "cloud", "clod"]
workdir = "~"            # folder the agent works in
# model = "opus"         # or pick one in HeyAgent (F3). Every agent takes this setting
# permission = "ask"     # or "read-only" or "approve-all"; F4 in HeyAgent changes it. Every agent takes it too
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

# Kilo Code, Copilot, Qwen Code, Droid, Pi, Oh My Pi, Hermes Agent, OpenClaw and DeepSeek Harness show up by
# themselves once they are installed
# [agents.kilo]
# workdir = "~"

[agents.cline]
voice = "af_bella"
type = "cline"
wake_words = ["cline", "klein", "kline"]
workdir = "~"
# Asks out loud before it runs something. With [general] approvals = "off" it just goes ahead.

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


_saving = threading.Lock()  # two choices at the same moment must not undo each other


def save_pref(section_path: list[str], value: Any) -> None:
    """Persist one setting, e.g. save_pref(["agents", "claude", "voice"], "bm_george")."""
    import json

    with _saving:
        prefs = load_prefs()
        node = prefs
        for key in section_path[:-1]:
            node = node.setdefault(key, {})
        node[section_path[-1]] = value
        p = paths.config_dir() / "prefs.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(prefs, indent=2), encoding="utf-8")
        tmp.replace(p)


def write_template(path: Path | None = None, force: bool = False) -> Path:
    path = path or paths.config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and not force:
        raise FileExistsError(str(path))
    path.write_text(TEMPLATE, encoding="utf-8")
    return path

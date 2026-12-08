"""Where HeyAgent keeps its config and state, per OS."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def config_dir() -> Path:
    override = os.environ.get("HEYAGENT_HOME")
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / "HeyAgent"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "HeyAgent"
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "heyagent"


def data_dir() -> Path:
    # Same folder keeps things easy to find for users; split later if needed.
    d = config_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d


def config_path() -> Path:
    return config_dir() / "config.toml"


def sessions_path() -> Path:
    return data_dir() / "sessions.json"


def control_path() -> Path:
    return data_dir() / "control.json"


def log_path() -> Path:
    return data_dir() / "heyagent.log"

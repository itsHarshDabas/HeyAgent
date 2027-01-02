"""What the WhatsApp plugin keeps on this computer, all in one folder next to HeyAgent's config."""

from __future__ import annotations

import copy
import json
import os
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any

from heyagent import paths
from heyagent.models import clean_id
from heyagent.whatsapp.rules import MODES, class_group

DEFAULTS: dict[str, Any] = {
    "on": False,  # connected to WhatsApp at all. The kill switch turns this off
    "dry_run": True,  # write drafts, send nothing
    "dms": False,  # answer direct messages
    "decline": False,  # unknown numbers that look like spam or a scam get a short no
    "name": "",  # yours, as the assistant says it
    "wait_minutes": 10,
    "stale_hours": 2,  # messages that waited longer than this, as after the PC slept, only ping you
    "ping_self": True,  # summaries in your own "Message yourself" chat too
    "writer": "claude-code",  # who writes: claude-code, anthropic or local
    "model": "haiku",
    "groups": {},  # the allowlist: id -> name
    "chats": {},  # id -> {"name", "mode"} where you picked another mode than away
}
SWITCHES = ("dry_run", "dms", "decline", "ping_self")
WRITERS = ("claude-code", "anthropic", "local")
LOG_SHOWN = 60


def folder() -> Path:
    d = paths.data_dir() / "whatsapp"
    if not d.exists():
        d.mkdir(parents=True)
        if os.name != "nt":
            d.chmod(0o700)
    ignore = d / ".gitignore"
    if not ignore.exists():  # also when somebody keeps HeyAgent's folder in a repository
        ignore.write_text("*\n", encoding="utf-8")
    return d


def session_path() -> Path:
    return folder() / "whatsapp-session.db"


def forget_session() -> None:
    for f in folder().glob("whatsapp-session.db*"):
        f.unlink(missing_ok=True)


def read(name: str) -> dict[str, Any]:
    try:
        data = json.loads((folder() / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write(name: str, data: Any) -> None:
    f = folder() / name
    tmp = f.with_name(f.name + ".tmp")
    tmp.touch(mode=0o600)
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, f)


class Settings:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        saved = read("settings.json")
        self.data = copy.deepcopy(DEFAULTS)
        for key, value in saved.items():
            if key in DEFAULTS and type(value) is type(DEFAULTS[key]):
                self.data[key] = value

    def __getitem__(self, key: str) -> Any:
        return self.data[key]

    def _save(self, **changes: Any) -> None:
        with self._lock:
            data = {**self.data, **changes}
            write("settings.json", data)
            self.data = data

    def turn(self, on: bool) -> None:
        self.data = {**self.data, "on": on}  # the kill switch works even when the disk is full
        self._save(on=on)

    def set(self, key: str, value: Any) -> None:
        """One setting from the page. ValueError says what is wrong with it."""
        if key in SWITCHES:
            if not isinstance(value, bool):
                raise ValueError("That is on or off")
        elif key == "name":
            value = " ".join(str(value).split())
            if len(value) > 40 or not all(unicodedata.category(c)[0] in "LM" or c in " .'-" for c in value):
                raise ValueError("Use letters only for your name, at most 40")
        elif key in ("wait_minutes", "stale_hours"):
            low, high = (1, 720) if key == "wait_minutes" else (1, 48)
            if isinstance(value, bool) or not str(value).isdecimal() or not low <= int(value) <= high:
                raise ValueError(f"Pick a whole number from {low} to {high}")
            value = int(value)
        else:
            raise ValueError("There is no such setting")
        self._save(**{key: value})

    def use_model(self, writer: str, model: str) -> None:
        if writer not in WRITERS:
            raise ValueError("Only Claude Code, the Claude API and local models can be run without tools")
        self._save(writer=writer, model=clean_id(model))

    def allow_group(self, chat: str, name: str, on: bool) -> None:
        groups = dict(self.data["groups"])
        if not on:
            groups.pop(chat, None)
        elif not chat.endswith("@g.us"):
            raise ValueError("That is not a group")
        elif class_group(name):
            raise ValueError("Class and academic groups stay off")
        else:
            groups[chat] = name[:100]
        self._save(groups=groups)

    def set_chat(self, chat: str, name: str, mode: str) -> None:
        if mode not in MODES:
            raise ValueError("There is no such mode")
        if chat.endswith("@g.us") and mode == "decline":
            raise ValueError("Decline is only for direct messages")
        chats = dict(self.data["chats"])
        chats.pop(chat, None)
        if mode != "away":
            chats[chat] = {"name": name[:100], "mode": mode}
        self._save(chats=chats)


class Log:
    """Everything that was sent, drafted or held back. One JSON object per line."""

    def __init__(self) -> None:
        self._lock = threading.Lock()

    def add(self, what: str, **about: Any) -> None:
        line = json.dumps({"ts": round(time.time(), 1), "what": what, **about}, ensure_ascii=False)
        with self._lock:
            f = folder() / "log.jsonl"
            f.touch(mode=0o600)
            with open(f, "a", encoding="utf-8") as out:
                out.write(line + "\n")

    def last(self, count: int = LOG_SHOWN) -> list[dict[str, Any]]:
        try:
            with open(folder() / "log.jsonl", encoding="utf-8") as f:
                lines = f.readlines()[-count:]
        except OSError:
            return []
        out = []
        for line in reversed(lines):
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out

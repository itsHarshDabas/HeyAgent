"""Notices: short messages that should reach you wherever you are.

Each one goes to the open windows and the icon next to the clock as a `notice` event, and into notices.json. That
file is where HeyRemote looks, so a phone that was out of reach still gets what it missed.
"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Any

from heyagent import paths
from heyagent.events import EventBus

KEPT = 50
_lock = threading.Lock()


def read() -> list[dict[str, Any]]:
    try:
        data = json.loads((paths.data_dir() / "notices.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [n for n in data if isinstance(n, dict)] if isinstance(data, list) else []


def add(bus: EventBus, kind: str, title: str, text: str) -> None:
    with _lock:
        past = read()
        # Goes up, also after the file was deleted: a phone asks for what came after the last one it has.
        number = max(int(time.time() * 1000), int(past[-1].get("id", 0)) + 1 if past else 0)
        notice = {"id": number, "kind": kind, "title": title[:120], "text": text[:500]}
        f = paths.data_dir() / "notices.json"
        tmp = f.with_name("notices.json.tmp")
        try:
            tmp.touch(mode=0o600)
            tmp.write_text(json.dumps([*past, notice][-KEPT:], ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, f)
        except OSError:
            pass  # the event still goes out
    bus.emit("notice", **notice)

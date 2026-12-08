"""Remembers each agent's session id so voice and terminal share one conversation."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

from heyagent import paths


class SessionStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or paths.sessions_path()
        self._lock = threading.Lock()
        self._data: dict[str, dict[str, Any]] = {}
        if self.path.exists():
            try:
                self._data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                self._data = {}

    def get(self, agent: str) -> str | None:
        return self._data.get(agent, {}).get("session_id")

    def info(self, agent: str) -> dict[str, Any]:
        return dict(self._data.get(agent, {}))

    def all(self) -> dict[str, dict[str, Any]]:
        return {k: dict(v) for k, v in self._data.items()}

    def set(self, agent: str, session_id: str | None, **extra: Any) -> None:
        with self._lock:
            entry = self._data.setdefault(agent, {})
            if session_id != entry.get("session_id"):
                entry["turns"] = 0
            entry["session_id"] = session_id
            entry["updated"] = time.time()
            entry.update(extra)
            self._save()

    def bump(self, agent: str) -> None:
        with self._lock:
            entry = self._data.setdefault(agent, {})
            entry["turns"] = int(entry.get("turns", 0)) + 1
            entry["updated"] = time.time()
            self._save()

    def reset(self, agent: str) -> None:
        with self._lock:
            self._data.pop(agent, None)
            self._save()

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, indent=2), encoding="utf-8")
        tmp.replace(self.path)

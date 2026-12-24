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
        self._stamp: tuple[int, int] | None = None  # the file as we last saw it
        with self._lock:
            self._refresh()

    def _file_stamp(self) -> tuple[int, int] | None:
        try:
            st = self.path.stat()
        except OSError:
            return None
        return st.st_mtime_ns, st.st_size

    def _refresh(self) -> None:
        """Pick up changes made by another process.

        `heyagent sessions reset claude` runs next to the daemon. The daemon used to keep its own copy
        from startup, so the reset did nothing and was then written over by the next turn.
        """
        stamp = self._file_stamp()
        if stamp == self._stamp:
            return
        self._stamp = stamp
        try:
            data = json.loads(self.path.read_text(encoding="utf-8")) if stamp else {}
        except (OSError, ValueError):
            data = {}
        self._data = {k: v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}

    def get(self, agent: str) -> str | None:
        return self.info(agent).get("session_id")

    def info(self, agent: str) -> dict[str, Any]:
        with self._lock:
            self._refresh()
            return dict(self._data.get(agent, {}))

    def all(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            self._refresh()
            return {k: dict(v) for k, v in self._data.items()}

    def set(self, agent: str, session_id: str | None, **extra: Any) -> None:
        with self._lock:
            self._refresh()
            entry = self._data.setdefault(agent, {})
            if session_id != entry.get("session_id"):
                entry["turns"] = 0
            entry["session_id"] = session_id
            entry["updated"] = time.time()
            entry.update(extra)
            self._save()

    def bump(self, agent: str) -> None:
        with self._lock:
            self._refresh()
            entry = self._data.setdefault(agent, {})
            entry["turns"] = int(entry.get("turns", 0)) + 1
            entry["updated"] = time.time()
            self._save()

    def reset(self, agent: str) -> None:
        """Forget the session, and for a plain agent name also those it has on local models."""
        with self._lock:
            self._refresh()
            self._data = {k: v for k, v in self._data.items() if k != agent and not k.startswith(f"{agent}@")}
            self._save()

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, indent=2), encoding="utf-8")
        tmp.replace(self.path)
        self._stamp = self._file_stamp()

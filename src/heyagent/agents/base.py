"""Agent adapters: turn a spoken message into a reply, keeping a persistent session."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Callable, Iterable

from heyagent.prompts import VOICE_CALL_PROMPT
from heyagent.sessions import SessionStore

ChunkCallback = Callable[[str], None]
ActivityCallback = Callable[[str], None]


class AgentError(RuntimeError):
    pass


class Agent(ABC):
    type_name = "base"

    def __init__(self, name: str, cfg: dict[str, Any], sessions: SessionStore) -> None:
        self.name = name
        self.cfg = cfg
        self.sessions = sessions
        self.label = cfg.get("label") or name.title()
        self.wake_words: list[str] = [w.lower() for w in cfg.get("wake_words", [name])]
        self.prompt = cfg.get("prompt") or VOICE_CALL_PROMPT

    @property
    def session_id(self) -> str | None:
        return self.sessions.get(self.name)

    def new_session(self) -> None:
        self.sessions.reset(self.name)

    @abstractmethod
    def ask(self, text: str, on_chunk: ChunkCallback | None = None,
            on_activity: ActivityCallback | None = None) -> str:
        """Send one user turn and return the full reply.

        on_chunk gets reply text as it arrives; on_activity gets short tool-call descriptions.
        """

    def cancel(self) -> None:
        """Stop an in-flight turn if possible."""

    def check(self) -> tuple[bool, str]:
        return True, "ok"


class CliAgent(Agent):
    """Runs a coding-agent CLI in headless mode, one process per turn, resuming its session."""

    default_command = ""
    chunk_joiner = " "  # "" for CLIs that stream token deltas

    def __init__(self, name: str, cfg: dict[str, Any], sessions: SessionStore) -> None:
        super().__init__(name, cfg, sessions)
        self.command = cfg.get("command") or self.default_command
        self.workdir = str(Path(os.path.expanduser(cfg.get("workdir") or "~")))
        self.extra_args: list[str] = list(cfg.get("extra_args", []))
        self.timeout = float(cfg.get("timeout", 600))
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()

    # Subclasses fill these in -------------------------------------------------
    @abstractmethod
    def build_args(self, session_id: str | None) -> list[str]:
        """Arguments after the executable. The prompt is always sent on stdin."""

    def build_input(self, text: str, session_id: str | None) -> str:
        return text

    @abstractmethod
    def parse_line(self, obj: dict[str, Any], state: dict[str, Any]) -> str | None:
        """Handle one JSON event. Return text to speak (if any). Store session ids in state."""

    # Shared machinery -----------------------------------------------------------
    def resolve_executable(self) -> str | None:
        return shutil.which(self.command)

    def check(self) -> tuple[bool, str]:
        exe = self.resolve_executable()
        if not exe:
            return False, f"'{self.command}' not found on PATH"
        return True, exe

    def extra_env(self) -> dict[str, str]:
        return {}

    def ask(self, text: str, on_chunk: ChunkCallback | None = None,
            on_activity: ActivityCallback | None = None) -> str:
        exe = self.resolve_executable()
        if not exe:
            raise AgentError(f"{self.label}: '{self.command}' is not installed or not on PATH")
        session_id = self.session_id
        args = [exe, *self.build_args(session_id), *self.extra_args]
        stdin_text = self.build_input(text, session_id)
        creationflags = 0
        if sys.platform == "win32":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        env = {**os.environ, "HEYAGENT_AGENT": self.name, **self.extra_env()}
        proc = subprocess.Popen(
            args,
            env=env,
            cwd=self.workdir if os.path.isdir(self.workdir) else None,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=creationflags,
        )
        with self._lock:
            self._proc = proc
        timer = threading.Timer(self.timeout, proc.kill)
        timer.daemon = True
        timer.start()
        stderr_buf: list[str] = []
        err_thread = threading.Thread(target=lambda: stderr_buf.append(proc.stderr.read()), daemon=True)
        err_thread.start()
        state: dict[str, Any] = {"spoken": [], "final": None, "session_id": None, "error": None,
                                 "activity": on_activity or (lambda _s: None)}
        try:
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(stdin_text)
            proc.stdin.close()
            for chunk in self._iter_events(proc.stdout):
                said = self.parse_line(chunk, state)
                if said:
                    state["spoken"].append(said)
                    if on_chunk:
                        on_chunk(said)
            proc.wait()
        finally:
            timer.cancel()
            with self._lock:
                self._proc = None
        err_thread.join(timeout=1)
        if state["session_id"]:
            self.sessions.set(self.name, state["session_id"])
        reply = (state["final"] or self.chunk_joiner.join(state["spoken"])).strip()
        if not state["spoken"] and reply and on_chunk:
            on_chunk(reply)
        if state["error"]:
            # Anything already streamed has been spoken; surface the failure too.
            raise AgentError(f"{self.label}: {str(state['error'])[-500:]}")
        if proc.returncode not in (0, None) and not reply:
            err = "".join(stderr_buf).strip()
            raise AgentError(f"{self.label} exited with code {proc.returncode}: {err[-500:]}")
        self.sessions.bump(self.name)
        return reply

    @staticmethod
    def _iter_events(stream: Iterable[str]) -> Iterable[dict[str, Any]]:
        for line in stream:
            line = line.strip()
            if not line or not line.startswith("{"):
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                yield obj

    def cancel(self) -> None:
        with self._lock:
            proc = self._proc
        if proc and proc.poll() is None:
            proc.kill()

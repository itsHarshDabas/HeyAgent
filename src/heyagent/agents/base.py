"""Agent adapters: turn a spoken message into a reply, keeping a persistent session."""

from __future__ import annotations

import os
import re
import shutil
import threading
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Callable

from heyagent.agents.process import CliProcess
from heyagent.prompts import VOICE_CALL_PROMPT
from heyagent.sessions import SessionStore

ChunkCallback = Callable[[str], None]
ActivityCallback = Callable[[str], None]

KEEP_OPEN_S = 300  # how long a process that can take more turns stays open after a call


class _MessageEnd(str):
    """See MESSAGE_END."""


# Sent to on_chunk when a message is complete (an agent often writes one before it uses a tool, and more
# after). What is there can be spoken now. For code that doesn't care it is just a space.
MESSAGE_END = _MessageEnd(" ")


class AgentError(RuntimeError):
    pass


class TurnCancelled(AgentError):
    """The user stopped this turn. Not a failure: nothing to apologize for."""


# How the CLIs say that the session they were asked to resume is gone (deleted, cleaned up after 30
# days, or made in another folder): "No conversation found with session ID", "no rollout found for
# thread id", "Invalid session identifier", "Session not found".
_SESSION_GONE = re.compile(
    r"\bno (?:\w+ )?(?:conversation|session|rollout|thread|task)s? (?:was |were )?found"
    r"|\b(?:conversation|session|rollout|thread|task)\b[^\n]{0,80}\b(?:not found|(?:does not|doesn't|no longer) exists?)"
    r"|\b(?:invalid|unknown) (?:conversation|session|thread|task)\b",
    re.IGNORECASE,
)


def session_gone(message: str) -> bool:
    return bool(_SESSION_GONE.search(message))


def as_list(value: Any) -> list[str]:
    """`wake_words = "jarvis"` means one wake word, not six letters."""
    if isinstance(value, str):
        return [value]
    return [str(v) for v in value or []]


class Agent(ABC):
    type_name = "base"

    def __init__(self, name: str, cfg: dict[str, Any], sessions: SessionStore) -> None:
        self.name = name
        self.cfg = cfg
        self.sessions = sessions
        self.label = cfg.get("label") or name.title()
        self.wake_words: list[str] = [w.lower() for w in as_list(cfg.get("wake_words", [name]))]
        self.prompt = cfg.get("prompt") or VOICE_CALL_PROMPT
        self._sessions_started = 0

    @property
    def session_id(self) -> str | None:
        return self.sessions.get(self.name)

    def new_session(self) -> None:
        self._sessions_started += 1
        self.sessions.reset(self.name)

    @abstractmethod
    def ask(self, text: str, on_chunk: ChunkCallback | None = None,
            on_activity: ActivityCallback | None = None) -> str:
        """Send one user turn and return the full reply.

        on_chunk gets reply text as it arrives; on_activity gets short tool-call descriptions.
        """

    def cancel(self) -> None:
        """Stop an in-flight turn if possible."""

    def prepare(self) -> None:
        """The user is about to say something: do what can be done before the words are there."""

    def close_idle(self, in_call: bool) -> None:
        """Called now and then: let go of what `prepare` or the last turn left open."""

    def shutdown(self) -> None:
        self.cancel()

    def check(self) -> tuple[bool, str]:
        return True, "ok"


class CliAgent(Agent):
    """Runs a coding-agent CLI in headless mode, resuming its session.

    Starting a CLI takes from a few tenths of a second to several seconds (it loads itself, its plugins
    and its MCP servers), so that is done before it is needed where the CLI allows it.
    """

    default_command = ""
    chunk_joiner = " "  # "" for CLIs that stream token deltas
    keep_open = False  # it takes one message after another on stdin, so one process serves many turns
    waits_for_prompt = False  # it can be started early, because it waits for the prompt on stdin

    def __init__(self, name: str, cfg: dict[str, Any], sessions: SessionStore) -> None:
        super().__init__(name, cfg, sessions)
        self.command = cfg.get("command") or self.default_command
        self.workdir = str(Path(os.path.expanduser(cfg.get("workdir") or "~")))
        self.extra_args = as_list(cfg.get("extra_args", []))
        self.timeout = float(cfg.get("timeout", 600))
        self.keep_ready = bool(cfg.get("keep_ready", True))
        self._proc: CliProcess | None = None  # the one that works on a turn now
        self._ready: CliProcess | None = None  # one that waits for the next turn
        self._in_turn = False
        self._cancelled = threading.Event()
        self._lock = threading.Lock()
        self._start_lock = threading.Lock()  # a turn waits for a start in progress and then uses it

    # Subclasses fill these in -------------------------------------------------
    @abstractmethod
    def build_args(self, session_id: str | None) -> list[str]:
        """Arguments after the executable. The prompt is always sent on stdin."""

    def build_input(self, text: str, session_id: str | None) -> str:
        return text

    @abstractmethod
    def parse_line(self, obj: dict[str, Any], state: dict[str, Any]) -> str | list[str] | None:
        """Handle one JSON event. Return text to speak (if any). Store session ids in state."""

    def turn_over(self, obj: dict[str, Any]) -> bool:
        """With `keep_open`: whether this event is the last one of the turn."""
        return False

    def session_moved_on(self, ready: CliProcess) -> bool:
        """Whether the session was used somewhere else since `ready` last had a turn."""
        return False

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
        self._cancelled.clear()
        with self._start_lock:
            self._in_turn = True
        try:
            return self._ask(text, on_chunk, on_activity)
        finally:
            self._in_turn = False

    def _ask(self, text: str, on_chunk: ChunkCallback | None, on_activity: ActivityCallback | None) -> str:
        started = self._sessions_started
        session_id = self.session_id
        state = self._run(text, session_id, on_chunk, on_activity)
        if session_id and state["error"] and not state["spoken"] and session_gone(state["error"]):
            # Without this every later turn failed the same way, until the user found out about
            # `heyagent sessions reset`.
            self.sessions.reset(self.name)
            if on_activity:
                on_activity("Starting a new session, because the last one is gone")
            state = self._run(text, None, on_chunk, on_activity)
        # A new session asked for while this turn ran must not be undone by saving the old one.
        keep = started == self._sessions_started and not (state["error"] and session_gone(state["error"]))
        if state["session_id"] and keep:
            self.sessions.set(self.name, state["session_id"])
        if self._cancelled.is_set():
            raise TurnCancelled(f"{self.label}: stopped")
        # The end of a message only counts as a space where the pieces are joined without one.
        pieces = [p for p in state["spoken"] if p is not MESSAGE_END or not self.chunk_joiner]
        reply = (state["final"] or self.chunk_joiner.join(pieces)).strip()
        if state["error"]:
            # Anything already streamed has been spoken; surface the failure too.
            raise AgentError(f"{self.label}: {state['error'][-500:]}")
        if not state["spoken"] and reply and on_chunk:
            on_chunk(reply)
        self.sessions.bump(self.name)
        return reply

    def _run(self, text: str, session_id: str | None, on_chunk: ChunkCallback | None,
             on_activity: ActivityCallback | None) -> dict[str, Any]:
        """One run of the CLI. `error` in the result is a message, or None when it went well."""
        proc = self._take(session_id)
        with self._lock:
            self._proc = proc
        if self._cancelled.is_set():  # stopped before the process existed
            proc.kill()
        timed_out = threading.Event()

        def out_of_time() -> None:
            timed_out.set()
            proc.kill()

        timer = threading.Timer(self.timeout, out_of_time)
        timer.daemon = True
        timer.start()
        state: dict[str, Any] = {"spoken": [], "final": None, "session_id": None, "error": None,
                                 "activity": on_activity or (lambda _s: None)}
        stays = self.keep_open and self.keep_ready
        over = False
        try:
            proc.send(self.build_input(text, session_id), last=not stays)
            for event in proc.events():
                said = self.parse_line(event, state)
                for piece in [said] if isinstance(said, str) else said or []:
                    state["spoken"].append(piece)
                    if on_chunk:
                        on_chunk(piece)
                if stays and self.turn_over(event):
                    over = True
                    break
            if not over:
                proc.popen.wait()
        finally:
            timer.cancel()
            with self._lock:
                self._proc = None
            if over and not (state["error"] or self._cancelled.is_set() or timed_out.is_set()):
                proc.rest(state["session_id"] or session_id)
                with self._start_lock:
                    self._ready = proc
            else:
                proc.kill()  # nothing to do when it has ended by itself
        if timed_out.is_set():
            state["error"] = f"took longer than {self.timeout:g} seconds, so it was stopped"
        elif state["error"] is None and proc.popen.returncode and not (state["final"] or state["spoken"]):
            err = proc.errors
            state["error"] = f"exited with code {proc.popen.returncode}" + (f": {err[-450:]}" if err else "")
        if state["error"] is not None:
            state["error"] = str(state["error"])
        return state

    # ------------------------------------------------------------- being ready
    def _identity(self) -> tuple[Any, ...]:
        """Everything a process is started with, except the session."""
        return (self.command, self.build_args(None), list(self.extra_args), self.extra_env(), self.workdir)

    def _start(self, session_id: str | None) -> CliProcess:
        exe = self.resolve_executable()
        if not exe:
            raise AgentError(f"{self.label}: '{self.command}' is not installed or not on PATH")
        args = [exe, *self.build_args(session_id), *self.extra_args]
        env = {**os.environ, "HEYAGENT_AGENT": self.name, **self.extra_env()}
        try:
            return CliProcess(args, env, self.workdir if os.path.isdir(self.workdir) else None,
                              self._identity(), session_id)
        except OSError as e:
            raise AgentError(f"{self.label}: could not start '{self.command}': {e}") from e

    def _fits(self, ready: CliProcess | None, session_id: str | None) -> bool:
        return (ready is not None and ready.session_id == session_id and ready.identity == self._identity()
                and ready.usable() and not self.session_moved_on(ready))

    def _take(self, session_id: str | None) -> CliProcess:
        """The process for a turn: the one that waits, if it is the right one, else a new one."""
        with self._start_lock:
            ready, self._ready = self._ready, None
            if self._fits(ready, session_id):
                return ready
            if ready is not None:
                ready.close()
            return self._start(session_id)

    def prepare(self) -> None:
        if not self.keep_ready or not (self.keep_open or self.waits_for_prompt):
            return
        with self._start_lock:
            if self._in_turn:
                return
            session_id = self.session_id
            if self._fits(self._ready, session_id):
                self._ready.idle_since = time.monotonic()
                return
            ready, self._ready = self._ready, None
            if ready is not None:
                ready.close()
            try:
                self._ready = self._start(session_id)
            except AgentError:
                pass  # the turn itself reports it

    def close_idle(self, in_call: bool) -> None:
        if in_call:
            return
        with self._start_lock:
            ready = self._ready
            if ready is None or (self.keep_open and time.monotonic() - ready.idle_since < KEEP_OPEN_S):
                return
            self._ready = None
        ready.close()

    def cancel(self) -> None:
        self._cancelled.set()
        with self._lock:
            proc = self._proc
        if proc:
            proc.kill()

    def shutdown(self) -> None:
        self.cancel()
        with self._start_lock:
            ready, self._ready = self._ready, None
        if ready is not None:
            ready.kill()

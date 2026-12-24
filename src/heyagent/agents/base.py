"""Agent adapters: turn a spoken message into a reply, keeping a persistent session."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Callable, Iterable

from heyagent.models import LOCAL_LABELS, Model, clean_id, local_models, split_local
from heyagent.proc import NO_WINDOW, kill_tree
from heyagent.prompts import VOICE_CALL_PROMPT
from heyagent.sessions import SessionStore

ChunkCallback = Callable[[str], None]
ActivityCallback = Callable[[str], None]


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


def without_flags(args: list[str], *flags: str) -> list[str]:
    """`args` without these options and their values."""
    out: list[str] = []
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg in flags:
            skip = True
        elif not any(arg.startswith(f"{f}=") for f in flags):
            out.append(arg)
    return out


class Agent(ABC):
    type_name = "base"
    local_servers: tuple[str, ...] = ()  # which of Ollama and LM Studio it can run on
    # Its sessions can't move between its own models and local ones, so each side has its own.
    local_sessions_apart = False
    # Set by the engine: asks you out loud whether the agent may do something. (tool, summary, detail)
    ask_user: Callable[[str, str, str], bool] | None = None

    def __init__(self, name: str, cfg: dict[str, Any], sessions: SessionStore) -> None:
        self.name = name
        self.cfg = cfg
        self.sessions = sessions
        self.label = cfg.get("label") or name.title()
        self.wake_words: list[str] = [w.lower() for w in as_list(cfg.get("wake_words", [name]))]
        self.prompt = cfg.get("prompt") or VOICE_CALL_PROMPT
        self._sessions_started = 0
        self.picked = str(cfg.get("picked_model") or "")  # chosen in HeyAgent; wins over the config file

    # Models ---------------------------------------------------------------------
    @property
    def model(self) -> str:
        """The model to ask for, or "" to leave it to the agent."""
        return self.picked or str(self.cfg.get("model") or "")

    @property
    def local(self) -> tuple[str, str]:
        """(server, model name) when it runs on a model of this computer, else ("", "")."""
        server, name = split_local(self.model)
        return (server, name) if server else ("", "")

    def pick_model(self, model: str) -> str:
        """Use this model from the next turn on; "" goes back to the default. Returns a note for the
        user, if there is more to know."""
        model = clean_id(model)
        server = split_local(model)[0]
        if server and server not in self.local_servers:
            raise ValueError(f"{self.label} can't run on models from {LOCAL_LABELS[server]}")
        if model == self.picked:
            return ""
        before = self.session_key
        note = self.model_changes(model)
        self.picked = model
        if self.session_key != before:
            note = f"{self.label} keeps a separate conversation there."
        return note

    def model_changes(self, model: str) -> str:
        """Called before another model is used. May return a note for the user."""
        return ""

    def own_models(self) -> list[Model]:
        """The models the agent offers itself. Can take a few seconds."""
        return []

    def local_models(self) -> list[Model]:
        """The models on this computer that it can run on."""
        found = local_models(self.cfg.get("local_models")) if self.local_servers else []
        return [m for m in found if split_local(m.id)[0] in self.local_servers]

    # Sessions -------------------------------------------------------------------
    @property
    def session_key(self) -> str:
        server = self.local[0] if self.local_sessions_apart else ""
        return f"{self.name}@{server}" if server else self.name

    @property
    def session_id(self) -> str | None:
        return self.sessions.get(self.session_key)

    def new_session(self) -> None:
        self._sessions_started += 1
        self.sessions.reset(self.session_key)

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
        self._extra_args = as_list(cfg.get("extra_args", []))
        self.timeout = float(cfg.get("timeout", 600))
        self._proc: subprocess.Popen[str] | None = None
        self._cancelled = threading.Event()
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

    model_flags: tuple[str, ...] = ("--model", "-m")

    @property
    def extra_args(self) -> list[str]:
        """Your own arguments. A model picked in HeyAgent replaces the one in them."""
        return without_flags(self._extra_args, *self.model_flags) if self.picked else self._extra_args

    def query(self, *args: str, timeout: float = 25) -> str:
        """What the CLI prints for a quick question like "which models are there", or "" if it fails."""
        exe = self.resolve_executable()
        if not exe:
            return ""
        try:
            done = subprocess.run(
                [exe, *args], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout,
                cwd=self.workdir if os.path.isdir(self.workdir) else None, encoding="utf-8", errors="replace",
                creationflags=NO_WINDOW,
            )
        except (OSError, subprocess.SubprocessError):
            return ""
        return done.stdout if done.returncode == 0 else ""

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
        started = self._sessions_started
        key = self.session_key  # the model can be changed while this turn runs
        session_id = self.sessions.get(key)
        state = self._run(text, session_id, on_chunk, on_activity)
        if session_id and state["error"] and not state["spoken"] and session_gone(state["error"]):
            # Without this every later turn failed the same way, until the user found out about
            # `heyagent sessions reset`.
            self.sessions.reset(key)
            if on_activity:
                on_activity("Starting a new session, because the last one is gone")
            state = self._run(text, None, on_chunk, on_activity)
        # A new session asked for while this turn ran must not be undone by saving the old one.
        keep = started == self._sessions_started and not (state["error"] and session_gone(state["error"]))
        if state["session_id"] and keep:
            self.sessions.set(key, state["session_id"])
        if self._cancelled.is_set():
            raise TurnCancelled(f"{self.label}: stopped")
        reply = (state["final"] or self.chunk_joiner.join(state["spoken"])).strip()
        if state["error"]:
            # Anything already streamed has been spoken; surface the failure too.
            raise AgentError(f"{self.label}: {state['error'][-500:]}")
        if not state["spoken"] and reply and on_chunk:
            on_chunk(reply)
        self.sessions.bump(key)
        return reply

    def _run(self, text: str, session_id: str | None, on_chunk: ChunkCallback | None,
             on_activity: ActivityCallback | None) -> dict[str, Any]:
        """One run of the CLI. `error` in the result is a message, or None when it went well."""
        exe = self.resolve_executable()
        if not exe:
            raise AgentError(f"{self.label}: '{self.command}' is not installed or not on PATH")
        args = [exe, *self.build_args(session_id), *self.extra_args]
        stdin_text = self.build_input(text, session_id)
        env = {**os.environ, "HEYAGENT_AGENT": self.name, **self.extra_env()}
        try:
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
                creationflags=NO_WINDOW,
                start_new_session=True,  # its own process group, so kill_tree reaches its children
            )
        except OSError as e:
            raise AgentError(f"{self.label}: could not start '{self.command}': {e}") from e
        with self._lock:
            self._proc = proc
        if self._cancelled.is_set():  # stopped before the process existed
            kill_tree(proc)
        timed_out = threading.Event()

        def out_of_time() -> None:
            timed_out.set()
            kill_tree(proc)

        timer = threading.Timer(self.timeout, out_of_time)
        timer.daemon = True
        timer.start()
        stderr_buf: list[str] = []
        err_thread = threading.Thread(target=lambda: stderr_buf.append(proc.stderr.read()), daemon=True)
        err_thread.start()
        state: dict[str, Any] = {"spoken": [], "final": None, "session_id": None, "error": None,
                                 "activity": on_activity or (lambda _s: None)}
        try:
            assert proc.stdin is not None and proc.stdout is not None
            try:
                proc.stdin.write(stdin_text)
                proc.stdin.close()
            except OSError:
                pass  # it quit without reading; its own error message below says why
            for chunk in self._iter_events(proc.stdout):
                said = self.parse_line(chunk, state)
                if said:
                    state["spoken"].append(said)
                    if on_chunk:
                        on_chunk(said)
            proc.wait()
        finally:
            timer.cancel()
            kill_tree(proc)  # nothing to do unless something above failed
            with self._lock:
                self._proc = None
        err_thread.join(timeout=1)
        if timed_out.is_set():
            state["error"] = f"took longer than {self.timeout:g} seconds, so it was stopped"
        elif state["error"] is None and proc.returncode and not (state["final"] or state["spoken"]):
            err = "".join(stderr_buf).strip()
            state["error"] = f"exited with code {proc.returncode}" + (f": {err[-450:]}" if err else "")
        if state["error"] is not None:
            state["error"] = str(state["error"])
        return state

    @staticmethod
    def _iter_events(stream: Iterable[str]) -> Iterable[dict[str, Any]]:
        for line in stream:
            line = line.strip()
            if not line or not line.startswith("{"):
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict):
                yield obj

    def cancel(self) -> None:
        self._cancelled.set()
        with self._lock:
            proc = self._proc
        if proc:
            kill_tree(proc)

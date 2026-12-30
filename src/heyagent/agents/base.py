"""Agent adapters: turn a spoken message into a reply, keeping a persistent session."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Callable, Iterator

from heyagent import computer
from heyagent.agents.process import CliProcess
from heyagent.models import LOCAL_LABELS, Model, clean_id, local_models, split_local
from heyagent.permissions import ABOUT, APPROVE_ALL, ASK, LABELS, OWN, READ_ONLY, clean_mode
from heyagent.proc import NO_WINDOW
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


def without_switches(args: list[str], *switches: str) -> list[str]:
    """`args` without these options, which take no value."""
    return [a for a in args if a not in switches]


class Agent(ABC):
    type_name = "base"
    local_servers: tuple[str, ...] = ()  # which of Ollama and LM Studio it can run on
    # Its sessions can't move between its own models and local ones, so each side has its own.
    local_sessions_apart = False
    # What it does when you didn't pick a permission mode, with [general] approvals = "voice" and "off".
    usual_permission: tuple[str, str] = (ASK, OWN)
    permission_notes: dict[str, str] = {}  # mode -> what to know about it with this agent
    permission_missing: dict[str, str] = {}  # mode -> why this agent can't promise it
    permission_sticks = False  # a conversation keeps the one it began with, so another one needs a new one
    takes_computer = False  # HeyAgent can hand it the server for the screen, see computer.py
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
        self.chosen_permission = self._first_permission()
        self._calls: dict[str, str] = {}  # call on the screen -> the subagent that made it, or ""
        self._calls_changed = threading.Condition()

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

    # Permissions ----------------------------------------------------------------
    def _first_permission(self) -> str:
        """The mode from HeyAgent's own choices or the config file, or "" when there is none."""
        try:
            picked = clean_mode(self.cfg.get("picked_permission"))
        except ValueError:
            picked = OWN
        if picked and picked not in self.permission_missing:
            return picked
        mode = clean_mode(self.cfg.get("permission"))
        if mode in self.permission_missing:  # it must not run with more than you wrote down
            raise ValueError(f"{self.label} can't use permission = \"{mode}\": {self.permission_missing[mode]}")
        return mode

    def own_rules(self) -> bool:
        """Whether you gave it permission settings of your own, which count until you pick a mode."""
        return False

    @property
    def _unchosen_permission(self) -> str:
        """The mode while none is set."""
        if self.own_rules():
            return OWN
        return self.usual_permission[0 if self.cfg.get("approvals", "voice") == "voice" else 1]

    @property
    def permission(self) -> str:
        """What it goes by now. "" is its own settings."""
        return self.chosen_permission or self._unchosen_permission

    @property
    def asks(self) -> bool:
        """Whether its questions come to you."""
        return self.chosen_permission == ASK or (not self.chosen_permission and self.cfg.get("approvals", "voice") == "voice")

    def pick_permission(self, mode: str) -> str:
        """Use this mode from the next turn on; "" goes back to the start. Returns a note for the user."""
        mode = clean_mode(mode)
        if mode in self.permission_missing:
            raise ValueError(f"{self.label} can't do \"{LABELS[mode]}\". {self.permission_missing[mode]}")
        if not mode:  # what the config file says
            self.cfg = {**self.cfg, "picked_permission": ""}
            mode = self._first_permission()
        before, self.chosen_permission = self.chosen_permission, mode
        note = self.permission_notes.get(self.permission, "")
        if self.permission_sticks and mode != before and self.session_id:
            self.new_session()
            note = f"{self.label} starts a new conversation for that. {note}".strip()
        return note

    def permissions(self) -> list[dict[str, Any]]:
        """All modes, for the screens: those it can't keep to are in it, with the reason."""
        rows = [{"id": m, "label": LABELS[m], "available": m not in self.permission_missing,
                 "about": self.permission_missing.get(m) or self.permission_notes.get(m) or ABOUT[m]}
                for m in (ASK, READ_ONLY, APPROVE_ALL)]
        if self._unchosen_permission == OWN:
            rows.append({"id": OWN, "label": LABELS[OWN], "available": True,
                         "about": f"Goes by what you set in {self.label} itself"})
        return rows

    # The screen -----------------------------------------------------------------
    @property
    def computer_use(self) -> bool:
        """Screen reading and app control with a cursor of its own, through Cua Driver."""
        return self.takes_computer and computer.enabled(self.cfg.get("computer_use"))

    @property
    def color(self) -> str:
        from heyagent.bubble.model import agent_color

        return agent_color({"type": self.cfg.get("type", self.name), "color": self.cfg.get("color")})

    def computer_gate(self) -> list[str]:
        """The command of its server for the screen. It asks you itself, by the permission you picked."""
        return computer.gate(self.cfg.get("computer_use"), agent=self.name, name=self.label, color=self.color,
                             mode=self.permission, timeout=float(self.cfg.get("approval_timeout", 90)))

    def saw_call(self, call: str, helper: str) -> None:
        """The agent told about a call of its own or, with `helper`, of a subagent."""
        with self._calls_changed:
            self._calls[call] = helper
            while len(self._calls) > 200:
                del self._calls[next(iter(self._calls))]
            self._calls_changed.notify_all()

    def whose_call(self, call: str, wait: float = 1.0) -> dict[str, str] | None:
        """The subagent that made a call, or None. The call can be faster than what is told about it."""
        with self._calls_changed:
            self._calls_changed.wait_for(lambda: call in self._calls, wait)
            helper = self._calls.get(call)
        return {"id": helper, "name": self.helper_name(helper)} if helper else None

    def helper_name(self, helper: str) -> str:
        return ""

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
    # The same agent run in a way that lets it ask you, when its usual one can't. An AcpAgent.
    asks_through: type[CliAgent] | None = None
    waits_for_prompt = False  # it can be started early, because it waits for the prompt on stdin

    def __init__(self, name: str, cfg: dict[str, Any], sessions: SessionStore) -> None:
        super().__init__(name, cfg, sessions)
        self.command = cfg.get("command") or self.default_command
        self.workdir = str(Path(os.path.expanduser(cfg.get("workdir") or "~")))
        self._extra_args = as_list(cfg.get("extra_args", []))
        self.timeout = float(cfg.get("timeout", 600))
        self.keep_ready = bool(cfg.get("keep_ready", True))
        self._proc: CliProcess | None = None  # the one that works on a turn now
        self._ready: CliProcess | None = None  # one that waits for the next turn
        self._in_turn = False
        self._cancelled = threading.Event()
        self._lock = threading.Lock()
        self._start_lock = threading.Lock()  # a turn waits for a start in progress and then uses it
        self._asking: Any = None  # see `asks_through`

    # Subclasses fill these in -------------------------------------------------
    @abstractmethod
    def build_args(self, session_id: str | None) -> list[str]:
        """Arguments after the executable. The prompt is always sent on stdin."""

    def build_input(self, text: str, session_id: str | None) -> str:
        return text

    @abstractmethod
    def parse_line(self, obj: dict[str, Any], state: dict[str, Any]) -> str | list[str] | None:
        """Handle one JSON event. Return text to speak (if any). Store session ids in state."""

    model_flags: tuple[str, ...] = ("--model", "-m")

    permission_flags: tuple[str, ...] = ()  # its options about permissions that take a value
    permission_switches: tuple[str, ...] = ()  # and those that don't

    @property
    def extra_args(self) -> list[str]:
        """Your own arguments. What you picked in HeyAgent replaces what they say about it."""
        args = without_flags(self._extra_args, *self.model_flags) if self.picked else self._extra_args
        return self._without_permissions(args) if self.chosen_permission else args

    def _without_permissions(self, args: list[str]) -> list[str]:
        return without_flags(without_switches(args, *self.permission_switches), *self.permission_flags)

    def own_rules(self) -> bool:
        return self._without_permissions(self._extra_args) != self._extra_args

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

    def turn_over(self, obj: dict[str, Any]) -> bool:
        """With `keep_open`: whether this event is the last one of the turn."""
        return False

    def session_moved_on(self, ready: CliProcess) -> bool:
        """Whether the session was used somewhere else since `ready` last had a turn."""
        return False

    def read_events(self, proc: CliProcess) -> Iterator[dict[str, Any]]:
        """What it answers, for `parse_line`."""
        return proc.events()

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
        key = self.session_key  # the model can be changed while this turn runs
        session_id = self.sessions.get(key)
        if session_id and self.permission_sticks and (
                self.sessions.info(key).get("permission", OWN) != self.chosen_permission):
            self.sessions.reset(key)  # it was changed in the config file, or for another model
            session_id = None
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
            # Some conversations stay on the permission they had. This says that yours had one from here.
            self.sessions.set(key, state["session_id"],
                              **({"permission": self.chosen_permission} if self.chosen_permission else {}))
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
        self.sessions.bump(key)
        return reply

    def _run(self, text: str, session_id: str | None, on_chunk: ChunkCallback | None,
             on_activity: ActivityCallback | None) -> dict[str, Any]:
        """One run of the CLI. `error` in the result is a message, or None when it went well."""
        if self.runs_asking:
            return self._run_asking(text, session_id, on_chunk, on_activity)
        if self._asking is not None:
            self._asking.let_go()  # two programs must not have the same conversation open
            self._asking = None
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
            for event in self.read_events(proc):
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

    @property
    def runs_asking(self) -> bool:
        return self.asks_through is not None and self.chosen_permission == ASK

    def _run_asking(self, *turn: Any) -> dict[str, Any]:
        with self._start_lock:
            ready, self._ready = self._ready, None
        if ready is not None:
            ready.close()
        if self._asking is None:
            self._asking = self.asks_through(self.name, self.cfg, self.sessions)  # type: ignore[misc]
            self._asking._cancelled = self._cancelled
        self._asking.picked, self._asking.chosen_permission = self.picked, self.chosen_permission
        self._asking.ask_user = self.ask_user
        return self._asking._run(*turn)

    # ------------------------------------------------------------- being ready
    def _identity(self) -> tuple[Any, ...]:
        """Everything a process is started with, except the session."""
        return (self.command, self.build_args(None), list(self.extra_args), self.extra_env(), self.workdir)

    def _start(self, session_id: str | None) -> CliProcess:
        exe = self.resolve_executable()
        if not exe:
            raise AgentError(f"{self.label}: '{self.command}' is not installed or not on PATH")
        identity = self._identity()  # first, because an adapter can remember the session it last built for
        args = [exe, *self.build_args(session_id), *self.extra_args]
        env = {**os.environ, "HEYAGENT_AGENT": self.name, **self.extra_env()}
        try:
            return CliProcess(args, env, self.workdir if os.path.isdir(self.workdir) else None,
                              identity, session_id)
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
        if self.runs_asking:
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
        if self._asking is not None:
            self._asking.cancel()

    def shutdown(self) -> None:
        self.cancel()
        with self._start_lock:
            ready, self._ready = self._ready, None
        if ready is not None:
            ready.kill()
        if self._asking is not None:
            self._asking.shutdown()

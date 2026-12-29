"""Agents that speak the Agent Client Protocol (https://agentclientprotocol.com).

ACP is how editors talk to coding agents: JSON-RPC, one object per line, over the program's stdin and
stdout. One adapter covers every CLI that has it. A subclass says how to start the program, and how to
point it at a model on this computer.
"""

from __future__ import annotations

import atexit
import copy
import json
import os
import re
import subprocess
import threading
import weakref
from collections import deque
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Any, Callable

from heyagent import computer
from heyagent.agents.activity import describe_tool
from heyagent.agents.base import MESSAGE_END, ActivityCallback, AgentError, ChunkCallback, CliAgent
from heyagent.models import Model, is_id
from heyagent.permissions import APPROVE_ALL, READ_ONLY
from heyagent.proc import NO_WINDOW, kill_tree
from heyagent.prompts import first_turn_wrapper

START_S = 60.0  # the first start of a CLI can include setting itself up
STOP_S = 3.0  # how long it may take to stop a turn by itself
CLIENT = {"name": "heyagent", "title": "HeyAgent", "version": "1"}
IDLE_S = 180.0  # the program stays open this long for the next message, which then starts at once

AUTH_REQUIRED = -32000
NOT_FOUND = -32002


class RpcError(Exception):
    def __init__(self, error: dict[str, Any]) -> None:
        data = error.get("data")
        more = data if isinstance(data, str) else (data or {}).get("message") if isinstance(data, dict) else ""
        message = str(error.get("message") or "unknown error")
        super().__init__(f"{message}: {more}" if more and str(more) not in message else message)
        self.code = error.get("code")


class Connection:
    """One running agent program."""

    _open: "weakref.WeakSet[Connection]" = weakref.WeakSet()

    def __init__(self, args: list[str], env: dict[str, str], cwd: str | None,
                 on_update: Callable[[str, dict[str, Any]], None],
                 on_request: Callable[[str, dict[str, Any]], dict[str, Any] | None]) -> None:
        self.key = (args, env, cwd)
        self.session = ""  # the one that is loaded in it
        self.fresh = False  # nothing has been said in that session yet
        self.models: list[tuple[str, Model]] = []  # (what the agent calls it, how we show it)
        self.model = ""  # what the agent says it uses now
        self.sure = False  # after resuming it can name the new model and still use the old one
        self.model_option = ""  # the setting that changes it, or "" for the older session/set_model
        self.abilities: dict[str, Any] = {}
        self.mode = ""  # how it works in this session, for agents that have more than one way
        self.modes: list[str] = []
        self.mode_option = ""  # the setting that changes it, or "" for session/set_mode
        self._on_update, self._on_request = on_update, on_request
        self._ids = 0
        self._waiting: dict[int, Future] = {}
        self._lock = threading.Lock()
        self._errors: deque[str] = deque(maxlen=40)
        self.proc = subprocess.Popen(
            args, env={**os.environ, **env}, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", bufsize=1,
            creationflags=NO_WINDOW, start_new_session=True,
        )
        self._open.add(self)
        self._stderr = threading.Thread(target=self._read_errors, daemon=True, name="acp-errors")
        self._stderr.start()
        threading.Thread(target=self._read, daemon=True, name="acp").start()

    @property
    def alive(self) -> bool:
        return self.proc.poll() is None

    def _read_errors(self) -> None:
        for line in self.proc.stderr or ():
            self._errors.append(line)

    def _read(self) -> None:
        for line in self.proc.stdout or ():
            try:
                msg = json.loads(line)
            except ValueError:
                continue  # a program that prints something else in between
            if not isinstance(msg, dict):
                continue
            if "method" not in msg:
                with self._lock:
                    waiting = self._waiting.pop(msg.get("id"), None)
                if waiting is None:
                    continue
                if msg.get("error"):
                    waiting.set_exception(RpcError(msg["error"]))
                else:
                    waiting.set_result(msg.get("result") or {})
            elif "id" in msg:  # it wants an answer, which can take as long as a person needs
                threading.Thread(target=self._answer, args=(msg,), daemon=True, name="acp-request").start()
            else:
                try:
                    self._on_update(msg["method"], msg.get("params") or {})
                except Exception:  # one odd update must not end the reading
                    pass
        self.proc.wait()
        self._stderr.join(timeout=1)
        with self._lock:
            waiting, self._waiting = list(self._waiting.values()), {}
        for w in waiting:
            w.set_exception(RpcError({"message": self.last_words()}))

    def last_words(self) -> str:
        err = "".join(self._errors).strip()
        return "it stopped" + (f": {err[-450:]}" if err else f" with code {self.proc.returncode}")

    def _answer(self, msg: dict[str, Any]) -> None:
        reply: dict[str, Any] = {"jsonrpc": "2.0", "id": msg["id"]}
        try:
            result = self._on_request(msg["method"], msg.get("params") or {})
        except Exception:
            result = None
        if result is None:
            reply["error"] = {"code": -32601, "message": "HeyAgent can't do that"}
        else:
            reply["result"] = result
        self._write(reply)

    def _write(self, obj: dict[str, Any]) -> None:
        try:
            with self._lock:
                assert self.proc.stdin is not None
                self.proc.stdin.write(json.dumps(obj) + "\n")
                self.proc.stdin.flush()
        except (OSError, ValueError):
            pass  # it is gone; the reader tells whoever waits

    def call(self, method: str, params: dict[str, Any], timeout: float | None = START_S) -> dict[str, Any]:
        future: Future = Future()
        with self._lock:
            self._ids += 1
            number = self._ids
            self._waiting[number] = future
        if not self.alive:
            raise RpcError({"message": self.last_words()})
        self._write({"jsonrpc": "2.0", "id": number, "method": method, "params": params})
        try:
            return future.result(timeout)
        except FutureTimeout:
            raise RpcError({"message": f"no answer to {method} within {timeout:g} seconds"}) from None

    def notify(self, method: str, params: dict[str, Any]) -> None:
        self._write({"jsonrpc": "2.0", "method": method, "params": params})

    def close(self, wait: float = 0.0) -> None:
        """End the program. With `wait` it may first put away what it is still writing, and unlock the
        conversation: Qwen Code did not go on with one that it had been killed in."""
        if wait and self.alive:
            try:
                if self.session and "close" in (self.abilities.get("sessionCapabilities") or {}):
                    self.call("session/close", {"sessionId": self.session}, timeout=wait)
                with self._lock:
                    assert self.proc.stdin is not None
                    self.proc.stdin.close()
                self.proc.wait(wait)
            except (RpcError, OSError, ValueError, subprocess.TimeoutExpired):
                pass
        kill_tree(self.proc)
        self._open.discard(self)

    @classmethod
    def close_all(cls) -> None:
        for c in list(cls._open):
            c.close()


atexit.register(Connection.close_all)


def _flat(options: Any) -> list[tuple[str, dict[str, Any]]]:
    """(group, option) for a list of options that can have groups in it."""
    out = []
    for o in options or []:
        if isinstance(o, dict) and isinstance(o.get("options"), list):
            out += [(str(o.get("name") or o.get("group") or ""), x) for x in o["options"] if isinstance(x, dict)]
        elif isinstance(o, dict):
            out.append(("", o))
    return out


def _setting(opened: dict[str, Any], what: str) -> dict[str, Any] | None:
    """The "model" or "mode" among the settings of a session, for agents that list them there."""
    return next((o for o in opened.get("configOptions") or [] if isinstance(o, dict)
                 and what in (o.get("category"), o.get("id"))), None)


def model_id(value: str, name: str) -> str:
    """How we call a model whose own id has characters that ours can't have."""
    if value.startswith("["):
        try:
            value = "/".join(json.loads(value))
        except (ValueError, TypeError):
            pass
    return value if is_id(value) else name if is_id(name) else ""


class AcpAgent(CliAgent):
    chunk_joiner = ""
    local_sessions_apart = True
    acp_args: tuple[str, ...] = ("--acp",)
    sign_in = ""  # what to run when it wants you to sign in
    acp_modes: dict[str, str] = {}  # permission mode -> the agent's own mode for it
    takes_computer = True
    computer_in_session = True  # the server for the screen goes along with the session, as the protocol has it

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._conn: Connection | None = None
        self._state: dict[str, Any] | None = None  # of the turn that runs
        self._idle: threading.Timer | None = None
        self._offered: list[Model] = []

    # Subclasses can change these ----------------------------------------------
    def build_args(self, session_id: str | None) -> list[str]:
        return list(self.acp_args)

    def build_input(self, text: str, session_id: str | None) -> str:
        return text if session_id else first_turn_wrapper(text, self.prompt)

    def local_value(self, server: str, name: str) -> str:
        """What this agent calls a model of Ollama or LM Studio."""
        return name

    def parse_line(self, obj: dict[str, Any], state: dict[str, Any]) -> str | None:
        """One `update` of the protocol. Returns text to speak."""
        kind = obj.get("sessionUpdate")
        if kind == "agent_message_chunk":
            text = str((obj.get("content") or {}).get("text") or "")
            if (text and state["spoken"] and state["spoken"][-1] is not MESSAGE_END
                    and obj.get("messageId") != state.get("message")):
                text = f"\n{text}"  # another message, not the rest of the last word
            if text:
                state["message"] = obj.get("messageId")
            return text or None
        if kind == "tool_call":
            what = describe_call(obj)
            if what:
                state["activity"](what)
            if state["spoken"] and state["spoken"][-1] is not MESSAGE_END:
                return MESSAGE_END  # speak what it said, before the tool has finished
        return None

    # The connection -------------------------------------------------------------
    def _connect(self) -> Connection:
        exe = self.resolve_executable()
        if not exe:
            raise AgentError(f"{self.label}: '{self.command}' is not installed or not on PATH")
        args = [exe, *self.build_args(None), *self.extra_args]
        env = {"HEYAGENT_AGENT": self.name, **self.extra_env()}
        if self.computer_use:  # a session keeps the server it began with, so another one needs a new start
            env[computer.GATED] = json.dumps(self.computer_gate())
        cwd = self.workdir if os.path.isdir(self.workdir) else None
        if self._conn is not None:
            if self._conn.alive and self._conn.key == (args, env, cwd):
                return self._conn
            self._disconnect()
        try:
            conn = Connection(args, env, cwd, self._on_update, self._on_request)
        except OSError as e:
            raise AgentError(f"{self.label}: could not start '{self.command}': {e}") from e
        with self._lock:
            self._conn = conn
        if self._cancelled.is_set():  # stopped before the program existed
            conn.close()
        self._greet(conn)
        return conn

    def _greet(self, conn: Connection) -> None:
        hello = conn.call("initialize", {"protocolVersion": 1, "clientCapabilities": {}, "clientInfo": CLIENT})
        conn.abilities = hello.get("agentCapabilities") or {}

    def _disconnect(self) -> None:
        with self._lock:
            conn, self._conn = self._conn, None
        if conn is not None:
            conn.close(wait=STOP_S)

    def _rest(self) -> None:
        """Nobody has said anything for a while. You may go on in a terminal, and then the program must
        read what was said there."""
        if self._state is None:
            self._disconnect()

    def _open_session(self, conn: Connection, session_id: str | None) -> None:
        if conn.session and (conn.session == session_id or (session_id is None and conn.fresh)):
            return
        where = {"cwd": self.workdir if os.path.isdir(self.workdir) else os.path.expanduser("~"), "mcpServers": self._servers()}
        if session_id is None:
            opened = conn.call("session/new", where)
            conn.session = str(opened.get("sessionId") or "")
        else:
            can_resume = "resume" in (conn.abilities.get("sessionCapabilities") or {})
            if not can_resume and not conn.abilities.get("loadSession"):
                raise RpcError({"message": "session not found", "code": NOT_FOUND})
            opened = conn.call("session/resume" if can_resume else "session/load", {"sessionId": session_id, **where})
            conn.session = str(opened.get("sessionId") or session_id)
        conn.fresh = conn.sure = session_id is None
        self._read_models(conn, opened)
        self._read_modes(conn, opened)

    def _servers(self) -> list[dict[str, Any]]:
        if not (self.computer_use and self.computer_in_session):
            return []
        command, *args = self.computer_gate()
        env = [{"name": k, "value": v} for k, v in computer.env(self.cfg.get("computer_use")).items()]
        return [{"name": computer.SERVER, "command": command, "args": args, "env": env}]

    @staticmethod
    def _read_modes(conn: Connection, opened: dict[str, Any]) -> None:
        modes = opened.get("modes") or {}
        conn.mode, conn.mode_option = str(modes.get("currentModeId") or ""), ""
        conn.modes = [str(m.get("id")) for m in modes.get("availableModes") or [] if isinstance(m, dict)]
        option = _setting(opened, "mode")
        if option and not conn.modes:
            conn.mode, conn.mode_option = str(option.get("currentValue") or ""), str(option.get("id"))
            conn.modes = [str(o.get("value")) for _, o in _flat(option.get("options"))]

    def _use_mode(self, conn: Connection) -> None:
        """The agent's own mode that goes with the permission you picked. A conversation can remember
        another one, so this is said again after every start."""
        want = self.acp_modes.get(self.permission, "")
        if not want or want == conn.mode:
            return
        if want not in conn.modes:
            if not self.chosen_permission:  # an older version, which goes on as it always did
                return
            raise RpcError({"message": f"this version of {self.label} has no \"{want}\" mode, so it can't keep to "
                                       "the permission you picked. Update it, or pick another one"})
        if conn.mode_option:
            conn.call("session/set_config_option",
                      {"sessionId": conn.session, "configId": conn.mode_option, "value": want})
        else:
            conn.call("session/set_mode", {"sessionId": conn.session, "modeId": want})
        conn.mode = want

    def _read_models(self, conn: Connection, opened: dict[str, Any]) -> None:
        option = _setting(opened, "model")
        if option:
            conn.model_option, conn.model = str(option.get("id")), str(option.get("currentValue") or "")
            rows = [(group, str(o.get("value") or ""), o) for group, o in _flat(option.get("options"))]
        else:
            listed = opened.get("models") or {}
            conn.model_option, conn.model = "", str(listed.get("currentModelId") or "")
            rows = [("", str(o.get("modelId") or ""), o) for o in listed.get("availableModels") or []
                    if isinstance(o, dict)]
        conn.models = []
        for group, value, o in rows:
            name = str(o.get("name") or value)
            mid = model_id(value, name)
            if mid:
                about = str(o.get("description") or "")
                group = group or (mid.split("/")[0] if "/" in mid else "")
                conn.models.append((value, Model(mid, name, "" if about in (value, name) else about[:80], group)))
        if conn.models and not self.local[0]:
            self._offered = [m for _, m in conn.models]

    def _use_model(self, conn: Connection) -> None:
        """Say which model to use, when that is not the one it already has."""
        info = self.sessions.info(self.session_key)
        server, name = self.local
        if server:
            want = self.local_value(server, name)
        elif self.model:
            want = next((value for value, m in conn.models if m.id == self.model), self.model)
        else:
            want = str(info.get("own_model") or "")  # it had this one before you picked another
        if not want or (want == conn.model and (conn.sure or not server)):
            return
        if self.model and not server and "own_model" not in info and conn.model:
            self.sessions.set(self.session_key, info.get("session_id"), own_model=conn.model)
        if conn.model_option:
            done = conn.call("session/set_config_option",
                             {"sessionId": conn.session, "configId": conn.model_option, "value": want})
            if done.get("configOptions"):
                self._read_models(conn, done)
        else:
            conn.call("session/set_model", {"sessionId": conn.session, "modelId": want})
        conn.model, conn.sure = want, True

    # A turn -----------------------------------------------------------------------
    def _run(self, text: str, session_id: str | None, on_chunk: ChunkCallback | None,
             on_activity: ActivityCallback | None) -> dict[str, Any]:
        if self._idle:
            self._idle.cancel()
        state: dict[str, Any] = {"spoken": [], "final": None, "session_id": None, "error": None,
                                 "activity": on_activity or (lambda _s: None), "chunk": on_chunk, "open": False, "calls": {}}
        self._state = state
        timed_out = threading.Event()

        def out_of_time() -> None:
            timed_out.set()
            self._interrupt()

        timer = threading.Timer(self.timeout, out_of_time)
        timer.daemon = True
        timer.start()
        try:
            conn = self._connect()
            self._open_session(conn, session_id)
            self._use_mode(conn)
            self._use_model(conn)
            state["session_id"] = conn.session
            state["open"] = True  # what came before was history
            if self._cancelled.is_set():
                return state
            conn.fresh = False
            state["error"] = self._prompt(conn, self.build_input(text, session_id))
        except RpcError as e:
            state["error"] = self._explain(e, session_id if not state["open"] else None)
            if self._conn is not None and not state["open"]:
                self._disconnect()  # begin again next time
        finally:
            timer.cancel()
            self._state = None
            self._idle = threading.Timer(IDLE_S, self._rest)
            self._idle.daemon = True
            self._idle.start()
        if timed_out.is_set():
            state["error"] = f"took longer than {self.timeout:g} seconds, so it was stopped"
        return state

    def _prompt(self, conn: Connection, text: str) -> str | None:
        """Send your message and wait until it has done everything. Returns what went wrong."""
        done = conn.call("session/prompt", {"sessionId": conn.session, "prompt": [{"type": "text", "text": text}]},
                         timeout=None)
        return "it refused to answer that" if done.get("stopReason") == "refusal" else None

    def _explain(self, e: RpcError, resuming: str | None) -> str:
        said = str(e)
        if e.code == AUTH_REQUIRED or "authentication required" in said.lower():
            return f"it needs you to sign in first. {self.sign_in}".strip()
        if resuming and e.code == NOT_FOUND:
            return "session not found"
        return said

    def _on_update(self, method: str, params: dict[str, Any]) -> None:
        state, conn = self._state, self._conn
        if (method != "session/update" or state is None or conn is None or not state["open"]
                or params.get("sessionId") != conn.session):
            return
        update = params.get("update") or {}
        if update.get("sessionUpdate") == "current_mode_update":
            conn.mode = str(update.get("currentModeId") or "")  # it changed that by itself
        if update.get("toolCallId"):
            known = state["calls"].setdefault(update["toolCallId"], {})
            known.update({k: v for k, v in update.items() if v})
        self._heard(self.parse_line(update, state), state)

    @staticmethod
    def _heard(said: str | None, state: dict[str, Any]) -> None:
        if said:
            state["spoken"].append(said)
            if state["chunk"]:
                state["chunk"](said)

    def cancel(self) -> None:
        self._cancelled.set()
        self._interrupt()

    def let_go(self) -> None:
        """End the program, but not a turn that is about to begin."""
        if self._idle:
            self._idle.cancel()
        self._disconnect()

    def shutdown(self) -> None:
        super().shutdown()
        self.let_go()

    def _interrupt(self) -> None:
        """Ask it to stop, and end the program if it doesn't."""
        with self._lock:
            conn, state = self._conn, self._state
        if conn is None or state is None:
            return
        if not state["open"]:
            conn.close()
            return
        self._ask_to_stop(conn)

        def insist() -> None:
            if self._state is state:
                conn.close()

        timer = threading.Timer(STOP_S, insist)
        timer.daemon = True
        timer.start()

    def _ask_to_stop(self, conn: Connection) -> None:
        conn.notify("session/cancel", {"sessionId": conn.session})

    # Permissions ----------------------------------------------------------------------
    def _on_request(self, method: str, params: dict[str, Any]) -> dict[str, Any] | None:
        if method != "session/request_permission":
            return None
        options = [o for o in params.get("options") or [] if isinstance(o, dict)]
        call = params.get("toolCall") or {}
        if self._state:  # some only name the tool call that they told about before
            before = self._state["calls"].get(call.get("toolCallId")) or {}
            told = str(before.get("title") or "")  # the question can have a shorter name for the same call
            call = {**before, **{k: v for k, v in call.items() if v}, "told": told}
        allowed = not self._cancelled.is_set() and self._may(call)
        if self._cancelled.is_set():
            return {"outcome": {"outcome": "cancelled"}}
        # Only ever for this one time: "always" lasts for the call with you, and HeyAgent keeps that itself.
        for kind in ("allow_once", "allow_always") if allowed else ("reject_once", "reject_always"):
            for o in options:
                if o.get("kind") == kind:
                    return {"outcome": {"outcome": "selected", "optionId": o.get("optionId")}}
        return {"outcome": {"outcome": "cancelled"}}

    def _may(self, call: dict[str, Any]) -> bool:
        from heyagent.approve import only_looks

        if self.computer_use and _is_ours(call):
            return True  # the server for the screen asks you itself
        inp = call.get("rawInput") if isinstance(call.get("rawInput"), dict) else {}
        command = _command(call) if call.get("kind") == "execute" else ""
        mode = self.permission
        if mode == APPROVE_ALL or (inp and only_looks(command)):
            return True
        if mode == READ_ONLY and call.get("kind") in ("read", "search"):
            return True
        summary = describe_call(call) or "Using a tool"
        state = self._state
        if mode == READ_ONLY or not self.asks or self.ask_user is None:
            if state:
                state["activity"](f"Not allowed: {summary}")
            return False
        detail = command or next((str(x.get("path")) for x in call.get("locations") or [] if x.get("path")), "")
        return self.ask_user(str(call.get("kind") or call.get("title") or "tool"), summary, detail)

    # Models -----------------------------------------------------------------------------
    def own_models(self) -> list[Model]:
        """They come with a session, so an extra program opens one that nobody uses."""
        if self._offered or not self.resolve_executable():
            offered, self._offered = self._offered, []  # asking again looks again
            return offered
        probe = copy.copy(self)
        probe.picked, probe._conn, probe._state = "", None, None
        probe.cfg = {k: v for k, v in self.cfg.items() if k != "model"}
        probe._lock, probe._cancelled = threading.Lock(), threading.Event()
        try:
            conn = probe._connect()
            probe._open_session(conn, None)
            can = conn.abilities.get("sessionCapabilities") or {}
            for ability in ("delete", "close"):
                if ability in can:
                    conn.call(f"session/{ability}", {"sessionId": conn.session}, timeout=5)
                    break
        except RpcError as e:
            if not probe._offered:
                raise AgentError(probe._explain(e, None)) from e
        finally:
            probe._disconnect()
        return probe._offered


def _is_ours(call: dict[str, Any]) -> bool:
    """Whether it is a call to HeyAgent's server for the screen."""
    if call.get("kind") == "execute":
        return False
    server = (((call.get("_meta") or {}).get("gemini-cli") or {}).get("mcp") or {}).get("server_name")
    return server == computer.SERVER or any(computer.is_our_call(str(call.get(k) or "")) for k in ("title", "told"))


def _command(call: dict[str, Any]) -> str:
    """The command it wants to run, wherever this agent puts it."""
    inp = call.get("rawInput") if isinstance(call.get("rawInput"), dict) else {}
    command = inp.get("command") or inp.get("cmd")
    if isinstance(command, list):
        command = " ".join(map(str, command))
    if not command and isinstance(inp.get("commands"), list):
        command = "; ".join(str(c.get("command") if isinstance(c, dict) else c) for c in inp["commands"])
    if not command:  # "terminal: npm test"
        command = re.sub(r"^\w+: ", "", " ".join(str(call.get("title") or "").split()).strip("`"))
    return str(command)


def describe_call(call: dict[str, Any]) -> str:
    """A tool call of the protocol -> "Running npm test"."""
    inp = call.get("rawInput") if isinstance(call.get("rawInput"), dict) else {}
    title, kind = " ".join(str(call.get("title") or "").split()), call.get("kind")
    path = next((x.get("path") for x in call.get("locations") or [] if isinstance(x, dict) and x.get("path")), None)
    if path and not any(inp.get(k) for k in ("file_path", "path", "filePath", "absolute_path", "file")):
        inp = {**inp, "path": path}
    if kind == "execute":
        inp = {"command": _command(call)}
    name = {"execute": "bash", "edit": "edit", "read": "read", "search": "grep", "fetch": "webfetch"}.get(str(kind))
    if name:
        return describe_tool(name, inp)
    if kind in ("think", "switch_mode"):
        return ""
    return describe_tool(title, inp) if title and " " not in title else title[:80]

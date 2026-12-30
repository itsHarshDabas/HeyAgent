"""Codex through its app server (`codex app-server`), which is how editors run it.

`codex exec` never asks anything: what its sandbox forbids just fails. The app server sends its questions
to whoever started it, so this is what HeyAgent uses when you want to be asked. Both keep their
conversations in the same place.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import threading
from typing import Any

from heyagent import computer
from heyagent.agents.acp import CLIENT, STOP_S, AcpAgent, Connection, RpcError
from heyagent.agents.activity import describe_tool
from heyagent.agents.base import MESSAGE_END, CliAgent
from heyagent.models import server_url


SANDBOX = "danger-full-access"


def _toml(value: str) -> str:
    # Without double quotes where possible: these go through cmd.exe on Windows.
    return f"'{value}'" if "'" not in value else json.dumps(value, ensure_ascii=False)


def computer_settings(agent: CliAgent) -> list[str]:
    """Codex takes a server as settings. It asks you itself, so Codex doesn't have to, and it can wait as
    long as you need."""
    if not agent.computer_use:
        return []
    command, *args = agent.computer_gate()
    server = f"mcp_servers.{computer.SERVER}"
    env = computer.env(agent.cfg.get("computer_use"))
    if os.environ.get("CODEX_HOME"):  # Codex doesn't pass it on, and the names of its subagents are in there
        env = {"CODEX_HOME": os.environ["CODEX_HOME"], **env}
    rows = {"command": _toml(command), "args": f"[{','.join(map(_toml, args))}]",
            "default_tools_approval_mode": _toml("approve"), "tool_timeout_sec": "600",
            **{f"env.{k}": _toml(v) for k, v in env.items()}}
    return [x for key, value in rows.items() for x in ("-c", f"{server}.{key}={value}")]


class CodexAsking(AcpAgent):
    default_command = "codex"
    sign_in = "Run `codex login` in a terminal."
    takes_computer = True

    @property
    def extra_args(self) -> list[str]:
        """Only settings: the options of `codex exec` don't exist here."""
        args, out = super().extra_args, []
        for flag, value in zip(args, args[1:]):
            if flag in ("-c", "--config", "--enable", "--disable"):
                out += [flag, value]
        return out + [a for a in args if a.startswith(("--config=", "--enable=", "--disable="))]

    def build_args(self, session_id: str | None) -> list[str]:
        return ["app-server", *computer_settings(self)]

    def extra_env(self) -> dict[str, str]:
        server = self.local[0]
        return {"CODEX_OSS_BASE_URL": f"{server_url(server, self.cfg.get('local_models'))}/v1"} if server else {}

    def _greet(self, conn: Connection) -> None:
        conn.call("initialize", {"clientInfo": CLIENT})
        conn.notify("initialized", {})

    def _open_session(self, conn: Connection, session_id: str | None) -> None:
        if conn.session and (conn.session == session_id or (session_id is None and conn.fresh)):
            return
        server, name = self.local
        how: dict[str, Any] = {"cwd": self.workdir if os.path.isdir(self.workdir) else os.path.expanduser("~"),
                               "approvalPolicy": "untrusted", "approvalsReviewer": "user", "sandbox": SANDBOX}
        if server:
            how |= {"modelProvider": server, "model": name}
        if session_id is None:
            opened = conn.call("thread/start", how)
        else:
            opened = conn.call("thread/resume", {"threadId": session_id, "excludeTurns": True, **how})
        conn.session = str((opened.get("thread") or {}).get("id") or session_id or "")
        conn.fresh, conn.model = session_id is None, str(opened.get("model") or "")

    def _use_model(self, conn: Connection) -> None:
        """Which one goes with your message. A conversation stays on it until another one is named."""
        info = self.sessions.info(self.session_key)
        if self.model and not self.local[0] and "own_model" not in info and conn.model:
            self.sessions.set(self.session_key, info.get("session_id"), own_model=conn.model)
        self._model = self.local[1] or self.model or str(info.get("own_model") or "")

    def _prompt(self, conn: Connection, text: str) -> str | None:
        self._over, self._failed, self._turn = threading.Event(), None, ""
        self._changes: dict[str, str] = {}  # what it wants to write, by item
        turn = {"threadId": conn.session, "input": [{"type": "text", "text": text}]}
        started = conn.call("turn/start", {**turn, "model": self._model} if self._model else turn)
        self._turn = str((started.get("turn") or {}).get("id") or "")
        conn.model = self._model or conn.model
        if self._cancelled.is_set():  # stopped before it had a number
            self._ask_to_stop(conn)
        while not self._over.wait(0.5):
            if not conn.alive:
                raise RpcError({"message": conn.last_words()})
        return self._failed

    def _ask_to_stop(self, conn: Connection) -> None:
        def stop() -> None:
            try:
                conn.call("turn/interrupt", {"threadId": conn.session, "turnId": self._turn}, timeout=STOP_S)
            except RpcError:
                pass  # it had just ended

        if self._turn:
            threading.Thread(target=stop, daemon=True, name="codex-stop").start()

    # What it tells ----------------------------------------------------------------------
    def _on_update(self, method: str, params: dict[str, Any]) -> None:
        state, conn = self._state, self._conn
        if state is None or conn is None or not state["open"] or params.get("threadId") != conn.session:
            return
        item = params.get("item") if isinstance(params.get("item"), dict) else {}
        kind = item.get("type")
        if method == "item/agentMessage/delta":
            state["streamed"] = params.get("itemId")
            self._heard(params.get("delta"), state)
        elif method == "item/completed" and kind == "agentMessage":
            if state.get("streamed") != item.get("id"):
                self._heard(item.get("text"), state)
            self._heard(MESSAGE_END, state)
        elif method == "item/started":
            what = describe_item(item)
            if kind == "fileChange":
                self._changes[str(item.get("id"))] = what
            if what:
                state["activity"](what)
        elif method == "turn/completed":
            turn = params.get("turn") or {}
            if turn.get("status") == "failed":
                self._failed = str((turn.get("error") or {}).get("message") or "it failed")
            self._over.set()

    # What it asks -----------------------------------------------------------------------
    def _on_request(self, method: str, params: dict[str, Any]) -> dict[str, Any] | None:
        if method == "item/commandExecution/requestApproval":
            command = plain_command(params.get("command"))
            allowed = self._ask_you("command", describe_tool("bash", {"command": command}), command)
        elif method == "item/fileChange/requestApproval":
            allowed = self._ask_you("edit", self._changes.get(str(params.get("itemId"))) or "Editing files",
                                    str(params.get("grantRoot") or ""))
        elif method == "mcpServer/elicitation/request":
            # With a form in it there is more to answer than yes or no.
            simple = not ((params.get("requestedSchema") or {}).get("properties"))
            allowed = simple and self._ask_you(f"mcp:{params.get('serverName')}",
                                               f"Using {params.get('serverName')}", str(params.get("message") or ""))
            return {"action": "accept", "content": {}} if allowed else {"action": "decline"}
        elif method == "item/permissions/requestApproval":
            return {"permissions": {}, "scope": "turn"}  # one question for each step, not a pass for all of them
        else:
            return None
        return {"decision": "accept" if allowed else "decline"}

    def _ask_you(self, tool: str, summary: str, detail: str) -> bool:
        return (not self._cancelled.is_set() and self.ask_user is not None
                and self.ask_user(tool, summary, detail) and not self._cancelled.is_set())


def plain_command(command: Any) -> str:
    """`/bin/bash -lc 'npm test'` -> `npm test`: the shell around it says nothing to a person."""
    text = " ".join(map(str, command)) if isinstance(command, list) else str(command or "")
    found = re.fullmatch(r"(?:\S*/)?(?:ba|z|da)?sh -l?c (.+)", text, re.DOTALL)
    if not found:
        return text
    try:
        words = shlex.split(found[1])
    except ValueError:
        return text
    return words[0] if len(words) == 1 else text


def describe_item(item: dict[str, Any]) -> str:
    kind = item.get("type")
    if kind == "commandExecution":
        return describe_tool("bash", {"command": plain_command(item.get("command"))})
    if kind == "fileChange":
        paths = [c.get("path") for c in item.get("changes") or [] if isinstance(c, dict) and c.get("path")]
        more = f" and {len(paths) - 1} more" if len(paths) > 1 else ""
        return describe_tool("edit", {"path": paths[0] if paths else None}) + more
    if kind == "mcpToolCall":
        return f"Using {item.get('server', 'a tool')}: {item.get('tool', '')}".strip(": ")
    if kind == "webSearch":
        return describe_tool("web_search", {"query": item.get("query")})
    return ""

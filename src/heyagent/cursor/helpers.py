"""Which subagent made a call, so that it gets a cursor of its own.

Nobody says it the same way, and the protocol for tools (MCP) has no word for it:
  * Codex puts it in the call itself, and the name it gave the subagent in the conversation's file
  * OpenCode and Kilo let a small plugin of ours add it to the call (see agents/opencode.py)
  * Claude Code and Copilot only number their calls. What they tell HeyAgent has the same numbers, so the
    daemon knows (see Agent.saw_call)
The others don't say, and all their work is done with the one cursor of the agent.
"""

from __future__ import annotations

import json
import os
import socket
import uuid
from pathlib import Path
from typing import Any, Callable, NamedTuple

NAME_MAX = 26
UNNAMED = "Subagent"
CALL_NUMBERS = ("claudecode/toolUseId", "com.github.copilot/toolCallId")
WAIT_S = 1.0  # for the agent to have told about the call that it just made


class Helper(NamedTuple):
    id: str
    name: str


def helper(id_: Any, name: Any = "") -> Helper | None:
    """With a name that fits on a tag, whatever the agent came up with."""
    if not id_ or not isinstance(id_, (str, int)):
        return None
    text = "".join(c if c.isprintable() else " " for c in str(name or ""))
    text = " ".join(text.split())
    if len(text) > NAME_MAX:
        cut = text[: NAME_MAX - 1]
        text = (cut.rsplit(" ", 1)[0] if " " in cut[12:] else cut).rstrip(" ,.:;-") + "…"
    return Helper(str(id_), text or UNNAMED)


def whose(params: dict[str, Any], added: Any, ask: Callable[[str], dict[str, Any] | None]) -> Helper | None:
    """The subagent behind a call, or None when it is the agent itself or nobody says. `added` is what our
    plugin put with the call, `ask` asks the daemon about a call's number."""
    if isinstance(added, dict):
        return helper(added.get("id"), added.get("name"))
    meta = params.get("_meta")
    if not isinstance(meta, dict):
        return None
    turn = meta.get("x-codex-turn-metadata")
    if isinstance(turn, dict):
        thread = turn.get("thread_id")
        return helper(thread, codex_name(str(thread))) if turn.get("thread_source") == "subagent" else None
    number = next((meta[k] for k in CALL_NUMBERS if meta.get(k)), None)
    said = ask(str(number)) if number else None
    return helper(said.get("id"), said.get("name")) if isinstance(said, dict) else None


def codex_name(thread: str) -> str:
    """The nickname that Codex gave a subagent."""
    if not thread.replace("-", "").isalnum():
        return ""
    home = Path(os.environ.get("CODEX_HOME") or "~/.codex").expanduser()
    try:
        file = next((home / "sessions").glob(f"*/*/*/rollout-*-{thread}.jsonl"), None)
        if file is None:
            return ""
        with file.open(encoding="utf-8") as f:
            about = json.loads(f.readline()).get("payload") or {}
        return str(about.get("agent_nickname") or about.get("agent_role") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def ask_daemon(agent: str, number: str) -> dict[str, Any] | None:
    from heyagent.control import ControlClient

    try:
        client = ControlClient(timeout=WAIT_S)
    except (OSError, ValueError, ConnectionError):
        return None
    rid = uuid.uuid4().hex
    try:
        client.sock.settimeout(WAIT_S * 2)
        client.send({"cmd": "whose_call", "id": rid, "agent": agent, "call": number})
        for ev in client.events():
            if ev.get("type") == "whose_call" and ev.get("id") == rid:
                return ev.get("helper")
    except (socket.timeout, OSError):
        pass
    finally:
        client.close()
    return None

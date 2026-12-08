"""Claude Code PreToolUse hook: ask the user out loud before risky tool calls.

Claude Code runs this as `python -m heyagent.approve` with the tool call as JSON on stdin.
We forward it to the HeyAgent daemon, which asks "Claude wants to run npm test. Okay?" and
listens for yes / no / always (or a key press in the TUI), then print the decision.
If the daemon isn't running we stay silent and Claude Code's normal permission rules apply.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import time
import uuid
from typing import IO, Any

from heyagent.agents.activity import describe_tool

EDIT_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
SAFE_COMMAND_PREFIXES = (
    "ls", "dir", "pwd", "cat ", "head ", "tail ", "echo ", "git status", "git diff", "git log",
    "git show", "git branch", "which ", "where ", "type ", "wc ",
)
# Every tool Claude Code's print mode (-p) would otherwise refuse without asking anyone. WebSearch
# was missing, so "search the web" was silently refused and the user had no way to say yes.
HOOK_MATCHER = "Bash|Write|Edit|MultiEdit|NotebookEdit|WebFetch|WebSearch|mcp__.*"


def needs_approval(data: dict[str, Any]) -> bool:
    tool = data.get("tool_name", "")
    mode = data.get("permission_mode", "")
    if mode == "bypassPermissions":
        return False
    if mode == "acceptEdits" and tool in EDIT_TOOLS:
        return False
    if tool == "Bash":
        cmd = str((data.get("tool_input") or {}).get("command", "")).strip()
        if any(cmd == p.strip() or cmd.startswith(p) for p in SAFE_COMMAND_PREFIXES) and not any(
            c in cmd for c in ("&&", "||", ";", "|", ">", "`", "$(")
        ):
            return False
    return True


def _output(decision: str, reason: str) -> dict[str, Any]:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": decision,
            "permissionDecisionReason": reason,
        }
    }


def ask_daemon(data: dict[str, Any], agent: str, timeout: float) -> dict[str, Any] | None:
    from heyagent.control import ControlClient

    try:
        client = ControlClient(timeout=2.0)
    except (OSError, ValueError, ConnectionError):
        return None
    rid = uuid.uuid4().hex
    tool = data.get("tool_name", "")
    tool_input = data.get("tool_input") or {}
    detail = tool_input.get("command") or tool_input.get("file_path") or tool_input.get("url") or ""
    client.send({
        "cmd": "approval_request", "id": rid, "agent": agent, "tool": tool,
        "summary": describe_tool(tool, tool_input), "detail": str(detail)[:400],
    })
    deadline = time.monotonic() + timeout
    try:
        client.sock.settimeout(max(1.0, timeout))
        for ev in client.events():
            if ev.get("type") == "approval_result" and ev.get("id") == rid:
                if ev.get("decision") in ("allow", "always"):
                    return _output("allow", "Approved by the user over voice")
                return _output("deny", ev.get("message") or "The user said no. Ask them what they'd like instead.")
            if time.monotonic() > deadline:
                break
    except (socket.timeout, OSError):
        pass
    finally:
        try:
            client.send({"cmd": "approval_cancel", "id": rid})
        except OSError:
            pass
        client.close()
    return _output("deny", "The user didn't answer in time. Ask them before trying this again.")


def main(stdin: IO[str] | None = None, stdout: IO[str] | None = None) -> int:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    try:
        data = json.load(stdin)
    except (json.JSONDecodeError, ValueError):
        return 0
    if not needs_approval(data):
        return 0
    agent = os.environ.get("HEYAGENT_AGENT", "claude")
    timeout = float(os.environ.get("HEYAGENT_APPROVAL_TIMEOUT", "90"))
    result = ask_daemon(data, agent, timeout)
    if result is not None:
        stdout.write(json.dumps(result))
        stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

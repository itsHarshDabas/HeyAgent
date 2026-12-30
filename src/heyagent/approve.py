"""Claude Code PreToolUse hook: ask the user out loud before risky tool calls.

Claude Code runs this as `python -m heyagent.approve` with the tool call as JSON on stdin.
We forward it to the HeyAgent daemon, which asks "Claude wants to run npm test. Okay?" and
listens for yes / no / always (or a key press in the TUI), then print the decision.
If the daemon isn't running we stay silent and Claude Code's normal permission rules apply.
"""

from __future__ import annotations

import json
import os
import re
import socket
import sys
import time
import uuid
from typing import IO, Any

from heyagent import big, computer
from heyagent.agents.activity import describe_tool
from heyagent.permissions import READ_ONLY_REASON

EDIT_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
# Commands that only look, which Claude Code runs without asking. For these we stay silent; anything
# that isn't clearly one of them is asked out loud, because print mode refuses it without a word.
LOOKING = {"ls", "pwd", "cat", "head", "tail", "echo", "which", "wc"}
LOOKING_POWERSHELL = {"get-childitem", "gci", "ls", "dir", "get-content", "gc", "cat", "type", "get-location", "gl",
                      "pwd"}
LOOKING_GIT = {"status", "diff", "log", "show"}
_COMPOUND = re.compile(r"[;&|<>`\n\r]|\$\(")  # more than one plain command
# Every tool Claude Code's print mode (-p) would otherwise refuse without asking anyone. PowerShell is
# the normal shell on Windows and was missing, so every command was silently refused there. The anchors
# matter: a pattern matches anywhere in the name, so "Write" alone also caught TodoWrite.
HOOK_MATCHER = r"^(Bash|PowerShell|Monitor|Write|Edit|MultiEdit|NotebookEdit|WebFetch|WebSearch|mcp__.*)$"


def only_looks(command: str, tool: str = "Bash") -> bool:
    """True for one plain read-only command: `git status`, `cat notes.txt`."""
    command = command.strip()
    if not command or _COMPOUND.search(command):
        return False
    words = command.split()
    first = words[0].lower() if tool == "PowerShell" else words[0]
    if first == "git":
        args = words[1:]
        if any(a.startswith(("--output", "--ext-diff")) for a in args):
            return False
        return bool(args) and (args[0] in LOOKING_GIT or args in (["branch"], ["branch", "-a"], ["branch", "--list"]))
    return first in (LOOKING_POWERSHELL if tool == "PowerShell" else LOOKING)


def needs_approval(data: dict[str, Any]) -> bool:
    tool = data.get("tool_name", "")
    mode = data.get("permission_mode", "")
    if mode == "bypassPermissions":
        return False
    if mode == "acceptEdits" and tool in EDIT_TOOLS:
        return False
    if tool in ("Bash", "PowerShell"):
        return not only_looks(str((data.get("tool_input") or {}).get("command", "")), tool)
    return True


# What Claude Code may still use in read-only mode, besides commands that only look. Everything else is
# refused, also a tool that doesn't exist yet. Web pages are too: an address can carry your files away.
READING_TOOLS = {"Read", "Glob", "Grep", "LS", "LSP", "NotebookRead", "WebSearch", "TodoWrite", "TaskCreate", "TaskGet",
                 "TaskList", "TaskUpdate", "TaskOutput", "BashOutput", "ToolSearch", "Skill", "EnterPlanMode",
                 "ListMcpResourcesTool"}


def only_reads(data: dict[str, Any]) -> bool:
    tool, inp = str(data.get("tool_name", "")), data.get("tool_input") or {}
    if tool in ("Bash", "PowerShell"):
        return only_looks(str(inp.get("command", "")), tool)
    if tool in ("Agent", "Task"):  # its helpers come through here too, unless they work somewhere else
        return not inp.get("isolation")
    return tool in READING_TOOLS


def _output(decision: str, reason: str) -> dict[str, Any]:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": decision,
            "permissionDecisionReason": reason,
        }
    }


def ask_daemon(data: dict[str, Any], agent: str, timeout: float, summary: str | None = None,
               tool_key: str | None = None, once: bool = False, big: bool = False) -> dict[str, Any] | None:
    from heyagent.control import ControlClient

    try:
        client = ControlClient(timeout=2.0)
    except (OSError, ValueError, ConnectionError):
        return None
    rid = uuid.uuid4().hex
    tool = data.get("tool_name", "")
    tool_input = data.get("tool_input") or {}
    detail = tool_input.get("command") or tool_input.get("file_path") or tool_input.get("url") or ""
    if computer.is_computer_tool(tool):
        detail = json.dumps(tool_input, ensure_ascii=False)
    client.send({
        "cmd": "approval_request", "id": rid, "agent": agent, "tool": tool_key or tool,
        "summary": summary or describe_tool(tool, tool_input), "detail": str(detail)[:400],
        # once: ask every time; "yes, always" doesn't cover it (computer-use takeovers)
        "once": once, "timeout": timeout,
        **({"big": True} if big else {}),  # the one thing it asks about with "Approve all"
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
    stdout = stdout or sys.stdout
    try:
        # Claude Code writes UTF-8. Python reads stdin in the Windows code page, which garbled (or
        # choked on) any command with an accent or an emoji in it.
        data = json.load(stdin) if stdin else json.loads(sys.stdin.buffer.read().decode("utf-8", "replace"))
    except (AttributeError, ValueError):
        return 0
    if not isinstance(data, dict):
        return 0
    agent = os.environ.get("HEYAGENT_AGENT", "claude")
    try:
        timeout = float(os.environ.get("HEYAGENT_APPROVAL_TIMEOUT", "90"))
    except ValueError:
        timeout = 90.0
    tool = str(data.get("tool_name", ""))
    if computer.is_computer_tool(tool) and os.environ.get(computer.GATED):
        stdout.write(json.dumps(_output("allow", "HeyAgent asks about this itself")))
        stdout.flush()
        return 0
    if os.environ.get("HEYAGENT_READ_ONLY"):
        if not only_reads(data):
            stdout.write(json.dumps(_output("deny", READ_ONLY_REASON)))
            stdout.flush()
        elif tool == "WebSearch":  # print mode would refuse it unasked
            stdout.write(json.dumps(_output("allow", "Searching changes nothing")))
            stdout.flush()
        return 0
    if os.environ.get("HEYAGENT_ONLY_BIG"):  # "Approve all"
        text = str((data.get("tool_input") or {}).get("command", ""))
        found = big.command(text) if text and not tool.startswith("mcp__") else big.tool(tool)
        if found:
            stdout.write(json.dumps(ask_daemon(data, agent, timeout, summary=found[1], tool_key=f"big:{found[0]}", big=True)
                                    or _output("deny", "HeyAgent isn't running, so nobody could ask the user.")))
            stdout.flush()
        return 0
    if computer.is_computer_tool(tool) and data.get("permission_mode") != "bypassPermissions":
        tool_input = data.get("tool_input") or {}
        kind = computer.classify(tool, tool_input)
        if kind == computer.READ:
            # Looking at the screen needs no question, but print mode would refuse it unasked.
            stdout.write(json.dumps(_output("allow", "Reading the screen is allowed during a HeyAgent call")))
            stdout.flush()
            return 0
        takeover = kind == computer.TAKEOVER
        result = ask_daemon(data, agent, timeout, summary=computer.describe(tool, tool_input),
                            tool_key=f"{tool}:takeover" if takeover else tool, once=takeover)
        if result is not None:
            stdout.write(json.dumps(result))
            stdout.flush()
        return 0
    if not needs_approval(data):
        if os.environ.get("HEYAGENT_APPROVE_ALWAYS_ANSWERS"):  # for an agent without rules of its own
            stdout.write(json.dumps(_output("allow", "It only looks")))
        return 0
    if tool in ("Bash", "PowerShell") and computer.moves_the_mouse(str((data.get("tool_input") or {}).get("command", ""))):
        result = ask_daemon(data, agent, timeout, summary="take over your mouse and keyboard with a script",
                            tool_key=f"{tool}:takeover", once=True)
    else:
        result = ask_daemon(data, agent, timeout)
    if result is not None:
        stdout.write(json.dumps(result))
        stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

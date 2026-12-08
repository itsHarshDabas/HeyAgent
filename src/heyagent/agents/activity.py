"""Turn raw tool calls from any agent into short, human lines like "Running npm test"."""

from __future__ import annotations

import os
from typing import Any


def _short(value: Any, limit: int = 60) -> str:
    s = " ".join(str(value or "").split())
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _file(value: Any) -> str:
    return os.path.basename(str(value or "").rstrip("/\\")) or str(value or "a file")


def describe_tool(name: str, inp: dict[str, Any] | None) -> str:
    """Name + input of a tool call -> a short present-tense description."""
    inp = inp or {}
    n = (name or "").lower()
    path = inp.get("file_path") or inp.get("path") or inp.get("filePath") or inp.get("absolute_path") or inp.get("file")
    cmd = inp.get("command") or inp.get("cmd")
    if isinstance(cmd, list):
        cmd = " ".join(map(str, cmd))
    if n in ("bash", "shell", "run_shell_command", "execute_command", "command_execution", "terminal") or (cmd and not path):
        return f"Running {_short(cmd, 70)}" if cmd else "Running a command"
    if n in ("edit", "multiedit", "replace", "str_replace", "apply_patch", "patch", "file_change", "notebookedit"):
        return f"Editing {_file(path)}" if path else "Editing files"
    if n in ("write", "write_file", "create", "write_to_file"):
        return f"Writing {_file(path)}" if path else "Writing a file"
    if n in ("read", "read_file", "view", "read_many_files"):
        return f"Reading {_file(path)}" if path else "Reading files"
    if n in ("grep", "search", "search_file_content", "search_files", "codebase_search"):
        q = inp.get("pattern") or inp.get("query") or inp.get("regex")
        return f"Searching for {_short(q, 40)}" if q else "Searching the code"
    if n in ("glob", "ls", "list", "list_directory", "list_files", "find"):
        return "Looking through files"
    if n in ("webfetch", "web_fetch", "fetch", "browser_action"):
        return f"Opening {_short(inp.get('url'), 50)}" if inp.get("url") else "Browsing the web"
    if n in ("websearch", "web_search", "google_web_search"):
        q = inp.get("query")
        return f"Searching the web for {_short(q, 40)}" if q else "Searching the web"
    if n in ("task", "agent"):
        return f"Starting a helper: {_short(inp.get('description'), 40)}" if inp.get("description") else "Starting a helper agent"
    if n in ("todowrite", "todo", "update_plan"):
        return "Updating the plan"
    if n == "github_issues":
        return "Checking GitHub for new issues"
    if n.startswith("mcp__"):
        parts = name.split("__")
        return f"Using {parts[1]}: {parts[-1]}" if len(parts) >= 3 else f"Using {name}"
    return f"Using {name}" if name else "Working"


def describe_command(inp: dict[str, Any]) -> str:
    """Short spoken description for an approval question."""
    return describe_tool(inp.get("tool_name", ""), inp.get("tool_input") or {})


_INFINITIVE = {
    "running": "run", "editing": "edit", "writing": "write", "reading": "read", "searching": "search",
    "opening": "open", "using": "use", "looking": "look", "starting": "start", "updating": "update",
    "browsing": "browse", "working": "work",
}


def as_request(description: str) -> str:
    """'Running npm test' -> 'run npm test', for "Claude wants to run npm test"."""
    first, _, rest = description.partition(" ")
    verb = _INFINITIVE.get(first.lower(), first.lower())
    return f"{verb} {rest}".strip()

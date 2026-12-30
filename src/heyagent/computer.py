"""Computer use: let an agent read the screen and work apps with its own cursor, via Cua Driver.

Cua Driver (https://github.com/trycua/cua, MIT) is a local MCP server (`cua-driver mcp`) that reads
apps through the OS accessibility tree and screenshots, and clicks / types into them. Its default
"background" delivery leaves the user's own mouse and focused window alone and draws a separate
agent cursor. Some targets (browser page content, Electron apps, terminals, covered windows) need
"foreground" delivery, which briefly takes over the real mouse and keyboard.

HeyAgent's part:
  * hand the MCP server to every agent that takes one, only when `[computer_use] enabled = true`. It goes
    through cursor/gate.py, which keeps to the rules below and shows the agent's own cursor
  * sort every call into read (runs without asking), act (asks out loud) and takeover (asks out
    loud every time; "yes, always" never covers it, only "Approve all" does)
  * turn calls into short spoken requests like "click Save in Notepad"
"""

from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

from heyagent import paths

SERVER = "cua"
TOOL_PREFIX = f"mcp__{SERVER}__"

HELPER = "heyagent_helper"  # which subagent makes a call, added to its input by our plugin
GATED = "HEYAGENT_COMPUTER_GATE"  # set for an agent whose server is ours, which asks by itself

READ, ACT, TAKEOVER = "read", "act", "takeover"

DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "command": "cua-driver",
    "args": ["mcp"],
    "env": {},
    # What only works with your real mouse: "ask" you every time (not with "Approve all"), or "never" do it.
    "real_mouse": "ask",
}

PROMPT = (
    "You can see and use the apps on the user's computer through the tools of the cua server, with a mouse cursor of your own. The "
    "user's real mouse is theirs: never move it, also not with a script, another program or another server's tools. Find a window with "
    "list_windows, read it with get_window_state, and act on its elements by element_token, or by pid, window_id and "
    "that window's own x and y. The Windows desktop is a window too, \"Program Manager\" of explorer.exe. Actions "
    'go to a window in the background; only retry one with delivery_mode "foreground" when the tool says '
    "background_unavailable, because that borrows the user's mouse and keyboard. Clicks and keystrokes can be asked "
    "about out loud, so batch the steps you already know into one call and say in a few words what you are about to do."
)

# Tools that only look. Everything not listed (and not matching the read prefixes) asks first.
_READ_TOOLS = {
    "zoom", "screenshot", "verify_state", "status", "doctor", "describe", "get_guide", "start_session",
    "end_session", "check_permissions", "health_report", "parse_visual_regions", "hover", "move_cursor", "set_agent_cursor", "set_agent_cursor_enabled", "set_agent_cursor_motion",
    "set_agent_cursor_theme", "history_status", "history_query",
}
_READ_PREFIXES = ("get_", "list_", "describe", "browser_get", "check_")

_VERBS = {
    "click": "click", "left_click": "click", "double_click": "double-click", "right_click": "right-click",
    "type_text": "type", "type": "type", "set_value": "fill in", "press_key": "press", "hotkey": "press",
    "key": "press", "scroll": "scroll", "drag": "drag", "mouse_drag": "drag", "launch_app": "open",
    "invoke_menu": "use the menu", "run_script": "run a script on your screen", "run_steps": "do",
    "bring_to_front": "bring a window to the front", "kill_app": "force an app to quit",
    "set_window_frame": "move or resize a window", "clipboard_read": "read your clipboard",
    "clipboard_write": "change your clipboard", "browser_cdp": "work in your browser", "hover": "move the mouse", "browser_navigate": "open a page in the browser",
    "browser_click": "click", "browser_type": "type", "browser_prepare": "attach to your browser",
    "start_recording": "start recording the screen", "stop_recording": "stop recording the screen",
    "mouse_button_down": "hold the mouse button", "close_window": "close a window",
}


def settings(cfg: dict[str, Any] | None) -> dict[str, Any]:
    return {**DEFAULTS, **(cfg or {})}


def enabled(cfg: dict[str, Any] | None) -> bool:
    return bool(settings(cfg).get("enabled"))


def is_computer_tool(name: str) -> bool:
    return (name or "").startswith(TOOL_PREFIX)


_TOOLS = r"(?:get|list|browser|clipboard)_\w+|" + "|".join(sorted(
    {"click", "hover", "drag", "scroll", "type_text", "press_key", "set_value", "launch_app", "kill_app", "run_steps",
     "bring_to_front", "set_window_frame", "invoke_menu", "apps", "computer", "browser", "zoom"}))
_OUR_CALL = re.compile(rf"(?:mcp__)?{SERVER}(?:__|[_/.-]|: ?)(?:{_TOOLS})|(?:{_TOOLS}) \({SERVER}(?: MCP Server)?\)")


def is_our_call(title: str) -> bool:
    """Whether an agent asks about a tool of ours. The whole title has to be the name of one: a file or a
    command can have such a name in it."""
    return bool(_OUR_CALL.fullmatch(title.strip()))


_DRIVER = re.compile(r"(?:^|[\\/\s\"'])cua[-_]driver(?:\.\w+|@[\w.]+)?(?=$|[\s\"'])", re.IGNORECASE)


def direct_servers(servers: Any) -> set[str]:
    """The names of Cua Driver servers that an agent has of its own. Their tools look just like ours, but
    they go around the gate: another cursor, and none of the rules for your mouse."""
    found = set()
    for name, about in servers.items() if isinstance(servers, dict) else ():
        about = about if isinstance(about, dict) else {}
        args = about.get("args") if isinstance(about.get("args"), list) else []
        if name != SERVER and any(_DRIVER.search(str(x)) for x in (name, about.get("command"), *args)):
            found.add(str(name))
    return found


def driver_path(cfg: dict[str, Any] | None) -> str | None:
    return shutil.which(str(settings(cfg)["command"]))


def gate(cfg: dict[str, Any] | None, *, agent: str, name: str, color: str, mode: str, timeout: float) -> list[str]:
    """The command of the MCP server for one agent. Slashes the same way everywhere, because it ends up in
    JSON, TOML and command lines."""
    s = settings(cfg)
    return [Path(sys.executable).as_posix(), "-m", "heyagent.cursor.gate", f"--agent={agent}", f"--name={name}",
            f"--color={color}", f"--mode={mode or 'ask'}", f"--timeout={timeout:g}", f"--real-mouse={s['real_mouse']}",
            f"--home={paths.config_dir().resolve().as_posix()}", "--",
            Path(driver_path(cfg) or str(s["command"])).as_posix(), *(str(a) for a in s.get("args", []))]


def env(cfg: dict[str, Any] | None) -> dict[str, str]:
    return {str(k): str(v) for k, v in (settings(cfg).get("env") or {}).items()}


def write_mcp_config(command: list[str], environment: dict[str, str], file: Path) -> Path:
    """A Claude Code --mcp-config file with that server (merged with the user's own servers)."""
    server: dict[str, Any] = {"type": "stdio", "command": command[0], "args": command[1:]}
    if environment:
        server["env"] = environment
    text = json.dumps({"mcpServers": {SERVER: server}}, indent=2)
    if not file.exists() or file.read_text(encoding="utf-8") != text:
        file.write_text(text, encoding="utf-8")
    return file


# ------------------------------------------------------------------ classification
def _walk(value: Any):
    if isinstance(value, dict):
        yield value
        for v in value.values():
            yield from _walk(v)
    elif isinstance(value, list):
        for v in value:
            yield from _walk(v)


def on_the_desktop(inp: Any) -> bool:
    """Input at a point of the whole screen instead of in a window. That always moves the real mouse, and
    leaves it there."""
    for d in _walk(inp):
        target = d.get("target")
        if isinstance(target, dict) and str(target.get("kind", "")).lower() == "desktop":
            return True
        if str(d.get("scope", "")).lower() == "desktop":
            return True
    return False


def _takes_over(inp: Any) -> bool:
    """Foreground delivery or desktop-wide input uses the user's real mouse / keyboard."""
    if on_the_desktop(inp):
        return True
    for d in _walk(inp):
        if str(d.get("delivery_mode", "")).lower() == "foreground":
            return True
        if d.get("grant") == "existing-profile" or d.get("foreground_fallback") is True:
            return True
    return False


def _is_read_tool(tool: str) -> bool:
    return tool in _READ_TOOLS or tool.startswith(_READ_PREFIXES)


def _steps(tool: str, inp: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """The individual actions inside one call, as (tool, args) pairs."""
    if tool == "run_steps":
        out = []
        for s in inp.get("steps") or []:
            if not isinstance(s, dict):
                continue
            name = s.get("tool") or s.get("action")
            if name:  # {"tool": ..., "args": {...}}, or the arguments next to the tool
                args = s.get("args") or s.get("arguments") or {k: v for k, v in s.items() if k not in ("tool", "action")}
            else:  # {"click": {...}}
                name, args = next(iter(s.items()), ("", {}))
            out.append((str(name), args if isinstance(args, dict) else {}))
        return out
    if tool == "computer":  # packed tool: {"view": N, "actions": [...]}
        out = []
        for a in inp.get("actions") or []:
            if not isinstance(a, dict):
                continue
            name = a.get("action") or a.get("type") or a.get("tool")
            if not name:
                name = next((k for k in a if k not in ("args", "arguments")), "")
                args = a.get(name) if isinstance(a.get(name), dict) else a
            else:
                args = a.get("args") or a.get("arguments") or a
            out.append((str(name), args if isinstance(args, dict) else {}))
        return out
    if tool in ("browser", "recording"):  # packed: {"action": "<tool>", "arguments": {...}}
        return [(str(inp.get("action") or ""), inp.get("arguments") or {})]
    return [(tool, inp)]


def classify(tool_name: str, tool_input: dict[str, Any] | None) -> str:
    """READ (no question), ACT (ask once, "always" allowed) or TAKEOVER (ask every time). "Approve all" asks about none."""
    tool = tool_name[len(TOOL_PREFIX):] if is_computer_tool(tool_name) else tool_name
    inp = tool_input or {}
    if _takes_over(inp) and not tool.startswith(_READ_PREFIXES):
        return TAKEOVER
    if tool == "apps":
        return ACT if inp.get("launch") else READ
    if tool == "computer":
        return ACT if inp.get("actions") else READ  # {} = screenshot, {"stop": true} = let go
    steps = _steps(tool, inp)
    if tool in ("browser", "recording", "run_steps"):
        return READ if steps and all(_is_read_tool(t) for t, _ in steps) else ACT
    return READ if _is_read_tool(tool) else ACT


# How a script moves your mouse or types with your keyboard.
_BY_SCRIPT = re.compile(r"SetCursorPos|Cursor\]?::Position|mouse_event|keybd_event|SendInput|SendKeys|pyautogui|pynput"
                        r"|pydirectinput|autohotkey|nircmd|xdotool|ydotool|cliclick|robotjs", re.IGNORECASE)


def moves_the_mouse(command: str) -> bool:
    return bool(_BY_SCRIPT.search(command))


def only_looks(tool: str, inp: dict[str, Any] | None) -> bool:
    return classify(TOOL_PREFIX + tool, inp) == READ


def _quote(text: Any, limit: int = 40) -> str:
    s = " ".join(str(text or "").split())
    if len(s) > limit:
        s = s[: limit - 1] + "…"
    return f'"{s}"'


def _phrase(tool: str, args: dict[str, Any]) -> str:
    verb = _VERBS.get(tool, tool.replace("_", " ") if tool else "use the computer")
    if tool in ("type_text", "type", "browser_type", "set_value"):
        text = args.get("text") if args.get("text") is not None else args.get("value")
        return f"{verb} {_quote(text)}" if text is not None else verb
    if tool in ("press_key", "hotkey", "key"):
        keys = args.get("keys") or args.get("key") or args.get("combo") or args.get("text")
        if isinstance(keys, list):
            keys = "+".join(map(str, keys))
        return f"{verb} {keys}" if keys else verb
    if tool == "launch_app":
        app = args.get("name") or args.get("bundle_id") or args.get("aumid") or args.get("path")
        return f"open {app}" if app else "open an app"
    if tool == "browser_navigate" and args.get("url"):
        return f"open {args['url']}"
    if tool == "invoke_menu":
        path = args.get("path") or args.get("menu_path")
        if isinstance(path, list):
            path = " > ".join(map(str, path))
        return f"use the menu {path}" if path else verb
    label = args.get("label") or args.get("name") or args.get("title") or args.get("query")
    if tool in ("click", "left_click", "double_click", "right_click", "browser_click") and label:
        return f"{verb} {_quote(label)}"
    return verb


def _join(parts: list[str]) -> str:
    parts = [p for i, p in enumerate(parts) if p and p not in parts[:i]]
    if len(parts) > 3:
        parts = parts[:3] + [f"{len(parts) - 3} more steps"]
    if len(parts) <= 1:
        return parts[0] if parts else "use your computer"
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def describe(tool_name: str, tool_input: dict[str, Any] | None) -> str:
    """A short spoken request: 'click "Save", type "hello" and press ctrl+s'."""
    tool = tool_name[len(TOOL_PREFIX):] if is_computer_tool(tool_name) else tool_name
    inp = tool_input or {}
    if tool == "apps":
        return f"open {inp['launch']}" if inp.get("launch") else "look at your open apps"
    if tool == "computer" and not inp.get("actions"):
        return "let go of the app" if inp.get("stop") else "look at your screen"
    if classify(tool_name, inp) == READ:
        return "look at your screen"
    request = _join([_phrase(t, a) for t, a in _steps(tool, inp)])
    if classify(tool_name, inp) == TAKEOVER:
        return f"take over your mouse and keyboard for a moment to {request}"
    return request


def activity(tool_name: str, tool_input: dict[str, Any] | None) -> str:
    """TUI activity line, e.g. 'On your screen: click "Save"'."""
    return f"On your screen: {describe(tool_name, tool_input)}"

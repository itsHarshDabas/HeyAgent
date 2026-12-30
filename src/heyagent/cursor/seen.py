"""What the driver told the agent about the windows it read. A click only says where, and this knows what is there."""

from __future__ import annotations

import re
from typing import Any

from heyagent import big, computer

KEEPS = 20_000  # rows, over all windows
_SNAPSHOT = re.compile(r"\bsnapshot_id=(\w+)")
_ROW = re.compile(r'\[(\d+)\] ([\w ]+?) "((?:[^"\\]|\\.)*)"(.*)$', re.MULTILINE)
_PLACE = re.compile(r"@\((-?\d+),(-?\d+)\) (\d+)x(\d+)")
_CLICKS = {"click", "left_click", "double_click", "browser_click"}
_KEYS = {"press_key", "hotkey", "key"}


class _Row:
    def __init__(self, label: str, role: str, app: str, place: tuple[int, ...] | None) -> None:
        self.label, self.role, self.app, self.place = label, role, app, place


class Seen:
    def __init__(self) -> None:
        self._rows: dict[str, _Row] = {}  # by element_token
        self._windows: dict[Any, dict[str, Any]] = {}  # window_id -> app, size and its rows with a place

    def read(self, result: dict[str, Any], part: bool = False) -> None:
        """An answer of the driver, on its way to the agent. `part`: only some rows of the window."""
        text = "\n".join(str(c.get("text") or "") for c in result.get("content") or [] if isinstance(c, dict))
        snapshot = _SNAPSHOT.search(text)
        if not snapshot:
            return
        about = result.get("structuredContent") or {}
        app = str(about.get("app_name") or "")
        rows = []
        for number, role, label, rest in _ROW.findall(text):
            place = _PLACE.search(rest)
            row = _Row(label.replace('\\"', '"'), role, app, tuple(map(int, place.groups())) if place else None)
            rows.append(row)
            self._rows[f"{snapshot[1]}:{number}"] = row
        for old in list(self._rows)[:max(0, len(self._rows) - KEEPS)]:
            del self._rows[old]
        window = about.get("window_id")
        if part and window in self._windows:
            rows += self._windows[window]["rows"][:KEEPS // 10]
        self._windows.pop(window, None)  # so that the last one read comes last
        self._windows[window] = {
            "app": app, "pid": about.get("pid"), "rows": rows,
            "size": (about.get("screenshot_width"), about.get("screenshot_height"))}

    def _window(self, args: dict[str, Any]) -> dict[str, Any]:
        if args.get("window_id") in self._windows:
            return self._windows[args["window_id"]]
        return next((w for w in reversed(self._windows.values()) if w["pid"] == args.get("pid")), {})

    def _at(self, args: dict[str, Any]) -> list[_Row]:
        """What has a name at this point of the window's picture, from small to large: the text on a button can
        be a row of its own."""
        window, x, y = self._window(args), args.get("x"), args.get("y")
        if not window or not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
            return []
        space, (width, height) = args.get("coordinate_space"), window["size"]
        if isinstance(space, dict) and space.get("width") and space.get("height") and width and height:
            x, y = x * width / space["width"], y * height / space["height"]
        there = [r for r in window["rows"] if r.place and r.label
                 and abs(x - r.place[0]) <= r.place[2] / 2 and abs(y - r.place[1]) <= r.place[3] / 2]
        return sorted(there, key=lambda r: r.place[2] * r.place[3])

    def big(self, tool: str, inp: dict[str, Any]) -> big.Big | None:
        """What this call does that you are asked about with "Approve all"."""
        if any(d.get("grant") == "existing-profile" for d in computer._walk(inp)):
            return "browser", "use the browser you are signed in to"
        for step, args in computer._steps(tool, inp):
            args = {**{k: inp[k] for k in ("pid", "window_id") if k in inp}, **args}
            app = self._window(args).get("app", "")
            found = None
            if step == "invoke_menu" and isinstance(args.get("path"), list) and args["path"]:
                found = big.press(str(args["path"][-1]), "menu item", app)
            elif step in _KEYS:
                found = big.keys(args, app)
            pressed = str(args.get("key") or "").lower() in ("enter", "return", "space")
            if step in _CLICKS and args.get("button", "left") == "left" or step in _KEYS and pressed:
                row = self._rows.get(str(args.get("element_token")))
                rows = [row] if row else self._at(args) if step in _CLICKS else []
                found = found or next(filter(None, (big.press(r.label, r.role, r.app) for r in rows)), None)
            if found:
                return found
        return None

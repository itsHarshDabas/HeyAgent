"""Adding our other tools, in the terminal UI."""

from __future__ import annotations

from typing import Any

from rich.console import Group
from rich.padding import Padding
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from heyagent.tui_widgets import AMBER, FAINT, GREEN, LINE, MUTED, PANEL, PANEL_2, RED, TEXT


class PluginScreen(ModalScreen[None]):
    """The list of plugins. It stays open while one installs, and shows how that goes."""

    BINDINGS = [Binding("escape,f5", "close", "Close"), Binding("u", "do('install')", "Update"),
                Binding("x", "do('remove')", "Remove")]
    DEFAULT_CSS = f"""
    PluginScreen {{ align: center middle; }}
    #plugin-box {{ width: 78; max-width: 96%; height: auto; max-height: 92%; background: {PANEL};
                  padding: 1 1 0 1; border-title-style: bold; }}
    #plugin-list {{ height: auto; max-height: 18; background: {PANEL}; border: none; padding: 0 1;
                   scrollbar-size-vertical: 1; scrollbar-color: {LINE}; scrollbar-background: {PANEL}; }}
    #plugin-list:focus {{ background-tint: {PANEL} 0%; }}
    #plugin-list > .option-list--option-highlighted, #plugin-list:focus > .option-list--option-highlighted {{
        background: {PANEL_2}; color: {TEXT}; text-style: none; }}
    #plugin-hint {{ height: auto; padding: 0 2; color: {MUTED}; }}
    """

    def __init__(self, color: str) -> None:
        super().__init__()
        self.color = color
        self.plugins: list[dict[str, Any]] = []

    def compose(self) -> ComposeResult:
        with Vertical(id="plugin-box"):
            yield OptionList(id="plugin-list")
            yield Static(Text("Looking…", style=MUTED), id="plugin-hint")

    def on_mount(self) -> None:
        box = self.query_one("#plugin-box")
        box.styles.border = ("round", self.color)
        box.styles.border_title_color = self.color
        box.border_title = "Add a plugin"
        self.query_one("#plugin-list", OptionList).focus()

    def show(self, ev: dict[str, Any]) -> None:
        self.plugins = list(ev.get("plugins") or [])
        listing = self.query_one("#plugin-list", OptionList)
        at = listing.highlighted or 0
        listing.clear_options()
        listing.add_options([Option(self._line(p), id=p["id"]) for p in self.plugins])
        if self.plugins:
            listing.highlighted = min(at, len(self.plugins) - 1)
        self._hint()

    def _line(self, p: dict[str, Any]) -> Group:
        state = p["state"]
        word, color = {"available": ("not installed", MUTED), "soon": ("coming soon", FAINT),
                       "installed": (f"installed {p.get('version') or ''}".strip(), GREEN)}.get(state, (f"{state}…", AMBER))
        t = Text("● " if state == "installed" else "  ", style=f"bold {GREEN}")
        t.append(p["label"], style=f"bold {FAINT if state == 'soon' else TEXT}").append(f"  {word}", style=color)
        lines = [t, Padding(Text(p["about"], style=MUTED), (0, 0, 0, 2))]
        if state == "installed" and p.get("command"):
            how = Text("Run ", style=MUTED).append(p["command"], style=TEXT)
            how.append(f", then {p['first'][:1].lower()}{p['first'][1:]}" if p.get("first") else "")
            lines.append(Padding(how, (0, 0, 0, 2)))
        if p.get("error"):
            lines.append(Padding(Text(p["error"], style=RED), (0, 0, 0, 2)))
        return Group(*lines, "")

    def _current(self) -> dict[str, Any] | None:
        at = self.query_one("#plugin-list", OptionList).highlighted
        return self.plugins[at] if at is not None and at < len(self.plugins) else None

    @on(OptionList.OptionHighlighted, "#plugin-list")
    def _hint(self) -> None:
        p = self._current() or {}
        keys = {"available": [("enter", "install")], "installed": [("enter", "open")]}.get(p.get("state", ""), [])
        if p.get("ours") and p.get("state") == "installed":
            keys += [("U", "update"), ("X", "remove")]
        hint = Text()
        for key, what in (*keys, ("esc", "close")):
            hint.append(f" {key} ", style=f"bold {TEXT} on {LINE}").append(f" {what}   ", style=MUTED)
        self.query_one("#plugin-hint", Static).update(hint)

    @on(OptionList.OptionSelected, "#plugin-list")
    def _picked(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        state = (self._current() or {}).get("state")
        if state in ("available", "installed"):
            self._send("install" if state == "available" else "open")

    def action_do(self, what: str) -> None:
        p = self._current()
        if p and p["state"] == "installed" and p.get("ours"):
            self._send(what)

    def _send(self, what: str) -> None:
        self.app.send({"cmd": "plugin", "do": what, "id": self._current()["id"]})  # type: ignore[attr-defined,index]

    def action_close(self) -> None:
        self.dismiss(None)

    def on_click(self, event: events.Click) -> None:
        if event.widget is self:
            self.dismiss(None)

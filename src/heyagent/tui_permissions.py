"""What the selected agent may do, in the terminal UI."""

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

from heyagent.permissions import APPROVE_ALL
from heyagent.tui_widgets import AMBER, FAINT, LINE, MUTED, PANEL, PANEL_2, TEXT


class PermissionScreen(ModalScreen[None]):
    """Ask for approval, read-only or approve all. What the agent can't do is there too, with the reason."""

    BINDINGS = [Binding("escape,f4", "close", "Close")]
    DEFAULT_CSS = f"""
    PermissionScreen {{ align: center middle; }}
    #permission-box {{ width: 72; max-width: 96%; height: auto; max-height: 92%; background: {PANEL};
                      padding: 1 1 0 1; border-title-style: bold; }}
    #permission-list {{ height: auto; max-height: 18; background: {PANEL}; border: none; padding: 0 1;
                       scrollbar-size-vertical: 1; scrollbar-color: {LINE}; scrollbar-background: {PANEL}; }}
    #permission-list:focus {{ background-tint: {PANEL} 0%; }}
    #permission-list > .option-list--option-highlighted, #permission-list:focus > .option-list--option-highlighted {{
        background: {PANEL_2}; color: {TEXT}; text-style: none; }}
    #permission-list > .option-list--option-disabled {{ color: {MUTED}; }}
    #permission-hint {{ height: auto; margin: 1 0 0 0; padding: 0 2; color: {MUTED}; }}
    """

    def __init__(self, info: dict[str, Any], color: str) -> None:
        super().__init__()
        self.agent, self.label, self.color = info["name"], info.get("label") or info["name"], color
        self.current = info.get("permission")
        self.modes: list[dict[str, Any]] = list(info.get("permissions") or [])

    def compose(self) -> ComposeResult:
        with Vertical(id="permission-box"):
            yield OptionList(*(Option(self._line(m), id=f"p:{m['id']}", disabled=not m["available"])
                               for m in self.modes), id="permission-list")
            hint = Text()
            for key, what in (("enter", "use this"), ("esc", "close")):
                hint.append(f" {key} ", style=f"bold {TEXT} on {LINE}").append(f" {what}   ", style=MUTED)
            yield Static(hint, id="permission-hint")

    def on_mount(self) -> None:
        box = self.query_one("#permission-box")
        box.styles.border = ("round", self.color)
        box.styles.border_title_color = self.color
        box.border_title = f"What {self.label} may do"
        listing = self.query_one("#permission-list", OptionList)
        listing.highlighted = next((i for i, m in enumerate(self.modes) if m["available"] and m["id"] == self.current),
                                   next((i for i, m in enumerate(self.modes) if m["available"]), None))
        listing.focus()

    def _line(self, m: dict[str, Any]) -> Group:
        used = m["id"] == self.current
        color = FAINT if not m["available"] else AMBER if m["id"] == APPROVE_ALL else self.color if used else TEXT
        t = Text("● " if used else "  ", style=f"bold {self.color}")
        t.append(m["label"], style=f"bold {color}")
        if not m["available"]:
            t.append("  not possible", style=FAINT)
        return Group(t, Padding(Text(m["about"], style=MUTED), (0, 0, 0, 2)))

    @on(OptionList.OptionSelected, "#permission-list")
    def _picked(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        mode = (event.option.id or "p:")[2:]
        if mode != self.current:
            self.app.send({"cmd": "set_permission", "agent": self.agent, "mode": mode})  # type: ignore[attr-defined]
        self.dismiss(None)

    def action_close(self) -> None:
        self.dismiss(None)

    def on_click(self, event: events.Click) -> None:
        if event.widget is self:
            self.dismiss(None)

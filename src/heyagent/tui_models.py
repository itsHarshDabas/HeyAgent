"""The list of models in the terminal UI."""

from __future__ import annotations

from typing import Any

from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from heyagent.models import LOCAL_LABELS, clean_id
from heyagent.tui_widgets import BG, FAINT, LINE, MUTED, PANEL, PANEL_2, TEXT


class ModelScreen(ModalScreen[None]):
    """Pick a model for an agent: type to search, or type any name the agent knows."""

    BINDINGS = [
        Binding("escape", "close", "Close"),
        Binding("down", "move(1)", "Down", show=False, priority=True),
        Binding("up", "move(-1)", "Up", show=False, priority=True),
        Binding("pagedown", "move(10)", "Down", show=False, priority=True),
        Binding("pageup", "move(-10)", "Up", show=False, priority=True),
        Binding("ctrl+r", "reload", "Look again", show=False, priority=True),
    ]
    DEFAULT_CSS = f"""
    ModelScreen {{ align: center middle; }}
    #model-box {{ width: 82; max-width: 96%; height: auto; max-height: 92%; background: {PANEL}; padding: 1 1 0 1;
                 border-title-style: bold; border-subtitle-color: {MUTED}; }}
    #model-search {{ height: 3; margin: 0 1; padding: 0 1; border: round {LINE}; background: {BG}; color: {TEXT};
                    background-tint: {BG} 0%; }}
    #model-search > .input--placeholder {{ color: {FAINT}; }}
    #model-list {{ height: auto; max-height: 18; background: {PANEL}; border: none; padding: 0 1;
                  scrollbar-size-vertical: 1; scrollbar-color: {LINE}; scrollbar-background: {PANEL}; }}
    #model-list > .option-list--option-highlighted, #model-list:focus > .option-list--option-highlighted {{
        background: {PANEL_2}; color: {TEXT}; text-style: none; }}
    #model-list > .option-list--option-disabled {{ color: {MUTED}; }}
    #model-note, #model-hint {{ height: auto; margin: 1 0 0 0; padding: 0 2; color: {MUTED}; }}
    """

    def __init__(self, agent: str, label: str, current: str, color: str) -> None:
        super().__init__()
        self.agent, self.label, self.current, self.color = agent, label, current, color
        self.models: list[dict[str, Any]] = []
        self.local_servers: list[str] = []
        self.loading_models = True

    def compose(self) -> ComposeResult:
        with Vertical(id="model-box"):
            yield Input(placeholder="Search, or type the name of a model", id="model-search")
            yield OptionList(id="model-list")
            yield Static(id="model-note")
            hint = Text()
            for key, what in (("enter", "use this model"), ("^R", "look again"), ("esc", "close")):
                hint.append(f" {key} ", style=f"bold {TEXT} on {LINE}").append(f" {what}   ", style=MUTED)
            yield Static(hint, id="model-hint")

    def on_mount(self) -> None:
        box = self.query_one("#model-box")
        box.styles.border = ("round", self.color)
        box.styles.border_title_color = self.color
        box.border_title = f"A model for {self.label}"
        self.query_one("#model-list").can_focus = False  # the search box keeps the keys
        self.query_one("#model-search", Input).focus()
        self._fill()

    # ------------------------------------------------------------- the list
    def show(self, ev: dict[str, Any]) -> None:
        """The answer of the daemon. It can come in two parts: local models first."""
        self.models = list(ev.get("models") or [])
        self.local_servers = list(ev.get("local_servers") or [])
        self.loading_models = bool(ev.get("loading"))
        self.current = str(ev.get("model") or "")
        self._fill()

    def _rows(self) -> list[tuple[str, dict[str, Any]]]:
        """(heading, model) for everything that fits the search."""
        words = self.query_one("#model-search", Input).value.lower().split()
        rows = [("", {"id": "", "label": "Default", "about": f"{self.label} decides"})]
        rows += [(m.get("group") or self.label, m) for m in self.models]
        return [(g, m) for g, m in rows if all(w in f"{m['id']} {m['label']} {g}".lower() for w in words)]

    def _fill(self) -> None:
        listing = self.query_one("#model-list", OptionList)
        before = self._chosen()
        options: list[Option] = []
        heading, places = "", {}
        found = self._rows()
        for group, m in found:
            if group and group != heading:
                heading = group
                options.append(Option(Text(group, style=f"bold {MUTED}"), disabled=True))
            places[m["id"]] = len(options)
            options.append(Option(self._line(m), id=f"m:{m['id']}"))
        typed = self.query_one("#model-search", Input).value.strip()
        if typed and not any(m["id"] == typed for _, m in found):
            try:
                clean_id(typed)
                places[typed] = len(options)
                options.append(Option(Text.assemble(("  Use ", MUTED), (f"“{typed}”", f"bold {TEXT}"),
                                                    (" as it is", MUTED)), id=f"m:{typed}"))
            except ValueError:
                pass
        listing.clear_options()
        listing.add_options(options)
        if places:
            first = next(iter(places.values()))
            wanted = first if typed else places.get(before if before is not None else self.current, first)
            listing.highlighted = places.get(before, wanted) if before else wanted
        self.query_one("#model-note", Static).update(self._note())
        self.query_one("#model-box").border_subtitle = f"{len(self.models)} models" if self.models else ""

    def _line(self, m: dict[str, Any]) -> Text:
        used = m["id"] == self.current
        t = Text(no_wrap=True, overflow="ellipsis")
        t.append("● " if used else "  ", style=f"bold {self.color}")
        t.append(m["label"], style=f"bold {self.color if used else TEXT}")
        if m.get("about"):
            t.append(f"  {m['about']}", style=MUTED)
        return t

    def _note(self) -> str:
        if self.loading_models:
            return f"Asking {self.label} which models it has…"
        there = {m["id"].partition(":")[0] for m in self.models}
        off = [LOCAL_LABELS[s] for s in self.local_servers if s not in there and s in LOCAL_LABELS]
        if not self.local_servers:
            return f"{self.label} can't run on Ollama or LM Studio."
        return f"To use a local model, start {' or '.join(off)} and press Ctrl+R." if len(off) == len(
            self.local_servers) else "A local model needs a large context window (64k is a good start)."

    def _chosen(self) -> str | None:
        listing = self.query_one("#model-list", OptionList)
        if listing.highlighted is None or listing.highlighted >= listing.option_count:
            return None
        oid = listing.get_option_at_index(listing.highlighted).id
        return oid[2:] if oid else None

    # ------------------------------------------------------------- keys
    @on(Input.Changed, "#model-search")
    def _searched(self) -> None:
        self._fill()

    @on(Input.Submitted, "#model-search")
    def _entered(self, event: Input.Submitted) -> None:
        event.stop()
        self._use(self._chosen())

    @on(OptionList.OptionSelected, "#model-list")
    def _clicked(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self._use((event.option.id or "")[2:] if event.option.id else None)

    def _use(self, model: str | None) -> None:
        if model is None:
            return
        if model != self.current:
            self.app.send({"cmd": "set_model", "agent": self.agent, "model": model})  # type: ignore[attr-defined]
        self.dismiss(None)

    def action_move(self, step: int) -> None:
        listing = self.query_one("#model-list", OptionList)
        for _ in range(abs(step)):
            (listing.action_cursor_down if step > 0 else listing.action_cursor_up)()

    def action_reload(self) -> None:
        self.loading_models = True
        self._fill()
        self.app.send({"cmd": "models", "agent": self.agent, "refresh": True})  # type: ignore[attr-defined]

    def action_close(self) -> None:
        self.dismiss(None)

    def on_click(self, event: events.Click) -> None:
        if event.widget is self:
            self.dismiss(None)

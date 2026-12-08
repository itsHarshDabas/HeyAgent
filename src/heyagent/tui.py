"""Interactive TUI. It attaches to the background daemon, so closing it never stops listening."""

from __future__ import annotations

import math
import random
import threading
import time
from typing import Any

from rich.align import Align
from rich.panel import Panel
from rich.rule import Rule
from rich.text import Text
from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.css.query import NoMatches
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Footer, Input, Label, ListItem, ListView, RichLog, Static

from heyagent.agents.activity import as_request
from heyagent.control import ControlClient, daemon_running

# --------------------------------------------------------------------------- palette
BG = "#0b0e14"
PANEL = "#11151f"
PANEL_2 = "#161b27"
MUTED = "#6b7280"
TEXT = "#e5e7eb"
USER = "#94a3b8"
AMBER = "#fbbf24"

TYPE_COLORS = {
    "claude-code": "#e07a5f",
    "anthropic": "#e07a5f",
    "codex": "#10b981",
    "gemini": "#4f8df7",
    "opencode": "#f5b83d",
    "cline": "#a78bfa",
}
FALLBACK = ["#f472b6", "#22d3ee", "#fb923c", "#84cc16", "#e879f9"]

TYPE_ICONS = {"claude-code": "◉", "anthropic": "◉", "codex": "◎", "gemini": "◈", "opencode": "■", "cline": "◆"}

STATE_LABEL = {
    "idle": "SLEEPING",
    "listening": "LISTENING",
    "hearing": "HEARING YOU",
    "thinking": "THINKING",
    "speaking": "SPEAKING",
    "approval": "NEEDS YOUR OK",
    "muted": "MUTED",
    "offline": "OFFLINE",
}

# A tiny block font for the logo.
FONT = {
    "H": ["█ █", "█▀█", "▀ ▀"],
    "E": ["█▀▀", "█▀▀", "▀▀▀"],
    "Y": ["█ █", "▀▄▀", " ▀ "],
    "A": ["█▀█", "█▀█", "▀ ▀"],
    "G": ["█▀▀", "█ ▄", "▀▀▀"],
    "N": ["█▄ █", "█ ▀█", "▀  ▀"],
    "T": ["▀█▀", " █ ", " ▀ "],
    " ": [" ", " ", " "],
}


def hex_to_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def rgb_to_hex(r: float, g: float, b: float) -> str:
    return "#{:02x}{:02x}{:02x}".format(*(max(0, min(255, int(v))) for v in (r, g, b)))


def mix(a: str, b: str, t: float) -> str:
    ra, ga, ba = hex_to_rgb(a)
    rb, gb, bb = hex_to_rgb(b)
    return rgb_to_hex(ra + (rb - ra) * t, ga + (gb - ga) * t, ba + (bb - ba) * t)


def shift(color: str, degrees: float) -> str:
    """Rotate hue, for two-tone gradients."""
    import colorsys

    r, g, b = (v / 255 for v in hex_to_rgb(color))
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    r, g, b = colorsys.hls_to_rgb((h + degrees / 360) % 1, min(0.85, l * 1.1), s)
    return rgb_to_hex(r * 255, g * 255, b * 255)


def logo(color: str) -> Text:
    word = "HEY AGENT"
    rows = ["", "", ""]
    for ch in word:
        glyph = FONT.get(ch, FONT[" "])
        for i in range(3):
            rows[i] += glyph[i] + " "
    width = len(rows[0])
    t = Text()
    end = shift(color, 45)
    for i, row in enumerate(rows):
        for x, ch in enumerate(row):
            t.append(ch, style=f"bold {mix(color, end, x / max(1, width - 1))}")
        if i < 2:
            t.append("\n")
    return t


def agent_color(info: dict[str, Any], index: int = 0) -> str:
    return info.get("color") or TYPE_COLORS.get(info.get("type", ""), FALLBACK[index % len(FALLBACK)])


# --------------------------------------------------------------------------- widgets
class Visualizer(Widget):
    """Animated, mirrored audio bars that react to state, mic level and the active agent's color."""

    DEFAULT_CSS = "Visualizer { height: 9; }"

    def __init__(self, **kw: Any) -> None:
        super().__init__(**kw)
        self.state = "idle"
        self.color = "#7c8aa5"
        self.level = 0.0
        self._level_target = 0.0
        self._phase = random.random() * 10
        self._t0 = time.monotonic()
        self._bars: list[float] = []

    def on_mount(self) -> None:
        self.set_interval(1 / 24, self._tick)

    def set_level(self, value: float) -> None:
        self._level_target = min(1.0, value / 0.06)

    def _tick(self) -> None:
        self.level += (self._level_target - self.level) * 0.35
        self._level_target *= 0.9
        self.refresh()

    def _amplitude(self, x: float, n: int, t: float) -> float:
        center = 1 - abs((x / max(1, n - 1)) * 2 - 1)  # 0 at edges, 1 in the middle
        env = 0.35 + 0.65 * center ** 1.4
        s = self.state
        if s in ("idle", "offline", "muted"):
            return 0.05 + 0.05 * (0.5 + 0.5 * math.sin(t * 1.3 + x * 0.25)) * env
        if s in ("listening", "hearing", "approval"):
            wobble = 0.5 + 0.5 * math.sin(t * 9 + x * 0.8) * math.sin(t * 4.3 + x * 0.31)
            base = 0.10 + 0.06 * math.sin(t * 2 + x * 0.4)
            return base + self.level * (0.55 + 0.45 * wobble) * env
        if s == "thinking":
            pos = (math.sin(t * 1.8) * 0.5 + 0.5) * (n - 1)
            pos2 = (math.sin(t * 1.8 + math.pi) * 0.5 + 0.5) * (n - 1)
            w = max(2.0, n / 12)
            p = math.exp(-((x - pos) ** 2) / (2 * w * w)) + 0.6 * math.exp(-((x - pos2) ** 2) / (2 * w * w))
            return 0.08 + 0.85 * p
        if s == "speaking":
            v = abs(math.sin(t * 7.1 + x * 0.9) * 0.7 + math.sin(t * 2.9 + x * 0.37) * 0.5
                    + math.sin(t * 11 + x * 1.7) * 0.3)
            syll = 0.6 + 0.4 * math.sin(t * 5.3) ** 2
            return (0.22 + 0.78 * min(1.0, v / 1.1) * syll) * env
        return 0.05

    def render(self) -> Text:
        w, h = max(10, self.size.width), max(3, self.size.height)
        t = time.monotonic() - self._t0 + self._phase
        top_rows = h // 2 + 1
        bottom_rows = h - top_rows
        n = w // 2
        heights = [min(1.0, max(0.0, self._amplitude(i, n, t))) for i in range(n)]
        eighths = " ▁▂▃▄▅▆▇█"
        end = shift(self.color, 50)
        lines: list[Text] = []
        for row in range(top_rows):  # row 0 is the top line
            line = Text()
            level_from_center = top_rows - 1 - row
            for i, a in enumerate(heights):
                fill = a * top_rows * 8 - level_from_center * 8
                ch = eighths[int(max(0, min(8, fill)))]
                bright = 0.55 + 0.45 * (level_from_center / max(1, top_rows - 1))
                col = mix(BG, mix(self.color, end, i / max(1, n - 1)), bright if ch != " " else 0)
                line.append(ch + " ", style=col)
            lines.append(line)
        for row in range(bottom_rows):  # mirrored reflection, dimmer
            line = Text()
            for i, a in enumerate(heights):
                fill = a * top_rows * 8 - (row + 1) * 8
                ch = "█" if fill >= 8 else ("▀" if fill > 2 else " ")
                fade = 0.35 * (1 - row / max(1, bottom_rows))
                col = mix(BG, mix(self.color, end, i / max(1, n - 1)), fade)
                line.append(ch + " ", style=col)
            lines.append(line)
        out = Text("\n").join(lines)
        return out


class AgentCard(Static):
    """A card per agent: color, wake phrase, voice, session and live status."""

    DEFAULT_CSS = """
    AgentCard {
        height: auto; margin: 0 0 1 0; padding: 0 1;
        background: #11151f; border: round #2a3142;
    }
    AgentCard:hover { background: #161b27; }
    """

    def __init__(self, info: dict[str, Any], index: int) -> None:
        super().__init__()
        self.info = info
        self.index = index
        self.agent_name = info["name"]
        self.selected = False
        self.live_state: str | None = None
        self.pulse = 0.0

    @property
    def color(self) -> str:
        return agent_color(self.info, self.index)

    def on_mount(self) -> None:
        self._restyle()
        self.set_interval(1 / 8, self._animate)

    def _animate(self) -> None:
        if self.live_state:
            self.pulse += 0.6
            self._restyle()

    def set_info(self, info: dict[str, Any]) -> None:
        self.info = info
        self._restyle()

    def set_selected(self, selected: bool) -> None:
        self.selected = selected
        self._restyle()

    def set_live(self, state: str | None) -> None:
        self.live_state = state
        self._restyle()

    def _restyle(self) -> None:
        c = self.color
        i = self.info
        available = i.get("available", True)
        if self.live_state:
            glow = 0.55 + 0.45 * math.sin(self.pulse)
            self.styles.border = ("heavy", mix(PANEL, c, glow))
            self.styles.background = mix(PANEL, c, 0.10)
        elif self.selected:
            self.styles.border = ("round", c)
            self.styles.background = mix(PANEL, c, 0.06)
        else:
            self.styles.border = ("round", "#252b3a")
            self.styles.background = PANEL
        icon = TYPE_ICONS.get(i.get("type", ""), "●")
        self.border_title = f"[b {c}] {icon} {i['label']} [/]"
        if self.live_state:
            self.border_subtitle = f"[b {c}]● LIVE · {STATE_LABEL.get(self.live_state, self.live_state).lower()}[/]"
        elif not available:
            self.border_subtitle = "[#ef4444]not installed[/]"
        elif self.selected:
            self.border_subtitle = f"[{c}]selected[/]"
        else:
            self.border_subtitle = ""
        turns = (i.get("session") or {}).get("turns", 0)
        sid = (i.get("session") or {}).get("session_id") or ""
        dim = MUTED if available else "#4b5563"
        wake = (i.get("wake_words") or [i["name"]])[0]
        body = Text()
        body.append("“hey ", style=dim)
        body.append(wake, style=f"bold {c if available else dim}")
        body.append("”\n", style=dim)
        body.append("voice ", style=dim)
        body.append(f"{i.get('voice') or 'default'}", style=TEXT if available else dim)
        body.append(" · ", style=dim)
        body.append(f"{turns}", style=f"bold {c}" if available else dim)
        body.append(f" turn{'s' if turns != 1 else ''}", style=dim)
        if sid:
            body.append(f"\n  {sid[:18]}…" if len(sid) > 18 else f"\n  {sid}", style="#4b5563")
        self.update(body)

    def on_click(self) -> None:
        self.app.select_agent(self.agent_name)  # type: ignore[attr-defined]


class VoiceItem(ListItem):
    def __init__(self, voice_id: str, desc: str, current: bool, color: str) -> None:
        super().__init__()
        self.voice_id = voice_id
        self.desc = desc
        self.current = current
        self.color = color

    def compose(self) -> ComposeResult:
        accent = {"a": "US", "b": "UK"}.get(self.voice_id[:1], "··")
        name = self.voice_id.split("_")[-1].title()
        t = Text()
        t.append(" ▸ ", style=f"bold {self.color}")
        t.append(f"{name:<10}", style=f"bold {TEXT}")
        t.append(f" {accent} ", style=f"{BG} on {MUTED}")
        t.append(f"  {self.desc}", style=MUTED)
        if self.current:
            t.append("  ✓ current", style=f"bold {self.color}")
        yield Label(t)


class VoiceScreen(ModalScreen[None]):
    BINDINGS = [
        Binding("escape", "dismiss_screen", "Close"),
        Binding("enter", "preview", "Preview", priority=True),
        Binding("s", "set_voice", "Use this voice"),
    ]
    DEFAULT_CSS = """
    VoiceScreen { align: center middle; background: #05070bcc; }
    #voice-box { width: 78; height: 28; border: round $accent; background: #11151f; padding: 1 2; }
    #voice-title { height: 3; }
    #voice-list { height: 1fr; background: #11151f; }
    #voice-list > ListItem { padding: 0 0; background: #11151f; }
    #voice-list > ListItem.-highlight { background: #1f2636; }
    #voice-hint { height: 1; color: #6b7280; }
    """

    def __init__(self, voices: dict[str, str], agent: str, label: str, current: str | None, color: str) -> None:
        super().__init__()
        self.voices = voices
        self.agent = agent
        self.label = label
        self.current = current
        self.color = color

    def compose(self) -> ComposeResult:
        with Vertical(id="voice-box"):
            title = Text()
            title.append("Pick a voice for ", style=TEXT)
            title.append(self.label, style=f"bold {self.color}")
            title.append("\nLocal Kokoro voices, free and offline.", style=MUTED)
            yield Static(title, id="voice-title")
            yield ListView(
                *[VoiceItem(v, d, v == self.current, self.color) for v, d in self.voices.items()], id="voice-list"
            )
            yield Static("↑↓ browse   ⏎ preview   s use this voice   esc close", id="voice-hint")

    def on_mount(self) -> None:
        self.query_one("#voice-box").styles.border = ("round", self.color)
        lv = self.query_one("#voice-list", ListView)
        for i, v in enumerate(self.voices):
            if v == self.current:
                lv.index = i
        lv.focus()

    def _selected(self) -> str | None:
        item = self.query_one("#voice-list", ListView).highlighted_child
        return getattr(item, "voice_id", None) if item else None

    def action_preview(self) -> None:
        vid = self._selected()
        if vid:
            self.app.send({"cmd": "preview_voice", "agent": self.agent, "voice": vid,  # type: ignore[attr-defined]
                           "text": f"Hi, I'm {vid.split('_')[-1].title()}. This is how I'd sound on your calls."})

    def action_set_voice(self) -> None:
        vid = self._selected()
        if vid:
            self.app.send({"cmd": "set_voice", "agent": self.agent, "voice": vid})  # type: ignore[attr-defined]
            self.app.notify(f"{self.label} now speaks as {vid.split('_')[-1].title()}", title="Voice saved")
            self.dismiss(None)

    def action_dismiss_screen(self) -> None:
        self.dismiss(None)


class ApprovalScreen(ModalScreen[None]):
    """'Claude wants to run npm test' with Allow / Always / Deny. Saying yes or no works too."""

    BINDINGS = [
        Binding("y", "decide('allow')", "Allow"),
        Binding("a", "decide('always')", "Always this call"),
        Binding("n", "decide('deny')", "Deny"),
        Binding("escape", "decide('deny')", "Deny", show=False),
    ]
    DEFAULT_CSS = """
    ApprovalScreen { align: center middle; background: #05070bb0; }
    #approval-box { width: 76; height: auto; border: heavy #fbbf24; background: #11151f; padding: 1 2; }
    #approval-detail { margin: 1 0; }
    #approval-keys { height: 1; margin-top: 1; }
    """

    def __init__(self, req: dict[str, Any], color: str) -> None:
        super().__init__()
        self.req = req
        self.color = color

    def compose(self) -> ComposeResult:
        with Vertical(id="approval-box"):
            head = Text()
            head.append("◉ ", style=f"bold {self.color}")
            head.append(self.req.get("label") or self.req.get("agent", "agent"), style=f"bold {self.color}")
            head.append(" wants to\n", style=TEXT)
            head.append(as_request(str(self.req.get("summary", ""))), style=f"bold {TEXT}")
            yield Static(head)
            detail = str(self.req.get("detail") or "")
            if detail:
                yield Static(Panel(Text(detail, style="#e2e8f0"), title=Text(self.req.get("tool", ""), style=MUTED),
                                   title_align="left", border_style="#334155", style="on #0b0e14"),
                             id="approval-detail")
            keys = Text()
            for key, label, col in (("Y", "Allow", "#22c55e"), ("A", "Always this call", AMBER), ("N", "Deny", "#ef4444")):
                keys.append(f" {key} ", style=f"bold {BG} on {col}")
                keys.append(f" {label}    ", style=TEXT)
            yield Static(keys, id="approval-keys")
            yield Static(Text("…or just say “yes”, “no” or “yes, always”.", style=f"italic {MUTED}"))

    def on_mount(self) -> None:
        self.query_one("#approval-box").styles.border = ("heavy", AMBER)

    def action_decide(self, decision: str) -> None:
        self.app.send({"cmd": "approval_decide", "id": self.req.get("id"), "decision": decision})  # type: ignore[attr-defined]
        self.app.close_approval(self)  # type: ignore[attr-defined]


# --------------------------------------------------------------------------- app
class HeyAgentApp(App):
    TITLE = "HeyAgent"
    CSS = f"""
    Screen {{ background: {BG}; }}
    #top {{ height: 5; padding: 1 2 0 2; background: {BG}; }}
    #logo {{ width: auto; }}
    #top-info {{ width: 1fr; content-align: right middle; color: {MUTED}; padding-top: 1; }}
    #body {{ height: 1fr; padding: 0 1; }}
    #side {{ width: 36; padding: 0 1 0 0; }}
    #side-title {{ height: 1; color: {MUTED}; padding: 0 1; }}
    #cards {{ height: 1fr; scrollbar-size-vertical: 1; }}
    #hints {{ height: auto; padding: 0 1; color: {MUTED}; }}
    #main {{ width: 1fr; }}
    #stage {{ height: 15; border: round #252b3a; background: {PANEL}; padding: 0 1; }}
    #activity {{ height: 1; content-align: center middle; }}
    #stage-label {{ height: 1; content-align: center middle; }}
    #viz {{ height: 9; }}
    #caption {{ height: 2; content-align: center middle; color: {TEXT}; }}
    #log {{ height: 1fr; border: round #252b3a; background: {PANEL}; padding: 0 1;
            scrollbar-size-vertical: 1; margin-top: 1; }}
    #input {{ margin-top: 1; border: round #252b3a; background: {PANEL}; }}
    #input:focus {{ border: round #4f8df7; }}
    #statusbar {{ height: 1; padding: 0 2; background: #0f131c; }}
    Footer {{ background: #0f131c; }}
    """
    BINDINGS = [
        Binding("ctrl+t", "talk", "Talk"),
        Binding("escape", "stop_speaking", "Interrupt"),
        Binding("ctrl+e", "hangup", "End call"),
        Binding("ctrl+up", "prev_agent", "Prev agent", show=False),
        Binding("ctrl+down", "next_agent", "Next agent", show=False),
        Binding("ctrl+o", "voices", "Voices"),
        Binding("ctrl+n", "new_session", "New session"),
        Binding("f2", "mute", "Mute"),
        Binding("ctrl+x", "shutdown", "Stop daemon", show=False),
        Binding("ctrl+q", "quit", "Close"),
    ]

    def __init__(self, client: ControlClient) -> None:
        super().__init__()
        self.client = client
        self.snapshot: dict[str, Any] = client.hello
        self.agents: list[dict[str, Any]] = list(client.hello.get("agents", []))
        self.selected: str = client.hello.get("selected") or (self.agents[0]["name"] if self.agents else "")
        self.state = client.hello.get("state", "idle")
        self.active: str | None = client.hello.get("active")
        self.muted = bool(client.hello.get("muted"))
        self.connected = True
        self.level = 0.0
        self.caption = ""
        self.thinking_since: float | None = None
        self.hearing = False
        self.activity = ""
        self.approval: ApprovalScreen | None = None
        self._last_error = ""
        self._last_error_t = 0.0

    # ------------------------------------------------------------- layout
    def compose(self) -> ComposeResult:
        with Horizontal(id="top"):
            yield Static(id="logo")
            yield Static(id="top-info")
        with Horizontal(id="body"):
            with Vertical(id="side"):
                yield Static("AGENTS", id="side-title")
                with VerticalScroll(id="cards"):
                    for i, a in enumerate(self.agents):
                        yield AgentCard(a, i)
                yield Static(id="hints")
            with Vertical(id="main"):
                with Vertical(id="stage"):
                    yield Static(id="stage-label")
                    yield Visualizer(id="viz")
                    yield Static(id="caption")
                    yield Static(id="activity")
                yield RichLog(id="log", wrap=True, markup=False, highlight=False)
                yield Input(placeholder="", id="input")
        yield Static(id="statusbar")
        yield Footer()

    def on_mount(self) -> None:
        hints = Text()
        for key, what in [("hey <agent>", "start a call"), ("ctrl+t", "talk, no wake word"), ("esc", "interrupt"),
                          ("ctrl+e", "hang up"), ("ctrl+↑↓", "switch agent"), ("ctrl+o", "voices"), ("f2", "mute")]:
            hints.append(f"{key:>11} ", style=f"bold {TEXT}")
            hints.append(f"{what}\n", style=MUTED)
        self.query_one("#hints", Static).update(hints)
        self._apply_selection()
        self._render_all()
        self.set_interval(0.25, self._render_dynamic)
        threading.Thread(target=self._reader, daemon=True).start()
        self.query_one("#input", Input).focus()
        self._system_line(f"Connected. {len(self.agents)} agents ready · voice engine: {self.snapshot.get('tts', '?')}")
        pending = self.snapshot.get("approval")
        if pending:
            # A permission question was already open when this window attached: show it, or the
            # agent would sit blocked with nothing on screen to answer.
            self._show_approval({"type": "approval", **pending})

    # ------------------------------------------------------------- daemon link
    def send(self, obj: dict[str, Any]) -> None:
        try:
            self.client.send(obj)
        except OSError:
            self.notify("Lost connection to HeyAgent", severity="error")

    def _reader(self) -> None:
        try:
            for ev in self.client.events():
                self.call_from_thread(self.handle_event, ev)
        except OSError:
            pass
        try:
            self.call_from_thread(self._disconnected)
        except Exception:
            pass

    def _disconnected(self) -> None:
        self.connected = False
        self.state = "offline"
        try:
            self._system_line("Disconnected from the HeyAgent daemon.", color="#ef4444")
        except NoMatches:
            return  # the window is already closing
        self._render_all()

    # ------------------------------------------------------------- events
    def handle_event(self, ev: dict[str, Any]) -> None:
        t = ev.get("type")
        if t == "level":
            self.level = ev.get("value", 0.0)
            self.query_one("#viz", Visualizer).set_level(self.level)
            return
        replay = bool(ev.get("replay"))
        if t == "state":
            new_state = ev.get("state", self.state)
            if new_state == "thinking" and self.state != "thinking":
                self.thinking_since = time.monotonic()
            if new_state != "thinking":
                self.thinking_since = None
            if new_state != "listening":
                self.hearing = False
            self.state = new_state
            self.active = ev.get("agent")
            self.muted = bool(ev.get("muted"))
            if ev.get("selected"):
                self.selected = ev["selected"]
                self._apply_selection()
            if new_state in ("idle", "listening"):
                self.caption = ""
                self.activity = ""
            self._render_all()
        elif t == "snapshot":
            self.snapshot = ev
            by_name = {a["name"]: a for a in ev.get("agents", [])}
            self.agents = [by_name.get(a["name"], a) for a in self.agents]
            for card in self.query(AgentCard):
                if card.agent_name in by_name:
                    card.set_info(by_name[card.agent_name])
        elif t == "transcript":
            self._bubble(ev)
            if ev.get("role") == "user":
                self.hearing = False
                self.caption = ""
        elif t == "speaking":
            self.caption = ev.get("text", "")
        elif t == "partial" and self.state == "thinking":
            self.caption = (ev.get("text") or "")[-160:]
        elif t == "activity":
            self.activity = ev.get("text", "")
            log = self.query_one("#log", RichLog)
            line = Text("   › ", style=self._color_of(ev.get("agent")))
            line.append(self.activity, style=MUTED)
            log.write(line)
        elif t == "approval" and not replay:
            self._show_approval(ev)
        elif t == "approval_result":
            if self.approval is not None and self.approval.req.get("id") == ev.get("id"):
                self.close_approval(self.approval)
            if not replay and not ev.get("auto"):
                verdict = {"allow": "allowed", "always": "allowed for this call", "deny": "denied",
                           "timeout": "no answer, skipped"}.get(ev.get("decision"), ev.get("decision"))
                self._system_line(f"you {verdict}" if ev.get("decision") != "timeout" else verdict,
                                  color="#22c55e" if ev.get("decision") in ("allow", "always") else "#ef4444",
                                  icon="✓" if ev.get("decision") in ("allow", "always") else "✕")
        elif t == "user_speaking":
            self.hearing = True
        elif t == "wake":
            self._system_line(f"{ev.get('label')} picked up", color=self._color_of(ev.get("agent")), icon="●")
        elif t == "sleep":
            self._system_line("call ended", icon="○")
        elif t == "barge_in" and not replay:
            self.caption = "⏸ interrupted, go ahead"
        elif t == "ignored" and not replay:
            self.caption = f"heard “{ev.get('text', '')}”, no wake word"
        elif t == "error":
            message = ev.get("message", "")
            now = time.monotonic()
            repeat = message == self._last_error and now - self._last_error_t < 30
            self._last_error, self._last_error_t = message, now
            if not repeat:
                self._system_line(message, color="#ef4444", icon="!")
                if not replay:
                    self.notify(message[:200], title="Something went wrong", severity="error")
        elif t == "log":
            self._system_line(ev.get("message", ""))
        self._render_dynamic()

    # ------------------------------------------------------------- rendering
    def _info(self, name: str | None) -> dict[str, Any]:
        for a in self.agents:
            if a["name"] == name:
                return a
        return {"name": name or "agent", "label": name or "agent", "type": ""}

    def _color_of(self, name: str | None) -> str:
        for i, a in enumerate(self.agents):
            if a["name"] == name:
                return agent_color(a, i)
        return "#7c8aa5"

    def _label(self, name: str | None) -> str:
        return self._info(name).get("label") or (name or "agent")

    def _effective_state(self) -> str:
        if not self.connected:
            return "offline"
        if self.muted:
            return "muted"
        if self.state == "listening" and self.hearing:
            return "hearing"
        return self.state

    def _render_all(self) -> None:
        try:
            self._render_all_now()
        except NoMatches:
            pass  # the window is closing (e.g. the daemon hung up mid-teardown); nothing to draw on

    def _render_all_now(self) -> None:
        focus = self.active or self.selected
        color = self._color_of(focus)
        self.query_one("#logo", Static).update(logo(color))
        self.query_one("#stage").styles.border = ("round", mix("#252b3a", color, 0.55 if self.active else 0.2))
        for card in self.query(AgentCard):
            card.set_live(self.state if card.agent_name == self.active else None)
        self.query_one("#input", Input).placeholder = f"Message {self._label(self.selected)}… (the reply is spoken)"
        self._render_dynamic_now()

    def _render_dynamic(self) -> None:
        try:
            self._render_dynamic_now()
        except NoMatches:
            pass

    def _render_dynamic_now(self) -> None:
        state = self._effective_state()
        focus = self.active or self.selected
        color = AMBER if state == "approval" else self._color_of(focus)
        viz = self.query_one("#viz", Visualizer)
        viz.state = state
        viz.color = color if state not in ("idle", "muted", "offline") else mix("#7c8aa5", color, 0.35)

        label = Text(justify="center")
        dot = {"idle": "○", "muted": "⊘", "offline": "✕"}.get(state, "●")
        pulse = 0.6 + 0.4 * math.sin(time.monotonic() * 4)
        label.append(f"{dot} ", style=f"bold {mix(PANEL, color, pulse)}")
        label.append(STATE_LABEL.get(state, state.upper()), style=f"bold {color}")
        if self.active:
            label.append("  ·  ", style=MUTED)
            label.append(self._label(self.active), style=f"bold {TEXT}")
        elif state == "idle":
            label.append("  ·  say ", style=MUTED)
            wake = (self._info(self.selected).get("wake_words") or [self.selected])[0]
            label.append(f"“hey {wake}”", style=f"bold {TEXT}")
        if state == "thinking" and self.thinking_since:
            label.append(f"  {time.monotonic() - self.thinking_since:4.1f}s", style=MUTED)
        self.query_one("#stage-label", Static).update(label)

        act = Text(justify="center")
        if self.activity and state in ("thinking", "approval", "speaking"):
            act.append("› ", style=f"bold {color}")
            act.append(self.activity, style=MUTED)
        self.query_one("#activity", Static).update(act)

        cap = self.caption
        if len(cap) > 180:
            cap = "…" + cap[-180:]
        self.query_one("#caption", Static).update(Text(cap, style=f"italic {TEXT}", justify="center"))

        # Top-right info
        info = Text(justify="right")
        n_ok = sum(1 for a in self.agents if a.get("available", True))
        info.append(f"{n_ok}/{len(self.agents)} agents online", style=MUTED)
        info.append("   voice ", style=MUTED)
        info.append(str(self.snapshot.get("tts", "?")), style=TEXT)
        info.append("   ")
        info.append(time.strftime("%H:%M"), style=f"bold {TEXT}")
        self.query_one("#top-info", Static).update(info)

        # Status bar: state chip, mic meter, session
        bar = Text()
        chip_bg = color if state not in ("idle", "muted", "offline") else "#374151"
        bar.append(f" {STATE_LABEL.get(state, state)} ", style=f"bold {BG} on {chip_bg}")
        bar.append("  mic ", style=MUTED)
        if self.muted:
            bar.append("muted", style="bold #ef4444")
        else:
            bar.append_text(self._meter(min(1.0, self.level / 0.06), color, 18))
        sess = (self._info(focus).get("session") or {}).get("session_id")
        bar.append("   session ", style=MUTED)
        bar.append((sess[:24] + "…") if sess and len(sess) > 24 else (sess or "new"), style=TEXT)
        self.query_one("#statusbar", Static).update(bar)

    @staticmethod
    def _meter(value: float, color: str, width: int) -> Text:
        parts = " ▏▎▍▌▋▊▉█"
        total = value * width
        t = Text()
        for i in range(width):
            fill = max(0.0, min(1.0, total - i))
            ch = parts[int(fill * 8)] if fill < 1 else "█"
            col = mix("#22c55e", "#ef4444", i / width) if i > width * 0.7 else mix(color, "#22c55e", i / width)
            t.append(ch if ch != " " else "·", style=col if ch != " " else "#2a3142")
        return t

    def _bubble(self, ev: dict[str, Any]) -> None:
        log = self.query_one("#log", RichLog)
        width = max(30, int((log.size.width or 90) * 0.78))
        stamp = time.strftime("%H:%M", time.localtime(ev.get("ts", time.time())))
        text = ev.get("text", "")
        if ev.get("role") == "user":
            title = Text.assemble(("You", f"bold {USER}"), (f" → {self._label(ev.get('agent'))}", MUTED))
            panel = Panel(Text(text, style=TEXT), title=title, title_align="right", subtitle=Text(stamp, style=MUTED),
                          subtitle_align="right", border_style="#334155", width=min(width, len(text) + 6 if len(text) + 6 > 24 else 24),
                          padding=(0, 1), style=f"on {PANEL_2}")
            log.write(Align.right(panel))
        else:
            color = self._color_of(ev.get("agent"))
            icon = TYPE_ICONS.get(self._info(ev.get("agent")).get("type", ""), "●")
            secs = f" · {ev['seconds']}s" if ev.get("seconds") is not None else ""
            title = Text.assemble((f"{icon} {self._label(ev.get('agent'))}", f"bold {color}"))
            panel = Panel(Text(text, style=TEXT), title=title, title_align="left",
                          subtitle=Text(f"{stamp}{secs}", style=MUTED), subtitle_align="left",
                          border_style=mix(PANEL, color, 0.8), width=min(width, max(24, len(text) + 6)),
                          padding=(0, 1), style=f"on {mix(PANEL, color, 0.07)}")
            log.write(Align.left(panel))

    def _system_line(self, message: str, color: str = MUTED, icon: str = "·") -> None:
        log = self.query_one("#log", RichLog)
        log.write(Rule(Text(f" {icon} {message} ", style=color), style="#1f2533", characters="─"))

    def close_approval(self, screen: ApprovalScreen) -> None:
        """Close an approval card once. Dismissing a card that is already gone would pop whatever
        screen is on top instead (the voice picker, or the main screen), so check first."""
        if self.approval is screen:
            self.approval = None
        if self.screen is screen:
            try:
                screen.dismiss(None)
            except Exception:
                pass

    def _show_approval(self, ev: dict[str, Any]) -> None:
        if self.approval is not None:
            if self.approval.req.get("id") == ev.get("id"):
                return
            self.close_approval(self.approval)
        self.approval = ApprovalScreen(ev, self._color_of(ev.get("agent")))
        self.push_screen(self.approval)
        self.bell()

    # ------------------------------------------------------------- selection
    def _apply_selection(self) -> None:
        for card in self.query(AgentCard):
            card.set_selected(card.agent_name == self.selected)
        if self.is_mounted:
            try:
                self._render_all()
            except Exception:
                pass

    def select_agent(self, name: str) -> None:
        if name and name != self.selected:
            self.selected = name
            self.send({"cmd": "select", "agent": name})
            self._apply_selection()

    def _cycle(self, step: int) -> None:
        names = [a["name"] for a in self.agents]
        if not names:
            return
        i = names.index(self.selected) if self.selected in names else 0
        self.select_agent(names[(i + step) % len(names)])

    @on(Input.Submitted, "#input")
    def _typed(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        event.input.value = ""
        if text:
            self.send({"cmd": "text", "agent": self.selected, "text": text})

    # ------------------------------------------------------------- actions
    def action_talk(self) -> None:
        self.send({"cmd": "talk", "agent": self.selected})

    def action_stop_speaking(self) -> None:
        self.send({"cmd": "stop"})

    def action_hangup(self) -> None:
        self.send({"cmd": "hangup"})

    def action_mute(self) -> None:
        self.send({"cmd": "mute", "value": not self.muted})

    def action_new_session(self) -> None:
        self.send({"cmd": "new_session", "agent": self.selected})
        self.notify(f"Next message to {self._label(self.selected)} starts a fresh session", title="New session")

    def action_prev_agent(self) -> None:
        self._cycle(-1)

    def action_next_agent(self) -> None:
        self._cycle(1)

    def action_voices(self) -> None:
        voices = self.snapshot.get("voices") or {}
        if not voices:
            self.notify("This voice engine has no voice list", severity="warning")
            return
        info = self._info(self.selected)
        self.push_screen(VoiceScreen(voices, self.selected, info.get("label", self.selected), info.get("voice"),
                                     self._color_of(self.selected)))

    def action_shutdown(self) -> None:
        self.send({"cmd": "shutdown"})
        self.exit()


def run_tui(cfg_path: str | None = None, start: bool = True) -> int:
    if not daemon_running() and not start:
        print("HeyAgent is not running. Start it with `heyagent start`.")
        return 1
    if start:
        from heyagent.daemon import ensure_current, running_version

        if running_version() is None:
            print("Starting HeyAgent in the background...")
        # Also replaces a daemon left running from before an update, which would still run old code.
        ensure_current(cfg_path)
    client = ControlClient()
    try:
        HeyAgentApp(client).run()
    finally:
        client.close()
    return 0

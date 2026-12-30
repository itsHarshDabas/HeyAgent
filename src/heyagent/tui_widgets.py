"""The building blocks of the terminal UI: colors, agent list, voice stage, conversation, key bar."""

from __future__ import annotations

import math
import time
from functools import lru_cache
from typing import Any

from rich.color import Color
from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.strip import Strip
from textual.widget import Widget
from textual.widgets import Input, Static

from heyagent.stage import Stage

# --------------------------------------------------------------------------- palette
BG = "#0b0e14"
PANEL = "#11151f"
PANEL_2 = "#1a2030"
LINE = "#252b3a"
FAINT = "#4b5563"
MUTED = "#7b8494"
TEXT = "#e5e7eb"
AMBER = "#fbbf24"
GREEN = "#22c55e"
RED = "#f87171"
GREY = "#7c8aa5"

TYPE_COLORS = {
    "claude-code": "#e07a5f",
    "anthropic": "#e07a5f",
    "codex": "#10b981",
    "gemini": "#4f8df7",
    "opencode": "#f5b83d",
    "kilo": "#c9e265",
    "cline": "#a78bfa",
    "copilot": "#94a3ff",
    "qwen": "#e06cf5",
    "droid": "#f97316",
    "pi": "#f472b6",
    "omp": "#fb7185",
    "hermes": "#d6b98c",
    "openclaw": "#ef4444",
    "dsh": "#22d3ee",
}
FALLBACK = ["#f472b6", "#22d3ee", "#fb923c", "#84cc16", "#e879f9"]

# Three cells per icon. Plain text characters, none that a terminal could turn into an emoji.
TYPE_GLYPHS = {
    "claude-code": " ✻ ", "anthropic": " ✻ ", "codex": " ›_", "gemini": " ✦ ", "opencode": "‹/›", "kilo": " ┠‹", "cline": "■ ■",
    "copilot": " ∞ ", "qwen": " Q ", "droid": " ◈ ", "pi": " π ", "omp": "‹π›", "hermes": " ☿ ", "openclaw": "╱╱╱", "dsh": " ≈ ",
}
STAGE_ICONS = {"claude-code": "claude", "anthropic": "claude"}  # the others go by their type

INSTALL = {
    "claude-code": "npm install -g @anthropic-ai/claude-code",
    "codex": "npm install -g @openai/codex",
    "gemini": "npm install -g @google/gemini-cli",
    "opencode": "npm install -g opencode-ai",
    "kilo": "npm install -g @kilocode/cli",
    "cline": "npm install -g cline",
    "copilot": "npm install -g @github/copilot",
    "qwen": "npm install -g @qwen-code/qwen-code",
    "droid": "npm install -g droid",
    "pi": "npm install -g @earendil-works/pi-coding-agent",
    "omp": "npm install -g @oh-my-pi/pi-coding-agent",
    "hermes": "pip install 'hermes-agent[acp]'",
    "openclaw": "npm install -g openclaw",
    "dsh": "npm install -g @deepseek-ai/dsh",
}

STATE_LABEL = {
    "idle": "ASLEEP",
    "listening": "LISTENING",
    "hearing": "HEARING YOU",
    "transcribing": "GOT IT",
    "thinking": "THINKING",
    "speaking": "SPEAKING",
    "approval": "NEEDS YOUR OK",
    "muted": "MUTED",
    "offline": "NOT RUNNING",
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


def agent_color(info: dict[str, Any], index: int = 0) -> str:
    return info.get("color") or TYPE_COLORS.get(info.get("type", ""), FALLBACK[index % len(FALLBACK)])


def chip(info: dict[str, Any], color: str, dim: bool = False) -> Text:
    """The agent's icon on a tile in its color."""
    glyph = TYPE_GLYPHS.get(info.get("type", ""), " ● ")
    style = f"{FAINT} on {LINE}" if dim else f"bold #ffffff on {mix(color, '#000000', 0.18)}"
    return Text().append(glyph, style=style)


def voice_name(voice: str | None) -> str:
    """'af_heart' -> 'Heart'. Voices of other engines keep their own name."""
    if not voice:
        return "default voice"
    if len(voice) > 3 and voice[2] == "_":
        return voice[3:].replace("_", " ").title()
    return voice if len(voice) <= 16 else voice[:15] + "…"


def wake_phrase(info: dict[str, Any]) -> str:
    return f"hey {(info.get('wake_words') or [info.get('name', 'agent')])[0]}"


# Block letters for the logo on tall windows.
FONT = {
    "H": ["█ █", "█▀█", "▀ ▀"], "e": ["█▀▀", "█▀▀", "▀▀▀"], "y": ["█ █", "▀▄▀", " ▀ "], "A": ["█▀█", "█▀█", "▀ ▀"],
    "g": ["█▀▀", "█ █", "▀▀▀"], "n": ["█▄ █", "█ ▀█", "▀  ▀"], "t": ["▀█▀", " █ ", " ▀ "],
}


def logo(color: str) -> Text:
    rows = [" ".join(FONT[ch][i] for ch in "HeyAgent") for i in range(3)]
    end = shift(color, 45)
    return Text("\n").join(gradient(row, color, end) for row in rows)


def gradient(text: str, start: str, end: str) -> Text:
    t = Text()
    for i, ch in enumerate(text):
        t.append(ch, style=f"bold {mix(start, end, i / max(1, len(text) - 1))}")
    return t


def meter(value: float, color: str, width: int) -> Text:
    """A level bar with eighth-of-a-cell steps."""
    parts = " ▏▎▍▌▋▊▉█"
    total = max(0.0, min(1.0, value)) * width
    t = Text()
    for i in range(width):
        fill = max(0.0, min(1.0, total - i))
        if fill <= 0.05:
            t.append("·", style=LINE)
        else:
            t.append(parts[int(fill * 8)], style=mix(color, "#ffffff", 0.35 * i / width))
    return t


# --------------------------------------------------------------------------- voice stage
@lru_cache(maxsize=4096)
def _cell(top: int, bottom: int) -> Style:
    return Style(color=Color.from_rgb(top >> 16, top >> 8 & 255, top & 255),
                 bgcolor=Color.from_rgb(bottom >> 16, bottom >> 8 & 255, bottom & 255))


class StageView(Widget):
    """The bubble with the voices running through it. See heyagent/stage.py for the drawing."""

    DEFAULT_CSS = "StageView { height: 9; width: 1fr; }"

    def __init__(self, **kw: Any) -> None:
        super().__init__(**kw)
        self.stage = Stage()
        self.stage.background = BG
        self._strips: list[Strip] = []
        self._skip = 0

    def on_mount(self) -> None:
        self.set_interval(1 / 20, self._tick)

    def on_resize(self) -> None:
        self._paint()

    def show(self, state: str, color: str, icon: str) -> None:
        if (state, color, icon) != (self.stage.state, self.stage.color, self.stage.icon):
            self.stage.state, self.stage.color, self.stage.icon = state, color, icon
            self._paint()

    def _tick(self) -> None:
        self.stage.step(time.monotonic())
        if not self.stage.lively:  # asleep: a slow breath needs only a few frames a second
            self._skip = (self._skip + 1) % 5
            if self._skip:
                return
        self._paint()

    def _paint(self) -> None:
        w, h = self.size
        if w < 4 or h < 1:
            return
        pixels = self.stage.paint(w, h * 2, time.monotonic())
        # Round the colors a little: neighbours that look the same merge into one run of text, which
        # is much less for the terminal to redraw.
        p = (pixels & 0xFC).astype("uint32")
        packed = (p[..., 0] << 16 | p[..., 1] << 8 | p[..., 2]).tolist()
        strips = []
        for row in range(h):
            top, bottom = packed[row * 2], packed[row * 2 + 1]
            segments, start = [], 0
            for x in range(1, w + 1):
                if x == w or top[x] != top[start] or bottom[x] != bottom[start]:
                    ch = " " if top[start] == bottom[start] else "▀"
                    segments.append(Segment(ch * (x - start), _cell(top[start], bottom[start])))
                    start = x
            strips.append(Strip(segments, w))
        self._strips = strips
        self.refresh()

    def render_line(self, y: int) -> Strip:
        return self._strips[y] if y < len(self._strips) else Strip.blank(self.size.width)


# --------------------------------------------------------------------------- agents
class AgentClicked(Message):
    def __init__(self, name: str) -> None:
        super().__init__()
        self.agent = name


class AgentRow(Widget):
    """One agent in the side panel: icon, name, what to say, its voice and what it is doing."""

    DEFAULT_CSS = "AgentRow { height: 2; width: 1fr; margin: 0 0 1 0; } AgentRow.-tight { margin: 0; }"

    def __init__(self, info: dict[str, Any], index: int) -> None:
        super().__init__()
        self.info, self.index = info, index
        self.agent_name: str = info["name"]
        self.selected = False
        self.live: str | None = None
        self.hover = False

    @property
    def color(self) -> str:
        return agent_color(self.info, self.index)

    def on_enter(self) -> None:
        self.hover = True
        self.refresh()

    def on_leave(self) -> None:
        self.hover = False
        self.refresh()

    def on_click(self) -> None:
        self.post_message(AgentClicked(self.agent_name))

    def render(self) -> Text:
        i, c, w = self.info, self.color, max(10, self.size.width)
        ok = i.get("available", True)
        tint = 0.20 if self.live else 0.12 if self.selected else 0.06 if self.hover else 0.0
        back = mix(BG, c, tint)
        edge = c if self.live or self.selected else back

        def line(left: Text, right: Text) -> Text:
            t = Text("▌", style=edge)
            t.append_text(left)
            t.append(" " * max(1, w - t.cell_len - right.cell_len - 1))
            t.append_text(right)
            t.append(" ")
            t.truncate(w)
            t.stylize_before(f"on {back}")
            return t

        name = Text(" ").append_text(chip(i, c, dim=not ok))
        name.append(f" {i['label']}", style=f"bold {TEXT if ok else MUTED}")
        if self.live:
            pulse = 0.55 + 0.45 * math.sin(time.monotonic() * 5)
            status = Text("● ", style=mix(back, c, pulse)).append("in call", style=f"bold {c}")
        elif not ok:
            status = Text("not installed", style=FAINT)
        else:
            turns = (i.get("session") or {}).get("turns", 0)
            status = Text(f"{turns} turn{'s' if turns != 1 else ''}" if turns else "", style=FAINT)
        say = Text("     “", style=FAINT).append(wake_phrase(i), style=MUTED if ok else FAINT).append("”", style=FAINT)
        voice = Text(voice_name(i.get("voice")), style=mix(MUTED, c, 0.5) if ok else FAINT)
        return Text("\n", no_wrap=True).join([line(name, status), line(say, voice)])


class AgentTab(Widget):
    """The same agent as a small tab, for windows too narrow for the side panel."""

    DEFAULT_CSS = "AgentTab { height: 1; width: auto; margin: 0 1 0 0; }"

    def __init__(self, info: dict[str, Any], index: int) -> None:
        super().__init__()
        self.info, self.index = info, index
        self.agent_name: str = info["name"]
        self.selected = False
        self.live: str | None = None

    def on_click(self) -> None:
        self.post_message(AgentClicked(self.agent_name))

    def render(self) -> Text:
        c = agent_color(self.info, self.index)
        ok = self.info.get("available", True)
        t = chip(self.info, c, dim=not ok)
        if self.selected or self.live:
            t.append(f" {self.info['label']} ", style=f"bold {TEXT} on {mix(BG, c, 0.25)}")
        return t


# --------------------------------------------------------------------------- conversation
_DONE = {"Running": "Ran", "Editing": "Edited", "Writing": "Wrote", "Reading": "Read", "Searching": "Searched",
         "Looking": "Looked", "Opening": "Opened", "Using": "Used", "Starting": "Started", "Updating": "Updated",
         "Browsing": "Browsed", "Checking": "Checked", "Working": "Worked"}
_SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


class Bubble(Static):
    DEFAULT_CSS = """
    Bubble { width: auto; max-width: 88%; height: auto; padding: 0 1; }
    """


class ChatRow(Vertical):
    """A message with a line above it that says who and when."""

    DEFAULT_CSS = """
    ChatRow { height: auto; width: 1fr; margin: 0 0 1 0; }
    ChatRow.-you { align-horizontal: right; }
    ChatRow > .who { width: auto; height: 1; }
    """

    def __init__(self, info: dict[str, Any], color: str, you: bool, text: str, when: float) -> None:
        super().__init__(classes="-you" if you else "")
        self.info, self.color, self.you, self.when = info, color, you, when
        self.note = ""
        self.text = text
        self._who = Static(classes="who")
        self._bubble = Bubble()

    def compose(self) -> ComposeResult:
        yield self._who
        yield self._bubble

    def on_mount(self) -> None:
        back = PANEL_2 if self.you else mix(BG, self.color, 0.13)
        self._bubble.styles.background = back
        if self.you:
            self._bubble.styles.border_right = ("outer", mix(PANEL_2, self.color, 0.75))
        else:
            self._bubble.styles.border_left = ("outer", self.color)
        self.set_text(self.text)
        self.set_note(self.note)

    def set_text(self, text: str) -> None:
        self.text = text
        self._bubble.update(Text(text, style=TEXT))

    def set_note(self, note: str) -> None:
        self.note = note
        stamp = time.strftime("%H:%M", time.localtime(self.when))
        t = Text()
        if self.you:
            t.append("You", style=f"bold {MUTED}")
            t.append(f" to {self.info.get('label') or self.info.get('name')}", style=FAINT)
        else:
            t.append_text(chip(self.info, self.color))
            t.append(f" {self.info.get('label') or self.info.get('name')}", style=f"bold {self.color}")
        t.append(f"  {stamp}", style=FAINT)
        if note:
            t.append(f"  {note}", style=FAINT)
        self._who.update(t)


class Steps(Static):
    """What an agent does while it works, one line per tool call. Long lists fold to the last few."""

    DEFAULT_CSS = "Steps { height: auto; width: 1fr; margin: 0 0 1 0; padding: 0 2; }"
    SHOWN = 5

    def __init__(self, color: str) -> None:
        super().__init__()
        self.color = color
        self.steps: list[str] = []
        self.since = time.monotonic()
        self.outcome: str | None = None  # None while it runs, then "done", "stopped" or "failed"

    def on_mount(self) -> None:
        self._timer = self.set_interval(1 / 8, self._draw)
        self._draw()

    def add(self, step: str) -> None:
        self.steps.append(step)
        self.since = time.monotonic()
        self._draw()

    def finish(self, outcome: str = "done") -> None:
        if self.outcome is None:
            self.outcome = outcome
            if self.is_mounted and hasattr(self, "_timer"):
                self._timer.stop()
            self._draw()

    def _draw(self) -> None:
        t = Text(no_wrap=True, overflow="ellipsis")
        hidden = len(self.steps) - self.SHOWN
        if hidden > 0:
            t.append(f"  {hidden} earlier step{'s' if hidden != 1 else ''}\n", style=FAINT)
        shown = self.steps[-self.SHOWN:]
        for i, step in enumerate(shown):
            running = self.outcome is None and i == len(shown) - 1
            verb, _, rest = step.partition(" ")
            if running:
                now = time.monotonic()
                t.append(_SPINNER[int(now * 10) % len(_SPINNER)] + " ", style=f"bold {self.color}")
                t.append(verb, style=f"bold {TEXT}").append(f" {rest}", style=TEXT)
                if now - self.since > 2:
                    t.append(f"  {now - self.since:.0f}s", style=FAINT)
            elif i == len(shown) - 1 and self.outcome in ("stopped", "failed"):
                t.append("✕ ", style=RED)
                t.append(f"{step} ({self.outcome})", style=MUTED)
            else:
                t.append("✓ ", style=mix(BG, self.color, 0.8))
                t.append(f"{_DONE.get(verb, verb)} {rest}", style=MUTED)
            if i < len(shown) - 1:
                t.append("\n")
        self.update(t)


class TeamNote(Static):
    """What one agent wrote to another. Long ones show their start; a click opens the rest."""

    DEFAULT_CSS = """
    TeamNote { height: auto; width: 1fr; margin: 0 6 1 6; padding: 0 1; }
    """
    SHORT = 220

    def __init__(self, sender: str, receiver: str, tints: tuple[str, str], text: str, note: str) -> None:
        super().__init__()
        self.sender, self.receiver, self.tints = sender, receiver, tints
        self.text, self.note = text.strip(), note
        self.open = False

    def on_mount(self) -> None:
        self.styles.border_left = ("outer", self.tints[0])
        self.styles.background = mix(BG, self.tints[0], 0.07)
        self._draw()

    def on_click(self) -> None:
        self.open = not self.open
        self._draw()

    def _draw(self) -> None:
        t = Text()
        t.append(self.sender, style=f"bold {self.tints[0]}").append(" → ", style=FAINT)
        t.append(self.receiver, style=f"bold {self.tints[1]}")
        if self.note:
            t.append(f"  {self.note}", style=FAINT)
        flat = " ".join(self.text.split())
        if self.open or (len(flat) <= self.SHORT and "\n" not in self.text):
            t.append(f"\n{self.text}", style=MUTED)
        else:
            t.append(f"\n{flat[: self.SHORT].rstrip()}{'…' if len(flat) > self.SHORT else ''}", style=MUTED)
            if len(flat) > self.SHORT:
                t.append("  click for all of it", style=FAINT)
        self.update(t)


class Suggestion(Static):
    """An example request; a click puts it in the message box."""

    DEFAULT_CSS = f"""
    Suggestion {{ width: auto; height: 1; margin: 0 0 0 0; padding: 0 1; color: {MUTED}; }}
    Suggestion:hover {{ background: {PANEL_2}; color: {TEXT}; }}
    """

    def __init__(self, text: str) -> None:
        super().__init__(Text(f"“{text}”"))
        self.suggestion = text

    def on_click(self) -> None:
        box = self.app.query_one("#input", Input)
        box.value = self.suggestion
        box.cursor_position = len(box.value)
        box.focus()


class ChatView(VerticalScroll):
    """The conversation. Messages are widgets, so they reflow when the window changes size."""

    DEFAULT_CSS = f"""
    ChatView {{ height: 1fr; padding: 1 1 0 1; scrollbar-size-vertical: 1;
               scrollbar-color: {LINE}; scrollbar-color-hover: {FAINT}; scrollbar-color-active: {FAINT};
               scrollbar-background: {BG}; scrollbar-background-hover: {BG}; scrollbar-background-active: {BG}; }}
    ChatView .line {{ height: 1; width: 1fr; margin: 0 0 1 0; content-align: center middle; }}
    ChatView .error {{ height: auto; width: 1fr; margin: 0 0 1 0; padding: 0 1; border-left: outer {RED};
                      background: {mix(BG, RED, 0.12)}; }}
    ChatView #welcome {{ height: auto; width: 1fr; align-horizontal: center; }}
    ChatView #welcome > .title {{ width: auto; height: auto; margin: 0 0 1 0; }}
    """
    LIMIT = 200  # messages kept on screen
    can_focus = False  # typing always goes to the message box; the wheel and PageUp still scroll

    def compose(self) -> ComposeResult:
        with Vertical(id="welcome"):
            yield Static(classes="title", id="welcome-title")
            for text in ("What changed in this repo today?", "Run the tests and tell me what fails.",
                         "Walk me through how this project fits together."):
                yield Suggestion(text)

    def on_mount(self) -> None:
        self.steps: Steps | None = None
        self.reply: ChatRow | None = None
        self.waiting: list[ChatRow] = []

    def welcome(self, info: dict[str, Any], color: str) -> None:
        t = Text(justify="center")
        if info.get("available", True):
            t.append("Ask anything, out loud or below. For example:", style=MUTED)
        else:
            t.append(f"{info.get('label')} isn't installed yet.", style=f"bold {TEXT}")
            command = INSTALL.get(info.get("type", ""))
            if command:
                t.append(f"\n{command}", style=color)
        for title in self.query("#welcome-title"):
            title.update(t)  # type: ignore[attr-defined]

    def _add(self, widget: Widget) -> None:
        follow = self.max_scroll_y - self.scroll_y < 3
        for hello in self.query("#welcome"):
            hello.remove()
        self.mount(widget)
        extra = len(self.children) - self.LIMIT
        if extra > 0:
            for old in list(self.children)[:extra]:
                old.remove()
        if follow:
            self.follow()

    def follow(self) -> None:
        self.call_after_refresh(self.scroll_end, animate=False)

    def message(self, info: dict[str, Any], color: str, text: str, when: float, queued: bool = False) -> None:
        """Something the user said."""
        row = ChatRow(info, color, True, text, when)
        if queued:
            row.note = "waits until it's done"
            self.waiting.append(row)
        self._add(row)

    def sent(self, agent: str, note: str = "") -> None:
        """What waited for `agent` is on its way (or, with a note, never will be)."""
        for row in [r for r in self.waiting if not agent or r.info.get("name") == agent]:
            self.waiting.remove(row)
            row.set_note(note)

    def step(self, color: str, text: str) -> None:
        if self.steps is None or self.steps.outcome is not None:
            self.steps = Steps(color)
            self.steps.steps.append(text)
            if self.reply is not None and self.reply.is_mounted:
                self.mount(self.steps, before=self.reply)
                self.follow()
            else:
                self._add(self.steps)
        else:
            self.steps.add(text)
            if self.max_scroll_y - self.scroll_y < 3:
                self.follow()

    def partial(self, info: dict[str, Any], color: str, text: str) -> None:
        """A piece of a reply that is still being written."""
        if self.reply is None:
            self.reply = ChatRow(info, color, False, text.lstrip(), time.time())
            self._add(self.reply)
            return
        old = self.reply.text
        if old and old[-1] in ".!?" and text[:1].isupper():
            text = " " + text
        self.reply.set_text(old + text)
        if self.max_scroll_y - self.scroll_y < 3:
            self.follow()

    def answer(self, info: dict[str, Any], color: str, text: str, when: float, seconds: float | None) -> None:
        """The finished reply."""
        self.finish("done")
        note = f"{seconds:g}s" if seconds is not None else ""
        if self.reply is not None:
            self.reply.when = when
            self.reply.set_text(text or self.reply.text)
            self.reply.set_note(note)
            self.reply = None
            self.follow()
        elif text:
            row = ChatRow(info, color, False, text, when)
            row.note = note
            self._add(row)

    def team(self, sender: str, receiver: str, colors: tuple[str, str], text: str, note: str = "") -> None:
        """A message between two agents."""
        self.finish("done")
        self.reply = None
        self._add(TeamNote(sender, receiver, colors, text, note))

    def finish(self, outcome: str) -> None:
        if self.steps is not None:
            self.steps.finish(outcome)
            self.steps = None

    def abandon(self, outcome: str) -> None:
        """The turn ended without a finished reply."""
        self.finish(outcome)
        if self.reply is not None:
            self.reply.set_note(outcome)
            self.reply = None

    def line(self, text: str, color: str = FAINT, icon: str = "") -> None:
        t = Text(no_wrap=True, overflow="ellipsis", justify="center")
        t.append("───  ", style=LINE)
        if icon:
            t.append(f"{icon} ", style=color)
        t.append(text, style=color)
        t.append("  ───", style=LINE)
        self._add(Static(t, classes="line"))

    def error(self, text: str) -> None:
        self._add(Static(Text(text, style=mix(TEXT, RED, 0.35)), classes="error"))


# --------------------------------------------------------------------------- bottom
class Key(Static):
    """One key in the key bar. Clicking it does the same as pressing it."""

    DEFAULT_CSS = f"""
    Key {{ width: auto; height: 1; margin: 0 2 0 0; }}
    Key:hover {{ background: {PANEL_2}; }}
    """

    def __init__(self, key: str, what: str, action: str) -> None:
        super().__init__()
        self.key, self.what, self.action = key, what, action

    def on_mount(self) -> None:
        self.label(self.what)

    def label(self, what: str) -> None:
        self.what = what
        self.update(Text.assemble((f" {self.key} ", f"bold {TEXT} on {LINE}"), (f" {what}", MUTED)))

    async def on_click(self) -> None:
        await self.app.run_action(self.action)


class KeyBar(Horizontal):
    """The keys that do something right now, and only those."""

    DEFAULT_CSS = "KeyBar { height: 1; padding: 0 1; }"
    KEYS = [
        ("esc", "Stop", "stop_speaking", {"thinking", "speaking"}),
        ("^T", "Talk", "talk", {"idle", "listening", "speaking", "muted"}),
        ("^E", "Hang up", "hangup", None),
        ("^R", "Start it", "reconnect", {"offline"}),
        ("F2", "Mute", "mute", None),
        ("^N", "New session", "new_session", {"idle", "listening", "muted"}),
        ("F3", "Model", "models", None),
        ("F4", "Permission", "permission", None),
        ("F5", "Add plugin", "plugins", None),
        ("^O", "Voices", "voices", None),
        ("^↑↓", "Switch", "next_agent", {"idle", "listening", "muted"}),
        ("^B", "Bubble", "bubble", None),
        ("F1", "Help", "help", None),
        ("^Q", "Close", "quit", None),
    ]
    _now = ("idle", False, False)

    def compose(self) -> ComposeResult:
        for key, what, action, _ in self.KEYS:
            yield Key(key, what, action)

    def on_resize(self) -> None:
        self.show(*self._now)

    def show(self, state: str, in_call: bool, muted: bool) -> None:
        self._now = (state, in_call, muted)
        room = self.size.width - 2
        for widget, (_, what, action, states) in zip(self.query(Key), self.KEYS):
            on = states is None or state in states
            if state == "offline":
                on = action in ("reconnect", "help", "quit")
            elif action == "hangup":
                on = in_call
            if action == "stop_speaking":
                what = "Interrupt" if state == "speaking" else "Stop working"
            elif action == "mute":
                what = "Unmute" if muted else "Mute"
            if widget.what != what:
                widget.label(what)
            if on:  # leave out what doesn't fit instead of cutting it in half
                room -= len(widget.key) + len(what) + 5
                on = room > -3
            if widget.display != on:
                widget.display = on


class MessageBox(Input):
    """The message box, with the last messages on the up and down keys."""

    def __init__(self, **kw: Any) -> None:
        super().__init__(**kw)
        self.sent: list[str] = []
        self._at = 0
        self.typed_at = 0.0

    def remember(self, text: str) -> None:
        if not self.sent or self.sent[-1] != text:
            self.sent.append(text)
        self._at = len(self.sent)

    async def _on_key(self, event: events.Key) -> None:
        if event.key in ("up", "down") and self.sent:
            self._at = max(0, min(len(self.sent), self._at + (-1 if event.key == "up" else 1)))
            self.value = self.sent[self._at] if self._at < len(self.sent) else ""
            self.cursor_position = len(self.value)
            event.stop()
            event.prevent_default()
            return
        if event.is_printable:
            self.typed_at = time.monotonic()
        await super()._on_key(event)

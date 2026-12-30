"""Interactive TUI. It attaches to the background daemon, so closing it never stops listening."""

from __future__ import annotations

import math
import threading
import time
from typing import Any, Callable

from rich.text import Text
from textual import events, on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.screen import ModalScreen
from textual.widgets import Input, Label, ListItem, ListView, Static

from heyagent.agents.activity import as_request
from heyagent.control import ControlClient, daemon_running
from heyagent.permissions import APPROVE_ALL
from heyagent.stage import QUIET
from heyagent.tui_models import ModelScreen
from heyagent.tui_permissions import PermissionScreen
from heyagent.tui_plugins import PluginScreen
from heyagent.tui_widgets import (
    AMBER, BG, FAINT, GREEN, GREY, INSTALL, LINE, MUTED, PANEL, PANEL_2, RED, STAGE_ICONS, STATE_LABEL, TEXT,
    AgentClicked, AgentRow, AgentTab, ChatView, KeyBar, MessageBox, StageView, agent_color, chip, gradient, logo, meter,
    mix, shift, voice_name, wake_phrase,
)

FULL_SCALE_MIC = 0.06  # loudness (RMS) that fills the mic meter
FULL_SCALE_VOICE = 0.13
CAPTION_S = 5.0  # how long a passing remark stays under the picture
TYPING_GUARD_S = 0.9  # a question that pops up while you type waits for this long a pause


# --------------------------------------------------------------------------- dialogs
class Choice(Static):
    """A button in the approval card."""

    DEFAULT_CSS = """
    Choice { width: auto; height: 3; padding: 1 2; margin: 0 2 0 0; }
    """

    def __init__(self, key: str, label: str, color: str, decision: str) -> None:
        super().__init__(Text.assemble((f" {key} ", f"bold {BG} on {color}"), (f"  {label}", f"bold {TEXT}")))
        self.color, self.decision = color, decision

    def on_mount(self) -> None:
        self.on_leave()

    def on_enter(self) -> None:
        self.styles.background = mix(PANEL, self.color, 0.38)

    def on_leave(self) -> None:
        self.styles.background = mix(PANEL, self.color, 0.16)

    def on_click(self) -> None:
        self.screen.decide(self.decision)  # type: ignore[attr-defined]


class ApprovalScreen(ModalScreen[None]):
    """'Claude wants to run npm test' with Allow / Always / Deny. Saying yes or no works too."""

    BINDINGS = [
        Binding("y", "decide('allow')", "Allow"),
        Binding("a", "decide('always')", "Always this call"),
        Binding("n", "decide('deny')", "Deny"),
        Binding("escape", "decide('deny')", "Deny", show=False),
    ]
    DEFAULT_CSS = f"""
    ApprovalScreen {{ align: center middle; }}
    #approval-box {{ width: 78; max-width: 94%; height: auto; border: round {AMBER}; background: {PANEL};
                    padding: 1 2 0 2; border-title-color: {AMBER}; border-title-style: bold;
                    border-subtitle-color: {MUTED}; }}
    #approval-detail {{ height: auto; max-height: 8; margin: 1 0 0 0; padding: 0 1; background: {BG}; color: #cbd5e1;
                       border-left: outer {LINE}; }}
    #approval-keys {{ height: 3; margin: 1 0 0 0; }}
    #approval-hint {{ height: 1; margin: 1 0 0 0; color: {MUTED}; }}
    #approval-time {{ height: 1; }}
    """

    def __init__(self, req: dict[str, Any], color: str, info: dict[str, Any] | None = None,
                 typing: bool = False) -> None:
        super().__init__()
        self.req = req
        self.color = color
        self.info = info or {}
        # A question can pop up in the middle of a word. The "y" of "maybe" must not approve it.
        self.armed_at = time.monotonic() + TYPING_GUARD_S if typing else 0.0
        self._hint = ""
        self.total = max(1.0, float(req.get("expires") or 0) - time.time())

    def compose(self) -> ComposeResult:
        request = as_request(str(self.req.get("summary", "")))
        with Vertical(id="approval-box"):
            head = chip(self.info, self.color)
            head.append(f" {self.req.get('label') or self.req.get('agent', 'agent')}", style=f"bold {self.color}")
            head.append(" wants to ", style=TEXT)
            head.append(request, style=f"bold {TEXT}")
            yield Static(head)
            detail = str(self.req.get("detail") or "")
            if detail and not request.endswith(" ".join(detail.split())):
                yield Static(Text(detail), id="approval-detail")
            with Horizontal(id="approval-keys"):
                yield Choice("Y", "Allow", GREEN, "allow")
                if not self.req.get("once"):  # e.g. taking over the real mouse is asked every time
                    yield Choice("A", "Always this call", AMBER, "always")
                yield Choice("N", "Deny", RED, "deny")
            yield Static(id="approval-hint")
            yield Static(id="approval-time")

    def on_mount(self) -> None:
        box = self.query_one("#approval-box")
        box.border_title = "NEEDS YOUR OK"
        self.set_interval(0.25, self._countdown)
        self._countdown()

    def _countdown(self) -> None:
        if time.monotonic() < self.armed_at:
            hint = "You were typing, so the keys wait until you pause"
        else:
            hint = "or say “yes” or “no”" if self.req.get("once") else "or say “yes”, “no” or “yes, always”"
        if hint != self._hint:
            self._hint = hint
            self.query_one("#approval-hint", Static).update(hint)
        if not self.req.get("expires"):
            return
        left = max(0.0, float(self.req["expires"]) - time.time())
        width = max(10, self.query_one("#approval-time").size.width)
        filled = round(width * min(1.0, left / self.total))
        bar = Text("━" * filled, style=mix(PANEL, AMBER, 0.8)).append("━" * (width - filled), style=LINE)
        self.query_one("#approval-time", Static).update(bar)
        self.query_one("#approval-box").border_subtitle = f"{int(left // 60)}:{int(left % 60):02d}"

    async def _on_key(self, event: events.Key) -> None:
        if time.monotonic() < self.armed_at:
            event.stop()
            event.prevent_default()
            self.armed_at = time.monotonic() + TYPING_GUARD_S
            self.app.keep_typing(event)  # type: ignore[attr-defined]

    def action_decide(self, decision: str) -> None:
        if time.monotonic() >= self.armed_at:
            self.decide(decision)

    def decide(self, decision: str) -> None:
        self.app.send({"cmd": "approval_decide", "id": self.req.get("id"), "decision": decision})  # type: ignore[attr-defined]
        self.app.close_approval(self)  # type: ignore[attr-defined]


class VoiceItem(ListItem):
    def __init__(self, voice_id: str, desc: str, used_by: list[tuple[dict[str, Any], str]], color: str) -> None:
        super().__init__()
        self.voice_id = voice_id
        self.desc = desc
        self.used_by = used_by
        self.color = color
        self.playing = False

    def compose(self) -> ComposeResult:
        yield Label(id="voice-line")

    def on_mount(self) -> None:
        self.show(False)

    def show(self, playing: bool) -> None:
        self.playing = playing
        who, _, character = self.desc.partition(", ")
        t = Text(no_wrap=True)
        t.append(" ♪ " if playing else "   ", style=f"bold {self.color}")
        t.append(f"{voice_name(self.voice_id):<11}", style=f"bold {self.color if playing else TEXT}")
        t.append(f"{who:<16}", style=MUTED)
        t.append(f"{character:<30}", style=MUTED)
        for info, color in self.used_by:
            t.append(" ").append_text(chip(info, color))
        self.query_one("#voice-line", Label).update(t)


class VoiceScreen(ModalScreen[None]):
    BINDINGS = [
        Binding("escape", "dismiss_screen", "Close"),
        Binding("enter", "preview", "Preview", priority=True),
        Binding("s", "set_voice", "Use this voice"),
    ]
    DEFAULT_CSS = f"""
    VoiceScreen {{ align: center middle; }}
    #voice-box {{ width: 82; max-width: 96%; height: auto; max-height: 92%; background: {PANEL}; padding: 1 1 0 1;
                 border-title-style: bold; }}
    #voice-title {{ height: 2; padding: 0 2; color: {MUTED}; }}
    #voice-list {{ height: auto; max-height: 20; background: {PANEL}; scrollbar-size-vertical: 1;
                  scrollbar-color: {LINE}; scrollbar-background: {PANEL}; }}
    #voice-list > ListItem {{ background: {PANEL}; height: 1; }}
    #voice-list > ListItem.-highlight, #voice-list:focus > ListItem.-highlight {{ background: {PANEL_2}; }}
    #voice-hint {{ height: 1; margin: 1 0 0 0; padding: 0 2; }}
    """

    def __init__(self, voices: dict[str, str], agent: str, label: str, current: str | None, color: str,
                 engine: str = "kokoro", used: dict[str, list[tuple[dict[str, Any], str]]] | None = None) -> None:
        super().__init__()
        self.voices = voices
        self.agent = agent
        self.label = label
        self.current = current
        self.color = color
        self.engine = engine
        self.used = used or {}

    def compose(self) -> ComposeResult:
        about = {"kokoro": "Free and offline.", "system": "The voices of your computer.",
                 "piper": "Your Piper voice.", "openai": "OpenAI's voices (paid).",
                 "elevenlabs": "Your ElevenLabs voice (paid)."}.get(self.engine, "")
        with Vertical(id="voice-box"):
            yield Static(f"{about} The icons show which agents use a voice now.", id="voice-title")
            yield ListView(*[VoiceItem(v, d, self.used.get(v, []), self.color) for v, d in self.voices.items()],
                           id="voice-list")
            hint = Text()
            for key, what in (("enter", "listen"), ("S", "use this voice"), ("esc", "close")):
                hint.append(f" {key} ", style=f"bold {TEXT} on {LINE}").append(f" {what}   ", style=MUTED)
            yield Static(hint, id="voice-hint")

    def on_mount(self) -> None:
        box = self.query_one("#voice-box")
        box.styles.border = ("round", self.color)
        box.styles.border_title_color = self.color
        box.border_title = f"A voice for {self.label}"
        lv = self.query_one("#voice-list", ListView)
        for i, v in enumerate(self.voices):
            if v == self.current:
                lv.index = i
        lv.focus()

    def _item(self) -> VoiceItem | None:
        item = self.query_one("#voice-list", ListView).highlighted_child
        return item if isinstance(item, VoiceItem) else None

    @on(ListView.Selected)
    def _clicked(self) -> None:
        self.action_preview()

    def action_preview(self) -> None:
        item = self._item()
        if item:
            for other in self.query(VoiceItem):
                if other.playing or other is item:
                    other.show(other is item)
            self.app.send({"cmd": "preview_voice", "agent": self.agent, "voice": item.voice_id,  # type: ignore[attr-defined]
                           "text": f"Hi, I'm {voice_name(item.voice_id)}. This is how I'd sound on your calls."})

    def action_set_voice(self) -> None:
        item = self._item()
        if item:
            self.app.send({"cmd": "set_voice", "agent": self.agent, "voice": item.voice_id})  # type: ignore[attr-defined]
            self.app.notify(f"{self.label} now speaks as {voice_name(item.voice_id)}", title="Voice saved")
            self.dismiss(None)

    def action_dismiss_screen(self) -> None:
        self.dismiss(None)


class HelpScreen(ModalScreen[None]):
    BINDINGS = [Binding("escape,f1,q,enter", "dismiss_screen", "Close")]
    DEFAULT_CSS = f"""
    HelpScreen {{ align: center middle; }}
    #help-box {{ width: 82; max-width: 96%; height: auto; max-height: 94%; border: round {LINE}; background: {PANEL};
                padding: 1 2; border-title-color: {TEXT}; border-title-style: bold; border-subtitle-color: {MUTED};
                scrollbar-size-vertical: 1; }}
    #help-box > Static {{ height: auto; }}
    """
    SAY = [
        ("“hey claude, run the tests”", "start a call; use any agent's name"),
        ("just keep talking", "no wake word needed during a call"),
        ("talk over the agent", "it stops and listens"),
        ("“hey codex”", "switch to another agent mid-call"),
        ("“have codex review this”", "agents write to each other and work together"),
        ("“yes” · “no” · “yes, always”", "answer when it asks for permission"),
        ("“bye”", "hang up"),
    ]
    KEYS = [
        ("Ctrl+T", "talk without the wake word"),
        ("Esc", "interrupt the voice, or stop the work"),
        ("Ctrl+E", "hang up"),
        ("Ctrl+Up / Ctrl+Down", "switch agent (or click one)"),
        ("F2", "mute the microphone"),
        ("F3", "pick the model it runs on, also from Ollama or LM Studio"),
        ("F4", "ask for approval, read-only or approve all"),
        ("F5", "add a plugin, like HeyRemote for your phone"),
        ("Ctrl+O", "pick a voice for the selected agent"),
        ("Ctrl+N", "start a new session with the agent"),
        ("Ctrl+B", "open or close the floating bubble"),
        ("PageUp / PageDown", "scroll the conversation"),
        ("Up / Down", "bring back what you typed before"),
        ("Ctrl+Q", "close this window; HeyAgent keeps listening"),
        ("Ctrl+X", "stop HeyAgent completely"),
    ]

    def __init__(self, session: str | None) -> None:
        super().__init__()
        self.session = session

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="help-box"):
            t = Text()
            for title, rows in (("Say", self.SAY), ("Press", self.KEYS)):
                t.append(f"{title}\n", style=f"bold {AMBER}")
                for key, what in rows:
                    t.append(f"  {key:<31}", style=TEXT).append(f"{what}\n", style=MUTED)
                t.append("\n")
            if self.session:
                t.append("Continue this session in a terminal\n", style=f"bold {AMBER}")
                t.append(f"  {self.session}\n", style=TEXT)
            t.rstrip()
            yield Static(t)

    def on_mount(self) -> None:
        box = self.query_one("#help-box")
        box.border_title = "How to use HeyAgent"
        box.border_subtitle = "esc closes this"

    def on_click(self) -> None:
        self.dismiss(None)

    def action_dismiss_screen(self) -> None:
        self.dismiss(None)


# --------------------------------------------------------------------------- app
class HeyAgentApp(App):
    TITLE = "HeyAgent"
    ENABLE_COMMAND_PALETTE = False
    CSS = f"""
    Screen {{ background: {BG}; }}
    ModalScreen {{ background: #05070b 72%; }}
    #header {{ height: 1; padding: 0 2; }}
    #logo {{ width: auto; }}
    #top-info {{ width: 1fr; content-align: right top; color: {MUTED}; }}
    .-tall #header {{ height: 5; padding: 1 2; }}
    #tabs {{ height: 1; padding: 0 2; display: none; overflow-x: auto; scrollbar-size-horizontal: 0; }}
    .-narrow #tabs {{ display: block; }}
    .-narrow #side {{ display: none; }}
    #body {{ height: 1fr; padding: 0 1; }}
    #side {{ width: 34; padding: 1 1 0 0; }}
    #agents {{ height: auto; max-height: 1fr; scrollbar-size-vertical: 0; }}
    #side-info {{ height: auto; padding: 0 1; margin: 1 0 0 0; border-top: solid {LINE}; }}
    #main {{ width: 1fr; }}
    #stage {{ height: auto; border: round {LINE}; padding: 0 1; }}
    #stage-label {{ height: 1; content-align: center middle; }}
    #caption {{ height: 2; content-align: center top; text-align: center; padding: 0 2; }}
    .-short #caption {{ height: 1; }}
    #input {{ height: 3; margin: 0; padding: 0 1; border: round {LINE}; background: {BG}; color: {TEXT};
             background-tint: {BG} 0%; }}
    #input > .input--placeholder {{ color: {FAINT}; }}
    Toast {{ background: {PANEL_2}; }}
    """
    BINDINGS = [
        Binding("ctrl+t", "talk", "Talk", priority=True),
        Binding("escape", "stop_speaking", "Interrupt"),
        # The message box is always focused and has its own ideas about these two keys.
        Binding("ctrl+e", "hangup", "End call", priority=True),
        Binding("ctrl+x", "shutdown", "Stop daemon", show=False, priority=True),
        Binding("ctrl+up", "prev_agent", "Prev agent", show=False),
        Binding("ctrl+down", "next_agent", "Next agent", show=False),
        Binding("ctrl+o", "voices", "Voices"),
        Binding("f3", "models", "Model"),
        Binding("f4", "permission", "Permission"),
        Binding("f5", "plugins", "Add plugin"),
        Binding("ctrl+n", "new_session", "New session"),
        Binding("ctrl+r", "reconnect", "Reconnect", show=False),
        Binding("ctrl+b", "bubble", "Bubble"),
        Binding("f1", "help", "Help"),
        Binding("f2", "mute", "Mute"),
        Binding("pageup", "scroll_chat(-1)", "Scroll up", show=False, priority=True),
        Binding("pagedown", "scroll_chat(1)", "Scroll down", show=False, priority=True),
        Binding("ctrl+q", "quit", "Close"),
    ]

    def __init__(self, client: ControlClient, connect: Callable[[], ControlClient] | None = None,
                 start: Callable[[], Any] | None = None,
                 toggle_bubble: Callable[[], bool | None] | None = None) -> None:
        super().__init__()
        self.client = client
        self._toggle_bubble = toggle_bubble
        self._connect = connect  # how to reach the daemon again after it went away
        self._start = start  # how to start it
        self.connected = True
        self.approval: ApprovalScreen | None = None
        self.level = 0.0
        self.caption = ""
        self._caption_until = 0.0  # 0: stays until something else happens
        self._said_at = 0.0  # when the sentence in the caption started playing, and how long it takes
        self._said_s = 0.0
        self.thinking_since: float | None = None
        self.hearing = False
        self.transcribing = False
        self.activity = ""
        self.helper = ""  # the agent that is working for the one you talk to
        self._last_error = ""
        self._last_error_t = 0.0
        self._stop_asked = 0.0
        self._shown: dict[str, Text] = {}
        self._borders: dict[str, str] = {}
        self._leaving = False
        self._take(client.hello)

    def _take(self, hello: dict[str, Any]) -> None:
        self.snapshot: dict[str, Any] = hello
        self.agents: list[dict[str, Any]] = list(hello.get("agents", []))
        self.selected: str = hello.get("selected") or (self.agents[0]["name"] if self.agents else "")
        self.state: str = hello.get("state", "idle")
        self.active: str | None = hello.get("active")
        self.muted = bool(hello.get("muted"))

    # ------------------------------------------------------------- layout
    def compose(self) -> ComposeResult:
        with Horizontal(id="header"):
            yield Static(id="logo")
            yield Static(id="top-info")
        with Horizontal(id="tabs"):
            for i, a in enumerate(self.agents):
                yield AgentTab(a, i)
        with Horizontal(id="body"):
            with Vertical(id="side"):
                with VerticalScroll(id="agents", can_focus=False):
                    for i, a in enumerate(self.agents):
                        yield AgentRow(a, i)
                yield Static(id="side-info")
            with Vertical(id="main"):
                with Vertical(id="stage"):
                    yield StageView(id="viz")
                    yield Static(id="stage-label")
                    yield Static(id="caption")
                yield ChatView(id="log")
                yield MessageBox(id="input")
        yield KeyBar()

    def on_mount(self) -> None:
        self._fit(self.size.width, self.size.height)
        self._apply_selection()
        self.set_interval(0.125, self._render_dynamic)
        self._listen(self.client)
        self.query_one("#input", Input).focus()
        self._show_open_question()

    def on_resize(self, event: events.Resize) -> None:
        self._fit(event.size.width, event.size.height)

    def _fit(self, width: int, height: int) -> None:
        """Give the picture as much room as the window can spare and leave the rest to the chat."""
        try:
            base = self.screen_stack[0]
            base.set_class(width < 96, "-narrow")
            base.set_class(height >= 40, "-tall")
            base.set_class(height < 27, "-short")
            rows = 5 if height < 27 else 7 if height < 30 else 9 if height < 38 else 11 if height < 48 else 13
            self.query_one("#viz", StageView).styles.height = rows
            room = height - (12 if height >= 40 else 8)  # what the header, the keys and the lines below them leave
            self.query_one("#agents").styles.max_height = max(2, room)
            for row in self.query(AgentRow):
                row.set_class(height < 27 or len(self.agents) * 3 > room, "-tight")
            self._render_header()
        except (NoMatches, IndexError):
            pass  # not built yet, or already closing

    def _show_open_question(self) -> None:
        pending = self.snapshot.get("approval")
        if pending:
            # A permission question was already open when this window attached: show it, or the
            # agent would sit blocked with nothing on screen to answer.
            self._show_approval({"type": "approval", **pending})

    # ------------------------------------------------------------- daemon link
    def send(self, obj: dict[str, Any]) -> None:
        try:
            self.client.send(obj)
        except (OSError, ValueError):
            self.notify("HeyAgent isn't running", severity="error")

    def _listen(self, client: ControlClient) -> None:
        threading.Thread(target=self._reader, args=(client,), daemon=True).start()

    def _reader(self, client: ControlClient) -> None:
        try:
            for ev in client.events():
                self.call_from_thread(self.handle_event, ev)
        except (OSError, ValueError):
            pass
        except RuntimeError:
            return  # the window closed
        try:
            self.call_from_thread(self._disconnected)
        except Exception:
            return
        while self._connect is not None and not self._leaving:  # it may come back, e.g. after an update
            time.sleep(1.5)
            try:
                fresh = self._connect()
            except (OSError, ValueError):
                continue
            try:
                self.call_from_thread(self._reconnected, fresh)
            except Exception:
                fresh.close()
            return

    def _disconnected(self) -> None:
        self.connected = False
        self.state = "offline"
        self.hearing = self.transcribing = False
        self._say("I'll be back as soon as HeyAgent runs again. Press Ctrl+R to start it." if self._start
                  else "The connection to HeyAgent was lost.")
        try:
            chat = self.query_one("#log", ChatView)
            chat.abandon("stopped")
            chat.sent("", "not sent")
            chat.line("HeyAgent stopped", color=RED)
        except NoMatches:
            return  # the window is already closing
        if self.approval is not None:
            self.close_approval(self.approval)
        self._render_all()

    def _reconnected(self, client: ControlClient) -> None:
        self.client.close()
        self.client = client
        self.connected = True
        names = [a["name"] for a in self.agents]
        self._take(client.hello)
        if [a["name"] for a in self.agents] != names:
            self._rebuild_agents()
        self._show_agents()
        self._say("")
        self.query_one("#log", ChatView).line("HeyAgent is back", color=GREEN)
        self._apply_selection()
        self._listen(client)
        self._show_open_question()

    def _rebuild_agents(self) -> None:
        for box, kind in (("#agents", AgentRow), ("#tabs", AgentTab)):
            home = self.query_one(box)
            home.remove_children()
            home.mount(*[kind(a, i) for i, a in enumerate(self.agents)])
        self.call_after_refresh(lambda: self._fit(self.size.width, self.size.height))

    def _show_agents(self) -> None:
        by_name = {a["name"]: a for a in self.agents}
        for widget in [*self.query(AgentRow), *self.query(AgentTab)]:
            if widget.agent_name in by_name:
                widget.info = by_name[widget.agent_name]
                widget.refresh(layout=isinstance(widget, AgentTab))

    # ------------------------------------------------------------- events
    def handle_event(self, ev: dict[str, Any]) -> None:
        try:
            self._handle(ev)
        except NoMatches:
            return  # closing
        if ev.get("type") != "level":
            self._render_dynamic()

    def _handle(self, ev: dict[str, Any]) -> None:
        t = ev.get("type")
        if t == "level":
            self.level = 0.0 if self.muted else min(1.0, float(ev.get("value") or 0.0) / FULL_SCALE_MIC)
            stage = self.query_one("#viz", StageView).stage
            stage.mic = self.level
            stage.voice = min(1.0, float(ev.get("voice") or 0.0) / FULL_SCALE_VOICE)
            return
        replay = bool(ev.get("replay"))  # what happened before this window opened
        chat = self.query_one("#log", ChatView)
        who = ev.get("agent")
        info, color = self._info(who), self._color_of(who)
        if t == "transcript":
            text = str(ev.get("text", ""))
            when = float(ev.get("ts") or time.time())
            if ev.get("role") == "user":
                self.hearing = self.transcribing = False
                self._say("")
                chat.message(info, color, text, when, queued=bool(ev.get("queued")) and not replay)
            else:
                chat.answer(info, color, text, when, ev.get("seconds"))
        elif t == "team_message":
            asks = ev.get("kind") == "ask"
            self.helper = str(ev.get("to")) if asks and not replay else ""
            self.activity = ""
            note = f"{ev.get('count')} of {ev.get('limit')}" if asks else "failed" if ev.get("failed") else ""
            if not asks and not ev.get("failed") and ev.get("seconds") is not None:
                note = f"{ev['seconds']:g}s"
            chat.team(self._label(who), self._label(ev.get("to")), (color, self._color_of(ev.get("to"))),
                      str(ev.get("text", "")), note)
        elif t == "activity" and ev.get("team"):
            return  # the message itself follows
        elif t == "activity":
            self.activity = str(ev.get("text", ""))
            chat.step(color, self.activity)
        elif t == "wake":
            chat.line(f"{ev.get('label')} is on the line", color=color, icon="●")
        elif t == "sleep":
            chat.abandon("stopped")
            chat.sent("", "not sent")
            chat.line("call ended", icon="○")
        elif t == "error":
            self._error(chat, str(ev.get("message", "")), replay)
        elif t == "cancelled":
            chat.abandon("stopped")
        elif replay:
            return  # the rest only matters while it happens
        elif t == "state":
            self._new_state(ev)
        elif t == "snapshot":
            self.snapshot = ev
            by_name = {a["name"]: a for a in ev.get("agents", [])}
            self.agents = [by_name.get(a["name"], a) for a in self.agents]
            self._show_agents()
        elif t == "partial":
            chat.partial(info, color, str(ev.get("text") or ""))
        elif t == "speaking":
            self._say(str(ev.get("text", "")), seconds=float(ev.get("seconds") or 0))
        elif t == "models":
            if isinstance(self.screen, ModelScreen) and self.screen.agent == who:
                self.screen.show(ev)
        elif t == "plugins":
            if isinstance(self.screen, PluginScreen):
                self.screen.show(ev)
            if ev.get("note"):
                self.notify(str(ev["note"]), title="Plugins", severity="error" if ev.get("failed") else "information",
                            timeout=10, markup=False)
        elif t == "dequeued":
            chat.sent(str(who), "not sent" if ev.get("dropped") else "")
        elif t == "approval":
            self._show_approval(ev)
        elif t == "approval_result":
            self._approval_done(chat, ev)
        elif t == "user_speaking":
            self.hearing, self.transcribing = True, False
        elif t == "user_quiet":
            self.hearing, self.transcribing = False, bool(ev.get("transcribing"))
        elif t == "barge_in":
            self._say("Go ahead, I'm listening.", keep=CAPTION_S)
        elif t == "ignored":
            self._say(f"Heard “{ev.get('text', '')}”, but no wake word.", keep=CAPTION_S)
        elif t == "log":
            self._log(chat, str(ev.get("message", "")))

    def _new_state(self, ev: dict[str, Any]) -> None:
        new = ev.get("state", self.state)
        if new == "thinking" and self.thinking_since is None:
            self.thinking_since = time.monotonic()
        elif new in ("idle", "listening"):
            self.thinking_since = None
            self.helper = ""
            self.activity = ""
            if self.state not in ("idle", "listening"):
                self._say("")
        if new in ("thinking", "speaking"):
            self.transcribing = False
        self.state = new
        self.active = ev.get("agent")
        self.muted = bool(ev.get("muted"))
        if self.muted:
            self.hearing = self.transcribing = False
            self.level = self.query_one("#viz", StageView).stage.mic = 0.0
        if ev.get("selected"):
            self.selected = ev["selected"]
        self._apply_selection()

    def _approval_done(self, chat: ChatView, ev: dict[str, Any]) -> None:
        if self.approval is not None and self.approval.req.get("id") == ev.get("id"):
            self.close_approval(self.approval)
        if ev.get("auto"):
            return
        text, color, icon = {
            "allow": ("you allowed it", GREEN, "✓"),
            "always": ("allowed for the rest of this call", GREEN, "✓"),
            "deny": ("you said no", RED, "✕"),
            "timeout": ("no answer, so it was skipped", AMBER, "✕"),
        }.get(str(ev.get("decision")), (str(ev.get("decision")), MUTED, "·"))
        chat.line(text, color=color, icon=icon)

    def _error(self, chat: ChatView, message: str, replay: bool) -> None:
        now = time.monotonic()
        repeat = message == self._last_error and now - self._last_error_t < 30
        self._last_error, self._last_error_t = message, now
        chat.abandon("failed")
        if not repeat:
            chat.error(message)
            if not replay:
                self.notify(message[:200], title="Something went wrong", severity="error")

    def _log(self, chat: ChatView, message: str) -> None:
        if message.startswith(("Downloading", "Loading")):
            self._say(message, keep=20)
        elif not message.startswith("HeyAgent ready"):
            chat.line(message)

    def _say(self, text: str, keep: float = 0.0, seconds: float = 0.0) -> None:
        """Put a line under the picture: until further notice, or for `keep` seconds."""
        self.caption = text
        self._caption_until = time.monotonic() + keep if keep else 0.0
        self._said_at, self._said_s = time.monotonic(), seconds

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
        return GREY

    def _label(self, name: str | None) -> str:
        return self._info(name).get("label") or (name or "agent")

    def _effective_state(self) -> str:
        if not self.connected:
            return "offline"
        # Muting only silences the microphone: an agent that works or talks still does.
        if self.muted and self.state in ("idle", "listening"):
            return "muted"
        if self.state in ("idle", "listening"):
            if self.transcribing:
                return "transcribing"
            if self.hearing:
                return "hearing"
        return self.state

    def _render_all(self) -> None:
        try:
            self._render_header()
            self._render_dynamic_now()
        except NoMatches:
            pass  # the window is closing (e.g. the daemon hung up mid-teardown); nothing to draw on

    def _render_header(self) -> None:
        color = self._color_of(self.active or self.selected)
        if self.size.height >= 40:
            self.query_one("#logo", Static).update(logo(color))
        else:
            end = shift(color, 45)
            self.query_one("#logo", Static).update(gradient("● ", color, end) + gradient("HeyAgent", color, end))

    def _render_dynamic(self) -> None:
        try:
            self._render_dynamic_now()
        except NoMatches:
            pass

    def _put(self, where: str, text: Text) -> None:
        """Change a line of text, but only if it is different: every change costs a new layout."""
        widget = self.query_one(where, Static)
        if self._shown.get(where) != text:
            self._shown[where] = text
            widget.update(text)

    def _render_dynamic_now(self) -> None:
        state = self._effective_state()
        now = time.monotonic()
        focus = self.active or self.selected
        info = self._info(focus)
        color = AMBER if state == "approval" else self._color_of(focus)
        calm = state in QUIET
        kind = info.get("type", "")
        self.query_one("#viz", StageView).show(state, mix(GREY, color, 0.30) if calm else color,
                                               STAGE_ICONS.get(kind, kind))
        for where, tint in (("#stage", mix(LINE, color, 0.15 if calm else 0.6)),
                            ("#input", mix(LINE, self._color_of(self.selected), 0.55))):
            if self._borders.get(where) != tint:
                self._borders[where] = tint
                self.query_one(where).styles.border = ("round", tint)

        # What is going on, in two or three words.
        label = Text(justify="center")
        pulse = 0.6 + 0.4 * math.sin(now * 4)
        label.append("○ " if state == "idle" else "✕ " if state in ("offline", "muted") else "● ",
                     style=f"bold {mix(PANEL, GREY if calm else color, 1 if calm else pulse)}")
        label.append(STATE_LABEL.get(state, state.upper()), style=f"bold {MUTED if calm else color}")
        if self.active and state != "offline":
            label.append("  ·  ", style=FAINT).append(self._label(self.active), style=f"bold {TEXT}")
        if self.helper and state == "thinking":
            label.append(" with ", style=FAINT).append(self._label(self.helper),
                                                       style=f"bold {self._color_of(self.helper)}")
        if self.thinking_since and state in ("thinking", "speaking", "approval"):
            spent = int(now - self.thinking_since)
            label.append(f"  {spent // 60}:{spent % 60:02d}", style=FAINT)
        self._put("#stage-label", label)
        self._put("#caption", self._caption(state, info, color, now))

        for i, row in enumerate(self.query(AgentRow)):
            live = self.state if row.agent_name == self.active and self.connected else None
            if live or row.live != live or row.selected != (row.agent_name == self.selected):
                if row.agent_name == self.selected and not row.selected:
                    row.scroll_visible(animate=False)
                row.live, row.selected = live, row.agent_name == self.selected
                row.refresh()
        for tab in self.query(AgentTab):
            live = self.state if tab.agent_name == self.active and self.connected else None
            if tab.live != live or tab.selected != (tab.agent_name == self.selected):
                if tab.agent_name == self.selected and not tab.selected:
                    self.call_after_refresh(tab.scroll_visible, animate=False)
                tab.live, tab.selected = live, tab.agent_name == self.selected
                tab.refresh(layout=True)

        top = Text(justify="right", no_wrap=True)
        ready = sum(1 for a in self.agents if a.get("available", True))
        engine = str(self.snapshot.get("tts") or "").title()
        if self.size.width >= 80:
            top.append(f"{ready} of {len(self.agents)} agents ready", style=MUTED).append("   ")
            top.append(f"{engine} voice", style=MUTED).append("   ")
        top.append(time.strftime("%H:%M"), style=f"bold {TEXT}")
        self._put("#top-info", top)

        self._render_side(info, color)
        # Hearing something comes and goes; the keys shouldn't jump around with it.
        keys = state if state not in ("hearing", "transcribing") else self.state
        self.query_one(KeyBar).show(keys, self.active is not None, self.muted)

    def _caption(self, state: str, info: dict[str, Any], color: str, now: float) -> Text:
        if self._caption_until and now > self._caption_until:
            self._say("")
        t = Text(justify="center")
        room = max(20, self.query_one("#caption").size.width) * max(1, self.query_one("#caption").size.height) - 8
        text = self.caption
        if text and state == "speaking" and self._said_s:
            # Light up the words as they are spoken.
            at = int(len(text) * min(1.0, (now - self._said_at) / self._said_s))
            at = len(text) if at >= len(text) else text.rfind(" ", 0, at + 1) + 1
            start = max(0, at - room // 2) if len(text) > room else 0
            t.append(("…" if start else "") + text[start:at], style=TEXT)
            t.append(text[at:start + room] + ("…" if len(text) > start + room else ""), style=FAINT)
        elif text:
            t.append(text if len(text) <= room else text[: room - 1] + "…", style=MUTED if state in QUIET else TEXT)
        elif state in ("thinking", "approval") and self.activity:
            t.append(self.activity[:room], style=MUTED)
        elif state == "idle":
            if not info.get("available", True):
                t.append(f"{info.get('label')} isn't installed. ", style=MUTED)
                t.append(INSTALL.get(info.get("type", ""), ""), style=TEXT)
            elif self.snapshot.get("mic") is False:
                t.append("No microphone, so type below. ", style=MUTED)
            else:
                t.append("Say ", style=FAINT).append(f"“{wake_phrase(info)}”", style=f"bold {mix(GREY, color, 0.8)}")
                t.append(" to start a call", style=FAINT)
        elif state == "listening":
            t.append("Go ahead, no wake word needed", style=FAINT)
        elif state == "muted":
            t.append("I can't hear you. Press F2 to unmute.", style=FAINT)
        return t

    def _render_side(self, info: dict[str, Any], color: str) -> None:
        t = Text(no_wrap=True, overflow="ellipsis")
        t.append("Mic      ", style=FAINT)
        if self.muted:
            t.append("muted", style=f"bold {RED}")
        elif self.snapshot.get("mic") is False:
            t.append("not found", style=RED)
        else:
            t.append_text(meter(self.level, color, 20))
        t.append("\nModel    ", style=FAINT)
        t.append(info.get("model_name") or "default", style=mix(MUTED, color, 0.5) if info.get("model") else MUTED)
        if info.get("permission_name"):
            t.append("\nAccess   ", style=FAINT)
            t.append(info["permission_name"], style=AMBER if info.get("permission") == APPROVE_ALL else MUTED)
        sid = (info.get("session") or {}).get("session_id")
        t.append("\nSession  ", style=FAINT)
        t.append((sid if len(sid) <= 20 else sid[:19] + "…") if sid else "new", style=MUTED)
        self._put("#side-info", t)

    # ------------------------------------------------------------- approvals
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
        box = self.query_one("#input", MessageBox)
        typing = time.monotonic() - box.typed_at < TYPING_GUARD_S
        who = ev.get("agent")
        self.approval = ApprovalScreen(ev, self._color_of(who), self._info(who), typing=typing)
        self.push_screen(self.approval)
        self.bell()

    def keep_typing(self, event: events.Key) -> None:
        """Pass a key on to the message box that is behind an approval card."""
        box = self.screen_stack[0].query_one("#input", MessageBox)
        if event.key == "backspace":
            box.action_delete_left()
        elif event.is_printable and event.character:
            box.insert_text_at_cursor(event.character)

    # ------------------------------------------------------------- selection
    def _apply_selection(self) -> None:
        if not self.is_mounted:
            return
        try:
            self.query_one("#input", Input).placeholder = f"Message {self._label(self.selected)}"
            self.query_one("#log", ChatView).welcome(self._info(self.selected), self._color_of(self.selected))
        except NoMatches:
            return
        self._render_all()

    @on(AgentClicked)
    def _agent_clicked(self, event: AgentClicked) -> None:
        self.select_agent(event.agent)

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
        if text and not self.connected:
            self.notify("HeyAgent isn't running. Press Ctrl+R to start it.", severity="warning")
            return  # keep the text
        event.input.value = ""
        if text:
            box = self.query_one("#input", MessageBox)
            box.remember(text)
            box.typed_at = 0.0  # done typing: a question may take the keys at once
            self.send({"cmd": "text", "agent": self.selected, "text": text})
            self.query_one("#log", ChatView).follow()

    # ------------------------------------------------------------- actions
    def action_talk(self) -> None:
        self.send({"cmd": "talk", "agent": self.selected})

    def action_stop_speaking(self) -> None:
        # While it talks, silence is enough. While it works, stop the work itself.
        if self.state == "thinking":
            self.send({"cmd": "stop", "cancel": True})
        else:
            self.send({"cmd": "stop"})

    def action_hangup(self) -> None:
        if self.active is None:
            self.query_one("#input", Input).action_end()  # what Ctrl+E does in any other text field
        else:
            self.send({"cmd": "hangup"})

    def action_mute(self) -> None:
        self.send({"cmd": "mute", "value": not self.muted})

    def action_new_session(self) -> None:
        self.send({"cmd": "new_session", "agent": self.selected})
        self.notify(f"Your next message to {self._label(self.selected)} starts fresh", title="New session")

    def action_prev_agent(self) -> None:
        self._cycle(-1)

    def action_next_agent(self) -> None:
        self._cycle(1)

    def action_scroll_chat(self, direction: int) -> None:
        if len(self.screen_stack) > 1:
            return
        chat = self.query_one("#log", ChatView)
        (chat.scroll_page_up if direction < 0 else chat.scroll_page_down)()

    def action_help(self) -> None:
        if isinstance(self.screen, HelpScreen):
            return
        info = self._info(self.selected)
        sid = (info.get("session") or {}).get("session_id")
        resume = {"claude-code": "claude --resume {}", "codex": "codex resume {}", "gemini": "gemini --resume {}",
                  "opencode": "opencode --session {}", "kilo": "kilo --session {}",
                  "cline": "cline --id {}",
                  "copilot": "copilot --resume {}", "qwen": "qwen --resume {}",
                  "droid": "droid --resume {}", "pi": "pi --session {}", "omp": "omp --resume {}",
                  "hermes": "hermes --resume {}"}.get(info.get("type", ""))
        self.push_screen(HelpScreen(resume.format(sid) if resume and sid else None))

    def action_voices(self) -> None:
        voices = self.snapshot.get("voices") or {}
        if not voices:
            self.notify("This voice engine has no voices to choose from", severity="warning")
            return
        if isinstance(self.screen, VoiceScreen):
            return
        used: dict[str, list[tuple[dict[str, Any], str]]] = {}
        for i, a in enumerate(self.agents):
            used.setdefault(a.get("voice") or "", []).append((a, agent_color(a, i)))
        info = self._info(self.selected)
        self.push_screen(VoiceScreen(voices, self.selected, info.get("label", self.selected), info.get("voice"),
                                     self._color_of(self.selected), str(self.snapshot.get("tts") or ""), used))

    def action_models(self) -> None:
        if isinstance(self.screen, (ModelScreen, ApprovalScreen)):
            return
        info = self._info(self.selected)
        self.push_screen(ModelScreen(self.selected, info.get("label", self.selected), info.get("model") or "",
                                     self._color_of(self.selected)))
        self.send({"cmd": "models", "agent": self.selected})

    def action_permission(self) -> None:
        if isinstance(self.screen, (PermissionScreen, ApprovalScreen)):
            return
        info = self._info(self.selected)
        if info.get("permissions"):
            self.push_screen(PermissionScreen(info, self._color_of(self.selected)))

    def action_plugins(self) -> None:
        if isinstance(self.screen, (PluginScreen, ApprovalScreen)):
            return
        self.push_screen(PluginScreen(self._color_of(self.selected)))
        self.send({"cmd": "plugins"})

    def action_reconnect(self) -> None:
        if self.connected or self._start is None:
            return
        self._say("Starting HeyAgent…")

        def start() -> None:
            try:
                self._start()  # type: ignore[misc]
            except Exception as e:
                self.call_from_thread(self._say, str(e))

        threading.Thread(target=start, daemon=True).start()

    def action_bubble(self) -> None:
        """Open the floating bubble, or close it. It has its own process, so it outlives this window."""
        if self._toggle_bubble is None:
            return

        def work() -> None:
            try:
                now_open = self._toggle_bubble()  # type: ignore[misc]
                if now_open is None:
                    return
                note = ("Ctrl+B closes it again. It stays when you close this window.", "Bubble is open", "information"
                        ) if now_open else ("Ctrl+B brings it back.", "Bubble is closed", "information")
            except Exception as e:
                note = (str(e), "No bubble", "error")
            try:
                # No markup: the install command has square brackets in it.
                self.call_from_thread(self.notify, note[0], title=note[1], severity=note[2], markup=False)
            except Exception:
                pass  # the window closed in the meantime

        threading.Thread(target=work, daemon=True, name="bubble-toggle").start()

    def action_shutdown(self) -> None:
        box = self.query_one("#input", Input)
        if getattr(box, "selected_text", ""):
            box.action_cut()  # what Ctrl+X does in any other text field
            return
        if time.monotonic() - self._stop_asked > 3:
            self._stop_asked = time.monotonic()
            self.notify("Press Ctrl+X again to stop HeyAgent. It won't hear “hey” anymore until you start it.",
                        title="Stop HeyAgent?", timeout=3)
            return
        self._leaving = True
        self.send({"cmd": "shutdown"})
        self.exit()

    async def action_quit(self) -> None:
        self._leaving = True
        self.exit()


def run_tui(cfg_path: str | None = None, start: bool = True) -> int:
    from heyagent.daemon import ensure_current, running_version

    if not daemon_running() and not start:
        print("HeyAgent is not running. Start it with `heyagent start`.")
        return 1
    if start:
        if running_version() is None:
            print("Starting HeyAgent in the background...")
        # Also replaces a daemon left running from before an update, which would still run old code.
        ensure_current(cfg_path)
    from heyagent import bubble

    client = ControlClient()
    app = HeyAgentApp(client, connect=ControlClient, start=lambda: ensure_current(cfg_path, log=lambda _m: None),
                      toggle_bubble=lambda: bubble.toggle(cfg_path))
    try:
        app.run()
    finally:
        app.client.close()
    return 0

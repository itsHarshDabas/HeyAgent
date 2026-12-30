"""What the bubble shows, worked out from the daemon's events. No GUI code here, so it is easy to test."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from heyagent.agents.activity import as_request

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
AMBER = "#fbbf24"
HEARING_MAX_S = 12.0  # stop showing "hearing you" if no end of speech ever arrives
GREY = "#7c8aa5"
RED = "#f87171"

# How long a passing note keeps the pill open, in seconds.
SAID_S = 2.8  # what you just said
NOTE_S = 4.0  # what you just changed in the menu
ACTIVITY_S = 4.5  # what the agent just started doing
ERROR_S = 9.0

# Agent type -> icon in heyagent/bubble/icons.py
TYPE_ICONS = {
    "claude-code": "claude",
    "anthropic": "claude",
    "codex": "codex",
    "gemini": "gemini",
    "opencode": "opencode",
    "kilo": "kilo",
    "cline": "cline",
    "copilot": "copilot",
    "qwen": "qwen",
    "droid": "droid",
    "pi": "pi",
    "omp": "omp",
    "hermes": "hermes",
    "openclaw": "openclaw",
    "dsh": "dsh",
}

STATE_LABEL = {
    "idle": "Sleeping",
    "listening": "Listening",
    "hearing": "Hearing you",
    "transcribing": "Got it",
    "thinking": "Thinking",
    "speaking": "Speaking",
    "approval": "Needs your OK",
    "muted": "Muted",
    "offline": "HeyAgent isn't running",
}


@dataclass(frozen=True)
class Pill:
    """What the bubble shows when it opens up."""

    kind: str  # approval, error, speaking, said, activity or hover
    title: str
    text: str
    tone: str = ""  # a color that wins over the agent's
    buttons: tuple[str, ...] = ()


def agent_color(info: dict[str, Any], index: int = 0) -> str:
    return info.get("color") or TYPE_COLORS.get(info.get("type", ""), FALLBACK[index % len(FALLBACK)])


class BubbleModel:
    def __init__(self) -> None:
        self.agents: list[dict[str, Any]] = []
        self.models: dict[str, dict[str, Any]] = {}  # agent -> its last `models` event
        self.plugins: list[dict[str, Any]] = []
        self.selected = ""
        self.active: str | None = None
        self.state = "offline"
        self.muted = False
        self.connected = False
        self.mic = True
        self.hearing = False
        self.hearing_at = 0.0
        self.transcribing = False
        self.level = 0.0  # how loud the microphone is
        self.voice = 0.0  # how loud the agent's voice is
        self.caption = ""
        self.spoken_at = 0.0  # when the caption started playing, and for how long it plays
        self.spoken_s = 0.0
        self.said = ("", "", 0.0)  # title, your words, until when they show
        self.activity = ("", 0.0)  # what the agent is doing, until when it shows
        self.busy = ""  # which agent that is: one agent can put another to work
        self.error = ("", "", 0.0)  # title, message, until when it shows
        self.working_since = 0.0
        self.approval: dict[str, Any] | None = None
        self.approval_at = 0.0
        self.approval_heard = ""  # an answer to the question that was neither yes nor no
        self.switched_at = 0.0  # when the agent last changed, for the strip of agents

    # ------------------------------------------------------------------ daemon link
    def connect(self, hello: dict[str, Any]) -> None:
        self.disconnect()
        self.connected = True
        self.agents = list(hello.get("agents", []))
        self.selected = hello.get("selected") or (self.agents[0]["name"] if self.agents else "")
        self.active = hello.get("active")
        self.state = hello.get("state", "idle")
        self.muted = bool(hello.get("muted"))
        self.mic = bool(hello.get("mic", True))
        self.working_since = time.monotonic() if self.state == "thinking" else 0.0
        if hello.get("approval"):
            self._ask({"type": "approval", **hello["approval"]})

    def disconnect(self) -> None:
        self.connected = False
        self.state = "offline"
        self.approval = None
        self.caption = ""
        self.hearing = self.transcribing = False
        self.level = self.voice = 0.0
        self.said, self.activity, self.error = ("", "", 0.0), ("", 0.0), ("", "", 0.0)

    def _ask(self, req: dict[str, Any]) -> None:
        self.approval, self.approval_at, self.approval_heard = req, time.monotonic(), ""

    def _name(self, ev: dict[str, Any]) -> str:
        return self.label(ev.get("agent") or None)

    def apply(self, ev: dict[str, Any]) -> None:
        t = ev.get("type")
        if t == "level":
            self.level = float(ev.get("value") or 0.0)
            self.voice = float(ev.get("voice") or 0.0)
            return
        if ev.get("replay") and t not in ("state", "snapshot"):
            return  # old history the daemon sends on connect: not happening now
        now = time.monotonic()
        if t == "state":
            before = self.focus
            self.state = ev.get("state", self.state)
            self.active = ev.get("agent")
            self.muted = bool(ev.get("muted"))
            if ev.get("selected"):
                self.selected = ev["selected"]
            if self.state not in ("listening", "idle"):
                self.hearing = self.transcribing = False
            if self.state in ("listening", "idle"):
                self.working_since, self.activity = 0.0, ("", 0.0)
            elif self.state == "thinking" and not self.working_since:
                self.working_since = now
            if self.state != "speaking":
                self.caption = ""
            if self.focus != before and not ev.get("replay"):
                self.switched_at = now
        elif t == "snapshot":
            self.mic = bool(ev.get("mic", self.mic))
            by_name = {a["name"]: a for a in ev.get("agents", [])}
            if by_name:
                self.agents = [by_name.get(a["name"], a) for a in self.agents] or list(by_name.values())
        elif t == "models":
            self.models[str(ev.get("agent"))] = ev
        elif t == "plugins":
            self.plugins = list(ev.get("plugins") or [])
            if ev.get("failed"):
                self.error = ("PLUGINS", str(ev.get("note")), now + ERROR_S + len(str(ev.get("note"))) / 30)
            elif ev.get("note"):
                self._note("Plugins", str(ev["note"]))
        elif t == "speaking":
            self.caption = str(ev.get("text") or "")
            self.spoken_at, self.spoken_s = now, float(ev.get("seconds") or 0.0)
            self.said = ("", "", 0.0)
        elif t in ("user_speaking", "barge_in"):
            # Also while sleeping: you see the mic hears you before the wake word is checked.
            self.hearing, self.transcribing = True, False
            self.hearing_at = now
            self.caption = ""
            self.said = ("", "", 0.0)
        elif t == "user_quiet":
            self.hearing, self.transcribing = False, bool(ev.get("transcribing"))
            self.hearing_at = now
        elif t in ("ignored", "wake", "sleep"):
            self.hearing = self.transcribing = False
        elif t == "transcript" and ev.get("role") == "user":
            self.hearing = self.transcribing = False
            text = str(ev.get("text") or "")
            if self.approval:
                self.approval_heard = text
            title = f"You · waiting for {self._name(ev)}" if ev.get("queued") else "You"
            self.said = (title.upper(), text, now + SAID_S)
        elif t == "activity":
            self.activity = (str(ev.get("text") or ""), now + ACTIVITY_S)
            self.busy = str(ev.get("agent") or "")
        elif t == "error":
            title = f"{self._name(ev)} had a problem" if ev.get("agent") else "Something went wrong"
            text = str(ev.get("message") or "")
            self.error = (title.upper(), text, now + ERROR_S + len(text) / 30)
        elif t == "approval":
            self._ask(ev)
        elif t == "approval_result":
            if self.approval and self.approval.get("id") == ev.get("id"):
                self.approval = None

    # ------------------------------------------------------------------ what to draw
    @property
    def focus(self) -> str:
        return self.active or self.selected

    def info(self, name: str | None = None) -> dict[str, Any]:
        name = name if name is not None else self.focus
        for a in self.agents:
            if a["name"] == name:
                return a
        return {"name": name or "agent", "label": name or "agent", "type": ""}

    def color(self, name: str | None = None) -> str:
        name = name if name is not None else self.focus
        for i, a in enumerate(self.agents):
            if a["name"] == name:
                return agent_color(a, i)
        return GREY

    def icon(self, name: str | None = None) -> str:
        return TYPE_ICONS.get(self.info(name).get("type", ""), "claude")

    def label(self, name: str | None = None) -> str:
        info = self.info(name)
        return info.get("label") or info.get("name") or "agent"

    @property
    def effective_state(self) -> str:
        if not self.connected:
            return "offline"
        if self.approval:
            return "approval"
        if self.state in ("thinking", "speaking"):
            return self.state  # muting is about the microphone: the agent works on
        if self.muted:
            return "muted"
        if self.state in ("listening", "idle") and (self.hearing or self.transcribing):
            if time.monotonic() - self.hearing_at < HEARING_MAX_S:
                return "hearing" if self.hearing else "transcribing"
            self.hearing = self.transcribing = False
        return self.state

    @property
    def display_color(self) -> str:
        return AMBER if self.effective_state == "approval" else self.color()

    @property
    def expanded(self) -> bool:
        """The bubble stretches into a pill when there's something to read."""
        return self.pill() is not None

    def pill(self, hover: bool = False, now: float | None = None) -> Pill | None:
        """What to open up for, most important first. None: stay round.

        `hover`: the mouse rests on the bubble, which also opens it and brings out the buttons.
        """
        now = time.monotonic() if now is None else now
        state = self.effective_state
        if state == "approval" and self.approval:
            once = self.approval.get("once")
            return Pill("approval", *self.pill_text(), AMBER, ("allow", "deny") if once else ("allow", "always", "deny"))
        title, text, until = self.error
        if text and now < until:
            return Pill("error", title, text, RED, ("dismiss",))
        buttons = self.controls() if hover else ()
        if state == "speaking" and self.caption:
            return Pill("speaking", *self.pill_text(), buttons=buttons)
        title, text, until = self.said
        if text and now < until:
            return Pill("said", title, text, buttons=buttons)
        text, until = self.activity
        if state == "thinking" and text and (hover or now < until):
            return Pill("activity", f"{self.label(self.busy or None)} · working".upper(), text, buttons=buttons)
        if hover:
            title = "HeyAgent isn't running" if state == "offline" else self.label()
            if state != "offline" and self.info().get("model"):
                title += f" · {self.info().get('model_name')}"
            return Pill("hover", title.upper(), self.hint(), buttons=buttons)
        return None

    def controls(self) -> tuple[str, ...]:
        """The buttons that make sense right now."""
        state = self.effective_state
        if state == "offline":
            return ()
        mic = ("unmute" if self.muted else "mute",)
        if state in ("thinking", "speaking"):
            return (*mic, "stop")
        return (*mic, "hangup") if self.active else mic

    def hint(self) -> str:
        """One line on what is going on and what a click does."""
        state = self.effective_state
        if state == "idle":
            if not self.mic:
                return "No microphone found. You can still type in the HeyAgent window."
            wake = (self.info().get("wake_words") or [self.focus])[0]
            return f"Click to talk, or say “Hey {str(wake).title()}”"
        return {
            "offline": "Click to start it",
            "listening": "Listening. Just start talking.",
            "hearing": "Hearing you…",
            "transcribing": "Got it, one moment…",
            "thinking": "Thinking…",
            "speaking": "Speaking. Click to stop the voice.",
            "muted": "Your mic is off. Click to turn it on and talk.",
        }.get(state, STATE_LABEL.get(state, state))

    def spoken(self, now: float | None = None) -> float:
        """How much of the caption was spoken so far, 0 to 1."""
        if self.spoken_s <= 0:
            return 1.0
        now = time.monotonic() if now is None else now
        return max(0.0, min(1.0, (now - self.spoken_at) / self.spoken_s))

    def time_left(self) -> float | None:
        """Seconds until the open question counts as a no."""
        expires = (self.approval or {}).get("expires")
        return max(0.0, float(expires) - time.time()) if expires else None

    def dismiss(self) -> None:
        self.error = ("", "", 0.0)

    def strip_visible(self, now: float | None = None, seconds: float = 1.8) -> bool:
        now = time.monotonic() if now is None else now
        return len(self.agents) > 1 and now - self.switched_at < seconds

    def pill_text(self) -> tuple[str, str]:
        """(small title, main line) for the pill."""
        if self.effective_state == "approval" and self.approval:
            who = self.approval.get("label") or self.label(self.approval.get("agent"))
            summary = self.approval.get("summary") or f"use {self.approval.get('tool') or 'a tool'}"
            return f"{who} wants to".upper(), f"{as_request(str(summary))}?"
        return f"{self.label()} · speaking".upper(), self.caption

    # ------------------------------------------------------------------ switching
    def cycle(self, step: int) -> list[dict[str, Any]]:
        """Commands that move to the next (step=1) or previous (step=-1) agent.

        In a call, the call moves to the new agent, so you keep talking without saying its name.
        Otherwise it only changes which agent "talk" and typed messages go to.
        """
        names = [a["name"] for a in self.agents]
        if not names or not self.connected:  # nobody would hear of it, so don't pretend
            return []
        cur = self.focus if self.focus in names else names[0]
        target = names[(names.index(cur) + step) % len(names)]
        if target == cur:
            return []
        self.selected = target
        self.switched_at = time.monotonic()
        if self.active:
            self.active = target
            return [{"cmd": "select", "agent": target}, {"cmd": "talk", "agent": target}]
        return [{"cmd": "select", "agent": target}]

    def click(self) -> list[dict[str, Any]]:
        """A click on the bubble: interrupt while speaking, otherwise start talking to the agent."""
        state = self.effective_state
        if state == "speaking":
            return [{"cmd": "stop"}]
        if state == "muted":
            return [{"cmd": "mute", "value": False}, {"cmd": "talk", "agent": self.focus}]
        return [{"cmd": "talk", "agent": self.focus}] if state == "idle" else []

    def press(self, button: str) -> list[dict[str, Any]]:
        """A click on one of the buttons."""
        if button in ("allow", "always", "deny"):
            return [{"cmd": "approval_decide", "id": self.approval.get("id"), "decision": button}] if self.approval else []
        if button == "dismiss":
            self.dismiss()
            return []
        return {
            "mute": [{"cmd": "mute", "value": True}],
            "unmute": [{"cmd": "mute", "value": False}],
            "stop": [{"cmd": "stop", "cancel": self.effective_state == "thinking"}],
            "hangup": [{"cmd": "hangup"}],
        }[button]

    def new_session(self) -> list[dict[str, Any]]:
        self._note("New session", f"Your next message to {self.label()} starts fresh.")
        return [{"cmd": "new_session", "agent": self.focus}]

    def permit(self, mode: str) -> list[dict[str, Any]]:
        """Change what the agent in use may do."""
        if mode == self.info().get("permission"):
            return []
        about = next((p for p in self.info().get("permissions") or [] if p["id"] == mode), None)
        if about:
            self._note(f"{self.label()} · {about['label']}", f"{about['about']}.")
        return [{"cmd": "set_permission", "agent": self.focus, "mode": mode}]

    def _note(self, title: str, text: str) -> None:
        self.said = (title.upper(), text, time.monotonic() + NOTE_S)

    def model_menu(self) -> list[tuple[str, list[tuple[str, str]]]]:
        """[(heading, [(model id, what to call it)])] for the agent in use. The default has no heading."""
        groups: dict[str, list[tuple[str, str]]] = {"": [("", "Default")]}
        for m in self.models.get(self.focus, {}).get("models") or []:
            groups.setdefault(m.get("group") or self.label(), []).append((m["id"], m["label"]))
        current = self.info().get("model") or ""
        if current and not any(current == i for rows in groups.values() for i, _ in rows):
            groups[""].append((current, str(self.info().get("model_name") or current)))
        return list(groups.items())

    def plugin_menu(self) -> list[tuple[str, list[dict[str, Any]]]]:
        """[(what to call it, what to send)] with nothing to send for what can't be picked now."""
        out = []
        for p in self.plugins:
            do = {"available": "install", "installed": "open"}.get(p["state"])
            text = {"available": f"Install {p['label']}", "installed": f"Open {p['label']}",
                    "soon": f"{p['label']} (coming soon)"}.get(p["state"], f"{p['label']} ({p['state']}…)")
            out.append((text, [{"cmd": "plugin", "do": do, "id": p["id"]}] if do else []))
        return out

    def pick(self, name: str) -> list[dict[str, Any]]:
        """Switch straight to one agent."""
        names = [a["name"] for a in self.agents]
        if name not in names or self.focus not in names:
            return []
        return self.cycle(names.index(name) - names.index(self.focus))

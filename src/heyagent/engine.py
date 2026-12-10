"""The voice loop: listen -> wake -> transcribe -> agent -> speak, with barge-in.

States:
  idle      waiting for "Hey <agent>" (only the cheap VAD runs until someone speaks)
  listening in a conversation, waiting for the user's next turn (no wake word needed)
  thinking  the agent is working on a reply
  speaking  the reply is being spoken
"""

from __future__ import annotations

import queue
import threading
import time
from typing import Any

import numpy as np

from heyagent.agents import Agent, AgentError, build_agents
from heyagent.agents.activity import as_request
from heyagent.events import EventBus
from heyagent.sessions import SessionStore
from heyagent.speech.audio import Microphone, Player, Speaker, chime, pick
from heyagent.speech.stt import STT, build_stt
from heyagent.speech.tts import TTS, agent_voice, build_tts
from heyagent.speech.vad import Segmenter, rms
from heyagent.speech.wake import OpenWakeWordDetector, is_end_phrase, match_wake

YES_WORDS = {"yes", "yeah", "yea", "ya", "yah", "yep", "yup", "yess", "aye", "sure", "ok", "okay", "okey", "k", "kk",
             "approve", "approved", "allow", "allowed", "accept", "fine", "alright", "affirmative", "correct",
             "absolutely", "definitely", "certainly", "proceed", "continue", "confirm", "confirmed", "granted",
             "mhm", "haan", "haa", "han", "theek", "thik"}
# Only count as a yes when they're (nearly) the whole answer: "perfect" yes, "good question, but..." no.
SHORT_YES_WORDS = {"good", "great", "cool", "perfect", "right", "nice", "go", "please", "do"}
_FILLER = {"that's", "thats", "that", "is", "it", "very", "so", "sounds", "just", "then", "ahead"}
YES_PHRASES = ("go ahead", "go for it", "go on", "do it", "please do", "yes please", "sounds good", "looks good",
               "ship it", "run it", "let's go", "lets go", "make it so", "all good", "of course", "for sure",
               "fair enough", "uh huh", "uh-huh", "mm hmm", "mm-hmm", "why not", "no problem", "no worries",
               "not a problem", "don't mind", "dont mind", "do not mind", "kar do", "karo")
NO_WORDS = {"no", "nope", "nah", "don't", "dont", "stop", "cancel", "deny", "denied", "wait", "hold", "negative",
            "never", "skip", "abort", "reject", "refuse", "nahi", "mat"}
NO_PHRASES = ("not now", "not yet", "do not", "hang on")
ALWAYS_PHRASES = ("always", "don't ask", "dont ask", "every time", "for the rest", "stop asking")


def classify_approval(text: str) -> str | None:
    """'yes' / 'sure, go ahead' / 'yeah no problem' -> allow, 'no wait' -> deny, 'yes always' -> always, else None.

    Friendly phrases that contain a "no" word ("no problem", "why not", "I don't mind") are taken out
    first, so they count as a yes. Any remaining no word wins over a yes ("yes, wait" is a no): a
    missed yes costs a second try, a wrong yes runs something the user didn't want.
    """
    low = " ".join(text.lower().replace("’", "'").replace("-", " ").split())
    low = low.replace("uh huh", "uh-huh").replace("mm hmm", "mm-hmm")
    if not low.strip(" .,!?;:"):
        return None
    if any(p in low for p in ALWAYS_PHRASES) and not low.startswith(("no", "nope", "nah")):
        return "always"
    plain = " " + " ".join(w.strip(".,!?;:\"'") for w in low.split()) + " "
    said_yes_phrase = False
    for p in YES_PHRASES:
        if f" {p} " in plain:
            said_yes_phrase = True
            plain = plain.replace(f" {p} ", " ")
    words = plain.split()
    if any(f" {p} " in f" {' '.join(words)} " for p in NO_PHRASES) or any(w in NO_WORDS for w in words):
        return "deny"
    if said_yes_phrase or any(w in YES_WORDS for w in words):
        return "allow"
    if words and any(w in SHORT_YES_WORDS for w in words) and all(w in SHORT_YES_WORDS | _FILLER for w in words):
        return "allow"
    return None


def _echo_of(heard: str, said: str) -> bool:
    """True when `heard` is just our own words picked up by the mic (speakers, no headphones)."""
    h = [w.strip(".,!?;:\"'").lower() for w in heard.split()]
    h = [w for w in h if w]
    s = {w.strip(".,!?;:\"'").lower() for w in said.split()}
    return len(h) >= 2 and all(w in s for w in h)


APPROVAL_HINT = "Yes. No. Yeah, go ahead. Sure, do it. Nope, wait. Yes, always."
APPROVAL_MIN_SPEECH_MS = 100  # a crisp "yes" is shorter than the normal 250 ms floor
ECHO_HOLD_S = 0.6  # after we stop talking, the room (and the output buffer) still carries our voice


GOODBYES = ["Talk soon.", "Okay, I'm here if you need me.", "Catch you later."]
ACKS = ["Yeah?", "I'm here.", "What's up?", "Go ahead."]


class Engine:
    def __init__(self, cfg: dict[str, Any], bus: EventBus | None = None,
                 sessions: SessionStore | None = None, audio: bool = True) -> None:
        self.cfg = cfg
        self.bus = bus or EventBus()
        self.sessions = sessions or SessionStore()
        self.agents: dict[str, Agent] = build_agents(cfg, self.sessions)
        if not self.agents:
            raise RuntimeError("No agents configured")
        g = cfg["general"]
        self.selected: str = g.get("default_agent") if g.get("default_agent") in self.agents else next(iter(self.agents))
        self.active: str | None = None  # agent in conversation, None when idle
        self.state = "idle"
        self.muted = False
        self.audio_enabled = audio
        self._commands: queue.Queue[dict[str, Any]] = queue.Queue()
        self._stop = threading.Event()
        self._turn_thread: threading.Thread | None = None
        self._turn_agent: Agent | None = None
        self._last_activity = time.monotonic()
        self._pending_text: list[str] = []
        self._approvals: list[dict[str, Any]] = []  # queued approval requests, first is current
        self._always: dict[str, set[str]] = {}  # agent -> tools the user said "always" to this call
        self._level_t = 0.0
        self._min_speech_ms = int(cfg["audio"]["min_speech_ms"])
        self._spoke_at = 0.0  # last time our own voice was playing (echo guard)
        self._seg_over_us = False  # the current utterance started while we were (just) talking
        self._approval_said = ""  # what we said while asking, to spot it echoing back

        a = cfg["audio"]
        self.segmenter = Segmenter(
            sample_rate=a["sample_rate"], frame_ms=a["frame_ms"], threshold=a["vad_threshold"],
            ratio=a["vad_ratio"], silence_ms=a["silence_ms"], min_speech_ms=a["min_speech_ms"],
            max_utterance_s=a["max_utterance_s"],
        )
        self.mic: Microphone | None = None
        self.player = Player(a.get("output_device"))
        self.tts: TTS = build_tts(cfg, log=lambda m: self.bus.emit("log", message=m))
        self.speaker = Speaker(self.tts, self.player, on_event=self._speaker_event)
        self._stt: STT | None = None
        self._wake_stt: STT | None = None
        self.oww: OpenWakeWordDetector | None = None
        w = cfg["wake"]
        if w["engine"] == "openwakeword":
            self.oww = OpenWakeWordDetector(w.get("openwakeword_models", {}), w.get("openwakeword_threshold", 0.5))
        self.wake_words = {name: ag.wake_words for name, ag in self.agents.items()}

    # ---------------------------------------------------------------- helpers
    def stt_hint(self) -> str:
        """Prime Whisper with the agents' names: it then writes "Claude", not "cloud" or "clod"."""
        names: list[str] = []
        for a in self.agents.values():
            for n in (a.label.split(" (")[0], a.wake_words[0].title() if a.wake_words else ""):
                if n and n.lower() not in {x.lower() for x in names}:
                    names.append(n)
        if not names:
            return ""
        listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
        return f"A voice call with the AI assistants {listed}."

    @property
    def stt(self) -> STT:
        if self._stt is None:
            self._stt = build_stt(self.cfg)
            self._stt.hint = self.stt_hint()
        return self._stt

    @property
    def wake_stt(self) -> STT:
        if self._wake_stt is None:
            s = self.cfg["stt"]
            if s["backend"] == "faster-whisper" and s["wake_model"] == s["model"]:
                self._wake_stt = self.stt
            else:
                self._wake_stt = build_stt(self.cfg, wake=True)
                self._wake_stt.hint = self.stt_hint()
        return self._wake_stt

    def _set_state(self, state: str) -> None:
        if state != self.state:
            self.state = state
            self.bus.emit("state", state=state, agent=self.active, selected=self.selected, muted=self.muted)

    def _speaker_event(self, kind: str, **data: Any) -> None:
        self.bus.emit(kind, agent=self.active, **data)

    def voice_for(self, name: str) -> str | None:
        return agent_voice(self.cfg, name, self.cfg["agents"].get(name, {}))

    def _chime(self, kind: str) -> None:
        if self.cfg["general"].get("chimes", True) and self.audio_enabled:
            self.speaker.play_audio(chime(kind), 24000)

    def snapshot(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "active": self.active,
            "selected": self.selected,
            "muted": self.muted,
            "agents": [
                {
                    "name": n,
                    "label": a.label,
                    "type": a.type_name,
                    "wake_words": a.wake_words,
                    "voice": self.voice_for(n),
                    "session": self.sessions.info(n),
                    "available": a.check()[0],
                    "detail": a.check()[1],
                }
                for n, a in self.agents.items()
            ],
            "voices": dict(getattr(self.tts, "voices", {}) or {}),
            "approval": self.pending_approval(),
            "tts": self.tts.name,
        }

    # --------------------------------------------------------------- commands
    def command(self, cmd: dict[str, Any]) -> None:
        """Thread-safe: queue a command for the engine loop."""
        self._commands.put(cmd)

    def _handle_command(self, cmd: dict[str, Any]) -> None:
        c = cmd.get("cmd")
        agent = cmd.get("agent") or self.selected
        if c == "talk":  # push-to-talk / manual wake
            if agent in self.agents:
                self.selected = agent
                self._start_conversation(agent, greet=False)
        elif c == "text":
            text = (cmd.get("text") or "").strip()
            if text and self._approvals:
                # A typed message while a permission question is open answers that question, instead
                # of queueing behind an agent that is blocked waiting for the answer.
                self._typed_approval_answer(text)
            elif text and agent in self.agents:
                self.selected = agent
                self._start_conversation(agent, greet=False, chime_=False)
                self._submit(text)
        elif c == "stop":
            self.speaker.stop()
            if cmd.get("cancel") and self._turn_agent:
                self._turn_agent.cancel()
        elif c == "hangup":
            self._end_conversation(say_bye=False)
        elif c == "mute":
            self.muted = bool(cmd.get("value", not self.muted))
            self.segmenter.reset()
            self.bus.emit("state", state=self.state, agent=self.active, selected=self.selected, muted=self.muted)
        elif c == "select":
            if agent in self.agents:
                self.selected = agent
                self.bus.emit("state", state=self.state, agent=self.active, selected=self.selected, muted=self.muted)
        elif c == "new_session":
            if agent in self.agents:
                self.agents[agent].new_session()
                self.bus.emit("log", message=f"Started a fresh session for {self.agents[agent].label}")
                self.bus.emit("snapshot", **self.snapshot())
        elif c == "preview_voice":
            voice = cmd.get("voice") or self.voice_for(agent)
            self.speaker.stop()
            self.speaker.say(cmd.get("text") or f"Hi, I'm {voice}. This is how I sound on a call.", voice)
        elif c == "approval_request":
            self._approval_request(cmd)
        elif c == "approval_decide":
            self._approval_resolve(cmd.get("id"), cmd.get("decision", "deny"))
        elif c == "approval_cancel":
            if self._approvals and self._approvals[0].get("id") == cmd.get("id"):
                self._approvals.pop(0)
                self.bus.emit("approval_result", id=cmd.get("id"), decision="timeout")
                self._next_approval()
            else:
                self._approvals = [a for a in self._approvals if a.get("id") != cmd.get("id")]
        elif c == "set_voice":
            voice = cmd.get("voice")
            if agent in self.agents and voice:
                from heyagent import config as config_mod

                self.cfg["agents"][agent]["voice"] = voice
                config_mod.save_pref(["agents", agent, "voice"], voice)
                if self.active == agent:
                    self.speaker.voice = voice
                self.bus.emit("log", message=f"{self.agents[agent].label} now speaks as {voice}")
                self.bus.emit("snapshot", **self.snapshot())
        elif c == "say":
            self.speaker.say(cmd.get("text", ""), cmd.get("voice") or self.voice_for(agent))
        elif c == "turn_done":
            if not (self._turn_thread and self._turn_thread.is_alive() and self._turn_agent
                    and self._turn_agent.name == agent):
                self._drop_approvals(agent)
        elif c == "snapshot":
            self.bus.emit("snapshot", **self.snapshot())
        elif c == "audio":
            self._remote_audio(cmd, agent)
        elif c == "shutdown":
            self._stop.set()

    def _remote_audio(self, cmd: dict[str, Any], agent: str) -> None:
        """Push-to-talk from the phone (HeyRemote): handled like speech from the PC mic, except no
        wake word is needed, since holding the button already says who you're talking to."""
        from heyagent.speech.remote_audio import decode

        try:
            audio = decode(str(cmd.get("data") or ""), int(self.cfg["audio"]["sample_rate"]))
        except ValueError as e:
            self.bus.emit("error", message=str(e))
            return
        if audio.size == 0:
            return
        if self.active is None and not self._approvals and agent in self.agents:
            self._start_conversation(agent, greet=False, chime_=False)
        self._last_activity = time.monotonic()
        try:
            self._on_utterance(audio)
        except Exception as e:
            self.bus.emit("error", message=f"Speech recognition failed: {e}")

    # ------------------------------------------------------------- approvals
    def _approval_request(self, req: dict[str, Any]) -> None:
        agent = req.get("agent") or self.active or self.selected
        req["agent"] = agent
        if req.get("tool") in self._always.get(agent, set()):
            self.bus.emit("approval_result", id=req.get("id"), decision="allow", auto=True)
            self.bus.emit("activity", agent=agent, text=f"{req.get('summary')} (auto-approved)")
            return
        self._approvals.append(req)
        if len(self._approvals) == 1:
            self._ask_current_approval()

    def _ask_current_approval(self) -> None:
        req = self._approvals[0]
        agent = req["agent"]
        label = self.agents[agent].label if agent in self.agents else agent
        summary = str(req.get("summary") or f"use {req.get('tool')}")
        # No yes-word in the question itself: with speakers instead of headphones the mic can hear it.
        question = f"{label} wants to {as_request(summary)}. Yes or no?"
        self._approval_said = question
        self.bus.emit("approval", id=req.get("id"), agent=agent, label=label, tool=req.get("tool"),
                      summary=summary, detail=req.get("detail", ""))
        if self.active is None and agent in self.agents:
            self._start_conversation(agent, greet=False)
        self.speaker.say(question, self.voice_for(agent))
        self._last_activity = time.monotonic()

    def _typed_approval_answer(self, text: str) -> None:
        req = self._approvals[0]
        self.bus.emit("transcript", role="user", agent=req["agent"], text=text)
        decision = classify_approval(text)
        if decision:
            self._approval_resolve(req.get("id"), decision)
        else:
            self._approval_resolve(req.get("id"), "deny",
                                   message=f"The user didn't approve this. Instead they said: {text}")

    def _transcribe_answer(self, audio: np.ndarray, sr: int) -> str:
        """Transcribe a reply to an approval question, with Whisper primed for yes/no words."""
        try:
            return self.stt.transcribe(audio, sr, hint=APPROVAL_HINT)
        except TypeError:  # a custom STT without the hint argument
            return self.stt.transcribe(audio, sr)

    def _voice_approval_answer(self, audio: np.ndarray, sr: int) -> None:
        req = self._approvals[0]
        text = self._transcribe_answer(audio, sr)
        if not text:
            return
        if self._seg_over_us and _echo_of(text, self._approval_said):
            self.bus.emit("ignored", text=text)  # our own question, heard through the speakers
            return
        self.bus.emit("transcript", role="user", agent=req["agent"], text=text)
        decision = classify_approval(text)
        if decision:
            self._approval_resolve(req.get("id"), decision)
            return
        if not req.get("reprompted"):
            # Ask again once; after that stay quiet and keep listening (Y / N still work).
            req["reprompted"] = True
            again = "Sorry, I didn't catch that. Yes or no? You can also press Y."
            self._approval_said = f"{self._approval_said} {again}"
            self.speaker.say(again, self.voice_for(req["agent"]))
        self.bus.emit("log", message=f'Not sure if "{text}" was a yes or a no. Say yes or no, or press Y / N.')

    def _drop_approvals(self, agent: str) -> None:
        """Forget questions whose asker is gone (its turn ended or was cancelled)."""
        stale = [a for a in self._approvals if a.get("agent") == agent]
        if not stale:
            return
        current = self._approvals[0] if self._approvals else None
        self._approvals = [a for a in self._approvals if a.get("agent") != agent]
        for a in stale:
            self.bus.emit("approval_result", id=a.get("id"), agent=agent, decision="timeout")
        if current in stale:
            self._next_approval()

    def pending_approval(self) -> dict[str, Any] | None:
        if not self._approvals:
            return None
        req = self._approvals[0]
        label = self.agents[req["agent"]].label if req.get("agent") in self.agents else req.get("agent")
        return {"id": req.get("id"), "agent": req.get("agent"), "label": label, "tool": req.get("tool"),
                "summary": str(req.get("summary") or f"use {req.get('tool')}"), "detail": req.get("detail", "")}

    def _approval_resolve(self, rid: str | None, decision: str, message: str | None = None) -> None:
        if not self._approvals:
            return
        idx = next((i for i, a in enumerate(self._approvals) if a.get("id") == rid), 0 if rid is None else -1)
        if idx < 0:
            return
        req = self._approvals.pop(idx)
        agent = req["agent"]
        if decision == "always":
            self._always.setdefault(agent, set()).add(req.get("tool"))
        if decision == "deny" and not message:
            message = "The user said no. Ask them what they'd like instead."
        self.bus.emit("approval_result", id=req.get("id"), agent=agent, decision=decision, message=message)
        if decision in ("allow", "always", "deny"):
            self._chime("deny" if decision == "deny" else "allow")
        self.speaker.say({"allow": "Got it.", "always": "Got it, I won't ask again this call.",
                          "deny": "Got it, I won't."}.get(decision, "Got it."), self.voice_for(agent))
        self._last_activity = time.monotonic()
        if idx == 0:
            self._next_approval()

    def _next_approval(self) -> None:
        if self._approvals:
            self._ask_current_approval()

    # ---------------------------------------------------------- conversation
    def _start_conversation(self, agent: str, greet: bool = True, chime_: bool = True) -> None:
        switching = self.active is not None and self.active != agent
        self.active = agent
        self.selected = agent
        self.speaker.voice = self.voice_for(agent)
        self._last_activity = time.monotonic()
        if chime_:
            self._chime("wake")
        if greet:
            self.speaker.say(pick(ACKS) if not switching else f"{self.agents[agent].label} here.")
        self.bus.emit("wake", agent=agent, label=self.agents[agent].label)
        self._set_state("listening")

    def _end_conversation(self, say_bye: bool = True) -> None:
        if self.active is None:
            return
        if say_bye:
            self.speaker.say(pick(GOODBYES))
        self.bus.emit("sleep", agent=self.active)
        self._always.pop(self.active, None)
        self.active = None
        self._chime("sleep")
        self._set_state("idle")

    def _submit(self, text: str) -> None:
        if self._turn_thread and self._turn_thread.is_alive():
            # The agent is still working; send this right after.
            self._pending_text.append(text)
            self.bus.emit("transcript", role="user", agent=self.active, text=text, queued=True)
            return
        agent = self.agents[self.active or self.selected]
        self.bus.emit("transcript", role="user", agent=agent.name, text=text)
        self._set_state("thinking")
        self._turn_thread = threading.Thread(target=self._run_turn, args=(agent, text), daemon=True, name="agent-turn")
        self._turn_thread.start()

    def _run_turn(self, agent: Agent, text: str) -> None:
        self._turn_agent = agent
        voice = self.voice_for(agent.name)
        got_text = threading.Event()
        filler_after = float(self.cfg["general"].get("thinking_filler_after", 0) or 0)
        if filler_after > 0:
            def filler() -> None:
                if not got_text.wait(filler_after) and self.state == "thinking" and self.active == agent.name:
                    self.speaker.say(pick(self.cfg["general"].get("thinking_fillers", [])), voice)
            threading.Thread(target=filler, daemon=True).start()

        def on_chunk(chunk: str) -> None:
            got_text.set()
            self.speaker.feed(chunk, voice)
            self.bus.emit("partial", agent=agent.name, text=chunk)

        started = time.monotonic()
        try:
            def on_activity(desc: str) -> None:
                self.bus.emit("activity", agent=agent.name, text=desc)

            reply = agent.ask(text, on_chunk=on_chunk, on_activity=on_activity)
            self.speaker.flush(voice)
            self.bus.emit("transcript", role="agent", agent=agent.name, text=reply,
                          seconds=round(time.monotonic() - started, 1), session=agent.session_id)
        except AgentError as e:
            got_text.set()
            self.speaker.flush(voice)
            self.bus.emit("error", agent=agent.name, message=str(e))
            self.speaker.say("Sorry, something went wrong on my side. Check the HeyAgent window.", voice)
        except Exception as e:  # never let one bad turn kill the daemon
            got_text.set()
            self.bus.emit("error", agent=agent.name, message=f"{type(e).__name__}: {e}")
        finally:
            got_text.set()
            self._turn_agent = None
            self.command({"cmd": "turn_done", "agent": agent.name})
            self._last_activity = time.monotonic()
            self.bus.emit("snapshot", **self.snapshot())
            if self._pending_text:
                queued = " ".join(self._pending_text)
                self._pending_text.clear()
                self.command({"cmd": "text", "agent": agent.name, "text": queued})

    def _on_utterance(self, audio: np.ndarray) -> None:
        sr = self.cfg["audio"]["sample_rate"]
        w = self.cfg["wake"]
        if self._approvals:
            self._voice_approval_answer(audio, sr)
            return
        if self.active is None:
            if w["engine"] != "whisper":
                return
            if len(audio) / sr > w.get("max_wake_utterance_s", 8):
                return  # long speech without a wake word: someone else talking
            self.bus.emit("hearing")
            heard = self.wake_stt.transcribe(audio, sr)
            m = match_wake(heard, self.wake_words, w.get("greetings"))
            if not m:
                if heard:
                    self.bus.emit("ignored", text=heard)
                return
            rest = m.remainder
            if rest and self.wake_stt is not self.stt:
                # Re-transcribe with the better model for the actual request.
                full = self.stt.transcribe(audio, sr)
                m2 = match_wake(full, self.wake_words, w.get("greetings"))
                if m2 and m2.agent == m.agent:
                    rest = m2.remainder or rest
            self._start_conversation(m.agent, greet=not rest)
            if rest:
                self._submit(rest)
            return

        text = self.stt.transcribe(audio, sr)
        if not text:
            return
        self._last_activity = time.monotonic()
        # "Hey Codex" mid-conversation switches agents.
        m = match_wake(text, self.wake_words, w.get("greetings"))
        if m and m.agent != self.active:
            self._start_conversation(m.agent, greet=not m.remainder)
            if m.remainder:
                self._submit(m.remainder)
            return
        if m and m.agent == self.active:
            text = m.remainder or text
        if is_end_phrase(text, self.cfg["general"].get("end_phrases", [])):
            self.bus.emit("transcript", role="user", agent=self.active, text=text)
            self._end_conversation()
            return
        self._submit(text)

    # ------------------------------------------------------------------ loop
    def _tick_state(self) -> None:
        thinking = bool(self._turn_thread and self._turn_thread.is_alive())
        speaking = self.speaker.busy
        if self._approvals:
            self._set_state("approval")
            self._last_activity = time.monotonic()
            return
        if self.active is None:
            if not speaking and self.state != "idle":
                self._set_state("idle")
            return
        if thinking:
            self._set_state("thinking")
            self._last_activity = time.monotonic()
        elif speaking:
            self._set_state("speaking")
            self._last_activity = time.monotonic()
        else:
            self._set_state("listening")
            timeout = float(self.cfg["general"].get("conversation_timeout", 12))
            if timeout > 0 and time.monotonic() - self._last_activity > timeout and not self.segmenter.in_speech:
                self._end_conversation(say_bye=False)

    def run(self) -> None:
        self.bus.emit("log", message=f"HeyAgent ready. Agents: {', '.join(self.agents)}. TTS: {self.tts.name}.")
        if self.audio_enabled:
            a = self.cfg["audio"]
            self.mic = Microphone(a["sample_rate"], a["frame_ms"], a.get("input_device"))
            self.mic.start()
        self.bus.emit("snapshot", **self.snapshot())
        self._set_state("idle")
        self.bus.emit("state", state=self.state, agent=None, selected=self.selected, muted=self.muted)
        barge_in = bool(self.cfg["general"].get("barge_in", True))
        boost_speaking = float(self.cfg["audio"].get("barge_in_ratio", 4.0))
        last_unload_check = time.monotonic()
        try:
            while not self._stop.is_set():
                while True:
                    try:
                        self._handle_command(self._commands.get_nowait())
                    except queue.Empty:
                        break
                frame = self.mic.read(0.1) if self.mic else None
                if frame is None:
                    if not self.mic:
                        time.sleep(0.05)
                    self._tick_state()
                    continue
                now = time.monotonic()
                if now - self._level_t > 0.2:
                    self._level_t = now
                    self.bus.emit("level", value=round(rms(frame), 4), noise=round(self.segmenter.noise, 4))
                if self.muted:
                    continue
                speaking = self.speaker.busy
                if speaking:
                    self._spoke_at = now
                echo_window = speaking or now - self._spoke_at < ECHO_HOLD_S
                # A quick "yes" is shorter than a normal request; don't throw it away as a click.
                self.segmenter.min_speech_ms = APPROVAL_MIN_SPEECH_MS if self._approvals else self._min_speech_ms
                if speaking and not barge_in:
                    self.segmenter.reset()
                    self._tick_state()
                    continue
                if self.oww and self.active is None:
                    hit = self.oww.feed(frame)
                    if hit and hit in self.agents:
                        self._start_conversation(hit, greet=False)
                        self.segmenter.reset()
                        continue
                ev = self.segmenter.feed(frame, boost=boost_speaking if speaking else 1.0,
                                         learn_noise=not echo_window)
                if ev and ev.kind == "start":
                    self._seg_over_us = echo_window
                    if speaking and self.active is not None:
                        self.speaker.stop()  # barge-in: the user is talking over us
                        self.bus.emit("barge_in", agent=self.active)
                    if self.active is not None:
                        self.bus.emit("user_speaking", agent=self.active)
                elif ev and ev.kind == "end" and ev.audio is not None:
                    if self.active is not None or self.cfg["wake"]["engine"] == "whisper":
                        try:
                            self._on_utterance(ev.audio)
                        except Exception as e:
                            self.bus.emit("error", message=f"Speech recognition failed: {e}")
                self._tick_state()
                if now - last_unload_check > 30:
                    last_unload_check = now
                    if self.active is None:
                        for s in (self._stt, self._wake_stt):
                            if s:
                                s.maybe_unload()
        finally:
            if self.mic:
                self.mic.stop()
            self.speaker.stop()
            self.bus.emit("log", message="HeyAgent stopped.")

    def stop(self) -> None:
        self._stop.set()

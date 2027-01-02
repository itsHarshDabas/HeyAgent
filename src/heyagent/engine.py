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
import uuid
from functools import partial
from typing import Any, Callable

import numpy as np

from heyagent import team
from heyagent.agents import Agent, AgentError, TurnCancelled, build_agents
from heyagent.agents.activity import as_request
from heyagent.agents.base import MESSAGE_END
from heyagent.events import EventBus
from heyagent.models import as_dicts, short_name
from heyagent.permissions import LABELS
from heyagent.plugins import Plugins
from heyagent.sessions import SessionStore
from heyagent.speech.audio import Microphone, Player, Speaker, chime, pick, rescan_devices
from heyagent.speech.early import EarlyTranscript
from heyagent.speech.echo import HITS, EchoGuard, Played
from heyagent.speech.stt import STT, build_stt
from heyagent.speech.tts import TTS, agent_voice, build_tts
from heyagent.speech.vad import Segmenter, rms
from heyagent.speech.wake import OpenWakeWordDetector, is_end_phrase, match_wake
from heyagent.whatsapp.service import WhatsApp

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
               "not a problem", "don't mind", "dont mind", "do not mind", "kar do", "karo",
               "just this once", "only this once", "just once", "only once", "just this time", "only this time")
NO_WORDS = {"no", "nope", "nah", "don't", "dont", "stop", "cancel", "deny", "denied", "wait", "hold", "negative",
            "never", "skip", "abort", "reject", "refuse", "nahi", "mat"}
NO_PHRASES = ("not now", "not yet", "not this time", "do not", "hang on")
# "Always" and "don't ask again" both contain words that mean something else on their own.
STOP_ASKING = ("don't ask me again", "dont ask me again", "don't ask again", "dont ask again", "don't ask me",
               "dont ask me", "don't ask", "dont ask", "do not ask", "stop asking", "never ask", "no need to ask")


def classify_approval(text: str) -> str | None:
    """'yes' / 'sure, go ahead' / 'yeah no problem' -> allow, 'no wait' -> deny, 'yes always' -> always, else None.

    Friendly phrases that contain a "no" word ("no problem", "why not", "I don't mind") are taken out
    first, so they count as a yes. Any remaining no word wins over a yes ("yes, wait" is a no), and
    over an always ("I always say no", "don't always do that"): a missed yes costs a second try, a
    wrong yes runs something the user didn't want.
    """
    low = " ".join(text.lower().replace("’", "'").replace("-", " ").split())
    low = low.replace("uh huh", "uh-huh").replace("mm hmm", "mm-hmm")
    if not low.strip(" .,!?;:"):
        return None
    plain = " " + " ".join(w.strip(".,!?;:\"'") for w in low.split()) + " "
    always = False
    for p in STOP_ASKING:
        if f" {p} " in plain:
            always = True
            plain = plain.replace(f" {p} ", " ")
    if not always and " ask " not in plain:  # "ask me every time" is the opposite of always
        plain, once = plain.replace(" not always ", " "), " not always " in plain
        always = not once and any(f" {p} " in plain for p in ("always", "every time", "for the rest"))
    said_yes_phrase = False
    for p in YES_PHRASES:
        if f" {p} " in plain:
            said_yes_phrase = True
            plain = plain.replace(f" {p} ", " ")
    words = plain.split()
    if any(f" {p} " in f" {' '.join(words)} " for p in NO_PHRASES) or any(w in NO_WORDS for w in words):
        return "deny"
    if always:
        return "always"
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
EARLY_MS = 300  # transcribing starts after this much silence, in case your turn is over
EARLY_IDLE_MS = 480  # the same outside a call, where most speech isn't for us
MIC_SILENT_S = 3.0  # no frames for this long means the microphone is gone
MIC_RETRY_S = 5.0
MODELS_KEPT_S = 600.0  # ask an agent's CLI for its models again after this long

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
        for name, a in self.agents.items():
            a.ask_user = partial(self._ask_user, name)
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
        self._queue: list[tuple[str, str]] = []  # (agent, message) said while an agent was still working
        self._mic_retry_at = 0.0
        self._mic_missing = False  # already reported
        self._approvals: list[dict[str, Any]] = []  # queued approval requests, first is current
        self._always: dict[str, set[str]] = {}  # agent -> tools the user said "always" to this call
        self._level_t = 0.0
        self._min_speech_ms = int(cfg["audio"]["min_speech_ms"])
        self._spoke_at = 0.0  # last time our own voice was playing (echo guard)
        self._seg_over_us = False  # the current utterance started while we were (just) talking
        self._cut_in = False  # it has already made the agent stop
        # Talking over the agent hushes the rest of that reply. Without this the agent kept streaming
        # new sentences into the speaker after a barge-in, so it "kept talking".
        self._turn_seq = 0
        self._hushed_turn = -1
        self._approval_said = ""  # what we said while asking, to spot it echoing back
        self._exchanges: dict[str, team.Exchange] = {}  # agent you talk to -> what it asks other agents
        self._step: team.Step | None = None  # the running turn, when it belongs to one and isn't yours
        self._work: dict[str, team.Work] = {}  # the last thing each agent did
        self._told: dict[tuple[str, str], float] = {}  # (agent, other) -> which work of the other it knows
        self._models: dict[str, tuple[float, list[Any]]] = {}  # agent -> when it was asked, its own models
        self._picking = threading.Lock()
        self.plugins = Plugins(changed=self._emit_plugins)
        self.whatsapp = WhatsApp(self.bus, cfg)
        self._offered: dict[str, list[str]] = {}  # agent -> the agents its last question to you was about

        a = cfg["audio"]
        self.segmenter = Segmenter(
            sample_rate=a["sample_rate"], frame_ms=a["frame_ms"], threshold=a["vad_threshold"],
            ratio=a["vad_ratio"], silence_ms=a["silence_ms"], min_speech_ms=a["min_speech_ms"],
            max_utterance_s=a["max_utterance_s"],
        )
        self._early: EarlyTranscript | None = None  # of the utterance that is being spoken now
        self.mic: Microphone | None = None
        self.player = Player(a.get("output_device"))
        self.tts: TTS = build_tts(cfg, log=lambda m: self.bus.emit("log", message=m))
        self.speaker = Speaker(self.tts, self.player, on_event=self._speaker_event)
        self._stt: STT | None = None
        self._wake_stt: STT | None = None
        self._stt_lock = threading.RLock()  # warming up and the voice loop must not each make one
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
        with self._stt_lock:
            if self._stt is None:
                if self.cfg["stt"]["backend"] == "faster-whisper":
                    self.bus.emit("log", message=f"Loading speech recognition ({self.cfg['stt']['model']}). "
                                                 "The very first time, it is downloaded.")
                self._stt = build_stt(self.cfg)
                self._stt.hint = self.stt_hint()
            return self._stt

    @property
    def wake_stt(self) -> STT:
        with self._stt_lock:
            if self._wake_stt is None:
                s = self.cfg["stt"]
                if s["backend"] == "faster-whisper" and s["wake_model"] == s["model"]:
                    self._wake_stt = self.stt
                else:
                    self._wake_stt = build_stt(self.cfg, wake=True)
                    self._wake_stt.hint = self.stt_hint()
            return self._wake_stt

    def _warm_up(self) -> None:
        """Load the speech models in the background, so the first request is as fast as the next ones."""
        steps = [lambda: self.tts.warmup()]
        if self.cfg["wake"]["engine"] == "whisper":
            steps.insert(0, lambda: self.wake_stt.warmup())
        if self.cfg["stt"]["backend"] == "faster-whisper":
            steps.insert(0, lambda: self.stt.warmup())
        for step in steps:
            try:
                step()
            except Exception as e:  # tried again, and reported as an error, when it is needed
                self.bus.emit("log", message=f"Could not prepare the speech models yet: {' '.join(str(e).split())}")

    def _reload_models(self) -> None:
        """Speech began: if the recognizer was put away after a quiet time, get it while you talk."""
        for stt in {s for s in (self._stt, self._wake_stt) if getattr(s, "local", False)}:
            threading.Thread(target=self._quietly, args=(stt.warmup,), daemon=True, name="stt-reload").start()

    @staticmethod
    def _quietly(work: Callable[[], None]) -> None:
        try:
            work()
        except Exception:
            pass  # using it fails the same way, and that is reported

    def _prepare(self, name: str) -> None:
        """Get an agent's program going while you are still talking."""
        prepare = getattr(self.agents[name], "prepare", None)
        if prepare is not None:
            threading.Thread(target=prepare, daemon=True, name="agent-prepare").start()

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
        checks = {n: a.check() for n, a in self.agents.items()}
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
                    "session": self.sessions.info(a.session_key),
                    "model": a.model,
                    "model_name": short_name(a.model),
                    "permission": a.permission,
                    "permission_name": LABELS[a.permission],
                    "permissions": a.permissions(),
                    "available": checks[n][0],
                    "detail": checks[n][1],
                }
                for n, a in self.agents.items()
            ],
            "voices": dict(getattr(self.tts, "voices", {}) or {}),
            "approval": self.pending_approval(),
            "tts": self.tts.name,
            "mic": self.mic is not None,
        }

    # --------------------------------------------------------------- commands
    def command(self, cmd: dict[str, Any]) -> None:
        """Thread-safe: queue a command for the engine loop."""
        if cmd.get("cmd") == "whatsapp":  # its kill switch must not wait for what the voice loop is doing
            threading.Thread(target=self.whatsapp.command, daemon=True, name="whatsapp-command", args=(cmd,)).start()
            return
        self._commands.put(cmd)

    def _run_commands(self) -> None:
        while True:
            try:
                cmd = self._commands.get_nowait()
            except queue.Empty:
                return
            try:
                self._handle_command(cmd)
            except Exception as e:  # one odd command, or a full disk, must not end the daemon
                self.bus.emit("error", message=f"Could not do '{cmd.get('cmd')}': {e}")

    def _handle_command(self, cmd: dict[str, Any]) -> None:
        c = cmd.get("cmd")
        agent = cmd.get("agent") or self.selected
        if c == "talk":  # push-to-talk / manual wake
            if agent in self.agents:
                self.selected = agent
                if self.speaker.busy and not self._approvals:
                    self._hush()  # they want to talk, so stop talking
                self._start_conversation(agent, greet=False)
        elif c == "text":
            text = (cmd.get("text") or "").strip()
            if text and self._approvals:
                # A typed message while a permission question is open answers that question, instead
                # of queueing behind an agent that is blocked waiting for the answer.
                self._typed_approval_answer(text)
            elif text and agent in self.agents:
                if self._turn_agent is None:
                    self._hush()  # a new question: don't finish reading out the last answer
                self._start_conversation(agent, greet=False, chime_=False)
                self._submit(text)
        elif c == "stop":
            self._hush()
            if cmd.get("cancel"):
                self._end_team()
                if self._turn_agent:
                    self._forget_queued()
                    self._turn_agent.cancel()
        elif c == "hangup":
            turn = self._turn_agent
            if turn is not None and getattr(turn, "computer_use", False):
                # Hanging up is the kill switch while an agent is driving your apps.
                turn.cancel()
                self._drop_approvals(turn.name)
            self._end_conversation(say_bye=False)
        elif c == "mute":
            self.muted = bool(cmd.get("value", not self.muted))
            if self.segmenter.in_speech:
                self.bus.emit("user_quiet", transcribing=False)
            self.segmenter.reset()
            self.bus.emit("state", state=self.state, agent=self.active, selected=self.selected, muted=self.muted)
        elif c == "select":
            if agent in self.agents:
                self.selected = agent
                self.bus.emit("state", state=self.state, agent=self.active, selected=self.selected, muted=self.muted)
        elif c == "new_session":
            if agent in self.agents:
                self.agents[agent].new_session()
                self._forgot(agent)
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
        elif c == "whose_call":  # it may have to wait until the agent has told about that call
            threading.Thread(target=self._whose_call, daemon=True, name=c, args=(cmd,)).start()
        elif c in ("models", "set_model"):
            if agent in self.agents:
                # Asking a CLI what it offers takes seconds, which the microphone can't wait for.
                threading.Thread(target=self._list_models if c == "models" else self._set_model, daemon=True,
                                 name=c, args=(self.agents[agent], cmd)).start()
        elif c == "set_permission":
            if agent in self.agents:
                self._set_permission(self.agents[agent], cmd)
        elif c in ("plugins", "plugin"):  # installing takes a minute, and even the list reads the disk
            threading.Thread(target=self._plugin if c == "plugin" else self._emit_plugins, daemon=True, name=c,
                             args=(cmd,) if c == "plugin" else ()).start()
        elif c == "say":
            self.speaker.say(cmd.get("text", ""), cmd.get("voice") or self.voice_for(agent))
        elif c == "turn_done":
            if self._turn_agent is None or self._turn_agent.name != agent:
                self._drop_approvals(agent)
            self._send_queued()  # what you said comes first
            self._next_step()
            if self._turn_agent is None and self.active in self.agents:
                self._prepare(self.active)
        elif c == "snapshot":
            self.bus.emit("snapshot", **self.snapshot())
        elif c == "audio":
            self._remote_audio(cmd, agent)
        elif c == "shutdown":
            self._stop.set()

    # --------------------------------------------------------------- plugins
    def _emit_plugins(self, **outcome: Any) -> None:
        self.bus.emit("plugins", plugins=self.plugins.rows(), **outcome)

    def _plugin(self, cmd: dict[str, Any]) -> None:
        """Install, remove or open one. Every window hears how it went: a `plugins` event with a `note`."""
        work = {"install": self.plugins.install, "remove": self.plugins.remove,
                "open": self.plugins.open}.get(str(cmd.get("do")))
        if work is None:
            return
        try:
            if cmd.get("id") == "whatsapp" and cmd.get("do") != "open":
                self.whatsapp.kill()  # Windows can't change a program that runs
            note, failed = work(str(cmd.get("id") or "")), False
        except (OSError, RuntimeError, ValueError) as e:
            note, failed = str(e), True
        self._emit_plugins(note=note, failed=failed)

    # ---------------------------------------------------------------- models
    def _list_models(self, agent: Agent, cmd: dict[str, Any]) -> None:
        """Answers with a `models` event. An agent's own list is kept for a while, local models are not:
        you may have just started Ollama to find them here."""
        kept = self._models.get(agent.name)
        fresh = kept is None or cmd.get("refresh") or time.monotonic() - kept[0] > MODELS_KEPT_S
        local = agent.local_models()
        if fresh:
            if local:  # what is known already, while the rest is on its way
                self._emit_models(agent, local, loading=True)
            try:
                own = agent.own_models()
            except Exception as e:
                own = []
                self.bus.emit("log", message=f"{agent.label} did not say which models it has: {e}")
            if own:
                self._models[agent.name] = (time.monotonic(), own)
        else:
            own = kept[1]
        self._emit_models(agent, local + own)

    def _emit_models(self, agent: Agent, found: list[Any], loading: bool = False) -> None:
        self.bus.emit("models", agent=agent.name, model=agent.model, models=as_dicts(found), loading=loading,
                      local_servers=list(agent.local_servers))

    def _set_model(self, agent: Agent, cmd: dict[str, Any]) -> None:
        from heyagent import config as config_mod

        with self._picking:
            before = agent.picked
            try:
                note = agent.pick_model(cmd.get("model") or "")
            except ValueError as e:
                self.bus.emit("error", message=str(e))
                return
            if agent.picked != before:
                config_mod.save_pref(["agents", agent.name, "picked_model"], agent.picked)
        busy = self._turn_agent is agent
        what = f"{agent.label} now uses {short_name(agent.model) if agent.model else 'its default model'}"
        self.bus.emit("log", message=" ".join(x for x in (f"{what}{' from its next turn on' if busy else ''}.", note) if x))
        self.bus.emit("snapshot", **self.snapshot())

    def _set_permission(self, agent: Agent, cmd: dict[str, Any]) -> None:
        from heyagent import config as config_mod

        session = agent.session_id
        try:
            note = agent.pick_permission(cmd.get("mode") or "")
        except ValueError as e:
            self.bus.emit("error", message=str(e))
            return
        config_mod.save_pref(["agents", agent.name, "picked_permission"], agent.chosen_permission)
        self._always.pop(agent.name, None)  # what you allowed for the call was under the other one
        if session and not agent.session_id:
            self._forgot(agent.name)
        busy = self._turn_agent is agent
        what = f"Permission for {agent.label}: {LABELS[agent.permission]}{' from its next turn on' if busy else ''}."
        self.bus.emit("log", message=f"{what} {note}{'.' if note and not note.endswith('.') else ''}".strip())
        self.bus.emit("snapshot", **self.snapshot())

    def _forgot(self, agent: str) -> None:
        """It has a new session, so it doesn't know what others told it before."""
        self._told = {k: v for k, v in self._told.items() if k[0] != agent}
        self._offered.pop(agent, None)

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
        if not self._approvals and agent in self.agents and (
                self.active is None or (cmd.get("agent") and agent != self.active)):
            self._start_conversation(agent, greet=False, chime_=False)
        self._last_activity = time.monotonic()
        self._early = None  # that is about the PC's microphone
        try:
            self._on_utterance(audio)
        except Exception as e:
            self.bus.emit("error", message=f"Speech recognition failed: {e}")

    def _whose_call(self, cmd: dict[str, Any]) -> None:
        """For the gate of an agent: which of its subagents made a call."""
        agent = self.agents.get(str(cmd.get("agent")))
        found = agent.whose_call(str(cmd.get("call"))) if agent else None
        self.bus.emit("whose_call", id=cmd.get("id"), helper=found)

    # ------------------------------------------------------------- approvals
    def _approval_request(self, req: dict[str, Any]) -> None:
        agent = req.get("agent") or self.active or self.selected
        req["agent"] = agent
        if not req.get("once") and req.get("tool") in self._always.get(agent, set()):
            self.bus.emit("approval_result", id=req.get("id"), decision="allow", auto=True)
            self.bus.emit("activity", agent=agent, text=f"{req.get('summary')} (auto-approved)")
            return
        try:
            req["expires"] = time.time() + float(req.get("timeout") or 90)
        except (TypeError, ValueError):
            req["expires"] = time.time() + 90
        self._approvals.append(req)
        if len(self._approvals) == 1:
            self._ask_current_approval()

    def _ask_user(self, agent: str, tool: str, summary: str, detail: str) -> bool:
        """For an agent's own thread: ask, and wait for the answer. No answer means no."""
        rid, answer = uuid.uuid4().hex, queue.Queue()
        off = self.bus.subscribe(lambda ev: answer.put(ev.get("decision")) if ev.get("type") == "approval_result"
                                 and ev.get("id") == rid else None)
        seconds = float(self.cfg["general"].get("approval_timeout", 90))
        try:
            self.command({"cmd": "approval_request", "id": rid, "agent": agent, "tool": tool, "summary": summary,
                          "detail": detail[:400], "timeout": seconds})
            return answer.get(timeout=seconds) in ("allow", "always")
        except queue.Empty:
            self.command({"cmd": "approval_cancel", "id": rid})
            return False
        finally:
            off()

    def _ask_current_approval(self) -> None:
        req = self._approvals[0]
        agent = req["agent"]
        label = self.agents[agent].label if agent in self.agents else agent
        summary = str(req.get("summary") or f"use {req.get('tool')}")
        # No yes-word in the question itself: with speakers instead of headphones the mic can hear it.
        question = f"{label} wants to {as_request(summary)}. Yes or no?"
        if req.get("big"):
            who = "" if agent == self.active else f"{label} here. "
            question = f"{who}I'm going to {summary}. Yes or no?"
        self._approval_said = question
        self.bus.emit("approval", id=req.get("id"), agent=agent, label=label, tool=req.get("tool"),
                      summary=summary, detail=req.get("detail", ""), once=bool(req.get("once")),
                      expires=req.get("expires"))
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

    def _transcribe(self, stt: STT, audio: np.ndarray, sr: int) -> str:
        early, self._early = self._early, None
        if early is not None and early.key == (stt, None):
            return early.result()
        return stt.transcribe(audio, sr)

    def _transcribe_answer(self, audio: np.ndarray, sr: int) -> str:
        """Transcribe a reply to an approval question, with Whisper primed for yes/no words."""
        early, self._early = self._early, None
        if early is not None and early.key == (self.stt, APPROVAL_HINT):
            return early.result()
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
                "summary": str(req.get("summary") or f"use {req.get('tool')}"), "detail": req.get("detail", ""),
                "once": bool(req.get("once")), "expires": req.get("expires")}

    def _approval_resolve(self, rid: str | None, decision: str, message: str | None = None) -> None:
        if not self._approvals:
            return
        idx = next((i for i, a in enumerate(self._approvals) if a.get("id") == rid), 0 if rid is None else -1)
        if idx < 0:
            return
        req = self._approvals.pop(idx)
        agent = req["agent"]
        if decision == "always" and req.get("once"):
            decision = "allow"  # e.g. a computer-use takeover of the real mouse: asked every time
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
        opening = self.active != agent
        if switching and not self._approvals:
            self._hush()  # one voice at a time: the agent we leave stops talking
        self.active = agent
        self.selected = agent
        self.speaker.voice = self.voice_for(agent)
        self._last_activity = time.monotonic()
        if self._turn_agent is None:
            self._prepare(agent)
        if chime_:
            self._chime("wake")
        if greet:
            self.speaker.say(pick(ACKS) if not switching else f"{self.agents[agent].label} here.")
        if opening:
            self.bus.emit("wake", agent=agent, label=self.agents[agent].label)
        if self._turn_agent is None and self.state != "listening":
            self._set_state("listening")
        elif opening:  # the same state, but with somebody else: the bubble and the window show who
            self.bus.emit("state", state=self.state, agent=self.active, selected=self.selected, muted=self.muted)

    def _end_conversation(self, say_bye: bool = True) -> None:
        if self.active is None:
            return
        self._forget_queued()
        self._end_team()
        self._hush()  # hanging up means silence, also when it was in the middle of a long answer
        if say_bye:
            self.speaker.say(pick(GOODBYES))
        self.bus.emit("sleep", agent=self.active)
        self._always.clear()  # "always" lasts for this call, for every agent that was in it
        self.active = None
        self._chime("sleep")
        self._set_state("idle")

    def _submit(self, text: str) -> None:
        name = self.active or self.selected
        if self._turn_agent is not None:
            # An agent is still working; this goes to the one it was said to, right after.
            self._queue.append((name, text))
            self.bus.emit("transcript", role="user", agent=name, text=text, queued=True)
            return
        self.bus.emit("transcript", role="user", agent=name, text=text)
        self._begin_turn(self.agents[name], text)

    def _begin_turn(self, agent: Agent, text: str, step: team.Step | None = None) -> None:
        prompt, exchange = (text, step.exchange) if step else self._team_up(agent, text)
        self._turn_agent = agent
        self._step = step
        self._turn_seq += 1
        self._set_state("thinking")
        self._turn_thread = threading.Thread(target=self._run_turn, daemon=True, name="agent-turn",
                                             args=(agent, prompt, self._turn_seq, step, exchange, text))
        self._turn_thread.start()

    # ------------------------------------------------------------ working together
    def _team_up(self, agent: Agent, text: str) -> tuple[str, team.Exchange | None]:
        """When you name another agent, let this one write to it. Returns what to send this one."""
        cfg = self.cfg.get("team", {})
        limit = int(cfg.get("max_messages", 6))
        me, offered = agent.name, self._offered.pop(agent.name, [])
        if not cfg.get("enabled", True) or limit < 1 or len(self.agents) < 2:
            return text, None
        names = team.named(text, self.agents, me)
        if not names and team.everyone(text):
            # An agent that is paid per use only joins when you name it.
            names = [n for n, a in self.agents.items() if n != me and a.type_name != "anthropic" and a.check()[0]]
        if not names and classify_approval(text) in ("allow", "always"):
            names = offered  # "Should I ask Codex?" "Yes."
        exchange = self._exchanges.get(me)
        if not names and exchange is None:
            return text, None
        there = [n for n in names if self.agents[n].check()[0]]
        missing = [n for n in names if n not in there]
        if there or exchange:
            if exchange is None:
                exchange = team.Exchange(me, limit, float(cfg.get("max_minutes", 20)))
                self._exchanges[me] = exchange
            exchange.asked_by_user(text, there)
            there = exchange.others
        work = []
        for n in there:
            done = self._work.get(n)
            if done and self._told.get((me, n)) != done.when:
                self._told[(me, n)] = done.when
                work.append(done.told(self.agents[n].label))
        note = team.lead_note([self.agents[n] for n in there], [self.agents[n] for n in missing],
                              exchange.left if exchange else 0, work)
        return f"{text}\n\n{note}", exchange

    def _next_step(self) -> None:
        """Go on with what the agents do together, once nothing else is running."""
        while self._turn_agent is None and self._exchanges:
            lead, exchange = next(iter(self._exchanges.items()))
            step = exchange.next()
            if step is None:
                del self._exchanges[lead]
                continue
            if step.kind == "report":
                self._begin_turn(self.agents[lead], team.report_prompt(step, self.agents), step)
                return
            helper, asker = self.agents[step.to], self.agents[lead]
            # For windows that don't know `team_message`: at least say what is going on.
            self.bus.emit("activity", agent=lead, text=f"Asking {helper.label}: {' '.join(step.text.split())[:80]}",
                          team=True)
            self.bus.emit("team_message", kind="ask", agent=lead, to=step.to, label=asker.label,
                          to_label=helper.label, text=step.text, count=step.count, limit=exchange.limit)
            self._begin_turn(helper, team.ask_prompt(asker, step), step)

    def _end_team(self) -> None:
        """Stop all agents that work for another one."""
        for exchange in self._exchanges.values():
            exchange.close()
        self._exchanges.clear()
        if self._turn_agent is not None and self._step is not None:
            self._turn_agent.cancel()  # its answer has nowhere to go anymore

    def _team_ended(self, exchange: team.Exchange) -> None:
        why = {"limit": f"{exchange.limit} messages is the limit for one request",
               "time": "the time for this request is up",
               "repeat": "they started to repeat themselves"}.get(exchange.ended)
        if why:
            self.bus.emit("log", message=f"{self.agents[exchange.lead].label} can't write to other agents again: "
                                         f"{why}. Say something to go on.")

    def _forget_queued(self) -> None:
        """Stopping and hanging up also cover what was still waiting to be sent."""
        for name in dict.fromkeys(agent for agent, _ in self._queue):
            self.bus.emit("dequeued", agent=name, count=sum(a == name for a, _ in self._queue), dropped=True)
        self._queue.clear()

    def _send_queued(self) -> None:
        """Send what was said while the last turn ran: everything for the first agent in line, in one go."""
        if self._turn_agent is not None or not self._queue:
            return
        name = self._queue[0][0]
        texts = [text for agent, text in self._queue if agent == name]
        self._queue = [(agent, text) for agent, text in self._queue if agent != name]
        self.bus.emit("dequeued", agent=name, count=len(texts))
        self._begin_turn(self.agents[name], "\n".join(texts))

    def _hush(self) -> None:
        """Stop talking now, and drop the rest of the reply that is still streaming in."""
        self._hushed_turn = self._turn_seq
        self.speaker.stop()

    def _interrupted(self) -> None:
        """Barge-in: you are talking over the agent."""
        self._cut_in = True
        self._hush()
        self.bus.emit("barge_in", agent=self.active)

    def _run_turn(self, agent: Agent, text: str, turn: int | None = None, step: team.Step | None = None,
                  exchange: team.Exchange | None = None, asked: str | None = None) -> None:
        """One turn of an agent: for you, or (with `step`) as part of what agents do together.

        `asked` is what you said, when `text` has more in it than that.
        """
        if turn is None:
            self._turn_agent = agent
            self._turn_seq += 1
            turn = self._turn_seq

        def hushed() -> bool:
            return self._hushed_turn == turn
        voice = self.voice_for(agent.name)
        got_text = threading.Event()
        steps: list[str] = []
        started = time.monotonic()

        def on_activity(desc: str) -> None:
            steps.append(desc)
            self.bus.emit("activity", agent=agent.name, text=desc)

        filler_after = float(self.cfg["general"].get("thinking_filler_after", 0) or 0)
        if filler_after > 0 and step is None:
            def filler() -> None:
                if (not got_text.wait(filler_after) and self.state == "thinking" and self.active == agent.name
                        and not hushed()):
                    # The answer may come while the filler is being made. Then only the answer counts.
                    self.speaker.say(pick(self.cfg["general"].get("thinking_fillers", [])), voice,
                                     unless=got_text.is_set)
            threading.Thread(target=filler, daemon=True).start()

        try:
            if step is not None and step.exchange.closed:
                raise TurnCancelled(f"{agent.label}: stopped")  # you hung up just before it began
            if step is not None and step.kind == "ask":
                self._answer_step(agent, text, step, on_activity, steps)
                return
            reply = self._talk(agent, text, exchange, step, hushed, on_activity, got_text)
            if reply or step is None:  # nothing for you when it only wrote to another agent again
                self.bus.emit("transcript", role="agent", agent=agent.name, text=reply,
                              seconds=round(time.monotonic() - started, 1), session=agent.session_id)
            self._work[agent.name] = team.Work(step.exchange.request if step else asked or text, steps, reply,
                                               time.time())
            if reply.rstrip().endswith("?"):
                self._offered[agent.name] = team.named(reply, self.agents, agent.name)
        except TurnCancelled:
            self._drop_exchange(exchange)
            self.bus.emit("cancelled", agent=agent.name)
            self.bus.emit("log", message=f"Stopped {agent.label}.")
        except AgentError as e:
            got_text.set()
            self._drop_exchange(exchange)
            self.bus.emit("error", agent=agent.name, message=str(e))
            if not hushed():
                self.speaker.flush(voice)
                self.speaker.say("Sorry, something went wrong on my side. Check the HeyAgent window.", voice)
        except Exception as e:  # never let one bad turn kill the daemon
            got_text.set()
            self._drop_exchange(exchange)
            self.bus.emit("error", agent=agent.name, message=f"{type(e).__name__}: {e}")
        finally:
            got_text.set()
            self._last_activity = time.monotonic()
            self._step = None
            self._turn_agent = None
            # Also sends what was queued meanwhile, and goes on with what agents do together.
            self.command({"cmd": "turn_done", "agent": agent.name})
            self.bus.emit("snapshot", **self.snapshot())

    def _drop_exchange(self, exchange: team.Exchange | None) -> None:
        """The agent that asked can't go on, so nobody would read the answers."""
        if exchange is not None:
            exchange.close()

    def _talk(self, agent: Agent, text: str, exchange: team.Exchange | None, step: team.Step | None,
              hushed: Callable[[], bool], on_activity: Callable[[str], None], got_text: threading.Event) -> str:
        """A turn whose reply is for you. Messages to other agents in it are taken out and passed on."""
        voice = self.voice_for(agent.name)
        # After an answer from another agent, wait with speaking: only the final result is worth hearing,
        # and whether this is it shows at the end, when the reply has no new message in it.
        hold = step is not None
        split = None
        if exchange is not None:
            names = {written: n for written, n in team.aliases(self.agents).items() if n in exchange.others}
            split = team.Reply(names, whole=getattr(agent, "chunk_joiner", "") == " ")

        def show(piece: str) -> None:
            if not piece:
                return
            got_text.set()
            if not hold and not hushed():
                self.speaker.feed(piece, voice)
            self.bus.emit("partial", agent=agent.name, text=piece)

        def heard(piece: str) -> None:
            if piece is not MESSAGE_END:
                show(split.feed(piece) if split else piece)
                return
            if split:
                show(split.end_message())
            if not hold and not hushed():
                self.speaker.flush(voice)  # don't keep its last sentence until the agent writes again

        reply = agent.ask(text, on_chunk=heard, on_activity=on_activity)
        if split is None:
            if not hushed():
                self.speaker.flush(voice)
            return reply
        show(split.finish())
        reply, letters = split.shown, split.letters
        sent = exchange.send(letters)
        if letters and sent < len(letters):
            self._team_ended(exchange)
        if not reply and sent and not hold:
            reply = f"I'll ask {' and '.join(self.agents[x.to].label for x in letters)}."
            show(reply)
        elif not reply and letters and not sent:
            reply = "I have to stop here. What the others said is in the HeyAgent window."
            self.bus.emit("partial", agent=agent.name, text=reply)
        # You may have moved on to another agent while these two were busy; then it stays on screen.
        if hold and not sent and not exchange.pending and self.active == agent.name and not hushed():
            self.speaker.feed(reply, voice)
        if not hushed():
            self.speaker.flush(voice)
        return reply

    def _answer_step(self, agent: Agent, text: str, step: team.Step, on_activity: Callable[[str], None],
                     steps: list[str]) -> None:
        """A turn for another agent: nothing is spoken, and a failure is an answer too."""
        started, failed = time.monotonic(), False
        try:
            answer = agent.ask(text, on_activity=on_activity)
        except TurnCancelled:
            raise
        except Exception as e:
            answer, failed = f"It could not do this: {e}", True
        lead = step.exchange.lead
        if not failed:
            done = self._work[agent.name] = team.Work(step.text, steps, answer, time.time())
            self._told[(lead, agent.name)] = done.when
        step.exchange.answer(agent.name, answer)
        self.bus.emit("team_message", kind="answer", agent=agent.name, to=lead, label=agent.label,
                      to_label=self.agents[lead].label, text=answer, count=step.count, limit=step.exchange.limit,
                      failed=failed, seconds=round(time.monotonic() - started, 1))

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
            heard = self._transcribe(self.wake_stt, audio, sr)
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

        text = self._transcribe(self.stt, audio, sr)
        if not text:
            return
        self._last_activity = time.monotonic()
        # "Hey Codex" mid-conversation switches agents.
        m = match_wake(text, self.wake_words, w.get("greetings"), in_call=True)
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

    def _transcribe_early(self) -> None:
        """Between two frames of an utterance: start on its text in a pause, in case your turn is over."""
        seg, idle, asking = self.segmenter, self.active is None, bool(self._approvals)
        if not seg.in_speech or seg.quiet_ms == 0:
            if self._early is not None:
                self._early.dropped = True
            self._early = None  # you talk on, so that wasn't all
            return
        early = self._early
        if early is None:
            stt = self.wake_stt if idle and not asking else self.stt
            if not getattr(stt, "local", False) or seg.quiet_ms < (EARLY_IDLE_MS if idle else EARLY_MS):
                return
            if idle and not asking and self.cfg["wake"]["engine"] != "whisper":
                return
            audio, sr = seg.heard(), self.segmenter.sample_rate
            longest = float(self.cfg["wake"].get("max_wake_utterance_s", 8))
            if audio is None or (idle and not asking and len(audio) / sr > longest):
                return
            hint = APPROVAL_HINT if asking else None

            def work() -> str:
                return stt.transcribe(audio, sr, hint=hint) if hint else stt.transcribe(audio, sr)

            early = self._early = EarlyTranscript((stt, hint), work)
            return
        if idle and not asking and early.text and not early.looked_at:
            early.looked_at = True
            m = match_wake(early.text, self.wake_words, self.cfg["wake"].get("greetings"))
            if m:
                self._prepare(m.agent)

    def _housekeeping(self) -> None:
        """Free what hasn't been used for a while."""
        for name, agent in self.agents.items():
            close_idle = getattr(agent, "close_idle", None)
            if close_idle is not None:
                close_idle(in_call=name == self.active)
        if self.active is None:
            for s in (self._stt, self._wake_stt):
                if s:
                    s.maybe_unload()

    # ------------------------------------------------------------------ loop
    def _tick_state(self) -> None:
        thinking = self._turn_agent is not None or bool(self._exchanges)  # also between two agents' turns
        # An agent often talks while it still works ("Let me check that"). What you hear counts, also
        # in the short gap between two sentences.
        speaking = self.speaker.audible or (self.speaker.busy and (self.state == "speaking" or not thinking))
        if self.muted:
            self._last_activity = time.monotonic()  # you can't answer, so the call doesn't run out
        if self._approvals:
            self._set_state("approval")
            self._last_activity = time.monotonic()
            return
        if self.active is None:
            if not speaking and self.state != "idle":
                self._set_state("idle")
            return
        if speaking:
            self._set_state("speaking")
            self._last_activity = time.monotonic()
        elif thinking:
            self._set_state("thinking")
            self._last_activity = time.monotonic()
        else:
            self._set_state("listening")
            timeout = float(self.cfg["general"].get("conversation_timeout", 12))
            if timeout > 0 and time.monotonic() - self._last_activity > timeout and not self.segmenter.in_speech:
                self._end_conversation(say_bye=False)

    def _open_mic(self) -> None:
        """Start the microphone, or say what is wrong and try again later. Typing works without one."""
        a = self.cfg["audio"]
        mic = Microphone(a["sample_rate"], a["frame_ms"], a.get("input_device"))
        try:
            if self._mic_missing and not rescan_devices():
                self._mic_retry_at = time.monotonic() + 1.0
                return
            mic.start()
        except Exception as e:
            mic.stop()
            self._mic_retry_at = time.monotonic() + MIC_RETRY_S
            if not self._mic_missing:
                self._mic_missing = True
                self.bus.emit("error", message=f"No microphone: {' '.join(str(e).split())}. You can still type. "
                                               "I'll use it as soon as it is there.")
            return
        self.mic = mic
        if self._mic_missing:
            self._mic_missing = False
            self.bus.emit("log", message="The microphone is back.")
        self.bus.emit("snapshot", **self.snapshot())

    def _lose_mic(self) -> None:
        mic, self.mic = self.mic, None
        if mic:
            mic.stop()
        self.segmenter.reset()
        self._mic_missing = True
        self._mic_retry_at = time.monotonic() + 1.0
        self.bus.emit("error", message="The microphone stopped working. You can still type. "
                                       "I'll use it again as soon as it is back.")
        self.bus.emit("snapshot", **self.snapshot())

    def _emit_level(self, level: float) -> None:
        now = time.monotonic()
        if now - self._level_t > 0.1:
            self._level_t = now
            self.bus.emit("level", value=round(level, 4), noise=round(self.segmenter.noise, 4),
                          voice=round(float(getattr(self.player, "level", 0.0)), 4))

    def run(self) -> None:
        self.bus.emit("log", message=f"HeyAgent ready. Agents: {', '.join(self.agents)}. TTS: {self.tts.name}.")
        if self.audio_enabled:
            self._open_mic()
        self.bus.emit("snapshot", **self.snapshot())
        self._set_state("idle")
        self.bus.emit("state", state=self.state, agent=None, selected=self.selected, muted=self.muted)
        barge_in = bool(self.cfg["general"].get("barge_in", True))
        guard = EchoGuard(getattr(self.player, "played", None) or Played(), self.segmenter.sample_rate)
        last_housekeeping = time.monotonic()
        if self.audio_enabled and self.cfg["general"].get("preload", True):
            threading.Thread(target=self._warm_up, daemon=True, name="warm-up").start()
        self.whatsapp.start()
        try:
            while not self._stop.is_set():
                self._run_commands()
                if time.monotonic() - last_housekeeping > 30:
                    last_housekeeping = time.monotonic()
                    self._housekeeping()
                frame = self.mic.read(0.1) if self.mic else None
                now = time.monotonic()
                if frame is None:
                    if not self.mic:
                        time.sleep(0.05)
                        if self.audio_enabled and now > self._mic_retry_at:
                            self._open_mic()
                    elif getattr(self.mic, "silent_for", lambda: 0.0)() > MIC_SILENT_S:
                        self._lose_mic()
                    if self.speaker.audible:
                        self._emit_level(0.0)
                    self._tick_state()
                    continue
                level = float(rms(frame))
                self._emit_level(level)
                if self.muted:
                    self._tick_state()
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
                seg = self.segmenter
                floor = max(seg.threshold, seg.noise * seg.ratio)
                speech = None  # its loudness tells
                if echo_window:
                    # What the mic hears may be us. The guard knows what we play, and picks out what isn't that.
                    over_us = guard.feed(frame, now - getattr(self.mic, "behind", lambda: 0.0)(), floor)
                    if speaking:
                        speech = over_us
                    elif not seg.in_speech and guard.learnt:
                        speech = guard.last  # just after our voice: a quick "yes" must still get through
                else:
                    guard.restart()
                    if not seg.in_speech and level < floor:
                        guard.quiet(frame)
                was_in_speech = seg.in_speech
                seg.start_frames = 1 if speaking else 3  # the guard has already seen more than one
                ev = seg.feed(frame, learn_noise=not echo_window, speech=speech)
                if was_in_speech and speaking and speech and not self._cut_in and self.active is not None:
                    self._interrupted()  # you were talking already when the agent began
                if ev is None:
                    self._transcribe_early()
                if ev and ev.kind == "start":
                    self._seg_over_us = echo_window
                    self._cut_in = False
                    if speaking:
                        seg.credit(HITS)  # a short "stop" is long enough, with what the guard has seen of it
                    if speaking and self.active is not None:
                        self._interrupted()
                    self._reload_models()
                    # Also while idle, so the bubble and TUI can show that the mic hears you.
                    self.bus.emit("user_speaking", agent=self.active)
                elif ev and ev.kind == "end":
                    listen = ev.audio is not None and (
                        self.active is not None or bool(self._approvals) or self.cfg["wake"]["engine"] == "whisper")
                    self.bus.emit("user_quiet", transcribing=listen)
                    if listen:
                        try:
                            self._on_utterance(ev.audio)
                        except Exception as e:
                            self.bus.emit("error", message=f"Speech recognition failed: {e}")
                        self.bus.emit("user_quiet", transcribing=False)
                self._tick_state()
        finally:
            self.whatsapp.close()
            turn = self._turn_agent
            if turn is not None:
                turn.cancel()  # nobody is left to read its answer or approve what it wants to do
            for agent in self.agents.values():
                if hasattr(agent, "shutdown"):
                    agent.shutdown()
            if self.mic:
                self.mic.stop()
            self.speaker.stop()
            self.bus.emit("log", message="HeyAgent stopped.")

    def stop(self) -> None:
        self._stop.set()

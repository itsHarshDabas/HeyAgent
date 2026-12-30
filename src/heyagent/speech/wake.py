"""Wake word detection: "Hey Claude", "Hey Codex", "Hey Gemini"...

Two engines:
- whisper (default): after the VAD hears an utterance, a tiny local Whisper model transcribes it and
  we look for "hey <agent>" at the start. Free, offline, works for any name, and idles at ~0% CPU.
- openwakeword: a tiny always-on neural detector. Lower latency, but needs one trained model per
  wake word (see README), and uses a little CPU continuously.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

_WORD = re.compile(r"[a-z0-9']+")


def normalize(text: str) -> list[str]:
    return _WORD.findall(text.lower().replace("’", "'"))


@dataclass
class WakeMatch:
    agent: str
    remainder: str


_VOWELS = set("aeiouyhw")


def phonetic(word: str) -> str:
    """A rough sound-alike key, so "claude", "cloud", "clod" and "clawed" all become "kl_t".

    Whisper mishears names in ways spelling-based fuzzy matching misses ("Klaud", "Clawed",
    "Jemini", "Kodex"). The key folds letters that sound alike (c/k/q, d/t, soft g/j...), squashes
    each run of vowels to "_" and drops a silent final "e". Keeping where the vowels are is what
    stops "Colin" (k_l_n) from matching "Cline" (kl_n), or "cold" (k_lt) from matching "Claude".
    """
    w = re.sub(r"[^a-z]", "", word.lower())
    if len(w) > 3 and w.endswith("e") and w[-2] not in _VOWELS:
        w = w[:-1]
    if not w:
        return ""
    for a, b in (("ph", "f"), ("ck", "k"), ("qu", "kw"), ("x", "ks"), ("wh", "w"), ("th", "t")):
        w = w.replace(a, b)
    w = re.sub(r"g(?=[eiy])", "j", w)
    fold = {"c": "k", "q": "k", "d": "t", "b": "p", "v": "f", "z": "s"}
    out: list[str] = []
    for i, ch in enumerate(w):
        ch = "_" if (ch in _VOWELS and i > 0) or ch in "aeiou" else fold.get(ch, ch)
        if out and out[-1] == ch:
            continue
        out.append(ch)
    return "".join(out)


def _similar(a: str, b: str) -> bool:
    if a == b:
        return True
    # Close spelling of a longer word, same first letter: "gemeni" ~ "gemini". Short words are left to
    # the sound key below, because one letter off is too loose there ("Kevin" ~ "Klein", "code" ~ "codex").
    if min(len(a), len(b)) >= 6 and a[0] == b[0] and difflib.SequenceMatcher(None, a, b).ratio() >= 0.8:
        return True
    # Same sounds: "klaud" ~ "claude", "jemini" ~ "gemini". Needs 3+ consonant sounds to be distinctive.
    pb = phonetic(b)
    return len(pb.replace("_", "")) >= 3 and phonetic(a) == pb


_WEAK_GREETINGS = {"a", "he"}  # everyday words that a mumbled "hey" can turn into
_EVERYDAY_NAMES = {"cloud", "germany", "open"}  # and that a name can be heard as, or start with


def _is_greeting(tok: str, greetings: list[str]) -> bool:
    if tok in greetings:
        return True
    # Short mishearings of "hey": "hay", "hei", "heh", "hee", "eh", "ey".
    return len(tok) <= 3 and tok[0] in "he" and set(tok) <= set("heyai")


def match_wake(
    text: str,
    wake_words: dict[str, list[str]],
    greetings: list[str] | None = None,
    require_greeting: bool = True,
    search_words: int = 4,
    in_call: bool = False,
) -> WakeMatch | None:
    """Find "<greeting> <wake word>" near the start of `text`.

    Tolerates the ways speech recognition mangles it: misspelt names ("Klaud", "Gemeny"), names
    split or joined differently ("open code"/"opencode", "c line"), and the greeting glued onto the
    name ("heyclaude"). Returns the agent name and whatever was said after the wake word, with
    original casing.

    `in_call` is for speech in a conversation that is already open, where every sentence is checked
    and most aren't a wake word. The greeting must then open the sentence, right before the name, so
    that "make a cloud diagram" stays a request instead of a call to Claude.
    """
    greetings = [g.lower() for g in (greetings or ["hey", "hi", "hello", "okay", "ok", "yo"])]
    raw_tokens = list(_WORD.finditer(text.lower().replace("\u2019", "'")))
    tokens = [m.group(0) for m in raw_tokens]
    if not tokens:
        return None

    def result(agent: str, end_idx: int) -> WakeMatch:
        remainder = text[raw_tokens[end_idx].start():] if end_idx < len(raw_tokens) else ""
        return WakeMatch(agent, remainder.strip(" ,.!?;:-"))

    def greeted(i: int) -> bool:
        if not require_greeting:
            return True
        if in_call:
            if tokens[0] in ("ok", "okay") and tokens[1:2] and tokens[1] in _EVERYDAY_NAMES:
                return False  # "okay, cloud functions it is"
            return i == 1 and tokens[0] not in _WEAK_GREETINGS and _is_greeting(tokens[0], greetings)
        # "Hey Claude" is sometimes heard as "a cloud", but only at the very start: "what a cloud".
        return any(_is_greeting(p, greetings) and (p not in _WEAK_GREETINGS or i == 1) for p in tokens[:i])

    for i in range(min(search_words, len(tokens))):
        for agent, words in wake_words.items():
            for w in words:
                w_tokens = normalize(w)
                if not w_tokens:
                    continue
                n = len(w_tokens)
                joined = "".join(w_tokens)
                # 1) word by word
                cand = tokens[i: i + n]
                if len(cand) == n and all(_similar(c, t) for c, t in zip(cand, w_tokens)) and greeted(i):
                    return result(agent, i + n)
                # 2) the same name split or joined differently ("open code" ~ "opencode", "c line" ~ "cline")
                for k in range(1, n + 2):
                    cand = tokens[i: i + k]
                    if len(cand) != k or (k == n and n == 1):
                        continue
                    # Near-exact spelling only: glued words match too loosely ("Jim any" ~ "jiminy").
                    glued = "".join(cand)
                    close = glued == joined or (
                        len(joined) >= 6 and difflib.SequenceMatcher(None, glued, joined).ratio() >= 0.9)
                    if close and greeted(i):
                        return result(agent, i + k)
                # 3) greeting glued to the name: "heyclaude", "hiclaude"
                tok = tokens[i]
                for g in greetings:
                    if len(g) > 1 and tok.startswith(g) and len(tok) > len(g) + 2 and _similar(tok[len(g):], joined):
                        return result(agent, i + 1)
    return None


_NOT = {"don't", "dont", "not", "never", "didn't", "won't", "shouldn't", "can't", "cannot"}


def is_end_phrase(text: str, phrases: list[str]) -> bool:
    words = " ".join(normalize(text))
    if not words:
        return False
    for p in phrases:
        p_norm = " ".join(normalize(p))
        if words == p_norm:
            return True
        if words.endswith(" " + p_norm) and len(words.split()) <= len(p_norm.split()) + 2:
            before = words[: -len(p_norm)].split()
            if before[-1] not in _NOT:  # "don't hang up"
                return True
    return False


class OpenWakeWordDetector:
    """Wraps openWakeWord. models maps agent name -> model path or built-in name (e.g. 'hey_jarvis')."""

    CHUNK = 1280  # 80 ms at 16 kHz, what openWakeWord expects

    def __init__(self, models: dict[str, str], threshold: float = 0.5) -> None:
        try:
            import openwakeword
            from openwakeword.model import Model
        except ImportError as e:
            raise RuntimeError("openWakeWord is not installed: pip install 'hey-agent[openwakeword]'") from e
        if not models:
            raise RuntimeError(
                "wake.engine = 'openwakeword' needs [wake.openwakeword_models], e.g. { claude = 'hey_claude.onnx' }"
            )
        try:
            openwakeword.utils.download_models()
        except Exception:
            pass
        self.threshold = threshold
        self._key_to_agent: dict[str, str] = {}
        specs: list[str] = []
        for agent, spec in models.items():
            specs.append(spec)
            key = Path(spec).stem if spec.endswith((".onnx", ".tflite")) else spec
            self._key_to_agent[key] = agent
        framework = "onnx" if any(s.endswith(".onnx") for s in specs) or True else "tflite"
        self.model = Model(wakeword_models=specs, inference_framework=framework)
        self._buf = np.zeros(0, dtype=np.int16)

    def feed(self, frame: np.ndarray) -> str | None:
        if frame.dtype != np.int16:
            frame = (np.clip(frame, -1, 1) * 32767).astype(np.int16)
        self._buf = np.concatenate([self._buf, frame])
        hit: str | None = None
        while len(self._buf) >= self.CHUNK:
            chunk, self._buf = self._buf[: self.CHUNK], self._buf[self.CHUNK :]
            scores: dict[str, Any] = self.model.predict(chunk)
            for key, score in scores.items():
                if score >= self.threshold:
                    agent = self._key_to_agent.get(key)
                    if agent is None:
                        for k, a in self._key_to_agent.items():
                            if k in key or key in k:
                                agent = a
                    if agent:
                        hit = agent
        if hit:
            self.model.reset()
        return hit

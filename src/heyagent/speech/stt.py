"""Speech-to-text backends. Local faster-whisper by default; OpenAI as a paid cloud option."""

from __future__ import annotations

import io
import re
import threading
import time
import wave
from typing import Any

import numpy as np


class STT:
    name = "base"
    # Words the recognizer should expect, e.g. the agents' names. Set by the engine.
    hint: str = ""
    # Whether transcribing speech that may turn out unfinished costs nothing but some computing.
    local = False

    def transcribe(self, audio: np.ndarray, sample_rate: int = 16000, hint: str | None = None) -> str:
        """`hint` replaces the default prompt for this one call (e.g. yes/no words at an approval)."""
        raise NotImplementedError

    def warmup(self) -> None:
        """Load what is needed, so the first request doesn't wait for it."""

    def maybe_unload(self) -> None:
        pass


def _load_whisper(name: str, **kwargs: Any) -> Any:
    from faster_whisper import WhisperModel

    class Whisper(WhisperModel):
        """Whisper always looks at 30 seconds of sound, silence added, and that is most of its work.
        `frames` (100 per second) cuts the silence down."""

        frames: int | None = None

        def encode(self, features: np.ndarray) -> Any:
            if self.frames and features.shape[-1] > self.frames:
                features = np.ascontiguousarray(features[..., :self.frames])
            return super().encode(features)

    return Whisper(name, **kwargs)


class FasterWhisperSTT(STT):
    name = "faster-whisper"
    local = True

    def __init__(self, model: str = "small.en", device: str = "cpu", compute_type: str = "int8",
                 language: str | None = "en", unload_after_idle_s: float = 600, beam_size: int = 5,
                 window_s: float = 20) -> None:
        self.model_name = model
        self.beam_size = max(1, int(beam_size or 1))
        self.window_s = float(window_s or 30)
        self.device = device
        self.compute_type = compute_type
        self.language = language or None
        self.unload_after_idle_s = unload_after_idle_s
        self._model: Any = None
        self._last_used = 0.0
        self._lock = threading.Lock()

    def _load(self) -> Any:
        if self._model is None:
            try:
                self._model = _load_whisper(self.model_name, device=self.device, compute_type=self.compute_type)
            except ImportError as e:
                raise RuntimeError("faster-whisper is not installed: pip install 'hey-agent[local]'") from e
            self._last_used = time.monotonic()
        return self._model

    def warmup(self) -> None:
        with self._lock:
            self._load()

    def transcribe(self, audio: np.ndarray, sample_rate: int = 16000, hint: str | None = None) -> str:
        prompt = self.hint if hint is None else hint
        if sample_rate != 16000:
            audio = resample(audio, sample_rate, 16000)
        audio = prepare_audio(audio)
        if audio.size == 0:
            return ""
        with self._lock:
            model = self._load()
            segments = self._segments(model, audio, prompt)
            kept = []
            for seg in segments:
                # Whisper's own "this was not speech" rule: drops noise it would otherwise caption.
                if getattr(seg, "no_speech_prob", 0.0) > 0.6 and getattr(seg, "avg_logprob", 0.0) < -1.0:
                    continue
                # "Bye." is what Whisper writes for a click or a breath, but it also ends a call, so
                # only drop it when Whisper itself doubts that anyone spoke.
                if seg.text.strip().lower() in ("bye.", "bye") and getattr(seg, "no_speech_prob", 0.0) > 0.5:
                    continue
                kept.append(seg.text.strip())
            text = " ".join(kept).strip()
            self._last_used = time.monotonic()
        return clean_transcript(text, prompt)

    def _segments(self, model: Any, audio: np.ndarray, prompt: str) -> list[Any]:
        def run(frames: int | None, **options: Any) -> list[Any]:
            model.frames = frames
            segments, _ = model.transcribe(
                audio,
                language=self.language,
                beam_size=self.beam_size,
                vad_filter=False,
                condition_on_previous_text=False,
                without_timestamps=True,
                initial_prompt=prompt or None,
                **options,
            )
            return list(segments)

        seconds = audio.size / 16000
        if seconds + 3 < self.window_s < 30:
            # With less silence Whisper is faster, but now and then says a short sentence twice or loops.
            # So it gets one try with a limited length, and anything doubtful is done the standard way.
            segments = run(int(self.window_s * 50) * 2, temperature=0.0, max_new_tokens=int(40 + 8 * seconds))
            if not _doubtful(segments):
                return segments
        return run(None)

    def maybe_unload(self) -> None:
        """Free the model's RAM after a long idle; it reloads in a second or two when needed."""
        if self._model is not None and self.unload_after_idle_s > 0:
            if time.monotonic() - self._last_used > self.unload_after_idle_s:
                with self._lock:
                    self._model = None


def _doubtful(segments: list[Any]) -> bool:
    for seg in segments:
        unsure = getattr(seg, "avg_logprob", 0.0) < -1.0 and getattr(seg, "no_speech_prob", 0.0) <= 0.6
        if unsure or getattr(seg, "compression_ratio", 0.0) > 2.4:
            return True
    words = re.findall(r"[\w']+", " ".join(seg.text for seg in segments).lower())
    half = len(words) // 2
    return half > 0 and words[:half] == words[half:]


class OpenAISTT(STT):
    name = "openai"

    def __init__(self, model: str = "gpt-4o-mini-transcribe", language: str | None = "en") -> None:
        try:
            from openai import OpenAI
        except ImportError as e:
            raise RuntimeError("pip install 'hey-agent[openai]' and set OPENAI_API_KEY") from e
        self.client = OpenAI()
        self.model = model
        self.language = language

    def transcribe(self, audio: np.ndarray, sample_rate: int = 16000, hint: str | None = None) -> str:
        prompt = self.hint if hint is None else hint
        buf = io.BytesIO()
        write_wav(buf, audio, sample_rate)
        kwargs: dict[str, Any] = {"model": self.model, "file": ("speech.wav", buf.getvalue(), "audio/wav")}
        if self.language:
            kwargs["language"] = self.language
        if prompt:
            kwargs["prompt"] = prompt
        result = self.client.audio.transcriptions.create(**kwargs)
        return clean_transcript(getattr(result, "text", "") or "")


# Whisper sometimes "hears" these in silence or noise.
_HALLUCINATIONS = {
    "you", "thank you.", "thanks for watching!", "thanks for watching.", ".", "",
    "thank you for watching.", "[blank_audio]", "(silence)", "[music]",
}


def clean_transcript(text: str, hint: str = "") -> str:
    t = " ".join(text.split())
    if t.lower() in _HALLUCINATIONS:
        return ""
    # With a prompt, Whisper sometimes "hears" the prompt itself in a burst of noise.
    if hint and len(t.split()) >= 4 and t.lower().strip(" .") in hint.lower():
        return ""
    return t


def prepare_audio(audio: np.ndarray) -> np.ndarray:
    """Remove DC offset and bring quiet recordings up to a level Whisper hears well.

    Laptop and headset mics on Windows often record at a few percent of full scale; Whisper is
    noticeably less accurate on audio that quiet. Gain is capped so background hiss isn't blown up.
    """
    a = np.asarray(audio, dtype=np.float32).reshape(-1)
    if a.size == 0:
        return a
    a = a - float(np.mean(a))
    peak = float(np.max(np.abs(a)))
    if 1e-4 < peak < 0.5:
        a = a * min(0.7 / peak, 10.0)
    return np.clip(a, -1.0, 1.0).astype(np.float32)


def write_wav(f, audio: np.ndarray, sample_rate: int) -> None:
    pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype(np.int16)
    with wave.open(f, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm.tobytes())


def resample(audio: np.ndarray, src: int, dst: int) -> np.ndarray:
    if src == dst or audio.size == 0:
        return audio.astype(np.float32)
    n = int(round(audio.size * dst / src))
    x_old = np.linspace(0, 1, audio.size, endpoint=False)
    x_new = np.linspace(0, 1, n, endpoint=False)
    return np.interp(x_new, x_old, audio).astype(np.float32)


def build_stt(cfg: dict[str, Any], wake: bool = False) -> STT:
    s = cfg["stt"]
    if s["backend"] == "openai" and not wake:
        return OpenAISTT(s.get("openai_model", "gpt-4o-mini-transcribe"), s.get("language"))
    if s["backend"] not in ("faster-whisper", "openai"):
        raise ValueError(f"Unknown stt.backend '{s['backend']}'")
    # Wake-word spotting always runs locally so idle listening never costs money.
    return FasterWhisperSTT(
        s["wake_model"] if wake else s["model"],
        s.get("device", "cpu"),
        s.get("compute_type", "int8"),
        s.get("language"),
        s.get("unload_after_idle_s", 600),
        s.get("beam_size", 5),
        s.get("window_s", 20),
    )

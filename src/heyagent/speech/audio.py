"""Microphone capture and interruptible playback, via sounddevice (PortAudio; works on Windows)."""

from __future__ import annotations

import queue
import random
import re
import threading
import time
from typing import Any, Callable

import numpy as np


def _sd():
    try:
        import sounddevice as sd
    except (ImportError, OSError) as e:
        raise RuntimeError("Audio needs the 'sounddevice' package and PortAudio: pip install sounddevice") from e
    return sd


def list_devices() -> str:
    return str(_sd().query_devices())


def _device(value: Any) -> Any:
    if value in (None, ""):
        return None
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return value


class Microphone:
    """Pushes fixed-size float32 frames into a queue from PortAudio's callback thread."""

    def __init__(self, sample_rate: int = 16000, frame_ms: int = 30, device: Any = None) -> None:
        self.sample_rate = sample_rate
        self.frame = int(sample_rate * frame_ms / 1000)
        self.device = _device(device)
        self.q: queue.Queue[np.ndarray] = queue.Queue(maxsize=2000)
        self._stream = None

    def _callback(self, indata, frames, time_info, status) -> None:  # noqa: ANN001
        try:
            self.q.put_nowait(indata[:, 0].copy())
        except queue.Full:
            pass

    def start(self) -> None:
        sd = _sd()
        self._stream = sd.InputStream(
            samplerate=self.sample_rate,
            blocksize=self.frame,
            channels=1,
            dtype="float32",
            device=self.device,
            callback=self._callback,
        )
        self._stream.start()

    def read(self, timeout: float = 0.1) -> np.ndarray | None:
        try:
            return self.q.get(timeout=timeout)
        except queue.Empty:
            return None

    def drain(self) -> None:
        while not self.q.empty():
            try:
                self.q.get_nowait()
            except queue.Empty:
                break

    def stop(self) -> None:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None


class Player:
    """Plays audio in small blocks so it can be stopped within ~50 ms (barge-in)."""

    def __init__(self, device: Any = None) -> None:
        self.device = _device(device)
        self._stop = threading.Event()
        self.playing = threading.Event()

    def play(self, audio: np.ndarray, sample_rate: int) -> bool:
        """Blocking. Returns False if interrupted."""
        sd = _sd()
        self._stop.clear()
        self.playing.set()
        block = max(256, sample_rate // 20)
        try:
            with sd.OutputStream(samplerate=sample_rate, channels=1, dtype="float32", device=self.device) as out:
                for i in range(0, len(audio), block):
                    if self._stop.is_set():
                        return False
                    out.write(np.ascontiguousarray(audio[i : i + block], dtype=np.float32).reshape(-1, 1))
            return True
        finally:
            self.playing.clear()

    def stop(self) -> None:
        self._stop.set()


def chime(kind: str = "wake", sample_rate: int = 24000) -> np.ndarray:
    """Soft two-note earcons, generated on the fly (no audio files needed)."""
    notes = {"wake": (660, 880), "sleep": (660, 440), "error": (330, 262),
             "allow": (784, 1047), "deny": (523, 392)}.get(kind, (660, 880))
    parts = []
    for f in notes:
        t = np.arange(int(sample_rate * 0.09)) / sample_rate
        env = np.sin(np.pi * t / t[-1]) ** 2
        parts.append(0.18 * env * np.sin(2 * np.pi * f * t))
    return np.concatenate(parts).astype(np.float32)


_SENTENCE_END = re.compile(r"(?<=[.!?;:])\s+|\n+")
_MARKDOWN = re.compile(r"(\*\*|__|`{1,3}|^#+\s*|^\s*[-*+]\s+|^\s*\d+\.\s+)", re.MULTILINE)
_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_URL = re.compile(r"https?://\S+")


def speakable(text: str) -> str:
    """Strip markdown and other things that sound bad when read aloud."""
    text = _LINK.sub(r"\1", text)
    text = _URL.sub("a link", text)
    text = re.sub(r"```.*?```", " I've put the code on screen. ", text, flags=re.DOTALL)
    text = _MARKDOWN.sub("", text)
    return " ".join(text.split())


class SentenceBuffer:
    """Collects streamed text and releases whole sentences, so speech can start early."""

    def __init__(self, min_chars: int = 12) -> None:
        self.buf = ""
        self.min_chars = min_chars

    def push(self, text: str) -> list[str]:
        if self.buf and not self.buf.endswith((" ", "\n")) and text and not text[0].isspace():
            # Whole messages (not deltas) arrive without separators.
            if self.buf.rstrip()[-1:] in ".!?":
                self.buf += " "
        self.buf += text
        out: list[str] = []
        parts = _SENTENCE_END.split(self.buf)
        if len(parts) > 1:
            done, self.buf = parts[:-1], parts[-1]
            pending = ""
            for p in done:
                pending = f"{pending} {p}".strip() if pending else p.strip()
                if len(pending) >= self.min_chars:
                    out.append(pending)
                    pending = ""
            if pending:
                self.buf = f"{pending} {self.buf}"
        return out

    def flush(self) -> list[str]:
        rest, self.buf = self.buf.strip(), ""
        return [rest] if rest else []


class Speaker:
    """Text in, voice out. Synthesis of the next sentence overlaps playback of the current one."""

    def __init__(self, tts, player: Player, on_event: Callable[..., None] | None = None) -> None:
        self.tts = tts
        self.player = player
        self.on_event = on_event or (lambda *a, **k: None)
        self._text_q: queue.Queue = queue.Queue()
        self._audio_q: queue.Queue = queue.Queue(maxsize=3)
        self._gen = 0  # bumping this drops everything queued
        self._pending = 0
        self._lock = threading.Lock()
        self._sentences = SentenceBuffer()
        self.voice: str | None = None
        self._last_error: str | None = None  # report a failure once, not once per sentence
        threading.Thread(target=self._synth_loop, daemon=True, name="tts-synth").start()
        threading.Thread(target=self._play_loop, daemon=True, name="tts-play").start()

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._pending > 0 or self.player.playing.is_set()

    def feed(self, text: str, voice: str | None = None) -> None:
        for sentence in self._sentences.push(text):
            self.say(sentence, voice)

    def flush(self, voice: str | None = None) -> None:
        for sentence in self._sentences.flush():
            self.say(sentence, voice)

    def say(self, text: str, voice: str | None = None) -> None:
        text = speakable(text)
        if not text:
            return
        with self._lock:
            self._pending += 1
            gen = self._gen
        self._text_q.put((gen, text, voice or self.voice))

    def play_audio(self, audio: np.ndarray, sample_rate: int) -> None:
        with self._lock:
            self._pending += 1
            gen = self._gen
        self._audio_q.put((gen, audio, sample_rate, None))

    def stop(self) -> None:
        """Barge-in: drop everything queued and cut the current sentence."""
        with self._lock:
            self._gen += 1
        self._sentences = SentenceBuffer()
        self.player.stop()

    def wait(self, timeout: float = 60) -> None:
        end = time.monotonic() + timeout
        while self.busy and time.monotonic() < end:
            time.sleep(0.05)

    def _done_one(self) -> None:
        with self._lock:
            self._pending = max(0, self._pending - 1)

    def _synth_loop(self) -> None:
        while True:
            gen, text, voice = self._text_q.get()
            if gen != self._gen:
                self._done_one()
                continue
            try:
                audio, sr = self.tts.synth(text, voice)
            except Exception as e:  # keep the conversation alive even if one sentence fails
                self._report("TTS failed", e)
                self._done_one()
                continue
            self._last_error = None
            self._audio_q.put((gen, audio, sr, text))

    def _report(self, what: str, e: Exception) -> None:
        """Emit an error once; the same failure on every following sentence stays quiet."""
        message = f"{what}: {' '.join(str(e).split())}"
        if message != self._last_error:
            self._last_error = message
            self.on_event("error", message=message)

    def _play_loop(self) -> None:
        while True:
            gen, audio, sr, text = self._audio_q.get()
            try:
                if gen == self._gen and audio is not None and len(audio):
                    if text:
                        self.on_event("speaking", text=text)
                    # Short fade-in avoids clicks between sentences.
                    self.player.play(audio, sr)
            except Exception as e:
                self._report("Playback failed", e)
            finally:
                self._done_one()


def pick(options: list[str]) -> str:
    return random.choice(options) if options else ""

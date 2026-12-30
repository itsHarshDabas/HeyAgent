"""Microphone capture and interruptible playback, via sounddevice (PortAudio; works on Windows)."""

from __future__ import annotations

import queue
import random
import re
import threading
import time
from typing import Any, Callable

import numpy as np

from heyagent.speech.echo import Played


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
        self._heard_at = 0.0

    def _callback(self, indata, frames, time_info, status) -> None:  # noqa: ANN001
        self._heard_at = time.monotonic()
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
        self._heard_at = time.monotonic()

    def silent_for(self) -> float:
        """Seconds since the last frame. A working microphone sends one every 30 ms, even in a silent
        room, so a few seconds without any means it was unplugged or its driver gave up."""
        return time.monotonic() - self._heard_at if self._stream is not None else 0.0

    def read(self, timeout: float = 0.1) -> np.ndarray | None:
        try:
            return self.q.get(timeout=timeout)
        except queue.Empty:
            return None

    def behind(self) -> float:
        """How many seconds ago the frame that read() returned last was heard."""
        return self.q.qsize() * self.frame / self.sample_rate

    def drain(self) -> None:
        while not self.q.empty():
            try:
                self.q.get_nowait()
            except queue.Empty:
                break

    def stop(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:  # an unplugged device can't be closed politely
                pass


_playback = threading.Lock()  # held while a sound plays


def rescan_devices() -> bool:
    """Make PortAudio look at the devices again: it only lists what was plugged in when it started.
    Any open stream dies, so this does nothing (and returns False) while a sound is playing."""
    if not _playback.acquire(blocking=False):
        return False
    try:
        sd = _sd()
        sd._terminate()
        sd._initialize()
        return True
    finally:
        _playback.release()


class Player:
    """Plays audio in small blocks so it can be stopped within ~50 ms (barge-in)."""

    def __init__(self, device: Any = None) -> None:
        self.device = _device(device)
        self._stop = threading.Event()
        self.playing = threading.Event()
        self.level = 0.0  # loudness of what is playing now (RMS), for the animations
        self.played = Played()  # what the microphone may hear of it

    def arm(self) -> None:
        """Forget an earlier stop(). Separate from play(), because clearing it there lost a stop()
        that came just before the first block: the agent then talked on after being interrupted."""
        self._stop.clear()

    def play(self, audio: np.ndarray, sample_rate: int) -> bool:
        """Blocking. Returns False if interrupted."""
        sd = _sd()
        self.playing.set()
        block = max(256, sample_rate // 20)
        try:
            rows = Played.analyse(audio, sample_rate)
            with _playback, sd.OutputStream(samplerate=sample_rate, channels=1, dtype="float32", device=self.device) as out:
                for i in range(0, len(audio), block):
                    if self._stop.is_set():
                        out.abort()  # drop what is still in the buffer instead of playing it out
                        self.played.cut()
                        return False
                    part = np.ascontiguousarray(audio[i : i + block], dtype=np.float32)
                    self.level = float(np.sqrt(np.mean(part * part)))
                    self.played.add(rows[i * 100 // sample_rate : (i + block) * 100 // sample_rate])
                    out.write(part.reshape(-1, 1))
            return True
        finally:
            self.level = 0.0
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
_EMPHASIS = re.compile(r"(?<![\w*])([*_])(?=\S)([^*_\n]+?)(?<=\S)\1(?![\w*])")  # *word*, _word_
_CLAUSE_END = re.compile(r"(?<=,)\s+(?=[^\W\d])")  # not inside "December 24, 2026"
LONG_SENTENCE = 70  # characters; the first sentence of a reply is spoken in two parts from here
CLAUSE_MIN = 20
CODE_ON_SCREEN = "I've put the code on screen."


def speakable(text: str) -> str:
    """Strip markdown and other things that sound bad when read aloud."""
    text = _LINK.sub(r"\1", text)
    text = _URL.sub("a link", text)
    text = re.sub(r"```.*?```", f" {CODE_ON_SCREEN} ", text, flags=re.DOTALL)
    text = _MARKDOWN.sub("", text)
    text = _EMPHASIS.sub(r"\2", text)
    return " ".join(text.split())


class SentenceBuffer:
    """Collects streamed text and releases whole sentences, so speech can start early.

    A voice is made for a whole piece at a time, so nothing is heard until the first one is done. That is
    why a long first sentence is cut at a comma, where a speaker takes a breath anyway.

    Code blocks are left out: read aloud line by line they are noise, and the reply is on screen.
    """

    def __init__(self, min_chars: int = 12) -> None:
        self.buf = ""
        self.min_chars = min_chars
        self._in_code = False
        self._mentioned_code = False
        self._first = True

    def push(self, text: str) -> list[str]:
        out = self._push(text)
        if not self._first or self._in_code:
            return out
        if out:
            self._first = False
            return [*_cut_at_clause(out[0]), *out[1:]]
        parts = _cut_at_clause(self.buf)
        if len(parts) == 2:
            self._first = False
            self.buf = parts[1]
            return [parts[0]]
        return out

    def _push(self, text: str) -> list[str]:
        if self.buf and text and self.buf[-1] in ".!?" and not (text[0].isspace() or text[0].islower() or text[0].isdigit()):
            # Whole messages (not deltas) arrive without separators. A lower-case letter or a digit
            # continues the same word instead: "v1." + "2", "example." + "com".
            self.buf += " "
        self.buf += text
        out: list[str] = []
        while "```" in self.buf:
            before, self.buf = self.buf.split("```", 1)
            if self._in_code:
                self._in_code = False
                continue
            self._in_code = True
            out += self._sentences(before + "\n")
            if not self._mentioned_code:
                self._mentioned_code = True
                out.append(CODE_ON_SCREEN)
        if self._in_code:
            self.buf = self.buf[-2:]  # may be the start of the closing fence
            return out
        rest, self.buf = self.buf, ""
        return out + self._sentences(rest, keep=True)

    def _sentences(self, text: str, keep: bool = False) -> list[str]:
        """Split into sentences. `keep` leaves an unfinished last one in the buffer."""
        out: list[str] = []
        parts = _SENTENCE_END.split(text)
        done, rest = (parts[:-1], parts[-1]) if keep else (parts, "")
        pending = ""
        for p in done:
            pending = f"{pending} {p}".strip() if pending else p.strip()
            if len(pending) >= self.min_chars:
                out.append(pending)
                pending = ""
        if keep:
            self.buf = f"{pending} {rest}" if pending else rest
        elif pending:
            out.append(pending)
        return out

    def flush(self) -> list[str]:
        rest = "" if self._in_code else self.buf.strip()
        self.buf = ""
        self._in_code = self._mentioned_code = False
        first, self._first = self._first, True
        if not rest:
            return []
        return _cut_at_clause(rest) if first else [rest]


def _cut_at_clause(sentence: str) -> list[str]:
    """A long sentence in two parts, the first as short as sounds natural. A short one stays whole."""
    if len(sentence) >= LONG_SENTENCE:
        for m in _CLAUSE_END.finditer(sentence):
            if m.start() >= CLAUSE_MIN and len(sentence) - m.end() >= CLAUSE_MIN:
                return [sentence[:m.start()].strip(), sentence[m.end():]]
    return [sentence]


class Speaker:
    """Text in, voice out. Synthesis of the next sentence overlaps playback of the current one."""

    def __init__(self, tts, player: Player, on_event: Callable[..., None] | None = None) -> None:
        self.tts = tts
        self.player = player
        self.on_event = on_event or (lambda *a, **k: None)
        self._text_q: queue.Queue = queue.Queue()
        self._audio_q: queue.Queue = queue.Queue()
        self._gen = 0  # bumping this drops everything queued
        self._pending = 0  # sentences and sounds of this generation that haven't finished playing
        self._voicing = False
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

    @property
    def audible(self) -> bool:
        """True while words come out: not for a chime, nor while a sentence is still being made."""
        return self._voicing

    def feed(self, text: str, voice: str | None = None) -> None:
        for sentence in self._sentences.push(text):
            self.say(sentence, voice)

    def flush(self, voice: str | None = None) -> None:
        for sentence in self._sentences.flush():
            self.say(sentence, voice)

    def say(self, text: str, voice: str | None = None, unless: Callable[[], bool] | None = None) -> None:
        """`unless` is asked right before the text is made and played: True means it isn't needed anymore."""
        text = speakable(text)
        if not text:
            return
        with self._lock:
            self._pending += 1
            gen = self._gen
        self._text_q.put((gen, text, voice or self.voice, unless))

    def play_audio(self, audio: np.ndarray, sample_rate: int) -> None:
        with self._lock:
            self._pending += 1
            gen = self._gen
        self._audio_q.put((gen, audio, sample_rate, None, None))

    def stop(self) -> None:
        """Barge-in: drop everything queued and cut the current sentence."""
        with self._lock:
            self._gen += 1
            self._pending = 0  # a sentence still being synthesized no longer counts as talking
        self._sentences = SentenceBuffer()
        self.player.stop()

    def wait(self, timeout: float = 60) -> None:
        end = time.monotonic() + timeout
        while self.busy and time.monotonic() < end:
            time.sleep(0.05)

    def _done_one(self, gen: int) -> None:
        with self._lock:
            if gen == self._gen:
                self._pending = max(0, self._pending - 1)

    def _synth_loop(self) -> None:
        while True:
            gen, text, voice, unless = self._text_q.get()
            # Stay a few sentences ahead of the voice, not more: they may never be needed.
            while gen == self._gen and self._audio_q.qsize() >= 3:
                time.sleep(0.02)
            if gen != self._gen:
                continue
            if unless is not None and unless():
                self._done_one(gen)
                continue
            try:
                audio, sr = self.tts.synth(text, voice)
            except Exception as e:  # keep the conversation alive even if one sentence fails
                self._report("TTS failed", e)
                self._done_one(gen)
                continue
            self._last_error = None
            self._audio_q.put((gen, audio, sr, text, unless))

    def _report(self, what: str, e: Exception) -> None:
        """Emit an error once; the same failure on every following sentence stays quiet."""
        message = f"{what}: {' '.join(str(e).split())}"
        if message != self._last_error:
            self._last_error = message
            self.on_event("error", message=message)

    def _play_loop(self) -> None:
        while True:
            gen, audio, sr, text, unless = self._audio_q.get()
            with self._lock:
                wanted = gen == self._gen and audio is not None and len(audio) > 0 and not (unless and unless())
                if wanted and hasattr(self.player, "arm"):
                    self.player.arm()  # under the lock, so a stop() from now on is not lost
            try:
                if wanted:
                    if text:
                        self._voicing = True
                        self.on_event("speaking", text=text, seconds=round(len(audio) / sr, 2))
                    self.player.play(audio, sr)
            except Exception as e:
                self._report("Playback failed", e)
            finally:
                self._voicing = False
                self._done_one(gen)


def pick(options: list[str]) -> str:
    return random.choice(options) if options else ""

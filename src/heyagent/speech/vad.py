"""Cheap energy-based voice activity detection and utterance segmentation.

This is the low-power gate: it costs a few microseconds per 30 ms frame, and nothing heavier
(Whisper, wake-word models) runs until it hears speech.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

import numpy as np


def rms(frame: np.ndarray) -> float:
    if frame.size == 0:
        return 0.0
    f = frame.astype(np.float32)
    if frame.dtype == np.int16:
        f /= 32768.0
    return float(np.sqrt(np.mean(f * f)))


STEADY_MS = 3600  # this long without the ups and downs of speech is background noise


@dataclass
class SegmentEvent:
    kind: str  # "start" | "end"
    audio: np.ndarray | None = None  # float32 mono at the input rate, for "end"


@dataclass
class Segmenter:
    sample_rate: int = 16000
    frame_ms: int = 30
    threshold: float = 0.008
    ratio: float = 3.0
    silence_ms: int = 800
    min_speech_ms: int = 250
    max_utterance_s: float = 30.0
    preroll_ms: int = 500  # keep the start of "hey", which is soft and easy to clip
    start_frames: int = 3

    noise: float = 0.003
    in_speech: bool = False
    _buf: list[np.ndarray] = field(default_factory=list)
    _pre: deque = field(default_factory=deque)
    _hot: int = 0
    _quiet: int = 0
    _speech_frames: int = 0
    _recent: deque = field(default_factory=deque)

    def __post_init__(self) -> None:
        self._pre = deque(maxlen=max(1, self.preroll_ms // self.frame_ms))
        self._recent = deque(maxlen=max(1, STEADY_MS // self.frame_ms))

    def is_speech(self, level: float, boost: float = 1.0) -> bool:
        return level > max(self.threshold, self.noise * self.ratio) * boost

    @property
    def quiet_ms(self) -> int:
        """How long the current utterance has been silent."""
        return self._quiet * self.frame_ms if self.in_speech else 0

    def heard(self) -> np.ndarray | None:
        """The utterance so far as float32, or None while there isn't enough of it to be speech."""
        if not self.in_speech or self._speech_frames * self.frame_ms < self.min_speech_ms:
            return None
        audio = np.concatenate(self._buf)
        return audio.astype(np.float32) / 32768.0 if audio.dtype == np.int16 else audio.astype(np.float32)

    def credit(self, frames: int) -> None:
        """This many frames of the utterance that has just begun were speech."""
        self._speech_frames = max(self._speech_frames, frames)

    def reset(self) -> None:
        self.in_speech = False
        self._buf = []
        self._pre.clear()
        self._recent.clear()
        self._hot = self._quiet = self._speech_frames = 0

    def _steady_noise(self) -> float | None:
        """The level of a constant hum (a fan, an AC) that was taken for speech, else None.

        The background estimate only learns between utterances. A fan that starts up louder than the
        bar was one endless utterance: the estimate never caught up and the wake word stopped working.
        Speech swings by a factor of ten or more within a few seconds; a hum hardly moves.
        """
        if len(self._recent) < (self._recent.maxlen or 1):
            return None
        low, mid, high = np.percentile(np.fromiter(self._recent, dtype=np.float32), (10, 50, 90))
        return float(mid) if high < low * 2 else None

    def feed(self, frame: np.ndarray, boost: float = 1.0, learn_noise: bool = True,
             speech: bool | None = None) -> SegmentEvent | None:
        """Feed one frame (float32 or int16). `boost` raises the bar. `speech` says what this frame is,
        instead of its loudness: while we talk, a loud frame may be our own voice.

        `learn_noise=False` stops the background-noise estimate from adapting. Pass it while our own
        voice is playing (and just after): otherwise the speaker echo is learnt as "background", the
        bar jumps several times higher, and a quick reply right after we stop talking is ignored.
        """
        level = rms(frame)
        if speech is None:
            speech = self.is_speech(level, boost)
        if not self.in_speech:
            if not speech:
                # Track background noise only while nobody (us included) is talking.
                if learn_noise and boost <= 1.0:
                    self.noise = 0.95 * self.noise + 0.05 * level
                self._hot = 0
                self._pre.append(frame)
                return None
            self._hot += 1
            self._pre.append(frame)
            if self._hot >= self.start_frames:
                self.in_speech = True
                self._buf = list(self._pre)
                self._pre.clear()
                self._quiet = 0
                self._speech_frames = self._hot
                return SegmentEvent("start")
            return None

        self._buf.append(frame)
        if learn_noise and boost <= 1.0:
            self._recent.append(level)
            hum = self._steady_noise() if len(self._buf) % 10 == 0 else None
            if hum is not None:
                self.noise = max(self.noise, hum)
                self.reset()
                return SegmentEvent("end", None)
        else:
            self._recent.clear()
        if speech:
            self._quiet = 0
            self._speech_frames += 1
        else:
            self._quiet += 1
        too_long = len(self._buf) * self.frame_ms >= self.max_utterance_s * 1000
        if self._quiet * self.frame_ms >= self.silence_ms or too_long:
            audio = self.heard()
            self.reset()
            return SegmentEvent("end", audio)
        return None

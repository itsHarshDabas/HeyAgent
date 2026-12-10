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

    def __post_init__(self) -> None:
        self._pre = deque(maxlen=max(1, self.preroll_ms // self.frame_ms))

    def is_speech(self, level: float, boost: float = 1.0) -> bool:
        return level > max(self.threshold, self.noise * self.ratio) * boost

    def reset(self) -> None:
        self.in_speech = False
        self._buf = []
        self._pre.clear()
        self._hot = self._quiet = self._speech_frames = 0

    def feed(self, frame: np.ndarray, boost: float = 1.0, learn_noise: bool = True) -> SegmentEvent | None:
        """Feed one frame (float32 or int16). `boost` raises the bar, e.g. while we're talking.

        `learn_noise=False` stops the background-noise estimate from adapting. Pass it while our own
        voice is playing (and just after): otherwise the speaker echo is learnt as "background", the
        bar jumps several times higher, and a quick reply right after we stop talking is ignored.
        """
        level = rms(frame)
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
        if speech:
            self._quiet = 0
            self._speech_frames += 1
        else:
            self._quiet += 1
        too_long = len(self._buf) * self.frame_ms >= self.max_utterance_s * 1000
        if self._quiet * self.frame_ms >= self.silence_ms or too_long:
            audio = np.concatenate(self._buf).astype(np.float32)
            if audio.dtype != np.float32 or np.abs(audio).max(initial=0) > 1.5:
                audio = audio / 32768.0
            enough = self._speech_frames * self.frame_ms >= self.min_speech_ms
            self.reset()
            if enough:
                return SegmentEvent("end", audio)
            return SegmentEvent("end", None)
        return None

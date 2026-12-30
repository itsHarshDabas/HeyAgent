"""Tells your voice from HeyAgent's own, which the microphone hears too when you use speakers.

The player notes down what it plays and when. From that and from what the microphone hears, this learns
how loud each pitch range of our voice comes back, and how late. What is clearly louder than that is you.
No sound is changed and nothing is recorded: it only compares loudness, a few numbers per 30 ms.
"""

from __future__ import annotations

import threading
import time
from collections import deque

import numpy as np

EDGES = (150, 300, 450, 650, 900, 1250, 1700, 2300, 3200, 4500, 7000)  # Hz: the pitch ranges
BANDS = len(EDGES) - 1
HOP_S = 0.01
WINDOW_S = 0.03
KEEP_S = 4.0  # of what was played
LAG_MAX_S = 0.6  # Bluetooth speakers are the slowest
LEARN_FRAMES = 200  # the last 6 s of our voice
LEARNT_AFTER = 30  # frames (0.9 s) before the estimate counts
SURE_AFTER = 100  # and before it counts in full
RELEARN_EVERY = 10
TAIL_S = 0.3  # a room holds on to a sound for a moment
TAIL_DB = 0.8  # and it fades by this much every 10 ms
SPREAD = 2.5  # our own voice comes back up to this many times louder than usual, for a frame
SPREAD_EARLY = 4.0
LEAK = 0.03  # small speakers distort: a bit of every loud pitch range turns up in the others
BANDS_YOU = 3  # this many pitch ranges must be louder than our voice explains
HITS, OF = 5, 8  # frames; speech dips between syllables, so they need not follow each other


def _bands(windows: np.ndarray, sample_rate: int) -> np.ndarray:
    """Loudness per pitch range (rows: windows), as RMS on the scale of the samples."""
    n = windows.shape[1]
    power = np.abs(np.fft.rfft(windows * np.hanning(n), axis=1)) ** 2 * (2 / (0.375 * n * n))
    at = np.searchsorted(np.fft.rfftfreq(n, 1 / sample_rate), EDGES)
    total = np.concatenate([np.zeros((len(windows), 1)), np.cumsum(power, axis=1)], axis=1)
    return np.sqrt(np.maximum(total[:, at[1:]] - total[:, at[:-1]], 0.0))


class Played:
    """What the player sent to the speakers lately. Written by the player's thread, read by the voice loop."""

    def __init__(self) -> None:
        self._rows: deque[tuple[float, np.ndarray]] = deque(maxlen=int(KEEP_S / HOP_S))
        self._lock = threading.Lock()
        self._until = 0.0

    @staticmethod
    def analyse(audio: np.ndarray, sample_rate: int) -> np.ndarray:
        """One row for every 10 ms of the sound."""
        hop, wide = int(sample_rate * HOP_S), int(sample_rate * WINDOW_S)
        padded = np.concatenate([np.asarray(audio, np.float32), np.zeros(wide, np.float32)])
        return _bands(np.lib.stride_tricks.sliding_window_view(padded, wide)[::hop], sample_rate)

    def add(self, rows: np.ndarray, now: float | None = None) -> None:
        """These rows were handed to the sound card. It plays them after what it already has."""
        now = time.monotonic() if now is None else now
        with self._lock:
            start = max(self._until, now)
            self._rows.extend((start + i * HOP_S, row) for i, row in enumerate(rows))
            self._until = start + len(rows) * HOP_S

    def cut(self, now: float | None = None) -> None:
        """The rest was dropped."""
        now = time.monotonic() if now is None else now
        with self._lock:
            while self._rows and self._rows[-1][0] > now:
                self._rows.pop()
            self._until = min(self._until, now)

    def grid(self, now: float, seconds: float) -> np.ndarray:
        """The last `seconds` before `now`, a row every 10 ms, newest first. Silence is zeros."""
        out = np.zeros((int(seconds / HOP_S), BANDS))
        with self._lock:
            for at, row in reversed(self._rows):
                i = int((now - at) / HOP_S)
                if i >= len(out):
                    break
                if i >= 0:
                    out[i] = np.maximum(out[i], row)
        return out


class EchoGuard:
    """Feed it every microphone frame while we talk. Its answer is True while somebody talks over us."""

    def __init__(self, played: Played, sample_rate: int = 16000) -> None:
        self.played = played
        self.sample_rate = sample_rate
        self.lag: int | None = None  # in rows of 10 ms
        self.gain: np.ndarray | None = None  # per pitch range: how loud our voice comes back
        self._noise = np.full(BANDS, 0.0005)
        self._mic: deque[np.ndarray] = deque(maxlen=LEARN_FRAMES)
        self._ref: deque[np.ndarray] = deque(maxlen=LEARN_FRAMES)  # what was played before each frame
        self._hits: deque[bool] = deque(maxlen=OF)
        self._since = 0
        self.last = False  # the frame it was fed last is somebody else than us

    @property
    def learnt(self) -> bool:
        return self.gain is not None

    def quiet(self, frame: np.ndarray) -> None:
        """A frame while nobody talks: the sound of the room."""
        self._noise += (self._measure(frame) - self._noise) * 0.05

    def restart(self) -> None:
        """We begin to talk again. What was learnt about the room stays."""
        self._hits.clear()

    def feed(self, frame: np.ndarray, now: float, threshold: float) -> bool:
        """`threshold`: how loud a frame must be to count as speech at all."""
        heard = self._measure(frame)
        ref = self.played.grid(now, LAG_MAX_S + TAIL_S + WINDOW_S)
        if ref.any():
            self._mic.append(heard)
            self._ref.append(ref)
            self._since += 1
            if self._since >= RELEARN_EVERY and len(self._mic) >= LEARNT_AFTER:
                self._since = 0
                self._learn()
        level = float(np.sqrt(np.mean(np.square(frame, dtype=np.float32))))
        self.last = level > threshold and self._is_you(heard, ref)
        self._hits.append(self.last)
        return sum(self._hits) >= HITS

    def _measure(self, frame: np.ndarray) -> np.ndarray:
        return _bands(np.asarray(frame, np.float32)[None, :], self.sample_rate)[0]

    def _is_you(self, heard: np.ndarray, ref: np.ndarray) -> bool:
        if not ref.any():
            return True  # nothing of ours can be in the air
        if self.gain is None or self.lag is None:
            return False  # the first second of our voice ever: not known yet what it sounds like in this room
        spread = SPREAD if len(self._mic) >= SURE_AFTER else SPREAD_EARLY
        ours = self._window(ref, self.lag) * self.gain
        bar = np.maximum(np.maximum(ours, ours.max() * LEAK) * spread, self._noise * 3)
        return int(np.count_nonzero(heard > bar)) >= BANDS_YOU

    @staticmethod
    def _window(ref: np.ndarray, lag: int) -> np.ndarray:
        """The loudest that can be heard now of what was played: around `lag` ago, and the tail of before."""
        start = max(0, lag - 2)
        fade = 10 ** (-np.maximum(0, np.arange(int(TAIL_S / HOP_S) + 3) - 5) * TAIL_DB / 20)
        rows = ref[..., start:start + len(fade), :]
        return np.max(rows * fade[:rows.shape[-2], None], axis=-2)

    def _learn(self) -> None:
        mic, refs = np.stack(self._mic), np.stack(self._ref)
        # How late: the delay at which the ups and downs of what we play fit what is heard best.
        heard = np.log(mic.sum(axis=1) + 1e-4)
        heard = heard - heard.mean()
        loud = np.log(refs.sum(axis=2) + 1e-3)
        loud = loud - loud.mean(axis=0)
        fit = (heard @ loud) / (np.linalg.norm(heard) * np.linalg.norm(loud, axis=0) + 1e-9)
        lags = int(LAG_MAX_S / HOP_S)
        best = int(np.argmax(fit[:lags]))
        if fit[best] > 0.5 or self.lag is None:
            self.lag = best
        # How loud: the middle of what was seen, so that you talking for a while doesn't count as our voice.
        ref = self._window(refs, self.lag)
        gain = np.zeros(BANDS)
        for b in range(BANDS):
            on = ref[:, b] > max(1e-4, 0.3 * float(ref[:, b].max()))
            gain[b] = float(np.median(mic[on, b] / ref[on, b])) if on.sum() >= 5 else (
                self.gain[b] if self.gain is not None else 0.0)
        self.gain = gain

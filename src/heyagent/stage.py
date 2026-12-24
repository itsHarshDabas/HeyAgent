"""The animated picture in the terminal UI: the HeyAgent bubble with sound running through it.

Everything is painted into a small RGB image. The terminal shows two pixels per character cell with
half blocks (the upper one as text color, the lower one as background), which makes them square.
Shapes are signed distance fields, so their edges are smooth even at 20 pixels wide.
"""

from __future__ import annotations

import math
from collections import deque
from functools import lru_cache

import numpy as np

RADIUS = 17.5  # of the bubble, in its own units

QUIET = {"idle", "muted", "offline"}
HISTORY = 160


def rgb(color: str) -> np.ndarray:
    c = color.lstrip("#")
    return np.array([int(c[i:i + 2], 16) for i in (0, 2, 4)], dtype=np.float32)


def _segment(x, y, ax, ay, bx, by):
    """Distance to a line from a to b."""
    dx, dy = bx - ax, by - ay
    t = np.clip(((x - ax) * dx + (y - ay) * dy) / max(1e-6, dx * dx + dy * dy), 0, 1)
    return np.hypot(x - ax - t * dx, y - ay - t * dy)


def _box(x, y, cx, cy, hw, hh, r):
    """Distance to a rounded box."""
    qx, qy = np.abs(x - cx) - hw + r, np.abs(y - cy) - hh + r
    return np.hypot(np.maximum(qx, 0), np.maximum(qy, 0)) + np.minimum(np.maximum(qx, qy), 0) - r


def _icon_distance(kind: str, x, y, stroke: float):
    """The agents' icons in a 24 x 24 box: the shapes of heyagent/bubble/icons.py with a thicker line."""
    if kind == "codex":  # a terminal prompt
        lines = ((4, 6, 10, 12), (10, 12, 4, 18), (13, 18, 20, 18))
    elif kind == "gemini":  # a four-point sparkle
        u, v = np.abs(x - 12) / 11.5, np.abs(y - 12) / 11.5
        return (np.power(np.power(u, 0.62) + np.power(v, 0.62), 1 / 0.62) - 1) * 5.5
    elif kind == "opencode":  # code brackets
        lines = ((8, 6, 2.5, 12), (2.5, 12, 8, 18), (16, 6, 21.5, 12), (21.5, 12, 16, 18))
    elif kind == "kilo":  # a K
        lines = ((6, 3.5, 6, 20.5), (18, 4, 7.5, 12), (7.5, 12, 18, 20))
    elif kind == "cline":  # a small robot
        head = np.abs(_box(x, y, 12, 13.5, 9, 7, 3.5)) - stroke / 2
        eyes = np.minimum(np.hypot(x - 8.4, y - 13.5), np.hypot(x - 15.6, y - 13.5)) - max(1.5, stroke * 0.55)
        return np.minimum(np.minimum(head, eyes), _segment(x, y, 12, 2.5, 12, 5) - stroke / 2)
    elif kind == "copilot":  # flying goggles
        lenses = np.minimum(np.hypot(x - 6.7, y - 13.5), np.hypot(x - 17.3, y - 13.5))
        return np.minimum(np.abs(lenses - 4.6) - stroke / 2, _segment(x, y, 6.5, 5, 17.5, 5) - stroke / 2)
    elif kind == "qwen":  # a Q
        return np.minimum(np.abs(np.hypot(x - 11.5, y - 11.5) - 8) - stroke / 2,
                          _segment(x, y, 14, 14, 21, 21) - stroke / 2)
    elif kind == "droid":  # a diamond with a core
        edge = np.abs(np.abs(x - 12) + np.abs(y - 12) - 9.5) / 1.414 - stroke / 2
        return np.minimum(edge, np.hypot(x - 12, y - 12) - max(2.2, stroke * 0.7))
    elif kind == "pi":  # the letter pi
        lines = ((3.5, 6.5, 20.5, 6.5), (8.5, 6.5, 8.5, 20), (15.5, 6.5, 15.5, 20))
    elif kind == "omp":  # pi between brackets
        lines = ((2, 3, 2, 21), (2, 3, 5, 3), (2, 21, 5, 21), (22, 3, 22, 21), (19, 3, 22, 3), (19, 21, 22, 21), (7.5, 8, 16.5, 8), (9.6, 8, 9.6, 16.5), (14.4, 8, 14.4, 16.5))
    elif kind == "hermes":  # a staff with wings
        lines = ((12, 4, 12, 21.5), (12, 11, 2.5, 4.5), (12, 11, 21.5, 4.5), (12, 11, 4.5, 10), (12, 11, 19.5, 10), (8, 17, 16, 17))
    elif kind == "openclaw":  # three marks of a claw
        lines = ((8.5, 3.5, 4, 19.5), (14.5, 3.5, 10, 20.5), (20.5, 3.5, 16, 19.5))
    elif kind == "dsh":  # two waves
        lines = ((2, 10, 7, 5.5), (7, 5.5, 17, 10.5), (17, 10.5, 22, 6), (2, 18, 7, 13.5), (7, 13.5, 17, 18.5), (17, 18.5, 22, 14))
    elif kind == "question":
        arc = np.abs(np.hypot(x - 12, y - 8) - 5) - stroke / 2
        arc = np.where((y > 8) & (x < 12), 99, arc)
        stem = np.minimum(_segment(x, y, 12, 13, 12, 15) - stroke / 2, np.hypot(x - 12, y - 20.5) - stroke * 0.62)
        return np.minimum(arc, stem)
    elif kind == "muted":  # crossed out
        ring = np.abs(np.hypot(x - 12, y - 12) - 9) - stroke / 2
        return np.minimum(ring, _segment(x, y, 6, 6, 18, 18) - stroke / 2)
    else:  # a rounded spark
        lines = ((12, 1, 12, 23), (1, 12, 23, 12), (4.6, 4.6, 19.4, 19.4), (19.4, 4.6, 4.6, 19.4))
        stroke *= 0.72  # eight rays meet in the middle; thicker ones melt into a ball
    return np.minimum.reduce([_segment(x, y, *line) for line in lines]) - stroke / 2


@lru_cache(maxsize=64)
def icon_mask(kind: str, size: int, sub_x: int = 0, sub_y: int = 0) -> np.ndarray:
    """How much of each pixel the icon covers (0..1), for a size x size picture. `sub` shifts it by
    quarter pixels, so it sits exactly in the middle of the bubble."""
    n = 6  # samples per pixel and axis
    axis = (np.arange((size + 1) * n) + 0.5) / n
    y, x = np.meshgrid((axis - sub_y / 4) * 24 / size, (axis - sub_x / 4) * 24 / size, indexing="ij")
    stroke = max(2.6, 1.45 * 24 / size)
    inside = (_icon_distance(kind, x, y, stroke) < 0).astype(np.float32)
    return inside.reshape(size + 1, n, size + 1, n).mean(axis=(1, 3))


class Stage:
    """Holds the sound history and paints one frame at a time."""

    def __init__(self) -> None:
        self.state = "idle"
        self.color = "#7c8aa5"
        self.icon = "claude"
        self.background = "#0b0e14"
        self.mic = 0.0  # 0..1, latest readings
        self.voice = 0.0
        self._level = 0.0
        self._sound: deque[float] = deque([0.0] * HISTORY, maxlen=HISTORY)
        self._frame = 0

    # ------------------------------------------------------------------ sound
    def step(self, t: float) -> None:
        """Advance the sound by one frame. Readings arrive ten times a second, frames twice as often."""
        self._frame += 1
        s = self.state
        if s == "speaking":
            target = self.voice
        elif s in ("listening", "hearing", "transcribing", "approval"):
            target = self.mic
        else:
            target = 0.0
        self._level += (target - self._level) * (0.6 if target > self._level else 0.25)
        # A voice is never a smooth line: two unrelated waves break it up into syllables.
        ripple = 0.55 + 0.45 * math.sin(self._frame * 1.9) * math.sin(self._frame * 0.83 + 1)
        self._sound.appendleft(min(1.0, self._level * (0.45 + 0.55 * ripple)))

    @property
    def lively(self) -> bool:
        """Whether there is something to see that needs a smooth frame rate."""
        return self.state not in QUIET or max(self._sound) > 0.02

    # ------------------------------------------------------------------ painting
    def paint(self, width: int, height: int, t: float) -> np.ndarray:
        """A height x width x 3 picture (uint8)."""
        state, back = self.state, rgb(self.background)
        color = rgb(self.color)
        out = np.empty((height, width, 3), dtype=np.float32)
        out[:] = back
        y, x = np.mgrid[0:height, 0:width].astype(np.float32) + 0.5

        quiet = state in QUIET
        breath = math.sin(t * (1.1 if quiet else 1.9))
        scale = height * (0.70 if height > 12 else 0.74) / (2 * RADIUS)
        scale *= 1 + 0.02 * breath + (0.09 * self._level if state == "speaking" else 0.04 * self._level)
        mid_x, mid_y = width / 2, height * 0.5 + 0.2 * breath
        ux, uy = (x - mid_x) / scale / RADIUS, (y - mid_y) / scale / RADIUS  # -1..1 across the bubble
        d = (np.hypot(ux, uy) - 1) * RADIUS * scale  # to its edge in pixels, negative inside

        self._bars(out, d, x, y, mid_x, color, back, t, scale)

        # Glow around the bubble.
        glow = {"idle": 0.10, "muted": 0.0, "offline": 0.0}.get(state, 0.26 + 0.22 * self._level)
        if glow:
            spread = height * 0.16
            a = glow * np.exp(-np.maximum(d, 0) / spread) * (d > 0)
            out += (color - out) * a[..., None]

        if state in ("listening", "hearing", "approval"):  # rings: "I'm all ears"
            reach = height * 0.62
            for phase in (0.0, 0.5):
                p = (t * 0.55 + phase) % 1.0
                a = 0.34 * (1 - p) ** 1.5 * np.exp(-((d - p * reach) / 0.75) ** 2) * (d > 0)
                out += (color - out) * a[..., None]

        # The bubble itself: a ball, lit from the top left like the floating one.
        light = np.clip(np.hypot(ux + 0.32, uy + 0.44) / 1.55, 0, 1)[..., None]
        bright, dark = color + (255 - color) * 0.36, color * 0.66
        body = np.where(light < 0.5, bright + (color - bright) * light * 2, color + (dark - color) * (light * 2 - 1))
        if state in ("thinking", "transcribing"):  # a sheen that sweeps across
            pos = (t * 0.75) % 1.6 * 4 - 2.2
            sheen = 0.50 * np.exp(-((ux + uy * 0.5 - pos) / 0.42) ** 2)
            body += (255 - body) * sheen[..., None]
        cover = np.clip(0.5 - d, 0, 1)[..., None]
        out += (body - out) * cover

        if state in ("thinking", "transcribing"):
            self._orbit(out, x, y, mid_x, mid_y, scale, d, color, t)
        self._icon(out, mid_x, mid_y, scale, state)
        return np.clip(out, 0, 255).astype(np.uint8)

    def _icon(self, out, mid_x, mid_y, scale, state) -> None:
        kind = {"approval": "question", "muted": "muted"}.get(state, self.icon)
        size = int(round(23 * scale))
        if size < 7:  # too few pixels to be more than a blot
            return
        left, top = mid_x - size / 2, mid_y - size / 2
        ix, iy = int(math.floor(left)), int(math.floor(top))
        mask = icon_mask(kind, size, int((left - ix) * 4), int((top - iy) * 4))
        h, w = out.shape[:2]
        y0, x0 = max(0, iy), max(0, ix)
        y1, x1 = min(h, iy + size + 1), min(w, ix + size + 1)
        if y1 <= y0 or x1 <= x0:
            return
        part = mask[y0 - iy:y1 - iy, x0 - ix:x1 - ix, None]
        strength = 0.62 if state in QUIET else 0.97
        out[y0:y1, x0:x1] += (255 - out[y0:y1, x0:x1]) * part * strength

    @staticmethod
    def _orbit(out, x, y, mid_x, mid_y, scale, d, color, t) -> None:
        """Three sparks circling the bubble while an agent works; they pass behind it."""
        rx, ry = RADIUS * scale + 5, RADIUS * 0.42 * scale
        bright = color + (255 - color) * 0.45
        for i in range(3):
            for back in range(5):  # a short tail
                a = t * 2.4 + i * math.tau / 3 - back * 0.10
                px, py = mid_x + rx * math.cos(a), mid_y + ry * math.sin(a) + 0.6
                dot = np.exp(-(((x - px) ** 2 + (y - py) ** 2) / (1.0 - back * 0.12))) * (1.0 - back * 0.2)
                if math.sin(a) < 0:
                    dot = dot * (d > 0.4) * 0.7
                out += (bright - out) * np.clip(dot, 0, 1)[..., None]

    def _bars(self, out, d, x, y, mid_x, color, back, t, scale) -> None:
        """A waveform on both sides. Your voice runs in towards the bubble, the agent's runs out of it."""
        height, width = out.shape[:2]
        start = RADIUS * scale + max(3.0, height * 0.22)
        count = int((width / 2 - start) // 2)
        if count < 3:
            return
        i = np.arange(count)
        sound = np.fromiter(self._sound, dtype=np.float32)
        if self.state == "speaking":
            amp = sound[np.minimum(i, HISTORY - 1)]
        else:
            amp = sound[np.minimum(count - 1 - i, HISTORY - 1)]
        far = i / max(1, count - 1)
        amp = amp * (1 - 0.55 * far ** 1.5)
        tallest = height * 0.44
        rest = 0.5 + 0.22 * np.sin(t * 1.6 - i * 0.45)  # a calm line when it's quiet
        if self.state in ("thinking", "transcribing"):
            rest = 0.5 + height * 0.085 * np.exp(-((((far * 1.3 - t * 0.8) % 1.3) - 0.3) / 0.13) ** 2)
        elif self.state in ("muted", "offline"):
            rest = np.full(count, 0.5)
        half = np.maximum(rest, amp * tallest)

        strength = {"idle": 0.34, "muted": 0.22, "offline": 0.16}.get(self.state, 0.85)
        fade = strength * (1 - 0.72 * far) * (0.55 + 0.45 * np.minimum(1, half / 2))
        tip = color + (255 - color) * 0.25
        center = height / 2
        rows = np.abs(np.arange(height) + 0.5 - center)[:, None]
        cover = np.clip(half[None, :] + 0.5 - rows, 0, 1) * fade[None, :]
        shade = np.clip(rows / max(1.0, tallest), 0, 1)[..., None]
        paint = color + (tip - color) * shade
        for side in (-1, 1):
            cols = np.round(mid_x - 0.5 + side * (start + i * 2)).astype(int)
            ok = (cols >= 0) & (cols < width)
            a = cover[:, ok, None]
            out[:, cols[ok]] += (paint - out[:, cols[ok]]) * a

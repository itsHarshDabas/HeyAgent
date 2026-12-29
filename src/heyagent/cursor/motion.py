"""Where an agent's cursor is and how it looks at any moment. No Windows code here, so it can be tested."""

from __future__ import annotations

import math
from dataclasses import dataclass

from heyagent.cursor.art import BLINK, HAPPY, OPEN

GLIDE_S = 0.32  # to anywhere on the screen
FROM_PX = 90  # it comes in from this far away the first time
FADE_S = 0.35
STAYS_S = 25.0  # without anything to do, before it fades away
RING_S = 0.5
BLINK_EVERY_S, BLINK_S = 3.6, 0.14


@dataclass(frozen=True)
class Look:
    x: int
    y: int
    alpha: float  # in steps, so that it isn't drawn again for nothing
    eyes: str
    ring: float | None  # how far the circle of a click has come, 0 to 1


class Motion:
    def __init__(self) -> None:
        self._from = self._to = (0.0, 0.0)
        self._left_at = -math.inf  # when it began to move
        self._shown_at: float | None = None
        self._active_at = -math.inf
        self._pressed_at = -math.inf

    def move(self, x: float, y: float, now: float) -> None:
        if self._shown_at is None or self._alpha(now) == 0:
            self._from = (x + FROM_PX, y + FROM_PX * 0.7)
            self._shown_at = now
        elif (x, y) != self._to:
            self._from = self._at(now)
        else:
            self._active_at = now
            return
        self._to, self._left_at, self._active_at = (x, y), now, now

    def press(self, now: float) -> None:
        """A click where it is, or where it is going."""
        if self._shown_at is not None:
            self._pressed_at = max(now, self._left_at + GLIDE_S)
            self._active_at = now

    def stay(self, now: float) -> None:
        """It is still at work, also when it doesn't move."""
        self._active_at = now

    def _at(self, now: float) -> tuple[float, float]:
        k = min(max((now - self._left_at) / GLIDE_S, 0), 1)
        k = 1 - (1 - k) ** 3
        (ax, ay), (bx, by) = self._from, self._to
        return ax + (bx - ax) * k, ay + (by - ay) * k

    def _alpha(self, now: float) -> float:
        if self._shown_at is None:
            return 0.0
        there = min((now - self._shown_at) / FADE_S, 1)
        gone = max((now - self._active_at - STAYS_S) / FADE_S, 0)
        return max(round(min(there, 1 - gone) * 12) / 12, 0.0)

    def look(self, now: float) -> Look | None:
        """None while there is nothing to see."""
        alpha = self._alpha(now)
        if self._shown_at is None or (alpha == 0 and now - self._active_at > 1):
            return None
        x, y = self._at(now)
        since = now - self._pressed_at
        ring = since / RING_S if 0 <= since < RING_S else None
        blinks = (now - self._shown_at) % BLINK_EVERY_S > BLINK_EVERY_S - BLINK_S
        eyes = HAPPY if 0 <= since < RING_S * 1.6 else BLINK if blinks else OPEN
        return Look(round(x), round(y), alpha, eyes, ring)

    def moving(self, now: float) -> bool:
        """Whether the next picture is needed at once."""
        return (now - self._left_at < GLIDE_S or -GLIDE_S < now - self._pressed_at < RING_S
                or (self._shown_at is not None and now - self._shown_at < FADE_S)
                or 0 < now - self._active_at - STAYS_S < FADE_S)

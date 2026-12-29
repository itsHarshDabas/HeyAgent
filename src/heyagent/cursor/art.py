"""What an agent's cursor looks like: a soft little arrow in the agent's color, with a face.

Drawn with numpy only, at any size, so the program that shows it needs nothing extra. Pictures are
float arrays (height, width, 4), RGBA from 0 to 1, with the color already multiplied by the alpha.
"""

from __future__ import annotations

import numpy as np

# The body in a square of 100, before its corners are rounded. The first point is the tip.
_BODY = ((11.0, 11.0), (85.0, 41.0), (59.0, 59.0), (41.0, 85.0))
_ROUND = 11.0  # how much is added around it, which makes the corners round
_RIM = 5.5  # the white line around that
_EYES = ((33.5, 50.5), (50.5, 34.5))
_TILT = -0.74  # the face looks along the arrow
SIZE = 100.0
MARGIN = 14.0  # room for the shadow
TIP = (3.2, 3.2)  # where the arrow points, in the same square

OPEN, BLINK, HAPPY = "open", "blink", "happy"
INK = (0.09, 0.10, 0.16)


def rgb(color: str) -> tuple[float, float, float]:
    text = color.lstrip("#")
    if len(text) == 3:
        text = "".join(c * 2 for c in text)
    return int(text[0:2], 16) / 255, int(text[2:4], 16) / 255, int(text[4:6], 16) / 255


def _mix(a: tuple[float, ...], b: tuple[float, ...], k: float) -> tuple[float, ...]:
    return tuple(x + (y - x) * k for x, y in zip(a, b))


def _polygon(x: np.ndarray, y: np.ndarray, points: tuple[tuple[float, float], ...]) -> np.ndarray:
    """Distance to a polygon, negative inside."""
    far = np.full(x.shape, 1e9)
    inside = np.zeros(x.shape, bool)
    for (ax, ay), (bx, by) in zip(points, points[1:] + points[:1]):
        ex, ey = bx - ax, by - ay
        k = np.clip(((x - ax) * ex + (y - ay) * ey) / (ex * ex + ey * ey), 0, 1)
        far = np.minimum(far, np.hypot(x - ax - k * ex, y - ay - k * ey))
        if ay != by:
            inside ^= ((ay > y) != (by > y)) & (x < ex * (y - ay) / ey + ax)
    return np.where(inside, -far, far)


def _over(canvas: np.ndarray, cover: np.ndarray, color: np.ndarray | tuple[float, ...]) -> None:
    """Put a color on the canvas wherever `cover` says, from 0 to 1."""
    cover = cover[..., None]
    canvas *= 1 - cover
    canvas[..., :3] += cover * np.asarray(color)
    canvas[..., 3:] += cover


def draw(color: str, pixels: int, eyes: str = OPEN) -> np.ndarray:
    """The cursor with its square `pixels` wide, plus the margin on every side."""
    unit = SIZE / pixels
    full = round((SIZE + 2 * MARGIN) / unit)
    at = (np.arange(full) + 0.5) * unit - MARGIN
    x, y = np.meshgrid(at, at)
    base = rgb(color)
    out = np.zeros((full, full, 4))

    def edge(distance: np.ndarray) -> np.ndarray:
        return np.clip(0.5 - distance / unit, 0, 1)

    shadow = _polygon(x - 2, y - 5, _BODY) - _ROUND - _RIM
    _over(out, 0.34 * np.clip(0.5 - shadow / 14, 0, 1) ** 1.6, (0.03, 0.04, 0.09))
    body = _polygon(x, y, _BODY) - _ROUND
    _over(out, edge(body - _RIM), (1, 1, 1))
    # Light from the top left, so it looks soft.
    k = np.clip((x + y) / 150, 0, 1)[..., None]
    light, dark = np.array(_mix(base, (1, 1, 1), 0.26)), np.array(_mix(base, (0.04, 0.05, 0.12), 0.09))
    _over(out, edge(body), light * (1 - k) + dark * k)

    across, along = (np.cos(_TILT), np.sin(_TILT)), (-np.sin(_TILT), np.cos(_TILT))
    for ex, ey in _EYES:
        u = (x - ex) * across[0] + (y - ey) * across[1]
        v = (x - ex) * along[0] + (y - ey) * along[1]
        if eyes == OPEN:
            _over(out, edge((np.hypot(u / 6.4, v / 8.6) - 1) * 7.2), INK)
            _over(out, edge(np.hypot(u + 1.8, v + 3.2) - 2.7), (1, 1, 1))
        elif eyes == HAPPY:  # ^ ^
            _over(out, edge(np.where(v < 2, np.abs(np.hypot(u, v - 2) - 6.2), 9.0) - 2.3), INK)
        else:
            _over(out, edge(np.hypot(np.maximum(np.abs(u) - 5.4, 0), v) - 2.2), INK)
    # Cheeks and a small smile between them.
    cheek = _mix(base, (1.0, 0.35, 0.45), 0.55)
    for (ex, ey), side in zip(_EYES, (-1, 1)):
        cx = ex + along[0] * 12.5 + across[0] * 4.5 * side
        cy = ey + along[1] * 12.5 + across[1] * 4.5 * side
        _over(out, 0.55 * edge(np.hypot(x - cx, y - cy) - 4.4), cheek)
    mx = sum(e[0] for e in _EYES) / 2 + along[0] * 8
    my = sum(e[1] for e in _EYES) / 2 + along[1] * 8
    u = (x - mx) * across[0] + (y - my) * across[1]
    v = (x - mx) * along[0] + (y - my) * along[1]
    _over(out, edge(np.where(v > 0, np.abs(np.hypot(u, v) - 4), 9.0) - 1.7), INK)
    return out


def ring(color: str, canvas: np.ndarray, center: tuple[float, float], radius: float, width: float, alpha: float) -> None:
    """The circle that runs out from where it clicked."""
    y, x = np.ogrid[: canvas.shape[0], : canvas.shape[1]]
    far = np.abs(np.hypot(x + 0.5 - center[0], y + 0.5 - center[1]) - radius) - width / 2
    _over(canvas, alpha * np.clip(0.5 - far, 0, 1), _mix(rgb(color), (1, 1, 1), 0.15))


def name_tag(color: str, letters: np.ndarray, scale: float) -> np.ndarray:
    """A pill with the agent's name. `letters` is how much ink each pixel of the text has, 0 to 1."""
    pad_x, pad_y = round(8 * scale), round(3 * scale)
    height, width = letters.shape[0] + 2 * pad_y, letters.shape[1] + 2 * pad_x
    y, x = np.mgrid[:height, :width] + 0.5
    r = height / 2
    far = np.hypot(np.maximum(np.maximum(r - x, x - (width - r)), 0), y - r) - r
    out = np.zeros((height, width, 4))
    base = rgb(color)
    _over(out, np.clip(0.5 - far, 0, 1), base)
    ink = np.zeros((height, width))
    ink[pad_y: pad_y + letters.shape[0], pad_x: pad_x + letters.shape[1]] = letters
    bright = 0.299 * base[0] + 0.587 * base[1] + 0.114 * base[2] > 0.5
    _over(out, ink, INK if bright else (1, 1, 1))
    return out


def paste(canvas: np.ndarray, picture: np.ndarray, left: int, top: int, alpha: float = 1.0) -> None:
    """Put a picture on the canvas; what falls outside is cut off."""
    x0, y0 = max(left, 0), max(top, 0)
    x1, y1 = min(left + picture.shape[1], canvas.shape[1]), min(top + picture.shape[0], canvas.shape[0])
    if x0 >= x1 or y0 >= y1:
        return
    part = picture[y0 - top: y1 - top, x0 - left: x1 - left] * alpha
    there = canvas[y0:y1, x0:x1]
    there *= 1 - part[..., 3:]
    there += part

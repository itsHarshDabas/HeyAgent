"""The floating bubble window (Qt). Run it with `heyagent bubble`."""

from __future__ import annotations

import json
import math
import os
import signal
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QByteArray, QObject, QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QAction, QColor, QConicalGradient, QCursor, QFont, QFontMetrics, QGuiApplication, QIcon,
                           QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient, QScreen)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication, QMenu, QWidget

from heyagent import paths
from heyagent.bubble import close_requested
from heyagent.bubble import hotkey as hk
from heyagent.bubble.icons import svg
from heyagent.bubble.model import RED, BubbleModel, Pill
from heyagent.control import ControlClient

FPS = 60  # while something moves quickly
IDLE_FPS = 20  # sleeping / muted / offline: only a slow breath, so spare the CPU for speech
GLOW = 34  # transparent margin around the bubble, for its glow and rings
EDGE = 8  # the opened bubble keeps this far from the sides of the screen
CARD = "#0c0f16"
BRIGHT, DIM = "#f3f4f6", "#828ba0"

# The opened bubble. All in pixels.
HEAD = 65  # room for the round part, left of the text
LINE = 19
PILL_H = 60  # with one line of text; every further line adds LINE
TEXT_MAX = 330
CARD_TEXT = 364  # a permission question is a card: as wide as its three buttons and the hint
CARD_LINES = 3
BUTTON_H = 32
ROUND = 30  # the round buttons
STRIP_H = 34
STRIP_STEP = 30

HOVER_S = 0.35  # rest the mouse this long to open the bubble
LEAVE_S = 0.35
STILL_S = 6.0  # a mouse that is only parked there doesn't keep it open
ON_TOP_S = 1.0  # how often the bubble puts itself above the other windows again
ARM_S = 0.4  # a question that pops up under the mouse can't be answered by a click already on its way

BUTTONS = {  # key: (label, icon, ink, fill)
    "allow": ("Allow", "check", "#bbf7d0", "#14532d"),
    "always": ("Always", "", "#d5dbe7", "#232b3b"),
    "deny": ("Deny", "cross", "#fecaca", "#5b1a1f"),
}
ROUND_ICONS = {  # key: (icon, ink, what it does)
    "mute": ("mic", "#e5e7eb", "Turn the mic off"),
    "unmute": ("mic-off", RED, "Turn the mic on"),
    "stop": ("stop", "#e5e7eb", "Stop"),
    "hangup": ("hangup", RED, "End the call"),
    "dismiss": ("cross", "#e5e7eb", "Close"),
}
MENU_STYLE = """
QMenu { background: #121722; color: #e5e7eb; border: 1px solid #2a3245; border-radius: 10px; padding: 6px; }
QMenu::item { padding: 6px 26px 6px 12px; border-radius: 6px; }
QMenu::item:selected { background: #263049; }
QMenu::item:disabled { color: #828ba0; }
QMenu::separator { height: 1px; background: #2a3245; margin: 5px 8px; }
"""


def qcolor(hex_: str, alpha: float = 1.0) -> QColor:
    c = QColor(hex_)
    c.setAlphaF(max(0.0, min(1.0, alpha)))
    return c


def mix(a: str, b: str, t: float) -> str:
    ca, cb = QColor(a), QColor(b)
    r = ca.red() + (cb.red() - ca.red()) * t
    g = ca.green() + (cb.green() - ca.green()) * t
    bl = ca.blue() + (cb.blue() - ca.blue()) * t
    return QColor(int(r), int(g), int(bl)).name()


def orb_path(center: QPointF, r: float) -> QPainterPath:
    path = QPainterPath()
    path.addEllipse(center, r, r)
    return path


def _soft(path: QPainterPath, size: tuple[int, int], reach: float) -> QImage:
    """A blurred copy of the path, as a black mask at twice the size: thin layers that fade outwards."""
    img = QImage(size[0] * 2, size[1] * 2, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(0)
    img.setDevicePixelRatio(2.0)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.fillPath(path, QColor(0, 0, 0))
    steps, covered = 24, 0.0
    layers = []
    for i in range(steps):  # from the outside in, each layer adds what is missing there
        want = ((i + 1) / steps) ** 2 * 0.9
        layers.append((2 * reach * (1 - i / steps), (want - covered) / (1 - covered)))
        covered = want
    p.setBrush(Qt.BrushStyle.NoBrush)
    for wide, alpha in layers:
        c = QColor(0, 0, 0)
        c.setAlphaF(alpha)
        pen = QPen(c, wide)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.drawPath(path)
    p.end()
    return img


def _tinted(mask: QImage, color: str, alpha: float) -> QImage:
    out = mask.copy()
    out.setDevicePixelRatio(1.0)
    p = QPainter(out)
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    p.fillRect(out.rect(), qcolor(color, alpha))
    p.end()
    return out


_GLOW_R = 40.0  # the size the bubble's glow is made at; it is scaled from there
_GLOW_REACH = 23.0
_SHADE = 16  # how far the pill's shadow reaches
_CORNER = 32


class _Glows:
    """The soft parts of the picture, made once: blurring them for every frame would be too slow."""

    def __init__(self) -> None:
        self.orb_side = side = round(2 * (_GLOW_R + _GLOW_REACH) + 4)
        self.orb = _soft(orb_path(QPointF(side / 2, side / 2), _GLOW_R), (side, side), _GLOW_REACH)
        side = 2 * (_SHADE + _CORNER) + 2
        path = QPainterPath()
        path.addRoundedRect(QRectF(_SHADE, _SHADE, side - 2 * _SHADE, side - 2 * _SHADE), 30, 30)
        self.pill = _tinted(_soft(path, (side, side), _SHADE), "#000000", 1.0)
        self.side = side
        self._colored: dict[str, QImage] = {}

    def draw_orb(self, p: QPainter, c: QPointF, r: float, color: str, alpha: float, spread: float = 1.0) -> None:
        if color not in self._colored:
            if len(self._colored) > 60:  # the color slides from one agent's to the next
                self._colored.clear()
            self._colored[color] = _tinted(self.orb, color, 1.0)
        side = self.orb_side * r / _GLOW_R * spread
        p.setOpacity(max(0.0, min(1.0, alpha)))
        p.drawImage(QRectF(c.x() - side / 2, c.y() - side / 2, side, side), self._colored[color])
        p.setOpacity(1.0)

    def draw_pill(self, p: QPainter, at: QRectF, alpha: float) -> None:
        """The corners stay as they are, and what is between them is stretched."""
        cut = _SHADE + min(_CORNER, at.height() / 2)
        x = [at.left() - _SHADE, at.left() - _SHADE + cut, at.right() + _SHADE - cut, at.right() + _SHADE]
        y = [at.top() - _SHADE, at.top() - _SHADE + cut, at.bottom() + _SHADE - cut, at.bottom() + _SHADE]
        from_ = [0.0, 2 * cut, 2 * (self.side - cut), 2.0 * self.side]
        p.setOpacity(alpha)
        for i in range(3):
            for j in range(3):
                if x[i + 1] - x[i] > 0.1 and y[j + 1] - y[j] > 0.1:
                    p.drawImage(QRectF(QPointF(x[i], y[j]), QPointF(x[i + 1], y[j + 1])), self.pill,
                                QRectF(QPointF(from_[i], from_[j]), QPointF(from_[i + 1], from_[j + 1])))
        p.setOpacity(1.0)


def wrap(text: str, fm: QFontMetrics, width: float) -> list[str]:
    """Break text into lines that fit. Words that are longer than a line, such as paths, are cut."""
    lines: list[str] = []
    line = ""
    for word in text.split():
        joined = f"{line} {word}" if line else word
        if fm.horizontalAdvance(joined) <= width:
            line = joined
            continue
        if line:
            lines.append(line)
        while fm.horizontalAdvance(word) > width and len(word) > 1:
            cut = next((n for n in range(len(word) - 1, 1, -1) if fm.horizontalAdvance(word[:n]) <= width), 1)
            lines.append(word[:cut])
            word = word[cut:]
        line = word
    return [*lines, line] if line or not lines else lines


def approach(cur: float, target: float, rate: float, dt: float) -> float:
    """Frame-rate independent ease toward target."""
    return target + (cur - target) * math.exp(-rate * dt)


def pass_clicks(widget: QWidget, through: bool) -> None:
    """Let the mouse reach what is below this window, or not."""
    if sys.platform != "win32":
        if widget.windowHandle() is not None:
            widget.windowHandle().setFlag(Qt.WindowType.WindowTransparentForInput, through)
        return
    # Qt's own way rebuilds the window's style here, which can make it flash. This is the one bit of it.
    import ctypes

    user32 = ctypes.windll.user32
    get, put = user32.GetWindowLongPtrW, user32.SetWindowLongPtrW
    get.argtypes, get.restype = [ctypes.c_void_p, ctypes.c_int], ctypes.c_ssize_t
    put.argtypes, put.restype = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t], ctypes.c_ssize_t
    exstyle, transparent = -20, 0x20
    hwnd = int(widget.winId())
    style = get(hwnd, exstyle)
    put(hwnd, exstyle, style | transparent if through else style & ~transparent)


def stay_on_top(widget: QWidget) -> None:
    """Windows: put this window above the others again, without giving it the focus.

    "Always on top" is not a promise there. A later window that is also on top covers it, and a
    full-screen app or a restart of the taskbar can take it away for good: the bubble was then still
    running, but behind everything.
    """
    if sys.platform != "win32":
        return
    import ctypes

    put = ctypes.windll.user32.SetWindowPos
    put.argtypes = [ctypes.c_void_p, ctypes.c_void_p, *[ctypes.c_int] * 4, ctypes.c_uint]
    topmost = ctypes.c_void_p(-1)
    # Not its size, place or owner, don't activate it, don't ask it first.
    put(int(widget.winId()), topmost, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010 | 0x0200 | 0x0400)


def clicked_since_last_asked() -> bool:
    """Windows: was a mouse button pressed anywhere, also in other apps?"""
    if sys.platform != "win32":
        return False  # there, an open menu gets every click itself
    import ctypes

    down = [ctypes.windll.user32.GetAsyncKeyState(key) & 0x8001 for key in (0x01, 0x02)]
    return any(down)


class _Bridge(QObject):
    event = Signal(dict)
    connected = Signal(dict)
    disconnected = Signal()


class DaemonLink:
    """Keeps a connection to the daemon, reconnecting when it goes away."""

    def __init__(self, bridge: _Bridge) -> None:
        self.bridge = bridge
        self.client: ControlClient | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        threading.Thread(target=self._run, daemon=True, name="bubble-link").start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                client = ControlClient(timeout=1.5)
            except Exception:
                self._stop.wait(2.0)
                continue
            with self._lock:
                self.client = client
            self.bridge.connected.emit(client.hello)
            try:
                for ev in client.events():
                    self.bridge.event.emit(ev)
            except (OSError, ValueError):  # ValueError: closed while reading
                pass
            with self._lock:
                self.client = None
            self.bridge.disconnected.emit()
            self._stop.wait(1.0)

    def send(self, cmds: list[dict[str, Any]]) -> None:
        with self._lock:
            client = self.client
        if client is None:
            return
        try:
            for c in cmds:
                client.send(c)
        except OSError:
            pass

    def close(self) -> None:
        self._stop.set()
        with self._lock:
            if self.client:
                self.client.close()


def _position_file():  # noqa: ANN202
    return paths.data_dir() / "bubble.json"


class _Page:
    """A pill's text, measured and broken into lines."""

    def __init__(self, pill: Pill, title_fm: QFontMetrics, fm: QFontMetrics) -> None:
        self.pill = pill
        self.card = pill.kind == "approval"
        # The strip on the right: the voice, a clock, or the round buttons.
        if self.card:
            self.side = 0.0
        elif pill.buttons:
            self.side = len(pill.buttons) * (ROUND + 6) + 6.0
        else:
            self.side = {"speaking": 54.0, "activity": 40.0}.get(pill.kind, 0.0)
        full = fm.horizontalAdvance(" ".join(pill.text.split()))
        most = CARD_TEXT if self.card else TEXT_MAX
        if full > most and not self.card and full < most * 1.8:
            most = max(220.0, full * 0.58)  # two lines of about the same length look better
        self.lines = wrap(pill.text, fm, most)
        used = max([title_fm.horizontalAdvance(pill.title), *(fm.horizontalAdvance(line) for line in self.lines)])
        self.text_w = float(CARD_TEXT if self.card else max(used + 2, 120))
        self.rows = min(len(self.lines), CARD_LINES if self.card else 2)
        self.w = HEAD + self.text_w + self.side + 22
        self.h = PILL_H + (self.rows - 1) * LINE + (BUTTON_H + 14 if self.card else 0)
        if pill.kind != "speaking" and len(self.lines) > self.rows:
            last = " ".join(self.lines[self.rows - 1:])
            self.lines = [*self.lines[:self.rows - 1], fm.elidedText(last, Qt.TextElideMode.ElideRight, int(self.text_w))]


class Bubble(QWidget):
    def __init__(self, cfg: dict[str, Any], start: Callable[[], Any] | None = None) -> None:
        super().__init__(None)
        self.cfg = cfg.get("bubble", {})
        self.S = int(self.cfg.get("size", 60))
        self.model = BubbleModel()
        self._start = start
        self._starting = False
        flags = (Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool
                 | Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.NoDropShadowWindowHint)
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowTitle("HeyAgent")
        self.setMouseTracking(True)

        self._t0 = time.monotonic()
        self._last = self._t0
        self._expand = 0.0  # 0 = round, 1 = opened
        self._w, self._h = float(self.S), float(PILL_H)  # the opened bubble's size right now
        self._held = (0.0, 0.0)  # the size the window keeps while it changes
        self._fresh = 1.0  # fades in new text
        self._scroll = 0.0  # which line of a long caption is on top
        self._level = self._voice = 0.0
        self._strip = 0.0
        self._over = 0.0  # the mouse is on the bubble
        self._color = QColor("#7c8aa5")
        self._tint = QColor("#7c8aa5")
        self._page: _Page | None = None  # also while it closes
        self._icons: dict[tuple[str, str], QSvgRenderer] = {}
        self._glows = _Glows()
        self._buttons: dict[str, QRectF] = {}
        self._agents_at: dict[str, QRectF] = {}
        self._strip_at = QRectF()
        self._row = QPointF()  # the bubble's place in the window when closed
        self._pill_at = QRectF()
        self._up = False  # opens upwards, near the bottom of the screen

        self._mouse: QPointF | None = None
        self._moved_at = self._on_since = self._off_since = 0.0
        self._hover = False
        self._menu_open = False
        self._press: QPoint | None = None
        self._press_anchor = QPoint()
        self._dragging = False
        self._wheel = 0
        self._wheeled_at = self._turned_at = 0.0
        # Wayland doesn't tell a window where the mouse is outside of it. Elsewhere asking is safer than
        # waiting for events: a window that never takes the focus doesn't get them on every system.
        self._ask_mouse = not QGuiApplication.platformName().startswith("wayland")
        # Under Wayland's X11 layer the mouse is only known while it is over one of our windows, so a
        # window that lets it through would never hear of it again.
        self._can_pass_clicks = self._ask_mouse and not os.environ.get("WAYLAND_DISPLAY")
        self._through = False
        self._raised_at = 0.0
        self._menu: QMenu | None = None
        self._model_menu: QMenu | None = None  # inside it, filled when the list of models arrives
        self._plugin_menu: QMenu | None = None  # the same for plugins
        self._anchor = self._load_anchor()

        self.title_font = QFont()
        self.title_font.setPixelSize(11)
        self.title_font.setBold(True)
        self.title_font.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 106)
        self.text_font = QFont()
        self.text_font.setPixelSize(14)
        self.small_font = QFont()
        self.small_font.setPixelSize(12)
        self.chip_font = QFont()
        self.chip_font.setPixelSize(13)
        self.chip_font.setBold(True)

        self.bridge = _Bridge()
        self.bridge.event.connect(self._on_event)
        self.bridge.connected.connect(self._on_connected)
        self.bridge.disconnected.connect(self._on_disconnected)
        self.link = DaemonLink(self.bridge)

        self.keys = hk.GlobalHotkeys({
            self.cfg.get("next_agent_key", "ctrl+alt+h"): lambda: self.bridge.event.emit({"type": "_cycle", "step": 1}),
            self.cfg.get("prev_agent_key", "ctrl+alt+shift+h"): lambda: self.bridge.event.emit({"type": "_cycle", "step": -1}),
        }, log=lambda m: print(m, file=sys.stderr))
        self.keys.start()

        app = QGuiApplication.instance()
        app.screenRemoved.connect(self._keep_on_screen)
        app.primaryScreenChanged.connect(self._keep_on_screen)
        app.screenAdded.connect(self._watch_screen)
        for screen in app.screens():
            self._watch_screen(screen)
        self._keep_on_screen()
        self._place()
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._tick)
        self.timer.start(int(1000 / FPS))

    # ------------------------------------------------------------------ daemon events
    def _on_connected(self, hello: dict) -> None:
        self._starting = False
        self.model.connect(hello)

    def _on_disconnected(self) -> None:
        self.model.disconnect()

    def _on_event(self, ev: dict) -> None:
        if ev.get("type") == "_cycle":
            self.link.send(self.model.cycle(int(ev.get("step", 1))))
            return
        if ev.get("type") == "_not_started":
            self._starting = False
            ev = {"type": "error", "message": ev.get("message")}
        self.model.apply(ev)
        if ev.get("type") == "models" and ev.get("agent") == self.model.focus and self._model_menu is not None:
            self._fill_models(self._model_menu)
        if ev.get("type") == "plugins" and self._plugin_menu is not None:
            self._fill_plugins(self._plugin_menu)

    def _start_daemon(self) -> None:
        if self._starting or self._start is None:
            return
        self._starting = True

        def work() -> None:
            try:
                self._start()
            except Exception as e:  # shown in the bubble: there may be no terminal to print it in
                self.bridge.event.emit({"type": "_not_started", "message": str(e)})

        threading.Thread(target=work, daemon=True, name="bubble-start").start()

    # ------------------------------------------------------------------ geometry
    def _load_anchor(self) -> QPoint:
        try:
            data = json.loads(_position_file().read_text(encoding="utf-8"))
            p = QPoint(int(data["x"]), int(data["y"]))
            # The middle of the bubble: its top may be a little above the screen when it was dragged
            # all the way up, and that used to count as a place that is gone.
            middle = p + QPoint(0, 6 + self.S // 2)
            if any(s.availableGeometry().contains(middle) for s in QGuiApplication.screens()):
                return p
        except (OSError, ValueError, KeyError, TypeError):
            pass
        geo = QGuiApplication.primaryScreen().availableGeometry()
        if self.cfg.get("position") == "top-right":
            return QPoint(geo.right() - 160, geo.top() + 10)
        return QPoint(geo.center().x(), geo.top() + 10)

    def _save_anchor(self) -> None:
        try:
            _position_file().write_text(json.dumps({"x": self._anchor.x(), "y": self._anchor.y()}), encoding="utf-8")
        except OSError:
            pass

    def _screen(self) -> QRect:
        middle = self._anchor + QPoint(0, self.S // 2)
        screen = QGuiApplication.screenAt(middle) or QGuiApplication.screenAt(self._anchor) or QGuiApplication.primaryScreen()
        return screen.availableGeometry()

    def _watch_screen(self, screen: QScreen) -> None:
        """A new resolution, scaling or taskbar can leave the bubble outside of what you see."""
        screen.availableGeometryChanged.connect(self._keep_on_screen)

    def _keep_on_screen(self, *_args) -> None:  # noqa: ANN002
        """Never leave the bubble where nobody can reach it."""
        geo, half = self._screen(), self.S // 2 + 4
        self._anchor = QPoint(max(geo.left() + half, min(geo.right() - half, self._anchor.x())),
                              max(geo.top() - 6, min(geo.bottom() - self.S - 6, self._anchor.y())))

    def _strip_width(self) -> float:
        fm = QFontMetrics(self.text_font)
        longest = max((fm.horizontalAdvance(self.model.label(a["name"])) for a in self.model.agents), default=0)
        return len(self.model.agents) * STRIP_STEP + 34.0 + longest

    def _place(self) -> None:
        """Size the window for what it shows, and work out where things go in it.

        The window takes its final size at once and the bubble grows inside of it: moving and
        resizing it for every frame makes it shiver.
        """
        geo, row = self._screen(), float(self.S)
        opened = self._page is not None
        w, h = (max(self._w, self._page.w), max(self._h, self._page.h)) if opened else (row, row)
        self._held = (max(self._held[0], w), max(self._held[1], h)) if opened else (row, row)
        inner_w, inner_h = max(self._held[0], row), max(self._held[1], row)
        below = STRIP_H + 8 if self._strip > 0.01 or self._strip_wanted() else 0
        if below:
            inner_w = max(inner_w, self._strip_width())
        middle = self._anchor.y() + 6 + row / 2  # of the round part
        if not self._dragging:
            self._up = opened and middle - PILL_H / 2 + inner_h + STRIP_H + 8 > geo.bottom()
        above, under = max(row, PILL_H) / 2, max(row, PILL_H) / 2 + inner_h - row + below
        if self._up:
            above, under = under, above
        room = max(0.0, geo.width() - 2 * EDGE - inner_w) / 2
        center = max(geo.center().x() - room, min(geo.center().x() + room, self._anchor.x()))
        x, y = round(center - inner_w / 2) - GLOW, round(middle - above) - GLOW
        rect = QRect(x, y, round(inner_w) + 2 * GLOW, round(above + under) + 2 * GLOW)
        if rect != self.geometry():
            self.setGeometry(rect)
        self._row = QPointF(self._anchor.x() - x, middle - y)
        e = self._expand
        pill_x = self._row.x() * (1 - e) + (center - x) * e
        top = self._row.y() - PILL_H / 2
        if self._up:
            top += PILL_H - self._h
        self._pill_at = QRectF(pill_x - self._w / 2, top, self._w, self._h)

    def _strip_wanted(self) -> bool:
        m = self.model
        return m.connected and (m.strip_visible() or (self._hover and len(m.agents) > 1 and not m.approval))

    # ------------------------------------------------------------------ the mouse
    def _hit(self, pos: QPointF | None) -> str:
        """What is at this place: "pill", "orb", "strip" or nothing. The glow doesn't count."""
        if pos is None:
            return ""
        if self._strip > 0.3 and self._strip_at.adjusted(0, -8, 0, 8).contains(pos):
            return "strip"
        if self._expand > 0.4:
            return "pill" if self._pill_at.contains(pos) else ""
        away = pos - self._row
        return "orb" if math.hypot(away.x(), away.y()) <= self.S / 2 * 1.08 else ""

    def _watch_mouse(self, now: float) -> None:
        if self._ask_mouse:
            pos = QPointF(self.mapFromGlobal(QCursor.pos()))
            if self._mouse is None or (pos - self._mouse).manhattanLength() > 1:
                self._moved_at = now
            self._mouse = pos
        hit = bool(self._hit(self._mouse))
        self._let_clicks_through(not hit and self._press is None and not self._menu_open)
        on = hit and not self._dragging and not self._menu_open
        if on:
            self._off_since = 0.0
            self._on_since = self._on_since or now
        else:
            self._on_since = 0.0
            self._off_since = self._off_since or now
        if self._hover:
            self._hover = now - self._moved_at < STILL_S if on else now - self._off_since < LEAVE_S
        else:
            self._hover = on and now - self._on_since > HOVER_S and now - self._moved_at < 1.0
        if self._dragging or self._menu_open:
            self._hover = False
        pointer = on and (self._under(self._buttons) or self._under(self._agents_at) or self._can_click())
        shape = Qt.CursorShape.PointingHandCursor if pointer else Qt.CursorShape.ArrowCursor
        if self.cursor().shape() != shape:
            self.setCursor(shape)

    def _let_clicks_through(self, through: bool) -> None:
        """Only the bubble itself takes clicks. The window around it is bigger, for the glow and for
        opening up, and would otherwise swallow clicks meant for the app below."""
        if through == self._through or not self._can_pass_clicks or self.windowHandle() is None:
            return
        self._through = through
        pass_clicks(self, through)

    def resizeEvent(self, ev) -> None:  # noqa: ANN001
        super().resizeEvent(ev)
        if QGuiApplication.platformName() == "xcb" and self._can_pass_clicks and not self._through:
            # On X11 Qt lets clicks in for the size the window has at that moment. Say it again for the
            # new size, or the far end of the opened bubble can't be clicked.
            pass_clicks(self, True)
            pass_clicks(self, False)

    def _under(self, places: dict[str, QRectF]) -> str:
        """The button under the mouse."""
        return next((k for k, at in places.items() if self._mouse is not None and at.contains(self._mouse)), "")

    def _can_click(self) -> bool:
        return bool(self.model.click()) or (self.model.effective_state == "offline" and self._start is not None)

    # ------------------------------------------------------------------ animation
    def _tick(self) -> None:
        now = time.monotonic()
        dt = min(0.1, now - self._last)
        self._last = now
        m = self.model
        self._watch_mouse(now)
        if self._menu is not None and clicked_since_last_asked() and not self._on_menu():
            self._menu.close()  # Windows doesn't tell an app without the focus about clicks elsewhere

        if now - self._raised_at > ON_TOP_S and not self._menu_open and self.isVisible():
            self._raised_at = now
            stay_on_top(self)  # not over its own menu

        pill = m.pill(self._hover, now)
        if pill is not None and pill.kind == "hover" and self._starting:
            pill = Pill("hover", "STARTING HEYAGENT", "This takes a few seconds…")
        if pill is not None and (self._page is None or self._page.pill != pill):
            old = self._page.pill if self._page else None
            self._page = _Page(pill, QFontMetrics(self.title_font), QFontMetrics(self.text_font))
            if old is None or (old.kind, old.text) != (pill.kind, pill.text):
                self._fresh, self._scroll = 0.0, 0.0
        if self._hover and pill is not None and pill.kind == "error":
            m.error = (*m.error[:2], max(m.error[2], now + 1.5))  # they are still reading it

        page = self._page
        self._expand = approach(self._expand, 1.0 if pill else 0.0, 11, dt)
        closed = float(self.S)
        self._w = approach(self._w, page.w if pill and page else closed, 13, dt)
        self._h = approach(self._h, page.h if pill and page else PILL_H, 13, dt)
        if pill is None and self._expand < 0.01:
            self._expand, self._page, page = 0.0, None, None
            self._w, self._h = closed, float(PILL_H)
        settled = page is None or (abs(self._w - page.w) < 1 and abs(self._h - page.h) < 1)
        if settled and page is not None:
            self._held = (page.w, page.h)
        self._fresh = approach(self._fresh, 1.0, 12, dt)
        self._level = approach(self._level, min(1.0, m.level / 0.06), 14, dt)
        self._voice = approach(self._voice, min(1.0, m.voice / 0.1), 18, dt)
        self._strip = approach(self._strip, 1.0 if self._strip_wanted() else 0.0, 12, dt)
        self._over = approach(self._over, 1.0 if self._hit(self._mouse) == "orb" else 0.0, 14, dt)
        if page is not None and page.pill.kind == "speaking":
            line = self._line_at(page, m.spoken(now))[0]
            self._scroll = approach(self._scroll, max(0, min(len(page.lines) - page.rows, line)), 7, dt)
        k = 1 - math.exp(-10 * dt)
        self._color = self._blend(self._color, m.display_color, k)
        self._tint = self._blend(self._tint, (page.pill.tone if page else "") or m.display_color, k)
        self._place()
        self.update()
        calm = m.effective_state in ("idle", "muted", "offline") and page is None and self._strip < 0.01 and self._over < 0.01
        interval = int(1000 / (IDLE_FPS if calm else FPS))
        if self.timer.interval() != interval:
            self.timer.setInterval(interval)

    @staticmethod
    def _blend(c: QColor, to: str, k: float) -> QColor:
        t = QColor(to)
        return QColor.fromRgbF(*(a + (b - a) * k for a, b in zip(c.getRgbF()[:3], t.getRgbF()[:3])))

    @staticmethod
    def _line_at(page: _Page, spoken: float) -> tuple[int, int]:
        """(line, letter in that line) the voice has reached."""
        left = round(spoken * sum(len(line) + 1 for line in page.lines))
        for i, line in enumerate(page.lines):
            if left <= len(line):
                return i, left
            left -= len(line) + 1
        return len(page.lines) - 1, len(page.lines[-1])

    # ------------------------------------------------------------------ painting
    def _icon(self, name: str, ink: str) -> QSvgRenderer:
        key = (name, ink)
        if key not in self._icons:
            self._icons[key] = QSvgRenderer(QByteArray(svg(name, ink)))
        return self._icons[key]

    def _put_icon(self, p: QPainter, name: str, ink: str, c: QPointF, size: float, alpha: float = 1.0) -> None:
        p.setOpacity(alpha)
        self._icon(name, ink).render(p, QRectF(c.x() - size / 2, c.y() - size / 2, size, size))
        p.setOpacity(1.0)

    def _orb(self, p: QPainter, center: QPointF, r: float, color: QColor, alpha: float, icon: str) -> None:
        base = color.name()
        g = QRadialGradient(QPointF(center.x() - r * 0.32, center.y() - r * 0.44), r * 1.55)
        g.setColorAt(0.0, qcolor(mix(base, "#ffffff", 0.40), alpha))
        g.setColorAt(0.5, qcolor(base, alpha))
        g.setColorAt(1.0, qcolor(mix(base, "#0b1020", 0.38), alpha))
        rim = QLinearGradient(center.x(), center.y() - r, center.x(), center.y() + r)  # light from above
        rim.setColorAt(0.0, QColor(255, 255, 255, int(140 * alpha)))
        rim.setColorAt(0.7, QColor(255, 255, 255, int(28 * alpha)))
        p.setPen(QPen(rim, 1.2))
        p.setBrush(g)
        p.drawEllipse(center, r, r)
        self._put_icon(p, icon, "#ffffff", center, r * 0.95)

    def paintEvent(self, _event) -> None:  # noqa: ANN001
        p = QPainter(self)
        try:
            self._paint(p)
        finally:
            p.end()

    def _paint(self, p: QPainter) -> None:
        m = self.model
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        t = time.monotonic() - self._t0
        state, color, name = m.effective_state, self._color, self._color.name()
        e, r, pill = self._expand, self.S / 2, self._pill_at
        idle = state in ("idle", "muted", "offline")

        # The pill grows out of the bubble, which moves to its left end.
        breathe = 1 + (0.03 * math.sin(t * 2.0) if state == "idle" else 0) + 0.06 * self._over
        if state == "speaking":
            breathe += 0.10 * self._voice
        orb_r = r * breathe * (1 - e) + 18 * (1 + 0.08 * self._voice) * e
        head = QPointF(pill.left() + 35, pill.top() + min(pill.height() / 2, 36))
        orb = QPointF(self._row.x() * (1 - e) + head.x() * e, self._row.y() * (1 - e) + head.y() * e)

        if e < 0.98:
            # A shadow, so it also stands out on a light window, then the glow.
            self._glows.draw_orb(p, QPointF(orb.x(), orb.y() + 3), orb_r, "#000000", 0.30 * (1 - e), 0.86)
            loud = self._level if state == "hearing" else self._voice if state == "speaking" else 0.0
            self._glows.draw_orb(p, orb, orb_r, name, (0.3 if idle else 0.6 + 0.15 * loud) * (1 - e),
                                   0.94 if idle else 1.0 + 0.14 * loud)
        if e > 0.02:
            self._draw_pill(p, pill, e)

        # Listening / hearing: rings pulse out, further when you are louder.
        if state in ("listening", "hearing") and e < 0.5:
            for i in range(2):
                ph = ((t / (1.2 if state == "hearing" else 1.9)) + i * 0.5) % 1.0
                far = 1 + (0.42 + 0.3 * (self._level if state == "hearing" else 0)) * ph
                p.setPen(QPen(qcolor(name, 0.75 * (1 - ph) * (1 - 2 * e)), 2.0))
                p.setBrush(Qt.BrushStyle.NoBrush)
                ring = min(orb_r * far, r + GLOW - 3)
                p.drawEllipse(orb, ring, ring)

        self._orb(p, orb, orb_r, color, 0.8 if idle else 1.0, m.icon())

        # Working: a light runs around the edge.
        if state in ("thinking", "transcribing"):
            for turn, wide, strong in ((0.0, 5.5, 0.35), (0.0, 2.4, 1.0), (180.0, 2.0, 0.55)):
                cg = QConicalGradient(orb, (-(t * 230) + turn) % 360)
                cg.setColorAt(0.0, QColor(255, 255, 255, int(255 * strong)))
                cg.setColorAt(0.14, qcolor(mix(name, "#ffffff", 0.45), 0.8 * strong))
                cg.setColorAt(0.36, qcolor(name, 0.0))
                cg.setColorAt(0.99, qcolor(name, 0.0))
                cg.setColorAt(1.0, QColor(255, 255, 255, int(255 * strong)))
                p.setPen(QPen(cg, wide * (1 - 0.3 * e)))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(orb, orb_r + 2, orb_r + 2)

        if m.muted and m.connected:
            c, br = QPointF(orb.x() + orb_r * 0.72, orb.y() + orb_r * 0.72), max(7.0, orb_r * 0.34)
            p.setPen(QPen(QColor(12, 15, 22, 235), 2))
            p.setBrush(QColor("#ef4444"))
            p.drawEllipse(c, br, br)
            self._put_icon(p, "mic-off", "#ffffff", c, br * 1.35)

        self._buttons = {}
        if self._page is not None and e > 0.35:
            self._draw_page(p, self._page, pill, min(1.0, (e - 0.35) / 0.5), t)
        self._agents_at = {}
        if self._strip > 0.01 and m.agents:
            y = pill.bottom() if e > 0.02 else self._row.y() + r
            if self._up:
                y = (pill.top() if e > 0.02 else self._row.y() - r) - STRIP_H - 16
            self._draw_strip(p, y + 8, self._strip)
        else:
            self._strip_at = QRectF()
        self._tell()

    def _tell(self) -> None:
        """The tooltip: only what the bubble can't show itself."""
        over = self._under(self._buttons)
        tip = ROUND_ICONS[over][2] if over in ROUND_ICONS else ""
        if not tip and self._under(self._agents_at):
            tip = f"{hk.pretty(self.cfg.get('next_agent_key', 'ctrl+alt+h'))}: next agent"
        page = self._page
        if not tip and page is not None and page.card and self.model.approval:
            full = str(self.model.approval.get("detail") or self.model.approval.get("summary") or "")
            tip = full if len(full) > len(page.pill.text) else ""  # the whole command, when the card cuts it off
        if tip != self.toolTip():
            self.setToolTip(tip)

    def _draw_pill(self, p: QPainter, pill: QRectF, e: float) -> None:
        tint = self._tint.name()
        radius = min(30.0, pill.height() / 2)
        path = QPainterPath()
        path.addRoundedRect(pill, radius, radius)
        self._glows.draw_pill(p, pill.translated(0, 4), 0.42 * e)
        left = self.model.time_left() if self._page is not None and self._page.card else None
        p.setPen(QPen(qcolor(tint, (0.25 if left is not None else 0.5) * e), 1.4))
        body = QLinearGradient(pill.left(), 0, pill.right(), 0)  # a little of the agent's color behind the icon
        body.setColorAt(0.0, qcolor(mix(CARD, tint, 0.24), 0.96 * e))
        body.setColorAt(min(1.0, 190 / max(1.0, pill.width())), qcolor(CARD, 0.96 * e))
        p.setBrush(body)
        p.drawPath(path)
        if left is not None and e > 0.9:  # the border runs down with the time to answer
            pen = QPen(qcolor(tint), 2.2)
            length = path.length() / pen.widthF()
            share = max(0.0, min(1.0, left / max(1.0, self._time_given())))
            pen.setDashPattern([max(0.01, length * share), length * 2])
            pen.setCapStyle(Qt.PenCapStyle.FlatCap)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)

    def _time_given(self) -> float:
        m = self.model
        return (m.time_left() or 0.0) + time.monotonic() - m.approval_at

    def _draw_page(self, p: QPainter, page: _Page, pill: QRectF, a: float, t: float) -> None:
        m, tint = self.model, self._tint.name()
        fade = a * (0.25 + 0.75 * self._fresh)
        x = pill.left() + HEAD
        room = max(10.0, pill.right() - 18 - page.side - x)  # less than the text needs while it opens
        p.save()
        p.setClipRect(QRectF(x - 2, pill.top(), room + 4, pill.height()))
        y = pill.top() + 25
        p.setFont(self.title_font)
        p.setPen(qcolor(tint, a))
        p.drawText(QPointF(x, y), page.pill.title)
        p.setFont(self.text_font)
        fm = QFontMetrics(self.text_font)
        speaking = page.pill.kind == "speaking"
        at = self._line_at(page, m.spoken()) if speaking and m.caption else (len(page.lines), 0)
        for i, line in enumerate(page.lines):
            pos = i - self._scroll
            gone = max(0.0, -pos, pos - (page.rows - 1))  # lines fade as they scroll out of the two that show
            if gone >= 1:
                continue
            show = fade * max(0.0, 1 - 2.2 * gone)
            base = y + LINE * (1 + pos)
            done = len(line) if i < at[0] else 0 if i > at[0] else at[1]
            if 0 < done < len(line):  # up to the end of the word that is being said
                done = line.find(" ", done) if " " in line[done:] else len(line)
            p.setPen(qcolor(BRIGHT, show))
            p.drawText(QPointF(x, base), line[:done])
            if done < len(line):
                p.setPen(qcolor(DIM, show))
                p.drawText(QPointF(x + fm.horizontalAdvance(line[:done]), base), line[done:])
        p.restore()
        side = QPointF(pill.right() - 14 - page.side, pill.top() + pill.height() / 2)
        if page.card:
            self._draw_answers(p, page, QPointF(x, y + LINE * page.rows + 16), a)
        elif page.pill.buttons:
            self._draw_round(p, page.pill.buttons, side, a)
        elif speaking:
            self._draw_bars(p, QPointF(side.x() + 8, side.y()), t, a)
        elif page.pill.kind == "activity" and m.working_since:
            s = int(time.monotonic() - m.working_since)
            p.setFont(self.small_font)
            p.setPen(qcolor(DIM, a))
            p.drawText(QRectF(side.x(), pill.top(), page.side, pill.height()),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                       f"{s}s" if s < 60 else f"{s // 60}:{s % 60:02}")

    def _draw_bars(self, p: QPainter, at: QPointF, t: float, a: float) -> None:
        """The agent's voice."""
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(qcolor(self._tint.name(), a))
        for i in range(7):
            swing = 0.5 + 0.5 * math.sin(t * (9 + i % 3 * 1.7) + i * 1.9)
            tall = 4 + (0.25 + 0.75 * swing) * 24 * self._voice * (1 - abs(i - 3) * 0.16)
            p.drawRoundedRect(QRectF(at.x() + i * 6, at.y() - tall / 2, 3.6, tall), 1.8, 1.8)

    def _draw_round(self, p: QPainter, keys: tuple[str, ...], at: QPointF, a: float) -> None:
        over = self._under(self._buttons_for(keys, at))
        self._buttons = self._buttons_for(keys, at)
        for key, rect in self._buttons.items():
            icon, ink, _what = ROUND_ICONS[key]
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(qcolor("#38435c" if key == over else "#222a3a", a))
            p.drawEllipse(rect)
            self._put_icon(p, icon, ink, rect.center(), 15 if key == "stop" else 17, a)

    @staticmethod
    def _buttons_for(keys: tuple[str, ...], at: QPointF) -> dict[str, QRectF]:
        return {k: QRectF(at.x() + 6 + i * (ROUND + 6), at.y() - ROUND / 2, ROUND, ROUND) for i, k in enumerate(keys)}

    def _draw_answers(self, p: QPainter, page: _Page, at: QPointF, a: float) -> None:
        m = self.model
        if m.approval is None:
            return
        armed = time.monotonic() - m.approval_at > ARM_S
        p.setFont(self.chip_font)
        fm = QFontMetrics(self.chip_font)
        x = at.x()
        places: dict[str, QRectF] = {}
        for key in page.pill.buttons:
            label, icon, ink, fill = BUTTONS[key]
            w = fm.horizontalAdvance(label) + (44 if icon else 28)
            rect = places[key] = QRectF(x, at.y(), w, BUTTON_H)
            over = self._mouse is not None and rect.contains(self._mouse)
            p.setPen(QPen(qcolor(ink, 0.5 * a if over else 0.16 * a), 1))
            p.setBrush(qcolor(mix(fill, ink, 0.18) if over else fill, a))
            p.drawRoundedRect(rect, 10, 10)
            p.setPen(qcolor(ink, a))
            p.drawText(rect.adjusted(20 if icon else 0, 0, 0, 0), Qt.AlignmentFlag.AlignCenter, label)
            if icon:
                self._put_icon(p, icon, ink, QPointF(rect.left() + 19, rect.center().y()), 14, a)
            x += w + 8
        self._buttons = places if armed else {}
        p.setFont(self.small_font)
        p.setPen(qcolor(DIM, a))
        hint = f"Heard “{m.approval_heard}”. Yes or no?" if m.approval_heard else "or say yes or no"
        end = page.text_w - (x - at.x()) + at.x()
        rect = QRectF(x + 4, at.y(), max(0.0, end + x - at.x() - x - 4), BUTTON_H)
        p.drawText(rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   QFontMetrics(self.small_font).elidedText(hint, Qt.TextElideMode.ElideRight, int(rect.width())))

    def _draw_strip(self, p: QPainter, y: float, a: float) -> None:
        """All agents in a row, to see where a switch went and to click one."""
        m = self.model
        over = self._under({n: at for n, at in self._places_in_strip(y).items()})
        label = m.label(over or None)
        fm = QFontMetrics(self.text_font)
        w = len(m.agents) * STRIP_STEP + 26 + fm.horizontalAdvance(label)
        left = self._strip_left()
        self._strip_at = rect = QRectF(left, y, w, STRIP_H)
        p.setPen(QPen(qcolor("#2a3245", a), 1))
        p.setBrush(qcolor(CARD, 0.95 * a))
        p.drawRoundedRect(rect, STRIP_H / 2, STRIP_H / 2)
        self._agents_at = self._places_in_strip(y) if a > 0.5 else {}
        for name, at in self._places_in_strip(y).items():
            col = m.color(name)
            cur = name == m.focus
            c = at.center()
            if cur:
                p.setPen(QPen(qcolor(col, a), 2))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(c, 13.5, 13.5)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(qcolor(col if cur else mix("#1f2533", col, 0.35) if name == over else "#1f2533", a))
            p.drawEllipse(c, 10.5, 10.5)
            self._put_icon(p, m.icon(name), "#ffffff" if cur else col, c, 14, a)
        p.setFont(self.text_font)
        p.setPen(qcolor(m.color(over or None), a))
        p.drawText(QPointF(left + len(m.agents) * STRIP_STEP + 12, y + STRIP_H / 2 + 5), label)

    def _strip_left(self) -> float:
        """The strip is centered on the bubble for the agent in use, and doesn't move under the mouse."""
        w = len(self.model.agents) * STRIP_STEP + 26 + QFontMetrics(self.text_font).horizontalAdvance(self.model.label())
        middle = self._pill_at.center().x()
        return max(float(GLOW), min(self.width() - GLOW - w, middle - w / 2))

    def _places_in_strip(self, y: float) -> dict[str, QRectF]:
        left = self._strip_left() + 3
        return {a["name"]: QRectF(left + i * STRIP_STEP, y, STRIP_STEP, STRIP_H) for i, a in enumerate(self.model.agents)}

    # ------------------------------------------------------------------ input
    def mousePressEvent(self, ev) -> None:  # noqa: ANN001
        if ev.button() == Qt.MouseButton.LeftButton and self._hit(ev.position()):
            self._press = ev.globalPosition().toPoint()
            self._press_anchor = QPoint(self._anchor)
            self._dragging = False

    def mouseMoveEvent(self, ev) -> None:  # noqa: ANN001
        self._mouse, self._moved_at = ev.position(), time.monotonic()
        if self._press is None:
            return
        if not ev.buttons() & Qt.MouseButton.LeftButton:  # let go where we couldn't see it
            self._drop()
            return
        delta = ev.globalPosition().toPoint() - self._press
        if not self._dragging and delta.manhattanLength() > 5:
            self._dragging = True
        if self._dragging:
            self._anchor = self._press_anchor + delta
            self._place()

    def leaveEvent(self, ev) -> None:  # noqa: ANN001
        self._mouse = None
        super().leaveEvent(ev)

    def mouseReleaseEvent(self, ev) -> None:  # noqa: ANN001
        if ev.button() != Qt.MouseButton.LeftButton or self._press is None:
            return
        if self._drop():
            return
        self._mouse = ev.position()
        self._click()

    def _drop(self) -> bool:
        """The mouse button is up again. True if that ends a drag."""
        dragged, self._press, self._dragging = self._dragging, None, False
        if dragged:
            self._keep_on_screen()
            self._save_anchor()
        return dragged

    def _click(self) -> None:
        m, where = self.model, self._hit(self._mouse)
        button = self._under(self._buttons)
        if where == "strip":
            self.link.send(m.pick(self._under(self._agents_at)))
        elif button:
            self.link.send(m.press(button))
        elif where and m.effective_state == "offline":
            self._start_daemon()
        elif where and self._page is not None and self._page.pill.kind == "error":
            m.dismiss()
        elif where:
            self.link.send(m.click())

    def wheelEvent(self, ev) -> None:  # noqa: ANN001
        now = time.monotonic()
        if now - self._wheeled_at > 0.6:
            self._wheel = 0
        self._wheeled_at = now
        self._wheel += ev.angleDelta().y()
        # One agent per notch. Touchpads send many small steps, which used to race through all of them.
        if abs(self._wheel) >= 120 and now - self._turned_at > 0.18:
            self.link.send(self.model.cycle(-1 if self._wheel > 0 else 1))
            self._wheel, self._turned_at = 0, now

    def contextMenuEvent(self, ev) -> None:  # noqa: ANN001
        if not self._hit(QPointF(ev.pos())):
            return
        m = self.model
        menu = QMenu(self)
        menu.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        menu.setWindowFlag(Qt.WindowType.NoDropShadowWindowHint)
        menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        menu.setStyleSheet(MENU_STYLE)
        for a in m.agents if m.connected else ():
            act = QAction(a.get("label") or a["name"], menu, checkable=True)
            act.setChecked(a["name"] == m.focus)
            act.triggered.connect(lambda _=False, n=a["name"]: self.link.send(m.pick(n)))
            menu.addAction(act)
        if m.agents and m.connected:
            menu.addSeparator()
            self._model_menu = self._submenu(menu, "Model")
            self._fill_models(self._model_menu)
            self.link.send([{"cmd": "models", "agent": m.focus}])
            self._fill_permissions(self._submenu(menu, "Permission"))
            menu.addAction("New session", lambda: self.link.send(m.new_session()))
            menu.addSeparator()
        if m.connected:
            self._plugin_menu = self._submenu(menu, "Add plugin")
            self._fill_plugins(self._plugin_menu)
            self.link.send([{"cmd": "plugins"}])
            menu.addSeparator()
            names = {"mute": "Mute", "unmute": "Unmute", "stop": "Stop", "hangup": "End call"}
            keys = [k for k in m.controls() if k != "hangup"] + (["hangup"] if m.active else [])
            for key in keys:
                menu.addAction(names[key], lambda k=key: self.link.send(m.press(k)))
            menu.addSeparator()
        elif self._start is not None:
            menu.addAction("Start HeyAgent", self._start_daemon)
            menu.addSeparator()
        menu.addAction("Close bubble", QApplication.quit)
        self._menu_open, self._menu = True, menu
        clicked_since_last_asked()  # forget the click that opens it
        try:
            menu.exec(ev.globalPos())
        finally:
            self._menu_open, self._menu, self._model_menu, self._plugin_menu = False, None, None, None
            self._press, self._dragging = None, False
            menu.deleteLater()

    def _on_menu(self) -> bool:
        """Is the mouse on the open menu, or on one that opened from it?"""
        open_menus = [self._menu, *(m for m in self._menu.findChildren(QMenu) if m.isVisible())]
        return any(m.geometry().contains(QCursor.pos()) for m in open_menus)

    @staticmethod
    def _submenu(menu: QMenu, title: str) -> QMenu:
        sub = QMenu(title, menu)
        sub.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        sub.setWindowFlag(Qt.WindowType.NoDropShadowWindowHint)
        sub.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        sub.setStyleSheet(MENU_STYLE + "QMenu { menu-scrollable: 1; }")  # one provider can have hundreds
        menu.addMenu(sub)
        return sub

    def _fill_models(self, menu: QMenu) -> None:
        """The models of the agent in use. A long list gets a menu for each provider."""
        m = self.model
        agent, current, groups = m.focus, m.info().get("model") or "", m.model_menu()
        menu.clear()
        nested = sum(len(rows) for _, rows in groups) > 16
        for heading, rows in groups:
            into = self._submenu(menu, heading) if nested and heading else menu
            if heading and not nested:
                menu.addSeparator()
                title = menu.addAction(heading)
                title.setEnabled(False)
            for model, label in rows:
                act = into.addAction(label)
                act.setCheckable(True)
                act.setChecked(model == current)
                act.triggered.connect(lambda _=False, i=model: self.link.send(
                    [{"cmd": "set_model", "agent": agent, "model": i}]))
        if agent not in m.models or m.models[agent].get("loading"):
            menu.addAction("Looking for more…").setEnabled(False)

    def _fill_plugins(self, menu: QMenu) -> None:
        menu.clear()
        for text, cmds in self.model.plugin_menu():
            act = menu.addAction(text)
            act.setEnabled(bool(cmds))
            act.triggered.connect(lambda _=False, c=cmds: self.link.send(c))
        if menu.isEmpty():
            menu.addAction("Looking…").setEnabled(False)

    def _fill_permissions(self, menu: QMenu) -> None:
        """What the agent in use may do. What it can't promise is there too, but can't be picked."""
        m = self.model
        menu.setToolTipsVisible(True)
        for mode in m.info().get("permissions") or []:
            act = menu.addAction(mode["label"] if mode["available"] else f"{mode['label']} (not possible)")
            act.setToolTip(mode["about"])
            act.setCheckable(True)
            act.setChecked(mode["id"] == m.info().get("permission"))
            act.setEnabled(mode["available"])
            act.triggered.connect(lambda _=False, i=mode["id"]: self.link.send(m.permit(i)))

    def closeEvent(self, ev) -> None:  # noqa: ANN001
        self.timer.stop()
        self.keys.stop()
        self.link.close()
        super().closeEvent(ev)
        # Qt doesn't count a window without a taskbar button as the app's last one. Without this, the
        # bubble lived on unseen after its window was closed, and no new one could be opened.
        QApplication.quit()

    def app_icon(self, size: int = 128) -> QIcon:
        pm = QPixmap(size, size)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._orb(p, QPointF(size / 2, size / 2), size / 2.15, QColor("#e07a5f"), 1.0, "claude")
        p.end()
        return QIcon(pm)


def run_bubble(cfg: dict[str, Any], start: Callable[[], Any] | None = None) -> int:
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("HeyAgent")
    app.setQuitOnLastWindowClosed(False)  # closing a menu is not the end; closeEvent quits
    bubble = Bubble(cfg, start)
    app.setWindowIcon(bubble.app_icon())
    bubble.show()
    # Ctrl+C in the terminal: quit cleanly. Python's default handler would raise KeyboardInterrupt
    # inside whatever Qt callback runs next (the animation timer), which printed an error.
    signal.signal(signal.SIGINT, lambda *_: app.quit())
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, lambda *_: app.quit())
    asked = QTimer(bubble)  # somebody pressed the key again, see bubble.close()
    asked.timeout.connect(lambda: app.quit() if close_requested() else None)
    asked.start(150)
    code = app.exec()
    bubble.keys.stop()
    bubble.link.close()
    return code

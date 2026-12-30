"""The cursor on a Windows screen: a small see-through window that is always on top and that no click
ever hits. Everything goes through ctypes, so it needs nothing extra.
"""

from __future__ import annotations

import queue
import sys
import threading
import time
from typing import Any

import numpy as np

from heyagent.cursor import art
from heyagent.cursor.motion import Look, Motion

SIZE = 46  # of the arrow, on a screen at 100%
SMALL = 0.68  # how big a subagent's is, next to that
FAST_S, SLOW_S = 1 / 60, 0.05

WS_POPUP = 0x80000000
# LAYERED | TRANSPARENT (clicks go through) | TOPMOST | TOOLWINDOW (not in Alt+Tab) | NOACTIVATE
EX_STYLE = 0x80000 | 0x20 | 0x8 | 0x80 | 0x08000000
SWP_KEEP = 0x1 | 0x2 | 0x10  # NOSIZE, NOMOVE, NOACTIVATE


class Pointer:
    """One agent's cursor, on a thread of its own. What goes wrong here never reaches the agent."""

    def __init__(self, name: str, color: str, size: float = 1.0) -> None:
        self.name, self.color, self.size = name, color, size
        self.error: Exception | None = None
        self._todo: queue.SimpleQueue[tuple[Any, ...]] = queue.SimpleQueue()
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="cursor")

    def start(self) -> bool:
        """Whether there is a cursor. False on other systems, where Cua Driver draws its own."""
        if sys.platform != "win32":
            return False
        self._thread.start()
        self._ready.wait(5)
        return self._ready.is_set() and self.error is None

    def move(self, x: float, y: float) -> None:
        self._todo.put(("move", x, y))

    def press(self) -> None:
        self._todo.put(("press",))

    def stay(self) -> None:
        self._todo.put(("stay",))

    def close(self) -> None:
        self._todo.put(("close",))
        if self._thread.is_alive():
            self._thread.join(1)

    # ------------------------------------------------------------- its thread
    def _run(self) -> None:
        try:
            screen = _Screen(self.name, self.color, self.size)
        except Exception as e:
            self.error = e
            return
        finally:
            self._ready.set()
        motion = Motion()
        try:
            wait: float | None = None
            while True:
                try:
                    what, *args = self._todo.get(timeout=wait)
                except queue.Empty:
                    what, args = "", []
                now = time.monotonic()
                if what == "close":
                    return
                if what:
                    getattr(motion, what)(*args, now)
                look = motion.look(now)
                screen.show(look)
                screen.answer_windows()
                wait = 1.0 if look is None else FAST_S if motion.moving(now) else SLOW_S
        except Exception as e:
            self.error = e
        finally:
            screen.close()


class _Screen:
    def __init__(self, name: str, color: str, size: float) -> None:
        import ctypes
        from ctypes import wintypes as w

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [("biSize", w.DWORD), ("biWidth", w.LONG), ("biHeight", w.LONG), ("biPlanes", w.WORD),
                        ("biBitCount", w.WORD), ("biCompression", w.DWORD), ("biSizeImage", w.DWORD),
                        ("biXPelsPerMeter", w.LONG), ("biYPelsPerMeter", w.LONG), ("biClrUsed", w.DWORD),
                        ("biClrImportant", w.DWORD)]

        class BLENDFUNCTION(ctypes.Structure):
            _fields_ = [("op", ctypes.c_byte), ("flags", ctypes.c_byte), ("alpha", ctypes.c_ubyte),
                        ("format", ctypes.c_byte)]

        self._ct, self._w = ctypes, w
        self._header, self._blend = BITMAPINFOHEADER, BLENDFUNCTION
        # Our own copies of the libraries: argtypes set on ctypes.windll would apply to everyone.
        user32 = self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        gdi32 = self._gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

        def declare(fn: Any, result: Any, *args: Any) -> None:
            fn.restype, fn.argtypes = result, args

        i, point = ctypes.c_int, ctypes.POINTER(w.POINT)
        declare(user32.CreateWindowExW, w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, i, i, i, i, w.HWND, w.HMENU,
                w.HINSTANCE, w.LPVOID)
        declare(user32.DestroyWindow, w.BOOL, w.HWND)
        declare(user32.ShowWindow, w.BOOL, w.HWND, i)
        declare(user32.SetWindowPos, w.BOOL, w.HWND, w.HWND, i, i, i, i, w.UINT)
        declare(user32.UpdateLayeredWindow, w.BOOL, w.HWND, w.HDC, point, ctypes.POINTER(w.SIZE), w.HDC, point,
                w.DWORD, ctypes.POINTER(BLENDFUNCTION), w.DWORD)
        declare(user32.PeekMessageW, w.BOOL, ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT, w.UINT)
        declare(user32.DispatchMessageW, ctypes.c_ssize_t, ctypes.POINTER(w.MSG))
        declare(user32.MonitorFromPoint, w.HMONITOR, w.POINT, w.DWORD)
        declare(gdi32.CreateCompatibleDC, w.HDC, w.HDC)
        declare(gdi32.DeleteDC, w.BOOL, w.HDC)
        declare(gdi32.CreateDIBSection, w.HBITMAP, w.HDC, ctypes.POINTER(BITMAPINFOHEADER), w.UINT,
                ctypes.POINTER(ctypes.c_void_p), w.HANDLE, w.DWORD)
        declare(gdi32.SelectObject, w.HANDLE, w.HDC, w.HANDLE)
        declare(gdi32.DeleteObject, w.BOOL, w.HANDLE)
        declare(gdi32.CreateFontW, w.HANDLE, i, i, i, i, i, *[w.DWORD] * 8, w.LPCWSTR)
        declare(gdi32.SetTextColor, w.DWORD, w.HDC, w.DWORD)
        declare(gdi32.SetBkMode, i, w.HDC, i)
        declare(gdi32.GetTextExtentPoint32W, w.BOOL, w.HDC, w.LPCWSTR, i, ctypes.POINTER(w.SIZE))
        declare(gdi32.TextOutW, w.BOOL, w.HDC, i, i, w.LPCWSTR, i)
        declare(gdi32.GdiFlush, w.BOOL)
        if hasattr(user32, "SetThreadDpiAwarenessContext"):  # real pixels, as Cua Driver counts them
            declare(user32.SetThreadDpiAwarenessContext, w.HANDLE, w.HANDLE)
            user32.SetThreadDpiAwarenessContext(w.HANDLE(-4))
        try:
            self._get_dpi = ctypes.WinDLL("shcore").GetDpiForMonitor
            declare(self._get_dpi, ctypes.c_long, w.HMONITOR, i, ctypes.POINTER(w.UINT), ctypes.POINTER(w.UINT))
        except (OSError, AttributeError):
            self._get_dpi = None

        self.name, self.color, self.size = name, color, size
        self._scale = self._unit = 0.0  # of the screen, and of the cursor on it
        self._bitmap = self._old = None
        self._drawn: tuple[Any, ...] | None = None
        self._visible = False
        self._topped = 0.0
        self._dc = gdi32.CreateCompatibleDC(None)
        # The class of plain text labels, because it needs no window procedure of our own.
        self.hwnd = user32.CreateWindowExW(EX_STYLE, "Static", f"HeyAgent cursor: {name}", WS_POPUP, 0, 0, 1, 1,
                                           None, None, None, None)
        if not self.hwnd or not self._dc:
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self) -> None:
        self._user32.DestroyWindow(self.hwnd)
        self._drop_bitmap()
        self._gdi32.DeleteDC(self._dc)

    def answer_windows(self) -> None:
        msg = self._w.MSG()
        while self._user32.PeekMessageW(self._ct.byref(msg), None, 0, 0, 1):
            self._user32.DispatchMessageW(self._ct.byref(msg))

    def _scale_at(self, x: int, y: int) -> float:
        if self._get_dpi is None:
            return 1.0
        across, down = self._w.UINT(96), self._w.UINT(96)
        monitor = self._user32.MonitorFromPoint(self._w.POINT(x, y), 2)
        self._get_dpi(monitor, 0, self._ct.byref(across), self._ct.byref(down))
        return max(across.value / 96, 0.5)

    # ------------------------------------------------------------- pictures
    def _dib(self, dc: Any, width: int, height: int) -> tuple[Any, np.ndarray]:
        head = self._header(self._ct.sizeof(self._header), width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
        bits = self._ct.c_void_p()
        bitmap = self._gdi32.CreateDIBSection(dc, self._ct.byref(head), 0, self._ct.byref(bits), None, 0)
        if not bitmap:
            raise self._ct.WinError(self._ct.get_last_error())
        memory = (self._ct.c_ubyte * (width * height * 4)).from_address(bits.value)
        return bitmap, np.frombuffer(memory, np.uint8).reshape(height, width, 4)

    def _letters(self, text: str, height: int) -> np.ndarray:
        """The text as Windows draws it, as coverage from 0 to 1."""
        g = self._gdi32
        dc = g.CreateCompatibleDC(None)
        font = g.CreateFontW(-height, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 4, 0, "Segoe UI Semibold")  # 4: gray edges, no colors
        old_font = g.SelectObject(dc, font)
        size = self._w.SIZE()
        g.GetTextExtentPoint32W(dc, text, len(text), self._ct.byref(size))
        bitmap, pixels = self._dib(dc, max(size.cx, 1), max(size.cy, 1))
        old = g.SelectObject(dc, bitmap)
        g.SetBkMode(dc, 1)
        g.SetTextColor(dc, 0xFFFFFF)
        g.TextOutW(dc, 0, 0, text, len(text))
        g.GdiFlush()
        ink = pixels[..., 1].astype(float) / 255
        for thing in (old, old_font):
            g.SelectObject(dc, thing)
        for thing in (bitmap, font):
            g.DeleteObject(thing)
        g.DeleteDC(dc)
        return ink

    def _drop_bitmap(self) -> None:
        if self._bitmap:
            self._gdi32.SelectObject(self._dc, self._old)
            self._gdi32.DeleteObject(self._bitmap)
            self._bitmap = None

    def _resize(self, scale: float) -> None:
        self._scale = scale
        self._unit = unit_scale = scale * self.size
        side = round(SIZE * unit_scale)
        self._arrows = {eyes: art.draw(self.color, side, eyes) for eyes in (art.OPEN, art.BLINK, art.HAPPY)}
        self._tag = art.name_tag(self.color, self._letters(self.name, round((12 if self.size == 1 else 11) * scale)),
                                 scale if self.size == 1 else scale * 0.8)
        unit = side / art.SIZE
        self._room = round(24 * unit_scale)  # for the circle, left of and above the tip
        self._arrow_at = tuple(round(self._room - (t + art.MARGIN) * unit) for t in art.TIP)
        self._tag_at = (self._room + round(26 * unit_scale), self._room + round(44 * unit_scale))
        width = max(self._tag_at[0] + self._tag.shape[1], self._room + round(70 * unit_scale)) + 2
        height = self._tag_at[1] + self._tag.shape[0] + 2
        self._drop_bitmap()
        self._bitmap, self._pixels = self._dib(self._dc, width, height)
        self._old = self._gdi32.SelectObject(self._dc, self._bitmap)
        self._drawn = None

    def _paint(self, look: Look) -> None:
        canvas = np.zeros((*self._pixels.shape[:2], 4))
        if look.ring is not None:
            art.ring(self.color, canvas, (self._room, self._room), self._room * (0.25 + 0.65 * look.ring),
                     3.2 * self._unit, 0.9 * (1 - look.ring))
        art.paste(canvas, self._tag, *self._tag_at)
        art.paste(canvas, self._arrows[look.eyes], *self._arrow_at)
        self._pixels[:] = np.clip(canvas[..., [2, 1, 0, 3]] * 255 + 0.5, 0, 255).astype(np.uint8)

    def show(self, look: Look | None) -> None:
        if look is None or look.alpha == 0:
            if self._visible:
                self._user32.ShowWindow(self.hwnd, 0)
                self._visible = False
            return
        scale = self._scale_at(look.x, look.y)
        if scale != self._scale:
            self._resize(scale)
        picture = (look.eyes, look.ring)
        if picture != self._drawn:
            self._paint(look)
            self._drawn = picture
        ct, w = self._ct, self._w
        height, width = self._pixels.shape[:2]
        where, size, start = w.POINT(look.x - self._room, look.y - self._room), w.SIZE(width, height), w.POINT(0, 0)
        blend = self._blend(0, 0, round(255 * look.alpha), 1)  # AC_SRC_OVER, AC_SRC_ALPHA
        self._user32.UpdateLayeredWindow(self.hwnd, None, ct.byref(where), ct.byref(size), self._dc, ct.byref(start),
                                         0, ct.byref(blend), 2)
        now = time.monotonic()
        if not self._visible or now - self._topped > 0.25:  # a menu can have opened on top
            self._user32.SetWindowPos(self.hwnd, w.HWND(-1), 0, 0, 0, 0, SWP_KEEP | (0 if self._visible else 0x40))
            self._visible, self._topped = True, now

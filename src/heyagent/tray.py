"""The HeyAgent icon in the Windows notification area (behind the ^ arrow, next to the clock).

It belongs to the daemon, so it is there for as long as HeyAgent runs, with or without a window open.
Everything goes through ctypes, so it needs nothing extra.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path
from typing import Any, Callable

from heyagent import web
from heyagent.events import EventBus
from heyagent.proc import NO_WINDOW

ICON = Path(web.__file__).parent / "static" / "favicon.ico"
STATES = {"listening": "listening", "thinking": "thinking", "speaking": "speaking"}

# (label, what to do, has a check mark). None is a line between two groups.
Item = tuple[str, Callable[[], None], bool]


class Tray:
    """What the icon says and does. How Windows draws it is in _WindowsIcon."""

    def __init__(self, bus: EventBus, engine: Any, cfg_path: str | None = None, has_web: bool = True) -> None:
        self.bus = bus
        self.engine = engine
        self.cfg_path = str(Path(cfg_path).resolve()) if cfg_path else None
        self.has_web = has_web
        self.labels = {name: agent.label for name, agent in engine.agents.items()}
        self.state: dict[str, Any] = {"state": "idle", "agent": None, "muted": False}
        self.icon: Any = None
        self._unsubscribe: Callable[[], None] = lambda: None

    def start(self) -> None:
        self.icon = _WindowsIcon(self.tip, self.menu)
        self.icon.start()
        self._unsubscribe = self.bus.subscribe(self._on_event)

    def close(self) -> None:
        self._unsubscribe()
        if self.icon:
            self.icon.close()

    def _on_event(self, ev: dict[str, Any]) -> None:
        if ev.get("type") == "state":
            self.state = ev
            self.icon.refresh()
        elif ev.get("type") == "notice":
            self.icon.notify(str(ev.get("text") or ""), str(ev.get("title") or "HeyAgent"))

    # ------------------------------------------------------------- what it says
    def tip(self) -> str:
        if self.state.get("state") == "approval":
            return "HeyAgent needs your OK"
        if self.state.get("muted"):
            return "HeyAgent: microphone muted"
        doing = STATES.get(str(self.state.get("state")))
        agent = self.labels.get(self.state.get("agent") or "")
        if doing and agent:
            return f"HeyAgent: {agent} is {doing}"
        return "HeyAgent is running"

    def menu(self) -> list[Item | None]:
        items: list[Item | None] = [("Open HeyAgent", self._later(self.open_terminal), False)]
        if self.has_web:
            items.append(("Open in browser", self._later(self.open_web), False))
        if importlib.util.find_spec("PySide6") is not None:
            items.append(("Show or hide the bubble", self._later(self.toggle_bubble), False))
        muted = bool(self.state.get("muted"))
        return [
            *items,
            None,
            ("Mute microphone", lambda: self.engine.command({"cmd": "mute", "value": not muted}), muted),
            *self._whatsapp(),
            None,
            ("Stop HeyAgent", lambda: self.engine.command({"cmd": "shutdown"}), False),
        ]

    def _whatsapp(self) -> list[Item | None]:
        plugin = getattr(self.engine, "whatsapp", None)
        if plugin is None or not plugin.settings["on"]:
            return []
        return [("Stop WhatsApp replies", lambda: self.engine.command({"cmd": "whatsapp", "do": "off"}), False)]

    # ------------------------------------------------------------- what it does
    def _later(self, work: Callable[[], None]) -> Callable[[], None]:
        """Off the icon's own thread, which has to keep answering Windows. Problems show up as a
        notification, because there may be no window open to read them in."""

        def run() -> None:
            try:
                work()
            except Exception as e:
                self.bus.emit("error", message=str(e))
                self.icon.notify(str(e))

        return lambda: threading.Thread(target=run, daemon=True, name="tray-action").start()

    def open_terminal(self) -> None:
        # The daemon runs on pythonw.exe, which can't have a console.
        python = Path(sys.executable).with_name("python.exe")
        args = [str(python) if python.exists() else sys.executable, "-m", "heyagent"]
        if self.cfg_path:
            args += ["--config", self.cfg_path]
        subprocess.Popen([*args, "tui"], creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))

    def open_web(self) -> None:
        webbrowser.open(web.sign_in_link())

    def toggle_bubble(self) -> None:
        # In a process of its own: Qt loaded into the daemon would stay there, and Windows can't
        # update files that are in use.
        code = "import sys; from heyagent import bubble; bubble.toggle(sys.argv[1] or None)"
        done = subprocess.run([sys.executable, "-c", code, self.cfg_path or ""], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, errors="replace", creationflags=NO_WINDOW)
        if done.returncode:
            lines = done.stderr.strip().splitlines() or ["The bubble didn't open."]
            raise RuntimeError(lines[-1].removeprefix("RuntimeError: "))


def serve(cfg: dict[str, Any], bus: EventBus, engine: Any, cfg_path: str | None = None,
          has_web: bool = True) -> Tray | None:
    """Show the icon. None where there is none: HeyAgent goes on without it."""
    if sys.platform != "win32" or not cfg.get("tray", {}).get("enabled", True):
        return None
    tray = Tray(bus, engine, cfg_path, has_web)
    try:
        tray.start()
    except Exception as e:
        bus.emit("log", message=f"No icon next to the clock: {e}")
        return None
    return tray


# --------------------------------------------------------------------------- Windows
WM_DESTROY, WM_CLOSE, WM_NULL, WM_TIMER = 0x0002, 0x0010, 0x0000, 0x0113
WM_LBUTTONUP, WM_RBUTTONUP = 0x0202, 0x0205
WM_ICON, WM_REFRESH = 0x8001, 0x8002  # ours: a click on the icon, and "the text changed"
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 1, 2, 4, 16
NIIF_WARNING = 2
MF_CHECKED, MF_SEPARATOR = 0x8, 0x800
RETRY_MS = 2000


class _WindowsIcon:
    """A hidden window with an icon, on a thread of its own."""

    def __init__(self, tip: Callable[[], str], menu: Callable[[], list[Item | None]]) -> None:
        self.tip = tip
        self.menu = menu
        self.hwnd: int | None = None
        self.shown = False
        self._error: Exception | None = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="tray")

    def start(self) -> None:
        self._thread.start()
        self._ready.wait(5)
        if self._error:
            raise self._error

    def close(self) -> None:
        if self.hwnd:
            self._user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
            self._thread.join(2)

    def refresh(self) -> None:
        if self.hwnd:
            self._user32.PostMessageW(self.hwnd, WM_REFRESH, 0, 0)

    def notify(self, text: str, title: str = "HeyAgent") -> None:
        """A Windows notification from the icon."""
        if self.hwnd:
            data = self._data(NIF_INFO)
            data.szInfoTitle, data.szInfo, data.dwInfoFlags = title[:63], text[:255], NIIF_WARNING
            self._shell32.Shell_NotifyIconW(NIM_MODIFY, self._ref(data))

    # ------------------------------------------------------------- its thread
    def _run(self) -> None:
        try:
            self._create()
        except Exception as e:
            self._error = e
            return
        finally:
            self._ready.set()
        msg = self._msg_type()
        while self._user32.GetMessageW(self._ref(msg), None, 0, 0) > 0:
            self._user32.TranslateMessage(self._ref(msg))
            self._user32.DispatchMessageW(self._ref(msg))

    def _create(self) -> None:
        import ctypes
        from ctypes import wintypes as w

        class NOTIFYICONDATAW(ctypes.Structure):
            _fields_ = [
                ("cbSize", w.DWORD), ("hWnd", w.HWND), ("uID", w.UINT), ("uFlags", w.UINT),
                ("uCallbackMessage", w.UINT), ("hIcon", w.HICON), ("szTip", w.WCHAR * 128),
                ("dwState", w.DWORD), ("dwStateMask", w.DWORD), ("szInfo", w.WCHAR * 256),
                ("uVersion", w.UINT), ("szInfoTitle", w.WCHAR * 64), ("dwInfoFlags", w.DWORD),
                ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", w.HICON),
            ]

        lresult = ctypes.c_ssize_t
        wndproc = ctypes.WINFUNCTYPE(lresult, w.HWND, w.UINT, w.WPARAM, w.LPARAM)

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [
                ("style", w.UINT), ("lpfnWndProc", wndproc), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", w.HINSTANCE), ("hIcon", w.HICON),
                ("hCursor", w.HANDLE), ("hbrBackground", w.HANDLE), ("lpszMenuName", w.LPCWSTR),
                ("lpszClassName", w.LPCWSTR),
            ]

        # Our own copies of the libraries: argtypes set on ctypes.windll would apply to everyone.
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        def declare(fn: Any, result: Any, *args: Any) -> None:
            fn.restype, fn.argtypes = result, args

        declare(kernel32.GetModuleHandleW, w.HMODULE, w.LPCWSTR)
        declare(shell32.Shell_NotifyIconW, w.BOOL, w.DWORD, ctypes.POINTER(NOTIFYICONDATAW))
        declare(user32.RegisterClassW, w.ATOM, ctypes.POINTER(WNDCLASSW))
        declare(user32.UnregisterClassW, w.BOOL, w.LPCWSTR, w.HINSTANCE)
        declare(user32.CreateWindowExW, w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int, ctypes.c_int,
                ctypes.c_int, ctypes.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID)
        declare(user32.DefWindowProcW, lresult, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
        declare(user32.DestroyWindow, w.BOOL, w.HWND)
        declare(user32.DestroyIcon, w.BOOL, w.HICON)
        declare(user32.PostMessageW, w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
        declare(user32.PostQuitMessage, None, ctypes.c_int)
        declare(user32.GetMessageW, w.BOOL, ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT)
        declare(user32.TranslateMessage, w.BOOL, ctypes.POINTER(w.MSG))
        declare(user32.DispatchMessageW, lresult, ctypes.POINTER(w.MSG))
        declare(user32.RegisterWindowMessageW, w.UINT, w.LPCWSTR)
        declare(user32.LoadImageW, w.HANDLE, w.HINSTANCE, w.LPCWSTR, w.UINT, ctypes.c_int, ctypes.c_int, w.UINT)
        declare(user32.GetSystemMetrics, ctypes.c_int, ctypes.c_int)
        declare(user32.SetTimer, ctypes.c_size_t, w.HWND, ctypes.c_size_t, w.UINT, w.LPVOID)
        declare(user32.KillTimer, w.BOOL, w.HWND, ctypes.c_size_t)
        declare(user32.CreatePopupMenu, w.HMENU)
        declare(user32.AppendMenuW, w.BOOL, w.HMENU, w.UINT, ctypes.c_size_t, w.LPCWSTR)
        declare(user32.DestroyMenu, w.BOOL, w.HMENU)
        declare(user32.GetCursorPos, w.BOOL, ctypes.POINTER(w.POINT))
        declare(user32.SetForegroundWindow, w.BOOL, w.HWND)
        declare(user32.TrackPopupMenu, w.BOOL, w.HMENU, w.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.HWND,
                w.LPVOID)

        self._user32, self._shell32, self._ref = user32, shell32, ctypes.byref
        self._data_type, self._msg_type, self._point_type = NOTIFYICONDATAW, w.MSG, w.POINT

        if hasattr(user32, "SetThreadDpiAwarenessContext"):  # a sharp icon and menu on scaled screens
            declare(user32.SetThreadDpiAwarenessContext, w.HANDLE, w.HANDLE)
            user32.SetThreadDpiAwarenessContext(w.HANDLE(-4))

        width, height = user32.GetSystemMetrics(49), user32.GetSystemMetrics(50)  # SM_CXSMICON, SM_CYSMICON
        self._hicon = user32.LoadImageW(None, str(ICON), 1, width, height, 0x10)  # IMAGE_ICON, LR_LOADFROMFILE
        if not self._hicon:
            raise ctypes.WinError(ctypes.get_last_error())

        self._instance = kernel32.GetModuleHandleW(None)
        self._class = f"HeyAgentTray{id(self)}"
        self._wndproc = wndproc(self._on_message)  # kept here, or Python frees it while Windows uses it
        # Explorer says this when it (re)starts, and every icon has to be added again.
        self._taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")
        cls = WNDCLASSW(lpfnWndProc=self._wndproc, hInstance=self._instance, lpszClassName=self._class)
        if not user32.RegisterClassW(ctypes.byref(cls)):
            raise ctypes.WinError(ctypes.get_last_error())
        # A normal window that is never shown: message-only windows don't hear TaskbarCreated.
        self.hwnd = user32.CreateWindowExW(0, self._class, "HeyAgent", 0, 0, 0, 0, 0, None, None, self._instance, None)
        if not self.hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        self._add()

    def _data(self, flags: int) -> Any:
        import ctypes

        data = self._data_type(hWnd=self.hwnd, uID=1, uFlags=flags, uCallbackMessage=WM_ICON, hIcon=self._hicon)
        data.cbSize = ctypes.sizeof(data)
        return data

    def _show(self, action: int) -> bool:
        data = self._data(NIF_MESSAGE | NIF_ICON | NIF_TIP)
        data.szTip = self.tip()[:127]
        return bool(self._shell32.Shell_NotifyIconW(action, self._ref(data)))

    def _add(self) -> None:
        # Fails while the taskbar isn't up yet, as when HeyAgent starts at login. A busy taskbar can
        # also add the icon but answer too late, and then only changing it works.
        self.shown = self._show(NIM_ADD) or self._show(NIM_MODIFY)
        if self.shown:
            self._user32.KillTimer(self.hwnd, 1)
        else:
            self._user32.SetTimer(self.hwnd, 1, RETRY_MS, None)

    def _on_message(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == WM_ICON:
            if lparam in (WM_LBUTTONUP, WM_RBUTTONUP):
                self._open_menu()
            return 0
        if msg == WM_REFRESH:
            if self.shown:
                self._show(NIM_MODIFY)
            return 0
        if msg in (WM_TIMER, self._taskbar_created):
            self._add()
            return 0
        if msg == WM_DESTROY:
            self._shell32.Shell_NotifyIconW(NIM_DELETE, self._ref(self._data(0)))
            self.hwnd, self.shown = None, False
            self._user32.DestroyIcon(self._hicon)
            self._user32.PostQuitMessage(0)
            return 0
        return self._user32.DefWindowProcW(hwnd, msg, wparam, lparam)  # WM_CLOSE destroys the window

    def _open_menu(self) -> None:
        items = self.menu()
        menu = self._user32.CreatePopupMenu()
        for number, item in enumerate(items, start=1):
            if item is None:
                self._user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            else:
                self._user32.AppendMenuW(menu, MF_CHECKED if item[2] else 0, number, item[0])
        at = self._point_type()
        self._user32.GetCursorPos(self._ref(at))
        hwnd = self.hwnd
        self._user32.SetForegroundWindow(hwnd)  # or the menu stays open when you click elsewhere
        picked = self._user32.TrackPopupMenu(menu, 0x100 | 0x2, at.x, at.y, 0, hwnd, None)  # RETURNCMD, RIGHTBUTTON
        self._user32.PostMessageW(hwnd, WM_NULL, 0, 0)  # Windows needs this for the menu to open a second time
        self._user32.DestroyMenu(menu)
        if picked:
            items[picked - 1][1]()

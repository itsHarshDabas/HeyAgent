"""Floating agent bubble: a small always-on-top orb in the active agent's color."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from typing import Any

from heyagent import paths

INSTALL_HINT = "The bubble needs Qt. Install it with:  pip install -U hey-agent"
ALREADY_OPEN = "The bubble is already open. Right-click it to close it, or press Ctrl+B in the HeyAgent window."
OPEN_S = 20.0  # the first start after an install is slow on Windows, where the virus scanner reads all of Qt
CLOSE_S = 5.0


def missing() -> str:
    """What the bubble still needs, or nothing."""
    try:
        import PySide6.QtSvg  # noqa: F401
    except ModuleNotFoundError:
        return INSTALL_HINT
    except Exception as e:  # it is there, but a part of the system it builds on isn't
        hint = " On Debian or Ubuntu:  sudo apt install libegl1 libgl1 libxkbcommon0" if sys.platform == "linux" else ""
        return f"The bubble can't start: {e}.{hint}"
    return ""


def available() -> bool:
    return not missing()


def _lock_file():  # noqa: ANN202
    return paths.data_dir() / "bubble.lock"


def _lock() -> Any:
    from PySide6.QtCore import QLockFile

    lock = QLockFile(str(_lock_file()))
    lock.setStaleLockTime(0)  # held for as long as the bubble is open; Qt notices if it crashed
    return lock


def is_open() -> bool:
    """Is a bubble on the screen already?"""
    # The only way to find out is to take the lock. While a bubble is starting that could be the very
    # moment it wants the lock itself, and then it left again, believing there was another one.
    if not _lock_file().exists():
        return False
    lock = _lock()
    if lock.tryLock(0):
        lock.unlock()
        return False
    return lock.error() == lock.LockError.LockFailedError


def _close_file():  # noqa: ANN202
    return paths.data_dir() / "bubble.close"


def close_requested() -> bool:
    """The open bubble asks this a few times a second. A file also works while the daemon is off."""
    return _close_file().exists()


def close(timeout: float = CLOSE_S) -> bool:
    """Close the bubble, whoever opened it. True once it is gone."""

    def gone() -> bool:
        _close_file().touch()  # again and again: a bubble that has only just opened clears old requests first
        return not is_open()

    try:
        return _wait_for(gone, timeout)
    finally:
        _close_file().unlink(missing_ok=True)


def _wait_for(done: Any, timeout: float) -> bool:
    end = time.monotonic() + timeout
    while not done():
        if time.monotonic() > end:
            return False
        time.sleep(0.1)
    return True


_toggling = threading.Lock()


def toggle(cfg_path: str | None = None) -> bool | None:
    """Open the bubble, or close it if it is open. Returns whether it is open now, or None if an
    earlier press is still being worked on. Takes a moment, so don't call it from a UI thread."""
    if not available():
        raise RuntimeError(missing() or INSTALL_HINT)
    if not _toggling.acquire(blocking=False):
        return None
    try:
        if is_open():
            if not close():
                raise RuntimeError("The bubble doesn't answer. Right-click it to close it.")
            return False
        since = paths.log_path().stat().st_size if paths.log_path().exists() else 0
        proc = start_detached(cfg_path)
        if not _wait_for(lambda: proc.poll() is not None or is_open(), OPEN_S) or proc.poll() is not None:
            from heyagent.daemon import _last_error

            raise RuntimeError(f"The bubble didn't open.{_last_error(since)}")
        return True
    finally:
        _toggling.release()


def run(cfg: dict[str, Any], cfg_path: str | None = None) -> int:
    if not available():
        raise RuntimeError(missing() or INSTALL_HINT)
    from PySide6.QtCore import qInstallMessageHandler
    from PySide6.QtWidgets import QApplication

    from heyagent.bubble.window import run_bubble
    from heyagent.daemon import ensure_current

    # Before the lock: without a screen Qt ends the program here, and whoever opened the bubble takes the
    # lock as the sign that it is there. On Windows, Qt says why only to a debugger unless it is asked to.
    before = qInstallMessageHandler(lambda _kind, _where, text: print(text, file=sys.stderr, flush=True))
    app = QApplication.instance() or QApplication(sys.argv[:1])  # noqa: F841
    qInstallMessageHandler(before)
    lock = _lock()
    # Not at once: is_open() in another process holds the lock for a blink while it looks.
    if not lock.tryLock(500) and lock.error() == lock.LockError.LockFailedError:
        print(ALREADY_OPEN)
        return 0
    _close_file().unlink(missing_ok=True)
    try:
        return run_bubble(cfg, start=lambda: ensure_current(cfg_path, log=lambda _m: None))
    finally:
        lock.unlock()


def start_detached(cfg_path: str | None = None) -> subprocess.Popen:
    """Open the bubble without tying up this terminal."""
    if not available():
        raise RuntimeError(missing() or INSTALL_HINT)
    args = [sys.executable, "-m", "heyagent"]
    if cfg_path:
        args += ["--config", cfg_path]
    args += ["bubble", "--no-start"]
    kwargs: dict[str, Any] = {"stdin": subprocess.DEVNULL, "stderr": subprocess.STDOUT, "close_fds": True}
    if sys.platform == "win32":
        pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        if os.path.exists(pythonw):
            args[0] = pythonw
        kwargs["creationflags"] = (getattr(subprocess, "DETACHED_PROCESS", 0x8)
                                   | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
                                   | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    else:
        kwargs["start_new_session"] = True
    with open(paths.log_path(), "a") as log:
        return subprocess.Popen(args, stdout=log, **kwargs)

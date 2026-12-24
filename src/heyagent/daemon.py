"""Run the engine with its control server, in the foreground or detached in the background."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from heyagent import config as config_mod
from heyagent import paths, tray, web
from heyagent.control import ControlServer, daemon_running
from heyagent.engine import Engine
from heyagent.events import EventBus


def format_event(ev: dict[str, Any]) -> str | None:
    t = ev.get("type")
    agent = ev.get("agent") or ""
    if t == "transcript":
        who = "you" if ev.get("role") == "user" else agent
        return f"[{who}] {ev.get('text', '')}"
    if t == "team_message":
        return f"[{agent} -> {ev.get('to')}] {ev.get('text', '')}"
    if t == "wake":
        return f"* {ev.get('label')} is listening"
    if t == "sleep":
        return "* back to idle"
    if t in ("log", "error"):
        return f"{'!' if t == 'error' else '-'} {ev.get('message', '')}"
    if t == "barge_in":
        return "* interrupted"
    return None


def run_foreground(cfg_path: str | None = None, quiet: bool = False) -> int:
    cfg = config_mod.load(Path(cfg_path) if cfg_path else None)
    bus = EventBus()
    log = open(paths.log_path(), "a", encoding="utf-8", buffering=1)

    def sink(ev: dict[str, Any]) -> None:
        line = format_event(ev)
        if line:
            stamp = time.strftime("%H:%M:%S", time.localtime(ev.get("ts", time.time())))
            log.write(f"{stamp} {line}\n")
            if not quiet:
                print(line, flush=True)

    bus.subscribe(sink)
    engine = Engine(cfg, bus, audio=bool(cfg["audio"].get("enabled", True)))
    server = ControlServer(bus, engine.command, engine.snapshot, int(cfg["general"].get("control_port", 47821)))
    page = web.serve(cfg, bus, engine)  # first, so that it is up once the control channel answers
    server.start()
    icon = tray.serve(cfg, bus, engine, cfg_path, has_web=page is not None)

    def _stop(*_: Any) -> None:
        engine.stop()

    signal.signal(signal.SIGINT, _stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _stop)
    try:
        engine.run()
    finally:
        if icon:
            icon.close()
        if page:
            page.close()
        server.close()
        log.close()
    return 0


START_TIMEOUT = 60.0


def _last_error(since: int) -> str:
    """The reason the daemon gave in the log, so nobody has to go and look for it."""
    try:
        with open(paths.log_path(), encoding="utf-8", errors="replace") as f:
            f.seek(since)
            lines = [line.strip() for line in f if line.strip()]
    except OSError:
        return ""
    return f" {lines[-1]}" if lines else ""


def start_background(cfg_path: str | None = None) -> int:
    """Launch `heyagent run --quiet` detached from this terminal."""
    if daemon_running():
        return 0
    args = [sys.executable, "-m", "heyagent"]
    if cfg_path:
        args += ["--config", str(Path(cfg_path).resolve())]
    args += ["run", "--quiet"]
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": open(paths.log_path(), "a"),
        "stderr": subprocess.STDOUT,
        "close_fds": True,
    }
    if sys.platform == "win32":
        exe = sys.executable
        pythonw = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.exists(pythonw):
            args[0] = pythonw
        kwargs["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0x8)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        )
    else:
        kwargs["start_new_session"] = True
    log_size = paths.log_path().stat().st_size
    proc = subprocess.Popen(args, **kwargs)
    # The first start after an install or a reboot is slow on Windows, where the virus scanner reads
    # every library. 10 seconds were not enough, and the TUI then gave up on a daemon that was fine.
    end = time.monotonic() + START_TIMEOUT
    while time.monotonic() < end:
        if daemon_running():
            return proc.pid
        if proc.poll() is not None:
            raise RuntimeError(f"HeyAgent could not start.{_last_error(log_size)} Log: {paths.log_path()}")
        time.sleep(0.1)
    raise RuntimeError(f"HeyAgent did not come up in time; see {paths.log_path()}")


def running_version() -> str | None:
    """Version of the daemon that is running now ("" for one too old to say, None if none runs)."""
    from heyagent.control import ControlClient

    try:
        c = ControlClient(timeout=1.0)
    except (OSError, ValueError):
        return None
    c.close()
    return str(c.hello.get("version") or "")


def stop_daemon(timeout: float = 10.0) -> bool:
    """Ask the background daemon to quit; end its process if it doesn't. True once it's gone."""
    from heyagent.control import ControlClient

    info = control_info() or {}
    try:
        c = ControlClient(timeout=1.0)
        c.send({"cmd": "shutdown"})
        c.close()
    except (OSError, ValueError):
        pass
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if not daemon_running():
            return True
        time.sleep(0.1)
    pid = info.get("pid")
    if pid and pid != os.getpid():
        try:
            os.kill(int(pid), signal.SIGTERM)  # TerminateProcess on Windows
        except OSError:
            pass
        for _ in range(30):
            if not daemon_running():
                return True
            time.sleep(0.1)
    return not daemon_running()


def ensure_current(cfg_path: str | None = None, log=print) -> int:
    """Start the daemon, or restart it if it is from another HeyAgent version.

    The daemon keeps running in the background across `pip install -U`, so without this an update
    seems to change nothing: the TUI attaches to the old process, still running the old code.
    """
    from heyagent import __version__

    version = running_version()
    if version == __version__:
        return 0
    if version is not None:
        log(f"Restarting HeyAgent {version or '(older version)'} as {__version__} to finish the update...")
        if not stop_daemon():
            raise RuntimeError("The old HeyAgent is still running. Close it with `heyagent stop` and try again.")
    return start_background(cfg_path)


def control_info() -> dict[str, Any] | None:
    try:
        return json.loads(paths.control_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None

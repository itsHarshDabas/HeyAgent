"""Our other tools, added to HeyAgent from a list.

What can be installed is written down here and nowhere else: whoever asks (a window, the web page, a
command) only names an entry, so nobody can have some other package installed through HeyAgent.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import importlib.util
import shutil
import site
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from heyagent import paths
from heyagent.proc import NO_WINDOW

TIMEOUT_S = 900.0  # a slow connection, not a hung one: pip gives up by itself


@dataclass(frozen=True)
class Plugin:
    id: str
    label: str
    about: str
    package: str = ""  # on PyPI, also its module and its command. Empty: not released yet
    first: str = ""  # what to do once it is open
    link: str = ""
    before_remove: tuple[tuple[str, ...], ...] = ()  # its own commands that clean up what it left running


# To add a tool: add it here. Every screen shows what is in this list.
PLUGINS: tuple[Plugin, ...] = (
    Plugin("heyremote", "HeyRemote", "Your agents and your PC's scripts on your phone",
           package="heyremote", first="Press P to pair your phone",
           link="https://github.com/itsHarshDabas/HeyRemote#get-started",
           before_remove=(("startup", "off"), ("stop",))),
    Plugin("heycrew", "HeyCrew", "A crew of agents that plans, builds and reviews, led from your phone"),
)

Run = Callable[[list[str]], "subprocess.CompletedProcess[str]"]


def python() -> str:
    """The Python that HeyAgent runs on. In the background that is pythonw.exe, which has no output."""
    exe = Path(sys.executable)
    beside = exe.with_name("python.exe")
    return str(beside) if exe.name.lower() == "pythonw.exe" and beside.exists() else str(exe)


def _run(args: list[str]) -> "subprocess.CompletedProcess[str]":
    # Not from the folder HeyAgent was started in: `python -m` would prefer a file of that name there.
    return subprocess.run(args, cwd=paths.data_dir(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                          timeout=TIMEOUT_S, creationflags=NO_WINDOW)


def _installer(what: str) -> list[str]:
    if importlib.util.find_spec("pip") is not None:
        return [python(), "-m", "pip", what, "--disable-pip-version-check", "--no-input"]
    uv = shutil.which("uv")  # `uv tool install` leaves pip out
    if uv:
        return [uv, "pip", what, "--python", python()]
    raise RuntimeError("The Python that runs HeyAgent has no pip, so it can't install anything")


def _why(output: str) -> str:
    """The one line of an installer's output that says what is wrong."""
    low = output.lower()
    if "externally-managed" in low or "externally managed" in low:
        return "This Python belongs to your system. Install HeyAgent in a virtual environment to add plugins"
    if any(x in low for x in ("name resolution", "getaddrinfo", "failed to establish a new connection", "dns error")):
        return "No internet connection"
    lines = [x.strip() for x in output.splitlines() if x.strip()]
    errors = [x for x in lines if x.lower().startswith("error")]
    return (errors or lines or ["the installer said nothing"])[-1][:300]


def version(plugin: Plugin) -> str:
    """The version next to HeyAgent, or nothing."""
    if not plugin.package:
        return ""
    importlib.invalidate_caches()
    where = list(sys.path)
    try:
        where.append(site.getusersitepackages())  # not in sys.path if the first package just made it
    except (AttributeError, OSError):
        pass
    for found in importlib.metadata.distributions(name=plugin.package, path=where):
        return found.version or ""
    return ""


def command(plugin: Plugin) -> list[str]:
    """How to start it. By module, because its command isn't on the PATH everywhere."""
    if version(plugin):
        return [python(), "-m", plugin.package]
    other = shutil.which(plugin.package) if plugin.package else None  # installed for another Python
    return [other] if other else []


def find(name: str) -> Plugin:
    for p in PLUGINS:
        if p.id == str(name).strip().lower():
            return p
    raise ValueError(f"There is no plugin '{name}'. There is: {', '.join(p.id for p in PLUGINS)}")


class Plugins:
    """The list and what is being done to it. One change at a time: two installers would get in each other's way."""

    def __init__(self, changed: Callable[[], None] = lambda: None, run: Run = _run) -> None:
        self.changed = changed
        self._run = run
        self._lock = threading.Lock()
        self._busy: dict[str, str] = {}  # plugin -> "installing" or "removing"
        self._failed: dict[str, str] = {}

    def rows(self) -> list[dict[str, Any]]:
        """Every plugin with its state: available, installed, installing, removing or soon."""
        out = []
        for p in PLUGINS:
            here, start = version(p), command(p)
            typed = p.package if p.package and shutil.which(p.package) else f"heyagent plugins open {p.id}"
            out.append({
                "id": p.id, "label": p.label, "about": p.about, "link": p.link, "version": here,
                "state": self._busy.get(p.id) or ("soon" if not p.package else "installed" if start else "available"),
                "ours": bool(here),  # installed next to HeyAgent, so it can be updated and removed from here
                "command": typed if start else "", "first": p.first if start else "", "error": self._failed.get(p.id, ""),
            })
        return out

    def _change(self, p: Plugin, doing: str, work: Callable[[], None]) -> None:
        with self._lock:
            if self._busy:
                raise RuntimeError("Another plugin is still being changed. Try again in a moment")
            self._busy[p.id] = doing
            self._failed.pop(p.id, None)
        self.changed()
        try:
            work()
        except (OSError, RuntimeError, subprocess.SubprocessError) as e:
            why = "It took too long" if isinstance(e, subprocess.TimeoutExpired) else str(e)
            self._failed[p.id] = why
            raise RuntimeError(f"{p.label}: {why}") from e
        finally:
            self._busy.pop(p.id, None)
            self.changed()

    def _installs(self, args: list[str]) -> None:
        done = self._run(args)
        if done.returncode:
            raise RuntimeError(_why(done.stdout or ""))

    def install(self, name: str) -> str:
        """Install it, or bring it up to date. Takes a while. Returns what to tell the person."""
        p = find(name)
        if not p.package:
            raise RuntimeError(f"{p.label} isn't released yet")
        before = version(p)
        if not before and command(p):
            raise RuntimeError(f"{p.label} is already installed, for another Python. Update it there")
        self._change(p, "installing", lambda: self._installs([*_installer("install"), "--upgrade", p.package]))
        now = version(p)
        if before:
            return f"{p.label} is up to date ({now})." if now == before else f"{p.label} is now {now}."
        return f"{p.label} {now} is installed."

    def remove(self, name: str) -> str:
        p = find(name)
        if not version(p):
            raise RuntimeError(f"{p.label} isn't installed next to HeyAgent")

        def work() -> None:
            for args in p.before_remove:
                try:
                    self._run([*command(p), *args])
                except (OSError, subprocess.SubprocessError):
                    pass  # wasn't running, or can't say
            ask = [] if _installer("uninstall")[0].endswith(("uv", "uv.exe")) else ["--yes"]
            self._installs([*_installer("uninstall"), *ask, p.package])

        self._change(p, "removing", work)
        return f"{p.label} is removed."

    def open(self, name: str) -> str:
        """Open it in a terminal window of its own where that is possible, else say how."""
        p = find(name)
        start = command(p)
        if not start:
            raise RuntimeError(f"{p.label} isn't installed yet")
        if sys.platform != "win32":
            typed = next(r["command"] for r in self.rows() if r["id"] == p.id)
            return f"Run `{typed}` in a terminal to open {p.label}."
        subprocess.Popen(start, cwd=paths.data_dir(), creationflags=subprocess.CREATE_NEW_CONSOLE)
        return f"{p.label} is open in its own window.{f' {p.first}.' if p.first else ''}"

"""Our other tools, added to HeyAgent from a list.

What can be installed is written down here and nowhere else: whoever asks (a window, the web page, a
command) only names an entry, so nobody can have some other package installed through HeyAgent.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.metadata
import importlib.util
import io
import os
import platform
import shutil
import site
import ssl
import subprocess
import sys
import tarfile
import threading
import urllib.error
import urllib.request
import webbrowser
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from heyagent import paths
from heyagent.proc import NO_WINDOW

TIMEOUT_S = 900.0  # a slow connection, not a hung one: pip gives up by itself
QUIET_S = 30.0  # a download that says nothing for this long has stopped
BIGGEST = 200_000_000  # bytes, of a download and of the program in it


@dataclass(frozen=True)
class Plugin:
    id: str
    label: str
    about: str
    package: str = ""  # on PyPI, also its module and its command
    repo: str = ""  # or a program in the releases of this GitHub repository. Neither: not released yet
    first: str = ""  # what to do once it is open
    link: str = ""
    before_remove: tuple[tuple[str, ...], ...] = ()  # its own commands that clean up what it left running
    adds: str = ""  # the agent that its `setup --folder` adds to HeyAgent. Opening it does that first
    inside: bool = False  # a part of HeyAgent that only needs `package`, a library. It has a page of its own
    pin: str = ""  # the one version of `package` it was tried with
    python: tuple[int, ...] = ()  # the oldest Python that `package` runs on
    stays: str = ""  # what to say about what removing it leaves behind

    @property
    def released(self) -> bool:
        return bool(self.package or self.repo)


# To add a tool: add it here. Every screen shows what is in this list.
PLUGINS: tuple[Plugin, ...] = (
    Plugin("heyremote", "HeyRemote", "Your agents and your PC's scripts on your phone",
           package="heyremote", first="Press P to pair your phone",
           link="https://github.com/itsHarshDabas/HeyRemote#get-started",
           before_remove=(("startup", "off"), ("stop",))),
    Plugin("heycrew", "HeyCrew", "A crew of agents that plans, builds and reviews, led from your phone",
           repo="itsHarshDabas/heycrew", first="Type the code it shows into the HeyCrew app on your phone",
           link="https://github.com/itsHarshDabas/heycrew#readme", adds="lead",
           stays="The Lead and the Reviewer stay in HeyAgent until you take them out of its config.toml"),
    Plugin("whatsapp", "WhatsApp auto-reply", "Tells people you're away when you haven't answered, and pings you",
           package="neonize", inside=True, pin="0.15.0", python=(3, 11, 5), first="Scan the code with WhatsApp on your phone",
           link="https://github.com/itsHarshDabas/heyagent#whatsapp-auto-reply", before_remove=(("off",),),
           stays="Its settings and log stay in HeyAgent's whatsapp folder"),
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


def _program(plugin: Plugin) -> Path:
    """Where a downloaded one is, with its version in a file beside it."""
    return paths.data_dir() / "plugins" / plugin.id / (plugin.id + (".exe" if sys.platform == "win32" else ""))


def _archive(plugin: Plugin) -> str:
    """What its download for this computer is called."""
    machine = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(platform.machine().lower())
    if sys.platform == "win32":  # Windows on ARM runs x64 programs too
        return f"{plugin.id}-windows-x64.zip"
    if sys.platform == "darwin" and machine == "arm64":
        return f"{plugin.id}-macos-arm64.tar.gz"
    if sys.platform.startswith("linux") and machine == "x64":
        return f"{plugin.id}-linux-x64.tar.gz"
    raise RuntimeError("There is no download for this kind of computer yet")


def _fetch(url: str) -> tuple[str, bytes]:
    """(the address it ended at, what is there)"""
    trust = ssl.create_default_context()
    try:
        import certifi  # Python from python.org on a Mac comes without certificates

        trust.load_verify_locations(certifi.where())
    except (ImportError, OSError):
        pass
    request = urllib.request.Request(url, headers={"User-Agent": "heyagent"})
    try:
        with urllib.request.urlopen(request, timeout=QUIET_S, context=trust) as reply:
            data = reply.read(BIGGEST + 1)
            if len(data) > BIGGEST:
                raise RuntimeError("The download is far too big")
            return reply.geturl(), data
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"GitHub answered {e.code}. Try again later") from e
    except urllib.error.URLError as e:
        if isinstance(e.reason, ssl.SSLError):
            raise RuntimeError(f"Can't trust the connection to GitHub: {e.reason}") from e
        raise RuntimeError("No internet connection") from e
    except TimeoutError as e:
        raise RuntimeError("The download stopped halfway. Try again") from e


def _unpack(archive: str, data: bytes, name: str) -> bytes:
    """The one program in it. Nothing else in there is looked at, and no path of its own is used."""
    if archive.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            with z.open(name) as f:
                program = f.read(BIGGEST + 1)
    else:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
            f = t.extractfile(name)
            program = f.read(BIGGEST + 1) if f else b""
    if not program or len(program) > BIGGEST:
        raise RuntimeError("The download has no program in it")
    return program


def _download(plugin: Plugin) -> None:
    """Get the newest release, check it against the release's own checksums, and put it in place."""
    archive, to = _archive(plugin), _program(plugin)
    releases = f"https://github.com/{plugin.repo}/releases"
    newest = _fetch(f"{releases}/latest")[0].rpartition("/tag/")[2]
    if not newest or "/" in newest:
        raise RuntimeError("It has no release yet")
    if to.exists() and version(plugin) == newest.lstrip("v"):
        return
    files = f"{releases}/download/{newest}"
    sums = dict(reversed(line.split(maxsplit=1)) for line in _fetch(f"{files}/checksums.txt")[1].decode().splitlines()
                if len(line.split(maxsplit=1)) == 2)
    data = _fetch(f"{files}/{archive}")[1]
    if hashlib.sha256(data).hexdigest() != sums.get(archive, "").lower():
        raise RuntimeError("The download is damaged, so it wasn't installed. Try again")
    try:
        program = _unpack(archive, data, to.name)
    except (KeyError, tarfile.TarError, zipfile.BadZipFile) as e:
        raise RuntimeError("The download has no program in it") from e
    to.parent.mkdir(parents=True, exist_ok=True)
    new = to.with_name(to.name + ".new")
    new.write_bytes(program)
    new.chmod(0o755)
    try:
        os.replace(new, to)
    except PermissionError as e:  # Windows, while it is open
        new.unlink(missing_ok=True)
        raise RuntimeError(f"Close {plugin.label} first, then try again") from e
    to.with_name("version").write_text(newest.lstrip("v"), encoding="utf-8")


def _delete(plugin: Plugin) -> None:
    program = _program(plugin)
    try:
        program.unlink()
    except PermissionError as e:
        raise RuntimeError(f"Close {plugin.label} first, then try again") from e
    shutil.rmtree(program.parent, ignore_errors=True)


def version(plugin: Plugin) -> str:
    """The version next to HeyAgent, or nothing."""
    if plugin.repo:
        program = _program(plugin)
        try:
            return (program.with_name("version").read_text(encoding="utf-8").strip() or "?") if program.exists() else ""
        except OSError:
            return "?"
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
    if plugin.inside:
        return [python(), "-m", "heyagent", plugin.id] if version(plugin) else []
    if version(plugin):
        return [str(_program(plugin))] if plugin.repo else [python(), "-m", plugin.package]
    # Installed for another Python, or downloaded by hand.
    other = shutil.which(plugin.package or plugin.id) if plugin.released else None
    return [other] if other else []


def needs_setup(plugin: Plugin) -> bool:
    """Whether the agent it works with is still missing in HeyAgent."""
    from heyagent import config

    path = paths.config_path()  # where its own setup looks, whatever --config says
    return bool(plugin.adds) and plugin.adds not in (config._parse(path) if path.exists() else {}).get("agents", {})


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
            typed = p.package if p.package and not p.inside and shutil.which(p.package) else f"heyagent plugins open {p.id}"
            out.append({
                "id": p.id, "label": p.label, "about": p.about, "link": p.link, "version": here,
                "state": self._busy.get(p.id) or ("soon" if not p.released else "installed" if start else "available"),
                "inside": p.inside,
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
        if not p.released:
            raise RuntimeError(f"{p.label} isn't released yet")
        if sys.version_info[:3] < p.python:
            raise RuntimeError(f"{p.label} needs Python {'.'.join(map(str, p.python))} or newer")
        before = version(p)
        if not before and command(p):
            where = f"in {command(p)[0]}" if p.repo else "for another Python"
            raise RuntimeError(f"{p.label} is already installed, {where}. Update it there")
        self._change(p, "installing", lambda: _download(p) if p.repo else self._installs(
            [*_installer("install"), "--upgrade", p.package + (f"=={p.pin}" if p.pin else "")]))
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
            if p.repo:
                return _delete(p)
            ask = [] if _installer("uninstall")[0].endswith(("uv", "uv.exe")) else ["--yes"]
            self._installs([*_installer("uninstall"), *ask, p.package])

        self._change(p, "removing", work)
        return f"{p.label} is removed.{f' {p.stays}.' if p.stays else ''}"

    def open(self, name: str) -> str:
        """Open it in a terminal window of its own where that is possible, else say how."""
        p = find(name)
        start = command(p)
        if not start:
            raise RuntimeError(f"{p.label} isn't installed yet")
        if p.inside:
            from heyagent import web

            webbrowser.open(web.sign_in_link(p.id))
            return f"{p.label} is open in your browser."
        if sys.platform != "win32":
            typed = next(r["command"] for r in self.rows() if r["id"] == p.id)
            return f"Run `{typed}` in a terminal to open {p.label}."
        if p.adds:  # may have a question first, so through `heyagent plugins open`
            start = [python(), "-m", "heyagent", "plugins", "open", p.id, "--window"]
        subprocess.Popen(start, cwd=paths.data_dir(), creationflags=subprocess.CREATE_NEW_CONSOLE)
        return f"{p.label} is open in its own window.{f' {p.first}.' if p.first else ''}"

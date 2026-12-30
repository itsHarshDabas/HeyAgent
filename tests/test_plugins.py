"""Our other tools: the list, installing and removing, and the places to do it from. Nothing is really installed."""

import asyncio
import subprocess
import threading

import pytest

from heyagent import cli, plugins
from heyagent.bubble.model import BubbleModel
from heyagent.plugins import PLUGINS, Plugins

from test_models import FakeClient
from tests_helpers import make_engine


class Computer:
    """What is installed, and an installer that changes it."""

    def __init__(self):
        self.version, self.ran, self.output, self.code = "", [], "", 0
        self.newest = "0.2.0"

    def run(self, args):
        self.ran.append(args)
        if self.code == 0 and "install" in args:
            self.version = self.newest
        if self.code == 0 and "uninstall" in args:
            self.version = ""
        return subprocess.CompletedProcess(args, self.code, self.output, None)


@pytest.fixture
def computer(monkeypatch):
    c = Computer()
    monkeypatch.setattr(plugins, "version", lambda p: c.version if p.package else "")
    monkeypatch.setattr(plugins, "_run", c.run)
    monkeypatch.setattr(plugins.shutil, "which", lambda _name: None)
    monkeypatch.setattr(plugins.importlib.util, "find_spec", lambda _name: True)
    return c


def row(p, name="heyremote"):
    return next(r for r in p.rows() if r["id"] == name)


def test_install_update_and_remove(computer):
    seen = []
    p = Plugins(run=computer.run, changed=lambda: seen.append(row(p)["state"]))
    assert row(p)["state"] == "available"
    assert p.install("heyremote") == "HeyRemote 0.2.0 is installed."
    assert computer.ran[-1][1:4] == ["-m", "pip", "install"] and computer.ran[-1][-1] == "heyremote"
    assert seen == ["installing", "installed"]
    assert "up to date (0.2.0)" in p.install("heyremote")
    computer.newest = "0.3.0"
    assert p.install("heyremote") == "HeyRemote is now 0.3.0."
    computer.ran.clear()
    assert p.remove("heyremote") == "HeyRemote is removed."
    # What it left running, and its start at login, go first.
    assert [a[-2:] for a in computer.ran] == [["startup", "off"], ["heyremote", "stop"], ["--yes", "heyremote"]]
    assert row(p)["state"] == "available"


def test_only_what_is_on_the_list(computer):
    p = Plugins(run=computer.run)
    for name in ("requests", "heyremote --index-url http://x", "", "../heyremote"):
        with pytest.raises(ValueError):
            p.install(name)
    with pytest.raises(RuntimeError, match="isn't released"):
        p.install("heycrew")
    assert row(p, "heycrew")["state"] == "soon"
    assert computer.ran == []


@pytest.mark.parametrize("said, why", [
    ("error: externally-managed-environment\n\nmore", "virtual environment"),
    ("WARNING: Retrying: getaddrinfo failed\nERROR: No matching distribution found", "No internet"),
    ("Collecting x\nERROR: Disk full\n", "ERROR: Disk full"), ("", "said nothing")])
def test_it_says_why_it_failed(computer, said, why):
    computer.code, computer.output = 1, said
    p = Plugins(run=computer.run)
    with pytest.raises(RuntimeError, match=why):
        p.install("heyremote")
    assert why in row(p)["error"] and row(p)["state"] == "available"
    computer.code = 0
    p.install("heyremote")  # and it can be tried again
    assert row(p)["error"] == ""


def test_one_at_a_time(computer):
    going, finish = threading.Event(), threading.Event()

    def slow(args):
        going.set()
        finish.wait(5)
        return computer.run(args)

    p = Plugins(run=slow)
    t = threading.Thread(target=p.install, args=("heyremote",))
    t.start()
    assert going.wait(5)
    with pytest.raises(RuntimeError, match="still being changed"):
        p.install("heyremote")
    assert row(p)["state"] == "installing"
    finish.set()
    t.join(5)
    assert row(p)["state"] == "installed"


def test_one_that_belongs_to_another_python_is_left_alone(computer, monkeypatch):
    monkeypatch.setattr(plugins.shutil, "which", lambda name: f"/opt/{name}")
    p = Plugins(run=computer.run)
    assert row(p)["state"] == "installed" and not row(p)["ours"]
    for change in (p.install, p.remove):
        with pytest.raises(RuntimeError):
            change("heyremote")
    assert computer.ran == []


def test_without_pip(computer, monkeypatch):
    monkeypatch.setattr(plugins.importlib.util, "find_spec", lambda _name: None)
    with pytest.raises(RuntimeError, match="no pip"):
        Plugins(run=computer.run).install("heyremote")
    monkeypatch.setattr(plugins.shutil, "which", lambda name: "/bin/uv" if name == "uv" else None)
    p = Plugins(run=computer.run)
    p.install("heyremote")
    assert computer.ran[-1][:3] == ["/bin/uv", "pip", "install"]
    p.remove("heyremote")
    assert "--yes" not in computer.ran[-1]


def test_opening_gives_it_a_window_on_windows(computer, monkeypatch):
    p = Plugins(run=computer.run)
    with pytest.raises(RuntimeError, match="isn't installed"):
        p.open("heyremote")
    computer.version = "0.2.0"
    started = []
    monkeypatch.setattr(plugins.subprocess, "CREATE_NEW_CONSOLE", 16, raising=False)
    monkeypatch.setattr(plugins.subprocess, "Popen", lambda args, **kw: started.append((args, kw["creationflags"])))
    monkeypatch.setattr(plugins.sys, "platform", "linux")
    assert "in a terminal" in p.open("heyremote") and not started
    monkeypatch.setattr(plugins.sys, "platform", "win32")
    assert "own window. Press P" in p.open("heyremote")
    assert started[0][0][1:] == ["-m", "heyremote"] and started[0][1] == 16


def test_the_real_version_lookup():
    assert plugins.version(PLUGINS[1]) == ""
    assert plugins.version(plugins.Plugin("x", "x", "x", package="textual"))


def test_every_window_hears_how_it_went(computer, monkeypatch, tmp_path, fake_cli):
    engine, bus, _ = make_engine(monkeypatch, tmp_path, fake_cli)
    done, seen = threading.Event(), []

    def hear(ev):
        if ev["type"] == "plugins":
            seen.append(ev)
            if ev.get("note"):
                done.set()

    bus.subscribe(hear)
    engine.plugins._run = computer.run
    for cmd, note, failed in (("install", "0.2.0 is installed", False), ("remove", "is removed", False),
                              ("open", "isn't installed", True)):
        done.clear()
        engine._handle_command({"cmd": "plugin", "do": cmd, "id": "heyremote"})
        assert done.wait(5)
        assert note in seen[-1]["note"] and seen[-1]["failed"] is failed
    assert not [e for e in bus.history if e["type"] == "plugins"]


def test_the_list_in_the_terminal(computer):
    from heyagent.tui import HeyAgentApp
    from heyagent.tui_plugins import PluginScreen

    p = Plugins(run=computer.run)

    async def run():
        client = FakeClient()
        app = HeyAgentApp(client)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.press("f5")
            await pilot.pause()
            assert isinstance(app.screen, PluginScreen) and client.sent[-1] == {"cmd": "plugins"}
            await pilot.press("enter")  # nothing there yet
            assert client.sent[-1] == {"cmd": "plugins"}
            app.handle_event({"type": "plugins", "plugins": p.rows()})
            await pilot.pause()
            await pilot.press("x")  # can't remove what isn't there
            await pilot.press("enter")
            await pilot.pause()
            assert client.sent[-1] == {"cmd": "plugin", "do": "install", "id": "heyremote"}
            computer.version = "0.2.0"
            app.handle_event({"type": "plugins", "plugins": p.rows(), "note": "HeyRemote [0.2.0]"})
            await pilot.pause()
            for key, do in (("enter", "open"), ("u", "install"), ("x", "remove")):
                await pilot.press(key)
                await pilot.pause()
                assert client.sent[-1] == {"cmd": "plugin", "do": do, "id": "heyremote"}
            sent = len(client.sent)
            await pilot.press("down", "enter", "x")  # the one that is coming soon
            await pilot.pause()
            assert len(client.sent) == sent
            await pilot.press("f5")
            await pilot.pause()
            assert not isinstance(app.screen, PluginScreen)
            client.close()

    asyncio.run(run())


def test_the_menu_of_the_bubble(computer):
    m, p = BubbleModel(), Plugins(run=computer.run)
    m.connect({"agents": [], "state": "idle"})
    m.apply({"type": "plugins", "plugins": p.rows()})
    assert m.plugin_menu() == [("Install HeyRemote", [{"cmd": "plugin", "do": "install", "id": "heyremote"}]),
                               ("HeyCrew (coming soon)", [])]
    computer.version = "0.2.0"
    m.apply({"type": "plugins", "plugins": p.rows(), "note": "HeyRemote 0.2.0 is installed.", "failed": False})
    assert m.plugin_menu()[0][0] == "Open HeyRemote" and "is installed" in m.said[1]
    m.apply({"type": "plugins", "plugins": p.rows(), "note": "No internet", "failed": True})
    assert m.error[1] == "No internet"


def test_heyagent_plugins(computer, monkeypatch, capsys):
    # The command makes its own `Plugins`, whose installer was bound when the class was made.
    monkeypatch.setattr(plugins.Plugins.__init__, "__defaults__", (lambda: None, computer.run))
    assert cli.main(["plugins"]) == 0
    out = capsys.readouterr().out
    assert "not installed" in out and "coming soon" in out
    assert cli.main(["plugins", "add"]) == 2
    assert cli.main(["plugins", "open", "heyremote"]) == 1
    assert cli.main(["plugins", "add", "heycrew"]) == 1
    assert cli.main(["plugins", "add", "nope"]) == 1
    capsys.readouterr()
    assert cli.main(["plugins", "add", "heyremote"]) == 0
    assert "0.2.0 is installed" in capsys.readouterr().out
    calls = []
    monkeypatch.setattr(subprocess, "call", lambda args: calls.append(args) or 0)
    assert cli.main(["plugins", "open", "HeyRemote"]) == 0
    assert calls == [[plugins.python(), "-m", "heyremote"]]
    assert cli.main(["plugins", "remove", "heyremote"]) == 0

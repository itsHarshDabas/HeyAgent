import sys
import time
from types import SimpleNamespace

import pytest

from heyagent import config as config_mod
from heyagent import tray, web
from heyagent.events import EventBus


class FakeEngine:
    def __init__(self):
        self.agents = {"claude": SimpleNamespace(label="Claude Code")}
        self.commands = []

    def command(self, cmd):
        self.commands.append(cmd)


class FakeIcon:
    def __init__(self, tip, menu):
        self.tips, self.notes, self.closed = [], [], False
        self.tip = tip

    def start(self):
        pass

    def refresh(self):
        self.tips.append(self.tip())

    def notify(self, text, title="HeyAgent"):
        self.notes.append(text if title == "HeyAgent" else f"{title}: {text}")

    def close(self):
        self.closed = True


def until(check, timeout=10.0):
    end = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < end, "took too long"
        time.sleep(0.02)


@pytest.fixture
def shown(monkeypatch):
    monkeypatch.setattr(tray, "_WindowsIcon", FakeIcon)
    t = tray.Tray(EventBus(), FakeEngine())
    t.start()
    yield t
    t.close()


def pick(t, label):
    next(item for item in t.menu() if item and item[0] == label)[1]()


def test_the_icon_says_what_is_going_on(shown):
    for state, agent, muted in (("thinking", "claude", False), ("approval", "claude", False),
                                ("listening", "claude", True), ("idle", None, False)):
        shown.bus.emit("state", state=state, agent=agent, selected="claude", muted=muted)
    assert shown.icon.tips == ["HeyAgent: Claude Code is thinking", "HeyAgent needs your OK",
                               "HeyAgent: microphone muted", "HeyAgent is running"]


def test_mute_and_stop_from_the_menu(shown):
    pick(shown, "Mute microphone")
    shown.bus.emit("state", state="idle", agent=None, muted=True)
    assert next(i for i in shown.menu() if i and i[0] == "Mute microphone")[2]
    pick(shown, "Mute microphone")
    pick(shown, "Stop HeyAgent")
    assert shown.engine.commands == [{"cmd": "mute", "value": True}, {"cmd": "mute", "value": False},
                                     {"cmd": "shutdown"}]


def test_a_problem_is_shown_as_a_notification(shown, monkeypatch):
    def fail():
        raise RuntimeError("no page")

    monkeypatch.setattr(web, "sign_in_link", fail)
    pick(shown, "Open in browser")
    until(lambda: shown.icon.notes)
    assert shown.icon.notes == ["no page"]


def test_notices_are_notifications_and_whatsapp_can_be_stopped(shown):
    shown.bus.emit("notice", id=1, kind="urgent", title="Ana needs you now", text="call me")
    assert shown.icon.notes == ["Ana needs you now: call me"]
    names = lambda: [i[0] for i in shown.menu() if i]  # noqa: E731
    assert "Stop WhatsApp replies" not in names()
    shown.engine.whatsapp = SimpleNamespace(settings={"on": True})
    pick(shown, "Stop WhatsApp replies")
    assert shown.engine.commands == [{"cmd": "whatsapp", "do": "off"}]


def test_the_bubbles_own_reason_is_shown(shown, monkeypatch):
    monkeypatch.setattr("heyagent.bubble.available", lambda: False)
    failed = SimpleNamespace(returncode=1, stderr="Traceback\n  x\nRuntimeError: The bubble needs Qt.\n")
    monkeypatch.setattr(tray.subprocess, "run", lambda *a, **k: failed)
    with pytest.raises(RuntimeError, match="^The bubble needs Qt.$"):
        shown.toggle_bubble()


def test_open_heyagent_keeps_the_config_file(monkeypatch, tmp_path):
    started = []
    monkeypatch.setattr(tray.subprocess, "Popen", lambda args, **k: started.append(args))
    tray.Tray(EventBus(), FakeEngine(), str(tmp_path / "my.toml")).open_terminal()
    assert started[0][1:] == ["-m", "heyagent", "--config", str((tmp_path / "my.toml").resolve()), "tui"]


def test_no_page_no_browser_item():
    labels = [i[0] for i in tray.Tray(EventBus(), FakeEngine(), has_web=False).menu() if i]
    assert "Open in browser" not in labels and "Open HeyAgent" in labels


def test_only_on_windows_and_only_if_wanted(monkeypatch):
    monkeypatch.setattr(tray, "_WindowsIcon", FakeIcon)
    cfg = config_mod.load()
    monkeypatch.setattr(tray.sys, "platform", "linux")
    assert tray.serve(cfg, EventBus(), FakeEngine()) is None
    monkeypatch.setattr(tray.sys, "platform", "win32")
    assert tray.serve(cfg, EventBus(), FakeEngine()) is not None
    cfg["tray"]["enabled"] = False
    assert tray.serve(cfg, EventBus(), FakeEngine()) is None


def test_heyagent_runs_on_without_the_icon(monkeypatch):
    class Broken(FakeIcon):
        def start(self):
            raise OSError("no desktop")

    monkeypatch.setattr(tray, "_WindowsIcon", Broken)
    monkeypatch.setattr(tray.sys, "platform", "win32")
    bus = EventBus()
    assert tray.serve(config_mod.load(), bus, FakeEngine()) is None
    assert "no desktop" in bus.history[-1]["message"]


@pytest.mark.skipif(sys.platform != "win32", reason="the real thing, on real Windows")
def test_the_real_icon_opens_a_menu_and_goes_away():
    engine = FakeEngine()
    t = tray.serve(config_mod.load(), EventBus(), engine)
    assert t is not None
    icon = t.icon
    hwnd, post = icon.hwnd, icon._user32.PostMessageW
    try:
        t.bus.emit("state", state="thinking", agent="claude", muted=False)
        for _ in range(2):  # the menu has to open a second time as well
            before = len(engine.commands)
            post(hwnd, tray.WM_ICON, 0, tray.WM_RBUTTONUP)
            time.sleep(0.5)
            post(hwnd, 0x0100, 0x26, 0)  # arrow up: the last item
            post(hwnd, 0x0100, 0x0D, 0)  # enter
            until(lambda: len(engine.commands) > before)
        assert engine.commands == [{"cmd": "shutdown"}] * 2
    finally:
        t.close()
    assert not icon._thread.is_alive() and icon.hwnd is None

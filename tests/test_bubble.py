import threading
import time

import pytest

from heyagent.bubble import hotkey
from heyagent.bubble.icons import ICONS, svg
from heyagent.bubble.model import AMBER, BubbleModel, TYPE_ICONS

AGENTS = [
    {"name": "claude", "label": "Claude Code", "type": "claude-code"},
    {"name": "codex", "label": "Codex", "type": "codex"},
    {"name": "gemini", "label": "Gemini", "type": "gemini"},
]


def model(**hello):
    m = BubbleModel()
    m.connect({"agents": AGENTS, "selected": "claude", "state": "idle", **hello})
    return m


def test_offline_until_connected():
    m = BubbleModel()
    assert m.effective_state == "offline"
    assert m.click() == []
    m.connect({"agents": AGENTS, "selected": "codex", "state": "idle"})
    assert m.effective_state == "idle"
    assert m.color() == "#10b981" and m.icon() == "codex"


def test_cycle_selects_next_and_wraps():
    m = model()
    assert m.cycle(1) == [{"cmd": "select", "agent": "codex"}]
    assert m.cycle(1) == [{"cmd": "select", "agent": "gemini"}]
    assert m.cycle(1) == [{"cmd": "select", "agent": "claude"}]
    assert m.cycle(-1) == [{"cmd": "select", "agent": "gemini"}]
    assert m.strip_visible()


def test_cycle_in_a_call_moves_the_call():
    m = model(state="listening", active="claude")
    cmds = m.cycle(1)
    assert cmds == [{"cmd": "select", "agent": "codex"}, {"cmd": "talk", "agent": "codex"}]
    assert m.focus == "codex"


def test_cycle_with_one_agent_does_nothing():
    m = BubbleModel()
    m.connect({"agents": AGENTS[:1], "selected": "claude"})
    assert m.cycle(1) == []
    assert not m.strip_visible()


def test_states_from_events():
    m = model()
    m.apply({"type": "state", "state": "listening", "agent": "gemini", "selected": "gemini"})
    assert m.effective_state == "listening" and m.color() == "#4f8df7"
    m.apply({"type": "user_speaking"})
    assert m.effective_state == "hearing"
    m.apply({"type": "state", "state": "speaking", "agent": "gemini"})
    assert not m.expanded  # nothing to read yet
    m.apply({"type": "speaking", "text": "All done."})
    assert m.expanded and m.pill_text() == ("GEMINI · SPEAKING", "All done.")
    assert m.click() == [{"cmd": "stop"}]
    m.apply({"type": "state", "state": "idle", "agent": None})
    assert not m.expanded and m.caption == ""
    assert m.click() == [{"cmd": "talk", "agent": "gemini"}]


def test_approval_turns_amber_and_clears():
    m = model()
    m.apply({"type": "approval", "id": "a1", "agent": "claude", "label": "Claude Code", "summary": "Run: npm test"})
    assert m.effective_state == "approval" and m.display_color == AMBER and m.expanded
    title, line = m.pill_text()
    assert title == "CLAUDE CODE WANTS TO" and line.endswith("npm test?")
    m.apply({"type": "approval_result", "id": "a1", "decision": "allow"})
    assert m.effective_state == "idle"


def test_pending_approval_in_hello_and_replays_ignored():
    m = model(approval={"id": "x", "agent": "claude", "summary": "Edit a.py"})
    assert m.effective_state == "approval"
    m2 = model()
    m2.apply({"type": "approval", "id": "old", "replay": True})
    assert m2.approval is None
    m2.apply({"type": "state", "state": "thinking", "agent": "codex", "replay": True})
    assert m2.effective_state == "thinking" and not m2.strip_visible()


def test_muted_and_disconnect():
    m = model(muted=True)
    assert m.effective_state == "muted"
    m.disconnect()
    assert m.effective_state == "offline"


def test_switch_from_another_app_shows_strip():
    m = model()
    m.apply({"type": "state", "state": "idle", "agent": None, "selected": "codex"})
    assert m.strip_visible(time.monotonic())
    assert not m.strip_visible(time.monotonic() + 10)


@pytest.mark.parametrize("combo,mods,key", [
    ("ctrl+alt+h", {"ctrl", "alt"}, "h"),
    ("Ctrl + Alt + Shift + H", {"ctrl", "alt", "shift"}, "h"),
    ("cmd+option+space", {"win", "alt"}, "space"),
])
def test_parse_hotkeys(combo, mods, key):
    assert hotkey.parse(combo) == (frozenset(mods), key)


@pytest.mark.parametrize("bad", ["h", "ctrl+alt", "ctrl+a+b", ""])
def test_parse_rejects_bad_combos(bad):
    with pytest.raises(ValueError):
        hotkey.parse(bad)


def test_windows_and_pynput_codes():
    mods, key = hotkey.parse("ctrl+alt+shift+h")
    assert hotkey.windows_vk(key) == 0x48
    assert hotkey.windows_mods(mods) == 0x4000 | 0x1 | 0x2 | 0x4
    assert hotkey.windows_vk("f9") == 0x78 and hotkey.windows_vk("space") == 0x20
    assert hotkey.pretty("alt+ctrl+h") == "Ctrl + Alt + H"


def test_every_agent_type_has_an_svg_icon():
    for name in set(TYPE_ICONS.values()):
        assert name in ICONS
        data = svg(name, "#ffffff").decode()
        assert data.startswith("<svg") and "{ink}" not in data and "#ffffff" in data


@pytest.fixture
def window(tmp_path, monkeypatch):
    """The real window, drawn off screen, without a daemon. `sent` collects what it would tell the daemon."""
    pytest.importorskip("PySide6.QtSvg")
    monkeypatch.setenv("HEYAGENT_HOME", str(tmp_path))
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    try:
        from PySide6.QtWidgets import QApplication
    except ImportError as e:  # Qt installed but its system libraries aren't
        pytest.skip(str(e))
    from PySide6.QtCore import QPointF

    from heyagent import config
    from heyagent.bubble import window as w

    class Link:
        def __init__(self, _bridge):
            self.sent = []

        def send(self, cmds):
            self.sent += cmds

        def close(self):
            pass

    monkeypatch.setattr(w, "DaemonLink", Link)
    monkeypatch.setattr(w.hk.GlobalHotkeys, "start", lambda self: None)
    app = QApplication.instance() or QApplication([])
    b = w.Bubble(config.load())
    b._ask_mouse = False  # the tests move the mouse
    b.model.connect({"agents": AGENTS, "selected": "claude", "state": "idle"})
    b.sent = b.link.sent

    def run(seconds=1.0):
        for _ in range(int(seconds * 20)):  # pretend frames are 50 ms apart, so animations settle
            b._last -= 0.05
            b._tick()
        assert not b.grab().isNull()

    def click(at):
        b._mouse = QPointF(at)
        b._click()

    b.run, b.click = run, click
    yield b
    b.close()
    app.processEvents()


def test_bubble_window_renders_every_state(window):
    b = window
    for ev in ({"type": "state", "state": "listening", "agent": "claude"},
               {"type": "user_speaking"}, {"type": "user_quiet", "transcribing": True},
               {"type": "transcript", "role": "user", "agent": "claude", "text": "fix it"},
               {"type": "state", "state": "thinking", "agent": "claude"},
               {"type": "activity", "agent": "claude", "text": "Running npm test"},
               {"type": "state", "state": "speaking", "agent": "claude"},
               {"type": "speaking", "text": "hello " * 60, "seconds": 5},
               {"type": "level", "value": 0.0, "voice": 0.1},
               {"type": "error", "message": "x" * 300}):
        b.model.apply(ev)
        b.run(0.5)
    b.model.disconnect()
    b.run()
    assert b._page is None and b._expand == 0


def test_a_question_can_be_answered_with_the_mouse(window):
    from PySide6.QtCore import QPointF

    b = window
    ask = {"type": "approval", "id": "1", "agent": "claude", "summary": "Edit a.py"}
    b.model.apply(ask)
    b.run()
    assert not b._buttons  # it only just appeared: a click on its way to something else is no answer
    b.model.approval_at -= 1
    b.run(0.1)
    assert list(b._buttons) == ["allow", "always", "deny"]
    for key in list(b._buttons):
        b.click(b._buttons[key].center())
    assert [c["decision"] for c in b.sent] == ["allow", "always", "deny"] and b.sent[0]["id"] == "1"
    b.sent.clear()
    b.click(b._pill_at.topLeft() + QPointF(40, 30))  # next to the buttons: nothing happens
    assert b.sent == []
    b.model.apply({**ask, "id": "2", "once": True})
    b.model.approval_at -= 1
    b.run(0.1)
    assert list(b._buttons) == ["allow", "deny"]


def test_resting_the_mouse_on_the_bubble_opens_its_controls(window):
    b = window
    b.run(0.2)
    assert b._page is None
    b._mouse, b._moved_at = b._row, time.monotonic()
    b._on_since = time.monotonic() - 1
    b.run()
    assert b._hover and b._page.pill.kind == "hover" and list(b._buttons) == ["mute"]
    assert "Hey Claude" in b._page.pill.text
    b.click(b._buttons["mute"].center())
    b.click(b._agents_at["gemini"].center())
    assert b.sent == [{"cmd": "mute", "value": True}, {"cmd": "select", "agent": "gemini"}]
    b._mouse, b._off_since = None, time.monotonic() - 1
    b.model.switched_at = 0
    b.run()
    b._off_since = time.monotonic() - 1
    b.run()
    assert not b._hover and b._page is None and not b._agents_at


def test_only_the_bubble_can_be_clicked_not_the_glow_around_it(window):
    b = window
    b.run(0.2)
    from PySide6.QtCore import QPointF

    b.click(QPointF(4, 4))
    assert b.sent == []
    b.click(b._row)
    assert b.sent == [{"cmd": "talk", "agent": "claude"}]


def test_long_captions_follow_the_voice(window):
    b = window
    text = "The export button fails because the link is removed too early. " * 4
    b.model.apply({"type": "state", "state": "speaking", "agent": "claude"})
    b.model.apply({"type": "speaking", "text": text, "seconds": 20})
    b.run(0.4)
    page = b._page
    assert len(page.lines) > 3 and " ".join(page.lines) == text.strip()  # nothing is cut off
    assert b._scroll < 0.1  # starts at the beginning
    b.model.spoken_at -= 30
    b.run(3)
    assert b._scroll > len(page.lines) - 2.2


def test_the_bubble_opens_inside_the_screen(window):
    b = window
    geo = b._screen()
    from PySide6.QtCore import QPoint

    b.model.apply({"type": "error", "message": "Something long enough to need a wide bubble with two lines of text."})
    for x, y in ((geo.left() + 20, geo.top() + 10), (geo.right() - 20, geo.bottom() - 70)):
        b._anchor = QPoint(x, y)
        b._keep_on_screen()
        b.run(1.5)
        at = b._pill_at.translated(b.pos())
        assert geo.left() <= at.left() and at.right() <= geo.right() + 1
        assert geo.top() <= at.top() and at.bottom() <= geo.bottom() + 1


def test_a_touchpad_does_not_race_through_the_agents(window):
    from types import SimpleNamespace

    from PySide6.QtCore import QPoint

    for _ in range(12):
        window.wheelEvent(SimpleNamespace(angleDelta=lambda: QPoint(0, -15)))
    assert window.sent == [{"cmd": "select", "agent": "codex"}]


def test_the_bubble_can_start_heyagent(window):
    done = threading.Event()

    def start():
        done.set()
        raise RuntimeError("port is taken")

    window._start = start
    window.model.disconnect()
    window.run(0.2)
    window.click(window._row)
    assert done.wait(5)
    from PySide6.QtWidgets import QApplication

    end = time.monotonic() + 5
    while not window.model.error[1] and time.monotonic() < end:
        QApplication.processEvents()
    assert window.model.pill().text == "port is taken"


def test_only_one_bubble_at_a_time(window):
    from heyagent import bubble

    assert not bubble.is_open()
    lock = bubble._lock()
    assert lock.tryLock(0)
    assert bubble.is_open()
    lock.unlock()
    assert not bubble.is_open()


def test_lines_are_wrapped_and_long_words_cut(window):
    from PySide6.QtGui import QFontMetrics

    from heyagent.bubble.window import wrap

    fm = QFontMetrics(window.text_font)
    lines = wrap("run " + "a/very/long/path" * 10 + " now", fm, 200)
    assert all(fm.horizontalAdvance(line) <= 200 for line in lines)
    assert "".join(lines).replace(" ", "") == "run" + "a/very/long/path" * 10 + "now"
    assert wrap("", fm, 200) == [""]


def test_muting_does_not_hide_a_working_agent():
    m = model(state="thinking", active="claude", muted=True)
    assert m.effective_state == "thinking"
    m.apply({"type": "state", "state": "idle", "agent": None, "muted": True})
    assert m.effective_state == "muted"
    assert m.click() == [{"cmd": "mute", "value": False}, {"cmd": "talk", "agent": "claude"}]


def test_errors_open_the_bubble_and_can_be_closed():
    m = model(state="thinking", active="codex")
    m.apply({"type": "error", "agent": "codex", "message": "Codex isn't signed in."})
    pill = m.pill()
    assert (pill.kind, pill.title, pill.text) == ("error", "CODEX HAD A PROBLEM", "Codex isn't signed in.")
    assert m.pill(now=time.monotonic() + 60) is None
    assert m.press("dismiss") == [] and m.pill() is None


def test_shows_what_you_said_and_what_the_agent_does():
    m = model(state="listening", active="claude")
    m.apply({"type": "transcript", "role": "user", "agent": "claude", "text": "run the tests"})
    assert (m.pill().title, m.pill().text) == ("YOU", "run the tests")
    m.apply({"type": "state", "state": "thinking", "agent": "claude"})
    m.apply({"type": "activity", "agent": "claude", "text": "Running npm test"})
    later = time.monotonic() + 3
    assert m.pill(now=later).title == "CLAUDE CODE · WORKING" and m.pill(now=later).text == "Running npm test"
    assert m.pill(now=later + 9) is None  # long work doesn't cover the screen...
    assert m.pill(hover=True, now=later + 9).text == "Running npm test"  # ...but it is there when you look
    assert m.pill(hover=True).buttons == ("mute", "stop")
    assert m.press("stop") == [{"cmd": "stop", "cancel": True}]
    m.apply({"type": "transcript", "role": "user", "agent": "claude", "text": "and lint", "queued": True})
    assert m.pill().title == "YOU · WAITING FOR CLAUDE CODE"


def test_the_caption_knows_how_far_the_voice_is():
    m = model(state="speaking", active="claude")
    m.apply({"type": "speaking", "text": "All done.", "seconds": 2})
    assert m.spoken(m.spoken_at + 1) == pytest.approx(0.5) and m.spoken(m.spoken_at + 9) == 1
    m.apply({"type": "speaking", "text": "No timing."})
    assert m.spoken() == 1


def test_an_unclear_answer_is_shown_in_the_question():
    m = model()
    m.apply({"type": "approval", "id": "1", "agent": "claude", "summary": "Edit a.py", "expires": time.time() + 30})
    assert 29 < m.time_left() <= 30
    m.apply({"type": "transcript", "role": "user", "agent": "claude", "text": "maybe"})
    assert m.approval_heard == "maybe" and m.pill().kind == "approval"


def test_nothing_stale_is_left_after_a_reconnect():
    m = model(state="speaking", active="claude")
    m.apply({"type": "speaking", "text": "half an answer", "seconds": 60})
    m.disconnect()
    m.connect({"agents": AGENTS, "selected": "claude", "state": "speaking", "active": "claude"})
    assert m.caption == "" and m.pill() is None


def test_shows_hearing_while_sleeping_until_wake_check_ends():
    m = model()
    m.apply({"type": "user_speaking", "agent": None})
    assert m.effective_state == "hearing"
    m.apply({"type": "ignored", "text": "hello there"})
    assert m.effective_state == "idle"
    m.apply({"type": "user_speaking", "agent": None})
    m.hearing_at -= 60  # no end of speech ever came
    assert m.effective_state == "idle"


def test_barge_in_clears_caption_and_shows_hearing():
    m = model(state="speaking", active="claude")
    m.apply({"type": "speaking", "text": "a long answer"})
    m.apply({"type": "barge_in", "agent": "claude"})
    assert m.caption == "" and not m.expanded
    m.apply({"type": "state", "state": "listening", "agent": "claude"})
    assert m.effective_state == "hearing"


# ------------------------------------------------------------------ 1.1.0: round again, and fixes


def test_the_combo_with_shift_does_not_also_fire_the_one_without():
    fired = []
    m = hotkey.ComboMatcher({hotkey.parse("ctrl+alt+h"): lambda: fired.append("next"),
                             hotkey.parse("ctrl+alt+shift+h"): lambda: fired.append("previous"),
                             hotkey.parse("ctrl+pageup"): lambda: fired.append("up")})
    for held in (["ctrl", "alt"], ["ctrl", "alt", "shift"]):
        for name in [*held, "h", "h", "h"]:  # keeping it down repeats the key, but fires once
            m.press(name)
        for name in ["h", *held]:
            m.release(name)
    m.press("h")
    m.release("h")
    m.press("ctrl")
    m.press("page_up")
    assert fired == ["next", "previous", "up"]


def test_switching_agents_does_nothing_while_heyagent_is_off(window):
    m = model()
    m.disconnect()
    assert m.cycle(1) == [] and m.pick("codex") == [] and m.focus == "claude"
    window.model.switched_at = time.monotonic()
    assert window._strip_wanted()
    window.model.disconnect()
    assert not window._strip_wanted()


def test_a_place_at_the_very_top_is_remembered(window):
    from PySide6.QtCore import QPoint

    geo = window._screen()
    window._anchor = QPoint(geo.left() + 200, geo.top() - 50)  # dragged all the way up
    window._keep_on_screen()
    assert window._anchor.y() < geo.top()
    window._save_anchor()
    assert window._load_anchor() == window._anchor
    window._anchor = QPoint(geo.right() + 900, geo.top() + 10)  # on a monitor that is gone
    window._save_anchor()
    assert window._load_anchor() == QPoint(geo.center().x(), geo.top() + 10)


def test_a_drag_that_ends_out_of_sight_is_over(window):
    from types import SimpleNamespace

    from PySide6.QtCore import QPointF, Qt

    b = window
    b._press, b._dragging = b._anchor, True
    b.mouseMoveEvent(SimpleNamespace(position=lambda: QPointF(b._row), globalPosition=lambda: QPointF(0, 0),
                                     buttons=lambda: Qt.MouseButton.NoButton))
    assert b._press is None and not b._dragging


def test_clicks_around_the_bubble_go_to_the_app_below(window, monkeypatch):
    from PySide6.QtCore import QPointF

    from heyagent.bubble import window as w

    b, calls = window, []
    monkeypatch.setattr(w, "pass_clicks", lambda _widget, through: calls.append(through))
    b._can_pass_clicks = True
    b.show()
    b._mouse = QPointF(4, 4)  # in the window, but only next to the bubble
    b.run(0.2)
    b._mouse = QPointF(b._row)
    b.run(0.2)
    b._press, b._mouse = b._anchor, QPointF(4, 4)  # in the middle of a drag the bubble keeps the mouse
    b.run(0.2)
    assert calls == [True, False]


def test_the_bubble_keeps_coming_back_on_top_but_not_over_its_menu(window, monkeypatch):
    from heyagent.bubble import window as w

    b, raised = window, []
    monkeypatch.setattr(w, "stay_on_top", raised.append)
    monkeypatch.setattr(w, "ON_TOP_S", -1)  # every frame
    b.show()
    b.run(0.3)
    assert len(raised) >= 2 and raised[0] is b
    b._menu_open, raised[:] = True, []
    b.run(0.2)
    assert not raised


def test_a_step_is_titled_with_the_agent_that_takes_it():
    m = model(state="thinking", active="claude")
    m.apply({"type": "activity", "agent": "codex", "text": "Reading a.py"})
    assert m.pill().title == "CODEX · WORKING"


def _bubble_process(tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtSvg")
    import subprocess

    from heyagent import bubble

    monkeypatch.setenv("HEYAGENT_HOME", str(tmp_path))
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    started = []
    start = bubble.start_detached
    monkeypatch.setattr(bubble, "start_detached", lambda cfg_path=None: started.append(start(cfg_path)) or started[-1])
    return bubble, started, subprocess


def test_toggle_opens_and_closes_a_real_bubble(tmp_path, monkeypatch):
    bubble, started, _ = _bubble_process(tmp_path, monkeypatch)
    try:
        assert bubble.toggle() is True
        assert bubble.is_open()
        assert bubble.toggle() is False
        assert started[0].wait(5) == 0 and not bubble.is_open()
        assert bubble.toggle() is True  # and nothing left over closes the next one
        time.sleep(0.6)
        assert bubble.is_open() and len(started) == 2
        assert bubble.toggle() is False
    finally:
        for proc in started:
            proc.kill()
            proc.wait()


def test_toggle_says_why_no_bubble_opened(tmp_path, monkeypatch):
    bubble, started, _ = _bubble_process(tmp_path, monkeypatch)
    monkeypatch.setenv("QT_QPA_PLATFORM", "no-such-screen")
    with pytest.raises(RuntimeError, match="didn't open. "):
        bubble.toggle()
    monkeypatch.setattr(bubble, "available", lambda: False)
    with pytest.raises(RuntimeError, match="pip install -U hey-agent"):
        bubble.toggle()


def test_looking_does_not_get_in_the_way_of_a_bubble_that_starts(tmp_path, monkeypatch):
    bubble, _, _ = _bubble_process(tmp_path, monkeypatch)
    monkeypatch.setattr(bubble, "_lock", lambda: pytest.fail("took the lock"))
    assert not bubble.is_open()


def test_a_bubble_that_just_opened_does_not_miss_the_request_to_close(tmp_path, monkeypatch):
    bubble, _, _ = _bubble_process(tmp_path, monkeypatch)
    looks = []

    def is_open():
        looks.append(bubble.close_requested())
        bubble._close_file().unlink()  # what a bubble does when it opens
        return len(looks) < 3

    monkeypatch.setattr(bubble, "is_open", is_open)
    assert bubble.close() and looks == [True] * 3 and not bubble.close_requested()


def test_it_says_what_the_system_lacks(tmp_path, monkeypatch):
    import builtins

    from heyagent import bubble

    real = builtins.__import__

    def broken(name, *a, **kw):
        if name.startswith("PySide6"):
            raise ImportError("libEGL.so.1: cannot open shared object file")
        return real(name, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", broken)
    assert "libEGL.so.1" in bubble.missing() and not bubble.available()


def test_closing_the_window_ends_the_bubble(tmp_path, monkeypatch):
    """It used to live on without a window, and then no new bubble could be opened."""
    _bubble, _, subprocess = _bubble_process(tmp_path, monkeypatch)
    import sys

    code = ("from PySide6.QtCore import QTimer\nfrom PySide6.QtWidgets import QApplication\n"
            "from heyagent import bubble, config\napp = QApplication([])\n"
            "QTimer.singleShot(300, lambda: app.topLevelWidgets()[0].close())\n"
            "raise SystemExit(bubble.run(config.load()))")
    assert subprocess.run([sys.executable, "-c", code], timeout=20).returncode == 0

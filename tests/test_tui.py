import asyncio
import queue
import time

from heyagent.stage import Stage
from heyagent.tui import ApprovalScreen, Choice, HelpScreen, HeyAgentApp, VoiceScreen
from heyagent.tui_widgets import AgentRow, AgentTab, ChatRow, ChatView, Key, Steps, TeamNote


class FakeClient:
    def __init__(self):
        self.sent = []
        self.q = queue.Queue()
        self.hello = {
            "type": "hello", "state": "idle", "selected": "claude", "active": None, "muted": False, "tts": "kokoro",
            "voices": {"af_heart": "warm", "bm_george": "butler"},
            "agents": [
                {"name": "claude", "label": "Claude Code", "type": "claude-code", "wake_words": ["claude"],
                 "voice": "af_heart", "session": {}, "available": True, "detail": "ok"},
                {"name": "codex", "label": "Codex", "type": "codex", "wake_words": ["codex"],
                 "voice": "am_michael", "session": {"turns": 3}, "available": False, "detail": "missing"},
            ],
        }

    def send(self, obj):
        self.sent.append(obj)

    def events(self):
        while True:
            ev = self.q.get()
            if ev is None:
                return
            yield ev

    def close(self):
        self.q.put(None)


def test_tui_typing_events_and_voice_picker():
    async def run():
        client = FakeClient()
        app = HeyAgentApp(client)
        async with app.run_test() as pilot:
            await pilot.press(*"hello")
            await pilot.press("enter")
            assert client.sent[-1] == {"cmd": "text", "agent": "claude", "text": "hello"}
            app.handle_event({"type": "state", "state": "speaking", "agent": "claude", "selected": "claude"})
            app.handle_event({"type": "transcript", "role": "agent", "agent": "claude", "text": "Hi!", "seconds": 1.2})
            app.handle_event({"type": "level", "value": 0.04, "noise": 0.001})
            await pilot.press("ctrl+t")
            assert client.sent[-1] == {"cmd": "talk", "agent": "claude"}
            await pilot.press("ctrl+o")
            await pilot.pause()
            assert isinstance(app.screen, VoiceScreen)
            await pilot.press("down", "s")
            await pilot.pause()
            assert client.sent[-1] == {"cmd": "set_voice", "agent": "claude", "voice": "bm_george"}
            client.close()

    asyncio.run(run())


def test_tui_approval_card_and_activity():
    async def run():
        client = FakeClient()
        app = HeyAgentApp(client)
        async with app.run_test() as pilot:
            app.handle_event({"type": "state", "state": "thinking", "agent": "claude", "selected": "claude"})
            app.handle_event({"type": "activity", "agent": "claude", "text": "Running npm test"})
            assert app.activity == "Running npm test"
            app.handle_event({"type": "approval", "id": "r1", "agent": "claude", "label": "Claude Code",
                              "tool": "Bash", "summary": "Running npm install", "detail": "npm install"})
            await pilot.pause()
            assert isinstance(app.screen, ApprovalScreen)
            await pilot.press("y")
            await pilot.pause()
            assert client.sent[-1] == {"cmd": "approval_decide", "id": "r1", "decision": "allow"}
            assert not isinstance(app.screen, ApprovalScreen)
            # A voice answer closes the card too
            app.handle_event({"type": "approval", "id": "r2", "agent": "claude", "label": "Claude Code",
                              "tool": "Write", "summary": "Writing a.py", "detail": "/x/a.py"})
            await pilot.pause()
            app.handle_event({"type": "approval_result", "id": "r2", "decision": "deny"})
            await pilot.pause()
            assert not isinstance(app.screen, ApprovalScreen)
            client.close()

    asyncio.run(run())


# ------------------------------------------------------------------ 1.1.0


def with_app(check, size=(120, 30), **kw):
    """Run `check(app, pilot, client)` against the UI with a fake daemon."""

    async def run():
        client = FakeClient()
        app = HeyAgentApp(client, **kw)
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            await check(app, pilot, client)
            app._leaving = True
            client.close()

    asyncio.run(run())


def state(name, agent="claude", **kw):
    return {"type": "state", "state": name, "agent": agent, "selected": agent or "claude", **kw}


APPROVAL = {"type": "approval", "id": "r1", "agent": "claude", "label": "Claude Code", "tool": "Bash",
            "summary": "Running rm -r build", "detail": "rm -r build", "expires": time.time() + 60}


def test_everything_fits_from_small_to_large_windows():
    async def check(app, pilot, client):
        for width, height in ((80, 24), (100, 28), (120, 30), (160, 50), (200, 60), (60, 20)):
            await pilot.resize_terminal(width, height)
            await pilot.pause()
            for name in ("#viz", "#stage-label", "#log", "#input", "KeyBar"):
                r = app.query_one(name).region
                assert r.width and r.height and r.right <= width and r.bottom <= height, (width, height, name, r)
            assert app.query_one("#log").region.height >= (3 if height < 24 else 5), (width, height)
            # Agents are always reachable: as a list, or as tabs when the window is narrow.
            assert app.query_one("#side").display != app.query_one("#tabs").display
            for _ in range(40):  # the keys are chosen for the new width, then laid out
                shown = [k for k in app.query(Key) if k.display]
                if all(k.region.right <= width for k in shown):
                    break
                await pilot.pause(0.05)
            assert shown and all(k.region.right <= width for k in shown), width

    with_app(check)


def test_hang_up_and_stop_keys_work_while_the_message_box_has_the_focus():
    async def check(app, pilot, client):
        await pilot.press("ctrl+e")
        assert not client.sent  # no call: it only moves the cursor
        app.handle_event(state("listening"))
        await pilot.press("ctrl+e")
        assert client.sent[-1] == {"cmd": "hangup"}
        await pilot.press("ctrl+x")
        assert client.sent[-1] == {"cmd": "hangup"}  # asks first
        await pilot.press("ctrl+x")
        assert client.sent[-1] == {"cmd": "shutdown"}

    with_app(check)


def test_escape_stops_the_work_or_just_the_voice():
    async def check(app, pilot, client):
        app.handle_event(state("thinking"))
        await pilot.press("escape")
        assert client.sent[-1] == {"cmd": "stop", "cancel": True}
        app.handle_event(state("speaking"))
        await pilot.press("escape")
        assert client.sent[-1] == {"cmd": "stop"}

    with_app(check)


def test_a_question_that_pops_up_while_typing_is_not_answered_by_accident():
    async def check(app, pilot, client):
        await pilot.press(*"ma")
        app.handle_event(APPROVAL)
        await pilot.pause()
        assert isinstance(app.screen, ApprovalScreen)
        await pilot.press(*"yb")
        assert not client.sent and app.approval is not None
        assert app.screen_stack[0].query_one("#input").value == "mayb"  # nothing typed is lost
        app.approval.armed_at = 0  # a pause
        await pilot.press("y")
        await pilot.pause()
        assert client.sent == [{"cmd": "approval_decide", "id": "r1", "decision": "allow"}]
        assert app.query_one("#input").value == "mayb"
        await pilot.press("enter")  # a sent message is done, so the next question listens at once
        app.handle_event({**APPROVAL, "id": "r2"})
        await pilot.pause()
        await pilot.press("n")
        assert client.sent[-1] == {"cmd": "approval_decide", "id": "r2", "decision": "deny"}

    with_app(check)


def test_approval_buttons_can_be_clicked():
    async def check(app, pilot, client):
        app.handle_event(APPROVAL)
        await pilot.pause()
        buttons = {b.decision: b for b in app.screen.query(Choice)}
        assert set(buttons) == {"allow", "always", "deny"}
        await pilot.click(buttons["always"])
        await pilot.pause()
        assert client.sent[-1]["decision"] == "always"
        app.handle_event({**APPROVAL, "id": "r2", "once": True})
        await pilot.pause()
        assert {b.decision for b in app.screen.query(Choice)} == {"allow", "deny"}

    with_app(check)


def test_the_conversation_shows_steps_streamed_text_and_queued_messages():
    async def check(app, pilot, client):
        chat = app.query_one("#log", ChatView)
        app.handle_event({"type": "transcript", "role": "user", "agent": "claude", "text": "fix it"})
        app.handle_event(state("thinking"))
        for step in ("Running npm test", "Editing a.ts"):
            app.handle_event({"type": "activity", "agent": "claude", "text": step})
        app.handle_event({"type": "partial", "agent": "claude", "text": "On it."})
        app.handle_event({"type": "partial", "agent": "claude", "text": "Done now"})
        await pilot.pause()
        assert chat.reply.text == "On it. Done now" and chat.steps.steps == ["Running npm test", "Editing a.ts"]
        app.handle_event({"type": "transcript", "role": "user", "agent": "codex", "text": "you next", "queued": True})
        await pilot.pause()
        waiting = chat.waiting[0]
        assert "waits" in waiting.note
        app.handle_event({"type": "dequeued", "agent": "codex", "count": 1})
        assert not waiting.note and not chat.waiting
        app.handle_event({"type": "transcript", "role": "user", "agent": "codex", "text": "and you", "queued": True})
        app.handle_event({"type": "dequeued", "agent": "codex", "count": 1, "dropped": True})
        await pilot.pause()
        assert [r.note for r in app.query(ChatRow) if r.text == "and you"] == ["not sent"]
        app.handle_event({"type": "transcript", "role": "agent", "agent": "claude", "text": "On it. Done now.",
                          "seconds": 3.2})
        await pilot.pause()
        said = [(r.you, r.text) for r in app.query(ChatRow)]
        assert said == [(True, "fix it"), (False, "On it. Done now."), (True, "you next"), (True, "and you")]
        assert app.query_one(Steps).outcome == "done"

    with_app(check)


def test_stopped_work_is_marked_as_stopped():
    async def check(app, pilot, client):
        app.handle_event({"type": "activity", "agent": "claude", "text": "Running npm test"})
        app.handle_event({"type": "cancelled", "agent": "claude"})
        await pilot.pause()
        assert app.query_one(Steps).outcome == "stopped"

    with_app(check)


def test_muting_does_not_hide_that_an_agent_is_working():
    async def check(app, pilot, client):
        app.handle_event(state("thinking", muted=True))
        assert app._effective_state() == "thinking"
        app.handle_event(state("listening", muted=True))
        assert app._effective_state() == "muted"
        app.handle_event({"type": "state", "state": "idle", "agent": None, "selected": "claude", "muted": False})
        app.handle_event({"type": "user_speaking", "agent": None})
        assert app._effective_state() == "hearing"
        app.handle_event({"type": "user_quiet", "transcribing": True})
        assert app._effective_state() == "transcribing"
        app.handle_event({"type": "user_quiet", "transcribing": False})
        assert app._effective_state() == "idle"

    with_app(check)


def test_old_events_do_not_change_the_state_of_a_new_window():
    async def check(app, pilot, client):
        app.handle_event({**state("thinking"), "replay": True})
        app.handle_event({"type": "ignored", "text": "hm", "replay": True})
        app.handle_event({"type": "transcript", "role": "user", "agent": "claude", "text": "earlier", "replay": True})
        await pilot.pause()
        assert app.state == "idle" and app.caption == "" and app.query_one(ChatRow).text == "earlier"

    with_app(check)


def test_the_window_reconnects_when_the_daemon_is_back(monkeypatch):
    fresh = FakeClient()
    fresh.hello = {**fresh.hello, "selected": "codex", "agents": fresh.hello["agents"][1:]}
    monkeypatch.setattr("heyagent.tui.time.sleep", lambda s: None)

    async def check(app, pilot, client):
        client.close()  # the daemon goes away
        for _ in range(100):
            await pilot.pause(0.02)
            # The old rows go away a moment after the new client is in place.
            if app.client is fresh and len(app.query(AgentRow)) == 1:
                break
        assert app.connected and app.client is fresh and app.selected == "codex"
        assert [r.agent_name for r in app.query(AgentRow)] == ["codex"]
        await pilot.press(*"hi", "enter")
        assert fresh.sent[-1] == {"cmd": "text", "agent": "codex", "text": "hi"}
        app._leaving = True
        fresh.close()

    with_app(check, connect=lambda: fresh)


def test_a_message_typed_while_offline_is_kept():
    async def check(app, pilot, client):
        app._disconnected()
        await pilot.press(*"hello", "enter")
        assert app.query_one("#input").value == "hello" and not client.sent

    with_app(check)


def test_up_brings_back_what_was_typed():
    async def check(app, pilot, client):
        await pilot.press(*"one", "enter", *"two", "enter", "up", "up")
        assert app.query_one("#input").value == "one"
        await pilot.press("down", "down")
        assert app.query_one("#input").value == ""

    with_app(check)


def test_agents_and_keys_can_be_clicked():
    async def check(app, pilot, client):
        row = [r for r in app.query(AgentRow) if r.agent_name == "codex"][0]
        await pilot.click(row)
        assert client.sent[-1] == {"cmd": "select", "agent": "codex"} and app.selected == "codex"
        await pilot.click([k for k in app.query(Key) if k.action == "mute"][0])
        assert client.sent[-1] == {"cmd": "mute", "value": True}
        await pilot.press("f1")
        await pilot.pause()
        assert isinstance(app.screen, HelpScreen)
        await pilot.press("escape")
        await pilot.pause()
        await pilot.resize_terminal(80, 24)
        await pilot.pause()
        await pilot.click([t for t in app.query(AgentTab) if t.agent_name == "claude"][0])
        assert app.selected == "claude"

    with_app(check)


def test_the_picture_follows_the_voice():
    stage = Stage()
    for state_, quiet in (("idle", True), ("speaking", False), ("listening", False), ("thinking", False)):
        stage.state = state_
        for size in ((100, 18), (30, 10), (8, 2)):
            assert stage.paint(*size, t=1.0).shape == (size[1], size[0], 3)
        assert stage.lively is not quiet

    def spread(state_):
        """How much more changes next to the bubble than at the edge, just after a sound starts."""
        stage = Stage()
        stage.state, stage.color = state_, "#ffffff"
        silent = stage.paint(120, 20, 1.0).astype(int)
        stage.voice = stage.mic = 1.0
        for i in range(4):
            stage.step(i / 20)
        changed = abs(stage.paint(120, 20, 1.0).astype(int) - silent).sum(axis=(0, 2))
        return changed[84:90].sum() / max(1, changed[112:118].sum())

    assert spread("speaking") > 2 > spread("listening")  # its voice runs outwards, yours comes in


def test_no_character_in_the_ui_can_turn_into_an_emoji():
    from pathlib import Path

    import heyagent

    emoji = set("☁☀☎☑☕☝☠☺♀♂♠♣♥♦♨♻⚙⚠⚡⛔✂✅✈✉✊✋✌✍✏✒✔✖✳✴❄❇❌❎❓❔❕❗❤➕➖➗➡⬅⬆⬇⭐⭕⏩⏪⏫⏬⏰⏳⏸⏹⏺▶◀◻◼◽◾▪▫")
    for name in ("tui.py", "tui_widgets.py", "stage.py"):
        text = (Path(heyagent.__file__).parent / name).read_text(encoding="utf-8")
        assert not emoji & set(text), name
        assert not any(ord(c) >= 0x1F000 for c in text), name


def test_messages_between_agents_show_in_the_chat():
    async def check(app, pilot, client):
        app.handle_event(state("thinking"))
        ask = {"type": "team_message", "kind": "ask", "agent": "claude", "to": "codex", "text": "word " * 100,
               "count": 1, "limit": 6}
        app.handle_event({"type": "activity", "agent": "claude", "text": "Asking Codex", "team": True})
        app.handle_event(ask)
        app.handle_event({"type": "activity", "agent": "codex", "text": "Running npm test"})
        await pilot.pause()
        assert app.helper == "codex" and "with Codex" in str(app.query_one("#stage-label").render())
        app.handle_event({**ask, "kind": "answer", "agent": "codex", "to": "claude", "text": "Fine.", "seconds": 2.0})
        await pilot.pause()
        asked, answered = app.query(TeamNote)
        assert app.helper == "" and len(app.query(Steps)) == 1
        assert "Claude Code → Codex" in str(asked.render()) and "click for all" in str(asked.render())
        assert "Fine." in str(answered.render())
        before = asked.region.height
        await pilot.click(asked)
        await pilot.pause()
        assert asked.open and asked.region.height > before
        # One that failed, from before this window opened, doesn't claim that someone is working.
        app.handle_event({**ask, "replay": True})
        assert app.helper == ""

    with_app(check, size=(120, 50))


def test_ctrl_b_opens_and_closes_the_bubble():
    answers = [True, False, None, RuntimeError('Install it with:  pip install "hey-agent[bubble]"')]
    said = []

    def toggle():
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def check(app, pilot, client):
        app.notify = lambda message, **kw: said.append((kw["title"], message, kw["markup"]))
        await pilot.press(*"hi")
        for _ in range(4):
            await pilot.press("ctrl+b")
            await asyncio.sleep(0.1)
        assert [title for title, _, _ in said] == ["Bubble is open", "Bubble is closed", "No bubble"]
        assert "[bubble]" in said[2][1] and said[2][2] is False  # as markup, the brackets would vanish
        assert app.query_one("#input").value == "hi" and client.sent == []
        assert [k for k in app.query(Key) if k.action == "bubble"][0].display

    with_app(check, size=(160, 40), toggle_bubble=toggle)


def test_the_selected_agent_is_in_view_however_many_there_are():
    async def run(size, kind):
        client = FakeClient()
        first = client.hello["agents"][0]
        client.hello["agents"] = [{**first, "name": f"a{i}", "label": f"Agent {i}"} for i in range(20)]
        client.hello["selected"] = "a0"
        app = HeyAgentApp(client)
        async with app.run_test(size=size) as pilot:
            app.select_agent("a19")
            await pilot.pause(0.4)
            last = next(w for w in app.query(kind) if w.agent_name == "a19")
            assert app.screen.find_widget(last).visible_region.area == last.outer_size.area > 0
            info = app.query_one("#side-info")
            assert kind is AgentTab or app.screen.find_widget(info).visible_region.area == info.outer_size.area
            client.close()

    asyncio.run(run((120, 32), AgentRow))
    asyncio.run(run((62, 30), AgentTab))

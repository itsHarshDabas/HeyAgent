import asyncio
import queue

from heyagent.tui import HeyAgentApp, VoiceScreen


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
    from heyagent.tui import ApprovalScreen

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

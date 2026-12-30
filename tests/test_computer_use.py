"""Computer use through Cua Driver: what asks, what doesn't, and how it's wired into Claude Code."""

import io
import json
import threading
import time

import numpy as np
import pytest

from heyagent import computer
from heyagent.agents import build_agents
from heyagent.agents.activity import describe_tool
from heyagent.approve import main as hook_main
from heyagent.config import DEFAULTS, deep_merge
from heyagent.control import ControlServer
from heyagent.sessions import SessionStore

C = computer.TOOL_PREFIX


@pytest.mark.parametrize("tool,inp,kind", [
    ("get_window_state", {"pid": 1, "query": "Save"}, computer.READ),
    ("get_desktop_state", {}, computer.READ),
    ("list_windows", {}, computer.READ),
    ("zoom", {"region": [0, 0, 10, 10]}, computer.READ),
    ("click", {"element_token": "s1:3"}, computer.ACT),
    ("type_text", {"text": "hello", "delivery_mode": "background"}, computer.ACT),
    ("launch_app", {"name": "Notepad"}, computer.ACT),
    ("run_script", {"script": "cua.click()"}, computer.ACT),
    ("click", {"element_token": "s1:3", "delivery_mode": "foreground"}, computer.TAKEOVER),
    ("click", {"x": 5, "y": 5, "target": {"kind": "desktop", "display_id": "primary"}}, computer.TAKEOVER),
    ("click", {"x": 5, "y": 5, "scope": "desktop"}, computer.TAKEOVER),
    ("hover", {"x": 5, "y": 5, "scope": "desktop"}, computer.TAKEOVER),
    ("hover", {"x": 5, "y": 5, "pid": 1}, computer.READ),
    # packed tool surface
    ("computer", {}, computer.READ),
    ("computer", {"stop": True}, computer.READ),
    ("computer", {"view": 2, "actions": [{"action": "click", "element": 4}]}, computer.ACT),
    ("apps", {}, computer.READ),
    ("apps", {"select": 42}, computer.READ),
    ("apps", {"launch": "Calculator"}, computer.ACT),
    ("browser", {"action": "get_browser_state", "arguments": {}}, computer.READ),
    ("browser", {"action": "browser_click", "arguments": {"ref": "e3"}}, computer.ACT),
    ("run_steps", {"steps": [{"tool": "get_window_state", "args": {}}]}, computer.READ),
    ("run_steps", {"steps": [{"tool": "click", "args": {}}, {"tool": "type_text", "args": {"text": "x"}}]},
     computer.ACT),
    ("run_steps", {"steps": [{"tool": "click", "args": {"delivery_mode": "foreground"}}]}, computer.TAKEOVER),
])
def test_classify(tool, inp, kind):
    assert computer.classify(C + tool, inp) == kind


def test_describe_reads_like_a_request():
    assert computer.describe(C + "type_text", {"text": "hello world"}) == 'type "hello world"'
    assert computer.describe(C + "launch_app", {"name": "Notepad"}) == "open Notepad"
    assert computer.describe(C + "apps", {"launch": "Calculator"}) == "open Calculator"
    steps = {"steps": [{"tool": "click", "args": {"label": "Save"}}, {"tool": "type_text", "args": {"text": "hi"}},
                       {"tool": "press_key", "args": {"key": "enter"}}]}
    assert computer.describe(C + "run_steps", steps) == 'click "Save", type "hi" and press enter'
    fg = computer.describe(C + "click", {"label": "Send", "delivery_mode": "foreground"})
    assert fg == 'take over your mouse and keyboard for a moment to click "Send"'
    assert describe_tool(C + "zoom", {}) == "On your screen: look at your screen"


def _claude(tmp_path, **extra):
    cfg = deep_merge(DEFAULTS, {"computer_use": {"enabled": True, "command": "cua-driver"}, **extra})
    cfg["agents"] = {"claude": {**cfg["agents"]["claude"], "workdir": str(tmp_path)}}
    return build_agents(cfg, SessionStore(tmp_path / "s.json"))["claude"]


def test_claude_gets_the_mcp_server_only_when_enabled(tmp_path):
    off = build_agents(deep_merge(DEFAULTS, {}), SessionStore(tmp_path / "s.json"))["claude"]
    assert "--mcp-config" not in off.build_args(None)

    args = _claude(tmp_path).build_args(None)
    f = args[args.index("--mcp-config") + 1]
    server = json.loads(open(f, encoding="utf-8").read())["mcpServers"]["cua"]
    assert server["args"][:2] == ["-m", "heyagent.cursor.gate"] and server["args"][-1] == "mcp"
    assert "--agent=claude" in server["args"] and "--mode=ask" in server["args"]
    prompt = args[args.index("--append-system-prompt") + 1]
    assert "background" in prompt


def test_with_a_gate_claude_code_does_not_ask_too(monkeypatch):
    monkeypatch.setenv(computer.GATED, "1")
    monkeypatch.setenv("HEYAGENT_READ_ONLY", "1")  # the gate keeps to that as well
    out = io.StringIO()
    hook_main(io.StringIO(json.dumps({"tool_name": C + "click", "tool_input": {"element_token": "s:1"}})), out)
    assert json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecision"] == "allow"


def test_reading_the_screen_is_allowed_without_a_daemon():
    out = io.StringIO()
    hook_main(io.StringIO(json.dumps({"tool_name": C + "get_window_state", "tool_input": {"pid": 1}})), out)
    assert json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecision"] == "allow"


def test_clicking_without_a_daemon_is_left_to_claude_code():
    out = io.StringIO()
    hook_main(io.StringIO(json.dumps({"tool_name": C + "click", "tool_input": {"element_token": "s:1"}})), out)
    assert out.getvalue() == ""  # print mode then refuses it: nobody was asked


@pytest.fixture
def engine_server(monkeypatch, tmp_path, fake_cli):
    from tests_helpers import make_engine

    engine, bus, fake = make_engine(monkeypatch, tmp_path, fake_cli)
    server = ControlServer(bus, engine.command, engine.snapshot, port=0)
    server.start()
    t = threading.Thread(target=engine.run, daemon=True)
    t.start()
    yield engine, bus, fake
    engine.stop()
    t.join(timeout=5)
    server.close()


def _wait(pred, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


def _hook(payload):
    out = io.StringIO()
    t = threading.Thread(target=hook_main, args=(io.StringIO(json.dumps(payload)), out), daemon=True)
    t.start()
    return t, out


class _STT:
    def __init__(self, text):
        self.text = text

    def transcribe(self, audio, sr=16000, hint=None):
        return self.text


def test_always_covers_clicks_but_never_a_takeover(engine_server, monkeypatch):
    engine, bus, fake = engine_server
    monkeypatch.setenv("HEYAGENT_AGENT", "claude")

    t, out = _hook({"tool_name": C + "type_text", "tool_input": {"text": "hello"}})
    assert _wait(lambda: engine._approvals)
    assert _wait(lambda: any('wants to type "hello"' in s for s, _ in fake.spoken))
    engine._stt = _STT("yes, always")
    engine._on_utterance(np.zeros(1600, np.float32))
    t.join(timeout=5)
    assert json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecision"] == "allow"

    # same tool again: no question
    t, out = _hook({"tool_name": C + "type_text", "tool_input": {"text": "again"}})
    t.join(timeout=5)
    assert json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecision"] == "allow"

    # takeover of the real mouse asks every time, and "always" counts as a one-off yes
    for _ in range(2):
        t, out = _hook({"tool_name": C + "type_text", "tool_input": {"text": "x", "delivery_mode": "foreground"}})
        assert _wait(lambda: engine._approvals)
        assert engine._approvals[0]["once"] is True
        assert "take over your mouse" in engine._approvals[0]["summary"]
        engine._stt = _STT("yes, always")
        engine._on_utterance(np.zeros(1600, np.float32))
        t.join(timeout=5)
        assert json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecision"] == "allow"


def test_the_question_before_something_big(engine_server, monkeypatch):
    engine, bus, fake = engine_server
    monkeypatch.setenv("HEYAGENT_AGENT", "claude")
    monkeypatch.setenv("HEYAGENT_ONLY_BIG", "1")
    for answer in ("no", "yes, always"):
        t, out = _hook({"tool_name": "Bash", "tool_input": {"command": "gh pr create --fill"}})
        assert _wait(lambda: engine._approvals)
        assert _wait(lambda: any("I'm going to create a pull request. Yes or no?" in said for said, _ in fake.spoken))
        engine._stt = _STT(answer)
        engine._on_utterance(np.zeros(1600, np.float32))
        t.join(timeout=5)
        decision = json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecision"]
        assert decision == ("deny" if answer == "no" else "allow")
    t, out = _hook({"tool_name": "Bash", "tool_input": {"command": "gh issue create"}})  # the same kind
    t.join(timeout=5)
    assert json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecision"] == "allow"
    t, out = _hook({"tool_name": "Bash", "tool_input": {"command": "npm test"}})
    t.join(timeout=5)
    assert out.getvalue() == ""


def test_hanging_up_stops_an_agent_that_drives_the_computer(engine_server):
    engine, bus, fake = engine_server

    class Turn:
        name = "claude"
        computer_use = True
        cancelled = False

        def cancel(self):
            self.cancelled = True

    turn = Turn()
    engine._turn_agent = turn
    engine.command({"cmd": "hangup"})
    assert _wait(lambda: turn.cancelled)
    engine._turn_agent = None

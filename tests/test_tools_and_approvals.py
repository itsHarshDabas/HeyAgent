import io
import json
import threading
import time

import pytest

from heyagent.agents.activity import describe_tool
from heyagent.agents.claude_code import ClaudeCodeAgent
from heyagent.agents.codex import CodexAgent
from heyagent.agents.gemini import GeminiAgent
from heyagent.agents.opencode import OpenCodeAgent
from heyagent.approve import main as hook_main
from heyagent.approve import needs_approval
from heyagent.control import ControlServer
from heyagent.engine import classify_approval
from heyagent.sessions import SessionStore


def test_describe_tool_lines():
    assert describe_tool("Bash", {"command": "npm test"}) == "Running npm test"
    assert describe_tool("Edit", {"file_path": "/src/auth.py"}) == "Editing auth.py"
    assert describe_tool("Write", {"file_path": "C:\\code\\new.txt"}).startswith("Writing")
    assert describe_tool("Grep", {"pattern": "TODO"}) == "Searching for TODO"
    assert describe_tool("mcp__github__create_pr", {}) == "Using github: create_pr"
    assert describe_tool("WebFetch", {"url": "https://x.dev"}) == "Opening https://x.dev"


@pytest.mark.parametrize("cls,kind,expected", [
    (ClaudeCodeAgent, "claude", "Running npm test"),
    (CodexAgent, "codex", "Running pytest -q"),
    (GeminiAgent, "gemini", "Reading README.md"),
    (OpenCodeAgent, "opencode", "Editing app.py"),
])
def test_activity_from_each_cli(cls, kind, expected, fake_cli, tmp_path):
    a = cls(kind, {"command": fake_cli(kind), "workdir": str(tmp_path), "approvals": "off"},
            SessionStore(tmp_path / "s.json"))
    seen = []
    a.ask("do the thing", on_activity=seen.append)
    assert seen == [expected]


@pytest.mark.parametrize("text,decision", [
    ("Yes", "allow"), ("yeah go ahead", "allow"), ("sure", "allow"), ("okay do it", "allow"),
    ("no", "deny"), ("No, wait", "deny"), ("please don't", "deny"), ("hold on", "deny"),
    ("yes, always", "always"), ("go ahead and don't ask again", "always"),
    ("what is it doing", None),
])
def test_classify_approval(text, decision):
    assert classify_approval(text) == decision


def test_needs_approval_rules():
    assert needs_approval({"tool_name": "Bash", "tool_input": {"command": "rm -rf build"}})
    assert not needs_approval({"tool_name": "Bash", "tool_input": {"command": "git status"}})
    assert needs_approval({"tool_name": "Bash", "tool_input": {"command": "git status && rm -rf x"}})
    assert not needs_approval({"tool_name": "Edit", "permission_mode": "acceptEdits"})
    assert needs_approval({"tool_name": "Edit", "permission_mode": "default"})
    assert not needs_approval({"tool_name": "Write", "permission_mode": "bypassPermissions"})


def test_hook_is_silent_without_daemon():
    out = io.StringIO()
    hook_main(io.StringIO(json.dumps({"tool_name": "Bash", "tool_input": {"command": "npm i"}})), out)
    assert out.getvalue() == ""


def _run_hook(payload):
    out = io.StringIO()
    t = threading.Thread(target=hook_main, args=(io.StringIO(json.dumps(payload)), out), daemon=True)
    t.start()
    return t, out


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


def test_voice_approval_allow_deny_always(engine_server, monkeypatch):
    engine, bus, fake = engine_server
    monkeypatch.setenv("HEYAGENT_AGENT", "claude")

    # 1) user says "yes"
    t, out = _run_hook({"tool_name": "Bash", "tool_input": {"command": "npm install"}})
    assert _wait(lambda: engine._approvals)
    assert _wait(lambda: any("wants to run npm install" in s for s, _ in fake.spoken))
    assert engine.state == "approval" or _wait(lambda: engine.state == "approval")

    class STT:
        def __init__(self, text):
            self.text = text

        def transcribe(self, audio, sr=16000):
            return self.text

    import numpy as np

    engine._stt = STT("yeah go ahead")
    engine._on_utterance(np.zeros(1600, np.float32))
    t.join(timeout=5)
    assert json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecision"] == "allow"

    # 2) TUI button says deny
    t, out = _run_hook({"tool_name": "Write", "tool_input": {"file_path": "/x/a.py"}})
    assert _wait(lambda: engine._approvals)
    engine.command({"cmd": "approval_decide", "id": engine._approvals[0]["id"], "decision": "deny"})
    t.join(timeout=5)
    res = json.loads(out.getvalue())["hookSpecificOutput"]
    assert res["permissionDecision"] == "deny" and "said no" in res["permissionDecisionReason"]

    # 3) "always" auto-approves the same tool for the rest of the call
    t, out = _run_hook({"tool_name": "Bash", "tool_input": {"command": "npm run build"}})
    assert _wait(lambda: engine._approvals)
    engine._stt = STT("yes, always")
    engine._on_utterance(np.zeros(1600, np.float32))
    t.join(timeout=5)
    assert json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecision"] == "allow"
    t, out = _run_hook({"tool_name": "Bash", "tool_input": {"command": "npm run lint"}})
    t.join(timeout=5)
    assert json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert not engine._approvals


def test_activity_events_reach_bus(engine_server):
    engine, bus, fake = engine_server
    engine.command({"cmd": "text", "agent": "codex", "text": "run the tests"})
    assert _wait(lambda: any(e.get("type") == "activity" and e.get("text") == "Running pytest -q" for e in bus.history))

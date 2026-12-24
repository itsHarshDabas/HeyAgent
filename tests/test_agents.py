from heyagent.agents import build_agents
from heyagent.agents.claude_code import ClaudeCodeAgent
from heyagent.agents.codex import CodexAgent
from heyagent.agents.gemini import GeminiAgent
from heyagent.config import DEFAULTS, deep_merge
from heyagent.sessions import SessionStore


def _agent(cls, kind, fake_cli, tmp_path):
    store = SessionStore(tmp_path / "s.json")
    a = cls(kind, {"command": fake_cli(kind), "workdir": str(tmp_path)}, store)
    return a, store


def test_build_args():
    store = SessionStore()
    c = ClaudeCodeAgent("claude", {}, store)
    assert c.build_args(None)[:4] == ["-p", "--output-format", "stream-json", "--verbose"]
    args = c.build_args("abc")
    assert args[args.index("--resume") + 1] == "abc"
    assert "--settings" in args  # voice approvals hook is on by default
    off = ClaudeCodeAgent("claude", {"approvals": "off"}, store)
    assert "--settings" not in off.build_args(None)
    x = CodexAgent("codex", {}, store)
    assert x.build_args(None) == ["exec", "--json", "--skip-git-repo-check", "-"]
    assert x.build_args("t1") == ["exec", "--json", "--skip-git-repo-check", "resume", "t1", "-"]
    g = GeminiAgent("gemini", {}, store)
    assert g.build_args("s9") == ["--output-format", "stream-json", "--resume", "s9"]


def test_call_prompt_injected_on_first_turn_only():
    store = SessionStore()
    x = CodexAgent("codex", {}, store)
    assert "voice call" in x.build_input("hi", None)
    assert x.build_input("hi", "t1") == "hi"


def test_claude_session_roundtrip(fake_cli, tmp_path):
    a, store = _agent(ClaudeCodeAgent, "claude", fake_cli, tmp_path)
    chunks = []
    reply = a.ask("open the readme", on_chunk=chunks.append)
    assert reply == "You said: open the readme. Anything else?"
    assert len(chunks) == 3 and "".join(chunks).strip() == reply
    assert store.get("claude") == "sess-123"
    a.ask("thanks")
    assert store.info("claude")["turns"] == 2


def test_codex_session_roundtrip(fake_cli, tmp_path):
    a, store = _agent(CodexAgent, "codex", fake_cli, tmp_path)
    reply = a.ask("run the tests")
    assert reply.startswith("You said: run the tests")
    assert store.get("codex") == "sess-123"
    reply2 = a.ask("and lint")
    assert reply2.startswith("You said: and lint")
    assert store.get("codex") == "sess-123"


def test_gemini_streams_deltas(fake_cli, tmp_path):
    a, store = _agent(GeminiAgent, "gemini", fake_cli, tmp_path)
    chunks = []
    reply = a.ask("summarize", on_chunk=chunks.append)
    assert len(chunks) == 2 and "".join(chunks) == reply
    assert store.get("gemini") == "sess-123"


def test_missing_cli_is_reported(tmp_path):
    a = ClaudeCodeAgent("claude", {"command": "definitely-not-installed-xyz"}, SessionStore())
    ok, detail = a.check()
    assert not ok and "not found" in detail


def test_registry_builds_defaults():
    agents = build_agents(DEFAULTS, SessionStore())
    assert set(agents) == {"claude", "codex", "gemini", "opencode", "cline"}


def test_unknown_type_raises():
    cfg = deep_merge(DEFAULTS, {"agents": {"x": {"type": "nope"}}})
    try:
        build_agents(cfg, SessionStore())
    except ValueError as e:
        assert "nope" in str(e)
    else:
        raise AssertionError


def test_cli_error_result_raises(tmp_path):
    import os
    import sys

    import pytest

    if os.name == "nt":
        pytest.skip("uses a shebang script")

    from heyagent.agents import AgentError

    script = tmp_path / "fake_err"
    script.write_text(
        f"#!{sys.executable}\nimport json,sys\nsys.stdin.readline()\n"
        "print(json.dumps({'type':'result','is_error':True,'result':'Not logged in','session_id':'s1'}))\n"
    )
    script.chmod(0o755)
    a = ClaudeCodeAgent("claude", {"command": str(script)}, SessionStore(tmp_path / "s.json"))
    try:
        a.ask("hi")
    except AgentError as e:
        assert "Not logged in" in str(e)
    else:
        raise AssertionError("expected AgentError")


def test_opencode_session_and_stream(fake_cli, tmp_path):
    from heyagent.agents.opencode import OpenCodeAgent

    a, store = _agent(OpenCodeAgent, "opencode", fake_cli, tmp_path)
    chunks = []
    reply = a.ask("fix the bug", on_chunk=chunks.append)
    assert len(chunks) == 2 and "".join(chunks) == reply
    assert "fix the bug" in reply
    assert store.get("opencode") == "sess-123"
    assert a.build_args("ses_1") == ["run", "--format", "json", "--session", "ses_1"]


def test_cline_goes_on_with_its_conversation(fake_cli, tmp_path, monkeypatch):
    from heyagent.agents.cline import ClineAgent

    monkeypatch.setenv("CLINE_DATA_DIR", str(tmp_path / "cline-home"))
    a, store = _agent(ClineAgent, "cline", fake_cli, tmp_path)
    assert "add a test" in a.ask("add a test")
    session = store.get("cline")
    assert session
    assert "Turn 2" in a.ask("add more")
    assert store.get("cline") == session

"""Ask for approval, read-only and approve all: what each agent is told, and the places to pick one."""

import asyncio
import io
import json

import pytest

from heyagent import cli, config
from heyagent.agents import build_agents
from heyagent.agents.acp import Connection
from heyagent.approve import main as approve
from heyagent.bubble.model import BubbleModel
from heyagent.permissions import APPROVE_ALL, ASK, OWN, READ_ONLY, clean_mode
from heyagent.sessions import SessionStore

from test_models import OFF, FakeClient, agent
from tests_helpers import make_engine

KINDS = ["claude", "codex", "gemini", "opencode", "kilo", "cline", "copilot", "qwen", "droid", "pi", "omp", "hermes",
         "openclaw", "dsh"]


@pytest.fixture(autouse=True)
def _end_programs(monkeypatch, tmp_path):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-home"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    yield
    Connection.close_all()


@pytest.fixture
def make(tmp_path, fake_cli):
    program = fake_cli("cline")

    def build(kind="copilot", **cfg):
        return agent(kind, tmp_path, "", **{"command": program, "workdir": str(tmp_path), "local_models": OFF, **cfg})

    return build


@pytest.mark.parametrize("said, mode", [("Read only", READ_ONLY), ("read_only", READ_ONLY), ("APPROVE-ALL", APPROVE_ALL),
                                        ("ask", ASK), ("Ask for approval", ASK), ("", OWN), (None, OWN), ("default", OWN)])
def test_names_of_the_modes(said, mode):
    assert clean_mode(said) == mode


def test_a_mode_nobody_knows_is_not_guessed():
    with pytest.raises(ValueError):
        clean_mode("read-write")


# --------------------------------------------------------------------- what each agent is told
@pytest.mark.parametrize("kind", KINDS)
def test_every_agent_shows_all_three_and_refuses_what_it_cannot_keep(tmp_path, kind):
    a = agent(kind, tmp_path)
    rows = {r["id"]: r for r in a.permissions()}
    assert {ASK, READ_ONLY, APPROVE_ALL} <= set(rows) and all(r["about"] for r in rows.values())
    assert a.permission in rows  # the one it goes by is always among them
    for mode, row in rows.items():
        if row["available"]:
            a.pick_permission(mode)
            assert mode in (OWN, a.permission)
        else:
            before = a.permission
            with pytest.raises(ValueError):
                a.pick_permission(mode)
            assert a.permission == before


def test_what_is_impossible(tmp_path):
    missing = {k: {r["id"] for r in agent(k, tmp_path).permissions() if not r["available"]} for k in KINDS}
    assert {k: v for k, v in missing.items() if v} == {"hermes": {READ_ONLY}, "openclaw": {ASK, READ_ONLY, APPROVE_ALL}}


@pytest.mark.parametrize("kind, mode, wanted", [
    ("codex", READ_ONLY, "--sandbox read-only"),
    ("codex", APPROVE_ALL, "--dangerously-bypass-approvals-and-sandbox"),
    ("gemini", READ_ONLY, "--approval-mode default --admin-policy"),
    ("gemini", APPROVE_ALL, "--approval-mode yolo"),
    ("opencode", READ_ONLY, "--agent heyagent-read-only"),
    ("opencode", APPROVE_ALL, "--auto"),
    ("kilo", READ_ONLY, "--agent heyagent-read-only"),
    ("copilot", READ_ONLY, "--deny-tool=shell --deny-tool=write"),
    ("claude", READ_ONLY, "--permission-mode default --disallowedTools Edit,Write,MultiEdit,NotebookEdit"),
    ("claude", APPROVE_ALL, "--permission-mode bypassPermissions"),
])
def test_the_flags(tmp_path, kind, mode, wanted):
    a = agent(kind, tmp_path)
    assert wanted not in " ".join(a.build_args(None))
    a.pick_permission(mode)
    assert wanted in " ".join(a.build_args(None))


def test_your_own_flags_do_not_undo_what_you_picked(tmp_path):
    a = agent("codex", tmp_path, extra_args=["--full-auto", "--sandbox", "danger-full-access", "--search"])
    assert a.permission == OWN and "--full-auto" in a.extra_args
    a.pick_permission(READ_ONLY)
    assert a.extra_args == ["--search"]
    a.pick_permission("")
    assert "--full-auto" in a.extra_args


def test_codex_does_not_keep_full_access_when_you_go_back(tmp_path):
    a = agent("codex", tmp_path)
    a.sessions.set("codex", "s1")
    assert "--sandbox" not in a.build_args("s1")  # a conversation that never had another one
    a.sessions.set("codex", "s1", permission=APPROVE_ALL)
    args = a.build_args("s1")
    assert args[args.index("--sandbox") + 1] == "read-only"


def test_opencode_goes_back_to_the_agent_it_had(tmp_path, monkeypatch):
    a = agent("opencode", tmp_path)
    monkeypatch.setattr(a, "query", lambda *args: json.dumps({"default_agent": "mine"}))
    a.sessions.set("opencode", "s1", permission=READ_ONLY)
    args = a.build_args("s1")
    assert args[args.index("--agent") + 1] == "mine"
    assert "--agent" not in a.build_args(None)


def test_rules_for_opencode_deny_all_but_reading(tmp_path):
    a = agent("opencode", tmp_path)
    a.pick_permission(READ_ONLY)
    rules = json.loads(a.extra_env()["OPENCODE_CONFIG_CONTENT"])["agent"]["heyagent-read-only"]["permission"]
    assert rules["*"] == "deny" and rules["grep"] == "allow" and "bash" not in rules


def test_the_config_file_sets_one_and_your_pick_wins(tmp_path):
    a = agent("claude", tmp_path, permission="read-only")
    assert a.permission == READ_ONLY
    a = agent("claude", tmp_path, permission="read-only", picked_permission="approve-all")
    assert a.permission == APPROVE_ALL
    a.pick_permission("default")
    assert a.permission == READ_ONLY
    with pytest.raises(ValueError):  # it must not quietly run with more than you wrote down
        agent("hermes", tmp_path, permission="read-only")


# --------------------------------------------------------------------- the hook of Claude Code
@pytest.mark.parametrize("tool, given, allowed", [
    ("Read", {"file_path": "/x"}, True), ("Bash", {"command": "git status"}, True),
    ("Bash", {"command": "git status && rm -rf x"}, False), ("Bash", {"command": "echo hi > x"}, False),
    ("Write", {"file_path": "/x"}, False), ("Edit", {"file_path": "/x"}, False), ("WebFetch", {"url": "http://x"}, False),
    ("mcp__files__write", {}, False), ("ToolOfTheFuture", {}, False),
])
def test_read_only_in_claude_code(monkeypatch, tool, given, allowed):
    monkeypatch.setenv("HEYAGENT_READ_ONLY", "1")
    monkeypatch.setattr("heyagent.approve.ask_daemon", lambda *a, **k: pytest.fail("nothing to ask in read-only"))
    out = io.StringIO()
    approve(io.StringIO(json.dumps({"tool_name": tool, "tool_input": given})), out)
    assert ("deny" in out.getvalue()) is not allowed


# --------------------------------------------------------------------- agents over ACP
@pytest.mark.parametrize("message", ["run npm publish", "edit /x/app.py"])
def test_a_question_in_each_mode(make, message):
    a = make()
    asked = []
    a.ask_user = lambda tool, summary, detail: asked.append((summary, detail)) or True
    a.pick_permission(READ_ONLY)
    assert "Permission: no" in a.ask(message) and not asked
    a.pick_permission(APPROVE_ALL)
    assert "Permission: yes" in a.ask(message) and not asked
    a.pick_permission(ASK)
    assert "Permission: yes" in a.ask(message)
    assert len(asked) == 1 and message.split()[-1].split("/")[-1] in asked[0][0]  # it says what about


@pytest.mark.parametrize("where", ["", "option"])
def test_the_mode_of_the_agent_itself(make, monkeypatch, where):
    monkeypatch.setenv("FAKE_MODES", where)
    a = make("qwen")
    for mode, own in ((READ_ONLY, "plan"), (APPROVE_ALL, "yolo"), (ASK, "default")):
        a.pick_permission(mode)
        assert f"Mode {own}." in a.ask("mode")


def test_an_agent_without_that_mode_does_not_go_on_without_it(make, monkeypatch):
    monkeypatch.setenv("FAKE_MODES", "none")
    a = make("qwen")
    assert "You said" in a.ask("hello")  # an older version, and you picked nothing
    a.pick_permission(READ_ONLY)
    with pytest.raises(Exception, match="permission you picked"):
        a.ask("hello")


def test_opencode_asks_through_its_other_side_and_stays_in_the_conversation(make):
    a = make("opencode")
    asked = []
    a.ask_user = lambda tool, summary, detail: asked.append(summary) or False
    a.pick_permission(ASK)
    assert "Permission: no" in a.ask("run npm publish") and asked == ["Running npm publish"]
    sid = a.session_id
    assert "Mode heyagent-ask" in a.ask("mode") and a.session_id == sid


def test_deepseek_starts_over_for_another_permission(make):
    a = make("dsh")
    a.ask("hello")
    before = a.session_id
    assert "new conversation" in a.pick_permission(READ_ONLY)
    a.ask("hello")
    assert a.session_id != before
    changed_in_the_config = make("dsh", permission="approve-all")
    assert "Turn 1" in changed_in_the_config.ask("hello")


# --------------------------------------------------------------------- picking one
def test_the_engine_changes_it_and_remembers(monkeypatch, tmp_path, fake_cli):
    engine, bus, _ = make_engine(monkeypatch, tmp_path, fake_cli)
    events = []
    bus.subscribe(events.append)
    engine._always = {"claude": {"Bash"}, "codex": {"Bash"}}
    engine._handle_command({"cmd": "set_permission", "agent": "claude", "mode": "read-only"})
    assert engine._always == {"codex": {"Bash"}}
    row = next(a for a in events[-1]["agents"] if a["name"] == "claude")
    assert row["permission"] == READ_ONLY and row["permission_name"] == "Read-only" and len(row["permissions"]) >= 3
    assert any(e["type"] == "log" and "Permission for Claude Code: Read-only." in e["message"] for e in events)
    again = build_agents(config.load(tmp_path / "none.toml"), SessionStore())["claude"]
    assert again.permission == READ_ONLY

    engine._handle_command({"cmd": "set_permission", "agent": "claude", "mode": "everything"})
    assert events[-1]["type"] == "error" and engine.agents["claude"].permission == READ_ONLY
    engine._turn_agent = engine.agents["claude"]
    engine._handle_command({"cmd": "set_permission", "agent": "claude", "mode": "approve-all"})
    assert any("from its next turn on" in e.get("message", "") for e in events)


def info(**more):
    rows = [{"id": m, "label": m.title(), "about": f"about {m}", "available": m != READ_ONLY}
            for m in (ASK, READ_ONLY, APPROVE_ALL)]
    return {"name": "claude", "label": "Claude Code", "type": "claude-code", "permission": ASK,
            "permission_name": "Ask for approval", "permissions": rows, **more}


def test_the_picker_in_the_terminal():
    from heyagent.tui import HeyAgentApp
    from heyagent.tui_permissions import PermissionScreen

    async def run():
        client = FakeClient()
        app = HeyAgentApp(client)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.press("f4")
            await pilot.pause()
            assert not isinstance(app.screen, PermissionScreen)  # an older daemon says nothing about it
            app.handle_event({"type": "snapshot", "agents": [info()]})
            await pilot.press("f4")
            await pilot.pause()
            assert isinstance(app.screen, PermissionScreen)
            await pilot.press("down", "enter")  # past the one that is not possible
            await pilot.pause()
            assert client.sent[-1] == {"cmd": "set_permission", "agent": "claude", "mode": APPROVE_ALL}
            assert not isinstance(app.screen, PermissionScreen)
            client.close()

    asyncio.run(run())


def test_the_menu_of_the_bubble():
    m = BubbleModel()
    m.connect({"agents": [info()], "selected": "claude", "state": "idle"})
    assert m.permit(ASK) == []  # it has that one
    assert m.permit(APPROVE_ALL) == [{"cmd": "set_permission", "agent": "claude", "mode": APPROVE_ALL}]
    assert "Approve-All".upper() in m.said[0]
    assert m.new_session() == [{"cmd": "new_session", "agent": "claude"}]
    assert "starts fresh" in m.said[1]


def test_heyagent_permissions(tmp_path, capsys):
    (tmp_path / "none.toml").write_text("", encoding="utf-8")
    base = ["--config", str(tmp_path / "none.toml"), "permissions"]
    assert cli.main([*base, "claude", "read-only"]) == 0
    assert "Read-only" in capsys.readouterr().out
    assert cli.main([*base, "claude"]) == 0
    assert "* read-only" in capsys.readouterr().out
    assert cli.main([*base, "claude", "sudo"]) == 2
    assert cli.main([*base, "nobody"]) == 2
    capsys.readouterr()
    assert cli.main([*base]) == 0
    assert "Read-only" in capsys.readouterr().out
    assert cli.main([*base, "claude", "default"]) == 0
    assert "Ask for approval" in capsys.readouterr().out

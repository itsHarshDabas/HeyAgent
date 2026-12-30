"""Agents' own cursors: how they look and move, and the gate that keeps your real mouse yours."""

import io
import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from heyagent import computer
from heyagent.agents import build_agents
from heyagent.agents.acp import AcpAgent
from heyagent.bubble.model import TYPE_COLORS
from heyagent.config import DEFAULTS, deep_merge
from heyagent.cursor import art, gate, helpers
from heyagent.cursor.motion import FADE_S, GLIDE_S, STAYS_S, Motion
from heyagent.permissions import APPROVE_ALL, ASK, READ_ONLY
from heyagent.sessions import SessionStore

DRIVER = str(Path(__file__).with_name("fake_driver.py"))


# ------------------------------------------------------------------ how it looks
def test_every_agent_type_has_a_color_of_its_own():
    colors = [c for kind, c in TYPE_COLORS.items() if kind != "anthropic"]  # that one is Claude too
    assert len(set(colors)) == len(colors)


@pytest.mark.parametrize("eyes", [art.OPEN, art.BLINK, art.HAPPY])
def test_the_picture_is_in_the_agents_color_and_see_through_around_it(eyes):
    for size in (46, 92):
        p = art.draw("#10b981", size, eyes)
        assert p.min() >= 0 and p.max() <= 1.0001
        assert (p[..., :3] <= p[..., 3:] + 1e-9).all()  # Windows wants the color multiplied by the alpha
        assert p[0, 0, 3] < 0.01 and p[-1, -1, 3] < 0.01
        unit = size / art.SIZE
        r, g, b, a = p[round((art.MARGIN + 60) * unit), round((art.MARGIN + 32) * unit)]
        assert a > 0.99
        tip = p[round((art.MARGIN + art.TIP[1] + 6) * unit), round((art.MARGIN + art.TIP[0] + 6) * unit)]
        assert tip[3] > 0.5
        solid = p[p[..., 3] > 0.99]
        assert (solid[:, 1] > solid[:, 0] + 0.2).mean() > 0.3  # mostly green


def test_a_picture_can_hang_over_the_edge():
    canvas = np.zeros((10, 10, 4))
    art.paste(canvas, np.ones((6, 6, 4)), -3, 7)
    assert canvas[..., 3].sum() == 9
    art.paste(canvas, np.ones((6, 6, 4)), 40, 40)


def test_it_glides_presses_and_goes_away():
    m = Motion()
    assert m.look(0) is None
    m.move(500, 300, 0)
    m.press(0)
    assert m.look(0.01).x > 500 and m.look(0.01).ring is None
    there = m.look(GLIDE_S + 0.1)
    assert (there.x, there.y) == (500, 300) and there.ring is not None and there.eyes == art.HAPPY
    m.move(100, 100, 2)
    assert 100 < m.look(2 + GLIDE_S / 3).x < 500
    assert m.moving(2.1) and not m.moving(10)
    assert m.look(2 + STAYS_S).alpha == 1
    assert m.look(2 + STAYS_S + FADE_S + 2) is None
    m.move(700, 700, 90)  # and it comes back
    assert m.look(90 + 1).x == 700


# ------------------------------------------------------------------ the gate
class FakePointer:
    def __init__(self):
        self.did = []

    def move(self, x, y):
        self.did.append((x, y))

    def press(self):
        self.did.append("press")

    def stay(self):
        self.did.append("stay")


class Agent:
    """The side of the agent: sends calls and reads the answers."""

    def __init__(self, tmp_path, answer="allow", **how):
        self.log = tmp_path / "driver.log"
        self.asked = []
        self.driver = subprocess.Popen([sys.executable, DRIVER], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       env={**os.environ, "FAKE_DRIVER_LOG": str(self.log)})
        self.answers: queue.Queue = queue.Queue()
        self.pointer = FakePointer()
        self.answer = answer
        read, write = os.pipe()
        self.to = os.fdopen(write, "wb", buffering=0)
        self.source = os.fdopen(read, "rb")
        self.gate = gate.Gate(self.driver, self, self.pointer, agent="codex", ask=self.ask, **how)
        threading.Thread(target=self.gate.run, args=(self.source,), daemon=True).start()
        self.ids = 0

    def ask(self, data, agent, timeout, summary, tool_key, once, big=False):
        self.asked.append((summary, once))
        if self.answer is None:
            return None
        from heyagent.approve import _output

        return _output(self.answer, "The user said no.")

    def write(self, data):  # the gate's standard output
        self.answers.put(json.loads(data))

    def flush(self):
        pass

    def rpc(self, method, params):
        self.ids += 1
        self.to.write(json.dumps({"jsonrpc": "2.0", "id": self.ids, "method": method, "params": params}).encode() + b"\n")
        msg = self.answers.get(timeout=10)
        assert msg["id"] == self.ids
        return msg["result"]

    def tool(self, name, **args):
        r = self.rpc("tools/call", {"name": name, "arguments": args})
        return ("no: " if r.get("isError") else "") + r["content"][0]["text"]

    def driven(self):
        rows = [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []
        return [r for r in rows if r[0] not in ("set_agent_cursor", "get_agent_cursor_state")]


@pytest.fixture
def agent(tmp_path, monkeypatch):
    made = []
    monkeypatch.setattr(gate.os, "_exit", lambda code: None)

    def make(**how):
        made.append(Agent(tmp_path, **how))
        made[-1].rpc("initialize", {})
        made[-1].tools = made[-1].rpc("tools/list", {})["tools"]
        return made[-1]

    yield make
    for a in made:
        a.gate.over = True  # or it ends the whole test run, now or a moment later
        a.driver.kill()
        a.driver.wait()


def test_a_click_is_asked_and_the_cursor_goes_along(agent):
    a = agent()
    assert a.tool("click", pid=1, window_id=2, x=5, y=6, session="mine") == "click done"
    assert a.asked == [("click", False)]
    end = time.monotonic() + 5
    while len(a.pointer.did) < 2 and time.monotonic() < end:  # it comes a moment after the answer
        time.sleep(0.01)
    assert a.pointer.did[:2] == [(105, 206), "press"]
    # whose cursor it is, is not up to the agent
    assert a.driven() == [["click", {"pid": 1, "window_id": 2, "x": 5, "y": 6, "session": "codex"}]]
    hidden = [json.loads(line) for line in a.log.read_text().splitlines()][0]
    assert hidden == ["set_agent_cursor", {"session": "codex", "enabled": False}]


def test_its_own_requests_say_who_asks_when_the_agents_do(tmp_path, monkeypatch):
    """Claude Code with the MCP of 2026-07-28: no `initialize`, and the driver refuses a request without these."""
    monkeypatch.setattr(gate.os, "_exit", lambda code: None)
    who = {f"io.modelcontextprotocol/{key}": value for key, value in
           (("protocolVersion", "2026-07-28"), ("clientInfo", {"name": "claude-code"}), ("clientCapabilities", {}))}
    a = Agent(tmp_path, mode=APPROVE_ALL)
    try:
        assert "real mouse is theirs" in a.rpc("server/discover", {"_meta": who})["instructions"]
        a.rpc("tools/list", {"_meta": who})
        meta = {**who, "progressToken": 5, "claudecode/toolUseId": "t1"}
        a.rpc("tools/call", {"name": "click", "arguments": {"pid": 1, "x": 5, "y": 6}, "_meta": meta})
        for _ in range(100):  # the cursor can get there just after the answer
            if a.pointer.did:
                break
            time.sleep(0.02)
        assert a.pointer.did == [(105, 206), "press"]
        rows = [json.loads(line) for line in a.log.read_text().splitlines()]
        assert rows[0] == ["set_agent_cursor", {"session": "codex", "enabled": False}]
        assert a.gate._who_asks == who  # and not what belongs to the agent's own call
        no = a.rpc("tools/call", {"name": "click", "arguments": {"scope": "desktop"}, "_meta": who})
        assert no["isError"] and no["resultType"] == "complete"
    finally:
        a.gate.over = True
        a.driver.kill()
        a.driver.wait()


def test_the_agent_sees_only_what_is_for_it(agent):
    a = agent()
    assert {t["name"] for t in a.tools} == {"click", "hover", "get_window_state", "list_windows"}
    assert all("session" not in t["inputSchema"]["properties"] for t in a.tools)
    assert a.tool("set_agent_cursor", session="codex", enabled=True).startswith("no: ")
    assert "real mouse is theirs" in a.rpc("initialize", {})["instructions"]


@pytest.mark.parametrize("how", [
    {"scope": "desktop", "x": 500, "y": 400},
    {"target": {"kind": "desktop", "display_id": "primary"}, "x": 500, "y": 400},
])
@pytest.mark.parametrize("mode", [ASK, APPROVE_ALL])
def test_a_click_on_the_whole_screen_never_happens(agent, how, mode):
    a = agent(mode=mode)
    for tool in ("click", "hover"):
        said = a.tool(tool, **how)
        assert said.startswith("no: ") and "Program Manager" in said
    assert a.asked == [] and a.driven() == []


def test_approve_all_asks_nothing_and_only_that(agent):
    a = agent(mode=APPROVE_ALL)
    assert a.tool("click", pid=1, x=1, y=1) == "click done"
    assert a.tool("click", pid=1, x=1, y=1, delivery_mode="foreground") == "click done"
    assert a.asked == []


@pytest.mark.parametrize("how, question", [
    ({"element_token": "s0000000a:37"}, 'press "Create pull request"'),
    ({"pid": 1, "window_id": 2, "x": 250, "y": 280}, 'press "Create pull request"'),
    ({"pid": 1, "x": 500, "y": 560, "coordinate_space": {"width": 2000, "height": 1400}}, 'press "Create pull request"'),
    ({"pid": 1, "window_id": 2, "x": 357, "y": 277, "ask_first": "send the form"}, "send the form"),
    ({"element_token": "s0000000a:39"}, None),
    ({"pid": 1, "window_id": 2, "x": 357, "y": 277}, None),
    ({"pid": 1, "window_id": 2, "x": 500, "y": 226}, None),  # only a heading
    ({"element_token": "unknown:1"}, None)])
@pytest.mark.parametrize("answer", ["allow", "deny"])
def test_approve_all_asks_before_a_big_button(agent, how, question, answer):
    a = agent(mode=APPROVE_ALL, answer=answer)
    a.tool("get_window_state", pid=1, window_id=2)
    a.tool("get_window_state", pid=1, window_id=2, since="latest")
    said = a.tool("click", **how)
    assert a.asked == ([(question, False)] if question else [])
    assert said.startswith("no: ") == bool(question and answer == "deny")
    assert not any("ask_first" in row[1] for row in a.driven())  # the driver doesn't know it


def test_an_agent_can_say_that_a_step_is_big_only_with_approve_all(agent):
    def offered(a):
        return {t["name"] for t in a.tools if "ask_first" in t["inputSchema"]["properties"]}

    a = agent(mode=APPROVE_ALL)
    assert offered(a) == {"click"} and "ask_first" in a.rpc("initialize", {})["instructions"]
    a = agent(mode=ASK)
    assert offered(a) == set() and "ask_first" not in a.rpc("initialize", {})["instructions"]


@pytest.mark.parametrize("mode", [ASK, ""])
def test_the_real_mouse_is_asked_about_every_time(agent, mode):
    a = agent(mode=mode)
    for _ in range(2):
        assert a.tool("click", pid=1, x=1, y=1, delivery_mode="foreground") == "click done"
    assert a.asked == [("take over your mouse and keyboard for a moment to click", True)] * 2


@pytest.mark.parametrize("mode", [ASK, APPROVE_ALL])
def test_never_means_never(agent, mode):
    a = agent(real_mouse="never", mode=mode)
    assert a.tool("click", pid=1, x=1, y=1, delivery_mode="foreground").startswith("no: ")
    assert a.asked == [] and a.driven() == []


def test_read_only_looks_and_does_not_touch(agent):
    a = agent(mode=READ_ONLY)
    assert a.tool("get_window_state", pid=1).startswith("window_id=2")
    assert "read-only" in a.tool("click", pid=1, x=1, y=1)
    assert [t for t, _ in a.driven()] == ["get_window_state"]


@pytest.mark.parametrize("answer,said", [("deny", "The user said no."), (None, "isn't running")])
def test_no_answer_is_no(agent, answer, said):
    a = agent(answer=answer)
    assert said in a.tool("click", pid=1, x=1, y=1)
    assert a.driven() == []


def test_a_call_the_agent_gave_up_on_is_not_done_later(agent):
    a = agent()
    asked, answered = threading.Event(), threading.Event()
    before = a.gate._ask

    def slow(*args, **kwargs):
        asked.set()
        answered.wait(5)
        return before(*args, **kwargs)

    a.gate._ask = slow
    a.to.write(b'{"jsonrpc":"2.0","id":77,"method":"tools/call","params":{"name":"click","arguments":{"pid":1}}}\n')
    asked.wait(5)
    a.to.write(b'{"jsonrpc":"2.0","method":"notifications/cancelled","params":{"requestId":77}}\n')
    a.rpc("ping", {})  # so that it has read that
    answered.set()
    assert a.tool("list_windows") == "list_windows done"
    assert [t for t, _ in a.driven()] == ["list_windows"]


@pytest.mark.parametrize("over,ended", [(True, []), (False, [1])])
def test_a_driver_that_is_gone_is_an_error_only_while_the_agent_is_there(agent, monkeypatch, over, ended):
    a = agent()
    codes = []
    a.gate.over = True  # keeps the gate that runs out of this
    a.driver.kill()
    a.driver.wait()
    monkeypatch.setattr(gate.os, "_exit", codes.append)
    late = gate.Gate(a.driver, a, a.pointer, agent="codex", mode=APPROVE_ALL)
    late.over = over
    late._calls.put({"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "click", "arguments": {}}})
    late._calls.put(None)
    late._work()
    assert codes == ended


def test_each_subagent_has_a_small_cursor_of_its_own(agent):
    small = {}

    def new_pointer(name):
        small[name] = FakePointer()
        return small[name]

    a = agent(mode=APPROVE_ALL, new_pointer=new_pointer)
    for helper, x in (({"id": "s1", "name": "Tester"}, 1), ({"id": "s2", "name": "Writer"}, 2), (None, 3),
                      ({"id": "s1", "name": "Tester"}, 4)):
        assert a.tool("click", pid=1, x=x, y=0, **({computer.HELPER: helper} if helper else {})) == "click done"
    a.tool("list_windows")  # so that the last one is over
    assert [args["session"] for tool, args in a.driven() if tool == "click"] == ["codex-1", "codex-2", "codex", "codex-1"]
    assert all(computer.HELPER not in args for _, args in a.driven())
    assert small["Tester"].did == [(101, 200), "press", (104, 200), "press"]
    assert small["Writer"].did == [(102, 200), "press"]
    assert [d for d in a.pointer.did if d != "stay"] == [(103, 200), "press"]


def test_a_subagent_that_is_long_done_is_put_away(agent, monkeypatch):
    closed = []

    def new_pointer(name):
        p = FakePointer()
        p.close = lambda: closed.append(name)
        return p

    a = agent(mode=APPROVE_ALL, new_pointer=new_pointer)
    a.tool("click", pid=1, x=1, y=0, **{computer.HELPER: {"id": "s1", "name": "Tester"}})
    a.tool("click", pid=1, x=1, y=0)
    assert closed == []
    monkeypatch.setattr(gate, "PUT_AWAY_S", -1)
    a.tool("click", pid=1, x=1, y=0)
    a.tool("list_windows")
    assert closed == ["Tester"]


def test_whose_call_it_is(tmp_path, monkeypatch):
    def whose(meta=None, added=None, said=None):
        return helpers.whose({"_meta": meta} if meta is not None else {}, added, {"7": said}.get)

    assert whose() is None and whose({"progressToken": 1}) is None
    assert whose(added={"id": "a", "name": " Test\nthe  login "}) == ("a", "Test the login")
    assert whose({"claudecode/toolUseId": "7"}, said={"id": "h", "name": ""}) == ("h", helpers.UNNAMED)
    assert whose({"com.github.copilot/toolCallId": "7"}) is None
    long = whose(added={"id": "a", "name": "Write the release notes for version two"}).name
    assert long == "Write the release notes…"

    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    day = tmp_path / "sessions" / "2026" / "12" / "30"
    day.mkdir(parents=True)
    (day / "rollout-2026-12-30T02-03-00-01a2-c4af.jsonl").write_text(
        json.dumps({"type": "session_meta", "payload": {"agent_nickname": "Rawls"}}) + "\n")
    turn = {"session_id": "0", "thread_id": "01a2-c4af", "thread_source": "subagent"}
    assert whose({"x-codex-turn-metadata": turn}) == ("01a2-c4af", "Rawls")
    assert whose({"x-codex-turn-metadata": {**turn, "thread_source": "user"}}) is None
    assert whose({"x-codex-turn-metadata": {**turn, "thread_id": "../x"}}).name == helpers.UNNAMED


def test_claude_and_copilot_tell_the_daemon(tmp_path, monkeypatch):
    agents = _agents(tmp_path)
    claude, state = agents["claude"], {"activity": lambda _s: None, "spoken": []}

    def says(name, id_, parent=None, **inp):
        claude.parse_line({"type": "assistant", "parent_tool_use_id": parent,
                           "message": {"content": [{"type": "tool_use", "id": id_, "name": name, "input": inp}]}}, state)

    says("Agent", "t1", description="Test the login page", subagent_type="general-purpose")
    says("mcp__cua__click", "t2", parent="t1")
    says("mcp__cua__click", "t3")
    assert claude.whose_call("t2") == {"id": "t1", "name": "Test the login page"}
    assert claude.whose_call("t3") is None and claude.whose_call("t9", wait=0) is None
    threading.Timer(0.1, says, ("mcp__cua__click", "t4", "t1")).start()  # the call itself came first
    assert claude.whose_call("t4", wait=5)["id"] == "t1"

    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "copilot"))
    copilot, state = agents["copilot"], {"activity": lambda _s: None, "spoken": []}
    copilot._conn = SimpleNamespace(session="s")
    events = tmp_path / "copilot" / "session-state" / "s" / "events.jsonl"
    events.parent.mkdir(parents=True)
    events.write_text("\n".join(json.dumps({"type": "subagent.started", "agentId": i, "data": {"agentDisplayName": n}})
                                for i, n in (("a1", "writer"), ("a2", "tester"))))
    copilot.parse_line({"sessionUpdate": "tool_call", "toolCallId": "c1", "title": "cua-click",
                        "_meta": {"github.com/copilot": {"agentId": "a2"}}}, state)
    assert copilot.whose_call("c1") == {"id": "a2", "name": "tester"}


def test_the_gate_asks_the_daemon(tmp_path, monkeypatch):
    from heyagent.control import ControlServer
    from heyagent.events import EventBus

    monkeypatch.setenv("HEYAGENT_HOME", str(tmp_path))
    assert helpers.ask_daemon("claude", "t2") is None  # it isn't running
    bus = EventBus()

    def command(cmd):
        assert (cmd["cmd"], cmd["agent"], cmd["call"]) == ("whose_call", "claude", "t2")
        bus.emit("whose_call", id="another", helper={"id": "x", "name": "x"})
        bus.emit("whose_call", id=cmd["id"], helper={"id": "t1", "name": "Tester"})

    server = ControlServer(bus, command, dict)
    server.start()
    try:
        assert helpers.ask_daemon("claude", "t2") == {"id": "t1", "name": "Tester"}
    finally:
        server.close()


def test_opencode_gets_the_plugin_next_to_yours(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENCODE_CONFIG_CONTENT", '{"plugin": ["mine"]}')
    config = json.loads(_agents(tmp_path)["opencode"].extra_env()["OPENCODE_CONFIG_CONTENT"])
    assert config["plugin"][0] == "mine" and config["plugin"][1].startswith("file:///")
    assert config["plugin"][1].endswith("/opencode-helpers.js")


def test_the_whole_program_runs(tmp_path):
    command = [sys.executable, "-m", "heyagent.cursor.gate", "--agent=claude", "--name=Claude Code", "--color=#e07a5f",
               "--mode=read-only", f"--home={tmp_path}", "--", sys.executable, DRIVER]
    env = {**os.environ, "PYTHONPATH": str(Path(gate.__file__).parents[2])}
    calls = [{"id": 1, "method": "tools/list"},
             {"id": 2, "method": "tools/call", "params": {"name": "click", "arguments": {}}}]
    p = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
    for c in calls:
        p.stdin.write(json.dumps({"jsonrpc": "2.0", **c}).encode() + b"\n")
    p.stdin.flush()
    answers = [json.loads(p.stdout.readline()) for _ in calls]
    assert {a["id"] for a in answers} == {1, 2}
    p.stdin.close()  # the agent goes away, and so does it
    assert p.wait(10) == 0


# ------------------------------------------------------------------ every agent gets it
def _agents(tmp_path, **computer_use):
    cfg = deep_merge(DEFAULTS, {"computer_use": {"enabled": True, **computer_use}})
    for a in cfg["agents"].values():
        a["only_if_installed"] = False
    return build_agents(cfg, SessionStore(tmp_path / "s.json"))


def test_who_gets_computer_use(tmp_path):
    without = {n for n, a in _agents(tmp_path).items() if not a.computer_use}
    assert without == {"pi", "openclaw"}  # neither takes a server from HeyAgent
    assert not any(a.computer_use for a in _agents(tmp_path, enabled=False).values())


def test_each_adapter_hands_it_over_in_its_own_way(tmp_path, monkeypatch):
    monkeypatch.setenv("HEYAGENT_HOME", str(tmp_path / "home"))
    agents = _agents(tmp_path)
    args = agents["codex"].build_args(None)
    assert any(a.startswith("mcp_servers.cua.command='") for a in args)
    assert any("'--agent=codex'" in a and "'--color=#10b981'" in a for a in args)
    assert args[-1] == "-"
    assert agents["gemini"].runs_asking  # over ACP, because its usual way takes no server
    agents["gemini"].pick_permission(READ_ONLY)
    assert not agents["gemini"].computer_use and not agents["gemini"].runs_asking
    config = json.loads(agents["opencode"].extra_env()["OPENCODE_CONFIG_CONTENT"])
    assert "--agent=opencode" in config["mcp"]["cua"]["command"] and "permission" not in config
    agents["opencode"].pick_permission(ASK)
    config = json.loads(agents["opencode"].extra_env()["OPENCODE_CONFIG_CONTENT"])
    assert list(config["permission"].items())[-1] == ("cua_*", "allow")  # the last rule that fits wins
    for name, a in agents.items():
        if isinstance(a, AcpAgent):
            (server,) = a._servers()
            assert server["name"] == "cua" and f"--agent={name}" in server["args"]


def test_claude_sees_no_other_way_to_the_driver(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    work = tmp_path / "work" / "app"
    work.mkdir(parents=True)

    def denied(**computer_use):
        claude = _agents(tmp_path, **computer_use)["claude"]
        claude.workdir = str(work)
        args = claude.build_args(None)
        return args[args.index("--disallowedTools") + 1].split(",") if "--disallowedTools" in args else []

    assert denied() == ["mcp__cua-driver"]  # also when it comes from somewhere we don't look
    (tmp_path / ".claude.json").write_text(json.dumps({
        "mcpServers": {"my screen": {"command": "C:\\\\Tools\\\\cua-driver.EXE", "args": ["mcp"]},
                       "github": {"type": "http", "url": "https://example.com"},
                       "files": {"command": "npx", "args": ["fs", "/notes/cua-driver-notes"]}, "odd": None},
        "projects": {str(work): {"mcpServers": {"here": {"command": "cmd", "args": ["/c", "cua-driver mcp"]}}}}}))
    (tmp_path / "work" / ".mcp.json").write_text('{"mcpServers": {"team": {"command": "uvx", "args": ["cua-driver@0.87.0"]}}}')
    assert denied() == ["mcp__cua-driver", "mcp__here", "mcp__my_screen", "mcp__team"]
    assert denied(enabled=False) == []
    (tmp_path / ".claude.json").write_text("not json")
    assert denied() == ["mcp__cua-driver", "mcp__team"]


def test_the_color_stays_when_an_agent_runs_another_way_to_ask(tmp_path):
    a = _agents(tmp_path)["gemini"]
    asking = a.asks_through(a.name, a.cfg, a.sessions)
    assert asking.color == a.color == TYPE_COLORS["gemini"]


def test_an_acp_agents_own_question_about_our_tools_is_not_asked_twice(tmp_path):
    a = _agents(tmp_path)["cline"]
    asked = []
    a.ask_user = lambda *q: asked.append(q)
    for title in ("mcp__cua__click", "cua_type_text", "click (cua MCP Server)", "cua: get_window_state", "cua-hover"):
        assert a._may({"title": title, "kind": "other"}), title
    gemini = {"title": "click(pid: 1)", "kind": "other", "_meta": {"gemini-cli": {"mcp": {"server_name": "cua"}}}}
    assert a._may(gemini) and a._may({"title": "click", "told": "cua-click", "kind": "other"})
    assert not asked
    for call in ({"title": "Edit cua/click", "kind": "edit"}, {"title": "cua_click", "kind": "execute"},
                 {"title": "cua_click; rm -rf /", "kind": "other"}):
        assert not a._may(call), call
    assert len(asked) == 3


def test_a_script_that_moves_the_mouse_is_asked_for_what_it_is(monkeypatch):
    from heyagent import approve

    seen = {}
    monkeypatch.setattr(approve, "ask_daemon", lambda data, agent, timeout, **how: seen.update(how) or None)
    command = "[System.Windows.Forms.Cursor]::Position = New-Object System.Drawing.Point(5,5)"
    approve.main(io.StringIO(json.dumps({"tool_name": "PowerShell", "tool_input": {"command": command}})), io.StringIO())
    assert seen["once"] and "take over your mouse" in seen["summary"]
    assert not computer.moves_the_mouse("npm test")


def test_the_gate_can_ask_from_a_process_of_its_own():
    # Importing it in this order once went round in a circle.
    code = "from heyagent.cursor import gate; gate._ask_daemon({'tool_name': 'x'}, 'codex', 1)"
    subprocess.run([sys.executable, "-c", code], check=True, timeout=30,
                   env={**os.environ, "HEYAGENT_HOME": "/nonexistent", "PYTHONPATH": str(Path(gate.__file__).parents[2])})

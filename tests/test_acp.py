"""The agents that speak the Agent Client Protocol, and Pi and OpenClaw, against small stand-ins."""

import json
import sys
import threading
import time
from pathlib import Path

import pytest

from heyagent.agents import AgentError, build_agents
from heyagent.agents.acp import Connection, describe_call, model_id
from heyagent.approve import main as approve
from heyagent.sessions import SessionStore

from test_engine_control import wait_for
from test_models import OFF, _alone, agent, servers  # noqa: F401  (fixtures)
from tests_helpers import make_engine


@pytest.fixture(autouse=True)
def _end_programs():
    yield
    Connection.close_all()


@pytest.fixture
def make(tmp_path, fake_cli):
    program = fake_cli("cline")

    def build(kind="copilot", picked="", **cfg):
        return agent(kind, tmp_path, picked, **{"command": program, "workdir": str(tmp_path), "local_models": OFF, **cfg})

    return build


def test_a_conversation(make):
    a = make()
    said = []
    assert a.ask("hello", on_chunk=said.append) == "You said: hello. Turn 1 on default-model."
    assert len(said) == 2  # it is spoken as it comes
    program = a._conn.proc.pid
    assert "Turn 2" in a.ask("again")
    assert a._conn.proc.pid == program  # still the same one, so the second answer starts sooner


def test_going_on_after_a_restart(make):
    a = make()
    a.ask("hello")
    a._disconnect()
    reply = make().ask("again")  # another HeyAgent, with the same list of conversations
    assert "Turn 2" in reply and "long ago" not in reply


def test_a_conversation_that_is_gone(make, tmp_path):
    a = make()
    a.ask("hello")
    a._disconnect()
    for f in tmp_path.glob("acp-*.txt"):
        f.unlink()
    assert "Turn 1" in a.ask("again")


def test_a_new_conversation(make):
    a = make()
    a.ask("hello")
    before = a.session_id
    a.new_session()
    assert "Turn 1" in a.ask("hello")
    assert a.session_id != before


def test_changing_the_model_in_a_conversation(make):
    a = make()
    assert "Turn 1 on default-model" in a.ask("one")
    a.pick_model("big-model")
    assert "Turn 2 on big-model" in a.ask("two")
    a.pick_model("")
    assert "Turn 3 on default-model" in a.ask("three")


def test_its_own_list_of_models(make):
    a = make()
    assert [m.id for m in a.own_models()] == ["default-model", "big-model", "small-model"]
    assert a._conn is None and a.session_id is None  # asking leaves nothing behind


def test_shutting_down_ends_the_program(make):
    a = make()
    a.ask("hello")
    program = a._conn.proc
    a.shutdown()
    assert program.poll() is not None


def test_signed_out(make, monkeypatch):
    monkeypatch.setenv("FAKE_SIGNED_OUT", "1")
    with pytest.raises(AgentError, match="copilot login"):
        make().ask("hello")
    with pytest.raises(AgentError, match="copilot login"):
        make().own_models()


def test_stopping_it(make):
    a = make()
    speaking = threading.Event()
    done = threading.Event()

    def turn():
        try:
            a.ask("slow", on_chunk=lambda _c: speaking.set())
        except AgentError:
            pass
        done.set()

    threading.Thread(target=turn, daemon=True).start()
    assert speaking.wait(10)
    began = time.monotonic()
    a.cancel()
    assert done.wait(5) and time.monotonic() - began < 2.5
    assert "Turn 2" in a.ask("and now")  # the program lives on


def test_not_installed(make):
    with pytest.raises(AgentError, match="not installed"):
        make(command="no-such-program-here").ask("hello")


@pytest.mark.parametrize("answer, picked", [(True, "yes"), (False, "no")])
def test_it_asks_before_it_runs_something(make, answer, picked):
    a = make()
    asked = []
    a.ask_user = lambda *what: asked.append(what) or answer
    doing = []
    assert a.ask("run npm publish", on_activity=doing.append) == f"Permission: {picked}."
    assert asked == [("execute", "Running npm publish", "npm publish")]
    assert doing == ["Running npm publish"]


def test_looking_needs_no_question(make):
    a = make()
    a.ask_user = lambda *what: pytest.fail("asked")
    assert "yes" in a.ask("run git status")


def test_nobody_to_ask_means_no(make):
    a = make(approvals="off")
    a.ask_user = lambda *what: True
    assert "no" in a.ask("run npm publish")
    b = make()
    b.ask_user = None
    assert "no" in b.ask("run npm publish")


@pytest.mark.parametrize("decision, picked", [("allow", "yes"), ("deny", "no")])
def test_the_question_reaches_you(monkeypatch, tmp_path, fake_cli, decision, picked):
    engine, bus, _ = make_engine(monkeypatch, tmp_path, fake_cli)
    cline = engine.agents["cline"]
    cline.cfg["approvals"] = "voice"
    events = []
    bus.subscribe(events.append)
    threading.Thread(target=engine.run, daemon=True).start()
    try:
        replies = []
        threading.Thread(target=lambda: replies.append(cline.ask("run npm publish")), daemon=True).start()
        wait_for(lambda: any(e["type"] == "approval" for e in events))
        question = next(e for e in events if e["type"] == "approval")
        assert question["agent"] == "cline" and "npm publish" in json.dumps(question)
        engine.command({"cmd": "approval_decide", "id": question["id"], "decision": decision})
        wait_for(lambda: replies)
        assert replies == [f"Permission: {picked}."]
    finally:
        engine.stop()


def test_no_answer_means_no(monkeypatch, tmp_path, fake_cli):
    engine, _, _ = make_engine(monkeypatch, tmp_path, fake_cli)
    engine.cfg["general"]["approval_timeout"] = 0.1
    assert engine.agents["cline"].ask_user("execute", "Running rm x", "rm x") is False


def test_descriptions():
    assert describe_call({"kind": "execute", "title": "`terminal: npm test`"}) == "Running npm test"
    assert describe_call({"kind": "edit", "locations": [{"path": "/x/app.py"}]}) == "Editing app.py"
    assert describe_call({"kind": "think", "title": "Hmm"}) == ""
    assert model_id('["deepseek","chat"]', "Chat") == "deepseek/chat"
    assert model_id("auto(gemini x)", "auto") == "auto"


# ----------------------------------------------------------------- models on this computer
def test_where_each_agent_looks_for_a_local_model(tmp_path, servers):  # noqa: F811
    base = servers["ollama_url"]

    def one(kind, picked="ollama:qwen3.5:9b"):
        a = agent(kind, tmp_path, picked, local_models=servers)
        return a, a.build_args(None), a.extra_env(), a.local_value(*a.local)

    _, _, env, value = one("copilot")
    assert env["COPILOT_PROVIDER_BASE_URL"] == f"{base}/v1" and value == env["COPILOT_MODEL"] == "qwen3.5:9b"
    _, args, env, _ = one("qwen")
    assert args[-4:] == ["--openai-base-url", f"{base}/v1", "--model", "qwen3.5:9b"] and env["OPENAI_API_KEY"]
    _, args, _, value = one("droid")
    row = json.loads(Path(args[args.index("--settings") + 1]).read_text())["customModels"][0]
    assert (row["id"], row["model"], row["baseUrl"]) == (value, "qwen3.5:9b", f"{base}/v1")
    _, _, env, value = one("omp")
    assert env == {"OLLAMA_BASE_URL": base} and value == "ollama/qwen3.5:9b"
    _, _, env, value = one("omp", "lmstudio:google/gemma-4")
    assert env["LM_STUDIO_BASE_URL"] == f"{base}/v1" and value == "lm-studio/google/gemma-4"
    _, _, env, value = one("hermes")
    assert env["LM_BASE_URL"] == f"{base}/v1" and value == "lmstudio:qwen3.5:9b"
    _, args, env, value = one("dsh")
    provider = json.loads(Path(args[-1]).read_text())[0]["config"]["providers"]["heyagent"]
    assert {"id": "qwen3.5:9b"} in provider["models"] and provider["baseURL"] == f"{base}/v1"
    assert value == '["heyagent","qwen3.5:9b"]' and env["HEYAGENT_LOCAL_KEY"]


@pytest.mark.parametrize("kind", ["copilot", "qwen", "droid", "omp", "hermes", "dsh"])
def test_without_a_local_model_nothing_is_changed(tmp_path, kind):
    a = agent(kind, tmp_path)
    asks = ["--approval-mode=always-ask"] if kind == "omp" else []  # left alone it writes files without a question
    assert a.build_args(None) == [*a.acp_args, *asks] and a.extra_env() == {}


def test_cline_on_a_local_model(tmp_path, servers):  # noqa: F811
    env = agent("cline", tmp_path, "ollama:qwen3.5:9b", local_models=servers).extra_env()
    assert (env["CLINE_PROVIDER"], env["CLINE_MODEL"]) == ("ollama", "qwen3.5:9b")
    folder = Path(env["CLINE_DATA_DIR"]) / "settings"
    assert "qwen3.5:9b" in json.loads((folder / "models.json").read_text())["providers"]["ollama"]["models"]
    assert not (tmp_path / "cline-home").exists()  # yours stays as it is


# ----------------------------------------------------------------- Pi and OpenClaw
def program(tmp_path, name, code):
    file = tmp_path / name
    file.write_text(f"#!{sys.executable}\nimport json, os, sys\nargs = sys.argv[1:]\n{code}", encoding="utf-8")
    file.chmod(0o755)
    if sys.platform == "win32":  # pragma: no cover
        wrapper = tmp_path / f"{name}.cmd"
        wrapper.write_text(f'@"{sys.executable}" "{file}" %*\r\n')
        return str(wrapper)
    return str(file)


PI = """
def out(**x): print(json.dumps(x))
text = sys.stdin.read().strip().splitlines()[-1]
def say(kind, **x): out(type="message_update", assistantMessageEvent={"type": kind, **x})
out(type="session", id=args[args.index("--session-id") + 1])
if text == "fail":
    out(type="message_end", message={"role": "assistant", "stopReason": "error", "errorMessage": "No key"})
    sys.exit()
say("text_start"); say("text_delta", delta="Look"); say("text_delta", delta="ing.")
out(type="tool_execution_start", toolName="bash", args={"command": "npm test"})
say("text_start"); say("text_delta", delta="Done: " + text)
out(type="message_end", message={"role": "assistant", "stopReason": "stop"})
"""


def test_pi(tmp_path):
    a = agent("pi", tmp_path, command=program(tmp_path, "pi", PI), workdir=str(tmp_path))
    doing = []
    assert a.ask("hello", on_activity=doing.append) == "Looking. Done: hello"
    assert doing == ["Running npm test"]
    first = a.session_id
    a.ask("more")
    assert a.session_id == first
    with pytest.raises(AgentError, match="No key"):
        a.ask("fail")


def test_pi_asks_first_and_takes_a_local_model(tmp_path, servers):  # noqa: F811
    a = agent("pi", tmp_path, "lmstudio:google/gemma-4", local_models=servers)
    args, env = a.build_args(None), a.extra_env()
    assert args[args.index("--model") + 1] == "heyagent/google/gemma-4"
    assert env["HEYAGENT_LOCAL_URL"] == f"{servers['ollama_url']}/v1"
    assert json.loads(env["HEYAGENT_ASK"])[1:] == ["-m", "heyagent.approve"]
    assert "tool_call" in Path(args[args.index("--extension") + 1]).read_text()
    assert "HEYAGENT_ASK" not in agent("pi", tmp_path, approvals="off").extra_env()


def test_the_question_helper_always_answers_when_told(monkeypatch):
    import io

    call = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git status"}})
    monkeypatch.setenv("HEYAGENT_AGENT", "pi")
    out = io.StringIO()
    approve(io.StringIO(call), out)
    assert out.getvalue() == ""  # Claude Code goes by its own rules
    monkeypatch.setenv("HEYAGENT_APPROVE_ALWAYS_ANSWERS", "1")
    approve(io.StringIO(call), out)
    assert json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecision"] == "allow"


OPENCLAW = """
if "--local" not in args:
    sys.exit("connect ECONNREFUSED 127.0.0.1:18789")
open(os.path.join(os.path.dirname(__file__), "ids"), "a").write("id=" + args[args.index("--session-id") + 1])
text = open(args[args.index("--message-file") + 1], encoding="utf-8").read().strip().splitlines()[-1]
print("Some notice")
print(json.dumps({"payloads": [{"text": "You said: " + text}], "meta": {}}, indent=2))
"""


def test_openclaw_without_its_gateway(tmp_path):
    a = agent("openclaw", tmp_path, "ollama:qwen3.5:9b", command=program(tmp_path, "openclaw", OPENCLAW),
              workdir=str(tmp_path))
    assert a.ask("hello") == "You said: hello"
    first = a.session_id
    assert first and f"id={first}" in (tmp_path / "ids").read_text()  # the one it was really started with
    a.ask("more")
    assert a.session_id == first
    from heyagent import paths

    assert not list(paths.data_dir().glob("message-*"))  # what you said is not left lying around
    a._message = Path("m")
    assert a.build_args("s")[a.build_args("s").index("--model") + 1] == "ollama/qwen3.5:9b"


# ----------------------------------------------------------------- what they look like
def test_every_kind_of_agent_has_a_look():
    from heyagent.agents import AGENT_TYPES
    from heyagent.bubble.icons import ICONS
    from heyagent.bubble.model import TYPE_COLORS, TYPE_ICONS
    from heyagent.config import DEFAULTS
    from heyagent.speech.tts import DEFAULT_AGENT_VOICES, KOKORO_VOICES
    from heyagent.tui_widgets import INSTALL, TYPE_GLYPHS
    from heyagent.tui_widgets import TYPE_COLORS as TUI_COLORS

    page = (Path(__file__).parents[1] / "src/heyagent/web/static/model.js").read_text(encoding="utf-8")
    assert TUI_COLORS == TYPE_COLORS
    for kind in AGENT_TYPES:
        assert TYPE_ICONS[kind] in ICONS and TYPE_COLORS[kind] in page
        assert len(TYPE_GLYPHS[kind]) == 3 and (kind in INSTALL or kind == "anthropic")
    for name, cfg in DEFAULTS["agents"].items():
        assert cfg["voice"] == DEFAULT_AGENT_VOICES[name] and cfg["voice"] in KOKORO_VOICES
    assert len(build_agents({**DEFAULTS, "agents": {n: {**c, "only_if_installed": False}
                                                   for n, c in DEFAULTS["agents"].items()}}, SessionStore())) == 14

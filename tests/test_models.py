"""Picking the model an agent runs on, from every place that offers it."""

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from heyagent import cli, config, models
from heyagent.agents import build_agents
from heyagent.agents.base import without_flags
from heyagent.bubble.model import BubbleModel
from heyagent.models import Model, clean_id, local_models, server_url, short_name, split_local
from heyagent.sessions import SessionStore

from tests_helpers import make_engine
from test_engine_control import wait_for
from test_tui import FakeClient


@pytest.fixture(autouse=True)
def _alone(monkeypatch, tmp_path):
    """No settings of the computer the tests run on, and nothing listening on the usual ports."""
    for name in ("OLLAMA_HOST", "LM_API_TOKEN", "ANTHROPIC_MODEL", "OPENCODE_CONFIG_CONTENT", "KILO_CONFIG_CONTENT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-home"))
    monkeypatch.setenv("CLINE_DATA_DIR", str(tmp_path / "cline-home"))


@pytest.fixture
def servers():
    """Ollama and LM Studio in one: its address, as [local_models] settings."""
    pages = {
        "/api/tags": {"models": [
            {"name": "qwen3.5:9b", "details": {"parameter_size": "9B"}, "capabilities": ["completion", "tools"]},
            {"name": "nomic-embed-text:latest", "details": {}},
            {"name": "bge-m3", "capabilities": ["embedding"]},
            {"name": "glm-5:cloud", "details": {}},
            {"name": "rm -rf & x", "details": {}},
        ]},
        "/api/v0/models": {"data": [
            {"id": "google/gemma-4", "type": "llm", "state": "loaded", "quantization": "Q4_K_M"},
            {"id": "some-vectors", "type": "embeddings"},
        ]},
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            page = pages.get(self.path)
            body = json.dumps(page or {}).encode()
            self.send_response(200 if page else 404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    yield {"enabled": True, "ollama_url": url, "lmstudio_url": f"{url}/v1/"}
    server.shutdown()


OFF = {"enabled": True, "ollama_url": "http://127.0.0.1:1", "lmstudio_url": "http://127.0.0.1:1"}


def agent(name, tmp_path, picked="", **cfg):
    full = config.load(tmp_path / "none.toml")
    full["agents"] = {name: {**full["agents"][name], "only_if_installed": False, "picked_model": picked, **cfg}}
    return build_agents(full, SessionStore(tmp_path / "sessions.json"))[name]


# ----------------------------------------------------------------- names
def test_names():
    assert clean_id(" anthropic/claude-sonnet-5-5 ") == "anthropic/claude-sonnet-5-5"
    assert clean_id(None) == ""
    for bad in ("a b", "x&calc", "%PATH%", "--yolo", "a\nb", '"', "x" * 300):
        with pytest.raises(ValueError):
            clean_id(bad)
    assert split_local("ollama:qwen3.5:9b") == ("ollama", "qwen3.5:9b")
    assert split_local("opus") == ("", "opus")
    assert split_local("cline:x") == ("", "cline:x")
    assert short_name("lmstudio:google/gemma-4") == "gemma-4"
    assert short_name("anthropic/claude-sonnet-5-5") == "claude-sonnet-5-5"


def test_where_the_servers_are(monkeypatch):
    assert server_url("ollama") == "http://127.0.0.1:11434"
    assert server_url("lmstudio") == "http://127.0.0.1:1234"
    assert server_url("lmstudio", {"lmstudio_url": "http://box:9/v1/"}) == "http://box:9"
    for host, url in (("0.0.0.0", "http://127.0.0.1:11434"), (":5000", "http://127.0.0.1:5000"),
                      ("https://box.example", "https://box.example"), ("box:1", "http://box:1")):
        monkeypatch.setenv("OLLAMA_HOST", host)
        assert server_url("ollama") == url


def test_the_models_on_this_computer(servers):
    found = {m.id: m for m in local_models(servers)}
    assert list(found) == ["ollama:qwen3.5:9b", "ollama:glm-5:cloud", "lmstudio:google/gemma-4"]
    assert found["ollama:qwen3.5:9b"].about == "9B"
    assert "cloud" in found["ollama:glm-5:cloud"].about  # it does not stay on this computer
    assert found["lmstudio:google/gemma-4"].about == "Q4_K_M, loaded"
    assert local_models({**servers, "enabled": False}) == []
    assert local_models(OFF) == []


# ----------------------------------------------------------------- agents
def test_the_picked_model_wins(tmp_path):
    a = agent("codex", tmp_path, extra_args=["-m", "old", "--search", "--model=older"], model="from-file")
    assert a.model == "from-file"
    assert a.extra_args == ["-m", "old", "--search", "--model=older"]  # yours, as long as nothing is picked
    a.pick_model("gpt-6.2-sol")
    assert a.model == "gpt-6.2-sol"
    assert a.extra_args == ["--search"]
    a.pick_model("")
    assert a.model == "from-file"
    assert without_flags(["-m", "x", "y"], "-m") == ["y"]


@pytest.mark.parametrize("name, model, wanted", [
    ("claude", "opus", ["--model", "opus"]),
    ("codex", "gpt-6.2-sol", ["--model", "gpt-6.2-sol"]),
    ("gemini", "flash", ["--model", "flash"]),
    ("opencode", "anthropic/claude-sonnet-5-5", ["--model", "anthropic/claude-sonnet-5-5"]),
    ("kilo", "kilo/auto", ["--model", "kilo/auto"]),
])
def test_the_model_reaches_the_cli(tmp_path, name, model, wanted):
    args = agent(name, tmp_path, model).build_args("s1")
    assert " ".join(wanted) in " ".join(args)
    assert "--model" not in agent(name, tmp_path).build_args(None)


def test_claude_on_a_local_model(tmp_path, servers):
    a = agent("claude", tmp_path, "ollama:qwen3.5:9b", local_models=servers)
    args, env = a.build_args(None), a.extra_env()
    assert args[args.index("--model") + 1] == "qwen3.5:9b"
    assert env["ANTHROPIC_BASE_URL"] == servers["ollama_url"]
    assert env["ANTHROPIC_API_KEY"] == ""  # your real key never goes to another server
    assert env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] == "qwen3.5:9b"
    assert "ANTHROPIC_BASE_URL" not in agent("claude", tmp_path, "opus").extra_env()


def test_claude_goes_back_to_its_default_in_a_running_conversation(tmp_path):
    a = agent("claude", tmp_path, "opus")
    a.pick_model("")
    args = a.build_args("s1")
    assert args[args.index("--model") + 1] == "default"  # a resumed session would stay on opus
    assert "--model" not in a.build_args(None)


def test_codex_on_a_local_model(tmp_path, servers):
    a = agent("codex", tmp_path, "lmstudio:google/gemma-4", local_models=servers)
    args = " ".join(a.build_args(None))
    assert "model_provider=" in args and "--model google/gemma-4" in args


@pytest.mark.parametrize("name, variable", [("opencode", "OPENCODE_CONFIG_CONTENT"), ("kilo", "KILO_CONFIG_CONTENT")])
def test_opencode_and_kilo_on_a_local_model(tmp_path, servers, monkeypatch, name, variable):
    monkeypatch.setenv(variable, json.dumps({"theme": "mine"}))
    a = agent(name, tmp_path, "ollama:qwen3.5:9b", local_models=servers)
    settings = json.loads(a.extra_env()[variable])
    assert settings["theme"] == "mine"
    assert servers["ollama_url"] in json.dumps(settings) and "qwen3.5:9b" in json.dumps(settings)


def test_gemini_says_that_it_can_not(tmp_path):
    a = agent("gemini", tmp_path)
    with pytest.raises(ValueError, match="Gemini can't run on models from Ollama"):
        a.pick_model("ollama:qwen3.5:9b")
    assert a.model == "" and a.local_models() == []


@pytest.mark.parametrize("name", ["claude", "codex"])
def test_local_models_get_a_conversation_of_their_own(tmp_path, name):
    a = agent(name, tmp_path)
    a.sessions.set(name, "cloud-1")
    assert "separate conversation" in a.pick_model("ollama:qwen3.5:9b")
    assert a.session_id is None
    a.sessions.set(a.session_key, "local-1")
    assert a.pick_model("ollama:gpt-oss:20b") == ""  # the same server: it goes on
    assert a.session_id == "local-1"
    a.pick_model("")
    assert a.session_id == "cloud-1"
    a.sessions.reset(name)
    a.pick_model("ollama:qwen3.5:9b")
    assert a.session_id is None  # "forget it" means all of it


def test_an_agent_that_is_not_installed_can_stay_away(tmp_path):
    cfg = config.load(tmp_path / "none.toml")
    cfg["agents"]["kilo"]["command"] = "no-such-program-here"
    assert "kilo" not in build_agents(cfg, SessionStore(tmp_path / "s.json"))
    (tmp_path / "c.toml").write_text('[agents.kilo]\ncommand = "no-such-program-here"\n', encoding="utf-8")
    assert "kilo" in build_agents(config.load(tmp_path / "c.toml"), SessionStore(tmp_path / "s.json"))


# ----------------------------------------------------------------- the engine
@pytest.fixture
def engine(monkeypatch, tmp_path, fake_cli, servers):
    monkeypatch.setattr(config, "DEFAULTS", {**config.DEFAULTS, "local_models": servers})
    e, bus, _ = make_engine(monkeypatch, tmp_path, fake_cli)
    e.seen = []
    bus.subscribe(e.seen.append)
    yield e
    e.stop()


def of(engine, kind):
    return [ev for ev in engine.seen if ev["type"] == kind]


def test_picking_a_model_is_shown_and_remembered(engine, tmp_path):
    engine._handle_command({"cmd": "set_model", "agent": "codex", "model": "ollama:qwen3.5:9b"})
    assert wait_for(lambda: of(engine, "snapshot"))
    row = next(a for a in of(engine, "snapshot")[-1]["agents"] if a["name"] == "codex")
    assert (row["model"], row["model_name"]) == ("ollama:qwen3.5:9b", "qwen3.5:9b")
    assert "Codex now uses qwen3.5:9b" in of(engine, "log")[-1]["message"]
    assert config.load(tmp_path / "none.toml")["agents"]["codex"]["picked_model"] == "ollama:qwen3.5:9b"

    engine._handle_command({"cmd": "set_model", "agent": "gemini", "model": "ollama:qwen3.5:9b"})
    assert wait_for(lambda: of(engine, "error"))
    assert engine.agents["gemini"].model == ""


def test_the_list_of_models(engine, monkeypatch):
    asked = []
    monkeypatch.setattr(engine.agents["codex"], "own_models", lambda: asked.append(1) or [Model("gpt-6.2-sol", "Sol")])
    engine._handle_command({"cmd": "models", "agent": "codex"})
    assert wait_for(lambda: len(of(engine, "models")) == 2)
    first, last = of(engine, "models")
    assert first["loading"] and not last["loading"]  # what is known at once, then the rest
    assert [m["id"] for m in last["models"]][-2:] == ["lmstudio:google/gemma-4", "gpt-6.2-sol"]

    engine._handle_command({"cmd": "models", "agent": "codex"})
    assert wait_for(lambda: len(of(engine, "models")) == 3)
    assert asked == [1]  # its own list is kept for a while
    engine._handle_command({"cmd": "models", "agent": "codex", "refresh": True})
    assert wait_for(lambda: len(asked) == 2)


# ----------------------------------------------------------------- terminal, bubble, command line
FOUND = [{"id": "ollama:qwen3.5:9b", "label": "qwen3.5:9b", "about": "9B", "group": "Ollama"},
         {"id": "opus", "label": "Opus", "about": "For most work", "group": ""},
         {"id": "sonnet", "label": "Sonnet", "about": "", "group": ""}]


def test_the_picker_in_the_terminal():
    from heyagent.tui import HeyAgentApp
    from heyagent.tui_models import ModelScreen

    async def run():
        client = FakeClient()
        app = HeyAgentApp(client)
        async with app.run_test() as pilot:
            await pilot.press("f3")
            await pilot.pause()
            assert isinstance(app.screen, ModelScreen)
            assert client.sent[-1] == {"cmd": "models", "agent": "claude"}
            app.handle_event({"type": "models", "agent": "claude", "model": "", "models": FOUND, "loading": False,
                              "local_servers": ["ollama", "lmstudio"]})
            await pilot.press(*"sonn", "enter")
            await pilot.pause()
            assert client.sent[-1] == {"cmd": "set_model", "agent": "claude", "model": "sonnet"}
            assert not isinstance(app.screen, ModelScreen)

            await pilot.press("f3", *"claude-next", "enter")  # one it does not list
            await pilot.pause()
            assert client.sent[-1] == {"cmd": "set_model", "agent": "claude", "model": "claude-next"}

            await pilot.press("f3", *"a b", "enter")  # nothing to pick
            await pilot.pause()
            assert client.sent[-1]["cmd"] == "models"
            client.close()

    asyncio.run(run())


def test_the_menu_of_the_bubble():
    m = BubbleModel()
    m.connect({"agents": [{"name": "claude", "label": "Claude Code", "type": "claude-code", "model": "opus-9",
                           "model_name": "opus-9"}], "selected": "claude", "state": "idle"})
    assert m.model_menu() == [("", [("", "Default"), ("opus-9", "opus-9")])]  # until the answer is there
    m.apply({"type": "models", "agent": "claude", "model": "opus-9", "models": FOUND})
    assert dict(m.model_menu())["Ollama"] == [("ollama:qwen3.5:9b", "qwen3.5:9b")]
    assert dict(m.model_menu())["Claude Code"] == [("opus", "Opus"), ("sonnet", "Sonnet")]


def test_heyagent_models(tmp_path, monkeypatch, capsys, servers):
    monkeypatch.setattr(config, "DEFAULTS", {**config.DEFAULTS, "local_models": servers})
    (tmp_path / "none.toml").write_text("", encoding="utf-8")
    base = ["--config", str(tmp_path / "none.toml"), "models"]
    assert cli.main([*base, "claude"]) == 0
    out = capsys.readouterr().out
    assert "ollama:qwen3.5:9b" in out and "Opus" in out
    assert cli.main([*base, "claude", "opus"]) == 0
    assert "now uses opus" in capsys.readouterr().out
    assert cli.main([*base]) == 0
    assert "opus" in capsys.readouterr().out
    assert cli.main([*base, "claude", "default"]) == 0
    assert config.load(tmp_path / "none.toml")["agents"]["claude"].get("picked_model", "") == ""
    assert cli.main([*base, "claude", "a b"]) == 1


def test_labels_cover_every_server():
    for cls in {type(a) for a in build_agents(config.load(), SessionStore()).values()}:
        assert set(cls.local_servers) <= set(models.LOCAL_LABELS)

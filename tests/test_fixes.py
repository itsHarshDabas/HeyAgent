"""Regression tests for: Kokoro dtype crash, repeated error toasts, the hang after a denied
permission, wake-word reliability and speech-recognition tuning."""

import asyncio
import os
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from heyagent import config
from heyagent.control import ControlServer
from heyagent.speech import tts as tts_mod
from heyagent.speech.audio import Speaker
from heyagent.speech.stt import clean_transcript, prepare_audio

SRC = str(Path(__file__).resolve().parents[1] / "src")


def _wait(pred, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


# --------------------------------------------------------------------------- Kokoro dtype crash
class _Input:
    def __init__(self, name, type_):
        self.name, self.type = name, type_


class StrictSession:
    """Behaves like onnxruntime: refuses inputs whose dtype differs from the model's."""

    def __init__(self, inputs):
        self.inputs = [_Input(n, t) for n, t in inputs]
        self.fed = None

    def get_inputs(self):
        return self.inputs

    def run(self, output_names, feed):
        want = {"tensor(float)": np.float32, "tensor(int64)": np.int64, "tensor(int32)": np.int32}
        for i in self.inputs:
            if feed[i.name].dtype != want[i.type]:
                raise RuntimeError(f"[ONNXRuntimeError] : 2 : INVALID_ARGUMENT : Unexpected input data type. "
                                   f"Actual: (tensor({feed[i.name].dtype})) , expected: ({i.type})")
        self.fed = feed
        return [np.zeros(2400, np.float32)]


class OldKokoro:
    """What kokoro-onnx 0.4.7 to 0.5.0 do: int32 speed for models with an `input_ids` input."""

    def __init__(self, sess):
        self.sess = sess

    def create(self, text, voice, speed, lang):
        names = [i.name for i in self.sess.get_inputs()]
        if "input_ids" in names:
            feed = {"input_ids": np.zeros((1, 5), np.int64), "style": np.zeros((1, 256), np.float32),
                    "speed": np.array([speed], dtype=np.int32)}
        else:
            feed = {"tokens": np.zeros((1, 5), np.int64), "style": np.zeros((1, 256), np.float32),
                    "speed": np.ones(1, dtype=np.float32) * speed}
        return self.sess.run(None, feed)[0], 24000


@pytest.mark.parametrize("token_input", ["input_ids", "tokens"])
def test_kokoro_any_version_any_model(token_input):
    sess = StrictSession([(token_input, "tensor(int64)"), ("style", "tensor(float)"), ("speed", "tensor(float)")])
    k = OldKokoro(sess)
    if token_input == "input_ids":
        with pytest.raises(RuntimeError, match="INVALID_ARGUMENT"):
            k.create("hi", "af_heart", 1.05, "en-us")  # the bug from the screenshot
    t = tts_mod.KokoroTTS("af_heart", 1.05)
    t._kokoro = k
    t._session = tts_mod._wrap_kokoro_session(k)
    audio, sr = t.synth("Hello there.")
    assert sr == 24000 and audio.dtype == np.float32 and len(audio) == 2400
    assert sess.fed["speed"].dtype == np.float32
    assert sess.fed["speed"][0] == pytest.approx(1.05)  # not truncated to 1 by the int32 cast


def test_kokoro_wrapper_casts_to_integer_speed_models_too():
    sess = StrictSession([("tokens", "tensor(int64)"), ("style", "tensor(float)"), ("speed", "tensor(int32)")])
    wrapped = tts_mod._TypedSession(sess)
    wrapped.run(None, {"tokens": np.zeros((1, 3), np.int32), "style": np.zeros((1, 256), np.float64),
                       "speed": np.array([1.0], np.float32)})
    assert sess.fed["tokens"].dtype == np.int64 and sess.fed["speed"].dtype == np.int32


# --------------------------------------------------------------------------- repeated toasts
class BrokenTTS(tts_mod.TTS):
    def synth(self, text, voice=None):
        raise RuntimeError("[ONNXRuntimeError] : 2 : INVALID_ARGUMENT : boom")


class NullPlayer:
    playing = threading.Event()

    def play(self, audio, sr):
        return True

    def stop(self):
        pass


def test_tts_failure_is_reported_once_not_per_sentence():
    events = []
    sp = Speaker(BrokenTTS(), NullPlayer(), on_event=lambda kind, **d: events.append((kind, d)))
    for i in range(6):
        sp.say(f"Sentence number {i}.")
    sp.wait(5)
    errors = [d for k, d in events if k == "error"]
    assert len(errors) == 1 and "TTS failed" in errors[0]["message"]
    assert not sp.busy  # failed sentences don't leave the speaker stuck "speaking"


def test_tui_does_not_repeat_the_same_error_toast():
    sys.path.insert(0, str(Path(__file__).parent))
    from test_tui import FakeClient

    from heyagent.tui import HeyAgentApp

    async def run():
        client = FakeClient()
        app = HeyAgentApp(client)
        toasts = []
        async with app.run_test() as pilot:
            app.notify = lambda *a, **k: toasts.append(a)  # type: ignore[method-assign]
            for _ in range(5):
                app.handle_event({"type": "error", "message": "TTS failed: boom"})
            app.handle_event({"type": "error", "message": "Something else"})
            await pilot.pause()
            client.close()
        return toasts

    toasts = asyncio.run(run())
    assert len(toasts) == 2


# --------------------------------------------------------------------------- denied permission
CLAUDE_WITH_HOOK = r'''#!{python}
# Acts like Claude Code: before a web search it runs the PreToolUse hook and obeys its answer.
import json, os, subprocess, sys
prompt = json.loads(sys.stdin.readline())["message"]["content"].strip()
sid = "sess-1"
print(json.dumps({{"type": "system", "subtype": "init", "session_id": sid}}), flush=True)
if "weather" in prompt:
    payload = {{"tool_name": "WebSearch", "tool_input": {{"query": "weather today"}}}}
    env = dict(os.environ, PYTHONPATH={src!r})
    out = subprocess.run([sys.executable, "-m", "heyagent.approve"], input=json.dumps(payload),
                         capture_output=True, text=True, env=env).stdout
    decision = json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out.strip() else "none"
    reply = "Search " + decision + "."
else:
    reply = "You said " + prompt + "."
print(json.dumps({{"type": "assistant", "session_id": sid, "message": {{"content": [{{"type": "text", "text": reply}}]}}}}), flush=True)
print(json.dumps({{"type": "result", "subtype": "success", "result": reply, "session_id": sid, "is_error": False}}), flush=True)
'''


@pytest.fixture
def live(monkeypatch, tmp_path, fake_cli):
    from tests_helpers import make_engine

    script = tmp_path / "claude_hook.py"
    script.write_text(CLAUDE_WITH_HOOK.format(python=sys.executable, src=SRC))
    script.chmod(0o755)
    engine, bus, fake = make_engine(monkeypatch, tmp_path, fake_cli)
    engine.agents["claude"].command = str(script)
    server = ControlServer(bus, engine.command, engine.snapshot, port=0)
    server.start()
    t = threading.Thread(target=engine.run, daemon=True)
    t.start()
    yield engine, bus
    engine.stop()
    t.join(timeout=5)
    server.close()


def _replies(bus):
    return [e["text"] for e in list(bus.history) if e.get("type") == "transcript" and e.get("role") == "agent"]


@pytest.mark.skipif(os.name == "nt", reason="shebang fake CLI")
def test_after_denying_web_search_the_next_request_still_goes_through(live):
    engine, bus = live
    engine.command({"cmd": "text", "agent": "claude", "text": "what's the weather today"})
    assert _wait(lambda: engine._approvals), "web search should ask for permission"
    assert engine._approvals[0]["tool"] == "WebSearch"
    engine.command({"cmd": "approval_decide", "id": engine._approvals[0]["id"], "decision": "deny"})
    assert _wait(lambda: "Search deny." in _replies(bus))
    engine.command({"cmd": "text", "agent": "claude", "text": "tell me a joke"})
    assert _wait(lambda: "You said tell me a joke." in _replies(bus))
    assert not engine._approvals


@pytest.mark.skipif(os.name == "nt", reason="shebang fake CLI")
def test_typing_while_a_permission_question_is_open_answers_it(live):
    engine, bus = live
    engine.command({"cmd": "text", "agent": "claude", "text": "what's the weather today"})
    assert _wait(lambda: engine._approvals)
    engine.command({"cmd": "text", "agent": "claude", "text": "no, just guess"})
    assert _wait(lambda: "Search deny." in _replies(bus))
    engine.command({"cmd": "text", "agent": "claude", "text": "what's the weather today"})
    assert _wait(lambda: engine._approvals)
    engine.command({"cmd": "text", "agent": "claude", "text": "yes go ahead"})
    assert _wait(lambda: "Search allow." in _replies(bus))


def test_typed_non_answer_denies_and_passes_the_words_on(monkeypatch, tmp_path, fake_cli):
    from tests_helpers import make_engine

    engine, bus, _ = make_engine(monkeypatch, tmp_path, fake_cli)
    engine._approvals.append({"id": "r1", "agent": "claude", "tool": "WebSearch", "summary": "Searching the web"})
    engine._handle_command({"cmd": "text", "agent": "claude", "text": "use the docs folder instead"})
    res = [e for e in bus.history if e.get("type") == "approval_result"][-1]
    assert res["decision"] == "deny" and "use the docs folder instead" in res["message"]
    assert not engine._approvals


def test_questions_left_behind_by_a_finished_turn_are_cleared(monkeypatch, tmp_path, fake_cli):
    from tests_helpers import make_engine

    engine, bus, _ = make_engine(monkeypatch, tmp_path, fake_cli)
    engine._approvals += [{"id": "a", "agent": "claude", "tool": "Bash"}, {"id": "b", "agent": "codex", "tool": "Bash"}]
    engine._handle_command({"cmd": "turn_done", "agent": "claude"})
    assert [a["id"] for a in engine._approvals] == ["b"]
    assert any(e.get("type") == "approval_result" and e.get("id") == "a" and e["decision"] == "timeout"
               for e in bus.history)


def test_web_search_goes_through_the_voice_approval_hook():
    import re

    from heyagent.approve import HOOK_MATCHER

    for tool in ("WebSearch", "WebFetch", "Bash", "Edit", "mcp__github__create_pr"):
        assert re.fullmatch(HOOK_MATCHER, tool), tool
    assert not re.fullmatch(HOOK_MATCHER, "Read")


def test_tui_shows_a_question_that_was_open_before_it_connected():
    sys.path.insert(0, str(Path(__file__).parent))
    from test_tui import FakeClient

    from heyagent.tui import ApprovalScreen, HeyAgentApp

    async def run():
        client = FakeClient()
        client.hello["approval"] = {"id": "r9", "agent": "claude", "label": "Claude Code", "tool": "WebSearch",
                                    "summary": "Searching the web for weather", "detail": ""}
        app = HeyAgentApp(client)
        async with app.run_test() as pilot:
            await pilot.pause()
            assert isinstance(app.screen, ApprovalScreen)
            await pilot.press("n")
            await pilot.pause()
            assert client.sent[-1] == {"cmd": "approval_decide", "id": "r9", "decision": "deny"}
            # The daemon confirms; the card must not close anything else (like the main screen).
            app.handle_event({"type": "approval_result", "id": "r9", "decision": "deny"})
            await pilot.pause()
            assert not isinstance(app.screen, ApprovalScreen) and len(app.screen_stack) == 1
            await pilot.press(*"hello", "enter")
            assert client.sent[-1] == {"cmd": "text", "agent": "claude", "text": "hello"}
            client.close()

    asyncio.run(run())


# --------------------------------------------------------------------------- speech recognition
def test_quiet_audio_is_brought_up_and_dc_removed():
    t = np.linspace(0, 1, 16000, dtype=np.float32)
    quiet = 0.02 * np.sin(2 * np.pi * 220 * t) + 0.01
    out = prepare_audio(quiet)
    assert abs(float(out.mean())) < 1e-3
    assert 0.15 < float(np.abs(out).max()) <= 0.71
    loud = 0.8 * np.sin(2 * np.pi * 220 * t)
    assert np.allclose(prepare_audio(loud), loud, atol=1e-3)
    assert prepare_audio(np.zeros(0, np.float32)).size == 0


def test_prompt_echo_is_dropped_but_names_are_kept():
    hint = "A voice call with the AI assistants Claude, Codex and Gemini."
    assert clean_transcript("A voice call with the AI assistants Claude, Codex and Gemini.", hint) == ""
    assert clean_transcript("Hey Claude.", hint) == "Hey Claude."
    assert clean_transcript("Codex", hint) == "Codex"


def test_engine_primes_whisper_with_agent_names(monkeypatch, tmp_path, fake_cli):
    from tests_helpers import make_engine

    engine, _, _ = make_engine(monkeypatch, tmp_path, fake_cli)
    hint = engine.stt_hint()
    for name in ("Claude", "Codex", "Gemini", "OpenCode", "Cline"):
        assert name in hint


def test_better_defaults_and_old_untouched_config_lines_follow_them(tmp_path):
    cfg = config.load(tmp_path / "none.toml")
    assert cfg["stt"]["model"] == "small.en" and cfg["stt"]["wake_model"] == "small.en"
    old = tmp_path / "old.toml"
    old.write_text(
        "[audio]\nvad_threshold = 0.010\nsilence_ms = 700\n\n[stt]\nbackend = \"faster-whisper\"\n"
        "model = \"base.en\"            # \"small.en\" is more accurate, \"tiny.en\" is lighter\n",
        encoding="utf-8",
    )
    cfg = config.load(old)
    assert cfg["stt"]["model"] == "small.en"
    assert cfg["audio"]["vad_threshold"] == 0.008 and cfg["audio"]["silence_ms"] == 800
    custom = tmp_path / "custom.toml"
    custom.write_text("[stt]\nmodel = \"base.en\"\n[audio]\nvad_threshold = 0.02\n", encoding="utf-8")
    cfg = config.load(custom)
    assert cfg["stt"]["model"] == "base.en" and cfg["audio"]["vad_threshold"] == 0.02  # edited: respected
    # The shipped template loads and uses the new defaults
    tpl = tmp_path / "tpl.toml"
    config.write_template(tpl)
    assert config.load(tpl)["stt"]["model"] == "small.en"


def test_faster_whisper_gets_the_hint_and_drops_non_speech(monkeypatch):
    from heyagent.speech.stt import FasterWhisperSTT

    class Seg:
        def __init__(self, text, nsp=0.0, lp=-0.2):
            self.text, self.no_speech_prob, self.avg_logprob = text, nsp, lp

    seen = {}

    class Model:
        def transcribe(self, audio, **kw):
            seen.update(kw, dtype=audio.dtype)
            return iter([Seg(" Hey Claude,"), Seg(" what's up?"), Seg(" Thanks for watching", 0.9, -1.5)]), None

    s = FasterWhisperSTT()
    s._model = Model()
    s.hint = "A voice call with the AI assistants Claude."
    assert s.transcribe(np.full(8000, 0.01, np.float32)) == "Hey Claude, what's up?"
    assert seen["initial_prompt"] == s.hint and seen["beam_size"] == 5 and seen["dtype"] == np.float32


def test_tui_survives_the_daemon_hanging_up_while_it_closes():
    sys.path.insert(0, str(Path(__file__).parent))
    from test_tui import FakeClient

    from heyagent.tui import HeyAgentApp

    async def run():
        client = FakeClient()
        app = HeyAgentApp(client)
        async with app.run_test() as pilot:
            await pilot.pause()
            for w in list(app.query("#stage-label")):
                await w.remove()  # what teardown does, in the order that raced on Windows
            app._disconnected()
            app._render_dynamic()
            assert app.state == "offline"
            client.close()

    asyncio.run(run())


def test_an_old_daemon_left_running_across_an_update_is_restarted(monkeypatch):
    from heyagent import __version__, daemon

    calls = []
    state = {"version": "0.2.0"}
    monkeypatch.setattr(daemon, "running_version", lambda: state["version"])
    monkeypatch.setattr(daemon, "stop_daemon", lambda timeout=10.0: calls.append("stop") or True)
    monkeypatch.setattr(daemon, "start_background", lambda cfg=None: calls.append("start") or 42)
    assert daemon.ensure_current(log=lambda m: None) == 42 and calls == ["stop", "start"]
    calls.clear()
    state["version"] = ""  # 0.2.0 and older don't report a version at all
    daemon.ensure_current(log=lambda m: None)
    assert calls == ["stop", "start"]
    calls.clear()
    state["version"] = __version__
    assert daemon.ensure_current(log=lambda m: None) == 0 and calls == []
    state["version"] = None  # nothing running: just start
    daemon.ensure_current(log=lambda m: None)
    assert calls == ["start"]

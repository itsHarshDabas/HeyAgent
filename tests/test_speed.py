"""Being fast without getting anything wrong: programs started early or kept open, speech recognized while
the pause runs, and speaking as soon as there is something to say."""

import json
import os
import sys
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from heyagent import team
from heyagent.agents.base import MESSAGE_END, TurnCancelled
from heyagent.agents.claude_code import ClaudeCodeAgent
from heyagent.agents.codex import CodexAgent
from heyagent.sessions import SessionStore
from heyagent.speech import stt as stt_mod
from heyagent.speech.audio import SentenceBuffer
from heyagent.speech.stt import STT, FasterWhisperSTT
from tests_helpers import make_engine


def wait(check, timeout=8.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.01)
    return False


def pid(agent):
    return agent._ready.popen.pid if agent._ready else None


@pytest.fixture
def claude(fake_cli, tmp_path):
    a = ClaudeCodeAgent("claude", {"command": fake_cli("claude"), "workdir": str(tmp_path), "approvals": "off"},
                        SessionStore(tmp_path / "s.json"))
    yield a
    a.shutdown()


# ------------------------------------------------------------------ one process for many turns
def test_claude_stays_open_between_turns(claude):
    assert "one" in claude.ask("one")
    first = pid(claude)
    assert first and "two" in claude.ask("two")
    assert pid(claude) == first


def test_a_turn_uses_the_process_that_was_started_early(claude):
    claude.prepare()
    ready = pid(claude)
    claude.prepare()  # once is enough
    assert ready and pid(claude) == ready
    claude.ask("hello")
    assert pid(claude) == ready


@pytest.mark.parametrize("change", [
    lambda a: a.extra_args.append("--other"),
    lambda a: a.cfg.update(approval_timeout=5),  # only in the environment
    lambda a: a.new_session(),
    lambda a: a.sessions.set("claude", "another"),
])
def test_other_settings_or_another_session_need_another_process(claude, change):
    claude.ask("one")
    first = pid(claude)
    change(claude)
    assert "two" in claude.ask("two")
    assert pid(claude) not in (None, first)


def test_a_session_used_in_a_terminal_is_read_again(claude, tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cc"))
    claude.ask("one")
    first = pid(claude)
    f = tmp_path / "cc" / "projects" / "-x" / "sess-123.jsonl"
    f.parent.mkdir(parents=True)
    f.write_text("{}")
    os.utime(f, (time.time() - 60, time.time() - 60))
    claude.ask("two")
    assert pid(claude) == first
    os.utime(f, (time.time() + 60, time.time() + 60))
    claude.ask("three")
    assert pid(claude) != first


def test_what_a_waiting_process_says_is_never_the_next_answer(claude):
    claude.ask("one")
    ready = claude._ready
    # It starts a turn by itself.
    ready.send(json.dumps({"message": {"content": "nobody asked"}}) + "\n", last=False)
    assert wait(lambda: ready._lines.qsize() >= 5)
    assert "two" in claude.ask("two")
    assert claude._ready is not ready


def test_a_process_that_died_while_waiting_is_replaced(claude):
    claude.ask("one")
    claude._ready.kill()
    claude._ready.popen.wait(5)
    assert "two" in claude.ask("two")


def test_idle_processes_are_closed(claude, monkeypatch):
    claude.ask("one")
    popen = claude._ready.popen
    claude.close_idle(in_call=False)
    assert claude._ready is not None  # you may call again soon
    monkeypatch.setattr("heyagent.agents.base.KEEP_OPEN_S", 0)
    claude.close_idle(in_call=True)
    assert claude._ready is not None
    claude.close_idle(in_call=False)
    assert claude._ready is None and popen.wait(5) is not None


def test_keep_ready_can_be_turned_off(claude):
    claude.keep_ready = False
    claude.prepare()
    assert claude._ready is None and "one" in claude.ask("one") and claude._ready is None


def test_codex_is_started_early_but_not_kept(fake_cli, tmp_path):
    a = CodexAgent("codex", {"command": fake_cli("codex"), "workdir": str(tmp_path)}, SessionStore(tmp_path / "s.json"))
    a.prepare()
    popen = a._ready.popen
    assert a.ask("run the tests").startswith("You said: run the tests")
    assert popen.poll() == 0 and a._ready is None
    a.prepare()
    popen = a._ready.popen
    a.close_idle(in_call=False)
    assert a._ready is None and popen.wait(5) is not None


def test_stopping_ends_the_open_process_and_the_next_turn_works(tmp_path):
    script = tmp_path / "slow.py"
    script.write_text(f"""#!{sys.executable}
import json, sys, time
for line in sys.stdin:
    if "slow" in line:
        time.sleep(30)
    print(json.dumps({{"type": "result", "result": "Done.", "session_id": "s"}}), flush=True)
""")
    if os.name == "nt":
        pytest.skip("uses a shebang script")
    script.chmod(0o755)
    a = ClaudeCodeAgent("claude", {"command": str(script), "workdir": str(tmp_path), "approvals": "off"},
                        SessionStore(tmp_path / "s.json"))
    assert a.ask("hi") == "Done."
    result = []

    def slow():
        try:
            a.ask("slow")
        except TurnCancelled as e:
            result.append(e)

    t = threading.Thread(target=slow)
    t.start()
    assert wait(lambda: a._proc is not None)
    a.cancel()
    t.join(5)
    assert result and a._ready is None
    assert a.ask("hi") == "Done."
    a.shutdown()


# ------------------------------------------------------------------ recognizing speech in the pause
class LocalSTT(STT):
    local = True

    def __init__(self, text="what is new?"):
        self.text, self.calls = text, []

    def transcribe(self, audio, sample_rate=16000, hint=None):
        self.calls.append((len(audio), hint))
        return self.text


def voice(level, ms):
    sign = np.where(np.arange(480) % 2, 1, -1).astype(np.float32)
    return [sign * level for _ in range(ms // 30)]


@pytest.fixture
def ears(monkeypatch, tmp_path, fake_cli):
    e, _, _ = make_engine(monkeypatch, tmp_path, fake_cli)
    e._stt = e._wake_stt = LocalSTT()
    e.active, e.sent = "claude", []
    e._submit = e.sent.append
    e._prepare = lambda name: e.prepared.append(name)
    e.prepared = []

    def hear(frames):
        """What the loop does with frames, without its clock."""
        for f in frames:
            ev = e.segmenter.feed(f)
            if ev is None:
                e._transcribe_early()
                if e._early:
                    e._early._done.wait(5)
            elif ev.kind == "end" and ev.audio is not None:
                e._on_utterance(ev.audio)
    e.hear = hear
    return e


def test_speech_is_recognized_once_and_before_the_pause_is_over(ears):
    ears.hear(voice(0.2, 900) + voice(0.001, 600))
    assert len(ears._stt.calls) == 1 and not ears.sent  # the text is there, but your turn isn't over yet
    ears.hear(voice(0.001, 300))
    assert ears.sent == ["what is new?"] and len(ears._stt.calls) == 1


def test_talking_on_after_a_pause_uses_everything_you_said(ears):
    ears.hear(voice(0.2, 900) + voice(0.001, 500))
    ears._stt.text = "what is new in the tests?"
    ears.hear(voice(0.2, 900) + voice(0.001, 900))
    assert ears.sent == ["what is new in the tests?"]
    first, second = (n for n, _ in ears._stt.calls)
    assert second > first + 16000


def test_a_paid_recognizer_is_not_used_for_guesses(ears):
    ears._stt.local = False
    ears.hear(voice(0.2, 900) + voice(0.001, 700))
    assert not ears._stt.calls
    ears.hear(voice(0.001, 200))
    assert ears.sent and len(ears._stt.calls) == 1


def test_an_approval_still_hears_the_answer_with_its_own_hint(ears):
    ears._approvals = [{"id": "1", "agent": "claude", "tool": "Bash"}]
    ears._stt.text = "Yes."
    ears.hear(voice(0.2, 600) + voice(0.001, 600))
    assert ears._approvals  # "yes ... but wait" gets the whole pause
    ears.hear(voice(0.001, 300))
    assert not ears._approvals and len(ears._stt.calls) == 1 and "Yes" in ears._stt.calls[0][1]


def test_the_agent_starts_as_soon_as_its_name_is_recognized(ears):
    ears.active = None
    ears._stt.text = "Hey Codex, run the tests."
    ears.hear(voice(0.2, 900) + voice(0.001, 700))
    assert ears.prepared == ["codex"] and ears.active is None


# ------------------------------------------------------------------ less silence for Whisper
class Model:
    def __init__(self, *answers):
        self.answers, self.runs = list(answers), []

    def transcribe(self, audio, **options):
        self.runs.append((self.frames, options.get("max_new_tokens")))
        return iter(self.answers.pop(0)), None


def seg(text, logprob=-0.2, ratio=1.0):
    return SimpleNamespace(text=text, avg_logprob=logprob, compression_ratio=ratio, no_speech_prob=0.0)


@pytest.mark.parametrize("first,text,runs", [
    (seg("Run the tests."), "Run the tests.", 1),
    (seg("Hey Claude. Hey Claude."), "The standard way.", 2),
    (seg("Hm.", logprob=-1.4), "The standard way.", 2),
    (seg("la la la la la", ratio=3.0), "The standard way.", 2),
])
def test_a_doubtful_quick_result_is_done_again_the_standard_way(monkeypatch, first, text, runs):
    model = Model([first], [seg("The standard way.")])
    monkeypatch.setattr(stt_mod, "_load_whisper", lambda name, **k: model)
    s = FasterWhisperSTT()
    assert s.transcribe(np.ones(32000, np.float32) * 0.2) == text
    assert [frames for frames, _ in model.runs] == [2000, None][:runs]


def test_long_speech_gets_the_whole_window(monkeypatch):
    model = Model([seg("Long.")])
    monkeypatch.setattr(stt_mod, "_load_whisper", lambda name, **k: model)
    assert FasterWhisperSTT().transcribe(np.ones(16000 * 18, np.float32) * 0.2) == "Long."
    assert model.runs == [(None, None)]


# ------------------------------------------------------------------ speaking sooner
def test_a_long_first_sentence_starts_at_a_comma():
    long = "I looked at the settings file, and the port is still the old one because nobody ever changed it."
    for size in (1, 5, 1000):
        sb = SentenceBuffer()
        out = [s for i in range(0, len(long), size) for s in sb.push(long[i:i + size])] + sb.flush()
        assert out == [long[:30], long[31:]], size
    sb = SentenceBuffer()
    assert sb.push("Short one here. " + long + " ") == ["Short one here.", long]  # only the first sentence
    for whole in ("Sure, that works.", "It was released on Thursday, 24 December, 2026 and that is the newest version of it."):
        sb = SentenceBuffer()
        assert sb.push(whole + " ") + sb.flush() == [whole]


def test_a_message_before_a_tool_is_spoken_right_away(monkeypatch, tmp_path, fake_cli):
    engine, _, fake = make_engine(monkeypatch, tmp_path, fake_cli)
    engine.active = "claude"
    spoken_during = []

    def ask(text, on_chunk, on_activity):
        on_chunk("One sec.")
        on_chunk(MESSAGE_END)
        wait(lambda: fake.spoken)
        spoken_during.extend(t for t, _ in fake.spoken)
        on_chunk("All done.")
        return "One sec. All done."

    engine._run_turn(SimpleNamespace(name="claude", label="Claude", session_id="s", ask=ask), "go")
    assert spoken_during == ["One sec."]


def test_streamed_text_after_a_message_to_an_agent_is_for_the_user_again():
    reply = team.Reply({"codex": "codex"}, whole=False)
    out = "".join(reply.feed(c) for c in "Asking.\n@codex: Look") + reply.end_message()
    out += "".join(reply.feed(c) for c in "My part is done.") + reply.finish()
    assert out == "Asking.\nMy part is done."
    assert reply.shown == "Asking. My part is done." and [x.text for x in reply.letters] == ["Look"]


# ------------------------------------------------------------------ "one sec" only when it is slow
def fillers(monkeypatch, tmp_path, fake_cli, after, answer_when):
    """What is played when the agent answers once `answer_when(tts)` is true."""
    engine, bus, tts = make_engine(monkeypatch, tmp_path, fake_cli)
    engine.cfg["general"].update(thinking_filler_after=after, thinking_fillers=["One sec."])
    engine.active, engine.state = "claude", "thinking"
    played = []
    bus.subscribe(lambda e: played.append(e["text"]) if e["type"] == "speaking" else None)

    def ask(text, on_chunk, on_activity):
        assert wait(lambda: answer_when(tts, played))
        on_chunk("Here it is.")
        return "Here it is."

    synth = tts.synth

    def slow(text, voice=None):
        out = synth(text, voice)
        time.sleep(0.3 if text == "One sec." else 0)
        return out
    tts.synth = slow
    engine._run_turn(SimpleNamespace(name="claude", label="Claude", session_id="s", ask=ask), "go")
    assert wait(lambda: "Here it is." in played and not engine.speaker.busy)
    time.sleep(0.4)
    return played


def test_a_quick_reply_has_no_filler(monkeypatch, tmp_path, fake_cli):
    assert fillers(monkeypatch, tmp_path, fake_cli, 0.3, lambda tts, played: True) == ["Here it is."]


def test_a_filler_overtaken_by_the_reply_is_not_played(monkeypatch, tmp_path, fake_cli):
    in_the_making = lambda tts, played: tts.spoken  # noqa: E731
    assert fillers(monkeypatch, tmp_path, fake_cli, 0.05, in_the_making) == ["Here it is."]


def test_a_slow_reply_still_gets_one(monkeypatch, tmp_path, fake_cli):
    assert fillers(monkeypatch, tmp_path, fake_cli, 0.05, lambda tts, played: played) == ["One sec.", "Here it is."]

"""Bugs found by reading through the whole project (1.1.0). One test per bug, named after what a
user would have noticed."""

import base64
import io
import json
import os
import re
import socket
import sys
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from heyagent import cli, config, paths
from heyagent.agents import TurnCancelled, build_agents
from heyagent.agents.activity import describe_tool
from heyagent.agents.base import session_gone
from heyagent.agents.claude_code import ClaudeCodeAgent
from heyagent.approve import HOOK_MATCHER, needs_approval, only_looks
from heyagent.approve import main as hook_main
from heyagent.control import ControlClient, ControlServer, daemon_running
from heyagent.engine import classify_approval
from heyagent.events import EventBus
from heyagent.sessions import SessionStore
from heyagent.speech.audio import CODE_ON_SCREEN, Player, SentenceBuffer, Speaker, speakable
from heyagent.speech.vad import Segmenter
from heyagent.speech.wake import is_end_phrase, match_wake
from tests_helpers import make_engine


def wait(pred, timeout=8.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


def script(tmp_path, name, body):
    """A fake agent CLI that runs `body` (Python), usable on every OS."""
    py = tmp_path / f"{name}.py"
    py.write_text("import json, os, sys, time\n" + body, encoding="utf-8")
    if os.name == "nt":  # pragma: no cover
        cmd = tmp_path / f"{name}.cmd"
        cmd.write_text(f'@"{sys.executable}" "{py}" %*\r\n')
        return str(cmd)
    sh = tmp_path / name
    sh.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{py}" "$@"\n')
    sh.chmod(0o755)
    return str(sh)


def claude(tmp_path, body, **cfg):
    store = SessionStore(tmp_path / "s.json")
    return ClaudeCodeAgent("claude", {"command": script(tmp_path, "agent", body), "workdir": str(tmp_path),
                                      "approvals": "off", **cfg}, store), store


class Blocking:
    """An agent whose turns last until the test says so."""

    computer_use = False
    session_id = "s"
    type_name = "fake"
    session_key, model, picked, local_servers = "fake", "", "", ()
    permission = ""

    def permissions(self):
        return []

    def __init__(self, name, reply="Done."):
        self.name, self.label, self.reply = name, name.title(), reply
        self.wake_words = [name]
        self.go = threading.Event()
        self.asked = []
        self.cancelled = False

    def ask(self, text, on_chunk=None, on_activity=None):
        self.asked.append(text)
        assert self.go.wait(8)
        if self.cancelled:
            raise TurnCancelled(self.name)
        on_chunk(self.reply)
        return self.reply

    def cancel(self):
        self.cancelled = True
        self.go.set()

    def check(self):
        return True, "ok"


@pytest.fixture
def engine(monkeypatch, tmp_path, fake_cli):
    e, bus, fake = make_engine(monkeypatch, tmp_path, fake_cli)
    e.events = []
    bus.subscribe(e.events.append)
    e.fake_tts = fake
    return e


@pytest.fixture
def running(engine):
    """The engine with its loop running, without a microphone."""
    t = threading.Thread(target=engine.run, daemon=True)
    t.start()
    yield engine
    engine.stop()
    t.join(5)


def kinds(engine, kind):
    return [e for e in engine.events if e["type"] == kind]


# ------------------------------------------------------------------ approvals


def test_windows_powershell_commands_are_asked_about():
    """Claude Code runs commands with its PowerShell tool on Windows. The hook didn't match it, so every
    command was refused without a question."""
    matches = re.compile(HOOK_MATCHER).search  # Claude Code matches a pattern anywhere in the name
    for tool in ("Bash", "PowerShell", "Monitor", "Write", "Edit", "WebSearch", "mcp__cua__click"):
        assert matches(tool), tool
    for tool in ("TodoWrite", "Read", "BashOutput", "Grep"):
        assert not matches(tool), tool
    assert needs_approval({"tool_name": "PowerShell", "tool_input": {"command": "Remove-Item x"}})
    assert describe_tool("PowerShell", {"command": "npm test"}) == "Running npm test"


def test_the_hook_starts_without_a_shell():
    """`"python.exe" -m heyagent.approve` is a syntax error in PowerShell."""
    settings = json.loads(ClaudeCodeAgent.approval_settings_file().read_text(encoding="utf-8"))
    hook = settings["hooks"]["PreToolUse"][0]["hooks"][0]
    assert '"' not in hook["command"] and hook["args"] == ["-m", "heyagent.approve"]


@pytest.mark.parametrize("command, tool, looks", [
    ("ls -la", "Bash", True), ("git status", "Bash", True), ("git log -3", "Bash", True), ("git branch", "Bash", True),
    ("lsof -i", "Bash", False), ("lsattr x", "Bash", False), ("git branch -D main", "Bash", False),
    ("git diff --output=x", "Bash", False), ("git push", "Bash", False), ("git", "Bash", False),
    ("ls\nrm -rf x", "Bash", False), ("cat a & rm b", "Bash", False), ("cat <(rm b)", "Bash", False),
    ("echo $(rm b)", "Bash", False), ("ls; rm b", "Bash", False), ("", "Bash", False),
    ("Get-ChildItem src", "PowerShell", True), ("dir", "PowerShell", True), ("Get-Content a.txt", "PowerShell", True),
    ("git status", "PowerShell", True), ("Get-Process | Stop-Process", "PowerShell", False),
    ("Get-ChildItem | Remove-Item", "PowerShell", False), ("Set-Content a b", "PowerShell", False),
])
def test_only_plain_reading_commands_skip_the_question(command, tool, looks):
    assert only_looks(command, tool) is looks
    assert needs_approval({"tool_name": tool, "tool_input": {"command": command}}) is not looks


@pytest.mark.parametrize("text, decision", [
    ("I always say no to that", "deny"), ("don't always do that", "deny"), ("no, don't ask again", "deny"),
    ("not this time", "deny"), ("yes, but ask me every time", "allow"), ("not always, just this once", "allow"),
    ("just this once", "allow"), ("always", "always"), ("don't ask me again", "always"), ("yes, every time", "always"),
    ("yes to all of it for the rest of the call", "always"), ("ask me every time", None),
])
def test_always_is_only_heard_when_it_was_meant(text, decision):
    assert classify_approval(text) == decision


def test_hook_reads_utf8_whatever_the_code_page(monkeypatch):
    seen = {}
    monkeypatch.setattr("heyagent.approve.ask_daemon", lambda data, *a, **k: seen.update(data))
    raw = json.dumps({"tool_name": "Bash", "tool_input": {"command": "echo ‘é’ > ñ.txt"}}, ensure_ascii=False)
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw.encode()), encoding="cp1252"))
    assert hook_main(stdout=io.StringIO()) == 0
    assert seen["tool_input"]["command"] == "echo ‘é’ > ñ.txt"


def test_always_ends_with_the_call_for_every_agent(engine):
    engine._always = {"claude": {"Bash"}, "codex": {"Bash"}}
    engine.active = "codex"
    engine._handle_command({"cmd": "hangup"})
    assert not any(engine._always.values())


# ------------------------------------------------------------------ the call


def test_a_message_for_another_agent_waits_and_reaches_that_agent(running):
    claude_, codex = Blocking("claude"), Blocking("codex")
    running.agents.update(claude=claude_, codex=codex)
    running.command({"cmd": "text", "agent": "claude", "text": "refactor it"})
    assert wait(lambda: claude_.asked)
    running.command({"cmd": "text", "agent": "codex", "text": "run the tests"})
    running.command({"cmd": "text", "agent": "codex", "text": "and lint"})
    assert wait(lambda: len(running._queue) == 2)
    claude_.go.set()
    codex.go.set()
    assert wait(lambda: codex.asked)
    assert codex.asked == ["run the tests\nand lint"] and claude_.asked == ["refactor it"]
    said = [e["text"] for e in kinds(running, "transcript") if e["role"] == "user"]
    assert said == ["refactor it", "run the tests", "and lint"]  # each shown once


def test_hanging_up_stops_the_voice_and_drops_queued_messages(engine):
    stops = []
    engine.speaker.stop = lambda: stops.append(1)
    engine.active, engine._turn_seq, engine._queue = "claude", 3, [("claude", "and then")]
    engine._handle_command({"cmd": "hangup"})
    assert stops and engine._hushed_turn == 3 and not engine._queue and engine.active is None
    assert kinds(engine, "dequeued")[0]["dropped"] is True


def test_switching_agents_silences_the_one_you_leave(engine):
    stops = []
    engine.speaker.stop = lambda: stops.append(1)
    engine.active = "claude"
    engine._handle_command({"cmd": "talk", "agent": "codex"})
    assert stops and engine.active == "codex"


def test_state_is_speaking_while_the_agent_talks_and_still_works(engine):
    engine.active, engine._turn_agent = "claude", Blocking("claude")
    engine._tick_state()
    assert engine.state == "thinking"
    engine.speaker._voicing = True
    engine._tick_state()
    assert engine.state == "speaking"
    engine.speaker._voicing = False
    engine._tick_state()
    assert engine.state == "thinking"


class LoopMic:
    """Yields the given levels forever (or stops, like a microphone that was pulled out)."""

    def __init__(self, level=0.001, frames=None):
        self.level, self.frames, self.started, self.stopped = level, frames, False, False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def read(self, timeout=0.1):
        time.sleep(0.002)
        if self.frames is not None:
            if self.frames <= 0:
                return None
            self.frames -= 1
        return np.full(480, self.level, np.float32)

    def silent_for(self):
        return 10.0 if self.frames is not None and self.frames <= 0 else 0.0


def test_muting_does_not_freeze_the_state_or_end_the_call(engine, monkeypatch):
    monkeypatch.setattr("heyagent.engine.Microphone", lambda *a, **k: LoopMic())
    engine.audio_enabled = True
    engine.cfg["general"]["conversation_timeout"] = 0.2
    agent = engine.agents["claude"] = Blocking("claude")
    t = threading.Thread(target=engine.run, daemon=True)
    t.start()
    engine.command({"cmd": "text", "agent": "claude", "text": "hi"})
    assert wait(lambda: engine.state == "thinking")
    engine.command({"cmd": "mute", "value": True})
    agent.go.set()
    assert wait(lambda: engine.state == "listening")
    time.sleep(0.5)
    assert engine.active == "claude"
    engine.stop()
    t.join(5)


def test_no_microphone_is_not_the_end(engine, monkeypatch):
    """Without a microphone the daemon quit at once. Now it says so, takes typing, and picks one up later."""
    mics = []

    def make(*a, **k):
        mic = LoopMic()
        if not mics:
            mic.start = lambda: (_ for _ in ()).throw(OSError("Error querying device -1"))
        mics.append(mic)
        return mic

    monkeypatch.setattr("heyagent.engine.Microphone", make)
    monkeypatch.setattr("heyagent.engine.rescan_devices", lambda: True)
    monkeypatch.setattr("heyagent.engine.MIC_RETRY_S", 0.1)
    engine.audio_enabled = True
    t = threading.Thread(target=engine.run, daemon=True)
    t.start()
    assert wait(lambda: any("microphone is back" in e["message"] for e in kinds(engine, "log")))
    assert [e["message"] for e in kinds(engine, "error")][0].startswith("No microphone: Error querying device")
    assert engine.snapshot()["mic"] is True
    engine.stop()
    t.join(5)


def test_unplugged_microphone_is_reported_and_reopened(engine, monkeypatch):
    mics = [LoopMic(frames=5), LoopMic()]
    left = list(mics)
    monkeypatch.setattr("heyagent.engine.Microphone", lambda *a, **k: left.pop(0))
    monkeypatch.setattr("heyagent.engine.rescan_devices", lambda: True)
    engine.audio_enabled = True
    t = threading.Thread(target=engine.run, daemon=True)
    t.start()
    assert wait(lambda: engine.mic is mics[1])
    assert mics[0].stopped and any("stopped working" in e["message"] for e in kinds(engine, "error"))
    engine.stop()
    t.join(5)


def test_a_bad_command_does_not_end_the_daemon(running, monkeypatch):
    monkeypatch.setattr("heyagent.config.save_pref", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    running.command({"cmd": "set_voice", "agent": "claude", "voice": "v1"})
    running.command({"cmd": "text", "agent": "claude", "text": 5})
    junk_wav = base64.b64encode(b"RIFFjunk").decode()
    running.command({"cmd": "audio", "data": junk_wav})
    running.command({"cmd": "select", "agent": "codex"})
    assert wait(lambda: running.selected == "codex")
    assert len(kinds(running, "error")) == 3


def test_phone_talks_to_the_agent_it_shows(engine, monkeypatch):
    monkeypatch.setattr("heyagent.speech.remote_audio.decode", lambda *a: np.zeros(1600, np.float32))
    engine._on_utterance = lambda audio: None
    engine.active = "claude"
    engine._handle_command({"cmd": "audio", "agent": "codex", "data": "x"})
    assert engine.active == "codex"


def test_stop_ends_the_work_without_an_apology(running):
    agent = running.agents["claude"] = Blocking("claude")
    running.command({"cmd": "text", "agent": "claude", "text": "rewrite everything"})
    assert wait(lambda: agent.asked)
    running.command({"cmd": "stop", "cancel": True})
    assert wait(lambda: kinds(running, "cancelled"))
    time.sleep(0.1)
    assert not kinds(running, "error") and not any("Sorry" in s for s, _ in running.fake_tts.spoken)


def test_heard_something_ends_even_when_it_was_nothing(engine, monkeypatch):
    levels = [0.001] * 20 + [0.05] * 4 + [0.001] * 60  # a cough
    mic = LoopMic()
    mic.read = lambda timeout=0.1: np.full(480, levels.pop(0), np.float32) if levels else time.sleep(0.01)
    monkeypatch.setattr("heyagent.engine.Microphone", lambda *a, **k: mic)
    engine.audio_enabled = True
    t = threading.Thread(target=engine.run, daemon=True)
    t.start()
    assert wait(lambda: kinds(engine, "user_quiet"))
    assert kinds(engine, "user_speaking") and kinds(engine, "user_quiet")[0]["transcribing"] is False
    engine.stop()
    t.join(5)


NAMES = {"claude": ["claude", "cloud"], "codex": ["codex"], "opencode": ["open code", "opencode"]}


@pytest.mark.parametrize("text", ["make a cloud diagram", "use a cloud function", "a cloud would help",
                                  "okay cloud functions are better", "he said hey codex", "say hi claude to them"])
def test_a_request_in_a_call_is_not_taken_for_a_wake_word(text):
    assert match_wake(text, NAMES, ["hey", "hi", "okay", "ok", "a"], in_call=True) is None


def test_names_still_switch_agents_in_a_call():
    for text, agent in {"Hey Codex, run the tests": "codex", "Okay Claude, your turn": "claude",
                        "hey cloud": "claude", "heycodex do it": "codex", "Hi open code.": "opencode"}.items():
        assert match_wake(text, NAMES, ["hey", "hi", "okay", "ok", "a"], in_call=True).agent == agent, text


def test_a_cloud_in_the_middle_of_a_sentence_does_not_wake():
    greetings = config.DEFAULTS["wake"]["greetings"]
    assert match_wake("what a cloud", NAMES, greetings) is None
    assert match_wake("A cloud, open the repo", NAMES, greetings).agent == "claude"  # "Hey Claude", misheard


def test_do_not_hang_up_keeps_the_call():
    phrases = config.DEFAULTS["general"]["end_phrases"]
    assert not is_end_phrase("please don't hang up", phrases) and not is_end_phrase("don't stop listening", phrases)
    assert is_end_phrase("okay hang up", phrases) and is_end_phrase("not now, bye", phrases)


def test_bye_on_its_own_is_heard():
    from heyagent.speech.stt import clean_transcript

    assert clean_transcript(" Bye.") == "Bye."
    assert clean_transcript("Thank you.") == ""


# ------------------------------------------------------------------ agents


GONE = '''
if "--resume" in sys.argv:
    print(json.dumps({"type": "result", "subtype": "error_during_execution", "is_error": True, "session_id": "dead",
                      "errors": ["No conversation found with session ID: dead"]}))
    sys.exit(1)
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "Hi!", "session_id": "new"}))
'''


def test_a_deleted_session_starts_over_instead_of_failing_forever(tmp_path):
    agent, store = claude(tmp_path, GONE)
    store.set("claude", "dead")
    notes = []
    assert agent.ask("hello", on_activity=notes.append) == "Hi!"
    assert store.get("claude") == "new" and any("new session" in n for n in notes)


def test_every_cli_wording_for_a_lost_session_is_known():
    for text in ("No conversation found with session ID: x", "no rollout found for thread id x", "Session not found",
                 "Invalid session identifier \"x\"", "session abc does not exist", "Unknown session x"):
        assert session_gone(text), text
    for text in ("rate limit reached for this session", "file not found", "API error: overloaded"):
        assert not session_gone(text), text


def test_error_result_shows_the_reason(tmp_path):
    agent, _ = claude(tmp_path, 'print(json.dumps({"type": "result", "is_error": True, "subtype": "error_max_turns",'
                                '"errors": ["Reached the limit of 3 turns"]}))')
    with pytest.raises(Exception, match="limit of 3 turns"):
        agent.ask("x")


def test_a_cli_that_quits_at_once_says_why(tmp_path):
    agent, _ = claude(tmp_path, 'sys.stdin.close(); sys.stderr.write("Please run claude login"); sys.exit(1)')
    with pytest.raises(Exception, match="claude login"):
        agent.ask("x" * 500_000)


def test_a_turn_that_takes_too_long_says_so(tmp_path):
    agent, _ = claude(tmp_path, "time.sleep(30)", timeout=0.7)
    start = time.monotonic()
    with pytest.raises(Exception, match="longer than 0.7 seconds"):
        agent.ask("x")
    assert time.monotonic() - start < 10


def test_stopping_an_agent_ends_the_programs_it_started(tmp_path):
    """On Windows only the .cmd wrapper was ended, and the agent worked on behind it."""
    beat = tmp_path / "beat"
    child = f"import time\nwhile True:\n open({str(beat)!r}, 'a').write('x'); time.sleep(0.05)"
    agent, _ = claude(tmp_path, f"import subprocess; subprocess.Popen([sys.executable, '-c', {child!r}]).wait()")
    result = []

    def ask():
        try:
            agent.ask("x")
        except Exception as e:
            result.append(e)

    t = threading.Thread(target=ask, daemon=True)
    t.start()
    assert wait(lambda: beat.exists() and beat.stat().st_size)
    agent.cancel()
    t.join(10)
    assert isinstance(result[0], TurnCancelled)
    time.sleep(0.3)
    size = beat.stat().st_size
    time.sleep(0.4)
    assert beat.stat().st_size == size


def test_new_session_during_a_turn_sticks(tmp_path):
    body = 'time.sleep(0.6); print(json.dumps({"type": "result", "result": "ok", "session_id": "old"}))'
    agent, store = claude(tmp_path, body)
    t = threading.Thread(target=lambda: agent.ask("x"))
    t.start()
    time.sleep(0.2)
    agent.new_session()
    t.join(8)
    assert store.get("claude") is None


def test_one_wake_word_may_be_a_plain_string():
    agents = build_agents({"agents": {"j": {"type": "codex", "wake_words": "Jarvis"}}}, SessionStore())
    assert agents["j"].wake_words == ["jarvis"]


# ------------------------------------------------------------------ daemon and windows attached to it


def test_a_window_that_stops_reading_does_not_block_the_voice():
    bus = EventBus()
    server = ControlServer(bus, lambda c: None, lambda: {}, port=0)
    server.start()
    stuck = ControlClient()
    ok = ControlClient()
    try:
        got = []
        threading.Thread(target=lambda: got.extend(ok.events()), daemon=True).start()
        start = time.monotonic()
        for i in range(400):
            bus.emit("log", message="x" * 20_000, i=i)  # far more than a socket buffers
        assert time.monotonic() - start < 3
        assert wait(lambda: len(got) == 400)
    finally:
        stuck.close()
        ok.close()
        server.close()


def test_history_is_the_conversation_not_its_noise():
    bus = EventBus()
    bus.emit("transcript", role="user", text="hi")
    for _ in range(500):
        bus.emit("partial", text="x")
        bus.emit("level", value=0.1)
    seen = []
    _, past = bus.subscribe_with_history(seen.append, 80)
    assert [e["type"] for e in past] == ["transcript"]


def test_a_stranger_on_our_port_does_not_hang_us(monkeypatch):
    monkeypatch.setattr("heyagent.control.HELLO_TIMEOUT", 0.3)
    with socket.create_server(("127.0.0.1", 0)) as s:  # accepts, never answers
        paths.control_path().write_text(json.dumps({"port": s.getsockname()[1], "token": "t", "pid": 1}))
        start = time.monotonic()
        assert daemon_running() is False
        assert time.monotonic() - start < 3
    for text in ("", "{}", "[]", '{"port": "x"}'):
        paths.control_path().write_text(text)
        assert daemon_running() is False


def test_resetting_a_session_from_the_command_line_reaches_the_daemon(tmp_path):
    path = tmp_path / "s.json"
    daemon = SessionStore(path)
    daemon.set("claude", "a")
    daemon.set("codex", "b")
    SessionStore(path).reset("claude")  # `heyagent sessions reset claude`
    assert daemon.get("claude") is None
    daemon.bump("codex")
    assert SessionStore(path).all().keys() == {"codex"}


def test_a_damaged_sessions_file_is_ignored(tmp_path):
    path = tmp_path / "s.json"
    path.write_text('["not", "a", "dict"]')
    assert SessionStore(path).all() == {}


def test_a_second_daemon_is_refused(monkeypatch, capsys):
    monkeypatch.setattr("heyagent.control.daemon_running", lambda: True)
    monkeypatch.setattr("heyagent.daemon.run_foreground", lambda *a, **k: pytest.fail("started a second one"))
    assert cli.main(["run"]) == 1
    assert "already running" in capsys.readouterr().out


# ------------------------------------------------------------------ settings


def test_config_mistakes_are_explained(tmp_path, capsys):
    f = tmp_path / "c.toml"
    f.write_text('[agents.claude]\nworkdir = "C:\\Users\\me"\n')
    assert cli.main(["--config", str(f), "voices"]) == 1
    err = capsys.readouterr().err
    assert "There is a mistake in" in err and "C:/Users" in err
    f.write_text('agents = "claude"\n')
    assert cli.main(["--config", str(f), "voices"]) == 1
    assert cli.main(["--config", str(tmp_path / "nope.toml"), "voices"]) == 1
    assert "no config file" in capsys.readouterr().err


def test_a_voice_saved_for_a_removed_agent_is_harmless():
    config.save_pref(["agents", "jarvis", "voice"], "bm_george")
    config.save_pref(["agents", "claude", "voice"], "bm_fable")
    cfg = config.load()
    assert "jarvis" not in cfg["agents"] and cfg["agents"]["claude"]["voice"] == "bm_fable"


def test_single_phrases_do_not_need_brackets(tmp_path):
    f = tmp_path / "c.toml"
    f.write_text('[general]\nend_phrases = "over and out"\n')
    assert config.load(f)["general"]["end_phrases"] == ["over and out"]


def test_voices_lists_every_agent_that_shares_one(tmp_path, capsys):
    f = tmp_path / "c.toml"
    f.write_text('[agents.codex]\nvoice = "af_heart"\n')
    cli.main(["--config", str(f), "voices"])
    assert "<- claude, codex" in capsys.readouterr().out


# ------------------------------------------------------------------ speech


def test_code_is_not_read_aloud():
    sb = SentenceBuffer()
    said = []
    for part in ["Here is the fix:\n``", "`python\nimport os\nprint(os.", "name)\n`", "``\nThat should do it. ",
                 "```\nmore()\n```\nBye now."]:
        said += sb.push(part)
    said += sb.flush()
    assert said == ["Here is the fix:", CODE_ON_SCREEN, "That should do it.", "Bye now."]


def test_an_unclosed_code_block_stays_silent():
    sb = SentenceBuffer()
    assert sb.push("Try this one:\n```sh\nnpm test\nnpm run build\n") == ["Try this one:", CODE_ON_SCREEN]
    assert sb.flush() == []


def test_numbers_and_names_are_not_split_by_streaming():
    sb = SentenceBuffer()
    said = sb.push("It is version 3.") + sb.push("14 now. ") + sb.push("See example.") + sb.push("com today.")
    assert " ".join(said + sb.flush()) == "It is version 3.14 now. See example.com today."


def test_emphasis_marks_are_not_spoken():
    assert speakable("This is *really* good, _trust me_, 2 * 3 * 4 and snake_case_name") == \
        "This is really good, trust me, 2 * 3 * 4 and snake_case_name"


class SlowTTS:
    name = "slow"
    voices = {}

    def __init__(self):
        self.go = threading.Event()

    def synth(self, text, voice=None):
        self.go.wait(5)
        return np.zeros(10, np.float32), 16000


def test_interrupting_a_sentence_that_is_still_being_made_ends_the_talking():
    tts = SlowTTS()
    player = SimpleNamespace(playing=threading.Event(), play=lambda a, sr: True, stop=lambda: None)
    sp = Speaker(tts, player)
    sp.say("A long sentence.")
    assert sp.busy
    sp.stop()
    assert not sp.busy
    sp.say("New one.")
    tts.go.set()
    assert wait(lambda: not sp.busy)


def test_a_stop_just_before_playing_is_not_lost(monkeypatch):
    class Stream:
        aborted = False

        def __init__(self, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def write(self, x):
            pytest.fail("played after stop")

        def abort(self):
            Stream.aborted = True

    monkeypatch.setattr("heyagent.speech.audio._sd", lambda: SimpleNamespace(OutputStream=Stream))
    p = Player()
    p.arm()
    p.stop()
    assert p.play(np.ones(24000, np.float32), 24000) is False and Stream.aborted


def test_a_fan_does_not_deafen_the_wake_word():
    rng = np.random.default_rng(3)
    seg = Segmenter()

    def feed(level, n):
        return [e for e in (seg.feed((rng.standard_normal(480) * level).astype(np.float32)) for _ in range(n)) if e]

    feed(0.002, 60)
    feed(0.03, 200)  # a fan starts, well above the bar, and stays on
    assert not seg.in_speech and seg.noise > 0.02
    events = feed(0.2, 30) + feed(0.03, 40)
    assert [e.kind for e in events] == ["start", "end"] and events[1].audio is not None


def test_a_long_sentence_is_not_taken_for_a_fan():
    rng = np.random.default_rng(4)
    seg = Segmenter()
    events = []
    for i in range(330):  # ~10 s of syllables, never quite silent
        level = 0.02 + 0.1 * abs(np.sin(i / 4))
        events.append(seg.feed((rng.standard_normal(480) * level).astype(np.float32)))
    assert [e.kind for e in events if e] == ["start"] and seg.in_speech


def test_a_broken_phone_recording_is_a_plain_error():
    from heyagent.speech.remote_audio import decode

    for raw in (b"RIFF", b"RIFF\x00\x00\x00\x00WAVEjunk"):
        with pytest.raises(ValueError, match="phone"):
            decode(base64.b64encode(raw).decode())


def test_a_cut_off_voice_download_is_not_kept(monkeypatch, tmp_path):
    from heyagent.speech import tts

    class Response(io.BytesIO):
        headers = {"Content-Length": "4000000"}

    logs = []
    monkeypatch.setattr(tts.urllib.request, "urlopen", lambda url, timeout: Response(b"x" * 2_500_000))
    with pytest.raises(RuntimeError, match="Could not download"):
        tts._download("https://example.invalid/m", tmp_path / "m.onnx", logs.append)
    assert not list(tmp_path.glob("m.onnx*")) and any("%" in line for line in logs)

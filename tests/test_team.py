"""Agents working together: messages between them, and everything that keeps that from running away."""

import threading
import time

import pytest
from test_engine_control import make_engine, wait_for

from heyagent import team
from heyagent.agents.base import Agent, AgentError, TurnCancelled


class Scripted(Agent):
    """An agent whose replies come from a function of (what it is told, how many turns it had)."""

    chunk_joiner = " "

    def __init__(self, old, reply, installed=True):
        super().__init__(old.name, old.cfg, old.sessions)
        self.type_name = old.type_name
        self.workdir = old.workdir
        self.reply = reply
        self.installed = installed
        self.told = []
        self.stopped = threading.Event()

    def ask(self, text, on_chunk=None, on_activity=None):
        self.stopped.clear()
        self.told.append(text)
        out = self.reply(text, len(self.told)) if callable(self.reply) else self.reply
        if isinstance(out, Exception):
            raise out
        if out is None:  # busy until someone stops it
            assert self.stopped.wait(10)
            raise TurnCancelled("stopped")
        for piece in out if isinstance(out, list) else [out]:
            if on_chunk:
                on_chunk(piece)
        return self.chunk_joiner.join(out) if isinstance(out, list) else out

    def cancel(self):
        self.stopped.set()

    def check(self):
        return self.installed, "ok"


@pytest.fixture
def call(monkeypatch, tmp_path, fake_cli):
    """A running engine; `call(claude=..., codex=...)` sets what the agents answer."""
    engine, bus, voice = make_engine(monkeypatch, tmp_path, fake_cli)
    thread = threading.Thread(target=engine.run, daemon=True)

    class Call:
        def __init__(self):
            self.engine, self.bus, self.voice = engine, bus, voice

        def __call__(self, _team=None, **replies):
            engine.cfg["team"].update(_team or {})
            for name, reply in replies.items():
                engine.agents[name] = Scripted(engine.agents[name], reply)
            for name in set(engine.agents) - set(replies):
                engine.agents[name] = Scripted(engine.agents[name], "Not me.", installed=False)
            thread.start()
            return self

        def say(self, text, agent="claude"):
            engine.command({"cmd": "text", "agent": agent, "text": text})

        def of(self, type_, **match):
            return [e for e in list(bus.history) if e["type"] == type_ and all(e.get(k) == v for k, v in match.items())]

        def told(self, name):
            return engine.agents[name].told

        def quiet(self, turns):
            """Wait until exactly this many turns ran and nothing follows."""
            total = lambda: sum(len(a.told) for a in engine.agents.values())  # noqa: E731
            assert wait_for(lambda: total() >= turns and engine._turn_agent is None and not engine._exchanges
                            and engine._commands.empty()), (total(), engine._exchanges)
            time.sleep(0.3)
            assert total() == turns

        def heard(self):
            wait_for(lambda: not engine.speaker.busy, 3)
            return " ".join(text for text, _ in voice.spoken)

    yield Call()
    engine.stop()
    if thread.is_alive():
        thread.join(5)


# ------------------------------------------------------------------ who is meant


def names(engine, text, me="claude"):
    return team.named(text, engine.agents, me)


def test_named_agents(monkeypatch, tmp_path, fake_cli):
    engine, _, _ = make_engine(monkeypatch, tmp_path, fake_cli)
    assert names(engine, "Have Codex review this, then let Gemini test it") == ["codex", "gemini"]
    assert names(engine, "what does Claude think?") == []  # itself
    assert names(engine, "what did Claude Code's last run say", me="codex") == ["claude"]
    assert names(engine, "ask open code to do it") == ["opencode"]
    # Misheard names count after "ask", ordinary words don't.
    assert names(engine, "ask codecs to look") == ["codex"]
    assert names(engine, "deploy it to the cloud in Germany", me="codex") == []
    assert names(engine, "rename codex-old and my-codex") == []
    assert team.everyone("ask the others") and team.everyone("work together on this")
    assert not team.everyone("add another test to the other file")


def test_a_name_wins_over_the_label_of_another_agent(monkeypatch, tmp_path, fake_cli):
    engine, _, _ = make_engine(monkeypatch, tmp_path, fake_cli)
    engine.agents["jarvis"] = Scripted(engine.agents["codex"], "")
    engine.agents["jarvis"].name, engine.agents["jarvis"].label = "jarvis", "Claude (API)"
    assert names(engine, "ask Claude", me="codex") == ["claude"]


# --------------------------------------------------------------- finding messages

KNOWN = {"codex": "codex", "claude": "claude", "claude code": "claude", "gemini": "gemini"}


@pytest.mark.parametrize("text, shown, letters", [
    ("I'll ask Codex.\n@codex: Review src/a.py", "I'll ask Codex.", [("codex", "Review src/a.py")]),
    ("On it. @codex: Look.\n\nTwo lines.", "On it.", [("codex", "Look.\n\nTwo lines.")]),
    ("Asking both.\n@codex: One.\n@gemini: Two.", "Asking both.", [("codex", "One."), ("gemini", "Two.")]),
    ("Ok.\n**@Claude Code:** Fix it", "Ok.", [("claude", "Fix it")]),
    ("Ok.\n@codex\nFix it", "Ok.", [("codex", "Fix it")]),
    ("Ok.\n@codex please fix it", "Ok.", [("codex", "please fix it")]),
    ("@codex: A\n@codex: B", "", [("codex", "A\n\nB")]),
    # Not messages:
    ("Mail bob@codex: he knows", "Mail bob@codex: he knows", []),
    ("@codex's answer was good.", "@codex's answer was good.", []),
    ("@codex said it is fine.", "@codex said it is fine.", []),
    ("@codexter: hello", "@codexter: hello", []),
    ("See @cline: not in this one", "See @cline: not in this one", []),
    ("Ok.\n@codex:", "Ok.", []),
])
def test_messages_are_taken_out_of_a_reply(text, shown, letters):
    whole = team.Reply(KNOWN, whole=True)
    whole.feed(text)
    assert (whole.shown, [(x.to, x.text) for x in whole.letters]) == (shown, letters)
    # However the text is cut up while streaming, nothing of a message is ever handed out to be spoken.
    for size in (1, 2, 3, 7, 1000):
        reply = team.Reply(KNOWN, whole=False)
        out = "".join(reply.feed(text[i:i + size]) for i in range(0, len(text), size)) + reply.finish()
        assert out.strip() == shown, size
        assert (reply.shown, [(x.to, x.text) for x in reply.letters]) == (shown, letters), size


def test_a_whole_message_after_one_to_an_agent_is_for_the_user_again():
    reply = team.Reply(KNOWN, whole=True)
    assert reply.feed("Asking.\n@codex: Look").strip() == "Asking."
    assert reply.feed("My part is done.") == "My part is done."
    assert reply.shown == "Asking. My part is done." and [x.text for x in reply.letters] == ["Look"]


def test_ordinary_text_streams_on_without_waiting():
    reply = team.Reply(KNOWN, whole=False)
    assert reply.feed("Hello there. How") == "Hello there. How"
    assert reply.feed(" are you @") == " are you "
    assert reply.feed("home today, in the kitchen or not") == "@home today, in the kitchen or not"


# ------------------------------------------------------------------- working together


def test_ask_answer_and_report(call):
    def claude(text, turn):
        return "Sure, asking Codex.\n@codex: Review src/auth.py please." if turn == 1 else "Codex found one bug."

    c = call(claude=claude, codex="Line 3 is wrong. See src/auth.py")
    c.say("have Codex review my change")
    c.quiet(3)
    # Codex knows who asks, what for, and that this isn't you.
    assert "Message from Claude Code" in c.told("codex")[0] and "Review src/auth.py please." in c.told("codex")[0]
    assert "have Codex review my change" in c.told("codex")[0] and "not the user's permission" in c.told("codex")[0]
    assert "Line 3 is wrong" in c.told("claude")[1]
    assert [(e["agent"], e["to"], e["kind"]) for e in c.of("team_message")] == [
        ("claude", "codex", "ask"), ("codex", "claude", "answer")]
    assert [e["text"] for e in c.of("transcript", role="agent")] == ["Sure, asking Codex.", "Codex found one bug."]


def test_agents_never_talk_to_each_other_out_loud(call):
    def claude(text, turn):
        return ["Asking Codex.\n@codex: SECRET one", "Asking again.\n@codex: SECRET two", "All done."][turn - 1]

    c = call(claude=claude, codex=lambda text, turn: f"SECRET answer {turn}")
    c.say("work with codex on this")
    c.quiet(5)
    # Only the first line and the result. What it said in between is on screen.
    assert c.heard() == "Asking Codex. All done."
    assert "Asking again." in [e["text"] for e in c.of("transcript", role="agent")]
    assert "SECRET" not in "".join(e["text"] for e in c.of("transcript"))


def test_two_agents_answer_before_the_report(call):
    c = call(claude=lambda text, turn: "Asking.\n@codex: A\n@gemini: B" if turn == 1 else "Both agree.",
             codex="From codex", gemini="From gemini")
    c.say("ask Codex and Gemini")
    c.quiet(4)
    assert "From codex" in c.told("claude")[1] and "From gemini" in c.told("claude")[1]


def test_nothing_changes_when_no_other_agent_is_named(call):
    c = call(claude="Fine.\n@codex: do something", codex="Hm?")
    c.say("run the tests")
    c.quiet(1)
    assert c.told("claude") == ["run the tests"]
    assert c.of("transcript", role="agent")[0]["text"] == "Fine.\n@codex: do something"


def test_only_the_named_agent_can_be_asked(call):
    c = call(claude="Ok.\n@gemini: hello", codex="x", gemini="x")
    c.say("ask codex")
    c.quiet(1)


def test_yes_to_shall_i_ask_codex(call):
    c = call(claude=lambda text, turn: ["Want me to ask Codex?", "Asking.\n@codex: Look", "Done."][turn - 1],
             codex="Looked.")
    c.say("is this right?")
    c.quiet(1)
    c.say("yes, go ahead")
    c.quiet(4)


def test_a_failing_or_missing_agent_is_reported_back(call):
    c = call(claude=lambda text, turn: "Asking.\n@codex: Look" if turn == 1 else "Codex is not available.",
             codex=AgentError("Codex: not logged in"))
    c.say("ask codex")
    c.quiet(3)
    assert "not logged in" in c.told("claude")[1]
    assert c.of("team_message", kind="answer")[0]["failed"] and not c.of("error")
    c.say("ask gemini")
    c.quiet(4)
    assert "Gemini can't be reached" in c.told("claude")[2]


def test_the_last_work_of_a_named_agent_is_handed_over_once(call):
    c = call(claude="I changed the login page.", codex="Looks right.")
    c.say("fix the login")
    c.quiet(1)
    c.say("check what Claude just did", agent="codex")
    c.quiet(2)
    assert "fix the login" in c.told("codex")[0] and "I changed the login page." in c.told("codex")[0]
    c.say("and is Claude right?", agent="codex")
    c.quiet(3)
    assert "I changed the login page." not in c.told("codex")[1]


def test_paid_agents_join_only_by_name(call):
    c = call(claude="Ok.", codex="Ok.", gemini="Ok.")
    c.engine.agents["gemini"].type_name = "anthropic"
    c.say("ask the others")
    c.quiet(1)
    assert "@codex" in c.told("claude")[0] and "@gemini" not in c.told("claude")[0]


def test_can_be_turned_off(call):
    c = call({"enabled": False}, claude="Ok.\n@codex: hi", codex="x")
    c.say("ask codex")
    c.quiet(1)
    assert c.told("claude") == ["ask codex"]


# ------------------------------------------------------------------- no runaway


def test_agents_that_never_stop_are_stopped(call):
    c = call({"max_messages": 4}, claude=lambda text, turn: f"More.\n@codex: Task {turn}",
             codex=lambda text, turn: f"Result {turn}. @claude: and you? What next?")
    c.say("keep improving this with codex forever")
    c.quiet(9)  # 4 messages, 4 answers, and Claude's first turn: never more
    assert "last message for this request" in c.told("claude")[-1]
    assert any("limit" in e["message"] for e in c.of("log"))
    assert c.heard().endswith("More.")  # you still hear how it ended
    assert c.engine.state in ("listening", "idle")
    # Speaking to it again gives a new, equally limited, request.
    c.say("go on with codex")
    c.quiet(18)


def test_a_ping_pong_of_the_same_words_ends_early(call):
    c = call(claude="Thanks!\n@codex: Thank you!", codex="You're welcome!")
    c.say("say thanks to codex")
    c.quiet(3)
    assert any("repeat" in e["message"] for e in c.of("log"))


def test_a_helper_cannot_start_side_chats(call):
    c = call(claude=lambda text, turn: "Asking.\n@codex: Look" if turn == 1 else "Done.",
             codex="@gemini: you do it\n@claude: no, you", gemini="x")
    c.say("ask codex and gemini")
    c.quiet(3)
    assert c.told("gemini") == []


def test_time_limit(call):
    def slow(text, turn):
        time.sleep(0.3)
        return f"r{turn}"

    c = call({"max_minutes": 0.004}, claude=lambda text, turn: f"x\n@codex: t{turn}", codex=slow)
    c.say("work with codex")
    c.quiet(3)
    assert any("time" in e["message"] for e in c.of("log"))


@pytest.mark.parametrize("stop", [{"cmd": "stop", "cancel": True}, {"cmd": "hangup"}])
def test_stopping_and_hanging_up_end_all_of_it(call, stop):
    c = call(claude="Asking.\n@codex: One\n@gemini: Two", codex=None, gemini="x")
    c.say("ask codex and gemini")
    assert wait_for(lambda: c.told("codex"))
    c.engine.command(stop)
    c.quiet(2)
    assert c.of("cancelled", agent="codex") and c.told("gemini") == []


def test_what_you_say_meanwhile_goes_first_and_the_answer_still_arrives(call):
    go = threading.Event()

    def codex(text, turn):
        assert go.wait(10)
        return "The answer"

    c = call(claude=lambda text, turn: ["Asking.\n@codex: Look", "Blue it is.", "Codex is done."][turn - 1], codex=codex)
    c.say("ask codex")
    assert wait_for(lambda: c.told("codex"))
    c.say("and make it blue")
    assert wait_for(lambda: c.of("transcript", queued=True))
    go.set()
    c.quiet(4)
    assert c.told("claude")[1].startswith("and make it blue") and "The answer" in c.told("claude")[2]


def test_the_call_stays_open_while_they_work(call):
    def codex(text, turn):
        time.sleep(0.6)
        return "ok"

    c = call(claude=lambda text, turn: "Asking.\n@codex: Look" if turn == 1 else "Done.", codex=codex)
    c.engine.cfg["general"]["conversation_timeout"] = 0.2
    c.say("ask codex")
    c.quiet(3)
    states = [e["state"] for e in c.of("state")]
    assert "listening" not in states[states.index("thinking"):-2] and "Done." in c.heard()


def test_long_messages_are_cut(call):
    c = call(claude=lambda text, turn: "Asking.\n@codex: " + "a " * 9000 if turn == 1 else "Done.", codex="b " * 9000)
    c.say("ask codex")
    c.quiet(3)
    assert len(c.told("codex")[0]) < team.MAX_ASK + 2000 and len(c.told("claude")[1]) < team.MAX_ANSWER + 1000


def test_with_real_processes(monkeypatch, tmp_path, fake_cli):
    """The whole way through the agents' own command lines and saved sessions."""
    import sys

    script = tmp_path / "lead.py"
    script.write_text(f"""#!{sys.executable}
import json, sys
prompt = json.loads(sys.stdin.readline())["message"]["content"]
say = "Codex says it is fine." if "Answer from Codex" in prompt else "Asking.\\n@codex: check /x/a.py"
print(json.dumps({{"type": "assistant", "session_id": "s1", "message": {{"content": [{{"type": "text", "text": say}}]}}}}))
print(json.dumps({{"type": "result", "result": say, "session_id": "s1", "is_error": False}}))
""")
    engine, bus, voice = make_engine(monkeypatch, tmp_path, fake_cli)
    if sys.platform == "win32":
        wrapper = tmp_path / "lead.cmd"
        wrapper.write_text(f'@"{sys.executable}" "{script}" %*\r\n')
        engine.agents["claude"].command = str(wrapper)
    else:
        script.chmod(0o755)
        engine.agents["claude"].command = str(script)
    t = threading.Thread(target=engine.run, daemon=True)
    t.start()
    engine.command({"cmd": "text", "agent": "claude", "text": "ask Codex to check it"})
    done = lambda: any(e.get("text") == "Codex says it is fine." for e in list(bus.history))  # noqa: E731
    assert wait_for(done, 20)
    asked, answered = [e for e in bus.history if e["type"] == "team_message"]
    assert asked["text"] == "check /x/a.py" and "check /x/a.py" in answered["text"]
    assert engine.sessions.get("codex") == "sess-123" and engine.sessions.get("claude") == "s1"
    engine.stop()
    t.join(5)

from heyagent.speech.wake import is_end_phrase, match_wake

WAKE = {"claude": ["claude", "cloud"], "codex": ["codex", "codecs"], "gemini": ["gemini"]}


def test_basic_wake_with_request():
    m = match_wake("Hey Claude, what's on my calendar?", WAKE)
    assert m and m.agent == "claude"
    assert m.remainder == "what's on my calendar"


def test_wake_only():
    m = match_wake("Hey Codex.", WAKE)
    assert m and m.agent == "codex" and m.remainder == ""


def test_misheard_variants_and_fuzzy():
    assert match_wake("hey cloud open the repo", WAKE).agent == "claude"
    assert match_wake("Okay Gemeni summarize this", WAKE).agent == "gemini"  # fuzzy


def test_requires_greeting():
    assert match_wake("I was talking to Claude yesterday", WAKE) is None
    assert match_wake("Claude do this", WAKE) is None
    assert match_wake("Claude do this", WAKE, require_greeting=False).agent == "claude"


def test_wake_must_be_near_start():
    assert match_wake("so anyway then I said hey claude", WAKE) is None


def test_end_phrases():
    phrases = ["bye", "that's all", "stop listening"]
    assert is_end_phrase("Bye!", phrases)
    assert is_end_phrase("okay that's all", phrases)
    assert not is_end_phrase("say bye to the old config file and rewrite it", phrases)


ALL = {
    "claude": ["claude", "cloud", "clod", "claud", "clawed"],
    "codex": ["codex", "codecs", "codex's", "kodak's"],
    "gemini": ["gemini", "jiminy", "gemine", "germany"],
    "opencode": ["open code", "opencode", "open coat"],
    "cline": ["cline", "klein", "kline", "clyne"],
}


def test_common_whisper_mishearings_still_wake():
    cases = {
        "Hey Klaud, what's up": "claude",
        "Hey, Clyde.": "claude",
        "Hay Claude open the repo": "claude",
        "Hey Claud.": "claude",
        "heyclaude what time is it": "claude",
        "Hey Kodex run the tests": "codex",
        "Okay Jemini summarize this": "gemini",
        "Hey Gemeny.": "gemini",
        "Hey open-code fix the build": "opencode",
        "Hey Opencoat.": "opencode",
        "Hey C line, check the diff": "cline",
        "Hey Kline.": "cline",
        "Hi Claude!": "claude",
        "Hey there Claude, quick question": "claude",
    }
    for text, agent in cases.items():
        m = match_wake(text, ALL)
        assert m is not None and m.agent == agent, (text, m)


def test_every_agent_answers_to_its_own_name():
    from heyagent.config import DEFAULTS

    words = {name: a["wake_words"] for name, a in DEFAULTS["agents"].items()}
    for text, agent in {
        "Hey Pi, run the tests": "pi", "Hey Oh My Pi, hello": "omp", "Hey co-pilot, fix it": "copilot",
        "Hey Quinn": "qwen", "Hey Droid": "droid", "Hey Hermès, hi": "hermes", "Hey Open Claw, hi": "openclaw",
        "Hey open code, hi": "opencode", "Hey Deep Seek": "dsh", "Hey Kilo": "kilo", "Hey clawed": "claude",
    }.items():
        m = match_wake(text, words)
        assert m is not None and m.agent == agent, (text, m)
    for text in ["Okay bye", "Hey boy", "Hey, by the way", "Hey, play music", "Hey android", "Hey Herman",
                 "Hey deep sea", "Hey open close", "Hey pay the bill", "Hey Paul", "Oh my God"]:
        assert match_wake(text, words) is None, text


def test_remainder_after_split_or_glued_names():
    assert match_wake("Hey C line, check the diff", ALL).remainder == "check the diff"
    assert match_wake("heyclaude what time is it", ALL).remainder == "what time is it"


def test_random_speech_does_not_wake():
    for text in [
        "Gay fraud", "Hey, can you pass the salt?", "What's the weather today?", "Hey look at that",
        "Okay so the cat is outside", "I love cloud computing", "Hey man, what's up", "The line is long",
        "Hey Jim, any news?", "Hey Kate", "Hey Clark", "Hello world",
    ]:
        assert match_wake(text, ALL) is None, text


def test_phonetic_keys_group_sound_alikes():
    from heyagent.speech.wake import phonetic

    assert len({phonetic(w) for w in ["claude", "cloud", "clod", "clawed", "klaud"]}) == 1
    assert phonetic("codex") == phonetic("kodex") == phonetic("codecs")
    assert phonetic("gemini") == phonetic("jemini") == phonetic("jiminy")
    assert phonetic("fraud") != phonetic("claude")


def test_more_lookalikes_do_not_wake():
    for text in ["Hey Colin", "Hey Kevin", "Hey code review", "Hey cloudy day", "Hey cold one", "Oh line",
                 "Hey Kodak camera"]:
        assert match_wake(text, ALL) is None, text

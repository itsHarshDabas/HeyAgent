import numpy as np

from heyagent.speech.audio import SentenceBuffer, chime, speakable
from heyagent.speech.vad import Segmenter


def test_sentence_buffer_streams_whole_sentences():
    sb = SentenceBuffer()
    out = []
    for piece in ["Sure, I can ", "do that. I'll start", " with the tests! Then", " the docs."]:
        out += sb.push(piece)
    out += sb.flush()
    assert out == ["Sure, I can do that.", "I'll start with the tests!", "Then the docs."]


def test_sentence_buffer_joins_whole_messages():
    sb = SentenceBuffer()
    out = sb.push("Let me check.") + sb.push("Found it, all good.") + sb.flush()
    assert " ".join(out) == "Let me check. Found it, all good."


def test_speakable_strips_markdown():
    s = speakable("**Done!** See [the docs](https://x.y) or https://example.com\n- item one\n```py\nx=1\n```")
    assert "**" not in s and "https" not in s and "x=1" not in s
    assert "the docs" in s


def test_segmenter_finds_utterance():
    sr, frame = 16000, 480
    seg = Segmenter(sample_rate=sr, frame_ms=30, silence_ms=300, min_speech_ms=150)
    rng = np.random.default_rng(0)
    quiet = lambda: (rng.standard_normal(frame) * 0.001).astype(np.float32)  # noqa: E731
    loud = lambda: (np.sin(np.arange(frame) / 5) * 0.3).astype(np.float32)  # noqa: E731
    events = []
    for _ in range(30):
        events.append(seg.feed(quiet()))
    for _ in range(20):
        events.append(seg.feed(loud()))
    for _ in range(20):
        events.append(seg.feed(quiet()))
    kinds = [e.kind for e in events if e]
    assert kinds == ["start", "end"]
    end = [e for e in events if e and e.kind == "end"][0]
    assert end.audio is not None and len(end.audio) > frame * 20


def test_segmenter_ignores_click():
    seg = Segmenter(silence_ms=300, min_speech_ms=200)
    frame = 480
    for _ in range(20):
        seg.feed(np.zeros(frame, np.float32) + 0.0005)
    evs = [seg.feed(np.ones(frame, np.float32) * 0.5) for _ in range(3)]
    evs += [seg.feed(np.zeros(frame, np.float32)) for _ in range(20)]
    ends = [e for e in evs if e and e.kind == "end"]
    assert ends and ends[0].audio is None  # too short to be speech


def test_chime_is_quiet_audio():
    c = chime("wake")
    assert c.dtype == np.float32 and np.abs(c).max() < 0.5

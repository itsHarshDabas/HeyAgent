"""Audio recorded on another device (the HeyRemote phone app's push-to-talk) -> samples for STT."""

from __future__ import annotations

import base64
import io
import wave

import numpy as np

MAX_BYTES = 2 * 1024 * 1024  # ~8 minutes of 32 kbps AAC; a spoken turn is far smaller


def decode(data_b64: str, sample_rate: int = 16000) -> np.ndarray:
    """Base64 audio (m4a/aac/webm/wav...) -> mono float32 at sample_rate. Raises ValueError."""
    try:
        raw = base64.b64decode(data_b64, validate=False)
    except (ValueError, TypeError) as e:
        raise ValueError("audio is not valid base64") from e
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError("audio is empty or too large")
    if raw[:4] == b"RIFF":
        try:
            return _wav(raw, sample_rate)
        except (wave.Error, EOFError) as e:
            raise ValueError(f"could not read the phone's audio: {e}") from e
    try:
        from faster_whisper import decode_audio  # bundles PyAV, which reads m4a/aac/webm/3gp
    except ImportError:
        try:
            import av  # noqa: F401
        except ImportError:
            raise ValueError("Phone audio needs faster-whisper or PyAV: pip install -U hey-agent") from None
        try:
            return _av(raw, sample_rate)
        except Exception as e:
            raise ValueError(f"could not decode the phone's audio: {e}") from e
    try:
        return np.asarray(decode_audio(io.BytesIO(raw), sampling_rate=sample_rate), dtype=np.float32)
    except Exception as e:  # PyAV raises its own error types
        raise ValueError(f"could not decode the phone's audio: {e}") from e


def _wav(raw: bytes, sample_rate: int) -> np.ndarray:
    with wave.open(io.BytesIO(raw)) as w:
        if w.getsampwidth() != 2:
            raise ValueError("only 16-bit WAV is supported")
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
        if w.getnchannels() > 1:
            pcm = pcm.reshape(-1, w.getnchannels()).mean(axis=1)
        sr = w.getframerate()
    if sr != sample_rate:
        from heyagent.speech.stt import resample

        pcm = resample(pcm, sr, sample_rate)
    return pcm.astype(np.float32)


def _av(raw: bytes, sample_rate: int) -> np.ndarray:
    import av

    out = []
    resampler = av.audio.resampler.AudioResampler(format="s16", layout="mono", rate=sample_rate)
    with av.open(io.BytesIO(raw), mode="r") as container:
        for frame in container.decode(audio=0):
            for f in resampler.resample(frame):
                out.append(f.to_ndarray().reshape(-1))
    if not out:
        return np.zeros(0, dtype=np.float32)
    return (np.concatenate(out).astype(np.float32) / 32768.0)

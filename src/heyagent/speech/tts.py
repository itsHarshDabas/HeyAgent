"""Text-to-speech backends.

Default is Kokoro: an 82M-parameter open model (Apache 2.0) with natural, non-robotic voices that
runs faster than real time on a normal CPU, fully offline. Piper and your OS voice are lighter
local fallbacks; OpenAI and ElevenLabs are paid cloud options.
"""

from __future__ import annotations

import os
import tempfile
import threading
import urllib.request
import wave
from pathlib import Path
from typing import Any

import numpy as np

from heyagent import paths

KOKORO_BASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/"
KOKORO_MODELS = {
    "full": "kokoro-v1.0.onnx",  # best quality, ~325 MB
    "fp16": "kokoro-v1.0.fp16.onnx",  # ~165 MB
    "int8": "kokoro-v1.0.int8.onnx",  # lightest, ~115 MB
}
KOKORO_VOICES_FILE = "voices-v1.0.bin"

# A curated list of the most natural Kokoro voices. Any Kokoro voice id works in config.
KOKORO_VOICES: dict[str, str] = {
    "af_heart": "American woman, warm (the most natural)",
    "af_bella": "American woman, bright and expressive",
    "af_nicole": "American woman, soft and close",
    "af_sarah": "American woman, clear",
    "af_aoede": "American woman, calm",
    "am_michael": "American man, friendly",
    "am_fenrir": "American man, deep",
    "am_puck": "American man, upbeat",
    "am_echo": "American man, relaxed",
    "bf_emma": "British woman, polished",
    "bf_isabella": "British woman, warm",
    "bm_george": "British man, classic butler (very Jarvis)",
    "bm_fable": "British man, storyteller",
    "bm_lewis": "British man, deep",
}

DEFAULT_AGENT_VOICES = {
    "claude": "af_heart", "codex": "am_michael", "gemini": "bf_emma", "opencode": "am_fenrir", "cline": "af_bella",
    "kilo": "bm_george", "copilot": "am_puck", "qwen": "af_nicole", "droid": "af_aoede", "pi": "am_echo",
    "omp": "bm_fable", "hermes": "bm_lewis", "openclaw": "bf_isabella", "dsh": "af_sarah",
}


class TTS:
    name = "base"
    voices: dict[str, str] = {}

    def synth(self, text: str, voice: str | None = None) -> tuple[np.ndarray, int]:
        """Return mono float32 audio in [-1, 1] and its sample rate."""
        raise NotImplementedError

    def warmup(self) -> None:
        pass


def _download(url: str, dest: Path, log=print) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    log(f"Downloading {dest.name} (one time)...")
    try:
        # The timeout is per read: a stalled connection fails instead of leaving the agent mute forever.
        with urllib.request.urlopen(url, timeout=30) as r, open(tmp, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            done, told = 0, 0
            while chunk := r.read(1 << 20):
                f.write(chunk)
                done += len(chunk)
                percent = done * 100 // total if total else 0
                if percent >= told + 25 and percent < 100:
                    told = percent // 25 * 25
                    log(f"Downloading {dest.name}: {told}% of {total // 1_000_000} MB")
        if total and done != total:
            raise OSError(f"got {done} of {total} bytes")
    except OSError as e:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"Could not download {dest.name}: {e}. It is tried again the next time I speak.") from e
    tmp.replace(dest)
    log(f"{dest.name} is ready.")


_ORT_DTYPES = {
    "tensor(float)": np.float32, "tensor(float16)": np.float16, "tensor(double)": np.float64,
    "tensor(int64)": np.int64, "tensor(int32)": np.int32, "tensor(int16)": np.int16, "tensor(int8)": np.int8,
    "tensor(uint8)": np.uint8, "tensor(bool)": np.bool_,
}


class _TypedSession:
    """Wraps an onnxruntime session and feeds every input in the dtype the model declares.

    kokoro-onnx 0.4.7 to 0.5.0 send `speed` as int32 to models whose token input is called
    `input_ids` (the v1.1 model files), but those models expect float, so every sentence fails with
    "Unexpected input data type. Actual: (tensor(int32)), expected: (tensor(float))". Casting here
    makes any kokoro-onnx version work with any Kokoro model, and keeps fractional speeds like 1.05
    that the int32 cast would have truncated.
    """

    def __init__(self, sess: Any) -> None:
        self._sess = sess
        self._dtypes: dict[str, Any] = {}
        for i in sess.get_inputs():
            dt = _ORT_DTYPES.get(getattr(i, "type", ""))
            if dt is not None:
                self._dtypes[i.name] = dt
        self.speed: float | None = None

    def run(self, output_names: Any, input_feed: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        feed = {}
        for name, value in input_feed.items():
            want = self._dtypes.get(name)
            arr = np.asarray(value)
            if name == "speed" and self.speed is not None:
                arr = np.full(arr.shape or (1,), self.speed, dtype=np.float64)
            if want is not None and arr.dtype != want:
                if np.issubdtype(want, np.integer) and not np.issubdtype(arr.dtype, np.integer):
                    arr = np.rint(arr)
                arr = arr.astype(want)
            feed[name] = arr
        return self._sess.run(output_names, feed, *args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._sess, name)


def _wrap_kokoro_session(kokoro: Any) -> _TypedSession | None:
    sess = getattr(kokoro, "sess", None)
    if sess is None or isinstance(sess, _TypedSession) or not hasattr(sess, "get_inputs"):
        return sess if isinstance(sess, _TypedSession) else None
    try:
        wrapped = _TypedSession(sess)
    except Exception:
        return None
    kokoro.sess = wrapped
    return wrapped


class KokoroTTS(TTS):
    name = "kokoro"
    voices = KOKORO_VOICES

    def __init__(self, voice: str = "af_heart", speed: float = 1.0, model: str = "full",
                 model_dir: str = "", log=print) -> None:
        self.default_voice = voice or "af_heart"
        self.speed = speed
        self.model_variant = model if model in KOKORO_MODELS else "full"
        self.model_dir = Path(model_dir).expanduser() if model_dir else paths.data_dir() / "models" / "kokoro"
        self.log = log
        self._kokoro: Any = None
        self._session: _TypedSession | None = None
        self._lock = threading.Lock()

    def ensure_files(self) -> tuple[Path, Path]:
        model = self.model_dir / KOKORO_MODELS[self.model_variant]
        voices = self.model_dir / KOKORO_VOICES_FILE
        for f in (model, voices):
            if not f.exists():
                _download(KOKORO_BASE + f.name, f, self.log)
        return model, voices

    def _load(self) -> Any:
        if self._kokoro is None:
            try:
                from kokoro_onnx import Kokoro
            except ImportError as e:
                raise RuntimeError("Kokoro is not installed: pip install 'hey-agent[local]'") from e
            model, voices = self.ensure_files()
            self._kokoro = Kokoro(str(model), str(voices))
            self._session = _wrap_kokoro_session(self._kokoro)
        return self._kokoro

    def warmup(self) -> None:
        self.synth("Hi.")

    def synth(self, text: str, voice: str | None = None) -> tuple[np.ndarray, int]:
        voice = voice or self.default_voice
        lang = "en-gb" if voice.startswith("b") else "en-us"
        speed = min(2.0, max(0.5, float(self.speed or 1.0)))
        with self._lock:
            k = self._load()
            if self._session is not None:
                self._session.speed = speed
            samples, sr = k.create(text, voice=voice, speed=speed, lang=lang)
        return np.asarray(samples, dtype=np.float32), int(sr)


class PiperTTS(TTS):
    name = "piper"

    def __init__(self, voice_path: str) -> None:
        if not voice_path:
            raise RuntimeError("tts.piper_voice must point to a Piper .onnx voice file")
        try:
            from piper import PiperVoice
        except ImportError as e:
            raise RuntimeError("Piper is not installed: pip install piper-tts") from e
        self.voice = PiperVoice.load(os.path.expanduser(voice_path))
        self.voices = {Path(voice_path).stem: "configured Piper voice"}

    def synth(self, text: str, voice: str | None = None) -> tuple[np.ndarray, int]:
        sr = int(self.voice.config.sample_rate)
        if hasattr(self.voice, "synthesize") and not hasattr(self.voice, "synthesize_stream_raw"):
            # piper-tts >= 1.3 yields AudioChunk objects
            parts = [c.audio_float_array for c in self.voice.synthesize(text)]
            return (np.concatenate(parts) if parts else np.zeros(0, np.float32)).astype(np.float32), sr
        raw = b"".join(self.voice.synthesize_stream_raw(text))
        return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0, sr


class SystemTTS(TTS):
    """Your OS voice (Windows SAPI / macOS / espeak). Zero setup, but the most robotic."""

    name = "system"

    def __init__(self, rate: int = 185, voice: str = "") -> None:
        try:
            import pyttsx3
        except ImportError as e:
            raise RuntimeError("pip install pyttsx3") from e
        self.engine = pyttsx3.init()
        self.engine.setProperty("rate", rate)
        self.voices = {v.id: v.name for v in self.engine.getProperty("voices")}
        if voice:
            self.engine.setProperty("voice", voice)

    def synth(self, text: str, voice: str | None = None) -> tuple[np.ndarray, int]:
        if voice and voice in self.voices:
            self.engine.setProperty("voice", voice)
        fd, name = tempfile.mkstemp(suffix=".wav")
        os.close(fd)
        try:
            self.engine.save_to_file(text, name)
            self.engine.runAndWait()
            return read_wav(name)
        finally:
            try:
                os.unlink(name)
            except OSError:
                pass


class OpenAITTS(TTS):
    name = "openai"
    voices = {v: "OpenAI voice" for v in
              ["alloy", "ash", "ballad", "coral", "echo", "fable", "nova", "onyx", "sage", "shimmer", "verse"]}

    def __init__(self, model: str = "gpt-4o-mini-tts", voice: str = "alloy") -> None:
        try:
            from openai import OpenAI
        except ImportError as e:
            raise RuntimeError("pip install 'hey-agent[openai]' and set OPENAI_API_KEY") from e
        self.client = OpenAI()
        self.model = model
        self.default_voice = voice

    def synth(self, text: str, voice: str | None = None) -> tuple[np.ndarray, int]:
        resp = self.client.audio.speech.create(
            model=self.model, voice=voice or self.default_voice, input=text, response_format="pcm"
        )
        pcm = np.frombuffer(resp.content, dtype=np.int16)
        return pcm.astype(np.float32) / 32768.0, 24000


class ElevenLabsTTS(TTS):
    name = "elevenlabs"

    def __init__(self, voice_id: str, model: str = "eleven_flash_v2_5") -> None:
        try:
            from elevenlabs.client import ElevenLabs
        except ImportError as e:
            raise RuntimeError("pip install 'hey-agent[elevenlabs]' and set ELEVENLABS_API_KEY") from e
        self.client = ElevenLabs()
        self.default_voice = voice_id
        self.model = model
        self.voices = {voice_id: "configured ElevenLabs voice"}

    def synth(self, text: str, voice: str | None = None) -> tuple[np.ndarray, int]:
        stream = self.client.text_to_speech.convert(
            voice_id=voice or self.default_voice, text=text, model_id=self.model, output_format="pcm_16000"
        )
        raw = b"".join(stream)
        return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0, 16000


def read_wav(path: str) -> tuple[np.ndarray, int]:
    with wave.open(path, "rb") as w:
        sr = w.getframerate()
        ch = w.getnchannels()
        width = w.getsampwidth()
        data = w.readframes(w.getnframes())
    if width == 2:
        a = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
    elif width == 4:
        a = np.frombuffer(data, dtype=np.int32).astype(np.float32) / 2147483648.0
    else:
        a = (np.frombuffer(data, dtype=np.uint8).astype(np.float32) - 128) / 128.0
    if ch > 1:
        a = a.reshape(-1, ch).mean(axis=1)
    return a, sr


def build_tts(cfg: dict[str, Any], log=print) -> TTS:
    t = cfg["tts"]
    backend = t.get("backend", "kokoro")
    if backend == "auto":
        backend = "kokoro"
    if backend == "kokoro":
        try:
            import kokoro_onnx  # noqa: F401
        except ImportError:
            if t.get("backend") != "auto":
                raise RuntimeError("Kokoro is not installed: pip install 'hey-agent[local]'")
            log("Kokoro not installed; falling back to the system voice. pip install 'hey-agent[local]' for natural voices.")
            return SystemTTS(t.get("system_rate", 185), t.get("system_voice", ""))
        return KokoroTTS(t.get("voice", "af_heart"), float(t.get("speed", 1.0)),
                         t.get("kokoro_model", "full"), t.get("kokoro_dir", ""), log)
    if backend == "piper":
        return PiperTTS(t.get("piper_voice", ""))
    if backend == "system":
        return SystemTTS(t.get("system_rate", 185), t.get("system_voice", ""))
    if backend == "openai":
        return OpenAITTS(t.get("openai_model", "gpt-4o-mini-tts"), t.get("openai_voice", "alloy"))
    if backend == "elevenlabs":
        return ElevenLabsTTS(t.get("elevenlabs_voice_id", ""), t.get("elevenlabs_model", "eleven_flash_v2_5"))
    raise ValueError(f"Unknown tts.backend '{backend}'")


def agent_voice(cfg: dict[str, Any], agent_name: str, agent_cfg: dict[str, Any]) -> str | None:
    """Pick the voice for an agent: its own `voice` (if it fits the backend), else the global one."""
    backend = cfg["tts"].get("backend", "kokoro")
    if backend == "auto":
        backend = "kokoro"
    own = agent_cfg.get(f"voice_{backend}") or agent_cfg.get("voice")
    is_kokoro_id = bool(own) and len(own) > 3 and own[2] == "_" and own[0] in "abefhijpz"
    if backend == "kokoro":
        return own or DEFAULT_AGENT_VOICES.get(agent_name) or cfg["tts"].get("voice")
    if own and not is_kokoro_id:
        return own
    if backend == "openai":
        return cfg["tts"].get("openai_voice")
    return None

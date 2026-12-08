/**
 * Browser audio & speech layer replacing PortAudio / faster-whisper / Kokoro ONNX:
 * - playChime(): soft two-note earcons via Web Audio API matching speech/audio.py
 * - WebSpeechPlayer: sentence-queued speechSynthesis tuned to each of the 14 Kokoro voice IDs
 * - MicMonitor: live RMS audio level via Web Audio AnalyserNode + SpeechRecognition wake/turn capture
 */

export type ChimeKind = "wake" | "sleep" | "error";

let sharedAudioCtx: AudioContext | null = null;

function getAudioContext(): AudioContext | null {
  if (typeof window === "undefined") return null;
  const Ctx = window.AudioContext || (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  if (!Ctx) return null;
  if (!sharedAudioCtx) {
    sharedAudioCtx = new Ctx();
  }
  if (sharedAudioCtx.state === "suspended") {
    void sharedAudioCtx.resume().catch(() => {});
  }
  return sharedAudioCtx;
}

/** Soft two-note earcons identical to speech/audio.py:chime() */
export function playChime(kind: ChimeKind = "wake"): void {
  const ctx = getAudioContext();
  if (!ctx) return;
  const notes: [number, number] =
    kind === "sleep" ? [660, 440] : kind === "error" ? [330, 262] : [660, 880];

  const dur = 0.09;
  const now = ctx.currentTime;
  notes.forEach((freq, idx) => {
    const start = now + idx * dur;
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "sine";
    osc.frequency.setValueAtTime(freq, start);
    gain.gain.setValueAtTime(0.0001, start);
    gain.gain.exponentialRampToValueAtTime(0.11, start + dur * 0.5);
    gain.gain.exponentialRampToValueAtTime(0.0001, start + dur);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start(start);
    osc.stop(start + dur + 0.01);
  });
}

// --------------------------------------------------------------------------- Kokoro -> Web SpeechSynthesis mapping
interface VoiceTuning {
  lang: string;
  gender: "f" | "m";
  pitch: number;
  rate: number;
  preferNames: string[];
}

const VOICE_TUNINGS: Record<string, VoiceTuning> = {
  af_heart: { lang: "en-US", gender: "f", pitch: 1.02, rate: 1.0, preferNames: ["Samantha", "Aria", "Jenny", "Google US English"] },
  af_bella: { lang: "en-US", gender: "f", pitch: 1.12, rate: 1.05, preferNames: ["Victoria", "Ava", "Sara", "Zira"] },
  af_nicole: { lang: "en-US", gender: "f", pitch: 0.94, rate: 0.96, preferNames: ["Allison", "Michelle", "Karen"] },
  af_sarah: { lang: "en-US", gender: "f", pitch: 1.05, rate: 1.02, preferNames: ["Susan", "Siri", "Google US English"] },
  af_aoede: { lang: "en-US", gender: "f", pitch: 0.92, rate: 0.94, preferNames: ["Nicky", "Tessa", "Samantha"] },
  am_michael: { lang: "en-US", gender: "m", pitch: 0.92, rate: 1.0, preferNames: ["Alex", "Guy", "Davis", "David", "Aaron"] },
  am_fenrir: { lang: "en-US", gender: "m", pitch: 0.76, rate: 0.95, preferNames: ["Fred", "Mark", "Christopher", "Ralph"] },
  am_puck: { lang: "en-US", gender: "m", pitch: 1.04, rate: 1.08, preferNames: ["Eric", "Jason", "Tony", "Alex"] },
  am_echo: { lang: "en-US", gender: "m", pitch: 0.86, rate: 0.96, preferNames: ["Matthew", "Brandon", "Andrew", "David"] },
  bf_emma: { lang: "en-GB", gender: "f", pitch: 1.02, rate: 1.0, preferNames: ["Martha", "Serena", "Sonia", "Libby", "Google UK English Female"] },
  bf_isabella: { lang: "en-GB", gender: "f", pitch: 0.95, rate: 0.97, preferNames: ["Kate", "Hazel", "Google UK English Female"] },
  bm_george: { lang: "en-GB", gender: "m", pitch: 0.82, rate: 0.94, preferNames: ["Daniel", "Arthur", "George", "Ryan", "Google UK English Male"] },
  bm_fable: { lang: "en-GB", gender: "m", pitch: 0.94, rate: 0.98, preferNames: ["Oliver", "Thomas", "Google UK English Male"] },
  bm_lewis: { lang: "en-GB", gender: "m", pitch: 0.75, rate: 0.93, preferNames: ["Arthur", "George", "Daniel", "Google UK English Male"] },
};

function pickBrowserVoice(voiceId: string): { voice: SpeechSynthesisVoice | null; tuning: VoiceTuning } {
  const tuning: VoiceTuning = VOICE_TUNINGS[voiceId] ?? {
    lang: voiceId.startsWith("b") ? "en-GB" : "en-US",
    gender: voiceId.charAt(1) === "m" ? "m" : "f",
    pitch: voiceId.charAt(1) === "m" ? 0.88 : 1.04,
    rate: 1.0,
    preferNames: [],
  };

  if (typeof window === "undefined" || !("speechSynthesis" in window)) {
    return { voice: null, tuning };
  }
  const voices = window.speechSynthesis.getVoices();
  if (!voices.length) return { voice: null, tuning };

  for (const name of tuning.preferNames) {
    const match = voices.find((v) => v.name.toLowerCase().includes(name.toLowerCase()));
    if (match) return { voice: match, tuning };
  }
  const langMatches = voices.filter((v) =>
    v.lang.toLowerCase().startsWith(tuning.lang.toLowerCase())
  );
  if (langMatches.length) {
    const genderHint = tuning.gender === "m" ? /male|man|daniel|david|alex|guy|george|arthur|mark/i : /female|woman|samantha|aria|emma|kate|serena|zira|hazel/i;
    const g = langMatches.find((v) => genderHint.test(v.name));
    return { voice: g ?? langMatches[0], tuning };
  }
  const en = voices.find((v) => v.lang.toLowerCase().startsWith("en"));
  return { voice: en ?? voices[0], tuning };
}

export class WebSpeechPlayer {
  private currentGen = -1;
  private pending = 0;
  private onDone: (gen: number) => void;
  public enabled = true;
  public speedMultiplier = 1.05;

  constructor(onDone: (gen: number) => void) {
    this.onDone = onDone;
    if (typeof window !== "undefined" && "speechSynthesis" in window) {
      window.speechSynthesis.getVoices();
    }
  }

  public speak(text: string, voiceId: string, gen: number): void {
    if (!text.trim()) return;
    if (gen < this.currentGen) return;
    if (gen > this.currentGen) {
      this.currentGen = gen;
      this.pending = 0;
    }
    if (!this.enabled || typeof window === "undefined" || !("speechSynthesis" in window)) {
      return;
    }

    const { voice, tuning } = pickBrowserVoice(voiceId);
    const utt = new SpeechSynthesisUtterance(text);
    utt.lang = tuning.lang;
    utt.pitch = tuning.pitch;
    utt.rate = Math.max(0.6, Math.min(1.6, tuning.rate * this.speedMultiplier));
    if (voice) utt.voice = voice;

    this.pending += 1;
    const finish = () => {
      if (gen !== this.currentGen) return;
      this.pending = Math.max(0, this.pending - 1);
      if (this.pending === 0) {
        this.onDone(gen);
      }
    };
    utt.onend = finish;
    utt.onerror = finish;

    try {
      window.speechSynthesis.speak(utt);
    } catch {
      finish();
    }
  }

  public stop(newGen?: number): void {
    if (typeof newGen === "number") {
      this.currentGen = Math.max(this.currentGen, newGen);
    } else {
      this.currentGen += 1;
    }
    this.pending = 0;
    if (typeof window !== "undefined" && "speechSynthesis" in window) {
      try {
        window.speechSynthesis.cancel();
      } catch {
        // ignore
      }
    }
  }
}

// --------------------------------------------------------------------------- Live Mic + SpeechRecognition
interface SpeechRecognitionLike {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  onresult: ((ev: SpeechRecognitionEventLike) => void) | null;
  onspeechstart: (() => void) | null;
  onspeechend: (() => void) | null;
  onerror: ((ev: { error?: string }) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
  abort: () => void;
}

interface SpeechRecognitionEventLike {
  resultIndex: number;
  results: {
    length: number;
    [index: number]: {
      isFinal: boolean;
      [alt: number]: { transcript: string };
    };
  };
}

export function speechRecognitionSupported(): boolean {
  if (typeof window === "undefined") return false;
  const w = window as unknown as {
    SpeechRecognition?: new () => SpeechRecognitionLike;
    webkitSpeechRecognition?: new () => SpeechRecognitionLike;
  };
  return Boolean(w.SpeechRecognition || w.webkitSpeechRecognition);
}

export interface MicCallbacks {
  onLevel: (rms: number) => void;
  onInterim: (text: string) => void;
  onFinal: (text: string) => void;
  onSpeechStart: () => void;
  onSpeechEnd: () => void;
  onStatus: (active: boolean, error?: string) => void;
}

export class BrowserVoiceInput {
  private rec: SpeechRecognitionLike | null = null;
  private stream: MediaStream | null = null;
  private analyser: AnalyserNode | null = null;
  private rafId: number | null = null;
  private running = false;
  private muted = false;
  private cb: MicCallbacks;

  constructor(cb: MicCallbacks) {
    this.cb = cb;
  }

  public setMuted(m: boolean): void {
    this.muted = m;
    if (this.stream) {
      for (const track of this.stream.getAudioTracks()) {
        track.enabled = !m;
      }
    }
    if (m) {
      this.cb.onLevel(0);
    }
  }

  public isRunning(): boolean {
    return this.running;
  }

  public async start(): Promise<boolean> {
    if (this.running) return true;
    this.running = true;

    // 1. Optional Web Audio RMS meter via getUserMedia
    if (navigator.mediaDevices?.getUserMedia) {
      try {
        this.stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        const ctx = getAudioContext();
        if (ctx) {
          const source = ctx.createMediaStreamSource(this.stream);
          this.analyser = ctx.createAnalyser();
          this.analyser.fftSize = 512;
          source.connect(this.analyser);
          const buf = new Float32Array(this.analyser.fftSize);
          const loop = () => {
            if (!this.running || !this.analyser) return;
            if (!this.muted) {
              this.analyser.getFloatTimeDomainData(buf);
              let sum = 0;
              for (let i = 0; i < buf.length; i++) sum += buf[i] * buf[i];
              const rms = Math.sqrt(sum / buf.length);
              this.cb.onLevel(rms);
            }
            this.rafId = requestAnimationFrame(loop);
          };
          this.rafId = requestAnimationFrame(loop);
        }
      } catch (err) {
        const msg = err instanceof Error ? err.message : "Microphone permission denied";
        this.stop();
        this.cb.onStatus(false, msg);
        return false;
      }
    }

    // 2. Web Speech API continuous recognition
    const w = window as unknown as {
      SpeechRecognition?: new () => SpeechRecognitionLike;
      webkitSpeechRecognition?: new () => SpeechRecognitionLike;
    };
    const Ctor = w.SpeechRecognition || w.webkitSpeechRecognition;
    if (!Ctor) {
      this.cb.onStatus(true, "Browser speech recognition unavailable — mic meter active; type below to talk.");
      return true;
    }

    const startRec = () => {
      if (!this.running) return;
      const rec = new Ctor();
      rec.continuous = true;
      rec.interimResults = true;
      rec.lang = "en-US";
      rec.onspeechstart = () => {
        if (!this.muted) this.cb.onSpeechStart();
      };
      rec.onspeechend = () => {
        this.cb.onSpeechEnd();
      };
      rec.onresult = (ev) => {
        if (this.muted) return;
        let interim = "";
        for (let i = ev.resultIndex; i < ev.results.length; i++) {
          const res = ev.results[i];
          const txt = res[0]?.transcript?.trim() ?? "";
          if (!txt) continue;
          if (res.isFinal) {
            this.cb.onFinal(txt);
          } else {
            interim += (interim ? " " : "") + txt;
          }
        }
        if (interim) this.cb.onInterim(interim);
      };
      rec.onerror = (ev) => {
        if (ev.error === "not-allowed" || ev.error === "service-not-allowed") {
          this.stop();
          this.cb.onStatus(false, "Microphone blocked by browser permissions.");
        }
      };
      rec.onend = () => {
        if (this.running) {
          setTimeout(() => startRec(), 250);
        }
      };
      this.rec = rec;
      try {
        rec.start();
      } catch {
        // ignore rapid restart collisions
      }
    };

    startRec();
    this.cb.onStatus(true);
    return true;
  }

  public stop(): void {
    this.running = false;
    if (this.rafId !== null) {
      cancelAnimationFrame(this.rafId);
      this.rafId = null;
    }
    if (this.rec) {
      try {
        this.rec.onend = null;
        this.rec.abort();
      } catch {
        // ignore
      }
      this.rec = null;
    }
    if (this.stream) {
      for (const track of this.stream.getTracks()) track.stop();
      this.stream = null;
    }
    this.analyser = null;
    this.cb.onLevel(0);
    this.cb.onStatus(false);
  }
}

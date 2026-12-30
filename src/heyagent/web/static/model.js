// What is going on in HeyAgent, worked out from the daemon's events. Nothing here touches the page, so
// it can be tested on its own (tests/web_model.test.mjs). Times are in seconds, from now().

export const now = () => performance.now() / 1000;

export const TYPES = {
  "claude-code": { color: "#e07a5f", icon: "claude", install: "npm install -g @anthropic-ai/claude-code", resume: "claude --resume" },
  anthropic: { color: "#e07a5f", icon: "claude" },
  codex: { color: "#10b981", icon: "codex", install: "npm install -g @openai/codex", resume: "codex resume" },
  gemini: { color: "#4f8df7", icon: "gemini", install: "npm install -g @google/gemini-cli", resume: "gemini --resume" },
  opencode: { color: "#f5b83d", icon: "opencode", install: "npm install -g opencode-ai", resume: "opencode --session" },
  kilo: { color: "#c9e265", icon: "kilo", install: "npm install -g @kilocode/cli", resume: "kilo --session" },
  cline: { color: "#a78bfa", icon: "cline", install: "npm install -g cline", resume: "cline --id" },
  copilot: { color: "#94a3ff", icon: "copilot", install: "npm install -g @github/copilot", resume: "copilot --resume" },
  qwen: { color: "#e06cf5", icon: "qwen", install: "npm install -g @qwen-code/qwen-code", resume: "qwen --resume" },
  droid: { color: "#f97316", icon: "droid", install: "npm install -g droid", resume: "droid --resume" },
  pi: { color: "#f472b6", icon: "pi", install: "npm install -g @earendil-works/pi-coding-agent", resume: "pi --session" },
  omp: { color: "#fb7185", icon: "omp", install: "npm install -g @oh-my-pi/pi-coding-agent", resume: "omp --resume" },
  hermes: { color: "#d6b98c", icon: "hermes", install: "pip install 'hermes-agent[acp]'", resume: "hermes --resume" },
  openclaw: { color: "#ef4444", icon: "openclaw", install: "npm install -g openclaw" },
  dsh: { color: "#22d3ee", icon: "dsh", install: "npm install -g @deepseek-ai/dsh" },
};
const FALLBACK = ["#f472b6", "#22d3ee", "#fb923c", "#84cc16", "#e879f9"];

const FULL_SCALE_MIC = 0.06; // loudness (RMS) that counts as fully loud
const FULL_SCALE_VOICE = 0.13;
const HEARING_MAX_S = 12; // stop showing "hearing you" if no end of speech ever arrives
const SAID_S = 6; // how long your own words stay up while the agent hasn't started
const REMARK_S = 5;

const INFINITIVE = {
  running: "run", editing: "edit", writing: "write", reading: "read", searching: "search", opening: "open", using: "use",
  looking: "look", starting: "start", updating: "update", browsing: "browse", working: "work",
};
const DONE = {
  Running: "Ran", Editing: "Edited", Writing: "Wrote", Reading: "Read", Searching: "Searched", Looking: "Looked",
  Opening: "Opened", Using: "Used", Starting: "Started", Updating: "Updated", Browsing: "Browsed", Checking: "Checked",
  Working: "Worked",
};

const firstWord = (text) => [text.split(" ", 1)[0], text.slice(text.split(" ", 1)[0].length)];

/** "Running npm test" -> "run npm test", for "Claude wants to run npm test". */
export function asRequest(text) {
  const [verb, rest] = firstWord(String(text));
  return ((INFINITIVE[verb.toLowerCase()] ?? verb.toLowerCase()) + rest).trim();
}

/** "Running npm test" -> "Ran npm test". */
export function asDone(text) {
  const [verb, rest] = firstWord(String(text));
  return (DONE[verb] ?? verb) + rest;
}

/** "af_heart" -> "Heart". Voices of other engines keep their own name. */
export function voiceName(voice) {
  if (!voice) return "Default voice";
  if (voice.length > 3 && voice[2] === "_")
    return voice.slice(3).split("_").map((w) => w[0]?.toUpperCase() + w.slice(1)).join(" ");
  return voice;
}

/** The models that fit a search, with a heading for each kind: [{ title, models }]. The default comes first. */
export function modelGroups(models, search, label) {
  const words = search.toLowerCase().split(/\s+/).filter(Boolean);
  const groups = new Map();
  for (const m of [{ id: "", label: "Default", about: `${label} decides`, group: "" }, ...models]) {
    const title = m.id ? m.group || label : "";
    if (!words.every((w) => `${m.id} ${m.label} ${title}`.toLowerCase().includes(w))) continue;
    if (!groups.has(title)) groups.set(title, []);
    groups.get(title).push(m);
  }
  return [...groups].map(([title, found]) => ({ title, models: found }));
}

/** How a plugin is doing and what can be done with it, the main thing first. */
export function pluginRow(p) {
  const status = { soon: "Coming soon", available: "", installed: p.version ? `Installed, ${p.version}` : "Installed" }[p.state] ?? (p.state === "removing" ? "Removing…" : "Installing…");
  const actions = [];
  if (p.state === "available") actions.push({ label: "Install", act: "install", main: true });
  if (p.state === "installed") {
    actions.push({ label: "Open", act: "open", main: true });
    if (p.ours) actions.push({ label: "Update", act: "install" }, { label: "Remove", act: "remove" });
  }
  return { status, actions };
}

export function wakePhrase(info) {
  const word = (info.wake_words ?? [])[0] ?? info.name ?? "agent";
  return "Hey " + word.replace(/(^|\s)\S/g, (c) => c.toUpperCase());
}

export class Call {
  constructor() {
    this.connected = false;
    this.agents = [];
    this.voices = {};
    this.selected = "";
    this.active = null;
    this.state = "offline";
    this.muted = false;
    this.mic = true;
    this.version = "";
    this.level = 0; // 0..1, how loud the microphone is
    this.voice = 0; // 0..1, how loud the agent is
    this.workingSince = 0;
    this.approval = null;
    this.quiet();
  }

  /** Forget everything that only matters while it happens. */
  quiet() {
    this.hearing = this.transcribing = false;
    this.hearingAt = 0;
    this.caption = "";
    this.spokenAt = this.spokenFor = 0;
    this.said = { text: "", until: 0 };
    this.remark = { text: "", until: 0 };
    this.activity = "";
    this.helper = null; // the agent that works for the one you talk to
  }

  // ---------------------------------------------------------------- the link to the daemon
  connect(hello) {
    this.quiet();
    this.connected = true;
    this.version = hello.version ?? "";
    this.agents = hello.agents ?? [];
    this.voices = hello.voices ?? {};
    this.selected = hello.selected || this.agents[0]?.name || "";
    this.active = hello.active ?? null;
    this.state = hello.state ?? "idle";
    this.muted = !!hello.muted;
    this.mic = hello.mic !== false;
    this.workingSince = this.state === "thinking" ? now() : 0;
    this.approval = null;
    if (hello.approval) this.ask(hello.approval);
  }

  disconnect() {
    this.quiet();
    this.connected = false;
    this.state = "offline";
    this.active = this.approval = null;
    this.level = this.voice = 0;
  }

  ask(question) {
    if (this.approval?.id === question.id) return;
    const seconds = question.expires ? question.expires - Date.now() / 1000 : 0;
    this.approval = { ...question, at: now(), seconds: Math.max(1, seconds) };
  }

  apply(ev) {
    const t = ev.type;
    if (t === "level") {
      this.level = this.muted ? 0 : Math.min(1, (ev.value || 0) / FULL_SCALE_MIC);
      this.voice = Math.min(1, (ev.voice || 0) / FULL_SCALE_VOICE);
      return;
    }
    if (ev.replay) return; // what happened before this page opened
    if (t === "state") {
      this.state = ev.state ?? this.state;
      this.active = ev.agent ?? null;
      this.muted = !!ev.muted;
      if (ev.selected) this.selected = ev.selected;
      if (this.muted) this.level = 0;
      const waiting = this.state === "idle" || this.state === "listening";
      if (!waiting || this.muted) this.hearing = this.transcribing = false;
      if (waiting) {
        this.workingSince = 0;
        this.activity = "";
        this.helper = null;
        this.said.until = 0;
      } else if (this.state === "thinking" && !this.workingSince) this.workingSince = now();
      // The words can arrive just before the news that somebody speaks, so only old ones are dropped.
      else if (this.state === "speaking" && now() > this.spokenAt + this.spokenFor) this.caption = "";
    } else if (t === "snapshot") {
      this.mic = ev.mic ?? this.mic;
      this.agents = ev.agents ?? this.agents;
      this.voices = ev.voices ?? this.voices;
    } else if (t === "speaking") {
      this.caption = String(ev.text ?? "");
      this.spokenAt = now();
      this.spokenFor = Number(ev.seconds) || 0;
      this.said.until = 0;
    } else if (t === "user_speaking" || t === "barge_in") {
      this.hearing = true;
      this.transcribing = false;
      this.hearingAt = now();
      this.caption = "";
      this.said.until = this.remark.until = 0;
    } else if (t === "user_quiet") {
      this.hearing = false;
      this.transcribing = !!ev.transcribing;
      this.hearingAt = now();
    } else if (t === "ignored" || t === "wake" || t === "sleep") {
      this.hearing = this.transcribing = false;
      if (t === "wake") this.active = this.selected = ev.agent; // moving a call to another agent changes no state
      if (t === "ignored") this.remark = { text: `Heard “${ev.text ?? ""}”, but no wake word.`, until: now() + REMARK_S };
    } else if (t === "transcript" && ev.role === "user") {
      this.hearing = this.transcribing = false;
      if (!ev.queued) this.said = { text: String(ev.text ?? ""), until: now() + SAID_S };
    } else if (t === "activity") {
      if (ev.team) return; // the same as the team_message that follows
      this.activity = String(ev.text ?? "");
      this.said.until = 0;
    } else if (t === "team_message") {
      this.helper = ev.kind === "ask" ? ev.to : null;
      this.activity = ev.kind === "ask" ? String(ev.text ?? "") : "";
      this.said.until = 0;
    } else if (t === "log" && /^(Downloading|Loading)/.test(ev.message ?? "")) {
      this.remark = { text: ev.message, until: now() + 20 };
    } else if (t === "approval") {
      this.ask(ev);
    } else if (t === "approval_result" && this.approval?.id === ev.id) {
      this.approval = null;
    }
  }

  // ---------------------------------------------------------------- agents
  /** The agent on the line, or the one a message would go to. */
  get focus() {
    return this.active || this.selected;
  }

  agent(name = this.focus) {
    const i = this.agents.findIndex((a) => a.name === name);
    const info = i < 0 ? { name: name || "agent", type: "" } : this.agents[i];
    const type = TYPES[info.type] ?? {};
    return {
      ...info,
      label: info.label || info.name,
      available: info.available !== false,
      color: info.color ?? type.color ?? (i < 0 ? "#7c8aa5" : FALLBACK[i % FALLBACK.length]),
      icon: type.icon ?? "agent",
      install: type.install ?? "",
      resume: type.resume && info.session?.session_id ? `${type.resume} ${info.session.session_id}` : "",
    };
  }

  // ---------------------------------------------------------------- what to show
  /** offline, muted, idle, listening, hearing, transcribing, thinking, speaking or approval. */
  get mood() {
    if (!this.connected) return "offline";
    if (this.approval) return "approval";
    if (this.state === "thinking" || this.state === "speaking") return this.state; // muting is about the mic
    if (this.muted) return "muted";
    if (this.hearing || this.transcribing) {
      if (now() - this.hearingAt < HEARING_MAX_S) return this.hearing ? "hearing" : "transcribing";
      this.hearing = this.transcribing = false;
    }
    return this.state === "approval" ? "listening" : this.state;
  }

  /** The two lines under the bubble: { title, text, tone } with tone "spoken", "said", "code" or "hint". */
  get line() {
    const mood = this.mood;
    const who = this.agent();
    const t = now();
    const hint = (title, text) => ({ title, text, tone: "hint" });
    if (mood === "offline") return hint("Not running", "Start HeyAgent and this page comes back on its own.");
    if (mood === "approval") return hint("Needs your OK", "");
    if (mood === "speaking") return { title: "Speaking", text: this.caption, tone: "spoken" };
    if (this.said.until > t) return { title: mood === "thinking" ? "Thinking" : "You said", text: this.said.text, tone: "said" };
    if (mood === "thinking" && this.helper) return hint(`Working with ${this.agent(this.helper).label}`, this.activity);
    if (mood === "thinking") return hint(this.activity ? "Working" : "Thinking", this.activity);
    if (this.remark.until > t && mood !== "hearing") return hint(mood === "idle" ? "Asleep" : "Listening", this.remark.text);
    if (mood === "hearing") return hint("Hearing you", "");
    if (mood === "transcribing") return hint("Got it", "");
    if (mood === "muted") return hint("Muted", "Your microphone is off.");
    if (mood === "listening")
      return this.mic ? hint("Listening", "Go ahead, just talk.") : hint("On the line", "No microphone found, so type your message.");
    if (!who.available) return { title: `${who.label} isn't installed`, text: who.install, tone: "code" };
    if (!this.mic) return hint("Ready", "No microphone found, so type your message.");
    return hint("Asleep", `Say “${wakePhrase(who)}”`);
  }

  /** How much of the caption was spoken so far, 0 to 1. */
  get spoken() {
    return this.spokenFor > 0 ? Math.min(1, (now() - this.spokenAt) / this.spokenFor) : 1;
  }

  /** The part of the time to answer that is left, 1 to 0. */
  get timeLeft() {
    return this.approval ? Math.max(0, 1 - (now() - this.approval.at) / this.approval.seconds) : 0;
  }

  // ---------------------------------------------------------------- what a press does
  /** The big button, and a click on the bubble: { icon, label, send }. */
  get main() {
    const talk = { cmd: "talk", agent: this.focus };
    const mood = this.mood;
    if (mood === "speaking") return { icon: "stop", label: "Interrupt", send: [{ cmd: "stop" }] };
    if (mood === "thinking") return { icon: "stop", label: "Stop", send: [{ cmd: "stop", cancel: true }] };
    if (mood === "muted" && this.mic) return { icon: "mic", label: "Talk", send: [{ cmd: "mute", value: false }, talk] };
    if (mood === "idle" && this.mic) return { icon: "mic", label: "Talk", send: this.agent().available ? [talk] : [] };
    if (mood === "idle" || mood === "muted" || mood === "offline") return { icon: "mic", label: "Talk", send: [] };
    return { icon: "mic", label: "Listening", send: [] };
  }

  /** Switch to an agent. In a call, the call moves along, so you keep talking without saying its name. */
  pick(name) {
    if (!this.agents.some((a) => a.name === name) || name === this.focus) return [];
    this.selected = name;
    if (!this.active) return [{ cmd: "select", agent: name }];
    this.active = name;
    return [{ cmd: "select", agent: name }, { cmd: "talk", agent: name }];
  }
}

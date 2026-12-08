/**
 * Node.js port of HeyAgent's EventBus, SessionStore, and Engine.
 * Mirrors the original Python daemon's state machine:
 *   idle -> listening -> thinking -> speaking (plus approval + barge-in)
 *
 * Uses in-memory stubs for native PortAudio / faster-whisper / Kokoro ONNX and
 * local CLI agent binaries (which cannot run in AI Studio's Node.js container).
 * If ANTHROPIC_API_KEY is configured in process.env, Claude Code turns call the
 * real Anthropic Messages API server-side using VOICE_CALL_PROMPT.
 */

import crypto from "node:crypto";
import {
  ACKS,
  AgentConfig,
  AgentInfo,
  ApprovalDecision,
  ApprovalRequest,
  classifyApproval,
  DEFAULT_AGENT_VOICES,
  DEFAULT_AGENTS,
  DEFAULT_SETTINGS,
  describeTool,
  DoctorReport,
  EngineEvent,
  EngineSettings,
  EngineSnapshot,
  EngineState,
  GOODBYES,
  isEndPhrase,
  KOKORO_VOICES,
  matchWake,
  needsApproval,
  SentenceBuffer,
  SessionInfo,
  speakable,
  VOICE_CALL_PROMPT,
  asRequest,
} from "../src/shared/heyagent.ts";
import {
  BUILTIN_PLATFORMS,
  parseHackathonCommand,
  PlatformSource,
  safeHref,
  stripHtmlTags,
} from "../src/shared/hackathons.ts";
import { CustomSourceInput, runHackathonScrape } from "./scraper.ts";

// --------------------------------------------------------------------------- EventBus (events.py)
export class EventBus {
  private subs = new Set<(ev: EngineEvent) => void>();
  public history: EngineEvent[] = [];
  private maxHistory: number;

  constructor(maxHistory = 200) {
    this.maxHistory = maxHistory;
  }

  subscribe(fn: (ev: EngineEvent) => void): () => void {
    this.subs.add(fn);
    return () => {
      this.subs.delete(fn);
    };
  }

  emit(type: string, data: Record<string, unknown> = {}): EngineEvent {
    const event: EngineEvent = { type, ts: Date.now() / 1000, ...data };
    if (type !== "level") {
      this.history.push(event);
      if (this.history.length > this.maxHistory) {
        this.history.shift();
      }
    }
    for (const fn of [...this.subs]) {
      try {
        fn(event);
      } catch {
        // Broken subscriber must never kill the engine
      }
    }
    return event;
  }
}

// --------------------------------------------------------------------------- SessionStore (sessions.py)
export class SessionStore {
  private data = new Map<string, SessionInfo>();

  get(agent: string): string | undefined {
    return this.data.get(agent)?.session_id;
  }

  info(agent: string): SessionInfo {
    return { ...(this.data.get(agent) ?? {}) };
  }

  all(): Record<string, SessionInfo> {
    const out: Record<string, SessionInfo> = {};
    for (const [k, v] of this.data.entries()) {
      out[k] = { ...v };
    }
    return out;
  }

  set(agent: string, sessionId: string): void {
    const prev = this.data.get(agent) ?? {};
    const turns = prev.session_id === sessionId ? prev.turns ?? 0 : 0;
    this.data.set(agent, {
      session_id: sessionId,
      turns,
      updated: Date.now() / 1000,
    });
  }

  bump(agent: string): void {
    const prev = this.data.get(agent) ?? {};
    this.data.set(agent, {
      ...prev,
      session_id: prev.session_id || crypto.randomUUID(),
      turns: (prev.turns ?? 0) + 1,
      updated: Date.now() / 1000,
    });
  }

  reset(agent: string): void {
    this.data.delete(agent);
  }
}

// --------------------------------------------------------------------------- simulated agent scripting
interface SimulatedPlan {
  preActivities: { tool: string; input: Record<string, unknown>; delayMs: number }[];
  approval?: { tool: string; input: Record<string, unknown> };
  postActivities: { tool: string; input: Record<string, unknown>; delayMs: number }[];
  reply: string;
  deniedReply?: string;
}

function buildSimulatedPlan(agent: AgentConfig, prompt: string, turnCount: number): SimulatedPlan {
  const low = prompt.toLowerCase();

  // Package installation -> triggers PreToolUse approval on Claude Code
  const installMatch = prompt.match(/(?:install|add)\s+(?:the\s+)?([@a-z0-9._/-]+)(?:\s+package)?/i);
  if (
    (low.includes("install") || (low.includes("add") && low.includes("package"))) &&
    installMatch &&
    !["a", "an", "the", "some", "new"].includes(installMatch[1].toLowerCase())
  ) {
    const pkg = installMatch[1];
    return {
      preActivities: [
        { tool: "Read", input: { file_path: "package.json" }, delayMs: 420 },
      ],
      approval: {
        tool: "Bash",
        input: { command: `npm install ${pkg} --save` },
      },
      postActivities: [
        { tool: "Bash", input: { command: `npm install ${pkg} --save` }, delayMs: 550 },
        { tool: "Bash", input: { command: "npm test" }, delayMs: 500 },
      ],
      reply: `Done. I installed ${pkg} and the test suite passes cleanly. Anything else you want wired up with it?`,
      deniedReply: `Got it, I held off on installing ${pkg}. Want me to use a built-in helper instead?`,
    };
  }

  // Run tests / build / failing tests
  if (low.includes("test") || low.includes("build") || low.includes("fail")) {
    const wantsFix = low.includes("fix") || low.includes("patch") || low.includes("update");
    if (wantsFix) {
      return {
        preActivities: [
          { tool: "Read", input: { file_path: "tests/paths.test.ts" }, delayMs: 360 },
          { tool: "Grep", input: { pattern: "join(" }, delayMs: 380 },
        ],
        approval: {
          tool: "Edit",
          input: { file_path: "src/config/paths.ts" },
        },
        postActivities: [
          { tool: "Bash", input: { command: "npm test" }, delayMs: 520 },
        ],
        reply: "Done. I switched the path builder to cross-platform path joining, and all 42 tests pass now.",
        deniedReply: "Okay, I left the file untouched. Let me know if you want to look at the diff first.",
      };
    }
    return {
      preActivities: [
        { tool: "Bash", input: { command: "git status" }, delayMs: 320 },
        { tool: "Grep", input: { pattern: "formatPath" }, delayMs: 380 },
      ],
      approval: low.includes("run")
        ? { tool: "Bash", input: { command: "npm test" } }
        : undefined,
      postActivities: low.includes("run")
        ? [{ tool: "Bash", input: { command: "npm test" }, delayMs: 480 }]
        : [],
      reply:
        "One test builds a file path with hardcoded forward slashes, which breaks on Windows. Want me to fix it?",
      deniedReply: "No problem, I skipped running the test suite. Just tell me how you want to inspect it.",
    };
  }

  // Review / diff / PR / check changes
  if (low.includes("review") || low.includes("diff") || low.includes("change") || low.includes("git")) {
    return {
      preActivities: [
        { tool: "Bash", input: { command: "git diff" }, delayMs: 420 },
        { tool: "Read", input: { file_path: "src/config/paths.ts" }, delayMs: 380 },
      ],
      postActivities: [],
      reply:
        "Looks good to me. One small thing: the helper could cache the resolved path so it isn't recomputed on every call.",
    };
  }

  // Edit / refactor / write / create file
  if (
    low.includes("edit") ||
    low.includes("refactor") ||
    low.includes("write") ||
    low.includes("create") ||
    low.includes("delete") ||
    low.includes("fix") ||
    low.includes("yes") ||
    low.includes("go ahead")
  ) {
    const fileMatch = prompt.match(/([a-zA-Z0-9_-]+\.(?:ts|tsx|js|py|json|md|css))/);
    const targetFile = fileMatch ? fileMatch[1] : "src/auth.ts";
    return {
      preActivities: [
        { tool: "Read", input: { file_path: targetFile }, delayMs: 360 },
        { tool: "Grep", input: { pattern: "export " }, delayMs: 340 },
      ],
      approval: {
        tool: low.includes("create") || low.includes("write") ? "Write" : "Edit",
        input: { file_path: targetFile },
      },
      postActivities: [
        { tool: "Bash", input: { command: "npm run lint" }, delayMs: 460 },
      ],
      reply: `All set. I updated ${targetFile} and the checks came back clean. Want me to review the diff next?`,
      deniedReply: `Alright, I won't modify ${targetFile}. What would you like me to do instead?`,
    };
  }

  // Web fetch / docs / search
  if (low.includes("http") || low.includes("fetch") || low.includes("docs") || low.includes("search")) {
    const urlMatch = prompt.match(/https?:\/\/\S+/);
    const url = urlMatch ? urlMatch[0] : "https://docs.example.dev/api";
    return {
      preActivities: [
        { tool: "WebSearch", input: { query: prompt.slice(0, 40) }, delayMs: 450 },
      ],
      approval: urlMatch ? { tool: "WebFetch", input: { url } } : undefined,
      postActivities: [],
      reply:
        "I checked the references and the pattern is straightforward. You just need to export the handler and mount it before the fallback route.",
      deniedReply: "Skipped fetching that page. I can answer from the local workspace instead if you like.",
    };
  }

  // Folder / repo / summarize / readme
  if (
    low.includes("folder") ||
    low.includes("project") ||
    low.includes("readme") ||
    low.includes("summarize") ||
    low.includes("what's in") ||
    low.includes("whats in")
  ) {
    return {
      preActivities: [
        { tool: "Glob", input: { pattern: "**/*" }, delayMs: 320 },
        { tool: "Read", input: { file_path: "README.md" }, delayMs: 380 },
      ],
      postActivities: [],
      reply:
        "This is the HeyAgent workspace. It connects five coding agents to a shared voice loop with wake words, per-agent voices, live tool activity, and spoken approvals.",
    };
  }

  // Greeting / small talk
  if (/^(hi|hello|hey|yo|sup|how are you|who are you|test|testing)\b/i.test(low.trim())) {
    return {
      preActivities: [],
      postActivities: [],
      reply:
        `${agent.label} here, loud and clear. Ask me to inspect the project, run tests, edit a file, or switch agents by saying Hey Codex or Hey Gemini.`,
    };
  }

  // Default helpful conversational coding reply per agent personality
  const byType: Record<string, string[]> = {
    "claude-code": [
      "I checked the codebase context for that. If you want me to make the change or install a package, just say the word and I'll ask before touching files.",
      "Makes sense. I can inspect the relevant module and walk you through a clean fix, or run the tests first to confirm.",
    ],
    codex: [
      "Got it. I can tighten that up and verify it against the test suite right away. Want me to apply the patch?",
      "Sounds straightforward. From a quick pass over the repo, we can keep that small and avoid adding extra dependencies.",
    ],
    gemini: [
      "I looked across the workspace and see two clean ways to approach it. Should we keep it minimal first or refactor the helper together?",
      "Understood. I'm tracking that in our current session so you can keep iterating by voice or text.",
    ],
    opencode: [
      "Ready on that. I can scan the affected modules and draft the edits in this session whenever you're ready.",
      "Copy that. Say the filename or task you want me to focus on and I'll stream each step live.",
    ],
    cline: [
      "On it. Tell me which file you want changed or checked and I'll report back once it's done.",
      "Gotcha. I'm synced up on this session and ready to edit, search, or check your config.",
    ],
  };

  const options = byType[agent.type] ?? byType["claude-code"];
  return {
    preActivities: [
      { tool: "Glob", input: { pattern: "src/**/*" }, delayMs: 340 },
    ],
    postActivities: [],
    reply: options[turnCount % options.length],
  };
}

function pick<T>(items: T[]): T {
  return items[Math.floor(Math.random() * items.length)];
}

function sleep(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal?.aborted) return resolve();
    const timer = setTimeout(resolve, ms);
    signal?.addEventListener(
      "abort",
      () => {
        clearTimeout(timer);
        resolve();
      },
      { once: true }
    );
  });
}

// --------------------------------------------------------------------------- Pending approval waiter
interface QueuedApproval {
  req: ApprovalRequest;
  resolve?: (decision: ApprovalDecision | "timeout") => void;
  timer?: ReturnType<typeof setTimeout>;
}

// --------------------------------------------------------------------------- Engine (engine.py)
export class HeyAgentEngine {
  public bus = new EventBus(200);
  public sessions = new SessionStore();
  public settings: EngineSettings = { ...DEFAULT_SETTINGS };
  public agents = new Map<string, AgentConfig>();
  public state: EngineState = "idle";
  public active: string | null = null;
  public selected: string = "claude";
  public muted = false;
  public speechGen = 0;

  private chatHistory = new Map<string, { role: "user" | "assistant"; content: string }[]>();
  private turnBusy = false;
  private turnAbort: AbortController | null = null;
  private pendingText: string[] = [];
  private speakingBusy = false;
  private speakingTimer: ReturnType<typeof setTimeout> | null = null;
  private approvals: QueuedApproval[] = [];
  private alwaysTools = new Map<string, Set<string>>();
  private customSources: CustomSourceInput[] = [];
  private lastActivity = Date.now();
  private tickInterval: ReturnType<typeof setInterval>;

  constructor() {
    for (const a of DEFAULT_AGENTS) {
      this.agents.set(a.name, { ...a, wake_words: [...a.wake_words], extra_args: [...a.extra_args] });
    }
    this.bus.emit("log", {
      message: `Connected. ${this.agents.size} agents ready · voice engine: kokoro`,
    });
    this.tickInterval = setInterval(() => this.tickState(), 500);
  }

  public dispose(): void {
    clearInterval(this.tickInterval);
    if (this.speakingTimer) clearTimeout(this.speakingTimer);
    for (const q of this.approvals) {
      if (q.timer) clearTimeout(q.timer);
    }
  }

  private get wakeWordsMap(): Record<string, string[]> {
    const map: Record<string, string[]> = {};
    for (const [name, a] of this.agents.entries()) {
      map[name] = a.wake_words;
    }
    return map;
  }

  private hasAnthropicKey(): boolean {
    return Boolean(process.env.ANTHROPIC_API_KEY?.trim());
  }

  public voiceFor(name: string): string {
    return this.agents.get(name)?.voice || DEFAULT_AGENT_VOICES[name] || "af_heart";
  }

  public setCustomSources(raw: unknown): void {
    if (!Array.isArray(raw)) return;
    const cleaned: CustomSourceInput[] = [];
    for (const item of raw.slice(0, 12)) {
      if (!item || typeof item !== "object") continue;
      const obj = item as Record<string, unknown>;
      const id = typeof obj.id === "string" ? obj.id.trim().slice(0, 40) : "";
      const name = typeof obj.name === "string" ? stripHtmlTags(obj.name).slice(0, 60) : "";
      const listingUrl = typeof obj.listingUrl === "string" ? safeHref(obj.listingUrl) : null;
      if (!id || !name || !listingUrl) continue;
      cleaned.push({
        id,
        name,
        listingUrl,
        focus: typeof obj.focus === "string" ? stripHtmlTags(obj.focus).slice(0, 140) : undefined,
        color: typeof obj.color === "string" ? obj.color.slice(0, 20) : undefined,
      });
    }
    this.customSources = cleaned;
  }

  public getCustomSources(): CustomSourceInput[] {
    return [...this.customSources];
  }

  public getAllSources(): PlatformSource[] {
    const customs: PlatformSource[] = this.customSources.map((c) => ({
      id: c.id,
      name: c.name,
      focus: c.focus || "Custom hackathon platform",
      listingUrl: c.listingUrl,
      color: c.color || "#2dd4bf",
      builtIn: false,
      enabled: true,
    }));
    return [...BUILTIN_PLATFORMS, ...customs];
  }

  public snapshot(): EngineSnapshot {
    const list: AgentInfo[] = [];
    for (const [name, a] of this.agents.entries()) {
      const liveClaude = name === "claude" && this.hasAnthropicKey();
      list.push({
        name,
        label: a.label,
        type: a.type,
        wake_words: a.wake_words,
        voice: this.voiceFor(name),
        session: this.sessions.info(name),
        available: true,
        detail: liveClaude ? "live Anthropic API" : "simulated CLI adapter (web)",
        color: a.color,
      });
    }
    return {
      state: this.state,
      active: this.active,
      selected: this.selected,
      muted: this.muted,
      agents: list,
      voices: { ...KOKORO_VOICES },
      tts: "kokoro",
      settings: { ...this.settings },
      pending_approval: this.approvals[0]?.req ?? null,
      speech_gen: this.speechGen,
      anthropic_live: this.hasAnthropicKey(),
    };
  }

  public doctor(): DoctorReport {
    return {
      version: "0.1.0",
      runtime: `Node.js ${process.version}`,
      mode: this.hasAnthropicKey()
        ? "Web TUI + live Anthropic API (Claude) + simulated CLI adapters"
        : "Web TUI + Web Speech API + simulated CLI adapters",
      checks: [
        {
          label: "Express + SSE control channel (replaces TCP control.py)",
          ok: true,
          detail: "listening on 0.0.0.0:3000",
        },
        {
          label: "Browser Web Speech API (replaces faster-whisper / PortAudio)",
          ok: true,
          detail: "client-side microphone + wake matcher",
        },
        {
          label: "Kokoro voice catalog (mapped to Web SpeechSynthesis)",
          ok: true,
          detail: `${Object.keys(KOKORO_VOICES).length} curated voices ready`,
        },
        {
          label: "Claude Code PreToolUse voice approval hook",
          ok: true,
          detail: `approvals=${this.settings.approvals}, timeout=${this.settings.approval_timeout}s`,
        },
        {
          label: "ANTHROPIC_API_KEY (optional live Claude API)",
          ok: this.hasAnthropicKey(),
          detail: this.hasAnthropicKey() ? "configured" : "not set (using local voice-call stub)",
        },
        {
          label: "OPENAI_API_KEY (optional cloud STT/TTS)",
          ok: Boolean(process.env.OPENAI_API_KEY?.trim()),
          detail: process.env.OPENAI_API_KEY ? "configured" : "not set",
        },
        {
          label: "ELEVENLABS_API_KEY (optional cloud TTS)",
          ok: Boolean(process.env.ELEVENLABS_API_KEY?.trim()),
          detail: process.env.ELEVENLABS_API_KEY ? "configured" : "not set",
        },
      ],
      agents: [...this.agents.values()].map((a) => ({
        name: a.name,
        type: a.type,
        ok: true,
        voice: a.voice,
        detail:
          a.name === "claude" && this.hasAnthropicKey()
            ? "Anthropic Messages API"
            : `stub adapter (${a.command} CLI not installed in container)`,
      })),
    };
  }

  private setState(next: EngineState): void {
    if (next !== this.state) {
      this.state = next;
      this.bus.emit("state", {
        state: this.state,
        agent: this.active,
        selected: this.selected,
        muted: this.muted,
      });
    }
  }

  private emitState(): void {
    this.bus.emit("state", {
      state: this.state,
      agent: this.active,
      selected: this.selected,
      muted: this.muted,
    });
  }

  private chime(kind: "wake" | "sleep" | "error"): void {
    if (this.settings.chimes) {
      this.bus.emit("chime", { kind });
    }
  }

  private queueSpeech(text: string, agentName: string | null, voiceOverride?: string): void {
    const clean = speakable(text);
    if (!clean) return;
    const voice = voiceOverride || (agentName ? this.voiceFor(agentName) : "af_heart");
    const gen = this.speechGen;
    this.speakingBusy = true;
    this.lastActivity = Date.now();
    this.bus.emit("speaking", { agent: agentName, text: clean, voice, gen });

    // Fallback safety timer in case browser audio is muted or unavailable
    const estMs = Math.max(1600, Math.min(14000, clean.length * 68));
    if (this.speakingTimer) clearTimeout(this.speakingTimer);
    this.speakingTimer = setTimeout(() => {
      if (this.speechGen === gen && this.speakingBusy) {
        this.speakingBusy = false;
        this.lastActivity = Date.now();
        this.tickState();
      }
    }, estMs);
    this.tickState();
  }

  private stopSpeech(): void {
    this.speechGen += 1;
    this.speakingBusy = false;
    if (this.speakingTimer) {
      clearTimeout(this.speakingTimer);
      this.speakingTimer = null;
    }
    this.bus.emit("stop_speech", { gen: this.speechGen });
  }

  private tickState(): void {
    if (this.approvals.length > 0) {
      this.setState("approval");
      this.lastActivity = Date.now();
      return;
    }
    if (this.active === null) {
      if (!this.speakingBusy && this.state !== "idle") {
        this.setState("idle");
      }
      return;
    }
    if (this.turnBusy) {
      this.setState("thinking");
      this.lastActivity = Date.now();
      return;
    }
    if (this.speakingBusy) {
      this.setState("speaking");
      this.lastActivity = Date.now();
      return;
    }
    this.setState("listening");
    const timeoutMs = this.settings.conversation_timeout * 1000;
    if (timeoutMs > 0 && Date.now() - this.lastActivity > timeoutMs) {
      this.endConversation(false);
    }
  }

  // --------------------------------------------------------------------------- commands
  public handleCommand(cmd: Record<string, unknown>): void {
    const c = String(cmd.cmd ?? "");
    const requestedAgent = typeof cmd.agent === "string" && cmd.agent ? cmd.agent : this.selected;

    switch (c) {
      case "talk": {
        if (this.agents.has(requestedAgent)) {
          this.selected = requestedAgent;
          this.startConversation(requestedAgent, false, true);
        }
        break;
      }
      case "text": {
        const text = String(cmd.text ?? "").trim();
        if (!text || !this.agents.has(requestedAgent)) break;
        // If an approval is active and user types yes/no/always, honor it!
        if (this.approvals.length > 0) {
          const decision = classifyApproval(text);
          if (decision) {
            this.bus.emit("transcript", {
              role: "user",
              agent: this.approvals[0].req.agent,
              text,
            });
            this.resolveApproval(this.approvals[0].req.id, decision);
            break;
          }
        }
        // Check if user typed "Hey <other agent>, ..." to switch seamlessly
        const wake = matchWake(text, this.wakeWordsMap, this.settings.greetings);
        if (wake && wake.agent !== requestedAgent) {
          this.startConversation(wake.agent, !wake.remainder, true);
          if (wake.remainder) this.submit(wake.remainder);
          break;
        }
        if (wake && wake.agent === requestedAgent && wake.remainder) {
          this.selected = requestedAgent;
          if (this.active !== requestedAgent) {
            this.startConversation(requestedAgent, false, false);
          }
          this.submit(wake.remainder);
          break;
        }
        if (this.active && isEndPhrase(text, this.settings.end_phrases)) {
          this.bus.emit("transcript", { role: "user", agent: this.active, text });
          this.endConversation(true);
          break;
        }
        this.selected = requestedAgent;
        if (this.active !== requestedAgent) {
          this.startConversation(requestedAgent, false, false);
        }
        this.submit(text);
        break;
      }
      case "utterance": {
        const text = String(cmd.text ?? "").trim();
        if (!text) break;
        this.handleUtterance(text);
        break;
      }
      case "barge_in": {
        if (this.speakingBusy && this.active) {
          this.stopSpeech();
          this.bus.emit("barge_in", { agent: this.active });
          this.tickState();
        }
        break;
      }
      case "speech_done": {
        const gen = Number(cmd.gen ?? this.speechGen);
        if (gen === this.speechGen) {
          this.speakingBusy = false;
          if (this.speakingTimer) {
            clearTimeout(this.speakingTimer);
            this.speakingTimer = null;
          }
          this.lastActivity = Date.now();
          this.tickState();
        }
        break;
      }
      case "stop": {
        this.stopSpeech();
        if (cmd.cancel && this.turnAbort) {
          this.turnAbort.abort();
        }
        if (this.active) {
          this.bus.emit("barge_in", { agent: this.active });
        }
        this.tickState();
        break;
      }
      case "hangup": {
        this.stopSpeech();
        if (this.turnAbort) this.turnAbort.abort();
        this.endConversation(false);
        break;
      }
      case "mute": {
        this.muted = typeof cmd.value === "boolean" ? cmd.value : !this.muted;
        this.emitState();
        break;
      }
      case "select": {
        if (this.agents.has(requestedAgent)) {
          this.selected = requestedAgent;
          this.emitState();
        }
        break;
      }
      case "new_session": {
        const ag = this.agents.get(requestedAgent);
        if (ag) {
          this.sessions.reset(requestedAgent);
          this.chatHistory.delete(requestedAgent);
          this.alwaysTools.delete(requestedAgent);
          this.bus.emit("log", { message: `Started a fresh session for ${ag.label}` });
          this.bus.emit("snapshot", { ...this.snapshot() });
        }
        break;
      }
      case "set_session": {
        const sid = String(cmd.session_id ?? "").trim();
        const ag = this.agents.get(requestedAgent);
        if (ag && sid) {
          this.sessions.set(requestedAgent, sid);
          this.bus.emit("log", { message: `${ag.label} resumed session ${sid}` });
          this.bus.emit("snapshot", { ...this.snapshot() });
        }
        break;
      }
      case "preview_voice": {
        const voice = String(cmd.voice || this.voiceFor(requestedAgent));
        const text = String(
          cmd.text || `Hi, I'm ${voice}. This is how I sound on a call.`
        );
        this.stopSpeech();
        this.queueSpeech(text, requestedAgent, voice);
        break;
      }
      case "set_voice": {
        const voice = String(cmd.voice ?? "");
        const ag = this.agents.get(requestedAgent);
        if (ag && voice) {
          ag.voice = voice;
          this.bus.emit("log", { message: `${ag.label} now speaks as ${voice}` });
          this.bus.emit("snapshot", { ...this.snapshot() });
        }
        break;
      }
      case "update_settings": {
        const patch = (cmd.settings ?? {}) as Partial<EngineSettings>;
        if (typeof patch.chimes === "boolean") this.settings.chimes = patch.chimes;
        if (typeof patch.barge_in === "boolean") this.settings.barge_in = patch.barge_in;
        if (patch.approvals === "voice" || patch.approvals === "off") {
          this.settings.approvals = patch.approvals;
        }
        if (typeof patch.conversation_timeout === "number" && patch.conversation_timeout >= 0) {
          this.settings.conversation_timeout = Math.min(300, patch.conversation_timeout);
        }
        if (typeof patch.tts_speed === "number" && patch.tts_speed >= 0.6 && patch.tts_speed <= 1.6) {
          this.settings.tts_speed = patch.tts_speed;
        }
        this.bus.emit("snapshot", { ...this.snapshot() });
        break;
      }
      case "approval_request": {
        const agent = this.agents.has(requestedAgent) ? requestedAgent : "claude";
        const tool = String(cmd.tool ?? "Bash");
        const toolInput = (cmd.tool_input as Record<string, unknown>) ?? {
          command: String(cmd.detail ?? "npm install date-fns --save"),
        };
        if (!needsApproval({ tool_name: tool, tool_input: toolInput })) {
          this.bus.emit("activity", {
            agent,
            text: `${describeTool(tool, toolInput)} (safe, no approval needed)`,
          });
          break;
        }
        const summary = String(cmd.summary || describeTool(tool, toolInput));
        const detail = String(
          cmd.detail || toolInput.command || toolInput.file_path || toolInput.url || ""
        ).slice(0, 400);
        void this.requestApproval(agent, tool, summary, detail, String(cmd.id || crypto.randomUUID()));
        break;
      }
      case "test_approval": {
        const agent = "claude";
        this.selected = agent;
        if (this.active !== agent) {
          this.startConversation(agent, false, false);
        }
        const toolInput = { command: "npm install date-fns --save" };
        this.bus.emit("activity", { agent, text: "Reading package.json" });
        this.bus.emit("activity", { agent, text: "Searching for formatDate" });
        this.bus.emit("activity", { agent, text: "Running npm install date-fns" });
        void this.requestApproval(
          agent,
          "Bash",
          describeTool("Bash", toolInput),
          toolInput.command
        ).then((decision) => {
          if (decision === "allow" || decision === "always") {
            this.bus.emit("activity", { agent, text: "Installed date-fns@4.1.0" });
            const msg = "Done. Installed date-fns and the date tests are green.";
            this.bus.emit("transcript", {
              role: "agent",
              agent,
              text: msg,
              seconds: 1.4,
            });
            this.queueSpeech(msg, agent);
          } else if (decision === "deny") {
            const msg = "Okay, I skipped installing date-fns. Want me to use native Intl formatting instead?";
            this.bus.emit("transcript", { role: "agent", agent, text: msg, seconds: 0.4 });
            this.queueSpeech(msg, agent);
          }
        });
        break;
      }
      case "approval_decide": {
        const decision = cmd.decision as ApprovalDecision;
        if (decision === "allow" || decision === "always" || decision === "deny") {
          this.resolveApproval(typeof cmd.id === "string" ? cmd.id : null, decision);
        }
        break;
      }
      case "approval_cancel": {
        const rid = String(cmd.id ?? "");
        if (this.approvals[0]?.req.id === rid) {
          const item = this.approvals.shift()!;
          if (item.timer) clearTimeout(item.timer);
          this.bus.emit("approval_result", { id: rid, decision: "timeout" });
          item.resolve?.("timeout");
          this.askNextApproval();
          this.tickState();
        } else {
          this.approvals = this.approvals.filter((a) => a.req.id !== rid);
        }
        break;
      }
      case "say": {
        const text = String(cmd.text ?? "");
        const voice = typeof cmd.voice === "string" ? cmd.voice : this.voiceFor(requestedAgent);
        this.queueSpeech(text, requestedAgent, voice);
        break;
      }
      case "sync_custom_sources": {
        this.setCustomSources(cmd.sources);
        break;
      }
      case "scrape_hackathons": {
        if (Array.isArray(cmd.customSources)) {
          this.setCustomSources(cmd.customSources);
        }
        const ids = Array.isArray(cmd.platformIds)
          ? cmd.platformIds
              .filter((v): v is string => typeof v === "string" && v.trim().length > 0)
              .map((v) => v.trim().slice(0, 40))
          : [];
        const targetAgent = this.agents.has(requestedAgent) ? requestedAgent : this.selected;
        this.selected = targetAgent;
        if (this.active !== targetAgent) {
          this.startConversation(targetAgent, false, false);
        }
        const labelCmd = ids.length > 0 ? `/scrape ${ids.join(" ")}` : "/scrape";
        this.submit(labelCmd);
        break;
      }
      case "snapshot": {
        this.bus.emit("snapshot", { ...this.snapshot() });
        break;
      }
      default:
        break;
    }
  }

  // --------------------------------------------------------------------------- voice utterance routing (engine.py:_on_utterance)
  private handleUtterance(text: string): void {
    if (this.muted) return;

    if (this.approvals.length > 0) {
      const current = this.approvals[0];
      this.bus.emit("transcript", { role: "user", agent: current.req.agent, text });
      const decision = classifyApproval(text);
      if (decision) {
        this.resolveApproval(current.req.id, decision);
      } else {
        this.queueSpeech("Sorry, was that a yes or a no?", current.req.agent);
      }
      return;
    }

    if (this.active === null) {
      const m = matchWake(text, this.wakeWordsMap, this.settings.greetings);
      if (!m) {
        this.bus.emit("ignored", { text });
        return;
      }
      this.startConversation(m.agent, !m.remainder, true);
      if (m.remainder) {
        this.submit(m.remainder);
      }
      return;
    }

    this.lastActivity = Date.now();
    const m = matchWake(text, this.wakeWordsMap, this.settings.greetings);
    if (m && m.agent !== this.active) {
      this.startConversation(m.agent, !m.remainder, true);
      if (m.remainder) this.submit(m.remainder);
      return;
    }
    const cleanText = m && m.agent === this.active ? m.remainder || text : text;

    if (isEndPhrase(cleanText, this.settings.end_phrases)) {
      this.bus.emit("transcript", { role: "user", agent: this.active, text: cleanText });
      this.endConversation(true);
      return;
    }
    this.submit(cleanText);
  }

  // --------------------------------------------------------------------------- approvals
  private requestApproval(
    agent: string,
    tool: string,
    summary: string,
    detail: string,
    id: string = crypto.randomUUID()
  ): Promise<ApprovalDecision | "timeout"> {
    const allowedSet = this.alwaysTools.get(agent);
    if (allowedSet?.has(tool)) {
      this.bus.emit("approval_result", { id, agent, decision: "allow", auto: true });
      this.bus.emit("activity", { agent, text: `${summary} (auto-approved)` });
      return Promise.resolve("allow");
    }

    const label = this.agents.get(agent)?.label ?? agent;
    const req: ApprovalRequest = { id, agent, label, tool, summary, detail };

    return new Promise((resolve) => {
      const entry: QueuedApproval = { req, resolve };
      this.approvals.push(entry);
      if (this.approvals.length === 1) {
        this.presentCurrentApproval();
      }
    });
  }

  private presentCurrentApproval(): void {
    const entry = this.approvals[0];
    if (!entry) return;
    const { req } = entry;
    const question = `${req.label} wants to ${asRequest(req.summary)}. Is that okay?`;
    this.bus.emit("approval", { ...req });
    if (this.active === null && this.agents.has(req.agent)) {
      this.startConversation(req.agent, false, true);
    }
    this.setState("approval");
    this.queueSpeech(question, req.agent);
    this.lastActivity = Date.now();

    const timeoutMs = Math.max(10, this.settings.approval_timeout) * 1000;
    entry.timer = setTimeout(() => {
      if (this.approvals[0]?.req.id === req.id) {
        this.approvals.shift();
        this.bus.emit("approval_result", { id: req.id, agent: req.agent, decision: "timeout" });
        entry.resolve?.("timeout");
        this.askNextApproval();
        this.tickState();
      }
    }, timeoutMs);
  }

  private resolveApproval(rid: string | null, decision: ApprovalDecision): void {
    if (!this.approvals.length) return;
    const idx =
      rid === null
        ? 0
        : this.approvals.findIndex((a) => a.req.id === rid);
    if (idx < 0) return;
    const [entry] = this.approvals.splice(idx, 1);
    if (entry.timer) clearTimeout(entry.timer);
    const { req } = entry;

    if (decision === "always") {
      let set = this.alwaysTools.get(req.agent);
      if (!set) {
        set = new Set();
        this.alwaysTools.set(req.agent, set);
      }
      set.add(req.tool);
    }

    const message =
      decision === "deny"
        ? "The user said no. Ask them what they'd like instead."
        : undefined;
    this.bus.emit("approval_result", {
      id: req.id,
      agent: req.agent,
      decision,
      message,
    });
    const spokenAck =
      decision === "allow"
        ? "Okay."
        : decision === "always"
          ? "Okay, I won't ask again this call."
          : "Got it, I won't.";
    this.stopSpeech();
    this.queueSpeech(spokenAck, req.agent);
    this.lastActivity = Date.now();
    entry.resolve?.(decision);
    if (idx === 0) this.askNextApproval();
    this.tickState();
  }

  private askNextApproval(): void {
    if (this.approvals.length > 0) {
      this.presentCurrentApproval();
    }
  }

  // --------------------------------------------------------------------------- conversation
  private startConversation(agent: string, greet = true, doChime = true): void {
    const switching = this.active !== null && this.active !== agent;
    const ag = this.agents.get(agent);
    if (!ag) return;
    this.active = agent;
    this.selected = agent;
    this.lastActivity = Date.now();
    if (doChime) this.chime("wake");
    this.bus.emit("wake", { agent, label: ag.label });
    if (greet) {
      this.queueSpeech(switching ? `${ag.label} here.` : pick(ACKS), agent);
    } else {
      this.setState("listening");
    }
  }

  private endConversation(sayBye = true): void {
    if (this.active === null) return;
    const prev = this.active;
    if (sayBye) {
      this.queueSpeech(pick(GOODBYES), prev);
    }
    this.bus.emit("sleep", { agent: prev });
    this.alwaysTools.delete(prev);
    this.active = null;
    this.chime("sleep");
    this.setState("idle");
  }

  private submit(text: string): void {
    const agentName = this.active || this.selected;
    if (this.turnBusy) {
      this.pendingText.push(text);
      this.bus.emit("transcript", { role: "user", agent: agentName, text, queued: true });
      return;
    }
    const ag = this.agents.get(agentName);
    if (!ag) return;
    this.stopSpeech();
    this.bus.emit("transcript", { role: "user", agent: ag.name, text });
    this.turnBusy = true;
    this.setState("thinking");
    void this.runTurn(ag, text);
  }

  private async runTurn(agent: AgentConfig, text: string): Promise<void> {
    const started = Date.now();
    const ac = new AbortController();
    this.turnAbort = ac;
    let gotText = false;

    const fillerMs = this.settings.thinking_filler_after * 1000;
    const fillerTimer =
      fillerMs > 0
        ? setTimeout(() => {
            if (!gotText && this.state === "thinking" && this.active === agent.name && this.approvals.length === 0) {
              this.queueSpeech(pick(this.settings.thinking_fillers), agent.name);
            }
          }, fillerMs)
        : null;

    try {
      let reply: string;
      let action: { kind: "open_hackathons"; label: string } | undefined;

      const hackCmd = parseHackathonCommand(text, this.getAllSources());

      if (hackCmd && hackCmd.kind === "open") {
        gotText = true;
        reply = "Opening the hackathon browser.";
        action = { kind: "open_hackathons", label: "Open Browser" };
        this.bus.emit("open_hackathons", {
          filters: {
            platforms: hackCmd.platformIds,
            mode: hackCmd.modeFilter,
            theme: hackCmd.themeFilter,
            deadlineWindow: hackCmd.deadlineFilter,
          },
        });
        this.queueSpeech(reply, agent.name);
      } else if (hackCmd && hackCmd.kind === "scrape") {
        const targetCount =
          hackCmd.platformIds.length > 0
            ? hackCmd.platformIds.length
            : this.getAllSources().length;
        const startLabel = `Scraping ${targetCount} hackathon platform${targetCount === 1 ? "" : "s"}…`;
        this.bus.emit("activity", { agent: agent.name, text: startLabel });
        this.bus.emit("partial", { agent: agent.name, text: startLabel });

        const result = await runHackathonScrape({
          platformIds: hackCmd.platformIds.length > 0 ? hackCmd.platformIds : undefined,
          customSources: this.customSources,
          onProgress: (ev) => {
            if (ac.signal.aborted) return;
            this.bus.emit("hackathon_progress", { ...ev });
            if (ev.phase === "start") {
              this.bus.emit("activity", {
                agent: agent.name,
                text: `Scraping ${ev.platformName}…`,
              });
              this.bus.emit("partial", {
                agent: agent.name,
                text: `Scraping ${ev.platformName}…`,
              });
            } else if (ev.status) {
              const st = ev.status;
              const detail =
                st.state === "ok"
                  ? `${ev.platformName}: ${st.count} upcoming hackathon${st.count === 1 ? "" : "s"}`
                  : st.state === "spa_empty"
                    ? `${ev.platformName}: 0 (client-rendered · use Paste HTML)`
                    : st.state === "blocked"
                      ? `${ev.platformName}: blocked (HTTP ${st.httpStatus ?? "?"})`
                      : `${ev.platformName}: ${st.message}`;
              this.bus.emit("activity", { agent: agent.name, text: detail });
            }
          },
        });

        reply = result.summary;
        action = { kind: "open_hackathons", label: "Open Browser" };
        gotText = true;

        if (!ac.signal.aborted) {
          this.bus.emit("hackathons_result", {
            events: result.events,
            statuses: result.statuses,
            scrapedAt: result.scrapedAt,
            summary: result.summary,
            openBrowser: hackCmd.openBrowser,
            filters: {
              platforms: hackCmd.platformIds,
              mode: hackCmd.modeFilter,
              theme: hackCmd.themeFilter,
              deadlineWindow: hackCmd.deadlineFilter,
            },
          });
          const sb = new SentenceBuffer(12);
          const sentences = [...sb.push(reply), ...sb.flush()];
          this.bus.emit("partial", { agent: agent.name, text: reply });
          for (const s of sentences) {
            this.queueSpeech(s, agent.name);
          }
        }
      } else if (agent.name === "claude" && this.hasAnthropicKey()) {
        reply = await this.callAnthropic(agent, text, ac.signal, () => {
          gotText = true;
        });
      } else {
        const turns = this.sessions.info(agent.name).turns ?? 0;
        const plan = buildSimulatedPlan(agent, text, turns);

        for (const step of plan.preActivities) {
          if (ac.signal.aborted) break;
          await sleep(step.delayMs, ac.signal);
          if (ac.signal.aborted) break;
          const desc = describeTool(step.tool, step.input);
          this.bus.emit("activity", { agent: agent.name, text: desc });
          this.bus.emit("partial", { agent: agent.name, text: `${desc}…` });
        }

        let denied = false;
        if (
          !ac.signal.aborted &&
          plan.approval &&
          agent.type === "claude-code" &&
          this.settings.approvals === "voice" &&
          needsApproval({ tool_name: plan.approval.tool, tool_input: plan.approval.input })
        ) {
          const summary = describeTool(plan.approval.tool, plan.approval.input);
          const detail = String(
            plan.approval.input.command ??
              plan.approval.input.file_path ??
              plan.approval.input.url ??
              ""
          );
          this.bus.emit("activity", { agent: agent.name, text: summary });
          gotText = true; // don't overlap filler while asking approval
          const verdict = await this.requestApproval(
            agent.name,
            plan.approval.tool,
            summary,
            detail
          );
          if (verdict === "deny" || verdict === "timeout") {
            denied = true;
          }
        }

        if (!denied && !ac.signal.aborted) {
          for (const step of plan.postActivities) {
            await sleep(step.delayMs, ac.signal);
            if (ac.signal.aborted) break;
            const desc = describeTool(step.tool, step.input);
            this.bus.emit("activity", { agent: agent.name, text: desc });
            this.bus.emit("partial", { agent: agent.name, text: `${desc}…` });
          }
        }

        await sleep(280, ac.signal);
        reply = denied && plan.deniedReply ? plan.deniedReply : plan.reply;
        gotText = true;

        if (!ac.signal.aborted) {
          const sb = new SentenceBuffer(12);
          const sentences = [...sb.push(reply), ...sb.flush()];
          this.bus.emit("partial", { agent: agent.name, text: reply });
          for (const s of sentences) {
            this.queueSpeech(s, agent.name);
          }
        }
      }

      if (!ac.signal.aborted) {
        if (!this.sessions.get(agent.name)) {
          this.sessions.set(agent.name, crypto.randomUUID());
        }
        this.sessions.bump(agent.name);
        const seconds = Math.round(((Date.now() - started) / 1000) * 10) / 10;
        this.bus.emit("transcript", {
          role: "agent",
          agent: agent.name,
          text: reply,
          seconds,
          session: this.sessions.get(agent.name),
          ...(action ? { action } : {}),
        });
      }
    } catch (err) {
      if (!ac.signal.aborted) {
        const msg = err instanceof Error ? err.message : String(err);
        this.bus.emit("error", { agent: agent.name, message: msg });
        this.queueSpeech(
          "Sorry, something went wrong on my side. Check the HeyAgent window.",
          agent.name
        );
      }
    } finally {
      if (fillerTimer) clearTimeout(fillerTimer);
      this.turnBusy = false;
      this.turnAbort = null;
      this.lastActivity = Date.now();
      this.bus.emit("snapshot", { ...this.snapshot() });
      this.tickState();
      if (this.pendingText.length > 0 && this.active) {
        const queued = this.pendingText.join(" ");
        this.pendingText = [];
        this.handleCommand({ cmd: "text", agent: agent.name, text: queued });
      }
    }
  }

  private async callAnthropic(
    agent: AgentConfig,
    text: string,
    signal: AbortSignal,
    onFirstToken: () => void
  ): Promise<string> {
    const history = this.chatHistory.get(agent.name) ?? [];
    history.push({ role: "user", content: text });
    const trimmed = history.slice(-40);

    const res = await fetch("https://api.anthropic.com/v1/messages", {
      method: "POST",
      headers: {
        "content-type": "application/json",
        "x-api-key": process.env.ANTHROPIC_API_KEY || "",
        "anthropic-version": "2023-06-01",
      },
      body: JSON.stringify({
        model: "claude-sonnet-4-20250514",
        max_tokens: 512,
        system: VOICE_CALL_PROMPT,
        messages: trimmed,
      }),
      signal,
    });

    if (!res.ok) {
      const body = await res.text().catch(() => "");
      throw new Error(`Anthropic API ${res.status}: ${body.slice(0, 180)}`);
    }

    const data = (await res.json()) as {
      content?: { type: string; text?: string }[];
    };
    onFirstToken();
    const reply =
      data.content
        ?.filter((b) => b.type === "text" && b.text)
        .map((b) => b.text)
        .join(" ")
        .trim() || "I didn't have a reply for that.";

    trimmed.push({ role: "assistant", content: reply });
    this.chatHistory.set(agent.name, trimmed);

    const sb = new SentenceBuffer(12);
    for (const s of [...sb.push(reply), ...sb.flush()]) {
      this.queueSpeech(s, agent.name);
    }
    return reply;
  }
}

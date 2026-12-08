/**
 * Shared constants, types, and pure logic ported directly from Python HeyAgent:
 * - tui.py (palette, block logo font, color math)
 * - speech/tts.py (KOKORO_VOICES, DEFAULT_AGENT_VOICES)
 * - speech/wake.py (matchWake, isEndPhrase)
 * - speech/audio.py (speakable, SentenceBuffer)
 * - engine.py (classifyApproval, GOODBYES, ACKS)
 * - approve.py (needsApproval, EDIT_TOOLS, SAFE_COMMAND_PREFIXES)
 * - agents/activity.py (describeTool, asRequest)
 * - prompts.py (VOICE_CALL_PROMPT, firstTurnWrapper)
 * - config.py (DEFAULT_AGENTS, DEFAULT_GENERAL, CONFIG_TEMPLATE)
 */

// --------------------------------------------------------------------------- palette
export const BG = "#0b0e14";
export const PANEL = "#11151f";
export const PANEL_2 = "#161b27";
export const MUTED = "#6b7280";
export const TEXT = "#e5e7eb";
export const USER = "#94a3b8";
export const AMBER = "#fbbf24";
export const GREEN = "#22c55e";
export const RED = "#ef4444";

export const TYPE_COLORS: Record<string, string> = {
  "claude-code": "#e07a5f",
  anthropic: "#e07a5f",
  codex: "#10b981",
  gemini: "#4f8df7",
  opencode: "#f5b83d",
  cline: "#a78bfa",
};

export const FALLBACK_COLORS = ["#f472b6", "#22d3ee", "#fb923c", "#84cc16", "#e879f9"];

export const TYPE_ICONS: Record<string, string> = {
  "claude-code": "◉",
  anthropic: "◉",
  codex: "◎",
  gemini: "◈",
  opencode: "■",
  cline: "◆",
};

export type EngineState =
  | "idle"
  | "listening"
  | "hearing"
  | "thinking"
  | "speaking"
  | "approval"
  | "muted"
  | "offline";

export const STATE_LABEL: Record<EngineState, string> = {
  idle: "SLEEPING",
  listening: "LISTENING",
  hearing: "HEARING YOU",
  thinking: "THINKING",
  speaking: "SPEAKING",
  approval: "NEEDS YOUR OK",
  muted: "MUTED",
  offline: "OFFLINE",
};

// Tiny 3-row block font from tui.py
export const LOGO_FONT: Record<string, [string, string, string]> = {
  H: ["█ █", "█▀█", "▀ ▀"],
  E: ["█▀▀", "█▀▀", "▀▀▀"],
  Y: ["█ █", "▀▄▀", " ▀ "],
  A: ["█▀█", "█▀█", "▀ ▀"],
  G: ["█▀▀", "█ ▄", "▀▀▀"],
  N: ["█▄ █", "█ ▀█", "▀  ▀"],
  T: ["▀█▀", " █ ", " ▀ "],
  " ": [" ", " ", " "],
};

// --------------------------------------------------------------------------- color math
export function hexToRgb(hex: string): [number, number, number] {
  const h = hex.replace(/^#/, "");
  return [
    parseInt(h.slice(0, 2), 16) || 0,
    parseInt(h.slice(2, 4), 16) || 0,
    parseInt(h.slice(4, 6), 16) || 0,
  ];
}

export function rgbToHex(r: number, g: number, b: number): string {
  const clamp = (v: number) => Math.max(0, Math.min(255, Math.floor(v)));
  return (
    "#" +
    [clamp(r), clamp(g), clamp(b)]
      .map((n) => n.toString(16).padStart(2, "0"))
      .join("")
  );
}

export function mix(a: string, b: string, t: number): string {
  const [ra, ga, ba] = hexToRgb(a);
  const [rb, gb, bb] = hexToRgb(b);
  return rgbToHex(ra + (rb - ra) * t, ga + (gb - ga) * t, ba + (bb - ba) * t);
}

function rgbToHls(r: number, g: number, b: number): [number, number, number] {
  const maxc = Math.max(r, g, b);
  const minc = Math.min(r, g, b);
  const l = (minc + maxc) / 2;
  if (minc === maxc) return [0, l, 0];
  const s = l <= 0.5 ? (maxc - minc) / (maxc + minc) : (maxc - minc) / (2 - maxc - minc);
  const rc = (maxc - r) / (maxc - minc);
  const gc = (maxc - g) / (maxc - minc);
  const bc = (maxc - b) / (maxc - minc);
  let h = 0;
  if (r === maxc) h = bc - gc;
  else if (g === maxc) h = 2 + rc - bc;
  else h = 4 + gc - rc;
  h = ((h / 6) % 1 + 1) % 1;
  return [h, l, s];
}

function hlsValue(m1: number, m2: number, hue: number): number {
  const h = ((hue % 1) + 1) % 1;
  if (h < 1 / 6) return m1 + (m2 - m1) * h * 6;
  if (h < 0.5) return m2;
  if (h < 2 / 3) return m1 + (m2 - m1) * (2 / 3 - h) * 6;
  return m1;
}

function hlsToRgb(h: number, l: number, s: number): [number, number, number] {
  if (s === 0) return [l, l, l];
  const m2 = l <= 0.5 ? l * (1 + s) : l + s - l * s;
  const m1 = 2 * l - m2;
  return [
    hlsValue(m1, m2, h + 1 / 3),
    hlsValue(m1, m2, h),
    hlsValue(m1, m2, h - 1 / 3),
  ];
}

export function shift(color: string, degrees: number): string {
  const [r, g, b] = hexToRgb(color).map((v) => v / 255);
  const [h, l, s] = rgbToHls(r, g, b);
  const [nr, ng, nb] = hlsToRgb((h + degrees / 360) % 1, Math.min(0.85, l * 1.1), s);
  return rgbToHex(nr * 255, ng * 255, nb * 255);
}

export function agentColor(info: { color?: string; type?: string }, index = 0): string {
  return (
    info.color ||
    TYPE_COLORS[info.type ?? ""] ||
    FALLBACK_COLORS[index % FALLBACK_COLORS.length]
  );
}

// --------------------------------------------------------------------------- voices (speech/tts.py)
export const KOKORO_VOICES: Record<string, string> = {
  af_heart: "American woman, warm (the most natural)",
  af_bella: "American woman, bright and expressive",
  af_nicole: "American woman, soft and close",
  af_sarah: "American woman, clear",
  af_aoede: "American woman, calm",
  am_michael: "American man, friendly",
  am_fenrir: "American man, deep",
  am_puck: "American man, upbeat",
  am_echo: "American man, relaxed",
  bf_emma: "British woman, polished",
  bf_isabella: "British woman, warm",
  bm_george: "British man, classic butler (very Jarvis)",
  bm_fable: "British man, storyteller",
  bm_lewis: "British man, deep",
};

export const DEFAULT_AGENT_VOICES: Record<string, string> = {
  claude: "af_heart",
  codex: "am_michael",
  gemini: "bf_emma",
  opencode: "am_fenrir",
  cline: "af_bella",
};

export function voiceDisplayName(voiceId: string): string {
  const part = voiceId.split("_").pop() || voiceId;
  return part.charAt(0).toUpperCase() + part.slice(1);
}

// --------------------------------------------------------------------------- prompts (prompts.py)
export const VOICE_CALL_PROMPT =
  "You are talking with the user over a live voice call through HeyAgent. " +
  "Everything you write will be read aloud by a text-to-speech voice, and the user's words reach you " +
  "through speech recognition, so expect small transcription mistakes and infer what they meant. " +
  "Speak like a sharp, friendly colleague on a phone call: short, natural, conversational sentences, " +
  "usually one to three sentences per turn. " +
  "Never use markdown, bullet points, headings, tables, emoji, or code blocks in what you say. " +
  "Do not read out file paths, long identifiers, URLs, or code; describe them briefly instead " +
  "(for example 'I updated the config loader' rather than a path). " +
  "If a task takes real work, you may do it with your tools, then give a brief spoken summary of what you did. " +
  "Before a long task, say one short line such as 'Sure, give me a moment.' " +
  "Ask a short clarifying question when the request is ambiguous. " +
  "Do not say you are an AI text model or that you cannot hear; just carry the conversation.";

export function firstTurnWrapper(userText: string, prompt = VOICE_CALL_PROMPT): string {
  return (
    `[HeyAgent voice call instructions, follow them for this whole conversation]\n${prompt}\n\n` +
    `[The user just said]\n${userText}`
  );
}

// --------------------------------------------------------------------------- defaults (config.py)
export interface AgentConfig {
  name: string;
  type: "claude-code" | "codex" | "gemini" | "opencode" | "cline" | "anthropic";
  label: string;
  voice: string;
  wake_words: string[];
  command: string;
  workdir: string;
  extra_args: string[];
  timeout: number;
  color?: string;
}

export const DEFAULT_AGENTS: AgentConfig[] = [
  {
    name: "claude",
    type: "claude-code",
    label: "Claude Code",
    voice: "af_heart",
    wake_words: ["claude", "cloud", "clod", "claud", "clawed"],
    command: "claude",
    workdir: "~",
    extra_args: [],
    timeout: 600,
  },
  {
    name: "codex",
    type: "codex",
    label: "Codex",
    voice: "am_michael",
    wake_words: ["codex", "codecs", "codex's", "kodak's"],
    command: "codex",
    workdir: "~",
    extra_args: [],
    timeout: 600,
  },
  {
    name: "gemini",
    type: "gemini",
    label: "Gemini",
    voice: "bf_emma",
    wake_words: ["gemini", "jiminy", "gemine", "germany"],
    command: "gemini",
    workdir: "~",
    extra_args: [],
    timeout: 600,
  },
  {
    name: "opencode",
    type: "opencode",
    label: "OpenCode",
    voice: "am_fenrir",
    wake_words: ["open code", "opencode", "open coat"],
    command: "opencode",
    workdir: "~",
    extra_args: [],
    timeout: 600,
  },
  {
    name: "cline",
    type: "cline",
    label: "Cline",
    voice: "af_bella",
    wake_words: ["cline", "klein", "kline", "clyne"],
    command: "cline",
    workdir: "~",
    extra_args: [],
    timeout: 600,
  },
];

export interface EngineSettings {
  default_agent: string;
  conversation_timeout: number;
  end_phrases: string[];
  greetings: string[];
  barge_in: boolean;
  thinking_filler_after: number;
  thinking_fillers: string[];
  chimes: boolean;
  approvals: "voice" | "off";
  approval_timeout: number;
  tts_speed: number;
}

export const DEFAULT_SETTINGS: EngineSettings = {
  default_agent: "claude",
  conversation_timeout: 12.0,
  end_phrases: [
    "bye",
    "goodbye",
    "that's all",
    "thats all",
    "stop listening",
    "hang up",
    "thank you bye",
  ],
  greetings: ["hey", "hi", "hello", "okay", "ok", "yo", "hay", "a"],
  barge_in: true,
  thinking_filler_after: 2.5,
  thinking_fillers: ["One sec.", "Let me check.", "Give me a moment."],
  chimes: true,
  approvals: "voice",
  approval_timeout: 90,
  tts_speed: 1.05,
};

export const GOODBYES = [
  "Talk soon.",
  "Okay, I'm here if you need me.",
  "Catch you later.",
];

export const ACKS = ["Yeah?", "I'm here.", "What's up?", "Go ahead."];

export const CONFIG_TEMPLATE = `# HeyAgent configuration (migrated to Node.js web runtime)

[general]
default_agent = "claude"
conversation_timeout = 12.0   # seconds HeyAgent keeps listening after a reply
barge_in = true               # talk over the agent to interrupt it
approvals = "voice"           # Claude Code asks before risky tool calls
chimes = true                 # soft two-note wake/sleep earcons

[wake]
engine = "web-speech"         # browser SpeechRecognition + fuzzy wake matcher

[tts]
backend = "kokoro"            # mapped to browser SpeechSynthesis voices
speed = 1.05

[agents.claude]
voice = "af_heart"
type = "claude-code"
wake_words = ["claude", "cloud", "clod"]

[agents.codex]
voice = "am_michael"
type = "codex"
wake_words = ["codex", "codecs"]

[agents.gemini]
voice = "bf_emma"
type = "gemini"
wake_words = ["gemini", "jiminy"]

[agents.opencode]
voice = "am_fenrir"
type = "opencode"
wake_words = ["open code", "opencode"]

[agents.cline]
voice = "af_bella"
type = "cline"
wake_words = ["cline", "klein", "kline"]`;

// --------------------------------------------------------------------------- wake word (speech/wake.py)
const WORD_RE = /[a-z0-9']+/g;

export function normalizeWords(text: string): string[] {
  return text.toLowerCase().replace(/’/g, "'").match(WORD_RE) ?? [];
}

/** Longest-common-subsequence ratio equivalent to Python difflib.SequenceMatcher.ratio() */
function sequenceSimilarity(a: string, b: string): number {
  if (a === b) return 1;
  const m = a.length;
  const n = b.length;
  if (!m || !n) return 0;
  const dp: number[] = new Array(n + 1).fill(0);
  for (let i = 1; i <= m; i++) {
    let prev = 0;
    for (let j = 1; j <= n; j++) {
      const tmp = dp[j];
      dp[j] = a[i - 1] === b[j - 1] ? prev + 1 : Math.max(dp[j], dp[j - 1]);
      prev = tmp;
    }
  }
  return (2 * dp[n]) / (m + n);
}

function similar(a: string, b: string): boolean {
  if (a === b) return true;
  if (a.length < 4 || b.length < 4) return false;
  return sequenceSimilarity(a, b) >= 0.8;
}

export interface WakeMatch {
  agent: string;
  remainder: string;
}

export function matchWake(
  text: string,
  wakeWords: Record<string, string[]>,
  greetings?: string[],
  requireGreeting = true,
  searchWords = 4
): WakeMatch | null {
  const greets = (greetings ?? ["hey", "hi", "hello", "okay", "ok", "yo"]).map((g) =>
    g.toLowerCase()
  );
  const lower = text.toLowerCase().replace(/’/g, "'");
  const rawTokens: { token: string; start: number }[] = [];
  for (const m of lower.matchAll(WORD_RE)) {
    if (m.index !== undefined) {
      rawTokens.push({ token: m[0], start: m.index });
    }
  }
  if (!rawTokens.length) return null;

  const limit = Math.min(searchWords, rawTokens.length);
  for (let i = 0; i < limit; i++) {
    for (const [agent, words] of Object.entries(wakeWords)) {
      for (const w of words) {
        const wTokens = normalizeWords(w);
        const n = wTokens.length;
        if (i + n > rawTokens.length) continue;
        let ok = true;
        for (let k = 0; k < n; k++) {
          if (!similar(rawTokens[i + k].token, wTokens[k])) {
            ok = false;
            break;
          }
        }
        if (!ok) continue;
        const prev = rawTokens.slice(0, i).map((r) => r.token);
        if (requireGreeting && !prev.some((p) => greets.includes(p))) continue;
        const endIdx = i + n;
        let remainder = endIdx < rawTokens.length ? text.slice(rawTokens[endIdx].start) : "";
        remainder = remainder.replace(/^[\s,.!?;:-]+|[\s,.!?;:-]+$/g, "");
        return { agent, remainder };
      }
    }
  }
  return null;
}

export function isEndPhrase(text: string, phrases: string[]): boolean {
  const words = normalizeWords(text).join(" ");
  if (!words) return false;
  const wordCount = words.split(" ").length;
  for (const p of phrases) {
    const pNorm = normalizeWords(p).join(" ");
    if (!pNorm) continue;
    const pCount = pNorm.split(" ").length;
    if (words === pNorm || (words.endsWith(" " + pNorm) && wordCount <= pCount + 2)) {
      return true;
    }
  }
  return false;
}

// --------------------------------------------------------------------------- approvals (engine.py & approve.py)
const YES_WORDS = new Set([
  "yes", "yeah", "yep", "yup", "sure", "ok", "okay", "approve", "approved", "allow", "fine",
  "alright", "affirmative", "please", "correct", "absolutely", "definitely", "go", "proceed",
  "continue", "do",
]);

const NO_WORDS = new Set([
  "no", "nope", "nah", "don't", "dont", "stop", "cancel", "deny", "denied", "wait", "hold",
  "negative", "never", "skip",
]);

const ALWAYS_PHRASES = [
  "always", "don't ask", "dont ask", "every time", "for the rest", "stop asking",
];

export type ApprovalDecision = "allow" | "always" | "deny";

export function classifyApproval(text: string): ApprovalDecision | null {
  const low = text.toLowerCase().replace(/’/g, "'").trim();
  const words = low
    .split(/\s+/)
    .map((w) => w.replace(/^[.,!?;:"']+|[.,!?;:"']+$/g, ""));
  if (
    ALWAYS_PHRASES.some((p) => low.includes(p)) &&
    !low.startsWith("no") &&
    !low.startsWith("nope") &&
    !low.startsWith("nah")
  ) {
    return "always";
  }
  if (words.some((w) => NO_WORDS.has(w))) return "deny";
  if (words.some((w) => YES_WORDS.has(w))) return "allow";
  return null;
}

export const EDIT_TOOLS = new Set(["Write", "Edit", "MultiEdit", "NotebookEdit"]);
export const SAFE_COMMAND_PREFIXES = [
  "ls", "dir", "pwd", "cat ", "head ", "tail ", "echo ", "git status", "git diff", "git log",
  "git show", "git branch", "which ", "where ", "type ", "wc ",
];
export const HOOK_MATCHER = "Bash|Write|Edit|MultiEdit|NotebookEdit|WebFetch|mcp__.*";

export function needsApproval(data: {
  tool_name?: string;
  permission_mode?: string;
  tool_input?: Record<string, unknown>;
}): boolean {
  const tool = data.tool_name ?? "";
  const mode = data.permission_mode ?? "";
  if (mode === "bypassPermissions") return false;
  if (mode === "acceptEdits" && EDIT_TOOLS.has(tool)) return false;
  if (tool === "Bash") {
    const cmd = String(data.tool_input?.command ?? "").trim();
    const isSafe = SAFE_COMMAND_PREFIXES.some(
      (p) => cmd === p.trim() || cmd.startsWith(p)
    );
    const hasChain = ["&&", "||", ";", "|", ">", "`", "$("].some((c) => cmd.includes(c));
    if (isSafe && !hasChain) return false;
  }
  return true;
}

// --------------------------------------------------------------------------- tool activity (agents/activity.py)
function shortStr(value: unknown, limit = 60): string {
  const s = String(value ?? "").split(/\s+/).filter(Boolean).join(" ");
  return s.length <= limit ? s : s.slice(0, limit - 1) + "…";
}

function baseName(value: unknown): string {
  const clean = String(value ?? "").replace(/[/\\]+$/, "");
  const parts = clean.split(/[/\\]/);
  return parts[parts.length - 1] || clean || "a file";
}

export function describeTool(name: string, inp?: Record<string, unknown> | null): string {
  const data = inp ?? {};
  const n = (name || "").toLowerCase();
  const path =
    data.file_path ?? data.path ?? data.filePath ?? data.absolute_path ?? data.file;
  const rawCmd = data.command ?? data.cmd;
  const cmd = Array.isArray(rawCmd) ? rawCmd.map(String).join(" ") : rawCmd;

  if (
    ["bash", "shell", "run_shell_command", "execute_command", "command_execution", "terminal"].includes(n) ||
    (cmd && !path)
  ) {
    return cmd ? `Running ${shortStr(cmd, 70)}` : "Running a command";
  }
  if (
    ["edit", "multiedit", "replace", "str_replace", "apply_patch", "patch", "file_change", "notebookedit"].includes(n)
  ) {
    return path ? `Editing ${baseName(path)}` : "Editing files";
  }
  if (["write", "write_file", "create", "write_to_file"].includes(n)) {
    return path ? `Writing ${baseName(path)}` : "Writing a file";
  }
  if (["read", "read_file", "view", "read_many_files"].includes(n)) {
    return path ? `Reading ${baseName(path)}` : "Reading files";
  }
  if (["grep", "search", "search_file_content", "search_files", "codebase_search"].includes(n)) {
    const q = data.pattern ?? data.query ?? data.regex;
    return q ? `Searching for ${shortStr(q, 40)}` : "Searching the code";
  }
  if (["glob", "ls", "list", "list_directory", "list_files", "find"].includes(n)) {
    return "Looking through files";
  }
  if (["webfetch", "web_fetch", "fetch", "browser_action"].includes(n)) {
    return data.url ? `Opening ${shortStr(data.url, 50)}` : "Browsing the web";
  }
  if (["websearch", "web_search", "google_web_search"].includes(n)) {
    return data.query ? `Searching the web for ${shortStr(data.query, 40)}` : "Searching the web";
  }
  if (["task", "agent"].includes(n)) {
    return data.description
      ? `Starting a helper: ${shortStr(data.description, 40)}`
      : "Starting a helper agent";
  }
  if (["todowrite", "todo", "update_plan"].includes(n)) {
    return "Updating the plan";
  }
  if (n.startsWith("mcp__")) {
    const parts = name.split("__");
    return parts.length >= 3 ? `Using ${parts[1]}: ${parts[parts.length - 1]}` : `Using ${name}`;
  }
  return name ? `Using ${name}` : "Working";
}

const INFINITIVE: Record<string, string> = {
  running: "run",
  editing: "edit",
  writing: "write",
  reading: "read",
  searching: "search",
  opening: "open",
  using: "use",
  looking: "look",
  starting: "start",
  updating: "update",
  browsing: "browse",
  working: "work",
};

export function asRequest(description: string): string {
  const idx = description.indexOf(" ");
  if (idx === -1) {
    return INFINITIVE[description.toLowerCase()] ?? description.toLowerCase();
  }
  const first = description.slice(0, idx);
  const rest = description.slice(idx + 1);
  const verb = INFINITIVE[first.toLowerCase()] ?? first.toLowerCase();
  return `${verb} ${rest}`.trim();
}

// --------------------------------------------------------------------------- speakable text (speech/audio.py)
export function speakable(text: string): string {
  let out = text.replace(/\[([^\]]+)\]\([^)]+\)/g, "$1");
  out = out.replace(/https?:\/\/\S+/g, "a link");
  out = out.replace(/```[\s\S]*?```/g, " I've put the code on screen. ");
  out = out.replace(/(\*\*|__|`{1,3}|^#+\s*|^\s*[-*+]\s+|^\s*\d+\.\s+)/gm, "");
  return out.split(/\s+/).filter(Boolean).join(" ");
}

export class SentenceBuffer {
  buf = "";
  private minChars: number;

  constructor(minChars = 12) {
    this.minChars = minChars;
  }

  push(text: string): string[] {
    if (this.buf && !/[ \n]$/.test(this.buf) && text && !/^\s/.test(text)) {
      const trimmed = this.buf.trimEnd();
      if (trimmed && ".!?".includes(trimmed[trimmed.length - 1])) {
        this.buf += " ";
      }
    }
    this.buf += text;
    const out: string[] = [];
    const parts = this.buf.split(/(?<=[.!?;:])\s+|\n+/);
    if (parts.length > 1) {
      const done = parts.slice(0, -1);
      this.buf = parts[parts.length - 1];
      let pending = "";
      for (const p of done) {
        const piece = p.trim();
        pending = pending ? `${pending} ${piece}`.trim() : piece;
        if (pending.length >= this.minChars) {
          out.push(pending);
          pending = "";
        }
      }
      if (pending) {
        this.buf = `${pending} ${this.buf}`;
      }
    }
    return out;
  }

  flush(): string[] {
    const rest = this.buf.trim();
    this.buf = "";
    return rest ? [rest] : [];
  }
}

// --------------------------------------------------------------------------- protocol types
export interface SessionInfo {
  session_id?: string;
  turns?: number;
  updated?: number;
}

export interface AgentInfo {
  name: string;
  label: string;
  type: string;
  wake_words: string[];
  voice: string;
  session: SessionInfo;
  available: boolean;
  detail: string;
  color?: string;
}

export interface ApprovalRequest {
  id: string;
  agent: string;
  label: string;
  tool: string;
  summary: string;
  detail: string;
}

export interface EngineSnapshot {
  state: EngineState;
  active: string | null;
  selected: string;
  muted: boolean;
  agents: AgentInfo[];
  voices: Record<string, string>;
  tts: string;
  settings: EngineSettings;
  pending_approval: ApprovalRequest | null;
  speech_gen: number;
  anthropic_live: boolean;
}

export interface EngineEvent {
  type: string;
  ts: number;
  replay?: boolean;
  [key: string]: unknown;
}

export interface DoctorCheck {
  label: string;
  ok: boolean;
  detail: string;
}

export interface DoctorReport {
  version: string;
  runtime: string;
  mode: string;
  checks: DoctorCheck[];
  agents: { name: string; type: string; ok: boolean; detail: string; voice: string }[];
}

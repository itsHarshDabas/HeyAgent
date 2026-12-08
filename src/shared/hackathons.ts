/**
 * Shared Hackathon Scraper domain types, built-in platform catalog,
 * normalization utilities, safe URL checks, and voice/text command parser.
 */

export type HackathonMode = "online" | "in-person" | "hybrid" | "unknown";
export type HackathonStatus = "open" | "upcoming" | "ongoing";
export type DeadlineWindow = "all" | "7d" | "30d" | "later" | "tba";
export type HackathonSort = "deadline" | "prize" | "platform" | "recent";
export type ScrapeState = "ok" | "spa_empty" | "blocked" | "error";

export interface PlatformSource {
  id: string;
  name: string;
  focus: string;
  listingUrl: string;
  color: string;
  builtIn: boolean;
  enabled: boolean;
  aliases?: string[];
}

export interface HackathonEvent {
  id: string;
  title: string;
  platformId: string;
  platformName: string;
  url: string;
  mode: HackathonMode;
  location: string;
  startDate: string | null;
  endDate: string | null;
  deadline: string | null;
  deadlineLabel: string;
  status: HackathonStatus;
  prizePool: string;
  prizeValue: number | null;
  themes: string[];
  organizer: string;
  participants: number | null;
  scrapedAt: number;
}

export interface SourceScrapeStatus {
  platformId: string;
  platformName: string;
  state: ScrapeState;
  count: number;
  strategyUsed: string;
  httpStatus: number | null;
  durationMs: number;
  message: string;
  scrapedAt: number;
}

export interface ScrapeResponse {
  events: HackathonEvent[];
  statuses: SourceScrapeStatus[];
  scrapedAt: number;
  summary: string;
}

export interface HackathonFilters {
  query: string;
  platforms: string[]; // empty array = all platforms
  mode: "all" | HackathonMode;
  deadlineWindow: DeadlineWindow;
  theme: string; // "all" or specific normalized theme
  sortBy: HackathonSort;
}

export const DEFAULT_HACKATHON_FILTERS: HackathonFilters = {
  query: "",
  platforms: [],
  mode: "all",
  deadlineWindow: "all",
  theme: "all",
  sortBy: "deadline",
};

/** The 8 built-in hackathon platforms with focus descriptions. Extensible with custom sources. */
export const BUILTIN_PLATFORMS: PlatformSource[] = [
  {
    id: "unstop",
    name: "Unstop",
    focus: "Broad recruiter engagement and mixed-format competitions",
    listingUrl: "https://unstop.com/hackathons",
    color: "#38bdf8",
    builtIn: true,
    enabled: true,
    aliases: ["unstop", "dare2compete", "d2c"],
  },
  {
    id: "hack2skill",
    name: "Hack2skill",
    focus: "National innovation challenges and campus/industry hackathons",
    listingUrl: "https://hack2skill.com/hackathons",
    color: "#fb923c",
    builtIn: true,
    enabled: true,
    aliases: ["hack2skill", "hackskill", "hack skill", "hack to skill", "h2s"],
  },
  {
    id: "commudle",
    name: "Commudle",
    focus: "Developer community events and local or online hackathons",
    listingUrl: "https://www.commudle.com/hackathons",
    color: "#e879f9",
    builtIn: true,
    enabled: true,
    aliases: ["commudle", "comudle"],
  },
  {
    id: "reskilll",
    name: "Reskilll",
    focus: "End-to-end enterprise and campus hackathons",
    listingUrl: "https://reskilll.com/allhacks",
    color: "#34d399",
    builtIn: true,
    enabled: true,
    aliases: ["reskilll", "reskill", "re-skill"],
  },
  {
    id: "devfolio",
    name: "Devfolio",
    focus: "Web3, Ethereum, and student-focused events",
    listingUrl: "https://devfolio.co/hackathons",
    color: "#60a5fa",
    builtIn: true,
    enabled: true,
    aliases: ["devfolio", "dev folio"],
  },
  {
    id: "hackerearth",
    name: "HackerEarth",
    focus: "Technical coding challenges and recruitment",
    listingUrl: "https://www.hackerearth.com/challenges/hackathon/",
    color: "#818cf8",
    builtIn: true,
    enabled: true,
    aliases: ["hackerearth", "hacker earth"],
  },
  {
    id: "devpost",
    name: "Devpost",
    focus: "International exposure and global developer communities",
    listingUrl: "https://devpost.com/hackathons",
    color: "#22d3ee",
    builtIn: true,
    enabled: true,
    aliases: ["devpost", "dev post"],
  },
  {
    id: "hackindia",
    name: "HackIndia",
    focus: "Community building and sponsor-driven tech challenges",
    listingUrl: "https://hackindia.org/hackathons",
    color: "#f59e0b",
    builtIn: true,
    enabled: true,
    aliases: ["hackindia", "hack india"],
  },
];

export const CUSTOM_SOURCE_COLORS = [
  "#f472b6",
  "#a3e635",
  "#2dd4bf",
  "#c084fc",
  "#fb7185",
  "#facc15",
];

// --------------------------------------------------------------------------- safety & text helpers
/** Allow only http: and https: URLs before assigning href attributes. */
export function safeHref(raw: string | null | undefined): string | null {
  if (!raw) return null;
  try {
    const parsed = new URL(raw.trim());
    if (parsed.protocol === "http:" || parsed.protocol === "https:") {
      return parsed.toString();
    }
    return null;
  } catch {
    return null;
  }
}

export function stripHtmlTags(raw: string | null | undefined): string {
  if (!raw) return "";
  return String(raw)
    .replace(/<[^>]*>/g, " ")
    .replace(/&amp;/g, "&")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#39;|&apos;/g, "'")
    .replace(/&nbsp;/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

export function slugifyPlatformId(name: string): string {
  const base = name
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 32);
  return base || `source-${Date.now().toString(36)}`;
}

export function stableEventId(platformId: string, url: string, title: string): string {
  const key = `${platformId}|${url.replace(/\/+$/, "").toLowerCase()}|${title
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, " ")
    .trim()}`;
  let h1 = 0x811c9dc5;
  let h2 = 0x9e3779b9;
  for (let i = 0; i < key.length; i++) {
    const c = key.charCodeAt(i);
    h1 ^= c;
    h1 = Math.imul(h1, 0x01000193);
    h2 ^= c + i;
    h2 = Math.imul(h2, 0x85ebca6b);
  }
  return `${platformId}-${(h1 >>> 0).toString(16).padStart(8, "0")}${(h2 >>> 0)
    .toString(16)
    .padStart(8, "0")}`;
}

export function parsePrizeValue(prizeText: string): number | null {
  const clean = stripHtmlTags(prizeText).replace(/,/g, "");
  const m = clean.match(/(\d+(?:\.\d+)?)\s*(k|m|l|lac|lakh|lakhs|cr|crore)?/i);
  if (!m) return null;
  let num = parseFloat(m[1]);
  if (!Number.isFinite(num) || num <= 0) return null;
  const unit = (m[2] ?? "").toLowerCase();
  if (unit === "k") num *= 1_000;
  else if (unit === "m") num *= 1_000_000;
  else if (unit === "l" || unit === "lac" || unit === "lakh" || unit === "lakhs") num *= 100_000;
  else if (unit === "cr" || unit === "crore") num *= 10_000_000;
  // Rough INR -> USD normalization for consistent sorting only (display keeps exact text)
  if (clean.includes("₹") || /\binr\b/i.test(clean) || /\brs\.?\b/i.test(clean)) {
    return Math.round(num / 84);
  }
  if (clean.includes("€") || /\beur\b/i.test(clean)) return Math.round(num * 1.08);
  if (clean.includes("£") || /\bgbp\b/i.test(clean)) return Math.round(num * 1.26);
  return Math.round(num);
}

const THEME_NORMALIZATION: [RegExp, string][] = [
  [/\b(ai|ml|machine learning|deep learning|llm|genai|gen ai|agentic|nlp|computer vision|artificial intelligence)\b/i, "AI / ML"],
  [/\b(web3|blockchain|ethereum|crypto|defi|nft|solidity|solana|polygon|onchain|zk)\b/i, "Web3"],
  [/\b(fintech|finance|payments|banking|defi)\b/i, "FinTech"],
  [/\b(cyber|security|infosec|ctf|privacy)\b/i, "Cybersecurity"],
  [/\b(health|medtech|biotech|healthcare|wellness)\b/i, "HealthTech"],
  [/\b(climate|sustainability|green|energy|agritech|social good|impact)\b/i, "Social & Climate"],
  [/\b(cloud|devops|kubernetes|docker|infra|aws|gcp|azure)\b/i, "Cloud & DevOps"],
  [/\b(mobile|android|ios|flutter|react native)\b/i, "Mobile"],
  [/\b(web|frontend|backend|fullstack|full-stack|saas|api|developer tools|devtools)\b/i, "Web & DevTools"],
  [/\b(iot|hardware|robotics|embedded|ar\/vr|xr|gaming|game)\b/i, "Hardware & XR"],
  [/\b(edtech|education|student|college|campus|university|beginner)\b/i, "Campus & EdTech"],
  [/\b(design|ui\/ux|ux|creative|low\/no code|no-code|vibe coding)\b/i, "Design & No-Code"],
  [/\b(data|analytics|big data|databases|sql)\b/i, "Data"],
  [/\b(open|open ended|open innovation|general)\b/i, "Open Innovation"],
  [/\b(enterprise|corporate|hiring|recruitment|career|fresher|experienced professionals)\b/i, "Hiring & Enterprise"],
];

export function normalizeThemes(rawTags: string[], titleHint = ""): string[] {
  const seen = new Set<string>();
  const combined = [...rawTags, titleHint];
  for (const item of combined) {
    const clean = stripHtmlTags(item);
    if (!clean) continue;
    let matched = false;
    for (const [re, label] of THEME_NORMALIZATION) {
      if (re.test(clean)) {
        seen.add(label);
        matched = true;
      }
    }
    if (!matched && item !== titleHint && clean.length >= 2 && clean.length <= 26) {
      // Keep clean short domain tag directly
      if (!/^(all|other|misc|free|paid|public|team|individual)$/i.test(clean)) {
        seen.add(clean);
      }
    }
  }
  return [...seen].slice(0, 5);
}

export function detectMode(text: string): HackathonMode {
  const low = text.toLowerCase();
  if (/\bhybrid\b/.test(low)) return "hybrid";
  if (/\b(online|virtual|remote|worldwide|global|anywhere)\b/.test(low)) return "online";
  if (/\b(in-person|in person|offline|on-site|onsite|campus|venue)\b/.test(low)) return "in-person";
  return "unknown";
}

export function safeIsoDate(raw: string | number | null | undefined): string | null {
  if (raw === null || raw === undefined || raw === "") return null;
  const d = new Date(raw);
  if (Number.isNaN(d.getTime())) return null;
  const year = d.getUTCFullYear();
  if (year < 2020 || year > 2035) return null;
  return d.toISOString();
}

// --------------------------------------------------------------------------- deadline filtering & display
export function daysUntilDeadline(ev: HackathonEvent, nowMs = Date.now()): number | null {
  const target = ev.deadline || ev.endDate || ev.startDate;
  if (!target) return null;
  const ms = Date.parse(target);
  if (Number.isNaN(ms)) return null;
  return Math.ceil((ms - nowMs) / 86_400_000);
}

export function matchesDeadlineWindow(
  ev: HackathonEvent,
  window: DeadlineWindow,
  nowMs = Date.now()
): boolean {
  if (window === "all") return true;
  const days = daysUntilDeadline(ev, nowMs);
  if (window === "tba") return days === null;
  if (days === null) return false;
  if (window === "7d") return days >= -1 && days <= 7;
  if (window === "30d") return days >= -1 && days <= 30;
  if (window === "later") return days > 30;
  return true;
}

export function formatShortDate(iso: string | null): string {
  if (!iso) return "TBA";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "TBA";
  return d.toLocaleDateString("en-US", {
    month: "short",
    day: "2-digit",
    year: d.getFullYear() !== new Date().getFullYear() ? "numeric" : undefined,
  });
}

export function formatCountdown(ev: HackathonEvent, nowMs = Date.now()): {
  text: string;
  urgent: boolean;
} {
  const days = daysUntilDeadline(ev, nowMs);
  if (days === null) {
    return { text: ev.deadlineLabel || "TBA", urgent: false };
  }
  if (days < 0) return { text: "Ended", urgent: false };
  if (days === 0) return { text: "Today", urgent: true };
  if (days === 1) return { text: "1d left", urgent: true };
  if (days <= 7) return { text: `${days}d left`, urgent: true };
  if (days <= 60) return { text: `${days}d left`, urgent: false };
  return { text: formatShortDate(ev.deadline || ev.endDate || ev.startDate), urgent: false };
}

// --------------------------------------------------------------------------- voice & text command parsing
export interface ParsedHackathonCommand {
  kind: "scrape" | "open";
  platformIds: string[]; // empty = all enabled
  modeFilter?: HackathonMode;
  themeFilter?: string;
  deadlineFilter?: DeadlineWindow;
  openBrowser: boolean;
}

/**
 * Detects slash commands (/hackathons, /scrape) and natural voice/text intents
 * such as "scrape upcoming hackathons from unstop and devfolio" or "find online AI hackathons".
 */
export function parseHackathonCommand(
  rawText: string,
  allSources: PlatformSource[] = BUILTIN_PLATFORMS
): ParsedHackathonCommand | null {
  const text = rawText.trim();
  if (!text) return null;
  const low = text.toLowerCase();

  const isSlashHackathons = /^\/(hackathons?|hacks?)\b/i.test(text);
  const isSlashScrape = /^\/scrape\b/i.test(text);

  const hasHackathonWord = /\bhackathons?\b|\bhack\s?events?\b|\bcoding challenges?\b/i.test(low);
  const hasActionWord =
    /\b(scrape|fetch|pull|crawl|scan|find|search|list|show|get|open|check|browse|refresh|update|upcoming)\b/i.test(
      low
    );

  // Also detect mentioning a specific platform alongside scrape/fetch/crawl
  const matchedPlatforms = new Set<string>();
  for (const src of allSources) {
    const names = [src.id, src.name.toLowerCase(), ...(src.aliases ?? [])];
    for (const alias of names) {
      const escaped = alias.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      if (new RegExp(`\\b${escaped}\\b`, "i").test(low)) {
        matchedPlatforms.add(src.id);
        break;
      }
    }
  }

  const isNaturalScrape =
    (hasHackathonWord && hasActionWord) ||
    (/\b(scrape|crawl|fetch)\b/i.test(low) && matchedPlatforms.size > 0);

  if (!isSlashHackathons && !isSlashScrape && !isNaturalScrape) {
    return null;
  }

  const openOnly =
    (isSlashHackathons && text.split(/\s+/).length === 1) ||
    /^(open|show|browse)\s+(the\s+)?hackathons?(\s+browser)?$/i.test(low);

  // Extract optional inline filters from natural phrase
  let modeFilter: HackathonMode | undefined;
  if (/\bhybrid\b/i.test(low)) modeFilter = "hybrid";
  else if (/\b(online|virtual|remote)\b/i.test(low)) modeFilter = "online";
  else if (/\b(in-person|in person|offline|onsite|campus)\b/i.test(low)) modeFilter = "in-person";

  let deadlineFilter: DeadlineWindow | undefined;
  if (/\b(this week|next 7 days|7 days|closing soon|urgent)\b/i.test(low)) {
    deadlineFilter = "7d";
  } else if (/\b(this month|next 30 days|30 days)\b/i.test(low)) {
    deadlineFilter = "30d";
  }

  let themeFilter: string | undefined;
  for (const [re, label] of THEME_NORMALIZATION) {
    // Skip overly generic "open" word matching "open hackathons"
    if (label === "Open Innovation" || label === "Campus & EdTech") continue;
    if (re.test(low)) {
      themeFilter = label;
      break;
    }
  }

  return {
    kind: openOnly ? "open" : "scrape",
    platformIds: [...matchedPlatforms],
    modeFilter,
    themeFilter,
    deadlineFilter,
    openBrowser: isSlashHackathons || isSlashScrape || openOnly || /\b(show|open|browse|list)\b/i.test(low),
  };
}

/** Deduplicate and merge newly scraped events with previously cached events. */
export function mergeHackathonEvents(
  existing: HackathonEvent[],
  incoming: HackathonEvent[],
  replacedPlatformIds: string[] = []
): HackathonEvent[] {
  const replaceSet = new Set(replacedPlatformIds);
  const byKey = new Map<string, HackathonEvent>();

  for (const ev of existing) {
    // Only drop prior cached rows for platforms that returned a fresh non-empty batch
    if (replaceSet.has(ev.platformId)) continue;
    const key = canonicalKey(ev);
    byKey.set(key, ev);
  }

  for (const ev of incoming) {
    const key = canonicalKey(ev);
    const prev = byKey.get(key);
    if (!prev || ev.scrapedAt >= prev.scrapedAt) {
      byKey.set(key, ev);
    }
  }

  return [...byKey.values()];
}

function canonicalKey(ev: HackathonEvent): string {
  if (ev.url) {
    try {
      const u = new URL(ev.url);
      return `${u.hostname.replace(/^www\./, "").toLowerCase()}${u.pathname
        .replace(/\/+$/, "")
        .toLowerCase()}`;
    } catch {
      // fall through
    }
  }
  return `${ev.platformId}::${ev.title.toLowerCase().replace(/[^a-z0-9]+/g, " ").trim()}`;
}

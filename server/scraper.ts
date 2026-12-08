/**
 * Multi-layer, zero-API-key hackathon scraper engine.
 *
 * Strategy order per platform:
 *  1. Unauthenticated public frontend page-loader payloads (when exposed)
 *  2. Embedded SSR hydration state (__NEXT_DATA__)
 *  3. Schema.org JSON-LD Event / ItemList blocks
 *  4. Semantic HTML card extraction via Cheerio
 *  5. Honest status reporting (spa_empty / blocked / error) — never fabricates events
 *
 * Security:
 *  - Validates all URLs (including every redirect hop) to http/https only
 *  - Resolves DNS and blocks loopback, private, link-local, metadata, and reserved IP ranges
 *  - Enforces per-request timeouts, bounded concurrency, and streaming response size caps
 */

import dns from "node:dns/promises";
import net from "node:net";
import { load as loadHtml } from "cheerio";
import {
  BUILTIN_PLATFORMS,
  daysUntilDeadline,
  detectMode,
  HackathonEvent,
  HackathonMode,
  HackathonStatus,
  mergeHackathonEvents,
  normalizeThemes,
  parsePrizeValue,
  PlatformSource,
  safeHref,
  safeIsoDate,
  ScrapeResponse,
  SourceScrapeStatus,
  stableEventId,
  stripHtmlTags,
} from "../src/shared/hackathons.ts";

const USER_AGENT =
  "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36";
const DEFAULT_TIMEOUT_MS = 10_000;
const MAX_RESPONSE_BYTES = 2 * 1024 * 1024; // 2 MB cap per page
const MAX_REDIRECTS = 4;
const CONCURRENCY = 4;
const DEFAULT_MAX_PER_SOURCE = 30;

export interface CustomSourceInput {
  id: string;
  name: string;
  listingUrl: string;
  focus?: string;
  color?: string;
}

export interface ScrapeProgressEvent {
  platformId: string;
  platformName: string;
  phase: "start" | "done";
  status?: SourceScrapeStatus;
}

export interface ScrapeOptions {
  platformIds?: string[];
  customSources?: CustomSourceInput[];
  maxPerSource?: number;
  onProgress?: (ev: ScrapeProgressEvent) => void;
}

// --------------------------------------------------------------------------- URL & network guards
function isBlockedIpv4(ip: string): boolean {
  const parts = ip.split(".").map((p) => Number(p));
  if (parts.length !== 4 || parts.some((n) => !Number.isInteger(n) || n < 0 || n > 255)) {
    return true;
  }
  const [a, b] = parts;
  if (a === 0) return true;
  if (a === 10) return true;
  if (a === 100 && b >= 64 && b <= 127) return true;
  if (a === 127) return true;
  if (a === 169 && b === 254) return true;
  if (a === 172 && b >= 16 && b <= 31) return true;
  if (a === 192 && b === 0 && parts[2] === 0) return true;
  if (a === 192 && b === 168) return true;
  if (a === 198 && (b === 18 || b === 19)) return true;
  if (a >= 224) return true;
  return false;
}

function isBlockedIpv6(rawIp: string): boolean {
  const ip = rawIp.toLowerCase().split("%")[0];
  if (ip === "::" || ip === "::1") return true;
  if (ip.startsWith("::ffff:")) {
    const v4 = ip.slice(7);
    if (net.isIPv4(v4)) return isBlockedIpv4(v4);
    return true;
  }
  if (ip.startsWith("fc") || ip.startsWith("fd")) return true;
  if (/^fe[89ab]/.test(ip)) return true;
  if (ip.startsWith("ff")) return true;
  return false;
}

function isBlockedIp(ip: string): boolean {
  const ver = net.isIP(ip);
  if (ver === 4) return isBlockedIpv4(ip);
  if (ver === 6) return isBlockedIpv6(ip);
  return true;
}

export async function assertSafePublicUrl(rawUrl: string): Promise<URL> {
  let parsed: URL;
  try {
    parsed = new URL(rawUrl.trim());
  } catch {
    throw new Error("Invalid URL format");
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new Error("Only http and https URLs are permitted");
  }
  if (parsed.username || parsed.password) {
    throw new Error("URLs with embedded credentials are not permitted");
  }
  const host = parsed.hostname.toLowerCase().replace(/\.$/, "");
  if (
    !host ||
    host === "localhost" ||
    host.endsWith(".localhost") ||
    host.endsWith(".local") ||
    host.endsWith(".internal") ||
    host === "metadata.google.internal"
  ) {
    throw new Error("Local or internal hostnames are not permitted");
  }
  if (net.isIP(host)) {
    if (isBlockedIp(host)) {
      throw new Error("Private or loopback IP addresses are not permitted");
    }
    return parsed;
  }

  let records: { address: string }[];
  try {
    records = await dns.lookup(host, { all: true, verbatim: true });
  } catch {
    throw new Error(`Could not resolve hostname ${host}`);
  }
  if (!records.length || records.some((r) => isBlockedIp(r.address))) {
    throw new Error("Destination resolves to a restricted network address");
  }
  return parsed;
}

interface FetchResult {
  status: number;
  contentType: string;
  finalUrl: string;
  text: string;
}

async function readBoundedText(res: Response, maxBytes = MAX_RESPONSE_BYTES): Promise<string> {
  if (!res.body) return "";
  const reader = res.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      if (!value) continue;
      total += value.byteLength;
      if (total > maxBytes) {
        const keep = value.byteLength - (total - maxBytes);
        if (keep > 0) chunks.push(value.subarray(0, keep));
        await reader.cancel().catch(() => {});
        break;
      }
      chunks.push(value);
    }
  } finally {
    reader.releaseLock();
  }
  const merged = new Uint8Array(chunks.reduce((s, c) => s + c.byteLength, 0));
  let offset = 0;
  for (const c of chunks) {
    merged.set(c, offset);
    offset += c.byteLength;
  }
  return new TextDecoder("utf-8", { fatal: false }).decode(merged);
}

async function safeFetchText(
  rawUrl: string,
  init: {
    method?: "GET" | "POST";
    headers?: Record<string, string>;
    body?: string;
    timeoutMs?: number;
  } = {}
): Promise<FetchResult> {
  const timeoutMs = init.timeoutMs ?? DEFAULT_TIMEOUT_MS;
  let currentUrl = (await assertSafePublicUrl(rawUrl)).toString();
  const method = init.method ?? "GET";

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);

  try {
    for (let hop = 0; hop <= MAX_REDIRECTS; hop++) {
      const res = await fetch(currentUrl, {
        method: hop === 0 ? method : "GET",
        headers: {
          "user-agent": USER_AGENT,
          accept: "application/json, text/html, application/xhtml+xml;q=0.9, */*;q=0.8",
          "accept-language": "en-US,en;q=0.9",
          ...(init.headers ?? {}),
        },
        body: hop === 0 ? init.body : undefined,
        redirect: "manual",
        signal: controller.signal,
      });

      if (res.status >= 300 && res.status < 400) {
        const loc = res.headers.get("location");
        if (!loc) {
          return {
            status: res.status,
            contentType: res.headers.get("content-type") ?? "",
            finalUrl: currentUrl,
            text: "",
          };
        }
        const resolved = new URL(loc, currentUrl).toString();
        currentUrl = (await assertSafePublicUrl(resolved)).toString();
        continue;
      }

      const text = await readBoundedText(res, MAX_RESPONSE_BYTES);
      return {
        status: res.status,
        contentType: (res.headers.get("content-type") ?? "").split(";")[0].trim(),
        finalUrl: currentUrl,
        text,
      };
    }
    throw new Error("Too many redirects");
  } finally {
    clearTimeout(timer);
  }
}

function resolveLink(href: string | null | undefined, baseUrl: string): string {
  if (!href) return "";
  try {
    const abs = new URL(href.trim(), baseUrl).toString();
    return safeHref(abs) ?? "";
  } catch {
    return "";
  }
}

function makeEvent(
  partial: Partial<HackathonEvent> & {
    title: string;
    platformId: string;
    platformName: string;
    url: string;
  },
  scrapedAt: number
): HackathonEvent | null {
  const title = stripHtmlTags(partial.title).slice(0, 180);
  const url = safeHref(partial.url);
  if (!title || title.length < 3 || !url) return null;

  const prizePool = stripHtmlTags(partial.prizePool ?? "").slice(0, 60);
  const location = stripHtmlTags(partial.location ?? "").slice(0, 100);
  const mode: HackathonMode =
    partial.mode && partial.mode !== "unknown"
      ? partial.mode
      : detectMode(`${location} ${title}`);
  const displayLoc = location || (mode === "online" ? "Online" : "TBA");

  return {
    id: stableEventId(partial.platformId, url, title),
    title,
    platformId: partial.platformId,
    platformName: partial.platformName,
    url,
    mode,
    location: displayLoc,
    startDate: partial.startDate ?? null,
    endDate: partial.endDate ?? null,
    deadline: partial.deadline ?? partial.endDate ?? null,
    deadlineLabel: stripHtmlTags(partial.deadlineLabel ?? "").slice(0, 60),
    status: partial.status ?? "upcoming",
    prizePool,
    prizeValue: partial.prizeValue ?? (prizePool ? parsePrizeValue(prizePool) : null),
    themes: normalizeThemes(partial.themes ?? [], title),
    organizer: stripHtmlTags(partial.organizer ?? "").slice(0, 100),
    participants:
      typeof partial.participants === "number" && Number.isFinite(partial.participants)
        ? Math.max(0, Math.round(partial.participants))
        : null,
    scrapedAt,
  };
}

function isNotExpired(ev: HackathonEvent, nowMs: number, graceDays = 2): boolean {
  const days = daysUntilDeadline(ev, nowMs);
  if (days === null) return true;
  return days >= -graceDays;
}

interface AdapterOutput {
  events: HackathonEvent[];
  strategyUsed: string;
  httpStatus: number | null;
  spaShell?: boolean;
  message?: string;
}

// --------------------------------------------------------------------------- 1. Devpost
async function scrapeDevpost(max: number, now: number): Promise<AdapterOutput> {
  const url = `https://devpost.com/api/hackathons?status[]=open&status[]=upcoming&order_by=deadline&per_page=${Math.min(
    40,
    max
  )}`;
  const res = await safeFetchText(url);
  if (res.status === 200 && res.contentType.includes("json")) {
    const data = JSON.parse(res.text) as {
      hackathons?: {
        title?: string;
        url?: string;
        displayed_location?: { location?: string };
        open_state?: string;
        time_left_to_submission?: string;
        submission_period_dates?: string;
        themes?: { name?: string }[];
        prize_amount?: string;
        registrations_count?: number;
        organization_name?: string;
      }[];
    };
    const rows: HackathonEvent[] = [];
    for (const h of data.hackathons ?? []) {
      const loc = h.displayed_location?.location ?? "";
      const period = h.submission_period_dates ?? "";
      const parsedEnd = parseDateRangeEnd(period);
      const parsedStart = parseDateRangeStart(period);
      const prizeText = stripHtmlTags(h.prize_amount ?? "");
      const status: HackathonStatus = h.open_state === "open" ? "open" : "upcoming";
      const ev = makeEvent(
        {
          title: h.title ?? "",
          platformId: "devpost",
          platformName: "Devpost",
          url: h.url ?? "",
          location: loc,
          mode: loc.toLowerCase() === "online" ? "online" : loc ? "in-person" : "unknown",
          startDate: parsedStart,
          endDate: parsedEnd,
          deadline: parsedEnd,
          deadlineLabel: h.time_left_to_submission || period,
          status,
          prizePool: prizeText && !/^\$?0$/.test(prizeText) ? prizeText : "",
          themes: (h.themes ?? []).map((t) => t.name ?? "").filter(Boolean),
          organizer: h.organization_name ?? "",
          participants: typeof h.registrations_count === "number" ? h.registrations_count : null,
        },
        now
      );
      if (ev) rows.push(ev);
    }
    return {
      events: rows.slice(0, max),
      strategyUsed: "public-listing-json",
      httpStatus: res.status,
    };
  }
  const htmlRes = await safeFetchText("https://devpost.com/hackathons");
  const parsed = parseHtmlEvents(htmlRes.text, htmlRes.finalUrl, { id: "devpost", name: "Devpost" }, now);
  return {
    events: parsed.events.slice(0, max),
    strategyUsed: parsed.strategyUsed,
    httpStatus: htmlRes.status,
    spaShell: parsed.events.length === 0 && htmlRes.status === 200,
  };
}

// --------------------------------------------------------------------------- 2. Unstop
async function scrapeUnstop(max: number, now: number): Promise<AdapterOutput> {
  const url = `https://unstop.com/api/public/opportunity/search-result?opportunity=hackathons&per_page=${Math.min(
    30,
    max
  )}&oppstatus=open`;
  const res = await safeFetchText(url, {
    headers: { referer: "https://unstop.com/hackathons" },
  });
  if (res.status === 200 && res.contentType.includes("json")) {
    const data = JSON.parse(res.text) as {
      data?: {
        data?: {
          title?: string;
          public_url?: string;
          seo_url?: string;
          region?: string;
          start_date?: string;
          end_date?: string;
          regnRequirements?: { end_regn_dt?: string; start_regn_dt?: string };
          prizes?: { cash?: number | string; currency?: string; others?: string }[];
          organisation?: { name?: string };
          filters?: { name?: string; type?: string }[];
          registerCount?: number;
          jobDetail?: { locations?: string[] };
          city?: string;
        }[];
      };
    };
    const rows: HackathonEvent[] = [];
    for (const item of data.data?.data ?? []) {
      const slug = item.public_url || item.seo_url || "";
      const eventUrl = resolveLink(
        slug.startsWith("http") ? slug : `/${slug.replace(/^\/+/, "")}`,
        "https://unstop.com"
      );
      const region = (item.region ?? "").toLowerCase();
      const mode: HackathonMode =
        region === "online"
          ? "online"
          : region === "offline"
            ? "in-person"
            : region === "hybrid"
              ? "hybrid"
              : "unknown";

      let prizePool = "";
      let totalCash = 0;
      let currency = "₹";
      for (const p of item.prizes ?? []) {
        const cashNum = Number(p.cash ?? 0);
        if (Number.isFinite(cashNum) && cashNum > 0) {
          totalCash += cashNum;
          if (p.currency && /usd|\$/i.test(p.currency)) currency = "$";
        }
      }
      if (totalCash > 0) {
        prizePool = `${currency}${totalCash.toLocaleString("en-US")}`;
      } else if (item.prizes?.[0]?.others) {
        prizePool = stripHtmlTags(item.prizes[0].others).slice(0, 40);
      }

      const city = item.city || item.jobDetail?.locations?.[0] || "";
      const startDate = safeIsoDate(item.start_date || item.regnRequirements?.start_regn_dt);
      const deadline = safeIsoDate(item.regnRequirements?.end_regn_dt || item.end_date);
      const endDate = safeIsoDate(item.end_date || item.regnRequirements?.end_regn_dt);

      const ev = makeEvent(
        {
          title: item.title ?? "",
          platformId: "unstop",
          platformName: "Unstop",
          url: eventUrl,
          mode,
          location: mode === "online" ? "Online" : city || "India",
          startDate,
          endDate,
          deadline,
          status: "open",
          prizePool,
          themes: (item.filters ?? []).map((f) => f.name ?? "").filter(Boolean),
          organizer: item.organisation?.name ?? "",
          participants: typeof item.registerCount === "number" ? item.registerCount : null,
        },
        now
      );
      if (ev && isNotExpired(ev, now)) rows.push(ev);
    }
    return {
      events: rows.slice(0, max),
      strategyUsed: "public-listing-json",
      httpStatus: res.status,
    };
  }
  return {
    events: [],
    strategyUsed: "public-listing-json",
    httpStatus: res.status,
    message: `HTTP ${res.status}`,
  };
}

// --------------------------------------------------------------------------- 3. Devfolio
async function scrapeDevfolio(max: number, now: number): Promise<AdapterOutput> {
  try {
    const res = await safeFetchText("https://api.devfolio.co/api/search/hackathons", {
      method: "POST",
      headers: {
        "content-type": "application/json",
        origin: "https://devfolio.co",
        referer: "https://devfolio.co/hackathons",
      },
      body: JSON.stringify({
        type: "application_open",
        from: 0,
        size: Math.min(30, max),
      }),
    });
    if (res.status === 200 && res.contentType.includes("json")) {
      const data = JSON.parse(res.text) as {
        hits?: {
          hits?: {
            _source?: {
              name?: string;
              slug?: string;
              starts_at?: string;
              ends_at?: string;
              is_online?: boolean;
              city?: string | null;
              country?: string | null;
              participants_count?: number;
              themes?: { name?: string }[];
              hackathon_setting?: { reg_ends_at?: string };
            };
          }[];
        };
      };
      const rows: HackathonEvent[] = [];
      for (const hit of data.hits?.hits ?? []) {
        const s = hit._source;
        if (!s?.name || !s?.slug) continue;
        const url = `https://${s.slug}.devfolio.co/`;
        const locParts = [s.city, s.country].filter(Boolean).join(", ");
        const mode: HackathonMode = s.is_online ? "online" : locParts ? "in-person" : "unknown";
        const ev = makeEvent(
          {
            title: s.name,
            platformId: "devfolio",
            platformName: "Devfolio",
            url,
            mode,
            location: s.is_online ? "Online" : locParts || "In-Person",
            startDate: safeIsoDate(s.starts_at),
            endDate: safeIsoDate(s.ends_at),
            deadline: safeIsoDate(s.hackathon_setting?.reg_ends_at || s.starts_at || s.ends_at),
            status: "open",
            themes: (s.themes ?? []).map((t) => t.name ?? "").filter(Boolean),
            participants: typeof s.participants_count === "number" ? s.participants_count : null,
          },
          now
        );
        if (ev) rows.push(ev);
      }
      if (rows.length > 0) {
        return {
          events: rows.slice(0, max),
          strategyUsed: "public-search-json",
          httpStatus: res.status,
        };
      }
    }
  } catch {
    // Fall through to __NEXT_DATA__ SSR scrape
  }

  const htmlRes = await safeFetchText("https://devfolio.co/hackathons");
  if (htmlRes.status === 200) {
    const rows = parseDevfolioHtml(htmlRes.text, now);
    return {
      events: rows.slice(0, max),
      strategyUsed: "next-data-ssr",
      httpStatus: htmlRes.status,
      spaShell: rows.length === 0,
    };
  }
  return {
    events: [],
    strategyUsed: "next-data-ssr",
    httpStatus: htmlRes.status,
    message: `HTTP ${htmlRes.status}`,
  };
}

function parseDevfolioHtml(html: string, now: number): HackathonEvent[] {
  const m = html.match(/<script id="__NEXT_DATA__"[^>]*>([\s\S]*?)<\/script>/);
  if (!m) return [];
  try {
    const json = JSON.parse(m[1]) as {
      props?: {
        pageProps?: {
          dehydratedState?: {
            queries?: {
              state?: {
                data?: {
                  open_hackathons?: Record<string, unknown>[];
                  upcoming_hackathons?: Record<string, unknown>[];
                };
              };
            }[];
          };
        };
      };
    };
    const queries = json.props?.pageProps?.dehydratedState?.queries ?? [];
    const rows: HackathonEvent[] = [];
    for (const q of queries) {
      const d = q.state?.data;
      if (!d) continue;
      const groups: [Record<string, unknown>[], HackathonStatus][] = [
        [d.open_hackathons ?? [], "open"],
        [d.upcoming_hackathons ?? [], "upcoming"],
      ];
      for (const [list, status] of groups) {
        for (const h of list) {
          const name = String(h.name ?? "");
          const slug = String(h.slug ?? "");
          if (!name || !slug) continue;
          const isOnline = Boolean(h.is_online);
          const loc = [h.city, h.country].filter(Boolean).join(", ");
          const rawThemes = Array.isArray(h.themes)
            ? h.themes
                .map((t: unknown) => {
                  const obj = t as { name?: string; theme?: { name?: string } };
                  return obj?.theme?.name || obj?.name || "";
                })
                .filter(Boolean)
            : [];
          const ev = makeEvent(
            {
              title: name,
              platformId: "devfolio",
              platformName: "Devfolio",
              url: `https://${slug}.devfolio.co/`,
              mode: isOnline ? "online" : loc ? "in-person" : "unknown",
              location: isOnline ? "Online" : loc || "In-Person",
              startDate: safeIsoDate(h.starts_at as string | undefined),
              endDate: safeIsoDate(h.ends_at as string | undefined),
              deadline: safeIsoDate((h.starts_at || h.ends_at) as string | undefined),
              status,
              themes: rawThemes,
              participants:
                typeof h.participants_count === "number" ? h.participants_count : null,
            },
            now
          );
          if (ev) rows.push(ev);
        }
      }
    }
    return rows;
  } catch {
    return [];
  }
}

// --------------------------------------------------------------------------- 4. Hack2skill (Hackskill)
async function scrapeHack2skill(max: number, now: number): Promise<AdapterOutput> {
  const apiUrl = `https://vision.hack2skill.com/api/v1/innovator/public/event/public-list?page=1&limit=${Math.min(
    30,
    max
  )}`;
  const res = await safeFetchText(apiUrl, {
    headers: { origin: "https://vision.hack2skill.com", referer: "https://hack2skill.com/" },
  });
  if (res.status === 200 && res.contentType.includes("json")) {
    const json = JSON.parse(res.text) as {
      data?: {
        title?: string;
        eventUrl?: string;
        registrationStart?: string | null;
        registrationEnd?: string | null;
        submissionStart?: string | null;
        submissionEnd?: string | null;
        mode?: string;
        location?: string;
        flag?: string;
        participation?: string;
        prize?: string;
        organizer?: string;
      }[];
    };
    const rows: HackathonEvent[] = [];
    for (const item of json.data ?? []) {
      if (!item.title || !item.eventUrl) continue;
      const slug = item.eventUrl.replace(/^\/+/, "");
      const url = slug.startsWith("http") ? slug : `https://vision.hack2skill.com/event/${slug}`;
      const rawMode = (item.mode ?? "").toLowerCase();
      const mode: HackathonMode =
        rawMode.includes("hybrid")
          ? "hybrid"
          : rawMode.includes("virtual") || rawMode.includes("online")
            ? "online"
            : rawMode.includes("offline") || rawMode.includes("person")
              ? "in-person"
              : "unknown";

      const regEnd = safeIsoDate(item.registrationEnd || item.submissionEnd);
      const regStart = safeIsoDate(item.registrationStart || item.submissionStart);
      const themes = [item.flag, item.participation].filter(
        (v): v is string => Boolean(v && v.length <= 24)
      );

      const ev = makeEvent(
        {
          title: item.title,
          platformId: "hack2skill",
          platformName: "Hack2skill",
          url,
          mode,
          location: item.location || (mode === "online" ? "Online" : "India"),
          startDate: regStart,
          endDate: safeIsoDate(item.submissionEnd || item.registrationEnd),
          deadline: regEnd,
          status: regStart && Date.parse(regStart) > now ? "upcoming" : "open",
          prizePool: item.prize ?? "",
          themes,
          organizer: item.organizer ?? "Hack2skill",
        },
        now
      );
      if (ev && isNotExpired(ev, now, 7)) rows.push(ev);
    }
    return {
      events: rows.slice(0, max),
      strategyUsed: "public-listing-json",
      httpStatus: res.status,
    };
  }

  const htmlRes = await safeFetchText("https://hack2skill.com/");
  const parsed = parseHtmlEvents(htmlRes.text, htmlRes.finalUrl, { id: "hack2skill", name: "Hack2skill" }, now);
  return {
    events: parsed.events.slice(0, max),
    strategyUsed: parsed.strategyUsed,
    httpStatus: htmlRes.status,
    spaShell: parsed.events.length === 0 && htmlRes.status === 200,
  };
}

// --------------------------------------------------------------------------- 5. Reskilll
function parseReskilllHtml(html: string, baseUrl: string, now: number): HackathonEvent[] {
  const $ = loadHtml(html);
  const rows: HackathonEvent[] = [];
  $(".hackathonCard").each((_, el) => {
    const card = $(el);
    const linkEl = card.find("a[href*='/hack/']").first();
    const href = linkEl.attr("href") || card.find("a[href]").first().attr("href");
    const url = resolveLink(href, baseUrl);
    const rawText = card.text().replace(/\s+/g, " ").trim();
    const titleEl = card.find("h2, h3, h4, h5, .hackTitle, .card-title").first();
    let title = titleEl.text().replace(/\s+/g, " ").trim();
    if (!title) {
      title = rawText.split(/Registration Start:/i)[0].trim();
    }
    if (!title || !url) return;

    const startMatch = rawText.match(/Registration Start:\s*(\d{4}-\d{2}-\d{2})/i);
    const endMatch = rawText.match(/Registration End:\s*(\d{4}-\d{2}-\d{2})/i);
    const startDate = safeIsoDate(startMatch?.[1] ? `${startMatch[1]}T00:00:00Z` : null);
    const endDate = safeIsoDate(endMatch?.[1] ? `${endMatch[1]}T23:59:59Z` : null);

    const prizeMatch = rawText.match(/(?:₹|Rs\.?|INR|\$)\s?[\d,]+(?:\s*(?:k|lakh|lakhs|cr|m))?/i);
    const isOnline = /\bonline|virtual|remote\b/i.test(rawText);
    const roundCity = title.match(/·\s*([A-Za-z\s]+?)\s*Round/i)?.[1]?.trim();

    const ev = makeEvent(
      {
        title,
        platformId: "reskilll",
        platformName: "Reskilll",
        url,
        mode: isOnline ? "online" : roundCity ? "in-person" : "unknown",
        location: isOnline ? "Online" : roundCity || "India",
        startDate,
        endDate,
        deadline: endDate || startDate,
        deadlineLabel: endMatch?.[1] ? `Ends ${endMatch[1]}` : "",
        status: startDate && Date.parse(startDate) > now ? "upcoming" : "open",
        prizePool: prizeMatch?.[0] ?? "",
        organizer: "Reskilll",
      },
      now
    );
    if (ev && isNotExpired(ev, now, 3)) {
      rows.push(ev);
    }
  });
  return rows;
}

async function scrapeReskilll(max: number, now: number): Promise<AdapterOutput> {
  const res = await safeFetchText("https://reskilll.com/allhacks");
  if (res.status !== 200) {
    return { events: [], strategyUsed: "html-card-dom", httpStatus: res.status, message: `HTTP ${res.status}` };
  }
  const rows = parseReskilllHtml(res.text, res.finalUrl, now);
  return {
    events: rows.slice(0, max),
    strategyUsed: "html-card-dom",
    httpStatus: res.status,
    spaShell: rows.length === 0,
    message: rows.length === 0 ? "No active upcoming cards matched today's date" : undefined,
  };
}

// --------------------------------------------------------------------------- 6. HackerEarth
async function scrapeHackerEarth(max: number, now: number): Promise<AdapterOutput> {
  const res = await safeFetchText("https://www.hackerearth.com/chrome-extension/events/");
  const rows: HackathonEvent[] = [];
  if (res.status === 200 && res.contentType.includes("json")) {
    const json = JSON.parse(res.text) as {
      response?: {
        title?: string;
        url?: string;
        status?: string;
        challenge_type?: string;
        start_timestamp?: string;
        end_timestamp?: string;
        date?: string;
        end_date?: string;
        college?: boolean;
      }[];
    };
    for (const item of json.response ?? []) {
      const st = (item.status ?? "").toUpperCase();
      if (st && st !== "UPCOMING" && st !== "ONGOING") continue;
      const startDate = safeIsoDate(item.start_timestamp || item.date);
      const endDate = safeIsoDate(item.end_timestamp || item.end_date);
      const ctype = (item.challenge_type ?? "").trim();
      const themes = [ctype, item.college ? "Campus" : ""].filter(Boolean);
      const ev = makeEvent(
        {
          title: item.title ?? "",
          platformId: "hackerearth",
          platformName: "HackerEarth",
          url: item.url ?? "",
          mode: "online",
          location: "Online",
          startDate,
          endDate,
          deadline: endDate || startDate,
          deadlineLabel: item.end_date ? `Ends ${item.end_date}` : "",
          status: st === "ONGOING" ? "ongoing" : "upcoming",
          themes,
          organizer: "HackerEarth",
        },
        now
      );
      if (ev && isNotExpired(ev, now)) rows.push(ev);
    }
  }

  if (rows.length === 0) {
    const htmlRes = await safeFetchText("https://www.hackerearth.com/challenges/hackathon/");
    const parsed = parseHtmlEvents(htmlRes.text, htmlRes.finalUrl, { id: "hackerearth", name: "HackerEarth" }, now);
    return {
      events: parsed.events.slice(0, max),
      strategyUsed: parsed.events.length ? parsed.strategyUsed : "public-events-feed",
      httpStatus: htmlRes.status,
      spaShell: parsed.events.length === 0 && htmlRes.status === 200,
    };
  }

  return {
    events: rows.slice(0, max),
    strategyUsed: "public-events-feed",
    httpStatus: res.status,
  };
}

// --------------------------------------------------------------------------- 7. HackIndia
function parseHackIndiaHtml(html: string, baseUrl: string, now: number): HackathonEvent[] {
  const $ = loadHtml(html);
  const rows: HackathonEvent[] = [];
  const seen = new Set<string>();

  $("a[href]").each((_, el) => {
    const a = $(el);
    const href = a.attr("href") || "";
    if (!/^\/202\d\/[a-z0-9-]+/i.test(href) && !/hackindia\.(org|xyz)\/202\d\/[a-z0-9-]+/i.test(href)) {
      return;
    }
    const url = resolveLink(href, baseUrl);
    if (!url || seen.has(url)) return;

    const card = a.closest("article, section, li, div").parent();
    const heading =
      card.find("h2, h3").first().text().replace(/\s+/g, " ").trim() ||
      a.text().replace(/\s+/g, " ").trim();
    if (!heading || /^view hackathon$/i.test(heading) || heading.length < 4) return;
    seen.add(url);

    const cardText = card.text().replace(/\s+/g, " ").trim();
    const dateMatch = cardText.match(
      /((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2}(?:\s*[-–]\s*(?:(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+)?\d{1,2})?,?\s*202\d)/i
    );
    const startDate = dateMatch ? parseDateRangeStart(dateMatch[1]) : null;
    const endDate = dateMatch ? parseDateRangeEnd(dateMatch[1]) : null;
    const prizeMatch = cardText.match(/(?:₹|Rs\.?|INR|\$)\s?[\d,.]+(?:\s*(?:k|lakh|lakhs|cr|m))?/i);
    const mode = detectMode(cardText);

    const ev = makeEvent(
      {
        title: heading,
        platformId: "hackindia",
        platformName: "HackIndia",
        url,
        mode: mode === "unknown" ? "in-person" : mode,
        location: mode === "online" ? "Online" : "India",
        startDate,
        endDate,
        deadline: endDate || startDate,
        deadlineLabel: dateMatch?.[1] ?? "Upcoming",
        status: "upcoming",
        prizePool: prizeMatch?.[0] ?? "",
        themes: ["Web3", "Community"],
        organizer: "HackIndia",
      },
      now
    );
    if (ev && isNotExpired(ev, now, 7)) rows.push(ev);
  });

  return rows;
}

async function scrapeHackIndia(max: number, now: number): Promise<AdapterOutput> {
  const res = await safeFetchText("https://hackindia.org/hackathons");
  if (res.status !== 200) {
    return { events: [], strategyUsed: "html-card-dom", httpStatus: res.status, message: `HTTP ${res.status}` };
  }
  const specific = parseHackIndiaHtml(res.text, res.finalUrl, now);
  if (specific.length > 0) {
    return {
      events: specific.slice(0, max),
      strategyUsed: "html-card-dom",
      httpStatus: res.status,
    };
  }
  const generic = parseHtmlEvents(res.text, res.finalUrl, { id: "hackindia", name: "HackIndia" }, now);
  return {
    events: generic.events.slice(0, max),
    strategyUsed: generic.strategyUsed,
    httpStatus: res.status,
    spaShell: generic.events.length === 0,
  };
}

// --------------------------------------------------------------------------- 8. Commudle
async function scrapeCommudle(max: number, now: number): Promise<AdapterOutput> {
  const res = await safeFetchText("https://www.commudle.com/hackathons");
  if (res.status !== 200) {
    return { events: [], strategyUsed: "html-card-dom", httpStatus: res.status, message: `HTTP ${res.status}` };
  }
  const parsed = parseHtmlEvents(res.text, res.finalUrl, { id: "commudle", name: "Commudle" }, now);
  return {
    events: parsed.events.slice(0, max),
    strategyUsed: parsed.strategyUsed,
    httpStatus: res.status,
    spaShell: parsed.events.length === 0,
    message:
      parsed.events.length === 0
        ? "Client-rendered SPA (no public unauthenticated feed) — use Paste HTML from your browser"
        : undefined,
  };
}

// --------------------------------------------------------------------------- Date range parsers
function parseDateRangeStart(text: string): string | null {
  const year = text.match(/202\d/)?.[0] ?? String(new Date().getUTCFullYear());
  const m = text.match(
    /(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2}(?:,?\s*202\d)?/i
  );
  if (!m) return safeIsoDate(text);
  const raw = /202\d/.test(m[0]) ? m[0] : `${m[0]}, ${year}`;
  return safeIsoDate(raw);
}

function parseDateRangeEnd(text: string): string | null {
  const year = text.match(/202\d/g)?.pop() ?? String(new Date().getUTCFullYear());
  const rangeParts = text.split(/\s*[-–—to]+\s*/i);
  const tail = rangeParts[rangeParts.length - 1]?.trim() ?? text;
  const dayOnly = tail.match(/^(\d{1,2})(?:,?\s*(202\d))?$/);
  if (dayOnly) {
    const startMonth = text.match(/(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*/i)?.[0];
    if (startMonth) {
      return safeIsoDate(`${startMonth} ${dayOnly[1]}, ${dayOnly[2] || year}`);
    }
  }
  const withMonth = tail.match(
    /(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2}(?:,?\s*202\d)?/i
  );
  if (withMonth) {
    const raw = /202\d/.test(withMonth[0]) ? withMonth[0] : `${withMonth[0]}, ${year}`;
    return safeIsoDate(raw);
  }
  return parseDateRangeStart(text);
}

// --------------------------------------------------------------------------- Generic multi-layer HTML parser
export function parseHtmlEvents(
  html: string,
  baseUrl: string,
  source: { id: string; name: string },
  now = Date.now()
): { events: HackathonEvent[]; strategyUsed: string } {
  const safeBase = safeHref(baseUrl) ?? "https://example.com";

  if (source.id === "reskilll" || html.includes("hackathonCard")) {
    const resk = parseReskilllHtml(html, safeBase, now);
    if (resk.length > 0) return { events: resk, strategyUsed: "html-card-dom" };
  }
  if (source.id === "devfolio" && html.includes("__NEXT_DATA__")) {
    const devf = parseDevfolioHtml(html, now);
    if (devf.length > 0) return { events: devf, strategyUsed: "next-data-ssr" };
  }
  if (source.id === "hackindia") {
    const hi = parseHackIndiaHtml(html, safeBase, now);
    if (hi.length > 0) return { events: hi, strategyUsed: "html-card-dom" };
  }

  const $ = loadHtml(html);

  // Layer 2: Schema.org JSON-LD Event / ItemList extraction
  const ldEvents: HackathonEvent[] = [];
  $("script[type='application/ld+json']").each((_, el) => {
    const raw = $(el).text().trim();
    if (!raw) return;
    try {
      const parsed = JSON.parse(raw) as unknown;
      const nodes = flattenJsonLd(parsed);
      for (const n of nodes) {
        const typ = String(n["@type"] ?? "").toLowerCase();
        if (!typ.includes("event") && !typ.includes("hackathon")) continue;
        const name = String(n.name ?? "");
        const url = resolveLink(String(n.url ?? safeBase), safeBase);
        const locObj = n.location as
          | { name?: string; address?: { addressLocality?: string; addressCountry?: string } }
          | string
          | undefined;
        const locStr =
          typeof locObj === "string"
            ? locObj
            : [locObj?.name, locObj?.address?.addressLocality, locObj?.address?.addressCountry]
                .filter(Boolean)
                .join(", ");
        const attendance = String(n.eventAttendanceMode ?? "").toLowerCase();
        const mode: HackathonMode = attendance.includes("mixed")
          ? "hybrid"
          : attendance.includes("online")
            ? "online"
            : attendance.includes("offline")
              ? "in-person"
              : detectMode(locStr);
        const orgObj = n.organizer as { name?: string } | string | undefined;
        const organizer = typeof orgObj === "string" ? orgObj : orgObj?.name ?? "";

        const ev = makeEvent(
          {
            title: name,
            platformId: source.id,
            platformName: source.name,
            url,
            mode,
            location: locStr || (mode === "online" ? "Online" : "TBA"),
            startDate: safeIsoDate(n.startDate as string | undefined),
            endDate: safeIsoDate(n.endDate as string | undefined),
            deadline: safeIsoDate((n.endDate || n.startDate) as string | undefined),
            status: "upcoming",
            organizer,
          },
          now
        );
        if (ev) ldEvents.push(ev);
      }
    } catch {
      // skip malformed JSON-LD block
    }
  });
  if (ldEvents.length > 0) {
    return { events: ldEvents, strategyUsed: "json-ld-event" };
  }

  // Layer 3: Semantic HTML event cards
  const cardEvents: HackathonEvent[] = [];
  const seenUrls = new Set<string>();
  const cardSelectors = [
    "article",
    "[class*='hackathon-card' i]",
    "[class*='hackathonCard' i]",
    "[class*='event-card' i]",
    "[class*='eventCard' i]",
    "[class*='challenge-card' i]",
    "[class*='opportunity' i]",
    ".card",
  ].join(", ");

  $(cardSelectors).each((_, el) => {
    const node = $(el);
    const text = node.text().replace(/\s+/g, " ").trim();
    if (text.length < 18 || text.length > 900) return;

    const heading = node.find("h1, h2, h3, h4, h5").first().text().replace(/\s+/g, " ").trim();
    const anchor = node
      .find("a[href*='hack' i], a[href*='event' i], a[href*='challenge' i], a[href*='fill-the-form' i]")
      .first();
    const fallbackAnchor = node.find("a[href]").first();
    const chosenA = anchor.length ? anchor : fallbackAnchor;
    const href = chosenA.attr("href");
    const title = heading || chosenA.text().replace(/\s+/g, " ").trim();
    if (!title || title.length < 4 || title.length > 140) return;
    if (
      /^(home|about|login|sign in|register|privacy|terms|contact|faq|view all|see more|hackathons|upcoming hackathons|past hackathons)$/i.test(
        title
      )
    ) {
      return;
    }

    const url = resolveLink(href, safeBase);
    if (!url || url === safeBase || seenUrls.has(url)) return;

    const dateMatch = text.match(
      /(\d{4}-\d{2}-\d{2}|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2}(?:,?\s*202\d)?)/i
    );
    const prizeMatch = text.match(/(?:₹|Rs\.?|INR|\$|€)\s?[\d,.]+(?:\s*(?:k|lakh|lakhs|cr|m))?/i);
    const hasEventSignal =
      Boolean(dateMatch) ||
      Boolean(prizeMatch) ||
      /\b(hackathon|buildathon|ideathon|datathon|register|apply now|submission|days? left|hours? left)\b/i.test(
        text
      );
    if (!hasEventSignal) return;

    seenUrls.add(url);
    const startDate = dateMatch ? parseDateRangeStart(dateMatch[1]) : null;
    const endDate = dateMatch ? parseDateRangeEnd(dateMatch[1]) : null;
    const ev = makeEvent(
      {
        title,
        platformId: source.id,
        platformName: source.name,
        url,
        mode: detectMode(text),
        startDate,
        endDate,
        deadline: endDate || startDate,
        deadlineLabel: dateMatch?.[1] ?? "",
        prizePool: prizeMatch?.[0] ?? "",
        status: "upcoming",
      },
      now
    );
    if (ev) cardEvents.push(ev);
  });

  if (cardEvents.length > 0) {
    return { events: cardEvents.slice(0, 60), strategyUsed: "html-card-dom" };
  }

  return { events: [], strategyUsed: "html-scan-empty" };
}

function flattenJsonLd(input: unknown): Record<string, unknown>[] {
  const out: Record<string, unknown>[] = [];
  const visit = (node: unknown) => {
    if (!node || typeof node !== "object") return;
    if (Array.isArray(node)) {
      for (const item of node) visit(item);
      return;
    }
    const obj = node as Record<string, unknown>;
    out.push(obj);
    if (Array.isArray(obj["@graph"])) visit(obj["@graph"]);
    if (Array.isArray(obj.itemListElement)) {
      for (const el of obj.itemListElement) {
        if (el && typeof el === "object" && "item" in (el as Record<string, unknown>)) {
          visit((el as Record<string, unknown>).item);
        } else {
          visit(el);
        }
      }
    }
  };
  visit(input);
  return out;
}

// --------------------------------------------------------------------------- Adapter registry
type BuiltinScraperFn = (max: number, now: number) => Promise<AdapterOutput>;

const BUILTIN_ADAPTERS: Record<string, BuiltinScraperFn> = {
  unstop: scrapeUnstop,
  hack2skill: scrapeHack2skill,
  commudle: scrapeCommudle,
  reskilll: scrapeReskilll,
  devfolio: scrapeDevfolio,
  hackerearth: scrapeHackerEarth,
  devpost: scrapeDevpost,
  hackindia: scrapeHackIndia,
};

async function scrapeCustomSource(
  src: CustomSourceInput,
  max: number,
  now: number
): Promise<AdapterOutput> {
  const res = await safeFetchText(src.listingUrl);
  if (res.status !== 200) {
    return {
      events: [],
      strategyUsed: "generic-html",
      httpStatus: res.status,
      message: `HTTP ${res.status}`,
    };
  }
  const parsed = parseHtmlEvents(res.text, res.finalUrl, { id: src.id, name: src.name }, now);
  return {
    events: parsed.events.slice(0, max),
    strategyUsed: parsed.strategyUsed,
    httpStatus: res.status,
    spaShell: parsed.events.length === 0,
    message:
      parsed.events.length === 0
        ? "No structured events found in initial HTML (likely JS-rendered SPA) — try Paste HTML"
        : undefined,
  };
}

// --------------------------------------------------------------------------- Parallel orchestrator
export async function runHackathonScrape(options: ScrapeOptions = {}): Promise<ScrapeResponse> {
  const now = Date.now();
  const maxPerSource = Math.max(
    1,
    Math.min(60, Number(options.maxPerSource) || DEFAULT_MAX_PER_SOURCE)
  );

  const customList: PlatformSource[] = (options.customSources ?? [])
    .filter(
      (c) =>
        c &&
        typeof c.id === "string" &&
        typeof c.name === "string" &&
        typeof c.listingUrl === "string"
    )
    .map((c) => ({
      id: c.id.slice(0, 40),
      name: stripHtmlTags(c.name).slice(0, 60) || c.id,
      focus: stripHtmlTags(c.focus ?? "Custom hackathon platform").slice(0, 140),
      listingUrl: c.listingUrl.trim(),
      color: c.color || "#2dd4bf",
      builtIn: false,
      enabled: true,
    }));

  const allAvailable: PlatformSource[] = [...BUILTIN_PLATFORMS, ...customList];
  const requested = (options.platformIds ?? []).map((id) => id.toLowerCase());
  const targets =
    requested.length > 0
      ? allAvailable.filter((p) => requested.includes(p.id.toLowerCase()))
      : allAvailable;

  const statuses: SourceScrapeStatus[] = [];
  let collected: HackathonEvent[] = [];

  let cursor = 0;
  const worker = async () => {
    while (cursor < targets.length) {
      const target = targets[cursor++];
      const started = Date.now();
      options.onProgress?.({
        platformId: target.id,
        platformName: target.name,
        phase: "start",
      });

      let status: SourceScrapeStatus;
      try {
        const builtinFn = BUILTIN_ADAPTERS[target.id];
        const out = builtinFn
          ? await builtinFn(maxPerSource, now)
          : await scrapeCustomSource(target, maxPerSource, now);

        const durationMs = Date.now() - started;
        if (out.events.length > 0) {
          collected = mergeHackathonEvents(collected, out.events);
          status = {
            platformId: target.id,
            platformName: target.name,
            state: "ok",
            count: out.events.length,
            strategyUsed: out.strategyUsed,
            httpStatus: out.httpStatus,
            durationMs,
            message: `Scraped ${out.events.length} upcoming hackathon${out.events.length === 1 ? "" : "s"}`,
            scrapedAt: now,
          };
        } else if (out.httpStatus === 403 || out.httpStatus === 429 || out.httpStatus === 401) {
          status = {
            platformId: target.id,
            platformName: target.name,
            state: "blocked",
            count: 0,
            strategyUsed: out.strategyUsed,
            httpStatus: out.httpStatus,
            durationMs,
            message: `Blocked (HTTP ${out.httpStatus}) — use Paste HTML from your browser`,
            scrapedAt: now,
          };
        } else if (out.spaShell) {
          status = {
            platformId: target.id,
            platformName: target.name,
            state: "spa_empty",
            count: 0,
            strategyUsed: out.strategyUsed,
            httpStatus: out.httpStatus,
            durationMs,
            message: out.message || "JS-rendered page — use Paste HTML to import listings",
            scrapedAt: now,
          };
        } else {
          status = {
            platformId: target.id,
            platformName: target.name,
            state: "error",
            count: 0,
            strategyUsed: out.strategyUsed,
            httpStatus: out.httpStatus,
            durationMs,
            message: out.message || "No events returned",
            scrapedAt: now,
          };
        }
      } catch (err) {
        const msg =
          err instanceof Error
            ? err.name === "AbortError"
              ? "Timed out after 10s"
              : err.message
            : "Fetch failed";
        status = {
          platformId: target.id,
          platformName: target.name,
          state: "error",
          count: 0,
          strategyUsed: "failed",
          httpStatus: null,
          durationMs: Date.now() - started,
          message: msg,
          scrapedAt: now,
        };
      }

      statuses.push(status);
      options.onProgress?.({
        platformId: target.id,
        platformName: target.name,
        phase: "done",
        status,
      });
    }
  };

  await Promise.all(
    Array.from({ length: Math.min(CONCURRENCY, Math.max(1, targets.length)) }, () => worker())
  );

  const order = new Map(targets.map((t, i) => [t.id, i]));
  statuses.sort((a, b) => (order.get(a.platformId) ?? 999) - (order.get(b.platformId) ?? 999));

  collected.sort((a, b) => {
    const da = daysUntilDeadline(a, now);
    const db = daysUntilDeadline(b, now);
    if (da === null && db === null) return a.title.localeCompare(b.title);
    if (da === null) return 1;
    if (db === null) return -1;
    return da - db;
  });

  const summary = buildSpokenSummary(collected, statuses, now);
  return { events: collected, statuses, scrapedAt: now, summary };
}

export function buildSpokenSummary(
  events: HackathonEvent[],
  statuses: SourceScrapeStatus[],
  now = Date.now()
): string {
  const total = events.length;
  const okCount = statuses.filter((s) => s.state === "ok").length;
  const spaOrBlocked = statuses.filter((s) => s.state === "spa_empty" || s.state === "blocked");
  const closingSoon = events.filter((ev) => {
    const d = daysUntilDeadline(ev, now);
    return d !== null && d >= 0 && d <= 7;
  }).length;

  if (total === 0) {
    return `I checked ${statuses.length} platform${statuses.length === 1 ? "" : "s"} and didn't pull any open listings right now. Open the hackathon browser to check status or paste page HTML directly.`;
  }

  const parts: string[] = [
    `Finished scanning ${statuses.length} platform${statuses.length === 1 ? "" : "s"} and found ${total} upcoming hackathon${total === 1 ? "" : "s"} across ${okCount} active source${okCount === 1 ? "" : "s"}.`,
  ];
  if (closingSoon > 0) {
    parts.push(`${closingSoon} of them close within the next seven days.`);
  }
  if (spaOrBlocked.length === 1) {
    parts.push(
      `${spaOrBlocked[0].platformName} needs a quick HTML paste since it renders in the browser.`
    );
  } else if (spaOrBlocked.length > 1) {
    parts.push(
      `${spaOrBlocked.map((s) => s.platformName).join(" and ")} need an HTML paste from your browser.`
    );
  }
  return parts.join(" ");
}

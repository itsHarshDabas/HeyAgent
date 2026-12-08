/**
 * Browser localStorage persistence for scraped hackathons, per-platform scrape
 * statuses, enabled toggles, custom platform sources, and filter preferences.
 */

import {
  BUILTIN_PLATFORMS,
  DEFAULT_HACKATHON_FILTERS,
  HackathonEvent,
  HackathonFilters,
  mergeHackathonEvents,
  PlatformSource,
  SourceScrapeStatus,
} from "../shared/hackathons.ts";

const KEYS = {
  events: "heyagent.hackathons.events.v1",
  statuses: "heyagent.hackathons.statuses.v1",
  customSources: "heyagent.hackathons.customSources.v1",
  disabledIds: "heyagent.hackathons.disabledIds.v1",
  filters: "heyagent.hackathons.filters.v1",
  lastScrapedAt: "heyagent.hackathons.lastScrapedAt.v1",
} as const;

function readJson<T>(key: string, fallback: T): T {
  if (typeof window === "undefined") return fallback;
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return fallback;
    return JSON.parse(raw) as T;
  } catch {
    return fallback;
  }
}

function writeJson(key: string, value: unknown): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(key, JSON.stringify(value));
  } catch {
    // Ignore quota errors cleanly
  }
}

export interface HackathonCacheState {
  events: HackathonEvent[];
  statuses: Record<string, SourceScrapeStatus>;
  customSources: PlatformSource[];
  disabledIds: string[];
  filters: HackathonFilters;
  lastScrapedAt: number | null;
}

export function loadHackathonCache(): HackathonCacheState {
  const events = readJson<HackathonEvent[]>(KEYS.events, []);
  const statuses = readJson<Record<string, SourceScrapeStatus>>(KEYS.statuses, {});
  const customSources = readJson<PlatformSource[]>(KEYS.customSources, []);
  const disabledIds = readJson<string[]>(KEYS.disabledIds, []);
  const savedFilters = readJson<Partial<HackathonFilters>>(KEYS.filters, {});
  const lastScrapedAt = readJson<number | null>(KEYS.lastScrapedAt, null);

  return {
    events: Array.isArray(events) ? events : [],
    statuses: statuses && typeof statuses === "object" ? statuses : {},
    customSources: Array.isArray(customSources) ? customSources : [],
    disabledIds: Array.isArray(disabledIds) ? disabledIds : [],
    filters: {
      ...DEFAULT_HACKATHON_FILTERS,
      ...savedFilters,
      platforms: Array.isArray(savedFilters.platforms) ? savedFilters.platforms : [],
    },
    lastScrapedAt: typeof lastScrapedAt === "number" ? lastScrapedAt : null,
  };
}

export function combinePlatformSources(
  customSources: PlatformSource[],
  disabledIds: string[]
): PlatformSource[] {
  const disabled = new Set(disabledIds);
  const builtins = BUILTIN_PLATFORMS.map((p) => ({
    ...p,
    enabled: !disabled.has(p.id),
  }));
  const customs = customSources.map((c) => ({
    ...c,
    builtIn: false,
    enabled: !disabled.has(c.id),
  }));
  return [...builtins, ...customs];
}

export function saveEvents(events: HackathonEvent[]): void {
  writeJson(KEYS.events, events);
}

export function saveStatuses(statuses: Record<string, SourceScrapeStatus>): void {
  writeJson(KEYS.statuses, statuses);
}

export function saveCustomSources(sources: PlatformSource[]): void {
  writeJson(KEYS.customSources, sources);
}

export function saveDisabledIds(ids: string[]): void {
  writeJson(KEYS.disabledIds, ids);
}

export function saveFilters(filters: HackathonFilters): void {
  writeJson(KEYS.filters, filters);
}

export function saveLastScrapedAt(ts: number | null): void {
  writeJson(KEYS.lastScrapedAt, ts);
}

export function applyScrapeToCache(
  current: HackathonCacheState,
  incomingEvents: HackathonEvent[],
  incomingStatuses: SourceScrapeStatus[],
  scrapedAt: number
): HackathonCacheState {
  // Replace cached entries only for sources that succeeded with live items
  const okIds = incomingStatuses
    .filter((s) => s.state === "ok" && s.count > 0)
    .map((s) => s.platformId);

  const mergedEvents = mergeHackathonEvents(current.events, incomingEvents, okIds);
  const nextStatuses = { ...current.statuses };
  for (const st of incomingStatuses) {
    nextStatuses[st.platformId] = st;
  }

  saveEvents(mergedEvents);
  saveStatuses(nextStatuses);
  saveLastScrapedAt(scrapedAt);

  return {
    ...current,
    events: mergedEvents,
    statuses: nextStatuses,
    lastScrapedAt: scrapedAt,
  };
}

export function clearCachedEvents(current: HackathonCacheState): HackathonCacheState {
  saveEvents([]);
  saveStatuses({});
  saveLastScrapedAt(null);
  return {
    ...current,
    events: [],
    statuses: {},
    lastScrapedAt: null,
  };
}

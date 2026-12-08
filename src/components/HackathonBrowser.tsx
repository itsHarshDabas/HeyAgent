import { FormEvent, useEffect, useMemo, useRef, useState } from "react";
import {
  CUSTOM_SOURCE_COLORS,
  daysUntilDeadline,
  DeadlineWindow,
  DEFAULT_HACKATHON_FILTERS,
  formatCountdown,
  formatShortDate,
  HackathonEvent,
  HackathonFilters,
  HackathonMode,
  HackathonSort,
  matchesDeadlineWindow,
  PlatformSource,
  safeHref,
  slugifyPlatformId,
  SourceScrapeStatus,
} from "../shared/hackathons.ts";
import { mix, PANEL, PANEL_2 } from "../shared/heyagent.ts";

export interface LiveProgressState {
  activePlatform: string | null;
  completedCount: number;
  totalCount: number;
}

interface HackathonBrowserProps {
  accentColor: string;
  sources: PlatformSource[];
  events: HackathonEvent[];
  statuses: Record<string, SourceScrapeStatus>;
  filters: HackathonFilters;
  lastScrapedAt: number | null;
  scraping: boolean;
  scrapingIds: string[];
  progress: LiveProgressState;
  errorBanner: string | null;
  onClose: () => void;
  onScrape: (platformIds?: string[]) => Promise<void>;
  onParseHtml: (payload: {
    platformId: string;
    platformName: string;
    baseUrl: string;
    html: string;
  }) => Promise<{ count: number; message: string; ok: boolean }>;
  onToggleSource: (platformId: string) => void;
  onAddCustomSource: (source: PlatformSource) => void;
  onRemoveCustomSource: (platformId: string) => void;
  onFiltersChange: (next: HackathonFilters) => void;
  onClearCache: () => void;
}

const MODE_OPTIONS: { value: "all" | HackathonMode; label: string }[] = [
  { value: "all", label: "All" },
  { value: "online", label: "Online" },
  { value: "in-person", label: "In-Person" },
  { value: "hybrid", label: "Hybrid" },
];

const DEADLINE_OPTIONS: { value: DeadlineWindow; label: string }[] = [
  { value: "all", label: "All" },
  { value: "7d", label: "7 days" },
  { value: "30d", label: "30 days" },
  { value: "later", label: "30+ days" },
  { value: "tba", label: "TBA" },
];

function formatRelativeTime(ts: number | null): string {
  if (!ts) return "never scraped";
  const diffSec = Math.max(0, Math.floor((Date.now() - ts) / 1000));
  if (diffSec < 60) return "updated just now";
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `updated ${diffMin}m ago`;
  const diffHr = Math.floor(diffMin / 60);
  if (diffHr < 24) return `updated ${diffHr}h ago`;
  const d = new Date(ts);
  return `updated ${d.toLocaleDateString("en-US", { month: "short", day: "numeric" })}`;
}

function formatModeLabel(mode: HackathonMode): string {
  if (mode === "in-person") return "In-Person";
  if (mode === "online") return "Online";
  if (mode === "hybrid") return "Hybrid";
  return "—";
}

function isEditableTarget(el: EventTarget | null): boolean {
  if (!(el instanceof HTMLElement)) return false;
  const tag = el.tagName;
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || el.isContentEditable;
}

export function HackathonBrowser({
  accentColor,
  sources,
  events,
  statuses,
  filters,
  lastScrapedAt,
  scraping,
  scrapingIds,
  progress,
  errorBanner,
  onClose,
  onScrape,
  onParseHtml,
  onToggleSource,
  onAddCustomSource,
  onRemoveCustomSource,
  onFiltersChange,
  onClearCache,
}: HackathonBrowserProps) {
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [addFormOpen, setAddFormOpen] = useState(false);
  const [pasteTargetId, setPasteTargetId] = useState<string | null>(null);
  const [pasteBaseUrl, setPasteBaseUrl] = useState("");
  const [pasteHtml, setPasteHtml] = useState("");
  const [pasteBusy, setPasteBusy] = useState(false);
  const [pasteFeedback, setPasteFeedback] = useState<{ ok: boolean; text: string } | null>(null);

  const [newName, setNewName] = useState("");
  const [newUrl, setNewUrl] = useState("");
  const [newFocus, setNewFocus] = useState("");
  const [addError, setAddError] = useState<string | null>(null);
  const [confirmClear, setConfirmClear] = useState(false);

  const [selectedIndex, setSelectedIndex] = useState(0);
  const [expandedId, setExpandedId] = useState<string | null>(null);

  const searchRef = useRef<HTMLInputElement | null>(null);
  const rowRefs = useRef<Map<string, HTMLDivElement>>(new Map());

  const sourceMap = useMemo(() => {
    const map = new Map<string, PlatformSource>();
    for (const s of sources) map.set(s.id, s);
    return map;
  }, [sources]);

  const enabledSources = useMemo(() => sources.filter((s) => s.enabled), [sources]);

  const countsByPlatform = useMemo(() => {
    const counts = new Map<string, number>();
    for (const ev of events) {
      counts.set(ev.platformId, (counts.get(ev.platformId) ?? 0) + 1);
    }
    return counts;
  }, [events]);

  const availableThemes = useMemo(() => {
    const counts = new Map<string, number>();
    for (const ev of events) {
      for (const t of ev.themes) {
        counts.set(t, (counts.get(t) ?? 0) + 1);
      }
    }
    return [...counts.entries()]
      .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
      .map(([theme, count]) => ({ theme, count }));
  }, [events]);

  const issueStatuses = useMemo(() => {
    return sources
      .map((s) => statuses[s.id])
      .filter((st): st is SourceScrapeStatus => Boolean(st && st.state !== "ok"));
  }, [sources, statuses]);

  const hasActiveFilters =
    filters.query.trim().length > 0 ||
    filters.platforms.length > 0 ||
    filters.mode !== "all" ||
    filters.deadlineWindow !== "all" ||
    filters.theme !== "all";

  const filteredEvents = useMemo(() => {
    const q = filters.query.trim().toLowerCase();
    const now = Date.now();
    const platformSet = new Set(filters.platforms);

    const list = events.filter((ev) => {
      if (platformSet.size > 0 && !platformSet.has(ev.platformId)) return false;
      if (filters.mode !== "all" && ev.mode !== filters.mode) return false;
      if (!matchesDeadlineWindow(ev, filters.deadlineWindow, now)) return false;
      if (filters.theme !== "all" && !ev.themes.includes(filters.theme)) return false;
      if (q) {
        const haystack = [
          ev.title,
          ev.platformName,
          ev.organizer,
          ev.location,
          ev.prizePool,
          ...ev.themes,
        ]
          .join(" ")
          .toLowerCase();
        if (!haystack.includes(q)) return false;
      }
      return true;
    });

    list.sort((a, b) => {
      if (filters.sortBy === "prize") {
        const pa = a.prizeValue ?? -1;
        const pb = b.prizeValue ?? -1;
        if (pb !== pa) return pb - pa;
      } else if (filters.sortBy === "platform") {
        const cmp = a.platformName.localeCompare(b.platformName);
        if (cmp !== 0) return cmp;
      } else if (filters.sortBy === "recent") {
        if (b.scrapedAt !== a.scrapedAt) return b.scrapedAt - a.scrapedAt;
      }
      const da = daysUntilDeadline(a, now);
      const db = daysUntilDeadline(b, now);
      if (da === null && db === null) return a.title.localeCompare(b.title);
      if (da === null) return 1;
      if (db === null) return -1;
      return da - db;
    });

    return list;
  }, [events, filters]);

  // Keep selected index bounded
  useEffect(() => {
    if (selectedIndex >= filteredEvents.length) {
      setSelectedIndex(Math.max(0, filteredEvents.length - 1));
    }
  }, [filteredEvents.length, selectedIndex]);

  // Keyboard navigation
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        if (pasteTargetId) {
          setPasteTargetId(null);
          setPasteFeedback(null);
        } else if (drawerOpen) {
          setDrawerOpen(false);
          setConfirmClear(false);
        } else {
          onClose();
        }
        return;
      }

      if (isEditableTarget(e.target)) return;

      if (e.key === "/") {
        e.preventDefault();
        searchRef.current?.focus();
      } else if (e.key === "r" || e.key === "R") {
        if (!scraping && enabledSources.length > 0) {
          e.preventDefault();
          void onScrape(enabledSources.map((s) => s.id));
        }
      } else if (e.key === "s" || e.key === "S") {
        e.preventDefault();
        setDrawerOpen((v) => !v);
      } else if (e.key === "ArrowDown" || e.key === "j") {
        if (filteredEvents.length > 0 && !drawerOpen) {
          e.preventDefault();
          setSelectedIndex((prev) => {
            const next = Math.min(filteredEvents.length - 1, prev + 1);
            const ev = filteredEvents[next];
            if (ev) rowRefs.current.get(ev.id)?.scrollIntoView({ block: "nearest" });
            return next;
          });
        }
      } else if (e.key === "ArrowUp" || e.key === "k") {
        if (filteredEvents.length > 0 && !drawerOpen) {
          e.preventDefault();
          setSelectedIndex((prev) => {
            const next = Math.max(0, prev - 1);
            const ev = filteredEvents[next];
            if (ev) rowRefs.current.get(ev.id)?.scrollIntoView({ block: "nearest" });
            return next;
          });
        }
      } else if (e.key === "Enter") {
        if (filteredEvents.length > 0 && !drawerOpen) {
          const ev = filteredEvents[selectedIndex];
          if (ev) {
            e.preventDefault();
            setExpandedId((cur) => (cur === ev.id ? null : ev.id));
          }
        }
      }
    };

    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [
    drawerOpen,
    enabledSources,
    filteredEvents,
    onClose,
    onScrape,
    pasteTargetId,
    scraping,
    selectedIndex,
  ]);

  const togglePlatformFilter = (id: string) => {
    const exists = filters.platforms.includes(id);
    const next = exists
      ? filters.platforms.filter((p) => p !== id)
      : [...filters.platforms, id];
    onFiltersChange({ ...filters, platforms: next });
  };

  const resetFilters = () => {
    onFiltersChange({ ...DEFAULT_HACKATHON_FILTERS, sortBy: filters.sortBy });
  };

  const openPasteFor = (platformId: string) => {
    const src = sourceMap.get(platformId);
    setDrawerOpen(true);
    setPasteTargetId(platformId);
    setPasteBaseUrl(src?.listingUrl || "");
    setPasteHtml("");
    setPasteFeedback(null);
  };

  const handleAddPlatformSubmit = (e: FormEvent) => {
    e.preventDefault();
    const cleanName = newName.trim();
    const validUrl = safeHref(newUrl.trim());
    if (!cleanName) {
      setAddError("Enter a platform name.");
      return;
    }
    if (!validUrl) {
      setAddError("Enter a valid https:// or http:// listing URL.");
      return;
    }
    const id = slugifyPlatformId(cleanName);
    if (!id) {
      setAddError("Platform name must include letters or numbers.");
      return;
    }
    if (sources.some((s) => s.id === id)) {
      setAddError(`A platform with id '${id}' already exists.`);
      return;
    }
    if (sources.filter((s) => !s.builtIn).length >= 12) {
      setAddError("Maximum of 12 custom platforms reached.");
      return;
    }

    const customIdx = sources.filter((s) => !s.builtIn).length;
    onAddCustomSource({
      id,
      name: cleanName.slice(0, 60),
      listingUrl: validUrl,
      focus: newFocus.trim().slice(0, 140) || "Custom hackathon platform",
      color: CUSTOM_SOURCE_COLORS[customIdx % CUSTOM_SOURCE_COLORS.length],
      builtIn: false,
      enabled: true,
    });
    setNewName("");
    setNewUrl("");
    setNewFocus("");
    setAddError(null);
    setAddFormOpen(false);
  };

  const handlePasteSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!pasteTargetId) return;
    if (!pasteHtml.trim()) {
      setPasteFeedback({ ok: false, text: "Paste rendered HTML from the platform page first." });
      return;
    }
    const src = sourceMap.get(pasteTargetId);
    const resolvedBase = pasteBaseUrl.trim() || src?.listingUrl || "https://example.com/";
    if (!safeHref(resolvedBase)) {
      setPasteFeedback({ ok: false, text: "Base URL must start with https:// or http://." });
      return;
    }
    setPasteBusy(true);
    setPasteFeedback(null);
    try {
      const res = await onParseHtml({
        platformId: pasteTargetId,
        platformName: src?.name || pasteTargetId,
        baseUrl: resolvedBase,
        html: pasteHtml,
      });
      setPasteFeedback({ ok: res.ok, text: res.message });
      if (res.count > 0) {
        setPasteHtml("");
      }
    } finally {
      setPasteBusy(false);
    }
  };

  const modalBorder = mix(PANEL, accentColor, 0.72);
  const progressText =
    scraping && progress.totalCount > 0
      ? progress.activePlatform
        ? `Scraping ${progress.activePlatform}… · ${progress.completedCount}/${progress.totalCount} done`
        : `Scraping ${progress.totalCount} platform${progress.totalCount === 1 ? "" : "s"}…`
      : scraping
        ? progress.activePlatform
          ? `Scraping ${progress.activePlatform}…`
          : "Scraping live hackathon listings…"
        : null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-3 sm:p-4"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
      role="dialog"
      aria-modal="true"
      aria-label="Hackathons browser"
    >
      <div
        className="relative w-full max-w-[1200px] h-[88vh] min-h-[520px] flex flex-col border rounded-[4px] bg-[#11151f] text-[#e5e7eb]"
        style={{ borderColor: modalBorder }}
      >
        {/* Embedded border title */}
        <span
          className="absolute -top-[10px] left-3 px-2 text-[12px] font-bold tracking-wide bg-[#11151f] select-none"
          style={{ color: accentColor }}
        >
          Hackathons
        </span>
        <span className="absolute -top-[10px] right-3 px-2 text-[11px] bg-[#11151f] text-[#6b7280] select-none tabular-nums">
          {filteredEvents.length} of {events.length} cached · {formatRelativeTime(lastScrapedAt)}
        </span>

        {/* ── Toolbar ── */}
        <div className="shrink-0 flex flex-wrap items-center gap-2 px-4 pt-4 pb-2.5 border-b border-[#1f2533]">
          <div className="relative flex-1 min-w-[200px]">
            <input
              ref={searchRef}
              type="text"
              value={filters.query}
              onChange={(e) => onFiltersChange({ ...filters, query: e.target.value })}
              placeholder="Search title, theme, city, organizer… (/)"
              className="w-full h-8 rounded-[3px] border border-[#252b3a] bg-[#0b0e14] px-2.5 pr-7 text-[12px] text-[#e5e7eb] placeholder:text-[#4b5563] focus:outline-none focus:border-[#4b5563]"
            />
            {filters.query && (
              <button
                type="button"
                onClick={() => onFiltersChange({ ...filters, query: "" })}
                className="absolute right-1.5 top-1/2 -translate-y-1/2 px-1 text-[11px] text-[#6b7280] hover:text-[#e5e7eb] cursor-pointer"
                aria-label="Clear search"
              >
                ×
              </button>
            )}
          </div>

          <label className="flex items-center gap-1.5 text-[11.5px] text-[#6b7280] shrink-0">
            <span className="hidden sm:inline">Sort</span>
            <select
              value={filters.sortBy}
              onChange={(e) =>
                onFiltersChange({ ...filters, sortBy: e.target.value as HackathonSort })
              }
              className="h-8 rounded-[3px] border border-[#252b3a] bg-[#0b0e14] px-2 text-[12px] text-[#e5e7eb] focus:outline-none focus:border-[#4b5563] cursor-pointer"
            >
              <option value="deadline">Soonest deadline</option>
              <option value="prize">Highest prize</option>
              <option value="platform">Platform</option>
              <option value="recent">Recently scraped</option>
            </select>
          </label>

          <button
            type="button"
            onClick={() => {
              setDrawerOpen((v) => !v);
              setConfirmClear(false);
            }}
            className="h-8 px-2.5 rounded-[3px] border text-[12px] whitespace-nowrap shrink-0 cursor-pointer transition-colors focus-visible:outline focus-visible:outline-1"
            style={{
              backgroundColor: drawerOpen ? PANEL_2 : "#0b0e14",
              borderColor: drawerOpen ? accentColor : "#252b3a",
              color: drawerOpen ? "#e5e7eb" : "#94a3b8",
            }}
          >
            Sources ({enabledSources.length}/{sources.length})
            {issueStatuses.length > 0 && (
              <span className="ml-1.5 text-[#fbbf24] tabular-nums">
                · {issueStatuses.length}!
              </span>
            )}
          </button>

          <button
            type="button"
            disabled={scraping || enabledSources.length === 0}
            onClick={() => void onScrape(enabledSources.map((s) => s.id))}
            className="h-8 px-3 rounded-[3px] border text-[12px] font-semibold whitespace-nowrap shrink-0 cursor-pointer transition-colors disabled:opacity-50 disabled:cursor-not-allowed focus-visible:outline focus-visible:outline-1"
            style={{
              backgroundColor: mix(PANEL, accentColor, 0.16),
              borderColor: accentColor,
              color: "#e5e7eb",
            }}
          >
            {scraping
              ? "Scraping…"
              : events.length > 0
                ? "Rescrape"
                : `Scrape All (${enabledSources.length})`}
          </button>

          <button
            type="button"
            onClick={onClose}
            className="h-8 px-2 rounded-[3px] border border-[#252b3a] bg-[#0b0e14] text-[11.5px] text-[#6b7280] hover:text-[#e5e7eb] hover:border-[#3b455b] whitespace-nowrap shrink-0 cursor-pointer"
          >
            esc
          </button>
        </div>

        {/* ── Filter Bar (Platform, Mode, Deadline, Theme) ── */}
        <div className="shrink-0 px-4 py-2 border-b border-[#1f2533] bg-[#0d111a] space-y-2">
          {/* Row 1: Platforms */}
          <div className="flex items-center gap-1.5 overflow-x-auto tui-scroll pb-0.5">
            <span className="text-[11px] text-[#6b7280] mr-1 shrink-0 select-none">Platform</span>
            <button
              type="button"
              onClick={() => onFiltersChange({ ...filters, platforms: [] })}
              className="h-6 px-2 rounded-[2px] border text-[11.5px] whitespace-nowrap shrink-0 cursor-pointer transition-colors"
              style={{
                borderColor: filters.platforms.length === 0 ? accentColor : "#252b3a",
                backgroundColor:
                  filters.platforms.length === 0 ? mix(PANEL, accentColor, 0.14) : "transparent",
                color: filters.platforms.length === 0 ? "#e5e7eb" : "#94a3b8",
              }}
            >
              All <span className="text-[#6b7280] tabular-nums">{events.length}</span>
            </button>
            {sources.map((src) => {
              const active = filters.platforms.includes(src.id);
              const count = countsByPlatform.get(src.id) ?? 0;
              const st = statuses[src.id];
              const isBusy = scrapingIds.includes(src.id);
              return (
                <button
                  key={src.id}
                  type="button"
                  onClick={() => togglePlatformFilter(src.id)}
                  title={src.focus}
                  className="h-6 px-2 rounded-[2px] border text-[11.5px] whitespace-nowrap shrink-0 cursor-pointer transition-colors flex items-center gap-1.5"
                  style={{
                    borderColor: active ? src.color : "#252b3a",
                    backgroundColor: active ? mix(PANEL, src.color, 0.14) : "transparent",
                    color: active ? "#e5e7eb" : src.enabled ? "#94a3b8" : "#4b5563",
                  }}
                >
                  <span
                    className="inline-block w-1.5 h-1.5 rounded-full shrink-0"
                    style={{ backgroundColor: src.enabled ? src.color : "#374151" }}
                  />
                  <span>{src.name}</span>
                  <span className="text-[#6b7280] tabular-nums">
                    {isBusy
                      ? "…"
                      : count > 0
                        ? count
                        : st && st.state !== "ok"
                          ? "!"
                          : "0"}
                  </span>
                </button>
              );
            })}
          </div>

          {/* Row 2: Mode, Deadline, Theme, Clear */}
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 text-[11.5px]">
            <div className="flex items-center gap-1">
              <span className="text-[11px] text-[#6b7280] mr-1 select-none">Mode</span>
              {MODE_OPTIONS.map((opt) => {
                const active = filters.mode === opt.value;
                return (
                  <button
                    key={opt.value}
                    type="button"
                    onClick={() => onFiltersChange({ ...filters, mode: opt.value })}
                    className="h-6 px-2 rounded-[2px] border whitespace-nowrap shrink-0 cursor-pointer transition-colors"
                    style={{
                      borderColor: active ? accentColor : "#252b3a",
                      backgroundColor: active ? mix(PANEL, accentColor, 0.14) : "transparent",
                      color: active ? "#e5e7eb" : "#94a3b8",
                    }}
                  >
                    {opt.label}
                  </button>
                );
              })}
            </div>

            <div className="flex items-center gap-1">
              <span className="text-[11px] text-[#6b7280] mr-1 select-none">Deadline</span>
              {DEADLINE_OPTIONS.map((opt) => {
                const active = filters.deadlineWindow === opt.value;
                return (
                  <button
                    key={opt.value}
                    type="button"
                    onClick={() => onFiltersChange({ ...filters, deadlineWindow: opt.value })}
                    className="h-6 px-2 rounded-[2px] border whitespace-nowrap shrink-0 cursor-pointer transition-colors"
                    style={{
                      borderColor: active ? accentColor : "#252b3a",
                      backgroundColor: active ? mix(PANEL, accentColor, 0.14) : "transparent",
                      color: active ? "#e5e7eb" : "#94a3b8",
                    }}
                  >
                    {opt.label}
                  </button>
                );
              })}
            </div>

            <label className="flex items-center gap-1.5 text-[#6b7280]">
              <span className="text-[11px] select-none">Theme</span>
              <select
                value={filters.theme}
                onChange={(e) => onFiltersChange({ ...filters, theme: e.target.value })}
                className="h-6 rounded-[2px] border border-[#252b3a] bg-[#0b0e14] px-2 text-[11.5px] text-[#e5e7eb] focus:outline-none focus:border-[#4b5563] cursor-pointer"
              >
                <option value="all">All themes</option>
                {availableThemes.map(({ theme, count }) => (
                  <option key={theme} value={theme}>
                    {theme} ({count})
                  </option>
                ))}
              </select>
            </label>

            {hasActiveFilters && (
              <button
                type="button"
                onClick={resetFilters}
                className="ml-auto h-6 px-2 text-[11.5px] text-[#94a3b8] hover:text-[#e5e7eb] underline underline-offset-2 whitespace-nowrap shrink-0 cursor-pointer"
              >
                Clear filters
              </button>
            )}
          </div>
        </div>

        {/* ── Live progress / error / partial status strip ── */}
        {progressText && (
          <div className="shrink-0 flex items-center justify-between px-4 py-1.5 bg-[#0b0e14] border-b border-[#1f2533] text-[11.5px] text-[#94a3b8] tabular-nums">
            <span>
              <span style={{ color: accentColor }} className="mr-1.5 font-bold">
                ›
              </span>
              {progressText}
            </span>
            <span className="text-[#6b7280]">direct public scrape · no API keys</span>
          </div>
        )}

        {errorBanner && !scraping && (
          <div className="shrink-0 flex items-center justify-between px-4 py-1.5 bg-[#1b1215] border-b border-[#4c1d24] text-[11.5px] text-[#fca5a5]">
            <span>{errorBanner}</span>
            <button
              type="button"
              onClick={() => void onScrape(enabledSources.map((s) => s.id))}
              className="underline hover:text-white cursor-pointer whitespace-nowrap ml-3"
            >
              Retry
            </button>
          </div>
        )}

        {!scraping && !errorBanner && !drawerOpen && issueStatuses.length > 0 && events.length > 0 && (
          <div className="shrink-0 flex flex-wrap items-center justify-between gap-2 px-4 py-1.5 bg-[#0b0e14] border-b border-[#1f2533] text-[11.5px] text-[#94a3b8]">
            <span>
              <span className="text-[#fbbf24] mr-1.5">!</span>
              {issueStatuses.map((s) => s.platformName).join(", ")}{" "}
              {issueStatuses.length === 1 ? "returned 0 items" : "returned 0 items"} (browser-rendered
              or restricted).
            </span>
            <div className="flex items-center gap-3 shrink-0">
              {issueStatuses.length === 1 && (
                <button
                  type="button"
                  onClick={() => openPasteFor(issueStatuses[0].platformId)}
                  className="text-[#e5e7eb] hover:underline cursor-pointer whitespace-nowrap"
                >
                  Paste {issueStatuses[0].platformName} HTML
                </button>
              )}
              <button
                type="button"
                onClick={() => setDrawerOpen(true)}
                className="text-[#94a3b8] hover:text-[#e5e7eb] hover:underline cursor-pointer whitespace-nowrap"
              >
                Manage sources
              </button>
            </div>
          </div>
        )}

        {/* ── Collapsible Sources & Paste HTML Drawer ── */}
        {drawerOpen && (
          <div className="flex-1 min-h-0 overflow-y-auto tui-scroll bg-[#0d111a] px-4 py-3 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-[#1f2533]">
              <div>
                <div className="text-[12.5px] font-semibold text-[#e5e7eb]">
                  Platform Sources ({sources.length})
                </div>
                <div className="text-[11.5px] text-[#6b7280]">
                  Zero API keys · scrapes public listing pages &amp; feeds directly, or imports
                  pasted HTML for client-rendered sites.
                </div>
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => {
                    setAddFormOpen((v) => !v);
                    setAddError(null);
                  }}
                  className="h-7 px-2.5 rounded-[3px] border text-[11.5px] whitespace-nowrap cursor-pointer"
                  style={{
                    borderColor: addFormOpen ? accentColor : "#252b3a",
                    backgroundColor: addFormOpen ? mix(PANEL, accentColor, 0.14) : "#0b0e14",
                    color: "#e5e7eb",
                  }}
                >
                  + Add Platform
                </button>
                <button
                  type="button"
                  onClick={() => {
                    if (pasteTargetId) {
                      setPasteTargetId(null);
                      setPasteFeedback(null);
                    } else {
                      openPasteFor(issueStatuses[0]?.platformId || "commudle");
                    }
                  }}
                  className="h-7 px-2.5 rounded-[3px] border border-[#252b3a] bg-[#0b0e14] text-[11.5px] text-[#94a3b8] hover:text-[#e5e7eb] whitespace-nowrap cursor-pointer"
                >
                  Paste HTML
                </button>
                <button
                  type="button"
                  onClick={() => setDrawerOpen(false)}
                  className="h-7 px-2.5 rounded-[3px] border border-[#252b3a] bg-[#11151f] text-[11.5px] text-[#e5e7eb] hover:border-[#3b455b] whitespace-nowrap cursor-pointer"
                >
                  Back to listings
                </button>
              </div>
            </div>

            {/* Inline Add Custom Platform form */}
            {addFormOpen && (
              <form
                onSubmit={handleAddPlatformSubmit}
                className="border border-[#252b3a] rounded-[3px] bg-[#11151f] p-3 space-y-2.5"
              >
                <div className="text-[12px] font-semibold text-[#e5e7eb]">
                  Add custom hackathon platform
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                  <input
                    type="text"
                    value={newName}
                    onChange={(e) => setNewName(e.target.value)}
                    placeholder="Name (e.g. MLH, DoraHacks)"
                    maxLength={60}
                    className="h-8 rounded-[3px] border border-[#252b3a] bg-[#0b0e14] px-2.5 text-[12px] text-[#e5e7eb] placeholder:text-[#4b5563] focus:outline-none focus:border-[#4b5563]"
                  />
                  <input
                    type="url"
                    value={newUrl}
                    onChange={(e) => setNewUrl(e.target.value)}
                    placeholder="https://platform.example/hackathons"
                    className="h-8 rounded-[3px] border border-[#252b3a] bg-[#0b0e14] px-2.5 text-[12px] text-[#e5e7eb] placeholder:text-[#4b5563] focus:outline-none focus:border-[#4b5563]"
                  />
                  <input
                    type="text"
                    value={newFocus}
                    onChange={(e) => setNewFocus(e.target.value)}
                    placeholder="Focus note (optional)"
                    maxLength={140}
                    className="h-8 rounded-[3px] border border-[#252b3a] bg-[#0b0e14] px-2.5 text-[12px] text-[#e5e7eb] placeholder:text-[#4b5563] focus:outline-none focus:border-[#4b5563]"
                  />
                </div>
                {addError && <div className="text-[11.5px] text-[#fca5a5]">{addError}</div>}
                <div className="flex items-center justify-end gap-2">
                  <button
                    type="button"
                    onClick={() => {
                      setAddFormOpen(false);
                      setAddError(null);
                    }}
                    className="h-7 px-2.5 text-[11.5px] text-[#6b7280] hover:text-[#e5e7eb] cursor-pointer"
                  >
                    Cancel
                  </button>
                  <button
                    type="submit"
                    className="h-7 px-3 rounded-[3px] border text-[11.5px] font-semibold cursor-pointer"
                    style={{
                      borderColor: accentColor,
                      backgroundColor: mix(PANEL, accentColor, 0.16),
                      color: "#e5e7eb",
                    }}
                  >
                    Save Platform
                  </button>
                </div>
              </form>
            )}

            {/* Paste Page HTML Fallback Panel */}
            {pasteTargetId && (
              <form
                onSubmit={(e) => void handlePasteSubmit(e)}
                className="border border-[#252b3a] rounded-[3px] bg-[#11151f] p-3 space-y-2.5"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="text-[12px] font-semibold text-[#e5e7eb]">
                    Paste Page HTML Fallback
                  </div>
                  <button
                    type="button"
                    onClick={() => {
                      setPasteTargetId(null);
                      setPasteFeedback(null);
                    }}
                    className="text-[11.5px] text-[#6b7280] hover:text-[#e5e7eb] cursor-pointer"
                  >
                    Close
                  </button>
                </div>
                <p className="text-[11.5px] text-[#6b7280] leading-relaxed">
                  For JavaScript-rendered or restricted sites (like Commudle), open the listing page
                  in your browser, copy rendered HTML via DevTools (Elements → right-click{" "}
                  <code className="text-[#94a3b8]">&lt;body&gt;</code> → Copy outerHTML), and paste
                  below.
                </p>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  <select
                    value={pasteTargetId}
                    onChange={(e) => {
                      const nextId = e.target.value;
                      setPasteTargetId(nextId);
                      const src = sourceMap.get(nextId);
                      setPasteBaseUrl(src?.listingUrl || "");
                    }}
                    className="h-8 rounded-[3px] border border-[#252b3a] bg-[#0b0e14] px-2 text-[12px] text-[#e5e7eb] focus:outline-none focus:border-[#4b5563]"
                  >
                    {sources.map((s) => (
                      <option key={s.id} value={s.id}>
                        {s.name}
                      </option>
                    ))}
                  </select>
                  <input
                    type="url"
                    value={pasteBaseUrl}
                    onChange={(e) => setPasteBaseUrl(e.target.value)}
                    placeholder="Base URL for relative links (https://…)"
                    className="h-8 rounded-[3px] border border-[#252b3a] bg-[#0b0e14] px-2.5 text-[12px] text-[#e5e7eb] placeholder:text-[#4b5563] focus:outline-none focus:border-[#4b5563]"
                  />
                </div>
                <textarea
                  value={pasteHtml}
                  onChange={(e) => setPasteHtml(e.target.value)}
                  rows={5}
                  placeholder="Paste HTML here (up to 2 MB)…"
                  className="w-full rounded-[3px] border border-[#252b3a] bg-[#0b0e14] p-2.5 text-[11.5px] text-[#e5e7eb] placeholder:text-[#4b5563] focus:outline-none focus:border-[#4b5563] tui-scroll"
                />
                {pasteFeedback && (
                  <div
                    className="text-[11.5px]"
                    style={{ color: pasteFeedback.ok ? "#22c55e" : "#fbbf24" }}
                  >
                    {pasteFeedback.text}
                  </div>
                )}
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[11px] text-[#6b7280] tabular-nums">
                    {pasteHtml.length > 0
                      ? `${(pasteHtml.length / 1024).toFixed(1)} KB pasted`
                      : "Supports JSON-LD Event, __NEXT_DATA__, and card markup"}
                  </span>
                  <button
                    type="submit"
                    disabled={pasteBusy || !pasteHtml.trim()}
                    className="h-7 px-3 rounded-[3px] border text-[11.5px] font-semibold cursor-pointer disabled:opacity-50"
                    style={{
                      borderColor: accentColor,
                      backgroundColor: mix(PANEL, accentColor, 0.16),
                      color: "#e5e7eb",
                    }}
                  >
                    {pasteBusy ? "Extracting…" : "Extract Events"}
                  </button>
                </div>
              </form>
            )}

            {/* Platform list */}
            <div className="border border-[#1f2533] rounded-[3px] divide-y divide-[#1f2533] bg-[#11151f]">
              {sources.map((src) => {
                const st = statuses[src.id];
                const isBusy = scrapingIds.includes(src.id);
                const cachedCount = countsByPlatform.get(src.id) ?? 0;
                const statusColor = isBusy
                  ? accentColor
                  : !st
                    ? "#6b7280"
                    : st.state === "ok"
                      ? "#22c55e"
                      : st.state === "spa_empty"
                        ? "#fbbf24"
                        : "#ef4444";
                const statusLabel = isBusy
                  ? "scraping…"
                  : !st
                    ? "not scraped"
                    : st.state === "ok"
                      ? `ok · ${cachedCount} saved`
                      : st.state === "spa_empty"
                        ? "spa · paste html"
                        : st.state === "blocked"
                          ? `blocked · ${st.httpStatus ?? 403}`
                          : "error";
                const link = safeHref(src.listingUrl);

                return (
                  <div
                    key={src.id}
                    className="flex flex-wrap sm:flex-nowrap items-center gap-3 px-3 py-2 text-[12px]"
                  >
                    <input
                      type="checkbox"
                      checked={src.enabled}
                      onChange={() => onToggleSource(src.id)}
                      aria-label={`Enable ${src.name}`}
                      className="accent-[#38bdf8] cursor-pointer shrink-0"
                    />
                    <div className="flex-1 min-w-[200px]">
                      <div className="flex items-center gap-2">
                        <span
                          className="inline-block w-2 h-2 rounded-full shrink-0"
                          style={{ backgroundColor: src.color }}
                        />
                        <span
                          className={
                            src.enabled
                              ? "font-semibold text-[#e5e7eb]"
                              : "font-semibold text-[#6b7280] line-through"
                          }
                        >
                          {src.name}
                        </span>
                        {!src.builtIn && (
                          <span className="text-[11px] text-[#6b7280]">· custom</span>
                        )}
                        {link && (
                          <a
                            href={link}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="text-[11px] text-[#6b7280] hover:text-[#e5e7eb] truncate max-w-[240px]"
                          >
                            {src.listingUrl.replace(/^https?:\/\/(www\.)?/, "")} ↗
                          </a>
                        )}
                      </div>
                      <div className="text-[11px] text-[#6b7280] mt-0.5">{src.focus}</div>
                      {st && st.state !== "ok" && (
                        <div className="text-[11px] text-[#fbbf24]/90 mt-0.5">{st.message}</div>
                      )}
                    </div>

                    <div
                      className="text-[11.5px] tabular-nums whitespace-nowrap shrink-0 w-[135px] text-right"
                      style={{ color: statusColor }}
                    >
                      {statusLabel}
                    </div>

                    <div className="flex items-center gap-1.5 shrink-0">
                      <button
                        type="button"
                        disabled={scraping}
                        onClick={() => void onScrape([src.id])}
                        className="h-6 px-2 rounded-[2px] border border-[#252b3a] bg-[#0b0e14] text-[11px] text-[#94a3b8] hover:text-[#e5e7eb] hover:border-[#3b455b] disabled:opacity-50 cursor-pointer whitespace-nowrap"
                      >
                        Retry
                      </button>
                      <button
                        type="button"
                        onClick={() => openPasteFor(src.id)}
                        className="h-6 px-2 rounded-[2px] border border-[#252b3a] bg-[#0b0e14] text-[11px] text-[#94a3b8] hover:text-[#e5e7eb] hover:border-[#3b455b] cursor-pointer whitespace-nowrap"
                      >
                        Paste HTML
                      </button>
                      {!src.builtIn && (
                        <button
                          type="button"
                          onClick={() => onRemoveCustomSource(src.id)}
                          className="h-6 px-2 rounded-[2px] border border-[#3f1d24] bg-[#0b0e14] text-[11px] text-[#fca5a5] hover:border-[#ef4444] cursor-pointer whitespace-nowrap"
                        >
                          Remove
                        </button>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>

            {/* Quiet cache reset footer */}
            <div className="flex items-center justify-between pt-1 text-[11px] text-[#6b7280]">
              <span>Saved locally in browser storage · custom platforms are preserved on clear.</span>
              {events.length > 0 &&
                (confirmClear ? (
                  <span className="flex items-center gap-2">
                    <span className="text-[#fbbf24]">Clear {events.length} cached events?</span>
                    <button
                      type="button"
                      onClick={() => {
                        onClearCache();
                        setConfirmClear(false);
                      }}
                      className="text-[#fca5a5] hover:underline cursor-pointer"
                    >
                      Yes, clear
                    </button>
                    <button
                      type="button"
                      onClick={() => setConfirmClear(false)}
                      className="text-[#94a3b8] hover:underline cursor-pointer"
                    >
                      Cancel
                    </button>
                  </span>
                ) : (
                  <button
                    type="button"
                    onClick={() => setConfirmClear(true)}
                    className="text-[#6b7280] hover:text-[#fca5a5] hover:underline cursor-pointer whitespace-nowrap"
                  >
                    Clear cache
                  </button>
                ))}
            </div>
          </div>
        )}

        {/* ── Main Listing Table ── */}
        {!drawerOpen && (
          <div className="flex-1 min-h-0 flex flex-col">
            {/* Table Column Header */}
            {(filteredEvents.length > 0 || (scraping && events.length === 0)) && (
              <div className="shrink-0 grid grid-cols-[108px_minmax(0,1fr)_82px_100px_165px_86px] gap-2 px-4 py-1.5 border-b border-[#1f2533] text-[10.5px] uppercase tracking-wider text-[#6b7280] bg-[#0b0e14] select-none">
                <span>Platform</span>
                <span>Hackathon</span>
                <span>Mode</span>
                <span className="text-right">Prize</span>
                <span className="hidden md:block">Themes</span>
                <span className="text-right">Deadline</span>
              </div>
            )}

            <div className="flex-1 min-h-0 overflow-y-auto tui-scroll">
              {/* State 1: Initial loading skeletons (exact 40px rows) */}
              {scraping && events.length === 0 && (
                <div className="divide-y divide-[#1a202e]">
                  {Array.from({ length: 12 }).map((_, i) => (
                    <div
                      key={i}
                      className="h-10 grid grid-cols-[108px_minmax(0,1fr)_82px_100px_165px_86px] items-center gap-2 px-4 animate-pulse"
                    >
                      <div className="h-3 w-16 rounded-[2px] bg-[#1a2130]" />
                      <div className="h-3 w-3/4 rounded-[2px] bg-[#1a2130]" />
                      <div className="h-3 w-12 rounded-[2px] bg-[#1a2130]" />
                      <div className="h-3 w-14 rounded-[2px] bg-[#1a2130] ml-auto" />
                      <div className="h-3 w-24 rounded-[2px] bg-[#1a2130] hidden md:block" />
                      <div className="h-3 w-12 rounded-[2px] bg-[#1a2130] ml-auto" />
                    </div>
                  ))}
                </div>
              )}

              {/* State 2: First-run empty state */}
              {!scraping && events.length === 0 && (
                <div className="h-full flex flex-col items-center justify-center text-center px-6 py-10 max-w-[560px] mx-auto">
                  <div className="text-[14px] font-semibold text-[#e5e7eb]">
                    No upcoming hackathons cached yet
                  </div>
                  <p className="mt-1.5 text-[12px] text-[#6b7280] leading-relaxed">
                    Scrape live public listings directly across {enabledSources.length} platforms
                    with no API keys required. Results stay cached in your browser for instant
                    filtering.
                  </p>
                  <div className="mt-4 flex flex-wrap items-center justify-center gap-2">
                    <button
                      type="button"
                      disabled={enabledSources.length === 0}
                      onClick={() => void onScrape(enabledSources.map((s) => s.id))}
                      className="h-8 px-4 rounded-[3px] border text-[12px] font-semibold cursor-pointer"
                      style={{
                        borderColor: accentColor,
                        backgroundColor: mix(PANEL, accentColor, 0.16),
                        color: "#e5e7eb",
                      }}
                    >
                      Scrape All ({enabledSources.length})
                    </button>
                    <button
                      type="button"
                      onClick={() => setDrawerOpen(true)}
                      className="h-8 px-3 rounded-[3px] border border-[#252b3a] bg-[#0b0e14] text-[12px] text-[#94a3b8] hover:text-[#e5e7eb] cursor-pointer"
                    >
                      Sources &amp; Paste HTML
                    </button>
                  </div>
                  <div className="mt-5 text-[11px] text-[#4b5563] leading-relaxed">
                    {sources.map((s) => s.name).join(" · ")}
                  </div>
                  <div className="mt-2 text-[11px] text-[#4b5563]">
                    Voice / text commands:{" "}
                    <span className="text-[#6b7280]">/scrape</span> ·{" "}
                    <span className="text-[#6b7280]">/scrape unstop devfolio</span> ·{" "}
                    <span className="text-[#6b7280]">"find online AI hackathons"</span>
                  </div>
                </div>
              )}

              {/* State 3: Filtered empty state */}
              {!scraping && events.length > 0 && filteredEvents.length === 0 && (
                <div className="h-full flex flex-col items-center justify-center text-center px-6 py-10">
                  <div className="text-[13px] text-[#e5e7eb]">
                    0 of {events.length} cached hackathons match your filters
                  </div>
                  <button
                    type="button"
                    onClick={resetFilters}
                    className="mt-3 h-7 px-3 rounded-[3px] border border-[#252b3a] bg-[#0b0e14] text-[12px] text-[#e5e7eb] hover:border-[#4b5563] cursor-pointer"
                  >
                    Clear filters
                  </button>
                </div>
              )}

              {/* State 4: Populated compact 40px rows */}
              {filteredEvents.length > 0 && (
                <div className="divide-y divide-[#1a202e]">
                  {filteredEvents.map((ev, idx) => {
                    const src = sourceMap.get(ev.platformId);
                    const pColor = src?.color || "#94a3b8";
                    const isSelected = idx === selectedIndex;
                    const isExpanded = expandedId === ev.id;
                    const countdown = formatCountdown(ev);
                    const link = safeHref(ev.url);
                    const themeSummary = ev.themes.slice(0, 2).join(" · ") || "—";

                    return (
                      <div
                        key={ev.id}
                        ref={(node) => {
                          if (node) rowRefs.current.set(ev.id, node);
                          else rowRefs.current.delete(ev.id);
                        }}
                      >
                        <div
                          role="button"
                          tabIndex={0}
                          onClick={() => {
                            setSelectedIndex(idx);
                            setExpandedId((cur) => (cur === ev.id ? null : ev.id));
                          }}
                          onKeyDown={(e) => {
                            if (e.key === "Enter" || e.key === " ") {
                              e.preventDefault();
                              setSelectedIndex(idx);
                              setExpandedId((cur) => (cur === ev.id ? null : ev.id));
                            }
                          }}
                          className="h-10 grid grid-cols-[108px_minmax(0,1fr)_82px_100px_165px_86px] items-center gap-2 px-4 text-[12px] cursor-pointer transition-colors hover:bg-[#161b27]"
                          style={{
                            backgroundColor: isExpanded
                              ? "#161b27"
                              : isSelected
                                ? "#131824"
                                : "transparent",
                          }}
                        >
                          <span className="flex items-center gap-1.5 truncate">
                            <span
                              className="inline-block w-1.5 h-1.5 rounded-full shrink-0"
                              style={{ backgroundColor: pColor }}
                            />
                            <span className="truncate font-medium" style={{ color: pColor }}>
                              {ev.platformName}
                            </span>
                          </span>

                          <span className="truncate text-[#e5e7eb] font-medium" title={ev.title}>
                            <span className="text-[#4b5563] mr-1.5 inline-block w-2.5">
                              {isExpanded ? "▾" : isSelected ? "›" : ""}
                            </span>
                            {ev.title}
                          </span>

                          <span className="text-[#94a3b8] text-[11.5px] truncate">
                            {formatModeLabel(ev.mode)}
                          </span>

                          <span
                            className="text-right text-[11.5px] tabular-nums truncate"
                            style={{ color: ev.prizePool ? "#e5e7eb" : "#4b5563" }}
                            title={ev.prizePool || undefined}
                          >
                            {ev.prizePool || "—"}
                          </span>

                          <span
                            className="hidden md:block text-[11.5px] text-[#6b7280] truncate"
                            title={ev.themes.join(" · ") || undefined}
                          >
                            {themeSummary}
                          </span>

                          <span
                            className="text-right text-[11.5px] tabular-nums truncate"
                            style={{ color: countdown.urgent ? "#fbbf24" : "#94a3b8" }}
                            title={ev.deadlineLabel || formatShortDate(ev.deadline)}
                          >
                            {countdown.text}
                          </span>
                        </div>

                        {/* Expandable Detail Row */}
                        {isExpanded && (
                          <div className="px-4 py-3 bg-[#0d111a] border-t border-[#1f2533] text-[11.5px] space-y-2">
                            <div className="flex flex-wrap items-start justify-between gap-3">
                              <div className="space-y-1 min-w-0 flex-1">
                                <div className="text-[12.5px] font-semibold text-[#e5e7eb]">
                                  {ev.title}
                                </div>
                                <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[#94a3b8]">
                                  <span style={{ color: pColor }}>{ev.platformName}</span>
                                  {ev.organizer && ev.organizer !== ev.platformName && (
                                    <>
                                      <span className="text-[#4b5563]">·</span>
                                      <span>by {ev.organizer}</span>
                                    </>
                                  )}
                                  {ev.location && (
                                    <>
                                      <span className="text-[#4b5563]">·</span>
                                      <span>{ev.location}</span>
                                    </>
                                  )}
                                  {ev.participants !== null && ev.participants > 0 && (
                                    <>
                                      <span className="text-[#4b5563]">·</span>
                                      <span className="tabular-nums">
                                        {ev.participants.toLocaleString()} registered
                                      </span>
                                    </>
                                  )}
                                </div>
                              </div>

                              {link && (
                                <a
                                  href={link}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  className="h-7 px-3 rounded-[3px] border inline-flex items-center gap-1 text-[11.5px] font-semibold whitespace-nowrap shrink-0 transition-colors"
                                  style={{
                                    borderColor: pColor,
                                    backgroundColor: mix(PANEL, pColor, 0.14),
                                    color: "#e5e7eb",
                                  }}
                                >
                                  Open on {ev.platformName} ↗
                                </a>
                              )}
                            </div>

                            <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 pt-1 text-[#94a3b8] tabular-nums">
                              <div>
                                <div className="text-[10.5px] uppercase text-[#6b7280]">Start</div>
                                <div>{formatShortDate(ev.startDate)}</div>
                              </div>
                              <div>
                                <div className="text-[10.5px] uppercase text-[#6b7280]">
                                  Deadline
                                </div>
                                <div
                                  style={{ color: countdown.urgent ? "#fbbf24" : "#e5e7eb" }}
                                >
                                  {ev.deadline
                                    ? `${formatShortDate(ev.deadline)} (${countdown.text})`
                                    : ev.deadlineLabel || "TBA"}
                                </div>
                              </div>
                              <div>
                                <div className="text-[10.5px] uppercase text-[#6b7280]">
                                  Prize Pool
                                </div>
                                <div>{ev.prizePool || "Not listed"}</div>
                              </div>
                              <div>
                                <div className="text-[10.5px] uppercase text-[#6b7280]">Status</div>
                                <div className="capitalize">{ev.status}</div>
                              </div>
                            </div>

                            {ev.themes.length > 0 && (
                              <div className="text-[#6b7280]">
                                <span className="text-[#4b5563] mr-1.5">Themes:</span>
                                <span className="text-[#94a3b8]">{ev.themes.join(" · ")}</span>
                              </div>
                            )}

                            {src?.focus && (
                              <div className="text-[11px] text-[#4b5563]">
                                {src.name}: {src.focus}
                              </div>
                            )}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          </div>
        )}

        {/* ── Modal Footer Shortcuts ── */}
        <div className="shrink-0 flex flex-wrap items-center justify-between gap-2 px-4 py-1.5 border-t border-[#1f2533] bg-[#0b0e14] text-[11px] text-[#6b7280] select-none">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5">
            <span>
              <span className="text-[#94a3b8]">↑↓</span> navigate
            </span>
            <span>
              <span className="text-[#94a3b8]">enter</span> details
            </span>
            <span>
              <span className="text-[#94a3b8]">/</span> search
            </span>
            <span>
              <span className="text-[#94a3b8]">r</span> rescrape
            </span>
            <span>
              <span className="text-[#94a3b8]">s</span> sources
            </span>
            <span>
              <span className="text-[#94a3b8]">esc</span> close
            </span>
          </div>
          <span className="hidden sm:inline text-[#4b5563]">
            localStorage cache · commands: /hackathons, /scrape
          </span>
        </div>
      </div>
    </div>
  );
}

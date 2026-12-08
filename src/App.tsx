import { FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  agentColor,
  AgentInfo,
  AMBER,
  ApprovalDecision,
  ApprovalRequest,
  DEFAULT_SETTINGS,
  EngineEvent,
  EngineSettings,
  EngineSnapshot,
  EngineState,
  GREEN,
  mix,
  MUTED,
  RED,
  STATE_LABEL,
  voiceDisplayName,
} from "./shared/heyagent.ts";
import {
  BrowserVoiceInput,
  ChimeKind,
  playChime,
  WebSpeechPlayer,
} from "./lib/speech.ts";
import { BlockLogo } from "./components/BlockLogo.tsx";
import { Visualizer } from "./components/Visualizer.tsx";
import { AgentCard } from "./components/AgentCard.tsx";
import { LogEntry, TranscriptLog } from "./components/TranscriptLog.tsx";
import { VoiceModal } from "./components/VoiceModal.tsx";
import { ApprovalModal } from "./components/ApprovalModal.tsx";
import { PaletteModal } from "./components/PaletteModal.tsx";
import { HackathonBrowser, LiveProgressState } from "./components/HackathonBrowser.tsx";
import {
  DeadlineWindow,
  HackathonEvent,
  HackathonFilters,
  HackathonMode,
  PlatformSource,
  ScrapeResponse,
  SourceScrapeStatus,
} from "./shared/hackathons.ts";
import {
  applyScrapeToCache,
  clearCachedEvents,
  combinePlatformSources,
  HackathonCacheState,
  loadHackathonCache,
  saveCustomSources,
  saveDisabledIds,
  saveFilters,
} from "./lib/hackathonStorage.ts";

interface Toast {
  id: number;
  title: string;
  body: string;
  tone: "info" | "error";
}

function formatClock(): string {
  const d = new Date();
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

let entrySeq = 1;
const nextId = () => `e-${entrySeq++}`;

export function App() {
  const [connected, setConnected] = useState(false);
  const [agents, setAgents] = useState<AgentInfo[]>([]);
  const [voices, setVoices] = useState<Record<string, string>>({});
  const [ttsName, setTtsName] = useState("kokoro");
  const [settings, setSettings] = useState<EngineSettings>(DEFAULT_SETTINGS);
  const [engineState, setEngineState] = useState<EngineState>("idle");
  const [active, setActive] = useState<string | null>(null);
  const [selected, setSelected] = useState<string>("claude");
  const [muted, setMuted] = useState(false);
  const [hearing, setHearing] = useState(false);
  const [micActive, setMicActive] = useState(false);
  const [level, setLevel] = useState(0);
  const [caption, setCaption] = useState("");
  const [activity, setActivity] = useState("");
  const [thinkingSince, setThinkingSince] = useState<number | null>(null);
  const [elapsed, setElapsed] = useState("0.0s");
  const [clock, setClock] = useState(formatClock);
  const [entries, setEntries] = useState<LogEntry[]>([]);
  const [inputValue, setInputValue] = useState("");
  const [approval, setApproval] = useState<ApprovalRequest | null>(null);
  const [showVoices, setShowVoices] = useState(false);
  const [showPalette, setShowPalette] = useState(false);
  const [showHackathons, setShowHackathons] = useState(false);
  const [speechOutEnabled, setSpeechOutEnabled] = useState(true);
  const [toast, setToast] = useState<Toast | null>(null);

  const [hackCache, setHackCache] = useState<HackathonCacheState>(() => loadHackathonCache());
  const [hackScraping, setHackScraping] = useState(false);
  const [hackScrapingIds, setHackScrapingIds] = useState<string[]>([]);
  const [hackProgress, setHackProgress] = useState<LiveProgressState>({
    activePlatform: null,
    completedCount: 0,
    totalCount: 0,
  });
  const [hackError, setHackError] = useState<string | null>(null);

  const inputRef = useRef<HTMLInputElement | null>(null);
  const stateRef = useRef<EngineState>("idle");
  const settingsRef = useRef<EngineSettings>(DEFAULT_SETTINGS);
  const activeRef = useRef<string | null>(null);
  const customSourcesRef = useRef<PlatformSource[]>(hackCache.customSources);
  const restScrapeActiveRef = useRef(false);
  const playerRef = useRef<WebSpeechPlayer | null>(null);
  const micRef = useRef<BrowserVoiceInput | null>(null);
  const toastTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  stateRef.current = engineState;
  settingsRef.current = settings;
  activeRef.current = active;
  customSourcesRef.current = hackCache.customSources;

  const allHackSources = useMemo(
    () => combinePlatformSources(hackCache.customSources, hackCache.disabledIds),
    [hackCache.customSources, hackCache.disabledIds]
  );

  const applyInlineHackFilters = useCallback((raw: unknown) => {
    if (!raw || typeof raw !== "object") return;
    const f = raw as Record<string, unknown>;
    const platforms = Array.isArray(f.platforms)
      ? f.platforms.filter((v): v is string => typeof v === "string" && v.length > 0)
      : [];
    const mode =
      f.mode === "online" || f.mode === "in-person" || f.mode === "hybrid"
        ? (f.mode as HackathonMode)
        : undefined;
    const deadlineWindow =
      f.deadlineWindow === "7d" ||
      f.deadlineWindow === "30d" ||
      f.deadlineWindow === "later" ||
      f.deadlineWindow === "tba"
        ? (f.deadlineWindow as DeadlineWindow)
        : undefined;
    const theme = typeof f.theme === "string" && f.theme.length > 0 ? f.theme : undefined;
    if (!platforms.length && !mode && !deadlineWindow && !theme) return;

    setHackCache((prev) => {
      const nextFilters: HackathonFilters = {
        ...prev.filters,
        platforms: platforms.length > 0 ? platforms : [],
        mode: mode ?? "all",
        deadlineWindow: deadlineWindow ?? "all",
        theme: theme ?? "all",
      };
      saveFilters(nextFilters);
      return { ...prev, filters: nextFilters };
    });
  }, []);

  const notify = useCallback((body: string, title = "HeyAgent", tone: "info" | "error" = "info") => {
    const id = Date.now();
    setToast({ id, title, body, tone });
    if (toastTimerRef.current) clearTimeout(toastTimerRef.current);
    toastTimerRef.current = setTimeout(() => {
      setToast((cur) => (cur?.id === id ? null : cur));
    }, 3200);
  }, []);

  const sendCommand = useCallback(async (payload: Record<string, unknown>) => {
    try {
      const res = await fetch("/api/command", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        notify("Daemon command failed", "Connection", "error");
      }
    } catch {
      notify("Lost connection to HeyAgent", "Connection", "error");
    }
  }, [notify]);

  // Initialize Web SpeechSynthesis player
  useEffect(() => {
    const player = new WebSpeechPlayer((gen) => {
      void sendCommand({ cmd: "speech_done", gen });
    });
    playerRef.current = player;
    return () => {
      player.stop();
    };
  }, [sendCommand]);

  useEffect(() => {
    if (playerRef.current) {
      playerRef.current.enabled = speechOutEnabled;
      playerRef.current.speedMultiplier = settings.tts_speed;
      if (!speechOutEnabled) playerRef.current.stop();
    }
  }, [speechOutEnabled, settings.tts_speed]);

  // Initialize browser voice input helper
  useEffect(() => {
    const mic = new BrowserVoiceInput({
      onLevel: (rms) => setLevel(rms),
      onInterim: (text) => {
        setHearing(true);
        setCaption(text);
        if (stateRef.current === "speaking" && settingsRef.current.barge_in && activeRef.current) {
          playerRef.current?.stop();
          void sendCommand({ cmd: "barge_in" });
        }
      },
      onFinal: (text) => {
        setHearing(false);
        setCaption("");
        void sendCommand({ cmd: "utterance", text });
      },
      onSpeechStart: () => {
        setHearing(true);
        if (stateRef.current === "speaking" && settingsRef.current.barge_in && activeRef.current) {
          playerRef.current?.stop();
          void sendCommand({ cmd: "barge_in" });
        }
      },
      onSpeechEnd: () => {
        setHearing(false);
      },
      onStatus: (isOn, err) => {
        setMicActive(isOn);
        if (err) notify(err, "Microphone", isOn ? "info" : "error");
      },
    });
    micRef.current = mic;
    return () => mic.stop();
  }, [notify, sendCommand]);

  useEffect(() => {
    micRef.current?.setMuted(muted);
  }, [muted]);

  // Apply snapshot payload from hello / snapshot events
  const applySnapshot = useCallback((snap: EngineSnapshot) => {
    setAgents(snap.agents ?? []);
    setVoices(snap.voices ?? {});
    setTtsName(snap.tts ?? "kokoro");
    if (snap.settings) setSettings(snap.settings);
    setEngineState(snap.state ?? "idle");
    setActive(snap.active ?? null);
    if (snap.selected) setSelected(snap.selected);
    setMuted(Boolean(snap.muted));
    setApproval(snap.pending_approval ?? null);
  }, []);

  const colorOfAgent = useCallback(
    (name: string | null | undefined, list: AgentInfo[] = agents): string => {
      const idx = list.findIndex((a) => a.name === name);
      if (idx >= 0) return agentColor(list[idx], idx);
      return "#7c8aa5";
    },
    [agents]
  );

  // Connect to SSE /api/events stream (mirrors ControlClient._reader)
  const agentsRef = useRef<AgentInfo[]>([]);
  agentsRef.current = agents;

  useEffect(() => {
    let closed = false;
    const es = new EventSource("/api/events");

    es.onopen = () => {
      if (!closed) setConnected(true);
    };

    es.onerror = () => {
      if (!closed) setConnected(false);
    };

    es.onmessage = (msg) => {
      if (closed) return;
      let ev: EngineEvent;
      try {
        ev = JSON.parse(msg.data) as EngineEvent;
      } catch {
        return;
      }

      const replay = Boolean(ev.replay);
      const t = ev.type;

      if (t === "hello") {
        setConnected(true);
        setEntries([]);
        applySnapshot(ev as unknown as EngineSnapshot);
        if (customSourcesRef.current.length > 0) {
          void sendCommand({ cmd: "sync_custom_sources", sources: customSourcesRef.current });
        }
        return;
      }

      if (t === "snapshot") {
        applySnapshot(ev as unknown as EngineSnapshot);
        return;
      }

      if (t === "state") {
        const nextSt = (ev.state as EngineState) ?? "idle";
        setEngineState((prev) => {
          if (nextSt === "thinking" && prev !== "thinking") {
            setThinkingSince(performance.now());
          }
          if (nextSt !== "thinking") {
            setThinkingSince(null);
          }
          return nextSt;
        });
        if (nextSt !== "listening") setHearing(false);
        setActive((ev.agent as string | null) ?? null);
        setMuted(Boolean(ev.muted));
        if (typeof ev.selected === "string" && ev.selected) {
          setSelected(ev.selected);
        }
        if (nextSt === "idle" || nextSt === "listening") {
          setCaption("");
          setActivity("");
        }
        return;
      }

      if (t === "chime" && !replay) {
        playChime((ev.kind as ChimeKind) || "wake");
        return;
      }

      if (t === "stop_speech" && !replay) {
        playerRef.current?.stop(typeof ev.gen === "number" ? ev.gen : undefined);
        return;
      }

      if (t === "speaking") {
        const text = String(ev.text ?? "");
        if (!replay) {
          setCaption(text);
          const voice = String(ev.voice ?? "af_heart");
          const gen = Number(ev.gen ?? 0);
          playerRef.current?.speak(text, voice, gen);
        }
        return;
      }

      if (t === "partial" && !replay) {
        setCaption(String(ev.text ?? "").slice(-160));
        return;
      }

      if (t === "activity") {
        const text = String(ev.text ?? "");
        const ag = String(ev.agent ?? "");
        if (!replay) setActivity(text);
        setEntries((prev) => [
          ...prev,
          { id: nextId(), kind: "activity", agent: ag, text },
        ]);
        return;
      }

      if (t === "transcript") {
        const role = ev.role === "user" ? "user" : "agent";
        const ag = String(ev.agent ?? "");
        const text = String(ev.text ?? "");
        const seconds = typeof ev.seconds === "number" ? ev.seconds : undefined;
        const queued = Boolean(ev.queued);
        const rawAction =
          ev.action && typeof ev.action === "object"
            ? (ev.action as { kind?: unknown; label?: unknown })
            : null;
        const action =
          rawAction?.kind === "open_hackathons"
            ? {
                kind: "open_hackathons" as const,
                label:
                  typeof rawAction.label === "string" && rawAction.label
                    ? rawAction.label
                    : "Open Browser",
              }
            : undefined;
        if (role === "user" && !replay) {
          setHearing(false);
          setCaption("");
        }
        setEntries((prev) => [
          ...prev,
          {
            id: nextId(),
            kind: "bubble",
            role,
            agent: ag,
            text,
            ts: ev.ts,
            seconds,
            queued,
            action,
          },
        ]);
        return;
      }

      if (t === "open_hackathons" && !replay) {
        applyInlineHackFilters(ev.filters);
        setShowHackathons(true);
        return;
      }

      if (t === "hackathon_progress" && !replay) {
        const pid = String(ev.platformId ?? "");
        const pname = String(ev.platformName ?? pid);
        const phase = String(ev.phase ?? "");
        if (phase === "start") {
          setHackScraping(true);
          setHackScrapingIds((prev) => (prev.includes(pid) ? prev : [...prev, pid]));
          setHackProgress((prev) => ({
            ...prev,
            activePlatform: pname,
          }));
        } else if (phase === "done") {
          setHackScrapingIds((prev) => prev.filter((id) => id !== pid));
          setHackProgress((prev) => ({
            ...prev,
            completedCount: prev.completedCount + 1,
          }));
        }
        return;
      }

      if (t === "hackathons_result" && !replay) {
        const incomingEvents = Array.isArray(ev.events) ? (ev.events as HackathonEvent[]) : [];
        const incomingStatuses = Array.isArray(ev.statuses)
          ? (ev.statuses as SourceScrapeStatus[])
          : [];
        const scrapedAt = typeof ev.scrapedAt === "number" ? ev.scrapedAt : Date.now();
        setHackCache((prev) =>
          applyScrapeToCache(prev, incomingEvents, incomingStatuses, scrapedAt)
        );
        if (!restScrapeActiveRef.current) {
          setHackScraping(false);
          setHackScrapingIds([]);
          setHackProgress({ activePlatform: null, completedCount: 0, totalCount: 0 });
        }
        setHackError(null);
        applyInlineHackFilters(ev.filters);
        if (ev.openBrowser) {
          setShowHackathons(true);
        }
        return;
      }

      if (t === "approval" && !replay) {
        setApproval({
          id: String(ev.id ?? ""),
          agent: String(ev.agent ?? "claude"),
          label: String(ev.label ?? ev.agent ?? "agent"),
          tool: String(ev.tool ?? ""),
          summary: String(ev.summary ?? ""),
          detail: String(ev.detail ?? ""),
        });
        return;
      }

      if (t === "approval_result") {
        const rid = String(ev.id ?? "");
        setApproval((cur) => (cur && cur.id === rid ? null : cur));
        if (!replay && !ev.auto) {
          const decision = String(ev.decision ?? "");
          const verdict =
            decision === "allow"
              ? "allowed"
              : decision === "always"
                ? "allowed for this call"
                : decision === "deny"
                  ? "denied"
                  : decision === "timeout"
                    ? "no answer, skipped"
                    : decision;
          const ok = decision === "allow" || decision === "always";
          setEntries((prev) => [
            ...prev,
            {
              id: nextId(),
              kind: "system",
              icon: ok ? "✓" : "✕",
              color: ok ? GREEN : RED,
              message: decision === "timeout" ? verdict : `you ${verdict}`,
            },
          ]);
        }
        return;
      }

      if (t === "wake") {
        const ag = String(ev.agent ?? "");
        const label = String(ev.label ?? ag);
        setEntries((prev) => [
          ...prev,
          {
            id: nextId(),
            kind: "system",
            icon: "●",
            color: colorOfAgent(ag, agentsRef.current),
            message: `${label} picked up`,
          },
        ]);
        return;
      }

      if (t === "sleep") {
        setEntries((prev) => [
          ...prev,
          { id: nextId(), kind: "system", icon: "○", color: MUTED, message: "call ended" },
        ]);
        return;
      }

      if (t === "barge_in" && !replay) {
        setCaption("⏸ interrupted, go ahead");
        return;
      }

      if (t === "ignored" && !replay) {
        setCaption(`heard “${String(ev.text ?? "")}”, no wake word`);
        return;
      }

      if (t === "error") {
        const msgText = String(ev.message ?? "");
        setEntries((prev) => [
          ...prev,
          { id: nextId(), kind: "system", icon: "!", color: RED, message: msgText },
        ]);
        if (!replay) notify(msgText.slice(0, 180), "Something went wrong", "error");
        return;
      }

      if (t === "log") {
        setEntries((prev) => [
          ...prev,
          {
            id: nextId(),
            kind: "system",
            icon: "·",
            color: MUTED,
            message: String(ev.message ?? ""),
          },
        ]);
      }
    };

    return () => {
      closed = true;
      es.close();
    };
  }, [applyInlineHackFilters, applySnapshot, colorOfAgent, notify, sendCommand]);

  // Clock & thinking timer
  useEffect(() => {
    const id = setInterval(() => {
      setClock(formatClock());
      if (thinkingSince !== null) {
        setElapsed(`${((performance.now() - thinkingSince) / 1000).toFixed(1)}s`);
      }
    }, 150);
    return () => clearInterval(id);
  }, [thinkingSince]);

  // Simulated gentle mic meter activity while speaking/hearing without real mic stream
  const displayLevel = useMemo(() => {
    if (muted) return 0;
    if (level > 0.002) return level;
    if (engineState === "speaking") return 0.032;
    if (engineState === "approval") return 0.022;
    return 0;
  }, [level, muted, engineState]);

  const effectiveState: EngineState = useMemo(() => {
    if (!connected) return "offline";
    if (muted) return "muted";
    if (approval) return "approval";
    if (engineState === "listening" && hearing) return "hearing";
    return engineState;
  }, [connected, muted, approval, engineState, hearing]);

  const focusName = active || selected;
  const focusInfo = useMemo(
    () =>
      agents.find((a) => a.name === focusName) ?? {
        name: focusName,
        label: focusName,
        type: "",
        wake_words: [focusName],
        voice: "af_heart",
        session: {},
        available: true,
        detail: "",
      },
    [agents, focusName]
  );

  const selectedInfo = useMemo(
    () => agents.find((a) => a.name === selected) ?? focusInfo,
    [agents, selected, focusInfo]
  );

  const focusColor = colorOfAgent(focusName);
  const stageColor = effectiveState === "approval" ? AMBER : focusColor;
  const vizColor =
    effectiveState === "idle" || effectiveState === "muted" || effectiveState === "offline"
      ? mix("#7c8aa5", stageColor, 0.35)
      : stageColor;

  // --------------------------------------------------------------------------- actions
  const selectAgent = useCallback(
    (name: string) => {
      if (name && name !== selected) {
        setSelected(name);
        void sendCommand({ cmd: "select", agent: name });
      }
    },
    [selected, sendCommand]
  );

  const cycleAgent = useCallback(
    (step: number) => {
      if (!agents.length) return;
      const idx = Math.max(0, agents.findIndex((a) => a.name === selected));
      const next = agents[(idx + step + agents.length) % agents.length];
      if (next) selectAgent(next.name);
    },
    [agents, selected, selectAgent]
  );

  const actionTalk = useCallback(async () => {
    void sendCommand({ cmd: "talk", agent: selected });
    if (micRef.current && !micRef.current.isRunning()) {
      await micRef.current.start();
    }
  }, [selected, sendCommand]);

  const actionInterrupt = useCallback(() => {
    playerRef.current?.stop();
    void sendCommand({ cmd: "stop" });
  }, [sendCommand]);

  const actionHangup = useCallback(() => {
    playerRef.current?.stop();
    void sendCommand({ cmd: "hangup" });
  }, [sendCommand]);

  const actionMute = useCallback(() => {
    void sendCommand({ cmd: "mute", value: !muted });
  }, [muted, sendCommand]);

  const actionNewSession = useCallback(() => {
    void sendCommand({ cmd: "new_session", agent: selected });
    notify(
      `Next message to ${selectedInfo.label} starts a fresh session`,
      "New session"
    );
  }, [notify, selected, selectedInfo.label, sendCommand]);

  const handleScrapeHackathons = useCallback(
    async (platformIds?: string[]) => {
      const targetIds =
        platformIds && platformIds.length > 0
          ? platformIds
          : allHackSources.filter((s) => s.enabled).map((s) => s.id);
      if (targetIds.length === 0) return;

      restScrapeActiveRef.current = true;
      setHackScraping(true);
      setHackError(null);
      setHackScrapingIds([]);
      setHackProgress({
        activePlatform: null,
        completedCount: 0,
        totalCount: targetIds.length,
      });

      try {
        const res = await fetch("/api/hackathons/scrape", {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({
            platformIds: targetIds,
            customSources: hackCache.customSources,
          }),
        });
        if (!res.ok) {
          const errBody = (await res.json().catch(() => ({}))) as { error?: string };
          throw new Error(errBody.error || `Scrape failed (HTTP ${res.status})`);
        }
        const data = (await res.json()) as ScrapeResponse;
        setHackCache((prev) =>
          applyScrapeToCache(prev, data.events, data.statuses, data.scrapedAt)
        );
        const okSources = data.statuses.filter((s) => s.state === "ok").length;
        notify(
          `Found ${data.events.length} upcoming hackathon${data.events.length === 1 ? "" : "s"} across ${okSources}/${data.statuses.length} sources`,
          "Hackathons updated"
        );
      } catch (err) {
        const msg = err instanceof Error ? err.message : "Could not reach hackathon scraper.";
        setHackError(msg);
        notify(msg, "Scrape error", "error");
      } finally {
        restScrapeActiveRef.current = false;
        setHackScraping(false);
        setHackScrapingIds([]);
        setHackProgress({ activePlatform: null, completedCount: 0, totalCount: 0 });
      }
    },
    [allHackSources, hackCache.customSources, notify]
  );

  const handleParseHackathonHtml = useCallback(
    async (payload: {
      platformId: string;
      platformName: string;
      baseUrl: string;
      html: string;
    }): Promise<{ count: number; message: string; ok: boolean }> => {
      try {
        const res = await fetch("/api/hackathons/parse-html", {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify(payload),
        });
        const data = (await res.json().catch(() => ({}))) as {
          error?: string;
          events?: HackathonEvent[];
          status?: SourceScrapeStatus;
          scrapedAt?: number;
        };
        if (!res.ok) {
          return { ok: false, count: 0, message: data.error || `Import failed (HTTP ${res.status})` };
        }
        const events = Array.isArray(data.events) ? data.events : [];
        const status = data.status;
        const ts = typeof data.scrapedAt === "number" ? data.scrapedAt : Date.now();
        if (status) {
          setHackCache((prev) => applyScrapeToCache(prev, events, [status], ts));
        }
        return {
          ok: events.length > 0,
          count: events.length,
          message:
            status?.message ||
            (events.length > 0
              ? `Imported ${events.length} event${events.length === 1 ? "" : "s"}.`
              : "No hackathon cards detected in the pasted HTML."),
        };
      } catch {
        return { ok: false, count: 0, message: "Could not send pasted HTML to the server." };
      }
    },
    []
  );

  const handleToggleHackSource = useCallback((platformId: string) => {
    setHackCache((prev) => {
      const exists = prev.disabledIds.includes(platformId);
      const next = exists
        ? prev.disabledIds.filter((id) => id !== platformId)
        : [...prev.disabledIds, platformId];
      saveDisabledIds(next);
      return { ...prev, disabledIds: next };
    });
  }, []);

  const handleAddCustomSource = useCallback(
    (source: PlatformSource) => {
      setHackCache((prev) => {
        const next = [...prev.customSources, source];
        saveCustomSources(next);
        void sendCommand({ cmd: "sync_custom_sources", sources: next });
        return { ...prev, customSources: next };
      });
      notify(`Added ${source.name} to hackathon sources`, "Platform added");
    },
    [notify, sendCommand]
  );

  const handleRemoveCustomSource = useCallback(
    (platformId: string) => {
      setHackCache((prev) => {
        const nextCustom = prev.customSources.filter((s) => s.id !== platformId);
        const nextDisabled = prev.disabledIds.filter((id) => id !== platformId);
        const nextFilters: HackathonFilters = {
          ...prev.filters,
          platforms: prev.filters.platforms.filter((id) => id !== platformId),
        };
        saveCustomSources(nextCustom);
        saveDisabledIds(nextDisabled);
        saveFilters(nextFilters);
        void sendCommand({ cmd: "sync_custom_sources", sources: nextCustom });
        return {
          ...prev,
          customSources: nextCustom,
          disabledIds: nextDisabled,
          filters: nextFilters,
        };
      });
    },
    [sendCommand]
  );

  const handleHackFiltersChange = useCallback((next: HackathonFilters) => {
    setHackCache((prev) => {
      saveFilters(next);
      return { ...prev, filters: next };
    });
  }, []);

  const handleClearHackCache = useCallback(() => {
    setHackCache((prev) => clearCachedEvents(prev));
    notify("Cleared cached hackathon listings", "Cache cleared");
  }, [notify]);

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    const text = inputValue.trim();
    if (!text) return;
    setInputValue("");
    void sendCommand({ cmd: "text", agent: selected, text });
  };

  // Global keyboard shortcuts matching HeyAgentApp.BINDINGS (+ Alt fallbacks for browser-reserved Ctrl shortcuts)
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (showVoices || showPalette || showHackathons || approval) return;
      const mod = e.ctrlKey || e.altKey;
      const k = e.key.toLowerCase();

      if (e.key === "F2") {
        e.preventDefault();
        actionMute();
      } else if (e.key === "Escape") {
        e.preventDefault();
        actionInterrupt();
      } else if (mod && e.key === "ArrowUp") {
        e.preventDefault();
        cycleAgent(-1);
      } else if (mod && e.key === "ArrowDown") {
        e.preventDefault();
        cycleAgent(1);
      } else if (mod && k === "t") {
        e.preventDefault();
        void actionTalk();
      } else if (mod && k === "e") {
        e.preventDefault();
        actionHangup();
      } else if (mod && k === "o") {
        e.preventDefault();
        setShowVoices(true);
      } else if (mod && k === "h") {
        e.preventDefault();
        setShowHackathons(true);
      } else if (mod && k === "n") {
        e.preventDefault();
        actionNewSession();
      } else if (mod && k === "p") {
        e.preventDefault();
        setShowPalette(true);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [
    actionHangup,
    actionInterrupt,
    actionMute,
    actionNewSession,
    actionTalk,
    approval,
    cycleAgent,
    showHackathons,
    showPalette,
    showVoices,
  ]);

  const onlineCount = agents.filter((a) => a.available).length;
  const sessionId = focusInfo.session?.session_id;
  const chipBg =
    effectiveState === "idle" || effectiveState === "muted" || effectiveState === "offline"
      ? "#374151"
      : stageColor;
  const dot =
    effectiveState === "idle"
      ? "○"
      : effectiveState === "muted"
        ? "⊘"
        : effectiveState === "offline"
          ? "✕"
          : "●";
  const meterRatio = Math.min(1, displayLevel / 0.06);
  const meterSegments = 18;
  const selectedWake = selectedInfo.wake_words?.[0] ?? selected;

  return (
    <div className="h-screen w-screen overflow-hidden flex flex-col bg-[#0b0e14] text-[#e5e7eb] select-none">
      {/* Top header: block logo + agent count / voice engine / clock */}
      <header className="shrink-0 flex items-end justify-between px-4 sm:px-5 pt-2.5 pb-2 bg-[#0b0e14]">
        <BlockLogo color={focusColor} />
        <div className="flex items-center gap-4 sm:gap-5 text-[12.5px] pb-0.5">
          <span className="text-[#6b7280] hidden sm:inline">
            {onlineCount}/{agents.length} agents online
          </span>
          <span className="text-[#6b7280] hidden md:inline">
            voice <span className="text-[#e5e7eb]">{ttsName}</span>
          </span>
          <span className="font-bold text-[#e5e7eb] tabular-nums">{clock}</span>
        </div>
      </header>

      {/* Main 2-column body */}
      <div className="flex-1 min-h-0 flex flex-col lg:flex-row gap-2.5 px-2.5 sm:px-3 pb-1.5">
        {/* Sidebar: AGENTS cards + shortcut hints */}
        <aside className="lg:w-[310px] shrink-0 flex flex-col min-h-0">
          <div className="text-[11.5px] text-[#6b7280] px-1.5 pb-1.5 tracking-wide">
            AGENTS
          </div>

          <div className="flex lg:flex-col gap-3 overflow-x-auto lg:overflow-x-hidden lg:overflow-y-auto tui-scroll pt-2 pb-2 px-0.5 lg:flex-1 lg:min-h-0">
            {agents.map((a, idx) => (
              <div key={a.name} className="min-w-[215px] lg:min-w-0 shrink-0">
                <AgentCard
                  info={a}
                  index={idx}
                  selected={a.name === selected}
                  liveState={a.name === active ? effectiveState : null}
                  onSelect={selectAgent}
                />
              </div>
            ))}
          </div>

          {/* TUI bottom-left hints table */}
          <div className="hidden lg:block shrink-0 px-1.5 pt-2 pb-1 text-[12px] leading-[1.45]">
            {[
              { key: "hey <agent>", what: "start a call", onClick: () => void actionTalk() },
              { key: "ctrl+t", what: "talk, no wake word", onClick: () => void actionTalk() },
              { key: "esc", what: "interrupt", onClick: actionInterrupt },
              { key: "ctrl+e", what: "hang up", onClick: actionHangup },
              { key: "ctrl+↑↓", what: "switch agent", onClick: () => cycleAgent(1) },
              { key: "ctrl+o", what: "voices", onClick: () => setShowVoices(true) },
              {
                key: "ctrl+h",
                what:
                  hackCache.events.length > 0
                    ? `hackathons (${hackCache.events.length})`
                    : "hackathons",
                onClick: () => setShowHackathons(true),
              },
              { key: "f2", what: "mute", onClick: actionMute },
            ].map((row) => (
              <button
                key={row.key}
                type="button"
                onClick={row.onClick}
                className="w-full flex items-center text-left hover:bg-[#11151f] rounded-[2px] cursor-pointer"
              >
                <span className="w-[96px] text-right font-bold text-[#e5e7eb] pr-2 shrink-0">
                  {row.key}
                </span>
                <span className="text-[#6b7280] truncate">{row.what}</span>
              </button>
            ))}
          </div>
        </aside>

        {/* Main stage + transcript + input */}
        <main className="flex-1 min-w-0 min-h-0 flex flex-col gap-2">
          {/* Voice visualizer stage */}
          <section
            className="shrink-0 rounded-[4px] border bg-[#11151f] px-3 py-2 flex flex-col justify-between transition-colors"
            style={{
              borderColor: mix("#252b3a", focusColor, active ? 0.55 : 0.2),
            }}
          >
            {/* Stage label */}
            <div className="text-center text-[12.5px] leading-tight h-[18px] flex items-center justify-center gap-1.5">
              <span
                className="font-bold tui-pulse"
                style={{ color: stageColor }}
              >
                {dot}
              </span>
              <span className="font-bold tracking-wide" style={{ color: stageColor }}>
                {STATE_LABEL[effectiveState] ?? effectiveState.toUpperCase()}
              </span>
              {active ? (
                <>
                  <span className="text-[#6b7280] px-1">·</span>
                  <span className="font-bold text-[#e5e7eb]">{focusInfo.label}</span>
                </>
              ) : effectiveState === "idle" ? (
                <>
                  <span className="text-[#6b7280] pl-1">· say</span>
                  <span className="font-bold text-[#e5e7eb]">“hey {selectedWake}”</span>
                </>
              ) : null}
              {effectiveState === "thinking" && thinkingSince !== null && (
                <span className="text-[#6b7280] tabular-nums pl-1.5">{elapsed}</span>
              )}
            </div>

            {/* Mirrored block bar visualizer */}
            <Visualizer state={effectiveState} color={vizColor} level={displayLevel} />

            {/* Spoken caption */}
            <div className="text-center text-[12.5px] italic text-[#e5e7eb] min-h-[20px] max-h-[38px] overflow-hidden px-3 leading-snug">
              {caption
                ? caption.length > 180
                  ? `…${caption.slice(-180)}`
                  : caption
                : "\u00a0"}
            </div>

            {/* Live tool activity line */}
            <div className="text-center text-[12px] h-[18px] text-[#6b7280] truncate">
              {activity &&
              (effectiveState === "thinking" ||
                effectiveState === "approval" ||
                effectiveState === "speaking") ? (
                <>
                  <span className="font-bold mr-1" style={{ color: stageColor }}>
                    ›
                  </span>
                  {activity}
                </>
              ) : (
                "\u00a0"
              )}
            </div>
          </section>

          {/* Scrollable transcript log */}
          <TranscriptLog
            entries={entries}
            agents={agents}
            onAction={(kind) => {
              if (kind === "open_hackathons") setShowHackathons(true);
            }}
          />

          {/* Bottom input bar */}
          <form onSubmit={handleSubmit} className="shrink-0 flex items-center gap-2">
            <div className="flex-1 flex items-center rounded-[4px] border border-[#252b3a] focus-within:border-[#4f8df7] bg-[#11151f] px-3 py-1.5 transition-colors">
              <input
                ref={inputRef}
                type="text"
                value={inputValue}
                onChange={(e) => setInputValue(e.target.value)}
                placeholder={`Message ${selectedInfo.label}… or /scrape hackathons`}
                className="w-full bg-transparent text-[13px] text-[#e5e7eb] placeholder:text-[#6b7280] focus:outline-none select-text"
                autoFocus
              />
              <button
                type="button"
                onClick={() => {
                  if (micActive) {
                    micRef.current?.stop();
                  } else {
                    void actionTalk();
                  }
                }}
                title={micActive ? "Stop live microphone" : "Start live microphone (^t)"}
                className={`ml-2 px-2 py-0.5 text-[11px] rounded-[2px] border shrink-0 cursor-pointer transition-colors ${
                  micActive
                    ? "border-[#22c55e] text-[#22c55e] bg-[#22c55e]/10"
                    : "border-[#334155] text-[#94a3b8] hover:text-[#e5e7eb] hover:border-[#4f8df7]"
                }`}
              >
                {micActive ? "● mic on" : "○ mic"}
              </button>
            </div>
          </form>
        </main>
      </div>

      {/* Status bar: state chip, mic meter, session */}
      <div className="shrink-0 h-[24px] px-3 bg-[#0f131c] flex items-center gap-3 text-[12px] overflow-hidden">
        <span
          className="px-2 py-0 font-bold text-[#0b0e14] leading-[18px] shrink-0"
          style={{ backgroundColor: chipBg }}
        >
          {STATE_LABEL[effectiveState] ?? effectiveState}
        </span>

        <div className="flex items-center gap-1.5 shrink-0">
          <span className="text-[#6b7280]">mic</span>
          {muted ? (
            <span className="font-bold text-[#ef4444]">muted</span>
          ) : (
            <div className="flex items-center gap-[2px]" aria-label="microphone level">
              {Array.from({ length: meterSegments }).map((_, i) => {
                const filled = meterRatio * meterSegments > i;
                const segColor =
                  i > meterSegments * 0.7
                    ? mix(GREEN, RED, i / meterSegments)
                    : mix(stageColor, GREEN, i / meterSegments);
                return (
                  <span
                    key={i}
                    className="inline-block w-[6px] h-[11px] rounded-[0.5px]"
                    style={{
                      backgroundColor: filled ? segColor : "#1f2533",
                    }}
                  />
                );
              })}
            </div>
          )}
        </div>

        <div className="text-[#6b7280] truncate">
          session{" "}
          <span className="text-[#e5e7eb]">
            {sessionId
              ? sessionId.length > 26
                ? `${sessionId.slice(0, 26)}…`
                : sessionId
              : "new"}
          </span>
        </div>
      </div>

      {/* Textual-style clickable Footer bar */}
      <footer className="shrink-0 h-[26px] px-3 bg-[#0f131c] border-t border-[#181e2c] flex items-center justify-between text-[12px] overflow-x-auto">
        <div className="flex items-center gap-3 sm:gap-4 whitespace-nowrap">
          {[
            { k: "^t", label: "Talk", fn: () => void actionTalk() },
            { k: "esc", label: "Interrupt", fn: actionInterrupt },
            { k: "^e", label: "End call", fn: actionHangup },
            { k: "^o", label: "Voices", fn: () => setShowVoices(true) },
            {
              k: "^h",
              label:
                hackCache.events.length > 0
                  ? `Hackathons (${hackCache.events.length})`
                  : "Hackathons",
              fn: () => setShowHackathons(true),
            },
            { k: "^n", label: "New session", fn: actionNewSession },
            { k: "f2", label: muted ? "Unmute" : "Mute", fn: actionMute },
          ].map((item) => (
            <button
              key={item.k}
              type="button"
              onClick={item.fn}
              className="inline-flex items-center gap-1 hover:bg-[#1f2636] px-1 rounded-[2px] cursor-pointer"
            >
              <span className="font-bold text-[#fbbf24]">{item.k}</span>
              <span className="text-[#e5e7eb]">{item.label}</span>
            </button>
          ))}
        </div>
        <button
          type="button"
          onClick={() => setShowPalette(true)}
          className="inline-flex items-center gap-1 hover:bg-[#1f2636] px-1.5 rounded-[2px] border-l border-[#252b3a] ml-3 shrink-0 cursor-pointer"
        >
          <span className="font-bold text-[#fbbf24]">^p</span>
          <span className="text-[#e5e7eb]">palette</span>
        </button>
      </footer>

      {/* Toast notification matching Textual app.notify() */}
      {toast && (
        <div
          className="fixed bottom-14 right-4 z-40 max-w-[340px] border rounded-[4px] bg-[#161b27] px-3.5 py-2 shadow-xl text-[12px]"
          style={{ borderColor: toast.tone === "error" ? RED : focusColor }}
        >
          <div
            className="font-bold"
            style={{ color: toast.tone === "error" ? RED : focusColor }}
          >
            {toast.title}
          </div>
          <div className="text-[#e5e7eb]">{toast.body}</div>
        </div>
      )}

      {/* Voice picker modal (^o) */}
      {showVoices && (
        <VoiceModal
          voices={voices}
          agentName={selectedInfo.name}
          agentLabel={selectedInfo.label}
          currentVoice={selectedInfo.voice}
          color={colorOfAgent(selectedInfo.name)}
          onPreview={(vid) => {
            void sendCommand({
              cmd: "preview_voice",
              agent: selectedInfo.name,
              voice: vid,
              text: `Hi, I'm ${voiceDisplayName(vid)}. This is how I'd sound on your calls.`,
            });
          }}
          onSave={(vid) => {
            void sendCommand({
              cmd: "set_voice",
              agent: selectedInfo.name,
              voice: vid,
            });
            notify(
              `${selectedInfo.label} now speaks as ${voiceDisplayName(vid)}`,
              "Voice saved"
            );
            setShowVoices(false);
          }}
          onClose={() => setShowVoices(false)}
        />
      )}

      {/* Claude Code PreToolUse approval modal */}
      {approval && (
        <ApprovalModal
          request={approval}
          color={colorOfAgent(approval.agent)}
          onDecide={(decision: ApprovalDecision) => {
            void sendCommand({
              cmd: "approval_decide",
              id: approval.id,
              decision,
            });
            setApproval(null);
          }}
        />
      )}

      {/* Command palette modal (^p) */}
      {showPalette && (
        <PaletteModal
          color={focusColor}
          agents={agents}
          settings={settings}
          speechOutEnabled={speechOutEnabled}
          onToggleSpeechOut={() => setSpeechOutEnabled((v) => !v)}
          onUpdateSettings={(patch) => {
            void sendCommand({ cmd: "update_settings", settings: patch });
          }}
          onResetSession={(agent) => {
            void sendCommand({ cmd: "new_session", agent });
          }}
          onSetSession={(agent, sid) => {
            void sendCommand({ cmd: "set_session", agent, session_id: sid });
          }}
          onTestApproval={() => {
            void sendCommand({ cmd: "test_approval" });
          }}
          onOpenVoices={() => setShowVoices(true)}
          onOpenHackathons={() => setShowHackathons(true)}
          onScrapeHackathons={() => {
            setShowHackathons(true);
            void sendCommand({
              cmd: "scrape_hackathons",
              agent: selected,
              customSources: hackCache.customSources,
            });
          }}
          hackathonCount={hackCache.events.length}
          onClose={() => setShowPalette(false)}
        />
      )}

      {/* Hackathon scraper browser modal (^h) */}
      {showHackathons && (
        <HackathonBrowser
          accentColor={focusColor}
          sources={allHackSources}
          events={hackCache.events}
          statuses={hackCache.statuses}
          filters={hackCache.filters}
          lastScrapedAt={hackCache.lastScrapedAt}
          scraping={hackScraping}
          scrapingIds={hackScrapingIds}
          progress={hackProgress}
          errorBanner={hackError}
          onClose={() => setShowHackathons(false)}
          onScrape={handleScrapeHackathons}
          onParseHtml={handleParseHackathonHtml}
          onToggleSource={handleToggleHackSource}
          onAddCustomSource={handleAddCustomSource}
          onRemoveCustomSource={handleRemoveCustomSource}
          onFiltersChange={handleHackFiltersChange}
          onClearCache={handleClearHackCache}
        />
      )}
    </div>
  );
}

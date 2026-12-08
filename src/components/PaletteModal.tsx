import { useEffect, useState } from "react";
import {
  AgentInfo,
  CONFIG_TEMPLATE,
  DoctorReport,
  EngineSettings,
} from "../shared/heyagent.ts";

type Tab = "actions" | "sessions" | "doctor" | "config";

interface PaletteModalProps {
  color: string;
  agents: AgentInfo[];
  settings: EngineSettings;
  speechOutEnabled: boolean;
  onToggleSpeechOut: () => void;
  onUpdateSettings: (patch: Partial<EngineSettings>) => void;
  onResetSession: (agent: string) => void;
  onSetSession: (agent: string, sessionId: string) => void;
  onTestApproval: () => void;
  onOpenVoices: () => void;
  onOpenHackathons: () => void;
  onScrapeHackathons: () => void;
  hackathonCount: number;
  onClose: () => void;
}

/** Command palette (^p palette in footer) exposing original HeyAgent CLI utilities: doctor, sessions, config, and settings. */
export function PaletteModal({
  color,
  agents,
  settings,
  speechOutEnabled,
  onToggleSpeechOut,
  onUpdateSettings,
  onResetSession,
  onSetSession,
  onTestApproval,
  onOpenVoices,
  onOpenHackathons,
  onScrapeHackathons,
  hackathonCount,
  onClose,
}: PaletteModalProps) {
  const [tab, setTab] = useState<Tab>("actions");
  const [doctor, setDoctor] = useState<DoctorReport | null>(null);
  const [customSession, setCustomSession] = useState<Record<string, string>>({});

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        onClose();
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [onClose]);

  useEffect(() => {
    if (tab === "doctor" && !doctor) {
      fetch("/api/doctor")
        .then((r) => r.json())
        .then((d: DoctorReport) => setDoctor(d))
        .catch(() => {});
    }
  }, [tab, doctor]);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-[#05070b]/80 p-4"
      onClick={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="HeyAgent command palette"
        className="w-full max-w-[700px] max-h-[84vh] flex flex-col border rounded-[4px] bg-[#11151f] px-5 py-4 shadow-2xl"
        style={{ borderColor: color }}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between border-b border-[#1f2533] pb-2.5 mb-3">
          <div className="flex items-center gap-1.5 text-[12.5px]">
            {(
              [
                ["actions", "commands"],
                ["sessions", "sessions"],
                ["doctor", "doctor"],
                ["config", "config.toml"],
              ] as [Tab, string][]
            ).map(([id, label]) => (
              <button
                key={id}
                type="button"
                onClick={() => setTab(id)}
                className={`px-2.5 py-1 rounded-[2px] cursor-pointer transition-colors ${
                  tab === id
                    ? "font-bold text-[#0b0e14]"
                    : "text-[#94a3b8] hover:bg-[#1f2636]"
                }`}
                style={tab === id ? { backgroundColor: color } : undefined}
              >
                {label}
              </button>
            ))}
          </div>
          <button
            type="button"
            onClick={onClose}
            className="text-[12px] text-[#6b7280] hover:text-[#e5e7eb] cursor-pointer"
          >
            esc close
          </button>
        </div>

        <div className="flex-1 min-h-0 overflow-y-auto tui-scroll pr-1">
          {tab === "actions" && (
            <div className="space-y-2 text-[12.5px]">
              <button
                type="button"
                onClick={() => {
                  onClose();
                  onOpenHackathons();
                }}
                className="w-full flex items-center justify-between px-3 py-2 border border-[#252b3a] rounded-[3px] bg-[#161b27] hover:border-[#38bdf8] text-left cursor-pointer"
              >
                <div>
                  <div className="font-bold text-[#e5e7eb]">
                    Open Hackathons browser (^h)
                    {hackathonCount > 0 && (
                      <span className="ml-2 font-normal text-[#38bdf8] tabular-nums">
                        · {hackathonCount} cached
                      </span>
                    )}
                  </div>
                  <div className="text-[#6b7280] text-[11.5px]">
                    Filter upcoming events across Unstop, Devfolio, Devpost, Reskilll, HackerEarth, Hack2skill, HackIndia, Commudle &amp; custom sites
                  </div>
                </div>
                <span className="text-[#6b7280] whitespace-nowrap ml-3">open ▸</span>
              </button>

              <button
                type="button"
                onClick={() => {
                  onClose();
                  onScrapeHackathons();
                }}
                className="w-full flex items-center justify-between px-3 py-2 border border-[#252b3a] rounded-[3px] bg-[#161b27] hover:border-[#34d399] text-left cursor-pointer"
              >
                <div>
                  <div className="font-bold text-[#34d399]">
                    Scrape upcoming hackathons (/scrape)
                  </div>
                  <div className="text-[#6b7280] text-[11.5px]">
                    Pull live public listings without API keys and summarize aloud
                  </div>
                </div>
                <span className="text-[#6b7280] whitespace-nowrap ml-3">run ▸</span>
              </button>

              <button
                type="button"
                onClick={() => {
                  onClose();
                  onTestApproval();
                }}
                className="w-full flex items-center justify-between px-3 py-2 border border-[#252b3a] rounded-[3px] bg-[#161b27] hover:border-[#fbbf24] text-left cursor-pointer"
              >
                <div>
                  <div className="font-bold text-[#fbbf24]">
                    Test Claude Code PreToolUse voice approval
                  </div>
                  <div className="text-[#6b7280] text-[11.5px]">
                    Triggers the “run npm install date-fns” approval modal (Y / A / N or voice)
                  </div>
                </div>
                <span className="text-[#6b7280]">run ▸</span>
              </button>

              <button
                type="button"
                onClick={() => {
                  onClose();
                  onOpenVoices();
                }}
                className="w-full flex items-center justify-between px-3 py-2 border border-[#252b3a] rounded-[3px] bg-[#161b27] hover:border-[#4f8df7] text-left cursor-pointer"
              >
                <div>
                  <div className="font-bold text-[#e5e7eb]">Pick voice for selected agent</div>
                  <div className="text-[#6b7280] text-[11.5px]">
                    Browse and preview all 14 curated Kokoro voices (^o)
                  </div>
                </div>
                <span className="text-[#6b7280]">open ▸</span>
              </button>

              <div className="pt-2 text-[11px] uppercase tracking-wider text-[#6b7280]">
                Runtime toggles
              </div>

              <label className="flex items-center justify-between px-3 py-2 border border-[#252b3a] rounded-[3px] cursor-pointer hover:bg-[#161b27]">
                <span>
                  <span className="text-[#e5e7eb] font-medium">Spoken TTS replies</span>
                  <span className="block text-[11.5px] text-[#6b7280]">
                    Read agent replies aloud with Web SpeechSynthesis
                  </span>
                </span>
                <input
                  type="checkbox"
                  checked={speechOutEnabled}
                  onChange={onToggleSpeechOut}
                  className="accent-[#4f8df7] w-4 h-4 cursor-pointer"
                />
              </label>

              <label className="flex items-center justify-between px-3 py-2 border border-[#252b3a] rounded-[3px] cursor-pointer hover:bg-[#161b27]">
                <span>
                  <span className="text-[#e5e7eb] font-medium">Voice approvals (Claude Code)</span>
                  <span className="block text-[11.5px] text-[#6b7280]">
                    Ask before running non-safe commands or editing files
                  </span>
                </span>
                <input
                  type="checkbox"
                  checked={settings.approvals === "voice"}
                  onChange={(e) =>
                    onUpdateSettings({ approvals: e.target.checked ? "voice" : "off" })
                  }
                  className="accent-[#fbbf24] w-4 h-4 cursor-pointer"
                />
              </label>

              <label className="flex items-center justify-between px-3 py-2 border border-[#252b3a] rounded-[3px] cursor-pointer hover:bg-[#161b27]">
                <span>
                  <span className="text-[#e5e7eb] font-medium">Wake &amp; sleep chimes</span>
                  <span className="block text-[11.5px] text-[#6b7280]">
                    Play soft two-note Web Audio earcons on call start/end
                  </span>
                </span>
                <input
                  type="checkbox"
                  checked={settings.chimes}
                  onChange={(e) => onUpdateSettings({ chimes: e.target.checked })}
                  className="accent-[#10b981] w-4 h-4 cursor-pointer"
                />
              </label>

              <label className="flex items-center justify-between px-3 py-2 border border-[#252b3a] rounded-[3px] cursor-pointer hover:bg-[#161b27]">
                <span>
                  <span className="text-[#e5e7eb] font-medium">Barge-in interrupt</span>
                  <span className="block text-[11.5px] text-[#6b7280]">
                    Stop speaking immediately when you start talking
                  </span>
                </span>
                <input
                  type="checkbox"
                  checked={settings.barge_in}
                  onChange={(e) => onUpdateSettings({ barge_in: e.target.checked })}
                  className="accent-[#e07a5f] w-4 h-4 cursor-pointer"
                />
              </label>
            </div>
          )}

          {tab === "sessions" && (
            <div className="space-y-2.5 text-[12px]">
              <div className="text-[#6b7280]">
                Each agent keeps one in-memory session (`heyagent sessions`). Reset or attach a session id below.
              </div>
              {agents.map((a) => (
                <div
                  key={a.name}
                  className="border border-[#252b3a] rounded-[3px] bg-[#0b0e14] p-2.5 space-y-2"
                >
                  <div className="flex items-center justify-between">
                    <div>
                      <span className="font-bold text-[#e5e7eb]">{a.label}</span>{" "}
                      <span className="text-[#6b7280]">({a.type})</span>
                    </div>
                    <div className="flex items-center gap-2">
                      <span className="text-[#6b7280]">
                        {a.session?.turns ?? 0} turns
                      </span>
                      <button
                        type="button"
                        onClick={() => onResetSession(a.name)}
                        className="px-2 py-0.5 border border-[#334155] text-[#e5e7eb] hover:bg-[#1f2636] rounded-[2px] cursor-pointer"
                      >
                        reset
                      </button>
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    <input
                      type="text"
                      value={customSession[a.name] ?? a.session?.session_id ?? ""}
                      onChange={(e) =>
                        setCustomSession((prev) => ({ ...prev, [a.name]: e.target.value }))
                      }
                      placeholder="new session (auto-generated on first turn)"
                      className="flex-1 bg-[#11151f] border border-[#252b3a] rounded-[2px] px-2 py-1 text-[11.5px] text-[#e5e7eb] focus:outline-none focus:border-[#4f8df7]"
                    />
                    <button
                      type="button"
                      onClick={() => {
                        const val = (customSession[a.name] ?? "").trim();
                        if (val) onSetSession(a.name, val);
                      }}
                      className="px-2 py-1 border border-[#334155] text-[#94a3b8] hover:text-[#e5e7eb] rounded-[2px] cursor-pointer"
                    >
                      set
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}

          {tab === "doctor" && (
            <div className="text-[12px] space-y-3 font-mono">
              {!doctor ? (
                <div className="text-[#6b7280]">Running heyagent doctor…</div>
              ) : (
                <>
                  <div className="text-[#e5e7eb]">
                    HeyAgent {doctor.version}, {doctor.runtime}
                    <div className="text-[#6b7280]">{doctor.mode}</div>
                  </div>
                  <div className="space-y-1">
                    {doctor.checks.map((c) => (
                      <div key={c.label} className="flex items-start gap-2">
                        <span className={c.ok ? "text-[#22c55e]" : "text-[#6b7280]"}>
                          [{c.ok ? "x" : " "}]
                        </span>
                        <div>
                          <span className="text-[#e5e7eb]">{c.label}</span>
                          <span className="text-[#6b7280]"> — {c.detail}</span>
                        </div>
                      </div>
                    ))}
                  </div>
                  <div>
                    <div className="text-[#94a3b8] mb-1">Agents:</div>
                    <div className="space-y-1">
                      {doctor.agents.map((a) => (
                        <div key={a.name} className="flex items-start gap-2">
                          <span className={a.ok ? "text-[#22c55e]" : "text-[#ef4444]"}>
                            [{a.ok ? "x" : " "}]
                          </span>
                          <div>
                            <span className="text-[#e5e7eb]">{a.name}</span>{" "}
                            <span className="text-[#6b7280]">
                              ({a.type}, voice={a.voice}): {a.detail}
                            </span>
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                </>
              )}
            </div>
          )}

          {tab === "config" && (
            <pre className="m-0 p-3 rounded-[3px] bg-[#0b0e14] border border-[#252b3a] text-[11.5px] text-[#cbd5e1] overflow-x-auto leading-relaxed">
              {CONFIG_TEMPLATE}
            </pre>
          )}
        </div>
      </div>
    </div>
  );
}

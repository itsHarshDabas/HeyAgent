import { useEffect, useRef } from "react";
import {
  agentColor,
  AgentInfo,
  mix,
  PANEL,
  PANEL_2,
  TYPE_ICONS,
} from "../shared/heyagent.ts";

export type LogEntry =
  | {
      id: string;
      kind: "system";
      icon: string;
      message: string;
      color: string;
    }
  | {
      id: string;
      kind: "activity";
      agent: string;
      text: string;
    }
  | {
      id: string;
      kind: "bubble";
      role: "user" | "agent";
      agent: string;
      text: string;
      ts: number;
      seconds?: number;
      queued?: boolean;
      action?: { kind: "open_hackathons"; label: string };
    };

interface TranscriptLogProps {
  entries: LogEntry[];
  agents: AgentInfo[];
  onAction?: (kind: "open_hackathons") => void;
}

function formatStamp(ts: number): string {
  const d = new Date(ts * 1000);
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  return `${hh}:${mm}`;
}

export function TranscriptLog({ entries, agents, onAction }: TranscriptLogProps) {
  const endRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [entries.length]);

  const infoOf = (name: string) => {
    const idx = agents.findIndex((a) => a.name === name);
    const info = idx >= 0 ? agents[idx] : undefined;
    return {
      label: info?.label ?? name,
      color: info ? agentColor(info, idx) : "#7c8aa5",
      icon: TYPE_ICONS[info?.type ?? ""] ?? "●",
    };
  };

  return (
    <div className="flex-1 min-h-0 overflow-y-auto tui-scroll border border-[#252b3a] rounded-[4px] bg-[#11151f] px-3 py-2.5 space-y-2.5">
      {entries.map((entry) => {
        if (entry.kind === "system") {
          return (
            <div key={entry.id} className="flex items-center gap-2 py-0.5 select-none">
              <div className="flex-1 h-px bg-[#1f2533]" />
              <span className="text-[12px] whitespace-nowrap" style={{ color: entry.color }}>
                {entry.icon} {entry.message}
              </span>
              <div className="flex-1 h-px bg-[#1f2533]" />
            </div>
          );
        }

        if (entry.kind === "activity") {
          const { color } = infoOf(entry.agent);
          return (
            <div key={entry.id} className="pl-3 text-[12px] leading-snug text-[#6b7280]">
              <span className="font-bold mr-1.5" style={{ color }}>
                ›
              </span>
              {entry.text}
            </div>
          );
        }

        const stamp = formatStamp(entry.ts);
        const { label, color, icon } = infoOf(entry.agent);

        if (entry.role === "user") {
          return (
            <div key={entry.id} className="flex justify-end pt-1 pb-1">
              <div
                className="relative max-w-[78%] min-w-[210px] border border-[#334155] rounded-[4px] px-3 py-2 text-[#e5e7eb] whitespace-pre-wrap break-words"
                style={{ backgroundColor: PANEL_2 }}
              >
                <span
                  className="absolute -top-[9px] right-2.5 px-1.5 text-[11.5px] leading-none whitespace-nowrap"
                  style={{ backgroundColor: PANEL_2 }}
                >
                  <span className="font-bold text-[#94a3b8]">You</span>
                  <span className="text-[#6b7280]"> → {label}</span>
                </span>
                <div className="text-[13px]">{entry.text}</div>
                <span
                  className="absolute -bottom-[8px] right-2.5 px-1.5 text-[11px] leading-none text-[#6b7280]"
                  style={{ backgroundColor: PANEL_2 }}
                >
                  {stamp}
                  {entry.queued ? " · queued" : ""}
                </span>
              </div>
            </div>
          );
        }

        const bubbleBg = mix(PANEL, color, 0.07);
        const bubbleBorder = mix(PANEL, color, 0.8);
        const secs = entry.seconds !== undefined ? ` · ${entry.seconds}s` : "";

        return (
          <div key={entry.id} className="flex justify-start pt-1 pb-1">
            <div
              className="relative max-w-[78%] min-w-[210px] border rounded-[4px] px-3 py-2 text-[#e5e7eb] whitespace-pre-wrap break-words"
              style={{ backgroundColor: bubbleBg, borderColor: bubbleBorder }}
            >
              <span
                className="absolute -top-[9px] left-2.5 px-1.5 text-[11.5px] font-bold leading-none whitespace-nowrap"
                style={{ backgroundColor: bubbleBg, color }}
              >
                {icon} {label}
              </span>
              <div className="text-[13px]">{entry.text}</div>
              {entry.action && onAction && (
                <div className="mt-2 mb-1">
                  <button
                    type="button"
                    onClick={() => onAction(entry.action!.kind)}
                    className="h-6 px-2.5 rounded-[2px] border text-[11.5px] font-medium whitespace-nowrap cursor-pointer transition-colors hover:brightness-110"
                    style={{
                      borderColor: color,
                      backgroundColor: mix(PANEL, color, 0.14),
                      color: "#e5e7eb",
                    }}
                  >
                    {entry.action.label} →
                  </button>
                </div>
              )}
              <span
                className="absolute -bottom-[8px] left-2.5 px-1.5 text-[11px] leading-none text-[#6b7280]"
                style={{ backgroundColor: bubbleBg }}
              >
                {stamp}
                {secs}
              </span>
            </div>
          </div>
        );
      })}
      <div ref={endRef} />
    </div>
  );
}

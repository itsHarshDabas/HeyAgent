import { useEffect, useState } from "react";
import { voiceDisplayName } from "../shared/heyagent.ts";

interface VoiceModalProps {
  voices: Record<string, string>;
  agentName: string;
  agentLabel: string;
  currentVoice: string;
  color: string;
  onPreview: (voiceId: string) => void;
  onSave: (voiceId: string) => void;
  onClose: () => void;
}

/** Exact replica of tui.py:VoiceScreen (docs/tui-voices.png) */
export function VoiceModal({
  voices,
  agentLabel,
  currentVoice,
  color,
  onPreview,
  onSave,
  onClose,
}: VoiceModalProps) {
  const items = Object.entries(voices);
  const initialIndex = Math.max(
    0,
    items.findIndex(([id]) => id === currentVoice)
  );
  const [highlight, setHighlight] = useState(initialIndex);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        onClose();
      } else if (e.key === "ArrowDown" || e.key === "j") {
        e.preventDefault();
        setHighlight((i) => (i + 1) % items.length);
      } else if (e.key === "ArrowUp" || e.key === "k") {
        e.preventDefault();
        setHighlight((i) => (i - 1 + items.length) % items.length);
      } else if (e.key === "Enter") {
        e.preventDefault();
        const vid = items[highlight]?.[0];
        if (vid) onPreview(vid);
      } else if (e.key.toLowerCase() === "s") {
        e.preventDefault();
        const vid = items[highlight]?.[0];
        if (vid) onSave(vid);
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [highlight, items, onClose, onPreview, onSave]);

  const selectedId = items[highlight]?.[0] ?? currentVoice;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-[#05070b]/80 p-4"
      onClick={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label={`Pick a voice for ${agentLabel}`}
        className="w-full max-w-[680px] max-h-[82vh] flex flex-col border rounded-[4px] bg-[#11151f] px-5 py-4 shadow-2xl"
        style={{ borderColor: color }}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="mb-3">
          <div className="text-[14px] text-[#e5e7eb]">
            Pick a voice for{" "}
            <span className="font-bold" style={{ color }}>
              {agentLabel}
            </span>
          </div>
          <div className="text-[12px] text-[#6b7280]">
            Local Kokoro voices, mapped to browser SpeechSynthesis.
          </div>
        </div>

        <div className="flex-1 min-h-0 overflow-y-auto tui-scroll space-y-0.5 pr-1">
          {items.map(([vid, desc], idx) => {
            const accent = vid.startsWith("a") ? "US" : vid.startsWith("b") ? "UK" : "··";
            const name = voiceDisplayName(vid);
            const isCurrent = vid === currentVoice;
            const isActive = idx === highlight;

            return (
              <button
                key={vid}
                type="button"
                onClick={() => {
                  setHighlight(idx);
                  onPreview(vid);
                }}
                onDoubleClick={() => onSave(vid)}
                className={`w-full flex items-center gap-2 px-2 py-1 text-left text-[12.5px] rounded-[2px] cursor-pointer transition-colors ${
                  isActive ? "bg-[#1f2636]" : "bg-[#11151f] hover:bg-[#161b27]"
                }`}
              >
                <span className="font-bold w-3 shrink-0" style={{ color }}>
                  ▸
                </span>
                <span className="font-bold text-[#e5e7eb] w-[90px] shrink-0">
                  {name}
                </span>
                <span className="px-1.5 py-0 text-[11px] font-bold bg-[#6b7280] text-[#0b0e14] rounded-[1px] shrink-0">
                  {accent}
                </span>
                <span className="text-[#6b7280] truncate flex-1 ml-1">{desc}</span>
                {isCurrent && (
                  <span className="font-bold text-[12px] shrink-0" style={{ color }}>
                    ✓ current
                  </span>
                )}
              </button>
            );
          })}
        </div>

        <div className="mt-4 pt-2 border-t border-[#1f2533] flex flex-wrap items-center justify-between gap-2 text-[12px] text-[#6b7280]">
          <span>↑↓ browse &nbsp; ⏎ preview &nbsp; s use this voice &nbsp; esc close</span>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => onPreview(selectedId)}
              className="px-2.5 py-1 border border-[#334155] text-[#e5e7eb] hover:bg-[#1f2636] rounded-[2px] cursor-pointer"
            >
              Preview
            </button>
            <button
              type="button"
              onClick={() => onSave(selectedId)}
              className="px-2.5 py-1 font-bold text-[#0b0e14] rounded-[2px] cursor-pointer"
              style={{ backgroundColor: color }}
            >
              Use {voiceDisplayName(selectedId)}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

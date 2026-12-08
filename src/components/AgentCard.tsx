import {
  agentColor,
  AgentInfo,
  EngineState,
  mix,
  PANEL,
  STATE_LABEL,
  TYPE_ICONS,
} from "../shared/heyagent.ts";

interface AgentCardProps {
  info: AgentInfo;
  index: number;
  selected: boolean;
  liveState: EngineState | null;
  onSelect: (name: string) => void;
}

/** Exact Textual AgentCard replica with border-embedded title and live pulsing subtitle. */
export function AgentCard({
  info,
  index,
  selected,
  liveState,
  onSelect,
}: AgentCardProps) {
  const color = agentColor(info, index);
  const icon = TYPE_ICONS[info.type] ?? "●";
  const available = info.available;
  const turns = info.session?.turns ?? 0;
  const sid = info.session?.session_id ?? "";
  const wake = info.wake_words?.[0] ?? info.name;

  const isLive = liveState !== null;
  const borderColor = isLive ? color : selected ? color : "#252b3a";
  const bg = isLive
    ? mix(PANEL, color, 0.1)
    : selected
      ? mix(PANEL, color, 0.06)
      : PANEL;

  return (
    <button
      type="button"
      onClick={() => onSelect(info.name)}
      className={`relative w-full text-left rounded-[4px] px-3 pt-2.5 pb-2 transition-colors cursor-pointer focus:outline-none ${
        isLive ? "border-2" : "border"
      }`}
      style={{
        borderColor,
        backgroundColor: bg,
      }}
    >
      {/* Top embedded border title */}
      <span
        className="absolute -top-[9px] left-2.5 px-1.5 text-[12px] font-bold leading-none rounded-[2px]"
        style={{ backgroundColor: bg, color }}
      >
        {icon} {info.label}
      </span>

      {/* Card body */}
      <div className="text-[12.5px] leading-[1.4]">
        <div className="text-[#6b7280]">
          “hey{" "}
          <span className="font-bold" style={{ color: available ? color : "#4b5563" }}>
            {wake}
          </span>
          ”
        </div>
        <div className="text-[#6b7280] truncate">
          voice{" "}
          <span className={available ? "text-[#e5e7eb]" : "text-[#4b5563]"}>
            {info.voice || "default"}
          </span>
          {" · "}
          <span className="font-bold" style={{ color: available ? color : "#4b5563" }}>
            {turns}
          </span>
          {` turn${turns === 1 ? "" : "s"}`}
        </div>
        {sid && (
          <div className="text-[#4b5563] text-[11.5px] pl-2 truncate">
            {sid.length > 20 ? `${sid.slice(0, 20)}…` : sid}
          </div>
        )}
      </div>

      {/* Bottom-right embedded border subtitle */}
      {isLive ? (
        <span
          className="absolute -bottom-[8px] right-2.5 px-1.5 text-[11px] font-bold leading-none tui-pulse"
          style={{ backgroundColor: bg, color }}
        >
          ● LIVE · {(STATE_LABEL[liveState] ?? liveState).toLowerCase()}
        </span>
      ) : !available ? (
        <span
          className="absolute -bottom-[8px] right-2.5 px-1.5 text-[11px] leading-none text-[#ef4444]"
          style={{ backgroundColor: bg }}
        >
          not installed
        </span>
      ) : selected ? (
        <span
          className="absolute -bottom-[8px] right-2.5 px-1.5 text-[11px] leading-none"
          style={{ backgroundColor: bg, color }}
        >
          selected
        </span>
      ) : null}
    </button>
  );
}

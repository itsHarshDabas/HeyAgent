import { useMemo } from "react";
import { LOGO_FONT, mix, shift } from "../shared/heyagent.ts";

interface BlockLogoProps {
  color: string;
}

/** Renders the exact 3-row block-font "HEY AGENT" logo with hue-shifted horizontal gradient from tui.py. */
export function BlockLogo({ color }: BlockLogoProps) {
  const rows = useMemo(() => {
    const word = "HEY AGENT";
    const out = ["", "", ""];
    for (const ch of word) {
      const glyph = LOGO_FONT[ch] ?? LOGO_FONT[" "];
      for (let i = 0; i < 3; i++) {
        out[i] += glyph[i] + " ";
      }
    }
    const width = Math.max(1, out[0].length - 1);
    const end = shift(color, 45);
    return out.map((row) =>
      [...row].map((ch, x) => ({
        ch,
        col: mix(color, end, x / width),
      }))
    );
  }, [color]);

  return (
    <pre
      aria-label="HEY AGENT"
      className="select-none font-bold leading-[1.06] tracking-[0.02em] text-[13px] sm:text-[15px] m-0"
    >
      {rows.map((row, rIdx) => (
        <div key={rIdx} className="whitespace-pre">
          {row.map((cell, cIdx) => (
            <span key={cIdx} style={{ color: cell.ch === " " ? "transparent" : cell.col }}>
              {cell.ch}
            </span>
          ))}
        </div>
      ))}
    </pre>
  );
}

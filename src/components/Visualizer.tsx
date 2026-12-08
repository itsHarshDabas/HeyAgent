import { useEffect, useRef } from "react";
import { EngineState, mix, PANEL, shift } from "../shared/heyagent.ts";

interface VisualizerProps {
  state: EngineState;
  color: string;
  level: number;
}

/** Exact _amplitude math ported from tui.py:Visualizer */
function amplitude(state: EngineState, level: number, x: number, n: number, t: number): number {
  const center = 1 - Math.abs((x / Math.max(1, n - 1)) * 2 - 1);
  const env = 0.35 + 0.65 * Math.pow(center, 1.4);

  if (state === "idle" || state === "offline" || state === "muted") {
    return 0.05 + 0.05 * (0.5 + 0.5 * Math.sin(t * 1.3 + x * 0.25)) * env;
  }
  if (state === "listening" || state === "hearing" || state === "approval") {
    const wobble =
      0.5 + 0.5 * Math.sin(t * 9 + x * 0.8) * Math.sin(t * 4.3 + x * 0.31);
    const base = 0.1 + 0.06 * Math.sin(t * 2 + x * 0.4);
    const effectiveLevel =
      state === "hearing" ? Math.max(level, 0.45) : state === "approval" ? Math.max(level, 0.32) : level;
    return base + effectiveLevel * (0.55 + 0.45 * wobble) * env;
  }
  if (state === "thinking") {
    const pos = (Math.sin(t * 1.8) * 0.5 + 0.5) * (n - 1);
    const pos2 = (Math.sin(t * 1.8 + Math.PI) * 0.5 + 0.5) * (n - 1);
    const w = Math.max(2.0, n / 12);
    const p =
      Math.exp(-Math.pow(x - pos, 2) / (2 * w * w)) +
      0.6 * Math.exp(-Math.pow(x - pos2, 2) / (2 * w * w));
    return 0.08 + 0.85 * p;
  }
  if (state === "speaking") {
    const v = Math.abs(
      Math.sin(t * 7.1 + x * 0.9) * 0.7 +
        Math.sin(t * 2.9 + x * 0.37) * 0.5 +
        Math.sin(t * 11 + x * 1.7) * 0.3
    );
    const syll = 0.6 + 0.4 * Math.pow(Math.sin(t * 5.3), 2);
    return (0.22 + 0.78 * Math.min(1.0, v / 1.1) * syll) * env;
  }
  return 0.05;
}

/** Animated mirrored audio bars rendered with crisp segmented TUI blocks on Canvas. */
export function Visualizer({ state, color, level }: VisualizerProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const propsRef = useRef({ state, color, level });
  const smoothLevelRef = useRef(0);
  const phaseRef = useRef(Math.random() * 10);
  const t0Ref = useRef(performance.now());

  propsRef.current = { state, color, level };

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    let rafId = 0;

    const render = () => {
      const rect = canvas.getBoundingClientRect();
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const w = Math.max(120, Math.floor(rect.width));
      const h = Math.max(72, Math.floor(rect.height));
      if (canvas.width !== Math.floor(w * dpr) || canvas.height !== Math.floor(h * dpr)) {
        canvas.width = Math.floor(w * dpr);
        canvas.height = Math.floor(h * dpr);
      }

      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);

      const { state: st, color: col, level: rawLevel } = propsRef.current;
      const target = Math.min(1, rawLevel / 0.06);
      smoothLevelRef.current += (target - smoothLevelRef.current) * 0.25;

      const t = (performance.now() - t0Ref.current) / 1000 + phaseRef.current;
      const barCount = Math.max(20, Math.min(52, Math.floor(w / 18)));
      const slot = w / barCount;
      const barW = Math.max(4, Math.floor(slot * 0.52));
      const xOffset = (slot - barW) / 2;

      const topRows = 5;
      const bottomRows = 3;
      const totalRows = topRows + bottomRows;
      const rowH = h / totalRows;
      const baselineY = topRows * rowH;

      const endColor = shift(col, 50);

      for (let i = 0; i < barCount; i++) {
        const a = Math.max(
          0,
          Math.min(1, amplitude(st, smoothLevelRef.current, i, barCount, t))
        );
        const gradCol = mix(col, endColor, i / Math.max(1, barCount - 1));
        const x = i * slot + xOffset;

        // Upper bar divided into crisp brightness-stepped segments like tui.py
        const totalTopPx = a * (topRows * rowH);
        for (let r = 0; r < topRows; r++) {
          const segStart = r * rowH;
          const fillPx = Math.max(0, Math.min(rowH, totalTopPx - segStart));
          if (fillPx <= 0.5) continue;
          const bright = 0.55 + 0.45 * (r / Math.max(1, topRows - 1));
          ctx.fillStyle = mix(PANEL, gradCol, bright);
          const y = baselineY - segStart - fillPx;
          ctx.fillRect(x, y, barW, Math.max(1, fillPx - 0.3));
        }

        // Mirrored reflection (dimmer)
        const totalBotPx = a * (bottomRows * rowH);
        for (let r = 0; r < bottomRows; r++) {
          const segStart = r * rowH;
          const fillPx = Math.max(0, Math.min(rowH, totalBotPx - segStart));
          if (fillPx <= 0.8) continue;
          const fade = 0.35 * (1 - r / Math.max(1, bottomRows));
          ctx.fillStyle = mix(PANEL, gradCol, fade);
          const y = baselineY + segStart;
          ctx.fillRect(x, y, barW, Math.max(1, fillPx - 0.5));
        }
      }

      rafId = requestAnimationFrame(render);
    };

    rafId = requestAnimationFrame(render);
    return () => cancelAnimationFrame(rafId);
  }, []);

  return (
    <div className="w-full h-[108px] sm:h-[124px] px-1">
      <canvas ref={canvasRef} className="block w-full h-full" />
    </div>
  );
}

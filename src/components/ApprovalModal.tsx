import { useEffect } from "react";
import {
  AMBER,
  ApprovalDecision,
  ApprovalRequest,
  asRequest,
  GREEN,
  RED,
} from "../shared/heyagent.ts";

interface ApprovalModalProps {
  request: ApprovalRequest;
  color: string;
  onDecide: (decision: ApprovalDecision) => void;
}

/** Exact replica of tui.py:ApprovalScreen (docs/tui-approval.png) */
export function ApprovalModal({ request, color, onDecide }: ApprovalModalProps) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const k = e.key.toLowerCase();
      if (k === "y") {
        e.preventDefault();
        e.stopPropagation();
        onDecide("allow");
      } else if (k === "a") {
        e.preventDefault();
        e.stopPropagation();
        onDecide("always");
      } else if (k === "n" || e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        onDecide("deny");
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [onDecide]);

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-[#05070b]/70 p-4">
      <div
        role="alertdialog"
        aria-modal="true"
        aria-label={`${request.label} permission request`}
        className="w-full max-w-[640px] border-2 rounded-[2px] bg-[#11151f] px-6 py-5 shadow-2xl"
        style={{ borderColor: AMBER }}
      >
        <div className="text-[14px] leading-relaxed">
          <div>
            <span className="font-bold" style={{ color }}>
              ◉ {request.label}
            </span>{" "}
            <span className="text-[#e5e7eb]">wants to</span>
          </div>
          <div className="font-bold text-[#e5e7eb] text-[15px] mt-0.5">
            {asRequest(request.summary)}
          </div>
        </div>

        {request.detail && (
          <div className="relative mt-4 mb-5 border border-[#334155] rounded-[4px] bg-[#0b0e14] px-3.5 py-2.5">
            <span className="absolute -top-[9px] left-2.5 px-1.5 text-[11.5px] leading-none text-[#6b7280] bg-[#0b0e14]">
              {request.tool}
            </span>
            <pre className="m-0 text-[13px] text-[#e2e8f0] whitespace-pre-wrap break-all">
              {request.detail}
            </pre>
          </div>
        )}

        <div className="flex flex-wrap items-center gap-x-5 gap-y-2 mt-4">
          <button
            type="button"
            onClick={() => onDecide("allow")}
            className="inline-flex items-center gap-2 text-[13px] text-[#e5e7eb] hover:opacity-90 cursor-pointer"
          >
            <span
              className="px-2 py-0.5 font-bold text-[#0b0e14] text-[12px]"
              style={{ backgroundColor: GREEN }}
            >
              Y
            </span>
            Allow
          </button>

          <button
            type="button"
            onClick={() => onDecide("always")}
            className="inline-flex items-center gap-2 text-[13px] text-[#e5e7eb] hover:opacity-90 cursor-pointer"
          >
            <span
              className="px-2 py-0.5 font-bold text-[#0b0e14] text-[12px]"
              style={{ backgroundColor: AMBER }}
            >
              A
            </span>
            Always this call
          </button>

          <button
            type="button"
            onClick={() => onDecide("deny")}
            className="inline-flex items-center gap-2 text-[13px] text-[#e5e7eb] hover:opacity-90 cursor-pointer"
          >
            <span
              className="px-2 py-0.5 font-bold text-[#0b0e14] text-[12px]"
              style={{ backgroundColor: RED }}
            >
              N
            </span>
            Deny
          </button>
        </div>

        <div className="mt-2.5 text-[12px] italic text-[#6b7280]">
          …or just say “yes”, “no” or “yes, always”.
        </div>
      </div>
    </div>
  );
}

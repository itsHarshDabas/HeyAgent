"""Claude Code (`claude`) in print mode, streaming JSON, resumed by session id."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from heyagent import paths

from heyagent.agents.activity import describe_tool
from heyagent.agents.base import CliAgent


class ClaudeCodeAgent(CliAgent):
    type_name = "claude-code"
    default_command = "claude"

    def build_args(self, session_id: str | None) -> list[str]:
        args = [
            "-p",
            "--output-format",
            "stream-json",
            "--verbose",
            "--append-system-prompt",
            " ".join(self.prompt.split()),
        ]
        if session_id:
            args += ["--resume", session_id]
        if self.cfg.get("approvals", "voice") == "voice":
            args += ["--settings", str(self.approval_settings_file())]
        return args

    def extra_env(self) -> dict[str, str]:
        return {"HEYAGENT_APPROVAL_TIMEOUT": str(self.cfg.get("approval_timeout", 90))}

    @staticmethod
    def approval_settings_file() -> Path:
        """A settings file that adds HeyAgent's voice-approval hook (merged with your own settings)."""
        from heyagent.approve import HOOK_MATCHER

        python = Path(sys.executable).as_posix()
        settings = {
            "hooks": {
                "PreToolUse": [
                    {
                        "matcher": HOOK_MATCHER,
                        "hooks": [{"type": "command", "command": f'"{python}" -m heyagent.approve', "timeout": 300}],
                    }
                ]
            }
        }
        f = paths.data_dir() / "claude-voice-approvals.json"
        text = json.dumps(settings, indent=2)
        if not f.exists() or f.read_text(encoding="utf-8") != text:
            f.write_text(text, encoding="utf-8")
        return f

    def parse_line(self, obj: dict[str, Any], state: dict[str, Any]) -> str | None:
        kind = obj.get("type")
        if obj.get("session_id"):
            state["session_id"] = obj["session_id"]
        if kind == "assistant":
            content = (obj.get("message") or {}).get("content") or []
            for b in content:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    state["activity"](describe_tool(b.get("name", ""), b.get("input")))
            texts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
            text = " ".join(t for t in texts if t).strip()
            return text or None
        if kind == "result":
            if obj.get("is_error"):
                state["error"] = obj.get("result") or obj.get("subtype") or "error"
            # The final result repeats the last assistant text; keep it only if nothing streamed.
            if not state["spoken"] and isinstance(obj.get("result"), str):
                state["final"] = obj["result"]
        return None

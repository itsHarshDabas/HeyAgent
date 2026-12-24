"""OpenCode CLI (`opencode run --format json`), resumed with `--session <id>`."""

from __future__ import annotations

from typing import Any

from heyagent.agents.activity import describe_tool
from heyagent.agents.base import CliAgent
from heyagent.prompts import first_turn_wrapper


class OpenCodeAgent(CliAgent):
    type_name = "opencode"
    default_command = "opencode"
    chunk_joiner = ""  # text parts arrive as increments
    waits_for_prompt = True

    def build_args(self, session_id: str | None) -> list[str]:
        # No message argument: `opencode run` reads the whole prompt from stdin.
        args = ["run", "--format", "json"]
        if self.cfg.get("model"):
            args += ["--model", self.cfg["model"]]
        if self.cfg.get("agent"):
            args += ["--agent", self.cfg["agent"]]
        if session_id:
            args += ["--session", session_id]
        return args

    def build_input(self, text: str, session_id: str | None) -> str:
        return text if session_id else first_turn_wrapper(text, self.prompt)

    def parse_line(self, obj: dict[str, Any], state: dict[str, Any]) -> str | None:
        if obj.get("sessionID"):
            state["session_id"] = obj["sessionID"]
        kind = obj.get("type")
        if kind == "text":
            part = obj.get("part") or {}
            text = part.get("text") if isinstance(part, dict) else None
            return text or None
        if kind == "tool_use":
            part = obj.get("part") or {}
            st = part.get("state") or {}
            state["activity"](describe_tool(part.get("tool", ""), st.get("input") if isinstance(st, dict) else None))
            return None
        if kind == "error":
            err = obj.get("error")
            state["error"] = str(err.get("message") if isinstance(err, dict) else err or "opencode error")
        return None

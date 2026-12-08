"""Google Gemini CLI (`gemini`) headless with stream-json, resumed with `-r <session id>`."""

from __future__ import annotations

from typing import Any

from heyagent.agents.activity import describe_tool
from heyagent.agents.base import CliAgent
from heyagent.prompts import first_turn_wrapper


class GeminiAgent(CliAgent):
    type_name = "gemini"
    default_command = "gemini"
    chunk_joiner = ""

    def build_args(self, session_id: str | None) -> list[str]:
        # Piped stdin puts Gemini CLI in headless mode; the prompt arrives on stdin.
        args = ["--output-format", "stream-json"]
        if session_id:
            args += ["--resume", session_id]
        return args

    def build_input(self, text: str, session_id: str | None) -> str:
        return text if session_id else first_turn_wrapper(text, self.prompt)

    def parse_line(self, obj: dict[str, Any], state: dict[str, Any]) -> str | None:
        kind = obj.get("type")
        if kind == "init" and obj.get("session_id"):
            state["session_id"] = obj["session_id"]
        elif kind == "message" and obj.get("role") == "assistant":
            content = obj.get("content")
            if isinstance(content, str) and content:
                # Deltas are spoken as they come; the speaker joins them into sentences.
                return content
        elif kind == "tool_use":
            state["activity"](describe_tool(obj.get("tool_name", ""), obj.get("parameters")))
        elif kind == "error" and obj.get("severity") != "warning":
            state["error"] = str(obj.get("message") or "gemini error")
        elif kind == "result":
            if obj.get("status") == "error":
                err = obj.get("error")
                state["error"] = str(err.get("message") if isinstance(err, dict) else err)
        return None

"""Google Gemini CLI (`gemini`) headless with stream-json, resumed with `-r <session id>`."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from heyagent import paths
from heyagent.agents.acp import AcpAgent
from heyagent.agents.activity import describe_tool
from heyagent.agents.base import CliAgent
from heyagent.models import Model
from heyagent.permissions import APPROVE_ALL, ASK, OWN, READ_ONLY, READ_ONLY_REASON
from heyagent.prompts import first_turn_wrapper


# For Gemini CLI's policy engine, in the tier that wins over your own settings. Its own read-only mode,
# "plan", is not enough here: without a terminal it may leave that mode by itself.
READ_ONLY_POLICY = f"""# Written by HeyAgent. It is used only when you pick read-only there.
[[rule]]
toolName = "*"
decision = "deny"
priority = 900
denyMessage = {json.dumps(READ_ONLY_REASON)}

[[rule]]
toolName = ["read_file", "read_many_files", "list_directory", "glob", "grep_search", "google_web_search", "write_todos"]
decision = "allow"
priority = 950
"""


class GeminiAsking(AcpAgent):
    default_command = "gemini"
    local_sessions_apart = False
    sign_in = "Run `gemini` in a terminal and sign in."
    permission_flags = ("--approval-mode", "--allowed-tools")
    permission_switches = ("--yolo", "-y")
    acp_modes = {ASK: "default"}

    def build_args(self, session_id: str | None) -> list[str]:
        return ["--acp", *(["--model", self.model] if self.model else [])]


class GeminiAgent(CliAgent):
    type_name = "gemini"
    default_command = "gemini"
    chunk_joiner = ""
    usual_permission = (OWN, OWN)
    permission_flags = GeminiAsking.permission_flags
    permission_switches = GeminiAsking.permission_switches
    permission_notes = {READ_ONLY: "Reads and searches files. It can't run any command then, not even git status"}
    asks_through = GeminiAsking
    takes_computer = True

    def build_args(self, session_id: str | None) -> list[str]:
        # Piped stdin puts Gemini CLI in headless mode; the prompt arrives on stdin.
        args = ["--output-format", "stream-json"]
        if self.permission == READ_ONLY:
            args += ["--approval-mode", "default", "--admin-policy", str(self.read_only_file())]
        elif self.permission == APPROVE_ALL:
            args += ["--approval-mode", "yolo"]
        if self.model:
            args += ["--model", self.model]
        if session_id:
            args += ["--resume", session_id]
        return args

    @property
    def computer_use(self) -> bool:
        # Its read-only mode is a list of the tools it may use, and only in its usual way of running.
        return super().computer_use and self.permission != READ_ONLY

    @property
    def runs_asking(self) -> bool:
        return super().runs_asking or self.computer_use  # it takes a server only there

    @staticmethod
    def read_only_file() -> Path:
        f = paths.data_dir() / "gemini-read-only.toml"
        if not f.exists() or f.read_text(encoding="utf-8") != READ_ONLY_POLICY:
            f.write_text(READ_ONLY_POLICY, encoding="utf-8")
        return f

    def own_models(self) -> list[Model]:
        # The option, not `gemini models`: an older version would take those words as a message.
        try:
            rows = json.loads(self.query("--list-models", "--output-format", "json") or "[]")
        except ValueError:
            rows = []
        found = [Model(m["id"], m.get("displayName") or m["id"], m.get("description") or "")
                 for m in rows if isinstance(m, dict) and m.get("id")] if isinstance(rows, list) else []
        return found or [Model("pro", "Pro", "The most capable"), Model("flash", "Flash", "Faster"),
                         Model("flash-lite", "Flash-Lite", "The fastest")]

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

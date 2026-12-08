"""Cline CLI (`cline --json`), resumed with `--id <session id>`."""

from __future__ import annotations

import json
import subprocess
from typing import Any

from heyagent.agents.activity import describe_tool
from heyagent.agents.base import CliAgent
from heyagent.prompts import first_turn_wrapper

_ID_KEYS = ("taskId", "sessionId", "session_id", "task_id")


def _find_id(obj: Any) -> str | None:
    if isinstance(obj, dict):
        for k in _ID_KEYS:
            if isinstance(obj.get(k), str) and obj[k]:
                return obj[k]
        for v in obj.values():
            found = _find_id(v)
            if found:
                return found
    elif isinstance(obj, list):
        for v in obj:
            found = _find_id(v)
            if found:
                return found
    return None


class ClineAgent(CliAgent):
    type_name = "cline"
    default_command = "cline"

    def build_args(self, session_id: str | None) -> list[str]:
        # The prompt arrives on stdin; Cline runs headless when stdin is piped.
        args = ["--json", "-c", self.workdir]
        if session_id:
            args += ["--id", session_id]
        return args

    def build_input(self, text: str, session_id: str | None) -> str:
        return text if session_id else first_turn_wrapper(text, self.prompt)

    def parse_line(self, obj: dict[str, Any], state: dict[str, Any]) -> str | None:
        found = _find_id(obj)
        if found:
            state["session_id"] = found
        kind = obj.get("type")
        if kind == "run_result":
            if obj.get("finishReason") == "aborted":
                state["error"] = "the run was aborted"
            if isinstance(obj.get("text"), str) and obj["text"].strip():
                state["final"] = obj["text"]
        elif kind == "agent_event":
            ev = obj.get("event") or {}
            tool = ev.get("toolName") or ev.get("tool") or ev.get("name")
            if tool and ev.get("type") in ("tool_call", "tool_use", "tool_start", "tool_call_start"):
                state["activity"](describe_tool(str(tool), ev.get("input") or ev.get("args") or ev.get("parameters")))
            if ev.get("type") == "done" and isinstance(ev.get("text"), str) and not state["final"]:
                state["final"] = ev["text"]
        elif kind == "error":
            state["error"] = str(obj.get("message") or "cline error")
        return None

    def ask(self, text, on_chunk=None, on_activity=None):  # noqa: ANN001
        had_session = self.session_id
        reply = super().ask(text, on_chunk, on_activity)
        if not had_session and not self.session_id:
            # The id isn't always in the run output; ask Cline's history for the newest session.
            sid = self._latest_session_id()
            if sid:
                self.sessions.set(self.name, sid)
        return reply

    def _latest_session_id(self) -> str | None:
        exe = self.resolve_executable()
        if not exe:
            return None
        try:
            out = subprocess.run(
                [exe, "history", "--json", "--limit", "1"], capture_output=True, text=True, timeout=20,
                cwd=self.workdir, encoding="utf-8", errors="replace",
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return None
        for line in out.splitlines() or [out]:
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            found = _find_id(data)
            if not found and isinstance(data, (dict, list)):
                items = data if isinstance(data, list) else data.get("sessions") or data.get("items") or []
                if items and isinstance(items[0], dict) and isinstance(items[0].get("id"), str):
                    found = items[0]["id"]
            if found:
                return found
        return None

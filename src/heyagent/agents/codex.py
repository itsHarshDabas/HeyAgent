"""OpenAI Codex CLI (`codex exec --json`), resumed with `codex exec resume <id>`."""

from __future__ import annotations

import json
from typing import Any

from heyagent.agents.activity import describe_tool
from heyagent.agents.base import MESSAGE_END, CliAgent
from heyagent.models import Model, server_url
from heyagent.prompts import first_turn_wrapper


class CodexAgent(CliAgent):
    type_name = "codex"
    default_command = "codex"
    local_servers = ("ollama", "lmstudio")
    local_sessions_apart = True  # "Cannot change this thread's model provider on resume"
    waits_for_prompt = True

    def build_args(self, session_id: str | None) -> list[str]:
        args = ["exec", "--json", "--skip-git-repo-check"]
        server, name = self.local
        if server:
            args += ["-c", f"model_provider={server}"]
        if self.model:
            args += ["--model", name or self.model]
        if session_id:
            args += ["resume", session_id]
        args.append("-")  # read the prompt from stdin
        return args

    def extra_env(self) -> dict[str, str]:
        server = self.local[0]
        return {"CODEX_OSS_BASE_URL": f"{server_url(server, self.cfg.get('local_models'))}/v1"} if server else {}

    def own_models(self) -> list[Model]:
        try:
            rows = json.loads(self.query("debug", "models") or "{}").get("models") or []
        except (ValueError, AttributeError):
            return []
        rows = [m for m in rows if isinstance(m, dict) and m.get("slug") and m.get("visibility", "list") == "list"]
        rows.sort(key=lambda m: m.get("priority") or 0)
        return [Model(m["slug"], m.get("display_name") or m["slug"], m.get("description") or "") for m in rows]

    def build_input(self, text: str, session_id: str | None) -> str:
        # Codex has no system-prompt flag in exec mode, so the call instructions ride on turn one.
        return text if session_id else first_turn_wrapper(text, self.prompt)

    def parse_line(self, obj: dict[str, Any], state: dict[str, Any]) -> str | list[str] | None:
        kind = obj.get("type")
        if kind == "thread.started" and obj.get("thread_id"):
            state["session_id"] = obj["thread_id"]
        elif kind == "item.started":
            item = obj.get("item") or {}
            t = item.get("type")
            if t == "command_execution":
                state["activity"](describe_tool("bash", {"command": item.get("command")}))
            elif t == "file_change":
                changes = item.get("changes") or []
                path = changes[0].get("path") if changes and isinstance(changes[0], dict) else None
                state["activity"](describe_tool("edit", {"path": path}))
            elif t == "mcp_tool_call":
                state["activity"](f"Using {item.get('server', 'a tool')}: {item.get('tool', '')}".strip(": "))
            elif t == "web_search":
                state["activity"](describe_tool("web_search", {"query": item.get("query")}))
        elif kind == "item.completed":
            item = obj.get("item") or {}
            if item.get("type") == "agent_message" and item.get("text"):
                return [str(item["text"]).strip(), MESSAGE_END]
        elif kind in ("turn.failed", "error"):
            err = obj.get("error") or obj.get("message")
            if isinstance(err, dict):
                err = err.get("message")
            state["error"] = str(err or "codex error")
        return None

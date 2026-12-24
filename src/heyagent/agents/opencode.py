"""OpenCode CLI (`opencode run --format json`), resumed with `--session <id>`."""

from __future__ import annotations

import json
import os
import re
from typing import Any

from heyagent.agents.activity import describe_tool
from heyagent.agents.base import CliAgent
from heyagent.models import LOCAL_LABELS, Model, server_token, server_url
from heyagent.prompts import first_turn_wrapper


class OpenCodeAgent(CliAgent):
    type_name = "opencode"
    default_command = "opencode"
    chunk_joiner = ""  # text parts arrive as increments
    local_servers = ("ollama", "lmstudio")
    config_env = "OPENCODE_CONFIG_CONTENT"  # settings for one run, on top of your own files
    _back_to = ""  # the model to return to after another one was picked
    waits_for_prompt = True

    def build_args(self, session_id: str | None) -> list[str]:
        # No message argument: `opencode run` reads the whole prompt from stdin.
        args = ["run", "--format", "json"]
        server, name = self.local
        model = f"{server}/{name}" if server else self.model or (self._back_to if session_id else "")
        if model:
            args += ["--model", model]
        if self.cfg.get("agent"):
            args += ["--agent", self.cfg["agent"]]
        if session_id:
            args += ["--session", session_id]
        return args

    def extra_env(self) -> dict[str, str]:
        server, name = self.local
        if not server:
            return {}
        try:
            config = json.loads(os.environ.get(self.config_env) or "{}")
        except ValueError:
            config = {}
        config = config if isinstance(config, dict) else {}
        config.setdefault("provider", {})[server] = {
            "npm": "@ai-sdk/openai-compatible",
            "name": LOCAL_LABELS[server],
            "options": {"baseURL": f"{server_url(server, self.cfg.get('local_models'))}/v1",
                        "apiKey": server_token(server)},
            "models": {name: {"name": name}},
        }
        return {self.config_env: json.dumps(config)}

    def own_models(self) -> list[Model]:
        found = []
        for line in self.query("models").splitlines():
            line = line.strip()
            if re.fullmatch(r"[\w.-]+/\S+", line):
                provider, _, name = line.partition("/")
                found.append(Model(line, name, "", provider))
        return found

    def model_changes(self, model: str) -> str:
        """A session stays on the model it used last, so the way back to the default has to be known."""
        self._back_to = ""
        if model or self.cfg.get("model") or not self.session_id:
            return ""
        try:
            self._back_to = str(json.loads(self.query("debug", "config") or "{}").get("model") or "")
        except (ValueError, AttributeError):
            pass
        if self._back_to:
            return ""
        self.new_session()
        return f"{self.label} starts a new conversation, because the old one stays on the model it used."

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
            if isinstance(err, dict):
                data = err.get("data") if isinstance(err.get("data"), dict) else {}
                err = data.get("message") or err.get("message") or err.get("name")
            state["error"] = str(err or f"{self.label} error")
        return None


class KiloAgent(OpenCodeAgent):
    """Kilo Code CLI (`kilo run --format json`). It is built on OpenCode and speaks the same way."""

    type_name = "kilo"
    default_command = "kilo"
    config_env = "KILO_CONFIG_CONTENT"

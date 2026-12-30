"""The agent CLIs that HeyAgent drives over the Agent Client Protocol."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from heyagent import paths
from heyagent.agents.acp import AcpAgent
from heyagent.models import server_token, server_url, split_local
from heyagent.permissions import APPROVE_ALL, ASK, OWN, READ_ONLY

BOTH = ("ollama", "lmstudio")


class LocalAcpAgent(AcpAgent):
    local_servers = BOTH

    def server(self) -> tuple[str, str, str]:
        """(address with /v1, key, model name) of the local model in use, or three empty strings."""
        server, name = self.local
        if not server:
            return "", "", ""
        return f"{server_url(server, self.cfg.get('local_models'))}/v1", server_token(server), name


class CopilotAgent(LocalAcpAgent):
    type_name = "copilot"
    default_command = "copilot"
    sign_in = "Run `copilot login` in a terminal."
    permission_flags = ("--allow-tool", "--deny-tool", "--allow-url")
    permission_switches = ("--allow-all", "--allow-all-tools", "--allow-all-paths", "--allow-all-urls", "--yolo",
                           "--assisted-approval")
    permission_notes = {READ_ONLY: "Reads files. It can't run any command then, not even git status"}

    def build_args(self, session_id: str | None) -> list[str]:
        # These win over everything it was allowed before, also over what you allowed for one folder.
        return ["--acp", *(["--deny-tool=shell", "--deny-tool=write"] if self.permission == READ_ONLY else [])]

    def extra_env(self) -> dict[str, str]:
        url, key, name = self.server()
        return {"COPILOT_PROVIDER_BASE_URL": url, "COPILOT_PROVIDER_API_KEY": key, "COPILOT_PROVIDER_TYPE": "openai",
                "COPILOT_MODEL": name} if url else {}

    def parse_line(self, obj: dict[str, Any], state: dict[str, Any]) -> str | None:
        if obj.get("sessionUpdate") == "tool_call" and obj.get("toolCallId"):
            about = (obj.get("_meta") or {}).get("github.com/copilot") or {}
            self.saw_call(str(obj["toolCallId"]), str(about.get("agentId") or ""))
        return super().parse_line(obj, state)

    def helper_name(self, helper: str) -> str:
        """Over the protocol a subagent is only a number. What it is called is in the session's own file."""
        conn = self._conn
        home = Path(os.environ.get("COPILOT_HOME") or "~/.copilot").expanduser()
        file = home / "session-state" / (conn.session if conn else "") / "events.jsonl"
        for wait in (0.0, 0.15, 0.3):  # it may still have to write that
            time.sleep(wait)
            try:
                with file.open(encoding="utf-8") as f:
                    for line in f:
                        if '"subagent.started"' in line and helper in line:
                            event = json.loads(line)
                            if event.get("type") == "subagent.started" and event.get("agentId") == helper:
                                about = event.get("data") or {}
                                return str(about.get("agentDisplayName") or about.get("agentDescription") or "")
            except (OSError, ValueError, AttributeError):
                continue
        return ""


class QwenAgent(LocalAcpAgent):
    type_name = "qwen"
    default_command = "qwen"
    sign_in = "Run `qwen` in a terminal and pick how to sign in."
    permission_flags = ("--approval-mode",)
    permission_switches = ("--yolo", "-y")
    # Left alone it uses "auto", where a model decides which questions you get to hear.
    acp_modes = {ASK: "default", READ_ONLY: "plan", APPROVE_ALL: "yolo"}

    def build_args(self, session_id: str | None) -> list[str]:
        url, _, name = self.server()
        return ["--acp", *(["--auth-type", "openai", "--openai-base-url", url, "--model", name] if url else [])]

    def extra_env(self) -> dict[str, str]:
        url, key, _ = self.server()
        return {"OPENAI_API_KEY": key} if url else {}

    def local_value(self, server: str, name: str) -> str:
        return ""  # already said when it was started


class DroidAgent(LocalAcpAgent):
    type_name = "droid"
    default_command = "droid"
    acp_args = ("exec", "--output-format", "acp")
    permission_flags = ("--auto",)
    permission_switches = ("--skip-permissions-unsafe",)
    permission_notes = {READ_ONLY: "Uses Droid's own read-only level, and says no when Droid asks for more"}
    sign_in = "Run `droid` in a terminal and sign in, or set FACTORY_API_KEY."

    def build_args(self, session_id: str | None) -> list[str]:
        url, key, name = self.server()
        if not url:
            return list(self.acp_args)
        # Settings for this one process, on top of yours.
        file = paths.data_dir() / f"{self.name}-local-model.json"
        text = json.dumps({"customModels": [{
            "id": "custom:heyagent", "model": name, "displayName": name, "baseUrl": url, "apiKey": key,
            "provider": "generic-chat-completion-api", "maxOutputTokens": 16384}]}, indent=2)
        if not file.exists() or file.read_text(encoding="utf-8") != text:
            file.write_text(text, encoding="utf-8")
        return [*self.acp_args, "--settings", str(file), "--model", "custom:heyagent"]

    def local_value(self, server: str, name: str) -> str:
        return "custom:heyagent"


class OhMyPiAgent(LocalAcpAgent):
    type_name = "omp"
    default_command = "omp"
    acp_args = ("acp",)
    sign_in = "Run `omp` in a terminal and use /login."
    permission_flags = ("--approval-mode", "--tools")
    permission_switches = ("--auto-approve", "--no-tools")

    def build_args(self, session_id: str | None) -> list[str]:
        # Left alone it writes files without asking.
        return ["acp", *(["--approval-mode=always-ask"] if self.permission in (ASK, READ_ONLY) else [])]

    def extra_env(self) -> dict[str, str]:
        url, key, _ = self.server()
        if self.local[0] == "ollama":
            return {"OLLAMA_BASE_URL": url.removesuffix("/v1")}
        return {"LM_STUDIO_BASE_URL": url, "LM_STUDIO_API_KEY": key} if url else {}

    def local_value(self, server: str, name: str) -> str:
        return f"{'ollama' if server == 'ollama' else 'lm-studio'}/{name}"


class HermesAgent(LocalAcpAgent):
    type_name = "hermes"
    default_command = "hermes"
    acp_args = ("acp",)
    sign_in = "Run `hermes setup` in a terminal."
    permission_notes = {ASK: "Asks about edits and commands it finds dangerous. Other commands just run"}
    permission_missing = {READ_ONLY: "Hermes runs most commands without asking, so nobody could hold it to that"}
    acp_modes = {ASK: "default", APPROVE_ALL: "dont_ask"}

    def extra_env(self) -> dict[str, str]:
        # Its LM Studio connection is a plain OpenAI-style one, so Ollama is reached the same way.
        url, key, _ = self.server()
        return {"LM_BASE_URL": url, "LM_API_KEY": key} if url else {}

    def local_value(self, server: str, name: str) -> str:
        return f"lmstudio:{name}"


class DeepSeekHarnessAgent(LocalAcpAgent):
    type_name = "dsh"
    default_command = "dsh"
    acp_args = ("--profile", "acp")
    usual_permission = (OWN, OWN)
    permission_sticks = True
    sign_in = "Run `dsh web` and sign in on its Models page, or set DEEPSEEK_API_KEY."

    def build_args(self, session_id: str | None) -> list[str]:
        url, _, name = self.server()
        if not url:
            return list(self.acp_args)
        # All of the server's models: a conversation can't change to one that was not there when it began.
        there = [split_local(m.id) for m in self.local_models()]
        names = list(dict.fromkeys([n for server, n in there if server == self.local[0]] + [name]))
        file = paths.data_dir() / f"{self.name}-local-model.json"  # JSON is YAML too
        text = json.dumps([{"id": "llm-pi-ai", "config": {"providers": {"heyagent": {
            "displayName": "HeyAgent", "api": "openai-completions", "baseURL": url, "apiKeyEnv": "HEYAGENT_LOCAL_KEY",
            "models": [{"id": m} for m in names]}}}}], indent=2)
        if not file.exists() or file.read_text(encoding="utf-8") != text:
            file.write_text(text, encoding="utf-8")
        return ["--profile", "acp", "--patch", str(file)]

    def extra_env(self) -> dict[str, str]:
        url, key, _ = self.server()
        env = {"HEYAGENT_LOCAL_KEY": key} if url else {}
        level = {ASK: "read-only", READ_ONLY: "read-only", APPROVE_ALL: "danger-full-access"}.get(self.permission)
        return {**env, "DSH_PERMISSION_MODE": level} if level else env

    def local_value(self, server: str, name: str) -> str:
        return json.dumps(["heyagent", name], separators=(",", ":"))

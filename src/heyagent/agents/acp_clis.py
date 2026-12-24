"""The agent CLIs that HeyAgent drives over the Agent Client Protocol."""

from __future__ import annotations

import json

from heyagent import paths
from heyagent.agents.acp import AcpAgent
from heyagent.models import server_token, server_url, split_local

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

    def extra_env(self) -> dict[str, str]:
        url, key, name = self.server()
        return {"COPILOT_PROVIDER_BASE_URL": url, "COPILOT_PROVIDER_API_KEY": key, "COPILOT_PROVIDER_TYPE": "openai",
                "COPILOT_MODEL": name} if url else {}


class QwenAgent(LocalAcpAgent):
    type_name = "qwen"
    default_command = "qwen"
    sign_in = "Run `qwen` in a terminal and pick how to sign in."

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
        return {"HEYAGENT_LOCAL_KEY": key} if url else {}

    def local_value(self, server: str, name: str) -> str:
        return json.dumps(["heyagent", name], separators=(",", ":"))

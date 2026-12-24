"""Agent registry."""

from __future__ import annotations

from typing import Any

from heyagent.agents.acp_clis import (
    CopilotAgent, DeepSeekHarnessAgent, DroidAgent, HermesAgent, OhMyPiAgent, QwenAgent,
)
from heyagent.agents.anthropic_api import AnthropicAgent
from heyagent.agents.base import Agent, AgentError, CliAgent, TurnCancelled
from heyagent.agents.claude_code import ClaudeCodeAgent
from heyagent.agents.cline import ClineAgent
from heyagent.agents.codex import CodexAgent
from heyagent.agents.gemini import GeminiAgent
from heyagent.agents.opencode import KiloAgent, OpenCodeAgent
from heyagent.agents.openclaw import OpenClawAgent
from heyagent.agents.pi import PiAgent
from heyagent.sessions import SessionStore

AGENT_TYPES: dict[str, type[Agent]] = {
    "claude-code": ClaudeCodeAgent,
    "codex": CodexAgent,
    "gemini": GeminiAgent,
    "opencode": OpenCodeAgent,
    "kilo": KiloAgent,
    "cline": ClineAgent,
    "copilot": CopilotAgent,
    "qwen": QwenAgent,
    "droid": DroidAgent,
    "pi": PiAgent,
    "omp": OhMyPiAgent,
    "hermes": HermesAgent,
    "openclaw": OpenClawAgent,
    "dsh": DeepSeekHarnessAgent,
    "anthropic": AnthropicAgent,
}


def build_agents(cfg: dict[str, Any], sessions: SessionStore) -> dict[str, Agent]:
    agents: dict[str, Agent] = {}
    defaults = {
        "approvals": cfg.get("general", {}).get("approvals", "voice"),
        "approval_timeout": cfg.get("general", {}).get("approval_timeout", 90),
        "keep_ready": cfg.get("general", {}).get("keep_ready", True),
        "computer_use": cfg.get("computer_use", {}),
        "local_models": cfg.get("local_models", {}),
    }
    for name, acfg in cfg.get("agents", {}).items():
        acfg = {**defaults, **acfg}
        type_name = acfg.get("type", name)
        cls = AGENT_TYPES.get(type_name)
        if cls is None:
            raise ValueError(f"Unknown agent type '{type_name}' for agent '{name}'. Known: {', '.join(AGENT_TYPES)}")
        agent = cls(name, acfg, sessions)
        if acfg.get("only_if_installed") and not agent.check()[0]:
            continue
        agents[name] = agent
    return agents


__all__ = ["Agent", "AgentError", "CliAgent", "TurnCancelled", "AGENT_TYPES", "build_agents"]

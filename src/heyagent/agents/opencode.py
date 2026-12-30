"""OpenCode CLI (`opencode run --format json`), resumed with `--session <id>`."""

from __future__ import annotations

import json
import os
import re
from typing import Any

from heyagent import computer, paths
from heyagent.agents.acp import AcpAgent
from heyagent.agents.activity import describe_tool
from heyagent.agents.base import CliAgent
from heyagent.models import LOCAL_LABELS, Model, server_token, server_url
from heyagent.permissions import APPROVE_ALL, ASK, OWN, READ_ONLY
from heyagent.prompts import first_turn_wrapper


# What its agents may do, the last rule that fits wins. Files with secrets in them stay as careful as they
# are by default.
_LOOKING = {"read": {"*": "allow", "*.env": "deny", "*.env.*": "deny", "*.env.example": "allow"}, "grep": "allow",
            "glob": "allow", "list": "allow", "todowrite": "allow", "todoread": "allow"}
RULES = {
    ASK: {"*": "ask", **_LOOKING},
    READ_ONLY: {"*": "deny", **_LOOKING, "websearch": "allow"},
}
# An agent of our own, because the rules of the one you use would be added after ours.
AGENT = {ASK: "heyagent-ask", READ_ONLY: "heyagent-read-only"}


# OpenCode doesn't tell a server which subagent makes a call, but it does tell its plugins. A subagent works in a
# session of its own, under the one that started it.
PLUGIN = """// Written by HeyAgent, which uses it to give every subagent a cursor of its own.
const known = new Map()
export const HeyAgentHelpers = async ({ client }) => ({
  "tool.execute.before": async (input, output) => {
    if (!input.tool.startsWith("%s_") || !output.args || typeof output.args !== "object") return
    delete output.args.%s
    try {
      if (!known.has(input.sessionID)) {
        const session = (await client.session.get({ path: { id: input.sessionID } })).data
        if (!session) return
        const name = (session.title || session.agent || "").replace(/ \\(@.* subagent\\)$/, "")
        known.set(input.sessionID, session.parentID ? { id: input.sessionID, name } : null)
      }
      const helper = known.get(input.sessionID)
      if (helper) output.args.%s = helper
    } catch {}
  },
})
""" % (computer.SERVER, computer.HELPER, computer.HELPER)


def _plugin() -> str:
    f = paths.data_dir() / "opencode-helpers.js"
    if not f.exists() or f.read_text(encoding="utf-8") != PLUGIN:
        f.write_text(PLUGIN, encoding="utf-8")
    return f.resolve().as_uri()


class _Settings:
    """The settings for one run, on top of your own files."""

    config_env = "OPENCODE_CONFIG_CONTENT"

    def extra_env(self) -> dict[str, str]:
        server, name = self.local  # type: ignore[attr-defined]
        mode = self.permission  # type: ignore[attr-defined]
        if not server and mode not in RULES and not self.computer_use:  # type: ignore[attr-defined]
            return {}
        try:
            config = json.loads(os.environ.get(self.config_env) or "{}")
        except ValueError:
            config = {}
        config = config if isinstance(config, dict) else {}
        if server:
            config.setdefault("provider", {})[server] = {
                "npm": "@ai-sdk/openai-compatible",
                "name": LOCAL_LABELS[server],
                "options": {"baseURL": f"{server_url(server, self.cfg.get('local_models'))}/v1",  # type: ignore[attr-defined]
                            "apiKey": server_token(server)},
                "models": {name: {"name": name}},
            }
        rules = RULES.get(mode)
        if self.computer_use:  # type: ignore[attr-defined]
            # It asks you itself, so OpenCode doesn't have to, and it can wait as long as you need.
            config.setdefault("mcp", {})[computer.SERVER] = {
                "type": "local", "command": self.computer_gate(), "enabled": True, "timeout": 600_000,  # type: ignore[attr-defined]
                "environment": computer.env(self.cfg.get("computer_use"))}  # type: ignore[attr-defined]
            plugins = config.get("plugin")
            config["plugin"] = [*(plugins if isinstance(plugins, list) else []), _plugin()]
            rules = {**rules, f"{computer.SERVER}_*": "allow"} if rules else None
        if rules:
            config.setdefault("agent", {})[AGENT[mode]] = {"mode": "primary", "permission": rules}
            config["permission"] = rules  # for the helpers it starts
        return {self.config_env: json.dumps(config)}


class OpenCodeAsking(_Settings, AcpAgent):
    computer_in_session = False  # it is in the settings already
    default_command = "opencode"
    acp_args = ("acp",)
    local_sessions_apart = False
    permission_flags = ("--agent",)
    permission_switches = ("--auto",)
    sign_in = "Run `opencode auth login` in a terminal."
    acp_modes = {ASK: AGENT[ASK]}

    def local_value(self, server: str, name: str) -> str:
        return f"{server}/{name}"


class OpenCodeAgent(_Settings, CliAgent):
    type_name = "opencode"
    default_command = "opencode"
    takes_computer = True
    usual_permission = (OWN, OWN)
    permission_switches = ("--auto",)
    permission_notes = {READ_ONLY: "Reads and searches files. It can't run any command then, not even git status",
                        APPROVE_ALL: "Does everything without asking, except what you denied in its settings"}
    asks_through: type[CliAgent] = OpenCodeAsking
    chunk_joiner = ""  # text parts arrive as increments
    local_servers = ("ollama", "lmstudio")
    usual_agent = "build"  # the one it uses when you name none
    _own_agent = ""  # the one you named in its settings, once we looked
    _back_to = ""  # the model to return to after another one was picked
    waits_for_prompt = True

    def build_args(self, session_id: str | None) -> list[str]:
        # No message argument: `opencode run` reads the whole prompt from stdin.
        args = ["run", "--format", "json"]
        server, name = self.local
        model = f"{server}/{name}" if server else self.model or (self._back_to if session_id else "")
        if model:
            args += ["--model", model]
        if self.permission == READ_ONLY:
            args += ["--agent", AGENT[READ_ONLY]]
        elif self.cfg.get("agent"):
            args += ["--agent", self.cfg["agent"]]
        elif session_id and self.sessions.info(self.session_key).get("permission"):
            args += ["--agent", self._agent_before()]  # it would stay on ours
        if self.permission == APPROVE_ALL:
            args.append("--auto")
        if session_id:
            args += ["--session", session_id]
        return args

    def _agent_before(self) -> str:
        if not self._own_agent:
            self._own_agent = str(self._settings().get("default_agent") or self.usual_agent)
        return self._own_agent

    def _settings(self) -> dict[str, Any]:
        try:
            found = json.loads(self.query("debug", "config") or "{}")
        except ValueError:
            return {}
        return found if isinstance(found, dict) else {}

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
        self._back_to = str(self._settings().get("model") or "")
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


class KiloAsking(OpenCodeAsking):
    default_command = "kilo"
    config_env = "KILO_CONFIG_CONTENT"
    sign_in = "Run `kilo auth login` in a terminal."


class KiloAgent(OpenCodeAgent):
    """Kilo Code CLI (`kilo run --format json`). It is built on OpenCode and speaks the same way."""

    type_name = "kilo"
    asks_through = KiloAsking
    usual_agent = "code"
    default_command = "kilo"
    config_env = "KILO_CONFIG_CONTENT"

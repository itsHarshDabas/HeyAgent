"""Pi (`pi --mode json`), one process per turn on the same session.

Pi runs every tool without asking anyone. HeyAgent gives it a small extension that asks you out loud
first, and that adds the model of this computer you picked.
"""

from __future__ import annotations

import json
import sys
import uuid
from typing import Any

from heyagent import paths
from heyagent.agents.activity import describe_tool
from heyagent.agents.base import MESSAGE_END, CliAgent
from heyagent.approve import READ_ONLY_REASON
from heyagent.models import Model, server_token, server_url
from heyagent.permissions import APPROVE_ALL, ASK, READ_ONLY

EXTENSION = r"""// Written by HeyAgent. It is used only when HeyAgent starts Pi.
import { spawn } from "node:child_process";

const names = { bash: "Bash", edit: "Edit", write: "Write", powershell: "PowerShell" };
const quiet = new Set(["read", "grep", "find", "ls"]);

function ask(call) {
  return new Promise((done) => {
    const [program, ...args] = JSON.parse(process.env.HEYAGENT_ASK);
    const p = spawn(program, args, { stdio: ["pipe", "pipe", "ignore"], windowsHide: true });
    let out = "";
    p.stdout.on("data", (d) => (out += d));
    p.on("error", () => done(null));
    p.on("close", () => {
      try { done(JSON.parse(out).hookSpecificOutput); } catch { done(null); }
    });
    p.stdin.on("error", () => {});
    p.stdin.end(JSON.stringify(call));
  });
}

export default function (pi) {
  if (process.env.HEYAGENT_LOCAL_MODEL) {
    pi.registerProvider("heyagent", {
      name: "HeyAgent", baseUrl: process.env.HEYAGENT_LOCAL_URL, apiKey: "$HEYAGENT_LOCAL_KEY",
      api: "openai-completions",
      models: [{
        type: "chat", id: process.env.HEYAGENT_LOCAL_MODEL, name: process.env.HEYAGENT_LOCAL_MODEL,
        reasoning: false, input: ["text"], cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
        contextWindow: 64000, maxTokens: 8192,
      }],
    });
  }
  const readOnly = process.env.HEYAGENT_READ_ONLY;
  if (!process.env.HEYAGENT_ASK && !readOnly) return;
  pi.on("tool_call", async (event) => {
    if (quiet.has(event.toolName)) return;
    if (readOnly) return { block: true, reason: readOnly };
    const input = { ...event.input, file_path: event.input?.path };
    const answer = await ask({ tool_name: names[event.toolName] ?? event.toolName, tool_input: input });
    if (answer?.permissionDecision === "allow") return;
    return { block: true, reason: answer?.permissionDecisionReason ?? "HeyAgent could not ask the user." };
  });
}
"""


class PiAgent(CliAgent):
    type_name = "pi"
    default_command = "pi"
    chunk_joiner = ""
    local_servers = ("ollama", "lmstudio")
    usual_permission = (ASK, APPROVE_ALL)  # by itself it never asks
    permission_notes = {READ_ONLY: "Reads and searches files. It can't run any command then, not even git status"}

    def build_args(self, session_id: str | None) -> list[str]:
        self._sid = session_id or str(uuid.uuid4())
        file = paths.data_dir() / "pi-heyagent.js"
        if not file.exists() or file.read_text(encoding="utf-8") != EXTENSION:
            file.write_text(EXTENSION, encoding="utf-8")
        args = ["--print", "--mode", "json", "--session-id", self._sid, "--extension", str(file),
                "--append-system-prompt", " ".join(self.prompt.split())]
        name = self.local[1]
        if self.model:
            args += ["--model", f"heyagent/{name}" if name else self.model]
        return args

    def extra_env(self) -> dict[str, str]:
        env = {}
        server, name = self.local
        if server:
            env = {"HEYAGENT_LOCAL_URL": f"{server_url(server, self.cfg.get('local_models'))}/v1",
                   "HEYAGENT_LOCAL_KEY": server_token(server), "HEYAGENT_LOCAL_MODEL": name}
        if self.permission == READ_ONLY:
            env["HEYAGENT_READ_ONLY"] = READ_ONLY_REASON
        elif self.permission == ASK:
            env |= {"HEYAGENT_ASK": json.dumps([sys.executable, "-m", "heyagent.approve"]),
                    "HEYAGENT_APPROVE_ALWAYS_ANSWERS": "1",
                    "HEYAGENT_APPROVAL_TIMEOUT": str(self.cfg.get("approval_timeout", 90))}
        return env

    def own_models(self) -> list[Model]:
        found = []
        for line in self.query("--list-models").splitlines()[1:]:
            provider, name, *_ = [*line.split(), "", ""]
            if provider and name:
                found.append(Model(f"{provider}/{name}", name, "", provider))
        return found

    def parse_line(self, obj: dict[str, Any], state: dict[str, Any]) -> str | None:
        kind = obj.get("type")
        if kind == "session":
            state["session_id"] = obj.get("id") or self._sid
        elif kind == "message_update":
            part = obj.get("assistantMessageEvent") or {}
            if part.get("type") == "text_start" and state["spoken"] and state["spoken"][-1] is not MESSAGE_END:
                return "\n"  # another block of text, not the rest of the last word
            if part.get("type") == "text_delta":
                return part.get("delta") or None
        elif kind == "message_end":
            message = obj.get("message") or {}
            if message.get("role") == "assistant":  # it tries again by itself, so only the last one counts
                failed = message.get("stopReason") == "error"
                state["error"] = str(message.get("errorMessage") or "the model gave an error") if failed else None
        elif kind == "tool_execution_start":
            state["activity"](describe_tool(str(obj.get("toolName")), obj.get("args") or {}))
            if state["spoken"] and state["spoken"][-1] is not MESSAGE_END:
                return MESSAGE_END  # speak what it said, before the tool has finished
        return None

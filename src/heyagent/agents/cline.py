"""Cline CLI (`cline --json`), resumed with `--id <session id>`."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from heyagent.agents.activity import describe_tool
from heyagent.agents.base import CliAgent
from heyagent.models import Model, split_local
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


# With --json Cline insists on a prompt argument and adds what comes on stdin to it. What you say stays
# off the command line: other programs can see that, and on Windows it is limited and hard to quote.
_LEAD = "The user says:"


def _provider_settings() -> dict[str, Any]:
    """Cline's own file with the providers you set up and the one it used last. Read only."""
    home = Path(os.environ.get("CLINE_DATA_DIR") or Path(os.environ.get("CLINE_DIR") or "~/.cline") / "data")
    try:
        data = json.loads((home.expanduser() / "settings" / "providers.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _providers() -> dict[str, str]:
    """Provider -> the model you last used with it."""
    rows = _provider_settings().get("providers")
    if not isinstance(rows, dict):
        return {}
    return {name: str(((row or {}).get("settings") or {}).get("model") or "")
            for name, row in rows.items() if isinstance(row, dict)}


class ClineAgent(CliAgent):
    """A model id here is "provider:model", or only the model for the provider in use."""

    type_name = "cline"
    default_command = "cline"
    local_servers = ("ollama", "lmstudio")
    model_flags = ("--model", "-m", "--provider", "-P")

    def _model_args(self) -> list[str]:
        # Cline makes the model of a run its new default, so ours is put back by naming it.
        model = self.model or str(self.cfg.get("own_default") or "")
        if not model:
            return []
        provider, sep, name = model.partition(":")
        if sep and (split_local(model)[0] or provider == "cline" or provider in _providers()):
            return ["--provider", provider, *(["--model", name] if name else [])]
        return ["--model", model]

    def model_changes(self, model: str) -> str:
        if model and not self.model:
            last = str(_provider_settings().get("lastUsedProvider") or "cline")
            self.cfg["own_default"] = f"{last}:{_providers().get(last, '')}"
            from heyagent import config as config_mod

            config_mod.save_pref(["agents", self.name, "own_default"], self.cfg["own_default"])
        return ""

    def own_models(self) -> list[Model]:
        # Cline has no command that lists them, so these are the ones you set up in it.
        return [Model(f"{provider}:{name}", name, "", provider) for provider, name in _providers().items()
                if name and provider not in self.local_servers]

    def build_args(self, session_id: str | None) -> list[str]:
        # The prompt arrives on stdin; Cline runs headless when stdin is piped.
        args = ["--json", "-c", self.workdir, *self._model_args()]
        if session_id:
            args += ["--id", session_id]
        return [*args, _LEAD]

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
                # In front of its answer when it ends the run with its own "submit" tool.
                state["final"] = re.sub(r"^Submission recorded \([^)]*\): ", "", obj["text"])
            state["done"] = obj.get("finishReason") == "completed"
        elif kind == "agent_event":
            ev = obj.get("event") or {}
            tool = ev.get("toolName") or ev.get("tool") or ev.get("name")
            started = ev.get("type") == "content_start" and ev.get("contentType") == "tool"
            if tool and tool != "submit_and_exit" and (
                    started or ev.get("type") in ("tool_call", "tool_use", "tool_start", "tool_call_start")):
                state["activity"](describe_tool(str(tool), ev.get("input") or ev.get("args") or ev.get("parameters")))
            if ev.get("type") == "done" and isinstance(ev.get("text"), str) and not state["final"]:
                state["final"] = ev["text"]
        elif kind == "error" and not state.get("done"):  # after the answer it is only about cleaning up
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
        out = self.query("history", "--json", "--limit", "1", timeout=20)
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

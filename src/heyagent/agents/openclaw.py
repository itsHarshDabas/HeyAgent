"""OpenClaw (`openclaw agent`): one message to its Gateway, or without one when that is not running."""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from pathlib import Path
from typing import Any, Iterator

from heyagent import paths
from heyagent.agents.base import CliAgent
from heyagent.agents.process import CliProcess
from heyagent.models import Model, server_token
from heyagent.permissions import APPROVE_ALL, ASK, OWN, READ_ONLY
from heyagent.prompts import first_turn_wrapper

# It is not running, or was never set up.
NO_GATEWAY = ("ECONNREFUSED", "requires credentials before opening a websocket")


class OpenClawAgent(CliAgent):
    type_name = "openclaw"
    default_command = "openclaw"
    local_servers = ("ollama", "lmstudio")
    usual_permission = (OWN, OWN)
    permission_missing = dict.fromkeys(
        (ASK, READ_ONLY, APPROVE_ALL), "Its Gateway decides. Change that with `openclaw approvals` in a terminal")
    _no_gateway = False

    def build_args(self, session_id: str | None) -> list[str]:
        self._sid = session_id or str(uuid.uuid4())
        args = ["agent", "--session-id", self._sid, "--message-file", str(self._message), "--json",
                "--timeout", f"{self.timeout:.0f}"]
        server, name = self.local
        if self.model:
            args += ["--model", f"{server}/{name}" if server else self.model]
        return [*args, "--local"] if self._no_gateway else args

    def build_input(self, text: str, session_id: str | None) -> str:
        return text if session_id else first_turn_wrapper(text, self.prompt)

    def extra_env(self) -> dict[str, str]:
        # Only for a run without the Gateway, which has its own environment.
        server = self.local[0]
        return {"OLLAMA_API_KEY": "ollama-local"} if server == "ollama" else (
            {"LM_API_TOKEN": server_token(server)} if server else {})

    def own_models(self) -> list[Model]:
        try:
            rows = json.loads(self.query("models", "list", "--json", timeout=40)).get("models") or []
        except (ValueError, AttributeError):
            return []
        return [Model(str(m["key"]), str(m.get("name") or m["key"]), "", str(m["key"]).split("/")[0])
                for m in rows if m.get("key") and m.get("available") is not False]

    def read_events(self, proc: CliProcess) -> Iterator[dict[str, Any]]:
        """One answer, written over many lines."""
        text = "".join(proc.lines())
        try:
            obj = json.loads(text[text.index("{"):])
        except ValueError:
            return
        if isinstance(obj, dict):
            yield obj

    def parse_line(self, obj: dict[str, Any], state: dict[str, Any]) -> str | None:
        error = obj.get("error")
        if error or obj.get("ok") is False:
            state["error"] = str((error.get("message") if isinstance(error, dict) else error) or "it failed")
            return None
        state["session_id"] = self._sid
        result = obj.get("result") if isinstance(obj.get("result"), dict) else obj
        meta = result.get("meta") or {}
        said = "\n".join(str(p.get("text")) for p in result.get("payloads") or [] if p.get("text")).strip()
        if meta.get("error") or (not said and obj.get("status") not in (None, "ok")):
            problem = meta.get("error")
            state["error"] = str((problem.get("message") if isinstance(problem, dict) else problem) or said
                                 or obj.get("status"))
            return None
        state["final"] = said
        return None

    def _run(self, text: str, session_id: str | None, *more: Any) -> dict[str, Any]:
        # It takes the message as an argument, which other programs can see, or from a file.
        fd, path = tempfile.mkstemp(prefix="message-", suffix=".txt", dir=paths.data_dir())
        self._message = Path(path)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(self.build_input(text, session_id))
            self._no_gateway = False
            state = super()._run("", session_id, *more)
            if any(why in str(state["error"]) for why in NO_GATEWAY) and not self._cancelled.is_set():
                self._no_gateway = True  # nobody got the message, so it can't be answered twice
                state = super()._run("", session_id, *more)
            return state
        finally:
            self._message.unlink(missing_ok=True)

"""Cline CLI over the Agent Client Protocol (`cline --acp`).

Its other way to run without a terminal, `cline --json`, can't go on with an earlier conversation: with
`--id` it wants to be interactive.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from heyagent import paths
from heyagent.agents.acp import AcpAgent, Connection
from heyagent.models import Model, server_token, server_url, split_local
from heyagent.permissions import APPROVE_ALL, ASK, READ_ONLY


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


class ClineAgent(AcpAgent):
    """A model id here is "provider:model", or only the model for the provider in use."""

    type_name = "cline"
    default_command = "cline"
    local_servers = ("ollama", "lmstudio")
    model_flags = ("--model", "-m", "--provider", "-P")
    sign_in = "Run `cline auth` in a terminal."
    usual_permission = (ASK, APPROVE_ALL)  # without voice approvals it works as `cline "do this"` does
    permission_flags = ("--auto-approve",)
    acp_modes = {ASK: "act", READ_ONLY: "plan", APPROVE_ALL: "act"}

    def _wanted(self) -> tuple[str, str]:
        """(provider, model), each "" when Cline decides."""
        provider, sep, name = self.model.partition(":")
        if sep and (split_local(self.model)[0] or provider == "cline" or provider in _providers()):
            return provider, name
        last = str(_provider_settings().get("lastUsedProvider") or "")
        return last, self.model or _providers().get(last, "")

    def build_args(self, session_id: str | None) -> list[str]:
        return ["--acp", "--auto-approve", "true" if self.permission == APPROVE_ALL else "false"]

    def extra_env(self) -> dict[str, str]:
        provider, name = self._wanted()
        env = {k: v for k, v in (("CLINE_PROVIDER", provider), ("CLINE_MODEL", name)) if v}
        if self.local[0]:
            env |= {"CLINE_API_KEY": server_token(provider), "CLINE_DATA_DIR": str(self._local_data())}
        elif provider and not os.environ.get("CLINE_API_KEY"):
            # Over ACP, Cline looks only for its own sign-ins, not for the key you gave it for this provider.
            row = (_provider_settings().get("providers") or {}).get(provider) or {}
            key = (row.get("settings") or {}).get("apiKey")
            if isinstance(key, str) and key:
                env["CLINE_API_KEY"] = key
        return env

    def _local_data(self) -> Path:
        """Cline's data folder for conversations on local models. Over ACP it can only go on with a
        conversation whose model is on its list, and your own list is not ours to change."""
        folder = paths.data_dir() / f"{self.name}-local"
        lists: dict[str, Any] = {}
        for m in [*(split_local(m.id) for m in self.local_models()), self.local]:
            lists.setdefault(m[0], {})[m[1]] = {"name": m[1]}
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        servers = {server: {"tokenSource": "manual", "updatedAt": now, "settings": {
            "provider": server, "model": next(iter(names)),
            "baseUrl": f"{server_url(server, self.cfg.get('local_models'))}/v1"}} for server, names in lists.items()}
        (folder / "settings").mkdir(parents=True, exist_ok=True)
        for name, data in (("models", {server: {"models": names} for server, names in lists.items()}),
                           ("providers", servers)):
            (folder / "settings" / f"{name}.json").write_text(json.dumps({"version": 1, "providers": data}, indent=2),
                                                              encoding="utf-8")
        return folder

    def _use_model(self, conn: Connection) -> None:
        name = self._wanted()[1]
        if name and name != conn.model and conn.model_option:
            # CLINE_MODEL counts only for models on its own list, which has none of yours.
            conn.call("session/set_config_option",
                      {"sessionId": conn.session, "configId": conn.model_option, "value": name})
            conn.model = name

    def own_models(self) -> list[Model]:
        # The ones you set up in it. Its full list needs a session with each provider.
        return [Model(f"{provider}:{name}", name, "", provider) for provider, name in _providers().items()
                if name and provider not in self.local_servers]

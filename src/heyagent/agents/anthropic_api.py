"""Talk to Claude through the Claude API directly (pay per use). History is kept locally."""

from __future__ import annotations

import json
import os
from typing import Any

from heyagent import paths
from heyagent import tools as tool_registry
from heyagent.agents.activity import describe_tool
from heyagent.agents.base import Agent, AgentError, ChunkCallback, TurnCancelled
from heyagent.models import Model
from heyagent.permissions import APPROVE_ALL, ASK, READ_ONLY


def _is_tool_result(message: dict[str, Any]) -> bool:
    content = message.get("content")
    return isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content)


class AnthropicAgent(Agent):
    type_name = "anthropic"
    usual_permission = (READ_ONLY, READ_ONLY)
    permission_notes = {READ_ONLY: "It has no tools that change anything"}
    permission_missing = dict.fromkeys((ASK, APPROVE_ALL), "It has no tools that change anything")

    def __init__(self, name, cfg, sessions) -> None:
        super().__init__(name, cfg, sessions)
        self.effort = cfg.get("effort", "low")  # low effort keeps voice replies snappy
        self.max_history = int(cfg.get("max_history_messages", 40))
        # Read-only tools the model may call, e.g. ["github_issues"]. [] turns tools off.
        self.tools = cfg.get("tools", tool_registry.DEFAULT_TOOLS)
        self.max_tool_rounds = int(cfg.get("max_tool_rounds", 4))
        self._client = None
        self._stream = None
        self._cancelled = False

    @property
    def model(self) -> str:
        return super().model or "claude-opus-5-5"

    def own_models(self) -> list[Model]:
        try:
            import anthropic

            found = anthropic.Anthropic(timeout=15).models.list(limit=100).data
        except Exception:  # not installed, no key, no network: then you type the name
            return []
        return [Model(m.id, m.display_name) for m in found]

    def _history_file(self):
        return paths.data_dir() / f"history-{self.name}.json"

    def _load(self) -> list[dict[str, Any]]:
        f = self._history_file()
        if f.exists():
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                return data if isinstance(data, list) else []
            except (OSError, ValueError):
                return []
        return []

    def _save(self, messages: list[dict[str, Any]]) -> None:
        self._history_file().write_text(json.dumps(messages[-self.max_history :]), encoding="utf-8")

    def new_session(self) -> None:
        super().new_session()
        self._history_file().unlink(missing_ok=True)

    def check(self) -> tuple[bool, str]:
        try:
            import anthropic  # noqa: F401
        except ImportError:
            return False, "pip install 'hey-agent[anthropic]'"
        if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
            return True, "no ANTHROPIC_API_KEY set (an `ant auth login` profile also works)"
        return True, "ok"

    def ask(self, text: str, on_chunk: ChunkCallback | None = None, on_activity=None) -> str:  # noqa: ANN001
        try:
            import anthropic
        except ImportError as e:
            raise AgentError("Install the API extra: pip install 'hey-agent[anthropic]'") from e
        self._cancelled = False
        if self._client is None:
            try:
                self._client = anthropic.Anthropic()
            except anthropic.AnthropicError as e:  # no API key anywhere
                raise AgentError(f"Claude API: {e}") from e
        messages = self._load()
        # Keep history starting on a plain user turn (not an orphaned tool result).
        while messages and (messages[0].get("role") != "user" or _is_tool_result(messages[0])):
            messages.pop(0)
        messages.append({"role": "user", "content": text})
        tools = tool_registry.definitions(self.tools)
        parts: list[str] = []
        final = None
        try:
            for _round in range(self.max_tool_rounds + 1):
                if self._cancelled:
                    raise TurnCancelled(f"{self.label}: stopped")
                kwargs: dict[str, Any] = {}
                if tools:
                    kwargs["tools"] = tools
                    if _round == self.max_tool_rounds:
                        kwargs["tool_choice"] = {"type": "none"}  # out of rounds: answer now
                with self._client.messages.stream(
                    model=self.model,
                    max_tokens=2048,
                    system=self.prompt,
                    messages=messages,
                    output_config={"effort": self.effort},
                    **kwargs,
                ) as stream:
                    self._stream = stream
                    for delta in stream.text_stream:
                        if self._cancelled:
                            raise TurnCancelled(f"{self.label}: stopped")
                        parts.append(delta)
                        if on_chunk:
                            on_chunk(delta)
                    final = stream.get_final_message()
                if final.stop_reason != "tool_use":
                    break
                messages.append({"role": "assistant", "content": [b.model_dump() for b in final.content]})
                results = []
                for block in final.content:
                    if getattr(block, "type", None) != "tool_use":
                        continue
                    if on_activity:
                        on_activity(describe_tool(block.name, block.input))
                    results.append(
                        {"type": "tool_result", "tool_use_id": block.id, "content": tool_registry.call(block.name, block.input)}
                    )
                messages.append({"role": "user", "content": results})
                if parts and on_chunk:
                    on_chunk(" ")
                    parts.append(" ")
        except AgentError:
            raise
        except Exception as e:
            if self._cancelled:  # closing the stream ends it with whatever error the HTTP library has
                raise TurnCancelled(f"{self.label}: stopped") from e
            if isinstance(e, anthropic.APIError):
                raise AgentError(f"Claude API error: {e}") from e
            raise
        finally:
            self._stream = None
        if final.stop_reason == "refusal":
            reply = "Sorry, I can't help with that one."
            if on_chunk and not parts:
                on_chunk(reply)
        else:
            reply = "".join(parts).strip()
        messages.append({"role": "assistant", "content": final.content and [b.model_dump() for b in final.content] or reply})
        self._save(messages)
        self.sessions.set(self.name, f"local:{self.name}")
        self.sessions.bump(self.name)
        return reply

    def cancel(self) -> None:
        self._cancelled = True
        stream = self._stream
        if stream is not None:
            try:
                stream.close()
            except Exception:
                pass

"""Claude Code (`claude`) in print mode, streaming JSON, resumed by session id."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from heyagent import computer, paths
from heyagent.agents.activity import describe_tool
from heyagent.agents.base import MESSAGE_END, AgentError, CliAgent
from heyagent.agents.process import CliProcess
from heyagent.models import Model, server_token, server_url
from heyagent.permissions import APPROVE_ALL, ASK, READ_ONLY

HOOK_ARGS_SINCE = (2, 1, 139)  # first Claude Code that starts a hook program without a shell


def _version(text: Any) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", str(text or ""))[:3])


class ClaudeCodeAgent(CliAgent):
    type_name = "claude-code"
    default_command = "claude"
    local_servers = ("ollama", "lmstudio")
    local_sessions_apart = True  # the API refuses thinking that another server wrote into the session
    chunk_joiner = ""  # the text arrives in small pieces, so speaking can start with the first sentence
    keep_open = True
    takes_computer = True
    permission_flags = ("--permission-mode", "--permission-prompts", "--permission-prompt-tool")
    permission_switches = ("--dangerously-skip-permissions",)
    permission_notes = {APPROVE_ALL: "Works without asking, and asks only before something big: deleting, sending, "
                                     "paying, installing, publishing, system settings"}
    _warned_old = False
    _say_default = False

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._helpers: dict[str, str] = {}  # the call that started a subagent -> its name

    def own_rules(self) -> bool:
        return super().own_rules() or self._own_settings("permissions", "defaultMode") in (
            "acceptEdits", "auto", "bypassPermissions", "dontAsk")

    @staticmethod
    def _own_settings(*keys: str) -> Any:
        """One value of your ~/.claude/settings.json."""
        home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude").expanduser()
        try:
            value = json.loads((home / "settings.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        for key in keys:
            value = value.get(key) if isinstance(value, dict) else None
        return value

    def build_args(self, session_id: str | None) -> list[str]:
        prompt = self.prompt + (" " + computer.PROMPT if self.computer_use else "")
        args = [
            "-p",
            "--output-format",
            "stream-json",
            "--verbose",
            "--input-format",
            "stream-json",
            "--include-partial-messages",
            "--append-system-prompt",
            " ".join(prompt.split()),
        ]
        if not self.model and session_id and self._say_default:
            args += ["--model", self._usual_model()]
        elif self.model:
            args += ["--model", self.local[1] or self.model]
        if session_id:
            args += ["--resume", session_id]
        if self.chosen_permission:
            # Said every time: your settings can have another one, and a conversation can remember one.
            args += ["--permission-mode", "bypassPermissions" if self.permission == APPROVE_ALL else "default"]
        denied = ["Edit", "Write", "MultiEdit", "NotebookEdit"] if self.permission == READ_ONLY else []
        if self.computer_use:
            denied += self._direct_drivers()
        if denied:
            args += ["--disallowedTools", ",".join(denied)]
        if self.permission == READ_ONLY:
            args += ["--settings", str(self.approval_settings_file(everything=True))]
        elif self.asks or self.permission == APPROVE_ALL:
            args += ["--settings", str(self.approval_settings_file())]
        if self.computer_use:
            # The server asks you itself, so Claude Code doesn't have to. A file for each agent: the server knows
            # whose cursor it moves.
            args += ["--mcp-config", str(computer.write_mcp_config(
                self.computer_gate(), computer.env(self.cfg.get("computer_use")),
                paths.data_dir() / f"{self.name}-computer-use.json")),
                "--allowedTools", f"mcp__{computer.SERVER}"]
        return args

    def _direct_drivers(self) -> list[str]:
        """Cua Driver as you connected it to Claude Code yourself. For this run Claude doesn't see it: it took
        those tools for ours, and then it had the driver's own cursor and asked about every look."""
        found = {"cua-driver"}  # what its own instructions call it, wherever it comes from
        folder = Path(self.workdir).expanduser()
        home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or "~").expanduser()
        yours = self._json(home / ".claude.json")
        found |= computer.direct_servers(yours.get("mcpServers"))
        projects = yours.get("projects") if isinstance(yours.get("projects"), dict) else {}
        for f in (folder, *folder.parents):
            found |= computer.direct_servers(self._json(f / ".mcp.json").get("mcpServers"))
            about = projects.get(str(f)) or projects.get(f.as_posix())
            if isinstance(about, dict):
                found |= computer.direct_servers(about.get("mcpServers"))
        return [f"mcp__{re.sub(r'[^a-zA-Z0-9_-]', '_', name)}" for name in sorted(found)]

    @staticmethod
    def _json(file: Path) -> dict[str, Any]:
        try:
            found = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return found if isinstance(found, dict) else {}

    def build_input(self, text: str, session_id: str | None) -> str:
        return json.dumps({"type": "user", "message": {"role": "user", "content": text}}) + "\n"

    def extra_env(self) -> dict[str, str]:
        env = {
            "HEYAGENT_APPROVAL_TIMEOUT": str(self.cfg.get("approval_timeout", 90)),
            # The reply is what Claude says before its turn ends. Work it leaves in the background would
            # end in a turn of its own that nobody listens to.
            "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",
        }
        if self.permission == READ_ONLY:
            env["HEYAGENT_READ_ONLY"] = "1"
        elif self.permission == APPROVE_ALL:
            env["HEYAGENT_ONLY_BIG"] = "1"
        if self.computer_use:
            env[computer.GATED] = "1"
        server, name = self.local
        if server:
            env |= {
                "ANTHROPIC_BASE_URL": server_url(server, self.cfg.get("local_models")),
                "ANTHROPIC_AUTH_TOKEN": server_token(server),
                "ANTHROPIC_API_KEY": "",  # your real key is not for this server
                "CLAUDE_CODE_ATTRIBUTION_HEADER": "0",  # it changes every turn, which defeats the server's cache
                # Also the small jobs and subagents, or they ask the server for a Claude model.
                **{f"ANTHROPIC_DEFAULT_{size}_MODEL": name for size in ("OPUS", "SONNET", "HAIKU", "FABLE")},
                "CLAUDE_CODE_SUBAGENT_MODEL": name,
                **{f"CLAUDE_CODE_USE_{cloud}": "" for cloud in ("BEDROCK", "VERTEX", "FOUNDRY")},
            }
        return env

    def own_models(self) -> list[Model]:
        # Claude Code has no command that lists them. These names always mean the newest of their kind.
        return [Model("opus", "Opus", "For most work"), Model("sonnet", "Sonnet", "For lighter work"),
                Model("haiku", "Haiku", "The fastest"), Model("fable", "Fable", "For the hardest tasks")]

    @staticmethod
    def _usual_model() -> str:
        """What Claude Code would start a new session with."""
        return os.environ.get("ANTHROPIC_MODEL") or str(ClaudeCodeAgent._own_settings("model") or "default")

    def model_changes(self, model: str) -> str:
        # A resumed session stays on the model it was saved with, so going back has to be said once.
        self._say_default = not model
        return ""

    def turn_over(self, obj: dict[str, Any]) -> bool:
        return obj.get("type") == "result"

    def session_moved_on(self, ready: CliProcess) -> bool:
        """True after `claude --resume <id>` in a terminal: the open process doesn't know what was said."""
        if not ready.session_id:
            return False
        home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
        try:
            return any(f.stat().st_mtime > ready.idle_since_clock + 2
                       for f in (home / "projects").glob(f"*/{ready.session_id}.jsonl"))
        except OSError:
            return False

    @staticmethod
    def approval_settings_file(everything: bool = False) -> Path:
        """A settings file that adds HeyAgent's voice-approval hook (merged with your own settings). With
        `everything` it sees every tool, also those that ask nobody."""
        from heyagent.approve import HOOK_MATCHER

        # "args" makes Claude Code start Python itself. As one shell command it failed on Windows
        # without Git Bash: hooks run in PowerShell there, where `"python.exe" -m ...` is a syntax error,
        # and every command was then refused without a question.
        settings = {
            "hooks": {
                "PreToolUse": [
                    {
                        "matcher": "*" if everything else HOOK_MATCHER,
                        "hooks": [{"type": "command", "command": Path(sys.executable).as_posix(),
                                   "args": ["-m", "heyagent.approve"], "timeout": 300}],
                    }
                ]
            }
        }
        f = paths.data_dir() / ("claude-read-only.json" if everything else "claude-voice-approvals.json")
        text = json.dumps(settings, indent=2)
        if not f.exists() or f.read_text(encoding="utf-8") != text:
            f.write_text(text, encoding="utf-8")
        return f

    def _note_call(self, call: dict[str, Any], helper: str) -> None:
        inp = call.get("input") if isinstance(call.get("input"), dict) else {}
        if computer.is_computer_tool(str(call.get("name"))):
            self.saw_call(str(call.get("id")), helper)
        elif call.get("name") in ("Agent", "Task"):
            self._helpers[str(call.get("id"))] = str(
                inp.get("name") or inp.get("description") or inp.get("subagent_type") or "")

    def helper_name(self, helper: str) -> str:
        return self._helpers.get(helper, "")

    def parse_line(self, obj: dict[str, Any], state: dict[str, Any]) -> str | list[str] | None:
        kind = obj.get("type")
        if obj.get("session_id"):
            state["session_id"] = obj["session_id"]
        if kind == "system" and obj.get("subtype") == "init" and not self._warned_old:
            version = _version(obj.get("claude_code_version"))
            old = bool(version) and version < HOOK_ARGS_SINCE
            if old and self.permission == READ_ONLY:  # nobody would hold it back
                raise AgentError("Claude Code is too old to keep to read-only. Update it with: claude update")
            if old and self.asks:
                self._warned_old = True
                state["activity"]("Claude Code is too old to ask for approvals. Update it with: claude update")
        if kind == "stream_event" and not obj.get("parent_tool_use_id"):
            event = obj.get("event") or {}
            if event.get("type") == "message_start":
                state["message"] = (event.get("message") or {}).get("id")
            elif event.get("type") == "content_block_delta" and (text := (event.get("delta") or {}).get("text")):
                state.setdefault("streamed", set()).add(state.get("message"))
                state["writing"] = True
                return text
            elif event.get("type") == "content_block_stop" and state.pop("writing", False):
                return MESSAGE_END
        if kind == "assistant":
            content = (obj.get("message") or {}).get("content") or []
            for b in content:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    state["activity"](describe_tool(b.get("name", ""), b.get("input")))
                    self._note_call(b, str(obj.get("parent_tool_use_id") or ""))
            if obj.get("parent_tool_use_id") or (obj.get("message") or {}).get("id") in state.get("streamed", ()):
                return None  # a helper of Claude's, or text that already came in pieces
            texts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
            text = " ".join(t for t in texts if t).strip()
            return [text, MESSAGE_END] if text else None
        if kind == "result":
            if obj.get("is_error"):
                problems = obj.get("errors") if isinstance(obj.get("errors"), list) else []
                state["error"] = (obj.get("result") or "; ".join(str(p) for p in problems)
                                  or obj.get("subtype") or "error")
            # The final result repeats the last assistant text; keep it only if nothing streamed.
            elif not state["spoken"] and isinstance(obj.get("result"), str):
                state["final"] = obj["result"]
        return None

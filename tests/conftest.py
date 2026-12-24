import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HEYAGENT_HOME", str(tmp_path / "home"))
    yield tmp_path


FAKE_CLI = r'''#!{python}
import json, sys
args = sys.argv[1:]
if args[:1] == ["history"]:
    print(json.dumps([{{"id": "cline-task-42", "task": "x"}}]))
    sys.exit(0)
kind = "{kind}"
if kind == "claude":  # like Claude Code with --input-format stream-json: one JSON message per line and turn
    sid = args[args.index("--resume") + 1] if "--resume" in args else "sess-123"
    for line in sys.stdin:
        reply = "You said: " + json.loads(line)["message"]["content"].strip().splitlines()[-1] + ". Anything else?"
        for obj in (
            {{"type": "system", "subtype": "init"}},
            {{"type": "assistant", "message": {{"id": "m1", "content": [
                {{"type": "tool_use", "name": "Bash", "input": {{"command": "npm test"}}}}]}}}},
            {{"type": "stream_event", "event": {{"type": "message_start", "message": {{"id": "m2"}}}}}},
            *({{"type": "stream_event", "event": {{"type": "content_block_delta", "delta": {{
                "type": "text_delta", "text": part}}}}}} for part in (reply[:9], reply[9:])),
            {{"type": "assistant", "message": {{"id": "m2", "content": [{{"type": "text", "text": reply}}]}}}},
            {{"type": "stream_event", "event": {{"type": "content_block_stop"}}}},
            {{"type": "result", "subtype": "success", "result": reply, "is_error": False}},
        ):
            print(json.dumps({{**obj, "session_id": sid}}), flush=True)
    sys.exit(0)
prompt = sys.stdin.read()
resumed = None
for flag in ("--resume", "resume"):
    if flag in args:
        resumed = args[args.index(flag) + 1]
sid = resumed or "sess-123"
reply = "You said: " + prompt.strip().splitlines()[-1] + ". Anything else?"
if kind == "codex":
    if not resumed:
        print(json.dumps({{"type": "thread.started", "thread_id": sid}}))
    print(json.dumps({{"type": "item.completed", "item": {{"id": "1", "type": "reasoning", "text": "hmm"}}}}))
    print(json.dumps({{"type": "item.started", "item": {{"id": "3", "type": "command_execution", "command": "pytest -q"}}}}))
    print(json.dumps({{"type": "item.completed", "item": {{"id": "2", "type": "agent_message", "text": reply}}}}))
    print(json.dumps({{"type": "turn.completed"}}))
elif kind == "gemini":
    print(json.dumps({{"type": "init", "session_id": sid, "model": "x"}}))
    half = len(reply) // 2
    print(json.dumps({{"type": "message", "role": "user", "content": prompt}}))
    print(json.dumps({{"type": "tool_use", "tool_name": "read_file", "parameters": {{"absolute_path": "/x/README.md"}}}}))
    print(json.dumps({{"type": "message", "role": "assistant", "content": reply[:half], "delta": True}}))
    print(json.dumps({{"type": "message", "role": "assistant", "content": reply[half:], "delta": True}}))
    print(json.dumps({{"type": "result", "status": "success"}}))
elif kind == "opencode":
    print(json.dumps({{"type": "step_start", "timestamp": 1, "sessionID": sid}}))
    print(json.dumps({{"type": "tool_use", "timestamp": 1, "sessionID": sid, "part": {{"tool": "edit", "state": {{"input": {{"filePath": "/x/app.py"}}}}}}}}))
    print(json.dumps({{"type": "text", "timestamp": 2, "sessionID": sid, "part": {{"type": "text", "text": reply[:10]}}}}))
    print(json.dumps({{"type": "text", "timestamp": 3, "sessionID": sid, "part": {{"type": "text", "text": reply[10:]}}}}))
elif kind == "cline":
    if "--id" in args:
        sid = args[args.index("--id") + 1]
    else:
        sid = None
    print(json.dumps({{"type": "agent_event", "ts": "t", "event": {{"type": "done", "reason": "completed", "text": reply}}}}))
    print(json.dumps({{"type": "run_result", "ts": "t", "finishReason": "completed", "text": reply}}))
    if args and args[0] == "history":
        pass
sys.stderr.write("ARGS=" + json.dumps(args) + "\n")
'''


@pytest.fixture
def fake_cli(tmp_path):
    def make(kind: str) -> str:
        script = tmp_path / f"fake_{kind}.py"
        script.write_text(FAKE_CLI.format(python=sys.executable, kind=kind))
        if os.name == "nt":  # pragma: no cover
            wrapper = tmp_path / f"fake_{kind}.cmd"
            wrapper.write_text(f'@"{sys.executable}" "{script}" %*\r\n')
            return str(wrapper)
        script.chmod(0o755)
        return str(script)

    return make

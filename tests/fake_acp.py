"""A small agent that speaks the Agent Client Protocol, for the tests. Conversations are files next to it.

What you say decides what it does: "run X" asks for permission, "slow" goes on until it is stopped.
"""

import json
import os
import sys
import threading
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
MODELS = ["default-model", "big-model", "small-model"]
stopped = threading.Event()
answers = {}
mode = "act"
model = os.environ.get("CLINE_MODEL") or MODELS[0]


def send(**msg):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
    sys.stdout.flush()


def update(sid, **what):
    send(method="session/update", params={"sessionId": sid, "update": what})


def say(sid, text, message="m1"):
    update(sid, sessionUpdate="agent_message_chunk", messageId=message, content={"type": "text", "text": text})


def options():
    names = MODELS if model in MODELS else [*MODELS, model]
    return [{"id": "model", "category": "model", "currentValue": model,
             "options": [{"value": m, "name": m.title()} for m in names]}]


def modes():
    """Where agents say which modes they have: most in one place, some among their other settings."""
    names = ["act", "plan", "default", "yolo", "heyagent-ask"]
    if os.environ.get("FAKE_MODES") == "none":
        return {"configOptions": options()}
    if os.environ.get("FAKE_MODES") == "option":
        return {"configOptions": [*options(), {"id": "mode", "category": "mode", "currentValue": mode,
                                               "options": [{"value": m, "name": m} for m in names]}]}
    return {"configOptions": options(),
            "modes": {"currentModeId": mode, "availableModes": [{"id": m, "name": m} for m in names]}}


def turn(number, sid, text):
    file = HERE / f"{sid}.txt"
    said = file.read_text().splitlines() if file.exists() else []
    file.write_text("\n".join([*said, "turn"]))
    last = text.strip().splitlines()[-1]
    if last.startswith("run "):
        update(sid, sessionUpdate="tool_call", toolCallId="t1", title=last, kind="execute",
               rawInput={"command": last[4:]})
        answers[99] = threading.Event()
        send(id=99, method="session/request_permission", params={
            "sessionId": sid, "toolCall": {"toolCallId": "t1", "kind": "execute", "rawInput": {"command": last[4:]}},
            "options": [{"optionId": "always", "name": "Always", "kind": "allow_always"},
                        {"optionId": "yes", "name": "Yes", "kind": "allow_once"},
                        {"optionId": "no", "name": "No", "kind": "reject_once"}]})
        answers[99].wait(10)
        say(sid, f"Permission: {answers['result']}.")
    elif last.startswith("edit "):  # the question only names the call that was told about before
        update(sid, sessionUpdate="tool_call", toolCallId="t2", title="Edit", kind="edit",
               locations=[{"path": last[5:]}])
        answers[99] = threading.Event()
        send(id=99, method="session/request_permission", params={
            "sessionId": sid, "toolCall": {"toolCallId": "t2"},
            "options": [{"optionId": "yes", "name": "Yes", "kind": "allow_once"},
                        {"optionId": "no", "name": "No", "kind": "reject_once"}]})
        answers[99].wait(10)
        say(sid, f"Permission: {answers['result']}.")
    elif last == "mode":
        say(sid, f"Mode {mode}. Args {' '.join(sys.argv[1:])}.")
    elif last == "slow":
        say(sid, "Starting.")
        stopped.wait(10)
        send(id=number, result={"stopReason": "cancelled"})
        return
    else:
        say(sid, f"You said: {last}. ")
        say(sid, f"Turn {len(said) + 1} on {model}.")
    send(id=number, result={"stopReason": "end_turn"})


print("Welcome! This line is not part of the protocol.", flush=True)
for line in sys.stdin:
    msg = json.loads(line)
    method, number, p = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if method is None:
        answers["result"] = ((msg.get("result") or {}).get("outcome") or {}).get("optionId")
        answers[number].set()
    elif method == "initialize":
        send(id=number, result={"protocolVersion": 1, "agentCapabilities": {"loadSession": True}})
    elif method == "session/new" and os.environ.get("FAKE_SIGNED_OUT"):
        send(id=number, error={"code": -32000, "message": "Authentication required"})
    elif method == "session/new":
        sid = f"acp-{uuid.uuid4().hex[:8]}"
        (HERE / f"{sid}.txt").write_text("")
        send(id=number, result={"sessionId": sid, **modes()})
    elif method == "session/load":
        if (HERE / f"{p['sessionId']}.txt").exists():
            say(p["sessionId"], "This was said long ago.")
            send(id=number, result=modes())
        else:
            send(id=number, error={"code": -32002, "message": "Resource not found"})
    elif method == "session/set_config_option":
        if p["configId"] == "mode":
            mode = p["value"]
        else:
            model = p["value"]
        send(id=number, result={"configOptions": options()})
    elif method == "session/set_mode":
        mode = p["modeId"]
        send(id=number, result={})
    elif method == "session/prompt":
        stopped.clear()
        threading.Thread(target=turn, args=(number, p["sessionId"], p["prompt"][0]["text"]), daemon=True).start()
    elif method == "session/cancel":
        stopped.set()

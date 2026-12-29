"""A stand-in for `cua-driver mcp`: the same tools and answers, without a screen. Writes down what it was
asked to do in the file that FAKE_DRIVER_LOG names."""

import json
import os
import sys

NUMBER = {"type": "number"}
WINDOW = {"pid": NUMBER, "window_id": NUMBER, "x": NUMBER, "y": NUMBER, "session": {"type": "string"},
          "delivery_mode": {"type": "string"}, "scope": {"type": "string"}}
TOOLS = {"click": WINDOW, "hover": WINDOW, "get_window_state": WINDOW, "list_windows": {},
         "set_agent_cursor": {"session": {"type": "string"}}, "get_agent_cursor_state": {"session": {"type": "string"}},
         "get_config": {}}


def main() -> None:
    if "--help" in sys.argv:
        print("--legacy-mcp  List the full registry")
        return
    at = None
    for line in sys.stdin:
        msg = json.loads(line)
        method, params = msg.get("method"), msg.get("params") or {}
        if method == "initialize":
            result = {"protocolVersion": params.get("protocolVersion", "2025-06-18"), "capabilities": {"tools": {}},
                      "serverInfo": {"name": "cua-driver", "version": "0"}, "instructions": "run cua-driver grant"}
        elif method == "tools/list":
            result = {"tools": [{"name": n, "description": n, "inputSchema": {"type": "object", "properties": p}}
                                for n, p in TOOLS.items()]}
        elif method == "tools/call":
            tool, args = params["name"], params.get("arguments") or {}
            if log := os.environ.get("FAKE_DRIVER_LOG"):
                with open(log, "a", encoding="utf-8") as f:
                    f.write(json.dumps([tool, args]) + "\n")
            if tool == "click":
                at = {"x": 100 + args.get("x", 0), "y": 200 + args.get("y", 0)}
            said = {"position": at} if tool == "get_agent_cursor_state" else {}
            result = {"content": [{"type": "text", "text": f"{tool} done"}], "structuredContent": said}
        elif "id" in msg:
            result = {}
        else:
            continue
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)


if __name__ == "__main__":
    main()

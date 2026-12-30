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
WHO_ASKS = ("protocolVersion", "clientInfo", "clientCapabilities")  # in every request since MCP 2026-07-28


# As the real one writes it.
PAGE = """window_id=2 pid=1 elements=4 snapshot_id=s0000000a ui_tree_revision=1
- [0] frame "PR - Chrome" [actions=[]] @(500,350) 1000x700
  - [35] heading "Create pull request" [actions=[doDefault]] @(500,226) 984x37
  - [36] entry "Title" [actions=[activate]] @(100,277) 185x22
  - [37] push button "Create pull request" [actions=[press]] @(257,277) 129x22
    - [38] text "Create pull request" @(257,277) 100x16
  - [39] push button "Preview" [actions=[press]] @(357,277) 65x22"""


def main() -> None:
    if "--help" in sys.argv:
        print("--legacy-mcp  List the full registry")
        return
    at, greeted = None, False
    for line in sys.stdin:
        msg = json.loads(line)
        method, params = msg.get("method"), msg.get("params") or {}
        meta = params.get("_meta") or {}
        greeted = greeted or method == "initialize"
        if "id" in msg and not greeted and not all(f"io.modelcontextprotocol/{k}" in meta for k in WHO_ASKS):
            error = {"code": -32602, "message": "Missing required per-request MCP metadata"}
            print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "error": error}), flush=True)
            continue
        if method == "server/discover":
            result = {"supportedVersions": ["2026-07-28"], "capabilities": {"tools": {}}, "resultType": "complete",
                      "instructions": "run cua-driver grant"}
        elif method == "initialize":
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
            if tool == "get_window_state":
                result = {"content": [{"type": "text", "text": PAGE}], "structuredContent": {
                    "app_name": "Chrome", "pid": 1, "window_id": 2, "screenshot_width": 1000, "screenshot_height": 700}}
        elif "id" in msg:
            result = {}
        else:
            continue
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)


if __name__ == "__main__":
    main()

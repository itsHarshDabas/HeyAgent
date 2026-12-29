"""What stands between an agent and Cua Driver: `python -m heyagent.cursor.gate --agent codex ...`.

The agent talks to this as its MCP server for the screen, and this talks to `cua-driver mcp`. So the same
rules hold for every agent, whatever its own permission settings are:
  * looking is free, acting asks you out loud (or not at all, with "Approve all")
  * whatever would move your real mouse is refused when there is another way, and else asked every time
  * the agent's own cursor, in its color, goes to where it works
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import queue
import subprocess
import sys
import threading
from typing import IO, Any, Callable

from heyagent import computer
from heyagent.cursor.window import Pointer
from heyagent.permissions import APPROVE_ALL, ASK, READ_ONLY
from heyagent.proc import NO_WINDOW, kill_tree

POLL_S = 0.03  # how often to look where the driver works while it does
ANSWER_S = 5.0  # for our own short questions to the driver

# Nothing for an agent: they are about the driver itself, or the gate does them.
HIDDEN = {
    "set_agent_cursor", "get_agent_cursor_state", "start_session", "end_session", "get_session", "list_sessions",
    "get_config", "set_config", "debug_window_info", "check_for_update", "check_permissions", "health_report",
    "start_recording", "stop_recording", "get_recording_state", "parse_visual_regions",
}
_PRESSES = {"click", "drag", "invoke_menu", "browser_click", "run_steps"}

USE_A_WINDOW = (
    "Refused: that would move the user's real mouse. You have a cursor of your own. Find the window with "
    "list_windows, look at it with get_window_state, and act on it with an element_token, or with pid, window_id "
    "and that window's own screenshot x and y. The Windows desktop with its icons is a window too: "
    '"Program Manager" of explorer.exe.')
NEVER_MOUSE = ("Refused: the user doesn't want their real mouse and keyboard to be used. Find another way in the "
               "background, or tell them that this app doesn't allow it.")
ONLY_LOOK = ("Refused: the user has put you in read-only mode, so you can look at the screen and not touch it. Tell "
             "them what you would do.")
NOBODY = "Refused: HeyAgent isn't running, so nobody could ask the user."


class Gate:
    def __init__(self, driver: Any, out: IO[bytes], pointer: Any, *, agent: str, mode: str = ASK,
                 timeout: float = 90, real_mouse: str = "ask",
                 ask: Callable[..., dict[str, Any] | None] | None = None) -> None:
        self.driver, self.out, self.pointer = driver, out, pointer
        self.agent, self.mode, self.timeout, self.real_mouse = agent, mode, timeout, real_mouse
        self._ask = ask or _ask_daemon
        self.own_cursor = pointer is not None
        self.over = False  # the agent went away
        self._takes_session: set[str] = set()  # tools with a `session`, which says whose cursor it is
        self._methods: dict[Any, str] = {}  # what the agent asked for, by id
        self._ours: dict[str, queue.SimpleQueue[dict[str, Any]]] = {}
        self._busy: dict[Any, threading.Event] = {}  # calls at the driver, until they are answered
        self._cancelled: set[Any] = set()
        self._numbers = itertools.count(1)
        self._calls: queue.SimpleQueue[dict[str, Any] | None] = queue.SimpleQueue()
        self._out_lock, self._in_lock = threading.Lock(), threading.Lock()

    def run(self, source: IO[bytes]) -> None:
        """Until the agent goes away."""
        threading.Thread(target=self._read_driver, daemon=True, name="driver").start()
        threading.Thread(target=self._work, daemon=True, name="calls").start()
        for line in source:
            msg = _parse(line)
            if msg is not None:
                self._from_agent(msg)
        self.over = True

    # ------------------------------------------------------------- the two pipes
    def _to_agent(self, msg: dict[str, Any]) -> None:
        with self._out_lock:
            self.out.write(json.dumps(msg).encode() + b"\n")
            self.out.flush()

    def _to_driver(self, msg: dict[str, Any]) -> None:
        with self._in_lock:
            self.driver.stdin.write(json.dumps(msg).encode() + b"\n")
            self.driver.stdin.flush()

    def _from_agent(self, msg: dict[str, Any]) -> None:
        method = msg.get("method")
        if method == "tools/call" and "id" in msg:
            self._calls.put(msg)  # one after another: there is only one screen
            return
        if method == "notifications/cancelled":
            rid = (msg.get("params") or {}).get("requestId")
            if rid in self._busy:
                self._busy.pop(rid).set()  # the driver need not answer it any more
            else:
                self._cancelled.add(rid)
        elif method and "id" in msg:
            self._methods[msg["id"]] = method
        self._to_driver(msg)

    def _read_driver(self) -> None:
        for line in self.driver.stdout:
            msg = _parse(line)
            if msg is None:
                continue
            rid = msg.get("id")
            if "method" not in msg and rid in self._ours:
                self._ours.pop(rid).put(msg)
                continue
            if "method" not in msg:
                method, result = self._methods.pop(rid, None), msg.get("result")
                if method == "initialize" and isinstance(result, dict):
                    result["instructions"] = computer.PROMPT  # its own are about its command line
                elif method == "tools/list" and isinstance(result, dict):
                    self._offer(result)
            self._to_agent(msg)
            if "method" not in msg and rid in self._busy:
                self._busy.pop(rid).set()
        if not self.over:
            os._exit(1)  # the driver ended, and an agent waits for ever on a server that says nothing

    def _offer(self, result: dict[str, Any]) -> None:
        tools = [t for t in result.get("tools") or [] if t.get("name") not in HIDDEN]
        for tool in tools:
            known = (tool.get("inputSchema") or {}).get("properties") or {}
            if known.pop("session", None) is not None:
                self._takes_session.add(tool["name"])
        result["tools"] = tools

    def _question(self, tool: str, **args: Any) -> dict[str, Any]:
        """A call of our own. Returns what it says, or {} when it can't."""
        rid = f"heyagent-{next(self._numbers)}"
        answer = self._ours[rid] = queue.SimpleQueue()
        self._to_driver({"jsonrpc": "2.0", "id": rid, "method": "tools/call",
                         "params": {"name": tool, "arguments": args}})
        try:
            result = answer.get(timeout=ANSWER_S).get("result") or {}
        except queue.Empty:
            return {}
        return {} if result.get("isError") else result.get("structuredContent") or {}

    # ------------------------------------------------------------- a call
    def _work(self) -> None:
        while (msg := self._calls.get()) is not None:
            try:
                self._call(msg)
            except OSError:  # one of the two is gone
                if self.over:
                    return  # as it should be: the driver is stopped once the agent went away
                os._exit(1)
            except Exception as e:  # never leave the agent without an answer
                self._refuse(msg["id"], f"HeyAgent could not do that: {e}")

    def _refuse(self, rid: Any, why: str) -> None:
        self._to_agent({"jsonrpc": "2.0", "id": rid,
                        "result": {"content": [{"type": "text", "text": why}], "isError": True}})

    def _call(self, msg: dict[str, Any]) -> None:
        rid, params = msg["id"], msg.get("params") or {}
        tool, inp = str(params.get("name") or ""), params.get("arguments") or {}
        if tool in HIDDEN:
            self._refuse(rid, "Refused: HeyAgent takes care of that.")
            return
        why = self._objection(tool, inp)
        if rid in self._cancelled:  # the agent stopped waiting while you were asked
            self._cancelled.discard(rid)
            return
        if why:
            self._refuse(rid, why)
            return
        if tool in self._takes_session:
            params["arguments"] = inp = {**inp, "session": self.agent}
            msg = {**msg, "params": params}
        acts = not computer.only_looks(tool, inp)
        if self.own_cursor and tool in self._takes_session:
            self._question("set_agent_cursor", session=self.agent, enabled=False)  # or there would be two
        done = self._busy[rid] = threading.Event()
        self._to_driver(msg)
        if self.own_cursor:
            self._follow(done, press=tool in _PRESSES, moves=acts or tool == "hover")
        done.wait()

    def _objection(self, tool: str, inp: dict[str, Any]) -> str | None:
        """Why this can't go ahead, or None when it can. Asks you when it has to."""
        name = computer.TOOL_PREFIX + tool
        kind = computer.classify(name, inp)
        if kind == computer.READ:
            return None
        if self.mode == READ_ONLY:
            return ONLY_LOOK
        if computer.on_the_desktop(inp):
            return USE_A_WINDOW
        takeover = kind == computer.TAKEOVER
        if takeover and self.real_mouse == "never":
            return NEVER_MOUSE
        if self.mode == APPROVE_ALL and not takeover:
            return None
        answer = self._ask({"tool_name": name, "tool_input": inp}, self.agent, self.timeout,
                           summary=computer.describe(name, inp), tool_key=f"{name}:takeover" if takeover else name,
                           once=takeover)
        if answer is None:
            return NOBODY
        said = answer["hookSpecificOutput"]
        return None if said["permissionDecision"] == "allow" else said["permissionDecisionReason"]

    # ------------------------------------------------------------- the cursor
    def _where(self) -> tuple[float, float] | None:
        at = self._question("get_agent_cursor_state", session=self.agent).get("position")
        return (at["x"], at["y"]) if isinstance(at, dict) and "x" in at and "y" in at else None

    def _follow(self, done: threading.Event, press: bool, moves: bool) -> None:
        """Take the cursor along to where the driver works, for as long as it does."""
        if not moves:
            self.pointer.stay()
            return
        last = None
        while True:
            over = done.wait(POLL_S)
            at = self._where()
            if at and (at != last):
                self.pointer.move(*at)
                if press:
                    self.pointer.press()
                last = at
            if over:
                break


def _ask_daemon(*args: Any, **kwargs: Any) -> dict[str, Any] | None:
    from heyagent.approve import ask_daemon

    return ask_daemon(*args, **kwargs)


def _parse(line: bytes) -> dict[str, Any] | None:
    try:
        msg = json.loads(line)
    except ValueError:
        return None
    return msg if isinstance(msg, dict) else None


def _with_all_tools(command: list[str]) -> list[str]:
    """Newer drivers offer three packed tools, unless they are asked for all of them. Only those say
    exactly where they click and whether that needs your mouse."""
    if command[1:] != ["mcp"]:
        return command
    try:
        about = subprocess.run([*command, "--help"], stdin=subprocess.DEVNULL, capture_output=True, timeout=15,
                               creationflags=NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError):
        return command
    return [*command, "--legacy-mcp"] if b"--legacy-mcp" in about else command


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="heyagent.cursor.gate")
    p.add_argument("--agent", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--color", required=True)
    p.add_argument("--mode", default=ASK)
    p.add_argument("--timeout", type=float, default=90)
    p.add_argument("--real-mouse", default="ask")
    p.add_argument("--home", default="")
    p.add_argument("command", nargs="+")
    a = p.parse_args(argv)
    if a.home:  # some agents start their servers with an almost empty environment
        os.environ["HEYAGENT_HOME"] = a.home
    try:
        driver = subprocess.Popen(_with_all_tools(a.command), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  creationflags=NO_WINDOW)
    except OSError as e:
        print(f"Cua Driver could not be started: {e}", file=sys.stderr)
        return 1
    pointer = Pointer(a.name, a.color)
    gate = Gate(driver, sys.stdout.buffer, pointer if pointer.start() else None, agent=a.agent, mode=a.mode,
                timeout=a.timeout, real_mouse=a.real_mouse)
    try:
        gate.run(sys.stdin.buffer)
    finally:
        pointer.close()
        kill_tree(driver)
    os._exit(0)  # a thread can still be waiting for your answer


if __name__ == "__main__":
    raise SystemExit(main())

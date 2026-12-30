"""What stands between an agent and Cua Driver: `python -m heyagent.cursor.gate --agent codex ...`.

The agent talks to this as its MCP server for the screen, and this talks to `cua-driver mcp`. So the same
rules hold for every agent, whatever its own permission settings are:
  * looking is free, acting asks you out loud (with "Approve all" only before something big)
  * whatever would move your real mouse is refused when there is another way, and else asked every time. With
    "Approve all" it isn't asked either, and `real_mouse = "never"` refuses it in every mode
  * the agent's own cursor, in its color, goes to where it works. Its subagents get smaller ones with their names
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
import time
from typing import IO, Any, Callable

from heyagent import big, computer
from heyagent.cursor import helpers
from heyagent.cursor.seen import Seen
from heyagent.cursor.window import SMALL, Pointer
from heyagent.permissions import APPROVE_ALL, ASK, READ_ONLY
from heyagent.proc import NO_WINDOW, kill_tree

POLL_S = 0.03  # how often to look where the driver works while it does
ANSWER_S = 5.0  # for our own short questions to the driver
PUT_AWAY_S = 60.0  # after a subagent's last call. Its cursor has faded by then, and comes back if it goes on

# Nothing for an agent: they are about the driver itself, or the gate does them.
HIDDEN = {
    "set_agent_cursor", "get_agent_cursor_state", "start_session", "end_session", "get_session", "list_sessions",
    "get_config", "set_config", "debug_window_info", "check_for_update", "check_permissions", "health_report",
    "start_recording", "stop_recording", "get_recording_state", "parse_visual_regions",
}
_PRESSES = {"click", "drag", "invoke_menu", "browser_click", "run_steps"}

# From MCP 2026-07-28 on nobody says hello first: every request says who asks, and one that doesn't is an error.
_META = "io.modelcontextprotocol/"
_WHO_ASKS = tuple(_META + key for key in ("protocolVersion", "clientInfo", "clientCapabilities"))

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


class _Hand:
    """Whose turn it is on the screen: the agent, or one of its subagents."""

    def __init__(self, session: str, pointer: Any) -> None:
        self.session, self.pointer = session, pointer
        self.used = time.monotonic()


class Gate:
    def __init__(self, driver: Any, out: IO[bytes], pointer: Any, *, agent: str, mode: str = ASK,
                 timeout: float = 90, real_mouse: str = "ask",
                 ask: Callable[..., dict[str, Any] | None] | None = None,
                 ask_whose: Callable[[str, str], dict[str, Any] | None] | None = None,
                 new_pointer: Callable[[str], Any] | None = None) -> None:
        self.driver, self.out, self.pointer = driver, out, pointer
        self.agent, self.mode, self.timeout, self.real_mouse = agent, mode, timeout, real_mouse
        self._ask = ask or _ask_daemon
        self._ask_whose = ask_whose or helpers.ask_daemon
        self._new_pointer = new_pointer  # a small one for a subagent, by its name
        self.own_cursor = pointer is not None
        self._helpers: dict[str, _Hand] = {}
        self._helpers_seen = itertools.count(1)
        self.over = False  # the agent went away
        self._takes_session: set[str] = set()  # tools with a `session`, which says whose cursor it is
        self._who_asks: dict[str, Any] = {}  # what the agent's requests say about it, for our own ones
        self._seen = Seen()  # what the buttons are called
        self._part = False  # the call at the driver reads only some of a window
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
        meta = (msg.get("params") or {}).get("_meta")
        if "id" in msg and isinstance(meta, dict) and _WHO_ASKS[0] in meta:
            self._who_asks = {key: meta[key] for key in _WHO_ASKS if key in meta}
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
                if method in ("initialize", "server/discover") and isinstance(result, dict):
                    # Its own are about its command line.
                    result["instructions"] = computer.PROMPT + (big.PROMPT if self.mode == APPROVE_ALL else "")
                elif method == "tools/list" and isinstance(result, dict):
                    self._offer(result)
                elif rid in self._busy and isinstance(result, dict):
                    self._seen.read(result, self._part)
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
            if self.mode == APPROVE_ALL and known and not computer.only_looks(tool["name"], {}):
                known[big.ASK_FIRST] = big.ASK_FIRST_SCHEMA
        result["tools"] = tools

    def _question(self, tool: str, **args: Any) -> dict[str, Any]:
        """A call of our own. Returns what it says, or {} when it can't."""
        rid = f"heyagent-{next(self._numbers)}"
        answer = self._ours[rid] = queue.SimpleQueue()
        params = {"name": tool, "arguments": args, **({"_meta": self._who_asks} if self._who_asks else {})}
        self._to_driver({"jsonrpc": "2.0", "id": rid, "method": "tools/call", "params": params})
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
        result = {"content": [{"type": "text", "text": why}], "isError": True}
        if self._who_asks:
            result["resultType"] = "complete"  # the newer protocol wants to know
        self._to_agent({"jsonrpc": "2.0", "id": rid, "result": result})

    def _call(self, msg: dict[str, Any]) -> None:
        rid, params = msg["id"], msg.get("params") or {}
        tool, inp = str(params.get("name") or ""), params.get("arguments") or {}
        if tool in HIDDEN:
            self._refuse(rid, "Refused: HeyAgent takes care of that.")
            return
        added = inp.pop(computer.HELPER, None) if isinstance(inp, dict) else None
        said = inp.pop(big.ASK_FIRST, None) if isinstance(inp, dict) else None
        why = self._objection(tool, inp, str(said or "").strip())
        if rid in self._cancelled:  # the agent stopped waiting while you were asked
            self._cancelled.discard(rid)
            return
        if why:
            self._refuse(rid, why)
            return
        if tool in self._takes_session:
            hand = self._hand(helpers.whose(params, added, lambda number: self._ask_whose(self.agent, number)))
            params["arguments"] = inp = {**inp, "session": hand.session}
            msg = {**msg, "params": params}
        else:
            hand = self._hand(None)
        acts = not computer.only_looks(tool, inp)
        if self.own_cursor and tool in self._takes_session:
            self._question("set_agent_cursor", session=hand.session, enabled=False)  # or there would be two
        self._part = tool == "run_steps" or bool(isinstance(inp, dict) and (inp.get("since") or inp.get("query")))
        done = self._busy[rid] = threading.Event()
        self._to_driver(msg)
        if self.own_cursor:
            self._follow(hand, done, press=tool in _PRESSES, moves=acts or tool == "hover")
        done.wait()

    def _objection(self, tool: str, inp: dict[str, Any], said: str = "") -> str | None:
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
        about: dict[str, Any] = {"summary": computer.describe(name, inp), "once": takeover,
                                 "tool_key": f"{name}:takeover" if takeover else name}
        if self.mode == APPROVE_ALL:
            found = self._seen.big(tool, inp) or (("said", said) if said else None)
            if found is None:
                return None
            about = {"summary": found[1], "once": False, "tool_key": f"big:{found[0]}", "big": True}
        answer = self._ask({"tool_name": name, "tool_input": inp}, self.agent, self.timeout, **about)
        if answer is None:
            return NOBODY
        said = answer["hookSpecificOutput"]
        return None if said["permissionDecision"] == "allow" else said["permissionDecisionReason"]

    # ------------------------------------------------------------- the cursor
    def _hand(self, who: helpers.Helper | None) -> _Hand:
        """A subagent gets a small cursor of its own, and a place of its own at the driver. The ones that
        are long done are put away."""
        now = time.monotonic()
        for key, old in list(self._helpers.items()):
            if now - old.used > PUT_AWAY_S and (who is None or key != who.id):
                self._put_away(self._helpers.pop(key))
        if who is None:
            return _Hand(self.agent, self.pointer)
        hand = self._helpers.get(who.id)
        if hand is None:
            pointer = self._new_pointer(who.name) if self.own_cursor and self._new_pointer else None
            hand = _Hand(f"{self.agent}-{next(self._helpers_seen)}", pointer or self.pointer)
            self._helpers[who.id] = hand
        hand.used = now
        return hand

    def _put_away(self, hand: _Hand) -> None:
        if hand.pointer is not None and hand.pointer is not self.pointer:
            hand.pointer.close()

    def close(self) -> None:
        for hand in list(self._helpers.values()):
            self._put_away(hand)
        if self.pointer is not None:
            self.pointer.close()

    def _where(self, session: str) -> tuple[float, float] | None:
        at = self._question("get_agent_cursor_state", session=session).get("position")
        return (at["x"], at["y"]) if isinstance(at, dict) and "x" in at and "y" in at else None

    def _follow(self, hand: _Hand, done: threading.Event, press: bool, moves: bool) -> None:
        """Take the cursor along to where the driver works, for as long as it does."""
        if not moves:
            hand.pointer.stay()
            return
        last = None
        while True:
            over = done.wait(POLL_S)
            at = self._where(hand.session)
            if at and (at != last):
                hand.pointer.move(*at)
                if press:
                    hand.pointer.press()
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

    def small(name: str) -> Pointer | None:
        p = Pointer(name, a.color, SMALL)
        return p if p.start() else None

    gate = Gate(driver, sys.stdout.buffer, pointer if pointer.start() else None, agent=a.agent, mode=a.mode,
                timeout=a.timeout, real_mouse=a.real_mouse, new_pointer=small)
    try:
        gate.run(sys.stdin.buffer)
    finally:
        gate.close()
        kill_tree(driver)
    os._exit(0)  # a thread can still be waiting for your answer


if __name__ == "__main__":
    raise SystemExit(main())

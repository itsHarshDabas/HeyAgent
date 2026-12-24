"""A running agent CLI: started ahead of the turn, and for some kept open between turns."""

from __future__ import annotations

import json
import queue
import subprocess
import threading
import time
from collections import deque
from typing import Any, Iterator

from heyagent.proc import NO_WINDOW, kill_tree

# Output that belongs to a turn. When a waiting process shows any of it, it is doing something nobody
# asked for (or has failed), and its next answer could be mistaken for the reply to your next message.
_TURN_EVENTS = {"user", "assistant", "stream_event", "result", "error"}


class CliProcess:
    """`identity` is everything the process was started with; a change in it needs another process."""

    def __init__(self, args: list[str], env: dict[str, str], cwd: str | None, identity: Any,
                 session_id: str | None) -> None:
        self.identity = identity
        self.session_id = session_id
        self.idle_since = time.monotonic()
        self.idle_since_clock = time.time()  # the same moment, to compare with file times
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._errors: deque[str] = deque(maxlen=50)
        self.popen = subprocess.Popen(
            args,
            env=env,
            cwd=cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=NO_WINDOW,
            start_new_session=True,  # its own process group, so kill_tree reaches its children
        )
        # Read all the time: a process that fills an unread pipe stops.
        threading.Thread(target=self._read_output, daemon=True, name="agent-out").start()
        self._error_reader = threading.Thread(target=self._read_errors, daemon=True, name="agent-err")
        self._error_reader.start()

    def _read_output(self) -> None:
        try:
            for line in self.popen.stdout:
                self._lines.put(line)
        except (OSError, ValueError):
            pass
        self._lines.put(None)

    def _read_errors(self) -> None:
        try:
            for line in self.popen.stderr:
                self._errors.append(line)
        except (OSError, ValueError):
            pass

    @property
    def errors(self) -> str:
        self._error_reader.join(timeout=1)
        return "".join(self._errors).strip()

    def send(self, text: str, last: bool) -> None:
        """Write to its stdin. `last` closes it, which tells the CLI that the prompt is complete."""
        try:
            self.popen.stdin.write(text)
            if last:
                self.popen.stdin.close()
            else:
                self.popen.stdin.flush()
        except (OSError, ValueError):
            pass  # it quit without reading; its own error message says why

    def lines(self) -> Iterator[str]:
        """What it prints, until its output ends."""
        while (line := self._lines.get()) is not None:
            yield line

    def events(self) -> Iterator[dict[str, Any]]:
        """JSON events until its output ends."""
        for line in self.lines():
            event = _parse(line)
            if event is not None:
                yield event

    def usable(self) -> bool:
        """True while it just sits there, waiting for a message. Takes what it printed meanwhile."""
        while True:
            try:
                line = self._lines.get_nowait()
            except queue.Empty:
                return self.popen.poll() is None
            if line is None or (_parse(line) or {}).get("type") in _TURN_EVENTS:
                return False

    def rest(self, session_id: str | None) -> None:
        """Its turn is over, and it waits for the next one of this session."""
        self.session_id = session_id
        self.idle_since, self.idle_since_clock = time.monotonic(), time.time()

    def close(self) -> None:
        """Let it finish by itself, and end it if it doesn't. Returns at once."""
        def end() -> None:
            try:
                self.popen.stdin.close()
            except (OSError, ValueError):
                pass
            try:
                self.popen.wait(timeout=3)
            except subprocess.TimeoutExpired:
                kill_tree(self.popen)
        threading.Thread(target=end, daemon=True, name="agent-close").start()

    def kill(self) -> None:
        kill_tree(self.popen)


def _parse(line: str) -> dict[str, Any] | None:
    line = line.strip()
    if not line.startswith("{"):
        return None
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None

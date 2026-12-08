"""A tiny thread-safe event bus used by the engine, the control server and the CLI."""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any, Callable

Event = dict[str, Any]


class EventBus:
    def __init__(self, history: int = 200) -> None:
        self._subs: list[Callable[[Event], None]] = []
        self._lock = threading.Lock()
        self.history: deque[Event] = deque(maxlen=history)

    def subscribe(self, fn: Callable[[Event], None]) -> Callable[[], None]:
        with self._lock:
            self._subs.append(fn)

        def unsubscribe() -> None:
            with self._lock:
                if fn in self._subs:
                    self._subs.remove(fn)

        return unsubscribe

    def emit(self, type_: str, **data: Any) -> Event:
        event: Event = {"type": type_, "ts": time.time(), **data}
        if type_ not in ("level",):
            self.history.append(event)
        with self._lock:
            subs = list(self._subs)
        for fn in subs:
            try:
                fn(event)
            except Exception:  # a broken subscriber must never kill the engine
                pass
        return event

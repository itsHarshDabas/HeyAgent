"""A tiny thread-safe event bus used by the engine, the control server and the CLI."""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any, Callable

Event = dict[str, Any]

# Only meaningful the moment they happen. Keeping them in the history pushed the conversation out of
# it: after one long streamed reply, a window that opened later showed an empty chat.
MOMENTARY = {"level", "partial", "snapshot", "speaking", "hearing", "user_speaking", "user_quiet", "models",
             "plugins", "whose_call", "whatsapp", "notice"}


class EventBus:
    def __init__(self, history: int = 200) -> None:
        self._subs: list[Callable[[Event], None]] = []
        self._lock = threading.Lock()
        self.history: deque[Event] = deque(maxlen=history)

    def subscribe(self, fn: Callable[[Event], None]) -> Callable[[], None]:
        return self.subscribe_with_history(fn, 0)[0]

    def subscribe_with_history(self, fn: Callable[[Event], None], count: int) -> tuple[Callable[[], None], list[Event]]:
        """Subscribe and get the last `count` events in one step: none is missed or delivered twice."""
        with self._lock:
            past = list(self.history)[-count:] if count > 0 else []
            self._subs.append(fn)

        def unsubscribe() -> None:
            with self._lock:
                if fn in self._subs:
                    self._subs.remove(fn)

        return unsubscribe, past

    def emit(self, type_: str, **data: Any) -> Event:
        event: Event = {"type": type_, "ts": time.time(), **data}
        with self._lock:
            if type_ not in MOMENTARY:
                self.history.append(event)
            subs = list(self._subs)
        for fn in subs:
            try:
                fn(event)
            except Exception:  # a broken subscriber must never kill the engine
                pass
        return event

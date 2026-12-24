"""Transcribing while the pause that ends your turn is still running.

A turn ends after `silence_ms` of silence. Recognizing the speech used to start only then; now it starts
soon after you stop, so the two overlap. Speaking on throws the result away.
"""

from __future__ import annotations

import threading
from typing import Callable


class EarlyTranscript:
    """The text of an utterance that may be over. `result()` waits for it."""

    def __init__(self, key: object, work: Callable[[], str]) -> None:
        self.key = key  # what it was made with (recognizer, hint)
        self.dropped = False  # set when you talk on; if the work hasn't begun by then, it never does
        self.looked_at = False
        self._done = threading.Event()
        self._text = ""
        self._error: Exception | None = None
        threading.Thread(target=self._run, args=(work,), daemon=True, name="early-stt").start()

    def _run(self, work: Callable[[], str]) -> None:
        try:
            if not self.dropped:
                self._text = work()
        except Exception as e:
            self._error = e
        finally:
            self._done.set()

    @property
    def done(self) -> bool:
        return self._done.is_set()

    @property
    def text(self) -> str:
        """What is known so far, "" while it isn't done or when it failed."""
        return self._text if self.done else ""

    def result(self) -> str:
        self._done.wait()
        if self._error is not None:
            raise self._error
        return self._text

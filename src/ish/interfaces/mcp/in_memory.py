"""Bring an index in memory up to date, for an ``ish-mcp`` with ``no_cache``.

No other process reads or writes such an index, so no daemon refreshes it. A call
of a tool looks at the files first, when the last look is old enough. No thread
runs while no call comes.
"""

import logging
import threading
import time
from collections.abc import Callable

from ish.application.progress import Progress
from ish.interfaces.python.api import Ish

log = logging.getLogger("ish.mcp")

# How long closing waits for a refresh that runs.
CLOSE_SECONDS = 5.0


class InMemory:
    """The index in memory of one session, and the last look at its files."""

    def __init__(
        self,
        session: Ish,
        seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Look again *seconds* after the last look, or never by itself for 0."""
        self._session = session
        self._seconds = seconds
        self._clock = clock
        self._looked: float | None = None
        # One refresh runs at a time, and one request waits for it at most.
        self._running = threading.Lock()
        self._asking = threading.Lock()
        self._waits = False
        self._threads: list[threading.Thread] = []
        self.step: str | None = None
        # Why the last refresh failed, or None. Whether no fill was complete then.
        self.failed: str | None = None
        self._unfilled = False

    @property
    def problem(self) -> str | None:
        """Return why the last refresh failed, or None when the index is good.

        After a first refresh that failed, the next question fills the index.
        """
        return None if self._unfilled and self._session.filled else self.failed

    def look(self) -> None:
        """Bring the index up to date when the last look is old enough.

        The session fills the index at its first question, so leave that to it. Wait
        first for a request that fills it now. After that, what the index holds
        answers while a refresh runs.
        """
        if not self._running.acquire(blocking=self._looked is None):
            return
        try:
            if self._looked is None:
                self._looked = self._clock()
            elif 0 < self._seconds <= self._clock() - self._looked:
                self._refresh()
        finally:
            self._running.release()

    def ask(self, begun: Callable[[], None], ended: Callable[[], None]) -> None:
        """Refresh on a thread. A request that did not begin takes this one too.

        Call *begun* before the thread starts, and *ended* as it ends.
        """

        def run() -> None:
            try:
                with self._running:
                    self._waits = False
                    self._refresh()
            finally:
                ended()

        with self._asking:
            if self._waits:
                return
            self._waits = True
            begun()
            thread = threading.Thread(target=run, name="ish-in-memory", daemon=True)
            self._threads = [t for t in self._threads if t.is_alive()] + [thread]
            thread.start()

    def close(self) -> None:
        """Wait a short time for each refresh that runs."""
        for thread in self._threads:
            thread.join(CLOSE_SECONDS)

    def _refresh(self) -> None:
        """Refresh the index. Give an error to the log, because the old one answers."""

        def note(step: Progress) -> None:
            self.step = str(step)

        self.step = "starting"
        try:
            self._session.refresh(note)
            self.failed = None
        except Exception as exc:
            self._unfilled = not self._session.filled
            self.failed = str(exc) or type(exc).__name__
            log.warning("Cannot refresh %s: %s", self._session.path, self.failed)
        finally:
            self._looked, self.step = self._clock(), None

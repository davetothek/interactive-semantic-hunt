"""Leave a server that sent no answer in time alone for a while.

A server can list its tree and then send nothing more. Each read of a
file then waits for its whole timeout, one after another, and a tree of
many files holds every tree that a refresh visits after it. So one
timeout makes each later request of that source fail at once.
"""

import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from threading import Lock

from ish.application.ports.file_source import FileSourceError

log = logging.getLogger(__name__)

# How long a source leaves its server alone after a timeout. A process
# that only reads files starts no new run, so the time alone ends the
# silence there.
SILENT_SECONDS = 300


class SourceTimeout(FileSourceError, TimeoutError):
    """The server of a tree sent no answer in time."""


class Silence:
    """Fail each request to a server at once after one that timed out.

    A source can begin a silence for another reason too. A silence ends after
    *seconds*, or at ``end()``, whichever is first. Any number of
    threads can ask at one time. A request that waits already ends at its own
    timeout.
    """

    def __init__(
        self,
        files: str,
        clock: Callable[[], float] = time.monotonic,
        seconds: int = SILENT_SECONDS,
    ) -> None:
        # The files that a silence leaves unread, for the warning.
        self._files = files
        self._clock = clock
        self._seconds = seconds
        self._since: float | None = None
        self._warned = False
        # Why the last silence began, which each later error repeats.
        self._reason = ""
        # The words of the warning about it, with no advice.
        self._told = ""
        self._lock = Lock()

    @contextmanager
    def guard(self) -> Iterator[None]:
        """Guard one request, which raises ``SourceTimeout`` for no answer in time.

        Raise ``SourceTimeout`` before the request during a silence.
        Start a silence when the request raises it. Each error of one
        silence has the same text, so a caller can count it once.
        """
        with self._lock:
            if self._is_silent():
                raise SourceTimeout(self._reason)
        try:
            yield
        except SourceTimeout as exc:
            with self._lock:
                if self._is_silent():
                    raise SourceTimeout(self._reason) from None
                self._since, self._warned = self._clock(), False
                self._reason = self._told = str(exc)
            raise

    def begin(self, reason: str, *, advice: str = "") -> None:
        """Start a silence for *reason*, the words of no timeout.

        A server can answer each request, and give no file. Each later request
        then fails as after a timeout, with *reason* and *advice*. The warning
        leaves the advice out, because its next words would be a part of a
        command there. Do nothing during a silence.
        """
        with self._lock:
            if not self._is_silent():
                self._since, self._warned = self._clock(), False
                self._told = reason
                self._reason = f"{reason} {advice}" if advice else reason

    def warn(self) -> None:
        """Log the reason once in a silence, not once for each file."""
        with self._lock:
            if self._warned:
                return
            self._warned = True
        log.warning(
            "%s. ish reads no more of %s for %d minutes, or until the next refresh.",
            self._told.rstrip("."),
            self._files,
            self._seconds // 60,
        )

    def caused(self, reason: str) -> bool:
        """Return True when *reason* is the text of the last timeout."""
        return reason == self._reason

    def is_past(self, reason: str) -> bool:
        """Return True when *reason* is of a silence that ended."""
        with self._lock:
            return self.caused(reason) and not self._is_silent()

    def end(self) -> None:
        """End a silence, so a new run asks the server again."""
        with self._lock:
            self._since = None

    def _is_silent(self) -> bool:
        """Return True during a silence. Hold ``_lock`` for the call."""
        return self._since is not None and self._clock() - self._since < self._seconds

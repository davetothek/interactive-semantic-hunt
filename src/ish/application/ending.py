"""Decide when the daemon ends by itself, and why.

``Keeping`` says when a program used it, how each round ended, and when it asks.
This module starts no thread and reads no file. The caller gives the look at the
disk, and each time is of one monotonic clock.
"""

from collections.abc import Callable

from ish.application.ports.daemon import StopReason

IDLE_SECONDS = 3600.0
"""How long the daemon stays after its last use, with no path in the watch list."""

FAILED_SECONDS = 600.0
"""How long the daemon of a host goes on after a failure with no success after it."""


def _nothing() -> StopReason | None:
    return None


class Ending:
    """Hold what decides the end of the daemon.

    *changed* returns why another daemon must do the work from now on, or None. It
    raises nothing. A daemon *of_host* has the environment of the program that
    started it, such as a sandbox with no network. So it ends when all work fails,
    and the next program starts one in its own environment.
    """

    def __init__(
        self,
        changed: Callable[[], StopReason | None] = _nothing,
        *,
        of_host: bool = False,
    ) -> None:
        self.changed = changed
        self._of_host = of_host
        self._used = 0.0
        # The first failure since the last success.
        self._failed: float | None = None

    def used(self, now: float) -> None:
        """Note that somebody needs the daemon."""
        self._used = now

    def succeeded(self) -> None:
        """Note a round that succeeded."""
        self._failed = None

    def failed(self, now: float) -> None:
        """Note a plan or a round that failed."""
        self._failed = now if self._failed is None else self._failed

    def due(self, now: float) -> StopReason | None:
        """Return why the daemon must end now. Ask only while no work runs."""
        failed = self._failed
        if self._of_host and failed is not None and now - failed >= FAILED_SECONDS:
            return StopReason.FAILED
        return StopReason.IDLE if now - self._used >= IDLE_SECONDS else None

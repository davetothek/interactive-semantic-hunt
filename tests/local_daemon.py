"""The daemon of a test, in the process of the test.

``conftest.py`` gives it to each test in place of the daemon of the user.
"""

from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from ish.application.ports.daemon import (
    Absence,
    DaemonState,
    NoDaemon,
    StateCallback,
    StopReason,
    TreeState,
)
from ish.settings import Settings


class NoStarter:
    """Fail the test whose program starts a daemon."""

    allowed = True

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def start(self) -> None:
        pytest.fail("This test starts a real ish daemon.")


class LocalDaemon:
    """Answer with *state*, or raise *absent*. No daemon runs at first."""

    def __init__(self) -> None:
        self.absent: NoDaemon | None = NoDaemon(Absence.NONE)
        self.state: DaemonState | None = None
        # What a ``stop`` call does, such as to free the lock of the daemon.
        self.ends: Callable[[], object] = lambda: None
        self.stopped: list[StopReason] = []
        self.old_service: str | None = None

    def runs(self, state: DaemonState | None = None) -> None:
        """Answer each call from now on."""
        self.absent, self.state = None, state

    def _answer(self) -> None:
        if self.absent is not None:
            raise self.absent

    def watch(
        self, trees: Sequence[Path], on_state: StateCallback | None = None
    ) -> list[TreeState]:
        self._answer()
        return [TreeState(tree) for tree in trees]

    def unwatch(self, trees: Sequence[Path]) -> None:
        self._answer()

    def index(
        self,
        trees: Sequence[Path],
        *,
        create: bool = True,
        reindex: bool = False,
        wait: bool = True,
        on_state: StateCallback | None = None,
    ) -> list[TreeState]:
        self._answer()
        return [TreeState(tree) for tree in trees]

    def status(self, trees: Sequence[Path] | None = None) -> DaemonState:
        self._answer()
        assert self.state is not None
        return self.state

    def stop(self, reason: StopReason) -> None:
        self._answer()
        self.stopped.append(reason)
        self.ends()

    def close(self) -> None:
        """Do nothing."""

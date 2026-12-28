"""The daemon with no loop and no thread, for a test that does each round itself."""

from collections.abc import Collection
from pathlib import Path

from ish import bootstrap
from ish.application.board import Board
from ish.application.keeping import Keeping
from ish.application.ports.daemon import ProblemKind, TreeState
from ish.application.problems import text_of
from ish.interfaces.indexer import InProcess
from tests.local_daemon import at_once


class KeptPaths:
    """What ``ish daemon`` builds for *paths*, with the work in this process.

    The clock stands still, so only ``refresh()`` starts a round.
    """

    def __init__(self, *paths: Path) -> None:
        self.paths: Collection[Path] = paths
        self.keeping = Keeping(
            [InProcess()],
            Board(),
            bootstrap.build_watch_list(),
            clock=lambda: 1000.0,
            start=at_once,
        )
        self.keeping.keep(paths)

    def refresh(self) -> bool:
        """Refresh each path once. Return True when no index was left out."""
        for path in self.paths:
            self.keeping.ask(path)
        while self.keeping.turn():
            pass
        return all(state.problem is None for state in self.states())

    def states(self) -> list[TreeState]:
        """Return the state of each index, as a program hears it."""
        return self.keeping.states()

    def left(self) -> dict[Path, str]:
        """Return each index that the last round left as it is, and why."""
        return {
            state.tree: text_of(state.problem)
            for state in self.states()
            if state.problem is not None and state.problem.kind is ProblemKind.LEFT
        }

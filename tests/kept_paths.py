"""The daemon with no loop and no thread, for a test that does each round itself."""

from collections.abc import Callable, Collection
from pathlib import Path

from ish import bootstrap
from ish.application.board import Board
from ish.application.keeping import Keeping
from ish.application.ports.indexer import Indexer
from ish.interfaces import heartbeat
from ish.interfaces.daemon._files import StatusFiles
from ish.interfaces.indexer import InProcess
from ish.settings import load_settings


def at_once(work: Callable[[], None]) -> Callable[[], None]:
    """Do *work* here, in place of a thread, so nothing is left to wait for."""
    work()
    return lambda: None


class KeptPaths:
    """What ``ish daemon`` builds for *paths*, with the work in this process.

    The test moves the clock, ``now``, so only ``refresh()`` starts a round.
    """

    def __init__(self, *paths: Path, indexer: Indexer | None = None) -> None:
        self.now = 1000.0
        self.paths: Collection[Path] = paths
        self.board = Board()
        self.keeping = Keeping(
            [indexer or InProcess()],
            self.board,
            bootstrap.build_watch_list(),
            clock=lambda: self.now,
            start=at_once,
        )
        index = bootstrap.index_dir(load_settings(projects=False)).resolve()
        self.files = StatusFiles(
            self.keeping, self.board, index, clock=lambda: self.now
        )
        self.keeping.keep(paths)

    def plan(self) -> None:
        """Plan each path, do no round, and write the status files."""
        for _path in self.paths:
            assert self.keeping.turn()
        self.write()

    def refresh(self) -> bool:
        """Refresh each path once. Return True when no index was left out."""
        for path in self.paths:
            self.keeping.ask(path)
        while self.keeping.turn():
            self.write()
        self.write()
        return all(state.problem is None for state in self.board.states())

    def write(self) -> None:
        """Write the status files as the thread of the daemon does."""
        self.files.turn(self.files._listener.take(0))

    def status(self, path: Path | None = None) -> heartbeat.Status:
        """Return what the status file of *path*, or of the only path, says."""
        (only,) = [path] if path is not None else self.paths
        status = heartbeat.read(heartbeat.status_for(only))
        assert status is not None
        return status

    def close(self) -> None:
        """Take the status files away."""
        self.files.close()

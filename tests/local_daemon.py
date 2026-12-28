"""The daemon of a test, in the process of the test.

``conftest.py`` gives it to each test in place of the daemon of the user. The
fakes of the test reach each refresh that it does.
"""

import itertools
import logging
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from queue import SimpleQueue

import pytest

from ish import bootstrap
from ish.application import refresh as refresh_module
from ish.application.board import Board
from ish.application.keeping import POST_SECONDS, Keeping
from ish.application.ports.daemon import (
    Absence,
    DaemonState,
    NoDaemon,
    StateCallback,
    StopReason,
    TreeState,
)
from ish.application.ports.indexer import (
    IndexerFailed,
    Job,
    Owner,
    Plan,
    StepCallback,
    Stops,
    never,
)
from ish.interfaces.log_file import problem_for_a_person
from ish.settings import Settings, load_settings


def at_once(work: Callable[[], None]) -> Callable[[], None]:
    """Do *work* here, in place of a thread, so nothing is left to wait for."""
    work()
    return lambda: None


@contextmanager
def another_process() -> Iterator[None]:
    """Keep what a refresh warned of apart from what the program warned of."""
    said = dict(refresh_module._LEFT_OUT)
    try:
        yield
    finally:
        refresh_module._LEFT_OUT.clear()
        refresh_module._LEFT_OUT.update(said)


class TestIndexer:
    """The child of the daemon, in this process, over the settings of the program.

    The tests of ``ish.interfaces.indexer`` cover the real one. It loads no model
    to keep it warm, because a test counts what its embedder gets.
    """

    __test__ = False

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def plan(
        self,
        path: Path,
        *,
        create: bool = False,
        checkouts: bool = False,
        stops: Stops = never,
    ) -> Plan | None:
        trees, identities = bootstrap.plan_refresh(
            self._settings,
            path,
            checkouts=checkouts,
            create=create,
            whole=not checkouts,
        )
        owners = tuple(Owner(tree, identities.get(tree)) for tree in trees)
        return Plan(path, owners, bootstrap.repository_identity(path))

    def refresh(self, job: Job, on_step: StepCallback, stops: Stops = never) -> None:
        try:
            with another_process():
                left = bootstrap.refresh_index(
                    self._settings,
                    job.owner.tree,
                    job.owner.identity,
                    on_step,
                    create=job.create,
                    reindex=job.reindex,
                )
        except Exception as exc:
            raise IndexerFailed(problem_for_a_person(exc)) from exc
        if left is not None:
            on_step(left)

    def stop(self) -> None:
        """Do nothing."""

    kill = stop


class _Told(Board):
    """A board that gives *tell* each state, where a real listener can miss one."""

    def __init__(self, tell: Callable[[TreeState], None]) -> None:
        super().__init__()
        self._tell = tell

    def post(self, state: TreeState) -> None:
        super().post(state)
        self._tell(state)


class NoStarter:
    """Fail the test whose program starts a daemon."""

    allowed = True

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def start(self) -> None:
        pytest.fail("This test starts a real ish daemon.")


THREAD = "ish-local-daemon"


def _not_of_the_daemon(record: logging.LogRecord) -> bool:
    """Return False for a record of the daemon, which has a log of its own."""
    return record.threadName != THREAD


class LocalDaemon:
    """Answer with *state*, or raise *absent*. No daemon runs at first.

    An ``index`` call starts this one, unless the test gives another *absent*. It
    refreshes with the real loop on a thread, which goes on when the caller leaves.
    """

    def __init__(self) -> None:
        self.absent: NoDaemon | None = NoDaemon(Absence.NONE)
        # Those of the program that asked for this daemon last.
        self.settings: Settings | None = None
        self.threads: list[threading.Thread] = []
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
        if self.absent is not None and self.absent.kind is not Absence.NONE:
            raise self.absent
        assert wait, "No program asks for a round and leaves."
        states: SimpleQueue[TreeState | None] = SimpleQueue()
        seconds = itertools.count(0.0, POST_SECONDS)
        keeping = Keeping(
            [TestIndexer(self.settings or load_settings())],
            _Told(lambda state: states.put(state) if state.tree in trees else None),
            bootstrap.build_watch_list(),
            clock=lambda: next(seconds),
            start=at_once,
        )
        request = keeping.refresh(trees, create=create, reindex=reindex)

        def work() -> None:
            try:
                while request.waiting:
                    keeping.turn()
            finally:
                states.put(None)

        for logger in (logging.getLogger("ish"), logging.getLogger()):
            for handler in logger.handlers:
                handler.addFilter(_not_of_the_daemon)
        thread = threading.Thread(target=work, name=THREAD)
        self.threads.append(thread)
        thread.start()
        while (state := states.get()) is not None:
            if on_state is not None:
                on_state(state)
        thread.join()
        return request.ends()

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

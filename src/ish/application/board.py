"""Hold the state of each index, and give it to each program that listens.

The thread that refreshes an index must never wait for a program that
reads slowly. So the board writes to nobody. It leaves the last state of
each index with each listener, and the thread of a listener takes it from
there when it is ready.
"""

import threading
from collections.abc import Iterable, Sequence
from pathlib import Path
from types import TracebackType

from ish.application.ports.daemon import TreeState


class Board:
    """The last state of each index, and the listeners of each.

    Any thread can call any method. One lock guards the board and its
    listeners. No thread holds it while it waits or writes to a program, so
    ``post()`` never waits for a listener.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._states: dict[Path, TreeState] = {}
        self._listeners: set[Listener] = set()

    def post(self, state: TreeState) -> None:
        """Take *state* as the state of its tree, and leave it with each listener.

        The caller chooses how often it posts a step of a round.
        """
        with self._lock:
            self._states[state.tree] = state
            for listener in self._listeners:
                listener._leave(state)

    def states(self, trees: Sequence[Path] | None = None) -> list[TreeState]:
        """Return the state of each of *trees*, or of each index with a state.

        An index that nobody posted a state of is idle, with no last check.
        """
        with self._lock:
            return self._read(self._states if trees is None else trees)

    def listen(self) -> "Listener":
        """Return a new listener, which follows no tree yet. Close it at the end."""
        listener = Listener(self, self._lock)
        with self._lock:
            self._listeners.add(listener)
        return listener

    def _read(self, trees: Iterable[Path]) -> list[TreeState]:
        """Return the state of each of *trees*. The caller holds the lock."""
        return [self._states.get(tree) or TreeState(tree) for tree in trees]

    def _drop(self, listener: "Listener") -> None:
        """Forget *listener*. The caller holds the lock."""
        self._listeners.discard(listener)


class Listener:
    """The states that one program did not take yet, at most one for each tree.

    ``Board.listen()`` makes it. One thread calls ``take()``. Any thread can
    call the other methods, also while that thread waits in ``take()``. Use
    it in a ``with`` statement, or call ``close()``.
    """

    def __init__(self, board: Board, lock: threading.Lock) -> None:
        self._board = board
        # The condition shares the lock of the board, so a state arrives and
        # a listener closes in one order for every thread.
        self._arrived = threading.Condition(lock)
        self._trees: set[Path] = set()
        self._waiting: dict[Path, TreeState] = {}
        self._closed = False

    def __enter__(self) -> "Listener":
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.close()

    @property
    def closed(self) -> bool:
        """Return True after ``close()``."""
        with self._arrived:
            return self._closed

    def follow(self, trees: Sequence[Path]) -> list[TreeState]:
        """Follow *trees* too, and return the state of each now.

        A state that comes after these waits for ``take()``, so the last one
        is never lost between the two.
        """
        with self._arrived:
            self._trees.update(trees)
            return self._board._read(trees)

    def unfollow(self, trees: Sequence[Path]) -> None:
        """Follow *trees* no more, and drop a state of them that waits."""
        with self._arrived:
            self._trees.difference_update(trees)
            for tree in trees:
                self._waiting.pop(tree, None)

    def take(self, seconds: float | None = None) -> list[TreeState]:
        """Return the last state of each tree that has a new one, and wait for one.

        Wait at most *seconds*, or with None until a state comes. Return an
        empty list when none came in that time, or when the listener closed.
        """
        with self._arrived:
            self._arrived.wait_for(lambda: self._waiting or self._closed, seconds)
            taken = list(self._waiting.values())
            self._waiting.clear()
            return taken

    def close(self) -> None:
        """Leave the board, drop what waits, and end a ``take()`` that waits."""
        with self._arrived:
            self._closed = True
            self._board._drop(self)
            self._waiting.clear()
            self._arrived.notify_all()

    def _leave(self, state: TreeState) -> None:
        """Keep *state* when its tree is followed. The caller holds the lock."""
        if state.tree in self._trees:
            self._waiting[state.tree] = state
            self._arrived.notify_all()

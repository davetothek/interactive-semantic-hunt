"""Decide which index is due for a refresh now, and when the next one is.

An index of the watch list is due on its interval for as long as it is in
the list. Any other index is due on its interval while somebody uses it.
A use is a search or a request, never an open connection: a window that
stays open over a weekend must not keep a model loaded.

This module runs nothing. A loop asks for the trees that are due, begins a
round of one, does the work, and says how the round ended.
"""

import math
import threading
from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import Path

IN_USE_SECONDS = 600.0
"""How long an index stays in use after the last use of it."""

WAITS = (30.0, 60.0, 300.0, 1800.0)
"""The seconds to wait after the first failure in a row, the second, and so on.

The last one holds for each later failure.
"""

PARKED_SECONDS = 21600.0
"""How long an index rests after a round that gave no sign. A request ends the rest.

Each such round holds a child process for most of an hour or more.
"""


@dataclass(frozen=True, slots=True)
class Round:
    """One refresh of the index of *tree*, and what it must do.

    *number* counts the rounds of this tree from 1. With *create*, build an
    index that is not there. With *reindex*, read every file again.
    """

    tree: Path
    number: int
    create: bool
    reindex: bool


@dataclass(slots=True)
class _Index:
    """What the schedule knows about one index. Each time is of the clock."""

    listed: bool = False
    used: float = -math.inf
    # The seconds between two rounds, or None until somebody knows them.
    interval: float | None = None
    # The end of the last round that succeeded.
    checked: float = -math.inf
    # The failures in a row, and the end of the last one.
    failures: int = 0
    failed: float = -math.inf
    # The seconds to wait after that end.
    wait: float = 0.0
    begun: int = 0
    ended: int = 0
    # When the first request that waits wants its round. ``passed()`` sets a
    # time that is still to come.
    asked: float | None = None
    # What the next round must do: for each request that waits, and for the
    # requests of a round that failed.
    create: bool = False
    reindex: bool = False
    # What the requests of the round that runs want: create, then reindex.
    taken: tuple[bool, bool] = (False, False)


class Watching:
    """Hold the schedule of every index, one entry for each tree.

    *clock* is monotonic and counts seconds.

    Any thread can call any method, and none waits for a round. One lock
    guards the schedule, for the time of one call. The loop that does the
    rounds calls ``due()``, ``begin()``, and one of ``succeeded()``,
    ``failed()``, and ``passed()``. Another thread that calls ``keep()``,
    ``use()``, ``ask()``, or ``learn()`` wakes that loop itself, because this
    class starts no thread and wakes none.
    """

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._indexes: dict[Path, _Index] = {}

    def keep(self, trees: Collection[Path]) -> None:
        """Take *trees* as the watch list, in place of the list before it."""
        with self._lock:
            for tree in trees:
                self._index(tree)
            for tree, index in self._indexes.items():
                index.listed = tree in trees

    def learn(
        self, tree: Path, *, interval: float | None = None, age: float | None = None
    ) -> None:
        """Take what the caller knows of the index of *tree*.

        *interval* is the seconds between two rounds, 0 for a round only when
        somebody asks. *age* is the seconds since the last check. Take it from
        the wall clock: a monotonic clock can stand still while the machine
        sleeps. A negative age means that the wall clock went back. It counts
        as 0, or changes nothing when the schedule knows a check. So a caller
        that repeats it holds no round back. This is no use of the index, and
        it ends no wait.
        """
        with self._lock:
            index = self._index(tree)
            if interval is not None:
                index.interval = interval
            if age is not None and (age >= 0 or index.checked == -math.inf):
                index.checked = self._clock() - max(0.0, age)

    def use(self, tree: Path) -> None:
        """Note a use of the index of *tree*. Do not end a wait after a failure."""
        with self._lock:
            self._index(tree).used = self._clock()

    def in_use(self, tree: Path) -> bool:
        """Return True while the last use of the index of *tree* still counts."""
        with self._lock:
            index = self._indexes.get(tree)
            return index is not None and self._clock() < index.used + IN_USE_SECONDS

    def end_use(self, tree: Path) -> None:
        """End the use of the index of *tree*. A request for a round stays.

        A program that deletes an index must call this after the delete. The
        round after a failed first build otherwise builds the index again.
        """
        with self._lock:
            self._index(tree).used = -math.inf

    def ask(self, tree: Path, *, create: bool = True, reindex: bool = False) -> int:
        """Ask for a round of *tree* that begins after this call. Return its number.

        The round is due at once, also after a failure. All requests that wait
        for one tree share one round, which does what any of them wants. A
        request is also a use.

        When that round fails, the next one does the same work. This ends when
        the index gets no more rounds without a request: it is out of use and
        not in the watch list, or its interval is 0.
        """
        with self._lock:
            index = self._index(tree)
            index.used = self._clock()
            if index.asked is None or index.asked > index.used:
                index.asked = index.used
            index.create = index.create or create
            index.reindex = index.reindex or reindex
            return index.begun + 1

    def answered(self, tree: Path, number: int) -> bool:
        """Return True when the round *number* of *tree* ended, in any way."""
        with self._lock:
            return self._index(tree).ended >= number

    def due(self) -> list[Path]:
        """Return each tree that is due now, the one that waits longest first.

        A tree whose round runs is not among them.
        """
        with self._lock:
            now = self._clock()
            waiting = [
                (at, tree) for tree, at in self._due_times(now).items() if at <= now
            ]
        return [tree for _at, tree in sorted(waiting, key=lambda pair: pair[0])]

    def seconds_until_due(self) -> float | None:
        """Return the seconds until a tree is due, 0 when one is due now.

        Return None when no tree gets due before the next call that changes
        the schedule. The end of a round is such a call.
        """
        with self._lock:
            now = self._clock()
            times = self._due_times(now).values()
            return max(0.0, min(times) - now) if times else None

    def begin(self, tree: Path) -> Round:
        """Begin a round of *tree*, which takes each request that waits for it.

        An index of the watch list is built when it is not there. Any other
        one is built only for a request. Raise ``ValueError`` while a round of
        the tree runs, because two rounds never write one index.
        """
        with self._lock:
            index = self._index(tree)
            if index.begun > index.ended:
                raise ValueError(f"A round of {tree} runs now")
            if index.asked is not None:
                index.failures = 0
            index.begun += 1
            begun = Round(
                tree=tree,
                number=index.begun,
                create=index.create or index.listed,
                reindex=index.reindex,
            )
            index.asked = None
            index.taken = (index.create, index.reindex)
            index.create = index.reindex = False
            return begun

    def succeeded(self, finished: Round, interval: float) -> None:
        """End *finished*. Take the *interval* that the round read for its tree.

        Change nothing when *finished* ended before: its worker can report late.
        """
        with self._lock:
            index = self._index(finished.tree)
            if not _runs(index, finished):
                return
            index.ended = finished.number
            index.interval = interval
            index.checked = self._clock()
            index.failures = 0

    def failed(self, finished: Round, seconds: float | None = None) -> None:
        """End *finished*, and wait longer after each failure in a row.

        With *seconds*, wait that long after this failure. The next round also
        does what the requests of this one want. Change nothing when *finished*
        ended before: its worker can report late.
        """
        with self._lock:
            index = self._index(finished.tree)
            if not _runs(index, finished):
                return
            index.ended = finished.number
            index.failures += 1
            index.failed = self._clock()
            index.wait = WAITS[min(index.failures, len(WAITS)) - 1]
            if seconds is not None:
                index.wait = seconds
            create, reindex = index.taken
            index.create = index.create or create
            index.reindex = index.reindex or reindex

    def passed(self, finished: Round, seconds: float) -> None:
        """End *finished*, which left its work to do.

        Another program writes the index, or the round stopped for other work. So
        the round is still owed, also when the use of the index ends meanwhile.
        Do it again after *seconds*, also with an interval of 0. This is no
        failure and no use. Change nothing when *finished* ended before.
        """
        with self._lock:
            index = self._index(finished.tree)
            if not _runs(index, finished):
                return
            index.ended = finished.number
            create, reindex = index.taken
            index.create = index.create or create
            index.reindex = index.reindex or reindex
            if index.asked is None:
                index.asked = self._clock() + seconds

    def _index(self, tree: Path) -> _Index:
        """Return the entry of *tree*. The caller holds the lock.

        Each method that changes an entry gets it here first. So when the index
        gets no more rounds without a request, the work of a failed round ends
        here, before a later use can bring it back.
        """
        index = self._indexes.setdefault(tree, _Index())
        if index.asked is None and not _repeats(index, self._clock()):
            index.create = index.reindex = False
        return index

    def _due_times(self, now: float) -> dict[Path, float]:
        """Return when each tree is due, without one that is not due by itself."""
        times = {}
        for tree, index in self._indexes.items():
            at = _due_at(index, now)
            if at is not None:
                times[tree] = at
        return times


def _runs(index: _Index, finished: Round) -> bool:
    """Return True when *finished* is the round of *index* that runs."""
    return index.ended < finished.number == index.begun


def _repeats(index: _Index, at: float) -> bool:
    """Return True when *index* gets rounds with no request at the time *at*."""
    if index.interval is not None and index.interval <= 0:
        return False
    return index.listed or at < index.used + IN_USE_SECONDS


def _due_at(index: _Index, now: float) -> float | None:
    """Return when *index* is due, or None when only a later call can say."""
    if index.begun > index.ended:
        return None
    if index.asked is not None:
        return index.asked
    if index.failures:
        at = index.failed + index.wait
    else:
        # An unknown interval holds no index back. Its first round reads it.
        at = index.checked + (index.interval or 0.0)
    return at if _repeats(index, max(at, now)) else None

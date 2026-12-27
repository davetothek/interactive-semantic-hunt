"""Decide which work runs next, and which work must stop for it.

The work is a plan of a path or a round of an index. It runs in one of a few
slots, one child process each. A round of hours must not hold the round of a
small tree. So a round that runs for long while other work waits stops once,
and joins the long queue. A round of the long queue runs to its end. One such
round runs at a time, so another slot stays free for the short work.

Two rounds that share their vectors never run at a time. Each would embed the
texts that the other one embeds. The one that is due first goes first, and the
other one waits for it.

This module starts nothing and stops nothing. ``Watching`` says what is due.
"""

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from pathlib import Path

SECOND_SECONDS = 10.0
"""How long the work in one slot runs before the next slot takes work.

A child is a process with its own parsers, so do not start one for a second.
"""

LONG_SECONDS = 60.0
"""How long a round runs before it must stop for work that waits."""

STEP_SECONDS = 120.0
"""How long that round has to reach its next step before it stops at once.

A dead disk gives no step, and one PDF can take an hour. So each round that is
not of the long queue holds the work behind it for ``LONG_SECONDS`` and this, and
for the end of its process. Several such rounds can pass ``IN_USE_SECONDS`` of
``watching.py``. An index of the watch list stays due then, and one that is only
in use does not.
"""


@dataclass(slots=True, eq=False)
class Work:
    """A plan of the path *tree*, or a round of the index of *tree*, that runs now.

    *since* is when it began, and *asked* when it was asked to stop. *gone* says
    that nothing needs it any more.
    """

    tree: Path
    since: float
    is_plan: bool = False
    asked: float | None = None
    gone: bool = False


class Slots:
    """The work in each of *count* slots, and the long queue.

    *shares* tells whether the indexes of two trees share their vectors. One
    thread calls the methods. Any thread can call ``must_stop()``.
    """

    def __init__(
        self,
        count: int,
        clock: Callable[[], float],
        shares: Callable[[Path, Path], bool] = lambda _one, _other: False,
    ) -> None:
        self._count = count
        self._clock = clock
        self._shares = shares
        self._running: list[Work] = []
        # The index of each round that stopped, the first one first. An index
        # stays here while its round of the long queue runs.
        self._long: list[Path] = []

    def keep(self, paths: Collection[Path], trees: Collection[Path]) -> None:
        """Stop each plan of a path not in *paths*, and each round not in *trees*."""
        for work in self._running:
            if work.tree not in (paths if work.is_plan else trees):
                work.gone = True

    def next(self, plans: Sequence[Path], rounds: Sequence[Path]) -> Work | None:
        """Take a slot for the work that comes next, and return that work.

        *plans* are the paths, and *rounds* the indexes, that are due. Return
        None when nothing is due or no slot is free for it.
        """
        now = self._clock()
        if len(self._running) == self._count or any(
            now - work.since < SECOND_SECONDS for work in self._running
        ):
            return None
        long, short, _later = self._line(rounds)
        if plans:
            work = Work(plans[0], now, is_plan=True)
        elif long or short:
            work = Work([*long, *short][0], now)
        else:
            return None
        self._running.append(work)
        return work

    def make_room(self, plans: Collection[Path], rounds: Collection[Path]) -> None:
        """Ask work that runs for long to stop for *plans* and *rounds*, which are due.

        The youngest work stops when it holds the last slot. A round that waits for
        vectors needs these and not a slot, so the round that holds them stops, also
        with a slot free. A round of the long queue never stops, and only its wait
        for vectors makes another round stop.
        """
        _long, short, later = self._line(rounds)
        if len(self._running) == self._count and (plans or short):
            self._ask([w for w in self._running if not self._is_queued(w)])
        for tree in later:
            self._ask(self._holders(tree) or ())

    def _ask(self, works: Collection[Work]) -> None:
        """Ask the youngest of *works* to stop, once it runs for long."""
        youngest = max(works, key=lambda work: work.since, default=None)
        if youngest is None or youngest.asked is not None:
            return
        if self._clock() - youngest.since >= LONG_SECONDS:
            youngest.asked = self._clock()

    def must_stop(self, work: Work, *, at_step: bool = False) -> bool:
        """Return True when *work* must stop now, with *at_step* between two steps."""
        if work.gone:
            return True
        if work.asked is None:
            return False
        return at_step or self._clock() - work.asked >= STEP_SECONDS

    def end(self, work: Work, *, stopped: bool) -> None:
        """Free the slot of *work*. A round that *stopped* joins the long queue.

        One that nothing needs joins no queue.
        """
        self._running.remove(work)
        if work.is_plan:
            return
        if work.tree in self._long:
            self._long.remove(work.tree)
        if stopped and not work.gone:
            self._long.append(work.tree)

    def ahead(self, rounds: Sequence[Path]) -> dict[Path, tuple[Path, ...]]:
        """Map each index of *rounds* that waits to those that run before it."""
        running = [work.tree for work in self._running if not work.is_plan]
        long, short, later = self._line([t for t in rounds if t not in running])
        line = [*running, *long, *short, *later]
        return {
            tree: tuple(line[:number])
            for number, tree in enumerate(line)
            if tree not in running
        }

    def _line(
        self, rounds: Collection[Path]
    ) -> tuple[list[Path], list[Path], list[Path]]:
        """Return the long round that can start now, the short ones, and the others.

        The long one comes first, or a line of short work that never ends holds
        it. The others wait for a round that runs or that is due before them.
        """
        new = [tree for tree in rounds if tree not in self._long]
        queue = [tree for tree in self._long if tree in rounds]
        # What can start, and what a later round must not pass. Two checkouts take
        # turns, or the rounds of one that overlap hold the other one for ever.
        now: list[Path] = []
        first: list[Path] = []
        for tree in rounds:
            holders = self._holders(tree)
            if holders is None:
                continue
            if not holders and not any(self._shares(tree, one) for one in first):
                now.append(tree)
            first.append(tree)
        short = [tree for tree in new if tree in now]
        long = [tree for tree in queue if tree in now][:1]
        now = [*long, *short]
        return long, short, [tree for tree in [*new, *queue] if tree not in now]

    def _holders(self, tree: Path) -> list[Work] | None:
        """Return the rounds that run and share their vectors with *tree*.

        Return None when *tree* waits for a long round that does not stop for it.
        That can take hours, so the rounds that are due later pass *tree*.
        """
        rounds = [work for work in self._running if not work.is_plan]
        holders = [work for work in rounds if self._shares(tree, work.tree)]
        others = [work for work in rounds if work not in holders]
        if any(map(self._is_queued, holders)) or (
            tree in self._long and any(map(self._is_long, others))
        ):
            return None
        return holders

    def _is_queued(self, work: Work) -> bool:
        """Return True for a round of the long queue, which runs to its end."""
        return not work.is_plan and work.tree in self._long

    def _is_long(self, work: Work) -> bool:
        return self._is_queued(work) or self._clock() - work.since >= LONG_SECONDS

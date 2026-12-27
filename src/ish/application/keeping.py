"""Keep the indexes of a list of paths current, one round at a time.

A path can mean several indexes: those below it, the one above it, and those
of the other checkouts of its repository. So each path has a plan, which the
``Indexer`` makes again on the interval of the path. An index that is new
below the path then joins. The rounds of the indexes have a schedule of their
own. A plan that is due runs before a round.

The list comes from a ``WatchList``, which the loop reads again while it runs. So
a person changes the paths of a program that never stops. An empty list ends
nothing: the next path of the list then needs no new start.

This module touches no file and no tree. A network disk that does not answer
holds the ``Indexer`` alone, and the program can still say what runs.
"""

import logging
import math
import threading
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import replace
from pathlib import Path

from ish.application.board import Board
from ish.application.ports.daemon import Phase, Problem, ProblemKind, TreeState
from ish.application.ports.indexer import Indexer, Job, Owner, Plan
from ish.application.ports.watch_list import WatchList
from ish.application.problems import problem_of, text_of
from ish.application.progress import HELD, REFRESH, Progress
from ish.application.refresh import next_look
from ish.application.watching import Watching
from ish.domain.address import words_of

log = logging.getLogger(__name__)

POST_SECONDS = 0.5
"""The least time between two posts of one stage. Embedding reports each batch."""

LIST_SECONDS = 30.0
"""The time between two reads of the watch list. A round that runs ends first."""

LOOK_SECONDS = 1.0
"""The longest wait for a round. On Windows, ctrl+c ends no wait before its end."""


class Keeping:
    """Do each plan and each round that is due, on the thread that calls ``run()``.

    *clock* is monotonic, and *wall* is the wall clock. The time of the last
    check of an index comes from another program, so its age needs *wall*.

    Only the thread of ``run()`` uses *indexer*. Any thread can call ``ask()``
    and ``plans()``.
    """

    def __init__(
        self,
        indexer: Indexer,
        board: Board,
        watch_list: WatchList,
        *,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self._indexer = indexer
        self._board = board
        self._watch_list = watch_list
        self._clock = clock
        self._wall = wall
        self._wake = threading.Event()
        # When each path needs a plan, and when each index needs a round.
        self._paths = Watching(clock)
        self._indexes = Watching(clock)
        self._plans: Mapping[Path, Plan] = {}
        # The paths of the last ``keep()``, and those that need a plan of their own.
        self._given: set[Path] = set()
        self._listed: set[Path] = set()
        self._list_read = clock()
        self._list_fails = False
        # The indexes with no check on record at their last plan or round. Only a
        # round of one of them builds it, so no other round makes a deleted index.
        self._unbuilt: set[Path] = set()
        # The paths whose next plan asks for a round of each of its indexes.
        self._asked: set[Path] = set()
        # The paths whose model the next round keeps loaded.
        self._cold: set[Path] = set()
        # The wait before the next look at each index that another program holds.
        self._looks: dict[Path, float] = {}

    def keep(self, paths: Collection[Path]) -> None:
        """Keep each index of *paths* current from now on, and no other one.

        Refresh each path with no plan now. That is a new path, and one that the
        list had inside another path, which can be gone from the list now.
        """
        self._given, self._listed = set(paths), set(paths)
        self._paths.keep(paths)
        plans = {path: plan for path, plan in self._plans.items() if path in paths}
        self._watch(plans)
        self._plans = plans
        for path in paths:
            if path not in plans:
                self.ask(path)

    def ask(self, path: Path) -> None:
        """Plan *path* again, and refresh each of its indexes, as soon as possible.

        A round that runs now began before this call, so each index gets one more.
        """
        self._asked.add(path)
        self._paths.ask(path)
        self._wake.set()

    def plans(self) -> Mapping[Path, Plan]:
        """Return the last plan of each path, without a path that is no directory."""
        return self._plans

    def run(self) -> None:
        """Do what is due until an interrupt ends the wait or the work."""
        while True:
            # Clear it before the look, so no call of ``ask()`` is lost.
            self._wake.clear()
            self._read_list()
            if not self.turn():
                self._wake.wait(min(LOOK_SECONDS, self._seconds_until_due()))

    def _read_list(self) -> None:
        """Take a change of the watch list, at most once each ``LIST_SECONDS``.

        A list that does not read, such as a file with a mistake, changes
        nothing. Say so once, until it reads again.
        """
        if self._clock() < self._list_read + LIST_SECONDS:
            return
        self._list_read = self._clock()
        try:
            paths = self._watch_list.trees()
        except Exception as exc:  # noqa: BLE001 - the program outlives a mistake
            if not self._list_fails:
                log.warning(
                    "Cannot read the watch list, so the paths stay as they were: %s",
                    words_of(str(exc)),
                )
            self._list_fails = True
            return
        self._list_fails = False
        if set(paths) != self._given:
            log.info("The watch list names %d paths now", len(paths))
            self.keep(paths)

    def turn(self) -> bool:
        """Do one plan, or else one round. Return False when nothing is due."""
        for path in self._paths.due():
            self._plan(path)
            return True
        due = self._indexes.due()
        if not due:
            return False
        self._line_up(due)
        self._refresh(due[0])
        return True

    def _seconds_until_due(self) -> float:
        times = (self._paths.seconds_until_due(), self._indexes.seconds_until_due())
        return min((at for at in times if at is not None), default=math.inf)

    def _plan(self, path: Path) -> None:
        """Ask which indexes *path* means now, and take what is known of each."""
        begun = self._paths.begin(path)
        asked = path in self._asked
        # A request from now on needs one more plan, so take this one now.
        self._asked.discard(path)
        if path not in self._listed:
            # The path left the list after somebody asked for it.
            self._paths.succeeded(begun, LIST_SECONDS)
            return
        try:
            plan = self._indexer.plan(path, create=True, checkouts=True)
        except Exception as exc:  # noqa: BLE001 - the program outlives one bad plan
            log.warning("Cannot refresh %s: %s", path, text_of(problem_of(exc)))
            self._owe(path, asked)
            self._paths.failed(begun)
            return
        found = {**self._plans, path: plan}
        plans = self._outermost({at: of for at, of in found.items() if of is not None})
        self._watch(plans)
        for owner in plans[path].owners if path in plans else ():
            if owner.checked is None:
                age = None
                self._unbuilt.add(owner.tree)
            else:
                age = self._wall() - owner.checked
                self._unbuilt.discard(owner.tree)
            self._indexes.learn(owner.tree, interval=owner.interval, age=age)
            if asked:
                self._indexes.ask(owner.tree, create=False)
        # Post the states first, so a reader of the plan sees what waits.
        self._line_up(self._indexes.due())
        self._plans = plans
        if plan is None:
            log.warning("Cannot refresh %s: it is not a directory.", path)
            self._owe(path, asked)
            self._paths.failed(begun)
            return
        self._cold.add(path)
        self._paths.succeeded(begun, plan.interval)

    def _outermost(self, plans: dict[Path, Plan]) -> dict[Path, Plan]:
        """Return *plans* without a path inside the tree of another one.

        The outer path keeps each index below it, so the inner one gets no plan
        again. Compare the resolved trees, because a link inside a tree can
        lead out of it.
        """
        trees = {plan.tree for plan in plans.values()}
        inner = {
            path
            for path, plan in plans.items()
            if not trees.isdisjoint(plan.tree.parents)
        }
        for path in inner:
            log.info("%s is inside another path of the list, so it gets no plan.", path)
            self._paths.end_use(path)
        self._listed -= inner
        self._paths.keep(self._listed)
        return {path: plan for path, plan in plans.items() if path not in inner}

    def _owe(self, path: Path, asked: bool) -> None:
        if asked:
            self._asked.add(path)

    def _watch(self, plans: Mapping[Path, Plan]) -> None:
        """Keep each index of *plans*, and no other one."""
        # Of two indexes that are due since one moment, the first one here runs.
        trees = [owner.tree for plan in plans.values() for owner in plan.owners]
        for plan in self._plans.values():
            for owner in plan.owners:
                if owner.tree not in trees:
                    self._indexes.end_use(owner.tree)
        self._indexes.keep(trees)

    def _line_up(self, due: Sequence[Path]) -> None:
        """Post that each index of *due* waits, and which ones run before it."""
        ahead = {tree: tuple(due[:number]) for number, tree in enumerate(due)}
        waited = [s.tree for s in self._board.states() if s.phase is Phase.WAITING]
        for state in self._board.states(list(dict.fromkeys([*due, *waited]))):
            phase = Phase.WAITING if state.tree in ahead else Phase.IDLE
            now = replace(state, phase=phase, behind=ahead.get(state.tree, ()))
            if now != state:
                self._board.post(now)

    def _refresh(self, tree: Path) -> None:
        """Do one round of the index of *tree*, and post how it ends."""
        path, owner = self._found(tree)
        begun = self._indexes.begin(tree)
        # The clients embed their queries, so keep the model of the path loaded.
        warm = path if path in self._cold else None
        if warm is not None:
            self._cold.remove(warm)
        (state,) = self._board.states([tree])
        state = replace(
            state,
            phase=Phase.REFRESHING,
            stage=REFRESH,
            checked=state.checked or owner.checked,
            behind=(),
        )
        self._board.post(state)
        posted = self._clock()
        left: Progress | None = None

        def note(step: Progress) -> None:
            nonlocal state, posted, left
            if step.left_out:
                left = step
            elif step.stage != state.stage or self._clock() - posted >= POST_SECONDS:
                # A new stage can be the last step for minutes.
                state = replace(
                    state,
                    stage=step.stage,
                    done=step.done,
                    total=step.total,
                    reused=step.reused,
                )
                self._board.post(state)
                posted = self._clock()

        create = begun.create and tree in self._unbuilt
        try:
            self._indexer.refresh(Job(owner, create=create, warm=warm), note)
        except Exception as exc:  # noqa: BLE001 - the program outlives one bad round
            left, problem = None, problem_of(exc)
            log.warning("Cannot refresh %s: %s", tree, text_of(problem))
        else:
            problem = None if left is None else _problem_in(left)
        look = self._looks.pop(tree, None)
        checked = state.checked
        if problem is None:
            self._indexes.succeeded(begun, owner.interval)
            self._unbuilt.discard(tree)
            checked = self._wall()
        elif left is not None and left.stage == HELD:
            self._looks[tree] = next_look(look, owner.interval)
            self._indexes.passed(begun, self._looks[tree])
        else:
            self._indexes.failed(begun)
        self._correct(tree, problem is None, left)
        self._board.post(TreeState(tree, checked=checked, problem=problem))

    def _found(self, tree: Path) -> tuple[Path | None, Owner]:
        """Return the index of *tree* in the plans, and the path that means it.

        A path can lose an index that somebody asked for just before. Such an
        index has no path, and gets one last round that builds nothing.
        """
        for path, plan in self._plans.items():
            for owner in plan.owners:
                if owner.tree == tree:
                    return path, owner
        return None, Owner(tree)

    def _correct(self, tree: Path, refreshed: bool, left: Progress | None) -> None:
        """Say in each plan of *tree* what its round found of an index to leave.

        A newer ish can take an index after the plan, and a person can give one
        back. A client reads the plan to know which index it must refresh itself.
        """
        found = {} if left is None else left.left
        plans = dict(self._plans)
        for path, plan in self._plans.items():
            if any(owner.tree == tree for owner in plan.owners):
                named = {**plan.left, **found}
                if refreshed:
                    named.pop(tree, None)
                plans[path] = replace(plan, left=named)
        self._plans = plans


def _problem_in(left: Progress) -> Problem:
    """Return why a round left its index as it is. The log says more."""
    kind = ProblemKind.LOCK if left.stage == HELD else ProblemKind.OTHER
    return Problem(kind, {"said": " ".join(left.left.values()) or str(left)})

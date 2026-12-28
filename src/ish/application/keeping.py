"""Keep the indexes of a list of paths current, with a few indexers.

A path can mean several indexes: those below it, the one above it, and those
of the other checkouts of its repository. So each path has a plan, which the
``Indexer`` makes again on the interval of the path. An index that is new
below the path then joins. The rounds of the indexes have a schedule of their
own. Each plan and each round runs on one ``Indexer``, and ``Slots`` decides
which work gets the next one that is free.

A program can use the index of a tree that no path means. That tree has a plan of
its own while the use lasts, which gives that index alone. The plan says whether
the index is there, and of which checkout it is.

One thread, the one of ``run()``, holds the schedule and starts the work. The
work waits for its indexer on a thread of its own, posts each step, and leaves
its end in a queue for the thread of ``run()``.

The list comes from a ``WatchList``, which the loop reads again while it runs. So
a person changes the paths while the program runs. ``Ending`` decides when the
program ends by itself, such as a time after the last use with an empty list.

This module touches no file and no tree. A network disk that does not answer
holds the ``Indexer`` alone, and the program can still say what runs.
"""

import contextlib
import logging
import math
import threading
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from queue import Empty, SimpleQueue

from ish.application.board import Board
from ish.application.ending import Ending
from ish.application.ports.daemon import (
    Phase,
    Problem,
    ProblemKind,
    StopReason,
    TreeState,
)
from ish.application.ports.index_catalog import RepositoryCheckout
from ish.application.ports.indexer import (
    Attempt,
    Indexer,
    IndexerFailed,
    IndexerStopped,
    Job,
    Owner,
    Plan,
)
from ish.application.ports.watch_list import WatchList
from ish.application.problems import problem_of, text_of
from ish.application.progress import HELD, LEFT, REFRESH, Progress
from ish.application.refresh import next_look
from ish.application.slots import Slots, Work
from ish.application.watching import PARKED_SECONDS, WAITS, Round, Watching

log = logging.getLogger(__name__)

POST_SECONDS = 0.5
"""The least time between two posts of one stage. Embedding reports each batch."""

LIST_SECONDS = 30.0
"""The time between two reads of the watch list."""

LOOK_SECONDS = 1.0
"""The longest wait for a round. On Windows, ctrl+c ends no wait before its end.

Work that waits for a slot also starts this soon after ``Slots`` allows it.
"""

END_SECONDS = 1.0
"""How long the work in each slot has to end after a second interrupt.

A child ends the ``svn`` that it started. A kill of the child leaves that one.
"""

KILLED = "-9"
"""The status of a process that got SIGKILL, such as when memory is short.

That can happen in the parse of any file, so the next round can end the same way.
"""

NO_DIRECTORY = "It is not a directory."
NOT_ITS_OWN = "The indexes of other trees hold its files."
"""Why a tree that a program named gets no index."""

SLOW_PLAN = "The look at its folders takes too long while other work waits."

type Start = Callable[[Callable[[], None]], Callable[[], None]]
"""Start a function, and return what waits for its end."""


def on_a_thread(work: Callable[[], None]) -> Callable[[], None]:
    """Run *work* on a thread that does not hold the process open."""
    thread = threading.Thread(target=work, name="ish-keeping", daemon=True)
    thread.start()
    return thread.join


class Request:
    """The round of each of some trees that one caller waits for.

    The loop writes it. Any thread can read it.
    """

    def __init__(self, trees: Sequence[Path], *, create: bool, reindex: bool) -> None:
        self.trees = tuple(dict.fromkeys(trees))
        self.create = create
        self.reindex = reindex
        # The number of the plan that each tree waits for, and then of its round.
        self.plans: dict[Path, int] = {}
        self.rounds: dict[Path, int] = {}
        self._ends: dict[Path, TreeState] = {}

    def end(self, state: TreeState) -> None:
        """Take *state* as the end of the round of its tree."""
        self._ends[state.tree] = state

    @property
    def waiting(self) -> list[Path]:
        """Return each tree whose round did not end."""
        return [tree for tree in self.trees if tree not in self._ends]

    def ends(self) -> list[TreeState]:
        """Return the state at the end of each round, once none is waiting."""
        return [self._ends[tree] for tree in self.trees]


class Keeping:
    """Do each plan and each round that is due, on one of *indexers*.

    *clock* is monotonic, and *wall* is the wall clock. The time of the last
    check of an index comes from another program, so its age needs *wall*.

    Work that *start* runs uses one of *indexers*, and no other work uses that
    one meanwhile. Any thread can call ``ask()``, ``plans()``, ``states()``,
    ``use()``, ``end_use()``, ``refresh()``, and ``end()``.
    """

    def __init__(
        self,
        indexers: Sequence[Indexer],
        board: Board,
        watch_list: WatchList,
        *,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        start: Start = on_a_thread,
        ending: Ending | None = None,
        said_of: Callable[[Exception], str] = lambda exc: text_of(problem_of(exc)),
    ) -> None:
        self._indexers = indexers
        self._free = list(indexers)
        self._board = board
        self._watch_list = watch_list
        self._clock = clock
        self._wall = wall
        self._start = start
        self._wake = threading.Event()
        # What a log line says of an error of the watch list.
        self._said_of = said_of
        self._ending = ending or Ending()
        self._ending.used(clock())
        # Why ``run()`` ends, once it must.
        self._reason: StopReason | None = None
        self._stopping = False
        # What other threads want the thread of ``run()`` to do.
        self._calls: SimpleQueue[Callable[[], None]] = SimpleQueue()
        self._slots = Slots(len(indexers), clock, self._share_vectors)
        # What waits for the end of each work, and the work that ended.
        self._joins: dict[Work, Callable[[], None]] = {}
        self._ended: SimpleQueue[tuple[Work, Indexer, Callable[[], None]]] = (
            SimpleQueue()
        )
        # When each path needs a plan, when each tree in use needs one, and when
        # each index needs a round.
        self._paths = Watching(clock)
        self._trees = Watching(clock)
        self._indexes = Watching(clock)
        self._plans: Mapping[Path, Plan] = {}
        # The last plan of each tree that a program used, with its own index alone.
        self._used: Mapping[Path, Plan] = {}
        self._requests: list[Request] = []
        # The repository and the checkout of each index of these plans.
        self._identities: Mapping[Path, RepositoryCheckout] = {}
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
        # The indexes whose last round died, and the parses that no round makes.
        # They end with this process, so an update of ish tries each file again.
        self._died: set[Path] = set()
        self._leave: dict[Path, dict[Path, Attempt]] = {}

    def keep(self, paths: Collection[Path]) -> None:
        """Keep each index of *paths* current from now on, beside those in use.

        Refresh each path with no plan now. That is a new path, and one that the
        list had inside another path, which can be gone from the list now. Stop
        the work that only a path that left needs. A person can delete its index,
        and a round that goes on then builds it again.
        """
        left = {path for path in self._given.difference(paths) if not self._needs(path)}
        self._given, self._listed = set(paths), set(paths)
        self._paths.keep(paths)
        plans = {path: plan for path, plan in self._plans.items() if path in paths}
        trees = self._watch(plans)
        self._take_plans(plans)
        self._slots.drop(left, trees)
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

    def states(self, trees: Sequence[Path] | None = None) -> list[TreeState]:
        """Return the state of each of *trees*, or of each index with work.

        That is each one that a plan means or that a request waits for. A plan
        knows of a check that no round of this program made.
        """
        plans = [*self._plans.values(), *self._used.values()]
        checks = {owner.tree: owner.checked for plan in plans for owner in plan.owners}
        asked = [tree for request in self._requests for tree in request.waiting]
        known = list(dict.fromkeys([*checks, *asked])) if trees is None else trees
        return [
            replace(
                state,
                checked=state.checked or checks.get(state.tree),
                phase=Phase.WAITING
                if state.phase is Phase.IDLE and state.tree in asked
                else state.phase,
            )
            for state in self._board.states(known)
        ]

    def use(self, trees: Sequence[Path]) -> None:
        """Keep the index of each of *trees* current for a time from now on.

        Build no index, and end no wait after a failure.
        """
        self._call(trees, lambda: self._use(trees))

    def end_use(self, trees: Sequence[Path]) -> None:
        """End the use of *trees*, and read the watch list again."""
        self._call(trees, lambda: self._end_use(trees))

    def refresh(
        self, trees: Sequence[Path], *, create: bool = True, reindex: bool = False
    ) -> Request:
        """Ask for a round of each of *trees* that begins after this call.

        With *create*, build an index that is not there. With *reindex*, read every
        file again. The board gets a state after each round of the request ends, so
        a caller that listens hears of it.
        """
        request = Request(trees, create=create, reindex=reindex)
        self._call(trees, lambda: self._take_request(request))
        return request

    def end(self, reason: StopReason = StopReason.ASKED) -> None:
        """End ``run()``. The first reason counts."""
        self._reason = self._reason or reason
        self._wake.set()

    def _call(self, trees: Sequence[Path], call: Callable[[], None]) -> None:
        """Give *call* to the loop. A call that names a tree is a use of the daemon."""

        def used() -> None:
            if trees:
                self._ending.used(self._clock())
            call()

        self._calls.put(used)
        self._wake.set()

    def _take_calls(self) -> None:
        while not self._calls.empty():
            self._calls.get()()

    def _use(self, trees: Sequence[Path]) -> None:
        for tree in trees:
            self._trees.use(tree)
            # The plan of a tree that no plan means says first whether it has one.
            if tree in self._identities:
                self._indexes.use(tree)

    def _end_use(self, trees: Sequence[Path]) -> None:
        """End the use of *trees*, and the work that only this use needs."""
        for tree in trees:
            self._trees.end_use(tree)
            self._indexes.end_use(tree)
        self._list_read = -math.inf
        self._read_list()
        gone = {tree for tree in trees if not self._needs(tree)}
        self._used = {at: plan for at, plan in self._used.items() if at not in gone}
        self._take_plans(self._plans)
        self._slots.drop(gone - self._given, gone.difference(self._identities))

    def _take_request(self, request: Request) -> None:
        self._requests.append(request)
        for tree in request.trees:
            # The plan finds the index, or says that nothing builds one there.
            request.plans[tree] = self._trees.ask(tree, create=request.create)

    def _needs(self, tree: Path) -> bool:
        """Return True while a program uses the index of *tree*, or waits for it."""
        return self._trees.in_use(tree) or any(
            tree in request.waiting for request in self._requests
        )

    def run(
        self, leaving: Callable[[StopReason], None] = lambda _reason: None
    ) -> StopReason:
        """Do what is due until the end or an interrupt. Return why it ended.

        ``end()`` and ``Ending`` end it. End each indexer then. Give the reason to
        *leaving* first, because the end of the work can take seconds.
        """
        try:
            try:
                while (reason := self._reason) is None:
                    # Clear it before the look, so no call of another thread is lost.
                    self._wake.clear()
                    self._read_list()
                    if not self.turn():
                        self._look_for_the_end()
                        if self._reason is None:
                            self._wake.wait(self._pause())
            except KeyboardInterrupt:
                leaving(self._reason or StopReason.ASKED)
                raise
            leaving(reason)
        finally:
            self._stop()
        return reason

    def _look_for_the_end(self) -> None:
        """End when nobody needs this program, or when all its work fails.

        A path of the list and a caller that waits need it. Work that runs can
        still succeed, so it only holds the end back. Read the list once more before
        an end with no use, because a person can have added a path since.
        """
        now = self._clock()
        if self._given or any(request.waiting for request in self._requests):
            self._ending.used(now)
        if self._joins:
            return
        reason = self._ending.due(now)
        if reason is StopReason.IDLE:
            self._list_read = -math.inf
            self._read_list()
            if self._given:
                return
        if reason is not None and self._calls.empty():
            self.end(reason)

    def _makes_way(self) -> bool:
        """End when the disk says that another daemon must do the work."""
        reason = self._ending.changed()
        if reason is not None:
            self.end(reason)
        return reason is not None

    def _read_list(self) -> None:
        """Take a change of the watch list, at most once each ``LIST_SECONDS``.

        A list that does not read, such as a file with a mistake, changes
        nothing. Say so once, until it reads again. Look for a change that ends
        this program too, because nothing can be due for hours.
        """
        if self._clock() < self._list_read + LIST_SECONDS:
            return
        self._list_read = self._clock()
        if self._makes_way():
            return
        try:
            paths = self._watch_list.trees()
        except Exception as exc:  # noqa: BLE001 - the program outlives a mistake
            if not self._list_fails:
                log.warning(
                    "Cannot read the watch list, so the paths stay as they were: %s",
                    self._said_of(exc),
                )
            self._list_fails = True
            return
        self._list_fails = False
        if set(paths) != self._given:
            log.info("The watch list names %d paths now", len(paths))
            self.keep(paths)

    def turn(self) -> bool:
        """Start one plan, or else one round. Return False when nothing can start.

        Look first whether this program must end for another one.
        """
        self._take_calls()
        self._take_ended()
        paths, trees = self._paths.due(), self._trees.due()
        # Only the plan of a path says that the list builds its index. So that plan
        # comes before the plan of the same tree in use.
        first = [tree for tree in trees if tree in paths]
        used = [tree for tree in trees if tree not in paths]
        # Somebody waits for a tree in use, so both come before the other paths.
        plans, rounds = [*first, *used, *paths], self._indexes.due()
        self._slots.make_room(plans, rounds)
        self._line_up(rounds)
        work = self._slots.next(plans, rounds)
        # The loop ends when it makes way, so nothing needs the slot of *work* then.
        if work is None or self._makes_way():
            return False
        if work.is_plan and work.tree in used:
            self._plan_tree(work)
        elif work.is_plan:
            self._plan(work)
        else:
            self._refresh(work)
        self._take_ended()
        return True

    def _pause(self) -> float:
        """Return the seconds until the next look. Work that is due has no slot now."""
        schedules = (self._trees, self._paths, self._indexes)
        times = [schedule.seconds_until_due() for schedule in schedules]
        until = min((at for at in times if at is not None), default=math.inf)
        return min(LOOK_SECONDS, until) if until > 0 else LOOK_SECONDS

    def _stop(self) -> None:
        """Wait for the end of the work, in each slot at once, and end each indexer.

        An interrupt ends the wait. Kill what still works soon after it, because a
        process that hangs does not end by itself.
        """
        self._stopping = True
        try:
            for join in self._joins.values():
                join()
            # An indexer whose work stopped has no process now, so this is quick.
            for indexer in self._indexers:
                indexer.stop()
        except BaseException:
            try:
                # Each work leaves its end here once its process is gone.
                with contextlib.suppress(Empty):
                    for _work in self._joins:
                        self._ended.get(timeout=END_SECONDS)
            finally:
                for indexer in self._indexers:
                    indexer.kill()
            raise

    def _launch[T](
        self,
        work: Work,
        call: Callable[[Indexer], T],
        end: Callable[[T | None, Exception | None], None],
    ) -> None:
        """Start *call* on a free indexer. Give its answer or its error to *end*.

        *end* runs on the thread of ``run()``, once the slot is free.
        """
        # The last one that worked has a process that is warm.
        indexer = self._free.pop()

        def run() -> None:
            answer, error = None, None
            try:
                answer = call(indexer)
            except Exception as exc:  # noqa: BLE001 - the program outlives bad work
                error = exc
            stopped = isinstance(error, IndexerStopped)

            def ended() -> None:
                self._slots.end(work, stopped=stopped)
                end(answer, error)

            self._ended.put((work, indexer, ended))
            self._wake.set()

        self._joins[work] = self._start(run)

    def _take_ended(self) -> None:
        """Free the slot of each work that ended, and note how it ended."""
        while True:
            try:
                work, indexer, ended = self._ended.get_nowait()
            except Empty:
                return
            del self._joins[work]
            self._free.append(indexer)
            ended()

    def _must_stop(self, work: Work) -> bool:
        return self._stopping or self._slots.must_stop(work)

    def _plan(self, work: Work) -> None:
        """Ask which indexes a path means now."""
        path = work.tree
        begun = self._paths.begin(path)
        asked = path in self._asked
        # A request from now on needs one more plan, so take this one now.
        self._asked.discard(path)
        if path not in self._listed:
            # The path left the list after somebody asked for it.
            self._slots.end(work, stopped=False)
            self._paths.succeeded(begun, LIST_SECONDS)
            return
        self._launch(
            work,
            lambda indexer: indexer.plan(
                path, create=True, checkouts=True, stops=lambda: self._must_stop(work)
            ),
            lambda plan, error: self._planned(work, begun, asked, plan, error),
        )

    def _planned(
        self,
        work: Work,
        begun: Round,
        asked: bool,
        plan: Plan | None,
        error: Exception | None,
    ) -> None:
        """Take what is known of each index of a plan, or the error of the plan."""
        path = begun.tree
        if work.gone or path not in self._listed:
            # A path that is in the list again has a request of its own.
            self._paths.succeeded(begun, LIST_SECONDS)
            return
        if error is not None:
            self._owe(path, asked)
            problem = problem_of(error)
            slow = isinstance(error, IndexerStopped)
            why = SLOW_PLAN if slow else text_of(problem)
            log.warning("Cannot refresh %s: %s", path, why)
            # A plan on a dead disk hangs, or stops for other work before that. A
            # path with no plan has no status file, so no client can ask for it. It
            # gets no long rest. Where no kill ends the child, each try then leaves
            # one more process, up to about 47 in a day.
            hangs = slow or problem.kind is ProblemKind.HANGS
            rests = hangs and path in self._plans
            self._ending.failed(self._clock())
            self._paths.failed(begun, PARKED_SECONDS if rests else None)
            return
        found = {**self._plans, path: plan}
        plans = self._outermost({at: of for at, of in found.items() if of is not None})
        self._watch(plans)
        for owner in plans[path].owners if path in plans else ():
            self._learn(owner)
            if asked:
                self._indexes.ask(owner.tree, create=False)
        # Post the states first, so a reader of the plan sees what waits.
        self._line_up(self._indexes.due())
        self._take_plans(plans)
        if plan is None:
            log.warning("Cannot refresh %s: it is not a directory.", path)
            self._owe(path, asked)
            self._paths.failed(begun)
            return
        self._cold.add(path)
        self._paths.succeeded(begun, plan.interval)

    def _learn(self, owner: Owner) -> None:
        """Take the interval and the last check of an index from its plan."""
        if owner.checked is None:
            age = None
            self._unbuilt.add(owner.tree)
        else:
            age = self._wall() - owner.checked
            self._unbuilt.discard(owner.tree)
        self._indexes.learn(owner.tree, interval=owner.interval, age=age)

    def _plan_tree(self, work: Work) -> None:
        """Ask what is known of the index of a tree that a program uses."""
        begun = self._trees.begin(work.tree)
        self._launch(
            work,
            lambda indexer: indexer.plan(
                work.tree, create=begun.create, stops=lambda: self._must_stop(work)
            ),
            lambda plan, error: self._tree_planned(work, begun, plan, error),
        )

    def _tree_planned(
        self, work: Work, begun: Round, plan: Plan | None, error: Exception | None
    ) -> None:
        """Take the index of a tree in use, or say why it gets no round."""
        tree = begun.tree
        if work.gone:
            self._trees.succeeded(begun, LIST_SECONDS)
            return
        if error is not None:
            if isinstance(error, IndexerStopped):
                # A plan takes a second, so one that others wait for hangs.
                error = IndexerFailed.hung(self._clock() - work.since)
            problem = problem_of(error)
            log.warning("Cannot refresh %s: %s", tree, text_of(problem))
            hangs = problem.kind is ProblemKind.HANGS
            self._trees.failed(begun, PARKED_SECONDS if hangs else None)
            self._ending.failed(self._clock())
            (state,) = self._board.states([tree])
            self._end(self._planned_for(begun), replace(state, problem=problem))
            return
        owners = () if plan is None else plan.owners
        owner = next((owner for owner in owners if owner.tree == tree), None)
        if plan is None or owner is None:
            self._used = {at: of for at, of in self._used.items() if at != tree}
            self._take_plans(self._plans)
            self._indexes.end_use(tree)
            if plan is None:
                self._trees.failed(begun)
                state = TreeState(tree, problem=_said(NO_DIRECTORY))
            elif begun.create:
                self._trees.succeeded(begun, plan.interval)
                state = TreeState(tree, problem=_said(NOT_ITS_OWN))
            else:
                self._trees.succeeded(begun, plan.interval)
                if tree in self._identities and tree in self._unbuilt:
                    # A path of the list means an index that is not built yet. The
                    # round that builds it answers. No round builds a deleted one.
                    self._ask_round(begun)
                    return
                state = TreeState(tree)
            self._end(self._planned_for(begun), state)
            return
        self._used = {**self._used, tree: replace(plan, owners=(owner,))}
        self._take_plans(self._plans)
        self._learn(owner)
        if self._trees.in_use(tree) and not self._indexes.in_use(tree):
            self._indexes.use(tree)
        self._cold.add(tree)
        self._trees.succeeded(begun, plan.interval)
        self._ask_round(begun)
        (state,) = self._board.states([tree])
        if state.problem is None and state.checked is None and owner.checked:
            # A program that listens hears that the index has a check.
            self._board.post(replace(state, checked=owner.checked))

    def _ask_round(self, begun: Round) -> None:
        """Ask for the round of each request that waited for the plan *begun*."""
        for request in self._planned_for(begun):
            request.rounds[begun.tree] = self._indexes.ask(
                begun.tree, create=request.create, reindex=request.reindex
            )

    def _planned_for(self, begun: Round) -> list[Request]:
        """Return each request that waited for the plan *begun*. It waits no more."""
        tree = begun.tree
        found = [
            r for r in self._requests if r.plans.get(tree, math.inf) <= begun.number
        ]
        for request in found:
            del request.plans[tree]
        return found

    def _end(self, requests: Sequence[Request], state: TreeState) -> None:
        """End the wait of *requests* for the tree of *state*, and then post it."""
        for request in requests:
            request.end(state)
        self._requests = [request for request in self._requests if request.waiting]
        self._board.post(state)

    def _outermost(self, plans: dict[Path, Plan]) -> dict[Path, Plan]:
        """Return *plans* without a path inside the tree of another one.

        The outer path keeps each index below it, so the inner one gets no plan
        again. Another checkout of the same repository stays, because the plan of
        the outer one names it only once it has an index. Compare the resolved
        trees, because a link inside a tree can lead out of it.
        """
        inner = {
            path
            for path, plan in plans.items()
            if any(
                outer.tree in plan.tree.parents
                and not _are_checkouts(outer.identity, plan.identity)
                for outer in plans.values()
            )
        }
        for path in inner:
            log.info("%s is inside another path of the list, so it gets no plan.", path)
            self._paths.end_use(path)
        self._listed -= inner
        self._paths.keep(self._listed)
        return {path: plan for path, plan in plans.items() if path not in inner}

    def _take_plans(self, plans: Mapping[Path, Plan]) -> None:
        """Take *plans*, and what they say of the checkout of each index.

        An index that is not built has no checkout on record. The path that asks
        for it is its tree then, and the plan says where the path is.
        """
        found: dict[Path, RepositoryCheckout] = {}
        for plan in [*plans.values(), *self._used.values()]:
            for owner in plan.owners:
                own = plan.identity if owner.tree == plan.tree else (None, None)
                found.setdefault(owner.tree, owner.identity or own)
        self._plans, self._identities = plans, found

    def _owe(self, path: Path, asked: bool) -> None:
        if asked:
            self._asked.add(path)

    def _watch(self, plans: Mapping[Path, Plan]) -> set[Path]:
        """Keep each index of *plans*. Return those that nothing needs any more."""
        # Of two indexes that are due since one moment, the first one here runs.
        trees = [owner.tree for plan in plans.values() for owner in plan.owners]
        before = {owner.tree for plan in self._plans.values() for owner in plan.owners}
        left = {tree for tree in before.difference(trees) if not self._needs(tree)}
        for tree in left:
            self._indexes.end_use(tree)
        self._indexes.keep(trees)
        return left

    def _line_up(self, due: Sequence[Path]) -> None:
        """Post that each index of *due* waits, and which ones run before it."""
        ahead = self._slots.ahead(due)
        waited = [s.tree for s in self._board.states() if s.phase is Phase.WAITING]
        for state in self._board.states(list(dict.fromkeys([*ahead, *waited]))):
            phase = Phase.WAITING if state.tree in ahead else Phase.IDLE
            now = replace(state, phase=phase, behind=ahead.get(state.tree, ()))
            if now != state:
                self._board.post(now)

    def _refresh(self, work: Work) -> None:
        """Start one round of an index, and post each step of it."""
        tree = work.tree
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
                return
            if step.stage != state.stage or self._clock() - posted >= POST_SECONDS:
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
            if self._slots.must_stop(work, at_step=True):
                raise IndexerStopped

        job = Job(
            owner,
            create=begun.create and tree in self._unbuilt,
            warm=warm,
            names=tree in self._died,
            leave=tuple(self._leave.get(tree, {}).values()),
            reindex=begun.reindex,
        )
        self._launch(
            work,
            lambda indexer: indexer.refresh(job, note, lambda: self._must_stop(work)),
            lambda _none, error: self._refreshed(
                work, begun, owner, state, left, error
            ),
        )

    def _refreshed(
        self,
        work: Work,
        begun: Round,
        owner: Owner,
        state: TreeState,
        left: Progress | None,
        error: Exception | None,
    ) -> None:
        """Note how a round ended, and post it. *state* is the last one it posted."""
        tree, checked = begun.tree, state.checked
        if isinstance(error, IndexerStopped) and work.gone:
            log.info("%s left the watch list, so its refresh stopped.", tree)
            # Nothing owes this round. A path that is in the list again asks for one.
            self._indexes.succeeded(begun, owner.interval)
            self._board.post(TreeState(tree, checked=checked))
            return
        if isinstance(error, IndexerStopped):
            log.info("The refresh of %s takes long. It goes on after others.", tree)
            self._indexes.passed(begun, 0.0)
            waits = TreeState(tree, Phase.WAITING, checked=checked)
            self._board.post(replace(waits, problem=state.problem))
            return
        rest = None
        if error is None:
            problem = None if left is None else _problem_in(left)
        else:
            left, problem = None, problem_of(error)
            log.warning("Cannot refresh %s: %s", tree, text_of(problem))
            rest = self._note_failure(tree, error)
        look = self._looks.pop(tree, None)
        if problem is None:
            self._indexes.succeeded(begun, owner.interval)
            self._ending.succeeded()
            self._unbuilt.discard(tree)
            self._died.discard(tree)
            checked = self._wall()
        elif left is not None and left.stage == HELD:
            self._looks[tree] = next_look(look, owner.interval)
            self._indexes.passed(begun, self._looks[tree])
        else:
            self._indexes.failed(begun, rest)
            self._ending.failed(self._clock())
        self._correct(tree, problem is None, left)
        ended = [
            r for r in self._requests if r.rounds.get(tree, math.inf) <= begun.number
        ]
        self._end(ended, TreeState(tree, checked=checked, problem=problem))

    def _note_failure(self, tree: Path, error: Exception) -> float | None:
        """Return how long to wait after *error*, or None for the usual wait.

        Ask the next round for names after a death, and leave a file that kills.
        A round gives names only after a death before it, so a name here is the
        second death. Only the log names the file.
        """
        problem = problem_of(error)
        if problem.kind is ProblemKind.HANGS:
            return PARKED_SECONDS
        if problem.kind is not ProblemKind.CRASH:
            return None
        self._died.add(tree)
        parsing = error.parsing if isinstance(error, IndexerFailed) else None
        if parsing is not None:
            left = self._leave.setdefault(tree, {})
            known = parsing.path in left
            left[parsing.path] = parsing
            log.warning(
                "The process ended two times, the last time in the parse of %s. "
                "ish keeps the chunks of this file and leaves it until it changes.",
                parsing.path,
            )
            if not known and problem.fields["status"] != KILLED:
                # The next round passes this file, so it need not wait for long. A
                # file that a program writes again and again can end each round.
                return WAITS[0]
        return None

    def _found(self, tree: Path) -> tuple[Path | None, Owner]:
        """Return the index of *tree* in the plans, and the path that means it.

        A path can lose an index that somebody asked for just before. Such an
        index has no path, and gets one last round that builds nothing.
        """
        for path, plan in [*self._plans.items(), *self._used.items()]:
            for owner in plan.owners:
                if owner.tree == tree:
                    return path, owner
        return None, Owner(tree)

    def _share_vectors(self, one: Path, other: Path) -> bool:
        """Return True for the indexes of two checkouts of one repository.

        Two indexes of one checkout can run at a time. A subtree of hours then
        does not hold a small one.
        """
        nobody = (None, None)
        return _are_checkouts(
            self._identities.get(one, nobody), self._identities.get(other, nobody)
        )

    def _correct(self, tree: Path, refreshed: bool, left: Progress | None) -> None:
        """Say in each plan of *tree* what its round found of an index to leave.

        A newer ish can take an index after the plan, and a person can give one
        back. A client reads the plan to know which index it must refresh itself.
        """
        found = {} if left is None or left.stage != LEFT else left.left
        plans = dict(self._plans)
        for path, plan in self._plans.items():
            if any(owner.tree == tree for owner in plan.owners):
                named = {**plan.left, **found}
                if refreshed:
                    named.pop(tree, None)
                plans[path] = replace(plan, left=named)
        self._plans = plans


def _are_checkouts(one: RepositoryCheckout, other: RepositoryCheckout) -> bool:
    """Return True for two checkouts of one repository."""
    return one[0] is not None and one[0] == other[0] and one[1] != other[1]


def _problem_in(left: Progress) -> Problem:
    """Return why a round left its index as it is."""
    kinds = {HELD: ProblemKind.LOCK, LEFT: ProblemKind.LEFT}
    kind = kinds.get(left.stage, ProblemKind.OTHER)
    return _said(" ".join(left.left.values()) or str(left), kind)


def _said(text: str, kind: ProblemKind = ProblemKind.OTHER) -> Problem:
    return Problem(kind, {"said": text})

"""Test which plan and which round runs next, and what the board says of each.

The indexer is a fake, and the test moves both clocks. No thread runs, except
where a test says so.
"""

import logging
import threading
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from ish.application.board import Board
from ish.application.ending import Ending
from ish.application.keeping import (
    END_SECONDS,
    LIST_SECONDS,
    POST_SECONDS,
    Keeping,
    Start,
)
from ish.application.ports.daemon import Phase, Problem, ProblemKind, TreeState
from ish.application.ports.index_catalog import RepositoryCheckout
from ish.application.ports.indexer import (
    Attempt,
    Indexer,
    IndexerFailed,
    IndexerStopped,
    Job,
    Owner,
    Plan,
    StepCallback,
    Stops,
    never,
)
from ish.application.progress import EMBED, HELD, LEFT, READ, REFRESH, Progress
from ish.application.refresh import Misconfigured
from ish.application.slots import LONG_SECONDS, SECOND_SECONDS, STEP_SECONDS
from ish.application.watching import IN_USE_SECONDS, PARKED_SECONDS, WAITS
from ish.domain.stamp import FileStamp
from tests.kept_paths import at_once

ONE, TWO, SUB = Path("/p/one"), Path("/p/two"), Path("/p/one/sub")
THREE = Path("/p/three")
WALL = 5000.0
Refresh = Callable[[StepCallback], None]


class FakeIndexer:
    """Give the plan and the steps that the test sets. Record each request."""

    def __init__(self) -> None:
        self.plans: dict[Path, Plan | Exception | None] = {}
        self.refreshes: dict[Path, Refresh] = {}
        self.asked: list[tuple[Path, bool, bool]] = []
        self.jobs: list[Job] = []

    def plan(
        self,
        path: Path,
        *,
        create: bool = False,
        checkouts: bool = False,
        stops: Stops = never,
    ) -> Plan | None:
        self.asked.append((path, create, checkouts))
        plan = self.plans[path]
        if isinstance(plan, Exception):
            raise plan
        return plan

    def refresh(self, job: Job, on_step: StepCallback, stops: Stops = never) -> None:
        self.jobs.append(job)
        self.refreshes.get(job.owner.tree, lambda _step: None)(on_step)

    def stop(self) -> None:
        """Do nothing."""

    kill = stop

    @property
    def visited(self) -> list[Path]:
        return [job.owner.tree for job in self.jobs]


class FakeWatchList:
    """Give the paths that the test sets, or raise."""

    def __init__(self) -> None:
        self.paths: list[Path] = []
        self.error: Exception | None = None

    def trees(self) -> list[Path]:
        if self.error is not None:
            raise self.error
        return self.paths

    def add(self, tree: Path) -> bool:
        raise NotImplementedError

    def remove(self, tree: Path) -> bool:
        raise NotImplementedError


def plan(path: Path, *trees: Path, interval: float = 30.0, **more) -> Plan:
    """Return a plan of *path* that means *trees*, or itself alone."""
    owners = tuple(Owner(tree, None, interval) for tree in trees or (path,))
    return Plan(path, owners, interval=interval, **more)


def _is_sub(job: Job) -> bool:
    return job.owner.tree == SUB


class Kept:
    """A ``Keeping`` with a fake for each thing that it talks to.

    The work runs where it starts. So a fake that calls ``turn()`` in its work
    starts other work beside it, on another slot, with no thread.
    """

    def __init__(
        self, slots: int = 1, ending: Ending | None = None, start: Start = at_once
    ) -> None:
        self.now = 1000.0
        self.wall = WALL
        self.indexer = FakeIndexer()
        self.board = Board()
        self.watch_list = FakeWatchList()
        self.keeping = Keeping(
            [self.indexer] * slots,
            self.board,
            self.watch_list,
            clock=lambda: self.now,
            wall=lambda: self.wall,
            start=start,
            ending=ending,
        )

    def keep(self, *plans: Plan) -> None:
        for made in plans:
            self.indexer.plans[made.tree] = made
        self.watch_list.paths = [made.tree for made in plans]
        self.keeping.keep(self.watch_list.paths)

    def lists(self, *plans: Plan) -> None:
        """Change the watch list alone, as ``ish watch`` does."""
        for made in plans:
            self.indexer.plans[made.tree] = made
        self.watch_list.paths = [made.tree for made in plans]

    def loop(self, seconds: float) -> list[Path]:
        """Move the clocks, and run the loop until it waits."""
        self.now += seconds
        self.wall += seconds
        before = len(self.indexer.jobs)
        with pytest.MonkeyPatch.context() as patch:

            def wait(_seconds: float) -> None:
                raise KeyboardInterrupt

            patch.setattr(self.keeping._wake, "wait", wait)
            with pytest.raises(KeyboardInterrupt):
                self.keeping.run()
        return self.indexer.visited[before:]

    def work(self) -> list[Path]:
        """Do all that is due now. Return each index that got a round."""
        before = len(self.indexer.jobs)
        while self.keeping.turn():
            pass
        return self.indexer.visited[before:]

    def after(self, seconds: float) -> list[Path]:
        """Move the clocks, and do what is due then."""
        self.now += seconds
        self.wall += seconds
        return self.work()

    def state(self, tree: Path = ONE) -> TreeState:
        (state,) = self.board.states([tree])
        return state

    def beside(self, seconds: float) -> list[Path]:
        """Move the clocks inside some work, and start one more. Return its tree."""
        self.now += seconds
        self.wall += seconds
        before = len(self.indexer.jobs)
        self.keeping.turn()
        return self.indexer.visited[before:]

    def leaves(self, tree: Path, step: Progress) -> None:
        self.indexer.refreshes[tree] = lambda on_step: on_step(step)

    def raises(self, tree: Path, error: BaseException) -> None:
        def fail(_on_step: StepCallback) -> None:
            raise error

        self.indexer.refreshes[tree] = fail


@pytest.fixture()
def kept() -> Kept:
    return Kept()


@pytest.fixture()
def two() -> Kept:
    """Return one with two slots."""
    return Kept(slots=2)


def test_the_fake_is_an_indexer() -> None:
    assert isinstance(FakeIndexer(), Indexer)


class TestWhatRuns:
    def test_a_path_gets_a_plan_and_a_round_for_each_index_it_means(
        self, kept: Kept
    ) -> None:
        kept.keep(plan(ONE, ONE, SUB))
        assert kept.work() == [ONE, SUB]
        assert kept.indexer.asked == [(ONE, True, True)]
        assert [job.create for job in kept.indexer.jobs] == [True, True]
        assert kept.keeping.plans() == {ONE: plan(ONE, ONE, SUB)}

    def test_nothing_runs_with_no_path(self, kept: Kept) -> None:
        assert kept.keeping.turn() is False

    def test_each_plan_comes_before_the_first_round(self, kept: Kept) -> None:
        """A client sees at once which paths have a keeper."""
        kept.keep(plan(ONE), plan(TWO))
        kept.keeping.turn()
        kept.keeping.turn()
        assert set(kept.keeping.plans()) == {ONE, TWO}
        assert kept.indexer.jobs == []

    def test_a_round_comes_again_on_the_interval_of_its_index(self, kept: Kept) -> None:
        owners = (Owner(ONE, None, 100.0), Owner(SUB, None, 10.0))
        kept.keep(Plan(ONE, owners, interval=100.0))
        kept.work()
        assert kept.after(9) == []
        assert kept.after(1) == [SUB]
        # The one that is due since longer runs first.
        assert kept.after(90) == [SUB, ONE]

    def test_an_index_that_two_paths_mean_gets_one_round(self, kept: Kept) -> None:
        kept.keep(plan(ONE, ONE, TWO), plan(TWO, ONE, TWO))
        assert kept.work() == [ONE, TWO]

    def test_a_path_inside_the_tree_of_another_one_is_kept_with_it(
        self, kept: Kept, caplog
    ) -> None:
        """Each of the two got an index of the same files."""
        with caplog.at_level(logging.INFO, logger="ish"):
            kept.keep(plan(SUB), plan(ONE))
            assert ONE in kept.work()
        assert set(kept.keeping.plans()) == {ONE}
        assert not [job for job in kept.indexer.jobs if job.create and _is_sub(job)]
        assert caplog.text.count(f"{SUB} is inside another path") == 1
        kept.indexer.asked.clear()
        kept.after(30)
        assert kept.indexer.asked == [(ONE, True, True)]

    def test_a_worktree_inside_its_main_checkout_is_kept_by_itself(
        self, kept: Kept
    ) -> None:
        """The plan of the main checkout names it only once it has an index."""
        deep, git = SUB / "deep", Path("/p/one/.git")
        kept.keep(
            plan(ONE, identity=(git, ONE)),
            plan(SUB, identity=(git, SUB)),
            plan(deep, identity=(git, SUB)),
        )
        assert set(kept.work()) == {ONE, SUB}
        assert set(kept.keeping.plans()) == {ONE, SUB}
        assert [job.create for job in kept.indexer.jobs if _is_sub(job)] == [True]

    def test_a_link_inside_another_path_that_leads_out_of_it_is_kept(
        self, kept: Kept
    ) -> None:
        """The walk of the outer tree does not enter the directory of the link."""
        kept.indexer.plans = {ONE: plan(ONE), SUB: plan(TWO)}
        kept.keeping.keep([ONE, SUB])
        assert kept.work() == [ONE, TWO]
        assert set(kept.keeping.plans()) == {ONE, SUB}
        assert set(kept.after(30)) == {ONE, TWO}

    def test_a_path_is_planned_on_its_own_interval(self, kept: Kept) -> None:
        kept.keep(Plan(ONE, (Owner(ONE, None, 10.0),), interval=100.0))
        kept.work()
        kept.after(99)
        assert len(kept.indexer.asked) == 1
        kept.after(1)
        assert len(kept.indexer.asked) == 2

    def test_only_an_index_with_no_check_on_record_is_built(self, kept: Kept) -> None:
        """A round built an index again that a person deleted after the plan."""
        checked = Owner(SUB, None, 10.0, checked=WALL - 60)
        kept.keep(Plan(ONE, (Owner(ONE, None, 10.0), checked), interval=30.0))
        kept.raises(ONE, OSError("disk gone"))
        kept.work()
        del kept.indexer.refreshes[ONE]
        kept.after(10)
        kept.after(20)
        kept.after(10)
        built = [(job.owner.tree, job.create) for job in kept.indexer.jobs]
        # The first build of ONE failed, so the next round of it builds too.
        assert [create for tree, create in built if tree == ONE] == [True, True, False]
        assert {create for tree, create in built if tree == SUB} == {False}

    def test_an_index_that_another_program_built_is_not_built_again(
        self, kept: Kept
    ) -> None:
        kept.keep(plan(ONE))
        kept.leaves(ONE, Progress(HELD))
        kept.work()
        kept.indexer.plans[ONE] = Plan(ONE, (Owner(ONE, None, 5.0, checked=WALL),))
        kept.keeping.ask(ONE)
        kept.work()
        assert [job.create for job in kept.indexer.jobs] == [True, False]

    def test_a_deleted_index_that_the_next_plan_means_is_built_again(
        self, kept: Kept
    ) -> None:
        """The list still names the tree."""
        kept.keep(plan(ONE))
        kept.work()
        kept.after(30)
        assert [job.create for job in kept.indexer.jobs] == [True, True]

    def test_a_new_index_below_a_path_joins(self, kept: Kept) -> None:
        kept.keep(plan(ONE))
        kept.work()
        kept.indexer.plans[ONE] = plan(ONE, ONE, SUB)
        assert set(kept.after(30)) == {ONE, SUB}

    def test_an_index_that_left_the_plan_gets_no_round(self, kept: Kept) -> None:
        kept.keep(plan(ONE, ONE, SUB))
        kept.work()
        kept.indexer.plans[ONE] = plan(ONE)
        kept.after(30)
        assert kept.after(30) == [ONE]

    def test_a_request_starts_one_more_round_of_each_index(self, kept: Kept) -> None:
        kept.keep(plan(ONE, ONE, SUB, interval=0.0))
        assert kept.work() == [ONE, SUB]
        assert kept.after(1e6) == []
        kept.keeping.ask(ONE)
        assert kept.work() == [ONE, SUB]

    @pytest.mark.parametrize("during", ["plan", "round"])
    def test_a_request_during_the_work_is_not_lost(
        self, kept: Kept, monkeypatch, during: str
    ) -> None:
        """The work read the tree before the request came."""
        asks = [1]
        kept.keep(plan(ONE, interval=0.0))
        name = "plan" if during == "plan" else "refresh"
        real = getattr(kept.indexer, name)

        def busy(*given, **named):
            if asks:
                asks.pop()
                kept.keeping.ask(ONE)
            return real(*given, **named)

        monkeypatch.setattr(kept.indexer, name, busy)
        kept.work()
        assert len(kept.indexer.asked) == 2
        assert kept.indexer.visited == [ONE] * (1 if during == "plan" else 2)

    def test_a_request_for_an_index_that_left_the_plan_builds_nothing(
        self, kept: Kept
    ) -> None:
        kept.keep(plan(ONE, ONE, SUB))
        kept.keeping.turn()
        kept.indexer.plans[ONE] = plan(ONE)
        kept.keeping.ask(ONE)
        kept.work()
        assert [(job.owner.tree, job.create) for job in kept.indexer.jobs] == [
            (ONE, True),
            (SUB, False),
        ]

    def test_the_first_round_after_a_plan_keeps_the_model_of_the_path_loaded(
        self, kept: Kept
    ) -> None:
        kept.keep(plan(ONE, ONE, SUB))
        kept.work()
        assert [job.warm for job in kept.indexer.jobs] == [ONE, None]

    def test_the_time_of_the_last_check_comes_from_the_wall_clock(
        self, kept: Kept
    ) -> None:
        """A monotonic clock can stand still while the machine sleeps."""
        kept.keep(plan(ONE, interval=100.0))
        kept.work()
        owner = Owner(ONE, None, 100.0, checked=WALL + 60)
        kept.indexer.plans[ONE] = Plan(ONE, (owner,), interval=100.0)
        assert kept.after(100) == []
        assert kept.after(59) == []
        assert kept.after(1) == [ONE]


class TestAFailure:
    def test_it_waits_longer_after_each_one_and_a_request_ends_the_wait(
        self, kept: Kept, caplog
    ) -> None:
        kept.keep(plan(ONE, interval=10.0))
        kept.raises(ONE, OSError("disk gone"))
        assert kept.work() == [ONE]
        assert f"Cannot refresh {ONE}: " in caplog.text
        problem = kept.state().problem
        assert problem is not None and problem.kind is ProblemKind.DISK
        assert kept.after(29) == []
        assert kept.after(1) == [ONE]
        assert kept.after(59) == []
        kept.keeping.ask(ONE)
        assert kept.work() == [ONE]

    def test_a_step_that_says_the_index_stays_is_one(self, kept: Kept) -> None:
        kept.keep(plan(ONE))
        kept.leaves(ONE, Progress(LEFT, left={ONE: "a newer ish"}))
        kept.work()
        assert kept.state().problem == Problem(
            ProblemKind.OTHER, {"said": "a newer ish"}
        )
        assert kept.state().checked is None

    def test_an_error_after_a_step_that_passes_the_index_by_is_one(
        self, kept: Kept
    ) -> None:
        def fail(on_step: StepCallback) -> None:
            on_step(Progress(HELD))
            raise OSError("disk gone")

        kept.keep(plan(ONE))
        kept.indexer.refreshes[ONE] = fail
        kept.work()
        problem = kept.state().problem
        assert problem is not None and problem.kind is ProblemKind.DISK
        assert kept.after(29) == []

    def test_a_child_that_ends_is_one(self, kept: Kept) -> None:
        crash = Problem(ProblemKind.CRASH, {"status": "-9"})
        kept.keep(plan(ONE))
        kept.raises(ONE, IndexerFailed(crash))
        kept.work()
        assert kept.state().problem == crash

    def test_a_success_ends_the_problem(self, kept: Kept) -> None:
        kept.keep(plan(ONE))
        kept.raises(ONE, OSError("disk gone"))
        kept.work()
        del kept.indexer.refreshes[ONE]
        kept.after(30)
        assert kept.state() == TreeState(ONE, checked=WALL + 30)

    def test_a_plan_that_fails_keeps_the_last_one(self, kept: Kept, caplog) -> None:
        kept.keep(plan(ONE))
        kept.work()
        kept.indexer.plans[ONE] = OSError("disk gone")
        assert kept.after(30) == [ONE]
        assert f"Cannot refresh {ONE}: " in caplog.text
        assert ONE in kept.keeping.plans()

    def test_a_request_outlives_a_plan_that_fails(self, kept: Kept) -> None:
        kept.keep(plan(ONE, interval=0.0))
        good = kept.indexer.plans[ONE]
        kept.indexer.plans[ONE] = OSError("disk gone")
        assert kept.work() == []
        assert kept.after(29) == []
        kept.indexer.plans[ONE] = good
        assert kept.after(1) == [ONE]


class TestAPathThatIsGone:
    def test_it_has_no_plan_and_no_round_until_it_is_back(
        self, kept: Kept, caplog
    ) -> None:
        """A refresh of a tree that is gone would drop each chunk."""
        kept.keep(plan(ONE), plan(TWO))
        kept.work()
        back = kept.indexer.plans[ONE]
        kept.indexer.plans[ONE] = None
        assert kept.after(30) == [TWO]
        assert set(kept.keeping.plans()) == {TWO}
        assert f"{ONE}: it is not a directory." in caplog.text
        kept.indexer.plans[ONE] = back
        assert ONE in kept.after(30)

    def test_a_request_waits_for_it(self, kept: Kept) -> None:
        kept.keep(plan(ONE, interval=0.0))
        back = kept.indexer.plans[ONE]
        kept.indexer.plans[ONE] = None
        assert kept.work() == []
        kept.indexer.plans[ONE] = back
        assert kept.after(30) == [ONE]


class TestTheWatchList:
    """A change took a restart of the daemon, which stopped the round that ran."""

    def test_a_new_path_is_taken_with_no_restart(self, kept: Kept) -> None:
        kept.keep(plan(ONE, interval=1000.0))
        assert kept.loop(0) == [ONE]
        kept.lists(plan(ONE, interval=1000.0), plan(TWO))
        assert kept.loop(LIST_SECONDS - 1) == []
        # The path that stays gets no round of its own for the change.
        assert kept.loop(1) == [TWO]
        assert set(kept.keeping.plans()) == {ONE, TWO}

    def test_a_path_that_left_gets_no_plan_and_no_round(self, kept: Kept) -> None:
        kept.keep(plan(ONE), plan(TWO))
        kept.loop(0)
        kept.lists(plan(TWO))
        assert kept.loop(LIST_SECONDS) == [TWO]
        asked = len(kept.indexer.asked)
        assert kept.loop(LIST_SECONDS) == [TWO]
        assert set(kept.keeping.plans()) == {TWO}
        assert [path for path, *_ in kept.indexer.asked[asked:]] == [TWO]

    def test_a_request_for_a_path_that_left_does_nothing(self, kept: Kept) -> None:
        """The thread of the status files can ask between the plan and the list."""
        kept.keep(plan(ONE), plan(TWO))
        kept.loop(0)
        kept.keeping.ask(ONE)
        kept.lists(plan(TWO))
        assert kept.loop(LIST_SECONDS) == [TWO]
        assert set(kept.keeping.plans()) == {TWO}
        # A path that comes back is new again, and one that is gone waits.
        kept.lists(plan(ONE), plan(TWO))
        kept.indexer.plans[ONE] = None
        assert kept.loop(LIST_SECONDS) == [TWO]
        kept.indexer.plans[ONE] = plan(ONE)
        assert ONE in kept.loop(30)

    def test_a_path_inside_another_one_is_kept_when_the_outer_one_leaves(
        self, kept: Kept
    ) -> None:
        kept.keep(plan(ONE), plan(SUB))
        assert kept.loop(0) == [ONE]
        kept.lists(plan(SUB))
        assert kept.loop(LIST_SECONDS) == [SUB]
        assert set(kept.keeping.plans()) == {SUB}

    def test_a_list_that_stays_the_same_plans_no_path_inside_another_one(
        self, kept: Kept
    ) -> None:
        kept.keep(plan(ONE, interval=1000.0), plan(SUB))
        kept.loop(0)
        asked = len(kept.indexer.asked)
        for _ in range(3):
            kept.loop(LIST_SECONDS)
        assert kept.indexer.asked[asked:] == []

    def test_an_empty_list_ends_nothing_and_the_next_path_is_taken(
        self, kept: Kept
    ) -> None:
        kept.keep(plan(ONE))
        kept.loop(0)
        kept.lists()
        assert kept.loop(LIST_SECONDS) == []
        assert kept.keeping.plans() == {}
        kept.lists(plan(TWO))
        assert kept.loop(LIST_SECONDS) == [TWO]

    def test_a_list_that_does_not_read_changes_nothing_and_says_so_once(
        self, kept: Kept, caplog
    ) -> None:
        kept.keep(plan(ONE))
        kept.loop(0)
        kept.watch_list.error = Misconfigured("Cannot parse /c.toml: line 1")
        for _ in range(3):
            assert kept.loop(LIST_SECONDS) == [ONE]
        (said,) = [record.getMessage() for record in caplog.records]
        assert said == (
            "Cannot read the watch list, so the paths stay as they were: "
            "Cannot parse /c.toml: line 1"
        )
        kept.watch_list.error = None
        kept.loop(LIST_SECONDS)
        # An error can quote an option, and an option can hold a URL.
        kept.watch_list.error = Misconfigured("not a URL: https://sam:pw@example.com")
        kept.loop(LIST_SECONDS)
        assert len(caplog.records) == 2
        assert caplog.messages[1].endswith("not a URL: https://example.com")

    @pytest.mark.parametrize("step", [None, Progress(READ, 1, 2)])
    def test_a_round_that_no_path_needs_stops_and_nothing_owes_it(
        self, kept: Kept, monkeypatch, step: Progress | None
    ) -> None:
        """A round that went on built an index that a person deleted."""
        refresh, heard = kept.indexer.refresh, []

        def left(job: Job, on_step: StepCallback, stops: Stops) -> None:
            refresh(job, on_step, stops)
            if heard:
                return
            heard.append(stops())
            kept.lists(plan(TWO, interval=10.0))
            kept.keeping.keep(kept.watch_list.paths)
            heard.append(stops())
            if step is not None:
                on_step(step)
            raise IndexerStopped

        kept.keep(plan(ONE), plan(TWO, interval=10.0))
        monkeypatch.setattr(kept.indexer, "refresh", left)
        assert kept.loop(0) == [ONE, TWO]
        assert heard == [False, True]
        assert kept.state() == TreeState(ONE)
        assert ONE not in kept.loop(3600)
        # The path that comes back gets its index, and has no turn of a long round.
        kept.lists(plan(TWO, interval=10.0), plan(ONE))
        assert kept.loop(LIST_SECONDS) == [TWO, ONE]
        assert [job.create for job in kept.indexer.jobs if job.owner.tree == ONE] == [
            True,
            True,
        ]

    def test_a_round_that_a_path_still_needs_goes_on(
        self, kept: Kept, monkeypatch
    ) -> None:
        refresh, heard = kept.indexer.refresh, []

        def works(job: Job, on_step: StepCallback, stops: Stops) -> None:
            refresh(job, on_step, stops)
            if len(kept.indexer.jobs) == 1:
                kept.keeping.keep([ONE])
                heard.append(stops())

        # The index of SUB belongs to the plan of each of the two.
        kept.keep(plan(ONE, SUB), plan(TWO, SUB))
        monkeypatch.setattr(kept.indexer, "refresh", works)
        assert kept.loop(0) == [SUB]
        assert heard == [False]

    @pytest.mark.parametrize("comes_back", [False, True])
    def test_a_plan_of_a_path_that_left_stops_and_gives_no_index(
        self, kept: Kept, monkeypatch, caplog, comes_back: bool
    ) -> None:
        asks, heard = kept.indexer.plan, []

        def left(path: Path, *, stops: Stops, **more: bool) -> Plan | None:
            if path == ONE and not heard:
                heard.append(stops())
                kept.keeping.keep([TWO])
                if comes_back:
                    kept.keeping.keep([ONE, TWO])
                heard.append(stops())
                raise IndexerStopped
            return asks(path, **more)

        kept.keep(plan(ONE), plan(TWO))
        monkeypatch.setattr(kept.indexer, "plan", left)
        assert set(kept.loop(0)) == ({ONE, TWO} if comes_back else {TWO})
        assert heard == [False, True]
        assert caplog.records == []

    def test_a_path_that_is_gone_stops_no_other_one(self, kept: Kept, caplog) -> None:
        kept.keep(plan(ONE))
        kept.loop(0)
        kept.lists(plan(ONE), plan(TWO))
        kept.indexer.plans[TWO] = None
        assert kept.loop(LIST_SECONDS) == [ONE]
        assert f"Cannot refresh {TWO}: it is not a directory." in caplog.messages
        kept.indexer.plans[TWO] = plan(TWO)
        assert set(kept.loop(LIST_SECONDS)) == {ONE, TWO}


class TestAnIndexThatAnotherProgramHolds:
    def test_it_looks_again_soon_and_then_less_often(self, kept: Kept) -> None:
        """With no interval, the refresh that a person asked for was lost."""
        kept.keep(plan(ONE, interval=0.0))
        kept.leaves(ONE, Progress(HELD))
        kept.work()
        problem = kept.state().problem
        assert problem is not None and problem.kind is ProblemKind.LOCK
        assert kept.after(1) == [ONE]
        assert kept.after(1) == []
        assert kept.after(1) == [ONE]
        del kept.indexer.refreshes[ONE]
        assert kept.after(4) == [ONE]
        assert kept.after(1e6) == []

    def test_a_success_starts_the_waits_again(self, kept: Kept) -> None:
        kept.keep(plan(ONE))
        kept.leaves(ONE, Progress(HELD))
        kept.work()
        kept.after(1)
        del kept.indexer.refreshes[ONE]
        kept.after(2)
        kept.leaves(ONE, Progress(HELD))
        assert kept.after(30) == [ONE]
        assert kept.after(1) == [ONE]


class TestAnIndexToLeave:
    def test_a_round_that_leaves_one_says_so_in_each_plan(self, kept: Kept) -> None:
        """A newer ish took the index after the plan."""
        kept.keep(plan(ONE, ONE, SUB), plan(TWO))
        kept.leaves(SUB, Progress(LEFT, left={SUB: "why"}))
        kept.work()
        assert {path: of.left for path, of in kept.keeping.plans().items()} == {
            ONE: {SUB: "why"},
            TWO: {},
        }

    def test_it_stays_while_another_program_holds_it(self, kept: Kept) -> None:
        kept.keep(plan(ONE, left={ONE: "why"}))
        kept.leaves(ONE, Progress(HELD))
        kept.work()
        assert kept.keeping.plans()[ONE].left == {ONE: "why"}

    def test_a_round_that_refreshes_it_ends_that(self, kept: Kept) -> None:
        kept.keep(plan(ONE, left={ONE: "why"}))
        kept.work()
        assert kept.keeping.plans()[ONE].left == {}


class TestTheBoard:
    def test_an_index_waits_for_those_before_it(self, kept: Kept) -> None:
        seen: list[TreeState] = []
        kept.keep(plan(ONE, ONE, SUB), plan(TWO))
        kept.indexer.refreshes[ONE] = lambda _: seen.extend(
            kept.board.states([ONE, SUB, TWO])
        )
        kept.keeping.turn()
        assert kept.state(SUB) == TreeState(SUB, Phase.WAITING, behind=(ONE,))
        kept.work()
        assert [(state.phase, state.behind) for state in seen] == [
            (Phase.REFRESHING, ()),
            (Phase.WAITING, (ONE,)),
            (Phase.WAITING, (ONE, SUB)),
        ]
        assert {state.phase for state in kept.board.states()} == {Phase.IDLE}

    def test_an_index_that_is_due_no_more_waits_no_more(self, kept: Kept) -> None:
        kept.keep(plan(ONE, ONE, SUB))
        kept.keeping.turn()
        checked = tuple(
            Owner(tree, None, 30.0, checked=WALL + 1) for tree in (ONE, SUB)
        )
        kept.board.post(TreeState(TWO, Phase.WAITING))
        kept.indexer.plans[ONE] = Plan(ONE, checked, interval=30.0)
        kept.work()
        assert kept.state(TWO).phase is Phase.IDLE

    def test_a_round_starts_and_ends_on_it(self, kept: Kept) -> None:
        posted: list[TreeState] = []
        real = kept.board.post
        kept.board.post = lambda state: posted.append(state) or real(state)  # type: ignore[method-assign]
        owner = Owner(ONE, None, 30.0, checked=WALL - 300)
        kept.keep(Plan(ONE, (owner,), interval=30.0))
        kept.work()
        assert posted[1:] == [
            TreeState(ONE, Phase.REFRESHING, stage=REFRESH, checked=WALL - 300),
            TreeState(ONE, checked=WALL),
        ]

    def test_a_step_of_one_stage_comes_at_most_each_half_second(
        self, kept: Kept
    ) -> None:
        seen: list[tuple[str | None, int]] = []

        def steps(on_step: StepCallback) -> None:
            for stage, done, seconds in (
                (READ, 1, 0.0),
                (READ, 2, POST_SECONDS / 2),
                (READ, 3, POST_SECONDS / 2),
                (EMBED, 8, 0.0),
                (EMBED, 16, 0.0),
            ):
                kept.now += seconds
                on_step(Progress(stage, done, 80, reused=4))
                seen.append((kept.state().stage, kept.state().done))
            assert (kept.state().total, kept.state().reused) == (80, 4)

        kept.keep(plan(ONE))
        kept.indexer.refreshes[ONE] = steps
        kept.work()
        assert seen == [(READ, 1), (READ, 1), (READ, 3), (EMBED, 8), (EMBED, 8)]


class TestTheLoop:
    def test_a_request_wakes_it_and_an_interrupt_ends_it(self, kept: Kept) -> None:
        """The request comes from another thread, while nothing is due."""
        rounds: list[int] = []

        def refresh(_on_step: StepCallback) -> None:
            rounds.append(1)
            if len(rounds) == 1:
                asks.start()
            else:
                raise KeyboardInterrupt

        asks = threading.Thread(target=lambda: kept.keeping.ask(ONE))
        kept.keep(plan(ONE, interval=0.0))
        kept.indexer.refreshes[ONE] = refresh
        with pytest.raises(KeyboardInterrupt):
            kept.keeping.run()
        asks.join()
        assert len(rounds) == 2

    def test_a_request_ends_one_wait_and_not_the_next(
        self, kept: Kept, monkeypatch
    ) -> None:
        over: list[bool] = []

        def wait(_seconds: float) -> None:
            if over:
                over.append(kept.keeping._wake.is_set())
                raise KeyboardInterrupt
            kept.keeping.ask(ONE)
            over.append(kept.keeping._wake.is_set())

        monkeypatch.setattr(kept.keeping._wake, "wait", wait)
        kept.keep(plan(ONE))
        with pytest.raises(KeyboardInterrupt):
            kept.keeping.run()
        assert over == [True, False]
        assert kept.indexer.visited == [ONE, ONE]

    @pytest.mark.parametrize(("interval", "waits"), [(0.4, 0.4), (30.0, 1.0)])
    def test_it_waits_for_the_next_round_and_never_long(
        self, kept: Kept, monkeypatch, interval: float, waits: float
    ) -> None:
        """On Windows, ctrl+c ends no wait before its end."""
        seen: list[float] = []

        def wait(seconds: float) -> None:
            seen.append(seconds)
            raise KeyboardInterrupt

        monkeypatch.setattr(kept.keeping._wake, "wait", wait)
        kept.keep(plan(ONE, interval=interval))
        with pytest.raises(KeyboardInterrupt):
            kept.keeping.run()
        assert seen == [pytest.approx(waits)]

    def test_it_logs_no_step(self, kept: Kept, caplog) -> None:
        with caplog.at_level(logging.INFO):
            kept.keep(plan(ONE))
            kept.work()
        assert caplog.records == []


class TestTwoRoundsAtOnce:
    def test_a_second_starts_after_ten_seconds_and_never_a_third(
        self, two: Kept
    ) -> None:
        seen: list[list[Path]] = []

        def second(_on_step: StepCallback) -> None:
            seen.append(two.beside(SECOND_SECONDS))

        def first(_on_step: StepCallback) -> None:
            seen.append(two.beside(SECOND_SECONDS - 1))
            seen.append(two.beside(1))

        two.keep(plan(ONE), plan(TWO), plan(THREE))
        two.indexer.refreshes = {ONE: first, TWO: second}
        assert two.work() == [ONE, TWO, THREE]
        assert seen == [[], [], [TWO]]

    def test_two_never_run_for_one_index(self, two: Kept) -> None:
        """A person asks for the index again, and its interval ends too."""
        seen: list[list[Path]] = []

        def first(_on_step: StepCallback) -> None:
            if not seen:
                two.keeping.ask(ONE)
                # The plan of the path runs beside the round, and no other round.
                seen.append(two.beside(SECOND_SECONDS))
                seen.append(two.beside(100))

        two.keep(plan(ONE))
        two.indexer.refreshes[ONE] = first
        assert two.work() == [ONE, ONE]
        assert seen == [[], []]
        assert len(two.indexer.asked) >= 2

    @pytest.mark.parametrize("built", [True, False])
    @pytest.mark.parametrize(
        ("one", "other", "beside"),
        [
            ((Path("/r"), ONE), (Path("/r"), TWO), []),
            ((Path("/r"), ONE), (Path("/r"), ONE), [TWO]),
            ((Path("/r"), ONE), (Path("/s"), TWO), [TWO]),
            ((None, None), (None, None), [TWO]),
        ],
    )
    def test_two_checkouts_of_one_repository_run_one_after_the_other(
        self,
        two: Kept,
        built: bool,
        one: RepositoryCheckout,
        other: RepositoryCheckout,
        beside: list[Path],
    ) -> None:
        """They share their vectors, so a text is embedded once.

        An index that is not built has no repository on record.
        """
        seen: list[list[Path]] = []
        two.keep(
            *(
                Plan(tree, (Owner(tree, of if built else None),), identity=of)
                for tree, of in ((ONE, one), (TWO, other))
            )
        )
        two.indexer.refreshes[ONE] = lambda _: seen.append(two.beside(SECOND_SECONDS))
        assert two.work() == [ONE, TWO]
        assert seen == [beside]

    def test_a_plan_runs_beside_a_round_of_hours(self, two: Kept) -> None:
        """An index that is new below a path waited for the end of the round."""
        seen: list[Path] = []

        def first(_on_step: StepCallback) -> None:
            del two.indexer.refreshes[ONE]
            two.indexer.plans[TWO] = plan(TWO, TWO, THREE)
            two.beside(3600)
            while two.keeping.turn():
                pass
            seen.extend(two.indexer.visited)

        two.keep(plan(ONE), plan(TWO))
        two.indexer.refreshes[ONE] = first
        two.work()
        assert set(seen) == {ONE, TWO, THREE}
        assert seen.count(ONE) == 1


class TestALongRound:
    def two_long(self, two: Kept, second: Refresh, after: Refresh) -> None:
        """Keep three indexes. The round of ONE holds a slot while *second* runs.

        *second* is the first round of TWO, and *after* is what ONE does then.
        """

        def first(on_step: StepCallback) -> None:
            del two.indexer.refreshes[ONE]
            two.beside(SECOND_SECONDS)
            after(on_step)

        # No interval ends during the test, so no plan takes a slot.
        two.keep(*(plan(tree, interval=0.0) for tree in (ONE, TWO, THREE)))
        two.indexer.refreshes = {ONE: first, TWO: second}

    def test_the_younger_stops_once_at_its_step_and_then_runs_to_its_end(
        self, two: Kept
    ) -> None:
        ended: list[str] = []
        began: list[list[Path]] = []
        states: list[TreeState] = []

        def again(on_step: StepCallback) -> None:
            two.keeping.ask(ONE)
            two.beside(SECOND_SECONDS)
            began.append(two.beside(0))
            ended.append("second")

        def busy(on_step: StepCallback) -> None:
            """Hold the other slot while THREE waits, so one of the two must stop."""
            del two.indexer.refreshes[ONE]
            two.keeping.ask(THREE)
            two.beside(10 * LONG_SECONDS)
            on_step(Progress(EMBED, 8, 256))
            ended.append("never")

        def second(on_step: StepCallback) -> None:
            two.beside(LONG_SECONDS - 1)
            on_step(Progress(EMBED, 8, 256))
            two.beside(1)
            two.indexer.refreshes = {TWO: again, ONE: busy}
            on_step(Progress(EMBED, 16, 256))
            ended.append("never")

        def after(_on_step: StepCallback) -> None:
            states.append(two.state(TWO))
            # The round of ONE is long too, so TWO waits and THREE does not.
            began.append(two.beside(0))
            began.append(two.beside(0))
            states.append(two.state(TWO))
            ended.append("first")

        self.two_long(two, second, after)
        runs = two.work()
        assert ended == ["first", "second"]
        assert began == [[THREE], [], [ONE]]
        assert runs.count(TWO) == 2
        first, later = states
        assert (first.phase, first.stage, first.done) == (Phase.WAITING, None, 0)
        assert (later.phase, later.behind) == (Phase.WAITING, (ONE,))
        # It builds the index that the first round did not finish.
        jobs = [job for job in two.indexer.jobs if job.owner.tree == TWO]
        assert [job.create for job in jobs] == [True, True]

    def test_its_work_stays_owed_after_the_use_of_its_index_ends(
        self, two: Kept
    ) -> None:
        def second(on_step: StepCallback) -> None:
            two.beside(LONG_SECONDS)
            del two.indexer.refreshes[TWO]
            on_step(Progress(EMBED, 8, 256))

        def after(_on_step: StepCallback) -> None:
            two.now += IN_USE_SECONDS

        self.two_long(two, second, after)
        assert two.work().count(TWO) == 2

    def test_it_keeps_the_problem_of_the_round_before_it(self, two: Kept) -> None:
        """A round that stopped does not say that the index is well."""
        seen: list[TreeState] = []

        def second(on_step: StepCallback) -> None:
            two.beside(LONG_SECONDS)
            del two.indexer.refreshes[TWO]
            on_step(Progress(EMBED, 8, 256))

        problem = Problem(ProblemKind.DISK, {"error": "OSError", "at": "a.py:1"})
        two.board.post(TreeState(TWO, problem=problem))
        self.two_long(two, second, lambda _step: seen.append(two.state(TWO)))
        two.work()
        assert [(state.phase, state.problem) for state in seen] == [
            (Phase.WAITING, problem)
        ]
        assert two.state(TWO).problem is None

    def test_with_no_step_the_indexer_hears_it(self, two: Kept, monkeypatch) -> None:
        heard: list[bool] = []
        refresh = two.indexer.refresh

        def asking(job: Job, on_step: StepCallback, stops: Stops = never) -> None:
            refresh(job, on_step)
            if job.owner.tree == TWO and not heard:
                two.beside(LONG_SECONDS)
                two.beside(STEP_SECONDS - 1)
                heard.append(stops())
                two.beside(1)
                heard.append(stops())
                raise IndexerStopped

        monkeypatch.setattr(two.indexer, "refresh", asking)
        self.two_long(two, lambda _step: None, lambda _step: None)
        assert two.work().count(TWO) == 2
        assert heard == [False, True]

    def test_a_plan_that_stops_is_a_failure(self, two: Kept, caplog) -> None:
        two.keep(plan(ONE, interval=0.0))
        good = two.indexer.plans[ONE]
        two.indexer.plans[ONE] = IndexerStopped()
        assert two.work() == []
        assert "takes too long while other work waits" in caplog.text
        two.indexer.plans[ONE] = good
        assert two.after(29) == []
        assert two.after(1) == [ONE]


class TestAChildThatHangs:
    HANGS = Problem(ProblemKind.HANGS, {"seconds": "5400"})

    def test_its_index_rests_for_six_hours_and_its_slot_is_free(
        self, kept: Kept, caplog
    ) -> None:
        kept.keep(plan(ONE, interval=10.0), plan(TWO, interval=10.0))
        kept.raises(ONE, IndexerFailed(self.HANGS))
        assert kept.work() == [ONE, TWO]
        assert kept.state().problem == self.HANGS
        assert "gave no sign for 90 minutes" in caplog.text
        assert ONE not in kept.after(PARKED_SECONDS - 1)
        assert ONE in kept.after(1)

    def test_a_request_ends_the_rest(self, kept: Kept) -> None:
        kept.keep(plan(ONE))
        kept.raises(ONE, IndexerFailed(self.HANGS))
        kept.work()
        kept.keeping.ask(ONE)
        assert kept.work() == [ONE]

    def test_a_path_whose_plan_hangs_gets_the_usual_wait(self, kept: Kept) -> None:
        """No client can ask for a path with no plan, so it rested for 6 hours."""
        kept.keep(plan(ONE))
        good = kept.indexer.plans[ONE]
        kept.indexer.plans[ONE] = IndexerFailed(self.HANGS)
        assert kept.work() == []
        assert kept.after(WAITS[0] - 1) == []
        kept.after(1)
        assert len(kept.indexer.asked) == 2
        kept.indexer.plans[ONE] = good
        assert kept.after(WAITS[1]) == [ONE]

    def test_another_failure_of_a_plan_gets_the_usual_wait(self, kept: Kept) -> None:
        kept.keep(plan(ONE, interval=1000.0))
        kept.work()
        kept.indexer.plans[ONE] = IndexerFailed.crashed(1)
        kept.after(1000)
        asked = len(kept.indexer.asked)
        kept.after(WAITS[0] - 1)
        assert len(kept.indexer.asked) == asked
        kept.after(1)
        assert len(kept.indexer.asked) == asked + 1

    @pytest.mark.parametrize("error", [IndexerFailed(HANGS), IndexerStopped()])
    def test_a_path_with_a_plan_rests_and_a_request_ends_that(
        self, kept: Kept, error: Exception
    ) -> None:
        """No kill ends a child on a dead disk, so each try left one more.

        Beside a long round, the plan stops for other work before it hangs.
        """
        kept.keep(plan(ONE))
        kept.work()
        kept.indexer.plans[ONE] = error
        kept.after(30)
        asked = len(kept.indexer.asked)
        # Its indexes go on, because each has rounds of its own.
        assert kept.after(PARKED_SECONDS - 1) == [ONE]
        assert len(kept.indexer.asked) == asked
        kept.keeping.ask(ONE)
        kept.work()
        assert len(kept.indexer.asked) == asked + 1
        kept.after(PARKED_SECONDS)
        assert len(kept.indexer.asked) == asked + 2


class TestAFileThatKills:
    BAD = Attempt(ONE / "secret-name.c", FileStamp(1, 2), "7")

    def dies(self, kept: Kept, *deaths: Attempt | None, status: int = -11) -> None:
        """Let the next rounds of ONE die, each in the parse that it names."""
        left = list(deaths)

        def refresh(_on_step: StepCallback) -> None:
            if left:
                raise IndexerFailed.crashed(status, left.pop(0))

        kept.indexer.refreshes[ONE] = refresh

    def told(self, kept: Kept) -> list[tuple[bool, tuple[Attempt, ...]]]:
        return [(job.names, job.leave) for job in kept.indexer.jobs]

    def test_the_round_after_two_deaths_leaves_it(self, kept: Kept, caplog) -> None:
        kept.keep(plan(ONE))
        self.dies(kept, None, self.BAD)
        kept.work()
        kept.after(30)
        assert "secret-name.c" in caplog.text
        assert "secret-name.c" not in repr(kept.board.states())
        kept.after(60)
        assert self.told(kept) == [(False, ()), (True, ()), (True, (self.BAD,))]
        assert kept.state().problem is None

    def test_it_stays_out_of_each_later_round_that_asks_for_no_names(
        self, kept: Kept
    ) -> None:
        kept.keep(plan(ONE))
        self.dies(kept, None, self.BAD)
        for seconds in (0, 30, 60, 30):
            kept.after(seconds)
        assert self.told(kept)[-1] == (False, (self.BAD,))

    def test_a_second_file_joins_it_and_a_new_version_takes_its_place(
        self, kept: Kept
    ) -> None:
        other = Attempt(ONE / "b.c", FileStamp(1, 2), "7")
        newer = Attempt(self.BAD.path, FileStamp(9, 2), "7")
        kept.keep(plan(ONE))
        self.dies(kept, None, self.BAD, other, newer)
        for seconds in (0, 30, 60, 300, 1800):
            kept.after(seconds)
        assert self.told(kept)[-1] == (True, (newer, other))

    @pytest.mark.parametrize(
        ("status", "last"),
        [
            (-11, WAITS[0]),
            # The system kills it when memory is short, whatever file it reads.
            (-9, WAITS[2]),
        ],
    )
    def test_each_file_that_ends_the_parser_costs_the_shortest_wait(
        self, kept: Kept, status: int, last: float
    ) -> None:
        """A tree with ten such files had no index for four hours."""
        other = Attempt(ONE / "b.c", FileStamp(1, 2), "7")
        kept.keep(plan(ONE))
        self.dies(kept, None, self.BAD, other, status=status)
        for wait in (0, WAITS[0], WAITS[0] if status == -11 else WAITS[1]):
            assert kept.after(wait) == [ONE]
        assert kept.after(last - 1) == []
        assert kept.after(1) == [ONE]
        assert self.told(kept)[-1] == (True, (self.BAD, other))

    def test_a_file_that_ends_the_parser_in_each_version_gets_the_usual_waits(
        self, kept: Kept
    ) -> None:
        """A program wrote it again and again, and each round started a process."""
        newer = Attempt(self.BAD.path, FileStamp(9, 2), "7")
        newest = Attempt(self.BAD.path, FileStamp(10, 2), "7")
        kept.keep(plan(ONE))
        self.dies(kept, None, self.BAD, newer, newest)
        for wait in (0, WAITS[0], WAITS[0], WAITS[2], WAITS[3]):
            assert kept.after(wait - 1) == [] if wait else True
            assert kept.after(1) == [ONE]
        assert self.told(kept)[-1] == (True, (newest,))

    def test_a_death_outside_a_parse_blames_no_file(self, kept: Kept) -> None:
        kept.keep(plan(ONE))
        self.dies(kept, None, None)
        for seconds in (0, 30, 60):
            kept.after(seconds)
        assert self.told(kept)[-1] == (True, ())

    def test_another_failure_asks_for_no_names(self, kept: Kept) -> None:
        kept.keep(plan(ONE))
        kept.raises(ONE, OSError("disk gone"))
        kept.work()
        kept.after(30)
        assert self.told(kept) == [(False, ()), (False, ())]


class TestTheThreads:
    """The threads of the daemon. An event orders them, and no test waits long."""

    def test_the_end_of_some_work_ends_the_wait_of_the_loop(self, monkeypatch) -> None:
        """A free slot waited for up to a second."""
        works: list[Callable[[], None]] = []
        ended: list[bool] = []

        def start(work: Callable[[], None]) -> Callable[[], None]:
            works.append(work)
            return lambda: None

        indexer = FakeIndexer()
        indexer.plans[ONE] = plan(ONE)
        keeping = Keeping(
            [indexer],
            Board(),
            FakeWatchList(),
            clock=lambda: 1000.0,
            start=start,
        )

        def wait(_seconds: float) -> None:
            assert not keeping._wake.is_set()
            works.pop()()
            ended.append(keeping._wake.is_set())
            if indexer.jobs:
                raise KeyboardInterrupt

        monkeypatch.setattr(keeping._wake, "wait", wait)
        keeping.keep([ONE])
        with pytest.raises(KeyboardInterrupt):
            keeping.run()
        assert ended == [True, True]

    def test_an_interrupt_ends_the_work_of_each_slot(self, monkeypatch) -> None:
        began, ended, stopped = threading.Barrier(3), [], []

        class Waits(FakeIndexer):
            """Work until the caller wants no more, as a child that hangs does."""

            def refresh(
                self, job: Job, on_step: StepCallback, stops: Stops = never
            ) -> None:
                began.wait(30)
                while not stops():
                    pass
                ended.append(job.owner.tree)
                raise IndexerStopped

            def stop(self) -> None:
                stopped.append(len(ended))

        now = [1000.0]
        indexers = [Waits(), Waits()]
        for indexer in indexers:
            indexer.plans = {ONE: plan(ONE), TWO: plan(TWO)}
        keeping = Keeping(indexers, Board(), FakeWatchList(), clock=lambda: now[0])
        rounds: list[Path] = []
        begin = keeping._indexes.begin
        monkeypatch.setattr(
            keeping._indexes, "begin", lambda tree: rounds.append(tree) or begin(tree)
        )

        def wait(_seconds: float) -> None:
            if len(rounds) == 1:
                now[0] += SECOND_SECONDS
            if len(rounds) == 2:
                began.wait(30)
                raise KeyboardInterrupt

        monkeypatch.setattr(keeping._wake, "wait", wait)
        before = threading.active_count()
        keeping.keep([ONE, TWO])
        with pytest.raises(KeyboardInterrupt):
            keeping.run()
        assert threading.active_count() == before
        assert sorted(ended) == [ONE, TWO]
        assert stopped == [2, 2]

    @pytest.mark.parametrize("ends", [True, False])
    def test_a_second_interrupt_kills_after_the_work_had_time_to_end(
        self, monkeypatch, ends: bool
    ) -> None:
        """A child ends the program that it started, and a kill leaves that one."""
        done: list[str] = []
        works: list[Callable[[], None]] = []

        class Killed(FakeIndexer):
            def kill(self) -> None:
                done.append("kill")

        def start(work: Callable[[], None]) -> Callable[[], None]:
            works.append(work)
            return interrupt

        def interrupt(*_given: object) -> None:
            raise KeyboardInterrupt

        def get(timeout: float) -> object:
            """End the work during the wait, or press ctrl+c a third time."""
            assert timeout == END_SECONDS
            if not ends:
                raise KeyboardInterrupt
            works.pop()()
            done.append("end")
            return ended.get_nowait()

        indexers, now = [Killed(), Killed()], [1000.0]
        for indexer in indexers:
            indexer.plans = {ONE: plan(ONE), TWO: plan(TWO)}
        keeping = Keeping(
            indexers, Board(), FakeWatchList(), clock=lambda: now[0], start=start
        )
        ended = keeping._ended
        monkeypatch.setattr(keeping._wake, "wait", interrupt)
        keeping.keep([ONE, TWO])
        assert keeping.turn()
        now[0] += SECOND_SECONDS
        assert keeping.turn()
        monkeypatch.setattr(keeping, "_ended", SimpleNamespace(get=get, put=ended.put))
        monkeypatch.setattr(keeping, "turn", lambda: False)
        with pytest.raises(KeyboardInterrupt):
            keeping.run()
        # Each child has a time of its own before the first kill.
        assert done == [*(["end", "end"] if ends else []), "kill", "kill"]

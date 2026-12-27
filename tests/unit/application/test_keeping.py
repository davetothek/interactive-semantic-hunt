"""Test which plan and which round runs next, and what the board says of each.

The indexer is a fake, and the test moves both clocks. No thread runs, except
where a test says so.
"""

import logging
import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from ish.application.board import Board
from ish.application.keeping import LIST_SECONDS, POST_SECONDS, Keeping
from ish.application.ports.daemon import Phase, Problem, ProblemKind, TreeState
from ish.application.ports.indexer import (
    Indexer,
    IndexerFailed,
    Job,
    Owner,
    Plan,
    StepCallback,
)
from ish.application.progress import EMBED, HELD, LEFT, READ, REFRESH, Progress

ONE, TWO, SUB = Path("/p/one"), Path("/p/two"), Path("/p/one/sub")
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
        self, path: Path, *, create: bool = False, checkouts: bool = False
    ) -> Plan | None:
        self.asked.append((path, create, checkouts))
        plan = self.plans[path]
        if isinstance(plan, Exception):
            raise plan
        return plan

    def refresh(self, job: Job, on_step: StepCallback) -> None:
        self.jobs.append(job)
        self.refreshes.get(job.owner.tree, lambda _step: None)(on_step)

    def stop(self) -> None:
        """Do nothing."""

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
    """A ``Keeping`` with a fake for each thing that it talks to."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.wall = WALL
        self.indexer = FakeIndexer()
        self.board = Board()
        self.watch_list = FakeWatchList()
        self.keeping = Keeping(
            self.indexer,
            self.board,
            self.watch_list,
            clock=lambda: self.now,
            wall=lambda: self.wall,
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

    def leaves(self, tree: Path, step: Progress) -> None:
        self.indexer.refreshes[tree] = lambda on_step: on_step(step)

    def raises(self, tree: Path, error: BaseException) -> None:
        def fail(_on_step: StepCallback) -> None:
            raise error

        self.indexer.refreshes[tree] = fail


@pytest.fixture()
def kept() -> Kept:
    return Kept()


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
        kept.watch_list.error = ValueError("Cannot parse /c.toml: line 1")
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
        kept.watch_list.error = ValueError("not a URL: https://sam:pw@example.com")
        kept.loop(LIST_SECONDS)
        assert len(caplog.records) == 2
        assert caplog.messages[1].endswith("not a URL: https://example.com")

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

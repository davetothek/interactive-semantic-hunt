"""Test what a program can ask of the loop: a use, the end of one, and a round.

The indexer and the clocks are those of ``test_keeping``. A call works on the
thread of the loop, so each test runs the loop after the call.
"""

import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from ish.application.keeping import (
    NO_DIRECTORY,
    NOT_ITS_OWN,
    Request,
)
from ish.application.ports.daemon import Phase, ProblemKind, StopReason, TreeState
from ish.application.ports.indexer import IndexerFailed, IndexerStopped, Owner, Plan
from ish.application.progress import HELD, Progress
from ish.application.slots import SECOND_SECONDS
from ish.application.watching import IN_USE_SECONDS, PARKED_SECONDS, WAITS
from tests.unit.application.test_keeping import (
    ONE,
    SUB,
    TWO,
    WALL,
    Kept,
    plan,
)

ANY = Path("/p/any")
CHECKED = WALL - 5


@pytest.fixture()
def kept() -> Kept:
    return Kept()


@pytest.fixture()
def two() -> Kept:
    return Kept(slots=2)


def indexed(tree: Path = ANY, checked: float | None = CHECKED, **more) -> Plan:
    """Return the plan of a tree whose index had its last check at *checked*."""
    return Plan(tree, (Owner(tree, None, 30.0, checked),), interval=30.0, **more)


def end_of(request: Request) -> TreeState:
    """Return the only end of *request*, which must have one."""
    assert request.waiting == []
    (state,) = request.ends()
    return state


class TestAUse:
    def test_an_index_in_use_gets_rounds_until_the_use_ends(self, kept: Kept) -> None:
        kept.indexer.plans[ANY] = indexed()
        kept.keeping.use([ANY])
        assert kept.work() == []
        assert kept.after(25) == [ANY]
        assert kept.after(30) == [ANY]
        assert kept.after(IN_USE_SECONDS) == []

    def test_the_last_use_decides_the_end(self, kept: Kept) -> None:
        kept.indexer.plans[ANY] = indexed()
        kept.keeping.use([ANY])
        kept.work()
        for seconds in range(30, 1200, 30):
            if seconds == 300:
                kept.keeping.use([ANY])
            in_use = seconds < 300 + IN_USE_SECONDS
            assert kept.after(30) == [ANY] * in_use

    def test_its_plan_comes_before_the_plan_of_a_path(self, kept: Kept) -> None:
        """Somebody waits for it."""
        kept.indexer.plans[ANY] = indexed()
        kept.keep(plan(ONE))
        kept.keeping.use([ANY])
        kept.work()
        assert [path for path, *_more in kept.indexer.asked] == [ANY, ONE]

    def test_its_round_knows_the_checkout_and_keeps_the_model_loaded(
        self, kept: Kept
    ) -> None:
        owner = Owner(ANY, (Path("/p/.git"), ANY), 30.0, CHECKED)
        kept.indexer.plans[ANY] = Plan(ANY, (owner,), interval=30.0)
        kept.keeping.use([ANY])
        assert kept.after(30) == [ANY]
        (job,) = kept.indexer.jobs
        assert (job.owner, job.warm) == (owner, ANY)

    def test_it_builds_no_index(self, kept: Kept) -> None:
        kept.indexer.plans[ANY] = Plan(ANY, (), interval=30.0)
        kept.keeping.use([ANY])
        assert kept.work() == []
        assert kept.indexer.asked == [(ANY, False, False)]
        assert kept.state(ANY) == TreeState(ANY)

    def test_an_index_that_somebody_deleted_is_not_built_again(
        self, kept: Kept
    ) -> None:
        kept.indexer.plans[ANY] = indexed()
        kept.keeping.use([ANY])
        kept.work()
        kept.after(30)
        assert not kept.indexer.jobs[0].create
        kept.indexer.plans[ANY] = Plan(ANY, (), interval=30.0)
        assert kept.after(30) == []
        assert kept.keeping.states() == []
        request = kept.keeping.refresh([ANY], create=False)
        assert kept.work() == []
        assert end_of(request) == TreeState(ANY)

    def test_it_ends_no_wait_after_a_failure(self, kept: Kept) -> None:
        kept.indexer.plans[ANY] = indexed(checked=None)
        kept.leaves(ANY, Progress("left", left={ANY: "Cannot."}))
        kept.keeping.use([ANY])
        assert kept.work() == [ANY]
        kept.keeping.use([ANY])
        assert kept.after(WAITS[0] - 1) == []
        assert kept.after(1) == [ANY]

    def test_a_plan_that_failed_also_waits(self, kept: Kept) -> None:
        kept.indexer.plans[ANY] = ValueError("secret")
        kept.keeping.use([ANY])
        kept.work()
        kept.keeping.use([ANY])
        kept.after(WAITS[0] - 1)
        assert len(kept.indexer.asked) == 1
        assert kept.state(ANY).problem is not None

    def test_no_plan_of_a_path_holds_it(self, kept: Kept) -> None:
        """A status file for each of these plans would claim a kept tree."""
        kept.indexer.plans[ANY] = indexed()
        kept.keeping.use([ANY])
        kept.work()
        assert kept.keeping.plans() == {}
        assert kept.keeping.states() == [TreeState(ANY, checked=CHECKED)]

    def test_a_program_that_listens_hears_of_the_last_check(self, kept: Kept) -> None:
        kept.indexer.plans[ANY] = indexed()
        with kept.board.listen() as listener:
            listener.follow([ANY])
            kept.keeping.use([ANY])
            kept.work()
            assert listener.take(0) == [TreeState(ANY, checked=CHECKED)]

    def test_an_index_of_the_list_gets_no_second_schedule(self, kept: Kept) -> None:
        kept.keep(plan(ONE))
        assert kept.work() == [ONE]
        kept.keeping.use([ONE])
        assert kept.work() == []
        assert kept.after(30) == [ONE]

    def test_two_checkouts_of_one_repository_take_turns(self, two: Kept) -> None:
        """Else both embed the texts that they share."""
        for tree in (ANY, TWO):
            two.indexer.plans[tree] = indexed(
                tree, None, identity=(Path("/p/.git"), tree)
            )
        beside: list[list[Path]] = []

        def first(_on_step) -> None:
            beside.append(two.beside(SECOND_SECONDS))

        two.indexer.refreshes[ANY] = first
        two.keeping.use([ANY, TWO])
        assert two.work() == [ANY, TWO]
        assert beside == [[]]


def test_a_tree_that_a_request_waits_for_is_one_of_the_states(kept: Kept) -> None:
    """No plan means it yet, so ``ish daemon status`` did not show it."""
    for tree in (ANY, TWO):
        kept.indexer.plans[tree] = indexed(tree)
    seen: list[list[TreeState]] = []

    def during(_on_step) -> None:
        kept.keeping.refresh([TWO])
        kept.keeping.turn()
        seen.append(kept.keeping.states())
        seen.append(kept.keeping.states([TWO]))

    kept.indexer.refreshes[ANY] = during
    kept.keeping.refresh([ANY])
    kept.work()
    phases = [[(state.tree, state.phase) for state in states] for states in seen]
    waits = (TWO, Phase.WAITING)
    assert phases == [[(ANY, Phase.REFRESHING), waits], [waits]]
    ends = [(state.tree, state.phase) for state in kept.keeping.states()]
    assert ends == [(ANY, Phase.IDLE), (TWO, Phase.IDLE)]


class TestTheEndOfAUse:
    def test_it_ends_the_rounds(self, kept: Kept) -> None:
        kept.indexer.plans[ANY] = indexed()
        kept.keeping.use([ANY])
        kept.work()
        kept.keeping.end_use([ANY])
        assert kept.after(100) == []
        assert kept.keeping.states() == []

    def test_it_reads_the_watch_list_at_once(self, kept: Kept) -> None:
        kept.lists(plan(ONE))
        kept.keeping.end_use([ONE])
        assert kept.work() == [ONE]

    @pytest.mark.parametrize("asks", [False, True])
    def test_it_stops_a_round_that_nobody_waits_for(
        self, two: Kept, asks: bool
    ) -> None:
        two.indexer.plans[ANY] = indexed(checked=None)
        stops: list[bool] = []

        def refresh(_on_step) -> None:
            two.keeping.end_use([ANY])
            two.keeping.turn()
            (work,) = two.keeping._slots._running
            stops.append(two.keeping._must_stop(work))

        two.indexer.refreshes[ANY] = refresh
        two.keeping.use([ANY])
        request = two.keeping.refresh([ANY]) if asks else None
        two.work()
        assert stops[0] is not asks
        assert request is None or end_of(request).problem is None

    def test_it_stops_no_round_of_the_list(self, two: Kept) -> None:
        stops: list[bool] = []

        def refresh(_on_step) -> None:
            two.keeping.end_use([ONE])
            two.keeping.turn()
            (work,) = two.keeping._slots._running
            stops.append(two.keeping._must_stop(work))

        two.indexer.refreshes[ONE] = refresh
        two.keep(plan(ONE))
        two.work()
        assert stops == [False]

    def test_a_plan_that_nobody_needs_stops_and_says_nothing(self, two: Kept) -> None:
        real = two.indexer.plan

        def stopped(*_given, stops: Callable[[], bool], **_more) -> Plan:
            two.keeping.end_use([ANY])
            two.keeping.turn()
            assert stops()
            raise IndexerStopped

        two.indexer.plan = stopped
        two.keeping.use([ANY])
        two.work()
        assert two.state(ANY).problem is None
        # The next request gets a plan of its own.
        two.indexer.plan = real
        two.indexer.plans[ANY] = indexed()
        request = two.keeping.refresh([ANY])
        assert two.work() == [ANY]
        assert end_of(request).problem is None


class TestARequest:
    def test_it_builds_an_index_and_ends_after_the_round(self, kept: Kept) -> None:
        kept.indexer.plans[ANY] = indexed(checked=None)
        request = kept.keeping.refresh([ANY])
        assert request.waiting == [ANY]
        assert kept.work() == [ANY]
        assert kept.indexer.jobs[0].create
        assert end_of(request) == TreeState(ANY, checked=WALL)

    def test_the_plan_of_a_use_that_runs_is_not_its_answer(self, two: Kept) -> None:
        """That plan builds no index, and the request wants one."""
        requests: list[Request] = []

        def planned(_path: Path, *, create: bool, **_more) -> Plan:
            if not requests:
                requests.append(two.keeping.refresh([ANY]))
                two.beside(SECOND_SECONDS)
            return indexed(checked=None) if create else Plan(ANY, (), interval=30.0)

        two.indexer.plan = planned
        two.keeping.use([ANY])
        assert two.work() == [ANY]
        assert two.indexer.jobs[0].create
        assert end_of(requests[0]).checked == two.wall

    @pytest.mark.parametrize("reindex", [False, True])
    def test_it_waits_for_the_first_round_of_a_path_of_the_list(
        self, kept: Kept, reindex: bool
    ) -> None:
        """The request builds no index, and the list builds this one."""
        kept.keep(plan(ONE))
        kept.keeping.turn()
        kept.indexer.plans[ONE] = Plan(ONE, (), interval=30.0)
        request = kept.keeping.refresh([ONE], create=False, reindex=reindex)
        kept.keeping.turn()
        assert request.waiting == [ONE]
        assert kept.state(ONE).phase is Phase.WAITING
        assert kept.work() == [ONE]
        (job,) = kept.indexer.jobs
        assert (job.create, job.reindex) == (True, reindex)
        assert end_of(request) == TreeState(ONE, checked=WALL)

    def test_it_also_waits_when_that_path_has_no_plan_yet(self, kept: Kept) -> None:
        """Only the plan of the path says that the list builds the index."""

        def planned(path: Path, *, create: bool, **_more) -> Plan:
            asked.append((path, create))
            return indexed(path, None) if create else Plan(path, (), interval=30.0)

        asked: list[tuple[Path, bool]] = []
        kept.indexer.plan = planned
        kept.keep(plan(TWO), plan(ONE))
        request = kept.keeping.refresh([ONE], create=False)
        kept.work()
        assert asked == [(ONE, True), (ONE, False), (TWO, True)]
        assert end_of(request) == TreeState(ONE, checked=WALL)

    def test_a_path_that_left_the_list_before_it_gets_no_check(
        self, kept: Kept
    ) -> None:
        """Nothing builds its index now."""
        kept.keep(plan(ONE))
        kept.keeping.turn()
        kept.keep()
        kept.indexer.plans[ONE] = Plan(ONE, (), interval=30.0)
        request = kept.keeping.refresh([ONE], create=False)
        kept.work()
        assert not any(job.create for job in kept.indexer.jobs)
        assert end_of(request) == TreeState(ONE)

    def test_a_deleted_index_of_the_list_gets_no_check(self, kept: Kept) -> None:
        """No round builds it again, so a time of a check is not true."""
        kept.keep(indexed(ONE))
        kept.work()
        kept.indexer.plans[ONE] = Plan(ONE, (), interval=30.0)
        request = kept.keeping.refresh([ONE], create=False)
        assert kept.work() == []
        assert end_of(request) == TreeState(ONE)

    def test_it_ends_when_that_path_leaves_the_list_first(self, kept: Kept) -> None:
        kept.keep(plan(ONE))
        kept.keeping.turn()
        kept.indexer.plans[ONE] = Plan(ONE, (), interval=30.0)
        request = kept.keeping.refresh([ONE], create=False)
        kept.keeping.turn()
        kept.keeping.keep([])
        kept.work()
        assert not any(job.create for job in kept.indexer.jobs)
        assert request.waiting == []

    def test_it_reads_every_file_again_only_when_it_says_so(self, kept: Kept) -> None:
        kept.indexer.plans[ANY] = indexed()
        kept.keeping.refresh([ANY], reindex=True)
        kept.work()
        kept.keeping.refresh([ANY])
        kept.work()
        assert [job.reindex for job in kept.indexer.jobs] == [True, False]

    def test_a_round_that_began_before_it_is_not_the_answer(self, two: Kept) -> None:
        two.indexer.plans[ANY] = indexed(checked=None)
        later: list[Request] = []

        def refresh(_on_step) -> None:
            if not later:
                later.append(two.keeping.refresh([ANY]))
                two.beside(SECOND_SECONDS)
                assert later[0].waiting == [ANY]

        two.indexer.refreshes[ANY] = refresh
        first = two.keeping.refresh([ANY])
        two.keeping.turn()
        two.keeping.turn()
        assert first.waiting == [] and later[0].waiting == [ANY]
        assert two.work() == [ANY]
        assert later[0].waiting == []

    def test_a_round_that_stops_for_other_work_is_not_the_answer(
        self, kept: Kept
    ) -> None:
        kept.indexer.plans[ANY] = indexed(checked=None)
        waits: list[list[Path]] = []

        def refresh(_on_step) -> None:
            waits.append(request.waiting)
            if len(waits) == 1:
                raise IndexerStopped

        kept.indexer.refreshes[ANY] = refresh
        request = kept.keeping.refresh([ANY])
        assert kept.work() == [ANY, ANY]
        assert waits == [[ANY], [ANY]]
        assert end_of(request).problem is None

    def test_it_ends_a_wait_and_returns_when_the_round_fails(self, kept: Kept) -> None:
        kept.indexer.plans[ANY] = indexed()
        kept.leaves(ANY, Progress("left", left={ANY: "Cannot."}))
        for _again in range(2):
            request = kept.keeping.refresh([ANY])
            assert kept.work() == [ANY]
            problem = end_of(request).problem
            assert problem is not None and problem.fields["said"] == "Cannot."

    def test_it_returns_when_another_program_holds_the_index(self, kept: Kept) -> None:
        kept.indexer.plans[ANY] = indexed()
        kept.leaves(ANY, Progress(HELD, left={ANY: "Held."}))
        request = kept.keeping.refresh([ANY])
        kept.work()
        problem = end_of(request).problem
        assert problem is not None and problem.kind is ProblemKind.LOCK

    @pytest.mark.parametrize(
        ("made", "create", "said"),
        [
            (None, True, NO_DIRECTORY),
            (None, False, NO_DIRECTORY),
            (plan(ANY, SUB), True, NOT_ITS_OWN),
            (Plan(ANY, ()), True, NOT_ITS_OWN),
            (Plan(ANY, ()), False, None),
        ],
    )
    def test_a_tree_with_no_index_gets_an_answer(
        self, kept: Kept, made: Plan | None, create: bool, said: str | None
    ) -> None:
        kept.indexer.plans[ANY] = made
        for _again in range(2):
            request = kept.keeping.refresh([ANY], create=create)
            assert kept.work() == []
            problem = end_of(request).problem
            assert (problem and problem.fields["said"]) == said

    def test_a_plan_that_fails_is_an_answer(self, kept: Kept, caplog) -> None:
        kept.indexer.plans[ANY] = IndexerFailed.hung(9.0)
        request = kept.keeping.refresh([ANY])
        kept.work()
        problem = end_of(request).problem
        assert problem is not None and problem.kind is ProblemKind.HANGS
        assert kept.state(ANY).problem == problem
        assert f"Cannot refresh {ANY}: " in caplog.text
        kept.after(PARKED_SECONDS - 1)
        # A tree in use gets a plan once its rest ends, and not before.
        kept.keeping.use([ANY])
        kept.work()
        assert len(kept.indexer.asked) == 1
        kept.after(1)
        assert len(kept.indexer.asked) == 2

    def test_a_plan_that_stops_for_other_work_is_an_answer(self, kept: Kept) -> None:
        """A disk that does not answer would hold the caller for ever."""
        kept.indexer.plans[ANY] = IndexerStopped()
        request = kept.keeping.refresh([ANY])
        kept.work()
        problem = end_of(request).problem
        assert problem is not None and problem.kind is ProblemKind.HANGS

    def test_the_answer_is_there_before_the_state_wakes_the_caller(
        self, kept: Kept, monkeypatch
    ) -> None:
        kept.indexer.plans[ANY] = indexed()
        request = kept.keeping.refresh([ANY])
        waiting: list[bool] = []
        post = kept.board.post

        def note(state: TreeState) -> None:
            waiting.append(bool(request.waiting))
            post(state)

        monkeypatch.setattr(kept.board, "post", note)
        kept.work()
        assert waiting[-1] is False and waiting[0] is True

    def test_the_trees_of_one_request_end_one_by_one(self, kept: Kept) -> None:
        kept.indexer.plans |= {ANY: indexed(), TWO: None}
        request = kept.keeping.refresh([ANY, TWO, ANY])
        kept.keeping.turn()
        kept.keeping.turn()
        assert request.waiting == [ANY]
        kept.work()
        assert [state.tree for state in request.ends()] == [ANY, TWO]
        # A daemon that runs for weeks keeps no request that ended.
        assert kept.keeping._requests == []


class TestAChangeOfTheList:
    @pytest.mark.parametrize("needs", ["use", "refresh"])
    def test_it_stops_no_round_that_a_program_needs(
        self, two: Kept, needs: str
    ) -> None:
        two.indexer.plans[ONE] = indexed(ONE, None)
        stops: list[bool] = []

        def refresh(_on_step) -> None:
            getattr(two.keeping, needs)([ONE])
            two.beside(SECOND_SECONDS)
            two.keeping.keep([])
            stops.extend(map(two.keeping._must_stop, two.keeping._slots._running))

        two.indexer.refreshes[ONE] = refresh
        two.keeping.keep([ONE])
        two.keeping.turn()
        two.keeping.turn()
        assert stops[0] is False
        two.indexer.refreshes.clear()
        two.work()
        # It has no path now, and the program still gets its rounds.
        assert two.after(30) == [ONE]
        assert two.keeping.plans() == {}

    def test_a_plan_of_a_path_that_left_gives_no_index(self, two: Kept) -> None:
        def planned(*_given, **_more) -> Plan:
            two.keeping.use([ONE])
            two.keeping._take_calls()
            two.keeping.keep([])
            return indexed(ONE)

        two.indexer.plan = planned
        two.keeping.keep([ONE])
        two.keeping.turn()
        assert two.keeping.plans() == {}


class TestTheLoop:
    def test_a_call_wakes_it_and_the_end_ends_it(self, kept: Kept) -> None:
        kept.indexer.plans[ANY] = indexed()
        left: list[StopReason] = []
        waits = threading.Event()
        woken: list[bool] = []
        real = kept.keeping._wake.wait

        def wait(_seconds: float) -> None:
            waits.set()
            woken.append(real(60))

        kept.keeping._wake.wait = wait
        loop = threading.Thread(target=kept.keeping.run, args=[left.append])
        with kept.board.listen() as listener:
            listener.follow([ANY])
            loop.start()
            assert waits.wait(60)
            request = kept.keeping.refresh([ANY])
            while request.waiting:
                assert listener.take(60)
        assert left == []
        kept.keeping.end()
        kept.keeping.end(StopReason.REPLACED)
        loop.join(60)
        # The first reason counts.
        assert not loop.is_alive() and left == [StopReason.ASKED]
        # No wait reached its limit.
        assert woken and all(woken)

    def test_an_interrupt_says_so_first_and_a_crash_does_not(
        self, kept: Kept, monkeypatch
    ) -> None:
        left: list[StopReason] = []
        for error in (KeyboardInterrupt, ZeroDivisionError):

            def turn(error=error) -> bool:
                raise error

            monkeypatch.setattr(kept.keeping, "turn", turn)
            with pytest.raises(error):
                kept.keeping.run(left.append)
        assert left == [StopReason.ASKED]

"""Test which index is due, and when, on a clock that the test moves."""

from pathlib import Path

import pytest

from ish.application.watching import (
    IN_USE_SECONDS,
    PARKED_SECONDS,
    WAITS,
    Round,
    Watching,
)

TREE = Path("/p/one")
OTHER = Path("/p/two")


class Clock:
    """A monotonic clock that moves only when the test says so."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def watching(clock: Clock) -> Watching:
    return Watching(clock)


def succeed(watching: Watching, tree: Path = TREE, interval: float = 30) -> None:
    """Do one round of *tree* that succeeds, in no time."""
    watching.succeeded(watching.begin(tree), interval)


def fail(watching: Watching, tree: Path = TREE) -> None:
    """Do one round of *tree* that fails, in no time."""
    watching.failed(watching.begin(tree))


class TestInUse:
    """Verify that an index outside the watch list is due only after a use."""

    def test_nothing_is_due_with_no_use(self, watching: Watching) -> None:
        assert watching.due() == []
        assert watching.seconds_until_due() is None

    def test_the_first_use_is_due_at_once(self, watching: Watching) -> None:
        watching.use(TREE)
        assert watching.due() == [TREE]
        assert watching.seconds_until_due() == 0

    def test_a_round_is_due_an_interval_after_the_end_of_the_last(
        self, watching: Watching, clock: Clock
    ) -> None:
        watching.use(TREE)
        begun = watching.begin(TREE)
        clock.now += 100
        watching.succeeded(begun, 30)
        assert watching.due() == []
        assert watching.seconds_until_due() == 30
        clock.now += 29
        assert watching.due() == []
        clock.now += 1
        assert watching.due() == [TREE]

    def test_rounds_end_600_s_after_the_last_use_and_begin_with_the_next(
        self, watching: Watching, clock: Clock
    ) -> None:
        start = clock.now
        watching.use(TREE)
        rounds = []
        while (seconds := watching.seconds_until_due()) is not None:
            clock.now += seconds
            rounds.append(clock.now - start)
            succeed(watching, interval=60)
        assert rounds == [0, 60, 120, 180, 240, 300, 360, 420, 480, 540]
        # An open connection makes no call, so a week later nothing is due.
        clock.now += 7 * 24 * 3600
        assert watching.due() == []
        assert watching.seconds_until_due() is None
        watching.use(TREE)
        assert watching.due() == [TREE]

    def test_a_late_loop_begins_no_round_for_an_index_out_of_use(
        self, watching: Watching, clock: Clock
    ) -> None:
        watching.use(TREE)
        clock.now += IN_USE_SECONDS - 1
        assert watching.due() == [TREE]
        clock.now += 1
        assert watching.due() == []

    def test_a_use_soon_after_a_check_waits_for_the_interval(
        self, watching: Watching, clock: Clock
    ) -> None:
        watching.use(TREE)
        succeed(watching)
        clock.now += 10
        watching.use(TREE)
        assert watching.due() == []
        assert watching.seconds_until_due() == 20

    def test_the_end_of_a_use_ends_its_rounds(self, watching: Watching) -> None:
        watching.use(TREE)
        watching.end_use(TREE)
        assert watching.due() == []

    def test_the_end_of_a_use_keeps_a_request(self, watching: Watching) -> None:
        watching.ask(TREE)
        watching.end_use(TREE)
        assert watching.due() == [TREE]
        succeed(watching)
        assert watching.seconds_until_due() is None


class TestWatchList:
    """Verify that an index of the watch list is due with no use."""

    def test_it_is_due_on_its_interval_for_ever(
        self, watching: Watching, clock: Clock
    ) -> None:
        watching.keep([TREE])
        for _ in range(100):
            assert watching.due() == [TREE]
            succeed(watching, interval=60)
            assert watching.seconds_until_due() == 60
            clock.now += 60

    def test_an_interval_of_0_is_due_only_when_asked(
        self, watching: Watching, clock: Clock
    ) -> None:
        watching.keep([TREE])
        watching.learn(TREE, interval=0)
        assert watching.due() == []
        watching.use(TREE)
        clock.now += 60
        assert watching.due() == []
        assert watching.seconds_until_due() is None
        watching.ask(TREE)
        assert watching.due() == [TREE]
        succeed(watching, interval=0)
        assert watching.seconds_until_due() is None

    def test_an_interval_of_0_gives_no_round_after_a_failure(
        self, watching: Watching
    ) -> None:
        watching.keep([TREE])
        watching.learn(TREE, interval=0)
        watching.ask(TREE)
        fail(watching)
        assert watching.seconds_until_due() is None

    def test_a_tree_that_leaves_the_list_is_due_only_in_use(
        self, watching: Watching
    ) -> None:
        watching.keep([TREE, OTHER])
        watching.use(OTHER)
        watching.keep([])
        assert watching.due() == [OTHER]


class TestLearn:
    """Verify what a plan of the indexes changes in the schedule."""

    def test_an_index_that_was_checked_waits_for_the_rest_of_its_interval(
        self, watching: Watching
    ) -> None:
        watching.keep([TREE])
        watching.learn(TREE, interval=30, age=12)
        assert watching.due() == []
        assert watching.seconds_until_due() == 18

    def test_an_age_from_the_wall_clock_counts_a_night_of_sleep(
        self, watching: Watching
    ) -> None:
        watching.use(TREE)
        succeed(watching)
        watching.learn(TREE, age=9 * 3600)
        watching.use(TREE)
        assert watching.due() == [TREE]

    def test_a_wall_clock_that_went_back_gives_an_age_of_0(
        self, watching: Watching
    ) -> None:
        watching.keep([TREE])
        watching.learn(TREE, interval=30, age=-30 * 24 * 3600)
        assert watching.seconds_until_due() == 30

    def test_a_negative_age_that_repeats_holds_no_round_back(
        self, watching: Watching, clock: Clock
    ) -> None:
        watching.keep([TREE])
        for _ in range(3):
            watching.learn(TREE, interval=30, age=-3600)
            clock.now += 10
        assert watching.due() == [TREE]

    def test_it_is_no_use(self, watching: Watching) -> None:
        watching.learn(TREE, interval=30, age=9 * 3600)
        assert watching.due() == []

    def test_it_ends_no_wait(self, watching: Watching) -> None:
        watching.use(TREE)
        fail(watching)
        watching.learn(TREE, interval=30, age=9 * 3600)
        assert watching.seconds_until_due() == WAITS[0]


class TestRequests:
    """Verify that each request gets a round that began after it."""

    def test_a_request_is_due_at_once(self, watching: Watching) -> None:
        watching.use(TREE)
        succeed(watching, interval=3600)
        number = watching.ask(TREE)
        assert watching.due() == [TREE]
        assert not watching.answered(TREE, number)
        assert watching.begin(TREE).number == number

    def test_a_request_in_a_round_gets_the_round_after_it(
        self, watching: Watching
    ) -> None:
        first = watching.ask(TREE)
        running = watching.begin(TREE)
        second = watching.ask(TREE)
        assert watching.due() == []
        assert watching.seconds_until_due() is None

        watching.succeeded(running, 30)
        assert watching.answered(TREE, first)
        assert not watching.answered(TREE, second)
        assert watching.due() == [TREE]

        succeed(watching)
        assert watching.answered(TREE, second)

    def test_many_requests_give_one_round_that_runs_and_one_that_waits(
        self, watching: Watching
    ) -> None:
        assert {watching.ask(TREE) for _ in range(5)} == {1}
        running = watching.begin(TREE)
        assert {watching.ask(TREE) for _ in range(5)} == {2}
        watching.succeeded(running, 30)
        succeed(watching)
        assert watching.answered(TREE, 1)
        assert watching.answered(TREE, 2)
        assert watching.due() == []

    def test_a_round_that_failed_answers_a_request(self, watching: Watching) -> None:
        number = watching.ask(TREE)
        fail(watching)
        assert watching.answered(TREE, number)

    def test_a_request_is_a_use(self, watching: Watching) -> None:
        watching.ask(TREE)
        succeed(watching)
        assert watching.seconds_until_due() == 30

    def test_one_round_does_what_any_request_wants(self, watching: Watching) -> None:
        watching.ask(TREE, create=False, reindex=True)
        watching.ask(TREE, create=True, reindex=False)
        begun = watching.begin(TREE)
        assert (begun.create, begun.reindex) == (True, True)
        watching.ask(TREE, create=False)
        watching.succeeded(begun, 30)
        begun = watching.begin(TREE)
        assert (begun.create, begun.reindex) == (False, False)

    def test_a_later_request_cancels_nothing(self, watching: Watching) -> None:
        watching.ask(TREE, reindex=True)
        watching.ask(TREE, create=False)
        begun = watching.begin(TREE)
        assert (begun.create, begun.reindex) == (True, True)

    def test_a_request_that_waits_keeps_its_work_with_no_other_round_to_come(
        self, watching: Watching
    ) -> None:
        watching.learn(TREE, interval=0)
        number = watching.ask(TREE, reindex=True)
        watching.end_use(TREE)
        assert not watching.answered(TREE, number)
        begun = watching.begin(TREE)
        assert (begun.create, begun.reindex) == (True, True)

    def test_a_use_alone_builds_no_index(self, watching: Watching) -> None:
        watching.use(TREE)
        assert not watching.begin(TREE).create

    def test_the_watch_list_builds_an_index(self, watching: Watching) -> None:
        watching.keep([TREE])
        assert watching.begin(TREE).create


class TestFailures:
    """Verify the waits after a failure, and what ends them."""

    def test_the_waits_grow_and_the_last_one_holds(
        self, watching: Watching, clock: Clock
    ) -> None:
        watching.keep([TREE])
        waits = []
        for _ in range(6):
            fail(watching)
            assert watching.due() == []
            seconds = watching.seconds_until_due()
            assert seconds is not None
            waits.append(seconds)
            clock.now += seconds
            assert watching.due() == [TREE]
        assert waits == [30, 60, 300, 1800, 1800, 1800]

    def test_a_success_ends_them(self, watching: Watching) -> None:
        watching.keep([TREE])
        fail(watching)
        fail(watching)
        succeed(watching, interval=5)
        assert watching.seconds_until_due() == 5
        fail(watching)
        assert watching.seconds_until_due() == 30

    def test_a_use_does_not_end_a_wait(self, watching: Watching, clock: Clock) -> None:
        watching.use(TREE)
        for _ in range(4):
            fail(watching)
        clock.now += 1000
        watching.use(TREE)
        assert watching.due() == []
        # The use ends before the wait, so the round needs another use.
        assert watching.seconds_until_due() is None
        clock.now += 700
        watching.use(TREE)
        assert watching.seconds_until_due() == 100

    def test_a_request_ends_a_wait(self, watching: Watching) -> None:
        watching.keep([TREE])
        for _ in range(4):
            fail(watching)
        watching.ask(TREE)
        assert watching.due() == [TREE]
        fail(watching)
        assert watching.seconds_until_due() == 30

    def test_a_rest_is_as_long_as_the_caller_says_until_a_request(
        self, watching: Watching
    ) -> None:
        watching.keep([TREE])
        watching.failed(watching.begin(TREE), PARKED_SECONDS)
        watching.use(TREE)
        watching.learn(TREE, interval=1.0, age=100.0)
        assert watching.seconds_until_due() == 6 * 3600
        watching.ask(TREE)
        assert watching.due() == [TREE]
        fail(watching)
        assert watching.seconds_until_due() == 30

    def test_a_request_in_a_round_that_fails_is_due_at_once(
        self, watching: Watching
    ) -> None:
        watching.use(TREE)
        running = watching.begin(TREE)
        watching.ask(TREE)
        watching.failed(running)
        assert watching.due() == [TREE]


class TestTheRoundAfterAFailure:
    """Verify that a retry does the work that failed, and for how long."""

    def test_it_does_what_the_request_asked(
        self, watching: Watching, clock: Clock
    ) -> None:
        watching.ask(TREE, reindex=True)
        for _ in range(3):
            begun = watching.begin(TREE)
            assert (begun.create, begun.reindex) == (True, True)
            watching.failed(begun)
            clock.now += watching.seconds_until_due() or 0
        succeed(watching)
        begun = watching.begin(TREE)
        assert (begun.create, begun.reindex) == (False, False)

    def test_it_waits_as_after_each_failure(self, watching: Watching) -> None:
        watching.ask(TREE)
        fail(watching)
        assert watching.due() == []
        assert watching.seconds_until_due() == WAITS[0]

    @pytest.mark.parametrize("wanted", [True, False])
    def test_it_joins_a_request_that_came_during_the_round(
        self, watching: Watching, wanted: bool
    ) -> None:
        watching.ask(TREE, create=wanted, reindex=wanted)
        running = watching.begin(TREE)
        watching.ask(TREE, create=not wanted, reindex=not wanted)
        watching.failed(running)
        begun = watching.begin(TREE)
        assert (begun.create, begun.reindex) == (True, True)

    def test_a_use_in_time_keeps_the_work_through_a_long_wait(
        self, watching: Watching, clock: Clock
    ) -> None:
        watching.ask(TREE)
        for _ in range(4):
            fail(watching)
        for _ in range(4):
            clock.now += IN_USE_SECONDS - 1
            watching.use(TREE)
        assert watching.due() == [TREE]
        assert watching.begin(TREE).create

    def test_a_use_after_a_pause_does_not_bring_the_work_back(
        self, watching: Watching, clock: Clock
    ) -> None:
        watching.ask(TREE, reindex=True)
        fail(watching)
        clock.now += IN_USE_SECONDS
        watching.use(TREE)
        begun = watching.begin(TREE)
        assert (begun.create, begun.reindex) == (False, False)

    def test_the_end_of_a_use_ends_the_work(
        self, watching: Watching, clock: Clock
    ) -> None:
        watching.ask(TREE)
        fail(watching)
        clock.now += WAITS[0]
        assert watching.due() == [TREE]
        # The use ends after the loop read what is due.
        watching.end_use(TREE)
        assert not watching.begin(TREE).create

    def test_an_interval_of_0_keeps_no_work_for_the_next_request(
        self, watching: Watching
    ) -> None:
        watching.keep([TREE])
        watching.learn(TREE, interval=0)
        watching.ask(TREE, reindex=True)
        fail(watching)
        watching.ask(TREE)
        assert not watching.begin(TREE).reindex

    def test_a_tree_that_left_the_watch_list_is_not_built(
        self, watching: Watching
    ) -> None:
        watching.keep([TREE])
        watching.use(TREE)
        fail(watching)
        watching.keep([])
        assert not watching.begin(TREE).create


class TestALateReport:
    """Verify that a round ends once, also when its worker reports again."""

    @pytest.mark.parametrize("late", ["succeeded", "failed"])
    def test_it_does_not_block_the_tree(
        self, watching: Watching, clock: Clock, late: str
    ) -> None:
        watching.keep([TREE])
        old = watching.begin(TREE)
        watching.failed(old)
        succeed(watching)
        self.report(watching, late, old)
        assert watching.seconds_until_due() == 30
        clock.now += 30
        assert watching.begin(TREE).number == 3

    @pytest.mark.parametrize("late", ["succeeded", "failed"])
    def test_it_does_not_end_the_round_that_runs(
        self, watching: Watching, late: str
    ) -> None:
        watching.keep([TREE])
        old = watching.begin(TREE)
        watching.failed(old)
        running = watching.begin(TREE)
        self.report(watching, late, old)
        assert watching.due() == []
        assert not watching.answered(TREE, running.number)
        watching.failed(running)
        assert watching.seconds_until_due() == WAITS[1]

    @pytest.mark.parametrize("late", ["succeeded", "failed"])
    def test_a_second_report_of_the_last_round_changes_nothing(
        self, watching: Watching, late: str
    ) -> None:
        watching.keep([TREE])
        last = watching.begin(TREE)
        watching.failed(last)
        self.report(watching, late, last)
        assert watching.seconds_until_due() == WAITS[0]

    @staticmethod
    def report(watching: Watching, late: str, old: Round) -> None:
        """Report the end of *old* once more, as *late* says."""
        if late == "succeeded":
            watching.succeeded(old, 3600)
        else:
            watching.failed(old)


class TestSeveralTrees:
    """Verify that the trees do not stand in the way of each other."""

    def test_the_tree_that_waits_longest_is_first(
        self, watching: Watching, clock: Clock
    ) -> None:
        watching.keep([TREE, OTHER])
        watching.learn(TREE, interval=30, age=40)
        watching.learn(OTHER, interval=30, age=50)
        assert watching.due() == [OTHER, TREE]
        succeed(watching, OTHER)
        assert watching.due() == [TREE]
        clock.now += 100
        assert watching.due() == [TREE, OTHER]

    def test_a_second_request_keeps_the_place_of_the_first(
        self, watching: Watching, clock: Clock
    ) -> None:
        watching.ask(TREE)
        clock.now += 1
        watching.ask(OTHER)
        clock.now += 1
        watching.ask(TREE)
        assert watching.due() == [TREE, OTHER]

    def test_a_round_of_one_tree_leaves_the_other_due(self, watching: Watching) -> None:
        watching.keep([TREE, OTHER])
        watching.begin(TREE)
        assert watching.due() == [OTHER]

    def test_a_second_round_of_a_tree_that_runs_is_refused(
        self, watching: Watching
    ) -> None:
        watching.begin(TREE)
        with pytest.raises(ValueError, match="runs now"):
            watching.begin(TREE)


class TestAnIndexThatAnotherProgramHolds:
    """Verify that a round that passed it by is still owed."""

    def test_the_round_comes_again_soon_also_with_no_interval(
        self, watching: Watching, clock: Clock
    ) -> None:
        watching.ask(TREE, reindex=True)
        succeed(watching, interval=0)
        watching.ask(TREE, reindex=True)
        watching.passed(watching.begin(TREE), 4)
        assert watching.due() == []
        assert watching.seconds_until_due() == 4
        clock.now += 4
        again = watching.begin(TREE)
        assert (again.create, again.reindex) == (True, True)

    def test_it_is_no_failure(self, watching: Watching, clock: Clock) -> None:
        watching.keep([TREE])
        watching.passed(watching.begin(TREE), 4)
        clock.now += 4
        fail(watching)
        assert watching.seconds_until_due() == WAITS[0]

    def test_a_request_does_not_wait_for_that_time(
        self, watching: Watching, clock: Clock
    ) -> None:
        watching.keep([TREE])
        watching.passed(watching.begin(TREE), 4)
        watching.ask(TREE)
        assert watching.due() == [TREE]

    def test_a_request_during_the_round_is_due_at_once(
        self, watching: Watching
    ) -> None:
        watching.keep([TREE])
        begun = watching.begin(TREE)
        watching.ask(TREE)
        watching.passed(begun, 4)
        assert watching.due() == [TREE]

    def test_a_late_report_changes_nothing(self, watching: Watching) -> None:
        watching.keep([TREE])
        begun = watching.begin(TREE)
        watching.succeeded(begun, 30)
        watching.passed(begun, 4)
        assert watching.seconds_until_due() == 30

    def test_it_is_owed_after_the_use_of_its_index_ends(
        self, watching: Watching, clock: Clock
    ) -> None:
        """A round that stopped for others can wait in the long queue for hours."""
        watching.ask(TREE)
        watching.passed(watching.begin(TREE), 0)
        clock.now += 10 * IN_USE_SECONDS
        assert watching.due() == [TREE]
        assert watching.begin(TREE).create

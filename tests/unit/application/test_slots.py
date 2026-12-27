"""Test which work gets a slot, and which work must stop for it."""

from pathlib import Path

import pytest

from ish.application.slots import (
    LONG_SECONDS,
    SECOND_SECONDS,
    STEP_SECONDS,
    Slots,
    Work,
)

ONE, TWO, THREE, FOUR = (Path(name) for name in ("/one", "/two", "/three", "/four"))


class Clocked:
    """Two slots on a clock that the test moves."""

    def __init__(self) -> None:
        self.now = 100.0
        self.slots = Slots(2, lambda: self.now)

    def start(self, *rounds: Path, plans: tuple[Path, ...] = ()) -> Work | None:
        self.slots.make_room(plans, rounds)
        return self.slots.next(plans, rounds)

    def both_busy(self) -> tuple[Work, Work]:
        """Fill the slots with a round of ONE and then one of TWO."""
        first = self.start(ONE)
        self.now += SECOND_SECONDS
        second = self.start(TWO)
        assert first is not None and second is not None
        return first, second

    def one_in_the_queue(self) -> Work:
        """Stop a round of TWO for THREE. Return the round of ONE, which goes on."""
        first, second = self.both_busy()
        self.now += LONG_SECONDS
        self.start(THREE)
        self.slots.end(second, stopped=True)
        return first


@pytest.fixture()
def clocked() -> Clocked:
    return Clocked()


class TestTheSecondSlot:
    def test_it_takes_work_after_ten_seconds_and_there_is_no_third(
        self, clocked: Clocked
    ) -> None:
        assert clocked.start(ONE) is not None
        clocked.now += SECOND_SECONDS - 1
        assert clocked.start(TWO) is None
        clocked.now += 1
        second = clocked.start(TWO)
        assert second is not None and second.tree == TWO
        clocked.now += 1e6
        assert clocked.start(THREE) is None

    def test_it_takes_nothing_when_nothing_is_due(self, clocked: Clocked) -> None:
        clocked.start(ONE)
        clocked.now += SECOND_SECONDS
        assert clocked.start() is None

    def test_a_plan_comes_before_each_round(self, clocked: Clocked) -> None:
        work = clocked.start(ONE, plans=(TWO,))
        assert work is not None
        assert (work.tree, work.is_plan) == (TWO, True)


class TestTheYounger:
    def test_it_is_asked_once_it_runs_for_a_minute_and_work_waits(
        self, clocked: Clocked
    ) -> None:
        first, second = clocked.both_busy()
        clocked.now += LONG_SECONDS - 1
        clocked.start(THREE)
        assert not clocked.slots.must_stop(second, at_step=True)
        clocked.now += 1
        clocked.start()
        assert not clocked.slots.must_stop(second, at_step=True)
        clocked.start(THREE)
        assert clocked.slots.must_stop(second, at_step=True)
        assert not clocked.slots.must_stop(second)
        assert not clocked.slots.must_stop(first, at_step=True)

    def test_a_plan_that_waits_asks_too(self, clocked: Clocked) -> None:
        _first, second = clocked.both_busy()
        clocked.now += LONG_SECONDS
        clocked.start(plans=(THREE,))
        assert clocked.slots.must_stop(second, at_step=True)

    def test_with_no_step_it_stops_all_the_same(self, clocked: Clocked) -> None:
        """A dead disk held the slot, and the other trees with it."""
        _first, second = clocked.both_busy()
        clocked.now += LONG_SECONDS
        clocked.start(THREE)
        clocked.now += STEP_SECONDS - 1
        clocked.start(THREE)
        assert not clocked.slots.must_stop(second)
        clocked.now += 1
        assert clocked.slots.must_stop(second)


class TestTheLongQueue:
    def test_the_round_that_stopped_waits_for_the_other_long_one(
        self, clocked: Clocked
    ) -> None:
        first = clocked.one_in_the_queue()
        assert clocked.start(TWO) is None
        clocked.slots.end(first, stopped=False)
        again = clocked.start(TWO, THREE)
        assert again is not None and again.tree == TWO

    def test_the_slot_it_left_is_free_for_short_work(self, clocked: Clocked) -> None:
        clocked.one_in_the_queue()
        short = clocked.start(TWO, THREE)
        assert short is not None and short.tree == THREE
        clocked.slots.end(short, stopped=False)
        plan = clocked.start(TWO, plans=(TWO,))
        assert plan is not None and plan.is_plan

    def test_it_makes_no_other_round_stop(self, clocked: Clocked) -> None:
        clocked.one_in_the_queue()
        short = clocked.start(TWO, THREE)
        assert short is not None
        clocked.now += LONG_SECONDS
        clocked.start(TWO)
        assert short.asked is None

    def test_it_runs_to_its_end_while_the_other_slot_makes_room(
        self, clocked: Clocked
    ) -> None:
        first = clocked.one_in_the_queue()
        clocked.slots.end(first, stopped=False)
        long = clocked.start(TWO)
        assert long is not None
        clocked.now += SECOND_SECONDS
        other = clocked.start(THREE)
        assert other is not None
        clocked.now += LONG_SECONDS
        clocked.start(FOUR)
        assert (long.asked, other.asked) == (None, clocked.now)
        clocked.slots.end(other, stopped=True)
        clocked.now += 1e6
        # THREE waits in the queue now, and FOUR takes the slot.
        four = clocked.start(THREE, FOUR)
        assert four is not None and four.tree == FOUR
        clocked.now += LONG_SECONDS
        clocked.start(ONE)
        assert long.asked is None

    def test_after_its_end_the_next_round_of_the_index_is_a_short_one(
        self, clocked: Clocked
    ) -> None:
        first = clocked.one_in_the_queue()
        clocked.slots.end(first, stopped=False)
        long = clocked.start(TWO)
        assert long is not None
        clocked.slots.end(long, stopped=False)
        _first, second = clocked.both_busy()
        clocked.now += LONG_SECONDS
        clocked.start(THREE)
        assert clocked.slots.must_stop(second, at_step=True)

    def test_a_plan_of_a_path_whose_index_is_in_it_can_stop(
        self, clocked: Clocked
    ) -> None:
        """The path and its index have one name."""
        clocked.one_in_the_queue()
        plan = clocked.start(plans=(TWO,))
        assert plan is not None
        clocked.now += LONG_SECONDS
        clocked.start(THREE)
        assert clocked.slots.must_stop(plan, at_step=True)
        clocked.slots.end(plan, stopped=True)
        assert clocked.slots.ahead([TWO, THREE]) == {
            THREE: (ONE,),
            TWO: (ONE, THREE),
        }

    def test_a_slow_plan_holds_no_long_round_back(self, clocked: Clocked) -> None:
        first = clocked.one_in_the_queue()
        clocked.slots.end(first, stopped=False)
        assert clocked.start(plans=(FOUR,)) is not None
        clocked.now += LONG_SECONDS
        long = clocked.start(TWO)
        assert long is not None and long.tree == TWO

    def test_the_line_says_what_comes_next(self, clocked: Clocked) -> None:
        """The board said that the long round waits for the short one."""
        first = clocked.one_in_the_queue()
        assert clocked.slots.ahead([TWO, THREE]) == {THREE: (ONE,), TWO: (ONE, THREE)}
        clocked.slots.end(first, stopped=False)
        assert clocked.slots.ahead([THREE, TWO]) == {TWO: (), THREE: (TWO,)}
        long = clocked.start(THREE, TWO)
        assert long is not None and long.tree == TWO


class TestTwoIndexesThatShareTheirVectors:
    """Each of the two embedded the texts that the other one embedded."""

    @pytest.fixture()
    def shared(self) -> Clocked:
        """Let ONE and TWO share their vectors."""
        clocked = Clocked()
        pair = {ONE, TWO}
        clocked.slots = Slots(2, lambda: clocked.now, lambda *two: set(two) == pair)
        return clocked

    def test_the_second_waits_and_other_work_takes_the_slot(
        self, shared: Clocked
    ) -> None:
        first = shared.start(ONE)
        assert first is not None
        shared.now += SECOND_SECONDS
        assert shared.start(TWO) is None
        assert shared.slots.ahead([TWO, THREE]) == {THREE: (ONE,), TWO: (ONE, THREE)}
        other = shared.start(TWO, THREE)
        assert other is not None and other.tree == THREE
        shared.slots.end(first, stopped=False)
        shared.now += SECOND_SECONDS
        second = shared.start(TWO)
        assert second is not None and second.tree == TWO

    def test_it_makes_no_round_stop_because_the_slot_would_not_help_it(
        self, shared: Clocked
    ) -> None:
        shared.start(ONE)
        shared.now += SECOND_SECONDS
        other = shared.start(THREE)
        assert other is not None
        shared.now += LONG_SECONDS
        shared.start(TWO)
        assert other.asked is None
        shared.start(TWO, FOUR)
        assert other.asked is not None

    def test_a_long_one_waits_too_and_the_next_long_one_does_not(
        self, shared: Clocked
    ) -> None:
        """ONE stopped, and then a round of TWO began."""
        first = shared.start(ONE)
        assert first is not None
        shared.slots.end(first, stopped=True)
        assert shared.start(TWO) is not None
        shared.now += SECOND_SECONDS
        assert shared.start(ONE) is None
        third = shared.start(ONE, THREE)
        assert third is not None
        shared.slots.end(third, stopped=True)
        long = shared.start(ONE, THREE)
        assert long is not None and long.tree == THREE

    def test_it_makes_the_round_that_holds_its_vectors_stop(
        self, shared: Clocked
    ) -> None:
        """A worktree waited for the first index of the main checkout for hours."""
        first = shared.start(ONE)
        assert first is not None
        shared.now += LONG_SECONDS - 1
        assert shared.start(TWO) is None and first.asked is None
        shared.now += 1
        # The other slot is free, and does not help.
        assert shared.start(TWO) is None
        assert shared.slots.must_stop(first, at_step=True)
        shared.slots.end(first, stopped=True)
        second = shared.start(TWO, ONE)
        assert second is not None and second.tree == TWO
        # The first one went to the long queue, and takes the same turn.
        shared.now += LONG_SECONDS
        assert shared.start(ONE) is None
        assert shared.slots.must_stop(second, at_step=True)
        shared.slots.end(second, stopped=True)
        long = shared.start(ONE, TWO)
        assert long is not None and long.tree == ONE
        shared.now += 1e6
        assert shared.start(TWO) is None and long.asked is None

    def test_a_plan_of_the_same_name_holds_no_round(self, shared: Clocked) -> None:
        assert shared.start(plans=(ONE,)) is not None
        shared.now += SECOND_SECONDS
        assert shared.start(TWO) is not None


class TestTwoCheckoutsOfSeveralIndexes:
    """The rounds of one checkout overlapped, and the other one got none."""

    MAIN = tuple(Path(f"/main/{name}") for name in "abc")
    COPY = tuple(Path(f"/copy/{name}") for name in "abc")

    @pytest.fixture()
    def both(self) -> Clocked:
        """Let each index of one checkout share its vectors with the other one."""
        clocked = Clocked()

        def shares(one: Path, other: Path) -> bool:
            return THREE not in (one, other) and one.parent != other.parent

        clocked.slots = Slots(2, lambda: clocked.now, shares)
        return clocked

    def test_a_round_passes_none_of_the_other_checkout_that_is_due_before_it(
        self, both: Clocked
    ) -> None:
        (a, b, c), (copy, _b, _c) = self.MAIN, self.COPY
        first = both.start(a)
        both.now += SECOND_SECONDS
        second = both.start(b)
        assert first is not None and second is not None
        both.slots.end(first, stopped=False)
        both.now += SECOND_SECONDS
        assert both.start(copy, c, a) is None
        assert both.slots.ahead([copy, c]) == {copy: (b,), c: (b, copy)}
        # A tree that shares nothing waits for neither.
        other = both.start(copy, c, THREE)
        assert other is not None and other.tree == THREE
        both.slots.end(other, stopped=False)
        both.slots.end(second, stopped=False)
        turn = both.start(copy, c, a)
        assert turn is not None and turn.tree == copy
        both.slots.end(turn, stopped=False)
        turn = both.start(c, a, copy)
        assert turn is not None and turn.tree == c

    def test_both_rounds_that_hold_its_vectors_stop_the_younger_one_first(
        self, both: Clocked
    ) -> None:
        (a, b, _c), (copy, _d, _e) = self.MAIN, self.COPY
        first = both.start(a)
        both.now += SECOND_SECONDS
        second = both.start(b)
        assert first is not None and second is not None
        both.now += LONG_SECONDS
        both.start(copy)
        assert (first.asked, second.asked) == (None, both.now)
        both.slots.end(second, stopped=True)
        both.start(copy, b)
        assert first.asked == both.now
        both.slots.end(first, stopped=True)
        # It is due before the two, so it goes before the long queue.
        turn = both.start(copy, b, a)
        assert turn is not None and turn.tree == copy

    def test_the_small_ones_pass_one_that_waits_for_the_long_queue(
        self, both: Clocked
    ) -> None:
        """A first index of hours must not hold a save in another folder."""
        (a, b, _c), (copy, _d, _e) = self.MAIN, self.COPY
        first = both.start(a)
        assert first is not None
        both.slots.end(first, stopped=True)
        long = both.start(a)
        assert long is not None and long.tree == a
        both.now += LONG_SECONDS
        small = both.start(copy, b)
        assert small is not None and small.tree == b
        both.now += LONG_SECONDS
        both.start(copy)
        assert (long.asked, small.asked) == (None, None)

    def test_a_round_of_the_long_queue_takes_its_turn_too(self, both: Clocked) -> None:
        """The rounds of the other checkout overlapped, and it never ended."""
        (a, _b, _c), (copy, two, _e) = self.MAIN, self.COPY
        first = both.start(a)
        assert first is not None
        both.slots.end(first, stopped=True)
        other = both.start(copy)
        assert other is not None
        both.now += SECOND_SECONDS
        assert both.start(a, two) is None
        both.slots.end(other, stopped=False)
        long = both.start(a, two)
        assert long is not None and long.tree == a

    def test_one_that_waits_for_another_long_round_holds_no_other(
        self, both: Clocked
    ) -> None:
        """It cannot start, so a round of the other checkout goes first."""
        (a, _b, _c), (copy, two, _e) = self.MAIN, self.COPY
        first = both.start(a)
        assert first is not None
        both.slots.end(first, stopped=True)
        hours = both.start(THREE)
        assert hours is not None
        both.now += LONG_SECONDS
        other = both.start(a, copy)
        assert other is not None and other.tree == copy
        both.now += LONG_SECONDS
        both.start(a)
        assert (hours.asked, other.asked) == (None, None)
        both.slots.end(other, stopped=False)
        again = both.start(a, two)
        assert again is not None and again.tree == two


def test_one_slot_and_no_work_that_can_stop() -> None:
    now = [0.0]
    slots = Slots(1, lambda: now[0])
    first = slots.next((), [ONE])
    assert first is not None
    now[0] = LONG_SECONDS
    slots.make_room((), [TWO])
    slots.end(first, stopped=True)
    long = slots.next((), [ONE])
    assert long is not None
    now[0] += LONG_SECONDS
    slots.make_room((), [TWO])
    assert long.asked is None


@pytest.mark.parametrize(
    ("paths", "trees", "goes_on"),
    [((ONE,), (TWO,), [True, True]), ((TWO,), (ONE,), [False, False])],
)
def test_work_that_nothing_needs_stops(
    clocked: Clocked, paths: tuple[Path], trees: tuple[Path], goes_on: list[bool]
) -> None:
    """A plan is for a path, and a round is for the index of a tree."""
    plan = clocked.start(plans=(ONE,))
    clocked.now += SECOND_SECONDS
    work = clocked.start(TWO)
    assert plan is not None and work is not None
    clocked.slots.keep(paths, trees)
    assert [not clocked.slots.must_stop(one) for one in (plan, work)] == goes_on

"""Test when the daemon ends by itself, and why.

The indexer and the clocks are those of ``test_keeping``.
"""

from collections.abc import Callable
from pathlib import Path

import pytest

from ish.application.ending import FAILED_SECONDS, IDLE_SECONDS, Ending
from ish.application.keeping import LIST_SECONDS
from ish.application.ports.daemon import StopReason
from ish.application.ports.indexer import Owner, Plan, StepCallback
from ish.application.progress import HELD, LEFT, Progress
from ish.application.watching import IN_USE_SECONDS, WAITS
from tests.unit.application.test_keeping import ONE, TWO, WALL, Kept, plan

ANY = Path("/p/any")


def ends(kept: Kept, seconds: float) -> StopReason | None:
    """Move the clocks, and run the loop until it waits. Return why it ended."""
    kept.now += seconds
    kept.wall += seconds

    def wait(_seconds: float) -> None:
        raise KeyboardInterrupt

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(kept.keeping._wake, "wait", wait)
        try:
            return kept.keeping.run()
        except KeyboardInterrupt:
            return None


class Slow:
    """Start work that goes on until ``finish()``."""

    def __init__(self) -> None:
        self.works: list[Callable[[], None]] = []

    def __call__(self, work: Callable[[], None]) -> Callable[[], None]:
        self.works.append(work)
        return lambda: None

    def finish(self) -> None:
        self.works.pop(0)()


@pytest.fixture()
def kept() -> Kept:
    made = Kept()
    made.indexer.plans[ANY] = Plan(ANY, (Owner(ANY, None, 30.0, WALL),), interval=30.0)
    return made


class TestNobodyUsesIt:
    def test_it_ends_an_hour_after_its_start(self, kept: Kept) -> None:
        assert ends(kept, IDLE_SECONDS - 1) is None
        assert ends(kept, 1) is StopReason.IDLE

    @pytest.mark.parametrize("call", ["use", "end_use", "refresh"])
    def test_a_call_that_names_a_tree_is_a_use(self, kept: Kept, call: str) -> None:
        kept.now += IDLE_SECONDS - 1
        getattr(kept.keeping, call)([ANY])
        assert ends(kept, 1) is None
        assert ends(kept, IDLE_SECONDS - 1) is None
        assert ends(kept, 1) is StopReason.IDLE

    def test_a_call_with_no_tree_is_no_use(self, kept: Kept) -> None:
        kept.now += IDLE_SECONDS
        kept.keeping.use([])
        kept.keeping.end_use([])
        kept.keeping.refresh([])
        kept.keeping.states([ANY])
        assert ends(kept, 0) is StopReason.IDLE

    def test_the_rounds_after_a_use_are_no_use(self, kept: Kept) -> None:
        kept.keeping.use([ANY])
        assert ends(kept, 0) is None
        assert ends(kept, IN_USE_SECONDS - 1) is None
        assert kept.indexer.visited == [ANY]
        assert ends(kept, IDLE_SECONDS - IN_USE_SECONDS + 1) is StopReason.IDLE

    def test_a_path_of_the_list_keeps_it_for_ever(self, kept: Kept) -> None:
        assert ends(kept, IDLE_SECONDS - LIST_SECONDS) is None
        kept.lists(plan(ONE))
        for _hour in range(3):
            assert ends(kept, IDLE_SECONDS) is None
        # The hour begins when the last path leaves.
        kept.lists()
        assert ends(kept, LIST_SECONDS) is None
        assert ends(kept, IDLE_SECONDS - LIST_SECONDS) is StopReason.IDLE

    def test_work_that_runs_holds_the_end_back(self) -> None:
        start = Slow()
        kept = Kept(start=start)
        kept.indexer.plans[ANY] = plan(ANY)
        kept.keeping.use([ANY])
        assert ends(kept, 0) is None
        assert ends(kept, 2 * IDLE_SECONDS) is None
        start.finish()
        assert ends(kept, 0) is StopReason.IDLE

    def test_a_caller_that_waits_needs_it_until_the_answer(self) -> None:
        start = Slow()
        kept = Kept(start=start)
        kept.indexer.plans[ANY] = plan(ANY)
        request = kept.keeping.refresh([ANY])
        assert ends(kept, 0) is None
        start.finish()
        assert ends(kept, IDLE_SECONDS) is None
        assert ends(kept, 2 * IDLE_SECONDS) is None
        start.finish()
        # The answer still has to reach the caller.
        assert ends(kept, 0) is None
        assert request.waiting == []
        assert ends(kept, IDLE_SECONDS) is StopReason.IDLE

    def test_a_call_that_arrives_at_the_end_is_taken(self, kept: Kept) -> None:
        turn = kept.keeping.turn

        def late() -> bool:
            started = turn()
            if kept.now == came_at:
                kept.keeping.use([ANY])
            return started

        came_at = kept.now + IDLE_SECONDS
        kept.keeping.turn = late
        assert ends(kept, IDLE_SECONDS) is None

    def test_a_path_that_somebody_just_added_keeps_it(self, kept: Kept) -> None:
        """``ish watch`` says that the daemon reads the list again."""
        assert ends(kept, IDLE_SECONDS - 1) is None
        kept.lists(plan(ONE))
        assert ends(kept, 1) is None
        assert ends(kept, 0) is None
        assert kept.indexer.visited == [ONE]
        assert ends(kept, IDLE_SECONDS) is None

    def test_a_call_that_arrives_in_the_last_read_is_taken(self, kept: Kept) -> None:
        assert ends(kept, IDLE_SECONDS - 1) is None

        def trees() -> list[Path]:
            kept.keeping.use([ANY])
            return []

        kept.watch_list.trees = trees
        assert ends(kept, 1) is None

    def test_a_list_that_does_not_read_holds_no_end_back(self, kept: Kept) -> None:
        assert ends(kept, IDLE_SECONDS - 1) is None
        kept.watch_list.error = OSError("no such disk")
        assert ends(kept, 1) is StopReason.IDLE


class TestAllWorkFails:
    @pytest.fixture()
    def of_host(self) -> Kept:
        kept = Kept(ending=Ending(of_host=True))
        kept.raises(ONE, OSError("no network"))
        kept.keep(plan(ONE))
        return kept

    def test_ten_minutes_of_failures_end_it(self, of_host: Kept) -> None:
        assert ends(of_host, 0) is None
        assert ends(of_host, FAILED_SECONDS - 1) is None
        assert len(of_host.indexer.jobs) == 2
        assert ends(of_host, 1) is StopReason.FAILED

    def test_a_person_and_the_service_keep_it(self) -> None:
        kept = Kept()
        kept.raises(ONE, OSError("no network"))
        kept.keep(plan(ONE))
        for _hour in range(5):
            assert ends(kept, IDLE_SECONDS) is None

    def test_a_success_begins_the_time_again(self, of_host: Kept) -> None:
        assert ends(of_host, 0) is None
        of_host.indexer.refreshes.clear()
        assert ends(of_host, WAITS[0]) is None
        of_host.raises(ONE, OSError("no network"))
        # One failure long after the last success ends nothing.
        assert ends(of_host, 2 * FAILED_SECONDS) is None
        assert ends(of_host, FAILED_SECONDS - 1) is None
        assert ends(of_host, 1) is StopReason.FAILED

    def test_a_plan_that_fails_counts(self) -> None:
        kept = Kept(ending=Ending(of_host=True))
        kept.indexer.plans |= {ONE: OSError("no child"), ANY: OSError("no child")}
        kept.keeping.use([ANY])
        assert ends(kept, 0) is None
        assert ends(kept, FAILED_SECONDS) is StopReason.FAILED
        kept = Kept(ending=Ending(of_host=True))
        kept.indexer.plans[ONE] = OSError("no child")
        kept.keeping.keep([ONE])
        kept.watch_list.paths = [ONE]
        assert ends(kept, 0) is None
        assert ends(kept, FAILED_SECONDS) is StopReason.FAILED

    @pytest.mark.parametrize("stage", [HELD, LEFT])
    def test_an_index_that_another_program_writes_is_no_failure(
        self, stage: str
    ) -> None:
        kept = Kept(ending=Ending(of_host=True))
        kept.leaves(ONE, Progress(stage, left={ONE: "Leave it."}))
        kept.keep(plan(ONE))
        assert ends(kept, 0) is None
        late = ends(kept, FAILED_SECONDS)
        assert late is (None if stage == HELD else StopReason.FAILED)

    def test_work_with_no_end_yet_is_no_failure(self) -> None:
        start = Slow()
        kept = Kept(slots=2, ending=Ending(of_host=True), start=start)
        kept.raises(ONE, OSError("no network"))
        kept.keep(plan(ONE), plan(TWO))
        for _plan in range(2):
            assert ends(kept, 0) is None
            start.finish()
        # ONE fails, and TWO has a first index of hours.
        assert ends(kept, 0) is None
        start.finish()
        assert ends(kept, 0) is None
        assert len(start.works) == 1
        kept.indexer.refreshes[ONE] = lambda _step: None
        assert ends(kept, FAILED_SECONDS) is None
        start.finish()
        assert ends(kept, 0) is None


class TestAnotherDaemonMustDoTheWork:
    def kept(self) -> Kept:
        self.reason: StopReason | None = None
        self.looks = 0

        def changed() -> StopReason | None:
            self.looks += 1
            return self.reason

        return Kept(ending=Ending(changed))

    def test_it_looks_before_each_job_and_starts_none(self) -> None:
        kept = self.kept()
        kept.keep(plan(ONE))
        assert ends(kept, 0) is None
        # One plan and one round.
        assert (self.looks, kept.indexer.visited) == (2, [ONE])
        self.reason = StopReason.UPDATE
        kept.keeping.ask(ONE)
        assert ends(kept, 1) is StopReason.UPDATE
        assert (self.looks, kept.indexer.visited) == (3, [ONE])
        assert len(kept.indexer.asked) == 1

    def test_it_looks_with_nothing_due_as_often_as_at_the_list(self) -> None:
        kept = self.kept()
        for _second in range(int(LIST_SECONDS) - 1):
            assert ends(kept, 1) is None
        assert self.looks == 0
        self.reason = StopReason.MOVED
        assert ends(kept, 1) is StopReason.MOVED
        assert self.looks == 1

    def test_an_update_just_before_the_idle_end_is_an_update(self) -> None:
        """A service starts again after an update, and stays stopped after idle."""
        kept = self.kept()
        assert ends(kept, IDLE_SECONDS - 1) is None
        self.reason = StopReason.UPDATE
        assert ends(kept, 1) is StopReason.UPDATE

    def test_it_looks_while_a_long_round_runs(self) -> None:
        kept = self.kept()
        looks: list[StopReason | None] = []

        def long(_step: StepCallback) -> None:
            self.reason = StopReason.UPDATE
            kept.now += LIST_SECONDS
            kept.keeping._read_list()
            looks.append(kept.keeping._reason)

        kept.indexer.refreshes[ONE] = long
        kept.keep(plan(ONE))
        assert ends(kept, 0) is StopReason.UPDATE
        assert looks == [StopReason.UPDATE]

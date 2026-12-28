"""Test how a program follows a refresh that the daemon runs, on a fake daemon."""

from collections.abc import Sequence
from pathlib import Path

import pytest

from ish.application.following import GOES_ON, doing, refreshed, used
from ish.application.ports.daemon import (
    DaemonState,
    Phase,
    Problem,
    ProblemKind,
    StateCallback,
    StopReason,
    TreeState,
)
from ish.application.progress import EMBED, QUEUED, REFRESH, WAIT, Progress

ONE, TWO = Path("/t/one"), Path("/t/two")
HELD = Problem(ProblemKind.LOCK, {"said": "Another ish refreshes it."})
BROKEN = Problem(ProblemKind.CONFIG, {"said": "The config is wrong."})


class FakeDaemon:
    """Give the states of one turn for each ``index`` call."""

    old_service = None

    def __init__(self, *turns: list[TreeState]) -> None:
        self.turns = list(turns)
        self.asked: list[tuple[list[Path], bool]] = []
        # Whether each call so far may build an index.
        self.built = True
        # What it says of a tree, in place of an idle state.
        self.says: dict[Path, TreeState] = {}
        self.watched: list[list[Path]] = []

    def index(
        self,
        trees: Sequence[Path],
        *,
        create: bool = True,
        reindex: bool = False,
        wait: bool = True,
        on_state: StateCallback | None = None,
    ) -> list[TreeState]:
        assert wait and on_state is not None
        self.built = self.built and create
        self.asked.append((list(trees), reindex))
        states = self.turns.pop(0)
        for state in states:
            on_state(state)
        return [s for s in states if s.checked is not None or s.problem is not None]

    def watch(
        self, trees: Sequence[Path], on_state: StateCallback | None = None
    ) -> list[TreeState]:
        self.watched.append(list(trees))
        return self._said_of(trees)

    def _said_of(self, trees: Sequence[Path]) -> list[TreeState]:
        return [self.says.get(tree, TreeState(tree)) for tree in trees]

    def unwatch(self, trees: Sequence[Path]) -> None:
        raise NotImplementedError

    def status(self, trees: Sequence[Path] | None = None) -> DaemonState:
        said, here = tuple(self._said_of(trees or [])), Path("/ish")
        return DaemonState("1", 42, here, 0.0, "person", here, None, said)

    def stop(self, reason: StopReason) -> None:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError


def done(tree: Path) -> TreeState:
    return TreeState(tree, checked=1.0)


def not_done(tree: Path, problem: Problem) -> TreeState:
    return TreeState(tree, problem=problem)


def test_each_state_is_a_step_of_the_progress_line() -> None:
    daemon = FakeDaemon(
        [
            TreeState(ONE, Phase.WAITING),
            TreeState(ONE, Phase.REFRESHING, REFRESH),
            TreeState(ONE, Phase.REFRESHING, EMBED, done=1, total=4, reused=2),
            done(ONE),
        ]
    )
    steps: list[Progress] = []
    assert refreshed(daemon, [ONE], steps.append, reindex=True) == {}
    assert steps == [Progress(QUEUED), Progress(EMBED, 1, 4, 2)]
    assert daemon.asked == [([ONE], True)]


def test_a_step_names_its_tree_when_there_are_several() -> None:
    daemon = FakeDaemon(
        [
            done(ONE),
            TreeState(TWO, Phase.REFRESHING, EMBED, done=1, total=2),
            not_done(TWO, BROKEN),
        ]
    )
    steps: list[Progress] = []
    assert refreshed(daemon, [ONE, TWO], steps.append) == {TWO: BROKEN}
    assert steps == [Progress(EMBED, 1, 2).within(TWO, 2, 2)]


@pytest.mark.parametrize(
    ("states", "shown", "to_a_client"),
    [
        ([TreeState(ONE), TreeState(TWO)], None, None),
        ([TreeState(ONE, problem=BROKEN)], None, None),
        ([TreeState(ONE, Phase.REFRESHING)], "starting", "starting"),
        ([TreeState(ONE, Phase.WAITING)], str(Progress(QUEUED)), str(Progress(QUEUED))),
        ([TreeState(ONE, problem=HELD)], str(Progress(WAIT)), str(Progress(WAIT))),
        (
            [
                TreeState(ONE, Phase.WAITING),
                TreeState(TWO, Phase.REFRESHING, EMBED, 8, 16),
            ],
            str(Progress(EMBED, 8, 16).within(TWO, 2, 2)),
            str(Progress(EMBED, 8, 16)),
        ),
    ],
)
def test_the_step_of_a_status(
    states: list[TreeState], shown: str | None, to_a_client: str | None
) -> None:
    assert doing(states) == shown
    assert doing(states, named=False) == to_a_client


def test_it_asks_again_for_an_index_that_another_program_writes() -> None:
    daemon = FakeDaemon(
        [done(ONE), not_done(TWO, HELD)], [not_done(TWO, HELD)], [done(TWO)]
    )
    said: list[str] = []
    paused: list[float] = []
    steps: list[Progress] = []
    problems = refreshed(
        daemon, [ONE, TWO], steps.append, on_wait=said.append, pause=paused.append
    )
    assert problems == {}
    assert [trees for trees, _reindex in daemon.asked] == [[ONE, TWO], [TWO], [TWO]]
    assert said == ["Another ish refreshes it."]
    assert steps == [Progress(WAIT).within(TWO, 2, 2)] * 2
    # Each look comes later than the one before it.
    assert 0 < paused[0] < paused[1]


@pytest.mark.parametrize(("held", "first"), [(False, QUEUED), (True, WAIT)])
def test_a_wait_for_another_program_keeps_its_name(held: bool, first: str) -> None:
    """The daemon plans before each look, and the line changed for that time."""
    waits = TreeState(ONE, Phase.WAITING)
    daemon = FakeDaemon([waits, not_done(ONE, HELD)], [waits, done(ONE)])
    steps: list[Progress] = []
    refreshed(daemon, [ONE], steps.append, held=held, pause=lambda _seconds: None)
    assert steps == [Progress(first), Progress(WAIT), Progress(WAIT)]


def test_without_a_wait_the_problem_comes_back() -> None:
    daemon = FakeDaemon([not_done(ONE, HELD)])
    problems = refreshed(daemon, [ONE], lambda _step: None, wait=False)
    assert problems == {ONE: HELD}


def test_no_tree_asks_nobody() -> None:
    daemon = FakeDaemon()
    assert refreshed(daemon, [], lambda _step: None) == {}
    assert daemon.asked == []


def _interrupted(_given: object) -> None:
    raise KeyboardInterrupt


@pytest.mark.parametrize(
    "daemon",
    [
        FakeDaemon([TreeState(ONE, Phase.REFRESHING, EMBED)]),
        FakeDaemon([not_done(ONE, HELD)]),
    ],
    ids=["step", "wait"],
)
def test_an_interrupt_says_that_the_daemon_goes_on(daemon: FakeDaemon) -> None:
    with pytest.raises(KeyboardInterrupt) as stop:
        refreshed(daemon, [ONE], _interrupted, pause=_interrupted)
    assert str(stop.value) == GOES_ON


def test_an_interrupt_before_the_daemon_has_the_work_says_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    daemon = FakeDaemon()

    def stops(*_args: object, **_kwargs: object) -> list[TreeState]:
        _interrupted(None)
        return []

    monkeypatch.setattr(daemon, "index", stops)
    with pytest.raises(KeyboardInterrupt) as stop:
        refreshed(daemon, [ONE], lambda _step: None)
    assert str(stop.value) == ""


class TestAUse:
    """A program that stays open says what it reads, and follows each round."""

    @staticmethod
    def follow(
        daemon: FakeDaemon, trees: Sequence[Path], due: Sequence[Path]
    ) -> tuple[list[Progress], list[TreeState]]:
        steps: list[Progress] = []
        states: list[TreeState] = []
        used(daemon, trees, due, steps.append, states.append)
        return steps, states

    def test_a_due_index_gets_a_round_and_the_other_one_a_use(self) -> None:
        reads = TreeState(TWO, Phase.REFRESHING, EMBED, done=1, total=2)
        daemon = FakeDaemon([TreeState(TWO, Phase.WAITING), reads, done(TWO)])
        steps, states = self.follow(daemon, [ONE, TWO], [TWO])
        assert daemon.watched == [[ONE]]
        assert daemon.asked == [([TWO], False)]
        assert not daemon.built
        assert steps == [Progress(QUEUED), Progress(EMBED, 1, 2)]
        assert states[0] == TreeState(ONE)
        assert states[-1] == done(TWO)

    @pytest.mark.parametrize("phase", [Phase.WAITING, Phase.REFRESHING])
    def test_a_round_that_waits_or_runs_is_followed(self, phase: Phase) -> None:
        daemon = FakeDaemon([done(ONE)])
        daemon.says[ONE] = TreeState(ONE, phase)
        assert self.follow(daemon, [ONE], []) == ([], [done(ONE)])
        assert daemon.watched == []

    def test_an_index_that_waits_after_a_failure_keeps_its_wait(self) -> None:
        daemon = FakeDaemon()
        daemon.says[ONE] = not_done(ONE, BROKEN)
        assert self.follow(daemon, [ONE], [ONE]) == ([], [not_done(ONE, BROKEN)])
        assert (daemon.watched, daemon.asked) == ([[ONE]], [])

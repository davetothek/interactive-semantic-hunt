"""Test the types of the Daemon protocol."""

from pathlib import Path

from ish.application.ports.daemon import (
    NoDaemon,
    Phase,
    Problem,
    ProblemKind,
    TreeState,
)


class TestTreeState:
    """Verify the state of an index that nobody refreshed."""

    def test_it_is_idle_with_no_check_and_no_problem(self) -> None:
        state = TreeState(Path("/p"))
        assert state.phase is Phase.IDLE
        assert state.checked is None
        assert state.problem is None

    def test_a_problem_has_no_fields_by_default(self) -> None:
        assert Problem(ProblemKind.CRASH).fields == {}


class TestNoDaemon:
    """Verify that the error carries facts, and shows none in its text."""

    def test_its_text_is_the_kind_alone(self) -> None:
        error = NoDaemon("no_answer", {"log": "/state/daemon.log"})
        assert str(error) == "no_answer"
        assert error.kind == "no_answer"
        assert error.fields == {"log": "/state/daemon.log"}

    def test_it_has_no_fields_by_default(self) -> None:
        assert NoDaemon("full").fields == {}

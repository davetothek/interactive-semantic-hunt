"""Test the types of the Daemon protocol."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from ish.application.ports.daemon import (
    BEHIND_MOST,
    DaemonState,
    Line,
    NoDaemon,
    Phase,
    Problem,
    ProblemKind,
    TreeState,
    daemon_line,
    daemon_of,
    state_line,
    state_of,
)

TREE = Path("/p/tree")
FULL = TreeState(
    TREE,
    Phase.WAITING,
    "embed",
    done=3,
    total=9,
    reused=2,
    checked=1000.5,
    chunks_changed=4,
    problem=Problem(ProblemKind.LOCK, {"said": "Held."}),
    behind=(TREE / "a", TREE / "b"),
)


def said(problem: Problem) -> str:
    return problem.fields["said"]


def sent(line: Line) -> dict:
    """Return *line* as the other process reads it, with a field of a newer ish."""
    return {**json.loads(json.dumps(line)), "newer": [1]}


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


class TestTheMessages:
    """Verify that each end reads what the other one wrote."""

    @pytest.mark.parametrize("state", [TreeState(TREE), FULL])
    def test_a_state(self, state: TreeState) -> None:
        assert state_of(sent(state_line(state, said))) == state

    def test_a_problem_has_its_kind_and_its_text_and_no_field(self) -> None:
        problem = Problem(ProblemKind.EMBEDDER, {"address": "host"})
        line = state_line(TreeState(TREE, problem=problem), lambda _: "No answer.")
        assert line["problem"] == {"kind": "embedder", "text": "No answer."}

    def test_a_kind_of_a_newer_daemon_keeps_its_text(self) -> None:
        line = sent(state_line(FULL, said))
        line["problem"]["kind"] = "quota"
        assert state_of(line).problem == Problem(ProblemKind.OTHER, {"said": "Held."})

    def test_a_long_line_of_waiting_trees_is_cut(self) -> None:
        many = tuple(TREE / str(number) for number in range(BEHIND_MOST + 5))
        read = state_of(sent(state_line(replace(FULL, behind=many), said)))
        assert read.behind == many[:BEHIND_MOST]

    @pytest.mark.parametrize("log", [None, Path("/state/daemon.log")])
    def test_the_daemon(self, log: Path | None) -> None:
        state = DaemonState(
            version="1.2.3",
            pid=42,
            prefix=Path("/venv"),
            started=5.5,
            started_by="person",
            index=Path("/data/ish"),
            log=log,
            trees=(FULL,),
        )
        assert daemon_of(sent(daemon_line(state)), [FULL]) == state

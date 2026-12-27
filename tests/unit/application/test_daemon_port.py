"""Test the types of the Daemon protocol."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from ish.application.ports.daemon import (
    BEHIND_MOST,
    CONTROL,
    Absence,
    DaemonState,
    Fit,
    Greeting,
    Line,
    NoDaemon,
    Phase,
    Problem,
    ProblemKind,
    TreeState,
    daemon_line,
    daemon_of,
    fit_of,
    greeting_of,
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
        error = NoDaemon(Absence.SILENT, {"pid": "42"})
        assert str(error) == "silent"
        assert error.kind is Absence.SILENT
        assert error.fields == {"pid": "42"}

    def test_it_has_no_fields_by_default(self) -> None:
        assert NoDaemon(Absence.FULL).fields == {}


OLD, NEW = "0.29.0", "0.30.0"
OWN = Path("/data/ish")


class TestTheVersionRule:
    """Verify what a program does with the daemon that it finds."""

    @pytest.mark.parametrize(
        ("daemon", "by", "control", "program", "replaces", "fit"),
        [
            # One form of the messages is enough, whatever the releases are.
            (NEW, "host", CONTROL, NEW, True, Fit.USE),
            (NEW, "host", CONTROL, OLD, True, Fit.USE),
            (NEW, "service", CONTROL, OLD, True, Fit.USE),
            (OLD, "host", CONTROL, NEW, False, Fit.USE),
            ("unknown", "host", CONTROL, NEW, True, Fit.USE),
            (OLD, "host", CONTROL, "unknown", True, Fit.USE),
            ("0.31.0rc1", "host", CONTROL, NEW, True, Fit.USE),
            # An older daemon gives way, but never the one of the service.
            (OLD, "host", CONTROL, NEW, True, Fit.REPLACE),
            (OLD, "person", CONTROL, NEW, True, Fit.REPLACE),
            (OLD, "host", CONTROL - 1, NEW, True, Fit.REPLACE),
            (OLD, "service", CONTROL, NEW, True, Fit.OLD_SERVICE),
            (OLD, "service", CONTROL, NEW, False, Fit.OLD_SERVICE),
            (OLD, "service", CONTROL - 1, NEW, True, Absence.OLD_SERVICE),
            # No other program talks to a daemon with other messages.
            (NEW, "host", CONTROL + 1, OLD, True, Absence.NEWER),
            (NEW, "service", CONTROL + 1, OLD, True, Absence.NEWER),
            (OLD, "host", CONTROL - 1, NEW, False, Absence.UNLIKE),
            (NEW, "host", CONTROL + 1, NEW, True, Absence.UNLIKE),
            ("unknown", "host", CONTROL + 1, NEW, True, Absence.UNLIKE),
        ],
    )
    def test_each_point(
        self,
        daemon: str,
        by: str,
        control: int,
        program: str,
        replaces: bool,
        fit: Fit | Absence,
    ) -> None:
        found = Greeting(daemon, control, OWN, by)
        for index in (None, OWN):
            assert fit_of(found, program, index, replaces=replaces) == fit
        other = Path("/other")
        assert fit_of(found, program, other, replaces=replaces) is Absence.ELSEWHERE
        # A person can always end the daemon.
        ends = fit_of(found, program, None, replaces=False, to_stop=True)
        assert ends is Fit.USE

    def test_a_greeting(self) -> None:
        meta = {"control": 7, "index": str(OWN), "started_by": "host", "newer": 1}
        hello = {"serverInfo": {"name": "ish-daemon", "version": NEW}, "_meta": meta}
        assert greeting_of(hello) == Greeting(NEW, 7, OWN, "host")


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

    @pytest.mark.parametrize(
        ("stage", "phase"), [("read", Phase.REFRESHING), (None, Phase.IDLE)]
    )
    def test_a_phase_of_a_newer_daemon_works_when_it_has_a_stage(
        self, stage: str | None, phase: Phase
    ) -> None:
        line = sent(state_line(replace(FULL, stage=stage), said))
        line["phase"] = "resting"
        assert state_of(line) == replace(FULL, stage=stage, phase=phase)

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

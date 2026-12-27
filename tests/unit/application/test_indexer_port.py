"""Test that each line between a program and its indexer reads back the same."""

import json
from pathlib import Path

import pytest

from ish.application.ports import indexer as lines
from ish.application.ports.daemon import Problem, ProblemKind
from ish.application.ports.indexer import Job, Owner, Plan
from ish.application.progress import Progress

TREE = Path("/tmp/tree")


def sent(line: lines.Line) -> lines.Line:
    """Return *line* as the other process reads it."""
    return json.loads(json.dumps(line))


@pytest.mark.parametrize(
    "job",
    [
        Job(Owner(TREE)),
        Job(Owner(TREE, (TREE / ".git", TREE)), create=True, warm=TREE),
        Job(Owner(TREE, (None, TREE))),
    ],
)
def test_a_job(job: Job) -> None:
    assert lines.job_of(sent(lines.job_request(job))) == job


@pytest.mark.parametrize(
    "plan",
    [
        None,
        Plan(TREE),
        Plan(
            TREE,
            (Owner(TREE), Owner(TREE / "sub", (TREE / ".git", None), 30.0, 1.5)),
            identity=(TREE / ".git", TREE),
            interval=2.5,
            left={TREE / "sub": "why"},
        ),
    ],
)
def test_a_plan(plan: Plan | None) -> None:
    assert lines.plan_of(sent(lines.plan_answer(plan))) == plan


def test_a_step() -> None:
    step = Progress("embed", 2, 9, 4, left={TREE: "newer"})
    assert lines.step_of(sent(lines.step_event(step))) == step


def test_a_problem() -> None:
    problem = Problem(ProblemKind.CRASH, {"status": "1"})
    assert lines.problem_in(sent(lines.problem_answer(problem))) == problem
    assert lines.problem_in({}) is None

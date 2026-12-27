"""Test that each line between a program and its indexer reads back the same."""

import json
from pathlib import Path

import pytest

from ish.application.ports import indexer as lines
from ish.application.ports.daemon import Problem, ProblemKind
from ish.application.ports.indexer import Job, Owner
from ish.application.progress import Progress

TREE = Path("/tmp/tree")


def sent(line: lines.Line) -> lines.Line:
    """Return *line* as the other process reads it."""
    return json.loads(json.dumps(line))


@pytest.mark.parametrize(
    "job",
    [
        Job(Owner(TREE)),
        Job(Owner(TREE, (TREE / ".git", TREE)), create=True, wait=True, warm=TREE),
        Job(Owner(TREE, (None, TREE))),
    ],
)
def test_a_job(job: Job) -> None:
    assert lines.job_of(sent(lines.job_request(job))) == job


def test_the_owners_of_a_plan() -> None:
    owners = [Owner(TREE), Owner(TREE / "sub", (TREE / ".git", None))]
    assert lines.owners_of(sent(lines.owners_answer(owners))) == owners


def test_a_step() -> None:
    step = Progress("embed", 2, 9, 4, left={TREE: "newer"})
    assert lines.step_of(sent(lines.step_event(step))) == step


def test_a_problem() -> None:
    problem = Problem(ProblemKind.CRASH, {"status": "1"})
    assert lines.problem_in(sent(lines.problem_answer(problem))) == problem
    assert lines.problem_in({}) is None

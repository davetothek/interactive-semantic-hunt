"""Test that each line between a program and its indexer reads back the same."""

import json
from pathlib import Path

import pytest

from ish.application.ports import indexer as lines
from ish.application.ports.daemon import Problem, ProblemKind
from ish.application.ports.indexer import Attempt, IndexerFailed, Job, Owner, Plan
from ish.application.progress import DISCOVER, EMBED, READ, REFRESH, Progress
from ish.domain.stamp import FileStamp

TREE = Path("/tmp/tree")
# A name that is not UTF-8, as Python reads it.
PARSE = Attempt(TREE / "a\udcff.c", FileStamp(3, 4, "id+mark"), "7:8000")


def sent(line: lines.Line) -> lines.Line:
    """Return *line* as the other process reads it."""
    return json.loads(json.dumps(line))


@pytest.mark.parametrize(
    "job",
    [
        Job(Owner(TREE)),
        Job(Owner(TREE, (TREE / ".git", TREE)), create=True, warm=TREE),
        Job(Owner(TREE, (None, TREE)), reindex=True),
        Job(Owner(TREE), names=True, leave=(PARSE, Attempt(TREE, FileStamp(1, 2)))),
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


@pytest.mark.parametrize("parse", [None, PARSE])
def test_a_parse(parse: Attempt | None) -> None:
    assert lines.parse_of(sent(lines.parse_event(parse))) == parse


def test_the_name_of_a_file_is_in_no_problem() -> None:
    failed = IndexerFailed.crashed(-11, PARSE)
    assert failed.parsing == PARSE
    assert PARSE.path.name not in repr(failed.problem) + str(failed)


def test_a_refresh_may_be_silent_for_longer_once_it_reads() -> None:
    stages = (REFRESH, DISCOVER, READ, EMBED)
    silences = [lines.longest_silence(Progress(stage)) for stage in stages]
    assert silences == [2700, 2700, 5400, 5400]


def test_a_problem() -> None:
    problem = Problem(ProblemKind.CRASH, {"status": "1"})
    assert lines.problem_in(sent(lines.problem_answer(problem))) == problem
    assert lines.problem_in({}) is None

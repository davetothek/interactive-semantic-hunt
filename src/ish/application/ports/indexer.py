"""Indexer protocol definition.

Satisfied by adapters that refresh one stored index at a time for a program
that stays open, such as in a process of their own. That program then loads
no parser and no vectors, and it answers a signal while an index run works.

Such a process and the program that started it send each other lines, each
one JSON object. The program sends a request: a plan or a refresh. The other
process sends each step and each line of its log, and then one answer: the
owners, a problem, or neither. Both ends make and read the objects with the
functions below, so the two forms are always the same.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from ish.application.ports.daemon import Problem, ProblemKind
from ish.application.ports.index_catalog import RepositoryCheckout
from ish.application.progress import Progress, ProgressCallback

type StepCallback = ProgressCallback
"""What gets each step of a refresh."""


@dataclass(frozen=True, slots=True)
class Owner:
    """A tree whose index a refresh visits, and what that index records.

    *identity* is the repository and the checkout of the index, or None when
    nobody knows them yet.
    """

    tree: Path
    identity: RepositoryCheckout | None = None


@dataclass(frozen=True, slots=True)
class Job:
    """One refresh of the index of *owner*.

    With *create*, build an index that is not there. With *wait*, wait for
    another program that writes the index. *warm* names a tree whose model
    must stay loaded: embed a short query with it after the refresh.
    """

    owner: Owner
    create: bool = False
    wait: bool = False
    warm: Path | None = None


class IndexerFailed(Exception):
    """Report a plan or a refresh that did not end.

    The text of the exception is the kind of *problem* alone.
    """

    def __init__(self, problem: Problem) -> None:
        super().__init__(problem.kind.value)
        self.problem = problem

    @classmethod
    def crashed(cls, status: int | None) -> "IndexerFailed":
        """Report a process that ended with *status* in place of an answer."""
        return cls(Problem(ProblemKind.CRASH, {"status": str(status)}))


@runtime_checkable
class Indexer(Protocol):
    """Contract for the work on one index at a time.

    One thread makes the calls. An error or an interrupt that leaves a call
    also stops the work of that call. Each file that is written stays.
    """

    def plan(
        self, path: Path, *, create: bool = False, checkouts: bool = False
    ) -> Sequence[Owner]:
        """Return each index that a refresh of *path* visits, in order.

        *create* and *checkouts* have the meaning that they have for
        ``application.refresh.plan()``.
        """
        ...

    def refresh(self, job: Job, on_step: StepCallback) -> None:
        """Refresh one index, and give *on_step* each step.

        A step whose ``left_out`` is True says that the index stays as it is.
        Raise ``IndexerFailed`` when an error stops the refresh.
        """
        ...

    def stop(self) -> None:
        """End what the indexer started. A later call starts it again."""
        ...


Line = Mapping[str, Any]
"""One line, as the object that JSON holds."""


def plan_request(path: Path, *, create: bool, checkouts: bool) -> Line:
    """Return the request for the plan of *path*."""
    return {"plan": str(path), "create": create, "checkouts": checkouts}


def job_request(job: Job) -> Line:
    """Return the request for *job*."""
    return {
        "refresh": _owner_line(job.owner),
        "create": job.create,
        "wait": job.wait,
        "warm": _text(job.warm),
    }


def job_of(line: Line) -> Job:
    """Return the job of a request that ``job_request()`` made."""
    return Job(
        _owner_of(line["refresh"]), line["create"], line["wait"], _path(line["warm"])
    )


def owners_answer(owners: Sequence[Owner]) -> Line:
    """Return the answer to a plan."""
    return {"owners": [_owner_line(owner) for owner in owners]}


def owners_of(line: Line) -> list[Owner]:
    """Return the owners of an answer that ``owners_answer()`` made."""
    return [_owner_of(entry) for entry in line["owners"]]


def step_event(step: Progress) -> Line:
    """Return the event for *step*, without its place among several trees."""
    left = {str(tree): why for tree, why in step.left.items()}
    return {"step": [step.stage, step.done, step.total, step.reused], "left": left}


def step_of(line: Line) -> Progress:
    """Return the step of an event that ``step_event()`` made."""
    left = {Path(tree): why for tree, why in line["left"].items()}
    return Progress(*line["step"], left=left)


def problem_answer(problem: Problem) -> Line:
    """Return the answer to a request that failed."""
    return {"problem": problem.kind.value, "fields": dict(problem.fields)}


def problem_in(line: Line) -> Problem | None:
    """Return the problem of an answer, or None when the request did not fail."""
    if "problem" not in line:
        return None
    return Problem(ProblemKind(line["problem"]), line["fields"])


def _owner_line(owner: Owner) -> Line:
    identity = owner.identity
    return {
        "tree": str(owner.tree),
        "identity": None if identity is None else [_text(path) for path in identity],
    }


def _owner_of(line: Line) -> Owner:
    tree, identity = Path(line["tree"]), line["identity"]
    if identity is None:
        return Owner(tree)
    repository, checkout = identity
    return Owner(tree, (_path(repository), _path(checkout)))


def _text(path: Path | None) -> str | None:
    return None if path is None else str(path)


def _path(text: str | None) -> Path | None:
    return None if text is None else Path(text)

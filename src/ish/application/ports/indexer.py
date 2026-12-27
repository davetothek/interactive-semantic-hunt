"""Indexer protocol definition.

Satisfied by adapters that refresh one stored index at a time for a program
that stays open, such as in a process of their own. That program then loads
no parser and no vectors, and it answers a signal while an index run works.

Such a process and the program that started it send each other lines, each
one JSON object. The program sends a request: a plan or a refresh. The other
process sends each step and each line of its log, and then one answer: the
plan, a problem, or neither. Both ends make and read the objects with the
functions below, so the two forms are always the same.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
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
    nobody knows them yet. *interval* is ``refresh_seconds`` of the tree.
    *checked* is the end of the last complete check of the index, in seconds of
    the wall clock, or None when no such time is on record.
    """

    tree: Path
    identity: RepositoryCheckout | None = None
    interval: float = 0.0
    checked: float | None = None


@dataclass(frozen=True, slots=True)
class Plan:
    """What a refresh of one path means.

    *tree* is the path with each link and each ``..`` resolved, and *identity*
    is its own repository and checkout. *owners* holds each index to visit, in
    order. *interval* is ``refresh_seconds`` of the path. *left* maps the tree
    of each of these indexes that this ish must not write to the reason.
    """

    tree: Path
    owners: tuple[Owner, ...] = ()
    identity: RepositoryCheckout = (None, None)
    interval: float = 0.0
    left: Mapping[Path, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Job:
    """One refresh of the index of *owner*.

    With *create*, build an index that is not there. *warm* names a tree whose
    model must stay loaded: embed a short query with it after the refresh.
    """

    owner: Owner
    create: bool = False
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
    ) -> Plan | None:
        """Return what a refresh of *path* means, or None when it is no directory.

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
        "warm": _text(job.warm),
    }


def job_of(line: Line) -> Job:
    """Return the job of a request that ``job_request()`` made."""
    return Job(_owner_of(line["refresh"]), line["create"], _path(line["warm"]))


def plan_answer(plan: Plan | None) -> Line:
    """Return the answer to a request for a plan."""
    if plan is None:
        return {"plan": None}
    return {
        "plan": {
            "tree": str(plan.tree),
            "owners": [_owner_line(owner) for owner in plan.owners],
            "identity": [_text(path) for path in plan.identity],
            "interval": plan.interval,
            "left": {str(tree): why for tree, why in plan.left.items()},
        }
    }


def plan_of(line: Line) -> Plan | None:
    """Return the plan of an answer that ``plan_answer()`` made."""
    plan = line["plan"]
    if plan is None:
        return None
    repository, checkout = plan["identity"]
    return Plan(
        tree=Path(plan["tree"]),
        owners=tuple(_owner_of(entry) for entry in plan["owners"]),
        identity=(_path(repository), _path(checkout)),
        interval=plan["interval"],
        left={Path(tree): why for tree, why in plan["left"].items()},
    )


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
        "interval": owner.interval,
        "checked": owner.checked,
    }


def _owner_of(line: Line) -> Owner:
    identity = line["identity"]
    if identity is not None:
        repository, checkout = identity
        identity = _path(repository), _path(checkout)
    return Owner(Path(line["tree"]), identity, line["interval"], line["checked"])


def _text(path: Path | None) -> str | None:
    return None if path is None else str(path)


def _path(text: str | None) -> Path | None:
    return None if text is None else Path(text)

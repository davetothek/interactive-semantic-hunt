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

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from ish.application.ports.daemon import Problem, ProblemKind
from ish.application.ports.index_catalog import RepositoryCheckout
from ish.application.progress import DISCOVER, REFRESH, Progress, ProgressCallback
from ish.domain.stamp import FileStamp

type StepCallback = ProgressCallback
"""What gets each step of a refresh."""

type Stops = Callable[[], bool]
"""Return True when the caller wants no more of the call. Any thread can ask."""

PLAN_SECONDS = 300.0
"""The longest silence of a plan. It asks git and the disk a few questions."""

WALK_SECONDS = 2700.0
"""The longest silence before a refresh reads the first file.

``svn list`` of a large tree gives no step and has 30 minutes, after two short
questions that have 5 minutes each.
"""

WORK_SECONDS = 5400.0
"""The longest silence of the rest of a refresh.

One PDF gives no step while docling reads it, and it has 70 minutes.
"""


def longest_silence(step: Progress) -> float:
    """Return how long a process that works can send nothing after *step*.

    After that time the process counts as one that hangs. A plan has
    ``PLAN_SECONDS``, and a refresh has ``WALK_SECONDS`` for its first step.
    """
    return WALK_SECONDS if step.stage in (REFRESH, DISCOVER) else WORK_SECONDS


def never() -> bool:
    """Return False, for a caller that waits for the end of its call."""
    return False


@dataclass(frozen=True, slots=True)
class Attempt:
    """One version of a file, and the parsers that read it.

    *chunking* is the chunking stamp of the run. A file that changed, and a
    file that other parsers read, are another attempt.
    """

    path: Path
    stamp: FileStamp
    chunking: str = ""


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
    model must stay loaded: embed a short query with it after the refresh. With
    *reindex*, read every file again.

    With *names*, say which file each parse reads, so a process that dies in a
    parse leaves the name. Parse no file of *leave*, and keep its chunks.
    """

    owner: Owner
    create: bool = False
    warm: Path | None = None
    names: bool = False
    leave: tuple[Attempt, ...] = ()
    reindex: bool = False


class IndexerFailed(Exception):
    """Report a plan or a refresh that did not end.

    The text of the exception is the kind of *problem* alone. *parsing* is the
    parse that a process died in, when the job asked for names. It is not in the
    problem, because each program of the user can read a problem.
    """

    def __init__(self, problem: Problem, parsing: Attempt | None = None) -> None:
        super().__init__(problem.kind.value)
        self.problem = problem
        self.parsing = parsing

    @classmethod
    def crashed(
        cls, status: int | None, parsing: Attempt | None = None
    ) -> "IndexerFailed":
        """Report a process that ended with *status* in place of an answer."""
        return cls(Problem(ProblemKind.CRASH, {"status": str(status)}), parsing)

    @classmethod
    def hung(cls, seconds: float) -> "IndexerFailed":
        """Report a process that sent nothing for *seconds*."""
        return cls(Problem(ProblemKind.HANGS, {"seconds": f"{seconds:.0f}"}))


class IndexerStopped(Exception):
    """Report a call that ended because its caller wanted no more of it."""


@runtime_checkable
class Indexer(Protocol):
    """Contract for the work on one index at a time.

    One thread at a time makes a call. An error or an interrupt that leaves a
    call also stops the work of that call. Each file that is written stays.

    Each call asks *stops* again and again, and raises ``IndexerStopped`` soon
    after it returns True. A call that gives no sign for ``longest_silence()``
    raises ``IndexerFailed`` with the kind ``HANGS``, also when its work does not
    end. The next call then works.
    """

    def plan(
        self,
        path: Path,
        *,
        create: bool = False,
        checkouts: bool = False,
        stops: Stops = never,
    ) -> Plan | None:
        """Return what a refresh of *path* means, or None when it is no directory.

        *create* and *checkouts* have the meaning that they have for
        ``application.refresh.plan()``. Without *checkouts*, a program named *path*
        itself. It can then be a file, and it gets an index of its own with
        *create*, also beside the indexes below it.
        """
        ...

    def refresh(self, job: Job, on_step: StepCallback, stops: Stops = never) -> None:
        """Refresh one index, and give *on_step* each step.

        A step whose ``left_out`` is True says that the index stays as it is.
        Raise ``IndexerFailed`` when an error stops the refresh.
        """
        ...

    def stop(self) -> None:
        """End what the indexer started. A later call starts it again."""
        ...

    def kill(self) -> None:
        """End what the indexer started at once, also while a call of it runs.

        Any thread can call it. It waits for nothing.
        """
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
        "names": job.names,
        "leave": [_attempt_line(attempt) for attempt in job.leave],
        "reindex": job.reindex,
    }


def job_of(line: Line) -> Job:
    """Return the job of a request that ``job_request()`` made."""
    return Job(
        owner=_owner_of(line["refresh"]),
        create=line["create"],
        warm=_path(line["warm"]),
        names=line["names"],
        leave=tuple(_attempt_of(entry) for entry in line["leave"]),
        reindex=line["reindex"],
    )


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


def parse_event(attempt: Attempt | None) -> Line:
    """Return the event for the parse that starts now, or for its end with None."""
    return {"parse": None if attempt is None else _attempt_line(attempt)}


def parse_of(line: Line) -> Attempt | None:
    """Return the parse of an event that ``parse_event()`` made."""
    return None if line["parse"] is None else _attempt_of(line["parse"])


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


def _attempt_line(attempt: Attempt) -> list[Any]:
    stamp = attempt.stamp
    known = [stamp.mtime_ns, stamp.size, stamp.version]
    return [str(attempt.path), known, attempt.chunking]


def _attempt_of(line: list[Any]) -> Attempt:
    path, stamp, chunking = line
    return Attempt(Path(path), FileStamp(*stamp), chunking)


def _text(path: Path | None) -> str | None:
    return None if path is None else str(path)


def _path(text: str | None) -> Path | None:
    return None if text is None else Path(text)

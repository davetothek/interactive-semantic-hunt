"""The pill of a tree in the window: how fresh its index is, in a few words.

``pill_of()`` shows the decision of ``freshness_of()``, from what a read of the tree
found and from what the daemon said last. The words come from ``vocabulary``, and
the texts from ``application.freshness``. The status line and the rows of Trees draw
the same pill.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from nicegui import ui

from ish import bootstrap
from ish.application.freshness import Heard, State, freshness_of, last_check
from ish.application.ports.daemon import Phase, ProblemKind, TreeState
from ish.application.problems import text_of
from ish.application.progress import (
    DISCOVER,
    EMBED,
    HELD,
    QUEUED,
    READ,
    READY,
    WAIT,
    Progress,
)
from ish.interfaces import doctor, places
from ish.interfaces.vocabulary import (
    Index,
    index_words,
    sentence,
    state_in_daemon,
    words_of,
)

# What a pill says for each stage of an index run.
DOING = {
    WAIT: sentence(index_words(Index.WAITING)),
    HELD: sentence(index_words(Index.WAITING)),
    QUEUED: sentence(index_words(Index.WAITING)),
    DISCOVER: "Looking for files",
    READ: "Reading",
    EMBED: "Embedding",
    READY: "Finishing",
}

# The stages that count, so a pill shows a bar.
COUNTED = (READ, EMBED)

LEVELS = {
    State.CURRENT: doctor.OK,
    State.BEHIND: doctor.INFO,
    State.REFRESHING: doctor.WARN,
    State.LEFT: doctor.WARN,
    State.FAILED: doctor.FAIL,
    State.HELD: doctor.WARN,
}


@dataclass(frozen=True, slots=True)
class Pill:
    """What the window shows of the index of one tree.

    *level* is a level of ``doctor``, which colors the pill. *done* and *total* fill
    the bar of a refresh. *missing* marks a tree with no index, which a row offers to
    build. *gone* marks a tree whose folder is gone.
    """

    level: str
    label: str
    detail: str = ""
    done: int = 0
    total: int = 0
    missing: bool = False
    gone: bool = False

    @property
    def share(self) -> float | None:
        """Return how much of the refresh is done, or None when nothing counts."""
        return self.done / self.total if self.total else None


@dataclass(frozen=True, slots=True)
class Read:
    """What a read of one tree found.

    *checks* are those of ``Ish.checks()``. *rounds* holds the end of the last round
    of each index that the daemon knew at the read, so a tick finds a newer one.
    *stamp* is ``IndexCatalog.stamp()`` before the read. *own* marks a tree with an
    index of its own, which a row offers to delete. *outer* is
    ``Ish.outer_configs()`` before the read.
    *missing* is the text of a tree with no index. *left* says why this ish must not
    write the index, and *unread* why nobody here can read it.
    """

    chunks: int = 0
    checks: Mapping[Path, float | None] = field(default_factory=dict)
    rounds: Mapping[Path, float] = field(default_factory=dict)
    stamp: frozenset[str] = frozenset()
    outer: Mapping[Path, object] = field(default_factory=dict)
    own: bool = False
    missing: str = ""
    left: str | None = None
    unread: str | None = None
    gone: bool = False


UNREAD = Pill(doctor.INFO, sentence(index_words(Index.OPENING)))
"""What a pill says before the window reads the tree."""

GONE = Pill(doctor.FAIL, places.GONE, "No folder is at this path now.", gone=True)


def from_progress(step: Progress) -> Pill:
    """Return the pill of a tree whose index run is at *step*.

    A stage that counts shows its count and a bar.
    """
    doing = DOING.get(step.stage, sentence(index_words(Index.REFRESHING)))
    if step.stage in COUNTED and step.total:
        label = f"{doing} {step.done:,} of {step.total:,}"
        return Pill(doctor.WARN, label, str(step), step.done, step.total)
    return Pill(doctor.WARN, doing, str(step))


def rounds_of(tree: Path, read: Read, heard: Heard | None) -> dict[Path, float]:
    """Return the end of the last round of each index of *tree*, as *heard* says."""
    states = {} if heard is None else heard.states
    known = {
        index: states[index] for index in read.checks or (tree,) if index in states
    }
    return {i: state.checked for i, state in known.items() if state.checked is not None}


def is_outdated(tree: Path, read: Read, heard: Heard | None) -> bool:
    """Return whether a round of the daemon changed what *read* counted of *tree*."""
    return any(
        ended != read.rounds.get(index)
        and heard is not None
        and (heard.states[index].chunks_changed > 0 or not (read.checks or read.chunks))
        for index, ended in rounds_of(tree, read, heard).items()
    )


def pill_of(
    tree: Path, read: Read, heard: Heard | None, *, now: float, interval: float
) -> Pill:
    """Return the pill of *tree*, from its last read and what the daemon said.

    *interval* is the seconds between two rounds of the daemon. Say nothing of a
    daemon that does not answer. The Daemon card says why, and starts one.
    """
    if read.gone:
        return GONE
    if read.unread is not None:
        return Pill(doctor.FAIL, "Cannot read", read.unread)
    held = f"{read.chunks:,} chunks"
    if read.chunks and not read.checks:
        # An index in memory, which this window alone writes.
        return Pill(doctor.OK, sentence(words_of(State.CURRENT)), held)
    checks = dict(read.checks or {tree: None})
    for index, ended in rounds_of(tree, read, heard).items():
        checks[index] = max(ended, checks[index] or 0.0)
    if heard is not None:
        # An idle index gets no round now. freshness_of() takes a state as the answer
        # to a use, which asks for one, and the window asks for the status alone.
        told = {
            index: state
            for index, state in heard.states.items()
            if state.phase is not Phase.IDLE or state.problem is not None
        }
        heard = replace(heard, states=told, absent=None)
    fresh = freshness_of(
        checks,
        heard,
        now=now,
        interval=interval,
        log=bootstrap.daemon_log_file(),
        text_of=text_of,
    )
    states = (
        [] if heard is None else [heard.states[i] for i in checks if i in heard.states]
    )
    if fresh.state is State.REFRESHING:
        return _refreshing(tree, states)
    if read.left is not None and fresh.state in (State.CURRENT, State.BEHIND):
        return Pill(LEVELS[State.LEFT], sentence(words_of(State.LEFT)), read.left)
    busy = next((state for state in states if state.phase is not Phase.IDLE), None)
    if fresh.state is State.BEHIND and busy is not None:
        words = index_words(state_in_daemon(busy))
        return Pill(doctor.WARN, sentence(words), fresh.text or "")
    if not read.chunks and fresh.state in (State.CURRENT, State.BEHIND):
        words = index_words(Index.NO_INDEX)
        return Pill(doctor.INFO, sentence(words), read.missing, missing=True)
    if not read.own:
        held += " of other trees"
    if None not in checks.values():
        held += f" · {last_check(checks.values(), now)}"
    detail, missing = held, False
    if fresh.state in (State.FAILED, State.HELD):
        # With no chunk, no result comes from this tree.
        why = _why(tree, fresh.state, states)
        detail = f"{held}. {why}" if read.chunks else why
        missing = not read.chunks and fresh.state is State.FAILED
    elif fresh.state is State.LEFT or None in checks.values():
        detail = f"{held}. {fresh.text}"
    words = sentence(words_of(fresh.state))
    return Pill(LEVELS[fresh.state], words, detail, missing=missing)


def _why(tree: Path, found: State, states: list[TreeState]) -> str:
    """Return the problem that makes the index of *tree* *found*, FAILED or HELD.

    ``freshness_of()`` adds a command for a terminal, and the window has a button for
    it. Name the index when it is that of another tree.
    """
    index, problem = next(
        (state.tree, state.problem)
        for state in states
        if state.problem is not None
        and state.problem.kind is not ProblemKind.LEFT
        and (state.problem.kind is ProblemKind.LOCK) == (found is State.HELD)
    )
    return f"{'' if index == tree else f'{index.name}: '}{text_of(problem)}"


def _refreshing(tree: Path, states: list[TreeState]) -> Pill:
    """Return the pill of *tree* while the daemon refreshes one of *states*.

    A count and a bar show only for the index of *tree* itself. Another index, such as
    that of a tree around it or below it, gives its name.
    """
    counts = [state for state in states if state.stage in COUNTED]
    state = next((s for s in counts if s.tree == tree), counts[0])
    step = Progress(state.stage or "", state.done, state.total, state.reused)
    if state.tree == tree:
        return from_progress(step)
    doing = sentence(index_words(Index.REFRESHING))
    return Pill(doctor.WARN, f"{doing} {state.tree.name}", str(step))


def draw(shown: Pill) -> None:
    """Add *shown* to the page: a dot of its level, and its label."""
    with ui.row().classes(
        f"ish-pill ish-level-{shown.level} items-center no-wrap gap-2 font-medium"
    ):
        ui.icon("circle").classes(f"ish-dot ish-level-{shown.level}")
        ui.label(shown.label).classes("ish-pill-text").mark("fresh")

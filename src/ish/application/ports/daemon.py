"""Daemon protocol definition.

Satisfied by adapters that talk to the one process of a user that writes
the indexes. A front end depends on this port alone when it asks for a
refresh, or asks how an index is.

Each tree here is an owner: the tree that a stored index describes, as an
absolute, resolved path. One owner is one index.

A ``Problem`` and a ``NoDaemon`` say what is wrong as a kind and its
fields. They hold no sentence, because the application writes the texts
in one place. They hold no text of an exception, because such a text can
hold a secret.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Protocol, runtime_checkable


class Phase(StrEnum):
    """What the daemon does with one index now."""

    IDLE = "idle"
    WAITING = "waiting"
    REFRESHING = "refreshing"


class ProblemKind(StrEnum):
    """Why the last round of an index failed."""

    EMBEDDER = "embedder"
    SOURCE = "source"
    CONFIG = "config"
    PACKAGE = "package"
    LOCK = "lock"
    NEWER = "newer"
    DISK = "disk"
    HANGS = "hangs"
    CRASH = "crash"
    OTHER = "other"


class StopReason(StrEnum):
    """Why a client asks the daemon to stop."""

    ASKED = "asked"
    UPDATE = "update"
    REPLACED = "replaced"


@dataclass(frozen=True, slots=True)
class Problem:
    """What stops the refresh of an index.

    *fields* holds the facts that a text about the *kind* names, such as a
    path or the name of a package. Give an address as ``shown_url()``
    writes it. Give an exception by the name of its type, or by the text that
    ish wrote for a person.
    """

    kind: ProblemKind
    fields: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class TreeState:
    """The state of the index of *tree*.

    *stage* is a stage of ``application.progress``, or None when no round
    runs. *done* and *total* count what the stage counts, and *reused* the
    chunks that need no new vector.

    *checked* is the end of the last round that succeeded, in seconds of
    the wall clock, or None when the daemon knows of none. *chunks_changed*
    counts the chunks that this round changed. A listener can miss a state,
    so a new *checked* shows that a round ended. A count of 0 does not show
    that the index is the one the listener read last.

    *behind* names the trees that run first while the phase is waiting.
    """

    tree: Path
    phase: Phase = Phase.IDLE
    stage: str | None = None
    done: int = 0
    total: int = 0
    reused: int = 0
    checked: float | None = None
    chunks_changed: int = 0
    problem: Problem | None = None
    behind: tuple[Path, ...] = ()


@dataclass(frozen=True, slots=True)
class DaemonState:
    """Which daemon answers, and the state of each index asked about.

    *prefix* is the directory of its Python install. *started* is in
    seconds of the wall clock. *started_by* is ``service``, ``person``, or
    ``host``. *index* is the directory of the indexes it writes, and *log*
    is its log file.
    """

    version: str
    pid: int
    prefix: Path
    started: float
    started_by: str
    index: Path
    log: Path
    trees: tuple[TreeState, ...] = ()


class NoDaemon(Exception):
    """Report that no daemon answers this program.

    *kind* names the reason, and *fields* holds the facts that a text about
    it names. The text of the exception is the kind alone, so a log line
    with it holds no field.
    """

    def __init__(self, kind: str, fields: Mapping[str, str] | None = None) -> None:
        super().__init__(kind)
        self.kind = kind
        self.fields = dict(fields or {})


StateCallback = Callable[[TreeState], None]
"""Receive a state of one index. A thread of the daemon client can call it."""


@runtime_checkable
class Daemon(Protocol):
    """Contract for what a front end can ask of the daemon.

    Each call raises ``NoDaemon`` when no daemon answers it.
    """

    def watch(
        self, trees: Sequence[Path], on_state: StateCallback | None = None
    ) -> list[TreeState]:
        """Say that somebody uses *trees*, and return the state of each.

        The daemon keeps them current for a time after this use. It builds
        no index for it. With *on_state*, stay connected and give it each
        later state, until ``unwatch()`` or ``close()``.
        """
        ...

    def unwatch(self, trees: Sequence[Path]) -> None:
        """End the use of *trees*. The daemon also reads its watch list again."""
        ...

    def index(
        self,
        trees: Sequence[Path],
        *,
        create: bool = True,
        reindex: bool = False,
        wait: bool = True,
        on_state: StateCallback | None = None,
    ) -> list[TreeState]:
        """Refresh the index of each of *trees*, and return the state of each.

        With *create*, build an index that is not there. With *reindex*, read
        every file again. With *wait*, return after a round of each that began
        after this call, and give *on_state* each state until then. A round
        that failed counts too, and its state holds the problem. Without
        *wait*, return at once.
        """
        ...

    def status(self, trees: Sequence[Path] | None = None) -> DaemonState:
        """Return the state of the daemon and of *trees*. Start no round.

        With None, give each index the daemon knows.
        """
        ...

    def stop(self, reason: StopReason) -> None:
        """Ask the daemon to end now."""
        ...

    def close(self) -> None:
        """Close the connection. A round that runs goes on."""
        ...

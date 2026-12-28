"""Daemon protocol definition, and the messages between a program and the daemon.

Satisfied by adapters that talk to the one process of a user that writes
the indexes. A front end depends on this port alone when it asks for a
refresh, or asks how an index is.

Each tree here is an owner: the tree that a stored index describes, as an
absolute, resolved path. One owner is one index.

A ``Problem`` and a ``NoDaemon`` say what is wrong as a kind and its
fields. They hold no sentence, because the application writes the texts
in one place. They hold no text of an exception, because such a text can
hold a secret.

A program and the daemon talk MCP over a channel, one JSON message a line. A
call of a ``Daemon`` is a tool of the same name with the same arguments. Both
ends make and read the parts of a reply with the functions below, so the two
forms are always the same.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from ish.domain.release import newer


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
    LOCK = "lock"
    LEFT = "left"
    """This ish must not write the index. The text is whole sentences."""
    DISK = "disk"
    HANGS = "hangs"
    CRASH = "crash"
    OTHER = "other"


class StopReason(StrEnum):
    """Why the daemon ends."""

    ASKED = "asked"
    UPDATE = "update"
    """The disk holds another version of ish, or gets one now."""
    REPLACED = "replaced"
    """A program starts a newer daemon."""
    IDLE = "idle"
    """The watch list is empty, and nobody used the daemon for a time."""
    MOVED = "moved"
    """The config of the user names another directory for the indexes."""
    FAILED = "failed"
    """All the work of a daemon that a host started failed for a time."""


REASONS_TO_ASK = (StopReason.ASKED, StopReason.UPDATE, StopReason.REPLACED)
"""The reasons that a program can give. The daemon finds the others itself."""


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
    is its log file, or None for a daemon that logs to its standard error.
    """

    version: str
    pid: int
    prefix: Path
    started: float
    started_by: str
    index: Path
    log: Path | None
    trees: tuple[TreeState, ...] = ()


class Absence(StrEnum):
    """Why a call got no answer of the daemon, with the fields of each kind.

    A *pid* is missing where nobody knows it.
    """

    NONE = "none"
    """No daemon holds the lock, and this program starts none."""

    NEVER = "never"
    """No daemon holds the lock, and the option ``daemon`` lets no program start one."""

    UNSTARTED = "unstarted"
    """*obstacle*, *path*, or *said*: no daemon can start.

    The first two are those of ``Unreachable``, for the lock that a daemon needs.
    The last one is the text of a ``CannotStart``.
    """

    UNANSWERED = "unanswered"
    """*seconds*: this program asked for a start, and no daemon runs after this time.

    The start itself can still wait, such as for a slow service manager."""

    LOST = "lost"
    """*pid*: the connection ended with no word, as when the daemon dies."""

    UNREACHABLE = "unreachable"
    """*pid*, *obstacle*, *path*: one holds the lock, and no connection opens.

    The last two are those of ``Unreachable``.
    """

    BLOCKED = "blocked"
    """*obstacle*, *path*: this program may not connect, or cannot read the lock."""

    SILENT = "silent"
    """*pid*, *seconds*: no reply came in this time, or none that ish can read."""

    FULL = "full"
    """The daemon serves the most programs that it takes."""

    ELSEWHERE = "elsewhere"
    """*index*, *own*: the daemon writes other indexes than this program reads."""

    NEWER = "newer"
    """*pid*, *version*, *this*: a newer ish runs the daemon, with other messages.

    *version* is the one of the daemon, and *this* the one of this program.
    """

    OLD_SERVICE = "old service"
    """The fields of ``NEWER``: the service starts an older ish, with other messages."""

    UNLIKE = "unlike"
    """The fields of ``NEWER``: the daemon has other messages for another reason.

    It is older and this program replaces none, or nobody can order the two."""

    STOPPING = "stopping"
    """*reason*: the daemon said that it ends."""

    REFUSED = "refused"
    """*said*: the daemon answered with an error. It cleaned that text."""

    CLOSED = "closed"
    """This program called ``close()``."""


class NoDaemon(Exception):
    """Report that no daemon answers this program.

    *kind* names the reason, and *fields* holds the facts that ``Absence``
    gives for it. The text of the exception is the kind alone, so a log line
    with it holds no field.
    """

    def __init__(self, kind: Absence, fields: Mapping[str, str] | None = None) -> None:
        super().__init__(kind.value)
        self.kind = kind
        self.fields = dict(fields or {})


StateCallback = Callable[[TreeState], None]
"""Receive a state of one index. A thread of the daemon client can call it.

Return soon. A callback that waits delays each later state of the same client.
"""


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
        later state on one thread, until ``unwatch()`` or ``close()``. An error
        of *on_state* goes to the log. The states also end with the daemon,
        and the next such call follows each tree again.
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
        after this call, and give *on_state* each state until then, the last
        one too. A round that failed counts too, and its state holds the
        problem. Without *wait*, return at once.
        """
        ...

    def status(self, trees: Sequence[Path] | None = None) -> DaemonState:
        """Return the state of the daemon and of *trees*. Start no round.

        With None, give each index the daemon knows.
        """
        ...

    def stop(self, reason: StopReason) -> None:
        """Ask the daemon to end now, for one of ``REASONS_TO_ASK``.

        A daemon of each release takes this call.
        """
        ...

    @property
    def old_service(self) -> str | None:
        """Return the version of the daemon when its service starts an older ish.

        Return None for any other daemon that gave the last answer, and before
        the first one. The answer counts all the same. ``freshness.old_service()``
        gives the text.
        """
        ...

    def close(self) -> None:
        """End each call and each connection. A round that runs goes on.

        Any thread can call this. Each later call raises ``NoDaemon``.
        """
        ...


CONTROL = 1
"""The number of the messages, which the daemon gives in ``_meta`` of the handshake.

A new field keeps the number, and a new meaning changes it. The handshake and
``stop`` have one form under every number, so an ish of each release can end any
daemon.
"""


@dataclass(frozen=True, slots=True)
class Greeting:
    """What the daemon says of itself in the handshake."""

    version: str
    control: int
    index: Path
    started_by: str


class Fit(StrEnum):
    """How a program goes on with the daemon that it found."""

    USE = "use"
    OLD_SERVICE = "old service"
    """Use it, and say that the service starts an older ish."""
    REPLACE = "replace"
    """End it, and start the one of this program."""


def fit_of(
    daemon: Greeting,
    version: str,
    index: Path | None,
    *,
    replaces: bool,
    to_stop: bool = False,
) -> Fit | Absence:
    """Decide how a program of *version* goes on, or why it leaves *daemon* alone.

    With *index*, the program takes only the daemon that writes there. A program
    that *replaces* may end a daemon and start its own. It does so for an older
    daemon alone, so two installs never replace each other in turn. No program
    replaces the daemon of the service, because the service starts the same one
    again. A call *to_stop* the daemon fits each release.
    """
    if index is not None and daemon.index != index:
        return Absence.ELSEWHERE
    if to_stop:
        return Fit.USE
    talks = daemon.control == CONTROL
    if newer(version, daemon.version):
        if daemon.started_by == "service":
            return Fit.OLD_SERVICE if talks else Absence.OLD_SERVICE
        if replaces:
            return Fit.REPLACE
    if talks:
        return Fit.USE
    return Absence.NEWER if newer(daemon.version, version) else Absence.UNLIKE


FULL = -32001
"""The code of the one error that a daemon with no free connection sends.

The error answers no request, so its ``id`` is null.
"""

PROGRESS = "notifications/progress"
"""A step of an ``index`` call, with the state of one tree in ``_meta``.

The ``progressToken`` is the one of the call, or null when the call gave none.
"""

STATE = "notifications/ish/state"
"""A new ``state`` of a tree that this connection watches."""

REFRESHED = "notifications/ish/refreshed"
"""The end of a round that succeeded: ``tree``, ``checked``, and ``changed``."""

PROBLEM = "notifications/ish/problem"
"""The end of a round that failed: ``tree``, ``kind``, and ``text``."""

STOPPING = "notifications/ish/stopping"
"""The last message of a daemon that ends, with its ``reason``."""

BEHIND_MOST = 10
"""The most trees of ``TreeState.behind`` in a message, the first to run first.

With hundreds of trees that wait, the states otherwise pass the limit of a line.
"""

Line = Mapping[str, Any]
"""A message or a part of one, as the object that JSON holds."""


def greeting_of(hello: Line) -> Greeting:
    """Return what the reply to ``initialize`` says of the daemon."""
    meta = hello["_meta"]
    return Greeting(
        version=hello["serverInfo"]["version"],
        control=meta["control"],
        index=Path(meta["index"]),
        started_by=meta["started_by"],
    )


def state_line(state: TreeState, text_of: Callable[[Problem], str]) -> Line:
    """Return *state* as a message holds it. *text_of* gives the text of a problem."""
    problem = state.problem
    return {
        "tree": str(state.tree),
        "phase": state.phase.value,
        "stage": state.stage,
        "done": state.done,
        "total": state.total,
        "reused": state.reused,
        "checked": state.checked,
        "chunks_changed": state.chunks_changed,
        "problem": problem and {"kind": problem.kind.value, "text": text_of(problem)},
        "behind": [str(tree) for tree in state.behind[:BEHIND_MOST]],
    }


def state_of(line: Line) -> TreeState:
    """Return the state that ``state_line()`` wrote. Pass over an unknown field.

    The problem has the text as its one field, ``said``. A newer daemon can name a
    kind or a phase that this ish does not know. Such a kind is ``OTHER``. Such a
    phase is ``REFRESHING`` with a stage, because only a round has one, or else
    ``IDLE``.
    """
    problem = line["problem"]
    if problem is not None:
        known = problem["kind"] in ProblemKind
        kind = ProblemKind(problem["kind"]) if known else ProblemKind.OTHER
        problem = Problem(kind, {"said": problem["text"]})
    phase = line["phase"]
    if phase not in Phase:
        phase = Phase.IDLE if line["stage"] is None else Phase.REFRESHING
    return TreeState(
        tree=Path(line["tree"]),
        phase=Phase(phase),
        stage=line["stage"],
        done=line["done"],
        total=line["total"],
        reused=line["reused"],
        checked=line["checked"],
        chunks_changed=line["chunks_changed"],
        problem=problem,
        behind=tuple(Path(tree) for tree in line["behind"]),
    )


def daemon_line(daemon: DaemonState) -> Line:
    """Return *daemon* as the reply to ``status`` holds it, without its trees."""
    return {
        "version": daemon.version,
        "pid": daemon.pid,
        "prefix": str(daemon.prefix),
        "started": daemon.started,
        "started_by": daemon.started_by,
        "index": str(daemon.index),
        "log": daemon.log and str(daemon.log),
    }


def daemon_of(line: Line, trees: Sequence[TreeState]) -> DaemonState:
    """Return the daemon that ``daemon_line()`` wrote, with the states of *trees*."""
    return DaemonState(
        version=line["version"],
        pid=line["pid"],
        prefix=Path(line["prefix"]),
        started=line["started"],
        started_by=line["started_by"],
        index=Path(line["index"]),
        log=line["log"] and Path(line["log"]),
        trees=tuple(trees),
    )

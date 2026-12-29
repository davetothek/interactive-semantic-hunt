"""Decide how fresh an index is, and write the texts about it and its daemon.

``freshness_of()`` is the one decision. ``Reach`` carries what it gives. Every
interface takes the texts from here, so a search, a listing, and a check say
one thing in one way. The errors of a store carry their own text, because a
port does not import the application. The short labels of a window are in
``vocabulary.Index``.

The age of an index comes from ``IndexCatalog.checked()``: the end of the last
complete pass over its tree. It needs no server. An index can have no such time.
An ish that keeps none can have made it, or no pass reached its end.
"""

import shlex
import subprocess
import sys
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path, PurePath

from ish.application.ports.daemon import (
    Absence,
    NoDaemon,
    Phase,
    Problem,
    ProblemKind,
    TreeState,
)
from ish.application.progress import EMBED, READ, Progress
from ish.application.stored import named_trees

# The words of ``no_index()`` around the command that it names.
_RUN = "has no index yet. Run "
_TO_MAKE_ONE = " to make one."


def no_index(
    tree: PurePath,
    *,
    on_a_server: bool = False,
    building: bool = False,
    platform: str = sys.platform,
) -> str:
    """Return what a read of *tree* says when no index of it is stored.

    Every interface shows this text, so a search, a listing, and a check
    name the same command. Only a refresh reads a tree *on_a_server*.
    With *building*, the ish daemon builds the index now, so the text
    asks for no second build. The command quotes the path as the shells of
    *platform* read it.
    """
    if building:
        return f"{tree} has no index yet. The ish daemon builds it now."
    quoted = (
        subprocess.list2cmdline([str(tree)])
        if platform == "win32"
        else shlex.quote(str(tree))
    )
    command = f"ish --refresh {quoted}" if on_a_server else f"ish index {quoted}"
    return f"{tree} {_RUN}{command}{_TO_MAKE_ONE}"


def command_in(text: str) -> str:
    """Return the command that a *text* of ``no_index()`` names, or empty."""
    _tree, names_one, rest = text.partition(_RUN)
    return rest.rpartition(_TO_MAKE_ONE)[0] if names_one else ""


# What a reply says when it reads the index while a refresh of the tree
# runs on a thread. Every chat shows this text.
REFRESHING = (
    "The refresh of the index is not complete. "
    "This answer reads the index as it was before the refresh."
)


def not_refreshed(reason: str) -> str:
    """Return what a reply says when the refresh of its tree failed for *reason*.

    Every chat shows this text. A new refresh tries again.
    """
    return (
        f"The refresh of the index failed: {reason.rstrip('.')}. This answer reads the "
        "index as it was before, which can be out of date."
    )


def newer_division(tree: Path, *, on_a_server: bool = False) -> str:
    """Return why this ish leaves the index of *tree*, which a newer ish divided.

    Only ``--refresh`` asks a server for its files.
    """
    command = "ish --refresh --reindex" if on_a_server else "ish index --reindex"
    return (
        f"A newer ish divided the files of {tree}. This ish leaves the index as "
        f"it is. Update ish, or run: {command} {tree}"
    )


def missing_packages(tree: Path, packages: Collection[str]) -> str:
    """Return why this ish leaves the index of *tree*, which needs *packages*."""
    named = ", ".join(packages)
    return (
        f"This ish has no parser of the package {named}, which the option "
        f"extensions names. An ish with that package made the index of {tree}, "
        "so this ish leaves the index as it is. "
        f"Install {named} beside this ish, or remove it from extensions."
    )


def ago(seconds: float) -> str:
    """Return *seconds* as a short span, such as ``40 s`` or ``3 min``."""
    if seconds < 90:
        return f"{seconds:.0f} s"
    if seconds < 5400:
        return f"{seconds / 60:.0f} min"
    return f"{seconds / 3600:.0f} h"


NOT_ON_RECORD = "not on record"
"""What ``last_check()`` gives when an index has no time of a complete check."""


def last_check(checks: Collection[float | None], now: float) -> str:
    """Return how long ago the last complete check of an index ended.

    *checks* holds ``IndexCatalog.checked()`` of each index that a read takes.
    Of several, give the one checked longest ago. An index with no time counts
    as older than every other one, so ish never calls it fresh. The text names
    no tree and no path, so it also goes to a client over HTTP.

    A clock that went back puts a check in the future. Its age is then 0 s.
    """
    times = [checked for checked in checks if checked is not None]
    if len(times) < len(checks):
        return NOT_ON_RECORD
    return f"{ago(max(0.0, now - min(times)))} ago"


def age_alone(checks: Collection[float | None], now: float) -> str:
    """Return how old an index is, for a client on another machine.

    Name no tree, no process, and no reason, which are for the operator alone.
    """
    return of_age(last_check(checks, now))


def of_age(age: str) -> str:
    """Return the sentence that says *age*, which ``last_check()`` gives."""
    if age == NOT_ON_RECORD:
        return "The index has no complete check on record, so it can be incomplete."
    return f"The index was checked {age}."


RESTART = "To start it again, run: ish daemon restart"

END_BY_HAND = (
    "End it where you started it. When the service runs it, run: ish uninstall service"
)
"""The advice for a daemon that ``ish daemon stop`` and ``restart`` cannot end."""

HELD = (
    "A program holds the lock of the ish daemon, and no daemon answers. ish update "
    "holds it until the update ends. When a daemon holds it, end that one where you "
    "started it. When the service runs it, run: ish uninstall service"
)
"""What a program says of a lock whose holder nobody can name."""

_OLD_SERVICE = (
    "The service starts ish {version}, and this is ish {this}. To let it start this "
    "one, run: ish uninstall service, and then: ish install service"
)


def old_service(version: str, this: str) -> str:
    """Return what a program of the release *this* says of an older service.

    *version* is ``Daemon.old_service``.
    """
    return _OLD_SERVICE.format(version=version, this=this)


_OBSTACLES = {
    "absent": "nobody answers at {path}",
    "denied": "the system does not allow the use of {path}",
    "owner": "{path} belongs to another user",
    "shared": "other users can enter {path}",
    "directory": "{path} is a link or a file, and no directory",
    "long": "the path of the socket is too long: {path}. Set XDG_RUNTIME_DIR to a "
    "shorter directory",
    "locks": "{path} is on a disk that has no file locks. Set XDG_DATA_HOME to a "
    "directory on a local disk",
    "failed": "the system gives an error for {path}",
}
"""What each ``Obstacle`` of the channel says after "because"."""

_ABSENCES = {
    Absence.NONE: "No ish daemon runs.",
    Absence.NEVER: 'No ish daemon runs, and the option daemon is "never", so ish '
    "starts none. To start one in this terminal, run: ish daemon",
    Absence.UNSTARTED: "No ish daemon can start{because}.",
    Absence.UNANSWERED: "This program asked for the start of an ish daemon, and none "
    "answers after {seconds} s. To see why, start one in this terminal: ish daemon",
    Absence.LOST: "The ish daemon{process} closed the connection with no answer.",
    Absence.UNREACHABLE: "An ish daemon runs{process}, and this program cannot reach "
    "it{because}. {advice}",
    Absence.BLOCKED: "This program cannot reach an ish daemon{because}.",
    Absence.SILENT: "An ish daemon runs{process}, and {silence}. {advice}",
    Absence.FULL: "The ish daemon serves the most programs that it takes. "
    "Close one, or try again later.",
    Absence.ELSEWHERE: "The ish daemon writes the indexes in {index}, and this "
    "program reads {own}. Set cache_dir to one directory for both.",
    Absence.NEWER: "The ish daemon{process} runs ish {version}, and this program is "
    "ish {this}, which cannot use it. Start this program again, from the newer ish.",
    Absence.OLD_SERVICE: _OLD_SERVICE,
    Absence.UNLIKE: "The ish daemon{process} runs ish {version}, and this program is "
    "ish {this}, which cannot use it. {advice}",
    Absence.STOPPING: "The ish daemon ends now.",
    Absence.REFUSED: "The ish daemon refused the call: {said}",
    Absence.CLOSED: "This program closed its connection to the ish daemon.",
}


def no_daemon(absent: NoDaemon) -> str:
    """Return why a program got no answer of the ish daemon, and what to do."""
    fields = absent.fields
    if absent.kind is Absence.UNREACHABLE and not fields:
        return HELD
    # Only the pid lets ish end a daemon that does not answer.
    advice = RESTART if "pid" in fields else END_BY_HAND
    parts = {"process": "", "because": "", "advice": advice}
    parts["silence"] = "this program cannot read its answer"
    if "pid" in fields:
        parts["process"] = f" (process {fields['pid']})"
    reason = fields.get("said")
    if "obstacle" in fields:
        reason = _OBSTACLES[fields["obstacle"]].format_map(fields)
    if reason:
        parts["because"] = f", because {reason}"
    if "seconds" in fields:
        parts["silence"] = f"it gave no answer in {fields['seconds']} s"
    return _ABSENCES[absent.kind].format_map({**fields, **parts})


def index_here(tree: Path | str) -> str:
    """Return how a person refreshes the index of *tree* with no daemon."""
    return f"To index in this process, run: ish index --here {tree}"


def not_indexed(absent: NoDaemon, tree: Path, log: Path) -> str:
    """Return why no daemon refreshes the index of *tree*, and what to do.

    *log* is the log file of a daemon that ish starts.
    """
    why = no_daemon(absent).removesuffix(".")
    if absent.kind is Absence.LOST:
        why += f". The log of a daemon that ish starts is {log}"
    return f"{why}. {index_here(tree)}"


AGAIN = "To try again from this terminal, run: ish daemon restart"


def failed_in_the_daemon(why: str) -> str:
    """Return *why* a refresh failed where the environment can be the cause."""
    return (
        f"{why.rstrip('.')}. The ish daemon keeps the environment that it started "
        f"with. {AGAIN}"
    )


def daemon_writes(tree: Path) -> str:
    """Return why a program must not refresh *tree* itself while a daemon answers."""
    return f"The ish daemon writes the indexes. Run: ish index {tree}"


def is_watched(tree: Path) -> str:
    """Return why the index of *tree*, a path of ``watch_trees``, must stay."""
    return f"ish watches {tree}. Run: ish unwatch {tree}"


BEHIND_SECONDS = 120.0
"""How old the last complete check of an index can be before a read names its age."""

HEARD_SECONDS = 120.0
"""How long a read repeats what the daemon does now, or a reason of ``_PASSING``.

A daemon that ended or that answers again says nothing by itself. A program that goes
on reading hears of the daemon again before this time is over.
"""

_PASSING = {
    Absence.NONE,
    Absence.UNANSWERED,
    Absence.LOST,
    Absence.UNREACHABLE,
    Absence.SILENT,
    Absence.FULL,
    Absence.STOPPING,
    Absence.REFUSED,
}
"""Why no daemon answered, where the reason can end while nobody tells this program.

Any other reason, such as the option ``never``, holds until somebody changes it. So
each read gives it, also one of an agent that searches once an hour.
"""


class State(StrEnum):
    """How fresh an index is, the worst one last."""

    CURRENT = "current"
    BEHIND = "behind"
    REFRESHING = "refreshing"
    LEFT = "left"
    """This ish must not write the index."""
    FAILED = "failed"
    HELD = "held"
    """A program beside the daemon writes the index, so the daemon waits for it."""


@dataclass(frozen=True, slots=True)
class Freshness:
    """How fresh the index of a tree is, and what a read of the tree says of it.

    The text of a current index is None, or it is about a source beside the tree or
    about the service.
    """

    state: State = State.CURRENT
    text: str | None = None


@dataclass(frozen=True, slots=True)
class Heard:
    """What the daemon last said of the indexes that a program reads.

    *at* is the time of the answer, in seconds of the wall clock. *absent* says why
    there was none. *service* is the text of ``old_service()``, or None. *missed* is
    the time of the last refresh that somebody asked for and that no daemon did.
    """

    at: float
    states: Mapping[Path, TreeState] = field(default_factory=dict)
    absent: NoDaemon | None = None
    service: str | None = None
    missed: float | None = None


def freshness_of(
    checks: Mapping[Path, float | None],
    heard: Heard | None,
    *,
    beside: Mapping[Path, float | None] | None = None,
    now: float,
    interval: float,
    log: Path,
    text_of: Callable[[Problem], str],
) -> Freshness:
    """Return how fresh the indexes of *checks* are.

    *checks* maps the tree of each to the end of its last complete check. *beside*
    does so for each source beside the tree that the read takes. *heard*
    is None while no daemon was asked, or gave no answer yet. *interval* is the
    seconds between two rounds of the daemon, and *log* its log file. *text_of*
    gives the text of a problem.

    Of several indexes, name the worst one, and of two alike the one checked
    longest ago. The state is that of *checks* alone. A source gives the text only
    when *checks* gives none, so it never hides that the tree itself is old.
    """

    def worst(indexes: Mapping[Path, float | None]) -> Freshness:
        found = Freshness()
        for tree, checked in sorted(indexes.items(), key=lambda one: one[1] or 0.0):
            one = _one_of(tree, checked, heard, now, interval, log, text_of)
            if _RANKS[one.state] > _RANKS[found.state]:
                found = one
        return found

    found = worst(checks)
    said = found.text or worst(beside or {}).text
    if heard is not None and heard.service is not None:
        said = heard.service if said is None else f"{said} {heard.service}"
    return Freshness(found.state, said)


_AS_IT_IS = "This result comes from the index as it is now."

_RANKS = {state: rank for rank, state in enumerate(State)}


def _one_of(
    tree: Path,
    checked: float | None,
    heard: Heard | None,
    now: float,
    interval: float,
    log: Path,
    text_of: Callable[[Problem], str],
) -> Freshness:
    """Return how fresh the index of *tree* is."""
    state = None if heard is None else heard.states.get(tree)
    absent = None if heard is None else heard.absent
    late = heard is not None and now - heard.at > HEARD_SECONDS
    if heard is not None and state is not None:
        # A round ended after the daemon said this.
        ended = checked is not None and checked > heard.at
        failed = (
            state.problem is not None and state.problem.kind is not ProblemKind.LOCK
        )
        if ended or (not failed and late):
            state = None
    age = "" if checked is None else ago(max(0.0, now - checked))
    # A first run that somebody stopped, or an ish that records no check.
    partial = f"The index of {tree} can be incomplete. "
    if state is not None and state.problem is not None:
        return _failed(tree, state.problem, age, text_of)
    if state is not None and state.stage in (READ, EMBED):
        step = str(Progress(state.stage, state.done, state.total, state.reused))
        return Freshness(
            State.REFRESHING,
            f"{'' if age else partial}The ish daemon refreshes the index of {tree}: "
            f"{step[:1].lower()}{step[1:]}. {_AS_IT_IS}",
        )
    if checked is not None and now - checked <= max(BEHIND_SECONDS, interval):
        missed = None if heard is None else heard.missed
        if missed is None or checked > missed:
            return Freshness()
    said = f"The index of {tree} was checked {age} ago." if age else partial.strip()
    if absent is not None and not (late and _can_pass(absent)):
        said += f" {not_indexed(absent, tree, log)}"
    elif state is not None and state.behind:
        first = named_trees(state.behind)
        said += f" The ish daemon refreshes {first} first."
    elif state is not None and (interval > 0 or state.phase is not Phase.IDLE):
        said += " The ish daemon checks it now."
    return Freshness(State.BEHIND, said)


def _can_pass(absent: NoDaemon) -> bool:
    """Return whether the reason in *absent* can end with no word to this program.

    An address where nobody listens can get a daemon. Any other obstacle, such as a
    socket path that is too long, stays until somebody changes it.
    """
    obstacle = absent.fields.get("obstacle", "absent")
    return absent.kind in _PASSING and obstacle == "absent"


def _failed(
    tree: Path, problem: Problem, age: str, text_of: Callable[[Problem], str]
) -> Freshness:
    """Return the state of an index whose last round ended with *problem*."""
    if problem.kind is ProblemKind.LEFT:
        return Freshness(State.LEFT, text_of(problem))
    if problem.kind is ProblemKind.LOCK:
        return Freshness(State.HELD, f"{text_of(problem)} {_AS_IT_IS}")
    stored = f"the index of {age} ago" if age else "an index that can be incomplete"
    said = (
        f"The last refresh of {tree} failed: {text_of(problem).rstrip('.')}. "
        f"This result comes from {stored}."
    )
    if problem.kind in FROM_THE_ENVIRONMENT:
        said += f" {AGAIN}"
    return Freshness(State.FAILED, said)


FROM_THE_ENVIRONMENT = (ProblemKind.EMBEDDER, ProblemKind.SOURCE)
"""The problems whose cause can be the environment that the daemon started with."""


def converted_now(tree: Path | str) -> str:
    """Return what a read of *tree* says while the daemon makes its tables anew.

    *tree* can be the names of several.
    """
    return f"An older ish wrote the index of {tree}. The ish daemon converts it now."

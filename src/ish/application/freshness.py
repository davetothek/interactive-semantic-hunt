"""Write the texts about the age and the state of an index, and about its daemon.

Every interface takes them from here, so a search, a listing, and a check say
one thing in one way. The errors of a store carry their own text, because a
port does not import the application. The short labels of a window are in
``vocabulary.Index``.

The age of an index comes from ``IndexCatalog.checked()``: the end of the last
complete pass over its tree. It needs no server. An index can have no such time.
An ish that keeps none can have made it, or no pass reached its end.
"""

from collections.abc import Collection, Mapping
from pathlib import Path

from ish.application.ports.daemon import Absence, NoDaemon
from ish.application.stored import named_trees


def no_index(
    tree: Path,
    *,
    on_a_server: bool = False,
    building: bool = False,
) -> str:
    """Return what a read of *tree* says when no index of it is stored.

    Every interface shows this text, so a search, a listing, and a check
    name the same command. Only a refresh reads a tree *on_a_server*.
    With *building*, an ``ish-daemon`` builds the index now, so the text
    asks for no second build.
    """
    if building:
        return f"{tree} has no index yet. ish-daemon is building it."
    command = f"ish --refresh {tree}" if on_a_server else f"ish index {tree}"
    return f"{tree} has no index yet. Run {command} to make one."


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
        return "not on record"
    return f"{ago(max(0.0, now - min(times)))} ago"


def not_kept(under: Path, checks: Mapping[Path, float | None], now: float) -> str:
    """Return what a search of *under* says of the indexes below it that it reads.

    The search refreshes none of them, and no ``ish-daemon`` keeps them. *checks*
    maps the tree of each to the end of its last complete check.
    """
    one = len(checks) == 1
    return (
        f"Reading {len(checks)} stored {'index' if one else 'indexes'} under {under} "
        "that no ish-daemon keeps current, without refreshing them: "
        f"{named_trees(list(checks))}. "
        f"Last complete check{'' if one else ' of the oldest'}: "
        f"{last_check(checks.values(), now)}. "
        "Pass --refresh to bring them up to date first."
    )


RESTART = "To start it again, run: ish daemon restart"

END_BY_HAND = "End it where you started it, or run: ish service stop"
"""The advice for a daemon that ``ish daemon stop`` and ``restart`` cannot end."""

HELD = (
    "A program holds the lock of the ish daemon, and no daemon answers. ish update "
    "holds it until the update ends. When a daemon holds it, end that one where you "
    "started it, or run: ish service stop"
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


def not_indexed(absent: NoDaemon, tree: Path, log: Path) -> str:
    """Return why no daemon refreshes the index of *tree*, and what to do.

    *log* is the log file of a daemon that ish starts.
    """
    why = no_daemon(absent).removesuffix(".")
    if absent.kind is Absence.LOST:
        why += f". The log of a daemon that ish starts is {log}"
    return f"{why}. To index in this process, run: ish index --here {tree}"


def failed_in_the_daemon(why: str) -> str:
    """Return *why* a refresh failed where the environment can be the cause."""
    return (
        f"{why.rstrip('.')}. The ish daemon keeps the environment that it started "
        "with. To try again from this terminal, run: ish daemon restart"
    )


def daemon_writes(tree: Path) -> str:
    """Return why a program must not refresh *tree* itself while a daemon answers."""
    return f"The ish daemon writes the indexes. Run: ish index {tree}"


def is_watched(tree: Path) -> str:
    """Return why the index of *tree*, a path of ``watch_trees``, must stay."""
    return f"ish watches {tree}. Run: ish unwatch {tree}"

"""The paths of ``watch_trees``, and the daemon that keeps each one current.

``bootstrap.build_watch_list()`` changes the paths, and
``bootstrap.build_service_manager()`` runs the daemon as a service of the user.

Whether the service is installed comes from the system. What the daemon does
comes from the status files that every client reads, so a daemon that a shell
started shows too.
"""

import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from ish import bootstrap
from ish.application.freshness import ago
from ish.application.keeping import LIST_SECONDS
from ish.application.ports.channel import Unreachable
from ish.interfaces import heartbeat

TAKES_IT = (
    f"The ish daemon reads the list again within {LIST_SECONDS:.0f} s, or after the "
    "refresh that runs now."
)
"""What a person hears after a change of the list, while a daemon runs."""


@dataclass(frozen=True, slots=True)
class Kept:
    """A path, and the live daemon that keeps it current, if one does.

    *outer* is a path around this one that the daemon keeps. Its index can
    leave this folder out. *gone* says that no folder is at the path.
    """

    tree: Path
    status: heartbeat.Status | None
    outer: Path | None = None
    gone: bool = False


def kept(trees: Sequence[Path], now: float | None = None) -> list[Kept]:
    """Return each of *trees* with the live server that keeps it, and the others.

    A server that keeps a tree outside *trees*, such as one a shell
    started, follows them.
    """
    now = time.time() if now is None else now
    live = [s for s in heartbeat.statuses() if s.fresh(now) and heartbeat.alive(s.pid)]
    found = []
    for tree in trees:
        status = next((s for s in live if s.tree == tree), None)
        outer = next((s.tree for s in live if s.tree in tree.parents), None)
        found.append(Kept(tree, status, outer, gone=not tree.is_dir()))
    found += [Kept(s.tree, s) for s in live if s.tree not in trees]
    return found


def watched() -> list[Path]:
    """Return the paths of ``watch_trees`` as they resolve now, each one once."""
    trees = bootstrap.build_watch_list().trees()
    return list(dict.fromkeys(tree.resolve() for tree in trees))


def daemon_runs() -> bool:
    """Return whether an ish daemon runs for this user, also one with no path."""
    try:
        return bootstrap.build_daemon_lock().taken()
    except Unreachable:
        # The disk has no file locks, so ask the status files.
        return any(item.status for item in kept([]))


def describe(item: Kept, now: float) -> str:
    """Return what the daemon does with a path, as part of a line."""
    if item.gone:
        return "no folder is at this path now"
    if item.status is None:
        if item.outer is None:
            return "not kept current"
        return f"inside {item.outer}, which ish-daemon keeps"
    doing = item.status.refreshing or "waiting"
    last = ""
    if item.status.last_finished:
        last = f", last refresh {ago(now - item.status.last_finished)} ago"
    if item.status.left:
        last += ", leaves an index as it is"
    return f"ish-daemon {item.status.pid}, {doing}{last}"

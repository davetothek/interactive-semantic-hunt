"""The trees of ``serve_trees``, which the service of the user keeps current.

The service is ``ish-serve``. It runs ``ish serve`` with no tree, so it keeps
the trees that ``serve_trees`` names. ``bootstrap.build_service_manager()``
gives the manager of the service.

Whether the service is installed comes from the system. Whether a server
runs comes from the status files every client reads, so a server that a
shell started shows too.
"""

import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from ish.application.freshness import ago
from ish.interfaces import heartbeat
from ish.settings import ConfigError, load_settings, user_config_path


@dataclass(frozen=True, slots=True)
class Kept:
    """A tree, and the live server that keeps it current, if one does."""

    tree: Path
    status: heartbeat.Status | None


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
        found.append(Kept(tree, status))
    found += [Kept(s.tree, s) for s in live if s.tree not in trees]
    return found


def served() -> list[Path]:
    """Return the trees ``serve_trees`` names, as absolute paths."""
    return [Path(t).expanduser().resolve() for t in load_settings().serve_trees]


def describe(item: Kept, now: float) -> str:
    """Return one line about a tree: its path, and what its server does."""
    if item.status is None:
        return f"{item.tree}  not kept current"
    doing = item.status.refreshing or "waiting"
    last = ""
    if item.status.last_finished:
        last = f", last refresh {ago(now - item.status.last_finished)} ago"
    if item.status.left:
        last += ", leaves an index as it is"
    return f"{item.tree}  ish-serve {item.status.pid}, {doing}{last}"


def change_trees(add: Sequence[str] = (), remove: Sequence[str] = ()) -> list[Path]:
    """Add and remove trees of ``serve_trees``, and return the trees it names now.

    Write the paths as the person gave them, resolved, so the file reads
    the same on the next run. Keep each tree once.
    """
    from ish.interfaces import config_file

    trees = served()
    for name in add:
        tree = Path(name).expanduser().resolve()
        if not tree.is_dir():
            raise ConfigError(f"{tree} is no folder.")
        if tree not in trees:
            trees.append(tree)
    gone = {Path(name).expanduser().resolve() for name in remove}
    trees = [tree for tree in trees if tree not in gone]
    path = user_config_path()
    if trees:
        config_file.write(path, "serve_trees", [str(tree) for tree in trees])
    else:
        config_file.remove(path, "serve_trees")
    return trees

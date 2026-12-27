"""Write the texts about the age and the state of an index.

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

from ish.application.stored import named_trees


def no_index(
    tree: Path,
    *,
    on_a_server: bool = False,
    building: bool = False,
    keeper: Path | None = None,
) -> str:
    """Return what a read of *tree* says when no index of it is stored.

    Every interface shows this text, so a search, a listing, and a check
    name the same command. Only a refresh reads a tree *on_a_server*.
    With *building*, an ``ish-daemon`` builds the index now, so the text
    asks for no second build. *keeper* is a path that a daemon keeps, and that
    reaches *tree*, but the daemon builds no index of *tree*. ``ish index``
    leaves the tree to it all the same.
    """
    if building:
        return f"{tree} has no index yet. ish-daemon is building it."
    if keeper is not None:
        return (
            f"{tree} has no index yet. ish-daemon keeps {keeper} and builds no index "
            f"for another folder. Stop the daemon, run ish index {tree}, and start the "
            "daemon again."
        )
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

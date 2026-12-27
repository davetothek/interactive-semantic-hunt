"""Decide whether this ish may divide the files of a stored index again.

An index holds the chunking stamp that its files were read under. A refresh
under another stamp reads every file again, so two programs with two stamps
can take one index from each other in turn. This module gives the one rule
that stops them. The program of the lower chunking version leaves the index,
and so does a program that lacks a parser of the index.

Nothing else in a stamp has an order: a limit, the version of a package, or
the digest of the parsers of the user. A program takes the index then.
"""

from collections.abc import Collection, Sequence
from pathlib import Path

# Starts the chunking stamp of a store while a pass reads every file again.
# The store then holds chunks of two divisions, so no settings may match it.
UNFINISHED = "unfinished"

# Starts the part of a stamp that names each package that gives a parser, as
# ``NAME==VERSION`` with commas between.
PACKAGES = "extensions="


class IndexLeft(Exception):
    """Raise when a refresh left an index as it is, because it must not divide it.

    The text says why, and what a person can do. *tree* is the tree of the
    index, which can lie above the folder that was refreshed. A search still
    reads the index.
    """

    def __init__(self, why: str, tree: Path) -> None:
        super().__init__(why)
        self.reasons = {tree: why}


def division_of(stamp: str) -> str:
    """Return the chunking stamp that *stamp* names, also for an unfinished pass."""
    return stamp.split(":", 2)[2] if stamp.startswith(f"{UNFINISHED}:") else stamp


def reason_to_leave(
    own: str,
    stored: str,
    tree: Path,
    *,
    extensions: Sequence[str] = (),
    asked: bool = False,
    on_a_server: bool = False,
) -> str:
    """Return why a program of the stamp *own* leaves an index of *stored*, or "".

    *tree* is the tree of the index, and *extensions* the packages that the
    option of that name gives. *asked* says that a person asked for this
    division with ``--reindex``. That takes the index of a newer ish, and
    never one that needs a package that is not here, because the refresh
    would then remove each file that only the package reads.

    A package that the option does not name is not missing: the person
    took it away. A package that the index does not name gave it no file.
    """
    here = _packages(own)
    missing = [n for n in extensions if n in _packages(stored) and n not in here]
    if missing:
        named = ", ".join(missing)
        return (
            f"This ish has no parser of the package {named}, which the option "
            f"extensions names. An ish with that package made the index of {tree}, "
            "so this ish leaves the index as it is. "
            f"Install {named} beside this ish, or remove it from extensions."
        )
    ours, theirs = _version(own), _version(stored)
    if asked or ours is None or theirs is None or theirs <= ours:
        return ""
    # Only --refresh asks a server for its files.
    command = "ish --refresh --reindex" if on_a_server else "ish index --reindex"
    return (
        f"A newer ish divided the files of {tree}. This ish leaves the index as "
        f"it is. Update ish, or run: {command} {tree}"
    )


def _version(stamp: str) -> int | None:
    """Return the chunking version of *stamp*, or None for a stamp with no number."""
    number = division_of(stamp).partition(":")[0]
    return int(number) if number.isdecimal() else None


def _packages(stamp: str) -> Collection[str]:
    """Return the name of each package that gave a parser to *stamp*."""
    return {
        package.partition("==")[0]
        for part in division_of(stamp).split(":")
        if part.startswith(PACKAGES)
        for package in part.removeprefix(PACKAGES).split(",")
    }

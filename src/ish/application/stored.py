"""Forget a stored index, and sweep the vectors no index references.

Both act on what the catalog lists, never on a walk of the disk. The
tree of an index is often gone, which is the reason to forget it.
"""

import logging
from collections.abc import Callable, Sequence
from pathlib import Path

from ish.application.ports.index_catalog import (
    IndexCatalog,
    IndexEntry,
    RepositoryCheckout,
)

log = logging.getLogger(__name__)

# Delete the vectors of a shared store that no index names. The first
# entry opens the store, and the others are the indexes it asks first.
Prune = Callable[[IndexEntry, Sequence[IndexEntry]], int]


def forget_index(catalog: IndexCatalog, path: Path) -> dict[Path, list[Path]]:
    """Remove the stored index of every tree at or under *path*.

    Return the files removed, by tree. A worktree indexes the subtrees
    that matter, not its top, so the path of a worktree has to reach the
    indexes below it. Raise ``LookupError`` when no index describes a
    tree there. Leave the vectors where they are. A checkout at an older
    commit still needs the vectors of text the main checkout has since
    changed, and a vector costs a second of embedding to make again.
    Sweeping is a separate act, through ``sweep_vectors()``.
    """
    resolved = path.resolve()
    entries = sorted(
        (e for e in catalog.entries() if e.tree.is_relative_to(resolved)),
        key=lambda e: e.tree,
    )
    if not entries:
        raise LookupError(f"No stored index describes {resolved} or a tree under it.")
    removed: dict[Path, list[Path]] = {}
    for entry in entries:
        removed[entry.tree] = catalog.forget(entry)
        log.info(
            "Removed the index of %s: %d file(s).",
            entry.tree,
            len(removed[entry.tree]),
        )
    for repository in sorted({e.repository for e in entries if e.repository}):
        log.info(
            "The vectors stay in %s. Sweep them on purpose with --sweep.",
            catalog.shared_store_for(repository),
        )
    return removed


def sweep_vectors(
    catalog: IndexCatalog,
    path: Path,
    identity_of: Callable[[Path], RepositoryCheckout],
    prune: Prune,
) -> int:
    """Delete the vectors no index of the repository of *path* references.

    Return how many went. Raise ``LookupError`` when no index belongs to
    that repository, or, outside one, when no index describes the tree.
    Every index of the repository is asked first, those whose tree is
    gone included, so nothing an index still names is taken. Measured
    on one firmware tree, the vectors no index referenced were what a
    worktree at an older commit reused: sweeping them took its reuse
    from 100 % to 87 %. Hence a sweep happens only when asked for.
    """
    resolved = path.resolve()
    known = catalog.entries()
    repository, _checkout = identity_of(resolved)
    if repository is None:
        members = [e for e in known if e.tree == resolved]
        if not members:
            raise LookupError(
                f"No stored index describes {resolved}, and it is in no repository."
            )
    else:
        members = [e for e in known if e.repository == repository]
        if not members:
            raise LookupError(
                f"No stored index belongs to the repository of {resolved}."
            )
    keeper, *others = members
    swept = prune(keeper, others)
    log.info("Swept %d vector(s) no index references.", swept)
    return swept

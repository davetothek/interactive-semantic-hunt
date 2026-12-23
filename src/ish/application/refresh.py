"""Decide which stored trees a refresh visits, in what order, and visit each.

A search of a parent reads the indexes beneath it and writes to none,
because choosing one to write to would be wrong. Refreshing therefore
means visiting each tree in turn, each with a search of its own.
"""

import logging
from collections.abc import Callable, Collection, Mapping
from pathlib import Path

from ish.application.files import Files
from ish.application.ports.index_catalog import IndexCatalog, RepositoryCheckout
from ish.application.ports.vector_store import StoreBusy
from ish.application.progress import REFRESH, Progress, ProgressCallback
from ish.application.search import Search
from ish.application.stored import covering, indexes_for, named_trees

log = logging.getLogger(__name__)

# Open the search that refreshes one tree, given the repository and the
# checkout its index records, or None when the plan knows none.
OpenSearch = Callable[[Path, RepositoryCheckout | None], Search]


def plan(
    catalog: IndexCatalog,
    resolved: Path,
    files: Files,
    identity_of: Callable[[Path], RepositoryCheckout],
    has_own_config: Callable[[Path], bool],
    *,
    checkouts: bool,
    create: bool,
) -> tuple[list[Path], dict[Path, RepositoryCheckout]]:
    """Return the trees a refresh of *resolved* visits, and what each index records.

    Visit every stored index a search of *resolved* reads. With
    *checkouts*, visit the indexes of every other checkout of the
    repository of *resolved* as well, wherever on disk they are. One
    server then keeps a repository current, its worktrees included.

    Visit each place of the ``sources`` option next, and the tree of
    each source on a server last, because a search reads each of them
    beside its own. A folder of names visits the sources and places in
    it alone, and reads no catalog and asks no repository.

    Visit only the indexes that are stored, unless *create* asks: a tree
    with no index is not visited otherwise. With *create*, add
    *resolved* itself when nothing below it is stored, or when it has a
    config file of its own: such a tree is a tree, not a folder of
    indexes, so it keeps an index of its own beside those below it.
    """
    if files.virtual(resolved) and files.mount_of(resolved) is None:
        return files.held_by(resolved), {}
    known = catalog.entries()
    identity = identity_of(resolved)
    entries = indexes_for(known, resolved, identity)
    if checkouts and identity[0] is not None:
        visited = {e.tree for e in entries}
        entries += [
            e
            for e in known
            if e.present and e.repository == identity[0] and e.tree not in visited
        ]
    identities = {e.tree: (e.repository, e.checkout) for e in entries}
    local = sorted(t for t in identities if files.mount_of(t) is None)
    if create and (not local or (resolved not in local and has_own_config(resolved))):
        local = sorted([resolved, *local])
    elif not local and covering(known, resolved, identity[1]) is not None:
        # The search of the tree refreshes the index above it.
        local = [resolved]
    trees = [
        *local,
        *(t for t in files.places if t not in local),
        *(t for t in files.roots if t not in local),
    ]
    if not create:
        present = {e.tree for e in known if e.present}
        trees = [t for t in trees if t in local or t in present]
    return trees, identities


def refresh_trees(
    trees: list[Path],
    identities: Mapping[Path, RepositoryCheckout],
    files: Files,
    open_search: OpenSearch,
    on_progress: ProgressCallback | None = None,
    kept: Collection[Path] = (),
) -> list[Path]:
    """Bring the index of each of *trees* up to date, in order. Return those refreshed.

    Visit no tree of *kept*: another process keeps it current, and a
    second walk beside it would embed the same files again. A server
    that is down, one that sends more than the memory holds, or an index
    another process fills, stops the tree of that server alone, and the
    other trees still come up to date. Leave out of the result such a
    tree, and a place that is not there.
    """
    left = [tree for tree in trees if tree in kept]
    if left:
        log.info("ish-serve keeps %s current. Leaving them out.", named_trees(left))
        trees = [tree for tree in trees if tree not in kept]
    refreshed: list[Path] = []
    for number, tree in enumerate(trees, start=1):
        if tree in files.places and not tree.is_dir():
            log.warning("Cannot refresh %s: it is not a directory.", tree)
            continue
        log.info("Refreshing the index for %s", tree)
        within = None
        if on_progress is not None:
            within = placed(on_progress, tree, number, len(trees))
            within(Progress(REFRESH))
        on_a_server = files.mount_of(tree) is not None
        try:
            search = open_search(tree, identities.get(tree))
        except StoreBusy as exc:
            if not on_a_server:
                raise
            log.warning("Cannot refresh %s: %s", files.url_of(tree), exc)
            continue
        try:
            search.build_index(tree, within)
        except OSError as exc:
            if not on_a_server:
                raise
            log.warning("Cannot refresh %s: %s", files.url_of(tree), exc)
            continue
        except MemoryError:
            # The error often has no text of its own.
            if not on_a_server:
                raise
            log.warning("Cannot refresh %s: out of memory", files.url_of(tree))
            continue
        finally:
            search.close()
        refreshed.append(tree)
    return refreshed


def placed(
    report: ProgressCallback, tree: Path, number: int, count: int
) -> ProgressCallback:
    """Return *report*, told which tree of how many each step belongs to.

    A count of files says nothing about which tree they are in, and a
    refresh walks several.
    """

    def within(step: Progress) -> None:
        report(step.within(tree, number, count))

    return within

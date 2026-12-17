"""Decide which stored indexes a search reads, a forget removes, and a sweep asks.

Each decision acts on what the catalog lists, never on a walk of the
disk. A caller lists the entries once and passes them to each function,
because each entry costs one read of an index file.
"""

import logging
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path

from ish.application.files import Files
from ish.application.index import no_index
from ish.application.ports.index_catalog import (
    IndexCatalog,
    IndexEntry,
    RepositoryCheckout,
)
from ish.application.ports.vector_store import (
    StoreBusy,
    Stores,
    VectorReader,
    VectorStore,
)

log = logging.getLogger(__name__)


# How many trees a warning names before it counts the rest.
NAMED_TREES = 3


def named_trees(trees: Sequence[Path]) -> str:
    """Return the first trees of *trees* by name, and a count of the rest."""
    shown = ", ".join(str(tree) for tree in trees[:NAMED_TREES])
    rest = len(trees) - NAMED_TREES
    return f"{shown}, and {rest} more" if rest > 0 else shown


def below(entries: Sequence[IndexEntry], path: Path) -> list[IndexEntry]:
    """Return each entry whose tree is present at or below *path*."""
    wanted = path.resolve()
    return [
        e
        for e in entries
        if e.present and (e.tree == wanted or wanted in e.tree.parents)
    ]


def covering(
    entries: Sequence[IndexEntry], path: Path, checkout: Path | None = None
) -> IndexEntry | None:
    """Return the entry of the nearest stored index whose tree contains *path*.

    Asking about a directory inside an indexed tree should read what is
    already there, rather than building a second index for it. Prefer
    the closest ancestor, which describes the path best.

    A worktree kept under the main checkout lies inside its tree and is
    another checkout all the same. Name the *checkout* of *path*, and an
    index of another checkout does not cover it.
    """
    wanted = path.resolve()
    best: IndexEntry | None = None
    for entry in entries:
        if not entry.present or entry.tree not in wanted.parents:
            continue
        if (
            checkout is not None
            and entry.checkout is not None
            and entry.checkout != checkout
        ):
            continue
        if best is None or len(entry.tree.parts) > len(best.tree.parts):
            best = entry
    return best


def indexes_for(
    entries: Sequence[IndexEntry], path: Path, identity: RepositoryCheckout
) -> list[IndexEntry]:
    """Return the stored indexes a search of *path* reads.

    Take every index whose tree sits at or below *path*, except the
    indexes of another checkout of the same repository. A worktree kept
    under the main checkout, as ``.claude/worktrees/`` keeps them, would
    otherwise join every search of the main tree and answer with the
    same chunk once more for each checkout. An index of another
    repository inside the tree, such as a submodule, stays: it holds
    other text. A path inside no checkout reads them all, and the reader
    shows each chunk once.

    *identity* is the repository and the checkout *path* belongs to.
    """
    found = below(entries, path)
    repository, checkout = identity
    if checkout is None:
        return found
    return [
        e
        for e in found
        if e.checkout is None or e.checkout == checkout or e.repository != repository
    ]


def stored_trees(
    entries: Sequence[IndexEntry],
    root: Path,
    identity: RepositoryCheckout,
    *,
    federate: bool,
) -> dict[Path, Path | None]:
    """Return each stored tree a search of *root* reads, with its repository.

    Take the stored indexes a search of *root* reads. With none, take
    *root* itself, whose index a search reads or a build writes. A
    caller asks which of them a server keeps current. With *federate*
    off, a search reads *root* alone.
    """
    resolved = root.resolve()
    own = {resolved: identity[0]}
    if not federate:
        return own
    found = {e.tree: e.repository for e in indexes_for(entries, resolved, identity)}
    return found or own


def sources_beside(
    entries: Sequence[IndexEntry],
    resolved: Path,
    files: Files,
    *,
    federate: bool,
) -> dict[Path, Path]:
    """Return the index of each named source that a search of *resolved* adds.

    Map the tree of each source to its index file. A search of the disk
    reads each source and place of *files* that has an index, beside
    its own, except a place that holds *resolved*: the search asked for
    a part of it. A search of a folder of names reads each source and
    place in the folder. A search inside a tree on a server reads that
    tree alone, and a search with *federate* off reads no index but its
    own. The search, its status, and its filter all ask here, so they
    name the same indexes.
    """
    if not federate or files.mount_of(resolved) is not None:
        return {}
    if files.virtual(resolved):
        wanted = set(files.held_by(resolved))
    else:
        wanted = {
            root
            for root in files.named
            if not (root == resolved or root in resolved.parents)
        }
    return {e.tree: e.path for e in entries if e.present and e.tree in wanted}


def select_stores(
    catalog: IndexCatalog,
    resolved: Path,
    files: Files,
    identity_of: Callable[[Path], RepositoryCheckout],
    stores: Stores,
    *,
    identity: RepositoryCheckout | None,
    federate: bool,
    create: bool,
    kept: Collection[Path],
    refreshed: bool,
    known: Sequence[IndexEntry] | None = None,
) -> tuple[VectorStore | None, VectorReader]:
    """Open what a search of *resolved* reads, and what a refresh of it writes.

    Return the writable index of the named tree, or None when no index
    may be written, beside the reader a search consults. The reader
    holds the writable index too when there is one, so closing the
    reader releases everything.

    List the catalog once, unless the caller gives *known*, a
    listing it already holds. *identity* is the repository and the
    checkout of *resolved*, when the caller knows them. *identity_of*
    asks for them otherwise, and for a tree whose index records none.
    *kept* names the trees that another process keeps current, so a
    read of several warns only of the others. *refreshed* says that a
    refresh has just run, so the indexes read are current. *files*
    names the trees on a server. A search of the disk reads the stored
    index of each beside its own.

    Open the index of the named tree only when it exists, unless
    *create* asks for a new one. A read of a tree with no index then
    writes no file, and its reader holds nothing.
    """
    if known is None:
        known = catalog.entries()
    checkout = None if identity is None else identity[1]
    entries = (
        indexes_for(
            known,
            resolved,
            identity_of(resolved) if identity is None else identity,
        )
        if federate
        else []
    )
    existing = {entry.tree: entry.path for entry in entries}
    recorded = {entry.tree: entry for entry in known}
    beside = {
        tree: path
        for tree, path in sources_beside(
            known, resolved, files, federate=federate
        ).items()
        if tree not in existing
    }
    # A tree on a server belongs to no repository of this machine, so
    # git is never asked about its root.
    scopes: dict[Path, RepositoryCheckout] = dict.fromkeys(
        [t for t in [resolved, *beside, *existing] if files.mount_of(t)],
        (None, None),
    )

    def scope_of(tree: Path) -> RepositoryCheckout:
        # An index records the repository and the checkout it belongs
        # to. Ask git only for a tree that has not recorded them.
        entry = recorded.get(tree)
        if entry is not None and entry.repository is not None:
            return entry.repository, entry.checkout
        return identity_of(tree)

    def open_index(path: Path, tree: Path) -> VectorStore:
        # The vectors of a repository live in one shared store, which
        # every index of the repository attaches, and a sweep of that
        # store asks every sibling index before it deletes anything.
        if tree not in scopes:
            scopes[tree] = scope_of(tree)
        repository, _checkout = scopes[tree]
        shared = None
        siblings: list[Path] = []
        if repository is not None:
            shared = catalog.shared_store_for(repository)
            siblings = [
                e.path for e in known if e.repository == repository and e.path != path
            ]
        return stores.open(path, tree, scopes[tree], shared, siblings)

    def opened(places: Mapping[Path, Path]) -> list[tuple[Path, VectorReader]]:
        # One index under a writer must not stop a search of the others.
        # Name it: fewer results otherwise read as an index that holds
        # less than it does.
        found: list[tuple[Path, VectorReader]] = []
        for tree, db in places.items():
            try:
                found.append((tree, open_index(db, tree)))
            except StoreBusy as exc:
                log.warning("%s Leaving it out of this search.", exc)
        return found

    def joined(
        readers: Sequence[tuple[Path, VectorReader]], *, federated: bool = False
    ) -> VectorReader:
        # Return the one reader, or a reader of them all as one. With
        # *federated*, return a reader of them all even for one reader.
        if len(readers) == 1 and not federated:
            return readers[0][1]
        read = [tree for tree, _store in readers]
        return stores.federate(
            [store for _tree, store in readers],
            [scopes.get(tree, (None, None)) for tree in read],
            disjoint=not nests(read),
        )

    # Write to the index of the named tree. Build one only when the
    # caller asks and nothing below already covers the search, so asking
    # about a parent of several indexes reads them rather than starting
    # a new one. A folder of names is no tree, so it has no index of its
    # own.
    primary = None
    folder = files.virtual(resolved) and files.mount_of(resolved) is None
    if folder and not existing and not beside:
        # Nothing in the folder holds an index yet. Say so, as an
        # empty answer otherwise reads as a search that found nothing.
        log.warning("%s", no_index(resolved, on_a_server=True))
        return None, joined([], federated=True)
    if not folder and (resolved in existing or not existing):
        cover = None if existing else covering(known, resolved, checkout)
        if cover is not None:
            log.info(
                "Reading the index for %s, which already covers %s",
                cover.tree,
                resolved,
            )
            store = open_index(cover.path, cover.tree)
            return store, joined([(cover.tree, store), *opened(beside)])
        own = catalog.path_for(resolved)
        if create or own.exists():
            primary = open_index(own, resolved)

    others = opened({t: db for t, db in existing.items() if t != resolved})
    others += opened(beside) if folder else []
    if primary is None and not others and (existing or folder):
        # Every index this search was going to read is held.
        raise StoreBusy(f"Another process holds every index under {resolved}.")
    stale = [tree for tree, _reader in others if tree not in kept]
    if primary is None and stale and not refreshed:
        # Nothing here may be written, so a search reads whatever the
        # indexes below already hold. Say so: a stale answer and a fresh
        # one look the same. Stay quiet when a refresh has just run,
        # which is the very thing the warning asks for, and name only
        # the trees that no server keeps current.
        log.warning(
            "Reading %d stored %s under %s that no ish-serve keeps "
            "current, without refreshing them: %s. "
            "Pass --refresh to bring them up to date first.",
            len(stale),
            "index" if len(stale) == 1 else "indexes",
            resolved,
            named_trees(stale),
        )
    mine = [] if primary is None else [(resolved, primary)]
    readers = [*mine, *others, *([] if folder else opened(beside))]
    if others:
        log.info("Searching %d indexes under %s", len(readers), resolved)
    # A search of the indexes below a tree always reads them as one, so
    # it keeps the scope of each even when only one index is left.
    return primary, joined(readers, federated=bool(others))


def nests(trees: Sequence[Path]) -> bool:
    """Return True when one of *trees* sits inside another.

    Only then can two indexes hold the same chunk, which is what makes
    a count of the lot cost a listing of the lot.
    """
    return any(
        inner != outer and outer in inner.parents for inner in trees for outer in trees
    )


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

"""Open the stored indexes a search reads, and the one a refresh writes.

The rules of which stored index a search reads live in
``ish.application.stored``. This module applies them to one listing of
the catalog and opens the stores.
"""

import logging
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from ish.application.files import Files
from ish.application.freshness import no_index
from ish.application.ports.index_catalog import (
    IndexCatalog,
    IndexEntry,
    RepositoryCheckout,
)
from ish.application.ports.vector_store import (
    StoreBusy,
    Stores,
    StoreUnreadable,
    VectorReader,
    VectorStore,
)
from ish.application.refresh import note_not_ours
from ish.application.stored import (
    Takes,
    covered_by,
    indexes_for,
    recorded_scope,
    sources_beside,
    together,
)

log = logging.getLogger(__name__)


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
    reads: bool,
    takes: Takes,
    known: Sequence[IndexEntry] | None = None,
    on_unread: Callable[[StoreUnreadable], None] = lambda _exc: None,
) -> tuple[VectorStore | None, VectorReader]:
    """Open what a search of *resolved* reads, and what a refresh of it writes.

    Return the writable index of the named tree, or None when no index
    may be written, beside the reader a search consults. The reader
    holds the writable index too when there is one, so closing the
    reader releases everything.

    Open to write only the index that a refresh of *resolved* writes: its own,
    or the one that covers it. Open each other index to read. With *reads*, the
    caller refreshes nothing, so open that one to read too. Raise
    ``StoreUnwritable`` for an index that a refresh may not write.

    List the catalog once, unless the caller gives *known*, a
    listing it already holds. *identity* is the repository and the
    checkout of *resolved*, when the caller knows them. *identity_of*
    asks for them otherwise, and for a tree whose index records none.
    *files* names the trees on a server. A search of the disk reads the stored
    index of each beside its own. *takes* is that of ``stored.describes()``.

    Open the index of the named tree only when it exists, unless
    *create* asks for a new one. A read of a tree with no index then
    writes no file, and its reader holds nothing.

    Leave out an index that this ish cannot read while another index answers.
    Warn of it once in a process, and give *on_unread* its error. Raise
    ``StoreUnreadable`` when none answers. Raise it too when *create* asks for a
    refresh of that index.
    """
    if known is None:
        known = catalog.entries()
    if identity is None:
        identity = identity_of(resolved) if federate else (None, None)
    entries = indexes_for(known, resolved, identity) if federate else []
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
        entry = recorded.get(tree)
        if entry is None:
            return identity_of(tree)
        return recorded_scope(entry, identity_of)

    def shared_of(tree: Path) -> Path | None:
        # The vectors of a repository live in one shared store, which
        # every index of the repository attaches.
        if tree not in scopes:
            scopes[tree] = scope_of(tree)
        repository, _checkout = scopes[tree]
        return None if repository is None else catalog.shared_store_for(repository)

    def open_to_write(path: Path, tree: Path) -> VectorStore:
        # A sweep of the shared store asks every sibling index before it
        # deletes anything.
        shared = shared_of(tree)
        repository, _checkout = scopes[tree]
        siblings = [
            e.path
            for e in known
            if repository is not None and e.repository == repository and e.path != path
        ]
        return stores.open(path, tree, scopes[tree], shared, siblings)

    unread: list[StoreUnreadable] = []

    def checked(
        readers: list[tuple[Path, VectorReader]],
    ) -> list[tuple[Path, VectorReader]]:
        # Name each index that the search leaves out. With no other index, one
        # error says it, and no warning before it.
        if unread and not readers:
            raise together(unread)
        for exc in unread:
            note_not_ours(exc)
            # A caller keeps the error. The traceback of it, or of the error
            # that led to it, holds the readers of this search open.
            exc.__cause__ = exc.__context__ = None
            on_unread(exc.with_traceback(None))
        return readers

    def opened(places: Mapping[Path, Path]) -> list[tuple[Path, VectorReader]]:
        # One index under a writer, or that nobody here can read, must not stop
        # a search of the others. Name it: fewer results otherwise read as an
        # index that holds less than it does.
        found: list[tuple[Path, VectorReader]] = []
        for tree, db in places.items():
            try:
                found.append((tree, stores.read(db, tree, shared_of(tree))))
            except StoreBusy as exc:
                log.warning("%s Leaving it out of this search.", exc)
            except StoreUnreadable as exc:
                unread.append(exc)
        return found

    def opened_own(
        path: Path, tree: Path
    ) -> tuple[VectorStore | None, list[tuple[Path, VectorReader]]]:
        # Return what a refresh writes, and what a search reads of it. Both are
        # empty for an index that nobody here can read. The indexes that a
        # search reads with it can still answer.
        try:
            if reads:
                return None, [(tree, stores.read(path, tree, shared_of(tree)))]
            store = open_to_write(path, tree)
        except StoreUnreadable as exc:
            if create:
                raise
            unread.append(exc)
            return None, []
        return store, [(tree, store)]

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
    primary, mine = None, []
    folder = files.virtual(resolved) and files.mount_of(resolved) is None
    if folder and not existing and not beside:
        # Nothing in the folder holds an index yet. Say so, as an
        # empty answer otherwise reads as a search that found nothing.
        log.warning("%s", no_index(resolved, on_a_server=True))
        return None, joined([], federated=True)
    if not folder and (resolved in existing or not existing):
        cover = covered_by(
            known, resolved, identity, files, federate=federate, takes=takes
        )
        if cover is not None:
            log.info(
                "Reading the index for %s, which already covers %s",
                cover.tree,
                resolved,
            )
            store, above = opened_own(cover.path, cover.tree)
            return store, joined(checked([*above, *opened(beside)]))
        own = catalog.path_for(resolved)
        if create or own.exists():
            primary, mine = opened_own(own, resolved)

    others = opened({t: db for t, db in existing.items() if t != resolved})
    others += opened(beside) if folder else []
    if not mine and not others and (existing or folder) and not unread:
        # Every index this search was going to read is held.
        raise StoreBusy(f"Another process holds every index under {resolved}.")
    readers = checked([*mine, *others, *([] if folder else opened(beside))])
    if others:
        log.info(
            "Searching %d %s under %s",
            len(readers),
            "index" if len(readers) == 1 else "indexes",
            resolved,
        )
    # A search of the indexes below a tree always reads them as one, so
    # it keeps the scope of each even when only one index is left.
    return primary, joined(readers, federated=bool(others))


def nests(trees: Sequence[Path]) -> bool:
    """Return True when one of *trees* sits inside another.

    Only then can two indexes hold a file under one path, which is what
    makes a count of the lot cost a listing of the lot.
    """
    return any(
        inner != outer and outer in inner.parents for inner in trees for outer in trees
    )

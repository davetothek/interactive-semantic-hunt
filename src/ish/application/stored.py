"""Decide which stored indexes a search reads, a forget removes, and a sweep asks.

Each decision acts on what the catalog lists, never on a walk of the
disk. A caller lists the entries once and passes them to each function,
because each entry costs one read of an index file.
"""

import logging
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from functools import partial
from pathlib import Path

from ish.application.files import Files
from ish.application.ports.index_catalog import (
    IndexCatalog,
    IndexEntry,
    RepositoryCheckout,
)
from ish.application.ports.vector_store import (
    StoreTooNew,
    StoreTooOld,
    StoreUnreadable,
)
from ish.domain.chunk import Chunk

log = logging.getLogger(__name__)


# How many trees a warning names before it counts the rest.
NAMED_TREES = 3


def named_trees(trees: Sequence[Path]) -> str:
    """Return the first trees of *trees* by name, and a count of the rest."""
    shown = ", ".join(str(tree) for tree in trees[:NAMED_TREES])
    rest = len(trees) - NAMED_TREES
    return f"{shown}, and {rest} more" if rest > 0 else shown


def together(each: Sequence[StoreUnreadable]) -> StoreUnreadable:
    """Return one error for *each* index that a search cannot read.

    Name the indexes of a newer ish in one sentence, and those of an older ish in
    another. There can be many, and the way out is the same.
    """
    if len(each) == 1:
        return each[0]
    said: list[StoreUnreadable] = []
    for kind in (StoreTooNew, StoreTooOld):
        trees = [t for exc in each if isinstance(exc, kind) for t in exc.reasons]
        if trees:
            said.append(kind(named_trees(trees)))
    said += [e for e in each if not isinstance(e, StoreTooNew | StoreTooOld)]
    found = said[0]
    if len(said) > 1:
        found = StoreUnreadable(" ".join(str(exc) for exc in said), {})
    found.reasons = {t: why for exc in each for t, why in exc.reasons.items()}
    return found


def below(entries: Sequence[IndexEntry], path: Path) -> list[IndexEntry]:
    """Return each entry whose tree is present at or below *path*."""
    wanted = path.resolve()
    return [
        e
        for e in entries
        if e.present and (e.tree == wanted or wanted in e.tree.parents)
    ]


Takes = Callable[[Path, Path | None, Path], bool]
"""Whether a walk of a tree takes the top of another repository in it as a whole.

The first two are the tree and the top of its checkout. The options of that tree
decide.
"""


def takes_none(_tree: Path, _checkout: Path | None, _folder: Path) -> bool:
    """Take no other repository. It is the ``Takes`` for a place of ``sources``.

    A search of another tree reads a place from an index of exactly that place. So
    a place in a submodule needs an index of its own, also when the index around it
    holds the same files. The refresh of such an index must write to it.
    """
    return False


def describes(
    tree: Path, outer: RepositoryCheckout, inner: RepositoryCheckout, takes: Takes
) -> bool:
    """Return True when an index of *tree* describes a path of *inner* inside it.

    *outer* and *inner* are the repository and the checkout of the tree and of the
    path. A tree in no checkout describes each path inside it, and so does a tree
    of the same checkout. A path in no known checkout can be in another one, so a
    tree of a checkout does not describe it.

    A worktree kept under the main checkout is another checkout of the same
    repository, at a commit of its own. The index of the main checkout does not
    describe it, also when it holds its files. A checkout with no repository on
    record counts as such a worktree.

    A submodule, or a clone inside the tree, is another repository. Ask *takes*
    about the top of it. When the tree takes it, each folder of it is a folder of
    the tree, also one that the index does not hold yet or that a pattern leaves
    out. When the tree takes a part of it, or nothing, it is a tree of its own.
    """
    repository, checkout = inner
    if outer[1] in (None, checkout):
        return True
    if checkout is None or None in (repository, outer[0]) or repository == outer[0]:
        return False
    if tree.is_relative_to(checkout):
        # The index records a repository from before the inner one came around it.
        return True
    # Git can spell the checkout in another way than the tree, which says nothing.
    return checkout.is_relative_to(tree) and takes(tree, outer[1], checkout)


def above(entries: Sequence[IndexEntry], path: Path) -> list[IndexEntry]:
    """Return each entry whose tree is present and contains *path*, the nearest first.

    It is empty for most paths. So ask it before git names the checkout of *path*,
    which costs a process.
    """
    wanted = path.resolve()
    found = [e for e in entries if e.present and e.tree in wanted.parents]
    return sorted(found, key=lambda e: len(e.tree.parts), reverse=True)


def covering(
    entries: Sequence[IndexEntry],
    path: Path,
    checkout: Path | None = None,
    *,
    repository: Path | None = None,
    takes: Takes,
) -> IndexEntry | None:
    """Return the entry of the nearest stored index that describes *path*.

    Asking about a directory inside an indexed tree should read what is
    already there, rather than building a second index for it. Prefer
    the closest ancestor, which describes the path best.

    ``describes()`` decides for each tree that contains the path, by the
    *checkout* and the *repository* of the path, and by *takes*. For a path in no
    known checkout, take the nearest of these trees.
    """
    for entry in above(entries, path):
        outer, inner = (entry.repository, entry.checkout), (repository, checkout)
        if checkout is None or describes(entry.tree, outer, inner, takes):
            return entry
    return None


def covered_by(
    entries: Sequence[IndexEntry],
    path: Path,
    identity: RepositoryCheckout,
    files: Files,
    *,
    federate: bool,
    takes: Takes,
) -> IndexEntry | None:
    """Return the entry above *path* that a search of it reads and writes.

    Return None when *path* has an index of its own, or one below it,
    because a search then reads those. With *federate* off, a search
    looks for none below it. *identity* is the repository and the checkout
    of *path*, and *takes* is that of ``describes()``.

    The root of a tree on a server sits in the directory of the indexes,
    which can be inside an indexed tree such as a home directory. *files*
    tells such a path, and only an index of its own source covers it.
    """
    wanted = path.resolve()
    if any(e.present and e.tree == wanted for e in entries):
        return None
    if federate and indexes_for(entries, wanted, identity):
        return None
    mount = files.mount_of(wanted)
    if mount is not None:
        entries = [e for e in entries if e.tree.is_relative_to(mount)]
    repository, checkout = identity
    return covering(entries, wanted, checkout, repository=repository, takes=takes)


def owner(
    entries: Sequence[IndexEntry],
    path: Path,
    identity: RepositoryCheckout,
    files: Files,
    *,
    federate: bool,
    takes: Takes,
) -> Path:
    """Return the tree whose index holds the text of *path*, or *path* for none.

    It is *path* itself when *path* has an index, and else the nearest
    indexed tree above it. The config files of the owner decide what that
    index holds, so each read and each refresh of *path* takes them.

    With *federate*, it is *path* itself too when an index lies below
    *path*. A search then reads the indexes below and not the one above, so
    the files of that one do not count.
    """
    cover = covered_by(entries, path, identity, files, federate=federate, takes=takes)
    return path.resolve() if cover is None else cover.tree


def recorded_scope(
    entry: IndexEntry, identity_of: Callable[[Path], RepositoryCheckout]
) -> RepositoryCheckout:
    """Return the repository and the checkout that the index of *entry* belongs to.

    An index records both. Ask *identity_of* for a tree that records none,
    because it can be in a repository since then.
    """
    if entry.repository is not None:
        return entry.repository, entry.checkout
    return identity_of(entry.tree)


def indexes_for(
    entries: Sequence[IndexEntry], path: Path, identity: RepositoryCheckout
) -> list[IndexEntry]:
    """Return the stored indexes a search of *path* reads.

    Take every index whose tree sits at or below *path*, except the
    indexes of another checkout of the same repository. A worktree kept
    under the main checkout, as ``.claude/worktrees/`` keeps them, would
    otherwise join every search of the main tree and answer with the
    same chunk once more for each checkout. An index of another
    repository inside the tree, such as a submodule, stays, because the
    index of the tree can leave out its files. A path inside no checkout
    reads them all. The reader shows each chunk once.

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


def text_trees(
    entries: Sequence[IndexEntry],
    resolved: Path,
    identity: RepositoryCheckout,
    files: Files,
    *,
    federate: bool,
    takes: Takes,
) -> list[Path]:
    """Return the tree of each index a search of *resolved* takes a chunk from.

    Take the indexes at or below *resolved*, or the one above it, and
    those of the sources beside it. ``text_tree()`` picks the one that a
    file belongs to.
    """
    own = indexes_for(entries, resolved, identity) if federate else []
    cover = covered_by(
        entries, resolved, identity, files, federate=federate, takes=takes
    )
    beside = sources_beside(entries, resolved, files, federate=federate)
    return [*(e.tree for e in own), *([cover.tree] if cover else []), *beside]


def newer_trees(
    entries: Sequence[IndexEntry],
    resolved: Path,
    identity: RepositoryCheckout,
    files: Files,
    *,
    federate: bool,
    takes: Takes,
) -> list[Path]:
    """Return the trees whose index a search of *resolved* must leave out.

    A newer ish wrote each of these indexes, so no store of this ish opens
    one. The search still reads the others.
    """
    read = text_trees(
        entries, resolved, identity, files, federate=federate, takes=takes
    )
    return [e.tree for e in entries if e.newer and e.tree in (resolved, *read)]


def text_tree(trees: Sequence[Path], path: Path, root: Path) -> Path:
    """Return the outermost of *trees* that holds *path*, or *root* for none.

    The includes of *path* stay in that tree when a session reads its
    text again. One file can be in the index of a tree and in the index
    of a tree inside it, and a chunk does not say which one gave it. The
    outermost tree gives the same text on each read. That text can hold
    an include that the chunk of the inner index leaves as written.
    """
    return min(holding(trees, path), key=lambda tree: len(tree.parts), default=root)


def rules_trees(
    catalog: IndexCatalog,
    trees: Sequence[Path],
    path: Path,
    chunk: Chunk | None = None,
) -> list[Path]:
    """Return each of *trees* that holds *path*, in the order to read its text by.

    The config files of a tree decide how its index divided a file. A file can
    lie in a tree and in a tree inside it, and each index can leave out what
    the other one holds. So ask *catalog*. First comes the tree whose index
    holds *chunk*, or else a chunk at its lines, because a source of a kept chat
    names no kind. With neither, or with no *chunk*, take the one that holds
    another chunk of the file. So a source of a kept chat, and a line of a list
    of results, read as the outermost tree does when both hold such a chunk.

    When several do, take the outermost, as ``text_tree()`` does. A search of
    that tree refreshes its index, and the index inside can be older than its
    config. The others follow, the outermost first.
    """
    found = sorted(holding(trees, path), key=lambda tree: len(tree.parts))
    whole = () if chunk is None else chunk.identity
    for part in dict.fromkeys((whole, whole[:2], ())):
        for tree in found:
            if catalog.holds(tree, path, part):
                return [tree, *(other for other in found if other != tree)]
    return found


def holding(trees: Sequence[Path], path: Path) -> list[Path]:
    """Return each of *trees* that is *path* or holds it."""
    return [tree for tree in trees if path == tree or tree in path.parents]


def stored_trees(
    entries: Sequence[IndexEntry],
    root: Path,
    identity: RepositoryCheckout,
    files: Files,
    *,
    federate: bool,
    takes: Takes,
) -> list[Path]:
    """Return each stored tree a search of *root* reads.

    With none, return the ``owner()`` of *root*, whose index a search reads or a
    build writes. With *federate* off, a search reads the owner alone.
    """
    resolved = root.resolve()
    own = [owner(entries, resolved, identity, files, federate=federate, takes=takes)]
    if not federate:
        return own
    return [e.tree for e in indexes_for(entries, resolved, identity)] or own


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

    Wait for another program that writes an index before that index goes.
    """
    resolved = path.resolve()
    entries = sorted(
        (e for e in catalog.entries() if e.tree.is_relative_to(resolved)),
        key=lambda e: e.tree,
    )
    if not entries:
        raise LookupError(f"No stored index describes {resolved} or a tree under it.")
    return _remove(catalog, entries, wait=True)


def forget_own_index(catalog: IndexCatalog, path: Path) -> dict[Path, list[Path]]:
    """Remove the stored index of the tree at *path* alone.

    Leave every index of a tree below *path*, and every index above it.
    A home directory holds the trees of the user, and an index below it
    is not the index of the home directory. Return the files removed,
    by tree. Raise ``LookupError`` when no index describes the tree
    itself. Leave the vectors where they are, as ``forget_index()``
    does. Raise ``StoreBusy``, and remove nothing, when another program
    writes the index.
    """
    resolved = path.resolve()
    entries = [e for e in catalog.entries() if e.tree == resolved]
    if not entries:
        raise LookupError(f"No stored index describes {resolved} itself.")
    return _remove(catalog, entries, wait=False)


def _remove(
    catalog: IndexCatalog, entries: Sequence[IndexEntry], *, wait: bool
) -> dict[Path, list[Path]]:
    """Remove the index of each of *entries*. Return the files removed, by tree.

    Be the one writer of an index while it goes, and *wait* for another.
    """
    removed: dict[Path, list[Path]] = {}
    for entry in entries:
        with catalog.writing(entry, wait=wait):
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

    A refresh stores a vector before the chunk that names it. So be the
    one writer of every one of those indexes, and wait for each other
    writer. Take the lock of the shared store before the list, so an index
    that is not in the list writes nothing until the sweep ends. An index
    outside a repository shares no store, and its own lock is enough.
    """
    resolved = path.resolve()
    repository, _checkout = identity_of(resolved)
    sharing = partial(_sharing, catalog, resolved, repository)
    # Make no lock file for a repository that has no index.
    sharing()
    with ExitStack() as locks:
        if repository is not None:
            locks.enter_context(catalog.sweeping(repository))
        locked = set()
        for entry in sharing():
            locks.enter_context(catalog.writing(entry, wait=True))
            locked.add(entry.path)
        # A forget can take an index during the wait, and to open it makes
        # an empty one. Open an index that no forget can take now.
        left = sharing()
        keeper = next((e for e in left if e.path in locked), None)
        if keeper is None:
            return 0
        swept = prune(keeper, [e for e in left if e is not keeper])
    log.info("Swept %d vector(s) no index references.", swept)
    return swept


def _sharing(
    catalog: IndexCatalog, resolved: Path, repository: Path | None
) -> list[IndexEntry]:
    """Return each index that shares the vectors of the tree at *resolved*.

    Take every index of *repository*, or the one of the tree itself outside
    a repository. Raise ``LookupError`` when there is none.
    """
    known = catalog.entries()
    if repository is None:
        members = [e for e in known if e.tree == resolved]
        if not members:
            raise LookupError(
                f"No stored index describes {resolved}, and it is in no repository."
            )
        return members
    members = [e for e in known if e.repository == repository]
    if not members:
        raise LookupError(f"No stored index belongs to the repository of {resolved}.")
    return members

"""Decide which stored trees a refresh visits, in what order, and visit each.

A search of a parent reads the indexes beneath it and writes to none,
because choosing one to write to would be wrong. Refreshing therefore
means visiting each tree in turn, each with a search of its own.
"""

import logging
from collections.abc import Callable, Collection, Mapping
from functools import partial
from pathlib import Path

from ish.application.division import IndexLeft
from ish.application.files import Files
from ish.application.ports.embedder import ModelUnavailable
from ish.application.ports.index_catalog import IndexCatalog, RepositoryCheckout
from ish.application.ports.vector_store import (
    LockFailed,
    StoreBusy,
    StoreDamaged,
    StoreUnreadable,
)
from ish.application.progress import (
    FAILED,
    HELD,
    LEFT,
    REFRESH,
    Progress,
    ProgressCallback,
)
from ish.application.search import Search, again_when_replaced
from ish.application.stored import covered_by, covering, indexes_for, named_trees
from ish.domain.address import words_of

log = logging.getLogger(__name__)

# Open the search that refreshes one tree, given the repository and the
# checkout its index records, or None when the plan knows none.
OpenSearch = Callable[[Path, RepositoryCheckout | None], Search]

FIRST_LOOK_SECONDS = 1.0
"""How soon a server looks again at an index that another program refreshes."""

LONGEST_LOOK_SECONDS = 30.0
"""How long it waits at most between two looks, with no interval of its own."""

# Why the last refresh left each of these trees out: an index that did not
# lock, that this ish must not divide or cannot read, a config that ish cannot
# use, or a model that is not there. A server that refreshes every half minute
# warns once, until the tree refreshes again.
_LEFT_OUT: dict[Path, str] = {}


class Misconfigured(ValueError):
    """Say that the config of a tree gives nothing to refresh it with.

    Nobody can read the file, or an option in it has a value that ish cannot
    use. A refresh leaves the index of that tree as it is. A caller that takes
    the ``ValueError`` of a wrong option takes this error too.
    """


class NotRefreshed(Exception):
    """Raise when the index that a person asked for did not get its refresh.

    The text says why. *said* tells that a warning has the reason already.
    """

    def __init__(self, why: str, *, said: bool = False) -> None:
        super().__init__(why)
        self.said = said


def note_left_out(tree: Path, why: str | None) -> None:
    """Keep *why* a refresh leaves *tree* out, or None when nothing stops it.

    Warn when the reason is a new one.
    """
    if why is None:
        _LEFT_OUT.pop(tree, None)
        return
    known = _LEFT_OUT.get(tree) == why
    _LEFT_OUT[tree] = why
    log.log(logging.INFO if known else logging.WARNING, "%s", why)


def note_not_ours(exc: IndexLeft | StoreUnreadable) -> None:
    """Keep why this ish must not write an index, under the tree of that index.

    A refresh of each folder of a tree, and a search of a tree above it, meet
    one index. One warning names it.
    """
    for tree, why in exc.reasons.items():
        note_left_out(tree, why)


def told(exc: IndexLeft | StoreUnreadable) -> bool:
    """Return True when a warning named each index of *exc* before."""
    return all(_LEFT_OUT.get(tree) == why for tree, why in exc.reasons.items())


def plan(
    catalog: IndexCatalog,
    resolved: Path,
    files: Files,
    identity_of: Callable[[Path], RepositoryCheckout],
    has_own_config: Callable[[Path], bool],
    *,
    checkouts: bool,
    create: bool,
    whole: bool = False,
    unnamed: Callable[[Path], bool] = lambda _tree: False,
) -> tuple[list[Path], dict[Path, RepositoryCheckout]]:
    """Return the trees a refresh of *resolved* visits, and what each index records.

    Each tree is the owner of an index, so a visit covers a whole index and
    takes the settings of the tree it describes. For a folder inside an
    indexed tree, that is the tree above, also when the folder has a config
    file of its own. An index that such a folder has already is one more
    owner. Visit it for itself.

    Visit every stored index a search of *resolved* reads. With
    *checkouts*, visit the indexes of every other checkout of the
    repository of *resolved* as well, wherever on disk they are. One
    server then keeps a repository current, its worktrees included.

    Visit each place of the ``sources`` option next, and the tree of
    each source on a server last, because a search reads each of them
    beside its own. A folder of names visits the sources and places in
    it alone, and reads no catalog and asks no repository.

    Visit only the indexes that are stored, unless *create* asks: a tree
    with no index is not visited otherwise. With *create*, add the owner
    of *resolved* when nothing below it is stored, also when another
    checkout is, or when *resolved* has a config file of its own: such a
    tree is a tree, not a folder of indexes. With no index above it, it
    gets an index of its own beside those below it. With *whole* too, add the
    owner in each case. A search that reads no index below needs that one.

    *unnamed* tells the tree of a source that the user file does not name.
    Take such a tree as not stored, so it does not count as an index below
    *resolved*, and visit none.
    """
    if unnamed(resolved):
        return [], {}
    if files.virtual(resolved) and files.mount_of(resolved) is None:
        return files.held_by(resolved), {}
    known = [entry for entry in catalog.entries() if not unnamed(entry.tree)]
    identity = identity_of(resolved)
    entries = indexes_for(known, resolved, identity)
    below = any(files.mount_of(e.tree) is None for e in entries)
    if checkouts and identity[0] is not None:
        visited = {e.tree for e in entries}
        entries += [
            e
            for e in known
            if e.present and e.repository == identity[0] and e.tree not in visited
        ]
    identities = {e.tree: (e.repository, e.checkout) for e in entries}
    local = sorted(t for t in identities if files.mount_of(t) is None)

    def owner_of(tree: Path, belongs: Callable[[], RepositoryCheckout]) -> Path:
        # Ask *belongs* only when an index above the tree can hold it,
        # because the answer costs a process of git.
        if covering(known, tree) is None:
            return tree
        above = covered_by(known, tree, belongs(), files, federate=False)
        if above is None:
            return tree
        identities[above.tree] = (above.repository, above.checkout)
        return above.tree

    owner = owner_of(resolved, lambda: identity)
    if create and (
        whole or not below or (resolved not in local and has_own_config(resolved))
    ):
        local = sorted({owner, *local})
    elif not below and owner != resolved:
        # An index of another checkout is no index of this folder.
        local = sorted({owner, *local})
    places, roots = files.places, files.roots
    if not create:
        present = {e.tree for e in known if e.present}
        places = tuple(tree for tree in places if tree in present)
        roots = tuple(tree for tree in roots if tree in present)
    owners = [owner_of(tree, partial(identity_of, tree)) for tree in places]
    # Keep the order, and visit each tree once.
    return list(dict.fromkeys([*local, *owners, *roots])), identities


def refresh_trees(
    trees: list[Path],
    identities: Mapping[Path, RepositoryCheckout],
    files: Files,
    open_search: OpenSearch,
    on_progress: ProgressCallback | None = None,
    kept: Collection[Path] = (),
    *,
    wait: bool = False,
) -> list[Path]:
    """Bring the index of each of *trees* up to date, in order. Return those refreshed.

    Visit no tree of *kept*: another process keeps it current, and a
    second walk beside it would embed the same files again. A server
    that is down, one that sends more than the memory holds, or an index
    another process fills, stops the tree of that server alone, and the
    other trees still come up to date. A place that is not there, an index
    that does not lock, that this ish must not divide, or that it cannot read,
    and a tree with a config that ish cannot use stop no other tree either. The
    same holds for a tree whose model the backend does not have, because its
    config file can name one. For one tree alone, raise that error. Pass by a
    tree whose index another program refreshes now. With *wait*, wait for that
    program and then refresh the tree, and raise the error of a lock that fails.

    Leave each tree that was not refreshed out of the result, and report
    one step for it, whose ``left_out`` is True: ``HELD`` for an index that
    another program refreshes, ``LEFT`` for one that this ish must not write,
    and ``FAILED`` for every other reason. The log says why. Warn once of
    each reason that does not go by itself, and again only after a refresh of
    that tree.
    """
    left = [tree for tree in trees if tree in kept]
    if left:
        log.info("ish-daemon keeps %s current. Leaving them out.", named_trees(left))
        trees = [tree for tree in trees if tree not in kept]
    refreshed: list[Path] = []
    for number, tree in enumerate(trees, start=1):
        report = placed(on_progress or _nothing, tree, number, len(trees))
        left_out = refresh_tree(
            tree,
            files,
            partial(open_search, tree, identities.get(tree)),
            report,
            wait=wait,
            raises=(ModelUnavailable,) if len(trees) == 1 else (),
        )
        if left_out is None:
            refreshed.append(tree)
        else:
            report(left_out)
    return refreshed


def refresh_tree(
    tree: Path,
    files: Files,
    open_search: Callable[[], Search],
    on_progress: ProgressCallback,
    *,
    wait: bool = False,
    raises: tuple[type[Exception], ...] = (),
) -> Progress | None:
    """Bring the index of *tree* up to date, on the terms of ``refresh_trees()``.

    Return None, or the step that says why the index stays as it is. The
    caller reports that step. Raise the error of a missing model or of a server
    only when it is one of *raises*, for a caller with no other tree that waits.
    """
    if tree in files.places and not tree.is_dir():
        why = "it is not a directory."
        log.warning("%s", cannot_refresh(tree, files, why))
        return _failed(tree, why)
    log.info("Refreshing the index for %s", tree)
    on_progress(Progress(REFRESH))
    return again_when_replaced(
        partial(_visited, tree, files, open_search, on_progress, wait, raises)
    )


def _nothing(_step: Progress) -> None:
    """Report nothing, for a caller that asks for no steps."""


def _visited(
    tree: Path,
    files: Files,
    open_search: Callable[[], Search],
    on_progress: ProgressCallback,
    wait: bool,
    raises: tuple[type[Exception], ...],
) -> Progress | None:
    """Refresh the index of *tree*, and leave it out with no model or no lock.

    Return None, or the step that says why the index stays as it is. Raise
    each error of *raises*. With *wait*, raise the error of a lock.
    """
    try:
        return _refreshed(tree, files, open_search, on_progress, wait, raises)
    except ModelUnavailable as exc:
        if isinstance(exc, raises):
            raise
        note_left_out(tree, cannot_refresh(tree, files, exc))
        return _failed(tree, exc)
    except LockFailed as exc:
        # The open raises it too, for an index that this process may not write.
        if wait:
            raise
        note_left_out(tree, str(exc))
        return _failed(tree, exc)


def cannot_refresh(tree: Path, files: Files, why: object) -> str:
    """Return the warning about *tree*, by its URL on a server, or its path."""
    name = tree if files.mount_of(tree) is None else files.url_of(tree)
    return f"Cannot refresh {name}: {why}"


def _failed(tree: Path, why: object) -> Progress:
    """Return the step of a refresh that failed, with no secret in its reason."""
    return Progress(FAILED, left={tree: words_of(str(why))})


def _refreshed(
    tree: Path,
    files: Files,
    open_search: Callable[[], Search],
    on_progress: ProgressCallback,
    wait: bool,
    raises: tuple[type[Exception], ...],
) -> Progress | None:
    """Open the index of *tree* and refresh it. Return what ``_visited()`` does."""
    on_a_server = files.mount_of(tree) is not None
    try:
        search = open_search()
    except Misconfigured as exc:
        note_left_out(tree, cannot_refresh(tree, files, exc))
        return _failed(tree, exc)
    except StoreUnreadable as exc:
        return _not_ours(exc)
    except StoreBusy as exc:
        if not on_a_server:
            raise
        log.warning("%s", cannot_refresh(tree, files, exc))
        return _failed(tree, exc)
    try:
        search.build_index(tree, on_progress, wait=wait)
    except StoreBusy as exc:
        log.info("%s", exc)
        return Progress(HELD, left={tree: str(exc)})
    except (IndexLeft, StoreUnreadable) as exc:
        return _not_ours(exc)
    except OSError as exc:
        if not on_a_server or isinstance(exc, raises):
            raise
        log.warning("%s", cannot_refresh(tree, files, exc))
        return _failed(tree, exc)
    except MemoryError:
        # The error often has no text of its own.
        if not on_a_server:
            raise
        why = "out of memory"
        log.warning("%s", cannot_refresh(tree, files, why))
        return _failed(tree, why)
    finally:
        search.close()
    note_left_out(tree, None)
    return None


def _not_ours(exc: IndexLeft | StoreUnreadable) -> Progress:
    """Note an index that this ish must not write, and return the step for it.

    A damaged index is one that no other ish can refresh either.
    """
    note_not_ours(exc)
    if isinstance(exc, StoreDamaged):
        return Progress(FAILED, left=exc.reasons)
    return Progress(LEFT, left=exc.reasons)


def next_look(last: float | None, interval: float) -> float:
    """Return the seconds until a server looks again at an index it passed by.

    Look soon after the first time, and wait twice as long as the *last*
    time after that. Never wait longer than *interval*, the time between
    two rounds. An interval of 0 gives no round, so a request that met a
    held index then waits at most ``LONGEST_LOOK_SECONDS``.
    """
    longest = interval if interval > 0 else LONGEST_LOOK_SECONDS
    return min(FIRST_LOOK_SECONDS if last is None else 2 * last, longest)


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

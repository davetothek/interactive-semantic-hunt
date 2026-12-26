"""Decide which stored trees a refresh visits, in what order, and visit each.

A search of a parent reads the indexes beneath it and writes to none,
because choosing one to write to would be wrong. Refreshing therefore
means visiting each tree in turn, each with a search of its own.
"""

import logging
from collections.abc import Callable, Collection, Mapping
from functools import partial
from pathlib import Path

from ish.application.files import Files
from ish.application.ports.index_catalog import IndexCatalog, RepositoryCheckout
from ish.application.ports.vector_store import LockFailed, StoreBusy
from ish.application.progress import FAILED, HELD, REFRESH, Progress, ProgressCallback
from ish.application.search import Search, again_when_replaced
from ish.application.stored import covering, indexes_for, named_trees

log = logging.getLogger(__name__)

# Open the search that refreshes one tree, given the repository and the
# checkout its index records, or None when the plan knows none.
OpenSearch = Callable[[Path, RepositoryCheckout | None], Search]

FIRST_LOOK_SECONDS = 1.0
"""How soon a server looks again at an index that another program refreshes."""

LONGEST_LOOK_SECONDS = 30.0
"""How long it waits at most between two looks, with no interval of its own."""

# Why the last refresh left each of these trees out: an index that did not
# lock, or a config file that nobody can read. A server that refreshes every
# half minute warns once, until the tree refreshes again.
_LEFT_OUT: dict[Path, str] = {}


class Misconfigured(Exception):
    """Say that nobody can read the config of a tree.

    What its index holds is then not known, so a refresh leaves it as it is.
    """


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


def plan(
    catalog: IndexCatalog,
    resolved: Path,
    files: Files,
    identity_of: Callable[[Path], RepositoryCheckout],
    has_own_config: Callable[[Path], bool],
    *,
    checkouts: bool,
    create: bool,
    unnamed: Callable[[Path], bool] = lambda _tree: False,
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
    *,
    wait: bool = False,
) -> list[Path]:
    """Bring the index of each of *trees* up to date, in order. Return those refreshed.

    Visit no tree of *kept*: another process keeps it current, and a
    second walk beside it would embed the same files again. A server
    that is down, one that sends more than the memory holds, or an index
    another process fills, stops the tree of that server alone, and the
    other trees still come up to date. A place that is not there, an index
    that does not lock, and a tree whose config nobody can read stop no
    other tree either. Pass by a tree whose index another program refreshes
    now. With *wait*, wait for that program and then refresh the tree, and
    raise the error of a lock that fails.

    Leave each tree that was not refreshed out of the result, and report
    one step for it, whose ``left_out`` is True: ``HELD`` for an index that
    another program refreshes, and ``FAILED`` for every other reason. The
    log says why. Warn once of an index that does not lock and of a config
    that nobody can read, and again only after a refresh of that tree.
    """
    left = [tree for tree in trees if tree in kept]
    if left:
        log.info("ish-serve keeps %s current. Leaving them out.", named_trees(left))
        trees = [tree for tree in trees if tree not in kept]
    refreshed: list[Path] = []
    for number, tree in enumerate(trees, start=1):
        report = placed(on_progress or _nothing, tree, number, len(trees))
        if tree in files.places and not tree.is_dir():
            log.warning("Cannot refresh %s: it is not a directory.", tree)
            report(Progress(FAILED))
            continue
        log.info("Refreshing the index for %s", tree)
        report(Progress(REFRESH))
        run = partial(
            _visited,
            tree,
            files,
            partial(open_search, tree, identities.get(tree)),
            report,
            wait,
        )
        left_out = again_when_replaced(run)
        if left_out is None:
            refreshed.append(tree)
        else:
            report(Progress(left_out))
    return refreshed


def _nothing(_step: Progress) -> None:
    """Report nothing, for a caller that asks for no steps."""


def _visited(
    tree: Path,
    files: Files,
    open_search: Callable[[], Search],
    on_progress: ProgressCallback,
    wait: bool,
) -> str | None:
    """Open the index of *tree* and refresh it.

    Return None, or the stage that says why the index stays as it is.
    """
    on_a_server = files.mount_of(tree) is not None
    try:
        search = open_search()
    except Misconfigured as exc:
        name = files.url_of(tree) if on_a_server else tree
        note_left_out(tree, f"Cannot refresh {name}: {exc}")
        return FAILED
    except StoreBusy as exc:
        if not on_a_server:
            raise
        log.warning("Cannot refresh %s: %s", files.url_of(tree), exc)
        return FAILED
    try:
        search.build_index(tree, on_progress, wait=wait)
    except StoreBusy as exc:
        log.info("%s", exc)
        return HELD
    except LockFailed as exc:
        if wait:
            raise
        note_left_out(tree, str(exc))
        return FAILED
    except OSError as exc:
        if not on_a_server:
            raise
        log.warning("Cannot refresh %s: %s", files.url_of(tree), exc)
        return FAILED
    except MemoryError:
        # The error often has no text of its own.
        if not on_a_server:
            raise
        log.warning("Cannot refresh %s: out of memory", files.url_of(tree))
        return FAILED
    finally:
        search.close()
    note_left_out(tree, None)
    return None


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

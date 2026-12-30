"""Index catalog protocol definition.

Satisfied by adapters that know which stored index describes which
tree. The application decides which indexes a search reads, a refresh
visits, or a forget removes. The catalog only lists them, says whether one
holds a file, and removes one when it is told to.
"""

from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

# The repository a tree belongs to and the checkout it is in, as git
# names them, or None for each when it is in none or git cannot run.
RepositoryCheckout = tuple[Path | None, Path | None]


@dataclass(frozen=True, slots=True)
class IndexEntry:
    """One stored index: the tree it describes, and where that tree belongs.

    ``present`` says whether the tree is still there. An index outlives
    a worktree made for one branch and deleted with it, and a search
    must not answer from it, nor a preview try to open its files.
    ``newer`` says that a newer ish wrote the index, so no store of this
    ish opens it. ``mark`` tells when to open an index again that this ish could
    not read. It changes once another program repairs the index or builds
    it again, and with each write to an index that this ish reads. It stays while a
    newer ish writes to an index of its own.
    """

    tree: Path
    path: Path
    repository: Path | None = None
    checkout: Path | None = None
    present: bool = True
    newer: bool = False
    mark: str = ""


@runtime_checkable
class IndexCatalog(Protocol):
    """Contract for the list of stored indexes."""

    def entries(self) -> list[IndexEntry]:
        """Return every stored index, those whose tree is gone included."""
        ...

    def mark(self, index: Path) -> str | None:
        """Return ``IndexEntry.mark`` of the file *index*, or None when it is gone.

        *index* is an ``IndexEntry.path``. The tree cannot name the file: a link
        can take the place of its folder, and then leads to another tree.
        """
        ...

    def checked(self, index: Path) -> float | None:
        """Return when the last complete pass over the tree of *index* ended.

        Give it in seconds of the wall clock. *index* is an ``IndexEntry.path``.
        Return None when no such pass is on record, as for an index of an ish
        that records none, and when the index is gone. Open no store.
        """
        ...

    def holds(
        self, tree: Path, path: Path, part: Sequence[int | str | None] = ()
    ) -> bool:
        """Return True when the index of *tree* holds a chunk of the file *path*.

        *part* is the start of a ``Chunk.identity``: the lines, or all of it.
        The chunk then has these values. A chunk does not name its index, so a
        caller asks here which one gave it.
        Open no store, and return False for an index that cannot be read.
        """
        ...

    def holds_below(
        self, tree: Path, folder: Path, passes: Callable[[Path], bool] | None = None
    ) -> bool:
        """Return True when the index of *tree* read *folder* or a file below it.

        A file that yielded no chunk counts. With *passes*, count only a file
        that it passes. Open no store, and read no name outside *folder*.
        Return True for an index that cannot be read, because nobody can then
        say that it holds nothing.
        """
        ...

    def chunk_paths(self, tree: Path) -> frozenset[str]:
        """Return the text of each path with a chunk in the index of *tree*.

        Open no store, so a caller waits for no open and no model. Return none for
        an index that cannot be read. Give the text, not a ``Path``, so a tree of
        many files builds no object for each one.
        """
        ...

    def writing(
        self,
        entry: IndexEntry,
        *,
        wait: bool = False,
        on_wait: Callable[[], None] = lambda: None,
    ) -> AbstractContextManager[None]:
        """Keep every other writer out of the index of *entry*, and open nothing.

        The same lock as ``VectorStore.writing()``, on the same terms, but
        for ``StoreReplaced``: no store is open here.
        """
        ...

    def sweeping(self, repository: Path) -> AbstractContextManager[None]:
        """Be the one sweep of the vectors that the indexes of *repository* share.

        Wait for another sweep. Until the context ends, an index that is new
        in the repository waits before its first write. So list the indexes
        inside it: each index that writes is in that list. Take the lock of
        each index after this one, never before.
        """
        ...

    def forget(self, entry: IndexEntry) -> list[Path]:
        """Delete the index of *entry*. Return the files that went.

        Call it inside ``writing()``. The lock file stays, because
        another program can hold it or wait for it.
        """
        ...

    def path_for(self, root: Path) -> Path:
        """Return the index file of the tree at *root*, there or not."""
        ...

    def shared_store_for(self, repository: Path) -> Path:
        """Return the file that holds the vectors of every tree in *repository*."""
        ...

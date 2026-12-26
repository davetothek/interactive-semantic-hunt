"""Index catalog protocol definition.

Satisfied by adapters that know which stored index describes which
tree. The application decides which indexes a search reads, a refresh
visits, or a forget removes. The catalog only lists them and removes
one when it is told to.
"""

from collections.abc import Callable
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
    """

    tree: Path
    path: Path
    repository: Path | None = None
    checkout: Path | None = None
    present: bool = True


@runtime_checkable
class IndexCatalog(Protocol):
    """Contract for the list of stored indexes."""

    def entries(self) -> list[IndexEntry]:
        """Return every stored index, those whose tree is gone included."""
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

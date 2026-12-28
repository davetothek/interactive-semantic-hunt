"""Find the stored indexes, and say which tree each one describes.

Every scanned tree has one index file in one directory. The file is
named after the tree, with a digest of its full path, so two projects
never share an index and a person reading the directory can still tell
them apart. The tree itself is recorded inside the file, because the
name carries only a hash of it, and so are the repository and the
checkout the tree belongs to, when git could name them.
"""

import hashlib
import logging
import os
from collections.abc import Callable, Iterable, Sequence
from contextlib import AbstractContextManager, suppress
from pathlib import Path

from ish.adapters.vector_store.sqlite import (
    CHECKED_SUFFIX,
    MATRIX_SUFFIXES,
    SHARED_PREFIX,
    SqliteVectorStore,
    holds_below,
    holds_chunk,
    read_checked,
    shared_name,
    sweeping,
    writing,
)
from ish.application.ports.index_catalog import IndexEntry

log = logging.getLogger(__name__)

# Trees already reported as gone, so a server that reads the catalog
# every half minute says it once.
_REPORTED_GONE: set[Path] = set()


def _digest(path: Path) -> str:
    """Return the short digest of *path* that names a file after it."""
    return hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:12]


def _gone(tree: Path) -> bool:
    """Return True when *tree* is no longer there.

    A permission error means "cannot tell" and keeps the index. Absence
    has many causes, and an index costs hours to build again.
    """
    try:
        os.stat(tree)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def _index_files(directory: Path) -> list[os.DirEntry[str]]:
    """Return each index file of the catalog in *directory*, by name.

    An index file is an entry whose name ends in ``.db``. A name that
    starts with a dot counts, because an index takes the name of the
    directory of its tree, such as ``.config``. The stamp and the
    listing both ask here, so they judge the same files.
    """
    with os.scandir(directory) as found:
        return sorted(
            (entry for entry in found if entry.name.endswith(".db")),
            key=lambda entry: entry.name,
        )


def _entry(db_path: Path) -> IndexEntry | None:
    """Return what the index file at *db_path* records, or None for no tree.

    Say once that a tree is gone.
    """
    written = 0
    # Ask before the read, so a write in between moves the next mark.
    with suppress(OSError):
        written = os.stat(db_path).st_mtime_ns
    record = SqliteVectorStore.read_record(db_path)
    identity = record.identity
    tree = identity.get("root")
    if tree is None:
        return None
    present = not _gone(tree)
    if not present and tree not in _REPORTED_GONE:
        _REPORTED_GONE.add(tree)
        log.info(
            "The tree %s is gone. Its index is left out of every search. "
            "Remove it with: ish --forget %s",
            tree,
            tree,
        )
    return IndexEntry(
        tree=tree,
        path=db_path,
        repository=identity.get("repository"),
        checkout=identity.get("checkout"),
        present=present,
        newer=record.newer,
        chunking=record.chunking,
        # A write can wait in the WAL file, and the time of the index file then
        # stays. So the version of the tables and the count of the writes count too.
        mark="newer"
        if record.newer
        else f"{record.schema} {record.generation} {written}",
    )


class IndexCatalog:
    """Answer which index files exist under one directory, and for which trees."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def path_for(self, root: Path) -> Path:
        """Return the index file for the tree at *root*."""
        resolved = root.resolve()
        return self.directory / f"{resolved.name}-{_digest(resolved)}.db"

    def shared_store_for(self, repository: Path) -> Path:
        """Return the file that holds the vectors of every tree in *repository*.

        Name it after the repository's common directory, which every
        worktree reports alike, so every checkout reaches the same file.
        """
        return self.directory / shared_name(_digest(repository.resolve()))

    def stamp(self) -> frozenset[str]:
        """Return the name and the inode of each index file, without opening one.

        The stamp changes when an index appears, goes, or is built again
        under the same name. A session asks before each use, so the
        stamp lists the directory and reads no file. The listing gives
        the inode on POSIX with no further call.

        The stamp assumes that the inode of a file stays the same from
        one listing to the next, and that the system gives the inode of
        an open file to no other file. A session that reads an index
        holds its file open, so a file built again in its place gets
        another inode. On a file system whose inodes change between
        listings, the stamp changes on each call, and a session builds
        its search again each time. On a file system that gives each
        inode as 0, the stamp holds the names alone, and a file built
        again under its name goes unseen. For an index that no session holds
        open, compare ``IndexEntry.mark`` too.
        """
        if not self.directory.is_dir():
            return frozenset()
        return frozenset(
            f"{entry.name}:{entry.inode()}" for entry in _index_files(self.directory)
        )

    def entries(self) -> list[IndexEntry]:
        """Return every index file that records its tree, with what it records.

        Include an index whose tree is gone, marked so, and say so once.
        A search leaves it out. A sweep of the shared store still counts
        what it references, because its vectors would otherwise be lost
        while its rows still name them.
        """
        if not self.directory.is_dir():
            return []
        read = (_entry(Path(e.path)) for e in _index_files(self.directory))
        return [entry for entry in read if entry is not None]

    def unnamed(self, entries: Iterable[IndexEntry]) -> list[Path]:
        """Return each index file that *entries* leaves out, as it names no tree.

        A program that makes an index makes the file first, and names the tree
        in it after that. The stamp then stays, so compare ``mark()`` too.
        """
        named = {entry.path.name for entry in entries}
        if not self.directory.is_dir():
            return []
        return [
            Path(file.path)
            for file in _index_files(self.directory)
            if file.name not in named and not file.name.startswith(SHARED_PREFIX)
        ]

    def entry(self, tree: Path) -> IndexEntry | None:
        """Return the index of *tree*, or None. Read that one file alone."""
        return _entry(self.path_for(tree))

    def mark(self, index: Path) -> str | None:
        """Return ``IndexEntry.mark`` of the index file *index*, or None for none."""
        found = _entry(index)
        return None if found is None else found.mark

    def checked(self, index: Path) -> float | None:
        """Return when the last complete pass over the tree of *index* ended.

        The time is a file of its own, which can outlive an index that a person
        deletes by hand. It describes nothing then.
        """
        return read_checked(index) if os.path.exists(index) else None

    def holds(
        self, tree: Path, path: Path, part: Sequence[int | str | None] = ()
    ) -> bool:
        """Return True when the index of *tree* holds a chunk of the file *path*."""
        return holds_chunk(self.path_for(tree), path, part)

    def holds_below(
        self, tree: Path, folder: Path, passes: Callable[[Path], bool] | None = None
    ) -> bool:
        """Return True when the index of *tree* read *folder* or a file below it."""
        return holds_below(self.path_for(tree), folder, passes)

    def writing(
        self,
        entry: IndexEntry,
        *,
        wait: bool = False,
        on_wait: Callable[[], None] = lambda: None,
    ) -> AbstractContextManager[None]:
        """Keep every other writer out of the index of *entry*, and open nothing."""
        return writing(entry.path, entry.tree, wait=wait, on_wait=on_wait)

    def sweeping(self, repository: Path) -> AbstractContextManager[None]:
        """Be the one sweep of *repository*, and keep the first write of an index out.

        Wait for another sweep.
        """
        return sweeping(self.shared_store_for(repository), repository, wait=True)

    def forget(self, entry: IndexEntry) -> list[Path]:
        """Delete the index file of *entry* and its companions. Return what went.

        Leave the lock file. A program that holds it or waits for it would
        go on beside one that makes a new file.
        """
        gone: list[Path] = []
        for suffix in ("", "-wal", "-shm", *MATRIX_SUFFIXES, CHECKED_SUFFIX):
            companion = entry.path.with_name(entry.path.name + suffix)
            if companion.exists():
                companion.unlink()
                gone.append(companion)
        return gone

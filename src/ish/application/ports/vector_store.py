"""Vector store protocol definitions.

Two contracts, because two use cases need different halves. A search
reads: it lists, counts, and ranks. A refresh also writes: it stamps
files, stores vectors, and prunes. A store that federates several
indexes can only read, so it satisfies the reader alone, and a search
over it needs no special case.
"""

from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

from ish.domain.chunk import Chunk
from ish.domain.match import Match
from ish.domain.stamp import FileStamp

ResultFilter = Callable[[Chunk], bool] | None
"""Say which chunks a search may return. None keeps everything."""

FileTest = Callable[[Path], bool]
"""Say whether a file can hold a chunk that a search may return."""

DivisionTest = Callable[[str], bool]
"""Say whether a chunking stamp names the division that a run writes."""


@dataclass(frozen=True)
class FileFilter:
    """A result filter that also judges a whole file by its path.

    ``under``, ``label``, and the scope of a search read the path alone.
    A store asks *file* once for each file, and reads no chunk of a file
    that fails.

    *file* gives False only for a file with no chunk that passes. True
    promises nothing, so a store still asks the filter itself for each
    chunk that it returns. *file* can hold the gate of a server, and the
    answer of a gate can change. A store keeps no answer after a search.
    """

    chunk: Callable[[Chunk], bool]
    file: FileTest

    def __call__(self, chunk: Chunk) -> bool:
        """Return whether a search may return *chunk*."""
        return self.chunk(chunk)


def file_test(keep: ResultFilter) -> FileTest | None:
    """Return the test of a file that *keep* holds, or None without one."""
    return keep.file if isinstance(keep, FileFilter) else None


Semantic = Callable[[Sequence[float], int, ResultFilter], list[Match]]
"""Return the *top* chunks the filter allows, most similar first."""

Lexical = Callable[[str, int, ResultFilter], list[Chunk]]
"""Return the *top* chunks the filter allows, best lexical match first."""


class Ranker(Protocol):
    """Rank chunks for a query from the two orders a store gives.

    Every store runs the one ranking policy of the application. The
    composition root gives that policy to each store, so a store holds
    no copy of it.
    """

    def __call__(
        self,
        query_vector: Sequence[float],
        query_text: str,
        limit: int,
        keep: ResultFilter,
        *,
        semantic: Semantic,
        lexical: Lexical,
    ) -> list[Match]:
        """Return the *limit* best matches for a query."""
        ...


class StoreBusy(Exception):
    """Raise when another writer holds the index and will not let go.

    A store waits a short time for a lock and then says so. A caller
    that waits without a limit cannot tell a slow index run from a
    dead one, and it reports nothing while it waits.
    """


class LockFailed(Exception):
    """Raise when nobody can tell whether another writer holds the index.

    The lock file does not open, or the system refuses the lock. A writer
    that goes on can take what another writer needs, so it changes nothing.
    """


class StoreUnwritable(LockFailed):
    """Raise for an index that this process may not write, before a change.

    The process can lack the right, or the disk can be read-only. A search can
    still read the index.
    """


class StoreReplaced(Exception):
    """Raise when the index of an open store is no longer the one in its place.

    Another program deleted the index, or built it again, after this store
    opened. What this store writes then reaches no reader. Open the index
    again.
    """


class StoreUnreadable(Exception):
    """Raise for an index that this ish cannot read, and that stays as it is.

    The text says why, and what a person can do. *reasons* maps the tree of
    each such index to its text. A search of several indexes leaves it out.
    """

    def __init__(self, why: str, reasons: Mapping[Path, str]) -> None:
        super().__init__(why)
        self.reasons = reasons


class StoreTooNew(StoreUnreadable):
    """Raise when a newer ish wrote the tables or the vectors of an index.

    To make them again would drop what the index holds. *tree* is the tree of
    the index, or the names of several for the text alone.
    """

    def __init__(self, tree: Path | str) -> None:
        why = f"A newer ish wrote the index of {tree}. Update ish to read it."
        super().__init__(why, {Path(tree): why})


class StoreTooOld(StoreUnreadable):
    """Raise for a reader of an index with the tables of an older ish.

    Only an open to write makes the tables of this ish, because a reader changes
    nothing. *tree* is as for ``StoreTooNew``.
    """

    def __init__(self, tree: Path | str) -> None:
        why = (
            f"An older ish wrote the index of {tree}. "
            "Refresh it before you read it, for example with --refresh."
        )
        super().__init__(why, {Path(tree): why})


class StoreDamaged(StoreUnreadable):
    """Raise when a damaged file keeps a store from the tables of this ish."""

    def __init__(self, why: str, tree: Path) -> None:
        super().__init__(why, {tree: why})


STALE = FileStamp(mtime_ns=-1, size=-1)
"""A stamp no file has. A file stored under it is read on the next refresh."""


@runtime_checkable
class VectorReader(Protocol):
    """Contract for listing and searching stored chunks."""

    def chunks(self) -> Sequence[Chunk]:
        """Return every chunk the store holds, for a plain listing.

        A returned chunk may carry no text. A store records where a
        chunk is, and a caller that needs the source reads the file.
        """
        ...

    def count(self) -> int:
        """Return how many chunks the store holds, without building them."""
        ...

    def indexed_paths(self) -> Sequence[Path]:
        """Return every file the store has read, whether or not it yielded chunks.

        A file that yielded nothing is stamped so it is read once, and a
        status that counted only chunks could not say it was there.
        """
        ...

    def chunk_paths(self) -> Sequence[Path]:
        """Return every file that holds at least one chunk, each once.

        A file that yielded no chunk, such as one with a syntax error,
        is no source of a result. A caller that gives the text of a file
        only for a source of a result asks here, not ``indexed_paths``.
        """
        ...

    def search(
        self,
        query_vector: Sequence[float],
        query_text: str = "",
        limit: int = 5,
        keep: ResultFilter = None,
    ) -> Sequence[Match]:
        """Find the *limit* best chunks for a query.

        Rank by vector similarity alone when *query_text* is empty.
        Otherwise also rank the text lexically and fuse the two orders,
        which recovers exact identifiers that a vector alone can miss.

        Apply *keep* before the limit, so a filtered search still
        returns a full page of results.

        Return matches in rank order. The score stays the cosine
        similarity, so it means the same thing whether or not the
        lexical half ran. For a chunk with windows it is the best
        similarity of the chunk and its windows.
        """
        ...

    def rows_of(
        self,
        names: Sequence[str],
        query_vector: Sequence[float],
        limit: int,
        keep: ResultFilter = None,
    ) -> Sequence[Sequence[Match]]:
        """Return, for each of *names*, the chunks with a row that defines it.

        ``domain.rows.row_names()`` says which names a chunk defines. Compare
        the whole name, with no case. Give the *limit* best chunks of a name, the
        best similarity first, and apply *keep* before the limit, as ``search()``
        does. A pasted log holds dozens of names, so take them all in one call.
        """
        ...

    def vectors(self, hashes: Collection[str]) -> Mapping[str, Sequence[float]]:
        """Return the stored vector of each of *hashes* that has one.

        Let a caller score the windows of a chunk it has already found,
        with no embedding.
        """
        ...

    def close(self) -> None:
        """Release any resource the store holds."""
        ...


@runtime_checkable
class VectorStore(VectorReader, Protocol):
    """Contract for a store a refresh may also write to."""

    def writing(
        self, *, wait: bool = False, on_wait: Callable[[], None] = lambda: None
    ) -> AbstractContextManager[None]:
        """Keep every other writer out of this index until the context ends.

        Hold it for a whole refresh, not for one write. A sweep between
        two writes of a refresh deletes a vector that the second needs.
        A reader needs none. Raise ``StoreBusy``, which names the tree,
        when another writer holds the index, in this process or another.
        With *wait*, say so once and wait. Call *on_wait* again and again
        during the wait. An error that it raises ends the wait.

        Raise ``LockFailed`` when nobody can tell who holds the index, and
        ``StoreReplaced`` when the index went or was built again since
        this store opened. Raise ``StoreTooNew`` when a newer ish wrote its
        tables since then.
        """
        ...

    def file_stamps(self) -> Mapping[str, FileStamp]:
        """Return the stamp held for every indexed file, by the text of its path.

        Give the text, not a ``Path``, so a store of many files builds no
        object for a file that the caller never asks about.
        """
        ...

    def missing_vectors(self, hashes: Collection[str]) -> set[str]:
        """Return the subset of *hashes* that has no stored vector.

        Let the caller embed only what is absent.
        """
        ...

    def paths_without_vectors(self) -> Collection[str]:
        """Return the text of each path with a chunk or a window that has no vector.

        A vector belongs to the model that made it. A file that a refresh
        stored under another model has none here, and no search by meaning
        finds it. Every refresh asks, so answer from the index alone.
        """
        ...

    def add_vectors(self, vectors: Mapping[str, Sequence[float]]) -> None:
        """Store vectors by content hash.

        Key by content so a moved file or an unchanged definition keeps
        its vector.
        """
        ...

    def set_file(
        self,
        path: Path,
        stamp: FileStamp,
        chunks: Sequence[tuple[Chunk, str]],
        windows: Mapping[str, Sequence[str]] | None = None,
        divides: DivisionTest | None = None,
    ) -> None:
        """Replace everything held for *path*.

        Accept each chunk with the content hash of its embedded text.
        *windows* maps a chunk's content hash to the hashes of its
        windows, each one more vector of that chunk. A search gives a
        chunk the best score of its own vector and its windows.

        Store ``STALE`` in place of *stamp* when *divides* refuses the
        chunking stamp of the store. Ask it inside the transaction that
        writes the rows, so another process cannot change the stamp in
        between, and a run that stops leaves no file with a wrong stamp.
        """
        ...

    def remove_files(self, paths: Collection[Path]) -> None:
        """Drop everything held for *paths*, for files that no longer exist."""
        ...

    def forget_stamps(self, paths: Collection[Path]) -> None:
        """Store ``STALE`` as the stamp of each of *paths* the store holds.

        Keep the chunks, so a search still finds the file, and the next
        refresh reads it again.
        """
        ...

    def clear(self) -> None:
        """Discard every indexed file, so the next refresh rebuilds."""
        ...

    def renew_words(self) -> None:
        """Make the words of each name those that this release makes.

        A search matches a query against them. Embed nothing, and write
        nothing when they are current, or when a newer release made them.
        """
        ...

    def chunking(self) -> str:
        """Return the chunking stamp the files were read under, or empty.

        The stamp names how files were divided into chunks. A refresh
        that finds a different one reads every file that it finds, leaves
        the others stale, and reuses every vector, because a vector is
        keyed by content.
        """
        ...

    def set_chunking(self, stamp: str, expected: str | None = None) -> None:
        """Record the chunking stamp the files are read under from now on.

        With *expected*, record it only while the store holds that stamp.
        An empty *expected* stands for a store with no stamp.
        Compare and write in one step, so another process cannot change the
        stamp in between.
        """
        ...

    def record_check(self, ended: float) -> None:
        """Record that a complete pass over the tree ended at *ended*.

        *ended* is in seconds of the wall clock. ``IndexCatalog.checked()``
        gives it to every program. Write nothing to the index itself, so a pass
        with no change costs a reader nothing. Call it inside ``writing()``.
        """
        ...


@runtime_checkable
class Stores(Protocol):
    """Contract for opening the stored index of a tree, and reading several as one.

    The application decides which indexes a search reads, which shared
    store each attaches, and whether their trees nest. An adapter only
    opens and joins what it is told.
    """

    def open(
        self,
        path: Path,
        tree: Path,
        scope: tuple[Path | None, Path | None],
        shared: Path | None,
        siblings: Sequence[Path],
    ) -> VectorStore:
        """Open the index file *path* of *tree* to write it.

        *scope* is the repository and the checkout of *tree*. *shared*
        is the store of the vectors of that repository, and *siblings*
        are the other indexes a sweep of it asks first. Raise
        ``StoreBusy`` when another process holds the index,
        ``StoreUnwritable`` when this process may not write it, and
        ``StoreTooNew`` when a newer ish wrote it.
        """
        ...

    def read(self, path: Path, tree: Path, shared: Path | None) -> VectorReader:
        """Open the index file *path* of *tree* to read it, and change nothing.

        Make, convert, and drop no table, and write no file. So the process
        needs no right to write. *shared* is as for ``open()``. Raise
        ``StoreTooOld`` for an index whose tables a writer must convert first,
        and ``StoreBusy`` and ``StoreTooNew`` as ``open()`` does.
        """
        ...

    def federate(
        self,
        readers: Sequence[VectorReader],
        scopes: Sequence[tuple[Path | None, Path | None]],
        *,
        disjoint: bool,
    ) -> VectorReader:
        """Return a reader of *readers* as one, with the scope of each.

        *disjoint* says that no tree of a reader sits inside another.
        """
        ...

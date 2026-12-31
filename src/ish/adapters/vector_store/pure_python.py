"""Pure Python adapter for the VectorStore protocol.

Hold everything in memory. Nothing survives the process, so every run
re-indexes from scratch. Use it for tests and for a run that must leave
no trace on disk.
"""

import math
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path

from ish.adapters.vector_store._words import row_key, split_identifier
from ish.application.ports.vector_store import (
    STALE,
    DivisionTest,
    Ranker,
    ResultFilter,
    file_test,
)
from ish.domain.chunk import Chunk
from ish.domain.match import Match
from ish.domain.rows import row_names
from ish.domain.stamp import FileStamp
from ish.domain.words import words_in


def _words(text: str) -> set[str]:
    """Split text into lowercase words, names included."""
    joined = f"{text} {split_identifier(text)}"
    return {_folded(word) for word in words_in(joined)}


def _folded(word: str) -> str:
    """Return *word* with no case, as the SQLite index folds it.

    The index reads a capital dotted I as ``i``, and both small forms of
    the Greek sigma as one letter.
    """
    return word.lower().replace("i\u0307", "i").replace("\u03c2", "\u03c3")


def cosine_similarity(v1: Sequence[float], v2: Sequence[float]) -> float:
    """Calculate the cosine similarity between two vectors.

    Return 1.0 for identical vectors, 0.0 for orthogonal, -1.0 for opposite.
    Return 0.0 safely if either vector has a magnitude of 0.
    Raise ``ValueError`` when the vectors have different dimensions.
    """
    dot = sum(a * b for a, b in zip(v1, v2, strict=True))
    norm1 = math.sqrt(sum(a * a for a in v1))
    norm2 = math.sqrt(sum(b * b for b in v2))

    if norm1 == 0.0 or norm2 == 0.0:
        return 0.0

    return dot / (norm1 * norm2)


class PurePythonVectorStore:
    """In-memory exact nearest-neighbor search using pure Python math.

    Exact for MVP-sized repositories with no external dependency.

    A session refreshes on one thread and searches on another. Each read
    goes over a copy of the list of files, so a file that a refresh adds
    does not stop a search.
    """

    def __init__(self, *, ranker: Ranker) -> None:
        """Hold nothing yet. *ranker* is the ranking policy a search runs."""
        self._rank = ranker
        self._stamps: dict[Path, FileStamp] = {}
        self._chunks: dict[Path, list[tuple[Chunk, str]]] = {}
        self._vectors: dict[str, Sequence[float]] = {}
        # The window hashes of each chunk hash, by the file that holds it.
        self._windows: dict[Path, dict[str, tuple[str, ...]]] = {}
        # The keys of the rows of each chunk, in the order of its file.
        self._rows: dict[Path, list[frozenset[int]]] = {}
        self._chunking = ""

    # ------------------------------------------------------------------
    # Index maintenance
    # ------------------------------------------------------------------

    def writing(
        self, *, wait: bool = False, on_wait: Callable[[], None] = lambda: None
    ) -> AbstractContextManager[None]:
        """Lock nothing. No other program reaches this store."""
        return nullcontext()

    def file_stamps(self) -> Mapping[str, FileStamp]:
        """Return the stamp held for every indexed file, by the text of its path."""
        return {str(path): stamp for path, stamp in list(self._stamps.items())}

    def missing_vectors(self, hashes: Collection[str]) -> set[str]:
        """Return the subset of *hashes* that has no stored vector."""
        return {digest for digest in hashes if digest not in self._vectors}

    def paths_without_vectors(self) -> Collection[str]:
        """Return each path with a chunk or a window that has no vector."""
        return {
            str(path)
            for path, held in self._chunks.items()
            if self.missing_vectors(
                [digest for _chunk, digest in held]
                + [window for each in self._windows[path].values() for window in each]
            )
        }

    def vectors(self, hashes: Collection[str]) -> Mapping[str, Sequence[float]]:
        """Return the vector of each of *hashes* the store holds."""
        return {d: self._vectors[d] for d in hashes if d in self._vectors}

    def add_vectors(self, vectors: Mapping[str, Sequence[float]]) -> None:
        """Store vectors by content hash."""
        self._vectors.update(vectors)

    def set_file(
        self,
        path: Path,
        stamp: FileStamp,
        chunks: Sequence[tuple[Chunk, str]],
        windows: Mapping[str, Sequence[str]] | None = None,
        divides: DivisionTest | None = None,
    ) -> None:
        """Replace everything held for *path*, the windows of its chunks with it."""
        refused = divides is not None and not divides(self._chunking)
        self._stamps[path] = STALE if refused else stamp
        self._chunks[path] = list(chunks)
        self._windows[path] = {
            digest: tuple(held) for digest, held in (windows or {}).items()
        }
        self._rows[path] = [
            frozenset(map(row_key, names))
            for names in row_names([chunk for chunk, _digest in chunks])
        ]

    def remove_files(self, paths: Collection[Path]) -> None:
        """Drop everything held for *paths*."""
        for path in paths:
            self._stamps.pop(path, None)
            self._chunks.pop(path, None)
            self._windows.pop(path, None)
            self._rows.pop(path, None)

    def forget_stamps(self, paths: Collection[Path]) -> None:
        """Store ``STALE`` as the stamp of *paths*, and keep their chunks."""
        for path in paths:
            if path in self._stamps:
                self._stamps[path] = STALE

    def clear(self) -> None:
        """Discard every indexed file. Keep the vectors, which are reusable."""
        self._stamps.clear()
        self._chunks.clear()
        self._windows.clear()
        self._rows.clear()

    def renew_words(self) -> None:
        """Do nothing. A search splits each name as it reads it."""

    def chunking(self) -> str:
        """Return the chunking stamp the files were read under, or empty."""
        return self._chunking

    def set_chunking(self, stamp: str, expected: str | None = None) -> None:
        """Record the chunking stamp, only in place of *expected* when it is given."""
        if expected is None or self._chunking == expected:
            self._chunking = stamp

    def record_check(self, ended: float) -> None:
        """Record nothing. No other program reads this store."""

    def close(self) -> None:
        """Release nothing. The store lives only in memory."""

    # ------------------------------------------------------------------
    # Query
    # ------------------------------------------------------------------

    def chunks(self) -> Sequence[Chunk]:
        """Return every chunk the store holds, ordered by path then line."""
        found = [
            chunk for entries in list(self._chunks.values()) for chunk, _ in entries
        ]
        found.sort(key=lambda c: (str(c.path), c.start_line))
        return found

    def count(self) -> int:
        """Return how many chunks the store holds."""
        return sum(len(entries) for entries in list(self._chunks.values()))

    def indexed_paths(self) -> Sequence[Path]:
        """Return every file the store has read, chunks or none."""
        return sorted(self._stamps)

    def chunk_paths(self) -> Sequence[Path]:
        """Return every file that holds at least one chunk."""
        return sorted(path for path, entries in list(self._chunks.items()) if entries)

    def search(
        self,
        query_vector: Sequence[float],
        query_text: str = "",
        limit: int = 5,
        keep: ResultFilter = None,
    ) -> Sequence[Match]:
        """Rank chunks by vector similarity, fused with a lexical order."""
        return self._rank(
            query_vector,
            query_text,
            limit,
            keep,
            semantic=self._semantic,
            lexical=self._lexical,
        )

    def rows_of(
        self,
        names: Sequence[str],
        query_vector: Sequence[float],
        limit: int,
        keep: ResultFilter = None,
    ) -> Sequence[Sequence[Match]]:
        """Return, for each name, the *limit* nearest chunks with a row of it."""
        keys = [row_key(name) for name in names]
        having: dict[int, set[Chunk]] = {key: set() for key in keys}
        for path, rows in list(self._rows.items()):
            chunks = self._chunks.get(path, ())
            for (chunk, _digest), held in zip(chunks, rows, strict=False):
                for key in held & having.keys():
                    having[key].add(chunk)
        each = set().union(*having.values())
        if not each or not any(query_vector):
            return [[] for _ in names]
        found = self._semantic(
            query_vector, len(each), lambda c: c in each and (keep is None or keep(c))
        )
        return [[m for m in found if m.chunk in having[key]][:limit] for key in keys]

    def _semantic(
        self, query_vector: Sequence[float], top: int, keep: ResultFilter = None
    ) -> list[Match]:
        """Return the *top* chunks *keep* allows, most similar first.

        Score a chunk with windows by the best of its own vector and theirs.
        """
        in_view = file_test(keep)
        scored: list[Match] = []
        for path, entries in list(self._chunks.items()):
            if in_view is not None and not in_view(path):
                continue
            windows = self._windows.get(path, {})
            for chunk, digest in entries:
                if keep is not None and not keep(chunk):
                    continue
                vectors = [
                    vector
                    for held in (digest, *windows.get(digest, ()))
                    if (vector := self._vectors.get(held)) is not None
                ]
                if vectors:
                    best = max(cosine_similarity(query_vector, v) for v in vectors)
                    scored.append(Match(chunk, best))
        scored.sort(key=lambda match: match.score, reverse=True)
        return scored[:top]

    def _lexical(
        self, query_text: str, limit: int, keep: ResultFilter = None
    ) -> list[Chunk]:
        """Return the *limit* chunks *keep* allows, most query words first."""
        wanted = _words(query_text)
        if not wanted:
            return []

        in_view = file_test(keep)
        scored: list[tuple[int, Chunk]] = []
        for path, entries in list(self._chunks.items()):
            if in_view is not None and not in_view(path):
                continue
            for chunk, _digest in entries:
                if keep is not None and not keep(chunk):
                    continue
                haystack = _words(f"{chunk.symbol or ''} {chunk.text}")
                overlap = len(wanted & haystack)
                if overlap:
                    scored.append((overlap, chunk))

        scored.sort(key=lambda pair: -pair[0])
        return [chunk for _score, chunk in scored[:limit]]

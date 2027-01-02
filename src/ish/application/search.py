"""Implement the search use case — refresh the index, then query it."""

import logging
import math
import weakref
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from ish.application.categories import Categorizer, category_of
from ish.application.index import Index, window_digests
from ish.application.ports.embedder import Embedder
from ish.application.ports.vector_store import (
    FileFilter,
    ResultFilter,
    StoreReplaced,
    StoreTooNew,
    VectorReader,
    file_test,
)
from ish.application.progress import ProgressCallback
from ish.application.ranking import (
    CANDIDATES,
    ROWS_FIRST,
    asked_names,
    reorder,
    with_rows,
)
from ish.domain.chunk import Chunk
from ish.domain.match import Match

log = logging.getLogger(__name__)

# What a warm-up embeds. The vector is thrown away. The request is
# what matters: it makes the daemon load the model.
WARM_QUERY = "warm the model"

OPENS = 5
"""How many times a writer opens an index that goes under it, before it stops."""


def again_when_replaced[T](run: Callable[[], T]) -> T:
    """Return what *run* returns, which opens an index and writes it.

    Call it again when the index went, or was built again, between the
    open and the lock. The new call decides again which index it opens,
    and whether there is one.
    """
    for _ in range(OPENS - 1):
        try:
            return run()
        except StoreReplaced as exc:
            log.info("%s Opening it again.", exc)
    return run()


class Search:
    """Orchestrate semantic search over a directory tree."""

    def __init__(
        self,
        *,
        embedder: Embedder,
        reader: VectorReader,
        index: Index | None = None,
        hybrid: bool = True,
        keep: ResultFilter = None,
        scope: Callable[[Path], bool] | None = None,
        kind_of: Categorizer = category_of,
        texts_of: Callable[[Sequence[Chunk], int], Mapping[Chunk, str]] | None = None,
        rows: bool = True,
    ) -> None:
        """Search what *reader* holds, refreshed by *index* when there is one.

        A search over several indexes at once has no index of its own to
        refresh: choosing one to write to would be wrong, so it reads
        what is stored.

        *keep* is the filter of a call that gives none. *scope* tells
        each path that a read may give, such as the paths under the tree
        when the index of a tree above it holds more. The scope holds
        for every read, whatever filter a call gives.

        *kind_of* gives the type of a chunk, and *texts_of* reads chunks for
        the order of the results. Without *texts_of*, a search gives the
        order of the reader. With *rows*, a name in the query also finds the
        chunks with a row of that name.
        """
        self._rows = rows
        self._kind_of = kind_of
        self._texts_of = texts_of
        self.embedder = embedder
        self._reader = reader
        self._index = index
        self._hybrid = hybrid
        self._keep = keep
        self._scope = scope

    def close(self) -> None:
        """Release the store."""
        self._reader.close()

    def close_unused(self) -> None:
        """Release the store once nobody holds this search any more."""
        weakref.finalize(self, self._reader.close)

    def build_index(
        self,
        root: Path,
        on_progress: ProgressCallback | None = None,
        *,
        wait: bool = False,
    ) -> int:
        """Bring the index in step with *root*. Return how many chunks it holds.

        Raise ``StoreBusy`` when another program refreshes the index, or
        wait for it with *wait*, as ``Index.refresh()`` does. Raise
        ``IndexLeft`` when this ish must not divide the files of the index
        again. The index is then as it was, and a search still reads it.

        Count rather than list, so a query does not read every stored
        chunk on its way to the few it will return.
        """
        if self._index is None:
            log.info("Searching stored indexes without refreshing")
        else:
            stats = self._index.refresh(root, on_progress, wait=wait)
            if stats.left is not None:
                raise stats.left
            log.info(
                "Index ready: %d files, %d chunks written, %d vectors embedded",
                stats.files_seen,
                stats.chunks_indexed,
                stats.vectors_embedded,
            )
        held = self._reader.count()
        if not held:
            log.warning("No chunks found to index.")
        return held

    def outgrown(self) -> bool:
        """Return True when a newer ish made its tables in an index that is open.

        A store looks at the version of its index before each read, so ask for
        a read that costs nothing.
        """
        try:
            self._reader.vectors(())
        except StoreTooNew:
            return True
        return False

    def held(self) -> int:
        """Return how many chunks the reader holds now, without refreshing.

        Count what the store holds, the scope aside. A count is cheap,
        and a client asks for one on each poll.
        """
        return self._reader.count()

    def warm(self) -> None:
        """Load the model behind the backend before anyone waits on it.

        A daemon unloads an idle model and loads it again on the next
        request, which costs seconds. Pay that here, off the keystroke
        path, so the first query answers as fast as the second. Report
        a failure at INFO and leave it: the first real query meets the
        same failure and names it to the person waiting.
        """
        try:
            self.embedder.embed_query(WARM_QUERY)
        except Exception as exc:  # noqa: BLE001 - the first query reports it
            log.info("Cannot warm the backend: %s", exc)

    def indexed_paths(self) -> Sequence[Path]:
        """Return every file in the scope that the store has read, chunks or none."""
        paths = self._reader.indexed_paths()
        scope = self._scope
        return paths if scope is None else [path for path in paths if scope(path)]

    def chunk_paths(self) -> Sequence[Path]:
        """Return every file that holds at least one chunk."""
        return self._reader.chunk_paths()

    def all_chunks(self, keep: ResultFilter = None) -> list[Chunk]:
        """Return the chunks the store holds, for a plain listing.

        Apply the same result filter a search would, so the listing and
        the search agree on what is in view.
        """
        chosen = self._narrowed(keep)
        chunks = self._reader.chunks()
        if chosen is None:
            return list(chunks)
        return [chunk for chunk in chunks if chosen(chunk)]

    def passage(self, chunk: Chunk, query: str) -> str | None:
        """Return the window of *chunk* nearest *query*, or None when it has none.

        *chunk* carries its text as the index parsed it. Score each window
        by the vector the index stored for it, so nothing is embedded but
        the query, which the embedder has already seen. A reader then sees
        the few lines that matched, not the first lines of the section.
        """
        pairs = window_digests(chunk)
        if not pairs or not query.strip():
            return None
        stored = self._reader.vectors([digest for _window, digest in pairs])
        if not stored:
            return None
        query_vector = self.embedder.embed_query(query)
        scored = [
            (_cosine(query_vector, stored[digest]), window)
            for window, digest in pairs
            if digest in stored
        ]
        return max(scored, key=lambda pair: pair[0])[1]

    def search(
        self,
        query: str,
        limit: int = 5,
        keep: ResultFilter = None,
        hybrid: bool | None = None,
        named: ResultFilter = None,
        widened: str = "",
    ) -> Sequence[Match]:
        """Query the vector store with the semantic query.

        Accept a filter for this call alone, so a long-lived interface
        can narrow one search without rebuilding anything.

        *named* is the filter of the chunks with a row of a name in the query. It
        is *keep* when a call gives none. A table that *keep* hides can hold the one
        row that the name asks for.

        *widened* is the query with the words of a wordbook in it, and takes its
        place. A query of one word can be a name, so its own rules still hold for it.
        When it is no name, the words of the wordbook can hold one.
        """
        asked = query
        if widened:
            query = widened
            asked = asked if len(asked.split()) == 1 else widened
        log.info("Embedding search query...")
        query_vector = self.embedder.embed_query(query)
        if not query_vector:
            return []

        log.info("Searching vector store...")
        use_hybrid = self._hybrid if hybrid is None else hybrid
        chosen = self._narrowed(keep)
        in_rows = chosen if named is None else self._narrowed(named)
        if not use_hybrid:
            return self._reader.search(query_vector, "", limit=limit, keep=chosen)
        kind_of, texts_of = self._kind_of, self._texts_of
        width = limit if texts_of is None else max(limit, CANDIDATES)
        found = self._reader.search(query_vector, query, limit=width, keep=chosen)
        if texts_of is not None:
            found = reorder(asked, found, width, kind_of=kind_of, texts_of=texts_of)
        if self._rows:
            found = with_rows(
                asked if asked_names(asked) else query,
                found,
                rows_of=lambda names: self._reader.rows_of(
                    names, query_vector, ROWS_FIRST, in_rows
                ),
                kind_of=kind_of,
            )
        return found[:limit]

    def _narrowed(self, keep: ResultFilter) -> ResultFilter:
        """Return the filter of one read: *keep*, or the default, inside the scope.

        A filter of a call takes the place of the default filter, which
        holds the filters of the configuration. It never takes the place
        of the scope.

        The scope judges a path, so it is a test of a file too, joined to
        the one of the filter. The test of a chunk asks the scope again,
        so each chunk of a result passes it.
        """
        chosen = keep or self._keep
        scope = self._scope
        if scope is None:
            return chosen
        if chosen is None:
            return FileFilter(lambda chunk: scope(chunk.path), scope)
        in_view = file_test(chosen)
        return FileFilter(
            lambda chunk: scope(chunk.path) and chosen(chunk),
            scope if in_view is None else lambda path: in_view(path) and scope(path),
        )


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    """Return the cosine similarity of two vectors, and 0 for a zero vector."""
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0

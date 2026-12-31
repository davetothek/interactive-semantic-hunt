"""Search several indexes as one.

A tree is often indexed in parts, because a submodule or a subdirectory
was searched on its own. Searching a directory above them should reach
everything below it without rebuilding a single index over the lot.

Only reading is shared. A search from a parent must never rewrite,
prune, or delete what belongs to a subtree, so this reader offers no
way to write. A refresh goes to the one index whose tree was named,
and the composition root hands that index to the refresh directly.
"""

import logging
from collections.abc import Collection, Iterable, Mapping, Sequence
from pathlib import Path

from ish.application.ports.vector_store import ResultFilter, VectorReader
from ish.domain.chunk import Chunk
from ish.domain.match import Match

log = logging.getLogger(__name__)


class FederatedReader:
    """Read from many indexes as if they were one."""

    def __init__(
        self,
        readers: Sequence[VectorReader],
        *,
        disjoint: bool = False,
        scopes: Sequence[tuple[Path | None, Path | None]] = (),
    ) -> None:
        """Read *readers* as one.

        Say *disjoint* when no reader's tree sits inside another's. A
        chunk names its path, so indexes of trees that do not nest
        cannot hold the same chunk, and a count is then a sum.

        Name in *scopes*, one per reader, the repository and the
        checkout each index belongs to. Two checkouts of one repository
        hold the same chunk under two paths, and a search shows it once.
        """
        self._readers = list(readers)
        self._disjoint = disjoint
        self._scopes = list(scopes) or [(None, None)] * len(self._readers)
        log.debug("Federating %d indexes", len(self._readers))

    def chunks(self) -> Sequence[Chunk]:
        """Return every chunk from every index, ordered by path then line.

        Drop a repeat. Indexing a tree and one of its subdirectories
        stores the same chunk twice, and a listing must show it once.
        """
        seen: set[Chunk] = set()
        for reader in self._readers:
            seen.update(reader.chunks())
        return sorted(seen, key=lambda c: (str(c.path), c.start_line))

    def count(self) -> int:
        """Return how many distinct chunks the indexes hold together.

        Two nested indexes may hold one chunk, so the answer needs the
        chunks themselves. Indexes that do not nest share nothing, and
        each one counts its own rows. Measured on 7 indexes holding
        72,995 chunks: listing them to count cost 0.92 s a query.
        """
        if len(self._readers) == 1:
            return self._readers[0].count()
        if self._disjoint:
            return sum(reader.count() for reader in self._readers)
        return len(self.chunks())

    def indexed_paths(self) -> Sequence[Path]:
        """Return every file any index has read, each once."""
        seen: set[Path] = set()
        for reader in self._readers:
            seen.update(reader.indexed_paths())
        return sorted(seen)

    def chunk_paths(self) -> Sequence[Path]:
        """Return every file that holds a chunk in any index, each once."""
        seen: set[Path] = set()
        for reader in self._readers:
            seen.update(reader.chunk_paths())
        return sorted(seen)

    def search(
        self,
        query_vector: Sequence[float],
        query_text: str = "",
        limit: int = 5,
        keep: ResultFilter = None,
    ) -> Sequence[Match]:
        """Merge the best results from every index.

        Ask each index for a full page, then keep the best overall. Every
        index holds vectors from the same model, so the scores compare.

        Show a chunk once. A tree and its subdirectory may both hold it
        under one path, and two checkouts of one repository hold it
        under two. The first reader is the tree the search started in,
        so at an equal score its path is the one shown.
        """
        return self._best(
            (reader.search(query_vector, query_text, limit, keep), scope)
            for reader, scope in zip(self._readers, self._scopes, strict=True)
        )[:limit]

    def rows_of(
        self,
        names: Sequence[str],
        query_vector: Sequence[float],
        limit: int,
        keep: ResultFilter = None,
    ) -> Sequence[Sequence[Match]]:
        """Merge the best chunks with a row of each name, as ``search()`` does."""
        answers = [
            reader.rows_of(names, query_vector, limit, keep) for reader in self._readers
        ]
        return [
            self._best(
                (answer[at], scope)
                for answer, scope in zip(answers, self._scopes, strict=True)
            )[:limit]
            for at in range(len(names))
        ]

    def _best(
        self, answers: Iterable[tuple[Sequence[Match], tuple[Path | None, Path | None]]]
    ) -> list[Match]:
        """Return the matches of every index in one order, each chunk once."""
        best: dict[tuple, tuple[Chunk, float]] = {}
        for matches, scope in answers:
            for chunk, score in matches:
                key = _same_chunk(chunk, scope)
                if score > best.get(key, (chunk, float("-inf")))[1]:
                    best[key] = (chunk, score)

        ranked = sorted(best.values(), key=lambda pair: pair[1], reverse=True)
        return [Match(chunk, score) for chunk, score in ranked]

    def vectors(self, hashes: Collection[str]) -> Mapping[str, Sequence[float]]:
        """Return the vector of each of *hashes* that any index holds.

        Ask each index also for no hash, because each store then says whether
        this ish can still read it.
        """
        found: dict[str, Sequence[float]] = {}
        for reader in self._readers:
            wanted = [d for d in hashes if d not in found]
            if hashes and not wanted:
                break
            found.update(reader.vectors(wanted))
        return found

    def close(self) -> None:
        """Release every index."""
        for reader in self._readers:
            reader.close()


def _same_chunk(chunk: Chunk, scope: tuple[Path | None, Path | None]) -> tuple:
    """Return what makes *chunk* the same chunk in another checkout.

    Inside a checkout, a chunk is named by its path from the top of
    that checkout, so a copy in another checkout of the same repository
    names the same thing. Outside one, the path itself names it.
    """
    repository, checkout = scope
    path = chunk.path
    if checkout is not None and checkout in path.parents:
        path = path.relative_to(checkout)
    return (repository, path, *chunk.identity)

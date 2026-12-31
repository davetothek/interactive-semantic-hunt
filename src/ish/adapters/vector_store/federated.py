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
import os
from collections.abc import Collection, Hashable, Mapping, Sequence
from pathlib import Path

from ish.application.ports.vector_store import ResultFilter, VectorReader
from ish.domain.chunk import Chunk
from ish.domain.match import Match

log = logging.getLogger(__name__)

# The most results to ask one index for when repeats make a page short. A store
# names each result in one statement, and SQLite limits the variables of it.
WIDEST_PAGE = 20_000

# The parts of a path, as ``_parts()`` gives them.
_Parts = tuple[str, ...]

# A repository, the top of one of its checkouts, and the top of each checkout
# inside that one that is no part of it.
_Checkout = tuple[_Parts, _Parts, set[_Parts]]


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
        listing names a chunk by its path, so indexes of trees that do
        not nest list no chunk twice, and a count is then a sum.

        Name in *scopes*, one per reader, the repository and the
        checkout each index belongs to. Two checkouts of one repository
        hold the same chunk under two paths, and a search shows it once.
        """
        self._readers = list(readers)
        self._disjoint = disjoint
        self._held = _held_by(scopes or [(None, None)] * len(self._readers))
        log.debug("Federating %d indexes", len(self._readers))

    def chunks(self) -> Sequence[Chunk]:
        """Return every chunk from every index, ordered by path then line.

        Drop a repeat. Indexing a tree and one of its subdirectories
        stores the same chunk twice, and a listing must show it once.

        Keep a chunk of each checkout. A caller filters the listing by
        path, so one checkout must not hide the files of another.
        """
        found: dict[Hashable, Chunk] = {}
        for reader in self._readers:
            for chunk in reader.chunks():
                found.setdefault(_same_chunk(chunk.path, chunk), chunk)
        return sorted(found.values(), key=lambda c: (str(c.path), c.start_line))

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

        One index can hold a chunk under two paths, so a full page of it can
        give fewer chunks than *limit*. When the page of the search is short
        for that reason, ask each index for a wider one, of at most
        ``WIDEST_PAGE`` results.
        """
        width = limit
        while True:
            pages = [
                reader.search(query_vector, query_text, width, keep)
                for reader in self._readers
            ]
            found = self._joined(pages)
            more = any(len(page) == width for page in pages)
            if len(found) >= limit or not more or width * 2 > WIDEST_PAGE:
                return found[:limit]
            width *= 2

    def rows_of(
        self,
        names: Sequence[str],
        query_vector: Sequence[float],
        limit: int,
        keep: ResultFilter = None,
    ) -> Sequence[Sequence[Match]]:
        """Merge the best chunks with a row of each name, each chunk once."""
        answers = [
            reader.rows_of(names, query_vector, limit, keep) for reader in self._readers
        ]
        return [
            self._joined([answer[at] for answer in answers])[:limit]
            for at in range(len(names))
        ]

    def _joined(self, pages: Sequence[Sequence[Match]]) -> list[Match]:
        """Return each chunk of *pages* once, the best first.

        Take the page of each reader, in the order of the readers.
        """
        names = _Names()
        named = [
            (names.join(_names_of(chunk.path, held)), chunk, score)
            for page, held in zip(pages, self._held, strict=True)
            for chunk, score in page
        ]
        best: dict[Hashable, Match] = {}
        for name, chunk, score in named:
            key = _same_chunk(names.first(name), chunk)
            if key not in best or score > best[key].score:
                best[key] = Match(chunk, score)
        return sorted(best.values(), key=lambda match: match.score, reverse=True)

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


def _same_chunk(file: Hashable, chunk: Chunk) -> Hashable:
    """Return what makes *chunk* of *file* the same chunk in another index."""
    return file, chunk.identity


def _names_of(path: Path, held: Sequence[_Checkout]) -> list[Hashable]:
    """Return each name of the file at *path*. Two files with one name are one place.

    The path is a name. The file has one more in each checkout of *held*: the
    repository, and the path from the top of the checkout. A copy of the file in
    another checkout of that repository has the same one. A file of a checkout
    that is no part of the outer one has no name there.
    """
    parts = _parts(path)
    return [
        parts,
        *(
            (repository, parts[len(top) :])
            for repository, top, apart in held
            if parts[: len(top)] == top
            and not any(parts[: len(inner)] == inner for inner in apart)
        ),
    ]


def _held_by(
    scopes: Sequence[tuple[Path | None, Path | None]],
) -> list[list[_Checkout]]:
    """Return the checkouts that hold the files of an index, for each of *scopes*.

    The checkout of the index holds them. A checkout around that one does too when
    git keeps the repository of the index as a submodule of the outer repository.

    Any other checkout is no part of the one around it. Two worktrees can hold
    different repositories in one folder, and each file of them is a place of its
    own. The scopes alone say what is a checkout. A repository with no index in
    the search counts as a folder of the checkout around it.
    """
    repositories = {
        _parts(checkout): _parts(repository)
        for repository, checkout in scopes
        if repository is not None and checkout is not None
    }
    known = set(repositories.values())
    main = {
        top: _in_main_checkout(repository, known)
        for top, repository in repositories.items()
    }
    apart: dict[_Parts, set[_Parts]] = {top: set() for top in main}
    found: list[list[_Checkout]] = []
    for _, checkout in scopes:
        own = () if checkout is None else _parts(checkout)
        repository = main.get(own, ())
        tops = [own[:depth] for depth in range(len(own) + 1) if own[:depth] in main]
        held = [t for t in tops if t == own or _is_submodule(repository, main[t])]
        for top in set(tops).difference(held):
            apart[top].add(own)
        found.append([(main[top], top, apart[top]) for top in held])
    return found


def _is_submodule(repository: _Parts, outer: _Parts) -> bool:
    """Return True when git keeps *repository* as a submodule of *outer*."""
    folder = (*outer, "modules")
    return repository[: len(folder)] == folder


def _in_main_checkout(repository: _Parts, known: Collection[_Parts]) -> _Parts:
    """Return where git keeps the submodule *repository* for the main checkout.

    That is ``modules/SUBMODULE`` of the repository around it. For a worktree, git
    keeps the same submodule in ``worktrees/WORKTREE/modules/SUBMODULE``. Look for
    these folders only inside a repository of *known*, because a person can give
    a folder such a name. Return any other repository as it is.
    """
    for at in range(len(repository) - 2):
        outer, inner = repository[:at], repository[at + 2 :]
        if (repository[at], inner[0]) == ("worktrees", "modules") and outer in known:
            return _in_main_checkout(outer + inner, known)
    return repository


def _parts(path: Path) -> _Parts:
    """Return the parts of *path*, as the file system compares them."""
    return tuple(map(os.path.normcase, path.parts))


class _Names:
    """Join the names that stand for one file."""

    def __init__(self) -> None:
        self._above: dict[Hashable, Hashable] = {}

    def join(self, names: Sequence[Hashable]) -> Hashable:
        """Make each of *names* stand for one file. Return one of them.

        Put the others below the last name, which the copies of the file share.
        Each name is then near the first one, also with many copies.
        """
        *others, one = map(self.first, names)
        self._above.update(dict.fromkeys(others, one))
        return one

    def first(self, name: Hashable) -> Hashable:
        """Return the name that stands for each name of the file of *name*."""
        while (above := self._above.get(name, name)) != name:
            name = above
        return name

"""Test searching several indexes as one."""

from collections.abc import Iterable
from dataclasses import replace
from itertools import permutations
from pathlib import Path

import pytest

from ish.adapters.vector_store.federated import FederatedReader, _Names
from ish.adapters.vector_store.pure_python import PurePythonVectorStore
from ish.application.ports.vector_store import VectorReader, VectorStore
from ish.application.ranking import rank
from ish.domain.chunk import Chunk
from ish.domain.location import PageRange
from ish.domain.stamp import FileStamp

STAMP = FileStamp(mtime_ns=1, size=1)


def chunk(symbol: str, path: str = "a.py") -> Chunk:
    return Chunk(
        path=Path(path),
        text=f"def {symbol}(): pass",
        kind="function",
        language="python",
        symbol=symbol,
        start_line=1,
        end_line=1,
    )


def store_with(*entries: tuple[str, list[float]]) -> PurePythonVectorStore:
    store = PurePythonVectorStore(ranker=rank)
    store.add_vectors(dict(entries))
    store.set_file(
        Path(f"{entries[0][0]}.py"),
        STAMP,
        [(chunk(name, f"{name}.py"), name) for name, _ in entries],
    )
    return store


class TestPortCompliance:
    def test_reads(self) -> None:
        assert isinstance(FederatedReader([]), VectorReader)

    def test_cannot_be_written(self) -> None:
        """A search from a parent must never rewrite a subtree's index."""
        assert not isinstance(FederatedReader([]), VectorStore)


class TestReading:
    """Verify that every index is searched."""

    def test_results_come_from_all_indexes(self) -> None:
        primary = store_with(("alpha", [1.0, 0.0]))
        other = store_with(("beta", [0.9, 0.1]))
        federated = FederatedReader([primary, other])

        found = {c.symbol for c, _ in federated.search([1.0, 0.0], limit=5)}
        assert found == {"alpha", "beta"}

    def test_ranking_is_global(self) -> None:
        """The best match wins even when it is not in the primary."""
        primary = store_with(("far", [0.0, 1.0]))
        other = store_with(("near", [1.0, 0.0]))
        federated = FederatedReader([primary, other])

        results = federated.search([1.0, 0.0], limit=2)
        assert results[0][0].symbol == "near"

    def test_limit_applies_across_indexes(self) -> None:
        stores = [store_with((f"s{i}", [1.0, float(i) / 10])) for i in range(4)]
        federated = FederatedReader(stores)
        assert len(federated.search([1.0, 0.0], limit=2)) == 2

    def test_chunks_lists_every_index(self) -> None:
        federated = FederatedReader(
            [store_with(("alpha", [1.0])), store_with(("beta", [1.0]))]
        )
        assert {c.symbol for c in federated.chunks()} == {"alpha", "beta"}

    def test_a_repeated_chunk_appears_once(self) -> None:
        """A tree and its subdirectory both hold the same chunk."""
        shared = store_with(("same", [1.0, 0.0]))
        duplicate = store_with(("same", [1.0, 0.0]))
        federated = FederatedReader([shared, duplicate])

        assert len(federated.chunks()) == 1
        assert len(federated.search([1.0, 0.0], limit=5)) == 1

    def test_one_index_counts_without_listing(self) -> None:
        class Counting(PurePythonVectorStore):
            listed = 0

            def chunks(self):
                Counting.listed += 1
                return super().chunks()

        only = Counting(ranker=rank)
        only.add_vectors({"a": [1.0]})
        only.set_file(Path("a.py"), STAMP, [(chunk("a"), "a")])
        assert FederatedReader([only]).count() == 1
        assert Counting.listed == 0

    def test_several_indexes_count_each_chunk_once(self) -> None:
        shared = store_with(("same", [1.0, 0.0]))
        duplicate = store_with(("same", [1.0, 0.0]))
        assert FederatedReader([shared, duplicate]).count() == 1

    def test_disjoint_indexes_count_without_listing(self) -> None:
        """Indexes of trees that do not nest cannot share a chunk.

        Listing 72,995 chunks to count them cost 0.92 s a query on a
        root that read 7 sibling indexes. A sum of counts costs a row
        count each.
        """

        class Counting(PurePythonVectorStore):
            listed = 0

            def chunks(self):
                Counting.listed += 1
                return super().chunks()

        stores = []
        for name in ("alpha", "beta", "gamma"):
            store = Counting(ranker=rank)
            store.add_vectors({name: [1.0]})
            store.set_file(Path(f"{name}.py"), STAMP, [(chunk(name), name)])
            stores.append(store)

        assert FederatedReader(stores, disjoint=True).count() == 3
        assert Counting.listed == 0

    def test_indexed_paths_join_every_index_once(self) -> None:
        one = store_with(("alpha", [1.0]))
        two = store_with(("alpha", [1.0]))
        two.set_file(Path("empty.adoc"), STAMP, [])
        federated = FederatedReader([one, two])
        assert federated.indexed_paths() == [Path("alpha.py"), Path("empty.adoc")]

    def test_chunk_paths_join_every_index_once_and_skip_a_file_with_none(
        self,
    ) -> None:
        one = store_with(("alpha", [1.0]))
        two = store_with(("beta", [0.5]))
        two.set_file(Path("empty.adoc"), STAMP, [])
        three = store_with(("alpha", [1.0]))
        federated = FederatedReader([one, two, three])
        assert federated.chunk_paths() == [Path("alpha.py"), Path("beta.py")]

    def test_the_same_chunk_in_two_checkouts_is_shown_once(self) -> None:
        """Two checkouts hold the chunk under two paths. One result, from the first."""
        repo = Path("/repo")
        main = store_with(("same", [1.0, 0.0]))
        main.set_file(
            Path("/main/src/same.py"),
            STAMP,
            [(chunk("same", "/main/src/same.py"), "same")],
        )
        other = store_with(("same", [1.0, 0.0]))
        other.set_file(
            Path("/wt/src/same.py"), STAMP, [(chunk("same", "/wt/src/same.py"), "same")]
        )
        federated = FederatedReader(
            [main, other],
            scopes=[(repo / ".git", Path("/main")), (repo / ".git", Path("/wt"))],
        )
        results = federated.search([1.0, 0.0], limit=5)
        shown = [c.path for c, _ in results if c.path.is_absolute()]
        assert shown == [Path("/main/src/same.py")]

    def test_the_same_path_in_two_repositories_is_two_results(self) -> None:
        one = store_with(("alpha", [1.0, 0.0]))
        one.set_file(Path("/a/src/x.py"), STAMP, [(chunk("x", "/a/src/x.py"), "alpha")])
        two = store_with(("beta", [1.0, 0.0]))
        two.set_file(Path("/b/src/x.py"), STAMP, [(chunk("x", "/b/src/x.py"), "beta")])
        federated = FederatedReader(
            [one, two],
            scopes=[(Path("/a/.git"), Path("/a")), (Path("/b/.git"), Path("/b"))],
        )
        found = {c.path for c, _ in federated.search([1.0, 0.0], limit=5)}
        assert {Path("/a/src/x.py"), Path("/b/src/x.py")} <= found

    def test_without_scopes_a_path_names_the_chunk(self) -> None:
        one = store_with(("alpha", [1.0, 0.0]))
        one.set_file(Path("/a/x.py"), STAMP, [(chunk("x", "/a/x.py"), "alpha")])
        two = store_with(("beta", [1.0, 0.0]))
        two.set_file(Path("/b/x.py"), STAMP, [(chunk("x", "/b/x.py"), "beta")])
        federated = FederatedReader([one, two])
        found = {c.path for c, _ in federated.search([1.0, 0.0], limit=5)}
        assert {Path("/a/x.py"), Path("/b/x.py")} <= found

    def test_close_releases_every_index(self) -> None:
        class Closing(PurePythonVectorStore):
            closed = 0

            def close(self) -> None:
                Closing.closed += 1

        FederatedReader([Closing(ranker=rank), Closing(ranker=rank)]).close()
        assert Closing.closed == 2


# A manual of a workshop. Its specifications are a submodule, and each
# repository has a worktree beside it. git gives the submodule of a
# worktree a repository of its own.
MANUAL, SPECS = Path("/manual"), Path("/manual/specs")
OTHER_MANUAL, OTHER_SPECS = Path("/manual-next"), Path("/manual-next/specs")
SPECS_BESIDE = Path("/specs-next")
MANUAL_GIT = MANUAL / ".git"
SPECS_GIT = MANUAL_GIT / "modules" / "specs"
OTHER_SPECS_GIT = MANUAL_GIT / "worktrees" / "manual-next" / "modules" / "specs"
REPOSITORY = {
    MANUAL: MANUAL_GIT,
    OTHER_MANUAL: MANUAL_GIT,
    SPECS: SPECS_GIT,
    SPECS_BESIDE: SPECS_GIT,
    OTHER_SPECS: OTHER_SPECS_GIT,
}


def index_of(*files: Path, step: float = 0.0) -> VectorStore:
    """Return an index with one chunk for each of *files*, named after its stem.

    With a *step*, each file scores lower than the one before it.
    """
    store = PurePythonVectorStore(ranker=rank)
    for number, path in enumerate(files):
        store.add_vectors({path.stem: [1.0, number * step]})
        store.set_file(path, STAMP, [(chunk(path.stem, str(path)), path.stem)])
    return store


def reader_of(
    checkouts: Iterable[Path], indexes: dict[Path, VectorStore]
) -> FederatedReader:
    """Return a reader of the index of each of *checkouts*, in that order."""
    order = list(checkouts)
    return FederatedReader(
        [indexes[tree] for tree in order],
        scopes=[(REPOSITORY[tree], tree) for tree in order],
    )


def shown(reader: VectorReader, limit: int = 10) -> list[Path]:
    """Return the path of each result of a search of *reader*."""
    return [match.chunk.path for match in reader.search([1.0, 0.0], limit=limit)]


class TestASubmoduleWithAnIndexOfItsOwn:
    """One file is one result, whatever repository each index belongs to.

    The index of a repository names the files of a submodule from the top of
    the repository. The index of the submodule names them from its own top.
    """

    @pytest.mark.parametrize("order", [(MANUAL, SPECS), (SPECS, MANUAL)])
    def test_each_file_comes_once(self, order) -> None:
        pump, valve = SPECS / "pump.adoc", SPECS / "valve.adoc"
        cover = MANUAL / "cover.adoc"
        reader = reader_of(
            order,
            {MANUAL: index_of(cover, pump, valve), SPECS: index_of(pump, valve)},
        )
        assert sorted(shown(reader)) == [cover, pump, valve]
        assert [c.path for c in reader.chunks()] == [cover, pump, valve]
        assert reader.count() == 3
        assert reader.indexed_paths() == [cover, pump, valve]
        assert reader.chunk_paths() == [cover, pump, valve]

    @pytest.mark.parametrize("order", [(MANUAL, SPECS), (SPECS, MANUAL)])
    def test_the_limit_is_filled(self, order) -> None:
        files = [SPECS / f"pump{number}.adoc" for number in range(20)]
        indexes = {tree: index_of(*files, step=0.1) for tree in order}
        assert shown(reader_of(order, indexes), limit=10) == files[:10]

    def test_the_best_score_wins(self) -> None:
        cover, pump = MANUAL / "cover.adoc", SPECS / "pump.adoc"
        indexes = {MANUAL: index_of(cover, pump, step=1.0), SPECS: index_of(pump)}
        found = reader_of([MANUAL, SPECS], indexes).search([1.0, 0.0])
        assert {m.chunk.path: m.score for m in found} == {
            cover: pytest.approx(1.0),
            pump: pytest.approx(1.0),
        }
        assert len(found) == 2

    @pytest.mark.parametrize("order", [(MANUAL, SPECS), (SPECS, MANUAL)])
    def test_the_same_name_at_both_tops_is_two_files(self, order) -> None:
        above, below = MANUAL / "pump.adoc", SPECS / "pump.adoc"
        reader = reader_of(
            order, {MANUAL: index_of(above, below), SPECS: index_of(below)}
        )
        assert sorted(shown(reader)) == [above, below]

    def test_a_file_at_the_place_of_the_submodule(self) -> None:
        """An older index can hold a file where the submodule is now."""
        pump = SPECS / "pump.adoc"
        reader = reader_of(
            [MANUAL, SPECS], {MANUAL: index_of(SPECS), SPECS: index_of(pump)}
        )
        assert shown(reader) == [SPECS, pump]


class TestASubmoduleAndAWorktree:
    """A chunk comes once from every index together, in each order of them.

    The first index of the order names the file.
    """

    @pytest.mark.parametrize(
        "checkouts",
        [
            # The index of the manual shares no repository with that worktree.
            pytest.param([MANUAL, SPECS, SPECS_BESIDE], id="of-the-submodule"),
            pytest.param([MANUAL, SPECS, OTHER_MANUAL], id="of-the-repository"),
            # git names two repositories, and each is ``specs`` of the manual.
            pytest.param(
                [MANUAL, SPECS, OTHER_MANUAL, OTHER_SPECS], id="with-its-submodule"
            ),
            pytest.param(list(REPOSITORY), id="of-each"),
        ],
    )
    def test_one_result_in_each_order(self, checkouts) -> None:
        pump, other = SPECS / "pump.adoc", OTHER_SPECS / "pump.adoc"
        files = {
            MANUAL: pump,
            SPECS: pump,
            OTHER_MANUAL: other,
            OTHER_SPECS: other,
            SPECS_BESIDE: SPECS_BESIDE / "pump.adoc",
        }
        indexes = {tree: index_of(path) for tree, path in files.items()}
        for order in permutations(checkouts):
            assert shown(reader_of(order, indexes)) == [files[order[0]]], order

    def test_a_worktree_of_each_repository_that_holds_the_submodule(self) -> None:
        """One worktree of the submodule can lie in the tree of another repository."""
        shop = Path("/shop")
        inside = shop / "specs"
        scopes = {
            MANUAL: (MANUAL_GIT, MANUAL),
            SPECS: (SPECS_GIT, SPECS),
            shop: (shop / ".git", shop),
            inside: (SPECS_GIT, inside),
        }
        files = {
            MANUAL: SPECS / "pump.adoc",
            SPECS: SPECS / "pump.adoc",
            shop: inside / "pump.adoc",
            inside: inside / "pump.adoc",
        }
        for order in permutations(scopes):
            reader = FederatedReader(
                [index_of(files[tree]) for tree in order],
                scopes=[scopes[tree] for tree in order],
            )
            assert shown(reader) == [files[order[0]]], order

    def test_a_worktree_inside_its_own_checkout(self) -> None:
        """The index of the outer one can hold the files of both."""
        inside = MANUAL / "trees" / "next"
        cover, copy = MANUAL / "cover.adoc", inside / "cover.adoc"
        outer, inner = index_of(cover, copy), index_of(copy)
        for readers, tops, first in (
            ([outer, inner], [MANUAL, inside], cover),
            ([inner, outer], [inside, MANUAL], copy),
        ):
            reader = FederatedReader(
                readers, scopes=[(MANUAL_GIT, top) for top in tops]
            )
            assert shown(reader) == [first]

    def test_a_tree_in_no_repository_keeps_its_files(self) -> None:
        """Two such trees share nothing, and neither joins a checkout beside it."""
        trees = [MANUAL, Path("/notes"), Path("/drafts")]
        files = [tree / "pump.adoc" for tree in trees]
        reader = FederatedReader(
            [index_of(path) for path in files],
            scopes=[(MANUAL_GIT, MANUAL), (None, None), (None, None)],
        )
        assert shown(reader) == files

    def test_a_listing_names_the_file_of_each_checkout(self) -> None:
        """A filter on the path runs after the listing, so no path is left out."""
        one, two = MANUAL / "cover.adoc", OTHER_MANUAL / "cover.adoc"
        reader = reader_of(
            [MANUAL, OTHER_MANUAL], {MANUAL: index_of(one), OTHER_MANUAL: index_of(two)}
        )
        both = {one, two}
        assert {c.path for c in reader.chunks()} == both
        assert set(reader.indexed_paths()) == set(reader.chunk_paths()) == both
        assert reader.count() == 2


# A tool that each worktree of the manual cloned for itself. git keeps each clone
# in its own folder, so the two are different repositories at one relative path.
TOOL, OTHER_TOOL = MANUAL / "tool", OTHER_MANUAL / "tool"


class TestARepositoryInEachWorktree:
    """Two repositories at one relative path of two worktrees are two places.

    They are one folder when git says so. They are also one when no index says that
    either is a repository of its own, and an index of each worktree gives the file.
    """

    @staticmethod
    def shown_in_each_order(
        indexes: dict[tuple[Path | None, Path | None], list[Path]],
    ) -> set[tuple[Path, ...]]:
        """Return the results of a search of *indexes*, in each order of them.

        Map the repository and the checkout of each index to its files.
        """
        return {
            tuple(
                sorted(
                    shown(
                        FederatedReader(
                            [index_of(*indexes[scope]) for scope in order],
                            scopes=order,
                        )
                    )
                )
            )
            for order in permutations(indexes)
        }

    @pytest.mark.parametrize(
        "holding",
        [(), (MANUAL,), (OTHER_MANUAL,), (MANUAL, OTHER_MANUAL)],
        ids=["none", "one", "other", "both"],
    )
    def test_each_shows_its_file(self, holding) -> None:
        """An index of a worktree can hold the files of the tool, as with git off."""
        readme, other = TOOL / "readme.adoc", OTHER_TOOL / "readme.adoc"
        found = self.shown_in_each_order(
            {
                (MANUAL_GIT, MANUAL): [readme] if MANUAL in holding else [],
                (MANUAL_GIT, OTHER_MANUAL): [other] if OTHER_MANUAL in holding else [],
                (TOOL / ".git", TOOL): [readme],
                (OTHER_TOOL / ".git", OTHER_TOOL): [other],
            }
        )
        assert found == {(readme, other)}

    @pytest.mark.parametrize("tool", [TOOL, OTHER_TOOL])
    def test_an_index_of_one_tool_shows_both(self, tool: Path) -> None:
        """That index says that its folder is no part of the worktree around it."""
        readme, other = TOOL / "readme.adoc", OTHER_TOOL / "readme.adoc"
        found = self.shown_in_each_order(
            {
                (MANUAL_GIT, MANUAL): [readme],
                (MANUAL_GIT, OTHER_MANUAL): [other],
                (tool / ".git", tool): [tool / "readme.adoc"],
            }
        )
        assert found == {(readme, other)}

    def test_with_no_index_of_a_tool_they_are_one(self) -> None:
        """Nothing says then that the folder is more than a folder of the manual."""
        readme, other = TOOL / "readme.adoc", OTHER_TOOL / "readme.adoc"
        found = self.shown_in_each_order(
            {(MANUAL_GIT, MANUAL): [readme], (MANUAL_GIT, OTHER_MANUAL): [other]}
        )
        assert found == {(readme,), (other,)}

    def test_a_tool_in_a_folder_named_modules(self) -> None:
        """Only a folder ``modules`` of a repository holds the submodules of it."""
        tools = [tree / "modules" / "tool" for tree in (MANUAL, OTHER_MANUAL)]
        found = self.shown_in_each_order(
            {
                (MANUAL_GIT, MANUAL): [],
                (MANUAL_GIT, OTHER_MANUAL): [],
                **{(tool / ".git", tool): [tool / "readme.adoc"] for tool in tools},
            }
        )
        assert found == {tuple(tool / "readme.adoc" for tool in tools)}

    def test_an_index_above_the_worktrees_does_not(self) -> None:
        """It is no index of a worktree, so it says nothing about the folder."""
        readme, other = TOOL / "readme.adoc", OTHER_TOOL / "readme.adoc"
        found = self.shown_in_each_order(
            {
                (None, None): [readme, other],
                (MANUAL_GIT, MANUAL): [],
                (MANUAL_GIT, OTHER_MANUAL): [],
            }
        )
        assert found == {(readme, other)}

    def test_git_makes_a_submodule_of_each_worktree_one(self) -> None:
        """No index of a worktree holds the file here, as with the ``git`` option on."""
        pump, other = SPECS / "pump.adoc", OTHER_SPECS / "pump.adoc"
        found = self.shown_in_each_order(
            {
                (MANUAL_GIT, MANUAL): [],
                (SPECS_GIT, SPECS): [pump],
                (OTHER_SPECS_GIT, OTHER_SPECS): [other],
            }
        )
        assert found == {(pump,), (other,)}

    @pytest.mark.parametrize("indexed", [True, False])
    def test_a_submodule_of_a_submodule(self, indexed: bool) -> None:
        """The index of the other worktree names the file when its folder has none."""
        parts, other = SPECS / "parts", OTHER_SPECS / "parts"
        bolt, copy = parts / "bolt.adoc", other / "bolt.adoc"
        indexes = {
            (MANUAL_GIT, MANUAL): [],
            (MANUAL_GIT, OTHER_MANUAL): [] if indexed else [copy],
            (SPECS_GIT / "modules" / "parts", parts): [bolt],
        }
        if indexed:
            indexes[(OTHER_SPECS_GIT / "modules" / "parts", other)] = [copy]
        assert self.shown_in_each_order(indexes) == {(bolt,), (copy,)}

    def test_a_submodule_with_the_name_of_an_inner_one(self) -> None:
        """git keeps ``parts`` and ``specs/parts`` in two folders ``modules/parts``."""
        parts, inner = MANUAL / "parts", SPECS / "parts"
        nail, bolt = parts / "readme.adoc", inner / "readme.adoc"
        found = self.shown_in_each_order(
            {
                (MANUAL_GIT, MANUAL): [],
                (MANUAL_GIT / "modules" / "parts", parts): [nail],
                (SPECS_GIT / "modules" / "parts", inner): [bolt],
            }
        )
        assert found == {(nail, bolt)}

    def test_a_submodule_of_a_worktree_with_no_index_of_that_worktree(self) -> None:
        """The index of the manual names the file, and git names the repository."""
        pump, other = SPECS / "pump.adoc", OTHER_SPECS / "pump.adoc"
        found = self.shown_in_each_order(
            {
                (MANUAL_GIT, MANUAL): [pump],
                (MANUAL_GIT, OTHER_MANUAL): [],
                (OTHER_SPECS_GIT, OTHER_SPECS): [other],
            }
        )
        assert found == {(pump,), (other,)}

    def test_a_worktree_of_the_submodule_of_a_worktree(self) -> None:
        """git keeps its submodule in two folders ``worktrees``, one in the other."""
        parts, beside = SPECS / "parts", SPECS_BESIDE / "parts"
        bolt, copy = parts / "bolt.adoc", beside / "bolt.adoc"
        of_the_worktree = OTHER_SPECS_GIT / "worktrees" / "specs-next"
        found = self.shown_in_each_order(
            {
                (MANUAL_GIT, MANUAL): [],
                (SPECS_GIT, SPECS): [],
                (SPECS_GIT / "modules" / "parts", parts): [bolt],
                (of_the_worktree / "modules" / "parts", beside): [copy],
            }
        )
        assert found == {(bolt,), (copy,)}

    def test_a_folder_with_the_name_of_a_folder_of_git(self) -> None:
        """Only a folder inside a repository of an index can be one of git."""
        pump = Path("/srv/modules/pump")
        other = Path("/srv/worktrees/next/modules/pump")
        found = self.shown_in_each_order(
            {(tree / ".git", tree): [tree / "readme.adoc"] for tree in (pump, other)}
        )
        assert found == {(pump / "readme.adoc", other / "readme.adoc")}


class Asked(PurePythonVectorStore):
    """An index that keeps the limit of each search."""

    def __init__(self, *files: Path) -> None:
        super().__init__(ranker=rank)
        self.limits: list[int] = []
        for path in files:
            self.add_vectors({"v": [1.0, 0.0]})
            self.set_file(path, STAMP, [(chunk(path.stem, str(path)), "v")])

    def search(self, query_vector, query_text="", limit=5, keep=None):
        self.limits.append(limit)
        return super().search(query_vector, query_text, limit, keep)


class TestAPageOfTheLimit:
    """One index can hold a file in two checkouts, and a page still fills."""

    @staticmethod
    def above(files: int) -> tuple[Asked, FederatedReader]:
        """Return an index above two worktrees, and a reader of it.

        It holds each of *files* in both. A small index in each worktree holds
        the first three, which makes the two copies of each of these one place.
        """
        copies = [
            [tree / f"pump{number}.adoc" for number in range(files)]
            for tree in (MANUAL, OTHER_MANUAL)
        ]
        index = Asked(*(path for pair in zip(*copies, strict=True) for path in pair))
        reader = FederatedReader(
            [index, *(index_of(*paths[:3]) for paths in copies)],
            scopes=[(None, None), (MANUAL_GIT, MANUAL), (MANUAL_GIT, OTHER_MANUAL)],
        )
        return index, reader

    def test_a_short_page_is_filled(self) -> None:
        index, reader = self.above(files=20)
        found = shown(reader, limit=10)
        assert len(set(found)) == len(found) == 10
        assert index.limits == [10, 20]

    def test_the_last_page_ends_the_search(self) -> None:
        index, reader = self.above(files=3)
        assert len(shown(reader, limit=5)) == 3
        assert index.limits == [5, 10]

    def test_a_full_page_asks_once(self) -> None:
        index = Asked(*(MANUAL / f"pump{number}.adoc" for number in range(20)))
        reader = FederatedReader([index, index_of(SPECS / "valve.adoc")])
        assert len(shown(reader, limit=10)) == 10
        assert index.limits == [10]

    def test_a_page_that_is_exactly_full_asks_once(self) -> None:
        """A manual and its submodule give the same files, and each file is a place."""
        files = [SPECS / f"pump{number}.adoc" for number in range(20)]
        indexes = {MANUAL: Asked(*files), SPECS: Asked(*files)}
        assert shown(reader_of(indexes, indexes), limit=10) == files[:10]
        assert [index.limits for index in indexes.values()] == [[10], [10]]

    def test_a_page_that_stays_short_is_filled(self) -> None:
        """Four worktrees in one index need a page of four times the limit."""
        trees = [MANUAL, *(MANUAL / "trees" / name for name in ("a", "b", "c"))]
        copies = [[tree / f"pump{n}.adoc" for n in range(20)] for tree in trees]
        index = Asked(*(path for each in zip(*copies, strict=True) for path in each))
        reader = FederatedReader(
            [index, *(index_of(*paths[:9]) for paths in copies[1:])],
            scopes=[(MANUAL_GIT, tree) for tree in trees],
        )
        found = shown(reader, limit=10)
        assert len(set(found)) == len(found) == 10
        assert index.limits == [10, 20, 40]

    def test_an_index_with_no_more_is_asked_once(self) -> None:
        index = Asked(*(MANUAL / f"pump{number}.adoc" for number in range(3)))
        reader = FederatedReader([index, index_of(SPECS / "valve.adoc")])
        assert len(shown(reader, limit=10)) == 4
        assert index.limits == [10]

    def test_no_index_is_asked_past_the_widest_page(self, monkeypatch) -> None:
        """A store reads each result of a page in one statement of SQLite."""
        monkeypatch.setattr("ish.adapters.vector_store.federated.WIDEST_PAGE", 15)
        index, reader = self.above(files=20)
        assert len(shown(reader, limit=10)) == 7
        assert index.limits == [10]


class TestManyCopiesOfAFile:
    """The time of a join grows with the copies of a file, not with their square."""

    def test_the_name_of_each_copy_is_near_the_first_one(self) -> None:
        looks = 0

        class Name(str):
            """The name of a copy, which counts how often a join looks it up."""

            def __hash__(self) -> int:
                nonlocal looks
                looks += 1
                return super().__hash__()

        copies = [Name(f"/manual-{number}/pump.adoc") for number in range(200)]
        names = _Names()
        for copy in copies:
            names.join([copy, "pump.adoc of the manual"])
        assert len({names.first(copy) for copy in copies}) == 1
        assert looks < 10 * len(copies)


def test_a_listing_and_a_search_agree_on_what_one_chunk_is() -> None:
    """Two indexes can record one chunk with another place. It is one chunk."""
    page = chunk("pump", "/manual/pump.pdf")
    stores = []
    for each in (page, replace(page, place=PageRange(1, 1))):
        store = PurePythonVectorStore(ranker=rank)
        store.add_vectors({"v": [1.0, 0.0]})
        store.set_file(page.path, STAMP, [(each, "v")])
        stores.append(store)
    reader = FederatedReader(stores)
    assert [m.chunk for m in reader.search([1.0, 0.0])] == [page]
    assert list(reader.chunks()) == [page]
    assert reader.count() == 1


class TestVectorsByHash:
    def test_each_hash_comes_from_the_first_index_that_holds_it(self) -> None:
        first, second = (
            PurePythonVectorStore(ranker=rank),
            PurePythonVectorStore(ranker=rank),
        )
        first.add_vectors({"a": [1.0, 0.0]})
        second.add_vectors({"a": [0.0, 1.0], "b": [1.0, 1.0]})
        reader = FederatedReader([first, second])
        assert reader.vectors(["a", "b", "c"]) == {"a": [1.0, 0.0], "b": [1.0, 1.0]}

    def test_no_index_is_asked_once_every_hash_is_found(self) -> None:
        first = PurePythonVectorStore(ranker=rank)
        first.add_vectors({"a": [1.0, 0.0]})

        class Refuses(PurePythonVectorStore):
            def vectors(self, hashes):
                raise AssertionError("asked after every hash was found")

        reader = FederatedReader([first, Refuses(ranker=rank)])
        assert reader.vectors(["a"]) == {"a": [1.0, 0.0]}

"""Verify forget and sweep against a catalog held in memory."""

import logging
from collections.abc import Sequence
from pathlib import Path

import pytest

from ish.application.files import Files
from ish.application.ports.index_catalog import (
    IndexCatalog,
    IndexEntry,
    RepositoryCheckout,
)
from ish.application.stored import (
    below,
    covered_by,
    covering,
    forget_index,
    forget_own_index,
    indexes_for,
    sources_beside,
    stored_trees,
    sweep_vectors,
    text_tree,
    text_trees,
)
from tests.unit.application.fake_source import FakeSource

REPO = Path("/tmp/tree/repo")
GIT = REPO / ".git"


class FakeCatalog:
    """A catalog that lists fixed entries, and counts each listing and forget.

    Each listing of a real catalog reads every index file, so a test
    counts them.
    """

    def __init__(
        self, *entries: IndexEntry, directory: Path = Path("/tmp/idx")
    ) -> None:
        self.directory = directory
        self.listed = list(entries)
        self.forgotten: list[IndexEntry] = []
        self.listings = 0

    def entries(self) -> list[IndexEntry]:
        self.listings += 1
        return list(self.listed)

    def forget(self, entry: IndexEntry) -> list[Path]:
        self.forgotten.append(entry)
        return [entry.path]

    def path_for(self, root: Path) -> Path:
        return self.directory / f"{root.name}.db"

    def shared_store_for(self, repository: Path) -> Path:
        return Path("/tmp/idx") / f"shared-{repository.name}.db"


def entry(name: str, repository: Path | None = GIT, present: bool = True):
    return IndexEntry(
        tree=REPO / name,
        path=Path("/tmp/idx") / f"{name}.db",
        repository=repository,
        checkout=REPO if repository else None,
        present=present,
    )


def test_the_fake_keeps_the_port() -> None:
    assert isinstance(FakeCatalog(), IndexCatalog)


class TestForget:
    def test_every_tree_below_goes_in_order(self) -> None:
        catalog = FakeCatalog(entry("two"), entry("one"), entry("other", None))
        removed = forget_index(catalog, REPO)
        assert list(removed) == [REPO / "one", REPO / "other", REPO / "two"]
        assert removed[REPO / "one"] == [Path("/tmp/idx/one.db")]

    def test_a_gone_tree_goes_too(self) -> None:
        catalog = FakeCatalog(entry("one", present=False))
        assert list(forget_index(catalog, REPO / "one")) == [REPO / "one"]

    def test_a_prefix_is_no_parent(self) -> None:
        catalog = FakeCatalog(entry("one"))
        with pytest.raises(LookupError, match="or a tree under it"):
            forget_index(catalog, REPO / "o")
        assert catalog.forgotten == []

    def test_the_vectors_stay_and_the_log_says_where(self, caplog) -> None:
        catalog = FakeCatalog(entry("one"))
        with caplog.at_level(logging.INFO, logger="ish.application.stored"):
            forget_index(catalog, REPO / "one")
        assert any("shared-.git.db" in r.getMessage() for r in caplog.records)

    def test_a_tree_in_no_repository_names_no_store(self, caplog) -> None:
        catalog = FakeCatalog(entry("alone", None))
        with caplog.at_level(logging.INFO, logger="ish.application.stored"):
            forget_index(catalog, REPO / "alone")
        assert not any("--sweep" in r.getMessage() for r in caplog.records)


class TestForgetOwnIndex:
    """The index of the tree itself goes. An index below it stays."""

    def test_the_index_of_a_child_stays(self) -> None:
        parent = IndexEntry(tree=REPO, path=Path("/tmp/idx/repo.db"))
        catalog = FakeCatalog(parent, entry("one"))
        removed = forget_own_index(catalog, REPO)
        assert list(removed) == [REPO]
        assert catalog.forgotten == [parent]

    def test_the_index_of_the_parent_stays(self) -> None:
        parent = IndexEntry(tree=REPO, path=Path("/tmp/idx/repo.db"))
        catalog = FakeCatalog(parent, entry("one"))
        assert list(forget_own_index(catalog, REPO / "one")) == [REPO / "one"]
        assert parent not in catalog.forgotten

    def test_a_tree_with_only_indexes_below_it_is_an_error(self) -> None:
        catalog = FakeCatalog(entry("one"))
        with pytest.raises(LookupError, match="itself"):
            forget_own_index(catalog, REPO)
        assert catalog.forgotten == []

    def test_the_log_names_the_vectors_that_stay(self, caplog) -> None:
        catalog = FakeCatalog(entry("one"))
        with caplog.at_level(logging.INFO, logger="ish.application.stored"):
            forget_own_index(catalog, REPO / "one")
        assert any("--sweep" in r.getMessage() for r in caplog.records)


class TestSweep:
    def _prune(self, calls: list):
        def prune(keeper: IndexEntry, others: Sequence[IndexEntry]) -> int:
            calls.append((keeper, list(others)))
            return 7

        return prune

    def test_every_index_of_the_repository_is_asked(self) -> None:
        gone = entry("gone", present=False)
        catalog = FakeCatalog(entry("one"), gone, entry("x", Path("/tmp/b/.git")))
        calls: list = []

        def identity_of(path: Path) -> RepositoryCheckout:
            return GIT, REPO

        assert sweep_vectors(catalog, REPO, identity_of, self._prune(calls)) == 7
        assert calls == [(entry("one"), [gone])]

    def test_outside_a_repository_the_tree_alone(self) -> None:
        catalog = FakeCatalog(entry("alone", None), entry("one"))
        calls: list = []
        swept = sweep_vectors(
            catalog, REPO / "alone", lambda path: (None, None), self._prune(calls)
        )
        assert swept == 7
        assert calls == [(entry("alone", None), [])]

    def test_nothing_to_ask_is_an_error(self) -> None:
        calls: list = []
        with pytest.raises(LookupError, match="in no repository"):
            sweep_vectors(
                FakeCatalog(), REPO, lambda path: (None, None), self._prune(calls)
            )
        with pytest.raises(LookupError, match="belongs to the repository"):
            sweep_vectors(
                FakeCatalog(), REPO, lambda path: (GIT, REPO), self._prune(calls)
            )
        assert calls == []


def at(tree: Path, **fields) -> IndexEntry:
    """Return an entry of *tree*, with its index file named after it."""
    return IndexEntry(tree=tree, path=Path("/tmp/idx") / f"{tree.name}.db", **fields)


MAIN = REPO
WORKTREE = REPO / ".claude" / "worktrees" / "wt"
SUBMODULE = REPO / "vendor" / "lib"


class TestBelow:
    def test_the_tree_and_each_tree_below(self) -> None:
        entries = [at(REPO / "a"), at(REPO), at(Path("/tmp/elsewhere"))]
        assert [e.tree for e in below(entries, REPO)] == [REPO / "a", REPO]

    def test_a_gone_tree_and_a_prefix_stay_out(self) -> None:
        entries = [at(REPO / "a", present=False), at(Path("/tmp/tree/repository"))]
        assert below(entries, REPO) == []


class TestCovering:
    def test_the_nearest_ancestor_wins(self) -> None:
        entries = [at(REPO), at(REPO / "p"), at(REPO / "p" / "q" / "r")]
        found = covering(entries, REPO / "p" / "q")
        assert found is not None and found.tree == REPO / "p"

    def test_a_tree_does_not_cover_itself(self) -> None:
        assert covering([at(REPO)], REPO) is None

    def test_a_gone_tree_covers_nothing(self) -> None:
        assert covering([at(REPO, present=False)], REPO / "src") is None

    def test_another_checkout_does_not_cover(self) -> None:
        """A worktree under the main checkout is inside its tree, and apart."""
        entries = [at(MAIN, repository=GIT, checkout=MAIN)]
        assert covering(entries, WORKTREE / "src", WORKTREE) is None
        assert covering(entries, WORKTREE / "src", MAIN) == entries[0]
        assert covering(entries, WORKTREE / "src") == entries[0]

    def test_an_entry_with_no_checkout_covers_every_checkout(self) -> None:
        entries = [at(MAIN)]
        assert covering(entries, WORKTREE / "src", WORKTREE) == entries[0]


class TestCoveredBy:
    """The index above a path that a search of the path reads and writes."""

    nowhere: RepositoryCheckout = (None, None)

    def _tree(self, entries, path, *, federate=True) -> Path | None:
        found = covered_by(entries, path, self.nowhere, federate=federate)
        return found and found.tree

    def test_a_path_with_no_index_is_covered(self) -> None:
        assert self._tree([at(REPO)], REPO / "src") == REPO

    def test_a_path_with_an_index_at_it_or_below_it_is_not(self) -> None:
        assert self._tree([at(REPO), at(REPO / "src")], REPO / "src") is None
        assert self._tree([at(REPO), at(REPO / "src" / "a")], REPO / "src") is None

    def test_federation_off_looks_above_alone(self) -> None:
        entries = [at(REPO), at(REPO / "src")]
        assert self._tree(entries, REPO / "src", federate=False) == REPO


class TestTheTreeOfAText:
    """Where the includes of a file stay when a session reads its text again."""

    def _trees(self, entries, path, *, federate=True) -> list[Path]:
        return text_trees(entries, path, (None, None), Files(), federate=federate)

    def test_a_search_of_a_tree_reads_each_index_below_it(self) -> None:
        entries = [at(REPO), at(REPO / "src"), at(Path("/tmp/other"))]
        assert self._trees(entries, REPO) == [REPO, REPO / "src"]

    def test_a_search_below_an_index_reads_that_index(self) -> None:
        assert self._trees([at(REPO)], REPO / "src") == [REPO]

    def test_a_source_beside_the_search_is_one_of_them(self) -> None:
        place = Path("/tmp/place")
        files = Files(places={place: "hwe/place"})
        found = text_trees(
            [at(REPO), at(place)], REPO, (None, None), files, federate=True
        )
        assert found == [REPO, place]

    def test_the_outermost_tree_that_holds_the_file_wins(self) -> None:
        trees = [REPO / "src" / "a", REPO / "src", REPO / "docs"]
        path = REPO / "src" / "a" / "x.adoc"
        assert text_tree(trees, path, REPO) == REPO / "src"

    def test_a_tree_that_is_the_file_holds_it(self) -> None:
        path = REPO / "x.adoc"
        assert text_tree([path], path, REPO) == path

    def test_a_file_in_none_of_them_stays_in_the_root(self) -> None:
        assert text_tree([REPO / "docs"], REPO / "x.adoc", REPO) == REPO
        assert text_tree([], REPO / "x.adoc", REPO) == REPO


class TestIndexesFor:
    """A search reads the indexes of its own checkout only."""

    entries = (
        at(MAIN / "src", repository=GIT, checkout=MAIN),
        at(WORKTREE / "src", repository=GIT, checkout=WORKTREE),
        at(SUBMODULE, repository=GIT / "modules" / "lib", checkout=SUBMODULE),
        at(MAIN / "old"),
    )

    def trees(self, path: Path, identity: RepositoryCheckout) -> set[Path]:
        return {e.tree for e in indexes_for(self.entries, path, identity)}

    def test_the_main_checkout_leaves_out_the_worktree(self) -> None:
        found = self.trees(MAIN, (GIT, MAIN))
        assert found == {MAIN / "src", SUBMODULE, MAIN / "old"}

    def test_the_worktree_reads_its_own(self) -> None:
        assert self.trees(WORKTREE, (GIT, WORKTREE)) == {WORKTREE / "src"}

    def test_a_path_in_no_checkout_reads_them_all(self) -> None:
        assert self.trees(Path("/tmp/tree"), (None, None)) == {
            e.tree for e in self.entries
        }


class TestStoredTrees:
    def test_with_federation_off_the_tree_alone(self) -> None:
        entries = [at(REPO / "a", repository=GIT)]
        found = stored_trees(entries, REPO, (GIT, REPO), federate=False)
        assert found == {REPO: GIT}

    def test_each_stored_tree_below_with_its_repository(self) -> None:
        entries = [at(REPO / "a", repository=GIT), at(REPO / "b")]
        found = stored_trees(entries, REPO, (None, None), federate=True)
        assert found == {REPO / "a": GIT, REPO / "b": None}

    def test_nothing_stored_is_the_tree_itself(self) -> None:
        found = stored_trees([], REPO, (GIT, None), federate=True)
        assert found == {REPO: GIT}


class TestSourcesBeside:
    """Which indexes of named sources a search adds beside its own."""

    base = Path("/tmp/idx/trees")
    specs = base / "hwe" / "specs"
    docs = Path("/tmp/tree/docs")

    def files(self) -> Files:
        return Files(
            {self.specs: FakeSource()}, base=self.base, places={self.docs: "hwe/docs"}
        )

    def entries(self) -> list[IndexEntry]:
        return [at(self.specs), at(self.docs), at(REPO)]

    def test_a_search_of_the_disk_adds_each_source(self) -> None:
        found = sources_beside(self.entries(), REPO, self.files(), federate=True)
        assert set(found) == {self.specs, self.docs}
        assert found[self.specs] == Path("/tmp/idx/specs.db")

    def test_a_place_that_holds_the_search_stays_out(self) -> None:
        found = sources_beside(
            self.entries(), self.docs / "a", self.files(), federate=True
        )
        assert set(found) == {self.specs}

    def test_a_folder_of_names_reads_what_it_holds(self) -> None:
        found = sources_beside(
            self.entries(), self.base / "hwe", self.files(), federate=True
        )
        assert set(found) == {self.specs, self.docs}

    def test_a_tree_on_a_server_reads_itself_alone(self) -> None:
        found = sources_beside(
            self.entries(), self.specs / "a", self.files(), federate=True
        )
        assert found == {}

    def test_federation_off_reads_nothing_beside(self) -> None:
        assert sources_beside(self.entries(), REPO, self.files(), federate=False) == {}

    def test_a_source_with_no_index_or_a_gone_tree_adds_nothing(self) -> None:
        entries = [at(self.docs, present=False)]
        assert sources_beside(entries, REPO, self.files(), federate=True) == {}

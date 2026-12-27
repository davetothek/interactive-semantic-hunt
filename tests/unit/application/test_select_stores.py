"""Verify which indexes a search opens, with a fake catalog and fake stores.

Each case is one shape of path. Each also counts the listings of the
catalog: a listing reads every index file, so a search lists it once.
"""

import logging
from collections.abc import Sequence
from pathlib import Path

import pytest

from ish.application import refresh
from ish.application.files import Files
from ish.application.ports.index_catalog import IndexEntry, RepositoryCheckout
from ish.application.ports.vector_store import (
    StoreBusy,
    StoreDamaged,
    Stores,
    StoreTooNew,
    StoreTooOld,
    StoreUnreadable,
    StoreUnwritable,
)
from ish.application.select_stores import nests, select_stores
from tests.unit.application.fake_source import FakeSource
from tests.unit.application.test_stored import FakeCatalog

REPO = Path("/tmp/tree/repo")
GIT = REPO / ".git"
WORKTREE = REPO / ".claude" / "worktrees" / "wt"
BASE = Path("/tmp/idx/trees")
SPECS = BASE / "hwe" / "specs"


def at(tree: Path, **fields) -> IndexEntry:
    """Return an entry of *tree*, its index file named after its last two parts."""
    name = "-".join(tree.parts[-2:])
    return IndexEntry(tree=tree, path=Path("/tmp/idx") / f"{name}.db", **fields)


class FakeStore:
    """Stand for one opened index."""

    def __init__(self, path, tree, scope, shared, siblings) -> None:
        self.path, self.tree, self.scope = path, tree, scope
        self.shared, self.siblings = shared, list(siblings)


class FakeReader:
    """Stand for one index opened to read alone."""

    def __init__(self, path, tree, shared) -> None:
        self.path, self.tree, self.shared = path, tree, shared


class Federated:
    """Stand for a reader of several indexes as one."""

    def __init__(self, readers, scopes, disjoint) -> None:
        self.readers, self.scopes, self.disjoint = list(readers), list(scopes), disjoint

    @property
    def trees(self) -> list[Path]:
        return [reader.tree for reader in self.readers]


class FakeStores:
    """Open fake stores, and hold the trees of *busy* as another process would.

    A newer ish wrote the index of each tree of *newer*, an older one that of
    each tree of *older*, and that of each tree of *damaged* is damaged. This
    process may write no index of *fixed*.
    """

    def __init__(
        self,
        *busy: Path,
        newer: Sequence[Path] = (),
        older: Sequence[Path] = (),
        damaged: Sequence[Path] = (),
        fixed: Sequence[Path] = (),
    ) -> None:
        self.busy = set(busy)
        self.newer = newer
        self.older = older
        self.damaged = damaged
        self.fixed = fixed
        self.opened: list[FakeStore | FakeReader] = []

    def _check(self, tree: Path) -> None:
        if tree in self.busy:
            raise StoreBusy(f"Another process holds the index of {tree}.")
        if tree in self.newer:
            raise StoreTooNew(tree)

    def open(self, path, tree, scope, shared, siblings):
        self._check(tree)
        if tree in self.fixed:
            raise StoreUnwritable(f"Cannot write the index of {tree}.")
        if tree in self.damaged:
            raise StoreDamaged(f"{tree} is damaged.", tree)
        store = FakeStore(path, tree, scope, shared, siblings)
        self.opened.append(store)
        return store

    def read(self, path, tree, shared):
        self._check(tree)
        if tree in self.older:
            raise StoreTooOld(tree)
        reader = FakeReader(path, tree, shared)
        self.opened.append(reader)
        return reader

    def federate(self, readers, scopes, *, disjoint):
        return Federated(readers, scopes, disjoint)


class Asked:
    """Answer the repository of a path, and record each question."""

    def __init__(self, identity: RepositoryCheckout = (None, None)) -> None:
        self.identity = identity
        self.paths: list[Path] = []

    def __call__(self, path: Path) -> RepositoryCheckout:
        self.paths.append(path)
        return self.identity


def select(catalog, path, stores=None, files=None, asked=None, **values):
    options = {
        "identity": None,
        "federate": True,
        "create": False,
        "kept": (),
        "refreshed": False,
    } | values
    return select_stores(
        catalog,
        path,
        files or Files(),
        asked or Asked(),
        stores or FakeStores(),
        **options,
    )


def test_the_fake_keeps_the_port() -> None:
    assert isinstance(FakeStores(), Stores)


class TestTheTreeItself:
    def test_its_own_index_is_written_and_read(self, tmp_path) -> None:
        catalog = FakeCatalog(at(REPO), directory=tmp_path)
        catalog.path_for(REPO).touch()
        stores = FakeStores()
        primary, reader = select(catalog, REPO, stores)
        assert isinstance(primary, FakeStore) and primary.tree == REPO
        assert reader is primary
        assert catalog.listings == 1

    def test_with_no_index_nothing_is_opened(self) -> None:
        stores = FakeStores()
        primary, reader = select(FakeCatalog(), REPO, stores)
        assert primary is None
        assert isinstance(reader, Federated) and reader.readers == []
        assert stores.opened == []

    def test_create_opens_a_new_index(self) -> None:
        primary, reader = select(FakeCatalog(), REPO, create=True)
        assert isinstance(primary, FakeStore)
        assert primary.path == Path("/tmp/idx/repo.db")
        assert reader is primary

    def test_federation_off_asks_no_repository(self) -> None:
        asked = Asked()
        select(FakeCatalog(at(REPO / "a")), REPO, asked=asked, federate=False)
        assert asked.paths == []


class TestBelowAnIndexedTree:
    def test_the_covering_index_is_read_and_written(self, caplog) -> None:
        catalog = FakeCatalog(at(REPO), at(REPO / "src" / "deep"))
        with caplog.at_level(logging.INFO, logger="ish"):
            primary, reader = select(catalog, REPO / "src", create=True)
        # The index below the path is what the search reads, not the cover.
        assert primary is None
        assert isinstance(reader, Federated)
        assert reader.trees == [REPO / "src" / "deep"]
        assert catalog.listings == 1

    def test_a_path_with_nothing_below_reads_the_cover(self, caplog) -> None:
        catalog = FakeCatalog(at(REPO))
        stores = FakeStores()
        with caplog.at_level(logging.INFO, logger="ish"):
            primary, reader = select(catalog, REPO / "src", stores, create=True)
        assert isinstance(primary, FakeStore) and primary.tree == REPO
        assert reader is primary
        assert [s.tree for s in stores.opened] == [REPO]
        assert f"Reading the index for {REPO}, which already covers" in caplog.text
        assert catalog.listings == 1

    def test_the_cover_is_read_with_the_sources_beside(self) -> None:
        files = Files({SPECS: FakeSource()}, base=BASE)
        catalog = FakeCatalog(at(REPO), at(SPECS))
        primary, reader = select(catalog, REPO / "src", files=files)
        assert isinstance(primary, FakeStore)
        assert isinstance(reader, Federated)
        assert reader.trees == [REPO, SPECS]
        assert reader.scopes[1] == (None, None)


class TestAParentOfSeveralIndexes:
    def entries(self) -> list[IndexEntry]:
        return [at(REPO / name) for name in "abcd"]

    def test_each_is_read_as_one_and_none_is_written(self, caplog) -> None:
        catalog = FakeCatalog(*self.entries())
        primary, reader = select(catalog, REPO, create=True)
        assert primary is None
        assert isinstance(reader, Federated)
        assert reader.trees == [REPO / name for name in "abcd"]
        assert reader.disjoint is True
        assert catalog.listings == 1
        assert (
            f"Reading 4 stored indexes under {REPO} that no ish-daemon keeps current"
            in caplog.text
        )
        assert "and 1 more" in caplog.text

    def test_the_warning_says_how_old_the_oldest_is(self, monkeypatch, caplog) -> None:
        monkeypatch.setattr("ish.application.select_stores.time.time", lambda: 7200.0)
        catalog = FakeCatalog(*self.entries())
        catalog.checks = {entry.path: 7100.0 for entry in catalog.listed}
        catalog.checks[at(REPO / "b").path] = 0.0
        select(catalog, REPO)
        assert "Last complete check of the oldest: 2 h ago." in caplog.text
        caplog.clear()
        # A server keeps the oldest one, so its age does not count.
        select(catalog, REPO, kept={REPO / "b"})
        assert "Last complete check of the oldest: 2 min ago." in caplog.text

    def test_one_index_below_is_still_read_as_one(self) -> None:
        _primary, reader = select(FakeCatalog(at(REPO / "a")), REPO)
        assert isinstance(reader, Federated) and reader.trees == [REPO / "a"]

    def test_trees_that_nest_are_not_disjoint(self) -> None:
        catalog = FakeCatalog(at(REPO), at(REPO / "a"))
        _primary, reader = select(catalog, Path("/tmp/tree"))
        assert isinstance(reader, Federated) and reader.disjoint is False

    def test_the_warning_names_only_trees_no_server_keeps(self, caplog) -> None:
        catalog = FakeCatalog(*self.entries())
        kept = {REPO / "a", REPO / "b", REPO / "c"}
        select(catalog, REPO, kept=kept)
        assert "Reading 1 stored index under" in caplog.text
        assert str(REPO / "d") in caplog.text

    def test_the_warning_names_two_indexes_in_the_plural(self, caplog) -> None:
        catalog = FakeCatalog(*self.entries())
        select(catalog, REPO, kept={REPO / "a", REPO / "b"})
        assert "Reading 2 stored indexes under" in caplog.text

    def test_the_search_line_counts_one_index_in_the_singular(self, caplog) -> None:
        catalog = FakeCatalog(at(REPO / "a"))
        with caplog.at_level(logging.INFO, logger="ish.application.select_stores"):
            select(catalog, REPO)
        assert f"Searching 1 index under {REPO}" in caplog.text
        assert "1 indexes" not in caplog.text

    def test_the_search_line_counts_more_indexes_in_the_plural(self, caplog) -> None:
        with caplog.at_level(logging.INFO, logger="ish.application.select_stores"):
            select(FakeCatalog(*self.entries()), REPO)
        assert f"Searching 4 indexes under {REPO}" in caplog.text

    def test_the_warning_names_one_index_in_the_singular(self, caplog) -> None:
        catalog = FakeCatalog(*self.entries())
        select(catalog, REPO, kept={REPO / "a", REPO / "b", REPO / "c"})
        assert "Reading 1 stored index under" in caplog.text
        assert "1 stored indexes" not in caplog.text

    def test_no_warning_when_every_tree_is_kept(self, caplog) -> None:
        catalog = FakeCatalog(*self.entries())
        select(catalog, REPO, kept={e.tree for e in self.entries()})
        assert "Reading" not in caplog.text

    def test_no_warning_after_a_refresh(self, caplog) -> None:
        select(FakeCatalog(*self.entries()), REPO, refreshed=True)
        assert "Reading" not in caplog.text

    def test_a_held_index_is_left_out_and_named(self, caplog) -> None:
        stores = FakeStores(REPO / "b")
        _primary, reader = select(FakeCatalog(*self.entries()), REPO, stores)
        assert isinstance(reader, Federated)
        assert reader.trees == [REPO / name for name in "acd"]
        assert f"{REPO / 'b'}. Leaving it out of this search." in caplog.text

    def test_every_index_held_is_an_error(self) -> None:
        stores = FakeStores(*(e.tree for e in self.entries()))
        with pytest.raises(StoreBusy, match="holds every index under"):
            select(FakeCatalog(*self.entries()), REPO, stores)

    def test_the_index_of_the_parent_is_written_beside_those_below(
        self, tmp_path
    ) -> None:
        catalog = FakeCatalog(at(REPO), at(REPO / "a"), directory=tmp_path)
        primary, reader = select(catalog, REPO, create=True)
        assert isinstance(primary, FakeStore) and primary.tree == REPO
        assert isinstance(reader, Federated)
        assert reader.trees == [REPO, REPO / "a"]


class TestAFolderOfNames:
    def files(self) -> Files:
        return Files(
            {SPECS: FakeSource(), BASE / "hwe" / "fw": FakeSource()}, base=BASE
        )

    def test_with_no_index_it_says_so(self, caplog) -> None:
        stores = FakeStores()
        primary, reader = select(FakeCatalog(), BASE / "hwe", stores, self.files())
        assert primary is None
        assert isinstance(reader, Federated) and reader.readers == []
        assert caplog.records[0].levelno == logging.WARNING
        assert stores.opened == []

    def test_it_reads_each_indexed_source_and_writes_none(self) -> None:
        catalog = FakeCatalog(at(SPECS))
        primary, reader = select(catalog, BASE / "hwe", files=self.files(), create=True)
        assert primary is None
        assert isinstance(reader, Federated) and reader.trees == [SPECS]

    def test_every_source_held_is_an_error(self) -> None:
        with pytest.raises(StoreBusy):
            select(
                FakeCatalog(at(SPECS)), BASE / "hwe", FakeStores(SPECS), self.files()
            )


class TestATreeOnAServer:
    def test_git_is_never_asked_about_its_root(self, tmp_path) -> None:
        files = Files({SPECS: FakeSource()}, base=BASE)
        asked = Asked()
        stores = FakeStores()
        catalog = FakeCatalog(at(SPECS), directory=tmp_path)
        catalog.path_for(SPECS).touch()
        primary, _reader = select(
            catalog,
            SPECS,
            stores,
            files,
            asked,
            identity=(None, None),
        )
        assert isinstance(primary, FakeStore)
        assert primary.scope == (None, None)
        assert primary.shared is None
        assert asked.paths == []


class TestAnotherCheckout:
    """A search reads the indexes of its own checkout only."""

    def entries(self) -> list[IndexEntry]:
        return [
            at(REPO / "src", repository=GIT, checkout=REPO),
            at(WORKTREE / "src", repository=GIT, checkout=WORKTREE),
        ]

    def test_the_main_tree_leaves_out_the_worktree(self) -> None:
        _primary, reader = select(
            FakeCatalog(*self.entries()), REPO, identity=(GIT, REPO)
        )
        assert isinstance(reader, Federated) and reader.trees == [REPO / "src"]

    def test_the_main_index_does_not_cover_a_worktree(self) -> None:
        catalog = FakeCatalog(at(REPO, repository=GIT, checkout=REPO))
        primary, _reader = select(catalog, WORKTREE / "src", identity=(GIT, WORKTREE))
        assert primary is None

    def test_an_index_shares_the_store_of_its_repository(self) -> None:
        stores = FakeStores()
        catalog = FakeCatalog(*self.entries())
        for path in (REPO, REPO / "src" / "deep"):
            select(catalog, path, stores, identity=(GIT, REPO))
        reader, store = stores.opened
        assert reader.shared == store.shared == Path("/tmp/idx/shared-.git.db")
        assert isinstance(store, FakeStore)
        assert store.scope == (GIT, REPO)
        assert store.siblings == [Path("/tmp/idx/wt-src.db")]

    def test_git_is_asked_only_for_a_tree_that_records_nothing(self) -> None:
        asked = Asked((GIT, REPO))
        stores = FakeStores()
        catalog = FakeCatalog(at(REPO / "old"), *self.entries())
        select(catalog, REPO, stores, asked=asked)
        assert asked.paths == [REPO, REPO / "old"]
        shared = Path("/tmp/idx/shared-.git.db")
        assert [s.shared for s in stores.opened] == [shared, shared]


def test_nests() -> None:
    assert nests([REPO, REPO / "a"]) is True
    assert nests([REPO / "a", REPO / "b"]) is False
    assert nests([REPO / "ab", REPO / "a"]) is False


class TestAnIndexThatThisIshCannotRead:
    """This ish opens no such index, and reads the others."""

    @pytest.fixture(autouse=True)
    def first(self, monkeypatch) -> None:
        """Each reason shows once in a process, also over two tests."""
        monkeypatch.setattr(refresh, "_LEFT_OUT", {})

    @pytest.mark.parametrize("why", ["newer", "older"])
    def test_it_is_left_out_and_named(self, caplog, why: str) -> None:
        catalog = FakeCatalog(at(REPO / "a"), at(REPO / "b"))
        stores = FakeStores(**{why: [REPO / "a"]})
        # A server opens the indexes again for each new one, and warns once.
        for _open in range(2):
            unread: list[StoreUnreadable] = []
            primary, reader = select(catalog, REPO, stores, on_unread=unread.append)
            assert primary is None
            assert isinstance(reader, Federated) and reader.trees == [REPO / "b"]
            (error,) = unread
            assert list(error.reasons) == [REPO / "a"]
            assert caplog.messages.count(str(error)) == 1

    def test_with_no_other_index_one_error_names_each(self, caplog) -> None:
        trees = [REPO / "a", REPO / "b"]
        catalog = FakeCatalog(*(at(tree) for tree in trees))
        with pytest.raises(StoreTooNew, match=f"{trees[0]}, {trees[1]}"):
            select(catalog, REPO, FakeStores(newer=trees))
        assert caplog.text == ""

    def test_one_error_names_each_kind_once(self, tmp_path, caplog) -> None:
        a, b, c, d = (REPO / name for name in "abcd")
        catalog = FakeCatalog(*map(at, (REPO, a, b, c, d)), directory=tmp_path)
        catalog.path_for(REPO).touch()
        stores = FakeStores(damaged=[REPO], older=[a, c], newer=[b, d])
        with pytest.raises(StoreUnreadable) as raised:
            select(catalog, REPO, stores)
        newer, older = StoreTooNew(f"{b}, {d}"), StoreTooOld(f"{a}, {c}")
        assert str(raised.value) == f"{newer} {older} {REPO} is damaged."
        assert raised.value.reasons == {
            REPO: f"{REPO} is damaged.",
            a: str(StoreTooOld(a)),
            b: str(StoreTooNew(b)),
            c: str(StoreTooOld(c)),
            d: str(StoreTooNew(d)),
        }
        assert caplog.text == ""

    @pytest.mark.parametrize("why", ["newer", "damaged"])
    def test_the_index_of_the_tree_leaves_those_below_it(
        self, tmp_path, why: str
    ) -> None:
        catalog = FakeCatalog(at(REPO), at(REPO / "a"), directory=tmp_path)
        catalog.path_for(REPO).touch()
        stores = FakeStores(**{why: [REPO]})
        primary, reader = select(catalog, REPO, stores)
        assert primary is None
        assert isinstance(reader, Federated) and reader.trees == [REPO / "a"]
        with pytest.raises(StoreUnreadable):
            select(catalog, REPO, stores, create=True)

    def test_the_index_above_leaves_the_sources_beside(self) -> None:
        files = Files({SPECS: FakeSource()}, base=BASE)
        stores = FakeStores(newer=[REPO])
        catalog = FakeCatalog(at(REPO), at(SPECS))
        primary, reader = select(catalog, REPO / "a", stores, files)
        assert primary is None
        assert isinstance(reader, FakeReader) and reader.tree == SPECS
        with pytest.raises(StoreTooNew):
            select(FakeCatalog(at(REPO)), REPO / "a", stores, files)
        with pytest.raises(StoreTooNew):
            select(catalog, REPO / "a", stores, files, create=True)


class TestWhatIsWritten:
    """A search writes the one index that its refresh writes, and reads the rest."""

    def test_the_tree_is_written_and_the_others_are_read(self, tmp_path) -> None:
        files = Files({SPECS: FakeSource()}, base=BASE)
        below = REPO / "a"
        catalog = FakeCatalog(at(REPO), at(below), at(SPECS), directory=tmp_path)
        catalog.path_for(REPO).touch()
        stores = FakeStores()
        primary, _reader = select(catalog, REPO, stores, files)
        kinds = {store.tree: type(store) for store in stores.opened}
        assert kinds == {REPO: FakeStore, below: FakeReader, SPECS: FakeReader}
        assert isinstance(primary, FakeStore) and primary.tree == REPO

    @pytest.mark.parametrize("path", [REPO, REPO / "src"])
    def test_an_index_that_nobody_here_may_write_is_read(self, tmp_path, path) -> None:
        catalog = FakeCatalog(at(REPO), directory=tmp_path)
        catalog.path_for(REPO).touch()
        stores = FakeStores(fixed=[REPO])
        said: list[StoreUnwritable] = []
        primary, reader = select(catalog, path, stores, on_unwritable=said.append)
        assert primary is None
        assert isinstance(reader, FakeReader) and reader.tree == REPO
        assert [str(exc) for exc in said] == [f"Cannot write the index of {REPO}."]
        with pytest.raises(StoreUnwritable):
            select(catalog, path, stores, create=True)

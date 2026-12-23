"""Verify which trees a refresh visits, and how it visits each, with fakes."""

import logging
from pathlib import Path

import pytest

from ish.application.files import Files
from ish.application.ports.index_catalog import IndexEntry, RepositoryCheckout
from ish.application.ports.vector_store import StoreBusy
from ish.application.progress import REFRESH, Progress
from ish.application.refresh import plan, refresh_trees
from tests.unit.application.fake_source import FakeSource
from tests.unit.application.test_stored import FakeCatalog

REPO = Path("/tmp/tree/repo")
GIT = REPO / ".git"
OTHER = Path("/tmp/tree/other-checkout")
BASE = Path("/tmp/idx/trees")
SPECS = BASE / "hwe" / "specs"
DOCS = Path("/tmp/tree/docs")


def at(tree: Path, **fields) -> IndexEntry:
    return IndexEntry(tree=tree, path=Path("/tmp/idx") / f"{tree.name}.db", **fields)


class Asked:
    """Answer the repository of a path, and count each question."""

    def __init__(self, identity: RepositoryCheckout = (None, None)) -> None:
        self.identity = identity
        self.paths: list[Path] = []

    def __call__(self, path: Path) -> RepositoryCheckout:
        self.paths.append(path)
        return self.identity


def no_config(tree: Path) -> bool:
    return False


def own_config(tree: Path) -> bool:
    return True


class TestPlan:
    def files(self, places: bool = False) -> Files:
        return Files(
            {SPECS: FakeSource()},
            base=BASE,
            places={DOCS: "docs"} if places else None,
        )

    def test_a_folder_of_names_visits_what_it_holds_and_asks_nothing(self) -> None:
        catalog, asked = FakeCatalog(at(REPO)), Asked()
        trees, identities = plan(
            catalog,
            BASE / "hwe",
            self.files(),
            asked,
            no_config,
            checkouts=False,
            create=False,
        )
        assert (trees, identities) == ([SPECS], {})
        assert asked.paths == []

    def test_each_stored_tree_below_then_places_then_servers(self) -> None:
        catalog = FakeCatalog(
            at(REPO / "b", repository=GIT, checkout=REPO),
            at(REPO / "a"),
            at(SPECS),
            at(DOCS),
        )
        trees, identities = plan(
            catalog,
            REPO,
            self.files(places=True),
            Asked((GIT, REPO)),
            no_config,
            checkouts=False,
            create=False,
        )
        assert trees == [REPO / "a", REPO / "b", DOCS, SPECS]
        assert identities[REPO / "b"] == (GIT, REPO)

    def test_without_create_a_source_with_no_index_is_not_visited(self) -> None:
        trees, _ = plan(
            FakeCatalog(at(REPO / "a")),
            REPO,
            self.files(places=True),
            Asked(),
            no_config,
            checkouts=False,
            create=False,
        )
        assert trees == [REPO / "a"]

    def test_with_create_every_source_is_visited(self) -> None:
        trees, _ = plan(
            FakeCatalog(at(REPO / "a")),
            REPO,
            self.files(places=True),
            Asked(),
            no_config,
            checkouts=False,
            create=True,
        )
        assert trees == [REPO / "a", DOCS, SPECS]

    def test_create_with_nothing_stored_builds_the_tree(self) -> None:
        trees, _ = plan(
            FakeCatalog(),
            REPO,
            Files(),
            Asked(),
            no_config,
            checkouts=False,
            create=True,
        )
        assert trees == [REPO]

    def test_create_adds_a_tree_with_a_config_of_its_own(self) -> None:
        trees, _ = plan(
            FakeCatalog(at(REPO / "a")),
            REPO,
            Files(),
            Asked(),
            own_config,
            checkouts=False,
            create=True,
        )
        assert trees == [REPO, REPO / "a"]

    def test_create_leaves_a_folder_of_indexes_alone(self) -> None:
        trees, _ = plan(
            FakeCatalog(at(REPO / "a")),
            REPO,
            Files(),
            Asked(),
            no_config,
            checkouts=False,
            create=True,
        )
        assert trees == [REPO / "a"]

    def test_a_covered_path_refreshes_through_its_own_search(self) -> None:
        trees, _ = plan(
            FakeCatalog(at(REPO)),
            REPO / "src",
            Files(),
            Asked(),
            no_config,
            checkouts=False,
            create=False,
        )
        assert trees == [REPO / "src"]

    def test_nothing_stored_and_nothing_asked_visits_nothing(self) -> None:
        trees, _ = plan(
            FakeCatalog(),
            REPO,
            Files(),
            Asked(),
            no_config,
            checkouts=False,
            create=False,
        )
        assert trees == []

    def test_checkouts_adds_the_other_checkouts_of_the_repository(self) -> None:
        catalog = FakeCatalog(
            at(REPO / "a", repository=GIT, checkout=REPO),
            at(OTHER / "a", repository=GIT, checkout=OTHER),
            at(OTHER / "gone", repository=GIT, checkout=OTHER, present=False),
            at(Path("/tmp/tree/unrelated"), repository=Path("/tmp/x/.git")),
        )
        args = (catalog, REPO, Files(), Asked((GIT, REPO)), no_config)
        alone, _ = plan(*args, checkouts=False, create=False)
        both, _ = plan(*args, checkouts=True, create=False)
        assert alone == [REPO / "a"]
        assert both == [OTHER / "a", REPO / "a"]

    def test_checkouts_outside_a_repository_adds_nothing(self) -> None:
        catalog = FakeCatalog(at(OTHER / "a", repository=GIT, checkout=OTHER))
        trees, _ = plan(
            catalog, REPO, Files(), Asked(), no_config, checkouts=True, create=False
        )
        assert trees == []

    def test_the_catalog_is_listed_once(self) -> None:
        catalog = FakeCatalog(at(REPO))
        plan(
            catalog,
            REPO / "src",
            Files(),
            Asked(),
            no_config,
            checkouts=True,
            create=False,
        )
        assert catalog.listings == 1


class FakeSearch:
    """Record each build and close, and fail as told."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.built: list[Path] = []
        self.closed = False

    def build_index(self, root: Path, on_progress=None) -> int:
        if on_progress is not None:
            on_progress(Progress(REFRESH))
        if self.error is not None:
            raise self.error
        self.built.append(root)
        return 0

    def close(self) -> None:
        self.closed = True


class Opener:
    """Open a fake search for each tree, and record what was asked."""

    def __init__(self, **failing) -> None:
        self.failing = failing
        self.asked: list[tuple[Path, RepositoryCheckout | None]] = []
        self.searches: dict[Path, FakeSearch] = {}

    def __call__(self, tree: Path, identity):
        self.asked.append((tree, identity))
        failure = self.failing.get(tree.name)
        if isinstance(failure, StoreBusy):
            raise failure
        search = FakeSearch(failure)
        self.searches[tree] = search
        return search


class TestRefreshTrees:
    def test_each_tree_in_order_with_what_its_index_records(self) -> None:
        opener = Opener()
        trees = [REPO / "a", REPO / "b"]
        done = refresh_trees(trees, {REPO / "a": (GIT, REPO)}, Files(), opener)
        assert done == trees
        assert opener.asked == [(REPO / "a", (GIT, REPO)), (REPO / "b", None)]
        assert all(s.closed for s in opener.searches.values())

    def test_a_kept_tree_is_left_out_and_named(self, caplog) -> None:
        opener = Opener()
        with caplog.at_level(logging.INFO, logger="ish"):
            done = refresh_trees(
                [REPO / "a", REPO / "b"], {}, Files(), opener, kept={REPO / "a"}
            )
        assert done == [REPO / "b"]
        assert f"ish-serve keeps {REPO / 'a'} current. Leaving them out." in (
            caplog.text
        )

    def test_a_place_that_is_not_there_is_skipped(self, tmp_path, caplog) -> None:
        gone = tmp_path / "gone"
        files = Files(places={gone: "gone", tmp_path: "here"})
        done = refresh_trees([gone, tmp_path], {}, files, Opener())
        assert done == [tmp_path]
        assert f"Cannot refresh {gone}: it is not a directory." in caplog.text

    def test_each_step_names_its_tree_and_count(self) -> None:
        steps: list[Progress] = []
        refresh_trees([REPO / "a", REPO / "b"], {}, Files(), Opener(), steps.append)
        assert [(s.tree, s.tree_number, s.tree_count) for s in steps] == [
            (REPO / "a", 1, 2),
            (REPO / "a", 1, 2),
            (REPO / "b", 2, 2),
            (REPO / "b", 2, 2),
        ]

    def test_a_server_that_fails_stops_its_tree_alone(self, caplog) -> None:
        files = Files({SPECS: FakeSource(), BASE / "sys": FakeSource()}, base=BASE)
        opener = Opener(specs=StoreBusy("held"), sys=OSError("down"))
        done = refresh_trees([SPECS, BASE / "sys", REPO], {}, files, opener)
        assert done == [REPO]
        assert caplog.text.count("Cannot refresh svn+https://") == 2
        assert opener.searches[BASE / "sys"].closed

    def test_a_server_that_fills_the_memory_stops_its_tree_alone(self, caplog) -> None:
        """A MemoryError ended the refresh, so no tree after it came up to date."""
        files = Files({SPECS: FakeSource()}, base=BASE)
        opener = Opener(specs=MemoryError())
        assert refresh_trees([SPECS, REPO], {}, files, opener) == [REPO]
        assert "Cannot refresh svn+https://" in caplog.text
        assert "out of memory" in caplog.text
        assert opener.searches[SPECS].closed

    @pytest.mark.parametrize(
        "error", [StoreBusy("held"), OSError("disk"), MemoryError()]
    )
    def test_a_tree_of_this_machine_that_fails_raises(self, error) -> None:
        with pytest.raises(type(error)):
            refresh_trees([REPO / "a"], {}, Files(), Opener(a=error))

"""Verify which trees a refresh visits, and how it visits each, with fakes."""

import logging
from functools import partial
from pathlib import Path

import pytest

from ish.application import refresh
from ish.application.division import IndexLeft
from ish.application.files import Files
from ish.application.ports.embedder import ModelUnavailable
from ish.application.ports.file_source import FileSourceError
from ish.application.ports.index_catalog import IndexEntry, RepositoryCheckout
from ish.application.ports.vector_store import (
    LockFailed,
    StoreBusy,
    StoreDamaged,
    StoreReplaced,
    StoreTooNew,
)
from ish.application.progress import FAILED, HELD, LEFT, REFRESH, Progress
from ish.application.refresh import (
    LONGEST_LOOK_SECONDS,
    Misconfigured,
    next_look,
    refresh_tree,
    refresh_trees,
)
from ish.application.search import OPENS
from tests.unit.application.fake_source import FakeSource
from tests.unit.application.test_stored import FakeCatalog, not_asked

REPO = Path("/tmp/tree/repo")
GIT = REPO / ".git"
OTHER = Path("/tmp/tree/other-checkout")
BASE = Path("/tmp/idx/trees")
SPECS = BASE / "hwe" / "specs"
DOCS = Path("/tmp/tree/docs")

plan = partial(refresh.plan, takes=not_asked)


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
            create=True,
        )
        assert trees == [REPO / "a"]

    @pytest.mark.parametrize("create", [False, True])
    @pytest.mark.parametrize("own_config", [False, True])
    def test_a_folder_of_an_indexed_tree_refreshes_that_tree(
        self, create: bool, own_config: bool
    ) -> None:
        """A folder with a config file got a second index of the same files."""
        trees, identities = plan(
            FakeCatalog(at(REPO, repository=REPO / ".git")),
            REPO / "src",
            Files(),
            Asked(),
            lambda tree: own_config,
            create=create,
        )
        assert trees == [REPO]
        assert identities[REPO] == (REPO / ".git", None)

    @pytest.mark.parametrize("create", [False, True])
    def test_an_index_of_another_checkout_is_none_below_the_folder(
        self, create: bool
    ) -> None:
        """A refresh of the folder left the index above it as it was."""
        other = at(BASE / "wt", repository=REPO / "src" / ".git")
        trees, _ = plan(
            FakeCatalog(at(REPO), other),
            REPO / "src",
            Files(),
            lambda tree: (REPO / "src" / ".git", REPO / "src"),
            no_config,
            create=create,
        )
        assert trees == [REPO]

    def test_a_source_on_a_server_is_no_index_below_the_folder(self) -> None:
        """The directory of the sources can lie in a folder of an indexed tree."""
        files = Files({SPECS: FakeSource()}, base=BASE)
        trees, _ = plan(
            FakeCatalog(at(BASE.parent.parent), at(SPECS)),
            BASE.parent,
            files,
            Asked(),
            no_config,
            create=False,
        )
        assert trees == [BASE.parent.parent, SPECS]

    @pytest.mark.parametrize(
        ("above", "create", "visited"),
        [
            ([], True, [REPO, REPO / "a"]),
            ([], False, [REPO / "a"]),
            ([REPO.parent], True, [REPO.parent, REPO / "a"]),
        ],
        ids=["build", "read", "above"],
    )
    def test_the_whole_folder_needs_the_index_of_its_owner(
        self, above: list[Path], create: bool, visited: list[Path]
    ) -> None:
        trees, _ = plan(
            FakeCatalog(*map(at, above), at(REPO / "a")),
            REPO,
            Files(),
            Asked(),
            no_config,
            create=create,
            whole=True,
        )
        assert trees == visited

    def test_a_folder_that_has_an_index_keeps_it(self) -> None:
        trees, _ = plan(
            FakeCatalog(at(REPO), at(REPO / "src")),
            REPO / "src",
            Files(),
            Asked(),
            lambda tree: True,
            create=True,
        )
        assert trees == [REPO / "src"]

    def test_a_place_inside_an_indexed_tree_is_visited_with_that_tree(self) -> None:
        """Another checkout is no part of the tree, so its place stays apart."""
        inside, apart = REPO / "docs", REPO / "copy" / "docs"
        trees, _ = plan(
            FakeCatalog(at(REPO, checkout=REPO)),
            REPO,
            Files(places={inside: "docs", apart: "copy"}),
            lambda tree: (None, REPO / "copy" if tree == apart else REPO),
            no_config,
            create=True,
        )
        assert trees == [REPO, apart]

    @pytest.mark.parametrize("asked", [REPO, REPO / "src", Path("/tmp/tree/other")])
    def test_a_place_in_another_repository_is_visited_for_itself(
        self, asked: Path
    ) -> None:
        """A search of another tree read no index of it, whatever the root holds."""
        library = REPO / "lib"
        trees, _ = plan(
            FakeCatalog(at(REPO, repository=REPO / ".git", checkout=REPO)),
            asked,
            Files(places={library: "library"}),
            lambda tree: (
                (library / ".git", library)
                if tree == library
                else (REPO / ".git", REPO)
            ),
            no_config,
            create=True,
        )
        assert trees == [asked if asked.name == "other" else REPO, library]

    def test_git_is_asked_of_a_place_only_beside_an_index_around_it(self) -> None:
        inside, away = REPO / "docs", REPO.parent / "away"
        asked = Asked((REPO / ".git", REPO))
        trees, _ = plan(
            FakeCatalog(at(REPO, repository=REPO / ".git", checkout=REPO)),
            REPO,
            Files(places={inside: "docs", away: "away"}),
            asked,
            no_config,
            create=True,
        )
        assert trees == [REPO, away]
        assert asked.paths == [REPO, inside]

    @pytest.mark.parametrize("takes", [True, False])
    def test_the_options_of_the_root_decide_for_a_submodule(self, takes: bool) -> None:
        library = REPO / "lib"
        trees, _ = refresh.plan(
            FakeCatalog(at(REPO, repository=REPO / ".git", checkout=REPO)),
            library / "src",
            Files(),
            Asked((library / ".git", library)),
            no_config,
            create=True,
            takes=lambda *asked: takes and asked == (REPO, REPO, library),
        )
        assert trees == [REPO if takes else library / "src"]

    @pytest.mark.parametrize("asked", [BASE.parent, BASE, SPECS, SPECS / "docs"])
    def test_a_source_that_nobody_names_is_not_stored(self, asked: Path) -> None:
        """A refresh built nothing for a home whose one index is such a source."""
        trees, identities = plan(
            FakeCatalog(at(SPECS)),
            asked,
            Files(),
            Asked(),
            no_config,
            create=True,
            unnamed=lambda tree: tree == BASE or BASE in tree.parents,
        )
        assert trees == ([asked] if asked == BASE.parent else [])
        assert identities == {}

    def test_nothing_stored_and_nothing_asked_visits_nothing(self) -> None:
        trees, _ = plan(
            FakeCatalog(),
            REPO,
            Files(),
            Asked(),
            no_config,
            create=False,
        )
        assert trees == []

    @pytest.mark.parametrize("own", [False, True])
    def test_a_checkout_with_no_index_gets_one_and_the_stored_one_no_visit(
        self, own: bool
    ) -> None:
        """A path means its own trees and no other checkout of the repository."""
        trees, _ = plan(
            FakeCatalog(at(OTHER, repository=GIT, checkout=OTHER)),
            REPO,
            Files(),
            Asked((GIT, REPO)),
            lambda tree: own,
            create=True,
        )
        assert trees == [REPO]

    def test_the_catalog_is_listed_once(self) -> None:
        catalog = FakeCatalog(at(REPO))
        plan(
            catalog,
            REPO / "src",
            Files(),
            Asked(),
            no_config,
            create=False,
        )
        assert catalog.listings == 1


class FakeSearch:
    """Record each build and close, and fail as told."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.built: list[Path] = []
        self.waited: list[bool] = []
        self.closed = False

    def build_index(self, root: Path, on_progress=None, *, wait=False) -> int:
        self.waited.append(wait)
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
        at_open = (StoreBusy, Misconfigured, StoreDamaged, StoreTooNew)
        if isinstance(failure, at_open):
            raise failure
        search = FakeSearch(failure)
        self.searches[tree] = search
        return search


def _left_out(steps: list[Progress]) -> list[tuple[Path | None, str]]:
    """Return each tree that a refresh left as it is, and the stage that says why."""
    return [(step.tree, step.stage) for step in steps if step.left_out]


class TestRefreshTrees:
    @pytest.fixture(autouse=True)
    def nothing_warned(self, monkeypatch) -> None:
        """Forget what an earlier test warned about the same tree."""
        monkeypatch.setattr(refresh, "_LEFT_OUT", {})

    def test_each_tree_in_order_with_what_its_index_records(self) -> None:
        opener = Opener()
        trees = [REPO / "a", REPO / "b"]
        done = refresh_trees(trees, {REPO / "a": (GIT, REPO)}, Files(), opener)
        assert done == trees
        assert opener.asked == [(REPO / "a", (GIT, REPO)), (REPO / "b", None)]
        assert all(s.closed for s in opener.searches.values())

    def test_a_place_that_is_not_there_is_skipped(self, tmp_path, caplog) -> None:
        gone = tmp_path / "gone"
        files = Files(places={gone: "gone", tmp_path: "here"})
        steps: list[Progress] = []
        done = refresh_trees([gone, tmp_path], {}, files, Opener(), steps.append)
        assert done == [tmp_path]
        assert _left_out(steps) == [(gone, FAILED)]
        assert f"Cannot refresh {gone}: it is not a directory." in caplog.text

    @pytest.mark.parametrize(
        "error", [IndexLeft("leave it", REPO), StoreTooNew(REPO)], ids=["left", "new"]
    )
    @pytest.mark.parametrize("wait", [False, True])
    def test_an_index_that_ish_must_leave_stops_its_tree_alone(
        self, caplog, error: Exception, wait: bool
    ) -> None:
        """A server warns once, however many rounds it runs."""
        opener = Opener(a=error)
        trees = [REPO / "a", REPO / "b"]
        steps: list[Progress] = []
        for _round in range(3):
            done = refresh_trees(trees, {}, Files(), opener, steps.append, wait=wait)
            assert done == [REPO / "b"]
        assert _left_out(steps) == [(REPO / "a", LEFT)] * 3
        # The index can be that of a tree above the folder.
        assert [s.left for s in steps if s.left_out] == [{REPO: str(error)}] * 3
        assert caplog.text.count(str(error)) == 1

    def test_a_damaged_index_stops_its_tree_alone(self, caplog) -> None:
        """No ish can refresh it, so a server does not leave it to its clients."""
        opener = Opener(a=StoreDamaged("The index a is damaged.", REPO / "a"))
        steps: list[Progress] = []
        for _round in range(2):
            trees = [REPO / "a", REPO / "b"]
            done = refresh_trees(trees, {}, Files(), opener, steps.append)
            assert done == [REPO / "b"]
        assert _left_out(steps) == [(REPO / "a", FAILED)] * 2
        whys = [step.left for step in steps if step.left]
        assert whys == [{REPO / "a": "The index a is damaged."}] * 2
        assert caplog.text.count("The index a is damaged.") == 1

    def test_the_folders_of_one_index_warn_once(self, caplog) -> None:
        """A refresh of each folder gave the same warning about one index."""
        error = StoreTooNew(REPO)
        opener = Opener(a=error, b=error)
        assert refresh_trees([REPO / "a", REPO / "b"], {}, Files(), opener) == []
        assert [r.message for r in caplog.records] == [str(error)]

    def test_a_newer_ish_can_write_the_tables_after_the_open(self) -> None:
        late = FakeSearch(StoreTooNew(REPO / "a"))
        done = refresh_trees([REPO / "a"], {}, Files(), lambda _t, _i: late)
        assert done == []
        assert late.closed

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
        steps: list[Progress] = []
        trees = [SPECS, BASE / "sys", REPO]
        done = refresh_trees(trees, {}, files, opener, steps.append)
        assert done == [REPO]
        assert _left_out(steps) == [(SPECS, FAILED), (BASE / "sys", FAILED)]
        assert caplog.text.count("Cannot refresh svn+https://") == 2
        assert opener.searches[BASE / "sys"].closed

    def test_the_reason_holds_no_password(self) -> None:
        """The program that asked for the refresh shows the reason to a person."""
        files = Files({SPECS: FakeSource()}, base=BASE)
        opener = Opener(specs=OSError("No reply of https://me:hunter2@host/repo"))
        steps: list[Progress] = []
        refresh_trees([SPECS], {}, files, opener, steps.append)
        (why,) = [step.left for step in steps if step.left_out]
        assert why == {SPECS: "No reply of https://host/repo"}

    def test_a_server_that_fills_the_memory_stops_its_tree_alone(self, caplog) -> None:
        """A MemoryError ended the refresh, so no tree after it came up to date."""
        files = Files({SPECS: FakeSource()}, base=BASE)
        opener = Opener(specs=MemoryError())
        steps: list[Progress] = []
        done = refresh_trees([SPECS, REPO], {}, files, opener, steps.append)
        assert done == [REPO]
        assert _left_out(steps) == [(SPECS, FAILED)]
        assert "Cannot refresh svn+https://" in caplog.text
        assert "out of memory" in caplog.text
        assert opener.searches[SPECS].closed

    def test_a_tree_that_another_program_refreshes_is_passed_by(self, caplog) -> None:
        """It is no failure, and the trees after it still come up to date."""
        opened: list[FakeSearch] = []

        def open_search(tree: Path, identity) -> FakeSearch:
            opened.append(FakeSearch(StoreBusy("held") if tree.name == "a" else None))
            return opened[-1]

        steps: list[Progress] = []
        with caplog.at_level(logging.INFO, logger="ish"):
            done = refresh_trees(
                [REPO / "a", REPO / "b"], {}, Files(), open_search, steps.append
            )
            again = refresh_trees([REPO / "a"], {}, Files(), open_search)
        assert done == [REPO / "b"]
        assert again == []
        assert _left_out(steps) == [(REPO / "a", HELD)]
        said = [r.levelno for r in caplog.records if r.getMessage() == "held"]
        assert said == [logging.INFO, logging.INFO]
        assert all(search.closed for search in opened)
        assert [search.waited for search in opened] == [[False], [False], [False]]

    def test_a_tree_whose_index_does_not_lock_is_passed_by(self, caplog) -> None:
        opener = Opener(a=LockFailed("no lock"))
        steps: list[Progress] = []
        trees = [REPO / "a", REPO / "b"]
        done = refresh_trees(trees, {}, Files(), opener, steps.append)
        assert done == [REPO / "b"]
        assert _left_out(steps) == [(REPO / "a", FAILED)]
        assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
            (logging.WARNING, "no lock")
        ]

    def test_a_tree_with_a_config_nobody_can_read_stops_no_other(self, caplog) -> None:
        """One syntax error in a file kept every other tree out of date."""
        files = Files({SPECS: FakeSource()}, base=BASE)
        opener = Opener(a=Misconfigured("line 1"), specs=Misconfigured("line 2"))
        steps: list[Progress] = []
        trees = [REPO / "a", SPECS, REPO / "b"]
        for _round in range(2):
            done = refresh_trees(trees, {}, files, opener, steps.append, wait=True)
            assert done == [REPO / "b"]
        assert _left_out(steps) == [(REPO / "a", FAILED), (SPECS, FAILED)] * 2
        assert caplog.messages == [
            f"Cannot refresh {REPO / 'a'}: line 1",
            f"Cannot refresh {files.url_of(SPECS)}: line 2",
        ]

    def test_a_model_that_the_backend_does_not_have_stops_no_other(
        self, caplog
    ) -> None:
        """The backend can say so at the first text, long after the index opened."""
        opener = Opener(a=ModelUnavailable("no such model"))
        trees = [REPO / "a", REPO / "b"]
        steps: list[Progress] = []
        assert refresh_trees(trees, {}, Files(), opener, steps.append) == trees[1:]
        assert _left_out(steps) == [(REPO / "a", FAILED)]
        assert caplog.messages == [f"Cannot refresh {REPO / 'a'}: no such model"]
        assert opener.searches[REPO / "a"].closed

    def test_a_model_of_the_only_tree_is_an_error(self) -> None:
        opener = Opener(a=ModelUnavailable("no such model"))
        with pytest.raises(ModelUnavailable, match="no such model"):
            refresh_trees([REPO / "a"], {}, Files(), opener)
        assert opener.searches[REPO / "a"].closed

    @pytest.mark.parametrize(
        "error",
        [FileSourceError("down"), ModelUnavailable("gone")],
        ids=["server", "model"],
    )
    def test_a_caller_with_one_tree_gets_the_error_itself(
        self, error: Exception
    ) -> None:
        """The type says that a model or a server failed. A step holds a text alone."""
        files = Files({SPECS: FakeSource()}, base=BASE)
        opener = Opener(specs=error)

        def visit(*raises: type[Exception]) -> Progress | None:
            return refresh_tree(
                SPECS,
                files,
                lambda: opener(SPECS, None),
                lambda _step: None,
                raises=raises,
            )

        with pytest.raises(type(error)):
            visit(ModelUnavailable, FileSourceError)
        left = visit()
        assert left is not None and left.stage == FAILED

    def test_an_index_that_does_not_lock_warns_once_until_it_locks(
        self, caplog
    ) -> None:
        """ish-daemon wrote the same warning each half minute."""
        rounds = ["no lock", "no lock", "no space", None, "no space"]
        with caplog.at_level(logging.INFO, logger="ish"):
            for text in rounds:
                failure = None if text is None else LockFailed(text)
                refresh_trees([REPO / "a"], {}, Files(), Opener(a=failure))
        said = [
            (r.levelno, r.getMessage())
            for r in caplog.records
            if r.getMessage() in rounds
        ]
        assert said == [
            (logging.WARNING, "no lock"),
            (logging.INFO, "no lock"),
            (logging.WARNING, "no space"),
            (logging.WARNING, "no space"),
        ]

    def test_a_caller_that_waits_hears_that_an_index_does_not_lock(self) -> None:
        opener = Opener(a=LockFailed("no lock"))
        with pytest.raises(LockFailed):
            refresh_trees([REPO / "a"], {}, Files(), opener, wait=True)
        assert opener.searches[REPO / "a"].closed

    def test_an_index_that_went_during_the_wait_is_opened_again(self) -> None:
        opened: list[FakeSearch] = []

        def open_search(tree: Path, identity) -> FakeSearch:
            opened.append(FakeSearch(None if opened else StoreReplaced("gone")))
            return opened[-1]

        assert refresh_trees([REPO], {}, Files(), open_search) == [REPO]
        assert [search.built for search in opened] == [[], [REPO]]
        assert all(search.closed for search in opened)

    def test_an_index_that_goes_each_time_ends_the_refresh(self) -> None:
        opener = Opener(a=StoreReplaced("gone"))
        with pytest.raises(StoreReplaced):
            refresh_trees([REPO / "a"], {}, Files(), opener)
        assert len(opener.asked) == OPENS

    def test_a_caller_that_asks_to_wait_waits_at_each_tree(self) -> None:
        opener = Opener()
        refresh_trees([REPO / "a", REPO / "b"], {}, Files(), opener, wait=True)
        assert [s.waited for s in opener.searches.values()] == [[True], [True]]

    @pytest.mark.parametrize(
        "error", [StoreBusy("held"), OSError("disk"), MemoryError()]
    )
    def test_a_tree_of_this_machine_that_fails_raises(self, error) -> None:
        with pytest.raises(type(error)):
            refresh_trees([REPO / "a"], {}, Files(), Opener(a=error))


class TestTheNextLookAtAHeldIndex:
    def looks(self, interval: float, count: int = 8) -> list[float]:
        found: list[float] = []
        for _ in range(count):
            found.append(next_look(found[-1] if found else None, interval))
        return found

    def test_each_is_twice_as_far_until_the_interval(self) -> None:
        assert self.looks(10) == [1, 2, 4, 8, 10, 10, 10, 10]

    def test_a_short_interval_bounds_the_first(self) -> None:
        assert self.looks(0.5, 2) == [0.5, 0.5]

    def test_no_interval_has_a_bound_of_its_own(self) -> None:
        assert self.looks(0)[-1] == LONGEST_LOOK_SECONDS

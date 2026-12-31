"""Verify forget and sweep against a catalog held in memory."""

import logging
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from functools import partial
from pathlib import Path

import pytest

from ish.application import stored
from ish.application.files import Files
from ish.application.ports.index_catalog import (
    IndexCatalog,
    IndexEntry,
    RepositoryCheckout,
)
from ish.application.stored import (
    above,
    below,
    describes,
    forget_index,
    forget_own_index,
    indexes_for,
    recorded_scope,
    rules_trees,
    sources_beside,
    sweep_vectors,
    takes_none,
    text_tree,
)
from ish.domain.chunk import Chunk
from tests.unit.application.fake_source import FakeSource

REPO = Path("/tmp/tree/repo")
GIT = REPO / ".git"


def not_asked(tree: Path, _checkout: Path | None, folder: Path) -> bool:
    raise AssertionError(f"no other repository is at {folder} in {tree}")


covering = partial(stored.covering, takes=not_asked)
covered_by = partial(stored.covered_by, takes=not_asked)
newer_trees = partial(stored.newer_trees, takes=not_asked)
owner = partial(stored.owner, takes=not_asked)
stored_trees = partial(stored.stored_trees, takes=not_asked)
text_trees = partial(stored.text_trees, takes=not_asked)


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
        # The indexes that are locked now, each lock taken with whether
        # its writer waits, and what happens while a writer waits.
        self.held: list[Path] = []
        self.locks: list[tuple[Path, bool]] = []
        self.during_wait: Callable[[], None] = lambda: None
        # The tree of an index, and a chunk in it.
        self.chunks: list[tuple[Path, Chunk]] = []
        # The end of the last complete check of each index file.
        self.checks: dict[Path, float] = {}
        # What another program does before the sweep locks the shared store.
        self.before_sweep: Callable[[], None] = lambda: None

    def entries(self) -> list[IndexEntry]:
        self.listings += 1
        return list(self.listed)

    @contextmanager
    def writing(
        self,
        entry: IndexEntry,
        *,
        wait: bool = False,
        on_wait: Callable[[], None] = lambda: None,
    ) -> Iterator[None]:
        self.locks.append((entry.path, wait))
        self.during_wait()
        self.held.append(entry.path)
        yield
        self.held.remove(entry.path)

    @contextmanager
    def sweeping(self, repository: Path) -> Iterator[None]:
        assert self.held == [], "a sweep takes the lock of the shared store first"
        self.before_sweep()
        shared = self.shared_store_for(repository)
        self.held.append(shared)
        yield
        assert self.held == [shared]
        self.held.remove(shared)

    def forget(self, entry: IndexEntry) -> list[Path]:
        assert self.held == [entry.path], "the index goes with no lock"
        self.forgotten.append(entry)
        return [entry.path]

    def holds(
        self, tree: Path, path: Path, part: Sequence[int | str | None] = ()
    ) -> bool:
        return any(
            (tree, path, *part) == (at, chunk.path, *chunk.identity[: len(part)])
            for at, chunk in self.chunks
        )

    def mark(self, index: Path) -> str | None:
        raise AssertionError("no rule of a tree asks this")

    def checked(self, index: Path) -> float | None:
        return self.checks.get(index)

    def holds_below(
        self, tree: Path, folder: Path, passes: Callable[[Path], bool] | None = None
    ) -> bool:
        raise AssertionError("no rule of a tree asks this")

    def chunk_paths(self, tree: Path) -> frozenset[str]:
        raise AssertionError("no rule of a tree asks this")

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

    def test_each_index_goes_alone_after_a_wait(self) -> None:
        """A wait for one index keeps no other index locked."""
        catalog = FakeCatalog(entry("two"), entry("one"))
        forget_index(catalog, REPO)
        assert catalog.locks == [
            (Path("/tmp/idx/one.db"), True),
            (Path("/tmp/idx/two.db"), True),
        ]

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

    def test_a_window_does_not_wait(self) -> None:
        catalog = FakeCatalog(entry("one"))
        forget_own_index(catalog, REPO / "one")
        assert catalog.locks == [(Path("/tmp/idx/one.db"), False)]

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

    def test_every_index_that_shares_the_vectors_is_locked(self) -> None:
        """A tree that is gone counts, and another repository does not."""
        gone = entry("gone", present=False)
        other = entry("x", Path("/tmp/b/.git"))
        catalog = FakeCatalog(entry("two"), gone, other, entry("one"))
        held: list[Path] = []

        def prune(keeper: IndexEntry, others: Sequence[IndexEntry]) -> int:
            held.extend(catalog.held)
            return 0

        sweep_vectors(catalog, REPO, lambda path: (GIT, REPO), prune)
        # Every other program holds one lock, so nobody waits for each other.
        assert held == [
            catalog.shared_store_for(GIT),
            *[Path(f"/tmp/idx/{name}.db") for name in ("two", "gone", "one")],
        ]
        assert all(wait for _path, wait in catalog.locks)
        assert catalog.held == []

    def test_an_index_outside_a_repository_takes_its_own_lock_alone(self) -> None:
        """It shares no store, so no lock of a shared store is made."""
        catalog = FakeCatalog(entry("alone", None))
        held: list[Path] = []

        def prune(keeper: IndexEntry, others: Sequence[IndexEntry]) -> int:
            held.extend(catalog.held)
            return 0

        sweep_vectors(catalog, REPO / "alone", lambda path: (None, None), prune)
        assert held == [Path("/tmp/idx/alone.db")]

    def test_an_index_that_joins_before_the_sweep_locks_the_store_is_locked(
        self,
    ) -> None:
        """Its first writer passed the lock of the shared store, and it can write.

        A sweep that listed the indexes before it took that lock did not wait
        for the writer, and deleted the vector of its new chunk.
        """
        catalog = FakeCatalog(entry("one"))
        held: list[Path] = []

        def join() -> None:
            catalog.listed = [entry("new"), entry("one")]

        def prune(keeper: IndexEntry, others: Sequence[IndexEntry]) -> int:
            held.extend(catalog.held)
            return 0

        catalog.before_sweep = join
        sweep_vectors(catalog, REPO, lambda path: (GIT, REPO), prune)
        assert held == [
            catalog.shared_store_for(GIT),
            Path("/tmp/idx/new.db"),
            Path("/tmp/idx/one.db"),
        ]

    def test_an_index_that_appears_during_the_wait_is_asked(self) -> None:
        """It writes nothing until the sweep ends, so the sweep needs no lock of it.

        The sweep opens the shared store through an index that it locked.
        """
        catalog = FakeCatalog(entry("one"))
        calls: list = []

        def appear() -> None:
            catalog.listed = [entry("new"), entry("one")]

        def prune(keeper: IndexEntry, others: Sequence[IndexEntry]) -> int:
            calls.append((keeper, list(others), catalog.held[1:]))
            return 7

        catalog.during_wait = appear
        assert sweep_vectors(catalog, REPO, lambda path: (GIT, REPO), prune) == 7
        assert calls == [(entry("one"), [entry("new")], [Path("/tmp/idx/one.db")])]

    def test_an_index_that_goes_during_the_wait_is_not_opened(self) -> None:
        """To open it makes an empty index of a forgotten tree."""
        catalog = FakeCatalog(entry("one"), entry("two"))
        calls: list = []

        def go() -> None:
            catalog.listed = [entry("two")]

        catalog.during_wait = go
        sweep_vectors(catalog, REPO, lambda path: (GIT, REPO), self._prune(calls))
        assert calls == [(entry("two"), [])]

    def test_a_sweep_with_no_index_left_to_open_takes_nothing(self) -> None:
        catalog = FakeCatalog(entry("one"))
        calls: list = []

        def replace() -> None:
            catalog.listed = [entry("new")]

        catalog.during_wait = replace
        prune = self._prune(calls)
        assert sweep_vectors(catalog, REPO, lambda path: (GIT, REPO), prune) == 0
        assert calls == []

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


class TestARepositoryInsideAnIndexedTree:
    """The options of the tree decide whether its index describes a submodule."""

    inner: RepositoryCheckout = (GIT / "modules" / "lib", SUBMODULE)

    @pytest.fixture(autouse=True)
    def questions(self) -> None:
        self.asked: list[tuple[Path, Path | None, Path]] = []
        # What each tree answers. No other tree takes the submodule.
        self.answers: dict[Path, bool] = {MAIN: True}

    def takes(self, tree: Path, checkout: Path | None, folder: Path) -> bool:
        self.asked.append((tree, checkout, folder))
        return self.answers.get(tree, False)

    @staticmethod
    def outer(tree: Path = MAIN, **fields) -> IndexEntry:
        return at(tree, **{"repository": GIT, "checkout": MAIN} | fields)

    def tree(self, entries, path: Path, identity=inner) -> Path | None:
        repository, checkout = identity
        found = covering(
            entries, path, checkout, repository=repository, takes=self.takes
        )
        return found and found.tree

    @pytest.mark.parametrize("path", [SUBMODULE, SUBMODULE / "src" / "new"])
    @pytest.mark.parametrize(
        ("answer", "tree"),
        [
            pytest.param(True, MAIN, id="a tree that takes it"),
            pytest.param(False, None, id="a tree that does not"),
        ],
    )
    def test_the_answer_about_its_top_decides_for_each_folder(
        self, path: Path, answer: bool, tree: Path | None
    ) -> None:
        self.answers[MAIN] = answer
        assert self.tree([self.outer()], path) == tree
        assert self.asked == [(MAIN, MAIN, SUBMODULE)]

    def test_the_nearest_tree_that_takes_it_covers_it(self) -> None:
        near = SUBMODULE.parent
        entries = [self.outer(), self.outer(near)]
        assert self.tree(entries, SUBMODULE) == MAIN
        self.asked.clear()
        self.answers[near] = True
        assert self.tree(entries, SUBMODULE) == near
        assert self.asked == [(near, MAIN, SUBMODULE)]

    def test_another_checkout_of_the_repository_is_never_covered(self) -> None:
        """The index can hold the files of a worktree too, with ``git = false``."""
        assert self.tree([self.outer()], WORKTREE, (GIT, WORKTREE)) is None
        assert self.asked == []

    @pytest.mark.parametrize(
        ("identity", "fields"),
        [
            ((GIT, MAIN), {}),
            ((None, None), {}),
            (inner, {"repository": None, "checkout": None}),
        ],
        ids=["the same checkout", "a path in none", "an index that records none"],
    )
    def test_no_tree_is_asked_when_the_checkouts_decide(self, identity, fields) -> None:
        assert self.tree([self.outer(**fields)], SUBMODULE, identity) == MAIN
        assert self.asked == []

    @pytest.mark.parametrize(
        ("identity", "fields"),
        [((None, SUBMODULE), {}), (inner, {"repository": None})],
        ids=["the path", "the index"],
    )
    def test_a_checkout_of_no_known_repository_is_another_checkout(
        self, identity, fields
    ) -> None:
        assert self.tree([self.outer(**fields)], SUBMODULE, identity) is None
        assert self.asked == []

    def test_a_path_in_no_known_checkout_is_not_that_of_a_checkout(self) -> None:
        """A search takes the nearest index for it. What a daemon builds is unsure."""
        nowhere = (None, None)
        assert describes(MAIN, nowhere, nowhere, self.takes)
        assert not describes(MAIN, (GIT, MAIN), nowhere, self.takes)
        bare = (GIT / "modules" / "lib", None)
        assert not describes(MAIN, (GIT, MAIN), bare, self.takes)
        assert self.asked == []

    @pytest.mark.parametrize("tree", [SUBMODULE, SUBMODULE / "src"])
    def test_a_tree_in_the_inner_repository_describes_it(self, tree: Path) -> None:
        """Its index still records the repository from before the inner one came."""
        assert self.tree([self.outer(tree)], SUBMODULE / "src" / "a") == tree
        assert self.asked == []

    def test_a_checkout_that_git_spells_in_another_way_asks_no_tree(self) -> None:
        """A disk can take two spellings of a folder for one."""
        other = Path(str(SUBMODULE).upper())
        identity = (other / ".git", other)
        assert self.tree([self.outer()], SUBMODULE / "src", identity) is None
        assert self.asked == []

    @pytest.mark.parametrize("federate", [False, True])
    def test_each_decision_takes_the_same_index(self, federate: bool) -> None:
        given = ([self.outer()], SUBMODULE / "src", self.inner, Files())
        options = {"federate": federate, "takes": self.takes}
        assert owner(*given, **options) == MAIN
        assert text_trees(*given, **options) == [MAIN]
        assert stored_trees(*given, **options) == [MAIN]
        newer = ([self.outer(newer=True)], *given[1:])
        assert newer_trees(*newer, **options) == [MAIN]

    @pytest.mark.parametrize("federate", [False, True])
    def test_an_index_of_its_own_wins(self, federate: bool) -> None:
        repository, checkout = self.inner
        own = at(SUBMODULE, repository=repository, checkout=checkout)
        entries = [self.outer(), own]
        given = (self.inner, Files())
        options = {"federate": federate, "takes": self.takes}
        assert owner(entries, SUBMODULE, *given, **options) == SUBMODULE
        assert covered_by(entries, SUBMODULE / "src", *given, **options) == own
        assert self.asked == []

    def test_no_decision_works_without_the_question(self) -> None:
        """A caller that forgot it took a submodule for a tree with no index."""
        path, given = SUBMODULE / "src", (self.inner, Files())
        for decide in (
            stored.covered_by,
            stored.owner,
            stored.text_trees,
            stored.newer_trees,
            stored.stored_trees,
        ):
            with pytest.raises(TypeError, match="takes"):
                decide([], path, *given, federate=True)
        with pytest.raises(TypeError, match="takes"):
            stored.covering([], path)

    def test_a_place_of_the_sources_asks_no_tree(self) -> None:
        assert not describes(MAIN, (GIT, MAIN), self.inner, takes_none)


class TestAbove:
    """A caller asks it before git names the checkout of a path."""

    def test_the_nearest_tree_comes_first(self) -> None:
        near, far = at(REPO / "a"), at(REPO)
        entries = [far, near, at(REPO / "b"), at(REPO.parent, present=False)]
        assert above(entries, REPO / "a" / "x") == [near, far]
        assert above(entries, REPO) == []


class TestCoveredBy:
    """The index above a path that a search of the path reads and writes."""

    nowhere: RepositoryCheckout = (None, None)

    def _tree(self, entries, path, *, federate=True) -> Path | None:
        found = covered_by(entries, path, self.nowhere, Files(), federate=federate)
        return found and found.tree

    def test_a_path_with_no_index_is_covered(self) -> None:
        assert self._tree([at(REPO)], REPO / "src") == REPO

    def test_a_path_with_an_index_at_it_or_below_it_is_not(self) -> None:
        assert self._tree([at(REPO), at(REPO / "src")], REPO / "src") is None
        assert self._tree([at(REPO), at(REPO / "src" / "a")], REPO / "src") is None

    def test_federation_off_looks_at_no_index_below(self) -> None:
        entries = [at(REPO), at(REPO / "src" / "a")]
        assert self._tree(entries, REPO / "src", federate=False) == REPO

    def test_an_index_of_its_own_wins_with_federation_off(self) -> None:
        """A refresh of the folder wrote the index above it with its own rules."""
        entries = [at(REPO), at(REPO / "src")]
        assert self._tree(entries, REPO / "src", federate=False) is None

    def test_an_index_above_the_directory_of_the_sources_covers_none(self) -> None:
        """The root of a source lies in the home of a user, which can be a tree."""
        specs = REPO / "ish" / "trees" / "specs"
        files = Files({specs: FakeSource()}, base=REPO / "ish" / "trees")
        for entries, tree in (([at(REPO)], None), ([at(REPO), at(specs)], specs)):
            found = covered_by(
                entries, specs / "docs", self.nowhere, files, federate=False
            )
            assert (found and found.tree) == tree

    def test_the_owner_is_the_tree_of_the_index_or_the_path(self) -> None:
        def of(*entries: IndexEntry, federate: bool = True) -> Path:
            path = REPO / "src"
            return owner(entries, path, self.nowhere, Files(), federate=federate)

        assert of() == REPO / "src"
        assert of(at(REPO)) == REPO
        assert of(at(REPO), at(REPO / "src")) == REPO / "src"
        assert of(at(REPO), at(REPO / "src" / "a")) == REPO / "src"
        assert of(at(REPO), at(REPO / "src" / "a"), federate=False) == REPO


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

    def test_the_rules_come_from_the_index_that_holds_the_chunk(self) -> None:
        outer, inner = REPO / "src", REPO / "src" / "a"

        def chunk(symbol: str = "X", end: int = 3, kind: str = "section") -> Chunk:
            return Chunk(inner / "x.md", "", kind, "markdown", symbol, 1, end)

        same = chunk()

        def order(*held: tuple[Path, Chunk], asked: Chunk | None = same) -> list[Path]:
            catalog = FakeCatalog()
            catalog.chunks = list(held)
            trees = [inner, REPO / "docs", outer]
            return rules_trees(catalog, trees, inner / "x.md", asked)

        # With no chunk, or the same one in both, the outer index decides.
        assert order() == [outer, inner]
        assert order((inner, chunk()), (outer, chunk())) == [outer, inner]
        assert order((inner, chunk()), (outer, chunk()), asked=None) == [outer, inner]
        # One index alone holds the chunk, at lines that the other one has too.
        for other in (chunk("Y"), chunk(kind="page"), chunk(end=9)):
            assert order((outer, other), (inner, chunk())) == [inner, outer]
            assert order((outer, chunk()), (inner, other)) == [outer, inner]
        # A source of a kept chat names no kind, so its lines decide.
        kept = chunk(kind="")
        assert order((outer, chunk(end=9)), (inner, chunk()), asked=kept) == [
            inner,
            outer,
        ]
        # Another chunk of the file still says which index read the file.
        assert order((inner, chunk(end=9))) == [inner, outer]
        assert order((inner, chunk()), asked=None) == [inner, outer]
        assert rules_trees(FakeCatalog(), [outer], REPO / "x.md") == []


class TestTheRepositoryOfAnIndex:
    def test_what_the_index_records_wins(self) -> None:
        entry = at(REPO, repository=GIT, checkout=REPO)
        assert recorded_scope(entry, lambda tree: (None, None)) == (GIT, REPO)

    def test_an_index_that_records_none_asks_about_its_tree(self) -> None:
        asked: list[Path] = []

        def identity_of(tree: Path) -> RepositoryCheckout:
            asked.append(tree)
            return GIT, REPO

        assert recorded_scope(at(REPO), identity_of) == (GIT, REPO)
        assert asked == [REPO]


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
        found = stored_trees(entries, REPO, (GIT, REPO), Files(), federate=False)
        assert found == [REPO]

    def test_each_stored_tree_below(self) -> None:
        entries = [at(REPO / "a", repository=GIT), at(REPO / "b")]
        found = stored_trees(entries, REPO, (None, None), Files(), federate=True)
        assert found == [REPO / "a", REPO / "b"]

    def test_nothing_stored_is_the_tree_itself(self) -> None:
        found = stored_trees([], REPO, (GIT, None), Files(), federate=True)
        assert found == [REPO]

    def test_a_folder_of_an_indexed_tree_is_that_tree(self) -> None:
        above = at(REPO, repository=GIT)
        for federate in (True, False):
            found = stored_trees(
                [above], REPO / "src", (GIT, None), Files(), federate=federate
            )
            assert found == [REPO]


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


class TestTheIndexesOfANewerIsh:
    def test_each_one_that_the_search_reads_is_named(self) -> None:
        def entry(tree: Path, *, newer: bool = True, **fields) -> IndexEntry:
            return IndexEntry(tree, Path("/tmp/i.db"), newer=newer, **fields)

        entries = [
            entry(REPO / "a"),
            entry(REPO / "b", newer=False),
            entry(REPO / "gone", present=False),
            entry(REPO.parent / "other"),
        ]
        found = newer_trees(entries, REPO, (None, None), Files(), federate=True)
        assert found == [REPO / "a"]
        assert newer_trees(entries, REPO, (None, None), Files(), federate=False) == []

    def test_the_index_above_is_one_of_them(self) -> None:
        above = IndexEntry(REPO, Path("/tmp/i.db"), newer=True)
        for federate in (True, False):
            found = newer_trees(
                [above], REPO / "a", (None, None), Files(), federate=federate
            )
            assert found == [REPO]

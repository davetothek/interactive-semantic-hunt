"""Count how often the session lists the stored indexes.

Each listing of the catalog reads every index file, and a root of many
indexes pays for each. A decision lists the catalog once. A search and
a status call several decisions, and each counts here, so a new
listing fails a test.
"""

import threading
from dataclasses import replace
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters.vector_store._catalog import IndexCatalog
from ish.interfaces.python.api import Ish
from ish.settings import Settings


class _Embedder:
    model_name = "fake"

    def embed_documents(self, texts):
        return [[float(len(t)), 1.0] for t in texts]

    def embed_query(self, text):
        return [float(len(text)), 1.0]


@pytest.fixture()
def parent(tmp_path: Path, monkeypatch) -> tuple[Path, Settings]:
    """Return a parent of two indexed trees, and the settings that read them."""
    monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: _Embedder())
    settings = Settings(git=False, cache_dir=str(tmp_path / "idx"))
    root = tmp_path / "parent"
    for name in ("a", "b"):
        tree = root / name
        (tree / "sub").mkdir(parents=True)
        (tree / "mod.py").write_text(f"def tree_{name}():\n    pass\n")
        search = bootstrap.build_search(
            replace(settings, federate=False), tree, create=True
        )
        search.build_index(tree)
        search.close()
    return root, settings


@pytest.fixture()
def listings(monkeypatch) -> list[int]:
    """Count each listing of any catalog."""
    counted: list[int] = []
    entries = IndexCatalog.entries

    def counting(self):
        counted.append(1)
        return entries(self)

    monkeypatch.setattr(IndexCatalog, "entries", counting)
    return counted


# The path a test asks about, below the parent, by its kind.
PLACES = {"parent": (), "tree": ("a",), "below": ("a", "sub")}


@pytest.mark.parametrize(
    ("place", "call", "count"),
    [
        # A tree with an index of its own finds the file and lists nothing.
        ("parent", "stored", 1),
        ("tree", "stored", 0),
        ("below", "stored", 1),
        *[(place, "keepers", 1) for place in PLACES],
        *[(place, "reads_beside", 1) for place in PLACES],
        *[(place, "_indexes", 1) for place in PLACES],
        # stored(), keepers(), build_search(), build_stores(), and _indexes()
        # share one listing.
        *[(place, "status", 1) for place in PLACES],
        # stored(), keepers(), build_search(), and build_stores() share one.
        *[(place, "search", 1) for place in PLACES],
    ],
)
def test_the_catalog_is_listed_no_more_than_this(
    parent, listings, place, call, count
) -> None:
    root, settings = parent
    with Ish(root.joinpath(*PLACES[place]), settings=settings) as ish:
        listings.clear()
        if call == "search":
            ish.search("tree")
        else:
            getattr(ish, call)()
        assert len(listings) == count


class TestTheListingStaysFresh:
    """A shared listing never hides an index that appears."""

    def test_each_call_lists_again(self, parent, listings) -> None:
        root, settings = parent
        with Ish(root, settings=settings) as ish:
            listings.clear()
            ish.search("tree")
            ish.status()
            assert len(listings) == 2

    def test_an_index_made_in_the_call_is_listed(self, parent, listings) -> None:
        root, settings = parent
        new = root / "c"
        new.mkdir()
        (new / "mod.py").write_text("def tree_c():\n    pass\n")
        with Ish(root, settings=settings) as ish, ish._listing_shared():
            before = {entry.tree for entry in ish._entries()}
            search = bootstrap.build_search(
                replace(settings, federate=False), new, create=True
            )
            search.build_index(new)
            search.close()
            after = {entry.tree for entry in ish._entries()}
            listed = len(listings)
            again = ish._entries()
        assert new.resolve() not in before
        assert new.resolve() in after
        assert {entry.tree for entry in again} == after
        assert len(listings) == listed


class TestEachThreadKeepsItsOwnListing:
    """Two threads in a call at the same time share no listing and no depth."""

    def test_two_scopes_open_at_once(self, parent, listings) -> None:
        root, settings = parent
        entered = [threading.Event(), threading.Event()]
        a_left = threading.Event()
        seen: dict[str, tuple[int, object]] = {}
        failed: list[BaseException] = []

        def run(name: str, mine: threading.Event, other: threading.Event) -> None:
            try:
                with ish._listing_shared():
                    ish._entries()
                    mine.set()
                    assert other.wait(5)
                    if name == "b":
                        assert a_left.wait(5)
                if name == "a":
                    a_left.set()
                seen[name] = (
                    getattr(ish._call, "depth", 0),
                    getattr(ish._call, "listing", None),
                )
            except BaseException as exc:  # noqa: BLE001
                failed.append(exc)

        with Ish(root, settings=settings) as ish:
            listings.clear()
            threads = [
                threading.Thread(target=run, args=("a", entered[0], entered[1])),
                threading.Thread(target=run, args=("b", entered[1], entered[0])),
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(10)
        assert failed == []
        assert len(listings) == 2
        assert seen == {"a": (0, None), "b": (0, None)}


@pytest.mark.parametrize("place", list(PLACES))
def test_a_warm_session_lists_the_catalog_no_more_than_this(
    parent, listings, place
) -> None:
    """Pin what each call of a resident session lists, after its first search."""
    root, settings = parent
    counts = []
    with Ish(root.joinpath(*PLACES[place]), settings=settings) as ish:
        for call in (
            lambda: ish.search("tree"),
            lambda: ish.search("tree"),
            lambda: ish.search("tree", stored=True),
            ish.status,
            # The command line asks beside its search, which lists for itself.
            ish.kept_by,
        ):
            listings.clear()
            call()
            counts.append(len(listings))
    # The first search builds the search of the session. A later search,
    # and a search of what is stored, the path of a keystroke, reuse it.
    assert counts == [1, 0, 0, 1, 0]


class TestAnIndexBuiltAgainIsRead:
    """An index forgotten and built again under the same name joins the search."""

    def test_the_search_reads_the_new_index(self, parent) -> None:
        root, settings = parent
        tree = root / "d"
        tree.mkdir()
        (tree / "mod.py").write_text("def tree_d():\n    pass\n")

        def build() -> None:
            search = bootstrap.build_search(
                replace(settings, federate=False), tree, create=True
            )
            search.build_index(tree)
            search.close()

        build()
        with Ish(root, settings=settings) as ish:
            assert "tree_d" in {m.chunk.symbol for m in ish.search("tree", 10)}
            with Ish(tree, settings=settings) as other:
                other.forget()
            (tree / "mod.py").write_text("def tree_e():\n    pass\n")
            build()
            found = {m.chunk.symbol for m in ish.search("tree", 10)}
            assert str(tree.resolve()) in str(ish.status()["indexes"])
        assert "tree_e" in found


class TestATreeNamedWithADotIsRead:
    """A session reads the new index of a tree whose name starts with a dot."""

    def test_the_search_reads_the_new_index(self, parent) -> None:
        root, settings = parent
        tree = root / ".dot"
        tree.mkdir()
        (tree / "mod.py").write_text("def tree_dot():\n    pass\n")
        with Ish(root, settings=settings) as ish:
            assert "tree_dot" not in {m.chunk.symbol for m in ish.search("tree", 10)}
            search = bootstrap.build_search(
                replace(settings, federate=False), tree, create=True
            )
            search.build_index(tree)
            search.close()
            found = {m.chunk.symbol for m in ish.search("tree", 10)}
        assert "tree_dot" in found

"""Count how often the session lists the stored indexes.

Each listing of the catalog reads every index file, and a root of many
indexes pays for each. A decision lists the catalog once. A search and
a status call several decisions, and each counts here, so a new
listing fails a test.
"""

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
        # stored(), keepers(), build_search(), build_stores(), and _indexes().
        ("parent", "status", 5),
        ("tree", "status", 4),
        ("below", "status", 5),
        # stored(), keepers(), build_search(), and build_stores().
        ("parent", "search", 4),
        ("tree", "search", 3),
        ("below", "search", 4),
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

"""Verify how old ish says an index is, over real stores and with no server."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from ish import bootstrap
from ish.interfaces.cli.main import main
from ish.interfaces.mcp.server import IshTools
from ish.interfaces.python.api import Ish
from ish.settings import Settings
from tests.paused_refresh import EMBEDDING, PausedRefresh, StubEmbedder

HOUR = 3600


@pytest.fixture(autouse=True)
def stub(monkeypatch) -> None:
    monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: StubEmbedder())


@pytest.fixture()
def tree(tmp_path) -> Path:
    """An indexed tree with a folder."""
    root = tmp_path / "proj"
    (root / "sub").mkdir(parents=True)
    (root / "first.py").write_text("def first():\n    return 1\n")
    (root / "sub" / "second.py").write_text("def second():\n    return 2\n")
    with Ish(root) as ish:
        assert ish.index() == 2
    return root


def index_of(tree: Path) -> Path:
    return bootstrap.catalog(Settings()).path_for(tree)


def mark_of(tree: Path) -> Path:
    index = index_of(tree)
    return index.with_name(f"{index.name}.checked")


def age(tree: Path, seconds: int) -> str:
    """Make the last check of the index of *tree* older, and return its new text."""
    older = str(int(mark_of(tree).read_text()) - seconds)
    mark_of(tree).write_text(older)
    return older


def shown(path: Path, **options) -> str:
    """Return what ``index_status`` says of *path*, as a new server gives it."""
    tools = IshTools(Settings(**options), path)
    try:
        return tools.index_status({"path": str(path)})
    finally:
        tools.close()


class TestAPassWithNoChange:
    def test_it_moves_the_time_and_nothing_in_the_index(self, tree) -> None:
        older = age(tree, HOUR)
        reader = sqlite3.connect(index_of(tree))
        try:

            def state() -> list[tuple]:
                rows = reader.execute("SELECT * FROM meta ORDER BY key").fetchall()
                assert "generation" in dict(rows)
                return [*reader.execute("PRAGMA data_version"), *rows]

            before = state()
            with Ish(tree) as ish:
                assert ish.index() == 2
            assert state() == before
        finally:
            reader.close()
        assert int(mark_of(tree).read_text()) >= int(older) + HOUR

    def test_a_refresh_of_a_folder_counts_and_a_search_does_not(self, tree) -> None:
        older = age(tree, HOUR)
        with Ish(tree / "sub") as ish:
            assert ish.search("second")
        assert mark_of(tree).read_text() == older
        with Ish(tree) as ish:
            assert ish.search("second")
        assert mark_of(tree).read_text() == older
        with Ish(tree / "sub") as ish:
            ish.refresh()
        assert mark_of(tree).read_text() != older

    def test_a_run_that_somebody_kills_does_not_count(self, tree) -> None:
        older = age(tree, HOUR)
        (tree / "third.py").write_text("def third():\n    return 3\n")
        paused = PausedRefresh(tree, EMBEDDING)
        try:
            # The daemon passes by the index that the other run holds.
            with Ish(tree) as ish:
                ish.refresh()
                assert ish.refresh_waits
        finally:
            paused.kill()
        assert mark_of(tree).read_text() == older


class TestWhatAPersonSees:
    def test_the_status_says_how_long_ago(self, tree) -> None:
        age(tree, 3 * HOUR)
        assert "\n  checked  : 3 h ago\n" in shown(tree)
        # A folder reads the index of the tree above it.
        assert "\n  checked  : 3 h ago\n" in shown(tree / "sub")

    def test_an_index_with_no_time_is_never_called_fresh(self, tree) -> None:
        """An ish that records no time made it. Nobody knows when it was checked."""
        mark_of(tree).unlink()
        assert "\n  checked  : not on record\n" in shown(tree)

    def test_a_search_of_a_parent_says_it(self, tree, caplog, capsys) -> None:
        age(tree, 3 * HOUR)
        assert main(["first", str(tree.parent)]) == 0
        assert f"The index of {tree} was checked 3 h ago." in caplog.text
        assert "first.py" in capsys.readouterr().out
        caplog.clear()
        mark_of(tree).unlink()
        assert main(["first", str(tree.parent)]) == 0
        assert f"The index of {tree} can be incomplete." in caplog.text

    def test_an_index_of_a_newer_ish_does_not_count(self, tree) -> None:
        """No search reads it, so the status gives the age of the first index."""
        other = tree.parent / "other"
        other.mkdir()
        (other / "third.py").write_text("def third():\n    return 3\n")
        with Ish(other) as ish:
            assert ish.index() == 1
        age(other, 3 * HOUR)
        assert "\n  checked  : 3 h ago\n" in shown(tree.parent)
        with closing(sqlite3.connect(index_of(other))) as db, db:
            db.execute("UPDATE meta SET value = '999' WHERE key = 'schema_version'")
        with Ish(tree.parent) as ish:
            assert list(ish.checks()) == [tree]
        assert "\n  checked  : 3 h ago\n" not in shown(tree.parent)
        with Ish(other) as ish:
            assert ish.checks() == {}

    def test_only_a_search_that_federates_counts_the_indexes_below(self, tree) -> None:
        with Ish(tree.parent) as ish:
            assert list(ish.checks()) == [tree]
        with Ish(tree.parent, settings=Settings(federate=False)) as ish:
            assert ish.checks() == {}

    def test_a_tree_with_no_index_has_no_line(self, tmp_path) -> None:
        bare = tmp_path / "bare"
        bare.mkdir()
        assert "  checked  :" not in shown(bare)
        with Ish(bare) as ish:
            assert ish.checks() == {}

    def test_an_index_in_memory_has_no_line(self, tree) -> None:
        assert "  checked  :" not in shown(tree, no_cache=True)

    def test_a_forget_removes_the_time_and_not_the_lock(self, tree) -> None:
        index = index_of(tree)
        with Ish(tree) as ish:
            (removed,) = ish.forget().values()
        assert mark_of(tree) in removed
        assert not mark_of(tree).exists()
        assert index.with_name(f"{index.name}.lock").exists()

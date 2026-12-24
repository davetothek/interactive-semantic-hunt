"""Test who may read the files of an index: the user alone.

An index names every file and every symbol of a tree, and its vectors
stand for the text.
"""

import logging
import os
import shutil
import stat
from collections.abc import Iterator
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters.vector_store.sqlite import (
    FORMAT_1_SUFFIX,
    MATRIX_SUFFIX,
    SqliteVectorStore,
)
from ish.adapters.vector_store.sqlite import store as store_module
from ish.application.ranking import rank
from ish.domain.chunk import Chunk
from ish.domain.stamp import FileStamp
from tests.unit.interfaces.tree_world import make_world

pytestmark = pytest.mark.skipif(os.name != "posix", reason="No mode bits on Windows.")

CHUNK = Chunk(
    path=Path("a.py"),
    text="",
    kind="function",
    language="python",
    symbol="f",
    start_line=1,
    end_line=2,
)
STAMP = FileStamp(mtime_ns=1, size=1)


@pytest.fixture(autouse=True)
def wide_umask() -> Iterator[None]:
    """Create each file as a user does whose umask hides nothing."""
    before = os.umask(0)
    yield
    os.umask(before)


def opened(folder: Path) -> SqliteVectorStore:
    return SqliteVectorStore(
        folder / "tree.db", model_id="m", shared=folder / "vectors.db", ranker=rank
    )


def fill(store: SqliteVectorStore) -> None:
    store.add_vectors({"h1": [1.0, 0.0]})
    store.set_file(Path("a.py"), STAMP, [(CHUNK, "h1")])


def modes(folder: Path) -> dict[str, int]:
    return {p.name: stat.S_IMODE(p.stat().st_mode) for p in folder.iterdir()}


def widened(folder: Path) -> None:
    """Leave an index in *folder* that everyone can read."""
    store = opened(folder)
    fill(store)
    store.close()
    for path in folder.iterdir():
        path.chmod(0o644)


class TestANewIndexIsForTheUserAlone:
    def test_each_file_and_the_directory(self, tmp_path: Path, monkeypatch) -> None:
        # The store writes no matrix file soon after a write of its own.
        monkeypatch.setattr(store_module, "SETTLE_SECONDS", 0)
        folder = tmp_path / "indexes"
        store = opened(folder)
        fill(store)
        store.search([1.0, 0.0], limit=1)
        found = modes(folder)
        store.close()
        names = {
            f"{name}{suffix}"
            for name in ("tree.db", "vectors.db")
            for suffix in ("", "-wal", "-shm")
        }
        assert set(found) == {*names, f"tree.db{MATRIX_SUFFIX}"}
        assert set(found.values()) == {0o600}
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700

    def test_the_directory_of_a_tree_on_a_server(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """A refresh makes the root of the tree before the store opens."""
        world = make_world(tmp_path, monkeypatch)
        indexes = bootstrap.index_dir(world.settings)
        shutil.rmtree(indexes)
        bootstrap.refresh_indexes(world.settings, world.root, create=True)
        assert stat.S_IMODE(indexes.stat().st_mode) == 0o700

    def test_a_part_that_a_stopped_process_left_gives_no_mode(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setattr(store_module, "SETTLE_SECONDS", 0)
        matrix = tmp_path / f"tree.db{MATRIX_SUFFIX}"
        part = matrix.with_name(f"{matrix.name}.{os.getpid()}.partial")
        part.touch()
        store = opened(tmp_path)
        fill(store)
        store.search([1.0, 0.0], limit=1)
        store.close()
        assert modes(tmp_path)[matrix.name] == 0o600

    def test_a_directory_that_is_there_keeps_its_mode(self, tmp_path: Path) -> None:
        """A cache_dir of the user can hold more than the indexes of ish."""
        tmp_path.chmod(0o755)
        opened(tmp_path).close()
        assert stat.S_IMODE(tmp_path.stat().st_mode) == 0o755


class TestAnIndexThatOthersCanRead:
    def test_opening_it_changes_nothing(self, tmp_path: Path) -> None:
        widened(tmp_path)
        store = opened(tmp_path)
        store.search([1.0, 0.0], limit=1)
        found = modes(tmp_path)
        store.close()
        assert found["tree.db"] == found["vectors.db"] == 0o644

    def test_the_first_write_takes_it_back(self, tmp_path: Path) -> None:
        widened(tmp_path)
        store = opened(tmp_path)
        store.add_vectors({"h2": [0.0, 1.0]})
        found = modes(tmp_path)
        store.close()
        assert len(found) == 7
        assert set(found.values()) == {0o600}

    def test_the_first_write_takes_back_the_file_of_format_1(
        self, tmp_path: Path
    ) -> None:
        """An older release leaves its own matrix file beside the index."""
        widened(tmp_path)
        old = tmp_path / f"tree.db{FORMAT_1_SUFFIX}"
        old.write_bytes(b"")
        old.chmod(0o644)
        store = opened(tmp_path)
        store.add_vectors({"h2": [0.0, 1.0]})
        found = modes(tmp_path)
        store.close()
        assert found[old.name] == 0o600

    def test_a_store_sets_the_modes_once(self, tmp_path: Path, monkeypatch) -> None:
        asked: list[Path] = []
        chmod = Path.chmod
        widened(tmp_path)

        def counted(path: Path, mode: int) -> None:
            asked.append(path)
            chmod(path, mode)

        monkeypatch.setattr(Path, "chmod", counted)
        store = opened(tmp_path)
        fill(store)
        store.close()
        assert len(asked) == len(set(asked)) == 7

    def test_a_file_of_another_user_stops_no_write(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        def refuse(path: Path, mode: int) -> None:
            raise PermissionError("not the owner")

        widened(tmp_path)
        monkeypatch.setattr(Path, "chmod", refuse)
        store = opened(tmp_path)
        with caplog.at_level(logging.DEBUG, logger="ish"):
            fill(store)
        assert store.missing_vectors(["h1"]) == set()
        store.close()
        assert "Cannot set the mode of" in caplog.text


class TestASystemWithNoModeBits:
    def test_the_store_sets_no_mode(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setattr(store_module, "MODE_BITS", False)
        folder = tmp_path / "indexes"
        store = opened(folder)
        fill(store)
        found = modes(folder)
        store.close()
        assert found["tree.db"] == found["vectors.db"] == 0o644
        assert stat.S_IMODE(folder.stat().st_mode) == 0o777

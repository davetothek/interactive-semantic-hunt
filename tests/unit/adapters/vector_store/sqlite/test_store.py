"""Test the SQLite vector store adapter."""

import contextlib
import math
import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

from ish.adapters.vector_store.sqlite import SCHEMA_VERSION, SqliteVectorStore
from ish.adapters.vector_store.sqlite._queries import _fts_query
from ish.application.ports.vector_store import STALE, StoreBusy
from ish.application.ranking import rank
from ish.domain.chunk import Chunk
from ish.domain.stamp import FileStamp

STAMP = FileStamp(mtime_ns=1, size=1)


def make_chunk(name: str, path: str = "a.py", line: int = 1) -> Chunk:
    return Chunk(
        path=Path(path),
        text=f"def {name}(): pass",
        kind="function",
        language="python",
        symbol=name,
        start_line=line,
        end_line=line + 1,
    )


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "index" / "test.db"


@pytest.fixture()
def store(db_path: Path):
    store = SqliteVectorStore(db_path, model_id="model-a", ranker=rank)
    yield store
    store.close()


class TestPersistence:
    """Verify that a later process sees the earlier one's work."""

    def test_creates_the_parent_directory(self, db_path: Path) -> None:
        SqliteVectorStore(db_path, model_id="m", ranker=rank).close()
        assert db_path.exists()

    def test_survives_reopening(self, db_path: Path) -> None:
        first = SqliteVectorStore(db_path, model_id="model-a", ranker=rank)
        first.add_vectors({"h1": [1.0, 0.0]})
        first.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h1")])
        first.close()

        second = SqliteVectorStore(db_path, model_id="model-a", ranker=rank)
        try:
            assert second.file_stamps() == {str(Path("a.py")): STAMP}
            assert [c.symbol for c in second.chunks()] == ["f"]
            assert second.missing_vectors(["h1"]) == set()
        finally:
            second.close()

    def test_context_manager_closes(self, db_path: Path) -> None:
        with SqliteVectorStore(db_path, model_id="m", ranker=rank) as store:
            store.add_vectors({"h": [1.0]})
        with pytest.raises(sqlite3.ProgrammingError):
            store.file_stamps()


class TestModelIsolation:
    """Verify that one model never reads another model's vectors."""

    def test_other_model_vectors_are_missing(self, db_path: Path) -> None:
        a = SqliteVectorStore(db_path, model_id="model-a", ranker=rank)
        a.add_vectors({"h1": [1.0, 0.0]})
        a.close()

        b = SqliteVectorStore(db_path, model_id="model-b", ranker=rank)
        try:
            assert b.missing_vectors(["h1"]) == {"h1"}
        finally:
            b.close()

    def test_a_file_of_another_model_has_no_vector(self, db_path: Path) -> None:
        """Name a file for one chunk or one window that lacks a vector."""
        files = {"whole.py": "h1", "chunk.py": "h2", "window.py": "h3"}
        with SqliteVectorStore(db_path, model_id="model-a", ranker=rank) as a:
            a.add_vectors({h: [1.0, 0.0] for h in ("h1", "h2", "h3", "w1", "w3")})
            for name, digest in files.items():
                chunks = [(make_chunk("f"), "h1"), (make_chunk("g"), digest)]
                windows = {"h1": ["w1"], "h3": ["w3"]}
                a.set_file(Path(name), STAMP, chunks, windows)
            assert a.paths_without_vectors() == set()

        with SqliteVectorStore(db_path, model_id="model-b", ranker=rank) as b:
            assert b.paths_without_vectors() == set(files)
            b.add_vectors({h: [0.0, 1.0] for h in ("h1", "h3", "w1")})
            assert b.paths_without_vectors() == {"chunk.py", "window.py"}

    def test_switching_back_reuses_the_original(self, db_path: Path) -> None:
        a = SqliteVectorStore(db_path, model_id="model-a", ranker=rank)
        a.add_vectors({"h1": [1.0, 0.0]})
        a.close()

        b = SqliteVectorStore(db_path, model_id="model-b", ranker=rank)
        b.add_vectors({"h1": [0.0, 1.0]})
        b.close()

        again = SqliteVectorStore(db_path, model_id="model-a", ranker=rank)
        try:
            assert again.missing_vectors(["h1"]) == set()
        finally:
            again.close()

    def test_search_ignores_the_other_model(self, db_path: Path) -> None:
        a = SqliteVectorStore(db_path, model_id="model-a", ranker=rank)
        a.add_vectors({"h1": [1.0, 0.0]})
        a.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h1")])
        a.close()

        b = SqliteVectorStore(db_path, model_id="model-b", ranker=rank)
        try:
            assert b.search([1.0, 0.0]) == []
        finally:
            b.close()


class TestSearch:
    """Verify ranking and the normalization the store applies on write."""

    def test_ranks_by_similarity(self, store: SqliteVectorStore) -> None:
        store.add_vectors({"near": [1.0, 0.0], "far": [0.0, 1.0]})
        store.set_file(
            Path("a.py"),
            STAMP,
            [(make_chunk("near"), "near"), (make_chunk("far", line=3), "far")],
        )
        results = store.search([1.0, 0.0], limit=2)
        assert [c.symbol for c, _ in results] == ["near", "far"]

    def test_score_matches_cosine(self, store: SqliteVectorStore) -> None:
        """Storing at unit length must not change the reported score."""
        store.add_vectors({"h": [3.0, 4.0]})
        store.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h")])

        ((_chunk, score),) = store.search([1.0, 0.0], limit=1)
        assert score == pytest.approx(3.0 / 5.0, abs=1e-6)

    def test_magnitude_does_not_change_ranking(self, store: SqliteVectorStore) -> None:
        store.add_vectors({"big": [100.0, 0.0], "small": [0.1, 0.05]})
        store.set_file(
            Path("a.py"),
            STAMP,
            [(make_chunk("big"), "big"), (make_chunk("small", line=3), "small")],
        )
        results = store.search([1.0, 0.0], limit=2)
        assert [c.symbol for c, _ in results] == ["big", "small"]

    def test_zero_query_returns_nothing(self, store: SqliteVectorStore) -> None:
        store.add_vectors({"h": [1.0, 0.0]})
        store.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h")])
        assert store.search([0.0, 0.0]) == []

    def test_zero_vector_is_stored_safely(self, store: SqliteVectorStore) -> None:
        store.add_vectors({"h": [0.0, 0.0]})
        store.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h")])
        ((_chunk, score),) = store.search([1.0, 0.0], limit=1)
        assert score == 0.0

    def test_dimension_mismatch_is_reported(self, store: SqliteVectorStore) -> None:
        store.add_vectors({"h": [1.0, 0.0, 0.0]})
        store.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h")])
        with pytest.raises(ValueError, match="Re-index"):
            store.search([1.0, 0.0])

    def test_empty_store_returns_nothing(self, store: SqliteVectorStore) -> None:
        assert store.search([1.0, 0.0]) == []

    def test_location_round_trips(self, store: SqliteVectorStore) -> None:
        """Everything but the source comes back."""
        original = make_chunk("f")
        store.add_vectors({"h": [1.0, 0.0]})
        store.set_file(Path("a.py"), STAMP, [(original, "h")])

        ((restored, _score),) = store.search([1.0, 0.0], limit=1)
        assert restored.path == original.path
        assert restored.symbol == original.symbol
        assert restored.kind == original.kind
        assert restored.language == original.language
        assert restored.start_line == original.start_line
        assert restored.end_line == original.end_line

    def test_the_source_is_not_stored(self, store: SqliteVectorStore) -> None:
        """An index must hold no readable copy of the code it indexed."""
        secret = make_chunk("f")
        store.add_vectors({"h": [1.0, 0.0]})
        store.set_file(Path("a.py"), STAMP, [(secret, "h")])

        ((restored, _score),) = store.search([1.0, 0.0], limit=1)
        assert restored.text == ""

        raw = Path(store._path).read_bytes()
        assert secret.text.encode() not in raw

    def test_null_symbol_round_trips(self, store: SqliteVectorStore) -> None:
        anonymous = Chunk(
            path=Path("a.py"),
            text="x = 1",
            kind="module",
            language="python",
            symbol=None,
            start_line=1,
            end_line=1,
        )
        store.add_vectors({"h": [1.0, 0.0]})
        store.set_file(Path("a.py"), STAMP, [(anonymous, "h")])
        assert store.chunks()[0].symbol is None


class TestChunkingStamp:
    """Verify the stamp survives reopening and starts empty."""

    def test_starts_empty(self, store: SqliteVectorStore) -> None:
        assert store.chunking() == ""

    def test_a_stamp_that_another_run_replaced_stays(self, store) -> None:
        store.set_chunking("1")
        store.set_chunking("2", expected="1")
        assert store.chunking() == "2"
        store.set_chunking("3", expected="1")
        assert store.chunking() == "2"

    def test_an_empty_expected_stamp_stands_for_a_store_with_none(self, store) -> None:
        store.set_chunking("1", expected="")
        assert store.chunking() == "1"
        store.set_chunking("2", expected="")
        assert store.chunking() == "1"
        store.set_chunking("")
        store.set_chunking("2", expected="")
        assert store.chunking() == "2"

    def test_a_stamp_that_another_process_writes_just_before_stays(
        self, store, db_path: Path
    ) -> None:
        """A check in a step of its own passed, and the write then replaced it."""
        store.set_chunking("1")
        wrote: list[str] = []

        def other_first(statement: str) -> None:
            if wrote or not statement.startswith(("INSERT", "UPDATE")):
                return
            wrote.append(statement)
            with contextlib.closing(sqlite3.connect(db_path, timeout=0)) as other:
                other.execute("UPDATE meta SET value = 'x' WHERE key = 'chunking'")
                other.commit()

        store._db.set_trace_callback(other_first)
        store.set_chunking("2", expected="1")
        store._db.set_trace_callback(None)
        assert wrote
        assert store.chunking() == "x"

    def test_round_trips_and_survives_reopening(self, db_path: Path) -> None:
        store = SqliteVectorStore(db_path, model_id="m", ranker=rank)
        store.set_chunking("1:8000:1000")
        store.set_chunking("2:8000:1000")
        store.close()
        again = SqliteVectorStore(db_path, model_id="m", ranker=rank)
        try:
            assert again.chunking() == "2:8000:1000"
        finally:
            again.close()


class TestIndexedPaths:
    """Verify a file read and found empty is still reported as read."""

    def test_a_file_with_no_chunks_is_listed(self, store: SqliteVectorStore) -> None:
        store.add_vectors({"h": [1.0, 0.0]})
        store.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h")])
        store.set_file(Path("empty.adoc"), STAMP, [])
        assert store.indexed_paths() == [Path("a.py"), Path("empty.adoc")]
        assert {c.path for c in store.chunks()} == {Path("a.py")}

    def test_an_empty_store_lists_nothing(self, store: SqliteVectorStore) -> None:
        assert store.indexed_paths() == []
        assert store.chunk_paths() == []

    def test_only_a_file_with_chunks_holds_chunks(
        self, store: SqliteVectorStore
    ) -> None:
        """A file that parsed to no chunk was given whole to a client."""
        store.add_vectors({"h": [1.0, 0.0], "i": [0.0, 1.0]})
        two = [(make_chunk("f"), "h"), (make_chunk("g"), "i")]
        store.set_file(Path("a.py"), STAMP, two)
        store.set_file(Path("broken.py"), STAMP, [])
        assert store.chunk_paths() == [Path("a.py")]


class TestMaintenance:
    """Verify replacement, removal, and vector pruning."""

    def test_set_file_replaces_chunks(self, store: SqliteVectorStore) -> None:
        store.set_file(Path("a.py"), STAMP, [(make_chunk("old"), "h1")])
        store.set_file(Path("a.py"), STAMP, [(make_chunk("new"), "h2")])
        assert [c.symbol for c in store.chunks()] == ["new"]

    def test_remove_files_cascades_to_chunks(self, store: SqliteVectorStore) -> None:
        store.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h1")])
        store.remove_files([Path("a.py")])
        assert store.file_stamps() == {}
        assert store.chunks() == []

    def test_remove_nothing_is_safe(self, store: SqliteVectorStore) -> None:
        store.remove_files([])

    def test_add_nothing_is_safe(self, store: SqliteVectorStore) -> None:
        store.add_vectors({})

    def test_remove_keeps_vectors_for_reuse(self, store: SqliteVectorStore) -> None:
        """Restoring a deleted file must not cost an embedding."""
        store.add_vectors({"h1": [1.0, 0.0]})
        store.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h1")])
        store.remove_files([Path("a.py")])
        assert store.missing_vectors(["h1"]) == set()

    def test_clear_drops_files_but_keeps_vectors(
        self, store: SqliteVectorStore
    ) -> None:
        store.add_vectors({"h1": [1.0, 0.0]})
        store.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h1")])
        store.clear()
        assert store.file_stamps() == {}
        assert store.chunks() == []
        assert store.missing_vectors(["h1"]) == set()

    def test_prune_removes_unreferenced_vectors(self, store: SqliteVectorStore) -> None:
        store.add_vectors({"kept": [1.0, 0.0], "orphan": [0.0, 1.0]})
        store.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "kept")])

        assert store.prune_vectors() == 1
        assert store.missing_vectors(["orphan"]) == {"orphan"}
        assert store.missing_vectors(["kept"]) == set()

    def test_missing_vectors_batches_large_input(
        self, store: SqliteVectorStore
    ) -> None:
        """Stay inside the SQLite variable limit for a big index."""
        hashes = [f"h{i}" for i in range(1200)]
        store.add_vectors({h: [1.0, 0.0] for h in hashes[:600]})
        assert store.missing_vectors(hashes) == set(hashes[600:])


class TestSchemaVersion:
    """Verify that an index from an older build is rebuilt, not misread."""

    def test_stale_schema_is_rebuilt(self, db_path: Path) -> None:
        store = SqliteVectorStore(db_path, model_id="m", ranker=rank)
        store.add_vectors({"h": [1.0, 0.0]})
        store.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h")])
        store.close()

        # A build that old recorded no version of its vectors.
        db = sqlite3.connect(db_path)
        db.execute("UPDATE meta SET value='0' WHERE key='schema_version'")
        db.execute("DELETE FROM meta WHERE key='vectors_version'")
        db.commit()
        db.close()

        rebuilt = SqliteVectorStore(db_path, model_id="m", ranker=rank)
        try:
            assert rebuilt.file_stamps() == {}
            assert rebuilt.missing_vectors(["h"]) == {"h"}
        finally:
            rebuilt.close()

    def test_current_schema_is_kept(self, db_path: Path) -> None:
        store = SqliteVectorStore(db_path, model_id="m", ranker=rank)
        store.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h")])
        store.close()

        again = SqliteVectorStore(db_path, model_id="m", ranker=rank)
        try:
            assert again.file_stamps() == {str(Path("a.py")): STAMP}
        finally:
            again.close()

    def test_version_is_recorded(self, db_path: Path) -> None:
        SqliteVectorStore(db_path, model_id="m", ranker=rank).close()
        db = sqlite3.connect(db_path)
        row = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        db.close()
        assert row[0] == SCHEMA_VERSION


class TestASchemaChangeKeepsTheVectors:
    """Verify a new schema builds the rows again and keeps every vector.

    A schema change dropped the vectors of an index with no shared
    store. A tree on a server holds its vectors in its index, so an
    upgrade embedded the whole tree again, hours on a server with no
    GPU, while search found only what the run had reached.
    """

    def _old(self, db_path: Path, shared: Path | None = None, **edits: str) -> None:
        store = SqliteVectorStore(db_path, model_id="m", shared=shared, ranker=rank)
        store.add_vectors({"h": [1.0, 0.0]})
        store.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h")])
        store.close()
        db = sqlite3.connect(db_path)
        for statement in edits.values():
            db.execute(statement)
        db.commit()
        db.close()

    def _reopened(self, db_path, monkeypatch, shared=None, vectors="1"):
        from ish.adapters.vector_store.sqlite import _schema
        from ish.adapters.vector_store.sqlite import store as module

        for one in (_schema, module):
            monkeypatch.setattr(one, "SCHEMA_VERSION", "6")
            monkeypatch.setattr(one, "VECTORS_VERSION", vectors)
        return SqliteVectorStore(db_path, model_id="m", shared=shared, ranker=rank)

    def _meta(self, db_path: Path, key: str) -> str | None:
        db = sqlite3.connect(db_path)
        row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        db.close()
        return None if row is None else row[0]

    def test_a_new_schema_keeps_the_vectors(self, db_path, monkeypatch) -> None:
        self._old(db_path)
        rebuilt = self._reopened(db_path, monkeypatch)
        try:
            assert rebuilt.file_stamps() == {}
            assert rebuilt.missing_vectors(["h"]) == set()
        finally:
            rebuilt.close()
        assert self._meta(db_path, "schema_version") == "6"
        assert self._meta(db_path, "vectors_version") == "1"

    def test_an_index_of_schema_5_that_names_no_version_keeps_them(
        self, db_path, monkeypatch
    ) -> None:
        self._old(db_path, unnamed="DELETE FROM meta WHERE key='vectors_version'")
        rebuilt = self._reopened(db_path, monkeypatch)
        try:
            assert rebuilt.missing_vectors(["h"]) == set()
        finally:
            rebuilt.close()

    def test_vectors_of_another_version_are_dropped(self, db_path, monkeypatch) -> None:
        self._old(db_path)
        rebuilt = self._reopened(db_path, monkeypatch, vectors="2")
        try:
            assert rebuilt.missing_vectors(["h"]) == {"h"}
        finally:
            rebuilt.close()

    def test_a_table_the_copy_cannot_read_is_embedded_again(
        self, db_path, monkeypatch, caplog
    ) -> None:
        self._old(db_path, renamed="ALTER TABLE vectors RENAME COLUMN dim TO width")
        rebuilt = self._reopened(db_path, monkeypatch)
        try:
            assert rebuilt.missing_vectors(["h"]) == {"h"}
        finally:
            rebuilt.close()
        assert "Cannot keep the vectors" in caplog.text
        db = sqlite3.connect(db_path)
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master")}
        db.close()
        assert "kept_vectors" not in tables

    def test_a_shared_store_keeps_its_vectors(
        self, db_path, tmp_path, monkeypatch
    ) -> None:
        shared = tmp_path / "shared.db"
        self._old(db_path, shared)
        rebuilt = self._reopened(db_path, monkeypatch, shared)
        try:
            assert rebuilt.file_stamps() == {}
            assert rebuilt.missing_vectors(["h"]) == set()
        finally:
            rebuilt.close()

    def test_the_generation_counts_on(self, db_path, monkeypatch) -> None:
        """A matrix file of the old index must not match the new one."""
        self._old(db_path)
        before = int(self._meta(db_path, "generation") or 0)
        self._reopened(db_path, monkeypatch).close()
        assert int(self._meta(db_path, "generation") or 0) == before + 1


class TestAFileKeepsTheVersionItsServerReadsItBy:
    """Verify the index keeps the name a server reads a version of a file by.

    A reader of a tree on a server reads each file at the version the
    index holds. A git blob id has 160 bits, more than the two integers
    of a stamp hold.
    """

    BLOB = "0123456789abcdef0123456789abcdef01234567"

    def test_a_version_comes_back(self, db_path: Path) -> None:
        stamp = FileStamp(1, 2, self.BLOB)
        with SqliteVectorStore(db_path, model_id="m", ranker=rank) as store:
            store.set_file(Path("/t/a.py"), stamp, [])
            store.set_file(Path("/t/b.py"), STAMP, [])
            assert store.file_stamps()[str(Path("/t/a.py"))] == stamp
            assert store.file_stamps()[str(Path("/t/b.py"))] == STAMP
        assert SqliteVectorStore.read_stamp(db_path, Path("/t/a.py")) == stamp
        assert SqliteVectorStore.read_stamp(db_path, Path("/t/b.py")) == STAMP
        assert SqliteVectorStore.read_stamp(db_path, Path("/t/c.py")) is None

    def test_an_index_made_before_the_column_gets_it(self, db_path: Path) -> None:
        with SqliteVectorStore(db_path, model_id="m", ranker=rank) as store:
            store.set_file(Path("/t/a.py"), STAMP, [])
        db = sqlite3.connect(db_path)
        db.execute("ALTER TABLE files DROP COLUMN version")
        db.commit()
        db.close()
        assert SqliteVectorStore.read_stamp(db_path, Path("/t/a.py")) == STAMP

        with SqliteVectorStore(db_path, model_id="m", ranker=rank) as store:
            assert store.file_stamps() == {str(Path("/t/a.py")): STAMP}
            store.set_file(Path("/t/a.py"), FileStamp(1, 2, self.BLOB), [])
            assert store.file_stamps()[str(Path("/t/a.py"))].version == self.BLOB

    def test_every_stamp_is_read_at_once(self, db_path: Path) -> None:
        """A grep read the index once for each file of a source on a server."""
        one = FileStamp(1, 2, self.BLOB)
        with SqliteVectorStore(db_path, model_id="m", ranker=rank) as store:
            store.set_file(Path("/t/a.py"), one, [])
            store.set_file(Path("/t/b.py"), STALE, [])
            store.set_file(Path("/t/c.py"), STAMP, [])
        assert SqliteVectorStore.read_stamps(db_path) == {
            Path("/t/a.py"): one.unmarked(),
            Path("/t/c.py"): STAMP,
        }

    def test_a_stamp_is_read_as_the_server_gave_it(self, db_path: Path) -> None:
        """A server knows no version with a mark, so each such file did not read."""
        given = FileStamp(1, 2, self.BLOB)
        with SqliteVectorStore(db_path, model_id="m", ranker=rank) as store:
            store.set_file(Path("/t/a.adoc"), given.marked("places"), [])
        assert SqliteVectorStore.read_stamps(db_path) == {Path("/t/a.adoc"): given}

    def test_an_index_that_cannot_be_read_gives_no_stamps(self, tmp_path: Path) -> None:
        assert SqliteVectorStore.read_stamps(tmp_path / "no.db") == {}
        (tmp_path / "junk.db").write_bytes(b"not a database" * 100)
        assert SqliteVectorStore.read_stamps(tmp_path / "junk.db") == {}

    def test_no_index_holds_no_stamp(self, tmp_path: Path) -> None:
        assert SqliteVectorStore.read_stamp(tmp_path / "no.db", Path("a")) is None
        (tmp_path / "dir.db").mkdir()
        assert SqliteVectorStore.read_stamp(tmp_path / "dir.db", Path("a")) is None
        (tmp_path / "junk.db").write_bytes(b"not a database" * 100)
        assert SqliteVectorStore.read_stamp(tmp_path / "junk.db", Path("a")) is None


class TestOpeningWritesNothing:
    """Verify that opening an unchanged index leaves it alone.

    A search, a status report, and a refresh of an unchanged tree all
    open the index. A write there takes the write lock, so it queues
    behind any run that is indexing, and it moves the data version,
    which costs every other process the scored matrix it holds.
    """

    def test_reopening_with_the_same_root_writes_nothing(
        self, db_path: Path, tmp_path: Path
    ) -> None:
        root = tmp_path / "tree"
        SqliteVectorStore(db_path, model_id="m", root=root, ranker=rank).close()

        # One connection, because the data version only moves for a
        # connection that did not make the change itself.
        watcher = sqlite3.connect(db_path)
        try:
            before = watcher.execute("PRAGMA data_version").fetchone()[0]
            for _ in range(3):
                SqliteVectorStore(db_path, model_id="m", root=root, ranker=rank).close()
            after = watcher.execute("PRAGMA data_version").fetchone()[0]
        finally:
            watcher.close()

        assert after == before

    def test_a_different_root_is_recorded(self, db_path: Path, tmp_path: Path) -> None:
        SqliteVectorStore(
            db_path, model_id="m", root=tmp_path / "one", ranker=rank
        ).close()
        SqliteVectorStore(
            db_path, model_id="m", root=tmp_path / "two", ranker=rank
        ).close()

        assert SqliteVectorStore.read_root(db_path) == tmp_path / "two"

    def test_the_root_is_recorded_on_a_new_index(
        self, db_path: Path, tmp_path: Path
    ) -> None:
        root = tmp_path / "tree"
        SqliteVectorStore(db_path, model_id="m", root=root, ranker=rank).close()

        assert SqliteVectorStore.read_root(db_path) == root


class TestConcurrentReaders:
    """Verify that MCP, nvim, and the CLI can query the same index at once."""

    def test_second_connection_reads_while_first_is_open(self, db_path: Path) -> None:
        writer = SqliteVectorStore(db_path, model_id="m", ranker=rank)
        writer.add_vectors({"h": [1.0, 0.0]})
        writer.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h")])

        reader = SqliteVectorStore(db_path, model_id="m", ranker=rank)
        try:
            assert [c.symbol for c in reader.chunks()] == ["f"]
            assert len(reader.search([1.0, 0.0], limit=1)) == 1
        finally:
            reader.close()
            writer.close()

    def test_journal_mode_is_wal(self, db_path: Path) -> None:
        store = SqliteVectorStore(db_path, model_id="m", ranker=rank)
        try:
            mode = store._db.execute("PRAGMA journal_mode").fetchone()[0]
        finally:
            store.close()
        assert mode.lower() == "wal"


class TestPacking:
    """Verify the float32 encoding preserves direction."""

    def test_round_trip_preserves_unit_direction(self) -> None:
        from ish.adapters.vector_store.sqlite._queries import _unpack
        from ish.adapters.vector_store.sqlite.store import _pack

        values = _unpack(_pack([3.0, 4.0]))
        assert math.isclose(values[0], 0.6, abs_tol=1e-6)
        assert math.isclose(values[1], 0.8, abs_tol=1e-6)


def test_missing_vectors_of_nothing(store: SqliteVectorStore) -> None:
    assert store.missing_vectors([]) == set()


class TestThreadSafety:
    """Verify the store works from a thread other than the one that opened it.

    The TUI indexes on a worker thread and searches on another, so a
    connection bound to its creating thread breaks the whole interface.
    """

    def test_used_from_another_thread(self, store: SqliteVectorStore) -> None:
        import threading

        failures: list[BaseException] = []

        def work() -> None:
            try:
                store.add_vectors({"h": [1.0, 0.0]})
                store.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h")])
                assert store.chunks()
                assert store.search([1.0, 0.0], limit=1)
                assert store.file_stamps()
                assert store.missing_vectors(["h"]) == set()
            except BaseException as exc:  # noqa: BLE001
                failures.append(exc)

        thread = threading.Thread(target=work)
        thread.start()
        thread.join()

        assert not failures, f"store failed off-thread: {failures[0]}"

    def test_concurrent_readers_and_writer(self, store: SqliteVectorStore) -> None:
        """Indexing and searching overlap in the TUI."""
        import threading

        store.add_vectors({f"h{i}": [1.0, 0.0] for i in range(20)})
        errors: list[BaseException] = []
        stop = threading.Event()

        def writer() -> None:
            try:
                for i in range(20):
                    store.set_file(
                        Path(f"f{i}.py"), STAMP, [(make_chunk(f"s{i}"), f"h{i}")]
                    )
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                stop.set()

        def reader() -> None:
            try:
                while not stop.is_set():
                    store.search([1.0, 0.0], limit=3)
                    store.chunks()
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=writer), threading.Thread(target=reader)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

        assert not errors, f"concurrent access failed: {errors[0]}"


class TestHybridSearch:
    """Verify the lexical half and how it fuses with the vector half."""

    def _seed(self, store: SqliteVectorStore) -> None:
        """Store three chunks whose vectors all point away from the query."""
        entries = {
            "prune_vectors": "def prune_vectors(self): delete unreferenced rows",
            "load_config": "def load_config(): read the settings file",
            "cosine_similarity": "def cosine_similarity(a, b): dot over norms",
        }
        store.add_vectors({name: [0.0, 1.0] for name in entries})
        store.set_file(
            Path("a.py"),
            STAMP,
            [
                (
                    Chunk(
                        path=Path("a.py"),
                        text=body,
                        kind="function",
                        language="python",
                        symbol=name,
                        start_line=n,
                        end_line=n,
                    ),
                    name,
                )
                for n, (name, body) in enumerate(entries.items(), 1)
            ],
        )

    def test_identifier_query_finds_its_symbol(self, store: SqliteVectorStore) -> None:
        """Every vector is identical, so only the lexical half can rank."""
        self._seed(store)
        results = store.search([0.0, 1.0], "prune_vectors", limit=1)
        assert results[0][0].symbol == "prune_vectors"

    def test_prose_query_does_not_use_the_lexical_half(
        self, store: SqliteVectorStore
    ) -> None:
        """The gate stays closed, so ordering is the vector ordering."""
        self._seed(store)
        plain = store.search([0.0, 1.0], "", limit=3)
        prose = store.search([0.0, 1.0], "read the settings file", limit=3)
        assert [c.symbol for c, _ in prose] == [c.symbol for c, _ in plain]

    def test_score_stays_the_cosine(self, store: SqliteVectorStore) -> None:
        """A fused rank must not change what the number means."""
        self._seed(store)
        ((_chunk, score),) = store.search([0.0, 1.0], "prune_vectors", limit=1)
        assert score == pytest.approx(1.0, abs=1e-6)

    def test_word_inside_a_name_matches(self, store: SqliteVectorStore) -> None:
        """The split terms column makes part of an identifier findable."""
        self._seed(store)
        found = store._lexical("cosine", limit=5)
        assert any(c.symbol == "cosine_similarity" for c in found)

    def test_punctuation_cannot_break_the_match(self, store: SqliteVectorStore) -> None:
        """FTS5 syntax in a query must not raise."""
        self._seed(store)
        assert store.search([0.0, 1.0], 'prune_vectors AND "((', limit=1)

    def test_lexical_of_nothing(self, store: SqliteVectorStore) -> None:
        assert store._lexical("", limit=5) == []
        assert store._lexical("!!!", limit=5) == []

    def test_lexical_stops_at_the_limit(self, store: SqliteVectorStore) -> None:
        """A page holding more hits than asked for is cut, not returned whole."""
        store.add_vectors({f"h{i}": [0.0, 1.0] for i in range(5)})
        store.set_file(
            Path("a.py"),
            STAMP,
            [(make_chunk(f"alpha_{i}", line=i + 1), f"h{i}") for i in range(5)],
        )
        assert len(store._lexical("alpha", limit=2)) == 2

    def test_removed_file_leaves_the_lexical_index(
        self, store: SqliteVectorStore
    ) -> None:
        """The delete trigger must keep FTS in step with the chunks."""
        self._seed(store)
        store.remove_files([Path("a.py")])
        assert store._lexical("prune_vectors", limit=5) == []

    def test_replaced_file_leaves_no_stale_lexical_rows(
        self, store: SqliteVectorStore
    ) -> None:
        self._seed(store)
        store.add_vectors({"fresh": [0.0, 1.0]})
        store.set_file(
            Path("a.py"),
            STAMP,
            [(make_chunk("fresh_symbol"), "fresh")],
        )
        assert store._lexical("prune_vectors", limit=5) == []
        assert store._lexical("fresh_symbol", limit=5)


class TestARepeatedWordHasABoundedCost:
    """A log that a person pastes repeats one name hundreds of times.

    Each repeat raises the weight of its word and adds to the work of
    ``bm25()``, so a query keeps at most eight of each word.
    """

    def test_a_word_counts_eight_times_at_most(self) -> None:
        assert _fts_query("load_config " * 800) == _fts_query("load_config " * 8)
        assert _fts_query("load_config " * 8).count('"load_config"') == 8

    def test_a_query_within_the_bound_keeps_every_word_in_order(self) -> None:
        """Repeats raise the weight of a word, so the bound drops none of these."""
        words = ["load_config", "Store", "load_config", "KEY"] * 4
        assert _fts_query(" ".join(words)) == " OR ".join(f'"{w}"' for w in words)

    def test_each_word_has_a_count_of_its_own(self) -> None:
        """A word after a long run of another one stays in the query."""
        text = "first_name " + "load_config " * 20 + "last_name load_config"
        kept = ["first_name", *["load_config"] * 8, "last_name"]
        assert _fts_query(text) == " OR ".join(f'"{word}"' for word in kept)

    def test_spellings_that_differ_in_case_are_one_word(self) -> None:
        words = ["MAX_ROWS", "max_rows"] * 4
        assert _fts_query("MAX_ROWS max_rows " * 100) == _fts_query(" ".join(words))

    def test_spellings_that_differ_in_underscores_are_one_word(self) -> None:
        """Each word that stays keeps the text that the person wrote."""
        words = ["max_rows", "_max_rows", "max__rows", "__max_rows_"] * 2
        kept = " OR ".join(f'"{word}"' for word in words)
        assert _fts_query(" ".join(words * 100)) == kept

    def test_names_that_differ_in_more_than_underscores_count_apart(self) -> None:
        """The order of the parts, and where a name divides, are part of it."""
        names = ["max_rows", "rows_max", "maxrows", "max_row_s"]
        words = [name for name in names for _ in range(8)]
        assert _fts_query(" ".join(words)) == " OR ".join(f'"{w}"' for w in words)

    def test_fts5_reads_those_spellings_as_one_word(
        self, store: SqliteVectorStore
    ) -> None:
        """The key of the count must agree with the tokenizer of the table."""
        store.add_vectors({"h": [0.0, 1.0]})
        store.set_file(Path("a.py"), STAMP, [(make_chunk("max_rows"), "h")])
        score = "SELECT bm25(chunks_fts) FROM chunks_fts WHERE chunks_fts MATCH ?"

        def scored(word: str) -> tuple[float] | None:
            return store._db.execute(score, (f'"{word}"',)).fetchone()

        spellings = ("MAX_ROWS", "Max_Rows", "_max_rows", "max__rows", "__max_rows_")
        assert scored("max_rows") is not None
        assert {scored(word) for word in spellings} == {scored("max_rows")}
        assert [scored(word) for word in ("rows_max", "maxrows", "max_row_s")] == [
            None
        ] * 3

    def test_a_word_of_underscores_alone_matches_nothing(
        self, store: SqliteVectorStore
    ) -> None:
        """FTS5 reads no word in it, so it shares no count with a name."""
        store.add_vectors({"h": [0.0, 1.0]})
        store.set_file(Path("a.py"), STAMP, [(make_chunk("max_rows"), "h")])
        assert _fts_query("_ __ " * 100 + "max_rows").endswith(' OR "max_rows"')
        assert store._lexical("_ __ " * 100, limit=5) == []
        assert store._lexical("_ __ " * 100 + "max_rows", limit=5)

    def test_a_long_run_does_not_outrank_many_other_words(
        self, store: SqliteVectorStore
    ) -> None:
        """Twelve words that match weigh more than eight of one, and less than 300.

        Every other name has twelve words too, so its length counts for nothing.
        """
        others = [f"word{n}" for n in range(12)]
        fillers = ["_".join(f"f{n}x{m}" for m in range(12)) for n in range(20)]
        names = ["load_config", "_".join(others), *fillers]
        store.add_vectors({name: [0.0, 1.0] for name in names})
        store.set_file(
            Path("a.py"),
            STAMP,
            [(make_chunk(name, line=n), name) for n, name in enumerate(names, 1)],
        )
        found = store._lexical("load_config " * 300 + " ".join(others), limit=5)
        assert [chunk.symbol for chunk in found] == ["_".join(others), "load_config"]


def test_lexical_degrades_when_the_index_is_unusable(
    store: SqliteVectorStore,
) -> None:
    """An FTS5 failure must fall back to vector ranking, not fail the query."""
    store.add_vectors({"h": [1.0, 0.0]})
    store.set_file(Path("a.py"), STAMP, [(make_chunk("prune_vectors"), "h")])

    # Simulate a damaged index by removing the lexical table underneath.
    store._db.execute("DROP TABLE chunks_fts")

    assert store._lexical("prune_vectors", limit=5) == []
    # The vector half still answers.
    assert store.search([1.0, 0.0], "prune_vectors", limit=1)


def test_code_query_with_no_lexical_hit_uses_the_vector_order(
    store: SqliteVectorStore,
) -> None:
    """An identifier absent from the index must not empty the results."""
    store.add_vectors({"h": [1.0, 0.0]})
    store.set_file(Path("a.py"), STAMP, [(make_chunk("present"), "h")])

    results = store.search([1.0, 0.0], "absent_identifier", limit=3)
    assert [c.symbol for c, _ in results] == ["present"]


class TestResultFilter:
    """Verify the keep predicate, applied before the limit."""

    def _seed(self, store: SqliteVectorStore) -> None:
        store.add_vectors({"a": [1.0, 0.0], "b": [0.9, 0.1]})
        store.set_file(
            Path("src/a.py"),
            STAMP,
            [(make_chunk("alpha", "src/a.py"), "a")],
        )
        store.set_file(
            Path("docs/b.md"),
            STAMP,
            [
                (
                    Chunk(
                        path=Path("docs/b.md"),
                        text="text",
                        kind="section",
                        language="markdown",
                        symbol="Beta",
                        start_line=1,
                        end_line=2,
                    ),
                    "b",
                )
            ],
        )

    def test_filter_removes_a_language(self, store: SqliteVectorStore) -> None:
        self._seed(store)
        results = store.search(
            [1.0, 0.0], limit=5, keep=lambda c: c.language == "markdown"
        )
        assert [c.symbol for c, _ in results] == ["Beta"]

    def test_filter_applies_before_the_limit(self, store: SqliteVectorStore) -> None:
        """A filtered search still returns a full page."""
        self._seed(store)
        results = store.search(
            [1.0, 0.0], limit=1, keep=lambda c: c.language == "markdown"
        )
        assert len(results) == 1
        assert results[0][0].symbol == "Beta"

    def test_filter_applies_to_the_lexical_half(self, store: SqliteVectorStore) -> None:
        self._seed(store)
        results = store.search(
            [1.0, 0.0], "alpha_thing", limit=5, keep=lambda c: c.language == "markdown"
        )
        assert all(c.language == "markdown" for c, _ in results)

    def test_a_narrow_filter_still_fills_the_page(
        self, store: SqliteVectorStore
    ) -> None:
        """The filter runs before the top slice, not after it.

        Measured on one index, ``--type code`` returned nothing at a
        limit of 20 and two results at 100, because the few code chunks
        sat below every test chunk in the vector order.
        """
        count = 1000
        store.add_vectors({f"h{i}": [1.0, float(i) / count] for i in range(count)})
        store.set_file(
            Path("a.py"),
            STAMP,
            [
                (
                    Chunk(
                        path=Path("a.py"),
                        text="",
                        # Only the three worst-ranked chunks are wanted.
                        kind="rare" if i < 3 else "common",
                        language="python",
                        symbol=f"s{i}",
                        start_line=i + 1,
                        end_line=i + 1,
                    ),
                    f"h{i}",
                )
                for i in range(count)
            ],
        )

        results = store.search([1.0, 1.0], limit=3, keep=lambda c: c.kind == "rare")
        assert [c.symbol for c, _ in results] == ["s2", "s1", "s0"]

        by_name = store.search(
            [1.0, 1.0], "s0_s1", limit=3, keep=lambda c: c.kind == "rare"
        )
        assert {c.symbol for c, _ in by_name} == {"s0", "s1", "s2"}


class TestRecordedRoot:
    """Verify each index remembers the tree it was built from.

    The file name carries only a hash of the path, so without this no
    one can tell which tree an index describes, and a search from a
    parent cannot find the indexes below it.
    """

    def test_root_is_stored(self, db_path: Path, tmp_path: Path) -> None:
        store = SqliteVectorStore(db_path, model_id="m", root=tmp_path, ranker=rank)
        store.close()
        assert SqliteVectorStore.read_root(db_path) == tmp_path

    def test_root_survives_reopening(self, db_path: Path, tmp_path: Path) -> None:
        SqliteVectorStore(db_path, model_id="m", root=tmp_path, ranker=rank).close()
        again = SqliteVectorStore(db_path, model_id="m", root=tmp_path, ranker=rank)
        again.close()
        assert SqliteVectorStore.read_root(db_path) == tmp_path

    def test_no_root_is_recorded_when_none_is_given(self, db_path: Path) -> None:
        SqliteVectorStore(db_path, model_id="m", ranker=rank).close()
        assert SqliteVectorStore.read_root(db_path) is None

    def test_reading_a_missing_file(self, tmp_path: Path) -> None:
        assert SqliteVectorStore.read_root(tmp_path / "absent.db") is None

    def test_reading_a_file_that_is_not_an_index(self, tmp_path: Path) -> None:
        junk = tmp_path / "junk.db"
        junk.write_text("not a database")
        assert SqliteVectorStore.read_root(junk) is None


class TestMigrationErasesOldContent:
    """Verify that rebuilding an index removes what the old one held.

    Dropping a table frees its pages without clearing them, so an index
    built when the source was still stored would keep that source
    readable on disk long after the schema stopped storing it.
    """

    def test_old_rows_are_not_recoverable(self, db_path: Path) -> None:
        import sqlite3 as sqlite_module

        secret = b"TOP_SECRET_BODY_MARKER_0123456789"

        db_path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite_module.connect(db_path)
        db.executescript(
            "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
            "CREATE TABLE chunks (id INTEGER PRIMARY KEY, text TEXT);"
        )
        db.execute("INSERT INTO meta VALUES ('schema_version', '1')")
        for _ in range(200):
            db.execute("INSERT INTO chunks (text) VALUES (?)", (secret.decode(),))
        db.commit()
        db.close()

        assert secret in db_path.read_bytes(), "the fixture must plant the marker"

        rebuilt = SqliteVectorStore(db_path, model_id="m", ranker=rank)
        rebuilt.close()

        assert secret not in db_path.read_bytes()


class TestTopKScoring:
    """Verify scoring the index as a matrix and reading only the winners.

    Fetching every row's details and building a chunk for each cost far
    more than the arithmetic did, so only the best are materialized.
    """

    def _many(self, store: SqliteVectorStore, count: int) -> None:
        store.add_vectors({f"h{i}": [1.0, float(i) / count] for i in range(count)})
        store.set_file(
            Path("a.py"),
            STAMP,
            [(make_chunk(f"s{i}", line=i + 1), f"h{i}") for i in range(count)],
        )

    def test_the_best_comes_first(self, store: SqliteVectorStore) -> None:
        self._many(store, 50)
        results = store.search([1.0, 1.0], limit=3)
        assert [c.symbol for c, _ in results] == ["s49", "s48", "s47"]

    def test_only_the_limit_is_returned(self, store: SqliteVectorStore) -> None:
        self._many(store, 50)
        assert len(store.search([1.0, 1.0], limit=5)) == 5

    def test_asking_for_more_than_exists(self, store: SqliteVectorStore) -> None:
        self._many(store, 4)
        assert len(store.search([1.0, 1.0], limit=99)) == 4

    def test_scores_are_still_cosine(self, store: SqliteVectorStore) -> None:
        store.add_vectors({"h": [3.0, 4.0]})
        store.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h")])
        ((_chunk, score),) = store.search([1.0, 0.0], limit=1)
        assert score == pytest.approx(0.6, abs=1e-6)

    def test_order_is_stable_for_equal_scores(self, store: SqliteVectorStore) -> None:
        store.add_vectors({f"h{i}": [1.0, 0.0] for i in range(5)})
        store.set_file(
            Path("a.py"),
            STAMP,
            [(make_chunk(f"s{i}", line=i + 1), f"h{i}") for i in range(5)],
        )
        first = [c.symbol for c, _ in store.search([1.0, 0.0], limit=5)]
        second = [c.symbol for c, _ in store.search([1.0, 0.0], limit=5)]
        assert first == second

    def test_a_zero_limit_returns_nothing(self, store: SqliteVectorStore) -> None:
        self._many(store, 5)
        assert store._semantic([1.0, 0.0], 0) == []


class TestScoredMatrixCache:
    """Verify the matrix is kept between queries and dropped on a write.

    Reading every vector out of SQLite cost more than the arithmetic:
    measured on 23,215 chunks, 118 ms a query against 2 ms.
    """

    @staticmethod
    def _chunk(name: str, line: int = 1) -> Chunk:
        return Chunk(
            path=Path("/p/a.py"),
            text=f"def {name}(): pass",
            kind="function",
            language="python",
            symbol=name,
            start_line=line,
            end_line=line,
        )

    def _store(self, tmp_path: Path) -> SqliteVectorStore:
        store = SqliteVectorStore(
            tmp_path / "i.db", model_id="m", root=Path("/p"), ranker=rank
        )
        store.add_vectors({"h1": [1.0, 0.0], "h2": [0.0, 1.0]})
        store.set_file(
            Path("/p/a.py"),
            FileStamp(mtime_ns=1, size=1),
            [(self._chunk("one", 1), "h1"), (self._chunk("two", 2), "h2")],
        )
        return store

    def test_a_repeated_query_reuses_the_matrix(self, tmp_path: Path) -> None:
        store = self._store(tmp_path)
        try:
            store.search([1.0, 0.0], limit=1)
            first = store._matrix_cache
            store.search([0.0, 1.0], limit=1)
            assert store._matrix_cache is first
        finally:
            store.close()

    def test_a_write_drops_the_matrix(self, tmp_path: Path) -> None:
        store = self._store(tmp_path)
        try:
            store.search([1.0, 0.0], limit=1)
            before = store._matrix_cache
            store.add_vectors({"h3": [0.5, 0.5]})
            store.search([1.0, 0.0], limit=1)
            assert store._matrix_cache is not before
        finally:
            store.close()

    def test_a_new_chunk_is_found_after_a_write(self, tmp_path: Path) -> None:
        """The cache must never hide a chunk that was just added."""
        store = self._store(tmp_path)
        try:
            assert len(store.search([1.0, 0.0], limit=10)) == 2
            store.add_vectors({"h3": [1.0, 0.0]})
            store.set_file(
                Path("/p/b.py"),
                FileStamp(mtime_ns=1, size=1),
                [(self._chunk("three", 1), "h3")],
            )
            assert len(store.search([1.0, 0.0], limit=10)) == 3
        finally:
            store.close()

    def test_removing_a_file_is_seen(self, tmp_path: Path) -> None:
        store = self._store(tmp_path)
        try:
            store.search([1.0, 0.0], limit=10)
            store.remove_files([Path("/p/a.py")])
            assert store.search([1.0, 0.0], limit=10) == []
        finally:
            store.close()

    def test_clearing_is_seen(self, tmp_path: Path) -> None:
        store = self._store(tmp_path)
        try:
            store.search([1.0, 0.0], limit=10)
            store.clear()
            assert store.search([1.0, 0.0], limit=10) == []
        finally:
            store.close()

    def test_another_connection_writing_is_seen(self, tmp_path: Path) -> None:
        """A second process indexing must not leave a reader stale."""
        reader = SqliteVectorStore(
            tmp_path / "i.db", model_id="m", root=Path("/p"), ranker=rank
        )
        writer = SqliteVectorStore(
            tmp_path / "i.db", model_id="m", root=Path("/p"), ranker=rank
        )
        try:
            writer.add_vectors({"h1": [1.0, 0.0]})
            writer.set_file(
                Path("/p/a.py"),
                FileStamp(mtime_ns=1, size=1),
                [(self._chunk("one"), "h1")],
            )
            assert len(reader.search([1.0, 0.0], limit=10)) == 1

            writer.add_vectors({"h2": [0.0, 1.0]})
            writer.set_file(
                Path("/p/b.py"),
                FileStamp(mtime_ns=1, size=1),
                [(self._chunk("two"), "h2")],
            )
            assert len(reader.search([1.0, 0.0], limit=10)) == 2
        finally:
            reader.close()
            writer.close()


class TestTheChunksOfAFileShareOnePath:
    """A filtered search builds a chunk for each row it walks, 89,172 for one.

    Parsing the path of each again cost 0.34 s of a search of 1.7 s.
    """

    def test_two_chunks_of_one_file_hold_the_same_path(self, tmp_path: Path) -> None:
        store = TestFetchDepth()._store(tmp_path)
        try:
            found = store.search([1.0, 0.0], limit=3)
            assert len(found) == 3
            assert found[0].chunk.path is found[1].chunk.path is found[2].chunk.path
            assert found[0].chunk.path == Path("/p/a.py")
        finally:
            store.close()


class TestFetchDepth:
    """Verify the store reads no more chunk detail than it needs.

    Reading a chunk's details costs far more than scoring it, so the
    wider slice is worth fetching only when something will trim it.
    """

    def _store(self, tmp_path: Path) -> SqliteVectorStore:
        store = SqliteVectorStore(
            tmp_path / "d.db", model_id="m", root=Path("/p"), ranker=rank
        )
        store.add_vectors({f"h{i}": [1.0, float(i) / 200] for i in range(200)})
        store.set_file(
            Path("/p/a.py"),
            FileStamp(mtime_ns=1, size=1),
            [
                (
                    Chunk(
                        path=Path("/p/a.py"),
                        text="x",
                        kind="function",
                        language="python",
                        symbol=f"sym{i}",
                        start_line=i + 1,
                        end_line=i + 1,
                    ),
                    f"h{i}",
                )
                for i in range(200)
            ],
        )
        return store

    def test_a_plain_query_builds_only_the_page(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        store = self._store(tmp_path)
        built = {"n": 0}
        original = SqliteVectorStore._to_chunk

        def counted(self, row):
            built["n"] += 1
            return original(self, row)

        monkeypatch.setattr(SqliteVectorStore, "_to_chunk", counted)
        try:
            assert len(store.search([1.0, 0.0], limit=10)) == 10
            assert built["n"] == 10
        finally:
            store.close()

    def test_a_filtered_query_looks_deeper(self, tmp_path: Path, monkeypatch) -> None:
        """A filter trims, so the store must offer it more to trim."""
        store = self._store(tmp_path)
        built = {"n": 0}
        original = SqliteVectorStore._to_chunk

        def counted(self, row):
            built["n"] += 1
            return original(self, row)

        monkeypatch.setattr(SqliteVectorStore, "_to_chunk", counted)
        try:
            store.search([1.0, 0.0], limit=10, keep=lambda chunk: True)
            assert built["n"] > 10
        finally:
            store.close()

    def test_the_answers_are_the_same_either_way(self, tmp_path: Path) -> None:
        store = self._store(tmp_path)
        try:
            plain = store.search([1.0, 0.5], limit=10)
            kept = store.search([1.0, 0.5], limit=10, keep=lambda chunk: True)
            assert [c.symbol for c, _ in plain] == [c.symbol for c, _ in kept]
        finally:
            store.close()


class TestBusyIndex:
    """Verify that an index another process holds fails fast and names it.

    One index run held a status call for 1800 s. The caller gave up
    with no error and nothing to act on.
    """

    def test_a_held_index_is_reported(self, db_path: Path, tmp_path, monkeypatch):
        import ish.adapters.vector_store.sqlite.store as module

        SqliteVectorStore(
            db_path, model_id="m", root=tmp_path / "one", ranker=rank
        ).close()
        monkeypatch.setattr(module, "BUSY_SECONDS", 0.05)

        holder = sqlite3.connect(db_path)
        holder.execute("BEGIN EXCLUSIVE")
        try:
            with pytest.raises(StoreBusy) as caught:
                # A tree of its own to record, so opening must write.
                SqliteVectorStore(
                    db_path, model_id="m", root=tmp_path / "two", ranker=rank
                )
            assert str(db_path) in str(caught.value)
        finally:
            holder.rollback()
            holder.close()

    def test_another_error_stays_what_it_was(self) -> None:
        """Only a lock means busy. Everything else is reported as it is."""
        from ish.adapters.vector_store.sqlite._open import busy

        original = sqlite3.OperationalError("no such table: chunks")
        assert busy(Path("x.db"), original) is original


class TestWindows:
    """A chunk with windows scores as the best of its vector and theirs.

    A section of 4,075 characters scored 0.572 for a query that quoted
    one of its sentences, below 56 other chunks. A window of the few
    lines around that sentence scored above every chunk of the index.
    """

    def _two(self, store: SqliteVectorStore) -> None:
        store.add_vectors(
            {"whole": [1.0, 0.0], "near": [0.0, 1.0], "other": [0.6, 0.8]}
        )
        store.set_file(
            Path("a.md"),
            STAMP,
            [(make_chunk("section", "a.md"), "whole")],
            {"whole": ["near"]},
        )
        store.set_file(Path("b.md"), STAMP, [(make_chunk("other", "b.md"), "other")])

    def test_a_window_lifts_its_chunk(self, store: SqliteVectorStore) -> None:
        self._two(store)
        (first, second) = store.search([0.0, 1.0], limit=2)
        assert (first.chunk.symbol, round(first.score, 3)) == ("section", 1.0)
        assert (second.chunk.symbol, round(second.score, 3)) == ("other", 0.8)

    def test_a_chunk_comes_once_whatever_its_windows(
        self, store: SqliteVectorStore
    ) -> None:
        self._two(store)
        found = store.search([0.7, 0.7], limit=5)
        assert sorted(m.chunk.symbol for m in found) == ["other", "section"]

    def test_a_filter_sees_each_chunk_once(self, store: SqliteVectorStore) -> None:
        self._two(store)
        found = store.search([0.0, 1.0], limit=5, keep=lambda c: True)
        assert [m.chunk.symbol for m in found] == ["section", "other"]

    def test_the_windows_go_with_their_file(
        self, store: SqliteVectorStore, db_path: Path
    ) -> None:
        self._two(store)
        store.set_file(Path("a.md"), STAMP, [(make_chunk("section", "a.md"), "whole")])
        assert self._windows(db_path) == 0
        self._two(store)
        store.remove_files([Path("a.md")])
        assert self._windows(db_path) == 0

    def test_a_sweep_keeps_the_vectors_of_windows(
        self, store: SqliteVectorStore
    ) -> None:
        self._two(store)
        store.add_vectors({"stale": [1.0, 1.0]})
        assert store.prune_vectors() == 1
        assert store.missing_vectors(["near"]) == set()

    def test_an_index_from_before_windows_gets_the_table(self, db_path: Path) -> None:
        """An index made before windows keeps its vectors and gains the table."""
        first = SqliteVectorStore(db_path, model_id="model-a", ranker=rank)
        first.add_vectors({"h1": [1.0, 0.0]})
        first.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h1")])
        first.close()
        db = sqlite3.connect(db_path)
        db.execute("DROP TABLE windows")
        db.commit()
        db.close()
        again = SqliteVectorStore(db_path, model_id="model-a", ranker=rank)
        try:
            assert [m.chunk.symbol for m in again.search([1.0, 0.0])] == ["f"]
            again.set_file(
                Path("b.md"), STAMP, [(make_chunk("g", "b.md"), "h1")], {"h1": ["h1"]}
            )
        finally:
            again.close()
        assert self._windows(db_path) == 1

    @staticmethod
    def _windows(db_path: Path) -> int:
        db = sqlite3.connect(db_path)
        try:
            return int(db.execute("SELECT COUNT(*) FROM windows").fetchone()[0])
        finally:
            db.close()


class TestVectorsByHash:
    def test_each_stored_hash_gives_its_vector(self, store: SqliteVectorStore) -> None:
        store.add_vectors({"a": [1.0, 0.0], "b": [0.0, 2.0]})
        found = store.vectors(["a", "b", "missing"])
        assert set(found) == {"a", "b"}
        assert [round(v, 3) for v in found["b"]] == [0.0, 1.0]

    def test_many_hashes_are_read_in_batches(self, store: SqliteVectorStore) -> None:
        store.add_vectors({f"h{n}": [1.0, float(n)] for n in range(1200)})
        assert len(store.vectors([f"h{n}" for n in range(1200)])) == 1200

    def test_another_model_reads_none(self, db_path: Path) -> None:
        with SqliteVectorStore(db_path, model_id="model-a", ranker=rank) as first:
            first.add_vectors({"a": [1.0, 0.0]})
        with SqliteVectorStore(db_path, model_id="model-b", ranker=rank) as second:
            assert second.vectors(["a"]) == {}


class TestPlaces:
    """Verify a chunk of a file with no lines keeps its place, such as a slide."""

    @staticmethod
    def _slide(name: str, number: int) -> Chunk:
        from ish.domain.location import SlideRange

        return Chunk(
            path=Path("deck.pptx"),
            text=f"{name} of the deck",
            kind="slide",
            language="pptx",
            symbol=name,
            start_line=number * 10,
            end_line=number * 10 + 3,
            place=SlideRange(number, number),
        )

    def _seed(self, store: SqliteVectorStore) -> None:
        store.add_vectors({"s3": [1.0, 0.0], "f": [0.0, 1.0]})
        store.set_file(
            Path("deck.pptx"), STAMP, [(self._slide("Watchdog_Timer", 3), "s3")]
        )
        store.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "f")])

    def test_the_listing_keeps_the_place(self, store: SqliteVectorStore) -> None:
        self._seed(store)
        by_symbol = {c.symbol: c for c in store.chunks()}
        assert by_symbol["Watchdog_Timer"].location.render() == "#slide=3"
        assert (by_symbol["Watchdog_Timer"].start_line, by_symbol["f"].place) == (
            30,
            None,
        )

    def test_a_search_keeps_the_place(self, store: SqliteVectorStore) -> None:
        self._seed(store)
        ((chunk, _score),) = store.search([1.0, 0.0], limit=1)
        assert chunk == replace(self._slide("Watchdog_Timer", 3), text="")

    def test_the_lexical_half_keeps_the_place(self, store: SqliteVectorStore) -> None:
        """Every vector points away, so only the lexical half finds the slide."""
        self._seed(store)
        results = store.search([0.0, 1.0], "Watchdog_Timer", limit=1)
        assert results[0][0].location.to_dict() == {
            "kind": "slide",
            "start": 3,
            "end": 3,
        }

    def test_an_index_from_before_the_column_gets_it(self, db_path: Path) -> None:
        store = SqliteVectorStore(db_path, model_id="m", ranker=rank)
        store.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h")])
        store.close()
        db = sqlite3.connect(db_path)
        db.execute("ALTER TABLE chunks DROP COLUMN place")
        db.commit()
        db.close()

        again = SqliteVectorStore(db_path, model_id="m", ranker=rank)
        try:
            (chunk,) = again.chunks()
            assert (chunk.symbol, chunk.place) == ("f", None)
            again.set_file(Path("deck.pptx"), STAMP, [(self._slide("s", 2), "h")])
            assert {c.location.kind for c in again.chunks()} == {"lines", "slide"}
        finally:
            again.close()


class TestForgetStamps:
    """A forgotten stamp keeps the chunks, so a search still finds the file."""

    def test_the_file_keeps_its_chunks_under_the_stale_stamp(self, store) -> None:
        from ish.application.ports.vector_store import STALE

        store.set_file(Path("a.py"), STAMP, [(make_chunk("f", "a.py"), "h")])
        store.forget_stamps([Path("a.py"), Path("gone.py")])
        assert store.file_stamps() == {str(Path("a.py")): STALE}
        assert [c.symbol for c in store.chunks()] == ["f"]

    def test_a_file_of_another_division_gets_the_stale_stamp(self, store) -> None:
        from ish.application.ports.vector_store import STALE

        store.set_chunking("2")
        for name, division in (("old.py", "1"), ("new.py", "2")):
            store.set_file(Path(name), STAMP, [], None, division.__eq__)
        stamps = {str(Path("old.py")): STALE, str(Path("new.py")): STAMP}
        assert store.file_stamps() == stamps

    def test_no_other_process_changes_the_division_during_a_write(
        self, store, db_path: Path
    ) -> None:
        """A stamp that changed after the question left old chunks for ever."""
        store.set_chunking("1")

        def divides(stamp: str) -> bool:
            with (
                contextlib.closing(sqlite3.connect(db_path, timeout=0)) as other,
                pytest.raises(sqlite3.OperationalError, match="locked"),
            ):
                other.execute("UPDATE meta SET value = '2' WHERE key = 'chunking'")
            return stamp == "1"

        store.set_file(Path("a.py"), STAMP, [], None, divides)
        assert store.file_stamps() == {str(Path("a.py")): STAMP}

    def test_a_locked_index_keeps_the_stale_stamp_of_the_file_before(
        self, store, db_path: Path
    ) -> None:
        """A mark in a write of its own fails on the lock that stopped the run."""
        from ish.application.ports.vector_store import STALE

        store.set_chunking("2")
        store._db.execute("PRAGMA busy_timeout = 0")
        store.set_file(Path("a.py"), STAMP, [], None, "1".__eq__)
        with contextlib.closing(sqlite3.connect(db_path)) as other:
            other.execute("BEGIN IMMEDIATE")
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                store.set_file(Path("b.py"), STAMP, [], None, "1".__eq__)
            other.rollback()
        assert store.file_stamps() == {str(Path("a.py")): STALE}

    def test_nothing_to_forget_writes_nothing(self, store) -> None:
        store.forget_stamps([])
        assert store.file_stamps() == {}


class TestAReadOnlyOpenQuotesTheName:
    """A tree named with #, ?, or % gave an index file whose URI broke."""

    NAME = "odd#name?x%20y.db"

    def built(self, tmp_path: Path) -> Path:
        path = tmp_path / "index" / self.NAME
        store = SqliteVectorStore(
            path, model_id="model-a", root=tmp_path / "odd#tree", ranker=rank
        )
        store.add_vectors({"h1": [1.0, 0.0]})
        store.set_file(Path("a.py"), STAMP, [(make_chunk("alpha"), "h1")])
        store.close()
        return path

    def test_each_read_finds_the_index(self, tmp_path: Path) -> None:
        from ish.adapters.vector_store.sqlite import count_chunks

        path = self.built(tmp_path)
        assert count_chunks(path) == 1
        assert SqliteVectorStore.read_root(path) == tmp_path / "odd#tree"
        assert SqliteVectorStore.read_identity(path)["root"] == tmp_path / "odd#tree"
        assert SqliteVectorStore.read_stamp(path, Path("a.py")) == STAMP

    def test_a_read_creates_no_file(self, tmp_path: Path) -> None:
        from ish.adapters.vector_store.sqlite import count_chunks

        index = tmp_path / "index"
        index.mkdir()
        with pytest.raises(sqlite3.Error):
            count_chunks(index / self.NAME)
        assert list(index.iterdir()) == []

"""Test the shared vectors store of a repository.

A vector is keyed by the text it stands for, so two checkouts of one
repository can share every vector they agree on. The vectors of a
repository live in one store that every index of it attaches. Chunk
rows and file stamps stay in the index of each tree.
"""

import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from ish.adapters.vector_store.sqlite import (
    MIGRATES_FROM,
    SCHEMA_VERSION,
    SqliteVectorStore,
    count_chunks,
)
from ish.adapters.vector_store.sqlite._lock import sweeping
from ish.adapters.vector_store.sqlite._matrix import MATRIX_SUFFIX
from ish.application.ports.vector_store import StoreBusy, StoreDamaged, StoreTooNew
from ish.application.ranking import rank
from ish.domain.chunk import Chunk
from ish.domain.stamp import FileStamp

STAMP = FileStamp(mtime_ns=1, size=1)
MODEL = "model-a"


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


def tables_of(db_path: Path) -> set[str]:
    db = sqlite3.connect(db_path)
    try:
        rows = db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    finally:
        db.close()
    return {str(row[0]) for row in rows}


def hashes_in(db_path: Path) -> set[str]:
    db = sqlite3.connect(db_path)
    try:
        rows = db.execute("SELECT content_hash FROM vectors").fetchall()
    finally:
        db.close()
    return {str(row[0]) for row in rows}


def meta_of(db_path: Path) -> dict[str, str]:
    db = sqlite3.connect(db_path)
    try:
        return dict(db.execute("SELECT key, value FROM meta").fetchall())
    finally:
        db.close()


@pytest.fixture()
def shared(tmp_path: Path) -> Path:
    return tmp_path / "idx" / "vectors-abc.db"


def index_at(
    tmp_path: Path, name: str, shared: Path | None, **extra
) -> SqliteVectorStore:
    return SqliteVectorStore(
        tmp_path / "idx" / f"{name}.db",
        model_id=MODEL,
        root=tmp_path / name,
        repository=tmp_path / ".git",
        checkout=tmp_path / name,
        shared=shared,
        **extra,
        ranker=rank,
    )


class TestSharing:
    """Verify two indexes of one repository share their vectors."""

    def test_vectors_land_in_the_shared_store(
        self, tmp_path: Path, shared: Path
    ) -> None:
        store = index_at(tmp_path, "one", shared)
        store.add_vectors({"h1": [1.0, 0.0]})
        store.close()
        assert hashes_in(shared) == {"h1"}
        assert "vectors" not in tables_of(tmp_path / "idx" / "one.db")

    def test_a_sibling_finds_them(self, tmp_path: Path, shared: Path) -> None:
        """This is the whole point: the second checkout embeds nothing."""
        first = index_at(tmp_path, "one", shared)
        first.add_vectors({"h1": [1.0, 0.0], "h2": [0.0, 1.0]})
        first.close()

        second = index_at(tmp_path, "two", shared)
        try:
            assert second.missing_vectors({"h1", "h2", "h3"}) == {"h3"}
            second.set_file(Path("b.py"), STAMP, [(make_chunk("g", "b.py"), "h2")])
            assert second.search([0.0, 1.0], limit=1)[0].chunk.symbol == "g"
        finally:
            second.close()

    def test_the_shared_store_is_reached_again_unaided(
        self, tmp_path: Path, shared: Path
    ) -> None:
        """An index names its store, so a later opening without git still finds it."""
        store = index_at(tmp_path, "one", shared)
        store.add_vectors({"h1": [1.0, 0.0]})
        store.close()

        again = SqliteVectorStore(
            tmp_path / "idx" / "one.db", model_id=MODEL, ranker=rank
        )
        try:
            assert again.missing_vectors({"h1"}) == set()
        finally:
            again.close()

    def test_the_first_writer_after_an_index_joins_waits_for_a_sweep(
        self, tmp_path: Path, shared: Path
    ) -> None:
        """An index that was there before its repository joins the list too."""
        db_path = tmp_path / "idx" / "one.db"
        alone = SqliteVectorStore(
            db_path, model_id=MODEL, root=tmp_path / "one", ranker=rank
        )
        with alone.writing():
            pass
        alone.close()
        for _program in range(2):
            store = index_at(tmp_path, "one", shared)
            with sweeping(shared, None), pytest.raises(StoreBusy), store.writing():
                raise AssertionError("a writer beside a sweep")
            store.close()
        store = index_at(tmp_path, "one", shared)
        with store.writing():
            pass
        with sweeping(shared, None), store.writing():
            pass
        store.close()

    def test_the_shared_store_names_its_repository(
        self, tmp_path: Path, shared: Path
    ) -> None:
        index_at(tmp_path, "one", shared).close()
        assert meta_of(shared) == {
            "kind": "vectors",
            "repository": str(tmp_path / ".git"),
        }
        assert SqliteVectorStore.read_identity(shared) == {
            "repository": tmp_path / ".git"
        }

    def test_reopening_writes_nothing_to_the_shared_store(
        self, tmp_path: Path, shared: Path
    ) -> None:
        """A write on open would stall behind every worktree indexing, for nothing."""
        index_at(tmp_path, "one", shared).close()
        watcher = sqlite3.connect(shared)
        try:
            before = watcher.execute("PRAGMA data_version").fetchone()[0]
            for name in ("one", "two", "one"):
                index_at(tmp_path, name, shared).close()
            after = watcher.execute("PRAGMA data_version").fetchone()[0]
        finally:
            watcher.close()
        assert after == before

    def test_a_tree_outside_a_repository_keeps_its_own(self, tmp_path: Path) -> None:
        store = SqliteVectorStore(
            tmp_path / "idx" / "alone.db", model_id=MODEL, ranker=rank
        )
        store.add_vectors({"h1": [1.0, 0.0]})
        store.close()
        assert hashes_in(tmp_path / "idx" / "alone.db") == {"h1"}

    def test_a_siblings_write_keeps_the_matrix(
        self, tmp_path: Path, shared: Path
    ) -> None:
        """Each chunk of this index has a vector, so what a sibling adds to
        the shared store changes nothing that this index reads."""
        first = index_at(tmp_path, "one", shared)
        first.add_vectors({"h1": [1.0, 0.0]})
        first.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h1")])
        matrix = first._scored_matrix(2)[1]

        sibling = index_at(tmp_path, "two", shared)
        sibling.add_vectors({"h2": [0.0, 1.0]})
        sibling.close()
        try:
            assert first._scored_matrix(2)[1] is matrix
            assert first.search([1.0, 0.0], limit=1)[0].chunk.symbol == "f"
        finally:
            first.close()

    def test_another_process_shares_the_vectors(
        self, tmp_path: Path, shared: Path
    ) -> None:
        """Two checkouts are indexed by two processes, not two threads."""
        index_at(tmp_path, "one", shared).close()
        script = (
            "from pathlib import Path\n"
            "from ish.adapters.vector_store.sqlite import SqliteVectorStore\n"
            "from ish.application.ranking import rank\n"
            f"store = SqliteVectorStore(Path({str(tmp_path / 'idx' / 'two.db')!r}), "
            f"model_id={MODEL!r}, shared=Path({str(shared)!r}), ranker=rank)\n"
            "store.add_vectors({'h9': [1.0, 0.0]})\n"
            "store.close()\n"
        )
        subprocess.run([sys.executable, "-c", script], check=True, timeout=60)

        first = index_at(tmp_path, "one", shared)
        try:
            assert first.missing_vectors({"h9"}) == set()
        finally:
            first.close()


class TestAMatrixThatLacksARow:
    """A sibling can store the vector that a chunk of this index waits for.

    This index then changes in nothing. Its matrix hid the chunk from every
    search, also in a new process, which mapped the matrix from its file.
    """

    QUERY = (1.0, 1.0)
    VECTORS = {"h1": [1.0, 0.0], "h2": [0.0, 1.0], "w1": [0.6, 0.8]}

    @pytest.fixture(params=["h2", "w1"])
    def lacking(self, request, tmp_path: Path, shared: Path) -> str:
        """Store one vector less than index ``one`` needs, and return its hash."""
        store = index_at(tmp_path, "one", shared)
        store.set_file(
            Path("a.py"),
            STAMP,
            [(make_chunk("f"), "h1"), (make_chunk("g", line=5), "h2")],
            {"h1": ["w1"]},
        )
        store.add_vectors({h: v for h, v in self.VECTORS.items() if h != request.param})
        store.close()
        return request.param

    def _rows(self, store: SqliteVectorStore) -> int:
        store.search(self.QUERY, limit=5)
        return len(store._scored_matrix(2)[0])

    def _file(self, tmp_path: Path) -> Path:
        return tmp_path / "idx" / f"one.db{MATRIX_SUFFIX}"

    def test_a_search_finds_what_a_sibling_embeds(
        self, tmp_path: Path, shared: Path, lacking: str
    ) -> None:
        with index_at(tmp_path, "one", shared) as open_one:
            assert self._rows(open_one) == 2
            with index_at(tmp_path, "two", shared) as sibling:
                sibling.add_vectors({lacking: self.VECTORS[lacking]})
            assert self._rows(open_one) == 3
        with index_at(tmp_path, "one", shared) as later:
            assert self._rows(later) == 3
            found = {match.chunk.symbol for match in later.search(self.QUERY, limit=5)}
        assert found == {"f", "g"}

    def test_it_reaches_the_file_once_it_is_whole(
        self, tmp_path: Path, shared: Path, lacking: str
    ) -> None:
        assert not self._file(tmp_path).exists()
        with index_at(tmp_path, "one", shared) as store:
            assert self._rows(store) == 2
        assert not self._file(tmp_path).exists()
        with index_at(tmp_path, "one", shared) as store:
            assert self._rows(store) == 2
            with index_at(tmp_path, "two", shared) as sibling:
                sibling.add_vectors({lacking: self.VECTORS[lacking]})
            assert self._rows(store) == 3
        assert self._file(tmp_path).exists()

    def test_it_is_kept_while_no_vector_comes(
        self, tmp_path: Path, shared: Path, lacking: str
    ) -> None:
        """Each keystroke of a picker would read every row again."""
        with index_at(tmp_path, "one", shared) as store:
            kept = store._scored_matrix(2)[1]
            assert store._scored_matrix(2)[1] is kept

    def test_a_file_that_lacks_a_row_does_not_count(
        self, tmp_path: Path, shared: Path, lacking: str
    ) -> None:
        """Another release writes such a file under the stamp of the index."""
        with index_at(tmp_path, "one", shared) as store:
            store._scored_matrix(2)
            assert store._matrix_cache is not None
            store._matrix_file.save(store._stamp(), store._matrix_cache.matrix)
        with index_at(tmp_path, "two", shared) as sibling:
            sibling.add_vectors({lacking: self.VECTORS[lacking]})
        with index_at(tmp_path, "one", shared) as store:
            assert self._rows(store) == 3


class TestMigration:
    """Verify an index from the version before keeps every vector."""

    def _older(self, tmp_path: Path) -> Path:
        """An index with local vectors, marked as the version before this one."""
        store = SqliteVectorStore(
            tmp_path / "idx" / "old.db", model_id=MODEL, ranker=rank
        )
        store.add_vectors({"h1": [1.0, 0.0], "h2": [0.0, 1.0]})
        store.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h1")])
        store.close()
        db = sqlite3.connect(tmp_path / "idx" / "old.db")
        with db:
            db.execute(
                "UPDATE meta SET value = ? WHERE key = 'schema_version'",
                (MIGRATES_FROM,),
            )
        db.close()
        return tmp_path / "idx" / "old.db"

    def test_vectors_move_into_the_shared_store(
        self, tmp_path: Path, shared: Path
    ) -> None:
        old = self._older(tmp_path)
        store = SqliteVectorStore(old, model_id=MODEL, shared=shared, ranker=rank)
        try:
            assert store.missing_vectors({"h1", "h2"}) == set()
            assert store.search([1.0, 0.0], limit=1)[0].chunk.symbol == "f"
        finally:
            store.close()
        assert hashes_in(shared) == {"h1", "h2"}
        assert "vectors" not in tables_of(old)
        assert meta_of(old)["schema_version"] == SCHEMA_VERSION
        assert meta_of(old)["shared"] == str(shared)

    def test_outside_a_repository_the_table_stays(self, tmp_path: Path) -> None:
        old = self._older(tmp_path)
        store = SqliteVectorStore(old, model_id=MODEL, ranker=rank)
        try:
            assert store.missing_vectors({"h1", "h2"}) == set()
        finally:
            store.close()
        assert hashes_in(old) == {"h1", "h2"}
        assert meta_of(old)["schema_version"] == SCHEMA_VERSION

    def test_the_matrix_file_stays_current(self, tmp_path: Path, shared: Path) -> None:
        """The join reads the same vectors from another file. Nothing changed."""
        old = self._older(tmp_path)
        store = SqliteVectorStore(old, model_id=MODEL, shared=shared, ranker=rank)
        try:
            assert store.search([1.0, 0.0], limit=1)[0].chunk.symbol == "f"
        finally:
            store.close()

    def test_a_rebuild_leaves_the_shared_store_alone(
        self, tmp_path: Path, shared: Path
    ) -> None:
        store = index_at(tmp_path, "one", shared)
        store.add_vectors({"h1": [1.0, 0.0]})
        store.close()
        db = sqlite3.connect(tmp_path / "idx" / "one.db")
        with db:
            db.execute("UPDATE meta SET value = '1' WHERE key = 'schema_version'")
        db.close()

        again = index_at(tmp_path, "one", shared)
        try:
            assert again.count() == 0
            assert again.missing_vectors({"h1"}) == set()
        finally:
            again.close()
        assert hashes_in(shared) == {"h1"}


class TestAMoveThatStops:
    """SQLite commits the files of one transaction one after the other.

    A full disk between the two commits left the vectors in neither file. A
    shared store that another program held made a rebuild drop them.
    """

    def _old(self, tmp_path: Path, version: str) -> Path:
        """An index of an older *version*, with vectors of its own."""
        path = tmp_path / "idx" / "old.db"
        with SqliteVectorStore(path, model_id=MODEL, ranker=rank) as store:
            store.add_vectors({f"h{n}": [1.0] * 256 for n in range(200)})
            store.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h1")])
        db = sqlite3.connect(path)
        with db:
            db.execute(
                "UPDATE meta SET value = ? WHERE key = 'schema_version'", (version,)
            )
        db.close()
        return path

    @staticmethod
    def _damage(path: Path, name: str, *, row: bool = False, key: bool = False) -> None:
        """Damage the page of the vector *name*, or with *row* its row alone.

        With *key*, damage the page that holds its key.
        """
        db = sqlite3.connect(path)
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        (size,) = db.execute("PRAGMA page_size").fetchone()
        db.close()
        data = bytearray(path.read_bytes())
        # A leaf of a table starts with 13, and a leaf of its keys with 10.
        leaf = 10 if key else 13
        found = f"{name}{MODEL}".encode()
        at = data.find(found)
        while data[at // size * size] != leaf:
            at = data.find(found, at + 1)
        page = at // size * size
        if row:
            # The header of the row has 6 bytes, and the first gives its size.
            assert data[at - 6] == 6
            data[at - 6] = 127
        else:
            data[page : page + 100] = b"\xff" * 100
        path.write_bytes(data)

    # The first version keeps its rows, and the other one is built again.
    @pytest.fixture(params=[MIGRATES_FROM, "3"])
    def old(self, request, tmp_path: Path) -> Path:
        return self._old(tmp_path, request.param)

    @pytest.fixture()
    def bounded(self, monkeypatch):
        """Bound the pages of one file, which gives the error of a full disk."""
        connect = sqlite3.connect

        def bound(full: Path, pages: int) -> None:
            def opened(path, **options) -> sqlite3.Connection:
                db = connect(path, **options)
                if Path(path) == full:
                    db.execute(f"PRAGMA max_page_count = {pages}")
                return db

            monkeypatch.setattr(sqlite3, "connect", opened)

        return bound

    def test_the_shared_store_has_the_vectors_before_the_index_changes(
        self, old: Path, shared: Path, monkeypatch
    ) -> None:
        """Another connection sees only what is committed."""
        held = hashes_in(old)
        before = tables_of(old), meta_of(old)
        seen = []

        def stop(store: SqliteVectorStore) -> None:
            seen.append(hashes_in(shared))
            raise OSError("the program ends here")

        with monkeypatch.context() as ends:
            ends.setattr(SqliteVectorStore, "_record_shared", stop)
            with pytest.raises(OSError, match="ends here"):
                SqliteVectorStore(old, model_id=MODEL, shared=shared, ranker=rank)
        assert seen == [held]
        assert (tables_of(old), meta_of(old)) == before
        # The next open does the work again, and loses nothing.
        with SqliteVectorStore(
            old, model_id=MODEL, shared=shared, ranker=rank
        ) as store:
            assert store.missing_vectors(held) == set()
        assert "vectors" not in tables_of(old)

    def test_a_shared_store_that_is_held_stops_the_move(
        self, old: Path, shared: Path, monkeypatch
    ) -> None:
        monkeypatch.setattr("ish.adapters.vector_store.sqlite.store.BUSY_SECONDS", 0.0)
        index_at(old.parent, "sibling", shared).close()
        held = hashes_in(old)
        before = tables_of(old), meta_of(old)
        writer = sqlite3.connect(shared)
        writer.execute("BEGIN IMMEDIATE")
        try:
            with pytest.raises(StoreBusy):
                SqliteVectorStore(old, model_id=MODEL, shared=shared, ranker=rank)
        finally:
            writer.close()
        assert hashes_in(old) == held
        assert (tables_of(old), meta_of(old)) == before

    def test_a_full_shared_store_stops_the_move(
        self, old: Path, shared: Path, bounded
    ) -> None:
        held = hashes_in(old)
        before = tables_of(old), meta_of(old)
        bounded(shared, 40)
        with pytest.raises(sqlite3.OperationalError, match="full"):
            SqliteVectorStore(old, model_id=MODEL, shared=shared, ranker=rank)
        assert hashes_in(old) == held
        assert (tables_of(old), meta_of(old)) == before

    @pytest.mark.parametrize("own", [False, True], ids=["shared", "own"])
    def test_a_damaged_index_names_the_command_that_ends_it(
        self, tmp_path: Path, shared: Path, caplog, own: bool
    ) -> None:
        """Each open said that ish embeds the vectors again, and none did."""
        old = self._old(tmp_path, "3")
        self._damage(old, "h100")
        before = old.read_bytes()
        store = None if own else shared
        tree = tmp_path / "my tree"
        for _open in range(2):
            with pytest.raises(StoreDamaged) as raised:
                SqliteVectorStore(
                    old, model_id=MODEL, root=tree, shared=store, ranker=rank
                )
            said = str(raised.value)
            assert str(old) in said
            # A shell reads the path as one word.
            assert f"run: ish --forget '{tree}' This also deletes" in said
            assert raised.value.reasons == {tree: said}
            assert old.read_bytes() == before
        assert "embedded again" not in caplog.text

    def test_a_damaged_index_of_the_version_before_says_so_too(
        self, tmp_path: Path, shared: Path
    ) -> None:
        old = self._old(tmp_path, MIGRATES_FROM)
        self._damage(old, "h100")
        with pytest.raises(StoreDamaged, match="ish --forget"):
            SqliteVectorStore(old, model_id=MODEL, shared=shared, ranker=rank)

    @pytest.mark.parametrize("own", [False, True], ids=["shared", "own"])
    def test_a_damaged_row_that_sqlite_can_drop_stops_no_rebuild(
        self, tmp_path: Path, shared: Path, caplog, own: bool
    ) -> None:
        old = self._old(tmp_path, "3")
        self._damage(old, "h100", row=True)
        store = None if own else shared
        for _open in range(2):
            with SqliteVectorStore(
                old, model_id=MODEL, shared=store, ranker=rank
            ) as rebuilt:
                assert rebuilt.missing_vectors(["h100"]) == {"h100"}
        assert caplog.text.count("They are embedded again") == 1
        assert "kept_vectors" not in tables_of(old)

    @pytest.mark.parametrize("own", [False, True], ids=["shared", "own"])
    def test_a_read_that_stops_says_nothing_about_the_table(
        self, tmp_path: Path, shared: Path, monkeypatch, own: bool
    ) -> None:
        """An error of the disk can pass, so no vector goes for it."""
        old = self._old(tmp_path, "3")
        held = hashes_in(old)
        before = tables_of(old), meta_of(old)

        def stops(path: Path) -> sqlite3.Connection:
            db = sqlite3.connect(path)
            db.set_progress_handler(lambda: 1, 1)
            return db

        monkeypatch.setattr("ish.adapters.vector_store.sqlite.store.read_only", stops)
        store = None if own else shared
        with pytest.raises(sqlite3.OperationalError, match="interrupted"):
            SqliteVectorStore(old, model_id=MODEL, shared=store, ranker=rank)
        assert hashes_in(old) == held
        assert (tables_of(old), meta_of(old)) == before

    def test_a_damaged_shared_store_costs_no_vector_of_the_index(
        self, old: Path, shared: Path
    ) -> None:
        """A rebuild dropped each vector that the damaged store did not take."""
        with index_at(old.parent, "sibling", shared) as sibling:
            sibling.add_vectors({f"h{n}x": [1.0] * 256 for n in range(200)})
        self._damage(shared, "h100x", key=True)
        held = hashes_in(old)
        before = tables_of(old), meta_of(old)
        with pytest.raises(StoreDamaged) as raised:
            SqliteVectorStore(old, model_id=MODEL, shared=shared, ranker=rank)
        assert f"{shared} is damaged" in str(raised.value)
        assert "--forget" not in str(raised.value)
        assert hashes_in(old) == held
        assert (tables_of(old), meta_of(old)) == before

    def _sibling(self, old: Path, shared: Path, names: list[str]) -> None:
        with index_at(old.parent, "sibling", shared) as sibling:
            sibling.add_vectors({name: [1.0] * 256 for name in names})

    def test_a_vector_that_the_shared_store_holds_damaged_stays_in_the_index(
        self, old: Path, shared: Path
    ) -> None:
        """The copy passes over a key that is there, and read none of its data."""
        self._sibling(old, shared, [f"h{n}" for n in range(200)])
        self._damage(shared, "h100")
        held = hashes_in(old)
        before = tables_of(old), meta_of(old)
        with pytest.raises(StoreDamaged, match="Delete that store"):
            SqliteVectorStore(old, model_id=MODEL, shared=shared, ranker=rank)
        assert hashes_in(old) == held
        assert (tables_of(old), meta_of(old)) == before
        # The way out that the text names keeps each vector of the index.
        shared.unlink()
        with SqliteVectorStore(
            old, model_id=MODEL, shared=shared, ranker=rank
        ) as store:
            assert store.missing_vectors(held) == set()
        assert hashes_in(shared) == held

    def test_damage_to_the_vectors_of_a_sibling_alone_stops_no_move(
        self, old: Path, shared: Path
    ) -> None:
        self._sibling(old, shared, [f"h{n}x" for n in range(200)])
        self._damage(shared, "h100x")
        held = hashes_in(old)
        with SqliteVectorStore(
            old, model_id=MODEL, shared=shared, ranker=rank
        ) as store:
            assert store.missing_vectors(held) == set()
        assert "vectors" not in tables_of(old)

    def test_the_copy_is_on_the_disk_before_the_index_changes(
        self, old: Path, shared: Path, monkeypatch
    ) -> None:
        """Some builds of SQLite write a WAL file to the disk only later."""
        seen = []

        class Later(sqlite3.Connection):
            def close(self) -> None:
                seen.append(self.execute("PRAGMA main.synchronous").fetchone()[0])
                super().close()

        connect = sqlite3.connect

        def opened(path, **options) -> sqlite3.Connection:
            if Path(path) != shared:
                return connect(path, **options)
            db = connect(path, factory=Later, **options)
            db.execute("PRAGMA synchronous=NORMAL")
            return db

        monkeypatch.setattr(sqlite3, "connect", opened)
        SqliteVectorStore(old, model_id=MODEL, shared=shared, ranker=rank).close()
        full = 2
        assert seen == [full]

    def test_a_full_disk_stops_a_rebuild(self, tmp_path: Path, bounded) -> None:
        old = self._old(tmp_path, "3")
        held = hashes_in(old)
        before = tables_of(old), meta_of(old)
        db = sqlite3.connect(old)
        (pages,) = db.execute("PRAGMA page_count").fetchone()
        db.close()
        bounded(old, pages + 40)
        with pytest.raises(sqlite3.OperationalError, match="full"):
            SqliteVectorStore(old, model_id=MODEL, ranker=rank)
        assert hashes_in(old) == held
        assert (tables_of(old), meta_of(old)) == before


class TestSweeping:
    """Verify a sweep of the shared store spares what a sibling uses."""

    def _two(self, tmp_path: Path, shared: Path, **extra) -> SqliteVectorStore:
        other = index_at(tmp_path, "two", shared)
        other.add_vectors({"h2": [0.0, 1.0], "h3": [1.0, 1.0]})
        other.set_file(Path("b.py"), STAMP, [(make_chunk("g", "b.py"), "h2")])
        other.close()
        store = index_at(tmp_path, "one", shared, **extra)
        store.add_vectors({"h1": [1.0, 0.0]})
        store.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h1")])
        return store

    def test_what_a_sibling_uses_survives(self, tmp_path: Path, shared: Path) -> None:
        store = self._two(tmp_path, shared, siblings=[tmp_path / "idx" / "two.db"])
        try:
            assert store.prune_vectors() == 1
        finally:
            store.close()
        assert hashes_in(shared) == {"h1", "h2"}

    def test_a_sibling_that_is_gone_references_nothing(
        self, tmp_path: Path, shared: Path
    ) -> None:
        store = self._two(tmp_path, shared, siblings=[tmp_path / "idx" / "gone.db"])
        try:
            assert store.prune_vectors() == 2
        finally:
            store.close()
        assert hashes_in(shared) == {"h1"}

    def test_a_sibling_that_cannot_be_read_keeps_everything(
        self, tmp_path: Path, shared: Path
    ) -> None:
        junk = tmp_path / "idx" / "junk.db"
        junk.parent.mkdir(parents=True, exist_ok=True)
        junk.write_text("not a database")
        store = self._two(tmp_path, shared, siblings=[junk])
        try:
            assert store.prune_vectors() == 0
        finally:
            store.close()
        assert hashes_in(shared) == {"h1", "h2", "h3"}

    def test_a_sibling_that_cannot_be_opened_keeps_everything(
        self, tmp_path: Path, shared: Path
    ) -> None:
        """A directory where an index should be is there, and unreadable."""
        blocking = tmp_path / "idx" / "dir.db"
        blocking.mkdir(parents=True, exist_ok=True)
        store = self._two(tmp_path, shared, siblings=[blocking])
        try:
            assert store.prune_vectors() == 0
        finally:
            store.close()
        assert hashes_in(shared) == {"h1", "h2", "h3"}

    def test_a_tree_of_its_own_sweeps_as_before(self, tmp_path: Path) -> None:
        store = SqliteVectorStore(
            tmp_path / "idx" / "alone.db", model_id=MODEL, ranker=rank
        )
        store.add_vectors({"h1": [1.0, 0.0], "h2": [0.0, 1.0]})
        store.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h1")])
        try:
            assert store.prune_vectors() == 1
        finally:
            store.close()


class TestSweepingKeepsWindows:
    """A sibling that holds a window keeps the vector of that window."""

    def test_the_window_of_a_sibling_survives(
        self, tmp_path: Path, shared: Path
    ) -> None:
        other = index_at(tmp_path, "two", shared)
        other.add_vectors({"h2": [0.0, 1.0], "w2": [1.0, 1.0]})
        other.set_file(
            Path("b.md"), STAMP, [(make_chunk("g", "b.md"), "h2")], {"h2": ["w2"]}
        )
        other.close()
        store = index_at(
            tmp_path, "one", shared, siblings=[tmp_path / "idx" / "two.db"]
        )
        try:
            assert store.prune_vectors() == 0
        finally:
            store.close()
        assert hashes_in(shared) == {"h2", "w2"}

    def test_a_sibling_from_before_windows_still_counts(
        self, tmp_path: Path, shared: Path
    ) -> None:
        other = index_at(tmp_path, "two", shared)
        other.add_vectors({"h2": [0.0, 1.0]})
        other.set_file(Path("b.py"), STAMP, [(make_chunk("g", "b.py"), "h2")])
        other.close()
        db = sqlite3.connect(tmp_path / "idx" / "two.db")
        db.execute("DROP TABLE windows")
        db.commit()
        db.close()
        store = index_at(
            tmp_path, "one", shared, siblings=[tmp_path / "idx" / "two.db"]
        )
        try:
            assert store.prune_vectors() == 0
        finally:
            store.close()
        assert hashes_in(shared) == {"h2"}


class TestTheIndexOfANewerIsh:
    """An older ish dropped every table of such an index when it opened it."""

    @pytest.fixture(params=["schema_version", "vectors_version"])
    def newer(self, request, tmp_path: Path) -> Path:
        path = tmp_path / "i.db"
        with SqliteVectorStore(
            path, model_id=MODEL, root=tmp_path, ranker=rank
        ) as store:
            store.add_vectors({"h": [1.0, 0.0]})
            store.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h")])
        self._set(path, request.param, "10")
        return path

    def _set(self, path: Path, key: str, value: str) -> None:
        db = sqlite3.connect(path)
        with db:
            db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))
        db.close()

    def test_opening_it_raises_and_keeps_every_byte(
        self, newer: Path, tmp_path: Path
    ) -> None:
        before = newer.read_bytes()
        with pytest.raises(StoreTooNew) as raised:
            SqliteVectorStore(newer, model_id=MODEL, root=tmp_path, ranker=rank)
        assert str(raised.value) == (
            f"A newer ish wrote the index of {tmp_path}. Update ish to read it."
        )
        assert newer.read_bytes() == before

    def test_it_attaches_no_shared_store(self, newer: Path, shared: Path) -> None:
        with pytest.raises(StoreTooNew):
            SqliteVectorStore(newer, model_id=MODEL, shared=shared, ranker=rank)
        assert not shared.exists()

    def test_a_count_of_it_raises(self, newer: Path, tmp_path: Path) -> None:
        with pytest.raises(StoreTooNew, match=str(tmp_path)):
            count_chunks(newer)

    def test_a_record_of_it_says_so(self, newer: Path, tmp_path: Path) -> None:
        record = SqliteVectorStore.read_record(newer)
        assert record.newer is True
        assert record.identity["root"] == tmp_path

    def test_a_write_looks_again_under_the_lock(self, tmp_path: Path) -> None:
        """A newer ish makes its tables in the file that this store holds open."""
        path = tmp_path / "i.db"
        with SqliteVectorStore(path, model_id=MODEL, ranker=rank) as store:
            with store.writing():
                pass
            self._set(path, "schema_version", "10")
            with pytest.raises(StoreTooNew), store.writing():
                pytest.fail("the writer got the lock of an index that it cannot read")

    @pytest.mark.parametrize(
        "read",
        [
            lambda s: s.chunks(),
            lambda s: s.count(),
            lambda s: s.indexed_paths(),
            lambda s: s.chunk_paths(),
            lambda s: s.search([1.0, 0.0], "f", 5),
            lambda s: s.vectors(["h"]),
        ],
        ids=["chunks", "count", "indexed_paths", "chunk_paths", "search", "vectors"],
    )
    def test_each_read_of_an_open_store_looks_again(self, tmp_path: Path, read) -> None:
        """A read then gave "no such column", or rows of tables that ish cannot read."""
        path = tmp_path / "i.db"
        with SqliteVectorStore(path, model_id=MODEL, ranker=rank) as store:
            store.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h")])
            store.add_vectors({"h": [1.0, 0.0]})
            read(store)
            self._set(path, "schema_version", "10")
            with pytest.raises(StoreTooNew):
                read(store)

    def test_a_read_that_a_newer_ish_breaks_says_so(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """The newer ish makes its tables after the look, and before the read."""
        path = tmp_path / "i.db"
        with SqliteVectorStore(path, model_id=MODEL, ranker=rank) as store:
            look = store._look_at_version

            def then_newer() -> None:
                look()
                monkeypatch.setattr(store, "_look_at_version", look)
                db = sqlite3.connect(path)
                db.execute("ALTER TABLE chunks RENAME COLUMN start_line TO line")
                db.close()
                self._set(path, "schema_version", "10")

            monkeypatch.setattr(store, "_look_at_version", then_newer)
            with pytest.raises(StoreTooNew):
                store.chunks()

    def test_a_read_that_fails_for_another_reason_keeps_its_error(
        self, tmp_path: Path
    ) -> None:
        store = SqliteVectorStore(tmp_path / "i.db", model_id=MODEL, ranker=rank)
        store.close()
        with pytest.raises(sqlite3.ProgrammingError):
            store.count()

    def test_a_close_leaves_the_matrix_file_of_the_newer_ish(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "i.db"
        with SqliteVectorStore(path, model_id=MODEL, ranker=rank) as store:
            store.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h")])
            store.add_vectors({"h": [1.0, 0.0]})
            self._set(path, "schema_version", "10")
        assert not list(tmp_path.glob(f"*{MATRIX_SUFFIX}"))

    @pytest.mark.parametrize("version", ["3", MIGRATES_FROM, None])
    def test_a_newer_ish_that_builds_during_the_open_keeps_its_tables(
        self, tmp_path: Path, monkeypatch, version: str | None
    ) -> None:
        """The open read the version, and then dropped what the newer ish made."""
        path = tmp_path / "i.db"
        if version is not None:
            SqliteVectorStore(path, model_id=MODEL, ranker=rank).close()
            self._set(path, "schema_version", version)
        prepare = SqliteVectorStore._prepare

        def after_the_newer(store: SqliteVectorStore, held) -> None:
            db = sqlite3.connect(path)
            db.execute("CREATE TABLE IF NOT EXISTS meta (key PRIMARY KEY, value)")
            db.execute("CREATE TABLE of_the_newer (x)")
            db.close()
            self._set(path, "schema_version", "10")
            prepare(store, held)

        monkeypatch.setattr(SqliteVectorStore, "_prepare", after_the_newer)
        tables = tables_of(path) if version is not None else {"meta"}
        with pytest.raises(StoreTooNew):
            SqliteVectorStore(path, model_id=MODEL, ranker=rank)
        assert tables_of(path) == tables | {"of_the_newer"}
        assert meta_of(path)["schema_version"] == "10"

    def test_two_first_builds_at_once_keep_the_first(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """The second one found a table that its look had not seen."""
        path = tmp_path / "i.db"
        prepare = SqliteVectorStore._prepare

        def after_another(store: SqliteVectorStore, held) -> None:
            monkeypatch.setattr(SqliteVectorStore, "_prepare", prepare)
            with SqliteVectorStore(path, model_id=MODEL, ranker=rank) as other:
                other.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h")])
            prepare(store, held)

        monkeypatch.setattr(SqliteVectorStore, "_prepare", after_another)
        with SqliteVectorStore(path, model_id=MODEL, ranker=rank) as store:
            assert store.count() == 1

    def test_a_rebuild_that_stops_leaves_the_old_index(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """A reader in between saw an index with half of its tables."""
        path = tmp_path / "i.db"
        with SqliteVectorStore(path, model_id=MODEL, ranker=rank) as store:
            store.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h")])
        self._set(path, "schema_version", "3")
        before = tables_of(path), meta_of(path)

        def stop(store: SqliteVectorStore) -> None:
            raise KeyboardInterrupt

        monkeypatch.setattr(SqliteVectorStore, "_record_shared", stop)
        with pytest.raises(KeyboardInterrupt):
            SqliteVectorStore(path, model_id=MODEL, ranker=rank)
        assert (tables_of(path), meta_of(path)) == before

    def test_a_first_build_waits_for_no_writer_of_the_shared_store(
        self, tmp_path: Path, shared: Path
    ) -> None:
        """A sibling that embeds writes there, and a sweep can take long."""
        SqliteVectorStore(
            tmp_path / "one.db", model_id=MODEL, shared=shared, ranker=rank
        ).close()
        writer = sqlite3.connect(shared)
        writer.execute("BEGIN IMMEDIATE")
        try:
            with SqliteVectorStore(
                tmp_path / "two.db", model_id=MODEL, shared=shared, ranker=rank
            ) as store:
                assert store.count() == 0
        finally:
            writer.close()

    @pytest.mark.parametrize("version", ["next", "", "4"])
    def test_a_version_that_is_no_higher_number_is_built_again(
        self, tmp_path: Path, version: str
    ) -> None:
        path = tmp_path / "i.db"
        SqliteVectorStore(path, model_id=MODEL, ranker=rank).close()
        self._set(path, "schema_version", version)
        SqliteVectorStore(path, model_id=MODEL, ranker=rank).close()
        assert meta_of(path)["schema_version"] == SCHEMA_VERSION

    def test_a_sweep_keeps_every_vector_that_it_may_name(
        self, tmp_path: Path, shared: Path
    ) -> None:
        mine, other = tmp_path / "mine.db", tmp_path / "other.db"
        SqliteVectorStore(other, model_id=MODEL, shared=shared, ranker=rank).close()
        self._set(other, "schema_version", "10")
        with SqliteVectorStore(
            mine, model_id=MODEL, shared=shared, siblings=[other], ranker=rank
        ) as store:
            store.add_vectors({"h": [1.0, 0.0]})
            assert store.prune_vectors() == 0
        assert hashes_in(shared) == {"h"}

    def test_the_words_of_a_newer_ish_stay(self, tmp_path: Path) -> None:
        """Two releases wrote the words of every name again in turn."""
        path = tmp_path / "i.db"
        with SqliteVectorStore(path, model_id=MODEL, ranker=rank) as store:
            store.set_file(Path("a.py"), STAMP, [(make_chunk("f\u00f8r"), "h")])
            store.renew_words()
            self._set(path, "words_version", "10")
            before = meta_of(path)
            store.renew_words()
        assert meta_of(path) == before

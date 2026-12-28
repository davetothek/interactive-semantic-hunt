"""Test the reader of an index, which changes nothing and needs no right to."""

import os
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from ish.adapters.vector_store.sqlite import (
    MATRIX_SUFFIX,
    SqliteReader,
    SqliteVectorStore,
)
from ish.adapters.vector_store.sqlite import _open as open_module
from ish.adapters.vector_store.sqlite.reader import READS
from ish.application.ports.vector_store import (
    StoreBusy,
    StoreTooNew,
    StoreTooOld,
    StoreUnreadable,
    StoreUnwritable,
    VectorReader,
)
from ish.application.ranking import rank
from ish.domain.chunk import Chunk
from ish.domain.stamp import FileStamp
from tests.read_only import contents, needs_modes, read_only

NEAR = [1.0, 0.0]


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    folder = tmp_path / "index"
    folder.mkdir()
    return folder / "tree.db"


@pytest.fixture(params=["alone", "shared"])
def shared(request, db_path) -> Path | None:
    """The store of the vectors, beside the index or in it."""
    return db_path.with_name("vectors.db") if request.param == "shared" else None


def writer(db_path: Path, shared: Path | None = None) -> SqliteVectorStore:
    return SqliteVectorStore(
        db_path, model_id="m", root=Path("/t"), shared=shared, ranker=rank
    )


def reader(db_path: Path, shared: Path | None = None) -> SqliteReader:
    return SqliteReader(
        db_path, model_id="m", root=Path("/t"), shared=shared, ranker=rank
    )


def put(store: SqliteVectorStore, name: str) -> None:
    """Store a file with one chunk, called *name*, and its vector."""
    path = Path(f"/t/{name}.py")
    chunk = Chunk(path, "", "function", "python", name, 1, 2)
    store.add_vectors({f"hash of {name}": NEAR})
    store.set_file(path, FileStamp(mtime_ns=1, size=1), [(chunk, f"hash of {name}")])


def found(store: VectorReader, **options) -> set[str | None]:
    """Return the names that a search gives, once each listing agrees with it."""
    names = {chunk.symbol for chunk, _score in store.search(NEAR, "", 50, **options)}
    if not options:
        assert {chunk.symbol for chunk in store.chunks()} == names
        assert store.count() == len(store.chunk_paths()) == len(names)
    return names


@pytest.fixture()
def filled(db_path, shared) -> Path:
    """An index with the chunk ``one``, which nobody has open."""
    with writer(db_path, shared) as store:
        put(store, "one")
    return db_path


class TestAReadChangesNothing:
    @pytest.mark.parametrize("matrix", [True, False], ids=["matrix", "no-matrix"])
    def test_no_file_changes_and_none_is_made(self, filled, shared, matrix) -> None:
        if not matrix:
            filled.with_name(filled.name + MATRIX_SUFFIX).unlink()
        before = contents(filled.parent)
        with reader(filled, shared) as store:
            assert found(store) == {"one"}
        assert contents(filled.parent) == before

    def test_the_index_names_its_shared_store(self, filled) -> None:
        with reader(filled) as store:
            assert found(store) == {"one"}

    def test_a_shared_store_that_nobody_made_reads_as_empty(self, db_path) -> None:
        """A person can delete the store. A refresh then fills a new one."""
        with writer(db_path) as store:
            put(store, "one")
        db_path.with_name(db_path.name + MATRIX_SUFFIX).unlink()
        missing = db_path.with_name("vectors.db")
        with reader(db_path, missing) as store:
            assert store.search(NEAR, "", 5) == []
            assert store.count() == 1
            assert not missing.exists()
            # The refresh comes while the reader is open.
            with writer(db_path, missing) as other:
                put(other, "one")
                # The writer has made no matrix file yet, which holds them too.
                assert found(store) == {"one"}

    def test_a_missing_index_is_gone_and_makes_no_file(self, db_path) -> None:
        """A forget can come between the listing of the indexes and the open."""
        with pytest.raises(StoreBusy, match="is gone"):
            reader(db_path)
        assert not list(db_path.parent.iterdir())


class TestTheTablesOfAnotherIsh:
    @pytest.mark.parametrize(
        ("statement", "error"),
        [
            ("UPDATE meta SET value = '4' WHERE key = 'schema_version'", StoreTooOld),
            ("DELETE FROM meta", StoreTooOld),
            ("ALTER TABLE chunks DROP COLUMN place", StoreTooOld),
            ("DROP TABLE windows", StoreTooOld),
            ("UPDATE meta SET value = '99' WHERE key = 'schema_version'", StoreTooNew),
        ],
    )
    def test_the_reader_says_which_and_changes_nothing(
        self, filled, shared, statement, error
    ) -> None:
        db = sqlite3.connect(filled)
        with db:
            db.execute(statement)
        db.close()
        before = contents(filled.parent)
        with pytest.raises(error) as raised:
            reader(filled, shared)
        assert list(raised.value.reasons) == [Path("/t")]
        assert contents(filled.parent) == before

    def test_a_file_with_no_tables_is_the_work_of_no_older_ish(
        self, db_path, shared
    ) -> None:
        """A program makes the file of an index before its tables."""
        db_path.touch()
        with pytest.raises(StoreUnreadable, match="has no tables yet") as raised:
            reader(db_path, shared)
        assert not isinstance(raised.value, StoreTooOld)
        assert list(raised.value.reasons) == [Path("/t")]

    def test_the_index_of_no_tree_is_named_by_its_file(self, filled) -> None:
        db = sqlite3.connect(filled)
        with db:
            db.execute("DELETE FROM meta")
        db.close()
        with pytest.raises(StoreTooOld) as raised:
            SqliteReader(filled, model_id="m", ranker=rank)
        assert list(raised.value.reasons) == [filled]

    def test_a_writer_converts_it_and_the_reader_then_reads_it(
        self, filled, shared
    ) -> None:
        db = sqlite3.connect(filled)
        with db:
            db.execute("ALTER TABLE chunks DROP COLUMN place")
        db.close()
        writer(filled, shared).close()
        with reader(filled, shared) as store:
            assert found(store) == {"one"}


class TestAWriterThatHoldsTheIndex:
    @pytest.fixture(autouse=True)
    def at_once(self, monkeypatch) -> None:
        monkeypatch.setattr(open_module, "BUSY_SECONDS", 0.0)

    @pytest.mark.parametrize("before", ["_open", "_meta", "_refuse_newer"])
    def test_the_reader_says_that_it_is_busy(
        self, filled, shared, before, monkeypatch
    ) -> None:
        """The lock can come before the first look at the file, or after it."""
        db = sqlite3.connect(filled)
        db.execute("PRAGMA journal_mode = DELETE")
        step = getattr(SqliteReader, before)

        def locked(self, *args):
            db.execute("BEGIN EXCLUSIVE")
            return step(self, *args)

        monkeypatch.setattr(SqliteReader, before, locked)
        try:
            with pytest.raises(StoreBusy, match="holds the index"):
                reader(filled, shared)
        finally:
            db.close()


class TestAnotherProcessThatWrites:
    def test_the_reader_stays_right(self, filled, shared) -> None:
        with reader(filled, shared) as store, writer(filled, shared) as other:
            assert found(store) == {"one"}
            put(other, "two")
            assert found(store) == {"one", "two"}
            other.remove_files([Path("/t/one.py")])
            assert found(store) == {"two"}
            other.prune_vectors()
            put(other, "one")
            other._db.execute("VACUUM main")
            assert found(store) == {"one", "two"}
        with reader(filled, shared) as store:
            assert found(store) == {"one", "two"}

    def test_a_newer_ish_that_takes_the_index_is_named(self, filled, shared) -> None:
        with reader(filled, shared) as store:
            assert found(store) == {"one"}
            db = sqlite3.connect(filled)
            with db:
                db.execute("UPDATE meta SET value = '99' WHERE key = 'schema_version'")
            db.close()
            with pytest.raises(StoreTooNew):
                store.count()


@needs_modes
class TestADirectoryThatThisProcessMayNotWrite:
    @pytest.fixture()
    def fixed(self, filled) -> Iterator[Path]:
        with read_only(filled.parent):
            yield filled

    def test_the_writer_says_so(self, fixed, shared) -> None:
        with pytest.raises(StoreUnwritable, match="Cannot write the index of /t in"):
            writer(fixed, shared)

    def test_the_reader_reads_and_closes_nothing_between_reads(
        self, fixed, shared
    ) -> None:
        before = contents(fixed.parent)
        with reader(fixed, shared) as store:
            db = store._db
            assert found(store) == found(store) == {"one"}
            assert store._db is db
        assert contents(fixed.parent) == before
        assert not list(fixed.parent.glob("*-wal"))

    @pytest.mark.parametrize("cause", ["wal", "mode"])
    def test_a_file_that_does_not_open_is_named(self, fixed, shared, cause) -> None:
        """Commits wait in a WAL file that SQLite cannot use, or nobody may read."""
        fixed.parent.chmod(0o755)
        fixed.with_name(fixed.name + "-wal").write_bytes(b"")
        if cause == "mode":
            fixed.chmod(0)
        fixed.parent.chmod(0o555)
        with pytest.raises(StoreUnreadable, match="cannot read the index") as said:
            reader(fixed, shared)
        assert f"read and write {fixed} and its directory" in str(said.value)
        assert list(said.value.reasons) == [Path("/t")]

    @staticmethod
    def once(change: Callable[[], None]) -> Callable[[Chunk], bool]:
        """Return a filter that keeps each chunk, and calls *change* at the first."""
        waiting = [change]

        def keep(_chunk: Chunk) -> bool:
            if waiting:
                waiting.pop()()
            return True

        return keep

    @pytest.mark.parametrize("closed", [True, False], ids=["changed", "wal"])
    def test_a_write_during_a_read_gives_a_second_read(
        self, fixed, shared, closed
    ) -> None:
        """A writer that closes changes the file. One that stays has a WAL file."""
        others: list[SqliteVectorStore] = []

        def write() -> None:
            fixed.parent.chmod(0o755)
            others.append(writer(fixed, shared))
            put(others[0], "two")
            if closed:
                others[0].close()
            fixed.parent.chmod(0o555)

        with reader(fixed, shared) as store:
            assert found(store, keep=self.once(write)) == {"one", "two"}
            assert found(store) == {"one", "two"}
        others[0].close()

    def test_a_write_between_two_reads_is_seen(self, fixed, shared) -> None:
        with reader(fixed, shared) as store:
            assert found(store) == {"one"}
            fixed.parent.chmod(0o755)
            with writer(fixed, shared) as other:
                put(other, "two")
            fixed.parent.chmod(0o555)
            assert found(store) == {"one", "two"}

    def test_an_error_of_a_read_that_a_write_mixed_up_gives_a_second_read(
        self, fixed, shared
    ) -> None:
        def mixed() -> None:
            os.utime(fixed, ns=(1, 1))
            raise sqlite3.DatabaseError("database disk image is malformed")

        with reader(fixed, shared) as store:
            assert found(store, keep=self.once(mixed)) == {"one"}

    def test_an_error_with_no_write_is_that_error(self, fixed, shared) -> None:
        def broken() -> None:
            raise sqlite3.DatabaseError("database disk image is malformed")

        with (
            reader(fixed, shared) as store,
            pytest.raises(sqlite3.DatabaseError, match="malformed"),
        ):
            found(store, keep=self.once(broken))

    def test_a_file_that_changes_during_each_read_is_busy(self, fixed, shared) -> None:
        times = iter(range(1, 100))

        def keep(_chunk: Chunk) -> bool:
            at = next(times)
            os.utime(fixed, ns=(at, at))
            return True

        with reader(fixed, shared) as store:
            with pytest.raises(StoreBusy, match="again and again"):
                found(store, keep=keep)
            assert next(times) == READS + 1
            assert found(store) == {"one"}

    def test_an_index_that_goes_and_comes_back_is_read_again(
        self, fixed, shared
    ) -> None:
        with reader(fixed, shared) as store:
            fixed.parent.chmod(0o755)
            fixed.rename(fixed.with_suffix(".away"))
            fixed.parent.chmod(0o555)
            for _read in range(2):
                with pytest.raises(StoreBusy, match="is gone"):
                    store.count()
            fixed.parent.chmod(0o755)
            fixed.with_suffix(".away").rename(fixed)
            fixed.parent.chmod(0o555)
            assert found(store) == {"one"}

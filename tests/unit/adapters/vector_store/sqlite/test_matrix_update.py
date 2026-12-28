"""Test the matrix a store brings up to date from the rows that changed.

After one changed file, a query read every vector again: 338 ms on
50,000 chunks, where an update from the rows that changed takes 75 ms.
An update is right only when it gives the matrix a read of every blob
gives, row for row and bit for bit. These tests compare the two.
"""

import json
import os
import random
import sqlite3
import subprocess
import sys
from pathlib import Path

import numpy
import pytest

from ish.adapters.vector_store.sqlite import (
    FORMAT_1_SUFFIX,
    MATRIX_SUFFIX,
    SqliteVectorStore,
    _matrix,
)
from ish.adapters.vector_store.sqlite import store as store_module
from ish.application.ranking import rank
from ish.domain.chunk import Chunk
from ish.domain.stamp import FileStamp

STAMP = FileStamp(mtime_ns=1, size=1)
MODEL = "model-a"
WIDTH = 4


def make_chunk(path: str, line: int) -> Chunk:
    return Chunk(
        path=Path(path),
        text="",
        kind="function",
        language="python",
        symbol=f"s{line}",
        start_line=line,
        end_line=line + 1,
    )


def open_store(db_path: Path, **options) -> SqliteVectorStore:
    return SqliteVectorStore(db_path, model_id=MODEL, ranker=rank, **options)


# The read of every blob, apart from the count that ``Counted`` keeps.
READ = SqliteVectorStore._read


def from_blobs(store: SqliteVectorStore, width: int = WIDTH):
    """Return the matrix a read of every blob gives, in the connection of *store*."""
    return READ(store, width)


def results(store: SqliteVectorStore, query: list[float], limit: int):
    return [
        (match.chunk.path, match.chunk.start_line, match.score)
        for match in store.search(query, limit=limit)
    ]


def assert_as_from_blobs(store: SqliteVectorStore, queries, limit: int = 7) -> None:
    """Assert that the matrix and the answers of *store* are those of the blobs."""
    identifiers, vectors = store._scored_matrix(WIDTH)
    expected = from_blobs(store)
    assert numpy.array_equal(numpy.asarray(identifiers), expected.identifiers)
    assert numpy.array_equal(numpy.asarray(vectors), expected.vectors)

    got = [results(store, query, limit) for query in queries]
    held = store._matrix_cache
    assert held is not None
    store._matrix_cache = held._replace(matrix=expected)
    try:
        want = [results(store, query, limit) for query in queries]
    finally:
        store._matrix_cache = held
    assert got == want


class Counted:
    """Count the updates and the reads of every blob of all stores."""

    def __init__(self, monkeypatch) -> None:
        self.updates = 0
        self.reads = 0
        updated = store_module.SqliteVectorStore._updated
        read = store_module.SqliteVectorStore._read

        def count_update(store, held, width):
            self.updates += 1
            return updated(store, held, width)

        def count_read(store, width):
            self.reads += 1
            return read(store, width)

        monkeypatch.setattr(store_module.SqliteVectorStore, "_updated", count_update)
        monkeypatch.setattr(store_module.SqliteVectorStore, "_read", count_read)


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "index" / "tree.db"


@pytest.fixture()
def counted(monkeypatch) -> Counted:
    return Counted(monkeypatch)


class Writes:
    """Write a random sequence to an index, through two connections."""

    def __init__(self, db_path: Path, seed: int, monkeypatch) -> None:
        self.db_path = db_path
        self.random = random.Random(seed)
        self.monkeypatch = monkeypatch
        self.held = open_store(db_path)
        self.other = open_store(db_path)
        self.files = [f"/t/f{number}.py" for number in range(12)]
        # Few hashes, so files share them, and a hash comes back after a
        # prune. A few hashes share one vector, so scores tie.
        self.hashes = [f"h{number}" for number in range(40)]
        self.versions = 0

    def vector(self) -> list[float]:
        if self.random.random() < 0.2:
            return [1.0, 0.0, 0.0, 0.0]
        return [self.random.uniform(-1.0, 1.0) for _ in range(WIDTH)]

    def writer(self) -> SqliteVectorStore:
        return self.random.choice((self.held, self.other))

    def set_file(self) -> None:
        store = self.writer()
        path = self.random.choice(self.files)
        digests = self.random.choices(self.hashes, k=self.random.randint(0, 6))
        windows = {
            digest: self.random.sample(self.hashes, 2)
            for digest in digests
            if self.random.random() < 0.3
        }
        # Most hashes get a vector first. A few chunks wait for theirs.
        named = {*digests, *(w for found in windows.values() for w in found)}
        store.add_vectors(
            {digest: self.vector() for digest in named if self.random.random() < 0.9}
        )
        store.set_file(
            Path(path),
            STAMP,
            [(make_chunk(path, line + 1), d) for line, d in enumerate(digests)],
            windows,
        )

    def remove(self) -> None:
        self.writer().remove_files(self.random.sample([Path(f) for f in self.files], 3))

    def add_vectors(self) -> None:
        sample = self.random.sample(self.hashes, 5)
        self.writer().add_vectors({digest: self.vector() for digest in sample})

    def prune(self) -> None:
        self.writer().prune_vectors()

    def forget(self) -> None:
        self.writer().forget_stamps([Path(self.random.choice(self.files))])

    def clear(self) -> None:
        self.writer().clear()

    def vacuum(self) -> None:
        db = sqlite3.connect(self.db_path)
        db.execute("VACUUM")
        db.close()

    def rebuild(self) -> None:
        """Open the index under another schema, and sometimes other vectors."""
        self.versions += 1
        self.monkeypatch.setattr(store_module, "SCHEMA_VERSION", f"v{self.versions}")
        if self.random.random() < 0.5:
            self.monkeypatch.setattr(
                store_module, "VECTORS_VERSION", f"v{self.versions}"
            )
        open_store(self.db_path).close()

    def reopen(self) -> None:
        """Close the store under test, so a new one starts from the file."""
        self.held.close()
        self.held = open_store(self.db_path)

    def step(self) -> None:
        action = self.random.choices(
            [
                self.set_file,
                self.remove,
                self.add_vectors,
                self.prune,
                self.forget,
                self.clear,
                self.vacuum,
                self.rebuild,
                self.reopen,
            ],
            weights=[30, 6, 6, 3, 3, 1, 1, 1, 3],
        )[0]
        action()

    def queries(self) -> list[list[float]]:
        return [self.vector() for _ in range(3)]

    def close(self) -> None:
        self.held.close()
        self.other.close()


class TestAnUpdateGivesTheMatrixOfTheBlobs:
    """Compare the updated matrix with a read of every blob, after random writes."""

    @pytest.mark.parametrize("seed", range(12))
    def test_random_sequences_of_writes(
        self, db_path: Path, seed: int, monkeypatch, counted: Counted
    ) -> None:
        sequence = Writes(db_path, seed, monkeypatch)
        try:
            for _step in range(40):
                sequence.step()
                assert_as_from_blobs(sequence.held, sequence.queries())
        finally:
            sequence.close()
        # The comparison proves nothing if every query read the blobs.
        assert counted.updates >= 10

    def test_a_reader_that_started_from_the_file_updates(
        self, db_path: Path, counted: Counted
    ) -> None:
        """The file carries the hash of each row, so a mapped matrix updates too."""
        writer = open_store(db_path)
        writer.add_vectors({"h1": [1.0, 0.0, 0.0, 0.0], "h2": [0.0, 1.0, 0.0, 0.0]})
        writer.set_file(Path("/t/a.py"), STAMP, [(make_chunk("/t/a.py", 1), "h1")])
        writer.close()

        reader = open_store(db_path)
        writer = open_store(db_path)
        try:
            assert isinstance(reader._scored_matrix(WIDTH)[1], numpy.memmap)
            writer.set_file(Path("/t/b.py"), STAMP, [(make_chunk("/t/b.py", 1), "h2")])
            assert_as_from_blobs(reader, [[0.0, 1.0, 0.0, 0.0]])
            assert counted.updates == 1
        finally:
            writer.close()
            reader.close()


class TestAnUpdateAcrossProcesses:
    """Verify an update after a write by another process."""

    def test_a_write_by_another_process(self, db_path: Path, counted: Counted) -> None:
        store = open_store(db_path)
        store.add_vectors({"h1": [1.0, 0.0, 0.0, 0.0]})
        store.set_file(Path("/t/a.py"), STAMP, [(make_chunk("/t/a.py", 1), "h1")])
        try:
            store._scored_matrix(WIDTH)
            # The other process leaves without a close, so no file of its
            # own answers the query, as during an index run.
            script = (
                "import os, sys\n"
                "from pathlib import Path\n"
                "from ish.adapters.vector_store.sqlite import SqliteVectorStore\n"
                "from ish.application.ranking import rank\n"
                "from ish.domain.chunk import Chunk\n"
                "from ish.domain.stamp import FileStamp\n"
                "store = SqliteVectorStore(Path(sys.argv[1]), model_id='model-a',"
                " ranker=rank)\n"
                "store.add_vectors({'h2': [0.0, 1.0, 0.0, 0.0],"
                " 'h3': [0.0, 0.0, 1.0, 0.0]})\n"
                "def chunk(path, line):\n"
                "    return Chunk(path=Path(path), text='', kind='function',"
                " language='python', symbol='s', start_line=line, end_line=line)\n"
                "store.set_file(Path('/t/b.py'), FileStamp(1, 1),"
                " [(chunk('/t/b.py', 1), 'h2'), (chunk('/t/b.py', 5), 'h1')],"
                " {'h2': ['h3']})\n"
                "store.remove_files([Path('/t/a.py')])\n"
                "os._exit(0)\n"
            )
            subprocess.run(
                [sys.executable, "-c", script, str(db_path)], check=True, timeout=60
            )
            assert_as_from_blobs(store, [[0.0, 0.0, 1.0, 0.0], [1.0, 1.0, 0.0, 0.0]])
            assert counted.updates == 1
            assert counted.reads == 1
        finally:
            store.close()


def held_with(db_path: Path, vectors: dict[str, list[float]]) -> SqliteVectorStore:
    """Open a store with one chunk for each of *vectors*, its matrix held."""
    store = open_store(db_path)
    store.add_vectors(vectors)
    store.set_file(
        Path("/t/a.py"),
        STAMP,
        [(make_chunk("/t/a.py", line), digest) for line, digest in enumerate(vectors)],
    )
    store._scored_matrix(WIDTH)
    return store


class TestWhatAnUpdateTrusts:
    """Verify a store reads every blob when it cannot prove its rows."""

    def test_a_stored_vector_is_kept(self, db_path: Path) -> None:
        """A hash names one vector, so a second one for it changes nothing."""
        store = open_store(db_path)
        try:
            store.add_vectors({"h1": [1.0, 0.0, 0.0, 0.0]})
            store.add_vectors({"h1": [0.0, 1.0, 0.0, 0.0]})
            assert list(store.vectors(["h1"])["h1"]) == [1.0, 0.0, 0.0, 0.0]
        finally:
            store.close()

    def test_a_hash_that_comes_back_after_a_prune(
        self, db_path: Path, counted: Counted
    ) -> None:
        """A pruned hash can come back with another vector. Read the blobs."""
        store = held_with(db_path, {"h1": [1.0, 0.0, 0.0, 0.0]})
        try:
            store.remove_files([Path("/t/a.py")])
            store.prune_vectors()
            store.add_vectors({"h1": [0.0, 1.0, 0.0, 0.0]})
            store.set_file(Path("/t/a.py"), STAMP, [(make_chunk("/t/a.py", 1), "h1")])
            assert_as_from_blobs(store, [[0.0, 1.0, 0.0, 0.0]])
            assert counted.updates == 0
            assert store.search([0.0, 1.0, 0.0, 0.0], limit=1)[0].score == 1.0
        finally:
            store.close()

    def test_each_prune_is_counted(self, db_path: Path, counted: Counted) -> None:
        """A matrix read after one prune must still see the next one."""
        store = held_with(db_path, {"h1": [1.0, 0.0, 0.0, 0.0]})
        try:
            store.prune_vectors()
            assert store._proof()[1] == 1
            store.set_file(Path("/t/b.py"), STAMP, [(make_chunk("/t/b.py", 1), "h1")])
            store._scored_matrix(WIDTH)
            store.remove_files([Path("/t/a.py"), Path("/t/b.py")])
            store.prune_vectors()
            assert store._proof()[1] == 2
            store.add_vectors({"h1": [0.0, 1.0, 0.0, 0.0]})
            store.set_file(Path("/t/a.py"), STAMP, [(make_chunk("/t/a.py", 1), "h1")])
            assert_as_from_blobs(store, [[0.0, 1.0, 0.0, 0.0]])
            assert counted.updates == 0
        finally:
            store.close()

    def test_a_prune_is_counted_beside_the_shared_vectors(self, tmp_path: Path) -> None:
        """A sibling prunes the shared store, and every index reads the count."""
        shared = tmp_path / "idx" / "vectors.db"
        first = open_store(tmp_path / "idx" / "one.db", shared=shared)
        sibling = open_store(tmp_path / "idx" / "two.db", shared=shared)
        try:
            before = first._proof()
            sibling.prune_vectors()
            assert first._proof()[1] == before[1] + 1
        finally:
            sibling.close()
            first.close()

    def test_a_table_made_again_reads_the_blobs(
        self, db_path: Path, counted: Counted, monkeypatch
    ) -> None:
        """Vectors of another version come back with other values."""
        store = held_with(db_path, {"h1": [1.0, 0.0, 0.0, 0.0]})
        try:
            monkeypatch.setattr(store_module, "SCHEMA_VERSION", "new")
            monkeypatch.setattr(store_module, "VECTORS_VERSION", "new")
            open_store(db_path).close()
            store.add_vectors({"h1": [0.0, 1.0, 0.0, 0.0]})
            store.set_file(Path("/t/a.py"), STAMP, [(make_chunk("/t/a.py", 1), "h1")])
            assert_as_from_blobs(store, [[0.0, 1.0, 0.0, 0.0]])
            assert counted.updates == 0
        finally:
            store.close()

    def test_a_vacuum_reads_the_blobs(self, db_path: Path, counted: Counted) -> None:
        store = held_with(db_path, {"h1": [1.0, 0.0, 0.0, 0.0]})
        try:
            db = sqlite3.connect(db_path)
            db.execute("VACUUM")
            db.close()
            store.set_file(Path("/t/b.py"), STAMP, [(make_chunk("/t/b.py", 1), "h1")])
            assert_as_from_blobs(store, [[1.0, 0.0, 0.0, 0.0]])
            assert counted.updates == 0
        finally:
            store.close()

    def test_another_width_reads_the_blobs(self, db_path: Path) -> None:
        store = held_with(db_path, {"h1": [1.0, 0.0, 0.0, 0.0]})
        try:
            store.set_file(Path("/t/b.py"), STAMP, [(make_chunk("/t/b.py", 1), "h1")])
            with pytest.raises(ValueError, match="4-dimension"):
                store._scored_matrix(2)
        finally:
            store.close()

    def test_a_new_vector_of_another_width_is_refused(self, db_path: Path) -> None:
        store = held_with(db_path, {"h1": [1.0, 0.0, 0.0, 0.0]})
        try:
            store.add_vectors({"h2": [1.0, 0.0]})
            store.set_file(Path("/t/b.py"), STAMP, [(make_chunk("/t/b.py", 1), "h2")])
            with pytest.raises(ValueError, match="2-dimension"):
                store._scored_matrix(WIDTH)
        finally:
            store.close()

    def test_a_replaced_index_file(self, db_path: Path) -> None:
        """A store reads the file it opened, and a new store reads the new one."""
        store = held_with(db_path, {"h1": [1.0, 0.0, 0.0, 0.0]})
        try:
            for suffix in ("", "-wal", "-shm", MATRIX_SUFFIX):
                db_path.with_name(db_path.name + suffix).unlink(missing_ok=True)
            replaced = held_with(db_path, {"h2": [0.0, 1.0, 0.0, 0.0]})
            store.set_file(Path("/t/b.py"), STAMP, [(make_chunk("/t/b.py", 1), "h1")])
            replaced.set_file(
                Path("/t/b.py"), STAMP, [(make_chunk("/t/b.py", 1), "h2")]
            )
            assert_as_from_blobs(store, [[1.0, 0.0, 0.0, 0.0]])
            assert_as_from_blobs(replaced, [[0.0, 1.0, 0.0, 0.0]])
            replaced.close()
        finally:
            store.close()


class TestAnUpdateWritesNothing:
    """Verify an update reads, and leaves the index and the file alone."""

    def test_the_index_does_not_move(self, db_path: Path, counted: Counted) -> None:
        store = held_with(db_path, {"h1": [1.0, 0.0, 0.0, 0.0]})
        other = open_store(db_path)
        watcher = sqlite3.connect(db_path)
        try:
            other.set_file(Path("/t/b.py"), STAMP, [(make_chunk("/t/b.py", 1), "h1")])
            before = watcher.execute("PRAGMA data_version").fetchone()[0]
            store._scored_matrix(WIDTH)
            assert counted.updates == 1
            assert watcher.execute("PRAGMA data_version").fetchone()[0] == before
        finally:
            watcher.close()
            other.close()
            store.close()

    def test_the_file_waits_for_close(self, db_path: Path, counted: Counted) -> None:
        """A write of the whole file costs more than the update itself."""
        writer = held_with(db_path, {"h1": [1.0, 0.0, 0.0, 0.0]})
        writer.close()
        matrix = db_path.with_name(db_path.name + MATRIX_SUFFIX)

        reader = open_store(db_path)
        other = open_store(db_path)
        try:
            reader._scored_matrix(WIDTH)
            other.set_file(Path("/t/b.py"), STAMP, [(make_chunk("/t/b.py", 1), "h1")])
            written = matrix.stat().st_mtime_ns, matrix.stat().st_ino
            reader._scored_matrix(WIDTH)
            assert counted.updates == 1
            assert (matrix.stat().st_mtime_ns, matrix.stat().st_ino) == written
        finally:
            other.close()
            reader.close()

        fresh = open_store(db_path)
        try:
            assert isinstance(fresh._scored_matrix(WIDTH)[1], numpy.memmap)
            assert_as_from_blobs(fresh, [[1.0, 0.0, 0.0, 0.0]])
        finally:
            fresh.close()

    def test_a_reader_writes_the_file_as_it_closes(
        self, db_path: Path, counted: Counted
    ) -> None:
        """The writer stays open, so only the reader can leave the file current."""
        held_with(db_path, {"h1": [1.0, 0.0, 0.0, 0.0]}).close()
        reader = open_store(db_path)
        writer = open_store(db_path)
        try:
            reader._scored_matrix(WIDTH)
            writer.set_file(Path("/t/b.py"), STAMP, [(make_chunk("/t/b.py", 1), "h1")])
            reader._scored_matrix(WIDTH)
            assert counted.updates == 1
            reader.close()

            fresh = open_store(db_path)
            try:
                assert isinstance(fresh._scored_matrix(WIDTH)[1], numpy.memmap)
                assert_as_from_blobs(fresh, [[1.0, 0.0, 0.0, 0.0]])
            finally:
                fresh.close()
        finally:
            writer.close()

    def test_a_reader_leaves_a_stale_matrix_alone_at_close(self, db_path: Path) -> None:
        writer = held_with(db_path, {"h1": [1.0, 0.0, 0.0, 0.0]})
        writer.close()
        reader = open_store(db_path)
        other = open_store(db_path)
        try:
            reader._scored_matrix(WIDTH)
            other.set_file(Path("/t/b.py"), STAMP, [(make_chunk("/t/b.py", 1), "h1")])
            reader._scored_matrix(WIDTH)
            other.set_file(Path("/t/c.py"), STAMP, [(make_chunk("/t/c.py", 1), "h1")])
            saved = reader._matrix_file.saved
            reader.close()
            assert reader._matrix_file.saved == saved
        finally:
            other.close()


class TestAWriterUpdatesAtClose:
    """Verify a store that wrote brings its matrix up to date as it closes."""

    def test_the_file_matches_the_blobs(self, db_path: Path, counted: Counted) -> None:
        store = held_with(db_path, {"h1": [1.0, 0.0, 0.0, 0.0]})
        store.add_vectors({"h2": [0.0, 1.0, 0.0, 0.0]})
        store.set_file(Path("/t/b.py"), STAMP, [(make_chunk("/t/b.py", 1), "h2")])
        store.close()
        assert counted.updates == 1

        reader = open_store(db_path)
        try:
            assert isinstance(reader._scored_matrix(WIDTH)[1], numpy.memmap)
            assert_as_from_blobs(reader, [[0.0, 1.0, 0.0, 0.0]])
        finally:
            reader.close()

    def test_a_new_vector_of_another_width_leaves_no_file(self, db_path: Path) -> None:
        store = held_with(db_path, {"h1": [1.0, 0.0, 0.0, 0.0]})
        store.add_vectors({"h2": [1.0, 0.0]})
        store.set_file(Path("/t/b.py"), STAMP, [(make_chunk("/t/b.py", 1), "h2")])
        store.close()
        assert not db_path.with_name(db_path.name + MATRIX_SUFFIX).exists()


class TestTheHashesInTheFile:
    """Verify the file holds the hash of each row, and is read past without them."""

    def test_a_hash_that_ends_with_a_nul_leaves_no_file(self, db_path: Path) -> None:
        held_with(db_path, {"h1\0": [1.0, 0.0, 0.0, 0.0]}).close()
        assert not db_path.with_name(db_path.name + MATRIX_SUFFIX).exists()

    @pytest.mark.parametrize("width", [0, "four"])
    def test_a_header_with_no_width_of_a_hash(self, db_path: Path, width) -> None:
        held_with(db_path, {"h1": [1.0, 0.0, 0.0, 0.0]}).close()
        matrix = db_path.with_name(db_path.name + MATRIX_SUFFIX)
        body = matrix.read_bytes()
        header = json.loads(body[: _matrix.MATRIX_HEADER_BYTES])
        assert header["key_bytes"] == 2
        header["key_bytes"] = width
        padded = json.dumps(header).encode("utf-8").ljust(_matrix.MATRIX_HEADER_BYTES)
        matrix.write_bytes(padded + body[_matrix.MATRIX_HEADER_BYTES :])
        reader = open_store(db_path)
        try:
            assert not isinstance(reader._scored_matrix(WIDTH)[1], numpy.memmap)
        finally:
            reader.close()

    def test_the_hashes_follow_the_vectors(self, db_path: Path) -> None:
        held_with(
            db_path, {"h1": [1.0, 0.0, 0.0, 0.0], "h22": [0.0, 1.0, 0.0, 0.0]}
        ).close()
        reader = open_store(db_path)
        try:
            mapped = reader._matrix_file.map(
                WIDTH, reader._stamp(), reader._count_rows()
            )
            assert mapped is not None
            assert mapped.key_list() == [b"h1", b"h22"]
            assert os.path.getsize(reader._matrix_file.path) == (
                _matrix.MATRIX_HEADER_BYTES + 2 * (8 + 4 * WIDTH + 3)
            )
        finally:
            reader.close()


def write_format_1(db_path: Path, stamp: list[int], rows: int = 1) -> Path:
    """Write a matrix file of format 1 as the release before format 2 writes it."""
    header = json.dumps(
        {
            "format": 1,
            "model_id": MODEL,
            "dim": WIDTH,
            "rows": rows,
            "stamp": stamp,
        }
    ).encode("utf-8")
    path = db_path.with_name(db_path.name + FORMAT_1_SUFFIX)
    path.write_bytes(
        header.ljust(_matrix.MATRIX_HEADER_BYTES)
        + numpy.arange(1, rows + 1, dtype=numpy.int64).tobytes()
        + numpy.ones((rows, WIDTH), dtype=numpy.float32).tobytes()
    )
    return path


class TestEachFormatKeepsAFileOfItsOwn:
    """Verify an older release beside this one keeps its own matrix file.

    Both formats under one name made each version read the file of the
    other as damaged, read every blob, and write the file again: 435 to
    470 ms for a first query against 17 to 22 ms, on 50,000 chunks.
    """

    def test_the_two_formats_have_two_names(self) -> None:
        assert MATRIX_SUFFIX != FORMAT_1_SUFFIX

    def test_a_current_file_of_format_1_stays(self, db_path: Path) -> None:
        """An old process maps that file, and nothing makes it stale."""
        store = held_with(db_path, {"h1": [1.0, 0.0, 0.0, 0.0]})
        old = write_format_1(db_path, list(store._stamp()))
        written = old.read_bytes()
        store.close()
        assert db_path.with_name(db_path.name + MATRIX_SUFFIX).exists()
        assert old.read_bytes() == written

    def test_a_stale_file_of_format_1_goes(self, db_path: Path) -> None:
        """No old process keeps a stale file current, so nobody misses it."""
        store = held_with(db_path, {"h1": [1.0, 0.0, 0.0, 0.0]})
        old = write_format_1(db_path, [0, 0])
        store.close()
        assert db_path.with_name(db_path.name + MATRIX_SUFFIX).exists()
        assert not old.exists()

    def test_a_damaged_file_of_format_1_goes(self, db_path: Path) -> None:
        store = held_with(db_path, {"h1": [1.0, 0.0, 0.0, 0.0]})
        old = db_path.with_name(db_path.name + FORMAT_1_SUFFIX)
        old.write_bytes(b"\xff" * 100)
        store.close()
        assert not old.exists()

    def test_a_file_of_format_1_is_not_read(self, db_path: Path) -> None:
        """A reader of format 2 reads the blobs, and the old file stays."""
        held_with(db_path, {"h1": [1.0, 0.0, 0.0, 0.0]}).close()
        db_path.with_name(db_path.name + MATRIX_SUFFIX).unlink()
        reader = open_store(db_path)
        old = write_format_1(db_path, list(reader._stamp()))
        try:
            assert not isinstance(reader._scored_matrix(WIDTH)[1], numpy.memmap)
            assert_as_from_blobs(reader, [[1.0, 0.0, 0.0, 0.0]])
        finally:
            reader.close()
        assert old.exists()
        assert db_path.with_name(db_path.name + MATRIX_SUFFIX).exists()


class TestAVectorSearchReadsOneState:
    """A file that another process writes again gets other ids for its chunks."""

    @pytest.mark.parametrize("keep", [None, lambda _chunk: True], ids=["all", "kept"])
    def test_a_file_written_again_during_a_search_is_found(
        self, db_path: Path, keep
    ) -> None:
        """The other program commits after the ids are read and before the rows."""
        one, two = Path("/t/one.py"), Path("/t/two.py")
        query = [1.0, 0.0, 0.0, 0.0]

        def found() -> list[str]:
            return [str(m.chunk.path) for m in store.search(query, "", 5, keep)]

        with open_store(db_path) as other, open_store(db_path) as store:
            other.add_vectors({"h1": query, "h2": [0.0, 1.0, 0.0, 0.0]})
            other.set_file(one, STAMP, [(make_chunk(str(one), 1), "h1")])
            other.set_file(two, STAMP, [(make_chunk(str(two), 1), "h2")])
            assert found() == [str(one), str(two)]
            committed: list[bool] = []

            def commit(statement: str) -> None:
                if " id IN (" in statement and not committed:
                    committed.append(True)
                    other.set_file(two, STAMP, [(make_chunk(str(two), 1), "h2")])
                    other.set_file(one, STAMP, [(make_chunk(str(one), 1), "h1")])

            store._db.set_trace_callback(commit)
            assert found() == [str(one), str(two)]
            store._db.set_trace_callback(None)
            assert committed == [True]
            assert not store._db.in_transaction
            assert found() == [str(one), str(two)]

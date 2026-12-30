"""Test the incremental index use case."""

import os
import re
import tracemalloc
from collections.abc import Sequence
from pathlib import Path

import pytest

from ish.adapters.vector_store.pure_python import PurePythonVectorStore
from ish.application.attempts import Attempts
from ish.application.files import Files
from ish.application.index import (
    Index,
    IndexStats,
    content_hash,
    embed_text,
    window_texts,
)
from ish.application.ports.file_source import FileSourceError
from ish.application.ports.indexer import Attempt
from ish.application.ports.parser import ParseError, ParserUnavailable
from ish.application.ports.vector_store import STALE, StoreBusy
from ish.application.progress import EMBED, READ
from ish.application.ranking import rank
from ish.application.scan import Scan
from ish.domain.chunk import Chunk
from ish.domain.stamp import FileStamp
from ish.domain.text import storable
from tests.unit.application.fake_source import FakeSource


class LineParser:
    """Emit one chunk per non-blank line."""

    language = "python"
    suffixes = frozenset({".py"})

    def parse(self, path: Path, source: str) -> Sequence[Chunk]:
        if "BROKEN" in source:
            raise ParseError("cannot parse")
        if "CRASH" in source:
            raise RecursionError("maximum recursion depth exceeded")
        return [
            Chunk(
                path=path,
                text=line,
                kind="function",
                language="python",
                symbol=line.strip(),
                start_line=n,
                end_line=n,
            )
            for n, line in enumerate(source.splitlines(), 1)
            if line.strip()
        ]


class RecordingEmbedder:
    model_name = "fake"

    def __init__(self) -> None:
        self.seen: list[str] = []

    def embed_documents(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        self.seen.extend(texts)
        return [[float(len(t))] for t in texts]

    def embed_query(self, text: str) -> Sequence[float]:
        return [float(len(text))]


@pytest.fixture()
def embedder() -> RecordingEmbedder:
    return RecordingEmbedder()


@pytest.fixture()
def store() -> PurePythonVectorStore:
    return PurePythonVectorStore(ranker=rank)


def build(embedder, store, **scan_options) -> Index:
    return Index(
        scan=Scan(parsers=[LineParser()], **scan_options),
        embedder=embedder,
        vector_store=store,
    )


class TestEmbedText:
    """Verify the text handed to the embedder."""

    def test_carries_naming_context(self) -> None:
        chunk = Chunk(
            path=Path("a.py"),
            text="body",
            kind="method",
            language="python",
            symbol="C.m",
            start_line=1,
            end_line=1,
        )
        assert embed_text(chunk) == "python method C.m:\nbody"

    def test_hash_is_stable(self) -> None:
        assert content_hash("x") == content_hash("x")

    def test_hash_separates_texts(self) -> None:
        assert content_hash("x") != content_hash("y")


class TestFirstRefresh:
    """Verify a cold index."""

    def test_indexes_everything(self, embedder, store, tmp_path: Path) -> None:
        (tmp_path / "a.py").write_text("alpha\nbeta\n")
        stats = build(embedder, store).refresh(tmp_path)

        assert stats.files_seen == 1
        assert stats.files_parsed == 1
        assert stats.chunks_indexed == 2
        assert stats.vectors_embedded == 2
        assert stats.changed is True

    def test_empty_tree(self, embedder, store, tmp_path: Path) -> None:
        stats = build(embedder, store).refresh(tmp_path)
        assert stats == IndexStats(files_seen=0)
        assert stats.changed is False


class TestIncrementalRefresh:
    """Verify that a second refresh does only the outstanding work."""

    def test_unchanged_tree_does_nothing(self, embedder, store, tmp_path: Path) -> None:
        (tmp_path / "a.py").write_text("alpha\n")
        index = build(embedder, store)
        index.refresh(tmp_path)

        stats = index.refresh(tmp_path)
        assert stats.files_parsed == 0
        assert stats.vectors_embedded == 0
        assert stats.changed is False

    def test_edited_file_embeds_only_new_text(
        self, embedder, store, tmp_path: Path
    ) -> None:
        target = tmp_path / "a.py"
        target.write_text("alpha\nbeta\n")
        index = build(embedder, store)
        index.refresh(tmp_path)
        embedder.seen.clear()

        target.write_text("alpha\ngamma\n")
        stats = index.refresh(tmp_path)

        assert stats.vectors_embedded == 1
        assert all("gamma" in text for text in embedder.seen)

    def test_new_file_is_added(self, embedder, store, tmp_path: Path) -> None:
        (tmp_path / "a.py").write_text("alpha\n")
        index = build(embedder, store)
        index.refresh(tmp_path)

        (tmp_path / "b.py").write_text("beta\n")
        stats = index.refresh(tmp_path)

        assert stats.files_parsed == 1
        assert stats.files_seen == 2


class TestRefreshSettles:
    """Verify that a repeated refresh redoes no work.

    Count what the scan was asked to parse rather than reading
    ``IndexStats``. ``files_parsed`` counts the files that yielded
    chunks, so a file parsed again and skipped again leaves every
    number at zero while the reading is done on every run.
    """

    class CountingScan(Scan):
        """Record every file the index asks for."""

        def __init__(self, *args, **kwargs) -> None:
            super().__init__(*args, **kwargs)
            self.parsed: list[Path] = []

        def parse_file(self, path: Path):
            self.parsed.append(path)
            return super().parse_file(path)

    def build_counting(self, embedder, store) -> tuple[Index, "CountingScan"]:
        scan = self.CountingScan(parsers=[LineParser()])
        index = Index(scan=scan, embedder=embedder, vector_store=store)
        return index, scan

    def test_an_unparseable_file_is_read_once(
        self, embedder, store, tmp_path: Path
    ) -> None:
        (tmp_path / "a.py").write_text("alpha\n")
        (tmp_path / "bad.py").write_text("BROKEN\n")
        index, scan = self.build_counting(embedder, store)

        index.refresh(tmp_path)
        scan.parsed.clear()
        index.refresh(tmp_path)
        index.refresh(tmp_path)

        assert scan.parsed == []

    def test_an_unparseable_file_holds_no_chunks(
        self, embedder, store, tmp_path: Path
    ) -> None:
        (tmp_path / "bad.py").write_text("BROKEN\n")
        build(embedder, store).refresh(tmp_path)

        assert store.chunks() == []
        assert set(map(Path, store.file_stamps())) == {tmp_path / "bad.py"}

    def test_a_file_that_breaks_its_parser_stops_no_other_file(
        self, embedder, store, tmp_path: Path
    ) -> None:
        """An error the parser did not foresee ended the run of the tree."""
        (tmp_path / "a.py").write_text("alpha\n")
        (tmp_path / "bad.py").write_text("CRASH\n")
        (tmp_path / "z.py").write_text("omega\n")
        index, scan = self.build_counting(embedder, store)
        index.refresh(tmp_path)
        scan.parsed.clear()
        index.refresh(tmp_path)

        assert {chunk.symbol for chunk in store.chunks()} == {"alpha", "omega"}
        assert set(map(Path, store.file_stamps())) == {
            tmp_path / name for name in ("a.py", "bad.py", "z.py")
        }
        assert scan.parsed == []

    def test_a_run_counts_the_files_that_do_not_parse(
        self, embedder, store, tmp_path: Path, caplog
    ) -> None:
        """An index run left a file out with no word at the default level."""
        (tmp_path / "a.py").write_text("alpha\n")
        (tmp_path / "bad.py").write_text("BROKEN\n")
        (tmp_path / "worse.py").write_text("CRASH\n")
        index = build(embedder, store)
        with caplog.at_level("WARNING", logger="ish"):
            index.refresh(tmp_path)
            assert "2 file(s) could not be parsed" in caplog.text
            caplog.clear()
            index.refresh(tmp_path)
        assert caplog.text == ""

    def test_an_edited_unparseable_file_is_read_again(
        self, embedder, store, tmp_path: Path
    ) -> None:
        target = tmp_path / "bad.py"
        target.write_text("BROKEN\n")
        index, scan = self.build_counting(embedder, store)
        index.refresh(tmp_path)
        scan.parsed.clear()

        target.write_text("alpha\n")
        index.refresh(tmp_path)

        assert scan.parsed == [target]
        assert [chunk.symbol for chunk in store.chunks()] == ["alpha"]

    def test_an_unreadable_file_is_asked_about_again(
        self, embedder, store, tmp_path: Path
    ) -> None:
        """A file nobody could read is unknown, not known to hold nothing.

        Stamping it would leave it out of the index until something
        edits it, which a repaired permission does not do.
        """
        target = tmp_path / "locked.py"
        target.write_text("alpha\n")
        target.chmod(0o000)
        index, scan = self.build_counting(embedder, store)
        index.refresh(tmp_path)
        scan.parsed.clear()

        index.refresh(tmp_path)

        assert scan.parsed == [target]
        assert store.file_stamps() == {}


class TestAPathTheStoreCannotHold:
    """One name that a database refuses ended the run of its tree."""

    class Utf8Store(PurePythonVectorStore):
        """Refuse a path that is not UTF-8, as a database does."""

        def set_file(self, path, *rest):
            str(path).encode()
            super().set_file(path, *rest)

    @pytest.fixture()
    def tree(self, tmp_path: Path) -> Path:
        """Return a tree with such a name beside two good files."""
        for name in (b"a.py", b"caf\xe9.py", b"z.py"):
            try:
                (tmp_path / os.fsdecode(name)).write_text(f"line_{name[:1]!r}\n")
            except (OSError, UnicodeError):
                pytest.skip("The file system takes no name that is not UTF-8")
        return tmp_path

    def build(self, embedder, store) -> Index:
        def holds(path: Path) -> bool:
            return storable(str(path)) == str(path)

        scan = Scan(parsers=[LineParser()])
        return Index(scan=scan, embedder=embedder, vector_store=store, holds=holds)

    def test_the_other_files_of_the_tree_are_stored(
        self, embedder, tree: Path, caplog
    ) -> None:
        store = self.Utf8Store(ranker=rank)
        with caplog.at_level("INFO", logger="ish"):
            stats = self.build(embedder, store).refresh(tree)
        assert stats.files_parsed == 2
        assert {chunk.path.name for chunk in store.chunks()} == {"a.py", "z.py"}
        assert "caf\\udce9.py': its name is not valid UTF-8" in caplog.text

    def test_the_warning_of_each_run_counts_the_file(
        self, embedder, tree: Path, caplog
    ) -> None:
        """A search cannot find the file, so a run without -v says so too."""
        index = self.build(embedder, self.Utf8Store(ranker=rank))
        for _run in range(2):
            caplog.clear()
            with caplog.at_level("WARNING", logger="ish"):
                index.refresh(tree)
            (record,) = caplog.records
            assert record.getMessage() == (
                "1 file(s) have a name that is not valid UTF-8 and were "
                "skipped. Run with -v to name them."
            )

    def test_a_second_refresh_parses_and_stores_nothing(
        self, embedder, tree: Path
    ) -> None:
        store = self.Utf8Store(ranker=rank)
        index = self.build(embedder, store)
        index.refresh(tree)
        embedder.seen.clear()
        assert not index.refresh(tree).changed
        assert embedder.seen == []

    def test_a_store_in_memory_holds_any_path(
        self, embedder, store, tree: Path
    ) -> None:
        assert build(embedder, store).refresh(tree).files_parsed == 3


class TestOrphans:
    """Verify that vanished files leave the index."""

    def test_deleted_file_is_removed(self, embedder, store, tmp_path: Path) -> None:
        (tmp_path / "a.py").write_text("alpha\n")
        (tmp_path / "b.py").write_text("beta\n")
        index = build(embedder, store)
        index.refresh(tmp_path)

        (tmp_path / "a.py").unlink()
        stats = index.refresh(tmp_path)

        assert stats.files_removed == 1
        assert set(map(Path, store.file_stamps())) == {tmp_path / "b.py"}
        assert stats.changed is True

    def test_scanning_a_subtree_keeps_the_rest(
        self, embedder, store, tmp_path: Path
    ) -> None:
        """Indexing one directory must not discard another."""
        (tmp_path / "one").mkdir()
        (tmp_path / "two").mkdir()
        (tmp_path / "one" / "a.py").write_text("alpha\n")
        (tmp_path / "two" / "b.py").write_text("beta\n")

        index = build(embedder, store)
        index.refresh(tmp_path)
        assert len(store.file_stamps()) == 2

        stats = index.refresh(tmp_path / "one")
        assert stats.files_removed == 0
        assert len(store.file_stamps()) == 2


class TestFailures:
    """Verify that a bad file is skipped, not fatal."""

    def test_unparseable_file_contributes_nothing(
        self, embedder, store, tmp_path: Path
    ) -> None:
        """A file the parser rejects holds no chunks, and stops nothing.

        It is recorded as read, so the next refresh leaves it alone.
        """
        (tmp_path / "good.py").write_text("alpha\n")
        (tmp_path / "bad.py").write_text("BROKEN\n")

        stats = build(embedder, store).refresh(tmp_path)

        assert stats.files_seen == 2
        assert stats.chunks_indexed == 1
        assert [c.symbol for c in store.chunks()] == ["alpha"]
        assert set(map(Path, store.file_stamps())) == {
            tmp_path / "good.py",
            tmp_path / "bad.py",
        }

    def test_file_that_vanishes_mid_scan_is_skipped(
        self, embedder, store, tmp_path: Path, monkeypatch
    ) -> None:
        """Discovery and stat are separate steps, so a file can disappear.

        Delete it between the two rather than making stat raise. A patched
        stat also changes what discovery sees, and differently on each
        version of pathlib, so the test would describe the plumbing rather
        than the thing that happens.
        """
        target = tmp_path / "a.py"
        target.write_text("alpha\n")
        index = build(embedder, store)
        found_by = index._scanner.discover

        def discover_then_vanish(root: Path):
            paths = found_by(root)
            target.unlink()
            return paths

        monkeypatch.setattr(index._scanner, "discover", discover_then_vanish)
        stats = index.refresh(tmp_path)

        assert stats.files_seen == 0
        assert stats.vectors_embedded == 0

    def test_the_vanished_file_is_reported(
        self, embedder, store, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        """Skipping quietly would hide a tree half of which cannot be read."""
        target = tmp_path / "a.py"
        target.write_text("alpha\n")
        index = build(embedder, store)
        found_by = index._scanner.discover

        def discover_then_vanish(root: Path):
            paths = found_by(root)
            target.unlink()
            return paths

        monkeypatch.setattr(index._scanner, "discover", discover_then_vanish)
        with caplog.at_level("WARNING", logger="ish"):
            index.refresh(tmp_path)
        assert "Cannot stat" in caplog.text


class TestDuplicateText:
    """Verify that identical chunks are embedded once."""

    def test_same_text_in_two_files_embeds_once(
        self, embedder, store, tmp_path: Path
    ) -> None:
        (tmp_path / "a.py").write_text("same\n")
        (tmp_path / "b.py").write_text("same\n")

        stats = build(embedder, store).refresh(tmp_path)

        # Both files hold one chunk, but the text is identical.
        assert stats.chunks_indexed == 2
        assert stats.vectors_embedded == 1


class TestPruningIsConservative:
    """Verify that only a real removal removes an index entry.

    Absence from a scan has many causes. Pruning on absence alone
    discards an index that is still valid, so every removal must rest on
    a positive test: the file is gone, or the scan would not index it.
    """

    def test_unreadable_directory_keeps_its_files(
        self, embedder, store, tmp_path: Path
    ) -> None:
        """A permission problem must not empty the index."""
        import os

        (tmp_path / "keep.py").write_text("alpha\n")
        locked = tmp_path / "locked"
        locked.mkdir()
        (locked / "inside.py").write_text("beta\n")

        index = build(embedder, store)
        index.refresh(tmp_path)
        assert len(store.file_stamps()) == 2

        os.chmod(locked, 0o000)
        try:
            stats = index.refresh(tmp_path)
        finally:
            os.chmod(locked, 0o755)

        assert stats.files_removed == 0
        assert len(store.file_stamps()) == 2

    def test_deleted_file_is_still_removed(
        self, embedder, store, tmp_path: Path
    ) -> None:
        (tmp_path / "a.py").write_text("alpha\n")
        (tmp_path / "b.py").write_text("beta\n")
        index = build(embedder, store)
        index.refresh(tmp_path)

        (tmp_path / "a.py").unlink()
        stats = index.refresh(tmp_path)

        assert stats.files_removed == 1
        assert set(map(Path, store.file_stamps())) == {tmp_path / "b.py"}

    def test_newly_ignored_file_is_removed(
        self, embedder, store, tmp_path: Path
    ) -> None:
        """A file the scan no longer wants must leave the index."""
        (tmp_path / "app.py").write_text("alpha\n")
        build_dir = tmp_path / "build"
        build_dir.mkdir()
        (build_dir / "gen.py").write_text("beta\n")

        build(embedder, store).refresh(tmp_path)
        assert len(store.file_stamps()) == 2

        narrowed = build(embedder, store, ignored_dirs=["build"])
        stats = narrowed.refresh(tmp_path)

        assert stats.files_removed == 1
        assert set(map(Path, store.file_stamps())) == {tmp_path / "app.py"}

    def test_a_targeted_scan_never_prunes_a_sibling(
        self, embedder, store, tmp_path: Path
    ) -> None:
        """Searching one directory must not damage the rest of the index."""
        for name in ("one", "two"):
            directory = tmp_path / name
            directory.mkdir()
            (directory / f"{name}.py").write_text(f"{name}\n")

        index = build(embedder, store)
        index.refresh(tmp_path)
        assert len(store.file_stamps()) == 2

        stats = index.refresh(tmp_path / "one")
        assert stats.files_removed == 0
        assert len(store.file_stamps()) == 2


class TestScanAccepts:
    """Verify the predicate that pruning relies on."""

    def test_claimed_suffix(self) -> None:
        from ish.application.scan import Scan

        scan = Scan(parsers=[LineParser()])
        assert scan.accepts(Path("/x/a.py")) is True

    def test_unclaimed_suffix(self) -> None:
        from ish.application.scan import Scan

        assert Scan(parsers=[LineParser()]).accepts(Path("/x/a.txt")) is False

    def test_ignored_directory(self) -> None:
        from ish.application.scan import Scan

        scan = Scan(parsers=[LineParser()], ignored_dirs=["build"])
        assert scan.accepts(Path("/x/build/a.py")) is False

    def test_answers_without_touching_the_disk(self) -> None:
        """The caller may ask about a file it cannot read."""
        from ish.application.scan import Scan

        scan = Scan(parsers=[LineParser()])
        assert scan.accepts(Path("/definitely/not/here.py")) is True


class TestIncrementalEmbedding:
    """Verify that a long index keeps the work it has already done."""

    def test_a_failure_keeps_earlier_batches(
        self, store, tmp_path: Path, monkeypatch
    ) -> None:
        """One failed request must not discard every vector before it."""
        from ish.application import index as module

        monkeypatch.setattr(module, "EMBED_BATCH", 2)

        class Flaky:
            model_name = "flaky"

            def __init__(self) -> None:
                self.calls = 0

            def embed_documents(self, texts):
                self.calls += 1
                if self.calls > 2:
                    raise TimeoutError("the daemon stopped answering")
                return [[float(len(t))] for t in texts]

            def embed_query(self, text):
                return [1.0]

        for n in range(8):
            (tmp_path / f"f{n}.py").write_text(f"chunk{n}\n")

        with pytest.raises(TimeoutError):
            build(Flaky(), store).refresh(tmp_path)

        # Two batches of two landed before the third failed.
        assert len(store.missing_vectors([])) == 0
        assert store.missing_vectors(["nothing"]) == {"nothing"}

    def test_a_large_index_is_stored_in_batches(
        self, embedder, store, tmp_path: Path, monkeypatch
    ) -> None:
        from ish.application import index as module

        monkeypatch.setattr(module, "EMBED_BATCH", 3)
        for n in range(7):
            (tmp_path / f"f{n}.py").write_text(f"chunk{n}\n")

        stats = build(embedder, store).refresh(tmp_path)

        assert stats.vectors_embedded == 7
        assert len(store.chunks()) == 7


class RecordingStore(PurePythonVectorStore):
    """Record the order of writes, so a test can see when rows land."""

    def __init__(self) -> None:
        super().__init__(ranker=rank)
        self.writes: list[str] = []

    def add_vectors(self, vectors):
        self.writes.append(f"vectors:{len(vectors)}")
        super().add_vectors(vectors)

    def set_file(self, path, stamp, chunks, *rest):
        self.writes.append(f"file:{path.name}")
        super().set_file(path, stamp, chunks, *rest)


class TestRowsLandAsTheRunGoes:
    """Verify a file's rows are written once its vectors are stored.

    Rows landed only after every vector of the run, so a reader saw 0
    files and 0 chunks for the whole of a 2 h 43 m run, and a run that
    stopped kept its vectors and none of its rows.
    """

    @pytest.fixture()
    def tree(self, tmp_path: Path) -> Path:
        for n in range(6):
            (tmp_path / f"f{n}.py").write_text(f"chunk{n}\n")
        return tmp_path

    def test_rows_are_written_between_batches(
        self, embedder, tree: Path, monkeypatch
    ) -> None:
        from ish.application import index as module

        monkeypatch.setattr(module, "EMBED_BATCH", 2)
        store = RecordingStore()
        build(embedder, store).refresh(tree)

        assert store.writes == [
            "vectors:2",
            "file:f0.py",
            "file:f1.py",
            "vectors:2",
            "file:f2.py",
            "file:f3.py",
            "vectors:2",
            "file:f4.py",
            "file:f5.py",
        ]

    def test_a_file_waits_for_the_last_of_its_vectors(
        self, embedder, tmp_path: Path, monkeypatch
    ) -> None:
        """A file with three chunks and a batch of two is written once."""
        from ish.application import index as module

        monkeypatch.setattr(module, "EMBED_BATCH", 2)
        (tmp_path / "big.py").write_text("one\ntwo\nthree\n")
        (tmp_path / "small.py").write_text("four\n")
        store = RecordingStore()
        build(embedder, store).refresh(tmp_path)

        assert store.writes == [
            "vectors:2",
            "vectors:2",
            "file:big.py",
            "file:small.py",
        ]
        assert len(store.chunks()) == 4

    def test_a_file_needing_no_vector_is_written_at_once(
        self, embedder, tmp_path: Path, monkeypatch
    ) -> None:
        from ish.application import index as module

        monkeypatch.setattr(module, "EMBED_BATCH", 2)
        (tmp_path / "a.py").write_text("shared\n")
        store = RecordingStore()
        build(embedder, store).refresh(tmp_path)
        store.writes.clear()

        # A new file whose only text already has a vector.
        (tmp_path / "b.py").write_text("shared\n")
        stats = build(embedder, store).refresh(tmp_path)

        assert store.writes == ["file:b.py"]
        assert stats.vectors_embedded == 0

    def test_a_stopped_run_keeps_the_rows_it_earned(
        self, tree: Path, monkeypatch
    ) -> None:
        from ish.application import index as module

        monkeypatch.setattr(module, "EMBED_BATCH", 2)

        class Flaky:
            model_name = "flaky"
            calls = 0

            def embed_documents(self, texts):
                self.calls += 1
                if self.calls > 2:
                    raise TimeoutError("the daemon stopped answering")
                return [[float(len(t))] for t in texts]

            def embed_query(self, text):
                return [1.0]

        store = RecordingStore()
        with pytest.raises(TimeoutError):
            build(Flaky(), store).refresh(tree)

        # Two batches landed, and the four files they covered with them.
        assert {Path(p).name for p in store.file_stamps()} == {
            "f0.py",
            "f1.py",
            "f2.py",
            "f3.py",
        }
        assert len(store.chunks()) == 4

    def test_progress_counts_the_whole_run(self, embedder, tree: Path, monkeypatch):
        from ish.application import index as module
        from ish.application.progress import EMBED

        monkeypatch.setattr(module, "EMBED_BATCH", 2)
        steps = []
        build(embedder, PurePythonVectorStore(ranker=rank)).refresh(tree, steps.append)
        embeds = [(s.done, s.total) for s in steps if s.stage == EMBED]
        assert embeds == [(0, 6), (2, 6), (4, 6), (6, 6)]

    def test_a_second_connection_sees_rows_before_the_run_ends(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """What a reader in another process sees while a run is going."""
        import sqlite3

        from ish.adapters.vector_store.sqlite import SqliteVectorStore
        from ish.application import index as module

        monkeypatch.setattr(module, "EMBED_BATCH", 2)
        tree = tmp_path / "tree"
        tree.mkdir()
        for n in range(6):
            (tree / f"f{n}.py").write_text(f"chunk{n}\n")
        db_path = tmp_path / "index.db"
        seen: list[int] = []

        class Peeking:
            """Read the index through a second connection on each request."""

            model_name = "peek"

            def embed_documents(self, texts):
                other = sqlite3.connect(db_path)
                try:
                    seen.append(
                        other.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
                    )
                finally:
                    other.close()
                return [[float(len(t))] for t in texts]

            def embed_query(self, text):
                return [1.0]

        store = SqliteVectorStore(db_path, model_id="peek", root=tree, ranker=rank)
        try:
            Index(
                scan=Scan(parsers=[LineParser()]),
                embedder=Peeking(),
                vector_store=store,
            ).refresh(tree)
        finally:
            store.close()

        # The third request already sees the four rows the first two earned.
        assert seen == [0, 2, 4]


class DocParser:
    """Emit one chunk of a document for the whole file."""

    language = "markdown"
    suffixes = frozenset({".md"})

    def parse(self, path: Path, source: str) -> Sequence[Chunk]:
        return [
            Chunk(path, source, "section", "markdown", "Doc", 1, source.count("\n") + 1)
        ]


class TestWindows:
    """A long chunk of a document gets a vector for each window of a few lines."""

    LONG = "".join(f"line {n:02d} " + "x" * 80 + "\n" for n in range(20))

    def _index(self, embedder, store, tmp_path: Path, windowed=None) -> Index:
        (tmp_path / "doc.md").write_text(self.LONG)
        (tmp_path / "code.py").write_text("def f():\n")
        return Index(
            scan=Scan(parsers=[LineParser(), DocParser()]),
            embedder=embedder,
            vector_store=store,
            **({"windowed": windowed} if windowed else {}),
        )

    def test_each_window_is_embedded_under_the_heading_of_its_chunk(
        self, embedder, store, tmp_path: Path
    ) -> None:
        index = self._index(
            embedder, store, tmp_path, lambda chunk: chunk.language == "markdown"
        )
        index.refresh(tmp_path)
        doc = next(c for c in store.chunks() if c.language == "markdown")
        windows = window_texts(doc)
        assert len(windows) > 1
        assert all(w.startswith("markdown section Doc:\n") for w in windows)
        assert set(windows) <= set(embedder.seen)
        assert embed_text(doc) in embedder.seen

    def test_a_window_lifts_its_chunk_in_a_search(self, store, tmp_path: Path) -> None:
        """A long section holds a MARK, and only a short window stands for it."""

        class Marks:
            model_name = "marks"

            def embed_documents(self, texts):
                return [
                    [1.0 if "MARK" in t and len(t) < 600 else 0.0, 1.0] for t in texts
                ]

            def embed_query(self, text):
                return [1.0, 0.0]

        (tmp_path / "doc.md").write_text(self.LONG + "the MARK is here\n" + self.LONG)
        (tmp_path / "code.py").write_text("def f():\n")
        index = Index(
            scan=Scan(parsers=[LineParser(), DocParser()]),
            embedder=Marks(),
            vector_store=store,
            windowed=lambda chunk: chunk.language == "markdown",
        )
        index.refresh(tmp_path)
        (first, second) = store.search([1.0, 0.0], limit=2)
        assert first.chunk.language == "markdown"
        assert round(first.score, 3) == 0.707
        assert second.score == 0.0

    def test_no_chunk_gets_windows_unless_the_caller_names_its_kind(
        self, embedder, store, tmp_path: Path
    ) -> None:
        self._index(embedder, store, tmp_path).refresh(tmp_path)
        assert len(embedder.seen) == 2

    def test_a_file_is_written_once_its_windows_are_stored(
        self, embedder, store, tmp_path: Path, monkeypatch
    ) -> None:
        """A row that stood on a window with no vector would score on less."""
        import ish.application.index as index_module

        monkeypatch.setattr(index_module, "EMBED_BATCH", 2)
        written: list[int] = []
        real = store.set_file

        def watch(path, stamp, chunks, windows=None, *rest):
            held = [d for ds in (windows or {}).values() for d in ds]
            written.append(len(store.missing_vectors(held)))
            real(path, stamp, chunks, windows, *rest)

        store.set_file = watch
        index = self._index(
            embedder, store, tmp_path, lambda chunk: chunk.language == "markdown"
        )
        index.refresh(tmp_path)
        assert written and set(written) == {0}


class TestChunkingStamp:
    """Verify a change in how files divide re-reads them without re-embedding.

    Staleness is per file, so a cap added in 0.1.0 applied only to files
    that changed, and applying it to an existing index meant `--reindex`:
    5,632 new chunks on one tree. Parsing is seconds. Embedding is hours.
    """

    def _index(self, embedder, store, stamp: str) -> Index:
        return Index(
            scan=Scan(parsers=[LineParser()]),
            embedder=embedder,
            vector_store=store,
            chunking=stamp,
        )

    def test_the_first_refresh_records_the_stamp(
        self, embedder, store, tmp_path: Path
    ) -> None:
        (tmp_path / "a.py").write_text("alpha\n")
        self._index(embedder, store, "1:8000:1000").refresh(tmp_path)
        assert store.chunking() == "1:8000:1000"

    def test_the_same_stamp_reads_nothing_again(
        self, embedder, store, tmp_path: Path
    ) -> None:
        (tmp_path / "a.py").write_text("alpha\n")
        self._index(embedder, store, "1:8000:1000").refresh(tmp_path)
        stats = self._index(embedder, store, "1:8000:1000").refresh(tmp_path)
        assert stats.files_parsed == 0

    def test_a_new_stamp_reads_every_file_and_embeds_nothing(
        self, embedder, store, tmp_path: Path
    ) -> None:
        (tmp_path / "a.py").write_text("alpha\n")
        (tmp_path / "b.py").write_text("beta\n")
        self._index(embedder, store, "1:8000:1000").refresh(tmp_path)
        seen = len(embedder.seen)

        stats = self._index(embedder, store, "2:8000:1000").refresh(tmp_path)

        assert stats.files_parsed == 2
        assert stats.vectors_embedded == 0
        assert len(embedder.seen) == seen
        assert store.chunking() == "2:8000:1000"
        assert len(store.chunks()) == 2

    def test_a_new_stamp_lets_a_new_division_land(
        self, embedder, store, tmp_path: Path
    ) -> None:
        """The point of the pass: chunks that the old division never made."""
        (tmp_path / "a.py").write_text("alpha\nbeta\n")
        index = self._index(embedder, store, "1")
        index.refresh(tmp_path)
        # Stand in for a parser that now divides differently.
        store.set_file(
            tmp_path / "a.py", store.file_stamps()[str(tmp_path / "a.py")], []
        )
        assert store.chunks() == []

        self._index(embedder, store, "2").refresh(tmp_path)
        assert [c.symbol for c in store.chunks()] == ["alpha", "beta"]

    def test_an_untracked_stamp_leaves_the_store_alone(
        self, embedder, store, tmp_path: Path
    ) -> None:
        (tmp_path / "a.py").write_text("alpha\n")
        store.set_chunking("kept")
        build(embedder, store).refresh(tmp_path)
        assert store.chunking() == "kept"
        assert build(embedder, store).refresh(tmp_path).files_parsed == 0

    def test_a_rebuild_under_a_new_stamp_records_the_stamp(
        self, embedder, store, tmp_path: Path
    ) -> None:
        (tmp_path / "a.py").write_text("alpha\n")
        self._index(embedder, store, "1").refresh(tmp_path)
        rebuild = Index(
            scan=Scan(parsers=[LineParser()]),
            embedder=embedder,
            vector_store=store,
            chunking="2",
            rebuild=True,
        )
        assert rebuild.refresh(tmp_path).files_parsed == 1
        assert store.chunking() == "2"
        stats = self._index(embedder, store, "2").refresh(tmp_path)
        assert stats.files_parsed == 0


SOURCE_ROOT = Path("/data/ish/sources/specs")


class TestAChangeOfTheModel:
    """An unchanged file stayed out of every search after a change of the model.

    Its chunks had a vector of the old model alone, and its stamp was that
    of the file, so no refresh read it again.
    """

    def _refresh(
        self, tmp_path: Path, model: str, root: Path | None = None
    ) -> tuple[IndexStats, list[str]]:
        """Refresh as a program of *model*, and return what its search finds."""
        from ish.adapters.vector_store.sqlite import SqliteVectorStore

        database = tmp_path / "i.db"
        with SqliteVectorStore(
            database, model_id=model, root=tmp_path, ranker=rank
        ) as store:
            index = build(RecordingEmbedder(), store)
            stats = index.refresh(root or tmp_path)
            found = store.search([1.0], limit=9)
        return stats, sorted(match.chunk.symbol or "" for match in found)

    def test_the_next_refresh_embeds_each_file(self, tmp_path: Path) -> None:
        (tmp_path / "a.py").write_text("alpha\n")
        (tmp_path / "b.py").write_text("beta\n")
        self._refresh(tmp_path, "old")
        stats, found = self._refresh(tmp_path, "new")
        assert (stats.files_parsed, stats.vectors_embedded) == (2, 2)
        assert found == ["alpha", "beta"]

        # The vectors of both models stay, so neither program reads a file
        # again after the other one.
        for model in ("old", "new", "old"):
            stats, found = self._refresh(tmp_path, model)
            assert (stats.files_parsed, stats.vectors_embedded) == (0, 0)
            assert found == ["alpha", "beta"]

    def test_only_the_files_without_a_vector_are_read(self, tmp_path: Path) -> None:
        for name in ("a", "b"):
            (tmp_path / f"{name}.py").write_text(f"{name}\n")
        self._refresh(tmp_path, "old")
        (tmp_path / "b.py").write_text("edited\n")
        self._refresh(tmp_path, "new")
        stats, found = self._refresh(tmp_path, "old")
        assert (stats.files_parsed, stats.vectors_embedded) == (1, 1)
        assert found == ["a", "edited"]

    def test_a_file_outside_the_folder_waits_for_its_own_refresh(
        self, tmp_path: Path
    ) -> None:
        for name in ("in", "out"):
            (tmp_path / name).mkdir()
            (tmp_path / name / "a.py").write_text(f"{name}\n")
        self._refresh(tmp_path, "old")
        assert self._refresh(tmp_path, "new", tmp_path / "in")[1] == ["in"]
        assert self._refresh(tmp_path, "new")[1] == ["in", "out"]


class TestATreeFromASource:
    """Verify a tree from a source is listed, stamped, and read from the source."""

    def index(self, embedder, store, source) -> Index:
        from ish.application.files import Files

        files = Files({SOURCE_ROOT: source})
        return build(embedder, store, files=files, root=SOURCE_ROOT)

    def test_the_first_refresh_reads_every_file_in_one_batch(
        self, embedder, store
    ) -> None:
        from tests.unit.application.fake_source import FakeSource

        source = FakeSource({"a.py": b"alpha\n", "lib/b.py": b"beta\n", "c.txt": b""})
        stats = self.index(embedder, store, source).refresh(SOURCE_ROOT)
        assert (stats.files_seen, stats.files_parsed, stats.chunks_indexed) == (
            2,
            2,
            2,
        )
        assert source.prepared == [["a.py", "lib/b.py"]]
        assert sorted(source.reads) == ["a.py", "lib/b.py"]
        assert {c.path for c in store.chunks()} == {
            SOURCE_ROOT / "a.py",
            SOURCE_ROOT / "lib/b.py",
        }

    def test_only_a_file_whose_stamp_moved_is_read_again(self, embedder, store) -> None:
        from tests.unit.application.fake_source import FakeSource

        source = FakeSource({"a.py": b"alpha\n", "b.py": b"beta\n"})
        index = self.index(embedder, store, source)
        index.refresh(SOURCE_ROOT)
        source.reads.clear()
        source.put("b.py", b"gamma\n")
        stats = index.refresh(SOURCE_ROOT)
        assert stats.files_parsed == 1
        assert source.reads == ["b.py"]

    def test_a_file_the_listing_drops_leaves_the_index(self, embedder, store) -> None:
        from tests.unit.application.fake_source import FakeSource

        source = FakeSource({"a.py": b"alpha\n", "b.py": b"beta\n"})
        index = self.index(embedder, store, source)
        index.refresh(SOURCE_ROOT)
        del source.files["b.py"]
        stats = index.refresh(SOURCE_ROOT)
        assert stats.files_removed == 1
        assert {c.path.name for c in store.chunks()} == {"a.py"}

    def test_a_source_that_is_down_stops_the_refresh_and_keeps_the_index(
        self, embedder, store
    ) -> None:
        from tests.unit.application.fake_source import FakeSource

        source = FakeSource({"a.py": b"alpha\n"})
        index = self.index(embedder, store, source)
        index.refresh(SOURCE_ROOT)
        source.down = True
        with pytest.raises(FileSourceError, match="Cannot reach"):
            index.refresh(SOURCE_ROOT)
        assert len(store.chunks()) == 1


class UpperParser(LineParser):
    """Divide as LineParser does, into texts the store has never embedded."""

    def parse(self, path: Path, source: str) -> Sequence[Chunk]:
        return [
            Chunk(
                c.path,
                c.text.upper(),
                c.kind,
                c.language,
                c.symbol,
                c.start_line,
                c.end_line,
            )
            for c in super().parse(path, source)
        ]


class WatchedStore(PurePythonVectorStore):
    """Record how many chunks a reader could find before each write."""

    def __init__(self) -> None:
        super().__init__(ranker=rank)
        self.seen: list[int] = []

    def add_vectors(self, vectors):
        self.seen.append(len(self.chunks()))
        super().add_vectors(vectors)

    def set_file(self, path, stamp, chunks, *rest):
        self.seen.append(len(self.chunks()))
        super().set_file(path, stamp, chunks, *rest)


class TestAnIndexStaysWholeWhileItReadsEveryFile:
    """Verify a pass over every file keeps each old chunk until its file is read.

    A new chunking stamp, or a rebuild, cleared the index first. A server
    whose model embedded 41,156 new windows at 1.5 a second served an
    index that held nothing at the start of the run, and only the files
    the run had reached for about 7 hours after.
    """

    @pytest.fixture()
    def tree(self, tmp_path: Path) -> Path:
        for n in range(4):
            (tmp_path / f"f{n}.py").write_text(f"alpha{n}\nbeta{n}\n")
        return tmp_path

    def _index(self, embedder, store, stamp: str, parser=None, **options) -> Index:
        return Index(
            scan=Scan(parsers=[parser or LineParser()]),
            embedder=embedder,
            vector_store=store,
            chunking=stamp,
            **options,
        )

    @pytest.mark.parametrize(
        ("stamp", "options"), [("2", {}), ("1", {"rebuild": True})]
    )
    def test_a_reader_finds_every_file_through_the_pass(
        self, embedder, tree: Path, monkeypatch, stamp, options
    ) -> None:
        from ish.application import index as module

        monkeypatch.setattr(module, "EMBED_BATCH", 2)
        store = WatchedStore()
        self._index(embedder, store, "1").refresh(tree)
        store.seen.clear()

        stats = self._index(embedder, store, stamp, UpperParser(), **options).refresh(
            tree
        )

        assert stats.files_parsed == 4
        assert stats.vectors_embedded == 8
        assert min(store.seen) == 8
        assert {c.text for c in store.chunks()} == {
            f"{word}{n}".upper() for word in ("alpha", "beta") for n in range(4)
        }
        assert store.chunking() == stamp

    def test_a_pass_that_stops_reads_every_file_again_next_time(
        self, embedder, tree: Path, monkeypatch
    ) -> None:
        store = PurePythonVectorStore(ranker=rank)
        self._index(embedder, store, "1").refresh(tree)

        def down(texts):
            raise ConnectionError("the daemon stopped")

        monkeypatch.setattr(embedder, "embed_documents", down)
        with pytest.raises(ConnectionError):
            self._index(embedder, store, "2", UpperParser()).refresh(tree)
        assert re.fullmatch("unfinished:[0-9a-f]{8}:2", store.chunking())
        assert len(store.chunks()) == 8

        monkeypatch.undo()
        stats = self._index(embedder, store, "2", UpperParser()).refresh(tree)
        assert stats.files_parsed == 4
        assert store.chunking() == "2"

    def test_a_file_nobody_could_read_does_not_keep_the_pass_open(
        self, embedder, tree: Path, monkeypatch
    ) -> None:
        store = PurePythonVectorStore(ranker=rank)
        self._index(embedder, store, "1").refresh(tree)
        index = self._index(embedder, store, "2", UpperParser())
        real = index._scanner.parse_file
        monkeypatch.setattr(
            index._scanner,
            "parse_file",
            lambda path: None if path.name == "f0.py" else real(path),
        )
        index.refresh(tree)
        assert store.chunking() == "2"
        assert {c.symbol for c in store.chunks() if c.path.name == "f0.py"} == {
            "alpha0",
            "beta0",
        }


class TestNoOldDivisionUnderANewStamp:
    """Verify the stamp of an index never claims a chunk that another parser made.

    A file is stale on its own stamp alone, so such a chunk stayed for ever.
    """

    @pytest.fixture()
    def tree(self, tmp_path: Path) -> Path:
        for n in range(4):
            (tmp_path / f"f{n}.py").write_text(f"alpha{n}\n")
        return tmp_path

    def _index(self, store, stamp: str, parser, embedder=None) -> Index:
        return Index(
            scan=Scan(parsers=[parser]),
            embedder=embedder or RecordingEmbedder(),
            vector_store=store,
            chunking=stamp,
        )

    def _overtaken(self, during) -> RecordingEmbedder:
        """Return an embedder that runs *during* inside its first request."""

        class Overtaken(RecordingEmbedder):
            def embed_documents(self, texts):
                if not self.seen:
                    self.seen.append("")
                    during()
                return super().embed_documents(texts)

        return Overtaken()

    def _texts(self, store) -> set[str]:
        return {chunk.text for chunk in store.chunks()}

    def test_a_pass_that_stops_and_the_old_parser_back(
        self, store, tree: Path, monkeypatch
    ) -> None:
        from ish.application import index as module

        monkeypatch.setattr(module, "EMBED_BATCH", 1)
        self._index(store, "1:a", LineParser()).refresh(tree)

        class Down(RecordingEmbedder):
            def embed_documents(self, texts):
                if len(self.seen) == 2:
                    raise ConnectionError("the daemon stopped")
                return super().embed_documents(texts)

        with pytest.raises(ConnectionError):
            self._index(store, "1:b", UpperParser(), Down()).refresh(tree)
        assert self._texts(store) == {"ALPHA0", "ALPHA1", "alpha2", "alpha3"}

        stats = self._index(store, "1:a", LineParser()).refresh(tree)
        assert stats.files_parsed == 4
        assert self._texts(store) == {f"alpha{n}" for n in range(4)}
        assert store.chunking() == "1:a"

    def test_a_run_that_ends_after_a_pass_of_another_parser(
        self, store, tree: Path
    ) -> None:
        """The rows of the old parser are read again, and no other file is."""
        self._index(store, "1", LineParser()).refresh(tree)
        (tree / "f0.py").write_text("changed\n")
        newer = self._index(store, "2", UpperParser())
        slow = self._overtaken(lambda: newer.refresh(tree))

        self._index(store, "1", LineParser(), slow).refresh(tree)
        assert store.chunking() == "2"
        assert self._texts(store) == {"changed", "ALPHA1", "ALPHA2", "ALPHA3"}

        assert newer.refresh(tree).files_parsed == 1
        assert self._texts(store) == {"CHANGED", "ALPHA1", "ALPHA2", "ALPHA3"}
        assert newer.refresh(tree).files_parsed == 0

    @pytest.mark.parametrize("error", [KeyboardInterrupt, OSError])
    def test_a_run_that_stops_while_it_writes_after_another_pass(
        self, store, tree: Path, monkeypatch, error: type[BaseException]
    ) -> None:
        """The files that it wrote before the stop kept their chunks for ever."""
        self._index(store, "1", LineParser()).refresh(tree)
        (tree / "f0.py").write_text("changed\n")
        (tree / "f1.py").write_text("changed too\n")
        newer = self._index(store, "2", UpperParser())
        real = store.set_file

        def second_fails(path, *rest):
            if path.name == "f1.py":
                raise error("the write failed")
            real(path, *rest)

        def during() -> None:
            newer.refresh(tree)
            monkeypatch.setattr(store, "set_file", second_fails)

        with pytest.raises(error, match="the write failed"):
            self._index(store, "1", LineParser(), self._overtaken(during)).refresh(tree)
        monkeypatch.undo()
        assert self._texts(store) == {"changed", "CHANGED TOO", "ALPHA2", "ALPHA3"}

        assert newer.refresh(tree).files_parsed == 1
        assert self._texts(store) == {"CHANGED", "CHANGED TOO", "ALPHA2", "ALPHA3"}

    def test_a_pass_that_another_pass_overtook_records_no_stamp(
        self, store, tree: Path
    ) -> None:
        self._index(store, "0", LineParser()).refresh(tree)
        newer = self._index(store, "2", LineParser())
        slow = self._overtaken(lambda: newer.refresh(tree))

        self._index(store, "1", UpperParser(), slow).refresh(tree)
        assert store.chunking() == "2"
        assert newer.refresh(tree).files_parsed == 4
        assert self._texts(store) == {f"alpha{n}" for n in range(4)}

    def test_two_passes_of_one_parser_do_not_hold_each_other_back(
        self, store, tree: Path
    ) -> None:
        """Two programs start a pass at the same time after each edit."""
        self._index(store, "1", LineParser()).refresh(tree)
        other = self._index(store, "2", UpperParser())
        slow = self._overtaken(lambda: other.refresh(tree))
        one = self._index(store, "2", UpperParser(), slow)

        one.refresh(tree)
        assert store.chunking() == "2"
        assert one.refresh(tree).files_parsed == 0
        assert other.refresh(tree).files_parsed == 0

    def test_a_second_pass_that_stops_does_not_hold_the_first_back(
        self, store, tree: Path
    ) -> None:
        """Both passes make the same chunks, so the first ends for both."""
        self._index(store, "1", LineParser()).refresh(tree)

        class Down(RecordingEmbedder):
            def embed_documents(self, texts):
                raise ConnectionError("the daemon stopped")

        def during() -> None:
            with pytest.raises(ConnectionError):
                self._index(store, "2", UpperParser(), Down()).refresh(tree)

        one = self._index(store, "2", UpperParser(), self._overtaken(during))
        one.refresh(tree)
        assert store.chunking() == "2"
        assert one.refresh(tree).files_parsed == 0

    def test_a_later_pass_of_the_same_parser_that_stops_ends_no_other_pass(
        self, store, tree: Path, monkeypatch
    ) -> None:
        """The pass between the two left chunks that the first one does not know."""
        from ish.application import index as module

        monkeypatch.setattr(module, "EMBED_BATCH", 1)
        self._index(store, "1:a", LineParser()).refresh(tree)

        class Down(RecordingEmbedder):
            def embed_documents(self, texts):
                raise ConnectionError("the daemon stopped")

        class OvertakenLater(RecordingEmbedder):
            def embed_documents(inner, texts):
                if len(inner.seen) == 2:
                    self._index(store, "1:b", LineParser()).refresh(tree)
                    (tree / "f3.py").write_text("new\n")
                    with pytest.raises(ConnectionError):
                        self._index(store, "1:c", UpperParser(), Down()).refresh(tree)
                return super().embed_documents(texts)

        self._index(store, "1:c", UpperParser(), OvertakenLater()).refresh(tree)
        assert re.fullmatch("unfinished:[0-9a-f]{8}:1:c", store.chunking())
        assert {"alpha0", "alpha1"} < self._texts(store)

        last = self._index(store, "1:c", UpperParser())
        assert last.refresh(tree).files_parsed == 4
        assert store.chunking() == "1:c"
        assert self._texts(store) == {"ALPHA0", "ALPHA1", "ALPHA2", "NEW"}

    def test_a_pass_that_starts_as_another_records_its_stamp(
        self, store, tree: Path, monkeypatch
    ) -> None:
        """The stamp of the first pass stood over the files of the second."""
        self._index(store, "0", LineParser()).refresh(tree)
        real = store.set_chunking

        def late(stamp, *rest, **named) -> None:
            if stamp == "2":
                monkeypatch.undo()
                self._index(store, "1", LineParser()).refresh(tree)
                real("unfinished:00000000:1")
            real(stamp, *rest, **named)

        monkeypatch.setattr(store, "set_chunking", late)
        newer = self._index(store, "2", UpperParser())
        newer.refresh(tree)
        assert store.chunking() == "unfinished:00000000:1"
        assert newer.refresh(tree).files_parsed == 4
        assert self._texts(store) == {f"ALPHA{n}" for n in range(4)}


class TestAPassOverAFolderOfTheTree:
    """Verify a pass under a new stamp leaves no file that it did not read fresh.

    A search in a folder refreshes the folder in the index of the whole tree.
    The new stamp then stood for every file, so each file outside the folder
    kept the chunks of the old parser for ever.
    """

    @pytest.fixture()
    def tree(self, tmp_path: Path) -> Path:
        for folder in ("one", "two"):
            (tmp_path / folder).mkdir()
            for n in range(2):
                (tmp_path / folder / f"f{n}.py").write_text(f"{folder}{n}\n")
        return tmp_path

    def _index(self, store, stamp: str, parser=None, **options) -> Index:
        return Index(
            scan=Scan(parsers=[parser or UpperParser()]),
            embedder=RecordingEmbedder(),
            vector_store=store,
            chunking=stamp,
            **options,
        )

    def _texts(self, store) -> set[str]:
        return {chunk.text for chunk in store.chunks()}

    def _stale(self, store) -> set[str]:
        return {
            f"{Path(path).parent.name}/{Path(path).name}"
            for path, stamp in store.file_stamps().items()
            if stamp == STALE
        }

    @pytest.mark.parametrize("after", ["the tree", "the other folder"])
    def test_the_files_outside_are_read_once_by_the_next_refresh_there(
        self, store, tree: Path, after: str
    ) -> None:
        self._index(store, "1", LineParser()).refresh(tree)
        assert self._index(store, "2").refresh(tree / "one").files_parsed == 2
        assert self._texts(store) == {"ONE0", "ONE1", "two0", "two1"}
        assert self._stale(store) == {"two/f0.py", "two/f1.py"}

        # A person who stays in the folder reads nothing again.
        assert self._index(store, "2").refresh(tree / "one").files_parsed == 0

        root = tree if after == "the tree" else tree / "two"
        assert self._index(store, "2").refresh(root).files_parsed == 2
        assert self._texts(store) == {"ONE0", "ONE1", "TWO0", "TWO1"}
        assert self._index(store, "2").refresh(tree).files_parsed == 0

    def test_a_folder_that_ends_the_stopped_pass_of_the_tree(
        self, store, tree: Path
    ) -> None:
        """The folder shares the mark of the tree, and records the stamp."""
        self._index(store, "1", LineParser()).refresh(tree)
        index = self._index(store, "2")
        real = store.set_file

        def second_fails(path, *rest):
            if path.name == "f1.py":
                raise KeyboardInterrupt
            real(path, *rest)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(store, "set_file", second_fails)
            with pytest.raises(KeyboardInterrupt):
                index.refresh(tree)

        self._index(store, "2").refresh(tree / "one")
        assert store.chunking() == "2"
        assert self._index(store, "2").refresh(tree).files_parsed == 2
        assert self._texts(store) == {"ONE0", "ONE1", "TWO0", "TWO1"}

    def test_a_stop_as_the_stamp_is_recorded_leaves_the_files_outside_stale(
        self, store, tree: Path, monkeypatch
    ) -> None:
        """The stamp covers the whole store, so the stale marks come before it."""
        self._index(store, "1", LineParser()).refresh(tree)
        real = store.set_chunking

        def stops_after(stamp, expected=None) -> None:
            real(stamp, expected)
            if expected is not None:
                raise KeyboardInterrupt

        with monkeypatch.context() as patch:
            patch.setattr(store, "set_chunking", stops_after)
            with pytest.raises(KeyboardInterrupt):
                self._index(store, "2").refresh(tree / "one")

        assert store.chunking() == "2"
        assert self._index(store, "2").refresh(tree).files_parsed == 2
        assert self._texts(store) == {"ONE0", "ONE1", "TWO0", "TWO1"}

    def test_a_folder_with_no_file_leaves_the_others_stale(
        self, store, tree: Path
    ) -> None:
        self._index(store, "1", LineParser()).refresh(tree)
        (tree / "empty").mkdir()
        assert self._index(store, "2").refresh(tree / "empty").files_parsed == 0
        assert store.chunking() == "2"
        assert self._index(store, "2").refresh(tree).files_parsed == 4

    def test_a_folder_nobody_can_read_is_read_after_the_pass(
        self, store, tree: Path
    ) -> None:
        self._index(store, "1", LineParser()).refresh(tree)
        (tree / "two").chmod(0)
        try:
            assert self._index(store, "2").refresh(tree).files_parsed == 2
            assert self._index(store, "2").refresh(tree).files_parsed == 0
        finally:
            (tree / "two").chmod(0o755)
        assert self._texts(store) == {"ONE0", "ONE1", "two0", "two1"}

        assert self._index(store, "2").refresh(tree).files_parsed == 2
        assert self._texts(store) == {"ONE0", "ONE1", "TWO0", "TWO1"}
        assert self._index(store, "2").refresh(tree).files_parsed == 0

    def test_a_file_that_is_gone_still_leaves_the_index(
        self, store, tree: Path
    ) -> None:
        self._index(store, "1", LineParser()).refresh(tree)
        (tree / "one" / "f0.py").unlink()
        (tree / "two" / "f0.py").unlink()
        assert self._index(store, "2").refresh(tree / "one").files_removed == 1
        assert self._texts(store) == {"ONE1", "two0", "two1"}

        stats = self._index(store, "2").refresh(tree)
        assert (stats.files_parsed, stats.files_removed) == (1, 1)
        assert self._texts(store) == {"ONE1", "TWO1"}

    def test_a_rebuild_of_a_folder_marks_no_file_outside_it(
        self, store, tree: Path
    ) -> None:
        """The files outside hold the division of the stamp already."""
        self._index(store, "1").refresh(tree)
        rebuild = self._index(store, "1", rebuild=True)
        assert rebuild.refresh(tree / "one").files_parsed == 2
        assert self._stale(store) == set()
        assert rebuild.refresh(tree).files_parsed == 0

    def test_a_refresh_of_the_folder_after_the_pass_writes_nothing(
        self, tree: Path, tmp_path_factory
    ) -> None:
        """The mark is one write for each file outside, not one on each refresh."""
        from ish.adapters.vector_store.sqlite import SqliteVectorStore

        db = tmp_path_factory.mktemp("index") / "i.db"
        with SqliteVectorStore(db, model_id="m", root=tree, ranker=rank) as store:
            self._index(store, "1", LineParser()).refresh(tree)
            index = self._index(store, "2")
            index.refresh(tree / "one")
            assert self._stale(store) == {"two/f0.py", "two/f1.py"}
            before = _generation(db)
            index.refresh(tree / "one")
            assert _generation(db) == before


class CheckedStore(PurePythonVectorStore):
    """Keep each time that a pass records, and hold the store when told to."""

    def __init__(self) -> None:
        super().__init__(ranker=rank)
        self.checks: list[float] = []
        self.busy = False

    def writing(self, *, wait=False, on_wait=lambda: None):
        if self.busy:
            raise StoreBusy("held")
        return super().writing()

    def record_check(self, ended: float) -> None:
        super().record_check(ended)
        self.checks.append(ended)


class TestTheEndOfACompletePassIsRecorded:
    """Verify that only a pass over the whole tree of the index counts as a check."""

    @pytest.fixture()
    def checked(self) -> CheckedStore:
        return CheckedStore()

    @pytest.fixture()
    def tree(self, tmp_path: Path) -> Path:
        (tmp_path / "one").mkdir()
        (tmp_path / "one" / "a.py").write_text("a\n")
        (tmp_path / "b.py").write_text("b\n")
        return tmp_path

    def _index(self, store, at: float, **options) -> Index:
        return Index(
            scan=Scan(parsers=[LineParser()]),
            embedder=RecordingEmbedder(),
            vector_store=store,
            now=lambda: at,
            **options,
        )

    def test_with_a_change_and_with_none(self, checked, tree: Path) -> None:
        assert self._index(checked, 10.0).refresh(tree).changed
        assert not self._index(checked, 20.0, tree=tree).refresh(tree).changed
        assert checked.checks == [10.0, 20.0]

    def test_the_time_is_the_end_of_the_pass(self, checked, tree: Path) -> None:
        clock = iter([30.0])
        steps: list[str] = []

        def now() -> float:
            steps.append("asked")
            return next(clock)

        index = Index(
            scan=Scan(parsers=[LineParser()]),
            embedder=RecordingEmbedder(),
            vector_store=checked,
            now=now,
        )
        index.refresh(tree, lambda step: steps.append(step.stage))
        assert steps.count("asked") == 1
        assert steps[-1] == "asked"

    def test_not_after_a_pass_over_a_folder(self, checked, tree: Path) -> None:
        self._index(checked, 10.0, tree=tree).refresh(tree / "one")
        assert checked.checks == []

    @pytest.mark.parametrize("error", [KeyboardInterrupt, OSError])
    def test_not_after_a_pass_that_stops(self, checked, tree: Path, error) -> None:
        def stop(step) -> None:
            if step.stage == EMBED:
                raise error

        with pytest.raises(error):
            self._index(checked, 10.0).refresh(tree, stop)
        assert checked.checks == []

    @pytest.mark.parametrize("error", [FileSourceError, FileNotFoundError])
    def test_not_after_a_server_kept_back_a_changed_file(
        self, checked, monkeypatch, error
    ) -> None:
        """The server lists the tree, but gives only one of two changed files."""
        source = FakeSource({"a.py": b"alpha\n", "b.py": b"beta\n"})
        read = source.read

        def reads(path: str, *args, **kwargs) -> bytes:
            if path in source.lost:
                raise error(path)
            return read(path, *args, **kwargs)

        monkeypatch.setattr(source, "read", reads)
        files = Files({SOURCE_ROOT: source})

        times = iter([10.0, 30.0])
        index = Index(
            scan=Scan(parsers=[LineParser()], files=files),
            embedder=RecordingEmbedder(),
            vector_store=checked,
            now=lambda: next(times),
        )
        index.refresh(SOURCE_ROOT)
        source.put("a.py", b"gamma\n")
        source.put("b.py", b"delta\n")
        source.lost.add("b.py")
        assert index.refresh(SOURCE_ROOT).files_parsed == 1
        assert checked.checks == [10.0]
        # The same scan gets the file on the next pass.
        source.lost.clear()
        assert index.refresh(SOURCE_ROOT).files_parsed == 1
        assert checked.checks == [10.0, 30.0]

    @pytest.mark.parametrize("mode", [0o000, 0o311, 0o444])
    def test_not_when_nobody_can_list_the_tree(self, checked, tree: Path, mode) -> None:
        index = self._index(checked, 10.0)
        tree.chmod(mode)
        try:
            index.refresh(tree)
        finally:
            tree.chmod(0o755)
        assert checked.checks == []
        # The same scan sees the tree again.
        index.refresh(tree)
        assert checked.checks == [10.0]

    def test_a_file_as_the_tree_counts(self, checked, tree: Path) -> None:
        self._index(checked, 10.0).refresh(tree / "b.py")
        assert checked.checks == [10.0]

    def test_a_folder_or_a_file_that_nobody_can_read_does_not_stop_it(
        self, checked, tree: Path
    ) -> None:
        """Such a tree would otherwise never get a time."""
        (tree / "one").chmod(0)
        (tree / "b.py").chmod(0)
        (tree / "c.py").write_bytes(b"\xff\n")
        try:
            assert self._index(checked, 10.0).refresh(tree).files_parsed == 0
        finally:
            (tree / "one").chmod(0o755)
            (tree / "b.py").chmod(0o644)
        assert checked.checks == [10.0]

    def test_not_for_an_index_that_it_leaves(self, checked, tree: Path) -> None:
        checked.set_chunking("2:8000")
        stats = self._index(checked, 10.0, chunking="1:8000").refresh(tree)
        assert stats.left is not None
        assert checked.checks == []

    def test_not_for_an_index_that_another_program_holds(
        self, checked, tree: Path
    ) -> None:
        checked.busy = True
        with pytest.raises(StoreBusy):
            self._index(checked, 10.0).refresh(tree)
        assert checked.checks == []


class TestAMovedFileIsFoundThroughTheRefresh:
    """Verify a file that moved keeps its old place until its new one is written.

    A refresh dropped the files that were gone before it wrote the new
    ones, so the text of a moved file was in no place while the new
    place waited for its turn. A refresh that also embeds new texts
    keeps that gap open for as long as the embedding takes.
    """

    def test_a_reader_finds_the_text_at_one_place_at_least(
        self, embedder, tmp_path: Path
    ) -> None:
        (tmp_path / "old.py").write_text("alpha\nbeta\n")
        store = WatchedStore()
        build(embedder, store).refresh(tmp_path)
        (tmp_path / "old.py").rename(tmp_path / "new.py")
        store.seen.clear()

        stats = build(embedder, store).refresh(tmp_path)

        assert stats.files_removed == 1
        assert min(store.seen) == 2
        assert set(map(Path, store.file_stamps())) == {tmp_path / "new.py"}

    def test_a_refresh_that_stops_keeps_the_file_that_is_gone(
        self, embedder, tmp_path: Path, monkeypatch
    ) -> None:
        """A stale entry beats a hole. The next refresh drops it."""
        (tmp_path / "old.py").write_text("alpha\n")
        store = PurePythonVectorStore(ranker=rank)
        build(embedder, store).refresh(tmp_path)
        (tmp_path / "old.py").unlink()
        (tmp_path / "other.py").write_text("gamma\n")

        def down(texts):
            raise ConnectionError("the model is down")

        monkeypatch.setattr(embedder, "embed_documents", down)
        with pytest.raises(ConnectionError):
            build(embedder, store).refresh(tmp_path)
        assert set(map(Path, store.file_stamps())) == {tmp_path / "old.py"}

        monkeypatch.undo()
        stats = build(embedder, store).refresh(tmp_path)
        assert stats.files_removed == 1
        assert set(map(Path, store.file_stamps())) == {tmp_path / "other.py"}


class TestAMovedFileThatItsServerDoesNotGive:
    """Verify it keeps its old place while the server gives no text of the new one.

    A new title of one page of a wiki moves each page below it. When the wiki
    listed them and gave no text, the index held none of these pages.
    """

    @pytest.fixture()
    def source(self) -> FakeSource:
        """A tree with a file that moved, one that is gone, and one that stays."""
        return FakeSource({"old/a.py": b"alpha\n", "gone.py": b"go\n", "b.py": b"b\n"})

    def _move(self, embedder, source: FakeSource, **options) -> PurePythonVectorStore:
        store = PurePythonVectorStore(ranker=rank)
        self._refresh(embedder, store, source)
        source.put("new/a.py", source.files.pop("old/a.py"))
        del source.files["gone.py"]
        source.lost.add("new/a.py")
        self._refresh(embedder, store, source, **options)
        return store

    @staticmethod
    def _refresh(embedder, store, source: FakeSource, **options) -> None:
        files = Files({SOURCE_ROOT: source})
        build(embedder, store, files=files, root=SOURCE_ROOT, **options).refresh(
            SOURCE_ROOT
        )

    @staticmethod
    def _held(store) -> set[str]:
        return {
            Path(text).relative_to(SOURCE_ROOT).as_posix()
            for text in store.file_stamps()
        }

    def test_the_old_place_stays_and_no_other_one(self, embedder, source) -> None:
        store = self._move(embedder, source)
        assert self._held(store) == {"old/a.py", "b.py"}

    def test_it_leaves_once_the_new_place_is_ready(self, embedder, source) -> None:
        store = self._move(embedder, source)
        source.lost.clear()
        self._refresh(embedder, store, source)
        assert self._held(store) == {"new/a.py", "b.py"}

    def test_an_old_place_that_the_user_leaves_out_does_not_stay(
        self, embedder, source
    ) -> None:
        store = self._move(embedder, source, exclude=["old/.*"])
        assert self._held(store) == {"b.py"}


class TestAfterRefresh:
    """A refresh that changed the store tells what the store holds after it.

    A PDF parser keeps what docling made of each file, and forgets the
    files the store let go.
    """

    def _index(self, embedder, store, told: list) -> Index:
        return Index(
            scan=Scan(parsers=[LineParser()]),
            embedder=embedder,
            vector_store=store,
            after_refresh=lambda root, stored: told.append((root, set(stored))),
        )

    def test_a_refresh_that_writes_tells_the_root_and_every_stored_path(
        self, embedder, store, tmp_path: Path
    ) -> None:
        told: list = []
        (tmp_path / "a.py").write_text("alpha\n")
        (tmp_path / "b.py").write_text("beta\n")
        self._index(embedder, store, told).refresh(tmp_path)
        assert told == [(tmp_path, {tmp_path / "a.py", tmp_path / "b.py"})]

    def test_a_refresh_that_only_removes_tells_too(
        self, embedder, store, tmp_path: Path
    ) -> None:
        told: list = []
        (tmp_path / "a.py").write_text("alpha\n")
        (tmp_path / "b.py").write_text("beta\n")
        index = self._index(embedder, store, told)
        index.refresh(tmp_path)
        (tmp_path / "b.py").unlink()
        index.refresh(tmp_path)
        assert told[-1] == (tmp_path, {tmp_path / "a.py"})

    def test_a_refresh_that_changed_nothing_tells_nothing(
        self, embedder, store, tmp_path: Path
    ) -> None:
        told: list = []
        (tmp_path / "a.py").write_text("alpha\n")
        index = self._index(embedder, store, told)
        index.refresh(tmp_path)
        index.refresh(tmp_path)
        assert len(told) == 1


class Waiting:
    """A parser that cannot run here now, as docling with no extra."""

    language = "pdf"
    suffixes = frozenset({".pdf"})

    def __init__(self) -> None:
        self.calls = 0

    def parse(self, path: Path, source: str) -> Sequence[Chunk]:
        self.calls += 1
        raise ParserUnavailable("The pdf extra is not installed.")


class Counted(LineParser):
    """Note each file it reads."""

    def __init__(self) -> None:
        self.read: list[str] = []

    def parse(self, path: Path, source: str) -> Sequence[Chunk]:
        self.read.append(path.name)
        return super().parse(path, source)


class TestAParserThatCannotRunDoesNotHoldTheStamp:
    """A new stamp with a parser that cannot run read every file on every refresh.

    With docling chosen and no extra, 471 files took 0.31 s a refresh
    against 0.03 s, and each refresh moved the generation of the index,
    which drops the matrix of every reader. The waiting files stay stale
    on their own.
    """

    def _refresh(self, tmp_path: Path, stamp: str, counted, waiting):
        from ish.adapters.vector_store.sqlite import SqliteVectorStore

        store = SqliteVectorStore(
            tmp_path / "i.db", model_id="m", root=tmp_path, ranker=rank
        )
        try:
            stats = Index(
                scan=Scan(parsers=[counted, waiting]),
                embedder=RecordingEmbedder(),
                vector_store=store,
                chunking=stamp,
            ).refresh(tmp_path)
            return stats, store.chunking(), _generation(tmp_path / "i.db")
        finally:
            store.close()

    def test_the_stamp_is_kept_and_a_refresh_after_writes_nothing(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "a.py").write_text("alpha\n")
        (tmp_path / "b.py").write_text("beta\n")
        (tmp_path / "spec.pdf").write_text("%PDF")
        counted, waiting = Counted(), Waiting()
        self._refresh(tmp_path, "1", counted, waiting)
        counted.read.clear()

        stats, stamp, generation = self._refresh(tmp_path, "2", counted, waiting)
        assert (stats.files_parsed, stamp) == (2, "2")
        assert sorted(counted.read) == ["a.py", "b.py"]

        counted.read.clear()
        stats, stamp, again = self._refresh(tmp_path, "2", counted, waiting)
        assert (stats.files_parsed, stamp, counted.read) == (0, "2", [])
        assert again == generation
        # The waiting file is asked about again on each refresh.
        assert waiting.calls == 3


def _generation(db_path: Path) -> int:
    import sqlite3

    with sqlite3.connect(db_path) as db:
        row = db.execute("SELECT value FROM meta WHERE key = 'generation'").fetchone()
    return int(row[0])


class TestAShortageOfMemoryKeepsTheChunks:
    """A short shortage of memory dropped the chunks of a good file.

    The file then held a stamp, so no refresh read it again until somebody
    changed it.
    """

    class Short(LineParser):
        """Run out of memory while ``now`` is set."""

        now = False

        def parse(self, path: Path, source: str) -> Sequence[Chunk]:
            if self.now:
                raise MemoryError
            return super().parse(path, source)

    def test_the_next_refresh_reads_the_file(
        self, embedder, store, tmp_path: Path
    ) -> None:
        parser = self.Short()
        index = Index(
            scan=Scan(parsers=[parser]), embedder=embedder, vector_store=store
        )
        (tmp_path / "a.py").write_text("alpha\n")
        index.refresh(tmp_path)

        (tmp_path / "a.py").write_text("alpha\nbeta\n")
        parser.now = True
        assert index.refresh(tmp_path).files_parsed == 0
        assert len(store.chunks()) == 1

        parser.now = False
        assert index.refresh(tmp_path).files_parsed == 1
        assert len(store.chunks()) == 2


class Blockable(Files):
    """Files where one name cannot be read while it is blocked."""

    def __init__(self, name: str) -> None:
        super().__init__()
        self.name = name
        self.blocked = False

    def read_stamped(self, path: Path, *rest) -> tuple[bytes, FileStamp]:
        if self.blocked and path.name == self.name:
            raise PermissionError(13, "Permission denied", str(path))
        return super().read_stamped(path, *rest)


class TestAFileNobodyCanReadDoesNotHoldTheStamp:
    """A new stamp read every file on every refresh when one file failed.

    One file that no encoding decodes, or that a disk refuses, kept the
    old stamp for ever. Each refresh then read and wrote every row again,
    and moved the generation of the index, which drops the matrix of
    every reader. The failed file stays stale on its own.
    """

    def _refresh(
        self,
        tmp_path: Path,
        stamp: str,
        counted: Counted,
        files: Files | None = None,
        encodings: tuple[str, ...] = (),
    ):
        from ish.adapters.vector_store.sqlite import SqliteVectorStore

        store = SqliteVectorStore(
            tmp_path / "i.db", model_id="m", root=tmp_path, ranker=rank
        )
        try:
            stats = Index(
                scan=Scan(parsers=[counted], files=files, encodings=encodings),
                embedder=RecordingEmbedder(),
                vector_store=store,
                chunking=stamp,
            ).refresh(tmp_path)
            texts = sorted(c.symbol or "" for c in store.chunks())
            return stats, store.chunking(), _generation(tmp_path / "i.db"), texts
        finally:
            store.close()

    def test_a_file_that_does_not_decode_and_was_never_stored(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "a.py").write_text("alpha\n")
        (tmp_path / "b.py").write_text("beta\n")
        (tmp_path / "odd.py").write_bytes(b"caf\xe9\n")
        counted = Counted()
        self._refresh(tmp_path, "1", counted)
        counted.read.clear()

        stats, stamp, generation, texts = self._refresh(tmp_path, "2", counted)
        assert (stats.files_parsed, stamp, texts) == (2, "2", ["alpha", "beta"])

        counted.read.clear()
        stats, stamp, again, texts = self._refresh(tmp_path, "2", counted)
        assert (stats.files_parsed, stamp, counted.read) == (0, "2", [])
        assert (again, texts) == (generation, ["alpha", "beta"])

    def test_a_file_that_no_longer_decodes_keeps_its_chunks_and_is_read_later(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "a.py").write_text("alpha\n")
        (tmp_path / "odd.py").write_bytes("caf\xe9\n".encode("cp1252"))
        counted = Counted()
        _s, _c, _g, texts = self._refresh(tmp_path, "1", counted, encodings=("cp1252",))
        assert texts == ["alpha", "caf\xe9"]
        counted.read.clear()

        stats, stamp, generation, texts = self._refresh(tmp_path, "2", counted)
        assert (stats.files_parsed, stamp) == (1, "2")
        assert texts == ["alpha", "caf\xe9"]

        counted.read.clear()
        stats, stamp, again, texts = self._refresh(tmp_path, "2", counted)
        assert (stats.files_parsed, stamp, counted.read) == (0, "2", [])
        assert (again, texts) == (generation, ["alpha", "caf\xe9"])

        stats, _stamp, later, _texts = self._refresh(
            tmp_path, "2", counted, encodings=("cp1252",)
        )
        assert (stats.files_parsed, counted.read) == (1, ["odd.py"])
        assert later > again

    def test_a_file_that_cannot_be_read_for_one_pass_is_read_under_the_new_stamp(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "a.py").write_text("alpha\n")
        (tmp_path / "b.py").write_text("beta\n")
        files = Blockable("b.py")
        counted = Counted()
        self._refresh(tmp_path, "1", counted, files)
        counted.read.clear()

        files.blocked = True
        stats, stamp, generation, texts = self._refresh(tmp_path, "2", counted, files)
        assert (stats.files_parsed, stamp) == (1, "2")
        assert texts == ["alpha", "beta"]

        counted.read.clear()
        stats, stamp, again, texts = self._refresh(tmp_path, "2", counted, files)
        assert (stats.files_parsed, stamp, counted.read) == (0, "2", [])
        assert (again, texts) == (generation, ["alpha", "beta"])

        files.blocked = False
        stats, _stamp, later, texts = self._refresh(tmp_path, "2", counted, files)
        assert (stats.files_parsed, counted.read) == (1, ["b.py"])
        assert (later > again, texts) == (True, ["alpha", "beta"])
        counted.read.clear()
        stats, _stamp, last, _texts = self._refresh(tmp_path, "2", counted, files)
        assert (stats.files_parsed, counted.read, last) == (0, [], later)

    def test_a_pass_that_stops_with_an_exception_records_no_stamp(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "a.py").write_text("alpha\n")
        (tmp_path / "boom.py").write_text("beta\n")
        counted = Counted()
        self._refresh(tmp_path, "1", counted)

        class Stops(Counted):
            def parse(self, path: Path, source: str) -> Sequence[Chunk]:
                if path.name == "boom.py":
                    raise KeyboardInterrupt("stop")
                return super().parse(path, source)

        with pytest.raises(KeyboardInterrupt, match="stop"):
            self._refresh(tmp_path, "2", Stops())
        from ish.adapters.vector_store.sqlite import SqliteVectorStore

        store = SqliteVectorStore(
            tmp_path / "i.db", model_id="m", root=tmp_path, ranker=rank
        )
        try:
            assert re.fullmatch("unfinished:[0-9a-f]{8}:2", store.chunking())
        finally:
            store.close()

    def test_a_rebuild_ends_with_a_file_that_does_not_decode(
        self, embedder, store, tmp_path: Path
    ) -> None:
        (tmp_path / "a.py").write_text("alpha\n")
        (tmp_path / "odd.py").write_bytes(b"caf\xe9\n")
        counted = Counted()
        index = Index(
            scan=Scan(parsers=[counted]),
            embedder=embedder,
            vector_store=store,
            rebuild=True,
        )
        index.refresh(tmp_path)
        counted.read.clear()

        index.refresh(tmp_path)
        assert counted.read == []


class Failing(FakeSource):
    """A source that cannot read the names in ``fail``, and notes each try."""

    def __init__(self, files) -> None:
        super().__init__(files)
        self.fail: set[str] = set()
        self.attempts: list[str] = []

    def read(self, path, stamp=None):
        self.attempts.append(path)
        if path in self.fail:
            raise OSError(f"cannot read {path}")
        return super().read(path, stamp)


class TestAChangedFileThatCannotBeReadKeepsItsVersion:
    """A file of a server that cannot be read stays at the version its rows hold.

    A session reads the text of a stored file at the stored version, so
    the lines of a chunk match the text. Dropping that version for a file
    that changed made a session read the newest text under the old lines.
    """

    def _refresh(self, tmp_path: Path, stamp: str, source):
        from ish.adapters.vector_store.sqlite import SqliteVectorStore

        store = SqliteVectorStore(
            tmp_path / "i.db", model_id="m", root=SOURCE_ROOT, ranker=rank
        )
        try:
            stats = Index(
                scan=Scan(
                    parsers=[LineParser()],
                    files=Files({SOURCE_ROOT: source}),
                    root=SOURCE_ROOT,
                ),
                embedder=RecordingEmbedder(),
                vector_store=store,
                chunking=stamp,
            ).refresh(SOURCE_ROOT)
            held = {
                Path(path).name: stamp.mtime_ns
                for path, stamp in store.file_stamps().items()
            }
            texts = sorted(c.symbol or "" for c in store.chunks())
            return stats, held, texts, store.chunking(), _generation(tmp_path / "i.db")
        finally:
            store.close()

    def test_an_ordinary_refresh_marks_nothing(self, tmp_path: Path) -> None:
        source = Failing({"a.py": b"alpha\n"})
        self._refresh(tmp_path, "1", source)
        source.put("a.py", b"gamma\n")
        source.fail = {"a.py"}
        try:
            stats, held, texts, _stamp, generation = self._refresh(
                tmp_path, "1", source
            )
            assert (stats.files_parsed, held, texts) == (0, {"a.py": 1}, ["alpha"])
            _stats, held, texts, _stamp, again = self._refresh(tmp_path, "1", source)
            assert (held, texts, again) == ({"a.py": 1}, ["alpha"], generation)
        finally:
            source.fail = set()

        stats, held, texts, _stamp, later = self._refresh(tmp_path, "1", source)
        assert (stats.files_parsed, held, texts) == (1, {"a.py": 2}, ["gamma"])
        assert later > generation

    def test_a_full_pass_marks_only_the_file_that_did_not_change(
        self, tmp_path: Path
    ) -> None:
        source = Failing({"a.py": b"alpha\n", "b.py": b"beta\n", "c.py": b"core\n"})
        self._refresh(tmp_path, "1", source)
        source.put("a.py", b"gamma\n")
        source.fail = {"a.py", "b.py"}
        try:
            stats, held, _texts, stamp, generation = self._refresh(
                tmp_path, "2", source
            )
            assert (stats.files_parsed, stamp) == (1, "2")
            assert held == {"a.py": 1, "b.py": -1, "c.py": 1}
            source.attempts.clear()
            _stats, again_held, _texts, _stamp, again = self._refresh(
                tmp_path, "2", source
            )
            assert (again_held, again, source.attempts) == (
                held,
                generation,
                ["a.py", "b.py"],
            )
        finally:
            source.fail = set()

        source.attempts.clear()
        stats, held, texts, _stamp, _gen = self._refresh(tmp_path, "2", source)
        assert (stats.files_parsed, sorted(source.attempts)) == (2, ["a.py", "b.py"])
        assert held == {"a.py": 2, "b.py": 1, "c.py": 1}
        assert texts == ["beta", "core", "gamma"]


class Docling(Waiting):
    """docling: it cannot run until the extra arrives, then it reads."""

    def __init__(self) -> None:
        super().__init__()
        self.ready = False

    def parse(self, path: Path, source: str) -> Sequence[Chunk]:
        if not self.ready:
            return super().parse(path, source)
        self.calls += 1
        return [Chunk(path, "by docling\n", "section", "pdf", "1 Scope", 1, 1)]


class TextPdf(LineParser):
    language = "pdf"
    suffixes = frozenset({".pdf"})


class TestASwitchedPdfIsReadOnceItsParserRuns:
    """text, then docling with no extra, then the extra: the PDF is read again.

    The deferring pass recorded the new stamp, and the PDF kept the stamp
    of its text pass. It was never stale again, and kept its text chunks
    under the docling stamp until the file changed.
    """

    def _refresh(self, tmp_path: Path, stamp: str, pdf_parser):
        from ish.adapters.vector_store.sqlite import SqliteVectorStore

        store = SqliteVectorStore(
            tmp_path / "i.db", model_id="m", root=tmp_path, ranker=rank
        )
        try:
            stats = Index(
                scan=Scan(parsers=[LineParser(), pdf_parser]),
                embedder=RecordingEmbedder(),
                vector_store=store,
                chunking=stamp,
            ).refresh(tmp_path)
            texts = sorted(
                c.symbol or "" for c in store.chunks() if c.path.suffix == ".pdf"
            )
            return stats, _generation(tmp_path / "i.db"), texts
        finally:
            store.close()

    def test_the_next_refresh_with_docling_replaces_the_text_chunks(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "a.py").write_text("alpha\n")
        (tmp_path / "spec.pdf").write_text("from text\n")
        self._refresh(tmp_path, "8", TextPdf())

        docling = Docling()
        stats, switched, texts = self._refresh(tmp_path, "8:pdf=docling", docling)
        # Search still finds the PDF by its text chunks meanwhile.
        assert (stats.files_parsed, texts) == (1, ["from text"])
        for _ in range(2):
            stats, generation, texts = self._refresh(tmp_path, "8:pdf=docling", docling)
            assert (stats.files_parsed, generation, texts) == (
                0,
                switched,
                ["from text"],
            )

        docling.ready = True
        stats, generation, texts = self._refresh(tmp_path, "8:pdf=docling", docling)
        assert (stats.files_parsed, texts) == (1, ["1 Scope"])
        assert generation > switched
        stats, again, _texts = self._refresh(tmp_path, "8:pdf=docling", docling)
        assert (stats.files_parsed, again) == (0, generation)


class FakeClock:
    """A clock that moves only when a fake parser moves it."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class SlowParser(LineParser):
    """Take a fixed time of the fake clock for each file, as docling does."""

    def __init__(self, clock: FakeClock, seconds: float, events: list[str]) -> None:
        self.clock = clock
        self.seconds = seconds
        self.events = events

    def parse(self, path: Path, source: str) -> Sequence[Chunk]:
        self.clock.now += self.seconds
        if "STOP" in source:
            raise KeyboardInterrupt
        self.events.append(f"parse:{path.name}")
        return super().parse(path, source)


class EventStore(PurePythonVectorStore):
    """Add each vector batch and each file to the list the parser adds to."""

    def __init__(self, events: list[str]) -> None:
        super().__init__(ranker=rank)
        self.events = events

    def add_vectors(self, vectors):
        self.events.append(f"vectors:{len(vectors)}")
        super().add_vectors(vectors)

    def set_file(self, path, stamp, chunks, *rest):
        self.events.append(f"file:{path.name}")
        super().set_file(path, stamp, chunks, *rest)


class TestARunWritesWhatItParsedAfterEachBound:
    """A run writes the files it parsed after each ``PARSE_SECONDS`` of parsing.

    A tree of a few thousand pages of PDF must not wait for hours before
    its first vector. A run that stops keeps what it wrote, and a search
    finds each batch of files as it lands.
    """

    def _refresh(self, tree: Path, store, seconds: float, steps=None) -> IndexStats:
        """Refresh *tree* with a parser that takes *seconds* for each file."""
        clock = FakeClock()
        events = getattr(store, "events", [])
        return Index(
            scan=Scan(parsers=[SlowParser(clock, seconds, events)]),
            embedder=RecordingEmbedder(),
            vector_store=store,
            clock=clock,
        ).refresh(tree, steps)

    def test_the_first_vector_is_written_before_the_last_file_is_parsed(
        self, tmp_path: Path
    ) -> None:
        from ish.application.index import PARSE_SECONDS

        for name in ("a", "b", "c"):
            (tmp_path / f"{name}.py").write_text(f"{name}\n")
        store = EventStore([])
        self._refresh(tmp_path, store, PARSE_SECONDS)

        assert store.events == [
            "parse:a.py",
            "vectors:1",
            "file:a.py",
            "parse:b.py",
            "vectors:1",
            "file:b.py",
            "parse:c.py",
            "vectors:1",
            "file:c.py",
        ]

    def test_fast_files_are_parsed_together_before_they_are_embedded(
        self, tmp_path: Path
    ) -> None:
        """A tree that parses inside the bound embeds once, with its whole total."""
        from ish.application.index import PARSE_SECONDS

        for name in ("a", "b", "c"):
            (tmp_path / f"{name}.py").write_text(f"{name}\n")
        store = EventStore([])
        self._refresh(tmp_path, store, PARSE_SECONDS / 4)

        assert store.events == [
            "parse:a.py",
            "parse:b.py",
            "parse:c.py",
            "vectors:3",
            "file:a.py",
            "file:b.py",
            "file:c.py",
        ]

    def test_a_run_stopped_in_a_parse_keeps_the_files_before_it(
        self, tmp_path: Path
    ) -> None:
        from ish.application.index import PARSE_SECONDS

        (tmp_path / "a.py").write_text("a\n")
        (tmp_path / "b.py").write_text("b\n")
        (tmp_path / "c.py").write_text("STOP\n")
        store = EventStore([])
        with pytest.raises(KeyboardInterrupt):
            self._refresh(tmp_path, store, PARSE_SECONDS)

        assert {Path(p).name for p in store.file_stamps()} == {"a.py", "b.py"}
        assert len(store.chunks()) == 2

    def test_progress_counts_every_batch_of_the_run(self, tmp_path: Path) -> None:
        from ish.application.index import PARSE_SECONDS
        from ish.application.progress import EMBED

        (tmp_path / "a.py").write_text("one\ntwo\n")
        (tmp_path / "b.py").write_text("three\n")
        steps = []
        stats = self._refresh(
            tmp_path, PurePythonVectorStore(ranker=rank), PARSE_SECONDS, steps.append
        )

        embeds = [(s.done, s.total) for s in steps if s.stage == EMBED]
        assert embeds == [(0, 2), (2, 2), (2, 3), (3, 3)]
        assert stats.vectors_embedded == 3


class OneLineParser(LineParser):
    """Give one chunk for each word, all with the text of the whole file.

    A parser gives the definitions on one line of a generated file so.
    """

    def parse(self, path: Path, source: str) -> list[Chunk]:
        return [
            Chunk(path, source, "function", self.language, word, 1, 1)
            for word in source.split()
        ]


class WeighedStore(EventStore):
    """Note the memory in use at each ask for vectors, and keep no chunk."""

    def __init__(self) -> None:
        super().__init__([])
        self.held: list[int] = []

    def missing_vectors(self, hashes):
        self.held.append(tracemalloc.get_traced_memory()[0])
        return super().missing_vectors(hashes)

    def set_file(self, path, stamp, chunks, *rest):
        self.events.append(f"file:{path.name}")


class ForgetfulEmbedder(RecordingEmbedder):
    """Keep no text that it embedded."""

    def embed_documents(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        return [[float(len(text))] for text in texts]


class TestARunHoldsTheTextOfOneBatch:
    """A run writes what it parsed when the characters it holds pass a bound.

    A parser can read gigabytes inside ``PARSE_SECONDS``, and a run holds
    each chunk that it parsed until it writes it.
    """

    def _refresh(self, tree: Path, store, parser=None) -> IndexStats:
        """Refresh *tree* on a clock that stands still."""
        parser = parser or SlowParser(FakeClock(), 0, store.events)
        return Index(
            scan=Scan(parsers=[parser]),
            embedder=ForgetfulEmbedder(),
            vector_store=store,
            clock=FakeClock(),
        ).refresh(tree)

    def test_a_batch_past_the_characters_is_written_before_the_next_parse(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setattr("ish.application.index.BATCH_CHARS", 20)
        for name in ("a", "b", "c"):
            (tmp_path / f"{name}.py").write_text(name * 12 + "\n")
        store = EventStore([])
        stats = self._refresh(tmp_path, store)

        assert store.events == [
            "parse:a.py",
            "vectors:1",
            "file:a.py",
            "parse:b.py",
            "vectors:1",
            "file:b.py",
            "parse:c.py",
            "vectors:1",
            "file:c.py",
        ]
        assert (stats.files_parsed, stats.chunks_indexed) == (3, 3)

    def test_a_text_that_chunks_share_counts_once(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """Two files of 100 characters, each with 20 chunks of the whole line."""
        monkeypatch.setattr("ish.application.index.BATCH_CHARS", 1_000)
        for name in ("a", "b"):
            words = (f"{name}{number:03}" for number in range(20))
            (tmp_path / f"{name}.py").write_text(" ".join(words) + "\n")
        store = EventStore([])
        self._refresh(tmp_path, store, OneLineParser())

        assert store.events == ["vectors:40", "file:a.py", "file:b.py"]

    def test_the_chunks_of_one_line_hold_its_text_once(self, tmp_path: Path) -> None:
        """200 chunks on a line of 100,000 characters are 20 MB as 200 texts."""
        words = " ".join(f"{number:0499}" for number in range(200))
        (tmp_path / "a.py").write_text(words + "\n")
        store = WeighedStore()
        tracemalloc.start()
        try:
            stats = self._refresh(tmp_path, store, OneLineParser())
        finally:
            tracemalloc.stop()

        assert stats.vectors_embedded == 200
        assert max(store.held) < 2_000_000

    def test_a_run_keeps_no_text_that_it_wrote(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setattr("ish.application.index.BATCH_CHARS", 1)
        for number in range(20):
            (tmp_path / f"{number:02}.py").write_text(f"{number:0100000}\n")
        store = WeighedStore()
        tracemalloc.start()
        try:
            stats = self._refresh(tmp_path, store)
        finally:
            tracemalloc.stop()

        assert (stats.files_parsed, stats.chunks_indexed) == (20, 20)
        assert len(store.held) == 20
        assert max(store.held) < 1_000_000


class SlowPdf(SlowParser):
    """A parser that sets ``slow``, as the PDF parser does with docling."""

    language = "pdf"
    suffixes = frozenset({".pdf"})
    slow = True


class TimedStore(EventStore):
    """Note the time of the clock at each write, and each ask for vectors."""

    def __init__(self, events: list[str], clock: FakeClock) -> None:
        super().__init__(events)
        self.clock = clock

    def missing_vectors(self, hashes):
        self.events.append(f"missing:{len(hashes)}")
        return super().missing_vectors(hashes)

    def set_file(self, path, stamp, chunks, *rest):
        self.events.append(f"at:{self.clock.now:g}")
        super().set_file(path, stamp, chunks, *rest)


class TestASlowParserDoesNotHoldBackTheFilesBeforeIt:
    """A run writes what it parsed before the parse of a file of a slow parser.

    A fast file parsed before a slow one is written before the slow
    parse starts, inside the bound of 30 s too. A run stopped in the
    slow parse keeps it.
    """

    def _refresh(self, tree: Path, store: TimedStore) -> IndexStats:
        """Refresh *tree*: a .py file takes 1 s, a .pdf file takes 3000 s."""
        return Index(
            scan=Scan(
                parsers=[
                    SlowParser(store.clock, 1, store.events),
                    SlowPdf(store.clock, 3000, store.events),
                ]
            ),
            embedder=RecordingEmbedder(),
            vector_store=store,
            clock=store.clock,
        ).refresh(tree)

    def test_a_fast_file_is_written_before_the_slow_parse_starts(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "a.py").write_text("a\n")
        (tmp_path / "b.pdf").write_text("b\n")
        (tmp_path / "c.py").write_text("c\n")
        store = TimedStore([], FakeClock())
        self._refresh(tmp_path, store)

        assert store.events == [
            "parse:a.py",
            "missing:1",
            "vectors:1",
            "at:1",
            "file:a.py",
            "parse:b.pdf",
            "missing:1",
            "vectors:1",
            "at:3001",
            "file:b.pdf",
            "parse:c.py",
            "missing:1",
            "vectors:1",
            "at:3002",
            "file:c.py",
        ]

    def test_a_run_stopped_in_the_slow_parse_keeps_the_fast_file(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "a.py").write_text("a\n")
        (tmp_path / "b.pdf").write_text("STOP\n")
        store = TimedStore([], FakeClock())
        with pytest.raises(KeyboardInterrupt):
            self._refresh(tmp_path, store)

        assert {Path(p).name for p in store.file_stamps()} == {"a.py"}

    def test_two_slow_files_in_a_row_write_no_empty_batch(self, tmp_path: Path) -> None:
        (tmp_path / "a.pdf").write_text("a\n")
        (tmp_path / "b.pdf").write_text("b\n")
        store = TimedStore([], FakeClock())
        self._refresh(tmp_path, store)

        assert store.events == [
            "parse:a.pdf",
            "missing:1",
            "vectors:1",
            "at:3000",
            "file:a.pdf",
            "parse:b.pdf",
            "missing:1",
            "vectors:1",
            "at:6000",
            "file:b.pdf",
        ]

    def test_a_parser_with_no_hint_is_not_slow(self, tmp_path: Path) -> None:
        """A parser of a plugin, or a fake, that does not set ``slow``."""
        scan = Scan(parsers=[LineParser(), SlowPdf(FakeClock(), 1, [])])
        assert (scan.slow(tmp_path / "a.py"), scan.slow(tmp_path / "a.pdf")) == (
            False,
            True,
        )


class TimedEmbedder(RecordingEmbedder):
    """Take 10 ms of the fake clock for each text, 100 chunks a second."""

    def __init__(self, clock: FakeClock) -> None:
        super().__init__()
        self.clock = clock

    def embed_documents(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        self.clock.now += 0.01 * len(texts)
        return super().embed_documents(texts)


class TestTheBusyLineCountsNoParseAsEmbedding:
    """A batch embedded in the middle of a run is followed by a read step.

    The read step resets the rate of the busy line. The line then gives
    the rate of the embedding alone, and says that the run reads while
    it parses.
    """

    def test_the_rate_is_that_of_the_embedding_alone(self, tmp_path: Path) -> None:
        from ish.application.index import PARSE_SECONDS
        from ish.interfaces.busy import Pacer

        for name in ("a", "b", "c"):
            lines = "".join(f"{name}{n}\n" for n in range(10))
            (tmp_path / f"{name}.py").write_text(lines)
        clock = FakeClock()
        pacer = Pacer(clock)
        shown: list[str] = []
        Index(
            scan=Scan(parsers=[SlowParser(clock, PARSE_SECONDS, [])]),
            embedder=TimedEmbedder(clock),
            vector_store=PurePythonVectorStore(ranker=rank),
            clock=clock,
        ).refresh(tmp_path, lambda step: shown.append(pacer.describe(step)))

        assert shown == [
            "Looking for source files",
            "Reading 1 of 3 files",
            "Embedding 10 chunks (0 reused)",
            "Embedded 10 of 10 chunks, 100.0 chunks/s, about 1 s left",
            "Reading 2 of 3 files",
            "Embedded 10 of 20 chunks",
            "Embedded 20 of 20 chunks, 100.0 chunks/s, about 1 s left",
            "Reading 3 of 3 files",
            "Embedded 20 of 30 chunks",
            "Embedded 30 of 30 chunks, 100.0 chunks/s, about 1 s left",
        ]


class TestAStoredPathIsComparedAsThePlatformComparesIt:
    """Verify a stored path in another letter case still names the file.

    A store gives each path as text, and a platform that folds case
    compares two spellings of one path as equal. A root typed in another
    case then finds the stamps of its files, parses nothing again, and
    drops no file.
    """

    class Shouting(PurePythonVectorStore):
        """Hold each path in capitals, as another spelling of the same root."""

        def file_stamps(self):
            return {
                text.upper(): stamp for text, stamp in super().file_stamps().items()
            }

    @pytest.fixture()
    def folding(self, monkeypatch) -> None:
        from types import SimpleNamespace

        from ish.application import index as module

        monkeypatch.setattr(
            module, "os", SimpleNamespace(path=SimpleNamespace(normcase=str.lower))
        )

    def test_the_files_are_fresh(self, embedder, folding, tmp_path: Path) -> None:
        (tmp_path / "a.py").write_text("alpha\n")
        store = self.Shouting(ranker=rank)
        build(embedder, store).refresh(tmp_path)
        stats = build(embedder, store).refresh(tmp_path)
        assert stats == IndexStats(files_seen=1)

    def test_the_files_are_not_orphans(self, embedder, folding, tmp_path: Path) -> None:
        (tmp_path / "a.py").write_text("alpha\n")
        store = self.Shouting(ranker=rank)
        build(embedder, store).refresh(tmp_path)
        (tmp_path / "b.py").write_text("beta\n")
        stats = build(embedder, store).refresh(tmp_path)
        assert stats.files_removed == 0
        assert stats.files_parsed == 1

    def test_a_platform_that_keeps_case_keeps_the_mapping(self) -> None:
        from ish.application.index import _folded

        stamps = {"/T/a.py": FileStamp(1, 2)}
        assert _folded(stamps) is stamps

    def test_a_platform_that_folds_case_gets_a_copy(self, folding) -> None:
        from ish.application.index import _folded

        stamps = {"/T/a.py": FileStamp(1, 2)}
        assert _folded(stamps) == {"/t/a.py": FileStamp(1, 2)}


class TestTheStoreGivesPathsAsText:
    """Verify a refresh needs no ``Path`` for a file that it does not ask about."""

    def test_the_hook_after_a_refresh_gets_paths(
        self, embedder, store, tmp_path: Path
    ) -> None:
        told: list[tuple[Path, list[Path]]] = []
        (tmp_path / "a.py").write_text("alpha\n")
        index = Index(
            scan=Scan(parsers=[LineParser()]),
            embedder=embedder,
            vector_store=store,
            after_refresh=lambda root, paths: told.append((root, list(paths))),
        )
        index.refresh(tmp_path)
        assert told == [(tmp_path, [tmp_path / "a.py"])]


class Died(BaseException):
    """End a run as the end of its process does: no ``except`` of ish sees it."""


class KillingParser(LineParser):
    """Die in the parse of a text with a word of *kills*."""

    def __init__(self, *kills: str) -> None:
        self.kills = kills
        self.read: list[str] = []

    def parse(self, path: Path, source: str) -> Sequence[Chunk]:
        self.read.append(path.name)
        if any(word in source for word in self.kills):
            raise Died
        return super().parse(path, source)


class TestAFileThatKillsItsProcess:
    """The daemon gives the parse that ended two processes to each later run."""

    @pytest.fixture()
    def tree(self, tmp_path: Path) -> Path:
        for name in ("a", "b", "c"):
            (tmp_path / f"{name}.py").write_text(f"{name}1\n")
        return tmp_path

    def refresh(self, store, tree: Path, parser, leave=(), chunking: str = "1"):
        """Refresh *tree*. Return what the run said of each parse."""
        told: list[Attempt | None] = []
        index = Index(
            scan=Scan(parsers=[parser]),
            embedder=RecordingEmbedder(),
            vector_store=store,
            chunking=chunking,
            attempts=Attempts(leave, told.append),
        )
        try:
            index.refresh(tree)
        except Died:
            pass
        return told

    def symbols(self, store) -> set[str]:
        return {chunk.symbol for chunk in store.chunks()}

    def test_the_last_name_is_the_file_and_none_follows_another_parse(
        self, store, tree: Path
    ) -> None:
        (tree / "b.py").write_text("KILL\n")
        told = self.refresh(store, tree, KillingParser("KILL"))
        assert [None if a is None else a.path.name for a in told] == [
            "a.py",
            None,
            "b.py",
        ]

    def test_it_keeps_its_chunks_and_stays_stale_and_the_others_come(
        self, store, tree: Path, caplog
    ) -> None:
        self.refresh(store, tree, LineParser())
        for name in ("b", "c"):
            (tree / f"{name}.py").write_text("KILL 2\n" if name == "b" else "c22\n")
        parser = KillingParser("KILL")
        bad = self.refresh(store, tree, parser)[-1]
        assert bad is not None
        with caplog.at_level("INFO", "ish"):
            self.refresh(store, tree, parser, [bad])
        assert self.symbols(store) == {"a1", "b1", "c22"}
        assert store.file_stamps()[str(tree / "b.py")] != bad.stamp
        assert f"Leave {tree / 'b.py'}: " in caplog.text

    def test_a_changed_file_and_other_parsers_try_it_again(
        self, store, tree: Path
    ) -> None:
        (tree / "b.py").write_text("KILL\n")
        bad = self.refresh(store, tree, KillingParser("KILL"))[-1]
        assert bad is not None
        # A parser of the user gives another stamp when somebody corrects it.
        fixed = KillingParser()
        self.refresh(store, tree, fixed, [bad], chunking="2")
        assert fixed.read == ["a.py", "b.py", "c.py"]
        (tree / "b.py").write_text("b is correct\n")
        changed = KillingParser("KILL")
        self.refresh(store, tree, changed, [bad], chunking="2")
        assert changed.read == ["b.py"]

    def test_it_holds_no_new_chunking_back(self, store, tree: Path) -> None:
        """Each later refresh read every file of the tree again."""
        self.refresh(store, tree, LineParser())
        killer = KillingParser("b1")
        bad = self.refresh(store, tree, killer, chunking="2")[-1]
        assert bad is not None
        self.refresh(store, tree, killer, [bad], chunking="2")
        assert store.chunking() == "2"
        assert store.file_stamps()[str(tree / "b.py")] == STALE
        killer.read.clear()
        self.refresh(store, tree, killer, [bad], chunking="2")
        assert killer.read == []
        assert self.symbols(store) == {"a1", "b1", "c1"}


class TestARunGivesASign:
    """A program that follows a run takes a long silence for a run that hangs."""

    def test_each_slow_parse_starts_with_a_step(
        self, embedder, store, tmp_path: Path
    ) -> None:
        """A run of files that nobody could read gave no step for all of them."""
        clock = FakeClock()

        class Unread(SlowParser):
            def parse(self, path: Path, source: str) -> Sequence[Chunk]:
                super().parse(path, source)
                raise OSError("not now")

        for name in "abc":
            (tmp_path / f"{name}.py").write_text("x\n")
        steps: list[tuple[str, int, float]] = []
        Index(
            scan=Scan(parsers=[Unread(clock, 4000, [])]),
            embedder=embedder,
            vector_store=store,
            clock=clock,
        ).refresh(tmp_path, lambda s: steps.append((s.stage, s.done, clock.now)))
        start = steps[0][2]
        assert [(done, at - start) for stage, done, at in steps if stage == READ] == [
            (1, 0),
            (2, 4000),
            (3, 8000),
        ]

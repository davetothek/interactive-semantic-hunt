"""Test the Pure Python vector store adapter."""

from pathlib import Path

import pytest

from ish.adapters.vector_store.pure_python import (
    PurePythonVectorStore,
    cosine_similarity,
)
from ish.application.ranking import rank
from ish.domain.chunk import Chunk
from ish.domain.stamp import FileStamp

STAMP = FileStamp(mtime_ns=1, size=1)


def make_chunk(name: str, path: str = "foo.py", line: int = 1) -> Chunk:
    """Build a dummy chunk for testing."""
    return Chunk(
        path=Path(path),
        text="pass",
        kind="function",
        language="python",
        symbol=name,
        start_line=line,
        end_line=line + 1,
    )


class TestCosineSimilarity:
    """Verify the pure math implementation of cosine similarity."""

    def test_identical_vectors(self) -> None:
        assert cosine_similarity([1.0, 0.0], [1.0, 0.0]) == 1.0

    def test_orthogonal_vectors(self) -> None:
        assert cosine_similarity([1.0, 0.0], [0.0, 1.0]) == 0.0

    def test_opposite_vectors(self) -> None:
        assert cosine_similarity([1.0, 0.0], [-1.0, 0.0]) == -1.0

    def test_zero_vector(self) -> None:
        # A zero-magnitude vector should not raise ZeroDivisionError
        assert cosine_similarity([0.0, 0.0], [1.0, 0.0]) == 0.0
        assert cosine_similarity([1.0, 0.0], [0.0, 0.0]) == 0.0

    def test_dimension_mismatch_raises(self) -> None:
        # A silent prefix comparison would return a wrong score.
        with pytest.raises(ValueError):
            cosine_similarity([1.0, 0.0, 0.0], [1.0, 0.0])


@pytest.fixture()
def store() -> PurePythonVectorStore:
    return PurePythonVectorStore(ranker=rank)


class TestIndexMaintenance:
    """Verify the store tracks files, stamps, and vectors."""

    def test_starts_empty(self, store: PurePythonVectorStore) -> None:
        assert store.file_stamps() == {}
        assert store.chunks() == []
        assert store.indexed_paths() == []

    def test_the_chunking_stamp_round_trips(self, store: PurePythonVectorStore) -> None:
        assert store.chunking() == ""
        store.set_chunking("1:8000:1000")
        assert store.chunking() == "1:8000:1000"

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

    def test_a_file_with_no_chunks_is_listed_as_read(
        self, store: PurePythonVectorStore
    ) -> None:
        store.set_file(Path("empty.adoc"), STAMP, [])
        store.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h")])
        assert store.indexed_paths() == [Path("a.py"), Path("empty.adoc")]
        assert store.chunk_paths() == [Path("a.py")]

    def test_set_file_records_stamp_and_chunks(
        self, store: PurePythonVectorStore
    ) -> None:
        store.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h1")])
        assert store.file_stamps() == {str(Path("a.py")): STAMP}
        assert [c.symbol for c in store.chunks()] == ["f"]

    def test_set_file_replaces_previous_chunks(
        self, store: PurePythonVectorStore
    ) -> None:
        """Re-indexing a file must not leave the old definitions behind."""
        store.set_file(Path("a.py"), STAMP, [(make_chunk("old"), "h1")])
        store.set_file(Path("a.py"), STAMP, [(make_chunk("new"), "h2")])
        assert [c.symbol for c in store.chunks()] == ["new"]

    def test_missing_vectors_reports_absent_hashes(
        self, store: PurePythonVectorStore
    ) -> None:
        store.add_vectors({"h1": [1.0]})
        assert store.missing_vectors(["h1", "h2"]) == {"h2"}

    def test_missing_vectors_of_nothing(self, store: PurePythonVectorStore) -> None:
        assert store.missing_vectors([]) == set()

    def test_a_file_lacks_the_vector_of_a_chunk_or_of_a_window(
        self, store: PurePythonVectorStore
    ) -> None:
        store.add_vectors({"h1": [1.0], "w1": [1.0]})
        chunks = [(make_chunk("f"), "h1")]
        store.set_file(Path("whole.py"), STAMP, chunks, {"h1": ["w1"]})
        store.set_file(Path("window.py"), STAMP, chunks, {"h1": ["w1", "w2"]})
        store.set_file(Path("chunk.py"), STAMP, [(make_chunk("g"), "h2")])
        assert store.paths_without_vectors() == {"window.py", "chunk.py"}

    def test_remove_files_drops_chunks(self, store: PurePythonVectorStore) -> None:
        store.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h1")])
        store.remove_files([Path("a.py")])
        assert store.file_stamps() == {}
        assert store.chunks() == []

    def test_clear_drops_files_but_keeps_vectors(
        self, store: PurePythonVectorStore
    ) -> None:
        store.add_vectors({"h1": [1.0, 0.0]})
        store.set_file(Path("a.py"), STAMP, [(make_chunk("f"), "h1")])
        store.clear()
        assert store.file_stamps() == {}
        assert store.missing_vectors(["h1"]) == set()

    def test_chunks_are_ordered(self, store: PurePythonVectorStore) -> None:
        store.set_file(Path("b.py"), STAMP, [(make_chunk("second", "b.py", 5), "h2")])
        store.set_file(Path("a.py"), STAMP, [(make_chunk("first", "a.py", 1), "h1")])
        assert [c.symbol for c in store.chunks()] == ["first", "second"]

    def test_close_is_safe(self, store: PurePythonVectorStore) -> None:
        store.close()


class TestSearch:
    """Verify ranking behavior."""

    def test_search_empty_store(self, store: PurePythonVectorStore) -> None:
        assert store.search([1.0, 0.0]) == []

    def test_ranks_by_similarity(self, store: PurePythonVectorStore) -> None:
        store.add_vectors({"near": [1.0, 0.0], "far": [0.0, 1.0]})
        store.set_file(
            Path("a.py"),
            STAMP,
            [(make_chunk("near"), "near"), (make_chunk("far"), "far")],
        )
        results = store.search([1.0, 0.0], limit=2)
        assert [c.symbol for c, _ in results] == ["near", "far"]
        assert results[0][1] > results[1][1]

    def test_respects_limit(self, store: PurePythonVectorStore) -> None:
        store.add_vectors({f"h{i}": [float(i), 1.0] for i in range(5)})
        store.set_file(
            Path("a.py"),
            STAMP,
            [(make_chunk(f"s{i}"), f"h{i}") for i in range(5)],
        )
        assert len(store.search([1.0, 1.0], limit=2)) == 2

    def test_chunk_without_a_vector_is_skipped(
        self, store: PurePythonVectorStore
    ) -> None:
        """A chunk whose embedding failed must not break the search."""
        store.add_vectors({"has": [1.0, 0.0]})
        store.set_file(
            Path("a.py"),
            STAMP,
            [(make_chunk("has"), "has"), (make_chunk("none"), "absent")],
        )
        results = store.search([1.0, 0.0], limit=5)
        assert [c.symbol for c, _ in results] == ["has"]


class TestHybridSearch:
    """Verify the in-memory store offers the same hybrid contract."""

    def _seed(self, store: PurePythonVectorStore) -> None:
        """All vectors identical, so only the lexical half can order them."""
        names = ["prune_vectors", "load_config", "cosine_similarity"]
        store.add_vectors({n: [0.0, 1.0] for n in names})
        store.set_file(
            Path("a.py"),
            STAMP,
            [
                (
                    Chunk(
                        path=Path("a.py"),
                        text=f"def {n}(): pass",
                        kind="function",
                        language="python",
                        symbol=n,
                        start_line=i,
                        end_line=i,
                    ),
                    n,
                )
                for i, n in enumerate(names, 1)
            ],
        )

    def test_identifier_query_finds_its_symbol(
        self, store: PurePythonVectorStore
    ) -> None:
        self._seed(store)
        results = store.search([0.0, 1.0], "prune_vectors", limit=1)
        assert results[0][0].symbol == "prune_vectors"

    def test_prose_query_keeps_the_vector_order(
        self, store: PurePythonVectorStore
    ) -> None:
        self._seed(store)
        plain = store.search([0.0, 1.0], "", limit=3)
        prose = store.search([0.0, 1.0], "read a settings file", limit=3)
        assert [c.symbol for c, _ in prose] == [c.symbol for c, _ in plain]

    def test_word_inside_a_name_matches(self, store: PurePythonVectorStore) -> None:
        self._seed(store)
        assert any(c.symbol == "cosine_similarity" for c in store._lexical("cosine", 5))

    def test_no_lexical_match_falls_back(self, store: PurePythonVectorStore) -> None:
        self._seed(store)
        results = store.search([0.0, 1.0], "absent_identifier", limit=3)
        assert len(results) == 3

    def test_lexical_of_nothing(self, store: PurePythonVectorStore) -> None:
        assert store._lexical("", limit=5) == []


class TestResultFilter:
    """Verify the keep predicate on the in-memory store."""

    def _seed(self, store: PurePythonVectorStore) -> None:
        store.add_vectors({"a": [1.0, 0.0], "b": [0.9, 0.1]})
        store.set_file(Path("a.py"), STAMP, [(make_chunk("alpha"), "a")])
        store.set_file(
            Path("b.md"),
            STAMP,
            [
                (
                    Chunk(
                        path=Path("b.md"),
                        text="t",
                        kind="section",
                        language="markdown",
                        symbol="Beta",
                        start_line=1,
                        end_line=1,
                    ),
                    "b",
                )
            ],
        )

    def test_filter_removes_a_language(self, store: PurePythonVectorStore) -> None:
        self._seed(store)
        results = store.search(
            [1.0, 0.0], limit=5, keep=lambda c: c.language == "markdown"
        )
        assert [c.symbol for c, _ in results] == ["Beta"]

    def test_filter_applies_to_the_lexical_half(
        self, store: PurePythonVectorStore
    ) -> None:
        self._seed(store)
        results = store.search(
            [1.0, 0.0], "alpha_thing", limit=5, keep=lambda c: c.language == "markdown"
        )
        assert all(c.language == "markdown" for c, _ in results)


class TestWindows:
    """A chunk with windows scores as the best of its vector and theirs."""

    def _store(self) -> PurePythonVectorStore:
        store = PurePythonVectorStore(ranker=rank)
        store.add_vectors(
            {"whole": [1.0, 0.0], "near": [0.0, 1.0], "other": [0.6, 0.8]}
        )
        store.set_file(
            Path("a.md"),
            STAMP,
            [(make_chunk("section", "a.md"), "whole")],
            {"whole": ["near", "gone"]},
        )
        store.set_file(Path("b.md"), STAMP, [(make_chunk("other", "b.md"), "other")])
        return store

    def test_a_window_lifts_its_chunk(self) -> None:
        found = self._store().search([0.0, 1.0], limit=2)
        assert [(m.chunk.symbol, round(m.score, 3)) for m in found] == [
            ("section", 1.0),
            ("other", 0.8),
        ]

    def test_the_windows_go_with_their_file(self) -> None:
        store = self._store()
        store.remove_files([Path("a.md")])
        store.set_file(Path("a.md"), STAMP, [(make_chunk("section", "a.md"), "whole")])
        assert store.search([0.0, 1.0], limit=1)[0].chunk.symbol == "other"
        store.clear()
        assert store.search([0.0, 1.0]) == []


class TestVectorsByHash:
    def test_each_stored_hash_gives_its_vector(self) -> None:
        store = PurePythonVectorStore(ranker=rank)
        store.add_vectors({"a": [1.0, 0.0]})
        assert store.vectors(["a", "missing"]) == {"a": [1.0, 0.0]}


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

    def test_nothing_to_forget_writes_nothing(self, store) -> None:
        store.forget_stamps([])
        assert store.file_stamps() == {}


class TestAWriteDuringARead:
    """A file that a refresh added on another thread stopped a search."""

    def test_a_search_goes_on_when_a_file_comes(self, store) -> None:
        store.add_vectors({"h": [1.0, 0.0]})
        store.set_file(Path("a.py"), STAMP, [(make_chunk("f", "a.py"), "h")])
        added: list[Path] = []

        def keep(chunk: Chunk) -> bool:
            path = Path(f"new{len(added)}.py")
            added.append(path)
            store.set_file(path, STAMP, [(make_chunk("f", str(path)), "h")])
            return True

        assert store.search([1.0, 0.0], "f", limit=5, keep=keep)
        assert added


def test_a_store_in_memory_locks_nothing() -> None:
    """No other program reaches it, so a writer inside a writer goes on."""
    held = PurePythonVectorStore(ranker=rank)
    with held.writing(), held.writing(wait=True):
        assert held.count() == 0

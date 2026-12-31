"""Test the VectorStore protocol contract."""

from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path

from ish.application.ports.vector_store import VectorReader, VectorStore
from ish.application.ranking import rank
from ish.domain.chunk import Chunk
from ish.domain.match import Match
from ish.domain.stamp import FileStamp


class FakeVectorStore:
    """Minimal implementation that satisfies the VectorStore protocol."""

    def file_stamps(self) -> Mapping[str, FileStamp]:
        return {}

    def missing_vectors(self, hashes: Collection[str]) -> set[str]:
        return set(hashes)

    def paths_without_vectors(self) -> Collection[str]:
        return []

    def add_vectors(self, vectors: Mapping[str, Sequence[float]]) -> None:
        return None

    def set_file(
        self, path: Path, stamp: FileStamp, chunks: Sequence[tuple[Chunk, str]]
    ) -> None:
        return None

    def remove_files(self, paths: Collection[Path]) -> None:
        return None

    def forget_stamps(self, paths: Collection[Path]) -> None:
        return None

    def chunks(self) -> Sequence[Chunk]:
        return []

    def count(self) -> int:
        return 0

    def indexed_paths(self) -> Sequence[Path]:
        return []

    def chunk_paths(self) -> Sequence[Path]:
        return []

    def search(
        self, query_vector: Sequence[float], limit: int = 5
    ) -> Sequence[tuple[Chunk, float]]:
        return []

    def rows_of(
        self, names: Sequence[str], query_vector: Sequence[float], limit: int, keep=None
    ) -> Sequence[Sequence[Match]]:
        return [[] for _ in names]

    def clear(self) -> None:
        return None

    def chunking(self) -> str:
        return ""

    def renew_words(self) -> None:
        return None

    def set_chunking(self, stamp: str, expected: str | None = None) -> None:
        return None

    def record_check(self, ended: float) -> None:
        return None

    def vectors(self, hashes: Collection[str]) -> Mapping[str, Sequence[float]]:
        return {}

    def writing(
        self, *, wait: bool = False, on_wait: Callable[[], None] = lambda: None
    ) -> AbstractContextManager[None]:
        return nullcontext()

    def close(self) -> None:
        return None


class TestVectorStoreProtocol:
    """Verify that the protocol accepts a conforming implementation."""

    def test_fake_vector_store_is_instance(self) -> None:
        """Confirm runtime_checkable works."""
        assert isinstance(FakeVectorStore(), VectorStore)

    def test_a_store_is_also_a_reader(self) -> None:
        assert isinstance(FakeVectorStore(), VectorReader)

    def test_a_reader_alone_is_not_a_store(self) -> None:
        """A search may read what a refresh must never write to."""

        class ReadOnly:
            def chunks(self):
                return []

            def count(self):
                return 0

            def indexed_paths(self):
                return []

            def chunk_paths(self):
                return []

            def search(self, query_vector, query_text="", limit=5, keep=None):
                return []

            def rows_of(self, names, query_vector, limit, keep=None):
                return [[] for _ in names]

            def vectors(self, hashes):
                return {}

            def close(self):
                return None

        assert isinstance(ReadOnly(), VectorReader)
        assert not isinstance(ReadOnly(), VectorStore)

    def test_real_adapter_is_instance(self) -> None:
        """Confirm the shipped in-memory adapter satisfies the port."""
        from ish.adapters.vector_store.pure_python import PurePythonVectorStore

        assert isinstance(PurePythonVectorStore(ranker=rank), VectorStore)

    def test_sqlite_adapter_is_instance(self, tmp_path: Path) -> None:
        """Confirm the persistent adapter satisfies the same port."""
        from ish.adapters.vector_store.sqlite import SqliteVectorStore

        store = SqliteVectorStore(tmp_path / "i.db", model_id="m", ranker=rank)
        try:
            assert isinstance(store, VectorStore)
        finally:
            store.close()


class TestFileStamp:
    """Verify the stamp value object."""

    def test_equal_stamps(self) -> None:
        assert FileStamp(mtime_ns=1, size=2) == FileStamp(mtime_ns=1, size=2)

    def test_size_change_differs(self) -> None:
        """A file edited to the same mtime but a new size is still stale."""
        assert FileStamp(mtime_ns=1, size=2) != FileStamp(mtime_ns=1, size=3)

    def test_mtime_change_differs(self) -> None:
        assert FileStamp(mtime_ns=1, size=2) != FileStamp(mtime_ns=9, size=2)

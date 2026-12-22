"""Test that a filter on the path gives the results of a plain walk.

A store asks a ``FileFilter`` once for each file and skips every chunk
of a file that fails. A filter passed as a plain function has no test of
a file, so the store walks the whole order and asks it for each chunk.
Both ways return the same matches in the same order.
"""

import math
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

import pytest

from ish.adapters.vector_store.federated import FederatedReader
from ish.adapters.vector_store.pure_python import PurePythonVectorStore
from ish.adapters.vector_store.sqlite import SqliteVectorStore
from ish.adapters.vector_store.sqlite import store as store_module
from ish.application.categories import category_of
from ish.application.filters import build_result_filter, parse_query
from ish.application.ports.vector_store import (
    FileFilter,
    ResultFilter,
    VectorReader,
    VectorStore,
)
from ish.application.ranking import rank
from ish.application.search import Search
from ish.domain.chunk import Chunk
from ish.domain.match import Match
from ish.domain.stamp import FileStamp

STAMP = FileStamp(mtime_ns=1, size=1)

# A file of the tree shows from the top of the tree. A file of a tree on
# a server is stored under a root of its own and shows under a name.
TREE = Path("/work/tree")
SERVED = Path("/data/trees/hwe")

FOLDERS = ("src/core", "src/net", "tests", "docs")
MODULES = 10
FILES = 4
CHUNKS = 5
# Few directions for many chunks, so most scores are a tie.
DIRECTIONS = 9

PLAIN = "how the queue drains"
NAMES = "queue_timer"
# The start of each symbol. A third of the chunks match the name query.
WORDS = ("queue_timer", "timer", "other")

FILTERS = (
    "under:src/core/mod03/",
    "under:src/core/mod03/file1.py",
    "under:src/",
    "under:src/,tests/,docs/,hwe/",
    "under:src/,tests/,docs/,hwe/ lang:markdown",
    "under:src/,tests/,docs/,hwe/ lang:nothing",
    "under:nothing/",
    "under:hwe/src/core/",
    "under:trees/hwe/",
    "under:docs/,hwe/tests/mod07/",
    "label:special",
    "label:special label:served",
    "type:code",
    "type:test",
    "lang:markdown",
    "under:src/core/mod03/ type:code",
    "under:src/core/mod03/ type:doc",
    "under:src/,tests/ label:special type:test",
    "under:hwe/ lang:markdown",
    "under:src/,docs/ lang:markdown",
)


def shown(path: Path) -> str:
    """Return the path of a file as a person sees it."""
    if SERVED in path.parents:
        return f"/hwe/{path.relative_to(SERVED).as_posix()}"
    return f"/{path.relative_to(TREE).as_posix()}"


def labels_of(path: Path) -> frozenset[str]:
    """Return the labels of one module, and of the tree on a server."""
    labels = {"special"} if "mod07" in path.parts else set()
    return frozenset(labels | ({"served"} if SERVED in path.parents else set()))


def type_of(chunk: Chunk) -> str:
    """Return the type of a chunk, with Markdown as the language of a doc."""
    return "doc" if chunk.language == "markdown" else category_of(chunk)


def filter_of(words: str, hidden: tuple[str, ...] = ()) -> ResultFilter:
    """Return the filter that the *words* of a query name."""
    _text, filters = parse_query(words)
    return build_result_filter(
        filters, type_of, shown=shown, labels_of=labels_of, hidden=hidden
    )


def direction(number: int) -> list[float]:
    """Return one of a few unit vectors."""
    angle = math.pi * (number % DIRECTIONS) / DIRECTIONS
    return [math.cos(angle), math.sin(angle)]


def fill(store: VectorStore, root: Path) -> None:
    """Store many files under *root*, with ties, and windows on some chunks."""
    store.add_vectors({f"v{number}": direction(number) for number in range(64)})
    seen = 0
    for folder in FOLDERS:
        doc = folder == "docs"
        for module in range(MODULES):
            for number in range(FILES):
                name = f"file{number}.{'md' if doc else 'py'}"
                path = root / folder / f"mod{module:02}" / name
                chunks, windows = [], {}
                for line in range(CHUNKS):
                    seen += 1
                    digest = f"v{seen * 7 % 64}"
                    chunks.append(
                        (
                            Chunk(
                                path=path,
                                text="",
                                kind="section" if doc else "function",
                                language="markdown" if doc else "python",
                                symbol=f"{WORDS[seen % 3]}_{seen}",
                                start_line=line + 1,
                                end_line=line + 1,
                            ),
                            digest,
                        )
                    )
                    if seen % 4 == 0:
                        windows[digest] = [f"v{seen * 5 % 64}", f"v{seen * 3 % 64}"]
                store.set_file(path, STAMP, chunks, windows)
    # A file with no chunk has a stamp and no result.
    store.set_file(root / "src" / "empty.py", STAMP, [])


@pytest.fixture(scope="module")
def stores(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict]:
    """Return each kind of reader over the same files."""
    base = tmp_path_factory.mktemp("indexes")
    tree = SqliteVectorStore(base / "tree.db", model_id="m", ranker=rank)
    served = SqliteVectorStore(base / "served.db", model_id="m", ranker=rank)
    memory = PurePythonVectorStore(ranker=rank)
    fill(tree, TREE)
    fill(served, SERVED)
    fill(memory, TREE)
    yield {
        "sqlite": tree,
        "federated": FederatedReader([tree, served], disjoint=True),
        "memory": memory,
    }
    tree.close()
    served.close()


@pytest.fixture(params=["sqlite", "federated", "memory"])
def reader(request: pytest.FixtureRequest, stores: dict) -> VectorReader:
    return stores[request.param]


def plain(keep: ResultFilter) -> Callable[[Chunk], bool]:
    """Return *keep* as a function alone, which has no test of a file."""
    assert keep is not None
    return lambda chunk: keep(chunk)


class Counted:
    """Count how often a store asks each half of a filter."""

    def __init__(self, keep: ResultFilter) -> None:
        assert isinstance(keep, FileFilter)
        self.inner = keep
        self.chunks = 0
        self.files: Counter[Path] = Counter()

    def filter(self) -> FileFilter:
        return FileFilter(self._chunk, self._file)

    def _chunk(self, chunk: Chunk) -> bool:
        self.chunks += 1
        return self.inner(chunk)

    def _file(self, path: Path) -> bool:
        self.files[path] += 1
        return self.inner.file(path)


class TestSameResultsAsAPlainWalk:
    """Verify the results and their order, for each filter and each mix."""

    @pytest.mark.parametrize("limit", [1, 10, 100])
    @pytest.mark.parametrize("text", ["", PLAIN, NAMES])
    @pytest.mark.parametrize("words", FILTERS)
    def test_each_filter(
        self, reader: VectorReader, words: str, text: str, limit: int
    ) -> None:
        keep = filter_of(words)
        query = direction(2)
        walked = reader.search(query, text, limit, plain(keep))
        assert list(reader.search(query, text, limit, keep)) == list(walked)

    @pytest.mark.parametrize("words", FILTERS)
    def test_the_page_is_the_start_of_the_whole_order(
        self, reader: VectorReader, words: str
    ) -> None:
        """Compare with the order of every chunk, filtered in the test."""
        keep = filter_of(words)
        assert keep is not None
        whole = reader.search(direction(2), limit=10_000, keep=lambda chunk: True)
        assert len(whole) == reader.count()
        expected = [match for match in whole if keep(match.chunk)][:10]
        assert list(reader.search(direction(2), limit=10, keep=keep)) == expected

    def test_a_hidden_type(self, reader: VectorReader) -> None:
        keep = filter_of("under:src/core/mod03/,docs/mod03/", hidden=("doc",))
        found = list(reader.search(direction(2), limit=50, keep=keep))
        assert found == list(reader.search(direction(2), limit=50, keep=plain(keep)))
        assert {match.chunk.language for match in found} == {"python"}

    def test_a_filter_on_the_path_a_person_sees(self, stores: dict) -> None:
        """A file of a server matches by its name, and not by its stored root."""
        both = stores["federated"]
        named = both.search(direction(2), limit=10, keep=filter_of("under:hwe/src/"))
        assert len(named) == 10
        assert all(SERVED in match.chunk.path.parents for match in named)
        assert both.search(direction(2), keep=filter_of("under:data/trees/")) == []


class TestAStoreAsksOnceForEachFile:
    """Verify that a narrow filter on the path does not walk the whole index.

    A walk reads the details of every chunk of the index before it knows
    that few pass, which costs more than a search with no filter.
    """

    @pytest.mark.parametrize(
        "words",
        [
            "under:src/core/mod03/",
            "under:src/core/mod03/ type:code",
            "under:src/net/ label:special",
            "under:nothing/",
        ],
    )
    def test_a_narrow_filter_reads_few_chunks(self, stores: dict, words: str) -> None:
        store = stores["sqlite"]
        counted = Counted(filter_of(words))
        store.search(direction(2), limit=50, keep=counted.filter())
        assert set(counted.files) == set(store.indexed_paths())
        assert set(counted.files.values()) == {1}
        assert counted.chunks < store.count() / 4

    def test_a_wide_filter_asks_for_no_file(self, stores: dict) -> None:
        """A page that the first rows fill needs no answer about a file."""
        counted = Counted(filter_of("under:src/,tests/"))
        found = stores["sqlite"].search(direction(2), limit=10, keep=counted.filter())
        assert len(found) == 10
        assert not counted.files

    def test_the_lexical_half_asks_once_for_each_file(self, stores: dict) -> None:
        store = stores["sqlite"]
        counted = Counted(filter_of("under:src/core/mod03/"))
        found = store.search(direction(2), NAMES, 10, counted.filter())
        assert len(found) == 10
        # Each half of the search asks for itself.
        assert set(counted.files.values()) == {1, 2}
        assert counted.chunks < store.count() / 4

    def test_the_store_in_memory_asks_once_for_each_file(self, stores: dict) -> None:
        store = stores["memory"]
        counted = Counted(filter_of("under:src/core/mod03/"))
        store.search(direction(2), limit=10, keep=counted.filter())
        assert set(counted.files.values()) == {1}
        assert counted.chunks == FILES * CHUNKS


class TestMoreFilesThanOneStatementNames:
    """Verify that the store reads the chunks of every batch of files.

    The store names the files that pass or the files that fail, whichever
    are fewer. A lost batch of files that pass loses results. A lost batch
    of files that fail loses none, because the store asks the filter for
    each chunk, but then the store reads rows that it can skip.
    """

    @pytest.mark.parametrize(
        ("words", "most_pass"),
        [
            pytest.param("under:src/core/", False, id="names-files-that-pass"),
            pytest.param(
                "under:src/,tests/ type:test", True, id="names-files-that-fail"
            ),
        ],
    )
    def test_every_batch_counts(
        self,
        stores: dict,
        monkeypatch: pytest.MonkeyPatch,
        words: str,
        most_pass: bool,
    ) -> None:
        monkeypatch.setattr(store_module, "FILE_BATCH", 7)
        store = stores["sqlite"]
        keep = filter_of(words)
        assert isinstance(keep, FileFilter)
        answers = Counter(keep.file(path) for path in store.indexed_paths())
        assert (answers[True] > answers[False]) is most_pass
        assert min(answers.values()) > 5 * store_module.FILE_BATCH

        asked: list[Chunk] = []

        def test_of_a_chunk(chunk: Chunk) -> bool:
            asked.append(chunk)
            return keep(chunk)

        # One folder holds every chunk that passes, and the page takes all.
        limit = MODULES * FILES * CHUNKS
        found = store.search(
            direction(2), limit=limit, keep=FileFilter(test_of_a_chunk, keep.file)
        )
        assert len(found) == limit
        assert list(found) == list(
            store.search(direction(2), limit=limit, keep=plain(keep))
        )
        # The first *limit* rows come before the store asks about a file.
        assert len(asked) > limit
        assert all(keep.file(chunk.path) for chunk in asked[limit:])


class FixedEmbedder:
    """Give one vector for every text."""

    model_name = "m"

    def embed_query(self, text: str) -> list[float]:
        return direction(2)

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [direction(2) for _text in texts]


class TestTheScopeOfASearch:
    """Verify that the scope, such as the gate of a server, holds for each result."""

    @staticmethod
    def found(
        reader: VectorReader, scope: Callable[[Path], bool], words: str = ""
    ) -> list[Match]:
        search = Search(embedder=FixedEmbedder(), reader=reader, scope=scope)
        keep = filter_of(words) if words else None
        return list(search.search(PLAIN, limit=10, keep=keep))

    @pytest.mark.parametrize("words", ["", "type:code", "under:src/", "label:special"])
    def test_every_result_is_inside(self, reader: VectorReader, words: str) -> None:
        inside = TREE / "src/core/mod07"
        found = self.found(reader, lambda path: inside in path.parents, words)
        assert len(found) == 10
        assert all(inside in match.chunk.path.parents for match in found)

    @pytest.mark.parametrize("text", [PLAIN, NAMES])
    def test_a_file_that_passes_gives_no_chunk_that_fails(
        self, reader: VectorReader, text: str
    ) -> None:
        """The gate can change its answer between the file and the chunk."""
        inside = TREE / "src/core/mod07"
        keep = FileFilter(lambda chunk: False, lambda path: inside in path.parents)
        assert reader.search(direction(2), text, 10, keep) == []

    def test_the_next_search_asks_the_gate_again(self, reader: VectorReader) -> None:
        inside = TREE / "src/core/mod07"
        admitted = {inside}
        search = Search(
            embedder=FixedEmbedder(),
            reader=reader,
            scope=lambda path: not admitted.isdisjoint(path.parents),
        )
        assert len(search.search(PLAIN, limit=10)) == 10
        admitted.clear()
        assert search.search(PLAIN, limit=10) == []

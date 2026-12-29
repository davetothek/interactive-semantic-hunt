"""Test the Search orchestration use case against real collaborators."""

from collections.abc import Sequence
from pathlib import Path

import pytest

from ish.adapters.vector_store.federated import FederatedReader
from ish.adapters.vector_store.pure_python import PurePythonVectorStore
from ish.application.filters import Filters, build_result_filter
from ish.application.index import Index
from ish.application.ranking import rank
from ish.application.scan import Scan
from ish.application.search import WARM_QUERY, Search
from ish.domain.chunk import Chunk
from ish.domain.stamp import FileStamp


class WordParser:
    """Emit one chunk per line, so a file's chunks are easy to predict."""

    language = "python"
    suffixes = frozenset({".py"})

    def parse(self, path: Path, source: str) -> Sequence[Chunk]:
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


class CountingEmbedder:
    """Return a deterministic vector and record every batch it was given."""

    model_name = "fake"

    def __init__(self) -> None:
        self.batches: list[list[str]] = []

    @property
    def texts_embedded(self) -> int:
        return sum(len(batch) for batch in self.batches)

    def embed_documents(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        self.batches.append(list(texts))
        return [[float(len(t)), float(t.count("a"))] for t in texts]

    def embed_query(self, text: str) -> Sequence[float]:
        self.batches.append([text])
        return [float(len(text)), float(text.count("a"))]


@pytest.fixture()
def embedder() -> CountingEmbedder:
    return CountingEmbedder()


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    (tmp_path / "a.py").write_text("alpha\nbeta\n")
    return tmp_path


def build(
    embedder: CountingEmbedder, store=None, *, reindex: bool = False, **options
) -> Search:
    store = store if store is not None else PurePythonVectorStore(ranker=rank)
    index = Index(
        scan=Scan(parsers=[WordParser()]),
        embedder=embedder,
        vector_store=store,
        rebuild=reindex,
    )
    return Search(embedder=embedder, reader=store, index=index, **options)


class TestSearchUseCase:
    """Verify indexing and querying."""

    def test_indexes_every_chunk(
        self, embedder: CountingEmbedder, project: Path
    ) -> None:
        search = build(embedder)
        assert search.build_index(project) == 2
        assert {c.symbol for c in search.all_chunks()} == {"alpha", "beta"}

    def test_empty_tree_counts_nothing(
        self, embedder: CountingEmbedder, tmp_path: Path
    ) -> None:
        assert build(embedder).build_index(tmp_path) == 0
        assert embedder.texts_embedded == 0

    def test_query_returns_ranked_results(
        self, embedder: CountingEmbedder, project: Path
    ) -> None:
        search = build(embedder)
        search.build_index(project)
        results = search.search("alpha", limit=2)
        assert results
        assert all(isinstance(score, float) for _, score in results)

    def test_query_embed_failure_returns_nothing(self, project: Path) -> None:
        """A backend that returns no vector must not raise."""

        class SilentEmbedder(CountingEmbedder):
            def embed_query(self, text):
                return []

        search = build(SilentEmbedder())
        search.build_index(project)
        assert search.search("q") == []

    def test_close_releases_the_store(
        self, embedder: CountingEmbedder, project: Path
    ) -> None:
        search = build(embedder)
        search.build_index(project)
        search.close()


class TestIncrementalBehavior:
    """Verify that a second run reuses the first run's work."""

    def test_unchanged_tree_embeds_nothing_again(
        self, embedder: CountingEmbedder, project: Path
    ) -> None:
        store = PurePythonVectorStore(ranker=rank)
        build(embedder, store).build_index(project)
        first = embedder.texts_embedded

        build(embedder, store).build_index(project)
        assert embedder.texts_embedded == first

    def test_edited_file_embeds_only_the_new_chunk(
        self, embedder: CountingEmbedder, project: Path
    ) -> None:
        store = PurePythonVectorStore(ranker=rank)
        build(embedder, store).build_index(project)
        before = embedder.texts_embedded

        (project / "a.py").write_text("alpha\ngamma\n")
        build(embedder, store).build_index(project)

        # "alpha" is unchanged, so only "gamma" needs a vector.
        assert embedder.texts_embedded == before + 1

    def test_deleted_file_is_dropped(
        self, embedder: CountingEmbedder, project: Path
    ) -> None:
        store = PurePythonVectorStore(ranker=rank)
        build(embedder, store).build_index(project)
        (project / "a.py").unlink()

        assert build(embedder, store).build_index(project) == 0
        assert store.file_stamps() == {}

    def test_renamed_file_reuses_vectors(
        self, embedder: CountingEmbedder, project: Path
    ) -> None:
        """Content-keyed vectors survive a move."""
        store = PurePythonVectorStore(ranker=rank)
        build(embedder, store).build_index(project)
        before = embedder.texts_embedded

        (project / "a.py").rename(project / "b.py")
        build(embedder, store).build_index(project)

        assert embedder.texts_embedded == before
        assert set(map(Path, store.file_stamps())) == {project / "b.py"}

    def test_reindex_rebuilds_without_re_embedding(
        self, embedder: CountingEmbedder, project: Path
    ) -> None:
        store = PurePythonVectorStore(ranker=rank)
        build(embedder, store).build_index(project)
        before = embedder.texts_embedded

        forced = build(embedder, store, reindex=True)

        assert forced.build_index(project) == 2
        assert embedder.texts_embedded == before


class TestResultFilters:
    """Verify the query-scope filters.

    These narrow what a search returns. They must never reach the index,
    or the next run would prune everything they exclude.
    """

    @pytest.fixture()
    def mixed(self, tmp_path: Path) -> Path:
        (tmp_path / "src").mkdir()
        (tmp_path / "docs").mkdir()
        (tmp_path / "src" / "a.py").write_text("alpha\n")
        (tmp_path / "docs" / "b.py").write_text("beta\n")
        return tmp_path

    def _search(self, embedder, mixed: Path, **kwargs) -> Search:
        return build(
            embedder,
            keep=build_result_filter(
                Filters(
                    lang=tuple(kwargs.pop("lang", ())),
                    under=kwargs.pop("under", ""),
                    type=tuple(kwargs.pop("type", ())),
                ),
                shown=lambda path: "/" + path.relative_to(mixed).as_posix(),
            ),
            **kwargs,
        )

    def test_no_filter_returns_everything(
        self, embedder: CountingEmbedder, mixed: Path
    ) -> None:
        search = self._search(embedder, mixed)
        search.build_index(mixed)
        assert len(search.all_chunks()) == 2

    def test_under_narrows_by_path(
        self, embedder: CountingEmbedder, mixed: Path
    ) -> None:
        search = self._search(embedder, mixed, under="/docs/")
        search.build_index(mixed)
        assert [c.symbol for c in search.all_chunks()] == ["beta"]

    def test_lang_narrows_by_language(
        self, embedder: CountingEmbedder, mixed: Path
    ) -> None:
        search = self._search(embedder, mixed, lang=["nothing"])
        search.build_index(mixed)
        assert search.all_chunks() == []

    def test_lang_keeps_a_matching_language(
        self, embedder: CountingEmbedder, mixed: Path
    ) -> None:
        search = self._search(embedder, mixed, lang=["python"])
        search.build_index(mixed)
        assert len(search.all_chunks()) == 2

    def test_search_respects_the_filter(
        self, embedder: CountingEmbedder, mixed: Path
    ) -> None:
        search = self._search(embedder, mixed, under="/docs/")
        search.build_index(mixed)
        results = search.search("alpha", limit=5)
        assert all("/docs/" in str(c.path) for c, _ in results)

    def test_the_filter_does_not_shrink_the_index(
        self, embedder: CountingEmbedder, mixed: Path
    ) -> None:
        """A narrowed query must leave every file indexed."""
        store = PurePythonVectorStore(ranker=rank)
        build(
            embedder, store, keep=build_result_filter(Filters(under="/docs/"))
        ).build_index(mixed)

        assert len(store.file_stamps()) == 2
        assert len(store.chunks()) == 2

    def test_invalid_under_expression_is_reported(
        self, embedder: CountingEmbedder, mixed: Path
    ) -> None:
        with pytest.raises(ValueError, match="'under'"):
            self._search(embedder, mixed, under="a|b")


class TestTheScopeHoldsUnderTheFilterOfACall:
    """A filter of a call took the place of the scope of the search.

    The scope keeps a read inside the tree when the index of a tree
    above it holds more. A call with ``lang``, ``under``, ``type``, or
    ``label``, or a session with ``hidden_types``, passed a filter that
    took its place, and the reply held chunks of the whole tree above.
    """

    @pytest.fixture()
    def mixed(self, tmp_path: Path) -> Path:
        (tmp_path / "src").mkdir()
        (tmp_path / "docs").mkdir()
        (tmp_path / "src" / "a.py").write_text("alpha\n")
        (tmp_path / "docs" / "b.py").write_text("beta\n")
        return tmp_path

    @staticmethod
    def scoped(embedder, mixed: Path, **options) -> Search:
        search = build(
            embedder, scope=lambda path: (mixed / "src") in path.parents, **options
        )
        search.build_index(mixed)
        return search

    def test_a_call_with_a_filter_reads_inside_the_scope(
        self, embedder: CountingEmbedder, mixed: Path
    ) -> None:
        search = self.scoped(embedder, mixed)
        python = build_result_filter(Filters(lang=("python",)))
        assert [c.symbol for c in search.all_chunks(python)] == ["alpha"]
        found = search.search("beta", limit=5, keep=python)
        assert [c.symbol for c, _ in found] == ["alpha"]

    def test_the_default_filter_holds_inside_the_scope(
        self, embedder: CountingEmbedder, mixed: Path
    ) -> None:
        nothing = build_result_filter(Filters(lang=("nothing",)))
        search = self.scoped(embedder, mixed, keep=nothing)
        assert search.all_chunks() == []
        python = build_result_filter(Filters(lang=("python",)))
        assert [c.symbol for c in search.all_chunks(python)] == ["alpha"]

    def test_a_read_with_no_filter_reads_inside_the_scope(
        self, embedder: CountingEmbedder, mixed: Path
    ) -> None:
        search = self.scoped(embedder, mixed)
        assert [c.symbol for c in search.all_chunks()] == ["alpha"]
        assert [c.symbol for c, _ in search.search("beta", limit=5)] == ["alpha"]

    def test_the_files_read_are_inside_the_scope(
        self, embedder: CountingEmbedder, mixed: Path
    ) -> None:
        search = self.scoped(embedder, mixed)
        assert list(search.indexed_paths()) == [mixed / "src" / "a.py"]
        assert search.held() == 2


class TestReadOnlyFederation:
    """Verify a search over several indexes does not try to refresh."""

    def test_build_index_counts_the_stored_chunks(
        self, embedder: CountingEmbedder, project: Path
    ) -> None:
        indexed = PurePythonVectorStore(ranker=rank)
        build(embedder, indexed).build_index(project)
        before = embedder.texts_embedded

        search = Search(embedder=embedder, reader=FederatedReader([indexed]))

        assert search.build_index(project) == 2
        # Nothing was parsed or embedded again.
        assert embedder.texts_embedded == before

    def test_an_empty_federation_reports_nothing(
        self, embedder: CountingEmbedder, project: Path
    ) -> None:
        search = Search(embedder=embedder, reader=FederatedReader([]))
        assert search.build_index(project) == 0


class TestWarmUp:
    """Verify the backend is asked once, off the keystroke path.

    A daemon unloads an idle model and loads it again on the next
    request, which costs seconds. The first keystroke paid that.
    """

    def test_warm_embeds_one_query(self, embedder: CountingEmbedder) -> None:
        build(embedder).warm()
        assert embedder.batches == [[WARM_QUERY]]

    def test_a_backend_that_fails_is_reported_and_left(self, caplog) -> None:
        import logging

        class Down(CountingEmbedder):
            def embed_query(self, text):
                raise ConnectionError("no daemon")

        with caplog.at_level(logging.INFO, logger="ish"):
            build(Down()).warm()
        said = [r.getMessage() for r in caplog.records]
        assert any("Cannot warm the backend: no daemon" in line for line in said)


class TestPassage:
    """A result of a long document shows the window that matched the query."""

    TEXT = "".join(f"line {n:02d} " + "z" * 80 + "\n" for n in range(20))

    def _search(self, near: int | None = None):
        """Store a vector for each window; the window at *near* points at the query."""
        from ish.application.index import window_digests

        store = PurePythonVectorStore(ranker=rank)
        chunk = Chunk(Path("d.md"), self.TEXT, "section", "markdown", "Doc", 1, 20)
        pairs = window_digests(chunk)
        store.add_vectors(
            {
                digest: [1.0, 0.0] if n == near else [0.0, 1.0]
                for n, (_window, digest) in enumerate(pairs)
            }
        )

        class Query:
            model_name = "q"

            def embed_documents(self, texts):
                return [[1.0, 0.0] for _ in texts]

            def embed_query(self, text):
                return [1.0, 0.0]

        return Search(embedder=Query(), reader=store), chunk, pairs

    def test_the_window_nearest_the_query_is_shown(self) -> None:
        search, chunk, pairs = self._search(near=2)
        assert len(pairs) > 3
        assert search.passage(chunk, "a question") == pairs[2][0]

    def test_no_window_without_a_query_or_stored_vectors(self) -> None:
        search, chunk, _pairs = self._search()
        assert search.passage(chunk, "  ") is None
        empty = Search(
            embedder=search.embedder, reader=PurePythonVectorStore(ranker=rank)
        )
        assert empty.passage(chunk, "a question") is None

    def test_a_short_chunk_has_no_window(self) -> None:
        search, _chunk, _pairs = self._search()
        short = Chunk(Path("d.md"), "A short text.", "section", "markdown", "Doc", 1, 1)
        assert search.passage(short, "a question") is None

    def test_a_zero_vector_scores_nothing(self) -> None:
        from ish.application.search import _cosine

        assert _cosine([0.0, 0.0], [1.0, 0.0]) == 0.0


class TestTheOrderOfTheResults:
    """The application orders what the store found, from the text on the disk."""

    def _search(self, tmp_path: Path, **options) -> Search:
        class Flat:
            model_name = "flat"

            def embed_documents(self, texts):
                return [[1.0, 0.0] for _ in texts]

            def embed_query(self, text):
                return [1.0, 0.0]

        store = PurePythonVectorStore(ranker=rank)
        for name in ("one", "two", "three"):
            chunk = Chunk(tmp_path / f"{name}.py", name, "word", "python", name, 1, 1)
            store.set_file(chunk.path, FileStamp(1, 1), [(chunk, name)])
            store.add_vectors({name: [1.0, 0.0]})
        return Search(embedder=Flat(), reader=store, **options)

    def test_the_text_and_the_type_decide(self, tmp_path: Path) -> None:
        search = self._search(
            tmp_path,
            kind_of=lambda c: "test" if c.symbol == "one" else "code",
            texts_of=lambda chunks, _most: {
                c: "a page" if c.symbol == "three" else "" for c in chunks
            },
        )
        found = search.search("find the page", limit=3)
        assert [m.chunk.symbol for m in found] == ["three", "two", "one"]

    def test_a_page_of_one_still_judges_the_candidates_below_it(
        self, tmp_path: Path
    ) -> None:
        search = self._search(
            tmp_path,
            kind_of=lambda c: "code" if c.symbol == "three" else "test",
            texts_of=lambda _chunks, _most: {},
        )
        found = search.search("find the page", limit=1)
        assert [m.chunk.symbol for m in found] == ["three"]

    def test_vectors_alone_read_no_text(self, tmp_path: Path) -> None:
        def texts_of(chunks, most):
            raise AssertionError("a search by vectors alone reads no file")

        search = self._search(tmp_path, texts_of=texts_of)
        found = search.search("find the page", limit=2, hybrid=False)
        assert [m.chunk.symbol for m in found] == ["one", "two"]

"""Tell whose failure a failure is, and never convert while answering."""

import logging
from pathlib import Path

import pytest

from ish.adapters.embedder._prefixes import PrefixingEmbedder
from ish.adapters.parser.pdf import PdfParser
from ish.adapters.parser.pdf import _convert as convert_module
from ish.adapters.parser.pdf import parser as parser_module
from ish.adapters.parser.pdf._convert import (
    ChildFailed,
    DocumentFailed,
    MissingExtra,
    PastLimit,
)
from ish.adapters.parser.pdf.parser import BACKOFF_SECONDS
from ish.adapters.vector_store.pure_python import PurePythonVectorStore
from ish.application.index import Index
from ish.application.ports.parser import ParseError, ParserUnavailable
from ish.application.ranking import rank
from ish.application.scan import Scan
from ish.domain.location import PageRange, Section
from tests.unit.adapters.parser.pdf.pdf_files import pdf

PATH = Path("/tree/spec.pdf")


def _failing(monkeypatch, error: Exception) -> list[str]:
    """Make every read of the child raise *error*, and return the modes asked."""
    asked: list[str] = []

    def read(mode, data, limits):
        asked.append(mode)
        raise error

    monkeypatch.setattr(convert_module, "read", read)
    return asked


class TestAFailureOfTheEnvironment:
    """A model that did not download is no fault of the file."""

    def _docling(self) -> PdfParser:
        parser = PdfParser()
        parser.pdf_parser = "docling"
        return parser

    def test_it_raises_parser_unavailable_and_warns_once_a_process(
        self, monkeypatch, caplog
    ) -> None:
        """The parsers are built again for each refresh. The warning is not."""
        _failing(monkeypatch, ChildFailed("The docling reader failed: no weights."))
        with caplog.at_level(logging.WARNING):
            for _ in range(3):
                with pytest.raises(ParserUnavailable):
                    self._docling().parse_bytes(PATH, b"%PDF")
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert [r.getMessage() for r in warnings] == [
            "The docling reader failed: no weights. PDF files wait for a later refresh."
        ]

    def test_the_reader_rests_for_the_rest_of_the_run_and_the_next_hour(
        self, monkeypatch, clock
    ) -> None:
        """ish-daemon refreshes every 30 s. One child a PDF each time is a loop."""
        asked = _failing(monkeypatch, ChildFailed("no weights"))
        first = self._docling()
        for _ in range(3):
            with pytest.raises(ParserUnavailable, match="no weights"):
                first.parse_bytes(PATH, b"%PDF")
        assert asked == ["docling"]
        clock.now += BACKOFF_SECONDS - 1
        with pytest.raises(ParserUnavailable):
            self._docling().parse_bytes(PATH, b"%PDF")
        assert asked == ["docling"]
        clock.now += 1
        with pytest.raises(ParserUnavailable):
            self._docling().parse_bytes(PATH, b"%PDF")
        assert asked == ["docling", "docling"]

    def test_a_missing_extra_is_asked_about_each_time(self, monkeypatch) -> None:
        """Asking costs nothing, and an extra installed now counts at once."""
        asked = _failing(monkeypatch, MissingExtra("no extra"))
        for _ in range(2):
            with pytest.raises(ParserUnavailable):
                self._docling().parse_bytes(PATH, b"%PDF")
        assert asked == ["docling", "docling"]


class TestAFailureOfTheDocument:
    def test_a_document_past_a_limit_names_the_file_at_warning(
        self, monkeypatch, caplog
    ) -> None:
        _failing(monkeypatch, PastLimit("The text reader stopped on signal 6."))
        with caplog.at_level(logging.WARNING), pytest.raises(ParseError):
            PdfParser().parse_bytes(PATH, b"%PDF")
        assert f"{PATH}: The text reader stopped on signal 6." in caplog.text


class TestOneBadPdfStopsNoOther:
    """A failure while one PDF is read is that PDF's alone, for both readers."""

    @pytest.mark.parametrize("mode", ["text", "docling"])
    def test_it_names_the_file_and_the_next_pdf_is_read(
        self, monkeypatch, caplog, mode: str
    ) -> None:
        asked = _failing(monkeypatch, DocumentFailed("KeyError: a broken page"))
        parser = PdfParser()
        parser.pdf_parser = mode
        with caplog.at_level(logging.WARNING):
            for _ in range(2):
                with pytest.raises(ParseError) as raised:
                    parser.parse_bytes(PATH, b"%PDF")
                assert not isinstance(raised.value, ParserUnavailable)
        assert asked == [mode, mode]
        assert f"{PATH}: KeyError: a broken page" in caplog.text


class TestAMissingExtraSkipsThePdfFiles:
    """With no extra, the rest of the tree indexes, and no PDF is marked read."""

    class Embedder(PrefixingEmbedder):
        def _embed(self, texts):
            return [[1.0] for _ in texts]

    def test_the_rest_of_the_tree_indexes(self, tmp_path: Path, monkeypatch) -> None:
        from ish.adapters.parser.markdown import markdown_parser

        monkeypatch.setattr(convert_module.importlib.util, "find_spec", lambda n: None)
        (tmp_path / "spec.pdf").write_bytes(pdf([["text"]]))
        (tmp_path / "notes.md").write_text("# Notes\n\ntext\n")
        parser = PdfParser()
        parser.pdf_parser = "docling"
        store = PurePythonVectorStore(ranker=rank)
        index = Index(
            scan=Scan(parsers=[parser, markdown_parser()]),
            embedder=self.Embedder("fake"),
            vector_store=store,
        )
        stats = index.refresh(tmp_path)
        assert stats.files_parsed == 1
        assert set(map(Path, store.file_stamps())) == {tmp_path / "notes.md"}
        # The next refresh asks again, as for a file nobody could read.
        assert index.refresh(tmp_path).files_seen == 2
        assert set(map(Path, store.file_stamps())) == {tmp_path / "notes.md"}


class TestAnAnswerNeverConverts:
    """A conversion takes minutes. A question must not wait for one."""

    def test_with_no_kept_document_the_parse_fails_and_nothing_converts(
        self, monkeypatch, tmp_path: Path
    ) -> None:
        from ish.adapters.parser.pdf._kept import KeptDocuments

        asked = _failing(monkeypatch, AssertionError("no child"))
        parser = PdfParser()
        parser.pdf_parser = "docling"
        parser.kept = KeptDocuments(tmp_path / "docling")
        parser.converts = False
        with pytest.raises(ParseError, match="No kept docling document"):
            parser.parse_bytes(PATH, b"%PDF")
        assert asked == []

    def test_the_text_of_the_pages_of_a_place_stands_in(self) -> None:
        data = pdf([["one"], ["two"], ["three"]])
        parser = PdfParser()
        assert parser.read_place(PATH, data, PageRange(2, 3)) == "two\nthree\n"

    def test_a_place_that_is_no_page_range_has_no_text(self) -> None:
        assert PdfParser().read_place(PATH, b"", Section("1", "One")) is None


class TestOnlyDoclingIsSlow:
    """docling takes 2 to 3 s a page. The text reader reads 46 pages in 0.157 s."""

    @staticmethod
    def _docling(monkeypatch, installed: bool = True) -> PdfParser:
        found = object() if installed else None
        monkeypatch.setattr(convert_module.importlib.util, "find_spec", lambda n: found)
        parser = PdfParser()
        parser.pdf_parser = "docling"
        return parser

    def test_the_text_reader_is_not_slow(self) -> None:
        assert PdfParser().slow is False

    def test_docling_is_slow(self, monkeypatch) -> None:
        assert self._docling(monkeypatch).slow is True

    def test_docling_for_an_answer_converts_nothing_and_is_not_slow(
        self, monkeypatch
    ) -> None:
        parser = self._docling(monkeypatch)
        parser.converts = False
        assert parser.slow is False


class TestADeferredPdfIsNotSlow:
    """A PDF that waits for a later refresh converts nothing, so it is not slow.

    An index run then writes no batch before such a PDF. The fast files
    of a tree beside deferred PDF files share one embedding and one
    write of vectors.
    """

    def test_docling_with_no_extra_is_not_slow(self, monkeypatch) -> None:
        parser = TestOnlyDoclingIsSlow._docling(monkeypatch, installed=False)
        assert parser.slow is False

    def test_a_resting_docling_reader_is_not_slow(self, monkeypatch, clock) -> None:
        parser = TestOnlyDoclingIsSlow._docling(monkeypatch)
        parser_module.OUTAGES.failed("docling", ChildFailed("no model"))
        assert parser.slow is False
        clock.now += BACKOFF_SECONDS
        assert parser.slow is True

    def test_the_fast_files_are_written_together(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """No write before a PDF that defers: one embedding for every file."""
        from ish.adapters.parser.markdown import markdown_parser

        parser = TestOnlyDoclingIsSlow._docling(monkeypatch, installed=False)
        calls: list[int] = []

        class Counting(PrefixingEmbedder):
            def _embed(self, texts):
                calls.append(len(texts))
                return [[1.0] for _ in texts]

        for name in ("a", "b", "c"):
            folder = tmp_path / name
            folder.mkdir()
            (folder / "notes.md").write_text(f"# {name}\n\ntext {name}\n")
            (folder / "spec.pdf").write_bytes(pdf([["text"]]))
        Index(
            scan=Scan(parsers=[parser, markdown_parser()]),
            embedder=Counting("fake"),
            vector_store=PurePythonVectorStore(ranker=rank),
        ).refresh(tmp_path)

        assert calls == [3]

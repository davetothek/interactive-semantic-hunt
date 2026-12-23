"""Read real PDFs with pypdfium2: sections from the outline, or a chunk a page."""

from pathlib import Path
from typing import SupportsIndex

import pytest

from ish.adapters.parser.pdf import PdfParser, _text
from ish.adapters.parser.pdf._blocks import Block, OutlineEntry
from ish.adapters.parser.pdf._text import Titles, clean, outline, text_blocks
from ish.application.ports.parser import ParseError
from ish.domain.location import PageRange
from tests.unit.adapters.parser.pdf.pdf_files import Entry, pdf

PATH = Path("/tree/spec.pdf")


def _parse(data: bytes) -> list[tuple[str, str | None, PageRange, str]]:
    chunks = PdfParser().parse_bytes(PATH, data)
    return [(c.kind, c.symbol, c.location, c.text) for c in chunks]


class TestAnOutlineGivesTheSections:
    """Each outline entry starts a section where its title shows on its page."""

    def test_sections_follow_the_outline(self) -> None:
        data = pdf(
            [
                ["Front page", "Intro text"],
                ["Body", "1 Scope", "Scope text", "1.1 Terms (normative)", "terms"],
                ["more terms"],
                ["2 Clocks", "clock text"],
            ],
            [
                Entry(1, "1 Scope", 1),
                Entry(2, "1.1 Terms (normative)", 1),
                Entry(1, "2 Clocks", 3),
            ],
        )
        assert _parse(data) == [
            ("document", "spec", PageRange(1, 2), "Front page\nIntro text\nBody\n"),
            ("section", "1 Scope", PageRange(2, 2), "1 Scope\nScope text\n"),
            (
                "section",
                "1 Scope > 1.1 Terms (normative)",
                PageRange(2, 3),
                "1.1 Terms (normative)\nterms\nmore terms\n",
            ),
            ("section", "2 Clocks", PageRange(4, 4), "2 Clocks\nclock text\n"),
        ]

    def test_the_lines_of_the_chunks_follow_each_other(self) -> None:
        data = pdf(
            [["a", "1 One", "b"], ["2 Two", "c"]],
            [
                Entry(1, "1 One", 0),
                Entry(1, "2 Two", 1),
            ],
        )
        chunks = PdfParser().parse_bytes(PATH, data)
        assert [(c.start_line, c.end_line) for c in chunks] == [(1, 1), (2, 3), (4, 5)]
        assert {c.language for c in chunks} == {"pdf"}

    def test_a_title_the_page_does_not_show_starts_at_the_top_of_its_page(
        self,
    ) -> None:
        data = pdf([["intro"], ["text of two"]], [Entry(1, "Missing", 1)])
        assert _parse(data) == [
            ("document", "spec", PageRange(1, 1), "intro\n"),
            ("section", "Missing", PageRange(2, 2), "Missing\ntext of two\n"),
        ]

    def test_an_entry_that_opens_no_page_is_left_out(self) -> None:
        data = pdf([["1 One", "a"]], [Entry(1, "1 One", 0), Entry(1, "Lost", None)])
        assert [symbol for _k, symbol, _p, _t in _parse(data)] == ["1 One"]

    def test_an_entry_before_the_one_above_it_is_left_out(self) -> None:
        """Sections stay in page order."""
        data = pdf(
            [["1 One", "a"], ["2 Two", "b"]],
            [Entry(1, "2 Two", 1), Entry(1, "1 One", 0)],
        )
        assert [symbol for _k, symbol, _p, _t in _parse(data)] == ["spec", "2 Two"]

    def test_a_lost_ligature_still_finds_the_title(self) -> None:
        """pdfium reads the glyph fi of "Definitions" as an f alone."""
        data = pdf(
            [["intro", "2. Defnitions", "words"]], [Entry(1, "2 Definitions", 0)]
        )
        assert _parse(data)[1] == (
            "section",
            "2 Definitions",
            PageRange(1, 1),
            "2 Definitions\nwords\n",
        )


class TestNoOutlineGivesAChunkAPage:
    """With no outline, each page that holds text is a chunk of its own."""

    def test_each_page_is_named_by_its_label(self) -> None:
        data = pdf([["a"], [], ["c"]], labels=["iv", "v", "vi"])
        assert _parse(data) == [
            ("page", "page iv", PageRange(1, 1), "a\n"),
            ("page", "page vi", PageRange(3, 3), "c\n"),
        ]

    def test_a_page_with_no_label_is_named_by_its_number(self) -> None:
        assert _parse(pdf([["a"], ["b"]]))[1][1] == "page 2"

    def test_a_pdf_with_no_text_yields_no_chunk(self) -> None:
        """A scanned PDF holds images alone, and OCR is off."""
        assert _parse(pdf([[], []])) == []


class TestABrokenFile:
    def test_bytes_that_are_no_pdf_raise_a_parse_error(self) -> None:
        with pytest.raises(ParseError, match="not a PDF"):
            PdfParser().parse_bytes(PATH, b"not a pdf at all")

    def test_parse_reads_the_file_at_its_path(self, tmp_path: Path) -> None:
        file = tmp_path / "a.pdf"
        file.write_bytes(pdf([["hello"]]))
        assert [c.text for c in PdfParser().parse(file, "")] == ["hello\n"]


class TestTheOutline:
    """The child reads the outline with these functions. Here they run in place."""

    def _outline(self, data: bytes) -> list[OutlineEntry]:
        import pypdfium2

        document = pypdfium2.PdfDocument(data)
        try:
            return outline(document)
        finally:
            document.close()

    def test_an_entry_with_no_page_or_out_of_order_is_left_out(self) -> None:
        data = pdf(
            [["a"], ["b"]],
            [Entry(1, "Two", 1), Entry(1, "One", 0), Entry(1, "Nowhere", None)],
        )
        assert self._outline(data) == [OutlineEntry(1, "Two", 2)]


class Counted(str):
    """The text of a page that counts how often one of its letters is read."""

    reads = 0

    def __getitem__(self, key: SupportsIndex | slice) -> str:
        self.reads += 1
        return super().__getitem__(key)


class TestAPageWithManyEntries:
    """A small PDF can name 1,000 titles on one page of 300 KB.

    The reader folds the page once, not once for each entry.
    """

    def test_titles_the_page_shows(self) -> None:
        page = Counted("\n".join(f"{n} Part\ntext" for n in range(200)))
        entries = [OutlineEntry(1, f"{n} Part", 1) for n in range(200)]
        blocks = text_blocks([page], entries)
        assert [block.text for block in blocks[:4]] == [
            "0 Part",
            "text",
            "1 Part",
            "text",
        ]
        assert len(blocks) == 400
        assert page.reads < 5 * len(page)

    def test_titles_the_page_does_not_show(self) -> None:
        page = Counted("words of a page\n" * 200)
        entries = [OutlineEntry(1, f"Lost {n}", 1) for n in range(200)]
        blocks = text_blocks([page], entries)
        assert [block.text for block in blocks[:-1]] == [e.title for e in entries]
        assert blocks[-1].text == page.strip()
        assert page.reads < 5 * len(page)

    def test_a_title_that_ends_in_f_hides_no_letter_of_the_next(self) -> None:
        """A ligature never joins the end of one title and the start of the next."""
        blocks = text_blocks(
            ["1 Cutoff\nFirst\nwords"],
            [OutlineEntry(1, "1 Cutoff", 1), OutlineEntry(2, "First", 1)],
        )
        assert blocks == [
            Block("1 Cutoff", 1, 1, level=1),
            Block("First", 1, 1, level=2),
            Block("words", 1, 1),
        ]

    def test_many_titles_that_end_in_f(self) -> None:
        """Only the letters up to the next one that folds the same are read again."""
        page = Counted("f\ni\n" + "lf\ni\n" * 200)
        entries = [OutlineEntry(1, "f", 1), *[OutlineEntry(1, "ilf", 1)] * 200]
        blocks = text_blocks([page], entries)
        assert [block.text for block in blocks] == ["f", *["ilf"] * 200, "i"]
        assert page.reads < 10 * len(page)

    def test_an_outline_that_searches_too_much_does_not_parse(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Each search of a page counts the letters it passes."""
        entries = [OutlineEntry(1, "Lost", 1)] * 3
        monkeypatch.setattr(_text, "MAX_SEARCHED", 12)
        assert len(text_blocks(["a b c d"], entries)) == 4
        with pytest.raises(ParseError, match="searches more than 12 letters"):
            text_blocks(["a b c d e"], entries)


class TestTheHelpers:
    def test_clean_joins_line_endings_and_drops_control_characters(self) -> None:
        assert clean(" a\r\n\r\nb\x02 \rc￾") == "a\nb\nc"

    def test_find_title_ignores_case_and_marks(self) -> None:
        text = "x\n4.1 Addition in GF(2 8 )\ny"
        start, end = Titles([text]).find("4.1 addition in gf(28)", 0) or (0, 0)
        assert text[start:end] == "4.1 Addition in GF(2 8 )"

    def test_find_title_searches_from_the_start_given(self) -> None:
        assert Titles(["a b a"]).find("a", 0, 1) == (4, 5)

    def test_a_title_with_no_letter_is_never_found(self) -> None:
        assert Titles(["-- a"]).find("--", 0) is None

    def test_an_entry_past_the_last_page_is_passed_over(self) -> None:
        entries = [OutlineEntry(1, "Gone", 5)]
        assert text_blocks(["a"], entries) == [Block("a", 1, 1)]

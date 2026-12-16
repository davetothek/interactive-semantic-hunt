"""Read the document docling made of a PDF: sections, and a chunk for each table."""

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from ish.adapters.parser.pdf import PdfParser
from ish.adapters.parser.pdf import _convert as convert_module
from ish.adapters.parser.pdf._blocks import Block, OutlineEntry
from ish.adapters.parser.pdf._docling import blocks_from
from ish.application.ports.parser import ParseError
from ish.domain.location import PageRange
from tests.unit.adapters.parser.pdf.docling_files import Document
from tests.unit.adapters.parser.pdf.pdf_files import Entry, pdf

PATH = Path("/tree/spec.pdf")


def _docling(
    monkeypatch,
    document: Any,
    limit: int | None = None,
    outline: Sequence[tuple[int, str, int]] = (),
) -> PdfParser:
    """Return a docling parser whose child gives *document* and *outline*."""
    if isinstance(document, bytes):
        raw = document
    else:
        raw = json.dumps({"outline": outline, "document": document}).encode()
    monkeypatch.setattr(convert_module, "read", lambda mode, data, limits: raw)
    parser = PdfParser()
    parser.pdf_parser = "docling"
    if limit is not None:
        parser.limit = limit
    return parser


class TestNumberedHeadingsWithoutAnOutline:
    """With no outline, only a numbered heading starts a section."""

    def test_a_numbered_heading_starts_a_section_at_its_depth(self) -> None:
        doc = Document()
        doc.text("Cover", 1)
        doc.heading("1 Scope", 2)
        doc.text("scope text", 2)
        doc.heading("Note:", 2)
        doc.heading("1.2.3 Deep", 3)
        doc.heading("A.1 Annex part", 4)
        doc.heading("Annex B", 5)
        doc.heading("Appendix C Tables", 6)
        assert blocks_from(doc.data, []) == [
            Block("Cover", 1, 1),
            Block("1 Scope", 2, 2, level=1),
            Block("scope text", 2, 2),
            Block("Note:", 2, 2),
            Block("1.2.3 Deep", 3, 3, level=3),
            Block("A.1 Annex part", 4, 4, level=2),
            Block("Annex B", 5, 5, level=1),
            Block("Appendix C Tables", 6, 6, level=1),
        ]

    def test_a_numbered_heading_may_end_its_number_with_a_dot(self) -> None:
        doc = Document()
        doc.heading("2. Clocks", 1)
        assert blocks_from(doc.data, [])[0].level == 1

    def test_a_word_is_no_number(self) -> None:
        doc = Document()
        doc.heading("A Note", 1)
        assert blocks_from(doc.data, [])[0].level is None


class TestTheOutlineNamesTheHeadings:
    """With an outline, a heading starts a section only when an entry names it."""

    def test_a_heading_takes_the_title_and_level_of_its_entry(self) -> None:
        doc = Document()
        doc.heading("2. Defnitions", 3)
        doc.text("Algorithm 2 Pseudocode", 3, label="section_header")
        entries = [OutlineEntry(2, "2 Definitions", 3)]
        assert blocks_from(doc.data, entries) == [
            Block("2 Definitions", 3, 3, level=2),
            Block("Algorithm 2 Pseudocode", 3, 3),
        ]

    def test_a_line_of_the_contents_before_its_page_is_no_heading(self) -> None:
        doc = Document()
        doc.text("1 Scope", 2)
        doc.heading("1 Scope", 5)
        entries = [OutlineEntry(1, "1 Scope", 5)]
        assert blocks_from(doc.data, entries) == [
            Block("1 Scope", 2, 2),
            Block("1 Scope", 5, 5, level=1),
        ]

    def test_a_heading_may_sit_on_the_page_after_its_entry(self) -> None:
        doc = Document()
        doc.heading("Scope", 6)
        assert blocks_from(doc.data, [OutlineEntry(1, "Scope", 5)])[0].level == 1

    def test_an_entry_docling_did_not_find_is_passed_over(self) -> None:
        doc = Document()
        doc.heading("Two", 2)
        doc.heading("One", 2)
        entries = [OutlineEntry(1, "Lost", 1), OutlineEntry(1, "Two", 2)]
        entries.append(OutlineEntry(1, "One", 2))
        assert [b.level for b in blocks_from(doc.data, entries)] == [1, 1]

    def test_a_table_reads_in_place_under_the_outline(self) -> None:
        doc = Document()
        doc.heading("Scope", 1)
        doc.table([["a", "b"]])
        assert blocks_from(doc.data, [OutlineEntry(1, "Scope", 1)]) == [
            Block("Scope", 1, 1, level=1),
            Block("", 1, 1, cells=(("a", "b"),)),
        ]

    def test_an_entry_further_than_the_lookahead_is_not_reached(self) -> None:
        doc = Document()
        doc.heading("Far", 1)
        entries = [OutlineEntry(1, f"Lost {n}", 1) for n in range(8)]
        entries.append(OutlineEntry(1, "Far", 1))
        assert blocks_from(doc.data, entries)[0].level is None


class TestWhatTheWalkReads:
    def test_page_furniture_a_contents_table_and_figure_text_are_left_out(
        self,
    ) -> None:
        doc = Document()
        doc.text("Running header", layer="furniture")
        doc.table([["1 Scope", "3"]], label="document_index")
        picture = doc.picture()
        doc.text("axis label", parent=picture)
        doc.caption(picture, "Figure 1 Clock tree")
        doc.text("   ")
        assert blocks_from(doc.data, []) == [Block("Figure 1 Clock tree", 1, 1)]

    def test_the_items_of_a_group_read_in_place(self) -> None:
        doc = Document()
        doc.text("before")
        group = doc.group()
        doc.text("one", label="list_item", parent=group)
        nested = doc.text("two", label="list_item", parent=group)
        doc.text("two and a half", label="list_item", parent=nested)
        doc.text("after")
        assert [b.text for b in blocks_from(doc.data, [])] == [
            "before",
            "one",
            "two",
            "two and a half",
            "after",
        ]

    def test_a_reference_that_names_nothing_is_passed_over(self) -> None:
        doc = Document()
        doc.text("kept")
        doc.data["body"]["children"] += [
            {"$ref": "#/texts/9"},
            {"$ref": "#/texts/x"},
            {"$ref": "#/nothing/0"},
            {"$ref": "#/body"},
        ]
        assert [b.text for b in blocks_from(doc.data, [])] == ["kept"]

    def test_a_document_with_no_body_holds_nothing(self) -> None:
        assert blocks_from({"texts": []}, []) == []

    def test_an_item_with_no_page_is_on_page_one(self) -> None:
        doc = Document()
        doc.text("floating")["prov"] = []
        assert blocks_from(doc.data, []) == [Block("floating", 1, 1)]


class TestTables:
    """A table is a chunk of its own, in Markdown, under its section."""

    def test_a_table_is_markdown_under_its_section(self, monkeypatch) -> None:
        doc = Document()
        doc.heading("3 Registers", 4)
        doc.text("The registers follow.", 4)
        table = doc.table([["Name", "Reset"], ["CTRL", "0x0"]], pages=(4, 5))
        doc.caption(table, "Table 7 Registers")
        doc.caption(table, "Table 7 Registers", listed=False)
        doc.text("a footnote of the table", label="footnote", parent=table)
        doc.text("After the table.", 5)
        chunks = _docling(monkeypatch, doc.data).parse_bytes(PATH, pdf([["x"]] * 5))
        assert [(c.kind, c.symbol, c.location, c.text) for c in chunks] == [
            (
                "section",
                "3 Registers",
                PageRange(4, 5),
                "3 Registers\nThe registers follow.\nAfter the table.\n",
            ),
            (
                "table",
                "3 Registers (table)",
                PageRange(4, 5),
                "3 Registers (table)\nTable 7 Registers\n| Name | Reset |\n"
                "| --- | --- |\n| CTRL | 0x0 |\n",
            ),
        ]

    def test_a_spanned_cell_shows_in_each_place_it_covers(self) -> None:
        doc = Document()
        doc.table([["", "", "x"], ["a", "b", "c"]], spans=[(0, 1, 0, 2, "Field")])
        (block,) = blocks_from(doc.data, [])
        assert block.cells == (("Field", "Field", "x"), ("a", "b", "c"))

    def test_an_empty_row_and_a_cell_outside_the_grid_are_dropped(self) -> None:
        doc = Document()
        table = doc.table([["a"], [""]])
        table["data"]["table_cells"].append(
            {
                "text": "outside",
                "start_row_offset_idx": 5,
                "end_row_offset_idx": 6,
                "start_col_offset_idx": 0,
                "end_col_offset_idx": 1,
            }
        )
        assert blocks_from(doc.data, [])[0].cells == (("a",),)

    def test_a_table_with_no_cell_and_no_caption_is_left_out(self) -> None:
        doc = Document()
        doc.table([])
        assert blocks_from(doc.data, []) == []

    def test_a_long_table_divides_between_rows_and_repeats_its_head(
        self, monkeypatch
    ) -> None:
        doc = Document()
        doc.table(
            [["Name", "Value"], *([f"REG{n}", "0x" + "0" * 30] for n in range(6))]
        )
        parser = _docling(monkeypatch, doc.data, limit=150)
        tables = [
            c for c in parser.parse_bytes(PATH, pdf([["x"]])) if c.kind == "table"
        ]
        assert len(tables) == 3
        for chunk in tables:
            assert chunk.text.startswith(
                "spec (table)\n| Name | Value |\n| --- | --- |\n"
            )
        assert sum(chunk.text.count("| REG") for chunk in tables) == 6

    def test_a_table_of_one_row_is_its_head(self, monkeypatch) -> None:
        doc = Document()
        doc.table([["Only", "row"]])
        chunks = _docling(monkeypatch, doc.data).parse_bytes(PATH, pdf([["x"]]))
        assert [c.text for c in chunks] == [
            "spec (table)\n| Only | row |\n| --- | --- |\n"
        ]


class TestALongSection:
    def test_a_long_section_divides_between_blocks_with_their_pages(
        self, monkeypatch
    ) -> None:
        doc = Document()
        doc.heading("1 Long", 1)
        for page in (1, 2, 3):
            doc.text(f"page {page} " + "w" * 60, page)
        chunks = _docling(monkeypatch, doc.data, limit=150).parse_bytes(
            PATH, pdf([["x"]] * 3)
        )
        assert [(c.symbol, c.location) for c in chunks] == [
            ("1 Long", PageRange(1, 2)),
            ("1 Long", PageRange(3, 3)),
        ]


class TestTheDocumentFromTheChild:
    def test_bytes_that_are_not_json_raise_a_parse_error(self, monkeypatch) -> None:
        parser = _docling(monkeypatch, b"2026-12-16 a log line {")
        with pytest.raises(ParseError, match="did not write JSON"):
            parser.parse_bytes(PATH, pdf([["x"]]))

    def test_json_that_is_no_object_raises_a_parse_error(self, monkeypatch) -> None:
        parser = _docling(monkeypatch, b"[1, 2]")
        with pytest.raises(ParseError, match="did not write a JSON object"):
            parser.parse_bytes(PATH, pdf([["x"]]))

    def test_an_answer_with_no_document_raises_a_parse_error(self, monkeypatch) -> None:
        parser = _docling(monkeypatch, b'{"outline": []}')
        with pytest.raises(ParseError, match="holds no document"):
            parser.parse_bytes(PATH, pdf([["x"]]))

    def test_the_outline_of_the_pdf_names_the_headings(self, monkeypatch) -> None:
        doc = Document()
        doc.heading("Foreword", 1)
        doc.heading("1. Scope", 2)
        doc.text("scope", 2)
        data = pdf([["Foreword"], ["1. Scope", "scope"]], [Entry(1, "1 Scope", 1)])
        parser = _docling(monkeypatch, doc.data, outline=[(1, "1 Scope", 2)])
        chunks = parser.parse_bytes(PATH, data)
        assert [(c.kind, c.symbol) for c in chunks] == [
            ("document", "spec"),
            ("section", "1 Scope"),
        ]


class TestARealDoclingDocument:
    """Pages 10 to 13 of FIPS 197 of NIST, as docling 2.159 wrote them.

    The sample holds the shape docling writes, which the stand-in of
    the other tests copies: references, groups, captions, and cells.
    """

    SAMPLE = Path(__file__).parent / "data" / "fips197-pages-10-13.json.gz"

    def _blocks(self) -> list[Block]:
        import gzip

        return blocks_from(json.loads(gzip.decompress(self.SAMPLE.read_bytes())), [])

    def test_the_numbered_headings_start_the_sections(self) -> None:
        headings = [(b.level, b.first, b.text) for b in self._blocks() if b.level]
        assert headings == [
            (1, 1, "2. Defnitions"),
            (2, 1, "2.1 Terms and Acronyms"),
            (2, 2, "2.2 List of Functions"),
            (2, 3, "2.3 Algorithm Parameters and Symbols"),
            (1, 4, "3. Notation and Conventions"),
            (2, 4, "3.1 Inputs and Outputs"),
            (2, 4, "3.2 Bytes"),
            (2, 4, "3.3 Indexing of Byte Sequences"),
        ]

    def test_each_table_keeps_its_cells_and_its_caption(self) -> None:
        tables = [b for b in self._blocks() if b.cells]
        assert [(b.first, len(b.cells)) for b in tables] == [
            (1, 16),
            (2, 20),
            (3, 22),
            (4, 4),
        ]
        assert tables[0].cells[0] == ("AES", "Advanced Encryption Standard.")
        assert (
            tables[3].text == "Table 1. Hexadecimal representation of 4-bit sequences"
        )
        assert tables[3].cells[1][:3] == ("Character", "0", "1")

"""Test the Word parser against small documents built in memory."""

from pathlib import Path
from weakref import WeakSet

import pytest

from ish.adapters.parser import _ooxml
from ish.adapters.parser import docx as docx_module
from ish.adapters.parser.docx import TABLE_CHARS, DocxParser
from ish.application.ports.parser import BinaryParser, ParseError, is_binary
from ish.domain.location import Section
from tests.unit.adapters.parser.ooxml_files import (
    HEADINGS,
    docx,
    main_rels,
    package,
    para,
    style,
    table,
)

DOC = Path("spec.docx")


@pytest.fixture()
def parser() -> DocxParser:
    return DocxParser()


def listed(parser: DocxParser, body: str, styles: str | None = HEADINGS):
    chunks = parser.parse_bytes(DOC, docx(body, styles))
    return [(c.kind, c.symbol, c.location.render()) for c in chunks]


class TestIdentity:
    """Verify the parser reads bytes and claims the Word suffixes."""

    def test_satisfies_the_binary_port(self, parser: DocxParser) -> None:
        assert isinstance(parser, BinaryParser)
        assert is_binary(parser)
        assert parser.language == "docx"

    def test_claims_documents_and_templates(self, parser: DocxParser) -> None:
        assert parser.suffixes == {".docx", ".docm", ".dotx", ".dotm"}

    def test_parse_reads_the_file_itself(self, tmp_path: Path) -> None:
        path = tmp_path / "spec.docx"
        path.write_bytes(docx(para("Hello.")))
        (chunk,) = DocxParser().parse(path, "")
        assert chunk.text == "Hello.\n"


class TestSections:
    """Verify a section runs from one heading to the next, with its number."""

    def test_headings_divide_and_number_the_document(self, parser) -> None:
        body = (
            para("Preface.")
            + para("Clock", "Heading1")
            + para("The PLL.")
            + para("Dividers", "Heading2")
            + para("Ratios.")
            + para("Gating", "Heading2")
            + para("Reset", "Heading1")
        )
        assert listed(parser, body) == [
            ("document", "spec", "#section=0"),
            ("section", "Clock", "#section=1"),
            ("section", "Clock > Dividers", "#section=1.1"),
            ("section", "Clock > Gating", "#section=1.2"),
            ("section", "Reset", "#section=2"),
        ]

    def test_a_section_holds_its_heading_and_its_text(self, parser) -> None:
        chunks = parser.parse_bytes(
            DOC, docx(para("Clock", "Heading1") + para("The PLL."), HEADINGS)
        )
        (chunk,) = chunks
        assert chunk.text == "Clock\nThe PLL.\n"
        assert chunk.place == Section("1", "Clock")
        assert (chunk.start_line, chunk.end_line, chunk.language) == (1, 2, "docx")

    def test_a_skipped_level_keeps_the_path_and_counts_zero(self, parser) -> None:
        styles = HEADINGS + style("Heading3", "heading 3")
        body = para("Top", "Heading1") + para("Deep", "Heading3")
        assert listed(parser, body, styles)[1] == (
            "section",
            "Top > Deep",
            "#section=1.0.1",
        )

    def test_the_outline_level_of_a_style_makes_a_heading(self, parser) -> None:
        """A localized template names its headings in its own language."""
        styles = style(
            "Rubrik1", "Rubrik 1", '<w:pPr><w:outlineLvl w:val="0"/></w:pPr>'
        )
        assert listed(parser, para("Klokke", "Rubrik1"), styles) == [
            ("section", "Klokke", "#section=1")
        ]

    def test_a_style_based_on_a_heading_is_a_heading(self, parser) -> None:
        styles = HEADINGS + (
            '<w:style w:type="paragraph" w:styleId="Chapter">'
            '<w:name w:val="Chapter"/><w:basedOn w:val="Heading1"/></w:style>'
        )
        assert listed(parser, para("One", "Chapter"), styles)[0][2] == "#section=1"

    def test_a_loop_of_based_styles_is_body_text(self, parser) -> None:
        styles = (
            '<w:style w:type="paragraph" w:styleId="A"><w:basedOn w:val="B"/></w:style>'
            '<w:style w:type="paragraph" w:styleId="B"><w:basedOn w:val="A"/></w:style>'
            '<w:style w:type="character" w:styleId="C"><w:name w:val="heading 1"/>'
            "</w:style>"
        )
        assert listed(parser, para("Text", "A") + para("More", "C"), styles) == [
            ("document", "spec", "#section=0")
        ]

    def test_an_outline_level_on_the_paragraph_decides(self, parser) -> None:
        heading = (
            '<w:p><w:pPr><w:outlineLvl w:val="1"/></w:pPr>'
            "<w:r><w:t>Made a heading</w:t></w:r></w:p>"
        )
        body_text = (
            '<w:p><w:pPr><w:pStyle w:val="Heading1"/><w:outlineLvl w:val="9"/>'
            "</w:pPr><w:r><w:t>Made body text</w:t></w:r></w:p>"
        )
        assert listed(parser, heading + body_text) == [
            ("section", "Made a heading", "#section=0.1")
        ]

    def test_a_document_with_no_styles_is_one_chunk(self, parser) -> None:
        assert listed(parser, para("Text", "Heading1"), None) == [
            ("document", "spec", "#section=0")
        ]


class TestText:
    """Verify what a paragraph reads as, and what it leaves out."""

    def text(self, parser: DocxParser, body: str) -> str:
        return "".join(c.text for c in parser.parse_bytes(DOC, docx(body)))

    def test_tabs_breaks_and_hyphens(self, parser) -> None:
        body = (
            "<w:p><w:r><w:t>a</w:t><w:tab/><w:t>b</w:t><w:br/><w:t>c</w:t>"
            "<w:noBreakHyphen/><w:t>d</w:t></w:r></w:p>"
        )
        assert self.text(parser, body) == "a\tb\nc-d\n"

    def test_deleted_text_and_field_codes_are_left_out(self, parser) -> None:
        body = (
            "<w:p><w:del><w:r><w:delText>old</w:delText></w:r></w:del>"
            '<w:ins><w:r><w:t xml:space="preserve">new </w:t></w:r></w:ins>'
            "<w:r><w:instrText>PAGE</w:instrText></w:r>"
            "<w:hyperlink><w:r><w:t>link</w:t></w:r></w:hyperlink></w:p>"
        )
        assert self.text(parser, body) == "new link\n"

    def test_a_text_box_is_read_once_after_its_paragraph(self, parser) -> None:
        """The fallback copy of a drawing repeats the text box."""
        box = "<w:txbxContent>" + para("In the box.") + "</w:txbxContent>"
        body = (
            "<w:p><w:r><w:t>Anchor.</w:t></w:r><w:r><mc:AlternateContent>"
            f"<mc:Choice><w:drawing>{box}</w:drawing></mc:Choice>"
            f"<mc:Fallback><w:pict>{box}</w:pict></mc:Fallback>"
            "</mc:AlternateContent></w:r></w:p>"
        )
        assert self.text(parser, body) == "Anchor.\nIn the box.\n"

    def test_a_heading_in_a_text_box_is_body_text(self, parser) -> None:
        box = "<w:txbxContent>" + para("Boxed", "Heading1") + "</w:txbxContent>"
        body = f"<w:p><w:r><w:pict>{box}</w:pict></w:r></w:p>"
        assert listed(parser, body) == [("document", "spec", "#section=0")]

    def test_a_content_control_is_read(self, parser) -> None:
        body = f"<w:sdt><w:sdtContent>{para('Inside.')}</w:sdtContent></w:sdt>"
        assert self.text(parser, body) == "Inside.\n"

    def test_an_empty_paragraph_gives_no_line(self, parser) -> None:
        assert self.text(parser, "<w:p/>" + para("a") + "<w:p><w:r/></w:p>") == "a\n"


class TestTables:
    """Verify a table is one row to a line, and a large one stands apart."""

    def test_a_small_table_stays_in_its_section(self, parser) -> None:
        body = para("Regs", "Heading1") + table(("Name", "Reset"), ("CTRL", "0x0"))
        (chunk,) = parser.parse_bytes(DOC, docx(body, HEADINGS))
        assert chunk.text == "Regs\n| Name | Reset |\n| CTRL | 0x0 |\n"

    def test_a_large_table_is_a_chunk_of_its_own(self, parser) -> None:
        rows = [(f"REG_{n}", f"Register {n} of the block.") for n in range(40)]
        body = (
            para("Regs", "Heading1")
            + para("Before.")
            + table(("Name", "Description"), *rows)
            + para("After.")
        )
        section, *tables = parser.parse_bytes(DOC, docx(body, HEADINGS))
        assert section.text == "Regs\nBefore.\n| Name | Description |\nAfter.\n"
        assert [t.kind for t in tables] == ["table"]
        (piece,) = tables
        assert piece.symbol == "Regs (table)"
        assert piece.place == Section("1", "Regs")
        assert piece.text.startswith("Regs (table)\n| Name | Description |\n")
        assert piece.start_line == section.end_line + 1
        assert len(piece.text) > TABLE_CHARS

    def test_each_piece_of_a_long_table_repeats_its_head(self, parser) -> None:
        parser.limit = 300
        rows = [(f"REG_{n}", f"Register {n} of the block.") for n in range(40)]
        body = para("Regs", "Heading1") + table(("Name", "Description"), *rows)
        _section, *pieces = parser.parse_bytes(DOC, docx(body, HEADINGS))
        assert len(pieces) > 1
        assert all(len(p.text) <= 300 for p in pieces)
        assert all(p.text.split("\n")[1] == "| Name | Description |" for p in pieces)
        body_rows = [line for p in pieces for line in p.text.splitlines()[2:]]
        assert len(body_rows) == 40

    def test_a_large_table_of_one_row_stays_in_its_section(self, parser) -> None:
        body = table(("x" * (TABLE_CHARS + 10),))
        (chunk,) = parser.parse_bytes(DOC, docx(body))
        assert chunk.kind == "document"

    def test_a_nested_table_is_read_inside_its_cell(self, parser) -> None:
        inner = table(("inner",))
        body = "<w:tbl><w:tr><w:tc>" + para("outer") + inner + "</w:tc></w:tr></w:tbl>"
        (chunk,) = parser.parse_bytes(DOC, docx(body))
        assert chunk.text == "| outer inner |\n"

    def test_cells_inside_a_content_control_are_read(self, parser) -> None:
        cell = "<w:tc>" + para("SDT cell") + "</w:tc>"
        body = f"<w:tbl><w:tr><w:sdt><w:sdtContent>{cell}</w:sdtContent></w:sdt>"
        body += "</w:tr></w:tbl>"
        (chunk,) = parser.parse_bytes(DOC, docx(body))
        assert chunk.text == "| SDT cell |\n"

    def test_a_table_with_no_row_gives_nothing(self, parser) -> None:
        assert parser.parse_bytes(DOC, docx("<w:tbl/>")) == []


class TestAHeadThatEachPieceRepeats:
    """Verify a long first row above many rows stops at a limit of text.

    Each piece of a table repeats the first row. A first row of 1 MB above
    6,000 rows that each fill a piece stands for 6 GB.
    """

    def test_a_long_first_row_above_many_rows_fails(self, parser, monkeypatch) -> None:
        monkeypatch.setattr(_ooxml, "MAX_TEXT_CHARS", 100_000)
        parser.limit = 1_000
        body = table(("h" * 5_000,), *(("r" * 900,) for _ in range(40)))
        with pytest.raises(ParseError, match="more than 100000 characters"):
            parser.parse_bytes(Path("a.docx"), docx(body))

    def test_each_piece_within_the_limit_repeats_the_first_row(self, parser) -> None:
        parser.limit = 1_000
        body = table(("h" * 5_000,), *(("r" * 900,) for _ in range(40)))
        chunks = parser.parse_bytes(Path("a.docx"), docx(body))
        tables = [chunk for chunk in chunks if chunk.kind == "table"]
        assert len(tables) == 40
        assert all("h" * 5_000 in chunk.text for chunk in tables)


class TestNesting:
    """Verify a depth that no Word file has costs no more than its text."""

    DEPTH = 5000

    def text(self, parser, body: str) -> str:
        [chunk] = parser.parse_bytes(DOC, docx(body, HEADINGS))
        return chunk.text

    def test_runs_of_any_depth_are_read(self, parser) -> None:
        run = "<w:r>" * self.DEPTH + "<w:t>Deep</w:t>" + "</w:r>" * self.DEPTH
        assert self.text(parser, f"<w:p>{run}</w:p>") == "Deep\n"

    def test_content_controls_of_any_depth_are_read(self, parser) -> None:
        body = "<w:sdt>" * self.DEPTH + para("Deep") + "</w:sdt>" * self.DEPTH
        assert self.text(parser, body) == "Deep\n"

    def test_controls_of_any_depth_around_a_row_are_read(self, parser) -> None:
        body = table(("Deep",))
        body = body.replace("<w:tr>", "<w:sdt>" * self.DEPTH + "<w:tr>")
        body = body.replace("</w:tr>", "</w:tr>" + "</w:sdt>" * self.DEPTH)
        assert self.text(parser, body) == "| Deep |\n"

    def test_boxes_inside_boxes_are_read_in_their_order(self, parser) -> None:
        def box(inner: str) -> str:
            return f"<w:r><w:txbxContent>{inner}</w:txbxContent></w:r>"

        third = f"<w:p>{box(para('three'))}<w:r><w:t>two</w:t></w:r></w:p>"
        body = f"<w:p><w:r><w:t>one</w:t></w:r>{box(third)}{box(para('four'))}</w:p>"
        assert self.text(parser, body + para("five")) == "one\ntwo\nthree\nfour\nfive\n"

    def test_a_paragraph_inside_one_of_a_cell_is_read_once(self, parser) -> None:
        outer = para("CELL").replace("</w:p>", f"{para('inner')}</w:p>")
        body = table(("x",)).replace(para("x"), outer)
        assert self.text(parser, body) == "| CELL inner |\n"

    def test_a_paragraph_inside_one_of_the_body_is_read_once(self, parser) -> None:
        body = para("outer ").replace("</w:p>", f"{para('inner')}</w:p>")
        assert self.text(parser, body) == "outer inner\n"

    def test_a_long_chain_of_styles_is_followed(self, parser) -> None:
        chain = "".join(
            style(f"s{n}", "body", f'<w:basedOn w:val="s{n + 1}"/>')
            for n in range(self.DEPTH)
        )
        last = style(f"s{self.DEPTH}", "heading 1")
        body = para("Scope", "s0") + para("text")
        assert listed(parser, body, chain + last) == [
            ("section", "Scope", "#section=1")
        ]

    def test_the_styles_are_let_go_before_the_body_is_read(
        self, parser, monkeypatch
    ) -> None:
        """A tree takes many times the size of its part."""
        alive: WeakSet = WeakSet()
        most = 0
        read = docx_module.parse_part

        def counted(package, name):
            nonlocal most
            root = read(package, name)
            alive.add(root)
            most = max(most, len(alive))
            return root

        monkeypatch.setattr(docx_module, "parse_part", counted)
        assert self.text(parser, para("text")) == "text\n"
        assert most == 1


class TestAnOutlineLevelThatIsNoNumber:
    """Verify a level of characters that ``int()`` refuses reads as body text."""

    @pytest.mark.parametrize("value", ["²", "9" * 5000])
    def test_the_paragraph_is_body_text(self, parser, value) -> None:
        props = f'<w:pPr><w:outlineLvl w:val="{value}"/></w:pPr>'
        body = para("text").replace("<w:r>", f"{props}<w:r>")
        assert listed(parser, body) == [("document", "spec", "#section=0")]


class TestFiles:
    """Verify an empty document gives nothing, and a broken one fails."""

    def test_an_empty_body_gives_nothing(self, parser) -> None:
        assert parser.parse_bytes(DOC, docx("")) == []

    def test_a_document_with_no_body_gives_nothing(self, parser) -> None:
        data = package(
            {
                "_rels/.rels": main_rels("word/document.xml"),
                "word/document.xml": "<document/>",
            }
        )
        assert parser.parse_bytes(DOC, data) == []

    def test_a_package_without_its_document_gives_nothing(self, parser) -> None:
        data = package({"_rels/.rels": main_rels("word/document.xml")})
        assert parser.parse_bytes(DOC, data) == []

    def test_a_file_that_is_not_a_document_fails(self, parser) -> None:
        with pytest.raises(ParseError):
            parser.parse_bytes(DOC, b"plain text")

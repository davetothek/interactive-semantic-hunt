"""Test the Excel parser against small workbooks built in memory."""

from pathlib import Path

import pytest

from ish.adapters.parser import _ooxml
from ish.adapters.parser import xlsx as xlsx_module
from ish.adapters.parser.xlsx import XlsxParser
from ish.application.ports.parser import BinaryParser, ParseError
from ish.domain.location import CellRange
from tests.unit.adapters.parser.ooxml_files import (
    linked,
    main_rels,
    package,
    row,
    xlsx,
)

BOOK = Path("regs.xlsx")


@pytest.fixture()
def parser() -> XlsxParser:
    return XlsxParser()


def texts(parser: XlsxParser, data: bytes) -> list[str]:
    return [chunk.text for chunk in parser.parse_bytes(BOOK, data)]


class TestIdentity:
    """Verify the parser reads bytes and claims the Excel suffixes."""

    def test_satisfies_the_binary_port(self, parser: XlsxParser) -> None:
        assert isinstance(parser, BinaryParser)
        assert parser.language == "xlsx"

    def test_claims_workbooks_and_templates(self, parser: XlsxParser) -> None:
        assert parser.suffixes == {".xlsx", ".xlsm", ".xltx", ".xltm"}

    def test_parse_reads_the_file_itself(self, tmp_path: Path) -> None:
        path = tmp_path / "regs.xlsx"
        path.write_bytes(xlsx([("Regs", row(1, "Name"))]))
        (chunk,) = XlsxParser().parse(path, "")
        assert chunk.text == "Regs\n| Name |\n"


class TestSheets:
    """Verify a sheet is a table under its name, located by its cells."""

    def test_a_small_sheet_is_one_chunk(self, parser) -> None:
        rows = row(2, "Name", "Reset") + row(3, "CTRL", "0x0")
        (chunk,) = parser.parse_bytes(BOOK, xlsx([("Regs", rows)]))
        assert chunk.text == "Regs\n| Name | Reset |\n| CTRL | 0x0 |\n"
        assert (chunk.kind, chunk.symbol) == ("sheet", "Regs")
        assert chunk.place == CellRange("Regs", "A2:B3")
        assert chunk.location.render() == "#'Regs'!A2:B3"

    def test_each_sheet_follows_the_last(self, parser) -> None:
        data = xlsx([("One", row(1, "a")), ("Two", row(1, "b"))])
        chunks = parser.parse_bytes(BOOK, data)
        assert [(c.symbol, c.start_line, c.end_line) for c in chunks] == [
            ("One", 1, 2),
            ("Two", 3, 4),
        ]

    def test_columns_run_from_the_first_used_to_the_last(self, parser) -> None:
        rows = (
            '<row r="1"><c r="C1" t="inlineStr"><is><t>h1</t></is></c>'
            '<c r="E1" t="inlineStr"><is><t>h3</t></is></c></row>'
            '<row r="2"><c r="D2"><v>4</v></c></row>'
        )
        (chunk,) = parser.parse_bytes(BOOK, xlsx([("S", rows)]))
        assert chunk.text == "S\n| h1 |  | h3 |\n|  | 4 |  |\n"
        assert chunk.place == CellRange("S", "C1:E2")

    def test_a_row_and_a_cell_with_no_reference_follow_the_one_before(
        self, parser
    ) -> None:
        rows = (
            '<row r="4"><c t="inlineStr"><is><t>a</t></is></c>'
            '<c t="inlineStr"><is><t>b</t></is></c></row>'
            '<row><c r="B5"><v>2</v></c></row>'
        )
        (chunk,) = parser.parse_bytes(BOOK, xlsx([("S", rows)]))
        assert chunk.place == CellRange("S", "A4:B5")

    def test_a_long_sheet_divides_and_each_block_repeats_its_head(self, parser) -> None:
        parser.limit = 60
        rows = row(1, "Name", "Reset") + "".join(
            row(n, f"REG_{n}", "0x0") for n in range(2, 12)
        )
        chunks = parser.parse_bytes(BOOK, xlsx([("Regs", rows)]))
        assert len(chunks) > 1
        assert all(c.text.startswith("Regs\n| Name | Reset |\n") for c in chunks)
        assert all(len(c.text) <= 60 for c in chunks)
        assert chunks[0].place == CellRange("Regs", "A1:B3")
        assert chunks[1].place == CellRange("Regs", "A4:B5")
        assert chunks[-1].place.cells.endswith(":B11")

    def test_a_sheet_of_only_its_head_is_one_chunk(self, parser) -> None:
        (chunk,) = parser.parse_bytes(BOOK, xlsx([("S", row(7, "only"))]))
        assert chunk.place == CellRange("S", "A7:A7")

    def test_a_sheet_with_no_value_gives_nothing(self, parser) -> None:
        rows = '<row r="1"><c r="A1"/></row>'
        assert parser.parse_bytes(BOOK, xlsx([("Empty", rows)])) == []

    def test_a_chart_sheet_is_left_out(self, parser) -> None:
        data = xlsx(
            [("Chart", row(1, "x")), ("S", row(1, "y"))], kinds={"Chart": "chartsheet"}
        )
        assert texts(parser, data) == ["S\n| y |\n"]

    def test_a_sheet_whose_relationship_is_missing_is_left_out(self, parser) -> None:
        data = xlsx([("S", row(1, "y"))])
        from io import BytesIO
        from zipfile import ZipFile

        source = ZipFile(BytesIO(data))
        kept = {
            name: source.read(name)
            for name in source.namelist()
            if name != "xl/_rels/workbook.xml.rels"
        }
        assert parser.parse_bytes(BOOK, package(kept)) == []

    def test_a_column_past_z_is_named_with_two_letters(self, parser) -> None:
        rows = '<row r="1"><c r="AB1"><v>1</v></c><c r="BA1"><v>2</v></c></row>'
        (chunk,) = parser.parse_bytes(BOOK, xlsx([("S", rows)]))
        assert chunk.place == CellRange("S", "AB1:BA1")
        assert chunk.text.count("|") == 27


class TestValues:
    """Verify each kind of cell shows the value Excel stored."""

    def value(self, parser: XlsxParser, cell: str, shared=None) -> str:
        rows = f'<row r="1">{cell}</row>'
        (text,) = texts(parser, xlsx([("S", rows)], shared))
        return text.split("\n")[1]

    def test_a_shared_string(self, parser) -> None:
        cell = '<c r="A1" t="s"><v>1</v></c>'
        assert self.value(parser, cell, ["<t>zero</t>", "<t>one</t>"]) == "| one |"

    def test_rich_text_is_joined_and_a_phonetic_reading_left_out(self, parser) -> None:
        item = "<r><t>東</t></r><r><t>京</t></r><rPh><t>トウキョウ</t></rPh>"
        cell = '<c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>9</v></c>'
        assert self.value(parser, cell, [item]) == "| 東京 |"

    def test_numbers_show_as_short_as_they_read(self, parser) -> None:
        cells = (
            '<c r="A1"><v>42</v></c><c r="B1"><v>3.1400000000000001</v></c>'
            '<c r="C1"><v>1E+20</v></c><c r="D1"><v>n/a</v></c>'
        )
        assert self.value(parser, cells) == "| 42 | 3.14 | 1e+20 | n/a |"

    def test_booleans_errors_and_formula_results(self, parser) -> None:
        cells = (
            '<c r="A1" t="b"><v>1</v></c><c r="B1" t="b"><v>0</v></c>'
            '<c r="C1" t="e"><v>#N/A</v></c>'
            '<c r="D1" t="str"><f>A1&amp;"x"</f><v>TRUEx</v></c>'
        )
        assert self.value(parser, cells) == "| TRUE | FALSE | #N/A | TRUEx |"

    def test_an_inline_string_with_no_text_is_empty(self, parser) -> None:
        cells = (
            '<c r="A1" t="inlineStr"/><c r="B1" t="s"><v>x</v></c>'
            '<c r="C1"><v>1</v></c>'
        )
        assert self.value(parser, cells, []) == "| 1 |"


class TestAmplification:
    """Verify a workbook that shows far more text than it holds fails.

    One test file of Apache POI shares one string of 1 MB among the 8,000
    cells of a sheet. Read as it shows, it took 2.9 GB before the
    interpreter stopped it.
    """

    def test_a_shared_string_shown_past_the_budget_fails(
        self, parser, monkeypatch
    ) -> None:
        monkeypatch.setattr(xlsx_module, "MAX_PART_BYTES", 1024 * 1024)
        rows = "".join(
            f'<row r="{n}"><c r="A{n}" t="s"><v>0</v></c></row>' for n in range(1, 40)
        )
        data = xlsx([("S", rows)], ["<t>" + "x" * 30_000 + "</t>"])
        with pytest.raises(ParseError, match="more text than one part may hold"):
            parser.parse_bytes(BOOK, data)

    def test_a_long_head_above_many_blocks_fails(self, parser, monkeypatch) -> None:
        """Each block repeats the head, so 40 blocks hold it 40 times."""
        monkeypatch.setattr(_ooxml, "MAX_TEXT_CHARS", 100_000)
        parser.limit = 1_000
        rows = "".join(
            f'<row r="{n}"><c r="A{n}" t="s"><v>{0 if n == 1 else 1}</v></c></row>'
            for n in range(1, 42)
        )
        shared = ["<t>" + "h" * 5_000 + "</t>", "<t>" + "r" * 900 + "</t>"]
        with pytest.raises(ParseError, match="more than 100000 characters"):
            parser.parse_bytes(BOOK, xlsx([("S", rows)], shared))


class TestSheetsOnOnePart:
    """40 KB with 5,000 sheets on one part took 36 s, and then failed."""

    def test_the_part_is_read_once(self, parser, monkeypatch) -> None:
        read: list[str] = []
        inner = _ooxml.read_part
        monkeypatch.setattr(
            _ooxml,
            "read_part",
            lambda package, name: read.append(name) or inner(package, name),
        )
        book = xlsx([("A", row(1, "a")), ("B", row(1, "b")), ("C", row(1, "c"))])
        shared = linked(book, "sheet2.xml", to="sheet1.xml")
        assert texts(parser, shared) == ["A\n| a |\n", "C\n| c |\n"]
        assert len(read) == len(set(read))


class TestReferencesNoSheetHolds:
    """Verify a false reference costs no more than a true one."""

    @pytest.mark.parametrize("column", ["XFE", "AAAAAAAA", "A" * 10_000])
    def test_a_column_past_the_last_one_of_excel_fails(self, parser, column) -> None:
        """A line has a cell for each column up to the last one in use."""
        rows = f'<row r="1"><c r="A1"><v>1</v></c><c r="{column}1"><v>2</v></c></row>'
        with pytest.raises(ParseError, match=f"column {column[:8]}, past XFD"):
            parser.parse_bytes(BOOK, xlsx([("S", rows)]))

    def test_the_last_column_of_excel_is_read(self, parser) -> None:
        rows = '<row r="1"><c r="XFC1"><v>1</v></c><c r="XFD1"><v>2</v></c></row>'
        (chunk,) = parser.parse_bytes(BOOK, xlsx([("S", rows)]))
        assert chunk.place == CellRange("S", "XFC1:XFD1")

    def test_wide_rows_with_few_values_fail_before_they_are_written(
        self, parser, monkeypatch
    ) -> None:
        """Two values in a row of 16,384 columns write 49,000 characters."""
        monkeypatch.setattr(_ooxml, "MAX_TEXT_CHARS", 1_000_000)
        monkeypatch.setattr(xlsx_module, "row_line", None)
        rows = "".join(
            f'<row r="{n}"><c r="A{n}"><v>1</v></c><c r="XFD{n}"><v>1</v></c></row>'
            for n in range(1, 30)
        )
        with pytest.raises(ParseError, match="more than 1000000 characters"):
            parser.parse_bytes(BOOK, xlsx([("S", rows)]))

    @pytest.mark.parametrize("number", ["²", "9" * 5_000, "-3", "x"])
    def test_a_row_number_that_is_none_follows_the_row_before(
        self, parser, number: str
    ) -> None:
        cell = "<c><v>1</v></c>"
        rows = f'<row r="4">{cell}</row><row r="{number}">{cell}</row>'
        (chunk,) = parser.parse_bytes(BOOK, xlsx([("S", rows)]))
        assert chunk.place == CellRange("S", "A4:A5")

    @pytest.mark.parametrize("index", ["²", "9" * 5_000])
    def test_a_shared_string_with_no_such_number_is_empty(self, parser, index) -> None:
        rows = f'<row r="1"><c><v>1</v></c><c t="s"><v>{index}</v></c></row>'
        assert texts(parser, xlsx([("S", rows)], ["<t>zero</t>"])) == ["S\n| 1 |\n"]


class TestFiles:
    """Verify an empty workbook gives nothing, and a broken one fails."""

    def test_no_sheets_give_nothing(self, parser) -> None:
        assert parser.parse_bytes(BOOK, xlsx([])) == []

    def test_a_package_without_its_workbook_gives_nothing(self, parser) -> None:
        data = package({"_rels/.rels": main_rels("xl/workbook.xml")})
        assert parser.parse_bytes(BOOK, data) == []

    def test_a_workbook_with_no_list_of_sheets_gives_nothing(self, parser) -> None:
        data = package(
            {
                "_rels/.rels": main_rels("xl/workbook.xml"),
                "xl/workbook.xml": "<workbook/>",
            }
        )
        assert parser.parse_bytes(BOOK, data) == []

    def test_a_file_that_is_not_a_workbook_fails(self, parser) -> None:
        with pytest.raises(ParseError):
            parser.parse_bytes(BOOK, b"plain text")

"""Test that the names of rows come out of a table as each parser writes it.

Each table is longer than one chunk, so its parser divides it. Every row gives its
name, once in all the chunks, and no other cell gives one.
"""

import itertools
import json
import time
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters.parser.asciidoc import AsciiDocParser
from ish.adapters.parser.pdf import _convert
from ish.domain.chunk import Chunk
from ish.domain.rows import row_names
from ish.settings import Settings
from tests.unit.adapters.parser.ooxml_files import (
    docx,
    pptx,
    row,
    slide_table,
    table,
    xlsx,
)
from tests.unit.adapters.parser.pdf.docling_files import Document
from tests.unit.adapters.parser.pdf.pdf_files import pdf

HEAD = ("NAME", "ACCESS", "TEXT")
ROWS = [
    (f"{part}_{value}_{number}", "READ_ONLY", f"The value of number {number}")
    for part, value, number in itertools.product(
        ("PUMP", "VALVE", "TANK"), ("SPEED", "FLOW"), range(40)
    )
]
ADOC = '[cols="1,1,3", options="header"]\n|===\n|NAME |ACCESS |TEXT\n\n'


def cell_a_line(cells: Sequence[str]) -> str:
    return "".join(f"|{cell}\n" for cell in cells)


def tagged(cells: Sequence[str]) -> str:
    return f"// tag::{cells[0]}[]\n{cell_a_line(cells)}// end::{cells[0]}[]\n"


def row_a_line(cells: Sequence[str]) -> str:
    return "| " + " | ".join(cells) + " |\n"


def write(tree: Path, files: dict[str, str | bytes]) -> list[Chunk]:
    """Write *files*, and return the chunks of the first one."""
    for name, content in files.items():
        data = content.encode() if isinstance(content, str) else content
        (tree / name).write_bytes(data)
    settings = Settings(git=False, pdf_parser="docling")
    first = tree / next(iter(files))
    return [
        c for c in bootstrap.build_scan(settings, tree).run(tree) if c.path == first
    ]


def asciidoc(rows: Callable[[Sequence[str]], str], gap: str = "") -> str:
    return f"= Settings\n\nThe text.\n\n{ADOC}{gap.join(map(rows, ROWS))}|===\n"


def includes() -> str:
    lines = "".join(f"include::rows.adoc[tag={cells[0]}]\n" for cells in ROWS)
    return f"= Settings\n\nThe text.\n\n{ADOC}{lines}|===\n"


def markdown() -> str:
    head = f"{row_a_line(HEAD)}| --- | --- | --- |\n"
    return f"# Settings\n\nThe text.\n\n{head}{''.join(map(row_a_line, ROWS))}"


ROWS_FILE = "".join(map(tagged, ROWS))


@pytest.mark.parametrize(
    "files",
    [
        {"a.adoc": asciidoc(cell_a_line)},
        {"a.adoc": asciidoc(cell_a_line, "\n")},
        {"a.adoc": asciidoc(tagged)},
        {"a.adoc": asciidoc(row_a_line).replace(" |\n", "\n")},
        {"a.adoc": includes(), "rows.adoc": ROWS_FILE},
        {"rows.adoc": f"{ROWS_FILE}\nin its own unit.\n"},
        {"a.md": markdown()},
        {"a.docx": docx(table(HEAD, *ROWS))},
        {
            "a.xlsx": xlsx(
                [("S", "".join(row(n, *r) for n, r in enumerate([HEAD, *ROWS], 1)))]
            )
        },
        {"a.pptx": pptx([slide_table(HEAD, *ROWS)])},
    ],
    ids=[
        "asciidoc a cell a line",
        "asciidoc with gaps",
        "asciidoc with tags",
        "asciidoc a row a line",
        "asciidoc with an include for each row",
        "asciidoc rows for others to include",
        "markdown",
        "word",
        "excel",
        "powerpoint",
    ],
)
def test_each_row_gives_its_name_once(
    tmp_path: Path, files: dict[str, str | bytes]
) -> None:
    chunks = write(tmp_path, files)
    assert len(chunks) > 1
    found = [name for names in row_names(chunks) for name in names]
    assert found == [cells[0] for cells in ROWS]


def test_a_table_of_a_pdf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    document = Document()
    document.heading("3 Settings", 1)
    document.table([list(HEAD), *map(list, ROWS)])
    raw = json.dumps({"outline": [], "document": document.data}).encode()
    monkeypatch.setattr(_convert, "read", lambda mode, data, limits: raw)
    chunks = write(tmp_path, {"a.pdf": pdf([["x"]])})
    assert len(chunks) > 2
    found = [name for names in row_names(chunks) for name in names]
    assert found == [cells[0] for cells in ROWS]


def test_a_large_include_with_its_rows(tmp_path: Path) -> None:
    """The parser gives an include of more than a sentence a chunk of its own."""
    few = ROWS[:60]
    rows = "".join(map(tagged, few))
    text = f"The text.\n\n{ADOC}include::rows.adoc[]\n|===\n"
    chunks = write(tmp_path, {"a.adoc": text, "rows.adoc": rows})
    assert "table" in {chunk.kind for chunk in chunks}
    found = [name for names in row_names(chunks) for name in names]
    assert found == [cells[0] for cells in few]


@pytest.mark.parametrize("count", [1, 2, 3])
@pytest.mark.parametrize("gap", ["", "\n"])
def test_an_include_below_one_that_the_cap_cuts(
    tmp_path: Path, gap: str, count: int
) -> None:
    """The cap cuts the first part inside its table, and the next part is another."""
    parts = [
        f"Part {number}.\n\n{ADOC.replace('NAME |ACCESS |', 'NAME\n|ACCESS\n|')}"
        + "".join(cell_a_line((f"VALVE_{number}_{at}", "x", "x")) for at in range(30))
        + "|===\n\n"
        for number in range(count)
    ]
    chunks = write(
        tmp_path,
        {
            "a.adoc": f"The text.\n\ninclude::a.txt[]\n{gap}include::b.txt[]\n",
            "a.txt": asciidoc(cell_a_line).partition("text.\n\n")[2],
            "b.txt": "".join(parts),
        },
    )
    assert [chunk.kind for chunk in chunks[-2:]] == ["table", "table"]
    assert not chunks[-2].text.endswith("\n")
    assert row_names(chunks)[-1] == [
        f"VALVE_{number}_{at}" for number in range(count) for at in range(30)
    ]


def found_in(chunks: Sequence[Chunk]) -> list[list[str]]:
    """Return the names of each piece, and check that it holds its own rows alone."""
    each = row_names(chunks)
    lines = chunks[0].path.read_text().split("\n")
    for chunk, names in zip(chunks, each, strict=True):
        own = lines[chunk.start_line - 1 : chunk.end_line]
        cells = (line.partition("|")[2].partition("|")[0] for line in own)
        assert set(names) <= {cell.strip() for cell in cells}
    return each


class TestACellOverRows:
    """``.4+|NAME`` names the first of four rows, one for each value of a setting.

    Asciidoctor gives the first cells that each test names here.
    """

    VALUES = ("|0\n|Off\n", "|1\n|Slow\n", "|2\n|Fast\n", "|3\n|FULL_SPEED\n")
    ONE_LINE = "|0 |Off\n|1 |Slow\n|2 |Fast\n|3 |FULL_SPEED\n"

    @pytest.mark.parametrize(
        "specifier", [".4+", ".4+^", ".4+^.", ".4+.^", ".4+^.>m", ".4+a"]
    )
    def test_each_name_over_four_rows(self, tmp_path: Path, specifier: str) -> None:
        for number, values in enumerate(("".join(self.VALUES), self.ONE_LINE)):
            rows = "".join(f"{specifier}|PUMP_MODE_{at}\n{values}" for at in range(200))
            text = f"= Settings\n\nThe text.\n\n{ADOC}{rows}|===\n"
            chunks = write(tmp_path, {f"{number}.adoc": text})
            assert len(chunks) > 1
            found = [name for names in found_in(chunks) for name in names]
            assert found == [f"PUMP_MODE_{at}" for at in range(200)]

    @pytest.mark.parametrize(
        ("line", "text"),
        [
            (".^|PUMP_MAX", ".^|PUMP_MAX"),
            (".>s|PUMP_MAX", ".>s|PUMP_MAX"),
            (".2*|PUMP_MAX", ".2*|PUMP_MAX"),
            (".4*^.s|PUMP_MAX", ".4*^.s|PUMP_MAX"),
            # A block has these titles, and no pipe ends a specifier in them.
            (".3* pumps", "3* pumps"),
            (".4+ pumps | valves", "4+ pumps | valves"),
            (".^ up", "^ up"),
            (".Pumps | valves", "Pumps | valves"),
        ],
    )
    def test_a_line_that_starts_with_a_dot(
        self, tmp_path: Path, line: str, text: str
    ) -> None:
        """A specifier keeps its dot, and the title of a block has none."""
        (chunk,) = write(tmp_path, {"a.adoc": f"= Settings\n\nThe text.\n\n{line}\n"})
        assert chunk.text.splitlines()[-1] == text

    @pytest.mark.parametrize("start", [".", ".4+", ".4+^", ".4+^.", ".^"])
    @pytest.mark.parametrize("sign", ["4", "+", "*", "<", ".", "a", " "])
    def test_a_long_line_that_starts_with_a_dot(self, start: str, sign: str) -> None:
        began = time.process_time()
        for stop in ("", "+", "x", "|", "."):
            line = f"{start}{sign * 100_000}{stop}\n"
            AsciiDocParser().parse(Path("a.adoc"), f"= Settings\n\n{line}")
        assert time.process_time() - began < 1

    def test_the_rows_below_one_such_name(self, tmp_path: Path) -> None:
        text = (
            f"{ADOC}.4+|PUMP_MODE\n{''.join(self.VALUES)}"
            f"{''.join(map(cell_a_line, ROWS))}|===\n"
        )
        chunks = write(tmp_path, {"a.adoc": text})
        found = [name for names in found_in(chunks) for name in names]
        assert found == ["PUMP_MODE", *(cells[0] for cells in ROWS)]


class TestAPieceThatRepeatsTheHead:
    """A later piece of a table repeats each line above the first blank line.

    The lines below that blank line go on with the cell that the last piece left
    open, so no line of the head is a row, and no row moves to another column.
    """

    NAMES = [f"PUMP_SPEED_{number}" for number in range(600)]

    def table(self, row: str, columns: str, gap: str = "") -> str:
        """Return a file with a row of the form *row* for each of ``NAMES``."""
        rows = "".join(map(row.format, self.NAMES))
        return (
            f'= Settings\n\nThe text.\n\n[cols="{columns}", options="header"]\n'
            f"|===\n|NAME |ACCESS |UNIT |TEXT\n{gap}{rows}|===\n"
        )

    def test_a_break_inside_a_cell_of_more_than_one_line(self, tmp_path: Path) -> None:
        row = "|{}\n|READ_ONLY\n|RPM_X\n|The speed,\nin its own unit,\nas read\n"
        chunks = write(tmp_path, {"a.adoc": self.table(row, "1,1,1,3", "\n")})
        assert any(
            chunk.text.split("\n\n")[1].startswith(("in its", "as read"))
            for chunk in chunks[1:]
        )
        found = [name for names in found_in(chunks) for name in names]
        assert found == self.NAMES

    @pytest.mark.parametrize("last", ["|READ_ONLY\n|RPM_X\n", "|READ_ONLY |RPM_X\n"])
    def test_a_blank_line_in_a_cell_of_a_middle_column(
        self, tmp_path: Path, last: str
    ) -> None:
        """The first blank line of the table is inside a row, so the head ends there."""
        row = "|{}\n|The speed,\nin its own unit.\n\nThe plant\nreads it.\n" + last
        chunks = write(tmp_path, {"a.adoc": self.table(row, "1,3a,1,1")})
        assert len(chunks) > 5
        found = [name for names in found_in(chunks) for name in names]
        assert found == self.NAMES

    @pytest.mark.parametrize("first", range(5))
    def test_a_break_inside_the_head(self, tmp_path: Path, first: int) -> None:
        """The next piece repeats the whole head, and then goes on inside it."""
        head = '[cols="1,1,3", options="header"]\n|===\n|NAME\n|ACCESS\n|TEXT\n\n'
        held = sum(map(len, head.splitlines(keepends=True)[: first + 1]))
        prose = "x" * (8000 - len("= S\n\n\n\n|===\n") - held) + "\n\n"
        body = "".join(map(cell_a_line, ROWS))
        chunks = write(tmp_path, {"a.adoc": f"= S\n\n{prose}{head}{body}|===\n"})
        assert "|===" in chunks[0].text
        assert "|TEXT\n\n|PUMP" not in chunks[0].text
        found = [name for names in found_in(chunks) for name in names]
        assert found == [cells[0] for cells in ROWS]

    def test_a_break_right_below_a_head_of_one_line(self, tmp_path: Path) -> None:
        """No attribute names the head. The blank line below it is in the next piece."""
        head = '[cols="1,1,3"]\n|===\n|NAME |ACCESS |TEXT\n'
        prose = "x" * (8000 - len(f"= S\n\n\n\n{head}|===\n")) + "\n\n"
        body = "".join(map(row_a_line, ROWS)).replace(" |\n", "\n")
        chunks = write(tmp_path, {"a.adoc": f"= S\n\n{prose}{head}\n{body}|===\n"})
        assert chunks[0].text.endswith("|NAME |ACCESS |TEXT\n|===\n")
        found = [name for names in found_in(chunks) for name in names]
        assert found == [cells[0] for cells in ROWS]

    def test_two_lines_of_attributes(self, tmp_path: Path) -> None:
        """A later piece repeats the last line of attributes alone."""
        text = self.table("|{}\n|READ_ONLY\n|RPM_X\n|The speed\n", "1,1,1,3", "\n")
        chunks = write(tmp_path, {"a.adoc": text.replace("|===", "[.wide]\n|===", 1)})
        assert len(chunks) > 3
        found = [name for names in found_in(chunks) for name in names]
        assert found == self.NAMES


def test_two_tables_with_a_blank_line_between_them(tmp_path: Path) -> None:
    """The second table has no attributes, and a piece starts with it."""
    first = "".join(
        f"|PUMP_SPEED_{at} |u8.0 |The speed of pump {at}, as the plant reads it\n"
        for at in range(120)
    )
    second = "".join(
        f"|VALVE_FLOW_{at} |The flow of valve {at}, as the plant reads it\n"
        for at in range(30)
    )
    text = (
        f'= Settings\n\nThe text.\n\n[cols="1,1,3"]\n|===\n|NAME |UNIT |TEXT\n\n'
        f"{first}|===\n\n|===\n|NAME |TEXT\n\n{second}|===\n"
    )
    chunks = write(tmp_path, {"a.adoc": text})
    assert chunks[-1].text.startswith("|===\n|NAME |TEXT\n")
    found = [name for names in found_in(chunks) for name in names]
    assert found == [
        *(f"PUMP_SPEED_{at}" for at in range(120)),
        *(f"VALVE_FLOW_{at}" for at in range(30)),
    ]

"""Test which names the rows of a table define, and that nothing else is one."""

import time
from collections.abc import Sequence
from pathlib import Path

import pytest

from ish.domain import rows
from ish.domain.chunk import Chunk
from ish.domain.rows import row_names

HEAD = '[cols="1,1,3", options="header"]\n|===\n|Name |Format |Description\n\n'


def pieces(
    *texts: str, language: str = "asciidoc", kind: str = "section"
) -> list[Chunk]:
    """Return *texts* as the pieces of one definition, each on the next lines."""
    made, line = [], 1
    for text in texts:
        count = max(1, text.count("\n"))
        path = Path("manual.adoc")
        made.append(Chunk(path, text, kind, language, "Pumps", line, line + count - 1))
        line += count
    return made


def names(*texts: str, **options) -> list[str]:
    """Return the names in the last of the pieces *texts*."""
    return row_names(pieces(*texts, **options))[-1]


def table(body: str, attributes: str = '[cols="1,1,3"]\n') -> str:
    return f"{attributes}|===\n{body}|===\n"


class TestAsciiDocRows:
    @pytest.mark.parametrize(
        "body",
        [
            "|PUMP_MAX\n|u8.0\n|The speed\n|VALVE_MIN\n|u8.0\n|The flow\n",
            "|PUMP_MAX\n|u8.0\n|The speed\n\n|VALVE_MIN\n|u8.0\n|The flow\n",
            "|PUMP_MAX |u8.0 |The speed\n|VALVE_MIN |u8.0 |The flow\n",
            "| PUMP_MAX | u8.0 | The speed\n| VALVE_MIN | u8.0 | The flow\n",
            "|PUMP_MAX |u8.0\n|The speed\n\n|VALVE_MIN |u8.0\n|The flow\n",
            "|`PUMP_MAX`|u8.0|The speed\n|+VALVE_MIN+|u8.0|The flow\n",
            "|``PUMP_MAX``|u8.0|The speed\n|*VALVE_MIN*|u8.0|The flow\n",
            "m|PUMP_MAX\n|u8.0\na|The speed\nm|VALVE_MIN\n|u8.0\n^.>s|The flow\n",
            "|[[pump]]PUMP_MAX\n|u8.0\n|The speed\n|[[v]]`VALVE_MIN`\n|u8.0\n|A flow\n",
            "|PUMP_MAX\n|u8.0\n|The speed \\| flow\n|VALVE_MIN\n|u8.0\n|The flow\n",
            "|PUMP_MAX\n|u8.0\na|The speed\n\nof it\n|VALVE_MIN\n|u8.0\n|The flow\n",
            "|PUMP_MAX\n\n|u8.0\n\n|The speed\n\n|VALVE_MIN\n\n|u8.0\n\n|The flow\n",
            "|PUMP_MAX\n2+|The speed\n|VALVE_MIN\n|u8.0\n|The flow\n",
            "3+|All pumps\n|PUMP_MAX\n|u8.0\n|The speed\n|VALVE_MIN\n2*|A flow\n",
            "// tag::a[]\n|PUMP_MAX\n// a note\n|u8.0\n|The speed\n// end::a[]\n"
            "ifdef::flow[]\n|VALVE_MIN\n|u8.0\n|The flow\nendif::[]\n",
        ],
    )
    def test_the_first_cell_of_each_row(self, body: str) -> None:
        assert names(table(body)) == ["PUMP_MAX", "VALVE_MIN"]

    @pytest.mark.parametrize(
        "attributes",
        [
            '[cols="1,1,3"]\n',
            "[cols=3]\n",
            "[cols=3*]\n",
            '[cols="2*,3a"]\n',
            '[cols="1;1;3"]\n',
            '[cols="<.^1m,^1, >.>30%a"]\n',
            '[cols="1,1,3"]\nThe speeds\n',
            '[cols="1,1,3"]\n[.wide]\n',
            '[width="80%",cols="1,1,3",frame=none]\n',
            '[format="psv", cols="1,1,3"]\n',
            "[format= psv,cols=3]\n",
        ],
    )
    def test_the_attributes_count_the_columns(self, attributes: str) -> None:
        body = "|PUMP_MAX\n|READ_ONLY\n|The speed\n|VALVE_MIN\n|READ_ONLY\n|A flow\n"
        assert names(table(body, attributes)) == ["PUMP_MAX", "VALVE_MIN"]

    def test_the_first_line_counts_the_columns_that_nothing_names(self) -> None:
        body = "|PUMP_MAX |READ_ONLY\n|VALVE_MIN\n|READ_ONLY\n"
        assert names(table(body, "")) == ["PUMP_MAX", "VALVE_MIN"]
        assert names(table("|PUMP_MAX\n|VALVE_MIN\n", "")) == ["PUMP_MAX", "VALVE_MIN"]

    @pytest.mark.parametrize("attributes", ["[cols={wide}]\n", "[{format}]\n"])
    @pytest.mark.parametrize("gap", ["\n", "// end::a[]\n// tag::b[]\n"])
    def test_a_gap_starts_a_row_when_nobody_can_count(self, attributes, gap) -> None:
        body = f"|PUMP_MAX\n|READ_ONLY\n|The speed\n{gap}|VALVE_MIN\n|READ_ONLY\n"
        assert names(table(body, attributes)) == ["PUMP_MAX", "VALVE_MIN"]

    def test_a_comment_says_more_than_a_blank_line(self) -> None:
        body = (
            "// tag::a[]\n|PUMP_MAX\n\n|READ_ONLY\n// tag::b[]\n|VALVE_MIN\n\n|RW_X\n"
        )
        assert names(table(body, "[cols={wide}]\n")) == ["PUMP_MAX", "VALVE_MIN"]

    def test_the_rows_of_a_file_that_others_include(self) -> None:
        text = (
            "// tag::a[]\n|PUMP_MAX\n|READ_ONLY\n// end::a[]\n// tag::b[]\n|FLOW_MIN\n"
        )
        assert names(text, kind="document") == ["PUMP_MAX", "FLOW_MIN"]
        assert names("|PUMP_MAX |RW_X\n|FLOW_MIN |RW_X\n") == ["PUMP_MAX", "FLOW_MIN"]

    @pytest.mark.parametrize("end", ["== Tanks\n", "----\n----\n", ""])
    def test_rows_with_no_table_end_at_the_next_block(self, end: str) -> None:
        text = f"|PUMP_MAX\n|READ_ONLY\n{end}{table('|FLOW_MIN\n|A_B\n|x\n')}"
        assert names(text) == ["PUMP_MAX", "FLOW_MIN"]

    @pytest.mark.parametrize(
        "rows",
        [
            "|PUMP_MAX\n|READ_ONLY\n|x\n|FLOW_MIN\n|READ_ONLY\n|x\n",
            "|PUMP_MAX\n|READ_ONLY\n|x\n\n|FLOW_MIN\n|READ_ONLY\n|x\n",
            "|PUMP_MAX\n|READ_ONLY\n|x\n// tag::b[]\n|FLOW_MIN\n|READ_ONLY\n|x\n",
        ],
    )
    def test_a_table_that_lost_its_attributes(self, rows: str) -> None:
        """The chunk of a table that a file includes starts below its attributes."""
        head = "|===\n|Name\n|Access\n|Text\n\n"
        expected = ["PUMP_MAX", "FLOW_MIN"]
        assert names(f"{head}{rows}|===\n", kind="table") == expected
        # A piece can hold the head alone, and the next one the rows.
        apart = row_names(pieces(f"{head}|===\n", f"|===\n{rows}|===\n", kind="table"))
        assert apart == [[], expected]

    def test_a_table_with_nothing_to_count_gives_its_first_row(self) -> None:
        text = "|===\n|PUMP_MAX\n|READ_ONLY\n|x\n|FLOW_MIN\n|READ_ONLY\n|x\n|===\n"
        assert names(text, kind="table") == ["PUMP_MAX"]

    def test_a_cell_over_rows_names_the_first_of_them(self) -> None:
        body = ".2+|PUMP_MAX\n|FAST_A\n|x\n|FAST_B\n|x\n|VALVE_MIN\n|u8.0\n|x\n"
        assert names(table(body)) == ["PUMP_MAX", "VALVE_MIN"]
        body = ".3+|PUMP_MAX .3+|FAST_A .3+|x\n|VALVE_MIN\n|u8.0\n|x\n"
        assert names(table(body)) == ["PUMP_MAX", "VALVE_MIN"]

    def test_a_cell_over_rows_in_a_later_column_hides_no_name(self) -> None:
        body = "|PUMP_MAX .2+|x\n|VALVE_MIN\n|FLOW_MIN |x\n"
        found = names(table(body, '[cols="1,1"]\n'))
        assert found == ["PUMP_MAX", "VALVE_MIN", "FLOW_MIN"]

    @pytest.mark.parametrize("line", ["----", ".....", "++++ ", "////", "```", "```c"])
    def test_a_block_with_no_markup_holds_no_row(self, line: str) -> None:
        shown, below = table("|PUMP_MAX |x |x\n"), table("|VALVE_MIN |x |x\n")
        text = f"{line}\n{shown}{line.rstrip(' c')}\n\n{below}"
        assert names(text) == ["VALVE_MIN"]

    @pytest.mark.parametrize(
        "line",
        ["---- text", "-----> see `x`", "....and so on", "//// Pumps ////", "++++ x"]
        + ["````", "`````"],
    )
    def test_a_line_of_text_that_starts_as_a_block_opens_none(self, line: str) -> None:
        text = f"{line}\n\n{table('|PUMP_MAX |x |x\n')}"
        assert names(text) == ["PUMP_MAX"]


class TestTheHeadIsNoRow:
    @pytest.mark.parametrize(
        ("attributes", "head"),
        [
            ('[cols="1,1,3", options="header"]\n', "|NAME |FORMAT |TEXT\n"),
            ('[%header,cols="1,1,3"]\n', "|NAME\n|FORMAT\n|TEXT\n\n"),
            ('[cols="1,1,3"]\n', "|NAME |FORMAT |TEXT\n\n"),
            ("", "|NAME |FORMAT |TEXT\n\n"),
            ("[%header,cols={wide}]\n", "|NAME\n|FORMAT\n|TEXT\n\n"),
        ],
    )
    def test_asciidoc(self, attributes: str, head: str) -> None:
        body = f"{head}|PUMP_MAX\n|u8.0\n|The speed\n"
        assert names(table(body, attributes)) == ["PUMP_MAX"]

    @pytest.mark.parametrize(
        "attributes",
        [
            "[%header]",
            "[%header%footer]",
            "[%footer%header]",
            "[.wide%header]",
            "[#pumps%header.wide]",
            '["%header",cols=2]',
            '[cols=2,options="header"]',
            '[cols=2, options = "footer, header"]',
            "[opts=header]",
            "[opts='header']",
            "[%header]\n[[pumps]]",
            '[options="header"]\n[cols="1,1"]',
        ],
    )
    def test_the_option_names_a_head(self, attributes: str) -> None:
        body = "|NAME |FORMAT\n|PUMP_MAX |A_B\n"
        assert names(table(body, f"{attributes}\n")) == ["PUMP_MAX"]

    @pytest.mark.parametrize(
        "attributes",
        [
            "[[packet-header-fields]]\n[cols=2]",
            "[[packet%header]]",
            "[#header-fields,cols=2]",
            "[.header]",
            "[.no-header,cols=2]",
            '[role="header"]',
            '[title="%header"]',
            "[header]",
            "[%header-row]",
            "[cols=2,%header]",
            '[myoptions="header"]',
            '[options="noheader"]',
            '[options="%header"]',
        ],
    )
    def test_the_word_header_elsewhere_names_no_head(self, attributes: str) -> None:
        """Asciidoctor reads each of these tables as one with no head."""
        body = "|PUMP_MAX |A_B\n|VALVE_MIN |A_B\n"
        assert names(table(body, f"{attributes}\n")) == ["PUMP_MAX", "VALVE_MIN"]

    @pytest.mark.parametrize(
        ("attributes", "head"),
        [
            ("[%noheader]", False),
            ('[opts="noheader"]', False),
            ("[%header%noheader]", True),
            ("[.noheader]", True),
            ("[[noheader]]", True),
        ],
    )
    def test_a_table_can_say_that_it_has_none(self, attributes, head) -> None:
        text = table("|PUMP_MAX |x\n\n|VALVE_MIN |x\n", f"{attributes}\n")
        assert names(text) == ["PUMP_MAX", "VALVE_MIN"][head:]

    @pytest.mark.parametrize("language", ["markdown", "pdf", "docx", "xlsx"])
    def test_one_row_a_line(self, language: str) -> None:
        rule = "| --- | --- |\n" if language in ("markdown", "pdf") else ""
        text = (
            f"Pumps\n| NAME | FORMAT |\n{rule}| PUMP_MAX | A_B |\n| FLOW_MIN | A_B |\n"
        )
        assert names(text, language=language) == ["PUMP_MAX", "FLOW_MIN"]


class TestLines:
    """Markdown, and the tables that Office files and a PDF become."""

    @pytest.mark.parametrize(
        "row",
        [
            "| PUMP_MAX | u8.0 |",
            "|PUMP_MAX|u8.0|",
            "| `PUMP_MAX` | u8.0 |",
            "| **PUMP_MAX** | u8.0 |",
            "| PUMP\\_MAX | u8.0 |",
            "  | PUMP_MAX | u8.0 |",
            "PUMP_MAX | u8.0",
        ],
    )
    def test_a_name_in_its_marks(self, row: str) -> None:
        text = f"# Pumps\n\n| Name | Format |\n|:---|---:|\n{row}\n\nThe end.\n"
        assert names(text, language="markdown", kind="section") == ["PUMP_MAX"]

    def test_a_line_with_no_rule_above_it_is_no_row(self) -> None:
        text = "Use A_B | C_D here.\nPUMP_MAX | u8.0\n\n| A_B | x |\nand\n| C_D | x |\n"
        assert names(text, language="markdown", kind="section") == []

    def test_a_block_of_code_holds_no_row(self) -> None:
        shown = "| Name | x |\n|---|---|\n| PUMP_MAX | x |\n"
        text = f"```\n{shown}```\n\n{shown.replace('PUMP', 'FLOW')}"
        assert names(text, language="markdown", kind="section") == ["FLOW_MAX"]
        text = f"----\n{table('|PUMP_MAX')}----\n{table('|FLOW_MAX |x |x')}"
        assert names(text, kind="section") == ["FLOW_MAX"]


class TestAPieceHasTheNamesOfItsOwnLines:
    """A long table divides anywhere, also inside a row."""

    def test_a_break_inside_a_row(self) -> None:
        first = f"{HEAD}|PUMP_MAX\n|READ_ONLY\n|===\n"
        second = f"{HEAD}|The speed\n|VALVE_MIN\n|READ_ONLY\n|===\n"
        third = f"{HEAD}|The flow\n|TANK_MIN\n|READ_ONLY\n|A level\n|===\n"
        assert row_names(pieces(first, second, third)) == [
            ["PUMP_MAX"],
            ["VALVE_MIN"],
            ["TANK_MIN"],
        ]

    def test_a_head_that_the_piece_does_not_repeat(self) -> None:
        head = '[%header,cols="2*"]\n|===\n'
        first = f"{head}|NAME\n|TEXT\n|PUMP_MAX\n|===\n"
        assert names(first, f"{head}|A speed\n|FLOW_MIN\n|x\n|===\n") == ["FLOW_MIN"]
        # The attributes go with a head that is too long to repeat.
        assert names(first, "|===\n|A_SPEED\n|FLOW_MIN\n|x\n|===\n") == ["FLOW_MIN"]

    @pytest.mark.parametrize("attributes", ["[cols=2]\n", ""])
    def test_a_break_right_below_a_head_of_one_line(self, attributes: str) -> None:
        """The blank line that makes the line a head is in the next piece."""
        head = f"{attributes}|===\n|NAME |TEXT\n"
        rows = "|PUMP_MAX |A_B\n|FLOW_MIN |A_B\n"
        first, second = f"{head}|===\n", f"{head}\n\n{rows}|===\n"
        expected = [[], ["PUMP_MAX", "FLOW_MIN"]]
        assert row_names(pieces(first, second)) == expected
        # With no blank line, the first line is a row, and no piece repeats it.
        second = f"{attributes}|===\n{rows}|===\n"
        assert row_names(pieces(first, second)) == [["NAME"], expected[1]]
        assert row_names(pieces(first)) == [["NAME"]]
        # A chunk of another place says nothing about this table.
        one, other = pieces(first), pieces(f"{head}\n\n{rows}|===\n", kind="page")
        assert row_names([*one, *other]) == [["NAME"], expected[1]]

    def test_lines_that_only_look_like_the_head(self) -> None:
        """A piece that starts with other lines repeats no head."""
        first = "[cols=2]\n|===\n|PUMP_MAX\n|x\n\n|FLOW_MIN\n|x\n|===\n"
        second = "[cols=2]\n|===\n|PUMP_MAX\n|x\n|TANK_MIN\n|x\n\n|V_MIN\n|x\n|===\n"
        assert names(first, second) == ["PUMP_MAX", "TANK_MIN", "V_MIN"]
        # The same rows can stand in two pieces of a table with no head.
        same = "[cols=2]\n|===\n|PUMP_MAX\n|x\n|FLOW_MIN\n|x\n|===\n"
        assert names(same, same) == ["PUMP_MAX", "FLOW_MIN"]
        more = same.replace("|===\n|P", "|===\n|PUMP_MAX\n|x\n|FLOW_MIN\n|x\n\n|P")
        assert names(same, more) == ["PUMP_MAX", "FLOW_MIN"]

    def test_rows_that_come_again_are_no_head(self) -> None:
        """Rows of a table with no head can repeat the rows that it starts with."""
        first = "[cols=2]\n|===\n|PUMP_MAX\n|x\n|===\n"
        head = "[cols=2]\n|===\n|PUMP_MAX\n|x\n"
        # A row stands right below the blank line, so the lines above are no head.
        second = f"{head}\n|FLOW_MIN\n|x\n|===\n"
        assert names(first, second) == ["PUMP_MAX", "FLOW_MIN"]
        # The lines below the blank line are not the rest of those above it.
        second = f"{head}|FLOW_MIN\n|x\n\n|TANK_MIN\n|x\n\n|V_MIN\n|x\n|===\n"
        assert names(first, second) == ["PUMP_MAX", "FLOW_MIN", "TANK_MIN", "V_MIN"]

    def test_a_table_that_starts_with_a_blank_line_has_no_head(self) -> None:
        """No line stands above that blank line, so a later piece repeats none."""
        head = "[cols={wide}]\n|===\n\n"
        first = f"{head}|PUMP_MAX\n|READ_ONLY\n|===\n"
        assert names(first, f"{head}|FLOW_MIN\n|READ_ONLY\n|===\n") == ["FLOW_MIN"]

    def test_a_piece_that_goes_on_below_a_gap(self) -> None:
        """Nobody can count the columns, so the gap that ends the last piece counts."""
        head = "[%header,cols={wide}]\n|===\n|NAME\n|FORMAT\n\n"
        first = f"{head}|PUMP_MAX\n|READ_ONLY\n\n|===\n"
        assert names(first, f"{head}|FLOW_MIN\n|READ_ONLY\n|===\n") == ["FLOW_MIN"]
        first = f"{head}|PUMP_MAX\n|===\n"
        assert names(first, f"{head}|READ_ONLY\n\n|FLOW_MIN\n|===\n") == ["FLOW_MIN"]

    def test_a_break_where_nobody_can_count(self) -> None:
        head = "[cols={wide}]\n|===\n"
        first = f"{head}// tag::a[]\n|PUMP_MAX\n|===\n"
        second = f"{head}|READ_ONLY\n// tag::b[]\n|FLOW_MIN\n\n|READ_ONLY\n|===\n"
        assert names(first, second) == ["FLOW_MIN"]
        assert names(
            "// tag::a[]\n|PUMP_MAX\n", "|READ_ONLY\n// tag::b[]\n|F_MIN\n"
        ) == ["F_MIN"]

    def test_a_cut_ends_each_cell_over_rows(self) -> None:
        """No line says how many rows the cut hides."""
        first = "[cols=2]\n|===\n.4+|PUMP_MAX |x\n|A_B"
        below = [f"FLOW_{at}" for at in range(5)]
        second = "[cols=2]\n|===\n" + "".join(f"|{name} |A_B\n" for name in below)
        assert row_names(pieces(first, second)) == [["PUMP_MAX"], below]

    def test_rows_with_no_delimiter_above_a_table(self) -> None:
        first, second = "|PUMP_MAX |x\n", "|===\n|NAME |x\n\n|FLOW_MIN |x\n|===\n"
        assert row_names(pieces(first, second)) == [["PUMP_MAX"], ["FLOW_MIN"]]

    def test_rows_with_no_delimiter_have_no_head(self) -> None:
        """A file holds them for a table that has its head elsewhere."""
        text = "// tag::pumps[]\n|PUMP_MAX |x\n\n|FLOW_MIN |x\n"
        assert names(text) == ["PUMP_MAX", "FLOW_MIN"]

    def test_a_table_that_another_cut_leaves_open(self) -> None:
        first = '[cols="2*"]\n|===\n|PUMP_MAX\n'
        assert names(first, "|READ_ONLY\n|FLOW_MIN\n|x\n|===\n") == ["FLOW_MIN"]

    def test_the_last_cell_of_a_text_that_is_cut_is_no_name(self) -> None:
        """An include past the cap ends in the middle of a word."""
        first = f"{HEAD}|PUMP_MAX\n|u8.0\n|The speed\n|VALVE_MI"
        second = f"{HEAD}|FLOW_MIN\n|u8.0\n|The flow\n|===\n"
        assert row_names(pieces(first, second)) == [["PUMP_MAX"], ["FLOW_MIN"]]

    def test_a_table_beside_another_is_its_own(self) -> None:
        first = table("|PUMP_MAX\n|x\n|x\n")
        assert names(first, table("|FLOW_MIN\n|A_B\n", '[cols="2*"]\n')) == ["FLOW_MIN"]
        text = table("|FLOW_MIN\n|A_B\n|x\n")
        assert names(first, f"Then:\n\n{text}") == ["FLOW_MIN"]

    @pytest.mark.parametrize("between", ["\n", "// a note\n", "\n[[pumps]]\n", "+\n"])
    def test_a_line_below_a_table_ends_it(self, between: str) -> None:
        """A piece can start with a table that has no attributes of its own."""
        first = f"{table('|PUMP_MAX\n|x\n|x\n')}{between}"
        second = table("|NAME |TEXT\n\n|FLOW_MIN |A_B\n|TANK_MIN |A_B\n", "")
        assert names(first, second) == ["FLOW_MIN", "TANK_MIN"]

    def test_a_break_between_the_attributes_and_their_table(self) -> None:
        first = table("|PUMP_MAX\n|x\n|x\n") + '\n[cols="2*"]\n'
        second = "|===\n|FLOW_MIN\n|A_B\n|TANK_MIN\n|A_B\n|===\n"
        assert names(first, second) == ["FLOW_MIN", "TANK_MIN"]

    def test_a_piece_of_markdown(self) -> None:
        first = "# Pumps\n\n| Name | x |\n|---|---|\n| PUMP_MAX | x |\n"
        second = "| VALVE_MIN | x |\n"
        found = row_names(pieces(first, second, language="markdown", kind="section"))
        assert found == [["PUMP_MAX"], ["VALVE_MIN"]]

    def test_a_piece_that_starts_in_a_block_of_code(self) -> None:
        shown = "| Name | x |\n|---|---|\n| PUMP_MAX | x |\n"
        second = f"{shown}```\n\n{shown.replace('PUMP', 'FLOW')}"
        first = "# Pumps\n\n```\nsome text\n"
        assert names(first, second, language="markdown", kind="section") == ["FLOW_MAX"]

    def test_a_chunk_of_another_place_starts_anew(self) -> None:
        first, second = pieces("| Name | x |\n", "| VALVE_MIN | x |\n", language="docx")
        apart = Chunk(first.path, second.text, "table", "docx", "Pumps", 90, 90)
        assert row_names([first, second]) == [[], ["VALVE_MIN"]]
        assert row_names([first, apart]) == [[], []]


class TestNothingElseIsAName:
    @pytest.mark.parametrize(
        "cell",
        [
            "The highest speed",
            "Speed",
            "speed",
            "PUMP_MAX and more",
            "PUMP_MAX, VALVE_MIN",
            "pump.speed_max",
            "0x1F00",
            "12",
            "u8.0",
            "3V",
            "____",
            "{PUMP_MAX}",
            "",
            "PUMP_MAX +\nis old",
        ],
    )
    def test_a_first_cell_that_is_no_identifier(self, cell: str) -> None:
        assert names(table(f"|{cell}\n|READ_ONLY\n|x\n")) == []
        line = cell.replace("\n", " ")
        text = f"| Name | x |\n|---|---|\n| {line} | READ_ONLY |\n"
        assert names(text, language="markdown") == []

    @pytest.mark.parametrize("kind", ["function", "class", "file", "struct"])
    def test_a_chunk_of_code(self, kind: str) -> None:
        text = "| Name | x |\n|---|---|\n| PUMP_MAX | x |\n"
        assert names(text, language="python", kind=kind) == []

    @pytest.mark.parametrize("attributes", ["[format=csv]\n", '[separator="!"]\n'])
    def test_a_table_that_a_pipe_does_not_divide(self, attributes: str) -> None:
        assert names(table("|READ_ONLY\n|PUMP_MAX\n|x\n", attributes)) == []

    @pytest.mark.parametrize(
        ("cell", "expected"),
        [
            ("_pump_max_", ["pump_max"]),
            ("*_PUMP_MAX_*", ["PUMP_MAX"]),
            ("_Reserved_", []),
            ("`_reserved_`", ["_reserved_"]),
            ("_pump", ["_pump"]),
            ("__init__", ["__init__"]),
        ],
    )
    def test_italic_marks_are_no_part_of_a_name(self, cell, expected) -> None:
        assert names(table(f"|{cell}\n|x\n|x\n")) == expected

    def test_a_script_other_than_latin_has_names_too(self) -> None:
        assert names(table("|MÅLE_RÅDE\n|x\n|x\n|НАСОС_МАКС\n|x\n|x\n")) == [
            "MÅLE_RÅDE",
            "НАСОС_МАКС",
        ]


class TestBounds:
    def test_a_long_name_is_left_out(self) -> None:
        long = "PUMP_" * 200_000
        body = f"|{long}\n|x\n|x\n|PUMP_MAX\n|x\n|x\n"
        assert names(table(body)) == []
        fits = "A_" * (rows.LONGEST_ROW_NAME // 2)
        assert names(table(f"|{fits}\n|x\n|x\n|{fits}A\n|x\n|x\n")) == [fits]
        text = f"| Name | x |\n|---|---|\n| {long} | x |\n| PUMP_MAX | x |\n"
        assert names(text, language="markdown") == []

    def test_a_chunk_has_a_bounded_count_of_names(self) -> None:
        body = "".join(f"|A_{at}\n" for at in range(100_000))
        assert len(names(table(body, "[cols=1]\n"))) == rows.MOST_ROW_NAMES
        lines = "".join(f"| A_{at} | x |\n" for at in range(100_000))
        text = f"| Name | x |\n|---|---|\n{lines}"
        assert len(names(text, language="markdown")) == rows.MOST_ROW_NAMES

    @pytest.mark.parametrize(
        ("language", "part"),
        [
            ("asciidoc", "[cols=2]\n|===\n9999*|A_B\n|===\n"),
            ("asciidoc", table("|A_B |x |x\n" * 1000)),
            ("asciidoc", table(" 0*|A_B" * 1000 + "\n")),
            ("asciidoc", "\n" * 8000),
            ("markdown", "|a|\n|---|\n" + "|A_B|\n" * 1000),
        ],
        ids=[
            "a repeated cell",
            "cells",
            "cells that stand zero times",
            "empty lines",
            "markdown",
        ],
    )
    def test_a_file_has_a_bounded_count_of_steps(
        self, language: str, part: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A file of 72 KB can include one part 3,000 times."""
        monkeypatch.setattr(rows, "MOST_ROW_STEPS", 50_000)
        last = "| a | b |\n|---|---|\n| LAST_ONE | x |\n"
        last = last if language == "markdown" else table("|LAST_ONE |x |x\n")
        assert row_names(pieces(part, last, language=language))[-1] == ["LAST_ONE"]
        found = row_names(pieces(*[part] * 1000, last, language=language))
        # Fifty of the shortest of these parts take each step.
        assert found[50:] == [[]] * 951

    @pytest.mark.parametrize(
        ("start", "sign"),
        [
            ("", "-"),
            ("", "."),
            ("", "+"),
            ("", "/"),
            ("", "`"),
            ("", "~"),
            ("", "="),
            ("", " "),
            ("", "> "),
            ("", "9"),
            ("", "\\"),
            ("----", "a"),
            ("|", "="),
            ("|===", " "),
            ("|", "_"),
            ("|", "\\_"),
            ("|", "`*+"),
            ("|", "[["),
            ("|[[", "a"),
            ("|a", "\u0301\u0316"),
            ("[", "["),
            ("[", "a"),
            ("[", "%"),
            ("[%", "a"),
            ("[,", " "),
            ("[", ",opts="),
            ("[options", " "),
            ("[options=", " "),
            ('[options="', "a"),
            ("[", "cols"),
            ("[cols", " "),
            ("[cols=", " "),
            ("[cols=", "9"),
            ('[cols="', " "),
            ('[cols="', "9*,"),
            ("[separator", " "),
            ("[format", " "),
            ("[format=", " "),
        ],
    )
    def test_the_time_of_a_line_follows_its_length(self, start: str, sign: str) -> None:
        """Each sign that a pattern repeats, ended by each sign that stops one.

        A pattern that starts again at each sign takes more than ten seconds here.
        """
        began = time.process_time()
        for stop in ("", "`", "x", "|", "]", "=", '"', ",", "*"):
            line = f"{start}{sign * (100_000 // len(sign))}{stop}\n"
            for text in (f"{line}|===\n|A_B\n|===\n", f"[cols=1]\n|===\n{line}|===\n"):
                for language in ("asciidoc", "markdown"):
                    row_names(pieces(text, language=language))
        assert time.process_time() - began < 1

    @pytest.mark.parametrize(
        "texts",
        [
            [
                "[cols=1]\n|===\n"
                + "".join(f"0.{high}+|\n" for high in range(2, 9_999))
                + ".9999+|x\n|===\n"
            ]
            * 5,
            # Two places of each second row are free, and the rows between have none.
            [
                '[cols="9999*"]\n|===\n'
                + "".join(f".{at % 4_999 * 2 + 2}+|x\n" for at in range(9_999))
                + "|===\n",
                *['[cols="9999*"]\n|===\n' + ".9998+|x\n" * 20_000 + "|===\n"] * 4,
            ],
            ["[cols=1]\n|===\n9999*|" + "\u00c5" * 7_900 + "\n|===\n"] * 20,
            [
                *["[" + "a" * 7_990 + "\n"] * 500,
                *["|===\n|" + "x" * 7_900 + "\n|===\n"] * 500,
            ],
        ],
        ids=[
            "cells of no width",
            "cells that end in different rows",
            "a long cell that repeats",
            "attributes above many pieces",
        ],
    )
    def test_the_time_of_a_file_follows_its_length(self, texts: list[str]) -> None:
        """Each of these files holds much text that a cell, a row, or a piece reads."""
        chunks = pieces(*texts)
        began = time.process_time()
        assert not any(row_names(chunks))
        assert time.process_time() - began < 1

    def test_a_name_counts_once(self) -> None:
        body = "|PUMP_MAX\n|x\n|x\n|`PUMP_MAX`\n|x\n|x\n"
        assert names(table(body)) == ["PUMP_MAX"]

    @pytest.mark.parametrize(
        "body",
        [
            "9999*|A_B\n" * 20_000,
            ".9999+|A_B " * 20_000 + "\n",
            "9999.9999+|A_B\n" * 20_000,
            "|" * 200_000 + "\n",
            " " * 200_000 + "|A_B\n",
            "|" + "[[" * 100_000 + "\n",
            "|" + "\\" * 200_000 + "\n",
            "[" * 200_000 + "\n",
        ],
        ids=[
            "a repeated cell",
            "cells over rows in a line",
            "cells over rows and columns",
            "pipes",
            "spaces",
            "anchors",
            "backslashes",
            "brackets",
        ],
    )
    @pytest.mark.parametrize(
        "attributes",
        ['[cols="400*"]\n', "", "[" * 9000 + "\n"],
        ids=["columns", "none", "brackets above"],
    )
    def test_a_hostile_table_ends(self, body: str, attributes: str) -> None:
        """Each of these takes a moment, or the whole suite hangs here."""
        began = time.process_time()
        assert set(names(table(body, attributes))) <= {"A_B"}
        assert set(names(table(body, attributes), language="markdown")) <= {"A_B"}
        assert time.process_time() - began < 2


def test_each_chunk_gets_its_list() -> None:
    none: Sequence[Chunk] = []
    assert row_names(none) == []
    code = Chunk(Path("a.py"), "x | y", "function", "python", "f", 1, 1)
    assert row_names([code, *pieces(table("|A_B |x |x\n")), code]) == [[], ["A_B"], []]

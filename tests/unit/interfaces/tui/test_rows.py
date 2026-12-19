"""Test the lines of the result list of the picker, at the width they get."""

from pathlib import Path

import pytest
from textual.content import Content

from ish.domain.chunk import Chunk
from ish.domain.location import SlideRange
from ish.interfaces.tui.rows import (
    KIND_WIDTH,
    NERD_ICONS,
    SCORE_CELLS,
    Row,
    first_line,
    fit,
    group_heading,
    group_item,
    kind_overrides,
    kind_tag,
    lines_of,
    question_heading,
    result_line,
    score_bar,
    source_line,
    spread,
)

# The inner width of the result list in a terminal of 80 columns: two
# cells of border and one of scrollbar.
LIST_WIDTH = 77


def code(start: int = 69, end: int = 84) -> Chunk:
    return Chunk(Path("src/a.py"), "", "function", "python", "f", start, end)


class TestTheTextTags:
    """Each kind has a short tag, and the column has one width."""

    @pytest.mark.parametrize(
        ("kind", "tag"),
        [
            ("function", "fn "),
            ("async_function", "fn "),
            ("method", "mth"),
            ("async_method", "mth"),
            ("class", "cls"),
            ("struct", "cls"),
            ("union", "cls"),
            ("interface", "cls"),
            ("enum", "enm"),
            ("module", "mod"),
            ("namespace", "mod"),
            ("package", "mod"),
            ("section", "sec"),
            ("page", "sec"),
            ("paragraph", "sec"),
            ("table", "tbl"),
            ("sheet", "tbl"),
            ("slide", "sld"),
            ("document", "doc"),
            ("file", "doc"),
        ],
    )
    def test_each_kind_of_the_table(self, kind: str, tag: str) -> None:
        assert kind_tag(kind, "text", {}) == tag

    @pytest.mark.parametrize(
        ("kind", "tag"),
        [("program", "prg"), ("property", "prp"), ("declaration", "dcl")],
    )
    def test_kinds_that_share_their_first_letters(self, kind: str, tag: str) -> None:
        assert kind_tag(kind, "text", {}) == tag

    def test_another_kind_shows_its_first_three_letters(self) -> None:
        assert kind_tag("variable", "text", {}) == "var"

    def test_a_short_kind_is_padded(self) -> None:
        assert kind_tag("op", "text", {}) == "op "


class TestTheNerdIcons:
    """The icons are the codicons of Nerd Fonts, in a column of one width."""

    def test_a_function_shows_the_method_symbol(self) -> None:
        assert kind_tag("function", "nerd", {}) == "\uea8c  "

    def test_a_class_shows_the_class_symbol(self) -> None:
        assert kind_tag("class", "nerd", {}) == "\ueb5b  "

    def test_another_kind_shows_the_misc_symbol(self) -> None:
        assert kind_tag("variable", "nerd", {}) == "\ueb63  "

    @pytest.mark.parametrize("kind", ["section", "document"])
    def test_a_section_and_a_document_show_the_book(self, kind: str) -> None:
        """The outline of VS Code shows a heading of Markdown as a book."""
        assert kind_tag(kind, "nerd", {}) == "\ueaa4  "

    def test_every_icon_is_a_codicon(self) -> None:
        """Nerd Fonts keep the codicons at 0xEA60 to 0xEC1E."""
        assert all(0xEA60 <= ord(icon) <= 0xEC1E for icon in NERD_ICONS.values())


class TestNoKind:
    def test_none_gives_no_column(self) -> None:
        assert kind_tag("function", "none", {"function": "λ"}) == ""


class TestOverrides:
    """A tag the settings give wins in the text and nerd styles."""

    @pytest.mark.parametrize("style", ["text", "nerd"])
    def test_an_override_wins(self, style: str) -> None:
        assert kind_tag("function", style, {"function": "λ"}) == "λ  "

    def test_a_long_tag_is_cut_to_the_column(self) -> None:
        assert kind_tag("function", "text", {"function": "func"}) == "fun"

    @pytest.mark.parametrize("style", ["text", "nerd"])
    def test_the_column_has_one_width(self, style: str) -> None:
        for kind in ("function", "class", "property", "x"):
            assert Content(kind_tag(kind, style, {})).cell_length == KIND_WIDTH

    def test_entries_are_read(self) -> None:
        assert kind_overrides(["function=λ", " class = C "]) == (
            {"function": "λ", "class": "C"},
            [],
        )

    def test_a_wrong_entry_is_named(self) -> None:
        assert kind_overrides(["function", "=x", "class=", "enum=E"]) == (
            {"enum": "E"},
            ["function", "=x", "class="],
        )


class TestTheScoreBar:
    @pytest.mark.parametrize(
        ("score", "filled"), [(0.0, 0), (0.5, 2), (0.66, 3), (0.91, 5), (1.7, 5)]
    )
    def test_the_share_of_the_score_is_filled(self, score: float, filled: int) -> None:
        bar = score_bar(score)
        assert bar.plain == "━" * SCORE_CELLS
        assert bar.spans[0].end - bar.spans[0].start == filled

    def test_a_negative_score_fills_nothing(self) -> None:
        bar = score_bar(-0.2)
        assert bar.spans[0].end == bar.spans[0].start


class TestAResultLineAt80Columns:
    """A line fits the list, and a part that does not fit ends in an ellipsis."""

    def test_a_short_line_fits_with_no_ellipsis(self) -> None:
        line = result_line("fn ", "rank", "src/a.py:92", 0.8, 4)(LIST_WIDTH)
        assert line.cell_length == LIST_WIDTH
        assert "…" not in line.plain
        assert line.plain.startswith(" fn  rank  src/a.py:92")
        assert line.plain.endswith(" ━━━━━")

    def test_a_long_path_keeps_its_file_and_line(self) -> None:
        """The path is cut from the left, where a reader looks least."""
        where = (
            "src/ish/adapters/vector_store/sqlite/store/very/deep/and/deeper/"
            "module.py:104"
        )
        line = result_line("fn ", "_fts_query", where, 0.6, 10)(LIST_WIDTH)
        assert line.cell_length == LIST_WIDTH
        shown = line.plain.removesuffix("━" * SCORE_CELLS).rstrip()
        assert shown.endswith("/deeper/module.py:104")
        assert " _fts_query  …/" in shown

    def test_a_long_name_ends_in_an_ellipsis(self) -> None:
        name = "a_function_with_a_name_that_never_seems_to_end_at_all"
        line = result_line("fn ", name, "a.py:1", 0.6, len(name))(LIST_WIDTH)
        assert line.cell_length == LIST_WIDTH
        # The name takes two fifths of the room at most.
        assert "…  a.py:1" in line.plain

    def test_a_listing_shows_no_score(self) -> None:
        line = result_line("fn ", "rank", "a.py:1", None, 4)(LIST_WIDTH)
        assert "━" not in line.plain
        assert line.cell_length == LIST_WIDTH

    def test_no_kind_starts_with_the_name(self) -> None:
        line = result_line("", "rank", "a.py:1", None, 4)(LIST_WIDTH)
        assert line.plain.startswith(" rank  a.py:1")

    def test_a_list_too_narrow_for_the_place_shows_the_name(self) -> None:
        line = result_line("fn ", "rank", "a.py:1", 0.5, 4)(16)
        assert line.cell_length == 16
        assert "rank" in line.plain
        assert "a.py" not in line.plain


class TestAGroup:
    def test_an_item_shows_its_lines_and_score(self) -> None:
        line = group_item("fn ", "fuse_rankings", "69-84", 0.8)(40)
        assert line.cell_length == 40
        assert line.plain.startswith(" fn  fuse_rankings")
        assert "69-84" in line.plain
        assert line.plain.endswith("━━━━━")

    def test_an_item_of_a_listing_has_no_score(self) -> None:
        line = group_item("fn ", "f", "1-3", None)(40)
        assert line.plain.rstrip().endswith("1-3")

    def test_the_heading_names_the_folder_the_file_and_the_count(self) -> None:
        line = group_heading(Path("src/ish/ranking.py"), 3)(40)
        assert line.cell_length == 40
        assert line.plain.startswith("src/ish/ranking.py")
        assert line.plain.endswith(" 3")

    def test_a_file_at_the_top_has_no_folder(self) -> None:
        assert group_heading(Path("README.md"), 1)(20).plain.startswith("README.md ")

    def test_a_long_heading_keeps_the_name_of_its_file(self) -> None:
        line = group_heading(Path("a/very/deep/folder/with/a/file.py"), 2)(20)
        assert line.plain == "…/with/a/file.py   2"

    @pytest.mark.parametrize("width", [0, 1, 2, 3, 4])
    def test_a_heading_is_never_wider_than_the_row(self, width: int) -> None:
        line = group_heading(Path("folder/file.py"), 120)(width)
        assert line.cell_length <= width

    def test_a_name_longer_than_the_line_is_cut_from_the_left(self) -> None:
        line = group_heading(Path("folder/a_very_long_file_name.py"), 2)(12)
        assert line.plain == "…e_name.py 2"

    def test_a_narrow_item_keeps_its_name_before_its_score(self) -> None:
        line = group_item("fn ", "fuse_rankings", "69-84", 0.8)(26)
        assert line.plain == " fn  fuse_ranki… 69-84    "
        assert line.cell_length == 26

    def test_a_very_narrow_item_gives_up_its_lines_too(self) -> None:
        line = group_item("fn ", "fuse_rankings", "69-84", 0.8)(14)
        assert line.plain == " fn  fuse_ran…"


class TestWhereAChunkStarts:
    def test_a_chunk_of_lines(self) -> None:
        assert first_line(code()) == ":69"
        assert lines_of(code()) == "69-84"

    def test_a_chunk_with_a_place(self) -> None:
        slide = Chunk(
            Path("deck.pptx"), "", "slide", "pptx", "s", 1, 1, SlideRange(2, 2)
        )
        assert first_line(slide) == slide.location.render()
        assert lines_of(slide) == slide.location.render()


class TestFit:
    def test_no_room_gives_nothing(self) -> None:
        assert fit(Content("ab"), 0).plain == ""

    def test_room_pads_or_cuts(self) -> None:
        assert fit(Content("ab"), 4).plain == "ab  "
        assert fit(Content("abcdef"), 4).plain == "abc…"


class TestANarrowFlatLine:
    def test_a_lone_ellipsis_of_a_place_gives_its_cells_to_the_name(self) -> None:
        """A place of one or two cells showed only an ellipsis."""
        line = result_line("fn ", "a_name_of_twenty_ch", "src/a.py:1", None, 19)(16)
        assert line.plain == " fn  a_name_of_…"

    def test_a_place_of_three_cells_shows(self) -> None:
        line = result_line("", "abcdefgh", "src/a.py:1", None, 8)(14)
        assert line.plain == " abcdefgh  …:1"

    def test_the_name_comes_before_the_score(self) -> None:
        line = result_line("fn ", "fuse_rankings", "a.py:1", 0.8, 13)(12)
        assert line.plain == " fn  fuse_r…"


class TestSpread:
    def test_the_parts_sit_at_the_ends(self) -> None:
        assert spread(Content("ab"), Content("cd"), 8).plain == "ab    cd"

    def test_the_left_part_is_cut_first(self) -> None:
        assert spread(Content("abcdef"), Content("xy"), 6).plain == "abc…xy"

    def test_a_right_part_wider_than_the_line_is_cut(self) -> None:
        assert spread(Content("ab"), Content("wxyz"), 3).plain == "wx…"


class TestTheSourceLine:
    """A source of a reply in the chat: its number, name, place, and type."""

    def lay(self, width: int, kind: str = "code") -> str:
        where = "src/ish/application/ranking.py:41"
        return source_line(1, "is_code_like", where, kind, 12)(width).plain

    def test_each_part_shows_and_the_type_sits_at_the_end(self) -> None:
        line = self.lay(60)
        assert line.startswith(" [1] is_code_like  src/ish/application/ranking.py:41")
        assert line.endswith(" code")
        assert len(line) == 60

    def test_the_place_is_cut_from_the_left(self) -> None:
        assert self.lay(40) == " [1] is_code_like  …/ranking.py:41  code"

    def test_a_narrow_line_gives_up_the_place_then_the_type(self) -> None:
        assert self.lay(20) == " [1] is_code_l… code"
        assert self.lay(14) == " [1] is_code_…"

    def test_a_source_of_no_type_has_no_column(self) -> None:
        line = self.lay(20, kind="")
        assert line.startswith(" [1] is_code…  ")
        assert not line.endswith("code")

    def test_a_question_heads_its_sources(self) -> None:
        assert question_heading("why does it reset?")(10).plain == "why does …"


class TestTheRow:
    def test_a_row_is_one_line_at_any_width(self) -> None:
        row = Row(lambda width: Content("x" * width))
        assert row.get_height({}, 40) == 1
        assert row.get_optimal_width({}, 33) == 33
        assert row.plain(5) == "xxxxx"

"""Test the source in the preview, with the lines of a result marked."""

from rich.style import Style as RichStyle

from ish.interfaces.tui.source import Source, _foreground

CODE = "def f():\n    return 1\n\n\nx = f()\n"


def source(first: int = 10, marked: range = range(11, 12)) -> Source:
    return Source(CODE, "python", "gruvbox-dark", first, marked)


class TestTheLines:
    def test_each_line_has_its_number(self) -> None:
        lines = source(marked=range(0)).plain(30)
        assert lines == [
            "10  def f():",
            "11      return 1",
            "12  ",
            "13  ",
            "14  x = f()",
        ]

    def test_the_numbers_keep_one_column(self) -> None:
        lines = Source("a\nb\n", "text", "gruvbox-dark", 9, range(0)).plain(20)
        assert lines == [" 9  a", "10  b"]

    def test_a_form_feed_is_no_line_end(self) -> None:
        lines = Source("a\x0cb\nc\n", "text", "gruvbox-dark", 1, range(0)).plain(20)
        assert [line[:2] for line in lines] == ["1 ", "2 "]
        assert len(lines) == 2

    def test_a_long_line_ends_in_an_ellipsis(self) -> None:
        lines = source(marked=range(0)).plain(12)
        assert lines[1] == "11      ret…"
        assert all(len(line) <= 12 for line in lines)

    def test_the_height_is_the_count_of_lines(self) -> None:
        assert source().get_height({}, 40) == 5
        assert source().get_optimal_width({}, 33) == 33

    def test_code_with_no_last_newline_keeps_its_last_line(self) -> None:
        lines = Source("a\nb", "text", "gruvbox-dark", 1, range(0)).plain(10)
        assert lines == ["1  a", "2  b"]


class TestTheMarkedLines:
    """The lines of the result carry a bar, and the lines of the query a tint."""

    def test_the_lines_of_the_chunk_are_tinted(self) -> None:
        assert source(marked=range(11, 13)).tinted() == [11, 12]

    def test_a_marked_line_fills_the_width(self) -> None:
        """The tint reaches the edge of the pane, not the end of the text."""
        lines = source(marked=range(11, 12)).plain(30)
        assert len(lines[1]) == 30
        assert len(lines[0].rstrip()) < 30

    def test_each_line_of_the_result_has_a_bar_in_the_gutter(self) -> None:
        lines = source(marked=range(11, 13)).plain(30)
        assert [line[3] for line in lines] == [" ", "▌", "▌", " ", " "]

    def test_the_bar_marks_the_result_when_the_theme_has_no_tint(self) -> None:
        shown = Source(
            CODE, "python", "gruvbox-dark", 10, range(11, 13), tint=False, lit=set()
        )
        assert [line[3] for line in shown.plain(30)] == [" ", "▌", "▌", " ", " "]

    def test_a_theme_with_no_tint_marks_a_line_of_the_query_with_a_full_block(
        self,
    ) -> None:
        shown = Source(
            CODE, "python", "gruvbox-dark", 10, range(11, 13), tint=False, lit={12}
        )
        assert [line[3] for line in shown.plain(30)] == [" ", "▌", "█", " ", " "]
        assert shown.tinted() == []

    def test_only_the_lines_that_hold_a_word_of_the_query_are_tinted(self) -> None:
        shown = Source(CODE, "python", "gruvbox-dark", 10, range(10, 14), lit={12})
        assert shown.tinted() == [12]
        lines = shown.plain(30)
        assert [line[3] for line in lines] == ["▌", "▌", "▌", "▌", " "]
        assert len(lines[2]) == 30
        assert len(lines[1].rstrip()) < 30

    def test_a_line_of_the_query_outside_the_result_is_not_tinted(self) -> None:
        shown = Source(CODE, "python", "gruvbox-dark", 10, range(11, 12), lit={10, 11})
        assert shown.tinted() == [11]

    def test_nothing_is_tinted_for_a_message(self) -> None:
        assert source(marked=range(0)).tinted() == []

    def test_without_the_tint_a_marked_line_keeps_its_length(self) -> None:
        shown = Source(CODE, "python", "gruvbox-dark", 10, range(11, 12), tint=False)
        assert shown.tinted() == []
        assert shown.plain(30)[1] == "11 █    return 1"


class TestTheBackgroundOfTheTheme:
    """The pane draws in the background of the Textual theme."""

    def test_a_style_keeps_its_color_and_drops_its_background(self) -> None:
        kept = _foreground("bold #ff0000 on #282828")
        assert kept == RichStyle(color="#ff0000", bold=True)

    def test_a_style_object_drops_its_background(self) -> None:
        kept = _foreground(RichStyle(color="red", bgcolor="blue", italic=True))
        assert kept.bgcolor is None
        assert kept.italic

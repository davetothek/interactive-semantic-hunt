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


def number_style(shown: Source, number: int) -> str:
    """Return the style of the line number of line *number*, as a string."""
    line = shown._line(number, shown._lines[number - shown.first], 30)
    return str(line.spans[0].style)


class TestTheMarkedLines:
    """A bold number is a line of the result, and an accent number is a hit."""

    def test_a_result_with_no_hit_has_bold_numbers_and_no_accent(self) -> None:
        shown = source(marked=range(11, 13))
        assert shown.lit_lines() == []
        styles = [number_style(shown, number) for number in range(10, 15)]
        assert styles == [
            "$line-number",
            "bold $text",
            "bold $text",
            "$line-number",
            "$line-number",
        ]

    def test_a_marked_line_has_no_background(self) -> None:
        shown = source(marked=range(11, 12))
        line = shown._line(11, shown._lines[1], 30)
        assert all("on " not in str(span.style) for span in line.spans)
        assert len(shown.plain(30)[1]) < 30

    def test_a_mark_adds_no_character(self) -> None:
        marked = Source(CODE, "python", "gruvbox-dark", 10, range(11, 13), lit={12})
        assert marked.plain(30) == source(marked=range(0)).plain(30)

    def test_the_numbers_mean_the_same_in_every_theme(self) -> None:
        shown = Source(CODE, "python", "ansi_dark", 10, range(11, 13), lit={12})
        assert number_style(shown, 11) == "bold $text"
        assert number_style(shown, 12) == "bold $line-number-hit"

    def test_the_number_of_a_line_that_holds_a_word_is_bold_in_the_accent(self) -> None:
        shown = Source(CODE, "python", "gruvbox-dark", 10, range(10, 14), lit={12})
        assert number_style(shown, 12) == "bold $line-number-hit"

    def test_the_number_of_another_line_of_the_result_is_bold_in_the_text_color(
        self,
    ) -> None:
        shown = Source(CODE, "python", "gruvbox-dark", 10, range(10, 14), lit={12})
        assert number_style(shown, 11) == "bold $text"

    def test_the_number_of_a_line_outside_the_result_is_faint(self) -> None:
        shown = Source(CODE, "python", "gruvbox-dark", 10, range(10, 14), lit={12})
        assert number_style(shown, 14) == "$line-number"

    def test_only_the_lines_that_hold_a_word_of_the_query_are_lit(self) -> None:
        shown = Source(CODE, "python", "gruvbox-dark", 10, range(10, 14), lit={12})
        assert shown.lit_lines() == [12]

    def test_a_line_of_the_query_outside_the_result_is_not_lit(self) -> None:
        shown = Source(CODE, "python", "gruvbox-dark", 10, range(11, 12), lit={10, 11})
        assert shown.lit_lines() == [11]

    def test_nothing_is_lit_for_a_message(self) -> None:
        assert source(marked=range(0)).lit_lines() == []


class TestTheBackgroundOfTheTheme:
    """The pane draws in the background of the Textual theme."""

    def test_a_style_keeps_its_color_and_drops_its_background(self) -> None:
        kept = _foreground("bold #ff0000 on #282828")
        assert kept == RichStyle(color="#ff0000", bold=True)

    def test_a_style_object_drops_its_background(self) -> None:
        kept = _foreground(RichStyle(color="red", bgcolor="blue", italic=True))
        assert kept.bgcolor is None
        assert kept.italic

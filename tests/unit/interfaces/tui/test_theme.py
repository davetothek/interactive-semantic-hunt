"""Test the colors of the highlighted row of a list, in the themes of ish."""

import pytest
from rich.color import Color
from rich.style import Style
from textual.filter import dim_color
from textual.theme import BUILTIN_THEMES, Theme

from ish.interfaces.palettes import READABLE, contrast
from ish.interfaces.tui.theme import THEMES, number_colors, readable


def cursor_of(theme: Theme) -> Style:
    """Return the style of the highlighted row of a list in *theme*."""
    return Style(
        color=theme.variables["block-cursor-foreground"],
        bgcolor=theme.variables["block-cursor-background"],
    )


def hex_of(color: Color | None) -> str:
    assert color is not None
    return color.get_truecolor().hex


# Each color a row of the picker or of the chat draws, by its role in
# the theme: the name, the bar, a citation number, the command of the
# list of commands, what a command does, and the quiet parts (the kind,
# the place, the lines, and the filled score).
ROLES = [
    pytest.param("name", lambda t: t.foreground, False, id="name"),
    pytest.param("accent", lambda t: t.accent, False, id="accent"),
    pytest.param("muted", lambda t: t.variables["text-muted"], False, id="muted"),
    pytest.param("quiet", lambda t: t.foreground, True, id="quiet"),
]


class TestEachColorOfARowReadsOnTheHighlight:
    """Issue #361: a color of a row faded into the highlighted row.

    Each role a row draws keeps its own color on the highlighted row of
    a theme of ish, and that color reaches ``READABLE`` against the
    highlight. A change of a palette that takes a role below it fails
    here, before the rule draws the role in the color of the text.
    """

    @pytest.mark.parametrize("theme", THEMES, ids=lambda t: t.name)
    @pytest.mark.parametrize(("role", "color_of", "dim"), ROLES)
    def test_the_role_keeps_its_color_and_reads(
        self, theme: Theme, role: str, color_of, dim: bool
    ) -> None:
        cursor = cursor_of(theme)
        own = Color.parse(color_of(theme))
        drawn = readable(Style(color=own, dim=dim, bgcolor=cursor.bgcolor), cursor)
        assert cursor.bgcolor is not None
        expected = dim_color(cursor.bgcolor, own) if dim else own
        assert hex_of(drawn.color) == hex_of(expected)
        assert not drawn.dim
        ratio = contrast(hex_of(drawn.color), hex_of(cursor.bgcolor))
        assert ratio >= READABLE, f"{role} on the highlight: {ratio:.2f}"


class TestTheRule:
    cursor = Style(color="#000000", bgcolor="#808080")

    def test_a_color_below_the_ratio_takes_the_foreground_of_the_row(self) -> None:
        drawn = readable(Style(color="#777777", bgcolor="#808080"), self.cursor)
        assert hex_of(drawn.color) == "#000000"

    def test_a_dim_color_below_the_ratio_takes_the_foreground_undimmed(self) -> None:
        drawn = readable(Style(color="#000000", dim=True, bold=True), self.cursor)
        dimmed = dim_color(Color.parse("#808080"), Color.parse("#000000"))
        assert contrast(hex_of(dimmed), "#808080") < READABLE
        assert hex_of(drawn.color) == "#000000"
        assert drawn.dim is False
        assert drawn.bold is True

    def test_a_color_keeps_itself_where_the_foreground_reads_less(self) -> None:
        """Where the highlight pairs a text below the ratio, keep the better color."""
        cursor = Style(color="#909090", bgcolor="#808080")
        assert contrast("#909090", "#808080") < contrast("#303030", "#808080")
        assert contrast("#303030", "#808080") < READABLE
        drawn = readable(Style(color="#303030", bgcolor="#808080"), cursor)
        assert hex_of(drawn.color) == "#303030"

    def test_a_measured_color_on_a_color_of_the_terminal_takes_the_foreground(
        self,
    ) -> None:
        cursor = Style(color="color(0)", bgcolor="color(7)")
        drawn = readable(Style(color="#303030", bgcolor="color(7)"), cursor)
        assert drawn.color == Color.parse("color(0)")

    def test_a_foreground_of_the_terminal_wins_over_a_color_below_the_ratio(
        self,
    ) -> None:
        cursor = Style(color="color(0)", bgcolor="#808080")
        drawn = readable(Style(color="#777777", bgcolor="#808080"), cursor)
        assert drawn.color == Color.parse("color(0)")

    def test_a_color_of_the_terminal_takes_the_foreground_of_the_row(self) -> None:
        """Under ansi-dark the green accent sat on the white highlight."""
        cursor = Style(color="color(0)", bgcolor="color(7)")
        drawn = readable(Style(color="color(2)", bgcolor="color(7)"), cursor)
        assert drawn.color == Color.parse("color(0)")

    def test_a_part_with_no_color_takes_the_foreground_of_the_row(self) -> None:
        drawn = readable(Style(), Style(color="#000000"))
        assert hex_of(drawn.color) == "#000000"


# Each theme that names its colors, and not those of the terminal.
MEASURED = [
    theme
    for theme in (*THEMES, *BUILTIN_THEMES.values())
    if not theme.name.startswith("ansi-")
]


class TestTheNumbersOfThePreview:
    """The number of a hit was 1.5:1 on the ground of textual-light."""

    @pytest.mark.parametrize("theme", MEASURED, ids=lambda theme: theme.name)
    def test_each_number_reads_on_the_ground_of_the_theme(self, theme: Theme) -> None:
        variables = theme.to_color_system().generate() | theme.variables
        ground, text = (variables[k].lower() for k in ("background", "foreground"))
        shown = number_colors(variables)
        assert contrast(shown["line-number-hit"], ground) >= READABLE
        assert contrast(shown["line-number"], ground) >= READABLE
        assert contrast(shown["line-number"], ground) <= contrast(text, ground)

    def test_a_theme_of_the_terminal_keeps_its_names(self) -> None:
        theme = BUILTIN_THEMES["ansi-dark"]
        variables = theme.to_color_system().generate() | theme.variables
        assert number_colors(variables) == {
            "line-number": variables["text-disabled"],
            "line-number-hit": variables["accent"],
        }

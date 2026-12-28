"""Test the rule that the GUI and the TUI share for a text on a selected row."""

import pytest
from pygments.style import Style
from pygments.styles import get_all_styles, get_style_by_name
from pygments.token import Comment, Keyword, Name, Token

from ish.interfaces.palettes import (
    PAPER,
    READABLE,
    VISIBLE,
    code_colors,
    contrast,
    keeps,
    raised,
    readable,
)

WHITE = "#ffffff"


class TestKeeps:
    def test_a_color_that_reaches_the_ratio_stays(self) -> None:
        assert contrast("#767676", WHITE) >= READABLE
        assert keeps("#767676", WHITE, "#000000")
        assert readable("#767676", WHITE, "#000000") == "#767676"

    def test_a_color_below_the_ratio_takes_the_fallback(self) -> None:
        assert contrast("#888888", WHITE) < READABLE
        assert not keeps("#888888", WHITE, "#000000")
        assert readable("#888888", WHITE, "#000000") == "#000000"

    def test_a_color_that_reads_better_than_a_weak_fallback_stays(self) -> None:
        """A surface may pair its background with a text below the ratio."""
        assert contrast("#999999", WHITE) < contrast("#888888", WHITE) < READABLE
        assert readable("#888888", WHITE, "#999999") == "#888888"
        assert readable("#aaaaaa", WHITE, "#999999") == "#999999"

    def test_a_fallback_with_no_value_counts_as_the_best(self) -> None:
        assert keeps("#767676", WHITE, None)
        assert not keeps("#888888", WHITE, None)


class TestRaised:
    def test_a_color_that_reads_stays(self) -> None:
        assert raised("#767676", WHITE) == "#767676"

    @pytest.mark.parametrize(
        ("color", "ground"), [("#888888", WHITE), ("#444444", "#000000")]
    )
    def test_a_faint_color_moves_no_further_than_it_must(
        self, color: str, ground: str
    ) -> None:
        shown = raised(color, ground)
        assert READABLE <= contrast(shown, ground) < READABLE + 0.7

    def test_a_faint_color_keeps_its_hue(self) -> None:
        red, green, blue = (
            int(raised("#ff8800", WHITE)[i : i + 2], 16) for i in (1, 3, 5)
        )
        assert red > green > blue

    def test_the_color_reads_on_each_ground(self) -> None:
        grounds = ("#ffffff", "#e0e0e0")
        shown = raised("#808080", *grounds)
        assert all(contrast(shown, ground) >= READABLE for ground in grounds)

    def test_a_ratio_that_nothing_reaches_gives_the_best_color(self) -> None:
        assert raised("#777777", "#777777", need=21) == "#000000"


class TestCodeColors:
    """A code style kept its ground, and its line numbers took the window's colors."""

    @pytest.mark.parametrize("name", sorted(get_all_styles()))
    def test_each_color_of_a_style_reads_on_its_own_ground(self, name: str) -> None:
        colors = code_colors(get_style_by_name(name))
        ground = colors.style.background_color
        assert contrast(colors.text, ground) >= READABLE
        assert contrast(colors.number, ground) >= READABLE
        # A marked number has the text color, so it is stronger than the others.
        assert contrast(colors.number, ground) < contrast(colors.text, ground)
        for token, look in colors.style:
            behind = f"#{look['bgcolor']}" if look["bgcolor"] else ground
            if look["color"]:
                assert contrast(f"#{look['color']}", behind) >= VISIBLE, token

    def test_a_token_that_reads_keeps_its_look(self) -> None:
        given = get_style_by_name("github-dark")
        fitted = code_colors(given).style
        for token in (Keyword, Comment, Name.Class):
            assert fitted.style_for_token(token) == given.style_for_token(token)

    def test_a_token_keeps_its_weight_its_ground_and_its_border(self) -> None:
        class Loud(Style):
            background_color = "#FFF"
            styles = {Keyword: "bold italic underline #000 bg:#ff0 border:#f00"}

        look = code_colors(Loud).style.style_for_token(Keyword)
        assert (look["bold"], look["italic"], look["underline"]) == (True, True, True)
        assert (look["color"], look["bgcolor"], look["border"]) == (
            "000000",
            "ffff00",
            "ff0000",
        )

    def test_a_color_in_words_stays_as_it_is(self) -> None:
        class Worded(Style):
            background_color = "#fff"
            styles = {
                Token: "var(--text)",
                Keyword: "var(--key)",
                Comment: "#eee bg:var(--soft)",
            }

        colors = code_colors(Worded)
        fitted = colors.style.style_for_token
        assert colors.text == PAPER.text
        assert fitted(Keyword)["color"] == "var(--key)"
        assert fitted(Comment)["color"] == "eeeeee"
        assert fitted(Comment)["bgcolor"] == "var(--soft)"

    def test_the_text_that_the_caller_names_stands_in_for_none(self) -> None:
        colors = code_colors(get_style_by_name("tango"), text="#4c4f69")
        assert colors.text == "#4c4f69"

    def test_a_style_with_no_text_color_gets_one(self) -> None:
        colors = code_colors(get_style_by_name("default"))
        assert colors.style.style_for_token(Token)["color"] == colors.text[1:]

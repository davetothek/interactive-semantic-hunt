"""Test the rule that the GUI and the TUI share for a text on a selected row."""

from ish.interfaces.palettes import READABLE, contrast, keeps, readable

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

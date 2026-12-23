"""Test that a text ish did not write reaches a terminal without control characters."""

import pytest

from ish.interfaces.plain import plain, plain_line

# Each C0 and C1 control character and DEL, without the tab and the newline.
CONTROLS = [chr(n) for n in (*range(0x20), *range(0x7F, 0xA0)) if chr(n) not in "\t\n"]


@pytest.mark.parametrize("control", CONTROLS, ids=lambda c: f"{ord(c):02x}")
def test_a_control_character_is_taken_out(control: str) -> None:
    assert plain(f"a{control}b") == "ab"
    assert plain_line(f"a{control}b") == ("a b" if control == "\r" else "ab")


def test_the_layout_of_a_text_stays() -> None:
    assert plain("one\n\ttwo\r\n") == "one\n\ttwo\n"


def test_a_text_of_other_characters_stays_as_it_is() -> None:
    text = "Größe → 文件 é \N{NO-BREAK SPACE}."
    assert plain(text) == plain_line(text) == text


def test_a_name_with_a_newline_stays_on_one_line() -> None:
    """A second line of a file name could read as a line that ish wrote."""
    assert plain_line("a.py\nish: done") == "a.py ish: done"


@pytest.mark.parametrize("ending", ["\r", "\n", "\r\n"])
def test_a_line_break_keeps_two_words_apart(ending: str) -> None:
    assert plain_line(f"one{ending}two") == "one two"

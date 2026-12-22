"""Test what a message shows of the words and of the address of a server."""

import pytest

from ish.adapters.file_source._words import WORDS, is_name, shown_url, words_of

MARK = "\N{REPLACEMENT CHARACTER}"


class TestWordsOf:
    """Verify the words of a server reach a message on one line, with no secret."""

    def test_plain_words_stay(self) -> None:
        said = "Dépôt introuvable (code 7)"
        assert words_of(said) == said

    def test_lines_join_with_one_space(self) -> None:
        assert words_of("  one\r\n\ttwo\n") == "one two"

    @pytest.mark.parametrize(
        ("said", "shown"),
        [
            ("\x1b]0;title\x07x", f"{MARK}]0;title{MARK}x"),
            ("a\0b", f"a{MARK}b"),
            ("a\x9bb", f"a{MARK}b"),
            # A mark that turns the text around, and half of a pair.
            ("a\u202eb", f"a{MARK}b"),
            ("a\udce9b", f"a{MARK}b"),
        ],
    )
    def test_a_control_character_shows_as_a_mark(self, said, shown) -> None:
        assert words_of(said) == shown

    def test_a_long_text_is_cut(self) -> None:
        assert words_of("x" * WORDS) == "x" * WORDS
        assert words_of("x" * (WORDS + 1)) == "x" * WORDS + "..."

    def test_the_user_of_each_url_goes(self) -> None:
        said = "no https://user:pw@a.invalid/x or svn://user@b.invalid, ask a@c.invalid"
        assert words_of(said) == (
            "no https://a.invalid/x or svn://b.invalid, ask a@c.invalid"
        )

    def test_the_user_of_a_url_that_the_cut_reaches_goes(self) -> None:
        start = "x" * (WORDS - 20)
        assert "secret" not in words_of(f"{start} https://user:secret@a.invalid/x")


class TestShownUrl:
    """Verify an address in a message holds no user, no query, and no fragment."""

    @pytest.mark.parametrize(
        ("url", "shown"),
        [
            ("https://a.invalid/x.git", "https://a.invalid/x.git"),
            ("https://user:pw@a.invalid/x", "https://a.invalid/x"),
            ("https://user:p@w@a.invalid/x", "https://a.invalid/x"),
            ("https://a.invalid/x?token=t", "https://a.invalid/x"),
            ("https://a.invalid/x#token", "https://a.invalid/x"),
            ("https://user:pw@[x/o?token=t", "https://[x/o"),
            ("https://a.invalid/\x1b[2J", f"https://a.invalid/{MARK}[2J"),
        ],
    )
    def test_only_the_place_is_shown(self, url, shown) -> None:
        assert shown_url(url) == shown


class TestIsName:
    """Verify only a name that stays in its folder names a file."""

    @pytest.mark.parametrize("name", ["a.md", "...", ".git", "a b", "a\\b"])
    def test_a_name(self, name) -> None:
        assert is_name(name)

    @pytest.mark.parametrize("name", ["", ".", "..", "a/b", "/etc", "a/"])
    def test_no_name(self, name) -> None:
        assert not is_name(name)

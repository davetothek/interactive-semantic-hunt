"""Test what a message shows of the words and of the address of a server."""

import pytest

from ish.domain.address import WORDS, shown_url, words_of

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
        said = "a@c.invalid has no https://user:pw@a.invalid/x or svn://user@b.invalid"
        assert words_of(said) == (
            "a@c.invalid has no https://a.invalid/x or svn://b.invalid"
        )

    @pytest.mark.parametrize(
        ("said", "shown"),
        [
            ("https://user:pw@a.invalid/x", "https://a.invalid/x"),
            ("https://user:se@cret@a.invalid/x", "https://a.invalid/x"),
            ("https://user:se/cret@a.invalid/x", "https://...@a.invalid/x"),
            ("https://user:se cret@a.invalid/x", "https://...@a.invalid/x"),
            ("https://user:se://cret@a.invalid/x", "https://...@a.invalid/x"),
            ("https://user:se?cret@a.invalid/x", "https://..."),
            ("https://user:se#cret@a.invalid/x", "https://..."),
            ("https://a.invalid/x?tok=secret", "https://a.invalid/x"),
            ("https://a.invalid/x#secret", "https://a.invalid/x"),
            ("https://a.invalid/x?tok=se@cret", "https://..."),
            (
                "https://a.invalid/x?at=https://b.invalid/&tok=secret",
                "https://a.invalid/x",
            ),
        ],
    )
    def test_no_part_of_a_secret_of_a_url_stays(self, said, shown) -> None:
        """A query stayed, and so did a password with a slash or a space."""
        assert words_of(f"cannot open {said} now") == f"cannot open {shown} now"
        assert words_of(said) == shown

    def test_an_address_after_a_url_cuts_the_words_between(self) -> None:
        """A password can hold a space, so the words can be a part of one."""
        said = "see https://a.invalid/x and ask a@c.invalid today"
        assert words_of(said) == "see https://...@c.invalid today"

    def test_a_question_mark_after_no_url_stays(self) -> None:
        assert words_of("is this a tree? see #5") == "is this a tree? see #5"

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
            ("https://user:p/w@a.invalid/x", "https://...@a.invalid/x"),
            ("https://user:p w@a.invalid/x", "https://a.invalid/x"),
            ("https://user:p?w@a.invalid/x", "https://..."),
            ("//user:pw@a.invalid/x", "//a.invalid/x"),
            ("https:/\\user:pw@a.invalid/x", "https:/\\a.invalid/x"),
            ("https://a.invalid/a b", "https://a.invalid/a%20b"),
            ("https://a.invalid/x?token=a b", "https://a.invalid/x"),
            ("/x?token=t", "/x"),
            ("https://a.invalid/x?token=t", "https://a.invalid/x"),
            ("https://a.invalid/x#token", "https://a.invalid/x"),
            ("https://user:pw@[x/o?token=t", "https://[x/o"),
            ("https://a.invalid/\x1b[2J", f"https://a.invalid/{MARK}[2J"),
        ],
    )
    def test_only_the_place_is_shown(self, url, shown) -> None:
        assert shown_url(url) == shown

"""Test what a message shows of the words and of the address of a server."""

import pytest

from ish.domain.address import (
    WORDS,
    credit_text,
    shown_url,
    web_address,
    words_of,
)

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
            ("https://user:pw%40a.invalid/x", "https://a.invalid/x"),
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


class TestCreditText:
    """Verify a credit keeps its license and its addresses, and no password."""

    @pytest.mark.parametrize(
        "credit",
        [
            "Example Wiki, https://example.com/license, CC BY 4.0, info@example.com",
            "Text by Ann, https://social.example/@ann, CC BY 4.0",
            "Example Wiki, https://wiki.example/index.php?title=License#by, CC BY 4.0",
            "Example Wiki, https://wiki.example:8080/@ann, http://[::1]/@ann",
            "Ann at ann@example.com: CC BY 4.0",
        ],
    )
    def test_the_words_and_the_addresses_stay(self, credit: str) -> None:
        assert credit_text(credit) == credit

    @pytest.mark.parametrize(
        ("url", "shown"),
        [
            ("https://me:secret@a.invalid/x?y=1", "https://a.invalid/x?y=1"),
            ("https://me@a.invalid", "https://a.invalid"),
            ("https://me:se@cret@a.invalid/", "https://a.invalid/"),
            ("https://me:se,cret@a.invalid/", "https://a.invalid/"),
            ("https://me:se/cret@a.invalid/x", "https://a.invalid/x"),
            ("https://me:se?cret@a.invalid/x", "https://a.invalid/x"),
            ("https://me:s@e/cret@a.invalid/x", "https://a.invalid/x"),
            ("https://me:s@e?cret@a.invalid/x", "https://a.invalid/x"),
            ("https://me:12@3/cret@a.invalid/x", "https://a.invalid/x"),
            ("https://:s@e/cret@a.invalid/x", "https://a.invalid/x"),
            ("https://me%3As@e/cret@a.invalid/x", "https://a.invalid/x"),
            (
                "https://a.invalid/?u=https://me:secret@b.invalid/",
                "https://a.invalid/?u=https://b.invalid/",
            ),
        ],
    )
    def test_the_user_and_the_password_of_a_url_go(self, url: str, shown: str) -> None:
        assert credit_text(f"By {url}, CC BY 4.0") == f"By {shown}, CC BY 4.0"
        assert credit_text(url) == shown

    def test_it_is_one_bounded_line_with_no_control_character(self) -> None:
        assert credit_text(" Example\x1b[2J\n Wiki ") == f"Example{MARK}[2J Wiki"
        assert credit_text("x" * (WORDS + 1)) == "x" * WORDS + "..."
        start = "x" * (WORDS - 15)
        assert "secret" not in credit_text(f"{start} https://me:secret@a.invalid/")


class TestWebAddress:
    """Verify only the address of a web page reaches a browser."""

    @pytest.mark.parametrize(
        "url",
        [
            "https://wiki.example.com/pages/viewpage.action?pageId=12345",
            "http://wiki.example.com:8090/display/DEMO/Flash+the+board#boot",
            "HTTPS://wiki.example.com",
            "https://wiki.example.com?page=12345",
            "https://wiki.example.com/D\u00e9p\u00f4t@home",
        ],
    )
    def test_a_web_address_stays_as_it_is(self, url) -> None:
        assert web_address(url) == url

    @pytest.mark.parametrize(
        "url",
        [
            "",
            "file:///etc/passwd",
            "calc:///x",
            "javascript:alert(1)",
            "wiki.example.com/page",
            "https://",
            "https:///page",
            "https://wiki.example.com/a b",
            "https://wiki.example.com/a\nb",
            "https://wiki.example.com/\x1b[2J",
            "https://wiki.example.com/\u202egnp",
            " https://wiki.example.com/",
            # A user part can hold a password, and can hide the host.
            "https://me:secret@wiki.example.com/page",
            "https://wiki.example.com\\@other.example.com/",
        ],
    )
    def test_any_other_text_is_no_web_address(self, url) -> None:
        assert web_address(url) == ""

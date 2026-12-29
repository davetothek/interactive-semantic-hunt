"""Test the decoding of a source file."""

import codecs
from collections.abc import Iterator

import pytest

from ish.domain.text import (
    Fence,
    check_encodings,
    decode,
    fenced_lines,
    fences,
    lines_of,
    split_lines,
    storable,
)


class TestUtf8:
    """Verify that a UTF-8 file reads as it did with a text-mode read."""

    def test_reads_utf8(self) -> None:
        assert decode("# blåbær\n".encode()) == "# blåbær\n"

    def test_drops_the_utf8_byte_order_mark(self) -> None:
        """The mark is no text, as the UTF-16 and UTF-32 marks are not."""
        assert decode(codecs.BOM_UTF8 + b"x = 1\n") == "x = 1\n"

    def test_keeps_a_mark_that_is_not_at_the_start(self) -> None:
        assert decode(b"a" + codecs.BOM_UTF8 + b"b") == "a\ufeffb"

    def test_drops_one_mark_only(self) -> None:
        assert decode(codecs.BOM_UTF8 * 2 + b"x") == "\ufeffx"

    def test_a_file_of_the_mark_alone_is_empty(self) -> None:
        assert decode(codecs.BOM_UTF8) == ""

    def test_translates_crlf_and_cr(self) -> None:
        assert decode(b"a\r\nb\rc\n") == "a\nb\nc\n"

    def test_matches_a_text_mode_read(self, tmp_path) -> None:
        raw = "æ\r\nø\rå\n\x0cend".encode()
        path = tmp_path / "f.py"
        path.write_bytes(raw)
        assert decode(raw) == path.read_text(encoding="utf-8")

    def test_tries_no_other_encoding_for_utf8(self) -> None:
        """cp1252 would read these bytes too, as other characters."""
        assert decode("€".encode(), ["cp1252"]) == "€"


class TestByteOrderMark:
    """Verify that a UTF-16 or UTF-32 file reads in the encoding its mark names."""

    @pytest.mark.parametrize(
        "name", ["utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"]
    )
    def test_reads_each_mark(self, name: str) -> None:
        mark = {
            "utf-16-le": codecs.BOM_UTF16_LE,
            "utf-16-be": codecs.BOM_UTF16_BE,
            "utf-32-le": codecs.BOM_UTF32_LE,
            "utf-32-be": codecs.BOM_UTF32_BE,
        }[name]
        raw = mark + "x = 'ø'\r\ny = 2\n".encode(name)
        assert decode(raw) == "x = 'ø'\ny = 2\n"

    def test_utf32_le_is_not_read_as_utf16(self) -> None:
        """The UTF-32 LE mark starts with the UTF-16 LE mark."""
        raw = codecs.BOM_UTF32_LE + "ab".encode("utf-32-le")
        assert decode(raw) == "ab"


class TestOtherEncodings:
    """Verify that a file that is not UTF-8 reads in the first encoding that fits."""

    def test_refuses_without_encodings(self) -> None:
        with pytest.raises(UnicodeDecodeError):
            decode(b"# caf\xe9\n")

    def test_reads_with_the_first_that_fits(self) -> None:
        raw = "# ウォッチドッグ\n".encode("shift_jis")
        assert decode(raw, ["shift_jis", "cp1252"]) == "# ウォッチドッグ\n"

    def test_skips_an_encoding_that_refuses(self) -> None:
        raw = "# café\n".encode("cp1252")
        assert decode(raw, ["shift_jis", "cp1252"]) == "# café\n"

    def test_raises_the_utf8_error_when_none_fits(self) -> None:
        raw = "# café\n".encode("cp1252")
        with pytest.raises(UnicodeDecodeError) as caught:
            decode(raw, ["shift_jis"])
        assert caught.value.encoding == "utf-8"


class TestTheStartOfAFile:
    @pytest.mark.parametrize(
        "codec", ["utf-8", "utf-8-sig", "utf-16", "utf-32", "shift_jis"]
    )
    def test_a_character_that_the_cut_divides_is_left_out(self, codec: str) -> None:
        text = "\u8a9e\r\n" * 3
        raw = text.encode(codec)

        for end in range(4, len(raw) + 1):
            start = decode(raw[:end], ("shift_jis",), cut=True)
            assert "\u8a9e\n\u8a9e\n\u8a9e\n".startswith(start)
        assert decode(raw, ("shift_jis",), cut=True) == decode(raw, ("shift_jis",))

    def test_a_byte_that_no_encoding_reads_is_still_an_error(self) -> None:
        with pytest.raises(UnicodeDecodeError):
            decode(b"caf\xe9 au lait", cut=True)
        # A whole file ends in no part of a character.
        with pytest.raises(UnicodeDecodeError):
            decode("\u8a9e".encode()[:-1])


class TestCheckEncodings:
    """Verify that a misspelled encoding is named before any file is read."""

    def test_accepts_known_names(self) -> None:
        check_encodings(["cp1252", "shift_jis", "latin-1"])

    def test_names_an_unknown_encoding(self) -> None:
        with pytest.raises(ValueError, match="'shift-jiss'"):
            check_encodings(["cp1252", "shift-jiss"])


class TestStorable:
    """Verify each text that ish keeps is one that UTF-8 can hold."""

    def test_a_text_of_whole_characters_is_the_same_object(self) -> None:
        text = "caf\xe9 \N{ROCKET}"
        assert storable(text) is text

    def test_the_two_halves_of_a_character_join(self) -> None:
        assert storable("go \ud83d\ude80 now") == "go \N{ROCKET} now"

    def test_a_half_with_no_partner_is_marked(self) -> None:
        assert storable("go \ud83d now") == "go \N{REPLACEMENT CHARACTER} now"


class TestSplitLines:
    """Verify that a line breaks at LF alone, as the parsers count it."""

    def test_keeps_the_newline_of_each_line(self) -> None:
        assert split_lines("a\nb\n") == ["a\n", "b\n"]

    def test_keeps_a_last_line_with_no_newline(self) -> None:
        assert split_lines("a\nb") == ["a\n", "b"]

    def test_gives_no_line_for_no_text(self) -> None:
        assert split_lines("") == []

    def test_keeps_an_empty_line(self) -> None:
        assert split_lines("a\n\nb\n") == ["a\n", "\n", "b\n"]

    def test_does_not_break_at_the_other_line_separators(self) -> None:
        text = "a\x0cb\x0bc\x1cd\x1de\x1ef\x85g\u2028h\u2029i\n"
        assert split_lines(text) == [text]


class TestLinesOf:
    """Verify that a few lines of a text read as ``split_lines()`` gives them."""

    @pytest.mark.parametrize("counted", [1, 2, 3, 64])
    @pytest.mark.parametrize(
        "text", ["", "\n", "a", "a\n", "a\nb", "a\n\nbc\n\n", "ab\x0cc\u2028\nd\ne"]
    )
    def test_gives_the_same_lines(self, monkeypatch, text: str, counted: int) -> None:
        monkeypatch.setattr("ish.domain.text._COUNTED", counted)
        lines = split_lines(text)
        for first in range(1, 7):
            for last in range(first - 1, 8):
                expected = "".join(lines[first - 1 : last])
                found = lines_of(text, first, last)
                assert found == (expected if first <= len(lines) else None)


class TestFencedLines:
    """A fenced block runs from its opening fence to the fence that closes it."""

    def test_each_line_of_a_block_is_fenced(self) -> None:
        text = "a\n```sh\nb\n\n```\nc"
        assert fenced_lines(text) == [False, True, True, True, True, False]

    def test_a_block_with_no_close_runs_to_the_end(self) -> None:
        assert fenced_lines("a\n~~~\nb") == [False, True, True]

    def test_only_a_fence_as_long_of_the_same_mark_closes(self) -> None:
        text = "````\n```\n~~~~\n````\nb"
        assert fenced_lines(text) == [True, True, True, True, False]

    def test_a_fence_with_an_info_string_closes_nothing(self) -> None:
        assert fenced_lines("```\n```python\nb") == [True, True, True]

    def test_backticks_in_the_info_string_open_no_block(self) -> None:
        assert fenced_lines("``` a`b\nc") == [False, False]

    def test_a_fence_may_stand_in_as_an_item_of_a_list(self) -> None:
        assert fenced_lines("10. Run:\n    ```\n    a\n    ```\nb") == [
            False,
            True,
            True,
            True,
            False,
        ]

    def test_each_block_names_its_place_and_its_mark(self) -> None:
        text = "a\n~~~~sh\nb\n~~~~\n```\nc"
        assert fences(text) == [
            Fence(2, 15, "~~~~"),
            Fence(16, 21, "```", closed=False),
        ]

    def test_the_lines_read_each_block_once(self, monkeypatch) -> None:
        text = "```\na\n```\nb\n" * 500 + "~~~\n"
        found = _Counted(fences(text))
        monkeypatch.setattr("ish.domain.text.fences", lambda _text: found)

        flags = fenced_lines(text)

        assert flags == [True, True, True, False] * 500 + [True, False]
        # A count of the lines times the blocks is 2,000 times as much.
        assert found.read == len(found)


class _Counted(list[Fence]):
    """A list that counts the items that a reader takes from it."""

    read = 0

    def __iter__(self) -> Iterator[Fence]:
        for item in super().__iter__():
            self.read += 1
            yield item


class TestAFenceInABlockquote:
    """A fence after the ``>`` of a quote is read as markdown-it reads it."""

    CASES = [
        "> ```\n> a [2]\n> ```\nb",
        "> ~~~py\n> a\n>\n> b\n> ~~~\n\nc",
        "> ```\n> a\nb\n> c",
        "> ```\n> a\n```\nb",
        "a\n>> ```\n>> a\n>> ```\n> b",
        "> ```\n> a\n> ````\n> b",
        "> a\n> ```` x\n> ```\n> ````",
    ]

    @pytest.mark.parametrize("text", CASES)
    def test_the_lines_match_markdown_it(self, text: str) -> None:
        from markdown_it import MarkdownIt

        expected = [False] * len(text.split("\n"))
        for token in MarkdownIt().parse(text):
            if token.type == "fence" and token.map:
                first, last = token.map
                expected[first:last] = [True] * (last - first)
        assert fenced_lines(text) == expected

    def test_a_line_with_fewer_markers_ends_the_block(self) -> None:
        text = "> ```\n> a\nb"
        assert fences(text) == [Fence(0, 9, "```", closed=False)]
        assert fenced_lines(text) == [True, True, False]

    def test_the_closing_line_is_in_the_same_quote(self) -> None:
        text = "> ```\n> a\n> ```\nb"
        assert fences(text) == [Fence(0, 15, "```")]

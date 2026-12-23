"""Test the text of a run of lines, and the bound on what definitions repeat."""

from pathlib import Path

import pytest

from ish.adapters.parser import _lines
from ish.adapters.parser._lines import MAX_REPEATS, MAX_TEXT_CHARS, Lines
from ish.adapters.parser.cpp import cpp_parser
from ish.adapters.parser.python import PythonParser
from ish.adapters.parser.systemverilog import systemverilog_parser
from ish.application.ports.parser import ParseError, PastBound

DEPTH = 20

# Definitions that nest, so each holds the lines of the ones inside it.
NESTED = {
    "cpp": (
        cpp_parser,
        "".join(f"namespace n{n} {{\n" for n in range(DEPTH)) + "}\n" * DEPTH,
    ),
    "python": (
        PythonParser,
        "".join(" " * n + f"class C{n}:\n" for n in range(DEPTH))
        + " " * DEPTH
        + "pass\n",
    ),
    "systemverilog": (
        systemverilog_parser,
        "".join(f"module m{n};\n" for n in range(DEPTH)) + "endmodule\n" * DEPTH,
    ),
}

# Definitions that stand on one line, so each has the whole line as its text.
ON_ONE_LINE = {
    "cpp": (cpp_parser, "".join(f"void f{n}() {{}} " for n in range(DEPTH)) + "\n"),
    "systemverilog": (
        systemverilog_parser,
        "".join(f"module m{n}; endmodule " for n in range(DEPTH)) + "\n",
    ),
}


class TestLines:
    def test_a_run_holds_its_first_and_its_last_line(self) -> None:
        lines = Lines("a\nb\nc\n")
        assert lines.text(1, 2) == "a\nb\n"
        assert lines.text(3, 3) == "c\n"
        assert len(lines) == 3

    def test_the_size_of_a_run_is_the_count_of_its_characters(self) -> None:
        lines = Lines("a\nbb\nccc")
        assert lines.size(1, 3) == 8
        assert lines.size(2, 2) == 3

    def test_a_run_past_the_last_line_is_empty(self) -> None:
        lines = Lines("a\n")
        assert lines.size(2, 2) == 0
        assert lines.text(2, 2) == ""

    def test_a_run_asked_for_again_is_the_same_text(self) -> None:
        lines = Lines("a\nb\nc\n")
        assert lines.text(1, 3) is lines.text(1, 3)

    def test_a_run_asked_for_again_is_not_counted_again(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(_lines, "MAX_TEXT_CHARS", 6)
        monkeypatch.setattr(_lines, "MAX_REPEATS", 1)
        lines = Lines("a\nb\nc\n")
        for _ in range(3):
            assert lines.text(1, 3) == "a\nb\nc\n"
        with pytest.raises(ParseError, match="text"):
            lines.text(1, 1)

    def test_a_large_file_may_repeat_its_text(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The bound grows with the file, so no plain large file meets it."""
        monkeypatch.setattr(_lines, "MAX_TEXT_CHARS", 1)
        source = "x\n" * 100
        lines = Lines(source)
        texts = [lines.text(first, 100) for first in range(1, MAX_REPEATS + 1)]
        assert len(texts[-1]) == 2 * (101 - MAX_REPEATS)

    def test_no_real_file_reaches_the_bound(self) -> None:
        """The most that a public file repeats its text is 3.5 times."""
        assert MAX_REPEATS > 4 * 3.5
        assert MAX_TEXT_CHARS > 30 * 1_731_673


class TestDefinitionsThatRepeatTheirLines:
    """Verify that the text of the definitions of one file stops at a bound.

    A definition holds the text of each one inside it. 400 namespaces
    around a body of 20 MB stand for 8 GB of text.
    """

    @pytest.mark.parametrize("language", NESTED)
    def test_a_file_past_the_bound_does_not_parse(
        self, language: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(_lines, "MAX_TEXT_CHARS", 1)
        monkeypatch.setattr(_lines, "MAX_REPEATS", 4)
        build, source = NESTED[language]
        with pytest.raises(PastBound, match="text"):
            build().parse(Path("/p/m"), source)

    @pytest.mark.parametrize("language", NESTED)
    def test_a_file_within_the_bound_keeps_each_chunk(self, language: str) -> None:
        build, source = NESTED[language]
        chunks = build().parse(Path("/p/m"), source)
        assert len(chunks) == DEPTH
        assert chunks[0].text == source

    @pytest.mark.parametrize("language", ON_ONE_LINE)
    def test_the_definitions_of_one_line_share_its_text(self, language: str) -> None:
        """20,000 functions on one line of 330 KB stand for 6.6 GB of text."""
        build, source = ON_ONE_LINE[language]
        chunks = build().parse(Path("/p/m"), source)
        assert len(chunks) == DEPTH
        assert chunks[0].text == source
        assert all(chunk.text is chunks[0].text for chunk in chunks)

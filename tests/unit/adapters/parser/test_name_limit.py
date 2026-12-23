"""Test the bound on the names that the chunks of one file carry."""

from pathlib import Path

import pytest

from ish.adapters.parser import _limits
from ish.adapters.parser._limits import (
    MAX_NAME_CHARS,
    CountLimited,
    Names,
    SizeLimited,
)
from ish.adapters.parser.asciidoc import AsciiDocParser
from ish.adapters.parser.cpp import cpp_parser
from ish.adapters.parser.docx import DocxParser
from ish.adapters.parser.json import json_parser
from ish.adapters.parser.markdown import markdown_parser
from ish.adapters.parser.pdf._blocks import Block, chunks_of
from ish.adapters.parser.python import PythonParser
from ish.adapters.parser.systemverilog import systemverilog_parser
from ish.adapters.parser.yaml import yaml_parser
from ish.application.ports.parser import ParseError
from ish.domain.chunk import Chunk
from tests.unit.adapters.parser import ooxml_files as office

# The bound the tests set, and a name that passes it below 11 chunks.
SMALL = 10_000
LONG = "n" * (SMALL // 10)
MANY = 11

TEXTS = {
    "markdown": (markdown_parser, f"# {LONG}\n" + "## t\n" * MANY),
    "asciidoc": (AsciiDocParser, f"= {LONG}\n" + "== t\n" * MANY),
    "yaml": (yaml_parser, f"title: {LONG}\nitems:\n" + "- {a: 1}\n" * MANY),
    "json": (
        json_parser,
        f'{{"title": "{LONG}", "items": [' + '{"a": 1},\n' * MANY + "{}]}",
    ),
    "cpp": (cpp_parser, f"namespace {LONG} {{\n" + "void f() {}\n" * MANY + "}\n"),
    "systemverilog": (
        systemverilog_parser,
        f"module {LONG};\n" + "initial begin end\n" * MANY + "endmodule\n",
    ),
    "python": (PythonParser, f"class {LONG}:\n" + " def f(self): pass\n" * MANY),
}


@pytest.fixture()
def small(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_limits, "MAX_NAME_CHARS", SMALL)


@pytest.mark.usefixtures("small")
class TestALongNameAboveManyChunks:
    """Verify that the names of one file stop at ``MAX_NAME_CHARS``.

    The name of a chunk carries the names above it. A title of 1 MB over
    20,000 headings stands for 20 GB of names, in a file of 1.1 MB.
    """

    @pytest.mark.parametrize("language", TEXTS)
    def test_the_file_does_not_parse(self, language: str) -> None:
        build, source = TEXTS[language]
        with pytest.raises(ParseError, match="names"):
            build().parse(Path("/p/m"), source)

    @pytest.mark.parametrize("language", TEXTS)
    def test_a_file_within_the_bound_keeps_each_chunk(self, language: str) -> None:
        build, source = TEXTS[language]
        chunks = build().parse(Path("/p/m"), source.replace(LONG, "short"))
        assert len(chunks) >= MANY

    @pytest.mark.parametrize("language", TEXTS)
    def test_the_file_is_one_chunk_with_its_name(self, language: str) -> None:
        build, source = TEXTS[language]
        chunks = CountLimited(SizeLimited(build())).parse(Path("/p/m"), source)
        assert [(c.kind, c.symbol) for c in chunks] == [("file", "m")]

    def test_a_word_document_does_not_parse(self) -> None:
        body = office.para(LONG, "Heading1") + office.para("t", "Heading2") * MANY
        with pytest.raises(ParseError, match="names"):
            DocxParser().parse_bytes(
                Path("/p/m.docx"), office.docx(body, office.HEADINGS)
            )

    def test_a_pdf_does_not_parse(self) -> None:
        blocks = [Block(LONG, 1, 1, level=1), *[Block("t", 1, 1, level=2)] * MANY]
        with pytest.raises(ParseError, match="names"):
            chunks_of(Path("/p/m.pdf"), "pdf", blocks, 8_000)


@pytest.mark.usefixtures("small")
class TestAPieceCarriesTheNameToo:
    """Each piece of a divided chunk is stored with the name of the chunk."""

    def test_the_names_of_the_pieces_count(self) -> None:
        class Fake:
            language = "fake"
            suffixes = frozenset({".fake"})

            def parse(self, path, source):
                text = "line\n" * MANY
                return [Chunk(path, text, "section", "fake", LONG, 1, MANY)]

        with pytest.raises(ParseError, match="names"):
            SizeLimited(Fake(), limit=5).parse(Path("/p/a.fake"), "")


class TestNames:
    def test_the_parts_join_in_order(self) -> None:
        assert Names().join(["a", "b"]) == "a > b"
        assert Names().join(["a", "b"], "::") == "a::b"

    def test_the_names_of_the_largest_real_file_fit(self) -> None:
        """The 895 chunks of one API description hold 65,126 characters of names."""
        assert MAX_NAME_CHARS > 65_126 * 100

    def test_names_up_to_the_limit_pass(self) -> None:
        names = Names()
        names.spend(MAX_NAME_CHARS)
        with pytest.raises(ParseError):
            names.spend(1)

"""Test the bound on the names that the chunks of one file carry."""

import tracemalloc
from pathlib import Path

import pytest

from ish.adapters.parser import _limits
from ish.adapters.parser._limits import (
    LONGEST_NAME,
    MAX_NAME_CHARS,
    CountLimited,
    Names,
    SizeLimited,
    short_name,
)
from ish.adapters.parser.asciidoc import AsciiDocParser
from ish.adapters.parser.cpp import cpp_parser
from ish.adapters.parser.docx import DocxParser
from ish.adapters.parser.json import json_parser
from ish.adapters.parser.markdown import markdown_parser
from ish.adapters.parser.pdf._blocks import Block, chunks_of
from ish.adapters.parser.pptx import PptxParser
from ish.adapters.parser.python import PythonParser
from ish.adapters.parser.systemverilog import systemverilog_parser
from ish.adapters.parser.xlsx import XlsxParser
from ish.adapters.parser.yaml import yaml_parser
from ish.application.ports.parser import ParseError
from ish.domain.chunk import Chunk
from ish.domain.location import CellRange, Section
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


# A name far past the bound on one name.
LONGER = "n" * (3 * LONGEST_NAME)


class TestOneLongName:
    """Verify that each chunk gets a name of at most ``LONGEST_NAME``.

    60 Markdown files of 72 KB, each with a title of 60,000 characters
    above 1,000 headings, are 3.6 GB of names in one index run.
    """

    @pytest.mark.parametrize("language", TEXTS)
    def test_every_chunk_of_the_file_has_the_short_name(self, language: str) -> None:
        build, source = TEXTS[language]
        parser = CountLimited(SizeLimited(build()))
        chunks = parser.parse(Path("/p/m"), source.replace(LONG, LONGER))

        assert len(chunks) >= MANY
        assert max(len(chunk.symbol or "") for chunk in chunks) == LONGEST_NAME
        cut = [c.symbol for c in chunks if len(c.symbol or "") == LONGEST_NAME]
        assert all(symbol.endswith("…") for symbol in cut)

    def test_a_title_of_a_slide_is_cut(self) -> None:
        data = office.pptx([office.shape(LONGER, placeholder="title")])
        parser = CountLimited(SizeLimited(PptxParser()))
        (chunk,) = parser.parse_bytes(Path("/p/m.pptx"), data)
        assert chunk.symbol == "n" * (LONGEST_NAME - 1) + "…"
        assert LONGER in chunk.text

    def test_a_place_holds_the_short_title(self) -> None:
        """A store keeps the place with each piece of a long section."""
        body = office.para(LONGER, "Heading1") + office.para("text")
        document = office.docx(body, office.HEADINGS)
        (section,) = DocxParser().parse_bytes(Path("/p/m.docx"), document)
        assert section.place == Section("1", "n" * (LONGEST_NAME - 1) + "…")

        workbook = office.xlsx([(LONGER, office.row(1, "a") + office.row(2, "b"))])
        (rows,) = XlsxParser().parse_bytes(Path("/p/m.xlsx"), workbook)
        assert rows.place == CellRange("n" * (LONGEST_NAME - 1) + "…", "A1:A2")

    def test_a_name_at_the_bound_stays(self) -> None:
        name = "n" * LONGEST_NAME
        assert short_name(name) == name
        assert Names().join([name]) == name
        assert Names().join(["a", name[:-4]]) == f"a > {name[:-4]}"

    def test_the_longest_real_name_fits(self) -> None:
        """A heading of one README in ten public trees has 751 characters."""
        assert LONGEST_NAME > 751 * 2


class TestNames:
    def test_the_parts_join_in_order(self) -> None:
        assert Names().join(["a", "b"]) == "a > b"
        assert Names().join(["a", "b"], "::") == "a::b"

    def test_a_name_past_the_bound_reads_no_more_parts(self) -> None:
        """A value 300 levels deep can have a key of 2,000 characters at each."""

        def parts():
            yield from ("n" * LONGEST_NAME, "m")
            raise AssertionError("The name was full.")

        assert Names().join(parts()) == "n" * (LONGEST_NAME - 1) + "…"

    def test_the_names_that_the_chunks_keep_count(self) -> None:
        names = Names()
        for _ in range(MAX_NAME_CHARS // LONGEST_NAME):
            names.join([LONGER])
        with pytest.raises(ParseError, match="names of its chunks hold more than"):
            names.join([LONGER])

    def test_the_names_of_the_largest_real_file_fit(self) -> None:
        """The 895 chunks of one API description hold 65,126 characters of names."""
        assert MAX_NAME_CHARS > 65_126 * 100

    def test_names_up_to_the_limit_pass(self) -> None:
        names = Names()
        names.spend(MAX_NAME_CHARS)
        with pytest.raises(ParseError):
            names.spend(1)

    @pytest.mark.parametrize("separator", ["::", " > "])
    @pytest.mark.parametrize("size", [0, 1, 700, LONGEST_NAME, 3 * LONGEST_NAME])
    def test_a_name_below_another_is_the_name_of_all_the_parts(
        self, size: int, separator: str
    ) -> None:
        parts = ["top", *["n" * size] * 6]
        names, above = Names(), None
        for count, name in enumerate(parts, start=1):
            above = names.under(above, name, separator)
            assert above == Names().join(parts[:count], separator)

    def test_the_names_below_a_cut_name_are_one_string(self) -> None:
        names = Names()
        cut = names.under("top", LONGER)
        assert names.under(cut, "a") is cut

    def test_a_name_below_a_cut_name_counts(self) -> None:
        """A store keeps the name of each chunk, also when they are equal."""
        names = Names()
        cut = names.under(None, LONGER)
        names.spend(MAX_NAME_CHARS - 2 * LONGEST_NAME)
        names.under(cut, "a")
        with pytest.raises(ParseError):
            names.under(cut, "a")


@pytest.mark.parametrize(
    ("make", "suffix", "opened", "closed"),
    [
        (cpp_parser, ".cpp", "namespace a{", "}"),
        (systemverilog_parser, ".sv", "class a;", "endclass "),
    ],
)
def test_the_memory_of_nested_definitions_grows_with_the_depth(
    make, suffix: str, opened: str, closed: str
) -> None:
    """A list of the names above each depth took 3.9 GB at a depth of 33,000."""
    parser, path = make(), Path(f"nested{suffix}")
    parser.parse(path, opened + closed)

    def peak(depth: int) -> int:
        source = opened * depth + closed * depth + "\n"
        tracemalloc.start()
        try:
            assert len(parser.parse(path, source)) == depth
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

    assert peak(4_000) < 6 * peak(1_000)

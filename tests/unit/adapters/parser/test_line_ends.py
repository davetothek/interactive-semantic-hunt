"""Verify that every parser counts a line by LF alone.

An editor, ``path:line``, the preview, and a cited range count a line by
LF. A form feed, NEL, and U+2028 are no line end there. So a chunk names
the lines that an LF count gives, and its text is the text of those lines.
"""

from pathlib import Path

import pytest

from ish.adapters.parser import PARSERS
from ish.adapters.parser._limits import SizeLimited
from ish.adapters.parser.asciidoc import AsciiDocParser
from ish.application.files import Files
from ish.domain.chunk import Chunk
from ish.domain.text import split_lines

FF, NEL, LS = "\x0c", "\x85", " "
# A form feed, NEL, and U+2028 on one line. str.splitlines() ends a line
# at each of them.
MARKS = f"x {FF} y {NEL} z {LS} w"


def at_lines(source: str, chunk: Chunk) -> str:
    """Return the text of the lines that *chunk* names, counted by LF."""
    return "".join(split_lines(source)[chunk.start_line - 1 : chunk.end_line])


def parse(language: str, name: str, source: str) -> list[Chunk]:
    return list(PARSERS[language].build().parse(Path(name), source))


def named(chunks: list[Chunk], symbol: str) -> Chunk:
    return next(c for c in chunks if c.symbol == symbol)


class TestAFormFeedNelOrLineSeparatorIsNoLineEnd:
    """Number and cut each chunk by LF, after a line that holds the three."""

    def test_python(self) -> None:
        source = f"def a():\n    pass\n# {MARKS}\ndef b():\n    return 1\n"
        chunks = parse("python", "a.py", source)
        assert named(chunks, "b").start_line == 4
        assert named(chunks, "b").text == "def b():\n    return 1\n"
        for chunk in chunks:
            assert chunk.text == at_lines(source, chunk)

    @pytest.mark.parametrize("name", ["a.c", "a.cpp"])
    def test_c_and_cpp(self, name: str) -> None:
        source = (
            f"int a(void) {{ return 0; }}\n/* {MARKS} */\n\n"
            "int b(void)\n{\n  return 1;\n}\n"
        )
        chunks = parse("cpp", name, source)
        assert named(chunks, "b").start_line == 4
        assert named(chunks, "b").text == "int b(void)\n{\n  return 1;\n}\n"
        for chunk in chunks:
            assert chunk.text == at_lines(source, chunk)

    def test_systemverilog(self) -> None:
        source = (
            f"module a;\nendmodule\n// {MARKS}\n\nmodule b;\n  wire w;\nendmodule\n"
        )
        chunks = parse("systemverilog", "a.sv", source)
        assert named(chunks, "b").start_line == 5
        assert named(chunks, "b").text == "module b;\n  wire w;\nendmodule\n"
        for chunk in chunks:
            assert chunk.text == at_lines(source, chunk)

    def test_markdown(self) -> None:
        source = f"# Top\n\nText {MARKS} end\n\n## B\n\nBody of b.\n"
        chunks = parse("markdown", "a.md", source)
        assert [(c.symbol, c.start_line, c.end_line) for c in chunks] == [
            ("Top", 1, 4),
            ("Top > B", 5, 7),
        ]
        for chunk in chunks:
            assert chunk.text == at_lines(source, chunk)

    def test_asciidoc(self) -> None:
        source = f"= Top\n\nText {MARKS} end\n\n== B\n\nBody of b.\n"
        chunks = parse("asciidoc", "a.adoc", source)
        assert [(c.symbol, c.start_line, c.end_line) for c in chunks] == [
            ("Top", 1, 4),
            ("Top > B", 5, 7),
        ]
        for chunk in chunks:
            assert chunk.text == at_lines(source, chunk)

    def test_yaml(self) -> None:
        # PyYAML refuses a form feed, and ends a comment at NEL or U+2028.
        # A quoted value holds both.
        source = f'- name: a\n  note: "x {LS} y {NEL} z"\n- name: b\n  v: 1\n'
        chunks = parse("yaml", "a.yaml", source)
        assert named(chunks, "a > b").start_line == 3
        assert named(chunks, "a > b").text == "- name: b\n  v: 1\n"
        for chunk in chunks:
            assert chunk.text == at_lines(source, chunk)

    def test_json(self) -> None:
        # JSON allows no form feed outside a string, and none raw inside one.
        source = (
            f'[\n  {{"name": "a", "note": "x {NEL} y {LS} z"}},\n'
            '  {"name": "b", "v": 1}\n]\n'
        )
        chunks = parse("json", "a.json", source)
        assert named(chunks, "a > b").start_line == 3
        assert named(chunks, "a > b").text == '  {"name": "b", "v": 1}\n'
        for chunk in chunks:
            assert chunk.text == at_lines(source, chunk)

    def test_the_pieces_of_a_large_chunk(self) -> None:
        body = "".join(f"line {n} {MARKS}\n" for n in range(20))
        source = "\n" * 9 + body
        whole = Chunk(
            path=Path("a.fake"),
            text=body,
            kind="struct",
            language="fake",
            symbol="big",
            start_line=10,
            end_line=29,
        )

        class Fake:
            language = "fake"
            suffixes = frozenset({".fake"})

            def parse(self, path: Path, source: str) -> list[Chunk]:
                return [whole]

        pieces = SizeLimited(Fake(), limit=100).parse(Path("a.fake"), source)
        assert len(pieces) > 1
        assert pieces[0].start_line == 10 and pieces[-1].end_line == 29
        for piece in pieces:
            assert piece.text == at_lines(source, piece)


class TestAnAsciiDocIncludeCountsByLf:
    """Select the lines of an include, and find its tables, by LF."""

    def test_lines_of_an_include_count_by_lf(self, tmp_path: Path) -> None:
        (tmp_path / "part.adoc").write_text(
            f"one {MARKS}\ntwo\nthree\n", encoding="utf-8"
        )
        doc = tmp_path / "d.adoc"
        doc.write_text(
            f"= Doc\n\n// {MARKS}\n\n== Part\ninclude::part.adoc[lines=2]\n",
            encoding="utf-8",
        )
        parser = AsciiDocParser()
        parser.files = Files()
        chunks = list(parser.parse(doc, doc.read_text(encoding="utf-8")))
        part = named(chunks, "Doc > Part")
        assert (part.start_line, part.end_line) == (5, 6)
        assert part.text == "== Part\ntwo\n"

    def test_a_table_after_the_marks_keeps_its_lines(self, tmp_path: Path) -> None:
        source = (
            f"= Doc\n{MARKS}\n"
            + "prose line\n" * 7
            + f"|===\n|A |B\n\n|1 {MARKS} |2\n|===\n"
        )
        doc = tmp_path / "d.adoc"
        doc.write_text(source, encoding="utf-8")
        parser = AsciiDocParser()
        parser.limit = 100
        chunks = list(parser.parse(doc, doc.read_text(encoding="utf-8")))
        table = next(c for c in chunks if "|A |B" in c.text)
        assert (table.start_line, table.end_line) == (10, 14)
        for chunk in chunks:
            assert chunk.text == at_lines(source, chunk)

    def test_an_included_table_opens_each_piece_with_its_head(
        self, tmp_path: Path
    ) -> None:
        # By LF, "|===" after a form feed on one line is no delimiter, so
        # the table stays open to its last row.
        rows = "".join(f"|row{n} |value{n} {FF}|===\n" for n in range(30))
        (tmp_path / "rows.adoc").write_text(rows, encoding="utf-8")
        doc = tmp_path / "d.adoc"
        doc.write_text(
            "= Doc\n\n== Regs\n[options=header]\n|===\n|Name |Value\n\n"
            + "".join(f"include::rows.adoc[lines={n + 1}]\n" for n in range(30))
            + "|===\n"
        )
        parser = AsciiDocParser()
        parser.files = Files()
        parser.limit = 200
        chunks = [
            c
            for c in parser.parse(doc, doc.read_text(encoding="utf-8"))
            if c.symbol == "Doc > Regs"
        ]
        assert len(chunks) > 1
        for chunk in chunks[1:]:
            assert chunk.text.startswith("[options=header]\n|===\n|Name |Value\n\n")

    def test_a_prefetch_reads_an_include_by_lf(self) -> None:
        # By LF, "include::" after a form feed on one line is no directive.
        top = Path("/specs/d.adoc")

        class Reader:
            def __init__(self) -> None:
                self.prefetched: list[list[Path]] = []

            def read_bytes(self, path: Path) -> bytes:
                return f"= Doc\n\nx {FF}include::p.adoc[]\n".encode()

            def version(self, path: Path) -> object:
                return 1

            def prefetch(self, paths: list[Path]) -> None:
                self.prefetched.append(list(paths))

        reader = Reader()
        parser = AsciiDocParser()
        parser.files = reader
        parser.prefetch([top])
        assert reader.prefetched == []

    def test_a_block_title_holds_its_whole_line(self) -> None:
        source = f"= Doc\n\n.Title {MARKS}\nBody.\n"
        (chunk,) = parse("asciidoc", "a.adoc", source)
        assert chunk.text == at_lines(source, chunk).replace(".Title", "Title")

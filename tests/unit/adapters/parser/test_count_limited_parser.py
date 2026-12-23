"""Test the wrapper that reads a file of thousands of chunks as one."""

import json
import logging
from dataclasses import replace
from pathlib import Path

import pytest

from ish.adapters.parser import _limits
from ish.adapters.parser._limits import (
    DEFAULT_MAX_CHUNKS,
    CountLimited,
    SizeLimited,
)
from ish.adapters.parser.json import json_parser
from ish.application.ports.parser import ParseError, PastBound, one_chunk
from ish.domain.chunk import Chunk


class Fake:
    """Yield one chunk per line, as a generated register map does."""

    language = "json"
    suffixes = frozenset({".json"})

    def parse(self, path, source):
        return [
            Chunk(
                path=path,
                text=line,
                kind="entry",
                language="json",
                symbol=f"reg{n}",
                start_line=n,
                end_line=n,
            )
            for n, line in enumerate(source.splitlines(), 1)
        ]


PATH = Path("/p/register_map.json")


def parse(lines: int, limit: int = 10, head: int = 100):
    source = "".join(f"line {n}\n" for n in range(1, lines + 1))
    return CountLimited(Fake(), limit=limit, head=head).parse(PATH, source), source


class TestPassesThrough:
    def test_a_file_within_the_limit_is_untouched(self) -> None:
        chunks, _source = parse(10)
        assert len(chunks) == 10

    def test_the_identity_of_the_parser_is_kept(self) -> None:
        wrapped = CountLimited(Fake())
        assert wrapped.language == "json"
        assert wrapped.suffixes == frozenset({".json"})

    def test_the_default_is_above_the_largest_hand_written_file(self) -> None:
        """A header split into 374 pieces. The register map yielded 32,768."""
        assert 374 < DEFAULT_MAX_CHUNKS < 32_768


class TestAGeneratedFileCostsOneChunk:
    """Verify a file of thousands of chunks is read as one.

    One 26.3 MB JSON register map produced 32,768 chunks in 76 s, hours
    of embedding for text nobody searches by meaning.
    """

    def test_one_chunk_stands_for_the_file(self) -> None:
        chunks, _source = parse(11)
        assert len(chunks) == 1
        assert chunks[0].kind == "file"
        assert chunks[0].symbol == "register_map.json"
        assert chunks[0].language == "json"

    def test_the_chunk_holds_the_head_of_the_file(self) -> None:
        chunks, source = parse(50, head=100)
        assert chunks[0].text == source[:100]
        assert chunks[0].start_line == 1
        assert chunks[0].end_line == source[:100].count("\n") + 1

    def test_a_head_that_ends_on_a_line_counts_its_lines(self) -> None:
        chunks, _source = parse(50, head=len("line 1\nline 2\n"))
        assert chunks[0].end_line == 2

    def test_the_file_is_reported_once(self, caplog) -> None:
        with caplog.at_level(logging.WARNING):
            parse(11)
        said = [r.message for r in caplog.records if "max_chunks" in r.message]
        assert len(said) == 1
        assert "register_map.json yields 11 chunks" in said[0]
        assert "Exclude it, or raise the limit" in said[0]

    def test_a_limit_below_one_still_keeps_one(self) -> None:
        chunks, _source = parse(3, limit=0)
        assert len(chunks) == 1


class OnOneLine(Fake):
    """Yield chunks that each hold the whole source, as definitions on one line do."""

    def parse(self, path, source):
        return [replace(c, text=source) for c in super().parse(path, "f\n" * 8)]


class TestChunksThatRepeatOneText:
    """Verify that a file whose chunks repeat its text is read as one chunk.

    900 functions on one line of 10 MB share that line, and an index run
    reads it once for the name of each function, 9 GB of text.
    """

    def test_one_chunk_stands_for_the_file(
        self, monkeypatch: pytest.MonkeyPatch, caplog
    ) -> None:
        monkeypatch.setattr(_limits, "MAX_SHARED_CHARS", 3_999)
        with caplog.at_level(logging.WARNING):
            chunks = CountLimited(OnOneLine(), head=100).parse(PATH, "x" * 500)
        assert [(c.symbol, c.text) for c in chunks] == [(PATH.name, "x" * 100)]
        assert len(caplog.records) == 1
        assert "register_map.json yields 8 chunks of 4000 characters" in caplog.text

    def test_a_file_within_the_bound_keeps_each_chunk(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(_limits, "MAX_SHARED_CHARS", 4_000)
        chunks = CountLimited(OnOneLine()).parse(PATH, "x" * 500)
        assert len(chunks) == 8


class TestASearchIndexOnOneLine:
    """Verify that a generated index of pages keeps the name of each page.

    MkDocs writes the pages of a site as one line of JSON. One of 113,667
    bytes gives 612 chunks, which share 69.6 million characters.
    """

    def test_each_value_keeps_its_chunk(self) -> None:
        pages = [
            {"location": f"page-{n}/", "text": "word " * 100, "title": f"Page {n}"}
            for n in range(204)
        ]
        source = json.dumps({"config": {"lang": ["en"]}, "docs": pages})
        assert "\n" not in source
        parser = CountLimited(SizeLimited(json_parser()))
        chunks = parser.parse(Path("/p/search_index.json"), source)
        assert len(chunks) == 613
        assert sum(len(chunk.text) for chunk in chunks) > 64 * 1024 * 1024
        assert "search_index > docs > Page 7 > text" in {c.symbol for c in chunks}


class TestIncludedTablesDoNotCount:
    """A specification of 39 sections and 900 includes yielded 1,005 chunks.

    966 were tables its includes brought in. Counted whole, it read as
    generated, and the whole specification was indexed as one chunk.
    """

    class Spec:
        language = "asciidoc"
        suffixes = frozenset({".adoc"})

        def __init__(self, sections: int, tables: int) -> None:
            self.sections, self.tables = sections, tables

        def parse(self, path, source):
            def chunk(kind: str, n: int) -> Chunk:
                return Chunk(path, f"text {n}", kind, "asciidoc", f"s{n}", n, n)

            own = [chunk("section", n) for n in range(1, self.sections + 1)]
            included = [chunk("table", n) for n in range(1, self.tables + 1)]
            return own + included

    def test_tables_beyond_the_limit_keep_the_file_whole(self) -> None:
        chunks = CountLimited(self.Spec(39, 966), limit=1000).parse(
            Path("/p/spec.adoc"), "= Spec\n"
        )
        assert len(chunks) == 1005

    def test_own_sections_beyond_the_limit_still_collapse(self, caplog) -> None:
        with caplog.at_level(logging.WARNING):
            chunks = CountLimited(self.Spec(11, 0), limit=10).parse(
                Path("/p/spec.adoc"), "= Spec\n"
            )
        assert [c.kind for c in chunks] == ["file"]
        assert "yields 11 chunks" in caplog.text

    def test_the_warning_counts_own_chunks_only(self, caplog) -> None:
        with caplog.at_level(logging.WARNING):
            CountLimited(self.Spec(11, 500), limit=10).parse(
                Path("/p/spec.adoc"), "= Spec\n"
            )
        assert "yields 11 chunks" in caplog.text

    def test_tables_past_ten_times_the_limit_collapse(self, caplog) -> None:
        """One small document can include one part ten thousand times."""
        parser = CountLimited(self.Spec(3, 101), limit=10)
        with caplog.at_level(logging.WARNING):
            chunks = parser.parse(Path("/p/spec.adoc"), "= Spec\n")
        assert [(c.kind, c.symbol) for c in chunks] == [("file", "spec.adoc")]
        assert "yields 101 table chunks" in caplog.text
        assert "10 times max_chunks=10" in caplog.text
        assert len(caplog.records) == 1

    def test_tables_at_ten_times_the_limit_stay(self, caplog) -> None:
        with caplog.at_level(logging.WARNING):
            chunks = CountLimited(self.Spec(3, 100), limit=10).parse(
                Path("/p/spec.adoc"), "= Spec\n"
            )
        assert len(chunks) == 103
        assert not caplog.records

    def test_the_parser_marks_included_tables_with_the_kind_not_counted(
        self, tmp_path: Path
    ) -> None:
        from ish.adapters.parser._limits import INCLUDED_KIND
        from ish.adapters.parser.asciidoc import AsciiDocParser
        from ish.application.files import Files

        rows = "".join(f"|REG{n} |0x{n:04x} |a register\n" for n in range(40))
        (tmp_path / "rows.adoc").write_text(rows)
        doc = tmp_path / "d.adoc"
        doc.write_text("= Doc\n\nProse.\n\n|===\ninclude::rows.adoc[]\n|===\n")
        parser = AsciiDocParser()
        parser.files = Files()
        kinds = {c.kind for c in parser.parse(doc, doc.read_text())}
        assert INCLUDED_KIND in kinds


class Binary(Fake):
    """Read the bytes of a file, as an Office parser does."""

    binary = True

    def parse_bytes(self, path, data):
        return self.parse(path, data.decode())


class TestAFileThatIsNotText:
    """Verify a binary file of too many chunks is also read as one."""

    def test_the_wrapper_reads_bytes_when_its_parser_does(self) -> None:
        assert CountLimited(Binary()).binary is True
        assert CountLimited(Fake()).binary is False

    def test_only_a_text_has_one_chunk_to_give(self) -> None:
        """A file too large to read has the head of a text, or nothing."""
        path = Path("large.x")
        chunk = one_chunk(CountLimited(Fake(), head=3), path, "a\nb\nc\n")
        assert chunk is not None
        assert (chunk.kind, chunk.symbol, chunk.text) == ("file", "large.x", "a\nb")
        assert one_chunk(CountLimited(Binary()), path, "a\n") is None
        assert one_chunk(Fake(), path, "a\n") is None

    def test_a_binary_file_within_the_limit_is_untouched(self) -> None:
        data = b"line 1\nline 2\n"
        chunks = CountLimited(Binary(), limit=10).parse_bytes(PATH, data)
        assert [c.symbol for c in chunks] == ["reg1", "reg2"]

    def test_a_binary_file_over_the_limit_is_its_head(self) -> None:
        data = "".join(f"line {n}\n" for n in range(1, 21)).encode()
        (chunk,) = CountLimited(Binary(), limit=10, head=20).parse_bytes(PATH, data)
        assert chunk.text == "line 1line 2line 3li"


class Costly(Fake):
    """Stop at a bound, as a parser does for a text that costs too much."""

    error: type[ParseError] = PastBound

    def parse(self, path, source):
        raise self.error("The names are too long")

    def parse_bytes(self, path, data):
        return self.parse(path, "")


class TestATextTooLongToParse:
    """Verify that no parser reads a text past ``MAX_SOURCE_CHARS``.

    A parser takes many times the memory of its text.
    """

    @pytest.fixture(autouse=True)
    def _short(self, monkeypatch) -> None:
        monkeypatch.setattr(_limits, "MAX_SOURCE_CHARS", 8)

    def test_one_chunk_stands_for_the_file(self, caplog) -> None:
        unasked = Costly()
        unasked.error = AssertionError
        with caplog.at_level(logging.WARNING):
            (chunk,) = CountLimited(unasked, head=3).parse(PATH, "one\ntwo\n\n")
        assert (chunk.kind, chunk.symbol, chunk.text) == ("file", PATH.name, "one")
        (record,) = caplog.records
        assert "9 characters" in record.message

    def test_a_text_at_the_bound_is_parsed(self) -> None:
        chunks = CountLimited(Fake()).parse(PATH, "one\ntwo\n")
        assert len(chunks) == 2


class TestATextPastABoundKeepsItsName:
    """Verify that a text its parser stops at a bound is read as one chunk.

    Refused, the file has no chunk, and no search finds its name.
    """

    def test_one_chunk_stands_for_the_file(self) -> None:
        (chunk,) = CountLimited(Costly(), head=6).parse(PATH, "one\ntwo\nthree\n")
        assert (chunk.kind, chunk.symbol) == ("file", PATH.name)
        assert (chunk.text, chunk.start_line, chunk.end_line) == ("one\ntw", 1, 2)

    def test_one_warning_names_the_cause(self, caplog) -> None:
        with caplog.at_level(logging.WARNING):
            CountLimited(Costly()).parse(PATH, "one\n")
        (record,) = caplog.records
        assert "The names are too long" in record.message
        assert PATH.name in record.message

    def test_a_broken_text_stays_a_failure(self) -> None:
        broken = Costly()
        broken.error = ParseError
        with pytest.raises(ParseError, match="too long"):
            CountLimited(broken).parse(PATH, "one\n")

    def test_a_file_that_is_not_text_stays_a_failure(self) -> None:
        costly = Costly()
        costly.binary = True
        with pytest.raises(PastBound):
            CountLimited(costly).parse_bytes(PATH, b"one")
        with pytest.raises(PastBound):
            CountLimited(costly).parse(PATH, "")


class Ahead(Fake):
    """Note each prefetch, as a parser that reads other files does."""

    def __init__(self) -> None:
        self.asked: list[list[Path]] = []

    def prefetch(self, paths) -> None:
        self.asked.append(list(paths))


class TestAPrefetchReachesTheParser:
    """Verify the wrapper passes a prefetch to a parser that offers one."""

    def test_a_parser_with_a_prefetch_gets_it(self) -> None:
        inner = Ahead()
        CountLimited(inner).prefetch([PATH])
        assert inner.asked == [[PATH]]

    def test_a_parser_without_one_is_left_alone(self) -> None:
        CountLimited(Fake()).prefetch([PATH])


class Placed(Fake):
    """Read the text at a place, as the PDF parser does."""

    def read_place(self, path, data, place) -> str:
        return f"{path.name} {data!r} {place}"


class TestAReadOfAPlaceReachesTheParser:
    """The answer reader asks the wrapper for the text at the place of a chunk."""

    def test_a_parser_that_reads_a_place_answers(self) -> None:
        inner = Placed.__new__(Placed)
        found = CountLimited(inner).read_place(Path("/p/a.pdf"), b"x", "here")
        assert found == "a.pdf b'x' here"

    def test_a_parser_without_one_has_no_text(self) -> None:
        assert CountLimited(Fake()).read_place(Path("/p/a.pdf"), b"x", "here") is None


class Slow(Fake):
    """A parser whose parse of one file can take long."""

    slow = True


class TestTheSlowHintReachesTheScan:
    """Verify the count cap passes on whether the parser is slow."""

    def test_a_slow_parser_stays_slow(self) -> None:
        assert CountLimited(Slow()).slow is True
        assert CountLimited(Fake()).slow is False

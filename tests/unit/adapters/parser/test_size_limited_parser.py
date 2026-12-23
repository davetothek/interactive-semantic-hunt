"""Test the wrapper that keeps a chunk inside the embedding window."""

from dataclasses import replace
from pathlib import Path

import pytest

from ish.adapters.parser import _limits
from ish.adapters.parser._limits import (
    DEFAULT_CONTEXT_TOKENS,
    MAX_CHUNK_CHARS,
    MAX_PIECES,
    CountLimited,
    SizeLimited,
    chars_for,
)
from ish.adapters.parser.cpp import cpp_parser
from ish.domain.chunk import Chunk


class Fake:
    """Return whatever chunks it was given."""

    language = "fake"
    suffixes = frozenset({".fake"})

    def __init__(self, chunks) -> None:
        self._chunks = chunks

    def parse(self, path, source):
        return self._chunks


def chunk(text: str, start: int = 1, symbol: str = "big") -> Chunk:
    return Chunk(
        path=Path("/p/a.fake"),
        text=text,
        kind="struct",
        language="fake",
        symbol=symbol,
        start_line=start,
        end_line=start + text.count("\n"),
    )


def parse(chunks, limit: int = 100):
    return SizeLimited(Fake(chunks), limit=limit).parse(Path("/p/a.fake"), "")


class TestPassesThrough:
    def test_a_small_chunk_is_untouched(self) -> None:
        one = chunk("line\n" * 3)
        assert parse([one]) == [one]

    def test_the_identity_of_the_parser_is_kept(self) -> None:
        wrapped = SizeLimited(Fake([]))
        assert wrapped.language == "fake"
        assert wrapped.suffixes == frozenset({".fake"})

    def test_nothing_in_nothing_out(self) -> None:
        assert parse([]) == []


class TestSplitting:
    def test_a_large_chunk_is_divided(self) -> None:
        pieces = parse([chunk("0123456789\n" * 30)], limit=100)
        assert len(pieces) > 1

    def test_every_piece_fits(self) -> None:
        pieces = parse([chunk("0123456789\n" * 100)], limit=100)
        assert pieces
        assert all(len(p.text) <= 100 for p in pieces)

    def test_no_text_is_lost(self) -> None:
        source = "".join(f"line {i}\n" for i in range(200))
        pieces = parse([chunk(source)], limit=100)
        assert "".join(p.text for p in pieces) == source

    def test_the_line_ranges_are_contiguous(self) -> None:
        source = "".join(f"line {i}\n" for i in range(200))
        pieces = parse([chunk(source, start=10)], limit=100)
        assert pieces[0].start_line == 10
        for before, after in zip(pieces, pieces[1:], strict=False):
            assert before.end_line + 1 == after.start_line

    def test_the_last_line_is_the_last_line(self) -> None:
        source = "".join(f"line {i}\n" for i in range(200))
        pieces = parse([chunk(source, start=1)], limit=100)
        assert pieces[-1].end_line == 200

    def test_the_symbol_travels_with_each_piece(self) -> None:
        """Each piece still belongs to the definition it came from."""
        pieces = parse([chunk("0123456789\n" * 50, symbol="tagS_BIG")], limit=100)
        assert {p.symbol for p in pieces} == {"tagS_BIG"}
        assert {p.kind for p in pieces} == {"struct"}

    def test_a_single_line_longer_than_the_window_stands_alone(self) -> None:
        """Breaking mid-token would garble it, so let it be."""
        pieces = parse([chunk("y" * 500 + "\n")], limit=100)
        assert len(pieces) == 1
        assert len(pieces[0].text) == 501

    def test_a_long_line_does_not_swallow_its_neighbours(self) -> None:
        source = "short\n" + "y" * 500 + "\n" + "short\n"
        pieces = parse([chunk(source)], limit=100)
        assert "".join(p.text for p in pieces) == source
        assert len(pieces) == 3


class TestChunksThatShareOneText:
    """Verify that chunks with one text are divided once.

    Definitions on one line share the text of that line. 20,000 of them
    on a line of 330 KB took 6.6 GB when each was divided on its own.
    """

    def test_one_long_line_keeps_one_text(self) -> None:
        text = "y" * 500 + "\n"
        pieces = parse([chunk(text, symbol=f"f{n}") for n in range(20)])
        assert [p.symbol for p in pieces] == [f"f{n}" for n in range(20)]
        assert {id(p.text) for p in pieces} == {id(pieces[0].text)}

    def test_the_pieces_of_one_text_are_shared(self) -> None:
        text = "0123456789\n" * 30
        pieces = parse([chunk(text, symbol=f"f{n}") for n in range(20)])
        first = [p.text for p in pieces if p.symbol == "f0"]
        assert "".join(first) == text
        assert {id(p.text) for p in pieces} == {id(piece) for piece in first}

    def test_each_chunk_keeps_its_own_lines(self) -> None:
        """Two regions of a file can hold the same text."""
        text = "0123456789\n" * 30
        pieces = parse([chunk(text, 1, "a"), chunk(text, 101, "b")])
        ends = {
            symbol: (min(p.start_line for p in own), max(p.end_line for p in own))
            for symbol in ("a", "b")
            for own in [[p for p in pieces if p.symbol == symbol]]
        }
        assert ends == {"a": (1, 30), "b": (101, 130)}


class TestDefinitionsThatShareManyLines:
    """Verify that the pieces of one file stop where they are made.

    30,000 namespaces with no name around 500 long lines, 4.3 MB, became 15
    million pieces, 2.8 GB, before the limit of the count read them.
    """

    LINES = "y" * 90 + "\n"

    @pytest.fixture()
    def made(self, monkeypatch: pytest.MonkeyPatch) -> list[Chunk]:
        """Set a bound of 12 pieces, and return the pieces that are made."""
        monkeypatch.setattr(_limits, "MAX_PIECES", 12)
        piece, made = SizeLimited._piece, []

        def recorded(*args) -> Chunk:
            made.append(piece(*args))
            return made[-1]

        monkeypatch.setattr(SizeLimited, "_piece", staticmethod(recorded))
        return made

    def _parse(self, depth: int, *, max_chunks: int) -> list[Chunk]:
        """Parse *depth* namespaces around three long lines."""
        body = "namespace{" * depth + "\n" + self.LINES * 2 + "}" * depth + "\n"
        parser = CountLimited(SizeLimited(cpp_parser(), limit=100), limit=max_chunks)
        return list(parser.parse(Path("a.cpp"), body))

    def test_a_file_past_the_bound_is_one_chunk(
        self, made: list[Chunk], caplog: pytest.LogCaptureFixture
    ) -> None:
        chunks = self._parse(100, max_chunks=1_000)
        assert [(c.kind, c.symbol) for c in chunks] == [("file", "a.cpp")]
        assert len(made) <= 12
        assert [r.getMessage() for r in caplog.records] == [
            "a.cpp is indexed as one chunk. Its long definitions divide into "
            "more than 12 chunks."
        ]

    def test_a_higher_limit_gets_every_piece_up_to_the_bound(
        self, made: list[Chunk]
    ) -> None:
        assert [c.symbol for c in self._parse(4, max_chunks=12)] == [None] * 12
        assert len(made) == 12

    def test_the_largest_generated_file_fits(self) -> None:
        """A register map of 26.3 MB gives 32,768 chunks."""
        assert MAX_PIECES > 32_768 * 10


class TestTheWindow:
    def test_the_default_is_the_context_the_backend_serves(self) -> None:
        """2048 tokens is what Ollama gives an embedding model."""
        assert MAX_CHUNK_CHARS == 8_000

    @pytest.mark.parametrize("size", [8_001, 50_000, 3_000_000])
    def test_nothing_survives_the_wrapper_oversized(self, size: int) -> None:
        pieces = parse([chunk("ab\n" * (size // 3))], limit=MAX_CHUNK_CHARS)
        assert all(len(p.text) <= MAX_CHUNK_CHARS for p in pieces)


class TestTheWindowScalesTheCap:
    """Verify a wider window reads more of each chunk."""

    def test_the_default_window_is_the_measured_cap(self) -> None:
        assert chars_for(DEFAULT_CONTEXT_TOKENS) == MAX_CHUNK_CHARS

    def test_nomic_at_its_full_window_reads_four_times_as_much(self) -> None:
        assert chars_for(8192) == 32_000

    def test_the_settings_default_is_the_measured_window(self) -> None:
        from ish.settings import Settings

        assert Settings().context_tokens == DEFAULT_CONTEXT_TOKENS


class Binary(Fake):
    """Read the bytes of a file, as an Office parser does."""

    binary = True

    def parse_bytes(self, path, data):
        self.data = data
        return self._chunks


class TestAFileThatIsNotText:
    """Verify a binary parser keeps its bytes and its places through the cap."""

    def test_the_wrapper_reads_bytes_when_its_parser_does(self) -> None:
        assert SizeLimited(Binary([])).binary is True
        assert SizeLimited(Fake([])).binary is False

    def test_the_bytes_reach_the_parser_and_a_large_chunk_divides(self) -> None:
        from ish.domain.location import SlideRange

        big = replace(chunk("line\n" * 50), place=SlideRange(4, 4))
        inner = Binary([big])
        pieces = SizeLimited(inner, limit=100).parse_bytes(Path("/p/a.pptx"), b"PK")
        assert inner.data == b"PK"
        assert len(pieces) > 1
        assert {piece.place for piece in pieces} == {SlideRange(4, 4)}


class Ahead(Fake):
    """Note each prefetch, as a parser that reads other files does."""

    def __init__(self) -> None:
        super().__init__([])
        self.asked: list[list[Path]] = []

    def prefetch(self, paths) -> None:
        self.asked.append(list(paths))


class TestAPrefetchReachesTheParser:
    """Verify the wrapper passes a prefetch to a parser that offers one."""

    def test_a_parser_with_a_prefetch_gets_it(self) -> None:
        inner = Ahead()
        SizeLimited(inner).prefetch([Path("/p/a.fake")])
        assert inner.asked == [[Path("/p/a.fake")]]

    def test_a_parser_without_one_is_left_alone(self) -> None:
        SizeLimited(Fake([])).prefetch([Path("/p/a.fake")])


class Placed(Fake):
    """Read the text at a place, as the PDF parser does."""

    def read_place(self, path, data, place) -> str:
        return f"{path.name} {data!r} {place}"


class TestAReadOfAPlaceReachesTheParser:
    """The answer reader asks the wrapper for the text at the place of a chunk."""

    def test_a_parser_that_reads_a_place_answers(self) -> None:
        inner = Placed.__new__(Placed)
        found = SizeLimited(inner).read_place(Path("/p/a.pdf"), b"x", "here")
        assert found == "a.pdf b'x' here"

    def test_a_parser_without_one_has_no_text(self) -> None:
        assert SizeLimited(Fake([])).read_place(Path("/p/a.pdf"), b"x", "here") is None


class Slow(Fake):
    """A parser whose parse of one file can take long."""

    slow = True


class TestTheSlowHintReachesTheScan:
    """Verify the cap passes on whether the parser is slow."""

    def test_a_slow_parser_stays_slow(self) -> None:
        assert SizeLimited(Slow([])).slow is True
        assert SizeLimited(Fake([])).slow is False

    def test_the_hint_follows_the_parser(self) -> None:
        """A parser whose reader changes after the wrap is read as it is now."""
        inner = Fake([])
        wrapped = SizeLimited(inner)
        inner.slow = True
        assert wrapped.slow is True

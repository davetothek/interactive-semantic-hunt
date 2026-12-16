"""Test the Parser protocol contract."""

from collections.abc import Sequence
from pathlib import Path

from ish.application.ports.parser import Parser
from ish.domain.chunk import Chunk


class FakeParser:
    """Minimal implementation that satisfies the Parser protocol."""

    language = "python"
    suffixes = frozenset({".py"})

    def parse(self, path: Path, source: str) -> Sequence[Chunk]:
        """Return a single dummy chunk for any input."""
        return [
            Chunk(
                path=path,
                text=source,
                kind="module",
                language="python",
                symbol=None,
                start_line=1,
                end_line=1,
            )
        ]


class TestParserProtocol:
    """Verify that the Parser protocol accepts conforming implementations."""

    def test_fake_parser_is_instance(self) -> None:
        """Confirm structural subtyping works at runtime."""
        assert isinstance(FakeParser(), Parser)

    def test_fake_parser_returns_chunks(self) -> None:
        parser: Parser = FakeParser()
        chunks = parser.parse(Path("test.py"), "x = 1")
        assert len(chunks) == 1
        assert chunks[0].kind == "module"

    def test_fake_parser_preserves_path(self) -> None:
        parser: Parser = FakeParser()
        path = Path("src/foo.py")
        chunks = parser.parse(path, "pass")
        assert chunks[0].path == path

    def test_fake_parser_preserves_source(self) -> None:
        parser: Parser = FakeParser()
        source = "def f(): pass"
        chunks = parser.parse(Path("f.py"), source)
        assert chunks[0].text == source


class TestBinaryParser:
    """Verify a parser declares whether it reads bytes."""

    class Bytes(FakeParser):
        binary = True

        def parse_bytes(self, path: Path, data: bytes) -> Sequence[Chunk]:
            return self.parse(path, data.decode())

    def test_a_parser_that_reads_bytes_satisfies_the_port(self) -> None:
        from ish.application.ports.parser import BinaryParser, is_binary

        assert isinstance(self.Bytes(), BinaryParser)
        assert is_binary(self.Bytes())

    def test_a_text_parser_is_not_binary(self) -> None:
        from ish.application.ports.parser import is_binary

        assert not is_binary(FakeParser())


class TestSlowParser:
    """Verify a parser may say that a parse of one file can take long."""

    class Slow(FakeParser):
        slow = True

    def test_a_parser_that_sets_slow_is_slow(self) -> None:
        from ish.application.ports.parser import Parser, is_slow

        assert isinstance(self.Slow(), Parser)
        assert is_slow(self.Slow())

    def test_a_parser_with_no_hint_is_not_slow(self) -> None:
        from ish.application.ports.parser import is_slow

        assert not is_slow(FakeParser())

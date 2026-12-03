"""Define the Parser port.

The application depends on this protocol. Concrete adapters implement it.
"""

from collections.abc import Sequence
from pathlib import Path
from typing import Protocol, runtime_checkable

from ish.domain.chunk import Chunk


class ParseError(Exception):
    """Raise when a source file cannot be parsed.

    Adapters wrap their native failure (for example ``SyntaxError``)
    in this type so the application stays free of parser internals.
    """


@runtime_checkable
class Parser(Protocol):
    """Accept source text and produce Chunk objects.

    Any concrete parser adapter must satisfy this interface.
    """

    language: str
    """Name of the language this parser reads. Identifies the parser."""

    suffixes: frozenset[str]
    """File suffixes this parser accepts, with the leading dot."""

    def parse(self, path: Path, source: str) -> Sequence[Chunk]:
        """Parse *source* from *path* and return the extracted chunks.

        Raise ``ParseError`` when *source* cannot be parsed.
        """
        ...


@runtime_checkable
class BinaryParser(Parser, Protocol):
    """Accept the bytes of a file that is not text, such as a Word document.

    A binary parser sets ``binary`` to True. A reader that has the bytes,
    such as the scan, calls ``parse_bytes()``. ``parse()`` reads the file
    at *path* itself and ignores *source*, for a caller that has only the
    path.
    """

    binary: bool
    """True for a parser that reads the bytes of a file."""

    def parse_bytes(self, path: Path, data: bytes) -> Sequence[Chunk]:
        """Parse *data*, the bytes of *path*, and return the extracted chunks.

        Raise ``ParseError`` when *data* cannot be parsed.
        """
        ...


def is_binary(parser: Parser) -> bool:
    """Return True when *parser* reads the bytes of a file, not its text."""
    return bool(getattr(parser, "binary", False))

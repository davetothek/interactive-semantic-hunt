"""Define the Parser port.

The application depends on this protocol. Concrete adapters implement it.
"""

from collections.abc import Sequence
from pathlib import Path
from typing import Protocol, runtime_checkable

from ish.domain.chunk import Chunk

# The most bytes of one file that ish reads. The whole file is in memory
# while a parser reads it, and a sparse file names more bytes than any
# machine holds. No file of ten public trees holds 7 MB.
MAX_FILE_BYTES = 256 * 1024**2

# The most bytes of one text file that a parser reads. UTF-8 and UTF-16
# write a character in at most four bytes, so a larger file holds more
# characters than a parser reads, `MAX_SOURCE_CHARS`. One wide character
# makes a text take four bytes for each character, so refuse the file by
# its size, before it is decoded.
MAX_TEXT_BYTES = 64 * 1024**2


class ParseError(Exception):
    """Raise when a source file cannot be parsed.

    Adapters wrap their native failure (for example ``SyntaxError``)
    in this type so the application stays free of parser internals.
    """


class PastBound(ParseError):
    """Raise when a text costs its parser more than the parser may spend.

    The parser could read more of the file, so the file is not broken.
    The wrapper that caps the count of chunks then indexes a text file as
    one chunk with the name of the file, so a search still finds it. A
    file that is not text has no head to show, and stays a failure.
    """


class ParserUnavailable(Exception):
    """Raise when a parser cannot run here now, whatever the file holds.

    A missing extra, or a model that did not download, is no fault of
    the file. The scan does not mark the file as read, so the next
    refresh reads it again.
    """


@runtime_checkable
class Parser(Protocol):
    """Accept source text and produce Chunk objects.

    Any concrete parser adapter must satisfy this interface.

    A parser may also set ``slow`` to True when a parse of one file can
    take many seconds, such as docling on a PDF. An index run then
    writes the files it parsed before it starts such a parse. A parser
    that does not set ``slow`` is not slow. Read it with ``is_slow()``.

    A parser of text may also offer ``whole(path, source)``, which gives
    the one chunk of a file that is too large to read, from the start of
    its text. Call it with ``one_chunk()``.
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


@runtime_checkable
class FileReader(Protocol):
    """Read a file other than the one being parsed, such as an AsciiDoc include.

    A parser that reads other files takes a reader in a ``files``
    attribute, so a tree from a source reads its includes from there.
    Such a parser can also offer ``prefetch(paths)``, which gets the files
    that a parse of *paths* reads, in as few requests as the reader can.
    """

    def read_bytes(self, path: Path) -> bytes:
        """Return the content of *path*. Raise ``OSError`` when it cannot."""
        ...

    def version(self, path: Path) -> object:
        """Return a value that changes when *path* changes, or None when unknown.

        Raise ``OSError`` when the file is not there.
        """
        ...

    def prefetch(self, paths: Sequence[Path]) -> None:
        """Get the files at *paths* before the reads that ask for them.

        A reader of a file on the disk does nothing. Raise no error: a
        read of a file that the prefetch did not get fails as it does
        with no prefetch.
        """
        ...


def is_binary(parser: Parser) -> bool:
    """Return True when *parser* reads the bytes of a file, not its text."""
    return bool(getattr(parser, "binary", False))


def is_slow(parser: Parser) -> bool:
    """Return True when a parse of one file by *parser* can take many seconds."""
    return bool(getattr(parser, "slow", False))


def one_chunk(parser: Parser, path: Path, source: str) -> Chunk | None:
    """Return the one chunk of the file at *path*, or None without one.

    *source* is the start of its text. A parser of bytes has no text to
    show, so it gives None.
    """
    whole = getattr(parser, "whole", None)
    return None if whole is None or is_binary(parser) else whole(path, source)

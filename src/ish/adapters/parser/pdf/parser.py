"""Read a PDF as its sections and its tables.

``pdf_parser`` chooses how a PDF is read:

- ``text`` reads the text of each page with pypdfium2, in about 2 ms a
  page. A table reads row by row, with no cells.
- ``docling`` reads the layout with the docling models, in seconds a
  page, and finds each table with its cells. It needs the ``pdf`` extra.

Both take the sections from the outline of the PDF when it has one.
Without one, ``text`` makes a chunk of each page, and ``docling`` takes
the numbered headings it finds. A section is a ``section`` chunk with
the pages it covers, and a docling table is a ``table`` chunk of its
own, in Markdown. See ``_blocks.py``, ``_text.py``, and ``_docling.py``.

Both readers run in a child process within limits, ``_convert.py``,
because a small PDF can expand to gigabytes as it is read. The document
docling made is kept by the hash of the PDF, ``_kept.py``, so a second
read of the same bytes converts nothing. A parser that answers a
question converts nothing at all: with no kept document, the text of
the pages of a chunk stands in, through ``read_place()``.
"""

import logging
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from ish.adapters.parser._limits import MAX_CHUNK_CHARS
from ish.adapters.parser._ooxml import read_file
from ish.application.ports.parser import ParseError, ParserUnavailable
from ish.domain.chunk import Chunk
from ish.domain.location import Location, PageRange

log = logging.getLogger(__name__)

TEXT = "text"
DOCLING = "docling"
PDF_PARSERS = (TEXT, DOCLING)
"""The values of the ``pdf_parser`` option. The first is the default."""

BACKOFF_SECONDS = 3_600
"""How long a reader rests after a failure of the environment.

``ish daemon`` refreshes every 30 s, and each refresh would start one
child for each PDF, only to meet the same missing model again.
"""


class Outages:
    """When each reader may run again in this process, and what was said.

    Parsers are built again for each refresh, so the state lives here,
    once for the process.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._until: dict[str, tuple[float, str]] = {}
        self._said: set[str] = set()

    def resting(self, mode: str) -> bool:
        """Return True while the reader *mode* rests after a failure."""
        until, _message = self._until.get(mode, (0.0, ""))
        return self._clock() < until

    def check(self, mode: str) -> None:
        """Raise ``ParserUnavailable`` while the reader *mode* rests."""
        if self.resting(mode):
            raise ParserUnavailable(self._until[mode][1])

    def failed(self, mode: str, error: Exception) -> None:
        """Let the reader *mode* rest for ``BACKOFF_SECONDS`` after *error*."""
        self._until[mode] = (self._clock() + BACKOFF_SECONDS, str(error))

    def warn(self, error: Exception) -> None:
        """Say *error* at WARNING, once in this process."""
        message = str(error)
        if message not in self._said:
            self._said.add(message)
            log.warning("%s PDF files wait for a later refresh.", message)


OUTAGES = Outages()


class PdfParser:
    """Read a PDF as one chunk for each section, and one for each table."""

    language = "pdf"
    suffixes = frozenset({".pdf"})
    binary = True

    def __init__(self) -> None:
        self.limit = MAX_CHUNK_CHARS
        self.pdf_parser = TEXT
        # The documents docling made, or None to keep none. The
        # composition root sets it.
        self.kept: Any = None
        # False for a parser that answers a question: a conversion takes
        # minutes, and a question must not wait for one.
        self.converts = True

    @property
    def slow(self) -> bool:
        """Return True when the parser converts with docling, 2 to 3 s a page.

        The text reader reads 46 pages in 0.157 s. A parse that defers
        the PDF and converts nothing is not slow either: the ``pdf``
        extra is missing, or the docling reader rests after a failure.
        A PDF with a kept docling document reads in 0.026 s, but the
        hint holds for every PDF. An index run then writes its pending
        files before such a PDF, which costs at most one more write
        transaction.
        """
        if self.pdf_parser != DOCLING or not self.converts:
            return False
        from ish.adapters.parser.pdf._convert import docling_installed

        return docling_installed() and not OUTAGES.resting(DOCLING)

    def parse(self, path: Path, source: str) -> Sequence[Chunk]:
        """Read the file at *path*. A PDF is not text, so *source* is unused."""
        return self.parse_bytes(path, read_file(path))

    def parse_bytes(self, path: Path, data: bytes) -> Sequence[Chunk]:
        """Return a chunk for each section and each table of the PDF in *data*.

        Raise ``ParseError`` for a document that cannot be read, and
        ``ParserUnavailable`` when the reader cannot run here now.
        """
        from ish.adapters.parser.pdf._blocks import OutlineEntry, chunks_of
        from ish.adapters.parser.pdf._convert import DocumentFailed
        from ish.adapters.parser.pdf._text import page_chunks, text_blocks

        try:
            if self.pdf_parser == DOCLING:
                from ish.adapters.parser.pdf._docling import blocks_from

                found = self._docling(path, data)
                entries = [OutlineEntry(*entry) for entry in found["outline"]]
                blocks = blocks_from(found["document"], entries)
            else:
                found = self._text(data)
                entries = [OutlineEntry(*entry) for entry in found["outline"]]
                if not entries:
                    return page_chunks(
                        path, self.language, found["labels"], found["pages"]
                    )
                blocks = text_blocks(found["pages"], entries)
        except DocumentFailed as exc:
            log.warning("%s: %s", path, exc)
            raise
        except ParserUnavailable as exc:
            OUTAGES.warn(exc)
            raise
        return chunks_of(path, self.language, blocks, self.limit)

    def read_place(self, path: Path, data: bytes, place: Location) -> str | None:
        """Return the text of the pages *place* names, read with the text reader.

        Return None for a place that is no range of pages.
        """
        if not isinstance(place, PageRange):
            return None
        pages = self._text(data)["pages"]
        return "\n".join(pages[place.start - 1 : place.end]) + "\n"

    def _text(self, data: bytes) -> dict[str, Any]:
        """Return the outline, the labels, and the text of each page of *data*."""
        from ish.adapters.parser.pdf._convert import TEXT_LIMITS

        return _payload(_read(TEXT, data, TEXT_LIMITS))

    def _docling(self, path: Path, data: bytes) -> dict[str, Any]:
        """Return the outline and the docling document of *data*.

        Take the kept document when there is one. Convert the PDF only
        when this parser converts. One that does not answers a question, so
        it also records nothing about the document that it reads.
        """
        import hashlib

        from ish.adapters.parser.pdf._convert import DOCLING_LIMITS

        digest = hashlib.sha256(data).hexdigest()
        raw = None
        if self.kept is not None:
            raw = (
                self.kept.claim(path, digest)
                if self.converts
                else self.kept.load(digest)
            )
        if raw is None:
            if not self.converts:
                log.debug(
                    "No kept docling document of %s. Its pages read as text.", path
                )
                raise ParseError(f"No kept docling document of {path}.")
            raw = _read(DOCLING, data, DOCLING_LIMITS)
            if self.kept is not None:
                self.kept.keep(path, digest, raw)
        found = _payload(raw)
        if not isinstance(found.get("document"), dict):
            raise ParseError("The docling document holds no document.")
        return found


def _read(mode: str, data: bytes, limits: Any) -> bytes:
    """Read *data* with the reader *mode* in its child, unless the reader rests.

    After a failure of the environment the reader rests, so the rest of
    the run, and the runs of the next ``BACKOFF_SECONDS``, start no child.
    """
    from ish.adapters.parser.pdf import _convert

    OUTAGES.check(mode)
    try:
        return _convert.read(mode, data, limits)
    except _convert.ChildFailed as exc:
        OUTAGES.failed(mode, exc)
        raise


def _payload(raw: bytes) -> dict[str, Any]:
    """Return the JSON object the child wrote, or raise ``ParseError``."""
    import json

    try:
        found = json.loads(raw)
    except ValueError as exc:
        raise ParseError(f"The reader did not write JSON: {exc}") from exc
    if not isinstance(found, dict):
        raise ParseError("The reader did not write a JSON object.")
    return found

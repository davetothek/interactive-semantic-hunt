"""Define the Chunk value object — the sole domain model."""

from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path

from ish.domain.location import LineRange, Location


@dataclass(frozen=True, slots=True)
class Chunk:
    """Represent one named code region extracted from a source file.

    Freeze the instance so domain objects stay immutable across layers.
    Use slots to keep memory tight when scanning large trees.

    Attributes:
        path: Absolute path to the source file that contains this chunk.
        text: Raw source text of the chunk, including leading indentation.
        kind: Structural category (e.g. "function", "class", "method").
        language: Source language of the chunk (e.g. "python", "asciidoc").
        symbol: Qualified name of the definition, or None for anonymous chunks.
        start_line: First line of the chunk in the source file (1-based).
        end_line: Last line of the chunk in the source file (1-based, inclusive).
        place: Where the chunk sits in a file that has no lines, such as a
            slide of a deck. None for a file that is read in lines.

    A file that has no lines still numbers its chunks in lines: the lines
    of the text its parser makes of it. The numbers order the chunks and
    tell the pieces of one chunk apart. ``place`` is what a person sees.
    """

    path: Path
    text: str
    kind: str
    language: str
    symbol: str | None
    start_line: int
    end_line: int
    place: Location | None = None

    @property
    def identity(self) -> tuple[int, int, str, str | None]:
        """Return what tells the chunk from the others of its file.

        The lines alone do not. Two parsers can number the text of a PDF in
        their own way, and each then gives another chunk at the same lines.
        """
        return self.start_line, self.end_line, self.kind, self.symbol

    @property
    def location(self) -> Location:
        """Return where the chunk sits in its file.

        Return the place of a chunk of a file that has no lines. Derive
        it from the line fields otherwise, so the stored form of a chunk
        stays the same for every file that is read in lines.
        """
        if self.place is not None:
            return self.place
        return LineRange(self.start_line, self.end_line)

    def is_document(self, documents: Collection[str]) -> bool:
        """Return True for a chunk of a document that is not text, such as a PDF.

        *documents* names each language whose parser reads such a file.
        Decide by the language, because a document of more chunks than
        ``max_chunks`` is one chunk with lines and no place. A chunk with
        a place, such as a page, has no lines either.
        """
        return self.language in documents or self.place is not None

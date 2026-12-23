"""Keep a chunk inside what the embedding model can read, and a file
inside what an index can afford.

An embedding model reads a fixed number of tokens and drops the rest
without saying so, which makes a large chunk mostly unsearchable while
looking indexed. Measured on one firmware tree: 158 chunks held 9 million
characters past the window, 53 percent of all the C and C++ text.

A file that yields thousands of chunks is generated. One 26.3 MB JSON
register map produced 32,768 chunks, hours of embedding for text nobody
searches by meaning.

Wrap a parser rather than teaching each one, so every language gets the
same treatment and a plugin gets it without asking.
"""

import logging
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import replace
from pathlib import Path

from ish.application.ports.parser import MAX_TEXT_BYTES, PastBound
from ish.domain.chunk import Chunk
from ish.domain.location import Location
from ish.domain.text import split_lines

log = logging.getLogger(__name__)

# The window Ollama serves an embedding model by default, in tokens.
DEFAULT_CONTEXT_TOKENS = 2_048

# Roughly the text that window holds. A chunk longer than this is read
# only as far as the window reaches.
MAX_CHUNK_CHARS = 8_000

# How long the name of a chunk, or a title in its place, may be. A title
# can be as long as its file, and the store, the text to embed, and a
# picker hold the name of each chunk. The longest name in ten public trees
# has 751 characters.
LONGEST_NAME = 2_000

# How many characters of names the chunks of one file may carry. A name
# holds the names above it, so a long title repeats in each chunk below
# it. A file of values that nest deep has more names than text. Of 8,315
# files of eight public trees, the most is 65,126 characters.
MAX_NAME_CHARS = 64 * 1024 * 1024

# How many characters of one text a parser reads. A parser takes many times
# the memory of its text, about 100 bytes for each character of a text of
# empty lines. The longest text in ten public trees has 3.4 million. A
# file of `MAX_TEXT_BYTES` holds at least this many.
MAX_SOURCE_CHARS = MAX_TEXT_BYTES // 4

# How many pieces the long chunks of one file may become. Definitions that
# share their lines multiply them, and a piece takes about 190 bytes.
# `max_chunks` counts the pieces once they exist, so this bound is also the
# most that a higher `max_chunks` can get. The largest generated file
# measured gives 32,768 chunks.
MAX_PIECES = 1_000_000


# The end of a name that is cut.
_CUT = "…"


def short_name(name: str) -> str:
    """Return *name* cut to ``LONGEST_NAME`` characters, with a mark at a cut."""
    return name if len(name) <= LONGEST_NAME else name[: LONGEST_NAME - 1] + _CUT


class Names:
    """Count the names of one file, and stop past ``MAX_NAME_CHARS``."""

    def __init__(self) -> None:
        self._left = MAX_NAME_CHARS

    def join(self, parts: Iterable[str], separator: str = " > ") -> str:
        """Return *parts* as one name of at most ``LONGEST_NAME`` characters.

        Read no more of the parts than the name keeps. A part can be as
        long as the file, and each chunk below it asks for it again.
        """
        held: list[str] = []
        size = -len(separator)
        for part in parts:
            held.append(part[: LONGEST_NAME + 1])
            size += len(separator) + len(held[-1])
            if size > LONGEST_NAME:
                break
        name = short_name(separator.join(held))
        self.spend(len(name))
        return name

    def under(self, above: str | None, name: str, separator: str = " > ") -> str:
        """Return *name* below *above*, the joined names above it, or alone.

        Give each definition the joined name above it, not a list of the
        names. A list for each depth holds as many names as the square of
        the depth. A joined name stops at ``LONGEST_NAME``, and every name
        below a cut one is that same string.
        """
        if above is None:
            return self.join([name], separator)
        if len(above) == LONGEST_NAME and above.endswith(_CUT):
            self.spend(LONGEST_NAME)
            return above
        return self.join([above, name], separator)

    def spend(self, size: int) -> None:
        """Count *size* characters, or raise ``PastBound`` past the limit."""
        self._left -= size
        if self._left < 0:
            raise PastBound(
                f"The names of its chunks hold more than {MAX_NAME_CHARS} characters"
            )


def chars_for(context_tokens: int) -> int:
    """Return the chunk cap for a model that reads *context_tokens*.

    Scale the measured cap for the default window, so a model given
    8192 tokens reads about four times the text of one given 2048.
    """
    return round(context_tokens * MAX_CHUNK_CHARS / DEFAULT_CONTEXT_TOKENS)


class SizeLimited:
    """Split any chunk a parser returns that the model cannot read whole.

    Divide on line boundaries so a piece stays readable, and keep the
    symbol, because each piece still belongs to the definition it came
    from. The line range tells the pieces apart.

    Cut a name past ``LONGEST_NAME``, so no parser and no plugin gives a
    longer one to the store.
    """

    def __init__(self, inner, limit: int = MAX_CHUNK_CHARS) -> None:
        self._inner = inner
        self._limit = limit
        self.language = inner.language
        self.suffixes = inner.suffixes
        self.binary = getattr(inner, "binary", False)

    @property
    def slow(self) -> bool:
        """Return True when a parse of one file by the parser can take many seconds."""
        return bool(getattr(self._inner, "slow", False))

    def parse(self, path: Path, source: str) -> Sequence[Chunk]:
        """Parse, then divide whatever came back too large to read."""
        return self._fit(path, self._inner.parse(path, source))

    def parse_bytes(self, path: Path, data: bytes) -> Sequence[Chunk]:
        """Parse a binary file, then divide whatever came back too large."""
        return self._fit(path, self._inner.parse_bytes(path, data))

    def prefetch(self, paths: Sequence[Path]) -> None:
        """Let the parser get the files that a parse of *paths* reads, if it can."""
        ahead = getattr(self._inner, "prefetch", None)
        if ahead is not None:
            ahead(paths)

    def read_place(self, path: Path, data: bytes, place: Location) -> str | None:
        """Return the text the parser reads at *place* of *data*, if it can."""
        reader = getattr(self._inner, "read_place", None)
        return None if reader is None else reader(path, data, place)

    def _fit(self, path: Path, chunks: Sequence[Chunk]) -> list[Chunk]:
        out: list[Chunk] = []
        names = Names()
        made = 0
        # The pieces of each text. The definitions on one line share the
        # text of that line, so divide it once and share its pieces.
        divided: dict[str, list[tuple[str, int]]] = {}
        for chunk in chunks:
            if chunk.symbol and len(chunk.symbol) > LONGEST_NAME:
                chunk = replace(chunk, symbol=short_name(chunk.symbol))
            if len(chunk.text) <= self._limit:
                names.spend(len(chunk.symbol or ""))
                out.append(chunk)
                continue
            pieces = divided.get(chunk.text)
            if pieces is None:
                pieces = divided[chunk.text] = list(self._divide(chunk.text))
            made += len(pieces)
            if made > MAX_PIECES:
                raise PastBound(
                    f"Its long definitions divide into more than {MAX_PIECES:,} chunks"
                )
            # A store keeps the name with each piece.
            names.spend(len(chunk.symbol or "") * len(pieces))
            log.debug(
                "%s: %s holds %d characters, split into %d",
                path,
                chunk.symbol,
                len(chunk.text),
                len(pieces),
            )
            start = chunk.start_line
            for text, count in pieces:
                out.append(self._piece(chunk, text, start, count))
                start += count
        return out

    def _divide(self, text: str) -> Iterator[tuple[str, int]]:
        """Yield *text* as pieces that each fit the window, with their line counts."""
        held: list[str] = []
        size = 0

        for line in split_lines(text):
            # A single line longer than the window cannot be divided on a
            # boundary, so let it stand alone and be read as far as it
            # reaches. Breaking mid-token would only garble it.
            if size and size + len(line) > self._limit:
                yield "".join(held), len(held)
                held, size = [], 0
            held.append(line)
            size += len(line)

        if held:
            yield "".join(held), len(held)

    @staticmethod
    def _piece(chunk: Chunk, text: str, start: int, count: int) -> Chunk:
        """Build the piece of *chunk* that holds *text*, *count* lines from *start*.

        Keep the place of the chunk. A piece of a slide is on that slide.
        """
        return Chunk(
            path=chunk.path,
            text=text,
            kind=chunk.kind,
            language=chunk.language,
            symbol=chunk.symbol,
            start_line=start,
            end_line=start + count - 1,
            place=chunk.place,
        )


# The kind of chunk an included file brings into a document. It does not
# count toward a file's own chunks. It has a bound of its own, this many
# times the bound of those, because one document can include the same part
# ten thousand times. One real specification has 966 with a limit of 1,000.
INCLUDED_KIND = "table"
INCLUDED_TIMES = 10

# How many chunks one file may yield before it is read as generated.
# The largest hand-written file measured, a header, split into 374
# pieces. The generated register map yielded 32,768.
DEFAULT_MAX_CHUNKS = 1_000

# How many characters the own chunks of one file may have together, when
# they share the text of one line. An index run holds that text once, and
# reads it for the name of each chunk, about 1.7 seconds at this bound.
# A MkDocs search index of 113,667 bytes on one line has 69.6 million.
MAX_SHARED_CHARS = 1024 * 1024 * 1024


class CountLimited:
    """Index a file that yields too many chunks as one chunk instead.

    Keep the head of the file under the file's own name, so a query
    that names the file still finds it, and say so once. Wrap outside
    ``SizeLimited``, so a large definition divided into pieces is
    counted as the pieces it became.

    Count a file's own chunks, not the ``table`` chunks its includes
    bring in. A hand-written specification of 39 sections and 900
    includes yields about a thousand chunks, and it is not generated.
    The ``table`` chunks may number ``INCLUDED_TIMES`` the limit.

    Do the same for a file whose own chunks have more than
    ``MAX_SHARED_CHARS`` together. The definitions on one line share the
    text of that line, but an index run reads it again for each name.

    Do the same for a text of more than ``MAX_SOURCE_CHARS``, with no
    parse, and for a text that its parser stops at a bound of its own,
    which ``PastBound`` reports.
    """

    def __init__(
        self,
        inner,
        limit: int = DEFAULT_MAX_CHUNKS,
        head: int = MAX_CHUNK_CHARS,
    ) -> None:
        self._inner = inner
        self._limit = max(1, limit)
        self._head = head
        self.language = inner.language
        self.suffixes = inner.suffixes
        self.binary = getattr(inner, "binary", False)

    @property
    def slow(self) -> bool:
        """Return True when a parse of one file by the parser can take many seconds."""
        return bool(getattr(self._inner, "slow", False))

    def parse(self, path: Path, source: str) -> Sequence[Chunk]:
        """Parse, and collapse a file that yields more than the limit."""
        try:
            if len(source) > MAX_SOURCE_CHARS:
                raise PastBound(
                    f"The text has {len(source):,} characters, and a parser "
                    f"reads at most {MAX_SOURCE_CHARS:,}"
                )
            chunks = self._inner.parse(path, source)
        except PastBound as exc:
            if self.binary:
                raise
            log.warning("%s is indexed as one chunk. %s.", path, exc)
            return [self.whole(path, source)]
        return self._collapse(path, chunks, source)

    def parse_bytes(self, path: Path, data: bytes) -> Sequence[Chunk]:
        """Parse a binary file, and collapse it when it yields more than the limit.

        The head of a binary file is the head of the text its chunks hold.
        """
        chunks = self._inner.parse_bytes(path, data)
        return self._collapse(path, chunks, "".join(c.text for c in chunks))

    def prefetch(self, paths: Sequence[Path]) -> None:
        """Let the parser get the files that a parse of *paths* reads, if it can."""
        ahead = getattr(self._inner, "prefetch", None)
        if ahead is not None:
            ahead(paths)

    def read_place(self, path: Path, data: bytes, place: Location) -> str | None:
        """Return the text the parser reads at *place* of *data*, if it can."""
        reader = getattr(self._inner, "read_place", None)
        return None if reader is None else reader(path, data, place)

    def _collapse(
        self, path: Path, chunks: Sequence[Chunk], source: str
    ) -> Sequence[Chunk]:
        own = [len(c.text) for c in chunks if c.kind != INCLUDED_KIND]
        if len(own) > self._limit:
            log.warning(
                "%s yields %d chunks, more than max_chunks=%d, so it is "
                "indexed as one chunk. A file that large is generated. "
                "Exclude it, or raise the limit.",
                path,
                len(own),
                self._limit,
            )
        elif len(chunks) - len(own) > INCLUDED_TIMES * self._limit:
            log.warning(
                "%s yields %d table chunks, more than %d times max_chunks=%d, "
                "so it is indexed as one chunk. Its includes bring in too "
                "many parts. Exclude it, or raise the limit.",
                path,
                len(chunks) - len(own),
                INCLUDED_TIMES,
                self._limit,
            )
        elif sum(own) > MAX_SHARED_CHARS:
            log.warning(
                "%s yields %d chunks of %d characters from a file of %d, "
                "because many definitions share its long lines, so it is "
                "indexed as one chunk. A file like that is generated. "
                "Exclude it.",
                path,
                len(own),
                sum(own),
                len(source),
            )
        else:
            return chunks
        return [self.whole(path, source)]

    def whole(self, path: Path, source: str) -> Chunk:
        """Return the one chunk of a file: its name, and the head of its text."""
        text = source[: self._head]
        return Chunk(
            path=path,
            text=text,
            kind="file",
            language=self.language,
            symbol=path.name,
            start_line=1,
            end_line=max(1, text.count("\n") + (0 if text.endswith("\n") else 1)),
        )

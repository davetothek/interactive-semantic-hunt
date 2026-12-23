"""Read the outline and the text of a PDF with pypdfium2.

pypdfium2 gives the text of a page in reading order, and a table row by
row with no cells. It reads a page in about 2 ms.

With an outline, each entry starts a section where its title shows on
its page. A title is found by its letters and digits alone, so a
missing dot or a lost ligature still matches. An entry whose title the
page does not show starts at the top of its page. With no outline, each
page is a ``page`` chunk: the headings of plain text cannot be told from
a caption or a running header.
"""

import re
from array import array
from bisect import bisect_left
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from ish.adapters.parser._ooxml import Rendering
from ish.adapters.parser.pdf._blocks import Block, OutlineEntry
from ish.application.ports.parser import ParseError
from ish.domain.chunk import Chunk
from ish.domain.location import PageRange

_CONTROL = re.compile("[\\x00-\\x08\\x0b-\\x1f\\ufffe\\uffff]")

_LIGATURE = frozenset("fil")
"""The letters a lost ligature drops after an ``f``: fi, fl, ff, ffi."""

MAX_SEARCHED = 512 * 1024 * 1024
"""How many letters the search for the titles of one outline may pass.

It protects the time of a run from a page of megabytes that thousands of
entries open. An outline of 20,000 entries on pages of 3,000 letters
passes 60 million at most.
"""


def outline(document: Any) -> list[OutlineEntry]:
    """Return the entries of the outline of *document* that open a page, in order.

    Leave out an entry that opens no page, and an entry that opens a
    page before the entry above it, so the sections stay in page order.
    """
    entries: list[OutlineEntry] = []
    last = 0
    for item in document.get_toc():
        dest = item.get_dest()
        index = dest.get_index() if dest is not None else None
        title = " ".join((item.get_title() or "").split())
        if index is None or not title or index + 1 < last:
            continue
        last = index + 1
        entries.append(OutlineEntry(item.level + 1, title, last))
    return entries


def page_texts(document: Any) -> list[str]:
    """Return the text of each page: its lines stripped, blank lines left out."""
    texts: list[str] = []
    for index in range(len(document)):
        page = document[index]
        textpage = page.get_textpage()
        try:
            raw = textpage.get_text_range()
        finally:
            textpage.close()
            page.close()
        texts.append(clean(raw))
    return texts


def clean(raw: str) -> str:
    """Return *raw* with one line ending, no control characters, no blank lines."""
    text = _CONTROL.sub("", raw.replace("\r\n", "\n").replace("\r", "\n"))
    return "\n".join(line.strip() for line in text.split("\n") if line.strip())


def text_blocks(texts: Sequence[str], entries: Sequence[OutlineEntry]) -> list[Block]:
    """Return a heading for each outline entry, and the text between them by page."""
    blocks: list[Block] = []
    titles = Titles(texts)
    page, offset = 0, 0
    for entry in entries:
        index = entry.page - 1
        if index >= len(texts):
            continue
        start = offset if index == page else 0
        found = titles.find(entry.title, index, start)
        cut, after = found if found else (start, start)
        blocks.extend(_between(texts, (page, offset), (index, cut)))
        blocks.append(Block(entry.title, entry.page, entry.page, level=entry.level))
        page, offset = index, after
    blocks.extend(_between(texts, (page, offset), (len(texts), 0)))
    return blocks


def _between(
    texts: Sequence[str], start: tuple[int, int], end: tuple[int, int]
) -> Iterator[Block]:
    """Yield the text from *start* to *end*, a page and an offset each, by page."""
    (page, offset), (last, cut) = start, end
    while page <= last and page < len(texts):
        text = texts[page][offset : cut if page == last else None].strip()
        if text:
            yield Block(text, page + 1, page + 1)
        page, offset = page + 1, 0


class Titles:
    """Find the titles of an outline on the pages of one PDF.

    Compare letters and digits alone, without case, and read an ``f``
    and the letters a ligature drops after it as one ``f``. Fold a page
    once and keep it for the next title, because many entries can open
    one page. ``outline()`` gives the entries in page order, so one kept
    page is enough.
    """

    def __init__(self, texts: Sequence[str]) -> None:
        self._texts = texts
        self._index = -1
        self._letters = ""
        self._offsets = array("Q")
        self._searched = 0

    def find(self, title: str, index: int, start: int = 0) -> tuple[int, int] | None:
        """Return where *title* starts and ends on page *index*, from *start*, or None.

        The end takes the marks after the last letter on its line. Raise
        ``ParseError`` when the titles pass more than ``MAX_SEARCHED``
        letters.
        """
        wanted = folded(title)
        if not wanted:
            return None
        text = self._texts[index]
        first = self._first(index, start)
        found = self._letters.find(wanted, first)
        last = found + len(wanted)
        self._count((last if found >= 0 else len(self._letters)) - first)
        if found < 0:
            return None
        end = self._offsets[last - 1] + 1
        # Take the marks that close the title on its line, such as a ")".
        while end < len(text) and text[end] != "\n" and not text[end].isalnum():
            end += 1
        return self._offsets[found], end

    def _first(self, index: int, start: int) -> int:
        """Return the place among the kept letters where a fold from *start* starts.

        A fold drops the letters of a ligature after an ``f``. When that
        ``f`` stands before *start*, a fold from *start* keeps them. Fold
        them again then, up to the next letter that both folds keep.
        """
        text = self._texts[index]
        if index != self._index:
            self._index, self._letters, self._offsets = index, "", array("Q")
            self._keep(_folded(text, 0, len(text)), 0)
        first = bisect_left(self._offsets, start)
        if first == 0 or self._letters[first - 1] != "f":
            return first
        rest = self._offsets[first:]
        self._count(len(rest))
        self._keep(_head(text, start, rest[0] if rest else len(text)), first)
        return 0

    def _keep(self, head: Iterator[tuple[str, int]], first: int) -> None:
        """Keep the letters of *head*, then the kept ones from *first*."""
        letters: list[str] = []
        offsets = array("Q")
        for letter, at in head:
            letters.append(letter)
            offsets.append(at)
        self._letters = "".join(letters) + self._letters[first:]
        self._offsets = offsets + self._offsets[first:]

    def _count(self, letters: int) -> None:
        """Count *letters* that a search passes, and stop past the limit."""
        self._searched += letters
        if self._searched > MAX_SEARCHED:
            raise ParseError(
                f"The outline searches more than {MAX_SEARCHED} letters for its titles."
            )


def folded(text: str) -> str:
    """Return *text* folded as ``Titles`` compares it."""
    return "".join(letter for letter, _at in _folded(text, 0, len(text)))


def _head(text: str, start: int, stop: int) -> Iterator[tuple[str, int]]:
    """Yield the letters of a fold from *start*, up to the first ``f`` or *stop*.

    The letters between that ``f`` and *stop* are the letters of a
    ligature, which the fold drops.
    """
    for letter, at in _folded(text, start, stop):
        yield letter, at
        if letter == "f":
            return


def _folded(text: str, start: int, stop: int) -> Iterator[tuple[str, int]]:
    """Yield each letter and digit from *start* to *stop*, folded, with its offset."""
    previous = ""
    for at in range(start, stop):
        letter = text[at].lower()
        if not letter.isalnum():
            continue
        if previous == "f" and letter in _LIGATURE:
            continue
        previous = letter
        yield letter, at


def page_chunks(
    path: Path, language: str, labels: Sequence[str], texts: Sequence[str]
) -> list[Chunk]:
    """Return a ``page`` chunk for each page that holds text, named by its label."""
    rendering = Rendering(path, language)
    for index, text in enumerate(texts):
        label = labels[index] if index < len(labels) and labels[index] else ""
        label = label or str(index + 1)
        rendering.add(text, "page", f"page {label}", PageRange(index + 1, index + 1))
    return rendering.chunks

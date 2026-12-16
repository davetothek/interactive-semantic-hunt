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
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from ish.adapters.parser._ooxml import Rendering
from ish.adapters.parser.pdf._blocks import Block, OutlineEntry
from ish.domain.chunk import Chunk
from ish.domain.location import PageRange

_CONTROL = re.compile("[\\x00-\\x08\\x0b-\\x1f\\ufffe\\uffff]")

_LIGATURE = frozenset("fil")
"""The letters a lost ligature drops after an ``f``: fi, fl, ff, ffi."""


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
    page, offset = 0, 0
    for entry in entries:
        index = entry.page - 1
        if index >= len(texts):
            continue
        start = offset if index == page else 0
        found = find_title(entry.title, texts[index], start)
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


def find_title(title: str, text: str, start: int = 0) -> tuple[int, int] | None:
    """Return where *title* starts and ends in *text*, from *start*, or None.

    Compare letters and digits alone, without case, and read an ``f``
    and the letters a ligature drops after it as one ``f``. The end
    takes the marks after the last letter on its line.
    """
    wanted = folded(title)
    if not wanted:
        return None
    letters = list(_folded(text, start))
    found = "".join(letter for letter, _at in letters).find(wanted)
    if found < 0:
        return None
    end = letters[found + len(wanted) - 1][1] + 1
    # Take the marks that close the title on its line, such as a ")".
    while end < len(text) and text[end] != "\n" and not text[end].isalnum():
        end += 1
    return letters[found][1], end


def folded(text: str) -> str:
    """Return *text* folded as ``find_title()`` compares it."""
    return "".join(letter for letter, _at in _folded(text, 0))


def _folded(text: str, start: int) -> Iterator[tuple[str, int]]:
    """Yield each letter and digit of *text* from *start*, folded, with its offset."""
    previous = ""
    for at in range(start, len(text)):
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

"""Turn the blocks of a PDF into chunks: one for each section, and one for each table.

Both readers of a PDF give the same blocks in reading order: a heading
with its level, a run of text, or a table. A section runs from one
heading to the next, and its symbol is the path of headings above it.
Text before the first heading is the ``document`` chunk of the file.

A section longer than ``limit`` divides between blocks, so each piece
names the pages it covers. A table is a ``table`` chunk of its own, in
Markdown, under the symbol of its section. A long table divides between
rows, and each piece repeats its caption and its first row.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from ish.adapters.parser._limits import Names
from ish.adapters.parser._ooxml import Rendering, row_line, row_pieces
from ish.domain.chunk import Chunk
from ish.domain.location import PageRange


@dataclass(frozen=True, slots=True)
class Block:
    """One heading, run of text, or table of a PDF, on pages *first* to *last*.

    Pages count from 1 in the order of the file, which can differ from
    the number printed on the page.
    """

    text: str
    """The heading, the text, or the caption of a table."""

    first: int
    last: int
    level: int | None = None
    """The level of a heading, from 1. None for text and tables."""

    cells: tuple[tuple[str, ...], ...] = ()
    """The rows of a table, the first row its head. Empty for other blocks."""


@dataclass(frozen=True, slots=True)
class OutlineEntry:
    """One entry of the outline of a PDF: a bookmark."""

    level: int
    """The depth of the entry, from 1."""

    title: str
    page: int
    """The page the entry opens, from 1."""


def chunks_of(
    path: Path, language: str, blocks: Sequence[Block], limit: int
) -> list[Chunk]:
    """Return the chunks of *blocks*: a section for each heading, and each table."""
    rendering = Rendering(path, language)
    trail: list[str] = []
    names = Names()
    symbol = path.stem
    kind = "document"
    body: list[Block] = []
    tables: list[Block] = []

    def close() -> None:
        for piece in _pieces(body, limit):
            text = "\n".join(block.text for block in piece)
            place = PageRange(
                min(block.first for block in piece), max(block.last for block in piece)
            )
            rendering.add(text, kind, symbol, place)
        for table in tables:
            _table(rendering, table, symbol, limit)

    for block in blocks:
        if block.cells:
            tables.append(block)
            continue
        if block.level is None:
            body.append(block)
            continue
        close()
        del trail[block.level - 1 :]
        trail.extend([""] * (block.level - 1 - len(trail)))
        trail.append(block.text)
        symbol = names.join([title for title in trail if title])
        kind = "section"
        body, tables = [block], []
    close()
    return rendering.chunks


def _pieces(blocks: Sequence[Block], limit: int) -> list[list[Block]]:
    """Divide *blocks* into runs whose text fits under *limit*.

    Each run takes one block at least, so a block longer than the limit
    stands alone and the size cap divides it.
    """
    pieces: list[list[Block]] = []
    held: list[Block] = []
    size = 0
    for block in blocks:
        width = len(block.text) + 1
        if held and size + width > limit:
            pieces.append(held)
            held, size = [], 0
        held.append(block)
        size += width
    if held:
        pieces.append(held)
    return pieces


def _table(rendering: Rendering, table: Block, symbol: str, limit: int) -> None:
    """Add *table* as Markdown under *symbol*, in pieces that fit under *limit*."""
    name = f"{symbol} (table)"
    head_cells, *rows = table.cells
    head = [name]
    if table.text:
        head.append(table.text)
    head += [row_line(head_cells), row_line(["---"] * len(head_cells))]
    lines = [row_line(row) for row in rows]
    place = PageRange(table.first, table.last)
    for piece in row_pieces("\n".join(head), lines, limit):
        rendering.add(
            "\n".join([*head, *(lines[i] for i in piece)]), "table", name, place
        )
    if not lines:
        rendering.add("\n".join(head), "table", name, place)

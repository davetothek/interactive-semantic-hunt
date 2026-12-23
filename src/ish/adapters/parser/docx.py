"""Read a Word document, a docx file, as its sections.

A section runs from one heading to the next, as in Markdown, and its
symbol is the path of headings above it. A paragraph is a heading when
its style, or the style it is based on, has an outline level, or is a
built-in heading style. Its number is its place in the outline, such as
``2.3`` for the third heading under the second chapter. Text before the
first heading is section ``0``.

A table is written one row to a line. A table larger than
``TABLE_CHARS`` is a ``table`` chunk of its own, divided between rows
under ``limit``, and each piece repeats its first row. Its section keeps
the first row in its place. A text box is read after the paragraph that
holds it. Deleted text and the fallback copy of a drawing are not read.
"""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from xml.etree.ElementTree import Element

from ish.adapters.parser._limits import MAX_CHUNK_CHARS, Names, short_name
from ish.adapters.parser._ooxml import (
    MC,
    Rendering,
    W,
    descend,
    main_part,
    open_package,
    parse_part,
    read_file,
    related,
    relationships,
    row_line,
    row_pieces,
    whole,
)
from ish.domain.chunk import Chunk
from ish.domain.location import Section

TABLE_CHARS = 600
"""The size above which a table is a chunk of its own.

A large table in its section buries the prose a question asks about.
The AsciiDoc parser keeps a large include apart for the same reason.
"""

_HEADING_NAME = re.compile(r"heading ([1-9])", re.IGNORECASE)
_BODY_LEVEL = 9
"""The outline level Word gives body text."""

# Elements whose text is not part of the paragraph: properties, deleted
# text, and the fallback copy of what the choice before it shows.
_SKIPPED = frozenset(
    {
        f"{W}pPr",
        f"{W}rPr",
        f"{W}del",
        f"{W}moveFrom",
        f"{W}instrText",
        f"{MC}Fallback",
    }
)
# Elements that stand for their own text, or that the parser reads apart.
_LEAVES = _SKIPPED | {
    f"{W}t",
    f"{W}tab",
    f"{W}br",
    f"{W}cr",
    f"{W}noBreakHyphen",
    f"{W}txbxContent",
}
_CONTROLS = frozenset({f"{W}sdt", f"{W}sdtContent", f"{W}customXml"})


@dataclass(frozen=True, slots=True)
class _Block:
    """One paragraph or one table of the body, as lines."""

    lines: tuple[str, ...]
    level: int | None = None
    table: bool = False


class DocxParser:
    """Read a Word document as one chunk for each section."""

    language = "docx"
    suffixes = frozenset({".docx", ".docm", ".dotx", ".dotm"})
    binary = True

    def __init__(self) -> None:
        self.limit = MAX_CHUNK_CHARS

    def parse(self, path: Path, source: str) -> Sequence[Chunk]:
        """Read the file at *path*. A docx file is not text, so *source* is unused."""
        return self.parse_bytes(path, read_file(path))

    def parse_bytes(self, path: Path, data: bytes) -> Sequence[Chunk]:
        """Return a chunk for each section of the document in *data*."""
        with open_package(data) as package:
            main = main_part(package)
            styles = related(relationships(package, main), "/styles")
            # A tree takes many times the memory of its part, so let the
            # styles go before the body is read.
            levels = _heading_levels(parse_part(package, styles[0]) if styles else None)
            body = parse_part(package, main)
        found = body.find(f"{W}body") if body is not None else None
        if found is None:
            return []
        return self._sections(path, list(_blocks(found, levels)))

    def _sections(self, path: Path, blocks: list[_Block]) -> list[Chunk]:
        rendering = Rendering(path, self.language)
        counters: list[int] = []
        trail: list[str] = []
        names = Names()
        place = Section("0", path.stem)
        symbol = path.stem
        lines: list[str] = []
        tables: list[_Block] = []

        def close() -> None:
            kind = "document" if place.number == "0" else "section"
            rendering.add("\n".join(lines), kind, symbol, place)
            for table in tables:
                self._table(rendering, table, symbol, place)

        for block in blocks:
            if block.level is None:
                if _apart(block):
                    tables.append(block)
                    lines.append(block.lines[0])
                else:
                    lines.extend(block.lines)
                continue
            close()
            title = " ".join(block.lines)
            del counters[block.level :]
            counters.extend([0] * (block.level - len(counters)))
            counters[-1] += 1
            del trail[block.level - 1 :]
            trail.extend([""] * (block.level - 1 - len(trail)))
            trail.append(title)
            place = Section(".".join(map(str, counters)), short_name(title))
            symbol = names.join([t for t in trail if t])
            lines, tables = [title], []
        close()
        return rendering.chunks

    def _table(
        self, rendering: Rendering, table: _Block, symbol: str, place: Section
    ) -> None:
        name = f"{symbol} (table)"
        head, rows = table.lines[0], table.lines[1:]
        for piece in row_pieces(f"{name}\n{head}", rows, self.limit):
            text = "\n".join([name, head, *(rows[i] for i in piece)])
            rendering.add(text, "table", name, place)


def _apart(block: _Block) -> bool:
    """Return True for a table of more than one row and ``TABLE_CHARS``."""
    size = sum(len(line) + 1 for line in block.lines)
    return block.table and len(block.lines) > 1 and size > TABLE_CHARS


def _heading_levels(styles: Element | None) -> dict[str, int]:
    """Return the heading level of each paragraph style that is a heading."""
    if styles is None:
        return {}
    own: dict[str, int | None] = {}
    based: dict[str, str] = {}
    for style in styles.iter(f"{W}style"):
        if style.get(f"{W}type") != "paragraph":
            continue
        style_id = style.get(f"{W}styleId", "")
        own[style_id] = _style_level(style)
        parent = style.find(f"{W}basedOn")
        if parent is not None:
            based[style_id] = parent.get(f"{W}val", "")
    levels = {style_id: level for style_id, level in own.items() if level is not None}
    for style_id in own:
        chain: list[str] = []
        parent_id = style_id
        while parent_id in own and parent_id not in levels:
            # The mark ends a loop of styles, and makes each style of the
            # chain body text until a style above it sets a level.
            levels[parent_id] = 0
            chain.append(parent_id)
            parent_id = based.get(parent_id, "")
        levels.update(dict.fromkeys(chain, levels.get(parent_id, 0)))
    return {style_id: level for style_id, level in levels.items() if level}


def _style_level(style: Element) -> int | None:
    """Return the heading level a style sets, 0 for body text, or None."""
    outline = style.find(f"{W}pPr/{W}outlineLvl")
    if outline is not None:
        return _outline_level(outline)
    name = style.find(f"{W}name")
    matched = (
        _HEADING_NAME.fullmatch(name.get(f"{W}val", "")) if name is not None else None
    )
    return int(matched[1]) if matched else None


def _outline_level(outline: Element) -> int:
    """Return the heading level of an outline level element, 0 for body text."""
    level = whole(outline.get(f"{W}val", ""))
    return 0 if level is None or level >= _BODY_LEVEL else level + 1


def _blocks(container: Element, levels: dict[str, int] | None) -> Iterator[_Block]:
    """Yield each paragraph and table of *container* in the order it shows them.

    A text box has no heading, so its paragraphs are read with no levels.
    """
    open_: list[tuple[Iterator[Element], dict[str, int] | None]]
    open_ = [(iter(container), levels)]
    while open_:
        children, known = open_[-1]
        child = next(children, None)
        if child is None:
            open_.pop()
        elif child.tag == f"{W}p":
            text, boxes = _paragraph(child)
            lines = tuple(line.rstrip() for line in text.split("\n"))
            if text.strip():
                level = _level(child, known) if known is not None else None
                yield _Block(lines, level=level)
            open_.extend((iter(box), None) for box in reversed(boxes))
        elif child.tag == f"{W}tbl":
            rows = [row_line(_cells(row)) for row in _own(child, f"{W}tr")]
            if rows:
                yield _Block(tuple(rows), table=True)
        elif child.tag in _CONTROLS:
            open_.append((iter(child), known))


def _level(paragraph: Element, levels: dict[str, int]) -> int | None:
    """Return the heading level of *paragraph*, or None for body text."""
    outline = paragraph.find(f"{W}pPr/{W}outlineLvl")
    if outline is not None:
        return _outline_level(outline) or None
    style = paragraph.find(f"{W}pPr/{W}pStyle")
    return levels.get(style.get(f"{W}val", "")) if style is not None else None


def _paragraph(
    paragraph: Element, leaves: frozenset[str] = _LEAVES
) -> tuple[str, list[Element]]:
    """Return the text of *paragraph*, and the text boxes it holds.

    Read nothing inside an element of *leaves*.
    """
    parts: list[str] = []
    boxes: list[Element] = []
    for child in descend(paragraph, lambda tag: tag not in leaves):
        tag = child.tag
        if tag == f"{W}t":
            parts.append(child.text or "")
        elif tag == f"{W}tab":
            parts.append("\t")
        elif tag in (f"{W}br", f"{W}cr"):
            parts.append("\n")
        elif tag == f"{W}noBreakHyphen":
            parts.append("-")
        elif tag == f"{W}txbxContent":
            boxes.append(child)
    return "".join(parts), boxes


def _cells(row: Element) -> list[str]:
    """Return the text of each cell of *row*, its paragraphs joined by a space.

    ``iter()`` finds each paragraph of the cell, also one inside another, so
    each gives the text that is its own.
    """
    cells: list[str] = []
    leaves = _LEAVES | {f"{W}p"}
    for cell in _own(row, f"{W}tc"):
        texts = (_paragraph(p, leaves)[0] for p in cell.iter(f"{W}p"))
        cells.append(" ".join(t for t in texts if t.strip()))
    return cells


def _own(parent: Element, tag: str) -> Iterator[Element]:
    """Yield each child *tag* of *parent*, also one inside a content control.

    Leave out a *tag* of a table nested inside.
    """
    return (
        child for child in descend(parent, _CONTROLS.__contains__) if child.tag == tag
    )

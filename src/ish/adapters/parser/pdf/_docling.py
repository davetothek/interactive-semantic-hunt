"""Read the blocks of a PDF from the document docling made of it.

The document is the JSON that ``DoclingDocument.export_to_dict()``
writes, read as plain data, so this process never imports docling. Its
``body`` lists each item in reading order, by a reference such as
``#/texts/3``, and a group lists the items it holds.

A heading starts a section only when the outline of the PDF names it.
With no outline, only a numbered heading starts one: ``4.2 Title``,
``A.1 Title``, ``Annex B``, or ``Appendix C``. Without that filter
about half of the headings docling finds are false: a note label, a
table caption, a running header. Every other heading reads as text.

A table is a block of its own, with the captions docling gives it. A
table of contents is left out, and so are the page headers and footers
and the text inside a figure.
"""

import re
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

from ish.adapters.parser.pdf._blocks import Block, OutlineEntry
from ish.adapters.parser.pdf._text import folded

NUMBERED = re.compile(
    r"^(?:(?P<number>\d+(?:\.\d+)*|[A-Z](?:\.\d+)+)\.?\s+\S|(?:Annex|Appendix)\s+\w)"
)
"""A heading that starts with a section number, or names an annex."""

LOOKAHEAD = 8
"""How many outline entries a heading may skip, when docling did not find them."""

_TEXT = frozenset(
    {
        "text",
        "paragraph",
        "title",
        "section_header",
        "list_item",
        "caption",
        "footnote",
        "code",
        "formula",
        "reference",
        "checkbox_selected",
        "checkbox_unselected",
    }
)
_HEADING = frozenset({"section_header", "title", "text"})
"""The labels whose text may be the heading an outline entry names."""


def blocks_from(
    document: Mapping[str, Any], entries: Sequence[OutlineEntry]
) -> list[Block]:
    """Return the blocks of *document*, with the headings *entries* names, if any."""
    items = list(_items(document))
    if entries:
        blocks = list(_by_outline(items, entries))
    else:
        blocks = [_numbered(i) if _is_heading(i) else _block(i) for i in items]
    return [block for block in blocks if block.text or block.cells]


def _is_heading(item: Mapping[str, Any]) -> bool:
    return item.get("label") == "section_header"


def _numbered(item: Mapping[str, Any]) -> Block:
    """Return *item* as a heading when it is numbered, or as text."""
    block = _block(item)
    found = NUMBERED.match(block.text)
    if found is None:
        return block
    number = found["number"]
    level = number.count(".") + 1 if number else 1
    return Block(block.text, block.first, block.last, level=level)


def _by_outline(
    items: Sequence[Mapping[str, Any]], entries: Sequence[OutlineEntry]
) -> Iterator[Block]:
    """Yield the blocks of *items*, each heading the outline names at its level.

    An item names the next entry when its text folds to the title and it
    sits on the page the entry opens, or the page after. The heading
    takes the title of the entry, which a lost ligature does not spell
    wrong. An entry that no item names is passed over.
    """
    titles = [folded(entry.title) for entry in entries]
    pending = 0
    for item in items:
        block = _block(item)
        if item.get("label") in _HEADING:
            text = folded(block.text)
            for at in range(pending, min(pending + LOOKAHEAD, len(entries))):
                entry = entries[at]
                if text == titles[at] and entry.page <= block.first <= entry.page + 1:
                    yield Block(entry.title, block.first, block.last, level=entry.level)
                    pending = at + 1
                    break
            else:
                yield block
            continue
        yield block


def _items(document: Mapping[str, Any]) -> Iterator[Mapping[str, Any]]:
    """Yield each item of the body that holds text or a table, in reading order."""

    def resolve(ref: Mapping[str, Any]) -> Mapping[str, Any] | None:
        parts = str(ref.get("$ref", "")).split("/")
        if len(parts) != 3:
            return None
        found = document.get(parts[1])
        try:
            return found[int(parts[2])] if isinstance(found, list) else None
        except (ValueError, IndexError):
            return None

    def walk(node: Mapping[str, Any]) -> Iterator[Mapping[str, Any]]:
        for ref in node.get("children", ()):
            item = resolve(ref)
            if item is None or item.get("content_layer", "body") != "body":
                continue
            label = item.get("label")
            if label == "table":
                yield {**item, "captions": list(_captions(item, resolve))}
            elif label == "picture" or label == "chart":
                yield from (c for c in _child_texts(item, resolve) if _caption(c))
            elif label in _TEXT:
                yield item
                yield from walk(item)
            elif label != "document_index":
                yield from walk(item)

    body = document.get("body")
    if isinstance(body, Mapping):
        yield from walk(body)


def _caption(item: Mapping[str, Any]) -> bool:
    return item.get("label") == "caption"


def _child_texts(item: Mapping[str, Any], resolve: Any) -> Iterator[Mapping[str, Any]]:
    for ref in item.get("children", ()):
        child = resolve(ref)
        if child is not None:
            yield child


def _captions(item: Mapping[str, Any], resolve: Any) -> Iterator[str]:
    """Yield the text of each caption of a table: its own, then each child caption."""
    seen: set[str] = set()
    for ref in [*item.get("captions", ()), *item.get("children", ())]:
        child = resolve(ref)
        if child is None or not _caption(child):
            continue
        text = " ".join(str(child.get("text", "")).split())
        if text and text not in seen:
            seen.add(text)
            yield text


def _pages(item: Mapping[str, Any]) -> tuple[int, int]:
    """Return the first and the last page of *item*, from 1, or page 1 for none."""
    pages = [
        int(prov["page_no"])
        for prov in item.get("prov", ())
        if isinstance(prov.get("page_no"), int)
    ]
    return (min(pages), max(pages)) if pages else (1, 1)


def _block(item: Mapping[str, Any]) -> Block:
    """Return *item* as a block of text, or as a table."""
    first, last = _pages(item)
    if item.get("label") == "table":
        caption = " ".join(item.get("captions", ()))
        return Block(caption, first, last, cells=_cells(item.get("data") or {}))
    return Block(" ".join(str(item.get("text", "")).split()), first, last)


def _cells(data: Mapping[str, Any]) -> tuple[tuple[str, ...], ...]:
    """Return the rows of a table as text, a spanned cell in each place it covers.

    Read the cells by their offsets rather than the grid, so a document
    written without the grid reads the same.
    """
    rows, cols = int(data.get("num_rows", 0)), int(data.get("num_cols", 0))
    grid = [[""] * cols for _ in range(rows)]
    for cell in data.get("table_cells", ()):
        text = " ".join(str(cell.get("text", "")).split())
        for row in range(cell["start_row_offset_idx"], cell["end_row_offset_idx"]):
            for col in range(cell["start_col_offset_idx"], cell["end_col_offset_idx"]):
                if 0 <= row < rows and 0 <= col < cols:
                    grid[row][col] = text
    return tuple(tuple(row) for row in grid if any(row))

"""Read a PowerPoint presentation, a pptx file, one chunk for each slide.

A slide is numbered by its place in the presentation, as PowerPoint
numbers it, hidden slides included. Its chunk holds the title first,
then the text of each shape in the order the slide stacks them, each
table one row to a line, the text of each SmartArt diagram, and last the
speaker notes. Its symbol is the
title, or ``Slide N`` for a slide with none. A slide with no text gives
no chunk.
"""

from collections.abc import Iterator, Sequence
from pathlib import Path
from xml.etree.ElementTree import Element

from ish.adapters.parser._ooxml import (
    DGM,
    MC,
    A,
    P,
    Package,
    R,
    Rendering,
    descend,
    main_part,
    open_package,
    parse_part,
    read_file,
    related,
    relationships,
    row_line,
)
from ish.domain.chunk import Chunk
from ish.domain.location import SlideRange

_TITLES = frozenset({"title", "ctrTitle"})
# The number, the date, and the footer repeat on each slide and say nothing
# of it.
_BOILERPLATE = frozenset({"sldNum", "dt", "ftr"})
_GROUPS = frozenset({f"{P}grpSp", f"{MC}AlternateContent", f"{MC}Choice"})
# The parser reads each of these on its own, so the text around one leaves
# it out. Read in both places, the text of nested ones grows with their depth.
_APART = frozenset({f"{A}tr", f"{DGM}pt"})


class PptxParser:
    """Read a presentation as one chunk for each slide."""

    language = "pptx"
    suffixes = frozenset({".pptx", ".pptm", ".potx", ".potm", ".ppsx", ".ppsm"})
    binary = True

    def parse(self, path: Path, source: str) -> Sequence[Chunk]:
        """Read the file at *path*. A pptx file is not text, so *source* is unused."""
        return self.parse_bytes(path, read_file(path))

    def parse_bytes(self, path: Path, data: bytes) -> Sequence[Chunk]:
        """Return a chunk for each slide of the presentation in *data*."""
        rendering = Rendering(path, self.language)
        with open_package(data) as package:
            main = main_part(package)
            rels = relationships(package, main)
            for number, slide_id in enumerate(_slide_ids(package, main), 1):
                rel = rels.get(slide_id)
                found = _slide_text(package, rel[1]) if rel else None
                if found is None:
                    continue
                title, text = found
                rendering.add(
                    text,
                    "slide",
                    title or f"Slide {number}",
                    SlideRange(number, number),
                )
        return rendering.chunks


def _slide_ids(package: Package, main: str) -> list[str]:
    """Return the relationship of each slide in the order they show."""
    presentation = parse_part(package, main)
    order = presentation.find(f"{P}sldIdLst") if presentation is not None else None
    return [slide.get(f"{R}id", "") for slide in (order if order is not None else ())]


def _slide_text(package: Package, part: str) -> tuple[str, str] | None:
    """Return the title of the slide in *part*, and its text with the title first.

    Return None when the package has no such part. The tree of a slide is
    gone before the tree of its notes is built, because a tree takes many
    times the memory of its part.
    """
    slide = parse_part(package, part)
    if slide is None:
        return None
    rels = relationships(package, part)
    titles, body = _shown(package, slide, rels)
    del slide
    said = _said(package, rels)
    if said:
        body.extend(["Notes:", *said])
    title = " ".join(titles)
    return title, "\n".join([*([title] if title else []), *body])


def _shown(
    package: Package, slide: Element, rels: dict[str, tuple[str, str]]
) -> tuple[list[str], list[str]]:
    """Return the lines of the title of *slide*, and the lines of the rest."""
    titles: list[str] = []
    body: list[str] = []
    for shape in _shapes(slide.find(f"{P}cSld/{P}spTree")):
        if shape.tag == f"{P}graphicFrame":
            body.extend(_frame(package, shape, rels))
            continue
        if _placeholder(shape) in _BOILERPLATE:
            continue
        lines = _paragraphs(shape)
        if _placeholder(shape) in _TITLES:
            titles.extend(lines)
        else:
            body.extend(lines)
    return titles, body


def _said(package: Package, rels: dict[str, tuple[str, str]]) -> list[str]:
    """Return the lines of the speaker notes that *rels* of a slide name."""
    part = related(rels, "/notesSlide")
    notes = parse_part(package, part[0]) if part else None
    tree = notes.find(f"{P}cSld/{P}spTree") if notes is not None else None
    return [
        line
        for shape in _shapes(tree)
        if _placeholder(shape) == "body"
        for line in _paragraphs(shape)
    ]


def _shapes(tree: Element | None) -> Iterator[Element]:
    """Yield each shape and each frame of *tree*, groups opened."""
    for child in descend(tree, _GROUPS.__contains__) if tree is not None else ():
        if child.tag in (f"{P}sp", f"{P}graphicFrame"):
            yield child


def _frame(
    package: Package, frame: Element, rels: dict[str, tuple[str, str]]
) -> list[str]:
    """Return the lines of a table, or of a SmartArt diagram, in *frame*.

    A diagram keeps its text in a part of its own. Read the text of each
    node, and leave out the connections between nodes.
    """
    rows = frame.findall(f".//{A}tr")
    if rows:
        return [row_line(_cells(row)) for row in rows]
    diagram = frame.find(f".//{DGM}relIds")
    target = rels.get(diagram.get(f"{R}dm", "")) if diagram is not None else None
    data = parse_part(package, target[1]) if target else None
    return [
        line
        for point in (data.iter(f"{DGM}pt") if data is not None else ())
        if point.get("type", "node") in ("node", "asst")
        for line in _text_lines(point.find(f"{DGM}t"))
    ]


def _placeholder(shape: Element) -> str | None:
    """Return the placeholder type of *shape*, ``body`` for one with no type."""
    found = shape.find(f"{P}nvSpPr/{P}nvPr/{P}ph")
    return None if found is None else found.get("type", "body")


def _paragraphs(shape: Element) -> list[str]:
    """Return each paragraph of the text of *shape* that holds text."""
    body = shape.find(f"{P}txBody")
    return _text_lines(body)


def _text_lines(body: Element | None) -> list[str]:
    """Return the lines of each paragraph in *body* that hold text."""
    lines: list[str] = []
    for paragraph in descend(body, _is_near) if body is not None else ():
        if paragraph.tag != f"{A}p":
            continue
        parts = [
            "\n" if part.tag == f"{A}br" else _run_text(part)
            for part in paragraph
            if part.tag in (f"{A}r", f"{A}fld", f"{A}br")
        ]
        text = "".join(parts)
        lines.extend(line.rstrip() for line in text.split("\n") if line.strip())
    return lines


def _is_near(tag: str) -> bool:
    return tag not in _APART


def _run_text(run: Element) -> str:
    """Return the text of *run*, without that of a paragraph inside it.

    ``_text_lines`` reads such a paragraph on its own.
    """
    parts: list[str] = []
    waiting: list[Element | str] = [run]
    while waiting:
        item = waiting.pop()
        if isinstance(item, str):
            parts.append(item)
        elif item.tag != f"{A}p":
            parts.append(item.text or "")
            for child in reversed(item):
                waiting.extend([child.tail or "", child])
    return "".join(parts)


def _cells(row: Element) -> list[str]:
    return [
        " ".join(_text_lines(cell.find(f"{A}txBody"))) for cell in row.findall(f"{A}tc")
    ]

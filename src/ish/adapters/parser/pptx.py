"""Read a PowerPoint presentation, a pptx file, one chunk for each slide.

A slide is numbered by its place in the presentation, as PowerPoint
numbers it, hidden slides included. Its chunk holds the title first,
then the text of each shape in the order the slide stacks them, each
table one row to a line, the text of each SmartArt diagram, and last the
speaker notes. Its symbol is the
title, or ``Slide N`` for a slide with none. A slide with no text gives
no chunk.
"""

from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from xml.etree.ElementTree import Element

from ish.adapters.parser._ooxml import (
    DGM,
    MC,
    A,
    P,
    R,
    Rendering,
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
            presentation = parse_part(package, main)
            rels = relationships(package, main)
            order = (
                presentation.find(f"{P}sldIdLst") if presentation is not None else None
            )
            for number, slide_id in enumerate(order if order is not None else [], 1):
                rel = rels.get(slide_id.get(f"{R}id", ""))
                if rel is None:
                    continue
                slide = parse_part(package, rel[1])
                if slide is None:
                    continue
                slide_rels = relationships(package, rel[1])
                notes_part = related(slide_rels, "/notesSlide")
                notes = parse_part(package, notes_part[0]) if notes_part else None

                def part_of(rel_id: str, rels=slide_rels) -> Element | None:
                    target = rels.get(rel_id)
                    return parse_part(package, target[1]) if target else None

                title, text = _slide_text(slide, notes, part_of)
                rendering.add(
                    text,
                    "slide",
                    title or f"Slide {number}",
                    SlideRange(number, number),
                )
        return rendering.chunks


def _slide_text(
    slide: Element,
    notes: Element | None,
    part_of: Callable[[str], Element | None],
) -> tuple[str, str]:
    """Return the title of *slide*, and its text with the title first.

    Read the part a relationship of the slide names through *part_of*.
    """
    titles: list[str] = []
    body: list[str] = []
    tree = slide.find(f"{P}cSld/{P}spTree")
    for shape in _shapes(tree):
        if shape.tag == f"{P}graphicFrame":
            body.extend(_frame(shape, part_of))
            continue
        if _placeholder(shape) in _BOILERPLATE:
            continue
        lines = _paragraphs(shape)
        if _placeholder(shape) in _TITLES:
            titles.extend(lines)
        else:
            body.extend(lines)
    said = [
        line
        for shape in _shapes(_notes_tree(notes))
        if _placeholder(shape) == "body"
        for line in _paragraphs(shape)
    ]
    if said:
        body.extend(["Notes:", *said])
    title = " ".join(titles)
    return title, "\n".join([*([title] if title else []), *body])


def _notes_tree(notes: Element | None) -> Element | None:
    return notes.find(f"{P}cSld/{P}spTree") if notes is not None else None


def _shapes(tree: Element | None) -> Iterator[Element]:
    """Yield each shape and each frame of *tree*, groups opened."""
    for child in tree if tree is not None else ():
        if child.tag in (f"{P}grpSp", f"{MC}AlternateContent", f"{MC}Choice"):
            yield from _shapes(child)
        elif child.tag in (f"{P}sp", f"{P}graphicFrame"):
            yield child


def _frame(frame: Element, part_of: Callable[[str], Element | None]) -> list[str]:
    """Return the lines of a table, or of a SmartArt diagram, in *frame*.

    A diagram keeps its text in a part of its own. Read the text of each
    node, and leave out the connections between nodes.
    """
    rows = frame.findall(f".//{A}tr")
    if rows:
        return [row_line(_cells(row)) for row in rows]
    diagram = frame.find(f".//{DGM}relIds")
    data = part_of(diagram.get(f"{R}dm", "")) if diagram is not None else None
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
    lines: list[str] = []
    for paragraph in body.iter(f"{A}p") if body is not None else ():
        parts = [
            "\n" if part.tag == f"{A}br" else "".join(part.itertext())
            for part in paragraph
            if part.tag in (f"{A}r", f"{A}fld", f"{A}br")
        ]
        text = "".join(parts)
        lines.extend(line.rstrip() for line in text.split("\n") if line.strip())
    return lines


def _cells(row: Element) -> list[str]:
    return [
        " ".join(_text_lines(cell.find(f"{A}txBody"))) for cell in row.findall(f"{A}tc")
    ]

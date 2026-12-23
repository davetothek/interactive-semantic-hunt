"""Read a PowerPoint presentation, a pptx file, one chunk for each slide.

A slide is numbered by its place in the presentation, as PowerPoint
numbers it, hidden slides included. Its chunk holds the title first,
then the text of each shape in the order the slide stacks them, each
table one row to a line, the text of each SmartArt diagram, and last the
speaker notes. Its symbol is the
title, or ``Slide N`` for a slide with none. A slide with no text gives
no chunk, and neither does a second slide on one part.
"""

from collections.abc import Callable, Iterator, Sequence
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

# Return the lines of text that the root of a part holds.
_Reader = Callable[[Element], list[str]]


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
            shared = _Shared(package)
            for number, slide_id in enumerate(_slide_ids(package, main), 1):
                rel = rels.get(slide_id)
                if rel is None or not package.is_new(rel[1]):
                    continue
                found = _slide_lines(package, rel[1], shared)
                if found is None:
                    continue
                title, lines = found
                # Many frames can show one diagram, so count before the join.
                rendering.need(sum(len(line) + 1 for line in lines))
                rendering.add(
                    "\n".join(lines),
                    "slide",
                    title or f"Slide {number}",
                    SlideRange(number, number),
                )
        return rendering.chunks


class _Shared:
    """The text of each part that several slides can name, read once.

    A program that copies a slide can leave one diagram to both slides, so
    each of them shows its text.
    """

    def __init__(self, package: Package) -> None:
        self._package = package
        self._texts: dict[tuple[str | None, _Reader], str] = {}

    def text(self, name: str, read: _Reader) -> list[str]:
        """Return what *read* finds in the part *name*, as one text or none."""
        key = self._package.entry(name), read
        if key not in self._texts:
            root = parse_part(self._package, name)
            self._texts[key] = "\n".join(read(root)) if root is not None else ""
        return [self._texts[key]] if self._texts[key] else []


def _slide_ids(package: Package, main: str) -> list[str]:
    """Return the relationship of each slide in the order they show."""
    presentation = parse_part(package, main)
    order = presentation.find(f"{P}sldIdLst") if presentation is not None else None
    return [slide.get(f"{R}id", "") for slide in (order if order is not None else ())]


def _slide_lines(
    package: Package, part: str, shared: _Shared
) -> tuple[str, list[str]] | None:
    """Return the title of the slide in *part*, and its lines with the title first.

    Return None when the package has no such part. The tree of a slide is
    gone before the tree of its notes is built, because a tree takes many
    times the memory of its part.
    """
    slide = parse_part(package, part)
    if slide is None:
        return None
    rels = relationships(package, part)
    titles, body = _shown(slide, rels, shared)
    del slide
    notes = related(rels, "/notesSlide")
    said = shared.text(notes[0], _said) if notes else []
    if said:
        body.extend(["Notes:", *said])
    title = " ".join(titles)
    return title, [*([title] if title else []), *body]


def _shown(
    slide: Element, rels: dict[str, tuple[str, str]], shared: _Shared
) -> tuple[list[str], list[str]]:
    """Return the lines of the title of *slide*, and the lines of the rest."""
    titles: list[str] = []
    body: list[str] = []
    for shape in _shapes(slide.find(f"{P}cSld/{P}spTree")):
        if shape.tag == f"{P}graphicFrame":
            body.extend(_frame(shape, rels, shared))
            continue
        if _placeholder(shape) in _BOILERPLATE:
            continue
        lines = _paragraphs(shape)
        if _placeholder(shape) in _TITLES:
            titles.extend(lines)
        else:
            body.extend(lines)
    return titles, body


def _said(notes: Element) -> list[str]:
    """Return the lines of the speaker notes in the part *notes*."""
    return [
        line
        for shape in _shapes(notes.find(f"{P}cSld/{P}spTree"))
        if _placeholder(shape) == "body"
        for line in _paragraphs(shape)
    ]


def _shapes(tree: Element | None) -> Iterator[Element]:
    """Yield each shape and each frame of *tree*, groups opened."""
    for child in descend(tree, _GROUPS.__contains__) if tree is not None else ():
        if child.tag in (f"{P}sp", f"{P}graphicFrame"):
            yield child


def _frame(
    frame: Element, rels: dict[str, tuple[str, str]], shared: _Shared
) -> list[str]:
    """Return the lines of a table, or of a SmartArt diagram, in *frame*.

    A diagram keeps its text in a part of its own.
    """
    rows = frame.findall(f".//{A}tr")
    if rows:
        return [row_line(_cells(row)) for row in rows]
    diagram = frame.find(f".//{DGM}relIds")
    target = rels.get(diagram.get(f"{R}dm", "")) if diagram is not None else None
    return shared.text(target[1], _nodes) if target else []


def _nodes(diagram: Element) -> list[str]:
    """Return the lines of each node of *diagram*, with no connection between them."""
    return [
        line
        for point in diagram.iter(f"{DGM}pt")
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

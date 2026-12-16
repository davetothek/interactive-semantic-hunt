"""Write small PDF files for the tests: pages of text lines, and an outline.

Each page holds its lines in Helvetica, one under the other, so pdfium
reads one line of text for each. An outline entry opens a page by its
index from 0. An entry with the page None opens no page.
"""

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Entry:
    """One outline entry: its depth from 1, its title, and the page it opens."""

    level: int
    title: str
    page: int | None


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def pdf(
    pages: Sequence[Sequence[str]],
    outline: Sequence[Entry] = (),
    labels: Sequence[str] = (),
) -> bytes:
    """Return a PDF of *pages*, with *outline*, and page *labels* when given."""
    objects: dict[int, bytes] = {}
    font = 3
    objects[font] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    page_ids: list[int] = []
    number = 4
    for lines in pages:
        stream = "".join(
            f"BT /F1 12 Tf 72 {760 - 20 * row} Td ({_escape(line)}) Tj ET\n"
            for row, line in enumerate(lines)
        ).encode("latin-1")
        objects[number + 1] = (
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"endstream"
        )
        objects[number] = (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 3 0 R >> >> /Contents %d 0 R >>" % (number + 1)
        )
        page_ids.append(number)
        number += 2
    kids = " ".join(f"{page} 0 R" for page in page_ids)
    objects[2] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode()

    catalog = "<< /Type /Catalog /Pages 2 0 R"
    if outline:
        root = number
        catalog += f" /Outlines {root} 0 R"
        number = _outline(objects, root, outline, page_ids)
    if labels:
        nums = " ".join(
            f"{i} << /P ({_escape(label)}) >>" for i, label in enumerate(labels)
        )
        catalog += f" /PageLabels << /Nums [{nums}] >>"
    objects[1] = (catalog + " >>").encode()
    return _write(objects)


def _outline(
    objects: dict[int, bytes], root: int, entries: Sequence[Entry], pages: list[int]
) -> int:
    """Write the outline of *entries* under the object *root*. Return the next id."""
    ids = list(range(root + 1, root + 1 + len(entries)))
    parent_of: dict[int, int] = {}
    stack: list[tuple[int, int]] = [(0, root)]
    for at, entry in enumerate(entries):
        while stack[-1][0] >= entry.level:
            stack.pop()
        parent_of[at] = stack[-1][1]
        stack.append((entry.level, ids[at]))
    children: dict[int, list[int]] = {}
    for at in range(len(entries)):
        children.setdefault(parent_of[at], []).append(at)
    for at, entry in enumerate(entries):
        siblings = children[parent_of[at]]
        place = siblings.index(at)
        fields = [f"/Title ({_escape(entry.title)})", f"/Parent {parent_of[at]} 0 R"]
        if entry.page is not None:
            fields.append(f"/Dest [{pages[entry.page]} 0 R /XYZ 0 792 0]")
        if place > 0:
            fields.append(f"/Prev {ids[siblings[place - 1]]} 0 R")
        if place < len(siblings) - 1:
            fields.append(f"/Next {ids[siblings[place + 1]]} 0 R")
        mine = children.get(ids[at], [])
        if mine:
            first, last = ids[mine[0]], ids[mine[-1]]
            fields.append(f"/First {first} 0 R /Last {last} 0 R /Count {len(mine)}")
        objects[ids[at]] = ("<< " + " ".join(fields) + " >>").encode()
    top = children.get(root, [])
    objects[root] = (
        f"<< /Type /Outlines /First {ids[top[0]]} 0 R /Last {ids[top[-1]]} 0 R "
        f"/Count {len(top)} >>"
    ).encode()
    return root + 1 + len(entries)


def _write(objects: dict[int, bytes]) -> bytes:
    """Return the objects as a PDF file, with its cross-reference table."""
    out = bytearray(b"%PDF-1.7\n")
    offsets: dict[int, int] = {}
    for number in sorted(objects):
        offsets[number] = len(out)
        out += b"%d 0 obj\n" % number + objects[number] + b"\nendobj\n"
    size = max(objects) + 1
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % size
    for number in range(1, size):
        out += (
            b"%010d 00000 n \n" % offsets[number]
            if number in offsets
            else (b"0000000000 65535 f \n")
        )
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        size,
        start,
    )
    return bytes(out)

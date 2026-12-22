"""Read the parts of an Office Open XML package: a docx, pptx, or xlsx file.

A package is a zip file of XML parts, joined by relationship parts. The
Office parsers read it with the standard library.

A zip entry can declare a false size, so a part is read only up to
``MAX_PART_BYTES``. No Office part declares a document type, and the
entities of a document type are how a small file expands into a large
one, so a part that declares one is refused. Expat also limits the
expansion of entities.

A file of slides or sheets has no lines. Each parser writes its file as
text, chunk by chunk, and ``Rendering`` gives each chunk the next lines
of that text. The lines tell the chunks of one file apart, and the
reader finds a chunk again by them.
"""

import io
import posixpath
import zipfile
from collections.abc import Iterator, Sequence
from pathlib import Path
from xml.etree import ElementTree

from ish.application.ports.parser import ParseError
from ish.domain.chunk import Chunk
from ish.domain.location import Location

MAX_PART_BYTES = 64 * 1024 * 1024
"""The most bytes read from one part. A larger part fails the file."""

MAX_TEXT_CHARS = 2 * MAX_PART_BYTES
"""The most characters the chunks of one file may hold together.

Each piece of a long table repeats its head, so a head of 1 MB above
thousands of rows stands for gigabytes. A workbook may show as much text as
one part holds, and its lines add a mark between the cells. The Office file
with the most text in the test data of Apache POI holds 2.3 million.
"""

_DOCTYPE_WINDOW = 4096

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
DGM = "{http://schemas.openxmlformats.org/drawingml/2006/diagram}"
P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"

OFFICE_DOCUMENT = "/officeDocument"
"""The end of the relationship type of the main part of a package."""


def read_file(path: Path) -> bytes:
    """Return the bytes of *path*, or raise ``ParseError``."""
    try:
        return path.read_bytes()
    except OSError as exc:
        raise ParseError(f"Cannot read {path}: {exc}") from exc


def open_package(data: bytes) -> zipfile.ZipFile:
    """Open *data* as a package, or raise ``ParseError``."""
    try:
        return zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ParseError(
            "The file is not an Office Open XML package. "
            "An encrypted Office file is not one either."
        ) from exc


def read_part(package: zipfile.ZipFile, name: str) -> bytes | None:
    """Return the bytes of the part *name*, or None when the package has none.

    Raise ``ParseError`` for a part larger than ``MAX_PART_BYTES``, for a
    part that declares a document type, and for a part that cannot be read.
    """
    found = _entry(package, name)
    if found is None:
        return None
    try:
        with package.open(found) as stream:
            data = stream.read(MAX_PART_BYTES + 1)
    except (zipfile.BadZipFile, OSError, RuntimeError, ValueError) as exc:
        raise ParseError(f"Cannot read the part {name}: {exc}") from exc
    if len(data) > MAX_PART_BYTES:
        raise ParseError(
            f"The part {name} holds more than {MAX_PART_BYTES // (1024 * 1024)} MB."
        )
    if b"<!DOCTYPE" in data[:_DOCTYPE_WINDOW]:
        raise ParseError(f"The part {name} declares a document type.")
    return data


def _entry(package: zipfile.ZipFile, name: str) -> str | None:
    """Return the zip entry of the part *name*, or None.

    Some writers name an entry with backslashes, or in another case.
    Match such an entry when no entry has the exact name.
    """
    names = package.namelist()
    if name in names:
        return name
    wanted = name.lower()
    return next(
        (entry for entry in names if entry.replace("\\", "/").lower() == wanted), None
    )


def parse_part(package: zipfile.ZipFile, name: str) -> ElementTree.Element | None:
    """Return the root element of the part *name*, or None when there is none."""
    data = read_part(package, name)
    if data is None:
        return None
    try:
        return ElementTree.fromstring(data)
    except ElementTree.ParseError as exc:
        raise ParseError(f"The part {name} is not XML: {exc}") from exc


def iter_part(
    package: zipfile.ZipFile, name: str, tag: str
) -> Iterator[ElementTree.Element]:
    """Yield each element *tag* of the part *name*, then clear it.

    Read a large part, such as a worksheet, without a tree of all of it.
    """
    data = read_part(package, name)
    if data is None:
        return
    try:
        for _event, element in ElementTree.iterparse(io.BytesIO(data)):
            if element.tag == tag:
                yield element
                element.clear()
    except ElementTree.ParseError as exc:
        raise ParseError(f"The part {name} is not XML: {exc}") from exc


def relationships(package: zipfile.ZipFile, part: str) -> dict[str, tuple[str, str]]:
    """Return the relationships of *part*: each id, with its type and target part.

    Resolve each target against the folder of *part*. Leave out a target
    outside the package, such as a web link.
    """
    folder, base = posixpath.split(part)
    root = parse_part(package, posixpath.join(folder, "_rels", f"{base}.rels"))
    if root is None:
        return {}
    found: dict[str, tuple[str, str]] = {}
    for rel in root.iter(f"{_REL}Relationship"):
        target = rel.get("Target", "")
        if rel.get("TargetMode") == "External" or not target:
            continue
        if target.startswith("/"):
            resolved = target.lstrip("/")
        else:
            resolved = posixpath.normpath(posixpath.join(folder, target))
        found[rel.get("Id", "")] = (rel.get("Type", ""), resolved)
    return found


def related(rels: dict[str, tuple[str, str]], kind: str) -> list[str]:
    """Return the target parts of the relationships whose type ends with *kind*."""
    return [target for rel_type, target in rels.values() if rel_type.endswith(kind)]


def main_part(package: zipfile.ZipFile) -> str:
    """Return the name of the main part, or raise ``ParseError``."""
    found = related(relationships(package, ""), OFFICE_DOCUMENT)
    if not found:
        raise ParseError("The package names no main document.")
    return found[0]


def row_line(cells: Sequence[str]) -> str:
    """Return one table row as a line: ``| a | b |``.

    Write a line break inside a cell as a space, so one row is one line.
    """
    return "| " + " | ".join(" ".join(cell.split()) for cell in cells) + " |"


def row_pieces(head: str, rows: Sequence[str], limit: int) -> list[range]:
    """Divide *rows* into runs that fit under *limit* with *head* before each.

    Each piece takes one row at least, so a row longer than the limit
    stands alone and the size cap divides it.
    """
    pieces: list[range] = []
    start = 0
    size = len(head) + 1
    for index, row in enumerate(rows):
        width = len(row) + 1
        if index > start and size + width > limit:
            pieces.append(range(start, index))
            start, size = index, len(head) + 1
        size += width
    if start < len(rows):
        pieces.append(range(start, len(rows)))
    return pieces


class Rendering:
    """Give each chunk of a file the next lines of the text a parser writes.

    Fail a file whose chunks hold more than ``MAX_TEXT_CHARS`` together.
    """

    def __init__(self, path: Path, language: str) -> None:
        self._path = path
        self._language = language
        self._next = 1
        self._left = MAX_TEXT_CHARS
        self.chunks: list[Chunk] = []

    def add(self, text: str, kind: str, symbol: str | None, place: Location) -> None:
        """Add a chunk of *text* at *place*. Leave out a text of white space.

        Raise ``ParseError`` when the file then holds too much text.
        """
        if not text.strip():
            return
        text = text if text.endswith("\n") else text + "\n"
        self._left -= len(text)
        if self._left < 0:
            raise ParseError(
                f"The chunks of the file hold more than {MAX_TEXT_CHARS} characters. "
                "A long table head repeats in each piece of its table."
            )
        lines = text.count("\n")
        self.chunks.append(
            Chunk(
                path=self._path,
                text=text,
                kind=kind,
                language=self._language,
                symbol=symbol,
                start_line=self._next,
                end_line=self._next + lines - 1,
                place=place,
            )
        )
        self._next += lines

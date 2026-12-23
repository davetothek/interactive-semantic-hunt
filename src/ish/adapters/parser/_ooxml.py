"""Read the parts of an Office Open XML package: a docx, pptx, or xlsx file.

A package is a zip file of XML parts, joined by relationship parts. The
Office parsers read it with the standard library.

A zip entry can declare a false size, so a part is read only up to
``MAX_PART_BYTES``. A small file can hold thousands of large parts, so
``Package`` counts what all its parts hold. It can also name one part
thousands of times, so a parser reads each part once for a file. It asks
``Package.is_new()`` or ``Package.entry()`` first. No Office part declares a
document type, and the entities of a document type are how a small file
expands into a large one, so a part that declares one is refused. Expat
also limits the expansion of entities.

``_xml()`` reads the bytes of each part that is XML, and ``_Tree`` builds
its elements. Every reader of a part goes through both, so each bound of a
part holds for all of them.

A file of slides or sheets has no lines. Each parser writes its file as
text, chunk by chunk, and ``Rendering`` gives each chunk the next lines
of that text. The lines tell the chunks of one file apart, and the
reader finds a chunk again by them.
"""

import codecs
import io
import posixpath
import re
import zipfile
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import IO, Literal
from xml.etree import ElementTree

from ish.application.ports.parser import MAX_FILE_BYTES, ParseError
from ish.domain.chunk import Chunk
from ish.domain.location import Location

MAX_PART_BYTES = 64 * 1024 * 1024
"""The most bytes read from one part. A larger part fails the file."""

MAX_NODES = 8 * 1024 * 1024
"""The most elements and attributes that the tree of one part holds at once.

A tag of 4 bytes takes about 100 bytes in the tree, and a tag with an
attribute 350, so a part of 64 MB can take 2.5 GB. The Word file with the
most in the test data of Apache POI has 0.9 million, 15 bytes for each. At
that rate a part of the largest size has 5 million. A worksheet can have
more, but its tree holds a few rows at a time.
"""

MAX_ADDRESS = 1_000
"""The most bytes in the address of an XML namespace.

The parser writes the address into the name of each tag and attribute under
it. The longest in the test data of Apache POI has 73 bytes.
"""

MAX_NAMES = 10_000
"""The most different names of the tags and attributes of one part.

The parser keeps each name with its address, once as bytes and once as text,
so a part of different names takes many times its size. The Word file with
the most in the test data of Apache POI has 251.
"""

MAX_PACKAGE_BYTES = 256 * 1024 * 1024
MAX_RATIO = 128
"""The most bytes read from all parts of one file.

The limit is ``MAX_RATIO`` times the size of the file, and never less than
``MAX_PACKAGE_BYTES``. A part that is read twice counts twice. XML packs
well, and deflate can pack zeros at 1,000 to 1. The parts that a parser
reads of a file in the test data of Apache POI hold at most 15 MB, and at
most 32 times the size of the file.
"""

MAX_TEXT_CHARS = 2 * MAX_PART_BYTES
"""The most characters the chunks of one file may hold together.

Each piece of a long table repeats its head, so a head of 1 MB above
thousands of rows stands for gigabytes. A workbook may show as much text as
one part holds, and its lines add a mark between the cells. The Office file
with the most text in the test data of Apache POI holds 2.3 million.
"""

_SLICE = 64 * 1024
_ADDRESS = re.compile(rb"xmlns[^=]*=?\s*([\"']?)")
_LONG_TAG = re.compile(rb"<[^<]{%d,}" % _SLICE)
_WIDE = (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)
_WHOLE = re.compile(r"[0-9]{1,10}")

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
        with path.open("rb") as handle:
            data = handle.read(MAX_FILE_BYTES + 1)
    except OSError as exc:
        raise ParseError(f"Cannot read {path}: {exc}") from exc
    if len(data) > MAX_FILE_BYTES:
        raise ParseError(f"{path} holds more than {MAX_FILE_BYTES:,} bytes")
    return data


class Package(zipfile.ZipFile):
    """A package that finds each part by its name and counts what it reads."""

    def __init__(self, data: bytes) -> None:
        super().__init__(io.BytesIO(data))
        self._most = max(MAX_PACKAGE_BYTES, MAX_RATIO * len(data))
        self._read = 0
        self._named: set[str | None] = set()
        self._folded: dict[str, str] = {}
        for entry in self.namelist():
            self._folded.setdefault(_fold(entry), entry)

    def open(
        self,
        name: str | zipfile.ZipInfo,
        mode: Literal["r", "w"] = "r",
        pwd: bytes | None = None,
        *,
        force_zip64: bool = False,
    ) -> IO[bytes]:
        """Open the part *name*, or raise ``KeyError`` when there is none.

        Some writers name an entry with backslashes, or in another case.
        Match such an entry when no entry has the exact name. Raise
        ``ParseError`` when the parts read then hold too much.

        A lookup reads the whole name, so its length counts, found or not.
        ``ZipExtFile`` returns no byte past the size that the entry
        declares, so that size counts, up to the most that is read.
        """
        if isinstance(name, str):
            self._spend(len(name))
            name = self._info(name)
        self._spend(min(name.file_size, MAX_PART_BYTES))
        return super().open(name, mode, pwd, force_zip64=force_zip64)

    def entry(self, name: str) -> str | None:
        """Return the entry that holds the part *name*, or None without one.

        Every spelling of the name of one part gives the same entry.
        """
        self._spend(len(name))
        try:
            return self._info(name).filename
        except KeyError:
            return None

    def is_new(self, name: str) -> bool:
        """Return True when no earlier call named the part *name*.

        A workbook names each sheet once, and a presentation each slide. A
        second name of one adds no text, and its read takes as long as the
        first. All the parts that the package lacks count as one part.
        """
        entry = self.entry(name)
        new = entry not in self._named
        self._named.add(entry)
        return new

    def _spend(self, size: int) -> None:
        """Take *size* bytes, or raise ``ParseError`` past the limit."""
        self._read += size
        if self._read > self._most:
            raise ParseError(
                f"The parts of the file hold more than {self._most} bytes together."
            )

    def _info(self, name: str) -> zipfile.ZipInfo:
        try:
            return self.getinfo(name)
        except KeyError:
            return self.getinfo(self._folded[_fold(name)])


def _fold(entry: str) -> str:
    """Return the one spelling of an entry that every writer agrees on."""
    return entry.replace("\\", "/").lower()


def open_package(data: bytes) -> Package:
    """Open *data* as a package, or raise ``ParseError``."""
    try:
        return Package(data)
    except (zipfile.BadZipFile, NotImplementedError, ValueError) as exc:
        raise ParseError(
            "The file is not an Office Open XML package. "
            "An encrypted Office file is not one either."
        ) from exc


def read_part(package: zipfile.ZipFile, name: str) -> bytes | None:
    """Return the bytes of the part *name*, or None when the package has none.

    Raise ``ParseError`` for a part larger than ``MAX_PART_BYTES``, and for a
    part that cannot be read.
    """
    try:
        with package.open(name) as stream:
            data = stream.read(MAX_PART_BYTES + 1)
    except KeyError:
        return None
    except ParseError:
        raise
    except Exception as exc:  # noqa: BLE001 - each codec of zipfile has its own error
        raise ParseError(f"Cannot read the part {name}: {exc}") from exc
    if len(data) > MAX_PART_BYTES:
        raise ParseError(
            f"The part {name} holds more than {MAX_PART_BYTES // (1024 * 1024)} MB."
        )
    return data


def _xml(package: zipfile.ZipFile, name: str) -> bytes | None:
    """Return the XML of the part *name* in UTF-8, or None when there is none.

    An Office part is UTF-8 or UTF-16. Written in one encoding, the text has
    no second spelling of a document type or of a namespace.

    Raise ``ParseError`` for what costs the parser too much before it gives
    an element: a document type, an address longer than ``MAX_ADDRESS``, and
    a tag with more than ``MAX_NAMES`` attributes.
    """
    data = read_part(package, name)
    if data is None:
        return None
    if data.startswith(_WIDE):
        try:
            data = data.decode("utf-16").encode()
        except UnicodeDecodeError as exc:
            raise ParseError(f"The part {name} is not UTF-16: {exc.reason}.") from exc
    if b"<!DOCTYPE" in data:
        raise ParseError(f"The part {name} declares a document type.")
    for found in _ADDRESS.finditer(data):
        value = data[found.end() : found.end() + MAX_ADDRESS + 1]
        # A value holds no "<", so a text that only writes "xmlns" passes.
        ends = found[1] in value or b"<" in value
        if found[1] and len(value) > MAX_ADDRESS and not ends:
            raise ParseError(
                f"A namespace of the part {name} has an address of more than "
                f"{MAX_ADDRESS} bytes."
            )
    for found in _LONG_TAG.finditer(data):
        if data.count(b"=", *found.span()) > MAX_NAMES:
            raise ParseError(
                f"A tag of the part {name} has more than {MAX_NAMES} attributes."
            )
    return data


class _Tree(ElementTree.TreeBuilder):
    """Build the elements of the part *name*, and stop at the bounds of a part.

    Set aside each element *tag* for the reader, which clears it. What such
    an element holds then no longer counts.
    """

    def __init__(self, name: str, tag: str | None = None) -> None:
        super().__init__()
        self._name = name
        self._tag = tag
        self._nodes = 0
        self._names: set[str] = set()
        self._before: list[int] = []
        self._ready: list[ElementTree.Element] = []

    def start(self, tag: str, attrs: dict[str, str], /) -> ElementTree.Element:
        """Add an element, or raise ``ParseError`` when the part holds too much."""
        if tag == self._tag:
            self._before.append(self._nodes)
        self._nodes += 1 + len(attrs)
        self._names.add(tag)
        self._names.update(attrs)
        if self._nodes > MAX_NODES:
            raise ParseError(
                f"The part {self._name} holds more than {MAX_NODES} elements and "
                "attributes."
            )
        if len(self._names) > MAX_NAMES:
            raise ParseError(
                f"The part {self._name} has more than {MAX_NAMES} different names."
            )
        return super().start(tag, attrs)

    def end(self, tag: str, /) -> ElementTree.Element:
        """End an element, and set it aside when the reader takes its tag."""
        element = super().end(tag)
        if tag == self._tag:
            self._nodes = self._before.pop() + 1
            self._ready.append(element)
        return element

    def ready(self) -> Iterator[ElementTree.Element]:
        """Yield each element set aside since the last call, then clear it."""
        ready, self._ready = self._ready, []
        for element in ready:
            yield element
            element.clear()


def _feed(name: str, data: bytes, tree: _Tree) -> Iterator[None]:
    """Give *data* to *tree* a slice at a time, with a stop after each slice.

    Name the encoding, so no declaration in the part can choose another one.
    """
    parser = ElementTree.XMLParser(target=tree, encoding="utf-8")
    try:
        for start in range(0, len(data), _SLICE):
            parser.feed(data[start : start + _SLICE])
            yield
        parser.close()
        yield
    except ElementTree.ParseError as exc:
        raise ParseError(f"The part {name} is not XML: {exc}") from exc


def parse_part(package: zipfile.ZipFile, name: str) -> ElementTree.Element | None:
    """Return the root element of the part *name*, or None when there is none.

    Raise ``ParseError`` for a part that is not XML, and for one past a bound
    of a part.
    """
    data = _xml(package, name)
    if data is None:
        return None
    tree = _Tree(name)
    for _slice in _feed(name, data, tree):
        pass
    return tree.close()


def iter_part(
    package: zipfile.ZipFile, name: str, tag: str
) -> Iterator[ElementTree.Element]:
    """Yield each element *tag* of the part *name*, then clear it.

    Read a large part, such as a worksheet, without a tree of all of it.
    Raise ``ParseError`` as ``parse_part()`` does.
    """
    data = _xml(package, name)
    if data is None:
        return
    tree = _Tree(name, tag)
    for _slice in _feed(name, data, tree):
        yield from tree.ready()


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


def descend(
    node: ElementTree.Element, opens: Callable[[str], bool]
) -> Iterator[ElementTree.Element]:
    """Yield the children of *node*, and those of each child that *opens* accepts.

    *opens* takes the tag of a child. Each element comes before its children,
    as the document writes them. A loop reads any depth, where a call for each
    level fails near 1,000 levels.
    """
    levels = [iter(node)]
    while levels:
        child = next(levels[-1], None)
        if child is None:
            levels.pop()
            continue
        yield child
        if opens(child.tag):
            levels.append(iter(child))


def whole(text: str) -> int | None:
    """Return the whole number that *text* writes, or None when it is none.

    No number of an Office file that a parser reads has more than 10 digits.
    """
    return int(text) if _WHOLE.fullmatch(text) else None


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
        self.need(len(text))
        self._left -= len(text)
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

    def need(self, count: int) -> None:
        """Raise ``ParseError`` when *count* more characters are too many.

        A parser asks before it builds a text that can be far larger than
        the part it comes from.
        """
        if count > self._left:
            raise ParseError(
                f"The chunks of the file hold more than {MAX_TEXT_CHARS} characters. "
                "A long table head repeats in each piece of its table, and a wide "
                "row has a cell for each column."
            )

"""Read an Excel workbook, an xlsx file, as blocks of rows of each sheet.

A sheet is written one row to a line, from its first used column to its
last. Its first row that holds a value is its head. The rows divide into
blocks under ``limit``, and each block starts with the name of the sheet
and the head, so each reads as a table on its own. A block is located by
its cells, such as ``'Budget'!A2:F40``. A second sheet on one part gives
nothing.

A cell shows the value Excel stored, the result of a formula included.
A number shows as stored, so a date shows as its serial number.

Many cells can show one shared string, so a small workbook can show far
more text than it holds. A workbook that shows more than
``MAX_PART_BYTES`` characters fails, as a part of that size does.
"""

import re
from collections.abc import Sequence
from pathlib import Path
from xml.etree.ElementTree import Element
from zipfile import ZipFile

from ish.adapters.parser._limits import MAX_CHUNK_CHARS, short_name
from ish.adapters.parser._ooxml import (
    MAX_PART_BYTES,
    R,
    Rendering,
    S,
    iter_part,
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
from ish.application.ports.parser import ParseError
from ish.domain.chunk import Chunk
from ish.domain.location import CellRange

_REFERENCE = re.compile(r"([A-Z]+)[0-9]+")

_LAST_COLUMN = "XFD"
"""The last column that a sheet of Excel has, number 16,384."""


class XlsxParser:
    """Read a workbook as blocks of rows of each sheet."""

    language = "xlsx"
    suffixes = frozenset({".xlsx", ".xlsm", ".xltx", ".xltm"})
    binary = True

    def __init__(self) -> None:
        self.limit = MAX_CHUNK_CHARS

    def parse(self, path: Path, source: str) -> Sequence[Chunk]:
        """Read the file at *path*. An xlsx file is not text, so *source* is unused."""
        return self.parse_bytes(path, read_file(path))

    def parse_bytes(self, path: Path, data: bytes) -> Sequence[Chunk]:
        """Return the blocks of rows of each sheet of the workbook in *data*."""
        rendering = Rendering(path, self.language)
        with open_package(data) as package:
            main = main_part(package)
            workbook = parse_part(package, main)
            rels = relationships(package, main)
            shared = _shared_strings(package, related(rels, "/sharedStrings"))
            budget = _Budget(MAX_PART_BYTES)
            sheets = workbook.find(f"{S}sheets") if workbook is not None else None
            for sheet in sheets if sheets is not None else ():
                rel = rels.get(sheet.get(f"{R}id", ""))
                if rel is None or not rel[0].endswith("/worksheet"):
                    continue
                if not package.is_new(rel[1]):
                    continue
                rows = _rows(package, rel[1], shared, budget)
                self._blocks(rendering, short_name(sheet.get("name", "")), rows)
        return rendering.chunks

    def _blocks(
        self, rendering: Rendering, name: str, rows: list[tuple[int, dict[int, str]]]
    ) -> None:
        if not rows:
            return
        first = min(min(cells) for _, cells in rows)
        last = max(max(cells) for _, cells in rows)
        # An empty cell writes three characters, so few values can write much.
        rendering.need(3 * len(rows) * (last - first + 1))
        lines = [
            row_line([cells.get(column, "") for column in range(first, last + 1)])
            for _, cells in rows
        ]
        head, body = lines[0], lines[1:]
        pieces = row_pieces(f"{name}\n{head}", body, self.limit) or [range(0)]
        for index, piece in enumerate(pieces):
            top = rows[0][0] if index == 0 else rows[piece.start + 1][0]
            bottom = rows[piece.stop][0] if piece else top
            cells = f"{_column(first)}{top}:{_column(last)}{bottom}"
            text = "\n".join([name, head, *(body[i] for i in piece)])
            rendering.add(text, "sheet", name, CellRange(name, cells))


def _shared_strings(package: ZipFile, parts: list[str]) -> list[str]:
    """Return the text of each shared string, in order."""
    if not parts:
        return []
    return [_text(item) for item in iter_part(package, parts[0], f"{S}si")]


def _text(item: Element) -> str:
    """Return the text of a string item, with no phonetic reading.

    A phonetic reading repeats the text it reads, in another script.
    """
    phonetic = {id(t) for run in item.findall(f"{S}rPh") for t in run.iter(f"{S}t")}
    return "".join(t.text or "" for t in item.iter(f"{S}t") if id(t) not in phonetic)


class _Budget:
    """Count the characters a workbook shows, and stop it past a limit."""

    def __init__(self, limit: int) -> None:
        self.left = limit

    def spend(self, text: str) -> None:
        """Take the length of *text*, or raise ``ParseError`` past the limit."""
        self.left -= len(text)
        if self.left < 0:
            raise ParseError(
                "The workbook shows more text than one part may hold, "
                f"{MAX_PART_BYTES // (1024 * 1024)} MB."
            )


def _rows(
    package: ZipFile, part: str, shared: list[str], budget: _Budget
) -> list[tuple[int, dict[int, str]]]:
    """Return each row of the sheet *part* that holds a value, with its cells.

    A row or a cell may leave out its reference. It then follows the one
    before it.
    """
    rows: list[tuple[int, dict[int, str]]] = []
    number = 0
    for row in iter_part(package, part, f"{S}row"):
        given = whole(row.get("r", ""))
        number = number + 1 if given is None else given
        cells: dict[int, str] = {}
        column = 0
        for cell in row.findall(f"{S}c"):
            matched = _REFERENCE.fullmatch(cell.get("r", ""))
            column = _index(matched[1]) if matched else column + 1
            value = _value(cell, shared)
            budget.spend(value)
            if value.strip():
                cells[column] = value
        if cells:
            rows.append((number, cells))
    return rows


def _value(cell: Element, shared: list[str]) -> str:
    """Return the value a cell shows, as text."""
    kind = cell.get("t", "n")
    if kind == "inlineStr":
        inline = cell.find(f"{S}is")
        return _text(inline) if inline is not None else ""
    stored = cell.find(f"{S}v")
    value = (stored.text or "") if stored is not None else ""
    if kind == "s":
        index = whole(value)
        return shared[index] if index is not None and index < len(shared) else ""
    if kind == "b":
        return "TRUE" if value == "1" else "FALSE"
    if kind == "n" and value:
        return _number(value)
    return value


def _number(value: str) -> str:
    """Return a stored number as the shortest text that reads back as it."""
    try:
        number = float(value)
    except ValueError:
        return value
    text = repr(number)
    return text[:-2] if text.endswith(".0") else text


def _index(letters: str) -> int:
    """Return the number of a column: 1 for ``A``, 27 for ``AA``.

    Raise ``ParseError`` for a column past ``_LAST_COLUMN``. The line of a
    row has a cell for each column, so one false name can fill the memory.
    """
    if (len(letters), letters) > (len(_LAST_COLUMN), _LAST_COLUMN):
        raise ParseError(
            f"A cell is in column {letters[:8]}, past {_LAST_COLUMN}, the last "
            "column of a sheet."
        )
    number = 0
    for letter in letters:
        number = number * 26 + ord(letter) - ord("A") + 1
    return number


def _column(number: int) -> str:
    """Return the letters of a column: ``A`` for 1, ``AA`` for 27."""
    letters = ""
    while number:
        number, rest = divmod(number - 1, 26)
        letters = chr(ord("A") + rest) + letters
    return letters

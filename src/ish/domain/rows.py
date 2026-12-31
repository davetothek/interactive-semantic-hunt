"""The names that the rows of a table define.

A reference table has a row for each setting, and the first cell of the row is the
name of that setting. The symbol of the table names none of them, so a store keeps
the names of the rows apart, and a query of one such name finds the table.

The first cell of a row is a name when it is one identifier, as ``is_identifier()``
decides. Every other cell, a first cell of prose, and the head of a table give nothing.

A long table divides into pieces, also in the middle of a row. ``row_names()``
reads the pieces in order, so each one gets the names of its own lines.
"""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from heapq import heappop, heappush
from itertools import islice, repeat, takewhile, zip_longest

from ish.domain.chunk import Chunk
from ish.domain.text import fenced_lines, fences, split_lines
from ish.domain.words import is_identifier, nfc, words_in

# The kinds of a chunk of a document. A chunk of code holds no table.
_KINDS = frozenset({"document", "page", "section", "sheet", "slide", "table"})

# How many characters of one chunk are read for names. That is more than an
# embedding model reads, so no vector stands for what follows.
MOST_ROW_CHARS = 256 * 1024

# How long a name can be, and how many names one chunk can have. A chunk of
# 8,000 characters has room for 1,600 rows with a name of three letters.
LONGEST_ROW_NAME = 200
MOST_ROW_NAMES = 2_000

# How many lines and cells of one file are read, all its chunks together. A cell of
# six characters can stand in its table 9,999 times, and a file can include one part
# thousands of times. A table of 80,000 rows of three cells, with a cell on each line,
# takes nearly all of it. The largest file of two public specifications takes a
# twentieth.
MOST_ROW_STEPS = 500_000


@dataclass(slots=True)
class _Work:
    """How many steps the rest of a file can take."""

    left: int


def row_names(chunks: Sequence[Chunk]) -> list[list[str]]:
    """Return the names that the rows of each of *chunks* define, each name once.

    *chunks* are those of one file, in the order that its parser gives. A chunk on
    the lines right after another one of its name goes on with the same text. The
    chunks past ``MOST_ROW_STEPS`` give no name.
    """
    found: list[list[str]] = []
    before: Chunk | None = None
    reader: _AsciiDoc | _Lines | None = None
    work = _Work(MOST_ROW_STEPS)
    for chunk, after in zip_longest(chunks, chunks[1:]):
        if chunk.kind not in _KINDS or work.left <= 0:
            reader = None
            found.append([])
            continue
        # An include that is cut ends in the middle of a line. The next one is another.
        cut = chunk.kind == "table" and before and not before.text.endswith("\n")
        if reader is None or before is None or cut or not _goes_on(before, chunk):
            # A table that is a chunk of its own starts below its attributes.
            whole = chunk.kind != "table"
            adoc = chunk.language == "asciidoc"
            reader = _AsciiDoc(whole, work) if adoc else _Lines()
        before = chunk
        text = chunk.text
        if after is not None and _goes_on(chunk, after):
            text = _with_gap(text, after.text)
        text = text[:MOST_ROW_CHARS]
        work.left -= text.count("\n") + 1
        # A long cell can stand in its table thousands of times, so read each text once.
        names = map(_name_in, dict.fromkeys(reader.first_cells(text)))
        found.append(list(islice(dict.fromkeys(filter(None, names)), MOST_ROW_NAMES)))
    return found


def _goes_on(before: Chunk, chunk: Chunk) -> bool:
    """Return True when *chunk* is the next piece of the text that *before* is of."""
    return (before.symbol, before.kind, before.end_line + 1) == (
        chunk.symbol,
        chunk.kind,
        chunk.start_line,
    )


def _with_gap(text: str, after: str) -> str:
    """Return *text* with the blank line below the head of its table.

    A table can divide right below a head of one line. The blank line that makes the
    line a head is then in *after*, the next piece, below its copy of the head.
    """
    held = text.removesuffix(_CLOSE)
    last = held[held.rfind("\n", 0, -1) + 1 :]
    gap = "\n" if f"{_CLOSE}{last}\n\n" in after else ""
    return f"{held}{gap}{text[len(held) :]}"


# The line that the parser of AsciiDoc adds to a piece that ends inside a table.
_CLOSE = "|===\n"

# An anchor before the text of a cell, what marks a text as code or as strong, and
# a text that its underscores mark as italic. In code they belong to the name.
_ANCHOR = re.compile(r"\[\[[^\[\]]*\]\]")
_MARKS = " \t\r\n`*+"
_ITALIC = re.compile(r"_(?!_)(.*)(?<!_)_")


def _name_in(cell: str) -> str:
    """Return the identifier that the whole of *cell* is, or nothing."""
    cell = cell.strip()
    if anchor := _ANCHOR.match(cell):
        cell = cell[anchor.end() :]
    # Markdown can write an underscore as ``\_``.
    name = cell.strip(_MARKS).replace("\\_", "_")
    if len(name) > LONGEST_ROW_NAME:
        return ""
    name = nfc(name)
    if "`" not in cell and (italic := _ITALIC.fullmatch(name)):
        name = italic[1]
    if not name or name[0].isdecimal():
        return ""
    one = words_in(name, underscores=True) == [name]
    return name if one and is_identifier(name) and any(map(str.isalpha, name)) else ""


class _Lines:
    """Read tables with a row on each line: Markdown, Office, and PDF.

    The first line of a table is its head. A row starts with a pipe, as its head
    does. Below a rule of hyphens, as Markdown writes it, a row needs none there.
    """

    def __init__(self) -> None:
        # The mark of the block of code that the last piece left open.
        self._fence = ""
        # The kind of the line above: no line of a table, a line that holds a pipe,
        # one that starts with a pipe, or the rule or a row below it.
        self._above = _TEXT

    def first_cells(self, text: str) -> Iterator[str]:
        """Yield the first cell of each row of *text*, the next piece."""
        opened = f"{self._fence}\n" if self._fence else ""
        blocks = fences(opened + text)
        self._fence = blocks[-1].mark if blocks and not blocks[-1].closed else ""
        code = fenced_lines(opened + text)[bool(opened) :]
        for line, is_code in zip(split_lines(text), code, strict=False):
            if is_code or "|" not in line:
                self._above = _TEXT
                continue
            start = line.lstrip()
            leads = start.startswith("|")
            if self._above != _TEXT and not line.strip("|-: \t\r\n"):
                self._above = _RULE
            elif self._above == _RULE or (self._above == _PIPE_FIRST and leads):
                yield start.removeprefix("|").partition("|")[0]
            else:
                self._above = _PIPE_FIRST if leads else _PIPE_LATER


_TEXT, _PIPE_LATER, _PIPE_FIRST, _RULE = range(4)

# A table of AsciiDoc opens and closes on a line of a pipe and equal signs.
_DELIMITER = re.compile(r"\|={3,}\s*$")
# A block with no markup in it: a listing, a literal, a passthrough, or a comment. Its
# line holds the mark alone, or three backquotes and what the block is written in.
_VERBATIM = re.compile(r"(-{4,}|\.{4,}|\+{4,}|/{4,})\s*$|(`{3})(?!`)")
_HEADING = re.compile(r"=+\s")
# A directive that the parser of the document leaves in the text.
_DIRECTIVE = re.compile(r"(?:include|ifn?def|ifeval|endif)::")

# A pipe that starts a cell, and what can stand before it: how many columns and
# rows the cell covers, or how many times it stands there, its place, and its style.
_PIPE = re.compile(r"(?<!\\)\|")
_SPEC = re.compile(
    r"[ \t](?:(\d{1,4})?(?:\.(\d{1,4}))?([+*]))?"
    r"(?:[<^>](?:\.[<^>]?)?|\.[<^>])?[a-z]?$"
)
_LONGEST_SPEC = 25

# The columns that the attributes of a table count, and those that say of the head.
_COLS = re.compile(r"\bcols\s*=\s*(?:\"([^\"]*)|'([^']*)|([^,\]\s]*))")
_TIMES = re.compile(r"\s*(\d{1,4})\*")
# The options of a table: ``%header`` in the first attribute, or a value of
# ``options`` or ``opts``. An id or a role can hold the same word.
_FIRST_ATTRIBUTE = re.compile(r"\[\"?([^,=\"'\[\]\s]*)")
_SHORT_OPTION = re.compile(r"%([^%.#]+)")
_OPTIONS = re.compile(
    r"[\[,]\s*(?:options|opts)\s*=\s*(?:\"([^\"]*)|'([^']*)|([^,\]]*))"
)
# A table whose cells no pipe divides.
_OTHER_FORMAT = re.compile(r"\bseparator\s*=|\bformat\s*=(?!\s*[\"']?psv)")

# What stands above a cell: another cell, a blank line, or a comment. The marker of
# a tag is a comment.
_CELL, _BLANK, _COMMENT = range(3)


@dataclass(slots=True)
class _Cell:
    """One cell of a table, with the line of its pipe and what stands above it."""

    text: str
    line: int
    above: int
    # Whether its pipe starts the line.
    leads: bool
    wide: int = 1
    high: int = 1


def _cells_in(lines: Sequence[str], above: int, work: _Work) -> tuple[list[_Cell], int]:
    """Return the cells of *lines* that *work* allows, and what stands below them.

    A repeated cell is there as many times as it stands in the table. A cell that
    stands there zero times is a step too. *above* is what stands above the first
    line.
    """
    cells: list[_Cell] = []
    parts: list[str] = []
    cell = _Cell("", 0, above, leads=False)
    times = 0

    def close() -> None:
        cell.text = "".join(parts)
        stands = min(times, work.left)
        cells.extend(repeat(cell, stands))
        work.left -= max(1, stands)

    for number, line in enumerate(lines):
        if not line.strip():
            above = above or _BLANK
        if line.startswith("//"):
            above = _COMMENT
        if line.startswith("//") or _DIRECTIVE.match(line):
            continue
        *before, last = _PIPE.split(line)
        for at, part in enumerate(before):
            # A specifier stands after a space, or at the start of the line.
            part = part if at else " " + part
            spec = _SPEC.search(part[-_LONGEST_SPEC:])
            parts.append(part[: len(part) - len(spec[0])] if spec else part)
            close()
            wide, high, sign = spec.groups() if spec else (None, None, None)
            cell = _Cell("", number, above, leads=not at and bool(spec))
            times = int(wide or 1) if sign == "*" else 1
            if sign == "+":
                cell.wide, cell.high = int(wide or 1), int(high or 1)
            parts, above = [], _CELL
        parts.append(last)
    close()
    return cells, above


def _options_in(attributes: str) -> set[str]:
    """Return the options that the lines of *attributes* name."""
    found: set[str] = set()
    for line in split_lines(attributes):
        if first := _FIRST_ATTRIBUTE.match(line):
            found.update(_SHORT_OPTION.findall(first[1]))
        for values in _OPTIONS.findall(line):
            found.update(value.strip() for value in "".join(values).split(","))
    return found


class _Table:
    """The rows of one table, over each piece that holds a part of it."""

    def __init__(
        self, attributes: str, work: _Work, *, delimited: bool, whole: bool
    ) -> None:
        """Read a table with a delimiter or without one.

        A table that is not *whole* can have attributes that nobody read, so one
        cell in its first line does not say that it has one column.
        """
        self.attributes = attributes
        self.delimited = delimited
        self._other_format = bool(_OTHER_FORMAT.search(attributes))
        self._work = work
        self._whole = whole
        # How many columns there are, 0 when nothing counts them, or None when no
        # cell is read yet. With no count, a gap above a cell starts a row.
        self._columns: int | None = None
        self._commented = False
        # What stands above the next cell.
        self._above = _CELL
        # The lines above the first blank line, and whether that line came. A later
        # piece of the table can repeat them, because its head is there.
        self._top: list[str] | None = None
        self._top_ends = False
        # How many cells stand above the first blank line.
        self._opening = 0
        self._has_head = False
        # The row and how many of its places are taken: by its own cells, and by
        # cells from the rows above. A cell over rows frees its places at its end.
        self._row = self._own = self._over = 0
        self._starting = 0
        # A heap of the row below each cell over rows, with the width of the cell. A
        # table can have thousands of them.
        self._ends: list[tuple[int, int]] = []
        # The first row whose first place no cell from above takes.
        self._free = 0

    def first_cells(self, lines: Sequence[str], *, cut: bool) -> Iterator[str]:
        """Yield the first cell of each row of *lines*, the next part of the table.

        The last cell is not whole when the text is *cut*, so leave it out.
        """
        if self._other_format:
            return
        lines = self._new_lines(lines)
        cells, self._above = _cells_in(lines, self._above, self._work)
        if cut:
            cells = cells[:-1]
        if self._columns is None and cells:
            blank = next((at for at, line in enumerate(lines) if not line.strip()), 0)
            opening = sum(cell.line < blank for cell in cells)
            width = sum(cell.line == cells[0].line for cell in cells)
            self._opening = self._opening or opening
            self._columns = _columns_in(self.attributes, width)
            if width == 1 and not self._whole and not self.attributes:
                self._columns = self._guess(cells[opening:])
                if self._columns is None:
                    return
            options = _options_in(self.attributes)
            one_line = opening == width >= self._columns > 0
            self._has_head = self.delimited and (
                "header" in options or (one_line and "noheader" not in options)
            )
            if not self._columns and self._has_head:
                cells = cells[opening:]
        for cell in cells:
            is_head = self._row == 0 and self._has_head and self._columns
            if self._starts_a_row(cell) and not is_head:
                yield cell.text
        if cut:
            self._start_anew()

    def _new_lines(self, lines: Sequence[str]) -> Sequence[str]:
        """Return *lines* without the head that a later piece repeats.

        The parser of the document writes the lines above the first blank line of
        the table again, and a blank line. Below it, the text goes on where the last
        piece ends. That can be in the middle of a cell, or inside the head.
        """
        top = list(takewhile(str.strip, lines))
        below = lines[len(top) + 1 :]
        if self._top is None:
            self._top = []
        elif 0 < len(top) < len(lines) and top[: len(self._top)] == self._top:
            rest = top[len(self._top) :]
            if self._top_ends:
                repeats = not rest
            else:
                # What the last piece did not hold of the head comes again below it.
                after = "".join(below[len(rest) : len(rest) + 1]).strip()
                repeats = below[: len(rest)] == rest and not after
            if repeats:
                lines = below
        if not self._top_ends:
            new = list(takewhile(str.strip, lines))
            self._top += new
            self._top_ends = len(new) < len(lines)
        return lines

    def _guess(self, body: Sequence[_Cell]) -> int | None:
        """Return how many columns there are, from the cells below the opening.

        The opening is one row, a head or not, so it counts them. With a gap above
        a later cell, the gaps say more, so return 0. Return None when a table with
        a delimiter shows no more than its opening.
        """
        if not body and self.delimited:
            return None
        gaps = any(cell.above for cell in body[1:])
        return 0 if gaps else self._opening

    def _starts_a_row(self, cell: _Cell) -> bool:
        """Put *cell* in the next place, and return True for the first of a row."""
        if not self._columns:
            self._commented = self._commented or cell.above == _COMMENT
            gap = cell.above == _COMMENT or (cell.above and not self._commented)
            starts = cell.leads and bool(gap or not self._own)
            self._own += 1
            return starts
        starts = not self._own and self._row >= self._free
        wide = min(cell.wide, self._columns - self._own - self._over)
        self._own += wide
        if cell.high > 1:
            end = self._row + cell.high
            heappush(self._ends, (end, wide))
            self._starting += wide
            self._free = end if starts else self._free
        if self._own + self._over == self._columns:
            self._row += 1
            self._over += self._starting
            self._own = self._starting = 0
            # Go on to the next row with a free place.
            while self._ends and (
                self._ends[0][0] <= self._row or self._over == self._columns
            ):
                end, wide = heappop(self._ends)
                self._row = end
                self._over -= wide
        return starts

    def _start_anew(self) -> None:
        """Take the next cell as the first of a row, because a cut hides the others."""
        self._row += 1
        self._own = self._over = self._starting = 0
        self._ends.clear()
        self._free = self._row


def _columns_in(attributes: str, width: int) -> int:
    """Return how many columns *attributes* count, or the *width* of the first line.

    Return 0 when an attribute of the document holds the count, and the first line
    has one cell.
    """
    cols = _COLS.search(attributes)
    value = next(filter(None, cols.groups()), "").strip() if cols else ""
    if "{" in value or (not value and "{" in attributes):
        return width if width > 1 else 0
    if value.isdecimal() and len(value) < 5:
        return max(1, int(value))
    if not value:
        return width
    columns = value.split("," if "," in value else ";")
    times = (_TIMES.match(column) for column in columns)
    return sum(max(1, int(time[1])) if time else 1 for time in times)


class _AsciiDoc:
    """Read the tables of AsciiDoc, and rows that a file holds for others to include.

    The parser of the document closes a table at the end of a piece. It opens the
    table again at the start of the next one, with its attributes and its head.
    """

    def __init__(self, whole: bool, work: _Work) -> None:
        self._work = work
        # Whether the text holds the attributes of its first table.
        self._whole = whole
        # The lines of attributes above, and whether a line of text follows them,
        # such as a title.
        self._attributes: list[str] = []
        self._titled = False
        # The comment on the line above, such as the marker of a tag.
        self._comment = ""
        # The line that ends the block of code that is open.
        self._block = ""
        self._table: _Table | None = None
        self._held: list[str] = []
        # The table that the text ends with. The next piece can go on with it, because
        # a piece that divides a table closes it on its last line.
        self._last: _Table | None = None

    def first_cells(self, text: str) -> Iterator[str]:
        """Yield the first cell of each row of *text*, the next piece."""
        lines = split_lines(text)
        again = self._last or self._table
        first = next((line for line in lines if not line.startswith("[")), "")
        if again is not None and again.delimited and _DELIMITER.match(first):
            attributes = "".join(lines[: lines.index(first)])
            # The piece repeats the last line of the attributes, or none.
            if again.attributes.endswith(attributes):
                lines = lines[lines.index(first) + 1 :]
                self._table, self._last = again, None
        for line in lines:
            yield from self._read(line)
        if self._table is not None:
            yield from self._rows(cut=not text.endswith("\n"))

    def _rows(self, *, cut: bool = False) -> Iterator[str]:
        """Yield the first cell of each row of the lines held of the open table."""
        held, self._held = self._held, []
        if self._table is not None:
            yield from self._table.first_cells(held, cut=cut)

    def _read(self, line: str) -> Iterator[str]:
        """Read one line, and yield the first cells of a table that ends there."""
        ends = _DELIMITER.match(line)
        table = self._table
        if table is not None and table.delimited:
            if not ends:
                self._held.append(line)
                return
            yield from self._rows()
            self._table, self._last = None, table
            return
        if table is not None:
            if not (ends or _VERBATIM.match(line) or _HEADING.match(line)):
                self._held.append(line)
                # It can also be the attributes of the table that ends these rows.
                if line.startswith("["):
                    self._attributes.append(line)
                else:
                    self._attributes.clear()
                return
            yield from self._rows()
            self._table = None
        self._start(line)

    def _start(self, line: str) -> None:
        """Read a line outside a table, which can open one."""
        self._last = None
        comment, self._comment = self._comment, ""
        if self._block:
            self._block = "" if line.rstrip() == self._block else self._block
        elif verbatim := _VERBATIM.match(line):
            self._block = verbatim[1] or verbatim[2]
        elif _DELIMITER.match(line):
            attributes = "".join(self._attributes)
            self._table = _Table(
                attributes, self._work, delimited=True, whole=self._whole
            )
            self._attributes.clear()
        elif line.startswith("["):
            self._attributes.append(line)
            self._titled = False
        elif line.startswith("//"):
            self._comment = line
        elif line.strip():
            if self._titled:
                self._attributes.clear()
            self._titled = True
            before, pipe, _ = line.partition("|")
            if pipe and _SPEC.fullmatch(" " + before[: _LONGEST_SPEC + 1]):
                self._table = _Table("", self._work, delimited=False, whole=False)
                self._held = [comment, line]

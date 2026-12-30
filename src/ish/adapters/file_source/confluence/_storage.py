"""Turn the storage format of a Confluence page into Markdown.

The storage format is XML with the elements of HTML and those of
Confluence, whose names start with ``ac:`` or ``ri:``. ``markdown()`` reads
it with expat in one pass, and keeps the open elements in a list, so a page
of any depth takes no call for each level. It reads no network, no clock,
and no file, so the same page gives the same bytes.

``_Page`` holds the text. An element opens with a method that returns what
to do at its end. The words of a page go into one line at a time, through
``_Page._say()``, which leaves no newline in them. A paragraph, a heading,
an item, and a cell each end the line. So no text of a page can start a
line of its own, where it could read as a heading or as a fence.

The server decides how large a page is. Each limit below bounds the memory
and the time of one page. A page past a limit still gives a text: its title,
a note that says why, and its words with the tags removed. So does a page
that is not well-formed. After an error, each refresh would ask the server
for the page again. A page of more than ``MAX_CHARS`` characters gives its
title and the note alone.
"""

import itertools
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from html import unescape
from html.entities import html5, name2codepoint
from urllib.parse import unquote, urljoin
from xml.parsers import expat

from ish.domain.text import storable

# The version of the text that this module makes of a page. Raise it with
# each change of that text, because a source reads a page again only when
# its stamp changes.
CONVERTER = 1

# The most characters of a page, and of the text that it becomes. A cell
# over many rows and a deep list repeat text, so a small page can grow.
MAX_CHARS = 16 * 1024 * 1024
# The most characters of a title. Confluence allows 255.
MAX_TITLE = 1_000
# The most elements one inside another.
MAX_DEPTH = 200
# The most columns of a table, and the most cells of all tables of a page.
# A cell over rows counts once in each row.
MAX_COLUMNS = 1_000
MAX_CELLS = 1_000_000
# The most attributes of one tag, and the most different names of the tags
# and the attributes of a page. The parser keeps each name.
MAX_NAMES = 10_000
# A web address with more characters loses its query part.
LONG_ADDRESS = 200
# The most characters of an address that is joined to the one of the page.
# Python 3.12 and 3.13 keep the last 128 addresses that they split.
MAX_JOINED = 8_000

# The parser reads all attributes of a tag before it gives the tag. Only a
# long tag can hold too many, so count the attributes of a long tag alone.
_LONG_TAG = re.compile(rf"<[^<]{{{4 * MAX_NAMES}}}")
_TAG = re.compile(
    r"<[^\s<>\"'=]++"
    r"(?:\s++[^\s<>\"'=]++\s*+=\s*+(?:\"[^\"<]*+\"|'[^'<]*+'))*+"
)

# What XML does not allow, what a terminal obeys, and what takes no width.
_UNSEEN = re.compile(
    "[\x00-\x08\x0e-\x1f\x7f-\x84\x86-\x9f\xad\u200b-\u200f\u202a-\u202e"
    "\u2060-\u206f\ufeff\ufffe\uffff]"
)
_SPACES = re.compile(r"[^\S ]\s*| \s+")
_LINE_BREAK = re.compile(r"[\x0b\x0c]")

# The start of a line that reads as a heading or as a fence.
_MARKUP = re.compile(r"(?m)^(?=#+(?:\s|\Z)|`{3}|~{3})")
_BACKTICK_FENCE = re.compile(r"(?m)^([^\S\n]*)(?=`{3})")
_TILDE_FENCE = re.compile(r"(?m)^[^\S\n]*~{3}")
_BACKTICKS = re.compile("`+")
_LANGUAGE = re.compile(r"[\w+#./-]{1,40}")
_POWER = re.compile(r"[-+\u2212]?\d+|[a-z]", re.IGNORECASE)
_WHOLE = re.compile(r"\s*([0-9]{1,9})")
# The start of an address that a link can show.
_WEB = re.compile(r"mailto:|[a-z][a-z0-9+.-]{0,30}://", re.IGNORECASE)

# ``_Page._separate()`` leaves this mark between two items of a cell. No
# text holds one, because ``_UNSEEN`` takes it away.
_STOP = "\0"
_STOPS = re.compile(rf"[ {_STOP}]*{_STOP}[ {_STOP}]*")
_EDGE = f" {_STOP}"

# The document type gives the entities of HTML. It also names a part outside
# the page, which nothing reads. Because of that name, an unknown entity is no
# error, and the parser gives it to ``_Page.entity()``. The page stands inside
# an element, where a document type is an error. So a page defines no entity.
_HEAD = (
    '<!DOCTYPE page SYSTEM "none" ['
    + "".join(
        f'<!ENTITY {name} "&#{code};">'
        for name, code in name2codepoint.items()
        if name not in ("amp", "lt", "gt", "quot")
    )
    + "]><page>"
)
_TAIL = "</page>"

End = Callable[[], None]
"""What to do at the end of an element."""

Show = Callable[[str], str]
"""Return a text the way that an element shows it."""


class _PastLimit(Exception):
    """A page holds more than a limit allows. The text follows "This page"."""


def markdown(title: str, storage: str, address: str) -> str:
    """Return the page *storage*, in the storage format, as Markdown.

    Write *title* as the first heading, and each heading of the page one
    level below its own. *address* is the web address of the page. A link
    of the page can be relative to it.

    A web link keeps its address. An address of more than ``LONG_ADDRESS``
    characters with a readable text loses its query part. Such a query is a
    saved search or a session. It fills a chunk with letters that say
    nothing, and the text and the rest of the address say where it leads.
    A relative address of more than ``MAX_JOINED`` characters shows its text
    alone.

    Never raise an error for the content of a page.
    """
    if len(storage) > MAX_CHARS:
        return without_text(title, f"holds more than {MAX_CHARS:,} characters")
    head = _head(title)
    storage = _UNSEEN.sub("", _LINE_BREAK.sub(" ", storable(storage)))
    try:
        return _converted(head, storage, address)
    except expat.ExpatError:
        reason = "is not well-formed"
    except _PastLimit as exc:
        reason = str(exc)
    start = f"{head}\n\n{_note(reason, 'its text has no structure here')}\n\n"
    return start + _bare(storage)[: MAX_CHARS - len(start) - 1].rstrip() + "\n"


def without_text(title: str, reason: str) -> str:
    """Return the text of a page that is too large to convert: its *title*, and why.

    *reason* follows "This page".
    """
    note = _note(reason, "its text is only on the wiki page")
    return f"{_head(title)}\n\n{note}\n"


def _head(title: str) -> str:
    return f"# {_line(title)[:MAX_TITLE].rstrip() or 'no title'}"


def _note(reason: str, result: str) -> str:
    return f"**Note: This page {reason}, so {result}.**"


def _line(text: str) -> str:
    """Return *text* on one line, with one space between two words."""
    return _SPACES.sub(" ", _UNSEEN.sub("", storable(text))).strip()


def _whole(text: str | None) -> int:
    """Return the number that *text* starts with, or 1 for none and for 0."""
    found = _WHOLE.match(text or "")
    return max(1, int(found[1])) if found else 1


# The elements that end the line before them, and the line in them.
_BLOCKS = frozenset(
    (
        "p div dl dt dd hr caption address article section header footer figure "
        "figcaption ac:layout ac:layout-section ac:layout-cell ac:caption"
    ).split()
)
_HEADINGS = {f"h{level}": min(level + 1, 6) for level in range(1, 7)}
# The elements whose text a reader of the page does not see.
_HIDDEN = frozenset(("ac:placeholder", "ac:task-id", "ac:task-uuid"))
# The elements that say how to show what is around them.
_SETTINGS = frozenset(("ac:parameter", "ac:default-parameter", "ac:task-status"))

# The attribute that names each resource. A person has an opaque key alone.
_RESOURCES = {
    "ri:page": "ri:content-title",
    "ri:blog-post": "ri:content-title",
    "ri:attachment": "ri:filename",
    "ri:url": "ri:value",
    "ri:space": "ri:space-key",
    "ri:shortcut": "ri:parameter",
}

# The macros that put their body in a box, and the word for each.
_BOXES = {
    "info": "Info",
    "note": "Note",
    "tip": "Tip",
    "warning": "Warning",
    "panel": "Panel",
}
# The macros that only arrange their body.
_FRAMES = frozenset(
    "code noformat expand details excerpt section column toc-zone".split()
)
_FILES = frozenset("view-file viewpdf viewdoc viewxls viewppt multimedia".split())
_DIAGRAMS = frozenset("drawio drawio-sketch inc-drawio gliffy".split())
# The macros whose text the server makes from other pages.
_ONLY_ON_THE_WIKI = frozenset(
    (
        "attachments blog-posts children content-report-table contentbylabel "
        "contributors detailssummary gallery livesearch pagetree pagetreesearch "
        "profile-picture recently-updated roadmap tasks-report-macro"
    ).split()
)
# The macros that leave nothing: a reader of the file misses no text.
_SILENT = frozenset(("toc", "anchor"))


@dataclass(slots=True)
class _Target:
    """The first resource inside a link, an image, or a parameter.

    ``show`` shows a text as a link to its web address, once a line needs it.
    """

    tag: str = ""
    name: str = ""
    show: Show | None = None


@dataclass(slots=True)
class _Mark:
    """An open element that changes how its text shows, such as bold.

    Attributes:
        kind: What it is. A second one inside it changes nothing.
        start: The piece of the line where its text starts.
        show: Return its text the way it shows. For a link with no text,
            the text to show is empty.
        shown: True when a line before this one shows a part of it.
    """

    kind: str
    start: int
    show: Show
    shown: bool = False


@dataclass(slots=True)
class _Level:
    """An open item of a list, or a quote.

    Attributes:
        first: What stands before its first line, such as ``"1. "``.
        rest: What stands before each other line. It starts with what the
            levels around this one put there.
    """

    first: str
    rest: str


@dataclass(slots=True)
class _List:
    """An open list, and the number of its next item. None is a bullet."""

    number: int | None
    empty: bool = True


@dataclass(slots=True)
class _Macro:
    """An open macro, with what its parameters say and its plain body.

    Confluence writes the parameters of a macro before its body.
    """

    name: str
    values: dict[str, str] = field(default_factory=dict)
    code: str | None = None
    opened: bool = False

    def first(self, *names: str) -> str:
        """Return the value of the first of the parameters *names* that has one."""
        return next((v for name in names if (v := self.values.get(name))), "")


class _Table:
    """The rows of the outer table, one cell after another."""

    def __init__(self, page: "_Page") -> None:
        self._page = page
        self._size = 0
        self._rows: list[list[str]] = []
        self._row: list[str] = []
        # For each column that a cell above covers: the rows left, and its text.
        self._over: dict[int, tuple[int, str]] = {}

    def add(self, text: str, columns: int, rows: int) -> None:
        """Add a cell over *columns* and *rows*, after the cells from above."""
        self._cover()
        start = len(self._row)
        if start >= MAX_COLUMNS:
            raise _PastLimit(f"has a table of more than {MAX_COLUMNS:,} columns")
        for column in range(start, min(start + columns, MAX_COLUMNS)):
            self._over.pop(column, None)
            if rows > 1:
                self._over[column] = (rows - 1, text)
            self._append(text)
            text = ""

    def end_row(self) -> None:
        """End the row. A row with no text leaves nothing."""
        last = max(self._over, default=-1)
        self._cover()
        while len(self._row) <= last:
            self._append("")
            self._cover()
        row, self._row = self._row, []
        self._page.count_cells(len(row))
        if any(row):
            self._rows.append(row)

    def end_part(self) -> None:
        """End the head or the body of the table, and each cell over its rows."""
        self._over.clear()

    def _cover(self) -> None:
        """Add the cells from above that come next in the row."""
        while found := self._over.pop(column := len(self._row), None):
            left, text = found
            if left > 1:
                self._over[column] = (left - 1, text)
            self._append(text)

    def _append(self, text: str) -> None:
        """Add one column to the row, and count its text before the next one.

        A link around a table repeats its address in each cell, so one row can
        hold far more than the page.
        """
        self._size += len(text)
        self._page.need(self._size)
        self._row.append(text)

    def text(self) -> str:
        """Return the table, or nothing when it has no text.

        Write no column that only a wide cell reaches. The first row and the
        line below it tell a reader how many columns there are, so a short
        row stays short.
        """
        if self._row:
            self.end_row()
        if not self._rows:
            return ""
        width = max(
            next(n for n in range(len(row), 0, -1) if row[n - 1]) for row in self._rows
        )
        head = self._rows[0]
        head += [""] * (width - len(head))
        lines = [f"| {' | '.join(row[:width])} |" for row in self._rows]
        lines.insert(1, "|" + "---|" * width)
        return "\n".join(lines)


class _Page:
    """The Markdown of one page, built from the events of the parser."""

    def __init__(self, head: str, address: str, names: dict[str, str]) -> None:
        self._address = address
        self._names = names
        self._left = MAX_CHARS - len(head) - 1
        self._cells = 0
        # The blocks so far, each with the newlines before it.
        self._blocks = [head]
        # True when the next block follows with no empty line between.
        self._tight = False
        # The pieces of the open line, and the marks that are open in it.
        self._pieces: list[str] = []
        self._marks: list[_Mark] = []
        # The text that keeps its lines, while an element collects it.
        self._raw: list[str] | None = None
        # What each open element does at its end, the last one last.
        self._ends: list[End | None] = []
        self._level = 0
        self._levels: list[_Level] = []
        # How many of the levels have a line, counted from the outer one. A line
        # is the first one of each open level that has none.
        self._begun = 0
        self._lists: list[_List] = []
        self._done = False
        self._macros: list[_Macro] = []
        self._targets: list[_Target] = []
        self._table: _Table | None = None
        self._cell = False

    # The events of the parser.

    def start(self, tag: str, attributes: dict[str, str]) -> None:
        """Open the element *tag*."""
        if len(self._ends) > MAX_DEPTH:
            raise _PastLimit(f"nests more than {MAX_DEPTH} elements")
        if len(self._names) > MAX_NAMES:
            raise _PastLimit(f"has more than {MAX_NAMES:,} different names")
        self._ends.append(self._open(tag, attributes))

    def end(self, _tag: str) -> None:
        """Close the last open element."""
        if end := self._ends.pop():
            end()

    def characters(self, text: str) -> None:
        """Add *text*. A reference to a character can bring one with no width."""
        text = _UNSEEN.sub("", text)
        if self._raw is None:
            self._say(text)
        else:
            self._raw.append(text)

    def entity(self, name: str, _is_parameter: bool) -> None:
        """Add the character of the entity *name*, or the reference as it is."""
        self.characters(html5.get(f"{name};", f"&{name};"))

    def text(self) -> str:
        """Return the page."""
        self._break()
        return "".join(self._blocks) + "\n"

    # The limits.

    def need(self, size: int) -> None:
        """Raise ``_PastLimit`` when *size* more characters do not fit."""
        if size > self._left:
            raise _PastLimit(f"makes more than {MAX_CHARS:,} characters of text")

    def count_cells(self, count: int) -> None:
        """Count the cells of one row, or raise ``_PastLimit``."""
        self._cells += count
        if self._cells > MAX_CELLS:
            raise _PastLimit(f"has tables of more than {MAX_CELLS:,} cells")

    # The open line.

    def _say(self, text: str) -> None:
        """Add *text* to the line, with one space for each run of blanks."""
        text = _SPACES.sub(" ", text)
        if text.startswith(" ") and self._pieces and self._pieces[-1].endswith(" "):
            text = text[1:]
        if text:
            self._pieces.append(text)

    def _mention(self, text: str) -> None:
        """Add *text*, which stands for a thing, apart from the word before it."""
        if self._pieces and self._pieces[-1][-1] not in " ([{\"'":
            self._say(" ")
        self._say(text)

    def _mark(self, kind: str, show: Show) -> End | None:
        """Show the text of the element that opens as *show* returns it."""
        if self._is_in(kind):
            return None
        self._marks.append(_Mark(kind, len(self._pieces), show))

        def end() -> None:
            mark = self._marks.pop()
            self._close(mark)
            if not mark.shown:
                self._say(show(""))

        return end

    def _is_in(self, kind: str) -> bool:
        return any(mark.kind == kind for mark in self._marks)

    def _close(self, mark: _Mark) -> None:
        """Write the text since the start of *mark* the way it shows.

        Leave the blanks at its two ends outside.
        """
        text = "".join(self._pieces[mark.start :])
        inner = text.strip(_EDGE)
        if not inner:
            return
        mark.shown = True
        del self._pieces[mark.start :]
        before, _inner, after = text.partition(inner)
        self._say(before)
        self._say(mark.show(inner))
        self._say(after)

    def _take(self) -> str:
        """Return the line, and start a new one that each open mark goes on in."""
        for mark in reversed(self._marks):
            self._close(mark)
            mark.start = 0
        line = "".join(self._pieces).strip()
        self._pieces.clear()
        return line

    def _break(self) -> None:
        """End the line. A cell is one line, so leave a blank there."""
        if self._cell:
            self._say(" ")
        elif line := self._take():
            self._write(line)

    def _separate(self) -> None:
        """End an item of a list, or a row, inside a cell."""
        self._pieces.append(_STOP)

    # The blocks.

    def _write(self, line: str) -> None:
        """Write *line* as a paragraph, or as the heading that is open.

        For ish, a heading starts at the first column. So a heading in a list
        leaves the list, and takes the number of its item.
        """
        if self._level:
            numbers = "".join(
                level.first for level in self._begin() if level.first[0].isdigit()
            )
            self._tight = False
            self._put(f"{'#' * self._level} {numbers}{line}")
        else:
            first, _rest = self._lead()
            self._put(first + _MARKUP.sub(r"\\", line, count=1))

    def _write_lines(self, text: str) -> None:
        """Write *text*, whose lines belong together, such as a table.

        Put the mark of an item on a line of its own. After such a mark, ish
        reads no fence and no table.
        """
        first, rest = self._lead()
        if first != rest:
            self._put(first.rstrip())
            self._tight = True
        self._put(text, rest)

    def _lead(self) -> tuple[str, str]:
        """Return what stands before the first line of a block, and before others."""
        first = self._levels[self._begun - 1].rest if self._begun else ""
        first += "".join(level.first for level in self._begin())
        return first, self._levels[-1].rest if self._levels else ""

    def _begin(self) -> list[_Level]:
        """Return the levels that have no line yet, and note that they get one.

        Leave the others alone. A heading shows no level, so no limit on the
        text would stop a walk over all levels for each heading.
        """
        new = self._levels[self._begun :]
        self._begun = len(self._levels)
        return new

    def _nest(self, first: str, rest: str) -> End:
        """Open a level, and return what closes it."""
        around = self._levels[-1].rest if self._levels else ""
        self._levels.append(_Level(first, around + rest))

        def end() -> None:
            self._break()
            self._levels.pop()
            self._begun = min(self._begun, len(self._levels))

        return end

    def _put(self, block: str, lead: str = "") -> None:
        """Add *block* to the page, with *lead* before each of its lines."""
        gap = "\n" if self._tight else "\n\n"
        size = len(gap) + len(block) + len(lead) * (block.count("\n") + 1)
        self.need(size)
        self._left -= size
        self._blocks.append(gap + lead + block.replace("\n", f"\n{lead}"))
        self._tight = False

    def _write_code(self, code: str, language: str = "") -> None:
        """Write *code* in a fence, or in a cell each line as a span of code.

        For ish, a line that starts with the characters of a fence ends it,
        however long the fence is. So take the fence that no line starts
        with. When the code holds both, put a backslash before its lines.
        """
        code = code.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
        self._break()
        if not code.strip():
            return
        if self._cell:
            for line in code.split("\n"):
                if line := _line(line):
                    self._say(f"{_span(line)} ")
            return
        fence = "```"
        if _BACKTICK_FENCE.search(code):
            if _TILDE_FENCE.search(code):
                code = _BACKTICK_FENCE.sub(r"\1\\", code)
            else:
                fence = "~~~"
        known = language != "none" and _LANGUAGE.fullmatch(language)
        self._write_lines(f"{fence}{language if known else ''}\n{code}\n{fence}")

    # The elements. Each method opens one, and returns what to do at its end.

    def _open(self, tag: str, attributes: dict[str, str]) -> End | None:
        if tag.startswith("ri:"):
            self._refer(tag, attributes)
            return None
        if tag in _HIDDEN or (self._raw is not None and tag in _SETTINGS):
            return self._read(_ignore)
        if self._raw is not None:
            if tag == "br":
                self._raw.append("\n")
            return None
        if tag in _BLOCKS:
            return self._block()
        if tag in _HEADINGS:
            return self._heading(_HEADINGS[tag])
        opener = self._OPENERS.get(tag)
        return opener(self, attributes) if opener else None

    def _refer(self, tag: str, attributes: dict[str, str]) -> None:
        """Note the resource *tag* for the link, image, or parameter it is in."""
        if not self._targets or self._targets[-1].tag:
            return
        name = attributes.get(_RESOURCES.get(tag, ""), "")
        self._targets[-1].tag = tag
        self._targets[-1].name = _line(name)

    def _read(self, keep: Callable[[str, _Target], None]) -> End:
        """Collect the text of the element that opens, and give it to *keep*."""
        before, self._raw = self._raw, []
        self._targets.append(_Target())

        def end() -> None:
            text = "".join(self._raw or ())
            self._raw = before
            keep(text, self._targets.pop())

        return end

    def _block(self, _attributes: dict[str, str] | None = None) -> End:
        self._break()
        return self._break

    def _heading(self, level: int) -> End:
        self._break()
        before, self._level = self._level, level

        def end() -> None:
            self._break()
            self._level = before

        return end

    def _space(self, _attributes: dict[str, str]) -> None:
        self._say(" ")

    def _strong(self, _attributes: dict[str, str]) -> End | None:
        def show(text: str) -> str:
            plain = not text or self._level or self._is_in("code")
            return text if plain else f"**{text}**"

        return self._mark("strong", show)

    def _struck(self, _attributes: dict[str, str]) -> End | None:
        def show(text: str) -> str:
            plain = not text or self._is_in("code")
            return text if plain else f"~~{text}~~"

        return self._mark("struck", show)

    def _raised(self, _attributes: dict[str, str]) -> End | None:
        """Mark a power, because 10 to the 6th is not 106."""
        return self._mark(
            "raised", lambda text: f"^{text}" if _POWER.fullmatch(text) else text
        )

    def _code(self, _attributes: dict[str, str]) -> End | None:
        return self._mark("code", _span)

    def _preformatted(self, _attributes: dict[str, str]) -> End:
        self._break()
        return self._read(lambda text, _target: self._write_code(text))

    def _quote(self, _attributes: dict[str, str]) -> End:
        self._break()
        return self._nest("> ", "> ")

    def _bullets(self, _attributes: dict[str, str]) -> End:
        return self._list(None)

    def _numbers(self, attributes: dict[str, str]) -> End:
        return self._list(_whole(attributes.get("start")))

    def _list(self, number: int | None) -> End:
        self._break()
        self._lists.append(_List(number))

        def end() -> None:
            self._break()
            self._lists.pop()

        return end

    def _item(self, _attributes: dict[str, str]) -> End:
        number = self._lists[-1].number if self._lists else None
        if number is None:
            return self._entry("- ")
        self._lists[-1].number = number + 1
        return self._entry(f"{number}. ")

    def _task_status(self, _attributes: dict[str, str]) -> End:
        def keep(text: str, _target: _Target) -> None:
            self._done = text.strip() == "complete"

        return self._read(keep)

    def _task(self, _attributes: dict[str, str]) -> End:
        done, self._done = self._done, False
        return self._entry("- [x] " if done else "- [ ] ")

    def _entry(self, first: str) -> End:
        """Open an item that starts with *first*, on the line below the last one."""
        self._break()
        if self._cell:
            self._say(first.removeprefix("- "))
            return self._separate
        end_level = self._nest(first, " " * (first.index(" ") + 1))
        if self._lists:
            self._tight = len(self._lists) > 1 or not self._lists[-1].empty
            self._lists[-1].empty = False

        def end() -> None:
            end_level()
            self._tight = False

        return end

    def _open_table(self, _attributes: dict[str, str]) -> End:
        """Open a table. One inside another adds its text to the outer one."""
        self._break()
        if self._table:
            return self._break
        table = self._table = _Table(self)

        def end() -> None:
            self._break()
            self._table = None
            if text := table.text():
                self._write_lines(text)

        return end

    def _part(self, _attributes: dict[str, str]) -> End | None:
        return None if self._cell or not self._table else self._table.end_part

    def _row(self, _attributes: dict[str, str]) -> End:
        if self._cell:
            return self._separate
        return self._table.end_row if self._table else self._block()

    def _open_cell(self, attributes: dict[str, str]) -> End:
        self._break()
        table = self._table
        if self._cell or not table:
            return self._break
        self._cell = True
        columns = _whole(attributes.get("colspan"))
        rows = _whole(attributes.get("rowspan"))

        def end() -> None:
            self._cell = False
            text = _STOPS.sub("; ", self._take().strip(_EDGE))
            table.add(text.replace("|", "\\|"), columns, rows)

        return end

    def _date(self, attributes: dict[str, str]) -> None:
        self._say(_line(attributes.get("datetime", "")))

    def _emoticon(self, attributes: dict[str, str]) -> None:
        if name := _line(attributes.get("ac:name", "")):
            self._mention(f"({name})")

    def _image(self, attributes: dict[str, str]) -> End:
        self._targets.append(_Target())

        def end() -> None:
            target = self._targets.pop()
            name = target.name
            if target.tag == "ri:url":
                name = name.partition("?")[0].rpartition("/")[2]
            words = attributes.get("ac:alt") or attributes.get("ac:title") or ""
            self._mention(_named("image", _line(words) or name))

        return end

    def _web_link(self, attributes: dict[str, str]) -> End | None:
        address = _line(attributes.get("href", ""))
        if not address or address.startswith("#"):
            return None
        if len(address) <= MAX_JOINED:
            try:
                address = urljoin(self._address, address)
            except ValueError:
                pass  # No browser opens this address. Show it as it is.
        return self._mark("link", _link_to(address))

    def _wiki_link(self, attributes: dict[str, str]) -> End | None:
        target = _Target()
        anchor = _line(attributes.get("ac:anchor", ""))
        end_mark = self._mark("link", lambda text: _led(text, target, anchor))
        if end_mark is None:
            return None
        self._targets.append(target)

        def end() -> None:
            self._targets.pop()
            end_mark()

        return end

    # The macros.

    def _macro(self, attributes: dict[str, str]) -> End:
        macro = _Macro(_line(attributes.get("ac:name", "")))
        if macro.name in _SILENT:
            return self._read(_ignore)
        self._macros.append(macro)

        def end() -> None:
            self._macros.pop()
            if macro.code is not None:
                self._introduce(macro)
                known = macro.name in ("code", "noformat")
                language = macro.first("language") if known else macro.name
                self._write_code(macro.code, language)
            elif not macro.opened and (label := _label(macro)):
                self._mention(label)

        return end

    def _introduce(self, macro: _Macro) -> None:
        """Write the line that stands before the first body of *macro*.

        Read the label once. A long parameter can give a short label, so no
        limit on the text would stop a new look for each body.
        """
        self._break()
        if not macro.opened:
            macro.opened = True
            self._say(_label(macro))
            self._break()

    def _parameter(self, attributes: dict[str, str]) -> End:
        """Keep a parameter: the resource that it names, or else its text."""
        if not self._macros:
            return self._read(_ignore)
        values = self._macros[-1].values
        key = attributes.get("ac:name", "").lower()

        def keep(text: str, target: _Target) -> None:
            values[key] = target.name or _line(text)

        return self._read(keep)

    def _markup_body(self, _attributes: dict[str, str]) -> End | None:
        if not self._macros:
            return self._block()
        macro = self._macros[-1]
        if macro.name == "excerpt" and not macro.first("title"):
            macro.opened = True
            return None
        self._introduce(macro)
        return self._break

    def _plain_body(self, _attributes: dict[str, str]) -> End | None:
        if not self._macros:
            return None
        macro = self._macros[-1]

        def keep(text: str, _target: _Target) -> None:
            macro.code = text

        return self._read(keep)

    _OPENERS: dict[
        str, Callable[["_Page", dict[str, str]], Callable[[], None] | None]
    ] = {
        "br": _space,
        "strong": _strong,
        "b": _strong,
        "s": _struck,
        "del": _struck,
        "strike": _struck,
        "sup": _raised,
        "code": _code,
        "pre": _preformatted,
        "blockquote": _quote,
        "ul": _bullets,
        "ol": _numbers,
        "li": _item,
        "ac:task-list": _bullets,
        "ac:task-status": _task_status,
        "ac:task-body": _task,
        "table": _open_table,
        "thead": _part,
        "tbody": _part,
        "tfoot": _part,
        "tr": _row,
        "th": _open_cell,
        "td": _open_cell,
        "time": _date,
        "a": _web_link,
        "ac:link": _wiki_link,
        "ac:image": _image,
        "ac:emoticon": _emoticon,
        "ac:structured-macro": _macro,
        "ac:macro": _macro,
        "ac:parameter": _parameter,
        "ac:default-parameter": _parameter,
        "ac:rich-text-body": _markup_body,
        "ac:plain-text-body": _plain_body,
    }


def _ignore(_text: str, _target: _Target) -> None:
    """Keep nothing of a text that no reader sees."""


def _span(text: str) -> str:
    """Return *text* as a span of code, or nothing for no text.

    A span ends at a run of as many backticks as it starts with, so take a
    length that no run in *text* has.
    """
    if not text:
        return ""
    held = {len(run) for run in _BACKTICKS.findall(text)}
    ticks = "`" * next(n for n in itertools.count(1) if n not in held)
    gap = " " if "`" in (text[0], text[-1]) else ""
    return f"{ticks}{gap}{text}{gap}{ticks}"


def _named(kind: str, name: str) -> str:
    """Return what stands for a thing of *kind*, with its *name* when it has one."""
    return f"[{kind}: {name}]" if name else f"[{kind}]"


def _link_to(address: str) -> Show:
    """Return what shows a text as a link to the web *address*.

    Read the address here, once. A link around many lines shows each of them,
    and a line can leave out most of a long address. So no limit on the text
    would stop a new look at the address for each line.
    """
    if not _WEB.match(address):
        return lambda text: text
    bare = address.removeprefix("mailto:")
    end = bare.rstrip("/")
    short = address
    if len(address) > LONG_ADDRESS:
        before, mark, part = address.partition("#")
        short = before.partition("?")[0] + mark + part

    def show(text: str) -> str:
        if not text or text.rstrip("/") == end:
            return bare
        shown = address if text.startswith(("http://", "https://")) else short
        for sign, code in ((" ", "%20"), ("(", "%28"), (")", "%29")):
            shown = shown.replace(sign, code)
        return f"[{text}]({shown})"

    return show


def _led(text: str, target: _Target, anchor: str) -> str:
    """Return *text*, and the place in the wiki where its link leads."""
    name = target.name
    if target.tag == "ri:url":
        target.show = target.show or _link_to(name)
        return target.show(text)
    if target.tag == "ri:user":
        return text or "@user"
    if target.tag == "ri:attachment":
        file = _named("file", name)
        return file if text in ("", name) else f"{text} {file}"
    if target.tag in ("ri:page", "ri:blog-post") and name and text not in ("", name):
        return f'{text} (page "{name}")'
    return text or name or anchor


def _label(macro: _Macro) -> str:
    """Return the words that stand for *macro*, or that stand before its body."""
    name, title = macro.name, macro.first("title")
    if name in _FRAMES:
        return f"**{title}**" if title else ""
    if name in _BOXES:
        if title:
            return f"**{_BOXES[name]}: {title}**"
        return "" if name == "panel" else f"**{_BOXES[name]}**"
    if name in _ONLY_ON_THE_WIKI:
        return f"[{name}: only on the wiki page]"
    if name in _FILES:
        return _named("file", macro.first("name", ""))
    if name in _DIAGRAMS:
        return _named(
            "diagram", macro.first("diagramdisplayname", "diagramname", "name")
        )
    if name == "status":
        return f"[{title or macro.first('colour') or name}]"
    if name == "jira":
        key = macro.first("key")
        return f"Jira {key}" if key else _named("Jira issues", macro.first("jqlquery"))
    if name == "jirachart":
        # Confluence keeps this query with percent signs, as an address has it.
        return _named("Jira chart", _line(unquote(macro.first("jql"))))
    if name in ("include", "excerpt-include"):
        page = macro.first("", "name")
        return _named("included page", f'"{page}"' if page else "")
    if name == "widget":
        return _named("widget", macro.first("url"))
    if name == "captioneditem":
        # The parameter "name" holds the kind of the thing, such as Figure.
        kind, caption = macro.first("name"), macro.first("caption")
        return f"**{kind or 'Caption'}{f': {caption}' if caption else ''}**"
    if name == "caption-ref":
        return _named("caption", macro.first("anchor"))
    return _named(f"macro {name}".rstrip(), title)


def _converted(head: str, storage: str, address: str) -> str:
    """Return the page *storage* below *head*, or raise for one that it cannot read."""
    for found in _LONG_TAG.finditer(storage):
        tag = _TAG.match(storage, found.start())
        if tag and storage.count("=", *tag.span()) > MAX_NAMES:
            raise _PastLimit(f"has a tag of more than {MAX_NAMES:,} attributes")
    names: dict[str, str] = {}
    page = _Page(head, address, names)
    parser = expat.ParserCreate(intern=names)
    parser.buffer_text = True
    parser.StartElementHandler = page.start
    parser.EndElementHandler = page.end
    parser.CharacterDataHandler = page.characters
    parser.SkippedEntityHandler = page.entity
    try:
        parser.Parse(_HEAD)
        parser.Parse(storage)
        parser.Parse(_TAIL, True)
        return page.text()
    finally:
        # After an error, the open elements refer to the page, and the page to
        # them. Python would keep such a page until a full collection.
        vars(page).clear()


# In the text of a page that cannot be converted: a section of plain text
# to its end or to the end of the page, the marks of a comment, and a tag.
_REMOVED = re.compile(
    r"<!\[CDATA\[(?P<plain>.*?)(?:\]\]>|\Z)|<!--|-->"
    r"|</?(?P<tag>[A-Za-z][\w:.-]*+)[^<>]*+>",
    re.DOTALL,
)
_REFERENCE = re.compile(r"&(?:#[0-9]{1,7}|#[xX][0-9A-Fa-f]{1,6}|[A-Za-z]\w{0,31});")
_BLANK_LINES = re.compile(r" ?\n\s*")
# The elements inside a word or a sentence.
_INLINE = frozenset(
    "a b code del em i s small span strike strong sub sup u ac:link".split()
)
_LINES = (
    _BLOCKS
    | _HEADINGS.keys()
    | set("br pre blockquote ul ol li table tr ac:task ac:plain-text-body".split())
)


def _bare(storage: str) -> str:
    """Return *storage* with its tags removed, one line for each of its blocks.

    No line of it reads as a heading or as a fence. It is never much longer
    than *storage*.
    """
    parts: list[str] = []
    at = 0
    for found in _REMOVED.finditer(storage):
        if at < found.start():
            parts.append(_unescaped(storage[at : found.start()]))
        at = found.end()
        tag = found["tag"]
        if found["plain"]:
            parts.append(found["plain"])
        elif tag in _LINES:
            parts.append("\n")
        elif tag not in _INLINE and parts and parts[-1][-1] not in " \n":
            parts.append(" ")
    parts.append(_unescaped(storage[at:]))
    text = _UNSEEN.sub("", "".join(parts)).replace("\r", "\n")
    return _MARKUP.sub(r"\\", _BLANK_LINES.sub("\n", text).strip())


def _unescaped(text: str) -> str:
    """Return *text* with each reference as its character."""
    if "&" not in text:
        return text
    text = _REFERENCE.sub(lambda found: unescape(found[0]), text)
    return text.replace("\xa0", " ")

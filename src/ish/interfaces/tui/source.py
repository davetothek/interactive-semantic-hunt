"""The source in the preview of the picker and the chat, its lines marked.

Each line shows its number and its text in the colors of a Pygments
theme. No line has a background of its own. The number of each line of
the result is bold. The number of a line that also holds a word of the
query is in the accent color. A line of code that does not fit ends in
``…``. A line of a document wraps beside its number, so a row of the view
can be a part of a line. The numbers stay in one column. A person selects
a part of the text with the mouse, and gets the text of the file, without
the numbers and without a line break where a line wraps.
"""

import re
from bisect import bisect_right
from collections.abc import Collection, Iterator, Sequence
from copy import copy
from dataclasses import replace
from itertools import islice

from rich.cells import cell_len, chop_cells
from rich.segment import Segment
from rich.style import Style as RichStyle
from rich.syntax import Syntax, SyntaxTheme
from rich.text import Span
from textual import events
from textual.content import Content
from textual.content import Span as ContentSpan
from textual.css.styles import RulesMap
from textual.geometry import Offset
from textual.message import Message
from textual.selection import Selection
from textual.strip import Strip
from textual.style import Style
from textual.visual import RenderOptions, Visual, VisualType
from textual.widget import Widget
from textual.widgets import Static

from ish.domain.text import split_lines
from ish.interfaces.results import WRAP_COLUMNS

# The cells of a tab in the preview.
TAB_SIZE = 4

# The most rows that the credit of a source takes at the end of the preview.
# A low preview keeps one row at least for the text.
CREDIT_ROWS = 3

# The rows that one step of the mouse wheel moves the view.
WHEEL_ROWS = 3


def _foreground(style: str | RichStyle) -> RichStyle:
    """Return *style* without its background, so the pane shows through."""
    if isinstance(style, str):
        style = RichStyle.parse(style)
    return RichStyle(
        color=style.color,
        bold=style.bold,
        italic=style.italic,
        underline=style.underline,
    )


def _shown_by(line: str, start: int, end: int) -> str:
    """Return the characters of *line* that its columns *start* to *end* show.

    A tab fills the columns to its next stop. A column of it gives the tab.
    """
    kept: list[str] = []
    column = 0
    for character in line:
        after = column + 1
        if character == "\t":
            after = column + TAB_SIZE - column % TAB_SIZE
        if column < end and after > start:
            kept.append(character)
        column = after
    return "".join(kept)


# The space that divides words. A no-break space keeps its words together.
_WORD = re.compile(r"[^ ]+ *| +")

# A row of the view: the index of a line, and which row of that line it is.
Row = tuple[int, int]


def row_starts(text: str, width: int) -> list[int]:
    """Return where each row of the line *text* starts, in rows of *width* cells.

    A row starts at a word. The spaces after a word stay in its row, and can
    hang past the edge. A word wider than a row starts a row and goes on below.
    A row holds one character at least.
    """
    starts = [0]
    used = 0
    for found in _WORD.finditer(text):
        start, word = found.start(), found.group().rstrip(" ")
        cells = cell_len(word)
        if used and used + cells > width:
            starts.append(start)
            used = 0
        if cells > width:
            # A character wider than the row gives an empty part before it.
            parts = [part for part in chop_cells(word, width) if part]
            for part in parts[:-1]:
                start += len(part)
                starts.append(start)
            cells = cell_len(parts[-1])
        used += cells + len(found.group()) - len(word)
    return starts


class Source(Visual):
    """Lines of source from line *first*, with the lines of *marked* marked.

    The number of a marked line is bold, in the color of the text, and in
    the accent color when *lit* holds the line too. No line gets a
    background, so one rule serves every theme. The view starts *top*
    lines below line *first*, at the row that holds the character *into* of
    that line. So it starts with the same words at each width. The whole text
    is highlighted, so a line below the top keeps the colors it has in the
    file. With *wrap*, a long line wraps beside its number, at
    ``WRAP_COLUMNS`` cells of text at most. Without it, a long line ends in
    ``…``. *credit* is the line that ``SourcePane`` keeps in view for a source
    that asks for a credit.
    """

    def __init__(
        self,
        code: str,
        lexer: str,
        theme: str | SyntaxTheme,
        first: int,
        marked: range,
        *,
        top: int = 0,
        into: int = 0,
        lit: Collection[int] = (),
        credit: str = "",
        wrap: bool = False,
    ) -> None:
        self.credit = credit
        self.code = code
        self.first = first
        self.marked = marked
        self.lit = lit
        self.wrap = wrap
        self.syntax = Syntax(code, lexer, theme=theme)
        text = self.syntax.highlight(code.expandtabs(TAB_SIZE))
        # Drop the background of the Pygments theme. The pane draws in
        # the background of the Textual theme.
        text.style = ""
        text.spans = [Span(s.start, s.end, _foreground(s.style)) for s in text.spans]
        # Pygments ends the text with a newline, which is no line of the code.
        lines = text.split("\n", allow_blank=True)[: len(split_lines(code)) or 1]
        self._lines = [Content.from_rich_text(line) for line in lines]
        self._gutter = len(str(first + len(self._lines) - 1))
        # The starts of the rows of each line that wrapped, for one width of
        # the text. Each copy of ``at()`` shares them.
        self._wrapped: dict[int, dict[int, list[int]]] = {}
        self.top = self._within(top)
        self.into = into

    def _within(self, top: int) -> int:
        """Return *top*, or the nearest line that keeps the last line in view."""
        return max(0, min(top, len(self._lines) - 1))

    def at(self, top: int, into: int = 0) -> "Source":
        """Return the same source with its view *top* lines down.

        The view starts at the row that holds the character *into* of that line.
        The copy keeps the colors, so a step of the wheel highlights nothing.
        """
        moved = copy(self)
        moved.top = self._within(top)
        moved.into = into
        return moved

    @property
    def start(self) -> tuple[int, int]:
        """Return the line and the character where the view starts, for ``at()``."""
        return self.top, self.into

    def opened(self, rows: int, width: int) -> "Source":
        """Return the same source with its view as a preview of *rows* rows opens.

        The view starts at the first line, or as far down as the first marked
        line needs to show. A paragraph above that line can fill the preview, so
        the lines above it take a quarter of the rows when they wrap. The view
        starts no further down than the end of the text needs.
        """
        hit = self._within(self.marked.start - self.first) if self.marked else 0
        above = rows // 4 if self.wrap else rows - 1
        start = self._walk((hit, 0), -above, width)
        return self._from(min(start, self._last(rows, width)), width)

    def stepped(self, rows: int, width: int) -> "Source":
        """Return the same source with its view *rows* rows down, or up.

        The last row of the text stays in view.
        """
        return self._from(self._walk(self._view(width), rows, width), width)

    def turned(self, by: int, rows: int, width: int) -> "Source":
        """Return the same source with its view *by* rows down, as the wheel turns.

        The view stops when the last row of the text shows at the end of its
        *rows* rows. A view that starts further down stays there.
        """
        view = self._view(width)
        end = max(view, self._last(rows, width))
        return self._from(min(end, self._walk(view, by, width)), width)

    @property
    def count(self) -> int:
        """Return how many lines the text holds."""
        return len(self._lines)

    @property
    def _margin(self) -> int:
        """Return the cells that the number of a line and the gap after it take."""
        return self._gutter + 2

    def _room(self, width: int) -> int:
        """Return the cells of text in a row that wraps, or 0 when no line wraps.

        A view with no cell for the text shows one row for each line.
        """
        if not self.wrap:
            return 0
        return max(0, min(width - self._margin, WRAP_COLUMNS))

    def _starts(self, index: int, width: int) -> Sequence[int]:
        """Return the character at the start of each row of the line at *index*.

        Wrap a line when its rows are asked for, so a long document costs only
        the lines in view. Keep the rows of one width.
        """
        room = self._room(width)
        if not room:
            return (0,)
        if room not in self._wrapped:
            self._wrapped.clear()
            self._wrapped[room] = {}
        kept = self._wrapped[room]
        if index not in kept:
            kept[index] = row_starts(self._lines[index].plain, room)
        return kept[index]

    def _span(self, row: Row, width: int) -> tuple[int, int]:
        """Return the first character of *row*, and the first one after it."""
        index, part = row
        starts = self._starts(index, width)
        if part + 1 < len(starts):
            return starts[part], starts[part + 1]
        return starts[part], len(self._lines[index])

    def _row_of(self, line: int, character: int, width: int) -> Row:
        """Return the row that holds *character* of the line at index *line*."""
        return line, bisect_right(self._starts(line, width), character) - 1

    def _view(self, width: int) -> Row:
        """Return the row at the top of the view."""
        return self._row_of(self.top, self.into, width)

    def _from(self, row: Row, width: int) -> "Source":
        """Return the same source with *row* at the top of its view."""
        return self.at(row[0], self._span(row, width)[0])

    def _reach(self, row: Row, by: int, width: int) -> Row:
        """Return the row *by* rows below *row*, or above it.

        Past an end of the text, the row is none of the first or the last line.
        """
        index, part = row
        part += by
        while part < 0 and index:
            index -= 1
            part += len(self._starts(index, width))
        while index < self.count - 1 and part >= len(self._starts(index, width)):
            part -= len(self._starts(index, width))
            index += 1
        return index, part

    def _walk(self, row: Row, by: int, width: int) -> Row:
        """Return the row *by* rows below *row*, or the first or last of the text."""
        index, part = self._reach(row, by, width)
        return index, max(0, min(part, len(self._starts(index, width)) - 1))

    def _last(self, rows: int, width: int) -> Row:
        """Return the top row of a view of *rows* rows that ends with the text."""
        end = self._row_of(self.count - 1, len(self._lines[-1]), width)
        return self._walk(end, 1 - rows, width)

    def _distance(self, start: Row, end: Row, width: int) -> int:
        """Return how many rows *end* is below *start*."""
        if end < start:
            return -self._distance(end, start, width)
        between = range(start[0], end[0])
        rows = sum(len(self._starts(index, width)) for index in between)
        return rows + end[1] - start[1]

    def _shown(self, width: int) -> Iterator[Row]:
        """Yield each row from the top of the view to the end of the text."""
        top, first = self._view(width)
        for index in range(top, self.count):
            for part in range(first, len(self._starts(index, width))):
                yield index, part
            first = 0

    def _text(self, row: Row, width: int) -> Content:
        """Return the text of *row*, without the spaces that hang past the edge."""
        line = self._lines[row[0]]
        start, end = self._span(row, width)
        text = line.plain[start:end]
        room = self._room(width)
        if room and cell_len(text) > room:
            text = text.rstrip(" ")
        if len(text) == len(line):
            return line
        end = start + len(text)
        # Pygments gives the tokens in order and none over another, so a search
        # finds the first one of the row. A line can hold 400,000 of them.
        spans: list[ContentSpan] = []
        at = bisect_right(line.spans, start, key=lambda span: span.end)
        while at < len(line.spans) and line.spans[at].start < end:
            span = line.spans[at]
            spans.append(
                ContentSpan(
                    max(span.start, start) - start,
                    min(span.end, end) - start,
                    span.style,
                )
            )
            at += 1
        return Content(text, spans)

    def _line(
        self, number: int, code: Content, width: int, *, numbered: bool = True
    ) -> Content:
        """Return *code*, of line *number*, in at most *width* cells.

        Only the first row of a line is *numbered*. Another row has a gap there.
        """
        style = "$line-number"
        if number in self.marked:
            style = "bold $line-number-hit" if number in self.lit else "bold $text"
        shown = str(number) if numbered else ""
        gutter = Content.assemble((f"{shown:>{self._gutter}}  ", style))
        room = max(0, width - gutter.cell_length)
        return Content.assemble(gutter, code.truncate(room, ellipsis=True)).truncate(
            width, ellipsis=True
        )

    def _drawn(self, row: Row, width: int) -> Content:
        """Return *row* with its number, or with a gap in its place."""
        index, part = row
        return self._line(
            self.first + index, self._text(row, width), width, numbered=not part
        )

    def render_strips(
        self, width: int, height: int | None, style: Style, options: RenderOptions
    ) -> list[Strip]:
        strips: list[Strip] = []
        # Each row is a content of its own, which counts its rows from 0. So
        # the place of a row in the view is written here, over that count.
        alone = replace(options, selection=None)
        # Draw the rows in view alone. A file can hold thousands of lines.
        for y, row in enumerate(islice(self._shown(width), height)):
            line = self._drawn(row, width)
            if options.selection and options.selection_style:
                start, end = self._selected(options.selection, y, row, width)
                line = line.stylize(
                    options.selection_style,
                    self._margin + start,
                    self._margin + min(end, self._seen(row, width)),
                )
            for strip in line.render_strips(width, 1, style, alone):
                strips.append(strip.apply_offsets(0, y))
        return strips

    def _seen(self, row: Row, width: int) -> int:
        """Return how many characters of the text of *row* the view shows."""
        room = max(0, width - self._margin)
        return len(self._text(row, width).truncate(room, ellipsis=True))

    def _selected(
        self, selection: Selection, y: int, row: Row, width: int
    ) -> tuple[int, int]:
        """Return the start and the end of *selection* in *row*, at *y* in the view."""
        span = selection.get_span(y)
        if span is None:
            return 0, 0
        first, _end = self._span(row, width)
        start, end = (self._character(x, row, width) - first for x in span)
        return start, end

    def _character(self, x: int, row: Row, width: int) -> int:
        """Return the character of its line at column *x* of *row*.

        The number of a line is no part of it, and -1 is the end of the row. The
        ``…`` of a line stands for the rest of that line, so a selection that
        holds it holds the rest. A row that wraps has no ``…``, so *x* counts its
        characters, also the spaces that hang past the edge. A document in a view
        with no cell for the text hides all of a line, and *x* counts there too.
        """
        start, end = self._span(row, width)
        at = x - self._margin
        seen = end - start if self.wrap else self._seen(row, width)
        return end if x < 0 or at >= seen else start + max(0, at)

    def _place(self, offset: Offset, width: int) -> tuple[int, int]:
        """Return the line and the character at *offset* in the view.

        Row 0 is the top of the view, so a row above it is below 0.
        """
        index, part = self._reach(self._view(width), offset.y, width)
        if part < 0:
            return 0, 0
        if part >= len(self._starts(index, width)):
            return index, len(self._lines[index])
        return index, self._character(offset.x, (index, part), width)

    def _ends(
        self, selection: Selection, width: int
    ) -> tuple[tuple[int, int], tuple[int, int]]:
        """Return the line and the character at the start and the end of *selection*."""
        start, end = selection
        last = self.count - 1, len(self._lines[-1])
        return (
            (0, 0) if start is None else self._place(start, width),
            last if end is None else self._place(end, width),
        )

    def text_of(self, selection: Selection, width: int) -> str:
        """Return the text of the file under *selection*, in a view of *width* cells."""
        (top, start), (bottom, end) = self._ends(selection, width)
        lines = self.code.split("\n")
        return "\n".join(
            _shown_by(
                lines[index],
                start if index == top else 0,
                end if index == bottom else len(self._lines[index]),
            )
            for index in range(top, bottom + 1)
        )

    def refit(self, selection: Selection, old: int, new: int) -> Selection:
        """Return *selection*, made at *old* cells, on the same text at *new* cells."""
        start, end = self._ends(selection, old)
        return Selection(
            None if selection.start is None else self._offset(*start, new),
            None if selection.end is None else self._offset(*end, new),
        )

    def _offset(self, line: int, character: int, width: int) -> Offset:
        """Return the offset in the view of *character* of the line at index *line*."""
        row = self._row_of(line, character, width)
        first, _end = self._span(row, width)
        y = self._distance(self._view(width), row, width)
        return Offset(self._margin + character - first, y)

    def moved(self, new: object, width: int = 0) -> int | None:
        """Return how many rows up *new* shows the same text, or None for another.

        Count the rows of a view of *width* cells. A line is one row with no width.
        """
        if isinstance(new, Source) and (new.code, new.first) == (self.code, self.first):
            return self._distance(self._view(width), new._view(width), width)
        return None

    def get_optimal_width(self, rules: RulesMap, container_width: int) -> int:
        return container_width

    def get_height(self, rules: RulesMap, width: int) -> int:
        return self._distance(self._view(width), (self.count, 0), width)

    def _rows_of(self, width: int) -> Iterator[Content]:
        """Yield each row in view at *width* cells, with its number."""
        return (self._drawn(row, width) for row in self._shown(width))

    def plain(self, width: int) -> list[str]:
        """Return each row in view at *width* cells, without its styles."""
        return [row.plain for row in self._rows_of(width)]

    def lit_lines(self) -> list[int]:
        """Return the number of each line in view with its number in the accent."""
        return [
            number
            for number in range(self.first + self.top, self.first + self.count)
            if number in self.marked and number in self.lit
        ]


class SourcePane(Static):
    """The preview of the picker and the chat, with a text that a person can select.

    A drag that starts in the pane selects in the pane alone, wherever the
    pointer goes. The mouse belongs to the pane until the button is up.
    The wheel asks the window to move the view, because the window keeps
    how far down the view starts. *moved* says that a person moved the view.
    Until then the first marked line stays in view when the pane gets a size.
    *fitted* is the end of the view that the rows of the selection count in.
    """

    moved = False
    fitted = Offset(0, 0)

    class Wheel(Message):
        """The wheel turned over the pane, to move the view by *rows*."""

        def __init__(self, rows: int) -> None:
            super().__init__()
            self.rows = rows

    def on_mouse_scroll_down(self, event: events.MouseScrollDown) -> None:
        event.stop()
        self.post_message(self.Wheel(WHEEL_ROWS))

    def on_mouse_scroll_up(self, event: events.MouseScrollUp) -> None:
        event.stop()
        self.post_message(self.Wheel(-WHEEL_ROWS))

    def on_mouse_down(self) -> None:
        self.capture_mouse()

    def on_mouse_up(self) -> None:
        self.release_mouse()

    def selection_updated(self, selection: Selection | None) -> None:
        super().selection_updated(selection)
        if selection is None or self.app.mouse_captured is not self:
            return
        if len(self.screen.selections) > 1:
            alone: dict[Widget, Selection] = {self: selection}
            self.screen.selections = alone

    def render_line(self, y: int) -> Strip:
        """Return row *y* of the view. The credit of the source takes the last rows.

        So a long text never moves the credit out of view. The window moves the
        view by ``text_rows``. So the keys bring each line under the credit into
        view, and the wheel stops with the last line above it. A drag over the
        credit reaches the end of that line, and no line that the credit covers.
        """
        rows = self._credit_rows()
        at = y - self.text_rows
        if not 0 <= at < len(rows):
            return super().render_line(y)
        style = self.rich_style + RichStyle(dim=True)
        row = Strip([Segment(rows[at], style)]).adjust_cell_length(
            self.size.width, style
        )
        return row.apply_offsets(*self._end_of_view())

    @property
    def text_rows(self) -> int:
        """Return how many rows show the text: all but the rows of the credit."""
        return self.size.height - len(self._credit_rows())

    def open(self, shown: Source, *, moved: bool) -> None:
        """Show *shown*. Keep its view when a person *moved* it, or open it."""
        self.moved = moved
        self.update(shown)
        self.on_resize()

    def on_resize(self) -> None:
        """Keep the first marked line in view, unless a person moved the view.

        A hidden pane has no rows, so its view waits for the first size. A
        selection stays on its text when the lines wrap at another width.
        """
        shown = self.content
        if not isinstance(shown, Source):
            return
        width = self.size.width
        end = self._end_of_view()
        selection = self.text_selection
        if shown.wrap and selection is not None and end != self.fitted:
            taken = self._in_view(selection, self.fitted)
            kept = shown.refit(taken, self.fitted.x, width)
            self.screen.selections = {**self.screen.selections, self: kept}
        self.fitted = end
        if self.moved or not self.text_rows:
            return
        opened = shown.opened(self.text_rows, width)
        if opened.start != shown.start:
            self.update(opened)

    def _end_of_view(self) -> Offset:
        """Return the cell after the last row that shows a line of the source."""
        return Offset(self.size.width, self.text_rows - 1)

    def _credit_rows(self) -> list[str]:
        """Return the credit of the source in view, wrapped to the pane, or nothing.

        Cut it with ``…`` past ``CREDIT_ROWS``, or past the rows that leave one
        for the text.
        """
        shown = self.content
        if not isinstance(shown, Source) or not shown.credit or not self.size.width:
            return []
        rows = [row.plain for row in Content(shown.credit).wrap(self.size.width)]
        most = max(0, min(CREDIT_ROWS, self.size.height - 1))
        kept = rows[:most]
        if kept and len(rows) > most:
            rest = Content(f"{kept[-1]} {rows[most]}")
            kept[-1] = rest.truncate(self.size.width, ellipsis=True).plain
        return kept

    def get_selection(self, selection: Selection) -> tuple[str, str] | None:
        """Return the text of the file under *selection*, for a copy."""
        shown = self.content
        if not isinstance(shown, Source):
            return super().get_selection(selection)
        # A pane that hides has no width before its selection is fitted to it.
        inside = self._in_view(selection, self.fitted)
        return shown.text_of(inside, self.fitted.x), "\n"

    def update(self, content: VisualType = "", *, layout: bool = True) -> None:
        """Show *content*. A selection stays on its text, or ends with that text."""
        selection = self.text_selection
        if selection is not None:
            shown = self.content
            rows = (
                shown.moved(content, self.fitted.x)
                if isinstance(shown, Source)
                else None
            )
            kept = {k: v for k, v in self.screen.selections.items() if k is not self}
            if rows is not None:
                start, end = self._in_view(selection, self.fitted)
                kept[self] = Selection(
                    None if start is None else start - (0, rows),
                    None if end is None else end - (0, rows),
                )
            self.screen.selections = kept
        super().update(content, layout=layout)

    def _in_view(self, selection: Selection, edge: Offset | None = None) -> Selection:
        """Return *selection* with an end outside the pane at the edge of the view.

        The view ends above the credit of the source, or at *edge*.
        A selection with no end at all is the whole text, as a double click
        selects it.
        """
        start, end = selection
        if start is None and end is None:
            return selection
        return Selection(
            Offset(0, 0) if start is None else start,
            (edge or self._end_of_view()) if end is None else end,
        )

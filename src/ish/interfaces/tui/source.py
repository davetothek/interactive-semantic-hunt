"""The source in the preview of the picker and the chat, its lines marked.

Each line shows its number and its text in the colors of a Pygments
theme. No line has a background of its own. The number of each line of
the result is bold. The number of a line that also holds a word of the
query is in the accent color. A line that does not fit ends in ``…``, so
the preview never wraps a line and the numbers stay in one column. A
person selects a part of the text with the mouse, and gets the text of the
file without the numbers.
"""

from collections.abc import Collection
from copy import copy
from dataclasses import replace

from rich.segment import Segment
from rich.style import Style as RichStyle
from rich.syntax import Syntax, SyntaxTheme
from rich.text import Span
from textual import events
from textual.content import Content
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

# The cells of a tab in the preview.
TAB_SIZE = 4

# The most rows that the credit of a source takes at the end of the preview.
# A low preview keeps one row at least for the text.
CREDIT_ROWS = 3

# The lines that one step of the mouse wheel moves the view.
WHEEL_LINES = 3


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


class Source(Visual):
    """Lines of source from line *first*, with the lines of *marked* marked.

    The number of a marked line is bold, in the color of the text, and in
    the accent color when *lit* holds the line too. No line gets a
    background, so one rule serves every theme. The view starts *top*
    lines below line *first*. The whole text is highlighted, so a line
    below the top keeps the colors it has in the file. *credit* is the line
    that ``SourcePane`` keeps in view for a source that asks for a credit.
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
        lit: Collection[int] = (),
        credit: str = "",
    ) -> None:
        self.credit = credit
        self.code = code
        self.first = first
        self.marked = marked
        self.lit = lit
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
        self.top = self._within(top)

    def _within(self, top: int) -> int:
        """Return *top*, or the nearest line that keeps the last line in view."""
        return max(0, min(top, len(self._lines) - 1))

    def at(self, top: int) -> "Source":
        """Return the same source with its view *top* lines down.

        The copy keeps the colors, so a step of the wheel highlights nothing.
        """
        moved = copy(self)
        moved.top = self._within(top)
        return moved

    def opened(self, rows: int) -> "Source":
        """Return the same source with its view as a preview of *rows* rows opens.

        The view starts at the first line, or as far down as the first marked
        line needs to show.
        """
        hit = self.marked.start - self.first if self.marked else 0
        return self.at(hit - rows + 1)

    @property
    def count(self) -> int:
        """Return how many lines the text holds."""
        return len(self._lines)

    def _shown(self) -> list[tuple[int, Content]]:
        """Return each line from the top of the view, with its number."""
        return list(enumerate(self._lines[self.top :], self.first + self.top))

    def _line(self, number: int, code: Content, width: int) -> Content:
        """Return line *number* in exactly *width* cells."""
        style = "$line-number"
        if number in self.marked:
            style = "bold $line-number-hit" if number in self.lit else "bold $text"
        gutter = Content.assemble((f"{number:>{self._gutter}}  ", style))
        room = max(0, width - gutter.cell_length)
        return Content.assemble(gutter, code.truncate(room, ellipsis=True)).truncate(
            width, ellipsis=True
        )

    def render_strips(
        self, width: int, height: int | None, style: Style, options: RenderOptions
    ) -> list[Strip]:
        strips: list[Strip] = []
        # Each line is a content of its own, which counts its rows from 0. So
        # the row of a line in the view is written here, over that count.
        alone = replace(options, selection=None)
        for row, (number, code) in enumerate(self._shown()):
            line = self._line(number, code, width)
            if options.selection and options.selection_style:
                start, end = self._selected(options.selection, row, width)
                line = line.stylize(
                    options.selection_style,
                    self._margin + start,
                    self._margin + min(end, self._seen(code, width)),
                )
            for strip in line.render_strips(width, 1, style, alone):
                strips.append(strip.apply_offsets(0, row))
        return strips[:height] if height is not None else strips

    @property
    def _margin(self) -> int:
        """Return the cells that the number of a line and the gap after it take."""
        return self._gutter + 2

    def _seen(self, code: Content, width: int) -> int:
        """Return how many characters of the line *code* the view shows."""
        return len(code.truncate(max(0, width - self._margin), ellipsis=True))

    def _selected(self, selection: Selection, row: int, width: int) -> tuple[int, int]:
        """Return the start and the end of *selection* in the line at *row*.

        Row 0 is the top of the view, so a line above it has a row below 0.
        The number of a line is no part of it. The ``…`` of a line stands
        for the rest of that line, so a selection that holds it holds the
        rest.
        """
        span = selection.get_span(row)
        if span is None:
            return 0, 0
        code = self._lines[self.top + row]
        seen = self._seen(code, width)
        start, end = (
            len(code) if x < 0 or x - self._margin >= seen else max(0, x - self._margin)
            for x in span
        )
        return start, end

    def text_of(self, selection: Selection, width: int) -> str:
        """Return the text of the file under *selection*, in a view of *width* cells."""
        rows = range(-self.top, len(self._lines) - self.top)
        return "\n".join(
            _shown_by(line, *self._selected(selection, row, width))
            for row, line in zip(rows, self.code.split("\n"), strict=False)
            if selection.get_span(row) is not None
        )

    def moved(self, new: object) -> int | None:
        """Return how many rows up *new* shows the same text, or None for another."""
        if isinstance(new, Source) and (new.code, new.first) == (self.code, self.first):
            return new.top - self.top
        return None

    def get_optimal_width(self, rules: RulesMap, container_width: int) -> int:
        return container_width

    def get_height(self, rules: RulesMap, width: int) -> int:
        return len(self._lines) - self.top

    def plain(self, width: int) -> list[str]:
        """Return each line in view at *width* cells, without its styles."""
        return [self._line(number, code, width).plain for number, code in self._shown()]

    def lit_lines(self) -> list[int]:
        """Return the number of each line in view with its number in the accent."""
        return [
            number
            for number, _code in self._shown()
            if number in self.marked and number in self.lit
        ]


class SourcePane(Static):
    """The preview of the picker and the chat, with a text that a person can select.

    A drag that starts in the pane selects in the pane alone, wherever the
    pointer goes. The mouse belongs to the pane until the button is up.
    The wheel asks the window to move the view, because the window keeps
    how far down the view starts. *moved* says that a person moved the view.
    Until then the first marked line stays in view when the pane gets a size.
    """

    moved = False

    class Wheel(Message):
        """The wheel turned over the pane, to move the view by *lines*."""

        def __init__(self, lines: int) -> None:
            super().__init__()
            self.lines = lines

    def on_mouse_scroll_down(self, event: events.MouseScrollDown) -> None:
        event.stop()
        self.post_message(self.Wheel(WHEEL_LINES))

    def on_mouse_scroll_up(self, event: events.MouseScrollUp) -> None:
        event.stop()
        self.post_message(self.Wheel(-WHEEL_LINES))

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

        A hidden pane has no rows, so its view waits for the first size.
        """
        shown = self.content
        if self.moved or not self.text_rows or not isinstance(shown, Source):
            return
        opened = shown.opened(self.text_rows)
        if opened.top != shown.top:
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
        return shown.text_of(self._in_view(selection), self.size.width), "\n"

    def update(self, content: VisualType = "", *, layout: bool = True) -> None:
        """Show *content*. A selection stays on its text, or ends with that text."""
        selection = self.text_selection
        if selection is not None:
            shown = self.content
            rows = shown.moved(content) if isinstance(shown, Source) else None
            kept = {k: v for k, v in self.screen.selections.items() if k is not self}
            if rows is not None:
                start, end = self._in_view(selection)
                kept[self] = Selection(
                    None if start is None else start - (0, rows),
                    None if end is None else end - (0, rows),
                )
            self.screen.selections = kept
        super().update(content, layout=layout)

    def _in_view(self, selection: Selection) -> Selection:
        """Return *selection* with an end outside the pane at the edge of the view.

        The view ends above the credit of the source.
        A selection with no end at all is the whole text, as a double click
        selects it.
        """
        start, end = selection
        if start is None and end is None:
            return selection
        return Selection(
            Offset(0, 0) if start is None else start,
            self._end_of_view() if end is None else end,
        )

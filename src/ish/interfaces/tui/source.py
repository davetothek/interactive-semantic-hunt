"""The source in the preview of the picker and the chat, its lines marked.

Each line shows its number and its text in the colors of a Pygments
theme. Each line of the result carries a bar in the gutter, and its
number stands out. The lines that hold a word of the query carry a tint
across the whole width. A line that does not fit ends in ``…``, so the
preview never wraps a line and the numbers stay in one column. A person
selects a part of the text with the mouse, and gets the text of the file
without the numbers.
"""

from collections.abc import Collection
from dataclasses import replace

from rich.style import Style as RichStyle
from rich.syntax import Syntax, SyntaxTheme
from rich.text import Span
from textual.content import Content
from textual.css.styles import RulesMap
from textual.geometry import Offset
from textual.selection import Selection
from textual.strip import Strip
from textual.style import Style
from textual.visual import RenderOptions, Visual, VisualType
from textual.widget import Widget
from textual.widgets import Static

from ish.domain.text import split_lines

# The cells of a tab in the preview.
TAB_SIZE = 4

# The bar in the gutter of each line of the result, after its number. A
# theme with no background colors cannot tint a line that holds a word of
# the query, so that line shows a full block in place of the half block.
BAR = "▌"
LIT_BAR = "█"


def _foreground(style: str | RichStyle) -> RichStyle:
    """Return *style* without its background, so the tint of a line shows."""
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

    A marked line carries a bar in the gutter. With *tint*, the lines of
    *lit* also carry a tint across the whole width, and *lit* is *marked*
    when it is None. An ANSI theme has no tint that every terminal draws
    legibly under the colors of Pygments, so without *tint* a line of
    *lit* shows a full block in the gutter in place of the half block.
    The view starts *top* lines below line *first*. The whole text is
    highlighted, so a line below the top keeps the colors it has in the
    file.
    """

    def __init__(
        self,
        code: str,
        lexer: str,
        theme: str | SyntaxTheme,
        first: int,
        marked: range,
        *,
        tint: bool = True,
        top: int = 0,
        lit: Collection[int] | None = None,
    ) -> None:
        self.code = code
        self.tint = tint
        self.first = first
        self.marked = marked
        self.lit = marked if lit is None else lit
        self.syntax = Syntax(code, lexer, theme=theme)
        text = self.syntax.highlight(code.expandtabs(TAB_SIZE))
        # Drop the background of the Pygments theme. The pane draws in
        # the background of the Textual theme, and a marked line in its tint.
        text.style = ""
        text.spans = [Span(s.start, s.end, _foreground(s.style)) for s in text.spans]
        # Pygments ends the text with a newline, which is no line of the code.
        lines = text.split("\n", allow_blank=True)[: len(split_lines(code)) or 1]
        self._lines = [Content.from_rich_text(line) for line in lines]
        self._gutter = len(str(first + len(self._lines) - 1))
        # The last line stays in view, however far the view goes down.
        self.top = max(0, min(top, len(self._lines) - 1))

    @property
    def count(self) -> int:
        """Return how many lines the text holds."""
        return len(self._lines)

    def _shown(self) -> list[tuple[int, Content]]:
        """Return each line from the top of the view, with its number."""
        return list(enumerate(self._lines[self.top :], self.first + self.top))

    def _line(self, number: int, code: Content, width: int) -> Content:
        """Return line *number* in exactly *width* cells."""
        hit = number in self.marked
        held = hit and number in self.lit
        lit = held and self.tint
        bar = LIT_BAR if held and not self.tint else BAR
        gutter = Content.assemble(
            (f"{number:>{self._gutter}} ", "bold $accent" if hit else "$text-disabled"),
            (bar, "$accent") if hit else " ",
        )
        room = max(0, width - gutter.cell_length)
        line = Content.assemble(
            gutter, code.truncate(room, ellipsis=True, pad=lit)
        ).truncate(width, ellipsis=True)
        return line.stylize("on $warning-muted") if lit else line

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
        """Return the cells that the number and the bar of a line take."""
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

    def tinted(self) -> list[int]:
        """Return the number of each line in view that carries the tint."""
        if not self.tint:
            return []
        return [
            number
            for number, _code in self._shown()
            if number in self.marked and number in self.lit
        ]


class SourcePane(Static):
    """The preview of the picker and the chat, with a text that a person can select.

    A drag that starts in the pane selects in the pane alone, wherever the
    pointer goes. The mouse belongs to the pane until the button is up.
    """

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

        A selection with no end at all is the whole text, as a double click
        selects it.
        """
        start, end = selection
        if start is None and end is None:
            return selection
        return Selection(
            Offset(0, 0) if start is None else start,
            Offset(self.size.width, self.size.height - 1) if end is None else end,
        )

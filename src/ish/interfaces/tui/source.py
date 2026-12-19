"""The source in the preview of the picker and the chat, its lines marked.

Each line shows its number and its text in the colors of a Pygments
theme. The lines of the result carry a tint across the whole width, and
their numbers stand out. A line that does not fit ends in ``…``, so the
preview never wraps a line and the numbers stay in one column.
"""

from rich.style import Style as RichStyle
from rich.syntax import Syntax, SyntaxTheme
from rich.text import Span
from textual.content import Content
from textual.css.styles import RulesMap
from textual.strip import Strip
from textual.style import Style
from textual.visual import RenderOptions, Visual

from ish.domain.text import split_lines

# The cells of a tab in the preview.
TAB_SIZE = 4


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


class Source(Visual):
    """Lines of source from line *first*, with the lines of *marked* marked.

    With *tint*, a marked line carries a tint across the whole width. An
    ANSI theme has no tint that every terminal draws legibly under the
    colors of Pygments, so without *tint* the numbers mark the lines alone.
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
    ) -> None:
        self.code = code
        self.tint = tint
        self.first = first
        self.marked = marked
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
        gutter = Content.styled(
            f"{number:>{self._gutter}}  ",
            "bold $accent" if hit else "$text-disabled",
        )
        room = max(0, width - gutter.cell_length)
        line = Content.assemble(
            gutter, code.truncate(room, ellipsis=True, pad=hit and self.tint)
        ).truncate(width, ellipsis=True)
        return line.stylize("on $warning-muted") if hit and self.tint else line

    def render_strips(
        self, width: int, height: int | None, style: Style, options: RenderOptions
    ) -> list[Strip]:
        strips: list[Strip] = []
        for number, code in self._shown():
            line = self._line(number, code, width)
            strips.extend(line.render_strips(width, 1, style, options))
        return strips[:height] if height is not None else strips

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
        return [number for number, _code in self._shown() if number in self.marked]

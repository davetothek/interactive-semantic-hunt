"""The hints of a window of the TUI: a key, what it does, and a click that does it.

A hint shows in the key bar, below a reply, and on the border of a box. A
click on it runs the action of its key, and the mouse over it draws it with a
line below. ``Framed`` gives each event of the mouse to this module first, so a
click on a hint moves no focus and starts no selection of text.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import NamedTuple
from weakref import WeakKeyDictionary

from textual.content import Content
from textual.errors import NoWidget
from textual.geometry import Region
from textual.screen import Screen
from textual.style import Style
from textual.widget import Widget
from textual.widgets import Static

# The mark of the cells of a hint, which holds its action.
_ACTION = "ish_hint"

# How a hint shows while the mouse is over it.
HOVER = "bold underline"

# What stands between two parts of the text of a border.
_BETWEEN = " · "


class Hint(NamedTuple):
    """A key, what it does, and the action that a click runs.

    *weight* says how long the hint stays as a key bar gets narrow. The
    bar drops the least weight first. A hint with no *action* takes no click.
    """

    key: str
    does: str
    action: str = ""
    weight: int = 0

    @property
    def text(self) -> str:
        """Return the hint as the border of a box shows it."""
        return f"{self.key} {self.does}"


def drawn(hint: Hint, end: str = "") -> Content:
    """Return *hint* in the colors of the key bar, then *end*, which takes no click."""
    text = Content.assemble(
        (hint.key, "bold $accent"), (f" {hint.does}", "$text-muted")
    )
    return clicked(text, hint.action) + Content(end)


def clicked(text: Content, action: str) -> Content:
    """Return *text*, where a click runs *action*."""
    return text.stylize(Style.from_meta({_ACTION: action})) if action else text


class HintLine(Static):
    """A text that can hold hints, such as the key bar."""

    def __init__(
        self, text: Content | str = "", *, id: str | None = None, classes: str = ""
    ) -> None:
        self._text = Content(text) if isinstance(text, str) else text
        self._lit = ""
        super().__init__(self._text, id=id, classes=classes)

    def show(self, text: Content) -> None:
        """Show *text*, and keep the line below the hint under the mouse."""
        self._text = text
        self.light(self._lit)

    def light(self, action: str) -> None:
        """Draw the hint of *action* as the one under the mouse. Empty draws none."""
        self._lit = action
        text = self._text
        for start, end, style in self._text.spans:
            if isinstance(style, Style) and action:
                if style.meta.get(_ACTION) == action:
                    text = text.stylize(HOVER, start, end)
        self.update(text)


@dataclass
class _Border:
    """The parts of the text of a border, and the action under the mouse."""

    parts: tuple[str | Hint, ...]
    lit: str = ""


# The border of each box that holds a hint.
_BORDERS: WeakKeyDictionary[Widget, _Border] = WeakKeyDictionary()


def _words(part: str | Hint) -> str:
    return part.text if isinstance(part, Hint) else part


def show_on_border(box: Widget, *parts: str | Hint) -> None:
    """Write *parts* on the lower border of *box*, and leave each empty one out."""
    border = _BORDERS.setdefault(box, _Border(()))
    border.parts = tuple(filter(None, parts))
    _light_border(box, border.lit)


def _light_border(box: Widget, action: str) -> None:
    """Draw the border of *box* with the hint of *action* under the mouse."""
    border = _BORDERS[box]
    border.lit = action
    parts: list[str | tuple[str, str]] = []
    for part in border.parts:
        lit = isinstance(part, Hint) and action and part.action == action
        parts += [_BETWEEN, (_words(part), HOVER) if lit else _words(part)]
    box.border_subtitle = Content.assemble(*parts[1:])


@dataclass(frozen=True)
class Found:
    """The hint under the mouse: the widget that shows it, and its action."""

    widget: Widget
    action: str

    def light(self, on: bool) -> None:
        """Draw the hint as the one under the mouse, or as before."""
        action = self.action if on else ""
        if isinstance(self.widget, HintLine):
            self.widget.light(action)
        else:
            _light_border(self.widget, action)


def hint_at(screen: Screen, x: int, y: int) -> Found | None:
    """Return the hint at *x* and *y* of *screen*, or None."""
    try:
        widget, region = screen.get_widget_at(x, y)
    except NoWidget:
        return None
    if isinstance(widget, HintLine):
        action = screen.get_style_at(x, y).meta.get(_ACTION, "")
    elif widget in _BORDERS and y == region.bottom - 1:
        action = _on_border(widget, _BORDERS[widget].parts, x - region.x)
    else:
        return None
    return Found(widget, action) if action else None


def _on_border(box: Widget, parts: Sequence[str | Hint], x: int) -> str:
    """Return the action of the hint at the column *x* of the border, or empty."""
    text = Content(_BETWEEN.join(map(_words, parts)))
    # The border keeps a corner, a line, and a blank cell on each side of its text.
    width, height = box.outer_size
    shown = text.truncate(max(0, width - 6), ellipsis=True)
    line = box.render_lines(Region(0, height - 1, width, 1))[0]
    start = line.text.rfind(shown.plain)
    end = start + shown.cell_length
    for part in parts:
        cells = Content(_words(part)).cell_length
        if isinstance(part, Hint) and start <= x < min(end, start + cells):
            return part.action
        start += cells + len(_BETWEEN)
    return ""

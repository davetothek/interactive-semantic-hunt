"""The question field of the chat, which holds several lines.

One widget serves both sizes of the field, so the text, the cursor, and the
mode of Vim stay over a change of size. A small field shows the line of the
cursor and scrolls sideways. A large field wraps its lines.
"""

import re
from typing import ClassVar

from textual import events
from textual.actions import SkipAction
from textual.binding import Binding
from textual.document._document import Location
from textual.geometry import Offset
from textual.message import Message
from textual.widgets import TextArea

from ish.interfaces.tui.frame import ModalField

# The start of a word, as ``Input`` of Textual moves and deletes by word.
WORD_START = re.compile(r"(?<=\W)\w")


def pasted(text: str) -> str:
    """Drop the line breaks at the end of a paste, and keep the ones inside it.

    A copy of a whole line ends with one. A small field then shows the
    empty line after it.
    """
    return "\n".join(text.splitlines()).rstrip("\n")


class QuestionField(ModalField, TextArea):
    """The question of a chat, with the keys and the look of the query field.

    Enter sends the question. Alt+Enter writes a new line, and Shift+Enter
    does in a terminal that tells it from Enter. A backslash at the end of
    the line and Enter write one in every terminal.
    """

    # The colors of ``Input``, which draws the query field.
    DEFAULT_CSS = """
    QuestionField {
        scrollbar-size: 0 0;
        &:light .text-area--cursor, &:dark .text-area--cursor {
            background: $input-cursor-background;
            color: $input-cursor-foreground;
            text-style: $input-cursor-text-style;
        }
        & .text-area--placeholder { color: $text-disabled; }
        &:ansi {
            & .text-area--cursor {
                background: ansi_white;
                color: ansi_black;
                text-style: $input-cursor-text-style;
            }
            & .text-area--selection {
                background: $input-selection-background;
                color: $input-selection-foreground;
                text-style: none;
            }
            & .text-area--placeholder { color: ansi_default; text-style: dim; }
        }
    }
    """

    BINDINGS: ClassVar = [
        Binding("enter", "submit", "Send", show=False),
        Binding("shift+enter,alt+enter", "new_line", "New line", show=False),
        Binding("ctrl+shift+a", "select_all", "Select all", show=False),
    ]

    class Submitted(Message):
        """The person sent the question *value* of *field*."""

        def __init__(self, field: "QuestionField", value: str) -> None:
            super().__init__()
            self.field = field
            self.value = value

    def __init__(self, *, placeholder: str, id: str) -> None:
        super().__init__(
            placeholder=placeholder,
            id=id,
            soft_wrap=False,
            highlight_cursor_line=False,
        )
        self.match_cursor_bracket = False

    @property
    def value(self) -> str:
        """Return the text, with a line feed at the end of each line but the last."""
        return "\n".join(self.document.lines)

    @value.setter
    def value(self, text: str) -> None:
        """Write *text*, and keep the cursor and the view where they can stay."""
        if text == self.value:
            return
        cursor, view = self.cursor_position, self.scroll_offset
        self.load_text(text)
        self.scroll_to(view.x, view.y, animate=False, force=True, immediate=True)
        self.cursor_position = cursor

    @property
    def cursor_position(self) -> int:
        """Return how many characters of the text stand before the cursor."""
        row, column = self.cursor_location
        return sum(len(line) + 1 for line in self.document.lines[:row]) + column

    @cursor_position.setter
    def cursor_position(self, position: int) -> None:
        *above, line = self.value[: max(0, position)].split("\n")
        self.move_cursor((len(above), len(line)))

    @property
    def _draw_cursor(self) -> bool:
        """Return whether to draw the block now. The timer that blinks it runs on.

        Textual draws a block of its own for a cursor with no style, so an
        empty style as in ``ModalInput`` hides none.
        """
        return super()._draw_cursor and not self._beam()

    @property
    def beam_offset(self) -> Offset:
        """Return the cell of the screen where the next character goes.

        Textual keeps the cell of the cursor from the last move, and a new
        width wraps the text again. So find the cell at each read.
        """
        x, y = self.wrapped_document.location_to_offset(self.cursor_location)
        return self.content_region.offset + Offset(x, y) - self.scroll_offset

    @property
    def allow_vertical_scroll(self) -> bool:
        """Let the wheel scroll a large field alone.

        A small field shows the line of the cursor, which the border names.
        """
        return self.soft_wrap and super().allow_vertical_scroll

    @property
    def allow_horizontal_scroll(self) -> bool:
        """Let the wheel move no line sideways, away from the cursor."""
        return False

    def on_paste(self, event: events.Paste) -> None:
        """Give the text of the terminal to the handler of the widget."""
        event.text = pasted(event.text)

    def action_paste(self) -> None:
        """Paste the clipboard of the window as the terminal pastes a text.

        Edit here, because an event would wait behind an Enter in the queue.
        """
        if self._normal() is None:
            text = pasted(self.app.clipboard)
            self.replace(text, *self.selection, maintain_selection_offset=False)

    def on_resize(self) -> None:
        """Keep the cursor in view as the field gets another size."""
        self.call_after_refresh(self.scroll_cursor_visible)

    def action_new_line(self) -> None:
        """Write a new line at the cursor. The normal mode of Vim writes nothing."""
        if self._normal() is None:
            self.replace("\n", *self.selection, maintain_selection_offset=False)

    def action_submit(self) -> None:
        r"""Send the question, or write a new line for a ``\`` that ends the line."""
        row, column = self.cursor_location
        line = self.document[row]
        ends = column == len(line) and line.endswith("\\")
        if ends and self._normal() is None:
            start = (row, column - 1)
            self.replace("\n", start, (row, column), maintain_selection_offset=False)
        else:
            self.post_message(self.Submitted(self, self.value))

    def action_cursor_up(self, select: bool = False) -> None:
        """Go up a row, and leave the key to the window on the first one."""
        if self.navigator.is_first_wrapped_line(self.cursor_location) and not select:
            raise SkipAction()
        super().action_cursor_up(select)
        self._stand_on_character()

    def action_cursor_down(self, select: bool = False) -> None:
        """Go down a row, and leave the key to the window on the last one."""
        if self.navigator.is_last_wrapped_line(self.cursor_location) and not select:
            raise SkipAction()
        super().action_cursor_down(select)
        self._stand_on_character()

    def action_cursor_page_up(self) -> None:
        """Go up by the height of the field.

        On the first line of a small field, leave the key to the window, which
        scrolls the replies.
        """
        if not self.soft_wrap and self.cursor_location[0] == 0:
            raise SkipAction()
        super().action_cursor_page_up()
        self._stand_on_character()

    def action_cursor_page_down(self) -> None:
        """Go down by the height of the field.

        On the last line of a small field, leave the key to the window, which
        scrolls the replies.
        """
        if (
            not self.soft_wrap
            and self.cursor_location[0] == self.document.line_count - 1
        ):
            raise SkipAction()
        super().action_cursor_page_down()
        self._stand_on_character()

    def action_select_line(self) -> None:
        """Select the line. The normal mode of Vim selects nothing."""
        if self._normal() is None:
            super().action_select_line()

    def action_select_all(self) -> None:
        """Select all the text. The normal mode of Vim selects nothing."""
        if self._normal() is None:
            super().action_select_all()

    def _stand_on_character(self) -> None:
        """Take the cursor of the normal mode back from the end of a shorter line.

        Keep the column that the next line goes on from.
        """
        app = self._normal()
        if app is None:
            return
        cursor = self.cursor_position
        back = cursor - app.modes.leave(self.value, cursor).cursor
        row, column = self.cursor_location
        self.move_cursor((row, column - back), record_width=False)

    def action_cut(self) -> None:
        """Cut the selected text. With none, keep the line."""
        if not self.selection.is_empty:
            super().action_cut()

    def get_cursor_word_left_location(self) -> Location:
        """Return the start of the word before the cursor, as the query field does."""
        row, column = self.cursor_location
        if column == 0:
            return super().get_cursor_word_left_location()
        starts = [m.start() for m in WORD_START.finditer(self.document[row][:column])]
        return row, starts[-1] if starts else 0

    def get_cursor_word_right_location(self) -> Location:
        """Return the start of the next word, as the query field does."""
        row, column = self.cursor_location
        line = self.document[row]
        if column == len(line):
            return super().get_cursor_word_right_location()
        found = WORD_START.search(line[column:])
        return row, column + found.start() if found else len(line)

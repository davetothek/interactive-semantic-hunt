"""The box of the questions and the replies of the chat, and what it keeps in view.

A new question shows at the end of the box. When its answer comes, the
question goes to the top, so the person reads the answer from its first line.
A short answer shows whole. The box moves only while it shows the end, or while
it still stands where it put the last question. So a person who scrolled up
keeps the place, and one who goes to the end follows the chat again.
"""

from textual.app import RenderResult
from textual.containers import Vertical, VerticalScroll
from textual.content import Content
from textual.widget import Widget

from ish.interfaces.tui.frame import NormalKeys

# The share of the box that the question of an answer takes at most. Of a taller
# question, such as a log, its end shows in that share.
QUESTION_SHARE = 3
# The rows of a question of one line, which show in a box of any height.
QUESTION_ROWS = 2


class Turns(Vertical):
    """The questions and the replies. With none, *hello* stands in the middle."""

    DEFAULT_CSS = """
    Turns { content-align: center middle; text-align: center; }
    """

    hello = Content("")

    def say(self, hello: Content) -> None:
        """Show *hello* while the chat holds no question."""
        self.hello = hello
        self.refresh()

    def render(self) -> RenderResult:
        return super().render() if self.children else self.hello


class Replies(NormalKeys, VerticalScroll):
    """The box of the questions and the replies, which a click or Tab focuses."""

    # Where the box stands while it shows a long answer from its question.
    _placed: int | None = None
    # The number of the last ``hold()``, and True until the box shows its
    # reply. The next block can come before the box is laid out again, and
    # then only the last one moves the box.
    _hold = 0
    _holds = False

    def follows(self) -> bool:
        """Return True while the box moves with the chat."""
        if self._holds:
            return True
        if self._placed is not None:
            return self.scroll_offset.y == self._placed
        return not self._anchor_released or self.scroll_y >= self.max_scroll_y

    def show_end(self) -> None:
        """Go to the end, and stay there as the box grows."""
        self._hold += 1
        self._holds = False
        self._placed = None
        # At once. A scroll that waits for the layout can come after the reply.
        self.scroll_end(animate=False, immediate=True)

    def hold(self) -> int:
        """Stay in place through a change, and return a number for ``show_reply()``.

        Without it, the box shows its end for one frame, and then the
        question. Return 0 when the person scrolled away, so nothing must move.
        """
        if not self.follows():
            return 0
        self._hold += 1
        self._holds = True
        self.release_anchor()
        return self._hold

    def show_reply(self, question: Widget, hold: int) -> None:
        """Put *question* at the top once the box is laid out, or show the end.

        The box shows its end when all below the question fits. *hold* is what
        ``hold()`` returned before the change, and 0 moves nothing.
        """
        if hold:
            self.call_after_refresh(self._show_reply, question, hold)

    def _show_reply(self, question: Widget, hold: int) -> None:
        if hold != self._hold or not question.is_attached:
            return
        self._holds = False
        top = question.virtual_region.y
        for parent in question.ancestors:
            if parent is self or not isinstance(parent, Widget):
                break
            top += parent.virtual_region.y
        end = top + question.virtual_region.height
        rows = max(self.size.height // QUESTION_SHARE, QUESTION_ROWS)
        top = max(top, end - rows)
        if top >= self.max_scroll_y:
            self.show_end()
            return
        self._placed = top
        self.scroll_to(y=top, animate=False, immediate=True)

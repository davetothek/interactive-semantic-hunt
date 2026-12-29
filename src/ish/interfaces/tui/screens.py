"""The screens over a window of the TUI: its keys, its settings, and the kept chats.

F1, and ``?`` in the normal mode of Vim, show each key of the window.
F2 shows the options of the TUI. A change writes one option to the
config file of the user. When a source above that file sets the option,
the screen names the source and writes nothing, because the next start
would not read the value.

``ctrl+l`` in the chat shows the chats kept of the tree. Enter opens the
marked chat, ``p`` pins it or unpins it, and ``d`` deletes it after the
person confirms with ``y``. The screen changes a chat through the
functions that the chat gives it, and decides nothing of its own.

``ctrl+r`` shows the trees of this machine and the server. Enter opens
the marked one, and ``ctrl+r`` again goes to the other side. The window
opens the place, and says no when it cannot leave its own.
"""

import asyncio
import textwrap
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from itertools import zip_longest
from typing import ClassVar, cast

from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.content import Content
from textual.screen import ModalScreen
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from ish.application.ports.chat_store import StoredChat
from ish.interfaces.format import cell_width, cut_left
from ish.interfaces.places import Place, Row
from ish.interfaces.plain import plain, plain_line
from ish.interfaces.tui.hints import Hint, show_on_border
from ish.interfaces.tui.theme import ReadableList
from ish.interfaces.vocabulary import HelpGroup
from ish.interfaces.worker import in_thread

# The style of a box over the window. A veil dims the window behind it. A
# color of the terminal has no value that a veil can mix, so an ANSI theme
# gets none, and the window draws its own text dim.
SCREEN_CSS = """
{name} {{
    align: center middle;
    background: $background 60%;
}}
{name}:ansi {{
    background: transparent;
}}
{name} > Vertical {{
    width: 72;
    max-width: 100%;
    height: auto;
    max-height: 100%;
    border: round $accent;
    border-title-color: $accent;
    border-title-style: bold;
    border-subtitle-color: $text-muted;
    background: $background;
    padding: 0 1;
}}
"""

# Keys, each with what it does, and the keys of a window under their headings.
Rows = Sequence[tuple[str, str]]
Help = Mapping[HelpGroup, Rows]

# The hint that closes a screen, on its border.
CLOSE = Hint("esc", "close", "close")

# The width of the list of the keys, with its border, and the most cells
# that its keys take. A key that is longer has a line break in its text.
KEYS_WIDTH = 72
KEY_CELLS = 22

# The cells beside the text of the list of the keys: the border, the padding,
# and the bar that scrolls it.
KEYS_FRAME = 5

# The cells of the title of an option, so the values start in one column.
TITLE_CELLS = 18

# The width of the list of the places, with its border.
PLACES_CELLS = 96

# The most cells that the name of a place takes in the list.
NAME_CELLS = 30


@dataclass
class Choice:
    """One option of the settings screen: its values, and the one in use.

    *source* names what sets the option over the file of the user, or
    is None when a write to that file takes effect.
    """

    name: str
    title: str
    values: tuple[object, ...]
    value: object
    source: str | None = None

    def shown(self) -> str:
        """Return the value as the screen shows it."""
        if isinstance(self.value, bool):
            return "on" if self.value else "off"
        if self.value == "":
            return "as Keymap says"
        return str(self.value)

    def stepped(self, step: int) -> object:
        """Return the value *step* places on from the one in use, round the end."""
        at = self.values.index(self.value) if self.value in self.values else -1
        return self.values[(at + step) % len(self.values)]

    def line(self) -> Content:
        """Return the line of the option: its title, its value, and its source."""
        parts: list[tuple[str, str] | str] = [
            f" {self.title:<{TITLE_CELLS}}",
            (self.shown(), "bold $accent"),
        ]
        if self.source is not None:
            parts.append((f"  set by {self.source}", "$warning"))
        return Content.assemble(*parts)


# The actions of a window that the keys of a screen over it run: quit
# with ctrl+q, and interrupt with ctrl+c.
ENDS = frozenset({"quit", "interrupt"})


class ClosingScreen[R](ModalScreen[R]):
    """A screen over a window that closes once, and loses no key as it does.

    Keys can come faster than the screen closes, from a held key or from a
    program that types. They wait at the screen then, behind the key that
    closes it. So the screen reads each key here, in order. A key after the
    closing one goes on to what the terminal shows by then, as a slower key
    does.
    """

    @property
    def on_top(self) -> bool:
        """Return True while no screen is above this one, and it has not closed.

        A window that ends has no screen at all.
        """
        return self.app.screen_stack[-1:] == [self]

    async def on_key(self, event: events.Key) -> None:
        """Read a key, or give it to the window when the screen has closed."""
        event.stop()
        if self.on_top:
            await self.take_key(event)
        elif self.app.screen_stack:
            await self.app.on_event(events.Key(event.key, event.character))

    async def take_key(self, event: events.Key) -> None:
        """Run the binding of a key, if it has one.

        The app does this for a key that goes up to it, a while later.
        """
        await self.app._check_bindings(event.key)

    def close(self, result: R | None = None) -> bool:
        """Close the screen. Return False when it has closed already.

        ``dismiss()`` takes the screen on top away, whichever it is, so only
        this method calls it.
        """
        if not self.on_top:
            return False
        self.dismiss(result)
        return True


class ScreenList(ReadableList):
    """The list of a screen, whose keys the screen reads at once.

    A key that goes up from the list to the screen takes a while, in which
    the next key can overtake it.
    """

    async def _on_key(self, event: events.Key) -> None:
        event.prevent_default()
        await cast(ClosingScreen, self.screen).on_key(event)


class OverScreen(ClosingScreen[None]):
    """A screen over a window, where ctrl+c and ctrl+q end the window too.

    A modal screen of Textual hides the bindings of the window, so the
    screen binds both keys itself. Priority, so they run before the
    screen takes the key for itself.
    """

    BINDINGS: ClassVar = [
        Binding("ctrl+c", "app.interrupt", "Quit", show=False, priority=True),
        Binding("ctrl+q", "app.quit", "Quit", show=False, priority=True),
    ]


class ListScreen(OverScreen):
    """A screen with a list, where Enter or a click chooses a row."""

    async def take_key(self, event: events.Key) -> None:
        # The list tells of a choice in a message, which the next key overtakes.
        if event.key == "enter":
            await self.action_choose()
        else:
            await super().take_key(event)

    async def on_option_list_option_selected(
        self, event: OptionList.OptionSelected
    ) -> None:
        """Choose the row of a click, but not twice."""
        event.stop()
        if self.on_top:
            await self.action_choose()

    async def action_choose(self) -> None:
        """Do what the screen does with the marked row."""

    def action_close(self) -> None:
        self.close()

    def action_cursor(self, step: int) -> None:
        """Mark the row *step* rows on, as the arrows do."""
        listed = self.query_one(OptionList)
        at = (listed.highlighted or 0) + step
        listed.highlighted = max(0, min(listed.option_count - 1, at))


# The keys that scroll the list of the keys, and the share of its height
# that each one moves. The letters scroll it in the normal mode of Vim.
SCROLLS = {"up": -0.1, "down": 0.1, "pageup": -1, "pagedown": 1}
VIM_SCROLLS = {"k": -0.1, "j": 0.1, "ctrl+u": -0.5, "ctrl+d": 0.5}


def key_lines(keys: Help | Rows, width: int) -> Content:
    """Return the list of *keys* in *width* cells, for the screen of F1.

    A mapping gives the keys under each heading. A long text goes on below its
    own start, and so does a key with a line break.
    """
    groups = [("", keys)] if isinstance(keys, Sequence) else list(keys.items())
    names = [part for _, rows in groups for key, _ in rows for part in key.split("\n")]
    column = 2 + max(map(len, names), default=0)
    shown: list[Content] = []
    for heading, rows in groups:
        if heading:
            space = [Content("")] if shown else []
            shown += [*space, Content.styled(heading, "bold $foreground")]
        for key, does in rows:
            texts = textwrap.wrap(does, max(1, width - column))
            for name, text in zip_longest(key.split("\n"), texts, fillvalue=""):
                line = Content.assemble((f"{name:<{column}}", "bold $accent"), text)
                shown.append(line.rstrip())
    return Content("\n").join(shown)


class KeysScreen(OverScreen):
    """Each key of a window and what it does, under headings.

    F1, Esc, ``q``, any other key, and a click outside the box close it. A
    list that is longer than the terminal scrolls with the arrows, with
    page up and page down, with the wheel, and in the *normal* mode with
    the keys of Vim. Each of them closes a list that shows whole.
    """

    DEFAULT_CSS = (
        SCREEN_CSS.format(name="KeysScreen")
        + f"KeysScreen > Vertical {{ width: {KEYS_WIDTH}; }}"
        + """
    KeysScreen > Vertical {
        overflow-y: auto;
        scrollbar-size-vertical: 1;
    }
    """
    )

    def __init__(self, keys: Help | Rows, *, normal: bool = False) -> None:
        super().__init__()
        self.keys = keys
        self._scrolls = {**SCROLLS, **(VIM_SCROLLS if normal else {})}

    def compose(self) -> ComposeResult:
        with Vertical() as box:
            box.border_title = "Keys"
            yield Static(self._lines(), id="key-list")

    def _lines(self) -> Content:
        """Return the list in the width that the terminal gives it."""
        return key_lines(self.keys, min(KEYS_WIDTH, self.app.size.width) - KEYS_FRAME)

    def on_resize(self) -> None:
        """Lay the list out again, and name the keys that scroll a longer one."""
        self.query_one("#key-list", Static).update(self._lines())
        self.call_after_refresh(self._name_keys)

    def _name_keys(self) -> None:
        box = self.query_one(Vertical)
        if box.max_scroll_y:
            more = Hint("↑↓", "more", "page(1)")
            show_on_border(box, more, Hint("any other key", "closes", "close"))
        else:
            show_on_border(box, Hint("any key", "closes", "close"))

    def on_click(self, event: events.Click) -> None:
        """Close the list on a click outside its box."""
        if event.widget is self:
            self.close()

    def action_close(self) -> None:
        self.close()

    def action_page(self, share: float) -> None:
        """Scroll the list by *share* of its height."""
        box = self.query_one(Vertical)
        rows = round(share * box.size.height)
        box.scroll_relative(y=rows, animate=False, immediate=True)

    async def take_key(self, event: events.Key) -> None:
        box = self.query_one(Vertical)
        share = self._scrolls.get(event.key)
        if share is None or not box.max_scroll_y:
            self.close()
        else:
            self.action_page(share)


class SettingsScreen(ListScreen):
    """The options of the TUI. Enter or the arrows change the marked one.

    *write* writes an option and takes it, and returns why it could not,
    or nothing.
    """

    DEFAULT_CSS = (
        SCREEN_CSS.format(name="SettingsScreen")
        + """
    SettingsScreen OptionList, SettingsScreen OptionList:focus {
        height: auto;
        border: none;
        padding: 0;
        background: $background;
        background-tint: $background 0%;
    }
    SettingsScreen #where {
        color: $text-muted;
        margin: 1 0 0 0;
    }
    """
    )

    BINDINGS: ClassVar = [
        Binding("escape,f2,q", "close", "Close"),
        Binding("right,space,l", "step(1)", "Next value"),
        Binding("left,h", "step(-1)", "Previous value"),
        Binding("j,ctrl+j", "cursor(1)", "Next option"),
        Binding("k,ctrl+k", "cursor(-1)", "Previous option"),
    ]

    def __init__(
        self, choices: list[Choice], write: Callable[[str, object], str], where: str
    ):
        """Show *choices*, and write each change with *write* to the file *where*."""
        super().__init__()
        self.choices = choices
        self._write = write
        self.where = where

    def compose(self) -> ComposeResult:
        with Vertical() as box:
            box.border_title = "Settings"
            show_on_border(box, Hint("enter or ← →", "change", "step(1)"), CLOSE)
            yield ScreenList(*(Option(c.line()) for c in self.choices), id="choices")
            yield Static(f"A change is written to {self.where}", id="where")

    def on_mount(self) -> None:
        listed = self.query_one(OptionList)
        listed.highlighted = 0
        listed.focus()

    async def action_choose(self) -> None:
        self.action_step(1)

    def action_step(self, step: int) -> None:
        """Give the marked option its next value, or say why it keeps its value."""
        listed = self.query_one(OptionList)
        index = listed.highlighted or 0
        choice = self.choices[index]
        if choice.source is not None:
            self.notify(
                f"{choice.source} sets {choice.name}, so nothing is written.",
                severity="warning",
            )
            return
        value = choice.stepped(step)
        failure = self._write(choice.name, value)
        if failure:
            self.notify(failure, severity="error")
            return
        choice.value = value
        listed.replace_option_prompt_at_index(index, choice.line())


class ConfirmScreen(ClosingScreen[bool]):
    """A question that ``y`` answers yes. Any other key answers no."""

    DEFAULT_CSS = SCREEN_CSS.format(name="ConfirmScreen")

    def __init__(self, title: str, text: str) -> None:
        super().__init__()
        self.title_text = title
        self.text = text

    def compose(self) -> ComposeResult:
        with Vertical() as box:
            box.border_title = self.title_text
            no = Hint("any other key", "no", "answer(False)")
            show_on_border(box, Hint("y", "yes", "answer(True)"), no)
            yield Static(Content(plain(self.text)), id="question-text")

    async def take_key(self, event: events.Key) -> None:
        self.action_answer(event.character == "y")

    def action_answer(self, yes: bool) -> None:
        """Close the question with its answer."""
        self.close(yes)


class ChatsScreen(ListScreen):
    """The chats kept of a tree: open one, pin or unpin it, or delete it.

    *listed* reads the chats again, the pinned ones first. *pin* pins a
    chat or unpins it. *delete* deletes it, and *opened* opens it, after
    the screen closes. *line* gives the line of a chat. A change that
    fails raises ``ValueError`` or ``OSError``, and the screen shows
    why. Under the keymap ``vim``, the key bar names ``j`` and ``k``.
    """

    DEFAULT_CSS = (
        SCREEN_CSS.format(name="ChatsScreen")
        + """
    ChatsScreen > Vertical { width: 96; }
    ChatsScreen OptionList, ChatsScreen OptionList:focus {
        height: auto;
        max-height: 20;
        border: none;
        padding: 0;
        background: $background;
        background-tint: $background 0%;
    }
    """
    )

    BINDINGS: ClassVar = [
        Binding("escape,q", "close", "Close"),
        Binding("j,ctrl+j", "cursor(1)", "Next chat"),
        Binding("k,ctrl+k", "cursor(-1)", "Previous chat"),
        Binding("p", "pin", "Pin a chat"),
        Binding("d", "delete", "Delete a chat"),
    ]

    def __init__(
        self,
        listed: Callable[[], list[StoredChat]],
        *,
        line: Callable[[StoredChat], str],
        pin: Callable[[StoredChat], StoredChat],
        delete: Callable[[StoredChat], Awaitable[None]],
        opened: Callable[[StoredChat], Awaitable[None]],
        warning: str,
        vim: bool = False,
    ) -> None:
        super().__init__()
        self._listed = listed
        self._line = line
        self._pin = pin
        self._delete = delete
        self._opened = opened
        self._warning = warning
        self.vim = vim
        self.chats: list[StoredChat] = []

    def compose(self) -> ComposeResult:
        move = "j/k" if self.vim else "↑↓"
        with Vertical() as box:
            box.border_title = "Kept chats"
            show_on_border(
                box,
                f"{move} move",
                Hint("↵", "open", "choose"),
                Hint("p", "pin or unpin", "pin"),
                Hint("d", "delete", "delete"),
                CLOSE,
            )
            yield ScreenList(id="kept-chats")

    def on_mount(self) -> None:
        self.show(None)
        self.query_one(OptionList).focus()

    def show(self, marked: str | None) -> None:
        """Read the chats again, and mark the chat *marked*, else the first."""
        self.chats = self._listed()
        if not self.chats:
            self.close()
            return
        listed = self.query_one(OptionList)
        listed.clear_options()
        listed.add_options(
            Option(Content(plain_line(self._line(c)))) for c in self.chats
        )
        ids = [c.id for c in self.chats]
        listed.highlighted = ids.index(marked) if marked in ids else 0

    def marked(self) -> StoredChat:
        """Return the marked chat."""
        return self.chats[self.query_one(OptionList).highlighted or 0]

    async def action_choose(self) -> None:
        chosen = self.marked()
        if self.close():
            await self._opened(chosen)

    def action_pin(self) -> None:
        """Pin the marked chat, or unpin it, and list the chats again."""
        chosen = self.marked()
        try:
            changed = self._pin(chosen)
        except (ValueError, OSError) as exc:
            self.notify(str(exc), severity="error", markup=False)
            return
        said = "pinned" if changed.pinned else "unpinned"
        self.notify(f"The chat is {said}: {changed.name}", markup=False)
        self.show(chosen.id)

    def action_delete(self) -> None:
        """Ask whether to delete the marked chat, and delete it on ``y``."""
        chosen = self.marked()

        async def answered(yes: bool | None) -> None:
            if not yes:
                return
            try:
                await self._delete(chosen)
            except (ValueError, OSError) as exc:
                self.notify(str(exc), severity="error", markup=False)
                return
            self.notify(f"The chat is deleted: {chosen.name}", markup=False)
            # Mark the chat below the deleted one, else the one above it.
            at = self.chats.index(chosen)
            rest = self.chats[at + 1 :] + self.chats[:at][::-1]
            self.show(rest[0].id if rest else None)

        self.app.push_screen(
            ConfirmScreen("Delete a chat", f"{chosen.name}\n\n{self._warning}"),
            answered,
        )


class PlacesScreen(ListScreen):
    """The places a person can open: the trees of this machine, and the server.

    *notes* reads the state of each row on a thread, because a folder can
    be on a slow disk. *opened* opens a place, and *other* goes to the
    other side. Each returns False when the window refuses, and the
    screen then stays. *last* is a muted text below the list, which says
    what the list lacks. Under the keymap ``vim``, the key bar names ``j``
    and ``k``.
    """

    DEFAULT_CSS = (
        SCREEN_CSS.format(name="PlacesScreen")
        + f"PlacesScreen > Vertical {{ width: {PLACES_CELLS}; }}"
        + """
    PlacesScreen OptionList, PlacesScreen OptionList:focus {
        height: auto;
        max-height: 20;
        border: none;
        padding: 0;
        background: $background;
        background-tint: $background 0%;
        text-wrap: nowrap;
        text-overflow: ellipsis;
    }
    PlacesScreen #no-server {
        color: $text-muted;
    }
    """
    )

    BINDINGS: ClassVar = [
        Binding("escape,q", "close", "Close"),
        Binding("j,ctrl+j", "cursor(1)", "Next place"),
        Binding("k,ctrl+k", "cursor(-1)", "Previous place"),
        Binding("ctrl+r", "other", "The other side"),
    ]

    def __init__(
        self,
        rows: Sequence[Row],
        *,
        notes: Callable[[Sequence[Row]], Mapping[str, str]],
        opened: Callable[[Place], bool],
        other: Callable[[], bool],
        last: str = "",
        vim: bool = False,
    ) -> None:
        super().__init__()
        self.rows = list(rows)
        self._notes = notes
        self._opened = opened
        self._other = other
        self.last = last
        self.vim = vim

    def compose(self) -> ComposeResult:
        move = "j/k" if self.vim else "↑↓"
        with Vertical() as box:
            box.border_title = "Open a tree"
            show_on_border(
                box,
                f"{move} move",
                Hint("↵", "open", "choose"),
                Hint("^r", "other side", "other"),
                CLOSE,
            )
            yield ScreenList(*(Option(self.line(row)) for row in self.rows))
            if self.last:
                yield Static(Content(self.last), id="no-server")

    def on_mount(self) -> None:
        listed = self.query_one(OptionList)
        shown = [at for at, row in enumerate(self.rows) if row.open]
        listed.highlighted = shown[0] if shown else 0
        listed.focus()
        self.run_worker(self._show_notes())

    def line(self, row: Row, note: str = "") -> Content:
        """Return the line of *row*: its name, and then its side and its state."""
        width = min(NAME_CELLS, max(cell_width(one.place.name) for one in self.rows))
        name = cut_left(row.place.name, width)
        room = " " * (width - cell_width(name))
        color = "$primary" if row.place.host is None else "$secondary"
        # The border and the padding of the box take four cells.
        cells = min(PLACES_CELLS, self.app.size.width) - 4 - (width + 4)
        return Content.assemble(
            (f" {name}{room}   ", f"bold {color}"),
            (row.detail(note, cells), "$text-muted"),
        )

    async def _show_notes(self) -> None:
        """Read the state of each place on a thread, and write it on its row."""
        notes = await in_thread(
            asyncio.get_running_loop(), self._notes, self.rows, name="ish-places"
        )
        listed = self.query_one(OptionList)
        for at, row in enumerate(self.rows):
            note = notes.get(row.place.key)
            if note:
                listed.replace_option_prompt_at_index(at, self.line(row, note))

    async def action_choose(self) -> None:
        marked = self.query_one(OptionList).highlighted or 0
        if self._opened(self.rows[marked].place):
            self.close()

    def action_other(self) -> None:
        """Go to the other side, without a look at the list."""
        if self._other():
            self.close()

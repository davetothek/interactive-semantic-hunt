"""The frame the picker and the chat share, laid out for 80 columns.

Both windows show a status line at the top, boxes with a title on the
border, a field with a prompt, and a key bar at the bottom. Both read
the keymap of the settings, keep the theme a person chose, show a list
of keys on F1, and change their options on F2. A list of either window
marks its highlighted row with a bar, and a source shows in one preview.
"""

import asyncio
import signal
import subprocess
import sys
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, ClassVar, cast

from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from textual import events, on
from textual.app import App, SuspendNotSupported
from textual.binding import Binding
from textual.content import Content
from textual.css.query import NoMatches
from textual.driver import Driver
from textual.errors import NoWidget
from textual.geometry import Offset, Region
from textual.notifications import SeverityLevel
from textual.screen import ModalScreen
from textual.strip import Strip
from textual.widget import Widget
from textual.widgets import Input, OptionList, Static

from ish import programs
from ish.domain.chunk import Chunk
from ish.interfaces.copies import OPENING, Opening
from ish.interfaces.editor import EditorError, Started, launch, start
from ish.interfaces.places import (
    NO_SERVER,
    NOTHING,
    Carried,
    Joinable,
    Kept,
    NoFolder,
    Opened,
    Place,
    Places,
    Switch,
    ToSearch,
    folder_at,
    why_not,
)
from ish.interfaces.plain import plain, plain_line
from ish.interfaces.results import LongLines
from ish.interfaces.signals import (
    exit_on_signal,
    hangup_terminates,
    terminated_as_interrupt,
)
from ish.interfaces.tui.cursor import with_beam
from ish.interfaces.tui.hints import Found, Hint, HintLine, drawn, hint_at
from ish.interfaces.tui.keymap import Modes, name_alt_enter
from ish.interfaces.tui.late import EarlyKeys, NextKeys, hearing
from ish.interfaces.tui.rows import spread
from ish.interfaces.tui.screens import (
    ENDS,
    KEY_CELLS,
    Choice,
    Help,
    KeysScreen,
    PlacesScreen,
    SettingsScreen,
)
from ish.interfaces.tui.source import Source, SourcePane
from ish.interfaces.tui.theme import OPTION as THEME_OPTION
from ish.interfaces.tui.theme import (
    ReadableList,
    ThemeKeeper,
    number_colors,
    register_themes,
    syntax_theme,
)
from ish.interfaces.vocabulary import (
    PAGE_BAR,
    SHARED,
    HelpGroup,
    Shared,
    copied,
    shared_bar,
    shared_help,
    side_words,
)
from ish.interfaces.worker import DaemonWorker, in_thread
from ish.settings import Settings, keymap_of, set_above_the_user

# The width at which the panes of a window stand side by side. A
# narrower terminal shows them one above the other.
WIDE = 120

# The rows of a window outside its panes: the status line, the field with
# its border, and the key bar.
FRAME_ROWS = 5

# The style of a box, a field, the status line, and the key bar. The rule
# of Screen also reaches each box over the window, and it wins over the style
# of the box. So it sets no background, which would hide the window.
FRAME_CSS = """
Screen {
    layout: vertical;
}
/* A theme of Textual selects with a half-clear tint, on which a color of
   code can vanish. Draw a selected text in one color. An ANSI theme has a
   pair of its own. */
Screen > .screen--selection {
    background: $primary;
    color: $background;
}
Screen:ansi > .screen--selection {
    background: $screen-selection-background;
    color: $screen-selection-foreground;
}
#status {
    padding: 0 1;
}
.box {
    border: round $border-blurred;
    border-title-color: $foreground;
    border-title-style: bold;
    border-subtitle-color: $text-muted;
    background: $background;
    background-tint: $background 0%;
    scrollbar-size-vertical: 1;
}
/* The box that has the focus takes the color of the side. */
.box:focus, .box:focus-within {
    border: round $accent;
    border-title-color: $accent;
}
.field {
    height: 3;
    border: round $accent;
    border-title-color: $accent;
    border-title-style: bold;
    border-subtitle-color: $text-muted;
    padding: 0 1;
}
#prompt {
    width: 2;
    color: $accent;
    text-style: bold;
}
/* The box of the field on a server takes the color of that side, and so
   does the box that has the focus. */
.field.server, .server .box:focus, .server .box:focus-within {
    border: round $secondary;
    border-title-color: $secondary;
}
.field.server #prompt {
    color: $secondary;
}
/* The field is quiet while another box has the focus. */
.field.quiet, .field.server.quiet {
    border: round $border-blurred;
    border-title-color: $foreground;
}
.field.quiet #prompt, .field.server.quiet #prompt {
    color: $text-muted;
}
.field Input, .field Input:focus, .field TextArea, .field TextArea:focus {
    width: 1fr;
    height: 1;
    border: none;
    padding: 0;
    background: $background;
    background-tint: $background 0%;
}
/* A list keeps no focus, and an ANSI theme draws the highlight of a list
   without focus in the colors of every other row. Draw it as the focused
   cursor. */
ResultList > .option-list--option-highlighted {
    color: $block-cursor-foreground;
    background: $block-cursor-background;
    text-style: $block-cursor-text-style;
}
ResultList > .option-list--option-disabled {
    color: $foreground;
}
#keys {
    height: 1;
    padding: 0 1;
    text-wrap: nowrap;
    text-overflow: ellipsis;
}
"""


Run = Callable[..., subprocess.CompletedProcess]

# Starts a program apart from the window for a file or a web page: ``editor.start``.
Start = Callable[[list[str] | None, Path | str], Started | None]


def discard_typed_keys() -> None:
    """Drop the keys typed while a program had the terminal.

    The window must not read them when it comes back. A platform with no
    ``termios`` keeps them.
    """
    try:
        import termios
    except ImportError:
        return
    try:
        termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
    except (termios.error, OSError, ValueError):
        # Standard input is no terminal, so no key is pending.
        pass


class StatusLine(Widget):
    """One line with a part at each end, laid out at the width it gets."""

    DEFAULT_CSS = """
    StatusLine { height: 1; }
    """

    def __init__(self, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self.left = Content("")
        self.right = Content("")

    def show(self, left: Content, right: Content) -> None:
        """Show *left* at the left end and *right* at the right end."""
        self.left = left
        self.right = right
        self.refresh()

    def render(self) -> Content:
        return spread(self.left, self.right, self.size.width)


def in_normal_mode(app: App) -> "Framed | None":
    """Return *app* while it is a window in the normal mode, or None."""
    return app if isinstance(app, Framed) and app.modes.normal else None


def keeps_for_the_next(app: App, event: events.Event) -> bool:
    """Keep *event* once *app* ended for another window, and stop it here.

    Return False while the window goes on.
    """
    driver = app._driver
    if not isinstance(driver, EarlyKeys) or not driver.keeps(event):
        return False
    event.stop()
    event.prevent_default()
    return True


class NormalKeys:
    """Make a widget of a window read each key as the window does.

    A click or Tab gives the focus to a list or to the replies, and the
    normal mode stays on. The widget then runs the action of each key of
    ``NORMAL``, so ``j`` and ``i`` act there as in the field. Each other
    key goes on to the widget, and Esc goes on to the window, which
    gives the focus back to the field.

    Outside the normal mode, a key that prints goes to the field, and types
    there. *keeps* names the keys that the widget itself reads.

    A plain class, because a subclass of Widget takes ``can_focus`` of
    Widget and would make the widget unable to take the focus.
    """

    # The window of the widget, which Widget gives.
    app: App

    keeps: ClassVar[frozenset[str]] = frozenset()

    async def _on_key(self, event: events.Key) -> None:
        app = in_normal_mode(self.app)
        if app is not None and event.key != "escape":
            await app.read_normal(event, field=False)


class ResultList(NormalKeys, ReadableList):
    """A list with a bar at the left of the highlighted row.

    Each row starts with one blank cell for the bar. The bar marks the
    row in a theme whose highlight is a faint tint. The highlighted row
    reads on the highlight, as ``ReadableList`` draws it.

    A click marks its row. A double click chooses the row, as Enter does.
    """

    COMPONENT_CLASSES: ClassVar[set[str]] = {
        *OptionList.COMPONENT_CLASSES,
        "result-list--bar",
    }

    DEFAULT_CSS = """
    ResultList > .result-list--bar {
        color: $accent;
        background: $block-cursor-background;
    }
    """

    def highlighted_parts(self, line: Strip) -> list[Segment]:
        """Return the bar, then the highlighted *line* from its second cell."""
        bar = Segment("▌", self.get_component_rich_style("result-list--bar"))
        return [bar, *line.crop(1)]

    async def _on_click(self, event: events.Click) -> None:
        # The list of Textual chooses the row of each click.
        event.prevent_default()
        row = event.style.meta.get("option")
        if row is None or self.get_option_at_index(row).disabled:
            return
        self.highlighted = row
        if event.chain == 2:
            self.action_select()


def key_bar(keys: Sequence[Sequence[Any]]) -> Content:
    """Return the key bar: each key in the accent, and what it does."""
    return Content("  ").join([drawn(Hint(*key)) for key in keys])


def fitting[K: Sequence[Any]](
    keys: Sequence[K], width: int, *, front: int = 0, back: int = 0
) -> list[K]:
    """Return *keys* cut to fit a key bar of *width* cells.

    Each key is a ``Hint``, or its first parts. The first *front* keys are
    the shared ones, and the last *back* keys are the way out. The cut takes
    the key of the least weight from the keys between them, and the last one
    of the same weight. When the shared keys and the way out still do not
    fit, the cut drops the shared keys from the last one, but keeps the key
    that lists the keys. Then it drops the way out from its first key, so
    the last key of the way out goes last. A key is never cut inside a
    word. A *width* of 0 means that the bar has no size yet, and nothing
    is cut.
    """
    kept = list(keys)

    def cells() -> int:
        return sum(len(Hint(*key).text) for key in kept) + 2 * (len(kept) - 1)

    def least() -> int:
        between = range(len(kept) - back - 1, front - 1, -1)
        if between:
            return min(between, key=lambda at: Hint(*kept[at]).weight)
        shared = [at for at in range(front) if Hint(*kept[at]).action != KEYS_ACTION]
        if shared:
            return shared[-1]
        return front if back > 1 else 0

    while width > 0 and cells() > width and len(kept) > 1:
        at = least()
        if at < front:
            front -= 1
        elif at >= len(kept) - back:
            back -= 1
        del kept[at]
    return kept


def shared_hints(
    keys: Mapping[Shared, str], actions: Mapping[Shared, str], *, page: bool = False
) -> list[Hint]:
    """Return each shared action that *keys* binds, for a key bar.

    With *page*, the key that opens says that it opens a web page.
    """
    bound = [action for action in SHARED if action in keys]
    return [
        Hint(key, PAGE_BAR if page and action is Shared.OPEN else does, actions[action])
        for action, (key, does) in zip(bound, shared_bar(keys), strict=True)
    ]


# What a key does that ends a window from the normal mode alone.
QUIT_NORMAL = "quit, in the normal mode"


def one_line_each(rows: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
    """Return *rows* with one row for each action, which names all of its keys.

    The keys stand one below the other when one line of the list is too short.
    """
    keys: dict[str, str] = {}
    for key, does in rows:
        before = keys.get(does)
        if before is None:
            keys[does] = key
        else:
            last = before.rpartition("\n")[2]
            fits = len(last) + 2 + len(key) <= KEY_CELLS
            keys[does] = f"{before}, {key}" if fits else f"{before}\n{key}"
    return [(key, does) for does, key in keys.items()]


def mode_part(modes: Modes) -> list[tuple[str, str] | str]:
    """Return the mode of the field for the status line, or nothing."""
    label = modes.label
    if not label:
        return []
    return [(label, "bold $warning" if modes.normal else "$text-muted"), "  "]


def side_part(place: Place) -> tuple[str, str]:
    """Return the side of *place* for the status line, in the color of that side."""
    color = "$primary" if place.host is None else "$secondary"
    return plain_line(side_words(place.host)), color


# The keys that pass the normal mode on to the bindings of the window.
# Each other key that is no command is dropped, so the normal mode
# never edits the field: no Backspace, Delete, ctrl+w, or paste.
PASSING = frozenset(
    {
        "up",
        "down",
        "pageup",
        "pagedown",
        "enter",
        "tab",
        "shift+tab",
        *(f"ctrl+{letter}" for letter in "cfgjklnopqrst"),
        "ctrl+underscore",
        "ctrl+slash",
    }
)

# The modifiers whose keys type no text. A terminal sends alt+j as Escape and
# j, so Textual gives that key the character j.
MODIFIERS = frozenset({"alt", "ctrl", "super", "hyper", "meta"})

# The keys with alt that a field binds to an edit.
ALT_EDITS = frozenset({"alt+backspace", "alt+delete"})


def passes(key: str) -> bool:
    """Return True for a key that the normal mode gives to the window."""
    function_key = key.startswith("f") and key[1:].isdigit()
    alt = key.startswith("alt+") and key not in ALT_EDITS
    return key in PASSING or alt or function_key


# The widget that a field adds the normal mode to, such as Input.
_FIELD: Any = object


class ModalField(_FIELD):
    """What the query and the question field add to the widget that holds the text.

    In the insert mode, and under the keymap ``standard``, the field
    types each key as its widget does. In the normal mode a key is a
    command: the field edits its text or runs its action, and types nothing. A key of
    ``PASSING``, such as an arrow or Enter, goes on to the bindings of
    the window, and the field drops every other key.

    The block that Textual draws is the cursor of the normal mode and of
    ``standard``. In the insert mode of ``vim`` the field draws none,
    because the cursor of the terminal shows there as a beam.

    The window reads and writes ``value``, the text, and
    ``cursor_position``, which counts its characters. ``beam_offset`` is the
    cell of the screen where the next character goes.

    A plain class, because Textual takes the CSS of a widget from the first
    of its bases that is a widget.
    """

    def _beam(self) -> bool:
        """Return True while the cursor of the field is a beam, not a block."""
        return isinstance(self.app, Framed) and self.app.modes.inserts

    def _normal(self) -> "Framed | None":
        """Return the window while it is in the normal mode, or None."""
        return in_normal_mode(self.app)

    async def _on_key(self, event: events.Key) -> None:
        if keeps_for_the_next(self.app, event):
            return
        app = self._normal()
        if app is not None:
            await app.read_normal(event, field=True)
        if event.key == "enter":
            # Enter goes on to the binding that sends. A widget of several
            # lines types it, unless this prevents it.
            event.prevent_default()

    def on_paste(self, event: events.Paste) -> None:
        # Textual calls the handler of the widget after this one, unless the
        # normal mode prevents it.
        if keeps_for_the_next(self.app, event):
            return
        event.stop()
        if self._normal() is not None:
            event.prevent_default()


class ModalInput(ModalField, Input):
    """A field of one line, such as the query of the picker.

    The field selects no text when it takes the focus. The next key
    after a list closes adds to the typed text and does not replace it.
    """

    def on_mount(self) -> None:
        """Keep the typed text apart from a selection at each focus."""
        self.select_on_focus = False

    def get_component_rich_style(
        self, *names: str, partial: bool = False, default: Style | None = None
    ) -> Style:
        """Return the style of a part of the field, and none for a block not drawn.

        The timer that blinks the block runs on. It also wakes the loop after
        a SIGCONT that another thread took, so the window comes back.
        """
        if names == ("input--cursor",) and self._beam():
            return Style.null()
        return super().get_component_rich_style(
            *names, partial=partial, default=default
        )

    @property
    def beam_offset(self) -> Offset:
        """Return the cell of the screen where the next character goes.

        ``cursor_screen_offset`` of Textual is one cell further at the end
        of the text, and gives a tab another width than the field draws.
        """
        left, top, _width, _height = self.content_region
        typed = Text(self.value[: self.cursor_position])
        typed.expand_tabs()
        return Offset(left + typed.cell_len - self.scroll_offset.x, top)


@dataclass(frozen=True)
class Edge:
    """A border between two panes, which a drag of the mouse moves.

    *cells* hold the border. *size* is the size that the drag changes, in
    cells, and *resize* sets it. A drag down or to the right adds to the
    size when *sign* is 1, and takes from it when *sign* is -1.
    """

    cells: tuple[Region, ...]
    across: bool
    sign: int
    size: int
    resize: Callable[[int], None]

    def at(self, event: events.MouseEvent) -> int:
        """Return where *event* is on the axis that the border moves on."""
        return int(event.x if self.across else event.y)


def left_of(region: Region) -> Region:
    """Return the first column of *region*."""
    return Region(region.x, region.y, min(1, region.width), region.height)


def right_of(region: Region) -> Region:
    """Return the last column of *region*."""
    return Region(region.right - 1, region.y, min(1, region.width), region.height)


def top_of(region: Region) -> Region:
    """Return the first row of *region*."""
    return Region(region.x, region.y, region.width, min(1, region.height))


def bottom_of(region: Region) -> Region:
    """Return the last row of *region*."""
    return Region(region.x, region.bottom - 1, region.width, min(1, region.height))


# The action that lists the keys, whose key stays in the narrowest key bar.
KEYS_ACTION = "keys"

# The key that sizes the panes. A click gives the second pane more room.
RESIZE = Hint("alt+arrows", "resize", "side(5)", -1)

# How long a notice that names a copy shows, in seconds.
COPIED_SECONDS = 2.0


class Framed[R](App[R]):
    """A window of the TUI: its keymap, its theme, its keys, and its settings.

    *tree* and *config* are where the settings came from. The window
    keeps its theme and writes an option against them.
    """

    # Textual binds ctrl+p to its command palette, which shadows the
    # fzf-style "previous result" key and adds nothing here.
    ENABLE_COMMAND_PALETTE = False

    # The values of a window that another window of the program follows.
    FOLLOWED: ClassVar[tuple[type, ...]] = (Switch, ToSearch)

    # The class that Textual styles a window behind a box by. Under an ANSI
    # theme it draws the text of the window dim, because a veil cannot mix a
    # color of the terminal.
    SUSPENDED_SCREEN_CLASS = "-screen-suspended"

    BINDINGS: ClassVar = [
        # Textual keeps its own theme switcher on the command palette,
        # which these windows turn off. Without a key here there is no
        # way to change theme while one runs.
        ("ctrl+t", "cycle_theme", "Theme"),
        ("f1", "keys", "Keys"),
        # A second key for the keys, because GNOME Terminal and the
        # terminal of VS Code keep F1. A terminal sends ctrl+/ as the
        # byte 0x1f, which Textual reads as ctrl+underscore, and the
        # keyboard protocol of kitty sends it as ctrl+slash.
        ("ctrl+underscore", "keys", "Keys"),
        ("ctrl+slash", "keys", "Keys"),
        ("f2", "settings", "Settings"),
        ("ctrl+r", "places", "Open a tree"),
        # Priority, so the key copies in every mode and from every pane.
        # A terminal sends ctrl+y as one byte, which a field leaves alone.
        Binding("ctrl+y", "copy_place", "Copy the place", priority=True),
        # Priority, so they scroll the preview from the field too.
        Binding("alt+j", "preview(1)", "Preview down", priority=True),
        Binding("alt+k", "preview(-1)", "Preview up", priority=True),
        # alt and an arrow, because the field moves by word with ctrl and
        # an arrow. Priority, so they work in every pane.
        Binding("alt+left", "side(-5)", "Narrower", priority=True),
        Binding("alt+right", "side(5)", "Wider", priority=True),
        Binding("alt+up", "list(-3)", "Shorter list", priority=True),
        Binding("alt+down", "list(3)", "Taller list", priority=True),
    ]

    # The keys of the window under every keymap, the keys of standard
    # alone, and the keys of the normal mode of vim, for F1.
    KEY_HELP: ClassVar[Help] = {}
    STANDARD_HELP: ClassVar[Help] = {}
    VIM_HELP: ClassVar[Help] = {}
    # The heading of each shared action in that list.
    SHARED_HELP: ClassVar[Mapping[Shared, HelpGroup]] = {}

    # What a click on each shared key of the bar runs.
    SHARED_ACTIONS: ClassVar[Mapping[Shared, str]] = {}

    # The field of the window, whether it holds one line, and the pane of
    # its preview.
    FIELD: ClassVar[str] = ""
    SINGLE: ClassVar[bool] = True
    PREVIEW: ClassVar[str] = ""

    # The second pane, beside the first one or below it, and its share of
    # the window in percent, with the bounds of each share.
    SECOND: ClassVar[str] = ""
    SIDE_PERCENT: ClassVar[int] = 50
    SIDE_BOUNDS: ClassVar[tuple[int, int]] = (20, 70)
    STACK_PERCENT: ClassVar[int] = 50
    STACK_BOUNDS: ClassVar[tuple[int, int]] = (20, 80)

    def __init__(
        self,
        settings: Settings,
        tree: Path,
        *,
        theme: str = "",
        config: str | Path | None = None,
        environ: Mapping[str, str] | None = None,
        run: Run = programs.run,
        leave: Callable[[], AbstractContextManager[Any]] | None = None,
        open_default: Start = start,
        places: Places | None = None,
        carried: Carried = NOTHING,
    ) -> None:
        """Frame a window for *settings*.

        *run*, *leave*, and *open_default* are how the window opens a
        source: it runs an editor, gives the terminal away, and starts
        a program that opens a document apart. *places* is what the
        program has open, and without it the window shows one place
        alone. *carried* is what the window before this one gives it.
        """
        super().__init__()
        name_alt_enter()
        register_themes(self)
        # The options that F2 changed, in this window or in one before it.
        self._options = dict(carried.options)
        settings = replace(settings, **cast(dict[str, Any], self._options))
        self._settings = settings
        # The settings that hold the keymap options, which F2 changes.
        self._keymaps = settings
        self.modes = Modes(keymap_of(settings, "tui"), single=self.SINGLE)
        self.modes.normal = carried.normal and self.modes.vim
        self.kind_style = settings.tui_kind_style
        # The two options of the start. The window reads them as it
        # starts, and F2 writes them for the next start.
        self.start_preview = settings.tui_preview
        self.start_group = settings.tui_group
        self._tree = tree
        self._config = config
        self._environ = environ
        self._run = run
        # How the window gives the terminal to an editor, and takes it back.
        self._leave = leave or self.suspend
        # How a document with no lines, such as a deck, opens in its program.
        self._open_default = open_default
        # The sources whose Open still reads, so a second Open of one waits.
        self._opening: set[Chunk] = set()
        # Take the theme at mount, not here. The app has no screen yet,
        # and a name nobody registered must reach the user.
        self._wanted_theme = carried.theme or theme
        self._themes = ThemeKeeper(self, tree, named=config, environ=environ)
        # Why the theme could not be kept, for the caller to show after
        # the window has left the screen.
        self.theme_failure = ""
        # The chunk the preview shows, and the line and the character where its
        # view starts. None is a view that no person moved.
        self._previewed: Any = None
        self._preview_start: tuple[int, int] | None = None
        self.long_lines = LongLines()
        # Whether the marked result or source opens as a web page.
        self.opens_page = False
        self.places = places
        self.carried = carried
        # Whether the terminal is wide enough for the panes side by side,
        # and the rows of the terminal.
        self._wide = False
        self._height = 0
        # The share of the second pane beside the first one, and below it.
        self.side_percent: float = carried.side_percent or self.SIDE_PERCENT
        self.stack_percent: float = carried.stack_percent or self.STACK_PERCENT
        # The border that a drag moves now, and where the drag began.
        self._edge: Edge | None = None
        self._grabbed = 0
        # The hint that the mouse is over, and the one that a button is down on.
        self._hovered: Found | None = None
        self._pressed: Found | None = None
        # True for a window that a switch of the place started.
        self.arrived = carried != NOTHING
        # The place that the window shows.
        self.place = Place(str(tree)) if places is None else places.place
        # The place that opens behind the window, and the number of the
        # choice. A place that opened for an older choice is not wanted.
        self.opening: Place | None = None
        self._choice = 0
        # Whether SIGTERM or the end of the terminal came while the window ran.
        self._terminated = False

    def get_css_variables(self) -> dict[str, str]:
        """Return the variables of the theme, with those of the line numbers."""
        # Textual keeps the mapping that it returns here as ``theme_variables``.
        variables = super().get_css_variables()
        variables.update(number_colors(variables))
        return variables

    # ------------------------------------------------------------------
    # The end on SIGTERM
    # ------------------------------------------------------------------

    def run(self, **options: Any) -> R | None:
        """Run the window. On SIGTERM, quit it, then leave as an interrupt does.

        Do so as the terminal closes too. The chat stops its model as it quits.
        """
        with terminated_as_interrupt(self._quit_on_signal), hangup_terminates():
            ended = super().run(**options)
        if isinstance(self._driver, EarlyKeys):
            self._driver.hand_over()
        if self._terminated:
            raise KeyboardInterrupt
        return ended

    def _quit_on_signal(self, signum: int, frame: object) -> None:
        """Quit on the event loop, so Textual gives the terminal back.

        An exception raised here can end the loop inside Textual, before its
        driver stops. A second SIGTERM raises one, for a window that hangs.
        So does a signal that comes while no loop runs.
        """
        signal.signal(signal.SIGTERM, exit_on_signal)
        self._terminated = True
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            exit_on_signal(signum, frame)
        else:
            loop.call_soon_threadsafe(self.exit)

    @property
    def field(self) -> ModalField:
        """Return the field of the window."""
        field = self.query_one(self.FIELD)
        assert isinstance(field, ModalField)
        return field

    # ------------------------------------------------------------------
    # The cursor of the terminal
    # ------------------------------------------------------------------

    def get_driver_class(self) -> type[Driver]:
        """Return the driver of the platform, which shows the beam of the window."""
        return with_beam(hearing(super().get_driver_class()), self.shows_beam)

    @on(events.Mount)
    def take_early_keys(self) -> None:
        """Take the keys that came before the window had its field.

        Textual calls this after ``on_mount()`` of the picker or the chat,
        which writes the text of the field and gives it the focus.
        """
        if isinstance(self._driver, EarlyKeys):
            self.call_after_refresh(self._driver.give_early_keys)

    @on(NextKeys)
    def take_next_keys(self, message: NextKeys) -> None:
        """Send *message* to the field and back, then take the next early keys."""
        field = self.focused
        if field is not None and not message.returned:
            field.post_message(NextKeys(returned=True))
        elif isinstance(self._driver, EarlyKeys):
            self._driver.give_early_keys()

    def shows_beam(self) -> bool:
        """Return True when the cursor of the terminal shows as a beam.

        It shows in the field, in the insert mode of ``vim``. A field with
        no focus, behind a screen, or under a notice gets none.
        """
        field = self.focused
        if not self.modes.inserts or not isinstance(field, ModalField):
            return False
        try:
            return self.get_widget_at(*field.beam_offset)[0] is field
        except NoWidget:
            return False

    @property
    def cursor_position(self) -> Offset:
        """Return where the cursor of the terminal stands after a frame.

        Textual reads it at each frame. It writes it only as the text or the
        focus changes, before the field scrolls or moves. So find the place
        of the beam again at each read.
        """
        field = self.focused
        if isinstance(field, ModalField) and self.shows_beam():
            return field.beam_offset
        return self._cursor_position

    @cursor_position.setter
    def cursor_position(self, position: Offset) -> None:
        self._cursor_position = position

    # ------------------------------------------------------------------
    # Another place
    # ------------------------------------------------------------------

    def action_places(self) -> None:
        """Show the trees of this machine and the server, to open one."""
        if self.places is None:
            return
        self.modes.pending = ""
        found = self.places.rows()
        no_server = "" if self.places.servers else NO_SERVER
        self.push_screen(
            PlacesScreen(
                found,
                notes=self.places.notes,
                opened=self.go,
                other=self.go_across,
                last="\n".join(filter(None, (self.places.unread, no_server))),
                vim=self.modes.vim,
            )
        )

    def go_across(self) -> bool:
        """Go to the other side. Return False when there is none, and say so."""
        assert self.places is not None
        other = self.places.other
        if other is None:
            self.notify(self.places.no_other, severity="warning", markup=False)
            return False
        return self.go(other)

    def go(self, place: Place) -> bool:
        """Open *place* behind the window, which then ends to show it.

        Return False when the window refuses, and say why. The window
        stays in full use until the place is open. A newer choice takes
        the place of an older one, and the place that shows now ends the
        wait.
        """
        why = self.stays()
        if not why and place.host is None:
            try:
                folder_at(place.key)
            except NoFolder as exc:
                why = str(exc)
        if why:
            self.notify(why, severity="warning", markup=False)
            return False
        self.settle()
        if place != self.place:
            self.before_going(lambda: self._start_going(place))
        return True

    def _start_going(self, place: Place) -> None:
        """Open *place* on a thread, and say so in the status line."""
        self.settle()
        self.opening = place
        self.show_status()
        self.run_worker(self._go(place, self._choice), group="places")

    async def _go(self, place: Place, choice: int) -> None:
        """Wait until *place* is open, then end the window for it."""
        assert self.places is not None
        loop = asyncio.get_running_loop()
        try:
            opened = await in_thread(
                loop, self._open_place, place, choice, name="ish-open-place"
            )
        except Exception as exc:
            if choice == self._choice:
                self.settle()
                self.notify(
                    why_not(place, exc), severity="error", markup=False, timeout=15
                )
            return
        if opened is None:
            return
        if choice != self._choice:
            await in_thread(loop, self.places.drop, opened, name="ish-open-place")
            return
        self.places.keep(self.kept())
        # Each window that has places names Switch in the type of its value.
        switch: Any = Switch(opened, self.carry(opened), self.readers())
        self.exit(switch)

    def _open_place(self, place: Place, choice: int) -> Opened | None:
        """Open *place*, on a thread. Close it again when nobody wants it any more.

        The window can end during the wait. Its loop then takes no
        result, so the thread itself closes the place.
        """
        assert self.places is not None
        opened = self.places.open(place)
        if choice == self._choice:
            return opened
        self.places.drop(opened)
        return None

    def settle(self) -> bool:
        """Stop the wait for another place. Return False when there is none."""
        self._choice += 1
        waited = self.opening is not None
        self.opening = None
        if waited:
            self.show_status()
        return waited

    def opening_words(self) -> str:
        """Return what the status line says of the place that opens, or empty."""
        return "" if self.opening is None else f"{self.opening.opening} · esc stops"

    def show_side(self) -> None:
        """Draw the box that has the focus in the color of the side."""
        for box in (".field", "#main"):
            self.query_one(box).set_class(self.place.host is not None, "server")

    def stays(self) -> str:
        """Return why the window cannot leave its place now, or empty."""
        return ""

    def before_going(self, go: Callable[[], None]) -> None:
        """Run *go*, once the person agrees to what the window then loses."""
        go()

    def kept(self) -> Kept:
        """Return what the program keeps for this place while another one shows.

        A window with no chat keeps the chat that ran here before.
        """
        return Kept() if self.places is None else self.places.kept

    def carry(self, opened: Opened) -> Carried:
        """Return what the next window gets from this one. *opened* is its place."""
        return self.state()

    def state(self) -> Carried:
        """Return what a window of the same kind needs to look as this one does."""
        return Carried(
            text=self.field.value,
            theme=self.theme,
            normal=self.modes.normal,
            side_percent=self.side_percent,
            stack_percent=self.stack_percent,
            options=tuple(self._options.items()),
        )

    def readers(self) -> tuple[Joinable, ...]:
        """Return the workers that can still read the session once the window ends."""
        return ()

    # ------------------------------------------------------------------
    # The size of the panes
    # ------------------------------------------------------------------

    def shares_rows(self) -> bool:
        """Return True when the second pane takes a share of the rows."""
        return not self._wide

    def lay_panes(self) -> None:
        """Give the second pane its share of the window."""
        pane = self.query_one(self.SECOND)
        pane.styles.width = f"{self.side_percent}%" if self._wide else None
        pane.styles.height = f"{self.stack_percent}%" if self.shares_rows() else None

    def share(self, percent: float) -> None:
        """Give the second pane *percent* of the window, within its bounds.

        The share beside the first pane and the share below it are apart, so
        a resize of the terminal goes back to the size the person chose.
        """
        low, high = self.SIDE_BOUNDS if self._wide else self.STACK_BOUNDS
        percent = max(low, min(high, percent))
        if self._wide:
            self.side_percent = percent
        else:
            self.stack_percent = percent
        self.lay_panes()

    def share_cells(self, cells: int) -> None:
        """Give the second pane *cells* columns, or rows when it stands below.

        The quarter of a cell more keeps the size whole. Textual drops the
        part of a cell that a percentage gives.
        """
        main = self.query_one("#main").size
        whole = max(1, main.width if self._wide else main.height)
        self.share(100 * (cells + 0.25) / whole)

    def action_side(self, change: int) -> None:
        """Give the second pane *change* percent more of the window, or less."""
        self.share((self.side_percent if self._wide else self.stack_percent) + change)

    def action_list(self, change: int) -> None:
        """Give the list *change* more rows, or fewer."""
        ...

    def edges(self) -> list[Edge]:
        """Return each border between two panes that a drag moves."""
        return []

    async def on_event(self, event: events.Event) -> None:
        """Keep a click on a hint and the drag of a border from the widgets.

        The screen starts a selection of text when a button goes down, and
        gives the focus to the pane under it. A click on a hint and a drag of
        a border do neither, so their events end here. A key that prints
        gives the focus to the field first, so the field types it.
        """
        if isinstance(event, events.MouseEvent) and not event.is_forwarded:
            held = self._presses(event)
            if self._drags(event) or held:
                return
        if not event.is_forwarded and keeps_for_the_next(self, event):
            return
        if isinstance(event, events.Key) and not event.is_forwarded:
            if self._types(event):
                # ``focus()`` waits for the next message, after this key.
                self.screen.set_focus(self.field)
        await super().on_event(event)

    def _types(self, event: events.Key) -> bool:
        """Return True for a key that a list or the replies give to the field."""
        at = None if isinstance(self.screen, ModalScreen) else self.focused
        return (
            isinstance(at, NormalKeys)
            and not self.modes.normal
            and event.is_printable
            and MODIFIERS.isdisjoint(event.key.split("+"))
            and event.key not in at.keeps
        )

    def _presses(self, event: events.MouseEvent) -> bool:
        """Run the hint that *event* clicks. Return True when a hint takes the event.

        The press of a button takes the hint, and its release over the same
        hint runs it. A border that holds a hint still drags, and a drag that
        leaves the hint runs nothing.
        """
        found = hint_at(self.screen, *event.screen_offset)
        if isinstance(event, events.MouseMove):
            self._hover(found)
        pressed = self._pressed
        if isinstance(event, events.MouseDown):
            self._pressed = found if event.button == 1 else None
            return self._pressed is not None
        if pressed is None:
            return False
        if isinstance(event, events.MouseUp):
            self._pressed = None
            if found == pressed:
                self.run_hint(found.action)
        elif found != pressed:
            self._pressed = None
        return True

    def _hover(self, found: Found | None) -> None:
        """Draw the hint under the mouse as such, and the one before it as before."""
        if found == self._hovered:
            return
        for hint, lit in ((self._hovered, False), (found, True)):
            if hint is not None:
                hint.light(lit)
        self._hovered = found

    def run_hint(self, action: str) -> None:
        """Run *action* of the screen over the window, or of the window with none."""
        over = self.screen
        owner = over if isinstance(over, ModalScreen) else self
        owner.call_later(self.run_action, action, owner)

    def _drags(self, event: events.MouseEvent) -> bool:
        """Move the border that *event* drags. Return False when it drags none."""
        if isinstance(event, events.MouseDown):
            self._edge = None
            if event.button == 1 and not isinstance(self.screen, ModalScreen):
                for edge in self.edges():
                    if any(part.contains(event.x, event.y) for part in edge.cells):
                        self._edge, self._grabbed = edge, edge.at(event)
                        break
            return self._edge is not None
        edge = self._edge
        if edge is None:
            return False
        if isinstance(event, events.MouseMove) and event.button:
            edge.resize(edge.size + edge.sign * (edge.at(event) - self._grabbed))
        else:
            # The button is up, or it went up outside the terminal.
            self._edge = None
        return True

    # ------------------------------------------------------------------
    # A source in its program
    # ------------------------------------------------------------------

    def start_opening(
        self, chunk: Chunk, where: Callable[[], Opening], worker: DaemonWorker
    ) -> None:
        """Open the source of *chunk*, as ``editor.launch`` says, at its line.

        *where* reads where the source opens, and runs on the thread of
        *worker*, because a source of a server reads from the server. An
        Open of a source whose Open still reads does nothing.
        """
        if chunk in self._opening:
            return
        self._opening.add(chunk)
        self.notify(OPENING, markup=False)
        self.run_worker(self._open_source(chunk, where, worker), group="open")

    async def _open_source(
        self, chunk: Chunk, where: Callable[[], Opening], worker: DaemonWorker
    ) -> None:
        """Open the source of *chunk*, and allow its next Open when this one ends."""
        try:
            await self._open_found(where, worker)
        finally:
            self._opening.discard(chunk)

    async def _watch_start(self, started: Started) -> None:
        """Say which program started, or why it failed, off the loop of the window."""
        reason = await in_thread(
            asyncio.get_running_loop(), started.failure, name="ish-open-wait"
        )
        if reason:
            self.notify(reason, severity="error", markup=False, timeout=15)
        else:
            self.notify(started.said, markup=False)

    async def _open_found(
        self, where: Callable[[], Opening], worker: DaemonWorker
    ) -> None:
        """Ask *where* on *worker*, then open its source on the loop."""
        loop = asyncio.get_running_loop()
        try:
            found = await worker.submit(loop, where)
        except Exception as exc:
            self.notify(
                f"Cannot open the source: {exc}", severity="error", markup=False
            )
            return
        if found.note:
            self.notify(found.note, markup=False)
        plan = launch(
            found,
            editor=self._settings.editor,
            terminal=True,
            environ=self._environ,
        )
        target = plan.target
        if target is None:
            # The message holds the address of a page that no browser here opens.
            self.notify(plan.refusal, severity="warning", markup=False, timeout=15)
            return
        if not (plan.foreground and plan.words):
            try:
                started = self._open_default(plan.words, target)
            except EditorError as exc:
                self.notify(str(exc), severity="error", markup=False)
                return
            if started is not None:
                self.run_worker(self._watch_start(started), group="open-watch")
            return
        failure: OSError | None = None
        try:
            with self._leave():
                # A failed start stays inside the block. An exception that
                # leaves it keeps the terminal out of application mode.
                try:
                    self._run(plan.words, check=False)
                except OSError as exc:
                    failure = exc
                discard_typed_keys()
        except SuspendNotSupported:
            self.notify("This terminal cannot be given to an editor.", severity="error")
        if failure is not None:
            self.notify(
                f"Cannot start {plan.words[0]}: {failure}",
                severity="error",
                markup=False,
            )

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool:
        """Run no action of the window while a screen of F1 or F2 is over it, but end.

        A priority binding of the window, such as ctrl+j, acts on the
        window behind the screen, which the person does not see. The
        screen gets the key instead. ctrl+c and ctrl+q of the screen end
        the window, as they do without it.
        """
        return action in ENDS or not isinstance(self.screen, ModalScreen)

    def action_interrupt(self) -> None:
        """End the window, as ctrl+c over a screen of F1 or F2 asks."""
        self.exit()

    def action_cancel(self) -> None:
        """End the window with no result, as Esc of the normal mode asks.

        The picker ends, as fzf ends on Esc. The chat gives the action a
        meaning of its own, because Esc must not end a chat.
        """
        self.exit()

    def view_start(self, shown: object) -> tuple[int, int] | None:
        """Return the line and the character where the preview of *shown* starts.

        Return None for another chunk, whose view no person moved yet.
        """
        if shown != self._previewed:
            self._previewed = shown
            self._preview_start = None
        return self._preview_start

    def action_preview(self, direction: int) -> None:
        """Move the view of the preview half its rows of text down, or up."""
        pane = self.query_one(self.PREVIEW, SourcePane)
        shown = pane.content
        if not isinstance(shown, Source):
            return
        step = direction * max(1, pane.text_rows // 2)
        self._view_from(pane, shown.stepped(step, pane.size.width))

    def on_source_pane_wheel(self, event: SourcePane.Wheel) -> None:
        """Move the view of the preview as the wheel turns, and stop at its end.

        The view stops when its last row shows above the credit. A view that
        the keys moved further down stays there.
        """
        pane = self.query_one(self.PREVIEW, SourcePane)
        shown = pane.content
        if not isinstance(shown, Source):
            return
        self._view_from(pane, shown.turned(event.rows, pane.text_rows, pane.size.width))

    def _view_from(self, pane: SourcePane, shown: Source) -> None:
        """Show *shown* in *pane*, and keep how far down its view starts."""
        self._preview_start = shown.start
        pane.open(shown, moved=True)

    def take_theme(self) -> None:
        """Draw in the theme the settings name, and remember it.

        Keep the default for an empty name. Report a name no theme
        answers to, because a window that silently ignores a setting
        looks broken.
        """
        name = self._wanted_theme
        if name and name not in self.available_themes:
            self.notify(
                f"There is no theme named {name}", severity="warning", markup=False
            )
        elif name:
            self.theme = name
        self._themes.start()

    def exit(
        self,
        result: R | None = None,
        return_code: int = 0,
        message: Any | None = None,
    ) -> None:
        """Keep the theme the person chose, then end the window.

        ``theme_failure`` then holds why the theme could not be kept. The text
        that the person types from now on goes to a window that follows.
        """
        if isinstance(result, self.FOLLOWED) and isinstance(self._driver, EarlyKeys):
            self._driver.ends_for_another()
        self.theme_failure = self._themes.keep()
        # A place that still opens is not wanted any more.
        self._choice += 1
        super().exit(result, return_code, message)

    def action_cycle_theme(self) -> None:
        """Draw in the next registered theme, and name it.

        The window keeps the theme as it ends, so the next picker and
        chat start in it. The preview reads its colors as it is built,
        so build it again.
        """
        self._themes.step()
        self.redraw_preview()

    def setter(self, name: str) -> str | None:
        """Return the source that sets option *name* over the file of the user."""
        return set_above_the_user(
            name, start=self._tree, named=self._config, environ=self._environ
        )

    def choices(self) -> list[Choice]:
        """Return the options that F2 changes, each with its value now."""
        from ish.interfaces.tui.keymap import KEYMAPS
        from ish.interfaces.tui.rows import KIND_STYLES

        rows = [
            ("tui_theme", "Theme", tuple(sorted(self.available_themes)), self.theme),
            ("keymap", "Keymap", KEYMAPS, self._keymaps.keymap),
            (
                "tui_keymap",
                "Terminal keymap",
                ("", *KEYMAPS),
                self._keymaps.tui_keymap,
            ),
            ("tui_kind_style", "Kind column", KIND_STYLES, self.kind_style),
            ("tui_preview", "Preview at start", (True, False), self.start_preview),
            ("tui_group", "Group at start", GROUPS, self.start_group),
        ]
        return [
            Choice(name, title, values, value, self.setter(name))
            for name, title, values, value in rows
        ]

    def write_option(self, name: str, value: object) -> str:
        """Write *value* of option *name* to the file of the user, and take it.

        Return why it was not written, or nothing. Import the writer
        here. It loads tomlkit, which a window must not pay for at the
        start.
        """
        from ish import config_file
        from ish.settings import ConfigError, user_config_path

        try:
            config_file.write(user_config_path(), name, value)
        except (ConfigError, OSError) as exc:
            return f"Cannot write {name}: {exc}"
        self.take_option(name, value)
        return ""

    def take_option(self, name: str, value: Any) -> None:
        """Use *value* of option *name* now, as far as it acts while the window runs.

        The next window of the program takes it too. The theme goes along alone.
        """
        if name != THEME_OPTION:
            self._options[name] = value
        if name == THEME_OPTION:
            self.theme = value
            # The file holds it now, so the end of the window writes nothing.
            self._themes.first = value
            self.redraw_preview()
        elif name in ("keymap", "tui_keymap"):
            self._keymaps = replace(self._keymaps, **{name: value})
            self.modes.use(keymap_of(self._keymaps, "tui"))
            self.show_mode()
        elif name == "tui_kind_style":
            self.kind_style = value
            self.redraw_list()
        elif name == "tui_preview":
            self.start_preview = value
        else:
            self.start_group = value

    def action_settings(self) -> None:
        """Show the options of the TUI, to change one."""
        from ish.settings import user_config_path

        path = user_config_path()
        try:
            where = f"~/{path.relative_to(Path.home())}"
        except ValueError:
            where = str(path)
        self.modes.pending = ""
        self.push_screen(SettingsScreen(self.choices(), self.write_option, where))

    def action_keys(self) -> None:
        """Show each key of the window under its keymap."""
        self.modes.pending = ""
        self.push_screen(KeysScreen(self.key_help(), normal=self.modes.normal))

    async def read_normal(self, event: events.Key, *, field: bool) -> None:
        """Run a key of the normal mode, and keep it from the widget.

        A key of ``editing`` acts on the text of the field. The *field*
        drops each other key except those of ``PASSING``, so no key types
        a character. Another widget gets each key that is no command, such
        as Space of a filter.
        """
        line = self.field
        step = self.modes.press(
            event.key, event.character, line.value, line.cursor_position, typing=field
        )
        action = step.action
        if action is None and not self.modes.pending:
            if not field or passes(event.key):
                return
        event.stop()
        event.prevent_default()
        line.value = step.text
        if field or action == "insert":
            line.cursor_position = step.cursor
        if action is not None:
            await self.run_action(action)

    def write_field(self, text: str) -> None:
        """Put *text* in the field, with the cursor at its end.

        ``u`` then starts from this text.
        """
        line = self.field
        line.value = text
        line.cursor_position = len(text)
        self.modes.filled(line.value, line.cursor_position)

    def on_mouse_down(self, event: events.MouseDown) -> None:
        """Drop the pending key, because a click ends the chord."""
        self.modes.pending = ""

    def on_app_blur(self, event: events.AppBlur) -> None:
        """Drop the pending key as the terminal loses the focus."""
        self.modes.pending = ""

    def action_insert(self) -> None:
        """Go back to the field, in the insert mode, from any widget."""
        self.modes.normal = False
        self.field.focus()
        self.show_mode()

    def action_normal(self) -> None:
        """Go to the normal mode of Vim, in the field, from any widget.

        The field takes the focus from a list or the filters. Esc there
        also cancels the first key of a chord, as Esc in the field does.
        """
        line = self.field
        if self.modes.normal:
            self.modes.pending = ""
        else:
            step = self.modes.leave(line.value, line.cursor_position)
            line.value, line.cursor_position = step.text, step.cursor
        line.focus()
        self.show_mode()

    def on_descendant_focus(self, event: events.DescendantFocus) -> None:
        """Quiet the box of the field while a list or the replies have the focus."""
        if not isinstance(self.screen, ModalScreen):
            away = self.away_from_the_field()
            self.query_one(".field").set_class(away, "quiet")

    def follow_focus(self) -> None:
        """Call ``focus_moved()`` each time the focus of the window moves."""
        self.watch(self.screen, "focused", self.focus_moved, init=False)

    def focus_moved(self, before: Widget | None, now: Widget | None) -> None:
        """Start the normal mode of vim when the field gives the focus away.

        Vim leaves the insert mode when the person leaves the text. A
        list or the replies take no text, so Tab or a click there starts
        the normal mode, and each letter is a command. Textual calls this
        as the focus moves, so the next key already finds the new mode.
        """
        if self.modes.vim and isinstance(before, ModalField):
            self.modes.pending = ""
            self._left_the_field()

    def _left_the_field(self) -> None:
        """Start the normal mode when a widget of the window took the focus.

        Keep the insert mode when the field has the focus again. Keep it too
        while the whole terminal has no focus, as Vim does. Textual gives
        the focus back to the field when the person comes back.
        """
        if self.modes.normal or isinstance(self.screen, ModalScreen):
            return
        if not self.app_focus:
            return
        if not self.away_from_the_field():
            return
        self.modes.pause(self.field.value)
        self.show_mode()

    def away_from_the_field(self) -> bool:
        """Return True when a widget other than the field has the focus."""
        return self.focused is not self.field

    def show_mode(self) -> None:
        """Show the mode in the prompt, the cursor, the status line, and the key bar."""
        self.query_one("#prompt", Static).update(self.modes.glyph)
        field = self.field
        # A field can keep the lines that it drew in the other mode.
        field.notify_style_update()
        field.refresh()
        self.show_status()
        self.show_keys()

    def notify(
        self,
        message: str,
        *,
        title: str = "",
        severity: SeverityLevel = "information",
        timeout: float | None = None,
        markup: bool = True,
    ) -> None:
        """Show *message* in a notice, without control characters.

        A notice of a widget or of a screen comes here too. It can hold
        the name of a chat, a path, or the reply of a server.
        """
        super().notify(
            plain(message),
            title=plain_line(title),
            severity=severity,
            timeout=timeout,
            markup=markup,
        )

    def copy(self, text: str, what: str) -> None:
        """Copy *text* to the clipboard of the terminal, and say what it was."""
        self.copy_to_clipboard(text)
        self.notify(copied(what), markup=False, timeout=COPIED_SECONDS)

    def mark_page(self, page: str) -> None:
        """Let the key bar say what the open of the marked source does.

        *page* is the web page that is its original, "" for none.
        """
        if bool(page) != self.opens_page:
            self.opens_page = bool(page)
            self.show_keys()

    def key_bar(self, keys: Sequence[Hint], *, front: int = 0, back: int = 0) -> None:
        """Write *keys* in the key bar, cut to the width of the window.

        The first *front* keys and the last *back* keys stay, as
        ``fitting()`` says. The bar has a cell of padding on each side.
        """
        try:
            bar = self.query_one("#keys", HintLine)
        except NoMatches:
            return
        bar.show(key_bar(fitting(keys, self.size.width - 2, front=front, back=back)))

    def show_status(self) -> None:
        """Write the status line."""
        ...

    def show_keys(self) -> None:
        """Write the key bar."""
        ...

    def action_copy_place(self) -> None:
        """Copy the place of the result, as ``path:line``."""
        ...

    def shared_keys(self, *, normal: bool) -> dict[Shared, str]:
        """Return the key of each shared action the window answers.

        *normal* says that the window is in the normal mode of vim. The
        texts give a key bar the keys of that mode.
        """
        return {}

    def help_keys(self) -> dict[Shared, str]:
        """Return each shared action with every key it has under the keymap."""
        insert = self.shared_keys(normal=False)
        if not self.modes.vim:
            return insert
        normal = self.shared_keys(normal=True)
        return {
            action: ", ".join(
                dict.fromkeys([*key.split(", "), *normal[action].split(", ")])
            )
            if action in normal
            else key
            for action, key in insert.items()
        }

    def key_help(self) -> dict[HelpGroup, list[tuple[str, str]]]:
        """Return each key of the window under its keymap, and what it does, for F1.

        The keys stand under the headings of ``HelpGroup``, in their order. The
        shared keys come first under each. An action with several keys has one
        line, which names them all.
        """
        keys = self.help_keys()
        shared: Help = {
            group: shared_help(
                {a: key for a, key in keys.items() if self.SHARED_HELP[a] is group}
            )
            for group in HelpGroup
        }
        parts = [shared, self.KEY_HELP, SHARED_KEYS]
        parts += [self.VIM_HELP, VIM_KEYS] if self.modes.vim else [self.STANDARD_HELP]
        grouped = {
            group: one_line_each(row for part in parts for row in part.get(group, ()))
            for group in HelpGroup
        }
        return {group: rows for group, rows in grouped.items() if rows}

    def redraw_preview(self) -> None:
        """Draw the preview again, in the colors of the theme."""
        ...

    def redraw_list(self) -> None:
        """Draw the list again, in the kind style."""
        ...


# How the picker lists the results at the start.
GROUPS = ("auto", "grouped", "flat")


def show_source(
    app: App,
    pane: SourcePane,
    *,
    title: str,
    subtitle: str,
    text: str,
    lexer: str,
    first: int,
    marked: range = range(0),
    lit: Collection[int] = (),
    start: tuple[int, int] | None = None,
    wrap: bool = False,
    credits: Sequence[str] = (),
) -> None:
    """Show *text* in *pane*, from line *first*, with the lines of *marked* marked.

    The number of each marked line is bold, and in the accent color when
    *lit* holds the line too.

    The border of the pane names the source. The picker and the chat
    show a source this way, in the colors of the theme. *start* is the line and
    the character where the view starts. With None, it starts where the first
    marked line shows. With *wrap*, a long line wraps beside its number.
    The line of *credits*, which the text asks for, stays dim at the end of
    the pane.
    """
    pane.border_title = Content(plain_line(title))
    pane.border_subtitle = Content(plain_line(subtitle)) if subtitle else None
    top, into = start or (0, 0)
    pane.open(
        Source(
            plain(text),
            lexer,
            syntax_theme(app),
            first,
            marked,
            top=top,
            into=into,
            lit=lit,
            credit=" ".join(credits),
            wrap=wrap,
        ),
        moved=start is not None,
    )


# The keys both windows share, under each keymap.
SHARED_KEYS: Help = {
    HelpGroup.PREVIEW: (
        ("alt+j, alt+k, wheel", "move the view of the preview"),
        ("drag, ctrl+c", "select text in the preview, and copy it"),
    ),
    HelpGroup.VIEW: (
        ("click a key", "run it, in the key bar or on a border"),
        ("drag a border", "resize the panes on each side of it"),
        ("ctrl+t", "the next theme"),
        ("ctrl+r", "open another tree, or read the server"),
        ("f2", "settings"),
    ),
}
VIM_KEYS: Help = {
    HelpGroup.NORMAL: (
        ("esc", "the normal mode, from the field"),
        ("i a /", "back to the field, at the cursor or after it"),
        ("I A", "back to the field, at an end of the line"),
        ("h l 0 ^ $", "move by character, or to an end of the line"),
        ("w b e ge, W B E gE", "move by word, or by word between blanks"),
        ("f F t T, ; ,", "to a character of the line, and to the next"),
        ("d c y", "delete, change, or yank up to a motion"),
        ("iw aw iW aW", "after d, c, or y: the word at the cursor"),
        ("i( i[ i{ i<, ib iB", "after d, c, or y: the text in brackets"),
        ("i\" i' i`", "after d, c, or y: the text in quotes"),
        ('a( a"', "the same, with the brackets or the quotes"),
        ("dd cc S Y", "delete, change, or yank the line"),
        ("D C, x X s", "delete or change the rest, or a character"),
        ("r ~", "write over a character, or swap its case"),
        ("p P", "put the text of the last d, c, or y"),
        (". u", "repeat the last change, or undo it"),
        ("3w 2dd d2w 3.", "a count does it that many times"),
        ("q", QUIT_NORMAL),
    ),
}

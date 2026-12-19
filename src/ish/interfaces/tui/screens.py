"""The two screens over a window of the TUI: its keys, and its settings.

F1, and ``?`` in the normal mode of Vim, show each key of the window.
F2 shows the options of the TUI. A change writes one option to the
config file of the user. When a source above that file sets the option,
the screen names the source and writes nothing, because the next start
would not read the value.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import ClassVar

from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.content import Content
from textual.screen import ModalScreen
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

SCREEN_CSS = """
{name} {{
    align: center middle;
    background: $background 60%;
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

# The cells of the title of an option, so the values start in one column.
TITLE_CELLS = 18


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


class OverScreen(ModalScreen[None]):
    """A screen over a window, where ctrl+c and ctrl+q end the window too.

    A modal screen of Textual hides the bindings of the window, so the
    screen binds both keys itself. Priority, so they run before the
    screen takes the key for itself.
    """

    BINDINGS: ClassVar = [
        Binding("ctrl+c", "app.interrupt", "Quit", show=False, priority=True),
        Binding("ctrl+q", "app.quit", "Quit", show=False, priority=True),
    ]


class KeysScreen(OverScreen):
    """Each key of a window and what it does. Any other key closes it."""

    DEFAULT_CSS = SCREEN_CSS.format(name="KeysScreen")

    def __init__(self, keys: Sequence[tuple[str, str]]) -> None:
        super().__init__()
        self.keys = list(keys)

    def compose(self) -> ComposeResult:
        width = max((len(key) for key, _does in self.keys), default=0) + 2
        lines = [
            Content.assemble((f"{key:<{width}}", "bold $accent"), does)
            for key, does in self.keys
        ]
        with Vertical() as box:
            box.border_title = "Keys"
            box.border_subtitle = "any key closes"
            yield Static(Content("\n").join(lines), id="key-list")

    def on_key(self, event: events.Key) -> None:
        event.stop()
        self.dismiss()


class SettingsScreen(OverScreen):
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
            box.border_subtitle = "enter or ← → change · esc close"
            yield OptionList(*(Option(c.line()) for c in self.choices), id="choices")
            yield Static(f"A change is written to {self.where}", id="where")

    def on_mount(self) -> None:
        listed = self.query_one(OptionList)
        listed.highlighted = 0
        listed.focus()

    def action_close(self) -> None:
        self.dismiss()

    def action_cursor(self, step: int) -> None:
        """Mark the option *step* rows on, as the arrows do."""
        listed = self.query_one(OptionList)
        at = (listed.highlighted or 0) + step
        listed.highlighted = max(0, min(listed.option_count - 1, at))

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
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

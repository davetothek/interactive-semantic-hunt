"""The keys that every view of the window shares: the bar, the card, and the tips.

The status line of a view holds a ``KeyBar``. Each entry names a key and its
action, and a click runs the action. F1, and ``?`` outside a text field, show
the ``KeyCard``: each key of the view that shows, in the groups of
``HelpGroup``, then the keys that work everywhere. ``tip()`` gives a button
with no text its name, and the tooltip that says what it does.

The page alone knows which element has the focus and which source shows, so
its scripts decide on F1, ``?``, and ``ctrl+y``. ``Window`` acts on what they
send.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from nicegui import ui
from nicegui.events import GenericEventArguments

from ish.interfaces.gui.home import labelled
from ish.interfaces.vocabulary import HelpGroup, sentence

# The rows of one group of the card: the caps of each key, and what it does.
Rows = Sequence[tuple[Sequence[str], str]]

# The global events of the page: show or hide the card, and copy the place.
KEYS_EVENT = "ish-keys"
COPY_EVENT = "ish-copy-place"

# The key that copies the place of a source, in every view.
COPY_KEY = "ctrl+y"

# The entry of a bar with this attribute stays in a narrow window.
KEEP = "data-ish-keep"

# The class of an entry that keeps its room in the bar while it does not show.
HELD = "ish-key-held"

# The source that ctrl+y copies: the file that an open dialog shows, else the
# marked result of Search or the open source of Chat.
PLACE_IN_DIALOG = ".ish-view"
PLACE_IN_VIEW = ".ish-result.ish-selected, .ish-source-card.ish-selected"

# A group of the card with more rows than this goes on in the next column.
LONG_GROUP = 12

# Keep the focus, and the cursor of a text field, where it is on a click.
KEEP_FOCUS = "(event) => event.preventDefault()"

# F1 shows the keys from anywhere, and the browser shows no help of its own.
# ``?`` is text in a text field, so it shows them outside one alone. The
# question of Chat sends its own ``?`` in the normal mode of Vim. A key held
# down acts once.
HELP_SCRIPT = f"""
(() => {{
  const plain = ["button", "checkbox", "radio", "range", "submit"];
  const writes = (field) => !!field && (field.isContentEditable
    || field.tagName === "TEXTAREA" || field.tagName === "SELECT"
    || (field.tagName === "INPUT" && !field.readOnly && !plain.includes(field.type)));
  document.addEventListener("keydown", (event) => {{
    if (event.isComposing || event.keyCode === 229) return;
    if (event.ctrlKey || event.altKey || event.metaKey) return;
    if (event.key !== "F1"
        && (event.key !== "?" || writes(document.activeElement))) return;
    event.preventDefault();
    if (!event.repeat) emitEvent("{KEYS_EVENT}");
  }}, true);
}})();
"""

# ctrl+y copies the place of the source that shows. It is redo in a text field
# of a browser on Linux and Windows. So the browser keeps the key while no
# source shows, and while a text field has a selection. The one character that
# the normal mode of Vim selects is its cursor, and no selection.
COPY_SCRIPT = f"""
(() => {{
  const selects = (field) => {{
    if (!field || field.selectionStart == null) return false;
    const text = field.value.slice(field.selectionStart, field.selectionEnd);
    if (!text) return false;
    return !(field.closest('[data-ish-mode="normal"]') && /^.\\p{{M}}*$/u.test(text));
  }};
  const shows = () => {{
    const dialogs = [...document.querySelectorAll(".q-dialog")];
    const found = dialogs.length
      ? dialogs[dialogs.length - 1].querySelectorAll("{PLACE_IN_DIALOG}")
      : document.querySelectorAll("{PLACE_IN_VIEW}");
    return [...found].some((element) => element.offsetParent !== null);
  }};
  document.addEventListener("keydown", (event) => {{
    if (event.isComposing || event.keyCode === 229) return;
    if (!event.ctrlKey || event.altKey || event.metaKey || event.shiftKey) return;
    if (event.key.toLowerCase() !== "y") return;
    if (selects(document.activeElement) || !shows()) return;
    event.preventDefault();
    if (!event.repeat) emitEvent("{COPY_EVENT}");
  }}, true);
}})();
"""

# The room in pixels that the status text keeps before an entry goes.
STATUS_ROOM = 220

# Hide whole entries of the bar, the last one first, until the status line has
# room for its text. The entry of the keys stays, because it names the rest.
# The page builds the footer after this script runs, so wait for it.
FIT_SCRIPT = f"""
(() => {{
  let footer = null;
  let asked = false;
  const fit = () => {{
    asked = false;
    const bar = [...footer.querySelectorAll(".ish-keybar")]
      .find((each) => each.offsetParent !== null);
    if (!bar) return;
    const text = footer.querySelector(".ish-status");
    const fits = () => footer.scrollWidth <= footer.clientWidth
      && (text.scrollWidth <= text.clientWidth || text.clientWidth >= {STATUS_ROOM});
    const entries = [...bar.children];
    entries.forEach((entry) => entry.removeAttribute("data-ish-dropped"));
    const may = entries.filter((entry) => entry.offsetParent !== null
      && !entry.hasAttribute("{KEEP}"));
    while (may.length && !fits()) may.pop().setAttribute("data-ish-dropped", "");
  }};
  const ask = () => {{
    if (!asked) requestAnimationFrame(fit);
    asked = true;
  }};
  const find = () => {{
    footer = document.querySelector(".q-footer");
    if (!footer) return false;
    const sizes = new ResizeObserver(ask);
    [footer, ...footer.children].forEach((each) => sizes.observe(each));
    new MutationObserver(ask).observe(footer, {{subtree: true, childList: true,
      characterData: true, attributes: true, attributeFilter: ["class"]}});
    ask();
    return true;
  }};
  if (find()) return;
  const page = new MutationObserver(() => {{ if (find()) page.disconnect(); }});
  page.observe(document.documentElement, {{subtree: true, childList: true}});
}})();
"""


class KeyedView(Protocol):
    """A view with keys of its own, which the window asks for them."""

    def key_entries(self) -> "Sequence[Entry]":
        """Return the entries of the bar of the view, in their order."""
        ...

    def key_groups(self) -> Mapping[HelpGroup, Rows]:
        """Return each key of the view, by the group that lists it."""
        ...

    def copy_path(self) -> None:
        """Copy the place of the source that the view shows, if it shows one."""
        ...

    def focus_field(self) -> None:
        """Give the text field of the view the focus."""
        ...


def always() -> bool:
    """Return True, for an action that can act at any time."""
    return True


@dataclass(frozen=True, slots=True)
class Entry:
    """One entry of a key bar: a key, its label, its help, and its action.

    *shown* says whether the action can act now. An entry that cannot is hidden.
    An entry that *holds* keeps its room then, so it comes and goes and moves
    no other entry. An entry with *keep* stays in a narrow window.
    """

    key: str
    label: str
    help: str
    run: Callable[[], Any]
    shown: Callable[[], bool] = always
    keep: bool = False
    holds: bool = False


def second_click(event: GenericEventArguments) -> bool:
    """Return True for a later click of a double click, which counts as one click.

    The first click can change what lies under the mouse. The listener asks
    the page for ``detail``, the count of the clicks.
    """
    return (event.args or {}).get("detail", 1) > 1


def cap(key: str) -> str:
    """Return *key*, as the list of keys writes it, in the short form of the bar."""
    return key.replace("Enter", "↵").lower()


class KeyBar:
    """The keys of one view in the status line. Each entry is a button."""

    def __init__(self, entries: Sequence[Entry]) -> None:
        self._entries = tuple(entries)
        self.buttons: dict[str, Any] = {}
        with (
            ui.row()
            .classes("no-wrap items-center ish-keybar")
            .props('role=toolbar aria-label="Keys"')
            .mark("keybar") as self.box
        ):
            for entry in self._entries:
                self.buttons[entry.label] = self._button(entry)
        self.refresh()

    @staticmethod
    def _button(entry: Entry) -> Any:
        def clicked(event: GenericEventArguments) -> Any:
            # NiceGUI awaits a coroutine that a handler returns.
            return None if second_click(event) else entry.run()

        button = ui.button().props("flat dense no-caps").classes("ish-key-entry")
        button.on("click", clicked, args=["detail"])
        if entry.keep:
            button.props[KEEP] = True
        with button:
            ui.label(cap(entry.key)).classes("ish-key")
            ui.label(entry.label)
        tip(
            button,
            sentence(entry.help),
            name=f"{sentence(entry.label)}, {entry.key}",
        )
        button.on("mousedown", js_handler=KEEP_FOCUS)
        return button

    def refresh(self) -> None:
        """Show each entry whose action can act now, and hide each other one.

        The buttons stay, so an action that awaits keeps the slot of its button.
        """
        for entry in self._entries:
            button, shown = self.buttons[entry.label], entry.shown()
            if not entry.holds:
                button.set_visibility(shown)
            elif shown:
                button.classes(remove=HELD)
            else:
                button.classes(add=HELD)


class KeyCard:
    """The card that lists the keys. It floats over the view that shows.

    Esc and a click outside close it, as they close each dialog. The focus
    then goes back to the element that had it.
    """

    def __init__(self) -> None:
        self.dialog: Any = None

    @property
    def shown(self) -> bool:
        """Return True while the card shows."""
        dialog = self.dialog
        return dialog is not None and dialog.value and not dialog.is_deleted

    def close(self) -> None:
        """Hide the card."""
        self.dialog.close()

    def open(self, groups: Mapping[HelpGroup, Rows]) -> None:
        """Show the keys of each group of *groups*, in the order of ``HelpGroup``."""
        wide = " ish-keys-wide" if len(groups) > 1 else ""
        with (
            ui.dialog().props('aria-label="Keys"') as self.dialog,
            ui.card().classes(f"ish-keys{wide}").mark("key-overlay"),
        ):
            with ui.row().classes("w-full items-center no-wrap"):
                ui.label("Keys").classes("ish-keys-title")
                ui.space()
                close = ui.button(icon="close", on_click=self.close)
                close.props("flat round dense").mark("key-close")
                tip(close, "Close", "Esc")
            with ui.element("div").classes("ish-key-groups"):
                for group in HelpGroup:
                    if group in groups:
                        self._group(group, groups[group])
            ui.label(
                "F1 shows the keys from a text field too. There, a letter is text."
            ).classes("ish-muted text-xs")
        self.dialog.on("hide", self.dialog.delete)
        self.dialog.open()

    @staticmethod
    def _group(group: HelpGroup, rows: Rows) -> None:
        long = " ish-key-long" if len(rows) > LONG_GROUP else ""
        with ui.element("div").classes(f"ish-key-group{long}").mark("key-group"):
            ui.label(group).classes("ish-caps")
            with ui.element("div").classes("ish-key-rows"):
                for caps, does in rows:
                    with ui.row().classes("gap-1"):
                        for each in caps:
                            ui.label(each).classes("ish-kbd")
                    ui.label(does)


def tip(element: Any, label: str, key: str = "", *, name: str = "") -> Any:
    """Say on hover what *element* does, and its *key*. Return the tooltip.

    Give the element the accessible name *name*, or else *label*. Call it
    again when the label changes: an element has one tooltip. The tooltip takes
    no Esc, so one press closes the dialog that holds the element.
    """
    labelled(element, name or label)
    text = f"{label} · {key}" if key else label
    for child in element.default_slot.children:
        if isinstance(child, ui.tooltip):
            child.set_text(text)
            return child
    with element:
        return ui.tooltip(text).props("persistent")

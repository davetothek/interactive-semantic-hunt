"""The home of what the views of the window share.

The window holds the session, the side the views read, the workers, the
status line, the filters, and the settings. Each view receives the window
as a ``Home`` and reads only what the protocol names. A view never
reaches into another view: what two views do together goes through a
method of the home.
"""

import asyncio
import os
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from nicegui import ui

from ish.application.preview import Whole
from ish.domain.chunk import Chunk
from ish.interfaces.copies import Opening
from ish.interfaces.places import short_path as short_path
from ish.interfaces.python.session import Session
from ish.interfaces.worker import DaemonWorker
from ish.settings import Settings

# Settings opens from the gear, and Setup from Settings or at the first
# start. Neither is a place of the rail.
SETTINGS = "settings"
SETUP = "setup"

# What each button says that opens a source in the editor.
OPEN_IN_EDITOR = "Open in editor"

# What each button says that opens a source whose original is a web page.
OPEN_PAGE = "Open the page"

# What each button says that runs a search or a question again after a failure.
TRY_AGAIN = "Try again"

# Bring an element into view in the box that scrolls it, and scroll no more
# than it needs.
REVEAL_SCRIPT = """
(() => {
  const element = getHtmlElement(ID);
  if (element) element.scrollIntoView({block: "nearest"});
})();
"""

# The modifiers of a key, as the key of the page names them, and the flag
# of each in a key event of the browser, in the order a test reads them.
MODIFIERS = {"ctrl": "ctrlKey", "cmd": "metaKey", "alt": "altKey", "shift": "shiftKey"}

# A view name that no place of the window has, and the view it opens:
# Trees holds the daemon and the health, and Settings opens the setup.
GONE = {"service": "trees", "health": "trees", "setup": SETTINGS}

if TYPE_CHECKING:
    # Names for the type checker alone. A window of this machine never
    # loads the client of a server.
    from ish.interfaces.gui.pill import Pill
    from ish.interfaces.places import Place
    from ish.interfaces.python.api import Ish
    from ish.interfaces.python.remote import RemoteIsh


class View(Protocol):
    """What the window asks of each view."""

    def build(self) -> None:
        """Add the widgets of the view to the page."""
        ...

    def forget(self, *, tree: bool) -> None:
        """Drop what the view holds of a tree before, or of a side when not *tree*."""
        ...


class Home(Protocol):
    """What a view of the window may read and call."""

    # The session of this machine. A view calls what ``Session`` leaves
    # out: the path, the search, the listing, the status, the checks,
    # the index run, and the completion of a filter word.
    session: "Ish"
    config_path: Path
    native: bool
    # The trees opened last, newest first. The open tree is among them
    # once it has an index of its own, or when the person opens or builds it.
    trees: list[str]
    # The session of the server, set while ``remote_on`` holds. A view
    # calls what ``Session`` leaves out: the host, the search, and a tool.
    remote: "RemoteIsh | None"
    remote_on: bool
    status: Any
    # The rail of the places, whose value is the view shown: a place of
    # the rail, Settings, or the Setup flow.
    tabs: Any
    # The button that offers a newer ish.
    update_button: Any
    limit: int
    # Whether the stored index is readable.
    stored: bool
    # The text of a partial answer, which each local search shows.
    note: str | None
    # The text of an open tree with no index, or "" when a search has one to
    # read.
    missing: str
    indexer: DaemonWorker
    # An element that stays for as long as the page. A handler that
    # awaits, then draws, runs `with home.anchor:`, so the slot it draws
    # in survives the redraw of the element that took the click.
    anchor: Any
    # The lock of a switch of trees. Hold it while a call depends on which
    # tree is open, such as the delete of an index.
    switching: asyncio.Lock
    lister: DaemonWorker
    # The types and labels chosen in the filters, of the side shown.
    types: list[str]
    labels: list[str]
    # The text of each source a server sent, by its chunk.
    source_texts: dict[Chunk, str]
    # The queries searched last, newest first, which an empty query shows.
    queries: list[str]

    @property
    def source(self) -> Session:
        """Return the session the views read: the server, or this machine."""
        ...

    @property
    def server_settings(self) -> "Settings":
        """Return the settings of this machine, with ``remote`` as the server chosen."""
        ...

    @property
    def servers(self) -> "list[Place]":
        """Return each server that is set."""
        ...

    @property
    def indexing(self) -> "Pill | None":
        """Return the step of the index run of the open tree, or None with no run."""
        ...

    async def index_tree(self) -> str:
        """Build the index of the open tree, as its row in Trees does.

        Return why the run did not end well, or "".
        """
        ...

    def show_indexing(self) -> None:
        """Show the step of the index run of the open tree where a view offers one."""
        ...

    def show_missing(self, text: str) -> None:
        """Say in Search and in Chat that the open tree has no index, or stop that.

        *text* is what the session says, or "" once a search has an index.
        """
        ...

    def choose_model(self) -> None:
        """Show the step of the Setup flow that sets the language model."""
        ...

    def use_model(self, written: Settings) -> None:
        """Answer with the language model of *written* from the next question on."""
        ...

    def show_found(self, text: str) -> None:
        """Show *text*, what the search found, in the status line of Search."""
        ...

    def choose_server(self, url: str) -> None:
        """Take the server at *url* as the one that the window reads and signs in to."""
        ...

    def filters_row(self, view: str) -> None:
        """Add the type and label filters, which every view shares."""
        ...

    def filter_words(self) -> str:
        """Return the chosen filters as the words a query writes them in."""
        ...

    async def load_filters(self) -> None:
        """Offer the types and labels the tree holds, and each value chosen."""
        ...

    def set_remote(self, on: bool, *, keep: bool = True, server: str = "") -> None:
        """Read the server when *on*, or this machine, and search again.

        *server* is the URL of the server to read, or "" for the one chosen.
        """
        ...

    async def search_again(self) -> None:
        """Search again for the query of the Search view."""
        ...

    def add_launcher(self) -> None:
        """Put a launcher of the tree in the menu, and say where it is."""
        ...

    def save_mode(self, mode: str) -> None:
        """Show the theme in *mode*, and write it to the config file."""
        ...

    def show_mode(self, mode: str) -> None:
        """Show the theme in *mode*."""
        ...

    def show_scheme(self, name: str) -> None:
        """Show the window in color scheme *name*."""
        ...

    def show_code_style(self, name: str) -> None:
        """Show code in Pygments style *name*."""
        ...

    def open_setup(self) -> None:
        """Show the Setup flow on its own, until the person is done with it."""
        ...

    def close_setup(self) -> None:
        """Leave the Setup flow for the view it opened from."""
        ...

    def show_fresh(self, fresh: Any) -> None:
        """Show in the status line how fresh the index of the open tree is."""
        ...

    def forget_tree(self, tree: Path) -> None:
        """Drop *tree* from the trees opened last."""
        ...

    def remember_tree(self, tree: Path) -> None:
        """Put *tree* first in the trees opened last, unless the list holds it."""
        ...

    async def show_tree_again(self) -> None:
        """Read the index of the open tree again, and show it."""
        ...

    async def show_index_again(self) -> None:
        """Read the index of the open tree again, and keep the chat and the query."""
        ...

    def show_option(self, name: str, value: Any) -> None:
        """Show *value* of option *name* in Settings, as the config file holds it."""
        ...

    def forget_remote(self) -> None:
        """Drop the client of the server, so the next read builds one again."""
        ...

    async def open_tree(self, tree: Path) -> None:
        """Read *tree* from now on, in place of the tree open now."""
        ...

    def ask_sign_in(self) -> None:
        """Ask the person to sign in to the server."""
        ...

    def source_html(self, chunk: Chunk, query: str = "") -> str:
        """Return the source of *chunk* as HTML, each hit of *query* marked."""
        ...

    def code_html(self, chunk: Chunk, text: str) -> str:
        """Return *text*, the lines of *chunk*, as HTML in the code colors."""
        ...

    def remember(self) -> None:
        """Write what the window shows to its state, or say why it cannot."""
        ...

    def save_option(self, name: str, value: Any) -> bool:
        """Write option *name* to the config file, and show it in Settings."""
        ...

    def show_chat_panel(self, name: str, shown: bool) -> None:
        """Show or hide the side panel of Chat that option *name* keeps."""
        ...

    def show_keymap(self, name: str, value: str) -> None:
        """Use *value* of the keymap option *name* in the question of Chat."""
        ...

    async def ask_in_chat(self, question: str) -> None:
        """Show Chat, and ask *question* there, as if it was typed."""
        ...

    def open_in_editor(self, chunk: Chunk) -> None:
        """Open *chunk* in the editor, or say why it cannot."""
        ...

    def read_in_window(self, chunk: Chunk, query: str = "") -> None:
        """Show the whole file of *chunk* in the source view, at its lines.

        The number of each line of the result that holds a word of *query*
        shows in the accent color.
        """
        ...

    def show_source(
        self,
        chunk: Chunk,
        *,
        whole: Callable[[], Whole],
        text: Callable[[], str],
        edit: Callable[[], None],
        query: str = "",
        source: Callable[[str], bool] | None = None,
    ) -> None:
        """Show the source view of *chunk*, with the readers and the editor given."""
        ...

    async def read(self, where: Callable[[], Any]) -> Any:
        """Run *where* on the thread of the lists, and return what it gives."""
        ...

    def wraps(self, chunk: Chunk) -> bool:
        """Return True when a long line of *chunk* wraps in the window."""
        ...

    def marked_html(
        self,
        text: str,
        language: str,
        first: int,
        marked: Sequence[int],
        lit: Sequence[int] = (),
        wrap: bool = False,
    ) -> str:
        """Return *text* as code HTML from line *first*, with *marked* lines set.

        The number of each line of *marked* is bold, and of each line of
        *lit* in the accent color.
        """
        ...

    def open_from(self, chunk: Chunk, where: Callable[[], Opening]) -> None:
        """Ask *where* off the loop, then open the source of *chunk* it gives."""
        ...

    def open_at(self, found: Opening) -> Any:
        """Open the source where *found* says it opens, or say why it cannot."""
        ...

    def copy(self, text: str, what: str) -> None:
        """Put *text* on the clipboard and name it as *what*, or say why it cannot."""
        ...

    def copy_place(self, chunk: Chunk) -> None:
        """Copy the place of *chunk* as ``path:line``, the way an editor reads it."""
        ...

    def toggle_keys(self, view: str = "") -> None:
        """Show the card of the keys of *view*, or hide it.

        With no *view*, take the view that shows.
        """
        ...

    def refresh_keys(self) -> None:
        """Show in each key bar the actions that can act now, and those alone."""
        ...

    def open_palette(self) -> None:
        """Show the command palette."""
        ...


def dialog_open(client: Any) -> bool:
    """Return True while a dialog of the window of *client* is open.

    A key of a view does nothing while a dialog is open, so a key meant
    for the dialog never acts on the view behind it.
    """
    elements = client.elements.values()
    return any(isinstance(e, ui.dialog) and e.value for e in elements)


def key_script(key: str, event: str, *, scope: str = "") -> str:
    """Return the script that sends *event* on *key*, from anywhere in the page.

    *key* names its modifiers and its letter, as ``ctrl+k`` or
    ``cmd+alt+b``. The script catches the key before a text field does,
    so the key works in a field too, and the browser keeps none of it.
    With *scope*, the key acts only while the element of that selector
    shows. A key with alt reads the letter from the place of the key,
    because macOS writes another letter with alt. A key that an input
    method composes is left alone, and so is a key with AltGr: Windows
    reports AltGr as ctrl and alt, and AltGr+B types a letter, such as
    { on some layouts.
    """
    *held, letter = key.split("+")
    flags = [f"!event.{MODIFIERS[m]}" for m in held]
    flags += [f"event.{flag}" for m, flag in MODIFIERS.items() if m not in held]
    if "alt" in held:
        which = f'event.code !== "Key{letter.upper()}"'
    else:
        which = f'event.key.toLowerCase() !== "{letter}"'
    shown = ""
    if scope:
        shown = (
            f'  const view = document.querySelector("{scope}");\n'
            "  if (!view || !view.offsetParent) return;\n"
        )
    return f"""
<script>
document.addEventListener("keydown", (event) => {{
  if (event.isComposing || event.keyCode === 229) return;
  if (event.getModifierState && event.getModifierState("AltGraph")) return;
  if ({" || ".join(flags)}) return;
  if ({which}) return;
{shown}  event.preventDefault();
  emitEvent("{event}");
}}, true);
</script>
"""


def labelled(element: Any, label: str) -> Any:
    """Give *element* the ``aria-label`` *label*, and return it.

    ``props()`` parses its text, so a quote or a line break in the name of a
    file or a chat breaks it. Set each such label through this function.
    """
    element.props["aria-label"] = label
    return element


def reveal(element: Any) -> None:
    """Scroll *element* into view, as far as it needs and no more."""
    element.client.run_javascript(REVEAL_SCRIPT.replace("ID", str(element.id)))


def tilde(text: str) -> str:
    """Return *text* with each path of the home directory written from ``~``."""
    try:
        home = Path.home()
    except RuntimeError:
        # A user with no home directory, such as the one of a container.
        return text
    return text.replace(f"{home}{os.sep}", f"~{os.sep}")

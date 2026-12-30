"""The window of ``ish gui``: the views of one tree, on the ``Ish`` session.

The rail on the left holds three places: Search, Chat, and Trees. The
gear at its foot opens Settings, and the button above the gear changes
the theme. The Setup flow shows on its own at the first start, and
Settings opens it again. ``ctrl+k`` opens the command palette, whose
actions call the functions of the window that the controls call. Each
view keeps its state while another one shows. The window runs in the
same process as the session and serves no port to another machine.

A search runs on one daemon thread, as in the TUI, with a generation
stamp on each query, so a keystroke never waits behind a query nobody
wants. The index opens on a thread of its own. Until it is up to date, a
query is answered from what the index already holds.
"""

import asyncio
import functools
import logging
import multiprocessing
import os
import weakref
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from nicegui import background_tasks, ui
from pygments import highlight
from pygments.formatters.html import HtmlFormatter
from pygments.lexers import get_lexer_by_name
from pygments.lexers.special import TextLexer
from pygments.util import ClassNotFound

from ish import bootstrap
from ish.application import named_servers
from ish.application.ports.chunk_source import ChunkSourceError
from ish.application.preview import Whole, is_source
from ish.domain.chunk import Chunk
from ish.interfaces import clipboard, doctor, editor, launcher, places, updates
from ish.interfaces import install as installs
from ish.interfaces import setup as setups
from ish.interfaces.copies import OPENING, Opening
from ish.interfaces.format import LEXERS, cut_left
from ish.interfaces.gui import config, keys, theme
from ish.interfaces.gui import state as gui_state
from ish.interfaces.gui.address import HOST, announce
from ish.interfaces.gui.chat import LARGE_ICONS, PANEL_ACTIONS, ChatView
from ish.interfaces.gui.guard import OwnWindowOnly
from ish.interfaces.gui.home import (
    GONE,
    SETTINGS,
    SETUP,
    View,
    dialog_open,
)
from ish.interfaces.gui.keys import tip
from ish.interfaces.gui.palette import (
    COMMANDS,
    OPEN_HELP,
    OPEN_KEY,
    RECENT,
    TREES,
    Action,
    Palette,
)
from ish.interfaces.gui.pill import UNREAD, Pill
from ish.interfaces.gui.search import RECENT_QUERIES, SearchView
from ish.interfaces.gui.settings import SettingsView
from ish.interfaces.gui.setup import SetupView
from ish.interfaces.gui.source_view import SourceView
from ish.interfaces.gui.trees import TICK_SECONDS, TreesView
from ish.interfaces.icons import ICON
from ish.interfaces.nothing import EMPTY_INDEX
from ish.interfaces.places import (
    PLACE_CELLS,
    RECENT_TREES,
    NoFolder,
    folder_at,
    needs_login,
    short_path,
)
from ish.interfaces.plain import plain_line
from ish.interfaces.python.session import Session, joined
from ish.interfaces.results import LongLines, whole_marks
from ish.interfaces.signals import hangup_terminates
from ish.interfaces.vocabulary import (
    HELP_LABELS,
    LARGE_KEY,
    HelpGroup,
    Index,
    Shared,
    copied,
    index_words,
    name_of_server,
    sentence,
    side_words,
)
from ish.interfaces.worker import DaemonWorker, in_thread
from ish.settings import ConfigError, Settings

if TYPE_CHECKING:
    # Names for the type checker alone. A window of this machine never
    # loads the client of a server.
    from ish.interfaces.python.api import Ish
    from ish.interfaces.python.remote import RemoteIsh

log = logging.getLogger("ish.gui")


# The places of the rail: the name, the icon, and the label of each.
VIEWS = (
    ("search", "search", "Search"),
    ("chat", "chat_bubble_outline", "Chat"),
    ("trees", "folder_open", "Trees"),
)

NAMES = tuple(name for name, _icon, _label in VIEWS)

# What each place of the rail says on hover.
VIEW_TIPS = {
    "search": "Search the tree",
    "chat": "Ask about the tree, or go on with a kept chat",
    "trees": "Open, refresh, and watch a tree",
}

# The keys that work in every view, which end the card of the keys.
EVERYWHERE: keys.Rows = (
    ((OPEN_KEY,), OPEN_HELP),
    (("F1", "?"), HELP_LABELS[Shared.KEYS]),
)

# How long a notice of a copy shows, in milliseconds.
COPIED_MS = 2000

# The views the window opens on: a place of the rail, or Settings.
PLACES = (*NAMES, SETTINGS)


def place_of(name: str) -> str | None:
    """Return the view the window opens for *name*, or None when there is none."""
    name = GONE.get(name, name)
    return name if name in PLACES else None


# The label of each filter field.
FILTER_LABELS = {"types": "Type", "labels": "Label"}

# The name of the task that reads a source and opens it.
OPEN_TASK = "ish-gui-open"

# The title of the command that shows each mode of the theme.
MODE_TITLES = {
    "system": "Use the theme of the system",
    "dark": "Use the dark theme",
    "light": "Use the light theme",
}


class _MarkedLines(HtmlFormatter):
    """Write a line of the result in a span of ``ish-mark``, and a hit in ``ish-lit``.

    The two sets are numbers of lines, and the first line is 1. A line of
    both sets sits in an ``ish-lit`` span inside the ``ish-mark`` span. With
    *rows*, each line sits in an ``ish-row`` span around them.
    """

    def __init__(
        self, marked: Sequence[int], lit: Sequence[int], *, rows: bool, **options: Any
    ) -> None:
        # Pygments calls ``_highlight_lines`` only when it has a line to mark.
        super().__init__(hl_lines=[*marked, *lit, *([1] if rows else [])], **options)
        self._rows = rows
        self._marked = frozenset(marked)
        self._lit = frozenset(lit)

    def _highlight_lines(self, tokensource: Any) -> Any:
        # This stage comes before the wrappers of the page, so each item is a line.
        for number, (_kind, value) in enumerate(tokensource, 1):
            if number in self._lit:
                value = f'<span class="ish-lit">{value}</span>'
            if number in self._marked:
                value = f'<span class="ish-mark">{value}</span>'
            if self._rows:
                value = f'<span class="ish-row">{value}</span>'
            yield 1, value


def code_html(
    code: str,
    language: str,
    start_line: int,
    marked: Sequence[int] = (),
    lit: Sequence[int] = (),
    wrap: bool = False,
) -> str:
    """Return *code* as highlighted HTML, its lines numbered from *start_line*.

    Highlight in the language of the chunk, or as plain text when
    Pygments knows no lexer of that name. The colors come from the CSS
    of the theme, so the HTML is the same in both modes. The number of
    each line of *marked* is bold, and of each line of *lit* in the accent
    color. Both count the first line of *code* as 1.

    With *wrap*, a line wraps beside its number. It stays one line of the
    source, so its number, its mark, and a copy of it stay true.
    """
    # Pygments counts a line as the lines of the parsers do only when it
    # keeps the blank lines at the start (``stripnl``) and splits at LF
    # alone. A lone CR shows as its symbol, so it splits no line.
    code = code.replace("\r\n", "\n").replace("\r", "\u240d")
    try:
        lexer = get_lexer_by_name(
            LEXERS.get(language, language) or "text", stripnl=False
        )
    except ClassNotFound:
        lexer = TextLexer(stripnl=False)
    formatter = _MarkedLines(
        list(marked),
        list(lit),
        rows=wrap,
        linenos="inline",
        linenostart=start_line,
        cssclass=f"{theme.CODE_CLASS} {theme.WRAP_CLASS}" if wrap else theme.CODE_CLASS,
    )
    return highlight(code, lexer, formatter)


def marked_code(
    code: str,
    language: str,
    start_line: int,
    query: str = "",
    *,
    source: bool = True,
    wrap: bool = False,
) -> str:
    """Return *code*, the lines of one result, as HTML with its marks.

    The number of each line is bold. The lines that hold a word of *query*
    have it in the accent color. A *code* that is a message in place of
    the source gets no mark. With *wrap*, a line wraps beside its number.
    """
    if not source:
        return code_html(code, language, start_line, wrap=wrap)
    marked, lit = whole_marks(code, 1, query)
    return code_html(code, language, start_line, marked, sorted(lit), wrap)


class Window:
    """Build the views of one tree, and answer what the person does in them."""

    def __init__(
        self,
        session: Any,
        *,
        config_path: Path,
        start: Callable[..., editor.Started | None] = editor.start,
        copy_text: Callable[[str], None] | None = None,
        connect: Callable[[], Any] | None = None,
        state_path: Path | None = None,
        open_session: Callable[[Path], Any] | None = None,
        checks: Callable[[Path, Any], list[Any]] | None = None,
        service_manager: Any = None,
        make_launcher: Callable[[Path], Path] | None = None,
        make_login: Callable[[Any], Any] | None = None,
        launcher_at: Callable[[Path], Path] | None = None,
        choose_folder: Callable[[Path], Any] | None = None,
        install_targets: Callable[[Path], Mapping[str, Any]] | None = None,
        find_update: Callable[[], updates.Update | None] | None = None,
        apply_update: Callable[[updates.Update], bool] | None = None,
        repair: Callable[[Sequence[str]], bool] | None = None,
        setup_steps: Sequence[Any] | None = None,
        load: Callable[[], Any] | None = None,
        first_run: bool | None = None,
        native: bool = False,
        desktop_dark: bool | None = None,
        debounce_ms: int | None = None,
    ) -> None:
        self.session: Ish = session
        settings = session.settings
        self.config_path = config_path
        self.mode = settings.gui_theme
        self.scheme = settings.gui_scheme
        # What the window last showed, which the config does not hold.
        self._state_path = state_path or gui_state.default_path()
        self.state = gui_state.load(self._state_path)
        self._launcher_offered = self.state.launcher_offered
        self.view = place_of(settings.gui_view) or place_of(self.state.view) or "search"
        # A first window, with no state and no config of the user, opens
        # on the steps that set ish up, and then on its view.
        if first_run is None:
            first_run = not self._state_path.exists() and not config_path.exists()
        self.first_run = first_run
        # The status line, built after the rail.
        self.footer: Any = None
        self.sidebar = self.state.sidebar
        self.code_style = settings.gui_code_style
        # The code styles whose colors each page holds already, by the
        # client of the page. Each page load builds a page of its own.
        self._styled: weakref.WeakKeyDictionary[Any, set[str]] = (
            weakref.WeakKeyDictionary()
        )
        # What the desktop prefers, for the system mode.
        self.desktop_dark = desktop_dark
        self.editor = settings.editor
        self.limit = settings.tui_limit
        delay = settings.tui_debounce_ms if debounce_ms is None else debounce_ms
        self._start = start
        self.indexer = DaemonWorker("ish-gui-index")
        # One switch of the tree at a time, and the tree asked for last.
        # A switch waits for the refresh of the tree it leaves, and a
        # second switch in that wait closed a session under its refresh.
        self.switching = asyncio.Lock()
        self._wanted: Path | None = None
        # The types and labels come on a thread of their own, so they
        # never wait behind an index run.
        self.lister = DaemonWorker("ish-gui-filters")
        self.source_view = SourceView(self)
        # The sources whose Open still reads, so a second Open of one waits.
        self._opening: set[Chunk] = set()
        # The element that stays for as long as the page does. It exists
        # once the page is built.
        self.anchor: Any = None
        # Whether the stored index is readable, and whether it is up to date.
        self.stored = False
        self._ready = False
        # Whether open_index() has shown its first listing of the tree.
        self.listed = False
        # The text of a partial answer, from the sources beside a tree
        # with no index. Each local search shows it.
        self.note: str | None = None
        # The text of an open tree with no index, or "".
        self.missing = ""
        self._long_lines = LongLines()
        # The text of each source the Chat view lists. A server keeps the
        # texts of the last answer alone, so a source of an earlier answer
        # would have none when the person opens it.
        self.source_texts: dict[Chunk, str] = {}
        # The session of the server, built the first time Remote turns on.
        self._connect = connect or self._remote_session
        self.remote: RemoteIsh | None = None
        self.remote_on = False
        self._remote_at_start = self.state.remote
        # The URL of the server the person chose, or "" for the one that
        # ``remote`` names.
        self.server = self.state.server
        # The types and labels chosen in the filters, shared by the views,
        # and the queries searched last. Each side keeps its own, and
        # these are those of the side shown.
        self.types: list[str] = list(self.state.types)
        self.labels: list[str] = list(self.state.labels)
        self.queries: list[str] = list(self.state.queries)
        self._other_side = (
            list(self.state.remote_types),
            list(self.state.remote_labels),
            list(self.state.remote_queries),
        )
        self._listing = False
        self._make_launcher = make_launcher or launcher.install_for
        self._launcher_at = launcher_at or launcher.placed
        self._open_session = open_session or _open_session
        self._choose_folder = choose_folder or _system_folder
        # A newer ish, asked of PyPI on a thread of its own, so a slow
        # network holds back no other view.
        self._find_update = find_update or (
            lambda: updates.available(settings.check_updates)
        )
        # What the update said of the ish daemon, which ends for its time.
        self._update_said: list[str] = []
        self._apply_update = apply_update or functools.partial(
            updates.apply,
            say=self._update_said.append,
            warn=self._update_said.append,
        )
        self._updater = DaemonWorker("ish-gui-update")
        self.update: updates.Update | None = None
        self.native = native
        # A window of pywebview copies through the clipboard command of
        # the system, on a thread of its own, so a command that hangs
        # never holds the window.
        self._copy_text = copy_text or clipboard.copy
        self._copier = DaemonWorker("ish-gui-copy")
        # The tree of the start is remembered only when it has an index of
        # its own. A folder with none, such as a home directory that holds
        # indexed trees, shows while it is open and stays out of the state.
        # An entry that the state holds stays, so a person can remove it.
        # The terminal offers the same trees, so a file of their own holds
        # them. The state of the window fills that file while it is absent.
        self._trees_path = self._state_path.with_name(places.FILENAME)
        self.trees = list(self.state.trees)[:RECENT_TREES]
        self._change_trees(places.adopt, self.trees, self.trees)
        if session.has_own_index():
            self._put_first(session.path)
        # What the status line says while a switch opens a tree, and what
        # it said before.
        self._switch_text = self._text_before_switch = ""
        # What the search found last, which only Search shows.
        self._found_text = ""
        self._filter_fields: list[Any] = []
        self.search_view = SearchView(self, debounce=delay / 1000)
        self.chat_view = ChatView(self)
        self.trees_view = TreesView(
            self,
            make_login=make_login or _login_desk,
            choose_folder=self._choose_folder,
            open_session=self._open_session,
            service_manager=service_manager or bootstrap.build_service_manager(),
            checks=checks or doctor.run,
            repair=repair or doctor.repair,
        )
        self.setup_view = SetupView(
            self,
            install_targets=install_targets or installs.targets,
            setup_steps=(
                setup_steps
                if setup_steps is not None
                else setups.steps(path=config_path)
            ),
            load=load or (lambda: _load_settings(self.session.path)),
        )
        self.settings_view = SettingsView(self)
        self.palette = Palette(self, self.palette_actions)
        # The views with keys of their own, and the bar of each on the page.
        self._keyed: dict[str, keys.KeyedView] = {
            "search": self.search_view,
            "chat": self.chat_view,
        }
        self.key_bars: dict[str, keys.KeyBar] = {}
        self.key_card = keys.KeyCard()
        # Each view, in the order a change of tree or of side resets them.
        self._views: tuple[View, ...] = (
            self.trees_view,
            self.chat_view,
            self.search_view,
            self.setup_view,
            self.settings_view,
        )

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------

    def build(self) -> None:
        """Build the page. NiceGUI calls this for each window it opens."""
        ui.add_css(theme.css())
        # Every button and every notification takes its colors from roles.
        ui.button.default_props(theme.BUTTON_PROPS)
        ui.add_body_html(theme.NOTIFY_SCRIPT)
        for script in (keys.HELP_SCRIPT, keys.COPY_SCRIPT, keys.FIT_SCRIPT):
            ui.add_body_html(f"<script>{script}</script>")
        ui.on(keys.KEYS_EVENT, self.toggle_keys)
        ui.on(keys.COPY_EVENT, self._copy_shown)
        # The bars and the card of a page before this one are gone with it.
        self.key_bars = {}
        self.key_card = keys.KeyCard()
        self.settings_view.forget_fields()
        self.show_scheme(self.scheme)
        self.show_code_style(self.code_style)
        self._dark = ui.dark_mode(theme.dark_of(self.mode, self.desktop_dark))
        # The views fill the page. A gap would show above them, below the anchor.
        ui.query(".nicegui-content").classes("p-0 gap-0")
        # An element that no view draws again. A handler that awaits, and
        # then draws, runs in its slot: the element that took the click
        # can be gone by then.
        self.anchor = ui.element()
        with ui.row().classes("w-full no-wrap gap-0 ish-main"):
            with (
                ui.column()
                .classes("ish-rail h-full shrink-0 no-wrap items-center")
                .mark("rail") as self.rail
            ):
                ui.label("ish").classes("ish-logo")
                with (
                    ui.tabs(on_change=self._view_changed)
                    .props("vertical no-caps")
                    .mark("views") as self.tabs
                ):
                    for name, icon, label in VIEWS:
                        tab = ui.tab(name, label=label, icon=icon)
                        tab.mark(f"view-{name}")
                        tip(tab, VIEW_TIPS[name], name=label)
                        # A panel gives its field the focus only as it shows,
                        # so a click on the place that shows does too.
                        tab.on("click", self.focus_field)
                ui.space()
                self.toggle = (
                    ui.button(
                        icon=theme.ICONS.get(self.mode, theme.ICONS["system"]),
                        on_click=self.cycle_mode,
                    )
                    .props("flat round")
                    .mark("theme")
                )
                tip(self.toggle, "Theme: system, dark, light", name="Theme")
                self.gear = (
                    ui.button(icon="settings", on_click=self.open_settings)
                    .props("flat round")
                    .mark("settings")
                )
                tip(self.gear, "Settings")
            with (
                ui.tab_panels(self.tabs, value=SETUP if self.first_run else self.view)
                .classes("grow h-full min-w-0")
                .props("animated=false")
            ):
                with ui.tab_panel("search").classes("h-full ish-view p-0"):
                    self.search_view.build()
                with ui.tab_panel("chat").classes("h-full ish-view p-0"):
                    self.chat_view.build()
                with ui.tab_panel("trees").classes("h-full overflow-auto"):
                    self.trees_view.build()
                with ui.tab_panel(SETTINGS).classes("h-full overflow-auto"):
                    self.settings_view.build()
                with ui.tab_panel(SETUP).classes("h-full overflow-auto"):
                    self.setup_view.build()
        with ui.footer().classes("ish-panel py-0 px-3 items-center no-wrap") as footer:
            self.footer = footer
            menu = ui.button(icon="menu", on_click=self.toggle_sidebar)
            menu.props("flat dense round").mark("sidebar")
            tip(menu, "Show or hide the places")
            # The side the views read. Chat and Trees change it here, and
            # Search beside its query too.
            self.side_button = (
                ui.button(on_click=lambda: self.set_remote(not self.remote_on))
                .props("flat dense round")
                .mark("remote")
            )
            self.side_tip = tip(self.side_button, "")
            # How fresh the index of the open tree is. A click opens Trees.
            self.fresh = (
                ui.button(on_click=lambda: self.tabs.set_value("trees"))
                .props("flat dense no-caps")
                .classes("ish-pill shrink-0")
                .tooltip("Open Trees")
                .mark("fresh-pill")
            )
            self._fresh_shown: Pill | None = None
            self.show_fresh(UNREAD)
            # The tree the views read, and a menu that opens another. The
            # path keeps its end, so the name of the tree shows.
            with (
                ui.button()
                .props("flat dense no-caps")
                .classes("ish-place shrink-0")
                .mark("place") as self.place
            ):
                self.place_tip = ui.tooltip("")
                self.place_menu = ui.menu().mark("places")
            # One line, cut with an ellipsis, and the whole text on hover.
            with (
                ui.label(f"{sentence(index_words(Index.OPENING))}...")
                .classes("ish-muted ish-line ish-status grow min-w-0")
                .mark("status") as self.status
            ):
                ui.tooltip().bind_text_from(self.status, "text")
            # Shown only when a newer ish is out.
            self.update_button = (
                ui.button(icon="upgrade", on_click=self.offer_update)
                .props("flat dense no-caps")
                .mark("update")
            )
            self.update_button.set_visibility(False)
            # The keys of a view, while that view shows.
            for name, view in self._keyed.items():
                self.key_bars[name] = keys.KeyBar(view.key_entries())
        self.palette.build()
        self._show_rail()
        self._show_remote()
        if self._remote_at_start:
            self.set_remote(True, keep=False)
        # Fetch the types and labels behind the window once. A picker
        # fetches them again each time it opens.
        ui.timer(0, self.load_filters, once=True)
        ui.timer(0, self.open_index, once=True)
        ui.timer(1, self.offer_launcher, once=True)
        ui.timer(0, self.trees_view.show_server, once=True)
        ui.timer(0, self.look_for_update, once=True)
        # A window that opens on a view reports no change of view.
        if self.first_run:
            ui.timer(0, self.setup_view.show_setup, once=True)
        elif self.view == "trees":
            ui.timer(0, self.trees_view.opened, once=True)
        # Ask the daemon on every tick, whatever view shows, so the pill
        # follows a refresh of the daemon.
        ui.timer(TICK_SECONDS, self.trees_view.tick)

    def filters_row(self, view: str) -> None:
        """Add the type and label filters, which the chips of Search show too."""
        with ui.row().classes("w-full no-wrap gap-2"):
            for name, label in FILTER_LABELS.items():
                field = (
                    ui.select(
                        # The values the window remembers, until the
                        # names of the tree come.
                        list(getattr(self, name)),
                        multiple=True,
                        label=label,
                        on_change=self._filters_changed,
                    )
                    .props("dense outlined use-chips clearable")
                    .classes("grow")
                    .bind_value(self, name)
                    .mark(f"{view}-{name}")
                )
                field.on("popup-show", self.load_filters)
                self._filter_fields.append((name, field))

    async def _filters_changed(self) -> None:
        """Search again with the filters the person chose, and remember them."""
        self.remember()
        self.search_view.show_chips()
        await self.search_again()

    async def search_again(self) -> None:
        """Search again for the query of the Search view."""
        await self.search_view.search_now(self.search_view.query.value or "")

    def filter_words(self) -> str:
        """Return the chosen filters as the words a query writes them in."""
        words = []
        if self.types:
            words.append("type:" + ",".join(self.types))
        if self.labels:
            words.append("label:" + ",".join(self.labels))
        return " ".join(words)

    async def load_filters(self) -> None:
        """Offer the types and labels the tree holds, on this machine or the server.

        Keep each value the person chose, also one the tree does not list
        now, so a choice is never lost behind their back. Fetch once at a
        time.
        """
        if self._listing:
            return
        self._listing = True
        loop = asyncio.get_running_loop()
        # Say in each label that the names come, and leave the field usable.
        for name, field in self._filter_fields:
            field.props(
                f"label='{FILTER_LABELS[name]} · {index_words(Index.REFRESHING)}'"
            )
        try:
            names = await self.lister.submit(loop, self._filter_names)
        except Exception as exc:
            log.warning("Cannot fetch the types and labels: %s", exc)
            log.debug("Traceback:", exc_info=True)
            return
        finally:
            self._listing = False
            for name, field in self._filter_fields:
                field.props(f"label={FILTER_LABELS[name]}")
        for name, field in self._filter_fields:
            chosen = [v for v in getattr(self, name) if v not in names[name]]
            field.set_options([*names[name], *chosen])

    def _filter_names(self) -> dict[str, list[str]]:
        """Return the names of the types and the labels of the tree."""
        names: dict[str, list[str]] = {}
        for name in ("types", "labels"):
            entries = self.source.entries(name)
            names[name] = [str(entry["name"]) for entry in entries]
        return names

    # ------------------------------------------------------------------
    # The index
    # ------------------------------------------------------------------

    async def open_index(self) -> None:
        """Show what the index of the tree stores, then refresh it behind the views.

        Mark the refresh before the first read, so a question or a
        Refresh during the read starts no refresh of its own. Start it
        once the first listing shows, so the listing does not hide its
        first step. A search and a question read what is stored from the
        start, and the status line shows each step of the refresh. A
        refresh of a tree with no index builds none: only Build the index
        and Refresh build one.
        """
        start = self.trees_view.refresh_behind()
        try:
            await self._show_stored()
        finally:
            start()

    async def _show_stored(self) -> None:
        """Show what the index of the tree stores, and how fresh it is."""
        loop = asyncio.get_running_loop()
        try:
            # Only an open finds a damaged index, so read before the reach.
            held = await self.indexer.submit(loop, self._held)
            reach = await self.indexer.submit(loop, self.session.reach)
            left_out = await self.indexer.submit(loop, self.session.left_out, held)
        except Exception as exc:
            log.debug("Traceback:", exc_info=True)
            why = f"Cannot read the index: {exc}"
            self.status.set_text(why)
            if not self.remote_on:
                self.search_view.show_reason(why, failed=True)
            return
        self._ready = self.stored = True
        self.note = None if reach.empty else joined(reach.gaps, left_out)
        if reach.empty or not held:
            missing = reach.missing or left_out or EMPTY_INDEX
            self.status.set_text(missing)
            self.show_missing(missing if reach.empty else "")
            if not reach.empty and not self.remote_on:
                self.search_view.show_reason(missing)
            self.listed = True
            await self.trees_view.show_tree_status()
            return
        self.show_missing("")
        await self.search_again()
        self.listed = True
        await self.trees_view.show_tree_status()

    def show_missing(self, text: str) -> None:
        """Say in Search and in Chat that the open tree has no index, or stop that."""
        if text == self.missing:
            return
        self.missing = text
        if text and not self.remote_on:
            self.search_view.show_missing()
        self.chat_view.show_hello()

    @property
    def indexing(self) -> Pill | None:
        """Return the step of the index run of the open tree, or None with no run."""
        return self.trees_view.running(self.session.path)

    async def index_tree(self) -> str:
        """Build the index of the open tree, as its row in Trees does."""
        return await self.trees_view.build_index(self.session.path)

    def show_indexing(self) -> None:
        """Show the step of the index run of the open tree where a view offers one."""
        self.search_view.offer.show()
        self.chat_view.offer.show()

    def _held(self) -> list[Chunk]:
        return self.session.chunks()

    # ------------------------------------------------------------------
    # The editor
    # ------------------------------------------------------------------

    def source_html(self, chunk: Chunk, query: str = "") -> str:
        """Return the source of *chunk* as HTML, each hit of *query* marked.

        A chunk with a place, such as a slide, has no lines of its file
        to show, so the session parses the file again for its text.
        """
        code = self.source.preview(chunk, self.source_texts.get(chunk))
        sent = self.source_texts.get(chunk)
        shown = is_source(
            chunk, code, sent, self.session.encodings_of(chunk.path), self.session.files
        )
        return marked_code(
            code,
            chunk.language,
            chunk.start_line,
            query,
            source=shown,
            wrap=self.wraps(chunk),
        )

    def wraps(self, chunk: Chunk) -> bool:
        """Return True when a long line of *chunk* wraps in the window.

        ``LongLines`` decides it, as for the terminal. A line that does not wrap
        scrolls sideways.
        """
        return self._long_lines.wrap(self.source, chunk)

    def code_html(self, chunk: Chunk, text: str) -> str:
        """Return *text*, the lines of *chunk*, as HTML in the code colors."""
        return marked_code(
            text, chunk.language, chunk.start_line, wrap=self.wraps(chunk)
        )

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
        *lit* in the accent color. With *wrap*, a line wraps beside its number.
        """
        return code_html(text, language, first, marked, lit, wrap)

    async def read(self, where: Callable[[], Any]) -> Any:
        """Run *where* on the thread of the lists, and return what it gives."""
        return await self.lister.submit(asyncio.get_running_loop(), where)

    def read_in_window(self, chunk: Chunk, query: str = "") -> None:
        """Show the whole file of *chunk* in the source view, at its lines.

        The number of each line of the result that holds a word of *query*
        shows in the accent color.

        The view shows what the session gives for Open, so a file of a
        server reads from the server. Open in editor stays a button of
        the view.
        """
        source, sent = self.source, self.source_texts.get(chunk)
        self.show_source(
            chunk,
            whole=lambda: source.whole(chunk),
            text=lambda: source.preview(chunk, sent),
            edit=lambda: self.open_in_editor(chunk),
            query=query,
            source=lambda text: is_source(
                chunk,
                text,
                sent,
                self.session.encodings_of(chunk.path),
                self.session.files,
            ),
        )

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
        """Show the source view of *chunk*, with the readers and the editor given.

        *source* says whether the text of the result is a source or a
        message in place of one.
        """
        self.source_view.show(
            chunk, whole=whole, text=text, edit=edit, query=query, source=source
        )

    def ask_sign_in(self) -> None:
        """Ask the person to sign in to the server."""
        self.trees_view.sign_in()

    def open_in_editor(self, chunk: Chunk) -> None:
        """Open *chunk* where ``opening`` says it opens, or say why it cannot."""
        source, sent = self.source, self.source_texts.get(chunk)
        self.open_from(chunk, lambda: source.opening(chunk, sent))

    def open_from(self, chunk: Chunk, where: Callable[[], Opening]) -> None:
        """Ask *where* on the thread of the lists, then open the source it gives.

        A source of a server opens its whole file, which the session reads
        from the server, so the read runs off the loop of the window. Say
        so while it reads, and open the source from the loop. An Open of
        *chunk* while its Open still reads does nothing.
        """
        if chunk in self._opening:
            return
        self._opening.add(chunk)
        # The line stays, with a spinner, until the program has started or
        # has failed, so a slow read never looks like a window that did nothing.
        note = ui.notification(OPENING, spinner=True, timeout=None)
        background_tasks.create(
            self._open_from(ui.context.slot, chunk, where, note), name=OPEN_TASK
        )

    async def _open_from(
        self, slot: Any, chunk: Chunk, where: Callable[[], Opening], note: Any
    ) -> None:
        """Open the source of *chunk* in *slot*, then allow its next Open."""
        try:
            await self._open_found(slot, where)
        finally:
            self._opening.discard(chunk)
            note.dismiss()

    async def _open_found(self, slot: Any, where: Callable[[], Opening]) -> None:
        """Ask *where* on the thread of the lists, and open its source in *slot*."""
        loop = asyncio.get_running_loop()
        try:
            found = await self.lister.submit(loop, where)
        except Exception as exc:
            log.warning("Cannot open the source: %s", exc)
            with slot:
                ui.notify(
                    f"Cannot open the source: {exc}", type="negative", multi_line=True
                )
            return
        try:
            with slot:
                opened = self.open_at(found)
        except Exception as exc:
            log.warning("Cannot open the source: %s", exc)
            with slot:
                ui.notify(
                    f"Cannot open the source: {exc}", type="negative", multi_line=True
                )
            return
        if opened is None:
            return
        started, said = opened
        # The program ends soon with an error, or it stays: wait off the loop.
        reason = (
            await in_thread(loop, started.failure, name="ish-gui-open-wait")
            if started
            else ""
        )
        with slot:
            if reason:
                ui.notify(reason, type="negative", multi_line=True, timeout=15000)
            else:
                ui.notify(said)

    def open_at(self, found: Opening) -> tuple[editor.Started | None, str] | None:
        """Open the source where *found* says it opens, or say why it cannot.

        Show the note of *found*, such as why a copy holds the lines of
        the source alone. Return the program that started, which the
        caller asks whether it failed, and the line that says what opened
        with what. Return None when nothing started.
        """
        plan = editor.launch(found, editor=self.editor, terminal=False)
        target = plan.target
        if target is None:
            # The notice holds the address of a page that no browser here opens,
            # so give a person the time to copy it.
            long = {"timeout": 15000} if plan.address else {}
            ui.notify(plan.refusal, type="warning", multi_line=True, **long)
            return None
        if found.note:
            ui.notify(found.note, multi_line=True)
        # Start in the folder of the tree, so an editor started here opens
        # in it. The launcher of a menu runs the window in the home
        # directory. A file of its own program opens in its folder. A web
        # page needs no folder.
        folder = self.session.path
        if plan.file is None:
            folder = None
        elif (
            found.own_program
            or self.remote_on
            or not plan.file.is_relative_to(self.session.path)
        ):
            folder = plan.file.parent
        try:
            started = self._start(plan.words, target, folder)
        except editor.EditorError as exc:
            ui.notify(str(exc), type="negative", multi_line=True)
            return None
        return started, editor.opened_line(target, plan.words)

    # ------------------------------------------------------------------
    # The keys and the copies
    # ------------------------------------------------------------------

    def toggle_keys(self, view: str = "") -> None:
        """Show the card of the keys of *view*, or hide it.

        With no *view*, take the view that shows. Another dialog keeps its
        keys, and so does the Setup flow.
        """
        if self.key_card.shown:
            self.key_card.close()
            return
        name = view or self.tabs.value
        if name == SETUP or dialog_open(self.anchor.client):
            return
        keyed = self._keyed.get(name)
        groups = dict(keyed.key_groups()) if keyed else {}
        groups[HelpGroup.VIEW] = (*groups.get(HelpGroup.VIEW, ()), *EVERYWHERE)
        # The button of a bar can hide, so draw in the slot that stays.
        with self.anchor:
            self.key_card.open(groups)

    def refresh_keys(self) -> None:
        """Show in each key bar the actions that can act now, and those alone."""
        for bar in self.key_bars.values():
            bar.refresh()

    def open_palette(self) -> None:
        """Show the command palette."""
        self.palette.open()

    def focus_field(self) -> None:
        """Give the text field of the view that shows the focus, if it has one."""
        view = self._keyed.get(self.tabs.value)
        if view is not None:
            view.focus_field()

    def _copy_shown(self) -> None:
        """Answer ``ctrl+y``: copy the place of the source that the person sees.

        The source view covers the view behind it, so it comes first.
        """
        if self.source_view.shown:
            self.source_view.copy_path()
            return
        view = self._keyed.get(self.tabs.value)
        if view is not None and not dialog_open(self.anchor.client):
            view.copy_path()

    def copy_place(self, chunk: Chunk) -> None:
        """Copy the place of *chunk* as ``path:line``, the way an editor reads it.

        A paste can end in a terminal, so clean the name of the file.
        """
        line = chunk.start_line
        self.copy(
            plain_line(f"{chunk.path}:{line}"), plain_line(f"{chunk.path.name}:{line}")
        )

    def copy(self, text: str, what: str) -> None:
        """Put *text* on the clipboard and name it as *what*, or say why it cannot.

        A tab of a browser copies through its page, because its clipboard
        is the one of the person, on the machine of the browser. A window
        of pywebview copies from Python: the Clipboard API of its page
        can end the process of the window.
        """
        if not self.native:
            _page_copy(text)
            _say_copied(what)
            return
        background_tasks.create(
            self._copy_from_python(ui.context.slot, text, what), name="ish-gui-copy"
        )

    async def _copy_from_python(self, slot: Any, text: str, what: str) -> None:
        """Copy *text* on the copy thread, and say in *slot* how it went."""
        loop = asyncio.get_running_loop()
        try:
            await self._copier.submit(loop, self._copy_text, text)
        except clipboard.NoCommand as exc:
            if not page_may_copy():
                _not_copied(slot, exc)
                return
            with slot:
                _page_copy(text)
        except clipboard.ClipboardError as exc:
            _not_copied(slot, exc)
            return
        with slot:
            _say_copied(what)

    # ------------------------------------------------------------------
    # Launcher
    # ------------------------------------------------------------------

    def offer_launcher(self) -> None:
        """Ask once to put a launcher in the menu, when the tree has none.

        A package cannot make a launcher as it installs, so the window
        asks. The state keeps that it asked, so it asks once.
        """
        if self.state.launcher_offered:
            return
        # The Setup flow lists the launcher as a step of its own.
        if self.tabs.value == SETUP:
            return
        if self._launcher_at(self.session.path).exists():
            return
        # A launcher opens its folder at each start. A folder with no
        # index of its own would show an empty tree each time.
        if not self.session.has_own_index():
            return
        self._launcher_offered = True
        self.remember()
        with ui.dialog() as dialog, ui.card():
            ui.label("Add ish to the application menu?").classes("text-lg")
            ui.label(
                "A launcher opens this tree from the menu, with no terminal."
            ).classes("ish-muted")
            with ui.row().classes("w-full justify-end"):
                ui.button("Not now", on_click=dialog.close).props("flat no-caps").mark(
                    "launcher-later"
                )
                ui.button(
                    "Add",
                    on_click=lambda: (dialog.close(), self.add_launcher()),
                ).props("no-caps").mark("launcher-add")
        dialog.open()

    def add_launcher(self) -> None:
        """Put a launcher of the tree in the menu, and say where it is."""
        try:
            written = self._make_launcher(self.session.path)
        except (launcher.LauncherError, OSError) as exc:
            ui.notify(
                f"Cannot add the launcher: {exc}", type="negative", multi_line=True
            )
            return
        ui.notify(f"Added to the menu: {written}", multi_line=True)

    # ------------------------------------------------------------------
    # Update
    # ------------------------------------------------------------------

    async def look_for_update(self) -> None:
        """Show the update button when a newer ish is out.

        A question that fails shows nothing, as a network with no way to
        PyPI does.
        """
        loop = asyncio.get_running_loop()
        try:
            found = await self._updater.submit(loop, self._find_update)
        except Exception as exc:
            log.debug("Cannot ask for a newer ish: %s", exc)
            return
        if found is None:
            return
        self.update = found
        self.update_button.set_text(f"ish {found.latest}")
        self.update_button.tooltip(updates.notice(found))
        self.update_button.set_visibility(True)

    def offer_update(self) -> None:
        """Say what is out, and the command that updates ish, before it runs."""
        found = self.update
        if found is None:
            return
        with ui.dialog() as dialog, ui.card().classes("w-96"):
            ui.label(f"ish {found.latest} is out").classes("text-lg")
            ui.label(f"This window runs ish {found.current}.").classes("ish-muted")
            if found.command:
                ui.label("The window runs:").classes("ish-muted")
                # A code element has a copy button that runs the Clipboard
                # API of the page, so the line copies through the window.
                with ui.row().classes("w-full items-center no-wrap"):
                    ui.label(found.line()).classes("font-mono text-sm grow")
                    ui.button(
                        "Copy",
                        on_click=lambda: self.copy(found.line(), "the command."),
                    ).props("flat no-caps").mark("update-copy")
            else:
                ui.label(
                    "ish cannot tell which tool installed it. Update it the "
                    "way you installed it."
                ).classes("ish-muted")
            with ui.row().classes("w-full justify-end"):
                ui.button("Not now", on_click=dialog.close).props("flat no-caps").mark(
                    "update-later"
                )
                if found.command:

                    async def chosen() -> None:
                        dialog.close()
                        await self.run_update()

                    ui.button("Update", on_click=chosen).props("no-caps").mark(
                        "update-run"
                    )
        dialog.open()

    async def run_update(self) -> None:
        """Update ish on a thread, and say what to do when it is done."""
        found = self.update
        if found is None:
            return
        ui.notify(f"Running: {found.line()}")
        loop = asyncio.get_running_loop()
        try:
            done = await self._updater.submit(loop, self._apply_update, found)
        except Exception as exc:
            done = False
            log.warning("The update of ish failed: %s", exc)
        for line in self._update_said:
            ui.notify(line, multi_line=True)
        self._update_said.clear()
        if not done:
            ui.notify(
                f"The update failed. Run it by hand: {found.line()}",
                type="negative",
                multi_line=True,
            )
            return
        self.update_button.set_visibility(False)
        ui.notify(
            f"Updated to ish {found.latest}. Close the window and open it again.",
            type="positive",
            multi_line=True,
        )

    # ------------------------------------------------------------------
    # Trees of this machine
    # ------------------------------------------------------------------

    async def open_tree(self, tree: Path) -> None:
        """Search *tree* from now on, in place of the tree open now.

        Open the session of *tree*, then stop the refresh of the tree open
        now, and wait for its end. Close the session of that tree, start
        a chat again, and show what the index of the new tree holds
        before it refreshes. One switch runs at a time. A switch that
        waits for another opens its tree only when no later switch asked
        for another tree, so the tree asked for last is the one the
        window shows.
        """
        # The click came from an element that the switch deletes, such as
        # a row of Trees. Run in the slot of the anchor, which stays.
        with self.anchor:
            try:
                tree = folder_at(tree)
            except NoFolder as exc:
                ui.notify(str(exc), type="warning")
                return
            self._wanted = tree
            if tree != self.session.path:
                self._announce_opening(tree)
            async with self.switching:
                if self._wanted != tree:
                    # A later switch has shown its own text.
                    return
                await self._switch_to(tree)

    def _announce_opening(self, tree: Path) -> None:
        """Say at once that the window opens *tree*.

        A switch opens the new index first and waits for the refresh of
        the old tree to stop, so the screen would show nothing for as
        long as either takes. Keep the text from before the first
        announcement, so a switch that fails can show it again.
        """
        if self.status.text != self._switch_text:
            self._text_before_switch = self.status.text
        self._switch_text = f"Opening {tree.name or tree}..."
        self.status.set_text(self._switch_text)

    async def _switch_to(self, tree: Path) -> None:
        """Open *tree* in place of the tree open now. Hold the lock of a switch."""
        if tree == self.session.path:
            # The tree is open already. On the server, read it again.
            if self.remote_on:
                self.set_remote(False)
            return
        loop = asyncio.get_running_loop()
        try:
            session = await self.indexer.submit(loop, self._open_session, tree)
        except Exception as exc:
            # Put the text back first: a notice that fails must not keep
            # "Opening NAME..." on the screen.
            if self.status.text == self._switch_text:
                self.status.set_text(self._text_before_switch)
            ui.notify(f"Cannot open {tree}: {exc}", type="negative", multi_line=True)
            return
        await self.trees_view.stop_refresh()
        # A Refresh of the new tree can wait in its row for another program.
        # The refresh of the open tree does that work now.
        await self.trees_view.stop_refresh(tree)
        old, self.session = self.session, session
        await self.indexer.submit(loop, old.close)
        self._put_first(tree)
        self.remember()
        self._show_remote()
        ui.page_title(f"ish — {tree.name}")
        self._reset_views()
        if self.remote_on:
            self.set_remote(False)
        await self.load_filters()
        await self.open_index()

    def _reset_views(self) -> None:
        """Tell each view that the open tree changed, and wait for its index."""
        self._ready = self.stored = self.listed = False
        self.note = None
        self.missing = ""
        self._forget_views(tree=True)
        self.status.set_text(f"{sentence(index_words(Index.OPENING))}...")

    async def show_tree_again(self) -> None:
        """Read the index of the open tree again, and show it.

        Run in the slot of the anchor, because the action that asked for
        this can delete the element that holds its own slot.
        """
        with self.anchor:
            self._reset_views()
        await self.show_index_again()

    async def show_index_again(self) -> None:
        """Read the index of the open tree again, and keep the chat and the query.

        Call it when the views read another index of the tree meanwhile.
        """
        with self.anchor:
            await self.load_filters()
            await self.open_index()

    # ------------------------------------------------------------------
    # The command palette
    # ------------------------------------------------------------------

    def palette_actions(self) -> list[Action]:
        """Return each action of the palette, with the function the window uses.

        The trees come first, the tree open now first, then the server.
        The commands follow, then the searches of the side shown, the
        last one first.
        """
        actions = self._tree_actions()
        if self.servers or self.remote_on:
            on = self.remote_on
            actions.append(
                Action(
                    COMMANDS,
                    f"Search {side_words(None)}" if on else "Search the server",
                    lambda: self.set_remote(not self.remote_on),
                    "computer" if on else "dns",
                    words="switch side remote server machine",
                )
            )
        # The index of a server is the server's to refresh. Refresh on
        # the server reads its status again, and says so.
        refresh = (
            "Read the status of the server again"
            if self.remote_on
            else "Refresh this tree"
        )
        actions += [
            Action(
                COMMANDS,
                refresh,
                self.trees_view.refresh,
                "refresh",
                words="index update",
            ),
            Action(
                COMMANDS,
                "Add a tree...",
                self.trees_view.add_tree,
                "add",
                words="open folder path",
                focus=True,
            ),
            Action(
                COMMANDS,
                "Show the status of each tree",
                lambda: self.tabs.set_value("trees"),
                "monitor_heart",
                words="trees fresh health daemon watch",
            ),
            *self._panel_actions(),
            Action(
                COMMANDS,
                "Make the question field small"
                if self.chat_view.large
                else "Make the question field large",
                self._toggle_large,
                LARGE_ICONS[self.chat_view.large],
                detail=f"Also {LARGE_KEY} in Chat",
                words="chat input size",
                focus=True,
            ),
            # ctrl+n moves the mark in the palette, so its key shows as
            # the key of Chat.
            Action(
                COMMANDS,
                "New chat",
                self._new_chat,
                "add_comment",
                detail="Also ctrl+n in Chat",
                words="ask question",
                focus=True,
            ),
            *self.chat_view.chat_actions(),
        ]
        actions += [
            Action(
                COMMANDS,
                MODE_TITLES[mode],
                lambda m=mode: self.save_mode(m),
                theme.ICONS[mode],
                detail="In use" if mode == self.mode else "",
                words="theme mode",
            )
            for mode in theme.MODES
        ]
        actions += [
            Action(
                RECENT,
                query,
                lambda q=query: self._search_for(q),
                "history",
                focus=True,
                code=True,
            )
            for query in self.queries[:RECENT_QUERIES]
        ]
        return actions

    def _tree_actions(self) -> list[Action]:
        """Return an action for each tree of this machine, and for the server.

        The trees are those that Trees and the empty query of Search list:
        the trees opened last, then the trees that ``watch_trees`` names.
        """
        settings = self.server_settings
        watched = [Path(t).expanduser() for t in settings.watch_trees]
        actions = []
        shown = places.Place(settings.remote if self.remote_on else self.session.place)
        trees = places.listed(self.trees, watched)
        for row in places.rows(trees, self.servers, shown):
            place = row.place
            if place.host is not None:
                actions.append(
                    Action(
                        TREES,
                        place.name,
                        lambda url=place.key: self.set_remote(True, server=url),
                        "dns",
                        detail=row.detail(),
                        words="remote",
                        server=True,
                    )
                )
                continue
            actions.append(
                Action(
                    TREES,
                    place.name,
                    lambda p=place.path: self.open_tree(p),
                    "folder_open",
                    detail=row.detail(),
                )
            )
        return actions

    def _panel_actions(self) -> list[Action]:
        """Return the actions that hide or show each side panel of Chat."""
        view = self.chat_view
        actions = []
        for name, (thing, key, icon) in PANEL_ACTIONS.items():
            shown = view.panel_shown(name)
            actions.append(
                Action(
                    COMMANDS,
                    f"{'Hide' if shown else 'Show'} the {thing}",
                    lambda n=name: self._toggle_panel(n),
                    icon,
                    detail=f"Also {key} in Chat",
                    words="chat panel side",
                )
            )
        return actions

    def _toggle_panel(self, name: str) -> None:
        """Show Chat, and hide or show its side panel *name*, as its key does."""
        self.tabs.set_value("chat")
        self.chat_view.toggle_panel(name)

    def _toggle_large(self) -> None:
        """Show Chat, and switch the size of the question, as ``ctrl+g`` does."""
        self.tabs.set_value("chat")
        self.chat_view.toggle_large()
        self.focus_field()

    def _new_chat(self) -> None:
        """Show Chat, and start a chat again, as ``ctrl+n`` in Chat does."""
        self.tabs.set_value("chat")
        self.chat_view.start_chat()

    async def _search_for(self, query: str) -> None:
        """Show Search, and search *query* again, as a click on a recent one does."""
        self.tabs.set_value("search")
        self.focus_field()
        await self.search_view.use_query(query)

    # ------------------------------------------------------------------
    # Remote
    # ------------------------------------------------------------------

    @property
    def source(self) -> Session:
        """Return the session the views read: the server, or this machine."""
        if self.remote_on and self.remote is not None:
            return self.remote
        return self.session

    def _remote_session(self) -> "RemoteIsh":
        """Return the session of the server that ``remote`` names.

        Import it here, so a window of this machine alone never loads
        the client of a server.
        """
        from ish.interfaces.python.remote import RemoteIsh

        return RemoteIsh(self.server_settings)

    @property
    def servers(self) -> list[places.Place]:
        """Return each server that ``remote`` and ``remotes`` set."""
        return places.servers_of(self.session.settings)

    @property
    def server_settings(self) -> Settings:
        """Return the settings of this machine, with ``remote`` as the server chosen.

        The server that the person chose last stays, while the config
        still sets it. ``remote`` is empty when several servers are set
        and nobody chose one.
        """
        settings = self.session.settings
        if any(place.key == self.server for place in self.servers):
            return replace(settings, remote=self.server)
        return settings

    def choose_server(self, url: str) -> None:
        """Take the server at *url* as the one that the window reads and signs in to.

        On this machine, only the next change of the side reads it.
        """
        if url == self.server_settings.remote:
            return
        if self.remote_on:
            self.set_remote(True, server=url)
            return
        self._take_server(url)
        self.remember()
        self._show_remote()
        background_tasks.create(self.trees_view.show_server())

    def _take_server(self, url: str) -> None:
        """Keep *url* as the server chosen, and drop what is of the one before.

        A server holds types and labels of its own, so the filters of one
        would find nothing on the next.
        """
        self.server = url
        self.forget_remote()
        if self.remote_on:
            self.types, self.labels = [], []
        else:
            self._other_side = ([], [], self._other_side[2])

    def set_remote(self, on: bool, *, keep: bool = True, server: str = "") -> None:
        """Search the server when *on*, or this machine, and search again.

        *server* is the URL of the server, or "" for the one chosen. With
        several servers and none chosen, ask for one in the menu of the
        places.

        A chat starts again, because its history is of the other tree.
        With *keep*, remember the side, so the next window opens on it.
        The side the window reads already changes nothing, so its chat
        goes on, unless the client of the server is gone and the window
        builds it again.
        """
        if server and server != self.server_settings.remote:
            self._take_server(server)
        if on == self.remote_on and (self.remote is not None or not on):
            return
        if on and self.remote is None:
            if not self.server_settings.remote and self.servers:
                settings = self.session.settings
                why = named_servers.problem(settings.remote, settings.remotes)
                ui.notify(why, type="warning", multi_line=True)
                self.place_menu.open()
                return
            if not self.server_settings.remote:
                ui.notify(
                    "Name the server first: remote in Settings, or ISH_REMOTE.",
                    type="warning",
                    multi_line=True,
                )
                return
            try:
                self.remote = self._connect()
            except ChunkSourceError as exc:
                if self.remote_on:
                    ui.notify(
                        f"The window reads this machine. {exc}",
                        type="negative",
                        multi_line=True,
                    )
                if needs_login(exc):
                    self.ask_sign_in()
                elif not self.remote_on:
                    ui.notify(str(exc), type="negative", multi_line=True)
                if not self.remote_on:
                    return
                # The window is on the server with no client. Read this
                # machine, and keep the side the person chose for the next
                # window.
                on, keep = False, False
        if on != self.remote_on:
            # Show the filters and the queries of the other side, and keep
            # those of this one.
            shown = (list(self.types), list(self.labels), list(self.queries))
            self.types, self.labels, self.queries = self._other_side
            self._other_side = shown
            for name, field in self._filter_fields:
                field.set_options(list(getattr(self, name)))
        self.remote_on = on
        self._forget_views(tree=False)
        self._show_remote()
        self.search_view.show_chips()
        if keep:
            self.remember()
        search = self.search_view
        background_tasks.create(search.search_now(search.query.value or ""))
        background_tasks.create(self.trees_view.show_tree_status())
        background_tasks.create(self.trees_view.show_server())

    def forget_remote(self) -> None:
        """Drop the client of the server, so the next read builds one again.

        The client holds the login token it was built with, so a sign-in
        or a sign-out drops it.
        """
        self.remote = None

    def _forget_views(self, *, tree: bool) -> None:
        """Tell each view that the *tree* changed, or the side when not *tree*."""
        for view in self._views:
            view.forget(tree=tree)

    def _show_remote(self) -> None:
        """Show the side the views read, and name its tree or its server.

        The body carries ``ish-remote`` while the views read a server, so
        a marked row takes the accent of the server.
        """
        remote = self.remote if self.remote_on else None
        if remote is not None:
            name = name_of_server(self.server_settings)
            self.search_view.show_side(name)
            self.side_button.props("icon=dns")
            self.side_button.classes(remove="ish-local", add="ish-server")
            does = f"Reading {name}. Click to read {side_words(None)}."
            tip(self.side_button, does, name=f"Search {side_words(None)}")
            ui.query("body").classes(add="ish-remote")
            self.place.set_text(name)
            self.place_tip.set_text(name)
        else:
            self.search_view.show_side(None)
            self.side_button.props("icon=computer")
            self.side_button.classes(remove="ish-server", add="ish-local")
            does = f"Reading {side_words(None)}. Click to read the server."
            tip(self.side_button, does, name="Search the server")
            ui.query("body").classes(remove="ish-remote")
            shown = short_path(self.session.path)
            self.place.set_text(cut_left(shown, PLACE_CELLS))
            self.place_tip.set_text(str(self.session.path))
        self._show_places()

    def _show_places(self) -> None:
        """Fill the menu of the tree: the picker, the trees opened last, a path."""
        self.place_menu.clear()
        with self.place_menu:
            if self.native:
                ui.menu_item("Browse...", on_click=self.trees_view.browse).mark(
                    "place-browse"
                )
            for tree in self.trees:
                if not self.remote_on and tree == str(self.session.path):
                    continue
                ui.menu_item(
                    cut_left(short_path(Path(tree)), PLACE_CELLS * 2),
                    on_click=lambda t=tree: self.open_tree(Path(t)),
                ).mark("place-tree")
            ui.menu_item("Open a path...", on_click=self._ask_path).mark("place-path")
            # The button of the side reads the only server.
            for place in self.servers if len(self.servers) > 1 else ():
                if self.remote_on and place.key == self.server_settings.remote:
                    continue
                ui.menu_item(
                    place.name,
                    on_click=lambda url=place.key: self.set_remote(True, server=url),
                ).mark("place-server")

    def _ask_path(self) -> None:
        """Show Trees, and ask there for the path of a tree."""
        self.tabs.set_value("trees")
        self.trees_view.add_tree()

    # ------------------------------------------------------------------
    # Settings and theme
    # ------------------------------------------------------------------

    def cycle_mode(self) -> None:
        """Change to the next mode of the theme, and keep it in the config file."""
        self.save_mode(theme.next_mode(self.mode))

    def show_mode(self, mode: str) -> None:
        """Show the theme in *mode*, and the icon of the mode on the toggle."""
        self.mode = mode
        self._dark.set_value(theme.dark_of(mode, self.desktop_dark))
        self.toggle.props(f"icon={theme.ICONS.get(mode, theme.ICONS['system'])}")
        self.settings_view.show_value("gui_theme", mode)

    def _view_changed(self, event: Any) -> None:
        """Keep the view the person opened, so the next window opens on it.

        The tabs report their first value as the window opens, which is
        no choice of the person, so it is not written. The Setup flow is
        no view to open on, so it is not written either.
        """
        shown = event.value
        self._show_rail()
        if shown == SETUP:
            background_tasks.create(self.setup_view.show_setup())
            return
        if shown == "trees":
            self.trees_view.opened()
        if shown == self.view:
            return
        self.view = shown
        self.remember()

    def open_settings(self) -> None:
        """Show Settings, which the gear of the rail opens."""
        self.tabs.set_value(SETTINGS)

    def open_setup(self) -> None:
        """Show the Setup flow on its own, until the person is done with it."""
        self.tabs.set_value(SETUP)

    def choose_model(self) -> None:
        """Show the step of the Setup flow that sets the language model."""
        self.setup_view.wanted = setups.ANSWERS
        self.open_setup()

    def use_model(self, written: Settings) -> None:
        """Answer with the language model of *written* from the next question on.

        The sessions that are open take it, of the tree and of the server.
        """
        for session in (self.session, self.remote):
            if session is not None:
                session.settings = setups.with_answers(session.settings, written)
        if self.session.settings.language_model:
            self.chat_view.model_set()

    def close_setup(self) -> None:
        """Leave the Setup flow for the view it opened from."""
        self.first_run = False
        self.tabs.set_value(self.view)
        # The state then exists, so the next window opens on the view.
        self.remember()

    def _show_rail(self) -> None:
        """Show the rail unless the person hid it or the Setup flow shows.

        Mark the gear while Settings shows, as the rail marks a place.
        The setup of the first start hides the status line too, because
        no tree is set up to show.
        """
        shown = self.tabs.value
        self.rail.set_visibility(self.sidebar and shown != SETUP)
        # The tabs report their first value before the footer exists.
        if self.footer is not None:
            self.footer.set_value(not (shown == SETUP and self.first_run))
            for name, bar in self.key_bars.items():
                bar.box.set_visibility(shown == name)
            self._scope_found(shown == "search")
        if shown == SETTINGS:
            self.gear.classes(add="ish-active")
        else:
            self.gear.classes(remove="ish-active")

    def show_found(self, text: str) -> None:
        """Show *text*, what the search found, in the status line of Search.

        A search can end while another view shows. Its text then waits, and
        the step before it, such as the open of the index, still goes.
        """
        self._found_text = text
        self.status.set_text(text if self.tabs.value == "search" else "")

    def _scope_found(self, searching: bool) -> None:
        """Show what the search found with Search alone, and keep any other text."""
        if searching:
            if not self.status.text:
                self.status.set_text(self._found_text)
        elif self.status.text == self._found_text:
            self.status.set_text("")

    def show_fresh(self, fresh: Pill) -> None:
        """Show in the status line how fresh the index of the open tree is.

        A tick gives the same freshness most of the time, and draws nothing.
        """
        if fresh == self._fresh_shown:
            return
        self._fresh_shown = fresh
        self.fresh.clear()
        self.fresh.classes(replace=f"ish-pill shrink-0 ish-level-{fresh.level}")
        with self.fresh:
            ui.icon("circle").classes(f"ish-dot ish-level-{fresh.level}")
            ui.label(fresh.label).classes("ish-pill-text").mark("fresh-label")

    def remember_tree(self, tree: Path) -> None:
        """Put *tree* first in the trees opened last, and remember it.

        The window calls this when the person builds an index. A tree
        that the list holds already keeps its place, and nothing changes.
        """
        if str(tree) in self.trees:
            return
        self._put_first(tree)
        self.remember()
        self._show_places()

    def _put_first(self, tree: Path) -> None:
        """Put *tree* first in the trees opened last."""
        first = [str(tree), *[t for t in self.trees if t != str(tree)]]
        self._change_trees(places.remember, tree, first[:RECENT_TREES])

    def _change_trees(
        self, change: Callable[..., list[str]], what: Any, otherwise: list[str]
    ) -> None:
        """Take the trees that *change* gives for *what*, or else *otherwise*.

        A state directory that takes no file is a log line here, because
        ``remember()`` tells the person.
        """
        try:
            self.trees = change(what, self._trees_path)
        except OSError as exc:
            log.debug("Cannot write the trees opened last: %s", exc)
            self.trees = otherwise

    def forget_tree(self, tree: Path) -> None:
        """Drop *tree* from the trees opened last, and remember it."""
        others = [t for t in self.trees if t != str(tree)]
        self._change_trees(places.forget, tree, others)
        self.remember()
        self._show_places()

    def show_option(self, name: str, value: Any) -> None:
        """Show *value* of option *name* in Settings, as the config file holds it."""
        self.settings_view.show_option(name, value)

    def toggle_sidebar(self) -> None:
        """Show or hide the rail of the places, and remember it."""
        self.sidebar = not self.sidebar
        self._show_rail()
        self.remember()

    def remember(self) -> None:
        """Write what the window shows to its state, or say why it cannot."""
        local, remote = (self._other_side, (self.types, self.labels, self.queries))
        if not self.remote_on:
            local, remote = remote, local
        self.state = gui_state.State(
            view=self.view,
            sidebar=self.sidebar,
            remote=self.remote_on,
            server=self.server,
            types=list(local[0]),
            labels=list(local[1]),
            remote_types=list(remote[0]),
            remote_labels=list(remote[1]),
            trees=list(self.trees),
            queries=list(local[2]),
            remote_queries=list(remote[2]),
            launcher_offered=self._launcher_offered,
        )
        try:
            gui_state.save(self._state_path, self.state)
        except OSError as exc:
            ui.notify(
                f"Cannot remember the window: {exc}", type="warning", multi_line=True
            )

    def show_scheme(self, name: str) -> None:
        """Show the window in color scheme *name*."""
        self.scheme = name
        every = " ".join(theme.scheme_class(n) for n in theme.SCHEMES)
        ui.query("body").classes(remove=every, add=theme.scheme_class(name))
        self.settings_view.show_value("gui_scheme", name)

    def show_code_style(self, name: str) -> None:
        """Show code in Pygments style *name*, or in that of the scheme when empty.

        Add the colors of a style the first time it shows on the page.
        A reload or a second tab is a page of its own, and gets them
        too. Leave out a name Pygments does not know, so a typed name
        cannot break the page.
        """
        ui.query("body").classes(remove=theme.style_class(self.code_style))
        self.code_style = name
        if name in theme.CODE_STYLES:
            styled = self._styled.setdefault(ui.context.client, set())
            if name not in styled:
                ui.add_css(theme.code_css(name))
                styled.add(name)
            ui.query("body").classes(add=theme.style_class(name))
        self.settings_view.show_value("gui_code_style", name)

    def save_mode(self, mode: str) -> None:
        """Show the theme in *mode*, and write it to the config file."""
        self.show_mode(mode)
        self.save_option("gui_theme", mode)

    def save_option(self, name: str, value: Any) -> bool:
        """Write option *name* to the config file, and show it in Settings.

        A view keeps a choice of the person this way, as the toggle of
        the theme does. Say why when the file cannot take it, and return
        False then.
        """
        try:
            held = config.write(self.config_path, name, value)
        except ConfigError as exc:
            ui.notify(str(exc), type="negative", multi_line=True)
            return False
        self.settings_view.show_value(name, held)
        return True

    def show_chat_panel(self, name: str, shown: bool) -> None:
        """Show or hide the side panel of Chat that option *name* keeps."""
        self.chat_view.show_panel(name, shown)

    def show_keymap(self, name: str, value: str) -> None:
        """Use *value* of the keymap option *name* in the question of Chat."""
        self.chat_view.take_keymap(name, value)

    async def ask_in_chat(self, question: str) -> None:
        """Show Chat, and ask *question* there, as a question.

        The text never reads as a command.
        """
        self.tabs.set_value("chat")
        await self.chat_view.ask_text(question)


def close_windows(children: Callable[[], list[Any]] | None = None) -> None:
    """Stop each process this one started, the window of pywebview among them."""
    for child in (children or multiprocessing.active_children)():
        child.terminate()
        child.join(timeout=2)


def _page_copy(text: str) -> None:
    """Put *text* on the clipboard through the Clipboard API of the page."""
    ui.clipboard.write(text)


def _say_copied(what: str) -> None:
    """Say that *what* is on the clipboard."""
    ui.notify(copied(what), timeout=COPIED_MS)


def page_may_copy(environ: Mapping[str, str] = os.environ) -> bool:
    """Return True when the page of a window of pywebview may copy for itself.

    A GTK window on X11 copied through its page with no fault. A Qt
    window ends when its page copies, and so did a GTK window on Sway.
    """
    return environ.get("PYWEBVIEW_GUI") == "gtk" and not environ.get("WAYLAND_DISPLAY")


def _not_copied(slot: Any, error: Exception) -> None:
    """Say in *slot* why the copy failed."""
    log.warning("Could not copy: %s", error)
    with slot:
        ui.notify(f"Could not copy: {error}", type="negative", multi_line=True)


def _load_settings(path: Path) -> Any:
    """Return the settings of the tree at *path*, read again from the files."""
    return _open_session(path).settings


def _login_desk(settings: Any) -> Any:
    """Return the sign-in of the server that the settings name."""
    return bootstrap.build_login(settings)


def _open_session(tree: Path) -> Any:
    """Return a session of *tree*, with the settings its config files give."""
    from ish.interfaces.python.api import Ish

    return Ish(tree)


async def _system_folder(start: Path) -> Path | None:
    """Return the folder the person chose in the folder picker of the system.

    Return None when the person cancels, or when the window has no
    picker, as a tab of a browser has not.
    """
    from nicegui import app as nicegui_app

    window = nicegui_app.native.main_window
    if window is None:
        return None
    # A window exists only where pywebview is installed.
    import webview

    # NiceGUI declares the proxy twice, and one of the two has no dialog,
    # so a type checker cannot see the method the running window has.
    dialog = getattr(window, "create_file_dialog")  # noqa: B009
    chosen = await dialog(webview.FileDialog.FOLDER, directory=str(start))
    return Path(chosen[0]) if chosen else None


# The variable that keeps the working directory out of the path of Python.
SAFE_PATH = "PYTHONSAFEPATH"


def _guard_children() -> Callable[[], None]:
    """Let no Python child process run a module of the working directory.

    NiceGUI starts the process of the window, and multiprocessing its
    resource tracker, with ``python -c``. That looks for each module in
    the working directory first, which is often the tree. Return a
    function that ends the guard, so a terminal or an editor that the
    window opens does not inherit it.
    """
    if os.environ.get(SAFE_PATH):
        return lambda: None
    os.environ[SAFE_PATH] = "1"

    def end() -> None:
        os.environ.pop(SAFE_PATH, None)

    return end


def _listens() -> bool:
    """Return True once the server of the window accepts a connection."""
    from nicegui.server import Server

    return Server.instance.started


def _still_serves(_record: logging.LogRecord) -> bool:
    """Return True unless a second ctrl+c ended the server of the window at once.

    The server then cancels each task that runs, and logs a traceback for it.
    """
    from nicegui.server import Server

    server = getattr(Server, "instance", None)
    return server is None or not server.force_exit


def run(
    session: Any, *, config_path: Path, native: bool, port: int | None = None
) -> None:
    """Show the window of *session* until the person closes it.

    With *native*, show a desktop window. Otherwise open a tab of the web
    browser of this machine, and write its address on the terminal. Either
    way, listen on the loopback address alone, on *port*, or on the first
    free port when it is None, so a second window finds one too. Answer
    that window alone, because a page of another site in the browser
    reaches the loopback address too.
    """
    from nicegui import app as served
    from nicegui import native as natively

    window = Window(
        session,
        config_path=config_path,
        desktop_dark=theme.desktop_prefers_dark(),
        native=native,
    )

    # Close the window when the server stops. The server ends the process
    # by its stop signal, which skips the exit hooks that would close it.
    # NiceGUI hands a hook of one parameter the app, so it gets none.
    def close() -> None:
        # A model can work in a process of its own, and nobody reads it now.
        window.chat_view.close()
        close_windows()

    served.on_shutdown(close)
    port = port or natively.find_open_port()
    served.add_middleware(OwnWindowOnly, port=port)
    # NiceGUI starts its processes before it calls a startup hook.
    end_guard = _guard_children()
    served.on_startup(end_guard)
    if not native:
        # Some versions of NiceGUI await a hook only when it is a coroutine
        # function, and drop the coroutine that a lambda returns.
        async def say() -> None:
            await announce(port, _listens)

        served.on_startup(say)
    errors = logging.getLogger("uvicorn.error")
    errors.addFilter(_still_serves)
    try:
        # The server ends in order on SIGTERM, and runs ``close()``.
        with hangup_terminates():
            ui.run(
                window.build,
                title=f"ish — {session.path.name}",
                favicon=ICON,
                dark=theme.dark_of(window.mode, window.desktop_dark),
                native=native,
                host=HOST,
                port=port,
                reload=False,
                show_welcome_message=False,
                window_size=(1280, 800) if native else None,
            )
    finally:
        errors.removeFilter(_still_serves)
        end_guard()

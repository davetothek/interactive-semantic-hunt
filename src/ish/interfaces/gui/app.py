"""The window of ``ish gui``: the views of one tree, on the ``Ish`` session.

The icon bar on the left changes the view: Search, Chat, Trees, Service,
Setup, Health, and Settings. Each view keeps its state while another one
shows. The window
runs in the same process as the session and serves no port to another
machine.

A search runs on one daemon thread, as in the TUI, with a generation
stamp on each query, so a keystroke never waits behind a query nobody
wants. The index opens on a thread of its own. Until it is up to date, a
query is answered from what the index already holds.
"""

import asyncio
import json
import logging
import multiprocessing
import os
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import Field
from pathlib import Path
from typing import Any

from nicegui import background_tasks, ui
from pygments import highlight
from pygments.formatters.html import HtmlFormatter
from pygments.lexers import get_lexer_by_name
from pygments.lexers.special import TextLexer
from pygments.util import ClassNotFound

from ish.application.chat import NothingToRead
from ish.application.filters import parse_query
from ish.application.ports.chat_store import StoredChat
from ish.application.ports.chunk_source import ChunkSourceError
from ish.application.ports.language_model import LanguageModelError
from ish.application.preview import load_text
from ish.application.progress import Progress
from ish.domain.chunk import Chunk
from ish.domain.match import Match
from ish.interfaces import chat_log, doctor, editor, heartbeat, launcher, updates
from ish.interfaces import install as installs
from ish.interfaces import service as services
from ish.interfaces import setup as setups
from ish.interfaces.busy import STEP_LOG_SECONDS, StepLog
from ish.interfaces.conversation import Conversation
from ish.interfaces.copies import opening
from ish.interfaces.format import LEXERS, display_path, preview_title, symbol_of
from ish.interfaces.gui import config, theme
from ish.interfaces.gui import state as gui_state
from ish.interfaces.icons import ICON
from ish.interfaces.worker import DaemonWorker
from ish.settings import SECTIONS, WINDOW, ConfigError

log = logging.getLogger("ish.gui")


VIEWS = (
    ("search", "search", "Search"),
    ("chat", "forum", "Chat"),
    ("trees", "account_tree", "Trees"),
    ("service", "dns", "Service"),
    ("setup", "download", "Setup"),
    ("health", "monitor_heart", "Health"),
    ("settings", "settings", "Settings"),
)

# Options the window applies at once. Every other option applies when
# the window opens the tree again.
LIVE = (
    "gui_theme",
    "gui_scheme",
    "gui_code_style",
    "editor",
)

NAMES = tuple(name for name, _icon, _label in VIEWS)

# The title of a section of the Settings view, where its name in the help
# of the command line does not read well alone.
TITLES = {WINDOW: "Window"}

# The choices of an option whose values the settings cannot list.
CHOICES = {"gui_code_style": ["", *theme.CODE_STYLES]}

# The Markdown of an answer. ``code-friendly`` reads no underscore as
# emphasis, because a name such as ``IR_ISATR_AHT`` holds several.
MARKDOWN = ["fenced-code-blocks", "tables", "code-friendly", "cuddled-lists"]

# The buttons of the Service view, in the order they show.
SERVICE_ACTIONS = ("install", "uninstall", "start", "stop", "restart")

# How often the Service view reads the service again while it shows.
SERVICE_SECONDS = 3.0

# The icon of each level of a check of Health.
# The icon of a target of the Setup view, by whether it is installed and
# whether it is current and in use.
SETUP_ICONS = {
    (True, True): "check_circle",
    (True, False): "update",
    (False, True): "radio_button_unchecked",
    (False, False): "radio_button_unchecked",
}

HEALTH_ICONS = {
    doctor.OK: "check_circle",
    doctor.WARN: "warning",
    doctor.FAIL: "error",
    doctor.INFO: "info",
}

# The label of each filter field.
FILTER_LABELS = {"types": "Type", "labels": "Label"}

# Keep the end of the chat in view. The box that scrolls is the column of
# the messages or a box above it, as the layout of the browser makes it.
# It remembers at each scroll whether the person is at the end, before a
# reply grows, because growing text moves the end away and scrolls nothing.
FOLLOW_SCRIPT = """
requestAnimationFrame(() => {
  let e = getHtmlElement(ID);
  while (e && e.scrollHeight <= e.clientHeight + 1) e = e.parentElement;
  if (!e) return;
  if (!e.dataset.ishFollow) {
    e.dataset.ishFollow = "yes";
    e.addEventListener("scroll", () => {
      const away = e.scrollHeight - e.scrollTop - e.clientHeight > 40;
      e.dataset.ishFollow = away ? "no" : "yes";
    });
  }
  if (ALWAYS || e.dataset.ishFollow === "yes") e.scrollTop = e.scrollHeight;
});
"""

# How many trees the Trees view offers to open again.
RECENT_TREES = 8

PLACEHOLDER = "Search, or narrow with lang:cpp type:doc under:/src/"


def code_html(code: str, language: str, start_line: int) -> str:
    """Return *code* as highlighted HTML, its lines numbered from *start_line*.

    Highlight in the language of the chunk, or as plain text when
    Pygments knows no lexer of that name. The colors come from the CSS
    of the theme, so the HTML is the same in both modes.
    """
    try:
        lexer = get_lexer_by_name(LEXERS.get(language, language) or "text")
    except ClassNotFound:
        lexer = TextLexer()
    formatter = HtmlFormatter(
        linenos="inline", linenostart=start_line, cssclass=theme.CODE_CLASS
    )
    return highlight(code, lexer, formatter)


class Window:
    """Build the views of one tree, and answer what the person does in them."""

    def __init__(
        self,
        session: Any,
        *,
        config_path: Path,
        start: Callable[..., None] = editor.start,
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
        self.session = session
        settings = session.settings
        self.config_path = config_path
        self.mode = settings.gui_theme
        self.scheme = settings.gui_scheme
        # What the window last showed, which the config does not hold.
        self._state_path = state_path or gui_state.default_path()
        self.state = gui_state.load(self._state_path)
        self._checked = False
        self._launcher_offered = self.state.launcher_offered
        if settings.gui_view in NAMES:
            self.view = settings.gui_view
        else:
            self.view = self.state.view if self.state.view in NAMES else "search"
        # A first window, with no state and no config of the user, opens
        # on the steps that set ish up.
        if first_run is None:
            first_run = not self._state_path.exists() and not config_path.exists()
        if first_run:
            self.view = "setup"
        self.sidebar = self.state.sidebar
        self.code_style = settings.gui_code_style
        # The code styles whose colors the page holds already.
        self._styled: set[str] = set()
        # What the desktop prefers, for the system mode.
        self.desktop_dark = desktop_dark
        self.editor = settings.editor
        self.limit = settings.tui_limit
        delay = settings.tui_debounce_ms if debounce_ms is None else debounce_ms
        self.debounce = delay / 1000
        self._start = start
        self._searcher = DaemonWorker("ish-gui-search")
        self._indexer = DaemonWorker("ish-gui-index")
        self._asker = DaemonWorker("ish-gui-ask")
        # The types and labels come on a thread of their own, so they
        # never wait behind an index run.
        self._lister = DaemonWorker("ish-gui-filters")
        # Which query is the current one. A thread asks, because a
        # query handed to it cannot be called back.
        self._generation = 0
        # Whether the stored index is readable, and whether it is up to date.
        self._stored = False
        self._ready = False
        # The text of a partial answer, from the sources beside a tree
        # with no index. Each local search shows it.
        self._note: str | None = None
        self.results: list[Match] = []
        self.selected = -1
        self._rows: list[Any] = []
        # The chat of the Chat view, made at its first question.
        self.conversation: Conversation | None = None
        # The session of the server, built the first time Remote turns on.
        self._connect = connect or self._remote_session
        self._remote: Any = None
        self.remote_on = False
        self._remote_at_start = self.state.remote
        # The types and labels chosen in the filters, shared by the views.
        # Each side keeps its own, and these are those of the side shown.
        self.types: list[str] = list(self.state.types)
        self.labels: list[str] = list(self.state.labels)
        self._other_side = (
            list(self.state.remote_types),
            list(self.state.remote_labels),
        )
        self._listing = False
        self._doctor = checks or doctor.run
        self._services = service_manager or services.manager()
        self._make_launcher = make_launcher or launcher.install_for
        self._make_login = make_login or _login_desk
        self._launcher_at = launcher_at or launcher.placed
        self._open_session = open_session or _open_session
        self._choose_folder = choose_folder or _system_folder
        # The targets of ish install, for the tree the window shows.
        self._targets = install_targets or installs.targets
        # What the last install or removal of each target said.
        self._setup_said: dict[str, list[str]] = {}
        # A newer ish, asked of PyPI on a thread of its own, so a slow
        # network holds back no other view.
        self._find_update = find_update or (
            lambda: updates.available(settings.check_updates)
        )
        self._apply_update = apply_update or updates.apply
        self._updater = DaemonWorker("ish-gui-update")
        # The command that fixes a finding of Health, on a thread of its
        # own, because an index or an update takes minutes.
        self._repair = repair or doctor.repair
        self._repairer = DaemonWorker("ish-gui-repair")
        self.update: updates.Update | None = None
        # The steps of ish setup, which write to the config of the user,
        # and the settings they read, read again after each step.
        self._steps = (
            list(setup_steps)
            if setup_steps is not None
            else setups.steps(path=config_path)
        )
        self._load = load or (lambda: _load_settings(session.path))
        self.native = native
        self.trees = [t for t in self.state.trees if t != str(session.path)]
        self.trees.insert(0, str(session.path))
        del self.trees[RECENT_TREES:]
        self._filter_fields: list[Any] = []

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------

    def build(self) -> None:
        """Build the page. NiceGUI calls this for each window it opens."""
        ui.add_css(theme.css())
        self._widgets: dict[str, Any] = {}
        self.show_scheme(self.scheme)
        self.show_code_style(self.code_style)
        self._dark = ui.dark_mode(theme.dark_of(self.mode, self.desktop_dark))
        ui.query(".nicegui-content").classes("p-0")
        with ui.row().classes("w-full no-wrap gap-0 ish-main"):
            with (
                ui.tabs(on_change=self._view_changed)
                .props("vertical")
                .classes("ish-panel h-full shrink-0")
                .mark("views") as self.tabs
            ):
                for name, icon, label in VIEWS:
                    with ui.tab(name, label="", icon=icon):
                        ui.tooltip(label)
            with (
                ui.tab_panels(self.tabs, value=self.view)
                .classes("grow h-full min-w-0")
                .props("animated=false")
            ):
                with ui.tab_panel("search").classes("h-full ish-view"):
                    self._search_view()
                with ui.tab_panel("chat").classes("h-full ish-view"):
                    self._chat_view()
                with ui.tab_panel("trees").classes("h-full overflow-auto"):
                    self._trees_view()
                with ui.tab_panel("service").classes("h-full overflow-auto"):
                    self._service_view()
                with ui.tab_panel("setup").classes("h-full overflow-auto"):
                    self._setup_view()
                with ui.tab_panel("health").classes("h-full overflow-auto"):
                    self._health_view()
                with ui.tab_panel("settings").classes("h-full overflow-auto"):
                    self._settings_view()
        self.tabs.set_visibility(self.sidebar)
        with ui.footer().classes("ish-panel py-0 px-3 items-center"):
            (
                ui.button(icon="menu", on_click=self.toggle_sidebar)
                .props("flat dense round")
                .tooltip("Show or hide the views")
                .mark("sidebar")
            )
            self.remote_button = (
                ui.button(on_click=self.toggle_remote)
                .props("flat dense round")
                .tooltip("Search this machine, or the server that remote names")
                .mark("remote")
            )
            # The tree the views read, and a menu that opens another.
            with (
                ui.button()
                .props("flat dense no-caps")
                .classes("ish-line")
                .style("max-width: 40%")
                .mark("place") as self.place
            ):
                self.place_menu = ui.menu().mark("places")
            self.status = (
                ui.label("Opening the index...")
                .classes("ish-muted grow")
                .mark("status")
            )
            # Shown only when a newer ish is out.
            self.update_button = (
                ui.button(icon="upgrade", on_click=self.offer_update)
                .props("flat dense no-caps")
                .mark("update")
            )
            self.update_button.set_visibility(False)
            self.toggle = (
                ui.button(
                    icon=theme.ICONS.get(self.mode, theme.ICONS["system"]),
                    on_click=self.cycle_mode,
                )
                .props("flat dense round")
                .tooltip("Theme: system, dark, light")
                .mark("theme")
            )
        self._show_remote()
        if self._remote_at_start:
            self.set_remote(True, keep=False)
        # Fetch the types and labels behind the window once. A picker
        # fetches them again each time it opens.
        ui.timer(0, self.load_filters, once=True)
        ui.timer(0, self.open_index, once=True)
        ui.timer(1, self.offer_launcher, once=True)
        ui.timer(0, self.show_server, once=True)
        ui.timer(0, self.look_for_update, once=True)
        # A window that opens on the Setup view reports no change of view.
        ui.timer(0, self.show_setup, once=True)

    def _search_view(self) -> None:
        self.query = (
            ui.input(placeholder=PLACEHOLDER, on_change=lambda e: self.search(e.value))
            .props("outlined dense autofocus clearable")
            .classes("w-full")
            .mark("query")
        )
        self.query.on("keydown.down", lambda: self.move(1))
        self.query.on("keydown.up", lambda: self.move(-1))
        self.query.on("keydown.enter", self.open_selected)
        self.query.on("keydown.tab.prevent", self.complete)
        self._filters_row("search")
        with ui.splitter(value=40).classes("w-full grow") as split:
            with split.before:
                self.listing = ui.column().classes("w-full gap-0").mark("results")
            with split.after:
                with ui.row().classes("w-full items-center px-2"):
                    self.preview_title = (
                        ui.label("").classes("grow ish-muted").mark("title")
                    )
                    ui.button("Open in editor", on_click=self.open_selected).props(
                        "flat dense no-caps"
                    )
                    ui.button("Copy path", on_click=self.copy_path).props(
                        "flat dense no-caps"
                    )
                self.preview = ui.html("").classes("w-full px-2").mark("preview")

    def _chat_view(self) -> None:
        with ui.splitter(value=68).classes("w-full h-full") as split:
            with split.before, ui.column().classes("w-full h-full no-wrap pr-2"):
                self.messages = (
                    ui.column()
                    .classes("w-full grow overflow-auto ish-chat pr-3")
                    .mark("messages")
                )
                with ui.row().classes("w-full items-center no-wrap"):
                    self.question = (
                        ui.input(placeholder="Ask a question about the tree...")
                        .props("outlined dense")
                        .classes("grow")
                        .mark("question")
                    )
                    self.question.on("keydown.enter", self.ask)
                    ui.button("Ask", on_click=self.ask).props("no-caps")
                    ui.button(icon="add", on_click=self.new_chat).props(
                        "flat round"
                    ).tooltip("New chat").mark("new-chat")
                    ui.button(icon="history", on_click=self.show_kept).props(
                        "flat round"
                    ).tooltip("Kept chats").mark("kept-chats")
                self._filters_row("chat")
            with (
                split.after,
                ui.column().classes("w-full h-full no-wrap pl-2 gap-1 ish-sidebar"),
            ):
                # The list folds away, and the preview follows it at once.
                with (
                    ui.expansion("Sources", value=True)
                    .classes("w-full ish-source-box")
                    .props("dense header-class=text-lg")
                    .mark("sources-box") as self.source_box
                ):
                    self.source_list = (
                        ui.column()
                        .classes("w-full gap-0 ish-source-list")
                        .mark("sources")
                    )
                with ui.row().classes("w-full items-center no-wrap"):
                    self.source_title = (
                        ui.label("")
                        .classes("grow min-w-0 ish-muted ish-line")
                        .mark("source-title")
                    )
                    # Always there, so showing a source moves nothing.
                    self.source_open = (
                        ui.button("Open", on_click=self._open_source)
                        .props("flat dense no-caps disable")
                        .classes("shrink-0")
                        .mark("open-source")
                    )
                self.source_preview = (
                    ui.html("")
                    .classes("w-full ish-source-preview")
                    .mark("source-preview")
                )
        self._source: Chunk | None = None
        # The text of each source the sidebar lists. A server keeps the
        # texts of the last answer alone, so a source of an earlier answer
        # would have none when the person opens it.
        self._source_texts: dict[Chunk, str] = {}

    def _filters_row(self, view: str) -> None:
        """Add the type and label filters, which every view shares."""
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
        await self.search_now(self.query.value or "")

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
            field.props(f"label='{FILTER_LABELS[name]} · refreshing'")
        try:
            names = await self._lister.submit(loop, self._filter_names)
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
            if self.remote_on:
                # The server answers with the kind and its entries.
                entries = json.loads(self._remote.listing(name))["entries"]
            else:
                entries = self.session.listing(name, stored=True)
            names[name] = [str(entry["name"]) for entry in entries]
        return names

    def _trees_view(self) -> None:
        self.tree_title = ui.label(str(self.session.path)).classes("text-lg")
        self.tree_status = ui.column().classes("w-full").mark("tree")
        ui.button("Refresh", icon="refresh", on_click=self.refresh).props("no-caps")
        ui.separator()
        ui.label("Open a tree").classes("text-lg")
        with ui.row().classes("w-full items-center no-wrap"):
            self.tree_path = (
                ui.input(placeholder="A folder on this machine")
                .props("outlined dense")
                .classes("grow")
                .mark("tree-path")
            )
            self.tree_path.on("keydown.enter", self._open_typed)
            ui.button("Open", on_click=self._open_typed).props("no-caps").mark(
                "open-tree"
            )
            if self.native:
                ui.button("Browse...", icon="folder_open", on_click=self.browse).props(
                    "no-caps"
                ).mark("browse")
        ui.label("Recent").classes("ish-muted")
        self.recent = ui.column().classes("w-full gap-0").mark("recent")
        self._show_recent()
        ui.separator()
        ui.label("Server").classes("text-lg")
        self.server_state = ui.label("").classes("ish-muted").mark("server-state")
        self.server_buttons = ui.row().classes("gap-2")
        with self.server_buttons:
            ui.button("Sign in", icon="login", on_click=self.sign_in).props(
                "no-caps outline"
            ).mark("server-sign-in")
            ui.button("Sign out", icon="logout", on_click=self.sign_out).props(
                "no-caps outline"
            ).mark("server-sign-out")

    def _service_view(self) -> None:
        self._service_buttons: dict[str, Any] = {}
        with ui.column().classes("w-full max-w-4xl mx-auto gap-3"):
            with ui.row().classes("w-full items-center no-wrap"):
                ui.label("Service").classes("text-xl grow")
                self.service_state = ui.label("").mark("service-state")
            ui.label(
                "ish serve keeps the trees below current, and starts at login "
                "as a service of the user."
            ).classes("ish-muted text-sm")
            with ui.row().classes("gap-2"):
                for action in SERVICE_ACTIONS:
                    self._service_buttons[action] = (
                        ui.button(
                            action.capitalize(),
                            on_click=lambda a=action: self.service_action(a),
                        )
                        .props("no-caps outline")
                        .mark(f"service-{action}")
                    )
            ui.label("Trees it keeps current").classes("text-lg")
            self.served_list = ui.column().classes("w-full gap-0").mark("served")
            with ui.row().classes("w-full items-center no-wrap"):
                self.serve_path = (
                    ui.input(placeholder="A folder to keep current")
                    .props("outlined dense")
                    .classes("grow")
                    .mark("serve-path")
                )
                self.serve_path.on("keydown.enter", self._serve_typed)
                ui.button("Add", on_click=self._serve_typed).props("no-caps").mark(
                    "serve-add"
                )
                ui.button(
                    "Add this tree",
                    on_click=lambda: self.change_served(add=[str(self.session.path)]),
                ).props("no-caps outline").mark("serve-this")
                if self.native:
                    ui.button(
                        "Browse...", icon="folder_open", on_click=self._serve_browse
                    ).props("no-caps outline").mark("serve-browse")
        # Keep the view current while it shows: a refresh moves on its own.
        ui.timer(SERVICE_SECONDS, self._service_tick)

    def _setup_view(self) -> None:
        with ui.column().classes("w-full max-w-4xl mx-auto gap-2"):
            ui.label("Setup").classes("text-xl")
            ui.label(
                "Search, answers, and a server, as ish setup asks them, then "
                "what works beside ish, as ish install sets it up."
            ).classes("ish-muted text-sm")
            self.setup_list = ui.column().classes("w-full gap-1").mark("setup")

    def _health_view(self) -> None:
        with ui.column().classes("w-full max-w-4xl mx-auto gap-2"):
            with ui.row().classes("w-full items-center no-wrap"):
                ui.label("Health").classes("text-xl grow")
                ui.button(
                    "Check again", icon="refresh", on_click=self.check_health
                ).props("no-caps").mark("check-health")
            self.health = ui.column().classes("w-full gap-1").mark("health")
        self._checked = False

    def _settings_view(self) -> None:
        with ui.column().classes("w-full max-w-4xl mx-auto gap-3"):
            with ui.row().classes("w-full items-center no-wrap"):
                ui.label("Settings").classes("text-xl grow")
                self.settings_filter = (
                    ui.input(
                        placeholder="Find a setting...", on_change=self._filter_settings
                    )
                    .props("outlined dense clearable")
                    .classes("w-64")
                    .mark("find-setting")
                )
            ui.label(f"Each change is written to {self.config_path}").classes(
                "ish-muted text-sm"
            )
            self._texts: dict[str, str] = {}
            # Set while the window shows a value itself, such as a default
            # after a reset, so the change it makes is not written back.
            self._quiet = False
            self._setting_rows: dict[str, Any] = {}
            self._sections: dict[str, Any] = {}
            editable = config.editable()
            # The options of the window come first: they change what the
            # person sees at once.
            for section in (WINDOW, *(s for s in SECTIONS if s != WINDOW)):
                members = [f for f in editable if f.metadata["section"] == section]
                box = (
                    ui.expansion(
                        TITLES.get(section, section.capitalize()),
                        value=section == WINDOW,
                    )
                    .classes("w-full ish-panel rounded")
                    .props("header-class=text-weight-medium")
                )
                with box:
                    if section == WINDOW:
                        with ui.row().classes("w-full items-center no-wrap py-2"):
                            ui.label(
                                "Put a launcher of this tree in the application "
                                "menu of the system."
                            ).classes("grow ish-muted text-sm")
                            ui.button(
                                "Add to the menu",
                                icon="add_to_home_screen",
                                on_click=self.add_launcher,
                            ).props("no-caps outline").mark("add-launcher")
                    for f in members:
                        self._setting_row(f)
                self._sections[section] = (box, [f.name for f in members])

    def _setting_row(self, f: Field) -> None:
        current = getattr(self.session.settings, f.name)
        choices = CHOICES.get(f.name) or f.metadata["cli"].get("choices")
        with ui.row().classes(
            "w-full items-start no-wrap gap-4 py-2 ish-setting"
        ) as row:
            with ui.column().classes("grow gap-0 min-w-0"):
                ui.label(f.name).classes("font-mono")
                ui.label(f.metadata["help"]).classes("ish-muted text-sm")
                over = config.overridden_by(self.session.path, f.name)
                if over is not None:
                    ui.label(f"{over} sets this for the tree.").classes(
                        "ish-hit text-sm"
                    )
            with ui.row().classes("items-center no-wrap shrink-0"):
                if isinstance(f.default, bool):
                    self._widgets[f.name] = ui.switch(
                        value=current, on_change=lambda e, f=f: self.save(f, e.value)
                    ).mark(f"setting-{f.name}")
                elif choices:
                    self._widgets[f.name] = (
                        ui.select(
                            list(choices),
                            value=current if current in choices else None,
                            on_change=lambda e, f=f: self.save(f, e.value),
                        )
                        .props("dense outlined")
                        .classes("w-56")
                        .mark(f"setting-{f.name}")
                    )
                else:
                    self._texts[f.name] = config.shown(current)
                    field = (
                        ui.input(value=self._texts[f.name])
                        .props("dense outlined")
                        .classes("w-56")
                        .mark(f"setting-{f.name}")
                    )
                    field.on(
                        "keydown.enter",
                        lambda _e, f=f, w=field: self.save_text(f, w.value),
                    )
                    field.on(
                        "blur", lambda _e, f=f, w=field: self.save_text(f, w.value)
                    )
                    self._widgets[f.name] = field
                ui.button(icon="restart_alt", on_click=lambda f=f: self.reset(f)).props(
                    "flat dense round"
                ).tooltip("Use the default").mark(f"reset-{f.name}")
        self._setting_rows[f.name] = row

    # ------------------------------------------------------------------
    # The index
    # ------------------------------------------------------------------

    async def open_index(self) -> None:
        """Show what the index of the tree stores, and index nothing.

        An index run of a large tree takes minutes and loads the
        embedding model, so it runs only when the person asks for it
        with Refresh. Until then a search reads what is stored.
        """
        loop = asyncio.get_running_loop()
        try:
            reach = await self._indexer.submit(loop, self.session.reach)
            held = await self._indexer.submit(loop, self._held)
        except Exception as exc:
            log.debug("Traceback:", exc_info=True)
            self.status.set_text(f"Cannot read the index: {exc}")
            return
        self._ready = self._stored = True
        self._note = reach.missing if reach.partial else None
        if reach.empty or not held:
            self.status.set_text(reach.missing or "The index holds no chunk yet.")
            await self.show_tree_status()
            return
        await self.search_now(self.query.value or "")
        await self.show_tree_status()

    def _held(self) -> list[Chunk]:
        return self.session.chunks(stored=True)

    def _progress(self, loop: asyncio.AbstractEventLoop) -> Callable[[Progress], None]:
        """Return a callback that shows each step of an index run."""

        def report(step: Progress) -> None:
            loop.call_soon_threadsafe(self.status.set_text, f"{step}...")

        return report

    async def refresh(self) -> None:
        """Bring the index up to date again, and show what it holds.

        The index of a server is the server's to refresh, so on the
        server this reads its status again and changes nothing.
        """
        if not self.remote_on:
            loop = asyncio.get_running_loop()
            try:
                await self._indexer.submit(
                    loop, self.session.index, self._progress(loop)
                )
            except Exception as exc:
                self.status.set_text(f"Error building the index: {exc}")
                return
            self._note = None
            self.status.set_text("Ready")
            await self.search_now(self.query.value or "")
        await self.show_tree_status()

    async def show_tree_status(self) -> None:
        """Show what the index holds, and who keeps it current.

        On the server, show the status the server writes of its tree.
        """
        loop = asyncio.get_running_loop()
        if self.remote_on:
            remote = self._remote
            self.tree_title.set_text(f"{remote.host}, the tree of the server")
            try:
                text = await self._indexer.submit(loop, remote.read, "index_status", {})
            except Exception as exc:
                text = f"The server did not answer: {exc}"
            self.tree_status.clear()
            with self.tree_status:
                ui.label(text).classes("font-mono whitespace-pre ish-muted")
            return
        status = await self._indexer.submit(loop, self.session.status)
        keepers = await self._indexer.submit(loop, self.session.keepers)
        self.tree_title.set_text(str(self.session.path))
        self.tree_status.clear()
        with self.tree_status:
            ui.label(f"{status['chunks']} chunks in {status['files']} files").classes(
                "ish-hit"
            )
            languages = status.get("languages") or {}
            ui.label(
                "  ".join(f"{name} {count}" for name, count in languages.items())
            ).classes("ish-muted")
            if not keepers.unkept:
                ui.label("ish-serve keeps this index current.").classes("ish-muted")
            elif keepers.kept:
                ui.label(
                    f"ish-serve keeps {len(keepers.kept)} of "
                    f"{len(keepers.servers)} indexes current."
                ).classes("ish-muted")
            if status.get("missing"):
                ui.label(str(status["missing"])).classes("ish-muted")

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------

    async def search(self, text: str | None) -> None:
        """Search for *text* once the person stops typing."""
        self._generation += 1
        mine = self._generation
        await asyncio.sleep(self.debounce)
        if mine == self._generation:
            await self.search_now(text or "", mine)

    async def search_now(self, text: str, generation: int | None = None) -> None:
        """Search for *text* at once, and show the results of the newest query."""
        if generation is None:
            self._generation += 1
            generation = self._generation
        text = f"{self.filter_words()} {text}".strip()
        if not self._stored and not self.remote_on:
            # The index is still opening and held nothing before. It
            # answers the query itself when it is ready.
            return
        words, _typed = parse_query(text)
        loop = asyncio.get_running_loop()
        try:
            found = await self._searcher.submit(
                loop, self._find_if_current, generation, text, bool(words)
            )
        except ValueError:
            # A half-typed filter is not an error to report.
            return
        except Exception as exc:
            log.debug("Traceback:", exc_info=True)
            self.status.set_text(f"The search failed: {exc}")
            if self.remote_on and needs_login(exc):
                self.sign_in()
            return
        if found is None or generation != self._generation:
            return
        results, total = found
        self.show_results(results, scored=bool(words))
        shown = len(results)
        if self.remote_on:
            self.status.set_text(
                f"{shown} results from {self._remote.host}"
                if words
                else f"Type to search {self._remote.host}"
            )
            return
        counted = f"{shown} results" if words else f"{shown} of {total} chunks"
        self.status.set_text(f"{counted}. {self._note}" if self._note else counted)

    def _find_if_current(
        self, generation: int, text: str, ranked: bool
    ) -> tuple[list[Match], int] | None:
        """Search or list, unless a later keystroke has replaced this query."""
        if generation != self._generation:
            return None
        if self.remote_on:
            # The server lists nothing without words to search for.
            found = self._remote.find(text, self.limit) if ranked else []
            return found, len(found)
        # Read what is stored. A search that refreshed first would index
        # the tree, which only Refresh does.
        if ranked:
            found = list(self.session.search(text, self.limit, stored=True))
            return found, len(found)
        chunks = self.session.chunks(text, stored=True)
        return [Match(c, 0.0) for c in chunks[: self.limit]], len(chunks)

    def show_results(self, results: list[Match], *, scored: bool) -> None:
        """Fill the list with *results*, and preview the first one."""
        self.results = results
        self._rows = []
        self.listing.clear()
        with self.listing:
            for index, (chunk, score) in enumerate(results):
                shown = display_path(
                    chunk.path, self.session.path, self.session.files, openable=False
                )
                row = (
                    ui.item(on_click=lambda i=index: self.select(i, open_it=True))
                    .props("dense clickable")
                    .classes("w-full")
                    .mark(f"result-{index}")
                )
                with row, ui.item_section():
                    ui.item_label(f"{shown}{chunk.location.render()}").classes(
                        "font-mono text-sm"
                    )
                    caption = f"{chunk.kind}  {symbol_of(chunk)}"
                    if scored:
                        caption += f"   {score:.2f}"
                    ui.item_label(caption).props("caption").classes("ish-muted")
                self._rows.append(row)
            if not results:
                ui.label("No results.").classes("ish-muted p-2")
        self.selected = -1
        if results:
            self.select(0)
        else:
            self.preview_title.set_text("")
            self.preview.set_content("")

    def select(self, index: int, *, open_it: bool = False) -> None:
        """Mark the result at *index*, and show its source in the preview.

        A click on a result that is already marked opens it, as a double
        click does.
        """
        if not 0 <= index < len(self.results):
            return
        if open_it and index == self.selected:
            self.open_selected()
            return
        if 0 <= self.selected < len(self._rows):
            self._rows[self.selected].classes(remove="ish-selected")
        self.selected = index
        self._rows[index].classes(add="ish-selected")
        chunk = self.results[index].chunk
        self.preview_title.set_text(
            preview_title(
                chunk, display_path(chunk.path, self.session.path, self.session.files)
            )
        )
        self.preview.set_content(self.source_html(chunk))

    def move(self, delta: int) -> None:
        """Move the mark by *delta* without taking focus from the query."""
        if self.results:
            last = len(self.results) - 1
            self.select(max(0, min(last, self.selected + delta)))

    def source_html(self, chunk: Chunk) -> str:
        """Return the source of *chunk* as highlighted HTML.

        A chunk with a place, such as a slide, has no lines of its file
        to show, so the session parses the file again for its text.
        """
        if self.remote_on:
            sent = (
                self._remote.text_of(chunk)
                or self._source_texts.get(chunk)
                or chunk.text
            )
            return code_html(
                sent or "The server sent no text of this chunk.",
                chunk.language,
                chunk.start_line,
            )
        parsed = self.session.text_of(chunk) if chunk.place is not None else None
        code = parsed or load_text(
            chunk, self.session.settings.encodings, self.session.files
        )
        return code_html(code, chunk.language, chunk.start_line)

    def complete(self) -> None:
        """Finish the filter word the query ends in, and name the other choices."""
        text = self.query.value or ""
        grown = self.session.complete(text)
        if grown != text:
            self.query.set_value(grown)
        choices = self.session.candidates(grown)
        if choices:
            ui.notify("  ".join(choices))

    # ------------------------------------------------------------------
    # The editor
    # ------------------------------------------------------------------

    def open_selected(self) -> None:
        """Open the marked result in the editor, at its first line."""
        if 0 <= self.selected < len(self.results):
            self.open_in_editor(self.results[self.selected].chunk)

    def open_in_editor(self, chunk: Chunk) -> None:
        """Open *chunk* where ``opening`` says it opens, or say why it cannot."""
        text = None
        if self.remote_on:
            text = (
                self._remote.text_of(chunk)
                or self._source_texts.get(chunk)
                or chunk.text
            )
        found = opening(chunk, remote=self.remote_on, text=text)
        if found.file is None:
            ui.notify(found.missing, type="warning", multi_line=True)
            return
        file, line = found.file, found.line
        if found.own_program:
            try:
                self._start(editor.system_default(file), file, file.parent)
            except editor.EditorError as exc:
                ui.notify(str(exc), type="negative", multi_line=True)
            return
        try:
            words = editor.command(self.editor, file, line)
            # Start in the folder of the tree, so an editor started here
            # opens in it. The launcher of a menu runs the window in the
            # home directory.
            if self.remote_on or not file.is_relative_to(self.session.path):
                folder = file.parent
            else:
                folder = self.session.path
            self._start(words, file, folder)
        except editor.EditorError as exc:
            ui.notify(str(exc), type="negative", multi_line=True)

    def copy_path(self) -> None:
        """Copy the marked result as ``path:line``, the way an editor reads it."""
        if 0 <= self.selected < len(self.results):
            chunk = self.results[self.selected].chunk
            ui.clipboard.write(f"{chunk.path}:{chunk.start_line}")
            ui.notify("Copied")

    # ------------------------------------------------------------------
    # Chat
    # ------------------------------------------------------------------

    async def ask(self) -> None:
        """Answer the question in the field, a block at a time."""
        question = (self.question.value or "").strip()
        if not question:
            return
        self.question.set_value("")
        steps = StepLog()
        with self.messages:
            ui.chat_message(question, name="You", sent=True).classes("w-full")
            with ui.chat_message(name="ish").classes("w-full"):
                reply = ui.markdown(steps.markdown(), extras=MARKDOWN).classes(
                    "ish-answer"
                )
                # The steps show, and their clock moves, until the first block.
                stepping = ui.timer(
                    STEP_LOG_SECONDS, lambda: reply.set_content(steps.markdown())
                )
        self.follow(always=True)
        loop = asyncio.get_running_loop()
        if self.conversation is None:
            self.conversation = Conversation(self.source, narrowing=self._narrowing)
        conversation = self.conversation

        def shown(text: str) -> None:
            stepping.cancel()
            reply.set_content(text)
            self.follow()

        def show(text: str) -> None:
            loop.call_soon_threadsafe(shown, text)

        def step(done: str) -> None:
            loop.call_soon_threadsafe(steps.step, done)

        try:
            try:
                answered = await self._asker.submit(
                    loop, conversation.reply, question, show, step
                )
            finally:
                stepping.cancel()
        except LanguageModelError as exc:
            reply.set_content(
                f"{exc}\n\nName a language model in Settings: "
                "`language_model` and `allowed_language_models`."
            )
            return
        except NothingToRead as exc:
            # The tree reaches no index, so the chat asked no model.
            reply.set_content(str(exc))
            return
        except Exception as exc:
            log.debug("Traceback:", exc_info=True)
            reply.set_content(f"The question failed: {exc}")
            if self.remote_on and needs_login(exc):
                self.sign_in()
            return
        reply.set_content(answered.shown)
        self.follow()
        self._list_sources(question, answered.cited)

    def follow(self, always: bool = False) -> None:
        """Keep the end of the chat in view as a reply grows.

        Follow it only while the person is at the end, so a streaming reply
        does not pull away a person who scrolled up to read. Whether they
        are is known before the reply grows: the box remembers it at each
        scroll, and growing text scrolls nothing. A question always goes
        to the end.
        """
        self.messages.client.run_javascript(
            FOLLOW_SCRIPT.replace("ID", str(self.messages.id)).replace(
                "ALWAYS", "true" if always else "false"
            )
        )

    def _narrowing(self) -> dict[str, object]:
        """Return the filters the person chose, as keywords of an answer."""
        given: dict[str, object] = {}
        if self.types:
            given["type"] = list(self.types)
        if self.labels:
            given["label"] = list(self.labels)
        return given

    def _list_sources(self, question: str, cited: Sequence[Chunk]) -> None:
        """Add the sources of one answer to the sidebar, under its question."""
        if self.remote_on:
            for chunk in cited:
                text = self._remote.text_of(chunk)
                if text:
                    self._source_texts[chunk] = text
        with self.source_list:
            ui.label(question).classes("ish-hit text-sm pt-2 ish-line").tooltip(
                question
            )
            for number, chunk in enumerate(cited, 1):
                shown = display_path(
                    chunk.path, self.session.path, self.source.files, openable=False
                )
                place = f"{shown}{chunk.location.render()}"
                (
                    ui.item(
                        f"[{number}] {place}",
                        on_click=lambda c=chunk: self.show_source(c),
                    )
                    .props("dense clickable")
                    .classes("font-mono text-sm ish-line ish-source")
                    .tooltip(place)
                    .mark("source")
                )

    async def show_kept(self) -> None:
        """List the chats kept of the place the window reads, to go on with one."""
        loop = asyncio.get_running_loop()
        source = self.source
        listed = await self._lister.submit(loop, chat_log.kept, source)
        with ui.dialog() as dialog, ui.card().classes("w-[40rem]"):
            ui.label("Kept chats").classes("text-lg")
            if not listed:
                ui.label("No chat of this tree is kept.").classes("ish-muted")
            for kept in listed:
                ui.item(
                    chat_log.summary(kept),
                    on_click=lambda k=kept: (dialog.close(), self.resume(k)),
                ).props("dense clickable").classes("ish-line").mark("kept-chat")
        dialog.open()

    def resume(self, kept: StoredChat) -> None:
        """Show the turns of the chat *kept*, and go on with it."""
        self.new_chat()
        self.conversation = Conversation(self.source, narrowing=self._narrowing)
        self.conversation.resume(kept)
        with self.messages:
            for turn in kept.turns:
                ui.chat_message(turn.question, name="You", sent=True).classes("w-full")
                with ui.chat_message(name="ish").classes("w-full"):
                    ui.markdown(turn.answer, extras=MARKDOWN).classes("ish-answer")
        with self.source_list:
            for turn in kept.turns:
                ui.label(turn.question).classes("ish-hit text-sm pt-2 ish-line")
                for number, cited in enumerate(turn.sources, 1):
                    ui.label(
                        f"[{number}] {cited.path}:{cited.start_line}-{cited.end_line}"
                    ).classes("font-mono text-sm ish-line ish-muted")
        self.follow(always=True)

    def new_chat(self) -> None:
        """Forget the chat so far, and clear its messages and its sources."""
        if self.conversation is not None:
            self.conversation.new()
        self.messages.clear()
        self.source_list.clear()
        self.source_title.set_text("")
        self.source_preview.set_content("")
        self.source_open.props("disable")
        self._source = None
        self._source_texts.clear()

    def show_source(self, chunk: Chunk) -> None:
        """Show the text of a source in the sidebar, with a button that opens it."""
        self._source = chunk
        self.source_title.set_text(preview_title(chunk, chunk.path))
        self.source_preview.set_content(self.source_html(chunk))
        self.source_open.props(remove="disable")

    def _open_source(self) -> None:
        """Open the source the sidebar shows."""
        if self._source is not None:
            self.open_in_editor(self._source)

    # ------------------------------------------------------------------
    # Service
    # ------------------------------------------------------------------

    async def _service_tick(self) -> None:
        """Show the service again while its view shows."""
        if self.tabs.value == "service":
            await self.show_service()

    def _read_service(self) -> tuple[Any, list[Path], list[Any]]:
        """Return the state of the service, its trees, and what keeps each."""
        trees = services.served()
        return self._services.state(), trees, services.kept(trees)

    async def show_service(self) -> None:
        """Show the state of the service, and each tree with what keeps it."""
        loop = asyncio.get_running_loop()
        try:
            state, trees, kept = await self._lister.submit(loop, self._read_service)
        except Exception as exc:
            self.service_state.set_text(f"Cannot read the service: {exc}")
            return
        if state.running:
            said, level = "Installed, running", doctor.OK
        elif state.installed:
            said, level = "Installed, stopped", doctor.WARN
        else:
            said, level = "Not installed", doctor.INFO
        if state.installed and not state.enabled:
            said, level = f"{said}, does not start at login", doctor.WARN
        self.service_state.set_text(said)
        self.service_state.classes(replace=f"ish-level-{level} font-medium")
        allowed = {
            # A service with no tree would have nothing to keep. Install
            # enables a service that someone disabled, too.
            "install": not state.enabled and bool(trees),
            "uninstall": state.installed,
            "start": state.installed and not state.running,
            "stop": state.running,
            "restart": state.running,
        }
        for action, button in self._service_buttons.items():
            button.set_enabled(allowed[action])
        now = time.time()
        self.served_list.clear()
        with self.served_list:
            if not trees:
                ui.label("No tree yet. Add one below.").classes("ish-muted")
            for item in kept:
                named = item.tree in trees
                with ui.row().classes(
                    "w-full items-center no-wrap gap-2 py-1 ish-setting"
                ):
                    with ui.column().classes("grow gap-0 min-w-0"):
                        ui.label(_short(item.tree)).classes("font-mono ish-line")
                        doing = services.describe(item, now).split("  ", 1)[1]
                        if not named:
                            doing += ", started outside the service"
                        ui.label(doing).classes("ish-muted text-sm").mark(
                            "served-state"
                        )
                    ui.button(
                        icon="refresh",
                        on_click=lambda t=item.tree: self.refresh_served(t),
                    ).props("flat dense round").tooltip("Refresh now").mark(
                        "served-refresh"
                    )
                    if named:
                        ui.button(
                            icon="delete",
                            on_click=lambda t=item.tree: self.change_served(
                                remove=[str(t)]
                            ),
                        ).props("flat dense round").tooltip(
                            "Stop keeping it current"
                        ).mark("served-remove")

    async def service_action(self, action: str) -> None:
        """Install, uninstall, start, stop, or restart the service."""
        loop = asyncio.get_running_loop()
        method = getattr(self._services, action)
        arguments = [os.environ.get("PATH", "")] if action == "install" else []
        try:
            await self._lister.submit(loop, method, *arguments)
        except services.ServiceError as exc:
            ui.notify(str(exc), type="negative", multi_line=True)
        await self.show_service()

    async def change_served(
        self, add: Sequence[str] = (), remove: Sequence[str] = ()
    ) -> None:
        """Add or remove trees of serve_trees, and start a running service again."""
        loop = asyncio.get_running_loop()

        def change() -> None:
            services.change_trees(add, remove)
            if self._services.state().installed:
                self._services.restart()

        try:
            await self._lister.submit(loop, change)
        except (ConfigError, services.ServiceError) as exc:
            ui.notify(str(exc), type="negative", multi_line=True)
        self.serve_path.set_value("")
        await self.show_service()

    async def _serve_typed(self) -> None:
        """Keep the folder the person typed current."""
        typed = (self.serve_path.value or "").strip()
        if typed:
            await self.change_served(add=[typed])

    async def _serve_browse(self) -> None:
        """Keep a folder current that the person chose in the folder picker."""
        chosen = await self._choose_folder(self.session.path)
        if chosen is not None:
            await self.change_served(add=[str(chosen)])

    async def refresh_served(self, tree: Path) -> None:
        """Ask the server of *tree* to refresh it now."""
        heartbeat.nudge(tree)
        ui.notify(f"Asked {_short(tree)} to refresh.")
        await self.show_service()

    # ------------------------------------------------------------------
    # Sign-in
    # ------------------------------------------------------------------

    async def show_server(self) -> None:
        """Say in the Trees view whether this machine is signed in to the server."""
        if not self.session.settings.remote:
            self.server_state.set_text(
                "No server is set. Name one with remote in Settings."
            )
            self.server_buttons.set_visibility(False)
            return
        loop = asyncio.get_running_loop()

        def read() -> tuple[str, Any]:
            desk = self._make_login(self.session.settings)
            return desk.host, desk.signed_in()

        try:
            host, signed = await self._lister.submit(loop, read)
        except Exception as exc:
            self.server_state.set_text(f"Cannot read the login: {exc}")
            return
        if signed is None:
            self.server_state.set_text(f"Not signed in to {host}.")
        else:
            until = time.strftime("%Y-%m-%d %H:%M", time.localtime(signed.expires))
            self.server_state.set_text(
                f"Signed in to {host} as {signed.user} until {until}."
            )

    def sign_in(self) -> None:
        """Sign in to the server that ``remote`` names, as ``ish remote login`` does.

        Ask for a password only once the server takes one: it offers a
        method, and ``password_problem`` allows it. Keep no password: the
        field is cleared after each try. The login token goes where
        ``ish remote login`` keeps it.
        """
        with ui.dialog() as dialog, ui.card().classes("w-96"):
            title = ui.label("Sign in").classes("text-lg").mark("sign-in-title")
            said = (
                ui.label("Asking the server...")
                .classes("ish-muted")
                .mark("sign-in-said")
            )
            form = ui.column().classes("w-full gap-2")
        dialog.open()
        background_tasks.create(self._fill_sign_in(dialog, title, said, form))

    async def _fill_sign_in(
        self, dialog: Any, title: Any, said: Any, form: Any
    ) -> None:
        """Ask the server how a user signs in, and show the form it allows."""
        loop = asyncio.get_running_loop()

        def ask() -> tuple[Any, list[str], str]:
            desk = self._make_login(self.session.settings)
            return desk, desk.methods(), desk.password_problem()

        try:
            desk, methods, problem = await self._lister.submit(loop, ask)
        except Exception as exc:
            said.set_text(f"Cannot reach the server: {exc}")
            return
        title.set_text(f"Sign in to {desk.host}")
        if not methods:
            said.set_text(
                f"{desk.host} offers no sign-in. Ask its operator for a token, "
                "and set ISH_MCP_TOKEN."
            )
            return
        if problem:
            said.set_text(problem)
            return
        said.set_text("")
        with form:
            method = (
                ui.select(methods, value=methods[0], label="Method")
                .props("dense outlined")
                .classes("w-full")
                .mark("sign-in-method")
            )
            method.set_visibility(len(methods) > 1)
            user = (
                ui.input("User name")
                .props("dense outlined autofocus")
                .classes("w-full")
                .mark("sign-in-user")
            )
            password = (
                ui.input("Password", password=True, password_toggle_button=True)
                .props("dense outlined")
                .classes("w-full")
                .mark("sign-in-password")
            )
            with ui.row().classes("w-full justify-end"):
                ui.button("Cancel", on_click=dialog.close).props("flat no-caps")
                go = ui.button("Sign in").props("no-caps").mark("sign-in-go")

        async def submit() -> None:
            name = (user.value or "").strip()
            secret = password.value or ""
            # The password lives in the field until this call alone.
            password.set_value("")
            if not name or not secret:
                said.set_text("Give a user name and a password.")
                return
            go.disable()
            try:
                signed = await self._lister.submit(
                    loop, desk.sign_in, method.value, name, secret
                )
            except Exception as exc:
                said.set_text(str(exc))
                return
            finally:
                del secret
                go.enable()
            dialog.close()
            ui.notify(f"Signed in to {desk.host} as {signed.user}.")
            background_tasks.create(self.show_server())
            # The client of the server holds the token it was built with.
            self._remote = None
            self.set_remote(True)

        go.on_click(submit)
        password.on("keydown.enter", submit)

    async def sign_out(self) -> None:
        """Delete the login token of the server, and read this machine again."""
        loop = asyncio.get_running_loop()

        def out() -> tuple[str, bool]:
            desk = self._make_login(self.session.settings)
            return desk.host, desk.sign_out()

        try:
            host, removed = await self._lister.submit(loop, out)
        except Exception as exc:
            ui.notify(f"Cannot sign out: {exc}", type="negative", multi_line=True)
            return
        self._remote = None
        if self.remote_on:
            self.set_remote(False)
        background_tasks.create(self.show_server())
        if removed:
            ui.notify(f"Signed out of {host}.")
        else:
            ui.notify(f"No login token of {host} is kept here.")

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
        if self._launcher_at(self.session.path).exists():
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
                ui.code(found.line(), language="sh").classes("w-full")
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
    # Setup
    # ------------------------------------------------------------------

    def _read_setup(self) -> list[tuple[Any, Any]]:
        """Return each target of ish install with its state."""
        found = self._targets(self.session.path)
        return [(target, target.state()) for target in found.values()]

    def _read_steps(self) -> list[tuple[Any, Any, list[Any], Any]]:
        """Return each step of ish setup, how it stands, and what it offers."""
        settings = self._load()
        read = []
        for step in self._steps:
            try:
                stood = step.stand(settings)
            except Exception as exc:
                stood = setups.Standing(False, f"The check failed: {exc}")
            read.append((step, stood, step.offer(settings), settings))
        return read

    async def show_setup(self) -> None:
        """List the steps of ish setup, then each target of ish install."""
        loop = asyncio.get_running_loop()
        steps = await self._lister.submit(loop, self._read_steps)
        read = await self._lister.submit(loop, self._read_setup)
        self.setup_list.clear()
        with self.setup_list:
            for step, stood, choices, settings in steps:
                self._step_row(step, stood, choices, settings)
            ui.separator()
            for target, state in read:
                self._setup_row(target, state)

    def _step_row(
        self, step: Any, stood: Any, choices: list[Any], settings: Any
    ) -> None:
        name = step.name
        with ui.row().classes("w-full items-start no-wrap gap-3 ish-setting"):
            ui.icon(SETUP_ICONS[True, stood.done]).classes(
                f"ish-level-{doctor.OK if stood.done else doctor.WARN} text-xl"
            )
            with ui.column().classes("grow gap-1 min-w-0"):
                ui.label(step.title).classes("font-medium")
                ui.label(stood.detail).classes("text-sm").mark(f"step-state-{name}")
                said = self._setup_said.get(f"step:{name}")
                if said:
                    ui.label("\n".join(said)).classes("text-sm ish-said").mark(
                        f"step-said-{name}"
                    )
                if stood.done:
                    return
                ui.label(step.prompt).classes("ish-muted text-sm")
                options = {c.value: c.label for c in choices}
                first = next((c.value for c in choices if c.recommended), None)
                picked = (
                    ui.radio(options, value=first)
                    .props("dense")
                    .mark(f"step-choice-{name}")
                )
                notes = {c.value: c.note for c in choices}
                note = ui.label(notes.get(first or "", "")).classes("ish-muted text-sm")
                picked.on_value_change(lambda e: note.set_text(notes.get(e.value, "")))
                typed = (
                    ui.input(placeholder=step.typed_label)
                    .props("outlined dense")
                    .classes("w-96")
                    .mark(f"step-typed-{name}")
                )
                typed.bind_visibility_from(
                    picked, "value", backward=lambda v: v == setups.TYPED
                )

                async def take() -> None:
                    chosen = next((c for c in choices if c.value == picked.value), None)
                    if chosen is not None:
                        await self.take_step(step, chosen, typed.value or "", settings)

                ui.button("Apply", on_click=take).props("no-caps").mark(
                    f"step-apply-{name}"
                )

    async def take_step(
        self, step: Any, chosen: Any, typed: str, settings: Any
    ) -> None:
        """Apply *chosen* for *step*, and show the steps again."""
        loop = asyncio.get_running_loop()
        try:
            said = await self._lister.submit(loop, step.apply, settings, chosen, typed)
        except Exception as exc:
            # The list outlives the button, which a redraw may remove.
            with self.setup_list:
                ui.notify(f"Not done: {exc}", type="negative", multi_line=True)
            return
        self._setup_said[f"step:{step.name}"] = said
        await self.show_setup()

    def _setup_row(self, target: Any, state: Any) -> None:
        name = target.name
        with ui.row().classes("w-full items-start no-wrap gap-3 ish-setting"):
            ui.icon(SETUP_ICONS[state.installed, state.settled]).classes(
                f"ish-level-{doctor.OK if state.settled else doctor.INFO} text-xl"
            )
            with ui.column().classes("grow gap-0 min-w-0"):
                ui.label(name).classes("font-medium")
                ui.label(target.summary).classes("ish-muted text-sm")
                ui.label(_tilde(state.said())).classes("text-sm").mark(
                    f"setup-state-{name}"
                )
                said = self._setup_said.get(name)
                if said:
                    # The lines hold a path or a command to copy as it is.
                    ui.label(_tilde("\n".join(said))).classes("text-sm ish-said").mark(
                        f"setup-said-{name}"
                    )
            if not state.settled:
                # An install of what the system does not use says the fix.
                label = "Install"
                if state.installed:
                    label = "Install again" if state.current else "Update"
                ui.button(label, on_click=lambda t=target: self.setup_action(t)).props(
                    "no-caps"
                ).mark(f"setup-install-{name}")
            if state.installed:
                ui.button(
                    "Remove",
                    on_click=lambda t=target: self.setup_action(t, remove=True),
                ).props("no-caps outline").mark(f"setup-remove-{name}")

    async def setup_action(self, target: Any, *, remove: bool = False) -> None:
        """Install *target*, or remove it, and show what the step said."""
        loop = asyncio.get_running_loop()
        step = target.uninstall if remove else target.install
        try:
            self._setup_said[target.name] = await self._lister.submit(loop, step)
        except installs.InstallError as exc:
            self._setup_said.pop(target.name, None)
            ui.notify(str(exc), type="negative", multi_line=True)
        await self.show_setup()

    # ------------------------------------------------------------------
    # Health
    # ------------------------------------------------------------------

    async def check_health(self) -> None:
        """Run the checks of ``ish doctor`` behind the window, and show them."""
        self._checked = True
        self.health.clear()
        with self.health:
            ui.label("Checking...").classes("ish-muted")
        loop = asyncio.get_running_loop()
        report = await self._lister.submit(
            loop, self._doctor, self.session.path, self.session
        )
        self.health.clear()
        with self.health:
            for check in report:
                with ui.row().classes("w-full items-start no-wrap gap-3 ish-setting"):
                    ui.icon(HEALTH_ICONS[check.level]).classes(
                        f"ish-level-{check.level} text-xl"
                    )
                    with ui.column().classes("grow gap-0 min-w-0"):
                        ui.label(check.area).classes("font-medium")
                        ui.label(check.detail).classes("text-sm").mark(
                            f"health-{check.level}"
                        )
                        if check.fix and check.level != doctor.OK:
                            ui.label(check.fix).classes("ish-muted text-sm")
                    if check.repair and check.level != doctor.OK:
                        ui.button(
                            "ish " + " ".join(check.repair),
                            icon="build",
                            on_click=lambda c=check: self.run_repair(c),
                        ).props("no-caps outline dense").classes("shrink-0").mark(
                            "health-repair"
                        )

    async def run_repair(self, check: doctor.Check) -> None:
        """Run the command that fixes *check*, then check again.

        An update replaces the code this window runs, so after one the
        window asks to be opened again.
        """
        line = "ish " + " ".join(check.repair)
        ui.notify(f"Running: {line}")
        loop = asyncio.get_running_loop()
        try:
            done = await self._repairer.submit(loop, self._repair, check.repair)
        except Exception as exc:
            done = False
            log.warning("%s failed: %s", line, exc)
        if not done:
            ui.notify(
                f"{line} failed. Run it in a terminal to see why.",
                type="negative",
                multi_line=True,
            )
        elif check.repair == doctor.UPDATE:
            self.update_button.set_visibility(False)
            ui.notify(
                "Updated ish. Close the window and open it again.",
                type="positive",
                multi_line=True,
            )
        else:
            ui.notify(f"Done: {line}", type="positive")
        await self.check_health()

    # ------------------------------------------------------------------
    # Trees of this machine
    # ------------------------------------------------------------------

    def _show_recent(self) -> None:
        """List the trees opened last, each one click to open again."""
        self.recent.clear()
        with self.recent:
            for tree in self.trees[1:]:
                ui.item(tree, on_click=lambda t=tree: self.open_tree(Path(t))).props(
                    "dense clickable"
                ).classes("font-mono text-sm ish-line").mark("recent-tree")

    async def _open_typed(self) -> None:
        """Open the tree whose path the person typed."""
        typed = (self.tree_path.value or "").strip()
        if typed:
            await self.open_tree(Path(typed).expanduser())

    async def browse(self) -> None:
        """Choose a tree with the folder picker of the system, and open it."""
        chosen = await self._choose_folder(self.session.path)
        if chosen is not None:
            await self.open_tree(chosen)

    async def open_tree(self, tree: Path) -> None:
        """Search *tree* from now on, in place of the tree open now.

        Close the session of the tree before, start a chat again, and
        show what the index of the new tree holds before it refreshes.
        """
        tree = tree.resolve()
        if not tree.is_dir():
            ui.notify(f"{tree} is no folder.", type="warning")
            return
        if tree == self.session.path:
            return
        loop = asyncio.get_running_loop()
        try:
            session = await self._indexer.submit(loop, self._open_session, tree)
        except Exception as exc:
            ui.notify(f"Cannot open {tree}: {exc}", type="negative", multi_line=True)
            return
        old, self.session = self.session, session
        await self._indexer.submit(loop, old.close)
        self.trees = [str(tree), *[t for t in self.trees if t != str(tree)]]
        del self.trees[RECENT_TREES:]
        self.remember()
        self._show_recent()
        self._show_remote()
        self.tree_path.set_value("")
        ui.page_title(f"ish — {tree.name}")
        self._ready = self._stored = False
        self._note = None
        self._generation += 1
        self.conversation = None
        self.new_chat()
        self.show_results([], scored=False)
        self.status.set_text("Opening the index...")
        if self.remote_on:
            self.set_remote(False)
        await self.load_filters()
        await self.open_index()

    # ------------------------------------------------------------------
    # Remote
    # ------------------------------------------------------------------

    @property
    def source(self) -> Any:
        """Return the session the views read: the server, or this machine."""
        return self._remote if self.remote_on else self.session

    def _remote_session(self) -> Any:
        """Return the session of the server that ``remote`` names.

        Import it here, so a window of this machine alone never loads
        the client of a server.
        """
        from ish.interfaces.python.remote import RemoteIsh

        return RemoteIsh(self.session.settings)

    def toggle_remote(self) -> None:
        """Change between the server and this machine, and keep the choice."""
        self.set_remote(not self.remote_on)

    def set_remote(self, on: bool, *, keep: bool = True) -> None:
        """Search the server when *on*, or this machine, and search again.

        A chat starts again, because its history is of the other tree.
        With *keep*, remember the side, so the next window opens on it.
        """
        if on and self._remote is None:
            if not self.session.settings.remote:
                ui.notify(
                    "Name the server first: remote in Settings, or ISH_REMOTE.",
                    type="warning",
                    multi_line=True,
                )
                return
            try:
                self._remote = self._connect()
            except ChunkSourceError as exc:
                if needs_login(exc):
                    self.sign_in()
                else:
                    ui.notify(str(exc), type="negative", multi_line=True)
                return
        if on != self.remote_on:
            # Show the filters of the other side, and keep those of this one.
            shown = (list(self.types), list(self.labels))
            self.types, self.labels = self._other_side
            self._other_side = shown
            for name, field in self._filter_fields:
                field.set_options(list(getattr(self, name)))
        self.remote_on = on
        self.new_chat()
        self.conversation = None
        self._show_remote()
        if keep:
            self.remember()
        background_tasks.create(self.search_now(self.query.value or ""))
        background_tasks.create(self.show_tree_status())

    def _show_remote(self) -> None:
        """Show the side the views read, and name its tree or its server."""
        if self.remote_on:
            self.remote_button.props("icon=cloud color=secondary")
            self.place.set_text(self._remote.host)
        else:
            self.remote_button.props("icon=computer color=primary")
            self.place.set_text(_short(self.session.path))
        self._show_places()

    def _show_places(self) -> None:
        """Fill the menu of the tree: the picker, the trees opened last, a path."""
        self.place_menu.clear()
        with self.place_menu:
            if self.native:
                ui.menu_item("Browse...", on_click=self.browse).mark("place-browse")
            for tree in self.trees:
                if not self.remote_on and tree == str(self.session.path):
                    continue
                ui.menu_item(
                    _short(Path(tree)),
                    on_click=lambda t=tree: self.open_tree(Path(t)),
                ).mark("place-tree")
            ui.menu_item("Open a path...", on_click=self._ask_path).mark("place-path")

    def _ask_path(self) -> None:
        """Show the field of the Trees view, where the person types a path."""
        self.tabs.set_value("trees")
        self.tree_path.run_method("focus")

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
        self._show_value("gui_theme", mode)

    def _view_changed(self, event: Any) -> None:
        """Keep the view the person opened, so the next window opens on it.

        The tabs report their first value as the window opens, which is
        no choice of the person, so it is not written.
        """
        if event.value == self.view:
            return
        self.view = event.value
        self.remember()
        if event.value == "health" and not self._checked:
            background_tasks.create(self.check_health())
        if event.value == "service":
            background_tasks.create(self.show_service())
        if event.value == "setup":
            background_tasks.create(self.show_setup())

    def toggle_sidebar(self) -> None:
        """Show or hide the icon bar of the views, and remember it."""
        self.sidebar = not self.sidebar
        self.tabs.set_visibility(self.sidebar)
        self.remember()

    def remember(self) -> None:
        """Write what the window shows to its state, or say why it cannot."""
        local, remote = (self._other_side, (self.types, self.labels))
        if not self.remote_on:
            local, remote = remote, local
        self.state = gui_state.State(
            view=self.view,
            sidebar=self.sidebar,
            remote=self.remote_on,
            types=list(local[0]),
            labels=list(local[1]),
            remote_types=list(remote[0]),
            remote_labels=list(remote[1]),
            trees=list(self.trees),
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
        self._show_value("gui_scheme", name)

    def show_code_style(self, name: str) -> None:
        """Show code in Pygments style *name*, or in that of the scheme when empty.

        Add the colors of a style the first time it shows. Leave out a
        name Pygments does not know, so a typed name cannot break the
        page.
        """
        ui.query("body").classes(remove=theme.style_class(self.code_style))
        self.code_style = name
        if name in theme.CODE_STYLES:
            if name not in self._styled:
                ui.add_css(theme.code_css(name))
                self._styled.add(name)
            ui.query("body").classes(add=theme.style_class(name))
        self._show_value("gui_code_style", name)

    def _show_value(self, name: str, value: Any) -> None:
        """Show *value* in the field of option *name*, and write nothing.

        The window shows a scheme before the Settings view holds a field.
        """
        if name not in self._widgets:
            return
        quiet, self._quiet = self._quiet, True
        try:
            self._widgets[name].set_value(value)
        finally:
            self._quiet = quiet

    def save_mode(self, mode: str) -> None:
        """Show the theme in *mode*, and write it to the config file."""
        self.show_mode(mode)
        try:
            config.write(self.config_path, "gui_theme", mode)
        except ConfigError as exc:
            ui.notify(str(exc), type="negative", multi_line=True)

    def save_text(self, f: Field, text: str) -> None:
        """Write the text of a field, when it differs from what the field held.

        A field loses focus each time the person moves on, and a write
        then would put every default the person passed into the file.
        """
        if text != self._texts.get(f.name):
            self._texts[f.name] = text
            self.save(f, text)

    def save(self, f: Field, value: Any) -> None:
        """Write option *f* with *value*, and apply it when the window can."""
        if self._quiet:
            return
        if isinstance(f.default, tuple) and isinstance(value, str):
            value = [part.strip() for part in value.split(",") if part.strip()]
        if f.name == "gui_theme":
            self.save_mode(str(value))
            return
        try:
            held = config.write(self.config_path, f.name, value)
        except ConfigError as exc:
            ui.notify(str(exc), type="negative", multi_line=True)
            return
        if f.name == "gui_scheme":
            self.show_scheme(held)
        elif f.name == "gui_code_style":
            self.show_code_style(held)
        elif f.name in LIVE:
            setattr(self, f.name, held)
        if f.name in LIVE:
            ui.notify(f"Saved {f.name}.")
        else:
            ui.notify(f"Saved {f.name}. It applies when the tree opens again.")

    def reset(self, f: Field) -> None:
        """Remove option *f* from the config file, so its default applies."""
        try:
            config.remove(self.config_path, f.name)
        except ConfigError as exc:
            ui.notify(str(exc), type="negative", multi_line=True)
            return
        if f.name in self._texts:
            self._texts[f.name] = config.shown(f.default)
            self._show_value(f.name, self._texts[f.name])
        else:
            self._show_value(f.name, f.default)
        if f.name == "gui_theme":
            self.show_mode(str(f.default))
        elif f.name == "gui_scheme":
            self.show_scheme(str(f.default))
        elif f.name == "gui_code_style":
            self.show_code_style(str(f.default))
        elif f.name in LIVE:
            setattr(self, f.name, f.default)
        ui.notify(f"{f.name} uses its default.")

    def _filter_settings(self, event: Any) -> None:
        """Show only the settings whose name holds the text of the filter."""
        text = (event.value or "").strip().lower()
        for name, row in self._setting_rows.items():
            row.set_visibility(not text or text in name)
        for box, names in self._sections.values():
            box.set_value(bool(text) and any(text in n for n in names))


def close_windows(children: Callable[[], list[Any]] | None = None) -> None:
    """Stop each process this one started, the window of pywebview among them."""
    for child in (children or multiprocessing.active_children)():
        child.terminate()
        child.join(timeout=2)


def needs_login(exc: BaseException) -> bool:
    """Return True when *exc* says the person must sign in to the server.

    The client of a server names ``ish remote login`` in each error that
    a sign-in mends: no token yet, and a login the server refused.
    """
    return "ish remote login" in str(exc)


def _load_settings(path: Path) -> Any:
    """Return the settings of the tree at *path*, read again from the files."""
    from ish.settings import load_settings

    return load_settings(start=path)


def _login_desk(settings: Any) -> Any:
    """Return the sign-in of the server that the settings name."""
    from ish import bootstrap

    return bootstrap.build_login(settings)


def _tilde(text: str) -> str:
    """Return *text* with each path of the home directory written from ``~``."""
    return text.replace(f"{Path.home()}{os.sep}", f"~{os.sep}")


def _short(path: Path) -> str:
    """Return *path* with the home directory written as ``~``."""
    home = Path.home()
    if path == home or path.is_relative_to(home):
        return "~/" + str(path.relative_to(home)) if path != home else "~"
    return str(path)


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


def run(session: Any, *, config_path: Path, native: bool) -> None:
    """Show the window of *session* until the person closes it.

    With *native*, show a desktop window. Otherwise open a tab of the web
    browser of this machine. Either way, listen on the loopback address
    alone, on a port that is free: a second window, or any program that
    holds a port, made a fixed one fail.
    """
    from nicegui import app as served
    from nicegui import native as natively

    # Close the window when the server stops. The server ends the process
    # by its stop signal, which skips the exit hooks that would close it,
    # and the window lived on, empty.
    # NiceGUI hands a hook of one parameter the app, so it gets none.
    served.on_shutdown(lambda: close_windows())
    window = Window(
        session,
        config_path=config_path,
        desktop_dark=theme.desktop_prefers_dark(),
        native=native,
    )
    ui.run(
        window.build,
        title=f"ish — {session.path.name}",
        favicon=ICON,
        dark=theme.dark_of(window.mode, window.desktop_dark),
        native=native,
        host="127.0.0.1",
        port=natively.find_open_port(),
        reload=False,
        show_welcome_message=False,
        window_size=(1280, 800) if native else None,
    )

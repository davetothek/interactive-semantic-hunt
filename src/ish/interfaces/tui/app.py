"""Interactive Textual UI for Semantic Search."""

import asyncio
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Any, ClassVar

from textual import events, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal
from textual.content import Content
from textual.css.query import NoMatches
from textual.strip import Strip
from textual.visual import Visual
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from ish import programs
from ish.application.filters import Filters, parse_query, refused
from ish.application.freshness import command_in
from ish.application.ports.embedder import EmbedderFailed
from ish.application.preview import Around, shown_around
from ish.application.progress import Progress
from ish.domain.chunk import Chunk
from ish.domain.labels import leaves_out
from ish.domain.match import Match
from ish.domain.text import split_lines
from ish.interfaces import updates
from ish.interfaces.conversation import model_failed, no_model
from ish.interfaces.editor import start
from ish.interfaces.format import (
    credit_lines,
    display_path,
    format_selection,
    lexer_of,
    symbol_of,
)
from ish.interfaces.nothing import (
    EMPTY_INDEX,
    Nothing,
    kept_values,
    to_search,
    why_empty,
)
from ish.interfaces.places import (
    NOTHING,
    Carried,
    Joinable,
    Listed,
    Places,
    Refresh,
    Switch,
    find,
    not_searched,
    short_path,
)
from ish.interfaces.plain import plain, plain_line
from ish.interfaces.python.session import Reach, Session, joined
from ish.interfaces.refresher import Refresher
from ish.interfaces.results import (
    asks_about,
    first_line,
    group_by_file,
    kind_overrides,
    lines_of,
    marks_of,
)
from ish.interfaces.threads import cap_blas_threads
from ish.interfaces.tui.frame import (
    FRAME_CSS,
    KEYS_ACTION,
    QUIT_NORMAL,
    RESIZE,
    WIDE,
    Edge,
    Framed,
    Help,
    ModalInput,
    ResultList,
    Run,
    Start,
    StatusLine,
    bottom_of,
    left_of,
    mode_part,
    right_of,
    shared_hints,
    show_source,
    side_part,
    top_of,
)
from ish.interfaces.tui.hints import Hint, HintLine, show_on_border
from ish.interfaces.tui.rows import (
    Row,
    group_heading,
    group_item,
    kind_tag,
    reason,
    result_line,
)
from ish.interfaces.tui.source import SourcePane
from ish.interfaces.vocabulary import (
    ASK_KEYS_TERMINAL,
    BACK_TO_CHAT_HELP,
    CHAT_BAR,
    SEARCH_PLACEHOLDER,
    HelpGroup,
    Index,
    Shared,
    copies_the_command,
    counted,
    index_words,
    nothing_to_ask,
    sentence,
    state_of,
)
from ish.interfaces.worker import DaemonWorker

# The frame holds these three. The picker reads them here too.
__all__ = ["WIDE", "IshApp", "ResultList", "StatusLine"]

# The keys the picker answers under each keymap, for F1.
PICKER_KEYS: Help = {
    HelpGroup.RESULTS: (
        ("up, down", "move"),
        ("ctrl+n, ctrl+p", "move"),
        ("ctrl+j, ctrl+k", "move"),
        ("ctrl+g", "group by file, or list flat"),
        ("click", "mark a result, and show it in the preview"),
        ("double click", "open a result, as enter does"),
    ),
    HelpGroup.PREVIEW: (
        ("alt+p", "hide or show the preview"),
        ("alt+left, alt+right", "less or more room for the preview"),
        ("alt+up, alt+down", "a shorter or a taller list, below 120 columns"),
    ),
    HelpGroup.VIEW: (("ctrl+c, ctrl+q", "quit"),),
}
PICKER_STANDARD_KEYS: Help = {HelpGroup.VIEW: (("esc", "quit"),)}
PICKER_VIM_KEYS: Help = {
    HelpGroup.RESULTS: (
        ("j, k", "move"),
        ("gg, G", "the first or the last result"),
        ("ctrl+d, ctrl+u", "move half a page"),
        ("]f, [f", "the next or the previous file"),
    ),
    HelpGroup.PREVIEW: (("J, K", "scroll the preview"),),
    HelpGroup.NORMAL: (("esc", QUIT_NORMAL),),
}


# What the box of the results says when nothing needs a reason.
NO_TEXT = Content("")


class PickList(ResultList):
    """The list of the picker. The query keeps the focus, also on a click.

    A list with no row says why it is empty, in place of its rows.
    """

    said = NO_TEXT

    def focus_on_click(self) -> bool:
        return False

    def say(self, said: Content) -> None:
        """Show *said* while the list has no row, or nothing for an empty text."""
        self.said = said
        self.refresh()

    def said_at(self, width: int) -> list[Content]:
        """Return the lines of the text of an empty list *width* cells wide."""
        return self.said.wrap(max(1, width - 2))

    def render_line(self, y: int) -> Strip:
        """Draw a line of the text of an empty list, a cell from each border."""
        width = self.scrollable_content_region.width
        lines = self.said_at(width) if not self.option_count else []
        if y >= len(lines):
            return super().render_line(y)
        style = self.get_visual_style("option-list--option")
        line = Content.assemble(" ", lines[y])
        return Visual.to_strips(self, line, width, 1, style, pad=True)[0]


@dataclass(frozen=True, slots=True)
class AskThis:
    """The result of a picker that ends to ask: the query of the search.

    An empty query goes back to the chat that the person left.

    *carried* is for the picker that the person comes back to, and *workers*
    are the workers of the one that ends.
    """

    query: str
    carried: Carried = field(default=NOTHING, compare=False)
    workers: tuple[Joinable, ...] = field(default=(), compare=False)


class IshApp(Framed[Match | AskThis | Switch | None]):
    """Textual application for interactive semantic search.

    The picker ends with the chosen ``Match``, with ``AskThis`` when the
    person asks about the query, or with nothing. It ends with a
    ``Switch`` when the person goes to another tree or to the server.
    """

    CSS = (
        FRAME_CSS
        + """
    #filters {
        width: auto;
        padding: 0 1;
        background: $panel;
        color: $foreground;
    }
    #main {
        height: 1fr;
        layout: vertical;
    }
    #main.wide {
        layout: horizontal;
    }
    #results-list, #results-list:focus {
        height: 1fr;
        width: 1fr;
        max-height: 100%;
        padding: 0;
    }
    #preview-pane {
        width: 1fr;
        height: 1fr;
        padding: 0 1;
        overflow-y: auto;
    }
    #preview-pane.hidden {
        display: none;
    }
    """
    )

    FIELD = "#search-input"
    FOLLOWED = (Switch, AskThis)
    PREVIEW = "#preview-pane"
    SECOND = "#preview-pane"
    SIDE_PERCENT = 60
    KEY_HELP = PICKER_KEYS
    STANDARD_HELP = PICKER_STANDARD_KEYS
    VIM_HELP = PICKER_VIM_KEYS
    SHARED_HELP: ClassVar = {
        Shared.OPEN: HelpGroup.RESULTS,
        Shared.COPY: HelpGroup.RESULTS,
        Shared.ASK: HelpGroup.QUERY,
        Shared.COMPLETE: HelpGroup.QUERY,
        Shared.KEYS: HelpGroup.VIEW,
    }
    SHARED_ACTIONS: ClassVar = {
        Shared.OPEN: "open",
        Shared.COPY: "copy_place",
        Shared.ASK: "ask",
        Shared.COMPLETE: "complete",
        Shared.KEYS: KEYS_ACTION,
    }

    # Keep the query field focused while these keys drive the result list,
    # so the user never has to leave the input to choose a result.
    BINDINGS: ClassVar = [
        # Esc quits. Under the keymap vim it leaves the field for the
        # normal mode, and quits from there.
        ("escape", "escape", "Quit"),
        ("ctrl+c", "quit", "Quit"),
        ("ctrl+q", "quit", "Quit"),
        ("down", "move(1)", "Next"),
        ("up", "move(-1)", "Previous"),
        ("ctrl+n", "move(1)", "Next"),
        ("ctrl+p", "move(-1)", "Previous"),
        # Priority, because the query field deletes to its end with
        # ctrl+k. A terminal sends ctrl+j as a line feed, which Textual
        # reads as ctrl+j, and Enter as a carriage return.
        Binding("ctrl+j", "move(1)", "Next", priority=True),
        Binding("ctrl+k", "move(-1)", "Previous", priority=True),
        ("ctrl+g", "group", "Group"),
        # Show or hide the preview. ctrl+v stays with the query field,
        # which cuts and pastes with it.
        ("alt+p", "toggle_preview", "Preview"),
        # Tab finishes a filter word the way a shell does. The screen
        # binds it to moving focus, and the query field never gives up
        # focus, so the binding takes priority and the key means this.
        Binding("tab", "complete", "Complete", priority=True),
        # Priority, so the key asks in the normal mode and from the field.
        # Ctrl+l is one byte in every terminal. A desktop can keep
        # alt+enter for itself, so the picker names ctrl+l first.
        Binding("ctrl+l", "ask", "Ask", priority=True),
        Binding("alt+enter", "ask", "Ask", priority=True),
    ]

    def __init__(
        self,
        session: Session,
        root_path: Path,
        *,
        limit: int = 50,
        debounce_ms: int = 120,
        theme: str = "",
        find_update: Callable[[], Any] | None = None,
        config: str | Path | None = None,
        opens: bool = False,
        asks: bool = False,
        environ: Mapping[str, str] | None = None,
        run: Run = programs.run,
        leave: Callable[[], AbstractContextManager[Any]] | None = None,
        open_default: Start = start,
        refresher: Refresher | Refresh | None = None,
        places: Places | None = None,
        carried: Carried = NOTHING,
    ) -> None:
        """Pick from the tree at *root_path*, through *session*.

        *find_update* returns a newer ish, or None. With it, the picker
        asks on a thread at the start, and names what is out. *config*
        is the config file the command line named, which the settings
        read in place of the files of the tree. With *opens*, enter opens
        the highlighted result as ``editor.launch`` says, and the picker
        stays. Without it, enter ends the picker with the result.
        With *asks*, ctrl+l and alt+enter end the picker with ``AskThis``, and the
        caller starts the chat. Without it, those keys say why they do
        nothing. *environ*, *run*, *leave*, and *open_default* are as for
        the chat. *refresher* refreshes the tree, *places* is what the
        program has open, and *carried* is what the picker before this
        one gives it.
        """
        super().__init__(
            session.settings,
            root_path,
            theme=theme,
            config=config,
            environ=environ,
            run=run,
            leave=leave,
            open_default=open_default,
            places=places,
            carried=carried,
        )
        self._opens = opens
        self._asks = asks
        # One thread reads where a source opens, so a read from a server
        # never holds back a search.
        self._opener = DaemonWorker("ish-open")
        # The session resolves filters, opens the index, and answers.
        # This interface only draws and asks. A tree also lists its chunks
        # and finishes a filter word, which the contract does not name.
        self.session: Any = session
        # Whether the picker searches a server, which keeps no index here.
        self._server = self.place.host is not None
        self.root_path = root_path
        self.limit = limit
        self.debounce = debounce_ms / 1000
        self._find_update = find_update
        self._kinds, self._wrong_kinds = kind_overrides(session.settings.tui_kinds)
        # Which search is the current one. A cancelled task cannot stop
        # the thread it already handed work to, so the thread asks.
        self._generation = 0
        # Set when the interface closes, so a thread stops talking to it.
        self._leaving = threading.Event()
        # Whether the index is open. Until it is, a query is remembered
        # rather than answered. A server answers from the start.
        self._index_ready = self._server
        # Whether what the index already held is on screen. A query is
        # answered from that while the refresh runs behind it.
        self._stored_ready = False
        # Search on one daemon thread. The embedding backend serves one
        # request at a time anyway, so running several only makes the
        # newest query wait behind queries nobody wants any more, and
        # queued work finds itself out of date and returns. A daemon
        # thread is not joined at exit, so a search in flight cannot
        # hold the interface open: a pool waited for the whole request,
        # which is why quitting during an embed appeared to hang.
        self._searcher = DaemonWorker("ish-search")
        # The refresh behind the field, which the interface stops as it closes.
        self._refresher = (
            refresher if refresher is not None else Refresher(self.session)
        )
        self._current_results: list[Match] = []
        self._all_chunks: list[Chunk] = []
        # The query that the box answers, or None while it answers none, and the
        # count of that answer.
        self._answered: str | None = None
        self._count = ""
        # Each value of a filter key, once the search thread read it.
        self._names: dict[str, Sequence[str]] = {}
        # What the session says of a tree with no index, or empty.
        self._missing = ""
        # Whether the results show a score: a search does, a listing not.
        self._scored = False
        # The filters that show beside the query.
        self._described = ""
        # Why the last search with no result found nothing.
        self._why = Nothing("")
        # True until the field tells of the text that this window wrote in it.
        self._shown_again = False
        # The result each row of the list shows, or None for the heading
        # of a file and the space between two files.
        self._rows: list[int | None] = []
        # Grouped by file or flat, as the settings or ctrl+g chose. None
        # follows the width: grouped when wide, flat when narrow.
        self._grouped: bool | None = carried.grouped
        if self._grouped is None:
            self._grouped = {"grouped": True, "flat": False}.get(self.start_group)
        self._preview_shown = (
            self.start_preview if carried.preview is None else carried.preview
        )
        # Whether the text of a tree with no index takes the place of the preview.
        self._preview_taken = False
        # What the status line says of the index.
        self._state = Content.styled(index_words(Index.OPENING), "$text-muted")

    def on_unmount(self) -> None:
        """Let the worker threads go when the interface closes."""
        self._searcher.stop()
        self._opener.stop()
        self._refresher.stop()
        self._leaving.set()

    def compose(self) -> ComposeResult:
        """Create child widgets for the app."""
        yield StatusLine(id="status")
        with Horizontal(id="search-box", classes="field"):
            yield Static(self.modes.glyph, id="prompt")
            yield ModalInput(
                placeholder=SEARCH_PLACEHOLDER,
                id="search-input",
            )
            yield Static("", id="filters")
        with Container(id="main"):
            yield PickList(id="results-list", classes="box")
            yield SourcePane(
                f"{sentence(index_words(Index.OPENING))}...",
                id="preview-pane",
                classes="box",
            )
        yield HintLine(id="keys")

    def on_mount(self) -> None:
        """Take the query, and open the index behind it.

        Keep the field live from the first frame. Opening an index of a
        large tree takes most of a second, and a field that cannot be
        typed into reads as an interface that has not started.
        """
        self.take_theme()
        self.follow_focus()
        self.query_one("#search-box").border_title = "Search"
        self.query_one(ResultList).border_title = "Results"
        self.query_one("#filters").display = False
        self._fit(self.size.width)
        self.show_status()
        if self._wrong_kinds:
            self.notify(
                f"tui_kinds takes kind=tag, not {', '.join(self._wrong_kinds)}",
                severity="warning",
            )
        # The query searches again in a place the person went to.
        field = self.query_one(Input)
        self.write_field(self.carried.text)
        field.cursor_position = len(field.value)
        field.focus()
        self.show_side()
        if self._server:
            self._say(self._type_to_search())
        if self.carried.found is not None:
            self._show_again(self.carried.found)
        if not self._server:
            # Load numpy on the search thread, so the first frame never waits
            # for it, and its first search finds it loaded.
            self._searcher.submit(asyncio.get_running_loop(), cap_blas_threads)
            self.build_index()
        if self._find_update is not None and not self.arrived:
            threading.Thread(
                target=self._look_for_update, name="ish-update", daemon=True
            ).start()

    def on_resize(self, event: events.Resize) -> None:
        """Lay the panes out again for the new width of the terminal."""
        self._fit(event.size.width)
        # The window has its new size once it has drawn, and the bar fits it.
        self.call_after_refresh(self.show_keys)

    def _fit(self, width: int) -> None:
        """Stand the panes side by side at ``WIDE`` columns and more.

        A flat list is the default when narrow, and a list grouped by
        file when wide, unless the person chose one with ctrl+g.
        """
        wide = width >= WIDE
        self.query_one("#main").set_class(wide, "wide")
        if wide != self._wide:
            self._wide = wide
            if self._grouped is None and self._current_results:
                self._show_rows(self._highlighted_result())
        self.lay_panes()
        self.show_keys()
        self.show_status()

    def action_list(self, change: int) -> None:
        """Make the list taller or shorter while the preview stands below it."""
        if not self._wide:
            self.action_side(-5 if change > 0 else 5)

    def lay_panes(self) -> None:
        """Give the preview its share, and hide it where the results need that."""
        super().lay_panes()
        self._show_preview()

    def _show_preview(self) -> None:
        """Show the preview while the person wants it and the results leave it room.

        Write the key bar again when the room changes, because the bar offers
        the preview only where it can show.
        """
        taken = self._needs_the_preview()
        shown = self._preview_shown and not taken
        # A window that closes has no pane, and still handles its last messages.
        self.query(self.SECOND).set_class(not shown, "hidden")
        if taken != self._preview_taken:
            self._preview_taken = taken
            self._write_key_bar()

    def _needs_the_preview(self) -> bool:
        """Return True when the text of a tree with no index needs that place too.

        The preview is empty then, and the box of the results cuts a long text.
        """
        if not self._missing or self._current_results:
            return False
        return not self._holds_the_text(beside_the_preview=True)

    def _holds_the_text(self, *, beside_the_preview: bool) -> bool:
        """Return True when the box of the results shows every line of its text.

        Judge the size it has beside the preview, or alone in the window.
        """
        # The panes get their new size late, after a resize of the window. The
        # lines around them keep their height, so these tell the room at once.
        around = self.query("#status, #search-box, #keys")
        width = self.size.width
        height = self.size.height - sum(each.outer_size.height for each in around)
        if beside_the_preview and self._wide:
            width -= int(width * self.side_percent / 100)
        elif beside_the_preview:
            height -= int(height * self.stack_percent / 100)
        # The box has a border of one cell on each side.
        return len(self.query_one(PickList).said_at(width - 2)) <= height - 2

    def edges(self) -> list[Edge]:
        """Return the border between the results and the preview."""
        results = self.query_one("#results-list").region
        preview = self.query_one("#preview-pane").region
        if not preview:
            return super().edges()
        if self._wide:
            cells = (right_of(results), left_of(preview))
            return [Edge(cells, True, -1, preview.width, self.share_cells)]
        cells = (bottom_of(results), top_of(preview))
        return [Edge(cells, False, -1, preview.height, self.share_cells)]

    @property
    def grouped(self) -> bool:
        """Return True when the list groups the results by file."""
        return self._wide if self._grouped is None else self._grouped

    def _look_for_update(self) -> None:
        """Name a newer ish in a notice, asked on a thread at the start."""
        found = self._find_update() if self._find_update is not None else None
        if found is not None and self._still_here():
            self.call_from_thread(
                self.notify, updates.notice(found), title="Update", timeout=10
            )

    def build_index(self) -> None:
        """Refresh the index on a thread that never blocks exit.

        Show what the index already holds first. Opening an index of a
        large tree spends most of a second walking it for changes, and
        the stored answers are good for almost every query in the
        meantime. The refresh replaces them when it lands. Build no
        index: a tree with none shows the text that says how to make one,
        beside the sources a search still reads.
        """
        self._refresher.start(
            on_step=self._report_progress,
            on_ready=self._index_reached,
            on_error=self._index_failed,
            on_model_error=self._model_failed,
            before=self._show_stored,
        )

    def _type_to_search(self) -> str:
        """Return what the preview says while no word asks the server."""
        return f"Type to search {self.place.name}"

    def _show_stored(self) -> None:
        """Show what the index held before this run, on the thread of the index."""
        held = self.session.chunks()
        if held and self._still_here():
            self.call_from_thread(self._on_stored_ready, held)

    def _index_reached(self, reach: Reach) -> None:
        """List what the refreshed index holds, on the thread of the index."""
        if reach.empty:
            if self._still_here():
                self.call_from_thread(self._on_no_index, reach.missing)
            return
        self._all_chunks = list(self.session.chunks())
        if self._still_here():
            self.call_from_thread(self._on_index_ready, state_of(reach))
            # The listing leaves out the tree, the folder, or an index, or the
            # index stays as it is. The preview follows the highlight, so say
            # it apart.
            said = joined(reach.notice, self.session.left_out(self._all_chunks))
            if said is not None:
                self.call_from_thread(
                    self.notify, plain(said), severity="warning", markup=False
                )

    def _model_failed(self, error: Exception) -> None:
        """Say that the embedding model did not load, on the thread of the index."""
        if self._still_here():
            self.call_from_thread(
                self.notify, model_failed(error), severity="warning", markup=False
            )

    def _index_failed(self, error: Exception) -> None:
        """Say that the refresh failed, on the thread of the index."""
        if self._still_here():
            self.call_from_thread(self._on_index_error, str(error))

    def _still_here(self) -> bool:
        """Return False once the interface is closing."""
        return not self._leaving.is_set()

    def _report_progress(self, step: Progress) -> None:
        """Show what the background index is doing.

        A first index runs for minutes. Without this the interface looks
        indistinguishable from one that has stopped.
        """
        if self._still_here():
            self.call_from_thread(self._show_status, str(step))

    def _show_status(self, message: str) -> None:
        """Say what the refresh is doing, in the status line.

        The preview pane is free while there is nothing to preview, so
        say it there too. Once the stored listing is up, the pane shows
        a chunk, and the status line alone says it.
        """
        self._state = Content.styled(f"{plain_line(message)}…", "$warning")
        self.show_status()
        if not self._current_results:
            self._say(f"{message}...")

    def show_status(self) -> None:
        """Write the status line: the tree, the state of its index, and the side.

        While another place opens, say so in place of the state.
        """
        try:
            line = self.query_one(StatusLine)
        except NoMatches:
            return
        left: list[tuple[str, str] | str] = [("ish", "bold $accent")]
        state: list[Content | tuple[str, str]] = []
        if not self._server:
            tree = self.root_path.resolve()
            left += ["  ", (plain_line(tree.name or str(tree)), "$foreground")]
            if self._wide:
                above = plain_line(f"   {short_path(tree.parent)}")
                left.append((above, "$text-muted"))
            state = [self._state]
        if self.opening is not None:
            state = [(self.opening_words(), "$warning")]
        if state:
            state.append(("  ·  ", "$text-disabled"))
        # Two cells keep the parts apart when the left one is cut.
        right = Content.assemble(
            "  ", *mode_part(self.modes), *state, side_part(self.place)
        )
        line.show(Content.assemble(*left), right)

    def show_keys(self) -> None:
        """Write the key bar, and the key that the text of the box names."""
        self._write_key_bar()
        if self._missing:
            # The text names the key that copies, which follows the mode.
            self._show_missing()

    def _write_key_bar(self) -> None:
        """Write the key bar: each key the picker answers, and what it does now."""
        results = self.query_one(ResultList)
        other = "flat list" if self.grouped else "group by file"
        show_on_border(results, Hint("^g", other, "group"))
        shared = shared_hints(
            self.shared_keys(normal=self.modes.normal),
            self.SHARED_ACTIONS,
            page=self.opens_page,
        )
        if self._goes_back():
            asks = self.SHARED_ACTIONS[Shared.ASK]
            shared = [
                hint._replace(does=CHAT_BAR) if hint.action == asks else hint
                for hint in shared
            ]
        if self.places is not None:
            shared.append(Hint("^r", "tree", "places"))
        # The shared keys come first, then the keys of the screen, the most
        # useful first, then the way out.
        if self.modes.normal:
            keys = [
                *shared,
                Hint("j/k", "move", "move(1)"),
                Hint("]f", "next file", "file(1)"),
                Hint("i", "insert", "insert"),
                Hint("q", "quit", "quit"),
            ]
            back = 2
        else:
            preview = Hint(
                "alt+p",
                "hide preview" if self._preview_shown else "preview",
                "toggle_preview",
            )
            keys = [
                *shared,
                Hint("^g", "flat" if self.grouped else "group", "group"),
                *([] if self._preview_taken else [preview]),
                RESIZE,
                Hint("^t", "theme", "cycle_theme"),
                Hint("esc", "normal" if self.modes.vim else "quit", "escape"),
            ]
            back = 1
        self.key_bar(keys, front=len(shared), back=back)

    def _left_a_chat(self) -> bool:
        """Return True once the person left a chat of the place that shows."""
        return self.places is not None and self.places.kept.left

    def _goes_back(self) -> bool:
        """Return True while the key that asks goes back to the chat the person left.

        A query with no words asks nothing, so the key costs no answer then.
        """
        return self._left_a_chat() and not asks_about(self.query_one(Input).value)

    def key_help(self) -> dict[HelpGroup, list[tuple[str, str]]]:
        """Return each key for F1, with the way back to a chat that the person left."""
        shown = super().key_help()
        if self._left_a_chat():
            # Right below the first row, which says what these keys do with words.
            shown[HelpGroup.QUERY].insert(1, (ASK_KEYS_TERMINAL, BACK_TO_CHAT_HELP))
        return shown

    def shared_keys(self, *, normal: bool) -> dict[Shared, str]:
        """Return the key of each shared action the picker answers."""
        if normal:
            return {
                Shared.OPEN: "o",
                Shared.COPY: "yy",
                Shared.ASK: ASK_KEYS_TERMINAL,
                Shared.KEYS: "?",
            }
        return {
            Shared.OPEN: "enter",
            Shared.COPY: "ctrl+y",
            Shared.ASK: ASK_KEYS_TERMINAL,
            Shared.COMPLETE: "tab",
            Shared.KEYS: "f1, ctrl+/",
        }

    def _show_count(self, text: str) -> None:
        """Write *text*, the count and time of a search, on the query box."""
        self.query_one("#search-box").border_subtitle = Content(text)

    def _answers(self, query: str | None, count: str) -> None:
        """Keep that the box answers *query*, and show the *count* of the answer.

        A box that says why a search failed answers no query, so give None.
        """
        self._answered, self._count = query, count
        self._show_count(count)

    def _show_filters(self, described: str) -> None:
        """Show the filters the query sets beside it, or nothing for none."""
        self._described = described
        chip = self.query_one("#filters", Static)
        chip.update(Content(plain_line(described)))
        chip.display = bool(described)

    def _pane(self) -> SourcePane | None:
        """Return the preview pane, or None once the interface has closed.

        An interface that closes removes its widgets, and still handles
        the messages on their way: a highlight of the list, or a step of
        the index. Each finds no pane to draw in, and raising then would
        fail the picker on the way out.
        """
        try:
            return self.query_one("#preview-pane", SourcePane)
        except NoMatches:
            return None

    def _say(self, message: str) -> None:
        """Write *message* in the preview pane, while the interface has one."""
        pane = self._pane()
        if pane is not None:
            pane.border_title = "Preview"
            pane.border_subtitle = None
            pane.update(plain(message))

    def _on_stored_ready(self, chunks: Sequence[Chunk]) -> None:
        """Show what the index held before this run, and answer from it."""
        if self._pane() is None:
            return
        self._stored_ready = True
        typed = self.query_one(Input).value
        if typed.strip():
            self.do_search(typed)
            return
        self._show_listing(chunks)

    def _on_index_ready(self, state: Index = Index.UP_TO_DATE) -> None:
        """Show what the index holds, and answer anything typed meanwhile."""
        if self._pane() is None:
            return
        self._index_ready = True
        count = f" · {counted(len(self._all_chunks), 'chunk')}"
        level = "$success" if state is Index.UP_TO_DATE else "$warning"
        self._state = Content.assemble(
            (index_words(state), level), (count, "$text-muted")
        )
        self.show_status()
        typed = self.query_one(Input).value
        if typed.strip() or not self._all_chunks:
            # Something was typed while the index opened. Answer it. A search
            # also says why there is nothing to list.
            self.do_search(typed)
            return
        self._say("Index built. Ready to search!")
        self._show_listing(self._all_chunks)

    def _on_no_index(self, missing: str | None) -> None:
        """Say that the tree has no index, and how to make one."""
        self._state = Content.styled(index_words(Index.NO_INDEX), "$warning")
        self.show_status()
        self._missing = str(missing)
        self._show_missing()
        listed = bool(self._current_results)
        if not listed:
            self._say("")
        if self.arrived or listed:
            # A person who came with a query waits for its results, and a list
            # that shows hides the text of the box. So say it in a notice too.
            self.notify(plain(self._missing), severity="warning", markup=False)
        else:
            # The lines around the box have their height once the window drew.
            self.call_after_refresh(self._tell_a_cut_text)

    def _tell_a_cut_text(self) -> None:
        """Name the key that copies in a notice, when the window cuts the text.

        That line is the last of the box, and the key gives the whole
        command. A text that names no command goes in the notice itself.
        """
        if not self.query(PickList):
            # The window closed before it drew.
            return
        if not self._holds_the_text(beside_the_preview=False):
            said = self._copy_step() or plain(self._missing)
            self.notify(said, severity="warning", markup=False)

    def _show_missing(self) -> None:
        """Say in the box of the results that the tree has no index."""
        self.query_one(PickList).say(reason(self._missing, self._copy_step()))
        self._show_preview()

    def _copy_step(self) -> str:
        """Name the key that copies the command of the text, when it names one."""
        key = self.shared_keys(normal=self.modes.normal)[Shared.COPY]
        return copies_the_command(key) if command_in(self._missing) else ""

    def _on_index_error(self, error: str) -> None:
        """Called if background indexing fails."""
        self._state = Content.styled(index_words(Index.FAILED), "$error")
        self.show_status()
        self._say(f"Error building index:\n{error}")

    def _show_listing(
        self,
        chunks: Sequence[Chunk],
        described: str = "",
        empty: Content = NO_TEXT,
        *,
        query: str = "",
        beside: str = "",
    ) -> None:
        """List the chunks the filters allow, one page at a time.

        Mount at most ``limit`` rows. A large tree holds far more chunks
        than a reader can look through, and one widget for each costs
        seconds before the first keystroke: 11,543 chunks took 2.4 s.
        Say how many there are, so a short list is not read as the whole
        index. *empty* says why no chunk passes the filters of *query*, and
        *beside* follows the count.
        """
        shown = list(chunks[: self.limit])
        self._populate_results(
            [Match(c, 0.0) for c in shown],
            show_scores=False,
            empty=empty,
        )
        count = counted(len(chunks), "chunk")
        if len(chunks) > len(shown):
            count = f"{len(shown):,} of {count}"
        self._answers(query, f"{count}{beside}")
        self._show_filters(described)

    def _show_again(self, found: Listed) -> None:
        """Show the results of the picker before, with the same one marked.

        The list then shows in the first frame, and asks no server again.
        """
        self._shown_again = True
        self._current_results = list(found.matches)
        self._scored = True
        self._why = found.why
        if not found.matches:
            self.query_one(PickList).say(reason(found.why.text, found.why.step))
            self._say("")
        self._show_rows(found.marked)
        self._answers(self.carried.text, found.count)
        self._show_filters(found.filters)

    def _listed(self) -> Listed | None:
        """Return the results that show, or None while they answer another query.

        A listing of filters alone is no answer to a question, so return None.
        """
        if not self._scored or self._answered != self.field.value:
            return None
        return Listed(
            tuple(self._current_results),
            self._highlighted_result() or 0,
            self._count,
            self._described,
            self._why,
        )

    def _place_in(self, results: list[Match], query: str | None) -> int:
        """Return the index in *results* of the marked result, for the same *query*.

        A refresh that lands searches again, and moves no mark. Return 0
        for another query, and for a result that is gone.
        """
        at = self._highlighted_result()
        if at is None or query is None or query != self._answered:
            return 0
        marked = self._current_results[at].chunk
        return next((i for i, m in enumerate(results) if m.chunk == marked), 0)

    def _populate_results(
        self,
        results: list[Match],
        *,
        show_scores: bool,
        empty: Content = NO_TEXT,
        query: str | None = None,
    ) -> None:
        """Show *results* in the list, and the marked one in the preview.

        Mark the first, or for the *query* that shows already, the same as before.

        With no result, show *empty* in the box of the list, and no preview.

        Show a score bar only for search results. The plain chunk
        listing has no meaningful scores.

        Fill nothing when the interface has closed. A search that ends as
        the picker quits finds no list to fill, and raising then would
        fail the worker on the way out.
        """
        try:
            box = self.query_one(PickList)
        except NoMatches:
            return
        marked = self._place_in(results, query)
        self._current_results = results
        self._scored = show_scores
        self._answered = query
        box.say(NO_TEXT if results else empty)
        self._show_preview()
        self._show_rows(marked)
        if not results:
            self._say("")
            self.mark_page("")

    def _tag(self, chunk: Chunk) -> str:
        """Return the kind column of *chunk*, in the kind style of the settings."""
        return kind_tag(chunk.kind, self.kind_style, self._kinds)

    def _shown(self, chunk: Chunk) -> Path:
        """Return the path of *chunk* as a person reads it.

        A tree outside the working directory names its files from the
        root of the tree, which is shorter than the whole path.
        """
        files = self.session.files
        shown = display_path(chunk.path, files=files, openable=False)
        if shown.is_absolute():
            root = self.root_path.resolve()
            return display_path(chunk.path, root, files, openable=False)
        return shown

    def _show_rows(self, keep: int | None) -> None:
        """Fill the list from the current results, flat or grouped by file.

        Highlight the result at *keep*, and preview it.
        """
        option_list = self.query_one(ResultList)
        results = self._current_results
        options: list[Option] = []
        rows: list[int | None] = []
        if self.grouped:
            for group in group_by_file(results):
                if options:
                    options.append(
                        Option(Row(lambda width: Content("")), disabled=True)
                    )
                    rows.append(None)
                shown = self._shown(results[group.members[0]].chunk)
                options.append(
                    Option(Row(group_heading(shown, len(group.members))), disabled=True)
                )
                rows.append(None)
                for index in group.members:
                    chunk, score = results[index]
                    lay = group_item(
                        self._tag(chunk),
                        symbol_of(chunk),
                        lines_of(chunk),
                        score if self._scored else None,
                    )
                    options.append(Option(Row(lay)))
                    rows.append(index)
        else:
            name_width = max((len(symbol_of(c)) for c, _ in results), default=0)
            for index, (chunk, score) in enumerate(results):
                lay = result_line(
                    self._tag(chunk),
                    symbol_of(chunk),
                    f"{self._shown(chunk)}{first_line(chunk)}",
                    score if self._scored else None,
                    name_width,
                )
                options.append(Option(Row(lay)))
                rows.append(index)
        self._rows = rows
        option_list.set_options(options)
        if keep is not None and keep in rows:
            option_list.highlighted = rows.index(keep)
            self._update_preview(keep)

    def _highlighted_result(self) -> int | None:
        """Return the index of the highlighted result, or None."""
        return self._result_at(self.query_one(ResultList).highlighted)

    def _result_at(self, row: int | None) -> int | None:
        """Return the index of the result that row *row* shows, or None."""
        if row is None or not 0 <= row < len(self._rows):
            return None
        return self._rows[row]

    def _update_preview(self, index: int) -> None:
        """Show the highlighted chunk in its file, with its lines marked.

        The key bar says when the open of the chunk opens a web page.
        """
        pane = self._pane()
        if (
            pane is None
            or not self._current_results
            or index < 0
            or index >= len(self._current_results)
        ):
            return

        chunk, _ = self._current_results[index]
        self.mark_page(self.session.page_of(chunk))
        around = self._around(chunk)
        _marked, lit = marks_of(
            around.text,
            around.first,
            around.marked,
            self.query_one(Input).value,
        )
        show_source(
            self,
            pane,
            title=f"{self._shown(chunk)}{chunk.location.render()}",
            subtitle=" ".join(
                part for part in (self._tag(chunk).strip(), symbol_of(chunk)) if part
            ),
            text=around.text,
            lexer=lexer_of(chunk),
            first=around.first,
            marked=around.marked,
            lit=lit,
            start=self.view_start(chunk),
            wrap=self.long_lines.wrap(self.session, chunk),
            # The read above reached the source, so this asks no server.
            credits=credit_lines([chunk.path], self.session.credit_of),
        )

    def _around(self, chunk: Chunk) -> Around:
        """Return the text that the preview shows of *chunk*, with its lines.

        A server gave the text of the chunk with the result. Its path names
        no file of this machine, so read no file for it.
        """
        if self._server:
            text = self.session.preview(chunk)
            sent = self.session.text_of(chunk) or chunk.text
            first = chunk.start_line
            count = len(split_lines(text)) if sent else 0
            return Around(text, first, range(first, first + count))
        # A chunk with a place, such as a slide, has no lines of its file
        # to show. The session parses the file again for its text.
        parsed = self.session.text_of(chunk) if chunk.place is not None else None
        return shown_around(
            chunk,
            parsed,
            self.session.encodings_of(chunk.path, chunk),
            self.session.files,
        )

    @work(exclusive=True)
    async def do_search(self, query: str) -> None:
        """Perform semantic search with debounce."""
        # A refresh can land while the interface closes, after Textual has
        # cancelled the workers. A search that starts then outlives the
        # widgets it draws on.
        if not self.is_running:
            return

        # Wait out the debounce. Typing again cancels this task, since
        # the worker is exclusive.
        await asyncio.sleep(self.debounce)

        # Filters may be written into the query, as `lang:cpp under:/src/`.
        # The session strips them before anything reaches the embedder;
        # this interface only needs to know whether words remain.
        described = self._filters_of(query).describe()
        self._show_filters(described)

        if not self._index_ready and not self._stored_ready:
            # The index is still opening and held nothing before. It
            # answers this query itself when it is ready, so leave the
            # progress message standing.
            return

        self._generation += 1
        mine = self._generation
        if self._server:
            # No name of a server is at hand, so this reads nothing and does
            # not wait for the search that runs.
            wanted = self._wanted_if_current(mine, query)
        else:
            wanted = await self._off_loop(self._wanted_if_current, mine, query)
        if wanted is None:
            # The search that this key ended can have changed the count.
            self._show_count(self._count)
            return
        query = wanted
        text, _typed = parse_query(query)
        if self._server and not text:
            # A server lists nothing for filters alone.
            self._populate_results([], show_scores=False)
            self._answers(query, "")
            self._say(self._type_to_search())
            return
        if refused(self._filters_of(query)):
            # A half-typed filter is not an error to report.
            if self._server:
                self._show_count("")
            return
        if self._server:
            self._show_count(f"searching {self.place.name}…")

        try:
            if not text:
                # No words to search for, so list what the filters allow.
                chunks = await self._off_loop(self._listing_if_current, mine, query)
                if chunks is not None:
                    beside = await self._beside(query) if chunks else ""
                    empty = NO_TEXT if chunks else await self._why_empty(query)
                    self._show_listing(
                        chunks, described, empty, query=query, beside=beside
                    )
                return

            # Search off the event loop, so the interface keeps drawing.
            started = time.perf_counter()
            results = await self._off_loop(self._search_if_current, mine, query)
        except ValueError:
            # A server names each of its failures with an error of its own.
            if not self._server:
                raise
            self._show_count("")
            return
        except EmbedderFailed as exc:
            self._show_failure(not_searched(self.place, exc))
            return
        except Exception as exc:
            if not self._server:
                raise
            failed = not_searched(self.place, exc)
            self._show_failure(failed)
            self.notify(failed, severity="error", markup=False, timeout=15)
            return
        if results is None:
            return
        took = round((time.perf_counter() - started) * 1000)
        beside = await self._beside(query) if results else ""
        empty = NO_TEXT if results else await self._why_empty(query)
        self._populate_results(results, show_scores=True, empty=empty, query=query)
        self._answers(query, f"{counted(len(results), 'result')} · {took} ms{beside}")

    def _show_failure(self, failed: str) -> None:
        """Show why the search failed, in place of the results before it."""
        self._populate_results([], show_scores=False, empty=reason(failed, failed=True))
        self._answers(None, "")

    def _filters_of(self, query: str) -> Filters:
        """Return the filters that a search of *query* applies.

        A filter of the settings is for a tree of this machine.
        """
        if self._server:
            return parse_query(query)[1]
        return self.session.filters_of(query)

    async def _beside(self, query: str) -> str:
        """Return what follows the count of the results of *query*, or ""."""
        said = self.session.also_searched(query)
        # The names of the labels of a server are not at hand.
        if not self._server and leaves_out(self._filters_of(query).label):
            ask = partial(self.session.beside_results, query, offered=self._offered)
            said = await self._off_loop(ask)
        return f" · {plain_line(said)}" if said else ""

    async def _why_empty(self, query: str) -> Content:
        """Return why *query* found nothing, and the next step."""
        configured = self._filters_of("")
        if self._index_ready and not (self._server or self._all_chunks or configured):
            # No word and no filter of the query is the reason.
            self._why = Nothing(EMPTY_INDEX)
        else:
            self._why = await self._off_loop(
                why_empty, query, configured, self._offered
            )
        return reason(self._why.text, self._why.step)

    def _offered(self, key: str) -> Sequence[str]:
        """Return each value of the filter *key*, as ``kept_values()`` keeps them.

        Call it on the search thread, because a read can walk the tree. For a
        server give none, because the names of this machine are not its names.
        """
        if self._server:
            return ()
        return kept_values(self._names, key, self.session.values)

    def _off_loop(self, function, *arguments):
        """Run *function* on the search thread, keeping the interface live."""
        return self._searcher.submit(asyncio.get_running_loop(), function, *arguments)

    def _wanted_if_current(self, generation: int, query: str) -> str | None:
        """Return the query to search for, or None when the box answers *query*.

        Return None too when a later keystroke has replaced this one.
        """
        if generation != self._generation:
            return None
        return to_search(query, self._answered, self._offered)

    def _search_if_current(self, generation: int, query: str) -> list[Match] | None:
        """Search, unless a later keystroke has already replaced this one.

        Cancelling the task that waits on a thread does not stop the
        thread, so work queued for a query nobody wants any more would
        still be done, and the query that matters would wait behind it.
        Typing 14 characters ran 14 searches, all of them to the end.
        """
        if generation != self._generation:
            return None
        if self._server:
            found, _total = find(
                self.session, query, self.limit, server=True, ranked=True
            )
            return found
        return list(self.session.search(query, self.limit))

    def _listing_if_current(self, generation: int, query: str) -> list[Chunk] | None:
        """List the chunks, unless a later keystroke has replaced this."""
        if generation != self._generation:
            return None
        return self.session.chunks(query)

    async def on_input_changed(self, event: Input.Changed) -> None:
        """Triggered when the user types in the search bar."""
        if self._left_a_chat():
            self.show_keys()
        again, self._shown_again = self._shown_again, False
        if again and event.value == self._answered:
            return
        self.do_search(event.value)

    def on_option_list_option_highlighted(
        self, event: OptionList.OptionHighlighted
    ) -> None:
        """Update preview pane when user navigates the results list."""
        index = self._result_at(event.option_index)
        if index is not None:
            self._update_preview(index)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        """Choose a result that Enter or a double click chose in the list."""
        self._choose(self._result_at(event.option_index))

    def on_click(self, event: events.Click) -> None:
        """Start the normal mode of vim on a click in the list, as in the chat.

        The query keeps the focus, and reads each key of that mode.
        """
        if event.widget is self.query_one(PickList) and self.modes.inserts:
            self.action_normal()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Choose the highlighted result when the user presses enter."""
        self._choose(self._highlighted_result())

    def action_move(self, delta: int) -> None:
        """Move the highlight without taking focus from the query field.

        Step over the heading of a file, which is no result.
        """
        option_list = self.query_one(ResultList)
        results = [row for row, index in enumerate(self._rows) if index is not None]
        if not results or not option_list.option_count:
            return
        current = option_list.highlighted
        at = results.index(current) if current in results else 0
        target = results[max(0, min(len(results) - 1, at + delta))]
        option_list.highlighted = target
        if delta < 0 and self.grouped:
            self._show_heading(target)
        self._update_preview(self._rows[target] or 0)

    def _show_heading(self, row: int) -> None:
        """Keep the heading of the file of *row* in view, above it.

        Each row of the list is one line, so a row is its own line. A
        grouped list starts each file with its heading, a row of no result.
        """
        heading = row
        while self._rows[heading] is not None:
            heading -= 1
        option_list = self.query_one(ResultList)
        if option_list.scroll_offset.y > heading:
            option_list.scroll_to(y=heading, animate=False, immediate=True)

    def action_group(self) -> None:
        """Show the results grouped by file, or as a flat list."""
        self._grouped = not self.grouped
        self.show_keys()
        if self._current_results:
            self._show_rows(self._highlighted_result())

    def action_toggle_preview(self) -> None:
        """Hide the preview, so the list takes every row, or show it again."""
        self._preview_shown = not self._preview_shown
        self._show_preview()
        self.show_keys()

    def redraw_preview(self) -> None:
        """Draw the preview of the highlighted result again."""
        self._update_preview(self._highlighted_result() or 0)

    def redraw_list(self) -> None:
        """Draw the list again, in the kind style it has now."""
        if self._current_results:
            self._show_rows(self._highlighted_result())

    def action_escape(self) -> None:
        """Quit, or under the keymap vim, go from the insert to the normal mode.

        Esc on the list, which a click focuses, gives the focus back to
        the query, and quits nothing. While another place opens, Esc stops
        that wait alone.
        """
        if self.settle():
            return
        # In the normal mode the query takes Esc itself, and quits.
        if self.modes.vim:
            self.action_normal()
        elif self.away_from_the_field():
            self.query_one(ModalInput).focus()
        else:
            self.exit()

    def action_cancel(self) -> None:
        """Quit from the normal mode, or stop the wait for another place."""
        if not self.settle():
            super().action_cancel()

    def state(self) -> Carried:
        """Return what the next picker gets: the query, the group, the preview."""
        return replace(
            super().state(),
            grouped=self._grouped,
            preview=self._preview_shown,
        )

    def readers(self) -> tuple[Joinable, ...]:
        """Return the threads that search and that read where a source opens."""
        return self._searcher, self._opener

    def action_top(self) -> None:
        """Highlight the first result."""
        self.action_move(-len(self._rows))

    def action_bottom(self) -> None:
        """Highlight the last result."""
        self.action_move(len(self._rows))

    def action_page(self, direction: int) -> None:
        """Move the highlight half the height of the list."""
        rows = max(1, self.query_one(ResultList).size.height // 2)
        self.action_move(direction * rows)

    def action_aside(self, direction: int) -> None:
        """Move the view of the preview, as J and K of Vim do in the picker."""
        self.action_preview(direction)

    def action_file(self, direction: int) -> None:
        """Highlight the first result of the next file, or of the previous one.

        A grouped list shows each file once, so its next file is the next
        group. A flat list shows a file again after another one, so its
        next file is the next row of another file.
        """
        at = self._highlighted_result()
        if at is None:
            return
        results = self._current_results
        if self.grouped:
            order = list(dict.fromkeys(match.chunk.path for match in results))
            here = order.index(results[at].chunk.path)
            wanted = order[max(0, min(len(order) - 1, here + direction))]
            target = next(i for i, m in enumerate(results) if m.chunk.path == wanted)
        else:
            target = self._next_file(at, direction)
        self._highlight(target)

    def _next_file(self, at: int, direction: int) -> int:
        """Return the first result of the run of another file past *at*.

        Return *at* when no other file follows in *direction*.
        """
        results = self._current_results
        path = results[at].chunk.path
        index = at
        while 0 <= index + direction < len(results):
            index += direction
            if results[index].chunk.path != path:
                break
        else:
            return at
        found = results[index].chunk.path
        while direction < 0 and index > 0 and results[index - 1].chunk.path == found:
            index -= 1
        return index

    def _highlight(self, index: int) -> None:
        """Highlight the result at *index*, and preview it."""
        row = self._rows.index(index)
        self.query_one(ResultList).highlighted = row
        if self.grouped:
            self._show_heading(row)
        self._update_preview(index)

    def action_open(self) -> None:
        """Choose the highlighted result."""
        self._choose(self._highlighted_result())

    def action_ask(self) -> None:
        """End the picker to ask about the query, when a chat can answer it.

        With no words in the query, go back to the chat that the person left. The
        question is then empty. Say why instead, and stay, for a query with no
        words and no such chat, an output that is no terminal, or a language model
        that is not set.
        """
        query = self.query_one(Input).value.strip()
        if self._goes_back():
            query = ""
        elif not asks_about(query):
            self.notify(nothing_to_ask(ASK_KEYS_TERMINAL))
            return
        if not self._asks:
            self.notify("The chat needs a terminal. Run ish chat there.")
            return
        reach = self.session.reach()
        if reach.empty:
            # The chat has nothing to read, so it would end at once.
            self.notify(plain(reach.missing or ""), severity="warning", markup=False)
            return
        try:
            self.session.prepare()
        except Exception as exc:
            why = no_model(exc, self.session.settings)
            self.notify(why, severity="warning", markup=False)
            return
        carried = replace(self.state(), found=self._listed())
        self.exit(AskThis(query, carried, self.readers()))

    def action_copy_place(self) -> None:
        """Copy what ``action_copy()`` does."""
        self.action_copy()

    def action_copy(self) -> None:
        """Copy the path and the first line of the highlighted result.

        In a tree with no index, copy the command that makes one.
        """
        index = self._highlighted_result()
        if index is None:
            command = command_in(self._missing)
            if command:
                self.copy(plain_line(command), "the command")
            return
        chunk = self._current_results[index].chunk
        # A paste can end in a terminal.
        place = plain_line(format_selection(chunk, self.session.files))
        self.copy(place, "path:line")

    def action_complete(self) -> None:
        """Finish the filter word the query ends in, and name the rest.

        `ty` becomes `type:`, `lang:cp` becomes `lang:cpp`, and a word
        with several answers grows as far as they agree. Show the
        choices when the word is still ambiguous, or pressing the key
        looks like nothing happened. On the server, the words come from
        the open tree of this machine.
        """
        tree = self.session
        if self._server:
            if self.places is None or self.places.tree is None:
                return
            tree = self.places.tree.session
        field = self.query_one(Input)
        grown = plain_line(tree.complete(field.value))
        if grown != field.value:
            self.write_field(grown)
        choices = tree.candidates(grown)
        if choices:
            self.notify("  ".join(choices), title="Complete")

    def _choose(self, index: int | None) -> None:
        """Open the result at *index*, or exit with it, if there is one.

        The picker opens it in this terminal when it was built to open.
        Otherwise it exits with the result, which the caller prints.
        """
        if index is None or not 0 <= index < len(self._current_results):
            return
        match = self._current_results[index]
        if not self._opens:
            self.exit(match)
            return
        chunk = match.chunk
        self.start_opening(chunk, lambda: self.session.opening(chunk), self._opener)

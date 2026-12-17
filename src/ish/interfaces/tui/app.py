"""Interactive Textual UI for Semantic Search."""

import asyncio
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from rich.syntax import Syntax
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.css.query import NoMatches
from textual.widgets import Footer, Header, Input, OptionList, Static
from textual.widgets.option_list import Option

from ish.application.filters import parse_query
from ish.application.preview import load_text
from ish.application.progress import Progress
from ish.domain.chunk import Chunk
from ish.domain.match import Match
from ish.interfaces import updates
from ish.interfaces.format import format_selection, symbol_of
from ish.interfaces.python.api import Ish
from ish.interfaces.tui.theme import next_theme, syntax_theme
from ish.interfaces.worker import DaemonWorker


class IshApp(App[Match | None]):
    """Textual application for interactive semantic search."""

    CSS = """
    Screen {
        layout: vertical;
    }
    #main-container {
        height: 1fr;
        layout: horizontal;
    }
    #results-list {
        width: 40%;
        height: 1fr;
        border: solid $accent;
    }
    /* The query field keeps the focus, so the list is never focused, and
       an ANSI theme draws the highlight of a list without focus in the
       colors of every other row. Draw it as the focused cursor. */
    #results-list > .option-list--option-highlighted {
        color: $block-cursor-foreground;
        background: $block-cursor-background;
        text-style: $block-cursor-text-style;
    }
    #preview-pane {
        width: 60%;
        height: 1fr;
        border: solid $primary;
        padding: 1;
        overflow-y: scroll;
    }
    Input {
        dock: bottom;
    }
    """

    # Textual binds ctrl+p to its command palette, which shadows the
    # fzf-style "previous result" key and adds nothing to a picker.
    ENABLE_COMMAND_PALETTE = False

    # Keep the query field focused while these keys drive the result list,
    # so the user never has to leave the input to choose a result.
    BINDINGS = [
        ("escape", "quit", "Quit"),
        ("ctrl+c", "quit", "Quit"),
        ("ctrl+q", "quit", "Quit"),
        ("down", "move(1)", "Next"),
        ("up", "move(-1)", "Previous"),
        ("ctrl+n", "move(1)", "Next"),
        ("ctrl+p", "move(-1)", "Previous"),
        # Textual keeps its own theme switcher on the command palette,
        # which this picker turns off. Without a key here there is no
        # way to change theme while it runs.
        ("ctrl+t", "cycle_theme", "Theme"),
        # Tab finishes a filter word the way a shell does. The screen
        # binds it to moving focus, and the query field never gives up
        # focus, so the binding takes priority and the key means this.
        Binding("tab", "complete", "Complete", priority=True),
    ]

    def __init__(
        self,
        session: Ish,
        root_path: Path,
        *,
        limit: int = 50,
        debounce_ms: int = 120,
        theme: str = "",
        find_update: Callable[[], Any] | None = None,
    ) -> None:
        """Pick from the tree at *root_path*, through *session*.

        *find_update* returns a newer ish, or None. With it, the picker
        asks on a thread at the start, and names what is out.
        """
        super().__init__()
        # The session resolves filters, opens the index, and answers.
        # This interface only draws and asks.
        self.session = session
        self.root_path = root_path
        self.limit = limit
        self.debounce = debounce_ms / 1000
        # Take the theme at mount, not here. The app has no screen yet,
        # and a name nobody registered must reach the user.
        self._wanted_theme = theme
        self._find_update = find_update
        # Which search is the current one. A cancelled task cannot stop
        # the thread it already handed work to, so the thread asks.
        self._generation = 0
        # Set when the interface closes, so a thread stops talking to it.
        self._leaving = threading.Event()
        # Whether the index is open. Until it is, a query is remembered
        # rather than answered.
        self._index_ready = False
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
        self._current_results: list[Match] = []
        self._all_chunks: list[Chunk] = []

    def on_unmount(self) -> None:
        """Let the worker threads go when the interface closes."""
        self._searcher.stop()
        self._leaving.set()

    def compose(self) -> ComposeResult:
        """Create child widgets for the app."""
        yield Header()
        with Horizontal(id="main-container"):
            yield OptionList(id="results-list")
            yield Static("Opening the index...", id="preview-pane")
        yield Input(
            placeholder="Search, or narrow with lang:cpp type:doc under:/src/",
            id="search-input",
        )
        yield Footer()

    def on_mount(self) -> None:
        """Take the query, and open the index behind it.

        Keep the field live from the first frame. Opening an index of a
        large tree takes most of a second, and a field that cannot be
        typed into reads as an interface that has not started.
        """
        self._take_theme(self._wanted_theme)
        self.query_one(Input).focus()
        self.build_index()
        if self._find_update is not None:
            threading.Thread(
                target=self._look_for_update, name="ish-update", daemon=True
            ).start()

    def _look_for_update(self) -> None:
        """Name a newer ish in a notice, asked on a thread at the start."""
        found = self._find_update() if self._find_update is not None else None
        if found is not None and self._still_here():
            self.call_from_thread(
                self.notify, updates.notice(found), title="Update", timeout=10
            )

    def _take_theme(self, name: str) -> None:
        """Draw in the theme the settings name.

        Keep the default for an empty name. Report a name no theme
        answers to, because a picker that silently ignores a setting
        looks broken.
        """
        if not name:
            return
        if name not in self.available_themes:
            self.notify(f"There is no theme named {name}", severity="warning")
            return
        self.theme = name

    def build_index(self) -> None:
        """Scan and embed the directory on a thread that never blocks exit."""
        threading.Thread(
            target=self._build_index, name="ish-index", daemon=True
        ).start()

    def _build_index(self) -> None:
        """Scan and embed, reporting progress into the preview pane.

        Show what the index already holds first. Opening an index of a
        large tree spends most of a second walking it for changes, and
        the stored answers are good for almost every query in the
        meantime. The refresh replaces them when it lands. Build no
        index: a tree with none shows the text that says how to make one,
        beside the sources a search still reads.
        """
        try:
            held = self.session.chunks(stored=True)
            if held and self._still_here():
                self.call_from_thread(self._on_stored_ready, held)
            self.session.refresh(self._report_progress)
            reach = self.session.reach()
            if reach.empty:
                if self._still_here():
                    self.call_from_thread(self._say, reach.missing)
                return
            self._all_chunks = list(self.session.chunks())
            if self._still_here():
                self.call_from_thread(self._on_index_ready)
                if reach.partial:
                    # The listing comes from the sources beside the tree.
                    # The preview follows the highlight, so say it apart.
                    self.call_from_thread(
                        self.notify, str(reach.missing), severity="warning"
                    )
            # Nothing waits on this thread now, so pay the model load
            # here rather than on the first keystroke.
            self.session.warm()
        except Exception as e:
            if self._still_here():
                self.call_from_thread(self._on_index_error, str(e))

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
        """Say what the refresh is doing, where it covers nothing.

        The preview pane is free while there is nothing to preview. Once
        the stored listing is up, the pane shows a chunk, so the message
        goes to the header instead of over the preview.
        """
        if self._current_results:
            self.sub_title = f"{message}..."
            return
        self._say(f"{message}...")

    def _pane(self) -> Static | None:
        """Return the preview pane, or None once the interface has closed.

        An interface that closes removes its widgets, and still handles
        the messages on their way: a highlight of the list, or a step of
        the index. Each finds no pane to draw in, and raising then would
        fail the picker on the way out.
        """
        try:
            return self.query_one("#preview-pane", Static)
        except NoMatches:
            return None

    def _say(self, message: str) -> None:
        """Write *message* in the preview pane, while the interface has one."""
        pane = self._pane()
        if pane is not None:
            pane.update(message)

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

    def _on_index_ready(self) -> None:
        """Show what the index holds, and answer anything typed meanwhile."""
        if self._pane() is None:
            return
        self._index_ready = True
        typed = self.query_one(Input).value
        if typed.strip():
            # Something was typed while the index opened. Answer it.
            self.do_search(typed)
            return
        self._say("Index built. Ready to search!")
        self._show_listing(self._all_chunks)

    def _on_index_error(self, error: str) -> None:
        """Called if background indexing fails."""
        self._say(f"Error building index:\n{error}")

    def _show_listing(self, chunks: Sequence[Chunk], described: str = "") -> None:
        """List the chunks the filters allow, one page at a time.

        Mount at most ``limit`` rows. A large tree holds far more chunks
        than a reader can look through, and one widget for each costs
        seconds before the first keystroke: 11,543 chunks took 2.4 s.
        Say how many there are, so a short list is not read as the whole
        index.
        """
        shown = list(chunks[: self.limit])
        self._populate_results([Match(c, 0.0) for c in shown], show_scores=False)
        counted = (
            f"{len(shown)} of {len(chunks)}"
            if len(chunks) > len(shown)
            else str(len(chunks))
        )
        self.sub_title = "   ".join(part for part in (described, counted) if part)

    def _populate_results(self, results: list[Match], *, show_scores: bool) -> None:
        """Update the option list.

        Show the score prefix only for search results — the plain chunk
        listing has no meaningful scores.

        Fill nothing when the interface has closed. A search that ends as
        the picker quits finds no list to fill, and raising then would
        fail the worker on the way out.
        """
        try:
            option_list = self.query_one(OptionList)
        except NoMatches:
            return
        self._current_results = results
        option_list.clear_options()

        for chunk, score in results:
            locator = (
                f"{format_selection(chunk, self.session.files, openable=False)}  "
                f"{symbol_of(chunk)}"
            )
            label = f"[{score:.2f}] {locator}" if show_scores else locator
            option_list.add_option(Option(label))

        if results:
            option_list.highlighted = 0
            self._update_preview(0)
        else:
            self._say("No results found.")

    def _update_preview(self, index: int) -> None:
        """Update the preview pane for the highlighted chunk."""
        pane = self._pane()
        if (
            pane is None
            or not self._current_results
            or index < 0
            or index >= len(self._current_results)
        ):
            return

        chunk, _ = self._current_results[index]
        # A chunk with a place, such as a slide, has no lines of its file
        # to show. The session parses the file again for its text.
        parsed = self.session.text_of(chunk) if chunk.place is not None else None
        code = parsed or load_text(
            chunk, self.session.settings.encodings, self.session.files
        )
        # Highlight with the chunk's own language so every parser renders right.
        syntax = Syntax(
            code,
            chunk.language or "text",
            theme=syntax_theme(self),
            line_numbers=True,
            start_line=chunk.start_line,
            word_wrap=True,
        )
        pane.update(syntax)

    @work(exclusive=True)
    async def do_search(self, query: str) -> None:
        """Perform semantic search with debounce."""
        # Wait out the debounce. Typing again cancels this task, since
        # the worker is exclusive.
        await asyncio.sleep(self.debounce)

        # Filters may be written into the query, as `lang:cpp under:/src/`.
        # The session strips them before anything reaches the embedder;
        # this interface only needs to know whether words remain.
        text, _typed = parse_query(query)
        described = self.session.filters_of(query).describe()
        self.sub_title = described

        if not self._index_ready and not self._stored_ready:
            # The index is still opening and held nothing before. It
            # answers this query itself when it is ready, so leave the
            # progress message standing.
            return

        self._generation += 1
        mine = self._generation

        try:
            if not text:
                # No words to search for, so list what the filters allow.
                chunks = await self._off_loop(self._listing_if_current, mine, query)
                if chunks is not None:
                    self._show_listing(chunks, described)
                return

            # Search off the event loop, so the interface keeps drawing.
            results = await self._off_loop(self._search_if_current, mine, query)
        except ValueError:
            # A half-typed expression is not an error to report.
            return
        if results is None:
            return
        self._populate_results(results, show_scores=True)

    def _off_loop(self, function, *arguments):
        """Run *function* on the search thread, keeping the interface live."""
        return self._searcher.submit(asyncio.get_running_loop(), function, *arguments)

    def _search_if_current(self, generation: int, query: str) -> list[Match] | None:
        """Search, unless a later keystroke has already replaced this one.

        Cancelling the task that waits on a thread does not stop the
        thread, so work queued for a query nobody wants any more would
        still be done, and the query that matters would wait behind it.
        Typing 14 characters ran 14 searches, all of them to the end.
        """
        if generation != self._generation:
            return None
        if not self._index_ready:
            # The refresh is still running behind the field. Answer from
            # what is stored, and the refresh asks again when it lands.
            return list(self.session.search(query, self.limit, stored=True))
        return list(self.session.search(query, self.limit))

    def _listing_if_current(self, generation: int, query: str) -> list[Chunk] | None:
        """List the chunks, unless a later keystroke has replaced this."""
        if generation != self._generation:
            return None
        if not self._index_ready:
            return self.session.chunks(query, stored=True)
        return self.session.chunks(query)

    async def on_input_changed(self, event: Input.Changed) -> None:
        """Triggered when the user types in the search bar."""
        self.do_search(event.value)

    def on_option_list_option_highlighted(
        self, event: OptionList.OptionHighlighted
    ) -> None:
        """Update preview pane when user navigates the results list."""
        if event.option_index is not None:
            self._update_preview(event.option_index)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        """Return the selected chunk and exit."""
        self._choose(event.option_index)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Choose the highlighted result when the user presses enter."""
        self._choose(self.query_one(OptionList).highlighted)

    def action_move(self, delta: int) -> None:
        """Move the highlight without taking focus from the query field."""
        option_list = self.query_one(OptionList)
        if not option_list.option_count:
            return
        current = option_list.highlighted or 0
        target = max(0, min(option_list.option_count - 1, current + delta))
        option_list.highlighted = target
        self._update_preview(target)

    def action_cycle_theme(self) -> None:
        """Draw in the next registered theme, and name it.

        The choice lasts for this run. `tui_theme` says which theme the
        next run starts in, so a picker never writes to a file the user
        owns.
        """
        next_theme(self)
        # The preview reads its colors as it is built, so build it again.
        self._update_preview(self.query_one(OptionList).highlighted or 0)

    def action_complete(self) -> None:
        """Finish the filter word the query ends in, and name the rest.

        `ty` becomes `type:`, `lang:cp` becomes `lang:cpp`, and a word
        with several answers grows as far as they agree. Show the
        choices when the word is still ambiguous, or pressing the key
        looks like nothing happened.
        """
        field = self.query_one(Input)
        grown = self.session.complete(field.value)
        if grown != field.value:
            field.value = grown
            field.cursor_position = len(grown)
        choices = self.session.candidates(grown)
        if choices:
            self.notify("  ".join(choices), title="Complete")

    def _choose(self, index: int | None) -> None:
        """Exit with the result at *index*, if there is one."""
        if index is not None and 0 <= index < len(self._current_results):
            self.exit(self._current_results[index])
